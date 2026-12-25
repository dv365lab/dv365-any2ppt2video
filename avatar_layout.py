"""Local Tk preview using the same avatar geometry as the FFmpeg overlay."""
from __future__ import annotations

from io import BytesIO
import json
import math
import os
from pathlib import Path
import subprocess
import tkinter as tk
from tkinter import ttk
from zipfile import ZipFile, BadZipFile

from PIL import Image, ImageDraw, ImageOps, ImageTk

from avatar_pip import default_margin, parse_size, position_xy


def read_preview(path, seconds=0):
    """Prefer an embedded PPT thumbnail or one decoded frame. Never render a deck here."""
    if not path or not path.is_file():
        return None
    try:
        if path.suffix.lower() == ".pptx":
            with ZipFile(path) as deck:
                thumb = next(name for name in deck.namelist() if name.startswith("docProps/thumbnail."))
                source = BytesIO(deck.read(thumb))
        elif path.suffix.lower() in {".mp4", ".mov", ".mkv", ".avi", ".flv", ".webm"}:
            frame = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", str(seconds), "-i", str(path),
                                    "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                                   capture_output=True, check=True, timeout=5,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            source = BytesIO(frame.stdout)
        else:
            source = path
        with Image.open(source) as image:
            return ImageOps.exif_transpose(image).convert("RGB")
    except (OSError, ValueError, BadZipFile, StopIteration, subprocess.SubprocessError):
        return None


def preview_sources(mode, values):
    if mode == "materials" or not values.get("input"):
        return []
    source = Path(values["input"].strip())
    if not source.is_file():
        return []
    build = Path(values["build"]) if values.get("build") else source.with_name(source.stem + "_build")
    if mode == "avatar":
        try:
            entries = json.loads((build / "timeline.json").read_text(encoding="utf-8-sig"))
            times = [float(e["start"]) + min(2, float(e["duration"]) / 2)
                     for e in entries if e.get("kind", "slide") == "slide"]
            if times and all(math.isfinite(t) and t >= 0 for t in times):
                return [(source, t) for t in times]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return [(source, 0)]
    frames = sorted((build / "video_frames").glob("frame-*.png"))
    if frames and (not source.exists() or frames[0].stat().st_mtime >= source.stat().st_mtime):
        return [(frame, 0) for frame in frames]
    return [(source, 0)]


