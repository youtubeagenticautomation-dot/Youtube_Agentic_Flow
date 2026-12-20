"""Pixabay footage search and FFmpeg video assembly."""
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont


STOP_WORDS = {"about", "after", "again", "along", "around", "because", "before", "being", "between", "could", "during", "from", "into", "over", "scene", "that", "their", "there", "these", "this", "through", "video", "with", "your", "they", "them", "then", "when", "where", "which", "while"}


def font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = [
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def wrap_text(draw: ImageDraw.ImageDraw, text: str, chosen_font: ImageFont.ImageFont, width: int) -> List[str]:
    lines: List[str] = []
    current = ""
    for word in text.split():
        attempt = (current + " " + word).strip()
        if current and draw.textbbox((0, 0), attempt, font=chosen_font)[2] > width:
            lines.append(current)
            current = word
        else:
            current = attempt
    if current:
        lines.append(current)
    return lines


def make_overlay(title: str, narration: str, creator: str, scene_index: int, scene_count: int, size: Tuple[int, int], output: Path) -> None:
    width, height = size
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(image, "RGBA")
    margin = int(width * 0.065)
    panel_top = int(height * 0.60)
    draw.rectangle((0, panel_top, width, height), fill=(12, 14, 28, 166))
    scale = min(width / 1080, height / 1920)
    small_size = max(12, int(20 * scale))
    headline_size = max(17, int(36 * scale))
    body_size = max(18, int(39 * scale))
    small = font(small_size, True)
    headline = font(headline_size, True)
    body = font(body_size, False)
    badge = "SCENE {:02d}  ·  CREATORAI".format(scene_index).upper()
    draw.rounded_rectangle((margin, margin, margin + int(width * 0.35), margin + int(height * 0.045)), radius=int(height * .022), fill=(20, 21, 40, 165))
    draw.text((margin + 12, margin + 7), badge, font=small, fill=(248, 246, 255, 255))
    title_y = panel_top + int(height * 0.045)
    for line in wrap_text(draw, title, headline, width - margin * 2)[:2]:
        draw.text((margin, title_y), line, font=headline, fill=(255, 255, 255, 255))
        title_y += int(headline_size * 1.25)
    text_y = title_y + int(height * .025)
    max_lines = 2 if height > width else 3
    for line in wrap_text(draw, narration, body, width - margin * 2)[:max_lines]:
        draw.text((margin, text_y), line, font=body, fill=(247, 247, 250, 255))
        text_y += int(body_size * 1.35)
    credit_y = height - int(height * .065)
    draw.text((margin, credit_y), "Footage: {} via Pixabay".format(creator), font=small, fill=(218, 218, 233, 255))
    right_text = "{:02d} / {:02d}".format(scene_index, scene_count)
    right_width = draw.textbbox((0, 0), right_text, font=small)[2]
    draw.text((width - margin - right_width, credit_y), right_text, font=small, fill=(218, 218, 233, 255))
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output)


def search_cache_path(query: str, cache_dir: Path) -> Path:
    digest = hashlib.sha256(query.lower().encode("utf-8")).hexdigest()
    return cache_dir / "{}.json".format(digest)


def pixabay_search(query: str, cache_dir: Path) -> List[Dict[str, Any]]:
    key = os.getenv("PIXABAY_API_KEY", "").strip()
    if not key:
        raise RuntimeError("Add a free PIXABAY_API_KEY to .env to use real video clips.")
    clean_query = " ".join(query.split())[:100]
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = search_cache_path(clean_query, cache_dir)
    if cached.is_file():
        try:
            saved = json.loads(cached.read_text(encoding="utf-8"))
            if saved.get("timestamp", 0) > __import__("time").time() - 86400:
                return saved.get("hits", [])
        except (OSError, ValueError):
            pass
    params = urlencode({"key": key, "q": clean_query, "safesearch": "true", "per_page": 20, "order": "popular"})
    request = Request("https://pixabay.com/api/videos/?{}".format(params), headers={"User-Agent": "CreatorAI local trial"})
    try:
        with urlopen(request, timeout=35) as response:
            data = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError("Pixabay video search returned HTTP {}: {}".format(exc.code, detail))
    except (URLError, ValueError) as exc:
        raise RuntimeError("Could not retrieve matching Pixabay footage: {}".format(str(exc)[:300]))
    hits = data.get("hits", [])
    cached.write_text(json.dumps({"timestamp": __import__("time").time(), "hits": hits}), encoding="utf-8")
    return hits


