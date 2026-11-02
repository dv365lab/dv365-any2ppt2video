import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from authoring.llm import LLMConfig, LLMError


class ModelSettingsTests(unittest.TestCase):
    def test_official_openai_endpoint_requires_an_api_model_id(self):
        with self.assertRaisesRegex(LLMError, '模型 ID'):
            LLMConfig.from_mapping({'provider': 'openai', 'model': 'GPT-6.1 Terra',
                                    'base_url': 'https://api.openai.com/v1'}, env={})
        config = LLMConfig.from_mapping({'provider': 'openai', 'model': 'gpt-6.1-terra',
                                        'base_url': 'https://api.openai.com/v1'}, env={})
        self.assertEqual(config.model, 'gpt-6.1-terra')
        self.assertFalse(config.use_responses_api)
        gateway = LLMConfig.from_mapping({'provider': 'openai', 'model': 'Gateway Display Name',
                                         'base_url': 'https://example.invalid/v1'}, env={})
        self.assertEqual(gateway.model, 'Gateway Display Name')

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='独立 模型 ')
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / 'settings' / 'model.json'
        self.values = {'provider': 'openai', 'model': 'test-model', 'base_url': 'https://example.invalid/v1',
                       'max_tokens': 4096, 'temperature': 0.3, 'timeout': 90,
                       'use_responses_api': True, 'enable_reasoning': True, 'reasoning_effort': 'high'}

    def helpers(self):
        from authoring import settings
        return settings

    def crypto(self, module):
        protect = patch.object(module, '_protect_key', side_effect=lambda value: 'protected-fixture-blob')
        unprotect = patch.object(module, '_unprotect_key', return_value='private-fixture-key')
        self.addCleanup(protect.stop)
        self.addCleanup(unprotect.stop)
        return protect.start(), unprotect.start()

    def test_missing_file_has_safe_form_defaults_and_model_error(self):
        settings = self.helpers()
        public = settings.load_public_settings(self.path)
        self.assertFalse(public['configured'])
        self.assertEqual(public['provider'], 'openai')
        self.assertEqual(public['model'], '')
        self.assertEqual(Path(public['config_path']), self.path)
        with patch.dict(os.environ, {'OPENAI_MODEL': 'unrelated-model', 'OPENAI_API_KEY': 'unrelated-key'}):
            with self.assertRaisesRegex(LLMError, '大模型设置'):
                settings.load_model_config(config_path=self.path)
        self.assertFalse(self.path.exists())

    def test_save_and_load_independent_config_without_plaintext_key(self):
        settings = self.helpers()
        self.crypto(settings)
        public = settings.save_model_settings(self.values, api_key='private-fixture-key', config_path=self.path)
        self.assertTrue(public['configured'])
        self.assertTrue(public['has_api_key'])
        self.assertEqual(public['key_storage'], 'windows_dpapi')
        self.assertNotIn('private-fixture-key', self.path.read_text(encoding='utf-8'))
        self.assertNotIn('protected-fixture-blob', json.dumps(public))
        config = settings.load_model_config(config_path=self.path)
        self.assertEqual(config.api_key, 'private-fixture-key')
        self.assertEqual(config.model, 'test-model')
        self.assertTrue(config.use_responses_api)
        self.assertTrue(config.enable_reasoning)
        self.assertEqual(config.max_tokens, 4096)
        self.assertEqual(config.temperature, 0.3)
        self.assertEqual(config.timeout, 90)

    def test_blank_password_preserves_and_explicit_clear_removes_saved_key(self):
        settings = self.helpers()
        protect, _ = self.crypto(settings)
        settings.save_model_settings(self.values, api_key='private-fixture-key', config_path=self.path)
        settings.save_model_settings({'model': 'changed-model'}, api_key='', config_path=self.path)
        self.assertEqual(protect.call_count, 1)
        self.assertEqual(settings.load_model_config(config_path=self.path).api_key, 'private-fixture-key')
        public = settings.save_model_settings({}, clear_key=True, config_path=self.path)
        self.assertFalse(public['has_api_key'])
        self.assertEqual(settings.load_model_config(config_path=self.path).api_key, '')

    def test_environment_key_is_explicit_never_saved_and_missing_is_actionable(self):
        settings = self.helpers()
        values = {**self.values, 'api_key_env': 'PPT_TEST_CREDENTIAL'}
        with patch.dict(os.environ, {'PPT_TEST_CREDENTIAL': 'environment-private-key'}):
            public = settings.save_model_settings(values, config_path=self.path)
            config = settings.load_model_config(config_path=self.path)
        self.assertEqual(config.api_key, 'environment-private-key')
        self.assertEqual(public['key_storage'], 'environment')
        self.assertNotIn('environment-private-key', self.path.read_text(encoding='utf-8'))
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(LLMError, 'PPT_TEST_CREDENTIAL'):
            settings.load_model_config(config_path=self.path)

    def test_public_read_never_decrypts_key_and_override_bypasses_inaccessible_saved_key(self):
        settings = self.helpers()
        self.crypto(settings)
        settings.save_model_settings(self.values, api_key='private-fixture-key', config_path=self.path)
        with patch.object(settings, '_unprotect_key', side_effect=LLMError('another Windows user')) as decrypt:
            self.assertTrue(settings.load_public_settings(self.path)['has_api_key'])
            config = settings.load_model_config({'api_key': 'temporary-key', 'model': 'override-model'}, self.path)
            self.assertEqual(config.api_key, 'temporary-key')
            self.assertEqual(config.model, 'override-model')
            decrypt.assert_not_called()

    def test_environment_override_wins_without_mutating_saved_settings(self):
        settings = self.helpers()
        self.crypto(settings)
        settings.save_model_settings(self.values, api_key='private-fixture-key', config_path=self.path)
        before = self.path.read_bytes()
        with patch.dict(os.environ, {'OTHER_KEY': 'override-env-key'}):
            config = settings.load_model_config({'api_key_env': 'OTHER_KEY', 'base_url': 'https://new.invalid/v1'}, self.path)
        self.assertEqual(config.api_key, 'override-env-key')
        self.assertEqual(config.base_url, 'https://new.invalid/v1')
        self.assertEqual(self.path.read_bytes(), before)

    def test_invalid_update_preserves_previous_file_and_secret(self):
        settings = self.helpers()
        self.crypto(settings)
        settings.save_model_settings(self.values, api_key='private-fixture-key', config_path=self.path)
        before = self.path.read_bytes()
        with self.assertRaises(LLMError):
            settings.save_model_settings({'base_url': 'https://bad.invalid?key=private'}, config_path=self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_dpapi_real_roundtrip_on_current_windows_user(self):
        if os.name != 'nt':
            self.skipTest('Windows DPAPI only')
        try:
            import win32crypt
        except ImportError:
            self.skipTest('pywin32 unavailable')
        settings = self.helpers()
        settings.save_model_settings(self.values, api_key='dpapi-real-fixture-secret', config_path=self.path)
        self.assertEqual(settings.load_model_config(config_path=self.path).api_key, 'dpapi-real-fixture-secret')
        self.assertNotIn('dpapi-real-fixture-secret', self.path.read_text(encoding='utf-8'))

    def test_connection_executes_json_generation_and_returns_safe_failure(self):
        settings = self.helpers()
        config = LLMConfig.from_mapping({**self.values, 'api_key': 'private-fixture-key'}, env={})
        with patch.object(settings, 'LLMClient') as client:
            client.return_value.generate_json.return_value = {'ok': True}
            result = settings.test_connection(config)
            self.assertTrue(result['ok'])
            client.return_value.generate_json.assert_called_once()
            self.assertEqual(result['model'], 'test-model')
        with patch.object(settings, 'LLMClient') as client:
            client.return_value.generate_json.side_effect = LLMError('service rejected private-fixture-key')
            result = settings.test_connection(config)
            self.assertFalse(result['ok'])
            self.assertNotIn('private-fixture-key', json.dumps(result))

    def test_connection_makes_real_chat_and_responses_requests(self):
        settings = self.helpers()
        requests = []
        class Endpoint(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append((self.path, body, self.headers.get('Authorization')))
                if self.path.endswith('/responses'):
                    payload = {'status': 'completed', 'output': [{'type': 'message', 'content': [
                        {'type': 'output_text', 'text': '{"ok":true}'}]}]}
                else:
                    payload = {'choices': [{'finish_reason': 'stop', 'message': {'content': '{"ok":true}'}}]}
                encoded = json.dumps(payload).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Endpoint)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for responses in (False, True):
                config = LLMConfig.from_mapping({**self.values, 'base_url': f'http://127.0.0.1:{server.server_port}/v1',
                                                'use_responses_api': responses, 'api_key': 'private-http-fixture'}, env={})
                self.assertTrue(settings.test_connection(config)['ok'])
                self.assertEqual(config.max_tokens, 4096)
            self.assertEqual([item[0] for item in requests], ['/v1/chat/completions', '/v1/responses'])
            self.assertTrue(all(item[2] == 'Bearer private-http-fixture' for item in requests))
            self.assertIn('messages', requests[0][1])
            self.assertIn('input', requests[1][1])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_failed_secret_protection_has_no_plaintext_fallback_or_file_change(self):
        settings = self.helpers()
        settings.save_model_settings(self.values, config_path=self.path)
        original = self.path.read_bytes()
        with patch.object(settings, '_protect_key', side_effect=LLMError('DPAPI unavailable')):
            with self.assertRaisesRegex(LLMError, 'DPAPI'):
                settings.save_model_settings({'model': 'unsaved-model'}, api_key='must-never-be-written', config_path=self.path)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertNotIn('must-never-be-written', self.path.read_text(encoding='utf-8'))

    def test_malformed_or_plaintext_credential_file_is_rejected_safely(self):
        settings = self.helpers()
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({'schema_version': 1, 'settings': {**self.values, 'api_key': 'unsafe-key'}}), encoding='utf-8')
        with self.assertRaises(LLMError) as caught:
            settings.load_public_settings(self.path)
        self.assertNotIn('unsafe-key', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
