import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import pymupdf as fitz
from pptx import Presentation
from pptx.util import Inches

from authoring.sources import SourceExtractionError, _resolve_tessdata, extract_source, extract_sources, split_text


def write_word(path, content):
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + content + '</w:body></w:document>')


class SourceExtractionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_chinese_encodings_and_source_order(self):
        paths = []
        for encoding in ['utf-8-sig', 'gb18030', 'utf-16']:
            path = self.root / (encoding + '.txt')
            path.write_bytes('标题\n复位信号先拉高，随后采样。'.encode(encoding))
            paths.append(path)
        documents = extract_sources(paths)
        self.assertEqual([Path(d.path) for d in documents], paths)
        for document in documents:
            self.assertIn('复位信号先拉高', document.text)
            self.assertTrue(document.sections[0].id.startswith(document.id))
            self.assertTrue(document.to_dict()['sections'][0]['locator'])

    def test_chunking_retains_entire_long_material_and_markdown(self):
        text = '# 第一章\n' + ('甲乙丙。长文本。\n' * 2700) + '\n# 最后一章\n终点不能丢失'
        parts = split_text(text, 300)
        self.assertEqual(''.join(parts), text)
        self.assertTrue(all(len(part) <= 300 for part in parts))
        path = self.root / 'long.md'
        path.write_bytes(text.encode('utf-8'))
        document = extract_source(path, max_chunk_chars=300)
        self.assertIn('终点不能丢失', document.sections[-1].text)
        self.assertEqual(document.title, '第一章')
        self.assertEqual(''.join(section.text for section in document.sections), text)
        self.assertEqual(len({s.id for s in document.sections}), len(document.sections))

    def test_same_basename_and_repeated_inputs_have_unique_citations(self):
        paths = []
        for folder in ['one', 'two']:
            directory = self.root / folder
            directory.mkdir()
            path = directory / 'source.txt'
            path.write_text('same text', encoding='utf-8')
            paths.append(path)
        documents = extract_sources(paths + [paths[0]])
        self.assertEqual(len({document.id for document in documents}), 3)
        self.assertEqual(len({s.id for document in documents for s in document.sections}), 3)
        self.assertEqual(documents[0].id, extract_source(paths[0]).id)

    def test_docx_and_word_alias_preserve_interleaved_table_and_source(self):
        xml = '<w:p><w:r><w:t>介绍</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>字段</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>含义</w:t></w:r></w:p></w:tc></w:tr></w:tbl><w:p><w:r><w:t>结论</w:t></w:r></w:p>'
        for suffix in ['.docx', '.word', '.doc']:
            path = self.root / ('test' + suffix)
            write_word(path, xml)
            before = hashlib.sha256(path.read_bytes()).hexdigest()
            document = extract_source(path)
            self.assertEqual([c.text for c in document.sections], ['介绍', '字段 | 含义', '结论'])
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
            self.assertEqual(document.sections[1].locator, '表格 1')

    def test_word_headers_footnotes_and_linebreaks_are_preserved(self):
        path = self.root / 'notes.docx'
        write_word(path, '<w:p><w:r><w:t>上行</w:t><w:br/><w:t>下行</w:t></w:r></w:p>')
        with zipfile.ZipFile(path, 'a') as archive:
            archive.writestr('word/footnotes.xml', '<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:footnote w:id="1"><w:p><w:r><w:t>脚注解释</w:t></w:r></w:p></w:footnote></w:footnotes>')
        document = extract_source(path)
        self.assertIn('上行\n下行', document.text)
        self.assertIn('脚注解释', document.text)

    def test_legacy_word_dispatch_uses_format_signature(self):
        path = self.root / 'legacy.word'
        path.write_bytes(bytes.fromhex('D0CF11E0A1B11AE1') + b'fixture')
        # Some real binary Word documents contain embedded ZIP data: checking
        # is_zipfile before the OLE signature incorrectly routes those as DOCX.
        with zipfile.ZipFile(path, 'a') as archive:
            archive.writestr('embedded/theme.xml', '<theme/>')
        self.assertTrue(zipfile.is_zipfile(path))
        def convert(source, target):
            self.assertEqual(source, path.resolve())
            write_word(target, '<w:p><w:r><w:t>旧版内容</w:t></w:r></w:p>')
        with patch('authoring.sources._convert_legacy_word', side_effect=convert) as conversion:
            document = extract_source(path)
        conversion.assert_called_once()
        self.assertIn('旧版内容', document.text)
        self.assertEqual(document.path, str(path.resolve()))

    def test_non_word_content_has_actionable_error(self):
        path = self.root / 'bad.word'
        path.write_text('plain fake word', encoding='utf-8')
        with self.assertRaisesRegex(SourceExtractionError, 'Word|DOCX|docx'):
            extract_source(path)

    def test_pptx_slide_order_tables_and_notes(self):
        path = self.root / 'slides.pptx'
        deck = Presentation()
        for index in range(2):
            slide = deck.slides.add_slide(deck.slide_layouts[1])
            slide.shapes.title.text = f'标题 {index + 1}'
            slide.placeholders[1].text = f'页面正文 {index + 1}'
            slide.notes_slide.notes_text_frame.text = f'详细口播 {index + 1}'
        table = deck.slides[0].shapes.add_table(1, 2, Inches(1), Inches(3), Inches(5), Inches(1)).table
        table.cell(0, 0).text = 'AXI'
        table.cell(0, 1).text = '总线'
        deck.save(path)
        document = extract_source(path)
        self.assertIn('AXI | 总线', document.text)
        self.assertIn('详细口播 1', document.text)
        self.assertLess(document.text.index('详细口播 1'), document.text.index('标题 2'))
        self.assertTrue(any(c.locator == '幻灯片 1 · Notes' for c in document.sections))

    def test_pdf_page_locators_and_final_page(self):
        path = self.root / 'pages.pdf'
        pdf = fitz.open()
        for text in ['first fact', 'last fact']:
            page = pdf.new_page()
            page.insert_text((50, 50), text)
        pdf.save(path)
        pdf.close()
        document = extract_source(path)
        self.assertEqual([c.locator for c in document.sections], ['第 1 页', '第 2 页'])
        self.assertIn('last fact', document.text)

    def make_scanned_pdf(self, path, include_text_page=False):
        from PIL import Image
        import io
        image = Image.new('RGB', (320, 200), 'gray')
        stream = io.BytesIO()
        image.save(stream, 'PNG')
        pdf = fitz.open()
        if include_text_page:
            pdf.new_page().insert_text((50, 50), 'extractable introduction')
        page = pdf.new_page(width=320, height=200)
        page.insert_image(page.rect, stream=stream.getvalue())
        pdf.save(path)
        pdf.close()

    def test_scanned_or_mixed_pdf_never_silently_discards_pages(self):
        for mixed in [False, True]:
            path = self.root / f'scanned-{mixed}.pdf'
            self.make_scanned_pdf(path, mixed)
            with self.assertRaisesRegex(SourceExtractionError, 'OCR'):
                extract_source(path)

    def test_scanned_pdf_can_export_image_evidence_for_vision(self):
        path = self.root / 'scan.pdf'
        self.make_scanned_pdf(path)
        document = extract_source(path, asset_dir=self.root / 'evidence', allow_image_only=True)
        self.assertTrue(document.warnings)
        self.assertEqual(document.sections[0].asset_ids, [document.assets[0]['id']])
        self.assertTrue(Path(document.assets[0]['path']).is_file())
        self.assertTrue(document.assets[0]['needs_ocr'])

    def test_configured_ocr_retains_page_provenance(self):
        path = self.root / 'scan.pdf'
        self.make_scanned_pdf(path)
        with patch('authoring.sources._ocr_page', return_value='扫描识别的正文') as ocr:
            document = extract_source(path, ocr=True, ocr_language='chi_sim')
        ocr.assert_called_once()
        self.assertIn('扫描识别的正文', document.text)
        self.assertIn('第 1 页', document.sections[0].locator)

    def test_empty_ocr_result_is_not_accepted_as_success(self):
        path = self.root / 'scan.pdf'
        self.make_scanned_pdf(path)
        with patch('authoring.sources._ocr_page', return_value='  '):
            with self.assertRaisesRegex(SourceExtractionError, 'OCR'):
                extract_source(path, ocr=True)

    def test_bundled_ocr_language_data_requires_all_requested_languages(self):
        language_dir = self.root / 'tessdata'
        language_dir.mkdir()
        (language_dir / 'eng.traineddata').touch()
        with patch('authoring.sources._BUNDLED_TESSDATA_DIR', language_dir), patch.dict('os.environ', {}, clear=True):
            self.assertEqual(_resolve_tessdata(None, 'eng'), str(language_dir))
            self.assertIsNone(_resolve_tessdata(None, 'chi_sim+eng'))
            (language_dir / 'chi_sim.traineddata').touch()
            self.assertEqual(_resolve_tessdata(None, 'chi_sim+eng'), str(language_dir))
            self.assertEqual(_resolve_tessdata(str(self.root), 'eng'), str(self.root))

    def test_empty_missing_unsupported_and_invalid_limit_fail_clearly(self):
        path = self.root / 'empty.txt'
        path.touch()
        with self.assertRaisesRegex(SourceExtractionError, '内容|文本'):
            extract_source(path)
        with self.assertRaises(SourceExtractionError):
            extract_source(self.root / 'missing.txt')
        with self.assertRaises(ValueError):
            split_text('x', 0)
        path = self.root / 'unsupported.exe'
        path.touch()
        with self.assertRaisesRegex(SourceExtractionError, '格式'):
            extract_source(path)


if __name__ == '__main__':
    unittest.main()
