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
  每个口播段从 config/pronunciation.json 读取规则，0x 数据逐位读、专业缩写逐字母读。
  只影响配音，不改字幕；--pron-map 可追加本次规则，--no-default-pron 关闭全局与内置规则。
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import html
import io
import json
import math
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Optional

from avatar_pip import parse_position
from video_encoding import EncoderChoice, run_video_encode, validate_encoder_options
from tts_voices import LOCAL_VOICE, TTS_BACKENDS
from pronunciation import (DEFAULT_PRON_MAP, DEFAULT_RULES_PATH, HEX_LITERAL_RE, ACRONYM_RE,
                           apply_pron, pron_ssml, build_pron_patterns, load_pronunciation_rules)

__version__ = "0.8.0"

HNS = 10_000_000  # edge-tts 时间单位：100 纳秒

SENT_END = "。！？；!?;\n"
SOFT_BREAK = "，、,：:"


# ------------------------------------------------------------------ 通用工具
def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def die(msg: str, code: int = 1) -> None:
    raise RuntimeError(msg)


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
    title: str = ""
    avatar: str = ""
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


TAG_RE = re.compile(r"\[\s*(skip|next|dur\s*=\s*([\d.]+)|pause\s*=\s*([\d.]+)|avatar\s*=\s*(off|tl|tr|bl|br))\s*\]", re.I)
AVATAR_RE = re.compile(r"\[\s*avatar\s*=\s*(off|tl|tr|bl|br)\s*\]", re.I)
STEP_TAG_RE = re.compile(r"\[\s*step\s*=\s*(\d+)\s*\]", re.I)


def normalize_text(t: str) -> str:
    t = t.replace("\r", "")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in t.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def parse_avatar(raw: str) -> str:
    text = "\n".join(ln for ln in raw.splitlines() if not ln.strip().startswith("#"))
    tags = AVATAR_RE.findall(text)
    return tags[-1].lower() if tags else ""


def parse_notes(raw: str):
    """解析备注：去掉 # 注释行，提取 [skip] [next] [dur=] [pause=]，返回 (segments, skip, fixed_dur)。"""
    text = "\n".join(ln for ln in raw.replace("\r", "").split("\n") if not ln.strip().startswith("#"))
    for control in re.finditer(r"\[\s*(?:dur|pause|avatar)\s*=[^\]]*\]", text, re.I):
        if not TAG_RE.fullmatch(control.group()):
            raise ValueError(f"备注控制标记格式错误: {control.group()}")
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
    if fixed is not None and fixed <= 0:
        raise ValueError("[dur=] 必须大于 0")
    return segments, skip, fixed


def slide_title(slide, index: int) -> str:
    """Prefer authored/native titles; chapter counters and footers are not titles."""
    for shape in slide.shapes:
        if getattr(shape, "has_text_frame", False) and shape.name == "Authoring Semantic Title" and shape.text.strip():
            return shape.text.strip()
    if slide.shapes.title is not None and slide.shapes.title.text.strip():
        return slide.shapes.title.text.strip()
    from pptx.enum.shapes import PP_PLACEHOLDER
    excluded = {PP_PLACEHOLDER.SLIDE_NUMBER, PP_PLACEHOLDER.DATE, PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.HEADER}
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False):
            continue
        if shape.is_placeholder and shape.placeholder_format.type in excluded:
            continue
        text = shape.text.strip()
        if not text or re.fullmatch(r"(?:章节\s*)?\d+(?:\s*[/／]\s*\d+)?", text):
            continue
        return text.splitlines()[0]
    return f"第 {index} 页"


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
        title = slide_title(slide, i)
        slides.append(SlideScript(index=i, raw=raw, hidden=hidden, skip=skip,
                                  fixed_dur=fixed, segments=segments, avatar=parse_avatar(raw),
                                  title=title))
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
                    if p.find(_qn("a:endParaRPr")) is None:
                        metrics = p.find(f"{_qn('a:r')}/{_qn('a:rPr')}")
                        if metrics is not None:
                            metrics = copy.deepcopy(metrics)
                            metrics.tag = _qn("a:endParaRPr")
                            p.append(metrics)
                    for child in list(p):
                        if child.tag in (_qn("a:r"), _qn("a:fld"), _qn("a:br")):
                            p.remove(child)
                    from lxml import etree
                    pp = p.find(_qn("a:pPr"))
                    if pp is None:
                        pp = etree.Element(_qn("a:pPr"))
                        p.insert(0, pp)
                    for child in list(pp):
                        if child.tag in (_qn("a:buChar"), _qn("a:buAutoNum"), _qn("a:buBlip"), _qn("a:buNone")):
                            pp.remove(child)
                    etree.SubElement(pp, _qn("a:buNone"))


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
    if os.environ.get("PPT2VIDEO_SOFFICE"):
        return os.environ["PPT2VIDEO_SOFFICE"]
    for name in ("soffice", "libreoffice", "soffice.exe"):
        p = shutil.which(name)
        if p:
            return p
    candidates = [
        Path(__file__).resolve().parent / ".tools" / "libreoffice" / "program" / "soffice.exe",
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        "/usr/lib/libreoffice/program/soffice",
        "/opt/libreoffice/program/soffice",
    ]
    for c in candidates:
        if Path(c).exists():
            return str(c)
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
    pdf = img_dir / (pptx.stem + ".pdf")
    pdf.unlink(missing_ok=True)
    run([soffice, "--headless", "--norestore", "--nologo",
         f"-env:UserInstallation={profile.as_uri()}",
         "--convert-to", "pdf", "--outdir", img_dir, pptx], verbose=verbose)
    pdf = img_dir / (pptx.stem + ".pdf")
    if not pdf.exists():
        die(f"LibreOffice 没有生成 PDF: {pptx.name}，可用 --verbose 查看输出")
    return rasterize_pdf(pdf, img_dir, long_side, verbose)


class PowerPointUnavailable(RuntimeError):
    """PowerPoint 的自动化组件在本机不可用。"""


def render_powerpoint(pptx: Path, img_dir: Path, width: int, height: int) -> list[Path]:
    """Windows 专用：调用 PowerPoint 逐页导出 PNG，字体与效果还原度最高。"""
    try:
        import pywintypes
        import win32com.client  # type: ignore
    except ImportError as exc:
        raise PowerPointUnavailable("当前环境无法加载 pywin32") from exc
    try:
        app = win32com.client.DispatchEx("PowerPoint.Application")
    except pywintypes.com_error as exc:
        # CO_E_CLASSSTRING / REGDB_E_CLASSNOTREG
        if exc.hresult not in (-2147221005, -2147221164):
            raise
        raise PowerPointUnavailable("本机未注册 PowerPoint 自动化组件") from exc
    pres = None
    out: list[Path] = []
    try:
        pres = app.Presentations.Open(str(pptx.resolve()), True, False, False)  # ReadOnly, Untitled, WithWindow
        img_dir.mkdir(parents=True, exist_ok=True)
        for old in img_dir.glob("slide-*.png"):
            old.unlink()
        # Export 的宽高必须遵循 PPT 原始比例，竖屏由合成阶段留白布局。
        ratio = float(pres.PageSetup.SlideWidth) / float(pres.PageSetup.SlideHeight)
        if width / height > ratio:
            width = max(1, round(height * ratio))
        else:
            height = max(1, round(width / ratio))
        for i in range(1, pres.Slides.Count + 1):
            target = img_dir / f"slide-{i:03d}.png"
            pres.Slides(i).Export(str(target.resolve()), "PNG", width, height)
            out.append(target)
    finally:
        if pres is not None:
            pres.Close()
        if app.Presentations.Count == 0:
            app.Quit()
    return out


def render_deck(pptx: Path, img_dir: Path, build: Path, args) -> list[Path]:
    """按 --render 选择后端，把一份 PPTX 渲染成 img_dir/slide-NNN.png。"""
    w, h = args.size
    if args.render == "powerpoint":
        try:
            return render_powerpoint(pptx, img_dir, w, h)
        except PowerPointUnavailable as exc:
            if not find_soffice():
                raise RuntimeError(f"{exc}，也未找到 LibreOffice。请安装 LibreOffice，"
                                   "或安装并修复桌面版 PowerPoint 后重试。") from exc
            log(f"{exc}，改用 LibreOffice 渲染。")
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
        if not step_dir.resolve().is_relative_to((build / "steps").resolve()):
            raise ValueError("分步目录必须位于 build/steps 内")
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


def _configure_edge_synthesis_endpoint():
    """Temporary compatibility for edge-tts #490; preserve upstream fixes.

    Only redirect the legacy synthesis URL. Do not alter token generation,
    browser version, headers, voice, timings, TLS or installed package files.
    https://github.com/rany2/edge-tts/issues/490
    """
    from urllib.parse import urlsplit
    import edge_tts.communicate as communicate
    current = getattr(communicate, 'WSS_URL', '')
    if not isinstance(current, str):
        return False
    endpoint = urlsplit(current)
    if (endpoint.scheme != 'wss' or endpoint.hostname != 'speech.platform.bing.com'
            or endpoint.path != '/consumer/speech/synthesize/readaloud/edge/v1'):
        return False
    from edge_tts.constants import TRUSTED_CLIENT_TOKEN
    communicate.WSS_URL = ('wss://api.msedgeservices.com/tts/cognitiveservices/websocket/v1'
                           '?Ocp-Apim-Subscription-Key=' + TRUSTED_CLIENT_TOKEN)
    return True


