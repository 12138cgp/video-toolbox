# -*- coding: utf-8 -*-
"""总质检：界面 / 规格统一 / 损坏检测 / 分卷打包 / 中止。改名单独在 t_rn.py。"""
import json, os, shutil, subprocess, sys, threading, zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
WORK_ROOT = Path(os.environ.get("VIDEO_TOOLBOX_TEST_ROOT", Path(__file__).parent / ".work"))
B = WORK_ROOT / "qa"
FF, FP = shutil.which("ffmpeg"), shutil.which("ffprobe")
SCN = sys.argv[1] if len(sys.argv) > 1 else "all"
CASES = ["ui", "norm", "damage", "pack", "cancel"]

if SCN == "all":
    shutil.rmtree(B, ignore_errors=True); B.mkdir(parents=True)
    rc = 0
    for n in CASES:
        if subprocess.run([sys.executable, "-u", __file__, n]).returncode != 0:
            rc = 1
    print("\n" + "=" * 54)
    print("质检全部通过" if rc == 0 else ">>> 有场景未通过")
    raise SystemExit(rc)

B.mkdir(parents=True, exist_ok=True)
threading.Timer(600, lambda: os._exit(9)).start()
FAIL = []


def sh(*a):
    return subprocess.run(list(a), capture_output=True)


def mk(dst, w=320, h=180, r=24, dur=1, audio=True):
    dst.parent.mkdir(parents=True, exist_ok=True)
    a = [FF, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=s=%dx%d:r=%s:d=%s" % (w, h, r, dur)]
    a += (["-f", "lavfi", "-i", "sine=f=440:d=%s" % dur, "-c:a", "aac"] if audio else ["-an"])
    a += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(dst)]
    subprocess.run(a, check=True)


import video_normalizer as vn
vn.DPI_SCALE = vn.enable_dpi_awareness()
vn.scale_spacing()
vn.CONFIG_PATH = B / ("c_" + SCN + ".json")
# 也要盖掉老配置路径，否则会把源码目录里的 config.json 迁移进来
vn.LEGACY_CONFIG_PATH = B / ("legacy_" + SCN + ".json")
from video_normalizer import App, Job
ALL = [Job.STATUS_RES, Job.STATUS_ASPECT]


def check(n, c, d=""):
    print("  %s  %s%s" % ("PASS" if c else "FAIL", n, ("   " + str(d)) if d else ""))
    if not c:
        FAIL.append(n)


def newapp():
    a = App(); a.withdraw()
    a.var_nvenc.set(False); a.var_bscale.set("0.3")
    a.logs = []
    o = a.log
    a.log = lambda s, _a=a, _o=o: (_a.logs.append(s), _o(s))[1]
    return a


def drive(app, steps):
    st = {"n": 0}
    def tick():
        if app.worker and app.worker.is_alive():
            app.after(200, tick); return
        if st["n"] >= len(steps):
            app.quit(); return
        f = steps[st["n"]]; st["n"] += 1
        f(app); app.after(300, tick)
    app.after(100, tick); app.mainloop()


def vinfo(f):
    r = sh(FP, "-v", "error", "-select_streams", "v:0", "-show_entries",
           "stream=width,height,avg_frame_rate", "-of", "json", str(f))
    st = json.loads(r.stdout).get("streams") or []
    if not st:
        return None
    s = st[0]; n, d = s.get("avg_frame_rate", "0/1").split("/")
    return {"w": s["width"], "h": s["height"],
            "fps": (float(n) / float(d)) if float(d) else 0}


S, O = B / ("s_" + SCN), B / ("o_" + SCN)

