"""Public CLI contract for fixed and content-driven slide counts."""
import io
import unittest
from contextlib import redirect_stderr

from materials2video import build_parser, workflow_options


class MaterialsPageCountTests(unittest.TestCase):
    def test_default_output_waits_for_outline_title_and_accepts_gui_controls(self):
        args = build_parser().parse_args(['source.md', '--result', 'done.json', '--visuals', 'auto',
                                         '--no-reasoning', '--reasoning-effort', 'low'])
        options = workflow_options(args)
        self.assertIsNone(options['output'])
        self.assertEqual(options['visuals'], 'auto')
        self.assertFalse(options['llm_overrides']['enable_reasoning'])
        self.assertEqual(options['llm_overrides']['reasoning_effort'], 'low')

    def test_auto_reaches_workflow_without_a_fixed_page_count(self):
        for value in ('auto', 'AUTO'):
            with self.subTest(value=value):
                args = build_parser().parse_args(['source.md', '--slides', value])
                self.assertIsNone(args.slides)
                self.assertIsNone(workflow_options(args)['slide_count'])

    def test_explicit_fixed_counts_and_default_remain_compatible(self):
        parser = build_parser()
        self.assertEqual(workflow_options(parser.parse_args(['source.md']))['slide_count'], 10)
        for count in (1, 8, 100):
            with self.subTest(count=count):
                args = parser.parse_args(['source.md', '--slides', str(count)])
                self.assertEqual(workflow_options(args)['slide_count'], count)

    def test_invalid_page_counts_fail_before_starting_generation(self):
        for value in ('0', '-1', '101', '2.5', 'abc', ''):
            with self.subTest(value=value):
                errors = io.StringIO()
                with redirect_stderr(errors), self.assertRaises(SystemExit) as failure:
                    build_parser().parse_args(['source.md', '--slides', value])
                self.assertEqual(failure.exception.code, 2)
                self.assertIn('--slides', errors.getvalue())


class MaterialsNotesLengthTests(unittest.TestCase):
    def test_auto_notes_and_auto_pages_reach_workflow_together(self):
        for value in ('auto', 'AUTO'):
            with self.subTest(value=value):
                args = build_parser().parse_args(['source.md', '--slides', 'auto', '--notes-words', value])
                options = workflow_options(args)
                self.assertIsNone(options['slide_count'])
                self.assertIsNone(options['notes_words'])

    def test_fixed_notes_length_and_default_remain_compatible(self):
        parser = build_parser()
        self.assertEqual(workflow_options(parser.parse_args(['source.md']))['notes_words'], 300)
        for count in (60, 300, 3000):
            with self.subTest(count=count):
                args = parser.parse_args(['source.md', '--notes-words', str(count)])
                self.assertEqual(workflow_options(args)['notes_words'], count)

    def test_invalid_notes_length_fails_before_model_call(self):
        for value in ('0', '-1', '59', '3001', '300.5', 'abc', ''):
            with self.subTest(value=value):
                errors = io.StringIO()
                with redirect_stderr(errors), self.assertRaises(SystemExit) as failure:
                    build_parser().parse_args(['source.md', '--notes-words', value])
                self.assertEqual(failure.exception.code, 2)
                self.assertIn('--notes-words', errors.getvalue())


if __name__ == '__main__':
    unittest.main()
