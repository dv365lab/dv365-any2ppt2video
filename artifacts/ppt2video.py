#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ppt2video.py —— 读取 PPT 备注(Notes) → TTS 配音 → FFmpeg 合成讲解视频

流程：
  1. python-pptx 逐页读取备注，解析控制标记
  2. LibreOffice 把 PPTX 转 PDF，再栅格化为 PNG（Windows 可改用 PowerPoint COM 导出，还原度最高）
  3. 每页备注 → TTS（默认 edge-tts，免费、带逐词时间戳；也支持 OpenAI 兼容接口 / 任意命令行 TTS）
  4. 每页音频前后留白、拼接；按音频时长生成图片时间轴；一次 FFmpeg 编码输出 MP4
  5. 同时产出 .srt 字幕（可选烧进视频）、timeline.json、notes_review.md（用于校对口播稿）

安装：
  pip install python-pptx edge-tts
  系统工具：ffmpeg / ffprobe、LibreOffice(soffice)、poppler(pdftoppm) 或 pip install pymupdf
  Windows 走 PowerPoint 导出：pip install pywin32，并加 --render powerpoint

用法：
  python ppt2video.py deck.pptx                                 # 输出 deck.mp4 + deck.srt
  python ppt2video.py deck.pptx --dry-run                       # 只校对备注、估算时长，不配音不合成
  python ppt2video.py deck.pptx --subtitles --bgm bgm.mp3       # 烧字幕 + 背景音乐
  python ppt2video.py deck.pptx --voice zh-CN-YunjianNeural --rate +8%
  python ppt2video.py --list-voices --locale zh-CN              # 列出可用音色
  python ppt2video.py deck.pptx --tts openai --tts-url http://127.0.0.1:8000/v1 --tts-model cosyvoice --voice 中文男
  python ppt2video.py deck.pptx --tts cmd --tts-ext aiff --tts-cmd "say -v Tingting -o {out} -f {text_file}"

备注里的控制标记（都可选）：
  # 开头的行        给人看的提示，不朗读
  [skip]            本页不进视频
  [dur=6]           无口播页停留 6 秒；有口播页则保证总时长不少于 6 秒
  [pause=1.2]       在该位置插入 1.2 秒停顿
  [next]            页内分步：说到这里“单击一次”，页面进入下一步（逐条出现）。
                    每一步显示什么，按优先级取自：形状替代文字/名称里的 [step=k] 标记 >
                    PPT 自带的单击动画（进入/退出效果） > 正文段落均匀逐条出现。最后一步总是整页。

术语读法：
  默认把 UVM / AXI / PCIe 之类缩写替换成逐字母读法（只影响配音，不影响字幕）。
  用 --pron-map my_terms.json 追加自定义映射，--no-default-pron 关闭内置映射。
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

__version__ = "0.2.0"

HNS = 10_000_000  # edge-tts 时间单位：100 纳秒

# 只影响 TTS 读法，不影响字幕显示。键区分大小写，按整词匹配。
DEFAULT_PRON_MAP = {
    "UVM": "U V M", "OVM": "O V M", "VMM": "V M M",
    "AXI": "A X I", "AHB": "A H B", "APB": "A P B", "ACE": "A C E", "CHI": "C H I",
    "PCIe": "P C I E", "PCIE": "P C I E", "SoC": "S o C", "NoC": "N o C",
    "DDR": "D D R", "LPDDR": "L P D D R", "DUT": "D U T", "VIP": "V I P",
    "RTL": "R T L", "CDC": "C D C", "RDC": "R D C", "UPF": "U P F", "SDC": "S D C",
    "SVA": "S V A", "TLM": "T L M", "DPI": "D P I", "VCS": "V C S",
    "GLS": "G L S", "ECO": "E C O", "IP": "I P", "ISA": "I S A",
}

SENT_END = "。！？；!?;\n"
SOFT_BREAK = "，、,：:"


# ------------------------------------------------------------------ 通用工具
def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def die(msg: str, code: int = 1) -> None:
    print(f"错误: {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def run(cmd, verbose: bool = False, cwd: Optional[Path] = None, live: bool = False) -> str:
    """执行外部命令；失败时抛出带输出尾部的异常。live=True 时直接把输出打到终端。"""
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


def need_tool(name: str, hint: str) -> str:
    path = shutil.which(name)
    if not path:
        die(f"找不到 {name}。{hint}")
    return path


def probe_duration(path: Path) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "default=nw=1:nk=1", path])
    return float(out.strip())


def display_len(s: str) -> float:
    """半角字符按 0.5 算，用于字幕断句与时长估算。"""
    return sum(0.5 if ord(c) < 128 else 1.0 for c in s)


def fmt_srt_time(t: float) -> str:
    t = max(0.0, t)
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


# ------------------------------------------------------------------ 1. 读取备注
@dataclass
class Segment:
    kind: str            # "text" | "pause" | "next"
    text: str = ""
    pause: float = 0.0


@dataclass
class Reveal:
    """一次动画效果：kind 为 entr(进入)/exit(退出)，spid 是形状 id，paras 为 None 表示整个形状，否则是段落序号元组。"""
    kind: str
    spid: str
    paras: Optional[tuple] = None


@dataclass
class SlideScript:
    index: int
    raw: str
    hidden: bool = False
    skip: bool = False
    fixed_dur: Optional[float] = None
    segments: list = field(default_factory=list)
    image: Optional[Path] = None
    # 页内分步（[next]）
    step_source: str = ""                  # anim | tags | paras | none
    step_auto: list = field(default_factory=list)    # 自动播放的效果（第 0 步就生效）
    step_clicks: list = field(default_factory=list)  # 每次点击的效果列表，下标 0 对应第 1 次点击
    step_images: list = field(default_factory=list)  # 每一步的页面图，长度 == steps

    @property
    def has_speech(self) -> bool:
        return any(s.kind == "text" for s in self.segments)

    @property
    def steps(self) -> int:
        return 1 + sum(1 for s in self.segments if s.kind == "next")

    @property
    def display_text(self) -> str:
        return "\n".join(s.text for s in self.segments if s.kind == "text")


TAG_RE = re.compile(r"\[\s*(skip|next|dur\s*=\s*([\d.]+)|pause\s*=\s*([\d.]+))\s*\]", re.I)
STEP_TAG_RE = re.compile(r"\[\s*step\s*=\s*(\d+)\s*\]", re.I)


