import json
import io
import runpy
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from authoring.workflow import run_workflow
import authoring.workflow as workflow


class WorkflowTests(unittest.TestCase):
    def test_connection_failure_result_keeps_safe_type_stage_and_error_code(self):
        from authoring.llm import LLMConnectionError
        failure = LLMConnectionError('连接被重置', kind='connection_reset', system_error=10054,
                                     phase='read_response')
        self.planner.return_value.generate_slide_content.side_effect = failure
        with self.assertRaises(LLMConnectionError):
            run_workflow([self.source], self.output, **self.options)
        result = json.loads((self.work / 'result.json').read_text(encoding='utf-8'))
        self.assertEqual(result['error_type'], 'LLMConnectionError')
        self.assertEqual(result['transport_error'], {'kind': 'connection_reset',
                         'phase': 'read_response', 'system_error': 10054})

    def test_long_automatic_outline_generates_all_content_notes_and_reuses_cache(self):
        def long_outline(sources, **kwargs):
            draft = self.make_outline(sources, slide_count=102)
            template_unit = draft['learning_units'][0]
            draft['learning_units'] = [{**template_unit, 'id': f'unit_{index}'} for index in range(1, 103)]
            for page, unit in zip(draft['slides'], draft['learning_units']):
                page['learning_unit_ids'] = [unit['id']]
            return draft
        self.planner.return_value.generate_outline.side_effect = long_outline
        options = {**self.options, 'slide_count': None, 'notes_words': None}
        result = run_workflow([self.source], self.output, **options)
        self.assertEqual(result['slide_count'], 102)
        cache = json.loads((self.work / 'cache.json').read_text(encoding='utf-8'))
        self.assertEqual(len(cache['contents']), 102)
        self.assertEqual(len(cache['slides']), 102)
        run_workflow([self.source], self.output, **options)
        self.assertEqual(self.planner.return_value.generate_slide_content.call_count, 102)
        self.assertEqual(self.planner.return_value.generate_notes.call_count, 102)

    def test_fitting_mixed_chinese_body_survives_generation_notes_and_cache_resume(self):
        original_content = self.make_content
        def mixed_content(outline, slide, sources, **kwargs):
            result = original_content(outline, slide, sources, **kwargs)
            result['bullets'] = [
                'Non-cacheable场景：INC-ONC、IWT/OWT、IWB-OWT/IWT-OWB、Device/S.O',
                'Non-Shareable场景：页表标记为非共享，或共享但不扩展到其他集群(BROADCAST*=0)']
            return result
        self.planner.return_value.generate_slide_content.side_effect = mixed_content
        options = {**self.options, 'notes_words': None}
        result = run_workflow([self.source], self.output, **options)
        self.assertEqual(result['status'], 'complete')
        content = json.loads((self.work / 'contents/001.json').read_text(encoding='utf-8'))
        self.assertGreater(len(content['bullets'][0]), 50)
        self.assertIn('IWB-OWT/IWT-OWB', content['bullets'][0])
        self.assertIn('BROADCAST*=0', content['bullets'][1])
        self.assertTrue((self.work / 'slides/001.json').is_file())
        run_workflow([self.source], self.output, **options)
        self.assertEqual(self.planner.return_value.generate_slide_content.call_count, 2)
        self.assertEqual(self.planner.return_value.generate_notes.call_count, 2)

    def test_changed_generation_key_preserves_old_pending_outline_before_replanning(self):
        self.work.mkdir(parents=True)
        previous = {'key': 'old-key', 'state': {'pending_outline': {'title': '已有大纲', 'slides': [1, 2]}}}
        original = json.dumps(previous, ensure_ascii=False, indent=2).encode('utf-8')
        (self.work / 'outline_progress.json').write_bytes(original)
        self.planner.return_value.generate_outline.side_effect = RuntimeError('服务中断')
        with self.assertRaisesRegex(RuntimeError, '服务中断'):
            run_workflow([self.source], self.output, **self.options)
        saved = list(self.work.glob('outline_progress.previous-*.json'))
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].read_bytes(), original)
        self.assertEqual((self.work / 'outline_progress.json').read_bytes(), original)

    def test_pdf_ocr_fallback_is_connected_to_normal_workflow(self):
        import pymupdf as fitz
        from PIL import Image
        path = self.root / 'intro.pdf'
        with fitz.open() as pdf:
            for color in ('white', 'gray'):
                stream = io.BytesIO()
                Image.new('RGB', (640, 360), color).save(stream, format='PNG')
                page = pdf.new_page(width=640, height=360)
                page.insert_image(page.rect, stream=stream.getvalue())
            pdf.save(path)
        with patch('authoring.sources._ocr_page', side_effect=['', '复位信号保持两个时钟周期，随后检查空闲状态。']), \
                patch('authoring.pdf_ocr.PDFOCRFallback') as factory:
            factory.return_value.return_value = {'kind': 'blank', 'text': '', 'reason': '背景过场'}
            result = run_workflow([path], self.output, **self.options, ocr=True)
        self.assertEqual(result['status'], 'complete')
        factory.assert_called_once()
        self.assertEqual(factory.call_args.args[1], self.work / 'source_readings')
        factory.return_value.assert_called_once()
        saved = json.loads((self.work / 'sources.json').read_text(encoding='utf-8'))[0]
        self.assertEqual(saved['sections'][0]['locator'], '第 2 页')
        self.assertEqual(saved['metadata']['ocr_fallback_pages'][0]['page'], 1)

    def test_learning_units_saved_before_outline_failure_and_reused_on_resume(self):
        def interrupted(sources, **kwargs):
            units = self.make_outline(sources, slide_count=2)['learning_units']
            kwargs['learning_units_ready'](units)
            raise RuntimeError('outline request timed out')
        self.planner.return_value.generate_outline.side_effect = interrupted
        options = {**self.options, 'slide_count': None, 'stage': 'outline'}
        with self.assertRaisesRegex(RuntimeError, 'timed out'):
            run_workflow([self.source], self.output, **options)
        saved = json.loads((self.work / 'learning_units.json').read_text('utf-8'))
        def resumed(sources, **kwargs):
            self.assertEqual(kwargs['learning_units'], saved)
            return self.make_outline(sources, slide_count=2)
        self.planner.return_value.generate_outline.side_effect = resumed
        messages = []
        result = run_workflow([self.source], self.output, **{**options, 'progress': messages.append})
        self.assertEqual(result['status'], 'complete')
        self.assertTrue(any('复用已识别' in message for message in messages))

    def test_project_model_is_snapshotted_once_without_reference_configuration(self):
        from authoring.llm import LLMConfig
        config = LLMConfig.from_mapping(self.options['llm_overrides'], env={})
        with patch('authoring.workflow.load_model_config', return_value=config) as load, \
                patch('authoring.workflow.load_landppt_config', side_effect=AssertionError('must not read reference project')):
            run_workflow([self.source], self.output, **{**self.options, 'notes_words': 120})
        self.assertEqual(load.call_count, 1)

    def test_automatic_output_uses_outline_title_and_reuses_same_task(self):
        options = {**self.options, 'output_dir': self.root / 'output'}
        first = run_workflow([self.source], None, **options)
        self.assertEqual(Path(first['pptx']).name, '复位课程.pptx')
        self.assertEqual(Path(first['pptx']).parent, self.root / 'output')
        second = run_workflow([self.source], None, **options)
        self.assertEqual(second['pptx'], first['pptx'])
        self.assertEqual(self.outline_calls, 1)

    def test_existing_unowned_output_is_preserved(self):
        self.output.write_bytes(b'previous unrelated deck')
        result = run_workflow([self.source], self.output, **self.options)
        self.assertEqual(self.output.read_bytes(), b'previous unrelated deck')
        self.assertNotEqual(Path(result['pptx']), self.output)

    def test_custom_video_path_cannot_overwrite_another_task(self):
        video = self.root / 'previous.mp4'
        video.write_bytes(b'previous completed video')
        with self.assertRaisesRegex(ValueError, '自定义输出已存在'):
            run_workflow([self.source], self.output, **{**self.options, 'stage': 'video'},
                         video_options={'output': str(video)})
        self.assertEqual(video.read_bytes(), b'previous completed video')
        self.assertEqual(self.outline_calls, 0)

    def test_auto_name_is_shared_by_video_and_avatar(self):
        reference = self.root / 'portrait.jpg'
        reference.write_bytes(b'fixture')
        self.video.side_effect = self._video_with_named_output
        result = run_workflow([self.source], None, **{**self.options, 'stage': 'avatar'},
                              output_dir=self.root / 'output', avatar_options={'ref': str(reference)})
        self.assertEqual(Path(result['pptx']).stem, '复位课程')
        self.assertEqual(Path(result['video']).stem, '复位课程')
        self.assertEqual(Path(result['avatar']).stem, '复位课程_avatar')

    def test_avatar_size_rejected_before_generating_materials(self):
        reference = self.root / 'portrait.jpg'
        reference.write_bytes(b'fixture')
        for size in ('0.9', 'bad', '-1'):
            with self.subTest(size=size), self.assertRaises(ValueError):
                run_workflow([self.source], self.output, **{**self.options, 'stage': 'avatar'},
                             avatar_options={'ref': str(reference), 'size': size})
        self.assertEqual(self.outline_calls, 0)

    def _video_with_named_output(self, options):
        path = Path(options['output'])
        path.write_bytes(b'fake video')
        build = Path(options['build'])
        build.mkdir(parents=True, exist_ok=True)
        (build / 'timeline.json').write_text('[]', encoding='utf-8')
        return {'output': str(path), 'build': str(build), 'dry_run': False}

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source.md'
        self.source.write_text('# 复位验证\n复位信号保持两个时钟周期，随后检查空闲状态。', encoding='utf-8')
        self.output = self.root / 'course.pptx'
        self.work = self.root / 'work'
        self.calls = []
        self.outline_calls = self.slide_calls = 0
        self.fail_slide = None
        self.options = dict(template='clean', master_root=None, use_landppt=False,
                            llm_overrides={'provider': 'openai', 'model': 'test-model',
                                           'base_url': 'https://example.invalid/v1', 'api_key': 'secret_test_123'},
                            slide_count=2, stage='ppt', work_dir=self.work, progress=lambda _: None)
        self.planner = self.enter_patch('authoring.workflow.Planner')
        self.planner.return_value.generate_outline.side_effect = self.make_outline
        self.planner.return_value.generate_slide.side_effect = self.make_slide
        self.planner.return_value.generate_slide_content.side_effect = self.make_content
        self.planner.return_value.generate_notes.side_effect = self.make_notes
        self.render = self.enter_patch('authoring.workflow.render_deck', side_effect=self.render_deck)
        self.video = self.enter_patch('authoring.workflow.ppt2video.run_pipeline', side_effect=self.run_video)
        self.avatar = self.enter_patch('authoring.workflow._run_avatar_process', side_effect=self.run_avatar)

    def enter_patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def make_outline(self, sources, **kwargs):
        self.calls.append('outline')
        self.outline_calls += 1
        return {'title': '复位课程', 'learning_units':[{'id':'unit_01','title':'复位检查',
            'objective':'理解复位后的状态检查','facts':['保持两个时钟周期','检查空闲状态'], 'source_refs':[sources[0]['id']]}], 'slides': [
            {'index': index, 'title': f'复位第{index}页', 'content_points': ['检查空闲状态'],
             'layout': 'content', 'slide_type': 'content', 'source_refs': [sources[0]['id']], 'learning_unit_ids':['unit_01']}
            for index in range(1, kwargs['slide_count'] + 1)]}

    def make_slide(self, outline, slide, sources, **kwargs):
        self.calls.append(f'slide{slide["index"]}')
        self.slide_calls += 1
        if self.fail_slide == slide['index']:
            raise RuntimeError('service unavailable')
        return {**slide, 'subtitle': '', 'bullets': ['保持两个时钟周期', '检查空闲状态'], 'columns': [],
                'notes': '我们首先拉高复位信号，使电路进入已知状态。保持两个完整的时钟周期后，再按照设计要求释放复位。接下来检查控制器是否进入空闲状态，并确认输出信号符合预期。' * 2}

    def make_content(self, outline, slide, sources, **kwargs):
        content = self.make_slide(outline, slide, sources, **kwargs)
        content.pop('notes')
        return content

    def make_notes(self, outline, slide, sources, **kwargs):
        self.calls.append(f'notes{slide["index"]}')
        return '我们首先拉高复位信号，使电路进入已知状态。保持两个完整的时钟周期后，再按照设计要求释放复位。接下来检查控制器是否进入空闲状态，并确认输出信号符合预期。' * 2

    def render_deck(self, slides, output, **kwargs):
        self.calls.append('render')
        self.assertTrue(all(slide['notes'] for slide in slides))
        Path(output).write_bytes(b'fake-pptx')
        return Path(output)

    def run_video(self, options):
        self.calls.append('video')
        self.assertEqual(Path(options['pptx']), self.output)
        path = Path(options['output'])
        build = Path(options['build'])
        build.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'fake-mp4')
        (build / 'timeline.json').write_text('[]', encoding='utf-8')
        return {'output': str(path), 'build': str(build), 'timeline': str(build / 'timeline.json'), 'dry_run': False}

    def run_avatar(self, argv, log_path, **kwargs):
        self.calls.append('avatar')
        output = next(value.split('=', 1)[1] for value in argv if value.startswith('--output='))
        Path(output).write_bytes(b'fake-avatar')
        Path(log_path).write_text('数字人测试日志', encoding='utf-8')

    def test_outline_slide_notes_video_avatar_order_and_no_secrets_saved(self):
        reference = self.root / 'portrait.jpg'
        reference.write_bytes(b'fixture')
        result = run_workflow([self.source], self.output, **{**self.options, 'stage': 'avatar'},
                              avatar_options={'ref': str(reference), 'size': 0.22})
        self.assertEqual(self.calls, ['outline', 'slide1', 'slide2', 'notes1', 'notes2', 'render', 'video', 'avatar'])
        self.assertTrue(Path(result['pptx']).is_file())
        self.assertTrue(Path(result['avatar']).is_file())
        self.assertTrue(Path(result['avatar_log']).is_file())
        argv = self.avatar.call_args.args[0]
        self.assertIn('--driver=musetalk', argv)
        self.assertIn('--build=' + str(self.output.with_name('course_build')), argv)
        for path in self.work.rglob('*.json'):
            text = path.read_text(encoding='utf-8')
            self.assertNotIn('secret_test_123', text)
            self.assertNotIn('api_key', text)
        self.assertIn('我们首先拉高', (self.work / 'notes_review.md').read_text(encoding='utf-8'))

    def test_outline_stage_stops_before_detail_and_output(self):
        result = run_workflow([self.source], self.output, **{**self.options, 'stage': 'outline'})
        self.assertEqual(self.calls, ['outline'])
        self.assertFalse(self.output.exists())
        self.assertTrue(Path(result['outline']).exists())

    def test_fixed_notes_use_speech_role_after_all_content_with_actual_neighbors(self):
        self.planner.return_value.generate_slide.side_effect = AssertionError('fixed Notes must use the separate speech stage')
        def inherited(root, *, user_id=None, role=None):
            return {'provider': 'openai', 'model': role + '-model'}
        options = {**self.options, 'notes_words': 300, 'use_landppt': True,
                   'llm_overrides': {'base_url': 'https://example.invalid/v1'}}
        with patch('authoring.workflow.load_landppt_config', side_effect=inherited) as loader:
            run_workflow([self.source], self.output, **options)
        self.assertEqual(self.calls, ['outline', 'slide1', 'slide2', 'notes1', 'notes2', 'render'])
        self.assertEqual([call.kwargs['role'] for call in loader.call_args_list],
                         ['outline', 'slide_generation', 'speech_script'])
        clients = [call.args[0].config.model for call in self.planner.call_args_list]
        self.assertEqual(clients, ['outline-model', 'slide_generation-model', 'speech_script-model'])
        notes_calls = self.planner.return_value.generate_notes.call_args_list
        self.assertEqual([call.kwargs['notes_words'] for call in notes_calls], [300, 300])
        self.assertEqual(notes_calls[0].kwargs['next_slide']['index'], 2)
        self.assertEqual(notes_calls[1].kwargs['previous_slide']['index'], 1)
        self.assertIn('我们首先拉高', notes_calls[1].kwargs['previous_notes'])
        self.assertTrue(all('notes' not in call.args[1] for call in notes_calls))

    def test_notes_prompt_version_refreshes_only_speech_and_reuses_new_cache(self):
        for notes_words in (300, None):
            with self.subTest(notes_words=notes_words):
                work = self.work / str(notes_words)
                options = {**self.options, 'notes_words': notes_words, 'work_dir': work}
                with patch('authoring.workflow.NOTES_PROMPT_VERSION', 'first', create=True):
                    run_workflow([self.source], None, output_dir=self.root / str(notes_words), **options)
                before = (self.outline_calls, self.slide_calls,
                          self.planner.return_value.generate_notes.call_count)
                fingerprint = json.loads((work / 'job.json').read_text(encoding='utf-8'))['fingerprint']
                with patch('authoring.workflow.NOTES_PROMPT_VERSION', 'second', create=True):
                    run_workflow([self.source], None, output_dir=self.root / str(notes_words), **options)
                    self.assertEqual((self.outline_calls, self.slide_calls), before[:2])
                    self.assertEqual(self.planner.return_value.generate_notes.call_count, before[2] + 2)
                    self.assertEqual(json.loads((work / 'job.json').read_text(encoding='utf-8'))['fingerprint'], fingerprint)
                    run_workflow([self.source], None, output_dir=self.root / str(notes_words), **options)
                    self.assertEqual(self.planner.return_value.generate_notes.call_count, before[2] + 2)

    def test_outline_detail_is_saved_and_different_modes_do_not_share_plan_cache(self):
        run_workflow([self.source], self.output, **self.options)
        first = json.loads((self.work / 'job.json').read_text(encoding='utf-8'))
        self.assertEqual(first['parameters']['outline_detail'], 'detailed')
        run_workflow([self.source], self.output, **{**self.options, 'outline_detail': 'compact'})
        second = json.loads((self.work / 'job.json').read_text(encoding='utf-8'))
        self.assertEqual(second['parameters']['outline_detail'], 'compact')
        self.assertNotEqual(first['fingerprint'], second['fingerprint'])
        self.assertEqual(self.outline_calls, 2)
        self.assertEqual(self.planner.return_value.generate_outline.call_args.kwargs['outline_detail'], 'compact')
        run_workflow([self.source], self.output, **{**self.options, 'outline_detail': 'compact'})
        self.assertEqual(self.outline_calls, 2)

    def test_stage_skill_changes_refresh_only_their_generation_stage_and_dependencies(self):
        signatures = {'outline': 'outline-first', 'content': 'content-first', 'notes': 'notes-first'}
        counts = lambda: (self.outline_calls, self.slide_calls, self.planner.return_value.generate_notes.call_count)
        with patch('authoring.workflow.skill_signature', side_effect=lambda stage: signatures[stage], create=True) as signature:
            run_workflow([self.source], self.output, **self.options)
            fingerprint = json.loads((self.work / 'job.json').read_text(encoding='utf-8'))['fingerprint']
            self.assertEqual(counts(), (1, 2, 2))
            run_workflow([self.source], self.output, **self.options)
            self.assertEqual(counts(), (1, 2, 2))
            signatures['notes'] = 'notes-second'
            run_workflow([self.source], self.output, **self.options)
            self.assertEqual(counts(), (1, 2, 4))
            signatures['content'] = 'content-second'
            run_workflow([self.source], self.output, **self.options)
            self.assertEqual(counts(), (1, 4, 6))
            signatures['outline'] = 'outline-second'
            run_workflow([self.source], self.output, **self.options)
            self.assertEqual(self.outline_calls, 2)
            refreshed = counts()
            run_workflow([self.source], self.output, **self.options)
            self.assertEqual(counts(), refreshed)
            self.assertEqual(json.loads((self.work / 'job.json').read_text(encoding='utf-8'))['fingerprint'], fingerprint)
            self.assertEqual([call.args[0] for call in signature.call_args_list], ['outline', 'content', 'notes'] * 6)

    def test_legacy_content_cache_preserves_confirmed_pages_and_adopts_skill_signatures(self):
        options = {**self.options, 'notes_words': None}
        run_workflow([self.source], self.output, **options)
        job = json.loads((self.work / 'job.json').read_text(encoding='utf-8'))
        outline = json.loads((self.work / 'outline.json').read_text(encoding='utf-8'))
        legacy_key = workflow._hash({'generation': job['fingerprint'], 'outline': outline})
        cache_path = self.work / 'cache.json'
        cache = json.loads(cache_path.read_text(encoding='utf-8'))
        cache.pop('outline_skill_signature', None)
        cache['contents'] = {'1': legacy_key, '2': legacy_key}
        cache_path.write_text(json.dumps(cache), encoding='utf-8')
        self.planner.return_value.generate_outline.side_effect = AssertionError('keep the confirmed legacy outline')
        self.planner.return_value.generate_slide_content.side_effect = AssertionError('keep confirmed legacy content')
        with patch('authoring.workflow.skill_signature', side_effect=lambda stage: 'new-' + stage, create=True):
            run_workflow([self.source], self.output, **options)
            adopted = json.loads(cache_path.read_text(encoding='utf-8'))
            self.assertEqual(adopted['outline_skill_signature'], 'new-outline')
            self.assertEqual(adopted['contents'], {str(index): workflow._hash(
                {'generation': legacy_key, 'skill': 'new-content'}) for index in (1, 2)})
            self.assertEqual(self.planner.return_value.generate_notes.call_count, 4)
            run_workflow([self.source], self.output, **options)
            self.assertEqual(self.planner.return_value.generate_notes.call_count, 4)

    def test_legacy_fixed_task_keeps_confirmed_content_output_and_custom_video(self):
        original_hash = workflow._hash
        def legacy_hash(value):
            if isinstance(value, dict) and value.get('schema') == 2 and 'models' in value:
                value = {**value, 'models': {role: value['models'][role] for role in ('outline', 'slide_generation')}}
            return original_hash(value)
        video = self.root / 'custom-video.mp4'
        options = {**self.options, 'stage': 'video', 'notes_words': 300}
        with patch('authoring.workflow._hash', side_effect=legacy_hash):
            first = run_workflow([self.source], self.output, **options, video_options={'output': str(video)})
        job_path = self.work / 'job.json'
        legacy_job = json.loads(job_path.read_text(encoding='utf-8'))
        legacy_job['models'].pop('speech_script')
        job_path.write_text(json.dumps(legacy_job), encoding='utf-8')
        outline = json.loads((self.work / 'outline.json').read_text(encoding='utf-8'))
        legacy_slide_key = original_hash({'generation': legacy_job['fingerprint'], 'outline': outline})
        cache_path = self.work / 'cache.json'
        cache = json.loads(cache_path.read_text(encoding='utf-8'))
        cache.pop('outline_skill_signature', None)
        cache.pop('contents')
        cache['slides'] = {str(index): legacy_slide_key for index in (1, 2)}
        cache_path.write_text(json.dumps(cache), encoding='utf-8')
        for path in (self.work / 'contents').glob('*.json'):
            path.unlink()
        (self.work / 'contents').rmdir()
        first_page = self.work / 'slides' / '001.json'
        confirmed = json.loads(first_page.read_text(encoding='utf-8'))
        confirmed['title'] = '人工已确认的第一页标题'
        first_page.write_text(json.dumps(confirmed, ensure_ascii=False), encoding='utf-8')
        self.planner.return_value.generate_outline.side_effect = AssertionError('legacy outline must be reused')
        self.planner.return_value.generate_slide_content.side_effect = AssertionError('legacy confirmed content must be reused')
        self.planner.return_value.generate_notes.side_effect = lambda *args, **kwargs: '新版独立讲稿。' * 30
        self.calls.clear()
        result = run_workflow([self.source], self.output, **options, video_options={'output': str(video)})
        self.assertEqual(result['pptx'], first['pptx'])
        self.assertEqual(result['video'], str(video))
        self.assertEqual(self.calls, ['render', 'video'])
        migrated = json.loads((self.work / 'contents' / '001.json').read_text(encoding='utf-8'))
        self.assertEqual(migrated, {**{key: value for key, value in confirmed.items() if key != 'notes'},
                                    'title': '人工已确认的本页标题'})
        self.assertIn('新版独立讲稿', json.loads(first_page.read_text(encoding='utf-8'))['notes'])
        self.assertEqual(json.loads(job_path.read_text(encoding='utf-8'))['fingerprint'], legacy_job['fingerprint'])
        calls = self.planner.return_value.generate_notes.call_count
        run_workflow([self.source], self.output, **options, video_options={'output': str(video)})
        self.assertEqual(self.planner.return_value.generate_notes.call_count, calls)

    def test_fixed_speech_model_change_refreshes_only_notes(self):
        speech_model = ['speech-first']
        def inherited(root, *, user_id=None, role=None):
            return {'provider': 'openai', 'model': speech_model[0] if role == 'speech_script' else role + '-model'}
        options = {**self.options, 'notes_words': 300, 'use_landppt': True,
                   'llm_overrides': {'base_url': 'https://example.invalid/v1'}}
        with patch('authoring.workflow.load_landppt_config', side_effect=inherited):
            run_workflow([self.source], self.output, **options)
            self.planner.return_value.generate_outline.side_effect = AssertionError('only speech changed')
            self.planner.return_value.generate_slide_content.side_effect = AssertionError('only speech changed')
            speech_model[0] = 'speech-second'
            result = run_workflow([self.source], self.output, **options)
            self.assertEqual(result['pptx'], str(self.output))
            self.assertEqual(self.planner.return_value.generate_notes.call_count, 4)
            run_workflow([self.source], self.output, **options)
            self.assertEqual(self.planner.return_value.generate_notes.call_count, 4)

    def test_automatic_page_count_reports_actual_and_reuses_own_cache(self):
        messages = []
        def automatic_outline(sources, **kwargs):
            self.assertIsNone(kwargs['slide_count'])
            return self.make_outline(sources, **{**kwargs, 'slide_count': 3})
        self.planner.return_value.generate_outline.side_effect = automatic_outline
        options = {**self.options, 'slide_count': None, 'progress': messages.append}
        result = run_workflow([self.source], self.output, **options)
        self.assertEqual(result['slide_count'], 3)
        self.assertEqual(self.slide_calls, 3)
        self.assertTrue(any('3 页' in message for message in messages))
        job = json.loads((self.work / 'job.json').read_text(encoding='utf-8'))
        self.assertIsNone(job['parameters']['slide_count'])
        self.planner.return_value.generate_outline.side_effect = AssertionError('cached automatic outline should be reused')
        self.planner.return_value.generate_slide_content.side_effect = AssertionError('cached automatic pages should be reused')
        self.planner.return_value.generate_notes.side_effect = AssertionError('cached automatic Notes should be reused')
        repeated = run_workflow([self.source], self.output, **options)
        self.assertEqual(repeated['slide_count'], 3)
        self.assertEqual(self.outline_calls, 1)

    def test_auto_and_fixed_count_have_distinct_generation_caches(self):
        run_workflow([self.source], self.output, **self.options)
        first = json.loads((self.work / 'job.json').read_text(encoding='utf-8'))['fingerprint']
        self.planner.return_value.generate_outline.side_effect = lambda sources, **kwargs: self.make_outline(sources, slide_count=2)
        result = run_workflow([self.source], self.output, **{**self.options, 'slide_count': None})
        second = json.loads((self.work / 'job.json').read_text(encoding='utf-8'))['fingerprint']
        self.assertEqual(result['slide_count'], 2)
        self.assertNotEqual(first, second)
        self.assertEqual(self.outline_calls, 2)

    def test_imported_outline_keeps_actual_count_in_automatic_mode(self):
        run_workflow([self.source], self.output, **self.options)
        self.planner.return_value.generate_outline.side_effect = AssertionError('imported outline must not be regenerated')
        result = run_workflow([self.source], self.output, **{**self.options, 'slide_count': None},
                              outline_file=self.work / 'outline.json')
        self.assertEqual(result['slide_count'], 2)
        self.assertEqual(self.outline_calls, 1)

    def configure_adaptive_notes(self):
        def content(outline, slide, sources, **kwargs):
            item = self.make_slide(outline, slide, sources, **kwargs)
            item.pop('notes')
            return item
        self.planner.return_value.generate_slide_content.side_effect = content
        self.planner.return_value.generate_notes.side_effect = lambda outline, slide, sources, **kwargs: f"第{slide['index']}页简短讲解。"

    def test_adaptive_notes_accept_short_pages_and_cache_separately(self):
        self.configure_adaptive_notes()
        result = run_workflow([self.source], self.output, **{**self.options, 'notes_words': None})
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(self.planner.return_value.generate_slide.call_count, 0)
        self.assertEqual(self.planner.return_value.generate_slide_content.call_count, 2)
        self.assertEqual(self.planner.return_value.generate_notes.call_count, 2)
        job = json.loads((self.work / 'job.json').read_text(encoding='utf-8'))
        self.assertIsNone(job['parameters']['notes_words'])
        self.assertIn('speech_script', job['models'])
        run_workflow([self.source], self.output, **{**self.options, 'notes_words': None})
        self.assertEqual(self.planner.return_value.generate_slide_content.call_count, 2)
        self.assertEqual(self.planner.return_value.generate_notes.call_count, 2)

    def test_adaptive_notes_failure_resumes_without_regenerating_content(self):
        self.configure_adaptive_notes()
        self.output.write_bytes(b'previous-complete-presentation')
        self.planner.return_value.generate_notes.side_effect = ['第一页讲解。', RuntimeError('speech unavailable')]
        options = {**self.options, 'notes_words': None}
        with self.assertRaisesRegex(RuntimeError, 'speech unavailable'):
            run_workflow([self.source], self.output, **options)
        self.assertTrue((self.work / 'contents' / '002.json').is_file())
        self.assertTrue((self.work / 'slides' / '001.json').is_file())
        self.assertEqual(self.output.read_bytes(), b'previous-complete-presentation')
        self.planner.return_value.generate_notes.side_effect = lambda *args, **kwargs: '恢复后第二页讲解。'
        run_workflow([self.source], self.output, **options)
        self.assertEqual(self.planner.return_value.generate_slide_content.call_count, 2)
        self.assertEqual(self.planner.return_value.generate_notes.call_count, 3)

    def test_adaptive_notes_cache_depends_on_previous_script_and_actual_neighbors(self):
        self.configure_adaptive_notes()
        options = {**self.options, 'notes_words': None}
        run_workflow([self.source], self.output, **options)
        first_path = self.work / 'slides' / '001.json'
        first_slide = json.loads(first_path.read_text(encoding='utf-8'))
        first_slide['notes'] = '这是人工调整后的第一页面讲稿。'
        first_path.write_text(json.dumps(first_slide, ensure_ascii=False), encoding='utf-8')
        run_workflow([self.source], self.output, **options)
        self.assertEqual(self.planner.return_value.generate_notes.call_count, 3)
        self.assertEqual(self.planner.return_value.generate_notes.call_args.kwargs['previous_notes'], '这是人工调整后的本页面讲稿。')
        second_path = self.work / 'contents' / '002.json'
        second_content = json.loads(second_path.read_text(encoding='utf-8'))
        second_content['title'] = '第二页实际内容已修改'
        second_path.write_text(json.dumps(second_content, ensure_ascii=False), encoding='utf-8')
        run_workflow([self.source], self.output, **options)
        self.assertEqual(self.planner.return_value.generate_notes.call_count, 5)
        self.assertEqual(self.planner.return_value.generate_notes.call_args_list[-2].kwargs['next_slide']['title'], '本页实际内容已修改')
        self.assertEqual(self.planner.return_value.generate_slide_content.call_count, 2)

    def test_fixed_and_adaptive_notes_do_not_share_generation_cache(self):
        run_workflow([self.source], self.output, **self.options)
        fixed_key = json.loads((self.work / 'job.json').read_text(encoding='utf-8'))['fingerprint']
        self.configure_adaptive_notes()
        run_workflow([self.source], self.output, **{**self.options, 'notes_words': None})
        adaptive_key = json.loads((self.work / 'job.json').read_text(encoding='utf-8'))['fingerprint']
        self.assertNotEqual(fixed_key, adaptive_key)
        self.assertEqual(self.planner.return_value.generate_slide_content.call_count, 4)
        self.assertEqual(self.planner.return_value.generate_notes.call_count, 4)

    def test_adaptive_speech_uses_role_config_and_explicit_override(self):
        self.configure_adaptive_notes()
        def inherited(root, *, user_id=None, role=None):
            return {'provider': 'openai', 'model': role + '-model', 'api_key': 'private-role-key'}
        options = {**self.options, 'notes_words': None, 'use_landppt': True,
                   'llm_overrides': {'model': 'explicit-model'}}
        with patch('authoring.workflow.load_landppt_config', side_effect=inherited) as loader:
            run_workflow([self.source], self.output, **options)
        self.assertEqual([call.kwargs['role'] for call in loader.call_args_list], ['outline', 'slide_generation', 'speech_script'])
        job = json.loads((self.work / 'job.json').read_text(encoding='utf-8'))
        self.assertEqual(job['models']['speech_script']['model'], 'explicit-model')
        calls = self.planner.return_value.generate_notes.call_args_list
        self.assertEqual(calls[0].kwargs['next_slide']['index'], 2)
        self.assertEqual(calls[1].kwargs['previous_slide']['index'], 1)
        self.assertEqual(calls[1].kwargs['previous_notes'], '本页简短讲解。')

    def test_second_run_uses_cached_model_artifacts_without_calling_service(self):
        run_workflow([self.source], self.output, **self.options)
        self.planner.return_value.generate_outline.side_effect = AssertionError('must not call model')
        self.planner.return_value.generate_slide_content.side_effect = AssertionError('must not call model')
        self.planner.return_value.generate_notes.side_effect = AssertionError('must not call model')
        result = run_workflow([self.source], self.output, **self.options)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(self.outline_calls, 1)
        self.assertEqual(self.slide_calls, 2)

    def test_partial_failure_keeps_successful_pages_and_resumes(self):
        self.fail_slide = 2
        with self.assertRaisesRegex(RuntimeError, 'service unavailable'):
            run_workflow([self.source], self.output, **self.options)
        self.assertTrue((self.work / 'contents' / '001.json').exists())
        self.assertFalse((self.work / 'slides' / '001.json').exists())
        self.assertFalse(self.output.exists())
        self.assertEqual(json.loads((self.work / 'result.json').read_text())['status'], 'failed')
        self.fail_slide = None
        self.calls.clear()
        run_workflow([self.source], self.output, **self.options)
        self.assertEqual(self.calls, ['slide2', 'notes1', 'notes2', 'render'])

    def test_changed_source_and_force_invalidate_generation_cache(self):
        run_workflow([self.source], self.output, **self.options)
        self.source.write_text('新增资料，检查复位后输出清零。', encoding='utf-8')
        run_workflow([self.source], self.output, **self.options)
        self.assertEqual(self.outline_calls, 2)
        run_workflow([self.source], self.output, force=True, **self.options)
        self.assertEqual(self.outline_calls, 3)

    def test_imported_outline_validates_refs_and_edits_invalidate_pages(self):
        run_workflow([self.source], self.output, **self.options)
        path = self.work / 'outline.json'
        outline = json.loads(path.read_text(encoding='utf-8'))
        outline['slides'][0]['title'] = '用户修改的标题'
        path.write_text(json.dumps(outline, ensure_ascii=False), encoding='utf-8')
        run_workflow([self.source], self.output, outline_file=path, **self.options)
        self.assertEqual(self.outline_calls, 1)
        self.assertEqual(self.slide_calls, 4)
        outline['slides'][0]['source_refs'] = ['nonexistent']
        path.write_text(json.dumps(outline, ensure_ascii=False), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'source_refs'):
            run_workflow([self.source], self.output, outline_file=path, **self.options)

    def test_source_and_work_directory_protection_before_model(self):
        path = self.root / 'input.pptx'
        path.write_bytes(b'original')
        with self.assertRaisesRegex(ValueError, '覆盖|资料'):
            run_workflow([path], path, **self.options)
        self.assertEqual(path.read_bytes(), b'original')
        with self.assertRaisesRegex(ValueError, '工作目录|资料'):
            run_workflow([self.source], self.output, **{**self.options, 'work_dir': self.root})
        self.assertFalse(self.planner.called)

    def test_avatar_missing_reference_and_positional_injection_fail_early(self):
        for options in [{}, {'video': 'other.mp4'}, {'--driver': 'static'}]:
            with self.assertRaises(ValueError):
                run_workflow([self.source], self.output, **{**self.options, 'stage': 'avatar'}, avatar_options=options)
        self.assertFalse(self.planner.called)

    def test_output_hardlink_and_video_reference_overwrite_are_rejected(self):
        alias = self.root / 'alias.pptx'
        try:
            alias.hardlink_to(self.source)
        except OSError:
            self.skipTest('filesystem does not support hard links')
        with self.assertRaisesRegex(ValueError, '覆盖'):
            run_workflow([self.source], alias, **self.options)
        reference = self.output.with_suffix('.mp4')
        reference.write_bytes(b'reference video')
        with self.assertRaisesRegex(ValueError, '覆盖'):
            run_workflow([self.source], self.output, **{**self.options, 'stage': 'avatar'},
                         avatar_options={'driver': 'static', 'ref': str(reference)})
        self.assertEqual(reference.read_bytes(), b'reference video')
        self.assertFalse(self.planner.called)

    def test_changing_only_secret_does_not_invalidate_cached_content(self):
        run_workflow([self.source], self.output, **self.options)
        overrides = {**self.options['llm_overrides'], 'api_key': 'rotated-secret'}
        run_workflow([self.source], self.output, **{**self.options, 'llm_overrides': overrides})
        self.assertEqual(self.outline_calls, 1)
        self.assertEqual(self.slide_calls, 2)

    def test_error_report_redacts_credentials(self):
        self.planner.return_value.generate_slide_content.side_effect = RuntimeError('error secret_test_123')
        with self.assertRaises(RuntimeError) as caught:
            run_workflow([self.source], self.output, **self.options)
        text = (self.work / 'result.json').read_text(encoding='utf-8')
        self.assertNotIn('secret_test_123', text)
        self.assertIn('[redacted]', text)
        self.assertNotIn('secret_test_123', str(caught.exception))
        self.assertEqual(str(caught.exception), 'error [redacted]')

    def test_cli_failure_does_not_echo_inherited_key_in_error(self):
        self.planner.return_value.generate_slide_content.side_effect = RuntimeError('service error secret_test_123')
        script = Path(__file__).resolve().parent.parent / 'materials2video.py'
        argv = [str(script), str(self.source), '--output', str(self.output), '--template', 'clean',
                '--ppt-master-root', '', '--build', str(self.work), '--stage', 'ppt', '--slides', '2',
                '--no-landppt', '--provider', 'openai', '--model', 'test-model',
                '--base-url', 'https://example.invalid/v1', '--api-key-env', 'WORKFLOW_TEST_SECRET']
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch('sys.argv', argv), patch.dict('os.environ', {'WORKFLOW_TEST_SECRET': 'secret_test_123'}), \
                redirect_stdout(stdout), redirect_stderr(stderr), self.assertRaises(SystemExit) as caught:
            runpy.run_path(str(script), run_name='__main__')
        self.assertEqual(caught.exception.code, 1)
        self.assertNotIn('secret_test_123', stdout.getvalue() + stderr.getvalue())
        self.assertIn('service error [redacted]', stderr.getvalue())

    def test_downstream_failure_keeps_ppt_and_records_failure(self):
        self.video.side_effect = RuntimeError('encoder failed')
        with self.assertRaisesRegex(RuntimeError, 'encoder failed'):
            run_workflow([self.source], self.output, **{**self.options, 'stage': 'video'})
        self.assertTrue(self.output.exists())
        self.assertEqual(json.loads((self.work / 'result.json').read_text())['status'], 'failed')

    def test_avatar_failure_keeps_video_and_persists_diagnostic_log_path(self):
        reference = self.root / 'portrait.jpg'
        reference.write_bytes(b'fixture')
        def failure(argv, log_path, **kwargs):
            Path(log_path).write_text('worker stderr failure', encoding='utf-8')
            raise RuntimeError('worker stderr failure; log: ' + str(log_path))
        self.avatar.side_effect = failure
        with self.assertRaisesRegex(RuntimeError, 'worker stderr failure'):
            run_workflow([self.source], self.output, **{**self.options, 'stage': 'avatar'},
                         avatar_options={'ref': str(reference)})
        result = json.loads((self.work / 'result.json').read_text(encoding='utf-8'))
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(Path(result['avatar_log']), self.work / 'avatar.log')
        self.assertTrue(Path(result['video']).is_file())
        self.assertTrue(self.output.is_file())


