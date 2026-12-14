"""Exercise the walkthrough using real Tk controls and the app's scroll host."""

import sys
import time
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import video_normalizer as vn
from guided_tour import GuidedTour


class TourTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        vn.DPI_SCALE = vn.enable_dpi_awareness()
        vn.scale_spacing()

    def setUp(self):
        self.app = tk.Tk()
        self.addCleanup(self.app.destroy)
        self.app.geometry("820x540+10+20")
        self.app.attributes("-alpha", 0.0)
        self.host = vn.ScrollHost(self.app, "white")
        self.host.pack(fill="both", expand=True)
        self.host.body.configure(width=1400, height=1280)
        self.entry = ttk.Entry(self.host.body)
        self.entry.place(x=40, y=30, width=240)
        self.clicks = 0
        self.button = ttk.Button(self.host.body, text="执行", command=self.clicked)
        self.button.place(x=1150, y=1100, width=130)
        self.app.update()
        self.tour = GuidedTour(self.app)
        self.addCleanup(self.tour.stop)
        self.steps = [(self.entry, "输入路径", "可直接在高亮输入框中填写路径。"),
                      (self.button, "检查结果", "核对无误后再执行。")]

    def clicked(self):
        self.clicks += 1

    def pump(self):
        deadline = time.monotonic() + 0.175
        while time.monotonic() < deadline:
            self.app.update()
            time.sleep(0.01)

    def assert_visible(self, widget):
        self.app.update()
        tour = self.tour
        self.assertTrue(tour.active)
        left, top, right, bottom = tour._bounds(widget)
        vx, vy, vr, vb = tour._bounds(self.host.cv)
        self.assertTrue(vx <= left < right <= vr and vy <= top < bottom <= vb)
        x0, y0, x1, y1 = tour._bounds(tour.card)
        self.assertTrue(0 <= x0 < x1 <= self.app.winfo_width())
        self.assertTrue(0 <= y0 < y1 <= self.app.winfo_height())
        self.assertTrue(y1 <= top or y0 >= bottom or x1 <= left or x0 >= right)
        for edge in tour.edges:
            self.assertTrue(edge.winfo_ismapped())
            ex, ey, er, eb = tour._bounds(edge)
            self.assertTrue(eb <= top or ey >= bottom or er <= left or ex >= right)

    def test_real_controls_remain_usable_and_navigation_is_safe(self):
        self.tour.start(self.steps, "操作引导")
        self.assert_visible(self.entry)
        self.assertIsNone(self.app.grab_current())
        self.entry.insert(0, "路径中的文字")
        self.tour.advance.invoke()
        self.assert_visible(self.button)
        self.assertEqual(self.clicks, 0)
        self.button.invoke()
        self.tour.back.invoke()
        self.assert_visible(self.entry)
        self.assertEqual(self.entry.get(), "路径中的文字")
        self.tour.next()
        self.assertEqual(self.tour.advance.cget("text"), "完成")
        self.tour.advance.invoke()
        self.assertFalse(self.tour.active)
        self.assertFalse(self.tour.card.winfo_exists())
        self.assertEqual(self.clicks, 1)

    def test_scroll_resize_modal_and_minimize(self):
        self.tour.start(self.steps, "操作引导")
        self.tour.next()
        self.assert_visible(self.button)
        self.host.cv.yview_moveto(0)
        self.pump()
        self.assertTrue(self.tour.locate.winfo_ismapped())
        self.assertFalse(any(edge.winfo_ismapped() for edge in self.tour.edges))
        self.app.geometry("750x500+50+50")
        self.tour.locate.invoke()
        self.assert_visible(self.button)
        self.app.withdraw()
        self.pump()
        self.app.deiconify()
        self.pump()
        self.assert_visible(self.button)
        modal = tk.Toplevel(self.app)
        modal.attributes("-alpha", 0.0)
        modal.grab_set()
        self.pump()
        self.assertIs(self.app.grab_current(), modal)
        modal.destroy()
        self.button.place_forget()
        self.pump()
        self.assertFalse(any(edge.winfo_ismapped() for edge in self.tour.edges))
        self.tour.back.invoke()
        self.assert_visible(self.entry)
        self.entry.destroy()
        self.pump()
        self.assertFalse(self.tour.active)

    def test_escape_preserves_other_bindings_and_restart_removes_old_card(self):
        self.app.bind("<Escape>", lambda event: None)
        before = self.app.bind("<Escape>").strip()
        self.tour.start(self.steps, "首次")
        first = self.tour.card
        self.tour.start(self.steps, "再来一次")
        self.assertFalse(first.winfo_exists())
        self.assert_visible(self.entry)
        self.entry.focus_force()
        self.app.update()
        self.entry.event_generate("<Escape>")
        self.app.update()
        self.assertFalse(self.tour.active)
        self.assertEqual(self.app.bind("<Escape>").strip(), before)
        self.assertIsNone(self.tour._timer)


class AppTourTests(unittest.TestCase):
    def test_production_pages_reopen_after_scrolling(self):
        def settings(app):
            app.cfg = dict(vn.DEFAULT_CONFIG, guide_seen=True)
            app._pending_log = []

        self.enterContext(patch.object(vn.App, "load_config", settings))
        self.enterContext(patch.object(vn.App, "_detect_nvenc_safe", lambda app: None))
        app = vn.App()
        self.addCleanup(app.destroy)
        app.attributes("-alpha", 0.0)
        app.minsize(1, 1)
        for width, height in [(920, 640), (1100, 620)]:
            app.geometry(f"{width}x{height}+15+15")
            app.update()
            for key in ("norm", "rename", "pack", "cover", "concat"):
                app._show_page("guide")
                app.update()
                app.lesson_actions[key, True][1].invoke()
                app.update()
                tour = app.tour
                self.assertTrue(tour.active)
                while tour.active:
                    app.update()
                    l, t, r, b = tour._bounds(tour.target)
                    vx, vy, vr, vb = tour._bounds(tour.viewport)
                    x0, y0, x1, y1 = tour._bounds(tour.card)
                    self.assertTrue(tour.target.winfo_ismapped())
                    self.assertTrue(l < vr and t < vb and r > vx and b > vy,
                                    (key, tour.index, "outside scroll area"))
                    self.assertTrue(x1 <= l or x0 >= r or y1 <= t or y0 >= b,
                                    (key, tour.index, "card covers target"))
                    tour.advance.invoke()
        self.assertIsNone(app.worker)
        self.assertFalse(app.rn_history)


if __name__ == "__main__":
    unittest.main(verbosity=2)
