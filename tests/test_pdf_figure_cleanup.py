"""PDF page furniture must stay outside the structural figure carried into a PPT."""
import io
from pathlib import Path
import tempfile
import unittest

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation

from authoring.assets import collect_assets
from authoring.figure_reading import _recrop
from authoring.figures import pdf_footer_boxes
from authoring.render import render_deck
from authoring.sources import SourceChunk, SourceDocument


LOGO = (0, 145, 205)
MARKER = (30, 130, 145)
CORE = (146, 457, 1058, 660)


def lecture_page(number=25):
    image = Image.new('RGB', (1278, 720), 'white')
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=20)
    for y in (300, 330, 360, 390, 420):
        draw.rectangle((53, y, 59, y + 6), fill=MARKER)
        draw.text((80, y - 7), 'Source prose describes the coherent interconnect and the DMA request',
                  font=font, fill='black')
    for box, label in (((146, 457, 465, 553), 'DMA controller'),
                       ((146, 560, 463, 659), 'CPU'),
                       ((552, 472, 764, 637), 'Coherent interconnect'),
                       ((865, 504, 1057, 604), 'Main memory')):
        draw.rectangle(box, fill=(190, 237, 244), outline='black', width=2)
        draw.text((box[0] + 12, box[1] + 8), label, font=font, fill='black')
    draw.rectangle((160, 490, 450, 543), fill=(244, 109, 15), outline='black', width=2)
    draw.rectangle((160, 592, 450, 648), fill=(244, 109, 15), outline='black', width=2)
    draw.text((175, 602), 'Data cache @0x9000', font=font, fill='black')
    draw.line((465, 510, 552, 510), fill='black', width=4)
    draw.line((463, 610, 552, 610), fill='black', width=4)
    draw.line((764, 554, 865, 554), fill='black', width=3)
    draw.text((37, 688), str(number), font=ImageFont.load_default(size=14), fill='black')
    for box in ((1060, 672, 1094, 707), (1072, 663, 1106, 698)):
        draw.rectangle(box, outline=LOGO, width=5)
    return image


def contains_pixels(image, expected):
    """Find a complete rectangular sample unchanged, allowing crop padding to vary."""
    first = expected.crop((0, 0, expected.width, 1)).tobytes()
    for y in range(image.height - expected.height + 1):
        row = image.crop((0, y, image.width, y + 1)).tobytes()
        start = row.find(first)
        while start >= 0:
            if start % 3 == 0:
                x = start // 3
                if image.crop((x, y, x + expected.width, y + expected.height)).tobytes() == expected.tobytes():
                    return True
            start = row.find(first, start + 1)
    return False


def colors(image):
    return {color for _count, color in image.convert('RGB').getcolors(image.width * image.height)}


class PDFFigureCleanupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def collect(self, images):
        source = self.root / 'lecture.pdf'
        with fitz.open() as pdf:
            for image in images:
                stream = io.BytesIO()
                image.save(stream, format='PNG')
                page = pdf.new_page(width=image.width, height=image.height)
                page.insert_image(page.rect, stream=stream.getvalue())
            pdf.save(source)
        before = source.read_bytes()
        document = SourceDocument('doc', str(source), 'lecture', sections=[
            SourceChunk(f'doc:s{index:04d}', f'第 {index} 页', 'Technical source facts')
            for index in range(1, len(images) + 1)])
        assets = collect_assets([document], self.root / 'assets', pdf_figures=True)
        self.assertEqual(source.read_bytes(), before)
        return assets

    def test_footer_logo_page_numbers_and_prose_bullets_do_not_enter_crop(self):
        original = lecture_page()
        assets = self.collect([lecture_page(number) for number in (25, 26, 27)])
        figures = [asset for asset in assets if asset.get('figure')]
        self.assertTrue(figures)
        for asset in figures:
            with Image.open(asset['path']) as image:
                self.assertNotIn(LOGO, colors(image))
                self.assertNotIn(MARKER, colors(image))
                self.assertLess(image.height, 300)
                self.assertTrue(contains_pixels(image.convert('RGB'), original.crop(CORE)))
            self.assertLess(asset['figure']['box'][3], 685)
            self.assertGreater(asset['figure']['box'][0], 100)

    def test_single_page_with_separate_footer_logo_and_number_is_also_cleaned(self):
        original = lecture_page()
        assets = self.collect([original])
        figure = next(asset for asset in assets if asset.get('figure'))
        with Image.open(figure['path']) as image:
            self.assertNotIn(LOGO, colors(image))
            self.assertTrue(contains_pixels(image.convert('RGB'), original.crop(CORE)))

    def test_repeated_logo_is_removed_even_when_a_diagram_is_close_to_the_footer(self):
        first, second = lecture_page(25), lecture_page(26)
        ImageDraw.Draw(second).rectangle((865, 504, 1057, 645), fill=(190, 237, 244), outline='black', width=2)
        assets = self.collect([first, second])
        figures = [asset for asset in assets if asset.get('figure')]
        self.assertTrue(figures)
        for asset in figures:
            with Image.open(asset['path']) as image:
                self.assertNotIn(LOGO, colors(image))
                if asset['figure']['page'] == 2:
                    self.assertTrue(contains_pixels(image.convert('RGB'), second.crop((865, 504, 1058, 646))))

    def test_technical_content_connected_to_the_figure_at_bottom_right_is_preserved(self):
        original = lecture_page()
        draw = ImageDraw.Draw(original)
        # A real data/legend node in the same corner must not be treated as branding.
        draw.rectangle((1010, 650, 1125, 705), fill=(200, 245, 180), outline='black', width=2)
        draw.line((1000, 604, 1000, 678, 1010, 678), fill='black', width=3)
        draw.text((1018, 665), '32 bits', font=ImageFont.load_default(size=14), fill='black')
        assets = self.collect([original])
        figures = [asset for asset in assets if asset.get('figure')]
        found = False
        for asset in figures:
            with Image.open(asset['path']) as image:
                found |= contains_pixels(image.convert('RGB'), original.crop((990, 590, 1130, 710)))
        self.assertTrue(found)

    def test_a_lone_unconfirmed_corner_annotation_is_not_erased(self):
        original = lecture_page()
        draw = ImageDraw.Draw(original)
        draw.rectangle((30, 680, 65, 710), fill='white')
        draw.rectangle((1050, 660, 1115, 715), fill='white')
        draw.rectangle((1060, 664, 1110, 708), fill=(200, 245, 180), outline='black')
        draw.text((1065, 674), '32', font=ImageFont.load_default(size=14), fill='black')
        self.collect([original])
        with fitz.open(self.root / 'lecture.pdf') as pdf:
            self.assertEqual(pdf_footer_boxes(pdf)[1], [])

    def test_embedded_footer_logo_is_not_registered_as_a_separate_source_image(self):
        original = lecture_page()
        logo = original.crop((1058, 661, 1109, 711))
        ImageDraw.Draw(original).rectangle((1058, 661, 1109, 711), fill='white')
        source = self.root / 'embedded-logo.pdf'
        with fitz.open() as pdf:
            page = pdf.new_page(width=1278, height=720)
            for image, box in ((original, page.rect), (logo, fitz.Rect(1058, 661, 1109, 711))):
                stream = io.BytesIO()
                image.save(stream, format='PNG')
                page.insert_image(box, stream=stream.getvalue())
            pdf.save(source)
        document = SourceDocument('doc', str(source), 'lecture', sections=[
            SourceChunk('doc:s0001', '第 1 页', 'Technical source facts')])
        assets = collect_assets([document], self.root / 'assets', pdf_figures=True)
        self.assertTrue(assets)
        self.assertTrue(all(asset.get('figure') for asset in assets))
        for asset in assets:
            with Image.open(asset['path']) as image:
                self.assertNotIn(LOGO, colors(image))

    def test_saved_page_context_and_later_recropping_cannot_reintroduce_page_furniture(self):
        assets = self.collect([lecture_page(number) for number in (25, 26, 27)])
        for asset in assets:
            with Image.open(asset['figure']['page_image']) as page:
                self.assertNotIn(LOGO, colors(page))
            _recrop(asset, {'bbox': [0, 0, 1000, 1000]}, self.root / 'recropped')
            with Image.open(asset['path']) as image:
                self.assertNotIn(LOGO, colors(image))
                self.assertNotIn(MARKER, colors(image))

    def test_generated_ppt_embeds_the_clean_figure_with_complete_original_diagram(self):
        original = lecture_page()
        assets = self.collect([original])
        figure = next(asset for asset in assets if asset.get('figure'))
        content = {'title': '共享数据读取', 'layout': 'content', 'slide_type': 'content',
                   'subtitle': '', 'columns': [], 'source_refs': ['doc:s0001'],
                   'bullets': ['DMA请求读取数据', '互连从缓存或主存返回数据'],
                   'notes': '依据来源解释主控制器、互连与内存之间的关系。',
                   'visual': {'kind': 'image', 'asset_id': figure['id'], 'source_refs': ['doc:s0001'],
                              'title': '', 'caption': '共享数据读取结构图'}}
        output = render_deck([content], self.root / 'clean-source.pptx',
                             assets={asset['id']: asset for asset in assets}, template='clean')
        deck = Presentation(output)
        picture = next(shape for shape in deck.slides[0].shapes if shape.name.startswith('Source Image '))
        with Image.open(io.BytesIO(picture.image.blob)) as image:
            self.assertNotIn(LOGO, colors(image))
            self.assertNotIn(MARKER, colors(image))
            self.assertTrue(contains_pixels(image.convert('RGB'), original.crop(CORE)))


if __name__ == '__main__':
    unittest.main()
