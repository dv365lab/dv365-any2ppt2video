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
  - 默认给 torch.load 打补丁（weights_only=False）。torch>=2.6 默认 weights_only=True，会读不了 MuseTalk 的
    pickled 权重；补丁只作用于本子进程。用 --no-patch-torch-load 关闭。
  - Windows 上 scripts.inference 需要 --ffmpeg_path 指向含 ffmpeg.exe 的目录；没给 --ffmpeg-path 时自动从 PATH 推断。
  - --dry-run 只打印 YAML 与命令，不执行（用于单元测试和排错）。

版本说明：按 MuseTalk README 的 Windows 命令编写；RTX 50 系（Blackwell）需要 torch>=2.7 的 cu128 构建与配套
mmcv/mmpose，见 drivers/README.md 与 gpu_verify/。
"""
from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BOOTSTRAP = (
    "import functools, runpy, sys, torch; "
    "torch.load = functools.partial(torch.load, weights_only=False); "
    "sys.argv = ['scripts.inference'] + sys.argv[1:]; "
    "runpy.run_module('scripts.inference', run_name='__main__', alter_sys=True)"
)


RESULT_NAME = "lipsync.mp4"


def build_yaml(ref: Path, audio: Path, result_name: str = RESULT_NAME) -> str:
    return (f'task_0:\n  video_path: "{ref.as_posix()}"\n  audio_path: "{audio.as_posix()}"\n'
            f'  result_name: "{result_name}"\n')


def pick_result(result_dir: Path, version: str) -> Path | None:
    """优先取 result_name 指定的文件；否则取最新的、且不是 *_concat.mp4 的结果。"""
    exact = result_dir / version / RESULT_NAME
    if exact.exists():
        return exact
    videos = [p for p in result_dir.rglob("*.mp4") if not p.stem.endswith("_concat")]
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
        infer_args += shlex.split(args.extra, posix=(os.name != "nt"))
    if args.no_patch_torch_load:
        return [args.python, "-m", "scripts.inference"] + infer_args
    return [args.python, "-c", BOOTSTRAP] + infer_args


def main() -> None:
    ap = argparse.ArgumentParser(description="MuseTalk 单页口型同步（avatar_pip 驱动）")
    ap.add_argument("--audio", required=True)
    ap.add_argument("--ref", required=True, help="参考视频 / 图片 / 图片目录")
    ap.add_argument("--out", required=True)
    ap.add_argument("--version", default="v15", help="v1 或 v15")
    ap.add_argument("--unet-model", default=os.path.join("models", "musetalkV15", "unet.pth"))
    ap.add_argument("--unet-config", default=os.path.join("models", "musetalkV15", "musetalk.json"))
    ap.add_argument("--ffmpeg-path", default="", help="含 ffmpeg 可执行文件的目录；缺省从 PATH 推断")
    ap.add_argument("--use-float16", action="store_true", help="半精度推理，显存减半")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--extra", default="", help="透传给 scripts.inference 的其他参数")
    ap.add_argument("--no-patch-torch-load", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="只打印 YAML 与命令")
    args = ap.parse_args()

    audio, ref, out = Path(args.audio).resolve(), Path(args.ref).resolve(), Path(args.out).resolve()
    if args.version == "v1" and args.unet_model.endswith(os.path.join("musetalkV15", "unet.pth")):
        args.unet_model = os.path.join("models", "musetalk", "pytorch_model.bin")
        args.unet_config = os.path.join("models", "musetalk", "musetalk.json")

    with tempfile.TemporaryDirectory(prefix="musetalk_") as td:
        td = Path(td)
        # 纯 ASCII、无空格的输入副本
        safe_audio = td / ("audio" + audio.suffix.lower())
        safe_ref = td / ("ref" + ("" if ref.is_dir() else ref.suffix.lower()))
        if not args.dry_run:
            shutil.copyfile(audio, safe_audio)
            if ref.is_dir():
                shutil.copytree(ref, safe_ref)
            else:
                shutil.copyfile(ref, safe_ref)
        cfg = td / "task.yaml"
        cfg.write_text(build_yaml(safe_ref, safe_audio), encoding="utf-8")
        result_dir = td / "result"
        cmd = build_command(args, cfg, result_dir)
        if args.dry_run:
            print(cfg.read_text(encoding="utf-8"))
            print(" ".join(shlex.quote(c) if os.name != "nt" else c for c in cmd))
            return
        subprocess.run(cmd, check=True)
        result = pick_result(result_dir, args.version)
        if result is None:
            sys.exit("MuseTalk 没有在结果目录生成 mp4")
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(result, out)
        print(f"ok: {out}")


if __name__ == "__main__":
    main()
