import argparse
import json
import tempfile
import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import xml.etree.ElementTree as ET

import ppt2video as p


class PipelineFeatures(unittest.TestCase):
    def test_avatar_tags_are_metadata_not_speech(self):
        seg, skip, dur = p.parse_notes('# [avatar=off]\n[avatar=bl]正文[dur=3]')
        self.assertEqual('正文', ''.join(s.text for s in seg))
        self.assertEqual('bl', p.parse_avatar('# [avatar=off]\n[avatar=bl]正文'))
        self.assertEqual(3, dur)

    def test_explicit_edge_pauses_are_retained(self):
        seg, _, _ = p.parse_notes('[pause=0.3]讲解[pause=0.4]')
        self.assertEqual(['pause', 'text', 'pause'], [s.kind for s in seg])

    def test_windows_command_and_bom_file(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / 'command.txt'
            f.write_text('"C:\\Program Files\\python.exe" "F:\\中文 目录\\go.py" "{out}"', encoding='utf-8-sig')
            self.assertEqual(['C:\\Program Files\\python.exe', 'F:\\中文 目录\\go.py', '{out}'], p.split_command('@' + str(f), windows=True))

    def test_windows_command_escaped_and_embedded_quotes(self):
        args = ['python', 'print("hello world")', 'C:\\with space\\', '--label=two words']
        self.assertEqual(args, p.split_command(subprocess.list2cmdline(args), windows=True))
        self.assertEqual(['python', '--label=two words'], p.split_command('python --label="two words"', windows=True))

    def test_phoneme_fallback_and_escaped_ssml(self):
        patterns = p.build_pron_patterns({'重庆': {'phoneme': 'ch ong 2 q ing 4', 'alphabet': 'sapi', 'text': '重&庆'}, 'UVM': 'U V M'})
        self.assertEqual('重&庆 U V M <', p.apply_pron('重庆 UVM <', patterns))
        body = p.pron_ssml('重庆 UVM <', patterns)
        root = ET.fromstring('<root>' + body + '</root>')
        self.assertEqual('ch ong 2 q ing 4', root.find('phoneme').get('ph'))
        self.assertEqual('重&庆', root.find('phoneme').text)
        self.assertIn('&lt;', body)

    def test_longest_pronunciation_without_recursive_replacement(self):
        pats = p.build_pron_patterns({'重': '轻', '重庆': '山城', '山城': '不应替换'})
        self.assertEqual('山城', p.apply_pron('重庆', pats))

    def test_worker_limits(self):
        self.assertEqual(2, p.worker_count('edge', 12))
        self.assertEqual(8, p.worker_count('cmd', 8))

    def test_subtitles_short_audio_never_exceed_end(self):
        cues = p.align_cues(['一', '二'], ['一', '二'], None, 0.2)
        self.assertLessEqual(cues[-1][1], 0.2)
        self.assertGreater(cues[0][1], cues[0][0])
        self.assertGreaterEqual(cues[1][0], cues[0][1])

    def test_cache_concurrent_same_text_and_corrupt_metadata(self):
        class Fake:
            signature, ext, count = 'fake', 'wav', 0
            def synthesize(self, text, dest):
                self.count += 1
                time.sleep(0.03)
                dest.write_bytes(b'audio')
                return None
        with tempfile.TemporaryDirectory() as td:
            b = Fake()
            with ThreadPoolExecutor(max_workers=4) as pool:
                res = list(pool.map(lambda _: p.tts_cached(b, 'hi', Path(td), False), range(4)))
            self.assertEqual(1, b.count)
            next(Path(td).glob('*.json')).write_text('{broken')
            p.tts_cached(b, 'hi', Path(td), False)
            self.assertEqual(2, b.count)

    def test_invalid_size_rejected(self):
        for s in ['0x0', '321x240', 'abc']:
            with self.assertRaises(argparse.ArgumentTypeError):
                p.parse_size(s)

    def test_shift_timeline_including_steps_cues(self):
        t = [{'start': 0, 'duration': 2, 'steps': [{'start': 0, 'duration': 2}], 'cues': [[0.1, 1.5, '正文']]}]
        out = p.shift_timeline(t, 1.2)
        self.assertEqual(1.2, out[0]['start'])
        self.assertEqual(1.2, out[0]['steps'][0]['start'])
        self.assertEqual(1.3, out[0]['cues'][0][0])
        self.assertEqual(0, t[0]['start'])

    def test_cli_roadmap_flags(self):
        a = p.build_parser().parse_args(['a.pptx', '--intro', 'i.mp4', '--outro', 'o.mp4', '--preset-vertical', '--tts-workers', '2', '--tts', 'azure'])
        self.assertEqual('i.mp4', a.intro)
        self.assertTrue(a.preset_vertical)

    def test_vertical_subtitle_defaults_and_explicit_overrides(self):
        portrait = p.pipeline_args({'preset_vertical': True})
        self.assertEqual((10, 14), (portrait.sub_size, portrait.sub_max_len))
        landscape = p.pipeline_args()
        self.assertEqual((16, 22), (landscape.sub_size, landscape.sub_max_len))
        explicit = p.pipeline_args({'preset_vertical': True, 'sub_size': 16, 'sub_max_len': 22})
        self.assertEqual((16, 22), (explicit.sub_size, explicit.sub_max_len))

    def test_single_silent_page_honors_short_explicit_duration(self):
        with tempfile.TemporaryDirectory() as td:
            slide = p.SlideScript(1, '[dur=0.2]', fixed_dur=.2)
            args = p.pipeline_args()
            with patch.object(p, 'write_silence'):
                _, dur, _, steps = p.build_slide_audio(slide, None, args, Path(td), [])
            self.assertAlmostEqual(.2, dur)
            self.assertEqual([.2], steps)

    def test_malformed_control_tags_raise_instead_of_being_spoken(self):
        for text in ['[pause=-1]text', '[dur=nan]', '[avatar=unknown]']:
            with self.subTest(text=text), self.assertRaises(ValueError):
                p.parse_notes(text)

    def test_publish_supports_build_on_other_volume(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            build, out = base / 'build', base / 'out'
            build.mkdir()
            out.mkdir()
            source, target = build / 'finished.mp4', out / 'video.mp4'
            source.write_bytes(b'new result')
            target.write_bytes(b'old result')
            original = Path.replace
            def volume_guard(src, dst):
                if src.parent != Path(dst).parent:
                    raise OSError('simulated cross-volume rename')
                return original(src, dst)
            with patch.object(Path, 'replace', volume_guard):
                p.publish_file(source, target)
            self.assertEqual(b'new result', target.read_bytes())

    def test_direct_api_rejects_ambiguous_types_before_any_io(self):
        bad_values = [({'dry_run': 'false'}), {'fps': True}, {'fps': 1.5}, {'lead_in': False},
                      {'output': {'name': 'video.mp4'}}, {'size': [320, True]}, {'size': [320]},
                      {'size': [320, 180.0]}, {'voice': None}, {'tts_workers': '2'},
                      {'sub_max_len': '14'}, {'preset_vertical': 1}, {1: 'value'}]
        with patch.object(Path, 'mkdir', side_effect=AssertionError('must not write')):
            for config in bad_values:
                with self.subTest(config=config), self.assertRaises(ValueError):
                    p.run_pipeline(config)
            for config in ['not a mapping', [('fps', 25)], 2]:
                with self.subTest(config=config), self.assertRaises(ValueError):
                    p.pipeline_args(config)

    def test_direct_api_valid_types_paths_and_namespace_are_preserved(self):
        config = {'size': [320, 180], 'lead_in': 1, 'output': Path('out.mp4'), 'dry_run': False}
        args = p.pipeline_args(config)
        self.assertEqual((320, 180), args.size)
        self.assertEqual('out.mp4', args.output)
        self.assertIsInstance(config['output'], Path)
        original = argparse.Namespace(fps=25)
        self.assertEqual(30, p.pipeline_args(original, fps=30).fps)
        self.assertEqual(25, original.fps)
        self.assertEqual((320, 180), p.pipeline_args({'size': '320x180'}).size)
        self.assertIsNone(p.pipeline_args({'output': None, 'max_slides': None}).output)


if __name__ == '__main__':
    unittest.main()
