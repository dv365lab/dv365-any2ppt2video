import subprocess
import tempfile
import unittest
from pathlib import Path

import avatar_pip as avatar


class AvatarUnitTests(unittest.TestCase):
    def test_hash_covers_file_tail(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "large.bin"
            path.write_bytes(b"x" * (66 * 1024 * 1024) + b"A")
            first = avatar.file_sha1(path)
            with path.open("r+b") as stream:
                stream.seek(-1, 2)
                stream.write(b"B")
            self.assertNotEqual(first, avatar.file_sha1(path))

    def test_windows_command_embedded_quotes(self):
        command = r'"C:\Program Files\Python\python.exe" worker.py --label="two words" "C:\talk files\clip.wav"'
        self.assertEqual(avatar.split_cmd(command, windows=True), [
            r"C:\Program Files\Python\python.exe", "worker.py", "--label=two words",
            r"C:\talk files\clip.wav"])

    def test_windows_command_escaped_quotes(self):
        command = subprocess.list2cmdline(["python", 'print("hello world")', "C:\\with space\\"])
        self.assertEqual(avatar.split_cmd(command, windows=True), ["python", 'print("hello world")', "C:\\with space\\"])

    def test_windows_empty_argument_and_unclosed_quote(self):
        self.assertEqual(avatar.split_cmd('python "" "hello"', windows=True), ["python", "", "hello"])
        with self.assertRaises(ValueError):
            avatar.split_cmd('python "unterminated', windows=True)

    def test_template_file_bom(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "template.txt"
            path.write_text('python "a b.py" {out}', encoding="utf-8-sig")
            self.assertEqual(avatar.load_template("@" + str(path)), 'python "a b.py" {out}')

    def test_position_boundary_is_half_open(self):
        expression = avatar.enable_expr([(0, 1), (2, 3)])
        self.assertNotIn("between", expression)
        self.assertIn("gte(t,0.000000)*lt(t,1.000000)", expression)

    def test_size_validation(self):
        for spec in ("0", "-1", "nan", "inf", "30x40x50"):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                avatar.parse_size(spec, 640, 360, "circle")

    def test_geometry(self):
        self.assertEqual(avatar.parse_size("0.25", 640, 360, "circle"), (160, 160))
        self.assertEqual(avatar.parse_size("161x90", 640, 360, "rect"), (160, 90))
        self.assertEqual(avatar.position_xy("br", 640, 360, 160, 90, 10), (470, 260))

    def test_top_right_and_free_placement_reach_edges_unless_margin_explicit(self):
        for pos in ("tr", "100,0"):
            self.assertEqual(avatar.position_xy(pos, 1920, 1080, 422, 422), (1498, 0))
            self.assertEqual(avatar.position_xy(pos, 1920, 1080, 422, 422, 58), (1440, 58))
        self.assertEqual(avatar.position_xy("br", 1920, 1080, 422, 422), (1440, 600))
        self.assertEqual(avatar.position_xy("tl", 1920, 1080, 422, 422), (58, 58))
        self.assertEqual(avatar.position_xy("99,1", 1080, 1920, 180, 120), (891, 18))

    def test_nine_positions_and_free_placement_respect_window_and_margin(self):
        for pos, x, y in (("tl", 10, 10), ("mc", 240, 135), ("bc", 240, 260),
                          ("100,0", 470, 10), ("25%, 40%", 125, 110)):
            self.assertEqual(avatar.position_xy(pos, 640, 360, 160, 90, 10), (x, y))
        self.assertEqual(len(avatar.POSITIONS), 9)
        for pos in ("-1,0", "100,101", "bad", "0,nan", "1,2,3"):
            with self.assertRaises(ValueError):
                avatar.parse_position(pos)
        self.assertEqual(avatar.plan_segments([
            {"start": 0, "duration": 1}, {"start": 1, "duration": 2, "avatar": "tl"},
            {"start": 3, "duration": 1, "avatar": "off"}], "37,50"),
            [(0, 1, "37,50"), (1, 3, "tl"), (3, 4, None)])

    def test_musetalk_cache_is_independent_of_display_size(self):
        with tempfile.TemporaryDirectory() as folder:
            audio = Path(folder) / "page.wav"
            audio.write_bytes(b"voice")
            driver = avatar.CmdDriver("run {audio} {out}", Path(folder), False)
            driver.name = "musetalk"
            def key(width, legacy=False):
                return avatar.generation_cache_key(driver, audio, None, 1, 25, (width, width), legacy=legacy)
            self.assertEqual(key(200), key(400))
            self.assertNotEqual(key(200, True), key(400, True))
            self.assertNotEqual(key(200), key(200, True))

    def test_intro_outro_default_off(self):
        entries = [{"kind": "intro", "start": 0, "duration": 1},
                   {"slide": 1, "start": 1, "duration": 2},
                   {"kind": "outro", "start": 3, "duration": 1}]
        self.assertEqual(avatar.plan_segments(entries, "br"), [(0, 1, None), (1, 3, "br"), (3, 4, None)])

    def test_timeline_gaps_and_invalid_ranges(self):
        entries = avatar.prepare_timeline([{"slide": 1, "start": 0.2, "duration": 0.3}], 1, 25)
        self.assertEqual([(round(t["start"], 2), round(t["duration"], 2), avatar.avatar_state(t)) for t in entries],
                         [(0, 0.2, "off"), (0.2, 0.3, "on"), (0.5, 0.5, "off")])
        for entries in ([], [{"start": 0, "duration": -1}], [{"start": float("nan"), "duration": 1}],
                        [{"start": 0, "duration": 2}, {"start": 1, "duration": 1}]):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                avatar.prepare_timeline(entries, 3, 25)

    def test_cache_key_tracks_all_generation_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            audio = base / "audio.wav"
            audio.write_bytes(b"audio")
            template = base / "command.txt"
            template.write_text("python worker.py {out}", encoding="utf-8-sig")
            driver = avatar.CmdDriver("@" + str(template), base, False)
            key = avatar.generation_cache_key(driver, audio, None, 1, 25, (64, 64))
            self.assertNotEqual(key, avatar.generation_cache_key(driver, audio, None, 2, 25, (64, 64)))
            self.assertNotEqual(key, avatar.generation_cache_key(driver, audio, None, 1, 30, (64, 64)))
            self.assertNotEqual(key, avatar.generation_cache_key(driver, audio, None, 1, 25, (80, 80)))
            template.write_text("python other.py {out}", encoding="utf-8-sig")
            changed = avatar.CmdDriver("@" + str(template), base, False)
            self.assertNotEqual(key, avatar.generation_cache_key(changed, audio, None, 1, 25, (64, 64)))

    def test_cache_tracks_reference_command_file_and_cwd(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            audio, reference, script = [base / name for name in ("audio.wav", "reference.png", "driver.py")]
            audio.write_bytes(b"audio")
            reference.write_bytes(b"face")
            script.write_text("first version", encoding="utf-8")
            driver = avatar.CmdDriver("python driver.py {out}", base, False)
            first = avatar.generation_cache_key(driver, audio, reference, 1, 25, (64, 64))
            reference.write_bytes(b"changed face")
            second = avatar.generation_cache_key(driver, audio, reference, 1, 25, (64, 64))
            self.assertNotEqual(first, second)
            script.write_text("second version", encoding="utf-8")
            third = avatar.generation_cache_key(driver, audio, reference, 1, 25, (64, 64))
            self.assertNotEqual(second, third)
            driver.cwd = base.parent
            self.assertNotEqual(third, avatar.generation_cache_key(driver, audio, reference, 1, 25, (64, 64)))

    def test_masks_and_rings(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as folder:
            for shape in ("circle", "rounded", "rect"):
                path = Path(folder) / (shape + ".png")
                result = avatar.make_mask(shape, 80, 80, 0.2, path)
                if shape == "rect":
                    self.assertIsNone(result)
                else:
                    with Image.open(result) as image:
                        self.assertEqual(image.getpixel((0, 0)), 0)
                        self.assertEqual(image.getpixel((40, 40)), 255)
                result = avatar.make_ring(shape, 80, 80, 0.2, 4, "#FFFFFF", path)
                with Image.open(result) as image:
                    self.assertEqual(image.getpixel((40, 40))[3], 0)
                    self.assertGreater(image.getpixel((40, 2))[3], 200)


if __name__ == "__main__":
    unittest.main()
