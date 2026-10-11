"""Subtitle layout must not insert pauses into the narration sent to TTS."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from pptx import Presentation

import ppt2video as p


class RecordingTTS(p.TTSBackend):
    ext = 'wav'

    def __init__(self):
        self.inputs = []

    @property
    def signature(self):
        return 'offline-speech-continuity'

    def synthesize(self, text, out_path):
        self.inputs.append(text)
        out_path.write_bytes(b'offline audio fixture')
        return None


class SpeechContinuityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.backend = RecordingTTS()

    def build(self, text, width=14, patterns=None, backend=None, slide=None):
        slide = slide or p.SlideScript(1, text, segments=[p.Segment('text', text)])
        args = p.pipeline_args(sub_max_len=width, lead_in=0, lead_out=0)
        expected_duration = sum(2.0 if seg.kind == 'text' else seg.pause
                                for seg in slide.segments)
        with patch.object(p, 'to_wav', return_value=2.0), \
             patch.object(p, 'run'), patch.object(p, 'log'), \
             patch.object(p, 'probe_duration', return_value=expected_duration):
            return p.build_slide_audio(slide, backend or self.backend, args,
                                       self.root, patterns or [])

    def test_subtitle_width_does_not_change_complete_tts_input(self):
        text = '我们从发送端开始观察数据一路经过物理链路到达接收端的整个过程。'
        for width in (14, 22, 80):
            with self.subTest(width=width):
                backend = RecordingTTS()
                self.build(text, width, backend=backend)
                # A previous width may already have populated the shared cache.
                self.assertTrue(not backend.inputs or backend.inputs == [text])
        self.assertEqual(len(list((self.root / 'tts_cache').glob('*.wav'))), 1)

    def test_chinese_word_boundaries_do_not_acquire_subtitle_spaces(self):
        examples = (
            ('现在我们先观察这些数据一路经过然后继续观察数据传输过程。', '一路经 过'),
            ('现在我们需要了解当前的编码方式然后继续观察数据传输过程。', '编码方 式'),
        )
        for text, broken in examples:
            with self.subTest(text=text):
                self.build(text)
                self.assertNotIn(broken, self.backend.inputs[-1])
                self.assertEqual(self.backend.inputs[-1], text)

    def test_changing_subtitle_width_reuses_the_same_audio_cache(self):
        text = '同一段完整讲稿可以显示为短字幕或长字幕，改变字幕宽度不应重新请求配音。'
        cache_paths = []
        for width in (14, 22, 80):
            self.build(text, width)
            cache_paths.append(set((self.root / 'tts_cache').glob('*.wav')))
        self.assertEqual(self.backend.inputs, [text])
        self.assertEqual(cache_paths[0], cache_paths[1])
        self.assertEqual(cache_paths[1], cache_paths[2])

    def test_original_english_whitespace_punctuation_and_numbers_survive(self):
        text = 'Keep  two spaces: link width x4, 8.0 GT/s; ratio 128/130.\n然后继续，保持原文。'
        self.build(text, 14)
        self.assertEqual(self.backend.inputs, [text])

    def test_regex_pronunciation_can_span_subtitle_sentence_boundaries(self):
        text = '我们先说明编码方式。下一步计算有效带宽。'
        patterns = p.build_pron_patterns({}, rules={
            'read_hex': False, 'spell_uppercase_acronyms': False,
            'regex_rules': [{'pattern': '编码方式。下一步', 'replacement': '编码方法，接下来'}],
        })
        self.build(text, 14, patterns)
        self.assertEqual(self.backend.inputs, ['我们先说明编码方法，接下来计算有效带宽。'])

    def test_azure_receives_continuous_escaped_ssml_with_phonemes(self):
        text = '重庆的实验系统会读取寄存器然后继续执行下一步，条件是 a < b & c > 3。'
        patterns = p.build_pron_patterns({'重庆': {'phoneme': 'ch ong 2 q ing 4'}},
                                         rules={'spell_uppercase_acronyms': False})
        backend = p.AzureTTS(p.pipeline_args(azure_key='offline-test-key', azure_region='test'))
        bodies = []

        def synthesize(body, out_path):
            bodies.append(body)
            out_path.write_bytes(b'offline azure audio fixture')
            return None

        with patch.object(backend, 'synthesize', side_effect=synthesize):
            for width in (14, 22, 80):
                self.build(text, width, patterns, backend)
        self.assertEqual(bodies, [p.pron_ssml(text, patterns)])
        root = ET.fromstring('<root>' + bodies[0] + '</root>')
        self.assertEqual(''.join(root.itertext()), text)
        self.assertEqual(root.find('phoneme').get('ph'), 'ch ong 2 q ing 4')

    def test_explicit_pause_and_next_keep_separate_speech_and_timing(self):
        text = '先观察发送端的数据。[pause=0.7]然后观察编码方式。[next]最后说明接收端。'
        segments, skip, fixed = p.parse_notes(text)
        slide = p.SlideScript(1, text, skip=skip, fixed_dur=fixed, segments=segments)
        with patch.object(p, 'write_silence') as silence:
            _, duration, cues, steps = self.build(text, slide=slide)
        self.assertEqual(self.backend.inputs,
                         ['先观察发送端的数据。', '然后观察编码方式。', '最后说明接收端。'])
        self.assertEqual(silence.call_args.args[1], .7)
        self.assertEqual(len(steps), 2)
        self.assertAlmostEqual(steps[0], 4.7)
        self.assertAlmostEqual(steps[1], 2.0)
        self.assertAlmostEqual(sum(steps), duration)
        self.assertGreaterEqual(cues[-1][0], 4.7)

    def test_reading_and_synthesizing_never_rewrites_the_source_pptx(self):
        source = self.root / 'source.pptx'
        deck = Presentation()
        page = deck.slides.add_slide(deck.slide_layouts[1])
        page.shapes.title.text = '配音原文'
        text = '数据通过PCIe链路传输。[pause=0.2]然后观察下一段。'
        page.notes_slide.notes_text_frame.text = text
        deck.save(source)
        original = source.read_bytes()
        slide = p.read_slides(source)[0]
        original_segments = [(seg.kind, seg.text, seg.pause) for seg in slide.segments]
        self.build(text, patterns=p.build_pron_patterns({'PCIe': 'P C I E'}), slide=slide)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(slide.raw, text)
        self.assertEqual([(seg.kind, seg.text, seg.pause) for seg in slide.segments], original_segments)

    def test_subtitles_keep_original_words_instead_of_spoken_replacements(self):
        text = '这里通过PCIe访问0x0010地址，然后解释编码方式对有效带宽的影响。'
        patterns = p.build_pron_patterns({'PCIe': 'P C I E'})
        _, _, cues, _ = self.build(text, 14, patterns)
        displayed = ''.join(cue[2] for cue in cues)
        self.assertEqual(displayed, text)
        self.assertNotIn('P C I E', displayed)
        self.assertNotIn('十六进制', displayed)
        self.assertEqual(self.backend.inputs, [p.apply_pron(text, patterns)])

    def test_edge_openai_and_command_backends_share_continuous_input(self):
        text = '这一页我们来理解不同代际采用的编码方式如何影响最终的有效带宽。'
        args = p.pipeline_args(tts_cmd='offline-tts {out}')
        for backend_type in (p.EdgeTTS, p.OpenAICompatTTS, p.CommandTTS):
            with self.subTest(backend=backend_type.__name__):
                backend = backend_type(args)
                inputs = []

                def synthesize(body, out_path):
                    inputs.append(body)
                    out_path.write_bytes(b'offline backend audio fixture')
                    return None

                with patch.object(backend, 'synthesize', side_effect=synthesize):
                    self.build(text, 14, backend=backend)
                self.assertEqual(inputs, [text])


if __name__ == '__main__':
    unittest.main()
