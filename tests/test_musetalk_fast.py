import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock
from PIL import Image

from drivers.musetalk_fast import MaskCache, RawVideoWriter, choose_batch_size, multiscale_face_detection


class FaceDetectionTests(unittest.TestCase):
    def test_cartoon_missed_at_original_resolution_retries_and_maps_back(self):
        cv2 = MagicMock()
        detector = Mock()
        original = detector.get_detections_for_batch
        original.side_effect = [[None], [(239, 134, 412, 384)]]
        frame = Mock(shape=(1254, 1254, 3))
        with multiscale_face_detection(detector, cv2):
            result = detector.get_detections_for_batch([frame])
        self.assertEqual(result, [(468, 263, 807, 752)])
        cv2.resize.assert_called_once_with(frame, (640, 640), interpolation=cv2.INTER_AREA)
        self.assertIs(detector.get_detections_for_batch, original)

    def test_only_misses_retry_and_non_square_boxes_are_clipped(self):
        cv2 = MagicMock()
        detector = Mock()
        box = (10, 20, 30, 40)
        detector.get_detections_for_batch.side_effect = [[box, None], [None], [(-1, 54, 192, 220)]]
        frame = Mock(shape=(720, 1280, 3))
        with multiscale_face_detection(detector, cv2):
            result = detector.get_detections_for_batch([frame, frame])
        self.assertEqual(result, [box, (0, 180, 640, 720)])
        self.assertEqual([c.args[1] for c in cv2.resize.call_args_list], [(640, 360), (384, 216)])

    def test_missing_face_explains_upstream_empty_average_and_restores_detector(self):
        cv2 = MagicMock()
        detector = Mock()
        original = detector.get_detections_for_batch
        original.return_value = [None]
        with self.assertRaisesRegex(ValueError, "未检测到人脸"):
            with multiscale_face_detection(detector, cv2):
                result = detector.get_detections_for_batch([Mock(shape=(384, 384, 3))])
                self.assertEqual(result, [None])
                offsets = [1 for box in result if box is not None]
                sum(offsets) / len(offsets)
        self.assertIs(detector.get_detections_for_batch, original)
        self.assertEqual(cv2.resize.call_count, 1)

    def test_normal_detections_do_not_resize_or_hide_unrelated_errors(self):
        detector, cv2 = Mock(), MagicMock()
        detector.get_detections_for_batch.return_value = [(11, 7, 48, 94)]
        with self.assertRaisesRegex(ZeroDivisionError, "unrelated"):
            with multiscale_face_detection(detector, cv2):
                self.assertEqual(detector.get_detections_for_batch([Mock()]), [(11, 7, 48, 94)])
                raise ZeroDivisionError("unrelated")
        cv2.resize.assert_not_called()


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
