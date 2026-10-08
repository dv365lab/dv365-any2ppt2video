"""Read-only template inspection and explicit native layout selection.

Like PPT Master's native route, visible brand artwork stays on the source
Master/Layout.  Only designated Slide-local content is replaced.  Template
files are never modified and template examples are never treated as facts.
"""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from pptx import Presentation
from pptx.enum.shapes import PP_PLACEHOLDER


XHS_LAYOUTS = {
    "cover": "封面页", "section": "章节过渡页", "content": "标准内容页",
    "two_column": "双栏对比页", "closing": "结尾页",
}
BUILTIN_TEMPLATES = ("clean", "dark")


def open_template(path):
    """Load PPTX/POTX in memory; normalize POTX content type for python-pptx."""
    path = Path(path).expanduser().resolve()
    if not path.is_file() or path.suffix.lower() not in {".pptx", ".potx"}:
        raise ValueError(f"模板必须是存在的 .pptx 或 .potx 文件: {path}")
    if path.suffix.lower() == ".pptx":
        return Presentation(path)
    buffer = BytesIO()
    with ZipFile(path) as source, ZipFile(buffer, "w", ZIP_DEFLATED) as target:
        for entry in source.infolist():
            data = source.read(entry.filename)
            if entry.filename == "[Content_Types].xml":
                data = data.replace(b"presentationml.template.main+xml", b"presentationml.presentation.main+xml")
            target.writestr(entry, data)
    buffer.seek(0)
    return Presentation(buffer)


def is_xhs_template(deck):
    names = {slide.slide_layout.name for slide in deck.slides}
    return set(XHS_LAYOUTS.values()).issubset(names)


def content_shapes(slide):
    return [shape for shape in slide.shapes if shape.has_text_frame and not (
        shape.is_placeholder and shape.placeholder_format.type in {
            PP_PLACEHOLDER.SLIDE_NUMBER, PP_PLACEHOLDER.DATE, PP_PLACEHOLDER.FOOTER,
            PP_PLACEHOLDER.HEADER,
        })]


def inspect_template(template=None):
    """Return JSON-safe capacities for the LLM; exclude template sample facts."""
    from .visuals import VISUAL_LIMITS
    if template is None or str(template) in BUILTIN_TEMPLATES:
        return {
            "name": str(template or "clean"), "profile": "builtin", "width_inches": 13.333333,
            "height_inches": 7.5, "available_layouts": list(XHS_LAYOUTS), "visuals": VISUAL_LIMITS,
            "limits": {"title_chars": 30, "subtitle_chars": 50, "max_bullets": 5,
                       "bullet_chars": 60, "max_columns": 2, "column_bullets": 3, "column_bullet_chars": 35},
        }
    deck = open_template(template)
    if is_xhs_template(deck):
        roles = list(XHS_LAYOUTS)
        profile = "xhs-v5"
        limits = {"title_chars": 22, "subtitle_chars": 30, "max_bullets": 4,
                  "bullet_chars": 50, "max_columns": 2, "column_bullets": 3,
                  "column_bullet_chars": 30, "cover_bullet_chars_total": 36,
                  "section_bullet_chars_total": 36, "closing_bullet_chars_total": 40,
                  "layout_limits": {
                      "cover": {"title_chars": 15, "subtitle_chars": 30, "bullet_chars_total": 36},
                      "section": {"title_chars": 20, "subtitle_and_bullets_chars_total": 36},
                      "closing": {"title_chars": 14, "subtitle_chars": 30, "bullet_chars_total": 40},
                      "two_column": {"title_chars": 22, "column_title_chars": 12,
                                     "column_bullets": 3, "column_bullet_chars": 25},
                  }}
    else:
        supported = [s for s in deck.slides if _has_slots(s)]
        layouts = [l for l in deck.slide_layouts if _has_slots(l)]
        if not supported and not layouts:
            raise ValueError("模板未找到可填写的标题/正文占位符。请使用 PPT-Template-XHS-CN-v5，或提供含标题与正文占位符的 PPTX/POTX。")
        profile, roles = "placeholders", ["cover", "content", "section", "closing"]
        limits = {"title_chars": 22, "subtitle_chars": 28, "max_bullets": 4,
                  "bullet_chars": 40, "max_columns": 0}
    return {
        "name": Path(template).name, "profile": profile,
        "width_inches": round(deck.slide_width / 914400, 4),
        "height_inches": round(deck.slide_height / 914400, 4),
        "available_layouts": roles, "limits": limits, "visuals": VISUAL_LIMITS,
        "layouts": [{"name": layout.name, "index": i} for i, layout in enumerate(deck.slide_layouts)],
    }


def _has_slots(container):
    types = {shape.placeholder_format.type for shape in container.placeholders}
    return bool(types & {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE}) and bool(
        types & {PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.SUBTITLE})


def select_exemplar(deck, role):
    if is_xhs_template(deck):
        name = XHS_LAYOUTS.get(role, XHS_LAYOUTS["content"])
        return next(slide for slide in deck.slides if slide.slide_layout.name == name)
    candidates = [slide for slide in deck.slides if _has_slots(slide)]
    if not candidates:
        layout = next((l for l in deck.slide_layouts if _has_slots(l)), None)
        if layout is None:
            raise ValueError("模板缺少可填写的标题和正文占位符")
        return deck.slides.add_slide(layout)
    want_cover = role in {"cover", "section", "closing"}
    for slide in candidates:
        has_subtitle = any(s.placeholder_format.type == PP_PLACEHOLDER.SUBTITLE for s in slide.placeholders)
        if has_subtitle == want_cover:
            return slide
    return candidates[0]
