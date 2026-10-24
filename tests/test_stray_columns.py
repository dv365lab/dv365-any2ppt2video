"""Top-level columns are program-owned outside two_column pages."""
import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, StructuredOutputError
from authoring.planning import Planner, validate_slide_content

SOURCE = 'src_e2c1e28a43071830:s0001'
EXPECTED = {'index': 13, 'title': '观察点设计要能排除不同解释', 'layout': 'content', 'slide_type': 'content',
            'source_refs': [SOURCE], 'visual_kind': 'comparison',
            'content_points': ['busy=0不能区分请求从未接受、任务正常结束、任务被复位取消等多种历史']}
COLUMNS = [{'title': '单一观察点', 'items': ['busy=0仅表示当前空闲', '无法区分请求从未接受',
                                            '无法区分任务正常结束或复位取消']},
           {'title': '排除不同解释', 'items': ['观察点需排除多种可能历史', '软件判定有据可依',
                                            '需确认接受事件真实存在']}]
# Verbatim shape of rejected/content-013-*.json from the failed job.
MIRRORED = {'index': 13, 'title': '观察点设计要能排除不同解释', 'subtitle': '', 'bullets': [],
            'columns': copy.deepcopy(COLUMNS), 'source_refs': [SOURCE], 'layout': 'content',
            'slide_type': 'content',
            'visual': {'kind': 'comparison', 'title': '观察点设计的对比维度',
                       'caption': '单一busy=0状态值无法区分请求从未接受、任务正常结束、任务被复位取消等多种可能历史',
                       'source_refs': [SOURCE], 'columns': copy.deepcopy(COLUMNS)}}


class StrayColumnTests(unittest.TestCase):
    def generate(self, responses, content_validator=None):
        prompts = []

        def complete(client, system, prompt):
            prompts.append(prompt)
            return json.dumps(responses[len(prompts) - 1], ensure_ascii=False)

        client = LLMClient(LLMConfig(model='test', repair_retries=2, retries=0))
        planner = Planner(client, content_validator=content_validator)
        with patch.object(LLMClient, 'complete', complete):
            result = planner.generate_slide_content(
                {'title': 'SoC', 'slides': [EXPECTED]}, EXPECTED,
                [{'id': SOURCE, 'text': 'busy=0不能区分请求从未接受、任务正常结束、任务被复位取消。'}])
        return result, prompts

    def test_mirrored_comparison_columns_from_failed_job_are_accepted_without_repair(self):
        result, prompts = self.generate([MIRRORED])
        self.assertEqual(len(prompts), 1)
        self.assertEqual(result['columns'], [])
        self.assertEqual(result['bullets'], [])
        self.assertEqual(result['visual']['columns'], COLUMNS)

    def test_new_facts_in_stray_columns_move_to_bullets_instead_of_being_dropped(self):
        page = {**EXPECTED, 'subtitle': '', 'bullets': ['已有要点'], 'visual': {'kind': 'none'},
                'columns': [{'title': '前提', 'bullets': ['已有要点', '复位后 busy 清零']}, '需软件确认']}
        result = validate_slide_content(page, {SOURCE}, {**EXPECTED, 'visual_kind': 'none'})
        self.assertEqual(result['columns'], [])
        self.assertEqual(result['bullets'], ['已有要点', '前提：复位后 busy 清零', '需软件确认'])

    def test_two_column_pages_keep_validating_their_own_columns(self):
        expected = {**EXPECTED, 'layout': 'two_column', 'visual_kind': 'none'}
        page = {**expected, 'subtitle': '', 'bullets': [], 'columns': [{'title': '仅一栏', 'bullets': ['事实']}]}
        with self.assertRaises(StructuredOutputError) as raised:
            validate_slide_content(page, {SOURCE}, expected)
        self.assertIn('columns', raised.exception.repair_paths)

    def test_patch_rounds_merge_into_the_normalized_page(self):
        # A long comparison item forces a visual.columns patch. Once the visual
        # changes, the stale mirror must not resurface as duplicate bullets.
        long_columns = copy.deepcopy(COLUMNS)
        long_columns[0]['items'][2] = '无法区分任务究竟是正常结束，还是在执行过程中被软件或硬件复位取消'
        first = {**copy.deepcopy(MIRRORED), 'columns': copy.deepcopy(long_columns)}
        first['visual']['columns'] = copy.deepcopy(long_columns)
        result, prompts = self.generate([first, {'visual': {'columns': COLUMNS,
            'caption': MIRRORED['visual']['caption']}, 'bullets': []}])
        self.assertEqual(len(prompts), 2)
        self.assertIn('visual.columns', prompts[1])
        self.assertNotIn('只有 two_column', prompts[1])
        self.assertEqual(result['columns'], [])
        self.assertEqual(result['bullets'], [])
        self.assertEqual(result['visual']['columns'], COLUMNS)

    def test_later_content_validator_patches_also_use_the_normalized_page(self):
        calls = []
        condensed = [{'title': '单一观察点', 'items': ['busy=0仅示空闲', '不能区分未接受', '不能区分结束或取消']},
                     {'title': '排除不同解释', 'items': ['排除多种历史', '判定有据可依', '确认接受事件']}]

        def reject_geometry_once(page):
            calls.append(page)
            if len(calls) == 1:
                raise StructuredOutputError('对比栏超出几何容量', ('visual.columns',))

        result, prompts = self.generate([MIRRORED, {'visual': {'columns': condensed}}],
                                        content_validator=reject_geometry_once)
        self.assertEqual(len(prompts), 2)
        self.assertEqual(result['columns'], [])
        self.assertEqual(result['bullets'], [])
        self.assertEqual(result['visual']['columns'], condensed)

    def test_omitted_patch_field_feedback_requires_explicit_empty_value(self):
        def validate(value):
            if value.get('subtitle'):
                raise StructuredOutputError('subtitle 必须为空', ('subtitle',))
            return value

        responses = [{'title': '页', 'subtitle': '多余'}, {}, {'subtitle': ''}]
        prompts = []

        def complete(client, system, prompt):
            prompts.append(prompt)
            return json.dumps(responses[len(prompts) - 1], ensure_ascii=False)

        client = LLMClient(LLMConfig(model='test', repair_retries=2, retries=0))
        with patch.object(LLMClient, 'complete', complete):
            result = client.generate_json('system', 'task', validate)
        self.assertEqual(result, {'title': '页', 'subtitle': ''})
        self.assertIn('显式写 [] 或 ""', prompts[1])
        self.assertIn('需要清空时显式返回 [] 或 ""', prompts[2])


if __name__ == '__main__':
    unittest.main()
