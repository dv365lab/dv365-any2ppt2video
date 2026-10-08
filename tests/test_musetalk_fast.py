import tempfile
import unittest
from pathlib import Path
from PIL import Image

from drivers.musetalk_fast import MaskCache, RawVideoWriter, choose_batch_size


class MuseTalkFastTests(unittest.TestCase):
    def test_photo_mask_is_computed_once_and_changes_invalidate_it(self):
        cache = MaskCache(max_entries=2)
        calls = []
        def compute():
            calls.append(1)
            return Image.new("L", (8, 8), 255)
        image = Image.new("RGB", (8, 8), "red")
        first = cache.get(image, (1, 2, 3), compute)
        self.assertIs(cache.get(image.copy(), (1, 2, 3), compute), first)
        self.assertEqual(len(calls), 1)
        cache.get(image, (2, 2, 3), compute)
        cache.get(Image.new("RGB", (8, 8), "blue"), (1, 2, 3), compute)
        self.assertEqual(len(calls), 3)
        self.assertLessEqual(len(cache.entries), 2)

    def test_batch_size_uses_available_memory_and_reserves_headroom(self):
        self.assertEqual(choose_batch_size(32, 25), 32)
        self.assertEqual(choose_batch_size(16, 13), 16)
        self.assertEqual(choose_batch_size(8, 6), 8)

    def test_raw_frames_encode_directly_without_png_files(self):
        import json
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "clip.mp4"
            writer = RawVideoWriter(output, 64, 48, 25, encoder="libx264")
            for i in range(10):
                writer.write(bytes([i * 10, 60, 120]) * (64 * 48))
            writer.close()
            data = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-count_frames",
                "-show_entries", "stream=width,height,nb_read_frames,r_frame_rate", "-of", "json", output]))
            self.assertEqual(data["streams"][0]["nb_read_frames"], "10")
            self.assertEqual(list(Path(tmp).glob("*.png")), [])


if __name__ == "__main__":
    unittest.main()
