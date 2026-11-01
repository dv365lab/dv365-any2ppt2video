"""Mixed Chinese and signal names use measured text-box fit for ordinary content."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pptx import Presentation
from pptx.util import Inches, Pt
from authoring.llm import LLMClient, LLMConfig, LLMError
from authoring.planning import Planner, validate_slide_content, validate_template_content
from authoring.render import validate_page_layout


class ChineseBodyCapacityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        deck = Presentation()
        page = deck.slides.add_slide(deck.slide_layouts[1])
        page.shapes.title.text = '示例标题'
        body = page.placeholders[1]
        body.text = '示例正文'
        body.width = Inches(8)
        body.height = Inches(4)
        body.text_frame.paragraphs[0].font.size = Pt(12)
        self.template = self.root / 'template.pptx'
        deck.save(self.template)
        self.metadata = {'available_layouts': ['content'], 'limits': {'title_chars': 22,
                         'subtitle_chars': 30, 'max_bullets': 4, 'bullet_chars': 50}}
        self.page = {'index': 64, 'title': 'WriteNoSnoop 事务定义与约束', 'layout': 'content',
                     'slide_type': 'content', 'source_refs': ['source1'], 'visual_kind': 'none'}
        self.content = {**self.page, 'subtitle': '', 'columns': [], 'bullets': [
            'WriteNoSnoop允许访问内存，不缓存其他master数据，也不snoop其他master',
            'Non-cacheable场景：INC-ONC、IWT/OWT、IWB-OWT/IWT-OWB、Device/S.O',
            'Non-Shareable场景：页表标记为非共享，或共享但不扩展到其他集群(BROADCAST*=0)',
            '典型应用：非缓存存储操作；将非共享缓存行从L1/L2/L3驱逐'],
            'visual': {'kind': 'none', 'caption': '本单元以文字定义与约束为主'}}

    def test_reported_mixed_text_passes_without_rewriting_when_actual_box_fits(self):
        before = copy.deepcopy(self.content)
        checked = validate_slide_content(self.content, {'source1'}, self.page, template=self.metadata, measured_body=True)
        validate_template_content(checked, self.metadata, measured_body=True)
        validate_page_layout(checked, template=self.template)
        client = LLMClient(LLMConfig(model='test', retries=0, repair_retries=0))
        with patch.object(LLMClient, 'complete', return_value=json.dumps(self.content)) as complete:
            result = Planner(client, measured_body=True, content_validator=lambda item:
                validate_page_layout(item, template=self.template)).generate_slide_content(
                    {'title': 'ACE', 'slides': [self.page]}, self.page,
                    [{'id': 'source1', 'text': json.dumps(self.content)}], template=self.metadata)
        complete.assert_called_once()
        self.assertEqual(result['bullets'], before['bullets'])
        self.assertEqual(result['source_refs'], before['source_refs'])
        self.assertEqual(self.content, before)

    def test_overflow_and_schema_limits_are_still_rejected(self):
        narrow = self.root / 'narrow.pptx'
        deck = Presentation(self.template)
        deck.slides[0].placeholders[1].height = Inches(.3)
        deck.save(narrow)
        client = LLMClient(LLMConfig(model='test', retries=0, repair_retries=0))
        with patch.object(LLMClient, 'complete', return_value=json.dumps(self.content)):
            with self.assertRaisesRegex(LLMError, '放不下'):
                Planner(client, measured_body=True, content_validator=lambda item:
                    validate_page_layout(item, template=narrow)).generate_slide_content(
                        {'title': 'ACE', 'slides': [self.page]}, self.page,
                        [{'id': 'source1', 'text': '完整事实'}], template=self.metadata)
        for bad in ({**self.content, 'bullets': ['a' * 501]},
                    {**self.content, 'bullets': ['内容'] * 5},
                    {**self.content, 'source_refs': ['unknown']}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_slide_content(bad, {'source1'}, self.page, template=self.metadata, measured_body=True)
        with self.assertRaises(ValueError):
            validate_slide_content(self.content, {'source1'}, self.page, template=self.metadata)

    def test_geometry_opt_in_does_not_relax_title_or_illustrated_text(self):
        with self.assertRaisesRegex(ValueError, '版式校验器'):
            Planner(LLMClient(LLMConfig(model='test')), measured_body=True)
        with self.assertRaisesRegex(ValueError, 'title'):
            validate_slide_content({**self.content, 'title': '长' * 23}, {'source1'}, self.page,
                                   template=self.metadata, measured_body=True)
        visual = {'kind': 'flow', 'title': '', 'caption': '', 'source_refs': ['source1'],
                  'nodes': [{'id': 'node_a', 'label': 'A'}, {'id': 'node_b', 'label': 'B'}],
                  'edges': [{'from': 'node_a', 'to': 'node_b', 'label': '发送'}]}
        page = {**self.page, 'visual_kind': 'flow'}
        content = {**self.content, 'visual': visual, 'bullets': [self.content['bullets'][1]]}
        with self.assertRaisesRegex(ValueError, 'bullets'):
            validate_slide_content(content, {'source1'}, page, template=self.metadata, measured_body=True)


if __name__ == '__main__':
    unittest.main()
