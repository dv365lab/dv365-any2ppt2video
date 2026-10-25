"""Internal source IDs are provenance, not part of slide display text."""
import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, StructuredOutputError
from authoring.planning import Planner, validate_slide_content


class DisplaySourceCitationTests(unittest.TestCase):
    def setUp(self):
        self.ref = 'src_9257b9f7d8e9d8b2:s0001'
        self.page = {'index': 8, 'title': '单 Switch 内部的锁死保护',
                     'content_points': ['单Switch保护逻辑与跨Switch循环依赖的边界'],
                     'layout': 'content', 'slide_type': 'content',
                     'visual_kind': 'architecture', 'source_refs': [self.ref]}
        self.bullets = ['单 Switch 内部有锁死保护逻辑', '复杂设计下循环依赖可能跨 Switch 发生']
        self.candidate = {**self.page, 'subtitle': '', 'columns': [],
            'bullets': [text + f'（{self.ref}）' for text in self.bullets],
            'visual': {'kind': 'architecture', 'title': '单Switch保护边界',
                'caption': '单Switch保护不能代替跨Switch循环依赖检查', 'source_refs': [self.ref],
                'nodes': [{'id': 'switch', 'label': 'Switch', 'detail': ''},
                          {'id': 'protection', 'label': '保护逻辑', 'detail': ''}],
                'edges': [{'from': 'switch', 'to': 'protection', 'label': '保护检测'}]}}
        self.template = {'limits': {'title_chars': 22}}

    def validate(self, candidate):
        return validate_slide_content(candidate, {self.ref}, self.page, template=self.template)

    def test_actual_failure_passes_without_requesting_model_repairs(self):
        original = copy.deepcopy(self.candidate)
        client = LLMClient(LLMConfig(model='citation-regression', repair_retries=0))
        with patch.object(LLMClient, 'complete', return_value=json.dumps(self.candidate)) as complete:
            result = Planner(client).generate_slide_content(
                {'title': 'AXI Cyclic Dependency', 'slides': [self.page]}, self.page,
                [{'id': self.ref, 'text': '。'.join(self.bullets)}], template=self.template)
        complete.assert_called_once()
        self.assertEqual(result['bullets'], self.bullets)
        self.assertEqual(result['source_refs'], [self.ref])
        self.assertEqual(result['visual'], original['visual'])
        self.assertEqual(self.candidate, original)

    def test_all_visible_fields_remove_only_declared_provenance(self):
        candidate = copy.deepcopy(self.candidate)
        candidate['title'] = '保护边界' + f'[{self.ref}]'
        candidate['subtitle'] = '适用条件' + f'【{self.ref}】'
        candidate['visual']['caption'] = '条件、方向与2.000 ns保持原样' + f'({self.ref})'
        candidate['visual']['nodes'][0]['label'] += f'（{self.ref}）'
        candidate['visual']['nodes'][0]['detail'] = '不能跨网络保证' + f'[{self.ref}]'
        candidate['visual']['edges'][0]['label'] += f'({self.ref})'
        result = self.validate(candidate)
        self.assertEqual(result['title'], '保护边界')
        self.assertEqual(result['subtitle'], '适用条件')
        self.assertEqual(result['visual']['caption'], '条件、方向与2.000 ns保持原样')
        self.assertEqual(result['visual']['nodes'][0]['label'], 'Switch')
        self.assertEqual(result['visual']['nodes'][0]['detail'], '不能跨网络保证')
        self.assertEqual(result['visual']['edges'][0]['label'], '保护检测')
        self.assertEqual(result['visual']['source_refs'], [self.ref])
        self.assertEqual(result['visual']['nodes'][0]['id'], 'switch')

    def test_technical_parentheses_undeclared_ids_and_literals_are_unchanged(self):
        for text in ('ID=2 bits（S0）', '延迟(2.000 ns)', '(unknown_source)',
                     f'`({self.ref})`', f'"({self.ref})"', f"1'b0（{self.ref}）",
                     f'读取 /tmp/({self.ref})/file', f'读取 C:/tmp/({self.ref})',
                     f'下载 https://example.com/({self.ref})', f'读取 file.txt({self.ref})'):
            with self.subTest(text=text):
                candidate = {**self.candidate, 'bullets': [text], 'visual': {'kind': 'none', 'caption': ''}}
                result = self.validate(candidate)
                self.assertEqual(result['bullets'], [text])

    def test_id_without_a_valid_declared_reference_is_not_removed(self):
        candidate = {**self.candidate, 'source_refs': ['unknown_source']}
        with self.assertRaises(StructuredOutputError) as raised:
            self.validate(candidate)
        self.assertIn('source_refs', raised.exception.repair_paths)
        self.assertEqual(raised.exception.repair_base['bullets'], candidate['bullets'])

    def test_column_and_comparison_fields_clean_citations_without_changing_shape(self):
        marker = f'（{self.ref}）'
        candidate = {**self.candidate, 'layout': 'two_column', 'bullets': [], 'visual': {'kind': 'none', 'caption': ''},
                     'columns': [{'title': '单Switch' + marker, 'bullets': ['内部保护' + marker]},
                                 {'title': '多Switch' + marker, 'bullets': ['检查循环依赖' + marker]}]}
        checked = validate_slide_content(candidate, {self.ref}, {**self.page, 'layout': 'two_column'})
        self.assertEqual(checked['columns'], [{'title': '单Switch', 'bullets': ['内部保护']},
                                             {'title': '多Switch', 'bullets': ['检查循环依赖']}])
        candidate = {**self.candidate, 'bullets': ['比较保护边界'],
                     'visual': {'kind': 'comparison', 'title': '边界', 'caption': '', 'source_refs': [self.ref],
                                'columns': [{'title': '单Switch' + marker, 'items': ['内部保护' + marker]},
                                            {'title': '多Switch' + marker, 'items': ['检查循环依赖' + marker]}]}}
        checked = self.validate(candidate)
        self.assertEqual(checked['visual']['columns'][0], {'title': '单Switch', 'items': ['内部保护']})

    def test_normalized_text_survives_an_unrelated_title_patch(self):
        candidate = {**self.candidate, 'title': '标题超长' * 12}
        client = LLMClient(LLMConfig(model='citation-regression', repair_retries=1))
        with patch.object(LLMClient, 'complete', side_effect=[json.dumps(candidate),
                json.dumps({'title': '保护边界', 'bullets': ['不应覆盖']})]):
            result = Planner(client).generate_slide_content(
                {'title': 'AXI', 'slides': [self.page]}, self.page,
                [{'id': self.ref, 'text': '。'.join(self.bullets)}], template=self.template)
        self.assertEqual(result['title'], '保护边界')
        self.assertEqual(result['bullets'], self.bullets)


if __name__ == '__main__':
    unittest.main()
