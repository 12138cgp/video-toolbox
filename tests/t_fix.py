# -*- coding: utf-8 -*-
"""这一轮修掉的 11 个问题，每条一个回归用例。

都是「跑完了但结果是错的 / 会留残骸 / 会静默覆盖」这一类，不是崩溃。
"""
import json, os, shutil, subprocess, sys, threading, zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
WORK_ROOT = Path(os.environ.get("VIDEO_TOOLBOX_TEST_ROOT", Path(__file__).parent / ".work"))
B = WORK_ROOT / "fix"
FF, FP = shutil.which("ffmpeg"), shutil.which("ffprobe")
SCN = sys.argv[1] if len(sys.argv) > 1 else "all"
CASES = ["rn_lock", "rn_undo_dir", "rn_badchar", "rn_deep",
         "cv_over", "cv_del_protect", "cv_stale", "cv_badframes", "cv_reenc_ok",
         "pk_stale", "pk_samezip", "norm_outdir"]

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
threading.Timer(1200, lambda: os._exit(9)).start()
FAIL = []


def mkv(dst, w=320, h=180, dur=1, audio=True):
    dst.parent.mkdir(parents=True, exist_ok=True)
    a = [FF, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=s=%dx%d:r=24:d=%s" % (w, h, dur)]
    a += (["-f", "lavfi", "-i", "sine=f=440:d=%s" % dur, "-c:a", "aac"]
          if audio else ["-an"])
    subprocess.run(a + ["-c:v", "libx264", "-preset", "ultrafast",
                        "-pix_fmt", "yuv420p", str(dst)], check=True)


def mkimg(dst, w=320, h=180):
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "color=c=orange:s=%dx%d:d=0.04" % (w, h),
                    "-frames:v", "1", str(dst)], check=True)


def frames_of(f):
    r = subprocess.run([FP, "-v", "error", "-select_streams", "v:0", "-count_packets",
                        "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0",
                        str(f)], capture_output=True)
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

import tkinter.messagebox as mb
POPUPS = []
mb.showinfo = lambda t, m, *a, **k: POPUPS.append(("info", t, m))
mb.showwarning = lambda t, m, *a, **k: POPUPS.append(("warn", t, m))
mb.showerror = lambda t, m, *a, **k: POPUPS.append(("error", t, m))
mb.askokcancel = lambda *a, **k: True

from video_normalizer import App, Job


def check(n, c, d=""):
    print("  %s  %s%s" % ("PASS" if c else "FAIL", n, ("   " + str(d)) if d else ""))
    if not c:
        FAIL.append(n)


def newapp():
    POPUPS.clear()
    a = App(); a.withdraw()
    a.var_nvenc.set(False); a.var_bscale.set("0.4")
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


def tmps(root):
    return [p.name for p in Path(root).rglob("*") if p.suffix.lower() == ".tmp"]


S = B / ("s_" + SCN)

# ---------------------------------------------------------------- 改名
if SCN == "rn_lock":
    print("[两阶段第一阶段失败] 不能整批中断、不能留 .tmp、消息不能骗人")
    S.mkdir(parents=True, exist_ok=True)
    for i in range(1, 6):
        (S / ("%02d.mp4" % i)).write_bytes(bytes([i]) * 100)
    app = newapp()
    app.var_rn_dir.set(str(S))
    app.var_rn_mode.set("renumber"); app._rn_mode_changed()
    app.var_rn_tpl2.set("#"); app.var_rn_start.set("2"); app.var_rn_pad2.set("2")
    app._rn_preview()
    check("算出整体挪一位", len(app.rn_plan) == 5, len(app.rn_plan))
    # 占住第 3 个文件：Windows 上有打开的句柄时 os.rename 会失败
    holder = open(S / "03.mp4", "rb")
    try:
        drive(app, [lambda a: a._rn_apply()])
    finally:
        holder.close()
    left = sorted(p.name for p in S.iterdir())
    check("没有 .tmp 残骸留下", not tmps(S), tmps(S))
    # 两阶段是一条链，断一环就整批退回 —— 宁可一个不改，也不留下
    # 「既回不去原名、也占不到目标名」的文件
    check("整批原样退回，一个都没改",
          left == ["01.mp4", "02.mp4", "03.mp4", "04.mp4", "05.mp4"], left)
    check("内容也没串",
          all((S / ("%02d.mp4" % i)).read_bytes() == bytes([i]) * 100
              for i in range(1, 6)))
    msg = app.lbl_rn_msg.cget("text")
    check("结果里如实报了失败数", "失败" in msg and "改好 0 个" in msg, msg)
    err = [p for p in POPUPS if p[0] == "error"]
    check("提示说清楚了「没有任何文件被改动」",
          any("没有任何文件被改动" in p[2] for p in err), err)
    check("没有再骗用户「可以撤回」",
          all("已经改好的可以用" not in p[2] for p in err), err)
    app.destroy()

