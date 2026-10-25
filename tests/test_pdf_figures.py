import json
from pathlib import Path
import tempfile
import unittest

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFont

from authoring.assets import collect_assets
from authoring.figure_reading import assign_figure_pages, figure_parts, read_figures, validate_reading
from authoring.figures import build_groups, crop_figure, detect_figures, remove_pointer_dots
from authoring.llm import LLMClient, LLMConfig
from authoring.planning import bind_planned_asset, validate_outline, validate_slide_content
from authoring.render import render_deck, split_image_region, validate_page_layout
from authoring.sources import extract_source
from pptx import Presentation

PROSE = 'An unaligned transfer is where the address values do not have to be aligned to the transfer size'
CELL_COLORS = ((210, 255, 252), (210, 250, 200), (255, 255, 160), (240, 190, 150), (215, 215, 215))


def _font(size):
    return ImageFont.load_default(size=size)


def _table(draw, left, top, rows, columns=4, cell=(70, 37)):
    for row in range(rows):
        for column in range(columns):
            x, y = left + column * cell[0], top + row * cell[1]
            draw.rectangle((x, y, x + cell[0], y + cell[1]), fill=CELL_COLORS[row % len(CELL_COLORS)],
                           outline=(30, 30, 30), width=2)
            draw.text((x + 26, y + 6), str(row * columns + column), fill=(0, 0, 0), font=_font(22))


def slide_with_figure(pointer=True):
    """A recorded-lecture style slide: title, prose bullets and two stacked tables with labels."""
    image = Image.new('RGB', (1280, 720), 'white')
    draw = ImageDraw.Draw(image)
    draw.text((50, 30), 'Unaligned transfers', fill=(60, 60, 200), font=_font(40))
    draw.line((50, 95, 1180, 95), fill=(150, 160, 200), width=4)
    draw.text((84, 140), PROSE, fill=(0, 0, 0), font=_font(26))
    draw.text((84, 186), 'the transaction size', fill=(0, 0, 0), font=_font(26))
    for top in (225, 480):
        draw.text((565, top - 30), '31   24 23   16 15    8 7     0', fill=(0, 0, 0), font=_font(14))
        _table(draw, 563, top, 4 if top == 225 else 3)
        for line, label in enumerate(('AxADDR: 0x01', 'AxSIZE: 32 bits', 'AxBURST: INCR', 'AxLEN: 5')):
            draw.text((240, top + 25 + line * 29), label, fill=(0, 0, 0), font=_font(22))
        for line in range(4 if top == 225 else 3):
            draw.text((890, top + 10 + line * 37), f'{line + 1}st transfer', fill=(0, 0, 0), font=_font(16))
    if pointer:
        draw.ellipse((570, 524, 584, 538), fill=(255, 178, 184))
        draw.ellipse((574, 528, 580, 534), fill=(165, 8, 20))
    return image


