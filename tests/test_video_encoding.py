"""Encoder selection tests never need the live GPU; CPU sample verifies timing."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

import video_encoding as enc
import ppt2video as p


class VideoEncodingTests(unittest.TestCase):
    def setUp(self):
        enc.nvenc_available.cache_clear()
        enc._runtime_failed.clear()

    def test_auto_uses_actual_probe_and_maps_quality_without_cpu_tune(self):
        with patch.object(enc, "nvenc_available", return_value=True) as probe:
            choice = enc.select_video_encoder("auto", crf=21, preset="slow", cpu_threads=3,
                                               size=(1920, 1080), ffmpeg="test ffmpeg")
        probe.assert_called_once_with("test ffmpeg")
        self.assertEqual(choice.codec, "h264_nvenc")
        args = choice.video_args(still_image=True)
        self.assertEqual(args[args.index("-preset") + 1], "p5")
        self.assertEqual(args[args.index("-cq") + 1], "21")
        self.assertNotIn("-crf", args)
        self.assertNotIn("stillimage", args)
        self.assertIn("yuv420p", args)
        self.assertEqual(choice.input_args(), ["-threads", "3"])

    def test_cpu_is_explicit_and_never_probes_gpu(self):
        with patch.object(enc, "nvenc_available", side_effect=AssertionError("no GPU probe")):
            choice = enc.select_video_encoder("cpu", crf=19, preset="fast", cpu_threads=2, ffmpeg="cpu ffmpeg")
        args = choice.video_args(still_image=True)
        self.assertEqual(choice.codec, "libx264")
        self.assertEqual(args[args.index("-crf") + 1], "19")
        self.assertEqual(args[args.index("-threads") + 1], "2")
        self.assertIn("stillimage", args)

    def test_internal_gpu_preset_override_preserves_explicit_gpu_and_cpu_presets(self):
        with patch.object(enc, "nvenc_available", return_value=True):
            fast = enc.select_video_encoder("auto", preset="medium", gpu_preset="p1", ffmpeg="fake")
            pinned = enc.select_video_encoder("auto", preset="p4", gpu_preset="p1", ffmpeg="fake")
            cpu = enc.select_video_encoder("cpu", preset="medium", gpu_preset="p1", ffmpeg="fake")
        self.assertEqual((fast.preset, pinned.preset, cpu.preset), ("p1", "p4", "medium"))
        choices = []
        def factory(choice):
            choices.append(choice)
            return [choice.codec]
        def runner(command, **kwargs):
            if command[0] == "h264_nvenc":
                raise RuntimeError("test NVENC failure")
        with patch.object(enc, "nvenc_available", return_value=True):
            result = enc.run_video_encode(factory, runner=runner, mode="auto", preset="medium", gpu_preset="p1", ffmpeg="fake")
        self.assertEqual([choice.preset for choice in choices], ["p1", "medium"])
        self.assertEqual(result.codec, "libx264")

    def test_unavailable_auto_falls_back_but_forced_nvenc_errors(self):
        with patch.object(enc, "nvenc_available", return_value=False):
            self.assertEqual(enc.select_video_encoder("auto", ffmpeg="fake").codec, "libx264")
            with self.assertRaisesRegex(RuntimeError, "NVENC"):
                enc.select_video_encoder("nvenc", ffmpeg="fake")

    def test_small_frame_and_lossless_preserve_cpu_compatibility(self):
        with patch.object(enc, "nvenc_available", side_effect=AssertionError("probe not needed")):
            self.assertEqual(enc.select_video_encoder("auto", size=(64, 64), ffmpeg="fake").codec, "libx264")
            self.assertEqual(enc.select_video_encoder("auto", crf=0, ffmpeg="fake").codec, "libx264")
            with self.assertRaises(ValueError):
                enc.select_video_encoder("nvenc", size=(64, 64), ffmpeg="fake")

    def test_runtime_failure_retries_cpu_once_and_returns_actual_codec(self):
        commands = []
        def factory(choice):
            return [choice.ffmpeg, *choice.global_args(), *choice.input_args(), "-i", "input.mp4", *choice.video_args(), "out.mp4"]
        def runner(command, **kwargs):
            commands.append(command)
            if "h264_nvenc" in command:
                raise RuntimeError("encoder session unavailable")
        with patch.object(enc, "nvenc_available", return_value=True):
            choice = enc.run_video_encode(factory, runner=runner, mode="auto", ffmpeg="fake", cpu_threads=4)
        self.assertEqual(choice.codec, "libx264")
        self.assertEqual(len(commands), 2)
        self.assertEqual(commands[1][commands[1].index("-filter_complex_threads") + 1], "4")
        self.assertEqual(commands[1][commands[1].index("-c:v") + 1], "libx264")
        self.assertIn("fake", enc._runtime_failed)

    def test_forced_nvenc_never_silently_retries_cpu(self):
        calls = []
        def runner(command, **kwargs):
            calls.append(command)
            raise RuntimeError("GPU unavailable")
        with patch.object(enc, "nvenc_available", return_value=True), self.assertRaisesRegex(RuntimeError, "NVENC"):
            enc.run_video_encode(lambda choice: [choice.ffmpeg, *choice.video_args()], runner=runner, mode="nvenc", ffmpeg="fake")
        self.assertEqual(len(calls), 1)

    def test_probe_is_one_frame_cached_and_hidden(self):
        with patch.object(enc.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertTrue(enc.nvenc_available("probe ffmpeg"))
            self.assertTrue(enc.nvenc_available("probe ffmpeg"))
        self.assertEqual(run.call_count, 1)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("-frames:v") + 1], "1")
        self.assertIn("h264_nvenc", command)
        self.assertEqual(run.call_args.kwargs["timeout"], 15)

    def test_parser_defaults_and_thread_validation(self):
        self.assertEqual(p.pipeline_args().video_encoder, "auto")
        self.assertEqual(p.pipeline_args().cpu_threads, 4)
        for value in (0, 33, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                p.pipeline_args({"cpu_threads": value})


class PPTEncoderRoutingTests(unittest.TestCase):
    def test_body_intro_and_join_all_use_selected_gpu_with_bounded_cpu_workers(self):
        commands = []
        def runner(command, **kwargs):
            commands.append([str(value) for value in command])
            if str(command[0]).endswith("ffprobe") or str(command[0]).endswith("ffprobe.exe"):
                return json.dumps({"streams": [{"codec_type": "video", "duration": ".4"}], "format": {"duration": ".4"}})
            return ""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            Image.new("RGB", (32, 32), "blue").save(root / "frame.png")
            args = p.pipeline_args({"video_encoder": "auto", "cpu_threads": 3, "size": (1920, 1080)})
            timeline = [{"duration": .4, "audio": "audio.wav", "steps": [{"image": "frame.png", "duration": .4}]}]
            with patch.object(enc, "nvenc_available", return_value=True), patch.object(p, "run", side_effect=runner), \
                 patch.object(p, "verify_video_timing"):
                p.compose(timeline, root, root / "body.mp4", args)
                clip, _ = p.normalize_media(root / "source.mp4", "intro", root, args)
                p.join_clips([clip, root / "body.mp4"], root / "joined.mp4", .8, args, [.4, .4])
            encodes = [command for command in commands if "-c:v" in command]
            self.assertEqual(len(encodes), 3)
            self.assertEqual([command[command.index("-preset") + 1] for command in encodes], ["p1", "p4", "p4"])
            for command in encodes:
                self.assertEqual(command[command.index("-c:v") + 1], "h264_nvenc")
                self.assertEqual(command[command.index("-filter_complex_threads") + 1], "3")
                self.assertEqual(command[command.index("-threads") + 1], "3")
                self.assertIn("yuv420p", command)
                self.assertNotIn("-crf", command)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class CPUEncodingTimingTests(unittest.TestCase):
    def test_cpu_composition_keeps_frame_count_audio_and_pixel_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            Image.new("RGB", (96, 54), "red").save(root / "first.png")
            Image.new("RGB", (96, 54), "blue").convert("P").save(root / "second.png")
            p.write_silence(root / "a.wav", .4, False)
            timeline = [{"duration": .4, "audio": "a.wav", "steps": [
                {"image": "first.png", "duration": .16}, {"image": "second.png", "duration": .24}]}]
            args = p.pipeline_args({"size": (96, 54), "fps": 25, "video_encoder": "cpu", "cpu_threads": 2, "preset": "ultrafast"})
            with patch.object(enc, "nvenc_available", side_effect=AssertionError("no real GPU probe")):
                p.compose(timeline, root, root / "out.mp4", args)
            streams = json.loads(p.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", root / "out.mp4"]))["streams"]
            video = next(stream for stream in streams if stream["codec_type"] == "video")
            audio = next(stream for stream in streams if stream["codec_type"] == "audio")
            self.assertEqual(video["nb_frames"], "10")
            self.assertEqual(video["pix_fmt"], "yuv420p")
            self.assertAlmostEqual(float(video["duration"]), .4, places=5)
            self.assertAlmostEqual(float(audio["duration"]), .4, places=3)


if __name__ == "__main__":
    unittest.main()
