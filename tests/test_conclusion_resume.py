"""Resume a saved deck when an overfull closing summary changes layout."""
import copy
import json
import unittest
from unittest.mock import patch

from authoring import workflow
from authoring.templates import inspect_template
from tests import test_authoring_workflow as workflow_fixtures


class ConclusionResumeTests(unittest.TestCase):
    def setUp(self):
        self.fixture = workflow_fixtures.WorkflowTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.options = {**self.fixture.options, 'slide_count': 3}
        self.metadata = inspect_template('clean')
        self.metadata['limits']['closing_bullet_chars_total'] = 40
        self.metadata['limits']['layout_limits'] = {
            'closing': {'bullet_chars_total': 40},
        }
        self.template_patch = patch('authoring.workflow.inspect_template', return_value=self.metadata)
        self.template_patch.start()
        self.addCleanup(self.template_patch.stop)
        self.fixture.planner.return_value.generate_outline.side_effect = self.make_outline

    def make_outline(self, sources, **kwargs):
        outline = self.fixture.make_outline(sources, **kwargs)
        outline['slides'][-1].update(
            title='复位课程总结', layout='content', slide_type='conclusion',
            learning_unit_ids=[], content_points=[
                '复位信号需要保持两个完整时钟周期，确保所有寄存器进入已知状态',
                '复位释放后检查控制器空闲状态，同时检查所有输出信号符合设计要求',
                '区分复位阶段与释放阶段的检查内容，避免遗漏边界条件',
            ])
        return outline

    def read_json(self, name):
        return json.loads((self.fixture.work / name).read_text(encoding='utf-8'))

    def write_json(self, name, value):
        (self.fixture.work / name).write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')

    def seed_pre_fix_cache(self, *, legacy_key=False):
        workflow.run_workflow([self.fixture.source], self.fixture.output, **self.options)
        old_outline = self.read_json('outline.json')
        old_outline['slides'][-1]['layout'] = 'closing'
        self.write_json('outline.json', old_outline)
        cache = self.read_json('cache.json')
        old_slide_key = workflow._hash({'generation': cache['outline_key'], 'outline': old_outline})
        old_content_key = workflow._hash({
            'generation': old_slide_key, 'skill': workflow.skill_signature('content'),
        })
        cache['contents'] = {str(index): old_slide_key if legacy_key else old_content_key
                             for index in range(1, 4)}
        self.write_json('cache.json', cache)
        # The prior run reached the last page and failed before saving its content.
        (self.fixture.work / 'contents' / '003.json').unlink()
        self.original_contents = [copy.deepcopy(self.read_json(f'contents/{index:03d}.json'))
                                  for index in (1, 2)]
        self.fixture.calls.clear()
        self.fixture.planner.return_value.generate_slide_content.reset_mock()
        self.fixture.planner.return_value.generate_outline.reset_mock()

    def generated_pages(self):
        return [call.args[1]['index'] for call in
                self.fixture.planner.return_value.generate_slide_content.call_args_list]

    def test_layout_normalization_resumes_only_failed_conclusion_and_upgrades_cache(self):
        self.seed_pre_fix_cache()
        workflow.run_workflow([self.fixture.source], self.fixture.output, **self.options)
        self.assertEqual(self.generated_pages(), [3])
        self.fixture.planner.return_value.generate_outline.assert_not_called()
        self.assertEqual(self.read_json('outline.json')['slides'][-1]['layout'], 'content')
        self.assertEqual(self.read_json('outline.json')['slides'][-1]['slide_type'], 'conclusion')
        self.assertEqual([self.read_json(f'contents/{index:03d}.json') for index in (1, 2)],
                         self.original_contents)
        cache = self.read_json('cache.json')
        self.assertEqual(len(set(cache['contents'].values())), 1)
        self.fixture.planner.return_value.generate_slide_content.reset_mock()
        workflow.run_workflow([self.fixture.source], self.fixture.output, **self.options)
        self.assertEqual(self.generated_pages(), [])

    def test_legacy_content_keys_also_resume_unchanged_pages(self):
        self.seed_pre_fix_cache(legacy_key=True)
        workflow.run_workflow([self.fixture.source], self.fixture.output, **self.options)
        self.assertEqual(self.generated_pages(), [3])

    def test_invalid_unchanged_cached_content_is_regenerated(self):
        self.seed_pre_fix_cache()
        invalid = self.read_json('contents/001.json')
        invalid['source_refs'] = ['missing-source']
        self.write_json('contents/001.json', invalid)
        workflow.run_workflow([self.fixture.source], self.fixture.output, **self.options)
        self.assertEqual(self.generated_pages(), [1, 3])
        self.assertEqual(self.read_json('contents/002.json'), self.original_contents[1])

    def test_changed_source_does_not_allow_layout_migration_cache_reuse(self):
        self.seed_pre_fix_cache()
        self.fixture.source.write_text('# 复位验证\n复位应保持四个时钟周期再检查输出。', encoding='utf-8')
        workflow.run_workflow([self.fixture.source], self.fixture.output, **self.options)
        self.assertEqual(self.generated_pages(), [1, 2, 3])
        self.fixture.planner.return_value.generate_outline.assert_called_once()

    def test_other_outline_edit_does_not_reuse_stale_content_keys(self):
        self.seed_pre_fix_cache()
        edited = self.read_json('outline.json')
        edited['slides'][0]['content_points'] = ['新增复位释放边界检查']
        self.write_json('outline.json', edited)
        workflow.run_workflow([self.fixture.source], self.fixture.output, **self.options)
        self.assertEqual(self.generated_pages(), [1, 2, 3])


if __name__ == '__main__':
    unittest.main()
