# -*- coding: utf-8 -*-
"""Exercise real Tk callbacks, queued preview/results, and shared worker state."""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import video_normalizer as vn


def wait_idle(app, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.update()
        if not app.cg_busy and not (app.worker and app.worker.is_alive()):
            return
        time.sleep(0.02)
    raise AssertionError("worker did not become idle")


def main():
    vn.DPI_SCALE = vn.enable_dpi_awareness()
    vn.scale_spacing()
    work = ROOT / "tests" / ".work"
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="concat-ui-", dir=work) as temporary:
        folder = Path(temporary) / "分集"
        folder.mkdir()
        for number, color in ((10, "blue"), (2, "green"), (1, "red")):
            subprocess.run([vn.find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error",
                            "-f", "lavfi", "-i", f"color={color}:s=160x90:r=24:d=0.5",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(folder / f"EP{number}.mp4")],
                           check=True, creationflags=vn.CREATE_NO_WINDOW)
        errors = []

        def config(app):
            app.cfg = dict(vn.DEFAULT_CONFIG, guide_seen=True)
            app._pending_log = []

        with patch.object(vn.App, "load_config", config), \
             patch.object(vn.App, "_detect_nvenc_safe", lambda self: None), \
             patch.object(vn.messagebox, "showwarning", lambda *args: errors.append(args)), \
             patch.object(vn.messagebox, "showerror", lambda *args: errors.append(args)):
            app = vn.App()
            app._show_page("concat")
            app.update()
            for widget in app.cg_inputs:
                assert widget.winfo_ismapped()
                assert widget.winfo_rootx() + widget.winfo_width() <= app.winfo_rootx() + app.winfo_width()
            print("PASS input controls remain visible at actual system DPI")
            app.withdraw()
            try:
                assert "concat" in app.pages
                app.var_cg_dir.set(str(folder))
                assert app._cg_destination() == folder.parent / "分集_拼接.mp4"
                app._cg_preview()
                assert app.cg_busy
                assert str(app.btn_cg_prev.cget("state")) == "disabled"
                wait_idle(app)
                assert app.cg_plan is not None, app.txt_cg.get("1.0", "end")
                rows = [app.tree_cg.item(i, "values") for i in app.tree_cg.get_children()]
                assert [int(row[1]) for row in rows] == [1, 2, 10], rows
                assert "跳号" in app.lbl_cg_stat.cget("text")
                assert str(app.btn_cg_go.cget("state")) == "normal"
                print("PASS real Tk preview delivers numeric order and restores controls")

                old_key, old_plan = app.cg_key, app.cg_plan
                app.var_cg_out.set("新输出.mp4")
                assert app.cg_plan is None
                app._cg_render_plan(old_key, old_plan)
                assert app.cg_plan is None
                assert app._cg_destination() == folder.parent / "新输出.mp4"
                print("PASS input edits invalidate preview and reject stale queued result")

                app._cg_preview()
                wait_idle(app)
                added = folder / "EP11.mp4"
                added.write_bytes((folder / "EP1.mp4").read_bytes())
                app._cg_start()
                assert app.cg_plan is None and errors and "改变" in errors[-1][1]
                added.unlink()
                errors.clear()
                print("PASS folder additions after preview require another preview")

                app._cg_preview()
                wait_idle(app)
                app._cg_start()
                assert app.cg_busy
                wait_idle(app)
                assert app.cg_output and app.cg_output.is_file(), app.txt_cg.get("1.0", "end")
                assert app.pbar_cg["value"] == 100
                assert "完成" in app.lbl_cg_prog.cget("text")
                assert str(app.btn_cg_open.cget("state")) == "normal"
                assert not errors, errors
                before = app.cg_output.read_bytes()
                app._cg_start()
                assert errors and "已存在" in errors[-1][1]
                assert app.cg_output.read_bytes() == before
                print("PASS real Tk execution reports completion and rejects overwrite")

                app._set_busy(True)
                assert str(app.btn_cg_go.cget("state")) == "disabled"
                assert str(app.btn_cg_prev.cget("state")) == "disabled"
                assert str(app.btn_cg_cancel.cget("state")) == "normal"
                app._set_busy(False)
                print("PASS shared worker state blocks concurrent concat actions")
            finally:
                app.cancel_flag.set()
                if app.worker:
                    app.worker.join(timeout=5)
                for callback in app.tk.call("after", "info"):
                    app.after_cancel(callback)
                app.destroy()
    print("All concat UI checks passed.")


if __name__ == "__main__":
    main()
