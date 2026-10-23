"""Rendered-deck quality: real font metrics for text fit, installed-font and
PPT Master package checks before a PPTX is published."""
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from pptx import Presentation
from pptx.util import Inches, Pt

from authoring.render import _build_builtin, _delivery_check, _normalize, _set_text, _units, _wrap, render_deck
from authoring.text_metrics import TextMeasure, font_installed, missing_fonts, shape_measure

YAHEI = font_installed("微软雅黑")


def page(title="复位设计", bullets=("复位进入已知状态",)):
    return {"title": title, "layout": "content", "bullets": list(bullets),
            "notes": "这一页解释复位进入已知状态的过程。", "source_refs": ["doc:s1"]}


def text_box(font="微软雅黑", size=18):
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    run = box.text_frame.paragraphs[0].add_run()
    run.text = "占位"
    run.font.name, run.font.size = font, Pt(size)
    frame = box.text_frame
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    return deck, box


def size_for_lines(box, text, lines, measure_em, size=18):
    """Resize a box so `measure_em` wraps `text` to exactly `lines` lines."""
    paragraph = box.text_frame.paragraphs[0]
    paragraph.line_spacing, paragraph.space_after = Pt(size * 1.2), Pt(0)
    box.height = Pt(size * 1.2 * lines)
    return box


@unittest.skipUnless(YAHEI, "Microsoft YaHei is not installed")
class RealFontMeasurementTests(unittest.TestCase):
    def test_localized_and_english_names_measure_the_same_installed_face(self):
        chinese, english = TextMeasure("微软雅黑", "微软雅黑"), TextMeasure("Microsoft YaHei", "Microsoft YaHei")
        self.assertTrue(chinese.measured)
        for text in ("DONE", "AXI_WRITE_ADDRESS", "iiil.,:;", "地址译码：0x1000～0x1FFF"):
            self.assertAlmostEqual(chinese(text), english(text), places=6)
        self.assertEqual(chinese("复位相关证据"), 6.0)
        # Capitals are wider than the historical 0.56 em guess; narrow glyphs narrower.
        self.assertGreater(chinese("DONE"), _units("DONE") * 1.2)
        self.assertLess(chinese("iiil.,:;"), _units("iiil.,:;") * .6)

    def test_bold_runs_use_the_bold_face(self):
        self.assertGreater(TextMeasure("微软雅黑", bold=True)("WRITE DONE"), TextMeasure("微软雅黑")("WRITE DONE"))

    def test_capitals_that_the_estimate_fitted_are_now_reported_as_overflow(self):
        text = "MMIO WRITE DONE AXI IDLE"
        deck, box = text_box()
        real = shape_measure(box, box.text_frame.paragraphs[0].runs[0]._r.rPr)
        self.assertEqual(real.latin, "微软雅黑")
        self.assertGreater(real(text), _units(text))
        box.width = Pt(18 * (real(text) + _units(text)) / 2)
        self.assertEqual(len(_wrap(text, box.width / 12700, 18)), 1)
        self.assertEqual(len(_wrap(text, box.width / 12700, 18, real)), 2)
        size_for_lines(box, text, 1, real)
        with self.assertRaisesRegex(ValueError, "按模板字体 微软雅黑 实测需 2 行"):
            _set_text(box, [text], label="第 1 页正文")

    def test_narrow_text_the_estimate_rejected_now_fits(self):
        text = "rst_n/clk_i/fifo_full/valid"
        deck, box = text_box()
        real = shape_measure(box, box.text_frame.paragraphs[0].runs[0]._r.rPr)
        self.assertLess(real(text), _units(text))
        box.width = Pt(18 * (real(text) + _units(text)) / 2)
        size_for_lines(box, text, 1, real)
        _set_text(box, [text], label="第 1 页正文")
        self.assertEqual(box.text_frame.text, text)


class InstalledFontTests(unittest.TestCase):
    def test_only_fonts_absent_from_this_machine_are_reported_with_pages(self):
        deck, box = text_box(font="Dv365 Missing Face")
        box.text_frame.paragraphs[0].runs[0].text = "Reset 复位"
        second = deck.slides.add_slide(deck.slide_layouts[6])
        other = second.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
        run = other.text_frame.paragraphs[0].add_run()
        run.text, run.font.name = "Clock", "Dv365 Missing Face"
        report = missing_fonts(deck)
        self.assertEqual(report.get("Dv365 Missing Face"), [1, 2])
        if YAHEI:
            box.text_frame.paragraphs[0].runs[0].font.name = "微软雅黑"
            other.text_frame.paragraphs[0].runs[0].font.name = "Microsoft YaHei"
            self.assertNotIn("微软雅黑", missing_fonts(deck))
            self.assertNotIn("Microsoft YaHei", missing_fonts(deck))

    def test_render_reports_missing_fonts_without_blocking_the_deck(self):
        messages = []
        with tempfile.TemporaryDirectory() as tmp, \
                patch("authoring.render.missing_fonts", return_value={"Dv365 Missing Face": [1]}):
            output = render_deck([page()], Path(tmp) / "deck.pptx", build=Path(tmp) / "build", progress=messages.append)
            self.assertTrue(output.is_file())
            report = json.loads((Path(tmp) / "build/deck_quality.json").read_text(encoding="utf-8"))
        self.assertEqual(report["missing_fonts"], {"Dv365 Missing Face": [1]})
        self.assertEqual(report["delivery_check"]["status"], "passed")
        self.assertTrue(any("字体未安装：Dv365 Missing Face" in message for message in messages))


class DeliveryCheckTests(unittest.TestCase):
    def test_a_dangling_relationship_blocks_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good.pptx"
            _build_builtin(_normalize([page()]), "clean").save(good)
            self.assertEqual(_delivery_check(good, print)["status"], "passed")
            broken = Path(tmp) / "broken.pptx"
            with zipfile.ZipFile(good) as source, zipfile.ZipFile(broken, "w", zipfile.ZIP_DEFLATED) as target:
                for item in source.infolist():
                    data = source.read(item.filename)
                    if item.filename == "ppt/slides/_rels/slide1.xml.rels":
                        data = data.replace(b"</Relationships>", b'<Relationship Id="rId99" Type="http://schemas.'
                                            b'openxmlformats.org/officeDocument/2006/relationships/image" '
                                            b'Target="../media/missing.png"/></Relationships>')
                    target.writestr(item, data)
            with self.assertRaisesRegex(RuntimeError, "dangling_internal_relationship"):
                _delivery_check(broken, print)

    def test_failed_audit_leaves_the_previous_deliverable_untouched(self):
        failed = json.dumps({"status": "failed", "errors": [{"code": "zip_integrity", "message": "corrupt"}]}).encode()
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "deck.pptx"
            output.write_bytes(b"previous deliverable")
            with patch("authoring.render.subprocess.run",
                       return_value=subprocess.CompletedProcess([], 1, failed, b"")):
                with self.assertRaisesRegex(RuntimeError, "未覆盖原有文件"):
                    render_deck([page()], output)
            self.assertEqual(output.read_bytes(), b"previous deliverable")

    def test_an_unavailable_checker_warns_but_does_not_block(self):
        messages = []
        with tempfile.TemporaryDirectory() as tmp, patch("authoring.render._DELIVERY_CHECK", Path(tmp) / "absent.py"):
            output = render_deck([page()], Path(tmp) / "deck.pptx", progress=messages.append)
            self.assertTrue(output.is_file())
        self.assertTrue(any("跳过 PPTX 结构检查" in message for message in messages))


if __name__ == "__main__":
    unittest.main()
