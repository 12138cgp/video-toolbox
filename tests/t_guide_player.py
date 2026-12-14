"""Optional Edge/Playwright check of the packaged, offline HTML5 guide."""

import shutil
import tempfile
import time
import unittest
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


GUIDE = Path(__file__).resolve().parents[1] / "assets" / "guide"


class GuidePlayerTest(unittest.TestCase):
    def test_chapter_navigation(self):
        cuts = {"intro": 0, "norm": 439, "rename": 3201, "pack": 5484,
                "maker": 7892, "cover": 10595, "concat": 13372, "guide": 15818}
        with tempfile.TemporaryDirectory() as temp, sync_playwright() as api:
            work = Path(temp) / "视频 指南"
            work.mkdir()
            for name in ("player.html", "tutorial.mp4"):
                shutil.copyfile(GUIDE / name, work / name)
            browser = api.chromium.launch(channel="msedge", headless=True,
                                          args=["--autoplay-policy=user-gesture-required"])
            context = browser.new_context(offline=True, viewport={"width": 1366, "height": 768})
            page = context.new_page()
            remote, errors = [], []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.on("request", lambda req: remote.append(req.url)
                    if req.url.startswith(("http:", "https:")) else None)
            url = (work / "player.html").as_uri()
            page.goto(url + "#maker")
            video = page.locator("video")
            buttons = page.locator("nav button")
            expect(buttons).to_have_count(len(cuts))
            expect(page.locator("h1")).to_have_text("批量制作封面")
            expect(page.locator(".play")).to_be_visible()
            self.assertAlmostEqual(video.evaluate("v=>v.currentTime"), cuts["maker"] / 24, delta=0.1)
            page.locator(".play").click()
            expect(video).to_have_js_property("paused", False)
            page.select_option("select", "1.5")
            expect(video).to_have_js_property("playbackRate", 1.5)
            for index, (name, frame) in enumerate(cuts.items()):
                button = buttons.nth(index)
                button.click()
                expect(button).to_have_attribute("aria-current", "true")
                expect(video).to_have_js_property("seeking", False)
                self.assertEqual(page.url, url + "#" + name)
                self.assertAlmostEqual(video.evaluate("v=>v.currentTime"), frame / 24, delta=1)
            video.evaluate("v=>{v.pause();v.currentTime=680}")
            page.locator("#restart").click()
            expect(video).to_have_js_property("paused", False)
            self.assertAlmostEqual(video.evaluate("v=>v.currentTime"), cuts["guide"] / 24, delta=1)
            page.goto(url + "#all")
            expect(page.locator("h1")).to_have_text("启动与版本")
            self.assertLess(video.evaluate("v=>v.currentTime"), 1)
            start = video.evaluate("v=>v.currentTime")
            time.sleep(0.35)
            self.assertGreater(video.evaluate("v=>v.currentTime"), start)
            page.set_viewport_size({"width": 390, "height": 844})
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            self.assertEqual(remote, [])
            self.assertEqual(errors, [])
            context.close()
            browser.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
