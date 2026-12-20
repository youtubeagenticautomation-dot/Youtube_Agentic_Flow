"""Independent CPU-only cartoon render pipeline used by Animation Lab."""

from __future__ import annotations

import math
import json
import os
import subprocess
import tempfile
import threading
import uuid
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont
from backend.production import ProceduralSceneArtwork, ScenePythonProgramParser


PIPELINE_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cpu-cartoon")
JOBS: Dict[str, Dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()
def _font(size: int) -> ImageFont.ImageFont:
    for candidate in (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "DejaVuSans-Bold.ttf",
    ):
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _make_natural_voice(path: Path, text: str) -> None:
    """Use the same configurable OpenRouter TTS provider as Content Studio."""
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY is required for narration. Add it to .env and restart CreatorAI.")
    payload: Dict[str, Any] = {
        "model": os.getenv("OPENROUTER_TTS_MODEL", "fish-audio/s2.1-pro-free:free"),
        "input": text[:12000],
        "response_format": "mp3",
    }
    voice = os.getenv("OPENROUTER_TTS_VOICE", "").strip()
    if voice:
        payload["voice"] = voice
    request = Request(
        "https://openrouter.ai/api/v1/audio/speech",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer {}".format(api_key), "Content-Type": "application/json", "X-Title": "CreatorAI Animation Lab"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=240) as response:
            audio = response.read()
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError("Natural voice provider returned HTTP {}: {}".format(exc.code, detail)) from exc
    except URLError as exc:
        raise RuntimeError("Could not reach the natural voice provider: {}".format(exc.reason)) from exc
    if not audio or audio[:1] == b"{":
        raise RuntimeError("Natural voice provider returned an error instead of audio.")
    path.write_bytes(audio)


def _add_narration_caption(path: Path, narration: str) -> None:
    with Image.open(path) as source:
        image = source.convert("RGBA")
    draw = ImageDraw.Draw(image, "RGBA")
    width, height = image.size
    pad = int(width * .045)
    band_height = int(height * .14)
    top = height - band_height - pad
    draw.rounded_rectangle((pad, top, width - pad, height - pad), radius=max(8, int(width * .025)), fill=(17, 24, 48, 232))
    size = max(15, int(width * .032))
    font = _font(size)
    max_width = width - pad * 2 - 28
    lines: List[str] = []
    current = ""
    for word in narration.split():
        candidate = (current + " " + word).strip()
        if current and draw.textbbox((0, 0), candidate, font=font)[2] > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    line_height = size + 4
    y = top + max(8, (band_height - min(2, len(lines)) * line_height) // 2)
    for line in lines[:2]:
        draw.text((pad + 14, y), line, fill=(255, 255, 255, 255), font=font)
        y += line_height
    image.convert("RGB").save(path, "JPEG", quality=92, optimize=True)


def _render(job_id: str, payload: Dict[str, Any], output_dir: Path, art_generator=None) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / (job_id + ".mp4")
    try:
        narrations = [line.strip() for line in payload["script"].splitlines() if line.strip()]
        if not narrations:
            narrations = [payload["script"].strip()]
        with JOBS_LOCK:
            JOBS[job_id].update(status="processing", stage="Planning story-specific illustrations", progress=5)
        scenes = []
        if art_generator:
            try:
                scenes = art_generator(payload, narrations)
            except Exception as exc:
                raise RuntimeError("Could not create story-specific scene art: {}".format(str(exc)[:500])) from exc
        if len(scenes) != len(narrations):
            raise RuntimeError("The scene illustrator did not return one visual plan per narration line.")
        if not art_generator:
            raise RuntimeError("A configured text model is required to illustrate scene narration.")
        payload["scenes"] = scenes
        width, height = (720, 1280) if payload["format"] == "shorts" else (1280, 720)
        frame_width, frame_height = (360, 640) if payload["format"] == "shorts" else (640, 360)
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        artwork = ProceduralSceneArtwork()
        with tempfile.TemporaryDirectory(prefix="cpu-cartoon-") as temp:
            work = Path(temp)
            clips: List[Path] = []
            for index, scene in enumerate(scenes, 1):
                narration = str(scene.get("narration") or "").strip()
                with JOBS_LOCK:
                    JOBS[job_id].update(stage="Rendering scene {} of {}".format(index, len(scenes)), progress=10 + int(75 * (index - 1) / len(scenes)))
                voice = work / "voice-{:02d}.mp3".format(index)
                clip = work / "clip-{:02d}.mp4".format(index)
                _make_natural_voice(voice, narration)
                audio = work / "audio-{:02d}.wav".format(index)
                subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(voice), "-ac", "1", "-ar", "22050", "-c:a", "pcm_s16le", str(audio)], check=True, capture_output=True, timeout=120)
                with wave.open(str(audio), "rb") as audio_file:
                    audio_duration = audio_file.getnframes() / float(audio_file.getframerate())
                frame_count = max(36, int(math.ceil((audio_duration + 0.45) * 24)))
                frames_dir = work / "frames-{:02d}".format(index)
                frames_dir.mkdir()
                for frame_index in range(frame_count):
                    still = frames_dir / "frame-{:06d}.jpg".format(frame_index + 1)
                    scene = payload["scenes"][index - 1]
                    commands = ScenePythonProgramParser.parse(scene.get("python_scene_code"))
                    shape_count = sum(command.get("method") == "shape" for command in commands)
                    if not 1 <= shape_count <= 12:
                        commands = []
                    scene_render_dict = {
                        "scene_number": index,
                        "visual": scene.get("visual") or narration,
                        "narration": narration,
                        "dialogue": scene.get("dialogue", ""),
                        "characters": scene.get("characters", []),
                        "props": scene.get("props", []),
                        "camera": scene.get("camera", "Cinematic shot with clear story action."),
                        "continuity_from_previous": scene.get("continuity_from_previous", ""),
                        "continuity_after": scene.get("continuity_after", ""),
                        "render_plan": scene.get("render_plan", {}),
                        "_render_program": commands,
                    }
                    artwork.render(scene_render_dict, index - 1, len(payload["scenes"]), frame_width, frame_height,
                                   still, frame_index / max(1, frame_count - 1))
                    _add_narration_caption(still, narration)
                command = [
                    ffmpeg, "-y", "-loglevel", "error", "-framerate", "24", "-i", str(frames_dir / "frame-%06d.jpg"),
                    "-i", str(audio), "-vf", "scale={}:{}:flags=lanczos,format=yuv420p".format(width, height),
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-c:a", "aac", "-b:a", "128k",
                    "-af", "apad=pad_dur=0.35", "-r", "24", "-shortest", "-movflags", "+faststart", str(clip),
                ]
                subprocess.run(command, check=True, capture_output=True, timeout=300)
                clips.append(clip)
            concat = work / "concat.txt"
            concat.write_text("".join("file '{}'\n".format(clip.as_posix().replace("'", "'\\''")) for clip in clips), encoding="utf-8")
            subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", "-movflags", "+faststart", str(target)], check=True, capture_output=True, timeout=300)
        with JOBS_LOCK:
            JOBS[job_id].update(status="completed", stage="Video ready", progress=100, video_path=str(target))
    except Exception as exc:
        target.unlink(missing_ok=True)
        with JOBS_LOCK:
            JOBS[job_id].update(status="failed", stage="Stopped", error=str(exc)[:800])


def create_job(payload: Dict[str, Any], output_dir: Path, art_generator=None) -> Dict[str, Any]:
    job_id = str(uuid.uuid4())
    record = {"id": job_id, "status": "queued", "stage": "Queued for CPU rendering", "progress": 0,
              "title": payload["title"], "format": payload["format"], "style": payload["style"],
              "error": ""}
    with JOBS_LOCK:
        JOBS[job_id] = record
    PIPELINE_POOL.submit(_render, job_id, payload, output_dir, art_generator)
    return dict(record)


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        return dict(job) if job else None
