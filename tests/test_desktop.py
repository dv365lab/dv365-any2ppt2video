import json
import queue
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from desktop_gui import DesktopApp, make_command, startup_file
from any2video_adapter import convert_pptx, load_job, main as adapter_main


class DesktopTests(unittest.TestCase):
    def test_windowless_gui_uses_same_environment_console_python_for_jobs(self):
        with tempfile.TemporaryDirectory(prefix="python 中文 ") as tmp:
            windowless = Path(tmp) / 'pythonw.exe'
            console = Path(tmp) / 'python.exe'
            windowless.touch()
            console.touch()
            with patch('sys.executable', str(windowless)):
                for mode, values in (('convert', {'input': 'slides.pptx'}),
                                     ('avatar', {'input': 'video.mp4', 'ref': 'photo.jpg'}),
                                     ('materials', {'input': 'source.md'})):
                    with self.subTest(mode=mode):
                        self.assertEqual(make_command(mode, values)[0], str(console))

    def test_avatar_defaults_to_lipsync_without_a_command_template(self):
        command = make_command("avatar", {"input": "deck.mp4", "ref": "me.png"})
        self.assertEqual(command[command.index("--driver") + 1], "musetalk")
        self.assertNotIn("--driver-cmd", command)

    def test_lipsync_display_label_and_inactive_options(self):
        command = make_command("avatar", {"input": "deck.mp4", "driver": "对口型（MuseTalk）",
                                          "ref": "me.mp4", "driver_cmd": "old command",
                                          "driver_cwd": "old folder", "avatar_video": "old.mp4"})
        self.assertEqual(command[command.index("--driver") + 1], "musetalk")
        self.assertNotIn("--driver-cmd", command)
        self.assertNotIn("--driver-cwd", command)
        self.assertNotIn("--avatar-video", command)

    def test_static_and_existing_video_remain_explicit_choices(self):
        static = make_command("avatar", {"input": "deck.mp4", "driver": "静态 / 待机", "ref": "me.png"})
        self.assertEqual(static[static.index("--driver") + 1], "static")
        video = make_command("avatar", {"input": "deck.mp4", "driver": "已有数字人视频",
                                         "avatar_video": "actor.mp4", "ref": "old.png"})
        self.assertEqual(video[video.index("--driver") + 1], "video")
        self.assertNotIn("--ref", video)

    def test_dropped_file_selects_workflow_and_keeps_unicode_path(self):
        with tempfile.TemporaryDirectory(prefix="drag 中文 ") as tmp:
            for filename, expected in [("课程 稿.PPTX", "convert"), ("数字人 成片.mp4", "avatar")]:
                path = Path(tmp) / filename
                path.touch()
                mode, resolved = startup_file(str(path))
                self.assertEqual((mode, resolved), (expected, path.resolve()))
            with self.assertRaisesRegex(ValueError, "不存在"):
                startup_file(Path(tmp) / "missing.pptx")

    def test_conversion_keeps_space_paths_and_advanced_options(self):
        command = make_command("convert", {"input": "F:/课程 稿/deck.pptx", "output": "F:/结果/video.mp4",
                                           "render": "powerpoint", "tts": "cmd", "subtitles": True,
                                           "vertical": True, "workers": "2"},
                               '--tts-cmd @"F:/命令 稿/tts.txt" --intro "F:/片头 稿/start.mp4"')
        self.assertEqual(command[0], sys.executable)
        self.assertIn("F:/课程 稿/deck.pptx", command)
        self.assertEqual(command[command.index("--tts-cmd") + 1], "@F:/命令 稿/tts.txt")
        self.assertIn("--preset-vertical", command)
        self.assertIn("--subtitles", command)

    def test_avatar_command_includes_ref_and_driver_file(self):
        command = make_command("avatar", {"input": "deck.mp4", "driver": "cmd", "ref": "ref.mp4",
                                          "driver_cmd": "@driver.txt", "shape": "circle", "pos": "br"}, "")
        self.assertIn("avatar_pip.py", Path(command[2]).name)
        self.assertEqual(command[command.index("--driver-cmd") + 1], "@driver.txt")

    def test_missing_input_rejected(self):
        with self.assertRaisesRegex(ValueError, "输入"):
            make_command("convert", {}, "")

    def test_manifest_paths_relative_to_manifest_not_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "job.json"
            path.write_text('{"pptx":"slides/deck.pptx","options":{"output":"out/video.mp4","tts":"cmd","tts_cmd":"@cmd.txt","intro":"head.mp4"}}', encoding="utf-8")
            config = load_job(path)
            self.assertEqual(Path(config["pptx"]), Path(tmp) / "slides/deck.pptx")
            self.assertEqual(Path(config["output"]), Path(tmp) / "out/video.mp4")
            self.assertEqual(config["tts_cmd"], "@" + str(Path(tmp) / "cmd.txt"))

    def test_manifest_rejects_unknown_or_conflicting_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "job.json"
            for payload in ['{"pptx":"a.pptx","options":{"typo":true}}',
                            '{"pptx":"a.pptx","options":{"pptx":"b.pptx"}}']:
                path.write_text(payload, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_job(path)

    def test_manifest_rejects_wrong_types_before_pipeline_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "job.json"
            for options in ({"output": ["out.mp4"]}, {"fps": "25"}, {"fps": True},
                            {"subtitles": "false"}, {"tts_workers": 1.5}, {"voice": {}},
                            {"size": [640, "360"]}, {"bgm_volume": None}, {"render": "typo"}):
                with self.subTest(options=options):
                    path.write_text(json.dumps({"pptx": "a.pptx", "options": options}), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_job(path)

    def test_python_adapter_rejects_invalid_input_and_options(self):
        with patch("any2video_adapter.ppt2video.run_pipeline") as pipeline:
            for input_path, options in [(None, {}), (42, {}), ("a.pptx", {"dry_run": "false"})]:
                with self.subTest(input_path=input_path, options=options), self.assertRaises(ValueError):
                    convert_pptx(input_path, **options)
            pipeline.assert_not_called()

    def test_advanced_windows_escaped_quotes_roundtrip(self):
        import os
        import shlex
        import subprocess
        arguments = ["--tts-cmd", 'python -c "print(\"hello\")"', "--build", "C:\\资料 空格\\"]
        advanced = subprocess.list2cmdline(arguments) if os.name == "nt" else shlex.join(arguments)
        self.assertEqual(make_command("convert", {"input": "a.pptx"}, advanced)[4:], arguments)

    def cancellation_app(self):
        app = DesktopApp.__new__(DesktopApp)
        app.process, app.thread = None, None
        app.events = queue.Queue()
        app.status = Mock()
        app.cancel_event = threading.Event()
        app.process_lock = threading.Lock()
        app.terminating = False
        app.task_id = 1
        app.closed = False
        return app

    def test_cancel_before_process_launch_does_not_start_task(self):
        app = self.cancellation_app()
        app.stop()
        with patch("desktop_gui.subprocess.Popen") as popen:
            app.worker(["unused"])
        popen.assert_not_called()

    def test_cancel_during_process_creation_stops_new_process(self):
        app = self.cancellation_app()
        process = Mock(stdout=iter([]))
        process.poll.return_value = None
        process.wait.return_value = 1
        def create(*args, **kwargs):
            app.stop()
            return process
        with patch("desktop_gui.subprocess.Popen", side_effect=create), patch.object(app, "request_stop", create=True) as stop:
            app.worker(["unused"])
        stop.assert_called_once_with(process)

    def test_old_completion_cannot_finish_current_task(self):
        app = self.cancellation_app()
        app.window = Mock()
        app.start_button, app.stop_button, app.import_button = Mock(), Mock(), Mock()
        app.append = Mock()
        app.events.put((0, "done", 0))
        app.events.put((0, "line", "previous task\n"))
        app.poll()
        app.status.set.assert_not_called()
        app.start_button.configure.assert_not_called()
        app.append.assert_not_called()

    def test_success_result_is_presented_by_main_thread_poll_only(self):
        app = self.cancellation_app()
        app.window = Mock()
        app.start_button, app.stop_button, app.import_button, app.result_button = Mock(), Mock(), Mock(), Mock()
        app.append = Mock()
        callback_threads = []
        app.show_result_window = Mock(side_effect=lambda *args, **kwargs: callback_threads.append(threading.get_ident()))
        with tempfile.TemporaryDirectory() as tmp:
            deck = Path(tmp) / '实际标题.pptx'
            deck.touch()
            result = {'status': 'complete', 'stage': 'ppt', 'pptx': str(deck), 'slide_count': 5}
            app.events.put((1, 'result', result))
            app.events.put((1, 'done', 0))
            app.show_result_window.assert_not_called()
            app.poll()
            self.assertEqual(callback_threads, [threading.get_ident()])
            self.assertEqual(app.last_result, result)
            app.status.set.assert_called_with('任务完成')
            self.assertIn('共 5 页', ''.join(call.args[0] for call in app.append.call_args_list))
            self.assertIn(str(deck), ''.join(call.args[0] for call in app.append.call_args_list))
            app.result_button.configure.assert_called_with(state='normal')

    def test_real_child_hands_back_result_before_completion_is_announced(self):
        app = self.cancellation_app()
        app.window = Mock()
        app.start_button, app.stop_button, app.import_button, app.result_button = Mock(), Mock(), Mock(), Mock()
        app.append, app.show_result_window = Mock(), Mock()
        with tempfile.TemporaryDirectory(prefix='gui-result 中文 ') as tmp:
            root = Path(tmp)
            result_path, deck = root / 'result.json', root / '模型实际标题.pptx'
            code = ('import json,sys; from pathlib import Path; '
                    'deck=Path(sys.argv[2]); deck.write_bytes(b"fixture"); '
                    'Path(sys.argv[1]).write_text(json.dumps({"status":"complete","stage":"ppt",'
                    '"pptx":str(deck),"slide_count":3}),encoding="utf-8"); print("child completed")')
            command = [sys.executable, '-c', code, str(result_path), str(deck)]
            worker = threading.Thread(target=app.worker,
                                      args=(command, None, (), {'mode': 'materials', 'result_file': str(result_path)}))
            worker.start()
            worker.join(timeout=10)
            self.assertFalse(worker.is_alive())
            app.show_result_window.assert_not_called()
            app.poll()
            app.status.set.assert_called_with('任务完成')
            self.assertEqual(app.last_result['pptx'], str(deck))
            app.show_result_window.assert_called_once()

    def test_failure_and_cancellation_never_report_success_or_offer_old_outputs(self):
        for code, cancelled in [(1, False), (130, False), (0, True)]:
            with self.subTest(code=code, cancelled=cancelled):
                app = self.cancellation_app()
                app.append = Mock()
                app.show_result_window = Mock()
                app.result_button = Mock()
                if cancelled:
                    app.cancel_event.set()
                app.finish_task(code)
                self.assertNotIn('任务完成', ''.join(call.args[0] for call in app.status.set.call_args_list))
                app.result_button.configure.assert_not_called()
                if cancelled or code == 130:
                    app.status.set.assert_called_with('已取消')
                    app.show_result_window.assert_not_called()
                else:
                    self.assertEqual(app.show_result_window.call_args.args, (None,))

    def test_exit_zero_without_valid_result_is_not_claimed_complete(self):
        app = self.cancellation_app()
        app.append, app.show_result_window, app.result_button = Mock(), Mock(), Mock()
        app.task_result_error = '未找到本次结果文件'
        app.finish_task(0)
        app.status.set.assert_called_with('产物未确认')
        self.assertIn('未找到本次结果文件', app.show_result_window.call_args.kwargs['message'])
        app.result_button.configure.assert_not_called()

    def test_result_json_cannot_overwrite_job_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp) / "job.json"
            original = '{"pptx":"source.pptx","options":{"dry_run":true}}'
            job.write_text(original, encoding="utf-8")
            with patch("any2video_adapter.ppt2video.run_pipeline") as pipeline:
                with self.assertRaises(ValueError):
                    adapter_main([str(job), "--result", str(job)])
                pipeline.assert_not_called()
            self.assertEqual(job.read_text(), original)


if __name__ == "__main__":
    unittest.main()
