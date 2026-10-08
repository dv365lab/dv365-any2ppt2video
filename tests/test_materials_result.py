import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from materials2video import main


class MaterialsResultTests(unittest.TestCase):
    def test_cli_publishes_actual_title_path_and_success_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'source.md'
            source.write_text('讲解资料', encoding='utf-8')
            deck = root / '大纲真实标题 (2).pptx'
            deck.write_bytes(b'fixture')
            target = root / 'result.json'
            actual = {'status': 'complete', 'stage': 'ppt', 'pptx': str(deck), 'title': '大纲真实标题'}
            console = io.StringIO()
            with patch('authoring.workflow.run_workflow', return_value=actual), redirect_stdout(console):
                main([str(source), '--template', 'clean', '--stage', 'ppt', '--result', str(target)])
            self.assertEqual(json.loads(target.read_text(encoding='utf-8')), actual)
            self.assertIn('任务成功结束', console.getvalue())
            self.assertIn(str(deck), console.getvalue())

    def test_result_cannot_replace_input_or_explicit_output_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'source.md'
            source.write_text('original', encoding='utf-8')
            with patch('authoring.workflow.run_workflow') as workflow:
                with self.assertRaises(ValueError):
                    main([str(source), '--template', 'clean', '--result', str(source)])
                workflow.assert_not_called()
            deck = root / 'previous.pptx'
            deck.write_bytes(b'previous original')
            alias = root / 'result.json'
            alias.hardlink_to(deck)
            with patch('authoring.workflow.run_workflow') as workflow:
                with self.assertRaises(ValueError):
                    main([str(source), '--template', 'clean', '--output', str(deck), '--result', str(alias)])
                workflow.assert_not_called()
            self.assertEqual(deck.read_bytes(), b'previous original')


if __name__ == '__main__':
    unittest.main()
