"""Validated, source-grounded visual data rendered as native editable objects.

The schema carries facts and relations only. Geometry is deterministic; model
output cannot supply executable SVG, HTML, arbitrary URLs, or filesystem paths.
"""
from __future__ import annotations

import math
from pathlib import Path
import re
import unicodedata

from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches, Pt
from .content_contract import visual_text_limits, source_image_text_limits


KINDS = ("architecture", "flow", "sequence", "comparison", "image", "none")
VISUAL_LIMITS = {"kinds": list(KINDS), "nodes": 6, "edges": 8, "node_label_chars": 16,
                 "node_detail_chars": 40, "edge_label_chars": 24,
                 "visual_page_bullets": 2, "visual_bullet_chars": 40,
                 "image_page_bullets": 4, "image_bullet_chars": 46}


def _text(value, label, maximum, *, empty=True):
    if value is None and empty:
        return ""
    if not isinstance(value, str) or (not empty and not value.strip()) or len(value) > maximum:
        raise ValueError(f"图示 {label} 必须是{'非空' if not empty else ''}文本，最多 {maximum} 字")
    if any(ord(char) < 32 and char not in "\n\t" for char in value):
        raise ValueError(f"图示 {label} 含非法控制字符")
    return value.strip()


def validate_visual(value, assets=None, *, english_only=False):
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("kind") not in KINDS:
        raise ValueError("图示 visual.kind 不受支持")
    kind = value["kind"]
    limits = visual_text_limits(english_only)
    if kind == 'image' and english_only:
        limits['caption_chars'] = source_image_text_limits(True)['caption_chars']
    if kind == "none":
        return None
    refs = value.get("source_refs")
    if not isinstance(refs, list) or not refs or not all(isinstance(v, str) and v.strip() for v in refs):
        raise ValueError("图示必须提供 source_refs，以便核对资料依据")
    result = {"kind": kind, "title": _text(value.get("title", ""), "title", limits['title_chars'] if english_only else 40),
              "caption": _text(value.get("caption", ""), "caption", limits['caption_chars']), "source_refs": list(dict.fromkeys(refs))}
    if kind == "image":
        key = _text(value.get("asset_id"), "asset_id", 150, empty=False)
        if assets is not None:
            record = assets.get(key)
            if record is None:
                raise ValueError(f"图片 asset_id 未登记: {key}")
            path = Path(record.get("path", "") if isinstance(record, dict) else record).expanduser().resolve()
            if not path.is_file() or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}:
                raise ValueError(f"登记的图片文件不可读取: {key}")
        result["asset_id"] = key
    elif kind == "comparison":
        columns = value.get("columns")
        if not isinstance(columns, list) or len(columns) != 2:
            raise ValueError("对比图需要恰好两栏 columns")
        result["columns"] = []
        for column in columns:
            if not isinstance(column, dict) or not isinstance(column.get("items"), list) or not 1 <= len(column["items"]) <= 3:
                raise ValueError("对比图每栏需要 1–3 条 items")
            result["columns"].append({"title": _text(column.get("title"), "column.title", limits['column_title_chars'], empty=False),
                                       "items": [_text(t, "column.items", limits['column_item_chars'], empty=False) for t in column["items"]]})
    else:
        nodes, edges = value.get("nodes"), value.get("edges")
        maximum = 4 if kind == "sequence" else 6
        if not isinstance(nodes, list) or not 2 <= len(nodes) <= maximum:
            raise ValueError(f"图示需要 2–{maximum} 个节点")
        edge_limit = 6 if kind == "sequence" else 8
        if not isinstance(edges, list) or not 1 <= len(edges) <= edge_limit:
            raise ValueError(f"图示需要 1–{edge_limit} 条有方向的连接")
        result["nodes"], identifiers = [], set()
        for node in nodes:
            if not isinstance(node, dict):
                raise ValueError("图示节点必须是对象")
            identifier = _text(node.get("id"), "node.id", 60, empty=False)
            if not re.fullmatch(r"[A-Za-z0-9_-]+", identifier) or identifier in identifiers:
                raise ValueError("图示节点 id 必须唯一且仅含英文字母、数字、下划线、短横线")
            identifiers.add(identifier)
            result["nodes"].append({"id": identifier, "label": _text(node.get("label"), "node.label", limits['node_label_chars'], empty=False),
                                     "detail": _text(node.get("detail", ""), "node.detail", limits['node_detail_chars'])})
        result["edges"] = []
        for edge in edges:
            if not isinstance(edge, dict) or edge.get("from") not in identifiers or edge.get("to") not in identifiers:
                raise ValueError("图示连接引用了不存在的节点")
            if edge["from"] == edge["to"]:
                raise ValueError("图示暂不支持节点自环，请在 Notes 解释该内部行为")
            result["edges"].append({"from": edge["from"], "to": edge["to"], "label": _text(edge.get("label", ""), "edge.label", limits['edge_label_chars'])})
    return result


def asset_path(visual, assets):
    record = assets[visual["asset_id"]]
    return Path(record["path"] if isinstance(record, dict) else record).expanduser().resolve()


def _lines(text, width, size):
    budget = width * 72 / size
    lines = []
    for paragraph in text.split("\n"):
        row, units = "", 0
        for token in re.findall(r"[A-Za-z0-9_./:+-]+|[^A-Za-z0-9_./:+-]", paragraph):
            cost = sum(1 if unicodedata.east_asian_width(char) in "WF" else .56 for char in token)
            if row and units + cost > budget:
                lines.append(row)
                row, units = "", 0
            if cost > budget:
                for char in token:
                    if row and units + .56 > budget:
                        lines.append(row)
                        row, units = "", 0
                    row += char
                    units += .56
                continue
            row += token
            units += cost
        lines.append(row)
    return lines


def caption_height_inches(text, width):
    """The exact caption reservation used by both placement and drawing."""
    return max(.3, len(_lines(text, width - .12, 11.5)) * 11.5 * 1.19 / 72 + .08) if text else 0


