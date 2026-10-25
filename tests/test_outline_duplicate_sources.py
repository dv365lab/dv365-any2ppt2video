"""Repeated slides reuse the pages that already teach them instead of new pages."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from authoring.llm import LLMClient, LLMConfig
from authoring.outline_pipeline import chunk_sources, find_duplicate_sources
from authoring.planning import Planner


STRUCTURE = {'title': '课程', 'type': '教程', 'sections': [], 'key_concepts': [],
             'language': 'zh-CN', 'complexity': '中等', 'key_data': [], 'main_conclusions': []}
SIGNALS = ('AXI-Stream Signals\n● TVALID : Data valid indicated by master\n● TDATA : Data signal\n'
           '● TKEEP : Indicate if the byte is transported or not\n● TUSER : Use. defined information\n'
           '● TREADY : Data ready signal indicated by slave')
REPEATED = ('AXI-Stream Signals\n\n• TVALID：Data valid indicated by master\n• TDATA：Data signal\n'
            '• TKEEP：Indicate if the byte is transported or not\n• TUSER：User defined information\n'
            '• TREADY：Data ready signal indicated by slave')


class DuplicateSourceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def picture(self, name, shapes, size=(320, 160), dot=None):
        image = Image.new('RGB', size, 'white')
        draw = ImageDraw.Draw(image)
        for box in shapes:
            draw.rectangle(box, outline='black', fill='navy', width=3)
        if dot:
            draw.point(dot, fill='red')
        path = Path(self.directory.name) / f'{name}.png'
        image.save(path)
        return str(path)

    def asset(self, name, path, refs):
        return {'id': name, 'path': path, 'source_refs': refs, 'figure': {'complete': True}}

    def test_repeated_slide_text_and_figure_are_detected_but_new_content_is_not(self):
        blocks = [(20, 20, 120, 80), (180, 20, 300, 80)]
        sources = [
            {'id': 'doc:s0001', 'text': SIGNALS, 'asset_ids': ['a1']},
            {'id': 'doc:s0001f01', 'text': '读图说明一', 'asset_ids': ['a1']},
            {'id': 'doc:s0002', 'text': 'TKEEP and TSTRB together define null and position bytes.'},
            {'id': 'doc:s0003', 'text': REPEATED, 'asset_ids': ['a3']},
            {'id': 'doc:s0003f01', 'text': '另一次读图说明', 'asset_ids': ['a3']},
            {'id': 'doc:s0004f01', 'text': '不同图', 'asset_ids': ['a4']},
            {'id': 'other:s0001', 'text': SIGNALS},
        ]
        assets = [self.asset('a1', self.picture('a1', blocks), ['doc:s0001', 'doc:s0001f01']),
                  self.asset('a3', self.picture('a3', blocks, dot=(5, 5)), ['doc:s0003', 'doc:s0003f01']),
                  self.asset('a4', self.picture('a4', blocks[:1]), ['doc:s0004f01'])]
        self.assertEqual(find_duplicate_sources(sources, assets),
                         {'doc:s0003': 'doc:s0001', 'doc:s0003f01': 'doc:s0001f01'})
        resized = [*assets[:2], self.asset('a4', self.picture('a4b', blocks, size=(330, 160)), ['doc:s0004f01'])]
        self.assertNotIn('doc:s0004f01', find_duplicate_sources(sources, resized))
        self.assertEqual(find_duplicate_sources(sources[:3]), {})

    def test_repeated_page_is_cited_on_existing_pages_without_new_units_or_pages(self):
        blocks = [(20, 20, 120, 80), (180, 20, 300, 80)]
        sources = [{'id': 'doc:s0001', 'locator': '第 9 页', 'text': SIGNALS + '\n补充。' * 300, 'asset_ids': ['a1']},
                   {'id': 'doc:s0001f01', 'locator': '第 9 页 · 结构图 1', 'text': '读图：Master 与 Slave。' * 40,
                    'asset_ids': ['a1']},
                   {'id': 'doc:s0002', 'locator': '第 12 页', 'text': REPEATED + '\n补充。' * 300, 'asset_ids': ['a2']},
                   {'id': 'doc:s0002f01', 'locator': '第 12 页 · 结构图 1', 'text': '另一份读图：接口信号。' * 40,
                    'asset_ids': ['a2']}]
        self.assertEqual([[item['id'] for item in chunk] for chunk in chunk_sources(sources)],
                         [['doc:s0001', 'doc:s0001f01'], ['doc:s0002', 'doc:s0002f01']])
        planner = Planner(LLMClient(LLMConfig(model='test', retries=0, repair_retries=0)), visuals='off')
        planner.assets = [self.asset('a1', self.picture('a1', blocks), ['doc:s0001', 'doc:s0001f01']),
                          self.asset('a2', self.picture('a2', blocks), ['doc:s0002', 'doc:s0002f01'])]
        units = [{'id': 'unit_01', 'title': '信号定义', 'objective': '理解信号', 'facts': ['TVALID 表示数据有效'],
                  'source_refs': ['doc:s0001']},
                 {'id': 'unit_02', 'title': '信号连接', 'objective': '理解连接', 'facts': ['Master 与 Slave'],
                  'source_refs': ['doc:s0001f01']}]
        first = {'title': '课程', 'slides': [
            {'index': index, 'title': unit['title'], 'slide_type': 'content', 'layout': 'content',
             'content_points': unit['facts'], 'source_refs': unit['source_refs'], 'learning_unit_ids': [unit['id']]}
            for index, unit in enumerate(units, 1)]}
        replies = [STRUCTURE, {'learning_units': units}, first, {'learning_units': []}, first]
        with patch.object(LLMClient, 'complete', side_effect=[json.dumps(value, ensure_ascii=False)
                                                           for value in replies]) as complete:
            result = planner.generate_outline(sources, slide_count=None)
        prompts = [call.args[1] for call in complete.call_args_list]
        self.assertEqual(len(prompts), 5)
        self.assertIn('重复页', prompts[3])
        self.assertIn('"doc:s0002": "doc:s0001"', prompts[3])
        self.assertEqual(len(result['slides']), 2)
        self.assertEqual(result['slides'][0]['source_refs'], ['doc:s0001', 'doc:s0002'])
        self.assertEqual(result['slides'][1]['source_refs'], ['doc:s0001f01', 'doc:s0002f01'])


if __name__ == '__main__':
    unittest.main()
