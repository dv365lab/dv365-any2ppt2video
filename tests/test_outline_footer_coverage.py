"""Subscription footers must not become mandatory factual teaching pages."""
import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMError
from authoring.outline_pipeline import chunk_sources
from authoring.planning import Planner


STRUCTURE = {'title': '课程', 'type': '教程', 'sections': [], 'key_concepts': [],
             'language': 'zh-CN', 'complexity': '中等', 'key_data': [], 'main_conclusions': []}


class OutlineFooterCoverageTests(unittest.TestCase):
    def setUp(self):
        self.sources = [
            {'id': 'doc:s0001', 'text': 'BAR 访问需要地址映射和 MSE 使能。'},
            {'id': 'doc:s0002', 'text': '参考资料说明已确认的 PCIe 调试条件。\n\n**关注《芯片验证日记》 | DV365**'},
            {'id': 'doc:s0003', 'text': '*每天进步一点点，验证之路不孤单。*\r\r\n'},
        ]
        self.unit = {'id': 'unit_1', 'title': 'BAR 访问条件', 'objective': '解释访问条件',
                     'facts': ['地址映射和 MSE 使能均不可缺少'],
                     'source_refs': ['doc:s0001', 'doc:s0002']}
        self.page = {'index': 1, 'title': self.unit['title'], 'content_points': self.unit['facts'],
                     'slide_type': 'content', 'layout': 'content',
                     'learning_unit_ids': ['unit_1'], 'source_refs': self.unit['source_refs']}
        self.outline = {'title': '课程', 'slides': [self.page], 'learning_units': [self.unit]}
        self.planner = Planner(LLMClient(LLMConfig(model='test', retries=0, repair_retries=0)), visuals='off')

    def generate(self, sources, *, refs=None):
        candidate = copy.deepcopy(self.outline)
        if refs is not None:
            candidate['slides'][0]['source_refs'] = refs
        responses = [STRUCTURE, {'learning_units': [self.unit]}, candidate]
        encoded = [json.dumps(r, ensure_ascii=False) for r in responses]
        with patch.object(LLMClient, 'complete', side_effect=encoded + [LLMError('来源校验仍未通过')]) as complete:
            result = self.planner.generate_outline(sources, slide_count=None)
        return result, complete

    def test_split_subscription_trailer_does_not_require_a_fabricated_page_reference(self):
        original = copy.deepcopy(self.sources)
        result, complete = self.generate(self.sources)
        self.assertEqual(complete.call_count, 3)
        self.assertEqual(result, self.outline)
        self.assertEqual(self.sources, original)
        # The complete source still enters analysis; only mandatory factual
        # coverage changes. This is not source truncation.
        self.assertIn('验证之路不孤单', complete.call_args_list[1].args[1])

    def test_short_technical_conclusion_remains_mandatory(self):
        sources = copy.deepcopy(self.sources)
        sources[-1]['text'] = '*ACK 不能证明目标寄存器已经更新。*'
        with self.assertRaises((ValueError, LLMError)):
            self.generate(sources)

    def test_motivational_prefix_does_not_hide_a_technical_condition(self):
        sources = copy.deepcopy(self.sources)
        sources[-1]['text'] = '*每天进步的前提：MSE 必须为 1，BAR 已映射。*'
        with self.assertRaises((ValueError, LLMError)):
            self.generate(sources)

    def test_standalone_slogan_without_subscription_context_is_not_silently_ignored(self):
        sources = copy.deepcopy(self.sources)
        sources[1]['text'] = '参考资料说明已确认的 PCIe 调试条件。'
        with self.assertRaises((ValueError, LLMError)):
            self.generate(sources)

    def test_embedded_footer_followed_by_substantive_text_is_not_a_trailer(self):
        sources = copy.deepcopy(self.sources)
        sources[-1]['text'] += '\nMSE 为零时不能把 BAR 读通当成已确认事实。'
        with self.assertRaises((ValueError, LLMError)):
            self.generate(sources)

    def test_another_document_cannot_supply_the_subscription_context(self):
        sources = copy.deepcopy(self.sources)
        sources[-1]['id'] = 'other:s0001'
        with self.assertRaises((ValueError, LLMError)):
            self.generate(sources)

    def test_mixed_substantive_section_is_still_required(self):
        with self.assertRaises((ValueError, LLMError)):
            self.generate(self.sources, refs=['doc:s0001'])

    def test_saved_final_chunk_with_only_the_trailer_does_not_request_new_teaching_pages(self):
        # Match the real failure: a large outline has already been assembled,
        # and the last incremental chunk merely ends with a promotional footer.
        sources = copy.deepcopy(self.sources)
        sources[0]['text'] *= 190
        sources[1]['text'] = '参考资料说明已确认的 PCIe 调试条件。' * 200 + '\n**关注《芯片验证日记》 | DV365**'
        chunks = chunk_sources(sources)
        last = len(chunks) - 1
        checkpoint = {'next_chunk': last, 'structure': STRUCTURE, 'context': '已读正文',
                      'outline': self.outline, 'learning_units': [self.unit], 'units_chunk': last,
                      'pending_outline': self.outline, 'pending_chunk': last}
        saved = []
        with patch.object(LLMClient, 'complete', side_effect=AssertionError('完整草稿不应再请求模型')) as complete:
            result = self.planner.generate_outline(sources, slide_count=None, checkpoint=checkpoint,
                                                   checkpoint_ready=saved.append)
        self.assertEqual(result, self.outline)
        self.assertEqual(saved[-1]['next_chunk'], len(chunks))
        complete.assert_not_called()


if __name__ == '__main__':
    unittest.main()