class AvatarLayout(tk.Toplevel):
    def __init__(self, parent, mode, values, ref, shape, pos, size, presets, apply):
        super().__init__(parent)
        self.title("调整数字人大小和位置")
        self.transient(parent)
        self.resizable(False, False)
        self.configure(padx=14, pady=14)
        self.on_apply = apply
        self.shape = shape
        self.pos = pos
        self.sources = preview_sources(mode, values)
        self.index = 0
        page = read_preview(*self.sources[0]) if self.sources else None
        self.face = read_preview(Path(ref)) if ref else None
        self.vertical = bool(values.get("vertical"))
        self.frame = (1080, 1920) if self.vertical else (1920, 1080)
        if mode == "avatar" and page:
            self.frame = page.size
        margin = default_margin(pos, self.frame[0])
        factor = min(560 / self.frame[0], 380 / self.frame[1],
                     max(250, parent.winfo_screenwidth() - 350) / self.frame[0])
        self.width, self.height = (round(d * factor) for d in self.frame)
        self.scale = factor
        self.offset = (0, 0)
        self.size = size
        try:
            w, h = parse_size(size, *self.frame, shape)
            if min(w, h) <= 8 or any(d + 2 * margin > edge for d, edge in zip((w, h), self.frame)):
                raise ValueError()
        except (ValueError, OverflowError):
            self.size = "0.22"
            w, h = parse_size(self.size, *self.frame, shape)
        self.aspect = h / w
        self.canvas = tk.Canvas(self, width=self.width, height=self.height, highlightthickness=0,
                                cursor="fleur", background="#e7edf4")
        self.canvas.grid(row=0, column=0, sticky="n")
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.drag)
        nav = ttk.Frame(self)
        nav.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        self.caption = tk.StringVar(self)
        if len(self.sources) > 1:
            for step, name in ((-1, "上一张"), (1, "下一张")):
                ttk.Button(nav, text=name, width=7, command=lambda n=step: self.page(n)).pack(side="left")
        ttk.Label(nav, textvariable=self.caption, style="Hint.TLabel").pack(side="left", padx=5)

        controls = ttk.Frame(self, padding=(16, 0, 0, 0))
        controls.grid(row=0, column=1, sticky="new")
        self.stats = tk.StringVar(self)
        ttk.Label(controls, text="数字人宽度", font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w")
        self.percent = tk.DoubleVar(self, w * 100 / self.frame[0])
        # Keep slider sizes usable when switching between all nine presets.
        inset = max(default_margin(code, self.frame[0]) for code in presets.values())
        maximum = min(self.frame[0] - 2 * inset,
                      (self.frame[1] - 2 * inset) / self.aspect) * 100 / self.frame[0]
        self.slider = ttk.Scale(controls, from_=min(5, maximum), to=int(maximum), variable=self.percent,
                                command=self.resize)
        self.slider.pack(fill="x", pady=5)
        ttk.Label(controls, textvariable=self.stats, style="Hint.TLabel").pack(anchor="w")
        ttk.Label(controls, text="快速定位", font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w", pady=(14, 4))
        grid = ttk.Frame(controls)
        grid.pack(fill="x")
        for i, (caption, code) in enumerate(presets.items()):
            ttk.Button(grid, text=caption, width=8, command=lambda p=code: self.place_at(p)).grid(
                row=i // 3, column=i % 3, padx=1, pady=1)
        ttk.Label(controls, text="右上角紧贴画面边缘。拖动头像或点击画面，可微调位置。\n页面备注中的位置标记优先。",
                  style="Hint.TLabel", wraplength=245).pack(anchor="w", pady=(12, 4))
        actions = ttk.Frame(self)
        actions.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(14, 0))
        ttk.Button(actions, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(actions, text="应用", command=self.accept, style="Primary.TButton").pack(side="right", padx=8)
        self.bind("<Escape>", lambda _: self.destroy())
        self.bind("<Return>", lambda _: self.accept())
        self.background(page)
        self.draw()
        self.update_idletasks()
        x = max(0, parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2)
        y = max(0, parent.winfo_rooty() + (parent.winfo_height() - self.winfo_reqheight()) // 2)
        self.geometry(f"+{x}+{y}")

    def page(self, step):
        self.index = (self.index + step) % len(self.sources)
        self.background(read_preview(*self.sources[self.index]))
        self.draw()

    def background(self, image):
        self.canvas.delete("all")
        if image:
            area = (self.width, int(self.height * .42) if self.vertical else self.height)
            thumbnail = ImageOps.contain(image, area, Image.Resampling.LANCZOS)
            self.slide_image = ImageTk.PhotoImage(thumbnail, master=self)
            y = int(self.height * .06) if self.vertical else (self.height - thumbnail.height) // 2
            self.canvas.configure(background="black")
            self.canvas.create_image(self.width // 2, y, anchor="n", image=self.slide_image)
            self.caption.set(f"画面 {self.index + 1} / {len(self.sources)}")
        else:
            self.canvas.configure(background="#e7edf4")
            self.canvas.create_text(self.width // 2, self.height // 2, text="视频画面", fill="#52697f")
            self.caption.set("布局示意")
        if not self.face:
            self.caption.set(self.caption.get() + " · 头像占位")

    def resize(self, value):
        ratio = round(float(value)) / 100
        self.size = f"{ratio:g}"
        if self.aspect != 1:
            self.size += f"x{ratio * self.aspect:.6g}"
        self.draw()

    def place_at(self, pos):
        self.pos = pos
        self.draw()

    def press(self, event):
        x, y, w, h = self.bounds
        if x <= event.x <= x + w and y <= event.y <= y + h:
            self.offset = event.x - x, event.y - y
        else:
            self.offset = w / 2, h / 2
            self.drag(event)

    def drag(self, event):
        _, _, w, h = self.bounds
        def percent(coord, delta, travel):
            value = (coord - delta) / max(1, travel)
            return min(100, max(0, round(100 * value, 1)))
        x = percent(event.x, self.offset[0], self.width - w)
        y = percent(event.y, self.offset[1], self.height - h)
        self.place_at(f"{x:g},{y:g}")

    def draw(self):
        w, h = parse_size(self.size, *self.frame, self.shape)
        x, y = position_xy(self.pos, *self.frame, w, h)
        right, bottom = self.frame[0] - w - x, self.frame[1] - h - y
        horizontal = f"右边距 {right}" if right < x else f"左边距 {x}"
        vertical = f"下边距 {bottom}" if bottom < y else f"上边距 {y}"
        self.stats.set(f"{w / self.frame[0]:.1%}  ·  {w} × {h} px\n{horizontal} px，{vertical} px")
        width, height = max(1, round(w * self.scale)), max(1, round(h * self.scale))
        # Map the travel after rounding the preview size, just like drag().
        left = round(x * (self.width - width) / max(1, self.frame[0] - w))
        top = round(y * (self.height - height) / max(1, self.frame[1] - h))
        self.bounds = left, top, width, height
        self.canvas.delete("avatar")
        if getattr(self, "image_size", None) != (width, height):
            self.image_size = (width, height)
            face = (ImageOps.fit(self.face, self.image_size, Image.Resampling.LANCZOS) if self.face
                    else Image.new("RGB", self.image_size, "#156ab5"))
            mask = Image.new("L", self.image_size, 0)
            box = (0, 0, width - 1, height - 1)
            radius = round(min(width, height) * {"circle": .5, "rounded": .12}.get(self.shape, 0))
            ImageDraw.Draw(mask).rounded_rectangle(box, radius, fill=255)
            ImageDraw.Draw(face).rounded_rectangle(box, radius, outline="white", width=2)
            face.putalpha(mask)
            self.avatar_image = ImageTk.PhotoImage(face, master=self)
        self.canvas.create_image(left, top, anchor="nw", image=self.avatar_image, tags="avatar")
        if not self.face:
            self.canvas.create_text(left + width / 2, top + height / 2, text="人" if width < 54 else "数字人",
                                    fill="white", tags="avatar")

    def accept(self):
        self.on_apply(self.pos, self.size)
        self.destroy()
