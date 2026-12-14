"""Tk actions on disposable directories: stale input, rollback, names and exact ZIP size."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import video_normalizer as vn


class BatchIntegrity(unittest.TestCase):
    def setUp(self):
        work = Path(os.environ.get("VIDEO_TOOLBOX_TEST_ROOT", ROOT / "tests" / ".work"))
        work.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=work)))
        self.source = self.root / "分集"
        self.source.mkdir()
        self.enterContext(patch.object(vn, "CONFIG_PATH", self.root / "user.json"))
        self.enterContext(patch.object(vn, "LEGACY_CONFIG_PATH", self.root / "legacy.json"))
        self.enterContext(patch.object(vn.App, "_detect_nvenc_safe"))
        self.popup = self.enterContext(patch.object(vn, "messagebox"))
        self.popup.askokcancel.return_value = True
        self.app = vn.App()
        self.app.withdraw()
        self.addCleanup(self.app.destroy)
        self.app.var_rn_dir.set(str(self.source))
        self.app.var_rn_prefix.set("NEW_")
        self.app.var_pk_dir.set(str(self.source))

    def files(self):
        return {f.name: f.read_bytes() for f in self.source.iterdir() if f.is_file()}

    def renumber(self):
        for i in range(1, 4):
            (self.source / f"{i:02}.mp4").write_bytes(bytes([i]))
        self.app.var_rn_mode.set("renumber")
        self.app.var_rn_start.set("2")
        self.app._rn_preview()
        return self.files()

    def test_empty_preview_and_edited_rule_clear_old_plan(self):
        first = self.source / "EP01.mp4"
        first.write_bytes(b"first")
        app = self.app
        app._rn_preview()
        app.var_rn_prefix.set("other")
        self.assertFalse(app.rn_plan)
        app._rn_preview()
        empty = self.root / "空目录"
        empty.mkdir()
        app.var_rn_dir.set(str(empty))
        app._rn_preview()
        app._rn_apply()
        self.assertEqual(first.read_bytes(), b"first")
        self.assertEqual(app.btn_rn_go.cget("state"), "disabled")
        self.assertFalse(app.tree_rn.get_children())

    def test_partial_selection_cannot_take_unselected_name(self):
        before = self.renumber()
        self.app.rn_checked[self.app.rn_plan[-1]["item"]] = False
        self.app._rn_apply()
        self.assertEqual(self.files(), before)
        self.assertFalse(self.app.rn_history)

    def test_partial_commit_rolls_back(self):
        before = self.renumber()
        original = os.rename
        def fail_second(src, dst):
            if src.suffix == ".tmp" and dst.name == "03.mp4" and src.name.endswith("-1.tmp"):
                raise PermissionError("目标暂时被占用")
            original(src, dst)
        with patch.object(vn.os, "rename", side_effect=fail_second):
            self.app._rn_apply()
        self.popup.showerror.assert_called_once()
        self.assertEqual(self.files(), before)

    def test_roll_back_when_external_lock_released(self):
        before = self.renumber()
        app = self.app
        original = os.rename
        def block_commit_and_recovery(src, dst):
            if (src.suffix == ".tmp" and dst.name == "03.mp4") or src.name == "02.mp4" and "-0.tmp" in dst.name:
                raise PermissionError("正在占用")
            original(src, dst)
        with patch.object(os, "rename", side_effect=block_commit_and_recovery):
            app._rn_apply()
        self.assertTrue(app.rn_recovery)
        self.popup.askyesno.return_value = False
        app._on_close()
        self.popup.askyesno.assert_called_once()
        self.assertTrue(app.winfo_exists())
        app._rn_undo()
        self.assertFalse(app.rn_recovery)
        self.assertEqual(self.files(), before)

    def test_undo_conflict_keeps_history_for_retry(self):
        original = self.source / "EP01.mp4"
        original.write_bytes(b"one")
        self.app._rn_preview()
        self.app._rn_apply()
        original.write_bytes(b"other")
        self.app._rn_undo()
        self.assertEqual(self.files(), {"NEW_EP01.mp4": b"one", "EP01.mp4": b"other"})
        self.assertTrue(self.app.rn_history)
        original.unlink()
        self.app._rn_undo()
        self.assertEqual(self.files(), {"EP01.mp4": b"one"})

    def test_zip_preview_detects_added_episode_and_lists_exclusions(self):
        for name in ["LoveStoryEP01_1080p.mp4", "第三集.mp4", "Episode04.mp4",
                     "EP99.mp4", "无集号.mp4"]:
            (self.source / name).write_bytes(b"test")
        app = self.app
        app._pk_preview()
        self.assertEqual([x[2] for x in app.pk_plan[0]["files"]], [1, 3, 4])
        rows = str([app.tree_pk.item(it, "values") for it in app.tree_pk.get_children()])
        for note in ["缺集：EP2", "EP99.mp4", "无集号.mp4"]:
            self.assertIn(note, rows)
        (self.source / "EP02.mp4").touch()
        app._pk_start()
        self.assertFalse(app.pk_plan)
        self.assertIsNone(app.worker)
        self.assertFalse(list(self.source.glob("*.zip")))

    def test_zip_overhead_and_exact_limit(self):
        limit = 2 * 1024**2
        for ep in (1, 2):
            (self.source / f"剧名EP{ep}.mp4").write_bytes(b"a" * (limit // 2))
        app = self.app
        app.var_pk_store.set(True)
        app.var_pk_size.set(str(limit / 1024**3))
        app._pk_preview()
        self.assertEqual(len(app.pk_plan), 2)
        app._pk_start()
        app.worker.join(timeout=10)
        self.assertFalse(app.worker.is_alive())
        archives = list(self.source.glob("*.zip"))
        self.assertEqual(len(archives), 2)
        for archive in archives:
            self.assertLessEqual(archive.stat().st_size, limit)
            with zipfile.ZipFile(archive) as zf:
                self.assertIsNone(zf.testzip())
        (self.source / "EP3.mp4").write_bytes(b"b" * limit)
        app._pk_preview()
        self.assertEqual(app.pk_oversize, ["EP3.mp4"])

    def test_modified_during_packing_keeps_previous_zip(self):
        source = self.source / "EP01.mp4"
        source.write_bytes(b"one")
        app = self.app
        app._pk_preview()
        target = Path(app.pk_plan[0]["zip"])
        target.write_bytes(b"old")
        write = zipfile.ZipFile.write
        def change(archive, *args, **kwargs):
            write(archive, *args, **kwargs)
            source.write_bytes(b"changed")
        with patch.object(zipfile.ZipFile, "write", new=change):
            app._pk_start()
            app.worker.join(timeout=10)
        self.assertFalse(app.worker.is_alive())
        self.assertEqual(target.read_bytes(), b"old")
        self.assertFalse(list(self.source.glob(".vn-pack-*")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
