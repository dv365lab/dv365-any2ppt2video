import argparse
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import avatar_pip as avatar


MODEL_ASSETS = (
    "musetalkV15/unet.pth", "musetalkV15/musetalk.json",
    "sd-vae/config.json", "sd-vae/diffusion_pytorch_model.bin",
    "whisper/config.json", "whisper/preprocessor_config.json", "whisper/pytorch_model.bin",
    "dwpose/dw-ll_ucoco_384.pth", "face-parse-bisent/79999_iter.pth",
    "face-parse-bisent/resnet18-5c106cde.pth",
)


class MuseTalkModeTests(unittest.TestCase):
    def test_installed_worker_enables_lazy_session_and_single_shot_can_disable_it(self):
        (self.project / "drivers/musetalk_worker.py").write_bytes(b"worker")
        (self.project / "drivers/musetalk_session.py").write_bytes(b"pipeline")
        driver = self.driver()
        self.assertIsInstance(driver, avatar.MuseTalkSessionDriver)
        self.assertIsNone(driver.client)
        self.args.musetalk_single_shot = True
        self.assertNotIsInstance(self.driver(), avatar.MuseTalkSessionDriver)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="musetalk_mode_")
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name)
        self.repo = self.project / ".gpu-lab" / "MuseTalk"
        self.python = self.repo.parent / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        for path in (self.repo / "scripts/inference.py", self.python,
                     self.project / "drivers/musetalk_driver.py", self.project / "drivers/musetalk_runtime.py"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"installed")
        for relative in MODEL_ASSETS:
            path = self.repo / "models" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"model")
        self.args = argparse.Namespace(musetalk_root=None, musetalk_python=None,
                                      musetalk_work_dir=None, musetalk_version="v15",
                                      musetalk_fp32=False, driver_cmd=None, driver_cwd=None, verbose=False)

    def driver(self):
        return avatar.build_musetalk_driver(self.args, project_root=self.project)

    def test_parser_supports_builtin_musetalk_and_retains_static_default(self):
        parser = avatar.build_parser()
        self.assertEqual(parser.parse_args(["deck.mp4"]).driver, "static")
        args = parser.parse_args(["deck.mp4", "--driver", "musetalk", "--musetalk-root", "custom",
                                  "--musetalk-python", "python", "--musetalk-work-dir", "work",
                                  "--musetalk-version", "v1", "--musetalk-fp32"])
        self.assertEqual(args.driver, "musetalk")
        self.assertTrue(args.musetalk_fp32)

    def test_discovery_and_generation_use_each_page_audio_without_shell(self):
        driver = self.driver()
        self.assertIsInstance(driver, avatar.CmdDriver)
        self.assertEqual(driver.cwd, self.repo.resolve())
        audio = self.project / "配音 第 1 页.wav"
        ref = self.project / "人物 照片.png"
        out = self.project / "口型 输出.mp4"
        out.write_bytes(b"generated")
        with mock.patch.object(avatar, "run") as run:
            driver.generate(audio, ref, out, 3.25, 25, (256, 256))
        command = run.call_args.args[0]
        self.assertEqual(command[0], str(self.python.resolve()))
        for option, value in (("--audio", audio), ("--ref", ref), ("--out", out), ("--repo", self.repo)):
            self.assertEqual(command[command.index(option) + 1], str(value.resolve()))
        self.assertIn("--use-float16", command)
        self.assertEqual(run.call_args.kwargs["cwd"], self.repo.resolve())

    def test_custom_paths_and_full_precision_are_preserved(self):
        custom_python = self.project / "Python with spaces" / "python.exe"
        custom_python.parent.mkdir()
        custom_python.write_bytes(b"python")
        self.args.musetalk_root = str(self.repo)
        self.args.musetalk_python = str(custom_python)
        self.args.musetalk_work_dir = str(self.project / "work")
        self.args.musetalk_fp32 = True
        command = avatar.split_cmd(self.driver().template)
        self.assertEqual(command[0], str(custom_python.resolve()))
        self.assertNotIn("--use-float16", command)
        self.assertEqual(command[command.index("--work-dir") + 1], str(self.project / "work"))

    def test_missing_python_has_configuration_hint(self):
        self.python.unlink()
        with self.assertRaisesRegex(FileNotFoundError, "musetalk-python"):
            self.driver()

    def test_missing_checkout_has_configuration_hint(self):
        (self.repo / "scripts/inference.py").unlink()
        with self.assertRaisesRegex(FileNotFoundError, "musetalk-root"):
            self.driver()

    def test_missing_and_empty_models_fail_before_inference(self):
        for content in (None, b""):
            with self.subTest(content=content):
                model = self.repo / "models/whisper/pytorch_model.bin"
                if content is None:
                    model.unlink()
                else:
                    model.write_bytes(content)
                with self.assertRaisesRegex(FileNotFoundError, "whisper"):
                    self.driver()

    def test_v1_selects_v1_weights(self):
        self.args.musetalk_version = "v1"
        with self.assertRaisesRegex(FileNotFoundError, "musetalk[/\\\\]pytorch_model.bin"):
            self.driver()
        for relative in ("musetalk/pytorch_model.bin", "musetalk/musetalk.json"):
            path = self.repo / "models" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"v1")
        command = avatar.split_cmd(self.driver().template)
        self.assertEqual(command[command.index("--version") + 1], "v1")

    def test_unsafe_staging_path_and_conflicting_cmd_are_rejected(self):
        for path in ("with spaces", "中文"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "musetalk-work-dir"):
                self.args.musetalk_work_dir = str(self.project / path)
                self.driver()
        self.args.musetalk_work_dir = None
        for field in ("driver_cmd", "driver_cwd"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "driver cmd"):
                setattr(self.args, field, "custom")
                self.driver()
            setattr(self.args, field, None)

    def test_model_and_runtime_changes_invalidate_generated_clip_cache(self):
        audio = self.project / "audio.wav"
        audio.write_bytes(b"audio")
        def key():
            return avatar.generation_cache_key(self.driver(), audio, None, 3, 25, (128, 128))
        first = key()
        model = self.repo / "models/musetalkV15/unet.pth"
        model.write_bytes(b"updated model")
        second = key()
        self.assertNotEqual(first, second)
        runtime = self.project / "drivers/musetalk_runtime.py"
        runtime.write_bytes(b"updated runtime")
        self.assertNotEqual(second, key())

    def test_inference_error_is_propagated_without_static_fallback(self):
        with mock.patch.object(avatar, "run", side_effect=RuntimeError("CUDA unavailable")):
            with self.assertRaisesRegex(RuntimeError, "CUDA unavailable"):
                self.driver().generate(self.project / "audio.wav", self.project / "face.png",
                                       self.project / "out.mp4", 2, 25, (128, 128))

    def test_unsupported_reference_is_rejected_before_loading_models(self):
        self.args.ref = str(self.project / "face.webp")
        with self.assertRaisesRegex(ValueError, "PNG.*JPG"):
            self.driver()

    def test_local_caches_reach_child_without_changing_parent_environment(self):
        self.args.musetalk_python = sys.executable
        wrapper = self.project / "drivers/musetalk_driver.py"
        wrapper.write_text(
            "import argparse, json, os\n"
            "from pathlib import Path\n"
            "parser = argparse.ArgumentParser()\n"
            "parser.add_argument('--out')\n"
            "args, _ = parser.parse_known_args()\n"
            "Path(args.out).write_text(json.dumps({key: os.environ.get(key) "
            "for key in ('TORCH_HOME', 'HF_HOME')}))\n", encoding="utf-8")
        expected = {"TORCH_HOME": str(self.repo.parent / "torch-cache"),
                    "HF_HOME": str(self.repo.parent / "hf-cache")}
        for folder in expected.values():
            Path(folder).mkdir()
        inherited = {"TORCH_HOME": "parent-torch-cache", "HF_HOME": "parent-hf-cache"}
        output = self.project / "environment.mp4"
        with mock.patch.dict(os.environ, inherited):
            self.driver().generate(self.project / "audio.wav", self.project / "face.png", output, 2, 25, (64, 64))
            self.assertEqual(json.loads(output.read_text()), expected)
            self.assertEqual({key: os.environ[key] for key in inherited}, inherited)

    def test_absent_local_caches_preserve_existing_environment(self):
        with mock.patch.dict(os.environ, {"TORCH_HOME": "configured-cache"}):
            output = self.project / "out.mp4"
            output.write_bytes(b"generated")
            with mock.patch.object(avatar, "run") as run:
                self.driver().generate(self.project / "audio.wav", self.project / "face.png", output, 2, 25, (64, 64))
            self.assertEqual(run.call_args.kwargs["env"]["TORCH_HOME"], "configured-cache")
            self.assertTrue(run.call_args.kwargs["live"])
            self.assertEqual(os.environ["TORCH_HOME"], "configured-cache")


if __name__ == "__main__":
    unittest.main()
