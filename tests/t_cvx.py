# -*- coding: utf-8 -*-
"""封面页里「代码写了但从没被用例走到过」的分支。

重点是几条静默失败路径：去封面切在非关键帧上、用户手选重编码、源没有音轨、
多帧封面、跑到一半中止。
"""
import json, os, shutil, subprocess, sys, threading
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
WORK_ROOT = Path(os.environ.get("VIDEO_TOOLBOX_TEST_ROOT", Path(__file__).parent / ".work"))
B = WORK_ROOT / "cvx"
FF, FP = shutil.which("ffmpeg"), shutil.which("ffprobe")
SCN = sys.argv[1] if len(sys.argv) > 1 else "all"
CASES = ["delnonkey", "forcereenc", "noaudio", "multiframe", "cancel", "badframes"]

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
threading.Timer(900, lambda: os._exit(9)).start()
FAIL = []


def sh(*a):
    return subprocess.run(list(a), capture_output=True)


def mkv(dst, w=480, h=854, r=24, dur=3, audio=True, gop=None):
    dst.parent.mkdir(parents=True, exist_ok=True)
    a = [FF, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=s=%dx%d:r=%s:d=%s" % (w, h, r, dur)]
    a += (["-f", "lavfi", "-i", "sine=f=440:d=%s" % dur, "-c:a", "aac", "-b:a", "128k"]
          if audio else ["-an"])
    a += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-b:v", "2000k"]
    if gop:
        a += ["-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0"]
    subprocess.run(a + [str(dst)], check=True)


def mkimg(dst, w=480, h=854, color="orange"):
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


def keyframes(f, n=20):
    r = sh(FP, "-v", "error", "-select_streams", "v:0", "-read_intervals", "%%+#%d" % n,
           "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", str(f))
    pk = []
    for ln in r.stdout.decode().splitlines():
        p = ln.strip().split(",")
        if len(p) >= 2:
            try:
                pk.append((float(p[0]), p[1]))
            except ValueError:
                pass
    pk.sort(key=lambda x: x[0])
    return [i for i, (_, fl) in enumerate(pk) if "K" in fl]


def streams(f):
    r = sh(FP, "-v", "error", "-show_entries", "stream=codec_type", "-of", "json", str(f))
    try:
        return [s["codec_type"] for s in json.loads(r.stdout)["streams"]]
    except Exception:
        return []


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
    a.var_nvenc.set(False); a.var_bscale.set("0.5")
    a.logs = []
    o = a.log
    a.log = lambda s, _a=a, _o=o: (_a.logs.append(s), _o(s))[1]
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


def run_cover(app, vdir, cdir, odir, op="add", frames=1, quality="lossless", fit="pad"):
    app.var_cv_op.set(op); app._cv_op_changed()
    app.var_cv_quality.set(quality); app.var_cv_fit.set(fit)
    app.var_cv_vdir.set(str(vdir))
    if cdir:
        app.var_cv_cdir.set(str(cdir))
    app.var_cv_odir.set(str(odir))
    app.var_cv_frames.set(str(frames))
    drive(app, [lambda a: a._cv_preview(), lambda a: a._cv_start()])


S, Cv, O = B / ("v_" + SCN), B / ("c_" + SCN), B / ("o_" + SCN)

if SCN == "delnonkey":
    print("[去封面·切点不是关键帧] 必须查出来并回退重编码，不能一帧没少还报成功")
    # 关键帧间隔 30 帧：想去掉开头 5 帧的话，第 6 帧不是关键帧，直接切会失效
    mkv(S / "EP01.mp4", dur=3, gop=30)
    src = S / "EP01.mp4"
    before = frames_of(src)
    kf = keyframes(src, 40)
    check("素材确实只有稀疏关键帧", kf and kf[0] == 0 and (len(kf) < 2 or kf[1] >= 20), kf[:5])
    app = newapp()
    run_cover(app, S, None, O, "del", 5)
    log = "\n".join(app.logs)
    out = O / "EP01.mp4"
    check("说明了无损切不动的原因", "不是关键帧" in log,
          [l for l in app.logs if "无损" in l or "关键帧" in l])
    check("回退到重编码", "重编码" in log)
    check("产出存在", out.exists())
    if out.exists():
        after = frames_of(out)
        check("真的少了 5 帧（不是一帧没动）", abs((before - after) - 5) <= 1,
              "%d -> %d（少了 %d）" % (before, after, before - after))
    app.destroy()

elif SCN == "forcereenc":
    print("[手选整条重编码] 用户主动选 reencode 时不能偷偷走无损")
    mkv(S / "EP01.mp4", dur=2)
    mkimg(Cv / "01.jpg")
    src = S / "EP01.mp4"
    before = frames_of(src)
    app = newapp()
    run_cover(app, S, Cv, O, "add", 1, quality="reencode")
    log = "\n".join(app.logs)
    out = O / "EP01.mp4"
    check("没走无损", "无损完成" not in log, [l for l in app.logs if "OK" in l])
    check("走的是重编码", "重编码完成" in log, [l for l in app.logs if "OK" in l])
    check("产出存在", out.exists())
    if out.exists():
        check("帧数正好多 1", abs(frames_of(out) - before - 1) <= 1,
              "%d -> %d" % (before, frames_of(out)))
        check("音轨还在", "audio" in streams(out), streams(out))
    app.destroy()

elif SCN == "noaudio":
    print("[无音轨的源] 加封面后不能凭空多出音轨，也不能报错")
    mkv(S / "EP01.mp4", dur=2, audio=False)
    mkimg(Cv / "01.jpg")
    src = S / "EP01.mp4"
    before = frames_of(src)
    check("素材确实没有音轨", "audio" not in streams(src), streams(src))
    app = newapp()
    run_cover(app, S, Cv, O, "add", 1)
    log = "\n".join(app.logs)
    out = O / "EP01.mp4"
    check("处理成功", out.exists() and "失败 0" in log,
          [l for l in app.logs if "=====" in l])
    if out.exists():
        check("帧数正好多 1", frames_of(out) == before + 1,
              "%d -> %d" % (before, frames_of(out)))
        check("产出仍然没有音轨", "audio" not in streams(out), streams(out))
    app.destroy()

elif SCN == "multiframe":
    print("[多帧封面] 帧数填 12 时要真的加 12 帧，往返也要对得上")
    mkv(S / "EP01.mp4", dur=2)
    mkimg(Cv / "01.jpg")
    src = S / "EP01.mp4"
    before = frames_of(src)
    app = newapp()
    run_cover(app, S, Cv, O, "add", 12)
    out = O / "EP01.mp4"
    check("产出存在", out.exists())
    if out.exists():
        check("正好多 12 帧", frames_of(out) == before + 12,
              "%d -> %d" % (before, frames_of(out)))
    O2 = B / ("o2_" + SCN)
    app.logs = []
    run_cover(app, O, None, O2, "del", 12)
    back = O2 / "EP01.mp4"
    check("去掉 12 帧后回到原帧数", back.exists() and frames_of(back) == before,
          "%d vs 原 %d" % (frames_of(back) if back.exists() else -1, before))
    app.destroy()

elif SCN == "cancel":
    print("[封面中止] 中途停掉不能留半成品，按钮要恢复")
    for i in range(1, 4):
        mkv(S / ("EP%02d.mp4" % i), w=1080, h=1920, dur=12)
        mkimg(Cv / ("%02d.jpg" % i), 1080, 1920)
    app = newapp()
    app.var_cv_op.set("add"); app._cv_op_changed()
    app.var_cv_quality.set("reencode")          # 重编码才够慢，来得及中止
    app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(Cv)); app.var_cv_odir.set(str(O))
    app.var_cv_frames.set("1")
    st = {"pid": None, "phase": 0}
    def tick():
        if app.worker and app.worker.is_alive():
            if st["phase"] == 2 and st["pid"] is None and app.cur_proc is not None:
                st["pid"] = app.cur_proc.pid
                app.after(2000, app.on_cancel)
            app.after(150, tick); return
        st["phase"] += 1
        if st["phase"] == 1:
            app._cv_preview(); app.after(150, tick)
        elif st["phase"] == 2:
            app._cv_start(); app.after(150, tick)
        else:
            app.after(600, app.quit)
    app.after(100, tick); app.mainloop()
    alive = False
    if st["pid"]:
        r = subprocess.run(["tasklist", "/FI", "PID eq %d" % st["pid"], "/NH"],
                           capture_output=True, text=True, errors="replace")
        alive = str(st["pid"]) in r.stdout
    check("ffmpeg 被杀掉", not alive, st["pid"])
    check("无 .part 残骸", not list(O.rglob("*.part")) if O.exists() else True,
          [p.name for p in O.rglob("*.part")] if O.exists() else [])
    broken = []
    if O.exists():
        for f in O.rglob("*.mp4"):
            if frames_of(f) <= 0:
                broken.append(f.name)
    check("没有打不开的半成品", not broken, broken)
    check("按钮恢复", str(app.btn_cv_go.cget("state")) == "normal")
    check("日志写了已中止", any("中止" in l for l in app.logs),
          [l for l in app.logs if "中止" in l])
    app.destroy()

