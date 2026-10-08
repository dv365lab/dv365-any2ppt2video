import tempfile
import json
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from authoring.planning import Planner, validate_outline, validate_slide_content
from authoring.sources import SourceChunk, SourceDocument, extract_source


class VisualPlanningTests(unittest.TestCase):
    sources = [{"id": "doc:s1", "text": "CPU 向互联提出读请求，互联把请求发给存储器 A，数据再返回 CPU。"}]
    expected = {"index": 1, "title": "CPU 读取数据", "content_points": ["请求和返回"],
                "layout": "content", "slide_type": "content", "source_refs": ["doc:s1"],
                "visual_kind": "architecture", "visual_goal": "展示参与者和请求路径"}

    def content(self):
        return {**self.expected, "subtitle": "", "bullets": ["读请求必须到达正确目标"], "columns": [],
                "visual": {"kind": "architecture", "title": "读取路径", "caption": "教学系统的请求路径",
                    "nodes": [{"id": "cpu", "label": "CPU"}, {"id": "ic", "label": "互联"}, {"id": "mem", "label": "存储器 A"}],
                    "edges": [{"from": "cpu", "to": "ic", "label": "读地址"}, {"from": "ic", "to": "mem", "label": "译码到 A"}],
                    "source_refs": ["doc:s1"]}}

    def test_visual_semantics_survive_content_validation(self):
        result = validate_slide_content(self.content(), {"doc:s1"}, self.expected)
        self.assertEqual(result["visual"]["nodes"][2]["label"], "存储器 A")
        self.assertEqual(result["visual"]["edges"][0]["from"], "cpu")

    def test_output_example_contains_nested_source_refs_for_every_diagram_kind(self):
        from authoring.prompts import slide_prompt
        for kind in ('architecture', 'flow', 'sequence', 'comparison', 'image', 'none'):
            with self.subTest(kind=kind):
                planned = dict(self.expected, visual_kind=kind)
                text = slide_prompt({'title': '课程', 'slides': [planned]}, planned, self.sources,
                                    audience='', language='zh-CN', template={},
                                    assets=[{'id': 'figure1', 'source_refs': ['doc:s1']}])
                output = text.split('返回 JSON：\n', 1)[1]
                sample, _ = json.JSONDecoder().raw_decode(output)
                self.assertEqual(sample['visual']['kind'], kind)
                if kind != 'none':
                    self.assertEqual(sample['visual']['source_refs'], ['doc:s1'])
                    self.assertIn('不能缺省、为 null 或 []', text)
                else:
                    self.assertNotIn('source_refs', sample['visual'])

    def test_missing_or_null_visual_refs_still_require_model_repair(self):
        for refs in (None, []):
            item = self.content()
            item['visual']['source_refs'] = refs
            with self.assertRaisesRegex(ValueError, 'visual.source_refs'):
                validate_slide_content(item, {'doc:s1'}, self.expected)


    def test_bad_graph_edges_and_invented_sources_rejected(self):
        for mutation in (lambda visual: visual["edges"][0].update(to="unknown"),
                         lambda visual: visual.update(source_refs=["invented"]),
                         lambda visual: visual["nodes"][1].update(id="cpu")):
            item = self.content()
            mutation(item["visual"])
            with self.assertRaises(ValueError):
                validate_slide_content(item, {"doc:s1"}, self.expected)

    def test_oversized_graph_feedback_gives_counts_and_preserves_relationship_facts(self):
        item = self.content()
        item['visual']['nodes'] = [{'id': f'node{i}', 'label': f'节点{i}'} for i in range(7)]
        item['visual']['edges'] *= 5
        with self.assertRaises(ValueError) as caught:
            validate_slide_content(item, {'doc:s1'}, self.expected)
        message = str(caught.exception)
        for detail in ('当前 7', '10 条', '连线', '完整保留'):
            self.assertIn(detail, message)

    def test_all_independent_page_errors_are_reported_together(self):
        item = self.content()
        item['visual']['edges'][0]['to'] = 'cpu'
        item['bullets'] = ['有效信息必须保持稳定直到接收方完成握手。' * 4, '控制有效', '保持数据']
        item['title'] = '超过模板允许容量的长标题'
        with self.assertRaises(ValueError) as caught:
            validate_slide_content(item, {'doc:s1'}, self.expected, template={'limits': {'title_chars': 6}})
        message = str(caught.exception)
        for detail in ('自环', '0–2', '1–40', 'title', '6'):
            self.assertIn(detail, message)
        self.assertIn('完整保留', message)

    def test_visual_prompt_effective_limits_match_the_validator(self):
        from authoring.prompts import slide_prompt
        planned = dict(self.expected, visual_kind='sequence')
        template = {'limits': {'title_chars': 22, 'subtitle_chars': 30, 'max_bullets': 4, 'bullet_chars': 50}}
        text = slide_prompt({'title': '课程', 'slides': [planned]}, planned, self.sources,
                            audience='', language='zh-CN', template=template)
        capacity, _ = json.JSONDecoder().raw_decode(text.split('本页生效文字容量：', 1)[1])
        self.assertEqual((capacity['min_bullets'], capacity['max_bullets'], capacity['bullet_chars'],
                          capacity['subtitle_chars']), (0, 2, 40, 26))
        self.assertIn('不支持自环', text)

    def test_every_oversized_edge_label_reports_its_index_and_actual_character_count(self):
        item = self.content()
        item['visual']['edges'][0]['label'] = 'RVALID+RDATA/RRESP/RID/RLAST'
        item['visual']['edges'][1]['label'] = 'C' * 30
        with self.assertRaises(ValueError) as caught:
            validate_slide_content(item, {'doc:s1'}, self.expected)
        message = str(caught.exception)
        for detail in ('edges[0]', 'edges[1]', '28', '30', '24', 'caption', '完整保留'):
            self.assertIn(detail, message)

    def test_invalid_model_page_is_retained_as_rejected_draft_not_accepted(self):
        item = self.content()
        item['bullets'] = ['长说明' * 20]
        class Client:
            def generate_json(self, system, prompt, validator):
                return validator(item)
        with tempfile.TemporaryDirectory() as tmp:
            planner = Planner(Client(), rejected_dir=Path(tmp))
            with self.assertRaises(ValueError):
                planner.generate_slide_content({'title':'课程','slides':[self.expected]}, self.expected, self.sources)
            drafts = list(Path(tmp).glob('content-001-*.json'))
            self.assertEqual(len(drafts), 1)
            draft = json.loads(drafts[0].read_text('utf-8'))
            self.assertEqual(draft['candidate']['bullets'], item['bullets'])
            self.assertEqual(draft['status'], 'rejected')
            self.assertIn('1–40', draft['error'])

    def test_visual_outline_hints_are_retained(self):
        result = validate_outline({"title": "AXI", "slides": [self.expected]}, {"doc:s1"})
        self.assertEqual(result["slides"][0]["visual_kind"], "architecture")

    def test_image_requires_registered_asset_id(self):
        content = self.content()
        content["visual"] = {"kind": "image", "title": "来源图片", "caption": "原始架构图",
                             "asset_id": "missing", "source_refs": ["doc:s1"]}
        with self.assertRaises(ValueError):
            validate_slide_content(content, {"doc:s1"}, self.expected, assets=[])
        assets = [{"id": "missing", "path": "verified.png", "source_refs": ["doc:s1"]}]
        self.assertEqual(validate_slide_content(content, {"doc:s1"}, self.expected, assets=assets)["visual"]["asset_id"], "missing")
        with self.assertRaises(ValueError):
            validate_slide_content(content, {"doc:s1"}, self.expected,
                                   assets=[{"id": "missing", "source_refs": ["other-doc"]}])

    def test_planned_diagram_cannot_silently_become_plain_bullets(self):
        content = self.content()
        content.pop("visual")
        class Client:
            def generate_json(self, system, prompt, validator):
                return validator(content)
        with self.assertRaisesRegex(ValueError, "visual_kind"):
            Planner(Client()).generate_slide_content({"title": "AXI", "slides": [self.expected]},
                                                     self.expected, self.sources)

    def test_sequence_bounds_and_comparison_schema(self):
        content = self.content()
        content["visual"]["kind"] = "sequence"
        content["visual"]["edges"] *= 4
        with self.assertRaises(ValueError):
            validate_slide_content(content, {"doc:s1"}, self.expected)
        content["visual"] = {"kind": "comparison", "title": "区别", "caption": "",
            "columns": [{"title": "请求", "items": ["CPU 给出地址"]}, {"title": "响应", "items": ["存储器返回数据"]}],
            "source_refs": ["doc:s1"]}
        self.assertEqual(len(validate_slide_content(content, {"doc:s1"}, self.expected)["visual"]["columns"]), 2)

    def test_legacy_text_only_content_remains_valid(self):
        content = self.content()
        content.pop("visual")
        self.assertEqual(validate_slide_content(content, {"doc:s1"}, self.expected)["bullets"], content["bullets"])

    def test_model_plans_visual_and_adaptive_notes_explain_it(self):
        prompts = []
        responses = [self.content(), {"notes": "CPU 的请求经互联到达存储器 A。", "source_refs": ["doc:s1"]}]
        class Client:
            def generate_json(self, system, prompt, validator):
                prompts.append(prompt)
                return validator(responses.pop(0))
        planner = Planner(Client(), visuals="auto", assets=[])
        slide = planner.generate_slide({"title": "AXI", "slides": [self.expected]}, self.expected,
                                       self.sources, notes_words=None)
        self.assertIn("visual", slide)
        self.assertIn("architecture", prompts[0])
        self.assertIn("译码到 A", prompts[1])


class SourceAssetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='图片 素材 ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def png(self, name='架构 图.png'):
        from PIL import Image
        path = self.root / name
        Image.new('RGB', (320, 180), 'teal').save(path)
        return path

    def test_markdown_local_assets_have_provenance_and_external_paths_rejected(self):
        from authoring.assets import collect_assets
        image = self.png()
        original = image.read_bytes()
        source = self.root / 'article.md'
        source.write_text('# CPU 读取\n互联负责路由。\n![互联架构](<架构 图.png>)\n![remote](https://example.invalid/x.png)\n![outside](../outside.png)', encoding='utf-8')
        document = extract_source(source)
        assets = collect_assets([document], self.root / 'out' / 'assets')
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0]['caption'], '互联架构')
        self.assertEqual(assets[0]['source_refs'], [document.sections[0].id])
        self.assertEqual(assets[0]['width'], 320)
        self.assertEqual(document.sections[0].asset_ids, [assets[0]['id']])
        self.assertEqual(image.read_bytes(), original)
        self.assertTrue(any('外部' in item or '目录' in item for item in document.warnings))

    def test_reference_style_and_invalid_image_have_explicit_outcomes(self):
        from authoring.assets import collect_assets
        image = self.png()
        (self.root / 'bad.png').write_bytes(b'not an image')
        source = self.root / 'reference.md'
        source.write_text('# 图像\n![架构][arch]\n![损坏](bad.png)\n\n[arch]: <架构 图.png>', encoding='utf-8')
        doc = extract_source(source, max_chunk_chars=30)
        records = collect_assets([doc], self.root / 'assets')
        self.assertEqual(len(records), 1)
        self.assertTrue(any('解码' in warning for warning in doc.warnings))

    def test_docx_embedded_image_is_extracted_from_local_relationship(self):
        from authoring.assets import collect_assets
        image = self.png()
        source = self.root / 'article.docx'
        with zipfile.ZipFile(source, 'w') as archive:
            archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body><w:p><w:r><w:t>互联架构说明</w:t><w:drawing><a:blip r:embed="rIdImg"/></w:drawing></w:r></w:p></w:body></w:document>')
            archive.writestr('word/_rels/document.xml.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rIdImg" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/></Relationships>')
            archive.writestr('word/media/image1.png', image.read_bytes())
        document = extract_source(source)
        assets = collect_assets([document], self.root / 'assets')
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0]['source_refs'], [document.sections[0].id])

    def test_legacy_word_ole_signature_wins_over_embedded_zip(self):
        from authoring.assets import collect_assets
        image = self.png()
        source = self.root / 'legacy.doc'
        source.write_bytes(bytes.fromhex('D0CF11E0A1B11AE1') + b'legacy-container')
        with zipfile.ZipFile(source, 'a') as archive:
            archive.writestr('theme/theme1.xml', '<theme/>')
        self.assertTrue(zipfile.is_zipfile(source))
        original = source.read_bytes()
        document = SourceDocument('legacy', str(source), '旧版文档',
            sections=[SourceChunk('legacy:s1', '段落 1', '互联架构说明')])
        def convert(path, output):
            self.assertEqual(path, source.resolve())
            with zipfile.ZipFile(output, 'w') as archive:
                archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body><w:p><w:r><w:t>互联架构说明</w:t><w:drawing><a:blip r:embed="rIdImg"/></w:drawing></w:r></w:p></w:body></w:document>')
                archive.writestr('word/_rels/document.xml.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rIdImg" Target="media/image.png"/></Relationships>')
                archive.writestr('word/media/image.png', image.read_bytes())
        with patch('authoring.sources._convert_legacy_word', side_effect=convert) as conversion:
            assets = collect_assets([document], self.root / 'assets')
        conversion.assert_called_once()
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0]['source_refs'], ['legacy:s1'])
        self.assertEqual(source.read_bytes(), original)

    def test_actual_potx_asset_container_is_supported_in_memory(self):
        from authoring.assets import collect_assets
        from pptx import Presentation
        from pptx.util import Inches
        pptx, potx = self.root / 'source.pptx', self.root / 'template.potx'
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = '架构图'
        slide.shapes.add_picture(str(self.png()), Inches(1), Inches(2), width=Inches(3))
        deck.save(pptx)
        with zipfile.ZipFile(pptx) as original, zipfile.ZipFile(potx, 'w') as target:
            for entry in original.infolist():
                blob = original.read(entry.filename)
                if entry.filename == '[Content_Types].xml':
                    blob = blob.replace(b'presentationml.presentation.main+xml', b'presentationml.template.main+xml')
                target.writestr(entry, blob)
        raw = potx.read_bytes()
        document = SourceDocument('potx', str(potx), '模板',
            sections=[SourceChunk('potx:s1', '幻灯片 1', '架构图')])
        assets = collect_assets([document], self.root / 'assets')
        self.assertEqual(len(assets), 1)
        self.assertEqual(potx.read_bytes(), raw)

    def test_word_image_only_paragraph_uses_nearby_caption_context(self):
        from authoring.assets import collect_assets
        image = self.png()
        source = self.root / 'caption.docx'
        with zipfile.ZipFile(source, 'w') as archive:
            archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body><w:p><w:r><w:drawing><a:blip r:embed="rIdImg"/></w:drawing></w:r></w:p><w:p><w:r><w:t>图1：互联架构</w:t></w:r></w:p></w:body></w:document>')
            archive.writestr('word/_rels/document.xml.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rIdImg" Target="media/image1.png"/></Relationships>')
            archive.writestr('word/media/image1.png', image.read_bytes())
        document = extract_source(source)
        assets = collect_assets([document], self.root / 'assets')
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0]['caption'], '图1：互联架构')
        self.assertEqual(assets[0]['source_refs'], [document.sections[0].id])

    def test_pptx_and_pdf_images_are_registered_with_page_source(self):
        from authoring.assets import collect_assets
        import pymupdf as fitz
        from pptx import Presentation
        from pptx.util import Inches
        image = self.png()
        pptx = self.root / 'source.pptx'
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = '互联架构'
        slide.shapes.add_picture(str(image), Inches(1), Inches(2), width=Inches(3))
        deck.save(pptx)
        pdf = self.root / 'source.pdf'
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((30, 30), 'CPU interconnect diagram source. ' * 4)
            page.insert_image(fitz.Rect(30, 70, 350, 250), filename=str(image))
            doc.save(pdf)
        docs = [extract_source(pptx), extract_source(pdf)]
        assets = collect_assets(docs, self.root / 'assets')
        self.assertEqual(len(assets), 1)
        self.assertEqual(set(assets[0]['source_refs']), {doc.sections[0].id for doc in docs})
