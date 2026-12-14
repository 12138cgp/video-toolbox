"""Optional offline UI regression. Requires Edge, playwright, Pillow and psd-tools."""
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image, ImageChops
from playwright.sync_api import expect, sync_playwright
from psd_tools import PSDImage


ENTRY = Path(__file__).resolve().parents[1] / "assets" / "cover-batch" / "index.html"


class CoverBrowserTest(unittest.TestCase):
    def test_file_page_and_exports(self):
        with tempfile.TemporaryDirectory() as temp, sync_playwright() as playwright:
            work = Path(temp)
            browser = playwright.chromium.launch(channel="msedge", headless=True)
            context = browser.new_context(offline=True, accept_downloads=True, viewport={"width": 1480, "height": 960})
            page = context.new_page()
            network, errors = [], []
            page.on("request", lambda req: network.append(req.url) if req.url.startswith(("http:", "https:")) else None)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(ENTRY.as_uri(), wait_until="load")
            first, second = work / "Scene04.png", work / "Scene05.png"
            for path, color in ((first, (12, 25, 90)), (second, (180, 32, 15))):
                Image.new("RGB", (240, 320), color).save(path)

            def toggle(id_, value):
                if page.locator("#" + id_).is_checked() != value:
                    page.locator(f"label:has(#{id_})").click()

            def export(button, format_, target):
                page.select_option("#cbFormat", format_)
                expect(page.locator("#" + button)).to_be_enabled()
                with page.expect_download(timeout=15000) as download:
                    page.locator("#" + button).click()
                download.value.save_as(str(target))
                return download.value.suggested_filename

            page.set_input_files("#cbFile", [first, second])
            expect(page.locator("#cbCount")).to_have_value("2")
            expect(page.locator("#cbExportOne")).to_be_enabled()
            toggle("cbByFilename", True)
            page.fill("#cbSuffix", "集")
            page.select_option("#cbNumStyle", "roman")
            expect(page.locator("#cbEpPreview")).to_contain_text("EPIV集")
            page.select_option("#cbNumStyle", "cn")
            expect(page.locator("#cbEpPreview")).to_contain_text("EP四集")
            toggle("cbOverrideOn", True)
            page.fill("#cbOverrides", "5=大结局")
            expect(page.locator("#cbEpPreview")).to_contain_text("大结局")
            page.fill("#cbTitle", "森之城")
            page.fill("#cbFnameTpl", "{name}-{label}")
            page.locator("details.cb-effects > summary").click()
            toggle("cbPlateOn", True)
            toggle("cbScrimOn", True)
            toggle("cbGlowOn", True)
            page.once("dialog", lambda dialog: dialog.accept("测试样式"))
            page.get_by_text("保存为我的样式", exact=True).click()
            page.select_option("#cbNumStyle", "roman")
            page.get_by_role("button", name="测试样式", exact=True).click()
            expect(page.locator("#cbNumStyle")).to_have_value("cn")
            archive = work / "png.zip"
            export("cbExportAll", "png", archive)
            with zipfile.ZipFile(archive) as z:
                self.assertEqual(sorted(z.namelist()), ["Scene04-EP四集.png", "Scene05-大结局.png"])
                for name in z.namelist():
                    with Image.open(io.BytesIO(z.read(name))) as image:
                        image.load()
                        self.assertEqual((image.format, image.size), ("PNG", (240, 320)))

            page.locator("#cbNext").click()
            name = export("cbExportOne", "png", work / "flat.png")
            self.assertEqual(name, "Scene05-大结局.png")
            name = export("cbExportOne", "psd", work / "layers.psd")
            self.assertEqual(name, "Scene05-大结局.psd")
            with (work / "layers.psd").open("rb") as stream:
                psd = PSDImage.open(stream)
                self.assertEqual((psd.width, psd.height), (240, 320))
                names = [layer.name for layer in psd]
                for key in ("底图", "遮罩", "底板", "辉光", "大结局", "森之城"):
                    self.assertTrue(any(key in name for name in names), (key, names))
                for layer in psd:
                    self.assertIsNotNone(layer.topil().getbbox(), layer.name)
                with Image.open(work / "flat.png") as flat:
                    self.assertIsNone(ImageChops.difference(psd.topil().convert("RGB"), flat.convert("RGB")).getbbox())

            for fmt, ext in (("jpeg", "jpg"), ("webp", "webp")):
                target = work / f"raster.{ext}"
                export("cbExportOne", fmt, target)
                with Image.open(target) as image:
                    image.load()
                    self.assertEqual((image.format, image.size), (fmt.upper(), (240, 320)))
            page.reload(wait_until="load")
            expect(page.get_by_role("button", name="测试样式", exact=True)).to_be_visible()
            self.assertEqual(errors, [])
            self.assertEqual(network, [])
            context.close()
            browser.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
