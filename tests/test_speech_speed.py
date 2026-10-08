"""Speech speed contracts and real, offline FFmpeg audio/video timing checks."""
import array
import contextlib
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from pptx import Presentation

import materials2video as materials
import ppt2video as p
from tests.test_pipeline_e2e import render_fixture


class SpeechSpeedContractTests(unittest.TestCase):
    def test_cli_and_api_default_to_standard_and_accept_fast(self):
        self.assertEqual(p.pipeline_args().speech_speed, 1.0)
        for speed in (1.0, 1.1):
            self.assertEqual(p.pipeline_args(speech_speed=speed).speech_speed, speed)
            args = p.build_parser().parse_args(['deck.pptx', '--speech-speed', str(speed)])
            self.assertEqual(args.speech_speed, speed)

    def test_invalid_speeds_fail_before_io(self):
        for speed in (0, -1, 1.2, float('nan'), float('inf'), True, '1.1', None):
            with self.subTest(speed=speed), patch.object(Path, 'mkdir', side_effect=AssertionError('no writes')):
                with self.assertRaisesRegex(ValueError, 'speech_speed'):
                    p.run_pipeline(speech_speed=speed)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            p.build_parser().parse_args(['--speech-speed', '1.2'])

    def test_materials_forwards_selection_and_preserves_json_default(self):
        for speed in (1.0, 1.1):
            args = materials.build_parser().parse_args(['source.md', '--speech-speed', str(speed)])
            options = materials.workflow_options(args)
            self.assertEqual(options['video_options']['speech_speed'], speed)
            self.assertNotIn('speech_speed', options['avatar_options'])
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'options.json'
            config.write_text('{"speech_speed": 1.1}', encoding='utf-8')
            args = materials.build_parser().parse_args(['source.md', '--video-options', str(config)])
            self.assertEqual(materials.workflow_options(args)['video_options']['speech_speed'], 1.1)

    def test_word_times_scale_without_mutating_cached_boundaries(self):
        words = [p.Word(.55, 1.65, '第一句'), p.Word(2.2, 3.3, '第二句')]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            slide = p.SlideScript(1, '', segments=[p.Segment('text', '第一句。第二句。')])
            args = p.pipeline_args(speech_speed=1.1, lead_in=.2, lead_out=.3, sub_max_len=4)
            with patch.object(p, 'tts_cached', return_value=(root / 'cached.wav', words, True)), \
                 patch.object(p, 'to_wav', return_value=4.0), patch.object(p, 'run'), \
                 patch.object(p, 'probe_duration', return_value=4.52), \
                 patch.object(p, 'align_cues', wraps=p.align_cues) as align:
                _, duration, cues, steps = p.build_slide_audio(slide, None, args, root, [])
            adjusted = align.call_args.args[2]
            self.assertAlmostEqual(adjusted[0].start, .5)
            self.assertAlmostEqual(adjusted[0].end, 1.5)
            self.assertAlmostEqual(adjusted[1].start, 2.0)
            self.assertEqual(words[0].start, .55)
            self.assertEqual(words[1].end, 3.3)
            self.assertAlmostEqual(cues[0][0], .7)
            self.assertAlmostEqual(sum(steps), duration)

    def test_estimate_scales_speech_but_preserves_pauses_and_minimum(self):
        slide = p.SlideScript(1, '', segments=[p.Segment('text', '一' * 44), p.Segment('pause', pause=2)])
        self.assertAlmostEqual(p.estimate_seconds(slide, p.pipeline_args(speech_speed=1.1)), 13.3)
        slide.fixed_dur = 20
        self.assertEqual(p.estimate_seconds(slide, p.pipeline_args(speech_speed=1.1)), 20)


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
class SpeechSpeedFFmpegTests(unittest.TestCase):
    def test_fast_audio_shortens_duration_without_changing_pitch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'tone.wav'
            p.run(['ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i',
                   'sine=frequency=440:duration=4.4:sample_rate=48000', source])
            standard, fast = root / 'standard.wav', root / 'fast.wav'
            normal_duration = p.to_wav(source, standard, False)
            fast_duration = p.to_wav(source, fast, False, speech_speed=1.1)
            self.assertAlmostEqual(normal_duration / 1.1, fast_duration, delta=.02)
            with wave.open(str(fast), 'rb') as audio:
                self.assertEqual((audio.getframerate(), audio.getnchannels()), (48000, 2))
                samples = array.array('h', audio.readframes(audio.getnframes()))
            channel = samples[48000:144000:2]  # One second away from filter edges.
            rising = sum(a <= 0 < b for a, b in zip(channel, channel[1:]))
            self.assertAlmostEqual(rising, 440, delta=1)

    def test_video_subtitles_steps_and_cached_audio_follow_speed_changes(self):
        with tempfile.TemporaryDirectory(prefix='speech speed ') as tmp:
            root = Path(tmp)
            deck = Presentation()
            for notes in ('第一段讲解。[pause=0.2][next]第二段讲解。', '[dur=0.4]'):
                slide = deck.slides.add_slide(deck.slide_layouts[1])
                slide.shapes.title.text = '语速测试'
                slide.notes_slide.notes_text_frame.text = notes
            source = root / 'deck.pptx'
            deck.save(source)
            command = root / 'tts.txt'
            fake = Path(__file__).with_name('fake_tts.py').resolve()
            command.write_text(f'"{sys.executable}" "{fake}" --out "{{out}}" --text-file "{{text_file}}" --duration 2.2', encoding='utf-8')
            config = dict(pptx=source, build=root / 'build', output=root / 'video.mp4',
                          tts='cmd', tts_cmd='@' + str(command), tts_ext='wav',
                          size=(320, 180), preset='ultrafast', video_encoder='cpu',
                          lead_in=.08, lead_out=.12, subtitles=True)
            durations, first_steps = [], []
            for speed in (1.0, 1.1, 1.0):
                cache_guard = (contextlib.nullcontext() if not durations else
                               patch.object(p.CommandTTS, 'synthesize', side_effect=AssertionError('cache miss')))
                with cache_guard, patch.object(p, 'render_deck', side_effect=render_fixture):
                    result = p.run_pipeline(config, speech_speed=speed)
                timeline = json.loads(Path(result['timeline']).read_text(encoding='utf-8'))
                durations.append(result['duration'])
                first_steps.append(timeline[0]['steps'][0]['duration'])
                self.assertEqual(timeline[1]['duration'], .4)
                self.assertAlmostEqual(timeline[1]['start'], timeline[0]['duration'], places=5)
                self.assertAlmostEqual(p.probe_duration(Path(result['output'])), result['duration'], delta=.041)
                self.assertAlmostEqual(p.probe_duration(root / 'build/audio/slide_001_00.wav'), 2.2 / speed, delta=.02)
                srt = Path(result['srt']).read_text(encoding='utf-8')
                for page in timeline:
                    self.assertAlmostEqual(sum(step['duration'] for step in page['steps']), page['duration'], places=5)
                    self.assertAlmostEqual(p.probe_duration(root / 'build' / page['audio']), page['duration'], places=5)
                    for start, end, text in page['cues']:
                        self.assertGreaterEqual(start, page['start'])
                        self.assertLessEqual(end, page['start'] + page['duration'])
                        self.assertIn(p.fmt_srt_time(start), srt)
                        self.assertIn(text, srt)
                wav = root / 'build/audio/slide_001.wav'
                digest = hashlib.sha256(wav.read_bytes()).hexdigest()
                if len(durations) == 1:
                    original = digest
                elif len(durations) == 3:
                    self.assertEqual(digest, original)
            self.assertAlmostEqual(durations[0] - durations[1], .4, delta=.041)
            self.assertAlmostEqual(first_steps[0] - first_steps[1], .2, delta=.02)
            self.assertEqual(durations[0], durations[2])


if __name__ == '__main__':
    unittest.main()