def normalize_text(t: str) -> str:
    t = t.replace("\r", "")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in t.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def parse_notes(raw: str):
    """解析备注：去掉 # 注释行，提取 [skip] [next] [dur=] [pause=]，返回 (segments, skip, fixed_dur)。"""
    text = "\n".join(ln for ln in raw.replace("\r", "").split("\n") if not ln.strip().startswith("#"))
    segments: list[Segment] = []
    buf: list[str] = []
    skip, fixed = False, None

    def flush():
        t = normalize_text("".join(buf))
        buf.clear()
        if t:
            segments.append(Segment("text", t))

    pos = 0
    for m in TAG_RE.finditer(text):
        buf.append(text[pos:m.start()])
        pos = m.end()
        tag = m.group(1).lower()
        if tag == "skip":
            skip = True
        elif tag == "next":
            flush()
            segments.append(Segment("next"))
        elif tag.startswith("dur"):
            fixed = float(m.group(2))
        elif tag.startswith("pause"):
            flush()
            segments.append(Segment("pause", pause=float(m.group(3))))
    buf.append(text[pos:])
    flush()
    # 去掉首尾无意义的停顿（[next] 保留：开头/结尾的 [next] 表示该步没有口播）
    while segments and segments[0].kind == "pause":
        segments.pop(0)
    while segments and segments[-1].kind == "pause":
        segments.pop()
    return segments, skip, fixed


def read_slides(pptx_path: Path) -> list[SlideScript]:
    try:
        from pptx import Presentation
    except ImportError:
        die("缺少 python-pptx：pip install python-pptx")
    prs = Presentation(str(pptx_path))
    slides: list[SlideScript] = []
    for i, slide in enumerate(prs.slides, 1):
        raw = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            raw = slide.notes_slide.notes_text_frame.text or ""
        hidden = slide._element.get("show") == "0"
        segments, skip, fixed = parse_notes(raw)
        slides.append(SlideScript(index=i, raw=raw, hidden=hidden, skip=skip,
                                  fixed_dur=fixed, segments=segments))
    return slides


# ------------------------------------------------------------------ 1b. 页内分步（[next]）
# 三种来源决定每一步显示什么，优先级从高到低：
#   tags  形状名/替代文字里写 [step=k]，该形状从第 k 步起显示
#   anim  PPT 自带的动画主序列：每次“单击”算一步，进入/退出效果决定形状或段落的可见性
#   paras 都没有时，把正文占位符的段落均匀分到各步，逐条出现
# 第 k 步的页面图 = 把“尚未出现”的形状删掉、段落文字清空后的副本渲染；最后一步总是显示全部。

def _qn(tag: str) -> str:
    from pptx.oxml.ns import qn
    return qn(tag)


def _shape_of(cnvpr):
    """p:cNvPr -> 所属形状元素（p:sp / p:pic / p:grpSp / p:graphicFrame / p:cxnSp）。"""
    return cnvpr.getparent().getparent()


def parse_step_tags(slide_el) -> list[list[Reveal]]:
    groups: dict[int, list[Reveal]] = {}
    for cnv in slide_el.iter(_qn("p:cNvPr")):
        text = " ".join(filter(None, (cnv.get("name"), cnv.get("descr"), cnv.get("title"))))
        m = STEP_TAG_RE.search(text)
        if m and int(m.group(1)) >= 1:
            groups.setdefault(int(m.group(1)), []).append(Reveal("entr", cnv.get("id")))
    if not groups:
        return []
    return [groups.get(k, []) for k in range(1, max(groups) + 1)]


def parse_animation_steps(slide_el):
    """解析 p:timing 主序列，返回 (auto, clicks)：auto 是随页面自动播放的效果，clicks[i] 是第 i+1 次单击触发的效果。"""
    main = next((c for c in slide_el.iter(_qn("p:cTn")) if c.get("nodeType") == "mainSeq"), None)
    if main is None:
        return [], []
    child = main.find(_qn("p:childTnLst"))
    if child is None:
        return [], []
    auto: list[Reveal] = []
    clicks: list[list[Reveal]] = []
    for par in child.findall(_qn("p:par")):
        ctn = par.find(_qn("p:cTn"))
        is_auto = False
        if ctn is not None:
            st = ctn.find(_qn("p:stCondLst"))
            is_auto = st is not None and any(c.get("evt") == "onBegin" for c in st.findall(_qn("p:cond")))
        reveals: list[Reveal] = []
        for eff in par.iter(_qn("p:cTn")):
            cls = eff.get("presetClass")
            if cls not in ("entr", "exit"):
                continue
            for tgt in eff.iter(_qn("p:spTgt")):
                if tgt.find(_qn("p:bg")) is not None:
                    continue
                spid = tgt.get("spid")
                sub = tgt.find(_qn("p:subSp"))
                if sub is not None and sub.get("spid"):
                    spid = sub.get("spid")
                paras = None
                tx = tgt.find(_qn("p:txEl"))
                if tx is not None:
                    prg = tx.find(_qn("p:pRg"))
                    if prg is None:
                        continue  # 字符级动画，不处理
                    paras = tuple(range(int(prg.get("st")), int(prg.get("end")) + 1))
                r = Reveal(cls, spid, paras)
                if r not in reveals:
                    reveals.append(r)
        if is_auto:
            auto.extend(reveals)
        else:
            clicks.append(reveals)
    return auto, clicks


