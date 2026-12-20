import json
import os
import re
import sqlite3
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from backend.production import ImageMotionRenderer, OpenRouterClient, OpenRouterError, ScenePythonProgramParser
from backend import cpu_cartoon


ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("CREATORAI_DATA_DIR", str(ROOT / "backend" / "data")))
VIDEO_DIR = DATA_DIR / "videos"
DB_PATH = DATA_DIR / "creatorai.sqlite3"
load_dotenv(ROOT / ".env")
DATA_DIR.mkdir(parents=True, exist_ok=True)
VIDEO_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="CreatorAI", version="0.3.0")
pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="creatorai-job")
locks: Dict[str, threading.Lock] = {}


def has_required_api_key() -> bool:
    return bool(os.getenv("OPENROUTER_API_KEY", "").strip())


@app.middleware("http")
async def enforce_api_key(request, call_next):
    if request.url.path.startswith("/api/") and request.url.path != "/api/health" and not has_required_api_key():
        return JSONResponse(
            status_code=503,
            content={"detail": "OPENROUTER_API_KEY is required. Add it to .env and restart CreatorAI."},
        )
    return await call_next(request)


class CreateJob(BaseModel):
    niche: str = Field(min_length=2, max_length=80)
    topic: str = Field(default="", max_length=240)
    source: str = Field(default="generate", pattern="^(generate|script)$")
    script: str = Field(default="", max_length=12000)
    format: str = Field(default="shorts", pattern="^(shorts|long)$")
    resolution: str = Field(default="1080p", pattern="^(1080p|720p)$")
    aspect_ratio: str = Field(default="", pattern="^(|9:16|16:9|1:1)$")
    title: str = Field(default="", max_length=180)
    generated_script: str = Field(default="", max_length=16000)
    scenes: List[Dict[str, Any]] = Field(default_factory=list, max_length=24)
    continuity_bible: Dict[str, Any] = Field(default_factory=dict)
    text_model: str = Field(default="", max_length=120)


class StoryboardRequest(BaseModel):
    niche: str = Field(min_length=2, max_length=80)
    topic: str = Field(default="", max_length=240)
    source: str = Field(default="generate", pattern="^(generate|script)$")
    script: str = Field(default="", max_length=12000)
    format: str = Field(default="shorts", pattern="^(shorts|long)$")


class CpuPipelineRequest(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    script: str = Field(min_length=1, max_length=5000)
    format: str = Field(default="shorts", pattern="^(shorts|long)$")
    style: str = Field(default="anime-lite", pattern="^(anime-lite|cartoon|pixel-art)$")

    @field_validator("script")
    @classmethod
    def validate_script_lines(cls, value: str) -> str:
        lines = [line.strip() for line in value.splitlines() if line.strip()]
        if not lines or len(lines) > 8:
            raise ValueError("Enter 1 to 8 non-empty scene lines.")
        return value


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect_db() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_PATH, timeout=15)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    with connect_db() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                niche TEXT NOT NULL,
                topic TEXT NOT NULL,
                source TEXT NOT NULL,
                source_script TEXT NOT NULL,
                format TEXT NOT NULL,
                resolution TEXT NOT NULL,
                aspect_ratio TEXT NOT NULL,
                status TEXT NOT NULL,
                stage TEXT NOT NULL,
                progress INTEGER NOT NULL DEFAULT 0,
                title TEXT NOT NULL DEFAULT '',
                generated_script TEXT NOT NULL DEFAULT '',
                scenes TEXT NOT NULL DEFAULT '[]',
                model TEXT NOT NULL DEFAULT '',
                text_model TEXT NOT NULL DEFAULT '',
                video_model TEXT NOT NULL DEFAULT '',
                continuity_bible TEXT NOT NULL DEFAULT '{}',
                video_path TEXT NOT NULL DEFAULT '',
                warning TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        existing = {row[1] for row in connection.execute("PRAGMA table_info(jobs)").fetchall()}
        for name, declaration in (
            ("text_model", "TEXT NOT NULL DEFAULT ''"),
            ("video_model", "TEXT NOT NULL DEFAULT ''"),
            ("continuity_bible", "TEXT NOT NULL DEFAULT '{}'"),
        ):
            if name not in existing:
                connection.execute("ALTER TABLE jobs ADD COLUMN {} {}".format(name, declaration))


