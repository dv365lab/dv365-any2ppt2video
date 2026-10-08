"""CPU-only regressions for MuseTalk still-photo staging and FFmpeg encoding."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from PIL import Image

from drivers import musetalk_driver


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class MuseTalkInputRegressionTests(unittest.TestCase):
    def test_corrupted_temporary_mp4_cannot_be_published(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            temporary = root / "temp_ref_audio.mp4"
            temporary.write_bytes(b"broken mp4")
            self.assertIsNone(musetalk_driver.pick_result(root, "v15"))
            with self.assertRaisesRegex(RuntimeError, "输出视频无效"):
                musetalk_driver.validate_video(temporary)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="musetalk_input_")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.stage = self.root / "stage"
        self.stage.mkdir()

    def probe(self, path):
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
             "-show_entries", "stream=codec_name,width,height,r_frame_rate,nb_read_frames",
             "-of", "json", str(path)],
            check=True, capture_output=True, text=True,
        )
        return json.loads(result.stdout)["streams"][0]

    def make_photo(self, size):
        photo = self.root / "参考 photo.png"
        image = Image.new("RGB", size, (197, 83, 41))
        image.putpixel((0, 0), (2, 4, 8))
        image.putpixel((size[0] - 1, size[1] - 1), (224, 223, 222))
        image.save(photo)
        return photo

    def assert_photo_pixels_preserved(self, staged, source):
        decoded = self.root / "decoded.png"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(staged), "-frames:v", "1",
                        "-update", "1", str(decoded)], check=True, capture_output=True)
        with Image.open(source) as original, Image.open(decoded) as frame:
            self.assertEqual(frame.convert("RGB").crop((0, 0, *original.size)).tobytes(),
                             original.convert("RGB").tobytes())
        return decoded

    def test_odd_photo_becomes_one_even_lossless_frame_that_upstream_can_encode(self):
        photo = self.make_photo((319, 239))
        original = photo.read_bytes()
        staged = musetalk_driver.prepare_reference(photo, self.stage)
        self.assertEqual(staged.suffix, ".mkv")
        stream = self.probe(staged)
        self.assertEqual((stream["width"], stream["height"]), (320, 240))
        self.assertEqual(stream["codec_name"], "ffv1")
        self.assertEqual(stream["r_frame_rate"], "25/1")
        self.assertEqual(stream["nb_read_frames"], "1")
        self.assertEqual(photo.read_bytes(), original)
        decoded = self.assert_photo_pixels_preserved(staged, photo)
        frames = self.root / "frames"
        frames.mkdir()
        shutil.copyfile(decoded, frames / "00000000.png")
        encoded = self.root / "temp_ref_audio.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "warning", "-r", "25", "-f", "image2",
             "-i", str(frames / "%08d.png"), "-vcodec", "libx264", "-vf",
             "format=yuv420p", "-crf", "18", str(encoded)],
            check=True, capture_output=True,
        )
        self.assertEqual(self.probe(encoded)["nb_read_frames"], "1")

    def test_even_photo_also_uses_video_branch_without_resizing(self):
        photo = self.make_photo((320, 240))
        staged = musetalk_driver.prepare_reference(photo, self.stage)
        self.assertEqual(staged.suffix, ".mkv")
        stream = self.probe(staged)
        self.assertEqual((stream["width"], stream["height"]), (320, 240))
        self.assertEqual(stream["nb_read_frames"], "1")
        self.assert_photo_pixels_preserved(staged, photo)

    def test_video_reference_is_copied_without_reencoding(self):
        video = self.root / "参考 video.mp4"
        video.write_bytes(b"existing video bytes")
        staged = musetalk_driver.prepare_reference(video, self.stage)
        self.assertEqual(staged.parent, self.stage)
        self.assertEqual(staged.name, "ref.mp4")
        self.assertEqual(staged.read_bytes(), video.read_bytes())

    def test_invalid_photo_fails_before_model_inference(self):
        photo = self.root / "broken.png"
        photo.write_bytes(b"this is not an image")
        with self.assertRaises((ValueError, RuntimeError, subprocess.CalledProcessError, OSError)):
            musetalk_driver.prepare_reference(photo, self.stage)


if __name__ == "__main__":
    unittest.main()
