"""Validate every AI artifact before it reaches the PPT renderer or TTS pipeline."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable
import uuid

from .llm import LLMClient, LLMError, StructuredOutputError
from .content_contract import page_text_limits
from .prompts import generation_system_prompt, adaptive_notes_prompt, digest_prompt, outline_prompt, slide_prompt, learning_units_prompt
from .outline_detail import OUTLINE_DETAILS, source_steps, validate_step_coverage, validate_unit_coverage

LAYOUTS = {"cover", "content", "two_column", "section", "closing"}
SLIDE_TYPES = {"title", "agenda", "transition", "content", "conclusion", "thankyou"}
VISUAL_KINDS = {"architecture", "flow", "sequence", "comparison", "image", "none"}


def _text(value: Any, field: str, minimum: int = 1, maximum: int = 5000) -> str:
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        length = len(value.strip()) if isinstance(value, str) else '非文本'
        raise ValueError(f"{field} 必须是长度 {minimum}–{maximum} 的文本，当前长度 {length}；"
                         "英文每个字母、数字、空格与符号均计 1 字符，不能按词数计算")
    return value.strip()


def _texts(value: Any, field: str, minimum: int = 1, maximum: int = 8, chars: int = 150) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field} 必须是包含 {minimum}–{maximum} 条文本的数组")
    errors, result = [], []
    if not minimum <= len(value) <= maximum:
        errors.append(f"{field} 必须是包含 {minimum}–{maximum} 条文本的数组，当前 {len(value)} 条")
    for index, item in enumerate(value):
        try:
            result.append(_text(item, field, maximum=chars))
        except ValueError as exc:
            errors.append(f"{exc}（位置 {field}[{index}]，最多 {chars} 字符）")
    if errors:
        raise ValueError('\n'.join(errors))
    return result


def _refs(value: Any, source_ids: set[str], field: str = "source_refs") -> list[str]:
    allowed = json.dumps(sorted(source_ids), ensure_ascii=False)
    hint = f"允许的资料 id：{allowed}；使用其中实际引用的 id 组成非空数组并去重"
    if not isinstance(value, list) or not value:
        raise ValueError(f"{field} 必须是非空文本数组，当前值：{json.dumps(value, ensure_ascii=False)}。{hint}")
    refs = []
    for item in value:
        try:
            ref = _text(item, field, maximum=500)
        except ValueError as error:
            raise ValueError(f"{error}。{hint}") from None
        if ref not in source_ids:
            raise ValueError(f"{field} 包含不存在的资料 id：{json.dumps(ref, ensure_ascii=False)}。{hint}")
        if ref not in refs:
            refs.append(ref)
    return refs


def validate_learning_units(value, source_ids):
    if not isinstance(value, list) or not 1 <= len(value) <= 100:
        raise ValueError('learning_units 必须包含 1–100 个来源支持的独立讲解单元')
    result, ids = [], set()
    for unit in value:
        if not isinstance(unit, dict):
            raise ValueError('讲解单元必须是对象')
        unit_id = _text(unit.get('id'), 'learning_unit.id', maximum=40)
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]*', unit_id) or unit_id in ids:
            raise ValueError('讲解单元 id 必须是唯一英文标识')
        ids.add(unit_id)
        result.append({'id': unit_id, 'title': _text(unit.get('title'), 'learning_unit.title', maximum=100),
            'objective': _text(unit.get('objective'), 'learning_unit.objective', maximum=200),
            'facts': _texts(unit.get('facts'), 'learning_unit.facts', maximum=4, chars=200),
            'source_refs': _refs(unit.get('source_refs'), source_ids, 'learning_unit.source_refs')})
    return result


def validate_outline(data: dict[str, Any], source_ids: set[str], slide_count: int | None = None,
                     template: dict[str, Any] | None = None) -> dict[str, Any]:
    title = _text(data.get("title"), "title", maximum=150)
    slides = data.get("slides")
    if not isinstance(slides, list) or not 1 <= len(slides) <= 100:
        raise ValueError("slides 必须包含 1–100 页")
    if slide_count is not None and len(slides) != slide_count:
        raise ValueError(f"slides 必须恰好包含 {slide_count} 页，当前 {len(slides)} 页")
    learning_units = validate_learning_units(data['learning_units'], source_ids) if 'learning_units' in data else None
    unit_ids = {unit['id'] for unit in learning_units or []}
    clean = []
    for index, slide in enumerate(slides, 1):
        if not isinstance(slide, dict) or type(slide.get("index")) is not int or slide["index"] != index:
            raise ValueError("slides 的 index 必须从 1 连续编号")
        if slide.get("layout") not in LAYOUTS:
            raise ValueError("layout 只能是 cover/content/two_column/section/closing")
        if template and slide.get("layout") not in template.get("available_layouts", LAYOUTS):
            raise ValueError("layout 必须存在于模板 available_layouts 中")
        if slide.get("slide_type") not in SLIDE_TYPES:
            raise ValueError("slide_type 无效")
        item = {"index": index, "title": _text(slide.get("title"), "slide.title", maximum=100),
                      "content_points": _texts(slide.get("content_points"), "content_points", chars=150,
                          minimum=0 if slide['slide_type'] in {'title', 'transition', 'thankyou'} else 1),
                      "layout": slide["layout"], "slide_type": slide["slide_type"],
                      "source_refs": _refs(slide.get("source_refs"), source_ids)}
        if "visual_kind" in slide:
            if slide["visual_kind"] not in VISUAL_KINDS:
                raise ValueError("visual_kind 必须是 architecture/flow/sequence/comparison/image/none")
            if slide["visual_kind"] != "none" and slide["layout"] != "content":
                raise ValueError(f"第 {index} 页 visual_kind={slide['visual_kind']} 与 layout={slide['layout']} 冲突；"
                                 "图示型大纲页需要 layout=content。若使用原生 two_column 文字栏，visual_kind 必须为 none")
            item.update(visual_kind=slide["visual_kind"], visual_goal=_text(slide.get("visual_goal", ""), "visual_goal", minimum=0, maximum=160))
        if 'learning_unit_ids' in slide:
            item['learning_unit_ids'] = ([] if slide['slide_type'] != 'content' and slide['learning_unit_ids'] == [] else
                                         _refs(slide['learning_unit_ids'], unit_ids, 'learning_unit_ids'))
        clean.append(item)
    result = {"title": title, "slides": clean}
    if learning_units is not None:
        result['learning_units'] = learning_units
    return result


def _asset_registry(assets) -> dict[str, dict[str, Any]]:
    if assets is None:
        return {}
    if isinstance(assets, dict):
        return {key: {"id": key, **value} for key, value in assets.items() if isinstance(value, dict)}
    return {item["id"]: item for item in assets if isinstance(item, dict) and isinstance(item.get("id"), str)}


def validate_visual(data: Any, source_ids: set[str], assets=None) -> dict[str, Any]:
    if not isinstance(data, dict) or data.get("kind") not in VISUAL_KINDS:
        raise ValueError("visual 必须为含有效 kind 的对象")
    kind = data["kind"]
    if kind == "none":
        return {"kind": "none", "caption": _text(data.get("caption", ""), "visual.caption", minimum=0, maximum=80)}
    def field(callback, path):
        try:
            return callback()
        except ValueError as exc:
            raise StructuredOutputError(str(exc), (path,)) from None
    result = {"kind": kind, "title": field(lambda: _text(data.get("title", ""), "visual.title", minimum=0, maximum=30), 'visual.title'),
              "caption": field(lambda: _text(data.get("caption", ""), "visual.caption", minimum=0, maximum=80), 'visual.caption'),
              "source_refs": field(lambda: _refs(data.get("source_refs"), source_ids, "visual.source_refs"), 'visual.source_refs')}
    if kind in {"architecture", "flow", "sequence"}:
        nodes, edges = data.get("nodes"), data.get("edges")
        if not isinstance(nodes, list) or not 2 <= len(nodes) <= 6:
            count = len(nodes) if isinstance(nodes, list) else '非数组'
            connections = len(edges) if isinstance(edges, list) else '非数组'
            raise ValueError(f"visual.nodes 需要 2–6 个有意义的节点，当前 {count} 个节点、{connections} 条连线（连线最多 8 条）。"
                             "请重构图示：参与实体作为节点，实体间的通道、消息或关系作为连线，"
                             "不要为每条关系额外添加中间节点。名称、方向和含义须在连线标签或 caption 中完整保留。")
        if kind == "sequence" and len(nodes) > 4:
            raise ValueError("sequence 最多 4 个参与者，复杂交互请拆页")
        clean_nodes, ids = [], set()
        for node in nodes:
            if not isinstance(node, dict):
                raise ValueError("visual.node 必须有 id/label")
            node_id = _text(node.get("id"), "visual.node.id", maximum=40)
            if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]*', node_id) or node_id in ids:
                raise ValueError("visual.node.id 需为唯一英文字母开头的标识符")
            ids.add(node_id)
            if kind == "sequence" and node.get("detail"):
                raise ValueError("sequence 节点不放 detail，详细解释放 Notes")
            clean_nodes.append({"id": node_id, "label": _text(node.get("label"), "visual.node.label", maximum=16),
                                "detail": _text(node.get("detail", ""), "visual.node.detail", minimum=0, maximum=40)})
        if not isinstance(edges, list) or not 1 <= len(edges) <= 8:
            count = len(edges) if isinstance(edges, list) else '非数组'
            raise ValueError(f"visual.edges 需要 1–8 条真实关系/交互，当前 {count} 条。"
                             "参与实体作为节点，通道或消息直接作为实体间的连线，避免用中间节点把一条关系拆成两条；"
                             "名称、方向和含义须在连线标签或 caption 中完整保留，不能只画装饰方框。")
        if kind == "sequence" and len(edges) > 6:
            raise ValueError("sequence 最多 6 条交互，复杂交互请拆页")
        clean_edges, edge_errors = [], []
        for index, edge in enumerate(edges):
            if not isinstance(edge, dict) or edge.get("from") not in ids or edge.get("to") not in ids:
                edge_errors.append(f"visual.edges[{index}] 的 from/to 必须引用已有节点 id")
                continue
            if edge["from"] == edge["to"]:
                edge_errors.append(f"visual.edges[{index}] 需要连接两个不同节点，不支持自环：{edge['from']}。"
                                   "保持稳定、等待或本地检查等内部行为不要伪装成双方消息；"
                                   "将该行为及其条件完整保留到 caption 或简短 bullets，详细说明放 Notes；不要编造另一端或新增交互。")
            try:
                label = _text(edge.get('label'), f'visual.edge.label（edges[{index}]）', maximum=24)
            except ValueError as exc:
                edge_errors.append(f"{exc}。连接标签最多 24 字符；精简动作标签，"
                                   "将完整信号枚举、前提和解释移到 caption 或节点 detail（sequence 节点不放 detail），完整保留全部事实。")
                continue
            clean_edges.append({"from": edge["from"], "to": edge["to"],
                                "label": label})
        if edge_errors:
            raise StructuredOutputError('\n'.join(edge_errors), ('visual.edges', 'visual.caption'))
        result.update(nodes=clean_nodes, edges=clean_edges)
    elif kind == "comparison":
        columns = data.get("columns")
        if not isinstance(columns, list) or len(columns) != 2:
            raise ValueError("comparison visual 必须有两栏 columns")
        result["columns"] = []
        for column in columns:
            if not isinstance(column, dict):
                raise ValueError("comparison column 必须有 title/items")
            result["columns"].append({"title": _text(column.get("title"), "visual.column.title", maximum=20),
                                      "items": _texts(column.get("items"), "visual.column.items", maximum=3, chars=28)})
    else:
        asset_id = _text(data.get("asset_id"), "visual.asset_id", maximum=80)
        record = _asset_registry(assets).get(asset_id)
        if not record:
            raise ValueError("visual.asset_id 不在本次已验证素材白名单中，不能使用模型编写的路径或 URL")
        if not set(record.get("source_refs", [])) & set(result["source_refs"]):
            raise ValueError("图片素材与 visual.source_refs 没有共同来源，不能冒充本页依据")
        result["asset_id"] = asset_id
    return result


def validate_template_content(slide: dict[str, Any], template: dict[str, Any] | None) -> dict[str, Any]:
    """Reject oversize content before render, so the LLM can perform bounded repair."""
    if not template:
        return slide
    errors = []
    if slide["layout"] not in template.get("available_layouts", LAYOUTS):
        errors.append("layout 必须存在于模板 available_layouts 中")
    limits = dict(template.get("limits", {}))
    limits.update(limits.get("layout_limits", {}).get(slide["layout"], {}))
    for field, key in (("title", "title_chars"), ("subtitle", "subtitle_chars")):
        maximum = limits.get(key)
        if maximum is not None and len(slide.get(field, "")) > maximum:
            errors.append(f"{field} 超出模板容量，最多 {maximum} 字符，当前 {len(slide.get(field, ''))}")
    maximum = limits.get("max_bullets")
    if maximum is not None and len(slide["bullets"]) > maximum:
        errors.append(f"bullets 超出模板容量，最多 {maximum} 条，当前 {len(slide['bullets'])}")
    maximum = limits.get("bullet_chars")
    if maximum is not None and any(len(bullet) > maximum for bullet in slide["bullets"]):
        errors.append(f"每条 bullet 超出模板容量，最多 {maximum} 字符")
    maximum = limits.get("bullet_chars_total", limits.get(f"{slide['layout']}_bullet_chars_total"))
    if maximum is not None and len(" · ".join(slide["bullets"])) > maximum:
        errors.append(f"{slide['layout']} 页 bullets 合计（含分隔符）最多 {maximum} 字符")
    maximum = limits.get("subtitle_and_bullets_chars_total")
    if maximum is not None and len(" · ".join(([slide.get("subtitle", "")] if slide.get("subtitle") else []) + slide["bullets"])) > maximum:
        errors.append(f"{slide['layout']} 页副标题与 bullets 合计最多 {maximum} 字符")
    maximum = limits.get("max_columns")
    if maximum is not None and len(slide["columns"]) > maximum:
        errors.append(f"columns 超出模板容量，最多 {maximum} 栏")
    for column in slide["columns"]:
        title_max = limits.get("column_title_chars", limits.get("subtitle_chars"))
        if title_max is not None and len(column["title"]) > title_max:
            errors.append(f"每个 column.title 最多 {title_max} 字符")
        maximum = limits.get("column_bullets")
        if maximum is not None and len(column["bullets"]) > maximum:
            errors.append(f"每个 column 最多 {maximum} 条 bullets")
        maximum = limits.get("column_bullet_chars")
        if maximum is not None and any(len(bullet) > maximum for bullet in column["bullets"]):
            errors.append(f"每条 column.bullet 最多 {maximum} 字符")
    if errors:
        raise ValueError('\n'.join(errors))
    return slide


def validate_notes(value: Any, minimum: int = 1) -> str:
    notes = _text(value, "notes", minimum=minimum, maximum=15000)
    if re.search(r"\[(?:skip|next|dur\s*=|pause\s*=|avatar\s*=|step\s*=)", notes, re.I):
        raise ValueError("notes 不允许包含流水线控制标记")
    if re.search(r"(^|\n)\s*(?:#|[-*]\s|\d+[.)、]\s)|```", notes):
        raise ValueError("notes 应是可直接配音的连续纯文本，不要 Markdown、编号列表或代码围栏")
    return notes


def validate_slide_content(data: dict[str, Any], source_ids: set[str], expected: dict[str, Any],
                           assets=None, template=None) -> dict[str, Any]:
    errors, repair_paths = [], set()
    def check(callback, fallback, paths=()):
        try:
            return callback()
        except (ValueError, TypeError) as exc:
            errors.append(str(exc))
            repair_paths.update(getattr(exc, 'repair_paths', ()) or paths)
            return fallback
    if type(data.get("index")) is not int or data["index"] != expected["index"]:
        errors.append("index 必须与当前大纲页一致")
        repair_paths.add('index')
    if data.get("layout") != expected["layout"] or data.get("slide_type") != expected["slide_type"]:
        errors.append("layout 和 slide_type 必须保持当前大纲的值")
        repair_paths.update(('layout', 'slide_type'))
    refs = check(lambda: _refs(data.get("source_refs"), source_ids), [], ('source_refs',))
    raw_visual = data.get('visual')
    visual = check(lambda: validate_visual(raw_visual, set(refs), assets), None, ('visual',)) if raw_visual is not None else None
    # Capacity does not depend on the diagram already passing validation.
    has_visual = isinstance(raw_visual, dict) and raw_visual.get('kind') not in (None, 'none')
    capacity = page_text_limits(expected['layout'], raw_visual.get('kind') if isinstance(raw_visual, dict) else None, template)
    if has_visual and expected["layout"] != "content":
        errors.append("有图示或来源图片的页面使用 content 版式，封面/双栏/过渡保持原模板")
        repair_paths.add('visual')
    columns = data.get("columns", [])
    if not isinstance(columns, list):
        errors.append("columns 必须是数组")
        repair_paths.add('columns')
        columns = []
    clean_columns = []
    if expected["layout"] == "two_column":
        if data.get("bullets") or data.get("subtitle"):
            errors.append("two_column 的顶层 bullets 必须为 []、subtitle 必须为空，全部正文放入 columns")
            repair_paths.update(('bullets', 'subtitle', 'columns'))
        if len(columns) != 2:
            errors.append("two_column 页必须有恰好两项 columns")
            repair_paths.add('columns')
        for column in columns:
            if not isinstance(column, dict):
                errors.append("每个 column 必须有 title 和 bullets")
                repair_paths.add('columns')
                continue
            clean_columns.append({"title": check(lambda: _text(column.get("title"), "column.title", maximum=60), '', ('columns',)),
                                  "bullets": check(lambda: _texts(column.get("bullets"), "column.bullets", maximum=5, chars=150), [], ('columns',))})
    elif columns:
        errors.append("只有 two_column 版式应填写 columns")
        repair_paths.add('columns')
    if expected["layout"] == "section" and data.get("subtitle"):
        errors.append("section 的 subtitle 必须为空，章节说明只放简短 bullets，避免模板内容互相覆盖")
        repair_paths.add('subtitle')
    # Brief layouts may be complete with a title/subtitle alone. The renderer
    # already supports this, and their generation rules prohibit filler copy.
    result = {"index": expected["index"], "title": check(lambda: _text(data.get("title"), "title", maximum=capacity['title_chars']), '', ('title',)),
            "subtitle": check(lambda: _text(data.get("subtitle", ""), "subtitle", minimum=0, maximum=capacity['subtitle_chars']), '', ('subtitle',)),
            "bullets": check(lambda: _texts(data.get("bullets"), "bullets", minimum=capacity['min_bullets'],
                              maximum=capacity['max_bullets'], chars=capacity['bullet_chars']), [], ('bullets',)),
            "columns": clean_columns, "source_refs": refs,
            "layout": expected["layout"], "slide_type": expected["slide_type"]}
    if visual is not None:
        result["visual"] = visual
    check(lambda: validate_template_content(result, template), result, ('title', 'subtitle', 'bullets', 'columns'))
    if errors:
        # Parent replacements subsume child paths; never patch both separately.
        paths = {path for path in repair_paths if not any(path.startswith(parent + '.') for parent in repair_paths)}
        raise StructuredOutputError('\n'.join(dict.fromkeys(errors)), paths)
    return result


def validate_slide(data: dict[str, Any], source_ids: set[str], expected: dict[str, Any],
                   notes_min_chars: int = 60, assets=None) -> dict[str, Any]:
    return {**validate_slide_content(data, source_ids, expected, assets),
            "notes": validate_notes(data.get("notes"), notes_min_chars)}


class Planner:
    def __init__(self, client: LLMClient, *, max_source_chars: int = 60000,
                 progress: Callable[[str], Any] | None = None, assets=None, visuals: str = "auto",
                 content_validator: Callable[[dict[str, Any]], Any] | None = None, rejected_dir=None):
        if not 4000 <= max_source_chars <= 1000000:
            raise ValueError("max_source_chars 必须在 4000–1000000 之间")
        self.client = client
        if visuals not in {"auto", "off"}:
            raise ValueError("visuals 必须为 auto 或 off")
        self.assets = list(_asset_registry(assets).values())
        self.visuals = visuals
        self.content_validator = content_validator
        self.rejected_dir = Path(rejected_dir) if rejected_dir is not None else None
        self.max_source_chars = max_source_chars
        self.progress = progress or (lambda message: None)
        if progress is not None and isinstance(client, LLMClient):
            client.progress = self.progress

    def _validate_content(self, data, source_ids, expected, template):
        try:
            return self._checked_content(data, source_ids, expected, template)
        except (ValueError, TypeError) as exc:
            if self.rejected_dir is not None:
                try:
                    self.rejected_dir.mkdir(parents=True, exist_ok=True)
                    path = self.rejected_dir / f"content-{expected['index']:03d}-{uuid.uuid4().hex[:8]}.json"
                    path.write_text(json.dumps({'status': 'rejected', 'index': expected['index'],
                        'error': str(exc), 'candidate': data}, ensure_ascii=False, indent=2), encoding='utf-8')
                except OSError:
                    self.progress('未通过校验的草稿暂时无法保存，继续模型修复')
            raise

    def _checked_content(self, data, source_ids, expected, template):
        result = validate_slide_content(data, source_ids, expected, self.assets, template)
        if self.visuals == "off":
            if result.get("visual", {}).get("kind") not in (None, "none"):
                raise ValueError("本次 visuals=off，请以完整文字和原模板表达内容，不输出 visual")
            result.pop("visual", None)
        elif expected.get("visual_kind") not in (None, "none"):
            if result.get("visual", {}).get("kind") != expected["visual_kind"]:
                raise ValueError("本页大纲已指定 visual_kind，必须生成对应 visual，不能退回普通 bullets 或装饰图")
        if self.content_validator is not None:
            self.content_validator(result)
        return result

    @staticmethod
    def _sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not sources:
            raise ValueError("没有可用于生成的资料正文")
        ids = set()
        for source in sources:
            if not isinstance(source, dict):
                raise ValueError("资料必须是含 id/text 的对象")
            source_id = _text(source.get("id"), "source.id", maximum=500)
            if source_id in ids:
                raise ValueError("资料 id 重复")
            ids.add(source_id)
            _text(source.get("text"), "source.text", maximum=100000000)
        return sources

    def summarize_source(self, source: dict[str, Any], *, target_chars: int = 2000) -> dict[str, Any]:
        def validate(data: dict[str, Any]) -> dict[str, Any]:
            return {"summary": _text(data.get("summary"), "summary", maximum=target_chars)}
        result = self.client.generate_json(generation_system_prompt(), digest_prompt(source, target_chars), validate)
        return {**source, "text": result["summary"], "summarized": True}

    def summarize_sources(self, sources: list[dict[str, Any]], max_chars: int | None = None) -> list[dict[str, Any]]:
        """Hierarchical summaries consume ALL input; no front-of-document truncation."""
        budget = max_chars or self.max_source_chars
        working = [dict(source) for source in self._sources(sources)]
        for level in range(5):
            size = sum(len(source["text"]) + len(source["id"]) + len(str(source.get("locator", ""))) + 60 for source in working)
            if size <= budget:
                return working
            if level == 4:
                raise LLMError("资料摘要仍超出上下文预算；请增大 max_source_chars 或分批处理资料")
            overhead = sum(len(source["id"]) + len(str(source.get("locator", ""))) + 60 for source in working)
            if overhead + len(working) * 120 >= budget:
                raise LLMError("资料分段数量超出上下文预算；请增大 max_source_chars 或合并输入资料")
            ratio = min(0.45, (budget - overhead) / max(1, size - overhead) * 0.75)
            revised = []
            for i, source in enumerate(working, 1):
                text = source["text"]
                if len(text) <= 160:
                    revised.append(source)
                    continue
                chunks = [text[pos:pos + budget // 2] for pos in range(0, len(text), budget // 2)]
                parts = []
                for j, chunk in enumerate(chunks, 1):
                    self.progress(f"资料摘要：第 {level + 1} 轮，资料 {i}/{len(working)}，片段 {j}/{len(chunks)}")
                    summarized = self.summarize_source({**source, "text": chunk}, target_chars=max(120, int(len(chunk) * ratio)))
                    parts.append(summarized["text"])
                revised.append({**source, "text": "\n".join(parts), "summarized": True})
            working = revised
        raise AssertionError("unreachable")

    def generate_outline(self, sources: list[dict[str, Any]], *, topic: str = "", audience: str = "",
                         language: str = "zh-CN", slide_count: int | None = 10, requirements: str = "",
                         template: dict[str, Any] | None = None, outline_detail: str = "detailed",
                         learning_units: list[dict[str, Any]] | None = None,
                         learning_units_ready: Callable[[list[dict[str, Any]]], Any] | None = None) -> dict[str, Any]:
        if slide_count is not None and (type(slide_count) is not int or not 1 <= slide_count <= 100):
            raise ValueError("slide_count 必须为 1–100，或使用 None 按内容自动决定")
        sources = self._sources(sources)
        if outline_detail not in OUTLINE_DETAILS:
            raise ValueError("outline_detail 必须为 detailed 或 compact")
        units = source_steps(sources)
        if outline_detail == 'detailed' and slide_count is None and len(units) > 100:
            raise ValueError("资料的独立编号步骤超过 100 页上限，请拆分资料或选择简洁概览")
        compact = self.summarize_sources(sources)
        if outline_detail == 'detailed' and slide_count is None:
            if learning_units is None:
                self.progress('详细教学：先识别来源中的独立讲解单元')
                unit_prompt = learning_units_prompt(compact, topic=topic, audience=audience, language=language,
                                                    requirements=requirements, steps=units)
                learning_units = self.client.generate_json(generation_system_prompt(), unit_prompt,
                    lambda value: {'learning_units': validate_learning_units(value.get('learning_units'), {s['id'] for s in sources})})['learning_units']
            learning_units = validate_learning_units(learning_units, {s['id'] for s in sources})
            if learning_units_ready is not None:
                learning_units_ready(learning_units)
            self.progress(f'详细教学：识别到 {len(learning_units)} 个独立讲解单元，再规划页面')
        else:
            learning_units = None
        self.progress("正在调用大模型生成 PPT 大纲（按内容自动决定页数）" if slide_count is None else
                      f"正在调用大模型生成 PPT 大纲（固定 {slide_count} 页）")
        prompt = outline_prompt(compact, topic=topic, audience=audience, language=language,
                                slide_count=slide_count, requirements=requirements, template=template or {},
                                visuals=self.visuals, assets=self.assets, outline_detail=outline_detail,
                                step_units=units, learning_units=learning_units)
        def validate(data):
            # Comparison describes two semantic sides, not a template slot family.
            # Canonicalize the common model alias only when the content slot exists.
            if isinstance(data.get('slides'), list) and 'content' in (template or {}).get('available_layouts', LAYOUTS):
                data = {**data, 'slides': [dict(page, layout='content')
                    if isinstance(page, dict) and page.get('layout') == 'two_column' and page.get('visual_kind') == 'comparison'
                    else page for page in data['slides']]}
            if learning_units is not None:
                data = {**data, 'learning_units': learning_units}
            outline = validate_outline(data, {s["id"] for s in sources}, slide_count, template)
            validate_step_coverage(outline, sources, detail=outline_detail, slide_count=slide_count)
            validate_unit_coverage(outline, required=learning_units is not None)
            return outline
        return self.client.generate_json(generation_system_prompt(), prompt, validate)

    def generate_slide(self, outline: dict[str, Any], slide: dict[str, Any], sources: list[dict[str, Any]], *,
                       audience: str = "", language: str = "zh-CN", notes_words: int | None = 180,
                       template: dict[str, Any] | None = None, requirements: str = "") -> dict[str, Any]:
        if notes_words is not None and (type(notes_words) is not int or not 60 <= notes_words <= 3000):
            raise ValueError("notes_words 必须为 60–3000，或使用 None 按内容自适应")
        content = self.generate_slide_content(outline, slide, sources, audience=audience, language=language,
                                               template=template, requirements=requirements)
        return {**content, "notes": self.generate_notes(outline, content, sources, audience=audience,
            language=language, requirements=requirements, notes_words=notes_words)}

    def generate_slide_content(self, outline: dict[str, Any], slide: dict[str, Any], sources: list[dict[str, Any]], *,
                               audience: str = "", language: str = "zh-CN", template: dict[str, Any] | None = None,
                               requirements: str = "") -> dict[str, Any]:
        sources = self._sources(sources)
        refs = _refs(slide.get("source_refs"), {source["id"] for source in sources})
        selected = [source for source in sources if source["id"] in refs]
        compact = self.summarize_sources(selected)
        self.progress(f"正在生成第 {slide['index']}/{len(outline['slides'])} 页展示内容")
        prompt = slide_prompt(outline, slide, compact, audience=audience, language=language,
                              template=template or {}, requirements=requirements,
                              visuals=self.visuals, assets=self.assets)
        return self.client.generate_json(generation_system_prompt(), prompt, lambda data:
            self._validate_content(data, {source["id"] for source in selected}, slide, template))

    def generate_notes(self, outline: dict[str, Any], slide: dict[str, Any], sources: list[dict[str, Any]], *,
                       audience: str = "", language: str = "zh-CN", requirements: str = "",
                       previous_slide: dict[str, Any] | None = None, next_slide: dict[str, Any] | None = None,
                       previous_notes: str = "", notes_words: int | None = None) -> str:
        # Existing-PPT control segments can have a smaller share of a page target.
        if notes_words is not None and (type(notes_words) is not int or not 1 <= notes_words <= 3000):
            raise ValueError("notes_words 必须为 1–3000，或使用 None 按内容自适应")
        sources = self._sources(sources)
        content = validate_slide_content(slide, {source["id"] for source in sources}, slide, self.assets)
        selected = [source for source in sources if source["id"] in content["source_refs"]]
        compact = self.summarize_sources(selected)
        self.progress(f"正在根据第 {slide['index']}/{len(outline['slides'])} 页实际内容独立生成讲稿")
        prompt = adaptive_notes_prompt(outline, content, compact, audience=audience, language=language,
            requirements=requirements, previous_slide=previous_slide, next_slide=next_slide,
            previous_notes=previous_notes, notes_words=notes_words)
        minimum = (max(1, min(120, notes_words // 2)) if content["slide_type"] == "content" else 20) if notes_words is not None else 1
        def validate(data: dict[str, Any]) -> dict[str, Any]:
            return {"notes": validate_notes(data.get("notes"), minimum),
                    "source_refs": _refs(data.get("source_refs"), {source["id"] for source in selected})}
        return self.client.generate_json(generation_system_prompt(notes=True), prompt, validate)["notes"]

    def generate_slides(self, outline: dict[str, Any], sources: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
        notes_words = kwargs.get("notes_words", 180)
        if notes_words is not None and (type(notes_words) is not int or not 60 <= notes_words <= 3000):
            raise ValueError("notes_words 必须为 60–3000，或使用 None 按内容自适应")
        checked = validate_outline(outline, {source["id"] for source in self._sources(sources)}, template=kwargs.get("template"))
        content_kwargs = {key: value for key, value in kwargs.items() if key != "notes_words"}
        contents = [self.generate_slide_content(checked, slide, sources, **content_kwargs) for slide in checked["slides"]]
        notes_kwargs = {key: value for key, value in content_kwargs.items() if key != "template"}
        slides = []
        for position, content in enumerate(contents):
            notes = self.generate_notes(checked, content, sources, **notes_kwargs, notes_words=notes_words,
                previous_slide=contents[position - 1] if position else None,
                next_slide=contents[position + 1] if position + 1 < len(contents) else None,
                previous_notes=slides[-1]["notes"] if slides else "")
            slides.append({**content, "notes": notes})
        return slides
