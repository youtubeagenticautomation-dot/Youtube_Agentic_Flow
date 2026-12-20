"""Object-oriented adapters for free OpenRouter video generation and editing."""

from __future__ import annotations

import base64
import ast
import hashlib
import html as html_lib
import io
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlencode, urlparse
from urllib.request import Request, urlopen

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFilter, ImageFont


class OpenRouterError(RuntimeError):
    """An OpenRouter API request failed or was rejected."""


class ScenePythonProgramParser:
    """Parses a tiny, allowlisted Python drawing DSL; never executes model code."""

    METHODS = {"environment", "character", "prop", "action", "camera", "light", "shape", "motion"}
    SHAPES = {"rect", "ellipse", "line", "triangle", "polygon", "text"}
    MAX_SOURCE = 12000
    MAX_COMMANDS = 48

    @classmethod
    def parse(cls, source: Any) -> List[Dict[str, Any]]:
        if not isinstance(source, str) or not source.strip() or len(source) > cls.MAX_SOURCE:
            return []
        try:
            tree = ast.parse(source, mode="exec")
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return []
        if not tree.body or len(tree.body) > cls.MAX_COMMANDS:
            return []
        commands: List[Dict[str, Any]] = []
        for statement in tree.body:
            if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
                return []
            call = statement.value
            if not isinstance(call.func, ast.Attribute) or not isinstance(call.func.value, ast.Name) or call.func.value.id != "scene":
                return []
            method = call.func.attr
            if method not in cls.METHODS or len(call.args) > 4:
                return []
            try:
                args = [ast.literal_eval(arg) for arg in call.args]
                kwargs = {item.arg: ast.literal_eval(item.value) for item in call.keywords if item.arg is not None}
            except (ValueError, TypeError, SyntaxError):
                return []
            if len(kwargs) != len(call.keywords) or not cls._safe_values(args) or not cls._safe_values(kwargs):
                return []
            if method == "shape":
                kind = str(kwargs.get("kind") or (args[0] if args else ""))
                if args:
                    kwargs["kind"] = kind
                if kind not in cls.SHAPES or not cls._valid_shape(kwargs):
                    return []
            elif method == "motion":
                if kwargs.get("property") not in {"x", "y"} or not cls._unit(kwargs.get("start")) or not cls._unit(kwargs.get("end")):
                    return []
            elif method in {"environment", "character", "prop", "action", "camera", "light"}:
                if not args and not any(isinstance(value, str) and value.strip() for value in kwargs.values()):
                    return []
            commands.append({"method": method, "args": args, "kwargs": kwargs})
        shape_ids = {str((command.get("kwargs") or {}).get("id", "")) for command in commands if command.get("method") == "shape"}
        shape_ids.discard("")
        motion_targets = [str((command.get("kwargs") or {}).get("target", "")) for command in commands if command.get("method") == "motion"]
        if any(not target or target not in shape_ids for target in motion_targets):
            return []
        return commands

    @staticmethod
    def describe(commands: List[Dict[str, Any]]) -> str:
        """Return a compact, plain-language description for image prompts."""
        lines = []
        for command in commands:
            method = command.get("method")
            values = command.get("kwargs") or {}
            if method in {"environment", "character", "prop", "action", "camera", "light"}:
                args = command.get("args") or []
                lines.append("{} {}".format(method, " ".join([*(str(value) for value in args), *(str(value) for value in values.values())])))
            elif method == "shape":
                lines.append("{} {} at {},{} size {},{} color {}".format(
                    values.get("kind", "shape"), values.get("id", ""), values.get("x", ""),
                    values.get("y", ""), values.get("width", ""), values.get("height", ""),
                    values.get("fill", ""),
                ))
        return "; ".join(lines)[:2200]

    @classmethod
    def _valid_shape(cls, values: Dict[str, Any]) -> bool:
        if not isinstance(values.get("id"), str) or not values["id"].strip() or len(values["id"]) > 80:
            return False
        for key in ("x", "y"):
            if not cls._unit(values.get(key)):
                return False
        kind = str(values.get("kind") or "")
        if kind in {"rect", "ellipse", "triangle"}:
            if not cls._unit(values.get("width")) or not cls._unit(values.get("height")):
                return False
        if kind == "line" and not all(cls._unit(values.get(key)) for key in ("x2", "y2")):
            return False
        if kind == "polygon":
            points = values.get("points")
            if not isinstance(points, (list, tuple)) or not 3 <= len(points) <= 20:
                return False
            if any(not isinstance(point, (list, tuple)) or len(point) != 2 or not all(cls._unit(axis) for axis in point) for point in points):
                return False
        if kind == "text" and not isinstance(values.get("text"), str):
            return False
        for key in ("fill", "stroke"):
            color = values.get(key)
            if color is not None and (not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color)):
                return False
        return True

    @staticmethod
    def _unit(value: Any) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1

    @classmethod
    def _safe_values(cls, value: Any, depth: int = 0) -> bool:
        if depth > 5:
            return False
        if value is None or isinstance(value, (str, bool, int, float)):
            return not isinstance(value, str) or len(value) <= 500
        if isinstance(value, (list, tuple)):
            return len(value) <= 40 and all(cls._safe_values(item, depth + 1) for item in value)
        if isinstance(value, dict):
            return len(value) <= 40 and all(isinstance(key, str) and cls._safe_values(item, depth + 1) for key, item in value.items())
        return False


class OpenRouterClient:
    """Small standard-library client shared by storyboard and video services."""

    base_url = "https://openrouter.ai/api/v1/"

    def __init__(self, api_key: Optional[str] = None, timeout: int = 180,
                 base_url: Optional[str] = None, provider_name: str = "OpenRouter") -> None:
        self.api_key = (api_key or os.getenv("OPENROUTER_API_KEY", "")).strip()
        self.timeout = timeout
        self.base_url = (base_url or type(self).base_url).rstrip("/") + "/"
        self.provider_name = provider_name
        if not self.api_key:
            raise OpenRouterError("{} is not configured.".format(provider_name))

    def request(self, method: str, endpoint: str, payload: Optional[Dict[str, Any]] = None,
                timeout: Optional[int] = None) -> Tuple[bytes, str]:
        url = endpoint if endpoint.startswith("https://") else urljoin(self.base_url, endpoint.lstrip("/"))
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Authorization": "Bearer {}".format(self.api_key), "X-Title": "CreatorAI"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = Request(url, data=body, headers=headers, method=method.upper())
        try:
            with urlopen(request, timeout=timeout or self.timeout) as response:
                return response.read(), response.headers.get("Content-Type", "")
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:900]
            raise OpenRouterError("{} returned HTTP {}: {}".format(self.provider_name, exc.code, detail)) from exc
        except URLError as exc:
            raise OpenRouterError("Could not reach {}: {}".format(self.provider_name, exc.reason)) from exc

    def json(self, method: str, endpoint: str, payload: Optional[Dict[str, Any]] = None,
             timeout: Optional[int] = None) -> Dict[str, Any]:
        raw, _ = self.request(method, endpoint, payload, timeout)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OpenRouterError("OpenRouter returned an unreadable response.") from exc
        if isinstance(value, dict) and value.get("error"):
            error = value["error"]
            raise OpenRouterError(str(error.get("message", error)) if isinstance(error, dict) else str(error))
        return value

    def download(self, endpoint: str, destination: Path, timeout: int = 300) -> None:
        raw, content_type = self.request("GET", endpoint, timeout=timeout)
        if not raw or ("json" in content_type and raw.lstrip().startswith(b"{")):
            detail = raw[:500].decode("utf-8", errors="replace")
            raise OpenRouterError("OpenRouter did not return video bytes: {}".format(detail))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)