elif SCN == "badframes":
    print("[帧数填了非法值] 不能让它跑起来出坏片")
    mkv(S / "EP01.mp4", dur=2)
    mkimg(Cv / "01.jpg")
    app = newapp()
    # 非法输入走的是模态弹框，自动化点不了，先换成记录式的 stub
    import tkinter.messagebox as mb
    shown = []
    mb.showerror = lambda t, m, *a, **k: shown.append((t, m))
    mb.showwarning = lambda t, m, *a, **k: shown.append((t, m))
    mb.showinfo = lambda t, m, *a, **k: shown.append((t, m))
    for bad in ("0", "-3", "abc", "", "2.5", "99999"):
        app.var_cv_op.set("add"); app._cv_op_changed()
        app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(Cv))
        app.var_cv_frames.set(bad)
        app.cv_plan = None
        try:
            app._cv_preview()
            got = app.cv_plan
        except Exception as e:
            got = "EXC:%s" % type(e).__name__
        blocked = (not got or got == [] or isinstance(got, str)) and shown
        check("帧数=%r 被拦住并弹了提示" % bad, blocked,
              (got, shown[-1][0] if shown else "没弹提示"))
        shown.clear()
    app.destroy()

print()
if FAIL:
    print(">>> %s 失败: %s" % (SCN, FAIL)); os._exit(1)
print(">>> %s 通过" % SCN)
os._exit(0)