def fallback_paragraph_steps(slide_el, n_steps: int) -> list[list[Reveal]]:
    """没有动画也没有标记时：找段落最多的正文文本框，把非空段落均匀分成 n_steps 份逐步显示。"""
    best = None
    for sp in slide_el.iter(_qn("p:sp")):
        ph = sp.find(f"{_qn('p:nvSpPr')}/{_qn('p:nvPr')}/{_qn('p:ph')}")
        if ph is not None and ph.get("type") in ("title", "ctrTitle", "subTitle", "sldNum", "dt", "ftr"):
            continue
        tx = sp.find(_qn("p:txBody"))
        if tx is None:
            continue
        paras = tx.findall(_qn("a:p"))
        nonempty = [i for i, p in enumerate(paras) if "".join(t.text or "" for t in p.iter(_qn("a:t"))).strip()]
        if len(nonempty) >= 2 and (best is None or len(nonempty) > len(best[1])):
            best = (sp, nonempty)
    if best is None:
        return []
    sp, nonempty = best
    spid = sp.find(f"{_qn('p:nvSpPr')}/{_qn('p:cNvPr')}").get("id")
    n = len(nonempty)
    sizes = [n // n_steps + (1 if i < n % n_steps else 0) for i in range(n_steps)]
    clicks, pos = [], sizes[0]          # 第 0 步就显示的部分不需要效果
    for c in range(1, n_steps):
        idxs = tuple(nonempty[pos:pos + sizes[c]])
        pos += sizes[c]
        clicks.append([Reveal("entr", spid, idxs)] if idxs else [])
    return clicks


def reveal_model(slide_el, n_steps: int):
    """返回 (source, auto, clicks)。"""
    tags = parse_step_tags(slide_el)
    if tags:
        return "tags", [], tags
    auto, clicks = parse_animation_steps(slide_el)
    if auto or any(clicks):
        return "anim", auto, clicks
    paras = fallback_paragraph_steps(slide_el, n_steps)
    if any(paras):
        return "paras", [], paras
    return "none", [], []


def hidden_at_step(auto: list, clicks: list, k: int, n_steps: int):
    """第 k 步（0 起）应该隐藏的形状集合和 {spid: 段落集合}。最后一步显示所有点击的结果。"""
    revealed = set(range(1, len(clicks) + 1)) if k >= n_steps - 1 else set(range(1, k + 1))
    shapes: set[str] = set()
    paras: dict[str, set] = {}

    def hide(r: Reveal):
        if r.paras is None:
            shapes.add(r.spid)
        else:
            paras.setdefault(r.spid, set()).update(r.paras)

    for c, group in enumerate(clicks, start=1):
        for r in group:
            if (r.kind == "entr" and c not in revealed) or (r.kind == "exit" and c in revealed):
                hide(r)
    for r in auto:
        if r.kind == "exit":
            hide(r)
    return shapes, paras


def apply_hidden(slide_el, shapes: set, paras: dict) -> None:
    """把需要隐藏的形状从页面删除，把需要隐藏的段落文字清空（保留空段落以维持行高）。"""
    for cnv in list(slide_el.iter(_qn("p:cNvPr"))):
        sid = cnv.get("id")
        shape = _shape_of(cnv)
        if sid in shapes:
            parent = shape.getparent()
            if parent is not None and shape.tag != _qn("p:spTree"):
                parent.remove(shape)
        elif sid in paras:
            tx = shape.find(_qn("p:txBody"))
            if tx is None:
                continue
            for i, p in enumerate(tx.findall(_qn("a:p"))):
                if i in paras[sid]:
                    for child in list(p):
                        if child.tag in (_qn("a:r"), _qn("a:fld"), _qn("a:br")):
                            p.remove(child)


def attach_step_models(pptx_path: Path, slides: list[SlideScript]) -> None:
    """为有 [next] 的页计算分步模型，并对 [next] 数量与动画点击数不一致的情况给出提示。"""
    from pptx import Presentation
    prs = Presentation(str(pptx_path))
    pres_slides = list(prs.slides)
    for s in slides:
        if s.steps <= 1 or s.skip:
            continue
        s.step_source, s.step_auto, s.step_clicks = reveal_model(pres_slides[s.index - 1]._element, s.steps)
        n_next = s.steps - 1
        if s.step_source == "none":
            log(f"警告: 第 {s.index} 页有 {n_next} 个 [next]，但找不到可分步的内容（无动画、无 [step=] 标记、正文不足两段），各步将显示整页")
        elif s.step_source in ("anim", "tags") and len(s.step_clicks) != n_next:
            log(f"警告: 第 {s.index} 页有 {n_next} 个 [next]，但{'动画单击' if s.step_source == 'anim' else '[step=] 标记'}有 "
                f"{len(s.step_clicks)} 步；前面按顺序对齐，最后一步显示全部")


def make_step_deck(pptx_path: Path, stepped: list[SlideScript], k: int, out_path: Path) -> None:
    """生成只含分步页的副本 PPTX，每页都处于第 k 步的显示状态；页面顺序与 stepped 一致。"""
    from pptx import Presentation
    prs = Presentation(str(pptx_path))
    keep = {s.index - 1: s for s in stepped}
    for i, slide in enumerate(prs.slides):
        if i not in keep:
            continue
        s, el = keep[i], slide._element
        shapes, paras = hidden_at_step(s.step_auto, s.step_clicks, k, s.steps)
        apply_hidden(el, shapes, paras)
        timing = el.find(_qn("p:timing"))
        if timing is not None:          # 删掉动画，避免引用已删除形状导致 PowerPoint 要求修复
            el.remove(timing)
        if el.get("show") == "0":
            del el.attrib["show"]
    sld_ids = prs.slides._sldIdLst
    for i, sld_id in reversed(list(enumerate(list(sld_ids)))):
        if i not in keep:
            prs.part.drop_rel(sld_id.rId)
            sld_ids.remove(sld_id)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))


# ------------------------------------------------------------------ 2. 渲染幻灯片
def find_soffice() -> Optional[str]:
    for name in ("soffice", "libreoffice", "soffice.exe"):
        p = shutil.which(name)
        if p:
            return p
    candidates = [
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        "/usr/lib/libreoffice/program/soffice",
        "/opt/libreoffice/program/soffice",
    ]
    for c in candidates:
        if Path(c).exists():
            return c
    return None


def natural_key(p: Path):
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", p.name)]


def rasterize_pdf(pdf: Path, img_dir: Path, long_side: int, verbose: bool) -> list[Path]:
    if shutil.which("pdftoppm"):
        run(["pdftoppm", "-png", "-scale-to", long_side, pdf, img_dir / "p"], verbose=verbose)
    else:
        try:
            import fitz  # PyMuPDF
        except ImportError:
            die("栅格化 PDF 需要 poppler(pdftoppm) 或 PyMuPDF：pip install pymupdf；"
                "Windows 也可以直接用 --render powerpoint")
        doc = fitz.open(str(pdf))
        for i, page in enumerate(doc, 1):
            zoom = long_side / max(page.rect.width, page.rect.height)
            page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False).save(str(img_dir / f"p-{i:03d}.png"))
    pages = sorted(img_dir.glob("p-*.png"), key=natural_key)
    out: list[Path] = []
    for i, p in enumerate(pages, 1):
        q = img_dir / f"slide-{i:03d}.png"
        p.rename(q)
        out.append(q)
    return out


def render_soffice(pptx: Path, img_dir: Path, profile_dir: Path, long_side: int, verbose: bool) -> list[Path]:
    """LibreOffice 转 PDF 再栅格化；PDF 和 slide-NNN.png 都放在 img_dir。"""
    soffice = find_soffice()
    if not soffice:
        die("找不到 LibreOffice(soffice)。请安装 LibreOffice，或在 Windows 上使用 --render powerpoint")
    img_dir.mkdir(parents=True, exist_ok=True)
    for old in list(img_dir.glob("slide-*.png")) + list(img_dir.glob("p-*.png")):
        old.unlink()
    profile = profile_dir.resolve()
    run([soffice, "--headless", "--norestore", "--nologo",
         f"-env:UserInstallation={profile.as_uri()}",
         "--convert-to", "pdf", "--outdir", img_dir, pptx], verbose=verbose)
    pdf = img_dir / (pptx.stem + ".pdf")
    if not pdf.exists():
        die(f"LibreOffice 没有生成 PDF: {pptx.name}，可用 --verbose 查看输出")
    return rasterize_pdf(pdf, img_dir, long_side, verbose)


