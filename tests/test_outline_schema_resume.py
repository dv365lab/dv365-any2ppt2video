import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMError
from authoring.planning import Planner
from tests.test_outline_pipeline import STRUCTURE, outline


class OutlineSchemaResumeTests(unittest.TestCase):
    def setUp(self):
        self.client = LLMClient(LLMConfig(model='outline-resume', retries=0, repair_retries=0))
        self.sources = [{'id': f'doc:s{index:04}', 'text': f'第{index}块事实。' * 300}
                        for index in (1, 2, 3)]

    def test_third_chunk_accepts_english_plan_above_150_without_rewriting(self):
        point = ('The read acceptance capability describes the maximum number of active read transactions '
                 'that a slave interface can accept before the requested data has been returned in full.')
        self.assertGreater(len(point), 150)
        previous = outline(['doc:s0001', 'doc:s0002'])
        checkpoint = {'next_chunk': 2, 'structure': STRUCTURE, 'outline': previous,
                      'context': 'Existing facts', 'learning_units': None, 'units_chunk': -1}
        expected = outline(['doc:s0001', 'doc:s0002', 'doc:s0003'], point)
        before = copy.deepcopy(checkpoint)
        saved = []
        with patch.object(self.client, 'complete', return_value=json.dumps(expected)) as complete:
            result = Planner(self.client, visuals='off').generate_outline(self.sources, slide_count=1,
                language='en-US', checkpoint=checkpoint, checkpoint_ready=saved.append)
        self.assertEqual(result, expected)
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(saved[-1]['next_chunk'], 3)
        self.assertEqual(checkpoint, before)

    def test_schema_failure_saves_candidate_and_resumes_without_replaying_structure(self):
        bad = outline(['doc:s0001'], 'x' * 501)
        saved = []
        with tempfile.TemporaryDirectory() as temporary:
            planner = Planner(self.client, visuals='off', rejected_dir=temporary)
            with patch.object(self.client, 'complete', side_effect=[json.dumps(value) for value in
                    (STRUCTURE, bad, bad)]), self.assertRaises(LLMError):
                planner.generate_outline(self.sources[:1], slide_count=1, checkpoint_ready=saved.append)
            checkpoint = saved[-1]
            self.assertEqual(checkpoint['next_chunk'], 0)
            self.assertEqual(checkpoint['pending_chunk'], 0)
            self.assertEqual(checkpoint['pending_outline'], bad)
            rejected = [json.loads(path.read_text(encoding='utf-8')) for path in Path(temporary).glob('*.json')]
            self.assertTrue(rejected)
            self.assertTrue(all(item['candidate'] == bad for item in rejected))
            self.assertTrue(all(item['stage'] == 'outline_schema' for item in rejected))
            good = outline(['doc:s0001'], 'The slave accepts active read transactions.')
            with patch.object(self.client, 'complete', return_value=json.dumps(good)) as complete:
                result = planner.generate_outline(self.sources[:1], slide_count=1, checkpoint=checkpoint)
            self.assertEqual(result, good)
            self.assertEqual(complete.call_count, 1)
            self.assertIn('x' * 501, complete.call_args.args[1])


if __name__ == '__main__':
    unittest.main()
