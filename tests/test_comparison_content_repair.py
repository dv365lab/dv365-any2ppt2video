"""Comparison overflow can redistribute facts without changing the page contract."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pptx import Presentation

from authoring.llm import LLMClient, LLMConfig, StructuredOutputError
from authoring.planning import Planner, validate_slide_content
from authoring.prompts import slide_prompt
from authoring.render import build_svg_project, render_deck, validate_page_layout


SOURCE = 'doc:s0001'
EXPECTED = {'index': 4, 'title': 'AXI4-Lite的四项核心简化特征',
            'layout': 'content', 'slide_type': 'content', 'source_refs': [SOURCE],
            'visual_kind': 'comparison', 'learning_unit_ids': ['unit_02'],
            'content_points': ['burst长度固定为1', '完整数据总线宽度32/64位',
                               'Non-modifiable且Non-bufferable', '不支持Exclusive']}
SOURCES = [{'id': SOURCE, 'text': 'burst长度为1；使用32/64位完整数据总线宽度；'
            '所有访问Non-modifiable、Non-bufferable；不支持Exclusive。'}]
UNIT = {'id': 'unit_02', 'title': EXPECTED['title'], 'objective': '掌握全部四项限制',
        'facts': EXPECTED['content_points'], 'source_refs': [SOURCE]}
OUTLINE = {'title': 'AXI4-Lite', 'slides': [EXPECTED], 'learning_units': [UNIT]}
CANDIDATE = {**EXPECTED, 'subtitle': '', 'bullets': ['事务特性全面收紧，降低从设备实现复杂度',
             '与Full AXI在同一维度上逐项对比'], 'columns': [],
             'visual': {'kind': 'comparison', 'title': 'Full AXI与AXI4-Lite事务对比',
                        'caption': '对照四项核心简化，保留所有硬性限制', 'source_refs': [SOURCE],
                        'columns': [
                            {'title': 'Full AXI', 'items': ['支持突发传输', '支持灵活数据宽度',
                             '支持可修改和可缓冲访问', '支持Exclusive独占访问']},
                            {'title': 'AXI4-Lite', 'items': ['burst长度固定为1', '完整数据总线宽度32/64位',
                             '所有访问为Non-modifiable / Non-bufferable', '不支持Exclusive独占访问']}]}}
PATCH = {'bullets': ['不支持Exclusive独占访问', 'Full AXI支持独占访问'],
         'visual': {'caption': '不可修改=Non-modifiable；不可缓冲=Non-bufferable；四项限制均保留',
                    'columns': [
                        {'title': 'Full AXI', 'items': ['支持突发传输', '支持灵活数据宽度', '支持可修改和可缓冲访问']},
                        {'title': 'AXI4-Lite', 'items': ['burst长度固定为1', '完整数据总线宽度32/64位',
                         '所有访问不可修改且不可缓冲']}]}}


class ComparisonContentRepairTests(unittest.TestCase):
    def test_item_overflow_allows_caption_and_bullets_without_unlocking_sources(self):
        with self.assertRaises(StructuredOutputError) as raised:
            validate_slide_content(CANDIDATE, {SOURCE}, EXPECTED)
        error = raised.exception
        self.assertEqual(set(error.repair_paths), {'visual.columns', 'visual.caption', 'bullets'})
        for detail in ('当前 4 条', '当前长度 36', 'visual.columns[1].items[2]',
                       '图注', '辅助要点', '不能删除', '22 字符'):
            self.assertIn(detail, str(error))

    def test_one_local_patch_preserves_four_facts_and_exact_english_terms(self):
        client = LLMClient(LLMConfig(model='test', retries=0, repair_retries=1))
        replies = [CANDIDATE, {**PATCH, 'source_refs': ['invented'], 'layout': 'two_column'}]
        before = copy.deepcopy(CANDIDATE)
        with patch.object(LLMClient, 'complete', autospec=True,
                          side_effect=[json.dumps(value, ensure_ascii=False) for value in replies]) as complete:
            result = Planner(client, content_validator=validate_page_layout).generate_slide_content(
                OUTLINE, EXPECTED, SOURCES)
        self.assertEqual(complete.call_count, 2)
        repair_prompt = complete.call_args.args[2]
        for text in ('visual.columns', 'visual.caption', 'bullets', '不支持Exclusive',
                     '保留全部', 'Non-modifiable', 'Non-bufferable'):
            self.assertIn(text, repair_prompt)
        self.assertEqual(result['bullets'], PATCH['bullets'])
        self.assertEqual(result['visual']['caption'], PATCH['visual']['caption'])
        self.assertEqual(result['visual']['columns'], PATCH['visual']['columns'])
        self.assertEqual(result['visual']['title'], CANDIDATE['visual']['title'])
        self.assertEqual((result['index'], result['layout'], result['source_refs']),
                         (4, 'content', [SOURCE]))
        self.assertEqual(CANDIDATE, before)

    def test_title_only_error_still_repairs_only_columns(self):
        candidate = copy.deepcopy(CANDIDATE)
        candidate['visual']['columns'] = copy.deepcopy(PATCH['visual']['columns'])
        candidate['visual']['columns'][0]['title'] = 'x' * 17
        with self.assertRaises(StructuredOutputError) as raised:
            validate_slide_content(candidate, {SOURCE}, EXPECTED)
        self.assertEqual(raised.exception.repair_paths, ('visual.columns',))

    def test_caption_overflow_does_not_hide_simultaneous_column_errors(self):
        candidate = copy.deepcopy(CANDIDATE)
        candidate['visual']['caption'] = '说明' * 45
        with self.assertRaises(StructuredOutputError) as raised:
            validate_slide_content(candidate, {SOURCE}, EXPECTED)
        error = raised.exception
        for text in ('visual.caption', '当前长度 90', '当前 4 条', '当前长度 36'):
            self.assertIn(text, str(error))
        self.assertEqual(set(error.repair_paths), {'visual.columns', 'visual.caption', 'bullets'})

    def test_caption_repair_keeps_redistribution_fields_available(self):
        candidate = copy.deepcopy(CANDIDATE)
        candidate['visual'].update(PATCH['visual'])
        candidate['visual']['caption'] = '说明' * 45
        with self.assertRaises(StructuredOutputError) as raised:
            validate_slide_content(candidate, {SOURCE}, EXPECTED)
        self.assertEqual(set(raised.exception.repair_paths), {'visual.columns', 'visual.caption', 'bullets'})

    def test_second_repair_reports_caption_and_items_together_and_keeps_full_patch(self):
        intermediate = copy.deepcopy(PATCH)
        intermediate['visual']['caption'] = '说明' * 45
        for column in intermediate['visual']['columns']:
            column['items'].append('第四维度尚未移到辅助要点')
        client = LLMClient(LLMConfig(model='test', retries=0, repair_retries=2))
        replies = [CANDIDATE, intermediate, PATCH]
        with patch.object(LLMClient, 'complete', autospec=True,
                          side_effect=[json.dumps(value, ensure_ascii=False) for value in replies]) as complete:
            result = Planner(client, content_validator=validate_page_layout).generate_slide_content(
                OUTLINE, EXPECTED, SOURCES)
        self.assertEqual(complete.call_count, 3)
        last_prompt = complete.call_args.args[2]
        for text in ('当前长度 90', '当前 4 条', 'visual.columns', 'visual.caption', 'bullets'):
            self.assertIn(text, last_prompt)
        self.assertEqual(result['visual']['caption'], PATCH['visual']['caption'])
        self.assertEqual(result['visual']['columns'], PATCH['visual']['columns'])
        self.assertEqual(result['bullets'], PATCH['bullets'])

    def test_generated_prompt_explains_how_to_fit_more_than_three_dimensions(self):
        prompt = slide_prompt(OUTLINE, EXPECTED, SOURCES, audience='', language='zh-CN', template={})
        for text in ('1–3', '28 字符', 'visual.caption', 'bullets', '不能删除', '中文'):
            self.assertIn(text, prompt)

    def test_overflow_is_still_rejected_instead_of_truncated_or_accepted(self):
        invalid = copy.deepcopy(CANDIDATE)
        with self.assertRaises(StructuredOutputError):
            validate_slide_content(invalid, {SOURCE}, EXPECTED)
        self.assertEqual(invalid, CANDIDATE)
        invalid['visual']['columns'] = copy.deepcopy(PATCH['visual']['columns'])
        invalid['visual']['columns'][1]['items'][2] = 'x' * 29
        with self.assertRaisesRegex(StructuredOutputError, '当前长度 29'):
            validate_slide_content(invalid, {SOURCE}, EXPECTED)

    def test_redistributed_facts_survive_native_and_svg_rendering_with_notes(self):
        candidate = copy.deepcopy(CANDIDATE)
        candidate['visual'].update(PATCH['visual'])
        candidate['bullets'] = PATCH['bullets']
        item = validate_slide_content(candidate, {SOURCE}, EXPECTED)
        item['notes'] = '本页完整解释四项限制，英文术语与中文解释一一对应。'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template = Path(r'F:\BaiduSyncdisk\自媒体素材\PPT模板\PPT-Template-XHS-CN-v5.pptx')
            templates = [('builtin', None)]
            if template.is_file():
                templates.append(('xhs', template))
            for name, template in templates:
                validate_page_layout(item, template=template)
                path = render_deck([item], root / f'{name}.pptx', template=template)
                slide = Presentation(path).slides[0]
                visible = ''.join(s.text.replace('\n', '') for s in slide.shapes if s.has_text_frame)
                for value in ('Non-modifiable', 'Non-bufferable', '不支持Exclusive独占访问',
                              'burst长度固定为1', '32/64位'):
                    self.assertIn(value, visible)
                self.assertIn(item['notes'], slide.notes_slide.notes_text_frame.text)
            project = build_svg_project([item], root / 'svg', template='clean')
            svg = next((project / 'svg_output').glob('*.svg')).read_text(encoding='utf-8')
            for value in ('Non-modifiable', 'Non-bufferable', '不支持Exclusive独占访问', '32/64位'):
                self.assertIn(value, svg)


if __name__ == '__main__':
    unittest.main()
