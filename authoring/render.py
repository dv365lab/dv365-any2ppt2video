"""Materialized slide data -> editable PPTX with mandatory speaker Notes.

Native templates retain their Master/Layout and source artwork. Built-in
presets can use PPT Master's canonical SVG checker and native exporter. No
model-produced code, HTML, macros, or shell strings are executed.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from html import escape
import json
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unicodedata

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches, Pt

from .templates import (BUILTIN_TEMPLATES, content_shapes, inspect_template,
                        is_xhs_template, open_template, select_exemplar)
from .text_metrics import TextMeasure, missing_fonts, shape_measure
from .visuals import caption_height_inches, draw_visual, validate_visual
from .content_contract import ENGLISH_PROSE_GUARDS
from .presentation_text import normalize_public_item, normalize_public_text


def _normalize(slides, assets=None, *, english_only=False):
    if isinstance(slides, dict):
        slides = slides.get("slides", [])
    result = []
    section_number = 0
    for index, item in enumerate(slides, 1):
        item = normalize_public_item(item)
        if not isinstance(item, dict):
            raise ValueError(f"第 {index} 页必须是对象")
        title = str(item.get("title", "")).strip()
        notes = str(item.get("notes", "")).strip()
        if not title or not notes:
            raise ValueError(f"第 {index} 页必须有标题和详细 Notes 备注")
        bullets = item.get("bullets", [])
        if not isinstance(bullets, list) or not all(isinstance(v, str) for v in bullets):
            raise ValueError(f"第 {index} 页 bullets 必须是文本数组")
        role = item.get("layout", "content")
        if role not in {"cover", "content", "two_column", "section", "closing"}:
            raise ValueError(f"第 {index} 页不支持的版式: {role}")
        columns = item.get("columns") or []
        if role == "two_column" and (len(columns) != 2 or not all(
                isinstance(c, dict) and isinstance(c.get("bullets"), list)
                and all(isinstance(v, str) for v in c["bullets"]) for c in columns)):
            raise ValueError(f"第 {index} 页双栏版式必须提供两栏 title / bullets")
        if role == "two_column" and (bullets or str(item.get("subtitle") or "").strip()):
            raise ValueError(f"第 {index} 页双栏版式请把正文放入 columns，顶层 bullets 和 subtitle 应为空，避免遗漏内容")
        refs = item.get("source_refs") or []
        if not isinstance(refs, list) or not all(isinstance(v, str) for v in refs):
            raise ValueError(f"第 {index} 页 source_refs 必须是文本数组")
        visual = validate_visual(item.get("visual"), assets, english_only=english_only)
        if visual and role != "content":
            raise ValueError(f"第 {index} 页图示应使用 content 版式")
        image_page = bool(visual) and visual["kind"] == "image"
        most, longest = (4, 46) if image_page else (2, 40)
        if english_only:
            longest = ENGLISH_PROSE_GUARDS['bullet_chars']
        if visual and (len(bullets) > most or any(len(b) > longest for b in bullets)):
            raise ValueError(f"第 {index} 页图示页正文最多 {most} 条，每条最多 {longest} 字，详细解释保留在 Notes")
        if role == "section":
            section_number += 1
        result.append(dict(item, title=title, notes=notes, bullets=bullets, layout=role,
                           subtitle=str(item.get("subtitle") or ""), columns=columns, source_refs=refs,
                           visual=visual, section_number=section_number))
    if not result:
        raise ValueError("至少需要一页内容")
    return result


def _image_size(visual, assets):
    from PIL import Image
    from .visuals import asset_path
    with Image.open(asset_path(visual, assets or {})) as image:
        return image.size


def split_image_region(region, size, bullets, *, side_width, stack_height, gap, caption='', units_per_inch=1):
    """Place a source picture and its explanation inside one body region.

    Returns (picture_box, text_box, arrangement). The explanation goes beside
    the picture unless putting it underneath shows the picture larger, which is
    the case for very wide figures. Units are those of ``region``.
    """
    x, y, w, h = region
    if not bullets:
        return region, None, None
    iw, ih = size
    beside = (x, y, w - side_width - gap, h)
    below = (x, y, w, h - stack_height - gap)

    def scale(box):
        height = box[3]
        if caption and box[2] > 0:
            height -= (caption_height_inches(caption, box[2] / units_per_inch) + .07) * units_per_inch
        return min(box[2] / iw, height / ih) if box[2] > 0 and height > 0 else 0
    if scale(beside) >= scale(below):
        return beside, (x + w - side_width, y, side_width, h), "side"
    return below, (x, y + h - stack_height, w, stack_height), "stack"


def _image_layout(item, region, assets, *, side_width, line_height, gap, padding=.12,
                  english_only=False, units_per_inch=1):
    """Split layout for a picture page with explanation bullets, else None."""
    visual = item.get("visual")
    if not visual or visual["kind"] != "image" or not item["bullets"]:
        return None
    stack_height = min(region[3] * .42, padding + line_height * len(item["bullets"]))
    picture, text, arrangement = split_image_region(region, _image_size(visual, assets), item["bullets"],
        side_width=side_width, stack_height=stack_height, gap=gap,
        caption=visual.get('caption', '') if english_only else '', units_per_inch=units_per_inch)
    # The slide title already names the page; keep the figure's own caption only.
    return dict(visual, title=""), picture, text, arrangement


def _notes(item, *, english_only=False):
    # Hash-prefixed provenance is visible for review but ignored by ppt2video TTS.
    refs = list(dict.fromkeys(item["source_refs"] + (item["visual"]["source_refs"] if item.get("visual") else [])))
    prefix = '\n# Source: ' if english_only else '\n# 来源：'
    return item["notes"] + "".join(prefix + ref.replace("\n", " ") for ref in refs)


def _mark_title(shape):
    shape.name = "Authoring Semantic Title"


def _units(text):
    return sum(1.0 if unicodedata.east_asian_width(c) in "WF" else 0.56 for c in text)


def _wrap(text, width, size, measure=_units):
    """Conservative Unicode-aware wrapping; never deletes or truncates copy.

    ``measure`` returns a string's advance in em; by default the historical
    estimate, otherwise the face actually used by the text box.
    """
    maximum = width / size
    rows = []
    for paragraph in str(text).split("\n"):
        line = ""
        for token in re.findall(r"[A-Za-z0-9_./:+-]+|[^A-Za-z0-9_./:+-]", paragraph):
            if line and measure(line + token) > maximum:
                rows.append(line.rstrip())
                line = ""
            if measure(token) > maximum:
                for char in token:
                    if line and measure(line + char) > maximum:
                        rows.append(line)
                        line = ""
                    line += char
            else:
                line += token
        rows.append(line.rstrip())
    return rows


def _font_size(shape, default=18):
    for paragraph in shape.text_frame.paragraphs:
        for run in paragraph.runs:
            if run.font.size:
                return run.font.size.pt
        if paragraph.font.size:
            return paragraph.font.size.pt
    return default


def _set_text(shape, paragraphs, *, label, size=None):
    """Replace copy while retaining native paragraph/run styling and bounds."""
    if isinstance(paragraphs, str):
        paragraphs = paragraphs.split("\n")
    paragraphs = paragraphs or [""]
    frame = shape.text_frame
    font_size = float(size or _font_size(shape))
    width = (shape.width - frame.margin_left - frame.margin_right) / 12700
    height = (shape.height - frame.margin_top - frame.margin_bottom) / 12700
    paragraph_style = frame.paragraphs[0]
    spacing = paragraph_style.line_spacing
    line_height = spacing.pt if hasattr(spacing, "pt") else (font_size * spacing if spacing else font_size * 1.26)
    before = paragraph_style.space_before.pt if paragraph_style.space_before is not None else 0
    after = paragraph_style.space_after.pt if paragraph_style.space_after is not None else font_size * .28
    original = deepcopy(frame.paragraphs[0]._p)
    rpr = original.find("{http://schemas.openxmlformats.org/drawingml/2006/main}r/{http://schemas.openxmlformats.org/drawingml/2006/main}rPr")
    properties = original.find("{http://schemas.openxmlformats.org/drawingml/2006/main}pPr")
    indent = max(0, int(properties.get("marL", "0")) / 12700) if properties is not None else 0
    measure = shape_measure(shape, rpr)
    line_counts = [max(1, len(_wrap(p, max(width - indent, 1), font_size, measure))) for p in paragraphs]
    required = sum(count * line_height + before for count in line_counts)
    required += max(0, len(paragraphs) - 1) * after
    if any(paragraphs) and required > height + font_size * .15:
        basis = f"按模板字体 {measure.latin} 实测" if measure.measured else "按估算"
        raise ValueError(f"{label} 内容放不下模板文本框（{basis}需 {sum(line_counts)} 行、约 {required:.0f}pt，"
                         f"文本框高约 {height:.0f}pt），请缩短页面文字或拆分页面（讲解细节可保留在 Notes）")
    for child in list(frame._txBody):
        if child.tag.endswith("}p"):
            frame._txBody.remove(child)
    for value in paragraphs:
        paragraph = deepcopy(original)
        kept_properties = False
        for child in list(paragraph):
            if child.tag.endswith("}pPr") and not kept_properties:
                kept_properties = True
            else:
                paragraph.remove(child)
        run = OxmlElement("a:r")
        if rpr is not None:
            run.append(deepcopy(rpr))
        if size is not None:
            props = run.find("{http://schemas.openxmlformats.org/drawingml/2006/main}rPr")
            if props is None:
                props = OxmlElement("a:rPr")
                run.insert(0, props)
            props.set("sz", str(round(font_size * 100)))
        text = OxmlElement("a:t")
        text.text = value
        run.append(text)
        paragraph.append(run)
        frame._txBody.append(paragraph)


def _clone_slide(deck, source):
    target = deck.slides.add_slide(source.slide_layout)
    for shape in list(target.shapes):
        target.shapes._spTree.remove(shape._element)
    rel_ids = {}
    for relationship in source.part.rels.values():
        if relationship.reltype.endswith(("/slideLayout", "/notesSlide")):
            continue
        rid = target.part.rels.get_or_add_ext_rel(relationship.reltype, relationship.target_ref) if relationship.is_external else target.part.rels.get_or_add(relationship.reltype, relationship.target_part)
        rel_ids[relationship.rId] = rid
    ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    for source_shape in source.shapes:
        element = deepcopy(source_shape._element)
        for node in element.iter():
            for name, value in list(node.attrib.items()):
                if name.startswith(ns) and value in rel_ids:
                    node.set(name, rel_ids[value])
        target.shapes._spTree.insert_element_before(element, "p:extLst")
    # Preserve source slide background; inherited artwork remains untouched.
    background = source._element.cSld.find("{http://schemas.openxmlformats.org/presentationml/2006/main}bg")
    if background is not None:
        target._element.cSld.insert(0, deepcopy(background))
    return target


def _place_explanation(shape, box, bullets, arrangement, label):
    """Move a template body box beside/below a picture, keeping its native style."""
    x, y, w, h = box
    shape.left, shape.top, shape.width, shape.height = Inches(x), Inches(y), Inches(w), Inches(h)
    frame = shape.text_frame
    frame.margin_top = frame.margin_bottom = 0
    size = 13 if arrangement == "side" else 12
    paragraph = frame.paragraphs[0]
    paragraph.line_spacing, paragraph.space_after = Pt(size + 5), Pt(9 if arrangement == "side" else 3)
    _set_text(shape, bullets, label=label, size=size)


def _fill_xhs(slide, item, index, split=None):
    shapes = content_shapes(slide)
    role = item["layout"]
    if role == "two_column":
        by_id = {shape.shape_id: shape for shape in slide.shapes}
        _set_text(by_id[2], item["title"], label=f"第 {index} 页标题")
        _mark_title(by_id[2])
        for column, title_id, body_id in zip(item["columns"], (4, 10), (8, 14)):
            _set_text(by_id[title_id], str(column.get("title", "")), label=f"第 {index} 页分栏标题")
            body = by_id[body_id]
            body.top = Inches(2.05)
            body.height = Inches(2.35)
            _set_text(body, column["bullets"], label=f"第 {index} 页分栏正文")
        # Template examples contain code panels; keep outer comparison panels,
        # but remove the code-only decoration and stale code text as one unit.
        for shape_id in (5, 6, 7, 11, 12, 13):
            slide.shapes._spTree.remove(by_id[shape_id]._element)
    elif role == "section":
        shapes[0].top, shapes[0].width, shapes[0].height = Inches(1.38), Inches(4), Inches(.42)
        _set_text(shapes[0], f"章节 {item['section_number']:02d}", label=f"第 {index} 页章节号", size=18)
        shapes[1].top, shapes[1].width, shapes[1].height = Inches(2.02), Inches(8.7), Inches(1.4)
        _set_text(shapes[1], item["title"], label=f"第 {index} 页标题", size=34)
        _mark_title(shapes[1])
        line = " · ".join(([item["subtitle"]] if item["subtitle"] else []) + item["bullets"])
        _set_text(shapes[2], line, label=f"第 {index} 页副标题")
    else:
        _set_text(shapes[0], item["title"], label=f"第 {index} 页标题")
        _mark_title(shapes[0])
        _set_text(shapes[1], item["subtitle"], label=f"第 {index} 页副标题")
        body = item["bullets"] if role == "content" else " · ".join(item["bullets"])
        if split:
            _place_explanation(shapes[2], split[2], body, split[3], f"第 {index} 页图片讲解要点")
        elif item.get("visual"):
            shapes[2].top, shapes[2].height = Inches(4.5), Inches(.55)
            shapes[2].text_frame.margin_top = shapes[2].text_frame.margin_bottom = 0
            paragraph = shapes[2].text_frame.paragraphs[0]
            paragraph.line_spacing, paragraph.space_after = Pt(16), Pt(3)
            _set_text(shapes[2], body, label=f"第 {index} 页正文", size=12)
        else:
            _set_text(shapes[2], body, label=f"第 {index} 页正文")
    for shape in slide.placeholders:
        if shape.placeholder_format.type == PP_PLACEHOLDER.SLIDE_NUMBER:
            # Keep the native field and let PowerPoint render actual slide order.
            for node in shape._element.iter():
                if node.tag.endswith("}t"):
                    node.text = str(index)


def _fill_placeholders(slide, item, index):
    if item["layout"] == "two_column":
        raise ValueError("当前模板没有双栏占位符，请使用 content 版式或 XHS-v5 模板")
    title_types = {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE}
    body_types = {PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.SUBTITLE}
    for shape in slide.placeholders:
        kind = shape.placeholder_format.type
        if kind in title_types:
            _set_text(shape, item["title"], label=f"第 {index} 页标题")
            _mark_title(shape)
        elif kind in body_types:
            content = ([item["subtitle"]] if item["subtitle"] else []) + item["bullets"]
            _set_text(shape, content, label=f"第 {index} 页正文")


def _write_notes(page, text):
    notes = page.notes_slide
    if notes.notes_text_frame is None:
        # Some native templates have a Notes master without BODY placeholders.
        # Add the body on this generated page, leaving the master untouched.
        shapes = notes.shapes
        used = {shape.placeholder_format.idx for shape in shapes if shape.is_placeholder}
        idx = next(value for value in range(len(used) + 1) if value not in used)
        shapes._spTree.add_placeholder(shapes._next_shape_id, 'Notes Placeholder',
                                      PP_PLACEHOLDER.BODY, 'horz', 'full', idx)
        size = page.part.package.presentation_part._element.find(
            '{http://schemas.openxmlformats.org/presentationml/2006/main}notesSz')
        width, height = ((int(size.get('cx')), int(size.get('cy'))) if size is not None
                         else (Inches(7.5), Inches(10)))
        body = notes.notes_placeholder
        body.left, body.top = width // 10, height // 2
        body.width, body.height = width * 8 // 10, height * 4 // 10
    notes.notes_text_frame.text = text


def _build_template(slides, template, assets=None, *, english_only=False):
    inspect_template(template)
    deck = open_template(template)
    xhs = is_xhs_template(deck)
    # Resolve all source prototypes before appending or deleting output slides.
    prototypes = {role: select_exemplar(deck, role) for role in {item["layout"] for item in slides}}
    source_ids = list(deck.slides._sldIdLst)
    for index, item in enumerate(slides, 1):
        page = _clone_slide(deck, prototypes[item["layout"]])
        split = None
        if xhs and item.get("visual"):
            top = 1.72 if item["subtitle"] else 1.28
            split = _image_layout(item, (.55, top, 8.9, 5.12 - top), assets, side_width=3.1,
                                  line_height=.3, gap=.22, english_only=english_only)
        if xhs:
            _fill_xhs(page, item, index, split)
        else:
            _fill_placeholders(page, item, index)
        if item.get("visual"):
            visual = item["visual"]
            if split:
                visual, box = split[0], split[1]
            elif xhs:
                box = (.55, 1.72, 8.9, 2.65) if item["subtitle"] else (.55, 1.28, 8.9, 3.09)
            else:
                body = next(s for s in page.placeholders if s.placeholder_format.type in {PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.SUBTITLE})
                x, y, w, h = (getattr(body, prop) / 914400 for prop in ("left", "top", "width", "height"))
                split = _image_layout(item, (x, y, w, h), assets, side_width=max(2.6, w * .34),
                                      line_height=.3, gap=.22, english_only=english_only)
                if split:
                    visual, box = split[0], split[1]
                    _place_explanation(body, split[2], item["bullets"], split[3], f"第 {index} 页图片讲解要点")
                else:
                    box = (x, y, w, h - .7)
                    body.top, body.height = Inches(y + h - .6), Inches(.6)
                    body.text_frame.paragraphs[0].line_spacing = Pt(16)
                    body.text_frame.paragraphs[0].space_after = Pt(3)
                    _set_text(body, item["bullets"], label=f"第 {index} 页正文", size=12)
            draw_visual(page, visual, box, assets)
        _write_notes(page, _notes(item))
    for slide_id in source_ids:
        deck.part.drop_rel(slide_id.rId)
        deck.slides._sldIdLst.remove(slide_id)
    return deck


def _render_template(slides, output, template, assets=None, *, english_only=False):
    _build_template(slides, template, assets, english_only=english_only).save(output)


@dataclass
class TextBlock:
    text: str
    x: float
    y: float
    width: float
    height: float
    size: float
    color: str
    bold: bool = False

    def lines(self):
        # Built-in presets and their SVG projects set every block in Microsoft YaHei.
        return _wrap(self.text, self.width, self.size, TextMeasure("Microsoft YaHei", "Microsoft YaHei", self.bold))


BUILTIN_VISUAL_BOX = (80, 245, 1120, 330)
BUILTIN_IMAGE_REGION = (80, 245, 1120, 418)


def builtin_visual_layout(item, assets=None, *, english_only=False):
    """(visual, box_px, text_box_px, arrangement) for built-in presets."""
    split = _image_layout(item, BUILTIN_IMAGE_REGION, assets, side_width=400, line_height=34,
                          gap=26, padding=10, english_only=english_only, units_per_inch=96)
    if split:
        return split
    return item.get("visual"), BUILTIN_VISUAL_BOX, None, None


def _blocks(item, index, theme, assets=None, *, english_only=False):
    foreground, accent, muted = ("F7F9FC", "70D8DF", "C1CBD8") if theme == "dark" else ("202936", "146B82", "4E5968")
    cover = item["layout"] in {"cover", "section", "closing"}
    blocks = [TextBlock(item["title"], 80, 205 if cover else 60, 1120, 160 if cover else 105,
                        58 if cover else 42, foreground, True)]
    if item["subtitle"]:
        blocks.append(TextBlock(item["subtitle"], 80, 395 if cover else 170, 1120, 66, 28, accent))
    if item.get("visual"):
        _visual, _box, panel, arrangement = builtin_visual_layout(item, assets, english_only=english_only)
        if arrangement == "side":
            top = panel[1]
            for bullet in item["bullets"]:
                block = TextBlock(bullet, panel[0], top, panel[2], 0, 22, muted)
                block.height = len(block.lines()) * 22 * 1.25 + 1
                if top + block.height > panel[1] + panel[3]:
                    raise ValueError(f"第 {index} 页图片讲解要点放不下，请精简要点，详细解释保留在 Notes：{bullet[:25]}")
                blocks.append(block)
                top += block.height + 14
        elif arrangement == "stack":
            for j, bullet in enumerate(item["bullets"]):
                blocks.append(TextBlock(bullet, panel[0], panel[1] + 6 + j * 34, panel[2], 33, 22, muted))
        else:
            for j, bullet in enumerate(item["bullets"]):
                blocks.append(TextBlock(bullet, 80, 593 + j * 35, 1120, 34, 23, muted))
    elif item["layout"] == "two_column":
        for offset, column in enumerate(item["columns"]):
            x = 80 + offset * 600
            blocks.append(TextBlock(str(column.get("title", "")), x, 240, 520, 62, 30, accent, True))
            for j, bullet in enumerate(column["bullets"]):
                blocks.append(TextBlock(bullet, x, 320 + j * 98, 510, 85, 28, muted))
    else:
        for j, bullet in enumerate(item["bullets"]):
            if cover:
                blocks.append(TextBlock(bullet, 80, 490 + j * 45, 1100, 44, 24, muted))
            else:
                blocks.append(TextBlock(f"{j + 1:02d}  {bullet}", 80, 255 + j * 78, 1120, 70, 28, muted))
    blocks.append(TextBlock(f"{index:02d}", 1160, 668, 55, 26, 16, muted))
    for block in blocks:
        lines = block.lines()
        if len(lines) * block.size * 1.25 > block.height + .01 or block.y + block.height > 705:
            raise ValueError(f"第 {index} 页内容过长，请拆分页面或将详细说明移到 Notes：{block.text[:25]}")
    return blocks


def build_svg_project(slides, build, template=None, assets=None, *, english_only=False):
    slides = _normalize(slides, assets or {}, english_only=english_only)
    theme = str(template or "clean")
    if theme not in BUILTIN_TEMPLATES:
        raise ValueError("SVG 导出仅接受内置 clean / dark 模板；PPTX/POTX 使用原生模板路线")
    build = Path(build).resolve()
    svg_dir, notes_dir = build / "svg_output", build / "notes"
    if svg_dir.exists() and any(svg_dir.iterdir()):
        raise ValueError(f"SVG 生成目录必须为空，防止旧页面混入：{svg_dir}")
    svg_dir.mkdir(parents=True, exist_ok=True)
    notes_dir.mkdir(parents=True, exist_ok=True)
    language = "zh-CN" if re.search(r"[\u3400-\u9fff]", slides[0]["title"] + slides[0]["notes"]) else "en-US"
    for index, item in enumerate(slides, 1):
        blocks = _blocks(item, index, theme, assets, english_only=english_only)
        role = "ending" if item["layout"] == "closing" else ("content" if item["layout"] == "two_column" else item["layout"])
        background = "17212F" if theme == "dark" else "FFFFFF"
        parts = [f'<svg xmlns="http://www.w3.org/2000/svg" lang="{language}" viewBox="0 0 1280 720" data-pptx-page-role="{role}" font-family="Microsoft YaHei">',
                 f'<rect id="page-background" data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#{background}"/>']
        for number, block in enumerate(blocks):
            parts.append(f'<g id="text-{number}" data-pptx-bounds="{block.x} {block.y} {block.width} {block.height}">')
            lines = block.lines()
            spans = escape(lines[0]) if lines else ""
            for line in lines[1:]:
                spans += f'<tspan x="{block.x}" dy="{block.size * 1.25}">{escape(line)}</tspan>'
            parts.append(f'<text x="{block.x}" y="{block.y + block.size}" font-size="{block.size}" font-weight="{"bold" if block.bold else "normal"}" fill="#{block.color}">{spans}</text></g>')
        if item.get("visual"):
            from .visuals import visual_svg
            visual, box, _panel, _arrangement = builtin_visual_layout(item, assets, english_only=english_only)
            parts.append(visual_svg(visual, tuple(value / 96 for value in box), assets or {}, build))
        parts.append("</svg>")
        stem = f"{index:03d}_slide"
        (svg_dir / f"{stem}.svg").write_text("\n".join(parts), encoding="utf-8")
        (notes_dir / f"{stem}.md").write_text(_notes(item, english_only=english_only), encoding="utf-8")
    return build


def _build_builtin(slides, theme, assets=None, *, english_only=False):
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333333), Inches(7.5)
    for index, item in enumerate(slides, 1):
        page = deck.slides.add_slide(deck.slide_layouts[6])
        page.background.fill.solid()
        page.background.fill.fore_color.rgb = RGBColor.from_string("17212F" if theme == "dark" else "FFFFFF")
        for block_index, block in enumerate(_blocks(item, index, theme, assets, english_only=english_only)):
            shape = page.shapes.add_textbox(Inches(block.x / 96), Inches(block.y / 96), Inches(block.width / 96), Inches(block.height / 96))
            if block_index == 0:
                _mark_title(shape)
            frame = shape.text_frame
            frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
            frame.word_wrap = False
            for j, line in enumerate(block.lines()):
                paragraph = frame.paragraphs[0] if j == 0 else frame.add_paragraph()
                paragraph.text = line
                paragraph.font.name = "Microsoft YaHei"
                paragraph.font.size = Pt(block.size * .75)
                paragraph.font.bold = block.bold
                paragraph.font.color.rgb = RGBColor.from_string(block.color)
                paragraph.line_spacing = 1.25
        if item.get("visual"):
            visual, box, _panel, _arrangement = builtin_visual_layout(item, assets, english_only=english_only)
            draw_visual(page, visual, tuple(value / 96 for value in box), assets)
        page.notes_slide.notes_text_frame.text = _notes(item)
    return deck


def _render_builtin(slides, output, theme, assets=None, *, english_only=False):
    _build_builtin(slides, theme, assets, english_only=english_only).save(output)


def validate_page_layout(item, template=None, assets=None, *, english_only=False, verified_english_images=None,
                         preserve_template_branding=False):
    """Check one content page before requesting its Notes, without writing files.

    Uses exactly the native template/body/visual construction used at export.
    The internal note only satisfies the builder contract and is never saved.
    A failure is a useful retry message for the page-content model call.
    """
    candidate = dict(item)
    if not candidate.get("notes"):
        candidate["notes"] = 'Internal layout validation.' if english_only else '内部布局校验，不保存。'
    assets = assets or {}
    slides = _normalize([candidate], assets, english_only=english_only)
    if template is not None and str(template) not in BUILTIN_TEMPLATES:
        deck = _build_template(slides, template, assets, english_only=english_only)
    else:
        deck = _build_builtin(slides, str(template or "clean"), assets, english_only=english_only)
    if english_only:
        _prepare_english_deck(deck, slides, template, slides[0]['title'], verified_english_images, assets=assets,
                              preserve_template_branding=preserve_template_branding)


def _master_export(slides, output, template, master_root, build, assets=None, *, english_only=False):
    from ppt_master_bridge import export_command
    script_dir = Path(master_root).resolve() / "skills/ppt-master/scripts"
    for name in ("attribution_guard.py", "svg_quality_checker.py", "svg_to_pptx.py"):
        if not (script_dir / name).is_file():
            raise ValueError(f"PPT Master 目录缺少脚本: {script_dir / name}")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    subprocess.run([sys.executable, str(script_dir / "attribution_guard.py")], check=True, timeout=60, env=env)
    project = build_svg_project(slides, build, template, assets, english_only=english_only)
    subprocess.run([sys.executable, str(script_dir / "svg_quality_checker.py"), str(project),
                    "--quick-generate", "--canonical-authoring", "--stage", "final", "--json"],
                   check=True, timeout=1800, env=env)
    subprocess.run(export_command(master_root, project, output, quick=True), check=True, timeout=1800, env=env)
    if not output.is_file():
        raise RuntimeError("PPT Master 未生成 PPTX")
    # PPT Master renders notes/*.md as Markdown: it strips "#" from comment and
    # provenance lines (making them spoken), drops "__" from identifiers such as
    # __init__, and bullets "- " lines. Notes here are TTS plain text with
    # control tags, so restore them verbatim, as the other routes write them.
    deck = Presentation(output)
    if len(deck.slides) != len(slides):
        raise RuntimeError("PPT Master 导出的页数与页面数据不一致")
    for page, item in zip(deck.slides, slides):
        page.notes_slide.notes_text_frame.text = _notes(item)
    deck.save(output)


_DELIVERY_CHECK = Path(__file__).resolve().parents[1] / "skills/ppt-master/scripts/pptx_delivery_check.py"


def _delivery_check(path, notify):
    """PPT Master's read-only package audit of the finished file, isolated in a subprocess.

    Structural errors (corrupt ZIP, missing or duplicate parts, broken
    relationships) block publication. PPT Master's font advisory compares names
    with a static list; installed fonts are checked separately instead.
    """
    if not _DELIVERY_CHECK.is_file():
        notify("未找到 PPT Master 交付检查脚本，跳过 PPTX 结构检查")
        return None
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    try:
        completed = subprocess.run([sys.executable, str(_DELIVERY_CHECK), str(path)], capture_output=True,
                                   timeout=300, env=env)
        report = json.loads(completed.stdout.decode("utf-8"))
    except (OSError, subprocess.SubprocessError, ValueError, UnicodeDecodeError):
        notify("PPT Master 交付检查未能运行，本次未检查 PPTX 结构")
        return None
    if report.get("status") == "failed":
        problems = "；".join(f"{issue.get('code')}: {issue.get('message')}" for issue in report.get("errors", [])[:5])
        raise RuntimeError("生成的 PPTX 未通过 PPT Master 结构检查，未覆盖原有文件：" + problems)
    for issue in report.get("advisories", []):
        if issue.get("code") != "font_portability":
            notify(f"PPTX 交付提示（{issue.get('code')}）：{issue.get('message')}")
    return report


def _english_deck_check(deck, document_title, verified_english_images=None, source_images=None, *,
                         preserve_template_branding=False):
    """Audit rendered text plus inherited layers before publishing strict English."""
    from .english import english_text_errors
    from .english_template import branding_text_nodes

    errors = english_text_errors(document_title, 'document_title')
    verified = set(verified_english_images or ())
    source_images = source_images or {}
    seen = set()
    parts = []
    for number, page in enumerate(deck.slides, 1):
        parts.extend(((f'Slide {number}', page.part),
                      (f'Slide {number} layout', page.slide_layout.part),
                      (f'Slide {number} master', page.slide_layout.slide_master.part),
                      (f'Slide {number} Notes', page.notes_slide.part)))
        for rel in page.notes_slide.part.rels.values():
            if rel.reltype.endswith('/notesMaster'):
                parts.append((f'Slide {number} Notes master', rel.target_part))
    for label, part in parts:
        key = str(part.partname)
        if key in seen:
            continue
        seen.add(key)
        # Audit the actual embedded bytes, including inherited/background
        # pictures; a filename or a template's claimed language is insufficient.
        for node in part._element.xpath('.//a:blip'):
            rid = node.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed')
            rel = part.rels.get(rid) if rid else None
            digest = hashlib.sha256(rel.target_part.blob).hexdigest() if rel is not None and not rel.is_external else None
            allowed_source = False
            picture = node.getparent().getparent()
            if picture is not None and picture.tag == '{http://schemas.openxmlformats.org/presentationml/2006/main}pic':
                properties = picture.xpath('./p:nvPicPr/p:cNvPr')
                if properties:
                    expected = source_images.get((key, properties[0].get('id')))
                    allowed_source = expected is not None and expected == (properties[0].get('name'), digest)
            if rel is None or rel.is_external or (digest not in verified and not allowed_source):
                errors.append(f'{label} 包含未经全英文核验的图片，请先确认模板图片中文字全部为英文')
        branding = branding_text_nodes(part._element) if preserve_template_branding else set()
        for node in part._element.xpath('.//a:t'):
            if node in branding:
                continue
            errors.extend(english_text_errors(node.text or '', label))
        if part._element.tag.endswith('}chartSpace'):
            for node in part._element.xpath('.//c:v'):
                errors.extend(english_text_errors(node.text or '', label))
            for node in part._element.xpath('.//c:numFmt'):
                errors.extend(english_text_errors(node.get('formatCode', ''), label + ' number format'))
        for rel in part.rels.values():
            if rel.reltype.endswith('/chart') and not rel.is_external:
                parts.append((label + ' chart', rel.target_part))
    if errors:
        raise ValueError('全英文 PPT 校验失败：' + '\n'.join(dict.fromkeys(errors)))


def _source_image_allowances(deck, slides, template, assets):
    """Preserve source pixels only at their program-owned place on that page.

    Source artwork is evidence and may retain its original labels. It must not
    authorize an unverified logo, inherited image or background elsewhere.
    """
    allowed = {}
    for page, item in zip(deck.slides, slides):
        visual = item.get('visual') or {}
        if visual.get('kind') != 'image':
            continue
        asset_id = visual['asset_id']
        record = assets.get(asset_id)
        source_refs = record.get('source_refs') if isinstance(record, dict) else None
        if (not isinstance(source_refs, list) or not all(isinstance(ref, str) for ref in source_refs)
                or not set(source_refs) & set(visual.get('source_refs', []))
                or not set(visual.get('source_refs', [])) <= set(item.get('source_refs', []))):
            raise ValueError(f'来源图片 {asset_id} 必须有与当前页及图示匹配的 source_refs')
        blob = Path(record['path']).expanduser().resolve().read_bytes()
        digest = hashlib.sha256(blob).hexdigest()
        if record.get('sha256') is not None and record['sha256'] != digest:
            raise ValueError(f'来源图片 {asset_id} 的内容与已登记 SHA256 不符')
        pictures = [shape for shape in page.shapes if shape._element.tag.endswith('}pic')]
        selected = [shape for shape in pictures if shape.name == 'Source Image ' + asset_id]
        if not selected and (template is None or str(template) in BUILTIN_TEMPLATES):
            # The optional SVG exporter can rename objects. Accept only the
            # exact source bytes at the same position as our native renderer.
            reference = _build_builtin([item], str(template or 'clean'), assets, english_only=True).slides[0]
            expected = next(shape for shape in reference.shapes if shape.name == 'Source Image ' + asset_id)
            selected = [shape for shape in pictures if hashlib.sha256(shape.image.blob).hexdigest() == digest
                        and all(abs(getattr(shape, field) - getattr(expected, field)) <= Inches(.001)
                                for field in ('left', 'top', 'width', 'height'))]
        if len(selected) != 1:
            raise ValueError(f'来源图片 {asset_id} 的完整图片对象缺失或不唯一')
        picture = selected[0]
        width, height = picture.image.size
        if (hashlib.sha256(picture.image.blob).hexdigest() != digest
                or any(abs(getattr(picture, field)) > 1e-9 for field in ('crop_left', 'crop_right', 'crop_top', 'crop_bottom'))
                or abs(picture.width * height - picture.height * width) > max(width, height)
                or picture.left < 0 or picture.top < 0
                or picture.left + picture.width > deck.slide_width
                or picture.top + picture.height > deck.slide_height):
            raise ValueError(f'来源图片 {asset_id} 必须在页面内原样、完整、等比展示，不裁剪或拉伸')
        allowed[(str(page.part.partname), str(picture.shape_id))] = (picture.name, digest)
    return allowed


def _prepare_english_deck(deck, slides, template, document_title, verified_english_images=None, *, assets=None,
                          preserve_template_branding=False):
    from .english import validate_english_content, english_text_errors
    for item in slides:
        # Brand exemptions apply to inherited template furniture, never to
        # newly generated lesson text even when its shape has a brand name.
        validate_english_content(item)
        errors = english_text_errors(item['notes'], 'notes')
        if errors:
            raise ValueError('\n'.join(errors))
    source_images = _source_image_allowances(deck, slides, template, assets or {})
    if (template is not None and str(template) not in BUILTIN_TEMPLATES
            and inspect_template(template)['profile'] == 'xhs-v5'):
        for page, item in zip(deck.slides, slides):
            if item['layout'] == 'section':
                _set_text(content_shapes(page)[0], f"Section {item['section_number']:02d}",
                          label='Section number', size=18)
    for page, item in zip(deck.slides, slides):
        page.notes_slide.notes_text_frame.text = _notes(item, english_only=True)
    _english_deck_check(deck, document_title, verified_english_images, source_images,
                        preserve_template_branding=preserve_template_branding)


def render_deck(slides, output, *, template=None, master_root=None, build=None, assets=None, document_title=None,
                progress=None, english_only=False, verified_english_images=None, preserve_template_branding=False):
    """Atomically publish a PPTX. Failed validation leaves any old output intact.

    A supplied PPTX/POTX selects native template filling. A built-in preset plus
    master_root selects the real PPT Master checker/exporter, with no fallback
    when its gate fails. Without master_root the built-in native renderer runs.
    Every route then passes PPT Master's package audit and an installed-font
    check before the file is published.
    """
    notify = progress or (lambda message: None)
    assets = assets or {}
    slides = _normalize(slides, assets, english_only=english_only)
    document_title = slides[0]["title"] if document_title is None else document_title
    if not isinstance(document_title, str) or not document_title.strip():
        raise ValueError("PPT 文档标题必须是非空文本")
    output = Path(output).expanduser().resolve()
    if output.suffix.lower() != ".pptx":
        raise ValueError("输出文件扩展名必须是 .pptx")
    native_template = template is not None and str(template) not in BUILTIN_TEMPLATES
    if native_template and Path(template).resolve() == output:
        raise ValueError("输出不能覆盖原始模板")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".authoring-", dir=output.parent) as tmp:
        temporary = Path(tmp) / "generated.pptx"
        if native_template:
            _render_template(slides, temporary, template, assets, english_only=english_only)
        elif master_root:
            _master_export(slides, temporary, str(template or "clean"), master_root,
                           Path(build) if build else Path(tmp) / "master-project", assets, english_only=english_only)
        else:
            _render_builtin(slides, temporary, str(template or "clean"), assets, english_only=english_only)
        deck = Presentation(temporary)
        if len(deck.slides) != len(slides) or any(not page.notes_slide.notes_text_frame.text.strip() for page in deck.slides):
            raise RuntimeError("生成 PPTX 的页数或 Notes 校验失败")
        if english_only:
            _prepare_english_deck(deck, slides, template, document_title, verified_english_images, assets=assets,
                                  preserve_template_branding=preserve_template_branding)
        missing = missing_fonts(deck)
        for family, pages in missing.items():
            notify(f"字体未安装：{family}（第 {'、'.join(map(str, pages))} 页使用）。PowerPoint 会用其他字体代替，"
                   "成片字形与宽度可能不同，该字体的文字按估算校验容量")
        deck.core_properties.title = normalize_public_text(document_title.strip())
        deck.save(temporary)
        report = _delivery_check(temporary, notify)
        if build is not None:
            Path(build).mkdir(parents=True, exist_ok=True)
            (Path(build) / "deck_quality.json").write_text(json.dumps(
                {"missing_fonts": missing, "delivery_check": report}, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, output)
    return output
