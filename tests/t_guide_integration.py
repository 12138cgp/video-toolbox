"""Exercise the production help buttons and offline assets in a real Tk window."""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import url2pathname

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import video_normalizer as vn
from tutorial import LESSONS


class GuideIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        vn.DPI_SCALE = vn.enable_dpi_awareness()
        vn.scale_spacing()

    def setUp(self):
        self.area = Path(self.enterContext(tempfile.TemporaryDirectory())) / "教程 测试"
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.area)))
        self.enterContext(patch.object(vn, "CONFIG_PATH", self.area / "settings.json"))
        self.enterContext(patch.object(vn, "LEGACY_CONFIG_PATH", self.area / "old.json"))
        self.enterContext(patch.object(vn.App, "_detect_nvenc_safe", lambda s: None))
        self.enterContext(patch.object(vn.App, "_welcome", lambda s: None))
        self.browser = self.enterContext(patch("webbrowser.open", return_value=True))
        self.app = vn.App()
        self.app.attributes("-alpha", 0)
        self.addCleanup(self.app.destroy)
        self.app.update()
        self.app._show_page("guide")
        self.app.update()

    def test_offline_chapter_links(self):
        app = self.app
        app.full_tutorial.command()
        url = urlsplit(self.browser.call_args.args[0])
        self.assertEqual((url.scheme, url.fragment), ("file", "all"))
        player = Path(url2pathname(url.path))
        self.assertTrue(player.is_file())
        movie = player.with_name("tutorial.mp4")
        self.assertGreater(movie.stat().st_size, 1024 * 1024)
        stamp = movie.stat().st_mtime_ns
        for key in LESSONS:
            for from_guide in (True, False):
                app._show_page("guide" if from_guide else key)
                app.update()
                play, steps = app.lesson_actions[key, from_guide]
                self.assertTrue(play.winfo_ismapped() and steps.winfo_ismapped())
                play.invoke()
                self.assertEqual(self.browser.call_args.args[0], player.as_uri() + "#" + key)
        self.assertEqual(movie.stat().st_mtime_ns, stamp)
        app._start_tour("maker")
        url = urlsplit(self.browser.call_args.args[0])
        editor = Path(url2pathname(url.path))
        self.assertEqual(url.fragment, "guide")
        self.assertTrue(editor.with_name("cover-guide.js").is_file())
        app.btn_maker.command()
        self.assertEqual(self.browser.call_args.args[0], editor.as_uri())

    def test_live_walkthroughs_preserve_input_and_never_launch_jobs(self):
        app = self.app
        app.var_indir.set(str(self.area))
        app.var_rn_prefix.set("第一季")
        app.var_cv_op.set("del")
        app._cv_op_changed()
        for key in LESSONS:
            if key == "maker":
                continue
            app._show_page("guide")
            app.update()
            app.lesson_actions[key, True][1].invoke()
            self.assertEqual(app.current_page, key)
            steps = 0
            while app.tour.active:
                # Windows can map a newly shown page after the first layout pass.
                # Let the tour's 75 ms positioning timer see the mapped controls.
                deadline = time.monotonic() + 2
                app.update()
                while not all(edge.winfo_ismapped() for edge in app.tour.edges):
                    if time.monotonic() >= deadline:
                        self.fail((key, steps, "highlight missing", app.winfo_geometry(),
                                   app.tour._bounds(app.tour.target), app.tour._bounds(app.tour.viewport)))
                    time.sleep(0.01)
                    app.update()
                self.assertTrue(app.tour.target.winfo_ismapped(), (key, steps))
                self.assertTrue(app.tour.card.winfo_ismapped())
                self.assertEqual(len(app.tour.edges), 4)
                self.assertIsNone(app.worker)
                app.tour.advance.invoke()
                steps += 1
                self.assertLess(steps, 12)
            self.assertGreaterEqual(steps, 4)
        self.assertEqual(app.var_rn_prefix.get(), "第一季")
        self.assertEqual(app.var_indir.get(), str(self.area))
        self.assertEqual(app.var_cv_op.get(), "del")
        self.browser.assert_not_called()
        self.assertFalse(self.area.exists())

    def test_switch_page_and_text_guide(self):
        app = self.app
        app.guide_toggle.invoke()
        app.update()
        self.assertTrue(app.guide_text.winfo_ismapped())
        app.guide_toggle.invoke()
        app.update()
        self.assertTrue(app.guide_video.winfo_ismapped())
        app._start_tour("pack")
        self.assertTrue(app.tour.active)
        app._show_page("rename")
        self.assertFalse(app.tour.active)
        app.lesson_actions["rename", False][1].invoke()
        self.assertTrue(app.tour.active)
        app.tour.exit_button.invoke()
        self.assertFalse(app.tour.active)


if __name__ == "__main__":
    unittest.main(verbosity=2)
