import copy
import tempfile
import unittest
from pathlib import Path

from pptx import Presentation
from pptx.util import Inches

from authoring.render import render_deck, validate_page_layout
from authoring.visuals import _check_connection_label_collisions, draw_visual


def performance_page():
    return {
        "title": "性能分析四要素：方向、位置、定义与窗口",
        "layout": "content", "subtitle": "", "bullets": [],
        "notes": "方向、位置、定义、窗口共同决定性能数字的统计口径。",
        "source_refs": ["article:performance"],
        "visual": {
            "kind": "architecture", "title": "性能分析四要素框架",
            "caption": "方向、观察位置、有效字节定义与完整时间窗口共同决定性能数字是否可复核、可比较；缓存释放瞬时峰值需扩大窗口确认。",
            "source_refs": ["article:performance"],
            "nodes": [
                {"id": "direction", "label": "方向", "detail": "主机到设备或设备到主机"},
                {"id": "position", "label": "观察位置", "detail": "本地接口、链路层或应用层"},
                {"id": "definition", "label": "有效字节定义", "detail": "累计排除包头与重复传输"},
                {"id": "window", "label": "完整时间窗口", "detail": "覆盖空闲、反压与活跃传输"},
                {"id": "result", "label": "可复核性能数字", "detail": "四要素齐全才能可靠比较"},
                {"id": "burst", "label": "缓存释放瞬时峰值", "detail": "极短窗口可能高于长期平均"},
            ],
            "edges": [{"from": a, "to": b, "label": label} for a, b, label in [
                ("direction", "result", "决定吞吐方向"),
                ("position", "result", "约束统计口径"),
                ("definition", "result", "明确有效字节"),
                ("window", "result", "覆盖全部周期"),
                ("direction", "window", "指定方向窗口"),
                ("window", "burst", "扩大窗口排除干扰"),
                ("burst", "result", "避免瞬时值误导"),
                ("direction", "position", "关联观察点"),
            ]],
        },
    }


class SameColumnRouteTests(unittest.TestCase):
    def test_wrapped_flow_labels_keep_clearance_when_top_space_is_short(self):
        visual = {
            "kind": "flow", "title": "Gen1-Gen5 带宽计算流程",
            "caption": "Gen1-Gen5 带宽计算流程：标称速率经编码效率、Lane数、字节转换得到单向带宽",
            "source_refs": ["article:formula"],
            "nodes": [{"id": key, "label": label, "detail": detail} for key, label, detail in [
                ("rate", "R (GT/s)", "标称传输速率"),
                ("encoding", "η 编码", "8b/10b 或 128/130"),
                ("lane", "N_Lane", "链路宽度"),
                ("byteconv", "÷ 8", "bit 转 Byte"),
                ("result", "B (GB/s)", "单向编码后带宽"),
            ]],
            "edges": [{"from": a, "to": b, "label": label} for a, b, label in [
                ("rate", "encoding", "应用编码效率"),
                ("encoding", "lane", "乘以 Lane 数"),
                ("lane", "byteconv", "转换为字节"),
                ("byteconv", "result", "输出带宽"),
            ]],
        }
        original = copy.deepcopy(visual)
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        draw_visual(slide, visual, (.55, 1.28, 8.9, 3.09))
        connectors = [s for s in slide.shapes if s.name == "Visual Connector"]
        labels = [s for s in slide.shapes if s.name == "Visual Edge Label"]
        for label, line, edge in zip(labels[:2], connectors[:2], visual["edges"][:2]):
            self.assertEqual(label.text.replace("\n", ""), edge["label"])
            self.assertEqual(len(label.text_frame.paragraphs), 2)
            self.assertTrue(label.top + label.height <= line.top - Inches(.035)
                            or label.top >= line.top + Inches(.035))
        self.assertEqual(visual, original)

    def test_real_performance_graph_routes_same_column_edges_around_nodes(self):
        item = performance_page()
        before = copy.deepcopy(item)
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        # Exact content area of the user template from the failing page 20.
        draw_visual(slide, item["visual"], (.55, 1.28, 8.9, 3.09))
        _check_connection_label_collisions(slide.shapes)
        self.assertEqual(sum(s.name == "Visual Connector" for s in slide.shapes), 8)
        text = "".join(s.text.replace("\n", "") for s in slide.shapes if s.has_text_frame)
        for node in item["visual"]["nodes"]:
            self.assertIn(node["label"], text)
            self.assertIn(node["detail"], text)
        for edge in item["visual"]["edges"]:
            self.assertIn(edge["label"], text)
        self.assertEqual(item, before)

        # The old vertical connection from position to result crossed window.
        # Its bends now remain in the empty corridor to the right of that node.
        connectors = [s for s in slide.shapes if s.name == "Visual Connector"]
        route = connectors[1]
        window = next(s for s in slide.shapes if s.name == "Visual Node window")
        self.assertGreaterEqual(route.left, window.left + window.width - 1)

        # The geometry check remains strict after moving the labels.
        label = next(s for s in slide.shapes if s.name == "Visual Edge Label")
        label.left, label.top = window.left, window.top
        with self.assertRaisesRegex(ValueError, "重叠"):
            _check_connection_label_collisions(slide.shapes)

    def test_last_column_relations_use_the_corridor_on_the_left(self):
        visual = {
            "kind": "architecture", "source_refs": ["article:performance"],
            "nodes": [{"id": key, "label": key} for key in ("source", "upper", "middle", "lower")],
            "edges": [{"from": a, "to": b, "label": label} for a, b, label in [
                ("source", "upper", "第一条路径"),
                ("source", "middle", "第二条路径"),
                ("source", "lower", "第三条路径"),
                ("upper", "lower", "同列跨过节点"),
            ]],
        }
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        draw_visual(slide, visual, (.55, 1.28, 8.9, 3.09))
        connectors = [s for s in slide.shapes if s.name == "Visual Connector"]
        middle = next(s for s in slide.shapes if s.name == "Visual Node middle")
        self.assertEqual(len(connectors), 4)
        self.assertLessEqual(connectors[-1].left + connectors[-1].width, middle.left + 1)

    def test_real_performance_graph_passes_preflight_and_exports(self):
        item = performance_page()
        template = Path("F:/BaiduSyncdisk/自媒体素材/PPT模板/PPT-Template-XHS-CN-v5.pptx")
        for source in (None, template if template.is_file() else None):
            with self.subTest(template=source), tempfile.TemporaryDirectory() as tmp:
                validate_page_layout(item, source)
                path = render_deck([item], Path(tmp) / "performance.pptx", template=source)
                self.assertEqual(len(Presentation(path).slides), 1)


if __name__ == "__main__":
    unittest.main()