class EdgeTTS(TTSBackend):
    def __init__(self, args):
        super().__init__(args)
        self._service_rejected = None

    @property
    def signature(self) -> str:
        a = self.args
        return f"edge|{a.voice}|{a.rate}|{a.pitch}|{a.volume}"

    async def _once(self, text: str, out_path: Path) -> list[Word]:
        import edge_tts
        if _configure_edge_synthesis_endpoint():
            log('Edge 配音地址兼容：使用 api.msedgeservices.com；音色、认证算法和逐词时间戳保持原设置')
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
        if self._service_rejected is not None:
            raise RuntimeError(self._service_rejected) from None
        try:
            import edge_tts  # noqa: F401
        except ImportError:
            die("缺少 edge-tts：pip install edge-tts")
        last = None
        for attempt in range(1, 4):
            try:
                return asyncio.run(self._once(text, out_path))
            except Exception as e:  # 网络抖动、限流时重试
                if getattr(e, 'status', None) == 403:
                    # edge-tts already retries 403 once after clock correction.
                    # More queued pages must not hammer the rejected endpoint.
                    self._service_rejected = (
                        'Edge 语音服务返回 HTTP 403，拒绝配音连接；本次停止重复请求。'
                        '已完成的 PPT、讲稿和音频缓存保留；请待服务恢复后续跑，'
                        '或选择其他已配置的 TTS 后端。')
                    raise RuntimeError(self._service_rejected) from None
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