class FigureGeometryTest(unittest.TestCase):
    def test_complete_figure_keeps_tables_and_labels_but_not_prose(self):
        image = slide_with_figure()
        regions = detect_figures(image)
        self.assertEqual(len(regions), 1)
        x0, y0, x1, y1 = regions[0].box
        self.assertLessEqual(x0, 240)       # parameter labels on the left
        self.assertGreaterEqual(x1, 960)    # row labels on the right
        self.assertLessEqual(y0, 200)       # bit header above the first table
        self.assertGreaterEqual(y1, 590)    # second, stacked example
        self.assertGreater(y0, 165)         # the full-width prose line stays out
        self.assertTrue(any(box[0] <= 90 for box in regions[0].erase))  # wrapped bullet tail is erased
        crop = crop_figure(image, regions[0])
        self.assertLess(crop.width, image.width)

    def test_pointer_dot_is_removed_but_red_text_and_orange_cells_stay(self):
        image = Image.new('RGB', (1280, 720), 'white')
        draw = ImageDraw.Draw(image)
        draw.rectangle((20, 20, 180, 80), fill=(210, 255, 252), outline=(0, 0, 0))
        draw.ellipse((90, 40, 104, 54), fill=(255, 178, 184))
        draw.ellipse((94, 44, 100, 50), fill=(165, 8, 20))
        draw.rectangle((220, 20, 380, 80), fill=(231, 111, 51), outline=(0, 0, 0))
        draw.text((290, 30), '3', fill=(0, 0, 0), font=_font(30))
        draw.text((20, 120), 'Important red note', fill=(220, 0, 0), font=_font(28))
        draw.rectangle((600, 300, 611, 311), fill=(200, 0, 20))  # a legend marker, not a pointer
        draw.text((620, 296), 'Error', fill=(0, 0, 0), font=_font(18))
        cleaned, count = remove_pointer_dots(image)
        self.assertEqual(count, 1)
        self.assertGreater(cleaned.getpixel((97, 47))[1], 230)  # back to the cyan cell
        self.assertEqual(cleaned.crop((200, 0, 1280, 720)).tobytes(), image.crop((200, 0, 1280, 720)).tobytes())
        self.assertEqual(cleaned.crop((0, 100, 1280, 720)).tobytes(), image.crop((0, 100, 1280, 720)).tobytes())

    def test_text_only_page_has_no_figure(self):
        image = Image.new('RGB', (1280, 720), 'white')
        draw = ImageDraw.Draw(image)
        for line in range(8):
            draw.text((80, 120 + line * 60), PROSE, fill=(0, 0, 0), font=_font(26))
        self.assertEqual(detect_figures(image), [])


def _pdf(path, images):
    import io
    pdf = fitz.open()
    for image in images:
        page = pdf.new_page(width=960, height=540)
        stream = io.BytesIO()
        image.save(stream, format='PNG')
        page.insert_image(page.rect, stream=stream.getvalue())
    pdf.save(path)
    pdf.close()


class PdfFigureTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def frames(self):
        first = slide_with_figure(pointer=False)
        draw = ImageDraw.Draw(first)
        draw.rectangle((0, 470, 1280, 720), fill='white')  # earlier build: second example not shown yet
        second = slide_with_figure()
        other = Image.new('RGB', (1280, 720), 'white')
        ImageDraw.Draw(other).text((50, 30), 'Endianness support', fill=(60, 60, 200), font=_font(40))
        _table(ImageDraw.Draw(other), 330, 300, 3)
        return [first, second, other]

    def test_progressive_builds_are_collapsed_to_final_frame(self):
        path = self.root / 'lecture.pdf'
        _pdf(path, self.frames())
        with fitz.open(path) as pdf:
            self.assertEqual(build_groups(pdf), [[1, 2], [3]])
        document = extract_source(path, allow_image_only=True, asset_dir=self.root / 'pages', collapse_builds=True)
        self.assertEqual([section.locator for section in document.sections], ['第 2 页', '第 3 页'])
        self.assertEqual(document.metadata['pdf_build_groups'], [[1, 2], [3]])
        self.assertTrue(any('逐步展开' in warning for warning in document.warnings))

    def test_figure_assets_replace_whole_page_screenshots(self):
        path = self.root / 'lecture.pdf'
        _pdf(path, self.frames())
        document = extract_source(path, allow_image_only=True, asset_dir=self.root / 'pages', collapse_builds=True)
        assets = collect_assets([document], self.root / 'assets', pdf_figures=True)
        self.assertEqual([asset['figure']['page'] for asset in assets], [2, 3])
        self.assertEqual(assets[0]['figure']['build_pages'], [1, 2])
        for asset in assets:
            with Image.open(asset['path']) as image:
                self.assertLess(image.width, 1280)
            self.assertTrue(Path(asset['figure']['page_image']).is_file())

    def test_vision_reading_adds_figure_chunk_and_rejects_non_figures(self):
        path = self.root / 'lecture.pdf'
        _pdf(path, self.frames())
        document = extract_source(path, allow_image_only=True, asset_dir=self.root / 'pages', collapse_builds=True)
        assets = collect_assets([document], self.root / 'assets', pdf_figures=True)
        calls = []

        class Client:
            def generate_json(self, system, prompt, validator, *, images=None):
                calls.append((prompt, images))
                if prompt.startswith('第一张是完整结构图'):
                    return validator({'transcription': '上表：AxADDR 0x01，五行字节编号。'})
                classify = [call for call in calls if '1. is_figure' in call[0]]
                # Models often call a clean crop incomplete because the title/prose is absent.
                return validator({'is_figure': len(classify) == 1, 'complete': False, 'bbox': [0, 0, 1000, 1000],
                                  'kind': 'data_layout', 'checks': '0x01 不是 4 的倍数，因此是非对齐。',
                                  'title': '非对齐传输字节通道', 'caption': '两种位宽下的非对齐突发传输',
                                  'description': '这张图展示了非对齐地址下每一拍传输占用的字节通道。' * 10,
                                  'labels': ['AxADDR: 0x01'], 'page_text': ''})

        crop_before = assets[0]['sha256']
        kept = read_figures([document], assets, Client(), cache_dir=self.root / 'cache', output_dir=self.root / 'assets')
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]['sha256'], crop_before)  # no extra graphics: prose is not pulled back in
        self.assertTrue(kept[0]['figure']['complete'])
        self.assertFalse(any('未完整裁剪' in warning for warning in document.warnings))
        parts = [call for call in calls if call[0].startswith('第一张是完整结构图')]
        classify = [call for call in calls if '1. is_figure' in call[0]]
        explain = [call for call in calls if call[0].startswith('下面是 PDF')]
        verify = [call for call in calls if call[0].startswith('下面是一张结构图')]
        self.assertEqual((len(classify), len(explain), len(verify)), (2, 1, 1))  # the non-figure stops early
        self.assertIsNone(verify[0][1])
        self.assertGreaterEqual(len(parts), 2)  # stacked examples are zoomed and transcribed separately
        self.assertTrue(all(len(images) == 2 for _prompt, images in parts + classify))
        self.assertIsNone(explain[0][1])  # the explanation is grounded on text facts only
        self.assertIn('上表：AxADDR 0x01', explain[0][0])
        figure_chunk = next(section for section in document.sections if section.locator == '第 2 页 · 结构图 1')
        self.assertIn('读图说明', figure_chunk.text)
        self.assertNotIn('上表：AxADDR 0x01', figure_chunk.text)  # cell facts stay out of the outline input
        self.assertEqual(kept[0]['figure']['transcription'], '局部1/2：上表：AxADDR 0x01，五行字节编号。\n'
                                                              '局部2/2：上表：AxADDR 0x01，五行字节编号。')
        self.assertIn('0x01 不是 4 的倍数', kept[0]['figure']['checks'])
        from authoring.prompts import adaptive_notes_prompt, slide_prompt
        outline = {'title': 'AXI', 'slides': [{'index': 1, 'title': '图', 'layout': 'content', 'slide_type': 'content',
                                               'content_points': ['x'], 'source_refs': [figure_chunk.id],
                                               'visual_kind': 'image', 'asset_id': kept[0]['id']}]}
        sources = [{'id': figure_chunk.id, 'text': figure_chunk.text}]
        page_prompt = slide_prompt(outline, outline['slides'][0], sources, audience='', language='zh-CN',
                                   template={}, assets=kept)
        self.assertIn('本图逐项转写', page_prompt)
        notes_prompt = adaptive_notes_prompt(outline, {**outline['slides'][0], 'bullets': [], 'subtitle': ''}, sources,
                                             audience='', language='zh-CN', figure=kept[0]['figure'])
        self.assertIn('0x01 不是 4 的倍数', notes_prompt)
        self.assertEqual(figure_chunk.asset_ids, [kept[0]['id']])
        self.assertIn(figure_chunk.id, kept[0]['source_refs'])
        self.assertEqual(kept[0]['figure']['chunk_id'], figure_chunk.id)
        # Cached readings are reused without another model call.
        count = len(calls)
        document2 = extract_source(path, allow_image_only=True, asset_dir=self.root / 'pages', collapse_builds=True)
        assets2 = collect_assets([document2], self.root / 'assets', pdf_figures=True)
        read_figures([document2], assets2, Client(), cache_dir=self.root / 'cache', output_dir=self.root / 'assets')
        self.assertEqual(len(calls), count)

    def test_figure_parts_split_stacked_examples(self):
        image = slide_with_figure(pointer=False)
        region = detect_figures(image)[0]
        crop = crop_figure(image, region)
        parts = figure_parts(crop)
        self.assertEqual(len(parts), 2)
        self.assertLess(parts[0][3], parts[1][1] + 10)

    def test_incomplete_reading_merges_only_detected_graphics(self):
        page = Image.new('RGB', (1280, 720), 'white')
        draw = ImageDraw.Draw(page)
        draw.text((50, 30), 'Comparison', fill=(60, 60, 200), font=_font(40))
        _table(draw, 60, 300, 3)
        _table(draw, 900, 300, 4)
        path = self.root / 'split.pdf'
        _pdf(path, [page])
        document = extract_source(path, allow_image_only=True, asset_dir=self.root / 'pages', collapse_builds=True)
        assets = collect_assets([document], self.root / 'assets', pdf_figures=True)
        self.assertEqual(len(assets), 2)

        class Client:
            def generate_json(self, system, prompt, validator, *, images=None):
                return validator({'is_figure': True, 'complete': False, 'bbox': [20, 380, 980, 600],
                                  'kind': 'table', 'transcription': '左右两个三行四列的表格。',
                                  'title': '两组表格', 'caption': '左右两组表格对照',
                                  'description': '左右两个表格共同组成一张对照图。' * 15, 'labels': [], 'page_text': ''})

        kept = read_figures([document], assets, Client(), cache_dir=self.root / 'cache', output_dir=self.root / 'assets')
        self.assertEqual(len(kept), 1)
        box = kept[0]['figure']['box']
        self.assertLessEqual(box[0], 60)
        self.assertGreaterEqual(box[2], 1180)
        page_assets = [item for s in document.sections if s.locator == '第 1 页' for item in s.asset_ids
                       if item.startswith('asset_')]
        self.assertEqual(page_assets, [kept[0]['id']])

        # A rerun must not ask again whether the first crop was complete: a flipped
        # answer would change the sources and invalidate every downstream cache.
        class Flipped:
            calls = 0

            def generate_json(self, system, prompt, validator, *, images=None):
                Flipped.calls += 1
                return validator({'is_figure': True, 'complete': True, 'kind': 'table', 'page_text': '',
                                  'transcription': '另一种答案', 'title': '不同', 'caption': '不同',
                                  'description': '不同的描述。' * 20, 'labels': []})

        document2 = extract_source(path, allow_image_only=True, asset_dir=self.root / 'pages', collapse_builds=True)
        assets2 = collect_assets([document2], self.root / 'assets', pdf_figures=True)
        kept2 = read_figures([document2], assets2, Flipped(), cache_dir=self.root / 'cache',
                             output_dir=self.root / 'assets')
        self.assertEqual(Flipped.calls, 0)
        self.assertEqual([item['id'] for item in kept2], [kept[0]['id']])
        self.assertEqual(kept2[0]['figure']['box'], box)
        self.assertEqual([s.text for s in document2.sections], [s.text for s in document.sections])

    def test_reading_validation(self):
        with self.assertRaises(ValueError):
            validate_reading({'is_figure': True, 'complete': True, 'title': '', 'caption': 'x', 'description': 'y'})
        self.assertEqual(validate_reading({'is_figure': False, 'complete': True})['description'], '')


class FigurePlanTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.image = root / 'figure.png'
        Image.new('RGB', (760, 500), (210, 255, 252)).save(self.image)
        self.asset = {'id': 'asset_fig', 'path': str(self.image), 'source_refs': ['d:s0001', 'd:s0001f01'],
                      'caption': '非对齐传输', 'figure': {'chunk_id': 'd:s0001f01', 'title': '非对齐传输', 'page': 12}}

    def tearDown(self):
        self.directory.cleanup()

    def outline(self, refs):
        return {'title': 'AXI', 'slides': [
            {'index': 1, 'title': '封面', 'content_points': [], 'layout': 'cover', 'slide_type': 'title', 'source_refs': ['d:s0001']},
            {'index': 2, 'title': '概念', 'content_points': ['非对齐'], 'layout': 'content', 'slide_type': 'content',
             'source_refs': refs, 'visual_kind': 'flow', 'visual_goal': ''},
            {'index': 3, 'title': '总结', 'content_points': ['结论'], 'layout': 'closing', 'slide_type': 'conclusion', 'source_refs': ['d:s0002']}]}

    def test_cited_page_shows_the_figure(self):
        result = assign_figure_pages(self.outline(['d:s0001f01']), [self.asset])
        page = result['slides'][1]
        self.assertEqual((page['visual_kind'], page['asset_id']), ('image', 'asset_fig'))
        checked = validate_outline(result, {'d:s0001', 'd:s0001f01', 'd:s0002'})
        self.assertEqual(checked['slides'][1]['asset_id'], 'asset_fig')

    def test_missing_figure_gets_its_own_page(self):
        outline = self.outline(['d:s0002'])
        result = assign_figure_pages(outline, [self.asset])
        self.assertEqual(len(result['slides']), 4)
        inserted = next(page for page in result['slides'] if page.get('asset_id'))
        self.assertEqual(inserted['source_refs'], ['d:s0001f01'])
        self.assertEqual([page['index'] for page in result['slides']], [1, 2, 3, 4])
        self.assertEqual(len(assign_figure_pages(outline, [self.asset], allow_insert=False)['slides']), 3)

    def test_planned_figure_is_bound_and_rendered_beside_explanation(self):
        expected = {'index': 2, 'layout': 'content', 'slide_type': 'content', 'source_refs': ['d:s0001f01'],
                    'visual_kind': 'image', 'asset_id': 'asset_fig'}
        draft = {'index': 2, 'title': '非对齐传输', 'subtitle': '', 'layout': 'content', 'slide_type': 'content',
                 'bullets': ['首拍只传高位字节', '之后每拍按总线宽度对齐', '16 位传输同理', '突发长度不变'],
                 'columns': [], 'source_refs': ['d:s0001f01'], 'visual': {'kind': 'image', 'asset_id': 'other'}}
        bound = bind_planned_asset(draft, expected, [self.asset])
        content = validate_slide_content(bound, {'d:s0001f01'}, expected, assets=[self.asset])
        self.assertEqual(content['visual']['asset_id'], 'asset_fig')
        registry = {'asset_fig': self.asset}
        validate_page_layout(content, template='clean', assets=registry)
        output = Path(self.directory.name) / 'deck.pptx'
        render_deck([{**content, 'notes': '讲稿'}], output, template='clean', assets=registry,
                    build=Path(self.directory.name) / 'build')
        slide = Presentation(output).slides[0]
        picture = next(shape for shape in slide.shapes if shape.name.startswith('Source Image'))
        text = next(shape for shape in slide.shapes if shape.has_text_frame and '首拍' in shape.text_frame.text)
        self.assertLessEqual(picture.left + picture.width, text.left)

    def test_figure_page_requires_reading_points(self):
        from authoring.llm import StructuredOutputError
        from authoring.planning import Planner
        planner = Planner(LLMClient(LLMConfig(model='test')), assets=[self.asset], visuals='auto')
        expected = {'index': 2, 'layout': 'content', 'slide_type': 'content', 'source_refs': ['d:s0001f01'],
                    'visual_kind': 'image', 'asset_id': 'asset_fig'}
        data = {'index': 2, 'title': '非对齐传输', 'subtitle': '', 'layout': 'content', 'slide_type': 'content',
                'bullets': [], 'columns': [], 'source_refs': ['d:s0001f01'], 'visual': {'kind': 'image'}}
        with self.assertRaises(StructuredOutputError) as raised:
            planner._checked_content(data, {'d:s0001f01'}, expected, None)
        self.assertEqual(raised.exception.repair_paths, ('bullets',))
        data['bullets'] = ['首拍只传高位字节', '之后每拍按总线宽度对齐']
        self.assertEqual(planner._checked_content(data, {'d:s0001f01'}, expected, None)['visual']['asset_id'], 'asset_fig')

    def test_long_figure_bullet_is_split_at_a_clause_without_losing_text(self):
        expected = {'index': 2, 'layout': 'content', 'slide_type': 'content', 'source_refs': ['d:s0001f01'],
                    'visual_kind': 'image', 'asset_id': 'asset_fig'}
        long = '第一拍只传输地址 0x01 到 0x03 对应的三个字节通道，最低字节通道在这一拍保持无效不参与传输'
        draft = {'bullets': ['要点一', long], 'visual': {'kind': 'image'}, 'source_refs': ['d:s0001f01']}
        bound = bind_planned_asset(draft, expected, [self.asset])
        self.assertEqual(len(bound['bullets']), 3)
        self.assertTrue(all(len(text) <= 46 for text in bound['bullets']))
        self.assertEqual(''.join(bound['bullets'][1:]).replace('，', ''), long.replace('，', ''))

    def test_wide_figures_put_explanation_below(self):
        picture, text, arrangement = split_image_region((0, 0, 8.9, 3.8), (2000, 500), ['a', 'b'],
                                                        side_width=3.1, stack_height=.72, gap=.22)
        self.assertEqual(arrangement, 'stack')
        self.assertGreater(text[1], picture[1])
        self.assertEqual(split_image_region((0, 0, 8.9, 3.8), (700, 500), ['a'], side_width=3.1,
                                            stack_height=.42, gap=.22)[2], 'side')