elif SCN == "rn_undo_dir":
    print("[撤回·目录也被改名] 目录里的文件必须能还原回来")
    (S / "第01集").mkdir(parents=True, exist_ok=True)
    (S / "第02集").mkdir(parents=True, exist_ok=True)
    for d, n in (("第01集", "a1.mp4"), ("第01集", "a2.mp4"), ("第02集", "b1.mp4")):
        (S / d / n).write_bytes(d.encode() + n.encode())
    before = {str(p.relative_to(S)): p.read_bytes()
              for p in S.rglob("*") if p.is_file()}
    app = newapp()
    app.var_rn_dir.set(str(S))
    app.var_rn_recur.set(True); app.var_rn_dirs.set(True); app.var_rn_vid.set(False)
    app.var_rn_mode.set("prefix"); app._rn_mode_changed()
    app.var_rn_prefix.set("新_")
    app._rn_preview()
    check("目录和文件都进了计划", len(app.rn_plan) == 5, len(app.rn_plan))
    drive(app, [lambda a: a._rn_apply()])
    after = sorted(str(p.relative_to(S)) for p in S.rglob("*"))
    check("目录改名了", any("新_第01集" in x for x in after), after)
    check("目录里的文件也改名了", any("新_a1.mp4" in x for x in after), after)
    drive(app, [lambda a: a._rn_undo()])
    back = {str(p.relative_to(S)): p.read_bytes()
            for p in S.rglob("*") if p.is_file()}
    check("撤回后完全回到原样", back == before,
          sorted(back) if back != before else "")
    check("没有 .tmp 残骸", not tmps(S), tmps(S))
    app.destroy()

elif SCN == "rn_badchar":
    print("[非法名字] 冒号 / 结尾空格点 / 保留设备名 都要拦下")
    S.mkdir(parents=True, exist_ok=True)
    (S / "01.mp4").write_bytes(b"x")
    app = newapp()
    app.var_rn_dir.set(str(S))
    app.var_rn_mode.set("prefix"); app._rn_mode_changed()
    app.var_rn_prefix.set("剧名: "); app.var_rn_suffix.set("")
    app._rn_preview()
    rows = [app.tree_rn.item(i, "values") for i in app.tree_rn.get_children()]
    check("前缀里的冒号被拦下",
          len(app.rn_plan) == 0 and any("禁止字符" in str(r) for r in rows), rows)
    # CON01.mp4 在 Windows 上是合法的，只有整个主名就是 CON 才犯规。
    # 用查找替换把 01 换成 CON，得到 CON.mp4
    app.var_rn_prefix.set("")
    app.var_rn_mode.set("replace"); app._rn_mode_changed()
    app.var_rn_find.set("01"); app.var_rn_repl.set("CON")
    app._rn_preview()
    rows = [app.tree_rn.item(i, "values") for i in app.tree_rn.get_children()]
    check("CON.mp4（保留设备名）被拦下",
          len(app.rn_plan) == 0 and any("保留设备名" in str(r) for r in rows), rows)
    check("CON01.mp4 这种合法名字不该误伤", "CON01" not in App.RENAME_RESERVED)
    # 结尾的空格只有目录名会踩到（文件名后面还有扩展名兜着）
    D = B / "d_rn_badchar"
    (D / "第01集").mkdir(parents=True, exist_ok=True)
    (D / "第01集" / "x.mp4").write_bytes(b"x")
    app.var_rn_dir.set(str(D))
    app.var_rn_dirs.set(True); app.var_rn_vid.set(False); app.var_rn_recur.set(False)
    app.var_rn_mode.set("prefix"); app._rn_mode_changed()
    app.var_rn_prefix.set(""); app.var_rn_suffix.set(" ")
    app._rn_preview()
    rows = [app.tree_rn.item(i, "values") for i in app.tree_rn.get_children()]
    check("目录名结尾带空格被拦下",
          len(app.rn_plan) == 0 and any("结尾" in str(r) for r in rows), rows)
    check("原文件一点没动", [p.name for p in S.iterdir()] == ["01.mp4"],
          [p.name for p in S.iterdir()])
    app.destroy()