class CommonsImageClient:
    """Searches and downloads reuse-friendly still images from Wikimedia Commons."""

    API_URL = "https://commons.wikimedia.org/w/api.php"
    USER_AGENT = "CreatorAI/0.1 (local video storyboard prototype)"
    MAX_IMAGE_BYTES = 25 * 1024 * 1024

    def _api(self, params: Dict[str, Any]) -> Dict[str, Any]:
        url = self.API_URL + "?" + urlencode(params)
        request = Request(url, headers={"User-Agent": self.USER_AGENT, "Accept": "application/json"})
        try:
            with urlopen(request, timeout=35) as response:
                payload = response.read(5 * 1024 * 1024 + 1)
            if len(payload) > 5 * 1024 * 1024:
                raise OpenRouterError("Wikimedia Commons returned an unexpectedly large metadata response.")
            result = json.loads(payload.decode("utf-8"))
        except (HTTPError, URLError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OpenRouterError("Wikimedia Commons image search failed: {}".format(str(exc)[:240])) from exc
        if isinstance(result, dict) and result.get("error"):
            detail = result["error"].get("info") or result["error"].get("code") or "unknown API error"
            raise OpenRouterError("Wikimedia Commons image search failed: {}".format(detail))
        return result if isinstance(result, dict) else {}

    def search(self, query: str, limit: int = 4) -> List[Dict[str, str]]:
        query = " ".join(str(query or "").split())[:220]
        if len(query) < 2:
            raise OpenRouterError("Enter a short subject or action to search for Commons images.")
        stop_words = {"the", "and", "with", "from", "into", "over", "under", "show", "shows", "showing", "scene", "camera", "shot", "cinematic", "realistic", "person", "same", "consistent", "clearly"}
        terms = re.findall(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*", query)
        compact_query = " ".join(term for term in terms if term.lower() not in stop_words)[:120] or query[:120]
        response = self._api({
            "action": "query", "format": "json", "formatversion": 2,
            "generator": "search", "gsrsearch": compact_query, "gsrnamespace": 6,
            "gsrlimit": min(24, max(4, limit * 4)), "prop": "imageinfo", "inprop": "url",
            "iiprop": "url|extmetadata", "iiurlwidth": 1500,
        })
        pages = (response.get("query") or {}).get("pages") or []
        if isinstance(pages, dict):
            pages = list(pages.values())
        matches: List[Dict[str, str]] = []
        for page in pages:
            info = (page.get("imageinfo") or [{}])[0]
            if not str(info.get("mime") or "").startswith("image/") or info.get("mime") == "image/svg+xml":
                continue
            metadata = info.get("extmetadata") or {}
            license_name = self._meta(metadata, "LicenseShortName") or self._meta(metadata, "UsageTerms")
            if not self._reuse_friendly(license_name):
                continue
            title = str(page.get("title") or "")
            page_url = str(page.get("fullurl") or "")
            thumb_url = str(info.get("thumburl") or info.get("url") or "")
            if not title or not page_url or not thumb_url or urlparse(thumb_url).hostname != "upload.wikimedia.org":
                continue
            author = self._meta(metadata, "Attribution") or self._meta(metadata, "Artist") or "Author not listed"
            license_url = self._meta(metadata, "LicenseUrl") or page_url
            matches.append({
                "title": title,
                "page_url": page_url,
                "thumbnail_url": thumb_url,
                "author": author[:220],
                "license": license_name[:100],
                "license_url": license_url[:500],
                "description": (self._meta(metadata, "ImageDescription") or title)[:350],
            })
            if len(matches) >= limit:
                break
        return matches

    def download(self, file_title: str, destination: Path) -> Dict[str, str]:
        title = str(file_title or "")
        if not title.startswith("File:") or len(title) > 300:
            raise OpenRouterError("Choose a Wikimedia Commons file from the reviewed image results.")
        response = self._api({
            "action": "query", "format": "json", "formatversion": 2, "titles": title,
            "prop": "imageinfo", "inprop": "url", "iiprop": "url|extmetadata", "iiurlwidth": 1800,
        })
        pages = (response.get("query") or {}).get("pages") or []
        page = pages[0] if isinstance(pages, list) and pages else next(iter(pages.values()), {}) if isinstance(pages, dict) else {}
        info = (page.get("imageinfo") or [{}])[0]
        metadata = info.get("extmetadata") or {}
        license_name = self._meta(metadata, "LicenseShortName") or self._meta(metadata, "UsageTerms")
        if page.get("missing") or not self._reuse_friendly(license_name):
            raise OpenRouterError("That Commons image is missing or does not have a supported reuse-friendly license.")
        image_url = str(info.get("thumburl") or info.get("url") or "")
        if urlparse(image_url).hostname != "upload.wikimedia.org":
            raise OpenRouterError("Commons returned an unexpected image host; the download was blocked.")
        request = Request(image_url, headers={"User-Agent": self.USER_AGENT})
        try:
            with urlopen(request, timeout=60) as response_stream:
                raw = response_stream.read(self.MAX_IMAGE_BYTES + 1)
            if not raw or len(raw) > self.MAX_IMAGE_BYTES:
                raise OpenRouterError("The Commons image is empty or too large to render.")
            destination.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(io.BytesIO(raw)) as image:
                image = image.convert("RGB")
                image.thumbnail((2800, 2800), Image.Resampling.LANCZOS)
                image.save(destination, "JPEG", quality=92, optimize=True)
        except OpenRouterError:
            raise
        except Exception as exc:
            raise OpenRouterError("Could not decode the selected Commons image: {}".format(str(exc)[:200])) from exc
        author = self._meta(metadata, "Attribution") or self._meta(metadata, "Artist") or "Author not listed"
        fallback_page_url = "https://commons.wikimedia.org/wiki/" + quote(title.replace(" ", "_"), safe=":_()'")
        page_url = str(page.get("fullurl") or fallback_page_url)
        return {
            "title": title,
            "page_url": page_url,
            "author": author,
            "license": license_name,
            "license_url": self._meta(metadata, "LicenseUrl") or page_url,
        }

    @staticmethod
    def _meta(metadata: Dict[str, Any], key: str) -> str:
        value = metadata.get(key) or {}
        raw = value.get("value", "") if isinstance(value, dict) else str(value)
        return html_lib.unescape(re.sub(r"<[^>]*>", " ", str(raw))).strip()

    @staticmethod
    def _reuse_friendly(license_name: str) -> bool:
        normalized = re.sub(r"[^a-z0-9]", "", str(license_name or "").lower())
        if not normalized or "nc" in normalized or "nd" in normalized:
            return False
        return normalized.startswith("cc0") or normalized.startswith("publicdomain") or normalized.startswith("ccby")


class ComfyUIImageClient:
    """Generates local scene keyframes through a user's ComfyUI server."""

    def __init__(self, base_url: Optional[str] = None) -> None:
        self.base_url = (base_url if base_url is not None else os.getenv("COMFYUI_URL", "")).strip().rstrip("/")
        self.timeout = max(30, int(os.getenv("COMFYUI_TIMEOUT_SECONDS", "900")))

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def _url(self, path: str) -> str:
        parsed = urlparse(self.base_url)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1", "host.docker.internal"}:
            raise RuntimeError("COMFYUI_URL must point to a local ComfyUI server, such as http://127.0.0.1:8188.")
        return self.base_url + "/" + path.lstrip("/")

    def _json(self, method: str, path: str, payload: Optional[Dict[str, Any]] = None,
              timeout: int = 30) -> Dict[str, Any]:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = Request(self._url(path), data=body, headers={"Content-Type": "application/json"}, method=method)
        try:
            with urlopen(request, timeout=timeout) as response:
                result = json.loads(response.read(8 * 1024 * 1024).decode("utf-8"))
        except (HTTPError, URLError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("Could not use the local ComfyUI image service: {}".format(str(exc)[:300])) from exc
        if not isinstance(result, dict):
            raise RuntimeError("ComfyUI returned an invalid API response.")
        return result

    def generate(self, prompt_text: str, destination: Path, width: int, height: int,
                 seed: int, steps: int = 20) -> None:
        checkpoint = os.getenv("COMFYUI_CHECKPOINT", "").strip()
        if not checkpoint:
            info = self._json("GET", "/object_info/CheckpointLoaderSimple").get("CheckpointLoaderSimple", {})
            checkpoint_field = info.get("input", {}).get("required", {}).get("ckpt_name") or []
            checkpoint_options = checkpoint_field[0] if checkpoint_field and isinstance(checkpoint_field[0], list) else []
            if not checkpoint_options:
                raise RuntimeError("ComfyUI is running, but no checkpoint is installed. Add a compatible checkpoint and set COMFYUI_CHECKPOINT.")
            checkpoint = checkpoint_options[0]
        workflow = {
            "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
            "2": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt_text, "clip": ["1", 1]}},
            "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "blurry, low detail, duplicate people, malformed anatomy, extra limbs, text, watermark, subtitles", "clip": ["1", 1]}},
            "4": {"class_type": "EmptyLatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
            "5": {"class_type": "KSampler", "inputs": {"seed": seed, "steps": steps, "cfg": 6.5, "sampler_name": "dpmpp_2m", "scheduler": "karras", "denoise": 1.0, "model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0], "latent_image": ["4", 0]}},
            "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
            "7": {"class_type": "SaveImage", "inputs": {"filename_prefix": "CreatorAI/scene", "images": ["6", 0]}},
        }
        response = self._json("POST", "/prompt", {"prompt": workflow}, timeout=60)
        prompt_id = response.get("prompt_id")
        if not prompt_id:
            detail = response.get("error") or response.get("node_errors") or "no prompt ID"
            raise RuntimeError("ComfyUI rejected the image workflow: {}".format(str(detail)[:500]))
        deadline = time.monotonic() + self.timeout
        images: List[Dict[str, Any]] = []
        while time.monotonic() < deadline:
            history = self._json("GET", "/history/{}".format(quote(str(prompt_id), safe="")), timeout=30)
            record = history.get(str(prompt_id), {})
            outputs = record.get("outputs", {}) if isinstance(record, dict) else {}
            images = [image for output in outputs.values() for image in output.get("images", []) if isinstance(image, dict)]
            if images:
                break
            status = record.get("status", {}) if isinstance(record, dict) else {}
            if status.get("completed") and not images:
                raise RuntimeError("ComfyUI finished the workflow without returning an image.")
            time.sleep(2.5)
        if not images:
            raise RuntimeError("Local ComfyUI image generation timed out.")
        image_info = images[0]
        query = urlencode({"filename": image_info.get("filename", ""), "subfolder": image_info.get("subfolder", ""), "type": image_info.get("type", "output")})
        request = Request(self._url("/view?" + query))
        try:
            with urlopen(request, timeout=90) as response:
                raw = response.read(40 * 1024 * 1024 + 1)
            if not raw or len(raw) > 40 * 1024 * 1024:
                raise RuntimeError("ComfyUI returned an empty or oversized scene image.")
            destination.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(io.BytesIO(raw)) as image:
                image.convert("RGB").save(destination, "JPEG", quality=92, optimize=True)
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError("Could not decode the local ComfyUI image: {}".format(str(exc)[:250])) from exc

    @staticmethod
    def image_size(aspect_ratio: str, quality: str) -> Tuple[int, int, int]:
        """Return SD-friendly dimensions and steps for the draft/final workflow."""
        draft = quality == "draft"
        base = 384 if draft else 512
        steps = 10 if draft else 20
        if aspect_ratio == "9:16":
            return base, 680 if draft else 912, steps
        if aspect_ratio == "1:1":
            return base, base, steps
        return 680 if draft else 912, base, steps


class ContinuityDirector:
    """Turns each approved scene into a self-contained, continuity-aware prompt."""

    def build_prompt(self, scene: Dict[str, Any], bible: Dict[str, Any], index: int,
                     total: int, previous_end_frame: Optional[str] = None) -> str:
        characters = self._list_text(bible.get("characters"))
        props = self._list_text(bible.get("props"))
        location = str(bible.get("setting") or bible.get("location") or "")
        style = str(bible.get("visual_style") or "cinematic live-action, coherent realistic lighting")
        action = str(scene.get("visual") or scene.get("action") or "").strip()
        camera = str(scene.get("camera") or "cinematic medium-wide shot, stable readable blocking").strip()
        scene_characters = self._list_text(scene.get("characters")) or characters
        scene_props = self._list_text(scene.get("props")) or props
        carry = str(scene.get("continuity_from_previous") or "").strip()
        result = str(scene.get("continuity_after") or "").strip()
        parts = [
            "Create one continuous {}-second cinematic shot for scene {} of {}. No montage and no title cards.".format(
                int(scene.get("duration", 5)), index + 1, total
            ),
            "STYLE AND WORLD: {}. Location: {}.".format(style, location or "Use the scene's stated location."),
            "Validated render guide from the script: {}".format(json.dumps(scene.get("render_plan") or {}, ensure_ascii=True)),
            "CAST LOCK: {}. Keep every returning character's face, body, costume, colors, and proportions identical.".format(
                scene_characters or "Use only the characters explicitly named in this scene."
            ),
            "PROP LOCK: {}. Preserve which character holds each object, its visible condition, and its position.".format(
                scene_props or "Do not introduce story props that are not named in the scene."
            ),
            "SCENE ACTION: {}".format(action or "Show the approved scene faithfully."),
            "CAMERA: {}. Favor clear geography, readable movement, and one motivated camera move.".format(camera),
        ]
        if carry:
            parts.append("CONTINUITY IN: {}".format(carry))
        if result:
            parts.append("CONTINUITY OUT: End with this exact story state for the following scene: {}".format(result))
        if scene.get("dialogue"):
            parts.append("Dialogue to represent or lip-sync when supported: {}".format(scene["dialogue"]))
        if previous_end_frame:
            parts.append("Use the supplied previous-scene final frame as this shot's first frame. Continue from it without a visual reset.")
        parts.append("Do not add characters, costumes, props, actions, or scene changes that contradict this scene plan.")
        return "\n".join(parts)

    @staticmethod
    def _list_text(value: Any) -> str:
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, Sequence):
            return "; ".join(str(item).strip() for item in value if str(item).strip())
        return ""


class OpenRouterVideoGenerator:
    """Generates sequential clips using only models explicitly marked free."""

    DEFAULT_MODELS = (
        "alibaba/wan-2.7:free",
        "alibaba/wan-2.6:free",
        "kwaivgi/kling-v3.0-std:free",
        "kwaivgi/kling-v3.0-pro:free",
    )
    TERMINAL_FAILURES = {"failed", "cancelled", "expired"}

    def __init__(self, client: Optional[OpenRouterClient] = None,
                 director: Optional[ContinuityDirector] = None) -> None:
        self.client = client or OpenRouterClient()
        self.director = director or ContinuityDirector()
        configured = os.getenv("OPENROUTER_FREE_VIDEO_MODELS", "").strip()
        configured_models = [item.strip() for item in configured.split(",") if item.strip()]
        if any(not model.endswith(":free") for model in configured_models):
            raise ValueError("OPENROUTER_FREE_VIDEO_MODELS only accepts model IDs ending in :free.")
        self.models = tuple(dict.fromkeys(configured_models + list(self.DEFAULT_MODELS)))

    def render_scenes(self, *, job_id: str, scenes: List[Dict[str, Any]], bible: Dict[str, Any],
                      output_dir: Path, aspect_ratio: str, resolution: str,
                      progress=None) -> Tuple[List[Dict[str, Any]], str]:
        if not scenes:
            raise OpenRouterError("The approved storyboard has no scenes to render.")
        model_specs = self._available_free_models(aspect_ratio)
        if not model_specs:
            raise OpenRouterError(
                "OpenRouter's video catalog has no matching capability entry for the configured free variants "
                "and aspect ratio {}. Checked: {}. No paid model was attempted."
                .format(aspect_ratio, ", ".join(self.models))
            )
        clips_dir = output_dir / (job_id + "-generated-scenes")
        clips_dir.mkdir(parents=True, exist_ok=True)
        rendered: List[Dict[str, Any]] = []
        preferred_model: Optional[str] = None
        used_models: List[str] = []
        prior_frame: Optional[str] = None
        for index, scene in enumerate(scenes):
            if progress:
                progress(index + 1, len(scenes), "Generating scene {} of {}".format(index + 1, len(scenes)))
            active_spec = model_specs.get(preferred_model) if preferred_model else None
            can_carry_frame = active_spec is None or "first_frame" in (active_spec.get("supported_frame_images") or [])
            frame_reference = prior_frame if can_carry_frame else None
            prompt = self.director.build_prompt(scene, bible, index, len(scenes), frame_reference)
            clip_path = clips_dir / "scene-{:02d}.mp4".format(index + 1)
            model = self._generate_one(prompt, clip_path, scene, aspect_ratio, resolution,
                                       preferred_model, frame_reference, model_specs)
            preferred_model = model
            scene_result = dict(scene)
            scene_result.update({"video_model": model, "video_path": str(clip_path), "status": "completed"})
            rendered.append(scene_result)
            if model not in used_models:
                used_models.append(model)
            prior_frame = self._last_frame_data_uri(clip_path, clips_dir / "scene-{:02d}-end.jpg".format(index + 1))
        return rendered, ", ".join(used_models) or (preferred_model or self.models[0])

    def _available_free_models(self, aspect_ratio: str) -> Dict[str, Dict[str, Any]]:
        try:
            response = self.client.json("GET", "videos/models", timeout=60)
        except OpenRouterError:
            # Keep the user's free-only allowlist usable even when this catalog
            # endpoint is unavailable or does not enumerate :free variants.
            response = {}
        rows = response.get("data") if isinstance(response, dict) else None
        by_id = {str(row.get("id")): row for row in rows or [] if isinstance(row, dict)}
        available: Dict[str, Dict[str, Any]] = {}
        for model in self.models:
            if not model.endswith(":free"):
                continue
            # The video capability catalog may expose the canonical model
            # while the free inference variant is published under :free.
            # Missing metadata must not block a free-only API attempt: the
            # generation endpoint remains the authority on model availability.
            spec = by_id.get(model) or by_id.get(model[:-5]) or {}
            ratios = spec.get("supported_aspect_ratios") or []
            if ratios and aspect_ratio not in ratios:
                continue
            available[model] = spec
        return available

    def _generate_one(self, prompt: str, destination: Path, scene: Dict[str, Any], aspect_ratio: str,
                      resolution: str, preferred_model: Optional[str], previous_frame: Optional[str],
                      model_specs: Dict[str, Dict[str, Any]]) -> str:
        # Keep the established model first for visual consistency, then retry
        # other catalog-confirmed free variants if a provider fails mid-story.
        available_models = list(model_specs)
        if preferred_model:
            models: Iterable[str] = (preferred_model,) + tuple(
                model for model in available_models if model != preferred_model
            )
        else:
            models = available_models
        failures: List[str] = []
        for model in models:
            spec = model_specs.get(model)
            if not spec:
                continue
            allowed_resolutions = spec.get("supported_resolutions") or []
            requested_resolution = resolution if resolution in allowed_resolutions else ("480p" if "480p" in allowed_resolutions else (allowed_resolutions[0] if allowed_resolutions else resolution))
            supported_durations = spec.get("supported_durations") or []
            wanted_duration = self._duration(scene.get("duration", 5))
            duration = min(supported_durations, key=lambda item: abs(int(item) - wanted_duration)) if supported_durations else wanted_duration
            payload: Dict[str, Any] = {
                "model": model,
                "prompt": prompt,
                "duration": int(duration),
                "resolution": requested_resolution,
                "aspect_ratio": aspect_ratio,
                "generate_audio": False,
            }
            if previous_frame:
                payload["frame_images"] = [{
                    "type": "image_url",
                    "image_url": {"url": previous_frame},
                    "frame_type": "first_frame",
                }]
            variants = [payload]
            if previous_frame:
                variants.append({key: value for key, value in payload.items() if key != "frame_images"})
            rendered = False
            for variant in variants:
                try:
                    job = self.client.json("POST", "videos", variant, timeout=120)
                    self._wait_for_job(job)
                    self.client.download("videos/{}/content?index=0".format(quote(str(job["id"]), safe="")), destination)
                    rendered = True
                    break
                except (OpenRouterError, KeyError, ValueError) as exc:
                    failures.append("{}: {}".format(model, str(exc)[:220]))
            if rendered:
                return model
        raise OpenRouterError(
            "No currently available configured free video model could render this scene. No paid model was attempted. "
            + " | ".join(failures)
        )

    def _wait_for_job(self, initial: Dict[str, Any]) -> Dict[str, Any]:
        job = initial
        job_id = str(job.get("id", ""))
        if not job_id:
            raise OpenRouterError("OpenRouter accepted a video request without returning a job ID.")
        poll_url = str(job.get("polling_url") or "videos/{}".format(quote(job_id, safe="")))
        deadline = time.monotonic() + 3600
        while True:
            status = str(job.get("status", "")).lower()
            if status == "completed":
                return job
            if status in self.TERMINAL_FAILURES:
                raise OpenRouterError("Free video generation {}: {}".format(status, job.get("error") or "provider returned no details"))
            if status not in {"pending", "in_progress"}:
                raise OpenRouterError("Unexpected OpenRouter video job status: {}".format(status or "missing"))
            if time.monotonic() >= deadline:
                raise OpenRouterError("Video generation timed out; the existing OpenRouter job was not resubmitted.")
            time.sleep(float(os.getenv("OPENROUTER_VIDEO_POLL_SECONDS", "12")))
            try:
                job = self.client.json("GET", poll_url, timeout=45)
            except OpenRouterError as exc:
                # A transient poll request error must not submit or bill a duplicate generation.
                if "HTTP 429" in str(exc) or "HTTP 5" in str(exc):
                    continue
                raise

    @staticmethod
    def _duration(value: Any) -> int:
        try:
            duration = int(value)
        except (TypeError, ValueError):
            duration = 5
        return max(2, min(10, duration))

    @staticmethod
    def _last_frame_data_uri(video: Path, output: Path) -> Optional[str]:
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        command = [ffmpeg, "-y", "-sseof", "-0.15", "-i", str(video), "-frames:v", "1", "-q:v", "5", str(output)]
        result = subprocess.run(command, capture_output=True, check=False, timeout=90)
        if result.returncode != 0 or not output.is_file():
            return None
        encoded = base64.b64encode(output.read_bytes()).decode("ascii")
        return "data:image/jpeg;base64,{}".format(encoded)


class GeneratedClipAssembler:
    """Normalizes model clips, adds optional narration, and emits a downloadable MP4."""

    def assemble(self, clip_paths: List[Path], output_path: Path, voice_path: Optional[Path],
                 resolution: str, aspect_ratio: str, captions: Optional[List[str]] = None,
                 attributions: Optional[List[str]] = None) -> Optional[str]:
        if not clip_paths:
            raise RuntimeError("No generated scene clips are available to assemble.")
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        width, height = self._size(resolution, aspect_ratio)
        work = output_path.parent / (output_path.stem + "-assembly")
        work.mkdir(parents=True, exist_ok=True)
        normalized: List[Path] = []
        try:
            for index, source in enumerate(clip_paths, 1):
                target = work / "normalized-{:02d}.mp4".format(index)
                overlay = work / "caption-{:02d}.png".format(index)
                caption = captions[index - 1] if captions and index <= len(captions) else ""
                credit = attributions[index - 1] if attributions and index <= len(attributions) else ""
                self._make_caption(caption, width, height, overlay, credit)
                graph = (
                    "[0:v]scale={}:{}:force_original_aspect_ratio=decrease,pad={}:{}:(ow-iw)/2:(oh-ih)/2,"
                    "setsar=1,fps=24,format=yuv420p[base];[1:v]format=rgba[cap];[base][cap]overlay=0:0:shortest=1,format=yuv420p[out]"
                ).format(width, height, width, height)
                command = [ffmpeg, "-y", "-loglevel", "error", "-i", str(source), "-loop", "1", "-i", str(overlay),
                           "-filter_complex", graph, "-map", "[out]", "-an", "-shortest", "-c:v", "libx264", "-preset", "fast", "-crf", "23", "-pix_fmt", "yuv420p", str(target)]
                result = subprocess.run(command, capture_output=True, check=False, timeout=240)
                if result.returncode != 0 or not target.is_file():
                    detail = result.stderr.decode("utf-8", errors="replace")[-500:]
                    raise RuntimeError("Could not normalize scene {}: {}".format(index, detail))
                normalized.append(target)
            manifest = work / "concat.txt"
            manifest.write_text("".join("file '{}'\n".format(path.as_posix().replace("'", "'\\''")) for path in normalized), encoding="utf-8")
            silent = work / "silent.mp4"
            joined = subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(manifest), "-c", "copy", "-movflags", "+faststart", str(silent)], capture_output=True, check=False, timeout=300)
            if joined.returncode != 0 or not silent.is_file():
                raise RuntimeError("Could not join generated scene clips: {}".format(joined.stderr.decode("utf-8", errors="replace")[-500:]))
            if voice_path and voice_path.is_file():
                mixed = subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(silent), "-i", str(voice_path), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(output_path)], capture_output=True, check=False, timeout=300)
                if mixed.returncode == 0 and output_path.is_file():
                    return None
                detail = mixed.stderr.decode("utf-8", errors="replace")[-350:]
                silent.replace(output_path)
                return "Voiceover could not be combined; the generated scene audio was retained. {}".format(detail)
            silent.replace(output_path)
            return None
        finally:
            import shutil
            shutil.rmtree(work, ignore_errors=True)

    @staticmethod
    def _size(resolution: str, aspect_ratio: str) -> Tuple[int, int]:
        portrait = aspect_ratio == "9:16"
        square = aspect_ratio == "1:1"
        side = 720 if resolution == "720p" else 1080
        if square:
            return side, side
        return (side, side * 16 // 9) if portrait else (side * 16 // 9, side)

    @staticmethod
    def _make_caption(text: str, width: int, height: int, destination: Path, attribution: str = "") -> None:
        image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image, "RGBA")
        margin = int(width * 0.07)
        if attribution:
            try:
                credit_font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", max(12, int(width * 0.013)))
            except OSError:
                credit_font = ImageFont.load_default()
            # Attribution metadata can contain non-ASCII names. Keep the burned-in
            # label readable even if the host's fallback bitmap font is limited.
            credit = "Image: {}".format(attribution.encode("ascii", errors="replace").decode("ascii"))
            while credit and draw.textbbox((0, 0), credit, font=credit_font)[2] > width - margin * 2:
                credit = credit[:-2].rstrip() + "…"
            credit_box = draw.textbbox((0, 0), credit, font=credit_font)
            credit_width = credit_box[2] - credit_box[0]
            draw.rounded_rectangle((margin // 2, int(height * 0.035), margin + credit_width + 18, int(height * 0.035) + 28), radius=7, fill=(5, 8, 16, 175))
            draw.text((margin + 7, int(height * 0.035) + 7), credit, font=credit_font, fill=(245, 246, 255, 235))
        panel_height = int(height * 0.20)
        panel_top = height - panel_height - int(height * 0.045)
        draw.rounded_rectangle((margin // 2, panel_top, width - margin // 2, height - int(height * 0.035)), radius=max(10, int(width * 0.018)), fill=(5, 8, 16, 205), outline=(162, 142, 255, 110), width=max(1, width // 900))
        font_path = "/System/Library/Fonts/Supplemental/Arial.ttf"
        try:
            face = ImageFont.truetype(font_path, max(18, int(width * 0.028)))
        except OSError:
            face = ImageFont.load_default()
        words = text.split()
        lines: List[str] = []
        current = ""
        max_width = width - margin * 2
        for word in words:
            candidate = (current + " " + word).strip()
            if current and draw.textbbox((0, 0), candidate, font=face)[2] > max_width:
                lines.append(current)
                current = word
            else:
                current = candidate
        if current:
            lines.append(current)
        line_height = max(24, int(height * 0.039))
        shown = lines[-3:]
        block_height = len(shown) * line_height
        y = panel_top + (panel_height - block_height) // 2
        for line in shown:
            box = draw.textbbox((0, 0), line, font=face)
            x = (width - (box[2] - box[0])) // 2
            draw.text((x, y), line, font=face, fill=(250, 250, 255, 255), stroke_width=max(1, width // 1080), stroke_fill=(0, 0, 0, 200))
            y += line_height
        destination.parent.mkdir(parents=True, exist_ok=True)
        image.save(destination)


class ImageMotionRenderer:
    """Builds an MP4 from selected Commons stills and locally drawn scene art."""

    def __init__(self, commons: Optional[CommonsImageClient] = None,
                 assembler: Optional[GeneratedClipAssembler] = None) -> None:
        self.commons = commons or CommonsImageClient()
        self.assembler = assembler or GeneratedClipAssembler()
        self.comfy = ComfyUIImageClient()

    def render(self, *, job_id: str, scenes: List[Dict[str, Any]], output_dir: Path,
               video_path: Path, voice_path: Optional[Path], resolution: str,
               aspect_ratio: str, progress=None,
               bible: Optional[Dict[str, Any]] = None) -> Tuple[List[Dict[str, Any]], str, Optional[str], Path]:
        if not scenes:
            raise RuntimeError("The storyboard has no scenes to render.")
        clips_dir = output_dir / (job_id + "-image-scenes")
        clips_dir.mkdir(parents=True, exist_ok=True)
        width, height = self.assembler._size(resolution, aspect_ratio)
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        clip_paths: List[Path] = []
        rendered: List[Dict[str, Any]] = []
        credits: List[Tuple[int, Dict[str, str]]] = []
        attributions: List[str] = []
        rejected_selections: List[int] = []
        used_commons = False
        used_procedural = False
        used_comfy = False
        comfy_error: Optional[str] = None
        missing_scene_code: List[int] = []
        comfy_ready = False
        if self.comfy.configured:
            try:
                self.comfy._json("GET", "/system_stats", timeout=15)
                comfy_ready = True
            except RuntimeError as exc:
                comfy_error = str(exc)[:220]
        for index, scene in enumerate(scenes):
            render_scene = dict(scene)
            candidate_program = ScenePythonProgramParser.parse(scene.get("python_scene_code"))
            candidate_shapes = sum(item.get("method") == "shape" for item in candidate_program)
            render_scene["_render_program"] = candidate_program if 1 <= candidate_shapes <= 12 else []
            selection = scene.get("selected_image")
            if progress:
                progress(index + 1, len(scenes), "Drawing cartoon scene {} of {}".format(index + 1, len(scenes)))
            image_path = clips_dir / "scene-{:02d}.jpg".format(index + 1)
            source = None
            if isinstance(selection, dict) and selection.get("title"):
                try:
                    source = self.commons.download(selection["title"], image_path)
                    used_commons = True
                except OpenRouterError:
                    rejected_selections.append(index + 1)
            local_model_image = False
            generated_image_id = str(scene.get("generated_image_id") or "")
            if not source and re.fullmatch(r"[0-9a-fA-F-]{36}", generated_image_id):
                approved_image = output_dir / "scene-images" / (generated_image_id + ".jpg")
                if approved_image.is_file():
                    try:
                        with Image.open(approved_image) as image:
                            image.convert("RGB").save(image_path, "JPEG", quality=92, optimize=True)
                        local_model_image = True
                        used_comfy = True
                    except (OSError, ValueError):
                        local_model_image = False
            # A validated model drawing program is the source artwork for the
            # video. Use ComfyUI only when no scene program is available.
            if not source and not local_model_image and not render_scene["_render_program"] and comfy_ready:
                try:
                    if not local_model_image:
                        prompt = self._image_prompt(render_scene, bible or {}, index, len(scenes), aspect_ratio)
                        image_width, image_height = self._model_image_size(aspect_ratio)
                        seed = int(hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:12], 16)
                        self.comfy.generate(prompt, image_path, image_width, image_height, seed)
                        local_model_image = True
                        used_comfy = True
                except RuntimeError as exc:
                    comfy_ready = False
                    comfy_error = str(exc)[:220]
            duration = OpenRouterVideoGenerator._duration(scene.get("duration", 6))
            clip_path = clips_dir / "scene-{:02d}.mp4".format(index + 1)
            if not source and not local_model_image:
                ProceduralSceneArtwork().render_clip(render_scene, index, len(scenes), width, height, duration, clips_dir, clip_path, ffmpeg)
                used_procedural = True
                if not render_scene["_render_program"]:
                    missing_scene_code.append(index + 1)
            if source or local_model_image:
                frames = duration * 24
                scale_width, scale_height = int(width * 1.12), int(height * 1.12)
                camera_pattern = index % 3
                if camera_pattern == 1:
                    pan_x = "(iw-iw/zoom)*on/{}".format(frames)
                elif camera_pattern == 2:
                    pan_x = "(iw-iw/zoom)*(1-on/{})".format(frames)
                else:
                    pan_x = "iw/2-(iw/zoom/2)"
                filter_graph = (
                    "scale={}:{}:force_original_aspect_ratio=increase,crop={}:{},"
                    "zoompan=z='min(zoom+0.00025,1.08)':x='{}':y='ih/2-(ih/zoom/2)':d=1:s={}x{}:fps=24,"
                    "format=yuv420p"
                ).format(scale_width, scale_height, scale_width, scale_height, pan_x, width, height)
                result = subprocess.run([
                    ffmpeg, "-y", "-loglevel", "error", "-loop", "1", "-framerate", "24", "-i", str(image_path),
                    "-vf", filter_graph, "-t", str(duration), "-an", "-c:v", "libx264", "-preset", "fast",
                    "-crf", "21", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(clip_path),
                ], capture_output=True, check=False, timeout=240)
            if (source or local_model_image) and (result.returncode != 0 or not clip_path.is_file()):
                detail = result.stderr.decode("utf-8", errors="replace")[-500:]
                raise RuntimeError("Could not animate scene {} image: {}".format(index + 1, detail))
            clip_paths.append(clip_path)
            credit_line = "{} | Wikimedia Commons | {}".format(source["author"], source["license"]) if source else ""
            attributions.append(credit_line)
            if source:
                credits.append((index + 1, source))
            rendered_scene = dict(scene)
            rendered_scene.update({
                "video_model": "Commons image motion" if source else "Local ComfyUI image motion" if local_model_image else "Python procedural animation",
                "video_path": str(clip_path),
                "image_credit": credit_line,
                "status": "completed",
            })
            if source:
                rendered_scene["image_page_url"] = source["page_url"]
            rendered.append(rendered_scene)
        warning = self.assembler.assemble(
            clip_paths, video_path, voice_path, resolution, aspect_ratio,
            captions=[scene.get("narration") or scene.get("dialogue", "") for scene in rendered],
            attributions=attributions,
        )
        credits_path = video_path.with_suffix(".credits.txt")
        credit_text = [
            "Image credits for {}".format(video_path.name),
            "Images were selected from Wikimedia Commons. Check each file page for the applicable license terms.",
            "",
        ]
        for scene_number, source in credits:
            credit_text.extend([
                "Scene {}: {}".format(scene_number, source["title"]),
                "Creator: {}".format(source["author"]),
                "License: {} ({})".format(source["license"], source["license_url"]),
                "Source: {}".format(source["page_url"]),
                "Changes: cropped/resized and animated with pan/zoom for this video.",
                "",
            ])
        if credits:
            credits_path.write_text("\n".join(credit_text), encoding="utf-8")
        labels = []
        if used_commons:
            labels.append("approved Commons stills")
        if used_procedural:
            labels.append("locally code-generated illustrations")
        if used_comfy:
            labels.append("images from the local ComfyUI model")
        selection_note = " Selected Commons images could not be reused for scenes {}; local artwork was used instead.".format(", ".join(map(str, rejected_selections))) if rejected_selections else ""
        comfy_note = " Local ComfyUI was unavailable: {}.".format(comfy_error) if comfy_error and used_procedural else ""
        visual_limit = "Procedural scenes are stylized illustrations, not photorealistic footage." if used_procedural else ""
        code_note = " Scene-specific LLM drawing code was unavailable for scenes {}; built-in generic illustrations were used for those shots.".format(", ".join(map(str, missing_scene_code))) if missing_scene_code else ""
        warning = "Free video models were unavailable. CreatorAI rendered {} as scene-specific visuals with Python and FFmpeg. {}{}{}{} {}".format(" and ".join(labels), visual_limit, selection_note, comfy_note, code_note, warning or "")
        label = " + ".join([item for item in ("Commons stills" if used_commons else "", "ComfyUI images" if used_comfy else "", "procedural art" if used_procedural else "") if item])
        return rendered, label + " + FFmpeg motion", warning.strip(), credits_path

    @staticmethod
    def _model_image_size(aspect_ratio: str) -> Tuple[int, int]:
        if aspect_ratio == "9:16":
            return 576, 1024
        if aspect_ratio == "1:1":
            return 768, 768
        return 1024, 576

    @staticmethod
    def _image_prompt(scene: Dict[str, Any], bible: Dict[str, Any], index: int,
                      total: int, aspect_ratio: str) -> str:
        characters = ContinuityDirector._list_text(bible.get("characters")) or ContinuityDirector._list_text(scene.get("characters"))
        props = ContinuityDirector._list_text(bible.get("props")) or ContinuityDirector._list_text(scene.get("props"))
        return "\n".join([
            "Create one single-frame 2D cartoon illustration for scene {} of {}. Aspect ratio {}. One clean image, not a collage, poster, comic panel, or presentation slide.".format(index + 1, total, aspect_ratio),
            "Consistent cartoon style across the whole sequence: expressive character design, rounded readable shapes, bold dark ink outlines, flat vivid colors, simple cel shading, playful professional animation art direction. Never use photorealism, cinematic grading, gradients, or texture noise.",
            "Setting and art direction: {}".format(bible.get("setting") or "Follow the approved scene description."),
            "Character appearance lock for recurring cast: {}. Preserve the same wardrobe, age, face, and silhouette in every scene.".format(characters or "Use only the cast explicitly present in this scene."),
            "Recurring props: {}. Keep their look and state consistent.".format(props or "Only show props explicitly named in the scene."),
            "Visible action and composition: {}".format(scene.get("visual") or scene.get("action") or "Show the scene's approved visible action."),
            "Model-authored safe scene drawing description: {}".format(ScenePythonProgramParser.describe(scene.get("_render_program") or [])),
            "Camera and framing: {}".format(scene.get("camera") or "Cinematic medium-wide shot with readable geography."),
            "Continuity entering: {}".format(scene.get("continuity_from_previous") or "Maintain the same scene geography and cast design."),
            "Do not invent extra characters, text, logos, subtitles, or unrelated objects.",
        ])


class ProceduralSceneArtwork:
    """Draws topic-aware cinematic illustrations locally, without image APIs."""

    def render_clip(self, scene: Dict[str, Any], index: int, total: int, width: int,
                    height: int, duration: int, work_dir: Path, output: Path, ffmpeg: str) -> None:
        frame_rate = 8
        frame_count = max(8, duration * frame_rate)
        render_width, render_height = max(360, width // 2), max(360, height // 2)
        frame_pattern = work_dir / "scene-{:02d}-frame-%04d.jpg".format(index + 1)
        try:
            for frame in range(frame_count):
                progress = frame / max(1, frame_count - 1)
                frame_path = work_dir / "scene-{:02d}-frame-{:04d}.jpg".format(index + 1, frame)
                self.render(scene, index, total, render_width, render_height, frame_path, progress)
            result = subprocess.run([
                ffmpeg, "-y", "-loglevel", "error", "-framerate", str(frame_rate), "-i", str(frame_pattern),
                "-vf", "scale={}:{}:flags=lanczos,fps=24,setsar=1,format=yuv420p".format(width, height),
                "-t", str(duration), "-an", "-c:v", "libx264", "-preset", "fast", "-crf", "21",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(output),
            ], capture_output=True, check=False, timeout=max(240, duration * 30))
            if result.returncode != 0 or not output.is_file():
                detail = result.stderr.decode("utf-8", errors="replace")[-500:]
                raise RuntimeError("Could not encode procedural scene {}: {}".format(index + 1, detail))
        finally:
            for frame in work_dir.glob("scene-{:02d}-frame-*.jpg".format(index + 1)):
                frame.unlink(missing_ok=True)

    def render(self, scene: Dict[str, Any], index: int, total: int,
               width: int, height: int, destination: Path, progress: float = 0.0) -> None:
        plan = scene.get("render_plan") if isinstance(scene.get("render_plan"), dict) else {}
        text = " ".join(str(scene.get(k) or "") for k in ("visual", "narration", "dialogue", "props", "characters"))
        text += " {} {} {} {} {} {}".format(
            plan.get("subject", ""), plan.get("environment", ""), plan.get("action", ""),
            plan.get("weather", ""), plan.get("lighting", ""), plan.get("focus", ""),
        )
        program = scene.get("_render_program") if isinstance(scene.get("_render_program"), list) else []
        text += " " + ScenePythonProgramParser.describe(program)
        lower = text.lower()
        has = lambda *terms: any(re.search(r"\b{}\b".format(re.escape(term)), lower) for term in terms)
        visual_subject_text = " ".join(str(scene.get(key) or "") for key in ("visual", "props"))
        visual_subject_text += " {} {}".format(plan.get("subject", ""), plan.get("focus", ""))
        visual_subject_lower = visual_subject_text.lower()
        has_visual_subject = lambda *terms: any(re.search(r"\b{}\b".format(re.escape(term)), visual_subject_lower) for term in terms)
        seed_text = "{} {} {}".format(text, scene.get("camera", ""), scene.get("continuity_from_previous", ""))
        seed = sum(ord(c) * (index + 1) for c in seed_text.lower()) % 360
        has_custom_shapes = any(item.get("method") == "shape" for item in program)
        top = (145 + seed % 30, 190 + seed % 30, 220 + seed % 30) if has_custom_shapes else (7 + seed % 15, 13 + seed % 20, 32 + seed % 35)
        bottom = (205 + seed % 30, 226 + seed % 24, 236 + seed % 19) if has_custom_shapes else (18 + seed % 28, 30 + seed % 35, 65 + seed % 55)
        image = Image.new("RGBA", (width, height))
        draw = ImageDraw.Draw(image)
        if has_custom_shapes:
            draw.rectangle((0, 0, width, height), fill=top + (255,))
        else:
            for y in range(height):
                t = y / max(1, height - 1)
                color = tuple(int(top[c] * (1-t) + bottom[c] * t) for c in range(3)) + (255,)
                draw.line((0, y, width, y), fill=color)
        accent = (90 + seed % 100, 150 + (seed * 3) % 90, 245, 210)
        cx, cy = width // 2, int(height * .43)
        scale = min(width, height) / 700
        import math
        camera_move = str(plan.get("camera_move") or "static").lower()
        moving = has("run", "runs", "running", "walk", "walks", "walking", "enter", "enters", "entering", "arrive", "arrives", "approach", "approaches", "approaching", "drive", "drives", "driving", "fly", "flies", "flying", "swing", "swings", "swinging", "charge", "charges", "charging", "move", "moves", "moving", "escape", "escapes", "escaping", "leave", "leaves", "leaving", "rush", "rushes", "rushing", "sprint", "sprints", "sprinting", "gather", "fight", "reach", "lift", "throw", "assemble", "gesture", "demonstrate")
        if camera_move in {"pan_left", "pan_right", "track", "orbit"}:
            moving = True
        if moving:
            direction = -1 if has("escapes", "leaves", "retreats", "exit") else 1
            if camera_move == "pan_left":
                direction = 1
            elif camera_move == "pan_right":
                direction = -1
            cx += int((progress - .5) * width * .20 * direction)
        elif camera_move != "static":
            cx += int(math.sin(progress * math.pi * 2) * width * .025)
        if camera_move == "push_in":
            scale *= 1 + progress * .10
        elif camera_move == "orbit":
            cy += int(math.cos(progress * math.pi * 2) * height * .012)
        cy += int(math.sin(progress * math.pi * 2) * height * .012)
        if not has_custom_shapes:
            glow = Image.new("RGBA", image.size, (0, 0, 0, 0))
            gd = ImageDraw.Draw(glow)
            radius = int(min(width, height) * .32)
            gd.ellipse((cx-radius, cy-radius, cx+radius, cy+radius), fill=(*accent[:3], 85))
            image = Image.alpha_composite(image, glow.filter(ImageFilter.GaussianBlur(max(12, int(width*.045)))))
        draw = ImageDraw.Draw(image)
        horizon = int(height * .78)
        if has_custom_shapes:
            draw.rectangle((0, horizon, width, height), fill=(139, 199, 112, 255))
            draw.line((0, horizon, width, horizon), fill=(55, 92, 56, 255), width=max(2, width // 180))
        else:
            draw.rectangle((0, horizon, width, height), fill=(3, 8, 20, 190))
        is_space = has_visual_subject("space", "planet", "galaxy", "stars", "orbit", "universe")
        is_urban = has_visual_subject("city", "street", "road", "courtyard", "castle", "building", "tower", "throne", "church", "temple")
        is_nature = has_visual_subject("mountain", "forest", "nature", "landscape", "wildlife", "valley", "desert", "ocean", "beach", "coast")
        is_indoor = has_visual_subject("room", "hall", "interior", "kitchen", "office", "throne room", "classroom", "laboratory")
        is_tech = has_visual_subject("camera", "lens", "technology", "circuit", "computer", "robot", "digital", "hologram")
        if is_space or has("night", "midnight", "sky", "storm", "thunderstorm"):
            for i in range(18):
                sx, sy = (i*97 + seed*13) % width, (i*53 + seed*7) % max(1, horizon)
                r = max(1, width//700)
                draw.ellipse((sx-r, sy-r, sx+r, sy+r), fill=(210, 230, 255, 130+i%100))
        if is_urban:
            for i in range(12):
                bx = i * width // 11
                bh = int(height * (.08 + ((i*17+seed)%17)/100))
                draw.rectangle((bx, horizon-bh, bx+width//18, horizon), fill=(7, 13, 29, 235))
                for wy in range(horizon-bh+8, horizon-5, max(10, height//60)):
                    draw.line((bx+5, wy, bx+width//18-5, wy), fill=(*accent[:3], 55), width=1)
        elif is_nature:
            for i in range(7):
                tx = i * width // 6
                th = int(height * (.12 + ((i*19+seed)%15)/100))
                draw.polygon([(tx-th//2,horizon),(tx,horizon-th),(tx+th//2,horizon)], fill=(17,55+(seed%30),53,245))
            draw.ellipse((int(width*.71), int(height*.15), int(width*.84), int(height*.28)), fill=(255,197,125,210))
        elif is_indoor:
            for x in (int(width*.12), int(width*.88)):
                draw.rectangle((x-int(width*.025), int(height*.18), x+int(width*.025), horizon), fill=(28,34,52,220), outline=(*accent[:3],95), width=2)
            draw.rectangle((0, int(height*.68), width, int(height*.72)), fill=(27,25,39,220))
        if is_tech:
            for i in range(1, 8):
                y = horizon + (height-horizon)*i//9
                draw.line((0, y, width, y), fill=(*accent[:3], 34), width=max(1, width//900))
            for x in range(0, width, max(40, width//16)):
                draw.line((width//2, horizon, x, height), fill=(*accent[:3], 27), width=1)
        if has("rain", "rainstorm", "downpour", "storm", "thunderstorm"):
            for i in range(85):
                x = (i*73 + seed*11) % width
                y = (i*137 + int(progress*height*2)) % height
                draw.line((x,y,x-int(width*.008),y+int(height*.035)), fill=(150,194,239,95), width=max(1,width//800))
            if has("lightning", "thunder", "storm", "thunderstorm") and progress < .1:
                lx = int(width*(.25 + (seed%50)/100))
                draw.line((lx,0,lx-int(width*.025),int(height*.16),lx+int(width*.01),int(height*.22),lx-int(width*.04),int(height*.36)), fill=(226,236,255,230), width=max(2,width//240))
        drawn_people = False
        singular_character = has("same person", "one person", "single person", "one host", "same host")
        person_count = 1 if singular_character else 2
        if has_custom_shapes:
            self._draw_program(draw, program, width, height, progress)
        elif has_visual_subject("camera", "cameras", "lens", "lenses", "photograph", "photography", "cinema"):
            self._camera(draw, cx, cy, scale, accent)
        elif has_visual_subject("burger", "food", "meal", "sandwich", "restaurant"):
            self._burger(draw, cx, cy, scale)
        elif has_visual_subject("car", "vehicle", "race", "engine", "drive"):
            self._car(draw, cx, cy, scale, accent)
        elif has_visual_subject("mountain", "mountains", "forest", "forests", "nature", "landscape", "wildlife"):
            self._mountains(draw, cx, cy, scale, width, horizon, accent)
        elif has_visual_subject("city", "castle", "building", "tower", "street", "road", "throne", "courtyard", "church", "temple", "bell"):
            self._castle(draw, cx, cy, scale, horizon, accent)
        elif has_visual_subject("chart", "money", "finance", "business", "growth", "market", "invest"):
            self._chart(draw, cx, cy, scale, accent)
        elif has("fight", "battle", "hero", "person", "people", "character", "characters", "spider", "doom", "devotee", "devotees", "disciple", "disciples", "crowd", "followers"):
            self._figures(draw, cx, cy, scale, accent, person_count)
            drawn_people = True
        else:
            self._orb(draw, cx, cy, scale, accent)
        if not has_custom_shapes and not drawn_people and has("fight", "battle", "hero", "person", "people", "character", "characters", "spider", "doom", "devotee", "devotees", "disciple", "disciples", "crowd", "followers"):
            self._figures(draw, cx, cy, scale, accent, person_count)
        try:
            font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", max(16, int(width*.024)))
            small = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", max(12, int(width*.013)))
        except OSError:
            font = small = ImageFont.load_default()
        draw.rounded_rectangle((int(width*.055), int(height*.05), int(width*.37), int(height*.12)), radius=12, fill=(4, 9, 20, 210), outline=(*accent[:3], 155), width=2)
        draw.text((int(width*.075), int(height*.067)), "SCENE {:02d} / {:02d}".format(index+1, total), font=small, fill=(215, 229, 255, 255))
        headline = " ".join(str(scene.get("visual") or "Cinematic scene").split()).upper().strip(" .,!?;:")
        headline_lines = self._wrap_headline(draw, headline or "CINEMATIC SCENE", font, int(width*.86), 2)
        for line_index, line in enumerate(headline_lines):
            draw.text((int(width*.07), int(height*.15) + line_index * int(height*.035)), line, font=font, fill=(250, 251, 255, 255), stroke_width=2, stroke_fill=(3, 6, 15, 230))
        destination.parent.mkdir(parents=True, exist_ok=True)
        image.convert("RGB").save(destination, "JPEG", quality=91, optimize=True)

    @staticmethod
    def _wrap_headline(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont,
                       max_width: int, max_lines: int) -> List[str]:
        lines: List[str] = []
        current = ""
        for word in text.split():
            candidate = (current + " " + word).strip()
            if current and draw.textbbox((0, 0), candidate, font=font)[2] > max_width:
                lines.append(current)
                current = word
                if len(lines) == max_lines:
                    break
            else:
                current = candidate
        if current and len(lines) < max_lines:
            lines.append(current)
        if len(lines) == max_lines and len(" ".join(lines)) < len(text):
            last = lines[-1]
            while last and draw.textbbox((0, 0), last + "…", font=font)[2] > max_width:
                last = last[:-1].rstrip()
            lines[-1] = (last + "…") if last else "…"
        return lines

    @staticmethod
    def _draw_program(draw: ImageDraw.ImageDraw, commands: List[Dict[str, Any]],
                      width: int, height: int, progress: float) -> None:
        motions: Dict[str, Dict[str, float]] = {}
        for command in commands:
            if command.get("method") == "motion":
                item = command.get("kwargs") or {}
                motions.setdefault(str(item.get("target", "")), {})[str(item.get("property"))] = float(item["start"]) + (float(item["end"]) - float(item["start"])) * progress
        for command in commands:
            if command.get("method") != "shape":
                continue
            item = dict(command.get("kwargs") or {})
            kind = item.get("kind")
            identity = str(item.get("id", ""))
            original_x, original_y = float(item.get("x", 0)), float(item.get("y", 0))
            motion = motions.get(identity, {})
            x = float(motion.get("x", original_x))
            y = float(motion.get("y", original_y))
            dx, dy = x - original_x, y - original_y
            px, py = int(x * width), int(y * height)
            fill = item.get("fill")
            stroke = item.get("stroke")
            if kind == "rect" or kind == "ellipse":
                box = (px, py, px + int(float(item.get("width", 0)) * width), py + int(float(item.get("height", 0)) * height))
                if kind == "rect":
                    draw.rectangle(box, fill=fill, outline=stroke, width=2 if stroke else 1)
                else:
                    draw.ellipse(box, fill=fill, outline=stroke, width=2 if stroke else 1)
            elif kind == "triangle":
                w, h = float(item["width"]) * width, float(item["height"]) * height
                points = [(px + w / 2, py), (px + w, py + h), (px, py + h)]
                draw.polygon(points, fill=fill, outline=stroke)
            elif kind == "polygon":
                points = [(int((float(point[0]) + dx) * width), int((float(point[1]) + dy) * height)) for point in item["points"]]
                draw.polygon(points, fill=fill, outline=stroke)
            elif kind == "line":
                end_x, end_y = float(item["x2"]) + dx, float(item["y2"]) + dy
                draw.line((px, py, int(end_x * width), int(end_y * height)), fill=stroke or fill or "#ffffff", width=max(1, int(float(item.get("width", 0.002)) * width)))
            elif kind == "text":
                text = str(item.get("text", ""))[:160]
                draw.text((px, py), text, fill=fill or "#ffffff")

    @staticmethod
    def _camera(d, x, y, s, a):
        d.rounded_rectangle((x-220*s,y-110*s,x+220*s,y+130*s), radius=int(28*s), fill=(28,39,58,255), outline=(202,220,245,255), width=max(3,int(7*s)))
        d.rectangle((x-100*s,y-145*s,x+45*s,y-110*s), fill=(39,53,73,255))
        for r,c in ((105,(7,13,24,255)),(82,(82,98,120,255)),(59,(12,20,35,255)),(39,(*a[:3],255)),(23,(5,10,22,255))):
            d.ellipse((x-r*s,y-r*s,x+r*s,y+r*s), fill=c, outline=(220,233,250,235), width=max(2,int(4*s)))

    @staticmethod
    def _burger(d, x, y, s):
        d.rounded_rectangle((x-190*s,y-20*s,x+190*s,y+30*s), radius=int(15*s), fill=(99,45,25,255))
        d.rounded_rectangle((x-198*s,y-5*s,x+198*s,y+45*s), radius=int(13*s), fill=(255,194,57,255))
        d.rounded_rectangle((x-188*s,y+38*s,x+188*s,y+95*s), radius=int(22*s), fill=(91,42,30,255))
        d.ellipse((x-185*s,y-105*s,x+185*s,y+31*s), fill=(230,155,72,255), outline=(255,221,151,255), width=max(2,int(5*s)))
        for dx in (-90,-20,55,120): d.ellipse((x+dx*s,y-68*s,x+(dx+9)*s,y-59*s), fill=(255,235,177,255))

    @staticmethod
    def _car(d, x, y, s, a):
        d.polygon([(x-240*s,y+60*s),(x-155*s,y-65*s),(x+105*s,y-65*s),(x+210*s,y+30*s),(x+235*s,y+75*s)], fill=(33,111,170,255), outline=(220,235,255,255))
        d.polygon([(x-115*s,y-48*s),(x-65*s,y-48*s),(x-25*s,y+8*s),(x-165*s,y+8*s)], fill=(120,200,236,235))
        d.polygon([(x-45*s,y-48*s),(x+90*s,y-48*s),(x+150*s,y+8*s),(x-10*s,y+8*s)], fill=(95,175,223,235))
        for wx in (x-145*s,x+145*s): d.ellipse((wx-42*s,y+35*s,wx+42*s,y+120*s), fill=(8,12,22,255), outline=(185,204,229,255), width=max(3,int(6*s)))

    @staticmethod
    def _mountains(d, x, y, s, width, horizon, a):
        d.ellipse((x+110*s,y-190*s,x+300*s,y), fill=(255,195,124,220))
        d.polygon([(0,horizon),(x-250*s,y+140*s),(x-70*s,y-155*s),(x+30*s,y+25*s),(x+160*s,y-120*s),(width,horizon)], fill=(30,57,86,255), outline=(*a[:3],230))
        d.polygon([(x-70*s,y-155*s),(x-10*s,y-48*s),(x-85*s,y-70*s)], fill=(225,236,249,235))
        d.polygon([(x+160*s,y-120*s),(x+210*s,y-30*s),(x+145*s,y-55*s)], fill=(224,235,247,230))

    @staticmethod
    def _castle(d, x, y, s, horizon, a):
        d.rectangle((x-190*s,y-95*s,x+190*s,horizon), fill=(18,28,48,255), outline=(*a[:3],240), width=max(2,int(5*s)))
        for tx in (x-205*s,x-100*s,x+100*s,x+185*s):
            d.rectangle((tx-28*s,y-185*s,tx+28*s,y-90*s), fill=(27,39,61,255), outline=(170,198,230,255), width=max(2,int(4*s)))
            d.polygon([(tx-34*s,y-185*s),(tx,y-225*s),(tx+34*s,y-185*s)], fill=(*a[:3],245))
        d.rectangle((x-42*s,y+10*s,x+42*s,horizon), fill=(5,9,18,255))

    @staticmethod
    def _chart(d, x, y, s, a):
        for i,h in enumerate((100,170,130,245,300)):
            bx=x-210*s+i*86*s
            d.rounded_rectangle((bx,y+120*s-h*s,bx+52*s,y+120*s), radius=int(7*s), fill=(*a[:3],185+i*12))
        d.line((x-220*s,y+25*s,x-85*s,y-25*s,x+20*s,y-80*s,x+205*s,y-200*s), fill=(248,248,255,245), width=max(4,int(9*s)), joint="curve")
        d.polygon([(x+205*s,y-200*s),(x+151*s,y-185*s),(x+188*s,y-148*s)], fill=(248,248,255,245))

    @staticmethod
    def _figures(d, x, y, s, a, count=2):
        people = ((0, (221, 120, 96, 255)),) if count == 1 else ((-105,(175,204,244,255)),(105,(221,83,87,255)))
        for offset, color in people:
            px=x+offset*s
            d.ellipse((px-37*s,y-210*s,px+37*s,y-136*s), fill=color)
            d.polygon([(px-45*s,y-130*s),(px+45*s,y-130*s),(px+62*s,y+40*s),(px-62*s,y+40*s)], fill=color)
            d.line((px-25*s,y+35*s,px-65*s,y+150*s), fill=color, width=max(8,int(25*s)))
            d.line((px+25*s,y+35*s,px+70*s,y+145*s), fill=color, width=max(8,int(25*s)))
        d.ellipse((x-260*s,y-240*s,x+260*s,y+260*s), outline=(*a[:3],110), width=max(2,int(3*s)))

    @staticmethod
    def _orb(d, x, y, s, a):
        import math
        for r, alpha in ((230,35),(180,65),(130,105),(88,200)):
            d.ellipse((x-r*s,y-r*s,x+r*s,y+r*s), fill=(*a[:3],alpha), outline=(219,237,255,210), width=max(2,int(4*s)))
        d.ellipse((x-32*s,y-32*s,x+32*s,y+32*s), fill=(255,255,255,245))
        for angle in range(0,360,45):
            rad=math.radians(angle); px=x+280*s*math.cos(rad); py=y+280*s*math.sin(rad)
            d.ellipse((px-10*s,py-10*s,px+10*s,py+10*s), fill=(*a[:3],220))


class VideoProductionPipeline:
    """Coordinates scene generation, continuity references, and final MP4 assembly."""

    def __init__(self, generator: Optional[OpenRouterVideoGenerator] = None,
                 assembler: Optional[GeneratedClipAssembler] = None) -> None:
        self.generator = generator or OpenRouterVideoGenerator()
        self.assembler = assembler or GeneratedClipAssembler()

    def render(self, *, job_id: str, scenes: List[Dict[str, Any]], bible: Dict[str, Any],
               video_dir: Path, video_path: Path, voice_path: Optional[Path], resolution: str,
               aspect_ratio: str, progress=None) -> Tuple[List[Dict[str, Any]], str, Optional[str]]:
        rendered_scenes, model = self.generator.render_scenes(
            job_id=job_id,
            scenes=scenes,
            bible=bible,
            output_dir=video_dir,
            aspect_ratio=aspect_ratio,
            resolution="720p",
            progress=progress,
        )
        warning = self.assembler.assemble(
            [Path(scene["video_path"]) for scene in rendered_scenes],
            video_path,
            voice_path,
            resolution,
            aspect_ratio,
            captions=[scene.get("narration") or scene.get("dialogue", "") for scene in rendered_scenes],
        )
        models_used = list(dict.fromkeys(scene.get("video_model", "") for scene in rendered_scenes if scene.get("video_model")))
        if len(models_used) > 1:
            fallback_note = "The active free provider failed during this video, so later scenes used another free model. Scene appearance may vary. Models used: {}.".format(", ".join(models_used))
            warning = "{} {}".format(warning, fallback_note).strip() if warning else fallback_note
        return rendered_scenes, model, warning
