"""PDF pages stay with their figure readings, and their coverage follows evidence."""
import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMError
from authoring.outline_pipeline import chunk_sources, restore_source_refs
from authoring.planning import Planner


STRUCTURE = {'title': '课程', 'type': '教程', 'sections': [], 'key_concepts': [],
             'language': 'zh-CN', 'complexity': '中等', 'key_data': [], 'main_conclusions': []}
NOISY_OCR = ('AXl4-sStream Applications\n\n\n                 Camera\n\n           AXI-Stream\n\n'
             '   CPU        Filter  和   Transform umd ¢ AXI Data Mover\n      ovqenem        a     '
             'AXI-Stream     3   AXI3/AXI4\n\n   Bus Interconnect\n\n   SDRAM Controller\n\n'
             '        AXI Data Mover   =   Post   =  HDMI')
READING = ('【原资料框图】AXI4-Stream图像处理系统架构（第 6 页）\n图注：Camera、Filter、Transform 经 AXI Data Mover '
           '和 Bus Interconnect 写入 SDRAM，再由 Post Process 送往 HDMI。\n读图说明：上排 CPU、Camera、Filter、'
           'Transform 与 AXI Data Mover，中间 Bus Interconnect，下排 SDRAM Controller、PHY、DRAM。\n'
           '图中原文标注：AXI4-Stream Applications；Camera；CPU；Filter；Transform；AXI Data Mover；AXI-Stream；'
           'AXI3/AXI4；Bus Interconnect；SDRAM Controller；PHY；DRAM；Post Process；HDMI')
TITLE_READING = '【原资料框图】AXI-Stream 系统应用框图（第 5 页）\n读图说明：图题为「AXI-Stream Applications」。'


def source(number, page, text, asset=None, figure=False):
    suffix = 'f01' if figure else ''
    return {'id': f'doc:s{number:04}{suffix}', 'locator': f'第 {page} 页' + (' · 结构图 1' if figure else ''),
            'text': text, 'asset_ids': [asset] if asset else []}


def asset(name, page, parent, page_text, changes=None):
    figure = {'document_id': 'doc', 'page': page, 'complete': True, 'page_text': page_text,
              'transcription': 'Camera\nCPU\nPHY\nDRAM'}
    figure.update(changes or {})
    return {'id': name, 'source_refs': [parent, parent + 'f01'], 'figure': figure}


def unit(number, refs):
    return {'id': f'unit_{number:02}', 'title': f'独立机制 {number}', 'objective': '解释来源中的机制',
            'facts': [f'机制 {number} 的事实'], 'source_refs': refs}


def outline(units):
    return {'title': '课程', 'slides': [
        {'index': index, 'title': item['title'], 'slide_type': 'content', 'layout': 'content',
         'content_points': list(item['facts']), 'source_refs': list(item['source_refs']),
         'learning_unit_ids': [item['id']]} for index, item in enumerate(units, 1)]}


