"""A teaching-coverage repair must retain valid pages across failure and resume."""
import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMError
from authoring.outline_pipeline import chunk_sources
from authoring.planning import Planner


STRUCTURE = {'title': '课程', 'type': '教程', 'sections': [], 'key_concepts': [],
             'language': 'zh-CN', 'complexity': '中等', 'key_data': [], 'main_conclusions': []}


def page(unit, index=1, suffix=''):
    return {'index': index, 'title': unit['title'] + suffix, 'slide_type': 'content',
            'layout': 'content', 'content_points': list(unit['facts']),
            'source_refs': list(unit['source_refs']), 'learning_unit_ids': [unit['id']],
            'visual_kind': 'none', 'visual_goal': ''}


def without_index(value):
    return {key: item for key, item in value.items() if key != 'index'}


class OutlinePartialResumeTests(unittest.TestCase):
    def setUp(self):
        self.sources = [{'id': 'doc:s0001', 'text': '旧资料独有事实。' * 200},
                        {'id': 'doc:s0002', 'text': '新资料独有事实。' * 200}]
        self.assertEqual(len(chunk_sources(self.sources)), 2)
        self.units = [
            {'id': 'unit_1', 'title': '旧单元独有标题', 'objective': '理解旧概念',
             'facts': ['旧资料独有事实和精确条件 3.94 GB/s'], 'source_refs': ['doc:s0001']},
            {'id': 'unit_2', 'title': '新增单元', 'objective': '理解新概念',
             'facts': ['新资料独有事实'], 'source_refs': ['doc:s0002']},
        ]
        self.messages = []
        self.client = LLMClient(LLMConfig(model='test', retries=2, repair_retries=1,
                                        max_tokens=16384, timeout=600))
        self.planner = Planner(self.client, visuals='off', progress=self.messages.append)
        self.first = {'title': '课程', 'slides': [
            {'index': 1, 'title': '课程', 'slide_type': 'title', 'layout': 'cover',
             'content_points': [], 'source_refs': ['doc:s0001']},
            page(self.units[0], 2),
            page(self.units[0], 3, '：适用条件'),
            {'index': 4, 'title': '已有总结', 'slide_type': 'conclusion', 'layout': 'content',
             'content_points': ['保留既有条件'], 'source_refs': ['doc:s0001']},
        ]}

    def run_replies(self, replies, **kwargs):
        encoded = [value if isinstance(value, (str, Exception)) else
                   json.dumps(value, ensure_ascii=False) for value in replies]
        with patch.object(LLMClient, 'complete', autospec=True, side_effect=encoded) as complete:
            result = self.planner.generate_outline(self.sources, slide_count=None, **kwargs)
        return result, complete

    def prefix(self, draft):
        return [STRUCTURE, {'learning_units': self.units[:1]}, self.first,
                {'learning_units': self.units}, draft]

    def assert_original_pages_retained(self, result, originals):
        actual = [without_index(item) for item in result['slides']]
        for item in originals:
            self.assertIn(without_index(item), actual)
        self.assertEqual([item['index'] for item in result['slides']],
                         list(range(1, len(result['slides']) + 1)))

    def test_refine_lost_old_unit_restores_all_verified_pages_without_another_request(self):
        draft = {'title': '课程', 'slides': [copy.deepcopy(self.first['slides'][0]),
                  page(self.units[1], 2), copy.deepcopy(self.first['slides'][-1])]}
        before = copy.deepcopy(draft)
        result, complete = self.run_replies(self.prefix(draft))
        self.assertEqual(complete.call_count, 5)
        self.assertEqual(draft, before)
        self.assertEqual(len(result['slides']), 5)
        self.assert_original_pages_retained(result, self.first['slides'])
        self.assertEqual([item['learning_unit_ids'] for item in result['slides']
                          if item['slide_type'] == 'content'], [['unit_1'], ['unit_1'], ['unit_2']])
        self.assertTrue(any('无需请求模型' in message for message in self.messages))

    def test_new_unit_network_failure_saves_draft_and_resume_only_requests_missing_pages(self):
        saved = []
        with self.assertRaisesRegex(LLMError, '局部请求超时'):
            self.run_replies(self.prefix(self.first) + [LLMError('局部请求超时')],
                             checkpoint_ready=saved.append)
        checkpoint = saved[-1]
        before = copy.deepcopy(checkpoint)
        self.assertEqual(checkpoint['next_chunk'], 1)
        self.assertEqual(checkpoint['units_chunk'], 1)
        self.assertEqual(checkpoint['pending_chunk'], 1)
        self.assertEqual(checkpoint['learning_units'], self.units)
        self.assertEqual(checkpoint['pending_outline']['slides'], self.first['slides'])
        self.assertEqual(checkpoint['outline']['slides'], self.first['slides'])
        resumed = []
        result, complete = self.run_replies([{'slides': [page(self.units[1])]}],
                                           checkpoint=checkpoint, checkpoint_ready=resumed.append)
        self.assertEqual(complete.call_count, 1)
        call_client, _, prompt = complete.call_args.args
        self.assertTrue(prompt.startswith('当前阶段：教学大纲局部补页'))
        self.assertNotIn('旧单元独有标题', prompt)
        self.assertNotIn('旧资料独有事实', prompt)
        self.assertEqual(call_client.config.max_tokens, 2048)
        self.assertEqual(call_client.config.timeout, 90)
        self.assertEqual(call_client.config.retries, 0)
        self.assertEqual(self.client.config.max_tokens, 16384)
        self.assertEqual(self.client.config.timeout, 600)
        self.assertEqual(checkpoint, before)
        self.assert_original_pages_retained(result, self.first['slides'])
        self.assertEqual(result['learning_units'], self.units)
        self.assertEqual(resumed[-1]['next_chunk'], 2)
        self.assertNotIn('pending_outline', resumed[-1])
        self.assertNotIn('pending_chunk', resumed[-1])

    def test_initial_outline_partial_failure_resumes_without_repeating_structure_or_units(self):
        saved = []
        single_source = self.sources[:1]
        draft = {'title': '课程', 'slides': [self.first['slides'][0]]}
        encoded = [json.dumps(value, ensure_ascii=False) for value in
                   [STRUCTURE, {'learning_units': self.units[:1]}, draft]]
        with patch.object(LLMClient, 'complete', autospec=True,
                          side_effect=[*encoded, LLMError('初始补页超时')]):
            with self.assertRaisesRegex(LLMError, '初始补页超时'):
                self.planner.generate_outline(single_source, slide_count=None, checkpoint_ready=saved.append)
        checkpoint = saved[-1]
        self.assertEqual(checkpoint['next_chunk'], 0)
        self.assertIsNone(checkpoint['outline'])
        self.assertEqual(checkpoint['pending_chunk'], 0)
        with patch.object(LLMClient, 'complete', autospec=True,
                          return_value=json.dumps({'slides': [page(self.units[0])]})) as complete:
            result = self.planner.generate_outline(single_source, slide_count=None, checkpoint=checkpoint)
        self.assertEqual(complete.call_count, 1)
        self.assertTrue(complete.call_args.args[2].startswith('当前阶段：教学大纲局部补页'))
        self.assert_original_pages_retained(result, draft['slides'])

    def test_second_local_failure_keeps_first_successful_patch_for_resume(self):
        self.units.append({'id': 'unit_3', 'title': '另一个新增单元', 'objective': '理解第三个概念',
                           'facts': ['新资料中的独立边界条件'], 'source_refs': ['doc:s0002']})
        saved = []
        with self.assertRaisesRegex(LLMError, '第二组补页超时'):
            self.run_replies(self.prefix(self.first) + [
                {'slides': [page(self.units[1])]}, LLMError('第二组补页超时')],
                checkpoint_ready=saved.append)
        checkpoint = saved[-1]
        pending = checkpoint['pending_outline']
        patched = [item for item in pending['slides'] if item.get('learning_unit_ids') == ['unit_2']]
        self.assertEqual(len(patched), 1)
        result, complete = self.run_replies([{'slides': [page(self.units[2])]}], checkpoint=checkpoint)
        self.assertEqual(complete.call_count, 1)
        prompt = complete.call_args.args[2]
        self.assertTrue(prompt.startswith('当前阶段：教学大纲局部补页'))
        self.assertIn('另一个新增单元', prompt)
        self.assertNotIn('"id": "unit_2"', prompt)
        self.assert_original_pages_retained(result, [*self.first['slides'], *patched])
        self.assertEqual({item['learning_unit_ids'][0] for item in result['slides']
                          if item['slide_type'] == 'content'}, {'unit_1', 'unit_2', 'unit_3'})

    def test_local_repair_and_backup_recovery_remain_scoped_to_missing_unit(self):
        result, complete = self.run_replies(self.prefix(self.first) +
            ['bad json', 'still bad json', {'slides': [page(self.units[1])]}])
        self.assertEqual(complete.call_count, 8)
        local_prompts = [call.args[2] for call in complete.call_args_list[5:]]
        self.assertTrue(local_prompts[0].startswith('当前阶段：教学大纲局部补页'))
        self.assertTrue(local_prompts[1].startswith('当前阶段：JSON 校验修复'))
        self.assertTrue(local_prompts[2].startswith('当前阶段：错误恢复'))
        for prompt in local_prompts:
            self.assertIn('新增单元', prompt)
            self.assertIn('禁止返回封面、目录、过渡、结论、致谢或整份大纲', prompt)
            self.assertNotIn('旧单元独有标题', prompt)
            self.assertNotIn('旧资料独有事实', prompt)
        self.assert_original_pages_retained(result, self.first['slides'])

    def test_exhausted_local_recovery_keeps_pending_draft_without_full_outline_retry(self):
        saved = []
        with patch.object(LLMClient, 'complete', autospec=True,
                side_effect=[json.dumps(value, ensure_ascii=False) for value in self.prefix(self.first)] +
                            ['bad', 'bad', 'bad', 'bad']) as complete:
            with self.assertRaisesRegex(LLMError, '局部补页恢复失败'):
                self.planner.generate_outline(self.sources, slide_count=None, checkpoint_ready=saved.append)
        self.assertEqual(complete.call_count, 9)
        self.assertEqual(saved[-1]['next_chunk'], 1)
        self.assertEqual(saved[-1]['pending_chunk'], 1)
        for call in complete.call_args_list[5:]:
            self.assertNotIn('旧单元独有标题', call.args[2])


if __name__ == '__main__':
    unittest.main()
