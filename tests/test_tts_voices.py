import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tts_voices import default_voice, voice_options, voice_labels, voice_id, voice_label, fetch_edge_voices


class VoiceCatalogTests(unittest.TestCase):
    def test_local_voice_survives_online_refresh_and_uses_a_separate_cache(self):
        import ppt2video as pipeline
        from tts_voices import LOCAL_LABEL, LOCAL_VOICE

        with tempfile.TemporaryDirectory() as folder:
            reference = Path(folder) / LOCAL_VOICE.name
            with patch('tts_voices.LOCAL_VOICE', reference), patch.object(pipeline, 'LOCAL_VOICE', reference):
                online = [{'id': 'online', 'label': 'online'}]
                self.assertNotIn(LOCAL_LABEL, voice_labels('edge', online))
                reference.write_bytes(b'first recording')
                self.assertEqual(voice_labels('edge', online), [LOCAL_LABEL, 'online'])
                args = pipeline.pipeline_args(voice=voice_id('edge', LOCAL_LABEL))
                self.assertEqual(args.tts, 'local')
                self.assertEqual(pipeline.worker_count(args.tts, 8), 1)
                first = pipeline.make_backend(args)
                self.assertIsInstance(first, pipeline.LocalVoiceTTS)
                reference.write_bytes(b'second recording')
                self.assertNotEqual(first.signature, pipeline.make_backend(args).signature)
                reference.unlink()
                with self.assertRaisesRegex(ValueError, '参考音频'):
                    pipeline.make_backend(args)

    def test_edge_presets_include_chinese_genders_dialects_and_english(self):
        voices = voice_options('edge')
        ids = {item['id'] for item in voices}
        self.assertIn('zh-CN-XiaoxiaoNeural', ids)
        self.assertIn('zh-CN-YunxiNeural', ids)
        self.assertIn('zh-CN-liaoning-XiaobeiNeural', ids)
        self.assertIn('zh-HK-HiuGaaiNeural', ids)
        self.assertIn('en-US-JennyNeural', ids)
        self.assertEqual(len(ids), len(voices))
        self.assertTrue(any('女声' in item['label'] for item in voices))
        self.assertTrue(any('男声' in item['label'] for item in voices))

    def test_display_names_round_trip_to_exact_ids_and_allow_custom(self):
        for backend in ('edge', 'azure', 'openai'):
            for item in voice_options(backend):
                self.assertEqual(voice_id(backend, item['label']), item['id'])
                self.assertEqual(voice_label(backend, item['id']), item['label'])
        self.assertEqual(voice_id('cmd', 'speaker-custom'), 'speaker-custom')
        self.assertEqual(voice_id('openai', 'gateway_voice_002'), 'gateway_voice_002')

    def test_backend_defaults_are_separate(self):
        self.assertEqual(default_voice('edge'), 'zh-CN-YunxiNeural')
        self.assertEqual(default_voice('azure'), 'zh-CN-XiaoxiaoNeural')
        self.assertEqual(default_voice('openai'), 'alloy')
        self.assertEqual(default_voice('cmd'), '')
        self.assertTrue(all(not item['id'].endswith('Neural') for item in voice_options('openai')))

    def test_online_catalog_uses_actual_id_gender_and_locale(self):
        records = [{'ShortName': 'zh-CN-YunxiNeural', 'Gender': 'Male', 'Locale': 'zh-CN'},
                   {'ShortName': 'en-US-OnlineNewNeural', 'Gender': 'Female', 'Locale': 'en-US'}]
        with patch('edge_tts.list_voices', new=AsyncMock(return_value=records)) as listing:
            catalog = fetch_edge_voices()
        listing.assert_awaited_once()
        self.assertEqual({item['id'] for item in catalog}, {item['ShortName'] for item in records})
        self.assertIn('英语', catalog[1]['label'])
        self.assertIn('女声', catalog[1]['label'])
        self.assertIn(catalog[1]['label'], voice_labels('edge', catalog))
        self.assertEqual(voice_id('edge', catalog[1]['label'], catalog), 'en-US-OnlineNewNeural')

    def test_failed_online_refresh_does_not_destroy_presets(self):
        before = voice_labels('edge')
        with patch('edge_tts.list_voices', new=AsyncMock(side_effect=RuntimeError('offline'))):
            with self.assertRaisesRegex(RuntimeError, 'offline'):
                fetch_edge_voices()
        self.assertEqual(voice_labels('edge'), before)


if __name__ == '__main__':
    unittest.main()
