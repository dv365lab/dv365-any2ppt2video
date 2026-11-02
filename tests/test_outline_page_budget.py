"""Automatic teaching pages reserve coverage before spending extra page slots."""
import copy
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMError
from authoring.planning import Planner, validate_outline
from authoring.outline_detail import validate_unit_coverage
from authoring.outline_repair import repair_outline_coverage


def unit(number):
    return {'id': f'unit_{number}', 'title': f'独立任务 {number}', 'objective': f'理解任务 {number}',
            'facts': [f'任务 {number} 的精确条件'], 'source_refs': ['source1']}


def page(number, part=1, *, visual='none', points=None):
    return {'index': 1, 'title': f'任务 {number} 的说明 {part}', 'layout': 'content',
            'slide_type': 'content', 'learning_unit_ids': [f'unit_{number}'],
            'source_refs': ['source1'], 'content_points': points or [f'条件 {number}-{part}'],
            'visual_kind': visual, 'visual_goal': f'解释任务 {number} 的条件 {part}'}


def outline(pages, units):
    result = {'title': '教学课程', 'slides': copy.deepcopy(pages), 'learning_units': copy.deepcopy(units)}
    for index, item in enumerate(result['slides'], 1):
        item['index'] = index
    return result


class OutlinePageBudgetTests(unittest.TestCase):
    def setUp(self):
        self.planner = Planner(LLMClient(LLMConfig(model='test')), visuals='auto')
        self.sources = [{'id': 'source1', 'text': '所有任务的已确认来源。'}]
        self.options = {'slide_count': None, 'outline_detail': 'detailed'}

    def repair(self, candidate, *, saved=None, options=None):
        return repair_outline_coverage(self.planner, candidate, previous_outline=None,
            learning_units=candidate['learning_units'], sources=self.sources, template={},
            options=options or self.options, draft_ready=saved.append if saved is not None else None)

    def fake_request(self, planner, *, units, capacity, **kwargs):
        # A model that treats the maximum as its target must still not exhaust
        # slots reserved for the other units.
        number = int(units[0]['id'].split('_')[1])
        return [page(number, part) for part in range(1, capacity + 1)]

    def assert_preserved(self, before, after):
        for item in before['slides']:
            if item['slide_type'] != 'content':
                self.assertIn({k: v for k, v in item.items() if k != 'index'},
                              [{k: v for k, v in p.items() if k != 'index'} for p in after['slides']])
                continue
            pages = [p for p in after['slides'] if p.get('learning_unit_ids') == item['learning_unit_ids']]
            self.assertTrue(pages)
            points = {text for p in pages for text in p['content_points']}
            self.assertTrue(set(item['content_points']) <= points)
            self.assertTrue(set(item['source_refs']) <= {ref for p in pages for ref in p['source_refs']})
        self.assertEqual(after['learning_units'], before['learning_units'])
        checked = validate_outline(after, {'source1'})
        self.assertTrue(validate_unit_coverage(checked, required=True)['checked'])

    def test_missing_units_get_one_page_before_extra_splitting(self):
        units = [unit(number) for number in range(1, 6)]
        candidate = outline([page(1)], units)
        with patch('authoring.outline_repair._request_pages', side_effect=self.fake_request) as request:
            result = self.repair(candidate)
        self.assertEqual(len(result['slides']), 5)
        self.assertTrue(all(call.kwargs['capacity'] == 1 for call in request.call_args_list))
        self.assert_preserved(candidate, result)

    def test_near_limit_keeps_a_slot_for_every_remaining_unit(self):
        units = [unit(number) for number in range(1, 6)]
        candidate = outline([page(1, part, points=[f'精确事实 {part}-{n}' for n in range(8)])
                             for part in range(96)], units)
        with patch('authoring.outline_repair._request_pages', side_effect=self.fake_request) as request:
            result = self.repair(candidate)
        self.assertEqual(request.call_count, 4)
        self.assertEqual(len(result['slides']), 100)
        self.assert_preserved(candidate, result)

    def test_full_saved_draft_compacts_same_unit_text_and_resumes_missing_units(self):
        units = [unit(number) for number in range(1, 34)]
        pages = [page(number, part) for number in range(1, 26) for part in range(1, 5)]
        candidate = outline(pages, units)
        before = copy.deepcopy(candidate)
        with patch('authoring.outline_repair._request_pages', side_effect=self.fake_request) as request:
            result = self.repair(candidate)
        self.assertEqual(request.call_count, 8)
        self.assertLessEqual(len(result['slides']), 100)
        self.assertEqual(candidate, before)
        self.assert_preserved(candidate, result)
        for old in candidate['slides']:
            same = [p for p in result['slides'] if p.get('learning_unit_ids') == old['learning_unit_ids']]
            self.assertIn(old['title'], {text for p in same for text in p['content_points']})
            self.assertTrue(any(old['visual_goal'] in p.get('visual_goal', '') for p in same))

    def test_pressure_keeps_navigation_and_illustrated_pages_unchanged(self):
        units = [unit(number) for number in range(1, 4)]
        cover = {'index': 1, 'title': '封面', 'slide_type': 'title', 'layout': 'cover',
                 'content_points': [], 'source_refs': ['source1']}
        graph = page(2, visual='architecture')
        candidate = outline([cover, *[page(1, part) for part in range(98)], graph], units)
        for item in candidate['slides'][1:-1]:
            item['visual_goal'] = '解释同一任务的条件'
        with patch('authoring.outline_repair._request_pages', side_effect=self.fake_request):
            result = self.repair(candidate)
        self.assert_preserved(candidate, result)
        self.assertIn({k: v for k, v in graph.items() if k != 'index'},
                      [{k: v for k, v in p.items() if k != 'index'} for p in result['slides']])

    def test_without_pressure_old_pages_are_retained_exactly(self):
        candidate = outline([page(1, 1), page(1, 2)], [unit(1), unit(2)])
        with patch('authoring.outline_repair._request_pages', side_effect=self.fake_request):
            result = self.repair(candidate)
        self.assertEqual(result['slides'][:2], candidate['slides'])

    def test_compacted_draft_is_saved_before_a_later_request_fails(self):
        candidate = outline([page(1, part) for part in range(100)], [unit(1), unit(2)])
        for item in candidate['slides']:
            item['visual_goal'] = '解释同一任务的条件'
        saved = []
        with patch('authoring.outline_repair._request_pages', side_effect=LLMError('服务暂时失败')):
            with self.assertRaisesRegex(LLMError, '服务暂时失败'):
                self.repair(candidate, saved=saved)
        self.assertTrue(saved)
        self.assertLess(len(saved[-1]['slides']), 100)
        with patch('authoring.outline_repair._request_pages', side_effect=self.fake_request) as request:
            result = self.repair(saved[-1])
        self.assertEqual(request.call_count, 1)
        self.assert_preserved(candidate, result)

    def test_unique_facts_are_preserved_when_an_extra_page_is_needed(self):
        candidate = outline([page(1, part, points=[f'精确事实 {part}-{n}' for n in range(8)])
                             for part in range(100)], [unit(1), unit(2)])
        before = copy.deepcopy(candidate)
        with patch('authoring.outline_repair._request_pages', side_effect=self.fake_request) as request:
            result = self.repair(candidate)
        self.assertEqual(len(result['slides']), 101)
        self.assert_preserved(candidate, result)
        self.assertEqual(candidate, before)
        request.assert_called_once()

    def test_illustrated_pages_are_not_removed_to_fit_limit(self):
        candidate = outline([page(1, part, visual='architecture') for part in range(100)],
                             [unit(1), unit(2)])
        with patch('authoring.outline_repair._request_pages', side_effect=self.fake_request) as request:
            result = self.repair(candidate)
        self.assertEqual(len(result['slides']), 101)
        self.assertEqual(result['slides'][:100], candidate['slides'])
        self.assert_preserved(candidate, result)
        request.assert_called_once()

    def test_fixed_or_compact_mode_is_not_compacted(self):
        candidate = outline([page(1, part) for part in range(100)], [unit(1), unit(2)])
        for options in ({'slide_count': 100}, {'outline_detail': 'compact'}):
            self.assertEqual(self.repair(candidate, options=options), candidate)

    def test_restoring_extra_old_pages_does_not_consume_later_units_slots(self):
        units = [unit(number) for number in range(1, 6)]
        candidate = outline([page(1, part, points=[f'精确事实 {part}-{n}' for n in range(8)])
                             for part in range(96)], units)
        previous = outline([page(2, part) for part in range(1, 5)], units)
        with patch('authoring.outline_repair._request_pages', side_effect=self.fake_request) as request:
            result = repair_outline_coverage(self.planner, candidate, previous_outline=previous,
                learning_units=units, sources=self.sources, template={}, options=self.options)
        self.assertEqual(request.call_count, 3)
        self.assertEqual(len(result['slides']), 100)
        self.assert_preserved(candidate, result)
        self.assert_preserved(previous, result)


if __name__ == '__main__':
    unittest.main()
