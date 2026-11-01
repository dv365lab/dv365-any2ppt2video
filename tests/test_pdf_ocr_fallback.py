"""An empty OCR result needs a verified page decision, rather than an implicit skip."""
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import pymupdf as fitz
from PIL import Image

from authoring.sources import SourceExtractionError, extract_source
from authoring.pdf_ocr import PDFOCRFallback, validate_page_reading


class PDFOCRFallbackTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / 'lecture.pdf'

    def scans(self, count=3):
        with fitz.open() as pdf:
            for index in range(count):
                stream = io.BytesIO()
                Image.new('RGB', (640, 360), (240 - index * 20,) * 3).save(stream, format='PNG')
                page = pdf.new_page(width=640, height=360)
                page.insert_image(page.rect, stream=stream.getvalue())
            pdf.save(self.path)

    def test_blank_and_logo_intro_do_not_abort_later_technical_pages(self):
        self.scans()
        before = self.path.read_bytes()
        fallback = Mock(side_effect=[{'kind': 'blank', 'text': '', 'reason': '只有背景'},
                                     {'kind': 'decoration', 'text': '', 'reason': '只有品牌 Logo'}])
        with patch('authoring.sources._ocr_page', side_effect=['', '', 'ACE protocol facts']):
            document = extract_source(self.path, ocr=True, ocr_fallback=fallback)
        self.assertEqual(document.text, 'ACE protocol facts')
        self.assertEqual([section.locator for section in document.sections], ['第 3 页'])
        self.assertEqual(document.metadata['page_count'], 3)
        self.assertEqual([item['page'] for item in document.metadata['ocr_fallback_pages']], [1, 2])
        self.assertEqual(fallback.call_count, 2)
        self.assertEqual(fallback.call_args_list[0].args[1], '第 1 页')
        self.assertTrue(any('视觉' in warning and '第 1 页' in warning for warning in document.warnings))
        self.assertEqual(self.path.read_bytes(), before)

    def test_graphic_content_is_retained_with_original_page_provenance(self):
        self.scans(1)
        text = 'Master sends a request to the Interconnect.'
        fallback = Mock(return_value={'kind': 'content', 'text': text, 'reason': '框图含请求箭头'})
        with patch('authoring.sources._ocr_page', return_value=''):
            document = extract_source(self.path, ocr=True, ocr_fallback=fallback)
        self.assertEqual(document.sections[0].text, text)
        self.assertEqual(document.sections[0].locator, '第 1 页')
        self.assertEqual(document.metadata['vision_pages'], [1])
        self.assertNotIn(1, document.metadata.get('ocr_pages', []))

    def test_unknown_unreadable_or_invalid_decisions_cannot_silently_drop_content(self):
        self.scans(1)
        for reading in ({'kind': 'unreadable', 'text': '', 'reason': '无法辨认'},
                        {'kind': 'content', 'text': ''}, {'kind': 'unknown', 'text': ''},
                        {'kind': 'blank', 'text': 'must preserve this text'}):
            with self.subTest(reading=reading), patch('authoring.sources._ocr_page', return_value=''):
                with self.assertRaisesRegex(SourceExtractionError, '第 1 页'):
                    extract_source(self.path, ocr=True, ocr_fallback=Mock(return_value=reading))

    def test_good_ocr_does_not_invoke_vision_and_empty_ocr_stays_strict_without_fallback(self):
        self.scans(1)
        fallback = Mock(side_effect=AssertionError('unnecessary vision request'))
        with patch('authoring.sources._ocr_page', return_value='source fact'):
            document = extract_source(self.path, ocr=True, ocr_fallback=fallback)
        self.assertEqual(document.text, 'source fact')
        fallback.assert_not_called()
        with patch('authoring.sources._ocr_page', return_value=''):
            with self.assertRaisesRegex(SourceExtractionError, 'OCR'):
                extract_source(self.path, ocr=True)

    def test_whole_page_decisions_are_cached_and_revalidated(self):
        self.scans(1)
        class Client:
            calls = 0
            def generate_json(self, system, prompt, validator, *, images):
                self.calls += 1
                self.assert_image = images[0]
                return validator({'kind': 'decoration', 'text': '', 'reason': '只有 Logo'})
        client = Client()
        fallback = PDFOCRFallback(client, self.root / 'cache')
        with fitz.open(self.path) as pdf:
            first = fallback(pdf[0], '第 1 页')
            self.assertEqual(fallback(pdf[0], '第 1 页'), first)
            self.assertEqual(client.calls, 1)
            cached, = (self.root / 'cache').glob('*.json')
            cached.write_text('{"kind":"blank","text":"must keep this content"}', encoding='utf-8')
            self.assertEqual(fallback(pdf[0], '第 1 页'), first)
        self.assertEqual(client.calls, 2)
        self.assertTrue(client.assert_image.startswith(b'\x89PNG'))

    def test_unreadable_decisions_are_not_cached(self):
        self.scans(1)
        class Client:
            def generate_json(self, system, prompt, validator, *, images):
                return validator({'kind': 'unreadable', 'text': '', 'reason': '扫描模糊'})
        cache = self.root / 'cache'
        with fitz.open(self.path) as pdf:
            PDFOCRFallback(Client(), cache)(pdf[0], '第 1 页')
        self.assertFalse(cache.exists())
        for data in ({'kind': 'content', 'text': ' '}, {'kind': 'blank', 'text': 'fact'},
                     {'kind': 'skip', 'text': ''}, {'kind': 'content', 'text': 'a' * 12001}):
            with self.subTest(data_kind=data['kind']), self.assertRaises(ValueError):
                validate_page_reading(data)


if __name__ == '__main__':
    unittest.main()
