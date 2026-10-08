"""Existing-PPT -> video -> MuseTalk orchestration, with no real model/GPU calls."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pptx import Presentation

import avatar_pip
import ppt2video as p
from authoring.llm import LLMConfig
from authoring.ppt_notes import save_ppt_notes
from tests.test_pipeline_e2e import render_fixture


def fixture(root):
    source = root / "中文 课程.pptx"
    deck = Presentation()
    page = deck.slides.add_slide(deck.slide_layouts[1])
    page.shapes.title.text = "验证课程"
    page.placeholders[1].text = "检查已确认的事实。"
    page.notes_slide.notes_text_frame.text = "原始讲稿。"
    deck.save(source)
    reference = root / "我的 照片.png"
    Image.new("RGB", (40, 40), "blue").save(reference)
    command = root / "配音 命令.txt"
    fake_tts = Path(__file__).with_name("fake_tts.py").resolve()
    command.write_text(f'"{sys.executable}" "{fake_tts}" --out "{{out}}" --text-file "{{text_file}}" --duration 0.24', encoding="utf-8")
    return {"pptx": source, "build": root / "中间 文件", "output": root / "基础 视频.mp4", "stage": "avatar",
            "avatar_ref": reference, "avatar_shape": "rounded", "avatar_pos": "tl", "avatar_size": .22,
            "tts": "cmd", "tts_cmd": "@" + str(command), "tts_ext": "wav", "size": (320, 180),
            "preset": "ultrafast", "lead_in": .08, "lead_out": .08}


class ConvertAvatarContractTests(unittest.TestCase):
    def test_cli_and_typed_api_accept_stage_and_existing_avatar_size_syntax(self):
        args = p.build_parser().parse_args(["课 件.pptx", "--stage", "avatar", "--avatar-ref", "我的 照片.jpg",
            "--avatar-pos", "bl", "--avatar-shape", "rounded", "--avatar-size", "0.3x0.17"])
        self.assertEqual(args.stage, "avatar")
        self.assertEqual(args.avatar_size, "0.3x0.17")
        typed = p.pipeline_args({"stage": "avatar", "avatar_size": .24, "avatar_ref": Path("photo.png")})
        self.assertEqual(typed.avatar_size, "0.24")
        self.assertEqual(p.pipeline_args().stage, "video")

    def test_required_reference_and_output_conflicts_fail_before_model_or_tts(self):
        with tempfile.TemporaryDirectory(prefix="avatar preflight 中文 ") as tmp:
            root = Path(tmp)
            base = fixture(root)
            cases = [dict(base, avatar_ref=None), dict(base, avatar_output=base["output"]),
                     dict(base, avatar_output=Path(base["build"]) / "out.mp4"), dict(base, avatar_size="nan"),
                     dict(base, avatar_size="10000x10000")]
            with patch.object(p, "make_backend", side_effect=AssertionError("TTS must not run")), \
                 patch("authoring.ppt_notes.enhance_ppt_notes", side_effect=AssertionError("LLM must not run")):
                for config in cases:
                    with self.subTest(config=config), self.assertRaises(ValueError):
                        p.run_pipeline(dict(config, notes_mode="enhance"))

    def test_avatar_reference_is_protected_from_main_video_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = fixture(root)
            reference = root / "person.mp4"
            reference.write_bytes(b"existing reference video")
            with self.assertRaises(ValueError):
                p.run_pipeline(dict(config, avatar_ref=reference, output=reference))
            self.assertEqual(reference.read_bytes(), b"existing reference video")

    def test_dry_run_needs_no_avatar_reference_and_never_starts_avatar(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = fixture(root)
            with patch("authoring.workflow._run_avatar_process", side_effect=AssertionError("avatar must not start")), \
                 patch.object(p, "make_backend", side_effect=AssertionError("TTS must not run")):
                result = p.run_pipeline(dict(config, dry_run=True, avatar_ref=None))
            self.assertTrue(result["dry_run"])
            self.assertEqual(result["pptx"], str(Path(config["pptx"]).resolve()))
            self.assertTrue(Path(result["review"]).is_file())
            self.assertNotIn("avatar", result)
            self.assertNotIn("video", result)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class ConvertAvatarPipelineTests(unittest.TestCase):
    def successful_avatar(self, commands):
        def run(argv, log_path, **kwargs):
            commands.append(argv)
            args = avatar_pip.build_parser().parse_args(argv[3:])
            self.assertEqual(args.driver, "musetalk")
            self.assertTrue((Path(args.build) / "timeline.json").is_file())
            self.assertTrue(list((Path(args.build) / "audio").glob("*.wav")))
            Path(log_path).write_text("fake MuseTalk completion\n", encoding="utf-8")
            shutil.copyfile(args.video, args.output)
        return run

    def test_keep_notes_real_video_then_avatar_uses_unicode_paths_and_records_outputs(self):
        with tempfile.TemporaryDirectory(prefix="PPT 数字人 ") as tmp:
            config = fixture(Path(tmp))
            commands = []
            with patch.object(p, "render_deck", side_effect=render_fixture), \
                 patch("authoring.workflow._run_avatar_process", side_effect=self.successful_avatar(commands)), \
                 patch("authoring.ppt_notes.enhance_ppt_notes") as enhance:
                result = p.run_pipeline(config)
            enhance.assert_not_called()
            self.assertEqual(result["status"], "complete")
            self.assertEqual(result["stage"], "avatar")
            self.assertEqual(result["video"], str(Path(config["output"]).resolve()))
            self.assertEqual(result["output"], result["video"])
            self.assertEqual(Path(result["avatar"]).name, "基础 视频_avatar.mp4")
            self.assertTrue(Path(result["avatar"]).is_file())
            self.assertEqual(result["pptx"], str(Path(config["pptx"]).resolve()))
            args = avatar_pip.build_parser().parse_args(commands[0][3:])
            self.assertEqual(args.ref, str(Path(config["avatar_ref"]).resolve()))
            self.assertEqual((args.pos, args.shape, args.size), ("tl", "rounded", "0.22"))
            self.assertEqual(Path(commands[0][0]).name.lower(), "python.exe" if sys.platform == "win32" else Path(sys.executable).name.lower())
            self.assertEqual(json.loads((Path(result["build"]) / "result.json").read_text(encoding="utf-8"))["avatar"], result["avatar"])

    def test_model_notes_copy_is_the_real_render_input_before_avatar(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = fixture(Path(tmp))
            def enhance(source, output, **kwargs):
                saved = save_ppt_notes(source, {1: "模型生成的新讲稿。"}, output)
                return {**saved, "generated_pages": [1], "model": {"model": "test-model"}}
            commands, rendered = [], []
            def render(source, *args):
                rendered.append(Path(source))
                return render_fixture(source, *args)
            with patch.object(p, "render_deck", side_effect=render), \
                 patch("authoring.settings.load_model_config", return_value=LLMConfig(model="test-model")), \
                 patch("authoring.ppt_notes.enhance_ppt_notes", side_effect=enhance), \
                 patch("authoring.workflow._run_avatar_process", side_effect=self.successful_avatar(commands)):
                result = p.run_pipeline(dict(config, notes_mode="enhance"))
            self.assertNotEqual(Path(result["pptx"]), Path(config["pptx"]))
            self.assertEqual(rendered[0], Path(result["pptx"]))
            self.assertEqual(result["source_pptx"], str(Path(config["pptx"]).resolve()))
            self.assertIn("模型生成的新讲稿", Path(result["review"]).read_text(encoding="utf-8"))

    def test_avatar_failure_preserves_video_wav_old_avatar_and_can_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = fixture(Path(tmp))
            avatar = Path(config["output"]).with_name("基础 视频_avatar.mp4")
            avatar.write_bytes(b"previous avatar")
            def fail(argv, log_path, **kwargs):
                Path(log_path).write_text("test GPU failure details", encoding="utf-8")
                raise RuntimeError("test GPU failure details")
            with patch.object(p, "render_deck", side_effect=render_fixture), \
                 patch("authoring.workflow._run_avatar_process", side_effect=fail), self.assertRaisesRegex(RuntimeError, "GPU failure"):
                p.run_pipeline(config)
            build = Path(config["build"])
            failed = json.loads((build / "result.json").read_text(encoding="utf-8"))
            self.assertEqual((failed["status"], failed["stage"], failed["failed_stage"]), ("failed", "avatar", "avatar"))
            self.assertTrue(Path(failed["video"]).is_file())
            self.assertTrue(list((build / "audio").glob("*.wav")))
            self.assertTrue(Path(failed["avatar_log"]).is_file())
            self.assertNotIn("avatar", failed)
            self.assertEqual(avatar.read_bytes(), b"previous avatar")
            cache_before = {str(path): path.stat().st_mtime_ns for path in (build / "tts_cache").glob("*")}
            with patch.object(p, "render_deck", side_effect=render_fixture), \
                 patch("authoring.workflow._run_avatar_process", side_effect=self.successful_avatar([])):
                success = p.run_pipeline(config)
            self.assertEqual(success["status"], "complete")
            self.assertEqual(cache_before, {str(path): path.stat().st_mtime_ns for path in (build / "tts_cache").glob("*")})


if __name__ == "__main__":
    unittest.main()