def get_job(job_id: str) -> Optional[sqlite3.Row]:
    with connect_db() as connection:
        return connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def update_job(job_id: str, **fields: Any) -> None:
    fields["updated_at"] = now_iso()
    columns = ", ".join("{} = ?".format(key) for key in fields)
    values = list(fields.values()) + [job_id]
    with connect_db() as connection:
        connection.execute("UPDATE jobs SET {} WHERE id = ?".format(columns), values)


def public_job(row: sqlite3.Row) -> Dict[str, Any]:
    value = dict(row)
    scenes = json.loads(value.pop("scenes") or "[]")
    value["continuity_bible"] = json.loads(value.get("continuity_bible") or "{}")
    value.pop("source_script", None)
    for index, scene in enumerate(scenes):
        clip_path = scene.pop("video_path", None)
        if clip_path:
            scene["clip_url"] = "/api/jobs/{}/scenes/{}/video".format(value["id"], index)
    if value["video_path"]:
        value["video_url"] = "/api/jobs/{}/video".format(value["id"])
        value["download_url"] = "/api/jobs/{}/video?download=1".format(value["id"])
        credits_path = VIDEO_DIR / "{}.credits.txt".format(value["id"])
        value["credits_url"] = "/api/jobs/{}/credits".format(value["id"]) if credits_path.is_file() else None
    else:
        value["video_url"] = None
        value["download_url"] = None
        value["credits_url"] = None
    value["scenes"] = scenes
    return value


def request_openrouter(endpoint: str, payload: Dict[str, Any], timeout: int = 180) -> bytes:
    raw, _ = OpenRouterClient(timeout=timeout).request("POST", endpoint, payload, timeout)
    return raw


def request_text_model(model: str, payload: Dict[str, Any], timeout: int = 180) -> bytes:
    """Send a chat request to the provider named in the model prefix."""
    if model.startswith("groq:"):
        api_key = os.getenv("GROQ_API_KEY", "").strip()
        client = OpenRouterClient(
            api_key=api_key, timeout=timeout,
            base_url="https://api.groq.com/openai/v1", provider_name="Groq",
        )
        request_payload = dict(payload)
        request_payload["model"] = model[len("groq:"):]
        raw, _ = client.request("POST", "chat/completions", request_payload, timeout)
        return raw
    return request_openrouter("chat/completions", payload, timeout)


def configured_text_models() -> List[str]:
    """Use the selected provider; auto mode prefers Groq then OpenRouter."""
    preference = os.getenv("TEXT_PROVIDER", "auto").strip().lower()
    models: List[str] = []
    if preference in {"auto", "groq"} and os.getenv("GROQ_API_KEY", "").strip():
        primary = os.getenv("GROQ_TEXT_MODEL", "openai/gpt-oss-120b").strip()
        fallbacks = os.getenv("GROQ_TEXT_FALLBACK_MODELS", "qwen/qwen3.8-27b").split(",")
        models.extend("groq:" + value.strip() for value in [primary, *fallbacks] if value.strip())
    if preference in {"auto", "openrouter"} and os.getenv("OPENROUTER_API_KEY", "").strip():
        primary = os.getenv("OPENROUTER_TEXT_MODEL", "google/gemma-4-26b-a4b-it:free")
        fallbacks = os.getenv(
            "OPENROUTER_TEXT_FALLBACK_MODELS",
            "google/gemma-4-31b-it:free,nvidia/nemotron-3.5-lightning:free,nvidia/nemotron-3-ultra-550b-a55b:free,nvidia/nemotron-3.5-super-vl:free,liquid/lfm-3-1.7b:free,openrouter/free",
        )
        models.extend(value.strip() for value in [primary, *fallbacks.split(",")] if value.strip())
    return list(dict.fromkeys(models))


def parse_model_json(content: Any) -> Dict[str, Any]:
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("The text provider returned no script text. The hosted text API may be busy; retry the generation.")
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", content, re.S)
        if not match:
            raise RuntimeError("The hosted text API did not return a usable script. Try again.")
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            raise RuntimeError("The hosted text API returned invalid script data. Try again.")


SCENE_RENDER_CHOICES = {
    "subject": {"people", "camera", "car", "food", "building", "nature", "chart", "object", "unknown"},
    "environment": {"interior", "urban", "courtyard", "castle", "church", "nature", "coast", "space", "studio", "road", "kitchen", "laboratory", "unknown"},
    "action": {"stand", "walk", "run", "enter", "exit", "gather", "drive", "fight", "reach", "lift", "throw", "assemble", "gesture", "observe", "talk", "demonstrate", "unknown"},
    "camera_move": {"push_in", "pan_left", "pan_right", "track", "orbit", "static"},
    "weather": {"clear", "rain", "storm", "snow", "fog", "none"},
    "lighting": {"day", "night", "warm", "cool", "dramatic"},
}


