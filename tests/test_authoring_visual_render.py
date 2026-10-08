import tempfile
import unittest
from unittest.mock import patch
import copy
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.util import Inches

from authoring.render import render_deck, build_svg_project
from ppt2video import read_slides

TEMPLATE = Path("F:/BaiduSyncdisk/自媒体素材/PPT模板/PPT-Template-XHS-CN-v5.pptx")


def visual_page(kind="architecture"):
    return {"title": "CPU 读请求与目标选择", "layout": "content", "subtitle": "教学系统的连接关系", "bullets": ["地址表决定访问目标，AXI 约定接口交接。"],
            "notes": "这是资料中的教学系统。CPU 向互联提交读取地址，互联依据地址表选择存储器 A，随后返回该位置的数据。",
            "source_refs": ["article:roles"], "visual": {"kind": kind, "title": "请求传递路径", "source_refs": ["article:roles"],
            "nodes": [{"id": "cpu", "label": "CPU"}, {"id": "bus", "label": "片上互联"}, {"id": "mem", "label": "存储器 A"}],
            "edges": [{"from": "cpu", "to": "bus", "label": "读 0x1000"}, {"from": "bus", "to": "mem", "label": "选择 A"}]}}


class SlideTitleTests(unittest.TestCase):
    def test_legacy_section_number_is_not_the_semantic_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.pptx"
            deck = Presentation()
            page = deck.slides.add_slide(deck.slide_layouts[6])
            for y, value in ((1, "08"), (2, "二、跟着CPU读0x1000"), (3, "请求出现不等于被接收")):
                page.shapes.add_textbox(Inches(1), Inches(y), Inches(8), Inches(.5)).text = value
            page.notes_slide.notes_text_frame.text = "本章追踪 CPU 请求与响应。"
            deck.save(path)
            self.assertEqual(read_slides(path)[0].title, "二、跟着CPU读0x1000")

    @unittest.skipUnless(TEMPLATE.is_file(), "Local user template required")
    def test_section_title_is_main_visual_and_chapter_number_is_sequential(self):
        with tempfile.TemporaryDirectory() as tmp:
            content = dict(visual_page(), visual=None)
            section = {"title": "请求与响应", "layout": "section", "bullets": ["跟踪 CPU 的一次访问"], "notes": "接下来跟踪资料中的一次 CPU 访问。"}
            out = render_deck([content, content, section, content, section], Path(tmp) / "chapters.pptx", template=TEMPLATE)
            deck = Presentation(out)
            for index, ordinal in ((2, "01"), (4, "02")):
                texts = [s.text for s in deck.slides[index].shapes if s.has_text_frame]
                self.assertIn("章节 " + ordinal, texts)
                self.assertEqual(read_slides(out)[index].title, "请求与响应")
                title = next(s for s in deck.slides[index].shapes if s.has_text_frame and s.text == "请求与响应")
                marker = next(s for s in deck.slides[index].shapes if s.has_text_frame and s.text == "章节 " + ordinal)
                self.assertGreater(title.text_frame.paragraphs[0].runs[0].font.size, marker.text_frame.paragraphs[0].runs[0].font.size)


