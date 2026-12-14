"""Tk folder chooser that previews both files and subdirectories."""

import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk


def _read_directory(path, results, cancelled, confirm):
    """Perform potentially slow network/drive I/O without touching Tk."""
    entries = []
    try:
        with os.scandir(path) as scan:
            if not confirm:
                for entry in scan:
                    if cancelled.is_set():
                        return
                    try:
                        is_dir = entry.is_dir()
                    except OSError:
                        is_dir = False
                    entries.append((entry.name, is_dir))
                entries.sort(key=lambda item: (not item[1], item[0].casefold()))
    except (OSError, ValueError) as exc:
        results.put((entries, str(exc)))
        return
    results.put((entries, None))


class FolderPicker(tk.Toplevel):
    def __init__(self, parent, *, title, initialdir=None, allow_create=False):
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        if parent.winfo_viewable():
            self.transient(parent.winfo_toplevel())
        self.result = ""
        self.current = Path.cwd()
        self._timer = None
        self._cancelled = None
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        bar = ttk.Frame(self, padding=(12, 12, 12, 6))
        bar.grid(row=0, column=0, sticky="ew")
        bar.columnconfigure(1, weight=1)
        ttk.Label(bar, text="位置").grid(row=0, column=0, padx=(0, 8))
        home = Path.home()
        places = [str(home)]
        places.extend(str(home / name) for name in ("Desktop", "Downloads", "Documents")
                      if (home / name).is_dir())
        if hasattr(os, "listdrives"):
            try:
                places.extend(os.listdrives())
            except OSError:
                pass
        self.address = tk.StringVar(self)
        self.addr = ttk.Combobox(bar, textvariable=self.address, values=places)
        self.addr.grid(row=0, column=1, sticky="ew")
        self.addr.bind("<Return>", self._go_address)
        self.addr.bind("<<ComboboxSelected>>", self._go_address)
        ttk.Button(bar, text="前往", command=self._go_address).grid(row=0, column=2, padx=4)
        self.up_button = ttk.Button(bar, text="上一级", command=self._up)
        self.up_button.grid(row=0, column=3)

        listing = ttk.Frame(self, padding=(12, 0))
        listing.grid(row=1, column=0, sticky="nsew")
        listing.columnconfigure(0, weight=1)
        listing.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(listing, columns=("name", "type"), show="headings",
                                 height=12, selectmode="browse")
        self.tree.heading("name", text="名称", anchor="w")
        self.tree.heading("type", text="类型", anchor="w")
        self.tree.column("name", width=390, minwidth=120)
        self.tree.column("type", width=110, minwidth=68, stretch=False)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(listing, orient="vertical", command=self.tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind("<Double-Button-1>", self._double_click)
        self.tree.bind("<Return>", self._open_selected)
        self.tree.bind("<BackSpace>", self._up)
        self.bind("<Alt-Up>", self._up)

        self.status = tk.StringVar(self)
        ttk.Label(self, textvariable=self.status, wraplength=520).grid(
            row=2, column=0, sticky="ew", padx=12, pady=(6, 0))
        actions = ttk.Frame(self, padding=(12, 8, 12, 12))
        actions.grid(row=3, column=0, sticky="ew")
        actions.columnconfigure(1, weight=1)
        if allow_create:
            self.new_button = ttk.Button(actions, text="新建文件夹", command=self._new_folder)
            self.new_button.grid(row=0, column=0, sticky="w")
        self.accept_button = ttk.Button(actions, text="选择此文件夹", command=self._accept)
        self.accept_button.grid(row=0, column=2, padx=(0, 6))
        self.tree.bind("<<TreeviewSelect>>", self._update_accept)
        self.address.trace_add("write", self._update_accept)
        ttk.Button(actions, text="取消", command=self.destroy).grid(row=0, column=3)
        self.bind("<Escape>", lambda event: self.destroy())
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        self._load(initialdir or Path.home())
        self.tk.call("tk::PlaceWindow", self._w, "widget", parent.winfo_toplevel())
        self.deiconify()
        self.tree.focus_set()

    def _go_address(self, _event=None):
        self._load(self.addr.get())
        return "break"

    def _up(self, _event=None):
        self._load(self.current.parent)
        return "break"

    def _double_click(self, event):
        self._open_row(self.tree.identify_row(event.y))
        return "break"

    def _open_selected(self, _event):
        rows = self.tree.selection()
        if rows:
            self._open_row(rows[0])
        return "break"

    def _open_row(self, row):
        if row and self.tree.tag_has("directory", row):
            self._load(self.current / self.tree.set(row, "name"))

    def _accept(self):
        self._load(self._selected_folder() or self.addr.get(), confirm=True)

    def _selected_folder(self):
        if self.addr.get() == str(self.current):
            rows = self.tree.selection()
            if rows and self.tree.tag_has("directory", rows[0]):
                return self.current / self.tree.set(rows[0], "name")
        return None

    def _update_accept(self, *_args):
        text = "选择所选文件夹" if self._selected_folder() else "选择此文件夹"
        self.accept_button.configure(text=text)

    def _stop_loading(self):
        if self._cancelled is not None:
            self._cancelled.set()
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None

    def _load(self, value, *, confirm=False):
        self._stop_loading()
        if isinstance(value, str):
            value = value.strip().strip('"')
        if not value:
            self.status.set("请输入文件夹路径。")
            return
        try:
            path = Path(os.path.abspath(self.current / Path(value).expanduser()))
        except (ValueError, OSError, RuntimeError) as exc:
            self.status.set(f"无法打开文件夹：{exc}")
            return
        self.current = path
        self.addr.set(str(path))
        self.up_button.state(["disabled"] if path == path.parent else ["!disabled"])
        self.tree.delete(*self.tree.get_children())
        self._update_accept()
        self.status.set("正在读取文件夹…")
        results = queue.SimpleQueue()
        self._cancelled = threading.Event()
        threading.Thread(target=_read_directory,
                         args=(path, results, self._cancelled, confirm), daemon=True).start()

        def receive():
            self._timer = None
            try:
                entries, error = results.get_nowait()
            except queue.Empty:
                self._timer = self.after(40, receive)
                return
            if error:
                self.status.set(f"无法读取文件夹：{error}")
            elif confirm:
                if self.addr.get() == str(path):
                    self.result = str(path)
                    self.destroy()
                else:
                    self._go_address()
            else:
                self._display(entries)

        self._timer = self.after(15, receive)

    def _display(self, entries):
        folders = sum(is_dir for _, is_dir in entries)
        summary = f"{folders} 个文件夹，{len(entries) - folders} 个文件"
        if folders:
            summary += " · 双击文件夹可查看内容"
        self.status.set(summary if entries else "此文件夹为空。")

        def insert_chunk(start=0):
            self._timer = None
            for name, is_dir in entries[start:start + 250]:
                kind = "文件夹" if is_dir else (Path(name).suffix[1:].upper() + " 文件").strip()
                self.tree.insert("", "end", values=(name, kind),
                                 tags=("directory",) if is_dir else ())
            if start + 250 < len(entries):
                self._timer = self.after(1, insert_chunk, start + 250)

        insert_chunk()

    def _new_folder(self):
        name = simpledialog.askstring("新建文件夹", "文件夹名称", parent=self)
        if not name:
            return
        name = name.strip()
        if not name or Path(name).name != name or name in (".", ".."):
            messagebox.showerror("无法新建文件夹", "请输入单个文件夹名称。", parent=self)
            return
        try:
            where = self.addr.get().strip().strip('"')
            if not where:
                raise ValueError("请输入文件夹路径。")
            folder = self.current / Path(where).expanduser() / name
            folder.mkdir()
        except (OSError, ValueError, RuntimeError) as exc:
            messagebox.showerror("无法新建文件夹", str(exc), parent=self)
            return
        self._load(folder)

    def destroy(self):
        self._stop_loading()
        super().destroy()


def choose_folder(parent, *, title, initialdir=None, allow_create=False):
    """Return the confirmed absolute directory path, or an empty string on cancel."""
    previous_grab = parent.grab_current()
    picker = FolderPicker(parent, title=title, initialdir=initialdir, allow_create=allow_create)
    picker.grab_set()
    try:
        parent.wait_window(picker)
    finally:
        if previous_grab is not None and previous_grab.winfo_exists():
            previous_grab.grab_set()
    return picker.result
