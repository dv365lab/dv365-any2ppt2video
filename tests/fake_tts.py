"""Offline test tone backend. Deliberately NOT speech synthesis."""
import argparse
import math
import struct
import wave
from pathlib import Path


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True)
    p.add_argument("--text-file")
    p.add_argument("--duration", type=float, default=0.45)
    args = p.parse_args()
    if args.text_file:
        Path(args.text_file).read_text(encoding="utf-8-sig")
    with wave.open(args.out, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(24000)
        out.writeframes(b"".join(struct.pack("<h", int(1500 * math.sin(2 * math.pi * 440 * i / 24000)))
                                 for i in range(round(args.duration * 24000))))


if __name__ == "__main__":
    main()
