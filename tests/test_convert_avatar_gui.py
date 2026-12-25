import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop_gui import DesktopApp, make_command, load_task_result, result_artifacts

AVATAR_STAGE = '生成 PPT 和配音视频并添加对口型数字人'


class ConvertAvatarCommandTests(unittest.TestCase):
    def test_custom_position_round_trips_through_all_three_cli_parsers(self):
        import avatar_pip
        import ppt2video
        import materials2video
        for mode, module, source in [('convert', ppt2video, 'deck.pptx'),
                                     ('materials', materials2video, 'source.txt'),
                                     ('avatar', avatar_pip, 'deck.mp4')]:
            with self.subTest(mode=mode):
                prefix = '' if mode == 'avatar' else 'avatar_'
                values = {'input': source, 'stage': 'avatar', prefix + 'ref': 'photo.png',
                          prefix + 'size': '0.17', prefix + 'pos': '83.5%, 12%'}
                args = module.build_parser().parse_args(make_command(mode, values)[3:])
                self.assertEqual(getattr(args, prefix + 'pos'), '83.5,12')
                self.assertEqual(str(getattr(args, prefix + 'size')), '0.17')
        with self.assertRaises(ValueError):
            ppt2video.pipeline_args(avatar_pos='33,200')

    def test_json_job_resolves_avatar_paths_relative_to_job(self):
        from any2video_adapter import load_job
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job = root / 'task.json'
            job.write_text(json.dumps({'pptx': 'source.pptx', 'options': {'stage': 'avatar',
                'avatar_ref': '人物/照片.jpg', 'avatar_output': '成片/数字人.mp4'}}), encoding='utf-8')
            config = load_job(job)
            self.assertEqual(config['avatar_ref'], str((root / '人物/照片.jpg').resolve()))
            self.assertEqual(config['avatar_output'], str((root / '成片/数字人.mp4').resolve()))

    def test_avatar_choice_passes_reference_and_appearance(self):
        command = make_command('convert', {'input': 'F:/课程 稿/讲义.pptx', 'stage': AVATAR_STAGE,
            'avatar_ref': 'F:/人物 照片/我的照片.jpg', 'avatar_pos': '左上角',
            'avatar_shape': '圆角矩形', 'avatar_size': '0.31', 'notes_mode': 'keep'})
        for flag, value in [('--stage', 'avatar'), ('--avatar-ref', 'F:/人物 照片/我的照片.jpg'),
                            ('--avatar-pos', 'tl'), ('--avatar-shape', 'rounded'), ('--avatar-size', '0.31')]:
            self.assertIn(flag, command)
            self.assertEqual(command[command.index(flag) + 1], value)
        self.assertEqual(command[3], 'F:/课程 稿/讲义.pptx')

    def test_video_and_review_do_not_require_avatar_reference(self):
        command = make_command('convert', {'input': 'source.pptx', 'stage': 'video', 'avatar_size': 'bad'})
        self.assertNotIn('--avatar-size', command)
        review = make_command('convert', {'input': 'source.pptx', 'stage': AVATAR_STAGE, 'dry_run': True})
        self.assertIn('--dry-run', review)
        self.assertNotIn('--avatar-ref', review)

    def test_avatar_choice_requires_reference_and_valid_ratio(self):
        with self.assertRaisesRegex(ValueError, '参考'):
            make_command('convert', {'input': 'source.pptx', 'stage': AVATAR_STAGE})
        for value in ('0', '-0.2', 'nan', '1.1'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, '比例'):
                make_command('convert', {'input': 'source.pptx', 'stage': AVATAR_STAGE,
                    'avatar_ref': 'portrait.jpg', 'avatar_size': value})

    def test_avatar_result_requires_completed_stage_and_final_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'source.pptx'
            source.touch()
            build = root / 'source_build'
            build.mkdir()
            video, avatar = root / 'source.mp4', root / 'source_avatar.mp4'
            video.touch(); avatar.touch()
            command = make_command('convert', {'input': str(source), 'stage': AVATAR_STAGE, 'avatar_ref': 'portrait.jpg'})
            context = {'mode': 'convert', 'command': command, 'started_at': time.time() - 1}
            record = {'status': 'complete', 'stage': 'avatar', 'pptx': str(source),
                      'output': str(video), 'video': str(video), 'avatar': str(avatar)}
            def publish(data):
                (build / 'result.json').write_text(json.dumps(data), encoding='utf-8')
            publish(record)
            result = load_task_result(context)
            self.assertEqual(result['stage'], 'avatar')
            self.assertEqual(result_artifacts(result)[0]['key'], 'avatar')
            self.assertEqual({a['key'] for a in result_artifacts(result)}, {'pptx', 'video', 'avatar'})
            for broken in ({**record, 'status': 'failed'}, {**record, 'stage': 'video'},
                           {**record, 'avatar': str(root / 'missing.mp4')}):
                with self.subTest(broken=broken):
                    publish(broken)
                    with self.assertRaises(ValueError):
                        load_task_result(context)


class ConvertAvatarTkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tkinter as tk
        cls.window = tk.Tk()
        cls.window.withdraw()
        with patch('authoring.settings.load_public_settings', return_value={}):
            cls.app = DesktopApp(cls.window)

    @classmethod
    def tearDownClass(cls):
        cls.app.closed = True
        cls.window.destroy()

    def test_top_right_preview_matches_drag_limit(self):
        values = self.app.fields['convert']
        for key in ('avatar_pos', 'avatar_size', 'vertical'):
            self.addCleanup(values[key].set, values[key].get())
        values['avatar_pos'].set('右上角')
        values['avatar_size'].set('0.22')
        for vertical in (False, True):
            values['vertical'].set(vertical)
            dialog = self.app.open_avatar_layout('convert')
            try:
                for size in (22, 13):
                    dialog.slider.set(size)
                    x, y, w, h = dialog.bounds
                    self.assertEqual((x + w, y), (dialog.width, 0))
                    self.assertIn('右边距 0 px，上边距 0 px', dialog.stats.get())
                dialog.press(type('Point', (), {'x': x + 5, 'y': 5})())
                dialog.drag(type('Point', (), {'x': x + 2, 'y': 8})())
                self.assertEqual(dialog.bounds[:2], (x - 3, 3))
                dialog.drag(type('Point', (), {'x': dialog.width, 'y': -10})())
                self.assertEqual(dialog.pos, '100,0')
                self.assertEqual(dialog.bounds, (x, 0, w, h))
            finally:
                dialog.destroy()

    def test_preview_drag_resize_cancel_apply_and_restore(self):
        values = self.app.fields['convert']
        for key in ('avatar_pos', 'avatar_size', 'vertical'):
            self.addCleanup(values[key].set, values[key].get())
        values['avatar_pos'].set('右上角')
        values['avatar_size'].set('0.22')
        dialog = self.app.open_avatar_layout('convert')
        dialog.slider.set(15)
        dialog.place_at('mc')
        dialog.destroy()
        self.assertEqual(values['avatar_size'].get(), '0.22')
        self.assertEqual(values['avatar_pos'].get(), '右上角')

        values['vertical'].set(True)
        dialog = self.app.open_avatar_layout('convert')
        dialog.slider.set(18)
        dialog.press(type('Point', (), {'x': 100, 'y': 110})())
        dialog.drag(type('Point', (), {'x': 65, 'y': 140})())
        custom = dialog.pos
        self.assertIn(',', custom)
        dialog.accept()
        self.assertEqual(values['avatar_size'].get(), '0.18')
        saved = values['avatar_pos'].get()
        values['avatar_pos'].set('右下角')
        self.app.apply_preferences({'fields': {'convert': {'avatar_pos': saved}}})
        self.assertEqual(values['avatar_pos'].get(), saved)
        dialog = self.app.open_avatar_layout('convert')
        self.assertEqual(dialog.pos, custom)
        dialog.place_at('bc')
        dialog.accept()
        self.assertEqual(values['avatar_pos'].get(), '底部居中')

    def test_lipsync_checkbox_drives_the_same_stage_and_command_as_the_dropdown(self):
        fields = self.app.fields['convert']
        toggle = self.app.convert_avatar_toggle
        self.addCleanup(fields['stage'].set, fields['stage'].get())
        self.addCleanup(fields['dry_run'].set, fields['dry_run'].get())
        self.addCleanup(fields['avatar_ref'].set, fields['avatar_ref'].get())

        def command():
            values = {key: variable.get() for key, variable in fields.items()}
            return make_command('convert', dict(values, input='course.pptx'))

        self.assertTrue(toggle.instate(['!selected', '!disabled']))
        toggle.invoke()
        self.assertEqual(fields['stage'].get(), AVATAR_STAGE)
        self.assertTrue(self.app.convert_avatar_section.grid_info())
        fields['avatar_ref'].set('person.png')
        cmd = command()
        self.assertEqual(cmd[cmd.index('--stage') + 1], 'avatar')
        self.assertEqual(cmd[cmd.index('--avatar-ref') + 1], 'person.png')

        fields['dry_run'].set(True)
        self.assertTrue(toggle.instate(['disabled']))
        self.assertNotIn('--avatar-ref', command())
        fields['dry_run'].set(False)
        self.assertTrue(toggle.instate(['selected', '!disabled']))
        toggle.invoke()
        self.assertFalse(self.app.convert_avatar_section.grid_info())
        cmd = command()
        self.assertEqual(cmd[cmd.index('--stage') + 1], 'video')
        self.assertNotIn('--avatar-ref', cmd)

        fields['stage'].set(AVATAR_STAGE)
        self.assertTrue(toggle.instate(['selected']))
        fields['stage'].set('生成 PPT 和配音视频')
        self.assertFalse(toggle.instate(['selected']))
        self.app.apply_preferences({'fields': {'convert': {'stage': AVATAR_STAGE}}})
        self.assertTrue(toggle.instate(['selected']))

    def test_stage_switch_shows_controls_and_review_temporarily_hides_them(self):
        fields = self.app.fields['convert']
        self.assertEqual(fields['stage'].get(), '生成 PPT 和配音视频')
        for widget in self.app.convert_avatar_rows['avatar_ref']:
            self.assertFalse(widget.winfo_manager())
        fields['stage'].set(AVATAR_STAGE)
        self.window.update_idletasks()
        for key in ('avatar_ref', 'avatar_pos', 'avatar_size', 'avatar_shape'):
            self.assertTrue(all(w.winfo_manager() == 'grid' for w in self.app.convert_avatar_rows[key]))
        fields['dry_run'].set(True)
        self.assertTrue(all(not w.winfo_manager() for w in self.app.convert_avatar_rows['avatar_ref']))
        fields['dry_run'].set(False)
        fields['stage'].set('生成 PPT 和配音视频')

    def test_note_editor_continuation_preserves_chosen_avatar_stage(self):
        self.app.tabs.select(0)
        fields = self.app.fields['convert']
        fields['stage'].set(AVATAR_STAGE)
        fields['avatar_ref'].set('portrait.jpg')
        self.app.continue_with_ppt('edited.pptx')
        self.assertEqual(fields['stage'].get(), AVATAR_STAGE)
        self.assertEqual(fields['notes_mode'].get(), '保留原 Notes')
        fields['stage'].set('生成 PPT 和配音视频')

    def test_switching_tabs_while_editing_does_not_change_continuation_stage(self):
        self.app.tabs.select(0)
        fields = self.app.fields['convert']
        fields['stage'].set(AVATAR_STAGE)
        fields['avatar_ref'].set('portrait.jpg')
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'edited.pptx'
            source.touch()
            with patch('notes_editor.NotesEditor') as editor, patch.object(self.app, 'start') as start:
                self.app.open_notes_editor(str(source))
                callback = editor.call_args.kwargs['on_continue']
                self.app.tabs.select(2)
                callback(str(source))
                self.assertEqual(fields['stage'].get(), AVATAR_STAGE)
                self.assertEqual(fields['notes_mode'].get(), '保留原 Notes')
                start.assert_called_once()
        fields['stage'].set('生成 PPT 和配音视频')


if __name__ == '__main__':
    unittest.main()
