import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pptx import Presentation
from pptx.util import Inches

from authoring.render import render_deck, validate_page_layout
from authoring.visuals import _check_connection_label_collisions, _draw_visual, _text_bounds, draw_visual


TEMPLATE = Path("F:/BaiduSyncdisk/自媒体素材/PPT模板/PPT-Template-XHS-CN-v5.pptx")


def throughput_page(variant=0):
    details = ["Gen3 x4: 3.94 GB/s", "包头+校验+控制信息", "封包效率约72.73%",
               "封包效率约91.43%", "控制流量/等待/反压", "最终可交付数据速率"]
    labels = ["协议封装", "小数据包", "大数据包", "约2.86 GB/s", "约3.60 GB/s", "运行损耗"]
    caption = "展示从编码后理论上限到应用有效吞吐的损耗路径：TLP封包开销与运行损耗共同决定最终吞吐"
    if variant == 1:
        labels = ["协议封装", "小包场景", "大包场景", "约 2.86 GB/s", "约 3.60 GB/s", "继续扣减"]
    elif variant == 2:
        details = ["Gen3 x4: 8×128/130×4÷8≈3.94 GB/s", "包头+校验+控制信息占用传输资源",
                   "封包效率72.73%，约2.864 GB/s", "封包效率91.43%，约3.601 GB/s",
                   "缺数据/反压/等待造成额外损耗", "扣除所有开销后的实际交付速率"]
        labels = ["协议封装", "小包", "大包", "效率影响", "效率影响", "运行损耗"]
        caption = "编码后理论上限经TLP封装和运行损耗后降至应用有效吞吐；64B载荷效率约72.73%，256B载荷效率约91.43%"
    keys = ("encoding_limit", "tlp_pack", "small_pkt", "large_pkt", "runtime_loss", "app_tp")
    names = ("编码后上限", "TLP封包开销", "64B载荷", "256B载荷", "运行损耗", "应用有效吞吐")
    return {
        "title": "从编码后上限到应用有效吞吐的损耗来源",
        "subtitle": "Gen3 x4 理论值与实际值的差距分析" if variant == 1 else "", "layout": "content",
        "bullets": [], "notes": "上限受封包效率和运行损耗共同约束。", "source_refs": ["article:throughput"],
        "visual": {
            "kind": "flow", "title": "编码后上限到应用吞吐的损耗路径", "caption": caption,
            "source_refs": ["article:throughput"],
            "nodes": [{"id": key, "label": name, "detail": detail} for key, name, detail in zip(keys, names, details)],
            "edges": [{"from": a, "to": b, "label": label} for (a, b), label in zip([
                ("encoding_limit", "tlp_pack"), ("tlp_pack", "small_pkt"), ("tlp_pack", "large_pkt"),
                ("small_pkt", "app_tp"), ("large_pkt", "app_tp"), ("runtime_loss", "app_tp"),
            ], labels)],
        },
    }


