import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMError
from authoring.planning import Planner
from authoring.outline_pipeline import chunk_sources, normalize_outline


STRUCTURE = {'title': '课程', 'type': 'technical', 'sections': ['机制'],
             'key_concepts': ['状态'], 'language': 'zh-CN', 'complexity': 'medium',
             'key_data': [], 'main_conclusions': []}


def outline(refs, point='原文事实'):
    return {'title': '课程', 'slides': [{'index': 1, 'title': '机制', 'layout': 'content',
        'slide_type': 'content', 'content_points': [point], 'source_refs': refs}]}


class OutlinePipelineTests(unittest.TestCase):
    def setUp(self):
        self.sources = [{'id': 'doc:s0001', 'text': '第一块原文。' * 300},
                        {'id': 'doc:s0002', 'text': '第二块尾部。' * 300}]
        self.client = LLMClient(LLMConfig(model='test', base_url='http://localhost/v1',
                                        repair_retries=0, retries=0))
        self.planner = Planner(self.client, visuals='off')

    def test_chunks_keep_original_ids_boundaries_overlap_and_tail(self):
        sources = [{'id': 'doc', 'text': '甲段。\n' * 1800, 'locator': '正文'}]
        chunks = chunk_sources(sources, chunk_size=1500, overlap=200)
        self.assertGreater(len(chunks), 1)
        text = chunks[0][0]['text']
        for previous, current in zip(chunks, chunks[1:]):
            self.assertEqual(previous[0]['text'][-200:], current[0]['text'][:200])
            text += current[0]['text'][200:]
        self.assertEqual(text, sources[0]['text'])
        self.assertTrue(all(sum(len(s['text']) for s in c) <= 1500 for c in chunks))
        self.assertEqual({s['id'] for c in chunks for s in c}, {'doc'})

    def test_structure_initial_refine_use_current_block_and_complete_previous_outline(self):
        initial = outline(['doc:s0001'], '已确认首块事实')
        final = outline(['doc:s0001', 'doc:s0002'], '首块和尾块事实')
        with patch.object(self.client, 'complete', side_effect=map(json.dumps, [STRUCTURE, initial, final])) as call:
            result = self.planner.generate_outline(self.sources, slide_count=1)
        self.assertEqual(result, final)
        self.assertEqual(call.call_count, 3)
        self.assertNotIn('第二块尾部', call.call_args_list[0].args[1])
        self.assertNotIn('第二块尾部', call.call_args_list[1].args[1])
        self.assertIn('已确认首块事实', call.call_args_list[2].args[1])
        self.assertIn('第二块尾部', call.call_args_list[2].args[1])

    def test_bad_json_calls_backup_recovery_with_original_constraints(self):
        messages = []
        self.planner.progress = messages.append
        good = outline(['doc:s0001'])
        with patch.object(self.client, 'complete', side_effect=[json.dumps(STRUCTURE), 'not json', json.dumps(good)]) as call:
            result = self.planner.generate_outline(self.sources[:1], slide_count=1)
        self.assertEqual(result, good)
        self.assertIn('错误恢复', call.call_args_list[-1].args[1])
        self.assertIn('not json', call.call_args_list[-1].args[1])
        self.assertIn('恰好为 1', call.call_args_list[-1].args[1])

    def test_failed_refine_keeps_checkpoint_and_resume_retries_same_block(self):
        saved = []
        initial = outline(['doc:s0001'])
        with patch.object(self.client, 'complete', side_effect=[json.dumps(STRUCTURE), json.dumps(initial), LLMError('断网')]):
            with self.assertRaisesRegex(LLMError, '断网'):
                self.planner.generate_outline(self.sources, slide_count=1,
                    checkpoint_ready=lambda value: saved.append(copy.deepcopy(value)))
        checkpoint = saved[-1]
        self.assertEqual(checkpoint['next_chunk'], 1)
        self.assertEqual(checkpoint['outline'], initial)
        final = outline(['doc:s0001', 'doc:s0002'])
        with patch.object(self.client, 'complete', return_value=json.dumps(final)) as call:
            result = self.planner.generate_outline(self.sources, slide_count=1, checkpoint=checkpoint)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(result, final)

    def test_recovery_failure_never_skips_tail_or_returns_partial_success(self):
        initial = outline(['doc:s0001'])
        with patch.object(self.client, 'complete', side_effect=[json.dumps(STRUCTURE), json.dumps(initial), 'bad', 'still bad']) as call:
            with self.assertRaisesRegex(LLMError, '错误恢复'):
                self.planner.generate_outline(self.sources, slide_count=1)
        self.assertEqual(call.call_count, 4)

    def test_future_refs_and_dropped_prior_refs_require_recovery(self):
        wrong = outline(['doc:s0002'])
        with patch.object(self.client, 'complete', side_effect=[json.dumps(STRUCTURE), json.dumps(wrong),
                json.dumps(outline(['doc:s0001'])), json.dumps(wrong),
                json.dumps(outline(['doc:s0001', 'doc:s0002']))]) as call:
            result = self.planner.generate_outline(self.sources, slide_count=1)
        self.assertEqual(call.call_count, 5)
        self.assertEqual(result['slides'][0]['source_refs'], ['doc:s0001', 'doc:s0002'])

    def test_standardization_is_lossless_and_does_not_invent_references(self):
        raw = {'title': '主题', 'total_pages': 10, 'slides': [{'page_number': '7', 'title': '页',
               'slide_type': 'content', 'content_points': '原文字符串', 'source_refs': ['doc']}]}
        old = copy.deepcopy(raw)
        clean = normalize_outline(raw, {})
        self.assertEqual(raw, old)
        self.assertEqual(clean['slides'][0]['index'], 1)
        self.assertEqual(clean['slides'][0]['content_points'], ['原文字符串'])
        self.assertEqual(clean['slides'][0]['layout'], 'content')
        self.assertNotIn('total_pages', clean)
        self.assertNotIn('source_refs', normalize_outline({'slides': [{}]}, {})['slides'][0])

    def test_topic_entry_does_not_run_file_structure_or_fake_sources(self):
        value = outline([])
        with patch.object(self.client, 'complete', return_value=json.dumps(value)) as call:
            result = self.planner.generate_topic_outline(topic='复位机制', slide_count=1)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(result['slides'][0]['source_refs'], [])
        self.assertNotIn('source_material', call.call_args.args[1])


if __name__ == '__main__':
    unittest.main()
