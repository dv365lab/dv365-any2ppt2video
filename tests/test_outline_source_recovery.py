"""Incremental outlines recover uncited sources without rewriting verified pages."""
import copy
import json
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMError
from authoring.outline_pipeline import chunk_sources
from authoring.planning import Planner
from tests.test_outline_incremental_pipeline import STRUCTURE, outline, page, unit


class OutlineSourceRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.sources = [
            {'id': 'doc:s0001', 'text': '旧事实。' * 750},
            {'id': 'doc:s0002', 'text': '已识别的新事实。' * 180},
            {'id': 'doc:s0003', 'text': 'Camera通过AXI-Stream向Filter发送数据。'},
        ]
        self.assertEqual(len(chunk_sources(self.sources)), 2)
        self.old_units = [unit(index) for index in range(1, 13)]
        self.units = [*self.old_units, unit(13, 'doc:s0002')]
        self.first = outline(self.old_units)
        self.pending = outline(self.units)
        self.missing_unit = {'id': 'unit_01', 'title': '图像输入数据通路',
            'objective': '理解Camera到Filter的连接方向',
            'facts': ['Camera通过AXI-Stream向Filter发送数据'],
            'source_refs': ['doc:s0003']}
        self.client = LLMClient(LLMConfig(model='test', retries=0, repair_retries=0,
                                         max_tokens=16384, timeout=600))
        self.messages = []
        self.planner = Planner(self.client, visuals='off', progress=self.messages.append)

    def checkpoint(self):
        return {'next_chunk': 1, 'units_chunk': 1, 'structure': copy.deepcopy(STRUCTURE),
                'context': '首块完成', 'outline': copy.deepcopy(self.first),
                'learning_units': copy.deepcopy(self.units), 'pending_chunk': 1,
                'pending_outline': copy.deepcopy(self.pending)}

    def recovered_page(self):
        candidate = page(self.missing_unit)
        candidate.pop('learning_unit_ids')
        return {'slides': [candidate]}

    def generate(self, responses, **options):
        encoded = [item if isinstance(item, Exception) else json.dumps(
            {'source_kind': 'text', **item} if 'learning_units' in item else item, ensure_ascii=False)
            for item in responses]
        with patch.object(LLMClient, 'complete', autospec=True, side_effect=encoded) as complete:
            result = self.planner.generate_outline(self.sources, slide_count=None, **options)
        return result, complete

    def test_unbound_source_gets_local_units_and_pages_without_rewriting_old_outline(self):
        checkpoint, saved, ready = self.checkpoint(), [], []
        before = copy.deepcopy((checkpoint, self.sources))
        result, complete = self.generate([{'learning_units': [self.missing_unit]}, self.recovered_page()],
            checkpoint=checkpoint, checkpoint_ready=saved.append, learning_units_ready=ready.append)
        self.assertEqual(complete.call_count, 2)
        client, _, prompt = complete.call_args_list[0].args
        self.assertIn('遗漏来源局部分析', prompt)
        self.assertNotIn('existing_outline', prompt)
        self.assertNotIn(self.old_units[0]['title'], prompt)
        self.assertNotIn(self.sources[0]['text'], prompt)
        self.assertLessEqual(client.config.max_tokens, 4096)
        self.assertLessEqual(client.config.timeout, 90)
        self.assertTrue(complete.call_args_list[1].args[2].startswith('当前阶段：教学大纲局部补页'))
        self.assertEqual(result['slides'][:len(self.pending['slides'])], self.pending['slides'])
        self.assertEqual(result['learning_units'][:len(self.units)], self.units)
        recovered = result['learning_units'][-1]
        self.assertNotIn(recovered['id'], {item['id'] for item in self.units})
        self.assertEqual(recovered['facts'], self.missing_unit['facts'])
        self.assertEqual(result['slides'][-1]['learning_unit_ids'], [recovered['id']])
        self.assertEqual(result['slides'][-1]['source_refs'], ['doc:s0003'])
        self.assertEqual((checkpoint, self.sources), before)
        self.assertEqual(saved[-1]['next_chunk'], 2)
        self.assertEqual(ready[-1], result['learning_units'])
        self.assertNotIn('pending_outline', saved[-1])

    def test_page_failure_keeps_identified_source_units_and_resume_only_generates_page(self):
        saved = []
        with self.assertRaisesRegex(LLMError, '补页超时'):
            self.generate([{'learning_units': [self.missing_unit]}, LLMError('补页超时')],
                          checkpoint=self.checkpoint(), checkpoint_ready=saved.append)
        pending = saved[-1]
        self.assertEqual(pending['next_chunk'], 1)
        self.assertEqual(len(pending['learning_units']), len(self.units) + 1)
        self.assertEqual(pending['pending_outline']['learning_units'], pending['learning_units'])
        self.assertEqual(pending['outline'], self.first)
        result, complete = self.generate([self.recovered_page()], checkpoint=pending)
        self.assertEqual(complete.call_count, 1)
        self.assertTrue(complete.call_args.args[2].startswith('当前阶段：教学大纲局部补页'))
        self.assertEqual(result['slides'][:len(self.pending['slides'])], self.pending['slides'])

    def test_missing_source_already_in_ledger_only_requires_affected_unit_page(self):
        checkpoint = self.checkpoint()
        checkpoint['learning_units'][-1]['source_refs'].append('doc:s0003')
        checkpoint['pending_outline']['learning_units'] = copy.deepcopy(checkpoint['learning_units'])
        patch_page = page(checkpoint['learning_units'][-1])
        result, complete = self.generate([{'slides': [patch_page]}], checkpoint=checkpoint)
        self.assertEqual(complete.call_count, 1)
        self.assertTrue(complete.call_args.args[2].startswith('当前阶段：教学大纲局部补页'))
        self.assertEqual(result['learning_units'], checkpoint['learning_units'])
        self.assertEqual(result['slides'][:len(self.pending['slides'])], self.pending['slides'])
        self.assertIn('doc:s0003', result['slides'][-1]['source_refs'])

    def test_analysis_failure_preserves_draft_without_pretending_source_was_covered(self):
        saved = []
        with self.assertRaisesRegex(LLMError, '来源分析超时'):
            self.generate([LLMError('来源分析超时')], checkpoint=self.checkpoint(), checkpoint_ready=saved.append)
        self.assertEqual(saved[-1]['next_chunk'], 1)
        self.assertEqual(saved[-1]['pending_outline'], self.pending)
        self.assertEqual(saved[-1]['learning_units'], self.units)

    def test_unknown_references_in_recovered_units_are_not_rebound_or_accepted(self):
        invalid = {**self.missing_unit, 'source_refs': ['future:s0001']}
        saved = []
        with self.assertRaisesRegex(LLMError, '不存在的资料 id'):
            self.generate([{'learning_units': [invalid]}], checkpoint=self.checkpoint(), checkpoint_ready=saved.append)
        self.assertEqual(saved[-1]['learning_units'], self.units)
        self.assertEqual(saved[-1]['pending_outline'], self.pending)

    def test_recovery_does_not_consume_future_source_or_unread_tail(self):
        self.sources.append({'id': 'doc:s0004', 'text': 'FUTURE_SENTINEL' * 150})
        self.assertEqual(len(chunk_sources(self.sources)), 3)
        saved = []

        class RecoveredChunk(Exception):
            pass

        def stop_after_chunk(state):
            saved.append(state)
            if state['next_chunk'] == 2:
                raise RecoveredChunk

        replies = [json.dumps(value, ensure_ascii=False) for value in [
            {'source_kind': 'text', 'learning_units': [self.missing_unit]}, self.recovered_page()]]
        with patch.object(LLMClient, 'complete', autospec=True, side_effect=replies) as complete:
            with self.assertRaises(RecoveredChunk):
                self.planner.generate_outline(self.sources, slide_count=None, checkpoint=self.checkpoint(),
                                              checkpoint_ready=stop_after_chunk)
        self.assertEqual(complete.call_count, 2)
        for call in complete.call_args_list:
            self.assertNotIn('FUTURE_SENTINEL', call.args[2])
            self.assertNotIn('doc:s0004', call.args[2])
        self.assertEqual(saved[-1]['next_chunk'], 2)
        self.assertNotIn('pending_outline', saved[-1])

    def test_cached_final_ledger_cannot_drop_locally_recovered_units_on_resume(self):
        saved = []
        with self.assertRaisesRegex(LLMError, '补页超时'):
            self.generate([{'learning_units': [self.missing_unit]}, LLMError('补页超时')],
                          checkpoint=self.checkpoint(), checkpoint_ready=saved.append)
        pending = copy.deepcopy(saved[-1])
        # Re-enter final-chunk ledger selection with the older complete-ledger cache.
        pending['units_chunk'] = 0
        result, complete = self.generate([self.recovered_page()], checkpoint=pending, learning_units=self.units)
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(result['learning_units'], saved[-1]['learning_units'])

    def label_response(self, quotes):
        return {'source_kind': 'diagram_labels', 'learning_units': [
            {**self.missing_unit, 'facts': ['不能把这个没有原文依据的模型概括当作事实'],
             'source_quotes': quotes}]}

    def test_diagram_labels_form_one_verbatim_overview_not_invented_module_lessons(self):
        self.sources[-1]['text'] = 'Camera\nCPU\nAXI-Stream\nAXI Data Mover\nFilter\n1280'
        saved = []
        result, complete = self.generate([self.label_response(
            [['Camera', 'CPU', 'Filter'], ['AXI-Stream', 'AXI Data Mover']])],
            checkpoint=self.checkpoint(), checkpoint_ready=saved.append)
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(result['slides'][:13], self.pending['slides'])
        recovered = result['learning_units'][-1]
        # Grouping is program-owned: labels share one point while it fits 150 characters.
        self.assertEqual(recovered['facts'], ['原文可辨标注：Camera、CPU、Filter、AXI-Stream、AXI Data Mover'])
        last = result['slides'][-1]
        self.assertEqual(last['content_points'][:1], recovered['facts'])
        self.assertIn('不能据此推断', last['content_points'][-1])
        self.assertEqual(last.get('visual_kind', 'none'), 'none')
        self.assertNotIn('不能把这个没有原文依据的模型概括当作事实', json.dumps(result, ensure_ascii=False))
        self.assertEqual(saved[-1]['next_chunk'], 2)
        for state in saved:
            if len(state['learning_units']) > len(self.units):
                self.assertTrue(any(page['learning_unit_ids'] == [recovered['id']]
                                    for page in (state.get('pending_outline') or state['outline'])['slides']))

    def test_unverifiable_quotes_are_excluded_and_only_no_evidence_is_rejected(self):
        self.sources[-1]['text'] = 'Camera\nCPU\nAXI-Stream\n1280'
        result, complete = self.generate([self.label_response([['Camera', 'umd']])],
                                         checkpoint=self.checkpoint())
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(result['learning_units'][-1]['facts'], ['原文可辨标注：Camera'])
        self.assertNotIn('umd', json.dumps(result, ensure_ascii=False))
        self.assertTrue(any('无法在原文逐字核对' in message and 'umd' in message for message in self.messages))
        for quotes in ([['Cam']], [['128']], [], [['umd', '128']]):
            with self.subTest(quotes=quotes):
                saved = []
                with self.assertRaisesRegex(LLMError, 'source_quotes'):
                    self.generate([self.label_response(quotes)], checkpoint=self.checkpoint(),
                                  checkpoint_ready=saved.append)
                self.assertEqual(saved[-1]['learning_units'], self.units)
                self.assertEqual(saved[-1]['pending_outline'], self.pending)

    def test_formatted_quote_lists_are_normalized_but_every_item_remains_verified(self):
        self.sources[-1]['text'] = 'Camera\nCPU\nAXI-Stream\n1280'
        result, complete = self.generate([self.label_response(
            [['原文可辨标注：Camera、CPU', 'AXI-Stream；1280']])], checkpoint=self.checkpoint())
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(result['learning_units'][-1]['facts'], ['原文可辨标注：Camera、CPU、AXI-Stream、1280'])
        for quote, kept in (('原文可辨标注：Camera、umd', 'Camera'), ('Camera；128', 'Camera'), ('CPU、', 'CPU')):
            with self.subTest(quote=quote):
                result, _ = self.generate([self.label_response([[quote]])], checkpoint=self.checkpoint())
                self.assertEqual(result['learning_units'][-1]['facts'], ['原文可辨标注：' + kept])

    def test_model_grouping_and_counts_never_fail_the_task(self):
        # The exact failure: eight groups, each formatted as a long labelled list.
        self.sources[-1]['text'] = 'Camera\nCPU\nFilter\nTransform\nHDMI\nPost Process\nSDRAM Controller'
        groups = [[f'原文可辨标注：{label}；{label}'] for label in
                  ('Camera', 'CPU', 'Filter', 'Transform', 'HDMI', 'Post Process', 'SDRAM Controller', 'Camera')]
        result, complete = self.generate([self.label_response(groups)], checkpoint=self.checkpoint())
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(result['learning_units'][-1]['facts'],
                         ['原文可辨标注：Camera、CPU、Filter、Transform、HDMI、Post Process、SDRAM Controller'])
        self.assertEqual(len(result['slides']), len(self.pending['slides']) + 1)

    def diagram_asset(self):
        self.sources[-1].update(locator='第 6 页', asset_ids=['asset_diagram'])
        return {'id': 'asset_diagram', 'source_refs': ['doc:s0003', 'doc:s0003f01'],
                'figure': {'document_id': 'doc', 'page': 6, 'complete': True,
                           'transcription': 'Camera\nCPU\nDRAM\nHDMI'}}

    def test_verified_same_page_image_supports_quotes_without_reading_future_source_text(self):
        self.planner.assets = [self.diagram_asset()]
        result, complete = self.generate([self.label_response([['Camera', 'DRAM', 'HDMI']])],
                                         checkpoint=self.checkpoint())
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(result['learning_units'][-1]['facts'], ['原文可辨标注：Camera、DRAM、HDMI'])
        self.assertEqual(result['slides'][-1]['source_refs'], ['doc:s0003'])
        self.assertNotIn('doc:s0003f01', complete.call_args.args[2])
        self.assertIn('当前来源原图的已校验读图', complete.call_args.args[2])
        self.assertNotIn('doc:s0003f01', json.dumps(result))

    def test_image_evidence_requires_complete_same_document_page_and_original_source_binding(self):
        for changes in ({'document_id': 'other'}, {'page': 7}, {'complete': False}):
            with self.subTest(changes=changes):
                asset = self.diagram_asset()
                asset['figure'].update(changes)
                self.planner.assets = [asset]
                with self.assertRaisesRegex(LLMError, 'source_quotes'):
                    self.generate([self.label_response([['DRAM']])], checkpoint=self.checkpoint())
        asset = self.diagram_asset()
        asset['source_refs'] = ['doc:s0003f01']
        self.planner.assets = [asset]
        with self.assertRaisesRegex(LLMError, 'source_quotes'):
            self.generate([self.label_response([['DRAM']])], checkpoint=self.checkpoint())

    def test_clean_vision_page_text_uses_normal_teaching_pages_not_verbatim_quotes(self):
        asset = self.diagram_asset()
        asset['figure']['page_text'] = self.sources[-1]['text']
        self.planner.assets = [asset]
        result, complete = self.generate([{'learning_units': [self.missing_unit]}, self.recovered_page()],
                                         checkpoint=self.checkpoint())
        self.assertEqual(complete.call_count, 2)
        self.assertNotIn('已校验读图', complete.call_args_list[0].args[2])
        self.assertTrue(complete.call_args_list[1].args[2].startswith('当前阶段：教学大纲局部补页'))
        self.assertEqual(result['learning_units'][-1]['facts'], self.missing_unit['facts'])

    def test_verified_figure_recovery_cannot_turn_ocr_labels_into_speculative_prose_units(self):
        self.planner.assets = [self.diagram_asset()]
        saved = []
        with self.assertRaisesRegex(LLMError, 'source_quotes'):
            self.generate([{'learning_units': [self.missing_unit]}],
                          checkpoint=self.checkpoint(), checkpoint_ready=saved.append)
        self.assertEqual(saved[-1]['pending_outline'], self.pending)
        self.assertEqual(saved[-1]['learning_units'], self.units)

    def test_same_page_figure_does_not_discard_independent_prose_conditions(self):
        self.planner.assets = [self.diagram_asset()]
        condition = '协议必须遵守条件A。'
        self.sources[-1]['text'] += '\n' + condition
        response = {'source_kind': 'mixed', 'learning_units': [
            {**self.missing_unit, 'source_quotes': [['Camera', 'DRAM']]},
            {**self.missing_unit, 'id': 'local_02', 'title': '独立协议条件',
             'facts': ['绝不能把无依据的模型推演当作原文条件'], 'source_quotes': [[condition]]}]}
        result, complete = self.generate([response], checkpoint=self.checkpoint())
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(result['slides'][:13], self.pending['slides'])
        self.assertEqual(result['learning_units'][-2]['facts'], ['原文依据：Camera、DRAM'])
        self.assertEqual(result['learning_units'][-1]['facts'], ['原文依据：' + condition])
        self.assertEqual(result['slides'][-1]['content_points'][0], '原文依据：' + condition)
        self.assertNotIn('绝不能把无依据的模型推演当作原文条件', json.dumps(result, ensure_ascii=False))

    def test_long_quotes_are_split_losslessly_within_the_outline_point_limit(self):
        prefix = '原文可辨标注：'
        for size in (150, 151, 400):
            with self.subTest(size=size):
                quote = 'X' * (size - len(prefix))
                self.sources[-1]['text'] = quote
                result, complete = self.generate([self.label_response([[quote]])], checkpoint=self.checkpoint())
                self.assertEqual(complete.call_count, 1)
                facts = [fact for unit in result['learning_units'][len(self.units):] for fact in unit['facts']]
                self.assertTrue(all(len(fact) <= 150 for fact in facts))
                self.assertEqual(''.join(fact.removeprefix(prefix).replace('、', '') for fact in facts), quote)
                if size == 150:
                    self.assertEqual(facts, [prefix + quote])

    def test_per_label_units_are_merged_into_one_overview_page(self):
        self.sources[-1]['text'] = 'Camera\nCPU\nHDMI'
        response = self.label_response(['Camera'])
        response['learning_units'] += [{**self.missing_unit, 'id': f'local_0{index}', 'source_quotes': [label]}
                                       for index, label in enumerate(('CPU', 'HDMI'), 2)]
        result, complete = self.generate([response], checkpoint=self.checkpoint())
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(len(result['learning_units']), len(self.units) + 1)
        self.assertEqual(result['learning_units'][-1]['facts'], ['原文可辨标注：Camera、CPU、HDMI'])
        self.assertEqual(len(result['slides']), len(self.pending['slides']) + 1)

    def test_verbatim_continuations_receive_unique_ids_and_keep_every_quote(self):
        self.planner.assets = [self.diagram_asset()]
        quotes = ["reg [31:0] dout;", "always @ (posedge clk or negedge rstn)",
                  "begin: dff_enable", "if (!rstn)", "dout <= 32'h0;",
                  "else if (en)", "dout <= din;", "end"]
        self.sources[-1]['text'] = '\n'.join(quotes)
        response = {'source_kind': 'mixed', 'learning_units': [
            {**self.missing_unit, 'source_quotes': quotes}]}
        before = copy.deepcopy(response)
        saved = []
        result, complete = self.generate([response], checkpoint=self.checkpoint(),
                                         checkpoint_ready=saved.append)
        recovered = result['learning_units'][len(self.units):]
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(len(recovered), 2)
        self.assertEqual(len({item['id'] for item in result['learning_units']}), len(self.units) + 2)
        self.assertTrue(recovered[-1]['title'].endswith('（续 2）'))
        facts = '\n'.join(fact for item in recovered for fact in item['facts'])
        for quote in quotes:
            self.assertIn(quote, facts)
        self.assertEqual(result['slides'][:len(self.pending['slides'])], self.pending['slides'])
        for item, slide in zip(recovered, result['slides'][len(self.pending['slides']):]):
            self.assertEqual(slide['learning_unit_ids'], [item['id']])
            self.assertEqual(slide['source_refs'], ['doc:s0003'])
            self.assertEqual(slide['content_points'][:-1], item['facts'])
        self.assertEqual(saved[-1]['next_chunk'], 2)
        self.assertEqual(response, before)
        resumed, complete = self.generate([], checkpoint=saved[-1])
        complete.assert_not_called()
        self.assertEqual(resumed, result)

    def test_multiple_new_units_keep_successful_pages_when_later_page_times_out(self):
        second = {**self.missing_unit, 'id': 'local_02', 'title': '第二个独立任务'}
        saved = []
        with self.assertRaisesRegex(LLMError, '第二页超时'):
            self.generate([{'learning_units': [self.missing_unit, second]},
                           self.recovered_page(), LLMError('第二页超时')],
                          checkpoint=self.checkpoint(), checkpoint_ready=saved.append)
        pending = saved[-1]
        self.assertEqual(len(pending['learning_units']), len(self.units) + 2)
        completed = copy.deepcopy(pending['pending_outline']['slides'])
        result, complete = self.generate([self.recovered_page()], checkpoint=pending)
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(result['slides'][:len(completed)], completed)
        self.assertEqual(result['slides'][-1]['learning_unit_ids'], [pending['learning_units'][-1]['id']])

    def test_subsequent_chunk_preserves_locally_recovered_units_and_pages(self):
        self.sources.append({'id': 'doc:s0004', 'text': 'FUTURE_SENTINEL' * 150})
        saved = []

        class RecoveredChunk(Exception):
            pass

        def stop_after_chunk(state):
            saved.append(state)
            if state['next_chunk'] == 2:
                raise RecoveredChunk

        with self.assertRaises(RecoveredChunk):
            self.generate([{'learning_units': [self.missing_unit]}, self.recovered_page()],
                          checkpoint=self.checkpoint(), checkpoint_ready=stop_after_chunk)
        pending = saved[-1]
        third = unit(14, 'doc:s0004')
        ledger = [*pending['learning_units'], third]
        ready = []
        result, complete = self.generate([{'learning_units': ledger}, {'slides': [page(third)]}],
            checkpoint=pending, learning_units_ready=ready.append)
        self.assertEqual(complete.call_count, 2)
        self.assertIn(pending['learning_units'][-1]['id'], complete.call_args_list[0].args[2])
        self.assertEqual(result['slides'][:-1], pending['outline']['slides'])
        self.assertEqual(result['learning_units'], ledger)
        self.assertEqual(ready[-1], ledger)

    def test_local_page_cannot_hide_another_omitted_source_with_an_unsupported_citation(self):
        self.sources.append({'id': 'doc:s0004', 'text': '另一个尚未分析的独立事实。'})
        invalid_page = self.recovered_page()
        invalid_page['slides'][0]['source_refs'].append('doc:s0004')
        saved = []

        def respond(system, prompt, validator, **options):
            self.assertTrue(system)
            self.assertLessEqual(options['max_recovery_tokens'], 8192)
            if '遗漏来源局部分析' in prompt:
                return validator({'source_kind': 'text', 'learning_units': [self.missing_unit]})
            return validator(invalid_page)

        with patch.object(LLMClient, 'generate_json', side_effect=respond) as generate:
            with self.assertRaisesRegex(LLMError, '局部补页引用未提供的来源：doc:s0004'):
                self.planner.generate_outline(self.sources, slide_count=None, checkpoint=self.checkpoint(),
                                              checkpoint_ready=saved.append)
        self.assertEqual(generate.call_count, 2)
        self.assertEqual(saved[-1]['next_chunk'], 1)
        self.assertNotIn('doc:s0004', {ref for page in saved[-1]['pending_outline']['slides']
                                     for ref in page['source_refs']})

    def test_source_recovery_reuses_lossless_page_compaction_at_the_100_page_boundary(self):
        for index in range(87):
            item = page(self.units[-1], len(self.pending['slides']) + 1)
            item.update(title=f'已有证据 {index}', content_points=[f'必须保留的事实 {index}'])
            self.pending['slides'].append(item)
        self.assertEqual(len(self.pending['slides']), 100)
        before = {text for item in self.pending['slides'] for text in [item['title'], *item['content_points']]}
        self.sources[-1]['text'] = 'Camera\nCPU\nFilter'
        result, complete = self.generate([self.label_response([['Camera', 'CPU', 'Filter']])],
                                         checkpoint=self.checkpoint())
        self.assertEqual(complete.call_count, 1)
        self.assertLessEqual(len(result['slides']), 100)
        after = {text for item in result['slides'] for text in [item['title'], *item['content_points']]}
        self.assertTrue(before <= after)
        self.assertEqual(result['learning_units'][:len(self.units)], self.units)
        self.assertEqual([item['index'] for item in result['slides']], list(range(1, len(result['slides']) + 1)))

    def test_source_recovery_adds_a_101st_independent_unit_and_page(self):
        from authoring.outline_repair import repair_outline_source_coverage
        self.old_units = [unit(index) for index in range(1, 101)]
        self.units = copy.deepcopy(self.old_units)
        self.first = outline(self.old_units)
        self.pending = outline(self.units)
        self.sources[-1]['text'] = 'Camera'
        with patch.object(LLMClient, 'complete', return_value=json.dumps(self.label_response(['Camera']))) as complete:
            result = repair_outline_source_coverage(self.planner, self.pending,
                required_refs={'doc:s0001', 'doc:s0003'}, sources=[self.sources[0], self.sources[-1]],
                template={}, options={'slide_count': None, 'outline_detail': 'detailed'})
        complete.assert_called_once()
        self.assertEqual(result['slides'][:100], self.pending['slides'])
        self.assertEqual(len(result['learning_units']), 101)
        self.assertEqual(len(result['slides']), 101)


if __name__ == '__main__':
    unittest.main()