elif SCN == "rn_deep":
    print("[重新编号+改目录名+递归] 排序被打乱后仍要先改里层再改外层")
    for d in ("A", "B"):
        (S / d).mkdir(parents=True, exist_ok=True)
        for i in (1, 2):
            (S / d / ("%s%d.mp4" % (d.lower(), i))).write_bytes(b"x" * (i + 1))
    n_before = sum(1 for p in S.rglob("*") if p.is_file())
    app = newapp()
    app.var_rn_dir.set(str(S))
    app.var_rn_recur.set(True); app.var_rn_dirs.set(True); app.var_rn_vid.set(False)
    app.var_rn_mode.set("renumber"); app._rn_mode_changed()
    app.var_rn_tpl2.set("N#"); app.var_rn_start.set("1"); app.var_rn_pad2.set("2")
    app._rn_preview()
    n_plan = len(app.rn_plan)
    drive(app, [lambda a: a._rn_apply()])
    msg = app.lbl_rn_msg.cget("text")
    check("一个都没失败", "失败" not in msg, msg)
    check("改好的数量对得上计划", ("改好 %d 个" % n_plan) in msg, (msg, n_plan))
    check("文件一个不少", sum(1 for p in S.rglob("*") if p.is_file()) == n_before,
          sorted(str(p.relative_to(S)) for p in S.rglob("*")))
    check("没有 .tmp 残骸", not tmps(S), tmps(S))
    app.destroy()

# ---------------------------------------------------------------- 封面
elif SCN == "cv_over":
    print("[封面输出已存在] 默认跳过并说明，勾了才覆盖")
    mkv(S / "剧名EP01.mp4", dur=1)
    mkimg(B / ("c_" + SCN) / "封面EP01.jpg")
    O = B / ("o_" + SCN)
    app = newapp()
    app.var_cv_op.set("add"); app._cv_op_changed()
    app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(B / ("c_" + SCN)))
    app.var_cv_odir.set(str(O)); app.var_cv_frames.set("1")
    drive(app, [lambda a: a._cv_preview(), lambda a: a._cv_start()])
    out = O / "剧名EP01.mp4"
    check("第一遍出片", out.exists())
    first = out.stat().st_mtime_ns if out.exists() else 0
    app.logs = []
    drive(app, [lambda a: a._cv_preview(), lambda a: a._cv_start()])
    log = "\n".join(app.logs)
    check("第二遍跳过没覆盖", "[已存在]" in log and out.stat().st_mtime_ns == first,
          [l for l in app.logs if "已存在" in l])
    check("汇总里报了跳过数", "跳过 1" in log, [l for l in app.logs if "=====" in l])
    app.var_cv_over.set(True)
    app.logs = []
    drive(app, [lambda a: a._cv_preview(), lambda a: a._cv_start()])
    check("勾了覆盖之后真的重做了", out.stat().st_mtime_ns != first,
          "\n".join(l for l in app.logs if "OK" in l or "已存在" in l))
    app.destroy()

elif SCN == "cv_del_protect":
    original = S / "season" / "EP01.mp4"
    mkv(original)
    source_bytes = original.read_bytes()
    app = newapp()
    app.var_cv_op.set("del"); app._cv_op_changed()
    app.var_cv_vdir.set(str(S)); app.var_cv_odir.set(str(original.parent))
    app.var_cv_recur.set(True); app.var_cv_frames.set("1"); app.var_cv_over.set(True)
    app._cv_preview()
    app._cv_start()
    check("拒绝覆盖递归输入的原片", any(p[1] == "输出与原片重合" for p in POPUPS)
          and original.read_bytes() == source_bytes)
    output = B / "previous-episode.mp4"
    output.write_bytes(source_bytes)
    stats = app._video_stats
    def stop_at_verification(path, *args):
        if Path(path) != original:
            app.cancel_flag.set()
        return stats(path, *args)
    app._video_stats = stop_at_verification
    cfg = dict(app.cfg, cv_op="del", cv_frames=1, cv_quality="reencode", use_nvenc=False)
    success = app._cv_one({"video": original}, output, cfg, 1, 1)
    check("中止最终校验保留上一版成品", not success and app.cancel_flag.is_set()
          and output.read_bytes() == source_bytes)
    app.destroy()

