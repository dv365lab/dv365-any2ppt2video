import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import tkinter as tk
from pptx import Presentation

from notes_editor import NotesEditor


class NotesEditorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'editable.pptx'
        deck = Presentation()
        for number in (1, 2):
            page = deck.slides.add_slide(deck.slide_layouts[1])
            page.shapes.title.text = f'第 {number} 页'
            page.notes_slide.notes_text_frame.text = f'原讲稿 {number}'
        deck.save(self.path)
        try:
            self.root = tk.Tk()
            self.root.withdraw()
        except tk.TclError:
            self.skipTest('Tk display unavailable')
        self.addCleanup(self.root.destroy)
        self.editor = NotesEditor(self.root, self.path)

    def set_text(self, text):
        self.editor.text.delete('1.0', 'end')
        self.editor.text.insert('1.0', text)

    def choose(self, number):
        self.editor.pages.selection_clear(0, 'end')
        self.editor.pages.selection_set(number - 1)
        self.editor.select_page()

    def test_switching_pages_keeps_unsaved_text_and_save_updates_both(self):
        self.set_text('第一页人工修改。\n[pause=1.2]')
        self.choose(2)
        self.set_text('第二页人工讲解。')
        self.choose(1)
        self.assertEqual(self.editor.text.get('1.0', 'end-1c'), '第一页人工修改。\n[pause=1.2]')
        result = self.editor.save()
        self.assertEqual(result['edited_pages'], [1, 2])
        saved = Presentation(self.path)
        self.assertEqual(saved.slides[0].notes_slide.notes_text_frame.text, '第一页人工修改。\n[pause=1.2]')
        self.assertEqual(saved.slides[1].notes_slide.notes_text_frame.text, '第二页人工讲解。')

    def test_save_as_preserves_original_and_continue_passes_saved_path(self):
        original = self.path.read_bytes()
        target = Path(self.temp.name) / 'copy.pptx'
        self.set_text('另存后的讲稿')
        result = self.editor.save(output=target)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(Path(result['pptx']), target)
        callback = self.editor.on_continue = Mock()
        self.set_text('继续前最后一次修改')
        self.editor.save_and_continue()
        callback.assert_called_once_with(str(target.resolve()))
        self.assertEqual(Presentation(target).slides[0].notes_slide.notes_text_frame.text, '继续前最后一次修改')

    def test_failed_save_does_not_continue(self):
        self.editor.on_continue = Mock()
        with patch('notes_editor.save_ppt_notes', side_effect=ValueError('file locked')), patch('tkinter.messagebox.showerror'):
            self.assertIsNone(self.editor.save_and_continue())
        self.editor.on_continue.assert_not_called()


if __name__ == '__main__':
    unittest.main()
