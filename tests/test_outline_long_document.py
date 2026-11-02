"""Automatic file outlines grow past 100 pages through bounded local requests."""
import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig
from authoring.outline_detail import validate_unit_coverage
from authoring.outline_incremental import is_incremental_outline, prepare_incremental_outline
from authoring.outline_pipeline import chunk_sources
from authoring.outline_repair import repair_outline_coverage, repair_outline_source_coverage
from authoring.planning import Planner, validate_learning_units, validate_outline
from tests.test_outline_incremental_pipeline import STRUCTURE, outline, page, unit


class LongDocumentOutlineTests(unittest.TestCase):
    def setUp(self):
        self.client = LLMClient(LLMConfig(model='test', retries=0, repair_retries=0))
        self.planner = Planner(self.client, visuals='off')
        self.old_units = [unit(index) for index in range(1, 111)]
        self.previous = outline(self.old_units)
        self.sources = [{'id': 'doc:s0001', 'text': '旧事实。' * 750},
                        {'id': 'doc:s0002', 'text': '新增独立事实。' * 30}]

    def test_artifact_validation_and_incremental_update_accept_over_100_units_and_pages(self):
        checked = validate_outline(self.previous, {'doc:s0001'})
        self.assertEqual(len(validate_learning_units(self.old_units, {'doc:s0001'})), 110)
        newer = [*self.old_units, unit(111, 'doc:s0002')]
        self.assertTrue(is_incremental_outline(checked, newer, detail='detailed', slide_count=None))
        prepared = prepare_incremental_outline(checked, newer)
        self.assertEqual(prepared['slides'], self.previous['slides'])
        self.assertEqual(prepared['learning_units'], newer)

    def test_missing_pages_past_100_are_requested_one_at_a_time_without_dropping_old_pages(self):
        units = [*self.old_units, unit(111), unit(112)]
        candidate = {**self.previous, 'learning_units': units}
        before = copy.deepcopy(candidate)
        def request(planner, *, units, capacity, **kwargs):
            self.assertEqual(capacity, 1)
            return [page(units[0])]
        with patch('authoring.outline_repair._request_pages', side_effect=request) as requested:
            result = repair_outline_coverage(self.planner, candidate, previous_outline=self.previous,
                learning_units=units, sources=self.sources, template={},
                options={'slide_count': None, 'outline_detail': 'detailed'})
        self.assertEqual(requested.call_count, 2)
        self.assertEqual(result['slides'][:110], self.previous['slides'])
        self.assertEqual(len(result['slides']), 112)
        self.assertEqual(candidate, before)
        validate_unit_coverage(result, required=True)

    def test_long_checkpoint_resumes_only_new_delta_and_page_and_can_resume_again_without_calls(self):
        self.assertEqual(len(chunk_sources(self.sources)), 2)
        checkpoint = {'next_chunk': 1, 'units_chunk': 0, 'structure': copy.deepcopy(STRUCTURE),
                      'context': '首块完成', 'outline': self.previous, 'learning_units': self.old_units}
        newer = unit(111, 'doc:s0002')
        replies = [json.dumps(value, ensure_ascii=False) for value in
                   ({'learning_units': [newer]}, {'slides': [page(newer)]})]
        saved = []
        with patch.object(LLMClient, 'complete', side_effect=replies) as complete:
            result = self.planner.generate_outline(self.sources, slide_count=None,
                checkpoint=checkpoint, checkpoint_ready=saved.append)
        self.assertEqual(complete.call_count, 2)
        self.assertEqual(result['slides'][:110], self.previous['slides'])
        self.assertEqual(len(result['learning_units']), 111)
        with patch.object(LLMClient, 'complete', side_effect=AssertionError('reuse complete checkpoint')) as complete:
            resumed = self.planner.generate_outline(self.sources, slide_count=None, checkpoint=saved[-1])
        complete.assert_not_called()
        self.assertEqual(resumed, result)

    def test_omitted_source_can_add_a_new_unit_after_the_100th_unit(self):
        response = {'source_kind': 'diagram_labels', 'learning_units': [
            {'id': 'local_01', 'title': '新增标注', 'source_quotes': ['Camera'],
             'source_refs': ['doc:s0002']}]}
        sources = [self.sources[0], {'id': 'doc:s0002', 'text': 'Camera'}]
        with patch.object(LLMClient, 'complete', return_value=json.dumps(response)) as complete:
            result = repair_outline_source_coverage(self.planner, self.previous,
                required_refs={'doc:s0001', 'doc:s0002'}, sources=sources, template={},
                options={'slide_count': None, 'outline_detail': 'detailed'})
        complete.assert_called_once()
        self.assertEqual(result['slides'][:110], self.previous['slides'])
        self.assertEqual(len(result['learning_units']), 111)
        self.assertEqual(result['slides'][-1]['source_refs'], ['doc:s0002'])

    def test_explicit_page_count_validation_is_unchanged(self):
        with patch.object(LLMClient, 'complete', side_effect=AssertionError('invalid fixed count')) as complete:
            with self.assertRaises(ValueError):
                self.planner.generate_outline(self.sources, slide_count=101)
        complete.assert_not_called()


if __name__ == '__main__':
    unittest.main()
