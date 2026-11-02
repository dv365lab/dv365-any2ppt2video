"""Regressions for bounded teaching-coverage repair without rewriting good pages."""
import copy
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMError, LLMOutputTruncated
from authoring.outline_repair import repair_outline_coverage
from authoring.planning import Planner, validate_outline
from authoring.outline_detail import validate_unit_coverage


class OutlineCoverageRepairTests(unittest.TestCase):
    def setUp(self):
        self.sources = [
            {'id': f'doc:s{index:04}', 'text': f'概念 {index} 的来源事实。', 'locator': f'第 {index} 节'}
            for index in range(1, 5)
        ]
        self.units = [
            {'id': f'unit_{index}', 'title': f'概念 {index}', 'objective': f'理解概念 {index}',
             'facts': [f'来源事实 {index}'], 'source_refs': [f'doc:s{index:04}']}
            for index in range(1, 5)
        ]
        self.planner = Planner(LLMClient(LLMConfig(model='local-contract', max_tokens=16384,
                                                timeout=600, retries=2, repair_retries=2)), visuals='off')
        self.options = {'topic': '用户指定主题', 'audience': '初学者', 'language': 'zh-CN',
                        'requirements': '保留计算前提', 'slide_count': None, 'outline_detail': 'detailed'}

    def page(self, unit_number, *, title=None):
        unit = self.units[unit_number - 1]
        return {'index': unit_number, 'title': title or unit['title'],
                'content_points': list(unit['facts']), 'layout': 'content', 'slide_type': 'content',
                'source_refs': list(unit['source_refs']), 'learning_unit_ids': [unit['id']]}

    @staticmethod
    def conclusion():
        return {'index': 1, 'title': '课程总结', 'content_points': ['复习关键计算前提'],
                'layout': 'content', 'slide_type': 'conclusion',
                'source_refs': ['doc:s0001'], 'learning_unit_ids': []}

    @staticmethod
    def outline(pages, units, title='候选大纲标题保持不动'):
        pages = copy.deepcopy(pages)
        for index, page in enumerate(pages, 1):
            page['index'] = index
        return {'title': title, 'slides': pages, 'learning_units': copy.deepcopy(units)}

    def repair(self, candidate, previous=None, *, units=None, options=None):
        return repair_outline_coverage(self.planner, candidate, previous_outline=previous,
            learning_units=self.units if units is None else units, sources=self.sources,
            template={}, options=self.options if options is None else options)

    def assert_valid_coverage(self, result):
        checked = validate_outline(result, {source['id'] for source in self.sources})
        self.assertTrue(validate_unit_coverage(checked, required=True)['checked'])

    def test_restore_unchanged_missing_unit_preserves_every_page_field_and_inputs(self):
        missing = self.page(2)
        missing.update(visual_kind='architecture', visual_goal='保留链路方向与速率关系',
                       source_refs=['doc:s0002', 'doc:s0001'])
        previous = self.outline([self.page(1), missing, self.page(3), self.conclusion()], self.units[:3],
                                title='上轮标题')
        candidate = self.outline([self.page(1, title='本轮有效页的新标题'), self.page(3), self.conclusion()],
                                 self.units[:3])
        snapshot = copy.deepcopy((candidate, previous, self.units, self.sources, self.options))
        with patch.object(LLMClient, 'complete', side_effect=AssertionError('完整旧页不应调用模型')) as complete:
            result = self.repair(candidate, previous, units=self.units[:3])
        expected = self.outline([candidate['slides'][0], missing, candidate['slides'][1],
                                 candidate['slides'][2]], self.units[:3])
        self.assertEqual(result, expected)
        self.assertEqual((candidate, previous, self.units, self.sources, self.options), snapshot)
        complete.assert_not_called()
        self.assert_valid_coverage(result)

    def test_restore_all_valid_pages_for_lost_unit_in_original_order(self):
        definition = self.page(2, title='概念二定义')
        calculation = self.page(2, title='概念二算例')
        calculation['content_points'] = ['前提不变时计算结果为二']
        previous = self.outline([self.page(1), definition, calculation, self.conclusion()], self.units[:2])
        candidate = self.outline([self.page(1), self.conclusion()], self.units[:2])
        with patch.object(LLMClient, 'complete', side_effect=AssertionError('不应调用模型')) as complete:
            result = self.repair(candidate, previous, units=self.units[:2])
        expected = self.outline([self.page(1), definition, calculation, self.conclusion()], self.units[:2])
        self.assertEqual(result, expected)
        complete.assert_not_called()
        self.assert_valid_coverage(result)

    def test_multiple_restored_units_follow_ledger_order_before_closing_pages(self):
        thanks = {'index': 1, 'title': '谢谢', 'content_points': [], 'layout': 'closing',
                  'slide_type': 'thankyou', 'source_refs': ['doc:s0001'], 'learning_unit_ids': []}
        previous = self.outline([self.page(1), self.page(2), self.page(3), self.page(4),
                                 self.conclusion(), thanks], self.units)
        candidate = self.outline([self.page(1), self.page(3), self.conclusion(), thanks], self.units)
        with patch.object(LLMClient, 'complete', side_effect=AssertionError('不应调用模型')) as complete:
            result = self.repair(candidate, previous)
        self.assertEqual(result, previous)
        complete.assert_not_called()
        self.assert_valid_coverage(result)

    def test_valid_candidate_is_not_rewritten(self):
        candidate = self.outline([self.page(1), self.page(2), self.conclusion()], self.units[:2])
        before = copy.deepcopy(candidate)
        with patch.object(LLMClient, 'complete', side_effect=AssertionError('不应调用模型')) as complete:
            result = self.repair(candidate, units=self.units[:2])
        self.assertEqual(result, before)
        self.assertEqual(candidate, before)
        complete.assert_not_called()

    def test_changed_unit_never_silently_reuses_a_stale_page(self):
        for field, updated in [('title', '更新的概念标题'), ('objective', '新的教学目标'),
                               ('facts', ['后续资料修正后的事实']), ('source_refs', ['doc:s0003'])]:
            with self.subTest(changed_field=field):
                previous = self.outline([self.page(1), self.page(2)], self.units[:2])
                changed_units = copy.deepcopy(self.units[:2])
                changed_units[1][field] = updated
                candidate = self.outline([self.page(1)], changed_units)
                before = copy.deepcopy((candidate, previous, changed_units))
                with patch.object(LLMClient, 'complete', side_effect=LLMError('局部请求标记')) as complete:
                    with self.assertRaisesRegex(LLMError, '局部请求标记'):
                        self.repair(candidate, previous, units=changed_units)
                complete.assert_called_once()
                self.assertEqual((candidate, previous, changed_units), before)

    def test_invalid_previous_page_is_never_restored_as_success(self):
        for field, value in [('source_refs', ['doc:unknown']), ('learning_unit_ids', ['unit_1', 'unit_2']),
                             ('content_points', []), ('layout', 'nonexistent')]:
            with self.subTest(invalid_field=field):
                previous = self.outline([self.page(1), self.page(2)], self.units[:2])
                previous['slides'][1][field] = value
                candidate = self.outline([self.page(1)], self.units[:2])
                with patch.object(LLMClient, 'complete', side_effect=LLMError('局部请求标记')) as complete:
                    with self.assertRaisesRegex(LLMError, '局部请求标记'):
                        self.repair(candidate, previous, units=self.units[:2])
                complete.assert_called_once()

    def test_fixed_count_and_compact_mode_do_not_automatically_add_pages(self):
        previous = self.outline([self.page(1), self.page(2)], self.units[:2])
        candidate = self.outline([self.page(1)], self.units[:2])
        for changes in ({'slide_count': 1}, {'outline_detail': 'compact'}):
            with self.subTest(options=changes):
                with patch.object(LLMClient, 'complete', side_effect=AssertionError('不应调用模型')) as complete:
                    result = self.repair(candidate, previous, units=self.units[:2],
                                         options={**self.options, **changes})
                self.assertEqual(result, candidate)
                complete.assert_not_called()

    def test_missing_coverage_can_restore_a_101st_page_without_dropping_old_pages(self):
        previous = self.outline([self.page(1), self.page(2)], self.units[:2])
        pages = [self.page(1, title=f'已有有效页 {index}') for index in range(100)]
        for index, page in enumerate(pages):
            page['content_points'] = [f'不可丢失的独立事实 {index}-{point}' for point in range(8)]
        candidate = self.outline(pages,
                                 self.units[:2])
        before = copy.deepcopy(candidate)
        with patch.object(LLMClient, 'complete', side_effect=AssertionError('已有旧页可恢复')) as complete:
            result = self.repair(candidate, previous, units=self.units[:2])
        self.assertEqual(len(result['slides']), 101)
        self.assertEqual(result['slides'][:100], candidate['slides'])
        self.assertEqual(candidate, before)
        complete.assert_not_called()

    def test_missing_new_unit_uses_small_request_and_keeps_other_pages_and_config(self):
        config = replace(self.planner.client.config, enable_reasoning=True, reasoning_effort='high')
        self.planner.client = LLMClient(config)
        candidate = self.outline([self.page(1, title='本轮有效页保留'), self.conclusion()], self.units[:2])
        candidate['slides'][0]['content_points'] = ['这个已通过校验的段落不需要送去重新生成']
        before = copy.deepcopy(candidate)
        replacement = self.page(2)
        replacement['index'] = 1
        calls = []

        def complete(client, system, prompt):
            calls.append((client.config, prompt))
            return json.dumps({'slides': [replacement]}, ensure_ascii=False)

        with patch.object(LLMClient, 'complete', complete):
            result = self.repair(candidate, units=self.units[:2])
        self.assertEqual(len(calls), 1)
        active_config, prompt = calls[0]
        self.assertLessEqual(active_config.max_tokens, 4096)
        self.assertLessEqual(active_config.timeout, 90)
        self.assertEqual(active_config.retries, 0)
        self.assertLessEqual(active_config.repair_retries, 1)
        self.assertEqual(active_config.reasoning_effort, 'low')
        self.assertEqual(self.planner.client.config, config)
        self.assertIn('unit_2', prompt)
        self.assertIn(self.units[1]['facts'][0], prompt)
        self.assertNotIn(candidate['slides'][0]['content_points'][0], prompt)
        expected = self.outline([candidate['slides'][0], replacement, candidate['slides'][1]], self.units[:2])
        self.assertEqual(result, expected)
        self.assertEqual(candidate, before)
        self.assert_valid_coverage(result)

    def test_multi_unit_page_is_replaced_once_before_missing_coverage_is_computed(self):
        bad = self.page(1, title='错误合并两个概念')
        bad['learning_unit_ids'] = ['unit_1', 'unit_2']
        bad['source_refs'] = ['doc:s0001', 'doc:s0002']
        candidate = self.outline([bad, self.page(3), self.conclusion()], self.units[:3])
        before = copy.deepcopy(candidate)
        response = {'slides': [self.page(1), self.page(2)]}
        with patch.object(LLMClient, 'complete', return_value=json.dumps(response, ensure_ascii=False)) as complete:
            result = self.repair(candidate, units=self.units[:3])
        complete.assert_called_once()
        expected = self.outline([self.page(1), self.page(2), candidate['slides'][1], candidate['slides'][2]],
                                self.units[:3])
        self.assertEqual(result, expected)
        self.assertEqual(candidate, before)
        self.assert_valid_coverage(result)

    def test_local_response_cannot_overwrite_an_unaffected_unit(self):
        candidate = self.outline([self.page(1), self.conclusion()], self.units[:2])
        unwanted = self.page(1, title='模型试图改写有效页')
        good = self.page(2)
        good['index'] = 1
        responses = [{'slides': [unwanted]}, {'slides': [good]}]
        with patch.object(LLMClient, 'complete', side_effect=[json.dumps(value, ensure_ascii=False)
                                                           for value in responses]) as complete:
            result = self.repair(candidate, units=self.units[:2])
        self.assertEqual(complete.call_count, 2)
        expected = self.outline([candidate['slides'][0], good, candidate['slides'][1]], self.units[:2])
        self.assertEqual(result, expected)
        self.assert_valid_coverage(result)

    def test_bad_local_sources_and_bindings_remain_validation_errors(self):
        for field, value in [('source_refs', ['doc:unknown']), ('learning_unit_ids', ['unknown']),
                             ('learning_unit_ids', ['unit_1', 'unit_2'])]:
            with self.subTest(field=field, value=value):
                candidate = self.outline([self.page(1)], self.units[:2])
                before = copy.deepcopy(candidate)
                bad = self.page(2)
                bad['index'] = 1
                bad[field] = value
                with patch.object(LLMClient, 'complete', return_value=json.dumps({'slides': [bad]},
                                                                                 ensure_ascii=False)) as complete:
                    with self.assertRaises((LLMError, ValueError)):
                        self.repair(candidate, units=self.units[:2])
                self.assertLessEqual(complete.call_count, 4)
                self.assertEqual(candidate, before)

    def test_truncation_during_local_page_repair_stays_within_small_request_budget(self):
        candidate = self.outline([self.page(1)], self.units[:2])
        replacement = self.page(2)
        replacement['index'] = 1
        configs = []

        def complete(client, system, prompt):
            configs.append(client.config)
            if len(configs) <= 2:
                raise LLMOutputTruncated('{"slides":[')
            return json.dumps({'slides': [replacement]}, ensure_ascii=False)

        with patch.object(LLMClient, 'complete', complete):
            result = self.repair(candidate, units=self.units[:2])
        self.assertLessEqual(len(configs), 4)
        for config in configs:
            self.assertLessEqual(config.max_tokens, 4096)
            self.assertLessEqual(config.timeout, 90)
            self.assertEqual(config.retries, 0)
        self.assertEqual(self.planner.client.config.max_tokens, 16384)
        self.assert_valid_coverage(result)


if __name__ == '__main__':
    unittest.main()
