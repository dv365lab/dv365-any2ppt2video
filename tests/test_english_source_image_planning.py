import copy
import json
import unittest
from unittest.mock import Mock, patch

from authoring.llm import LLMClient, LLMConfig
from authoring.planning import Planner, bind_planned_asset


class EnglishSourceImagePlanningTests(unittest.TestCase):
    def setUp(self):
        self.page = {'index': 1, 'title': 'Reset timing', 'layout': 'content', 'slide_type': 'content',
                     'source_refs': ['source1'], 'visual_kind': 'image', 'asset_id': 'figure1'}
        self.asset = {'id': 'figure1', 'path': 'source-figure.png', 'source_refs': ['source1'],
                      'caption': '原图中文图注'}
        self.content = {**self.page, 'subtitle': '', 'columns': [],
            'bullets': ['The complete diagram shows the reset signal and its relationship to the clock.',
                        'Follow the two marked clock cycles before checking the idle state.'],
            'visual': {'kind': 'image', 'title': '', 'caption': 'Reset timing across two clock cycles.',
                       'asset_id': 'figure1', 'source_refs': ['source1']}}
        self.sources = [{'id': 'source1', 'text': '复位保持两个时钟周期后检查空闲状态。'}]
        self.client = LLMClient(LLMConfig(model='source-image', repair_retries=1, retries=0))

    def test_registered_nonpdf_image_is_attached_to_content_and_detailed_english_notes(self):
        notes = ' '.join(['Hold reset for two clock cycles, then check the idle state.'] * 30)
        with patch.object(LLMClient, 'complete', side_effect=[json.dumps(self.content),
                json.dumps({'notes': notes, 'source_refs': ['source1']})]) as complete:
            planner = Planner(self.client, assets=[self.asset], english_only=True, english_auditor=Mock())
            outline = {'title': 'Reset', 'slides': [self.page]}
            content = planner.generate_slide_content(outline, self.page, self.sources)
            result = planner.generate_notes(outline, content, self.sources)
        self.assertEqual(result, notes)
        self.assertEqual(complete.call_count, 2)
        self.assertTrue(all(call.kwargs['images'] == ['source-figure.png'] for call in complete.call_args_list))
        self.assertEqual(content['bullets'], self.content['bullets'])
        self.assertIn('complete copied source figure', complete.call_args_list[1].args[1])

    def test_english_binding_does_not_copy_chinese_caption_or_apply_chinese_text_limits(self):
        raw = copy.deepcopy(self.content)
        raw['visual']['caption'] = ''
        result = bind_planned_asset(raw, self.page, [self.asset], english_only=True)
        self.assertEqual(result['visual']['caption'], '')
        self.assertEqual(result['bullets'], raw['bullets'])
        chinese = bind_planned_asset(raw, self.page, [self.asset])
        self.assertEqual(chinese['visual']['caption'], '原图中文图注')

    def test_missing_reading_points_get_english_repair_direction(self):
        raw = {**self.content, 'bullets': []}
        with patch.object(LLMClient, 'complete', side_effect=[json.dumps(raw),
                json.dumps({'bullets': self.content['bullets']})]) as complete:
            result = Planner(self.client, assets=[self.asset], english_only=True,
                english_auditor=Mock()).generate_slide_content({'title': 'Reset', 'slides': [self.page]},
                                                              self.page, self.sources)
        self.assertEqual(result['bullets'], self.content['bullets'])
        self.assertIn('English reading points', complete.call_args_list[1].args[1])
        self.assertNotIn('需要 2–4 条中文', complete.call_args_list[1].args[1])


if __name__ == '__main__':
    unittest.main()
