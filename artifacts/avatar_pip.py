#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
avatar_pip.py —— 数字人画中画后处理：给 ppt2video 的成片叠加口型同步的数字人小窗

主流水线（ppt2video.py）不变，本脚本读取它的 build 目录（timeline.json、每页 wav），
按页生成/裁切数字人片段，拼成一条与成片等长的"数字人轨"，再用 FFmpeg 以圆形/圆角小窗叠加到画面角落。

三种数字人来源（--driver）：
  cmd     每页音频交给任意口型同步命令生成（MuseTalk / LatentSync / Duix.Avatar 等），模板占位符：
          {audio} 本页 wav   {ref} 参考图/参考视频   {out} 输出 mp4   {dur} 本页秒数   {fps} {size}
  static  不做口型：参考图片静止显示，或参考视频循环播放（占位、测试、"虚拟听众"场景）
  video   --avatar-video 给一段已经做好的、与成片音频对齐的整段数字人视频，只负责裁切与叠加

用法：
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
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

__version__ = "0.1.1"

POSITIONS = ("br", "bl", "tr", "tl")


# ------------------------------------------------------------------ 工具
def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def die(msg: str, code: int = 1) -> None:
    print(f"错误: {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def run(cmd, verbose: bool = False, cwd: Optional[Path] = None, live: bool = False) -> str:
    cmd = [str(c) for c in cmd]
    if verbose:
        log("$ " + " ".join(shlex.quote(c) for c in cmd))
    if live:
        p = subprocess.run(cmd, cwd=cwd)
        if p.returncode != 0:
            raise RuntimeError(f"命令失败 (exit {p.returncode}): {cmd[0]}")
        return ""
    p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        tail = "\n".join(p.stdout.splitlines()[-30:])
        raise RuntimeError(f"命令失败 (exit {p.returncode}): {cmd[0]}\n{tail}")
    return p.stdout


def ffprobe_video(path: Path) -> dict:
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0",
               "-show_entries", "stream=width,height,r_frame_rate:format=duration", "-of", "json", path])
    data = json.loads(out)
    st = data["streams"][0]
    num, den = st["r_frame_rate"].split("/")
    return {"width": int(st["width"]), "height": int(st["height"]),
            "fps": float(num) / float(den or 1), "duration": float(data["format"]["duration"])}


def probe_duration(path: Path) -> float:
    return float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                      "-of", "default=nw=1:nk=1", path]).strip())


def is_image(path: Path) -> bool:
    return path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp")


