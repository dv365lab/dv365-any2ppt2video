import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMStructuredOutputError
from authoring.planning import Planner


class EnglishContentTests(unittest.TestCase):
    def setUp(self):
        auditor = patch('authoring.english_language.EnglishLanguageAuditor')
        auditor.start()
        self.addCleanup(auditor.stop)
        self.page = {'index': 1, 'title': 'Request path', 'layout': 'content',
                     'slide_type': 'content', 'source_refs': ['source1']}
        self.sources = [{'id': 'source1', 'text': '主设备发起请求，从设备返回数据。'}]
        self.content = {**self.page, 'subtitle': '', 'columns': [],
                        'bullets': ['The master issues a request.'],
                        'visual': {'kind': 'none', 'caption': ''}}

    def client(self):
        return LLMClient(LLMConfig(model='english-contract', retries=0, repair_retries=1))

    def test_mixed_language_in_title_body_and_diagram_is_repaired(self):
        dirty = {**self.content, 'title': '请求路径', 'bullets': ['The master 发起请求.'],
            'visual': {'kind': 'architecture', 'title': 'Path', 'caption': '请求方向',
                'source_refs': ['source1'], 'nodes': [{'id': 'm', 'label': '主设备'},
                    {'id': 's', 'label': 'Slave'}], 'edges': [{'from': 'm', 'to': 's', 'label': 'Request'}]}}
        fixed_visual = {**dirty['visual'], 'caption': 'Request direction',
                        'nodes': [{'id': 'm', 'label': 'Master'}, {'id': 's', 'label': 'Slave'}]}
        replies = [dirty, {'title': 'Request path', 'bullets': self.content['bullets'], 'visual': fixed_visual}]
        with patch.object(LLMClient, 'complete', side_effect=[json.dumps(r) for r in replies]) as complete:
            result = Planner(self.client(), english_only=True).generate_slide_content(
                {'title': 'AXI', 'slides': [self.page]}, self.page, self.sources)
        self.assertEqual(result['title'], 'Request path')
        self.assertEqual(result['visual']['nodes'][0]['label'], 'Master')
        self.assertEqual(result['source_refs'], ['source1'])
        self.assertEqual(complete.call_count, 2)

    def test_english_notes_repair_chinese_and_count_words_for_detail(self):
        # 600 letters in one token must not pass a 300-word narration minimum.
        long_word = 'x' * 600
        detailed = ' '.join(['The master issues requests and the slave returns the requested data.'] * 30)
        replies = [{'notes': long_word, 'source_refs': ['source1']}, {'notes': detailed}]
        with patch.object(LLMClient, 'complete', side_effect=[json.dumps(r) for r in replies]) as complete:
            result = Planner(self.client(), english_only=True).generate_notes(
                {'title': 'AXI', 'slides': [self.page]}, self.content, self.sources)
        self.assertEqual(result, detailed)
        self.assertIn('words', complete.call_args_list[1].args[1])
        with patch.object(LLMClient, 'complete', return_value=json.dumps(
                {'notes': '主设备发起请求。' * 400, 'source_refs': ['source1']})):
            with self.assertRaises(LLMStructuredOutputError):
                Planner(self.client(), english_only=True).generate_notes(
                    {'title': 'AXI', 'slides': [self.page]}, self.content, self.sources)

    def test_original_mode_still_accepts_chinese_notes(self):
        with patch.object(LLMClient, 'complete', return_value=json.dumps(
                {'notes': '主设备发起请求。', 'source_refs': ['source1']})):
            self.assertEqual(Planner(self.client()).generate_notes(
                {'title': 'AXI', 'slides': [self.page]}, self.content, self.sources), '主设备发起请求。')

    def test_english_notes_without_repeated_reference_metadata_use_verified_page_sources(self):
        detailed = 'The master issues requests and the slave returns the requested data. ' * 30
        for index, reply in enumerate(({'notes': detailed}, {'notes': detailed, 'source_refs': None})):
            with self.subTest(index=index), patch.object(LLMClient, 'complete', return_value=json.dumps(reply)) as complete:
                client = LLMClient(LLMConfig(model='english-notes-refs', repair_retries=0))
                result = Planner(client, english_only=True).generate_notes(
                    {'title': 'AXI', 'slides': [self.page]}, self.content,
                    self.sources + [{'id': 'unrelated', 'text': 'An unrelated source.'}])
                self.assertEqual(result, detailed.strip())
                complete.assert_called_once()

    def test_english_reference_inheritance_does_not_accept_empty_or_uncited_references(self):
        detailed = 'The master issues requests and the slave returns the requested data. ' * 30
        for refs in ([], ['invented'], ['unrelated']):
            with self.subTest(refs=refs), patch.object(LLMClient, 'complete', return_value=json.dumps(
                    {'notes': detailed, 'source_refs': refs})):
                client = LLMClient(LLMConfig(model='english-notes-refs', repair_retries=0))
                with self.assertRaises(LLMStructuredOutputError):
                    Planner(client, english_only=True).generate_notes(
                        {'title': 'AXI', 'slides': [self.page]}, self.content,
                        self.sources + [{'id': 'unrelated', 'text': 'An unrelated source.'}])

    def test_original_mode_still_requires_model_reference_metadata(self):
        with patch.object(LLMClient, 'complete', return_value=json.dumps({'notes': '主设备发起请求。'})):
            client = LLMClient(LLMConfig(model='original-notes-refs', repair_retries=0))
            with self.assertRaises(LLMStructuredOutputError):
                Planner(client).generate_notes({'title': 'AXI', 'slides': [self.page]}, self.content, self.sources)


if __name__ == '__main__':
    unittest.main()
