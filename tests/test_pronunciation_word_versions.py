import json
from pathlib import Path
import tempfile
import unittest

from pronunciation import DEFAULT_PRON_MAP, apply_pron, pron_ssml, build_pron_patterns, load_pronunciation_rules
from ppt2video import tts_cached


class WordVersionPronunciationTests(unittest.TestCase):
    def test_explicit_word_override_also_applies_to_numbered_versions(self):
        patterns = build_pron_patterns({'AMBA': 'Amba'})
        self.assertEqual(apply_pron('AMBA AMBA2 AMBA3 AMBA4 AMBA4.0 amba5.', patterns),
                         'Amba Amba 2 Amba 3 Amba 4 Amba 4.0 Amba 5.')

    def test_word_exception_and_initialisms_keep_their_existing_rules(self):
        patterns = build_pron_patterns({**DEFAULT_PRON_MAP, 'AMBA': 'Amba', 'IOMMU': 'I O M M U'})
        self.assertEqual(apply_pron('AMBA AMBA4 AXI4 AHB IOMMU 0x10', patterns),
                         'Amba Amba 4 A X I 四 A H B I O M M U 十六进制 一 零')

    def test_explicit_version_entry_and_custom_regex_keep_precedence(self):
        patterns = build_pron_patterns({'AMBA': 'Amba', 'AMBA4': 'Custom version four'})
        self.assertEqual(apply_pron('AMBA3 AMBA4', patterns), 'Amba 3 Custom version four')
        patterns = build_pron_patterns({'AMBA': 'Amba'}, rules={
            'regex_rules': [{'pattern': 'AMBA4', 'replacement': 'Regex override'}]})
        self.assertEqual(apply_pron('AMBA4', patterns), 'Regex override')

    def test_version_matching_does_not_rewrite_embedded_identifiers(self):
        patterns = build_pron_patterns({'AMBA': 'Amba'})
        text = 'myAMBA4 bus_AMBA4 AMBA4foo AMBA4_0 AMBA4.0foo'
        self.assertEqual(apply_pron(text, patterns), apply_pron(text, build_pron_patterns({})))
        self.assertNotIn('Amba', apply_pron(text, patterns))
        self.assertEqual(apply_pron('AMBA4X', patterns), 'A M B A 四 X')

    def test_case_sensitive_rule_and_ssml_preserve_their_contracts(self):
        patterns = build_pron_patterns({'AMBA': 'Amba'}, rules={'case_sensitive_terms': True})
        self.assertEqual(apply_pron('AMBA4 amba4', patterns), 'Amba 4 amba4')
        self.assertEqual(pron_ssml('AMBA4 & <', patterns), 'Amba 4 &amp; &lt;')

    def test_task_override_still_overrides_the_global_word_pronunciation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'terms.json'
            defaults = Path(tmp) / 'global.json'
            defaults.write_text(json.dumps({'terms': {'AMBA': 'Amba'}}), encoding='utf-8')
            path.write_text(json.dumps({'AMBA': 'A M B A', 'AMBA4': 'My custom version'}), encoding='utf-8')
            patterns = build_pron_patterns(**load_pronunciation_rules(path, rules_path=defaults))
            self.assertEqual(apply_pron('AMBA AMBA4', patterns), 'A M B A My custom version')

    def test_old_spelled_audio_is_not_reused_for_the_corrected_word_reading(self):
        class Backend:
            signature = 'same-voice-and-rate'
            ext = 'wav'
            def __init__(self):
                self.calls = []
            def synthesize(self, text, path):
                self.calls.append(text)
                path.write_bytes(b'local audio fixture')
        with tempfile.TemporaryDirectory() as tmp:
            cache, backend = Path(tmp), Backend()
            old, _, _ = tts_cached(backend, 'A M B A 四 is the target.', cache, False)
            corrected = apply_pron('AMBA4 is the target.', build_pron_patterns({'AMBA': 'Amba'}))
            new, _, reused = tts_cached(backend, corrected, cache, False)
            self.assertFalse(reused)
            self.assertNotEqual(old, new)
            self.assertTrue(old.is_file())
            self.assertEqual(backend.calls[-1], 'Amba 4 is the target.')
            self.assertTrue(tts_cached(backend, corrected, cache, False)[2])
            self.assertEqual(len(backend.calls), 2)


if __name__ == '__main__':
    unittest.main()
