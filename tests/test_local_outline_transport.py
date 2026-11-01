import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMConnectionError
from authoring.planning import Planner
from authoring.outline_repair import _request_pages


class LocalOutlineTransportTests(unittest.TestCase):
    def setUp(self):
        self.unit = {'id': 'unit_29', 'title': '工程测量', 'objective': '确认测量条件',
                     'facts': ['报告需要注明方向与时间窗口'], 'source_refs': ['source1']}
        self.sources = [{'id': 'source1', 'text': self.unit['facts'][0]}]
        self.response = json.dumps({'slides': [{'title': '工程测量',
            'content_points': self.unit['facts'], 'source_refs': ['source1']}]})

    def request(self, planner):
        return _request_pages(planner, units=[self.unit], sources=self.sources,
                              template={}, options={'language': 'zh-CN'})

    def test_connection_failure_retries_only_current_group_with_profile_timeout(self):
        original = LLMConfig(model='test', timeout=600, retries=2, repair_retries=2, max_tokens=16384)
        planner = Planner(LLMClient(original), visuals='off')
        calls = []
        def complete(client, system, prompt):
            calls.append((client.config, prompt))
            if len(calls) == 1:
                raise LLMConnectionError('无法连接大模型接口或请求超时')
            return self.response
        with patch.object(LLMClient, 'complete', complete):
            pages = self.request(planner)
        self.assertEqual(len(calls), 2)
        self.assertEqual([c.timeout for c, _ in calls], [90, 600])
        self.assertTrue(all(c.max_tokens == 2048 and c.retries == 0 for c, _ in calls))
        self.assertEqual(calls[0][1], calls[1][1])
        self.assertEqual(pages[0]['learning_unit_ids'], ['unit_29'])
        self.assertEqual(planner.client.config, original)

    def test_retry_is_bounded_and_propagates_second_transport_failure(self):
        planner = Planner(LLMClient(LLMConfig(model='test', retries=2)), visuals='off')
        with patch('authoring.outline_repair.time.sleep'), \
                patch.object(LLMClient, 'complete', side_effect=LLMConnectionError('响应超时')) as complete:
            with self.assertRaises(LLMConnectionError):
                self.request(planner)
        self.assertEqual(complete.call_count, 3)

    def test_two_transient_failures_use_configured_retry_budget_and_preserve_request(self):
        planner = Planner(LLMClient(LLMConfig(model='test', timeout=600, retries=2)), visuals='off')
        calls = []
        def complete(client, system, prompt):
            calls.append((client.config, prompt))
            if len(calls) < 3:
                raise LLMConnectionError('暂时无法连接')
            return self.response
        with patch('authoring.outline_repair.time.sleep') as sleep, patch.object(LLMClient, 'complete', complete):
            pages = self.request(planner)
        self.assertEqual([config.timeout for config, _ in calls], [90, 600, 600])
        self.assertEqual(len({prompt for _, prompt in calls}), 1)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])
        self.assertEqual(pages[0]['learning_unit_ids'], ['unit_29'])

    def test_explicit_zero_retries_is_respected(self):
        planner = Planner(LLMClient(LLMConfig(model='test', retries=0)), visuals='off')
        with patch.object(LLMClient, 'complete', side_effect=LLMConnectionError('响应超时')) as complete:
            with self.assertRaises(LLMConnectionError):
                self.request(planner)
        self.assertEqual(complete.call_count, 1)

    def test_shorter_configured_timeout_is_never_expanded(self):
        planner = Planner(LLMClient(LLMConfig(model='test', timeout=20, retries=1)), visuals='off')
        configs = []
        def complete(client, system, prompt):
            configs.append(client.config)
            if len(configs) == 1:
                raise LLMConnectionError('暂时无法连接')
            return self.response
        with patch.object(LLMClient, 'complete', complete):
            self.request(planner)
        self.assertEqual([c.timeout for c in configs], [20, 20])


if __name__ == '__main__':
    unittest.main()