def split_cmd(template: str, windows: Optional[bool] = None) -> list[str]:
    """把命令模板切成参数列表。Windows 下用非 POSIX 规则（保留反斜杠），再去掉成对的外层引号。"""
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return shlex.split(template)
    toks = shlex.split(template, posix=False)
    return [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'" else t for t in toks]


def load_template(spec: str) -> str:
    """--driver-cmd 支持 @file：从文件读取模板，避免在 shell 里转义嵌套引号。"""
    if spec and spec.startswith("@"):
        # utf-8-sig：Windows PowerShell 5.1 的 Set-Content -Encoding UTF8 会带 BOM
        return Path(spec[1:]).expanduser().read_text(encoding="utf-8-sig").strip()
    return spec


def file_sha1(path: Path, limit: int = 64 * 1024 * 1024) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
            if f.tell() > limit:
                break
    h.update(str(path.stat().st_size).encode())
    return h.hexdigest()


# ------------------------------------------------------------------ 几何
def parse_size(spec: str, main_w: int, main_h: int, shape: str):
    """--size 0.22 / 0.3x0.17 / 420x236 → 像素 (w, h)，偶数；circle 强制正方形。"""
    parts = spec.lower().split("x")
    vals = [float(p) for p in parts]
    w = vals[0] * main_w if vals[0] <= 1 else vals[0]
    h = (vals[1] * main_w if vals[1] <= 1 else vals[1]) if len(vals) > 1 else w
    if shape == "circle":
        w = h = min(w, h)
    w, h = int(round(w / 2) * 2), int(round(h / 2) * 2)
    return max(w, 2), max(h, 2)


def position_xy(pos: str, main_w: int, main_h: int, w: int, h: int, margin: int):
    x = main_w - w - margin if pos.endswith("r") else margin
    y = main_h - h - margin if pos.startswith("b") else margin
    return x, y


def plan_segments(timeline: list, default_pos: str) -> list:
    """timeline → [(start, end, pos|None)]，相邻同位置的页合并；pos 为 None 表示该段不显示小窗。"""
    segs = []
    for t in timeline:
        val = str(t.get("avatar", "on")).lower()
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
    return "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in intervals)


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

    def __init__(self, template: str, cwd: Optional[Path], verbose: bool):
        template = load_template(template or "")
        if not template:
            die("--driver cmd 需要同时给出 --driver-cmd 模板（或 @文件）")
        self.template, self.cwd, self.verbose = template, cwd, verbose

    def generate(self, audio, ref, out, duration, fps, size):
        mapping = {"{audio}": str(audio.resolve()), "{ref}": str(ref.resolve()) if ref else "",
                   "{out}": str(out.resolve()), "{dur}": f"{duration:.3f}", "{fps}": str(fps),
                   "{size}": f"{size[0]}x{size[1]}"}
        cmd = []
        for tok in split_cmd(self.template):
            for k, v in mapping.items():
                tok = tok.replace(k, v)
            cmd.append(tok)
        run(cmd, verbose=self.verbose, cwd=self.cwd)
        if not out.exists():
            raise RuntimeError(f"数字人命令没有生成文件: {out}")


def loop_source_clip(ref: Path, dst: Path, duration: float, w: int, h: int, fps: int, verbose: bool) -> None:
    """参考图静止 / 参考视频循环，裁成 duration 秒的小窗尺寸片段。"""
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={fps},format=yuv420p"
    if is_image(ref):
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-loop", "1", "-framerate", str(fps), "-i", ref]
    else:
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-stream_loop", "-1", "-i", ref]
    cmd += ["-t", f"{duration:.3f}", "-an", "-vf", vf, "-c:v", "libx264", "-crf", "18", "-preset", "veryfast", dst]
    run(cmd, verbose=verbose)


def normalize_clip(src: Path, dst: Path, duration: float, w: int, h: int, fps: int, verbose: bool) -> None:
    """把生成的数字人片段统一成小窗尺寸/帧率，并精确裁到 duration（不够则定格最后一帧补足）。"""
    vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={fps},"
          f"tpad=stop_mode=clone:stop_duration={duration + 1:.3f},format=yuv420p")
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", src, "-t", f"{duration:.3f}", "-an",
         "-vf", vf, "-c:v", "libx264", "-crf", "18", "-preset", "veryfast", dst], verbose=verbose)


def black_clip(dst: Path, duration: float, w: int, h: int, fps: int, verbose: bool) -> None:
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", f"color=black:size={w}x{h}:rate={fps}", "-t", f"{duration:.3f}",
         "-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p", dst], verbose=verbose)