if SCN == "ui":
    print("[界面] 正常窗口不溢出、小窗口可滚动、控件齐、主按钮唯一")
    # A withdrawn Tk window has 1px child viewports. Map transparently so
    # geometry and ScrollHost are measured, without showing a test window.
    from unittest.mock import patch
    with patch.object(App, "_welcome", lambda self: None):
        app = newapp()
    callback_errors = []
    app.report_callback_exception = lambda kind, value, tb: callback_errors.append(
        "%s: %s" % (kind.__name__, value))
    app.attributes("-alpha", 0.0); app.deiconify(); app.update()
    if len(sys.argv) > 2:  # Manual reproduction: qa.py ui 1004
        requested_width = int(sys.argv[2])
        app.minsize(1, 1)
        app.geometry("%dx%d" % (requested_width, app.winfo_height())); app.update()
        check("指定窗口宽度已生效", app.winfo_width() == requested_width,
              app.winfo_width())
    for k in ("norm", "rename", "pack", "maker", "cover", "concat", "guide"):
        app._show_page(k); app.update()
        host = app.pages[k]
        viewport, rw = host.cv.winfo_width(), app.page_body[k].winfo_reqwidth()
        check(k + " 实际可视区有效", viewport > 1, viewport)
        # Retain the no-overflow limit of the normal 1180 logical-pixel window,
        # accounting for the actual sidebar/scrollbar widths at this DPI.
        normal_viewport = round(1180 * vn.DPI_SCALE) - (app.winfo_width() - viewport)
        check(k + " 内容不超出正常窗口可视宽度", rw <= normal_viewport + 2,
              "%d vs %d" % (rw, normal_viewport))
        if rw > viewport + 2 and app.winfo_width() < round(1180 * vn.DPI_SCALE):
            region = tuple(float(v) for v in host.cv.cget("scrollregion").split())
            check(k + " 小屏横滚覆盖整页", host._shown["h"] and
                  host.hs.winfo_manager() == "grid" and len(region) == 4 and
                  region[2] - region[0] >= rw, (rw, viewport, region))
            host.cv.xview_moveto(1.0); app.update()
            left, right = host.cv.xview()
            check(k + " 小屏右侧内容可达", left > 0 and right >= 0.999, (left, right))
            host.cv.xview_moveto(0.0)
        else:
            check(k + " 页宽度不溢出", rw <= viewport + 2 and not host._shown["h"],
                  "%d vs viewport %d" % (rw, viewport))
    prim = [app.btn_scan.kind, app.btn_all.kind, app.btn_rn_prev.kind,
            app.btn_rn_go.kind, app.btn_pk_prev.kind, app.btn_pk_go.kind,
            app.btn_cv_prev.kind, app.btn_cv_go.kind, app.btn_cg_prev.kind, app.btn_cg_go.kind,
            app.btn_maker.kind]
    check("每页只有一个主按钮", prim.count("primary") == 6, str(prim))
    need = ("var_w var_h lbl_ratio var_tol var_codec var_fps var_bscale var_sharpen "
            "var_nvenc chk_nvenc var_silent btn_save var_indir var_outdir var_outmode "
            "lbl_outhint var_copyok btn_scan lbl_total lbl_duration lbl_ok lbl_res lbl_asp btn_res "
            "btn_asp var_fit btn_all btn_cancel pbar lbl_prog tree txt var_preset "
            "cb_preset").split()
    miss = [n for n in need if not hasattr(app, n)]
    check("33 个原控件都在", not miss, str(miss))
    check("五种改名方式的面板都在", len(app.rn_panels) == 5, sorted(app.rn_panels))
    check("日志有四个视图（规格/打包/封面/拼接）", len(app.log_views) == 4, len(app.log_views))
    app.log("[测试] x")
    app.update()
    got = [v.get("1.0", "end").strip() for v in app.log_views]
    check("所有视图都收到日志", all("[测试] x" in g for g in got), str(got))
    check("界面回调没有异常", not callback_errors, callback_errors)
    app.destroy()

elif SCN == "norm":
    print("[规格统一] 端到端 + 时长统计")
    for n, w, h, r in (("a.mp4", 1440, 2560, 24), ("b.mp4", 1080, 1920, 30),
                       ("c.mp4", 1920, 1080, 24), ("d.mov", 720, 1280, 24),
                       ("e.mkv", 1440, 2560, 24)):
        mk(S / n, w, h, r, dur=2)
    app = newapp()
    app.var_w.set("1440"); app.var_h.set("2560"); app.var_tol.set("0.01")
    app.var_indir.set(str(S)); app.var_outdir.set(str(O))
    app.var_fps.set("24"); app.var_copyok.set(True)
    drive(app, [lambda a: a.on_scan(), lambda a: a._start_process(ALL, "全部处理")])
    outs = sorted(p for p in O.rglob("*") if p.is_file())
    check("5 进 5 出", len(outs) == 5, len(outs))
    bad = [p.name for p in outs if (vinfo(p)["w"], vinfo(p)["h"]) != (1440, 2560)]
    check("全部 1440x2560", not bad, str(bad))
    check("全部 24fps", not [p for p in outs if abs(vinfo(p)["fps"] - 24) > 0.2])
    check("无 .part 残留", not list(O.rglob("*.part")))
    check("独立显示原脚本总时长", "时长统计（原脚本）：共 5 个 · 总时长" in
          app.lbl_duration.cget("text"), app.lbl_duration.cget("text"))
    check("转码清单不混用统计时长", "转码清单 5 个" in app.lbl_total.cget("text") and
          "总时长" not in app.lbl_total.cget("text"), app.lbl_total.cget("text"))
    app.destroy()