elif SCN == "cv_stale":
    print("[配对之后改设置] 必须作废旧计划，不能按新参数跑旧清单")
    mkv(S / "剧名EP01.mp4", dur=1)
    mkimg(B / ("c_" + SCN) / "封面EP01.jpg")
    O = B / ("o_" + SCN)
    app = newapp()
    app.var_cv_op.set("add"); app._cv_op_changed()
    app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(B / ("c_" + SCN)))
    app.var_cv_odir.set(str(O)); app.var_cv_frames.set("1")
    app._cv_preview()
    check("先配上了", len(app.cv_plan) == 1, len(app.cv_plan))
    app.var_cv_op.set("del"); app._cv_op_changed()      # 偷偷切成去封面
    POPUPS.clear()
    app._cv_start()
    check("被拦下了", app.worker is None or not app.worker.is_alive())
    check("计划已作废", len(app.cv_plan) == 0, len(app.cv_plan))
    check("弹了「设置已变」", any("设置已变" in p[1] for p in POPUPS), POPUPS)
    check("没有产出", not O.exists() or not list(O.glob("*.mp4")),
          [p.name for p in O.glob("*.mp4")] if O.exists() else [])
    app.destroy()

elif SCN == "cv_badframes":
    print("[配对后把帧数改成非法值] 不能把界面卡在「忙」")
    mkv(S / "剧名EP01.mp4", dur=1)
    mkimg(B / ("c_" + SCN) / "封面EP01.jpg")
    app = newapp()
    app.var_cv_op.set("add"); app._cv_op_changed()
    app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(B / ("c_" + SCN)))
    app.var_cv_odir.set(str(B / ("o_" + SCN))); app.var_cv_frames.set("1")
    app._cv_preview()
    for bad in ("0", "-3", "abc", ""):
        app.cv_key = app._cv_key()      # 只测帧数这一条，别被「设置已变」抢先拦掉
        app.var_cv_frames.set(bad)
        app.cv_key = app._cv_key()
        POPUPS.clear()
        app._cv_start()
        app.update()
        busy = str(app.btn_cv_go.cget("state")) == "disabled" and app.worker is None
        check("帧数=%r 被拦且界面没卡死" % bad,
              app.worker is None and str(app.btn_cv_prev.cget("state")) == "normal",
              (POPUPS[-1] if POPUPS else "没弹提示",
               str(app.btn_cv_prev.cget("state"))))
    app.destroy()

elif SCN == "cv_reenc_ok":
    print("[重编码帧数硬校验] 正常片子不能被误杀")
    mkv(S / "剧名EP01.mp4", dur=2)
    mkimg(B / ("c_" + SCN) / "封面EP01.jpg")
    O = B / ("o_" + SCN)
    before = frames_of(S / "剧名EP01.mp4")
    app = newapp()
    app.var_cv_op.set("add"); app._cv_op_changed()
    app.var_cv_quality.set("reencode")
    app.var_cv_vdir.set(str(S)); app.var_cv_cdir.set(str(B / ("c_" + SCN)))
    app.var_cv_odir.set(str(O)); app.var_cv_frames.set("1")
    drive(app, [lambda a: a._cv_preview(), lambda a: a._cv_start()])
    out = O / "剧名EP01.mp4"
    log = "\n".join(app.logs)
    check("正常重编码仍算成功", out.exists() and "失败 0" in log,
          [l for l in app.logs if "=====" in l or "失败" in l])
    if out.exists():
        check("帧数正好多 1", frames_of(out) == before + 1,
              "%d -> %d" % (before, frames_of(out)))
    app.destroy()

