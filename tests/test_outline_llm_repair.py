"""Outline recovery hooks preserve the existing bounded LLM repair contract."""
import json
import unittest
from unittest.mock import Mock, patch

from authoring import llm


class OutlineLLMRepairTests(unittest.TestCase):
    def client(self, **settings):
        return llm.LLMClient(llm.LLMConfig(model='local-contract', **settings))

    def test_full_json_repair_uses_custom_prompt_and_original_response(self):
        builder = Mock(return_value='专用大纲修复提示词')
        with patch.object(llm.LLMClient, 'complete', side_effect=['broken JSON', '{"title":"修复"}']) as complete:
            result = self.client().generate_json('system', '原始大纲要求', repair_prompt=builder)
        self.assertEqual(result, {'title': '修复'})
        builder.assert_called_once_with(original_prompt='原始大纲要求', content='broken JSON',
            errors=['返回内容不是完整 JSON 对象（不要附带解释、Markdown 或截断 JSON）'])
        self.assertEqual(complete.call_args_list[1].args, ('system', '专用大纲修复提示词'))

    def test_hook_receives_current_content_and_independent_error_snapshots(self):
        calls = []
        def builder(**feedback):
            calls.append(feedback)
            return '恢复大纲'
        def validate(value):
            if value.get('problem'):
                raise ValueError(value['problem'])
            return value
        with patch.object(llm.LLMClient, 'complete', side_effect=[
                '{"problem":"缺少标题"}', '{"problem":"缺少页面"}', '{"title":"完整"}']):
            result = self.client().generate_json('system', '最初要求', validate, repair_prompt=builder)
        self.assertEqual(result, {'title': '完整'})
        self.assertEqual(calls[0]['errors'], ['缺少标题'])
        self.assertEqual(calls[1], {'original_prompt': '最初要求', 'content': '{"problem":"缺少页面"}',
                                  'errors': ['缺少标题', '缺少页面']})

    def test_custom_prompt_does_not_replace_local_patch_repair(self):
        builder = Mock(side_effect=AssertionError('local repair must keep its existing prompt'))
        def validate(value):
            if value['title'] == '过长标题':
                raise llm.StructuredOutputError('title 超限', ('title',), repair_context='紧凑页面上下文')
            return value
        with patch.object(llm.LLMClient, 'complete', side_effect=[
                '{"title":"过长标题","facts":["保留"]}', '{"title":"短","facts":[]}']) as complete:
            result = self.client().generate_json('system', '整份原始要求', validate, repair_prompt=builder)
        self.assertEqual(result, {'title': '短', 'facts': ['保留']})
        builder.assert_not_called()
        self.assertIn('紧凑页面上下文', complete.call_args_list[1].args[1])
        self.assertIn('只返回这些字段的 JSON 补丁', complete.call_args_list[1].args[1])

    def test_return_to_full_repair_passes_merged_content_to_hook(self):
        builder = Mock(return_value='完整修复')
        def validate(value):
            if value['title'] == '过长标题':
                raise llm.StructuredOutputError('title 超限', ('title',))
            if value['layout'] == 'bad':
                raise ValueError('布局错误')
            return value
        with patch.object(llm.LLMClient, 'complete', side_effect=[
                '{"title":"过长标题","layout":"bad","facts":["保留"]}', '{"title":"短"}',
                '{"title":"短","layout":"good","facts":["保留"]}']):
            self.client().generate_json('system', '整份原始要求', validate, repair_prompt=builder)
        builder.assert_called_once()
        self.assertEqual(json.loads(builder.call_args.kwargs['content']),
                         {'title': '短', 'layout': 'bad', 'facts': ['保留']})
        self.assertEqual(builder.call_args.kwargs['errors'], ['title 超限', '布局错误'])
        self.assertEqual(builder.call_args.kwargs['original_prompt'], '整份原始要求')

    def test_exhaustion_preserves_last_response_and_all_validation_errors(self):
        def validate(value):
            raise ValueError(value['problem'])
        with patch.object(llm.LLMClient, 'complete', side_effect=[
                '{"problem":"缺少标题"}', '{"problem":"缺少页面"}']):
            with self.assertRaises(llm.LLMError) as raised:
                self.client(repair_retries=1).generate_json('system', 'prompt', validate)
        failure = raised.exception
        self.assertIsInstance(failure, llm.LLMStructuredOutputError)
        self.assertEqual(failure.content, '{"problem":"缺少页面"}')
        self.assertEqual(failure.errors, ['缺少标题', '缺少页面'])
        self.assertEqual(str(failure), '大模型结构化输出校验失败（已修复 1 次）：缺少页面')

    def test_zero_retries_still_exposes_initial_validation_failure(self):
        with patch.object(llm.LLMClient, 'complete', return_value='invalid-private-response'):
            with self.assertRaises(llm.LLMError) as raised:
                self.client(repair_retries=0).generate_json('system', 'prompt')
        self.assertIsInstance(raised.exception, llm.LLMStructuredOutputError)
        self.assertEqual(raised.exception.content, 'invalid-private-response')
        self.assertEqual(len(raised.exception.errors), 1)
        self.assertNotIn('invalid-private-response', str(raised.exception))
        self.assertNotIn('invalid-private-response', repr(raised.exception))

    def test_local_repair_exhaustion_exposes_merged_page(self):
        def validate(value):
            raise llm.StructuredOutputError('title 仍然超限', ('title',))
        with patch.object(llm.LLMClient, 'complete', side_effect=[
                '{"title":"太长","facts":["保留"]}', '{"title":"还是长","facts":[]}']):
            with self.assertRaises(llm.LLMError) as raised:
                self.client(repair_retries=1).generate_json('system', 'prompt', validate)
        self.assertIsInstance(raised.exception, llm.LLMStructuredOutputError)
        self.assertEqual(json.loads(raised.exception.content), {'title': '还是长', 'facts': ['保留']})
        self.assertEqual(raised.exception.errors, ['title 仍然超限'])

    def test_missing_patch_field_exhaustion_preserves_last_valid_base(self):
        def validate(value):
            raise llm.StructuredOutputError('title 超限', ('title',))
        with patch.object(llm.LLMClient, 'complete', side_effect=[
                '{"title":"太长","facts":["保留"]}', '{"facts":[]}']):
            with self.assertRaises(llm.LLMError) as raised:
                self.client(repair_retries=1).generate_json('system', 'prompt', validate)
        self.assertIsInstance(raised.exception, llm.LLMStructuredOutputError)
        self.assertEqual(json.loads(raised.exception.content), {'title': '太长', 'facts': ['保留']})
        self.assertIn('局部修复 JSON 补丁缺少字段 title', raised.exception.errors[-1])

    def test_truncation_exhaustion_exposes_latest_partial_response(self):
        calls = []
        def complete(client, system, prompt):
            calls.append((client.config.max_tokens, prompt))
            raise llm.LLMOutputTruncated('{"attempt":' + str(len(calls)))
        client = self.client(max_tokens=8192)
        with patch.object(llm.LLMClient, 'complete', complete):
            with self.assertRaises(llm.LLMError) as raised:
                client.generate_json('system', '原始要求')
        self.assertIsInstance(raised.exception, llm.LLMStructuredOutputError)
        self.assertEqual(raised.exception.content, '{"attempt":3')
        self.assertTrue(raised.exception.errors)
        self.assertEqual(str(raised.exception), '大模型输出仍被 token 上限截断（已自动重试 2 次，本次上限 32768）；请增大 max_tokens 或降低推理强度')
        self.assertEqual(calls, [(8192, '原始要求'), (16384, '原始要求'), (32768, '原始要求')])
        self.assertEqual(client.config.max_tokens, 8192)

    def test_truncation_recovery_keeps_original_prompt_without_custom_repair(self):
        builder = Mock(side_effect=AssertionError('truncation has its own recovery path'))
        with patch.object(llm.LLMClient, 'complete', side_effect=[
                llm.LLMOutputTruncated('{"title":'), '{"title":"完整"}']) as complete:
            result = self.client().generate_json('system', '原始要求', repair_prompt=builder)
        self.assertEqual(result, {'title': '完整'})
        self.assertEqual([call.args for call in complete.call_args_list], [('system', '原始要求')] * 2)
        builder.assert_not_called()

    def test_explicit_recovery_limit_stops_truncation_at_small_request_ceiling(self):
        budgets = []
        def complete(client, system, prompt):
            budgets.append(client.config.max_tokens)
            raise llm.LLMOutputTruncated('{"title":')
        client = self.client(max_tokens=2048)
        with patch.object(llm.LLMClient, 'complete', complete):
            with self.assertRaises(llm.LLMStructuredOutputError) as raised:
                client.generate_json('system', 'prompt', max_recovery_tokens=4096)
        self.assertEqual(budgets, [2048, 4096])
        self.assertIn('本次上限 4096', str(raised.exception))
        self.assertEqual(client.config.max_tokens, 2048)

    def test_recovery_limit_equal_to_initial_budget_disables_token_expansion(self):
        with patch.object(llm.LLMClient, 'complete', side_effect=llm.LLMOutputTruncated('{')) as complete:
            with self.assertRaises(llm.LLMStructuredOutputError):
                self.client(max_tokens=2048).generate_json('system', 'prompt', max_recovery_tokens=2048)
        self.assertEqual(complete.call_count, 1)

    def test_recovery_limit_survives_local_and_full_repair_transitions(self):
        budgets = []
        replies = iter([
            '{"title":"过长","layout":"bad"}', llm.LLMOutputTruncated('{'),
            '{"title":"短"}', llm.LLMOutputTruncated('{'), llm.LLMOutputTruncated('{'),
        ])
        def complete(client, system, prompt):
            budgets.append(client.config.max_tokens)
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply
        def validate(value):
            if value['title'] == '过长':
                raise llm.StructuredOutputError('title 超限', ('title',))
            raise ValueError('布局错误')
        with patch.object(llm.LLMClient, 'complete', complete):
            with self.assertRaises(llm.LLMStructuredOutputError):
                self.client(max_tokens=2048).generate_json(
                    'system', 'prompt', validate, max_recovery_tokens=4096)
        self.assertEqual(budgets, [2048, 2048, 4096, 2048, 4096])

    def test_recovery_limit_bounds_repeated_local_patch_truncation(self):
        budgets = []
        def complete(client, system, prompt):
            budgets.append(client.config.max_tokens)
            if len(budgets) == 1:
                return '{"title":"过长"}'
            raise llm.LLMOutputTruncated('{')
        def validate(value):
            raise llm.StructuredOutputError('title 超限', ('title',))
        with patch.object(llm.LLMClient, 'complete', complete):
            with self.assertRaises(llm.LLMStructuredOutputError):
                self.client(max_tokens=2048).generate_json(
                    'system', 'prompt', validate, max_recovery_tokens=4096)
        self.assertEqual(budgets, [2048, 2048, 4096])

    def test_invalid_recovery_limit_is_rejected_before_model_request(self):
        for limit in (0, 1024, 4096.0, '4096', True):
            with self.subTest(limit=limit), patch.object(llm.LLMClient, 'complete') as complete:
                with self.assertRaisesRegex(llm.LLMError, 'max_recovery_tokens.*整数.*max_tokens'):
                    self.client(max_tokens=2048).generate_json(
                        'system', 'prompt', max_recovery_tokens=limit)
                complete.assert_not_called()

    def test_service_failures_remain_service_errors_even_during_repair(self):
        for replies in ([llm.LLMError('大模型接口返回 HTTP 401：请检查 API Key')],
                        ['broken JSON', llm.LLMError('无法连接大模型接口或请求超时，请检查网络、地址和超时配置')]):
            with self.subTest(replies=replies), patch.object(llm.LLMClient, 'complete', side_effect=replies):
                with self.assertRaises(llm.LLMError) as raised:
                    self.client().generate_json('system', 'prompt')
            self.assertIs(raised.exception, replies[-1])
            self.assertIs(type(raised.exception), llm.LLMError)


if __name__ == '__main__':
    unittest.main()
