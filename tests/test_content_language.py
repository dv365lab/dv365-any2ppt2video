"""English source prose must not override an explicitly Chinese page task."""
import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMStructuredOutputError
from authoring.planning import Planner


class ContentLanguageTests(unittest.TestCase):
    def setUp(self):
        self.page = {'index': 13, 'title': 'Summary & Key Takeaways',
                     'content_points': ['Arbitration resolves concurrent master requests to a shared slave'],
                     'layout': 'content', 'slide_type': 'conclusion', 'source_refs': ['source1'], 'visual_kind': 'none'}
        self.base = {**self.page, 'title': 'Key Takeaways', 'subtitle': '', 'columns': [],
                     'bullets': ['Arbitration resolves concurrent requests to one slave',
                                 'LRU uses priority groups with two-level arbitration',
                                 'Round Robin allocates slots by priority',
                                 'Both balance timeliness and fairness']}
        self.fixed = {**self.base, 'title': '核心结论', 'bullets': [
            '仲裁决定多个Master并发请求同一Slave时的访问权',
            'LRU按优先级分组，采用两级仲裁',
            'Round Robin按槽位分配，并设置仲裁点',
            '两种机制兼顾高优先级任务及时性与同级公平性']}
        self.sources = [{'id': 'source1', 'text': '。'.join(self.page['content_points'])}]
        self.template = {'limits': {'title_chars': 22, 'max_bullets': 4, 'bullet_chars': 50}}

    def generate(self, responses, language='zh-CN', repairs=1):
        calls = []
        def complete(client, system, prompt):
            calls.append(prompt)
            return json.dumps(responses.pop(0), ensure_ascii=False)
        client = LLMClient(LLMConfig(model='language-contract', repair_retries=repairs, retries=0))
        with patch.object(LLMClient, 'complete', complete):
            result = Planner(client).generate_slide_content(
                {'title': 'Arbitration Mechanism', 'slides': [self.page]}, self.page, self.sources,
                language=language, template=self.template)
        return result, calls

    def test_oversized_english_repair_gets_explicit_chinese_direction(self):
        original = copy.deepcopy(self.base)
        result, calls = self.generate([self.base, {'bullets': self.fixed['bullets']}])
        self.assertIn('简体中文', calls[0])
        self.assertIn('简体中文', calls[1])
        self.assertIn('英文大纲', calls[1])
        self.assertIn('逐条对照翻译', calls[1])
        self.assertEqual(result['bullets'], self.fixed['bullets'])
        self.assertEqual(result['source_refs'], ['source1'])
        self.assertEqual(self.base, original)
        self.assertTrue(all(len(text) <= 50 for text in result['bullets']))

    def test_fitting_english_prose_is_repaired_for_a_chinese_task(self):
        fitting = {**self.base, 'bullets': ['Both balance timeliness and fairness']}
        result, calls = self.generate([fitting, {'title': '核心结论', 'bullets': ['两者兼顾及时性与公平性']}])
        self.assertEqual(len(calls), 2)
        self.assertEqual(result['bullets'], ['两者兼顾及时性与公平性'])
        self.assertEqual(result['title'], '核心结论')

    def test_chinese_language_check_remains_bounded(self):
        fitting = {**self.base, 'bullets': ['Both balance timeliness and fairness']}
        with self.assertRaisesRegex(LLMStructuredOutputError, '中文'):
            self.generate([fitting], repairs=0)

    def test_length_repair_cannot_drop_an_original_conclusion(self):
        incomplete = {'bullets': self.fixed['bullets'][:3]}
        result, calls = self.generate([self.base, incomplete, {'bullets': self.fixed['bullets']}], repairs=2)
        self.assertEqual(len(calls), 3)
        self.assertIn('保留原有 4 条', calls[-1])
        self.assertEqual(result['bullets'], self.fixed['bullets'])
        self.assertIn('公平性', result['bullets'][-1])

    def test_explicit_english_request_keeps_english_text(self):
        fitting = {**self.base, 'bullets': ['Both balance timeliness and fairness']}
        result, calls = self.generate([fitting], language='en-US', repairs=0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result['bullets'], fitting['bullets'])

    def test_terms_signals_code_and_chinese_explanations_are_not_false_positives(self):
        cases = [['LRU / Round Robin'], ['AWVALID AWREADY ARVALID ARREADY WLAST RLAST'],
                 ['Master A -> Switch -> Slave B'], ['`read a value from the address bus`'],
                 ['LRU按优先级分组，采用两级仲裁']]
        for bullets in cases:
            with self.subTest(bullets=bullets):
                result, calls = self.generate([{**self.base, 'bullets': bullets}], repairs=0)
                self.assertEqual(len(calls), 1)
                self.assertEqual(result['bullets'], bullets)


if __name__ == '__main__':
    unittest.main()
