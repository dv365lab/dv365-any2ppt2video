"""Outline pipeline changes invalidate plans without losing resumable progress."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import authoring.workflow as workflow


class OutlineWorkflowResumeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / 'source.md'
        self.source.write_text('# 复位检查\n保持两个时钟周期，再检查空闲状态。', encoding='utf-8')
        self.work = self.root / 'work'
        self.output = self.root / 'course.pptx'
        self.options = dict(
            template='clean', master_root=None, use_landppt=False,
            llm_overrides={'provider': 'openai', 'model': 'test-model',
                           'base_url': 'https://example.invalid/v1', 'api_key': 'test-key'},
            slide_count=2, stage='outline', work_dir=self.work, progress=lambda _: None,
        )
        planner = patch('authoring.workflow.Planner')
        self.addCleanup(planner.stop)
        self.planner = planner.start().return_value
        self.planner.generate_outline.side_effect = self.make_outline
        signatures = patch('authoring.workflow.skill_signature', side_effect=lambda stage: 'fixture-' + stage)
        self.addCleanup(signatures.stop)
        signatures.start()

    @staticmethod
    def make_outline(sources, **kwargs):
        return {'title': '复位课程', 'slides': [
            {'index': index, 'title': f'复位检查 {index}', 'content_points': ['检查空闲状态'],
             'layout': 'content', 'slide_type': 'content', 'source_refs': [sources[0]['id']]}
            for index in range(1, kwargs['slide_count'] + 1)
        ]}

    def run_outline(self, **options):
        return workflow.run_workflow([self.source], self.output, **{**self.options, **options})

    def read_json(self, name):
        return json.loads((self.work / name).read_text(encoding='utf-8'))

    def test_missing_pipeline_version_regenerates_legacy_outline_then_reuses_it(self):
        with patch('authoring.workflow.OUTLINE_PROMPT_VERSION', 'pipeline-v1', create=True):
            first = self.run_outline()
            fingerprint = self.read_json('job.json')['fingerprint']
            cache = self.read_json('cache.json')
            cache.pop('outline_pipeline_version', None)
            (self.work / 'cache.json').write_text(json.dumps(cache), encoding='utf-8')

            second = self.run_outline()
            self.assertEqual(self.planner.generate_outline.call_count, 2)
            self.assertEqual(self.read_json('cache.json')['outline_pipeline_version'], 'pipeline-v1')
            self.assertEqual(self.read_json('job.json')['fingerprint'], fingerprint)
            self.assertEqual(second['output'], first['output'])

            self.run_outline()
            self.assertEqual(self.planner.generate_outline.call_count, 2)

    def test_pipeline_version_change_refreshes_outline_without_changing_task_ownership(self):
        with patch('authoring.workflow.OUTLINE_PROMPT_VERSION', 'pipeline-v1', create=True):
            first = self.run_outline()
        fingerprint = self.read_json('job.json')['fingerprint']

        with patch('authoring.workflow.OUTLINE_PROMPT_VERSION', 'pipeline-v2', create=True):
            second = self.run_outline()
            self.assertEqual(self.planner.generate_outline.call_count, 2)
            self.assertEqual(self.read_json('cache.json')['outline_pipeline_version'], 'pipeline-v2')
            self.assertEqual(self.read_json('job.json')['fingerprint'], fingerprint)
            self.assertEqual(second['output'], first['output'])
            self.run_outline()
            self.assertEqual(self.planner.generate_outline.call_count, 2)

    def test_checkpoint_is_saved_before_failure_and_passed_back_on_resume(self):
        state = {'stage': 'refine', 'current_index': 1, 'outline': {'title': '第一块结果'}}

        def interrupted(sources, **kwargs):
            self.assertEqual(kwargs.get('analysis_depth'), 'normal')
            self.assertIsNone(kwargs.get('checkpoint'))
            self.assertTrue(callable(kwargs.get('checkpoint_ready')), 'missing checkpoint callback')
            kwargs['checkpoint_ready'](state)
            raise RuntimeError('interrupted after first chunk')

        self.planner.generate_outline.side_effect = interrupted
        with patch('authoring.workflow.OUTLINE_PROMPT_VERSION', 'pipeline-v1', create=True):
            with self.assertRaisesRegex(RuntimeError, 'interrupted after first chunk'):
                self.run_outline()
            fingerprint = self.read_json('job.json')['fingerprint']
            expected_key = workflow._hash({'generation': fingerprint, 'skill': 'fixture-outline',
                                           'pipeline': 'pipeline-v1', 'analysis_depth': 'normal'})
            self.assertEqual(self.read_json('outline_progress.json'), {'key': expected_key, 'state': state})
            self.assertEqual(self.read_json('result.json')['status'], 'failed')
            self.assertFalse((self.work / 'outline.json').exists())

            def resumed(sources, **kwargs):
                self.assertEqual(kwargs['checkpoint'], state)
                return self.make_outline(sources, **kwargs)

            self.planner.generate_outline.side_effect = resumed
            result = self.run_outline()
            self.assertEqual(result['status'], 'complete')
            self.assertEqual(self.planner.generate_outline.call_count, 2)

    def test_checkpoint_with_wrong_key_is_ignored(self):
        self.work.mkdir()
        (self.work / 'outline_progress.json').write_text(
            json.dumps({'key': 'another-task', 'state': {'current_index': 8}}), encoding='utf-8')
        self.run_outline()
        kwargs = self.planner.generate_outline.call_args.kwargs
        self.assertIn('checkpoint', kwargs)
        self.assertIsNone(kwargs['checkpoint'])

    def test_force_ignores_matching_checkpoint(self):
        state = {'current_index': 1, 'outline': {'title': '旧进度'}}

        def interrupted(sources, **kwargs):
            self.assertTrue(callable(kwargs.get('checkpoint_ready')), 'missing checkpoint callback')
            kwargs['checkpoint_ready'](state)
            raise RuntimeError('interrupted')

        self.planner.generate_outline.side_effect = interrupted
        with patch('authoring.workflow.OUTLINE_PROMPT_VERSION', 'pipeline-v1', create=True):
            with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                self.run_outline()
            self.planner.generate_outline.side_effect = self.make_outline
            self.run_outline(force=True)
            kwargs = self.planner.generate_outline.call_args.kwargs
            self.assertIn('checkpoint', kwargs)
            self.assertIsNone(kwargs['checkpoint'])

    def test_analysis_depth_reaches_planner_and_default_does_not_change_ownership(self):
        original_hash = workflow._hash

        def legacy_hash(value):
            if isinstance(value, dict) and value.get('schema') == 2 and 'models' in value:
                value = {**value, 'parameters': {key: item for key, item in value['parameters'].items()
                                               if key != 'analysis_depth'}}
            return original_hash(value)

        with patch('authoring.workflow._hash', side_effect=legacy_hash):
            self.run_outline()
        fingerprint = self.read_json('job.json')['fingerprint']
        self.assertEqual(self.planner.generate_outline.call_args.kwargs.get('analysis_depth'), 'normal')
        self.run_outline(analysis_depth='normal', force=True)
        self.assertEqual(self.read_json('job.json')['fingerprint'], fingerprint)
        self.run_outline(analysis_depth='deep')
        self.assertEqual(self.planner.generate_outline.call_args.kwargs['analysis_depth'], 'deep')
        self.assertEqual(self.read_json('job.json')['parameters']['analysis_depth'], 'deep')


if __name__ == '__main__':
    unittest.main()
