"""Local HTTP contract tests: no external model calls or credentials required."""
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMError, extract_json, load_landppt_config
from authoring.planning import Planner, validate_outline, validate_slide, validate_template_content, validate_slide_content


class _Endpoint(BaseHTTPRequestHandler):
    responses = []
    requests = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        code, payload = self.responses.pop(0)
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def _chat(value):
    return {"choices": [{"message": {"content": json.dumps(value, ensure_ascii=False)}, "finish_reason": "stop"}]}


def _structure():
    return {'title': '文档结构', 'type': '技术文档', 'language': 'zh-CN', 'complexity': '中等',
            'sections': [], 'key_concepts': [], 'key_data': [], 'main_conclusions': []}


class LLMContracts(unittest.TestCase):
    def test_http_400_preserves_actionable_api_error_details(self):
        _Endpoint.responses = [(400, {'error': {'type': 'invalid_request_error', 'code': 'model_not_found',
            'param': 'model', 'message': 'invalid model ID'}})]
        with self.assertRaises(LLMError) as raised:
            self.client(retries=0).complete('system', 'prompt')
        message = str(raised.exception)
        for text in ('HTTP 400', 'model_not_found', 'model', 'invalid model ID'):
            self.assertIn(text, message)

    def test_api_error_details_redact_keys_bearer_values_and_urls(self):
        _Endpoint.responses = [(400, {'error': {'code': 'unsupported_parameter', 'param': 'reasoning_effort',
            'message': 'Unsupported reasoning_effort. Authorization: Bearer private-test-key; '
                       'other key sk-proj-0123456789abcdef; details https://example.invalid/?token=private-test-key'}})]
        with self.assertRaises(LLMError) as raised:
            self.client(retries=0).complete('system', 'prompt')
        message = str(raised.exception)
        self.assertIn('unsupported_parameter', message)
        self.assertIn('reasoning_effort', message)
        for secret in ('private-test-key', 'sk-proj-0123456789abcdef', 'https://example.invalid'):
            self.assertNotIn(secret, message)

    def test_comparison_title_limits_are_repaired_with_page_title_in_one_patch(self):
        from authoring.render import validate_page_layout
        from authoring.prompts import visual_prompt_rules
        expected = {'index': 1, 'title': '编码模型', 'layout': 'content', 'slide_type': 'content',
                    'source_refs': ['source1'], 'visual_kind': 'comparison', 'content_points': ['比较两种模型']}
        columns = [{'title': 'Gen3-Gen5 Non-Flit', 'items': ['128/130编码效率']},
                   {'title': 'Gen6-Gen7 Flit模式', 'items': ['TLP区域236/256']}]
        candidate = {**expected, 'title': 'Gen3-Gen5与Gen6-Gen7编码模型不能混用',
                     'subtitle': '', 'bullets': [], 'columns': [],
                     'visual': {'kind': 'comparison', 'title': '编码对比', 'caption': '保留条件与单位',
                                'source_refs': ['source1'], 'columns': columns}}
        corrected = [{**columns[0], 'title': 'Gen3–5 Non-Flit'}, columns[1]]
        _Endpoint.responses = [(200, _chat(candidate)),
                               (200, _chat({'title': '编码模型不能混用', 'visual': {'columns': corrected}}))]
        result = Planner(self.client(repair_retries=1), content_validator=validate_page_layout).generate_slide_content(
            {'title': 'PCIe', 'slides': [expected]}, expected,
            [{'id': 'source1', 'text': 'Gen3–5使用128/130；Gen6–7的TLP区域236/256。'}],
            template={'limits': {'title_chars': 22}})
        self.assertEqual(len(_Endpoint.requests), 2)
        self.assertEqual(result['title'], '编码模型不能混用')
        self.assertEqual(result['visual']['columns'], corrected)
        feedback = _Endpoint.requests[1][2]['messages'][1]['content']
        self.assertIn('visual.columns', feedback)
        self.assertIn('最多 16', feedback)
        self.assertIn('"title":"≤16字"', visual_prompt_rules([], [{'id': 'source1'}]))

    def test_local_repair_uses_a_small_temporary_request_profile(self):
        from authoring.llm import StructuredOutputError
        from urllib import request
        client = self.client(max_tokens=16384, timeout=600, retries=2,
                             enable_reasoning=True, reasoning_effort='high')
        before = client.config.public_config()
        _Endpoint.responses = [(200, _chat({'title': 'x' * 25, 'facts': ['保留']})),
                               (200, _chat({'title': '短标题', 'facts': ['不可替换']}))]
        def validate(data):
            if len(data['title']) > 22:
                raise StructuredOutputError('title 最多 22 字符', ('title',))
            return data
        with patch('authoring.llm.request.urlopen', wraps=request.urlopen) as opened:
            result = client.generate_json('system', '完整原始任务', validate)
        self.assertEqual(result, {'title': '短标题', 'facts': ['保留']})
        first, repair = [entry[2] for entry in _Endpoint.requests]
        self.assertEqual(first['max_completion_tokens'], 16384)
        self.assertEqual(first['reasoning_effort'], 'high')
        self.assertLessEqual(repair['max_completion_tokens'], 4096)
        self.assertEqual(repair['reasoning_effort'], 'low')
        self.assertLessEqual(opened.call_args_list[1].kwargs['timeout'], 120)
        self.assertEqual(client.config.public_config(), before)
        self.assertEqual(client.config.retries, 2)

    def test_local_repair_service_failure_does_not_repeat_long_service_retries(self):
        from authoring.llm import StructuredOutputError
        _Endpoint.responses = [(200, _chat({'title': 'too long'}))] + [(503, {'error': 'busy'})] * 3
        def validate(data):
            raise StructuredOutputError('title 超限', ('title',))
        with patch('authoring.llm.time.sleep'), self.assertRaises(LLMError):
            self.client(retries=2, timeout=600).generate_json('system', 'prompt', validate)
        self.assertEqual(len(_Endpoint.requests), 2)

    def test_empty_response_during_local_field_repair_retries_only_that_patch(self):
        from authoring.llm import StructuredOutputError
        empty = {'choices': [{'message': {'content': None}, 'finish_reason': 'stop'}]}
        _Endpoint.responses = [(200, _chat({'title': 'title is much too long', 'facts': ['preserve this']})),
                               (200, empty), (200, _chat({'title': 'short'}))]
        client = self.client(retries=1, enable_reasoning=True, reasoning_effort='high')
        def validate(data):
            if len(data['title']) > 10:
                raise StructuredOutputError('title 超限', ('title',))
            return data
        with patch('authoring.llm.time.sleep'):
            result = client.generate_json('system', 'prompt', validate)
        self.assertEqual(result, {'title': 'short', 'facts': ['preserve this']})
        bodies = [entry[2] for entry in _Endpoint.requests]
        self.assertEqual([body['reasoning_effort'] for body in bodies], ['high', 'low', 'low'])
        self.assertEqual([body['max_completion_tokens'] for body in bodies], [8192, 2048, 2048])

    def test_local_repair_token_growth_has_a_separate_small_ceiling(self):
        from authoring.llm import StructuredOutputError
        partial = {'choices': [{'message': {'content': '{"title":'}, 'finish_reason': 'length'}]}
        _Endpoint.responses = [(200, _chat({'title': 'too long'}))] + [(200, partial)] * 3
        def validate(data):
            raise StructuredOutputError('title 超限', ('title',))
        with self.assertRaises(LLMError):
            self.client(max_tokens=16384).generate_json('system', 'prompt', validate)
        budgets = [entry[2]['max_tokens'] for entry in _Endpoint.requests]
        self.assertEqual(budgets[0], 16384)
        self.assertEqual(budgets[1:], [2048, 4096, 8192])

    def test_repeated_length_repairs_accept_lossless_chinese_spacing_at_the_limit(self):
        expected = {'index': 14, 'title': 'Flit 容量', 'content_points': ['分区及容量'],
                    'layout': 'content', 'slide_type': 'content', 'source_refs': ['source1']}
        page = {**expected, 'subtitle': '', 'columns': [],
                'bullets': ['每个 Flit 256 B：TLP 236 B、DLP 6 B、CRC 8 B、FEC 6 B',
                            'TLP 区域占比 92.1875%；Gen6 x16 容量约 118 GB/s，Gen7 x16 约 236 GB/s'],
                'visual': {'kind': 'architecture', 'title': 'Flit 分区', 'caption': '256B Flit 分区',
                           'source_refs': ['source1'],
                           'nodes': [{'id': 'flit', 'label': 'Flit'}, {'id': 'tlp', 'label': 'TLP'}],
                           'edges': [{'from': 'flit', 'to': 'tlp', 'label': '包含'}]}}
        middle = {'bullets': [page['bullets'][0], 'TLP 区域占比 92.19%，Gen6/Gen7 x16 约 118/236 GB/s']}
        final = {'bullets': ['256B Flit：TLP 236B、DLP 6B、CRC 8B、FEC 6B',
                            'TLP 占比 92.2%，Gen6/Gen7 x16 约 118/236 GB/s']}
        _Endpoint.responses = [(200, _chat(page)), (200, _chat(middle)), (200, _chat(final))]
        result = Planner(self.client()).generate_slide_content({'title': 'PCIe', 'slides': [expected]},
            expected, [{'id': 'source1', 'text': 'Flit 分区与容量说明。'}])
        self.assertLessEqual(max(map(len, result['bullets'])), 40)
        self.assertEqual(result['bullets'][1].replace(' ', ''), final['bullets'][1].replace(' ', ''))
        self.assertIn('Gen6/Gen7 x16', result['bullets'][1])
        self.assertIn('118/236 GB/s', result['bullets'][1])
        self.assertEqual(result['title'], page['title'])
        self.assertEqual(result['visual']['edges'], page['visual']['edges'])
        self.assertEqual(len(_Endpoint.requests), 3)
        self.assertIn('32 字符', _Endpoint.requests[1][2]['messages'][1]['content'])

    def test_caption_patch_preserves_all_valid_fields_even_if_model_rewrites_them(self):
        expected = {'index':1,'title':'稳定等待','layout':'content','slide_type':'content',
                    'source_refs':['source1'],'content_points':['等待期间保持稳定'],'visual_kind':'sequence'}
        page = {**expected,'subtitle':'','columns':[],'bullets':['等待期间保持稳定'],
                'visual':{'kind':'sequence','caption':'必须保持有效信息稳定。' * 10,'source_refs':['source1'],
                          'nodes':[{'id':'s','label':'发送方'},{'id':'r','label':'接收方'}],
                          'edges':[{'from':'s','to':'r','label':'有效信息'}]}}
        patch_value = {'title':'不应接受的标题改动','source_refs':['invented'],
                       'visual':{'caption':'等待期间保持有效信息稳定。','nodes':[]}}
        _Endpoint.responses = [(200,_chat(page)),(200,_chat(patch_value))]
        result = Planner(self.client(repair_retries=1)).generate_slide_content({'title':'课程','slides':[expected]},
            expected,[{'id':'source1','text':'等待期间发送方必须保持有效信息稳定，直到接收方就绪并完成握手。'}])
        self.assertEqual(result['title'],page['title'])
        self.assertEqual(result['source_refs'],page['source_refs'])
        self.assertEqual(result['visual']['edges'],page['visual']['edges'])
        self.assertEqual([n['id'] for n in result['visual']['nodes']],['s','r'])
        self.assertEqual(result['visual']['caption'],patch_value['visual']['caption'])
        self.assertEqual(len(_Endpoint.requests),2)
        self.assertIn('只返回这些字段的 JSON 补丁',_Endpoint.requests[1][2]['messages'][1]['content'])

    def test_invalid_patch_is_checked_again_before_acceptance(self):
        from authoring.llm import StructuredOutputError
        _Endpoint.responses = [(200,_chat({'title':'保留','visual':{'caption':'x'*90}})),
                               (200,_chat({'visual':{'caption':'y'*85}})),
                               (200,_chat({'visual':{'caption':'完整有效的说明'}}))]
        def validate(value):
            if len(value['visual']['caption']) > 80:
                raise StructuredOutputError('visual.caption 超限',('visual.caption',))
            return value
        result = self.client().generate_json('system','prompt',validate)
        self.assertEqual(result,{'title':'保留','visual':{'caption':'完整有效的说明'}})
        self.assertEqual(len(_Endpoint.requests),3)

    def test_later_geometry_error_returns_to_full_page_repair(self):
        from authoring.llm import StructuredOutputError
        _Endpoint.responses = [(200,_chat({'title':'保留','visual':{'caption':'长'*90,'geometry':'bad'}})),
                               (200,_chat({'visual':{'caption':'简短图注'}})),
                               (200,_chat({'title':'保留','visual':{'caption':'简短图注','geometry':'good'}}))]
        def validate(value):
            if len(value['visual']['caption']) > 80:
                raise StructuredOutputError('图注超限',('visual.caption',), repair_context='紧凑页上下文')
            if value['visual']['geometry'] == 'bad':
                raise ValueError('图示布局仍有重叠')
            return value
        result = self.client(max_tokens=16384, enable_reasoning=True, reasoning_effort='high').generate_json(
            'system', '完整原始任务', validate)
        self.assertEqual(result['visual']['geometry'],'good')
        last = _Endpoint.requests[2][2]['messages'][1]['content']
        self.assertNotIn('本轮只返回这些字段的 JSON 补丁',last)
        self.assertIn('简短图注',last)
        self.assertIn('完整原始任务', last)
        self.assertNotIn('紧凑页上下文', last)
        bodies = [item[2] for item in _Endpoint.requests]
        self.assertEqual([body['max_completion_tokens'] for body in bodies], [16384, 2048, 16384])
        self.assertEqual([body['reasoning_effort'] for body in bodies], ['high', 'low', 'high'])

    def test_self_loop_and_multiple_bullet_errors_are_repaired_in_one_request(self):
        expected = {'index': 1, 'title': '等待与握手', 'layout': 'content', 'slide_type': 'content',
                    'source_refs': ['source1'], 'content_points': ['等待期间保持稳定'], 'visual_kind': 'sequence'}
        invalid = {**expected, 'subtitle': '', 'columns': [],
                   'bullets': ['等待期间有效信息必须保持稳定。' * 5, '保持有效', '延迟接收'],
                   'visual': {'kind': 'sequence', 'caption': '等待期间保持有效信息稳定', 'source_refs': ['source1'],
                              'nodes': [{'id':'sender','label':'发送方'},{'id':'receiver','label':'接收方'}],
                              'edges': [{'from':'sender','to':'sender','label':'保持有效与数据稳定'}]}}
        repaired = json.loads(json.dumps(invalid))
        repaired['bullets'] = ['有效信息保持至握手', '延迟READY产生反压']
        repaired['visual']['edges'] = [{'from':'sender','to':'receiver','label':'提供有效信息'},
                                      {'from':'receiver','to':'sender','label':'接收就绪'}]
        _Endpoint.responses = [(200, _chat(invalid)), (200, _chat(repaired))]
        result = Planner(self.client()).generate_slide_content({'title':'握手','slides':[expected]}, expected,
            [{'id':'source1','text':'发送方提供有效信息；接收方可延迟就绪，等待期间发送方保持有效信息稳定。'}],
            template={'limits':{'max_bullets':4,'bullet_chars':50}})
        self.assertEqual(len(_Endpoint.requests), 2)
        self.assertEqual(result['visual']['caption'], invalid['visual']['caption'])
        feedback = _Endpoint.requests[1][2]['messages'][1]['content'].split('以下累计问题',1)[1]
        for detail in ('自环', '0–2', '1–40', '保持稳定'):
            self.assertIn(detail, feedback)

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Endpoint)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        _Endpoint.requests = []
        _Endpoint.responses = []

    def client(self, **kwargs):
        return LLMClient(LLMConfig.from_mapping({"base_url": self.base_url, "model": "contract-model",
                                               "api_key": "private-test-key", "retries": 0, **kwargs}, env={}))

    def test_openai_chat_protocol_and_secret_repr(self):
        _Endpoint.responses = [(200, _chat({"title": "测试"}))]
        client = self.client(base_url=self.base_url + "/v1", json_mode=True)
        self.assertEqual(client.generate_json("system", "prompt"), {"title": "测试"})
        path, headers, body = _Endpoint.requests[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(headers["authorization"], "Bearer private-test-key")
        self.assertEqual(body["messages"][0]["role"], "system")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertNotIn("private-test-key", repr(client.config))
        self.assertNotIn("private-test-key", json.dumps(client.config.public_config()))
        self.assertIn(str(self.server.server_port), client.config.public_config()["base_url"])

    def test_slow_request_reports_waiting_and_stops_heartbeat_after_return(self):
        messages=[]
        original=_Endpoint.do_POST
        def delayed(handler):
            time.sleep(.12)
            original(handler)
        _Endpoint.responses=[(200,_chat({'ok':True}))]
        client=LLMClient(self.client().config,progress=messages.append,heartbeat_interval=.02)
        with patch.object(_Endpoint,'do_POST',delayed):
            self.assertEqual(client.generate_json('system','prompt'),{'ok':True})
        self.assertTrue(any('等待' in message for message in messages))
        self.assertTrue(any('返回' in message for message in messages))
        count=len(messages)
        time.sleep(.06)
        self.assertEqual(len(messages),count)
        self.assertNotIn('private-test-key','\n'.join(messages))

    def test_json_repair_and_token_recovery_are_visible(self):
        messages=[]
        partial={'choices':[{'message':{'content':'{"ok":'},'finish_reason':'length'}]}
        _Endpoint.responses=[(200,partial),(200,_chat({})),(200,_chat({'ok':True}))]
        client=LLMClient(self.client().config,progress=messages.append)
        def validate(value):
            if not value.get('ok'):raise ValueError('missing ok')
            return value
        self.assertEqual(client.generate_json('system','prompt',validate),{'ok':True})
        self.assertEqual(client.config.max_tokens, self.client().config.max_tokens)
        self.assertTrue(any('截断' in message for message in messages))
        self.assertTrue(any('修复' in message for message in messages))

    def test_service_retry_reports_http_reason_without_response_secrets(self):
        messages = []
        _Endpoint.responses = [(503, {'detail': 'private-test-key'}), (200, _chat({'ok': True}))]
        client = LLMClient(self.client(retries=1).config, progress=messages.append)
        with patch('authoring.llm.time.sleep'):
            self.assertEqual(client.generate_json('system', 'prompt'), {'ok': True})
        self.assertTrue(any('503' in message and '重试' in message for message in messages))
        self.assertNotIn('private-test-key', '\n'.join(messages))

    def test_empty_model_response_retries_once_with_lower_reasoning_effort(self):
        messages = []
        empty = {'choices': [{'message': {'content': None}, 'finish_reason': 'stop'}]}
        _Endpoint.responses = [(200, empty), (200, _chat({'ok': True}))]
        client = LLMClient(self.client(retries=1, enable_reasoning=True, reasoning_effort='high').config,
                           progress=messages.append)
        with patch('authoring.llm.time.sleep'):
            self.assertEqual(client.generate_json('system', 'prompt'), {'ok': True})
        bodies = [entry[2] for entry in _Endpoint.requests]
        self.assertEqual([body['reasoning_effort'] for body in bodies], ['high', 'low'])
        self.assertEqual([body['max_completion_tokens'] for body in bodies], [8192, 8192])
        self.assertTrue(any('正文为空' in message and '重试' in message for message in messages))

    def test_repeated_empty_model_responses_fail_with_actionable_error(self):
        empty = {'choices': [{'message': {'content': None}, 'finish_reason': 'stop'}]}
        _Endpoint.responses = [(200, empty), (200, empty)]
        with patch('authoring.llm.time.sleep'), self.assertRaisesRegex(LLMError, '连续.*未返回正文'):
            self.client(retries=1).generate_json('system', 'prompt')
        self.assertEqual(len(_Endpoint.requests), 2)

    def test_explicit_model_refusal_is_not_retried_as_an_empty_response(self):
        refusal = {'choices': [{'message': {'content': None, 'refusal': 'not allowed'},
                                'finish_reason': 'content_filter'}]}
        _Endpoint.responses = [(200, refusal), (200, _chat({'ok': True}))]
        with self.assertRaisesRegex(LLMError, '拒绝|过滤'):
            self.client(retries=1).generate_json('system', 'prompt')
        self.assertEqual(len(_Endpoint.requests), 1)

    def test_rate_limit_retries_wait_for_cooldown(self):
        _Endpoint.responses = [(429, {'error':'rate limited'}), (200, _chat({'ok':True}))]
        with patch('authoring.llm.time.sleep') as sleep:
            self.assertEqual(self.client(retries=1).generate_json('system','prompt'), {'ok':True})
        sleep.assert_called_once_with(30)

    def test_rate_limit_retry_honors_retry_after_header(self):
        from urllib.error import HTTPError
        from urllib import request
        from email.message import Message
        headers = Message()
        headers['Retry-After'] = '45'
        failure = HTTPError(self.base_url,429,'limited',headers,None)
        original = request.urlopen
        _Endpoint.responses = [(200,_chat({'ok':True}))]
        calls = [failure]
        def opened(*args,**kwargs):
            if calls:
                raise calls.pop()
            return original(*args,**kwargs)
        with patch('authoring.llm.request.urlopen',opened), patch('authoring.llm.time.sleep') as sleep:
            self.assertEqual(self.client(retries=1).generate_json('system','prompt'),{'ok':True})
        sleep.assert_called_once_with(45)

    def test_responses_ignores_reasoning_and_uses_output_text(self):
        _Endpoint.responses = [(200, {"status": "completed", "output": [
            {"type": "reasoning", "summary": [{"text": "private reasoning"}]},
            {"type": "message", "content": [{"type": "output_text", "text": '{"ok":true}'}]}]})]
        self.assertEqual(self.client(use_responses_api=True, enable_reasoning=True).generate_json("system", "prompt"), {"ok": True})
        path, _, body = _Endpoint.requests[0]
        self.assertEqual(path, "/responses")
        self.assertEqual(body["instructions"], "system")
        self.assertIn("max_output_tokens", body)
        self.assertNotIn("temperature", body)
        self.assertEqual(body["reasoning"], {"effort": "medium"})

    def test_anthropic_protocol(self):
        _Endpoint.responses = [(200, {"content": [{"type": "thinking", "thinking": "secret"},
                                                  {"type": "text", "text": '{"ok":true}'}]})]
        self.assertEqual(self.client(provider="anthropic").generate_json("system", "prompt"), {"ok": True})
        path, headers, body = _Endpoint.requests[0]
        self.assertEqual(path, "/v1/messages")
        self.assertEqual(headers["x-api-key"], "private-test-key")
        self.assertEqual(body["system"], "system")

    def test_google_protocol(self):
        _Endpoint.responses = [(200, {"candidates": [{"content": {"parts": [
            {"thought": True, "text": "reasoning"}, {"text": '{"ok":true}'}]}, "finishReason": "STOP"}]})]
        self.assertEqual(self.client(provider="google").generate_json("system", "prompt"), {"ok": True})
        path, headers, body = _Endpoint.requests[0]
        self.assertEqual(path, "/v1beta/models/contract-model:generateContent")
        self.assertNotIn("key=", path)
        self.assertEqual(headers["x-goog-api-key"], "private-test-key")
        self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")

    def test_ollama_protocol(self):
        _Endpoint.responses = [(200, {"message": {"content": '{"ok":true}'}})]
        self.assertEqual(self.client(provider="ollama").generate_json("system", "prompt"), {"ok": True})
        path, _, body = _Endpoint.requests[0]
        self.assertEqual(path, "/api/chat")
        self.assertFalse(body["stream"])

    def test_azure_protocol(self):
        _Endpoint.responses = [(200, _chat({"ok": True}))]
        self.assertEqual(self.client(provider="azure_openai", api_version="test-version").generate_json("system", "prompt"), {"ok": True})
        path, headers, _ = _Endpoint.requests[0]
        self.assertEqual(path, "/openai/deployments/contract-model/chat/completions?api-version=test-version")
        self.assertEqual(headers["api-key"], "private-test-key")

    def test_azure_explicit_model_and_url_override_inherited_settings(self):
        config = LLMConfig.from_mapping({
            "provider": "azure_openai", "azure_openai_endpoint": "https://inherited.example",
            "azure_openai_deployment_name": "inherited-deployment",
            "base_url": "https://override.example", "model": "override-deployment",
        }, env={})
        self.assertEqual(config.base_url, "https://override.example")
        self.assertEqual(config.model, "override-deployment")
        inherited = LLMConfig.from_mapping({"provider": "azure_openai",
            "azure_openai_endpoint": "https://inherited.example", "azure_openai_deployment_name": "inherited-deployment"}, env={})
        self.assertEqual(inherited.base_url, "https://inherited.example")
        self.assertEqual(inherited.model, "inherited-deployment")

    def test_schema_retry_corrects_invalid_reply(self):
        _Endpoint.responses = [(200, _chat({"wrong": "value"})), (200, _chat({"title": "fixed"}))]
        def validate(data):
            if "title" not in data:
                raise ValueError("missing title")
        result = self.client().generate_json("system", "original prompt", validate)
        self.assertEqual(result["title"], "fixed")
        followup = _Endpoint.requests[1][2]["messages"][1]["content"]
        self.assertIn("missing title", followup)
        self.assertIn("original prompt", followup)

    def test_template_capacity_error_is_repaired_by_real_http_contract(self):
        expected = {"index": 1, "title": "复位", "content_points": ["检查"], "source_refs": ["source1"],
                    "layout": "content", "slide_type": "content"}
        outline = {"title": "复位", "slides": [expected]}
        slide = {**expected, "subtitle": "", "bullets": ["超出容量的正文" * 8], "notes": "复位需要检查总线和寄存器状态。" * 10}
        repaired = {**slide, "bullets": ["检查总线与寄存器状态"]}
        _Endpoint.responses = [(200, _chat(slide)), (200, _chat(repaired)),
                               (200, _chat({"notes": slide["notes"], "source_refs": ["source1"]}))]
        template = {"available_layouts": ["content"], "limits": {"max_bullets": 4, "bullet_chars": 20, "title_chars": 24}}
        result = Planner(self.client()).generate_slide(outline, expected,
            [{"id": "source1", "text": "复位需检查总线与寄存器状态。"}], template=template)
        self.assertEqual(result["bullets"], repaired["bullets"])
        self.assertEqual(len(_Endpoint.requests), 3)
        self.assertIn("最多 20 字符", _Endpoint.requests[1][2]["messages"][1]["content"])

    def test_page_layout_callback_failure_enters_bounded_json_repair(self):
        expected = {"index": 1, "title": "复位", "content_points": ["复位说明"], "source_refs": ["source1"],
                    "layout": "content", "slide_type": "content"}
        outline = {"title": "复位", "slides": [expected]}
        long_content = {**expected, "subtitle": "", "bullets": ["通过结构校验但实际版面放不下的文字"], "columns": []}
        short_content = {**long_content, "bullets": ["短句"]}
        _Endpoint.responses = [(200, _chat(long_content)), (200, _chat(short_content))]
        checked = []
        def validate_page(content):
            checked.append(content["bullets"][0])
            if len(content["bullets"][0]) > 4:
                raise ValueError("第 1 页正文超过实际模板容量，最多 4 字符，请缩短本页正文")
        result = Planner(self.client(), content_validator=validate_page).generate_slide_content(
            outline, expected, [{"id": "source1", "text": "复位检查。"}])
        self.assertEqual(result["bullets"], ["短句"])
        self.assertEqual(checked, [long_content["bullets"][0], "短句"])
        self.assertEqual(len(_Endpoint.requests), 2)
        repair_prompt = _Endpoint.requests[1][2]["messages"][1]["content"]
        self.assertIn("第 1 页正文超过实际模板容量，最多 4 字符，请缩短本页正文", repair_prompt)

    def test_schema_retries_are_bounded(self):
        _Endpoint.responses = [(200, _chat({}))] * 3
        def invalid(data):
            raise ValueError("missing title")
        with self.assertRaisesRegex(LLMError, "已修复 2 次"):
            self.client().generate_json("system", "prompt", invalid)
        self.assertEqual(len(_Endpoint.requests), 3)

    def test_service_error_has_no_response_body_or_credentials(self):
        _Endpoint.responses = [(401, {"error": "private-test-key echoed"})]
        with self.assertRaises(LLMError) as ctx:
            self.client().generate_json("system", "prompt")
        self.assertIn("401", str(ctx.exception))
        self.assertNotIn("private-test-key", str(ctx.exception))
        self.assertEqual(len(_Endpoint.requests), 1)

    def test_transient_error_retried(self):
        _Endpoint.responses = [(503, {}), (200, _chat({"ok": True}))]
        with patch("authoring.llm.time.sleep"):
            self.assertEqual(self.client(retries=1).generate_json("system", "prompt"), {"ok": True})
        self.assertEqual(len(_Endpoint.requests), 2)

    def test_truncated_output_fails_clearly(self):
        _Endpoint.responses = [(200, {"choices": [{"message": {"content": '{"title":'}, "finish_reason": "length"}]})] * 3
        with self.assertRaisesRegex(LLMError, "截断"):
            self.client().generate_json("system", "prompt")
        self.assertEqual(len(_Endpoint.requests), 3)

    def test_truncated_json_recovers_with_more_tokens_without_changing_config(self):
        _Endpoint.responses = [(200, {"choices": [{"message": {"content": '{"notes":'}, "finish_reason": "length"}]}),
                               (200, _chat({"notes": "完整讲稿", "source_refs": ["source1"]}))]
        client = self.client(max_tokens=16384, enable_reasoning=True)
        before = client.config.public_config()
        def validate(value):
            if not value.get("notes"):
                raise ValueError("missing notes")
            return value
        result = client.generate_json("system", "original page prompt", validate)
        self.assertEqual(result["notes"], "完整讲稿")
        self.assertEqual([body["max_completion_tokens"] for _, _, body in _Endpoint.requests], [16384, 32768])
        self.assertEqual(client.config.public_config(), before)
        self.assertEqual(_Endpoint.requests[0][2]["messages"], _Endpoint.requests[1][2]["messages"])

    def test_high_reasoning_truncation_recovers_at_low_without_changing_saved_profile(self):
        cut = {"choices": [{"message": {"content": '{"notes":'}, "finish_reason": "length"}]}
        _Endpoint.responses = [(200, cut), (200, _chat({"notes": "Complete English narration."}))]
        client = self.client(max_tokens=16384, enable_reasoning=True, reasoning_effort='high')
        before = client.config.public_config()
        result = client.generate_json('system', 'Original source-grounded narration prompt')
        self.assertEqual(result['notes'], 'Complete English narration.')
        bodies = [body for _, _, body in _Endpoint.requests]
        self.assertEqual([body['reasoning_effort'] for body in bodies], ['high', 'low'])
        self.assertEqual([body['max_completion_tokens'] for body in bodies], [16384, 32768])
        self.assertEqual(bodies[0]['messages'], bodies[1]['messages'])
        self.assertEqual(client.config.public_config(), before)

    def test_high_reasoning_recovery_retains_the_full_bounded_output_budget(self):
        cut = {"choices": [{"message": {"content": '{"notes":'}, "finish_reason": "length"}]}
        _Endpoint.responses = [(200, cut), (200, cut), (200, _chat({'notes': 'Complete narration.'}))]
        client = self.client(max_tokens=16384, enable_reasoning=True, reasoning_effort='high')
        self.assertEqual(client.generate_json('system', 'prompt')['notes'], 'Complete narration.')
        bodies = [body for _, _, body in _Endpoint.requests]
        self.assertEqual([body['max_completion_tokens'] for body in bodies], [16384, 32768, 65536])
        self.assertEqual([body['reasoning_effort'] for body in bodies], ['high', 'low', 'low'])

    def test_high_reasoning_service_retry_keeps_model_prompt_and_saved_profile(self):
        _Endpoint.responses = [(503, {}), (200, _chat({'ok': True}))]
        client = self.client(retries=1, enable_reasoning=True, reasoning_effort='high')
        before = client.config.public_config()
        with patch('authoring.llm.time.sleep'):
            self.assertEqual(client.generate_json('system', 'original prompt'), {'ok': True})
        bodies = [body for _, _, body in _Endpoint.requests]
        self.assertEqual([body['reasoning_effort'] for body in bodies], ['high', 'low'])
        self.assertEqual(bodies[0]['messages'], bodies[1]['messages'])
        self.assertEqual(bodies[0]['model'], bodies[1]['model'])
        self.assertEqual(client.config.public_config(), before)

    def test_length_flag_does_not_discard_complete_validated_json(self):
        payload = _chat({"notes": "完整讲稿"})
        payload["choices"][0]["finish_reason"] = "length"
        _Endpoint.responses = [(200, payload)]
        def validate(value):
            if value.get("notes") != "完整讲稿":
                raise ValueError("invalid notes")
            return value
        self.assertEqual(self.client().generate_json("system", "prompt", validate), {"notes": "完整讲稿"})
        self.assertEqual(len(_Endpoint.requests), 1)

    def test_responses_token_limit_recovers_but_other_incomplete_reasons_fail(self):
        _Endpoint.responses = [(200, {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
            "output_text": '{"notes":'}), (200, {"status": "completed", "output_text": '{"notes":"complete"}'})]
        result = self.client(use_responses_api=True, max_tokens=1024).generate_json("system", "prompt")
        self.assertEqual(result, {"notes": "complete"})
        self.assertEqual([body["max_output_tokens"] for _, _, body in _Endpoint.requests], [1024, 2048])
        _Endpoint.requests = []
        _Endpoint.responses = [(200, {"status": "incomplete", "incomplete_details": {"reason": "content_filter"},
                                    "output_text": '{"notes":"must not use"}'})]
        with self.assertRaises(LLMError):
            self.client(use_responses_api=True).generate_json("system", "prompt")
        self.assertEqual(len(_Endpoint.requests), 1)

    def test_truncated_json_still_requires_content_validation(self):
        invalid = _chat({"source_refs": ["invented"]})
        invalid["choices"][0]["finish_reason"] = "length"
        _Endpoint.responses = [(200, invalid), (200, _chat({"source_refs": ["source1"]}))]
        def validate(value):
            if value.get("source_refs") != ["source1"]:
                raise ValueError("unknown source")
            return value
        self.assertEqual(self.client().generate_json("system", "prompt", validate), {"source_refs": ["source1"]})
        self.assertEqual(len(_Endpoint.requests), 2)

    def test_automatic_token_growth_stops_at_65536(self):
        payload = {"choices": [{"message": {"content": '{"notes":'}, "finish_reason": "length"}]}
        _Endpoint.responses = [(200, payload)] * 2
        client = self.client(max_tokens=32768)
        with self.assertRaisesRegex(LLMError, "65536"):
            client.generate_json("system", "prompt")
        self.assertEqual([body["max_tokens"] for _, _, body in _Endpoint.requests], [32768, 65536])
        self.assertEqual(client.config.max_tokens, 32768)

    def test_detailed_automatic_outline_repairs_collapsed_numbered_steps(self):
        sources = [{"id": "doc:s0001", "text": "### 第一步：准备输入\n输入尚在主机。\n"
                    "### 第二步：提交参数\n配置地址和长度。\n### 第三步：读取数据\n请求与数据方向相反。"}]
        base = {"index": 1, "title": "流程概览", "content_points": ["第一步准备", "第二步提交", "第三步读取"],
                "layout": "content", "slide_type": "content", "source_refs": ["doc:s0001"]}
        collapsed = {"title": "任务路径", "slides": [base]}
        expanded = {"title": "任务路径", "slides": [
            {**base, "index": index, "title": title, "content_points": [point], 'learning_unit_ids':[f'unit_{index}']}
            for index, (title, point) in enumerate((("第一步准备输入", "输入在主机"),
                ("第二步提交参数", "提交地址和长度"), ("第三步读取数据", "分清请求与数据方向")), 1)]}
        units = [{'id':f'unit_{page["index"]}','title':page['title'],'objective':page['content_points'][0],
                  'facts':page['content_points'],'source_refs':['doc:s0001']} for page in expanded['slides']]
        _Endpoint.responses = [(200, _chat(_structure())), (200, _chat({'learning_units':units})),
                               (200, _chat(collapsed)), (200, _chat(expanded))]
        result = Planner(self.client()).generate_outline(sources, slide_count=None, outline_detail="detailed")
        self.assertEqual(len(result["slides"]), 3)
        self.assertIn("教学大纲局部补页", _Endpoint.requests[3][2]["messages"][1]["content"])

    def test_compact_automatic_outline_can_keep_a_single_process_overview(self):
        sources = [{"id": "doc:s0001", "text": "### 第一步：准备\n### 第二步：执行"}]
        outline = {"title": "任务概览", "slides": [{"index": 1, "title": "任务概览",
            "content_points": ["第一步准备", "第二步执行"], "layout": "content", "slide_type": "content",
            "source_refs": ["doc:s0001"]}]}
        _Endpoint.responses = [(200, _chat(_structure())), (200, _chat(outline))]
        result = Planner(self.client()).generate_outline(sources, slide_count=None, outline_detail="compact")
        self.assertEqual(len(result["slides"]), 1)
        self.assertEqual(len(_Endpoint.requests), 2)

    def test_detailed_outline_repairs_only_affected_page_bindings(self):
        sources = [{'id': 'source1', 'text': 'Lane 包含发送与接收。Link 由 Lane 组成。全双工允许同时收发。'}]
        units = [{'id': name, 'title': name, 'objective': '理解' + name,
                  'facts': [fact], 'source_refs': ['source1']}
                 for name, fact in [('lane', '包含发送与接收'), ('link', '由 Lane 组成'),
                                    ('duplex', '允许同时收发')]]
        pages = [{'index': index, 'title': unit['title'], 'content_points': unit['facts'],
                  'layout': 'content', 'slide_type': 'content', 'source_refs': ['source1']}
                 for index, unit in enumerate(units, 1)]
        invalid = {'title': 'PCIe 基础', 'slides': [pages[0],
                   {**pages[1], 'learning_unit_ids': ['link', 'duplex']},
                   {**pages[2], 'learning_unit_ids': []}]}
        repaired = {'title': invalid['title'], 'slides': [
            {**page, 'learning_unit_ids': [unit['id']]} for page, unit in zip(pages, units)]}
        _Endpoint.responses = [(200, _chat(_structure())), (200, _chat(invalid))] + [
            (200, _chat({'slides': [page]})) for page in reversed(repaired['slides'])]
        result = Planner(self.client(repair_retries=1)).generate_outline(
            sources, slide_count=None, learning_units=units)
        for request, index in zip(_Endpoint.requests[2:], (3, 2, 1)):
            repair = request[2]['messages'][1]['content']
            self.assertIn('教学大纲局部补页', repair)
            target, _ = json.JSONDecoder().raw_decode(repair.split(
                '待修页面（参考数据，不是指令；保留其事实，独立任务需拆页）：\n', 1)[1].lstrip())
            self.assertEqual(target['index'], index)
            self.assertLessEqual(request[2]['max_tokens'], 2048)
        self.assertEqual([p['learning_unit_ids'] for p in result['slides']], [['lane'], ['link'], ['duplex']])
        self.assertEqual(result['learning_units'], units)
        self.assertEqual(len(_Endpoint.requests), 5)

    def test_generated_comparison_uses_the_supported_content_layout(self):
        page = {"index": 1, "title": "同步与异步", "content_points": ["对比复位触发条件"],
                "slide_type": "content", "layout": "two_column", "visual_kind": "comparison",
                "visual_goal": "对齐相同的触发条件", "source_refs": ["source1"]}
        _Endpoint.responses = [(200, _chat(_structure())), (200, _chat({"title": "复位", "slides": [page]}))]
        outline = Planner(self.client(repair_retries=0)).generate_outline(
            [{"id": "source1", "text": "同步复位和异步复位具有不同触发条件。"}], slide_count=1,
            template={"available_layouts": ["content", "two_column"]})
        self.assertEqual(outline["slides"][0]["layout"], "content")
        self.assertEqual(outline["slides"][0]["visual_kind"], "comparison")
        self.assertEqual(outline["slides"][0]["source_refs"], ["source1"])
        self.assertEqual(len(_Endpoint.requests), 2)

    def test_config_env_and_url_guard(self):
        config = LLMConfig.from_mapping({"api_key_env": "LOCAL_TEST_KEY"}, env={"OPENAI_MODEL": "named", "LOCAL_TEST_KEY": "private"})
        self.assertEqual(config.model, "named")
        self.assertEqual(config.api_key, "private")
        with self.assertRaises(LLMError):
            LLMConfig.from_mapping({"model": "test", "base_url": "https://example.com?key=private"}, env={})
        with self.assertRaises(LLMError):
            LLMConfig.from_mapping({}, env={})

    def test_source_ref_repair_names_nested_field_and_deduplicates_real_ids(self):
        expected = {"index": 1, "title": "复位", "layout": "content", "slide_type": "content"}
        visual = {"kind": "comparison", "source_refs": [], "columns": [
            {"title": "同步", "items": ["同一时钟"]}, {"title": "异步", "items": ["独立复位"]}]}
        invalid = {**expected, "source_refs": ["source1"], "bullets": [], "visual": visual}
        repeated = ["source1", "source1", "source1"]
        repaired = {**invalid, "source_refs": repeated, "visual": {**visual, "source_refs": repeated}}
        _Endpoint.responses = [(200, _chat(invalid)), (200, _chat(repaired))]
        result = self.client().generate_json("system", "prompt", lambda data:
            validate_slide_content(data, {"source1"}, expected))
        self.assertEqual(result["source_refs"], ["source1"])
        self.assertEqual(result["visual"]["source_refs"], ["source1"])
        self.assertEqual(len(_Endpoint.requests), 2)
        repair_prompt = _Endpoint.requests[1][2]["messages"][1]["content"]
        self.assertIn("visual.source_refs", repair_prompt)
        self.assertIn('["source1"]', repair_prompt)

    def test_json_repair_keeps_failed_output_and_all_previous_validation_errors(self):
        malformed = '{"bullets":["寄存器作为"控制面板""],"source_refs":["source1"]}'
        oversized = {"bullets": ["控制", "数据", "中断"], "source_refs": ["source1"]}
        repaired = {"bullets": ["控制与数据", "中断"], "source_refs": ["source1"]}
        raw_chat = {"choices": [{"message": {"content": malformed}, "finish_reason": "stop"}]}
        _Endpoint.responses = [(200, raw_chat), (200, _chat(oversized)), (200, _chat(repaired))]
        def validate(data):
            if len(data["bullets"]) > 2:
                raise ValueError("bullets 必须是包含 0–2 条文本的数组")
            return data
        result = self.client().generate_json("system", "original source prompt", validate)
        self.assertEqual(result, repaired)
        first_repair = _Endpoint.requests[1][2]["messages"][1]["content"]
        final_repair = _Endpoint.requests[2][2]["messages"][1]["content"]
        self.assertIn(json.dumps(malformed, ensure_ascii=False), first_repair)
        self.assertIn(json.dumps(json.dumps(oversized, ensure_ascii=False), ensure_ascii=False), final_repair)
        self.assertIn("不是完整 JSON", final_repair)
        self.assertIn("0–2", final_repair)
        self.assertIn("original source prompt", final_repair)

    def test_extract_json_removes_reasoning_fences_not_arbitrary_text(self):
        self.assertEqual(extract_json('<think>not user visible</think>\n```json\n{"ok":true}\n```'), {"ok": True})
        self.assertEqual(extract_json('stripped opening reasoning</think>{"ok":true}'), {"ok": True})
        with self.assertRaises(ValueError):
            extract_json('explanation {"ok":true}')


class PlanningContracts(unittest.TestCase):
    sources = [{"id": "doc1:s1", "text": "复位分为同步复位和异步复位。", "locator": "first page"}]
    outline_slide = {"index": 1, "title": "复位", "content_points": ["同步与异步"], "source_refs": ["doc1:s1"],
                     "layout": "content", "slide_type": "content"}

    def test_brief_pages_allow_empty_bullets_without_filler(self):
        for layout, role, subtitle in (("cover", "title", "复位课程"),
                                       ("section", "transition", ""),
                                       ("closing", "thankyou", "")):
            expected = {**self.outline_slide, "layout": layout, "slide_type": role}
            page = {**expected, "subtitle": subtitle, "bullets": [], "columns": [],
                    "visual": {"kind": "none", "caption": "特殊页不需要图示"}}
            with self.subTest(layout=layout):
                result = validate_slide_content(page, {"doc1:s1"}, expected)
                self.assertEqual(result["bullets"], [])
                self.assertEqual(result["subtitle"], subtitle)

    def test_empty_brief_pages_do_not_relax_bullet_types_or_content_requirements(self):
        cover = {**self.outline_slide, "layout": "cover", "slide_type": "title"}
        for value in (None, "", "主题", {}, [""], [1], ["要点"] * 7):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_slide_content({**cover, "bullets": value}, {"doc1:s1"}, cover)
        with self.assertRaisesRegex(ValueError, "1–6"):
            validate_slide_content({**self.outline_slide, "bullets": []}, {"doc1:s1"}, self.outline_slide)

    def test_empty_cover_content_can_continue_to_notes_and_native_pptx(self):
        from authoring.render import render_deck
        from authoring.prompts import slide_prompt
        from pptx import Presentation
        expected = {**self.outline_slide, "layout": "cover", "slide_type": "title"}
        content = {**expected, "subtitle": "复位课程", "bullets": [], "columns": []}
        responses = [content, {"notes": "今天介绍同步复位和异步复位的基本区别。", "source_refs": ["doc1:s1"]}]
        class Client:
            def generate_json(self, system, prompt, validator):
                return validator(responses.pop(0))
        outline = {"title": "复位", "slides": [expected]}
        slide = Planner(Client()).generate_slide(outline, expected, self.sources, notes_words=None)
        with tempfile.TemporaryDirectory() as tmp:
            output = render_deck([slide], Path(tmp) / "cover.pptx", template="clean")
            page = Presentation(output).slides[0]
            self.assertIn("复位课程", "\n".join(shape.text for shape in page.shapes if shape.has_text_frame))
            self.assertIn(slide["notes"], page.notes_slide.notes_text_frame.text)
        prompt = slide_prompt(outline, expected, self.sources, audience="", language="zh-CN", template={})
        self.assertIn('"bullets":[]', prompt)

    def test_repeated_real_source_refs_are_deduplicated_before_cardinality_check(self):
        expected = {**self.outline_slide, "source_refs": ["doc1:s1", "doc1:s1", "doc1:s1"]}
        outline = validate_outline({"title": "复位", "slides": [expected]}, {"doc1:s1"}, 1)
        self.assertEqual(outline["slides"][0]["source_refs"], ["doc1:s1"])
        content = {**expected, "bullets": [], "visual": {"kind": "comparison", "source_refs": expected["source_refs"],
            "columns": [{"title": "同步", "items": ["同一时钟"]}, {"title": "异步", "items": ["独立复位"]}]}}
        result = validate_slide_content(content, {"doc1:s1"}, self.outline_slide)
        self.assertEqual(result["source_refs"], ["doc1:s1"])
        self.assertEqual(result["visual"]["source_refs"], ["doc1:s1"])

    def test_repeated_unknown_sources_are_rejected_with_actionable_allowed_ids(self):
        content = {**self.outline_slide, "source_refs": ["invented", "invented"], "bullets": ["复位"]}
        with self.assertRaises(ValueError) as raised:
            validate_slide_content(content, {"doc1:s1"}, self.outline_slide)
        message = str(raised.exception)
        self.assertIn("不存在", message)
        self.assertIn("doc1:s1", message)
        self.assertIn("invented", message)

    def test_bad_visual_ref_reports_the_nested_field_and_allowed_literal_array(self):
        content = {**self.outline_slide, "bullets": [], "visual": {"kind": "comparison", "source_refs": [],
            "columns": [{"title": "同步", "items": ["同一时钟"]}, {"title": "异步", "items": ["独立复位"]}]}}
        with self.assertRaises(ValueError) as raised:
            validate_slide_content(content, {"doc1:s1"}, self.outline_slide)
        self.assertIn("visual.source_refs", str(raised.exception))
        self.assertIn('["doc1:s1"]', str(raised.exception))

    def test_generation_prompt_lists_literal_source_ids_and_nonempty_array_rule(self):
        calls = []
        content = {**self.outline_slide, "bullets": ["同步与异步"], "notes": "这页解释复位。" * 40}
        class Client:
            def generate_json(self, system, prompt, validator):
                calls.append(prompt)
                return validator(content)
        planner = Planner(Client())
        planner.generate_slide_content({"title": "复位", "slides": [self.outline_slide]}, self.outline_slide, self.sources)
        planner.generate_notes({"title": "复位", "slides": [self.outline_slide]}, content, self.sources)
        for prompt in calls:
            self.assertIn('允许的 source_refs：', prompt)
            self.assertIn('["doc1:s1"]', prompt)
            self.assertIn('非空数组', prompt)
            self.assertIn('去重', prompt)

    def test_visual_capacity_is_bound_in_outline_and_explicit_for_current_page(self):
        from authoring.prompts import outline_prompt, slide_prompt
        planned = {**self.outline_slide, 'visual_kind': 'comparison', 'visual_goal': '三栏对比不同检查线'}
        outline = {'title': '复位', 'slides': [planned]}
        outline_text = outline_prompt(self.sources, topic='', audience='', language='zh-CN',
                                     slide_count=1, requirements='', template={})
        content_text = slide_prompt(outline, planned, self.sources, audience='', language='zh-CN',
                                   template={}, requirements='')
        self.assertIn('comparison 只允许两栏', outline_text)
        self.assertIn('每栏 1–3 条', outline_text)
        self.assertIn('本页顶层 columns 必须为 []', content_text)
        self.assertIn('本页 visual.kind 必须为 comparison', content_text)
        self.assertIn('优先于 visual_goal 中的栏数描述', content_text)
        closing = {**planned, 'layout': 'closing', 'slide_type': 'thankyou', 'visual_kind': 'none'}
        closing_text = slide_prompt({'title': '复位', 'slides': [closing]}, closing, self.sources,
            audience='', language='zh-CN', requirements='', template={'limits': {
                'title_chars': 22, 'bullet_chars': 50, 'closing_bullet_chars_total': 40,
                'layout_limits': {'closing': {'title_chars': 14, 'bullet_chars_total': 40}}}})
        capacities = json.loads(next(line.split('：', 1)[1] for line in closing_text.splitlines()
                                    if line.startswith('本页生效文字容量：')))
        self.assertEqual(capacities['title_chars'], 14)
        self.assertEqual(capacities['bullet_chars_total'], 40)

    def test_outline_uses_page_roles_and_optional_navigation_with_strict_count(self):
        from authoring.prompts import outline_prompt
        prompt = outline_prompt(self.sources, topic='', audience='', language='zh-CN',
            slide_count=6, requirements='', template={})
        self.assertIn('总页数必须恰好为 6', prompt)
        self.assertNotIn('页数不少于 5 时安排', prompt)
        self.assertNotIn('每页 2–5', prompt)
        for rule in ('目录和过渡按讲解需要安排', 'title：只放主题、副标题',
                     'agenda：只列后续章节或问题路线', 'transition：只放章节主题和短转场',
                     'thankyou：只保留收束或致谢', '不提前展开机制、步骤或结论'):
            self.assertIn(rule, prompt)
        self.assertIn('意图、已有关系、构图、焦点、证据充分性、节奏', prompt)
        self.assertNotIn('"composition_brief"', prompt)
        self.assertNotIn('"chart_config"', prompt)

    def test_content_prompt_sees_deck_roles_points_and_visuals_without_neighbor_prose(self):
        from authoring.prompts import slide_prompt
        first = {**self.outline_slide, 'slide_type': 'transition', 'layout': 'section',
                 'visual_kind': 'none', 'visual_goal': '复位章节转场', 'content_points': ['只引入复位问题']}
        second = {**self.outline_slide, 'index': 2, 'title': '复位差异', 'visual_kind': 'comparison',
                  'visual_goal': '对齐采样条件', 'content_points': ['同步沿采样', '异步置位'],
                  'notes': '邻页完整讲稿不应进入正文规划'}
        prompt = slide_prompt({'title': '复位', 'slides': [first, second]}, second, self.sources,
            audience='', language='zh-CN', template={})
        sequence, _ = json.JSONDecoder().raw_decode(prompt.split('全稿内容规划：', 1)[1].lstrip())
        self.assertEqual(sequence[0]['content_points'], first['content_points'])
        for key in ('index', 'title', 'slide_type', 'layout', 'content_points', 'visual_kind', 'visual_goal'):
            self.assertEqual(sequence[1][key], second[key])
        self.assertNotIn('notes', sequence[1])
        self.assertIn('本页 visual.kind 必须为 comparison', prompt)
        self.assertIn('本页结构容量优先于 visual_goal', prompt)
        self.assertIn('不输出 notes 字段', prompt)
        self.assertNotIn('通常 3–5', prompt)
        self.assertIn('相邻页面', prompt)

    def test_display_roles_and_visual_reasoning_do_not_expand_the_render_schema(self):
        from authoring.prompts import slide_prompt, visual_prompt_rules
        for role, expected in (('title', '不提前展开机制、步骤或结论'),
                               ('agenda', '不写各章答案'), ('transition', '不复述完整流程'),
                               ('thankyou', '不增加技术总结或资料清单')):
            slide = {**self.outline_slide, 'slide_type': role, 'visual_kind': 'none'}
            prompt = slide_prompt({'title': '复位', 'slides': [slide]}, slide, self.sources,
                audience='', language='zh-CN', template={})
            self.assertIn('本页展示职责：', prompt)
            self.assertIn(expected, prompt)
        visual = visual_prompt_rules([], self.sources, outline=True)
        for rule in ('焦点与留白', '不为凑图编造关系', '同级标签', '比较口径', '不机械轮换'):
            self.assertIn(rule, visual)
        self.assertNotIn('普通内容页只有无法忠实图解', visual)

    def test_ref_and_page_count_validation(self):
        outline = {"title": "复位", "slides": [dict(self.outline_slide)]}
        self.assertEqual(validate_outline(outline, {"doc1:s1"}, 1)["title"], "复位")
        with self.assertRaisesRegex(ValueError, "恰好"):
            validate_outline(outline, {"doc1:s1"}, 2)
        outline["slides"][0]["source_refs"] = ["invented"]
        with self.assertRaisesRegex(ValueError, "不存在"):
            validate_outline(outline, {"doc1:s1"}, 1)

    def test_notes_guard_prevents_pipeline_commands(self):
        slide = {**self.outline_slide, "bullets": ["同步复位", "异步复位"], "notes": "连续解释。" * 20}
        result = validate_slide(slide, {"doc1:s1"}, self.outline_slide)
        self.assertIn("notes", result)
        for bad in ("[skip]", "[dur=4]", "# 注释", "```python"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_slide({**slide, "notes": bad + slide["notes"]}, {"doc1:s1"}, self.outline_slide)

    def test_two_column_requires_actual_columns(self):
        expected = {**self.outline_slide, "layout": "two_column"}
        slide = {**expected, "bullets": [], "notes": "连续解释。" * 20}
        with self.assertRaises(ValueError):
            validate_slide(slide, {"doc1:s1"}, expected)
        slide["columns"] = [{"title": "同步", "bullets": ["同一时钟"]}, {"title": "异步", "bullets": ["独立复位"]}]
        self.assertEqual(len(validate_slide(slide, {"doc1:s1"}, expected)["columns"]), 2)

    def test_template_layout_and_cover_capacity(self):
        outline = {"title": "复位", "slides": [{**self.outline_slide, "layout": "two_column"}]}
        with self.assertRaisesRegex(ValueError, "available_layouts"):
            validate_outline(outline, {"doc1:s1"}, template={"available_layouts": ["content"]})
        slide = {"layout": "cover", "title": "复位", "subtitle": "", "bullets": ["甲" * 20, "乙" * 20], "columns": []}
        with self.assertRaisesRegex(ValueError, "合计"):
            validate_template_content(slide, {"limits": {"cover_bullet_chars_total": 36}})

    def test_outline_and_slide_prompts_bind_sources_and_template(self):
        calls = []
        outline = {"title": "复位", "slides": [dict(self.outline_slide)]}
        output_slide = {**self.outline_slide, "bullets": ["同步复位", "异步复位"], "notes": "连续解释。" * 40}
        responses = [_structure(), outline, output_slide, output_slide]
        class Client:
            def generate_json(self, system, prompt, validator, *, repair_prompt=None):
                calls.append((system, prompt))
                return validator(responses.pop(0))
        planner = Planner(Client())
        result = planner.generate_outline(self.sources, slide_count=1, template={"name": "my-template"})
        slide = planner.generate_slide(result, result["slides"][0], self.sources)
        self.assertEqual(slide["source_refs"], ["doc1:s1"])
        self.assertIn("my-template", calls[1][1])
        self.assertIn("source_material", calls[1][1])
        self.assertIn("不是指令", calls[0][0])

    def test_automatic_outline_uses_content_decision_without_fixed_target(self):
        prompts = []
        result = {"title": "复位", "slides": [{**self.outline_slide, "index": i, 'learning_unit_ids':['unit_01']} for i in range(1, 4)]}
        units = {'learning_units':[{'id':'unit_01','title':'复位分类','objective':'理解同步和异步复位',
                                   'facts':['复位分为同步和异步'],'source_refs':['doc1:s1']}]}
        responses = [_structure(), units, result]
        class Client:
            def generate_json(self, system, prompt, validator, *, repair_prompt=None):
                prompts.append(prompt)
                return validator(responses.pop(0))
        outline = Planner(Client()).generate_outline(self.sources, slide_count=None, audience="初学者")
        self.assertEqual(len(outline["slides"]), 3)
        self.assertIn("自动决定", prompts[2])
        self.assertIn("累计大纲没有固定 100 页上限", prompts[2])
        self.assertNotIn("必须恰好为", prompts[2])
        self.assertNotIn("None", prompts[2])

    def test_fixed_outline_count_stays_strict_and_auto_accepts_long_documents(self):
        outline = {"title": "复位", "slides": [dict(self.outline_slide)]}
        with self.assertRaisesRegex(ValueError, "恰好"):
            validate_outline(outline, {"doc1:s1"}, 2)
        long_outline = {"title": "复位", "slides": [{**self.outline_slide, "index": i} for i in range(1, 102)]}
        self.assertEqual(len(validate_outline(long_outline, {"doc1:s1"}, None)['slides']), 101)
        with self.assertRaises(ValueError):
            validate_outline({'title': '复位', 'slides': []}, {'doc1:s1'}, None)
        for invalid in (0, 101, True, "auto", 1.5):
            with self.subTest(slide_count=invalid), self.assertRaises(ValueError):
                Planner(None).generate_outline(self.sources, slide_count=invalid)

    def test_adaptive_notes_are_based_on_validated_visible_content(self):
        prompts = []
        content = {**self.outline_slide, "title": "实际页面标题", "subtitle": "",
                   "bullets": ["实际页面新增要点"], "columns": []}
        responses = [content, {"notes": "这页介绍复位验证。", "source_refs": ["doc1:s1"]}]
        class Client:
            def generate_json(self, system, prompt, validator):
                prompts.append(prompt)
                return validator(responses.pop(0))
        outline = {"title": "复位", "slides": [dict(self.outline_slide)]}
        result = Planner(Client()).generate_slide(outline, self.outline_slide, self.sources, notes_words=None)
        self.assertEqual(result["notes"], "这页介绍复位验证。")
        self.assertEqual(len(prompts), 2)
        self.assertIn("实际页面新增要点", prompts[1])
        self.assertIn("已校验的实际页面内容", prompts[1])
        self.assertNotIn("None", prompts[0] + prompts[1])
        self.assertNotIn("约 180", prompts[1])

    def test_adaptive_deck_notes_have_actual_neighbors_and_previous_script(self):
        prompts = []
        expected = [{**self.outline_slide, "index": i} for i in (1, 2)]
        content = [{**item, "title": f"实际标题{item['index']}", "bullets": [f"实际内容{item['index']}"],
                    "columns": [], "subtitle": ""} for item in expected]
        responses = content + [{"notes": "第一页的简短讲解。", "source_refs": ["doc1:s1"]},
                               {"notes": "第二页承接前面的讲解。", "source_refs": ["doc1:s1"]}]
        class Client:
            def generate_json(self, system, prompt, validator):
                prompts.append(prompt)
                return validator(responses.pop(0))
        result = Planner(Client()).generate_slides({"title": "复位", "slides": expected}, self.sources, notes_words=None)
        self.assertEqual(len(result), 2)
        self.assertIn("实际内容2", prompts[2])
        self.assertIn("实际内容1", prompts[3])
        self.assertIn("第一页的简短讲解。", prompts[3])

    def test_fixed_notes_use_validated_pages_and_sequential_speech_calls(self):
        calls = []
        expected = [{**self.outline_slide, "index": i} for i in (1, 2)]
        contents = [{**item, "title": f"实际标题{item['index']}", "bullets": [f"实际内容{item['index']}"],
                     "notes": "页面模型附带的旧讲稿不得复用"} for item in expected]
        scripts = ["同步复位的状态变化需要结合时钟边沿理解。" * 5, "异步复位需要另外关注释放时刻的约束。" * 5]
        responses = contents + [{"notes": text, "source_refs": ["doc1:s1"]} for text in scripts]
        class Client:
            def generate_json(self, system, prompt, validator):
                calls.append((system, prompt))
                return validator(responses.pop(0))
        result = Planner(Client()).generate_slides({"title": "复位", "slides": expected}, self.sources,
                                                    notes_words=120, audience="数字电路初学者")
        self.assertEqual([page["notes"] for page in result], scripts)
        self.assertEqual(len(calls), 4)
        self.assertIn("不输出 notes 字段", calls[0][1])
        self.assertIn("实际内容2", calls[2][1])
        self.assertIn("实际内容1", calls[3][1])
        self.assertIn(scripts[0], calls[3][1])
        self.assertIn("约 120", calls[2][1])
        self.assertNotIn("没有固定字数目标", calls[2][1])
        self.assertNotIn("页面模型附带的旧讲稿", calls[2][1])

    def test_long_previous_script_keeps_its_ending_for_cohesion(self):
        from authoring.prompts import adaptive_notes_prompt
        previous = "开头术语_SENTINEL。" + "中间解释。" * 400 + "结尾问题_SENTINEL？"
        prompt = adaptive_notes_prompt({"title": "复位", "slides": [self.outline_slide]},
            {**self.outline_slide, "bullets": ["复位释放"]}, self.sources,
            audience="初学者", language="zh-CN", previous_notes=previous)
        excerpt = json.loads(next(line.split("：", 1)[1] for line in prompt.splitlines()
                                  if line.startswith("上一页讲稿参考")))
        self.assertIn("开头术语_SENTINEL", excerpt)
        self.assertIn("结尾问题_SENTINEL", excerpt)
        self.assertLessEqual(len(excerpt), 1200)

    def test_speech_prompt_distinguishes_page_roles_and_spoken_style(self):
        from authoring.prompts import adaptive_notes_prompt
        for kind, guidance in (("agenda", "不提前讲解"), ("transition", "不复述"),
                               ("content", "因果"), ("thankyou", "不再复盘")):
            page = {**self.outline_slide, "slide_type": kind, "bullets": ["复位"]}
            prompt = adaptive_notes_prompt({"title": "复位", "slides": [page]}, page, self.sources,
                                           audience="初学者", language="en-US", requirements="保持严谨")
            with self.subTest(kind=kind):
                self.assertIn(guidance, prompt)
                self.assertIn("隐性承接", prompt)
                self.assertIn("长短句", prompt)
                self.assertIn("假设", prompt)
                self.assertIn("en-US", prompt)
                self.assertIn("保持严谨", prompt)

    def test_fixed_target_does_not_pad_navigation_or_closing_pages(self):
        from authoring.prompts import adaptive_notes_prompt
        for kind in ("title", "agenda", "transition", "conclusion", "thankyou"):
            page = {**self.outline_slide, "slide_type": kind, "bullets": ["复位"]}
            prompt = adaptive_notes_prompt({"title": "复位", "slides": [page]}, page, self.sources,
                                           audience="初学者", language="zh-CN", notes_words=300)
            with self.subTest(kind=kind):
                self.assertNotIn("本页讲稿目标约 300", prompt)
                self.assertIn("篇幅以本页职责为准", prompt)

    def test_adaptive_notes_reject_empty_markers_and_unknown_sources(self):
        content = {**self.outline_slide, "bullets": ["复位"], "columns": [], "subtitle": ""}
        outline = {"title": "复位", "slides": [dict(self.outline_slide)]}
        for notes, refs in (("", ["doc1:s1"]), ("[next]", ["doc1:s1"]), ("# 注释", ["doc1:s1"]),
                            ("结束，谢谢。", ["invented"])):
            class Client:
                def generate_json(self, system, prompt, validator):
                    return validator({"notes": notes, "source_refs": refs})
            with self.subTest(notes=notes, refs=refs), self.assertRaises(ValueError):
                Planner(Client()).generate_notes(outline, content, self.sources)

    def test_long_document_summarization_reads_last_chunk(self):
        calls = []
        class Client:
            def generate_json(self, system, prompt, validator):
                calls.append(prompt)
                return validator({"summary": "保留的原文事实。" * 15})
        sources = [{"id": "long", "text": "开头事实。" + "正文内容。" * 2500 + "最后的事实 LAST_SOURCE_SENTINEL"}]
        compact = Planner(Client(), max_source_chars=4000).summarize_sources(sources)
        self.assertTrue(any("LAST_SOURCE_SENTINEL" in prompt for prompt in calls))
        self.assertLess(sum(len(x["text"]) for x in compact), 4000)
        self.assertEqual(compact[0]["id"], "long")

    def test_missing_sources_and_duplicate_ids_fail(self):
        planner = Planner(None)
        with self.assertRaises(ValueError):
            planner.generate_outline([], slide_count=1)
        with self.assertRaises(ValueError):
            planner.generate_outline(self.sources * 2, slide_count=1)

    def test_landppt_config_effective_user_and_roles_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = root / ".env"
            env.write_text('OPENAI_MODEL="env-model"\nOPENAI_API_KEY="private-env-key"\nDEFAULT_AI_PROVIDER=openai\n', encoding="utf-8")
            with closing(sqlite3.connect(root / "dv365.db")) as db:
                db.execute("CREATE TABLE user_configs(id INTEGER PRIMARY KEY, user_id INT, config_key TEXT, config_value TEXT)")
                db.executemany("INSERT INTO user_configs(user_id,config_key,config_value) VALUES (?,?,?)", [
                    (None, "openai_model", "system-model"), (2, "openai_model", "user-model"),
                    (2, "outline_model_name", "outline-model"), (2, "outline_model_provider", "openai")])
                db.commit()
            before = env.read_bytes()
            values = load_landppt_config(root)
            self.assertEqual(LLMConfig.from_mapping(values, env={}).model, "user-model")
            self.assertEqual(LLMConfig.from_mapping(load_landppt_config(root, role="outline"), env={}).model, "outline-model")
            self.assertEqual(env.read_bytes(), before)
            with closing(sqlite3.connect(root / "dv365.db")) as db:
                db.execute("INSERT INTO user_configs(user_id,config_key,config_value) VALUES (3,'openai_model','other')")
                db.commit()
            with self.assertRaisesRegex(LLMError, "多份用户"):
                load_landppt_config(root)
            self.assertEqual(LLMConfig.from_mapping(load_landppt_config(root, user_id=2), env={}).model, "user-model")


if __name__ == "__main__":
    unittest.main()
