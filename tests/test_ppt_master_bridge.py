import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ppt_master_bridge import prepare_deck, select_deck, export_command


class MasterBridgeTests(unittest.TestCase):
    def test_ambiguous_exports_require_explicit_choice(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "exports").mkdir()
            (project / "exports" / "one.pptx").touch()
            self.assertEqual(select_deck(project).name, "one.pptx")
            (project / "exports" / "two.pptx").touch()
            with self.assertRaisesRegex(ValueError, "多个"):
                select_deck(project)
            self.assertEqual(select_deck(project, "exports/two.pptx").name, "two.pptx")

    def test_missing_export_is_not_silently_generated(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "导出"):
                select_deck(Path(tmp))

    def test_export_preserves_notes_and_validation_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root / "skills/ppt-master/scripts"
            scripts.mkdir(parents=True)
            (scripts / "svg_to_pptx.py").touch()
            command = export_command(root, root / "snapshot", root / "out.pptx", quick=True)
            self.assertIn("--with-notes", command)
            self.assertIn("--quick-generate", command)
            self.assertNotIn("--enable-dangerous-nonconforming-svg-export", command)

    def test_relative_python_path_resolves_before_snapshot_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root / "skills/ppt-master/scripts"
            scripts.mkdir(parents=True)
            (scripts / "svg_to_pptx.py").touch()
            command = export_command(root, root / "snapshot", root / "out.pptx", python=Path("env space/python.exe"))
            self.assertEqual(Path(command[0]), Path("env space/python.exe").resolve())

    def test_deck_must_belong_to_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "source"
            project.mkdir()
            outside = Path(tmp) / "outside.pptx"
            outside.touch()
            with self.assertRaises(ValueError):
                select_deck(project, outside)

    def test_existing_export_is_copied_without_mutating_source(self):
        from pptx import Presentation
        with tempfile.TemporaryDirectory(prefix="bridge 中文 ") as tmp:
            base = Path(tmp)
            source = base / "源 项目"
            (source / "exports").mkdir(parents=True)
            path = source / "exports" / "课程 成品.pptx"
            presentation = Presentation()
            slide = presentation.slides.add_slide(presentation.slide_layouts[6])
            slide.notes_slide.notes_text_frame.text = "本页口播 [next] 第二步"
            presentation.save(path)
            before = path.read_bytes()
            output = prepare_deck(source, base / "导入 路径")
            self.assertEqual(output.read_bytes(), before)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(Presentation(output).slides[0].notes_slide.notes_text_frame.text, "本页口播 [next] 第二步")

    def test_target_hardlink_cannot_overwrite_another_source_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            project, destination = base / "source", base / "destination"
            (project / "exports").mkdir(parents=True)
            destination.mkdir()
            (project / "exports" / "deck.pptx").write_bytes(b"new export")
            protected = project / "other.pptx"
            protected.write_bytes(b"preserve original")
            os.link(protected, destination / "deck.pptx")
            prepare_deck(project, destination)
            self.assertEqual(protected.read_bytes(), b"preserve original")

    def test_export_uses_snapshot_cwd_and_disables_upstream_bytecode_writes(self):
        with tempfile.TemporaryDirectory(prefix="bridge 中文 ") as tmp:
            base = Path(tmp)
            project, destination, master = base / "源 项目", base / "destination", base / "master"
            project.mkdir()
            (project / "source.svg").write_text("source", encoding="utf-8")
            scripts = master / "skills/ppt-master/scripts"
            scripts.mkdir(parents=True)
            (scripts / "svg_to_pptx.py").touch()
            observed = {}
            def fake_run(command, **kwargs):
                snapshot = Path(command[command.index("-o") - 1])
                observed.update(snapshot=snapshot, kwargs=kwargs)
                self.assertNotEqual(snapshot, project)
                (snapshot / "source.svg").write_text("modified snapshot", encoding="utf-8")
                Path(command[command.index("-o") + 1]).write_bytes(b"pptx")
            with patch("ppt_master_bridge.subprocess.run", side_effect=fake_run):
                output = prepare_deck(project, destination, export=True, master_root=master)
            self.assertEqual((project / "source.svg").read_text(), "source")
            self.assertEqual(output.read_bytes(), b"pptx")
            self.assertEqual(observed["kwargs"].get("cwd"), observed["snapshot"])
            self.assertEqual(observed["kwargs"].get("env", {}).get("PYTHONDONTWRITEBYTECODE"), "1")


if __name__ == "__main__":
    unittest.main()
