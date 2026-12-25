#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
avatar_pip.py —— 数字人画中画后处理：给 ppt2video 的成片叠加口型同步的数字人小窗

主流水线（ppt2video.py）不变，本脚本读取它的 build 目录（timeline.json、每页 wav），
按页生成/裁切数字人片段，拼成一条与成片等长的"数字人轨"，再用 FFmpeg 以圆形/圆角小窗叠加到画面角落。

四种数字人来源（--driver）：
  musetalk  使用本机 MuseTalk 按每页音频生成口型，自动发现项目内 .gpu-lab 安装
  cmd     每页音频交给任意口型同步命令生成（MuseTalk / LatentSync / Duix.Avatar 等），模板占位符：
          {audio} 本页 wav   {ref} 参考图/参考视频   {out} 输出 mp4   {dur} 本页秒数   {fps} {size}
  static  不做口型：参考图片静止显示，或参考视频循环播放（占位、测试、"虚拟听众"场景）
  video   --avatar-video 给一段已经做好的、与成片音频对齐的整段数字人视频，只负责裁切与叠加

用法：
  python avatar_pip.py deck.mp4 --driver musetalk --ref me.png
  python avatar_pip.py deck.mp4 --driver cmd --ref me.mp4 \\
      --driver-cmd "python drivers/latentsync_driver.py --audio {audio} --ref {ref} --out {out}"
  python avatar_pip.py deck.mp4 --driver static --ref me.png --shape circle --pos br --size 0.22
  python avatar_pip.py deck.mp4 --driver video --avatar-video avatar_full.mp4 --chroma 0x00FF00:0.12:0.08
  python avatar_pip.py deck.mp4 --driver cmd --ref me.mp4 --driver-cmd "..." --idle idle.mp4   # 无口播页用待机视频，省 GPU

备注标记（由 ppt2video.py 写进 timeline.json）：
  [avatar=off]            本页不叠加小窗（代码页、波形页不被遮挡）
  [avatar=tl|tr|bl|br]    本页改小窗位置

依赖：ffmpeg/ffprobe；圆形/圆角遮罩与描边需要 Pillow（pip install pillow），没有则退化为矩形。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Optional

__version__ = "0.5.0"

POSITION_PERCENT = {
    "tl": (0, 0), "tc": (50, 0), "tr": (100, 0),
    "ml": (0, 50), "mc": (50, 50), "mr": (100, 50),
    "bl": (0, 100), "bc": (50, 100), "br": (100, 100),
}
POSITIONS = tuple(POSITION_PERCENT)


# ------------------------------------------------------------------ 工具
def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def die(msg: str, code: int = 1) -> None:
    print(f"错误: {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def run(cmd, verbose: bool = False, cwd: Optional[Path] = None, live: bool = False,
        env: Optional[dict[str, str]] = None) -> str:
    cmd = [str(c) for c in cmd]
    if verbose:
        log("$ " + " ".join(shlex.quote(c) for c in cmd))
    if live:
        p = subprocess.run(cmd, cwd=cwd, env=env)
        if p.returncode != 0:
            raise RuntimeError(f"命令失败 (exit {p.returncode}): {cmd[0]}")
        return ""
    p = subprocess.run(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        tail = "\n".join(p.stdout.splitlines()[-30:])
        raise RuntimeError(f"命令失败 (exit {p.returncode}): {cmd[0]}\n{tail}")
    return p.stdout


def ffprobe_video(path: Path) -> dict:
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0",
               "-show_entries", "stream=width,height,r_frame_rate,duration:format=duration", "-of", "json", path])
    data = json.loads(out)
    if not data.get("streams"):
        raise ValueError(f"没有视频流: {path}")
    st = data["streams"][0]
    num, den = st["r_frame_rate"].split("/")
    return {"width": int(st["width"]), "height": int(st["height"]),
            "fps": float(num) / (float(den) or 1),
            "duration": float(st.get("duration", data["format"]["duration"]))}


def probe_duration(path: Path) -> float:
    return float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                      "-of", "default=nw=1:nk=1", path]).strip())


def is_image(path: Path) -> bool:
    return path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp")