def normalize_render_plan(value: Any) -> Dict[str, str]:
    source = value if isinstance(value, dict) else {}
    result: Dict[str, str] = {}
    defaults = {"subject": "unknown", "environment": "unknown", "action": "unknown", "camera_move": "static", "weather": "none", "lighting": "day"}
    for key, choices in SCENE_RENDER_CHOICES.items():
        candidate = str(source.get(key, defaults[key])).strip().lower().replace(" ", "_")
        result[key] = candidate if candidate in choices else defaults[key]
    result["focus"] = str(source.get("focus") or "").strip()[:180]
    return result


def generate_scene_programs(models: List[str], scenes: List[Dict[str, Any]], video_format: str,
                           story_context: Optional[Dict[str, Any]] = None) -> Tuple[Dict[int, str], str, List[str]]:
    """Generate compact, validated drawing programs one scene at a time."""
    scene_cards = [{
        "scene_number": scene["scene_number"],
        "visual": scene.get("visual", ""),
        "narration": scene.get("narration", ""),
        "dialogue": scene.get("dialogue", ""),
        "characters": scene.get("characters", []),
        "props": scene.get("props", []),
        "camera": scene.get("camera", ""),
        "continuity_from_previous": scene.get("continuity_from_previous", ""),
        "continuity_after": scene.get("continuity_after", ""),
    } for scene in scenes]
    errors: List[str] = []
    programs: Dict[int, str] = {}
    model_used = ""
    unavailable_models = set()
    for scene in scene_cards:
        scene_number = int(scene["scene_number"])
        prompt = (
            "Draw only scene {} as a polished flat 2D cartoon. Return only 1-8 valid scene.shape statements, one per line, plus at most one scene.motion statement. Prefer 4-8 shapes when they help explain the shot; a clear close-up or single artifact may use 1-3. Do not return JSON, quotes around the whole code, explanation, or markdown. "
            "Examples: scene.shape(kind=\"ellipse\", id=\"hero-head\", x=0.40, y=0.18, width=0.20, height=0.20, fill=\"#F2C99B\", stroke=\"#29223A\"); "
            "scene.shape(kind=\"rect\", id=\"hero-body\", x=0.38, y=0.38, width=0.24, height=0.30, fill=\"#55AADD\", stroke=\"#29223A\"); "
            "scene.shape(kind=\"line\", id=\"hero-arm\", x=0.42, y=0.44, x2=0.28, y2=0.34, fill=\"#F2C99B\", stroke=\"#29223A\"). "
            "Example motion: scene.motion(target=\"star-1\", property=\"y\", start=0.18, end=0.24). "
            "Use bold dark outlines, flat cheerful fills, simple shapes, and a clear composition. Draw only subjects that fit this specific shot: an artifact, setting, building, landscape, or close-up may have no person. Never force the same generic mascot into every scene. When a named character appears, keep their design consistent with the continuity notes. Include distinctive story details and the action described in this scene. "
            "Shape kind must be exactly rect, ellipse, line, triangle, polygon, or text; never use rectangle. Each shape needs a unique id, fill, dark stroke, and normalized x/y coordinates from 0 to 1. Rectangles, ellipses, and triangles also need width and height. Lines need x,y,x2,y2; do not use x1 or y1. Polygons need points=[[x,y],[x,y],[x,y]]. Do not use stroke_width or extra arguments. Motion start/end are absolute normalized positions. "
            "Keep important artwork in the upper 80 percent of the frame. No gradients, texture, photorealism, letters, captions, imports, variables, or any code outside the scene.shape/scene.motion DSL. Scene {} of {}.\n"
            .format(scene_number, scene_number, len(scene_cards))
            + json.dumps({"story_context": story_context or {}, "scene": scene}, ensure_ascii=False)
        )
        accepted = False
        for model in models:
            if model in unavailable_models:
                continue
            try:
                raw = request_text_model(model, {
                    "model": model,
                    "messages": [
                        {"role": "system", "content": "You are a concise vector cartoon illustrator. Output only valid scene drawing DSL statements."},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.2,
                    "max_tokens": 750,
                }, timeout=120)
                response = json.loads(raw.decode("utf-8"))
                choices = response.get("choices") or []
                message = (choices[0].get("message") or {}) if choices else {}
                content = message.get("content")
                if isinstance(content, list):
                    content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
                code = content if isinstance(content, str) else ""
                code = code.strip()
                if code.startswith("{"):
                    try:
                        result = parse_model_json(code)
                        code = str(result.get("python_scene_code") or "")
                    except RuntimeError:
                        pass
                code = re.sub(r"^```(?:python)?\s*|\s*```$", "", code, flags=re.I).strip()
                if code and not code.splitlines()[0].startswith("scene."):
                    code = "\n".join(line.strip().lstrip("-•* ") for line in code.splitlines() if line.strip().lstrip("-•* ").startswith("scene."))
                normalized_lines = []
                for line in code.splitlines():
                    line = re.sub(r'kind=("|\')rectangle\1', r'kind=\1rect\1', line)
                    if re.search(r'kind=("|\')line\1', line):
                        line = re.sub(r"\bx1\s*=", "x=", line)
                        line = re.sub(r"\by1\s*=", "y=", line)
                        line = re.sub(r"\bstroke_width\s*=\s*[^,)]+,?", "", line)
                    normalized_lines.append(line)
                code = "\n".join(normalized_lines)
                # Keep only individually validated shapes. Optional metadata
                # or a bad motion target must not discard otherwise good art.
                shape_lines: List[str] = []
                shape_ids = set()
                motion_lines: List[str] = []
                statements = [part.strip().rstrip(";").strip()
                              for line in code.splitlines() for part in line.split(";") if part.strip()]
                for statement in statements:
                    if statement.startswith("scene.shape("):
                        parsed_shape = ScenePythonProgramParser.parse(statement)
                        if len(parsed_shape) != 1 or parsed_shape[0].get("method") != "shape":
                            continue
                        identity = str((parsed_shape[0].get("kwargs") or {}).get("id", ""))
                        if identity and identity not in shape_ids:
                            shape_ids.add(identity)
                            shape_lines.append(statement)
                    elif statement.startswith("scene.motion("):
                        motion_lines.append(statement)
                code = "\n".join(shape_lines)
                for motion in motion_lines:
                    candidate = code + "\n" + motion
                    if ScenePythonProgramParser.parse(candidate):
                        code = candidate
                parsed = ScenePythonProgramParser.parse(code)
                shape_count = sum(command.get("method") == "shape" for command in parsed)
                if not 1 <= shape_count <= 12:
                    raise RuntimeError("Scene {} returned no valid drawing shapes.".format(scene_number))
                programs[scene_number] = code
                model_used = str(response.get("model") or model)
                accepted = True
                break
            except Exception as exc:
                errors.append("scene {} {}: {}".format(scene_number, model, str(exc)[:140]))
        if not accepted:
            continue
    return programs, model_used, errors


def generate_script(job: sqlite3.Row) -> Dict[str, Any]:
    models = configured_text_models()
    frame = "vertical 9:16" if job["format"] == "shorts" else "landscape 16:9"
    if job["source"] == "script":
        source_script = job["source_script"] if "source_script" in job.keys() else job.get("script", "")
        brief = (
            "Adapt this user-provided screenplay to a {} video. Treat it as source of truth. Preserve named characters, "
            "event order, important physical actions, and dialogue. Split it into 6-20 discrete shots. For every shot, "
            "describe visible action, camera, characters, props, continuity entering the shot, and continuity leaving it. "
            "Do not turn stage directions into spoken voiceover. Keep the spoken script faithful and complete.\n\n{}"
        ).format(frame, source_script)
    else:
        brief = "Create an original, engaging {} script about this topic: {}. Niche: {}.".format(frame, job["topic"] or job["niche"], job["niche"])
    duration_guidance = (
        "Keep the supplied screenplay's intended duration and pacing; do not force it into a shorter target."
        if job["source"] == "script"
        else "Aim for 35-55 seconds for Shorts or 90-150 seconds for landscape."
    )
    scene_guidance = (
        "For a supplied screenplay, preserve its action beats in 6-20 scenes."
        if job["source"] == "script"
        else ("For a newly generated Shorts story, use 5-8 scenes." if job["format"] == "shorts" else "For a newly generated landscape story, use 12-20 scenes so the clip sequence can cover the longer narration.")
    )
    prompt = (
        "Create a creator video package and production-ready storyboard. Use clear spoken English, "
        "no unsupported statistics or fabricated citations, and a hook. {} {} Return ONLY valid JSON "
        'with keys "title" (string), "full_script" (string), "continuity_bible" (object), and "scenes" (array). '
        'Each scene must include "narration", "dialogue", "visual", "camera", "characters", "props", '
        '"continuity_from_previous", "continuity_after", integer "duration" (5-8 seconds), and a "render_plan" object. '
        'render_plan is NOT executable code. It must contain exactly the scene intent fields: subject (people/camera/car/food/building/nature/chart/object/unknown), '
        'environment (interior/urban/courtyard/castle/church/nature/coast/space/studio/road/kitchen/laboratory/unknown), '
        'action (stand/walk/run/enter/exit/gather/drive/fight/reach/lift/throw/assemble/gesture/observe/talk/demonstrate/unknown), '
        'camera_move (push_in/pan_left/pan_right/track/orbit/static), weather (clear/rain/storm/snow/fog/none), '
        'lighting (day/night/warm/cool/dramatic), and focus (short plain-language description). Choose values from the visible action, not incidental words in dialogue. '
        'continuity_bible must include "visual_style", "setting", "characters", and "props". '
        "Make each scene one clear shot with one main action. Carry character appearance, location, lighting, "
        "prop ownership/state, and screen direction consistently across adjacent scenes. Keep the story events "
        "and dialogue aligned scene by scene.\n\n"
        .format(duration_guidance, scene_guidance)
        + brief
    )
    errors = []
    for candidate_model in models:
        try:
            raw = request_text_model(candidate_model, {
                "model": candidate_model,
                "messages": [
                    {"role": "system", "content": "You are a thoughtful YouTube scriptwriter. Follow the requested JSON shape exactly."},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.75,
                "max_tokens": 3000 if job["format"] == "shorts" else 5000,
            })
            response = json.loads(raw.decode("utf-8"))
            choices = response.get("choices", [])
            if not choices:
                raise RuntimeError("OpenRouter returned no script choices.")
            message = choices[0].get("message") or {}
            content = message.get("content")
            if isinstance(content, list):
                content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
            result = parse_model_json(content)
            scenes = result.get("scenes")
            if not isinstance(scenes, list) or not scenes:
                raise RuntimeError("The generated script did not include any video scenes.")
            normalized_scenes = []
            for index, scene in enumerate(scenes[:20]):
                if isinstance(scene, dict) and (scene.get("narration") or scene.get("dialogue")):
                    try:
                        scene_duration = int(scene.get("duration", 6))
                    except (TypeError, ValueError):
                        scene_duration = 6
                    normalized_scenes.append({
                        "scene_number": index + 1,
                        "narration": str(scene.get("narration") or scene.get("dialogue", "")).strip()[:1200],
                        "dialogue": str(scene.get("dialogue", "")).strip()[:1600],
                        "visual": str(scene.get("visual", "")).strip()[:1200],
                        "camera": str(scene.get("camera", "")).strip()[:500],
                        "characters": scene.get("characters", []),
                        "props": scene.get("props", []),
                        "continuity_from_previous": str(scene.get("continuity_from_previous", "")).strip()[:500],
                        "continuity_after": str(scene.get("continuity_after", "")).strip()[:500],
                        "render_plan": normalize_render_plan(scene.get("render_plan")),
                        "python_scene_code": "",
                        "scene_code_source": "pending",
                        "duration": max(2, min(10, scene_duration)),
                        "status": "planned",
                    })
            if not normalized_scenes:
                raise RuntimeError("The generated script did not include usable scene narration.")
            code_by_number, code_model, code_errors = generate_scene_programs(
                models, normalized_scenes, job["format"], {
                    "topic": job["topic"],
                    "niche": job["niche"],
                    "visual_continuity": result.get("continuity_bible", {}),
                },
            )
            missing_code = []
            for scene in normalized_scenes:
                code = code_by_number.get(scene["scene_number"], "")
                scene["python_scene_code"] = code
                scene["scene_code_source"] = "free_text_model" if code else "unavailable"
                if not code:
                    missing_code.append(str(scene["scene_number"]))
            full_script = str(result.get("full_script", "")).strip()
            if not full_script:
                full_script = "\n\n".join(scene["narration"] for scene in normalized_scenes)
            if missing_code:
                raise RuntimeError("Hosted text API could not draw scene(s) {}. {}".format(
                    ", ".join(missing_code), " | ".join(code_errors[-3:])
                ))
            return {
                "title": str(result.get("title") or job["topic"] or "{} video".format(job["niche"])).strip()[:180],
                "full_script": full_script,
                "scenes": normalized_scenes,
                "continuity_bible": result.get("continuity_bible") if isinstance(result.get("continuity_bible"), dict) else {},
                "model": response.get("model", candidate_model),
                "scene_code_model": code_model,
                "warning": "",
            }
        except (RuntimeError, ValueError, TypeError, KeyError) as exc:
            message = str(exc)[:180]
            errors.append("{}: {}".format(candidate_model, message))
            if "free-models-per-day" in message.lower():
                break
    raise RuntimeError("Hosted text providers could not create a valid storyboard. " + " | ".join(errors[-4:]))


def create_voiceover(script: str, output_path: Path) -> Optional[str]:
    model = os.getenv("OPENROUTER_TTS_MODEL", "fish-audio/s2.1-pro-free:free")
    payload: Dict[str, Any] = {"model": model, "input": script[:12000], "response_format": "mp3"}
    voice = os.getenv("OPENROUTER_TTS_VOICE", "").strip()
    if voice:
        payload["voice"] = voice
    audio = request_openrouter("audio/speech", payload, timeout=240)
    if not audio or audio[:1] == b"{":
        raise RuntimeError("OpenRouter returned an error instead of audio.")
    output_path.write_bytes(audio)
    return None


def process_job(job_id: str) -> None:
    lock = locks.setdefault(job_id, threading.Lock())
    if not lock.acquire(blocking=False):
        return
    try:
        row = get_job(job_id)
        if not row:
            return
        update_job(job_id, status="processing", stage="Preparing your scene plan", progress=4)
        if row["title"] and json.loads(row["scenes"] or "[]"):
            generated = {
                "title": row["title"],
                "full_script": row["generated_script"],
                "scenes": json.loads(row["scenes"] or "[]"),
                "continuity_bible": json.loads(row["continuity_bible"] or "{}"),
                "model": row["text_model"] or row["model"],
            }
        else:
            generated = generate_script(row)
        if any(not str(scene.get("python_scene_code") or "").strip() for scene in generated.get("scenes", [])):
            models = configured_text_models()
            if models:
                missing_scenes = [scene for scene in generated["scenes"]
                                  if not str(scene.get("python_scene_code") or "").strip()]
                update_job(job_id, stage="Generating missing cartoon drawing instructions", progress=10)
                code_by_number, code_model, code_errors = generate_scene_programs(
                    models, missing_scenes, row["format"], {
                        "topic": row["topic"],
                        "niche": row["niche"],
                        "visual_continuity": generated.get("continuity_bible", {}),
                    },
                )
                for scene in generated["scenes"]:
                    code = code_by_number.get(int(scene.get("scene_number", 0)), "")
                    if code:
                        scene["python_scene_code"] = code
                        scene["scene_code_source"] = "free_text_model"
                if code_model:
                    generated["scene_code_model"] = code_model
                if code_errors:
                    generated["warning"] = "Drawing-code retries: " + " | ".join(code_errors[-3:])
        missing = [str(s.get("scene_number", "?")) for s in generated.get("scenes", []) if not str(s.get("python_scene_code") or "").strip()]
        if missing:
            raise RuntimeError("Hosted text model did not create valid art for scene(s) {}. {}".format(", ".join(missing), " | ".join(code_errors[-3:]) if 'code_errors' in locals() else "Retry the storyboard."))
        update_job(job_id, stage="Preparing voiceover", progress=8, title=generated["title"],
                   generated_script=generated["full_script"], scenes=json.dumps(generated["scenes"]),
                   continuity_bible=json.dumps(generated.get("continuity_bible", {})),
                   text_model=generated["model"], model=generated["model"])
        current = get_job(job_id)
        if not current:
            raise RuntimeError("This video job could not be found.")
        video_path = VIDEO_DIR / "{}.mp4".format(job_id)
        voice_path = VIDEO_DIR / "{}-voice.mp3".format(job_id)
        audio_warning = create_voiceover(generated["full_script"], voice_path)
        aspect = current["aspect_ratio"]
        def clip_progress(index: int, total: int, message: str) -> None:
            update_job(job_id, stage=message, progress=12 + int(73 * index / total))
        update_job(job_id, stage="Drawing cartoon scenes from the approved storyboard", progress=10)
        voice_file = Path(voice_path) if voice_path.is_file() else None
        scenes, video_model, warning, _credits_path = ImageMotionRenderer().render(
            job_id=job_id,
            scenes=generated["scenes"],
            output_dir=VIDEO_DIR,
            video_path=video_path,
            voice_path=voice_file,
            resolution=current["resolution"],
            aspect_ratio=aspect,
            progress=clip_progress,
            bible=generated.get("continuity_bible", {}),
        )
        if audio_warning and audio_warning not in (warning or ""):
            warning = "{} {}".format(warning or "", audio_warning).strip()
        if generated.get("warning"):
            warning = "{} {}".format(warning or "", generated["warning"]).strip()
        update_job(job_id, stage="Editing generated scenes together", progress=90, video_model=video_model)
        update_job(job_id, status="completed", stage="Video ready", progress=100,
                   video_path=str(video_path), warning=warning or "", scenes=json.dumps(scenes),
                   video_model=video_model)
    except Exception as exc:
        update_job(job_id, status="failed", stage="Could not finish this video", error=str(exc)[:1000], progress=100)
    finally:
        lock.release()


@app.on_event("startup")
def startup() -> None:
    init_db()
    with connect_db() as connection:
        queued = connection.execute("SELECT id FROM jobs WHERE status IN ('queued','processing')").fetchall()
    for row in queued:
        update_job(row["id"], status="queued", stage="Queued for generation", progress=0, error="")
        pool.submit(process_job, row["id"])


@app.get("/api/health")
def health() -> Dict[str, Any]:
    preference = os.getenv("TEXT_PROVIDER", "auto").strip().lower()
    active_provider = "Groq / OpenRouter API" if configured_text_models() else "No hosted text API configured"
    return {
        "status": "ok",
        "api_keys_ready": has_required_api_key(),
        "required_api_keys": ["OPENROUTER_API_KEY"],
        "openrouter_configured": has_required_api_key(),
        "groq_configured": bool(os.getenv("GROQ_API_KEY", "").strip()),
        "text_provider": active_provider,
        "video_renderer": "Model-authored cartoon drawing programs, animated with Python/FFmpeg",
    }


@app.post("/api/cpu-pipeline/jobs", status_code=202)
def create_cpu_pipeline_job(payload: CpuPipelineRequest) -> Dict[str, Any]:
    request_data = payload.model_dump()
    request_data["title"] = request_data["title"].strip()
    request_data["script"] = request_data["script"].strip()
    return cpu_cartoon.create_job(request_data, VIDEO_DIR / "cpu-cartoon", generate_animation_art)


def generate_animation_art(payload: Dict[str, Any], narrations: List[str]) -> List[Dict[str, Any]]:
    """Ask the configured text model for safe, scene-specific drawing DSL."""
    scenes = [{
        "scene_number": index,
        "narration": line,
        "dialogue": "",
        "visual": line,
        "characters": [],
        "props": [],
        "camera": "Choose a shot size and framing that best show this narration.",
        "continuity_from_previous": "Keep only recurring named people and objects visually consistent.",
        "continuity_after": "Lead naturally into the next narrated event.",
        "render_plan": {},
    } for index, line in enumerate(narrations, 1)]
    scripts = "\n".join(narrations)
    programs, _model, _errors = generate_scene_programs(
        configured_text_models(), scenes, payload["format"],
        {"title": payload["title"], "complete_script": scripts, "visual_style": payload["style"],
         "rule": "Illustrate each narrated beat specifically; do not invent facts or force a recurring generic character."},
    )
    missing = [scene["scene_number"] for scene in scenes if scene["scene_number"] not in programs]
    if missing:
        detail = " | ".join(_errors[-3:])
        raise RuntimeError(
            "The configured hosted text API could not illustrate scene(s) {}. Check your API provider configuration and retry. {}".format(
                ", ".join(str(number) for number in missing), detail
            )
        )
    for scene in scenes:
        scene["python_scene_code"] = programs.get(scene["scene_number"], "")
    return scenes


@app.get("/api/cpu-pipeline/jobs/{job_id}")
def cpu_pipeline_status(job_id: str) -> Dict[str, Any]:
    try:
        job_id = str(uuid.UUID(job_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="CPU animation job not found.") from exc
    job = cpu_cartoon.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="CPU animation job not found.")
    if job.get("video_path"):
        job["video_url"] = "/api/cpu-pipeline/jobs/{}/video".format(job_id)
    return job


@app.get("/api/cpu-pipeline/jobs/{job_id}/video")
def cpu_pipeline_video(job_id: str, download: int = 0) -> FileResponse:
    try:
        job_id = str(uuid.UUID(job_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="CPU animation job not found.") from exc
    job = cpu_cartoon.get_job(job_id)
    path = Path(job.get("video_path", "")) if job else Path()
    if not job or job.get("status") != "completed" or not path.is_file():
        raise HTTPException(status_code=404, detail="The CPU animation is not ready.")
    filename = re.sub(r"[^a-zA-Z0-9-]+", "-", job.get("title", "animation")).strip("-")[:80] or "animation"
    return FileResponse(str(path), media_type="video/mp4", filename=filename + ".mp4" if download else None)


@app.post("/api/storyboards")
def create_storyboard(payload: StoryboardRequest) -> Dict[str, Any]:
    if payload.source == "script" and not payload.script.strip():
        raise HTTPException(status_code=422, detail="Paste a script or choose topic generation.")
    if payload.source == "generate" and not payload.topic.strip():
        raise HTTPException(status_code=422, detail="Add a topic so CreatorAI can write a script.")
    if not configured_text_models():
        raise HTTPException(status_code=503, detail="No hosted text API key is configured. Add GROQ_API_KEY or OPENROUTER_API_KEY to .env and restart CreatorAI.")
    try:
        plan = generate_script(payload.model_dump())
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)[:1000]) from exc
    return plan


@app.post("/api/jobs", status_code=202)
def create_job(payload: CreateJob) -> Dict[str, Any]:
    if payload.source == "script" and not payload.script.strip():
        raise HTTPException(status_code=422, detail="Paste a script or choose AI script generation.")
    if payload.source == "generate" and not payload.topic.strip():
        raise HTTPException(status_code=422, detail="Add a topic so CreatorAI can write a script for your niche.")
    if payload.scenes and any(len(str(scene.get("visual", ""))) > 1200 for scene in payload.scenes):
        raise HTTPException(status_code=422, detail="Each scene visual description must be 1,200 characters or fewer.")
    if payload.scenes and any(not str(scene.get("visual", "")).strip() for scene in payload.scenes):
        raise HTTPException(status_code=422, detail="Add a clear visible action to every scene before rendering.")
    job_id = str(uuid.uuid4())
    timestamp = now_iso()
    aspect = payload.aspect_ratio or ("9:16" if payload.format == "shorts" else "16:9")
    with connect_db() as connection:
        connection.execute("""
            INSERT INTO jobs (id,niche,topic,source,source_script,format,resolution,aspect_ratio,status,stage,progress,title,generated_script,scenes,text_model,continuity_bible,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (job_id, payload.niche.strip(), payload.topic.strip(), payload.source, payload.script, payload.format,
              payload.resolution, aspect, "queued", "Queued for generation", 0, payload.title,
              payload.generated_script, json.dumps(payload.scenes), payload.text_model,
              json.dumps(payload.continuity_bible), timestamp, timestamp))
    locks[job_id] = threading.Lock()
    pool.submit(process_job, job_id)
    return public_job(get_job(job_id))  # type: ignore[arg-type]


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str) -> Dict[str, Any]:
    row = get_job(job_id)
    if not row:
        raise HTTPException(status_code=404, detail="Video job not found.")
    return public_job(row)


@app.get("/api/jobs/{job_id}/video")
def download_video(job_id: str, download: int = 0) -> FileResponse:
    row = get_job(job_id)
    if not row or row["status"] != "completed" or not row["video_path"]:
        raise HTTPException(status_code=404, detail="This video is not ready yet.")
    path = Path(row["video_path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="The generated video file is missing.")
    safe_name = re.sub(r"[^a-zA-Z0-9-]+", "-", row["title"]).strip("-")[:80] or "creatorai-video"
    return FileResponse(str(path), media_type="video/mp4", filename="{}.mp4".format(safe_name) if download else None)


@app.get("/api/jobs/{job_id}/credits")
def download_image_credits(job_id: str) -> FileResponse:
    row = get_job(job_id)
    if not row or row["status"] != "completed":
        raise HTTPException(status_code=404, detail="Image credits are not ready yet.")
    path = VIDEO_DIR / "{}.credits.txt".format(job_id)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="This video has no external image credits file.")
    return FileResponse(str(path), media_type="text/plain", filename="image-credits.txt")


@app.get("/api/jobs/{job_id}/scenes/{scene_index}/video")
def download_scene_video(job_id: str, scene_index: int) -> FileResponse:
    row = get_job(job_id)
    if not row or row["status"] != "completed":
        raise HTTPException(status_code=404, detail="Generated scene clips are not ready yet.")
    scenes = json.loads(row["scenes"] or "[]")
    if scene_index < 0 or scene_index >= len(scenes):
        raise HTTPException(status_code=404, detail="Scene clip not found.")
    path = Path(scenes[scene_index].get("video_path", ""))
    if not path.is_file():
        raise HTTPException(status_code=404, detail="The generated scene clip is missing.")
    return FileResponse(str(path), media_type="video/mp4")


app.mount("/", StaticFiles(directory=str(ROOT / "frontend"), html=True, check_dir=False), name="frontend")
