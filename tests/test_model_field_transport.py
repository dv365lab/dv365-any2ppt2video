"""A slow field patch must retain its base page and the owning retry policy."""
import json
import unittest
from unittest.mock import patch

from authoring.llm import (LLMClient, LLMConfig, LLMConnectionError,
                          LLMRateLimitError, LLMQuotaError, StructuredOutputError)


class ModelFieldTransportTests(unittest.TestCase):
    def setUp(self):
        self.base = {'title': 'Non-Flit 与 Flit 的边界', 'source_refs': ['source1'],
                     'facts': ['一个 Flit 可含多个 TLP，一个 TLP 也可跨多个 Flit'],
                     'visual': {'caption': '过长图注' * 25, 'nodes': ['TLP', 'Flit']}}
        self.fixed = 'Non-Flit 按 TLP 保护；Flit 与 TLP 的边界可以交错'

    def validate(self, value):
        if len(value['visual']['caption']) > 80:
            raise StructuredOutputError('visual.caption 最多 80 字符', ('visual.caption',))
        return value

    def run_case(self, failures, *, retries=2, timeout=600):
        original = LLMConfig(model='test', max_tokens=16384, timeout=timeout,
                             retries=retries, repair_retries=2, enable_reasoning=True)
        client = LLMClient(original)
        calls = []
        self.calls = calls
        remaining = iter(failures)

        def complete(active, system, prompt):
            calls.append((active.config, prompt))
            if len(calls) == 1:
                return json.dumps(self.base)
            failure = next(remaining, None)
            if failure is not None:
                raise failure
            # Extra fields must never replace the already validated base page.
            return json.dumps({'title': '不应替换', 'facts': [],
                               'visual': {'caption': self.fixed, 'nodes': []}})

        with patch.object(LLMClient, 'complete', complete), patch('authoring.llm.time.sleep') as sleep:
            result = client.generate_json('system', 'original task', self.validate)
        return result, calls, original, client.config, sleep

    def test_timeout_retries_same_patch_with_profile_timeout_and_preserves_page(self):
        result, calls, original, actual, _ = self.run_case([LLMConnectionError('读取超时')])
        self.assertEqual([config.timeout for config, _ in calls], [600, 90, 600])
        self.assertEqual([config.retries for config, _ in calls], [2, 0, 0])
        self.assertEqual([config.max_tokens for config, _ in calls], [16384, 2048, 2048])
        self.assertEqual(calls[1][1], calls[2][1])
        self.assertEqual(result, {**self.base, 'visual': {**self.base['visual'], 'caption': self.fixed}})
        self.assertEqual(actual, original)
        self.assertTrue(all(config.reasoning_effort == 'low' for config, _ in calls[1:]))

    def test_second_timeout_stops_after_one_profile_timeout_retry(self):
        with self.assertRaises(LLMConnectionError):
            self.run_case([LLMConnectionError('超时'), LLMConnectionError('再次超时')])
        self.assertEqual(len(self.calls), 3)

    def test_zero_retry_profile_never_retries_local_timeout(self):
        with self.assertRaises(LLMConnectionError):
            self.run_case([LLMConnectionError('超时')], retries=0)
        self.assertEqual(len(self.calls), 2)

    def test_short_profile_timeout_is_not_expanded(self):
        _, calls, _, _, _ = self.run_case([LLMConnectionError('暂时断开')], retries=1, timeout=20)
        self.assertEqual([config.timeout for config, _ in calls], [20, 20, 20])

    def test_connection_and_rate_limit_share_local_retry_budget(self):
        _, calls, _, _, sleep = self.run_case([
            LLMConnectionError('超时'), LLMRateLimitError(retry_after=7)])
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[1][1], calls[2][1])
        self.assertEqual(calls[2][1], calls[3][1])
        self.assertEqual([config.timeout for config, _ in calls], [600, 90, 600, 600])
        self.assertIn(7, [item.args[0] for item in sleep.call_args_list])

    def test_mixed_errors_cannot_stack_more_retries_than_profile(self):
        with self.assertRaises(LLMRateLimitError):
            self.run_case([LLMConnectionError('超时'), LLMRateLimitError(), LLMRateLimitError()])
        self.assertEqual(len(self.calls), 4)

    def test_rate_limits_cannot_leave_an_extra_connection_retry(self):
        with self.assertRaises(LLMConnectionError):
            self.run_case([LLMRateLimitError(), LLMRateLimitError(), LLMConnectionError('超时')])
        self.assertEqual(len(self.calls), 4)

    def test_explicit_quota_is_not_a_connection_recovery(self):
        with self.assertRaises(LLMQuotaError):
            self.run_case([LLMQuotaError('额度不足')])
        self.assertEqual(len(self.calls), 2)

    def test_regular_requests_do_not_receive_outer_transport_retries(self):
        client = LLMClient(LLMConfig(model='test', retries=2))
        with patch.object(LLMClient, 'complete', side_effect=LLMConnectionError('常规请求已耗尽重试')) as complete:
            with self.assertRaises(LLMConnectionError):
                client.generate_json('system', 'original', self.validate)
        self.assertEqual(complete.call_count, 1)


if __name__ == '__main__':
    unittest.main()
