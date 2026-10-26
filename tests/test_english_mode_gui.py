"""The English PPT option is additive and reaches the real authoring CLI."""
import unittest
from unittest.mock import patch

from desktop_gui import DesktopApp, MATERIAL_STAGES, make_command, material_stage
from materials2video import DEFAULT_TEMPLATE, build_parser, workflow_options


ENGLISH_OPTION = '生成可编辑的PPT和详细备注（全英文）'


class EnglishModeCommandTests(unittest.TestCase):
    def test_english_option_routes_to_ppt_with_explicit_english_contract(self):
        self.assertIn(ENGLISH_OPTION, MATERIAL_STAGES)
        self.assertEqual(material_stage(ENGLISH_OPTION), 'ppt')
        command = make_command('materials', {'input': '中文资料.md', 'stage': ENGLISH_OPTION,
            'slides_mode': 'auto', 'notes_mode': 'auto', 'template': 'chinese.pptx',
            'english_template': 'english.pptx'})
        args = build_parser().parse_args(command[3:])
        options = workflow_options(args)
        self.assertEqual((args.stage, args.language, args.english_only), ('ppt', 'en-US', True))
        self.assertTrue(options['english_only'])
        self.assertEqual(options['language'], 'en-US')
        self.assertEqual(command.count('--english-only'), 1)
        self.assertEqual(command.count('--language'), 1)
        self.assertEqual(args.template, 'english.pptx')

    def test_empty_english_template_uses_builtin_without_using_original_template(self):
        for english_template in (None, '', '   '):
            with self.subTest(english_template=english_template):
                values = {'input': 'source.md', 'stage': ENGLISH_OPTION, 'template': 'chinese.pptx'}
                if english_template is not None:
                    values['english_template'] = english_template
                args = build_parser().parse_args(make_command('materials', values)[3:])
                self.assertEqual(args.template, 'clean')

    def test_each_mode_uses_its_own_template_without_mutating_saved_choices(self):
        values = {'input': 'source.md', 'stage': ENGLISH_OPTION,
                  'template': '中文模板.pptx', 'english_template': 'F:/English Templates/course.potx'}
        english = build_parser().parse_args(make_command('materials', values)[3:])
        self.assertEqual(english.template, values['english_template'])
        values['stage'] = '生成 PPT 和详细备注（可编辑）'
        ordinary = build_parser().parse_args(make_command('materials', values)[3:])
        self.assertEqual(ordinary.template, values['template'])
        self.assertEqual(values['template'], '中文模板.pptx')
        self.assertEqual(values['english_template'], 'F:/English Templates/course.potx')
        overridden = build_parser().parse_args(make_command('materials', values, '--template original-override.pptx')[3:])
        self.assertEqual(overridden.template, 'original-override.pptx')

    def test_cli_english_contract_is_optional_and_passed_to_workflow(self):
        parser = build_parser()
        english = workflow_options(parser.parse_args(['source.md', '--stage', 'ppt', '--english-only']))
        ordinary = workflow_options(parser.parse_args(['source.md', '--stage', 'ppt']))
        self.assertTrue(english['english_only'])
        self.assertEqual(english['template'], 'clean')
        self.assertFalse(ordinary['english_only'])
        self.assertEqual(ordinary['language'], 'zh-CN')
        self.assertEqual(ordinary['template'], str(DEFAULT_TEMPLATE))
        custom = workflow_options(parser.parse_args(['source.md', '--stage', 'ppt', '--english-only',
                                                     '--template', 'english-custom.pptx']))
        self.assertEqual(custom['template'], 'english-custom.pptx')

    def test_original_modes_and_legacy_label_keep_existing_behavior(self):
        modes = {'仅生成大纲（可编辑）': 'outline', '生成 PPT 和详细备注（可编辑）': 'ppt',
                 '生成 PPT 和配音视频': 'video', '生成视频并添加对口型数字人': 'avatar',
                 '生成 PPT 和详细备注': 'ppt'}
        for label, stage in modes.items():
            with self.subTest(label=label):
                command = make_command('materials', {'input': 'source.md', 'stage': label,
                                                     'avatar_ref': 'portrait.jpg'})
                args = build_parser().parse_args(command[3:])
                self.assertEqual((args.stage, args.language, args.english_only), (stage, 'zh-CN', False))
                self.assertNotIn('--english-only', command)
                self.assertNotIn('--language', command)

    def test_switching_back_does_not_leave_english_flags_in_original_ppt_mode(self):
        values = {'input': 'source.md', 'stage': ENGLISH_OPTION}
        self.assertIn('--english-only', make_command('materials', values))
        values['stage'] = '生成 PPT 和详细备注（可编辑）'
        command = make_command('materials', values)
        self.assertNotIn('--english-only', command)
        self.assertNotIn('--language', command)

    def test_advanced_flags_cannot_override_english_option_language_or_stage(self):
        for advanced in ('--language zh-CN', '--language=zh-CN', '--lang=zh-CN',
                         '--stage video', '--stage=video', '--stag=video',
                         '--template chinese.pptx', '--template=chinese.pptx', '--templ=chinese.pptx'):
            with self.subTest(advanced=advanced), self.assertRaisesRegex(ValueError, '全英文'):
                make_command('materials', {'input': 'source.md', 'stage': ENGLISH_OPTION}, advanced)
        command = make_command('materials', {'input': 'source.md', 'stage': ENGLISH_OPTION},
                               '--max-tokens 16000')
        args = build_parser().parse_args(command[3:])
        self.assertEqual((args.language, args.stage, args.max_tokens), ('en-US', 'ppt', 16000))


