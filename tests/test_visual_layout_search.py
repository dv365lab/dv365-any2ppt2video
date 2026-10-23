"""Layout is the renderer's job: a graph the default placement cannot draw
cleanly is retried deterministically before the model is asked to rewrite it."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pptx import Presentation

from authoring.render import render_deck, validate_page_layout
from authoring.visuals import (_ConnectionLabelCollision, _check_connection_label_collisions, _draw_visual,
                               _snake_orders, _tree_rows, _wire_conflicts, draw_visual)

TEMPLATE = Path("F:/BaiduSyncdisk/自媒体素材/PPT模板/PPT-Template-XHS-CN-v5.pptx")
BOX = (.55, 1.72, 8.9, 2.65)
NODES = [("node_request", "软件请求"), ("node_accept", "合法接受"), ("node_process", "处理推进"),
         ("node_done", "完成DONE"), ("node_reset", "复位取消"), ("node_idle", "IDLE")]


def branch_merge_visual(done_label="完成后", idle_label="IDLE"):
    """Page 23 of the failed job: process branches to done/reset, both merge into idle."""
    return {
        "kind": "flow", "title": "任务历史状态链条",
        "caption": "展示从软件请求到完成或取消的完整链条，各环节必须沿历史追溯才能确立语义归属",
        "source_refs": ["src:s1"],
        "nodes": [{"id": key, "label": idle_label if key == "node_idle" else label, "detail": ""}
                  for key, label in NODES],
        "edges": [{"from": a, "to": b, "label": label} for a, b, label in [
            ("node_request", "node_accept", "提交请求"), ("node_accept", "node_process", "启动处理"),
            ("node_process", "node_done", "四次推进"), ("node_process", "node_reset", "复位触发"),
            ("node_done", "node_idle", done_label), ("node_reset", "node_idle", "取消后")]],
    }


# The model shortened this label on every repair round; none could help.
MODEL_ROUNDS = [("下一沿返回", "返回IDLE"), ("自然返回", "返回IDLE"), ("完成后", "IDLE")]


def slide():
    deck = Presentation()
    return deck.slides.add_slide(deck.slide_layouts[6])


class LayoutSearchTests(unittest.TestCase):
    def test_default_snake_draws_merge_wire_through_the_middle_node(self):
        for done_label, idle_label in MODEL_ROUNDS:
            with self.subTest(label=done_label):
                for route in (False, True):
                    page = slide()
                    _draw_visual(page, branch_merge_visual(done_label, idle_label), BOX, route_branches=route)
                    self.assertIn("复位取消", _wire_conflicts(list(page.shapes)))
                    with self.assertRaisesRegex(_ConnectionLabelCollision, "复位取消"):
                        _check_connection_label_collisions(list(page.shapes))

    def test_every_model_round_of_the_failed_page_now_renders_cleanly(self):
        for done_label, idle_label in MODEL_ROUNDS:
            with self.subTest(label=done_label):
                visual = branch_merge_visual(done_label, idle_label)
                before = copy.deepcopy(visual)
                page = slide()
                draw_visual(page, visual, BOX)
                shapes = list(page.shapes)
                _check_connection_label_collisions(shapes)
                self.assertEqual(_wire_conflicts(shapes), [])
                text = "".join(s.text.replace("\n", "") for s in shapes if s.has_text_frame)
                for item in visual["nodes"] + visual["edges"]:
                    self.assertIn(item["label"], text)
                self.assertEqual(sum(s.name == "Visual Connector" for s in shapes), len(visual["edges"]))
                self.assertEqual(visual, before)

    def test_relation_aware_order_puts_both_merge_inputs_next_to_their_target(self):
        order = _snake_orders(branch_merge_visual())[0]
        self.assertEqual(order[:3], ["node_request", "node_accept", "node_process"])
        idle = order.index("node_idle")
        self.assertEqual({order[idle - 1], order[idle + 1]}, {"node_done", "node_reset"})

    def test_layout_is_deterministic_across_preflight_and_export(self):
        first, second = slide(), slide()
        draw_visual(first, branch_merge_visual(), BOX)
        draw_visual(second, branch_merge_visual(), BOX)
        geometry = lambda page: [(s.name, s.left, s.top, s.width, s.height, s.text if s.has_text_frame else "")
                                 for s in page.shapes]
        self.assertEqual(geometry(first), geometry(second))

    def test_architecture_keeps_semantic_columns_and_is_never_refolded(self):
        visual = branch_merge_visual()
        visual["kind"] = "architecture"
        calls = []

        def spy(*args, **kwargs):
            calls.append(kwargs)
            return _draw_visual(*args, **kwargs)

        with patch("authoring.visuals._draw_visual", side_effect=spy):
            try:
                draw_visual(slide(), visual, BOX)
            except ValueError:
                pass
        self.assertTrue(calls)
        self.assertFalse(any("snake" in options or "order" in options for options in calls))

    def test_unsolvable_layout_reports_the_blocking_node_and_structural_fix(self):
        visual = branch_merge_visual()
        with patch("authoring.visuals._layout_candidates", return_value=iter(())):
            with self.assertRaises(_ConnectionLabelCollision) as raised:
                draw_visual(slide(), visual, BOX)
        message = str(raised.exception)
        self.assertIn("复位取消", message)
        self.assertIn("缩短标签无效", message)
        self.assertIn("程序已自动尝试 1 种确定性布局", message)

    def test_failed_page_passes_preflight_and_exports(self):
        item = {"title": "复位相关证据的历史一致性", "subtitle": "复位相关证据需沿任务历史追溯",
                "layout": "content", "slide_type": "content", "source_refs": ["src:s1"],
                "bullets": ["接受、完成、取消各有历史归属", "复位不影响已完成任务，在途任务应进取消语义"],
                "notes": "复位证据同样要沿历史解释。", "visual": branch_merge_visual()}
        for template in (None, TEMPLATE if TEMPLATE.is_file() else None):
            with self.subTest(template=template), tempfile.TemporaryDirectory() as tmp:
                validate_page_layout(item, template)
                path = render_deck([item], Path(tmp) / "page23.pptx", template=template)
                shapes = list(Presentation(path).slides[0].shapes)
                self.assertEqual(_wire_conflicts(shapes), [])


HUB_BOX = (.55, 1.28, 8.9, 3.09)


def hub_visual(details=None):
    """Page 12 of job 006: one requirement fanning out to five detailed dimensions."""
    children = [("trigger", "触发条件", "软件意图与硬件接受未必同一事件"),
                ("scope", "有效范围", "首四字节可检查，剩余范围未决"),
                ("completion", "完成时刻", "两笔请求发出不能替代成功结果"),
                ("error_path", "错误路径", "需同时观察错误记录与请求来源"),
                ("visibility", "软件可见状态", "内部结论与软件读到状态需一致")]
    labels = ["定义触发边界", "确定比较项", "宣告完成条件", "处理失败路径", "保证可见一致"]
    return {"kind": "architecture", "title": "可靠要求的五个必要维度",
            "caption": "五要素框架：触发条件、有效范围、完成时刻、错误路径与软件可见状态，共同构成可靠要求的完整定义",
            "source_refs": ["src:s1"],
            "nodes": [{"id": "core", "label": "可靠要求", "detail": "从一句话拆出的可检查条件"}]
                     + [{"id": key, "label": label, "detail": details if details is not None else detail}
                        for key, label, detail in children],
            "edges": [{"from": "core", "to": key, "label": label} for (key, _, _), label in zip(children, labels)]}


class TreeLayoutTests(unittest.TestCase):
    def test_stacked_children_cannot_fit_at_any_detail_length(self):
        # The model shortened details every round; one character still failed.
        for details in (None, "短"):
            with self.subTest(details=details), self.assertRaisesRegex(ValueError, "节点说明过长"):
                _draw_visual(slide(), hub_visual(details), HUB_BOX)

    def test_hub_with_five_detailed_children_is_drawn_top_down(self):
        visual = hub_visual()
        before = copy.deepcopy(visual)
        calls = []

        def spy(*args, **kwargs):
            calls.append(kwargs)
            return _draw_visual(*args, **kwargs)

        page = slide()
        with patch("authoring.visuals._draw_visual", side_effect=spy):
            draw_visual(page, visual, HUB_BOX)
        self.assertEqual(calls[-1], {"tree": True})
        shapes = list(page.shapes)
        _check_connection_label_collisions(shapes)
        self.assertEqual(_wire_conflicts(shapes), [])
        nodes = {s.name[len("Visual Node "):]: s for s in shapes if s.name.startswith("Visual Node ")}
        children = [nodes[key] for key in ("trigger", "scope", "completion", "error_path", "visibility")]
        self.assertTrue(all(nodes["core"].top + nodes["core"].height < child.top for child in children))
        self.assertEqual(len({child.top for child in children}), 1)
        text = "".join(s.text.replace("\n", "") for s in shapes if s.has_text_frame)
        for item in visual["nodes"] + visual["edges"]:
            self.assertIn(item["label"], text)
        for node in visual["nodes"]:
            self.assertIn(node["detail"], text)
        self.assertEqual(sum(s.name == "Visual Connector" for s in shapes), 5)
        self.assertEqual(visual, before)

    def test_only_trees_between_adjacent_levels_get_the_top_down_candidate(self):
        merge = branch_merge_visual()
        self.assertIsNone(_tree_rows(merge))
        paired = hub_visual()
        paired["edges"].append({"from": "trigger", "to": "core", "label": "反馈"})
        self.assertIsNone(_tree_rows(paired))
        three = hub_visual()
        three["nodes"].append({"id": "leaf", "label": "错误记录", "detail": ""})
        three["edges"].append({"from": "error_path", "to": "leaf", "label": "写入"})
        rows, parent = _tree_rows(three)
        self.assertEqual(rows[2], ["leaf"])
        self.assertEqual(parent["leaf"], "error_path")

    def test_failed_hub_page_passes_preflight_and_exports(self):
        item = {"title": "可靠要求的五要素框架", "subtitle": "", "layout": "content", "slide_type": "content",
                "source_refs": ["src:s1"],
                "bullets": ["可靠要求须说清五件事：触发、范围、完成时刻、错误路径、可见状态",
                            "五要素共同决定验证结论的可判定性"],
                "notes": "可靠要求需要拆成五个可检查维度。", "visual": hub_visual()}
        for template in (None, TEMPLATE if TEMPLATE.is_file() else None):
            with self.subTest(template=template), tempfile.TemporaryDirectory() as tmp:
                validate_page_layout(item, template)
                path = render_deck([item], Path(tmp) / "page12.pptx", template=template)
                self.assertEqual(_wire_conflicts(list(Presentation(path).slides[0].shapes)), [])


if __name__ == "__main__":
    unittest.main()
