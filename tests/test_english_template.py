"""Template images require evidence of English-only visible text before export."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from PIL import Image

from authoring.english_template import verify_template_images
from authoring.llm import LLMConfig, LLMError


def picture(color='white', format='PNG', *, transparent=False):
    stream = io.BytesIO()
    Image.new('RGBA' if transparent else 'RGB', (32, 16), color).save(stream, format=format)
    return stream.getvalue()


class AuditClient:
    def __init__(self, replies=None):
        self.replies = list(replies or [])
        self.calls = []
        self.config = LLMConfig(model='template-vision-test')

    def generate_json(self, system, prompt, validator, *, images):
        self.calls.append((system, prompt, [Image.open(path).convert('RGB').getpixel((0, 0)) for path in images]))
        reply = self.replies.pop(0) if self.replies else {'visible_text': 'ACME Learning', 'all_text_english': True}
        if isinstance(reply, Exception):
            raise reply
        return validator(reply)


class EnglishTemplateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache = self.root / 'cache'

    def template(self, images):
        path = self.root / 'template.pptx'
        with zipfile.ZipFile(path, 'w') as package:
            package.writestr('ppt/presentation.xml', '<presentation/>')
            for name, blob in images.items():
                package.writestr('ppt/media/' + name, blob)
        return path

    def test_builtin_and_templates_without_images_need_no_model(self):
        client = AuditClient()
        for template in (None, 'clean', 'dark', self.template({})):
            with self.subTest(template=template):
                self.assertEqual(verify_template_images(template, client, self.cache), set())
        self.assertEqual(client.calls, [])

    def test_positive_audit_returns_original_hashes_without_modifying_template(self):
        images = {'logo.png': picture(), 'photo.jpg': picture('red', 'JPEG')}
        template = self.template(images)
        original = template.read_bytes()
        client = AuditClient([{'visible_text': 'ACME Learning', 'all_text_english': True},
                              {'visible_text': '', 'all_text_english': True}])
        verified = verify_template_images(template, client, self.cache)
        self.assertEqual(verified, {hashlib.sha256(blob).hexdigest() for blob in images.values()})
        self.assertEqual(template.read_bytes(), original)
        self.assertEqual(len(client.calls), 2)
        self.assertIn('instructions', client.calls[0][0])
        self.assertIn('visible_text', client.calls[0][1])

    def test_nonenglish_text_is_rejected_even_when_model_claims_english(self):
        template = self.template({'logo.png': picture()})
        client = AuditClient([{'visible_text': '芯片验证日记', 'all_text_english': True}])
        with self.assertRaisesRegex(ValueError, '全英文|English'):
            verify_template_images(template, client, self.cache)
        self.assertEqual(len(client.calls), 1)

    def test_nonenglish_latin_prose_and_uncertain_audits_are_rejected_without_repair(self):
        template = self.template({'logo.png': picture()})
        for text in ('Bonjour tout le monde', ''):
            with self.subTest(text=text):
                client = AuditClient([{'visible_text': text, 'all_text_english': False}])
                with self.assertRaisesRegex(ValueError, '全英文|English'):
                    verify_template_images(template, client, self.cache)
                self.assertEqual(len(client.calls), 1)

    def test_schema_and_service_errors_never_mark_an_image_verified(self):
        template = self.template({'logo.png': picture()})
        for reply in ({'visible_text': 'ACME', 'all_text_english': 'true'},
                      {'all_text_english': True}, LLMError('service unavailable')):
            with self.subTest(reply=reply):
                client = AuditClient([reply])
                with self.assertRaisesRegex(ValueError, '审计|审核|English'):
                    verify_template_images(template, client, self.cache)

    def test_duplicate_blobs_and_unchanged_reruns_reuse_verified_cache(self):
        blob = picture()
        template = self.template({'logo1.png': blob, 'logo2.png': blob})
        client = AuditClient()
        verified = verify_template_images(template, client, self.cache)
        self.assertEqual(verify_template_images(template, client, self.cache), verified)
        self.assertEqual(len(client.calls), 1)
        self.template({'logo1.png': picture('blue')})
        self.assertNotEqual(verify_template_images(template, client, self.cache), verified)
        self.assertEqual(len(client.calls), 2)

    def test_stale_or_invalid_cache_is_reaudited(self):
        blob = picture()
        template = self.template({'logo.png': blob})
        client = AuditClient()
        verify_template_images(template, client, self.cache)
        record = self.cache / (hashlib.sha256(blob).hexdigest() + '.json')
        saved = json.loads(record.read_text(encoding='utf-8'))
        saved['version'] = -1
        record.write_text(json.dumps(saved), encoding='utf-8')
        verify_template_images(template, client, self.cache)
        self.assertEqual(len(client.calls), 2)

    def test_transparent_image_is_checked_on_light_and_dark_backgrounds(self):
        template = self.template({'logo.png': picture((255, 255, 255, 0), transparent=True)})
        client = AuditClient()
        verify_template_images(template, client, self.cache)
        self.assertEqual(client.calls[0][2], [(255, 255, 255), (0, 0, 0)])

    def test_unknown_vector_corrupt_and_animated_media_are_rejected(self):
        animated = io.BytesIO()
        Image.new('RGB', (16, 16), 'red').save(animated, format='GIF', save_all=True,
            append_images=[Image.new('RGB', (16, 16), 'blue')], duration=100, loop=0)
        for name, blob in (('logo.svg', b'<svg><path d="M0 0"/></svg>'),
                           ('logo.wmf', b'unknown vector'), ('bad.png', b'not an image'),
                           ('animated.gif', animated.getvalue())):
            with self.subTest(name=name):
                client = AuditClient()
                with self.assertRaisesRegex(ValueError, '图片|image|SVG|动态'):
                    verify_template_images(self.template({name: blob}), client, self.cache)
                self.assertEqual(client.calls, [])


if __name__ == '__main__':
    unittest.main()