def render_powerpoint(pptx: Path, img_dir: Path, width: int, height: int) -> list[Path]:
    """Windows 专用：调用 PowerPoint 逐页导出 PNG，字体与效果还原度最高。"""
    try:
        import win32com.client  # type: ignore
    except ImportError:
        die("--render powerpoint 需要 Windows + PowerPoint + pywin32（pip install pywin32）")
    img_dir.mkdir(parents=True, exist_ok=True)
    for old in img_dir.glob("slide-*.png"):
        old.unlink()
    app = win32com.client.Dispatch("PowerPoint.Application")
    pres = app.Presentations.Open(str(pptx.resolve()), True, False, False)  # ReadOnly, Untitled, WithWindow
    out: list[Path] = []
    try:
        for i in range(1, pres.Slides.Count + 1):
            target = img_dir / f"slide-{i:03d}.png"
            pres.Slides(i).Export(str(target.resolve()), "PNG", width, height)
            out.append(target)
    finally:
        pres.Close()
        if app.Presentations.Count == 0:
            app.Quit()
    return out


def render_deck(pptx: Path, img_dir: Path, build: Path, args) -> list[Path]:
    """按 --render 选择后端，把一份 PPTX 渲染成 img_dir/slide-NNN.png。"""
    w, h = args.size
    if args.render == "powerpoint":
        return render_powerpoint(pptx, img_dir, w, h)
    return render_soffice(pptx, img_dir, build / "lo_profile", max(w, h), args.verbose)


def render_steps(pptx: Path, slides: list[SlideScript], build: Path, args) -> None:
    """为有 [next] 的页渲染每一步的页面图：第 k 步共用一份副本 PPTX，最后一步直接用整页渲染图。"""
    for s in slides:
        s.step_images = [s.image] * s.steps
    stepped = [s for s in slides if not s.skip and s.steps > 1]
    if not stepped:
        return
    extra = max(s.steps for s in stepped) - 1
    log(f"页内分步: {len(stepped)} 页需要额外渲染 {extra} 轮")
    for k in range(extra):
        step_dir = build / "steps" / f"{k}"
        shutil.rmtree(step_dir, ignore_errors=True)
        deck = step_dir / f"{pptx.stem}_step{k}.pptx"
        make_step_deck(pptx, stepped, k, deck)
        images = render_deck(deck, step_dir, build, args)
        if len(images) != len(stepped):
            die(f"分步渲染第 {k} 轮得到 {len(images)} 页，预期 {len(stepped)} 页")
        for s, img in zip(stepped, images):
            if k < s.steps - 1:
                s.step_images[k] = img


def assign_images(slides: list[SlideScript], images: list[Path], include_hidden: bool) -> None:
    """把渲染出的页面图对应到幻灯片；处理 PDF 导出时隐藏页被丢弃导致的页数不一致。"""
    visible = [s for s in slides if not s.hidden]
    if len(images) == len(slides):
        for s, img in zip(slides, images):
            s.image = img
    elif len(images) == len(visible):
        for s, img in zip(visible, images):
            s.image = img
        if include_hidden:
            log("警告: 渲染结果不含隐藏页，--include-hidden 对隐藏页无效")
    else:
        die(f"渲染出 {len(images)} 页，但 PPT 共有 {len(slides)} 页（可见 {len(visible)} 页），无法对齐。"
            "请检查 LibreOffice 版本，或改用 --render powerpoint")
    for s in slides:
        if s.hidden and not include_hidden:
            s.skip = True
        if not s.skip and s.image is None:
            s.skip = True
            log(f"警告: 第 {s.index} 页没有渲染图，已跳过")


# ------------------------------------------------------------------ 3. TTS 后端
@dataclass
class Word:
    start: float
    end: float
    text: str


def rate_to_speed(rate: str) -> float:
    m = re.fullmatch(r"\s*([+-]?\d+(?:\.\d+)?)\s*%\s*", rate or "")
    return 1.0 + float(m.group(1)) / 100.0 if m else 1.0


class TTSBackend:
    ext = "mp3"

    def __init__(self, args):
        self.args = args
        self.voice = args.voice

    @property
    def signature(self) -> str:
        raise NotImplementedError

    def synthesize(self, text: str, out_path: Path) -> Optional[list[Word]]:
        """生成音频到 out_path；若后端能给出逐词时间戳则返回，否则返回 None。"""
        raise NotImplementedError


