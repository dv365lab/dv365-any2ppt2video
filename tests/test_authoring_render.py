import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile
from unittest.mock import patch

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt

from authoring.render import _build_builtin, _normalize, render_deck, build_svg_project


def slides():
    return [
        {"title": "复位设计与验证", "layout": "cover", "subtitle": "材料驱动的课程", "bullets": [],
         "notes": "今天介绍复位设计与验证。我们首先梳理复位的作用，再讨论验证的检查点。"},
        {"title": "同步释放复位", "layout": "content", "bullets": ["异步置位用于及时进入已知状态。", "同步释放需要验证目标时钟域的时序。"],
         "notes": "这一页解释同步释放复位。首先需要确认复位进入已知状态，然后观察释放时钟，检查输出是否满足要求。", "source_refs": ["material.txt 第 2 段"]},
    ]


class AuthoringRenderTests(unittest.TestCase):
    def test_document_title_uses_full_outline_title_or_defaults_to_cover(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            full_title = "从设计约束到验证检查点：复位设计与验证完整课程"
            output = render_deck(slides(), root / "full-title.pptx", document_title=full_title)
            deck = Presentation(output)
            self.assertEqual(deck.core_properties.title, full_title)
            self.assertIn(slides()[0]["title"], "\n".join(s.text for s in deck.slides[0].shapes if s.has_text_frame))
            fallback = render_deck(slides(), root / "cover-title.pptx")
            self.assertEqual(Presentation(fallback).core_properties.title, slides()[0]["title"])

    def test_builtin_generates_editable_text_and_every_slide_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = render_deck(slides(), Path(tmp) / "课程.pptx")
            deck = Presentation(target)
            self.assertEqual(len(deck.slides), 2)
            for expected, page in zip(slides(), deck.slides):
                self.assertIn(expected["title"], "\n".join(s.text for s in page.shapes if s.has_text_frame))
                self.assertIn(expected["notes"], page.notes_slide.notes_text_frame.text)
            self.assertIn("# 来源：", deck.slides[1].notes_slide.notes_text_frame.text)
            with ZipFile(target) as package:
                self.assertIsNone(package.testzip())

    def test_missing_notes_rejected_before_output_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "existing.pptx"
            path.write_bytes(b"keep me")
            with self.assertRaisesRegex(ValueError, "Notes|notes|备注"):
                render_deck([{"title": "No notes", "bullets": ["a"]}], path)
            self.assertEqual(path.read_bytes(), b"keep me")

    def test_too_much_content_fails_instead_of_silently_truncating(self):
        with tempfile.TemporaryDirectory() as tmp:
            item = slides()[1]
            item["bullets"] = ["非常长的正文" * 300]
            with self.assertRaisesRegex(ValueError, "放不下|过长|拆分"):
                render_deck([item], Path(tmp) / "overflow.pptx")

    def test_two_column_top_level_copy_is_not_silently_discarded(self):
        item = dict(slides()[1], layout="two_column", columns=[
            {"title": "A", "bullets": ["a"]}, {"title": "B", "bullets": ["b"]}])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "避免遗漏"):
                render_deck([item], Path(tmp) / "out.pptx")

    def test_template_preserves_master_layout_and_static_art(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            template = root / "template.pptx"
            deck = Presentation()
            page = deck.slides.add_slide(deck.slide_layouts[1])
            page.shapes.title.text = "示例标题"
            page.placeholders[1].text = "示例正文"
            page.shapes.title.text_frame.paragraphs[0].runs[0].font.size = Pt(30)
            page.shapes.title.text_frame.paragraphs[0].runs[0].font.color.rgb = RGBColor.from_string("882233")
            logo = page.shapes.add_textbox(Inches(8), Inches(0.1), Inches(1), Inches(0.3))
            logo.text = "ACME"
            deck.save(template)
            original = template.read_bytes()
            out = render_deck([slides()[1], slides()[1]], root / "filled.pptx", template=template)
            self.assertEqual(template.read_bytes(), original)
            generated = Presentation(out)
            self.assertEqual(len(generated.slides), 2)
            for page in generated.slides:
                self.assertEqual(page.shapes.title.text, "同步释放复位")
                self.assertIn("ACME", [shape.text for shape in page.shapes if shape.has_text_frame])
                self.assertNotIn("示例正文", [shape.text for shape in page.shapes if shape.has_text_frame])
                self.assertEqual(page.shapes.title.text_frame.paragraphs[0].runs[0].font.color.rgb, RGBColor.from_string("882233"))
            with ZipFile(template) as old, ZipFile(out) as new:
                for name in old.namelist():
                    if name.startswith(("ppt/theme/", "ppt/slideMasters/", "ppt/slideLayouts/")):
                        self.assertEqual(old.read(name), new.read(name), name)

    def test_potx_is_supported_without_modifying_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pptx = root / "source.pptx"
            deck = Presentation()
            deck.slides.add_slide(deck.slide_layouts[1])
            deck.save(pptx)
            potx = root / "source.potx"
            with ZipFile(pptx) as source, ZipFile(potx, "w") as target:
                for name in source.namelist():
                    blob = source.read(name)
                    if name == "[Content_Types].xml":
                        blob = blob.replace(b"presentationml.presentation.main+xml", b"presentationml.template.main+xml")
                    target.writestr(name, blob)
            before = hashlib.sha256(potx.read_bytes()).hexdigest()
            out = render_deck([slides()[1]], root / "out.pptx", template=potx)
            self.assertEqual(len(Presentation(out).slides), 1)
            self.assertEqual(hashlib.sha256(potx.read_bytes()).hexdigest(), before)

    def test_replacing_text_normalizes_duplicate_template_paragraph_properties(self):
        from copy import deepcopy
        from authoring.render import _set_text
        from pptx.oxml.xmlchemy import OxmlElement
        deck = Presentation()
        page = deck.slides.add_slide(deck.slide_layouts[1])
        shape = page.shapes.title
        shape.text = "example"
        paragraph = shape.text_frame.paragraphs[0]._p
        props = paragraph.find("{http://schemas.openxmlformats.org/drawingml/2006/main}pPr")
        if props is None:
            props = OxmlElement("a:pPr")
            paragraph.insert(0, props)
        paragraph.append(deepcopy(props))
        _set_text(shape, "new title", label="title")
        children = list(shape.text_frame.paragraphs[0]._p)
        self.assertEqual(sum(child.tag.endswith("}pPr") for child in children), 1)
        self.assertTrue(children[0].tag.endswith("}pPr"))

    def test_overflow_guard_honors_native_template_paragraph_spacing(self):
        from authoring.render import _set_text
        deck = Presentation()
        page = deck.slides.add_slide(deck.slide_layouts[6])
        shape = page.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1.2))
        shape.text = "sample"
        paragraph = shape.text_frame.paragraphs[0]
        paragraph.font.size = Pt(18)
        paragraph.space_after = Pt(60)
        with self.assertRaisesRegex(ValueError, "放不下"):
            _set_text(shape, ["first", "second"], label="body")

    def test_svg_project_has_escaped_text_notes_and_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            item = slides()[1]
            item["title"] = "AXI < 8 & 检查"
            project = build_svg_project([item], Path(tmp) / "project")
            text = next((project / "svg_output").glob("*.svg")).read_text(encoding="utf-8")
            self.assertIn("&lt;", text)
            self.assertIn("&amp;", text)
            self.assertIn('data-pptx-bounds=', text)
            self.assertTrue(next((project / "notes").glob("*.md")).is_file())

    def test_master_mode_runs_checker_then_real_export_and_never_bypasses_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root / "master/skills/ppt-master/scripts"
            scripts.mkdir(parents=True)
            for name in ("attribution_guard.py", "svg_quality_checker.py", "svg_to_pptx.py"):
                (scripts / name).touch()
            calls = []
            def run(command, **kwargs):
                calls.append(command)
                if command[1].endswith("svg_to_pptx.py"):
                    target = Path(command[command.index("-o") + 1])
                    _build_builtin(_normalize(slides()), "clean").save(target)
                if command[1].endswith("pptx_delivery_check.py"):
                    return subprocess.CompletedProcess(command, 0, b'{"status": "passed", "advisories": []}', b"")
            with patch("authoring.render.subprocess.run", side_effect=run):
                render_deck(slides(), root / "out.pptx", master_root=root / "master")
            self.assertEqual(len(calls), 4)
            self.assertTrue(calls[0][1].endswith("attribution_guard.py"))
            self.assertIn("--canonical-authoring", calls[1])
            self.assertIn("--stage", calls[1])
            self.assertIn("--with-notes", calls[2])
            self.assertNotIn("--enable-dangerous-nonconforming-svg-export", calls[2])
            self.assertTrue(calls[3][1].endswith("pptx_delivery_check.py"))


if __name__ == "__main__":
    unittest.main()
