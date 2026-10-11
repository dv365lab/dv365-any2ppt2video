"""Recovery and checkpoint boundaries must not silently bypass outline contracts."""

import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig
from authoring.outline_detail import source_steps
from authoring.outline_pipeline import chunk_sources, validate_structure
from authoring.planning import Planner


STRUCTURE = {'title': None, 'type': 'technical', 'sections': [], 'key_concepts': [],
             'language': 'zh-CN', 'complexity': 'medium', 'key_data': [], 'main_conclusions': []}


def outline(refs):
    return {'title': '课程', 'slides': [{'index': 1, 'title': '机制说明', 'layout': 'content',
            'slide_type': 'content', 'content_points': ['资料中的机制'], 'source_refs': refs}]}


class OutlinePipelineEdgeTests(unittest.TestCase):
    def setUp(self):
        self.client = LLMClient(LLMConfig(model='test', base_url='http://localhost/v1',
                                         retries=0, repair_retries=0))
        self.planner = Planner(self.client, visuals='off')

    def test_missing_source_title_normalizes_to_null_without_inventing_title(self):
        missing_title = {key: value for key, value in STRUCTURE.items() if key != 'title'}
        self.assertEqual(validate_structure(missing_title), STRUCTURE)
        self.assertNotIn('title', missing_title)

    def test_missing_required_structure_field_can_use_backup_recovery(self):
        invalid = {key: value for key, value in STRUCTURE.items() if key != 'type'}
        expected = outline(['doc'])
        with patch.object(self.client, 'complete', side_effect=map(json.dumps, [invalid, STRUCTURE, expected])) as call:
            actual = self.planner.generate_outline([{'id': 'doc', 'text': '无标题正文。'}], slide_count=1)
        self.assertEqual(actual, expected)
        self.assertIn('错误恢复', call.call_args_list[1].args[1])

    def test_overlap_does_not_turn_fenced_example_steps_into_teaching_requirements(self):
        text = ('# 正文\n' + 'x' * 2650 + '\n```text\nStep 1: fake\nStep 2: fake\n' +
                'y' * 900 + '\n```\n' + 'z' * 4000)
        sources = [{'id': 'doc:s0001', 'text': text}]
        self.assertEqual(source_steps(sources), [])
        chunks = chunk_sources(sources)
        self.assertGreaterEqual(len(chunks), 3)
        unit = {'id': 'mechanism', 'title': '机制说明', 'objective': '理解正文机制',
                'facts': ['示例代码不代表额外业务步骤'], 'source_refs': ['doc:s0001']}
        expected = outline(['doc:s0001'])
        expected['learning_units'] = [unit]
        expected['slides'][0]['learning_unit_ids'] = ['mechanism']
        replies = [STRUCTURE]
        for _ in chunks:
            replies.extend([{'learning_units': [unit]}, expected])
        with patch.object(self.client, 'complete', side_effect=map(json.dumps, replies)) as call:
            actual = self.planner.generate_outline(sources, slide_count=None)
        self.assertEqual(actual, expected)
        self.assertEqual(call.call_count, 1 + 2 * len(chunks))

    def test_invalid_checkpoint_cannot_bypass_read_source_coverage(self):
        sources = [{'id': 'first', 'text': '首块原文。' * 400},
                   {'id': 'last', 'text': '尾块原文。' * 400}]
        self.assertEqual(len(chunk_sources(sources)), 2)
        final = outline(['first', 'last'])
        cases = [
            {'next_chunk': 2, 'outline': outline(['first'])},
            {'next_chunk': 0, 'outline': {'broken': True}},
        ]
        for case in cases:
            checkpoint = {'structure': copy.deepcopy(STRUCTURE), 'context': '',
                          'learning_units': None, 'units_chunk': -1, **case}
            with self.subTest(case=case), patch.object(self.client, 'complete',
                    side_effect=map(json.dumps, [STRUCTURE, outline(['first']), final])) as call:
                actual = self.planner.generate_outline(sources, slide_count=1, checkpoint=checkpoint)
                self.assertEqual(actual, final)
                self.assertEqual(call.call_count, 3)


if __name__ == '__main__':
    unittest.main()
