"""Presentation copy must not expose authoring/source bookkeeping language."""
import copy
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile
import re

from authoring.planning import validate_slide_content, validate_notes
from authoring.render import render_deck
from authoring.presentation_text import normalize_public_item, normalize_public_text


class PresentationTextTests(unittest.TestCase):
    def test_material_word_and_source_page_references_are_not_public_copy(self):
        text = ('原资料第3页的转写中，Update memory为浅绿色；第 4 页中为绿色。'
                '资料没有给出颜色图例；BROADCAST*=0、32 bits、0x9000 均须保留。')
        cleaned = normalize_public_text(text)
        self.assertNotIn('资料', cleaned)
        self.assertNotRegex(cleaned, r'第\s*\d+\s*页')
        self.assertIn('浅绿色', cleaned)
        self.assertIn('绿色', cleaned)
        self.assertIn('未给出', cleaned)
        for literal in ('BROADCAST*=0', '32 bits', '0x9000'):
            self.assertIn(literal, cleaned)
        self.assertEqual(normalize_public_text(cleaned), cleaned)

    def test_page_reference_variants_are_removed_in_notes_and_visible_fields(self):
        for reference in ('资料第12页', '资料第xx页', '原资料第十二页', '第 12 页', '第xx页',
                          '第一页', '第３页', '第12–14页', '第12至第14页'):
            with self.subTest(reference=reference):
                cleaned = validate_notes(reference + '说明32位数据条件。')
                self.assertNotIn('资料', cleaned)
                self.assertNotIn(reference, cleaned)
                self.assertIn('32位', cleaned)
        item = {'title': '资料目录列出的主题', 'bullets': ['第3页：浅绿；第4页：绿色', '第3页无时间刻度'],
                'notes': '资料没有给出图例，不能推断含义。', 'source_refs': ['source1'],
                'asset_id': '原资料-asset', 'path': 'F:/资料/原图.png'}
        cleaned = normalize_public_item(item)
        self.assertNotIn('资料', cleaned['title'] + cleaned['notes'])
        self.assertNotIn('第3页', str(cleaned['bullets']))
        self.assertEqual(cleaned['source_refs'], item['source_refs'])
        self.assertEqual(cleaned['asset_id'], item['asset_id'])
        self.assertEqual(cleaned['path'], item['path'])

    def test_memory_page_index_is_rephrased_without_deleting_technical_value(self):
        text = normalize_public_text('物理内存第4页对应 PTE=0x9000；资料第12页未给出其他条件。')
        self.assertIn('物理内存页4', text)
        self.assertIn('PTE=0x9000', text)
        self.assertNotIn('资料', text)
        self.assertNotRegex(text, r'第\s*\d+\s*页')

    def content(self):
        return {'index': 1, 'title': '原资料结构图', 'subtitle': '原文中的说明',
                'layout': 'content', 'slide_type': 'content', 'source_refs': ['source1'],
                'bullets': ['资料第3页的原图显示 AR、AC、CD 与 R 通道', '原文未提供 BROADCAST*=0 的其他条件'],
                'columns': [], 'visual': {'kind': 'none', 'caption': '原图不含时间刻度'}}

    def test_visible_copy_and_notes_are_cleaned_without_changing_input_or_technical_literals(self):
        candidate = self.content()
        original = copy.deepcopy(candidate)
        checked = validate_slide_content(candidate, {'source1'}, candidate)
        text = str(checked)
        for word in ('原图', '原资料', '原文', '资料', '第3页'):
            self.assertNotIn(word, text)
            self.assertNotIn(word, validate_notes('原文说明原资料中的原图没有时间刻度。'))
        self.assertIn('BROADCAST*=0', text)
        self.assertIn('AR、AC、CD 与 R', text)
        self.assertIn('未提供', text)
        self.assertEqual(checked['source_refs'], ['source1'])
        self.assertEqual(candidate, original)

    def test_export_cleans_copy_even_when_caller_does_not_use_the_planner(self):
        content = {**self.content(), 'notes': '原文说明原资料第3页中的原图没有时间刻度。'}
        with tempfile.TemporaryDirectory() as directory:
            output = render_deck([content], Path(directory) / 'clean.pptx', document_title='原资料讲解')
            with ZipFile(output) as package:
                text = '\n'.join(package.read(name).decode('utf-8') for name in package.namelist()
                                 if name.endswith('.xml') and ('slides/slide' in name or 'notesSlides/' in name or name == 'docProps/core.xml'))
            for word in ('原图', '原资料', '原文', '资料', '第3页'):
                self.assertNotIn(word, text)
