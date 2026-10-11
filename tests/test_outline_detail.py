"""Deterministic guard against collapsing numbered teaching steps into an overview."""
import unittest
import tempfile
import json
from pathlib import Path

from authoring.outline_detail import source_steps, validate_step_coverage, validate_unit_coverage
from materials2video import build_parser, workflow_options
from desktop_gui import make_command
from authoring.sources import extract_sources
from authoring.planning import validate_outline
from authoring.prompts import outline_prompt


class OutlineDetailTests(unittest.TestCase):
    sources = [{"id": "doc:s0001", "text": "## 完整任务\n### 第一步：准备输入\n输入在主机内存。\n"
                "### 第二步：提交参数\n配置地址与长度。\n### 第三步：读取数据\n请求和数据方向相反。"}]

    def page(self, index, points, title="业务说明"):
        return {"index": index, "title": title, "slide_type": "content", "source_refs": ["doc:s0001"],
                "content_points": points}

    def test_source_steps_ignore_examples_inside_code_fences(self):
        source = [{"id": "doc:s0001", "text": "```text\n### 第一步：不是章节\n```\n### 第一步：真实步骤\n"}]
        self.assertEqual([unit["title"] for unit in source_steps(source)], ["第一步：真实步骤"])

    def test_unmarked_concepts_cases_and_diagnosis_need_distinct_coverage(self):
        units = [{'id':'concept','title':'理解条件'}, {'id':'case','title':'错误案例'},
                 {'id':'diagnosis','title':'定位方法'}]
        collapsed = {'learning_units':units, 'slides':[{**self.page(1,['概括全部']),
                      'learning_unit_ids':['concept','case','diagnosis']}]}
        with self.assertRaisesRegex(ValueError, '只可绑定一个'):
            validate_unit_coverage(collapsed,required=True)
        pages = [{**self.page(index,[unit['title']]), 'learning_unit_ids':[unit['id']]}
                 for index,unit in enumerate(units,1)]
        report=validate_unit_coverage({'learning_units':units,'slides':pages},required=True)
        self.assertEqual([unit['pages'] for unit in report['units']], [[1],[2],[3]])
        with self.assertRaisesRegex(ValueError, '定位方法'):
            validate_unit_coverage({'learning_units':units,'slides':pages[:2]},required=True)

    def test_brief_pages_may_have_empty_unit_bindings(self):
        unit={'id':'unit_01','title':'概念','objective':'理解概念','facts':['资料事实'],'source_refs':['doc:s0001']}
        cover={'index':1,'title':'课程','slide_type':'title','layout':'cover','content_points':[],
               'source_refs':['doc:s0001'],'learning_unit_ids':[]}
        content={**self.page(2,['资料事实']), 'layout':'content','learning_unit_ids':['unit_01']}
        result=validate_outline({'title':'课程','learning_units':[unit],'slides':[cover,content]}, {'doc:s0001'})
        self.assertEqual(result['slides'][0]['learning_unit_ids'], [])
        self.assertTrue(validate_unit_coverage(result,required=True)['checked'])

    def test_detailed_outline_json_example_includes_a_bound_content_page(self):
        units = [{'id': 'lane', 'title': 'Lane', 'objective': '理解通道',
                  'facts': ['一条 Lane 包含发送与接收'], 'source_refs': ['doc:s0001']}]
        prompt = outline_prompt(self.sources, topic='', audience='', language='zh-CN',
                                slide_count=None, requirements='', template={}, learning_units=units)
        example, _ = json.JSONDecoder().raw_decode(prompt.split('必须返回的 JSON 结构：', 1)[1].lstrip())
        content = [page for page in example['slides'] if page['slide_type'] == 'content']
        self.assertTrue(content, '详细教学的 JSON 示例必须展示正文页及单元绑定')
        self.assertEqual(content[0]['learning_unit_ids'], ['lane'])
        self.assertEqual(example['slides'][0]['learning_unit_ids'], [])

    def test_unit_feedback_reports_all_bad_pages_and_uncovered_units_together(self):
        units = [{'id': 'lane', 'title': 'Lane 定义'}, {'id': 'link', 'title': 'Link 定义'},
                 {'id': 'duplex', 'title': '全双工'}]
        pages = [self.page(3, ['解释 Lane'], 'Lane'),
                 {**self.page(4, ['解释 Link 与全双工']), 'learning_unit_ids': ['link', 'duplex']},
                 {**self.page(5, ['继续解释']), 'learning_unit_ids': []}]
        with self.assertRaises(ValueError) as caught:
            validate_unit_coverage({'learning_units': units, 'slides': pages}, required=True)
        message = str(caught.exception)
        for expected in ('第 3 页', '第 4 页', '第 5 页', 'learning_unit_ids', '缺失',
                         '["link", "duplex"]', 'Lane 定义', 'Link 定义', '全双工', '只可绑定一个'):
            self.assertIn(expected, message)

    def test_title_only_brief_outline_pages_do_not_need_filler_points(self):
        for role, layout in (('title', 'cover'), ('transition', 'section'), ('thankyou', 'closing')):
            page = {'index':1,'title':'课程主题','content_points':[], 'layout':layout,
                    'slide_type':role,'source_refs':['doc:s0001']}
            with self.subTest(role=role):
                result=validate_outline({'title':'课程主题','slides':[page]}, {'doc:s0001'})
                self.assertEqual(result['slides'][0]['content_points'], [])

    def test_merged_overview_is_rejected_in_automatic_detailed_mode(self):
        outline = {"slides": [self.page(1, ["第一步准备输入", "第二步提交参数", "第三步读取数据"])]}
        with self.assertRaisesRegex(ValueError, "独立内容页"):
            validate_step_coverage(outline, self.sources, detail="detailed", slide_count=None)

    def test_dedicated_pages_cover_steps_and_may_include_an_overview(self):
        pages = [self.page(1, ["第一步准备输入", "第二步提交参数", "第三步读取数据"], "任务概览")]
        pages += [self.page(index + 2, [point], title=title) for index, (title, point) in enumerate([
            ("第一步：准备输入", "输入尚在主机内存"),
            ("第二步：提交参数", "沿用第一步的输入，配置地址与长度"),
            ("第三步：读取数据", "读请求与输入数据方向相反")])]
        report = validate_step_coverage({"slides": pages}, self.sources, detail="detailed", slide_count=None)
        self.assertTrue(report["checked"])
        self.assertEqual([item["pages"] for item in report["steps"]], [[2], [3], [4]])

    def test_fixed_count_compact_mode_and_unnumbered_sources_keep_their_contract(self):
        outline = {"slides": [self.page(1, ["第一步准备输入", "第二步提交参数", "第三步读取数据"])]}
        self.assertFalse(validate_step_coverage(outline, self.sources, detail="compact", slide_count=None)["checked"])
        self.assertFalse(validate_step_coverage(outline, self.sources, detail="detailed", slide_count=1)["checked"])
        self.assertFalse(validate_step_coverage(outline, [{"id": "doc", "text": "简单定义"}],
                                               detail="detailed", slide_count=None)["checked"])

    def test_english_step_one_does_not_match_step_ten(self):
        source = [{"id": "doc:s0001", "text": "\n".join(f"### Step {number}: Action {number}" for number in range(1, 11))}]
        pages = [self.page(number, [f"Action {number}"], f"Step {number}: Action {number}") for number in range(1, 11)]
        report = validate_step_coverage({"slides": pages}, source, detail="detailed", slide_count=None)
        self.assertEqual([step["pages"] for step in report["steps"]], [[number] for number in range(1, 11)])

    def test_other_materials_use_the_same_rules_after_source_extraction(self):
        lesson = ["第一步：量取水", "第二步：加入溶质", "第三步：充分搅拌"]
        with tempfile.TemporaryDirectory() as tmp:
            for suffix in ('.txt', '.md'):
                with self.subTest(suffix=suffix):
                    path = Path(tmp) / ('chemistry' + suffix)
                    prefix = '### ' if suffix == '.md' else ''
                    path.write_text('\n'.join(prefix + title + '\n对应的实验说明。' for title in lesson), encoding='utf-8')
                    documents = extract_sources([path], ocr=False)
                    sources = [chunk.to_dict() for document in documents for chunk in document.sections]
                    self.assertEqual(len(source_steps(sources)), 3)
                    pages = [{**self.page(index, [title], title), 'source_refs': [sources[0]['id']]}
                             for index, title in enumerate(lesson, 1)]
                    self.assertTrue(validate_step_coverage({'slides': pages}, sources,
                                    detail='detailed', slide_count=None)['checked'])
                    collapsed = {**pages[0], 'title': '实验概览', 'content_points': lesson}
                    with self.assertRaises(ValueError):
                        validate_step_coverage({'slides': [collapsed]}, sources, detail='detailed', slide_count=None)

    def test_public_controls_default_to_detailed_and_can_select_compact(self):
        default = workflow_options(build_parser().parse_args(["source.md", "--slides", "auto"]))
        self.assertEqual(default["outline_detail"], "detailed")
        command = make_command("materials", {"input": "source.md", "slides_mode": "按内容自动决定",
                                                "outline_detail": "简洁概览"})
        options = workflow_options(build_parser().parse_args(command[3:]))
        self.assertEqual(options["outline_detail"], "compact")

    def test_gui_button_changes_the_actual_generation_constraint(self):
        import tkinter as tk
        from desktop_gui import build_outline_detail_control
        root = tk.Tk()
        root.withdraw()
        try:
            variable = tk.StringVar(root, value="详细教学")
            button, menu = build_outline_detail_control(root, variable)
            root.update_idletasks()
            self.assertEqual(button.winfo_class(), "TButton")
            menu.invoke(1)
            self.assertEqual(variable.get(), "简洁概览")
            command = make_command("materials", {"input": "source.md", "outline_detail": variable.get()})
            self.assertEqual(workflow_options(build_parser().parse_args(command[3:]))["outline_detail"], "compact")
            menu.invoke(0)
            self.assertEqual(variable.get(), "详细教学")
        finally:
            root.update_idletasks()
            root.destroy()


if __name__ == "__main__":
    unittest.main()
