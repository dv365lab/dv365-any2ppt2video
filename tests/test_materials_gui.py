import os
import json
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from desktop_gui import (DesktopApp, MATERIAL_STAGES, make_command, material_environment,
                         material_sources, startup_file)


class MaterialsCommandTests(unittest.TestCase):
    def test_shared_model_profile_is_passed_to_materials_and_existing_ppt(self):
        common = {'model_config': 'F:/profiles/model.json', 'provider': 'openai', 'model': 'chosen',
                  'api_key': 'temporary-secret', 'model_timeout': '120'}
        materials = make_command('materials', {**common, 'input': 'source.md'})
        converted = make_command('convert', {**common, 'input': 'source.pptx', 'notes_mode': '模型生成/完善讲稿'})
        for command in (materials, converted):
            self.assertEqual(command[command.index('--model-config') + 1], common['model_config'])
            self.assertEqual(command[command.index('--model') + 1], 'chosen')
            self.assertNotIn('temporary-secret', ' '.join(command))
            self.assertNotIn('--landppt-root', command)
            self.assertNotIn('--ppt-master-root', command)
        self.assertEqual(converted[converted.index('--notes-mode') + 1], 'enhance')

    def test_existing_ppt_notes_modes_and_model_flags_parse_actual_cli(self):
        from ppt2video import build_parser
        for mode in ('enhance', 'missing', 'keep'):
            command = make_command('convert', {'input': 'source.pptx', 'notes_mode': mode,
                                   'notes_words': 'auto', 'model_config': 'model.json', 'model': 'chosen'})
            args = build_parser().parse_args(command[3:])
            self.assertEqual(args.notes_mode, mode)
            if mode != 'keep':
                self.assertEqual(args.model_config, 'model.json')
                self.assertEqual(args.model, 'chosen')
            else:
                self.assertNotIn('--model', command)

    def test_empty_cmd_voice_is_explicit_and_never_falls_back_to_edge(self):
        for mode, source in (('convert', 'source.pptx'), ('materials', 'source.md')):
            command = make_command(mode, {'input': source, 'tts': 'cmd', 'voice': ''})
            self.assertEqual(command[command.index('--voice') + 1], '')

    def test_material_avatar_appearance_maps_visible_controls(self):
        values = {'input': 'source.md', 'stage': 'avatar', 'avatar_ref': 'portrait.jpg',
                  'avatar_pos': '左上角', 'avatar_shape': '圆角矩形', 'avatar_size': '0.31'}
        command = make_command('materials', values)
        self.assertEqual(command[command.index('--avatar-pos') + 1], 'tl')
        self.assertEqual(command[command.index('--avatar-shape') + 1], 'rounded')
        self.assertEqual(command[command.index('--avatar-size') + 1], '0.31')
        values['stage'] = 'ppt'
        command = make_command('materials', values)
        self.assertNotIn('--avatar-pos', command)
        self.assertNotIn('--avatar-size', command)

    def test_visible_model_settings_override_independently_and_keep_key_off_argv(self):
        values = {'input': 'source.md', 'provider': 'openai', 'model': 'model-choice',
                  'max_tokens': '16000', 'temperature': '0.3', 'model_timeout': '900',
                  'reasoning': '开启', 'reasoning_effort': 'high', 'api_key': 'only-in-memory',
                  'visuals': '自动生成'}
        command = make_command('materials', values)
        for flag, expected in [('--max-tokens', '16000'), ('--temperature', '0.3'),
                               ('--model-timeout', '900'), ('--reasoning-effort', 'high'), ('--visuals', 'auto')]:
            self.assertEqual(command[command.index(flag) + 1], expected)
        self.assertIn('--reasoning', command)
        self.assertNotIn('only-in-memory', str(command))
        inherited = make_command('materials', {'input': 'source.md', 'reasoning': '继承配置'})
        self.assertNotIn('--reasoning', inherited)
        self.assertNotIn('--reasoning-effort', inherited)
        disabled = make_command('materials', {'input': 'source.md', 'reasoning': '关闭'})
        self.assertIn('--no-reasoning', disabled)

    def test_extended_model_and_visual_controls_parse_through_real_cli(self):
        from materials2video import build_parser, workflow_options
        values = {'input': 'source.md', 'max_tokens': '16000', 'temperature': '0.3',
                  'model_timeout': '900', 'reasoning': '开启', 'reasoning_effort': 'high', 'visuals': '关闭'}
        args = build_parser().parse_args(make_command('materials', values)[3:])
        options = workflow_options(args)
        self.assertEqual(options['llm_overrides']['max_tokens'], 16000)
        self.assertEqual(options['llm_overrides']['temperature'], 0.3)
        self.assertEqual(options['llm_overrides']['timeout'], 900)
        self.assertTrue(options['llm_overrides']['enable_reasoning'])
        self.assertEqual(options['llm_overrides']['reasoning_effort'], 'high')
        self.assertEqual(options['visuals'], 'off')

    def test_material_result_reads_actual_title_named_files_instead_of_guessing(self):
        from desktop_gui import load_task_result, result_artifacts
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deck, video = root / '大纲标题_2.pptx', root / '大纲标题_2.mp4'
            deck.touch(); video.touch()
            result_path = root / 'unique-result.json'
            payload = {'status': 'complete', 'stage': 'video', 'pptx': str(deck), 'video': str(video), 'slide_count': 7}
            result_path.write_text(json.dumps(payload), encoding='utf-8')
            result = load_task_result({'mode': 'materials', 'result_file': str(result_path)})
            self.assertEqual(result['video'], str(video))
            self.assertEqual({item['path'] for item in result_artifacts(result)}, {str(deck), str(video)})
            payload['status'] = 'failed'
            result_path.write_text(json.dumps(payload), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '失败|完成'):
                load_task_result({'mode': 'materials', 'result_file': str(result_path)})

    def test_material_result_missing_or_nonexistent_output_is_not_success(self):
        from desktop_gui import load_task_result
        with tempfile.TemporaryDirectory() as tmp:
            result_path = Path(tmp) / 'result.json'
            with self.assertRaisesRegex(ValueError, '结果|产物'):
                load_task_result({'mode': 'materials', 'result_file': str(result_path)})
            result_path.write_text(json.dumps({'status': 'complete', 'stage': 'ppt',
                                              'pptx': str(Path(tmp) / 'not-created.pptx')}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '产物|不存在'):
                load_task_result({'mode': 'materials', 'result_file': str(result_path)})

    def test_convert_dry_run_result_keeps_generated_notes_copy_for_editing(self):
        from desktop_gui import load_task_result
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'source.pptx'
            source.touch()
            build = root / 'source_build'
            build.mkdir()
            notes_copy, review = build / 'source_notes.pptx', build / 'notes_review.md'
            notes_copy.touch(); review.touch()
            (build / 'result.json').write_text(json.dumps({'dry_run': True, 'review': str(review),
                                                          'pptx': str(notes_copy), 'source_pptx': str(source)}), encoding='utf-8')
            command = make_command('convert', {'input': str(source), 'dry_run': True, 'notes_mode': 'enhance'})
            result = load_task_result({'mode': 'convert', 'command': command, 'started_at': time.time() - 1})
            self.assertEqual(result['pptx'], str(notes_copy))
            self.assertEqual(result['stage'], 'review')

    def test_adaptive_notes_length_ignores_previous_fixed_number(self):
        command = make_command("materials", {"input": "source.md", "notes_mode": "按页内容自适应", "notes_words": "700"})
        self.assertEqual(command.count("--notes-words"), 1)
        self.assertEqual(command[command.index("--notes-words") + 1], "auto")
        self.assertNotIn("700", command)

    def test_fixed_and_legacy_notes_lengths_keep_their_number(self):
        for mode in (None, "指定字数", "fixed"):
            values = {"input": "source.md", "notes_words": "700"}
            if mode is not None:
                values["notes_mode"] = mode
            command = make_command("materials", values)
            self.assertEqual(command[command.index("--notes-words") + 1], "700")

    def test_adaptive_notes_length_parses_through_actual_cli(self):
        from materials2video import build_parser
        command = make_command("materials", {"input": "source.md", "notes_mode": "auto", "notes_words": "invalid old value"})
        args = build_parser().parse_args(command[3:])
        self.assertIsNone(args.notes_words)

    def test_invalid_notes_mode_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "讲稿长度模式"):
            make_command("materials", {"input": "source.md", "notes_mode": "unknown"})

    def test_automatic_page_count_ignores_previous_fixed_number(self):
        command = make_command("materials", {"input": "source.md", "slides_mode": "按内容自动决定", "slides": "17"})
        self.assertEqual(command.count("--slides"), 1)
        self.assertEqual(command[command.index("--slides") + 1], "auto")
        self.assertNotIn("17", command)

    def test_fixed_and_legacy_page_counts_keep_their_number(self):
        for mode in (None, "指定页数", "fixed"):
            values = {"input": "source.md", "slides": "17"}
            if mode is not None:
                values["slides_mode"] = mode
            command = make_command("materials", values)
            self.assertEqual(command[command.index("--slides") + 1], "17")

    def test_automatic_page_count_parses_through_actual_cli(self):
        from materials2video import build_parser
        command = make_command("materials", {"input": "source.md", "slides_mode": "auto", "slides": "invalid old value"})
        args = build_parser().parse_args(command[3:])
        self.assertIsNone(args.slides)

    def test_invalid_page_mode_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "页数模式"):
            make_command("materials", {"input": "source.md", "slides_mode": "unknown"})

    def test_multiple_unicode_space_paths_remain_separate_arguments(self):
        values = {"input": "F:/资料 甲/说明.md\nF:/资料 乙/参考 文档.pdf", "output": "F:/输出 稿/课程.pptx",
                  "template": "F:/模板 库/中文模板.pptx", "slides": "12", "notes_words": "300",
                  "stage": "生成 PPT 和配音视频", "topic": "SoC 验证", "inherit_landppt": True}
        cmd = make_command("materials", values, '--tts-cmd @"F:/命令 稿/tts.txt"')
        self.assertEqual(Path(cmd[2]).name, "materials2video.py")
        self.assertEqual(cmd[3:5], ["F:/资料 甲/说明.md", "F:/资料 乙/参考 文档.pdf"])
        self.assertEqual(cmd[cmd.index("--template") + 1], values["template"])
        self.assertEqual(cmd[cmd.index("--stage") + 1], "video")
        self.assertEqual(cmd[cmd.index("--tts-cmd") + 1], "@F:/命令 稿/tts.txt")
        self.assertIn("--ocr", cmd)
        self.assertNotIn("--no-landppt", cmd)

    def test_key_only_in_child_environment_not_command_or_parent(self):
        secret = "test-new-private-key"
        values = {"input": "source.txt", "api_key": secret, "api_key_env": "ANOTHER_KEY"}
        before = dict(os.environ)
        cmd = make_command("materials", values)
        env = material_environment(values)
        self.assertNotIn(secret, " ".join(cmd))
        self.assertEqual(cmd[cmd.index("--api-key-env") + 1], "PPT_LLM_API_KEY")
        self.assertEqual(env["PPT_LLM_API_KEY"], secret)
        self.assertEqual(dict(os.environ), before)

    def test_manual_provider_and_responses_can_override_inherited_config(self):
        values = {"input": "source.txt", "provider": "openai", "model": "new-model", "base_url": "https://example.com/v1",
                  "inherit_landppt": False, "responses": "Responses", "ocr": False, "api_key_env": "MY_LLM_KEY"}
        cmd = make_command("materials", values)
        self.assertNotIn("--landppt-root", cmd)
        self.assertNotIn("--no-landppt", cmd)
        self.assertIn("--responses", cmd)
        self.assertIn("--no-ocr", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "new-model")
        values["responses"] = "Chat Completions"
        self.assertIn("--no-responses", make_command("materials", values))

    def test_model_parameters_do_not_require_external_project_configuration(self):
        values = {'input': 'source.txt', 'model_config': 'independent-model.json'}
        command = make_command('materials', values)
        self.assertIn('--model-config', command)
        self.assertNotIn('--landppt-root', command)
        self.assertNotIn('--no-landppt', command)

    def test_avatar_stage_requires_reference_and_ignores_it_in_other_stages(self):
        values = {"input": "source.md", "stage": "avatar"}
        with self.assertRaisesRegex(ValueError, "参考"):
            make_command("materials", values)
        values["avatar_ref"] = "F:/参考照片/我的 照片.jpg"
        cmd = make_command("materials", values)
        self.assertEqual(cmd[cmd.index("--avatar-ref") + 1], values["avatar_ref"])
        self.assertEqual(cmd[cmd.index("--avatar-driver") + 1], "musetalk")
        values["stage"] = "ppt"
        self.assertNotIn("--avatar-ref", make_command("materials", values))

    def test_key_in_advanced_arguments_rejected(self):
        for advanced in ('--api-key private', '--api-key=private'):
            with self.subTest(advanced=advanced), self.assertRaisesRegex(ValueError, "密码框"):
                make_command("materials", {"input": "source.txt"}, advanced)

    def test_sources_are_deduplicated_and_empty_removed(self):
        self.assertEqual(material_sources(" a b.txt\n\n c.md\na b.txt"), ["a b.txt", "c.md"])
        with self.assertRaises(ValueError):
            make_command("materials", {"input": "unsupported.exe"})

    def test_dropped_materials_select_new_tab_and_pptx_keeps_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            for extension in ("txt", "md", "pdf", "doc", "docx", "word", "pptx"):
                path = Path(tmp) / f"资料 示例.{extension}"
                path.touch()
                self.assertEqual(startup_file(path)[0], "convert" if extension == "pptx" else "materials")

    def test_worker_passes_env_and_redacts_accidental_output(self):
        app = DesktopApp.__new__(DesktopApp)
        app.task_id = 1
        app.cancel_event = threading.Event()
        app.process_lock = threading.Lock()
        app.events = queue.Queue()
        secret = "test-new-private-key"
        process = Mock(stdout=iter(["accidental " + secret + "\n"]))
        process.wait.return_value = 0
        env = {"PPT_LLM_API_KEY": secret}
        with patch("desktop_gui.subprocess.Popen", return_value=process) as popen:
            app.worker(["python", "script.py"], env, (secret,))
        self.assertEqual(popen.call_args.kwargs["env"], env)
        output = str(list(app.events.queue))
        self.assertNotIn(secret, output)
        self.assertIn("已隐藏 API Key", output)

    def test_every_gui_stage_parses_through_actual_cli(self):
        from materials2video import build_parser
        for label, stage in MATERIAL_STAGES.items():
            with self.subTest(stage=stage):
                values = {"input": "F:/资料 甲/说明.txt\nF:/资料 乙/参考.pdf", "stage": label,
                          "output": "F:/成品 甲/课程.pptx", "avatar_ref": "F:/照片/人物.jpg",
                          "slides": "8", "notes_words": "300", "template": "F:/模板/默认.pptx",
                          "landppt_root": "F:/Projects/LandPPT", "ppt_master_root": "F:/Projects/ppt-master"}
                command = make_command("materials", values)
                args = build_parser().parse_args(command[3:])
                self.assertEqual(args.stage, stage)
                self.assertEqual(args.sources, ["F:/资料 甲/说明.txt", "F:/资料 乙/参考.pdf"])
                self.assertEqual(args.slides, 8)
                self.assertEqual(args.notes_words, 300)
                self.assertEqual(args.output, "F:/成品 甲/课程.pptx")
                if stage == "avatar":
                    self.assertEqual(args.avatar_driver, "musetalk")
                    self.assertEqual(args.avatar_ref, values["avatar_ref"])

    def test_actual_cli_accepts_advanced_video_flags_and_safe_key_override(self):
        from materials2video import build_parser, workflow_options
        secret = "ephemeral-test-key"
        values = {"input": "F:/资料/source.md", "provider": "openai", "model": "chosen-model",
                  "inherit_landppt": False, "api_key": secret, "responses": "Responses", "ocr": False,
                  "render": "powerpoint", "tts": "cmd", "requirements": "保留复位约束"}
        command = make_command("materials", values,
            '--tts-cmd @"F:/配音 命令/tts.txt" --subtitles --preset-vertical --tts-workers 2 --max-tokens 16000')
        args = build_parser().parse_args(command[3:])
        with patch.dict(os.environ, material_environment(values, {}), clear=True):
            options = workflow_options(args)
        self.assertNotIn("--landppt-root", command)
        self.assertEqual(options["llm_overrides"]["api_key"], secret)
        self.assertNotIn(secret, " ".join(command))
        self.assertTrue(options["llm_overrides"]["use_responses_api"])
        self.assertFalse(options["ocr"])
        self.assertEqual(options["video_options"]["tts_cmd"], "@F:/配音 命令/tts.txt")
        self.assertEqual(options["video_options"]["tts_workers"], 2)
        self.assertTrue(options["video_options"]["subtitles"])

    def test_missing_explicit_environment_key_errors_before_model_call(self):
        from materials2video import build_parser, workflow_options
        command = make_command("materials", {"input": "source.md", "provider": "openai", "model": "chosen",
                               "inherit_landppt": False, "api_key_env": "MISSING_TEST_KEY"})
        args = build_parser().parse_args(command[3:])
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, "MISSING_TEST_KEY 未设置"):
            workflow_options(args)


