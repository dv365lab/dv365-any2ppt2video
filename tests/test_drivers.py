from __future__ import annotations

import argparse
import importlib.util
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from drivers import duix_driver, latentsync_driver, musetalk_driver, musetalk_runtime
from gpu_verify.make_smoke_build import make_build
from gpu_verify.download_weights import download, parallel_download
from gpu_verify.patch_mmdet_compat import patch_source, OLD, NEW


class DriverTests(unittest.TestCase):
    def test_mmdet_compatibility_patch_is_version_guarded_and_idempotent(self):
        self.assertEqual(patch_source(OLD), NEW)
        self.assertEqual(patch_source(NEW), NEW)
        with self.assertRaises(RuntimeError):
            patch_source("mmcv_maximum_version = 'unknown'")

    def test_yaml_quotes_and_unicode(self):
        text = musetalk_driver.build_yaml(Path('a "quote"/视频.mp4'), Path("音频 file.wav"))
        lines = text.splitlines()
        self.assertEqual(json.loads(lines[1].split(": ", 1)[1]), 'a "quote"/视频.mp4')
        self.assertEqual(json.loads(lines[2].split(": ", 1)[1]), "音频 file.wav")

    def test_no_empty_or_concat_results(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "v15").mkdir()
            (root / "v15/lipsync.mp4").touch()
            (root / "bad_concat.mp4").write_bytes(b"concat")
            self.assertIsNone(musetalk_driver.pick_result(root, "v15"))
            (root / "v15/lipsync.mp4").write_bytes(b"result")
            self.assertEqual(musetalk_driver.pick_result(root, "v15"), root / "v15/lipsync.mp4")

    def test_trusted_checkpoint_rule_is_scoped_and_restored_on_error(self):
        calls = []
        def original(f, **kwargs):
            calls.append((f, kwargs))
        torch = SimpleNamespace(load=original)
        with self.assertRaisesRegex(ValueError, "trigger"):
            with musetalk_runtime.trusted_checkpoint_loading(torch, ["trusted.pth"]):
                torch.load("trusted.pth")
                torch.load("other.pth")
                torch.load(io.BytesIO(b"data"))
                torch.load("trusted.pth", weights_only=True)
                raise ValueError("trigger")
        self.assertIs(torch.load, original)
        self.assertEqual(calls[0][1], {"weights_only": False})
        self.assertEqual(calls[1][1], {})
        self.assertEqual(calls[2][1], {})
        self.assertEqual(calls[3][1], {"weights_only": True})

    def test_windows_extra_arguments_remove_outer_quotes(self):
        args = SimpleNamespace(unet_model="unet.pth", unet_config="config.json", version="v15",
                               ffmpeg_path="C:\\Program Files\\ffmpeg", use_float16=True,
                               extra='--whisper_dir "C:\\Models With Spaces\\whisper"',
                               no_patch_torch_load=True, python=sys.executable, repo=".")
        config, result = Path("task.yaml"), Path("result")
        with patch.object(musetalk_driver.os, "name", "nt"):
            command = musetalk_driver.build_command(args, config, result)
        self.assertIn("C:\\Models With Spaces\\whisper", command)
        self.assertNotIn('"C:\\Models With Spaces\\whisper"', command)

    def test_musetalk_staging_and_runtime_contract(self):
        with tempfile.TemporaryDirectory(prefix="driver_test_") as directory:
            root = Path(directory)
            repo = root / "repo"
            (repo / "scripts").mkdir(parents=True)
            (repo / "scripts/__init__.py").touch()
            (repo / "torch.py").write_text("def load(*args, **kwargs): return kwargs\n", encoding="utf-8")
            code = '''import argparse, json
from pathlib import Path
import torch
p=argparse.ArgumentParser()
p.add_argument('--inference_config')
p.add_argument('--result_dir')
p.add_argument('--version')
a,_=p.parse_known_args()
lines=Path(a.inference_config).read_text().splitlines()
ref=json.loads(lines[1].split(': ',1)[1])
audio=json.loads(lines[2].split(': ',1)[1])
assert str(ref).isascii() and ' ' not in ref
assert Path(ref).read_bytes()==b'reference'
assert Path(audio).read_bytes()==b'audio'
assert torch.load('models/dwpose/dw-ll_ucoco_384.pth')=={'weights_only':False}
assert torch.load('models/face-parse-bisent/resnet18-5c106cde.pth')=={'weights_only':False}
assert torch.load('other.pth')=={}
out=Path(a.result_dir)/a.version/'lipsync.mp4'
out.parent.mkdir(parents=True)
out.write_bytes(b'generated video')
'''
            (repo / "scripts/inference.py").write_text(code, encoding="utf-8")
            audio, ref, out = root / "音频 file.wav", root / "参考 file.mp4", root / "输出 video.mp4"
            audio.write_bytes(b"audio")
            ref.write_bytes(b"reference")
            with patch.object(musetalk_driver, "validate_video") as validate:
                musetalk_driver.main(["--audio", str(audio), "--ref", str(ref), "--out", str(out),
                                      "--repo", str(repo), "--work-dir", str(root)])
                validate.assert_called_once()
            self.assertEqual(out.read_bytes(), b"generated video")
            self.assertFalse(list(root.glob("musetalk_*")))

    def test_latentsync_paths_are_separate_arguments(self):
        args = SimpleNamespace(python="python", config="configs/unet/stage2_512.yaml",
                               checkpoint="checkpoints/latentsync_unet.pt", ref="ref with space.mp4",
                               audio="audio with space.wav", out="out with space.mp4", steps=20,
                               guidance=1.5, seed=42)
        command = latentsync_driver.build_command(args)
        self.assertEqual(command[command.index("--audio_path") + 1], str(Path(args.audio).resolve()))
        self.assertEqual(command[command.index("--video_out_path") + 1], str(Path(args.out).resolve()))
        self.assertEqual(command[command.index("--seed") + 1], "42")

    def test_model_download_resumes_and_checks_hash(self):
        class Response(io.BytesIO):
            status = 206
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.pth"
            path.with_suffix(".pth.part").write_bytes(b"first")
            full = b"firstlast"
            with patch("gpu_verify.download_weights.urlopen", return_value=Response(b"last")) as get:
                download("https://example.invalid/model", path, hashlib.sha256(full).hexdigest(), len(full))
            self.assertEqual(path.read_bytes(), full)
            self.assertEqual(get.call_args.args[0].get_header("Range"), "bytes=5-")
            self.assertFalse(path.with_suffix(".pth.part").exists())

    def test_model_download_hash_mismatch_never_becomes_final(self):
        class Response(io.BytesIO):
            status = 200
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.pth"
            with patch("gpu_verify.download_weights.urlopen", side_effect=lambda *a, **k: Response(b"bad")), \
                 patch("gpu_verify.download_weights.time.sleep"):
                with self.assertRaisesRegex(RuntimeError, "SHA256 mismatch"):
                    download("https://example.invalid/model", path, "0" * 64, 3)
            self.assertFalse(path.exists())

    def test_complete_partial_download_is_recovered_without_http(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.pth"
            path.with_suffix(".pth.part").write_bytes(b"complete")
            with patch("gpu_verify.download_weights.urlopen") as get:
                download("https://example.invalid/model", path, hashlib.sha256(b"complete").hexdigest(), 8)
            get.assert_not_called()
            self.assertEqual(path.read_bytes(), b"complete")

    def test_parallel_model_download_keeps_existing_prefix(self):
        class Response(io.BytesIO):
            status = 206
            headers = {"Content-Range": "bytes 5-8/9"}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.pth"
            prefix = path.with_suffix(".pth.part")
            prefix.write_bytes(b"first")
            with patch("gpu_verify.download_weights.urlopen", return_value=Response(b"last")) as get:
                parallel_download("https://example.invalid/model", path,
                                  hashlib.sha256(b"firstlast").hexdigest(), 9, connections=4)
            self.assertEqual(path.read_bytes(), b"firstlast")
            self.assertEqual(get.call_args.args[0].get_header("Range"), "bytes=5-8")
            self.assertFalse(prefix.exists())

    def test_parallel_model_download_rejects_wrong_range_before_writing(self):
        class Response(io.BytesIO):
            status = 200
            headers = {}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.pth"
            with patch("gpu_verify.download_weights.urlopen", side_effect=lambda *a, **k: Response(b"wrong")), \
                 patch("gpu_verify.download_weights.time.sleep"):
                with self.assertRaisesRegex(RuntimeError, "honor exact Range"):
                    parallel_download("https://example.invalid/model", path, "0" * 64, 5)
            self.assertFalse(path.exists())
            self.assertFalse(list(path.parent.glob("*.range-*")))

    def test_duix_result_stays_in_shared_directory(self):
        shared = Path(tempfile.gettempdir()) / "duix_assets"
        self.assertEqual(duix_driver.result_path(shared, "/assets/results/out.mp4", "/assets"),
                         shared / "results/out.mp4")
        for path in ("../outside.mp4", "/etc/file.mp4", "C:/outside.mp4"):
            with self.assertRaises(ValueError):
                duix_driver.result_path(shared, path, "/assets")

    def test_duix_submit_poll_and_copy_against_local_http_server(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio, ref, out = root / "audio.wav", root / "ref.mp4", root / "out.mp4"
            audio.write_bytes(b"audio")
            ref.write_bytes(b"reference")
            (root / "result.mp4").write_bytes(b"duix video")
            payloads = []
            class Handler(BaseHTTPRequestHandler):
                polls = 0
                def log_message(self, *args): pass
                def reply(self, obj):
                    content = json.dumps(obj).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(content)))
                    self.end_headers()
                    self.wfile.write(content)
                def do_POST(self):
                    self.server.testcase.assertEqual(self.path, "/easy/submit")
                    payloads.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                    self.reply({"code": 10000})
                def do_GET(self):
                    Handler.polls += 1
                    self.reply({"code": 10000, "data": {"status": 1 if Handler.polls == 1 else 2,
                                                         "result": "/assets/result.mp4"}})
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            server.testcase = self
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                duix_driver.generate(audio, ref, out, root, f"http://127.0.0.1:{server.server_port}/easy",
                                     "/assets", timeout=5, poll_interval=0.01)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
            self.assertEqual(out.read_bytes(), b"duix video")
            self.assertTrue(payloads[0]["audio_url"].startswith("/assets/ppt2video_jobs/"))
            self.assertEqual(payloads[0]["pn"], 1)
            self.assertEqual(Handler.polls, 2)

    def test_duix_failure_and_timeout_are_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio, ref = root / "audio.wav", root / "ref.mp4"
            audio.write_bytes(b"audio")
            ref.write_bytes(b"video")
            with patch.object(duix_driver, "request_json", return_value={"code": 9999, "msg": "invalid"}):
                with self.assertRaisesRegex(RuntimeError, "rejected"):
                    duix_driver.generate(audio, ref, root / "out.mp4", root)
            responses = [{"code": 10000}, {"code": 10000, "data": {"status": 3, "msg": "GPU failed"}}]
            with patch.object(duix_driver, "request_json", side_effect=responses):
                with self.assertRaisesRegex(RuntimeError, "GPU failed"):
                    duix_driver.generate(audio, ref, root / "out.mp4", root)
            with patch.object(duix_driver, "request_json", return_value={"code": 10000, "data": {"status": 1}}):
                with self.assertRaises(TimeoutError):
                    duix_driver.generate(audio, ref, root / "out.mp4", root, timeout=.01, poll_interval=.005)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_smoke_helper_real_media_duration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "source.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=400:duration=1",
                            str(audio)], check=True)
            video, build = make_build(audio, root / "smoke", seconds=.4)
            timeline = json.loads((build / "timeline.json").read_text())
            self.assertAlmostEqual(timeline[0]["duration"], .4, places=2)
            actual = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                                    "-of", "default=nw=1:nk=1", str(video)], text=True))
            self.assertLess(abs(actual - .4), .1)


if __name__ == "__main__":
    unittest.main()