class FigurePageCoverageTests(unittest.TestCase):
    def setUp(self):
        self.messages = []
        self.planner = Planner(LLMClient(LLMConfig(model='test', retries=0, repair_retries=0)),
                               visuals='off', progress=self.messages.append)
        self.sources = [source(1, 3, '正文事实。' * 300),
                        source(2, 5, 'AXI-Stream Applications', 'a5'),
                        source(2, 5, TITLE_READING + '补充。' * 300, 'a5', figure=True),
                        source(3, 6, NOISY_OCR, 'a6'),
                        source(3, 6, READING, 'a6', figure=True)]
        self.planner.assets = [asset('a5', 5, 'doc:s0002', 'AXI-Stream Applications'),
                               asset('a6', 6, 'doc:s0003', '')]

    def generate(self, responses, sources=None, **options):
        encoded = [item if isinstance(item, Exception) else json.dumps(item, ensure_ascii=False)
                   for item in responses]
        with patch.object(LLMClient, 'complete', side_effect=encoded) as complete:
            result = self.planner.generate_outline(sources or self.sources, slide_count=None, **options)
        return result, [call.args[1] for call in complete.call_args_list]

    def test_real_failure_layout_keeps_each_page_with_its_figure_reading(self):
        sizes = [('s0001', 62), ('s0001f01', 1108), ('s0002', 27), ('s0003', 463),
                 ('s0004', 23), ('s0004f01', 1426), ('s0005', 655), ('s0005f01', 1311)]
        sources = [{'id': 'doc:' + name, 'text': 'x' * size} for name, size in sizes]
        chunks = chunk_sources(sources)
        self.assertEqual([[item['id'][4:] for item in chunk] for chunk in chunks],
                         [['s0001', 's0001f01', 's0002', 's0003'], ['s0004', 's0004f01'],
                          ['s0005', 's0005f01']])
        for chunk in chunks:
            self.assertTrue(all(item['_outline_end'] == len(item['text']) for item in chunk))

    def test_sources_without_figures_and_oversized_groups_keep_the_existing_split(self):
        plain = [{'id': f'doc:s{index:04}', 'text': 'y' * 1100} for index in range(1, 5)]
        self.assertEqual([[item['id'] for item in chunk] for chunk in chunk_sources(plain)],
                         [['doc:s0001', 'doc:s0002'], ['doc:s0003', 'doc:s0004']])
        oversized = [{'id': 'doc:s0001', 'text': 'z' * 900}, {'id': 'doc:s0001f01', 'text': 'w' * 900}]
        chunks = chunk_sources(oversized, chunk_size=1500)
        self.assertEqual([[item['id'] for item in chunk] for chunk in chunks], [['doc:s0001'], ['doc:s0001f01']])

    def test_figure_only_and_title_pages_gain_provenance_without_any_recovery_request(self):
        first = [unit(1, ['doc:s0001']), unit(2, ['doc:s0002f01'])]
        second = [*first, unit(3, ['doc:s0003f01'])]
        result, prompts = self.generate([STRUCTURE, {'learning_units': first}, outline(first),
                                         {'learning_units': second}, outline(second)])
        self.assertEqual(len(prompts), 5)
        self.assertFalse(any('遗漏来源局部分析' in prompt for prompt in prompts))
        self.assertEqual(result['slides'][1]['source_refs'], ['doc:s0002f01', 'doc:s0002'])
        self.assertEqual(result['slides'][2]['source_refs'], ['doc:s0003f01', 'doc:s0003'])
        self.assertEqual(len(result['slides']), 3)
        self.assertTrue(any('同页结构图读图已包含该页内容' in message for message in self.messages))

    def test_page_split_from_its_figure_is_not_required_before_the_figure_is_read(self):
        sources = [source(1, 3, '正文事实。' * 160), source(3, 6, NOISY_OCR, 'a6'),
                   source(3, 6, READING + '补充。' * 300, 'a6', figure=True)]
        self.planner.max_source_chars = 4000
        chunks = chunk_sources(sources, chunk_size=1500)
        self.assertEqual([[item['id'] for item in chunk] for chunk in chunks],
                         [['doc:s0001', 'doc:s0003'], ['doc:s0003f01']])
        first = [unit(1, ['doc:s0001'])]
        second = [*first, unit(2, ['doc:s0003f01'])]
        result, prompts = self.generate([STRUCTURE, {'learning_units': first}, outline(first),
                                         {'learning_units': second}, outline(second)],
                                        sources=sources, analysis_depth='fast')
        self.assertEqual(len(prompts), 5)
        self.assertEqual(result['slides'][1]['source_refs'], ['doc:s0003f01', 'doc:s0003'])

    def test_missing_figure_reading_is_recovered_first_then_its_page_follows_from_evidence(self):
        first = [unit(1, ['doc:s0001']), unit(2, ['doc:s0002f01'])]
        recovered = {'source_kind': 'text', 'learning_units': [
            {'id': 'local_01', 'title': '图像处理系统架构', 'objective': '理解原图结构',
             'facts': ['Camera、Filter、Transform 经 AXI Data Mover 写入 SDRAM'], 'source_refs': ['doc:s0003f01']}]}
        page = {'slides': [{'title': '图像处理系统架构', 'layout': 'content',
                            'content_points': ['Camera、Filter、Transform 经 AXI Data Mover 写入 SDRAM'],
                            'source_refs': ['doc:s0003f01']}]}
        result, prompts = self.generate([STRUCTURE, {'learning_units': first}, outline(first),
                                         {'learning_units': first}, outline(first), recovered, page])
        analysed = [prompt for prompt in prompts if '遗漏来源局部分析' in prompt]
        self.assertEqual(len(analysed), 1)
        self.assertIn('doc:s0003f01', analysed[0].split('只返回 JSON', 1)[0])
        self.assertEqual(result['slides'][-1]['source_refs'], ['doc:s0003f01', 'doc:s0003'])

    def restored(self, sources, assets=None):
        pending = outline([unit(1, ['doc:s0003f01'])])
        result = restore_source_refs(pending, sources, {s['id'] for s in sources}, self.messages.append, assets)
        return result['slides'][0]['source_refs']

    def test_figure_only_evidence_requires_vision_confirmation_and_ocr_agreement(self):
        sources = [source(3, 6, NOISY_OCR, 'a6'), source(3, 6, READING, 'a6', figure=True)]
        good = asset('a6', 6, 'doc:s0003', '')
        self.assertEqual(self.restored(sources, [good]), ['doc:s0003f01', 'doc:s0003'])
        self.assertEqual(self.restored(sources, None), ['doc:s0003f01'])
        cases = {
            'body text outside the figure': {'page_text': 'Note: the arbiter never reorders packets.'},
            'incomplete figure': {'complete': False},
            'other page': {'page': 7},
            'other document': {'document_id': 'other'},
            'reading not recorded': {'page_text': None},
        }
        for name, changes in cases.items():
            with self.subTest(name=name):
                self.assertEqual(self.restored(sources, [asset('a6', 6, 'doc:s0003', '', changes)]),
                                 ['doc:s0003f01'])
        unbound = copy.deepcopy(good)
        unbound['source_refs'] = ['doc:s0003f01']
        self.assertEqual(self.restored(sources, [unbound]), ['doc:s0003f01'])
        prose = copy.deepcopy(sources)
        prose[0]['text'] += '\nNote the arbiter must never reorder bursts here'
        self.assertEqual(self.restored(prose, [good]), ['doc:s0003f01'])

    def test_contained_vision_title_is_accepted_but_unlisted_body_text_is_not(self):
        sources = [source(3, 6, NOISY_OCR, 'a6'), source(3, 6, READING, 'a6', figure=True)]
        titled = asset('a6', 6, 'doc:s0003', 'AXI4-Stream Applications')
        self.assertEqual(self.restored(sources, [titled]), ['doc:s0003f01', 'doc:s0003'])
        missing = asset('a6', 6, 'doc:s0003', 'AXI4-Stream Applications\nOnly one master is allowed')
        self.assertEqual(self.restored(sources, [missing]), ['doc:s0003f01'])

    def test_short_title_page_shares_the_nearest_page_that_states_every_line(self):
        sources = [source(1, 1, '介绍'), source(2, 2, 'AXI-Stream\n\n\n\nMemory-mapped'), source(3, 3, '对比细节')]
        pages = outline([unit(1, ['doc:s0001']), unit(2, ['doc:s0003'])])
        for page in pages['slides']:
            page['content_points'] = ['AXI Stream 与 AXI memory mapped 接口用途不同']
        required = {s['id'] for s in sources}
        result = restore_source_refs(pages, sources, required, self.messages.append)
        self.assertEqual(result['slides'][0]['source_refs'], ['doc:s0001', 'doc:s0002'])
        self.assertEqual(result['slides'][1]['source_refs'], ['doc:s0003'])
        self.assertEqual(len(result['slides']), 2)
        for text in ('AXI-Stream\nMemory-map', 'AXI-Stream\nMemory-mapped\nRequires ordering',
                     'AXI-Stream ' * 20):
            with self.subTest(text=text):
                changed = copy.deepcopy(sources)
                changed[1]['text'] = text
                result = restore_source_refs(pages, changed, required, self.messages.append)
                self.assertNotIn('doc:s0002', {ref for page in result['slides'] for ref in page['source_refs']})
        other = copy.deepcopy(sources)
        other[1]['id'] = 'other:s0002'
        result = restore_source_refs(pages, other, {s['id'] for s in other}, self.messages.append)
        self.assertNotIn('other:s0002', {ref for page in result['slides'] for ref in page['source_refs']})

    def test_unrestorable_page_still_requires_real_source_analysis(self):
        self.planner.assets = [asset('a5', 5, 'doc:s0002', 'AXI-Stream Applications'),
                               asset('a6', 6, 'doc:s0003', 'Extra prose that the reading never states')]
        first = [unit(1, ['doc:s0001']), unit(2, ['doc:s0002f01'])]
        second = [*first, unit(3, ['doc:s0003f01'])]
        saved = []
        with self.assertRaisesRegex(LLMError, '遗漏来源 doc:s0003 局部分析失败'):
            self.generate([STRUCTURE, {'learning_units': first}, outline(first),
                           {'learning_units': second}, outline(second), LLMError('局部分析失败')],
                          checkpoint_ready=saved.append)
        self.assertEqual(saved[-1]['next_chunk'], 1)
        self.assertEqual(saved[-1]['pending_outline']['slides'][2]['source_refs'], ['doc:s0003f01'])


if __name__ == '__main__':
    unittest.main()
