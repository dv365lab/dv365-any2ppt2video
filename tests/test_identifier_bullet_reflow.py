"""Bare signal lists can share their existing rows without rewriting identifiers."""
import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, StructuredOutputError
from authoring.planning import Planner, validate_slide_content


class IdentifierBulletReflowTests(unittest.TestCase):
    def setUp(self):
        self.template = {'available_layouts': ['content'],
                         'limits': {'title_chars': 22, 'max_bullets': 4, 'bullet_chars': 50}}
        self.page = {'index': 49, 'title': '阻塞流水线设计', 'layout': 'content',
                     'slide_type': 'content', 'source_refs': ['source1'], 'visual_kind': 'none'}
        self.candidate = {**self.page, 'subtitle': '', 'columns': [], 'bullets': [
            '原文依据：Pipe1 R、Pipe2 R、Pipe3 R',
            'validin、validout、pipe1_valid、pipe2_valid、pipe3_valid',
            'din、dout、en1、en2、en3、readin、readyout',
            '来源为原文或同页原图既有转写，无自行补全'],
            'visual': {'kind': 'none', 'caption': '来源支持的图示说明'}}

    def validate(self, candidate, maximum=50):
        template = {**self.template, 'limits': {**self.template['limits'], 'bullet_chars': maximum}}
        return validate_slide_content(candidate, {'source1'}, self.page, template=template)

    def test_reported_full_page_reflows_every_signal_in_order_without_model_repair(self):
        before = copy.deepcopy(self.candidate)
        client = LLMClient(LLMConfig(model='signal-list', retries=0, repair_retries=0))
        with patch.object(LLMClient, 'complete', return_value=json.dumps(self.candidate)) as complete:
            result = Planner(client).generate_slide_content({'title': '流水线', 'slides': [self.page]},
                self.page, [{'id': 'source1', 'text': json.dumps(self.candidate)}], template=self.template)
        complete.assert_called_once()
        self.assertEqual(len(result['bullets']), 4)
        self.assertTrue(all(len(text) <= 50 for text in result['bullets']))
        self.assertEqual('、'.join(result['bullets'][1:3]), '、'.join(before['bullets'][1:3]))
        self.assertEqual(result['bullets'][0], before['bullets'][0])
        self.assertEqual(result['bullets'][3], before['bullets'][3])
        self.assertEqual(result['source_refs'], before['source_refs'])
        self.assertEqual(self.candidate, before)
        self.assertEqual(self.validate(result), result)

    def test_title_repair_keeps_normalized_signal_lists_in_the_preserved_base(self):
        first = {**self.candidate, 'title': 'Blocking Pipeline 阻塞流水线设计'}
        with self.assertRaises(StructuredOutputError) as raised:
            self.validate(first)
        self.assertEqual(raised.exception.repair_paths, ('title',))
        normalized = raised.exception.repair_base
        self.assertTrue(all(len(text) <= 50 for text in normalized['bullets']))
        client = LLMClient(LLMConfig(model='signal-list', retries=0, repair_retries=1))
        with patch.object(LLMClient, 'complete', side_effect=[json.dumps(first),
                json.dumps({'title': self.page['title']})]) as complete:
            result = Planner(client).generate_slide_content({'title': '流水线', 'slides': [self.page]},
                self.page, [{'id': 'source1', 'text': json.dumps(first)}], template=self.template)
        self.assertEqual(complete.call_count, 2)
        self.assertEqual(result['bullets'], normalized['bullets'])

    def test_in_limit_lists_are_unchanged_and_unsafe_groups_still_fail(self):
        valid = {**self.candidate, 'bullets': ['validin、validout', 'din、dout']}
        self.assertEqual(self.validate(valid)['bullets'], valid['bullets'])
        long_list = self.candidate['bullets'][1]
        for bullets, maximum in (([long_list, '说明文字', 'din、dout'], 50),
                (['输入：' + long_list, '输出：din、dout'], 50),
                ([long_list, 'din、dout'], 20),
                (['a' * 51 + '、b', 'din、dout'], 50),
                ([long_list, "value=1'b0、mask=2'b00"], 50)):
            with self.subTest(bullets=bullets, maximum=maximum):
                candidate = {**self.candidate, 'bullets': bullets}
                before = copy.deepcopy(candidate)
                with self.assertRaises(StructuredOutputError):
                    self.validate(candidate, maximum)
                self.assertEqual(candidate, before)

    def test_reflow_preserves_three_rows_repeated_labels_and_is_idempotent(self):
        bullets = [self.candidate['bullets'][1], 'din、din', 'dout、en1']
        result = self.validate({**self.candidate, 'bullets': bullets})
        self.assertEqual(len(result['bullets']), 3)
        self.assertTrue(all(0 < len(text) <= 50 for text in result['bullets']))
        self.assertEqual('、'.join(result['bullets']), '、'.join(bullets))
        self.assertEqual(self.validate(result), result)


if __name__ == '__main__':
    unittest.main()
