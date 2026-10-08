import argparse
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import avatar_pip as avatar


class AvatarEncodingTests(unittest.TestCase):
    def setUp(self):
        import video_encoding
        previous = set(video_encoding._runtime_failed)
        self.addCleanup(lambda: (video_encoding._runtime_failed.clear(), video_encoding._runtime_failed.update(previous)))

    @staticmethod
    def encoder_choice(mode='auto', **kwargs):
        from video_encoding import EncoderChoice
        return EncoderChoice(codec='libx264' if mode == 'cpu' else 'h264_nvenc', ffmpeg='ffmpeg',
                             mode=mode, crf=kwargs.get('crf', 18),
                             preset=kwargs.get('preset', 'veryfast') if mode == 'cpu' else 'p4',
                             cpu_threads=kwargs.get('cpu_threads', 4), reason='test choice')

    def test_cli_has_explicit_encoder_and_bounded_cpu_threads(self):
        parser = avatar.build_parser()
        args = parser.parse_args(['video.mp4'])
        self.assertEqual(args.video_encoder, 'auto')
        self.assertEqual(args.cpu_threads, 4)
        args = parser.parse_args(['video.mp4', '--video-encoder', 'cpu', '--cpu-threads', '2'])
        self.assertEqual((args.video_encoder, args.cpu_threads), ('cpu', 2))
        for value in ('0', '33', '2.5'):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parser.parse_args(['video.mp4', '--cpu-threads', value])

    def test_all_clip_paths_keep_geometry_frames_and_use_limited_cpu_encoding(self):
        calls = []
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch('avatar_pip.run', side_effect=lambda command, **_: calls.append([str(arg) for arg in command])):
                avatar.loop_source_clip(root / 'photo.png', root / 'image.mp4', 1, 80, 80, 25, False,
                                        frames=7, video_encoder='cpu', cpu_threads=3)
                avatar.loop_source_clip(root / 'ref.mp4', root / 'loop.mp4', 1, 80, 80, 25, False,
                                        frames=7, video_encoder='cpu', cpu_threads=3)
                avatar.normalize_clip(root / 'raw.mp4', root / 'normal.mp4', 1, 80, 80, 25, False,
                                      frames=7, video_encoder='cpu', cpu_threads=3)
                avatar.black_clip(root / 'black.mp4', 1, 80, 80, 25, False,
                                  frames=7, video_encoder='cpu', cpu_threads=3)
        self.assertEqual(len(calls), 4)
        for command in calls:
            self.assertEqual(command[command.index('-frames:v') + 1], '7')
            self.assertEqual(command[command.index('-c:v') + 1], 'libx264')
            self.assertIn('-threads', command)
            for index, token in enumerate(command[:-1]):
                if token in ('-threads', '-filter_threads', '-filter_complex_threads'):
                    self.assertEqual(command[index + 1], '3')
        self.assertIn('-loop', calls[0])
        self.assertIn('-stream_loop', calls[1])
        for command in calls[:3]:
            self.assertIn('scale=80:80:force_original_aspect_ratio=increase,crop=80:80,fps=25', command[command.index('-vf') + 1])
        self.assertIn('tpad=stop_mode=clone:stop_duration=2.000', calls[2][calls[2].index('-vf') + 1])
        self.assertIn('color=black:size=80x80:rate=25', calls[3])

    def test_small_auto_clip_uses_cpu_without_probing_gpu(self):
        calls = []
        with patch('video_encoding.nvenc_available', side_effect=AssertionError('small clips should not probe GPU')):
            with patch('avatar_pip.run', side_effect=lambda command, **_: calls.append([str(arg) for arg in command])):
                avatar.black_clip(Path('small.mp4'), .4, 80, 80, 25, False)
        self.assertEqual(calls[0][calls[0].index('-c:v') + 1], 'libx264')

    def test_all_drivers_share_nvenc_composition_and_preserve_audio_copy(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'avatar').mkdir()
            info = {'width': 640, 'height': 360, 'duration': .4, 'fps': 25}
            for driver in ('static', 'video', 'cmd', 'musetalk'):
                args = SimpleNamespace(driver=driver, chroma=None, fps=25, verbose=False,
                                       preset='medium', crf=20, build=str(root), video_encoder='auto', cpu_threads=2)
                with self.subTest(driver=driver), patch('video_encoding.select_video_encoder', side_effect=self.encoder_choice):
                    with patch('avatar_pip.run') as run:
                        avatar.compose(root / 'main.mp4', root / 'track.mp4', None, None,
                                       [(0, .4, 'br')], root / 'result.mp4', info, 80, 80, 8, args)
                command = [str(item) for item in run.call_args.args[0]]
                self.assertEqual(command[command.index('-c:v') + 1], 'h264_nvenc')
                self.assertEqual(command[command.index('-c:a') + 1], 'copy')
                self.assertIn('0:a?', command)
                self.assertEqual(command[command.index('-t') + 1], '0.400000000')
                self.assertIn('overlay=x=552:y=272', command[command.index('-filter_complex') + 1])
                self.assertEqual(command.count('-threads'), 2)  # Bound both software decoders; NVENC encodes on hardware.
                for index, token in enumerate(command[:-1]):
                    if token in ('-threads', '-filter_threads', '-filter_complex_threads'):
                        self.assertEqual(command[index + 1], '2')

    def test_mid_track_auto_fallback_reencodes_previous_clips_and_locks_cpu(self):
        calls = []
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            reference = root / 'ref.png'
            reference.touch()
            args = SimpleNamespace(ref=str(reference), idle=None, driver='static', force=False, verbose=False,
                                   video_encoder='auto', cpu_threads=3)
            timeline = [{'slide': i + 1, 'start': i * .4, 'duration': .4,
                         'avatar': 'off' if i == 1 else 'on'} for i in range(3)]
            def run(command, **kwargs):
                command = [str(item) for item in command]
                calls.append(command)
                if '-c:v' in command and command[command.index('-c:v') + 1] == 'h264_nvenc' and command[-1].endswith('segment_0001.mp4'):
                    raise RuntimeError('simulated encoder failure')
                Path(command[-1]).write_bytes(b'encoded')
            with patch('video_encoding.select_video_encoder', side_effect=self.encoder_choice), patch('avatar_pip.run', side_effect=run):
                result = avatar.build_track_from_driver(timeline, [], root, args, None, 320, 320, 25)
            self.assertTrue(result.is_file())
            encodes = [(Path(command[-1]).name, command[command.index('-c:v') + 1])
                       for command in calls if '-c:v' in command]
            self.assertEqual(encodes, [('segment_0000.mp4', 'h264_nvenc'), ('segment_0001.mp4', 'h264_nvenc'),
                                       ('segment_0001.mp4', 'libx264'), ('segment_0000.mp4', 'libx264'),
                                       ('segment_0002.mp4', 'libx264')])
            self.assertEqual(calls[-1][calls[-1].index('-c') + 1], 'copy')

    def test_encoder_changes_reuse_raw_model_generation_cache(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            reference, audio = root / 'ref.png', root / 'audio.wav'
            reference.write_bytes(b'image'); audio.write_bytes(b'audio')
            driver = avatar.CmdDriver('fake-driver {out}', root, False)
            generated = []
            def generate(audio, ref, out, duration, fps, size):
                generated.append(out)
                out.write_bytes(b'raw generated media')
            driver.generate = generate
            args = SimpleNamespace(ref=str(reference), idle=None, driver='cmd', force=False, verbose=False,
                                   video_encoder='cpu', cpu_threads=2)
            timeline = [{'slide': 1, 'start': 0, 'duration': .4, 'audio': audio.name, 'has_speech': True}]
            def run(command, **kwargs):
                Path(command[-1]).write_bytes(b'encoded')
            with patch('video_encoding.select_video_encoder', side_effect=self.encoder_choice), patch('avatar_pip.run', side_effect=run), patch('avatar_pip.ffprobe_video', return_value={'duration': .4}):
                avatar.build_track_from_driver(timeline, [], root, args, driver, 320, 320, 25)
                args.video_encoder = 'auto'
                avatar.build_track_from_driver(timeline, [], root, args, driver, 320, 320, 25)
            self.assertEqual(len(generated), 1)
            self.assertEqual(len(list((root / 'avatar_cache').glob('*.mp4'))), 1)


if __name__ == '__main__':
    unittest.main()
