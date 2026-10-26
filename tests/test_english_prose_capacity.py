import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from pptx import Presentation
from pptx.util import Inches

from authoring.llm import LLMClient, LLMConfig, LLMStructuredOutputError
from authoring.planning import Planner, validate_slide_content, validate_template_content
from authoring.render import render_deck, validate_page_layout


class EnglishProseCapacityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        deck = Presentation()
        page = deck.slides.add_slide(deck.slide_layouts[1])
        page.shapes.title.text = 'Example title'
        page.placeholders[1].text = 'Example body'
        self.template = self.root / 'template.pptx'
        deck.save(self.template)
        self.metadata = {'available_layouts': ['cover', 'section', 'content', 'two_column', 'closing'],
            'limits': {'title_chars': 22, 'subtitle_chars': 30, 'max_bullets': 4, 'bullet_chars': 50,
                       'column_title_chars': 12, 'column_bullets': 3, 'column_bullet_chars': 25,
                       'cover_bullet_chars_total': 36, 'section_bullet_chars_total': 36,
                       'closing_bullet_chars_total': 40}}
        self.page = {'index': 6, 'title': 'AMBA Scope: Built for Large Chips', 'layout': 'content',
                     'slide_type': 'content', 'source_refs': ['source1'], 'visual_kind': 'none'}
        self.content = {**self.page, 'subtitle': '', 'columns': [], 'bullets': [
            'AMBA targets large-scale chip designs, not small or ultra-low-power applications.',
            'This scope choice explains why AMBA includes multiple protocol branches and advanced memory-coherency support.']}

    def validate(self, content):
        return validate_slide_content(content, {'source1'}, content, template=self.metadata, english_only=True)

    def test_reported_110_character_sentence_passes_when_native_template_fits(self):
        before = copy.deepcopy(self.content)
        checked = self.validate(self.content)
        validate_template_content(checked, self.metadata, english_only=True)
        validate_page_layout(checked, template=self.template, english_only=True)
        output = render_deck([{**checked, 'notes': 'Explain the design scope before discussing the protocol branches.'}],
                             self.root / 'english.pptx', template=self.template, english_only=True)
        text = '\n'.join(shape.text for shape in Presentation(output).slides[0].shapes if shape.has_text_frame)
        for point in self.content['bullets']:
            self.assertIn(point, text)
        self.assertEqual(checked['bullets'], before['bullets'])
        self.assertEqual(self.content, before)

    def test_planner_accepts_fitting_prose_without_any_model_repair(self):
        client = LLMClient(LLMConfig(model='measured-english-prose', repair_retries=0))
        with patch.object(LLMClient, 'complete', return_value=json.dumps(self.content)) as complete:
            result = Planner(client, english_only=True, english_auditor=Mock(),
                content_validator=lambda item: validate_page_layout(item, template=self.template,
                                                                    english_only=True)).generate_slide_content(
                    {'title': 'AMBA', 'slides': [self.page]}, self.page,
                    [{'id': 'source1', 'text': 'AMBA is intended for large-scale chips.'}], template=self.metadata)
        complete.assert_called_once()
        self.assertEqual(result['bullets'], self.content['bullets'])

    def test_same_prose_is_rejected_when_actual_template_box_is_too_small(self):
        checked = self.validate(self.content)
        deck = Presentation(self.template)
        deck.slides[0].placeholders[1].height = Inches(.35)
        narrow = self.root / 'narrow.pptx'
        deck.save(narrow)
        output = self.root / 'existing.pptx'
        output.write_bytes(b'existing output')
        with self.assertRaisesRegex(ValueError, '放不下|过长'):
            render_deck([{**checked, 'notes': 'English narration.'}], output,
                        template=narrow, english_only=True)
        self.assertEqual(output.read_bytes(), b'existing output')

    def test_all_editable_english_text_uses_geometry_instead_of_cjk_estimates(self):
        for layout in ('cover', 'content', 'closing', 'section'):
            with self.subTest(layout=layout):
                content = {**self.content, 'layout': layout,
                           'title': 'Understanding the Design Scope of AMBA Bus Protocols',
                           'subtitle': '' if layout == 'section' else 'Protocol evolution and topology evolution',
                           'bullets': self.content['bullets'][:1]}
                self.assertEqual(self.validate(content)['title'], content['title'])
        columns = {**self.content, 'layout': 'two_column', 'subtitle': '', 'bullets': [], 'columns': [
            {'title': 'Protocol evolution path', 'bullets': [self.content['bullets'][0]]},
            {'title': 'Topology evolution path', 'bullets': [self.content['bullets'][1]]}]}
        checked = self.validate(columns)
        self.assertEqual(checked['columns'], columns['columns'])

    def test_chinese_limits_structure_counts_and_schema_guards_remain_enforced(self):
        with self.assertRaises(ValueError):
            validate_slide_content(self.content, {'source1'}, self.page, template=self.metadata)
        for candidate in ({**self.content, 'bullets': ['A supported fact.'] * 5},
                          {**self.content, 'bullets': ['x' * 501]},
                          {**self.content, 'source_refs': ['invented']}):
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                self.validate(candidate)

    def test_relaxed_estimates_do_not_allow_chinese_in_english_output(self):
        client = LLMClient(LLMConfig(model='english-required', repair_retries=0))
        with patch.object(LLMClient, 'complete', return_value=json.dumps(
                {**self.content, 'bullets': ['AMBA 必须保持英文正文。']})):
            with self.assertRaisesRegex(LLMStructuredOutputError, 'English|英文'):
                Planner(client, english_only=True, english_auditor=Mock()).generate_slide_content(
                    {'title': 'AMBA', 'slides': [self.page]}, self.page,
                    [{'id': 'source1', 'text': 'AMBA scope'}], template=self.metadata)


if __name__ == '__main__':
    unittest.main()
