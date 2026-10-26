import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import pymupdf as fitz
from pptx import Presentation
from pptx.util import Inches

from authoring import office_sources
from authoring.sources import SourceExtractionError, extract_source as ordinary_extract_source


class OfficeSourceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / 'source.pptx'
        deck = Presentation()
        for index in range(3):
            slide = deck.slides.add_slide(deck.slide_layouts[6])
            slide.shapes.add_textbox(Inches(1), Inches(1), Inches(7), Inches(1)).text = f'Source slide {index + 1}'
            slide.notes_slide.notes_text_frame.text = f'Original narration {index + 1}.'
            if index == 1:
                slide._element.set('show', '0')
        deck.save(self.source)
        self.cache = self.root / 'cache'

    def pdf(self, output, pages=3, *, text=True):
        with fitz.open() as document:
            for index in range(pages):
                page = document.new_page(width=720, height=405)
                if text:
                    page.insert_text((50, 50), f'Rendered page {index + 1}, including the final page.')
                page.draw_rect(fitz.Rect(50, 100, 250, 220), color=(0, 0, 1))
            document.save(output)

    def worker(self, source, output, status, owner, progress=None):
        self.assertNotEqual(Path(source), self.source)
        self.assertEqual(Path(source).read_bytes(), self.source.read_bytes())
        self.pdf(output)
        Path(status).write_text(json.dumps({'pages': 3, 'kind': 'powerpoint'}), encoding='utf-8')

    def test_page_sources_notes_hidden_slides_and_original_bytes_survive_cache(self):
        original = self.source.read_bytes()
        with patch.object(office_sources, '_run_worker', side_effect=self.worker) as worker:
            first = office_sources.extract_office_source(self.source, self.cache, ocr=False)
            second = office_sources.extract_office_source(self.source, self.cache, ocr=False)
        self.assertEqual(worker.call_count, 1)
        self.assertEqual(self.source.read_bytes(), original)
        expected = 'src_' + hashlib.sha256(str(self.source.resolve()).encode('utf-8') + original).hexdigest()[:16] + '_pages'
        self.assertEqual(first.id, expected)
        self.assertNotEqual(first.id, ordinary_extract_source(self.source).id)
        self.assertEqual(first.path, str(self.source.resolve()))
        self.assertEqual(first.title, self.source.stem)
        self.assertEqual(first.to_dict(), second.to_dict())
        self.assertEqual(first.metadata['page_count'], 3)
        self.assertTrue(Path(first.metadata['rendered_pdf_path']).is_file())
        for number in (1, 2, 3):
            self.assertTrue(any(section.locator == f'第 {number} 页' for section in first.sections))
            self.assertTrue(any(section.locator == f'第 {number} 页 · 原始Notes'
                                and f'Original narration {number}.' in section.text for section in first.sections))
        self.assertIn('Rendered page 3', first.text)

    def test_corrupt_cached_pdf_is_reconverted_and_revalidated(self):
        with patch.object(office_sources, '_run_worker', side_effect=self.worker) as worker:
            first = office_sources.extract_office_source(self.source, self.cache, ocr=False)
            Path(first.metadata['rendered_pdf_path']).write_bytes(b'corrupt')
            second = office_sources.extract_office_source(self.source, self.cache, ocr=False)
        self.assertEqual(worker.call_count, 2)
        self.assertIn('Rendered page 3', second.text)

    def test_missing_hidden_or_final_slide_is_rejected(self):
        def worker(source, output, status, owner, progress=None):
            self.pdf(output, pages=2)
            Path(status).write_text(json.dumps({'pages': 3, 'kind': 'powerpoint'}), encoding='utf-8')
        with patch.object(office_sources, '_run_worker', side_effect=worker), self.assertRaisesRegex(SourceExtractionError, '页数|隐藏|完整'):
            office_sources.extract_office_source(self.source, self.cache, ocr=False)

    def test_word_uses_rendered_page_provenance_without_duplicate_paragraph_sources(self):
        source = self.root / 'source.docx'
        with zipfile.ZipFile(source, 'w') as package:
            package.writestr('word/document.xml', '<document>Original paragraph</document>')
        before = source.read_bytes()
        def worker(copied, output, status, owner, progress=None):
            self.assertEqual(Path(copied).suffix, '.docx')
            self.assertEqual(Path(copied).read_bytes(), before)
            self.pdf(output, pages=2)
            Path(status).write_text(json.dumps({'pages': 2, 'kind': 'word'}), encoding='utf-8')
        with patch.object(office_sources, '_run_worker', side_effect=worker):
            result = office_sources.extract_office_source(source, self.cache, ocr=False)
        self.assertEqual([section.locator for section in result.sections], ['第 1 页', '第 2 页'])
        self.assertNotIn('Original paragraph', result.text)
        self.assertEqual(source.read_bytes(), before)

    def test_word_aliases_are_opened_with_their_real_copy_format(self):
        for extension, ooxml in (('.docx', True), ('.doc', True), ('.word', True),
                                 ('.docx', False), ('.doc', False), ('.word', False)):
            with self.subTest(extension=extension, ooxml=ooxml):
                source = self.root / ('alias-' + str(ooxml) + extension)
                if ooxml:
                    with zipfile.ZipFile(source, 'w') as package:
                        package.writestr('word/document.xml', '<document/>')
                else:
                    source.write_bytes(bytes.fromhex('D0CF11E0A1B11AE1') + b'legacy fixture')
                before = source.read_bytes()
                def worker(copied, output, status, owner, progress=None):
                    self.assertEqual(Path(copied).suffix, '.docx' if ooxml else '.doc')
                    self.assertEqual(Path(copied).read_bytes(), before)
                    self.pdf(output, pages=1)
                    Path(status).write_text(json.dumps({'pages': 1, 'kind': 'word'}), encoding='utf-8')
                with patch.object(office_sources, '_run_worker', side_effect=worker):
                    result = office_sources.extract_office_source(source, self.cache, ocr=False)
                self.assertEqual(result.metadata['extension'], extension)
                self.assertEqual(source.read_bytes(), before)

    def test_potx_preserves_slide_count_and_original_notes(self):
        source = self.root / 'source.potx'
        with zipfile.ZipFile(self.source) as existing, zipfile.ZipFile(source, 'w') as result:
            for item in existing.infolist():
                data = existing.read(item.filename)
                if item.filename == '[Content_Types].xml':
                    data = data.replace(b'presentationml.presentation.main+xml', b'presentationml.template.main+xml')
                result.writestr(item, data)
        def worker(copied, output, status, owner, progress=None):
            self.assertEqual(Path(copied).suffix, '.potx')
            self.pdf(output)
            Path(status).write_text(json.dumps({'pages': 3, 'kind': 'powerpoint'}), encoding='utf-8')
        with patch.object(office_sources, '_run_worker', side_effect=worker):
            result = office_sources.extract_office_source(source, self.cache, ocr=False)
        self.assertEqual(result.metadata['page_count'], 3)
        self.assertIn('Original narration 3.', result.text)

    def test_source_change_during_export_does_not_publish_stale_pdf(self):
        def worker(copied, output, status, owner, progress=None):
            self.pdf(output)
            Path(status).write_text(json.dumps({'pages': 3, 'kind': 'powerpoint'}), encoding='utf-8')
            with self.source.open('ab') as source:
                source.write(b'concurrent user change')
        with patch.object(office_sources, '_run_worker', side_effect=worker), \
                self.assertRaisesRegex(SourceExtractionError, '源文件.*变化'):
            office_sources.extract_office_source(self.source, self.cache, ocr=False)
        self.assertTrue(self.source.read_bytes().endswith(b'concurrent user change'))
        self.assertFalse(list(self.cache.rglob('conversion.json')))

    def test_vector_only_page_keeps_explicit_image_handoff(self):
        def worker(source, output, status, owner, progress=None):
            self.pdf(output, text=False)
            Path(status).write_text(json.dumps({'pages': 3, 'kind': 'powerpoint'}), encoding='utf-8')
        with patch.object(office_sources, '_run_worker', side_effect=worker):
            result = office_sources.extract_office_source(self.source, self.cache, ocr=False)
        pages = [section for section in result.sections if '原始Notes' not in section.locator]
        self.assertEqual(len(pages), 3)
        self.assertTrue(all(section.asset_ids for section in pages))
        self.assertEqual(len(result.assets), 3)
        self.assertTrue(all(Path(asset['path']).is_file() for asset in result.assets))

    def test_empty_office_ocr_falls_back_to_complete_page_images(self):
        real_extract = office_sources.extract_source
        def worker(source, output, status, owner, progress=None):
            self.pdf(output, text=False)
            Path(status).write_text(json.dumps({'pages': 3, 'kind': 'powerpoint'}), encoding='utf-8')
        def extract(path, **kwargs):
            if kwargs['ocr']:
                raise SourceExtractionError('PDF 第 1 页的 OCR 未识别到文本。')
            return real_extract(path, **kwargs)
        with patch.object(office_sources, '_run_worker', side_effect=worker), \
                patch.object(office_sources, 'extract_source', side_effect=extract) as extract_mock:
            result = office_sources.extract_office_source(self.source, self.cache, ocr=True)
        self.assertEqual([call.kwargs['ocr'] for call in extract_mock.call_args_list], [True, False])
        self.assertEqual(len(result.assets), 3)
        self.assertIn('office_ocr_fallback', result.metadata)
        self.assertTrue(any('未跳过' in warning for warning in result.warnings))

    def test_auto_loaded_external_relationships_are_rejected_before_office_starts(self):
        with zipfile.ZipFile(self.source, 'a') as package:
            package.writestr('ppt/slides/_rels/external.xml.rels',
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                'Target="https://example.invalid/private.png" TargetMode="External"/></Relationships>')
        with patch.object(office_sources, '_run_worker') as worker, self.assertRaisesRegex(SourceExtractionError, '外部|外链'):
            office_sources.extract_office_source(self.source, self.cache)
        worker.assert_not_called()

    def test_timeout_stops_worker_but_cannot_kill_office_that_may_have_new_user_documents(self):
        process = Mock()
        process.communicate.return_value = ('', None)
        identity = {'pid': 555, 'name': 'powerpnt.exe', 'created': 'same-process'}
        owner = self.root / 'owner.json'
        owner.write_text(json.dumps({'owned': True, **identity}), encoding='utf-8')
        with patch.object(office_sources.subprocess, 'Popen', return_value=process), \
                patch.object(office_sources.time, 'monotonic', side_effect=[0, 1000]), \
                patch.object(office_sources, '_office_identity', return_value=identity), \
                patch('win32api.OpenProcess', return_value=Mock()), \
                patch('win32api.TerminateProcess') as terminate, \
                self.assertRaisesRegex(SourceExtractionError, '超时'):
            office_sources._run_worker(self.source, self.root/'out.pdf', self.root/'status.json', self.root/'owner.json')
        process.kill.assert_called_once()
        terminate.assert_not_called()

    def test_powerpoint_export_is_read_only_hidden_and_includes_hidden_slides(self):
        app, presentation = Mock(), Mock()
        app.HWND = 123
        app.AutomationSecurity = 2
        app.DisplayAlerts = 2
        app.Presentations.Count = 0
        app.Presentations.Open.return_value = presentation
        presentation.Slides.Count = 3
        identity = {'pid': 555, 'name': 'powerpnt.exe', 'created': 'fixture-time'}
        with patch.object(office_sources, '_office_process_ids', side_effect=[set(), {555}]), \
                patch.object(office_sources, '_office_identity', return_value=identity), \
                patch('win32com.client.DispatchEx', return_value=app), \
                patch('win32process.GetWindowThreadProcessId', return_value=(1, 555)):
            result = office_sources._convert_with_com(self.source, self.root/'converted.pdf', self.root/'owner.json')
        app.Presentations.Open.assert_called_once_with(str(self.source), True, False, False)
        self.assertEqual(app.AutomationSecurity, 2)
        self.assertEqual(app.DisplayAlerts, 2)
        self.assertEqual(presentation.ExportAsFixedFormat.call_args.args[6], -1)
        self.assertEqual(result, {'pages': 3, 'kind': 'powerpoint'})
        presentation.Close.assert_called_once()
        app.Quit.assert_called_once()

    def test_preexisting_office_instance_is_not_opened_or_quit(self):
        app = Mock()
        app.HWND = 123
        app.Presentations.Count = 1
        with patch.object(office_sources, '_office_process_ids', return_value={555}), \
                patch.object(office_sources, '_office_identity', return_value={
                    'pid': 555, 'name': 'powerpnt.exe', 'created': 'old-process'}), \
                patch('win32com.client.DispatchEx', return_value=app), \
                patch('win32process.GetWindowThreadProcessId', return_value=(1, 555)), \
                self.assertRaisesRegex(SourceExtractionError, '已有|独立'):
            office_sources._convert_with_com(self.source, self.root/'out.pdf', self.root/'owner.json')
        app.Presentations.Open.assert_not_called()
        app.Quit.assert_not_called()

    def test_word_settings_are_restored_even_if_pdf_export_fails(self):
        app, document = Mock(), Mock()
        app.Documents.Count = 0
        app.Documents.Open.return_value = document
        app.AutomationSecurity, app.DisplayAlerts, app.Visible = 1, 1, True
        app.Options.UpdateLinksAtOpen = True
        app.Options.UpdateFieldsAtPrint = True
        app.Options.UpdateLinksAtPrint = True
        document.ComputeStatistics.return_value = 2
        document.ExportAsFixedFormat.side_effect = RuntimeError('simulated export error')
        with patch.object(office_sources, '_office_process_ids', side_effect=[set(), {555}]), \
                patch.object(office_sources, '_office_identity', return_value={
                    'pid': 555, 'name': 'winword.exe', 'created': 'new'}), \
                patch('win32com.client.DispatchEx', return_value=app), \
                self.assertRaisesRegex(RuntimeError, 'simulated'):
            office_sources._convert_with_com(self.root/'source.docx', self.root/'out.pdf', self.root/'owner.json')
        self.assertTrue(app.Options.UpdateLinksAtOpen)
        self.assertTrue(app.Options.UpdateFieldsAtPrint)
        self.assertTrue(app.Options.UpdateLinksAtPrint)
        self.assertEqual((app.AutomationSecurity, app.DisplayAlerts, app.Visible), (1, 1, True))
        document.Close.assert_called_once_with(SaveChanges=False)
        app.Quit.assert_called_once_with(SaveChanges=False)

    def test_new_user_document_prevents_office_quit_after_export(self):
        app, presentation = Mock(), Mock()
        app.Presentations.Count = 0
        app.Presentations.Open.return_value = presentation
        presentation.Slides.Count = 3
        presentation.Close.side_effect = lambda: setattr(app.Presentations, 'Count', 1)
        with patch.object(office_sources, '_office_process_ids', side_effect=[set(), {555}]), \
                patch.object(office_sources, '_office_identity', return_value={
                    'pid': 555, 'name': 'powerpnt.exe', 'created': 'fixture-time'}), \
                patch('win32com.client.DispatchEx', return_value=app):
            office_sources._convert_with_com(self.source, self.root/'out.pdf', self.root/'owner.json')
        presentation.Close.assert_called_once()
        app.Quit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