class EdgeTTS(TTSBackend):
    @property
    def signature(self) -> str:
        a = self.args
        return f"edge|{a.voice}|{a.rate}|{a.pitch}|{a.volume}"

    async def _once(self, text: str, out_path: Path) -> list[Word]:
        import edge_tts
        a = self.args
        kwargs = dict(rate=a.rate, volume=a.volume, pitch=a.pitch)
        try:
            com = edge_tts.Communicate(text, a.voice, boundary="WordBoundary", **kwargs)
        except TypeError:  # 旧版 edge-tts 没有 boundary 参数，默认就是逐词
            com = edge_tts.Communicate(text, a.voice, **kwargs)
        audio = bytearray()
        words: list[Word] = []
        async for chunk in com.stream():
            if chunk["type"] == "audio":
                audio.extend(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                words.append(Word(chunk["offset"] / HNS, (chunk["offset"] + chunk["duration"]) / HNS, chunk["text"]))
        if not audio:
            raise RuntimeError("edge-tts 没有返回音频")
        out_path.write_bytes(bytes(audio))
        return words

    def synthesize(self, text: str, out_path: Path) -> Optional[list[Word]]:
        try:
            import edge_tts  # noqa: F401
        except ImportError:
            die("缺少 edge-tts：pip install edge-tts")
        last = None
        for attempt in range(1, 4):
            try:
                return asyncio.run(self._once(text, out_path))
            except Exception as e:  # 网络抖动、限流时重试
                last = e
                log(f"edge-tts 第 {attempt} 次失败: {e!s:.120}，{2 * attempt}s 后重试")
                time.sleep(2 * attempt)
        raise RuntimeError(f"edge-tts 连续失败: {last}")


class OpenAICompatTTS(TTSBackend):
    """兼容 OpenAI /v1/audio/speech 的接口：OpenAI、本地 CosyVoice / GPT-SoVITS / Kokoro 等网关均可。"""

    @property
    def signature(self) -> str:
        a = self.args
        return f"openai|{a.tts_url}|{a.tts_model}|{a.voice}|{a.rate}"

    def synthesize(self, text: str, out_path: Path) -> Optional[list[Word]]:
        import urllib.request
        a = self.args
        key = a.tts_key or os.environ.get("TTS_API_KEY") or os.environ.get("OPENAI_API_KEY") or "none"
        body = json.dumps({"model": a.tts_model, "input": text, "voice": a.voice,
                           "response_format": "mp3", "speed": rate_to_speed(a.rate)}).encode("utf-8")
        req = urllib.request.Request(a.tts_url.rstrip("/") + "/audio/speech", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        with urllib.request.urlopen(req, timeout=600) as resp:
            out_path.write_bytes(resp.read())
        return None


class CommandTTS(TTSBackend):
    """任意命令行 TTS。模板占位符：{text} {text_file} {out} {voice}，每个占位符作为一个独立参数替换。"""

    def __init__(self, args):
        super().__init__(args)
        if not args.tts_cmd:
            die("--tts cmd 需要同时给出 --tts-cmd 模板")
        self.ext = args.tts_ext

    @property
    def signature(self) -> str:
        return f"cmd|{self.args.tts_cmd}|{self.args.voice}"

    def synthesize(self, text: str, out_path: Path) -> Optional[list[Word]]:
        text_file = out_path.with_suffix(".txt")
        text_file.write_text(text, encoding="utf-8")
        tokens = shlex.split(self.args.tts_cmd, posix=(os.name != "nt"))
        mapping = {"{text}": text, "{text_file}": str(text_file), "{out}": str(out_path), "{voice}": self.voice or ""}
        cmd = []
        for tok in tokens:
            for k, v in mapping.items():
                tok = tok.replace(k, v)
            cmd.append(tok)
        run(cmd, verbose=self.args.verbose)
        if not out_path.exists():
            raise RuntimeError(f"TTS 命令没有生成文件: {out_path}")
        return None


def make_backend(args) -> TTSBackend:
    return {"edge": EdgeTTS, "openai": OpenAICompatTTS, "cmd": CommandTTS}[args.tts](args)


def tts_cached(backend: TTSBackend, text: str, cache_dir: Path, force: bool):
    key = hashlib.sha1(f"{backend.signature}|{text}".encode("utf-8")).hexdigest()[:20]
    audio = cache_dir / f"{key}.{backend.ext}"
    meta = cache_dir / f"{key}.json"
    if not force and audio.exists() and meta.exists():
        data = json.loads(meta.read_text(encoding="utf-8"))
        words = [Word(**w) for w in data["words"]] if data.get("words") is not None else None
        return audio, words, True
    words = backend.synthesize(text, audio)
    meta.write_text(json.dumps({"text": text, "words": [w.__dict__ for w in words] if words is not None else None},
                               ensure_ascii=False), encoding="utf-8")
    return audio, words, False


# ------------------------------------------------------------------ 4. 术语读法、字幕切分与对齐
def build_pron_patterns(pron_map: dict) -> list:
    pats = []
    for k, v in pron_map.items():
        if re.fullmatch(r"[A-Za-z0-9]+", k):
            pats.append((re.compile(rf"(?<![A-Za-z0-9]){re.escape(k)}(?![A-Za-z0-9])"), v))
        else:
            pats.append((re.compile(re.escape(k)), v))
    return pats


def apply_pron(text: str, pats: list) -> str:
    for pat, rep in pats:
        text = pat.sub(rep, text)
    return text


def split_long(s: str, max_len: float) -> list[str]:
    """把一条过长的句子均衡地切成若干段：优先在逗号/顿号处切，其次在空格处切，最后按宽度硬切。"""
    import math
    parts: list[str] = []
    rest = s
    while display_len(rest) > max_len:
        n = math.ceil(display_len(rest) / max_len)
        want = display_len(rest) / n                  # 这一段的理想宽度
        acc, hard, soft, space = 0.0, None, None, None
        for i, ch in enumerate(rest):
            acc += display_len(ch)
            if acc > max_len:
                break
            if hard is None and acc >= want:
                hard = i
            if want * 0.6 <= acc <= want * 1.35:
                if ch in SOFT_BREAK and (soft is None or abs(acc - want) < abs(soft[1] - want)):
                    soft = (i, acc)
                if ch == " " and (space is None or abs(acc - want) < abs(space[1] - want)):
                    space = (i, acc)
        if soft is not None:
            cut = soft[0]
        elif space is not None:
            cut = space[0]
        else:
            cut = hard if hard is not None else max(i - 1, 0)
        parts.append(rest[:cut + 1].strip())
        rest = rest[cut + 1:].strip()
    if rest:
        parts.append(rest)
    return [p for p in parts if p]


def split_cues(text: str, max_len: float) -> list[str]:
    """先按句末标点/换行切成句子，再把过长的句子均衡拆分。"""
    sents, buf = [], ""
    for ch in text:
        buf += ch
        if ch in SENT_END:
            if buf.strip():
                sents.append(buf.strip())
            buf = ""
    if buf.strip():
        sents.append(buf.strip())
    cues: list[str] = []
    for s in sents:
        cues += split_long(s, max_len)
    return cues


def align_cues(cues_display: list[str], cues_tts: list[str], words: Optional[list[Word]],
               seg_duration: float) -> list[list]:
    """给每条字幕定时间。有逐词时间戳就按词对齐；否则按字数比例分配。返回 [[start, end, text], ...]。"""
    result: list[list] = []
    if words:
        tts_text = " ".join(cues_tts)
        spans, cursor = [], 0
        for w in words:
            idx = tts_text.find(w.text, cursor)
            if idx < 0:
                continue
            spans.append((idx, idx + len(w.text), w.start, w.end))
            cursor = idx + len(w.text)
        pos, prev_end = 0, 0.0
        for cd, ct in zip(cues_display, cues_tts):
            a, b = pos, pos + len(ct)
            pos = b + 1
            hit = [s for s in spans if s[0] < b and s[1] > a]
            if hit:
                start, end = min(s[2] for s in hit), max(s[3] for s in hit)
            else:
                start, end = prev_end, prev_end + max(0.4, display_len(cd) * 0.22)
            result.append([start, end, cd])
            prev_end = end
    else:
        total = max(seg_duration - 0.15, 0.1)
        weights = [max(display_len(c), 1.0) for c in cues_display]
        wsum = sum(weights)
        t = 0.1
        for cd, w in zip(cues_display, weights):
            d = total * w / wsum
            result.append([t, t + d, cd])
            t += d
    # 收尾：时间单调、字幕略延后消失、相邻间隙小于 0.6s 时连续显示、不超出音频时长
    for i, cue in enumerate(result):
        if i > 0:
            cue[0] = max(cue[0], result[i - 1][1])
        has_next = i + 1 < len(result)
        limit = (result[i + 1][0] - 0.04) if has_next else seg_duration
        end = cue[1] + 0.15
        if has_next and result[i + 1][0] - cue[1] <= 0.6:
            end = limit
        end = min(end, limit)
        cue[1] = max(end, cue[0] + 0.25)
    return result


# ------------------------------------------------------------------ 5. 每页音频
def write_silence(path: Path, seconds: float, verbose: bool) -> None:
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{seconds:.3f}", "-c:a", "pcm_s16le", path], verbose=verbose)


def to_wav(src: Path, dst: Path, verbose: bool) -> float:
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", src,
         "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", dst], verbose=verbose)
    return probe_duration(dst)