class EditableVisualTests(unittest.TestCase):
    def test_cyclic_architecture_routes_long_return_outside_forward_corridors(self):
        from authoring.render import validate_page_layout
        item = visual_page()
        item.update(title='五通道反压控制点', subtitle='', bullets=[])
        item['visual'] = {'kind':'architecture','title':'五通道反压控制点',
            'caption':'反压通过接收方拉低READY实现：Slave控制AWREADY/WREADY/ARREADY，Master控制BREADY/RREADY',
            'source_refs':item['source_refs'], 'nodes':[
                {'id':'master','label':'Master','detail':'发起请求与接收响应方'},
                {'id':'slave','label':'Slave','detail':'接收请求与返回响应方'},
                {'id':'aw','label':'AW通道'},{'id':'w','label':'W通道'},
                {'id':'ar','label':'AR通道'},{'id':'br','label':'B/R通道'}],
            'edges':[{'from':a,'to':b,'label':label} for a,b,label in [
                ('master','aw','发写地址'),('aw','slave','Slave控AWREADY'),
                ('master','w','发写数据'),('w','slave','Slave控WREADY'),
                ('master','ar','发读地址'),('ar','slave','Slave控ARREADY'),
                ('slave','br','返回响应/数据'),('br','master','Master控BREADY/RREADY')]]}
        before = copy.deepcopy(item)
        with tempfile.TemporaryDirectory() as tmp:
            for template in (None, TEMPLATE if TEMPLATE.is_file() else None):
                validate_page_layout(item, template)
                output = render_deck([item], Path(tmp)/'cycle.pptx', template=template)
                page = Presentation(output).slides[0]
                self.assertEqual(sum(s.name == 'Visual Connector' for s in page.shapes),8)
                text = ''.join(s.text.replace('\n','') for s in page.shapes if s.has_text_frame)
                for edge in item['visual']['edges']:
                    self.assertIn(edge['label'],text)
        self.assertEqual(item,before)

    def test_parallel_handshake_labels_keep_every_link_without_overlap(self):
        from authoring.render import validate_page_layout
        for count in (2, 5, 8):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as tmp:
                item = visual_page()
                item.update(title="五个通道彼此独立", subtitle="", bullets=[])
                item["visual"] = {"kind": "architecture", "title": "独立的握手通道",
                    "source_refs": item["source_refs"],
                    "nodes": [{"id": "master", "label": "Master", "detail": "发起端"},
                              {"id": "slave", "label": "Slave", "detail": "目标端"}],
                    "edges": [{"from": "slave" if i % 3 == 2 else "master",
                               "to": "master" if i % 3 == 2 else "slave",
                               "label": "VALID/READY握手"} for i in range(count)]}
                before = copy.deepcopy(item)
                for template in (None, TEMPLATE if TEMPLATE.is_file() else None):
                    validate_page_layout(item, template)
                    out = render_deck([item], Path(tmp) / "parallel.pptx", template=template)
                    page = Presentation(out).slides[0]
                    self.assertEqual(sum(s.name == "Visual Connector" for s in page.shapes), count)
                    labels = [s for s in page.shapes if s.name == "Visual Edge Label"]
                    self.assertEqual(len(labels), count)
                    self.assertTrue(all(s.text.replace("\n", "") == "VALID/READY握手" for s in labels))
                self.assertEqual(item, before)

    @unittest.skipUnless(TEMPLATE.is_file(), "Local user template required")
    def test_gui_smoke_long_connection_labels_are_rejected_before_export(self):
        from authoring.render import validate_page_layout
        item = visual_page()
        item.update(title="教学系统角色与地址约定", subtitle="", bullets=["地址表为教学约定，不是 AXI 规定", "A/B/外设是目标端，含接口逻辑"])
        item["visual"] = {"kind":"architecture", "title":"教学系统：角色、互联与地址约定",
            "caption":"CPU 与 DMA 是发起端，片上互联按地址表选择目标，存储器 A、B 与外设接口是目标端；请求向前传递，响应沿返回路径送回。地址表与接口配置均为本例教学约定。",
            "source_refs":item["source_refs"], "nodes":[
                {"id":"cpu","label":"CPU","detail":"发起端，提出读取 0x1000 的请求"},
                {"id":"dma","label":"DMA","detail":"发起端，提出向 0x2000 写入的请求"},
                {"id":"icn","label":"片上互联","detail":"按地址表选择目标，转发请求与响应"},
                {"id":"mem_a","label":"存储器 A","detail":"目标端，含接口逻辑；0x1000 处为 0x25"},
                {"id":"mem_b","label":"存储器 B","detail":"目标端，含接口逻辑；0x2000 处为 0x00"},
                {"id":"periph","label":"外设接口","detail":"目标端之一，本期不展开"}],
            "edges":[{"from":a,"to":b,"label":label} for a,b,label in [
                ("cpu","icn","发起请求：读 0x1000"),("dma","icn","发起请求：写 0x2000"),
                ("icn","mem_a","地址译码：0x1000～0x1FFF"),("icn","mem_b","地址译码：0x2000～0x2FFF"),
                ("icn","periph","地址译码：0x3000～0x3FFF"),("mem_a","icn","响应返回：数据与状态"),("icn","cpu","响应返回给发起端")]]}
        with self.assertRaisesRegex(ValueError, "标签.*重叠"):
            validate_page_layout(item, TEMPLATE)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "existing.pptx"
            output.write_bytes(b"previous deliverable")
            with self.assertRaisesRegex(ValueError, "标签.*重叠"):
                render_deck([item], output, template=TEMPLATE)
            self.assertEqual(output.read_bytes(), b"previous deliverable")

    def test_page_layout_preflight_is_in_memory_and_does_not_require_notes(self):
        from authoring.render import validate_page_layout
        item = visual_page()
        del item["notes"]
        original = copy.deepcopy(item)
        with patch("pptx.presentation.Presentation.save", side_effect=AssertionError("preflight wrote a deck")):
            self.assertIsNone(validate_page_layout(item, TEMPLATE if TEMPLATE.is_file() else None))
        self.assertEqual(item, original)
        item["title"] = "标题放不下" * 100
        with self.assertRaisesRegex(ValueError, "放不下|过长"):
            validate_page_layout(item, TEMPLATE if TEMPLATE.is_file() else None)

    @unittest.skipUnless(TEMPLATE.is_file(), "Local user template required")
    def test_real_axi_dense_architecture_keeps_node_details_and_all_connections(self):
        with tempfile.TemporaryDirectory() as tmp:
            item = visual_page()
            item["subtitle"] = ""
            item["visual"] = {"kind": "architecture", "title": "教学系统连接与请求响应方向", "caption": "教学示例：CPU 或 DMA 经片上互联访问 A、B 或外设；地址映射为本文约定，非 AXI 规定。", "source_refs": item["source_refs"], "nodes": [
                {"id":"cpu","label":"CPU","detail":"发起端，提出读/写请求"},
                {"id":"dma","label":"DMA","detail":"发起端，本例发起写请求"},
                {"id":"ic","label":"片上互联","detail":"按地址译码选择目标并转发"},
                {"id":"a","label":"存储器 A","detail":"目标端，含接口逻辑；地址 0x1000～0x1FFF"},
                {"id":"b","label":"存储器 B","detail":"目标端，含接口逻辑；地址 0x2000～0x2FFF"},
                {"id":"p","label":"外设接口","detail":"目标端，含接口逻辑；地址 0x3000～0x3FFF，本期不展开"}],
                "edges":[{"from":a,"to":b,"label":label} for a,b,label in [
                    ("cpu","ic","读请求 0x1000"),("dma","ic","写请求 0x2000"),("ic","a","按地址选择 A"),("ic","b","按地址选择 B"),
                    ("a","ic","返回数据 0x25"),("ic","cpu","返回数据与响应"),("b","ic","返回写响应"),("ic","dma","返回写响应")]]}
            output = render_deck([item], Path(tmp) / "dense.pptx", template=TEMPLATE)
            page = Presentation(output).slides[0]
            text = "".join(s.text.replace("\n", "") for s in page.shapes if s.has_text_frame)
            for node in item["visual"]["nodes"]:
                self.assertIn(node["detail"], text)
            self.assertEqual(sum(s.name == "Visual Connector" for s in page.shapes), 8)

    @unittest.skipUnless(TEMPLATE.is_file(), "Local user template required")
    def test_real_axi_five_message_sequence_with_long_caption(self):
        with tempfile.TemporaryDirectory() as tmp:
            item = visual_page("sequence")
            item["visual"].update(title="握手条件与交互顺序", caption="资料给出的逻辑顺序：VALID 表示信息有效，READY 表示能接收；等待期间发送方保持信息与 VALID 稳定。此处为逻辑条件，非时钟周期划分。",
                nodes=[{"id":"s","label":"发送方（CPU 侧）"},{"id":"r","label":"接收方（互联）"}],
                edges=[{"from":"s" if i%2==0 else "r","to":"r" if i%2==0 else "s","label":label} for i,label in enumerate([
                    "VALID 有效：信息已提供","READY 未高：暂不能接收","保持有效信息与 VALID 稳定","READY 变高：可以接收","两者同时为高：交接发生"])])
            out = render_deck([item], Path(tmp) / "handshake.pptx", template=TEMPLATE)
            self.assertEqual(sum(s.name == "Visual Connector" for s in Presentation(out).slides[0].shapes), 5)

    @unittest.skipUnless(TEMPLATE.is_file(), "Local user template required")
    def test_real_axi_page_four_keeps_two_visual_support_bullets(self):
        with tempfile.TemporaryDirectory() as tmp:
            item = visual_page()
            item.update(title="地址去哪里，数据是什么", subtitle="位置与内容，不能混为一谈", bullets=[
                "0x 只表示十六进制，不改变地址/数据含义",
                "教学示例：地址表是设计约定，不是 AXI 规定"])
            out = render_deck([item], Path(tmp) / "page-four.pptx", template=TEMPLATE)
            text = "\n".join(s.text for s in Presentation(out).slides[0].shapes if s.has_text_frame)
            for bullet in item["bullets"]:
                self.assertIn(bullet, text)

    def test_sequence_has_directional_messages_and_participant_lifelines(self):
        with tempfile.TemporaryDirectory() as tmp:
            item = visual_page("sequence")
            item["visual"]["edges"].extend([
                {"from": "mem", "to": "bus", "label": "0x25"},
                {"from": "bus", "to": "cpu", "label": "返回数据"}])
            out = render_deck([item], Path(tmp) / "sequence.pptx")
            page = Presentation(out).slides[0]
            self.assertEqual(sum(s.name.startswith("Visual Lifeline") for s in page.shapes), 3)
            arrows = [s for s in page.shapes if s.name == "Visual Connector"]
            self.assertEqual(len(arrows), 4)
            self.assertEqual(sum(bool(s._element.spPr.xfrm.flipH) for s in arrows), 2)

    def test_sequence_participant_role_details_are_preserved_with_positive_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            item = visual_page("sequence")
            roles = ["请求发起端", "地址选择", "数据提供方"]
            for node, detail in zip(item["visual"]["nodes"], roles):
                node["detail"] = detail
            out = render_deck([item], Path(tmp) / "roles.pptx")
            page = Presentation(out).slides[0]
            texts = "\n".join(s.text for s in page.shapes if s.has_text_frame)
            for role in roles:
                self.assertIn(role, texts)
            self.assertTrue(all(s.width >= 0 and s.height >= 0 for s in page.shapes))

    def test_comparison_keeps_all_evidence_and_no_template_examples(self):
        with tempfile.TemporaryDirectory() as tmp:
            item = visual_page()
            item["visual"] = {"kind": "comparison", "source_refs": item["source_refs"], "columns": [
                {"title": "协议检查", "items": ["有效与接收的规则", "响应是否符合接口约定"]},
                {"title": "功能检查", "items": ["地址选择是否正确", "数据来源是否正确"]}]}
            out = render_deck([item], Path(tmp) / "comparison.pptx")
            texts = "\n".join(s.text for s in Presentation(out).slides[0].shapes if s.has_text_frame)
            for column in item["visual"]["columns"]:
                for text in [column["title"], *column["items"]]:
                    self.assertIn(text, texts)

    def test_visual_is_preserved_in_canonical_svg_not_silently_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = build_svg_project([visual_page()], Path(tmp) / "master")
            svg = next((project / "svg_output").glob("*.svg")).read_text(encoding="utf-8")
            self.assertIn('id="content-visual"', svg)
            self.assertIn("<polygon", svg)
            self.assertIn("存储器 A", svg)

    def test_wrapped_caption_preserves_all_characters(self):
        with tempfile.TemporaryDirectory() as tmp:
            item = visual_page()
            caption = "资料说明" * 20
            item["visual"]["caption"] = caption
            out = render_deck([item], Path(tmp) / "caption.pptx", template=TEMPLATE if TEMPLATE.is_file() else None)
            text = "\n".join(s.text for s in Presentation(out).slides[0].shapes if s.has_text_frame)
            self.assertIn(caption, text.replace("\n", ""))

    def test_architecture_diagram_has_editable_nodes_connected_arrows_and_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = render_deck([visual_page()], Path(tmp) / "diagram.pptx")
            page = Presentation(out).slides[0]
            connectors = [s for s in page.shapes if s.shape_type == MSO_SHAPE_TYPE.LINE]
            self.assertEqual(len(connectors), 2)
            self.assertTrue(all(s._element.xpath(".//a:tailEnd") for s in connectors))
            texts = [s.text for s in page.shapes if s.has_text_frame]
            for label in ("CPU", "片上互联", "存储器 A", "读 0x1000", "选择 A"):
                self.assertTrue(any(label in text for text in texts), label)
            self.assertIn(visual_page()["notes"], page.notes_slide.notes_text_frame.text)

    def test_unknown_edges_and_unregistered_images_fail_without_publishing(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out.pptx"
            item = visual_page()
            item["visual"]["edges"][0]["to"] = "unknown"
            with self.assertRaisesRegex(ValueError, "节点"):
                render_deck([item], output)
            item["visual"] = {"kind": "image", "asset_id": "unknown", "source_refs": ["article:roles"]}
            with self.assertRaisesRegex(ValueError, "图片|asset"):
                render_deck([item], output)
            self.assertFalse(output.exists())

    def test_registered_source_image_is_embedded_without_modification(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "source.png"
            Image.new("RGB", (200, 100), "blue").save(image)
            before = image.read_bytes()
            item = visual_page()
            item["visual"] = {"kind": "image", "asset_id": "figure-1", "caption": "资料中的连接图", "source_refs": ["article:roles"]}
            out = render_deck([item], root / "image.pptx", assets={"figure-1": {"path": str(image)}})
            pictures = [s for s in Presentation(out).slides[0].shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
            self.assertEqual(len(pictures), 1)
            self.assertEqual(image.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
