# -*- coding: utf-8 -*-
"""按 EP 标记取序号：这是为了堵住「名字里本来就带数字」导致的静默错配。"""
import os, shutil, subprocess, sys, threading
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
WORK_ROOT = Path(os.environ.get("VIDEO_TOOLBOX_TEST_ROOT", Path(__file__).parent / ".work"))
B = WORK_ROOT / "mark"
FF = shutil.which("ffmpeg")
SCN = sys.argv[1] if len(sys.argv) > 1 else "all"
CASES = ["pair", "trap", "novideo", "nocover", "multi", "rename"]

if SCN == "all":
    shutil.rmtree(B, ignore_errors=True); B.mkdir(parents=True)
    rc = 0
    for n in CASES:
        if subprocess.run([sys.executable, "-u", __file__, n]).returncode != 0:
            rc = 1
    print("\n" + "=" * 54)
    print("全部通过" if rc == 0 else ">>> 有场景未通过")
    raise SystemExit(rc)

B.mkdir(parents=True, exist_ok=True)
threading.Timer(600, lambda: os._exit(9)).start()
FAIL = []


def mkv(dst, dur=1):
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "testsrc2=s=320x180:r=24:d=%s" % dur, "-c:v", "libx264",
                    "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-an", str(dst)],
                   check=True)


def mkimg(dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "color=c=red:s=320x180:d=0.04", "-frames:v", "1", str(dst)],
                   check=True)


import video_normalizer as vn
vn.DPI_SCALE = vn.enable_dpi_awareness()
vn.scale_spacing()
vn.CONFIG_PATH = B / ("c_" + SCN + ".json")
# 也要盖掉老配置路径，否则会把源码目录里的 config.json 迁移进来
vn.LEGACY_CONFIG_PATH = B / ("legacy_" + SCN + ".json")
from video_normalizer import App


def check(n, c, d=""):
    print("  %s  %s%s" % ("PASS" if c else "FAIL", n, ("   " + str(d)) if d else ""))
    if not c:
        FAIL.append(n)


def newapp():
    a = App(); a.withdraw()
    a.var_nvenc.set(False)
    return a


def rows(app):
    return [app.tree_cv.item(i, "values") for i in app.tree_cv.get_children()]


S, Cv = B / ("v_" + SCN), B / ("c_" + SCN)

if SCN == "pair":
    print("[标记配对] 默认就该按 EP 后面的数字配，不看别的数字")
    for n in ("剧名EP01.mp4", "剧名EP02.mp4", "剧名EP10.mp4"):
        mkv(S / n)
    for n in ("封面EP1.jpg", "封面EP002.png", "封面EP10.jpg"):
        mkimg(Cv / n)
    app = newapp()
    check("默认口径就是标记", app.var_cv_which.get() == App.WHICH_MARK,
          app.var_cv_which.get())
    check("默认标记是 EP", app.var_cv_marker.get() == "EP", app.var_cv_marker.get())
    app.var_cv_op.set("add"); app._cv_op_changed()
    app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(Cv))
    app._cv_preview()
    m = {p["video"].name: p["cover"].name for p in app.cv_plan}
    check("三个都配上", len(m) == 3, m)
    check("EP01 配 封面EP1（1 和 01 同一集）", m.get("剧名EP01.mp4") == "封面EP1.jpg", m)
    check("EP02 配 封面EP002", m.get("剧名EP02.mp4") == "封面EP002.png", m)
    check("EP10 配 封面EP10（不会被 EP1 抢走）", m.get("剧名EP10.mp4") == "封面EP10.jpg", m)
    check("没有问题提示条", not bool(app.lbl_cv_trouble.winfo_manager()))
    app.destroy()

elif SCN == "trap":
    print("[老口径会踩的坑] 名字自带数字时，标记模式必须取对")
    for n in ("剧名EP01_1080p.mp4", "剧名EP02 (2).mp4", "4K版 剧名EP03.mp4"):
        mkv(S / n)
    for n in ("封面EP01.jpg", "封面EP02.jpg", "封面EP03.jpg"):
        mkimg(Cv / n)
    app = newapp()
    app.var_cv_op.set("add"); app._cv_op_changed()
    app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(Cv))
    app._cv_preview()
    m = {p["video"].name: p["cover"].name for p in app.cv_plan}
    check("EP01_1080p 取到 1 不是 1080",
          m.get("剧名EP01_1080p.mp4") == "封面EP01.jpg", m)
    check("EP02 (2) 取到 2 不是括号里的 2 之外的东西",
          m.get("剧名EP02 (2).mp4") == "封面EP02.jpg", m)
    check("4K版...EP03 取到 3 不是 4", m.get("4K版 剧名EP03.mp4") == "封面EP03.jpg", m)
    # 同一批素材换成老口径，应该配错 —— 证明这个改动确实有意义
    app.var_cv_which.set(App.WHICH_LAST)
    app._cv_preview()
    m2 = {p["video"].name: p["cover"].name for p in app.cv_plan}
    check("换回「最后一组数字」确实会配错（对照组）", m2 != m, m2)
    app.destroy()