def build_track_from_driver(timeline: list, segments: list, build: Path, args, driver: Optional[Driver],
                            w: int, h: int, fps: int) -> Path:
    """逐页生成数字人片段并拼接成整条轨。[avatar=off] 的页用黑场占位，保持时间轴对齐。"""
    av_dir = build / "avatar"
    cache = build / "avatar_cache"
    av_dir.mkdir(exist_ok=True)
    cache.mkdir(exist_ok=True)
    ref = Path(args.ref).resolve() if args.ref else None
    idle = Path(args.idle).resolve() if args.idle else None
    clips: list[Path] = []
    ref_key = file_sha1(ref) if ref else "noref"
    for t in timeline:
        dur = float(t["duration"])
        dst = av_dir / f"slide_{int(t['slide']):03d}.mp4"
        state = str(t.get("avatar", "on")).lower()
        if state == "off":
            black_clip(dst, dur, w, h, fps, args.verbose)
            log(f"  第 {t['slide']} 页: 关闭小窗（黑场占位 {dur:.1f}s）")
        elif args.driver == "static":
            loop_source_clip(ref, dst, dur, w, h, fps, args.verbose)
        elif idle and not t.get("has_speech", True):
            loop_source_clip(idle, dst, dur, w, h, fps, args.verbose)
            log(f"  第 {t['slide']} 页: 无口播，使用待机视频 {dur:.1f}s")
        else:
            audio = build / t["audio"]
            if not audio.exists():
                die(f"找不到第 {t['slide']} 页音频 {audio}，请先完整运行 ppt2video.py")
            key = hashlib.sha1(f"{args.driver_cmd}|{ref_key}|{file_sha1(audio)}".encode()).hexdigest()[:20]
            raw = cache / f"{key}.mp4"
            if raw.exists() and not args.force:
                log(f"  第 {t['slide']} 页: 数字人片段命中缓存")
            else:
                log(f"  第 {t['slide']} 页: 生成数字人片段 {dur:.1f}s ...")
                try:
                    driver.generate(audio, ref, raw, dur, fps, (w, h))
                except Exception as e:
                    raise RuntimeError(f"第 {t['slide']} 页数字人生成失败: {e}") from e
            normalize_clip(raw, dst, dur, w, h, fps, args.verbose)
        clips.append(dst)
    lst = av_dir / "list.txt"
    lst.write_text("ffconcat version 1.0\n" + "".join(f"file '{c.name}'\n" for c in clips), encoding="utf-8")
    track = av_dir / "track.mp4"
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst,
         "-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p", track],
        cwd=av_dir, verbose=args.verbose)
    return track


def build_track_from_video(src: Path, build: Path, total: float, w: int, h: int, fps: int, verbose: bool) -> Path:
    av_dir = build / "avatar"
    av_dir.mkdir(exist_ok=True)
    track = av_dir / "track.mp4"
    src_dur = probe_duration(src)
    if abs(src_dur - total) > 1.0:
        log(f"警告: 数字人视频 {src_dur:.1f}s 与成片 {total:.1f}s 相差超过 1 秒，末尾将定格或裁掉")
    normalize_clip(src, track, total, w, h, fps, verbose)
    return track


# ------------------------------------------------------------------ 叠加
def compose(main: Path, track: Path, mask: Optional[Path], ring: Optional[Path], segments: list,
            out: Path, info: dict, w: int, h: int, margin: int, args) -> None:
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
                      f"[ckm][m]blend=all_mode=multiply[m2];[ck][m2]alphamerge[ava]")
            idx += 1
        else:
            fc.append(f"[1:v]chromakey={color}:{sim}:{blend},format=rgba[ava]")
    elif mask:
        inputs += ["-loop", "1", "-framerate", str(args.fps), "-i", str(mask)]
        fc.append(f"[{idx}:v]format=gray,scale={w}:{h}[m];[1:v]format=rgba[avr];[avr][m]alphamerge[ava]")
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

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "info" if args.verbose else "error", "-stats"] + inputs
    cmd += ["-filter_complex", filter_complex, "-map", f"[{cur}]", "-map", "0:a?",
            "-c:v", "libx264", "-preset", args.preset, "-crf", str(args.crf), "-pix_fmt", "yuv420p",
            "-c:a", "copy", "-movflags", "+faststart", "-shortest", str(out)]
    (Path(args.build) / "avatar" / "filter_complex.txt").write_text(filter_complex, encoding="utf-8")
    log("叠加数字人小窗 ...")
    run(cmd, verbose=args.verbose, live=True)


