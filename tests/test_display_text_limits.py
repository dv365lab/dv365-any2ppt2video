"""Visible text may remove optional CJK spacing, never technical content."""
import unittest

from authoring.planning import validate_slide_content


class DisplayTextLimitsTests(unittest.TestCase):
    def page(self, text):
        return {'index': 1, 'title': '容量', 'subtitle': '', 'bullets': [text], 'columns': [],
                'layout': 'content', 'slide_type': 'content', 'source_refs': ['source1']}

    def validate(self, page, maximum):
        return validate_slide_content(page, {'source1'}, page,
                                      template={'limits': {'bullet_chars': maximum}})

    def test_near_limit_keeps_all_digits_units_and_latin_word_boundaries(self):
        text = 'TLP 占比 92.1875%，Gen6/Gen7 x16 约 118/236 GB/s'
        result = self.validate(self.page(text), 40)['bullets'][0]
        self.assertEqual(result, 'TLP占比92.1875%，Gen6/Gen7 x16约118/236 GB/s')
        self.assertLessEqual(len(result), 40)

    def test_in_limit_text_and_source_identifiers_are_unchanged(self):
        page = self.page('TLP 占比 92.1875%')
        self.assertEqual(self.validate(page, 40)['bullets'], page['bullets'])
        self.assertEqual(self.validate(page, 40)['source_refs'], ['source1'])

    def test_oversized_content_is_not_truncated_or_rounded(self):
        for text in ('Transaction Layer Packet 118/236 GB/s', '占比92.1875%，单向118 GB/s'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.validate(self.page(text), 15)

    def test_literal_code_paths_and_non_ascii_spacing_are_not_rewritten(self):
        for text in ('读取 `中文 file.txt`', '期望值为 "开 始"', '读取 中文 file.txt',
                     '读取 C:/tmp/中文 data', '读取 /tmp/中文 data', '读取 ./中文 data',
                     '读取 ../中文 data', '打开 tmp/中文 data',
                     'TLP\u00a0占比92.1875%', '中文 词组', 'TLP\t占比92.1875%'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.validate(self.page(text), len(text) - 1)

    def test_title_and_subtitle_use_the_same_safe_spacing_rule(self):
        page = {**self.page('内容'), 'title': 'Gen6 单向带宽', 'subtitle': 'TLP 区域'}
        result = validate_slide_content(page, {'source1'}, page,
                 template={'limits': {'title_chars': 8, 'subtitle_chars': 5}})
        self.assertEqual(result['title'], 'Gen6单向带宽')
        self.assertEqual(result['subtitle'], 'TLP区域')


if __name__ == '__main__':
    unittest.main()