def _shape_text(shape, text, *, size=15, color="2B2F36", bold=False, center=False,
                line_height_factor=1.19, vertical_margin=.035):
    frame = shape.text_frame
    frame.clear()
    frame.margin_left = frame.margin_right = Inches(.06)
    frame.margin_top = frame.margin_bottom = Inches(vertical_margin)
    frame.word_wrap = False
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    rows = _lines(text, shape.width / 914400 - .12, size)
    if len(rows) * size * line_height_factor > (shape.height / 914400 - 2 * vertical_margin) * 72 + .5:
        raise ValueError(f"图示文字放不下，请精简标签或拆分图示：{text[:35]}")
    for index, row in enumerate(rows):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.text = row
        paragraph.font.name = "Microsoft YaHei"
        paragraph.font.size = Pt(size)
        paragraph.font.bold = bold
        paragraph.font.color.rgb = RGBColor.from_string(color)
        paragraph.alignment = PP_ALIGN.CENTER if center else PP_ALIGN.LEFT
        paragraph.line_spacing = line_height_factor


def _textbox(slide, text, box, **style):
    x, y, w, h = box
    shape = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    shape.name = "Visual Text"
    _shape_text(shape, text, **style)
    return shape


def _node(slide, node, box):
    x, y, w, h = box
    shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    shape.name = "Visual Node " + node["id"]
    shape.fill.solid()
    shape.fill.fore_color.rgb = RGBColor.from_string("EEF3F9")
    shape.line.color.rgb = RGBColor.from_string("2E70BD")
    shape.line.width = Pt(1.4)
    label_size, detail_size, leading, margin = 15, 12, 1.19, .035
    for candidate in ((15, 12, 1.19, .035), (14, 11, 1.12, .022), (13, 10, 1.1, .02)):
        label_size, detail_size, leading, margin = candidate
        needed = _node_height(node, w, label_size, detail_size, leading, margin)
        if needed <= h + .005:
            break
    else:
        raise ValueError(f"图示节点说明过长，无法完整容纳：{node['label']}（节点可用高度 {h:.2f} 英寸，"
                         f"最小字号仍需 {needed:.2f} 英寸）。若说明已经很短，原因是同一列并列节点过多、"
                         "每个节点分到的高度不足：减少并列节点或拆页，节点细节可移到 caption 或 Notes")
    style = {"line_height_factor": leading, "vertical_margin": margin}
    if node.get("detail"):
        _shape_text(shape, "", size=14)
        label_height = len(_lines(node["label"], w - .2, label_size)) * label_size * leading / 72 + 2 * margin
        _textbox(slide, node["label"], (x + .04, y + .02, w - .08, label_height), size=label_size, bold=True, center=True, **style)
        _textbox(slide, node["detail"], (x + .04, y + label_height + .02, w - .08, h - label_height - .04), size=detail_size, center=True, **style)
    else:
        _shape_text(shape, node["label"], size=label_size, bold=True, center=True, **style)
    return shape


def _node_height(node, width, label_size=15, detail_size=12, leading=1.19, margin=.035):
    if node.get("detail"):
        title = len(_lines(node["label"], width - .2, label_size)) * label_size * leading / 72
        detail = len(_lines(node["detail"], width - .2, detail_size)) * detail_size * leading / 72
        return title + detail + 4 * margin + .04
    return len(_lines(node["label"], width - .12, label_size)) * label_size * leading / 72 + 2 * margin + .02


def _arrow(slide, start, end, label="", label_box=None, *, dashed=False, label_size=11.5):
    shape = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(start[0]), Inches(start[1]), Inches(end[0]), Inches(end[1]))
    shape.name = "Visual Connector"
    shape.line.color.rgb = RGBColor.from_string("266CBD")
    shape.line.width = Pt(1.65)
    line = shape._element.spPr.get_or_add_ln()
    end_marker = OxmlElement("a:tailEnd")
    end_marker.set("type", "triangle")
    line.append(end_marker)
    if dashed:
        from pptx.enum.dml import MSO_LINE_DASH_STYLE
        shape.line.dash_style = MSO_LINE_DASH_STYLE.DASH
    if label:
        if label_box is None:
            left, right = sorted((start[0], end[0]))
            label_box = (left, min(start[1], end[1]) - .32, max(right - left, .85), .3)
        caption = _textbox(slide, label, label_box, size=label_size, center=True, color="34526F")
        caption.name = "Visual Edge Label"
    return shape


def _poly_arrow(slide, points, color="266CBD"):
    builder = slide.shapes.build_freeform(Inches(points[0][0]), Inches(points[0][1]))
    builder.add_line_segments([(Inches(px), Inches(py)) for px, py in points[1:]], close=False)
    shape = builder.convert_to_shape()
    shape.name = "Visual Connector"
    shape.fill.background()
    shape.line.color.rgb = RGBColor.from_string(color)
    shape.line.width = Pt(1.15)
    marker = OxmlElement("a:tailEnd")
    marker.set("type", "triangle")
    shape._element.spPr.get_or_add_ln().append(marker)
    return shape


def _routed_arrow(slide, start, end, label, lane_y, lane_index, *, side_corridor=None):
    """Keep dense bidirectional labels on separate, explicitly routed wires."""
    direction = 1 if (side_corridor[1] if side_corridor else end[0]) > start[0] else -1
    rail = .07 + lane_index * .025
    left_rail, right_rail = start[0] + direction * rail, end[0] - direction * rail
    if side_corridor is not None:
        # Same-column relations must go around the stacked nodes, including
        # any intermediate node. Share the neighbouring label corridor with
        # its cross-column relations so their labels cannot occupy one lane.
        near, far = side_corridor
        left_rail, right_rail = near + direction * rail, far - direction * rail
    points = [start, (left_rail, start[1]), (left_rail, lane_y),
              (right_rail, lane_y), (right_rail, end[1]), end]
    color = "266CBD" if direction > 0 else "16826F"
    shape = _poly_arrow(slide, points, color)
    width = abs(right_rail - left_rail) - .02
    height = max(.23, len(_lines(label, width - .12, 10)) * 11 / 72 + .035)
    caption = _textbox(slide, label, (min(left_rail, right_rail) + .01, lane_y - height - .015, width, height),
                       size=10, color=color, center=True, line_height_factor=1.1, vertical_margin=.015)
    caption.name = "Visual Edge Label"
    return shape


