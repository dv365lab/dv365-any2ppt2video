#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MuseTalk 接线脚本：供 avatar_pip.py --driver cmd 调用，也可单独跑一页做验证。

  python musetalk_driver.py --audio page.wav --ref me.mp4 --out page.mp4 \
      [--version v15] [--ffmpeg-path D:\\ffmpeg\\bin] [--use-float16] [--extra "--batch_size 8"]

做的事：
  1. 把音频和参考素材复制到临时目录并改成纯 ASCII 文件名（scripts.inference 用 os.system 拼 ffmpeg 命令，
     路径里有空格或中文会出错），写一个只含一个任务的 YAML（video_path / audio_path / result_name）
  2. 在 MuseTalk 仓库根目录（当前工作目录，avatar_pip 用 --driver-cwd 指定）执行 scripts.inference
  3. 把 <result_dir>/<version>/lipsync.mp4 复制到 --out

与官方命令的差别：
  - 对官方 DWPose / ResNet18 的指定本地权重使用 weights_only=False；其他 torch.load 保留默认安全语义，
    推理结束恢复原函数。用 --no-patch-torch-load 关闭这一兼容处理。
  - Windows 上 scripts.inference 需要 --ffmpeg_path 指向含 ffmpeg.exe 的目录；没给 --ffmpeg-path 时自动从 PATH 推断。
  - --dry-run 只打印 YAML 与命令，不执行（用于单元测试和排错）。

版本说明：按 MuseTalk README 的 Windows 命令编写；RTX 50 系（Blackwell）需要 torch>=2.7 的 cu128 构建与配套
mmcv/mmpose，见 drivers/README.md 与 gpu_verify/。
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

RESULT_NAME = "lipsync.mp4"
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff"}


def prepare_reference(ref: Path, stage: Path, ffmpeg: str = "ffmpeg") -> Path:
    """Stage an unchanged video or a lossless, even-sized one-frame photo video.

    MuseTalk's image branch leaves save_dir_full undefined; its final yuv420p
    encoder also rejects odd dimensions. A single FFV1 frame avoids both bugs
    without editing upstream code or rescaling/cropping the user's photograph.
    """
    ref, stage = Path(ref), Path(stage)
    stage.mkdir(parents=True, exist_ok=True)
    if ref.suffix.lower() not in IMAGE_EXTENSIONS:
        target = stage / ("ref" + ref.suffix.lower())
        shutil.copyfile(ref, target)
        return target
    target = stage / "ref.mkv"
    command = [str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error", "-i", str(ref),
               "-frames:v", "1", "-r", "25", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
               "-c:v", "ffv1", "-pix_fmt", "bgr0", str(target)]
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        target.unlink(missing_ok=True)
        raise RuntimeError(f"参考照片预处理失败: {ref}\n{result.stdout[-4000:]}")
    print("参考照片已转为无损单帧视频，自动补齐偶数尺寸；原照片保持不变。", flush=True)
    return target


