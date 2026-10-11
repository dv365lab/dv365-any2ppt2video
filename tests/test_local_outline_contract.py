"""Partial outline generation must have one unambiguous, locally owned contract."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMError
from authoring.planning import Planner
from authoring.outline_repair import _request_pages


class LocalOutlineContractTests(unittest.TestCase):
    def setUp(self):
        self.unit = {'id': 'unit_11', 'title': '单向带宽公式', 'objective': '理解公式的参数与条件',
                     'facts': ['B = R × Lane数 × 编码效率 ÷ 8'], 'source_refs': ['doc:s0001']}
        self.sources = [{'id': 'doc:s0001', 'text': self.unit['facts'][0], 'locator': '公式段落'}]
        self.options = {'topic': 'PCIe', 'language': 'zh-CN', 'audience': '工程师', 'requirements': ''}
        self.template = {'available_layouts': ['cover', 'content', 'closing']}
        self.planner = Planner(LLMClient(LLMConfig(model='test', retries=0, repair_retries=0)), visuals='off')
        self.response = {'slides': [{'title': self.unit['title'], 'content_points': self.unit['facts'],
                                    'layout': 'content', 'source_refs': ['doc:s0001']}]}

    def request(self, response=None, units=None, **kwargs):
        response = self.response if response is None else response
        with patch.object(LLMClient, 'complete', return_value=json.dumps(response, ensure_ascii=False)) as complete:
            pages = _request_pages(self.planner, units=units or [self.unit], sources=self.sources,
                template=self.template, options=self.options, **kwargs)
        return pages, complete

    def test_single_unit_metadata_is_owned_by_request_not_guessed_by_model(self):
        original = copy.deepcopy(self.response)
        pages, complete = self.request()
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(pages[0]['index'], 1)
        self.assertEqual(pages[0]['slide_type'], 'content')
        self.assertEqual(pages[0]['learning_unit_ids'], ['unit_11'])
        self.assertEqual(pages[0]['content_points'], self.unit['facts'])
        self.assertEqual(self.response, original)

    def test_model_role_and_page_number_cannot_change_local_request_role(self):
        value = copy.deepcopy(self.response)
        value['slides'][0].update(index=73, slide_type='conclusion', layout='closing')
        pages, complete = self.request(value)
        self.assertEqual(complete.call_count, 1)
        self.assertEqual((pages[0]['index'], pages[0]['slide_type'], pages[0]['layout']), (1, 'content', 'content'))
        self.assertEqual(pages[0]['content_points'], self.unit['facts'])

    def test_local_prompt_does_not_embed_deck_rules_or_cover_example(self):
        value = copy.deepcopy(self.response)
        value['slides'][0].update(index=1, slide_type='content', learning_unit_ids=['unit_11'])
        _, complete = self.request(value)
        prompt = complete.call_args.args[1]
        self.assertNotIn('请根据资料生成 PPT 大纲', prompt)
        self.assertNotIn('总页数按内容自动决定', prompt)
        self.assertNotIn('"slide_type":"title"', prompt)
        self.assertNotIn('"layout":"cover"', prompt)
        example, _ = json.JSONDecoder().raw_decode(prompt.split('本组返回示例：', 1)[1].lstrip())
        self.assertEqual(example['slides'][0]['learning_unit_ids'], ['unit_11'])
        self.assertEqual(example['slides'][0]['source_refs'], ['doc:s0001'])

    def test_unknown_ids_and_sources_still_fail_without_rebinding(self):
        for field, value in [('learning_unit_ids', ['other']),
                             ('source_refs', ['unknown'])]:
            with self.subTest(field=field, value=value):
                candidate = copy.deepcopy(self.response)
                candidate['slides'][0][field] = value
                with patch.object(LLMClient, 'complete', return_value=json.dumps(candidate)):
                    with self.assertRaises(LLMError):
                        _request_pages(self.planner, units=[self.unit], sources=self.sources,
                            template=self.template, options=self.options)

    def test_unambiguous_single_unit_binding_forms_use_the_requested_id(self):
        for binding in (None, [], 'unit_11', ['unit_11', 'unit_11']):
            with self.subTest(binding=binding):
                candidate = copy.deepcopy(self.response)
                candidate['slides'][0]['learning_unit_ids'] = binding
                pages, complete = self.request(candidate)
                self.assertEqual(complete.call_count, 1)
                self.assertEqual(pages[0]['learning_unit_ids'], ['unit_11'])

    def test_multi_unit_request_never_guesses_an_omitted_binding(self):
        second = {**self.unit, 'id': 'unit_12', 'title': '编码效率'}
        with patch.object(LLMClient, 'complete', return_value=json.dumps(self.response)):
            with self.assertRaisesRegex(LLMError, 'learning_unit_ids'):
                _request_pages(self.planner, units=[self.unit, second], sources=self.sources,
                               template=self.template, options=self.options)

    def test_empty_cover_cannot_be_accepted_as_teaching_content(self):
        value = copy.deepcopy(self.response)
        value['slides'][0].update(slide_type='title', content_points=[])
        with patch.object(LLMClient, 'complete', return_value=json.dumps(value)):
            with self.assertRaisesRegex(LLMError, 'content_points'):
                _request_pages(self.planner, units=[self.unit], sources=self.sources,
                               template=self.template, options=self.options)

    def test_recovery_keeps_partial_contract_and_usable_example(self):
        good = copy.deepcopy(self.response)
        with patch.object(LLMClient, 'complete', side_effect=['bad json', json.dumps(good)]) as complete:
            pages = _request_pages(self.planner, units=[self.unit], sources=self.sources,
                                   template=self.template, options=self.options)
        recovery = complete.call_args_list[1].args[1]
        self.assertNotIn('大纲生成返回完整大纲', recovery)
        self.assertNotIn('首尾页保持精简', recovery)
        self.assertIn('仅返回本组', recovery)
        self.assertEqual(pages[0]['learning_unit_ids'], ['unit_11'])

    def test_rejected_response_is_saved_with_request_ids_and_actual_field(self):
        value = copy.deepcopy(self.response)
        value['slides'][0]['learning_unit_ids'] = ['wrong']
        with tempfile.TemporaryDirectory() as directory:
            self.planner.rejected_dir = Path(directory)
            with patch.object(LLMClient, 'complete', return_value=json.dumps(value)):
                with self.assertRaises(LLMError):
                    _request_pages(self.planner, units=[self.unit], sources=self.sources,
                                   template=self.template, options=self.options)
            records = list(Path(directory).glob('outline-local-*.json'))
            self.assertTrue(records)
            record = next(record for path in records
                          if 'candidate' in (record := json.loads(path.read_text('utf-8'))))
            self.assertEqual(record['allowed_unit_ids'], ['unit_11'])
            self.assertEqual(record['candidate'], value)
            self.assertIn('wrong', record['error'])


if __name__ == '__main__':
    unittest.main()
