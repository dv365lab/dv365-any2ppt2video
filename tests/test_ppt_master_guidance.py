"""Final-page semantic coverage used by the PPT Master Notes adaptation."""
import json
import unittest

from authoring import prompts


class VisibleInformationTests(unittest.TestCase):
    def test_inventory_keeps_visible_facts_and_relationship_direction(self):
        page = {"title": "读取路径", "subtitle": "教学设定", "bullets": ["请求与响应方向相反"],
            "notes": "PRIVATE_OLD_SPEECH", "source_refs": ["PRIVATE_SOURCE_ID"],
            "visual": {"kind": "architecture", "title": "访问路径", "caption": "没有给出实际周期数",
                "nodes": [{"id": "private_cpu_id", "label": "CPU", "detail": "发出地址0x1000"},
                          {"id": "private_mem_id", "label": "存储器A", "detail": "返回数据0x25"}],
                "edges": [{"from": "private_cpu_id", "to": "private_mem_id", "label": "读取请求"},
                          {"from": "private_mem_id", "to": "private_cpu_id", "label": "数据返回"}]}}
        groups = prompts.visible_information_groups(page)
        material = json.dumps(groups, ensure_ascii=False)
        for visible in ("读取路径", "教学设定", "0x1000", "0x25", "没有给出实际周期数"):
            self.assertIn(visible, material)
        relations = [group for group in groups if group["kind"] == "relation"]
        self.assertEqual([(group["from"], group["to"]) for group in relations],
                         [("CPU", "存储器A"), ("存储器A", "CPU")])
        for private in ("PRIVATE_OLD_SPEECH", "PRIVATE_SOURCE_ID", "private_cpu_id", "private_mem_id"):
            self.assertNotIn(private, material)

    def test_comparison_inventory_keeps_both_sides_and_qualifiers(self):
        page = {"title": "条件对比", "columns": [{"title": "已有条件", "bullets": ["仅同步域"]}],
            "visual": {"kind": "comparison", "columns": [
                {"title": "同步复位", "items": ["需要时钟", "仅在时钟边沿生效"]},
                {"title": "异步复位", "items": ["独立触发", "释放仍有约束"]}]}}
        groups = prompts.visible_information_groups(page)
        text = json.dumps(groups, ensure_ascii=False)
        for condition in ("仅同步域", "需要时钟", "仅在时钟边沿生效", "释放仍有约束"):
            self.assertIn(condition, text)
        page["visual"] = {"kind": "none", "caption": "PRIVATE_DESIGN_REASON"}
        self.assertNotIn("PRIVATE_DESIGN_REASON", json.dumps(prompts.visible_information_groups(page)))

    def test_notes_prompt_receives_current_page_inventory(self):
        page = {"index": 1, "title": "事实", "layout": "content", "slide_type": "content",
                "bullets": ["独立事实_SENTINEL"], "notes": "PRIVATE_DRAFT", "source_refs": ["source1"]}
        prompt = prompts.adaptive_notes_prompt({"title": "事实", "slides": [page]}, page,
            [{"id": "source1", "text": "独立事实_SENTINEL"}], audience="初学者", language="zh-CN")
        marker = "本页可见信息组（只用于内部覆盖检查）："
        self.assertIn(marker, prompt)
        inventory, _ = json.JSONDecoder().raw_decode(prompt.split(marker, 1)[1].lstrip())
        self.assertIn("独立事实_SENTINEL", json.dumps(inventory, ensure_ascii=False))
        self.assertNotIn("PRIVATE_DRAFT", prompt)


if __name__ == "__main__":
    unittest.main()
