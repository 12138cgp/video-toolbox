# -*- coding: utf-8 -*-
"""改名五种方式的验证，重点在「序号一个都不能错」。"""
import os, shutil, subprocess, sys, threading
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
WORK_ROOT = Path(os.environ.get("VIDEO_TOOLBOX_TEST_ROOT", Path(__file__).parent / ".work"))
B = WORK_ROOT / "rn"
SCN = sys.argv[1] if len(sys.argv) > 1 else "all"
CASES = ["keepnum", "natural", "swap", "conflict", "renumber", "folder",
         "replace", "prefix", "undo"]

if SCN == "all":
    shutil.rmtree(B, ignore_errors=True); B.mkdir(parents=True)
    rc = 0
    for n in CASES:
        if subprocess.run([sys.executable, "-u", __file__, n]).returncode != 0:
            rc = 1
    print("\n" + "=" * 56)
    print("全部通过" if rc == 0 else ">>> 有场景未通过")
    raise SystemExit(rc)

B.mkdir(parents=True, exist_ok=True)
threading.Timer(300, lambda: os._exit(9)).start()
FAIL = []

import video_normalizer as vn
vn.DPI_SCALE = 1.0
vn.CONFIG_PATH = B / ("c_" + SCN + ".json")
# 也要盖掉老配置路径，否则会把源码目录里的 config.json 迁移进来
vn.LEGACY_CONFIG_PATH = B / ("legacy_" + SCN + ".json")
from video_normalizer import App
import tkinter.messagebox as mb
mb.askokcancel = lambda *a, **k: True
mb.showinfo = lambda *a, **k: None
mb.showwarning = lambda *a, **k: None


def check(n, c, d=""):
    print("  %s  %s%s" % ("PASS" if c else "FAIL", n, ("   " + str(d)) if d else ""))
    if not c:
        FAIL.append(n)


def touch(d, names):
    d.mkdir(parents=True, exist_ok=True)
    for i, n in enumerate(names):
        (d / n).write_bytes(b"x" * (i + 1))     # 内容不同，好核对有没有串
    return {n: (d / n).stat().st_size for n in names}


def app_for(folder, **kw):
    a = App(); a.withdraw()
    a.var_rn_dir.set(str(folder))
    a.var_rn_vid.set(kw.pop("vid", False))
    a.var_rn_recur.set(kw.pop("recur", False))
    a.var_rn_dirs.set(kw.pop("dirs", False))
    a.var_rn_case.set(kw.pop("case", False))
    a.var_rn_mode.set(kw.pop("mode", "prefix"))
    for k, v in kw.items():
        getattr(a, "var_rn_" + k).set(v)
    a._rn_mode_changed()
    return a


S = B / ("s_" + SCN)

if SCN == "keepnum":
    print("[换名保号] aaaa+序号 -> bbbb+序号，序号必须一一对应")
    sizes = touch(S, ["aaaa1.mp4", "aaaa2.mp4", "aaaa10.mp4", "aaaa11.mp4"])
    a = app_for(S, mode="keepnum", tpl="bbbb#", pad="0", which="last")
    a._rn_preview()
    m = {p["old"]: p["new"] for p in a.rn_plan}
    check("四个都要改", len(m) == 4, m)
    check("序号一一对应", m == {"aaaa1.mp4": "bbbb1.mp4", "aaaa2.mp4": "bbbb2.mp4",
                              "aaaa10.mp4": "bbbb10.mp4", "aaaa11.mp4": "bbbb11.mp4"}, m)
    a._rn_apply()
    now = {p.name: p.stat().st_size for p in S.iterdir()}
    check("内容跟着名字走，没串", all(now["bbbb" + k[4:]] == v for k, v in sizes.items()),
          str(now))
    a.destroy()

elif SCN == "natural":
    print("[换名保号] 补零位数 + 两位数不能被截断")
    touch(S, ["ep1.mp4", "ep9.mp4", "ep10.mp4", "ep100.mp4"])
    a = app_for(S, mode="keepnum", tpl="剧 EP#", pad="3", which="last")
    a._rn_preview()
    m = {p["old"]: p["new"] for p in a.rn_plan}
    check("补零到 3 位", m == {"ep1.mp4": "剧 EP001.mp4", "ep9.mp4": "剧 EP009.mp4",
                             "ep10.mp4": "剧 EP010.mp4", "ep100.mp4": "剧 EP100.mp4"}, m)
    a.destroy()

elif SCN == "swap":
    print("[重新编号] 整体挪号会让新旧名互相撞，必须两阶段改名")
    sizes = touch(S, ["01.mp4", "02.mp4", "03.mp4"])
    # 全部 +1：01->02, 02->03, 03->04，新旧名大面积重叠
    a = app_for(S, mode="renumber", tpl2="", start="2", pad2="2",
                sort="名称（自然序）")
    a._rn_preview()
    m = {p["old"]: p["new"] for p in a.rn_plan}
    check("算出整体 +1", m == {"01.mp4": "02.mp4", "02.mp4": "03.mp4",
                             "03.mp4": "04.mp4"}, m)
    a._rn_apply()
    now = {p.name: p.stat().st_size for p in S.iterdir()}
    check("三个都在，没被覆盖掉", len(now) == 3, str(sorted(now)))
    check("内容整体挪了一位没串",
          now.get("02.mp4") == sizes["01.mp4"] and
          now.get("03.mp4") == sizes["02.mp4"] and
          now.get("04.mp4") == sizes["03.mp4"], str(now))
    check("日志说明了走两阶段", "两阶段" in a.lbl_rn_msg.cget("text"),
          a.lbl_rn_msg.cget("text"))
    a.destroy()

