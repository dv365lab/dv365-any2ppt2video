import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop_gui import DesktopApp, make_command, load_task_result, result_artifacts

AVATAR_STAGE = '生成 PPT 和配音视频并添加对口型数字人'


class ConvertAvatarCommandTests(unittest.TestCase):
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
