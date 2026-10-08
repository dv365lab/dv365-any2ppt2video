import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import ppt2video
from materials2video import build_parser as material_parser, workflow_options


class ModelIntegrationTests(unittest.TestCase):
    def test_json_output_control_reaches_both_model_entry_points(self):
        from desktop_gui import append_model_arguments, material_model_overrides
        for choice, expected, flag in [('开启', True, '--json-mode'), ('关闭', False, '--no-json-mode')]:
            with self.subTest(choice=choice):
                self.assertIs(material_model_overrides({'json_mode': choice})['json_mode'], expected)
                controls = []
                append_model_arguments(controls, {'json_mode': choice})
                self.assertIn(flag, controls)
                p = ppt2video.build_parser().parse_args(['source.pptx', *controls])
                m = material_parser().parse_args(['source.md', *controls])
                self.assertIs(p.json_mode, expected)
                self.assertIs(workflow_options(m)['llm_overrides']['json_mode'], expected)

    def test_ppt_build_cannot_overwrite_model_configuration(self):
        from pptx import Presentation
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'source.pptx'
            deck = Presentation()
            deck.slides.add_slide(deck.slide_layouts[6])
            deck.save(source)
            build = root / 'build'
            build.mkdir()
            config = build / 'result.json'
            config.write_text('{"keep":"profile"}', encoding='utf-8')
            with patch('authoring.settings.load_model_config', side_effect=AssertionError('must not call model')):
                with self.assertRaises(ValueError):
                    ppt2video.run_pipeline({'pptx': source, 'build': build, 'model_config': config,
                                             'notes_mode': 'enhance', 'dry_run': True})
            self.assertEqual(config.read_text(encoding='utf-8'), '{"keep":"profile"}')

    def test_json_job_model_config_is_relative_and_protected_from_result(self):
        from any2video_adapter import load_job, main
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / 'model.json'
            profile.write_text('{"keep":"configuration"}', encoding='utf-8')
            job = root / 'job.json'
            job.write_text(json.dumps({'pptx': 'source.pptx', 'options': {'model_config': 'model.json'}}), encoding='utf-8')
            self.assertEqual(load_job(job)['model_config'], str(profile))
            with patch('any2video_adapter.ppt2video.run_pipeline') as run:
                with self.assertRaises(ValueError):
                    main([str(job), '--result', str(profile)])
                run.assert_not_called()
            self.assertEqual(profile.read_text(encoding='utf-8'), '{"keep":"configuration"}')

    def test_material_result_cannot_overwrite_project_model_config(self):
        from materials2video import main
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / 'model.json'
            profile.write_text('{"keep":"configuration"}', encoding='utf-8')
            source = root / 'source.md'
            source.write_text('fixture', encoding='utf-8')
            with patch('authoring.workflow.run_workflow', side_effect=AssertionError('must fail before generation')) as run:
                with self.assertRaises(ValueError):
                    main([str(source), '--model-config', str(profile), '--result', str(profile)])
                run.assert_not_called()

    def test_both_clis_accept_same_project_model_controls(self):
        controls = ['--model-config', 'own-model.json', '--provider', 'openai', '--model', 'chosen',
                    '--base-url', 'https://example.invalid/v1', '--no-reasoning', '--max-tokens', '4096']
        p = ppt2video.build_parser().parse_args(['source.pptx', '--notes-mode', 'enhance',
                                               '--notes-words', 'auto', *controls])
        m = material_parser().parse_args(['source.md', *controls])
        self.assertEqual(p.model_config, m.model_config)
        self.assertEqual(p.model, m.model)
        self.assertEqual(p.notes_mode, 'enhance')
        self.assertIsNone(p.notes_words)
        self.assertFalse(p.reasoning)

    def test_materials_default_is_independent_of_reference_projects(self):
        options = workflow_options(material_parser().parse_args(['source.md']))
        self.assertFalse(options['use_landppt'])
        self.assertIsNone(options['master_root'])
        self.assertIn('model_config', options)
        text = material_parser().format_help()
        self.assertNotIn('LandPPT', text)
        self.assertNotIn('ppt-master', text)

    def test_pipeline_options_keep_legacy_notes_and_accept_model_types(self):
        self.assertEqual(ppt2video.pipeline_args().notes_mode, 'keep')
        args = ppt2video.pipeline_args({'notes_mode': 'enhance', 'notes_words': 200,
                                       'model_config': Path('own.json'), 'reasoning': False,
                                       'responses': True})
        self.assertEqual(args.notes_words, 200)
        self.assertFalse(args.reasoning)
        self.assertTrue(args.responses)


if __name__ == '__main__':
    unittest.main()