class EnglishModeTkTests(unittest.TestCase):
    def test_selection_hint_preferences_and_switch_back(self):
        try:
            import tkinter as tk
            window = tk.Tk()
            window.withdraw()
        except Exception as exc:
            raise unittest.SkipTest(f'Tk display unavailable: {type(exc).__name__}')
        app = None
        try:
            with patch('authoring.settings.load_public_settings', return_value={
                    'provider': 'openai', 'model': 'test-model', 'base_url': 'https://example.invalid/v1',
                    'has_api_key': False, 'configured': True, 'config_path': 'test-model.json'}):
                app = DesktopApp(window)
            values = app.fields['materials']
            self.assertEqual(values['stage'].get(), '生成 PPT 和配音视频')
            self.assertIn(ENGLISH_OPTION, app.material_rows['stage'][1].cget('values'))
            self.assertEqual(values['english_template'].get(), '')
            self.assertTrue(app.material_rows['template'][0].grid_info())
            self.assertFalse(app.material_rows['english_template'][0].grid_info())
            original_template = values['template'].get()
            voice = values['voice'].get()
            values['stage'].set(ENGLISH_OPTION)
            self.assertIn('全英文', app.material_hint.get())
            self.assertIn('留空', app.material_hint.get())
            self.assertIn('内置英文', app.material_hint.get())
            self.assertFalse(app.material_rows['template'][0].grid_info())
            self.assertTrue(app.material_rows['english_template'][0].grid_info())
            self.assertFalse(app.material_avatar_section.grid_info())
            values['english_template'].set('F:/English Templates/new.pptx')
            saved = app.preferences()
            values['stage'].set('生成 PPT 和详细备注（可编辑）')
            self.assertNotIn('全英文', app.material_hint.get())
            self.assertTrue(app.material_rows['template'][0].grid_info())
            self.assertFalse(app.material_rows['english_template'][0].grid_info())
            self.assertEqual(values['template'].get(), original_template)
            self.assertEqual(values['english_template'].get(), 'F:/English Templates/new.pptx')
            self.assertEqual(values['voice'].get(), voice)
            values['english_template'].set('')
            app.apply_preferences(saved)
            self.assertEqual(values['stage'].get(), ENGLISH_OPTION)
            self.assertEqual(values['english_template'].get(), 'F:/English Templates/new.pptx')
            self.assertEqual(values['template'].get(), original_template)
        finally:
            if app is not None:
                app.closed = True
            window.destroy()


if __name__ == '__main__':
    unittest.main()
