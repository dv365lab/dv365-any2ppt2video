"""LatentSync command adapter; execute using its own installed environment."""
from __future__ import annotations
import argparse
from pathlib import Path
import subprocess
import sys


def build_command(args):
    return [args.python, "-m", "scripts.inference", "--unet_config_path", args.config,
            "--inference_ckpt_path", args.checkpoint, "--video_path", str(Path(args.ref).resolve()),
            "--audio_path", str(Path(args.audio).resolve()), "--video_out_path", str(Path(args.out).resolve()),
            "--inference_steps", str(args.steps), "--guidance_scale", str(args.guidance),
            "--seed", str(args.seed), "--temp_dir", str(Path(args.out).resolve().with_suffix(".work"))]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audio", required=True)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--config", default="configs/unet/stage2_512.yaml")
    parser.add_argument("--checkpoint", default="checkpoints/latentsync_unet.pt")
    parser.add_argument("--steps", type=int, default=20)
    parser.add_argument("--guidance", type=float, default=1.5)
    parser.add_argument("--seed", type=int, default=1247)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    cmd = build_command(args)
    if args.dry_run:
        print(subprocess.list2cmdline(cmd))
        return
    for source in (args.audio, args.ref):
        if not Path(source).is_file():
            raise FileNotFoundError(source)
    out = Path(args.out).resolve()
    if out in (Path(args.audio).resolve(), Path(args.ref).resolve()):
        raise ValueError("Output must differ from inputs")
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(cmd, cwd=Path(args.repo).resolve(), check=True)
    if not out.is_file() or not out.stat().st_size:
        raise RuntimeError("LatentSync returned without a nonempty output video")


if __name__ == "__main__":
    main()
