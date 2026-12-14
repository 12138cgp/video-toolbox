"""Exercise the real Windows updater against disposable installations."""
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import update_install as ui


def wait_until(check, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.1)
    raise AssertionError("Timed out waiting for update helper")


def dismiss_test_error(pid):
    user = ctypes.windll.user32
    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    def visit(window, _):
        owner = ctypes.c_ulong()
        user.GetWindowThreadProcessId(ctypes.c_void_p(window), ctypes.byref(owner))
        if owner.value == pid:
            title = ctypes.create_unicode_buffer(100)
            user.GetWindowTextW(ctypes.c_void_p(window), title, len(title))
            if title.value == "视频工具箱更新":
                user.PostMessageW(ctypes.c_void_p(window), 0x0010, 0, 0)
        return 1
    user.EnumWindows(visit, 0)


@unittest.skipUnless(sys.platform == "win32", "Windows self-update integration")
class UpdateInstallTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tools = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tools.cleanup)
        area = Path(cls.tools.name)
        framework = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319"
        for version, exit_code in (("old", 0), ("new", 0), ("broken", 7)):
            source = area / f"{version}.cs"
            source.write_text(
                'using System.IO; class App { static int Main(){ '
                f'File.AppendAllText("starts.txt","{version}\\n"); return {exit_code}; }} }}',
                encoding="utf-8")
            exe = area / f"{version}.exe"
            subprocess.run([str(framework / "csc.exe"), "/nologo", "/target:winexe", "/platform:x64",
                            f"/out:{exe}", str(source)], check=True, capture_output=True)
            setattr(cls, version, exe.read_bytes())

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.area = Path(self.temp.name)
        self.root = self.area / "安装 '[ 目录"
        self.root.mkdir()
        self.exe = self.root / "改名后的工具箱.exe"
        self.exe.write_bytes(self.old)
        self.config = self.root / "video_normalizer.config.json"
        self.config.write_bytes(b"existing user settings")
        self.download = self.area / "release.download"

    def portable_zip(self, *, broken=False, extra=None):
        entries = {ui.APP_EXE: self.broken if broken else self.new, "_internal/python312.dll": b"new runtime",
                   "ffmpeg/ffmpeg.exe": b"ffmpeg", "ffmpeg/ffprobe.exe": b"ffprobe"}
        if extra:
            entries.update(extra)
        with zipfile.ZipFile(self.download, "w") as archive:
            for name, data in entries.items():
                archive.writestr(f"视频工具箱/{name}", data)

    def handoff(self, flavor):
        # A short-lived app process makes the production helper wait for a real PID.
        driver = """
from pathlib import Path
import sys
import update_install
download, exe, flavor = sys.argv[1:]
update_install.install_update(Path(download), exe=Path(exe), flavor=flavor)
try:
    update_install.install_update(Path(download), exe=Path(exe), flavor=flavor)
except RuntimeError:
    pass
else:
    raise AssertionError("second updater acquired active installation")
"""
        subprocess.run([sys.executable, "-c", driver, str(self.download), str(self.exe), flavor],
                       cwd=ROOT, check=True, timeout=45)

    def await_finish(self, *, failure=False):
        if failure:
            log = self.root / "video-toolbox-update-error.log"
            wait_until(log.is_file)
            # Only dismiss the warning that belongs to this disposable install.
            def closed():
                for work in self.root.glob(".vt-update-*"):
                    ready = work / "ready"
                    if ready.is_file():
                        dismiss_test_error(int(ready.read_text()))
                return not any(self.root.glob(".vt-update-*"))
            wait_until(closed)
        else:
            wait_until(lambda: not any(self.root.glob(".vt-update-*")))
        self.assertEqual(self.config.read_bytes(), b"existing user settings")

    def test_onefile_restarts_verified_replacement(self):
        self.download.write_bytes(self.new)
        self.handoff("onefile")
        self.await_finish()
        self.assertEqual(self.exe.read_bytes(), self.new)
        self.assertEqual((self.root / "starts.txt").read_text().splitlines(), ["new"])

    def test_portable_preserves_unmanaged_files(self):
        self.portable_zip()
        runtime = self.root / "_internal"
        runtime.mkdir()
        (runtime / "mine.txt").write_bytes(b"user")
        (runtime / "python312.dll").write_bytes(b"old runtime")
        self.handoff("portable")
        self.await_finish()
        self.assertEqual(self.exe.read_bytes(), self.new)
        self.assertEqual((runtime / "mine.txt").read_bytes(), b"user")
        self.assertEqual((runtime / "python312.dll").read_bytes(), b"new runtime")
        self.assertEqual((self.root / "ffmpeg/ffprobe.exe").read_bytes(), b"ffprobe")

    def test_failed_restart_restores_old_exe_and_runtime(self):
        self.portable_zip(broken=True)
        runtime = self.root / "_internal/python312.dll"
        runtime.parent.mkdir()
        runtime.write_bytes(b"old runtime")
        self.handoff("portable")
        self.await_finish(failure=True)
        self.assertEqual(runtime.read_bytes(), b"old runtime")
        self.assertEqual(self.exe.read_bytes(), self.old)
        self.assertFalse((self.root / "ffmpeg/ffprobe.exe").exists())
        self.assertEqual((self.root / "starts.txt").read_text().splitlines(), ["broken", "old"])

    def test_locked_install_file_preserves_prior_version(self):
        self.portable_zip()
        blocked = self.root / "ffmpeg/ffmpeg.exe"
        blocked.parent.mkdir()
        blocked.write_bytes(b"old locked file")
        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateFileW.restype = ctypes.c_void_p
        handle = api.CreateFileW(str(blocked), 0x80000000, 1, None, 3, 0, None)
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
        try:
            self.handoff("portable")
            self.await_finish(failure=True)
        finally:
            api.CloseHandle(ctypes.c_void_p(handle))
        self.assertEqual(blocked.read_bytes(), b"old locked file")
        self.assertEqual(self.exe.read_bytes(), self.old)

    def test_invalid_packages_leave_install_untouched(self):
        for name in ("../elsewhere.txt", "_internal/../data.txt", "video_normalizer.config.json",
                     "_internal/CON", "ffmpeg/tool.exe:stream", "ffmpeg/file."):
            with self.subTest(name=name):
                self.portable_zip(extra={name: b"blocked"})
                with self.assertRaises(ValueError):
                    ui.install_update(self.download, exe=self.exe, flavor="portable")
        self.download.write_bytes(b"not an executable")
        with self.assertRaises(ValueError):
            ui.install_update(self.download, exe=self.exe, flavor="onefile")
        self.assertEqual(self.exe.read_bytes(), self.old)
        self.assertFalse(any(self.root.glob(".vt-update-*")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