# ------------------------------------------------------------------ 主流程
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="给 ppt2video 成片叠加数字人画中画",
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("video", help="ppt2video 输出的 mp4")
    p.add_argument("--version", action="version", version=f"avatar_pip {__version__}")
    p.add_argument("-o", "--output", help="输出 mp4，默认 <video>_avatar.mp4")
    p.add_argument("--build", help="ppt2video 的 build 目录，默认 <video 同名>_build")
    p.add_argument("--driver", choices=["cmd", "static", "video"], default="static")
    p.add_argument("--driver-cmd", help="cmd 模板，占位符 {audio} {ref} {out} {dur} {fps} {size}；写 @文件名 从文件读取")
    p.add_argument("--driver-cwd", help="执行 cmd 模板的工作目录（如 MuseTalk 仓库根目录）")
    p.add_argument("--ref", help="参考图或参考视频（static 必填；cmd 作为 {ref} 传给命令）")
    p.add_argument("--idle", help="待机视频：无口播页循环播放，省去口型生成")
    p.add_argument("--avatar-video", help="driver=video 时的整段数字人视频")
    # 小窗外观
    p.add_argument("--pos", choices=POSITIONS, default="br", help="默认位置，右下 br / 左下 bl / 右上 tr / 左上 tl")
    p.add_argument("--size", default="0.22", help="小窗尺寸：宽度占成片宽度比例（0.22）、比例对 0.3x0.17 或像素 420x236")
    p.add_argument("--margin", type=float, default=0.03, help="到画面边缘的距离，占成片宽度比例")
    p.add_argument("--shape", choices=["circle", "rounded", "rect"], default="circle")
    p.add_argument("--radius", type=float, default=0.12, help="rounded 的圆角半径，占小窗短边比例")
    p.add_argument("--border", type=int, default=4, help="描边像素，0 关闭")
    p.add_argument("--border-color", default="#FFFFFF")
    p.add_argument("--chroma", help="绿幕抠像 color:similarity:blend，如 0x00FF00:0.12:0.08")
    p.add_argument("--fps", type=int, default=25, help="数字人轨帧率")
    p.add_argument("--crf", type=int, default=20)
    p.add_argument("--preset", default="medium")
    p.add_argument("--force", action="store_true", help="忽略数字人片段缓存")
    p.add_argument("--verbose", action="store_true")
    return p


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args()
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            die(f"找不到 {tool}，请安装 FFmpeg 并加入 PATH")

    main_mp4 = Path(args.video).expanduser().resolve()
    if not main_mp4.exists():
        die(f"文件不存在: {main_mp4}")
    build = Path(args.build).expanduser().resolve() if args.build else main_mp4.with_name(main_mp4.stem + "_build")
    args.build = str(build)
    tl_path = build / "timeline.json"
    if not tl_path.exists():
        die(f"找不到 {tl_path}，请先用 ppt2video.py 生成成片（build 目录要保留）")
    timeline = json.loads(tl_path.read_text(encoding="utf-8"))
    out = Path(args.output).expanduser().resolve() if args.output else main_mp4.with_name(main_mp4.stem + "_avatar.mp4")

    info = ffprobe_video(main_mp4)
    w, h = parse_size(args.size, info["width"], info["height"], args.shape)
    margin = int(round(args.margin * info["width"]))
    segments = plan_segments(timeline, args.pos)
    total = sum(float(t["duration"]) for t in timeline)
    n_off = sum(1 for t in timeline if str(t.get("avatar", "on")).lower() == "off")
    log(f"成片 {info['width']}x{info['height']} {info['duration']:.1f}s，{len(timeline)} 页，"
        f"关闭小窗 {n_off} 页；小窗 {w}x{h} {args.shape} @ {args.pos}")

    if args.driver == "video":
        if not args.avatar_video:
            die("--driver video 需要 --avatar-video")
        track = build_track_from_video(Path(args.avatar_video).resolve(), build, total, w, h, args.fps, args.verbose)
    else:
        if args.driver == "static" and not args.ref:
            die("--driver static 需要 --ref 参考图或参考视频")
        if args.driver == "cmd" and not args.ref:
            log("提示: 未提供 --ref，{ref} 将为空字符串")
        driver = CmdDriver(args.driver_cmd, Path(args.driver_cwd).resolve() if args.driver_cwd else None,
                           args.verbose) if args.driver == "cmd" else None
        track = build_track_from_driver(timeline, segments, build, args, driver, w, h, args.fps)

    av_dir = build / "avatar"
    mask = make_mask(args.shape, w, h, args.radius, av_dir / "mask.png")
    ring = make_ring(args.shape, w, h, args.radius, args.border, args.border_color, av_dir / "ring.png")
    compose(main_mp4, track, mask, ring, segments, out, info, w, h, margin, args)
    log(f"完成: {out}  时长 {probe_duration(out):.1f}s")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        die("已中断", 130)
    except RuntimeError as e:
        die(str(e))
