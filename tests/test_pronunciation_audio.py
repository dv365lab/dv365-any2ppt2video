"""Real FFmpeg, local WAV backend: per-segment reload and cache correctness."""
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import wave

from pptx import Presentation
import ppt2video as p
from tests.test_pipeline_e2e import render_fixture


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
class PronunciationAudioTests(unittest.TestCase):
    def test_reload_before_each_audio_and_only_changed_spoken_text_misses_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rules = root / 'pronunciation.json'
            settings = {'schema_version': 1, 'terms': {'AXI': '第一次'}}
            def save_rules():
                rules.write_text(json.dumps(settings, ensure_ascii=False), encoding='utf-8')
            save_rules()
            source = root / 'source.pptx'
            deck = Presentation()
            for _ in range(2):
                slide = deck.slides.add_slide(deck.slide_layouts[1])
                slide.shapes.title.text = '读法验收'
                slide.notes_slide.notes_text_frame.text = 'AXI访问0x10。'
            deck.save(source)
            original = hashlib.sha256(source.read_bytes()).hexdigest()
            class Backend:
                signature = 'rule-test'
                ext = 'wav'
                def __init__(self):
                    self.texts = []
                def synthesize(self, text, destination):
                    self.texts.append(text)
                    with wave.open(str(destination), 'wb') as output:
                        output.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                        output.writeframes(b'\0' * 8000)
                    if len(self.texts) == 1:
                        settings['terms']['AXI'] = '第二次'
                        save_rules()
            backend = Backend()
            options = {'pptx': source, 'build': root / 'build', 'output': root / 'video.mp4',
                'notes_mode': 'keep', 'size': (320, 180), 'preset': 'ultrafast', 'video_encoder': 'cpu',
                'lead_in': .04, 'lead_out': .04, 'sub_max_len': 5}
            with patch('pronunciation.DEFAULT_RULES_PATH', rules), patch.object(p, 'DEFAULT_RULES_PATH', rules), \
                 patch.object(p, 'render_deck', side_effect=render_fixture), patch.object(p, 'make_backend', return_value=backend):
                result = p.run_pipeline(options)
                self.assertEqual(len(backend.texts), 2)
                self.assertIn('第一次', backend.texts[0])
                self.assertIn('第二次', backend.texts[1])
                self.assertTrue(all('十六进制 一 零' in text for text in backend.texts))
                p.run_pipeline(options)
                self.assertEqual(len(backend.texts), 2, 'unchanged rules should use the existing matching cache')
                settings['terms']['AXI'] = '第三次'
                save_rules()
                result = p.run_pipeline(options)
                self.assertEqual(len(backend.texts), 3)
                self.assertIn('第三次', backend.texts[-1])
            subtitle = Path(result['srt']).read_text(encoding='utf-8')
            self.assertIn('AXI', subtitle)
            self.assertIn('0x10', subtitle)
            self.assertNotIn('十六进制', subtitle)
            review = Path(result['review']).read_text(encoding='utf-8')
            self.assertIn('配音读法预览', review)
            self.assertIn('第三次', review)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), original)

    def test_rule_file_is_protected_and_bad_rules_fail_before_model_or_tts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'source.pptx'
            deck = Presentation()
            deck.slides.add_slide(deck.slide_layouts[6])
            deck.save(source)
            rules = root / 'pronunciation.json'
            rules.write_text('{"read_hex":"true"}', encoding='utf-8')
            with patch('pronunciation.DEFAULT_RULES_PATH', rules), patch.object(p, 'DEFAULT_RULES_PATH', rules), \
                 patch('authoring.settings.load_model_config', side_effect=AssertionError('must not call model')), \
                 patch.object(p, 'make_backend', side_effect=AssertionError('must not call TTS')):
                with self.assertRaisesRegex(ValueError, 'read_hex'):
                    p.run_pipeline({'pptx': source, 'build': root / 'build', 'notes_mode': 'enhance'})
                self.assertFalse((root / 'build').exists())
                with self.assertRaisesRegex(ValueError, '构建目录'):
                    p.run_pipeline({'pptx': source, 'build': root, 'dry_run': True})


if __name__ == '__main__':
    unittest.main()
