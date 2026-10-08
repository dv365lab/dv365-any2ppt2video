import unittest
from unittest.mock import patch

from desktop_gui import DesktopApp, make_command
from materials2video import build_parser as materials_parser, workflow_options


class EncodingGUIContractTests(unittest.TestCase):
    def test_encoding_controls_reach_all_three_commands(self):
        for mode, source in [('convert', 'course.pptx'), ('materials', 'source.md'), ('avatar', 'course.mp4')]:
            with self.subTest(mode=mode):
                command = make_command(mode, {'input': source, 'video_encoder': 'NVIDIA GPU', 'cpu_threads': '4'})
                self.assertIn('--video-encoder', command)
                self.assertEqual(command[command.index('--video-encoder') + 1], 'nvenc')
                self.assertEqual(command[command.index('--cpu-threads') + 1], '4')

    def test_material_cli_applies_explicit_controls_to_video_and_avatar(self):
        options = workflow_options(materials_parser().parse_args(['source.md', '--video-encoder', 'cpu', '--cpu-threads', '2']))
        for part in ('video_options', 'avatar_options'):
            self.assertEqual(options[part]['video_encoder'], 'cpu')
            self.assertEqual(options[part]['cpu_threads'], 2)

    def test_invalid_ui_threads_or_encoder_are_rejected(self):
        for invalid in ('0', '33', 'nan', '4.5'):
            with self.subTest(value=invalid), self.assertRaisesRegex(ValueError, '线程'):
                make_command('convert', {'input': 'source.pptx', 'cpu_threads': invalid})
        with self.assertRaisesRegex(ValueError, '编码'):
            make_command('convert', {'input': 'source.pptx', 'video_encoder': 'invalid'})


class EncodingTkTests(unittest.TestCase):
    def test_all_tabs_default_to_gpu_preference_and_four_cpu_threads(self):
        import tkinter as tk
        window = tk.Tk()
        window.withdraw()
        try:
            with patch('authoring.settings.load_public_settings', return_value={}):
                app = DesktopApp(window)
            for mode in ('convert', 'materials', 'avatar'):
                self.assertEqual(app.fields[mode]['video_encoder'].get(), '自动（优先 GPU）')
                self.assertEqual(app.fields[mode]['cpu_threads'].get(), '4')
            app.fields['materials']['video_encoder'].set('CPU')
            app.fields['materials']['cpu_threads'].set('2')
            app.tabs.select(2)
            app.continue_with_ppt('edited.pptx')
            self.assertEqual(app.fields['convert']['video_encoder'].get(), 'CPU')
            self.assertEqual(app.fields['convert']['cpu_threads'].get(), '2')
            app.closed = True
        finally:
            window.destroy()


if __name__ == '__main__':
    unittest.main()