elif SCN == "conflict":
    print("[冲突拦截] 两个文件算出同一个名字，必须拦下不执行")
    touch(S, ["a_01.mp4", "b_01.mp4"])
    a = app_for(S, mode="keepnum", tpl="X#", pad="0", which="last")
    a._rn_preview()
    check("一个都不放行", len(a.rn_plan) == 0, len(a.rn_plan))
    check("状态里报了冲突", "有问题" in a.lbl_rn_stat.cget("text"),
          a.lbl_rn_stat.cget("text"))
    rows = [a.tree_rn.item(i, "values")[2] for i in a.tree_rn.get_children()]
    check("列表里标出原因", all("重名" in r for r in rows), str(rows))
    a.destroy()

elif SCN == "renumber":
    print("[重新编号] 三种排序依据都要对")
    touch(S, ["b_9.mp4", "a_10.mp4", "c_2.mp4"])
    a = app_for(S, mode="renumber", tpl2="EP#", start="1", pad2="2",
                sort="名称（自然序）")
    a._rn_preview()
    got = [(p["old"], p["new"]) for p in a.rn_plan]
    check("按名称自然序", got == [("a_10.mp4", "EP01.mp4"), ("b_9.mp4", "EP02.mp4"),
                                ("c_2.mp4", "EP03.mp4")], str(got))
    a.var_rn_sort.set("原有序号")
    a._rn_preview()
    got = [(p["old"], p["new"]) for p in a.rn_plan]
    check("按原有序号 2<9<10", got == [("c_2.mp4", "EP01.mp4"), ("b_9.mp4", "EP02.mp4"),
                                     ("a_10.mp4", "EP03.mp4")], str(got))
    a.destroy()

elif SCN == "folder":
    print("[带上文件夹名] 分集目录摊平不会重名")
    touch(S / "第01集", ["01.mp4", "02.mp4"])
    touch(S / "第02集", ["01.mp4", "02.mp4"])
    a = app_for(S, mode="folder", recur=True, fpos="pre", sep="_")
    a._rn_preview()
    news = sorted(p["new"] for p in a.rn_plan)
    check("四个都带上了集号", news == ["第01集_01.mp4", "第01集_02.mp4",
                                    "第02集_01.mp4", "第02集_02.mp4"], str(news))
    check("摊平后不重名", len(set(news)) == 4)
    a.destroy()

elif SCN == "replace":
    print("[查找替换] 普通 + 多条 + 正则")
    touch(S, ["a_final_v2.mp4", "b_FINAL.mp4"])
    a = app_for(S, mode="replace", find="_final,_v2", repl="", case=False)
    a._rn_preview()
    m = {p["old"]: p["new"] for p in a.rn_plan}
    check("多条删除且不分大小写", m == {"a_final_v2.mp4": "a.mp4",
                                    "b_FINAL.mp4": "b.mp4"}, m)
    a.var_rn_find.set("_final"); a.var_rn_repl.set("_成片")
    a._rn_preview()
    m = {p["old"]: p["new"] for p in a.rn_plan}
    check("替换成新文字", m.get("a_final_v2.mp4") == "a_成片_v2.mp4", m)
    a.var_rn_regex.set(True)
    a.var_rn_find.set(r"_v(\d+)"); a.var_rn_repl.set(r"-版本\1")
    a._rn_preview()
    m = {p["old"]: p["new"] for p in a.rn_plan}
    check("正则带捕获组", m.get("a_final_v2.mp4") == "a_final-版本2.mp4", m)
    a.destroy()

elif SCN == "prefix":
    print("[前缀后缀] 后缀要加在扩展名前面")
    touch(S, ["01.mp4"])
    a = app_for(S, mode="prefix", prefix="剧名 ", suffix="_成片")
    a._rn_preview()
    m = {p["old"]: p["new"] for p in a.rn_plan}
    check("前后都加上且扩展名没动", m == {"01.mp4": "剧名 01_成片.mp4"}, m)
    a.destroy()

elif SCN == "undo":
    print("[撤回] 互相撞名的那种也要能还原")
    sizes = touch(S, ["01.mp4", "02.mp4", "03.mp4"])
    a = app_for(S, mode="renumber", tpl2="", start="2", pad2="2",
                sort="名称（自然序）")
    a._rn_preview(); a._rn_apply()
    a._rn_undo()
    now = {p.name: p.stat().st_size for p in S.iterdir() if p.suffix == ".mp4"}
    check("完全还原", now == sizes, str(now))
    check("没有临时文件残留", not list(S.glob(".vn*")))
    a.destroy()

print()
if FAIL:
    print(">>> %s 失败: %s" % (SCN, FAIL)); os._exit(1)
print(">>> %s 通过" % SCN)
os._exit(0)
