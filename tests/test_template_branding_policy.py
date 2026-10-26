import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
import zipfile

from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from authoring.english_template import verify_template_images, verify_template_text
from authoring.render import render_deck
from tests import test_english_template as _fixtures


class TemplateBrandingPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        stream = io.BytesIO()
        Image.new('RGB', (80, 80), 'white').save(stream, 'PNG')
        self.blob = stream.getvalue()
        self.logo = self.root / 'logo.png'
        self.logo.write_bytes(self.blob)

    def template(self, *, brand=True, also_body=False, brand_text=False):
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = 'Example title'
        slide.placeholders[1].text = 'Example body'
        picture = slide.shapes.add_picture(str(self.logo), Inches(8), Inches(.15), width=Inches(.6))
        picture.name = 'BrandLogoCover' if brand else 'Lesson diagram'
        if also_body:
            slide.shapes.add_picture(str(self.logo), Inches(3), Inches(3), width=Inches(3)).name = 'Lesson diagram'
        if brand_text:
            watermark = slide.shapes.add_textbox(Inches(7), Inches(.1), Inches(2), Inches(.3))
            watermark.name = 'HeaderBrandWatermark'
            watermark.text = '全平台同名：芯片验证日记'
        path = self.root / 'template.pptx'
        deck.save(path)
        return path

    def test_explicit_brand_logo_is_preserved_without_asking_model_to_approve_its_language(self):
        template = self.template(brand_text=True)
        original = template.read_bytes()
        client = _fixtures.AuditClient([{'visible_text': '芯片验证日记', 'all_text_english': False}])
        hashes = verify_template_images(template, client, self.root / 'cache', preserve_branding=True)
        self.assertEqual(hashes, {hashlib.sha256(self.blob).hexdigest()})
        self.assertEqual(client.calls, [])
        verify_template_text(template, Mock(), preserve_branding=True)
        page = {'title': 'English lesson', 'layout': 'content', 'subtitle': '', 'bullets': ['English explanation'],
                'columns': [], 'source_refs': ['source1'], 'notes': 'English narration.'}
        output = render_deck([page], self.root / 'output.pptx', template=template,
            english_only=True, verified_english_images=hashes, preserve_template_branding=True)
        saved = Presentation(output)
        self.assertTrue(any(shape.has_text_frame and shape.text=='全平台同名：芯片验证日记'
                            for shape in saved.slides[0].shapes))
        self.assertEqual(template.read_bytes(), original)

    def test_same_logo_bytes_used_as_ordinary_content_still_require_english_audit(self):
        template = self.template(also_body=True)
        client = _fixtures.AuditClient([{'visible_text': '中文正文', 'all_text_english': False}])
        with self.assertRaisesRegex(ValueError, '中文正文'):
            verify_template_images(template, client, self.root / 'cache', preserve_branding=True)
        self.assertEqual(len(client.calls), 1)

    def test_default_strict_api_does_not_implicitly_exempt_branding(self):
        template = self.template(brand_text=True)
        with self.assertRaisesRegex(ValueError, '英文'):
            verify_template_text(template, Mock())

    def test_ordinary_template_text_cannot_use_the_brand_exemption(self):
        template = self.template(brand_text=True)
        deck = Presentation(template)
        footer = deck.slides[0].shapes.add_textbox(Inches(1), Inches(6), Inches(5), Inches(.5))
        footer.name = 'Lesson reminder'
        footer.text = '这是普通正文，不能作为品牌放行'
        deck.save(template)
        with self.assertRaisesRegex(ValueError, '英文'):
            verify_template_text(template, Mock(), preserve_branding=True)

    def test_brand_role_cannot_exempt_new_lesson_text(self):
        template = self.template()
        deck = Presentation(template)
        deck.slides[0].placeholders[1].name = 'FooterBrand'
        deck.save(template)
        page = {'title': 'Lesson', 'layout': 'content', 'subtitle': '', 'columns': [],
                'bullets': ['中文正文'], 'source_refs': ['source1'], 'notes': 'English narration.'}
        with self.assertRaisesRegex(ValueError, 'English|英文'):
            render_deck([page], self.root / 'invalid.pptx', template=template,
                english_only=True, preserve_template_branding=True,
                verified_english_images={hashlib.sha256(self.blob).hexdigest()})

    def test_brand_exemption_never_applies_to_generated_notes(self):
        template = self.template(brand_text=True)
        page = {'title': 'Lesson', 'layout': 'content', 'subtitle': '', 'columns': [],
                'bullets': ['English explanation'], 'source_refs': ['source1'], 'notes': '中文备注'}
        with self.assertRaisesRegex(ValueError, 'English|英文'):
            render_deck([page], self.root / 'invalid-notes.pptx', template=template,
                english_only=True, preserve_template_branding=True,
                verified_english_images={hashlib.sha256(self.blob).hexdigest()})

    def test_replaced_example_text_is_not_mistaken_for_output_body_text(self):
        template = self.template()
        deck = Presentation(template)
        deck.slides[0].shapes.title.text = '这是会被替换的示例标题'
        deck.slides[0].placeholders[1].text = '这是会被替换的示例正文'
        deck.save(template)
        verify_template_text(template, Mock(), preserve_branding=True)

    def test_template_with_empty_notes_master_still_receives_every_pages_notes(self):
        template = self.template()
        deck = Presentation(template)
        notes = deck.slides[0].notes_slide
        notes.notes_text_frame.text = 'Template example notes'
        for shape in list(deck.notes_master.shapes):
            shape.element.getparent().remove(shape.element)
        deck.save(template)
        original = template.read_bytes()
        verify_template_text(template, Mock(), preserve_branding=True)
        for english_only in (False, True):
            with self.subTest(english_only=english_only):
                pages = [{'title': f'Lesson {index}', 'layout': 'content', 'subtitle': '',
                          'bullets': ['English explanation'], 'columns': [], 'source_refs': ['source1'],
                          'notes': f'Detailed English narration for page {index}.'} for index in (1, 2)]
                output = render_deck(pages, self.root / f'notes-{english_only}.pptx', template=template,
                    english_only=english_only, preserve_template_branding=english_only,
                    verified_english_images={hashlib.sha256(self.blob).hexdigest()})
                saved = Presentation(output)
                for page, item in zip(saved.slides, pages):
                    self.assertIn(item['notes'], page.notes_slide.notes_text_frame.text)
                with zipfile.ZipFile(template) as source, zipfile.ZipFile(output) as result:
                    self.assertEqual(source.read('ppt/notesMasters/notesMaster1.xml'),
                                     result.read('ppt/notesMasters/notesMaster1.xml'))
        self.assertEqual(template.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