def split_cmd(template: str, windows: Optional[bool] = None) -> list[str]:
    """切分命令模板；Windows 遵循 CRT 双引号/反斜杠规则，不通过 shell。"""
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return shlex.split(template)
    result, index = [], 0
    while index < len(template):
        while index < len(template) and template[index].isspace():
            index += 1
        if index == len(template):
            break
        token, quoted = [], False
        while index < len(template) and (quoted or not template[index].isspace()):
            slashes = 0
            while index < len(template) and template[index] == "\\":
                slashes += 1
                index += 1
            if index < len(template) and template[index] == '"':
                token.append("\\" * (slashes // 2))
                if slashes % 2:
                    token.append('"')
                elif quoted and index + 1 < len(template) and template[index + 1] == '"':
                    token.append('"')
                    index += 1
                else:
                    quoted = not quoted
                index += 1
            else:
                token.append("\\" * slashes)
                if index < len(template) and (quoted or not template[index].isspace()):
                    token.append(template[index])
                    index += 1
        if quoted:
            raise ValueError("命令模板存在未闭合的双引号")
        result.append("".join(token))
    return result


def load_template(spec: str) -> str:
    """--driver-cmd 支持 @file：从文件读取模板，避免在 shell 里转义嵌套引号。"""
    if spec and spec.startswith("@"):
        # utf-8-sig：Windows PowerShell 5.1 的 Set-Content -Encoding UTF8 会带 BOM
        return Path(spec[1:]).expanduser().read_text(encoding="utf-8-sig").strip()
    return spec


def file_sha1(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    h.update(str(path.stat().st_size).encode())
    return h.hexdigest()


# ------------------------------------------------------------------ 几何
def parse_size(spec: str, main_w: int, main_h: int, shape: str):
    """--size 0.22 / 0.3x0.17 / 420x236 → 像素 (w, h)，偶数；circle 强制正方形。"""
    parts = spec.lower().split("x")
    vals = [float(p) for p in parts]
    if len(vals) not in (1, 2) or any(not math.isfinite(v) or v <= 0 for v in vals):
        raise ValueError("--size 需要一个或两个正数，例如 0.22、0.3x0.17、420x236")
    w = vals[0] * main_w if vals[0] <= 1 else vals[0]
    h = (vals[1] * main_w if vals[1] <= 1 else vals[1]) if len(vals) > 1 else w
    if shape == "circle":
        w = h = min(w, h)
    w, h = int(round(w / 2) * 2), int(round(h / 2) * 2)
    return max(w, 2), max(h, 2)


def position_percent(pos: str) -> tuple[float, float]:
    """Percentage of the travel available after accounting for the window and margins."""
    if pos in POSITION_PERCENT:
        return POSITION_PERCENT[pos]
    try:
        x, y = (float(s.strip().removesuffix("%")) for s in pos.split(","))
        if 0 <= x <= 100 and 0 <= y <= 100:
            return x, y
    except (ValueError, AttributeError):
        pass
    raise ValueError("数字人位置应为九宫格位置或 0–100 的横、纵百分比，例如 75,20")


def parse_position(pos: str) -> str:
    if pos in POSITION_PERCENT:
        return pos
    x, y = position_percent(pos)
    return f"{x:g},{y:g}"


def default_margin(pos: str, main_w: int) -> int:
    """Keep the inset for other presets, but let top-right and free placement reach the edges."""
    return 0 if pos == "tr" or pos not in POSITIONS else round(main_w * .03)


def position_xy(pos: str, main_w: int, main_h: int, w: int, h: int, margin: Optional[int] = None):
    x, y = position_percent(pos)
    if margin is None:
        margin = default_margin(pos, main_w)
    return (margin + round((main_w - w - 2 * margin) * x / 100),
            margin + round((main_h - h - 2 * margin) * y / 100))


def plan_segments(timeline: list, default_pos: str) -> list:
    """timeline → [(start, end, pos|None)]，相邻同位置的页合并；pos 为 None 表示该段不显示小窗。"""
    segs = []
    for t in timeline:
        val = avatar_state(t)
        if val == "off":
            pos = None
        elif val in POSITIONS:
            pos = val
        else:
            pos = default_pos
        start, end = float(t["start"]), float(t["start"]) + float(t["duration"])
        if segs and segs[-1][2] == pos and abs(segs[-1][1] - start) < 1e-3:
            segs[-1] = (segs[-1][0], end, pos)
        else:
            segs.append((start, end, pos))
    return segs


def enable_expr(intervals: list) -> str:
    # [start, end): a boundary frame belongs only to the new page/position.
    return "+".join(f"gte(t,{a:.6f})*lt(t,{b:.6f})" for a, b in intervals)


def avatar_state(entry: dict) -> str:
    default = "off" if entry.get("kind") in ("intro", "outro", "gap") else "on"
    return str(entry.get("avatar") or default).lower()


def prepare_timeline(timeline: list, total: float, fps: int) -> list:
    """校验绝对时间轴并补齐空档，防止素材串接后相对成片发生偏移。"""
    if not isinstance(timeline, list) or not timeline:
        raise ValueError("timeline.json 必须是非空的页面数组")
    if not math.isfinite(total) or total <= 0 or fps <= 0:
        raise ValueError("视频时长和帧率必须为正数")
    result, cursor = [], 0.0
    for entry in timeline:
        if not isinstance(entry, dict):
            raise ValueError("timeline.json 的每一项必须是对象")
        start, duration = float(entry["start"]), float(entry["duration"])
        if not all(math.isfinite(v) for v in (start, duration)) or start < 0 or duration <= 0:
            raise ValueError("时间轴 start 必须非负，duration 必须为正数，不能含 NaN/Infinity")
        end = start + duration
        if start < cursor - 1e-6:
            raise ValueError("时间轴页面重叠或未按 start 排序")
        if end > total + max(1 / fps, 0.05):
            raise ValueError(f"时间轴结束 {end:.3f}s 超出视频时长 {total:.3f}s")
        if avatar_state(entry) not in ("on", "off", *POSITIONS):
            raise ValueError(f"未知 avatar 标记: {entry.get('avatar')}")
        if start > cursor + 1e-6:
            result.append({"kind": "gap", "start": cursor, "duration": start - cursor, "avatar": "off"})
        if start < total:
            result.append({**entry, "start": start, "duration": min(end, total) - start})
        cursor = end
    if cursor < total - 1e-6:
        result.append({"kind": "gap", "start": cursor, "duration": total - cursor, "avatar": "off"})
    return result


def generation_cache_key(driver: "CmdDriver", audio: Path, ref: Optional[Path],
                         duration: float, fps: int, size: tuple, *, legacy=False) -> str:
    cwd = (driver.cwd or Path.cwd()).resolve()
    dependencies = {}
    for token in split_cmd(driver.template):
        if "{" not in token:
            candidate = Path(token)
            if not candidate.is_absolute():
                candidate = cwd / candidate
            if candidate.is_file():
                dependencies[str(candidate.resolve())] = file_sha1(candidate)
    payload = {"schema": 2, "template": driver.template, "cwd": str(cwd),
               "dependencies": dependencies, "reference": file_sha1(ref) if ref else None,
               "audio": file_sha1(audio), "duration": round(duration, 9), "fps": fps, "size": size}
    if hasattr(driver, "cache_identity"):
        payload["driver_identity"] = driver.cache_identity
    # MuseTalk generates the source at reference resolution. Only normalize_clip
    # uses the display size. A custom command can consume {size} during inference.
    if driver.name == "musetalk" and not legacy:
        del payload["size"]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:32]


# ------------------------------------------------------------------ 遮罩
def make_mask(shape: str, w: int, h: int, radius: float, path: Path) -> Optional[Path]:
    """白色形状、黑色背景的灰度遮罩；rect 不需要遮罩。没有 Pillow 时返回 None（退化为矩形）。"""
    if shape == "rect":
        return None
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        log("警告: 未安装 Pillow，圆形/圆角遮罩不可用，退化为矩形（pip install pillow）")
        return None
    scale = 4  # 超采样抗锯齿
    img = Image.new("L", (w * scale, h * scale), 0)
    d = ImageDraw.Draw(img)
    if shape == "circle":
        d.ellipse([0, 0, w * scale - 1, h * scale - 1], fill=255)
    else:
        r = int(min(w, h) * radius * scale)
        d.rounded_rectangle([0, 0, w * scale - 1, h * scale - 1], radius=r, fill=255)
    img.resize((w, h), Image.LANCZOS).save(path)
    return path


def make_ring(shape: str, w: int, h: int, radius: float, border: int, color: str, path: Path) -> Optional[Path]:
    """描边图层（RGBA），与小窗同尺寸，叠在数字人之上。"""
    if border <= 0:
        return None
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    scale = 4
    img = Image.new("RGBA", (w * scale, h * scale), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    bw = border * scale
    box = [bw // 2, bw // 2, w * scale - 1 - bw // 2, h * scale - 1 - bw // 2]
    if shape == "circle":
        d.ellipse(box, outline=color, width=bw)
    elif shape == "rounded":
        d.rounded_rectangle(box, radius=int(min(w, h) * radius * scale), outline=color, width=bw)
    else:
        d.rectangle(box, outline=color, width=bw)
    img.resize((w, h), Image.LANCZOS).save(path)
    return path


# ------------------------------------------------------------------ 数字人来源
class Driver:
    name = "base"

    def generate(self, audio: Path, ref: Path, out: Path, duration: float, fps: int, size: tuple) -> None:
        raise NotImplementedError


class CmdDriver(Driver):
    """任意命令行口型同步工具；占位符在分词之后逐个替换，带空格的路径不会被拆开。"""
    name = "cmd"

    def __init__(self, template: str, cwd: Optional[Path], verbose: bool,
                 env: Optional[dict[str, str]] = None):
        template = load_template(template or "")
        if not template:
            die("--driver cmd 需要同时给出 --driver-cmd 模板（或 @文件）")
        if "{out}" not in template:
            raise ValueError("--driver-cmd 模板必须包含 {out} 输出占位符")
        split_cmd(template)  # Reject malformed quoting before creating any files.
        self.template, self.cwd, self.verbose = template, cwd, verbose
        self.env = dict(env) if env else None

    def generate(self, audio, ref, out, duration, fps, size):
        mapping = {"{audio}": str(audio.resolve()), "{ref}": str(ref.resolve()) if ref else "",
                   "{out}": str(out.resolve()), "{dur}": f"{duration:.3f}", "{fps}": str(fps),
                   "{size}": f"{size[0]}x{size[1]}"}
        cmd = []
        for tok in split_cmd(self.template):
            for k, v in mapping.items():
                tok = tok.replace(k, v)
            cmd.append(tok)
        if self.name == "musetalk":
            environment = {**os.environ, **(self.env or {}), "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
            run(cmd, verbose=self.verbose, cwd=self.cwd, env=environment, live=True)
        elif self.env:
            run(cmd, verbose=self.verbose, cwd=self.cwd, env={**os.environ, **self.env})
        else:
            run(cmd, verbose=self.verbose, cwd=self.cwd)
        if not out.exists():
            raise RuntimeError(f"数字人命令没有生成文件: {out}")


class MuseTalkSessionDriver(CmdDriver):
    """Reuse one GPU process for all uncached pages in the current video task."""
    def __init__(self, base, command):
        self.__dict__.update(base.__dict__)
        self.worker_command = command
        self.client = None

    def generate(self, audio, ref, out, duration, fps, size):
        from drivers.musetalk_session import SessionClient
        if self.client is None:
            environment = {**os.environ, **(self.env or {}), "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
            self.client = SessionClient(self.worker_command, self.cwd, environment)
        response = self.client.request({"op": "generate", "audio": str(audio.resolve()),
                                      "ref": str(ref.resolve()), "out": str(out.resolve())})
        if not out.is_file():
            raise RuntimeError("常驻推理没有生成视频")
        log(f"本页推理 {response.get('elapsed', 0):.1f}s；模型加载 {response.get('model_loads', 0)} 次，"
            f"参考准备 {response.get('reference_preparations', 0)} 次")

    def close(self):
        if self.client is not None:
            self.client.close()


def build_musetalk_driver(args, project_root: Optional[Path] = None) -> CmdDriver:
    """构造内置口型驱动；检查本地安装，不下载模型，也不回退到静态画面。

    默认安装布局来自 gpu_verify/verify_musetalk_win.ps1。指定 checkout 后，
    默认使用其同级 venv/work；其他布局可分别指定 Python 和 ASCII 工作目录。
    """
    if args.driver_cmd or args.driver_cwd:
        raise ValueError("MuseTalk 模式不使用 --driver-cmd/--driver-cwd；自定义命令请选择 --driver cmd")
    reference = getattr(args, "ref", None)
    if reference and Path(reference).suffix.lower() not in (
            ".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".avi", ".mp4", ".mov", ".flv", ".mkv"):
        raise ValueError("MuseTalk 不支持此参考素材格式，请使用 PNG、JPG 图片或 MP4 视频")
    project = (project_root or Path(__file__).resolve().parent).resolve()
    repo = Path(args.musetalk_root).expanduser().resolve() if args.musetalk_root else project / ".gpu-lab/MuseTalk"
    lab = repo.parent
    python = (Path(args.musetalk_python).expanduser().resolve() if args.musetalk_python
              else lab / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
    work = Path(args.musetalk_work_dir).expanduser().resolve() if args.musetalk_work_dir else lab / "work"
    if not (repo / "scripts/inference.py").is_file():
        raise FileNotFoundError(f"找不到 MuseTalk scripts/inference.py: {repo}。请用 --musetalk-root 指定已安装的仓库")
    if not python.is_file():
        raise FileNotFoundError(f"找不到 MuseTalk Python: {python}。请用 --musetalk-python 指定已安装推理依赖的解释器")
    if not str(work).isascii() or any(c.isspace() for c in str(work)):
        raise ValueError("MuseTalk 工作目录必须是无空格的 ASCII 路径，请用 --musetalk-work-dir 指定")
    if work.exists() and not work.is_dir():
        raise ValueError(f"--musetalk-work-dir 必须是目录: {work}")
    version = args.musetalk_version
    if version not in ("v1", "v15"):
        raise ValueError("--musetalk-version 只能为 v1 或 v15")
    unet = ("musetalk/pytorch_model.bin", "musetalk/musetalk.json") if version == "v1" else (
        "musetalkV15/unet.pth", "musetalkV15/musetalk.json")
    assets = [repo / "models" / relative for relative in (*unet,
              "sd-vae/config.json", "sd-vae/diffusion_pytorch_model.bin",
              "whisper/config.json", "whisper/preprocessor_config.json", "whisper/pytorch_model.bin",
              "dwpose/dw-ll_ucoco_384.pth", "face-parse-bisent/79999_iter.pth",
              "face-parse-bisent/resnet18-5c106cde.pth")]
    missing = [str(path) for path in assets if not path.is_file() or path.stat().st_size == 0]
    if missing:
        raise FileNotFoundError("MuseTalk 模型缺失或为空，请先完成 gpu_verify 安装或指定完整的 --musetalk-root：\n" +
                                "\n".join(missing))
    for path in assets:
        with path.open("rb") as stream:
            stream.read(1)  # Detect unreadable checkpoints before starting inference.
    wrapper = project / "drivers/musetalk_driver.py"
    runtime = project / "drivers/musetalk_runtime.py"
    for path in (wrapper, runtime):
        if not path.is_file():
            raise FileNotFoundError(f"缺少项目 MuseTalk 接线脚本: {path}")
    command = [str(python), str(wrapper), "--audio", "{audio}", "--ref", "{ref}", "--out", "{out}",
               "--repo", str(repo), "--work-dir", str(work), "--version", version]
    if not args.musetalk_fp32:
        command.append("--use-float16")
    batch_size = getattr(args, "musetalk_batch_size", 0)
    if type(batch_size) is not int or not 0 <= batch_size <= 64:
        raise ValueError("--musetalk-batch-size 应为 0（自动）或 1..64")
    if batch_size:
        command += ["--extra", f"--batch_size {batch_size}"]
    template = subprocess.list2cmdline(command) if os.name == "nt" else shlex.join(command)
    cache_env = {name: str(lab / folder) for name, folder in (
        ("TORCH_HOME", "torch-cache"), ("HF_HOME", "hf-cache")) if (lab / folder).is_dir()}
    driver = CmdDriver(template, repo, args.verbose, env=cache_env)
    driver.name = "musetalk"
    # Avoid hashing gigabytes of checkpoint data for each slide. Replaced/updated
    # checkpoints invalidate the cache using size and nanosecond modification time.
    fast_runtime = project / "drivers/musetalk_fast.py"
    driver.cache_identity = {"models": {str(path): [path.stat().st_size, path.stat().st_mtime_ns] for path in assets},
                             "runtime": file_sha1(runtime),
                             "fast_runtime": file_sha1(fast_runtime) if fast_runtime.is_file() else None,
                             "inference": file_sha1(repo / "scripts/inference.py"),
                             "cache_env": cache_env}
    worker = project / "drivers/musetalk_worker.py"
    pipeline = project / "drivers/musetalk_session.py"
    if worker.is_file() and not getattr(args, "musetalk_single_shot", False):
        worker_command = [str(python), "-u", str(worker), "--repo", str(repo), "--work-dir", str(work),
                          "--version", version, "--batch-size", str(batch_size)]
        if not args.musetalk_fp32:
            worker_command.append("--use-float16")
        driver.cache_identity["worker"] = file_sha1(worker)
        driver.cache_identity["pipeline"] = file_sha1(pipeline)
        driver = MuseTalkSessionDriver(driver, worker_command)
    return driver


def frame_boundary(seconds: float, fps: int) -> int:
    return math.ceil(seconds * fps - 1e-7)


def loop_source_clip(ref: Path, dst: Path, duration: float, w: int, h: int, fps: int, verbose: bool,
                     frames: Optional[int] = None, *, video_encoder: str = "auto", cpu_threads: int = 4):
    """参考图静止 / 参考视频循环，裁成 duration 秒的小窗尺寸片段。"""
    from video_encoding import run_video_encode
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={fps},format=yuv420p"
    def command(choice):
        options = ["-loop", "1", "-framerate", str(fps)] if is_image(ref) else ["-stream_loop", "-1"]
        return ([choice.ffmpeg, "-y", "-hide_banner", "-loglevel", "error"] + choice.global_args()
                + options + choice.input_args() + ["-i", ref,
                   "-frames:v", str(frames if frames is not None else frame_boundary(duration, fps)), "-an", "-vf", vf]
                + choice.video_args() + [dst])
    return run_video_encode(command, runner=run, mode=video_encoder, crf=18, preset="veryfast",
                            cpu_threads=cpu_threads, size=(w, h), progress=log, runner_kwargs={"verbose": verbose})


def normalize_clip(src: Path, dst: Path, duration: float, w: int, h: int, fps: int, verbose: bool,
                   frames: Optional[int] = None, *, video_encoder: str = "auto", cpu_threads: int = 4):
    """把生成的数字人片段统一成小窗尺寸/帧率，并精确裁到 duration（不够则定格最后一帧补足）。"""
    from video_encoding import run_video_encode
    vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={fps},"
          f"tpad=stop_mode=clone:stop_duration={duration + 1:.3f},format=yuv420p")
    def command(choice):
        return ([choice.ffmpeg, "-y", "-hide_banner", "-loglevel", "error"] + choice.global_args()
                + choice.input_args() + ["-i", src,
                  "-frames:v", str(frames if frames is not None else frame_boundary(duration, fps)), "-an", "-vf", vf]
                + choice.video_args() + [dst])
    return run_video_encode(command, runner=run, mode=video_encoder, crf=18, preset="veryfast",
                            cpu_threads=cpu_threads, size=(w, h), progress=log, runner_kwargs={"verbose": verbose})


def black_clip(dst: Path, duration: float, w: int, h: int, fps: int, verbose: bool,
               frames: Optional[int] = None, *, video_encoder: str = "auto", cpu_threads: int = 4):
    from video_encoding import run_video_encode
    def command(choice):
        return ([choice.ffmpeg, "-y", "-hide_banner", "-loglevel", "error"] + choice.global_args()
                + ["-f", "lavfi"] + choice.input_args() + ["-i", f"color=black:size={w}x{h}:rate={fps}",
                  "-frames:v", str(frames if frames is not None else frame_boundary(duration, fps))]
                + choice.video_args() + ["-pix_fmt", "yuv420p", dst])
    return run_video_encode(command, runner=run, mode=video_encoder, crf=18, preset="veryfast",
                            cpu_threads=cpu_threads, size=(w, h), progress=log, runner_kwargs={"verbose": verbose})


def _build_track_from_driver(timeline: list, segments: list, build: Path, args, driver: Optional[Driver],
                            w: int, h: int, fps: int) -> Path:
    """逐页生成数字人片段并拼接成整条轨。[avatar=off] 的页用黑场占位，保持时间轴对齐。"""
    av_dir = build / "avatar"
    cache = build / "avatar_cache"
    av_dir.mkdir(exist_ok=True)
    cache.mkdir(exist_ok=True)
    old_sizes = {(w, h)}
    if args.driver == "musetalk" and not args.force and (av_dir / "track.mp4").is_file():
        try:
            old_track = ffprobe_video(av_dir / "track.mp4")
            old_sizes.add((old_track["width"], old_track["height"]))
        except (RuntimeError, ValueError, KeyError):
            pass  # A damaged previous track does not invalidate its source clips.
    ref = Path(args.ref).resolve() if args.ref else None
    idle = Path(args.idle).resolve() if args.idle else None
    clips: list[Path] = []
    encoding_mode = getattr(args, "video_encoder", "auto")
    cpu_threads = getattr(args, "cpu_threads", 4)
    clip_jobs = []
    track_encoder = None

    def encode_clip(function, parameters):
        nonlocal encoding_mode, track_encoder
        choice = function(*parameters, video_encoder=encoding_mode, cpu_threads=cpu_threads)
        if track_encoder is not None and choice.codec != track_encoder.codec:
            # Runtime NVENC fallback must not create a concatenation of different
            # H.264 parameter sets. Re-encode from original inputs/raw cache only.
            if encoding_mode != "auto" or choice.codec != "libx264":
                raise RuntimeError("数字人片段编码器不一致，无法安全拼接")
            log("NVENC 已回退 CPU；统一重编码本次已有片段，保留口型推理缓存")
            for previous_function, previous_parameters in clip_jobs:
                previous_function(*previous_parameters, video_encoder="cpu", cpu_threads=cpu_threads)
        if choice.codec == "libx264":
            encoding_mode = "cpu"
        track_encoder = choice
        clip_jobs.append((function, parameters))

    for index, t in enumerate(timeline):
        dur = float(t["duration"])
        frames = frame_boundary(float(t["start"]) + dur, fps) - frame_boundary(float(t["start"]), fps)
        if frames <= 0:
            continue
        label = t.get("slide", t.get("kind", index + 1))
        # Sequence index avoids collisions when external timelines repeat slide numbers.
        dst = av_dir / f"segment_{index:04d}.mp4"
        state = avatar_state(t)
        if state == "off":
            encode_clip(black_clip, (dst, dur, w, h, fps, args.verbose, frames))
            log(f"  页面 {label}: 关闭小窗（黑场占位 {dur:.1f}s）")
        elif args.driver == "static":
            encode_clip(loop_source_clip, (ref, dst, dur, w, h, fps, args.verbose, frames))
        elif idle and not t.get("has_speech", True):
            encode_clip(loop_source_clip, (idle, dst, dur, w, h, fps, args.verbose, frames))
            log(f"  页面 {label}: 无口播，使用待机视频 {dur:.1f}s")
        else:
            if not t.get("audio"):
                raise ValueError(f"页面 {label} 缺少 audio 字段")
            audio = build / t["audio"]
            if not audio.exists():
                die(f"找不到页面 {label} 音频 {audio}，请先完整运行 ppt2video.py")
            key = generation_cache_key(driver, audio, ref, dur, fps, (w, h))
            raw = cache / f"{key}.mp4"
            if args.driver == "musetalk" and not args.force and not raw.exists():
                for old_size in old_sizes:
                    old_key = generation_cache_key(driver, audio, ref, dur, fps, old_size, legacy=True)
                    old_raw = cache / f"{old_key}.mp4"
                    if old_raw.is_file():
                        try:
                            raw.hardlink_to(old_raw)
                        except OSError:
                            raw = old_raw
                        break
            cached = raw.exists() and not args.force
            if cached:
                try:
                    cached = ffprobe_video(raw)["duration"] > 0
                except (RuntimeError, ValueError, KeyError):
                    cached = False
            if cached:
                log(f"  页面 {label}: 数字人片段命中缓存")
            else:
                log(f"  页面 {label}: 生成数字人片段 {dur:.1f}s ...")
                temporary = cache / f"{key}.{uuid.uuid4().hex}.partial.mp4"
                try:
                    driver.generate(audio, ref, temporary, dur, fps, (w, h))
                    if ffprobe_video(temporary)["duration"] <= 0:
                        raise ValueError("数字人命令生成了空视频")
                    temporary.replace(raw)
                except Exception as e:
                    raise RuntimeError(f"页面 {label} 数字人生成失败: {e}") from e
                finally:
                    temporary.unlink(missing_ok=True)
            encode_clip(normalize_clip, (raw, dst, dur, w, h, fps, args.verbose, frames))
        clips.append(dst)
    lst = av_dir / "list.txt"
    lst.write_text("ffconcat version 1.0\n" + "".join(f"file '{c.name}'\n" for c in clips), encoding="utf-8")
    track = av_dir / "track.mp4"
    if track_encoder is None:
        raise ValueError("时间轴未产生可编码的视频帧")
    run([track_encoder.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
         *track_encoder.input_args(), "-i", lst,
         "-c", "copy", track],
        cwd=av_dir, verbose=args.verbose)
    return track


def build_track_from_driver(timeline: list, segments: list, build: Path, args, driver: Optional[Driver],
                            w: int, h: int, fps: int) -> Path:
    try:
        return _build_track_from_driver(timeline, segments, build, args, driver, w, h, fps)
    finally:
        close = getattr(driver, "close", None)
        if close:
            close()


def build_track_from_video(src: Path, build: Path, total: float, w: int, h: int, fps: int, verbose: bool,
                           *, video_encoder: str = "auto", cpu_threads: int = 4) -> Path:
    av_dir = build / "avatar"
    av_dir.mkdir(exist_ok=True)
    track = av_dir / "track.mp4"
    src_dur = probe_duration(src)
    if abs(src_dur - total) > 1.0:
        log(f"警告: 数字人视频 {src_dur:.1f}s 与成片 {total:.1f}s 相差超过 1 秒，末尾将定格或裁掉")
    normalize_clip(src, track, total, w, h, fps, verbose, video_encoder=video_encoder, cpu_threads=cpu_threads)
    return track


# ------------------------------------------------------------------ 叠加
def compose(main: Path, track: Path, mask: Optional[Path], ring: Optional[Path], segments: list,
            out: Path, info: dict, w: int, h: int, margin: Optional[int], args) -> None:
    groups: dict[str, list] = {}
    for a, b, pos in segments:
        if pos:
            groups.setdefault(pos, []).append((a, b))
    if not groups:
        die("所有页都标记了 [avatar=off]，没有需要叠加的位置")
    always = len(groups) == 1 and len(segments) == 1

    inputs = ["-i", str(main), "-i", str(track)]
    idx = 2
    fc = []
    if args.chroma:
        c = args.chroma.split(":")
        color, sim, blend = c[0], (c[1] if len(c) > 1 else "0.1"), (c[2] if len(c) > 2 else "0.1")
        if mask:
            inputs += ["-loop", "1", "-framerate", str(args.fps), "-i", str(mask)]
            fc.append(f"[1:v]chromakey={color}:{sim}:{blend},format=rgba,split[ck][ck2];"
                      f"[ck2]alphaextract[ckm];[{idx}:v]format=gray,scale={w}:{h}[m];"
                      f"[ckm][m]blend=all_mode=multiply:shortest=1[m2];[ck][m2]alphamerge=shortest=1[ava]")
            idx += 1
        else:
            fc.append(f"[1:v]chromakey={color}:{sim}:{blend},format=rgba[ava]")
    elif mask:
        inputs += ["-loop", "1", "-framerate", str(args.fps), "-i", str(mask)]
        fc.append(f"[{idx}:v]format=gray,scale={w}:{h}[m];[1:v]format=rgba[avr];[avr][m]alphamerge=shortest=1[ava]")
        idx += 1
    else:
        fc.append("[1:v]format=rgba[ava]")

    ring_label = None
    if ring:
        inputs += ["-loop", "1", "-framerate", str(args.fps), "-i", str(ring)]
        fc.append(f"[{idx}:v]format=rgba[ring]")
        ring_label = "ring"
        idx += 1

    n = len(groups)
    if n > 1:
        fc.append(f"[ava]split={n}" + "".join(f"[ava{i}]" for i in range(n)))
        if ring_label:
            fc.append(f"[ring]split={n}" + "".join(f"[ring{i}]" for i in range(n)))
    cur = "0:v"
    for i, (pos, intervals) in enumerate(groups.items()):
        x, y = position_xy(pos, info["width"], info["height"], w, h, margin)
        en = "" if always else f":enable='{enable_expr(intervals)}'"
        av = "ava" if n == 1 else f"ava{i}"
        fc.append(f"[{cur}][{av}]overlay=x={x}:y={y}{en}[v{i}a]")
        cur = f"v{i}a"
        if ring_label:
            rg = ring_label if n == 1 else f"ring{i}"
            fc.append(f"[{cur}][{rg}]overlay=x={x}:y={y}{en}[v{i}b]")
            cur = f"v{i}b"
    filter_complex = ";".join(fc)

    from video_encoding import run_video_encode
    def command(choice):
        limited_inputs = []
        for token in inputs:
            if token == "-i":
                limited_inputs.extend(choice.input_args())
            limited_inputs.append(token)
        return ([choice.ffmpeg, "-y", "-hide_banner", "-loglevel", "info" if args.verbose else "error", "-stats"]
                + choice.global_args() + limited_inputs
                + ["-filter_complex", filter_complex, "-map", f"[{cur}]", "-map", "0:a?"] + choice.video_args()
                + ["-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart",
                   "-t", f"{info['duration']:.9f}", str(out)])
    (Path(args.build) / "avatar" / "filter_complex.txt").write_text(filter_complex, encoding="utf-8")
    log("叠加数字人小窗 ...")
    run_video_encode(command, runner=run, mode=getattr(args, "video_encoder", "auto"),
                     crf=args.crf, preset=args.preset, cpu_threads=getattr(args, "cpu_threads", 4),
                     size=(info["width"], info["height"]), progress=log,
                     runner_kwargs={"verbose": args.verbose, "live": True})


# ------------------------------------------------------------------ 主流程
def parse_cpu_threads(value: str) -> int:
    try:
        parsed = int(value)
        if 1 <= parsed <= 32:
            return parsed
    except (TypeError, ValueError):
        pass
    raise argparse.ArgumentTypeError("CPU 线程数必须是 1–32 的整数")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="给 ppt2video 成片叠加数字人画中画",
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("video", help="ppt2video 输出的 mp4")
    p.add_argument("--version", action="version", version=f"avatar_pip {__version__}")
    p.add_argument("-o", "--output", help="输出 mp4，默认 <video>_avatar.mp4")
    p.add_argument("--build", help="ppt2video 的 build 目录，默认 <video 同名>_build")
    p.add_argument("--driver", choices=["musetalk", "cmd", "static", "video"], default="static",
                   help="musetalk 按配音对口型；static 静态/循环；cmd 自定义；video 已生成的视频")
    p.add_argument("--driver-cmd", help="cmd 模板，占位符 {audio} {ref} {out} {dur} {fps} {size}；写 @文件名 从文件读取")
    p.add_argument("--driver-cwd", help="执行 cmd 模板的工作目录（如 MuseTalk 仓库根目录）")
    p.add_argument("--musetalk-root", help="MuseTalk 仓库，默认项目下 .gpu-lab/MuseTalk")
    p.add_argument("--musetalk-python", help="MuseTalk Python，默认仓库同级 venv 内的解释器")
    p.add_argument("--musetalk-work-dir", help="无空格的 ASCII 工作目录，默认仓库同级 work")
    p.add_argument("--musetalk-version", choices=("v15", "v1"), default="v15")
    p.add_argument("--musetalk-fp32", action="store_true", help="MuseTalk 使用全精度，默认半精度以节省显存")
    p.add_argument("--musetalk-batch-size", type=int, default=0, help="GPU 推理批量；0 按空闲显存自动选择 8/16/32")
    p.add_argument("--musetalk-single-shot", action="store_true", help="每页独立进程；默认同一任务常驻并复用模型")
    p.add_argument("--ref", help="参考图或参考视频（static/musetalk 必填；cmd 作为 {ref} 传给命令）")
    p.add_argument("--idle", help="待机视频：无口播页循环播放，省去口型生成")
    p.add_argument("--avatar-video", help="driver=video 时的整段数字人视频")
    # 小窗外观
    p.add_argument("--pos", type=parse_position, default="br", help="九宫格 tl/tc/tr、ml/mc/mr、bl/bc/br，或横纵百分比 75,20")
    p.add_argument("--size", default="0.22", help="小窗尺寸：成片宽度比例（0.22）、比例对 0.3x0.17（均按成片宽度）或像素 420x236")
    p.add_argument("--margin", type=float, help="统一边距占成片宽度的比例。默认右上角和自由定位为 0，其他预设为 0.03")
    p.add_argument("--shape", choices=["circle", "rounded", "rect"], default="circle")
    p.add_argument("--radius", type=float, default=0.12, help="rounded 的圆角半径，占小窗短边比例")
    p.add_argument("--border", type=int, default=4, help="描边像素，0 关闭")
    p.add_argument("--border-color", default="#FFFFFF")
    p.add_argument("--chroma", help="绿幕抠像 color:similarity:blend，如 0x00FF00:0.12:0.08")
    p.add_argument("--fps", type=int, default=25, help="数字人轨帧率")
    p.add_argument("--crf", type=int, default=20)
    p.add_argument("--preset", default="medium")
    p.add_argument("--video-encoder", choices=("auto", "nvenc", "cpu"), default="auto",
                   help="视频编码：auto 优先兼容 NVENC，失败回退有限线程 CPU；nvenc 强制 GPU；cpu 强制 CPU")
    p.add_argument("--cpu-threads", type=parse_cpu_threads, default=4, help="CPU 解码/滤镜/软件编码线程数，1–32，默认 4")
    p.add_argument("--force", action="store_true", help="忽略数字人片段缓存")
    p.add_argument("--verbose", action="store_true")
    return p


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args()
    if not 1 <= args.fps <= 120:
        die("--fps 必须在 1 到 120 之间")
    if args.margin is not None and not 0 <= args.margin < 0.5:
        die("--margin 必须在 0（含）到 0.5（不含）之间")
    if not math.isfinite(args.radius) or not 0 <= args.radius <= 0.5:
        die("--radius 必须在 0 到 0.5 之间")
    if args.border < 0 or not 0 <= args.crf <= 51:
        die("--border 必须非负，--crf 必须在 0 到 51 之间")
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            die(f"找不到 {tool}，请安装 FFmpeg 并加入 PATH")

    main_mp4 = Path(args.video).expanduser().resolve()
    if not main_mp4.is_file():
        die(f"文件不存在: {main_mp4}")
    build = Path(args.build).expanduser().resolve() if args.build else main_mp4.with_name(main_mp4.stem + "_build")
    args.build = str(build)
    tl_path = build / "timeline.json"
    if not tl_path.exists():
        die(f"找不到 {tl_path}，请先用 ppt2video.py 生成成片（build 目录要保留）")
    timeline = json.loads(tl_path.read_text(encoding="utf-8-sig"))
    out = Path(args.output).expanduser().resolve() if args.output else main_mp4.with_name(main_mp4.stem + "_avatar.mp4")
    sources = [main_mp4, tl_path]
    for option in ("ref", "idle", "avatar_video"):
        value = getattr(args, option)
        if value:
            source = Path(value).expanduser().resolve()
            if not source.is_file():
                die(f"文件不存在: {source}")
            setattr(args, option, str(source))
            sources.append(source)
    if args.driver_cwd and not Path(args.driver_cwd).expanduser().is_dir():
        die(f"命令工作目录不存在: {args.driver_cwd}")
    if isinstance(timeline, list):
        sources.extend((build / t["audio"]).resolve() for t in timeline
                       if isinstance(t, dict) and t.get("audio"))
    if out in sources:
        die("输出路径不能覆盖输入视频、参考素材、音频或 timeline.json")
    for source in sources:
        if source.is_relative_to(build / "avatar") or source.is_relative_to(build / "avatar_cache"):
            die(f"输入素材不能放在本次将重建的 avatar / avatar_cache 工作目录中: {source}")
    if out.is_relative_to(build / "avatar") or out.is_relative_to(build / "avatar_cache"):
        die("输出路径不能放在 avatar / avatar_cache 工作目录中")

    info = ffprobe_video(main_mp4)
    timeline = prepare_timeline(timeline, info["duration"], args.fps)
    w, h = parse_size(args.size, info["width"], info["height"], args.shape)
    segments = plan_segments(timeline, args.pos)
    margin = round(args.margin * info["width"]) if args.margin is not None else None
    # A slide can override the requested position, so check every visible preset.
    required = margin if margin is not None else max(
        (default_margin(pos, info["width"]) for _, _, pos in segments if pos), default=0)
    if w + 2 * required > info["width"] or h + 2 * required > info["height"]:
        die("小窗尺寸加边距超出画面，请减小 --size 或 --margin")
    if 2 * args.border >= min(w, h):
        die("--border 必须小于小窗短边的一半")
    if args.chroma:
        components = args.chroma.split(":")
        if len(components) > 3:
            die("--chroma 格式为 color:similarity:blend")
        similarity = float(components[1]) if len(components) > 1 else 0.1
        blend = float(components[2]) if len(components) > 2 else 0.1
        if not 0.01 <= similarity <= 1 or not 0 <= blend <= 1:
            die("--chroma 的 similarity 必须在 0.01 到 1，blend 在 0 到 1")
    total = info["duration"]
    # Intro, outro and timing gaps are not PPT pages, even when the final frame needs padding.
    pages = [t for t in timeline if t.get("kind", "slide") == "slide"]
    n_off = sum(1 for t in pages if avatar_state(t) == "off")
    log(f"成片 {info['width']}x{info['height']} {info['duration']:.1f}s，{len(pages)} 页，"
        f"关闭小窗 {n_off} 页；小窗 {w}x{h} {args.shape} @ {args.pos}")

    out.parent.mkdir(parents=True, exist_ok=True)
    temporary_out = out.with_name(f".{out.stem}.{uuid.uuid4().hex}.partial.mp4")
    if not any(pos for _, _, pos in segments):
        try:
            shutil.copyfile(main_mp4, temporary_out)
            temporary_out.replace(out)
        finally:
            temporary_out.unlink(missing_ok=True)
        log(f"全部页面关闭小窗，已直接复制成片: {out}")
        return

    if args.driver == "video":
        if not args.avatar_video:
            die("--driver video 需要 --avatar-video")
        track = build_track_from_video(Path(args.avatar_video).resolve(), build, total, w, h, args.fps, args.verbose,
                                       video_encoder=args.video_encoder, cpu_threads=args.cpu_threads)
    else:
        if args.driver in ("static", "musetalk") and not args.ref:
            die(f"--driver {args.driver} 需要 --ref 参考图或参考视频")
        if args.driver == "cmd" and not args.ref:
            log("提示: 未提供 --ref，{ref} 将为空字符串")
        if args.driver == "musetalk":
            driver = build_musetalk_driver(args)
            log(f"MuseTalk {args.musetalk_version} 按页面配音生成口型；参考素材: {args.ref}")
        else:
            driver = CmdDriver(args.driver_cmd, Path(args.driver_cwd).resolve() if args.driver_cwd else None,
                               args.verbose) if args.driver == "cmd" else None
        track = build_track_from_driver(timeline, segments, build, args, driver, w, h, args.fps)

    av_dir = build / "avatar"
    mask = make_mask(args.shape, w, h, args.radius, av_dir / "mask.png")
    ring = make_ring(args.shape, w, h, args.radius, args.border, args.border_color, av_dir / "ring.png")
    try:
        compose(main_mp4, track, mask, ring, segments, temporary_out, info, w, h, margin, args)
        output_info = ffprobe_video(temporary_out)
        if abs(output_info["duration"] - total) > max(1 / info["fps"], 0.05):
            raise RuntimeError("数字人成片时长与输入视频不一致")
        temporary_out.replace(out)
    finally:
        temporary_out.unlink(missing_ok=True)
    log(f"完成: {out}  时长 {probe_duration(out):.1f}s")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        die("已中断", 130)
    except (RuntimeError, ValueError, OSError, KeyError) as e:
        die(str(e))