def plan_steps(segments: list, seg_durs: dict, lead_in: float, lead_out: float,
               step_min_dur: float, fixed_dur: Optional[float]):
    """把一页的段落排成音频片段序列，并算出每一步（[next] 分隔）的时长。

    seg_durs: {文本段下标: 音频时长}。返回 (parts, step_durs, lead_out_eff)；
    parts 元素为 (kind, ref, duration, step)，kind 是 "seg"（ref=段下标）或 "silence"（ref=None）。
    没有任何内容的步会被填入 step_min_dur 的静音，保证画面至少停留这么久。
    """
    n_steps = 1 + sum(1 for s in segments if s.kind == "next")
    parts: list[tuple] = []
    has_content = [False] * n_steps
    step = 0
    for si, seg in enumerate(segments):
        if seg.kind == "next":
            if not has_content[step]:
                parts.append(("silence", None, step_min_dur, step))
            step += 1
        elif seg.kind == "pause":
            parts.append(("silence", None, seg.pause, step))
            has_content[step] = True
        else:
            parts.append(("seg", si, seg_durs[si], step))
            has_content[step] = True
    if n_steps > 1 and not has_content[step]:
        parts.append(("silence", None, step_min_dur, step))

    speech = sum(p[2] for p in parts)
    lead_out_eff = lead_out
    if fixed_dur and fixed_dur > lead_in + speech + lead_out:
        lead_out_eff = fixed_dur - lead_in - speech
    step_durs = [0.0] * n_steps
    step_durs[0] += lead_in
    for _, _, d, st in parts:
        step_durs[st] += d
    step_durs[-1] += lead_out_eff
    return parts, step_durs, lead_out_eff


def build_slide_audio(slide: SlideScript, backend: TTSBackend, args, build: Path, pats: list):
    """返回 (wav_path, duration, cues, step_durs)；cues 的时间相对本页起点，step_durs 长度 == slide.steps。"""
    audio_dir = build / "audio"
    cache_dir = build / "tts_cache"
    audio_dir.mkdir(exist_ok=True)
    cache_dir.mkdir(exist_ok=True)
    wav = audio_dir / f"slide_{slide.index:03d}.wav"

    if not slide.has_speech:
        dur = slide.fixed_dur if slide.fixed_dur else args.silent_dur
        write_silence(wav, dur, args.verbose)
        return wav, dur, [], [dur / slide.steps] * slide.steps

    # 1) 先把每个文本段配成音频，拿到时长和字幕
    seg_wavs: dict[int, Path] = {}
    seg_durs: dict[int, float] = {}
    seg_cues: dict[int, list] = {}
    for si, seg in enumerate(slide.segments):
        if seg.kind != "text":
            continue
        cues_display = split_cues(seg.text, args.sub_max_len)
        cues_tts = [apply_pron(c, pats) for c in cues_display]
        tts_text = " ".join(cues_tts)
        try:
            audio, words, cached = tts_cached(backend, tts_text, cache_dir, args.force)
        except Exception as e:
            raise RuntimeError(f"第 {slide.index} 页 TTS 失败: {e}") from e
        p = audio_dir / f"slide_{slide.index:03d}_{si:02d}.wav"
        dur = to_wav(audio, p, args.verbose)
        seg_wavs[si], seg_durs[si] = p, dur
        seg_cues[si] = align_cues(cues_display, cues_tts, words, dur)
        log(f"  第 {slide.index} 页 段 {si}: {dur:5.1f}s {'(缓存)' if cached else ''} {seg.text[:28]!r}")

    # 2) 排序列、算每步时长
    parts, step_durs, lead_out = plan_steps(slide.segments, seg_durs, args.lead_in, args.lead_out,
                                            args.step_min_dur, slide.fixed_dur)
    inputs: list[Path] = []
    cues: list[list] = []
    offset = args.lead_in
    for pi, (kind, ref, dur, _) in enumerate(parts):
        if kind == "silence":
            p = audio_dir / f"slide_{slide.index:03d}_sil{pi:02d}.wav"
            write_silence(p, dur, args.verbose)
            inputs.append(p)
        else:
            inputs.append(seg_wavs[ref])
            cues += [[offset + a, offset + b, t] for a, b, t in seg_cues[ref]]
        offset += dur

    # 3) 拼成本页音频：开头留白 + 各段 + 结尾留白
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for p in inputs:
        cmd += ["-i", p]
    chain = "".join(f"[{i}:a]" for i in range(len(inputs)))
    fc = (f"{chain}concat=n={len(inputs)}:v=0:a=1,"
          f"adelay={int(args.lead_in * 1000)}|{int(args.lead_in * 1000)},"
          f"apad=pad_dur={lead_out:.3f}[a]")
    cmd += ["-filter_complex", fc, "-map", "[a]", "-c:a", "pcm_s16le", wav]
    run(cmd, verbose=args.verbose)
    total = probe_duration(wav)
    step_durs[-1] = max(0.1, total - sum(step_durs[:-1]))   # 消除采样误差，让画面与音频总长一致
    return wav, total, cues, step_durs


# ------------------------------------------------------------------ 6. 合成
def default_sub_font() -> str:
    return {"Windows": "Microsoft YaHei", "Darwin": "PingFang SC"}.get(platform.system(), "Noto Sans CJK SC")


