# -*- coding: utf-8 -*-
"""封面功能验证。重点：序号 1 和 01 要能配上、帧数要准、加完能去掉。"""
import json, os, shutil, subprocess, sys, threading
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
WORK_ROOT = Path(os.environ.get("VIDEO_TOOLBOX_TEST_ROOT", Path(__file__).parent / ".work"))
B = WORK_ROOT / "cv"
FF, FP = shutil.which("ffmpeg"), shutil.which("ffprobe")
SCN = sys.argv[1] if len(sys.argv) > 1 else "all"
CASES = ["match", "add", "roundtrip", "missing"]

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


def sh(*a):
    return subprocess.run(list(a), capture_output=True)


def mkv(dst, w=320, h=180, r=24, dur=2, audio=True):
    dst.parent.mkdir(parents=True, exist_ok=True)
    a = [FF, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=s=%dx%d:r=%s:d=%s" % (w, h, r, dur)]
    a += (["-f", "lavfi", "-i", "sine=f=440:d=%s" % dur, "-c:a", "aac"] if audio else ["-an"])
    a += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(dst)]
    subprocess.run(a, check=True)


def mkimg(dst, w=320, h=180, color="red"):
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "color=c=%s:s=%dx%d:d=0.04" % (color, w, h),
                    "-frames:v", "1", str(dst)], check=True)


def frames_of(f):
    r = sh(FP, "-v", "error", "-select_streams", "v:0", "-count_packets",
           "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(f))
    try:
        return int(r.stdout.decode().strip())
    except ValueError:
        return -1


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
    a.var_cv_which.set(vn.App.WHICH_LAST)   # 这些场景测的是数值配对本身
    a.var_nvenc.set(False); a.var_bscale.set("0.4")
    return a


def drive(app, steps):
    st = {"n": 0}
    def tick():
        if app.worker and app.worker.is_alive():
            app.after(250, tick); return
        if st["n"] >= len(steps):
            app.quit(); return
        f = steps[st["n"]]; st["n"] += 1
        f(app); app.after(300, tick)
    app.after(100, tick); app.mainloop()


S, Cv, O = B / ("v_" + SCN), B / ("c_" + SCN), B / ("o_" + SCN)

if SCN == "match":
    print("[配对] 1 和 01 / 001 必须认成同一集")
    for n in ("剧名EP1.mp4", "剧名EP02.mp4", "剧名EP010.mp4", "剧名EP11.mp4"):
        mkv(S / n, dur=1)
    for n in ("cover_01.jpg", "封面2.png", "10.jpg", "封面_011.jpg"):
        mkimg(Cv / n)
    app = newapp()
    app.var_cv_op.set("add"); app._cv_op_changed()
    app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(Cv))
    app.var_cv_frames.set("12")
    app._cv_preview()
    m = {p["video"].name: p["cover"].name for p in app.cv_plan}
    check("四个都配上了", len(m) == 4, m)
    check("EP1 配 cover_01", m.get("剧名EP1.mp4") == "cover_01.jpg", m)
    check("EP02 配 封面2", m.get("剧名EP02.mp4") == "封面2.png", m)
    check("EP010 配 10.jpg", m.get("剧名EP010.mp4") == "10.jpg", m)
    check("EP11 配 封面_011", m.get("剧名EP11.mp4") == "封面_011.jpg", m)
    app.destroy()

elif SCN == "add":
    print("[加封面] 帧数要准、画面尺寸不变、音轨还在")
    mkv(S / "EP01.mp4", 320, 180, r=24, dur=2)
    mkimg(Cv / "01.jpg", 640, 360, "blue")      # 故意不同尺寸，看会不会缩放
    before = frames_of(S / "EP01.mp4")
    app = newapp()
    app.var_cv_op.set("add"); app._cv_op_changed()
    app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(Cv)); app.var_cv_odir.set(str(O))
    app.var_cv_frames.set("24")
    drive(app, [lambda a: a._cv_preview(), lambda a: a._cv_start()])
    out = O / "EP01.mp4"
    check("产出存在", out.exists())
    if out.exists():
        after = frames_of(out)
        check("帧数正好多 24", abs((after - before) - 24) <= 2,
              "%d -> %d (差 %d)" % (before, after, after - before))
        r = sh(FP, "-v", "error", "-show_entries",
               "stream=codec_type,width,height", "-of", "json", str(out))
        st = json.loads(r.stdout)["streams"]
        v = next(x for x in st if x["codec_type"] == "video")
        check("分辨率没变", (v["width"], v["height"]) == (320, 180),
              "%dx%d" % (v["width"], v["height"]))
        check("音轨还在", any(x["codec_type"] == "audio" for x in st))
    app.destroy()

elif SCN == "roundtrip":
    print("[往返] 加完再去掉，帧数要回到原样")
    mkv(S / "EP01.mp4", 320, 180, r=24, dur=2)
    mkimg(Cv / "01.jpg", 320, 180, "green")
    orig = frames_of(S / "EP01.mp4")
    app = newapp()
    app.var_cv_op.set("add"); app._cv_op_changed()
    app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(Cv)); app.var_cv_odir.set(str(O))
    app.var_cv_frames.set("15")
    drive(app, [lambda a: a._cv_preview(), lambda a: a._cv_start()])
    mid = frames_of(O / "EP01.mp4")
    check("加完多了 15 帧", abs((mid - orig) - 15) <= 2, "%d -> %d" % (orig, mid))
    O2 = B / ("o2_" + SCN)
    app.var_cv_op.set("del"); app._cv_op_changed()
    app.var_cv_vdir.set(str(O)); app.var_cv_odir.set(str(O2))
    app.var_cv_frames.set("15")
    drive(app, [lambda a: a._cv_preview(), lambda a: a._cv_start()])
    back = frames_of(O2 / "EP01.mp4")
    check("去完回到原帧数", abs(back - orig) <= 2, "%d vs 原 %d" % (back, orig))
    app.destroy()

elif SCN == "missing":
    print("[缺封面] 没配上的要报出来，不能默默处理")
    for n in ("EP01.mp4", "EP02.mp4", "无编号.mp4"):
        mkv(S / n, dur=1)
    mkimg(Cv / "01.jpg")
    mkimg(Cv / "1.png")            # 和 01 同号，故意冲突
    app = newapp()
    app.var_cv_op.set("add"); app._cv_op_changed()
    app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(Cv))
    app.var_cv_frames.set("10")
    app._cv_preview()
    rows = [app.tree_cv.item(i, "values") for i in app.tree_cv.get_children()]
    states = {r[1]: r[3] for r in rows}
    check("同号封面被拦下", "同号" in states.get("EP01.mp4", ""), states)
    check("没封面的报出来", "没找到" in states.get("EP02.mp4", ""), states)
    check("无编号的报出来", "没有数字" in states.get("无编号.mp4", ""), states)
    check("一个都不放行", len(app.cv_plan) == 0, len(app.cv_plan))
    app.destroy()

print()
if FAIL:
    print(">>> %s 失败: %s" % (SCN, FAIL)); os._exit(1)
print(">>> %s 通过" % SCN)
os._exit(0)
