"""One local diagram repair must see all errors instead of peeling one at a time."""
import json
import unittest
from unittest.mock import Mock, patch

from authoring.llm import LLMClient, LLMConfig, StructuredOutputError
from authoring.planning import Planner, validate_visual
from authoring.render import validate_page_layout


class VisualErrorFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.bad = {'kind': 'architecture', 'title': 'Round Robin Slot Assignment',
            'caption': 'M0 holds highest-priority slot; M1 has two slots; M2-M4 have one each; one slot blank.',
            'source_refs': ['source1'],
            'nodes': [{'id': f's{i}', 'label': f'Slot {i}', 'detail': 'Assigned to M1'} for i in range(10)],
            'edges': [{'from': 's1', 'to': 'm4', 'label': 'Owned by M4'},
                      {'from': 's2', 'to': 'm3', 'label': 'Owned by M3'},
                      {'from': 's3', 'to': 'm2', 'label': 'Owned by M2'}]}
        self.fixed = {'kind': 'architecture', 'title': 'Slot Assignments',
            'caption': 'M0 has top priority; M1 has two slots; M2-M4 have one each; one slot is blank.',
            'source_refs': ['source1'],
            'nodes': [{'id': f'm{i}', 'label': f'M{i}', 'detail': detail} for i, detail in enumerate([
                'G5/C5: highest priority', 'G0/C0 and G2/C2: two slots',
                'G3/C3: one slot', 'G1/C1: one slot', 'G4/C4: one slot'])] +
                [{'id': 'arb', 'label': 'Arbiter', 'detail': 'Selects the highest-priority slot'}],
            'edges': [{'from': f'm{i}', 'to': 'arb', 'label': 'Wins' if i == 0 else 'Requests'}
                      for i in range(5)]}

    def test_caption_error_does_not_hide_oversize_graph_and_dangling_edges(self):
        with self.assertRaises(StructuredOutputError) as raised:
            validate_visual(self.bad, {'source1'})
        error = str(raised.exception)
        for issue in ('caption', '64', '10', '6', 'm4', 'm3', 'm2'):
            self.assertIn(issue, error)
        self.assertEqual(raised.exception.repair_paths, ('visual',))

    def test_single_local_repair_can_correct_entire_diagram_and_keep_page(self):
        page = {'index': 5, 'title': 'Slot Assignment Map', 'subtitle': '', 'columns': [],
                'layout': 'content', 'slide_type': 'content', 'bullets': [],
                'source_refs': ['source1'], 'visual_kind': 'architecture'}
        client = LLMClient(LLMConfig(model='diagram-repair', repair_retries=1, retries=0))
        replies = [{**page, 'visual': self.bad}, {'visual': self.fixed, 'source_refs': ['must-not-replace']}]
        with patch.object(LLMClient, 'complete', side_effect=[json.dumps(value) for value in replies]) as complete:
            result = Planner(client, english_only=True, english_auditor=Mock(),
                content_validator=lambda data: validate_page_layout(data, template='clean')).generate_slide_content(
                {'title': 'AXI', 'slides': [page]}, page,
                [{'id': 'source1', 'text': json.dumps(self.bad)}])
        self.assertEqual(complete.call_count, 2)
        self.assertEqual(result['visual'], self.fixed)
        self.assertEqual(result['source_refs'], ['source1'])
        self.assertEqual(result['title'], page['title'])
        self.assertIn('10', complete.call_args_list[1].args[1])
        self.assertIn('m4', complete.call_args_list[1].args[1])
        self.assertIn('["visual"]', complete.call_args_list[1].args[1])

    def test_incomplete_edge_objects_report_all_errors_without_a_key_error(self):
        candidate = {**self.bad, 'edges': [{'label': 'Request'}, {'from': 'missing', 'to': ['s1']}]}
        with self.assertRaises(StructuredOutputError) as raised:
            validate_visual(candidate, {'source1'})
        self.assertIn('visual.edges[0]', str(raised.exception))
        self.assertIn('visual.edges[1]', str(raised.exception))
        self.assertIn('visual.edge.label', str(raised.exception))
        self.assertEqual(raised.exception.repair_paths, ('visual',))


if __name__ == '__main__':
    unittest.main()
