import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from pptx import Presentation

from authoring.llm import LLMClient, LLMConfig
from authoring.english import validate_english_content
from authoring.planning import Planner, bind_planned_asset, validate_slide_content
from authoring.render import render_deck, validate_page_layout
from authoring.visuals import validate_visual


class ChineseImageCaptionCapacityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        image = self.root / 'timing.png'
        Image.new('RGB', (1400, 700), 'white').save(image)
        self.blob = image.read_bytes()
        self.assets = {'figure1': {'id': 'figure1', 'path': str(image), 'source_refs': ['source1'],
                                  'sha256': hashlib.sha256(self.blob).hexdigest()}}
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = '示例标题'
        slide.placeholders[1].text = '示例正文'
        self.template = self.root / 'template.pptx'
        deck.save(self.template)
        self.metadata = {'available_layouts': ['content'],
                         'limits': {'title_chars': 22, 'max_bullets': 4, 'bullet_chars': 50}}
        self.page = {'index': 3, 'title': 'Valid-Ready 握手时序关系', 'layout': 'content',
                     'slide_type': 'content', 'source_refs': ['source1'],
                     'visual_kind': 'image', 'asset_id': 'figure1'}
        self.content = {**self.page, 'subtitle': '', 'columns': [], 'bullets': [
            'Master 发送 valid/data，Slave 回复 ready 信号',
            'Ready before Valid：接收方提前就绪，等待发送方',
            'Valid with Ready：双方同时有效，数据立即传输',
            'Valid before Ready：发送方先有效，接收方需等待'],
            'visual': {'kind': 'image', 'title': '', 'asset_id': 'figure1', 'source_refs': ['source1'],
                'caption': '展示三种时序：Ready before Valid、Valid with Ready、Valid before Ready，数据均在valid和ready同时为高时传输'}}

    def test_reported_chinese_caption_passes_when_actual_template_fits(self):
        before = copy.deepcopy(self.content)
        content = validate_slide_content(self.content, {'source1'}, self.page, self.assets, self.metadata)
        validate_page_layout(content, template=self.template, assets=self.assets)
        output = render_deck([{**content, 'notes': '本页逐项解释三种握手顺序，并强调传输发生的共同条件。'}],
                             self.root / 'chinese.pptx', template=self.template, assets=self.assets)
        slide = Presentation(output).slides[0]
        text = ''.join(shape.text for shape in slide.shapes if shape.has_text_frame)
        self.assertIn(''.join(before['visual']['caption'].split()), ''.join(text.split()))
        self.assertEqual(content['bullets'], before['bullets'])
        self.assertEqual(content['visual']['caption'], before['visual']['caption'])
        self.assertEqual(self.content, before)
        self.assertEqual(next(shape for shape in slide.shapes if shape.name == 'Source Image figure1').image.blob, self.blob)

    def test_fitting_caption_needs_no_model_repair(self):
        client = LLMClient(LLMConfig(model='chinese-caption', repair_retries=0))
        with patch.object(LLMClient, 'complete', return_value=json.dumps(self.content, ensure_ascii=False)) as complete:
            result = Planner(client, assets=list(self.assets.values()),
                content_validator=lambda item: validate_page_layout(item, template=self.template,
                                                                    assets=self.assets)).generate_slide_content(
                    {'title': '握手协议', 'slides': [self.page]}, self.page,
                    [{'id': 'source1', 'text': 'Valid 和 Ready 同时有效时传输数据。'}], template=self.metadata)
        complete.assert_called_once()
        self.assertEqual(result['visual']['caption'], self.content['visual']['caption'])

    def test_registered_caption_fallback_is_not_cut_at_the_old_80_character_estimate(self):
        assets = copy.deepcopy(self.assets)
        assets['figure1']['caption'] = self.content['visual']['caption']
        candidate = {**self.content, 'visual': {**self.content['visual'], 'caption': ''}}
        result = bind_planned_asset(candidate, self.page, assets, self.metadata)
        self.assertEqual(result['visual']['caption'], self.content['visual']['caption'])

    def test_actual_caption_overflow_still_prevents_publication(self):
        content = {**self.content, 'notes': '原资料讲解。',
                   'visual': {**self.content['visual'], 'caption': '完整握手时序及条件说明' * 80}}
        checked = validate_slide_content(content, {'source1'}, self.page, self.assets, self.metadata)
        output = self.root / 'existing.pptx'
        output.write_bytes(b'existing result')
        with self.assertRaisesRegex(ValueError, '空间|放不下|过长'):
            render_deck([{**checked, 'notes': content['notes']}], output,
                        template=self.template, assets=self.assets)
        self.assertEqual(output.read_bytes(), b'existing result')

    def test_other_chinese_and_english_contracts_remain_enforced(self):
        for caption in ('图' * 1001,):
            with self.assertRaises(ValueError):
                validate_visual({**self.content['visual'], 'caption': caption}, self.assets)
        with self.assertRaises(ValueError):
            validate_slide_content({**self.content, 'bullets': ['字' * 47]}, {'source1'}, self.page,
                                   self.assets, self.metadata)
        with self.assertRaises(ValueError):
            validate_english_content(self.content)
        with self.assertRaises(ValueError):
            validate_visual({'kind': 'comparison', 'title': '比较', 'caption': '字' * 81,
                'source_refs': ['source1'], 'columns': [{'title': '甲', 'items': ['条件']},
                                                     {'title': '乙', 'items': ['条件']}]})


if __name__ == '__main__':
    unittest.main()
