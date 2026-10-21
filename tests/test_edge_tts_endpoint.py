"""Migrate only the legacy Edge synthesis endpoint without changing speech."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import edge_tts.communicate as communicate
from edge_tts.constants import TRUSTED_CLIENT_TOKEN
import ppt2video as p


LEGACY = 'wss://speech.platform.bing.com/consumer/speech/synthesize/readaloud/edge/v1?TrustedClientToken=' + TRUSTED_CLIENT_TOKEN
CURRENT = 'wss://api.msedgeservices.com/tts/cognitiveservices/websocket/v1?Ocp-Apim-Subscription-Key=' + TRUSTED_CLIENT_TOKEN


class EdgeTTSEndpointTests(unittest.TestCase):
    def synthesize_once(self, endpoint):
        observed = {}
        class Communicate:
            def __init__(self, text, voice, **options):
                observed.update(endpoint=communicate.WSS_URL, text=text, voice=voice, options=options,
                                version=communicate.SEC_MS_GEC_VERSION,
                                headers=dict(communicate.WSS_HEADERS))
            async def stream(self):
                yield {'type': 'audio', 'data': b'valid-audio-fixture'}
                yield {'type': 'WordBoundary', 'offset': 0, 'duration': p.HNS, 'text': '测试'}
        args = p.pipeline_args({'tts': 'edge', 'voice': 'zh-CN-XiaoxiaoNeural',
                                'rate': '+8%', 'pitch': '+2Hz', 'volume': '+3%'})
        original_version = communicate.SEC_MS_GEC_VERSION
        original_headers = dict(communicate.WSS_HEADERS)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'speech.mp3'
            with patch.object(communicate, 'WSS_URL', endpoint), patch('edge_tts.Communicate', Communicate):
                words = p.asyncio.run(p.EdgeTTS(args)._once('连续朗读测试', output))
                self.assertEqual(output.read_bytes(), b'valid-audio-fixture')
        self.assertEqual(words, [p.Word(0, 1, '测试')])
        self.assertEqual(observed['text'], '连续朗读测试')
        self.assertEqual(observed['voice'], 'zh-CN-XiaoxiaoNeural')
        self.assertEqual(observed['options'], {'boundary': 'WordBoundary', 'rate': '+8%',
                                               'pitch': '+2Hz', 'volume': '+3%'})
        self.assertEqual(observed['version'], original_version)
        self.assertEqual(observed['headers'], original_headers)
        return observed

    def test_legacy_endpoint_moves_to_new_host_and_subscription_key_parameter(self):
        observed = self.synthesize_once(LEGACY)
        self.assertEqual(observed['endpoint'], CURRENT)

    def test_upstream_fixed_endpoint_and_new_authentication_are_not_overridden(self):
        updated = CURRENT + '&future-auth=upstream-owned'
        self.assertEqual(self.synthesize_once(updated)['endpoint'], updated)

    def test_custom_endpoint_is_not_changed(self):
        custom = 'wss://test.example/speech?existing=1'
        self.assertEqual(self.synthesize_once(custom)['endpoint'], custom)

    def test_lookalike_host_is_not_treated_as_the_old_service(self):
        lookalike = LEGACY.replace('speech.platform.bing.com', 'speech.platform.bing.com.example')
        self.assertEqual(self.synthesize_once(lookalike)['endpoint'], lookalike)


if __name__ == '__main__':
    unittest.main()
