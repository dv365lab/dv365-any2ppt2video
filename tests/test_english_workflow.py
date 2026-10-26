"""English-only authoring owns separate progress and revalidates cached prose."""
import json
import hashlib
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from authoring.figure_reading import assign_figure_pages
from authoring.sources import SourceChunk
from authoring.workflow import run_workflow
from tests import test_authoring_workflow as _fixtures


class EnglishWorkflowTests(unittest.TestCase):
    enter_patch = _fixtures.WorkflowTests.enter_patch
    make_outline = _fixtures.WorkflowTests.make_outline
    make_slide = _fixtures.WorkflowTests.make_slide
    make_content = _fixtures.WorkflowTests.make_content
    make_notes = _fixtures.WorkflowTests.make_notes
    render_deck = _fixtures.WorkflowTests.render_deck
    run_video = _fixtures.WorkflowTests.run_video
    run_avatar = _fixtures.WorkflowTests.run_avatar

    def setUp(self):
        _fixtures.WorkflowTests.setUp(self)
        self.enter_patch('authoring.english_language.EnglishLanguageAuditor')
        self.options['notes_words'] = None

    def english_outline(self, sources, **kwargs):
        result = self.make_outline(sources, **kwargs)
        result['title'] = 'Reset Course'
        for unit in result['learning_units']:
            unit.update(title='Reset checks', objective='Understand the idle state',
                        facts=['Hold reset for two clock cycles', 'Check the idle state'])
        for page in result['slides']:
            page.update(title=f'Reset {page["index"]}', content_points=['Check the idle state'])
        return result

    def english_content(self, outline, page, sources, **kwargs):
        result = self.make_content(outline, page, sources, **kwargs)
        result['bullets'] = ['Hold reset for two cycles', 'Check the idle state']
        return result

    def english_notes(self, outline, page, sources, **kwargs):
        self.calls.append(f'notes{page["index"]}')
        # A deterministic fixture for the detailed-English word-count contract.
        return ('Hold reset for two clock cycles, then confirm that the controller is idle. ' * 30).strip()

    def configure_english(self):
        self.planner.return_value.generate_outline.side_effect = self.english_outline
        self.planner.return_value.generate_slide_content.side_effect = self.english_content
        self.planner.return_value.generate_notes.side_effect = self.english_notes

    def test_strict_mode_forces_english_and_passes_contract_to_planners_and_renderer(self):
        self.configure_english()
        result = run_workflow([self.source], self.output, **self.options,
                              english_only=True, language='zh-CN')
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(Path(result['work_dir']), self.work / 'english')
        job = json.loads((self.work / 'english/job.json').read_text(encoding='utf-8'))
        self.assertTrue(job['parameters']['english_only'])
        self.assertEqual(job['parameters']['language'], 'en-US')
        self.assertTrue(all(call.kwargs.get('english_only') is True for call in self.planner.call_args_list))
        for method in (self.planner.return_value.generate_outline,
                       self.planner.return_value.generate_slide_content,
                       self.planner.return_value.generate_notes):
            self.assertTrue(all(call.kwargs['language'] == 'en-US' for call in method.call_args_list))
        self.assertTrue(self.render.call_args.kwargs['english_only'])
        self.assertTrue(self.render.call_args.kwargs['preserve_template_branding'])
        self.video.assert_not_called()
        self.avatar.assert_not_called()

    def test_original_mode_and_explicit_false_reuse_original_cache_identity(self):
        first = run_workflow([self.source], self.output, **self.options)
        original = json.loads((self.work / 'job.json').read_text(encoding='utf-8'))
        calls = len(self.planner.call_args_list)
        second = run_workflow([self.source], self.output, **self.options, english_only=False)
        current = json.loads((self.work / 'job.json').read_text(encoding='utf-8'))
        self.assertNotIn('english_only', original['parameters'])
        self.assertNotIn('english_only', current['parameters'])
        self.assertEqual(current['fingerprint'], original['fingerprint'])
        self.assertEqual(second['pptx'], first['pptx'])
        self.assertEqual(Path(second['work_dir']), self.work)
        self.assertEqual(len(self.planner.call_args_list), calls)
        self.assertTrue(all('english_only' not in call.kwargs for call in self.planner.call_args_list))
        self.assertNotIn('english_only', self.render.call_args.kwargs)

    def test_switching_mode_preserves_existing_job_cache_and_completed_output(self):
        original = run_workflow([self.source], self.output, **self.options)
        snapshot = {path: path.read_bytes() for path in self.work.rglob('*') if path.is_file()}
        original_pptx = Path(original['pptx']).read_bytes()
        self.configure_english()
        english = run_workflow([self.source], self.output, **self.options, english_only=True)
        self.assertNotEqual(english['pptx'], original['pptx'])
        self.assertEqual(Path(original['pptx']).read_bytes(), original_pptx)
        for path, content in snapshot.items():
            self.assertEqual(path.read_bytes(), content, str(path))
        calls = len(self.planner.call_args_list)
        resumed = run_workflow([self.source], self.output, **self.options)
        self.assertEqual(resumed['pptx'], original['pptx'])
        self.assertEqual(len(self.planner.call_args_list), calls)

    def test_default_work_directory_adds_english_suffix_to_the_existing_task_name(self):
        options = {**self.options, 'work_dir': None, 'output_dir': self.root / 'output'}
        original = run_workflow([self.source], None, **options)
        self.configure_english()
        english = run_workflow([self.source], None, **options, english_only=True)
        original_work, english_work = Path(original['work_dir']), Path(english['work_dir'])
        self.assertEqual(english_work.parent, original_work.parent)
        self.assertEqual(english_work.name, original_work.name + '-en')

    def test_english_mode_rejects_other_stages_before_model_calls(self):
        for stage in ('outline', 'video', 'avatar'):
            with self.subTest(stage=stage), self.assertRaises(ValueError):
                run_workflow([self.source], self.output,
                             **{**self.options, 'stage': stage}, english_only=True)
        self.planner.assert_not_called()

    def test_cached_chinese_content_is_regenerated_in_english_mode(self):
        self.configure_english()
        result = run_workflow([self.source], self.output, **self.options, english_only=True)
        path = Path(result['work_dir']) / 'contents/001.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        data['title'] = '中文缓存标题'
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        before = self.planner.return_value.generate_slide_content.call_count
        run_workflow([self.source], self.output, **self.options, english_only=True)
        self.assertEqual(self.planner.return_value.generate_slide_content.call_count, before + 1)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['title'], 'Reset 1')

    def test_cached_chinese_notes_are_regenerated_in_english_mode(self):
        self.configure_english()
        result = run_workflow([self.source], self.output, **self.options, english_only=True)
        path = Path(result['work_dir']) / 'slides/001.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        data['notes'] = '复位保持两个周期后检查空闲状态。'
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        before = self.planner.return_value.generate_notes.call_count
        run_workflow([self.source], self.output, **self.options, english_only=True)
        self.assertEqual(self.planner.return_value.generate_notes.call_count, before + 1)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['notes'],
                         self.english_notes(None, {'index': 1}, []))

    def test_fitting_long_english_visual_caption_survives_generation_notes_and_cache(self):
        self.configure_english()
        caption = 'Five masters in six slots: M0 wins highest-priority slot; M1 holds two slots; one slot unassigned.'
        def content(outline, page, sources, **kwargs):
            result = self.english_content(outline, page, sources, **kwargs)
            result.update(bullets=[], visual={'kind': 'architecture', 'title': 'Reset path',
                'caption': caption, 'source_refs': page['source_refs'],
                'nodes': [{'id': 'm', 'label': 'Master'}, {'id': 's', 'label': 'Slave'}],
                'edges': [{'from': 'm', 'to': 's', 'label': 'Request'}]})
            return result
        self.planner.return_value.generate_slide_content.side_effect = content
        result = run_workflow([self.source], self.output, **self.options, english_only=True)
        path = Path(result['work_dir']) / 'slides/001.json'
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['visual']['caption'], caption)
        content_calls = self.planner.return_value.generate_slide_content.call_count
        notes_calls = self.planner.return_value.generate_notes.call_count
        run_workflow([self.source], self.output, **self.options, english_only=True)
        self.assertEqual(self.planner.return_value.generate_slide_content.call_count, content_calls)
        self.assertEqual(self.planner.return_value.generate_notes.call_count, notes_calls)

    def source_figure(self):
        path = self.root / 'figure.png'
        image = Image.new('RGB', (400, 180), 'white')
        drawing = ImageDraw.Draw(image)
        drawing.rectangle((15, 50, 160, 140), outline='blue', width=3)
        drawing.rectangle((240, 50, 385, 140), outline='green', width=3)
        drawing.line((160, 95, 240, 95), fill='black', width=3)
        drawing.text((20, 60), '复位 / Reset', fill='black')
        drawing.text((245, 60), '空闲 / Idle', fill='black')
        image.save(path)
        return {'id': 'figure1', 'path': str(path),
                  'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                  'width': 400, 'height': 180, 'mime_type': 'image/png', 'caption': '中文原图',
                  'source_refs': ['figure-source'],
                  'figure': {'chunk_id': 'figure-source', 'title': '中文原图', 'complete': True,
                             'page': 1, 'index': 1,
                             'transcription': 'Value 0x10 at row 2', 'checks': 'Do not infer another value'}}

    def configure_source_figure(self, *, english=True):
        if english:
            self.configure_english()
        make_outline = self.english_outline if english else self.make_outline
        make_content = self.english_content if english else self.make_content
        def outline(sources, **kwargs):
            result = make_outline(sources, **kwargs)
            for page in result['slides']:
                page['source_refs'].append('figure-source')
            result['learning_units'][0]['source_refs'].append('figure-source')
            return result
        def content(outline, page, sources, **kwargs):
            result = make_content(outline, page, sources, **kwargs)
            if page.get('asset_id'):
                result['visual'] = {'kind': 'image', 'title': '',
                    'caption': 'Reset timing diagram' if english else '复位时序图',
                    'asset_id': page['asset_id'], 'source_refs': ['figure-source']}
            return result
        self.planner.return_value.generate_outline.side_effect = outline
        self.planner.return_value.generate_slide_content.side_effect = content

    def read_source_figure(self, documents, assets, client, **kwargs):
        documents[0].sections.append(SourceChunk(
            id='figure-source', locator='Figure 1', text='图中复位保持两个周期。', asset_ids=['figure1']))
        return assets

    def test_english_mode_reuses_complete_source_figure_on_explaining_pages(self):
        self.configure_source_figure()
        figure = self.source_figure()
        original_bytes = Path(figure['path']).read_bytes()
        with patch('authoring.workflow.collect_assets', return_value=[figure]), \
                patch('authoring.workflow.read_figures', side_effect=self.read_source_figure) as read, \
                patch('authoring.workflow.assign_figure_pages', wraps=assign_figure_pages) as assign:
            result = run_workflow([self.source], self.output, **self.options, english_only=True)
        read.assert_called_once()
        self.assertEqual(read.call_args.kwargs['language'], 'en-US')
        assign.assert_called_once()
        self.assertFalse(assign.call_args.kwargs['allow_insert'])
        self.assertTrue(all(call.kwargs['assets'] == [figure] for call in self.planner.call_args_list))
        pages = json.loads((Path(result['work_dir']) / 'slides.json').read_text(encoding='utf-8'))
        self.assertEqual(len(pages), 2)
        for page in pages:
            self.assertEqual(page['visual']['kind'], 'image')
            self.assertEqual(page['visual']['asset_id'], 'figure1')
            self.assertEqual(page['visual']['caption'], 'Reset timing diagram')
            self.assertIn('Hold reset', page['notes'])
        self.assertEqual(Path(figure['path']).read_bytes(), original_bytes)
        self.assertEqual(self.render.call_args.kwargs['assets']['figure1']['sha256'], figure['sha256'])
        sources = self.planner.return_value.generate_outline.call_args.args[0]
        figure_source = next(source for source in sources if source['id'] == 'figure-source')
        self.assertIn('两个周期', figure_source['text'])
        self.assertIn('Value 0x10 at row 2', figure_source['text'])
        self.assertIn('Do not infer another value', figure_source['text'])

    def test_chinese_mode_keeps_existing_original_figure_path_and_chinese_notes(self):
        self.configure_source_figure(english=False)
        figure = self.source_figure()
        with patch('authoring.workflow.collect_assets', return_value=[figure]), \
                patch('authoring.workflow.read_figures', side_effect=self.read_source_figure) as read, \
                patch('authoring.workflow.assign_figure_pages', wraps=assign_figure_pages) as assign:
            result = run_workflow([self.source], self.output, **self.options)
        self.assertEqual(read.call_args.kwargs['language'], '中文')
        assign.assert_called_once()
        self.assertNotIn('english_only', self.render.call_args.kwargs)
        pages = json.loads((Path(result['work_dir']) / 'slides.json').read_text(encoding='utf-8'))
        self.assertTrue(all(page['visual']['asset_id'] == 'figure1' for page in pages))
        self.assertTrue(all(page['visual']['caption'] == '复位时序图' for page in pages))
        self.assertTrue(all('我们首先拉高' in page['notes'] for page in pages))

    def test_english_policy_version_refreshes_english_only_and_preserves_old_pptx(self):
        chinese = run_workflow([self.source], self.output, **self.options)
        chinese_job = (self.work / 'job.json').read_bytes()
        chinese_cache = (self.work / 'cache.json').read_bytes()
        self.configure_english()
        with patch('authoring.workflow.ENGLISH_MODE_VERSION', 100):
            previous = run_workflow([self.source], self.output, **self.options, english_only=True)
        previous_pptx = Path(previous['pptx'])
        previous_bytes = previous_pptx.read_bytes()
        calls = self.planner.return_value.generate_slide_content.call_count
        with patch('authoring.workflow.ENGLISH_MODE_VERSION', 101):
            updated = run_workflow([self.source], self.output, **self.options, english_only=True)
        self.assertGreater(self.planner.return_value.generate_slide_content.call_count, calls)
        self.assertNotEqual(updated['pptx'], previous['pptx'])
        self.assertEqual(previous_pptx.read_bytes(), previous_bytes)
        self.assertEqual((self.work / 'job.json').read_bytes(), chinese_job)
        self.assertEqual((self.work / 'cache.json').read_bytes(), chinese_cache)
        resumed = run_workflow([self.source], self.output, **self.options)
        self.assertEqual(resumed['pptx'], chinese['pptx'])


if __name__ == '__main__':
    unittest.main()
