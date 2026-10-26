"""The new mode asks for English display text and detailed spoken English Notes."""
import copy
import json
import unittest

from authoring import prompts


class EnglishPromptTests(unittest.TestCase):
    def setUp(self):
        self.sources = [{'id': 'source1', 'text': '来源原文_SENTINEL：复位释放须遵循给定时钟约束。'}]
        self.page = {'index': 1, 'title': 'Reset release', 'layout': 'content',
                     'slide_type': 'content', 'source_refs': ['source1'],
                     'content_points': ['Release reset according to the clock constraint'],
                     'bullets': ['Respect the clock constraint'], 'columns': [],
                     'visual_kind': 'flow'}
        self.outline = {'title': 'Reset basics', 'slides': [self.page]}

    def test_english_slide_rules_cover_all_visible_fields_without_chinese_writing_direction(self):
        before = copy.deepcopy((self.outline, self.page, self.sources))
        result = prompts.slide_prompt(self.outline, self.page, self.sources,
            audience='Beginners', language='zh-CN', template={}, english_only=True)
        self.assertIn(prompts.ENGLISH_ONLY_RULE, result)
        for field in ('title', 'subtitle', 'bullets', 'columns', 'caption', 'label', 'detail'):
            self.assertIn(field, result)
        self.assertNotIn('用中文', result)
        self.assertNotIn('中文读图要点', result)
        self.assertIn('来源原文_SENTINEL', result)
        self.assertIn('Beginners', result)
        self.assertEqual((self.outline, self.page, self.sources), before)

    def test_english_notes_are_detailed_spoken_explanations_with_explicit_evidence_limits(self):
        result = prompts.adaptive_notes_prompt(self.outline, self.page, self.sources,
            audience='Beginners', language='zh-CN', english_only=True)
        self.assertIn(prompts.ENGLISH_ONLY_RULE, result)
        for instruction in ('600–1000 English words', 'analogy', 'spoken', 'step by step',
                            'misconceptions', 'do not invent', 'source_refs'):
            self.assertIn(instruction, result)
        self.assertIn('来源原文_SENTINEL', result)
        self.assertNotIn('不少于 700 字', result)

    def test_figure_narration_does_not_promote_guessed_timing_rules_to_facts(self):
        result = prompts.adaptive_notes_prompt(self.outline, self.page, self.sources,
            audience='Beginners', language='en-US', english_only=True,
            figure={'kind': 'timing_diagram', 'title': 'Timing', 'checks': 'No protocol definition is supplied.'})
        self.assertIn('synchrony/asynchrony', result)
        self.assertIn('not a universal timing requirement', result)
        self.assertIn('interpretations, not new evidence', result)

    def test_explicit_english_notes_word_target_is_respected(self):
        result = prompts.adaptive_notes_prompt(self.outline, self.page, self.sources,
            audience='', language='en-US', notes_words=1200, english_only=True)
        self.assertIn('approximately 1200 English words', result)
        self.assertNotIn('600–1000 English words', result)

    def test_navigation_english_notes_keep_their_actual_role(self):
        for role in ('title', 'agenda', 'transition', 'conclusion', 'thankyou'):
            with self.subTest(role=role):
                page = {**self.page, 'slide_type': role}
                result = prompts.adaptive_notes_prompt(self.outline, page, self.sources,
                    audience='', language='en-US', english_only=True)
                self.assertNotIn('600–1000 English words', result)
                self.assertIn('page role', result)
                self.assertIn(prompts.ENGLISH_ONLY_RULE, result)

    def test_visual_english_rules_do_not_request_chinese_captions(self):
        for outline in (False, True):
            with self.subTest(outline=outline):
                result = prompts.visual_prompt_rules([], self.sources, outline=outline, language='en-US')
                self.assertIn('English', result)
                self.assertNotIn('中文', result)
                self.assertIn('source_refs', result)

    def test_source_image_exception_preserves_original_pixels_but_new_text_stays_english(self):
        rule = prompts.ENGLISH_ONLY_RULE
        self.assertIn('original source image', rule)
        self.assertIn('Chinese labels', rule)
        self.assertIn('newly authored', rule)
        self.assertNotIn('do not embed\noriginal source images', rule)
        asset = {'id': 'figure1', 'caption': '复位时序图', 'source_refs': ['source1'],
                 'figure': {'chunk_id': 'source1', 'title': '复位时序图', 'page': 2}}
        result = prompts.visual_prompt_rules([asset], self.sources, outline=True, language='en-US')
        for text in ('original_figure', 'reuse', 'complete', 'aspect ratio', 'do not redraw'):
            self.assertIn(text, result)

    def test_planned_source_figure_has_fixed_asset_and_complete_image_schema(self):
        page = {**self.page, 'visual_kind': 'image', 'asset_id': 'figure1'}
        asset = {'id': 'figure1', 'caption': '中文原图', 'source_refs': ['source1'],
                 'figure': {'chunk_id': 'source1', 'title': '时序图',
                            'transcription': 'Clock edge at 12 ns', 'checks': 'Reset is released after that edge'}}
        result = prompts.slide_prompt(self.outline, page, self.sources, audience='Beginners', language='en-US',
            template={}, english_only=True, assets=[asset])
        marker = 'Return JSON following this schema; replace example prose with actual supported content:\n'
        schema, _ = json.JSONDecoder().raw_decode(result.split(marker, 1)[1])
        self.assertEqual(schema['visual'], {'kind': 'image', 'title': '', 'caption': 'English explanation of the source figure',
                                          'asset_id': 'figure1', 'source_refs': ['source1']})
        self.assertEqual(len(schema['bullets']), 2)
        self.assertIn('2–4 English reading points', result)
        self.assertIn('Clock edge at 12 ns', result)
        self.assertIn('Reset is released after that edge', result)
        self.assertIn('must remain figure1', result)

    def test_source_figure_notes_explain_original_diagram_in_english(self):
        figure = {'title': '中文框图', 'transcription': 'Signal A rises at 12 ns',
                  'checks': 'No later transition is specified'}
        result = prompts.adaptive_notes_prompt(self.outline, self.page, self.sources,
            audience='Beginners', language='en-US', english_only=True, figure=figure)
        for text in ('reading order', 'timing diagram', 'arrows', 'colors', 'table',
                     'English explanations', 'Signal A rises at 12 ns', 'No later transition is specified'):
            self.assertIn(text, result)
        self.assertIn('600–1000 English words', result)
        self.assertIn('analogy', result)

    def test_disabled_mode_preserves_legacy_prompt_exactly(self):
        for function, kwargs in ((prompts.slide_prompt, {'template': {}}),
                                 (prompts.adaptive_notes_prompt, {})):
            with self.subTest(function=function.__name__):
                args = (self.outline, self.page, self.sources)
                common = {'audience': '', 'language': 'zh-CN', **kwargs}
                self.assertEqual(function(*args, **common), function(*args, **common, english_only=False))


if __name__ == '__main__':
    unittest.main()
