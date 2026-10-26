"""English explanation may preserve a registered original figure unchanged."""
import copy
import hashlib
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches

from authoring.render import (_build_builtin, _normalize, _prepare_english_deck,
                              render_deck, validate_page_layout)


class EnglishSourceImageRenderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.image = self.root / 'complete-source.png'
        image = Image.new('RGB', (600, 240), 'white')
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 599, 239), outline='red', width=4)
        font_path = Path('C:/Windows/Fonts/msyh.ttc')
        font = ImageFont.truetype(str(font_path), 28) if font_path.exists() else ImageFont.load_default()
        draw.text((35, 90), '完整结构图：主设备 → 从设备' if font_path.exists() else 'SOURCE FIGURE',
                  fill='black', font=font)
        image.save(self.image)
        self.blob = self.image.read_bytes()
        self.assets = {'figure1': {'id': 'figure1', 'path': str(self.image),
            'sha256': hashlib.sha256(self.blob).hexdigest(), 'source_refs': ['source1']}}
        self.page = {'title': 'Read capacity', 'layout': 'content', 'subtitle': '',
            'bullets': ['The master issues a request.', 'The slave returns the requested data.'],
            'source_refs': ['source1'], 'notes': 'The original figure shows the request and response path.',
            'visual': {'kind': 'image', 'title': '', 'caption': 'The complete source figure with an English explanation.',
                       'asset_id': 'figure1', 'source_refs': ['source1']}}

    def template_with_same_image(self, layer):
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = 'Template title'
        slide.placeholders[1].text = 'Template body'
        picture = slide.shapes.add_picture(str(self.image), Inches(8), Inches(.1), width=Inches(1))
        if layer in ('layout', 'master', 'background'):
            target = slide.slide_layout if layer == 'layout' else slide.slide_layout.slide_master
            element = copy.deepcopy(picture._element)
            blip = element.xpath('.//a:blip')[0]
            attribute = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed'
            rel = slide.part.rels[blip.get(attribute)]
            blip.set(attribute, target.part.relate_to(rel.target_part, rel.reltype))
            if layer == 'background':
                background = OxmlElement('p:bg')
                properties = OxmlElement('p:bgPr')
                fill = OxmlElement('a:blipFill')
                fill.append(copy.deepcopy(blip))
                stretch = OxmlElement('a:stretch')
                stretch.append(OxmlElement('a:fillRect'))
                fill.append(stretch)
                properties.append(fill)
                background.append(properties)
                for old in target._element.cSld.xpath('./p:bg'):
                    target._element.cSld.remove(old)
                target._element.cSld.insert(0, background)
            else:
                target.shapes._spTree.insert_element_before(element, 'p:extLst')
            slide.shapes._spTree.remove(picture._element)
        path = self.root / (layer + '-template.pptx')
        deck.save(path)
        return path

    def test_registered_source_image_is_complete_and_unchanged_with_english_notes(self):
        validate_page_layout(self.page, template='clean', assets=self.assets, english_only=True)
        output = render_deck([self.page], self.root / 'english.pptx', template='clean',
                             assets=self.assets, english_only=True)
        page = Presentation(output).slides[0]
        pictures = [shape for shape in page.shapes if shape.shape_type == MSO_SHAPE_TYPE.PICTURE]
        self.assertEqual(len(pictures), 1)
        picture = pictures[0]
        self.assertEqual(picture.image.blob, self.blob)
        self.assertEqual(picture.image.size, (600, 240))
        self.assertEqual((picture.crop_left, picture.crop_right, picture.crop_top, picture.crop_bottom), (0, 0, 0, 0))
        self.assertLessEqual(abs(picture.width * 240 - picture.height * 600), 600)
        self.assertIn(self.page['notes'], page.notes_slide.notes_text_frame.text)
        self.assertIn('# Source: source1', page.notes_slide.notes_text_frame.text)
        self.assertEqual(self.image.read_bytes(), self.blob)

    def test_unknown_or_unrelated_source_images_are_not_authorized(self):
        cases = [{}, {'figure1': {**self.assets['figure1'], 'source_refs': ['other-source']}},
                 {'figure1': {**self.assets['figure1'], 'sha256': 'stale-bytes'}}]
        for assets in cases:
            with self.subTest(assets=assets), self.assertRaises(ValueError):
                render_deck([self.page], self.root / 'invalid.pptx', assets=assets, english_only=True)
        different = {**self.page, 'source_refs': ['other-source']}
        with self.assertRaises(ValueError):
            render_deck([different], self.root / 'invalid.pptx', assets=self.assets, english_only=True)

    def test_source_allowance_never_authorizes_same_image_in_template_layers(self):
        for layer in ('slide', 'layout', 'master', 'background'):
            with self.subTest(layer=layer):
                template = self.template_with_same_image(layer)
                original = template.read_bytes()
                with self.assertRaisesRegex(ValueError, '图片|image'):
                    render_deck([self.page], self.root / (layer + '.pptx'), template=template,
                                assets=self.assets, english_only=True)
                self.assertEqual(template.read_bytes(), original)

    def test_chinese_generated_caption_is_still_rejected(self):
        page = {**self.page, 'visual': {**self.page['visual'], 'caption': '新增中文解释'}}
        with self.assertRaisesRegex(ValueError, 'English|全英文'):
            render_deck([page], self.root / 'caption.pptx', assets=self.assets, english_only=True)

    def test_crop_stretch_and_off_page_source_images_are_rejected(self):
        for attribute, value in (('crop_left', .1), ('width', Inches(2)), ('left', Inches(-1))):
            with self.subTest(attribute=attribute):
                slides = _normalize([self.page], self.assets, english_only=True)
                deck = _build_builtin(slides, 'clean', self.assets)
                picture = next(shape for shape in deck.slides[0].shapes if shape.shape_type == MSO_SHAPE_TYPE.PICTURE)
                setattr(picture, attribute, value)
                with self.assertRaisesRegex(ValueError, '完整|等比'):
                    _prepare_english_deck(deck, slides, 'clean', self.page['title'], assets=self.assets)

    def test_builtin_exporter_renaming_requires_exact_source_bytes_and_position(self):
        slides = _normalize([self.page], self.assets, english_only=True)
        deck = _build_builtin(slides, 'clean', self.assets)
        picture = next(shape for shape in deck.slides[0].shapes if shape.shape_type == MSO_SHAPE_TYPE.PICTURE)
        picture.name = 'Exporter image object'
        _prepare_english_deck(deck, slides, 'clean', self.page['title'], assets=self.assets)
        picture.left += Inches(.1)
        with self.assertRaisesRegex(ValueError, '图片对象'):
            _prepare_english_deck(deck, slides, 'clean', self.page['title'], assets=self.assets)

    def test_original_chinese_render_keeps_original_behavior(self):
        page = {**self.page, 'title': '读取路径', 'notes': '原来的中文讲解。',
                'visual': {**self.page['visual'], 'caption': '完整原图'}}
        output = render_deck([page], self.root / 'chinese.pptx', assets=self.assets)
        actual = Presentation(output).slides[0]
        self.assertIn('原来的中文讲解。', actual.notes_slide.notes_text_frame.text)
        self.assertIn('# 来源：source1', actual.notes_slide.notes_text_frame.text)
        picture = next(shape for shape in actual.shapes if shape.shape_type == MSO_SHAPE_TYPE.PICTURE)
        self.assertEqual(picture.image.blob, self.blob)


if __name__ == '__main__':
    unittest.main()
