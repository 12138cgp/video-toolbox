"""Drive the packaged update dialog using local release fixtures."""
import queue
import sys
import time
import tkinter as tk
import unittest
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import update_ui
from update_release import ReleaseUpdate


class DialogTests(unittest.TestCase):
    def setUp(self):
        self.app = tk.Tk()
        self.addCleanup(self.app.destroy)
        self.app.worker = None
        self.exited = False
        def close():
            self.exited = True
        self.app._on_close = close
        self.release = ReleaseUpdate(version="1.3.1", notes="测试更新", size=10,
                                     asset_name="video-toolbox-windows-x64.exe", sha256="0" * 64)
        self.enterContext(patch.object(sys, "frozen", True, create=True))

    def until(self, condition):
        end = time.monotonic() + 5
        while not condition():
            self.assertLess(time.monotonic(), end, "update window timed out")
            self.app.update()
            time.sleep(0.01)

    def show(self):
        self.enterContext(patch.object(update_ui, "check_update", return_value=self.release))
        dialog = update_ui.UpdateWindow(self.app, "Beta 1.3.0")
        self.until(lambda: dialog.update_info is not None)
        return dialog

    def test_long_notes_keep_confirmation_and_last_line_accessible(self):
        self.release = replace(self.release, notes=("本次更新包含以下功能。\n" * 200) + "最后一行")
        dialog = self.show()
        self.app.update()
        self.assertTrue(dialog.action.winfo_ismapped())
        self.assertLess(dialog.action.winfo_rooty() + dialog.action.winfo_height(),
                        dialog.winfo_screenheight())
        dialog.notes.yview_moveto(1)
        self.app.update()
        self.assertTrue(dialog.notes.get("1.0", "end-1c").endswith("最后一行"))
        self.assertEqual(dialog.notes.yview()[1], 1.0)
        dialog.close()

    def test_install_then_restart(self):
        def download(release, directory, *, cancel_event, progress):
            target = directory / release.asset_name
            target.write_bytes(b"test")
            progress(10, 10)
            return target
        self.enterContext(patch.object(update_ui, "download_update", side_effect=download))
        def install(file, *, exe, flavor):
            self.assertEqual(file.read_bytes(), b"test")
            self.assertEqual(flavor, "onefile")
        installer = self.enterContext(patch.object(update_ui, "install_update", side_effect=install))
        dialog = self.show()
        dialog.action.invoke()
        self.until(lambda: self.exited)
        installer.assert_called_once()

    def test_failed_download_leaves_application_running(self):
        self.enterContext(patch.object(update_ui, "download_update", side_effect=OSError("离线")))
        installer = self.enterContext(patch.object(update_ui, "install_update"))
        dialog = self.show()
        dialog.action.invoke()
        self.until(lambda: "离线" in dialog.status.get())
        installer.assert_not_called()
        self.assertFalse(self.exited)
        dialog.close()

    def test_cancel_before_install(self):
        started = queue.Queue()
        def download(update, directory, *, cancel_event, progress):
            started.put(True)
            cancel_event.wait(3)
            raise OSError("已取消")
        self.enterContext(patch.object(update_ui, "download_update", side_effect=download))
        installer = self.enterContext(patch.object(update_ui, "install_update"))
        dialog = self.show()
        dialog.action.invoke()
        self.until(lambda: not started.empty())
        dialog.close()
        self.assertTrue(dialog.cancel_event.is_set())
        installer.assert_not_called()
        self.assertFalse(self.exited)


if __name__ == "__main__":
    unittest.main()
