"""Real PPT Master gate and export, not mocks: the vendored copy must accept the
SVG projects this project writes, and Notes must survive the export verbatim."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from pptx import Presentation

import ppt2video
from authoring.render import _notes, _normalize, render_deck

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/ppt-master/scripts"
MANIFEST = ROOT / "references/ppt-master-skills/manifest.json"
# The checker and quick exporter import lazily; this project's own python-pptx suffices.
EXPORT_READY = all(SCRIPTS.joinpath(name).is_file()
                   for name in ("attribution_guard.py", "svg_quality_checker.py", "svg_to_pptx.py"))


def technical_deck():
    # Visible text that the pre-6.7.2 checker misread as class/event/@import markup.
    return [
        {"title": "独热状态机的编码约束", "layout": "cover", "slide_type": "title", "subtitle": "从 RTL 到验证",
         "bullets": [], "source_refs": ["doc:s1"], "notes": "本课讨论独热编码状态机。"},
        {"title": "状态寄存器与初始化", "layout": "content", "slide_type": "content", "subtitle": "",
         "bullets": ["复位后 onehot = 4'b0001，只有一位为 1", "UVM 中 class=sequence_item 描述激励",
                     "样式文件里 @import url(theme.css) 不属于 SVG"],
         "source_refs": ["doc:s1", "doc:s2"],
         "notes": "复位后 onehot 等于 4'b0001，构造函数 __init__ 只运行一次。\n[next]\n"
                  "接着看 class 声明。[pause=0.5]\n- 这一行是讲稿原文，不是列表。"},
        {"title": "状态推进", "layout": "content", "slide_type": "content", "subtitle": "",
         "bullets": ["每拍只允许一位为 1"], "source_refs": ["doc:s1"], "notes": "状态从 IDLE 到 RUN 再到 DONE。",
         "visual": {"kind": "flow", "title": "状态推进", "caption": "每个时钟沿只允许一位为 1",
                    "source_refs": ["doc:s3"],
                    "nodes": [{"id": "idle", "label": "IDLE"}, {"id": "run", "label": "RUN"},
                              {"id": "done", "label": "DONE"}],
                    "edges": [{"from": "idle", "to": "run", "label": "start"},
                              {"from": "run", "to": "done", "label": "四拍完成"}]}},
    ]


def visible_text(shapes):
    for shape in shapes:
        if shape.shape_type == 6:
            yield from visible_text(shape.shapes)
        elif shape.has_text_frame:
            yield shape.text_frame.text.replace("\n", "").replace("\x0b", "")


class VendoredPptMasterTests(unittest.TestCase):
    def test_vendored_copy_matches_its_integrity_manifest(self):
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        root = ROOT / manifest["destination_root"]
        listed = {entry["path"] for entry in manifest["files"]}
        present = {path.relative_to(root).as_posix() for base in ("ppt-master", ".claude-plugin")
                   for path in (root / base).rglob("*")
                   if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"}
        self.assertEqual(present, listed)
        self.assertEqual(manifest["file_count"], len(listed))
        for entry in manifest["files"]:
            data = (root / entry["path"]).read_bytes()
            self.assertEqual((len(data), hashlib.sha256(data).hexdigest()), (entry["bytes"], entry["sha256"]),
                             entry["path"])

    @unittest.skipUnless(EXPORT_READY, "PPT Master scripts are not present")
    def test_technical_text_passes_the_real_gate_and_notes_survive_verbatim(self):
        slides = technical_deck()
        expected = [_notes(item) for item in _normalize(slides)]
        with tempfile.TemporaryDirectory() as tmp:
            output = render_deck(slides, Path(tmp) / "deck.pptx", master_root=ROOT, build=Path(tmp) / "project")
            report = json.loads((Path(tmp) / "project/validation/svg_quality_report.json").read_text(encoding="utf-8"))
            self.assertNotIn("forbidden", json.dumps(report).lower())
            deck = Presentation(output)
            self.assertEqual(len(deck.slides), len(slides))
            for page, item, notes in zip(deck.slides, slides, expected):
                self.assertEqual(page.notes_slide.notes_text_frame.text, notes)
                text = "".join(visible_text(page.shapes))
                for fact in [item["title"], *item["bullets"]]:
                    self.assertIn(fact, text)
            spoken = [segment.text for segment in ppt2video.parse_notes(expected[1])[0] if segment.kind == "text"]
            self.assertTrue(any("__init__" in text for text in spoken))
            self.assertFalse(any("来源" in text for text in spoken))
            self.assertEqual([segment.kind for segment in ppt2video.parse_notes(expected[1])[0]],
                             ["text", "next", "text", "pause", "text"])


if __name__ == "__main__":
    unittest.main()