def validate_video(path: Path, ffprobe: str = "ffprobe") -> None:
    """Never publish an empty/truncated upstream MP4 as a successful result."""
    result = subprocess.run([str(ffprobe), "-v", "error", "-select_streams", "v:0",
                             "-show_entries", "stream=width,height:format=duration",
                             "-of", "json", str(path)], capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    try:
        data = json.loads(result.stdout)
        valid = (result.returncode == 0 and data.get("streams") and
                 float(data.get("format", {}).get("duration", 0)) > 0)
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise RuntimeError(f"MuseTalk 输出视频无效，未发布结果: {path}\n{result.stderr[-4000:]}")


def build_yaml(ref: Path, audio: Path, result_name: str = RESULT_NAME) -> str:
    return ("task_0:\n  video_path: " + json.dumps(ref.as_posix()) +
            "\n  audio_path: " + json.dumps(audio.as_posix()) +
            "\n  result_name: " + json.dumps(result_name) + "\n")


def pick_result(result_dir: Path, version: str) -> Path | None:
    """优先取 result_name 指定的文件；否则取最新的、且不是 *_concat.mp4 的结果。"""
    exact = result_dir / version / RESULT_NAME
    if exact.is_file() and exact.stat().st_size:
        return exact
    videos = [p for p in result_dir.rglob("*.mp4")
              if not p.stem.endswith("_concat") and not p.name.startswith("temp_") and p.stat().st_size]
    return max(videos, key=lambda p: p.stat().st_mtime) if videos else None


def build_command(args, cfg: Path, result_dir: Path) -> list[str]:
    infer_args = ["--inference_config", str(cfg), "--result_dir", str(result_dir),
                  "--unet_model_path", args.unet_model, "--unet_config", args.unet_config,
                  "--version", args.version]
    ffmpeg_path = args.ffmpeg_path
    if not ffmpeg_path:
        exe = shutil.which("ffmpeg")
        if exe:
            ffmpeg_path = str(Path(exe).parent)
    if ffmpeg_path:
        infer_args += ["--ffmpeg_path", ffmpeg_path]
    if args.use_float16:
        infer_args.append("--use_float16")
    if args.extra:
        toks = shlex.split(args.extra, posix=(os.name != "nt"))
        if os.name == "nt":
            toks = [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'" else t for t in toks]
        infer_args += toks
    if args.no_patch_torch_load:
        return [args.python, "-m", "scripts.inference"] + infer_args
    return [args.python, str(Path(__file__).with_name("musetalk_runtime.py")),
            "--trusted-checkpoint", str(Path(args.repo).resolve() / "models/dwpose/dw-ll_ucoco_384.pth"),
            "--trusted-checkpoint", str(Path(args.repo).resolve() / "models/face-parse-bisent/resnet18-5c106cde.pth"),
            "--"] + infer_args


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="MuseTalk 单页口型同步（avatar_pip 驱动）")
    ap.add_argument("--audio", required=True)
    ap.add_argument("--ref", required=True, help="参考视频 / 图片 / 图片目录")
    ap.add_argument("--out", required=True)
    ap.add_argument("--repo", default=".", help="MuseTalk checkout; defaults to current directory")
    ap.add_argument("--work-dir", help="ASCII staging directory without spaces")
    ap.add_argument("--version", choices=("v1", "v15"), default="v15", help="v1 或 v15")
    ap.add_argument("--unet-model", default=os.path.join("models", "musetalkV15", "unet.pth"))
    ap.add_argument("--unet-config", default=os.path.join("models", "musetalkV15", "musetalk.json"))
    ap.add_argument("--ffmpeg-path", default="", help="含 ffmpeg 可执行文件的目录；缺省从 PATH 推断")
    ap.add_argument("--use-float16", action="store_true", help="半精度推理，显存减半")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--extra", default="", help="透传给 scripts.inference 的其他参数")
    ap.add_argument("--no-patch-torch-load", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="只打印 YAML 与命令")
    args = ap.parse_args(argv)

    audio, ref, out = Path(args.audio).resolve(), Path(args.ref).resolve(), Path(args.out).resolve()
    repo = Path(args.repo).resolve()
    if out in (audio, ref):
        raise ValueError("Output must differ from input files")
    if not args.dry_run:
        if not audio.is_file() or not ref.exists():
            raise FileNotFoundError("Reference and audio must exist")
        if not (repo / "scripts/inference.py").is_file():
            raise FileNotFoundError(f"MuseTalk checkout not found: {repo}")
    if args.version == "v1" and args.unet_model.endswith(os.path.join("musetalkV15", "unet.pth")):
        args.unet_model = os.path.join("models", "musetalk", "pytorch_model.bin")
        args.unet_config = os.path.join("models", "musetalk", "musetalk.json")

    work = Path(args.work_dir).resolve() if args.work_dir else Path(tempfile.gettempdir())
    if not str(work).isascii() or any(c.isspace() for c in str(work)):
        raise ValueError("MuseTalk requires an ASCII staging path without spaces; provide --work-dir")
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="musetalk_", dir=work) as td:
        td = Path(td)
        # 纯 ASCII、无空格的输入副本
        safe_audio = td / ("audio" + audio.suffix.lower())
        safe_ref = td / ("ref" + ("" if ref.is_dir() else ref.suffix.lower()))
        if not args.dry_run:
            shutil.copyfile(audio, safe_audio)
            if ref.is_dir():
                safe_ref.mkdir()
                images = sorted(p for p in ref.iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg"))
                if not images:
                    raise ValueError("Reference directory contains no images")
                for number, source in enumerate(images):
                    shutil.copyfile(source, safe_ref / f"{number:08d}{source.suffix.lower()}")
            else:
                ffmpeg = str(Path(args.ffmpeg_path) / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")) if args.ffmpeg_path else "ffmpeg"
                safe_ref = prepare_reference(ref, td, ffmpeg)
        cfg = td / "task.yaml"
        cfg.write_text(build_yaml(safe_ref, safe_audio), encoding="utf-8")
        result_dir = td / "result"
        cmd = build_command(args, cfg, result_dir)
        if args.dry_run:
            print(cfg.read_text(encoding="utf-8"))
            print(" ".join(shlex.quote(c) if os.name != "nt" else c for c in cmd))
            return
        subprocess.run(cmd, cwd=repo, check=True)
        result = pick_result(result_dir, args.version)
        if result is None:
            sys.exit("MuseTalk 没有在结果目录生成 mp4")
        ffprobe = str(Path(args.ffmpeg_path) / ("ffprobe.exe" if os.name == "nt" else "ffprobe")) if args.ffmpeg_path else "ffprobe"
        validate_video(result, ffprobe)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(result, out)
        print(f"ok: {out}")


if __name__ == "__main__":
    main()
