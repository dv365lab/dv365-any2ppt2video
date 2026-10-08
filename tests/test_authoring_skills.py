"""Stage-specific local skill guidance, without a LandPPT service dependency."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from authoring.llm import LLMClient, LLMConfig
from authoring.planning import Planner

from authoring.skill_guidance import stage_guidance, skill_signature
from authoring.prompts import outline_prompt, slide_prompt, adaptive_notes_prompt


class LocalSkillTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for stage in ("outline", "content", "notes", "system", "repair"):
            (self.root / f"{stage}.md").write_text(f"{stage}_GUIDANCE_SENTINEL", encoding="utf-8")
        patcher = patch("authoring.skill_guidance._REFERENCES", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_each_prompt_reads_only_its_stage_rules(self):
        source = [{"id": "source1", "text": "复位释放需要遵循时钟约束。"}]
        page = {"index": 1, "title": "复位", "layout": "content", "slide_type": "content",
                "content_points": ["释放"], "source_refs": ["source1"]}
        outline = {"title": "复位", "slides": [page]}
        prompts = {
            "outline": outline_prompt(source, topic="", audience="", language="zh-CN", slide_count=1,
                                       requirements="", template={}),
            "content": slide_prompt(outline, page, source, audience="", language="zh-CN",
                                     template={}),
            "notes": adaptive_notes_prompt(outline, page, source, audience="", language="zh-CN"),
        }
        for stage, prompt in prompts.items():
            with self.subTest(stage=stage):
                self.assertIn(stage + "_GUIDANCE_SENTINEL", prompt)
                for other in prompts.keys() - {stage}:
                    self.assertNotIn(other + "_GUIDANCE_SENTINEL", prompt)
                self.assertIn("source1", prompt)

    def test_skill_edits_change_only_the_corresponding_signature(self):
        before = {stage: skill_signature(stage) for stage in ("outline", "content", "notes")}
        (self.root / "notes.md").write_text("新的口播指导", encoding="utf-8")
        self.assertNotEqual(skill_signature("notes"), before["notes"])
        self.assertEqual(stage_guidance("notes"), "新的口播指导")
        for stage in ("outline", "content"):
            self.assertEqual(skill_signature(stage), before[stage])

    def test_missing_or_empty_required_stage_raises_actionable_error(self):
        (self.root / "notes.md").unlink()
        with self.assertRaisesRegex(ValueError, "notes.md"):
            stage_guidance("notes")
        (self.root / "notes.md").write_text("  ", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "notes.md"):
            stage_guidance("notes")

    def test_only_local_generation_stages_are_loaded(self):
        with self.assertRaises(ValueError):
            stage_guidance("share")

    def test_shared_system_and_repair_edits_invalidate_effective_stage_signatures(self):
        for shared in ("system", "repair"):
            before = {stage: skill_signature(stage) for stage in ("outline", "content", "notes")}
            (self.root / f"{shared}.md").write_text(f"更新的{shared}规则", encoding="utf-8")
            for stage in before:
                with self.subTest(shared=shared, stage=stage):
                    self.assertNotEqual(skill_signature(stage), before[stage])

    def test_shared_system_rules_reach_content_and_notes_requests(self):
        page = {"index": 1, "title": "复位", "layout": "content", "slide_type": "content",
                "bullets": ["同步释放"], "source_refs": ["source1"]}
        calls = []
        class Client:
            def generate_json(self, system, prompt, validator):
                calls.append(system)
                return validator({**page, "notes": "按给定时钟约束释放复位。"})
        planner = Planner(Client())
        args = ({"title": "复位", "slides": [page]}, page, [{"id": "source1", "text": "同步释放复位。"}])
        planner.generate_slide_content(*args)
        planner.generate_notes(*args)
        for system in calls:
            self.assertIn("system_GUIDANCE_SENTINEL", system)

    def test_repair_guidance_is_used_only_after_validation_failure(self):
        client = LLMClient(LLMConfig(model="local-contract", repair_retries=1))
        with patch.object(client, "complete", side_effect=['{}', '{"notes":"已修复"}']) as complete:
            def validate(value):
                if "notes" not in value:
                    raise ValueError("缺少 notes")
                return value
            result = client.generate_json("system", "原任务", validate)
        self.assertEqual(result["notes"], "已修复")
        self.assertNotIn("repair_GUIDANCE_SENTINEL", complete.call_args_list[0].args[1])
        self.assertIn("repair_GUIDANCE_SENTINEL", complete.call_args_list[1].args[1])
        self.assertIn("缺少 notes", complete.call_args_list[1].args[1])


if __name__ == "__main__":
    unittest.main()
