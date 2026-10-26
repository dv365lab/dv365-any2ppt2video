"""Planning prose is bounded separately from rendered slide text."""
import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig
from authoring.planning import validate_outline, validate_slide_content
from authoring.prompts import outline_prompt
from authoring.outline_prompts import local_outline_prompt, topic_prompt


class OutlineTextCapacityTests(unittest.TestCase):
    def page(self, text, index=1):
        return {'index': index, 'title': 'Read acceptance', 'content_points': [text],
                'layout': 'content', 'slide_type': 'content', 'source_refs': ['source1'],
                'visual_kind': 'none', 'visual_goal': ''}

    def prose(self, size):
        prefix = 'Read acceptance counts active transactions, including accepted requests awaiting all data; preserve the 0x10 address and 12 ns timing condition. '
        return prefix + 'x' * (size - len(prefix))

    def test_reported_english_point_lengths_are_preserved_without_model_repair(self):
        points = [self.prose(size) for size in (151, 157, 169)]
        original = {'title': 'AXI', 'slides': [{**self.page(points[0]), 'content_points': points}]}
        before = copy.deepcopy(original)
        client = LLMClient(LLMConfig(model='outline-contract', retries=0, repair_retries=0))
        with patch.object(client, 'complete', return_value=json.dumps(original)) as complete:
            result = client.generate_json('system', 'outline', lambda data: validate_outline(data, {'source1'}))
        complete.assert_called_once()
        self.assertEqual(result['slides'][0]['content_points'], points)
        self.assertEqual(original, before)

    def test_internal_points_and_visual_goal_allow_500_but_reject_501_with_page_location(self):
        for field in ('content_points', 'visual_goal'):
            for size in (500, 501):
                with self.subTest(field=field, size=size):
                    page = self.page('A supported fact.', index=2)
                    page[field] = [self.prose(size)] if field == 'content_points' else self.prose(size)
                    data = {'title': 'AXI', 'slides': [self.page('First page.'), page]}
                    if size == 500:
                        checked = validate_outline(data, {'source1'})
                        self.assertEqual(checked['slides'][1][field], page[field])
                    else:
                        with self.assertRaises(ValueError) as raised:
                            validate_outline(data, {'source1'})
                        self.assertIn('第 2 页', str(raised.exception))
                        self.assertIn(field, str(raised.exception))
                        self.assertIn('500', str(raised.exception))

    def test_long_planning_text_does_not_relax_source_or_display_validation(self):
        page = self.page(self.prose(169))
        with self.assertRaisesRegex(ValueError, 'source_refs'):
            validate_outline({'title': 'AXI', 'slides': [{**page, 'source_refs': ['unknown']}]}, {'source1'})
        content = {**page, 'subtitle': '', 'columns': [], 'bullets': [page['content_points'][0]]}
        with self.assertRaisesRegex(ValueError, 'bullets'):
            validate_slide_content(content, {'source1'}, page, template={'limits': {'bullet_chars': 60}})

    def test_main_local_and_topic_prompts_share_bounded_planning_capacity(self):
        sources = [{'id': 'source1', 'text': 'An accepted request remains active until all data has returned.'}]
        options = dict(topic='AXI', audience='Engineers', language='en-US', slide_count=None,
                       requirements='', template={}, visuals='auto', outline_detail='detailed')
        unit = {'id': 'unit1', 'title': 'Read acceptance', 'objective': 'Explain active transactions',
                'facts': [self.prose(169)], 'source_refs': ['source1']}
        prompts = [outline_prompt(sources, **options),
                   local_outline_prompt(units=[unit], sources=sources, template={}, options=options,
                                        visuals='auto', assets=[], capacity=1),
                   topic_prompt(**options), topic_prompt(**{**options, 'language': 'zh-CN'})]
        for prompt in prompts:
            with self.subTest(prompt=prompt[:45]):
                self.assertIn('500', prompt)
                self.assertIn('content_points', prompt)
                self.assertIn('visual_goal', prompt)
                self.assertRegex(prompt, r'visual_goal[^\n]*500')
                self.assertTrue('internal planning' in prompt or '内部规划' in prompt)
                self.assertIn('150', prompt)
                self.assertIn('160', prompt)
        self.assertIn(unit['facts'][0], prompts[1])


if __name__ == '__main__':
    unittest.main()
