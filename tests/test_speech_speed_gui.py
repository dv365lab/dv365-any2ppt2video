import unittest
from unittest.mock import patch

from desktop_gui import DesktopApp, make_command, make_material_command


STANDARD = '标准语速（1.0 倍）'
FAST = '快速播放（1.1 倍）'


class SpeechSpeedCommandTests(unittest.TestCase):
    def test_both_generation_commands_pass_selected_speed(self):
        for mode, source in (('convert', 'course.pptx'), ('materials', 'source.md')):
            for selection, expected in ((STANDARD, '1.0'), (FAST, '1.1'), ('1.1', '1.1')):
                with self.subTest(mode=mode, selection=selection):
                    command = make_command(mode, {'input': source, 'speech_speed': selection})
                    self.assertIn('--speech-speed', command)
                    self.assertEqual(command[command.index('--speech-speed') + 1], expected)

    def test_material_command_direct_entry_passes_speed(self):
        command = make_material_command({'input': 'source.md', 'speech_speed': FAST})
        self.assertIn('--speech-speed', command)
        self.assertEqual(command[command.index('--speech-speed') + 1], '1.1')

    def test_old_callers_can_omit_speed(self):
        for mode, source in (('convert', 'course.pptx'), ('materials', 'source.md')):
            with self.subTest(mode=mode):
                self.assertNotIn('--speech-speed', make_command(mode, {'input': source}))

    def test_invalid_speed_is_rejected(self):
        for mode, source in (('convert', 'course.pptx'), ('materials', 'source.md')):
            for invalid in ('0', '1.2', 'nan', 'inf', '快速', True):
                with self.subTest(mode=mode, value=invalid), self.assertRaisesRegex(ValueError, '语速'):
                    make_command(mode, {'input': source, 'speech_speed': invalid})

    def test_advanced_speed_can_override_form_selection(self):
        for mode, source in (('convert', 'course.pptx'), ('materials', 'source.md')):
            with self.subTest(mode=mode):
                command = make_command(mode, {'input': source, 'speech_speed': STANDARD},
                                       '--speech-speed 1.1')
                selected = [command[index + 1] for index, value in enumerate(command)
                            if value == '--speech-speed']
                self.assertEqual(selected, ['1.0', '1.1'])


class SpeechSpeedTkTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.window = tk.Tk()
        self.window.withdraw()
        with patch('authoring.settings.load_public_settings', return_value={}):
            self.app = DesktopApp(self.window)

    def tearDown(self):
        self.app.closed = True
        self.window.destroy()

    def test_generation_tabs_default_to_standard_with_two_readonly_choices(self):
        from tkinter import ttk

        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)

        for mode in ('convert', 'materials'):
            with self.subTest(mode=mode):
                self.assertIn('speech_speed', self.app.fields[mode])
                variable = self.app.fields[mode]['speech_speed']
                self.assertEqual(variable.get(), STANDARD)
                widgets = [widget for widget in descendants(self.window)
                           if isinstance(widget, ttk.Combobox)
                           and str(widget.cget('textvariable')) == str(variable)]
                self.assertEqual(len(widgets), 1)
                self.assertEqual(str(widgets[0].cget('state')), 'readonly')
                self.assertEqual(tuple(widgets[0].cget('values')), (STANDARD, FAST))
                row = widgets[0].grid_info()['row']
                labels = [widget.cget('text') for widget in widgets[0].master.grid_slaves(row=row)
                          if isinstance(widget, ttk.Label)]
                self.assertIn('播放语速', labels)

    def test_switching_voice_backend_preserves_selected_speed(self):
        for mode in ('convert', 'materials'):
            with self.subTest(mode=mode):
                self.assertIn('speech_speed', self.app.fields[mode])
                fields = self.app.fields[mode]
                fields['speech_speed'].set(FAST)
                for backend in ('openai', 'azure', 'cmd', 'edge'):
                    fields['tts'].set(backend)
                    self.assertEqual(fields['speech_speed'].get(), FAST)

    def test_continuing_materials_ppt_preserves_speed(self):
        self.assertIn('speech_speed', self.app.fields['materials'])
        self.app.fields['materials']['speech_speed'].set(FAST)
        self.app.tabs.select(2)
        self.app.continue_with_ppt('edited.pptx')
        self.assertEqual(self.app.fields['convert']['speech_speed'].get(), FAST)


if __name__ == '__main__':
    unittest.main()
