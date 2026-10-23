"""Generate/edit only PPT speaker Notes while preserving the native deck.

The LLM receives readable slide evidence and editable prose, never protected
timing/avatar controls or editor comments. Main slide/media/layout/animation
parts are copied byte-for-byte from the source package when Notes are saved.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.opc.constants import RELATIONSHIP_TYPE as RT

from .llm import LLMClient, LLMConfig
from .planning import Planner, validate_notes
from .prompts import NOTES_PROMPT_VERSION
from .skill_guidance import skill_signature
from ppt2video import TAG_RE, parse_notes, slide_title

_VERSION = 1
_PROTECTED = re.compile(r"^[ \t]*#[^\r\n]*(?:\r?\n|$)|" + TAG_RE.pattern, re.I | re.M)
_FOOTERS = {PP_PLACEHOLDER.SLIDE_NUMBER, PP_PLACEHOLDER.HEADER, PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.DATE}


def _source(path):
    path = Path(path).expanduser().resolve()
    if not path.is_file() or path.suffix.lower() != ".pptx":
        raise ValueError(f"请选择存在的 PPTX 文件：{path}")
    return path


def _raw_notes(slide):
    if not slide.has_notes_slide or slide.notes_slide.notes_text_frame is None:
        return ""
    return slide.notes_slide.notes_text_frame.text or ""


def read_ppt_notes(source):
    deck = Presentation(_source(source))
    return [{"index": index, "title": slide_title(slide, index), "notes": _raw_notes(slide),
             "hidden": slide._element.get("show") == "0"} for index, slide in enumerate(deck.slides, 1)]


def _rels_path(part):
    path = Path(str(part).lstrip("/"))
    return (path.parent / "_rels" / (path.name + ".rels")).as_posix()


def save_ppt_notes(source, edits: dict[int, str], output=None):
    """Explicit editor save. output=None authorizes an atomic in-place save.

    No LLM is called and control syntax is not rewritten. Enhancement uses this
    writer only after its separate output ownership checks succeed.
    """
    source = _source(source)
    target = Path(output).expanduser().resolve() if output is not None else source
    if target.suffix.lower() != ".pptx":
        raise ValueError("备注输出必须是 .pptx 文件")
    if not isinstance(edits, dict):
        raise ValueError("edits 必须是 {1-based 页码: 备注文本} 字典")
    deck = Presentation(source)
    # First access to deck.slides renumbers slide parts. Restore their original
    # names so the Notes-only merge keeps native relationships and types valid.
    slide_names = {rel.target_part: rel.target_part.partname for rel in deck.part.rels.values()
                   if rel.reltype == RT.SLIDE}
    for page in deck.slides:
        page.part.partname = slide_names[page.part]
    for index, text in edits.items():
        if type(index) is not int or not 1 <= index <= len(deck.slides) or not isinstance(text, str):
            raise ValueError("备注编辑页码超出范围，或备注不是文本")
        if any(ord(char) < 32 and char not in "\n\r\t\v" for char in text):
            raise ValueError(f"第 {index} 页备注包含不可保存的控制字符")
    changed_notes, changed_rels, edited = set(), set(), []
    for index, text in sorted(edits.items()):
        page = deck.slides[index - 1]
        if _raw_notes(page) == text:
            continue
        had_notes = page.has_notes_slide
        notes = page.notes_slide
        if notes.notes_text_frame is None:
            raise ValueError(f"第 {index} 页缺少可编辑的 Notes 正文占位符")
        notes.notes_text_frame.text = text
        changed_notes.add(str(notes.part.partname).lstrip("/"))
        if not had_notes:
            changed_rels.add(_rels_path(page.part.partname))
        edited.append(index)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not edited:
        if target != source:
            with tempfile.TemporaryDirectory(prefix=".ppt-notes-", dir=target.parent) as tmp:
                published = Path(tmp) / "publish.pptx"
                shutil.copyfile(source, published)
                os.replace(published, target)
        return {"pptx": str(target), "slide_count": len(deck.slides), "edited_pages": []}
    with tempfile.TemporaryDirectory(prefix=".ppt-notes-", dir=target.parent) as tmp:
        rebuilt, published = Path(tmp) / "rebuilt.pptx", Path(tmp) / "publish.pptx"
        deck.save(rebuilt)
        with ZipFile(source) as original, ZipFile(rebuilt) as generated, ZipFile(published, "w", ZIP_DEFLATED) as result:
            original_names = set(original.namelist())
            generated_names = set(generated.namelist())
            added_notes = bool(generated_names - original_names)
            original_has_notes_master = b"notesMasterIdLst" in original.read("ppt/presentation.xml")
            mutable = changed_notes | changed_rels
            if added_notes:
                mutable.add("[Content_Types].xml")
            if not original_has_notes_master and changed_notes:
                mutable.update({"ppt/presentation.xml", "ppt/_rels/presentation.xml.rels"})
            for name in sorted(original_names | generated_names):
                archive = generated if name not in original_names or name in mutable else original
                # Unrelated native parts use the exact original XML/media bytes.
                result.writestr(archive.getinfo(name), archive.read(name))
        verified = Presentation(published)
        if len(verified.slides) != len(deck.slides) or any(_raw_notes(verified.slides[index - 1]) != edits[index] for index in edited):
            raise RuntimeError("备注副本校验失败，未发布结果")
        os.replace(published, target)
    return {"pptx": str(target), "slide_count": len(deck.slides), "edited_pages": edited}


def _tokens(raw):
    result, offset = [], 0
    for match in _PROTECTED.finditer(raw):
        result.append({"kind": "text", "value": raw[offset:match.start()]})
        result.append({"kind": "comment" if match.group().lstrip().startswith("#") else "control", "value": match.group()})
        offset = match.end()
    result.append({"kind": "text", "value": raw[offset:]})
    return result


def _speech(raw):
    return "\n".join(token["value"].strip() for token in _tokens(raw) if token["kind"] == "text" and token["value"].strip())


def _protected_structure(raw):
    # A final comment without a newline needs one separator before newly added
    # speech. Its literal comment content stays unchanged; timing tags stay exact.
    return [(token["kind"], token["value"].rstrip("\r\n") if token["kind"] == "comment" else token["value"])
            for token in _tokens(raw) if token["kind"] != "text"]


def _replace_text(original, generated):
    if not original.strip():
        return original + generated
    leading = original[:len(original) - len(original.lstrip())]
    trailing = original[len(original.rstrip()):]
    return leading + generated + trailing


def _walk(shapes):
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _walk(shape.shapes)
        else:
            yield shape


def _readable_slide(page):
    material, plain, warnings = [], [], []
    for shape in _walk(page.shapes):
        if shape.is_placeholder and shape.placeholder_format.type in _FOOTERS:
            continue
        box = [round(getattr(shape, key) / 914400, 4) for key in ("left", "top", "width", "height")]
        entry = {"shape_id": shape.shape_id, "name": shape.name, "box_inches": box}
        if getattr(shape, "has_text_frame", False) and shape.text.strip():
            entry["text"] = shape.text.strip()
            plain.extend(line.strip() for line in shape.text.splitlines() if line.strip())
        if getattr(shape, "has_table", False):
            entry["table"] = [[cell.text for cell in row.cells] for row in shape.table.rows]
        if getattr(shape, "has_chart", False):
            chart, plots = shape.chart, []
            for plot in chart.plots:
                record = {}
                try:
                    record["categories"] = [str(category.label) for category in plot.categories]
                except (AttributeError, ValueError, TypeError):
                    pass
                record["series"] = []
                for series in plot.series:
                    values = {"name": str(series.name)}
                    for field in ("values", "x_values", "y_values", "bubble_sizes"):
                        try:
                            data = getattr(series, field)
                            values[field] = [float(value) if value is not None and math.isfinite(float(value)) else None for value in data]
                        except (AttributeError, ValueError, TypeError):
                            continue
                    record["series"].append(values)
                plots.append(record)
            entry["chart"] = plots
        if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
            warnings.append("页面包含图片；本次使用可编辑文字、图表数据与原 Notes，不编造图片中未提取的事实")
        if shape._element.xpath(".//a:tailEnd|.//a:headEnd"):
            entry["arrow"] = {"head": bool(shape._element.xpath(".//a:headEnd")), "tail": bool(shape._element.xpath(".//a:tailEnd"))}
            links = shape._element.xpath(".//a:stCxn|.//a:endCxn")
            if links:
                entry["arrow"]["native_connections"] = [{"end": node.tag.rsplit("}", 1)[-1], "shape_id": node.get("id")} for node in links]
        if any(key in entry for key in ("text", "table", "chart", "arrow")):
            material.append(entry)
    return material, plain, list(dict.fromkeys(warnings))


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".notes-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def _load_json(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def enhance_ppt_notes(source, output=None, *, config: LLMConfig, mode="enhance", work_dir=None,
                      notes_words=None, requirements="", audience="", language="zh-CN",
                      slide_indices=None, include_hidden=False, progress=print):
    """Actually call the configured model, cache valid prose, then publish Notes.

    Hidden/skipped/unselected pages remain unchanged. Existing nonempty speech
    spans are enhanced independently so protected controls and empty steps keep
    their positions. A wholly empty/comment-only page receives one speech span.
    """
    source = _source(source)
    progress = progress or (lambda _message: None)
    if mode not in {"enhance", "missing"}:
        raise ValueError("Notes 模式必须是 enhance 或 missing；keep 无需调用大模型")
    if notes_words is not None and (type(notes_words) is not int or not 60 <= notes_words <= 3000):
        raise ValueError("notes_words 必须是 60–3000 或 None（按内容自适应）")
    config.validate()
    target = Path(output).expanduser().resolve() if output is not None else source.with_name(source.stem + "_notes.pptx")
    if target == source:
        raise ValueError("模型增强必须写入独立 PPTX 副本，不能覆盖原始 PPT")
    if target.suffix.lower() != ".pptx":
        raise ValueError("Notes 增强输出必须是 .pptx")
    work = Path(work_dir).expanduser().resolve() if work_dir is not None else source.with_name(source.stem + "_notes_build")
    published = _load_json(work / "published.json")
    if target.exists() and not (published.get("pptx") == str(target) and published.get("sha256") == _file_hash(target)):
        raise ValueError(f"输出已存在且不是本次 Notes 工作目录登记的缓存成品，请选择新输出路径：{target}")
    source_hash = _file_hash(source)
    deck = Presentation(source)
    selected = set(range(1, len(deck.slides) + 1)) if slide_indices is None else set(slide_indices)
    if any(type(index) is not int or not 1 <= index <= len(deck.slides) for index in selected):
        raise ValueError("slide_indices 必须是存在的 1-based 页码")
    pages, active = [], []
    for index, page in enumerate(deck.slides, 1):
        raw = _raw_notes(page)
        segments, skip, _fixed = parse_notes(raw)
        material, plain, warnings = _readable_slide(page)
        entry = {"index": index, "title": slide_title(page, index), "notes": raw,
                 "hidden": page._element.get("show") == "0", "skip": skip,
                 "material": material, "plain": plain, "warnings": warnings}
        pages.append(entry)
        if index in selected and not skip and (include_hidden or not entry["hidden"]):
            active.append(entry)
    title = deck.core_properties.title.strip() or (pages[0]["title"] if pages else source.stem)
    signature = _digest({"schema": _VERSION, "source_sha256": source_hash, "model": config.public_config(), "api_version": config.api_version,
                         "notes_prompt_version": NOTES_PROMPT_VERSION,
                         "notes_skill_signature": skill_signature("notes"),
                         "mode": mode, "notes_words": notes_words, "requirements": requirements,
                         "audience": audience, "language": language})
    work.mkdir(parents=True, exist_ok=True)
    outline = {"title": title, "slides": [{"index": i, "title": page["title"]} for i, page in enumerate(active, 1)]}
    contexts = []
    for logical_index, page in enumerate(active, 1):
        # This short adapter satisfies the existing Planner schema. All readable
        # text/table/chart evidence remains unabridged in the source payload.
        bullets = [line[:180] for line in page["plain"][:6]] or [page["title"][:180]]
        contexts.append({"index": logical_index, "title": page["title"][:100], "subtitle": "", "bullets": bullets,
                         "columns": [], "layout": "content", "slide_type": "content",
                         "source_refs": [f"ppt_slide_{page['index']:03d}"]})
    planner = Planner(LLMClient(config), progress=progress, visuals="off")
    result = {"status": "running", "pptx": str(target), "source": str(source), "slide_count": len(pages),
              "title": title, "mode": mode, "model": config.public_config(), "work_dir": str(work),
              "generated_pages": [], "cached_pages": [], "preserved_pages": [], "warnings": [], "model_calls": 0}
    edits, previous_notes = {}, ""
    active_indices = {page["index"] for page in active}
    result["preserved_pages"] = [page["index"] for page in pages if page["index"] not in active_indices]
    try:
        for position, page in enumerate(active):
            index, raw = page["index"], page["notes"]
            result["current_page"] = index
            result["warnings"].extend(f"第 {index} 页：{warning}" for warning in page["warnings"])
            tokens = _tokens(raw)
            slots = [i for i, token in enumerate(tokens) if token["kind"] == "text" and token["value"].strip()]
            if mode == "missing" and slots:
                result["preserved_pages"].append(index)
                previous_notes = _speech(raw)
                continue
            if not slots and any(token["kind"] == "control" and re.match(r"\[\s*(next|pause)", token["value"], re.I) for token in tokens):
                result["preserved_pages"].append(index)
                result["warnings"].append(f"第 {index} 页是仅含停顿/分步的空口播，按原结构保留")
                previous_notes = ""
                continue
            if not slots:
                if not page["material"]:
                    raise ValueError(f"第 {index} 页缺少可读文字、表格/图数据和原讲稿，不能编造 Notes；请先补充图注或原讲稿")
                prefix = "\n" if raw and not raw.endswith(("\n", "\r")) else ""
                tokens.append({"kind": "text", "value": prefix})
                slots = [len(tokens) - 1]
            completed, fresh = [], False
            for slot_number, token_index in enumerate(slots, 1):
                old_text = tokens[token_index]["value"].strip()
                source_id = f"ppt_slide_{index:03d}"
                evidence = {"slide_title": page["title"], "readable_objects": page["material"],
                            "original_speech_segment": old_text,
                            "scope": f"仅增强第 {slot_number}/{len(slots)} 个原讲稿段；完整页面仅作为事实依据，不重复其他段"}
                sources = [{"id": source_id, "locator": f"PPT 第 {index} 页，第 {slot_number} 段", "text": json.dumps(evidence, ensure_ascii=False)}]
                before = contexts[position - 1] if position else None
                after = contexts[position + 1] if position + 1 < len(contexts) else None
                prior = "\n".join([previous_notes, *completed]).strip()
                constraint = (requirements + "\n本任务仅生成或完善现有 PPT 的口播 Notes，不改变页面内容。"
                    "以可读页面文字、表格/图数据及本段原讲稿为事实依据；无法提取的图片内容、箭头含义不得猜测。"
                    "原讲稿若有局部段落，只增强当前这一段，不提前重复同页其他段。"
                    "原有分步、停顿、显隐与注释由程序精确保留，不在讲稿中复述控制词或编辑者注释。")
                target_words = max(20, round(notes_words / len(slots))) if notes_words is not None else None
                if target_words is not None:
                    constraint += f" 本页全部段落合计目标约 {notes_words} 字；当前调用只写本段，目标约 {target_words} 字。"
                key = _digest({"job": signature, "page": index, "slot": slot_number, "evidence": evidence,
                               "previous": before, "next": after, "prior_notes": prior, "requirements": constraint})
                cache = work / "segments" / (key + ".json")
                stored = _load_json(cache)
                cached = stored.get("origin") == "llm" and stored.get("signature") == key and isinstance(stored.get("notes"), str)
                if cached:
                    cached = stored.get("sha256") == _digest(stored["notes"])
                if cached:
                    try:
                        text = validate_notes(stored["notes"])
                    except ValueError:
                        cached = False
                if cached:
                    progress(f"Notes 第 {index} 页 {slot_number}/{len(slots)} 段：复用已验证的模型讲稿")
                else:
                    progress(f"Notes 第 {index} 页 {slot_number}/{len(slots)} 段：调用 {config.provider}/{config.model}")
                    result["model_calls"] += 1
                    text = planner.generate_notes(outline, contexts[position], sources, audience=audience,
                        language=language, requirements=constraint, previous_slide=before, next_slide=after,
                        previous_notes=prior, notes_words=target_words)
                    text = validate_notes(text)
                    _write_json(cache, {"origin": "llm", "signature": key, "notes": text, "sha256": _digest(text)})
                    fresh = True
                tokens[token_index]["value"] = _replace_text(tokens[token_index]["value"], text)
                completed.append(text)
            edited = "".join(token["value"] for token in tokens)
            # Recheck control sequence and comment bytes before publishing prose.
            original_protected = _protected_structure(raw)
            new_protected = _protected_structure(edited)
            if original_protected != new_protected:
                raise RuntimeError(f"第 {index} 页 Notes 控制结构校验失败，未保存")
            edits[index] = edited
            result["generated_pages" if fresh else "cached_pages"].append(index)
            previous_notes = "\n".join(completed)
            _write_json(work / "result.json", result)
        if _file_hash(source) != source_hash:
            raise RuntimeError("源 PPT 已改变，未发布基于旧内容的 Notes；请用最新原稿重新运行")
        saved = save_ppt_notes(source, edits, target)
        result.update(saved, status="complete")
        result.pop("current_page", None)
        _write_json(work / "published.json", {"pptx": str(target), "sha256": _file_hash(target), "source": str(source)})
        review = work / "notes_review.md"
        lines = [f"# {title}\n", f"模式：{mode}；模型：{config.provider}/{config.model}\n"]
        for page in pages:
            lines.append(f"\n## 第 {page['index']} 页：{page['title']}\n\n{edits.get(page['index'], page['notes'])}\n")
        review.write_text("\n".join(lines), encoding="utf-8")
        result["notes_review"] = str(review)
        result["notes_char_counts"] = [len(_speech(edits.get(page["index"], page["notes"]))) for page in pages]
        _write_json(work / "result.json", result)
        return result
    except Exception as error:
        result.update(status="failed", error=str(error))
        _write_json(work / "result.json", result)
        raise
