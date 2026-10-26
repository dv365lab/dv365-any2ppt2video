"""Dense original-figure labels may reflow between bullets and the caption."""
import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, StructuredOutputError
from authoring.planning import Planner, bind_planned_asset, validate_slide_content


class ImageContentRepairTests(unittest.TestCase):
    def setUp(self):
        self.page = {'index': 25, 'title': '原文标注的模块与接口名称',
                     'content_points': ['保留模块名称、ID位宽及常量位'],
                     'layout': 'content', 'slide_type': 'content',
                     'source_refs': ['source1'], 'visual_kind': 'image', 'asset_id': 'figure1'}
        self.assets = [{'id': 'figure1', 'source_refs': ['source1'], 'caption': '接口ID拼接图'}]
        self.candidate = {**self.page, 'subtitle': '', 'columns': [], 'bullets': [
            '图中模块标注：Master 0/1、Slave interface 0/1、Master interface 0',
            'ID宽度标注：ID=2 bits（S0）、ID=4 bits（S1）、ID=5 bits（M0）',
            "常量位标注：1'b0、2'b00、X X、0 0、0",
            '操作说明标注：concatenated、padded、MSB、interconnect'],
            'visual': {'kind': 'image', 'title': '', 'caption': '主从接口ID拼接逻辑图',
                       'source_refs': ['source1'], 'asset_id': 'figure1'}}
        self.fixed_bullets = [
            '主设备Master 0/1；从接口0/1；主接口0',
            'ID宽度：S0为2 bits、S1为4 bits、M0为5 bits',
            "常量位标注：1'b0、2'b00、X X、0 0、0",
            '操作说明标注：concatenated、padded、MSB、interconnect']
        self.fixed_caption = '主从接口ID拼接逻辑图；从接口=Slave interface；主接口=Master interface；S0/S1/M0对应接口0/1/0'
        self.template = {'available_layouts': ['content'], 'limits': {'max_bullets': 4, 'bullet_chars': 50}}

    def validate(self, candidate, template=None):
        return validate_slide_content(candidate, {'source1'}, self.page, self.assets,
                                      template=template or self.template)

    def test_full_bullet_list_can_reflow_labels_into_caption_without_losing_literals(self):
        # Free prose cannot be reflowed mechanically; it needs a coupled patch.
        self.candidate['bullets'][0] = self.candidate['bullets'][0].removeprefix('图中模块标注：')
        original = copy.deepcopy(self.candidate)
        prompts = []
        replies = [self.candidate, {'bullets': self.fixed_bullets,
            'visual': {'caption': self.fixed_caption, 'asset_id': 'must-not-replace'},
            'source_refs': ['must-not-replace']}]

        def complete(client, system, prompt):
            prompts.append(prompt)
            return json.dumps(replies.pop(0), ensure_ascii=False)

        client = LLMClient(LLMConfig(model='image-reflow', repair_retries=1, retries=0))
        with patch.object(LLMClient, 'complete', complete):
            result = Planner(client, assets=self.assets).generate_slide_content(
                {'title': '互连接口', 'slides': [self.page]}, self.page,
                [{'id': 'source1', 'text': json.dumps(self.candidate, ensure_ascii=False)}],
                template=self.template)
        self.assertEqual(len(prompts), 2)
        self.assertEqual(result['bullets'], self.fixed_bullets)
        self.assertEqual(result['visual']['caption'], self.fixed_caption)
        self.assertEqual(result['visual']['asset_id'], 'figure1')
        self.assertEqual(result['source_refs'], ['source1'])
        self.assertEqual(self.candidate, original)
        self.assertTrue(all(len(text) <= 46 for text in result['bullets']))
        self.assertLessEqual(len(result['visual']['caption']), 80)
        for token in ('Master 0/1', 'Slave interface', 'Master interface', '2 bits', '4 bits',
                      '5 bits', "1'b0", "2'b00", 'X X', '0 0', 'concatenated', 'padded', 'MSB', 'interconnect'):
            self.assertIn(token, '\n'.join(result['bullets']) + result['visual']['caption'])

    def test_explicit_label_lists_reflow_losslessly_without_model_calls(self):
        before = copy.deepcopy(self.candidate)
        result = bind_planned_asset(self.candidate, self.page, self.assets, self.template)
        checked = self.validate(result)
        self.assertEqual(len(checked['bullets']), 4)
        self.assertTrue(all(len(text) <= 46 for text in checked['bullets']))
        self.assertLessEqual(len(checked['visual']['caption']), 80)
        self.assertTrue(checked['visual']['caption'].startswith(before['visual']['caption']))
        combined = '\n'.join(checked['bullets']) + checked['visual']['caption']
        for original in before['bullets'][:2]:
            category, body = original.split('：', 1)
            for label in body.split('、'):
                self.assertIn(label, combined)
            self.assertIn(category + '：', checked['visual']['caption'])
        self.assertEqual(checked['bullets'][2:], before['bullets'][2:])
        self.assertEqual(self.candidate, before)

    def test_full_image_page_swaps_one_long_bullet_with_short_caption_verbatim(self):
        # The real page-10 failure returned the same 48-character sentence on
        # both repair attempts, despite an available 80-character caption.
        for membership in ('组内含', '组含'):
            with self.subTest(membership=membership):
                candidate = {**self.candidate, 'bullets': [
                    '左侧分Master组（深蓝）和Slave组（绿色）',
                    f'Master{membership}Master interface（浅蓝）与Slave interface（浅绿）',
                    '两者以垂直灰线连接表示逻辑关系',
                    '右侧列出四项写操作能力属性'],
                    'visual': {**self.candidate['visual'], 'caption':
                        'AXI写接口属性说明框图，展示Master与Slave接口分组及四项写操作能力属性定义'}}
                before = copy.deepcopy(candidate)
                client = LLMClient(LLMConfig(model='image-reflow', repair_retries=0, retries=0))
                with patch.object(LLMClient, 'complete', return_value=json.dumps(candidate, ensure_ascii=False)) as complete:
                    result = Planner(client, assets=self.assets).generate_slide_content(
                        {'title': 'AXI写接口属性', 'slides': [self.page]}, self.page,
                        [{'id': 'source1', 'text': json.dumps(candidate, ensure_ascii=False)}],
                        template=self.template)
                complete.assert_called_once()
                self.assertEqual(result['bullets'], [candidate['bullets'][0],
                    candidate['visual']['caption'], *candidate['bullets'][2:]])
                self.assertEqual(result['visual']['caption'], candidate['bullets'][1])
                self.assertEqual(result['visual']['asset_id'], 'figure1')
                self.assertEqual(result['source_refs'], candidate['source_refs'])
                self.assertCountEqual(result['bullets'] + [result['visual']['caption']],
                                      candidate['bullets'] + [candidate['visual']['caption']])
                self.assertEqual(candidate, before)

    def test_caption_swap_rejects_content_that_cannot_fit_without_removing_text(self):
        for bullets, caption, template in (
                (['内容'] * 3 + ['字' * 81], '原图', self.template),
                (['内容'] * 3 + ['字' * 48], '注' * 47, self.template),
                (['内容'] * 2 + ['字' * 48] * 2, '原图', self.template),
                (['内容'] * 3 + ['字' * 48], '注' * 29, {'limits': {'bullet_chars': 28}})):
            with self.subTest(bullets=bullets, caption=caption):
                candidate = {**self.candidate, 'bullets': bullets,
                             'visual': {**self.candidate['visual'], 'caption': caption}}
                result = bind_planned_asset(candidate, self.page, self.assets, template)
                self.assertEqual(result['bullets'], bullets)
                self.assertEqual(result['visual']['caption'], caption)
                with self.assertRaises(StructuredOutputError):
                    self.validate(result, template)

    def test_three_point_image_page_swaps_long_sentence_without_waiting_for_model_repair(self):
        sentences = [
            '左侧 Master 主组含 Master interface 与 Slave interface 两个模块，两者以灰色竖线连接表示逻辑关系',
            '左侧 Master 组含 Master interface 与 Slave interface，两者以灰色竖线连接',
            '左侧 Master 组含 Master interface 与 Slave interface，以灰色竖线连接',
        ]
        for sentence in sentences:
            with self.subTest(sentence=sentence):
                candidate = {**self.candidate, 'bullets': [sentence,
                    '左侧并列 Slave 从组标签，按接口角色分为 Master 与 Slave 两组',
                    '右侧展示四项写操作能力属性，用青色箭头形背景标注英文定义'],
                    'visual': {**self.candidate['visual'], 'caption':
                        'AXI 写接口属性说明框图，展示 Master/Slave 接口分组与四项写操作能力定义'}}
                before = copy.deepcopy(candidate)
                client = LLMClient(LLMConfig(model='image-reflow', repair_retries=0, retries=0))
                with patch.object(LLMClient, 'complete', return_value=json.dumps(candidate, ensure_ascii=False)) as complete:
                    result = Planner(client, assets=self.assets).generate_slide_content(
                        {'title': 'AXI写接口属性', 'slides': [self.page]}, self.page,
                        [{'id': 'source1', 'text': json.dumps(candidate, ensure_ascii=False)}],
                        template=self.template)
                complete.assert_called_once()
                self.assertEqual(result['bullets'], [candidate['visual']['caption'], *candidate['bullets'][1:]])
                self.assertEqual(result['visual']['caption'], sentence)
                self.assertCountEqual(result['bullets'] + [result['visual']['caption']],
                                      candidate['bullets'] + [candidate['visual']['caption']])
                self.assertEqual(candidate, before)

    def test_literal_lists_and_insufficient_caption_space_are_not_rewritten(self):
        for bullet, caption in (("常量：1'b0、2'b00、" + '0' * 46, '原图'),
                                ('接口：A(a、b)、' + 'c' * 46, '原图'),
                                (self.candidate['bullets'][0], '图注' * 40)):
            with self.subTest(bullet=bullet):
                candidate = {**self.candidate, 'bullets': [bullet] * 4,
                             'visual': {**self.candidate['visual'], 'caption': caption}}
                result = bind_planned_asset(candidate, self.page, self.assets, self.template)
                self.assertEqual(result['bullets'], candidate['bullets'])
                self.assertEqual(result['visual']['caption'], caption)

    def test_image_caption_estimate_does_not_force_rewriting_fitting_facts(self):
        candidate = {**self.candidate, 'bullets': self.fixed_bullets,
                     'visual': {**self.candidate['visual'], 'caption': '接口说明' * 25}}
        result = self.validate(candidate)
        self.assertEqual(result['visual']['caption'], candidate['visual']['caption'])
        self.assertEqual(result['bullets'], candidate['bullets'])

    def test_title_only_error_does_not_unlock_other_fields(self):
        candidate = {**self.candidate, 'bullets': self.fixed_bullets, 'title': '长标题' * 40}
        with self.assertRaises(StructuredOutputError) as raised:
            self.validate(candidate)
        self.assertEqual(raised.exception.repair_paths, ('title',))

    def test_reflow_still_rejects_oversize_text_and_honors_stricter_template(self):
        with self.assertRaises(StructuredOutputError) as raised:
            self.validate(self.candidate, {'limits': {'max_bullets': 3, 'bullet_chars': 28}})
        self.assertEqual(set(raised.exception.repair_paths), {'bullets', 'visual.caption'})
        self.assertIn('28', str(raised.exception))
        self.assertIn('3', str(raised.exception))


if __name__ == '__main__':
    unittest.main()
