"""Real FFmpeg regressions for PowerPoint's mixed palette/RGB PNG exports."""
import copy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from PIL import Image

import ppt2video as p


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class MixedSlideImagesTests(unittest.TestCase):
    def _compose_mixed(self, root, different_sizes=False, subtitles=False):
        sizes = [(96, 54), (80, 60), (64, 36)] if different_sizes else [(96, 54)] * 3
        images = [Image.new("RGB", sizes[0], (255, 0, 0)),
                  Image.new("RGB", sizes[1], (0, 255, 0)).convert("P"),
                  Image.new("RGBA" if different_sizes else "RGB", sizes[2], (0, 0, 255, 255) if different_sizes else (0, 0, 255))]
        durations = [.4, .6, .8]
        timeline = []
        offset = 0
        for index, (image, duration) in enumerate(zip(images, durations)):
            image.save(root / f"slide-{index}.png")
            p.write_silence(root / f"audio-{index}.wav", duration, False)
            timeline.append({"duration": duration, "start": offset, "audio": f"audio-{index}.wav",
                             "steps": [{"image": f"slide-{index}.png", "duration": duration, "start": offset}]})
            offset += duration
        before = copy.deepcopy(timeline)
        if subtitles:
            (root / "subs.srt").write_text("1\n00:00:00,080 --> 00:00:00,320\nFIRST\n\n2\n00:00:01,100 --> 00:00:01,700\nTHIRD\n", encoding="utf-8")
        args = p.pipeline_args({"size": (96, 54), "fps": 25, "preset": "ultrafast",
                               "subtitles": subtitles, "sub_font": "Arial", "sub_size": 40})
        output = root / "mixed.mp4"
        p.compose(timeline, root, output, args)
        self.assertEqual(timeline, before, "Compositing must not rewrite canonical timeline image references")
        return output, sizes

    def _assert_complete_frames(self, output):
        info = json.loads(p.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                "-show_entries", "stream=start_time,duration,nb_frames", "-of", "json", output]))["streams"][0]
        self.assertAlmostEqual(float(info["start_time"]), 0, places=5)
        self.assertAlmostEqual(float(info["duration"]), 1.8, places=5)
        self.assertEqual(int(info["nb_frames"]), 45)
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(output), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             check=True, capture_output=True).stdout
        frame_bytes = 96 * 54 * 3
        colors = []
        for frame in range(45):
            offset = frame * frame_bytes + (27 * 96 + 48) * 3
            color = raw[offset:offset + 3]
            colors.append(max(range(3), key=lambda channel: color[channel]))
        self.assertEqual(colors, [0] * 10 + [1] * 15 + [2] * 20,
                         "Every slide/step must occupy its planned frame range, including boundary frames")

    def test_powerpoint_rgb_palette_rgb_does_not_drop_earlier_slides(self):
        with tempfile.TemporaryDirectory(prefix="mixed-png-") as tmp:
            root = Path(tmp)
            output, _ = self._compose_mixed(root)
            self._assert_complete_frames(output)
            with Image.open(root / "slide-1.png") as image:
                self.assertEqual(image.mode, "P", "Do not rewrite source PNGs")

    def test_mixed_dimensions_and_alpha_keep_every_timed_step(self):
        with tempfile.TemporaryDirectory(prefix="mixed-dimensions-") as tmp:
            output, _ = self._compose_mixed(Path(tmp), different_sizes=True)
            self._assert_complete_frames(output)

    def test_subtitle_clock_survives_palette_changes(self):
        with tempfile.TemporaryDirectory(prefix="mixed-subtitles-") as tmp:
            output, _ = self._compose_mixed(Path(tmp), subtitles=True)
            self._assert_complete_frames(output)
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(output), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                                 check=True, capture_output=True).stdout
            frame_bytes = 96 * 54 * 3
            whites = []
            for index in (5, 18, 35):  # 0.20s caption, 0.72s no caption, 1.40s caption
                frame = raw[index * frame_bytes:(index + 1) * frame_bytes]
                whites.append(sum(min(frame[i:i + 3]) > 170 for i in range(0, len(frame), 3)))
            self.assertGreater(whites[0], 0)
            self.assertEqual(whites[1], 0)
            self.assertGreater(whites[2], 0)


if __name__ == "__main__":
    unittest.main()
