"""Repeatedly retrying a rejected speech handshake cannot repair authorization."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import ppt2video as p


class SpeechHTTPFailure(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(f'HTTP {status} wss://speech.example/?secret=request-token')


class EdgeTTSRejectedTests(unittest.TestCase):
    def setUp(self):
        self.backend = p.EdgeTTS(p.pipeline_args({'tts': 'edge', 'voice': 'zh-CN-XiaoxiaoNeural'}))

    def test_403_stops_repeating_the_rejected_connection_and_hides_url(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'audio.mp3'
            with patch('ppt2video.asyncio.run', side_effect=SpeechHTTPFailure(403)) as run, \
                    patch('ppt2video.time.sleep') as sleep, patch.object(self.backend, '_once', new=Mock(return_value=None)):
                with self.assertRaises(RuntimeError) as raised:
                    self.backend.synthesize('配音正文', output)
            self.assertEqual(run.call_count, 1)
            sleep.assert_not_called()
            self.assertIn('403', str(raised.exception))
            self.assertNotIn('request-token', str(raised.exception))
            self.assertFalse(output.exists())

    def test_queued_pages_do_not_keep_requesting_after_service_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch('ppt2video.asyncio.run', side_effect=SpeechHTTPFailure(403)) as run, \
                    patch('ppt2video.time.sleep'), patch.object(self.backend, '_once', new=Mock(return_value=None)):
                for number in (1, 2):
                    with self.assertRaises(RuntimeError):
                        self.backend.synthesize('正文', Path(directory) / f'{number}.mp3')
            self.assertEqual(run.call_count, 1)

    def test_transient_server_error_still_retries_and_can_succeed(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch('ppt2video.asyncio.run', side_effect=[SpeechHTTPFailure(503), []]) as run, \
                    patch('ppt2video.time.sleep') as sleep, patch.object(self.backend, '_once', new=Mock(return_value=None)):
                result = self.backend.synthesize('正文', Path(directory) / 'audio.mp3')
            self.assertEqual(result, [])
            self.assertEqual(run.call_count, 2)
            sleep.assert_called_once_with(2)

    def test_new_backend_can_retry_after_a_previous_run_was_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch('ppt2video.asyncio.run', side_effect=[SpeechHTTPFailure(403), []]) as run, \
                    patch('ppt2video.time.sleep'), patch.object(p.EdgeTTS, '_once', new=Mock(return_value=None)):
                with self.assertRaises(RuntimeError):
                    self.backend.synthesize('正文', Path(directory) / 'first.mp3')
                fresh = p.EdgeTTS(self.backend.args)
                self.assertEqual(fresh.synthesize('正文', Path(directory) / 'second.mp3'), [])
            self.assertEqual(run.call_count, 2)


if __name__ == '__main__':
    unittest.main()