class BranchRouteTests(unittest.TestCase):
    def test_snake_return_clears_three_line_label_regardless_of_edge_order(self):
        visual = {
            "kind": "flow", "title": "MMIO写请求的逐层封装路径",
            "caption": "TLP由数据链路层增加序号和LCRC，两者并行进入物理层；服务接口不暴露序号与LCRC字段",
            "source_refs": ["article:mmio"],
            "nodes": [{"id": key, "label": label, "detail": detail} for key, label, detail in [
                ("software", "软件发起MMIO写", "目标地址、长度、写入数据"),
                ("tlp", "事务层生成TLP", "请求类型/地址/字节使能"),
                ("dll", "数据链路层", "增加链路序号+计算LCRC"),
                ("phy_tx", "物理层发送", "编码、串行发送"),
                ("link", "链路传输", ""),
                ("phy_rx", "设备物理层", "接收、恢复、解码"),
            ]],
            "edges": [{"from": a, "to": b, "label": label} for a, b, label in [
                ("software", "tlp", "生成Memory Write TLP"),
                ("tlp", "dll", "增加序号与LCRC"),
                ("dll", "phy_tx", "交给物理层"),
                ("phy_tx", "link", "串行发送"),
                ("link", "phy_rx", "接收并解码"),
                ("phy_rx", "dll", "检查LCRC/序号"),
            ]],
        }
        for return_first in (False, True):
            with self.subTest(return_first=return_first):
                candidate = copy.deepcopy(visual)
                if return_first:
                    candidate["edges"] = candidate["edges"][-1:] + candidate["edges"][:-1]
                before = copy.deepcopy(candidate)
                deck = Presentation()
                slide = deck.slides.add_slide(deck.slide_layouts[6])
                draw_visual(slide, candidate, (.55, 1.72, 8.9, 2.65))
                labels = [s for s in slide.shapes if s.name == "Visual Edge Label"]
                target = next(s for s in labels if s.text.replace("\n", "") == "生成Memory Write TLP")
                bounds = _text_bounds(target)
                cross_row = next(s for s in slide.shapes if s.name == "Visual Connector"
                                 and s._element.spPr.xpath("./a:custGeom/a:pathLst/a:path"))
                path = cross_row._element.spPr.xpath("./a:custGeom/a:pathLst/a:path")[0]
                points = [(cross_row.left + float(p.get("x")) / float(path.get("w")) * cross_row.width,
                           cross_row.top + float(p.get("y")) / float(path.get("h")) * cross_row.height)
                          for p in path.xpath(".//a:pt")]
                for (x1, y1), (x2, y2) in zip(points, points[1:]):
                    if abs(y1 - y2) < 1 and min(x1, x2) < bounds[2] and max(x1, x2) > bounds[0]:
                        self.assertTrue(y1 <= bounds[1] - Inches(.03) or y1 >= bounds[3] + Inches(.03))
                self.assertEqual(len(labels), 6)
                self.assertEqual(candidate, before)

    def test_tight_five_column_graph_keeps_its_already_clear_layout(self):
        visual = {
            "kind": "architecture", "title": "性能分析四要素框架",
            "caption": "方向、观察位置、有效字节定义与完整时间窗口共同决定性能数字是否可复核、可比较。",
            "source_refs": ["article:performance"],
            "nodes": [{"id": key, "label": label, "detail": detail} for key, label, detail in [
                ("direction", "方向", "主机到设备或设备到主机"),
                ("position", "观察位置", "本地接口、链路层或应用层"),
                ("definition", "有效字节定义", "累计排除包头与重复传输"),
                ("window", "完整时间窗口", "覆盖空闲、反压与活跃传输"),
                ("result", "可复核性能数字", "方向、位置、定义、窗口四项齐全"),
                ("burst", "缓存释放瞬时峰值", "极短窗口可能高于长期平均"),
            ]],
            "edges": [{"from": a, "to": b, "label": label} for a, b, label in [
                ("direction", "position", "决定观察视角"),
                ("position", "definition", "确定有效字节计数点"),
                ("definition", "window", "与时间范围联动"),
                ("direction", "window", "界定吞吐方向"),
                ("direction", "result", "方向选择"),
                ("position", "result", "观察位置"),
                ("definition", "result", "有效字节"),
                ("window", "burst", "需扩大窗口排除干扰"),
            ]],
        }
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        with patch("authoring.visuals._draw_visual", wraps=_draw_visual) as render:
            draw_visual(slide, visual, (.55, 1.28, 8.9, 3.09))
        self.assertEqual(render.call_count, 1)
        text = "".join(s.text.replace("\n", "") for s in slide.shapes if s.has_text_frame)
        for node in visual["nodes"]:
            self.assertIn(node["label"], text)
            self.assertIn(node["detail"], text)

    def test_multiple_forward_and_reverse_bypasses_have_separate_outside_lanes(self):
        for extra_edge in (
            {"from": "encoding_limit", "to": "app_tp", "label": "另一条跨层输入"},
            {"from": "app_tp", "to": "runtime_loss", "label": "反向反馈"},
        ):
            for kind in ("flow", "architecture"):
                with self.subTest(edge=extra_edge, kind=kind):
                    visual = throughput_page()["visual"]
                    visual["kind"] = kind
                    visual["edges"].append(extra_edge)
                    deck = Presentation()
                    slide = deck.slides.add_slide(deck.slide_layouts[6])
                    draw_visual(slide, visual, (.55, 1.28, 8.9, 3.09))
                    connectors = [s for s in slide.shapes if s.name == "Visual Connector"]
                    labels = [s for s in slide.shapes if s.name == "Visual Edge Label"]
                    self.assertEqual(len(connectors), 7)
                    self.assertEqual(len(labels), 7)
                    self.assertNotEqual(labels[-2].top, labels[-1].top)
                    self._assert_bypass_segments_do_not_cross_nodes(slide, connectors[-2:])

    def _assert_bypass_segments_do_not_cross_nodes(self, slide, connectors):
        nodes = [s for s in slide.shapes if s.name.startswith("Visual Node ")]
        for route in connectors:
            path = route._element.spPr.xpath("./a:custGeom/a:pathLst/a:path")[0]
            width, height = float(path.get("w")), float(path.get("h"))
            points = [(route.left + float(p.get("x")) / width * route.width,
                       route.top + float(p.get("y")) / height * route.height)
                      for p in path.xpath(".//a:pt")]
            for (x1, y1), (x2, y2) in zip(points, points[1:]):
                for node in nodes:
                    left, top = node.left + 2, node.top + 2
                    right, bottom = node.left + node.width - 2, node.top + node.height - 2
                    if abs(x1 - x2) < 1:
                        self.assertFalse(left < x1 < right and min(y1, y2) < bottom and max(y1, y2) > top)
                    else:
                        self.assertFalse(top < y1 < bottom and min(x1, x2) < right and max(x1, x2) > left)

    def test_branch_merge_and_independent_input_preserve_all_facts(self):
        for variant in range(3):
            with self.subTest(variant=variant):
                item = throughput_page(variant)
                before = copy.deepcopy(item)
                deck = Presentation()
                slide = deck.slides.add_slide(deck.slide_layouts[6])
                brand = slide.shapes.add_textbox(Inches(.5), Inches(.2), Inches(2), Inches(.3))
                brand.text = "Original template brand"
                brand_xml = brand._element.xml
                draw_visual(slide, item["visual"], (.55, 1.28, 8.9, 3.09))
                _check_connection_label_collisions(slide.shapes)
                self.assertEqual(brand._element.xml, brand_xml)
                self.assertEqual(sum(s.name == "Visual Canvas" for s in slide.shapes), 1)
                self.assertEqual(sum(s.name == "Visual Connector" for s in slide.shapes), 6)
                self._assert_bypass_segments_do_not_cross_nodes(
                    slide, [s for s in slide.shapes if s.name == "Visual Connector"][-1:])
                text = "".join(s.text.replace("\n", "") for s in slide.shapes if s.has_text_frame)
                for node in item["visual"]["nodes"]:
                    self.assertIn(node["label"], text)
                    self.assertIn(node["detail"], text)
                for edge in item["visual"]["edges"]:
                    self.assertIn(edge["label"], text)
                self.assertEqual(item, before)

    def test_branch_pages_pass_preflight_and_export_on_builtin_and_user_template(self):
        for variant in range(3):
            for template in (None, TEMPLATE if TEMPLATE.is_file() else None):
                with self.subTest(variant=variant, template=template), tempfile.TemporaryDirectory() as tmp:
                    item = throughput_page(variant)
                    validate_page_layout(item, template)
                    path = render_deck([item], Path(tmp) / "branches.pptx", template=template)
                    self.assertEqual(len(Presentation(path).slides), 1)


if __name__ == "__main__":
    unittest.main()