def make_query(scene: Dict[str, str], niche: str) -> str:
    visual = scene.get("visual", "")
    tokens = re.findall(r"[a-zA-Z0-9'-]+", "{} {}".format(visual, scene.get("narration", "")))
    keywords: List[str] = []
    for token in tokens:
        lower = token.lower()
        if lower in STOP_WORDS or len(lower) < 3:
            continue
        if lower not in [item.lower() for item in keywords]:
            keywords.append(token)
        if len(keywords) >= 6:
            break
    return " ".join([niche] + keywords[:5])[:100]


def select_clip(scene: Dict[str, Any], niche: str, shorts: bool, cache_dir: Path, used_ids: Set[str], work_dir: Path, scene_index: int) -> Dict[str, Any]:
    query = make_query(scene, niche)
    hits = pixabay_search(query, cache_dir)
    if not hits:
        broad = "{} {}".format(niche, " ".join(scene.get("narration", "").split()[:3]))[:100]
        hits = pixabay_search(broad, cache_dir) if broad.lower() != query.lower() else []
    if not hits:
        raise RuntimeError("No matching stock footage was found for scene {}. Try a more visual topic.".format(scene_index))
    expected_ratio = 9 / 16 if shorts else 16 / 9
    max_bytes = 150 * 1024 * 1024
    candidates = []
    for hit in hits:
        clip_id = str(hit.get("id", ""))
        videos = hit.get("videos") or {}
        renditions = [videos.get(name) for name in ("medium", "small", "tiny", "large")]
        renditions = [rendition for rendition in renditions if rendition and rendition.get("url") and (not rendition.get("size") or int(rendition.get("size", 0)) <= max_bytes)]
        if not renditions:
            continue
        rendition = renditions[0]
        ratio = float(rendition.get("width", 1)) / max(float(rendition.get("height", 1)), 1)
        distance = abs(ratio - expected_ratio)
        candidates.append((clip_id in used_ids, distance, hit, renditions))
    if not candidates:
        raise RuntimeError("Pixabay did not return a usable video file for scene {}.".format(scene_index))
    candidates.sort(key=lambda item: (item[0], item[1]))
    media_path = work_dir / "scene-{:02d}.mp4".format(scene_index)
    last_error = None
    for _, _, hit, renditions in sorted(candidates, key=lambda item: (item[0], item[1])):
        for rendition in renditions:
            file_url = rendition.get("url", "")
            if urlparse(file_url).hostname != "cdn.pixabay.com":
                continue
            request = Request(file_url, headers={"User-Agent": "CreatorAI local trial"})
            too_large = False
            try:
                with urlopen(request, timeout=90) as source:
                    length = int(source.headers.get("Content-Length", "0") or 0)
                    if length > max_bytes:
                        continue
                    written = 0
                    with media_path.open("wb") as target:
                        while True:
                            chunk = source.read(1024 * 1024)
                            if not chunk:
                                break
                            written += len(chunk)
                            if written > max_bytes:
                                too_large = True
                                break
                            target.write(chunk)
                if too_large:
                    media_path.unlink(missing_ok=True)
                    continue
            except (HTTPError, URLError, OSError) as exc:
                last_error = str(exc)
                media_path.unlink(missing_ok=True)
                continue
            page_url = hit.get("pageURL", "")
            if urlparse(page_url).hostname not in ("pixabay.com", "www.pixabay.com"):
                page_url = "https://pixabay.com/"
            clip_id = str(hit.get("id", ""))
            if clip_id:
                used_ids.add(clip_id)
            scene["source_url"] = page_url
            scene["source_creator"] = str(hit.get("user", "Pixabay contributor"))[:100]
            scene["source_video_id"] = clip_id
            return {"path": media_path, "creator": scene["source_creator"], "page_url": page_url, "query": query}
    if last_error:
        raise RuntimeError("Could not download any Pixabay video size for scene {}: {}".format(scene_index, last_error[:200]))
    raise RuntimeError("All Pixabay video sizes for scene {} exceed the download limit. Try again or use another topic.".format(scene_index))


