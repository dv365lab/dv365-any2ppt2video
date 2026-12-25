"""Offline tests: real FFmpeg renders and decoded RGB/frame-count assertions."""
import json
import os
import signal
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

import avatar_pip as avatar

ROOT = Path(__file__).resolve().parents[1]


def command(arguments, **kwargs):
    process = subprocess.Popen([str(x) for x in arguments], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, start_new_session=os.name != "nt", **kwargs)
    try:
        stdout, stderr = process.communicate(timeout=90)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           capture_output=True, timeout=10)
        else:
            os.killpg(process.pid, signal.SIGKILL)
        process.kill()
        process.communicate(timeout=10)
        raise
    return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required")
class AvatarEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="avatar 中文 test ")
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.build = self.folder / "deck_build"
        self.build.mkdir()
        self.main = self.folder / "deck.mp4"
        self.ref = self.folder / "red face.png"
        Image.new("RGB", (80, 80), "red").save(self.ref)

    def make_main(self, duration=2, short_audio=False):
        args = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=320x180:r=25"]
        if short_audio:
            args += ["-f", "lavfi", "-i", "sine=frequency=440:duration=0.4", "-c:a", "aac"]
        args += ["-t", str(duration), "-c:v", "libx264", "-pix_fmt", "yuv420p", self.main]
        result = command(args)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

    def timeline(self, entries):
        (self.build / "timeline.json").write_text(json.dumps(entries), encoding="utf-8")

    def render(self, *extra, expected_code=0, margin="0.03125"):
        out = self.folder / "result.mp4"
        result = command([sys.executable, ROOT / "avatar_pip.py", self.main, "--build", self.build,
                          "--ref", self.ref, "--size", "80", "--border", "0",
                          *(["--margin", margin] if margin is not None else []),
                          "--preset", "ultrafast", "--crf", "10", "-o", out, *extra])
        text = result.stdout.decode(errors="replace") + result.stderr.decode(errors="replace")
        self.assertEqual(result.returncode, expected_code, text)
        return out, text

    def frame(self, video, index):
        result = command(["ffmpeg", "-v", "error", "-i", video, "-vf", f"select=eq(n\\,{index})",
                          "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertEqual(len(result.stdout), 320 * 180 * 3)
        return Image.frombytes("RGB", (320, 180), result.stdout)

    def assert_color(self, frame, xy, channel):
        color = frame.getpixel(xy)
        self.assertGreater(color[channel], 160, (xy, color))
        for other in range(3):
            if other != channel:
                self.assertLess(color[other], 80, (xy, color))

    def test_shapes_page_off_position_and_boundary(self):
        self.make_main()
        self.timeline([{"slide": 1, "start": 0, "duration": 0.8},
                       {"slide": 2, "start": 0.8, "duration": 0.4, "avatar": "off"},
                       {"slide": 3, "start": 1.2, "duration": 0.8, "avatar": "bl"}])
        for shape in ("circle", "rounded", "rect"):
            with self.subTest(shape=shape):
                out, _ = self.render("--shape", shape, "--radius", "0.25")
                first = self.frame(out, 5)
                self.assert_color(first, (270, 130), 0)
                self.assert_color(first, (231, 91), 0 if shape == "rect" else 2)
                hidden = self.frame(out, 20)
                self.assert_color(hidden, (270, 130), 2)
                switched = self.frame(out, 30)
                self.assert_color(switched, (50, 130), 0)
                self.assert_color(switched, (270, 130), 2)
                self.assertAlmostEqual(avatar.probe_duration(out), 2, delta=0.05)

    def test_top_right_touches_edges_and_per_slide_preset_keeps_its_own_margin(self):
        self.make_main(1.2)
        self.timeline([{"slide": 1, "start": 0, "duration": 0.4},
                       {"slide": 2, "start": 0.4, "duration": 0.4, "avatar": "tl"},
                       {"slide": 3, "start": 0.8, "duration": 0.4, "avatar": "tr"}])
        out, _ = self.render("--shape", "rect", "--pos", "tr", margin=None)
        for i in (4, 24):
            frame = self.frame(out, i)
            self.assert_color(frame, (319, 0), 0)
            self.assert_color(frame, (234, 40), 2)
        other = self.frame(out, 14)
        self.assert_color(other, (2, 2), 2)
        self.assert_color(other, (14, 14), 0)

    def test_short_audio_does_not_truncate_video(self):
        self.make_main(short_audio=True)
        self.timeline([{"slide": 1, "start": 0, "duration": 2}])
        out, _ = self.render()
        self.assertAlmostEqual(avatar.probe_duration(out), 2, delta=0.05)
        self.assert_color(self.frame(out, 49), (270, 130), 0)

    def test_dragged_position_and_resized_window_match_rendered_pixels(self):
        self.make_main(0.8)
        self.timeline([{"slide": 1, "start": 0, "duration": 0.8}])
        out, _ = self.render("--size", "0.125", "--pos", "25,75", "--shape", "rect")
        frame = self.frame(out, 4)
        # The 40 px square starts at (75, 100) inside the 10 px margins.
        self.assert_color(frame, (95, 120), 0)
        for point in ((68, 120), (122, 120), (95, 92), (95, 148), (275, 140)):
            self.assert_color(frame, point, 2)

    def test_track_frame_rounding_does_not_accumulate(self):
        self.make_main(0.88)
        self.timeline([{"slide": i + 1, "start": round(i * 0.11, 2), "duration": 0.11} for i in range(8)])
        self.render()
        result = command(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
                          "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", self.build / "avatar/track.mp4"])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(int(result.stdout), 22)

    def test_green_screen_multiplies_shape_alpha(self):
        self.make_main(0.8)
        self.timeline([{"slide": 1, "start": 0, "duration": 0.8}])
        face = Image.new("RGB", (80, 80), (0, 255, 0))
        ImageDraw.Draw(face).rectangle((25, 25, 55, 55), fill="red")
        face.save(self.ref)
        out, _ = self.render("--chroma", "0x00FF00:0.15:0.05")
        frame = self.frame(out, 5)
        self.assert_color(frame, (270, 130), 0)
        self.assert_color(frame, (270, 102), 2)
        self.assert_color(frame, (231, 91), 2)

    def test_cmd_bom_cache_idle_and_off(self):
        self.make_main(1.6)
        audio = self.build / "speech.wav"
        result = command(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                          "sine=frequency=440:duration=0.4", audio])
        self.assertEqual(result.returncode, 0)
        self.timeline([{"slide": i + 1, "start": i * 0.4, "duration": 0.4, "audio": audio.name,
                        "has_speech": i != 1, "avatar": "off" if i == 2 else "on"} for i in range(4)])
        idle = self.folder / "idle.png"
        Image.new("RGB", (80, 80), "lime").save(idle)
        script = self.folder / "fake driver.py"
        calls = self.folder / "calls.txt"
        script.write_text("import pathlib, subprocess, sys\n"
                          f"p=pathlib.Path({str(calls)!r}); p.write_text(p.read_text()+'x' if p.exists() else 'x')\n"
                          "subprocess.run(['ffmpeg','-y','-v','error','-f','lavfi','-i',"
                          "'color=red:s=80x80:r=25','-t','0.4','-pix_fmt','yuv420p',sys.argv[1]],check=True)\n", encoding="utf-8")
        template = self.folder / "template.txt"
        args = [sys.executable, str(script), "{out}"]
        template.write_text(subprocess.list2cmdline(args) if sys.platform == "win32" else __import__('shlex').join(args),
                            encoding="utf-8-sig")
        out, _ = self.render("--driver", "cmd", "--driver-cmd", "@" + str(template), "--idle", str(idle))
        self.assertEqual(calls.read_text(), "x")
        self.assert_color(self.frame(out, 5), (270, 130), 0)
        self.assert_color(self.frame(out, 15), (270, 130), 1)
        self.assert_color(self.frame(out, 25), (270, 130), 2)
        self.assert_color(self.frame(out, 35), (270, 130), 0)
        self.render("--driver", "cmd", "--driver-cmd", "@" + str(template), "--idle", str(idle))
        self.assertEqual(calls.read_text(), "x")

    def test_all_off_copies_video_and_rejects_input_overwrite(self):
        self.make_main(0.8)
        # Rounding the audio duration to a video frame adds a gap, not another page.
        self.timeline([{"slide": 1, "start": 0, "duration": 0.7998, "avatar": "off"}])
        original = self.main.read_bytes()
        out, log = self.render()
        self.assertIn("1 页，关闭小窗 1 页", log)
        self.assertEqual(out.read_bytes(), original)
        self.render("-o", str(self.main), expected_code=1)
        self.assertEqual(self.main.read_bytes(), original)

    def test_full_video_freezes_last_frame_and_respects_intro_outro(self):
        self.make_main(1.6)
        self.timeline([{"kind": "intro", "start": 0, "duration": 0.4},
                       {"slide": 1, "start": 0.4, "duration": 0.8},
                       {"kind": "outro", "start": 1.2, "duration": 0.4}])
        source = self.folder / "short avatar.mp4"
        result = command(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                          "color=red:s=80x80:r=25", "-t", "0.4", "-pix_fmt", "yuv420p", source])
        self.assertEqual(result.returncode, 0)
        out, _ = self.render("--driver", "video", "--avatar-video", str(source), "--border", "4")
        self.assert_color(self.frame(out, 5), (270, 130), 2)
        self.assert_color(self.frame(out, 25), (270, 130), 0)
        self.assert_color(self.frame(out, 35), (270, 130), 2)
        color = self.frame(out, 20).getpixel((270, 92))
        self.assertTrue(all(component > 180 for component in color), color)
        self.assertAlmostEqual(avatar.probe_duration(out), 1.6, delta=0.05)

    def test_failed_driver_never_publishes_cache_or_overwrites_output(self):
        self.make_main(0.4)
        self.timeline([{"slide": 1, "start": 0, "duration": 0.4, "audio": "audio.wav"}])
        (self.build / "audio.wav").write_bytes(b"audio")
        out = self.folder / "result.mp4"
        out.write_bytes(b"existing result")
        script = self.folder / "broken driver.py"
        script.write_text("import pathlib, sys\npathlib.Path(sys.argv[1]).write_bytes(b'not a video')\n", encoding="utf-8")
        args = [sys.executable, str(script), "{out}"]
        template = subprocess.list2cmdline(args) if os.name == "nt" else __import__('shlex').join(args)
        self.render("--driver", "cmd", "--driver-cmd", template, expected_code=1)
        self.assertEqual(out.read_bytes(), b"existing result")
        self.assertFalse(list((self.build / "avatar_cache").glob("*.mp4")))

    def test_corrupt_cache_is_regenerated(self):
        self.make_main(0.4)
        audio = self.build / "audio.wav"
        audio.write_bytes(b"audio")
        self.timeline([{"slide": 1, "start": 0, "duration": 0.4, "audio": audio.name}])
        args = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=red:s=80x80:r=25",
                "-t", "0.4", "-pix_fmt", "yuv420p", "{out}"]
        template = subprocess.list2cmdline(args) if os.name == "nt" else __import__('shlex').join(args)
        self.render("--driver", "cmd", "--driver-cmd", template)
        cache = list((self.build / "avatar_cache").glob("*.mp4"))
        self.assertEqual(len(cache), 1)
        cache[0].write_bytes(b"corrupted")
        out, _ = self.render("--driver", "cmd", "--driver-cmd", template)
        self.assert_color(self.frame(out, 5), (270, 130), 0)
        self.assertGreater(avatar.ffprobe_video(cache[0])["duration"], 0)


if __name__ == "__main__":
    unittest.main()
