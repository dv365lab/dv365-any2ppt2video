"""Large teaching outlines preserve verified pages while only generating changed units."""
import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMError
from authoring.outline_pipeline import chunk_sources
from authoring.planning import Planner


STRUCTURE = {'title': '课程', 'type': '教程', 'sections': [], 'key_concepts': [],
             'language': 'zh-CN', 'complexity': '中等', 'key_data': [], 'main_conclusions': []}


def unit(number, source='doc:s0001'):
    return {'id': f'unit_{number:02}', 'title': f'独立机制 {number:02}',
            'objective': f'解释机制 {number} 的约束', 'facts': [f'机制 {number} 的精确事实与条件'],
            'source_refs': [source]}


def page(item, index=1):
    return {'index': index, 'title': item['title'], 'slide_type': 'content', 'layout': 'content',
            'content_points': list(item['facts']), 'source_refs': list(item['source_refs']),
            'learning_unit_ids': [item['id']], 'visual_kind': 'none', 'visual_goal': ''}


def outline(units):
    return {'title': '课程', 'slides': [page(item, index) for index, item in enumerate(units, 1)],
            'learning_units': copy.deepcopy(units)}


def stage(prompt):
    if prompt.startswith('分析文档第一块的结构'):
        return 'structure'
    if prompt.startswith('为完整、细化的教学从资料识别独立讲解单元'):
        return 'units'
    if prompt.startswith('当前阶段：基于第一块已读资料'):
        return 'initial'
    if prompt.startswith('当前阶段：逐块更新完整大纲'):
        return 'refine'
    if prompt.startswith('当前阶段：教学大纲局部补页'):
        return 'partial'
    return 'other'