elif SCN == "novideo":
    print("[视频没有 EP] 要拦下、说清楚、并给下一步")
    for n in ("第01集_v2.mp4", "第02集_v2.mp4", "剧名EP03.mp4"):
        mkv(S / n)
    mkimg(Cv / "封面EP03.jpg")
    app = newapp()
    app.var_cv_op.set("add"); app._cv_op_changed()
    app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(Cv))
    app._cv_preview()
    st = {r[1]: r[3] for r in rows(app)}
    check("没 EP 的两个被标出来",
          sum(1 for v in st.values() if "没有" in v and "EP" in v) == 2, st)
    check("有 EP 的那个正常配上", len(app.cv_plan) == 1, len(app.cv_plan))
    check("提示条出现了", bool(app.lbl_cv_trouble.winfo_manager()))
    tip = app.lbl_cv_trouble.cget("text")
    check("提示里给了三条可执行的路",
          "批量改名" in tip and "标记框" in tip and App.WHICH_LAST in tip, tip[:120])
    app.destroy()

elif SCN == "nocover":
    print("[封面没有 EP] 原来是默默跳过的，现在必须报出来")
    for n in ("剧名EP01.mp4", "剧名EP02.mp4"):
        mkv(S / n)
    for n in ("01.jpg", "02.jpg"):        # 封面只有裸数字，没有 EP
        mkimg(Cv / n)
    app = newapp()
    app.var_cv_op.set("add"); app._cv_op_changed()
    app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(Cv))
    app._cv_preview()
    check("一个都配不上", len(app.cv_plan) == 0, len(app.cv_plan))
    check("提示条出现了", bool(app.lbl_cv_trouble.winfo_manager()))
    tip = app.lbl_cv_trouble.cget("text")
    check("说清楚了是封面那边的问题", "封面：" in tip, tip[:140])
    check("举了具体是哪几个文件", "01.jpg" in tip, tip[:200])
    check("开始处理按钮是灰的", str(app.btn_cv_go.cget("state")) == "disabled")
    app.destroy()

elif SCN == "multi":
    print("[多个标记] 填 EP,第 时两种命名要同时认")
    for n in ("剧名EP01.mp4", "第02集.mp4"):
        mkv(S / n)
    for n in ("封面EP01.jpg", "封面第02集.jpg"):
        mkimg(Cv / n)
    app = newapp()
    app.var_cv_op.set("add"); app._cv_op_changed()
    app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(Cv))
    app._cv_preview()
    check("只填 EP 时只配上一个", len(app.cv_plan) == 1, len(app.cv_plan))
    app.var_cv_marker.set("EP,第")
    app._cv_preview()
    m = {p["video"].name: p["cover"].name for p in app.cv_plan}
    check("填 EP,第 之后两个都配上", len(m) == 2, m)
    check("第02集 配 封面第02集", m.get("第02集.mp4") == "封面第02集.jpg", m)
    check("问题提示条收起来了", not bool(app.lbl_cv_trouble.winfo_manager()))
    app.destroy()

elif SCN == "rename":
    print("[改名页] 默认仍是「最后一组数字」，但切到标记也要好用")
    for n in ("aaaa1.mp4", "aaaa2.mp4", "aaaa10.mp4"):
        (S).mkdir(parents=True, exist_ok=True); (S / n).write_bytes(b"x")
    app = newapp()
    check("改名页默认是最后一组数字", app.var_rn_which.get() == App.WHICH_LAST,
          app.var_rn_which.get())
    app.var_rn_dir.set(str(S)); app.var_rn_mode.set("keepnum"); app._rn_mode_changed()
    app.var_rn_tpl.set("剧名EP#"); app.var_rn_pad.set("2")
    app._rn_preview()
    m = {r["old"]: r["new"] for r in app.rn_plan}
    check("aaaa 这种没有标记的名字照样能改（不能被拦死）",
          m == {"aaaa1.mp4": "剧名EP01.mp4", "aaaa2.mp4": "剧名EP02.mp4",
                "aaaa10.mp4": "剧名EP10.mp4"}, m)
    # 切到标记模式，源名里带干扰数字
    S2 = B / "v_rename2"
    for n in ("剧名EP01_1080p.mp4", "剧名EP02_1080p.mp4"):
        S2.mkdir(parents=True, exist_ok=True); (S2 / n).write_bytes(b"x")
    app.var_rn_dir.set(str(S2))
    app.var_rn_which.set(App.WHICH_LAST)
    app.var_rn_tpl.set("新名EP#"); app.var_rn_pad.set("2")
    app._rn_preview()
    m_last = {r["old"]: r["new"] for r in app.rn_plan}
    rows_last = [app.tree_rn.item(i, "values") for i in app.tree_rn.get_children()]
    app.var_rn_which.set(App.WHICH_MARK)
    app._rn_preview()
    m_mark = {r["old"]: r["new"] for r in app.rn_plan}
    # 老口径给两个文件都取到 1080，算出同一个新名字 —— 好在重名检测会拦下来，
    # 不会静默串号。这也是改名页可以继续把「最后一组数字」当默认值的依据。
    check("老口径把两个都取成 1080 并被重名拦下（对照组）",
          len(m_last) == 0 and any("重名" in str(r) for r in rows_last),
          (m_last, rows_last))
    check("标记口径取到 01 / 02",
          m_mark == {"剧名EP01_1080p.mp4": "新名EP01.mp4",
                     "剧名EP02_1080p.mp4": "新名EP02.mp4"}, m_mark)
    app.destroy()

print()
if FAIL:
    print(">>> %s 失败: %s" % (SCN, FAIL)); os._exit(1)
print(">>> %s 通过" % SCN)
os._exit(0)
