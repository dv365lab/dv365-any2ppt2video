import json
from pathlib import Path
import unittest
from unittest.mock import patch

import pymupdf as fitz

from authoring.assets import collect_assets
from authoring.sources import SourceChunk, SourceDocument
from authoring.workflow import run_workflow
from tests import test_english_workflow as _fixtures


class OfficeFigureWorkflowTests(unittest.TestCase):
    enter_patch = _fixtures.EnglishWorkflowTests.enter_patch
    make_outline = _fixtures.EnglishWorkflowTests.make_outline
    make_slide = _fixtures.EnglishWorkflowTests.make_slide
    make_content = _fixtures.EnglishWorkflowTests.make_content
    make_notes = _fixtures.EnglishWorkflowTests.make_notes
    render_deck = _fixtures.EnglishWorkflowTests.render_deck
    run_video = _fixtures.EnglishWorkflowTests.run_video
    run_avatar = _fixtures.EnglishWorkflowTests.run_avatar
    english_outline = _fixtures.EnglishWorkflowTests.english_outline
    english_content = _fixtures.EnglishWorkflowTests.english_content
    english_notes = _fixtures.EnglishWorkflowTests.english_notes
    configure_english = _fixtures.EnglishWorkflowTests.configure_english

    def setUp(self):
        _fixtures.EnglishWorkflowTests.setUp(self)
        self.office = self.root / 'native-diagram.docx'
        self.office.write_bytes(b'Office reader is isolated in these routing tests')
        self.document = SourceDocument('office1', str(self.office), 'Native diagrams',
            sections=[SourceChunk('office1:s0001', '第 1 页', '复位保持两个时钟周期后检查空闲状态。')],
            metadata={'rendered_pdf_path': str(self.root / 'source.pdf')})

    def test_english_office_uses_rendered_page_reader(self):
        self.configure_english()
        with patch('authoring.office_sources.extract_office_source', return_value=self.document) as reader, \
                patch('authoring.workflow.collect_assets', return_value=[]):
            result = run_workflow([self.office], self.output, **self.options, english_only=True)
        reader.assert_called_once()
        self.assertEqual(reader.call_args.args[0], self.office.resolve())
        saved = json.loads(Path(result['sources']).read_text(encoding='utf-8'))[0]
        self.assertEqual(saved['path'], str(self.office))
        self.assertEqual(saved['sections'][0]['locator'], '第 1 页')

    def test_chinese_and_visuals_off_do_not_invoke_office_rendering(self):
        for english, visuals in ((False, 'auto'), (True, 'off')):
            with self.subTest(english=english, visuals=visuals), \
                    patch('authoring.office_sources.extract_office_source') as reader, \
                    patch('authoring.workflow.extract_sources', return_value=[self.document]) as sources, \
                    patch('authoring.workflow.collect_assets', return_value=[]):
                if english:
                    self.configure_english()
                run_workflow([self.office], self.output, **self.options, english_only=english, visuals=visuals)
                reader.assert_not_called()
                self.assertNotIn('source_reader', sources.call_args.kwargs)

    def test_graphics_only_office_page_cannot_be_silently_dropped(self):
        self.document.sections[0].text = ''
        self.document.sections[0].asset_ids = ['page-image']
        with patch('authoring.office_sources.extract_office_source', return_value=self.document), \
                patch('authoring.workflow.collect_assets', return_value=[]), \
                self.assertRaisesRegex(ValueError, '纯图形页面'):
            run_workflow([self.office], self.output, **self.options, english_only=True)
        self.planner.assert_not_called()

    def test_asset_collection_reads_rendered_pdf_but_keeps_original_office_provenance(self):
        pdf = fitz.open()
        page = pdf.new_page(width=960, height=540)
        for x, label in ((100, 'Request'), (365, 'Queue'), (630, 'Response')):
            page.draw_rect(fitz.Rect(x, 220, x+170, 340), color=(0, .2, .5), fill=(.8, .9, 1), width=2)
            page.insert_text((x+25, 285), label, fontsize=22)
        for x in (270, 535):
            page.draw_line(fitz.Point(x, 280), fitz.Point(x+95, 280), width=3)
        rendered = Path(self.document.metadata['rendered_pdf_path'])
        pdf.save(rendered)
        pdf.close()
        assets = collect_assets([self.document], self.root / 'assets', pdf_figures=True)
        figures = [asset for asset in assets if asset.get('figure')]
        self.assertTrue(figures)
        self.assertTrue(all(asset['figure']['document_id'] == self.document.id for asset in figures))
        self.assertTrue(all('office1:s0001' in asset['source_refs'] for asset in figures))
        self.assertTrue(all(origin['source_path'] == str(self.office)
                            for asset in figures for origin in asset['origins']))


if __name__ == '__main__':
    unittest.main()
