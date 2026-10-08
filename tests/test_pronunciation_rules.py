import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

import ppt2video as p


class PronunciationRuleTests(unittest.TestCase):
    def test_hex_literals_preserve_leading_zeros_and_spell_a_to_f(self):
        pats = p.build_pron_patterns({})
        self.assertEqual('地址十六进制 一 零 零 零，数据十六进制 零 零 A F。',
                         p.apply_pron('地址0x1000，数据0X00aF。', pats))
        self.assertEqual('十六进制 零 零 一 零', p.apply_pron('0x00_10', pats))
        self.assertEqual('十六进制 D E A D B E E F', p.apply_pron('0xdeadbeef', pats))
        self.assertEqual('地址十六进制 一 零 零 零',
                         p.apply_pron('地址0x1000', p.build_pron_patterns({'地址0x1': '不应吞掉数据'})))

    def test_invalid_hex_and_identifiers_are_not_partially_rewritten(self):
        text = '0x 0xG1 0x12GH addr_0x1000 my0x10'
        self.assertEqual(text, p.apply_pron(text, p.build_pron_patterns({})))

    def test_unknown_uppercase_acronyms_are_spelled_and_mixed_words_are_preserved(self):
        pats = p.build_pron_patterns({})
        self.assertEqual('I O M M U A X I M M I O D D R 四 SystemVerilog item_done',
            p.apply_pron('IOMMU AXI MMIO DDR4 SystemVerilog item_done', pats))

    def test_global_file_is_reloaded_and_task_terms_override_case_insensitively(self):
        from pronunciation import load_pronunciation_rules
        with tempfile.TemporaryDirectory() as tmp:
            rules = Path(tmp) / 'rules.json'
            task = Path(tmp) / 'terms.json'
            data = {'schema_version': 1, 'read_hex': True, 'hex_prefix': '十六进制',
                    'spell_uppercase_acronyms': True, 'case_sensitive_terms': False,
                    'terms': {'PCIe': 'P C I E', 'IOMMU': 'I O M M U'}, 'regex_rules': []}
            rules.write_text(json.dumps(data), encoding='utf-8')
            patterns = p.build_pron_patterns(**load_pronunciation_rules(rules_path=rules))
            self.assertEqual('P C I E I O M M U', p.apply_pron('pcie iommu', patterns))
            data['terms']['IOMMU'] = '地址转换单元'
            rules.write_text(json.dumps(data), encoding='utf-8')
            patterns = p.build_pron_patterns(**load_pronunciation_rules(rules_path=rules))
            self.assertEqual('地址转换单元', p.apply_pron('iommu', patterns))
            task.write_text(json.dumps({'PCIE': '我的接口读法'}), encoding='utf-8-sig')
            patterns = p.build_pron_patterns(**load_pronunciation_rules(task, rules_path=rules))
            self.assertEqual('我的接口读法', p.apply_pron('PCIe', patterns))

    def test_append_regex_rule_keeps_its_capture_groups_and_does_not_chain(self):
        from pronunciation import load_pronunciation_rules
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'rules.json'
            path.write_text(json.dumps({'schema_version': 1, 'terms': {'兆赫兹': '不要再次替换'},
                'regex_rules': [{'pattern': r'(\d+)MHz', 'replacement': r'\g<1> 兆赫兹'}]}), encoding='utf-8')
            pats = p.build_pron_patterns(**load_pronunciation_rules(rules_path=path))
            self.assertEqual('200 兆赫兹 I O M M U', p.apply_pron('200MHz IOMMU', pats))
            cues = p.split_cues('频率为200MHz并调用IOMMU。', 5, pats)
            self.assertTrue(any('200MHz' in cue for cue in cues))

    def test_ssml_escapes_new_expansions_and_retains_existing_phonemes(self):
        pats = p.build_pron_patterns({'重庆': {'phoneme': 'ch ong 2 q ing 4'}})
        body = p.pron_ssml('重庆 & IOMMU 0xA0 <', pats)
        element = ET.fromstring('<root>' + body + '</root>')
        self.assertEqual(element.find('phoneme').text, '重庆')
        plain = ''.join(element.itertext())
        self.assertIn('I O M M U 十六进制 A 零', plain)
        self.assertIn('&lt;', body)

    def test_append_dynamic_digit_rule_without_changing_code(self):
        from pronunciation import load_pronunciation_rules
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'rules.json'
            path.write_text(json.dumps({'regex_rules': [{'name': '二进制逐位',
                'pattern': r'(?<![A-Za-z0-9_])0[bB](?P<data>[01]+)(?![A-Za-z0-9_])',
                'mode': 'spell_characters', 'group': 'data', 'prefix': '二进制'}]}), encoding='utf-8')
            pats = p.build_pron_patterns(**load_pronunciation_rules(rules_path=path))
            self.assertEqual('二进制 零 零 一 零 十六进制 A 零', p.apply_pron('0b0010 0xA0', pats))

    def test_subtitle_splitting_never_breaks_a_hex_token_or_acronym(self):
        text = '设备通过IOMMU访问0x000000001234ABCD地址。'
        cues = p.split_cues(text, 8)
        self.assertEqual(text, ''.join(cues))
        self.assertTrue(any('0x000000001234ABCD' in cue for cue in cues))
        self.assertTrue(any('IOMMU' in cue for cue in cues))
        spoken = ' '.join(p.apply_pron(cue, p.build_pron_patterns({})) for cue in cues)
        self.assertIn('十六进制 零 零 零 零 零 零 零 零 一 二 三 四 A B C D', spoken)

    def test_disabling_defaults_retains_explicit_task_overrides(self):
        from pronunciation import load_pronunciation_rules
        with tempfile.TemporaryDirectory() as tmp:
            task = Path(tmp) / 'terms.json'
            task.write_text(json.dumps({'AXI': '我的总线'}), encoding='utf-8')
            pats = p.build_pron_patterns(**load_pronunciation_rules(task, no_default=True))
            self.assertEqual('0x10 IOMMU 我的总线', p.apply_pron('0x10 IOMMU AXI', pats))

    def test_backend_without_word_times_aligns_using_expanded_spoken_length(self):
        cues = ['0x0000', '下一步']
        spoken = [p.apply_pron(text, p.build_pron_patterns({})) for text in cues]
        result = p.align_cues(cues, spoken, None, 4)
        self.assertGreater(result[0][1] - result[0][0], 2.7)
        self.assertEqual([row[2] for row in result], cues)

    def test_review_keeps_table_rows_together_and_estimates_expanded_speech(self):
        slide = SimpleNamespace(index=1, title='读法', skip=False, hidden=False, has_speech=True,
            steps=1, fixed_dur=None, display_text='0x0000', segments=[p.Segment('text', '0x0000')])
        args = p.pipeline_args({'lead_in': 0, 'lead_out': 0})
        pats = p.build_pron_patterns({})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'review.md'
            total = p.write_review([slide], path, args, pats)
            rows = path.read_text(encoding='utf-8').splitlines()
            separator = next(i for i, row in enumerate(rows) if row.startswith('|---'))
            self.assertTrue(rows[separator + 1].startswith('| 1 |'))
            self.assertGreater(total, p.estimate_seconds(slide, args))

    def test_invalid_file_and_regex_fail_before_tts(self):
        from pronunciation import load_pronunciation_rules
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'rules.json'
            for data in ({'read_hex': 'true'}, {'unknown_setting': True},
                         {'regex_rules': [{'pattern': '[', 'replacement': 'x'}]},
                         {'regex_rules': [{'pattern': 'x', 'replacement': r'\g<missing>'}]},
                         {'regex_rules': [{'pattern': 'x', 'mode': 'spell_characters', 'group': 1}]},
                         {'regex_rules': [{'pattern': '.*?', 'replacement': 'x'}]}):
                with self.subTest(data=data):
                    path.write_text(json.dumps(data), encoding='utf-8')
                    with self.assertRaises(ValueError):
                        p.build_pron_patterns(**load_pronunciation_rules(rules_path=path))

    def test_result_files_cannot_overwrite_persistent_rules(self):
        from any2video_adapter import main as json_main
        from materials2video import main as materials_main
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rules = root / 'pronunciation.json'
            rules.write_text('{"read_hex":true}', encoding='utf-8')
            original = rules.read_bytes()
            job = root / 'job.json'
            job.write_text(json.dumps({'pptx': 'source.pptx'}), encoding='utf-8')
            source = root / 'source.md'
            source.write_text('AXI 0x10', encoding='utf-8')
            with patch('pronunciation.DEFAULT_RULES_PATH', rules):
                with patch('any2video_adapter.ppt2video.run_pipeline', side_effect=AssertionError('must protect before work')):
                    with self.assertRaises(ValueError):
                        json_main([str(job), '--result', str(rules)])
                with patch('authoring.workflow.run_workflow', side_effect=AssertionError('must protect before work')):
                    with self.assertRaises(ValueError):
                        materials_main([str(source), '--stage', 'ppt', '--template', 'clean', '--result', str(rules)])
            self.assertEqual(rules.read_bytes(), original)


class PronunciationGUITests(unittest.TestCase):
    def test_both_generation_tabs_open_the_same_persistent_file(self):
        import tkinter as tk
        from desktop_gui import DesktopApp
        from pronunciation import DEFAULT_RULES_PATH
        window = tk.Tk()
        window.withdraw()
        try:
            with patch('authoring.settings.load_public_settings', return_value={}):
                app = DesktopApp(window)
            with patch.object(app, 'open_path') as opened:
                for key in ('convert', 'materials'):
                    app.pron_rules_buttons[key].invoke()
                    self.assertEqual(Path(opened.call_args.args[0]), DEFAULT_RULES_PATH)
            app.closed = True
        finally:
            window.destroy()


if __name__ == '__main__':
    unittest.main()
