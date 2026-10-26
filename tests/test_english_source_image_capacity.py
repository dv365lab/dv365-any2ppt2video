import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from pptx import Presentation

from authoring.llm import LLMClient, LLMConfig, StructuredOutputError
from authoring.planning import Planner, validate_slide_content
from authoring.render import render_deck, validate_page_layout
from authoring.templates import inspect_template


class EnglishSourceImageCapacityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        path = self.root / 'diagram.png'
        Image.new('RGB', (1838, 458), 'white').save(path)
        self.blob = path.read_bytes()
        self.assets = {'figure1': {'id': 'figure1', 'path': str(path), 'source_refs': ['source1'],
                                   'sha256': hashlib.sha256(self.blob).hexdigest()}}
        deck = Presentation()
        exemplar = deck.slides.add_slide(deck.slide_layouts[1])
        exemplar.shapes.title.text = 'Example title'
        exemplar.placeholders[1].text = 'Example body'
        self.template = self.root / 'template.pptx'
        deck.save(self.template)
        self.page = {'index': 5, 'title': 'Arbitration Priority Chain', 'layout': 'content',
                     'slide_type': 'content', 'source_refs': ['source1'],
                     'visual_kind': 'image', 'asset_id': 'figure1'}
        self.content = {**self.page, 'subtitle': '', 'columns': [], 'bullets': [
            'Circular arrow chain connects all six slots in defined priority order',
            'Chain order: Highest Priority → M0 → M4 → M2 → M1(Column 2) → M3 → M1(Column 0) → Arbitration Point',
            'M1 holds two slots but neither occupies the highest-priority position',
            'Only the master in the Highest Priority Slot wins arbitration'],
            'visual': {'kind': 'image', 'title': '', 'asset_id': 'figure1', 'source_refs': ['source1'],
                'caption': 'The circular arbitration priority chain shows six time-slot positions with master assignments. '
                    'M0 at Group 5/Column 5 holds the Highest Priority Slot and wins arbitration. '
                    'M1 holds two slots at Column 0 and Column 2 but does not win because neither is the highest-priority position.'}}

    def test_exact_reported_page_keeps_all_text_when_it_fits_the_real_layout(self):
        before = copy.deepcopy(self.content)
        checked = validate_slide_content(self.content, {'source1'}, self.page, self.assets,
                                          inspect_template(self.template), english_only=True)
        validate_page_layout(checked, template=self.template, assets=self.assets, english_only=True)
        checked['notes'] = 'Follow the complete priority chain and identify the winning master.'
        output = render_deck([checked], self.root / 'english.pptx', template=self.template,
                             assets=self.assets, english_only=True)
        slide = Presentation(output).slides[0]
        text = '\n'.join(shape.text for shape in slide.shapes if shape.has_text_frame)
        for value in before['bullets'] + [before['visual']['caption']]:
            self.assertIn(' '.join(value.split()), ' '.join(text.split()))
        self.assertEqual(checked['bullets'], before['bullets'])
        self.assertEqual(checked['visual']['caption'], before['visual']['caption'])
        self.assertEqual(self.content, before)
        self.assertEqual(next(shape for shape in slide.shapes if shape.name == 'Source Image figure1').image.blob, self.blob)

    def test_planner_does_not_request_a_rewrite_of_text_that_already_fits(self):
        client = LLMClient(LLMConfig(model='measured-source-image', repair_retries=0))
        with patch.object(LLMClient, 'complete', return_value=json.dumps(self.content)) as complete:
            result = Planner(client, assets=list(self.assets.values()), english_only=True, english_auditor=Mock(),
                content_validator=lambda page: validate_page_layout(page, template=self.template, assets=self.assets,
                                                                    english_only=True)).generate_slide_content(
                    {'title': 'Arbitration', 'slides': [self.page]}, self.page,
                    [{'id': 'source1', 'text': 'Read the complete six-slot arbitration chain.'}],
                    template=inspect_template(self.template))
        complete.assert_called_once()
        self.assertEqual(result['bullets'], self.content['bullets'])
        self.assertEqual(result['visual']['caption'], self.content['visual']['caption'])

    def test_actual_text_overflow_is_still_rejected_before_publication(self):
        content = {**self.content, 'notes': 'English narration.',
                   'bullets': ['Read the complete arrow chain and preserve every condition. ' * 7] * 4}
        output = self.root / 'existing.pptx'
        output.write_bytes(b'existing result')
        with self.assertRaisesRegex(ValueError, '放不下|过长'):
            render_deck([content], output, template=self.template, assets=self.assets, english_only=True)
        self.assertEqual(output.read_bytes(), b'existing result')

    def test_generated_diagrams_and_chinese_source_images_keep_original_limits(self):
        with self.assertRaises(StructuredOutputError):
            validate_slide_content(self.content, {'source1'}, self.page, self.assets, english_only=False)
        generated = {**self.content, 'bullets': ['Read the two nodes.'], 'visual': {
            'kind': 'architecture', 'title': 'Request path', 'caption': self.content['visual']['caption'],
            'source_refs': ['source1'], 'nodes': [{'id': 'a', 'label': 'Sender'}, {'id': 'b', 'label': 'Receiver'}],
            'edges': [{'from': 'a', 'to': 'b', 'label': 'Request'}]}}
        with self.assertRaises(StructuredOutputError):
            validate_slide_content(generated, {'source1'}, self.page, self.assets, english_only=True)


if __name__ == '__main__':
    unittest.main()
