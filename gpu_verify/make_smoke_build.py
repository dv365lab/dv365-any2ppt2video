"""Create a genuine short one-page video/build pair for avatar integration checks."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess


def run(*arguments):
    subprocess.run([str(a) for a in arguments], check=True)


def make_build(audio: Path, output: Path, seconds=3.0):
    output.mkdir(parents=True, exist_ok=True)
    build = output / "smoke_build"
    build.mkdir(exist_ok=True)
    wav = build / "slide_001.wav"
    run("ffmpeg", "-y", "-v", "error", "-i", audio, "-t", seconds, "-ar", "24000", "-ac", "1", wav)
    result = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                      "-of", "default=nw=1:nk=1", str(wav)], text=True)
    duration = float(result.strip())
    run("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=0x19304a:s=1280x720:r=25",
        "-i", wav, "-t", duration, "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", output / "smoke.mp4")
    timeline = [{"slide": 1, "title": "GPU integration smoke test", "start": 0.0,
                 "duration": duration, "audio": wav.name, "has_speech": True, "avatar": "br"}]
    (build / "timeline.json").write_text(json.dumps(timeline, indent=2), encoding="utf-8")
    return output / "smoke.mp4", build


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--audio", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--seconds", type=float, default=3.0)
    args = parser.parse_args()
    if args.seconds <= 0:
        parser.error("--seconds must be positive")
    print(make_build(args.audio.resolve(), args.out.resolve(), args.seconds))