def _architecture_levels(visual):
    identifiers = [node["id"] for node in visual["nodes"]]
    # Reverse response edges share a link with the request; only the first
    # directed edge chooses placement. Both remain visible in the diagram.
    pairs, links = set(), []
    for edge in visual["edges"]:
        pair = frozenset((edge["from"], edge["to"]))
        if pair not in pairs:
            pairs.add(pair)
            links.append((edge["from"], edge["to"]))
    incoming = {target for _, target in links}
    connected = {identifier for pair in links for identifier in pair}
    levels = {node: 0 for node in identifiers if node in connected and node not in incoming}
    if not levels:
        levels[identifiers[0]] = 0
    for _ in identifiers:
        for source, target in links:
            if source in levels and target not in levels:
                levels[target] = levels[source] + 1
    for identifier in identifiers:
        levels.setdefault(identifier, max(levels.values()))
    return levels


def _default_snake(visual):
    nodes, edges = visual["nodes"], visual["edges"]
    ordered_chain = len(edges) == len(nodes) - 1 and all(
        edge["from"] == nodes[i]["id"] and edge["to"] == nodes[i + 1]["id"] for i, edge in enumerate(edges))
    return visual["kind"] == "flow" and (ordered_chain or max(_architecture_levels(visual).values()) >= 4)


def _snake_cells(count):
    rows = 1 if count <= 4 else 2
    columns = math.ceil(count / rows)
    return [(0, index) if index < columns else (1, columns - 1 - index % columns) for index in range(count)]


def _snake_orders(visual, limit=3):
    """Rank node orders so connected nodes sit next to each other on the snake.

    The snake places nodes by sequence, not by relation. A branch-and-merge
    graph in source order can put an unrelated node between two connected
    ones; any straight wire then runs through it. Only placement changes here;
    every node, edge and label is drawn and checked as before.
    """
    from itertools import permutations
    original = [node["id"] for node in visual["nodes"]]
    cells = _snake_cells(len(original))
    def cost(order):
        cell = dict(zip(order, cells))
        index = {identifier: position for position, identifier in enumerate(order)}
        skips = sum(cell[e["from"]][0] == cell[e["to"]][0] and abs(cell[e["from"]][1] - cell[e["to"]][1]) > 1
                    for e in visual["edges"])
        backward = sum(index[e["from"]] > index[e["to"]] for e in visual["edges"])
        moved = sum(index[a] > index[b] for i, a in enumerate(original) for b in original[i + 1:])
        return skips, backward, moved
    return [list(order) for order in sorted(permutations(original), key=cost)[:limit]]


def _tree_rows(visual):
    """Rows of a top-down tree, or None when the graph is not a tree between adjacent levels.

    A hub with many children stacks them in one column of the left-to-right
    layout; five detailed children cannot share a 2–3 inch column at any
    detail length. Spreading each level across the width fits them instead.
    """
    nodes, levels = visual["nodes"], _architecture_levels(visual)
    depth = max(levels.values()) + 1
    if not 2 <= depth <= 3:
        return None
    pairs, parent = set(), {}
    for edge in visual["edges"]:
        pair = frozenset((edge["from"], edge["to"]))
        upper, lower = sorted((edge["from"], edge["to"]), key=lambda identifier: levels[identifier])
        if pair in pairs or levels[lower] - levels[upper] != 1 or parent.setdefault(lower, upper) != upper:
            return None
        pairs.add(pair)
    if any(levels[node["id"]] and node["id"] not in parent for node in nodes):
        return None
    rows = [[node["id"] for node in nodes if levels[node["id"]] == 0]]
    for level in range(1, depth):
        order = {identifier: position for position, identifier in enumerate(rows[-1])}
        rows.append(sorted((node["id"] for node in nodes if levels[node["id"]] == level),
                           key=lambda identifier: order[parent[identifier]]))
    return rows, parent


def _draw_tree(slide, visual, box):
    """Parents above children; each wire drops from a shared bus into its child."""
    shape = _tree_rows(visual)
    if shape is None:
        raise ValueError("图示不是逐层树状结构，无法自上而下排布")
    rows, parent = shape
    x, y, w, h = box
    nodes = {node["id"]: node for node in visual["nodes"]}
    gap = .2
    widths = [min(2.8, (w - gap * (len(row) - 1)) / len(row)) for row in rows]
    heights = [max(.6, max(_node_height(nodes[identifier], width) for identifier in row))
               for row, width in zip(rows, widths)]
    label_widths = {identifier: max(.6, widths[level] / 2 - .08)
                    for level, row in enumerate(rows) for identifier in row}
    edges_into = {}
    for edge in visual["edges"]:
        lower = edge["to"] if parent.get(edge["to"]) == edge["from"] else edge["from"]
        edges_into[lower] = edge
    bands = [.12 + max(len(_lines(edges_into[child]["label"], label_widths[child] - .12, 10)) * 11 / 72 + .035
                       for child in rows[level + 1]) + .14
             for level in range(len(rows) - 1)]
    total = sum(heights) + sum(bands)
    if total > h + 1e-6:
        raise ValueError("图示层级与节点说明在上下排布中仍放不下，请减少层级或拆页，完整事实保留在 Notes")
    centers = {}
    bottom = rows[-1]
    span = len(bottom) * widths[-1] + (len(bottom) - 1) * gap
    for position, identifier in enumerate(bottom):
        centers[identifier] = x + (w - span) / 2 + widths[-1] / 2 + position * (widths[-1] + gap)
    for level in range(len(rows) - 2, -1, -1):
        previous = None
        for identifier in rows[level]:
            children = [centers[child] for child in rows[level + 1] if parent[child] == identifier]
            desired = (min(children) + max(children)) / 2 if children else (
                previous + widths[level] + gap if previous is not None else x + widths[level] / 2)
            if previous is not None and desired < previous + widths[level] + gap - 1e-6:
                # Shifting a parent off its children would merge two buses.
                raise ValueError("图示同层父节点过于拥挤，无法自上而下排布")
            if desired - widths[level] / 2 < x - 1e-6 or desired + widths[level] / 2 > x + w + 1e-6:
                raise ValueError("图示自上而下排布超出可用宽度")
            centers[identifier] = previous = desired
    tops, top = [], y + (h - total) / 2
    for level, height in enumerate(heights):
        tops.append(top)
        top += height + (bands[level] if level < len(bands) else 0)
    level_of = {identifier: level for level, row in enumerate(rows) for identifier in row}
    for identifier, level in level_of.items():
        _node(slide, nodes[identifier], (centers[identifier] - widths[level] / 2, tops[level], widths[level], heights[level]))
    for child, edge in edges_into.items():
        level, upper = level_of[child], parent[child]
        bus = tops[level - 1] + heights[level - 1] + .12
        points = [(centers[upper], tops[level - 1] + heights[level - 1]), (centers[upper], bus),
                  (centers[child], bus), (centers[child], tops[level])]
        points = [point for index, point in enumerate(points) if index == 0 or point != points[index - 1]]
        downward = edge["from"] == upper
        color = "266CBD" if downward else "16826F"
        _poly_arrow(slide, points if downward else points[::-1], color)
        width = label_widths[child]
        height = len(_lines(edge["label"], width - .12, 10)) * 11 / 72 + .035
        label = _textbox(slide, edge["label"], (centers[child] + .06, bus + .06, width, height), size=10,
                         color=color, vertical_margin=.015, line_height_factor=1.1)
        label.name = "Visual Edge Label"