def render_video(job: Any, video_data: Dict[str, Any], video_path: Path, voice_path: Optional[Path], audio_warning: Optional[str], progress=None) -> Optional[str]:
    scenes = video_data["scenes"]
    shorts = job["format"] == "shorts"
    size = (720, 1280) if shorts and job["resolution"] == "720p" else (1280, 720) if not shorts and job["resolution"] == "720p" else (1080, 1920) if shorts else (1920, 1080)
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    work_dir = video_path.parent / (video_path.stem + "-assets")
    work_dir.mkdir(parents=True, exist_ok=True)
    segment_paths: List[Path] = []
    used_ids: Set[str] = set()
    try:
        for index, scene in enumerate(scenes, start=1):
            if progress:
                progress(index, len(scenes), "Selecting and editing Pixabay footage for scene {} of {}".format(index, len(scenes)))
            clip = select_clip(scene, job["niche"], shorts, video_path.parent / "pixabay-cache", used_ids, work_dir, index)
            overlay = work_dir / "overlay-{:02d}.png".format(index)
            make_overlay(video_data["title"], scene["narration"], clip["creator"], index, len(scenes), size, overlay)
            segment = work_dir / "segment-{:02d}.mp4".format(index)
            width, height = size
            estimated_duration = int((len(scene.get("narration", "").split()) + 1) / 2.1) + 2
            duration = str(max(4, min(30, int(scene.get("duration") or estimated_duration))))
            filtergraph = "[0:v]scale={}:{}:force_original_aspect_ratio=increase,crop={}:{},fps=24,trim=duration={},setpts=PTS-STARTPTS[bg];[1:v]format=rgba[overlay];[bg][overlay]overlay=0:0:shortest=1,format=yuv420p[v]".format(width, height, width, height, duration)
            command = [ffmpeg, "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(clip["path"]), "-loop", "1", "-framerate", "24", "-i", str(overlay), "-filter_complex", filtergraph, "-map", "[v]", "-an", "-t", duration, "-c:v", "libx264", "-preset", "fast", "-crf", "23", "-pix_fmt", "yuv420p", str(segment)]
            result = subprocess.run(command, check=False, capture_output=True, timeout=180)
            if result.returncode != 0 or not segment.is_file():
                detail = result.stderr.decode("utf-8", errors="replace")[-500:]
                raise RuntimeError("Could not edit footage for scene {}: {}".format(index, detail))
            segment_paths.append(segment)
        concat_file = work_dir / "concat.txt"
        concat_file.write_text("".join("file '{}'\n".format(path.as_posix().replace("'", "'\\''")) for path in segment_paths), encoding="utf-8")
        silent_path = video_path.with_name(video_path.stem + "-silent.mp4")
        concat = subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(concat_file), "-c", "copy", "-movflags", "+faststart", str(silent_path)], check=False, capture_output=True, timeout=180)
        if concat.returncode != 0 or not silent_path.is_file():
            detail = concat.stderr.decode("utf-8", errors="replace")[-500:]
            raise RuntimeError("Could not join the video scenes: {}".format(detail))
        warning = audio_warning
        if audio_warning or not voice_path or not voice_path.is_file():
            silent_path.replace(video_path)
            if not audio_warning:
                warning = "Voiceover audio was unavailable; scene narration is shown on screen."
        else:
            mixed = subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(silent_path), "-i", str(voice_path), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(video_path)], check=False, capture_output=True, timeout=240)
            if mixed.returncode != 0 or not video_path.is_file():
                warning = "Voiceover could not be combined with the stock video. The footage includes on-screen narration."
                silent_path.replace(video_path)
        silent_path.unlink(missing_ok=True)
        if voice_path:
            voice_path.unlink(missing_ok=True)
        return warning
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
