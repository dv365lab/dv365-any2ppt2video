"""Layout behaviour of the desktop window: fit, wheel scrolling, folding and remembered choices."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop_gui import DesktopApp, PERSISTED_FIELDS


def make_app(geometry="1120x870"):
    """A real, laid-out window made fully transparent: Tk computes no geometry for withdrawn ones."""
    import tkinter as tk
    window = tk.Tk()
    window.attributes("-alpha", 0.0)
    with patch("authoring.settings.load_public_settings", return_value={}):
        app = DesktopApp(window)
    window.geometry(geometry)
    window.update_idletasks()
    window.update()
    return window, app


def close(window, app):
    app.closed = True
    window.destroy()


class WheelScrollingTests(unittest.TestCase):
    def setUp(self):
        self.window, self.app = make_app("1000x560")
        self.app.tabs.select(2)
        self.app.material_settings_open.set(True)
        self.app.toggle_material_settings()
        self.app.material_canvas.yview_moveto(0)
        self.window.update()

    def tearDown(self):
        close(self.window, self.app)

    def wheel(self, widget, delta=-120):
        widget.event_generate("<MouseWheel>", delta=delta)
        self.window.update()

    def test_wheel_over_a_dropdown_scrolls_the_form_and_never_changes_the_choice(self):
        canvas = self.app.material_canvas
        stage = self.app.material_rows["stage"][1]
        self.assertLess(canvas.yview()[1], 1.0)
        before = self.app.fields["materials"]["stage"].get()
        self.wheel(stage)
        self.assertGreater(canvas.yview()[0], 0.0)
        self.assertEqual(self.app.fields["materials"]["stage"].get(), before)
        self.wheel(stage, delta=120)
        self.assertEqual(canvas.yview()[0], 0.0)
        self.assertEqual(self.app.fields["materials"]["stage"].get(), before)

    def test_wheel_over_entries_labels_and_section_frames_scrolls_the_form(self):
        canvas = self.app.material_canvas
        entry, label = self.app.material_rows["topic"][1], self.app.material_rows["topic"][0]
        for widget in (entry, label, entry.master):
            with self.subTest(widget=widget.winfo_class()):
                canvas.yview_moveto(0)
                self.wheel(widget)
                self.assertGreater(canvas.yview()[0], 0.0)

    def test_source_list_and_log_keep_their_own_wheel(self):
        canvas = self.app.material_canvas
        self.wheel(self.app.material_list)
        self.assertEqual(canvas.yview()[0], 0.0)
        self.wheel(self.app.log)
        self.assertEqual(canvas.yview()[0], 0.0)

    def test_dropdowns_outside_the_form_are_not_changed_by_the_wheel(self):
        self.app.open_model_settings()
        self.window.update()
        provider = self.app.material_rows["provider"][1]
        before = provider.get()
        self.wheel(provider)
        self.assertEqual(provider.get(), before)
        self.app.model_dialog.withdraw()


class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.window, self.app = make_app()

    def tearDown(self):
        close(self.window, self.app)

    def test_default_pages_fit_without_scrolling_and_the_log_keeps_room(self):
        for index, canvas in enumerate((self.app.convert_canvas, self.app.avatar_canvas, self.app.material_canvas)):
            with self.subTest(tab=index):
                self.app.tabs.select(index)
                self.window.update()
                self.assertLessEqual(canvas.bbox("all")[3], canvas.winfo_height())
        self.assertGreaterEqual(self.app.log_frame.winfo_height(), 110)
        self.assertEqual(self.app.start_button.winfo_manager(), "pack")

    def test_actions_and_log_follow_the_form_with_no_gap(self):
        """Settings take their natural height; actions sit right under them; the log takes the rest."""
        self.window.geometry("1120x1400")
        for index, canvas in enumerate((self.app.convert_canvas, self.app.avatar_canvas, self.app.material_canvas)):
            with self.subTest(tab=index):
                self.app.tabs.select(index)
                self.window.update()
                self.assertEqual(canvas.winfo_height(), self.app.form_panels[canvas].winfo_reqheight())
                bar, log = self.app.action_bar, self.app.log_frame
                tabs_bottom = self.app.tabs.winfo_rooty() + self.app.tabs.winfo_height()
                self.assertLessEqual(bar.winfo_rooty() - tabs_bottom, 16)
                self.assertLessEqual(log.winfo_rooty() - (bar.winfo_rooty() + bar.winfo_height()), 16)
                shell = self.app.shell
                self.assertGreater(log.winfo_height(), shell.winfo_height() // 3)
        self.app.more_open["convert"].set(True)
        self.app.tabs.select(0)
        self.app.toggle_more("convert")
        self.window.update()
        self.assertEqual(self.app.convert_canvas.winfo_height(),
                         self.app.form_panels[self.app.convert_canvas].winfo_reqheight())

    def test_a_short_window_shrinks_the_form_not_the_actions_or_the_log(self):
        self.window.geometry("1120x600")
        self.app.tabs.select(2)
        self.window.update()
        self.window.update()
        canvas = self.app.material_canvas
        self.assertLess(canvas.winfo_height(), self.app.form_panels[canvas].winfo_reqheight())
        self.assertLess(canvas.yview()[1], 1.0)
        self.assertGreaterEqual(self.app.log_frame.winfo_height(), 140)
        bottom = self.app.log_frame.winfo_rooty() + self.app.log_frame.winfo_height()
        self.assertLessEqual(bottom, self.app.shell.winfo_rooty() + self.app.shell.winfo_height())

    def test_rarely_used_settings_are_folded_but_still_sent(self):
        for mode, key in (("convert", "render"), ("convert", "bgm"), ("avatar", "video_encoder"),
                          ("materials", "build")):
            with self.subTest(mode=mode, key=key):
                section = self.app.more_sections[mode]
                self.assertFalse(section.grid_info())
                self.app.more_open[mode].set(True)
                self.app.toggle_more(mode)
                self.assertTrue(section.grid_info())
                self.app.more_open[mode].set(False)
                self.app.toggle_more(mode)
        self.assertIn("render", self.app.fields["convert"])

    def test_avatar_sections_follow_the_selected_stage(self):
        convert = self.app.fields["convert"]
        self.assertFalse(self.app.convert_avatar_section.grid_info())
        convert["stage"].set("生成 PPT 和配音视频并添加对口型数字人")
        self.assertTrue(self.app.convert_avatar_section.grid_info())
        convert["dry_run"].set(True)
        self.assertFalse(self.app.convert_avatar_section.grid_info())
        convert["dry_run"].set(False)
        convert["stage"].set("生成 PPT 和配音视频")
        materials = self.app.fields["materials"]
        self.assertFalse(self.app.material_avatar_section.grid_info())
        materials["stage"].set("生成视频并添加对口型数字人")
        self.assertTrue(self.app.material_avatar_section.grid_info())
        materials["stage"].set("生成 PPT 和配音视频")

    def test_non_empty_advanced_flags_are_never_hidden(self):
        self.assertFalse(self.app.advanced_row.winfo_manager())
        self.app.advanced.set("--max-source-chars 120000")
        self.assertEqual(self.app.advanced_row.winfo_manager(), "grid")
        self.app.advanced_open.set(False)
        self.app.toggle_advanced()
        self.assertEqual(self.app.advanced_row.winfo_manager(), "grid")
        self.app.advanced.set("")
        self.app.advanced_open.set(False)
        self.app.toggle_advanced()
        self.assertFalse(self.app.advanced_row.winfo_manager())

    def test_clear_log(self):
        self.app.append("一行日志\n")
        self.app.clear_log()
        self.assertEqual(self.app.log.get("1.0", "end").strip(), "")


class PreferenceTests(unittest.TestCase):
    def test_reusable_choices_round_trip_and_one_off_values_start_fresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gui.json"
            window, app = make_app()
            try:
                app.load_preferences(path)
                convert, materials = app.fields["convert"], app.fields["materials"]
                convert["workers"].set("8")
                convert["tts"].set("edge")
                convert["voice"].set("晓晓 · 女声 · 普通话 [zh-CN-XiaoxiaoNeural]")
                convert["subtitles"].set(False)
                convert["dry_run"].set(True)
                convert["input"].set("F:/old/deck.pptx")
                convert["output"].set("F:/old/video.mp4")
                materials["notes_mode"].set("按页内容自适应")
                materials["outline_detail"].set("简洁概览")
                app.more_open["convert"].set(True)
                app.toggle_more("convert")
                app.tabs.select(2)
                app.save_preferences()
            finally:
                close(window, app)
            saved = json.loads(path.read_text(encoding="utf-8"))
            for mode, values in saved["fields"].items():
                self.assertLessEqual(set(values), set(PERSISTED_FIELDS[mode]))
            self.assertNotIn("api_key", json.dumps(saved))
            window, app = make_app()
            try:
                app.load_preferences(path)
                convert, materials = app.fields["convert"], app.fields["materials"]
                self.assertEqual(convert["workers"].get(), "8")
                self.assertIn("zh-CN-XiaoxiaoNeural", convert["voice"].get())
                self.assertFalse(convert["subtitles"].get())
                self.assertFalse(convert["dry_run"].get())
                self.assertEqual(convert["input"].get(), "")
                self.assertEqual(convert["output"].get(), "")
                self.assertEqual(materials["notes_mode"].get(), "按页内容自适应")
                self.assertTrue(app.material_rows["notes_words"][1].instate(["disabled"]))
                self.assertEqual(materials["outline_detail"].get(), "简洁概览")
                self.assertTrue(app.more_sections["convert"].grid_info())
                self.assertEqual(app.mode(), "materials")
            finally:
                close(window, app)

    def test_stale_invalid_or_corrupt_preferences_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gui.json"
            path.write_text(json.dumps({"fields": {
                "convert": {"stage": "已删除的阶段", "workers": 8, "subtitles": "yes", "input": "F:/x.pptx",
                            "notes_words": "500"},
                "unknown": {"stage": "x"}}, "more": {"convert": "yes"}, "size": [5, 5],
                "log_height": 5, "tab": "missing"}), encoding="utf-8")
            window, app = make_app()
            try:
                app.load_preferences(path)
                convert = app.fields["convert"]
                self.assertEqual(convert["stage"].get(), "生成 PPT 和配音视频")
                self.assertEqual(convert["workers"].get(), "1")
                self.assertTrue(convert["subtitles"].get())
                self.assertEqual(convert["input"].get(), "")
                self.assertEqual(convert["notes_words"].get(), "500")
                self.assertFalse(app.more_sections["convert"].grid_info())
                path.write_text("{not json", encoding="utf-8")
                app.load_preferences(path)
                self.assertEqual(app.preferences_path, path)
            finally:
                close(window, app)

    def test_without_a_preferences_path_nothing_is_written(self):
        window, app = make_app()
        try:
            with patch("desktop_gui.os.replace") as replace:
                app.save_preferences()
            replace.assert_not_called()
        finally:
            close(window, app)

    def test_closing_the_window_saves_preferences(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "gui.json"
            window, app = make_app()
            app.load_preferences(path)
            app.fields["convert"]["workers"].set("4")
            app.close()
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["fields"]["convert"]["workers"], "4")


if __name__ == "__main__":
    unittest.main()
