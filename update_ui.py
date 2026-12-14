"""Manual GitHub Releases updates for the packaged Windows application."""

import queue
import sys
import tempfile
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import ttk

from update_install import install_update
from update_release import check_update, download_update


class UpdateWindow(tk.Toplevel):
    def __init__(self, app, version):
        super().__init__(app)
        self.app = app
        self.version = version
        self.title("检查更新")
        self.transient(app)
        self.minsize(360, 200)
        self.events = queue.SimpleQueue()
        self.cancel_event = threading.Event()
        self.preparing = False
        self.update_info = None
        self.timer = None
        self.flavor = ("portable" if Path(getattr(sys, "_MEIPASS", ".")).resolve()
                       == (Path(sys.executable).parent / "_internal").resolve() else "onefile")

        box = ttk.Frame(self, padding=16)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text=f"当前版本   {version}").pack(anchor="w")
        self.status = tk.StringVar(value="正在查询 GitHub Releases…")
        ttk.Label(box, textvariable=self.status, wraplength=440).pack(anchor="w", pady=(12, 8))
        self.bar = ttk.Progressbar(box, maximum=100, length=360)
        self.bar.pack(fill="x")
        row = ttk.Frame(box)
        row.pack(side="bottom", fill="x", pady=(10, 0))
        self.notes_panel = ttk.Frame(box)
        self.notes = tk.Text(self.notes_panel, width=48, height=8, wrap="word",
                             font="TkDefaultFont", state="disabled", relief="flat", padx=6, pady=4)
        scroll = ttk.Scrollbar(self.notes_panel, orient="vertical", command=self.notes.yview)
        scroll.pack(side="right", fill="y")
        self.notes.configure(yscrollcommand=scroll.set)
        self.notes.pack(fill="both", expand=True)
        self.action = ttk.Button(row)
        self.close_button = ttk.Button(row, text="关闭", command=self.close)
        self.close_button.pack(side="right")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _e: self.close())
        self.tk.call("tk::PlaceWindow", self._w, "widget", app)
        self.grab_set()
        self._check()
        self.timer = self.after(60, self._poll)

    def _start(self, function, event):
        def work():
            try:
                result = function()
            except Exception as exc:
                self.events.put(("error", str(exc)))
            else:
                self.events.put((event, result))
        threading.Thread(target=work, daemon=True).start()

    def _button(self, text, command):
        self.action.configure(text=text, command=command)
        self.action.pack(side="right", padx=(0, 6), before=self.close_button)

    def _check(self):
        self.action.pack_forget()
        self.notes_panel.pack_forget()
        self.bar.configure(value=0)
        self.status.set("正在查询 GitHub Releases…")
        self._start(lambda: check_update(self.version, self.flavor), "checked")

    def _download(self):
        if self.app.worker and self.app.worker.is_alive():
            self.status.set("当前任务正在处理文件。请等任务结束后再更新。")
            return
        self.action.pack_forget()
        self.status.set("正在下载更新包…")
        self.close_button.configure(text="取消下载")
        info = self.update_info

        def fetch_and_prepare():
            previous_percent = -1
            def progress(received, total):
                nonlocal previous_percent
                percent = received * 100 // total
                if previous_percent != percent:
                    self.events.put(("progress", percent))
                    previous_percent = percent
            with tempfile.TemporaryDirectory(prefix="video-toolbox-download-") as folder:
                asset = download_update(info, Path(folder), cancel_event=self.cancel_event,
                                        progress=progress)
                # Installation begins only after the UI has disabled cancellation.
                ready = threading.Event()
                self.events.put(("prepare", ready))
                while not ready.wait(0.1):
                    if self.cancel_event.is_set():
                        return
                if not self.cancel_event.is_set():
                    install_update(asset, exe=Path(sys.executable), flavor=self.flavor)

        self._start(fetch_and_prepare, "installed")

    def _poll(self):
        self.timer = None
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind == "checked":
                self.update_info = value
                if value is None:
                    self.status.set("当前没有可用的新版本。")
                else:
                    self.status.set(f"可更新到 {value.version}   ·   {value.size / (1024**2):.1f} MB")
                    if value.notes.strip():
                        self.notes.configure(state="normal")
                        self.notes.delete("1.0", "end")
                        self.notes.insert("1.0", value.notes.strip())
                        self.notes.configure(state="disabled")
                        self.notes.yview_moveto(0)
                        self.notes_panel.pack(fill="both", expand=True, pady=(10, 0))
                    if getattr(sys, "frozen", False):
                        self._button("下载并重启更新", self._download)
                    else:
                        self._button("打开发布页", lambda: webbrowser.open(
                            "https://github.com/12138cgp/video-toolbox/releases"))
                    self.tk.call("tk::PlaceWindow", self._w, "widget", self.app)
            elif kind == "progress":
                self.bar.configure(value=value)
                self.status.set(f"正在下载更新包… {value}%")
            elif kind == "prepare":
                self.preparing = True
                self.close_button.state(["disabled"])
                self.status.set("已校验下载包，正在准备重启安装…")
                value.set()
            elif kind == "installed":
                self.destroy()
                self.app._on_close()
                return
            elif kind == "error":
                self.preparing = False
                self.status.set(f"更新未完成。{value}")
                self.close_button.configure(text="关闭")
                self.close_button.state(["!disabled"])
                self._button("重新检查", self._check)
        self.timer = self.after(80, self._poll)

    def close(self):
        if not self.preparing:
            self.destroy()

    def destroy(self):
        self.cancel_event.set()
        if self.timer:
            self.after_cancel(self.timer)
        super().destroy()
