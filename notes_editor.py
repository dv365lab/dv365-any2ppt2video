"""Small page-by-page Notes editor; saves only Notes through the package backend."""
from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText


def read_ppt_notes(path):
    from authoring.ppt_notes import read_ppt_notes as read
    return read(path)


def save_ppt_notes(path, edits, output=None):
    from authoring.ppt_notes import save_ppt_notes as save
    return save(path, edits, output=output)


class NotesEditor:
    def __init__(self, parent, source, *, on_continue=None):
        self.source = Path(source).expanduser().resolve()
        self.records = read_ppt_notes(self.source)
        if not self.records:
            raise ValueError('PPT 中没有可编辑的页面')
        self.pending = {record['index']: record['notes'] for record in self.records}
        self.saved = dict(self.pending)
        self.current = None
        self.loading = False
        self.on_continue = on_continue
        self.window = tk.Toplevel(parent)
        self.window.title('编辑逐页备注 — ' + self.source.name)
        self.window.geometry('940x660')
        self.window.minsize(760, 540)
        self.window.transient(parent)
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        shell = ttk.Frame(self.window, padding=14)
        shell.pack(fill='both', expand=True)
        ttk.Label(shell, text='逐页编辑讲稿', font=('Microsoft YaHei UI', 15, 'bold')).pack(anchor='w')
        ttk.Label(shell, text='切换页面保留未保存文字。继续生成视频时使用这些 Notes，不重新调用模型覆盖。',
                  wraplength=880).pack(anchor='w', pady=(4, 10))
        pane = ttk.Panedwindow(shell, orient='horizontal')
        pane.pack(fill='both', expand=True)
        left, right = ttk.Frame(pane), ttk.Frame(pane)
        pane.add(left, weight=1); pane.add(right, weight=3)
        self.pages = tk.Listbox(left, width=28, exportselection=False)
        scroll = ttk.Scrollbar(left, command=self.pages.yview)
        self.pages.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.pages.pack(fill='both', expand=True)
        for record in self.records:
            self.pages.insert('end', f"{record['index']:02d}  {record['title']}" + ('（隐藏页）' if record.get('hidden') else ''))
        self.title = tk.StringVar()
        ttk.Label(right, textvariable=self.title, wraplength=650).pack(anchor='w', padx=(10, 0), pady=(0, 6))
        self.text = ScrolledText(right, wrap='word', undo=True, font=('Microsoft YaHei UI', 11))
        self.text.pack(fill='both', expand=True, padx=(10, 0))
        self.text.bind('<<Modified>>', self.changed)
        self.pages.bind('<<ListboxSelect>>', self.select_page)
        self.status = tk.StringVar()
        ttk.Label(shell, textvariable=self.status, foreground='#4b5563').pack(anchor='w', pady=(8, 4))
        buttons = ttk.Frame(shell)
        buttons.pack(fill='x')
        ttk.Button(buttons, text='保存到当前 PPT', command=self.save).pack(side='left')
        ttk.Button(buttons, text='另存 PPT…', command=self.save_as).pack(side='left', padx=8)
        ttk.Button(buttons, text='保存并继续生成视频', command=self.save_and_continue,
                   state='normal' if on_continue else 'disabled').pack(side='left')
        ttk.Button(buttons, text='关闭', command=self.close).pack(side='right')
        self.pages.selection_set(0)
        self.select_page()

    def capture_current(self):
        if self.current is not None and not self.loading:
            self.pending[self.current] = self.text.get('1.0', 'end-1c')

    def changed(self, _event=None):
        if self.text.edit_modified():
            if not self.loading:
                self.capture_current()
                self.refresh_status()
            self.text.edit_modified(False)

    def refresh_status(self):
        dirty = sum(self.pending[index] != self.saved[index] for index in self.pending)
        count = len(self.pending.get(self.current, ''))
        self.status.set(f'当前页 {count} 字符；{dirty} 页有未保存修改。' if dirty else f'当前页 {count} 字符；全部已保存。')

    def select_page(self, _event=None):
        selection = self.pages.curselection()
        if not selection:
            return
        self.capture_current()
        record = self.records[selection[0]]
        self.current = record['index']
        self.title.set(f"第 {self.current} 页：{record['title']}")
        self.loading = True
        self.text.delete('1.0', 'end')
        self.text.insert('1.0', self.pending[self.current])
        self.text.edit_reset()
        self.text.edit_modified(False)
        self.loading = False
        self.refresh_status()

    def save(self, output=None):
        self.capture_current()
        edits = {index: text for index, text in self.pending.items() if text != self.saved[index]}
        try:
            result = save_ppt_notes(self.source, edits, output=output)
        except (ValueError, OSError, RuntimeError) as error:
            messagebox.showerror('保存失败', str(error), parent=self.window)
            return None
        self.source = Path(result['pptx']).resolve()
        self.saved = dict(self.pending)
        self.window.title('编辑逐页备注 — ' + self.source.name)
        self.refresh_status()
        self.status.set('已保存：' + str(self.source))
        return result

    def save_as(self):
        target = filedialog.asksaveasfilename(parent=self.window, initialdir=str(self.source.parent),
                                             initialfile=self.source.stem + '_edited.pptx',
                                             defaultextension='.pptx', filetypes=[('PowerPoint', '*.pptx')])
        return self.save(output=target) if target else None

    def save_and_continue(self):
        if not self.on_continue:
            return None
        result = self.save()
        if result is None:
            return None
        path = str(self.source)
        self.window.destroy()
        self.on_continue(path)
        return result

    def close(self):
        self.capture_current()
        if self.pending != self.saved:
            answer = messagebox.askyesnocancel('备注尚未保存', '关闭前保存修改吗？', parent=self.window)
            if answer is None or (answer and self.save() is None):
                return
        self.window.destroy()