def write_srt(cues: list[list], path: Path) -> None:
    lines = []
    for i, (s, e, t) in enumerate(cues, 1):
        lines += [str(i), f"{fmt_srt_time(s)} --> {fmt_srt_time(e)}", t.replace("\n", " "), ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def compose(timeline: list[dict], build: Path, out_mp4: Path, args) -> None:
    w, h = args.size
    total = sum(t["duration"] for t in timeline)
    # 图片时间轴（concat demuxer），路径相对 build 目录，避免转义问题；每页按步展开
    vl = ["ffconcat version 1.0"]
    for t in timeline:
        for st in t["steps"]:
            vl += [f"file '{st['image']}'", f"duration {st['duration']:.3f}"]
    vl.append(f"file '{timeline[-1]['steps'][-1]['image']}'")  # concat demuxer 需要重复最后一帧
    (build / "video_list.txt").write_text("\n".join(vl) + "\n", encoding="utf-8")
    al = ["ffconcat version 1.0"] + [f"file '{t['audio']}'" for t in timeline]
    (build / "audio_list.txt").write_text("\n".join(al) + "\n", encoding="utf-8")

    log("拼接音轨 ...")
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", "audio_list.txt", "-c:a", "pcm_s16le", "full_audio.wav"], cwd=build, verbose=args.verbose)

    vf = (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
          f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps={args.fps},format=yuv420p")
    if args.subtitles:
        style = (f"FontName={args.sub_font},FontSize={args.sub_size},PrimaryColour=&H00FFFFFF,"
                 f"OutlineColour=&H00000000,BorderStyle=1,Outline=1.5,Shadow=0,MarginV={args.sub_margin},Alignment=2")
        vf += f",subtitles=subs.srt:force_style='{style}'"
    vf += "[v]"

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "info" if args.verbose else "error", "-stats",
           "-f", "concat", "-safe", "0", "-i", "video_list.txt", "-i", "full_audio.wav"]
    if args.bgm:
        cmd += ["-stream_loop", "-1", "-i", str(Path(args.bgm).resolve())]
        fade_st = max(total - 3.0, 0.0)
        af = (f";[1:a]aformat=sample_rates=48000:channel_layouts=stereo[voice];"
              f"[2:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={args.bgm_volume},"
              f"afade=t=in:st=0:d=1.5,afade=t=out:st={fade_st:.2f}:d=3[bgm];"
              f"[voice][bgm]amix=inputs=2:duration=first:dropout_transition=3:normalize=0[a]")
        amap = "[a]"
    else:
        af, amap = "", "1:a"
    cmd += ["-filter_complex", vf + af, "-map", "[v]", "-map", amap,
            "-c:v", "libx264", "-preset", args.preset, "-crf", str(args.crf), "-tune", "stillimage",
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", "-shortest", str(out_mp4.resolve())]
    log("编码视频 ...")
    run(cmd, cwd=build, verbose=args.verbose, live=True)


# ------------------------------------------------------------------ 报告
def estimate_seconds(slide: SlideScript, args) -> float:
    if slide.skip:
        return 0.0
    if not slide.has_speech:
        return slide.fixed_dur or args.silent_dur
    speech = sum(display_len(s.text) / 4.0 if s.kind == "text" else s.pause for s in slide.segments)
    return max(args.lead_in + speech + args.lead_out, slide.fixed_dur or 0)


STEP_SOURCE_LABEL = {"anim": "按动画", "tags": "按 [step=] 标记", "paras": "按段落", "none": "无可分步内容", "": ""}


def write_review(slides: list[SlideScript], path: Path, args) -> float:
    lines = ["# 口播稿校对表", "", "| 页 | 状态 | 字数 | 预估秒 | 备注开头 |", "|---|---|---|---|---|"]
    total = 0.0
    for s in slides:
        est = estimate_seconds(s, args)
        total += est
        state = "跳过" if s.skip else ("隐藏" if s.hidden else ("无口播" if not s.has_speech else "口播"))
        if not s.skip and s.steps > 1:
            state += f" · {s.steps} 步" + (f"({STEP_SOURCE_LABEL.get(s.step_source, '')})" if s.step_source else "")
        head = s.display_text.replace("\n", " ")[:30]
        lines.append(f"| {s.index} | {state} | {int(display_len(s.display_text))} | {est:.0f} | {head} |")
    lines += ["", f"预估总时长约 {total / 60:.1f} 分钟（按每秒 4 个汉字估算）", ""]
    for s in slides:
        if s.skip:
            continue
        lines += [f"## 第 {s.index} 页", ""]
        if not s.has_speech:
            lines += [f"（无口播，停留 {s.fixed_dur or args.silent_dur:g} 秒）", ""]
        step = 0
        for seg in s.segments:
            if seg.kind == "next":
                step += 1
                lines += [f"—— 第 {step + 1} 步 ——", ""]
            elif seg.kind == "pause":
                lines += [f"（停顿 {seg.pause:g} 秒）", ""]
            else:
                lines += [seg.text, ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return total


# ------------------------------------------------------------------ 主流程
def parse_size(s: str):
    m = re.fullmatch(r"(\d+)x(\d+)", s)
    if not m:
        raise argparse.ArgumentTypeError("尺寸格式应为 1920x1080")
    return int(m.group(1)), int(m.group(2))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="PPT 备注 → TTS 配音 → FFmpeg 合成讲解视频",
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("pptx", nargs="?", help="输入 .pptx")
    p.add_argument("--version", action="version", version=f"ppt2video {__version__}")
    p.add_argument("-o", "--output", help="输出 mp4，默认与 pptx 同名")
    p.add_argument("--build", help="中间文件目录，默认 <pptx>_build；TTS 缓存也放这里")
    p.add_argument("--render", choices=["soffice", "powerpoint"], default="soffice", help="页面渲染方式")
    p.add_argument("--size", type=parse_size, default=(1920, 1080), help="输出分辨率，默认 1920x1080")
    p.add_argument("--fps", type=int, default=25)
    p.add_argument("--crf", type=int, default=20)
    p.add_argument("--preset", default="medium")
    # TTS
    p.add_argument("--tts", choices=["edge", "openai", "cmd"], default="edge")
    p.add_argument("--voice", default="zh-CN-YunxiNeural",
                   help="edge 常用: zh-CN-YunxiNeural / zh-CN-YunjianNeural / zh-CN-XiaoxiaoNeural / zh-CN-YunyangNeural")
    p.add_argument("--rate", default="+0%", help="语速，如 +10%% 或 -5%%")
    p.add_argument("--pitch", default="+0Hz")
    p.add_argument("--volume", default="+0%")
    p.add_argument("--tts-url", default="https://api.openai.com/v1", help="openai 后端的 base url")
    p.add_argument("--tts-model", default="tts-1")
    p.add_argument("--tts-key", help="API key，缺省读 TTS_API_KEY / OPENAI_API_KEY")
    p.add_argument("--tts-cmd", help="cmd 后端模板，占位符 {text} {text_file} {out} {voice}")
    p.add_argument("--tts-ext", default="mp3", help="cmd 后端输出音频扩展名，如 wav / aiff")
    p.add_argument("--pron-map", help="术语读法 JSON，如 {\"PCIe\": \"P C I E\"}")
    p.add_argument("--no-default-pron", action="store_true", help="不使用内置术语读法表")
    # 节奏
    p.add_argument("--lead-in", type=float, default=0.5, help="每页开口前留白秒数")
    p.add_argument("--lead-out", type=float, default=0.8, help="每页说完后留白秒数")
    p.add_argument("--silent-dur", type=float, default=4.0, help="无备注页默认停留秒数")
    p.add_argument("--step-min-dur", type=float, default=1.0, help="[next] 分步中没有口播的步至少停留秒数")
    p.add_argument("--ignore-next", action="store_true", help="忽略备注里的 [next]，整页一次显示（快速预览用）")
    # 字幕 / 音乐
    p.add_argument("--subtitles", action="store_true", help="把字幕烧进视频（srt 文件总会生成）")
    p.add_argument("--sub-max-len", type=float, default=22, help="单条字幕最大长度（汉字计 1，半角计 0.5）")
    p.add_argument("--sub-font", default=default_sub_font())
    p.add_argument("--sub-size", type=int, default=16)
    p.add_argument("--sub-margin", type=int, default=40)
    p.add_argument("--bgm", help="背景音乐文件，自动循环")
    p.add_argument("--bgm-volume", type=float, default=0.12)
    # 其他
    p.add_argument("--max-slides", type=int, help="只处理前 N 页（调试用）")
    p.add_argument("--include-hidden", action="store_true", help="隐藏页也进视频（LibreOffice 渲染时通常拿不到）")
    p.add_argument("--dry-run", action="store_true", help="只解析备注并生成校对表")
    p.add_argument("--force", action="store_true", help="忽略 TTS 缓存，全部重新配音")
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--list-voices", action="store_true", help="列出 edge-tts 音色后退出")
    p.add_argument("--locale", default="zh-CN", help="--list-voices 的语言前缀过滤，空字符串表示全部")
    return p


async def list_voices(locale: str) -> None:
    import edge_tts
    voices = await edge_tts.list_voices()
    for v in sorted(voices, key=lambda x: x["ShortName"]):
        if locale and not v["Locale"].startswith(locale):
            continue
        tags = ", ".join(v.get("VoiceTag", {}).get("VoicePersonalities", []))
        print(f'{v["ShortName"]:34} {v["Gender"]:7} {tags}')


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args()

    if args.list_voices:
        asyncio.run(list_voices(args.locale))
        return
    if not args.pptx:
        die("请指定输入 .pptx（或使用 --list-voices）")

    pptx = Path(args.pptx).expanduser().resolve()
    if not pptx.exists():
        die(f"文件不存在: {pptx}")
    out_mp4 = Path(args.output).expanduser().resolve() if args.output else pptx.with_suffix(".mp4")
    build = Path(args.build).expanduser().resolve() if args.build else pptx.with_name(pptx.stem + "_build")
    build.mkdir(parents=True, exist_ok=True)

    # 1. 备注
    slides = read_slides(pptx)
    for s in slides:
        if s.hidden and not args.include_hidden:
            s.skip = True
        if args.ignore_next:
            s.segments = [seg for seg in s.segments if seg.kind != "next"]
    attach_step_models(pptx, slides)
    review = build / "notes_review.md"
    total_est = write_review(slides, review, args)
    n_speech = sum(1 for s in slides if not s.skip and s.has_speech)
    n_silent = sum(1 for s in slides if not s.skip and not s.has_speech)
    n_stepped = sum(1 for s in slides if not s.skip and s.steps > 1)
    log(f"读取 {pptx.name}: 共 {len(slides)} 页，口播 {n_speech} 页，无口播 {n_silent} 页，"
        f"跳过 {sum(1 for s in slides if s.skip)} 页，分步 {n_stepped} 页，预估 {total_est / 60:.1f} 分钟")
    log(f"口播稿校对表: {review}")
    if args.dry_run:
        return

    need_tool("ffmpeg", "请安装 FFmpeg 并加入 PATH")
    need_tool("ffprobe", "请安装 FFmpeg 并加入 PATH")

    # 2. 渲染：整页图 + 分步图
    log("渲染页面 ...")
    images = render_deck(pptx, build / "slides", build, args)
    assign_images(slides, images, args.include_hidden)
    render_steps(pptx, slides, build, args)
    active = [s for s in slides if not s.skip]
    if args.max_slides:
        active = active[:args.max_slides]
    if not active:
        die("没有可用页面")

    # 3./4./5. 配音 + 每页音频
    pron_map = {} if args.no_default_pron else dict(DEFAULT_PRON_MAP)
    if args.pron_map:
        pron_map.update(json.loads(Path(args.pron_map).read_text(encoding="utf-8")))
    pats = build_pron_patterns(pron_map)
    backend = make_backend(args)
    log(f"TTS 后端: {backend.signature}")

    timeline: list[dict] = []
    all_cues: list[list] = []
    t0 = 0.0
    for s in active:
        wav, dur, cues, step_durs = build_slide_audio(s, backend, args, build, pats)
        steps, ts = [], t0
        for k, (img, d) in enumerate(zip(s.step_images, step_durs)):
            steps.append({"step": k, "image": Path(img).relative_to(build).as_posix(),
                          "start": round(ts, 3), "duration": round(d, 3)})
            ts += d
        timeline.append({"slide": s.index, "start": round(t0, 3), "duration": round(dur, 3),
                         "image": steps[0]["image"], "steps": steps, "step_source": s.step_source,
                         "audio": wav.relative_to(build).as_posix(), "has_speech": s.has_speech,
                         "cues": [[round(t0 + a, 3), round(t0 + b, 3), t] for a, b, t in cues]})
        all_cues += [[t0 + a, t0 + b, t] for a, b, t in cues]
        t0 += dur
    (build / "timeline.json").write_text(json.dumps(timeline, ensure_ascii=False, indent=1), encoding="utf-8")

    srt_out = out_mp4.with_suffix(".srt")
    write_srt(all_cues, build / "subs.srt")
    shutil.copyfile(build / "subs.srt", srt_out)

    # 6. 合成
    compose(timeline, build, out_mp4, args)
    log(f"完成: {out_mp4}  时长 {t0 / 60:.1f} 分钟")
    log(f"字幕: {srt_out}")
    log(f"中间文件: {build}（含 timeline.json、TTS 缓存，可重复使用）")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        die("已中断", 130)
    except RuntimeError as e:
        die(str(e))