def _layout_candidates(visual):
    """Deterministic placements to try after the default one fails.

    Architecture columns carry meaning (initiator → interconnect → target), so
    only flow diagrams may be refolded into a relation-aware snake. Any tree
    between adjacent levels may also be drawn top-down, keeping its levels.
    """
    default_snake = _default_snake(visual)
    original = tuple(node["id"] for node in visual["nodes"])
    options = [{"route_branches": True}]
    if visual["kind"] == "flow":
        orders = _snake_orders(visual)
        options += ([{"snake": True, "order": order} for order in orders]
                    + [{"snake": True, "order": orders[0], "route_branches": True},
                       {"snake": False}, {"snake": False, "route_branches": True}])
    if _tree_rows(visual) is not None:
        options.append({"tree": True})
    def key(option):
        if option.get("tree"):
            return ("tree",)
        snake = option.get("snake", default_snake)
        return option.get("route_branches", False), snake, tuple(option.get("order") or original) if snake else None
    tried = {key({})}
    for option in options:
        if key(option) not in tried:
            tried.add(key(option))
            yield option


def _draw_visual(slide, visual, box, assets=None, *, route_branches=False, snake=None, order=None, tree=False):
    """Draw within an inch-based body box, preserving inherited brand artwork."""
    if not visual:
        return
    assets = assets or {}
    x, y, w, h = box
    if not all(math.isfinite(value) for value in box) or w < 3 or h < 1.4:
        raise ValueError("模板正文区域不足以容纳图示，请使用较大的内容页版式")
    # A neutral figure surface keeps source images, labels and arrows legible
    # even when the surrounding user template has a dark slide background.
    surface = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    surface.name = "Visual Canvas"
    surface.fill.solid()
    surface.fill.fore_color.rgb = RGBColor.from_string("FFFFFF")
    surface.line.color.rgb = RGBColor.from_string("FFFFFF")
    surface.line.width = Pt(0)
    if visual.get("title"):
        _textbox(slide, visual["title"], (x, y, w, .32), size=14, bold=True, color="266CBD")
        y, h = y + .4, h - .4
    if visual["kind"] == "image":
        from PIL import Image
        path = asset_path(visual, assets)
        with Image.open(path) as image:
            iw, ih = image.size
        caption_height = caption_height_inches(visual.get('caption', ''), w)
        room = h - (caption_height + .07 if caption_height else 0)
        if room < .8:
            raise ValueError("图示标题或说明占用过多空间，请精简说明或拆分页，完整内容保留在 Notes")
        ratio = min(w / iw, room / ih)
        pw, ph = iw * ratio, ih * ratio
        # Keep picture and caption together as one centered group.
        top = y + (h - ph - (caption_height + .07 if caption_height else 0)) / 2
        picture = slide.shapes.add_picture(str(path), Inches(x + (w - pw) / 2), Inches(top), Inches(pw), Inches(ph))
        picture.name = "Source Image " + visual["asset_id"]
        if caption_height:
            _textbox(slide, visual["caption"], (x, top + ph + .07, w, caption_height), size=11.5, color="5A6270",
                     center=True)
        return
    if visual.get("caption"):
        caption_height = caption_height_inches(visual['caption'], w)
        _textbox(slide, visual["caption"], (x, y + h - caption_height, w, caption_height), size=11.5, color="5A6270")
        h -= caption_height + .07
    if h < .8:
        raise ValueError("图示标题或说明占用过多空间，请精简说明或拆分页，完整内容保留在 Notes")
    kind = visual["kind"]
    if kind == "comparison":
        gap = .45
        cw = (w - gap) / 2
        for index, column in enumerate(visual["columns"]):
            left = x + index * (cw + gap)
            _textbox(slide, column["title"], (left, y, cw, .45), size=17, bold=True, color="266CBD")
            row_height = (h - .65) / len(column["items"])
            for row, text in enumerate(column["items"]):
                _textbox(slide, text, (left, y + .62 + row * row_height, cw, row_height - .07), size=14)
        return
    nodes, edges = visual["nodes"], visual["edges"]
    if tree and kind != "sequence":
        _draw_tree(slide, visual, (x, y, w, h))
        return
    if kind == "sequence":
        step = w / len(nodes)
        participant_width = min(step * .86, 2.1)
        header_height = .53
        for node in nodes:
            header_height = max(header_height, _node_height(node, participant_width))
        message_top = header_height + .13
        spacing = (h - message_top) / len(edges)
        if spacing < .205:
            raise ValueError("交互顺序图过密，请拆分消息或精简参与者角色说明，完整解释保留在 Notes")
        centers = {}
        for index, node in enumerate(nodes):
            cx = x + step * (index + .5)
            centers[node["id"]] = cx
            _node(slide, node, (cx - participant_width / 2, y, participant_width, header_height))
            life = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(cx), Inches(y + header_height + .03), Inches(cx), Inches(y + h))
            life.name = "Visual Lifeline " + node["id"]
            life.line.color.rgb = RGBColor.from_string("B1BFCD")
            life.line.width = Pt(.9)
        for index, edge in enumerate(edges):
            height = y + message_top + spacing * (index + .8)
            source, target = centers[edge["from"]], centers[edge["to"]]
            left, right = sorted((source, target))
            _arrow(slide, (source, height), (target, height), edge["label"],
                   (left + .02, height - .30, right - left - .04, .30))
        return
    topology = _architecture_levels(visual)
    if snake is None:
        snake = _default_snake(visual)
    flow_rows, flow_row_index = 1, {}
    if snake:
        by_id = {node["id"]: node for node in nodes}
        placed = nodes if order is None else [by_id[identifier] for identifier in order]
        rows = 1 if len(nodes) <= 4 else 2
        flow_rows = rows
        columns = math.ceil(len(nodes) / rows)
        levels = {node["id"]: (index % columns if index < columns else columns - 1 - index % columns)
                  for index, node in enumerate(placed)}
        flow_row_index = {node["id"]: index // columns for index, node in enumerate(placed)}
        groups = {level: [] for level in range(columns)}
        for node in placed:
            groups[levels[node["id"]]].append(node)
    else:
        levels = topology
        groups = {level: [] for level in sorted(set(levels.values()))}
        for node in nodes:
            groups[levels[node["id"]]].append(node)
        columns = len(groups)
    has_details = any(node.get("detail") for node in nodes)
    bypass_edges = [] if snake else [i for i, edge in enumerate(edges)
                                    if (abs(levels[edge['from']] - levels[edge['to']]) if route_branches
                                        else levels[edge['from']] - levels[edge['to']]) > 1]
    gap = min(1.0 if has_details else 1.25, w / max(1, columns) * .45)
    pair_counts = {}
    for edge in edges:
        pair = frozenset((edge["from"], edge["to"]))
        pair_counts[pair] = pair_counts.get(pair, 0) + 1
    if columns == 2 and any(count > 1 for count in pair_counts.values()):
        # Parallel messages need a text corridor, rather than two oversized
        # nodes separated by a fixed narrow gap. Keep labels and facts intact.
        label_units = max(sum(1 if unicodedata.east_asian_width(char) in "WF" else .62
                              for char in edge["label"]) for edge in edges)
        gap = max(gap, min(w - 2 * 1.25, label_units * 10 / 72 + .65))
    node_width = (w - gap * (columns - 1)) / columns
    bypass_routes, reserved_height = {}, 0
    for slot, number in enumerate(bypass_edges):
        edge = edges[number]
        span = abs(levels[edge['from']] - levels[edge['to']])
        rail = .07 + slot * .025
        label_width = span * (node_width + gap) - node_width - 2 * rail - .02
        label_height = max(.25, len(_lines(edge['label'], label_width - .12, 10)) * 11 / 72 + .035)
        # Any long edge, forward or backward, spans other columns' label
        # corridors. Give it a measured outside lane before sizing the nodes.
        bypass_routes[number] = (reserved_height + label_height + .07, label_width, label_height, rail)
        reserved_height += label_height + .12
    h -= reserved_height
    if h < .8:
        raise ValueError('图示跨列路径过密，请分组或拆页，完整事实保留在 Notes')
    boxes = {}
    row_gutter = .66 if flow_rows == 2 else 0
    flow_slot_height = (h - row_gutter) / 2 if flow_rows == 2 else h
    for column, group in enumerate(groups.values()):
        row_step = flow_slot_height if flow_rows == 2 else h / len(group)
        for row, node in enumerate(group):
            node_height = min(max(.68, _node_height(node, node_width)), row_step - (.06 if has_details else .17))
            if flow_rows == 2:
                node_top = y + flow_row_index[node["id"]] * (flow_slot_height + row_gutter) + (row_step - node_height) / 2
            else:
                node_top = y + row_step * row + (row_step - node_height) / 2
            box = (x + column * (node_width + gap), node_top, node_width, node_height)
            boxes[node["id"]] = box
            _node(slide, node, box)
    paired = {(edge["from"], edge["to"]) for edge in edges}
    corridors, side_corridors = {}, {}
    column_positions = sorted({round(box[0], 4) for box in boxes.values()})
    for number, edge in enumerate(edges):
        if number in bypass_routes:
            continue
        a, b = boxes[edge["from"]], boxes[edge["to"]]
        if abs(a[0] - b[0]) < .1:
            if snake or columns < 2:
                continue
            column = column_positions.index(round(a[0], 4))
            if column < columns - 1:
                neighbour = column_positions[column + 1]
                side_corridors[number] = (a[0] + a[2], neighbour)
            else:
                neighbour = column_positions[column - 1]
                side_corridors[number] = (a[0], neighbour + a[2])
            key = tuple(sorted((round(a[0], 4), neighbour)))
        else:
            key = tuple(sorted((round(a[0], 4), round(b[0], 4))))
        corridors.setdefault(key, []).append(number)
    routes = {}
    for numbers in corridors.values():
        parallel = len({frozenset((edges[i]["from"], edges[i]["to"])) for i in numbers}) == 1
        branch = route_branches and len(numbers) > 1 and (
            len({edges[i]["from"] for i in numbers}) < len(numbers)
            or len({edges[i]["to"] for i in numbers}) < len(numbers))
        if len(numbers) < 3 and not branch and not (parallel and len(numbers) == 2) and not any(i in side_corridors for i in numbers):
            continue
        numbers.sort(key=lambda i: ((boxes[edges[i]["from"]][1] + boxes[edges[i]["to"]][1]) / 2,
                                   boxes[edges[i]["from"]][0] > boxes[edges[i]["to"]][0]))
        for slot, number in enumerate(numbers):
            routes[number] = (y + h / len(numbers) * (slot + .9), slot)
    cross_row_edges = [number for number, edge in enumerate(edges) if flow_rows == 2
                       and abs(boxes[edge['from']][0] - boxes[edge['to']][0]) > (node_width + gap) * 1.5
                       and abs(boxes[edge['from']][1] - boxes[edge['to']][1]) > .3]
    # Place ordinary labels first so a later cross-row wire can avoid their
    # actual wrapped text, irrespective of the model's edge ordering.
    draw_order = [i for i in range(len(edges)) if i not in cross_row_edges] + cross_row_edges
    for number in draw_order:
        edge = edges[number]
        ax, ay, aw, ah = boxes[edge["from"]]
        bx, by, bw, bh = boxes[edge["to"]]
        if number in bypass_routes:
            lane_offset, label_width, label_height, rail = bypass_routes[number]
            direction = 1 if bx > ax else -1
            start = (ax + aw if direction > 0 else ax, ay + ah / 2)
            end = (bx if direction > 0 else bx + bw, by + bh / 2)
            source_rail, target_rail = start[0] + direction * rail, end[0] - direction * rail
            lane = y + h + lane_offset
            color = '266CBD' if direction > 0 else '16826F'
            _poly_arrow(slide, [start, (source_rail, start[1]), (source_rail, lane),
                               (target_rail, lane), (target_rail, end[1]), end], color)
            left = min(source_rail, target_rail)
            label = _textbox(slide, edge['label'], (left + .01, lane - label_height - .015, label_width, label_height),
                             size=10, color=color, center=True, vertical_margin=.015, line_height_factor=1.1)
            label.name = 'Visual Edge Label'
            continue
        offset = -.11 if (edge["to"], edge["from"]) in paired else 0
        if number in side_corridors:
            near, far = side_corridors[number]
            lane_y, lane_index = routes[number]
            _routed_arrow(slide, (near, ay + ah / 2), (near, by + bh / 2),
                          edge["label"], lane_y, lane_index, side_corridor=(near, far))
            continue
        if abs(ax - bx) < .1:
            start, end = ((ax + aw / 2, ay + ah), (bx + bw / 2, by)) if by > ay else ((ax + aw / 2, ay), (bx + bw / 2, by + bh))
            label_width = max(.85, aw / 2 - .12)
            label_height = max(.3, len(_lines(edge["label"], label_width - .12, 10)) * 10 * 1.19 / 72 + .075)
            _arrow(slide, start, end, edge["label"],
                   (start[0] + .07, (start[1] + end[1]) / 2 - label_height / 2, label_width, label_height), label_size=10)
            continue
        elif bx > ax:
            start, end = (ax + aw, ay + ah / 2 + offset), (bx, by + bh / 2 + offset)
        else:
            start, end = (ax, ay + ah / 2 - offset), (bx + bw, by + bh / 2 - offset)
        if number in cross_row_edges:
            down = by > ay
            start = (ax + aw / 2, ay + ah if down else ay)
            end = (bx + bw / 2, by if down else by + bh)
            lane = y + flow_slot_height + row_gutter / 2
            left, right = sorted((start[0], end[0]))
            occupied = sorted((_text_bounds(shape) for shape in slide.shapes
                               if shape.name == 'Visual Edge Label' and shape.text.strip()), key=lambda b: b[1])
            for bounds in occupied:
                lx, ly, rx, ry = (value / 914400 for value in bounds)
                if left < rx and right > lx and ly - .04 < lane < ry + .04:
                    lane = ry + .04
            lower_row_top = min(boxes[key][1] for key, row in flow_row_index.items() if row == 1)
            if lane > lower_row_top - .04:
                raise ValueError('图示跨行连线与标签间距不足，请扩大图示区域或拆页，完整事实保留在 Notes')
            _poly_arrow(slide, [start, (start[0], lane), (end[0], lane), end])
            caption = _textbox(slide, edge["label"], (left + .1, lane - .27, right - left - .2, .25), size=10, center=True, vertical_margin=.015, line_height_factor=1.1)
            caption.name = "Visual Edge Label"
            continue
        if number in routes:
            lane_y, lane_index = routes[number]
            _routed_arrow(slide, start, end, edge["label"], lane_y, lane_index)
            continue
        # Labels use a generous box above the connecting corridor; they never
        # replace or hide the nodes' content.
        midpoint = (start[0] + end[0]) / 2
        label_width = max(.85, gap - .03)
        label_height = max(.31, len(_lines(edge["label"], label_width - .12, 11.5)) * 11.5 * 1.19 / 72 + .08)
        outgoing = sum(other["from"] == edge["from"] for other in edges)
        anchor_y = end[1] if outgoing > 1 else start[1]
        below = end[1] > start[1] + .08 if outgoing > 1 else start[1] > end[1] + .08
        if bx < ax:
            below = True
        label_y = anchor_y + .04 if below else anchor_y - label_height - .04
        # Clamping a wrapped label at the canvas boundary can push its last
        # line onto the arrow. Use the other side when it has enough space.
        if label_y < y or label_y + label_height > y + h:
            alternative = anchor_y - label_height - .04 if below else anchor_y + .04
            if y <= alternative and alternative + label_height <= y + h:
                label_y = alternative
        label_y = max(y, min(y + h - label_height, label_y))
        _arrow(slide, start, end, edge["label"], (midpoint - label_width / 2, label_y, label_width, label_height))


def _text_bounds(shape):
    """Occupied text block, excluding the text frame's empty vertical padding."""
    frame = shape.text_frame
    height = 0
    width = 0
    for paragraph in frame.paragraphs:
        size = paragraph.font.size.pt if paragraph.font.size is not None else 12
        spacing = paragraph.line_spacing
        height += spacing.pt if hasattr(spacing, "pt") else size * (spacing or 1.19)
        units = sum(1 if unicodedata.east_asian_width(char) in "WF" else .62 for char in paragraph.text)
        width = max(width, Pt(units * size))
    height = min(Pt(height), shape.height)
    available_width = shape.width - frame.margin_left - frame.margin_right
    width = min(width, available_width)
    left = shape.left + frame.margin_left
    alignment = frame.paragraphs[0].alignment
    if alignment == PP_ALIGN.CENTER:
        left += (available_width - width) / 2
    elif alignment == PP_ALIGN.RIGHT:
        left += available_width - width
    top = shape.top + (shape.height - height) / 2
    return left, top, left + width, top + height


def _rectangles_overlap(a, b):
    # Ignore sub-point quantization/touching borders; crossing connector paths
    # are deliberately absent from this check.
    tolerance = Pt(.7)
    return min(a[2], b[2]) - max(a[0], b[0]) > tolerance and min(a[3], b[3]) - max(a[1], b[1]) > tolerance


class _ConnectionLabelCollision(ValueError):
    """A valid diagram needs another deterministic placement, not new facts."""


def _node_name(shape):
    return shape.text.replace("\n", "").strip() or shape.name[len("Visual Node "):]


def _connector_segments(shape):
    if hasattr(shape, "begin_x"):
        return [((shape.begin_x, shape.begin_y), (shape.end_x, shape.end_y))]
    paths = shape._element.spPr.xpath("./a:custGeom/a:pathLst/a:path")
    if not paths:
        return []
    width, height = max(float(paths[0].get("w", "1")), 1), max(float(paths[0].get("h", "1")), 1)
    points = [(shape.left + float(p.get("x")) / width * shape.width,
               shape.top + float(p.get("y")) / height * shape.height) for p in paths[0].xpath(".//a:pt")]
    return list(zip(points, points[1:]))


def _segment_enters(start, end, rect):
    """Liang–Barsky clip of a segment against a rectangle interior."""
    (x1, y1), (x2, y2) = start, end
    left, top, right, bottom = rect
    low, high = 0.0, 1.0
    for step, room in ((x1 - x2, x1 - left), (x2 - x1, right - x1), (y1 - y2, y1 - top), (y2 - y1, bottom - y1)):
        if step == 0:
            if room <= 0:
                return False
            continue
        ratio = room / step
        if step < 0:
            low = max(low, ratio)
        else:
            high = min(high, ratio)
        if low >= high:
            return False
    return True


def _wire_conflicts(shapes):
    """Nodes or edge labels a wire runs through; endpoints only touch node borders."""
    inset = Inches(.04)
    obstacles = [(_node_name(shape), (shape.left + inset, shape.top + inset, shape.left + shape.width - inset,
                                      shape.top + shape.height - inset))
                 for shape in shapes if shape.name.startswith("Visual Node ")]
    label_inset = Pt(1)
    for shape in shapes:
        if shape.name == "Visual Edge Label" and shape.text.strip():
            left, top, right, bottom = _text_bounds(shape)
            obstacles.append((shape.text.replace("\n", ""),
                              (left + label_inset, top + label_inset, right - label_inset, bottom - label_inset)))
    crossed = []
    for connector in (shape for shape in shapes if shape.name == "Visual Connector"):
        for start, end in _connector_segments(connector):
            crossed += [name for name, rect in obstacles if _segment_enters(start, end, rect)]
    return list(dict.fromkeys(crossed))


def _check_connection_label_collisions(shapes):
    labels = [shape for shape in shapes if shape.name == "Visual Edge Label" and shape.text.strip()]
    nodes = [shape for shape in shapes if shape.name.startswith("Visual Node ")]
    other_text = [shape for shape in shapes if shape.name == "Visual Text" and shape.text.strip()]
    for index, label in enumerate(labels):
        bounds = _text_bounds(label)
        text = label.text.replace("\n", "")
        for other in labels[index + 1:]:
            if _rectangles_overlap(bounds, _text_bounds(other)):
                raise _ConnectionLabelCollision(f"连接标签发生重叠：‘{text}’与‘{other.text.replace(chr(10), '')}’。"
                                 "请缩短连接标签，将地址范围等详细说明移到 caption 或节点 detail，并保留全部资料事实。")
        for node in nodes:
            node_bounds = (node.left, node.top, node.left + node.width, node.top + node.height)
            if _rectangles_overlap(bounds, node_bounds):
                raise _ConnectionLabelCollision(
                    f"连接标签与节点重叠：‘{text}’压在节点‘{_node_name(node)}’上。若标签已较短，"
                    "原因通常是连线必须跨过中间节点，缩短标签无效：请按流程先后排列 nodes，"
                    "减少跨越或汇合连线（可合并并列分支），详细说明移到 caption，保留全部事实。")
        for other in other_text:
            if _rectangles_overlap(bounds, _text_bounds(other)):
                raise _ConnectionLabelCollision(f"连接标签与图示文字重叠：‘{text}’。请缩短连接标签，将完整解释移到 caption 或 Notes。")


def _discard_shapes(slide, first_shape):
    for shape in list(slide.shapes)[first_shape:]:
        shape._element.getparent().remove(shape._element)


def draw_visual(slide, visual, box, assets=None):
    """Construct and validate geometry before a page can be accepted or saved.

    Placement is the renderer's job: a graph whose default geometry fails is
    retried with deterministic alternatives (outside routes; for flows also a
    relation-aware snake order and layered columns) before the model is asked
    to change facts. A new alternative is accepted only when it is fully clear:
    no label overlaps and no wire through a node or label. The historical
    outside-route retry keeps its label-only acceptance as the last resort.
    """
    if not visual:
        return
    first_shape = len(slide.shapes)
    try:
        _draw_visual(slide, visual, box, assets)
        _check_connection_label_collisions(list(slide.shapes)[first_shape:])
        return
    except ValueError as exc:
        if visual['kind'] not in {'flow', 'architecture'}:
            raise
        failure = exc
    # Preserve already clear layouts; discard only failed geometry, never facts.
    _discard_shapes(slide, first_shape)
    legacy_retry = isinstance(failure, _ConnectionLabelCollision)
    fallback, tried = None, 1
    for options in _layout_candidates(visual):
        tried += 1
        try:
            _draw_visual(slide, visual, box, assets, **options)
            shapes = list(slide.shapes)[first_shape:]
            _check_connection_label_collisions(shapes)
            if not _wire_conflicts(shapes):
                return
            if legacy_retry and options == {"route_branches": True}:
                fallback = options
        except ValueError:
            pass
        _discard_shapes(slide, first_shape)
    if fallback is not None:
        _draw_visual(slide, visual, box, assets, **fallback)
        return
    raise type(failure)(f'{failure}（程序已自动尝试 {tried} 种确定性布局均未通过）') from None


def visual_svg(visual, box, assets, project):
    """Serialize the same deterministic diagram geometry for PPT Master.

    Only supported primitive objects created by draw_visual are translated;
    no model-supplied XML is parsed or executed. The official canonical checker
    remains responsible for the completed SVG before native PPTX export.
    """
    from html import escape
    import hashlib
    import shutil
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    draw_visual(slide, visual, box, assets)
    x, y, w, h = (v * 96 for v in box)
    parts = [f'<g id="content-visual" data-pptx-bounds="{x:g} {y:g} {w:g} {h:g}">']
    for index, shape in enumerate(slide.shapes):
        sx, sy, sw, sh = (getattr(shape, key) / 9525 for key in ("left", "top", "width", "height"))
        if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
            original = asset_path(visual, assets)
            digest = hashlib.sha256(original.read_bytes()).hexdigest()[:20]
            directory = Path(project) / "images"
            directory.mkdir(exist_ok=True)
            copied = directory / (digest + original.suffix.lower())
            if not copied.exists():
                shutil.copyfile(original, copied)
            parts.append(f'<image x="{sx:g}" y="{sy:g}" width="{sw:g}" height="{sh:g}" href="../images/{copied.name}"/>')
        elif shape.shape_type == MSO_SHAPE_TYPE.LINE:
            xfrm = shape._element.spPr.xfrm
            x1, x2 = (sx + sw, sx) if xfrm.flipH else (sx, sx + sw)
            y1, y2 = (sy + sh, sy) if xfrm.flipV else (sy, sy + sh)
            color = str(shape.line.color.rgb)
            parts.append(f'<line x1="{x1:g}" y1="{y1:g}" x2="{x2:g}" y2="{y2:g}" stroke="#{color}" stroke-width="2"/>')
            if shape._element.xpath(".//a:tailEnd"):
                angle = math.atan2(y2 - y1, x2 - x1)
                bx, by = x2 - 9 * math.cos(angle), y2 - 9 * math.sin(angle)
                dx, dy = 4 * math.sin(angle), -4 * math.cos(angle)
                parts.append(f'<polygon points="{x2:g},{y2:g} {bx + dx:g},{by + dy:g} {bx - dx:g},{by - dy:g}" fill="#{color}"/>')
        elif shape.shape_type == MSO_SHAPE_TYPE.FREEFORM:
            path = shape._element.spPr.xpath("./a:custGeom/a:pathLst/a:path")[0]
            width, height = float(path.get("w", "1")), float(path.get("h", "1"))
            points = [(sx + float(pt.get("x")) / max(width, 1) * sw,
                       sy + float(pt.get("y")) / max(height, 1) * sh) for pt in path.xpath(".//a:pt")]
            color = str(shape.line.color.rgb)
            data = " ".join(("M" if i == 0 else "L") + f"{px:g},{py:g}" for i, (px, py) in enumerate(points))
            parts.append(f'<path d="{data}" fill="none" stroke="#{color}" stroke-width="1.6"/>')
            if shape._element.xpath(".//a:tailEnd") and len(points) >= 2:
                x1, y1 = points[-2]
                x2, y2 = points[-1]
                angle = math.atan2(y2 - y1, x2 - x1)
                bx, by = x2 - 9 * math.cos(angle), y2 - 9 * math.sin(angle)
                dx, dy = 4 * math.sin(angle), -4 * math.cos(angle)
                parts.append(f'<polygon points="{x2:g},{y2:g} {bx + dx:g},{by + dy:g} {bx - dx:g},{by - dy:g}" fill="#{color}"/>')
        elif shape.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE:
            radius = 0 if shape.name == "Visual Canvas" else 10
            parts.append(f'<rect x="{sx:g}" y="{sy:g}" width="{sw:g}" height="{sh:g}" rx="{radius}" fill="#{shape.fill.fore_color.rgb}" stroke="#{shape.line.color.rgb}" stroke-width="1.8"/>')
        if not getattr(shape, "has_text_frame", False) or not shape.text.strip():
            continue
        paragraphs = shape.text_frame.paragraphs
        size = paragraphs[0].font.size.pt / .75 if paragraphs[0].font.size else 20
        color = str(paragraphs[0].font.color.rgb) if paragraphs[0].font.color.type else "2B2F36"
        centered = paragraphs[0].alignment == PP_ALIGN.CENTER
        px = sx + sw / 2 if centered else sx + shape.text_frame.margin_left / 9525
        leading = size * (paragraphs[0].line_spacing or 1.19)
        py = sy + (sh - len(paragraphs) * leading) / 2 + size
        weight = "bold" if paragraphs[0].font.bold else "normal"
        anchor = ' text-anchor="middle"' if centered else ""
        text = escape(paragraphs[0].text)
        for paragraph in paragraphs[1:]:
            text += f'<tspan x="{px:g}" dy="{leading:g}">{escape(paragraph.text)}</tspan>'
        parts.append(f'<text x="{px:g}" y="{py:g}" font-size="{size:g}" font-weight="{weight}"{anchor} fill="#{color}">{text}</text>')
    parts.append("</g>")
    return "\n".join(parts)