# ---------------------------------------------------------------- 打包
elif SCN == "pk_stale":
    print("[预览失败后] 旧计划必须作废，不能拿旧清单去打包")
    for i in (1, 2, 3):
        mkv(S / ("EP%02d.mp4" % i), 640, 360, dur=2)
    app = newapp()
    app.var_pk_dir.set(str(S)); app.var_pk_size.set("1"); app.var_pk_skip.set("")
    app._pk_preview()
    check("先预览成功", len(app.pk_plan) >= 1, len(app.pk_plan))
    app.var_pk_size.set("这不是数字")
    POPUPS.clear()
    app._pk_preview()
    check("计划被清空", len(app.pk_plan) == 0, len(app.pk_plan))
    check("按钮变灰", str(app.btn_pk_go.cget("state")) == "disabled")
    app._pk_start()
    check("点开始也不会跑", app.worker is None or not app.worker.is_alive())
    check("没有 zip 生成", not list(S.glob("*.zip")), [p.name for p in S.glob("*.zip")])
    # 预览成功后改了设置也要拦
    app.var_pk_size.set("1"); app._pk_preview()
    app.var_pk_skip.set("2")
    POPUPS.clear()
    app._pk_start()
    check("预览后改设置会被拦", any("设置已变" in p[1] for p in POPUPS), POPUPS)
    app.destroy()

elif SCN == "pk_samezip":
    print("[两卷算出同名 zip] 必须错开，不能后一卷盖前一卷")
    # 三个都是 EP05，卷上限设到只装得下一个 -> 三卷 min=max=5，名字会撞
    # 卷上限最小只能填 0.001 GB(≈1MB)，素材得比这大才切得开
    S.mkdir(parents=True, exist_ok=True)
    for n in ("EP05.mp4", "EP05_花絮.mp4", "EP05_预告.mp4"):
        subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=s=640x360:r=24:d=3",
                        "-c:v", "libx264", "-preset", "ultrafast",
                        "-b:v", "6000k", "-pix_fmt", "yuv420p", str(S / n)],
                       check=True)
    app = newapp()
    app.var_pk_dir.set(str(S)); app.var_pk_skip.set("")
    one = min(p.stat().st_size for p in S.glob("*.mp4"))
    lim = max(0.0011, one * 1.2 / 1024 ** 3)
    app.var_pk_size.set("%.9f" % lim)
    check("单个素材小于卷上限（否则切不成多卷）", one < lim * 1024 ** 3,
          "%.0f KB vs 上限 %.0f KB" % (one / 1024, lim * 1024 ** 2))
    app._pk_preview()
    names = [os.path.basename(p["zip"]) for p in app.pk_plan]
    check("切成了多卷", len(app.pk_plan) >= 2, names)
    check("卷名互不相同", len(set(names)) == len(names), names)
    drive(app, [lambda a: a._pk_start()])
    zips = sorted(S.glob("*.zip"))
    check("zip 个数等于卷数", len(zips) == len(app.pk_plan), [z.name for z in zips])
    total = 0
    for z in zips:
        with zipfile.ZipFile(z) as zf:
            total += len(zf.namelist())
            check("%s 内容完整" % z.name, zf.testzip() is None)
    check("三个文件一个不少", total == 3, total)
    app.destroy()

# ---------------------------------------------------------------- 规格统一
elif SCN == "norm_outdir":
    print("[输出目录是输入的上级] 处理阶段也要拦住")
    inner = S / "素材"
    mkv(inner / "a.mp4", 200, 200, dur=1)
    app = newapp()
    app.var_w.set("400"); app.var_h.set("400"); app.var_tol.set("0.01")
    app.var_indir.set(str(inner))
    app.var_outdir.set(str(B / ("ok_" + SCN)))     # 扫描时先给个合法输出
    app.var_copyok.set(False)
    drive(app, [lambda a: a.on_scan()])
    check("扫到了 1 个", len(app.jobs) == 1, len(app.jobs))
    # 扫完之后再把输出改成输入的上级
    app.var_outdir.set(str(S))
    POPUPS.clear()
    app.on_fix_all()
    check("被拦下，没起线程", app.worker is None or not app.worker.is_alive())
    check("弹的是输出目录的错", any(p[1] == "输出目录" for p in POPUPS), POPUPS)
    check("上级目录里没多出产出",
          sorted(p.name for p in S.iterdir()) == ["素材"],
          sorted(p.name for p in S.iterdir()))
    # 输出等于输入也要拦
    app.var_outdir.set(str(inner))
    POPUPS.clear()
    app.on_fix_all()
    check("输出等于输入同样被拦", any(p[1] == "输出目录" for p in POPUPS), POPUPS)
    app.destroy()

print()
if FAIL:
    print(">>> %s 失败: %s" % (SCN, FAIL)); os._exit(1)
print(">>> %s 通过" % SCN)
os._exit(0)