elif SCN == "damage":
    print("[损坏检测] 截断被拦、好文件不误杀")
    mk(B / "g.mp4", 640, 360, dur=2)
    sh(FF, "-hide_banner", "-loglevel", "error", "-y", "-i", str(B / "g.mp4"),
       "-c", "copy", "-movflags", "+faststart", str(B / "fs.mp4"))
    d = (B / "fs.mp4").read_bytes()
    S.mkdir(parents=True, exist_ok=True)
    (S / "截断.mp4").write_bytes(d[:int(len(d) * 0.5)])
    mk(S / "好的.mp4", 640, 360, dur=2)
    app = newapp()
    app.var_w.set("1440"); app.var_h.set("2560"); app.var_tol.set("0.01")
    app.var_indir.set(str(S)); app.var_outdir.set(str(O))
    drive(app, [lambda a: a.on_scan(), lambda a: a._start_process(ALL, "全部处理")])
    names = set(p.name for p in O.rglob("*.mp4"))
    check("截断源被拦", "截断.mp4" not in names, str(names))
    check("好文件产出", "好的.mp4" in names)
    app.destroy()

elif SCN == "pack":
    print("[分卷打包] 分卷 + 跳过 + 内容完整 + 日志可见")
    for i in list(range(1, 7)) + [99]:
        mk(S / ("EP%02d.mp4" % i), 960, 540, dur=4)
    tot = sum(p.stat().st_size for p in S.glob("*.mp4"))
    app = newapp()
    app.var_pk_dir.set(str(S))
    app.var_pk_size.set("%.6f" % max(0.001, tot / 2.5 / 1024 ** 3))
    app.var_pk_skip.set("99")
    app._pk_preview()
    check("切成多卷", len(app.pk_plan) >= 2, len(app.pk_plan))
    check("EP99 跳过", sum(len(p["files"]) for p in app.pk_plan) == 6)
    import tkinter.messagebox as mb
    mb.askokcancel = lambda *a, **k: True
    drive(app, [lambda a: a._pk_start()])
    zips = sorted(S.glob("*.zip"))
    check("zip 都生成", len(zips) == len(app.pk_plan), [z.name for z in zips])
    check("无 .part 残留", not list(S.glob("*.part")))
    n, okz = 0, True
    for z in zips:
        with zipfile.ZipFile(z) as zf:
            n += len(zf.namelist())
            if zf.testzip() is not None:
                okz = False
    check("zip 内容完整", okz)
    check("文件数对得上", n == 6, n)
    check("打包日志在本页可见", "打包" in app.txt_pk.get("1.0", "end"),
          app.txt_pk.get("1.0", "end")[:60])
    app.destroy()

elif SCN == "cancel":
    print("[中止] 转码中途中止不留残骸")
    for i in range(3):
        mk(S / ("long%d.mp4" % i), 1080, 1920, dur=14)
    app = newapp()
    app.var_w.set("1440"); app.var_h.set("2560"); app.var_tol.set("0.01")
    app.var_indir.set(str(S)); app.var_outdir.set(str(O)); app.var_copyok.set(False)
    st = {"pid": None, "phase": 0}
    def tick():
        if app.worker and app.worker.is_alive():
            if st["phase"] == 2 and st["pid"] is None and app.cur_proc is not None:
                st["pid"] = app.cur_proc.pid
                app.after(1500, app.on_cancel)
            app.after(150, tick); return
        st["phase"] += 1
        if st["phase"] == 1:
            app.on_scan(); app.after(150, tick)
        elif st["phase"] == 2:
            app._start_process(ALL, "全部处理"); app.after(150, tick)
        else:
            app.after(500, app.quit)
    app.after(100, tick); app.mainloop()
    alive = False
    if st["pid"]:
        r = subprocess.run(["tasklist", "/FI", "PID eq %d" % st["pid"], "/NH"],
                           capture_output=True, text=True, errors="replace")
        alive = str(st["pid"]) in r.stdout
    check("ffmpeg 被杀掉", not alive, st["pid"])
    check("无 .part 残骸", not list(O.rglob("*.part")) if O.exists() else True)
    broken = []
    if O.exists():
        for f in O.rglob("*.mp4"):
            rr = sh(FP, "-v", "error", "-show_entries", "format=duration",
                    "-of", "csv=p=0", str(f))
            if rr.returncode != 0 or not rr.stdout.strip():
                broken.append(f.name)
    check("没有损坏半成品", not broken, str(broken))
    check("按钮恢复", str(app.btn_scan.cget("state")) == "normal")
    app.destroy()

print()
if FAIL:
    print(">>> %s 失败: %s" % (SCN, FAIL)); os._exit(1)
print(">>> %s 通过" % SCN)
os._exit(0)
