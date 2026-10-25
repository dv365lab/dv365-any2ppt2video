"""Figure readings may repeat page text without losing its original provenance."""
import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMError
from authoring.outline_pipeline import chunk_sources, _restore_figure_source_refs
from authoring.planning import Planner


STRUCTURE = {'title': '课程', 'type': '教程', 'sections': [], 'key_concepts': [],
             'language': 'zh-CN', 'complexity': '中等', 'key_data': [], 'main_conclusions': []}


def unit(number, source):
    return {'id': f'unit_{number:02}', 'title': f'独立机制 {number}',
            'objective': '解释来源中的机制', 'facts': ['保留已有事实与条件'],
            'source_refs': [source]}


def outline(units):
    return {'title': '课程', 'learning_units': copy.deepcopy(units), 'slides': [
        {'index': index, 'title': item['title'], 'slide_type': 'content', 'layout': 'content',
         'content_points': list(item['facts']), 'learning_unit_ids': [item['id']],
         'source_refs': list(item['source_refs'])}
        for index, item in enumerate(units, 1)]}


class OutlineFigureProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.sources = [
            {'id': 'doc:s0001', 'locator': '第 3 页', 'text': '旧事实。' * 750},
            {'id': 'doc:s0002', 'locator': '第 7 页', 'text': 'Exclusive accesses',
             'asset_ids': ['asset_figure']},
            {'id': 'doc:s0002f01', 'locator': '第 7 页 · 结构图 1',
             'text': '图中原文标注：Exclusive accesses；Requires slave hardware support。',
             'asset_ids': ['asset_figure']},
        ]
        self.assertEqual([[s['id'] for s in chunk] for chunk in chunk_sources(self.sources)],
                         [['doc:s0001'], ['doc:s0002', 'doc:s0002f01']])
        self.old_units = [unit(index, 'doc:s0001') for index in range(1, 13)]
        self.units = [*self.old_units, unit(13, 'doc:s0002f01')]
        self.first = outline(self.old_units)
        self.pending = outline(self.units)
        self.messages = []
        self.planner = Planner(LLMClient(LLMConfig(model='test', retries=0, repair_retries=0)),
                               visuals='off', progress=self.messages.append)

    def checkpoint(self):
        return {'next_chunk': 1, 'structure': copy.deepcopy(STRUCTURE), 'context': '首块已完成',
                'outline': copy.deepcopy(self.first), 'learning_units': copy.deepcopy(self.units),
                'units_chunk': 1, 'pending_chunk': 1, 'pending_outline': copy.deepcopy(self.pending)}

    def test_saved_source_only_failure_resumes_without_regenerating_valid_pages(self):
        checkpoint, saved = self.checkpoint(), []
        before = copy.deepcopy((checkpoint, self.sources))
        with patch.object(LLMClient, 'complete', side_effect=AssertionError('不应重新请求模型')) as complete:
            result = self.planner.generate_outline(self.sources, slide_count=None, checkpoint=checkpoint,
                                                   checkpoint_ready=saved.append)
        complete.assert_not_called()
        self.assertEqual(result['slides'][:-1], self.pending['slides'][:-1])
        expected = copy.deepcopy(self.pending['slides'][-1])
        expected['source_refs'].append('doc:s0002')
        self.assertEqual(result['slides'][-1], expected)
        self.assertEqual(result['learning_units'], self.units)
        self.assertEqual(len(result['slides']), len(self.pending['slides']))
        self.assertEqual((checkpoint, self.sources), before)
        self.assertEqual(saved[-1]['next_chunk'], 2)
        self.assertNotIn('pending_outline', saved[-1])
        self.assertTrue(any('来源关联' in message for message in self.messages))

    def test_new_incremental_page_restores_original_source_reference(self):
        replies = [STRUCTURE, {'learning_units': self.old_units}, self.first,
                   {'learning_units': self.units}, {'slides': [self.pending['slides'][-1]]}]
        with patch.object(LLMClient, 'complete', side_effect=[json.dumps(value, ensure_ascii=False)
                                                           for value in replies]) as complete:
            result = self.planner.generate_outline(self.sources, slide_count=None)
        self.assertEqual(complete.call_count, 5)
        self.assertTrue(complete.call_args.args[1].startswith('当前阶段：教学大纲局部补页'))
        self.assertEqual(result['slides'][-1]['source_refs'], ['doc:s0002f01', 'doc:s0002'])
        self.assertEqual(result['slides'][:-1], self.first['slides'])

    def test_unrepresented_text_and_unrelated_images_require_real_source_analysis(self):
        cases = [
            ('unrepresented fact', {'text': 'Exclusive accesses\nThe transfer must be aligned.'}),
            ('different number', {'text': 'Exclusive accesses require 128 bytes.'}),
            ('partial word', {'text': 'Exclusive access'}),
            ('different page', {'locator': '第 8 页'}),
            ('different document', {'id': 'other:s0002'}),
            ('different figure', {'asset_ids': ['asset_other']}),
            ('missing provenance', {'asset_ids': []}),
            ('invalid optional locator', {'locator': None}),
        ]
        for name, changes in cases:
            with self.subTest(name=name):
                sources = copy.deepcopy(self.sources)
                sources[1].update(changes)
                self.assertEqual(_restore_figure_source_refs(self.pending, sources, self.messages.append),
                                 self.pending)
                with patch.object(LLMClient, 'complete', side_effect=LLMError('局部分析失败')) as complete:
                    with self.assertRaisesRegex(LLMError, '遗漏来源.*局部分析失败'):
                        self.planner.generate_outline(sources, slide_count=None, checkpoint=self.checkpoint())
                self.assertEqual(complete.call_count, 1)
                self.assertIn('遗漏来源局部分析', complete.call_args.args[1])
                self.assertNotIn('existing_outline', complete.call_args.args[1])

    def test_whitespace_normalization_keeps_numbers_and_complete_text(self):
        sources = copy.deepcopy(self.sources)
        sources[1]['text'] = 'Exclusive\naccesses'
        with patch.object(LLMClient, 'complete', side_effect=AssertionError('不应重新请求模型')):
            result = self.planner.generate_outline(sources, slide_count=None, checkpoint=self.checkpoint())
        self.assertEqual(result['slides'][-1]['source_refs'], ['doc:s0002f01', 'doc:s0002'])

    def test_completed_checkpoint_can_restore_the_same_provenance(self):
        checkpoint = self.checkpoint()
        checkpoint.update(next_chunk=2, outline=copy.deepcopy(self.pending))
        checkpoint.pop('pending_outline')
        checkpoint.pop('pending_chunk')
        with patch.object(LLMClient, 'complete', side_effect=AssertionError('不能丢弃已完成进度')) as complete:
            result = self.planner.generate_outline(self.sources, slide_count=None, checkpoint=checkpoint)
        complete.assert_not_called()
        self.assertEqual(result['slides'][-1]['source_refs'], ['doc:s0002f01', 'doc:s0002'])

    def test_exact_full_body_can_share_provenance_without_a_title_length_heuristic(self):
        sources = copy.deepcopy(self.sources)
        sources[1]['text'] = 'Exclusive accesses\nThe transfer must be aligned to 128 bytes.'
        sources[2]['text'] += '\n' + sources[1]['text']
        with patch.object(LLMClient, 'complete', side_effect=AssertionError('不应重新请求模型')):
            result = self.planner.generate_outline(sources, slide_count=None, checkpoint=self.checkpoint())
        self.assertIn('doc:s0002', result['slides'][-1]['source_refs'])

    def test_a_number_inside_a_larger_number_is_not_equivalent_evidence(self):
        sources = copy.deepcopy(self.sources)
        sources[1]['text'] = '128'
        sources[2]['text'] = '图中原文标注：1280'
        self.assertEqual(_restore_figure_source_refs(self.pending, sources, self.messages.append), self.pending)
        with patch.object(LLMClient, 'complete', side_effect=LLMError('局部分析失败')) as complete:
            with self.assertRaisesRegex(LLMError, '遗漏来源.*局部分析失败'):
                self.planner.generate_outline(sources, slide_count=None, checkpoint=self.checkpoint())
        self.assertEqual(complete.call_count, 1)
        self.assertIn('遗漏来源局部分析', complete.call_args.args[1])

    def test_already_cited_original_source_does_not_change_other_pages(self):
        checkpoint = self.checkpoint()
        checkpoint['pending_outline']['slides'][0]['source_refs'].append('doc:s0002')
        with patch.object(LLMClient, 'complete', side_effect=AssertionError('不应重新请求模型')):
            result = self.planner.generate_outline(self.sources, slide_count=None, checkpoint=checkpoint)
        self.assertEqual(result, checkpoint['pending_outline'])


if __name__ == '__main__':
    unittest.main()
