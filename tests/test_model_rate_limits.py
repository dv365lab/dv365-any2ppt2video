import io
import json
import unittest
from email.utils import formatdate
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError

from authoring.llm import (LLMClient, LLMConfig, LLMRateLimitError, LLMQuotaError, LLMConnectionError,
                          StructuredOutputError)
from authoring.planning import Planner
from authoring.outline_repair import _request_pages


class ModelRateLimitTests(unittest.TestCase):
    def http_error(self, code='rate_limit_exceeded', delay=None):
        headers = Message()
        if delay is not None:
            headers['Retry-After'] = str(delay)
        body = json.dumps({'error': {'code': code, 'message': 'private-test-key must not leak'}}).encode()
        return HTTPError('http://localhost/v1', 429, 'limited', headers, io.BytesIO(body))

    def planner(self, retries=2):
        return Planner(LLMClient(LLMConfig(model='test', retries=retries, timeout=600)), visuals='off')

    def pages(self, planner):
        return _request_pages(planner, units=[{'id': 'unit_19', 'title': '协议边界',
            'objective': '理解分层', 'facts': ['TLP 与 DLLP 的职责不同'], 'source_refs': ['source1']}],
            sources=[{'id': 'source1', 'text': 'TLP 与 DLLP 的职责不同'}], template={}, options={})

    def response(self):
        return json.dumps({'slides': [{'title': '协议边界',
            'content_points': ['TLP 与 DLLP 的职责不同'], 'source_refs': ['source1']}]})

    def test_zero_retry_client_preserves_rate_limit_cooldown(self):
        client = LLMClient(LLMConfig(model='test', retries=0))
        with patch('authoring.llm.request.urlopen', side_effect=self.http_error(delay=45)):
            with self.assertRaises(LLMRateLimitError) as raised:
                client.complete('system', 'prompt')
        self.assertEqual(raised.exception.retry_after, 45)
        self.assertNotIn('private-test-key', str(raised.exception))

    def test_explicit_quota_exhaustion_does_not_sleep_or_retry(self):
        client = LLMClient(LLMConfig(model='test', retries=2))
        with patch('authoring.llm.request.urlopen', side_effect=self.http_error('insufficient_quota')) as request, \
                patch('authoring.llm.time.sleep') as sleep:
            with self.assertRaises(LLMQuotaError) as raised:
                client.complete('system', 'prompt')
        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()
        self.assertIn('额度', str(raised.exception))
        self.assertNotIn('private-test-key', str(raised.exception))

    def test_generic_quota_code_is_not_assumed_to_be_exhausted_credit(self):
        client = LLMClient(LLMConfig(model='test', retries=0))
        with patch('authoring.llm.request.urlopen', side_effect=self.http_error('quota_exceeded')):
            with self.assertRaises(LLMRateLimitError):
                client.complete('system', 'prompt')

    def test_retry_after_http_date_is_preserved(self):
        client = LLMClient(LLMConfig(model='test', retries=0))
        failure = self.http_error(delay=formatdate(1700000045, usegmt=True))
        with patch('authoring.llm.request.urlopen', side_effect=failure), \
                patch('authoring.llm.time.time', return_value=1700000000):
            with self.assertRaises(LLMRateLimitError) as raised:
                client.complete('system', 'prompt')
        self.assertEqual(raised.exception.retry_after, 45)

    def test_local_explicit_quota_exhaustion_never_retries(self):
        with patch.object(LLMClient, 'complete', side_effect=LLMQuotaError('额度不足')) as complete, \
                patch('authoring.llm.time.sleep') as sleep:
            with self.assertRaises(LLMQuotaError):
                self.pages(self.planner())
        self.assertEqual(complete.call_count, 1)
        sleep.assert_not_called()

    def test_local_group_honors_cooldown_without_full_outline_or_json_repair(self):
        planner = self.planner()
        calls = []
        def complete(client, system, prompt):
            calls.append((client.config, prompt))
            if len(calls) == 1:
                raise LLMRateLimitError(retry_after=45)
            return self.response()
        with patch.object(LLMClient, 'complete', complete), patch('authoring.llm.time.sleep') as sleep:
            result = self.pages(planner)
        sleep.assert_called_once_with(45)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1], calls[1][1])
        self.assertTrue(all(config.max_tokens == 2048 and config.retries == 0 for config, _ in calls))
        self.assertEqual(result[0]['learning_unit_ids'], ['unit_19'])

    def test_local_rate_retry_budget_is_bounded(self):
        with patch.object(LLMClient, 'complete', side_effect=LLMRateLimitError()) as complete, \
                patch('authoring.llm.time.sleep') as sleep:
            with self.assertRaises(LLMRateLimitError):
                self.pages(self.planner(retries=2))
        self.assertEqual(complete.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [30, 60])

    def test_mixed_connection_and_rate_errors_share_the_profile_retry_budget(self):
        with patch.object(LLMClient, 'complete', side_effect=[LLMConnectionError('超时'),
                LLMRateLimitError(), LLMRateLimitError(), self.response()]) as complete, \
                patch('authoring.llm.time.sleep'):
            with self.assertRaises(LLMRateLimitError):
                self.pages(self.planner(retries=2))
        self.assertEqual(complete.call_count, 3)

    def test_user_zero_retry_setting_is_respected(self):
        with patch.object(LLMClient, 'complete', side_effect=LLMRateLimitError()) as complete, \
                patch('authoring.llm.time.sleep') as sleep:
            with self.assertRaises(LLMRateLimitError):
                self.pages(self.planner(retries=0))
        self.assertEqual(complete.call_count, 1)
        sleep.assert_not_called()

    def test_field_patch_can_wait_for_429_even_when_its_inner_client_has_zero_retries(self):
        configs = []
        def validate(value):
            if value['title'] == '过长':
                raise StructuredOutputError('title 超限', ('title',))
            return value
        def complete(client, system, prompt):
            configs.append(client.config)
            if len(configs) == 1:
                return '{"title":"过长","facts":["保留"]}'
            if len(configs) == 2:
                raise LLMRateLimitError(retry_after=12)
            return '{"title":"短"}'
        with patch.object(LLMClient, 'complete', complete), patch('authoring.llm.time.sleep') as sleep:
            result = self.planner().client.generate_json('system', 'task', validate)
        sleep.assert_called_once_with(12)
        self.assertEqual(result, {'title': '短', 'facts': ['保留']})
        self.assertEqual([config.retries for config in configs], [2, 0, 0])

    def test_long_cooldown_reports_progress_in_short_sleep_chunks(self):
        messages = []
        client = LLMClient(LLMConfig(model='test', timeout=600), progress=messages.append)
        with patch('authoring.llm.time.sleep') as sleep:
            client.wait_for_rate_limit(LLMRateLimitError(retry_after=75), 0)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [30, 30, 15])
        self.assertTrue(any('45' in message for message in messages))


if __name__ == '__main__':
    unittest.main()