class VisionRequestTest(unittest.TestCase):
    PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 16

    def body(self, **settings):
        client = LLMClient(LLMConfig(model='vision', **settings))
        return client._request('system', 'prompt', [self.PNG])[2]

    def test_each_provider_carries_the_image(self):
        chat = self.body()
        parts = chat['messages'][1]['content']
        self.assertEqual(parts[0], {'type': 'text', 'text': 'prompt'})
        self.assertTrue(parts[1]['image_url']['url'].startswith('data:image/png;base64,'))
        responses = self.body(use_responses_api=True)['input'][0]['content']
        self.assertEqual([part['type'] for part in responses], ['input_text', 'input_image'])
        anthropic = self.body(provider='anthropic', base_url='https://api.anthropic.com')
        self.assertEqual(anthropic['messages'][0]['content'][0]['source']['media_type'], 'image/png')
        google = self.body(provider='google', base_url='https://generativelanguage.googleapis.com')
        self.assertIn('inline_data', google['contents'][0]['parts'][0])
        ollama = self.body(provider='ollama', base_url='http://localhost:11434')
        self.assertEqual(len(ollama['messages'][1]['images']), 1)

    def test_text_requests_are_unchanged(self):
        client = LLMClient(LLMConfig(model='vision'))
        self.assertEqual(client._request('system', 'prompt')[2]['messages'][1]['content'], 'prompt')


if __name__ == '__main__':
    unittest.main()
