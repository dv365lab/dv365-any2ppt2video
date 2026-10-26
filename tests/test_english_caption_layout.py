"""Image placement compares the space left after the actual caption wraps."""
import hashlib
from pathlib import Path
import tempfile
import unittest

from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from authoring.render import (_build_builtin, _image_layout, _normalize, builtin_visual_layout,
                              render_deck, validate_page_layout)


class EnglishCaptionLayoutTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        image = self.root / 'timing.png'
        Image.new('RGB', (1747, 607), 'white').save(image)
        self.blob = image.read_bytes()
        self.assets = {'timing': {'id': 'timing', 'path': str(image), 'source_refs': ['source1'],
                                 'sha256': hashlib.sha256(self.blob).hexdigest()}}
        self.page = {'title': 'Request and Acknowledgement Timing', 'layout': 'content', 'subtitle': '',
            'bullets': ['CLK provides a timing reference.', 'REQ rises to initiate the request.',
                        'ACK follows after one clock cycle.', 'Both signals fall to finish the handshake.'],
            'source_refs': ['source1'], 'notes': 'Read the clock, request and acknowledgement together.',
            'visual': {'kind': 'image', 'title': '', 'asset_id': 'timing', 'source_refs': ['source1'],
                'caption': 'Original timing diagram showing the asynchronous handshake protocol between request and acknowledgment signals over the clock cycle'}}

    def picture(self, deck):
        return next(shape for shape in deck.slides[0].shapes if shape.shape_type == MSO_SHAPE_TYPE.PICTURE)

    def test_english_placement_accounts_for_caption_and_preserves_larger_complete_image(self):
        old_layout = builtin_visual_layout(self.page, self.assets)
        self.assertEqual(old_layout[3], 'stack')
        old = self.picture(_build_builtin(_normalize([self.page], self.assets, english_only=True), 'clean', self.assets))
        validate_page_layout(self.page, template='clean', assets=self.assets, english_only=True)
        path = render_deck([self.page], self.root / 'english.pptx', template='clean',
                           assets=self.assets, english_only=True)
        current = self.picture(Presentation(path))
        self.assertGreater(current.width, old.width * 1.2)
        self.assertAlmostEqual(current.width / 914400 * 96, 694, delta=.1)
        self.assertEqual(current.image.blob, self.blob)
        self.assertEqual((current.crop_left, current.crop_right, current.crop_top, current.crop_bottom), (0, 0, 0, 0))
        self.assertLessEqual(abs(current.width * 607 - current.height * 1747), 1747)

    def test_chinese_mode_keeps_legacy_image_placement(self):
        page = {**self.page, 'title': '握手时序', 'notes': '原来的中文讲解。',
                'visual': {**self.page['visual'], 'caption': '原始握手时序图'}}
        before = self.picture(_build_builtin(_normalize([page], self.assets), 'clean', self.assets))
        path = render_deck([page], self.root / 'chinese.pptx', template='clean', assets=self.assets)
        after = self.picture(Presentation(path))
        self.assertEqual(builtin_visual_layout(page, self.assets)[3], 'stack')
        self.assertEqual(tuple(getattr(before, field) for field in ('left', 'top', 'width', 'height')),
                         tuple(getattr(after, field) for field in ('left', 'top', 'width', 'height')))
        self.assertEqual(after.image.blob, self.blob)

    def test_template_inches_and_builtin_pixels_choose_the_same_scaled_layout(self):
        pixels = builtin_visual_layout(self.page, self.assets, english_only=True)
        inches = _image_layout(self.page, tuple(value / 96 for value in (80, 245, 1120, 418)),
            self.assets, side_width=400 / 96, line_height=34 / 96, gap=26 / 96,
            padding=10 / 96, english_only=True)
        self.assertEqual(pixels[3], inches[3])
        for pixel_box, inch_box in zip(pixels[1:3], inches[1:3]):
            for pixel, inch in zip(pixel_box, inch_box):
                self.assertAlmostEqual(pixel, inch * 96)


if __name__ == '__main__':
    unittest.main()