class AvatarProcessTests(unittest.TestCase):
    def test_process_launch_failure_also_includes_log_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / 'avatar.log'
            with self.assertRaises(RuntimeError) as caught:
                workflow._run_avatar_process([str(Path(tmp) / 'missing-interpreter.exe')], log_path, progress=None)
            self.assertIn(str(log_path), str(caught.exception))
            self.assertTrue(log_path.read_text(encoding='utf-8').strip())

    def test_avatar_argv_uses_console_python_when_launched_by_pythonw(self):
        windowed = Path(sys.executable).with_name('pythonw.exe')
        if not windowed.is_file():
            self.skipTest('Windows pythonw unavailable')
        with patch('sys.executable', str(windowed)):
            argv = workflow._avatar_argv(Path('成片 甲.mp4'), Path('资料 甲'), {'driver': 'static'})
        self.assertEqual(Path(argv[0]).name.lower(), 'python.exe')
        self.assertEqual(argv[1], '-u')

    def test_real_child_progress_streams_before_exit_and_error_log_is_redacted(self):
        with tempfile.TemporaryDirectory(prefix='数字人 日志 ') as tmp:
            log_path = Path(tmp) / 'avatar.log'
            ready = Path(tmp) / 'seen.txt'
            child = ("import sys,time;from pathlib import Path;"
                     "print('中文进度 ready',flush=True);"
                     f"marker=Path({str(ready)!r});"
                     "\nfor _ in range(100):\n if marker.exists(): break\n time.sleep(.02)\n"
                     "assert marker.exists(), 'parent did not stream progress';"
                     "print('实际错误: secret-fixture 模型加载失败',file=sys.stderr,flush=True);sys.exit(7)")
            seen = []
            def emit(line):
                seen.append(line)
                if 'ready' in line:
                    ready.write_text('seen', encoding='utf-8')
            with self.assertRaises(RuntimeError) as caught:
                workflow._run_avatar_process([sys.executable, '-u', '-c', child], log_path,
                                             progress=emit, secrets=('secret-fixture',))
            self.assertIn('退出码 7', str(caught.exception))
            self.assertIn('模型加载失败', str(caught.exception))
            self.assertIn(str(log_path), str(caught.exception))
            combined = log_path.read_text(encoding='utf-8') + str(caught.exception) + str(seen)
            self.assertNotIn('secret-fixture', combined)
            self.assertIn('中文进度 ready', combined)
            self.assertIn('[redacted]', combined)

    def test_pythonw_gui_to_parent_avatar_worker_forwards_stderr_and_json(self):
        windowed = Path(sys.executable).with_name('pythonw.exe')
        if os.name != 'nt' or not windowed.is_file():
            self.skipTest('Windows pythonw unavailable')
        with tempfile.TemporaryDirectory(prefix='三层 日志 ') as tmp:
            directory = Path(tmp)
            child_log, gui_log = directory / 'avatar.log', directory / 'gui.log'
            console = str(Path(sys.executable).with_name('python.exe'))
            worker = "import sys,json;print('worker实际stderr写入成功',file=sys.stderr,flush=True);print(json.dumps({'ok':True}),flush=True)"
            avatar = ("import sys,subprocess,json;"
                f"p=subprocess.Popen([{console!r},'-u','-c',{worker!r}],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=None,text=True,encoding='utf-8');"
                "out,_=p.communicate('{}\\n');assert p.returncode==0;assert json.loads(out)['ok'];print('avatar JSON成功',flush=True)")
            parent = ("from pathlib import Path;from authoring.workflow import _run_avatar_process;"
                f"_run_avatar_process([{console!r},'-u','-c',{avatar!r}],Path({str(child_log)!r}),progress=lambda line:print(line,flush=True))")
            gui = ("import subprocess;from pathlib import Path;"
                f"p=subprocess.run([{console!r},'-u','-c',{parent!r}],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding='utf-8',creationflags=subprocess.CREATE_NO_WINDOW);"
                f"Path({str(gui_log)!r}).write_text(p.stdout,encoding='utf-8');raise SystemExit(p.returncode)")
            result = subprocess.run([str(windowed), '-c', gui], cwd=Path(__file__).resolve().parent.parent,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding='utf-8', creationflags=subprocess.CREATE_NO_WINDOW, timeout=20)
            captured = gui_log.read_text(encoding='utf-8') if gui_log.exists() else result.stdout
            self.assertEqual(result.returncode, 0, captured)
            for text in ('worker实际stderr写入成功', 'avatar JSON成功'):
                self.assertIn(text, captured)
                self.assertIn(text, child_log.read_text(encoding='utf-8'))

    def test_progress_callback_failure_terminates_real_child(self):
        processes = []
        original = subprocess.Popen
        def create(*args, **kwargs):
            process = original(*args, **kwargs)
            processes.append(process)
            return process
        def fail(line):
            raise RuntimeError('progress cancelled')
        with tempfile.TemporaryDirectory() as tmp, patch('authoring.workflow.subprocess.Popen', side_effect=create):
            with self.assertRaisesRegex(RuntimeError, 'progress cancelled'):
                workflow._run_avatar_process([sys.executable, '-u', '-c',
                    "import time;print('running',flush=True);time.sleep(60)"], Path(tmp) / 'avatar.log', progress=fail)
        self.assertIsNotNone(processes[0].poll())


if __name__ == '__main__':
    unittest.main()