class AzureTTS(TTSBackend):
    """Azure 官方 REST TTS，支持经过转义的 SSML phoneme。"""
    ext = "wav"

    def __init__(self, args):
        super().__init__(args)
        self.key = args.azure_key or os.environ.get("AZURE_SPEECH_KEY")
        region = args.azure_region or os.environ.get("AZURE_SPEECH_REGION")
        self.endpoint = args.azure_endpoint or (f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1" if region else "")
        if not self.key or not self.endpoint:
            raise ValueError("Azure TTS 需要 AZURE_SPEECH_KEY 和 AZURE_SPEECH_REGION（或 --azure-key/--azure-region/--azure-endpoint）")
        if not self.endpoint.startswith("https://"):
            raise ValueError("Azure endpoint 必须使用 https://")

    @property
    def signature(self):
        a = self.args
        return f"azure|{self.endpoint}|{a.voice}|{a.rate}|{a.pitch}|{a.volume}"

    def synthesize(self, text, out_path):
        import urllib.request
        a = self.args
        locale = "-".join(a.voice.split("-")[:2])
        rate = f"{rate_to_speed(a.rate):.3f}"
        # edge 的百分比音量转换为 Azure 的 0..100 数值。
        volume = max(0, min(100, round(100 * rate_to_speed(a.volume))))
        body = (f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="{html.escape(locale, quote=True)}">'
                f'<voice name="{html.escape(a.voice, quote=True)}"><prosody rate="{rate}" '
                f'pitch="{html.escape(a.pitch, quote=True)}" volume="{volume}">{text}</prosody></voice></speak>')
        req = urllib.request.Request(self.endpoint, data=body.encode("utf-8"), method="POST", headers={
            "Ocp-Apim-Subscription-Key": self.key, "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": "riff-48khz-16bit-mono-pcm", "User-Agent": f"ppt2video/{__version__}"})
        with urllib.request.urlopen(req, timeout=600) as resp:
            data = resp.read()
        if not data:
            raise RuntimeError("Azure TTS 未返回音频")
        out_path.write_bytes(data)
        return None


def split_command(template: str, windows: Optional[bool] = None) -> list[str]:
    if template.startswith("@"):
        template = Path(template[1:]).read_text(encoding="utf-8-sig").strip()
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return shlex.split(template)
    # Windows CRT 规则同时支持 --name="two words" 和嵌套的转义双引号。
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


class CommandTTS(TTSBackend):
    """任意命令行 TTS。模板占位符：{text} {text_file} {out} {voice}，每个占位符作为一个独立参数替换。"""

    def __init__(self, args):
        super().__init__(args)
        if not args.tts_cmd:
            die("--tts cmd 需要同时给出 --tts-cmd 模板")
        self.tokens = split_command(args.tts_cmd)
        self.ext = args.tts_ext

    @property
    def signature(self) -> str:
        return f"cmd|{json.dumps(self.tokens, ensure_ascii=False)}|{self.args.voice}|{self.ext}"

    def synthesize(self, text: str, out_path: Path) -> Optional[list[Word]]:
        text_file = out_path.with_suffix(".txt")
        text_file.write_text(text, encoding="utf-8")
        tokens = self.tokens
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


class LocalVoiceTTS(TTSBackend):
    """One local Qwen model and one reference prompt per video task."""
    ext = "wav"
    model_dir = Path(__file__).resolve().parent / ".tools" / "Qwen3-TTS-12Hz-0.6B-Base"

    def __init__(self, args):
        super().__init__(args)
        if not LOCAL_VOICE.is_file():
            raise ValueError(f"找不到本地音色参考音频：{LOCAL_VOICE}")
        self.reference = LOCAL_VOICE.read_bytes()
        digest = hashlib.sha256(self.reference).hexdigest()
        # A replacement recording must never inherit the previous transcript.
        transcript = LOCAL_VOICE.parent / ".settings" / "voices" / f"{digest}.txt"
        self.transcript = transcript.read_text(encoding="utf-8-sig").strip() if transcript.is_file() else ""
        prompt_hash = hashlib.sha256(self.transcript.encode()).hexdigest()
        self._signature = f"local|{self.model_dir.name}|{LOCAL_VOICE.name}|{digest[:20]}|{prompt_hash[:20]}"
        self.model = None

    @property
    def signature(self):
        return self._signature

    def _load_model(self):
        if not all((self.model_dir / name).is_file() for name in
                   ("model.safetensors", "speech_tokenizer/model.safetensors")):
            raise RuntimeError(f"本地配音模型缺失，请按 README 安装到 {self.model_dir}")
        log("正在初始化本地配音，首次加载模型需要一些时间 …")
        try:
            import torch
            import soundfile as sf
            from qwen_tts import Qwen3TTSModel
        except ImportError as exc:
            raise RuntimeError(f"请按 README 安装本地音色依赖：{exc}") from exc
        if not torch.cuda.is_available():
            raise RuntimeError("本地音色需要可用的 NVIDIA GPU 和 CUDA 版 PyTorch")
        samples, sr = sf.read(io.BytesIO(self.reference), dtype="float32", always_2d=True)
        if len(samples) < sr or not samples.any():
            raise ValueError(f"请检查 {LOCAL_VOICE.name}，参考音频过短或为静音")
        log(f"加载本地音色 {LOCAL_VOICE.name}，使用 {torch.cuda.get_device_name(0)} …")
        model = Qwen3TTSModel.from_pretrained(
            str(self.model_dir), device_map="cuda:0", local_files_only=True,
            dtype=torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16,
            attn_implementation="sdpa")
        self.prompt = model.create_voice_clone_prompt(
            ref_audio=(samples.mean(axis=1), sr), ref_text=self.transcript or None,
            x_vector_only_mode=not self.transcript)
        from local_tts_cuda import PredictorGraph, batch_capacity
        free, _ = torch.cuda.mem_get_info(0)
        self.batch_size = batch_capacity(free)
        self.graph = PredictorGraph(self.batch_size, log)
        log(f"本地配音：可用显存 {free / 2**30:.1f} GiB，每批最多 {self.batch_size} 段")
        self.model = model

    def release(self):
        """Return the model and PyTorch's reserved blocks before NVENC or MuseTalk runs."""
        if self.model is None:
            return
        import gc
        import torch

        self.graph = self.prompt = self.model = None
        gc.collect()
        torch.cuda.empty_cache()

    @staticmethod
    def _chunks(text):
        # Bound generation length independently of the chosen subtitle width.
        chunks = []
        for sentence in split_cues(text, 80):
            if chunks and display_len(chunks[-1]) + display_len(sentence) <= 80:
                chunks[-1] += " " + sentence
            else:
                chunks.append(sentence)
        if not chunks:
            raise ValueError("本地配音需要非空讲稿")
        return chunks

    def _try_generate(self, batch):
        import torch

        try:
            with torch.inference_mode(), self.graph.accelerate(self.model):
                return self.model.generate_voice_clone(
                    text=batch, language="Auto", voice_clone_prompt=self.prompt, max_new_tokens=768)
        except torch.cuda.OutOfMemoryError:
            if len(batch) == 1:
                raise
            self.batch_size = len(batch) // 2
            log(f"显存不足，缩小到每批 {self.batch_size} 段重试")
        # Release the exception traceback and its tensors before clearing unused blocks.
        torch.cuda.empty_cache()
        return None

    def _synthesize_many(self, requests):
        """Batch adjacent chunks across pages, yielding each complete cache entry in order."""
        def pending():
            for page, text in requests:
                chunks = self._chunks(text)
                for i, chunk in enumerate(chunks):
                    yield page, text, chunk, i == len(chunks) - 1

        remaining = pending()
        batch = list(islice(remaining, 1))
        if not batch:  # Fully cached tasks require neither CUDA nor the local model.
            return
        if self.model is None:
            self._load_model()
        import numpy as np

        parts = []
        while True:
            batch.extend(islice(remaining, max(0, self.batch_size - len(batch))))
            if not batch:
                return
            current = batch[:self.batch_size]
            pages = f"{current[0][0]}–{current[-1][0]}" if current[0][0] != current[-1][0] else current[0][0]
            log(f"本地配音：第 {pages} 页，并行合成 {len(current)} 段")
            generated = self._try_generate([chunk for _, _, chunk, _ in current])
            if generated is None:
                continue
            waves, sr = generated
            for (page, text, chunk, last), wave in zip(current, waves, strict=True):
                if not len(wave) or not np.isfinite(wave).all() or not wave.any():
                    raise RuntimeError(f"第 {page} 页本地配音生成了无效音频")
                parts.append((chunk, wave))
                if last:
                    yield text, parts, sr
                    parts = []
            del batch[:len(current)]

    @staticmethod
    def _write_audio(out_path, parts, sr):
        import numpy as np
        import soundfile as sf

        words, offset = [], 0
        for chunk, wave in parts:
            words.append(Word(offset / sr, (offset + len(wave)) / sr, chunk))
            offset += len(wave)
        sf.write(out_path, np.concatenate([wave for _, wave in parts]), sr, subtype="PCM_16")
        return words

    def synthesize(self, text: str, out_path: Path) -> list[Word]:
        _, parts, sr = next(self._synthesize_many([(1, text)]))
        return self._write_audio(out_path, parts, sr)

    def prepare(self, slides, pats, cache_dir, force):
        """Look ahead one GPU batch at a time. Publish completed segments immediately."""
        ready = {}
        seen = set()

        def missing():
            for slide in slides:
                for seg in slide.segments:
                    if seg.kind != "text":
                        continue
                    text = apply_pron(seg.text, pats())
                    if text in seen:
                        continue
                    seen.add(text)
                    hit = tts_cached(self, text, cache_dir, force, lookup_only=True)
                    if hit is None:
                        yield slide.index, text
                    else:
                        ready[text] = hit

        for text, parts, sr in self._synthesize_many(missing()):
            ready[text] = tts_cached(self, text, cache_dir, force,
                                     writer=lambda path: self._write_audio(path, parts, sr))
        return ready


def make_backend(args) -> TTSBackend:
    return {"edge": EdgeTTS, "local": LocalVoiceTTS, "openai": OpenAICompatTTS,
            "cmd": CommandTTS, "azure": AzureTTS}[args.tts](args)


_CACHE_LOCKS = [threading.Lock() for _ in range(64)]


def worker_count(backend: str, requested: int) -> int:
    if requested < 1:
        raise ValueError("--tts-workers 必须大于 0")
    if backend == "local":
        return 1
    return min(2, requested) if backend == "edge" else requested


def tts_cached(backend: TTSBackend, text: str, cache_dir: Path, force: bool, *, lookup_only=False, writer=None):
    key = hashlib.sha1(f"{backend.signature}|{text}".encode("utf-8")).hexdigest()[:20]
    audio = cache_dir / f"{key}.{backend.ext}"
    meta = cache_dir / f"{key}.json"
    cache_dir.mkdir(parents=True, exist_ok=True)
    with _CACHE_LOCKS[int(key[:8], 16) % len(_CACHE_LOCKS)]:
        if not force and audio.exists() and audio.stat().st_size and meta.exists():
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
                words = [Word(**w) for w in data["words"]] if data.get("words") is not None else None
                if data["text"] == text:
                    return audio, words, True
            except (ValueError, KeyError, TypeError):
                pass
        if lookup_only:
            return None
        temp = cache_dir / f"{key}.{uuid.uuid4().hex}.{backend.ext}"
        temp_meta = temp.with_suffix(".json")
        try:
            words = writer(temp) if writer is not None else backend.synthesize(text, temp)
            if not temp.exists() or not temp.stat().st_size:
                raise RuntimeError("TTS 返回的音频为空")
            temp_meta.write_text(json.dumps({"text": text, "words": [w.__dict__ for w in words] if words is not None else None}, ensure_ascii=False), encoding="utf-8")
            temp.replace(audio)
            temp_meta.replace(meta)
        finally:
            temp.unlink(missing_ok=True)
            temp_meta.unlink(missing_ok=True)
            temp.with_suffix(".txt").unlink(missing_ok=True)
        return audio, words, False


# ------------------------------------------------------------------ 4. 术语读法、字幕切分与对齐
def split_long(s: str, max_len: float, patterns=None) -> list[str]:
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
        boundary = cut + 1
        protected = [HEX_LITERAL_RE, ACRONYM_RE] + [pattern for pattern, _ in (patterns or [])]
        spans = sorted(token.span() for expression in protected for token in expression.finditer(rest))
        merged = []
        for start, end in spans:
            if merged and start < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
            else:
                merged.append((start, end))
        for start, end in merged:
            if start < boundary < end:
                boundary = start if start else end
                break
        parts.append(rest[:boundary].strip())
        rest = rest[boundary:].strip()
    if rest:
        parts.append(rest)
    return [p for p in parts if p]


def split_cues(text: str, max_len: float, patterns=None) -> list[str]:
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
        cues += split_long(s, max_len, patterns)
    return cues


def align_cues(cues_display: list[str], cues_tts: list[str], words: Optional[list[Word]],
               seg_duration: float, *, spoken_text: Optional[str] = None) -> list[list]:
    """按实际朗读文本的逐词时间对齐字幕；无法映射时按读法字数比例分配。"""
    result: list[list] = []
    if not cues_display or seg_duration <= 0:
        return result
    if words:
        # 字幕切分不再改变朗读文本。忽略排版空白，用连续字符坐标
        # 对齐完整段落、字幕读法和后端返回的词（含 U V M 等拼读词）。
        continuous = spoken_text is not None
        cue_texts = [re.sub(r"\s+", "", text) for text in cues_tts] if continuous else cues_tts
        tts_text = re.sub(r"\s+", "", spoken_text) if continuous else " ".join(cues_tts)
        if continuous and "".join(cue_texts) != tts_text:
            # 跨字幕边界的读法规则可能改写整段，不能套用局部读法的坐标。
            return align_cues(cues_display, cues_tts, None, seg_duration)
        spans, cursor = [], 0
        for w in words:
            word_text = re.sub(r"\s+", "", w.text) if continuous else w.text
            if not word_text:
                continue
            idx = tts_text.find(word_text, cursor)
            if idx < 0:
                continue
            spans.append((idx, idx + len(word_text), w.start, w.end))
            cursor = idx + len(word_text)
        pos, prev_end = 0, 0.0
        for cd, ct in zip(cues_display, cue_texts):
            a, b = pos, pos + len(ct)
            pos = b if continuous else b + 1
            hit = [s for s in spans if s[0] < b and s[1] > a]
            if hit and continuous:
                # 同一个中文词可能跨越字幕边界，按词内字符位置插值；
                # 直接复用整个词的 start 会造成重叠并误触发整段等分。
                start = min(ts + (max(a, left) - left) / (right - left) * (te - ts)
                            for left, right, ts, te in hit)
                end = max(ts + (min(b, right) - left) / (right - left) * (te - ts)
                          for left, right, ts, te in hit)
            elif hit:
                start, end = min(s[2] for s in hit), max(s[3] for s in hit)
            elif continuous:
                return align_cues(cues_display, cues_tts, None, seg_duration)
            else:
                start, end = prev_end, prev_end + max(0.4, display_len(cd) * 0.22)
            result.append([start, end, cd])
            prev_end = end
    else:
        total = max(seg_duration - min(0.15, seg_duration * 0.1), seg_duration * 0.9)
        weights = [max(display_len(c), 1.0) for c in cues_tts]
        wsum = sum(weights)
        t = min(0.1, seg_duration * 0.05)
        for cd, w in zip(cues_display, weights):
            d = total * w / wsum
            result.append([t, t + d, cd])
            t += d
    # 边界异常或短音频时按比例回退，始终保证字幕在片段范围内。
    invalid_bounds = any(c[0] >= seg_duration for c in result) or any(result[i][0] >= result[i + 1][0] for i in range(len(result) - 1))
    if spoken_text is not None and (invalid_bounds or any(
            not math.isfinite(c[0]) or not math.isfinite(c[1]) or c[0] < 0 or c[1] <= c[0] for c in result)):
        return align_cues(cues_display, cues_tts, None, seg_duration)
    if invalid_bounds:
        result = [[seg_duration * i / len(cues_display), seg_duration * (i + 1) / len(cues_display), text]
                  for i, text in enumerate(cues_display)]
    for i, cue in enumerate(result):
        cue[0] = max(0, min(seg_duration, cue[0]))
        has_next = i + 1 < len(result)
        limit = min(seg_duration, result[i + 1][0]) if has_next else seg_duration
        cue[1] = min(limit, max(cue[1] + 0.15, cue[0] + min(0.25, (limit - cue[0]) / 2)))
    return result


# ------------------------------------------------------------------ 5. 每页音频
def write_silence(path: Path, seconds: float, verbose: bool) -> None:
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{seconds:.3f}", "-c:a", "pcm_s16le", path], verbose=verbose)


def to_wav(src: Path, dst: Path, verbose: bool, speech_speed: float = 1.0) -> float:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", src]
    if speech_speed != 1.0:
        # Change tempo without changing pitch; leave the cached TTS source intact.
        cmd += ["-af", f"atempo={speech_speed:g}"]
    cmd += ["-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", dst]
    run(cmd, verbose=verbose)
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


def build_slide_audio(slide: SlideScript, backend: TTSBackend, args, build: Path, pats: list, prepared=None):
    """返回 (wav_path, duration, cues, step_durs)；cues 的时间相对本页起点，step_durs 长度 == slide.steps。"""
    audio_dir = build / "audio"
    cache_dir = build / "tts_cache"
    audio_dir.mkdir(exist_ok=True)
    cache_dir.mkdir(exist_ok=True)
    wav = audio_dir / f"slide_{slide.index:03d}.wav"

    if not slide.has_speech:
        per_step = [0.0] * slide.steps
        step = 0
        for seg in slide.segments:
            if seg.kind == "next":
                step += 1
            elif seg.kind == "pause":
                per_step[step] += seg.pause
        if slide.steps > 1:
            per_step = [max(d, args.step_min_dur) for d in per_step]
        dur = max(slide.fixed_dur or args.silent_dur, sum(per_step))
        per_step[-1] += dur - sum(per_step)
        dur = math.ceil((dur - 1e-8) * args.fps) / args.fps
        per_step[-1] += dur - sum(per_step)
        write_silence(wav, dur, args.verbose)
        return wav, dur, [], per_step

    # 1) 先把每个文本段配成音频，拿到时长和字幕
    seg_wavs: dict[int, Path] = {}
    seg_durs: dict[int, float] = {}
    seg_cues: dict[int, list] = {}
    for si, seg in enumerate(slide.segments):
        if seg.kind != "text":
            continue
        active_patterns = pats() if callable(pats) else pats
        cues_display = split_cues(seg.text, args.sub_max_len, active_patterns)
        cues_tts = [apply_pron(c, active_patterns) for c in cues_display]
        # Subtitle width is a visual constraint, never a speech boundary.
        # Joining wrapped cues inserted spaces inside words (e.g. 一路经 过)
        # and made both pronunciation and audio cache identity depend on width.
        spoken_text = apply_pron(seg.text, active_patterns)
        tts_text = pron_ssml(seg.text, active_patterns) if isinstance(backend, AzureTTS) else spoken_text
        try:
            # A pronunciation change after batching must still use the new spoken text.
            if prepared is not None and tts_text in prepared:
                audio, words, cached = prepared[tts_text]
            else:
                audio, words, cached = tts_cached(backend, tts_text, cache_dir, args.force)
        except Exception as e:
            raise RuntimeError(f"第 {slide.index} 页 TTS 失败: {e}") from e
        p = audio_dir / f"slide_{slide.index:03d}_{si:02d}.wav"
        dur = to_wav(audio, p, args.verbose, speech_speed=args.speech_speed)
        if words and args.speech_speed != 1.0:
            words = [Word(w.start / args.speech_speed, w.end / args.speech_speed, w.text) for w in words]
        seg_wavs[si], seg_durs[si] = p, dur
        seg_cues[si] = align_cues(cues_display, cues_tts, words, dur, spoken_text=spoken_text)
        log(f"  第 {slide.index} 页 段 {si}: {dur:5.1f}s {'(缓存)' if cached else ''} {seg.text[:28]!r}")

    # 2) 排序列、算每步时长
    parts, step_durs, lead_out = plan_steps(slide.segments, seg_durs, args.lead_in, args.lead_out,
                                            args.step_min_dur, slide.fixed_dur)
    frame_pad = math.ceil((sum(step_durs) - 1e-8) * args.fps) / args.fps - sum(step_durs)
    lead_out += frame_pad
    step_durs[-1] += frame_pad
    inputs: list[Path] = []
    cues: list[list] = []
    offset = args.lead_in
    for pi, (kind, ref, dur, _) in enumerate(parts):
        if kind == "silence":
            if dur <= 0:
                continue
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
    step_durs[-1] = total - sum(step_durs[:-1])
    return wav, total, cues, step_durs


# ------------------------------------------------------------------ 6. 合成
def default_sub_font() -> str:
    return {"Windows": "Microsoft YaHei", "Darwin": "PingFang SC"}.get(platform.system(), "Noto Sans CJK SC")


def write_srt(cues: list[list], path: Path) -> None:
    lines = []
    for i, (s, e, t) in enumerate(cues, 1):
        lines += [str(i), f"{fmt_srt_time(s)} --> {fmt_srt_time(e)}", t.replace("\n", " "), ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def publish_file(source: Path, target: Path) -> None:
    """跨盘构建也先复制到输出所在目录，再原子替换旧文件。"""
    temp = target.with_name(f".{target.stem}.{uuid.uuid4().hex}.tmp{target.suffix}")
    try:
        shutil.copyfile(source, temp)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def layout_filter(args) -> str:
    w, h = args.size
    if args.preset_vertical:
        slide_h = int(h * 0.42) // 2 * 2
        return (f"scale={w}:{slide_h}:force_original_aspect_ratio=decrease,"
                f"pad={w}:{h}:(ow-iw)/2:{round(h * 0.06)}:color=black")
    return f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black"


def normalize_video_images(timeline: list[dict], build: Path, args) -> dict[str, str]:
    """Give the concat decoder one pixel format and canvas for its whole run.

    PowerPoint can emit RGB and paletted PNGs in the same deck. FFmpeg resets
    its fps/subtitle filters when the decoded format or dimensions change,
    silently losing earlier held frames. Normalize losslessly to RGB PNG in a
    separate directory; keep the source renders and timeline references intact.
    """
    from PIL import Image, ImageOps
    sources = list(dict.fromkeys(step["image"] for entry in timeline for step in entry["steps"]))
    sizes = []
    for source in sources:
        with Image.open(build / source) as image:
            sizes.append(image.size)
    if not sizes:
        raise ValueError("视频时间轴没有页面图片")
    canvas = sizes[0]
    if any(size != canvas for size in sizes):
        w, h = args.size
        canvas = (w, int(h * .42) // 2 * 2 if args.preset_vertical else h)
    directory = build / "video_frames"
    directory.mkdir(parents=True, exist_ok=True)
    normalized = {}
    for index, source in enumerate(sources, 1):
        with Image.open(build / source) as original:
            if original.mode == "RGBA" or "transparency" in original.info or original.mode == "LA":
                rgba = original.convert("RGBA")
                image = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
                image.alpha_composite(rgba)
                image = image.convert("RGB")
            else:
                image = original.convert("RGB")
            if image.size != canvas:
                image = ImageOps.contain(image, canvas, Image.Resampling.LANCZOS)
                frame = Image.new("RGB", canvas, "black")
                y = 0 if args.preset_vertical else (canvas[1] - image.height) // 2
                frame.paste(image, ((canvas[0] - image.width) // 2, y))
                image = frame
            path = directory / f"frame-{index:05d}.png"
            image.save(path, format="PNG")
        normalized[source] = path.relative_to(build).as_posix()
    return normalized


def verify_video_timing(video: Path, duration: float, fps: int) -> None:
    """Check the video stream itself; audio can hide a truncated video track."""
    report = json.loads(run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                             "-show_entries", "stream=start_time,duration,nb_frames", "-of", "json", video]))
    streams = report.get("streams", [])
    if not streams:
        raise RuntimeError("成片校验失败：没有视频轨")
    stream = streams[0]
    try:
        start = float(stream["start_time"])
        actual = float(stream["duration"])
        frames = int(stream["nb_frames"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("成片校验失败：无法确认视频轨的起点、时长或帧数") from exc
    expected = round(duration * fps)
    if (not math.isfinite(start) or not math.isfinite(actual) or
            abs(start) > .5 / fps or abs(actual - duration) > 1 / fps + .001 or abs(frames - expected) > 1):
        raise RuntimeError(f"成片视频轨不完整：起点 {start:.3f}s，时长 {actual:.3f}s/{duration:.3f}s，"
                           f"帧数 {frames}/{expected}；请检查页面图片及 FFmpeg 编码日志")


def compose(timeline: list[dict], build: Path, out_mp4: Path, args) -> EncoderChoice:
    w, h = args.size
    total = sum(t["duration"] for t in timeline)
    image_paths = normalize_video_images(timeline, build, args)
    # 图片时间轴（concat demuxer），路径相对 build 目录，避免转义问题；每页按步展开
    vl = ["ffconcat version 1.0"]
    for t in timeline:
        for st in t["steps"]:
            vl += [f"file '{image_paths[st['image']]}'", f"option framerate {args.fps}", f"duration {st['duration']:.9f}"]
    vl += [f"file '{image_paths[timeline[-1]['steps'][-1]['image']]}'", f"option framerate {args.fps}"]  # concat demuxer 需要重复最后一帧
    (build / "video_list.txt").write_text("\n".join(vl) + "\n", encoding="utf-8")
    al = ["ffconcat version 1.0"] + [f"file '{t['audio']}'" for t in timeline]
    (build / "audio_list.txt").write_text("\n".join(al) + "\n", encoding="utf-8")

    log("拼接音轨 ...")
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", "audio_list.txt", "-c:a", "pcm_s16le", "full_audio.wav"], cwd=build, verbose=args.verbose)

    vf = "[0:v]" + layout_filter(args) + f",setsar=1,fps={args.fps},format=yuv420p"
    if args.subtitles:
        margin = round(288 * 0.42) if args.preset_vertical else args.sub_margin
        style = (f"FontName={args.sub_font},FontSize={args.sub_size},PrimaryColour=&H00FFFFFF,"
                 f"OutlineColour=&H00000000,BorderStyle=1,Outline=1.5,Shadow=0,MarginV={margin},Alignment=2")
        vf += f",subtitles=subs.srt:force_style='{style}'"
    vf += "[v]"

    if args.bgm:
        fade_st = max(total - 3.0, 0.0)
        af = (f";[1:a]aformat=sample_rates=48000:channel_layouts=stereo[voice];"
              f"[2:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={args.bgm_volume},"
              f"afade=t=in:st=0:d=1.5,afade=t=out:st={fade_st:.2f}:d=3[bgm];"
              f"[voice][bgm]amix=inputs=2:duration=first:dropout_transition=3:normalize=0[a]")
        amap = "[a]"
    else:
        af, amap = "", "1:a"
    def command(choice):
        cmd = [choice.ffmpeg, "-y", "-hide_banner", "-loglevel", "info" if args.verbose else "error", "-stats",
               *choice.global_args(), *choice.input_args(), "-f", "concat", "-safe", "0", "-i", "video_list.txt",
               *choice.input_args(), "-i", "full_audio.wav"]
        if args.bgm:
            cmd += [*choice.input_args(), "-stream_loop", "-1", "-i", str(Path(args.bgm).resolve())]
        return cmd + ["-filter_complex", vf + af, "-map", "[v]", "-map", amap,
                      *choice.video_args(still_image=True), "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
                      "-t", f"{total:.6f}", str(out_mp4.resolve())]
    def checked_runner(cmd, **kwargs):
        run(cmd, **kwargs)
        verify_video_timing(out_mp4, total, args.fps)
    log("编码视频 ...")
    # Static PPTs use the measured high-throughput GPU default; CPU fallback
    # retains medium. Explicit p1–p7 and other named presets remain unchanged.
    return run_video_encode(command, runner=checked_runner, mode=args.video_encoder, crf=args.crf, preset=args.preset,
        cpu_threads=args.cpu_threads, size=args.size, progress=log,
        gpu_preset="p1" if args.preset == "medium" else None,
        runner_kwargs={"cwd": build, "verbose": args.verbose, "live": True})


def shift_timeline(timeline: list[dict], offset: float) -> list[dict]:
    result = copy.deepcopy(timeline)
    for entry in result:
        entry["start"] = round(entry["start"] + offset, 6)
        for step in entry.get("steps", []):
            step["start"] = round(step["start"] + offset, 6)
        for cue in entry.get("cues", []):
            cue[0], cue[1] = round(cue[0] + offset, 6), round(cue[1] + offset, 6)
    return result


def normalize_media(source: Path, kind: str, build: Path, args) -> tuple[Path, dict]:
    """把片头片尾统一到成片尺寸/帧率/声道，无音轨时补静音。"""
    media = build / "media"
    media.mkdir(exist_ok=True)
    info = json.loads(run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", source]))
    videos = [s for s in info["streams"] if s["codec_type"] == "video"]
    if not videos:
        raise ValueError(f"{kind} 没有视频流: {source}")
    duration = float(videos[0].get("duration") or info["format"]["duration"])
    duration = math.ceil(duration * args.fps - 1e-7) / args.fps
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError(f"{kind} 时长无效")
    has_audio = any(s["codec_type"] == "audio" for s in info["streams"])
    dest, wav, image = media / f"{kind}.mp4", media / f"{kind}.wav", media / f"{kind}.png"
    w, h = args.size
    vf = (f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,"
          f"setsar=1,fps={args.fps},format=yuv420p,tpad=stop_mode=clone:stop_duration={duration},trim=duration={duration},setpts=PTS-STARTPTS")
    def command(choice):
        cmd = [choice.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", *choice.global_args(), *choice.input_args(), "-i", source]
        if not has_audio:
            cmd += [*choice.input_args(), "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
        return cmd + ["-map", "0:v:0", "-map", "0:a:0" if has_audio else "1:a:0", "-vf", vf,
                      "-af", f"aresample=48000,aformat=channel_layouts=stereo,apad,atrim=duration={duration},asetpts=PTS-STARTPTS",
                      *choice.video_args(), "-c:a", "aac", "-b:a", "160k", "-t", f"{duration:.6f}", dest]
    def checked_runner(cmd, **kwargs):
        run(cmd, **kwargs)
        verify_video_timing(dest, duration, args.fps)
    choice = run_video_encode(command, runner=checked_runner, mode=args.video_encoder, crf=args.crf, preset=args.preset,
        cpu_threads=args.cpu_threads, size=args.size, progress=log, runner_kwargs={"verbose": args.verbose})
    run([choice.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", *choice.global_args(), *choice.input_args(), "-i", dest, "-vn", "-af",
         f"apad,atrim=duration={duration}", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", wav], verbose=args.verbose)
    run([choice.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", *choice.global_args(), *choice.input_args(), "-i", dest, "-frames:v", "1", "-update", "1", image], verbose=args.verbose)
    rel_image = image.relative_to(build).as_posix()
    entry = {"kind": kind, "slide": 0 if kind == "intro" else -1, "title": "片头" if kind == "intro" else "片尾",
             "start": 0.0, "duration": duration, "avatar": "off", "has_speech": False,
             "audio": wav.relative_to(build).as_posix(), "image": rel_image, "cues": [], "step_source": "",
             "steps": [{"step": 0, "image": rel_image, "start": 0.0, "duration": duration}]}
    return dest, entry


def join_clips(clips: list[Path], output: Path, total: float, args, durations=None) -> EncoderChoice:
    durations = durations or [probe_duration(clip) for clip in clips]
    filters = []
    for i, duration in enumerate(durations):
        filters += [f"[{i}:v:0]trim=duration={duration:.6f},setpts=PTS-STARTPTS[v{i}]",
                    f"[{i}:a:0]apad,atrim=duration={duration:.6f},asetpts=PTS-STARTPTS[a{i}]"]
    filters.append("".join(f"[v{i}][a{i}]" for i in range(len(clips))) + f"concat=n={len(clips)}:v=1:a=1[v][a]")
    fc = ";".join(filters)
    def command(choice):
        cmd = [choice.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", *choice.global_args()]
        for clip in clips:
            cmd += [*choice.input_args(), "-i", clip]
        return cmd + ["-filter_complex", fc, "-map", "[v]", "-map", "[a]", *choice.video_args(),
                      "-c:a", "aac", "-b:a", "160k", "-r", str(args.fps), "-t", f"{total:.6f}", "-movflags", "+faststart", output]
    def checked_runner(cmd, **kwargs):
        run(cmd, **kwargs)
        verify_video_timing(output, total, args.fps)
    return run_video_encode(command, runner=checked_runner, mode=args.video_encoder, crf=args.crf, preset=args.preset,
        cpu_threads=args.cpu_threads, size=args.size, progress=log, runner_kwargs={"verbose": args.verbose})


def export_chapters(timeline: list[dict], build: Path, output: Path, args) -> dict:
    chapters = [{"start": e["start"], "end": round(e["start"] + e["duration"], 6),
                 "title": e.get("title") or f'第 {e["slide"]} 页', "slide": e.get("slide")}
                for e in timeline]
    text_path = output.with_suffix(".chapters.txt")
    chapter_json = build / "chapters.json"
    text_path.write_text("\n".join(f'{fmt_srt_time(c["start"]).split(",")[0]} {c["title"].replace(chr(10), " ")}' for c in chapters) + "\n", encoding="utf-8")
    chapter_json.write_text(json.dumps(chapters, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [";FFMETADATA1"]
    for c in chapters:
        title = re.sub(r"([\\=;#])", r"\\\1", c["title"].replace("\n", " "))
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f'START={round(c["start"] * 1000)}',
                  f'END={round(c["end"] * 1000)}', f"title={title}"]
    metadata = build / "chapters.ffmetadata"
    metadata.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tagged = build / f"chapters-{uuid.uuid4().hex}.mp4"
    try:
        run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", output, "-i", metadata,
             "-map", "0", "-map_metadata", "1", "-map_chapters", "1", "-c", "copy", "-movflags", "+faststart", tagged], verbose=args.verbose)
        publish_file(tagged, output)
    finally:
        tagged.unlink(missing_ok=True)
    covers_dir = build / "covers"
    covers_dir.mkdir(exist_ok=True)
    covers = []
    for entry in timeline:
        if entry.get("kind") != "slide":
            continue
        step = entry["steps"][-1]
        at = step["start"] + step["duration"] / 2
        image = covers_dir / f'slide_{entry["slide"]:03d}.png'
        run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{at:.6f}", "-i", output,
             "-frames:v", "1", "-update", "1", image], verbose=args.verbose)
        covers.append({"slide": entry["slide"], "title": entry["title"], "time": round(at, 6),
                       "image": image.relative_to(build).as_posix()})
    covers_path = build / "covers.json"
    covers_path.write_text(json.dumps(covers, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"chapters": str(text_path), "chapters_json": str(chapter_json), "covers": str(covers_path)}


# ------------------------------------------------------------------ 报告
def estimate_seconds(slide: SlideScript, args, patterns=None) -> float:
    if slide.skip:
        return 0.0
    if not slide.has_speech:
        return slide.fixed_dur or args.silent_dur
    active_patterns = patterns() if callable(patterns) else patterns
    speech = sum(display_len(apply_pron(s.text, active_patterns) if active_patterns is not None else s.text) / 4.0 / args.speech_speed
                 if s.kind == "text" else s.pause for s in slide.segments)
    return max(args.lead_in + speech + args.lead_out, slide.fixed_dur or 0)


STEP_SOURCE_LABEL = {"anim": "按动画", "tags": "按 [step=] 标记", "paras": "按段落", "none": "无可分步内容", "": ""}


def write_review(slides: list[SlideScript], path: Path, args, patterns=None) -> float:
    lines = ["# 口播稿校对表", ""]
    if patterns is not None:
        lines += ["", f"全局配音规则：`{DEFAULT_RULES_PATH}`。下方读法为预览，每个口播段配音前会重新读取规则。", ""]
    lines += ["| 页 | 状态 | 字数 | 预估秒 | 备注开头 |", "|---|---|---|---|---|"]
    total = 0.0
    for s in slides:
        est = estimate_seconds(s, args, patterns)
        total += est
        state = "跳过" if s.skip else ("隐藏" if s.hidden else ("无口播" if not s.has_speech else "口播"))
        if not s.skip and s.steps > 1:
            state += f" · {s.steps} 步" + (f"({STEP_SOURCE_LABEL.get(s.step_source, '')})" if s.step_source else "")
        head = s.display_text.replace("\n", " ")[:30]
        lines.append(f"| {s.index} | {state} | {int(display_len(s.display_text))} | {est:.0f} | {head} |")
    lines += ["", f"预估总时长约 {total / 60:.1f} 分钟（按每秒 4 个汉字、{args.speech_speed:g} 倍语速估算）", ""]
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
                if patterns is not None:
                    spoken = apply_pron(seg.text, patterns() if callable(patterns) else patterns)
                    if spoken != seg.text:
                        lines += ["配音读法预览：", spoken, ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return total


# ------------------------------------------------------------------ 主流程
def parse_size(s: str):
    m = re.fullmatch(r"(\d+)x(\d+)", s)
    if not m:
        raise argparse.ArgumentTypeError("尺寸格式应为 1920x1080")
    size = int(m.group(1)), int(m.group(2))
    if any(v < 2 or v % 2 for v in size):
        raise argparse.ArgumentTypeError("尺寸必须为大于 0 的偶数")
    return size


def build_parser() -> argparse.ArgumentParser:
    from authoring.model_options import add_model_arguments, parse_notes_words
    p = argparse.ArgumentParser(description="PPT 备注 → TTS 配音 → FFmpeg 合成讲解视频",
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("pptx", nargs="?", help="输入 .pptx")
    p.add_argument("--version", action="version", version=f"ppt2video {__version__}")
    p.add_argument("-o", "--output", help="输出 mp4，默认与 pptx 同名")
    p.add_argument("--build", help="中间文件目录，默认 <pptx>_build；TTS 缓存也放这里")
    p.add_argument("--stage", choices=("video", "avatar"), default="video",
                   help="video 生成配音视频；avatar 继续用每页配音生成 MuseTalk 对口型数字人")
    p.add_argument("--avatar-ref", help="avatar 阶段的人物参考照片/视频；只校对时不需要")
    p.add_argument("--avatar-output", help="数字人成片 MP4，默认 <基础视频>_avatar.mp4")
    p.add_argument("--avatar-pos", type=parse_position, default="br", help="九宫格位置或横纵百分比，例如 75,20")
    p.add_argument("--avatar-shape", choices=("circle", "rounded", "rect"), default="circle")
    p.add_argument("--avatar-size", default="0.22", help="小窗尺寸：宽度比例 0.22、比例对 0.3x0.17，或像素 420x236")
    p.add_argument("--notes-mode", choices=("enhance", "missing", "keep"), default="keep",
                   help="enhance 用模型生成/完善讲稿；missing 仅补空白；keep 保留已有 Notes（CLI默认）")
    p.add_argument("--notes-words", type=parse_notes_words, default=None,
                   help="模型讲稿目标字数，auto 按页面内容自适应（默认）")
    p.add_argument("--notes-requirements", default="", help="模型讲稿的补充要求")
    p.add_argument("--notes-audience", default="", help="讲稿目标听众")
    add_model_arguments(p)
    p.add_argument("--render", choices=["soffice", "powerpoint"], default="soffice", help="页面渲染方式")
    p.add_argument("--size", type=parse_size, default=(1920, 1080), help="输出分辨率，默认 1920x1080")
    p.add_argument("--preset-vertical", action="store_true", help="1080x1920 竖屏：幻灯片居上，字幕居中，下方留白")
    p.add_argument("--intro", help="片头视频，自动统一尺寸/帧率并补齐音轨")
    p.add_argument("--outro", help="片尾视频")
    p.add_argument("--fps", type=int, default=25)
    p.add_argument("--crf", type=int, default=20)
    p.add_argument("--preset", default="medium")
    p.add_argument("--video-encoder", choices=("auto", "nvenc", "cpu"), default="auto",
                   help="auto 实测 NVENC 并优先 GPU，失败回退 CPU；nvenc 强制 GPU；cpu 仅 CPU")
    p.add_argument("--cpu-threads", type=int, default=4, help="CPU 编解码/滤镜线程上限，1–32，默认 4")
    # TTS
    p.add_argument("--tts", choices=TTS_BACKENDS, default="edge", help="local 使用项目中的 My-AI-Voice.MP3")
    p.add_argument("--tts-workers", type=int, default=1, help="并行配音页数；edge 最多 2 页，local 自动跨页合批")
    p.add_argument("--azure-key", help="Azure Speech 密钥，建议环境变量 AZURE_SPEECH_KEY")
    p.add_argument("--azure-region", help="Azure Speech 区域，缺省读 AZURE_SPEECH_REGION")
    p.add_argument("--azure-endpoint", help="Azure 完整 TTS REST endpoint，可用于主权云")
    p.add_argument("--voice", default="zh-CN-YunxiNeural",
                   help="edge 常用: zh-CN-YunxiNeural / zh-CN-YunjianNeural / zh-CN-XiaoxiaoNeural / zh-CN-YunyangNeural")
    p.add_argument("--rate", default="+0%", help="语速，如 +10%% 或 -5%%")
    p.add_argument("--speech-speed", type=float, choices=(1.0, 1.1), default=1.0,
                   help="配音播放语速：1.0 标准，1.1 快速；保留音高，字幕与页面同步")
    p.add_argument("--pitch", default="+0Hz")
    p.add_argument("--volume", default="+0%")
    p.add_argument("--tts-url", default="https://api.openai.com/v1", help="openai 后端的 base url")
    p.add_argument("--tts-model", default="tts-1")
    p.add_argument("--tts-key", help="API key，缺省读 TTS_API_KEY / OPENAI_API_KEY")
    p.add_argument("--tts-cmd", help="cmd 后端模板或 @UTF8文件，占位符 {text} {text_file} {out} {voice}")
    p.add_argument("--tts-ext", default="mp3", help="cmd 后端输出音频扩展名，如 wav / aiff")
    p.add_argument("--pron-map", help="术语读法 JSON，如 {\"PCIe\": \"P C I E\"}")
    p.add_argument("--no-default-pron", action="store_true", help="关闭全局通用读法与内置术语；本次 --pron-map 仍有效")
    # 节奏
    p.add_argument("--lead-in", type=float, default=0.5, help="每页开口前留白秒数")
    p.add_argument("--lead-out", type=float, default=0.8, help="每页说完后留白秒数")
    p.add_argument("--silent-dur", type=float, default=4.0, help="无备注页默认停留秒数")
    p.add_argument("--step-min-dur", type=float, default=1.0, help="[next] 分步中没有口播的步至少停留秒数")
    p.add_argument("--ignore-next", action="store_true", help="忽略备注里的 [next]，整页一次显示（快速预览用）")
    # 字幕 / 音乐
    p.add_argument("--subtitles", action="store_true", help="把字幕烧进视频（srt 文件总会生成）")
    p.add_argument("--sub-max-len", type=float, default=None, help="单条字幕最大长度（汉字计 1，半角计 0.5）；横屏 22，竖屏 14")
    p.add_argument("--sub-font", default=default_sub_font())
    p.add_argument("--sub-size", type=int, default=None, help="字幕字号；横屏 16，竖屏 10")
    p.add_argument("--sub-margin", type=int, default=40)
    p.add_argument("--bgm", help="背景音乐文件，自动循环")
    p.add_argument("--bgm-volume", type=float, default=0.12)
    # 其他
    p.add_argument("--max-slides", type=int, help="只处理前 N 页（调试用）")
    p.add_argument("--include-hidden", action="store_true", help="隐藏页也进视频（LibreOffice 渲染时通常拿不到）")
    p.add_argument("--dry-run", action="store_true", help="只解析备注并生成校对表")
    p.add_argument("--force", action="store_true", help="忽略配音与数字人片段缓存，全部重新生成")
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


def pipeline_args(config=None, **overrides):
    """构造可用于 CLI / GUI / any2video 的完整参数，不访问网络或写文件。"""
    parser = build_parser()
    args = parser.parse_args([])
    if config is not None and not isinstance(config, (dict, argparse.Namespace)):
        raise ValueError("流水线配置必须是 dict 或 argparse.Namespace")
    values = dict(vars(config)) if isinstance(config, argparse.Namespace) else dict(config or {})
    values.update(overrides)
    if any(not isinstance(key, str) for key in values):
        raise ValueError("流水线配置键必须是字符串")
    unknown = set(values) - set(vars(args))
    if unknown:
        raise ValueError(f"未知流水线参数: {', '.join(sorted(unknown))}")
    actions = {action.dest: action for action in parser._actions}
    path_fields = {"pptx", "output", "build", "intro", "outro", "bgm", "pron_map", "model_config", "avatar_ref", "avatar_output"}
    for key, value in list(values.items()):
        action = actions[key]
        if value is None and action.default is None:
            continue
        if key in path_fields and isinstance(value, os.PathLike):
            value = values[key] = os.fspath(value)
        if key == "avatar_size" and type(value) in (int, float):
            value = values[key] = str(value)
        if isinstance(action.default, bool) or isinstance(action, argparse.BooleanOptionalAction):
            valid = type(value) is bool
        elif key == "notes_words":
            valid = type(value) is int and 60 <= value <= 3000
        elif action.type is int:
            valid = type(value) is int
        elif action.type is float:
            valid = type(value) in (int, float)
        elif key == "size":
            valid = isinstance(value, str) or (isinstance(value, (list, tuple)) and len(value) == 2
                                               and all(type(part) is int for part in value))
        else:
            valid = isinstance(value, str)
        if not valid:
            raise ValueError(f"配置项 {key} 类型错误；请使用对应的字符串、数值或布尔值")
        if action.choices is not None and value not in action.choices:
            raise ValueError(f"配置项 {key} 必须是: {', '.join(map(str, action.choices))}")
    vars(args).update(values)
    args.avatar_pos = parse_position(args.avatar_pos)
    try:
        if isinstance(args.size, str):
            args.size = parse_size(args.size)
        args.size = parse_size("x".join(str(v) for v in args.size))
    except argparse.ArgumentTypeError as exc:
        raise ValueError(str(exc)) from exc
    if args.preset_vertical:
        args.size = (1080, 1920)
    if args.sub_size is None:
        args.sub_size = 10 if args.preset_vertical else 16
    if args.sub_max_len is None:
        args.sub_max_len = 14 if args.preset_vertical else 22
    for field_name in ("lead_in", "lead_out", "bgm_volume"):
        value = getattr(args, field_name)
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"{field_name} 必须是非负有限数")
    for field_name in ("fps", "silent_dur", "step_min_dur", "sub_max_len", "sub_size", "tts_workers"):
        value = getattr(args, field_name)
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{field_name} 必须大于 0")
    if not 0 <= args.crf <= 51:
        raise ValueError("--crf 应在 0..51 之间")
    if args.max_slides is not None and args.max_slides < 1:
        raise ValueError("--max-slides 必须大于 0")
    if not re.fullmatch(r"[A-Za-z0-9]+", args.tts_ext):
        raise ValueError("--tts-ext 只能包含字母和数字")
    if any(c in args.sub_font for c in "'[],:;\\"):
        raise ValueError("字幕字体名称含有不支持的滤镜特殊字符")
    if args.render not in ("soffice", "powerpoint") or args.tts not in TTS_BACKENDS:
        raise ValueError("不支持的 render 或 tts 后端")
    if args.tts == "edge" and args.voice in (LOCAL_VOICE.name, str(LOCAL_VOICE)):
        args.tts = "local"
    if args.tts == "local":
        if args.voice not in (parser.get_default("voice"), LOCAL_VOICE.name, str(LOCAL_VOICE)):
            raise ValueError(f"local 配音使用项目中的 {LOCAL_VOICE.name}")
        args.voice = LOCAL_VOICE.name
    validate_encoder_options(args.video_encoder, crf=args.crf, preset=args.preset, cpu_threads=args.cpu_threads)
    return args


def _prepare_avatar_stage(args, video: Path, build: Path, inputs: list[Path]) -> Optional[Path]:
    """Validate the optional downstream stage before model/TTS work starts."""
    if args.stage != "avatar" or args.dry_run:
        return None
    if not args.avatar_ref:
        raise ValueError("对口型数字人阶段需要 --avatar-ref 人物参考照片或视频")
    reference = Path(args.avatar_ref).expanduser().resolve()
    if not reference.is_file():
        raise ValueError(f"数字人参考素材不存在: {reference}")
    if reference.suffix.lower() not in {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".avi", ".mp4", ".mov", ".flv", ".mkv"}:
        raise ValueError("MuseTalk 参考素材需要 JPG、PNG 等照片或 MP4、MOV 等支持的视频")
    args.avatar_ref = str(reference)
    inputs.append(reference)
    output = Path(args.avatar_output).expanduser().resolve() if args.avatar_output else video.with_name(video.stem + "_avatar.mp4")
    if output.suffix.lower() != ".mp4":
        raise ValueError("数字人输出必须是 .mp4 文件")
    protected = inputs + [video, video.with_suffix(".srt")]
    if any(output == source or (output.exists() and source.exists() and output.samefile(source)) for source in protected):
        raise ValueError("数字人输出不能覆盖基础视频、输入文件、参考素材或模型配置")
    if output.is_relative_to(build):
        raise ValueError("数字人成片请放在构建目录外，避免覆盖音频和片段缓存")
    if args.fps > 120:
        raise ValueError("数字人阶段帧率不能超过 120 fps")
    import avatar_pip
    defaults = avatar_pip.build_parser().parse_args([str(video)])
    try:
        w, h = avatar_pip.parse_size(args.avatar_size, *args.size, args.avatar_shape)
    except (ValueError, TypeError) as error:
        raise ValueError(f"--avatar-size 无效: {error}") from None
    margin = avatar_pip.default_margin(args.avatar_pos, args.size[0])
    if w + 2 * margin > args.size[0] or h + 2 * margin > args.size[1]:
        raise ValueError("数字人小窗尺寸加边距超出画面，请减小 --avatar-size")
    if min(w, h) <= 2 * defaults.border:
        raise ValueError("数字人小窗过小，无法容纳描边，请增大 --avatar-size")
    return output


def _write_pipeline_result(build: Path, result: dict) -> None:
    temporary = build / f".result-{uuid.uuid4().hex}.json"
    try:
        temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(build / "result.json")
    finally:
        temporary.unlink(missing_ok=True)


def _run_avatar_stage(args, video: Path, build: Path, output: Path, duration: float, log_path: Path, secrets=()) -> None:
    # Delayed leaf-stage imports: workflow itself imports ppt2video. Reuse its
    # established console-Python / explicit-stdio bridge after both are loaded.
    from authoring.workflow import _avatar_argv, _run_avatar_process
    options = {"driver": "musetalk", "ref": args.avatar_ref, "output": str(output),
               "pos": args.avatar_pos, "shape": args.avatar_shape, "size": args.avatar_size,
               "fps": args.fps, "crf": args.crf, "preset": args.preset,
               "video_encoder": args.video_encoder, "cpu_threads": args.cpu_threads,
               "force": args.force, "verbose": args.verbose}
    before = None
    if output.is_file():
        stat = output.stat()
        before = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    _run_avatar_process(_avatar_argv(video, build, options), log_path, progress=log, secrets=secrets)
    if not output.is_file():
        raise RuntimeError("数字人子任务没有生成成片")
    stat = output.stat()
    if before == (stat.st_mtime_ns, stat.st_size, stat.st_ino):
        raise RuntimeError("数字人子任务未更新成片，不能把旧视频标记为本次成功")
    verify_video_timing(output, duration, args.fps)


def run_pipeline(config=None, **overrides) -> dict:
    """运行完整流水线。config 为 dict/Namespace，字段同 CLI；返回产物路径和时长。

    失败抛出异常，不退出调用程序。PowerPoint COM 应在调用线程上初始化；
    GUI 建议以独立子进程调用 CLI。不会保存 API 密钥。
    """
    args = pipeline_args(config, **overrides)
    if not args.pptx:
        die("请指定输入 .pptx（或使用 --list-voices）")

    pptx = Path(args.pptx).expanduser().resolve()
    if not pptx.is_file():
        die(f"文件不存在: {pptx}")
    if pptx.suffix.lower() != ".pptx":
        raise ValueError("输入必须是 .pptx 文件")
    out_mp4 = Path(args.output).expanduser().resolve() if args.output else pptx.with_suffix(".mp4")
    source_pptx = pptx
    build = Path(args.build).expanduser().resolve() if args.build else pptx.with_name(pptx.stem + "_build")
    if out_mp4.suffix.lower() != ".mp4":
        raise ValueError("输出必须是 .mp4 文件")
    inputs = [pptx]
    if args.tts == "local" and not args.dry_run:
        if not LOCAL_VOICE.is_file():
            raise ValueError(f"找不到本地音色参考音频：{LOCAL_VOICE}")
        inputs.append(LOCAL_VOICE)
    if not args.no_default_pron:
        inputs.append(DEFAULT_RULES_PATH)
    from authoring.settings import DEFAULT_CONFIG_PATH
    inputs.append(Path(args.model_config or DEFAULT_CONFIG_PATH).expanduser().resolve())
    for field_name in ("intro", "outro", "bgm", "pron_map"):
        value = getattr(args, field_name)
        if value:
            path = Path(value).expanduser().resolve()
            if not path.is_file():
                raise ValueError(f"{field_name} 文件不存在: {path}")
            inputs.append(path)
            setattr(args, field_name, str(path))
    if args.tts_cmd and args.tts_cmd.startswith("@"):
        inputs.append(Path(args.tts_cmd[1:]).expanduser().resolve())
    avatar_output = _prepare_avatar_stage(args, out_mp4, build, inputs)
    for target in (out_mp4, out_mp4.with_suffix('.srt')):
        if any(target == source or (target.exists() and source.exists() and target.samefile(source)) for source in inputs):
            raise ValueError("输出不能覆盖输入文件或模型配置")
    for source in inputs:
        if source.is_relative_to(build):
            raise ValueError("输入文件或模型配置不能位于构建目录内；请使用单独的 --build 目录")
    if out_mp4.is_relative_to(build):
        raise ValueError("输出视频请放在构建目录外")
    def pats():
        return build_pron_patterns(**load_pronunciation_rules(args.pron_map, no_default=args.no_default_pron))
    pats()  # Reject invalid configuration before model, render or TTS side effects.
    build.mkdir(parents=True, exist_ok=True)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)

    notes_generation = None
    notes_model_key = ""
    if args.notes_mode != 'keep':
        from authoring.model_options import model_overrides
        from authoring.settings import load_model_config
        from authoring.ppt_notes import enhance_ppt_notes
        model_config = load_model_config(model_overrides(args), config_path=args.model_config)
        notes_model_key = model_config.api_key
        candidates = [s.index for s in read_slides(source_pptx)
                      if not s.skip and (args.include_hidden or not s.hidden)]
        if args.max_slides:
            candidates = candidates[:args.max_slides]
        log(f'使用本项目大模型生成/完善讲稿：{model_config.provider} / {model_config.model}')
        notes_generation = enhance_ppt_notes(source_pptx, build / (source_pptx.stem + '_notes.pptx'),
            config=model_config, mode=args.notes_mode, work_dir=build / 'notes_generation',
            notes_words=args.notes_words, requirements=args.notes_requirements,
            audience=args.notes_audience, slide_indices=candidates, include_hidden=args.include_hidden,
            progress=log)
        pptx = Path(notes_generation['pptx'])

    # 1. 备注
    slides = read_slides(pptx)
    for s in slides:
        if s.hidden and not args.include_hidden:
            s.skip = True
        if args.ignore_next:
            s.segments = [seg for seg in s.segments if seg.kind != "next"]
    active = [s for s in slides if not s.skip]
    if args.max_slides:
        for s in active[args.max_slides:]:
            s.skip = True
    if not any(not s.skip for s in slides):
        raise ValueError("没有可用页面")
    attach_step_models(pptx, slides)
    review = build / "notes_review.md"
    total_est = write_review(slides, review, args, patterns=pats)
    n_speech = sum(1 for s in slides if not s.skip and s.has_speech)
    n_silent = sum(1 for s in slides if not s.skip and not s.has_speech)
    n_stepped = sum(1 for s in slides if not s.skip and s.steps > 1)
    log(f"读取 {pptx.name}: 共 {len(slides)} 页，口播 {n_speech} 页，无口播 {n_silent} 页，"
        f"跳过 {sum(1 for s in slides if s.skip)} 页，分步 {n_stepped} 页，预估 {total_est / 60:.1f} 分钟")
    log(f"口播稿校对表: {review}")
    if args.dry_run:
        result = {"dry_run": True, "review": str(review), "build": str(build), "duration": total_est,
                  "status": "complete", "stage": args.stage, "completed_stage": "review",
                  "pptx": str(pptx), "source_pptx": str(source_pptx)}
        if notes_generation:
            result.update(pptx=str(pptx), source_pptx=str(source_pptx), notes_generation=notes_generation)
        _write_pipeline_result(build, result)
        return result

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
    backend = make_backend(args)
    log(f"TTS 后端: {backend.signature}")
    log(f"配音播放语速: {args.speech_speed:.1f} 倍")

    timeline: list[dict] = []
    all_cues: list[list] = []
    t0 = 0.0
    workers = worker_count(args.tts, args.tts_workers)
    if args.tts == "local":
        log("本地配音：复用已有缓存，按可用显存跨页合批")
    else:
        log(f"配音并发: {workers}")
    audio_start = time.perf_counter()
    def create_audio(slide):
        return build_slide_audio(slide, backend, args, build, pats)
    if isinstance(backend, LocalVoiceTTS):
        try:
            prepared = backend.prepare(active, pats, build / "tts_cache", args.force)
            audio_results = [build_slide_audio(slide, backend, args, build, pats, prepared) for slide in active]
        finally:
            backend.release()
    elif workers == 1:
        audio_results = [create_audio(slide) for slide in active]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            audio_results = list(pool.map(create_audio, active))
    del backend
    log(f"配音和音频处理完成，共 {len(active)} 页，用时 {time.perf_counter() - audio_start:.1f} 秒")
    for s, (wav, dur, cues, step_durs) in zip(active, audio_results):
        steps, ts = [], t0
        for k, (img, d) in enumerate(zip(s.step_images, step_durs)):
            steps.append({"step": k, "image": Path(img).relative_to(build).as_posix(),
                          "start": round(ts, 6), "duration": round(d, 6)})
            ts += d
        timeline.append({"kind": "slide", "slide": s.index, "title": s.title, "avatar": s.avatar,
                         "start": round(t0, 6), "duration": round(dur, 6),
                         "image": steps[0]["image"], "steps": steps, "step_source": s.step_source,
                         "audio": wav.relative_to(build).as_posix(), "has_speech": s.has_speech,
                         "cues": [[round(t0 + a, 6), round(t0 + b, 6), t] for a, b, t in cues]})
        all_cues += [[t0 + a, t0 + b, t] for a, b, t in cues]
        t0 += dur
    srt_out = out_mp4.with_suffix(".srt")
    write_srt(all_cues, build / "subs.srt")

    # 6. 合成
    body = build / "body.mp4"
    compose(timeline, build, body, args)
    clips = [body]
    clip_durations = [t0]
    if args.intro:
        clip, entry = normalize_media(Path(args.intro), "intro", build, args)
        timeline = [entry] + shift_timeline(timeline, entry["duration"])
        t0 += entry["duration"]
        clips.insert(0, clip)
        clip_durations.insert(0, entry["duration"])
    if args.outro:
        clip, entry = normalize_media(Path(args.outro), "outro", build, args)
        timeline += shift_timeline([entry], t0)
        t0 += entry["duration"]
        clips.append(clip)
        clip_durations.append(entry["duration"])
    # 先在构建目录完成编码，再原子替换用户输出；失败不破坏已有成片。
    finished = build / "finished.mp4"
    if len(clips) > 1:
        log("拼接片头/片尾 ...")
        join_clips(clips, finished, t0, args, clip_durations)
    else:
        shutil.copyfile(body, finished)
    # 保留未偏移的主体字幕供重跑；正式字幕与最终成片使用同一时间原点。
    shutil.copyfile(build / "subs.srt", build / "body.srt")
    all_cues = [cue for entry in timeline for cue in entry["cues"]]
    write_srt(all_cues, build / "subs.srt")
    timeline_path = build / "timeline.json"
    timeline_path.write_text(json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.copyfile(build / "subs.srt", srt_out)
    publish_file(finished, out_mp4)
    chapter_artifacts = export_chapters(timeline, build, out_mp4, args)
    result = {"dry_run": False, "output": str(out_mp4), "srt": str(srt_out), "build": str(build),
              "review": str(review), "timeline": str(timeline_path), "duration": t0,
              "status": "complete" if args.stage == "video" else "running", "stage": args.stage,
              "completed_stage": "video", "pptx": str(pptx), "source_pptx": str(source_pptx),
              "video": str(out_mp4), **chapter_artifacts}
    if notes_generation:
        result.update(pptx=str(pptx), source_pptx=str(source_pptx), notes_generation=notes_generation)
    if avatar_output is not None:
        avatar_log = build / "avatar.log"
        result.update(avatar_output=str(avatar_output), avatar_log=str(avatar_log))
        _write_pipeline_result(build, result)
        log("基础视频已完成；开始按每页配音生成 MuseTalk 对口型数字人 ...")
        sensitive = [notes_model_key, args.tts_key, args.azure_key]
        sensitive.extend(os.environ.get(name, "") for name in ("TTS_API_KEY", "OPENAI_API_KEY", "AZURE_SPEECH_KEY", args.api_key_env or ""))
        try:
            _run_avatar_stage(args, out_mp4, build, avatar_output, t0, avatar_log, secrets=sensitive)
            result.update(status="complete", completed_stage="avatar", avatar=str(avatar_output))
        except Exception as error:
            detail = str(error)
            for secret in sensitive:
                if secret:
                    detail = detail.replace(secret, "[redacted]")
            result.update(status="failed", failed_stage="avatar", error=detail)
            _write_pipeline_result(build, result)
            try:
                with avatar_log.open("a", encoding="utf-8") as stream:
                    stream.write("\n流水线数字人阶段失败：" + detail + "\n")
            except OSError:
                pass
            raise RuntimeError(f"数字人阶段失败；基础视频、每页音频和缓存已保留，可重跑继续。日志：{avatar_log}\n{detail}") from error
    _write_pipeline_result(build, result)
    log(f"完成: {result.get('avatar') or out_mp4}  时长 {t0 / 60:.1f} 分钟")
    log(f"字幕: {srt_out}")
    log(f"中间文件: {build}（含 timeline.json、TTS 缓存，可重复使用）")
    return result


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args()
    if args.list_voices:
        asyncio.run(list_voices(args.locale))
        return
    run_pipeline(args)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        sys.exit(130)
    except (RuntimeError, ValueError, OSError) as e:
        print(f"错误: {e}", file=sys.stderr)
        sys.exit(1)
