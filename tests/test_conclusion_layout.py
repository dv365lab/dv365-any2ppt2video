"""Regression coverage for conclusions exceeding a template's closing capacity."""
import copy
import unittest

from authoring import content_contract
from authoring.llm import StructuredOutputError
from authoring.planning import validate_slide_content, validate_template_content


class ConclusionLayoutTests(unittest.TestCase):
    def setUp(self):
        self.template = {
            'available_layouts': ['content', 'closing'],
            'limits': {'title_chars': 22, 'subtitle_chars': 30, 'max_bullets': 4,
                       'bullet_chars': 50, 'closing_bullet_chars_total': 40,
                       'layout_limits': {'closing': {'title_chars': 14, 'bullet_chars_total': 40}}},
        }
        self.page = {
            'index': 51, 'title': '核心结论', 'layout': 'closing', 'slide_type': 'conclusion',
            'content_points': ['Gen3 x4的单向编码后理论上限约为3.94GB/s，应用实测3.20GB/s存在合理差距',
                               '计算时需严格区分GT/s、Gb/s、GB/s、GiB/s，避免单位混淆'],
            'source_refs': ['source:1'], 'visual_kind': 'none',
        }

    def normalize(self, page=None, template=None):
        return content_contract.normalize_outline_layout(
            self.page if page is None else page, self.template if template is None else template)

    def test_substantive_conclusion_uses_available_content_layout_without_mutation(self):
        original, template = copy.deepcopy(self.page), copy.deepcopy(self.template)
        result = self.normalize()
        self.assertEqual(result, {**original, 'layout': 'content'})
        self.assertIsNot(result, self.page)
        self.assertEqual(self.page, original)
        self.assertEqual(self.template, template)

    def test_total_counts_separator_and_keeps_exact_capacity(self):
        page = {**self.page, 'content_points': ['甲' * 20, '乙' * 17]}
        self.assertIs(self.normalize(page), page)
        page = {**page, 'content_points': ['甲' * 20, '乙' * 18]}
        self.assertEqual(self.normalize(page)['layout'], 'content')

    def test_subtitle_and_bullets_capacity_is_respected(self):
        template = {'available_layouts': ['closing', 'content'], 'limits': {
            'layout_limits': {'closing': {'subtitle_and_bullets_chars_total': 36}}}}
        self.assertEqual(self.normalize(template=template)['layout'], 'content')

    def test_short_or_unrestricted_or_unsupported_pages_are_unchanged(self):
        cases = [
            ({**self.page, 'slide_type': 'thankyou'}, self.template),
            ({**self.page, 'layout': 'content'}, self.template),
            ({**self.page, 'content_points': ['感谢观看']}, self.template),
            (self.page, {}),
            (self.page, {'available_layouts': ['closing', 'content'], 'limits': {}}),
            (self.page, {**self.template, 'available_layouts': ['closing']}),
            (self.page, {'limits': self.template['limits']}),
        ]
        for page, template in cases:
            with self.subTest(page=page, template=template):
                self.assertIs(self.normalize(page, template), page)
        self.assertIs(content_contract.normalize_outline_layout(self.page, None), self.page)

    def test_invalid_outline_content_is_left_for_schema_validation(self):
        for points in (None, 'not an array', [None], [123], []):
            page = {**self.page, 'content_points': points}
            with self.subTest(points=points):
                self.assertIs(self.normalize(page), page)

    def test_actual_failed_closing_payload_is_preserved_on_content_layout(self):
        bullets = [
            'Gen3 x4编码后上限3.94GB/s，实测3.20GB/s属正常',
            'GT/s/Gb/s/GB/s/GiB/s必须区分，避免单位混淆',
            'Gen6/Gen7 GT/s已含PAM4效应，不可重复乘2',
            'Flit用236/256系数，禁用128/130，不可重复扣减',
        ]
        self.assertEqual(len(' · '.join(bullets)), 134)
        candidate = {**self.page, 'subtitle': '', 'bullets': bullets, 'columns': [],
                     'visual': {'kind': 'none', 'caption': '纯文字结论'}}
        with self.assertRaises(StructuredOutputError):
            validate_slide_content(candidate, {'source:1'}, self.page, template=self.template)
        expected = self.normalize()
        result = validate_slide_content({**candidate, 'layout': expected['layout']},
                                        {'source:1'}, expected, template=self.template)
        self.assertEqual(result['bullets'], bullets)
        self.assertEqual(result['slide_type'], 'conclusion')


class TemplateRepairPathsTests(unittest.TestCase):
    def slide(self, **changes):
        return {'layout': 'closing', 'title': '核心结论', 'subtitle': '', 'bullets': [], 'columns': [], **changes}

    def test_total_error_identifies_only_bullets_and_explains_current_budget(self):
        slide = self.slide(bullets=['Gen3 x4编码后3.94GB/s，实测3.20GB/s', 'Gen6/Gen7 GT/s含PAM4勿重复乘2'])
        with self.assertRaises(StructuredOutputError) as raised:
            validate_template_content(slide, {'limits': {'closing_bullet_chars_total': 40}})
        self.assertEqual(raised.exception.repair_paths, ('bullets',))
        message = str(raised.exception)
        for fragment in ('当前 56', '分隔符 3', '超出 16', '32 字符'):
            self.assertIn(fragment, message)

    def test_combined_total_marks_subtitle_and_bullets(self):
        with self.assertRaises(StructuredOutputError) as raised:
            validate_template_content(self.slide(subtitle='甲' * 20, bullets=['乙' * 20]),
                                      {'limits': {'subtitle_and_bullets_chars_total': 36}})
        self.assertEqual(raised.exception.repair_paths, ('bullets', 'subtitle'))
        self.assertIn('当前 43', str(raised.exception))
        self.assertIn('分隔符 3', str(raised.exception))

    def test_all_template_failures_accumulate_exact_paths(self):
        slide = self.slide(title='甲' * 5, bullets=['乙' * 5], columns=[{'title': '丙' * 5, 'bullets': ['丁' * 5]}])
        with self.assertRaises(StructuredOutputError) as raised:
            validate_template_content(slide, {'available_layouts': ['content'], 'limits': {
                'title_chars': 4, 'bullet_chars': 4, 'column_title_chars': 4, 'column_bullet_chars': 4}})
        self.assertEqual(raised.exception.repair_paths, ('bullets', 'columns', 'layout', 'title'))
        self.assertIsInstance(raised.exception, ValueError)

    def test_outer_page_validator_keeps_precise_template_path(self):
        slide = self.slide(index=1, slide_type='thankyou', source_refs=['source:1'], bullets=['甲' * 20, '乙' * 20])
        with self.assertRaises(StructuredOutputError) as raised:
            validate_slide_content(slide, {'source:1'}, slide, template={'limits': {'closing_bullet_chars_total': 40}})
        self.assertEqual(raised.exception.repair_paths, ('bullets',))


if __name__ == '__main__':
    unittest.main()
