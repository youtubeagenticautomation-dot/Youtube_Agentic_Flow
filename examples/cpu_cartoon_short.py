#!/usr/bin/env python3
"""Render a tiny CPU-only cartoon short with local system speech and FFmpeg."""

import argparse
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont


LINE = "A little idea can become a big adventure."


def make_scene(path: Path) -> None:
    width, height = 540, 960
    image = Image.new("RGB", (width, height), "#f4d9ff")
    draw = ImageDraw.Draw(image)
    # Simple placeholder character and a graphic sun.
    draw.ellipse((350, 110, 470, 230), fill="#ffd166")
    draw.ellipse((150, 290, 390, 530), fill="#2d3047")
    draw.ellipse((173, 315, 367, 510), fill="#ffe0bd")
    draw.polygon([(170, 380), (195, 260), (275, 315), (350, 260), (380, 395)], fill="#5b4b8a")
    draw.ellipse((218, 395, 244, 428), fill="#28243b")
    draw.ellipse((300, 395, 326, 428), fill="#28243b")
    draw.arc((242, 420, 304, 468), 5, 175, fill="#b55068", width=5)
    draw.rounded_rectangle((185, 510, 355, 760), radius=50, fill="#6c63ff")
    draw.line((185, 570, 110, 650), fill="#ffe0bd", width=28)
    draw.line((355, 570, 420, 500), fill="#ffe0bd", width=28)
    draw.line((225, 745, 205, 840), fill="#28243b", width=32)
    draw.line((315, 745, 340, 840), fill="#28243b", width=32)
    try:
        title_font = ImageFont.truetype("Arial.ttf", 32)
    except OSError:
        title_font = ImageFont.load_default()
    draw.rounded_rectangle((35, 55, 340, 120), radius=18, fill="#ffffff")
    draw.text((55, 73), "A SMALL ADVENTURE", fill="#28243b", font=title_font)
    image.save(path)


def make_voice(path: Path, voice: Optional[str]) -> None:
    system = platform.system()
    if system == "Darwin" and shutil.which("say"):
        command = ["say", "-o", str(path)]
        if voice:
            command.extend(["-v", voice])
        command.append(LINE)
    elif system == "Linux" and shutil.which("espeak-ng"):
        command = ["espeak-ng", "-w", str(path)]
        if voice:
            command.extend(["-v", voice])
        command.append(LINE)
    else:
        raise RuntimeError("Local TTS not found. Use macOS 'say' or install Linux 'espeak-ng'.")
    subprocess.run(command, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("creatorai-demo.mp4"))
    parser.add_argument("--voice", help="Optional macOS say or espeak-ng voice name")
    args = parser.parse_args()
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    args.output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="creatorai-demo-") as temp:
        temp_dir = Path(temp)
        still = temp_dir / "scene.png"
        voice = temp_dir / "voice.aiff" if platform.system() == "Darwin" else temp_dir / "voice.wav"
        make_scene(still)
        make_voice(voice, args.voice)
        # FFmpeg applies a gentle zoom while encoding, keeping the Python work to one still.
        command = [
            ffmpeg, "-y", "-loglevel", "error", "-loop", "1", "-framerate", "24",
            "-i", str(still), "-i", str(voice), "-vf",
            "scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,"
            "zoompan=z='min(zoom+0.0004,1.04)':d=1:x='iw/2-(iw/zoom/2)':"
            "y='ih/2-(ih/zoom/2)':s=720x1280:fps=24,format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
            "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart",
            str(args.output),
        ]
        subprocess.run(command, check=True)
    print("Wrote {}".format(args.output.resolve()))


if __name__ == "__main__":
    main()
