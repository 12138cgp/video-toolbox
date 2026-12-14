# -*- coding: utf-8 -*-
"""Exercise the modal folder picker with actual Tk widgets and directory entries."""
import sys
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import folder_picker as fp


class FolderPickerTests(unittest.TestCase):
    def setUp(self):
        work = ROOT / "tests" / ".work"
        work.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.child = self.folder / "分集 素材"
        self.child.mkdir()
        self.video = self.folder / "第一集 EP01.mp4"
        self.video.touch()
        (self.child / "EP02.mov").touch()
        self.root = tk.Tk()
        self.root.geometry("180x80")
        self.root.update()
        self.addCleanup(self.root.destroy)

    def wait_until(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate():
            self.assertLess(time.monotonic(), deadline, "Timed out waiting for folder picker")
            self.root.update()
            time.sleep(0.01)

    def rows(self, dialog):
        return {dialog.tree.item(i, "values")[0]: i for i in dialog.tree.get_children()}

    def choose(self, interact, *, allow_create=False):
        failures = []

        def abort(exc):
            failures.append(exc)
            for widget in self.root.winfo_children():
                if isinstance(widget, fp.FolderPicker):
                    widget.destroy()

        def drive():
            try:
                dialog = next(w for w in self.root.winfo_children() if isinstance(w, fp.FolderPicker))
                self.wait_until(lambda: self.video.name in self.rows(dialog))
                interact(dialog)
            except Exception as exc:
                abort(exc)

        # A disabled or miswired confirmation must fail the test, not leave it waiting for input.
        timeout = self.root.after(8000, lambda: abort(AssertionError("Picker stayed open")))
        action = self.root.after(20, drive)
        try:
            result = fp.choose_folder(self.root, title="选择视频文件夹", initialdir=self.folder,
                                      allow_create=allow_create)
        finally:
            self.root.after_cancel(timeout)
            self.root.after_cancel(action)
        if failures:
            raise failures[0]
        return result

    def test_files_are_visible_and_selecting_a_file_confirms_its_folder(self):
        def interact(dialog):
            rows = self.rows(dialog)
            self.assertIn(self.child.name, rows)
            self.assertNotIn("EP02.mov", rows)
            dialog.tree.selection_set(rows[self.video.name])
            dialog.accept_button.invoke()

        self.assertEqual(Path(self.choose(interact)), self.folder)

    def test_selected_subfolder_and_edited_address(self):
        edited = self.folder / "其他位置"
        edited.mkdir()
        for type_address, expected in ((False, self.child), (True, edited)):
            with self.subTest(type_address=type_address):
                def interact(dialog):
                    row = self.rows(dialog)[self.child.name]
                    x, y, width, height = dialog.tree.bbox(row, "name")
                    for event in ("<ButtonPress-1>", "<ButtonRelease-1>"):
                        dialog.tree.event_generate(event, x=x + width // 2, y=y + height // 2)
                    dialog.update()
                    self.assertEqual(dialog.tree.selection(), (row,))
                    if type_address:
                        dialog.addr.set(str(edited))
                    dialog.accept_button.invoke()

                self.assertEqual(Path(self.choose(interact)), expected)

    def test_navigate_into_child_and_back_then_cancel(self):
        def interact(dialog):
            item = self.rows(dialog)[self.child.name]
            dialog.tree.selection_set(item)
            dialog.tree.focus(item)
            dialog.tree.focus_force()
            dialog.tree.event_generate("<Return>")
            self.wait_until(lambda: "EP02.mov" in self.rows(dialog))
            self.assertNotIn(self.video.name, self.rows(dialog))
            dialog.up_button.invoke()
            self.wait_until(lambda: self.video.name in self.rows(dialog))
            dialog.event_generate("<Escape>")
            self.assertFalse(dialog.winfo_exists())

        self.assertFalse(self.choose(interact))

    def test_confirm_edited_path_to_empty_folder(self):
        empty = self.folder / "空目录"
        empty.mkdir()

        def interact(dialog):
            dialog.addr.set(str(empty))
            dialog.accept_button.invoke()

        self.assertEqual(Path(self.choose(interact)), empty)

    def test_typed_video_path_is_rejected_and_picker_recovers(self):
        def interact(dialog):
            dialog.addr.set(str(self.video))
            dialog.accept_button.invoke()
            self.wait_until(lambda: "无法读取" in dialog.status.get())
            dialog.addr.set(str(self.child))
            dialog.addr.focus_force()
            dialog.addr.event_generate("<Return>")
            self.wait_until(lambda: "EP02.mov" in self.rows(dialog))
            self.assertEqual(len(self.rows(dialog)), 1)
            dialog.accept_button.invoke()

        self.assertEqual(Path(self.choose(interact)), self.child)

    def test_create_and_confirm_output_folder(self):
        dest = self.folder / "交付"

        def interact(dialog):
            with patch.object(fp.simpledialog, "askstring", return_value=dest.name):
                dialog.new_button.invoke()
            self.wait_until(lambda: Path(dialog.addr.get()) == dest and
                            not dialog.accept_button.instate(["disabled"]))
            dialog.accept_button.invoke()

        self.assertEqual(Path(self.choose(interact, allow_create=True)), dest)
        self.assertTrue(dest.is_dir())


if __name__ == "__main__":
    unittest.main(verbosity=2)
