import copy
import tempfile
from pathlib import Path
import unittest

from authoring.planning import validate_slide_content
from authoring.render import build_svg_project, render_deck, validate_page_layout
from authoring.templates import inspect_template
from tests import test_visual_error_feedback as _feedback


class EnglishDisplayCapacityTests(unittest.TestCase):
    def setUp(self):
        example = _feedback.VisualErrorFeedbackTests()
        example.setUp()
        self.page = {'index': 5, 'title': 'Round Robin Slot Assignment and Priority Mapping',
            'subtitle': '', 'layout': 'content', 'slide_type': 'content',
            'columns': [], 'bullets': [], 'source_refs': ['source1'],
            'visual': {**example.fixed, 'caption':
                'Five masters in six slots: M0 wins highest-priority slot; M1 holds two slots; one slot unassigned.'}}
        self.template = inspect_template('clean')

    def test_fitting_english_title_and_caption_pass_authoring_and_export_verbatim(self):
        before = copy.deepcopy(self.page)
        result = validate_slide_content(self.page, {'source1'}, self.page,
                                        template=self.template, english_only=True)
        self.assertEqual(result['title'], self.page['title'])
        self.assertEqual(result['visual']['caption'], self.page['visual']['caption'])
        validate_page_layout(result, template='clean', english_only=True)
        with tempfile.TemporaryDirectory() as temporary:
            path = render_deck([{**result, 'notes': 'English narration.'}],
                               Path(temporary) / 'english.pptx', template='clean', english_only=True)
            from pptx import Presentation
            text = '\n'.join(shape.text for shape in Presentation(path).slides[0].shapes if shape.has_text_frame)
            self.assertIn(self.page['visual']['caption'], text)
            project = build_svg_project([{**result, 'notes': 'English narration.'}],
                Path(temporary) / 'svg', template='clean', english_only=True)
            self.assertIn('# Source:', (project / 'notes/001_slide.md').read_text(encoding='utf-8'))
        self.assertEqual(self.page, before)

    def test_original_mode_retains_original_character_limits(self):
        with self.assertRaises(ValueError):
            validate_slide_content(self.page, {'source1'}, self.page, template=self.template)
        self.assertEqual(self.template['limits']['title_chars'], 30)
        self.assertEqual(self.template['limits']['bullet_chars'], 60)

    def test_physical_overflow_is_still_rejected_for_english(self):
        page = {**self.page, 'title': 'Capacity', 'visual': {'kind': 'none', 'caption': ''},
                'bullets': ['W' * 100] * 5}
        result = validate_slide_content(page, {'source1'}, page, template=self.template, english_only=True)
        with self.assertRaisesRegex(ValueError, '过长|放不下'):
            validate_page_layout(result, template='clean', english_only=True)


if __name__ == '__main__':
    unittest.main()
