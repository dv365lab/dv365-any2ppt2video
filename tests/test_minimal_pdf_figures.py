"""A slide recorded inside an editor must contribute only its technical diagram."""
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFont

from authoring.assets import collect_assets
from authoring.sources import SourceChunk, SourceDocument
from authoring.sources import _ocr_page
from authoring.figures import detect_figures, crop_figure
from tests.test_pdf_figure_cleanup import contains_pixels


class MinimalPDFFigureTests(unittest.TestCase):
    def test_nearby_code_console_and_prose_do_not_expand_the_diagram(self):
        image = Image.new('RGB', (1280, 720), 'white')
        draw = ImageDraw.Draw(image)
        draw.text((45, 35), 'The need for barriers', fill=(30, 130, 145), font=ImageFont.load_default(size=40))
        draw.text((250, 300), 'Master1', fill=(150, 150, 150), font=ImageFont.load_default(size=20))
        draw.text((250, 390), '//Poll on flag', fill=(150, 150, 150), font=ImageFont.load_default(size=20))
        draw.rectangle((40, 530, 264, 650), fill='black')
        draw.text((50, 540), '>0', fill='white', font=ImageFont.load_default(size=20))
        draw.rectangle((600, 160, 1120, 620), outline=(40, 110, 140), width=3)
        draw.text((620, 210), 'A complete technical explanation inside the frame',
                  fill='black', font=ImageFont.load_default(size=18))
        draw.line((650, 320, 1050, 520), fill=(40, 110, 140), width=3)
        regions = detect_figures(image)
        self.assertEqual(len(regions), 1)
        crop = crop_figure(image, regions[0])
        self.assertGreater(regions[0].box[0], 550)
        self.assertTrue(contains_pixels(crop, image.crop((600, 160, 1121, 621))))

    def test_ocr_of_editor_recording_reads_only_the_slide_canvas(self):
        page = Mock()
        screenshot = Image.new('RGB', (1200, 700), (190, 200, 210))
        ImageDraw.Draw(screenshot).rectangle((220, 100, 1140, 620), fill='white')
        def recognize(blob, *_args):
            with Image.open(io.BytesIO(blob)) as image:
                self.assertEqual(image.size, (920, 520))
                self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
            return 'ACE Transactions'
        with patch('authoring.figures.page_image', return_value=(screenshot, 1)), \
                patch('authoring.figures.slide_canvas_box', return_value=(220, 100, 1140, 620)), \
                patch('authoring.sources._ocr_image', side_effect=recognize):
            self.assertEqual(_ocr_page(page, 'chi_sim+eng', None), 'ACE Transactions')
        page.get_textpage_ocr.assert_not_called()

    def test_editor_sidebar_toolbar_title_and_footer_are_outside_exported_figure(self):
        image = Image.new('RGB', (1200, 700), (190, 200, 210))
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 1199, 55), fill=(210, 210, 210))
        for y in range(80, 630, 80):
            draw.rectangle((20, y, 110, y + 55), fill='white', outline=(140, 140, 140))
            draw.text((25, y + 10), 'Thumbnail', fill='black')
            draw.line((28, y + 32, 103, y + 32), fill=(60, 60, 60), width=2)
            draw.line((28, y + 40, 103, y + 40), fill=(60, 60, 60), width=2)
        draw.rectangle((118, 370, 125, 440), fill=(120, 120, 120))
        draw.rectangle((220, 100, 1140, 620), fill='white')
        draw.text((250, 120), 'Technical slide title', fill=(30, 130, 145), font=ImageFont.load_default(size=30))
        draw.text((250, 170), 'Page introduction, not part of the diagram', fill='black', font=ImageFont.load_default(size=20))
        for x in (310, 580, 850):
            draw.rounded_rectangle((x, 250, x + 200, 390), radius=12, fill=(190, 237, 244), outline='black', width=2)
            draw.text((x + 20, 290), 'Request data', fill='black', font=ImageFont.load_default(size=18))
        draw.line((510, 320, 580, 320), fill='black', width=3)
        draw.line((780, 320, 850, 320), fill='black', width=3)
        draw.text((240, 594), '28', fill='black', font=ImageFont.load_default(size=14))
        draw.rectangle((1070, 575, 1110, 610), outline=(0, 145, 205), width=6)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'editor.pdf'
            with fitz.open() as pdf:
                page = pdf.new_page(width=1200, height=700)
                stream = io.BytesIO(); image.save(stream, format='PNG')
                page.insert_image(page.rect, stream=stream.getvalue())
                pdf.save(source)
            doc = SourceDocument('doc', str(source), 'lecture', sections=[SourceChunk('doc:s0001', '第 1 页', 'Diagram facts')])
            assets = collect_assets([doc], root / 'assets', pdf_figures=True)
            figures = [item for item in assets if item.get('figure')]
            self.assertEqual(len(figures), 1)
            with Image.open(figures[0]['path']) as crop:
                self.assertLess(crop.width, 820)
                self.assertLess(crop.height, 230)
                self.assertTrue(contains_pixels(crop.convert('RGB'), image.crop((310, 250, 1051, 391))))
                self.assertNotIn((0, 145, 205), {color for _count, color in crop.getcolors(crop.width * crop.height)})
