"""Strict English export audits visible template layers and the final Notes."""
import copy
import hashlib
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches

from authoring.render import render_deck, validate_page_layout


TEMPLATE = Path('F:/BaiduSyncdisk/自媒体素材/PPT模板/PPT-Template-XHS-CN-v5.pptx')


def page(**changes):
    return {'title': 'Read capacity', 'layout': 'content', 'subtitle': '',
            'bullets': ['Track active reads'], 'source_refs': ['source1'],
            'notes': 'Read acceptance describes the active read transactions accepted by an interface.',
            **changes}


class EnglishRenderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def template(self, layer='slide', text='ACME', picture=False):
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = 'Template title'
        slide.placeholders[1].text = 'Template content'
        if picture:
            image = self.root / 'logo.png'
            Image.new('RGB', (40, 20), 'white').save(image)
            shape = slide.shapes.add_picture(str(image), Inches(8), Inches(.1), width=Inches(1))
        else:
            shape = slide.shapes.add_textbox(Inches(8), Inches(.1), Inches(1.5), Inches(.4))
            shape.text = text
        if layer != 'slide':
            target = slide.slide_layout if layer == 'layout' else slide.slide_layout.slide_master
            element = copy.deepcopy(shape._element)
            if picture:
                blip = element.xpath('.//a:blip')[0]
                attribute = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed'
                rel = slide.part.rels[blip.get(attribute)]
                blip.set(attribute, target.part.relate_to(rel.target_part, rel.reltype))
            target.shapes._spTree.insert_element_before(element, 'p:extLst')
            slide.shapes._spTree.remove(shape._element)
        path = self.root / (layer + '-template.pptx')
        deck.save(path)
        return path

    def test_builtin_modes_have_english_notes_provenance_and_editable_text(self):
        for theme in ('clean', 'dark'):
            with self.subTest(theme=theme):
                output = render_deck([page()], self.root / (theme + '.pptx'), template=theme, english_only=True)
                deck = Presentation(output)
                self.assertIn('Read capacity', '\n'.join(shape.text for shape in deck.slides[0].shapes if shape.has_text_frame))
                self.assertIn('# Source: source1', deck.slides[0].notes_slide.notes_text_frame.text)
                self.assertNotIn('来源', deck.slides[0].notes_slide.notes_text_frame.text)

    def test_existing_mode_keeps_chinese_provenance(self):
        output = render_deck([page()], self.root / 'old-mode.pptx')
        self.assertIn('# 来源：source1', Presentation(output).slides[0].notes_slide.notes_text_frame.text)

    def test_user_english_template_is_supported_without_mutation(self):
        template = self.template()
        original = template.read_bytes()
        output = render_deck([page()], self.root / 'english-template.pptx', template=template, english_only=True)
        deck = Presentation(output)
        self.assertIn('ACME', '\n'.join(shape.text for shape in deck.slides[0].shapes if shape.has_text_frame))
        self.assertIn('# Source: source1', deck.slides[0].notes_slide.notes_text_frame.text)
        self.assertEqual(template.read_bytes(), original)

    def test_layout_preflight_supports_strict_english_without_user_notes(self):
        content = page()
        content.pop('notes')
        validate_page_layout(content, english_only=True)
        template = self.template(layer='layout', text='中文品牌')
        with self.assertRaisesRegex(ValueError, '全英文|English'):
            validate_page_layout(content, template=template, english_only=True)

    def test_non_english_generated_text_and_notes_never_replace_existing_output(self):
        output = self.root / 'keep.pptx'
        output.write_bytes(b'existing output')
        for changes in ({'title': '读接受能力'}, {'notes': '这是一段中文讲解。'}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, '全英文|English'):
                render_deck([page(**changes)], output, english_only=True)
            self.assertEqual(output.read_bytes(), b'existing output')
        with self.assertRaisesRegex(ValueError, '全英文|English'):
            render_deck([page()], output, document_title='中文文档标题', english_only=True)
        self.assertEqual(output.read_bytes(), b'existing output')

    def test_unknown_template_chinese_is_rejected_on_every_used_layer(self):
        for layer in ('slide', 'layout', 'master'):
            with self.subTest(layer=layer):
                template = self.template(layer=layer, text='中文品牌')
                original = template.read_bytes()
                output = self.root / (layer + '.pptx')
                with self.assertRaisesRegex(ValueError, '全英文|English'):
                    render_deck([page()], output, template=template, english_only=True)
                self.assertFalse(output.exists())
                self.assertEqual(template.read_bytes(), original)

    def test_unverified_template_images_are_rejected_on_every_used_layer(self):
        for layer in ('slide', 'layout', 'master'):
            with self.subTest(layer=layer):
                template = self.template(layer=layer, picture=True)
                with self.assertRaisesRegex(ValueError, '图片|image'):
                    render_deck([page()], self.root / (layer + '.pptx'), template=template, english_only=True)

    def test_verified_template_image_bytes_are_preserved_on_every_used_layer(self):
        for layer in ('slide', 'layout', 'master'):
            with self.subTest(layer=layer):
                template = self.template(layer=layer, picture=True)
                verified = {hashlib.sha256((self.root / 'logo.png').read_bytes()).hexdigest()}
                validate_page_layout(page(), template=template, english_only=True, verified_english_images=verified)
                output = render_deck([page()], self.root / (layer + '-verified.pptx'), template=template,
                                     english_only=True, verified_english_images=verified)
                self.assertTrue(output.is_file())
                with self.assertRaisesRegex(ValueError, '图片|image'):
                    render_deck([page()], self.root / (layer + '-wrong-hash.pptx'), template=template,
                                english_only=True, verified_english_images={'different image bytes'})

    def test_source_images_cannot_bypass_editable_english_mode_with_template_verification(self):
        image = self.root / 'source.png'
        Image.new('RGB', (40, 20), 'white').save(image)
        item = page(visual={'kind': 'image', 'asset_id': 'source-image', 'caption': 'Read interface',
                            'source_refs': ['source1']})
        with self.assertRaisesRegex(ValueError, '来源图片'):
            render_deck([item], self.root / 'source-image.pptx', assets={'source-image': {'path': str(image)}},
                        english_only=True, verified_english_images={hashlib.sha256(image.read_bytes()).hexdigest()})

    def test_inherited_background_image_also_requires_matching_verification(self):
        template = self.template(layer='master', picture=True)
        deck = Presentation(template)
        master = deck.slides[0].slide_layout.slide_master
        picture = next(shape for shape in master.shapes if shape._element.xpath('.//a:blip'))
        background = OxmlElement('p:bg')
        properties = OxmlElement('p:bgPr')
        fill = OxmlElement('a:blipFill')
        fill.append(copy.deepcopy(picture._element.xpath('.//a:blip')[0]))
        stretch = OxmlElement('a:stretch')
        stretch.append(OxmlElement('a:fillRect'))
        fill.append(stretch)
        properties.append(fill)
        background.append(properties)
        for old in master._element.cSld.xpath('./p:bg'):
            master._element.cSld.remove(old)
        master._element.cSld.insert(0, background)
        master.shapes._spTree.remove(picture._element)
        deck.save(template)
        with self.assertRaisesRegex(ValueError, '图片|image'):
            validate_page_layout(page(), template=template, english_only=True)
        verified = {hashlib.sha256((self.root / 'logo.png').read_bytes()).hexdigest()}
        validate_page_layout(page(), template=template, english_only=True, verified_english_images=verified)

    def test_template_chart_labels_and_number_formats_are_checked(self):
        for foreign_labels in (True, False):
            with self.subTest(foreign_labels=foreign_labels):
                template = self.template()
                deck = Presentation(template)
                data = CategoryChartData()
                data.categories = ['第一季度' if foreign_labels else 'Q1']
                data.add_series('Revenue', (3,))
                chart = deck.slides[0].shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED,
                    Inches(6), Inches(3), Inches(3), Inches(2), data).chart
                if not foreign_labels:
                    chart.value_axis.tick_labels.number_format = '0"万元"'
                deck.save(template)
                with self.assertRaisesRegex(ValueError, '全英文|English'):
                    validate_page_layout(page(), template=template, english_only=True)

    @unittest.skipUnless(TEMPLATE.is_file(), 'Local XHS template required')
    def test_chinese_xhs_template_is_rejected_only_by_english_mode(self):
        original = TEMPLATE.read_bytes()
        with self.assertRaisesRegex(ValueError, '全英文|English'):
            render_deck([page()], self.root / 'xhs-english.pptx', template=TEMPLATE, english_only=True)
        output = render_deck([page()], self.root / 'xhs-original.pptx', template=TEMPLATE)
        deck = Presentation(output)
        self.assertEqual(TEMPLATE.read_bytes(), original)
        self.assertEqual(len(deck.slides), 1)
        self.assertIn('芯片验证日记', '\n'.join(node.text or '' for node in deck.slides[0].slide_layout._element.xpath('.//a:t')))


if __name__ == '__main__':
    unittest.main()
