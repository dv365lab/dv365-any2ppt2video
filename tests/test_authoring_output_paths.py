import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from authoring.output_paths import reserve_output, safe_title


class OutputPathTests(unittest.TestCase):
    def test_title_is_windows_safe_and_keeps_chinese(self):
        self.assertEqual(safe_title('芯片为什么需要AXI：从CPU读数'), '芯片为什么需要AXI：从CPU读数')
        self.assertNotIn('/', safe_title('A/B: C?'))
        self.assertNotEqual(safe_title('CON'), 'CON')
        self.assertTrue(safe_title('...   '))
        self.assertLessEqual(len(safe_title('长' * 200)), 90)

    def test_video_collision_also_reserves_a_new_ppt_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / '课程.mp4'
            old.write_bytes(b'old video')
            output = reserve_output(root / '课程.pptx', root / 'job', 'new')
            self.assertEqual(output.name, '课程 (2).pptx')
            self.assertEqual(old.read_bytes(), b'old video')

    def test_distinct_jobs_cannot_claim_same_title_even_before_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def allocate(index):
                return reserve_output(root / '课程.pptx', root / f'job{index}', str(index))
            with ThreadPoolExecutor(max_workers=2) as pool:
                paths = list(pool.map(allocate, range(2)))
            self.assertEqual(len(set(paths)), 2)

    def test_same_job_can_resume_its_claim_without_allocating_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            desired, work = root / '课程.pptx', root / 'job'
            first = reserve_output(desired, work, 'same')
            first.write_bytes(b'generated')
            resumed = reserve_output(desired, work, 'same', resume=first)
            self.assertEqual(first, resumed)
            changed = reserve_output(desired, work, 'different')
            self.assertNotEqual(first, changed)


if __name__ == '__main__':
    unittest.main()