class OutlineIncrementalPipelineTests(unittest.TestCase):
    def setUp(self):
        self.sources = [{'id': f'doc:s{number:04}', 'text': f'资料 {number} 独有事实。' * 200}
                        for number in range(1, 4)]
        self.assertEqual(len(chunk_sources(self.sources)), 3)
        self.old_units = [unit(number) for number in range(1, 13)]
        self.new_unit = unit(13, 'doc:s0002')
        self.units = [*copy.deepcopy(self.old_units), self.new_unit]
        self.first = outline(self.old_units)
        self.client = LLMClient(LLMConfig(model='test', retries=0, repair_retries=0,
                                        max_tokens=16384, timeout=600))
        self.planner = Planner(self.client, visuals='off')

    def checkpoint(self):
        return {'next_chunk': 1, 'structure': copy.deepcopy(STRUCTURE), 'context': '首块已完成',
                'outline': copy.deepcopy(self.first), 'learning_units': copy.deepcopy(self.units),
                'units_chunk': 1}

    def generate(self, responses, *, sources=None, **options):
        encoded = [response if isinstance(response, Exception) else json.dumps(response, ensure_ascii=False)
                   for response in responses]
        with patch.object(LLMClient, 'complete', autospec=True, side_effect=encoded) as complete:
            result = self.planner.generate_outline(sources or self.sources[:2], slide_count=None, **options)
        return result, complete

    def test_saved_large_outline_only_requests_new_unit_without_full_refinement(self):
        checkpoint, saved = self.checkpoint(), []
        original = copy.deepcopy(checkpoint)
        result, complete = self.generate([{'slides': [page(self.new_unit)]}],
            checkpoint=checkpoint, checkpoint_ready=saved.append)
        self.assertEqual(complete.call_count, 1)
        request_client, _, prompt = complete.call_args.args
        self.assertEqual(stage(prompt), 'partial')
        self.assertNotIn('existing_outline', prompt)
        self.assertNotIn(self.old_units[0]['title'], prompt)
        self.assertLessEqual(request_client.config.max_tokens, 2048)
        self.assertLessEqual(request_client.config.timeout, 90)
        self.assertEqual(result['slides'][:12], self.first['slides'])
        self.assertEqual(result['slides'][12]['learning_unit_ids'], ['unit_13'])
        self.assertEqual(result['learning_units'], self.units)
        self.assertEqual(checkpoint, original)
        self.assertTrue(any(state.get('pending_chunk') == 1 for state in saved))
        self.assertEqual(saved[-1]['next_chunk'], 2)
        self.assertNotIn('pending_outline', saved[-1])

    def test_changed_unit_success_is_not_discarded_when_later_new_unit_times_out(self):
        checkpoint = self.checkpoint()
        changed = checkpoint['learning_units'][3]
        changed['facts'].append('后续资料补充的边界条件')
        changed['source_refs'].append('doc:s0002')
        saved = []
        with self.assertRaisesRegex(LLMError, '新单元超时'):
            self.generate([{'slides': [page(changed)]}, LLMError('新单元超时')],
                          checkpoint=checkpoint, checkpoint_ready=saved.append)
        pending = saved[-1]
        self.assertEqual(pending['next_chunk'], 1)
        self.assertEqual(pending['pending_chunk'], 1)
        self.assertEqual(pending['outline'], self.first)
        changed_pages = [item for item in pending['pending_outline']['slides']
                         if item['learning_unit_ids'] == [changed['id']]]
        self.assertEqual(len(changed_pages), 1)
        self.assertIn('后续资料补充的边界条件', changed_pages[0]['content_points'])
        result, complete = self.generate([{'slides': [page(self.new_unit)]}], checkpoint=pending)
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(stage(complete.call_args.args[2]), 'partial')
        self.assertNotIn(changed['title'], complete.call_args.args[2])
        self.assertEqual(result['slides'][3], changed_pages[0])
        for index, original in enumerate(self.first['slides']):
            if index != 3:
                self.assertEqual(result['slides'][index], original)

    def test_first_incremental_request_failure_saves_existing_outline_before_model_call(self):
        saved = []
        with self.assertRaisesRegex(LLMError, '首次补页超时'):
            self.generate([LLMError('首次补页超时')], checkpoint=self.checkpoint(),
                          checkpoint_ready=saved.append)
        self.assertTrue(saved)
        pending = saved[-1]
        self.assertEqual(pending['next_chunk'], 1)
        self.assertEqual(pending['pending_chunk'], 1)
        self.assertEqual(pending['pending_outline']['slides'], self.first['slides'])
        self.assertEqual(pending['pending_outline']['learning_units'], self.units)

    def test_subsequent_chunks_analyze_units_then_generate_only_incremental_pages(self):
        third = unit(14, 'doc:s0003')
        responses = [STRUCTURE, {'learning_units': self.old_units}, self.first,
                     {'learning_units': self.units}, {'slides': [page(self.new_unit)]},
                     {'learning_units': [*self.units, third]}, {'slides': [page(third)]}]
        result, complete = self.generate(responses, sources=self.sources)
        self.assertEqual([stage(call.args[2]) for call in complete.call_args_list],
                         ['structure', 'units', 'initial', 'units', 'partial', 'units', 'partial'])
        self.assertEqual(result['slides'][:12], self.first['slides'])
        self.assertEqual(len(result['slides']), 14)
        self.assertEqual([item['index'] for item in result['slides']], list(range(1, 15)))
        self.assertEqual(result['learning_units'], [*self.units, third])

    def test_sources_only_change_keeps_pages_and_needs_no_page_request(self):
        checkpoint = self.checkpoint()
        checkpoint.update(learning_units=copy.deepcopy(self.old_units), units_chunk=0)
        result, complete = self.generate([{'learning_units': [{'id': 'unit_01', 'source_refs': ['doc:s0002']}]}],
                                         checkpoint=checkpoint)
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(stage(complete.call_args.args[2]), 'units')
        self.assertEqual(len(result['slides']), 12)
        self.assertEqual(result['slides'][0]['source_refs'], ['doc:s0001', 'doc:s0002'])
        self.assertEqual(result['slides'][1:], self.first['slides'][1:])
        self.assertEqual(result['learning_units'][0], {**self.old_units[0], 'source_refs': ['doc:s0001', 'doc:s0002']})

    def test_fixed_page_count_and_compact_outlines_keep_full_refinement(self):
        for detail, count in [('detailed', 12), ('compact', None)]:
            with self.subTest(detail=detail, count=count):
                initial = copy.deepcopy(self.first)
                initial.pop('learning_units')
                for item in initial['slides']:
                    item.pop('learning_unit_ids')
                final = copy.deepcopy(initial)
                final['slides'][-1]['source_refs'].append('doc:s0002')
                responses = [json.dumps(value, ensure_ascii=False) for value in [STRUCTURE, initial, final]]
                with patch.object(LLMClient, 'complete', autospec=True, side_effect=responses) as complete:
                    result = self.planner.generate_outline(self.sources[:2], slide_count=count,
                                                          outline_detail=detail)
                self.assertEqual([stage(call.args[2]) for call in complete.call_args_list],
                                 ['structure', 'initial', 'refine'])
                self.assertEqual(result, final)

    def test_incremental_pages_cannot_bypass_new_source_coverage(self):
        missing_source = page(self.new_unit)
        missing_source['source_refs'] = ['doc:s0001']
        saved = []
        with patch.object(LLMClient, 'complete', autospec=True, side_effect=[
                json.dumps({'slides': [missing_source]}), LLMError('来源校验未通过')]) as complete:
            with self.assertRaises(LLMError):
                self.planner.generate_outline(self.sources[:2], slide_count=None,
                    checkpoint=self.checkpoint(), checkpoint_ready=saved.append)
        self.assertTrue(saved)
        self.assertTrue(all(state['next_chunk'] == 1 for state in saved))
        for call in complete.call_args_list:
            self.assertNotIn('existing_outline', call.args[2])
            self.assertNotIn(self.old_units[0]['title'], call.args[2])
            self.assertLessEqual(call.args[0].config.max_tokens, 2048)

    def test_incremental_pages_cannot_bypass_global_numbered_step_coverage(self):
        sources = copy.deepcopy(self.sources[:2])
        sources[1]['text'] = '### 第一步：提交输入\n### 第二步：检查结果\n' + sources[1]['text']
        self.assertEqual(len(chunk_sources(sources)), 2)
        saved = []
        with patch.object(LLMClient, 'complete', autospec=True,
                          return_value=json.dumps({'slides': [page(self.new_unit)]})) as complete:
            with self.assertRaisesRegex(LLMError, '步骤'):
                self.planner.generate_outline(sources, slide_count=None,
                    checkpoint=self.checkpoint(), checkpoint_ready=saved.append)
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(stage(complete.call_args.args[2]), 'partial')
        self.assertTrue(saved)
        self.assertTrue(all(state['next_chunk'] == 1 for state in saved))


if __name__ == '__main__':
    unittest.main()
