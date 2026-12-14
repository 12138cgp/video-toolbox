"""End-to-end regression cases for output safety, codec selection and silent remux."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import video_normalizer as vn


class NormalizeTests(unittest.TestCase):
    def setUp(self):
        base = Path(os.environ.get("VIDEO_TOOLBOX_TEST_ROOT", ROOT / "tests" / ".work"))
        base.mkdir(parents=True, exist_ok=True)
        work = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.source = self.root / "素材"
        self.source.mkdir()
        self.dest = self.root / "交付"
        self.enterContext(patch.object(vn, "CONFIG_PATH", self.root / "settings.json"))
        self.enterContext(patch.object(vn, "LEGACY_CONFIG_PATH", self.root / "legacy.json"))
        self.enterContext(patch.object(vn.App, "_detect_nvenc_safe", lambda app: None))
        self.warning = self.enterContext(patch.object(vn.messagebox, "showwarning"))
        self.app = vn.App()
        self.app.withdraw()
        self.addCleanup(self.app.destroy)
        self.app.var_indir.set(str(self.source))
        self.app.var_outdir.set(str(self.dest))
        self.app.var_w.set("320")
        self.app.var_h.set("180")
        self.app.var_nvenc.set(False)

    def clip(self, name, size="320x180", rate="24", audio=False):
        path = self.source / name
        path.parent.mkdir(exist_ok=True, parents=True)
        args = [self.app.ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                f"testsrc2=s={size}:r={rate}:d=1"]
        if audio:
            args += ["-f", "lavfi", "-i", "sine=frequency=440:d=1", "-c:a", "aac"]
        subprocess.run(args + ["-c:v", "libx264", "-preset", "ultrafast", str(path)], check=True)
        return path

    def wait(self):
        deadline = time.monotonic() + 30
        while self.app.worker.is_alive() or not self.app.msgq.empty():
            self.assertLess(time.monotonic(), deadline)
            self.app.update()
            time.sleep(0.01)

    def scan(self):
        self.app.on_scan()
        self.wait()
        self.assertTrue(self.app.jobs)

    def test_nested_output_after_scan_and_rescan(self):
        self.clip("EP01.mov", size="160x90")
        original = self.clip("versions/EP01.mp4")
        previous = original.read_bytes()
        self.scan()
        self.app.var_outdir.set(str(original.parent))
        self.assertFalse(self.app.jobs)
        self.app.on_fix_all()
        self.warning.assert_called_once()
        self.assertEqual(original.read_bytes(), previous)
        self.scan()
        self.app.on_fix_all()
        self.wait()
        self.assertEqual(original.read_bytes(), previous)
        self.assertIn("同名视频", self.app.txt.get("1.0", "end"))

    def test_changed_file_rejects_whole_batch(self):
        self.clip("EP01.mp4")
        changed = self.clip("EP02.mp4")
        self.scan()
        with changed.open("ab") as f:
            f.write(b"changed")
        self.app.on_fix_all()
        self.wait()
        self.assertFalse(self.dest.exists())
        self.assertIn("素材已变化", self.app.txt.get("1.0", "end"))

    def test_new_or_changed_destination_during_encoding_is_preserved(self):
        dest = self.root / "episode.mp4"
        def encode(tmp):
            tmp.write_bytes(b"new")
            dest.write_bytes(b"other processing result")
            return True
        for existed in (False, True):
            if existed:
                dest.write_bytes(b"previous result")
            success, error = vn.atomic_write(dest, encode)
            self.assertFalse(success)
            self.assertTrue(error)
            self.assertEqual(dest.read_bytes(), b"other processing result")
            self.assertFalse(list(self.root.glob("*.part")))

    def test_same_size_still_requires_codec_and_frame_rate(self):
        self.clip("EP01.mp4", rate="30000/1001", audio=True)
        self.clip("EP02.mp4", rate="30", audio=True)
        self.app.var_fps.set("30")
        self.scan()
        self.assertEqual([self.app._ok_action(j, self.app.cfg)[0] for j in self.app.jobs],
                         ["recode", "copy"])
        self.app.var_codec.set("h265")
        self.app.on_fix_all()
        self.wait()
        for name in ("EP01.mp4", "EP02.mp4"):
            stream = self.app._probe(self.dest / name)
            self.assertEqual(stream["vcodec"], "hevc")
            self.assertAlmostEqual(stream["fps"], 30, places=4)

    def test_audio_only_work_copies_video_packets(self):
        original = self.clip("EP01.mp4")
        self.scan()
        self.app.on_fix_all()
        self.wait()
        dest = self.dest / original.name
        def packets(path):
            data = subprocess.check_output([
                self.app.ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_packets", "-show_data_hash", "sha256", "-show_entries",
                "packet=data_hash", "-of", "json", str(path)])
            return [p["data_hash"] for p in json.loads(data)["packets"]]
        self.assertEqual(len(packets(original)), 24)
        self.assertEqual(packets(original), packets(dest))
        self.assertEqual(self.app._probe(dest)["acodecs"], ["aac"])
        self.assertIn("[补静音]", self.app.txt.get("1.0", "end"))

    def test_batched_events_keep_log_order_tags_and_progress(self):
        self.app._log_clear()
        for i in range(300):
            self.app.msgq.put(("log", f"[提示] 第{i}集"))
            self.app.msgq.put(("progress", (i + 1, 300)))
        self.app.msgq.put(("log", "[错误] 测试"))
        self.wait_messages()
        expected = "".join(f"[提示] 第{i}集\n" for i in range(300)) + "[错误] 测试\n"
        for text in self.app.log_views:
            self.assertEqual(text.get("1.0", "end-1c"), expected)
            self.assertIn("warn", text.tag_names("1.0"))
            self.assertIn("bad", text.tag_names("301.0"))
        self.assertEqual(self.app.lbl_prog.cget("text"), "300/300")

    def wait_messages(self):
        deadline = time.monotonic() + 10
        while not self.app.msgq.empty():
            self.assertLess(time.monotonic(), deadline)
            self.app.update()
            time.sleep(0.01)


if __name__ == "__main__":
    unittest.main(verbosity=2)
