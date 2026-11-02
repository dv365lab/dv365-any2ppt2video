"""Contracts for staged extraction, recovery, and topic-only planning."""
import json
import unittest

from authoring.outline_prompts import (
    OUTLINE_PROMPT_VERSION, initial_prompt, recovery_prompt, refine_prompt,
    repair_prompt, structure_prompt, topic_prompt, topic_system_prompt,
)


class OutlinePromptTests(unittest.TestCase):
    sources = [{"id": "doc:s0002", "locator": "Part two", "text": "CURRENT_BLOCK: latency 12 ns"}]
    options = dict(topic="接口说明", audience="工程师", language="zh-CN", slide_count=7,
                   requirements="保留延迟单位", template={"available_layouts": ["content", "cover"]},
                   visuals="off", outline_detail="compact")

    def test_structure_extracts_eight_fields_without_inventing_absent_metadata(self):
        prompt = structure_prompt(self.sources, **{k: self.options[k] for k in
                                  ("topic", "audience", "language", "requirements")})
        example, _ = json.JSONDecoder().raw_decode(prompt.split("结构 JSON：", 1)[1].lstrip())
        self.assertEqual(set(example), {"title", "type", "sections", "key_concepts", "language",
                                      "complexity", "key_data", "main_conclusions"})
        self.assertIsNone(example["title"])
        self.assertEqual(example["sections"], [])
        self.assertIn("CURRENT_BLOCK", prompt)
        self.assertIn("第一块", prompt)
        self.assertIn("精确", prompt)
        self.assertIn("12 ns", prompt)

    def test_initial_reuses_local_schema_and_fixed_page_contract(self):
        prompt = initial_prompt(self.sources, structure={"title": "已识别标题"}, **self.options)
        self.assertIn("已识别标题", prompt)
        self.assertIn("总页数必须恰好为 7", prompt)
        self.assertIn('"index":1', prompt)
        self.assertIn('"source_refs"', prompt)
        self.assertNotIn('"page_number"', prompt)
        self.assertNotIn('"chart_config"', prompt)
        self.assertIn("尚未读取", prompt)

    def test_refine_preserves_full_outline_and_history_ids_without_history_raw_text(self):
        prior = {"title": "完整课程", "slides": [{"index": 1, "title": "已讲清的前文",
                                                "source_refs": ["doc:s0001"]}]}
        prompt = refine_prompt(self.sources, existing_outline=prior,
                               context={"covered": "已确认的限制"}, chunk_index=2, chunk_count=3,
                               known_sources=[{"id": "doc:s0001", "locator": "Part one",
                                               "text": "DO_NOT_REPLAY_HISTORY"}], **self.options)
        self.assertIn("已讲清的前文", prompt)
        self.assertIn("已确认的限制", prompt)
        self.assertIn("CURRENT_BLOCK", prompt)
        self.assertNotIn("DO_NOT_REPLAY_HISTORY", prompt)
        self.assertIn('允许的 source_refs：["doc:s0001", "doc:s0002"]', prompt)
        self.assertIn("2/3", prompt)
        self.assertIn("完整", prompt)
        self.assertIn("增量", prompt)
        self.assertIn("总页数必须恰好为 7", prompt)

    def test_history_registry_cannot_override_current_source_text(self):
        prompt = refine_prompt(self.sources, existing_outline={"title": "课程", "slides": []},
                               context={}, chunk_index=2, chunk_count=2,
                               known_sources=[{"id": "doc:s0002", "locator": "old", "text": "STALE"}],
                               **self.options)
        self.assertEqual(prompt.count("CURRENT_BLOCK"), 1)
        self.assertNotIn("STALE", prompt)
        self.assertIn('允许的 source_refs：["doc:s0002"]', prompt)

    def test_auto_detailed_keeps_confirmed_learning_units(self):
        unit = {"id": "latency", "title": "延迟", "objective": "理解延迟", "facts": ["12 ns"],
                "source_refs": ["doc:s0002"]}
        opts = {**self.options, "slide_count": None, "outline_detail": "detailed", "learning_units": [unit]}
        prompt = initial_prompt(self.sources, structure={}, **opts)
        self.assertIn("累计大纲没有固定 100 页上限", prompt)
        self.assertIn("恰好绑定一个", prompt)
        self.assertIn('"learning_unit_ids"', prompt)
        self.assertIn('"latency"', prompt)

    def test_repair_preserves_complete_original_task_and_serializes_diagnostics(self):
        original = initial_prompt(self.sources, structure={}, **self.options)
        prompt = repair_prompt(original_prompt=original, content={"title": "未修复", "slides": []},
                               errors=["slides 必须恰好包含 7 页", "missing index"])
        self.assertIn(original, prompt)
        self.assertIn('"title": "未修复"', prompt)
        self.assertIn("missing index", prompt)
        self.assertIn("最小", prompt)
        self.assertIn("首尾页", prompt)

    def test_recovery_retains_unit_schema_without_fixed_fallback_size(self):
        original = '输出 {"learning_units": []}；单元必须独立覆盖；输出语言 en-US；总页数必须恰好为 7'
        prompt = recovery_prompt(original_prompt=original, content='{"truncated":', errors="invalid JSON")
        self.assertIn(original, prompt)
        self.assertIn("错误恢复", prompt)
        self.assertIn("invalid JSON", prompt)
        self.assertIn("learning_units", prompt)
        self.assertNotIn("3-5", prompt)
        self.assertNotIn("3–5", prompt)
        self.assertIn("原任务", prompt)
        self.assertIn("原输出语言", prompt)

    def test_topic_has_local_schema_and_explicitly_unsourced_content(self):
        prompt = topic_prompt(**self.options)
        example, _ = json.JSONDecoder().raw_decode(prompt.split("必须返回的 JSON 结构：", 1)[1].lstrip())
        page = example["slides"][0]
        self.assertEqual(page["source_refs"], [])
        self.assertEqual(set(page), {"index", "title", "content_points", "slide_type", "layout", "source_refs"})
        self.assertIn("总页数必须恰好为 7", prompt)
        self.assertIn("未经过来源核验", prompt)
        self.assertNotIn("source_material", prompt)
        self.assertNotIn("所有页面都要有来源 id", prompt)
        self.assertNotIn("非空数组", prompt)

    def test_topic_english_and_auto_page_count(self):
        prompt = topic_prompt(**{**self.options, "language": "en-US", "slide_count": None})
        self.assertIn("Output language: en-US", prompt)
        self.assertIn("1–100", prompt)
        self.assertIn("source_refs=[]", prompt)
        self.assertIn("unverified", prompt)
        self.assertIn("one core task", prompt)
        self.assertIn("author, department, or date", prompt)

    def test_topic_visuals_use_current_visual_contract_and_no_fake_image_ids(self):
        prompt = topic_prompt(**{**self.options, "visuals": "auto"})
        self.assertIn('"visual_kind"', prompt)
        self.assertIn("visual_goal", prompt)
        self.assertNotIn('"chart_config"', prompt)
        self.assertNotIn('"asset_id"', prompt)

    def test_topic_system_does_not_require_source_grounding_or_html(self):
        prompt = topic_system_prompt()
        self.assertIn("source_refs=[]", prompt)
        self.assertIn("JSON", prompt)
        self.assertNotIn("1280", prompt)
        self.assertNotIn("HTML", prompt)
        self.assertNotIn("所有实质内容绑定", prompt)
        self.assertTrue(OUTLINE_PROMPT_VERSION)


if __name__ == "__main__":
    unittest.main()