class MaterialsTkTests(unittest.TestCase):
    def setUp(self):
        self.app.fields['materials']['slides_mode'].set('按内容自动决定')
        self.app.fields['materials']['outline_detail'].set('详细教学')

    @classmethod
    def setUpClass(cls):
        try:
            import tkinter as tk
            cls.window = tk.Tk()
            cls.window.withdraw()
        except Exception as exc:
            raise unittest.SkipTest(f"Tk display unavailable: {type(exc).__name__}")
        with patch("authoring.settings.load_public_settings", return_value={
                "provider": "openai", "model": "configured-model", "base_url": "https://example.invalid/v1",
                "has_api_key": True, "configured": True, "config_path": "test-model.json"}):
            cls.app = DesktopApp(cls.window)
        cls.window.update_idletasks()

    @classmethod
    def tearDownClass(cls):
        cls.app.closed = True
        cls.window.destroy()

    def test_existing_tabs_remain_indices_zero_and_one(self):
        self.assertEqual(len(self.app.tabs.tabs()), 3)
        for index, expected in enumerate(("convert", "avatar", "materials")):
            self.app.tabs.select(index)
            self.assertEqual(self.app.mode(), expected)

    def test_both_tabs_share_model_fields_and_external_project_controls_are_gone(self):
        for key in ('provider', 'model', 'api_key', 'model_config', 'base_url', 'json_mode'):
            self.assertIs(self.app.fields['convert'][key], self.app.fields['materials'][key])
        self.assertEqual(self.app.convert_model_button.winfo_manager(), 'grid')
        self.assertEqual(self.app.fields['convert']['notes_mode'].get(), '模型生成/完善讲稿')
        for values in (self.app.fields['convert'], self.app.fields['materials']):
            self.assertNotIn('inherit_landppt', values)
            self.assertNotIn('landppt_root', values)
            self.assertNotIn('ppt_master_root', values)
        self.assertEqual(self.app.import_button.cget('text'), '导入项目成品')

    def test_material_voice_controls_are_on_main_form_before_avatar_and_refresh_keeps_choices_on_failure(self):
        values = self.app.fields['materials']
        old_stage, old_backend = values['stage'].get(), values['tts'].get()
        try:
            # Positions need real geometry, which Tk computes only for a shown window.
            self.window.attributes('-alpha', 0.0)
            self.window.deiconify()
            self.window.geometry('1120x870')
            self.app.tabs.select(2)
            values['stage'].set('avatar')
            values['tts'].set('edge')
            self.app.material_settings_open.set(False)
            self.app.toggle_material_settings()
            self.app.material_canvas.yview_moveto(0)
            self.window.update()
            stage = self.app.material_rows['stage'][1]
            backend = self.app.material_rows['tts'][1]
            voice = self.app.material_rows['voice'][1]
            avatar = self.app.material_rows['avatar_ref'][1]
            canvas = self.app.material_canvas
            self.assertIs(backend.master, voice.master)
            self.assertIsNot(voice.master, self.app.material_settings)
            self.assertNotIn(self.app.material_settings, (stage.master, backend.master, avatar.master))
            # Sections are separate grids, so compare positions on screen, not within a parent.
            self.assertLess(stage.winfo_rooty(), backend.winfo_rooty())
            self.assertLess(backend.winfo_rooty(), voice.winfo_rooty())
            self.assertLess(voice.winfo_rooty(), avatar.winfo_rooty())
            self.assertEqual(canvas.yview()[0], 0.0)
            self.assertLessEqual(voice.winfo_rooty() + voice.winfo_height(), canvas.winfo_rooty() + canvas.winfo_height())
            before = tuple(voice.cget('values'))
            with patch('desktop_gui.fetch_edge_voices', side_effect=RuntimeError('test offline')):
                self.app.refresh_voices('materials')
                deadline = time.monotonic() + 3
                while self.app.voice_refreshing and time.monotonic() < deadline:
                    self.app.poll()
                    time.sleep(.01)
            self.assertFalse(self.app.voice_refreshing)
            self.assertEqual(tuple(voice.cget('values')), before)
            self.assertIn('保留', self.app.voice_status['materials'].get())
            self.assertFalse(self.app.voice_buttons['materials'].instate(['disabled']))
        finally:
            values['stage'].set(old_stage)
            values['tts'].set(old_backend)
            self.window.withdraw()
            self.window.attributes('-alpha', 1.0)

    def test_local_voice_selected_from_edge_on_both_pages(self):
        from tts_voices import LOCAL_LABEL, LOCAL_VOICE
        for mode in ('convert', 'materials'):
            fields = self.app.fields[mode]
            old_backend, old_voice = fields['tts'].get(), fields['voice'].get()
            try:
                with patch.object(Path, 'is_file', return_value=True):
                    fields['tts'].set('edge')
                    self.assertIn(LOCAL_LABEL, self.app.voice_widgets[mode].cget('values'))
                fields['voice'].set(LOCAL_LABEL)
                self.assertEqual(fields['tts'].get(), 'local')
                self.assertTrue(self.app.voice_buttons[mode].instate(['disabled']))
                values = {key: field.get() for key, field in fields.items()}
                values['input'] = 'source.md' if mode == 'materials' else 'source.pptx'
                command = make_command(mode, values)
                self.assertEqual(command[command.index('--tts') + 1], 'local')
                self.assertEqual(command[command.index('--voice') + 1], LOCAL_VOICE.name)
                fields['tts'].set('edge')
                self.assertIn('YunxiNeural', fields['voice'].get())
            finally:
                fields['tts'].set(old_backend)
                fields['voice'].set(old_voice)

    def test_voice_backend_switch_resets_incompatible_edge_voice_and_custom_remains_editable(self):
        from tts_voices import voice_id
        for mode in ('convert', 'materials'):
            values = self.app.fields[mode]
            try:
                values['tts'].set('edge')
                values['voice'].set('zh-CN-YunxiNeural')
                values['tts'].set('openai')
                self.assertEqual(voice_id('openai', values['voice'].get()), 'alloy')
                self.assertFalse(self.app.voice_widgets[mode].instate(['readonly']))
                values['tts'].set('cmd')
                self.assertEqual(values['voice'].get(), '')
                values['voice'].set('custom_speaker')
                command = make_command(mode, {key: value.get() for key, value in values.items()} | {'input': 'source.md' if mode == 'materials' else 'source.pptx'})
                self.assertEqual(command[command.index('--voice') + 1], 'custom_speaker')
            finally:
                values['tts'].set('edge')

    def wait_for_model_operation(self):
        deadline = time.monotonic() + 8
        while self.app.model_busy and time.monotonic() < deadline:
            self.app.poll()
            time.sleep(.01)
        self.assertFalse(self.app.model_busy)

    @unittest.skipUnless(os.name == 'nt', 'DPAPI save verification requires Windows')
    def test_async_save_and_real_http_connection_test_use_independent_config(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        requests = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                body = json.dumps({'choices': [{'message': {'content': '{"ok":true}'}, 'finish_reason': 'stop'}]}).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers(); self.wfile.write(body)
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        values = self.app.model_fields
        original = {key: value.get() for key, value in values.items()}
        original_public = dict(self.app.model_public_settings)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                config = Path(tmp) / 'model.json'
                for key, value in {'model_config': str(config), 'provider': 'openai', 'model': 'local-test',
                                   'base_url': f'http://127.0.0.1:{server.server_port}/v1', 'api_key': 'gui-dpapi-test-key',
                                   'api_key_env': '', 'responses': 'Chat Completions', 'reasoning': '关闭',
                                   'max_tokens': '2048', 'model_timeout': '3', 'temperature': '0.2'}.items():
                    values[key].set(value)
                self.app.open_model_settings()
                started = time.monotonic()
                self.app.model_operation('save')
                self.assertLess(time.monotonic() - started, .5)
                self.wait_for_model_operation()
                self.assertTrue(config.is_file())
                self.assertNotIn('gui-dpapi-test-key', config.read_text())
                self.assertEqual(values['api_key'].get(), '')
                self.app.model_operation('test')
                self.wait_for_model_operation()
                self.assertEqual(len(requests), 1)
                self.assertEqual(requests[0]['model'], 'local-test')
                self.assertIn('连接成功', self.app.model_action_status.get())
        finally:
            server.shutdown(); server.server_close(); server_thread.join(timeout=2)
            self.app.model_public_settings = original_public
            for key, value in original.items():
                values[key].set(value)
            self.app.refresh_material_model_info()
            self.app.model_dialog.withdraw()

    def test_notes_continue_clears_prior_advanced_flags_and_actual_cli_keeps_manual_notes(self):
        from ppt2video import build_parser
        values = self.app.fields['convert']
        original = {key: values[key].get() for key in ('input', 'output', 'build', 'notes_mode', 'dry_run')}
        previous_advanced = self.app.advanced.get()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                deck = Path(tmp) / 'edited.pptx'
                deck.touch()
                self.app.advanced.set('--slides auto --stage avatar --notes-mode enhance --output old.mp4 --build old_build')
                self.app.continue_with_ppt(deck)
                self.assertEqual(self.app.advanced.get(), '')
                command = make_command('convert', {key: value.get() for key, value in values.items()}, self.app.advanced.get())
                args = build_parser().parse_args(command[3:])
                self.assertEqual(args.notes_mode, 'keep')
                self.assertIsNone(args.output)
                self.assertIsNone(args.build)
                self.assertEqual(args.stage, 'video')
                self.assertNotIn('--slides', command)
        finally:
            self.app.advanced.set(previous_advanced)
            for key, value in original.items():
                values[key].set(value)

    def test_notes_continue_explicitly_keeps_edits_and_clears_old_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            deck = Path(tmp) / 'edited.pptx'
            deck.touch()
            values = self.app.fields['convert']
            original = {key: values[key].get() for key in ('input', 'output', 'build', 'notes_mode', 'dry_run')}
            try:
                values['output'].set('old.mp4'); values['build'].set('old_build')
                self.app.continue_with_ppt(deck)
                self.assertEqual(values['input'].get(), str(deck.resolve()))
                self.assertEqual(values['notes_mode'].get(), '保留原 Notes')
                self.assertEqual(values['output'].get(), '')
                self.assertEqual(values['build'].get(), '')
                self.assertEqual(self.app.mode(), 'convert')
            finally:
                for key, value in original.items():
                    values[key].set(value)

    def test_key_field_empty_and_model_summary_safe(self):
        self.app.open_model_settings()
        values = self.app.fields["materials"]
        self.assertEqual(values["api_key"].get(), "")
        self.assertIn("configured-model", self.app.material_model_info.get())
        self.assertNotIn("never-display-in-ui", self.app.material_model_info.get())
        self.assertEqual(self.app.material_rows["api_key"][1].cget("show"), "●")
        self.app.model_dialog.withdraw()

    def test_model_configuration_button_is_outside_scrolling_and_opens_real_dialog(self):
        self.app.tabs.select(2)
        self.assertEqual(self.app.model_config_button.winfo_manager(), 'pack')
        self.assertNotEqual(self.app.model_config_button.master, self.app.material_canvas)
        self.app.open_model_settings()
        self.window.update_idletasks()
        self.assertTrue(self.app.model_dialog.winfo_exists())
        for name in ('provider', 'model', 'base_url', 'api_key', 'responses', 'json_mode', 'max_tokens',
                     'temperature', 'model_timeout', 'reasoning', 'reasoning_effort'):
            self.assertIn(name, self.app.fields['materials'])
            self.assertTrue(self.app.material_rows[name][1].grid_info())
        self.assertIsNone(self.window.grab_current())
        self.app.model_dialog.withdraw()

    def test_avatar_appearance_controls_follow_material_stage(self):
        values = self.app.fields['materials']
        try:
            values['stage'].set('avatar')
            for key in ('avatar_ref', 'avatar_pos', 'avatar_size', 'avatar_shape'):
                self.assertTrue(self.app.material_rows[key][1].grid_info())
            values['stage'].set('ppt')
            for key in ('avatar_ref', 'avatar_pos', 'avatar_size', 'avatar_shape'):
                self.assertFalse(self.app.material_rows[key][1].grid_info())
        finally:
            values['stage'].set('生成 PPT 和配音视频')

    def test_completion_window_is_nonblocking_and_lists_actual_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / '自动标题.pptx'
            output.touch()
            result = {'status': 'complete', 'stage': 'ppt', 'pptx': str(output), 'slide_count': 4}
            self.app.last_result = result
            self.app.show_result_window(result)
            self.window.update_idletasks()
            self.assertTrue(self.app.completion_window.winfo_exists())
            self.assertIsNone(self.window.grab_current())
            labels = [str(child.cget('text')) for child in self.app.completion_window.winfo_children()[0].winfo_children()
                      if 'text' in child.keys()]
            self.assertIn(str(output), '\n'.join(labels))
            self.app.completion_window.destroy()

    def test_each_gui_job_requests_a_unique_result_file(self):
        values = self.app.fields['materials']
        original_input, original_stage = values['input'].get(), values['stage'].get()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                source = Path(tmp) / 'source.md'
                source.write_text('fixture', encoding='utf-8')
                values['input'].set(str(source))
                values['stage'].set('ppt')
                self.app.tabs.select(2)
                thread = Mock()
                thread.is_alive.return_value = False
                with patch('desktop_gui.threading.Thread', return_value=thread):
                    self.app.start()
                    first = self.app.task_context['result_file']
                    self.assertEqual(self.app.task_context['command'][-2:], ['--result', first])
                    self.app.start()
                    second = self.app.task_context['result_file']
                self.assertNotEqual(first, second)
                self.assertFalse(Path(first).exists())
                self.assertNotIn(values['api_key'].get() or 'impossible-secret', ' '.join(self.app.task_context['command']))
        finally:
            self.app.thread = None
            values['input'].set(original_input)
            values['stage'].set(original_stage)
            self.app.start_button.configure(state='normal')
            self.app.stop_button.configure(state='disabled')
            self.app.import_button.configure(state='normal')
            if self.app.result_temp is not None:
                self.app.result_temp.cleanup()
                self.app.result_temp = None

    def test_material_fields_update_source_list_and_avatar_visibility(self):
        values = self.app.fields["materials"]
        values["input"].set("F:/资料 一.txt\nF:/资料 二.pdf")
        self.assertEqual(self.app.material_list.size(), 2)
        self.app.material_list.selection_set(0)
        self.app.remove_material_sources()
        self.assertEqual(values["input"].get(), "F:/资料 二.pdf")
        values["stage"].set("生成 PPT 和配音视频")
        self.assertFalse(self.app.material_rows["avatar_ref"][0].grid_info())
        values["stage"].set("生成视频并添加对口型数字人")
        self.assertTrue(self.app.material_rows["avatar_ref"][0].grid_info())
        values["stage"].set("生成 PPT 和配音视频")

    def test_settings_expand_inside_scrollable_panel(self):
        collapsed = self.app.material_canvas.bbox("all")[3]
        self.app.material_settings_open.set(True)
        self.app.toggle_material_settings()
        self.assertTrue(self.app.material_settings.grid_info())
        self.assertGreater(self.app.material_canvas.bbox("all")[3], collapsed + 100)
        self.app.material_settings_open.set(False)
        self.app.toggle_material_settings()
        self.assertFalse(self.app.material_settings.grid_info())
        self.app.material_canvas.yview_moveto(0)

    def test_page_count_mode_defaults_to_auto_and_toggles_without_losing_number(self):
        values = self.app.fields["materials"]
        self.assertEqual(values["slides_mode"].get(), "按内容自动决定")
        self.assertEqual(values["slides"].get(), "10")
        entry = self.app.material_rows["slides"][1]
        self.assertTrue(entry.instate(["disabled"]))
        try:
            values['slides_mode'].set('指定页数')
            values["slides"].set("17")
            values["slides_mode"].set("按内容自动决定")
            self.assertTrue(entry.instate(["disabled"]))
            command = make_command("materials", {key: variable.get() for key, variable in values.items()} | {"input": "source.md"})
            self.assertEqual(command[command.index("--slides") + 1], "auto")
            values["slides_mode"].set("指定页数")
            self.assertFalse(entry.instate(["disabled"]))
            self.assertEqual(values["slides"].get(), "17")
        finally:
            values["slides_mode"].set("按内容自动决定")
            values["slides"].set("10")

    def test_notes_length_mode_toggles_independently_and_keeps_fixed_number(self):
        values = self.app.fields["materials"]
        values['slides_mode'].set('指定页数')
        self.assertEqual(values["notes_mode"].get(), "指定字数")
        self.assertEqual(values["notes_words"].get(), "300")
        entry = self.app.material_rows["notes_words"][1]
        self.assertFalse(entry.instate(["disabled"]))
        try:
            values["notes_words"].set("700")
            values["notes_mode"].set("按页内容自适应")
            self.assertTrue(entry.instate(["disabled"]))
            self.assertFalse(self.app.material_rows["slides"][1].instate(["disabled"]))
            command = make_command("materials", {key: variable.get() for key, variable in values.items()} | {"input": "source.md"})
            self.assertEqual(command[command.index("--notes-words") + 1], "auto")
            self.assertEqual(command[command.index("--slides") + 1], "10")
            values["slides_mode"].set("按内容自动决定")
            values["notes_mode"].set("指定字数")
            self.assertFalse(entry.instate(["disabled"]))
            self.assertTrue(self.app.material_rows["slides"][1].instate(["disabled"]))
            self.assertEqual(values["notes_words"].get(), "700")
        finally:
            values["notes_mode"].set("指定字数")
            values["notes_words"].set("300")
            values["slides_mode"].set("按内容自动决定")


if __name__ == "__main__":
    unittest.main()
