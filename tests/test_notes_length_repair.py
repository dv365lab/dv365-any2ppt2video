"""Short figure narration needs expansion, while valid references stay intact."""
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMStructuredOutputError
from authoring.planning import Planner


class NotesLengthRepairTests(unittest.TestCase):
    def setUp(self):
        self.page = {'index': 20, 'title': '读接受能力', 'subtitle': '', 'bullets': [
            '绿色方格代表Slave侧读事务', '下排方格表示已接收但未传出事务'],
            'columns': [], 'layout': 'content', 'slide_type': 'content',
            'source_refs': ['figure-source'], 'visual': {'kind': 'image', 'title': '',
                'caption': 'Slave接口读接受能力', 'source_refs': ['figure-source'], 'asset_id': 'figure1'}}
        self.assets = [{'id': 'figure1', 'path': 'figure.png', 'source_refs': ['figure-source'],
                        'figure': {'chunk_id': 'figure-source', 'title': '读接口属性',
                                   'transcription': '绿色方格表示Slave侧的读事务'}}]
        self.sources = [{'id': 'figure-source', 'text':
            '读接受能力是Slave接口可接受的最大活跃读事务数。绿色方格代表Slave侧的读事务。'}]
        self.short = '绿色方格表示Slave侧读事务，读接受能力就是Slave接口可接受的最大活跃读事务数。'
        self.expanded = ('读接受能力关注Slave接口能够接受多少个活跃的读事务。'
            '看这张图时，先找到绿色的Slave区域，再看下排表示读事务的方格。'
            '这些方格把并发接受的含义放到了图上：它们表示已经接收、但数据尚未完全传出的事务。'
            '只要数据还没有完全传出，就仍然需要把相应的事务计入活跃事务范围。'
            '因此，这项能力关注的并非已经完成的事务总数，而是能够同时接受的活跃事务上限。'
            '读图时要把接口归属和事务状态结合起来理解，绿色对应的是Slave侧，方格对应的是这一侧的读事务。'
            '格子的数量在这里用于示意并发接受上限，不能直接当作某个实际芯片的测量结果。'
            '把图中的含义和定义对照起来，就能理解为什么已接收但尚未完成传出的事务仍然占用接受能力。'
            '记住本页的核心：读接受能力描述Slave接口能够接受的最大活跃读事务数。')

    def generate(self, replies, repairs=1):
        self.calls = []
        def complete(client, system, prompt, **kwargs):
            self.calls.append((client.config, prompt, kwargs))
            return json.dumps(replies.pop(0), ensure_ascii=False)
        client = LLMClient(LLMConfig(model='notes-repair', retries=0, repair_retries=repairs))
        with patch.object(LLMClient, 'complete', complete):
            return Planner(client, assets=self.assets).generate_notes(
                {'title': 'AXI接口属性', 'slides': [self.page]}, self.page, self.sources)

    def test_short_figure_notes_get_expansion_feedback_and_patch_only_notes(self):
        result = self.generate([
            {'notes': self.short, 'source_refs': ['figure-source']},
            {'notes': self.expanded, 'source_refs': ['must-not-replace']}])
        self.assertEqual(result, self.expanded)
        self.assertEqual(len(self.calls), 2)
        repair_prompt = self.calls[1][1]
        self.assertIn('扩写', repair_prompt)
        self.assertIn('300', repair_prompt)
        self.assertIn('只返回这些字段的 JSON 补丁：["notes"]', repair_prompt)
        self.assertIn('绿色方格', repair_prompt)
        self.assertEqual(self.calls[1][2], {'images': ['figure.png']})

    def test_repeated_short_replies_still_fail_after_bounded_repair(self):
        with self.assertRaises(LLMStructuredOutputError):
            self.generate([{'notes': self.short, 'source_refs': ['figure-source']}] * 3, repairs=2)
        self.assertEqual(len(self.calls), 3)
        self.assertIn('扩写', self.calls[-1][1])

    def test_adaptive_nonfigure_notes_still_allow_a_brief_explanation(self):
        self.assets = []
        self.page.pop('visual')
        self.assertEqual(self.generate([{'notes': self.short, 'source_refs': ['figure-source']}]), self.short)
        self.assertEqual(len(self.calls), 1)


if __name__ == '__main__':
    unittest.main()
