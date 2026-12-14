# -*- coding: utf-8 -*-
"""补测：规格统一 / 改名 / 打包 / 配置 里没被现有用例走到的分支。

挑的都是「跑完了但结果是错的」这类静默失败，不是崩溃。
"""
import json, os, shutil, subprocess, sys, threading, time, zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
WORK_ROOT = Path(os.environ.get("VIDEO_TOOLBOX_TEST_ROOT", Path(__file__).parent / ".work"))
B = WORK_ROOT / "ext"
FF, FP = shutil.which("ffmpeg"), shutil.which("ffprobe")
SCN = sys.argv[1] if len(sys.argv) > 1 else "all"
CASES = ["fitmodes", "onlyres", "okcopy", "collide", "rotate", "outmode",
         "h265", "rnmtime", "rnpick", "rnexist", "pkedge", "cfg"]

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
threading.Timer(1500, lambda: os._exit(9)).start()
FAIL = []


def sh(*a):
    return subprocess.run(list(a), capture_output=True)


def mkv(dst, w=320, h=180, r=24, dur=2, audio=True, vc="libx264", extra=()):
    dst.parent.mkdir(parents=True, exist_ok=True)
    a = [FF, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=s=%dx%d:r=%s:d=%s" % (w, h, r, dur)]
    a += (["-f", "lavfi", "-i", "sine=f=440:d=%s" % dur, "-c:a", "aac"]
          if audio else ["-an"])
    a += ["-c:v", vc, "-pix_fmt", "yuv420p"] + list(extra)
    subprocess.run(a + [str(dst)], check=True)


def info(f):
    r = sh(FP, "-v", "error", "-show_entries",
           "stream=codec_type,codec_name,width,height,sample_aspect_ratio",
           "-of", "json", str(f))
    try:
        return json.loads(r.stdout)["streams"]
    except Exception:
        return []


def vwh(f):
    for s in info(f):
        if s["codec_type"] == "video":
            return (s["width"], s["height"])
    return (0, 0)


def vcodec(f):
    for s in info(f):
        if s["codec_type"] == "video":
            return s["codec_name"]
    return ""


def px(f, t, x, y):
    """取某一帧上某个像素的颜色，用来验补黑边/裁切到底做了没有。"""
    r = sh(FF, "-v", "error", "-ss", str(t), "-i", str(f), "-frames:v", "1",
           "-vf", "crop=2:2:%d:%d,scale=1:1" % (x, y), "-f", "rawvideo",
           "-pix_fmt", "rgb24", "-")
    d = r.stdout
    return tuple(d[:3]) if len(d) >= 3 else None


import video_normalizer as vn
vn.DPI_SCALE = vn.enable_dpi_awareness()
vn.scale_spacing()
vn.CONFIG_PATH = B / ("c_" + SCN + ".json")
from video_normalizer import App, Job
ALL = [Job.STATUS_RES, Job.STATUS_ASPECT]


def check(n, c, d=""):
    print("  %s  %s%s" % ("PASS" if c else "FAIL", n, ("   " + str(d)) if d else ""))
    if not c:
        FAIL.append(n)


import tkinter.messagebox as _mb
POPUPS = []
_mb.showinfo = lambda t, m, *a, **k: POPUPS.append(("info", t, m))
_mb.showwarning = lambda t, m, *a, **k: POPUPS.append(("warn", t, m))
_mb.showerror = lambda t, m, *a, **k: POPUPS.append(("error", t, m))
_mb.askokcancel = lambda *a, **k: True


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


def norm(app, S, O, w=400, h=400, fit="pad", codec="h264", copyok=True,
         outmode=None, which="all"):
    app.var_w.set(str(w)); app.var_h.set(str(h)); app.var_tol.set("0.01")
    app.var_indir.set(str(S)); app.var_codec.set(codec)
    app.var_copyok.set(copyok); app.var_fit.set(fit)
    if outmode:
        app.var_outdir.set(""); app.var_outmode.set(outmode)
    else:
        app.var_outdir.set(str(O))
    # 一定要走真正的按钮处理函数：on_fix_all 会带上 allow_empty，
    # 直接调 _start_process 会绕过它，全都已合格时就什么都不产出了
    go = {"all": lambda a: a.on_fix_all(),
          "res": lambda a: a.on_fix_res(),
          "asp": lambda a: a.on_fix_aspect()}[which]
    drive(app, [lambda a: a.on_scan(), go])


S, O = B / ("s_" + SCN), B / ("o_" + SCN)
# 单跑某个场景时目录里可能还留着上一轮的产物，会让断言看到假象
for _d in (S, O):
    shutil.rmtree(_d, ignore_errors=True)

# ---------------------------------------------------------------- 规格统一
if SCN == "fitmodes":
    print("[画幅三种处理] 补黑边 / 裁切 / 拉伸，产出必须真的不一样")
    outs = {}
    for fit in ("pad", "crop", "stretch"):
        SS, OO = B / ("s_" + fit), B / ("o_" + fit)
        mkv(SS / "wide.mp4", 640, 360, dur=1)      # 16:9 塞进 1:1
        app = newapp()
        norm(app, SS, OO, 400, 400, fit=fit, copyok=False)
        f = OO / "wide.mp4"
        outs[fit] = f
        check("%s 产出 400x400" % fit, f.exists() and vwh(f) == (400, 400),
              vwh(f) if f.exists() else "没产出")
        app.destroy()
    if all(f.exists() for f in outs.values()):
        # 补黑边：上边缘应该是黑的；裁切/拉伸：上边缘是画面内容
        top_pad = px(outs["pad"], 0.2, 10, 4)
        top_crop = px(outs["crop"], 0.2, 10, 4)
        check("补黑边确实在上下补了黑", top_pad is not None and max(top_pad) < 40, top_pad)
        check("裁切没有黑边", top_crop is not None and max(top_crop) >= 40, top_crop)
        sz = {k: v.stat().st_size for k, v in outs.items()}
        check("三种产出互不相同",
              len({open(v, "rb").read(200000) for v in outs.values()}) == 3, sz)

elif SCN == "onlyres":
    print("[只处理一类] 点「改分辨率」时不能把比例不符的也顺手改了")
    mkv(S / "只是小了.mp4", 200, 200, dur=1)        # 比例对(1:1)，分辨率不够
    mkv(S / "比例不对.mp4", 640, 360, dur=1)        # 16:9
    mkv(S / "已合格.mp4", 400, 400, dur=1)
    app = newapp()
    app.var_w.set("400"); app.var_h.set("400"); app.var_tol.set("0.01")
    app.var_indir.set(str(S)); app.var_outdir.set(str(O)); app.var_copyok.set(False)
    drive(app, [lambda a: a.on_scan(), lambda a: a.on_fix_res()])
    names = {p.name for p in O.rglob("*.mp4")} if O.exists() else set()
    check("分辨率不符的被处理了", "只是小了.mp4" in names, names)
    check("比例不符的没被碰", "比例不对.mp4" not in names, names)
    check("已合格的没被复制（copy_ok 关着）", "已合格.mp4" not in names, names)
    O2 = B / "o2_onlyres"
    app.var_outdir.set(str(O2))
    drive(app, [lambda a: a.on_scan(), lambda a: a.on_fix_aspect()])
    n2 = {p.name for p in O2.rglob("*.mp4")} if O2.exists() else set()
    check("再点改比例，只动比例不符的", n2 == {"比例不对.mp4"}, n2)
    app.destroy()

elif SCN == "okcopy":
    print("[已合格也复制] 三条路各走一次：原样拷 / 换壳 / 重编码")
    mkv(S / "本来就是.mp4", 400, 400, dur=1)
    mkv(S / "换壳.mkv", 400, 400, dur=1)
    mkv(S / "要重编.webm", 400, 400, dur=1, vc="libvpx-vp9", audio=False)
    src_md5 = (S / "本来就是.mp4").read_bytes()
    app = newapp()
    norm(app, S, O, 400, 400, copyok=True)
    log = "\n".join(app.logs)
    names = {p.name for p in O.rglob("*")} if O.exists() else set()
    check("三个都出来了", {"本来就是.mp4", "换壳.mp4", "要重编.mp4"} <= names, names)
    if (O / "本来就是.mp4").exists():
        check("本来是 mp4 的逐字节不变",
              (O / "本来就是.mp4").read_bytes() == src_md5)
    if (O / "换壳.mp4").exists():
        check("mkv 换壳后还是 h264（没重编）", vcodec(O / "换壳.mp4") == "h264",
              vcodec(O / "换壳.mp4"))
    if (O / "要重编.mp4").exists():
        check("vp9 被重编成 h264", vcodec(O / "要重编.mp4") == "h264",
              vcodec(O / "要重编.mp4"))
    check("日志分别写明了走哪条", ("换壳" in log and "复制" in log),
          [l for l in app.logs if "换壳" in l or "复制" in l][:3])
    app.destroy()

elif SCN == "collide":
    print("[输出重名] clip.mp4 和 clip.mov 都要出来，不能悄悄覆盖")
    mkv(S / "clip.mp4", 400, 400, dur=1)
    mkv(S / "clip.mov", 200, 200, dur=1)
    mkv(S / "clip.mkv", 300, 300, dur=1)
    app = newapp()
    norm(app, S, O, 400, 400, copyok=True)
    outs = sorted(p.name for p in O.rglob("*")) if O.exists() else []
    check("三个源出三个文件（一个都没被吃掉）", len(outs) == 3, outs)
    check("原生 mp4 保住了自己的名字", "clip.mp4" in outs, outs)
    check("另外两个改了名", len(set(outs)) == 3, outs)
    check("日志说明了重名处理", any("重名" in l for l in app.logs),
          [l for l in app.logs if "重名" in l])
    app.destroy()

elif SCN == "rotate":
    print("[旋转与非方形像素] 不能把竖屏当横屏、也不能把 DV 拉变形")
    tmp = B / "land_rotate.mp4"
    mkv(tmp, 1920, 1080, dur=1)
    # 换壳时加 -display_rotation，才会写进真正的 display matrix；
    # ffmpeg 8 里 -metadata:s:v rotate=90 是写不进去的（实测标签是空的）
    S.mkdir(parents=True, exist_ok=True)
    subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y",
                    "-display_rotation", "90", "-i", str(tmp), "-c", "copy",
                    str(S / "手机竖屏.mp4")], check=True)
    mkv(S / "非方像素.mp4", 720, 480, dur=1, extra=("-vf", "setsar=32/27"))
    app = newapp()
    app.var_w.set("1080"); app.var_h.set("1920"); app.var_tol.set("0.01")
    app.var_indir.set(str(S)); app.var_outdir.set(str(O)); app.var_copyok.set(True)
    drive(app, [lambda a: a.on_scan()])
    rows = {a: b for a, b in
            [(app.tree.item(i, "values")[0], app.tree.item(i, "values")[1])
             for i in app.tree.get_children()]}
    # 别用 info 这个名字：模块级已经有个 info() 探测函数，覆盖掉后面就调不动了
    pinfo = app._probe(S / "手机竖屏.mp4")
    check("素材确实带了旋转标记", pinfo and pinfo["rotation"] % 360 == 90,
          pinfo and pinfo["rotation"])
    check("竖屏被认成 1080x1920 而不是 1920x1080",
          any("1080" in v and "1920" in v and v.startswith("1080")
              for k, v in rows.items() if "竖屏" in k), rows)
    drive(app, [lambda a: a.on_fix_all()])
    f = O / "手机竖屏.mp4"
    check("竖屏产出是竖的", f.exists() and vwh(f) == (1080, 1920),
          vwh(f) if f.exists() else "没产出")
    f2 = O / "非方像素.mp4"
    if f2.exists():
        sar = [s.get("sample_aspect_ratio") for s in info(f2)
               if s["codec_type"] == "video"][0]
        check("非方形像素被换算成方形", sar in ("1:1", None, "N/A"), sar)
    app.destroy()

elif SCN == "outmode":
    print("[输出留空] 建在旁边 / 建在里面，且再扫描不会把上一轮成品当新素材")
    for mode, expect in (("sibling", B / "s_outmode_输出"),
                         ("inside", B / "s_outmode" / "输出")):
        shutil.rmtree(S, ignore_errors=True)
        shutil.rmtree(expect, ignore_errors=True)
        mkv(S / "a.mp4", 200, 200, dur=1)
        app = newapp()
        norm(app, S, None, 400, 400, copyok=False, outmode=mode)
        check("%s 建在 %s" % (mode, expect.name), (expect / "a.mp4").exists(),
              [str(p) for p in (expect.parent.glob("*") if expect.parent.exists() else [])])
        if mode == "inside":
            # 再扫一次，输出目录里的成品不能被当成新素材
            drive(app, [lambda a: a.on_scan()])
            n = len(app.jobs)
            check("再扫描跳过了输出目录（还是 1 个）", n == 1, "扫到 %d 个" % n)
            check("日志写明了排除输出目录",
                  any("已排除输出目录" in l for l in app.logs),
                  [l for l in app.logs if "排除" in l or "跳过" in l][:2])
        app.destroy()

elif SCN == "h265":
    print("[h265] 换编码器要真的出 hevc")
    mkv(S / "a.mp4", 200, 200, dur=1)
    app = newapp()
    norm(app, S, O, 400, 400, codec="h265", copyok=False)
    f = O / "a.mp4"
    check("产出存在", f.exists())
    if f.exists():
        check("编码是 hevc", vcodec(f) == "hevc", vcodec(f))
        check("尺寸对", vwh(f) == (400, 400), vwh(f))
    app.destroy()

# ---------------------------------------------------------------- 改名
elif SCN == "rnmtime":
    print("[重新编号·按修改时间] 第三种排序依据（现有用例只测了另外两种）")
    for i, n in enumerate(("最后改的.mp4", "最先改的.mp4", "中间改的.mp4")):
        (S).mkdir(parents=True, exist_ok=True)
        (S / n).write_bytes(b"x" * (i + 1))
    now = time.time()
    os.utime(S / "最先改的.mp4", (now - 300, now - 300))
    os.utime(S / "中间改的.mp4", (now - 200, now - 200))
    os.utime(S / "最后改的.mp4", (now - 100, now - 100))
    app = newapp()
    app.var_rn_dir.set(str(S)); app.var_rn_mode.set("renumber"); app._rn_mode_changed()
    app.var_rn_tpl2.set("EP#"); app.var_rn_pad2.set("2")
    app.var_rn_sort.set("修改时间")
    app._rn_preview()
    m = {r["old"]: r["new"] for r in app.rn_plan}
    check("按时间从早到晚发号", m == {"最先改的.mp4": "EP01.mp4",
                                     "中间改的.mp4": "EP02.mp4",
                                     "最后改的.mp4": "EP03.mp4"}, m)
    app.destroy()

elif SCN == "rnpick":
    print("[逐行取消勾选] 取消掉的那行绝对不能被改")
    for n in ("a1.mp4", "a2.mp4", "a3.mp4"):
        (S).mkdir(parents=True, exist_ok=True); (S / n).write_bytes(b"x")
    app = newapp()
    app.var_rn_dir.set(str(S)); app.var_rn_mode.set("prefix"); app._rn_mode_changed()
    app.var_rn_prefix.set("新_")
    app._rn_preview()
    check("预览出 3 行", len(app.rn_plan) == 3, len(app.rn_plan))
    # 取消中间那行的勾（界面上是点第一列，这里直接改状态位再刷新显示）
    mid = app.rn_plan[1]["item"]
    app.rn_checked[mid] = False
    vals = list(app.tree_rn.item(mid, "values")); vals[0] = "☐"
    app.tree_rn.item(mid, values=vals)
    drive(app, [lambda a: a._rn_apply()])
    names = sorted(p.name for p in S.glob("*.mp4"))
    check("只改了两个，被取消的那个原样留着",
          names == ["a2.mp4", "新_a1.mp4", "新_a3.mp4"], names)
    app.destroy()

elif SCN == "rnexist":
    print("[撞上目录里已有的文件] 必须拦下，不能覆盖")
    (S).mkdir(parents=True, exist_ok=True)
    (S / "a1.mp4").write_bytes(b"AAAA")
    # 目标名被一个「这批不改的东西」占着：这里用同名目录，不勾「也改文件夹名」
    # 它就不在改名队伍里，正好走 os.path.exists 那条分支
    (S / "新_a1.mp4").mkdir(exist_ok=True)
    app = newapp()
    app.var_rn_dir.set(str(S)); app.var_rn_mode.set("prefix"); app._rn_mode_changed()
    app.var_rn_dirs.set(False)
    app.var_rn_prefix.set("新_"); app.var_rn_suffix.set("")
    app._rn_preview()
    rows = [app.tree_rn.item(i, "values") for i in app.tree_rn.get_children()]
    check("冲突被标出来",
          len(app.rn_plan) == 0 and any("已经有这个名字" in str(r) for r in rows), rows)
    drive(app, [lambda a: a._rn_apply()])
    check("那个同名目录没被动", (S / "新_a1.mp4").is_dir())
    check("原文件还在", (S / "a1.mp4").exists() and (S / "a1.mp4").read_bytes() == b"AAAA")
    app.destroy()

# ---------------------------------------------------------------- 打包
elif SCN == "pkedge":
    print("[打包边界] 单个文件就超过单卷 / 没有 EP 编号 / 不压缩")
    # 卷上限最小只能填 0.001 GB(≈1MB)，素材得比这大才切得开
    S.mkdir(parents=True, exist_ok=True)
    for i in (1, 2):
        subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=s=640x360:r=24:d=3",
                        "-c:v", "libx264", "-preset", "ultrafast",
                        "-b:v", "6000k", "-pix_fmt", "yuv420p",
                        str(S / ("EP%02d.mp4" % i))], check=True)
    (S / "花絮没编号.mp4").write_bytes(b"x" * 1000)
    app = newapp()
    app.var_pk_dir.set(str(S))
    one = min((S / ("EP%02d.mp4" % i)).stat().st_size for i in (1, 2))
    app.var_pk_size.set("%.9f" % max(0.0011, one * 1.1 / 1024 ** 3))
    app.var_pk_skip.set("")
    app._pk_preview()
    nfiles = sum(len(p["files"]) for p in app.pk_plan)
    check("单文件超卷时每卷装一个，不会漏文件", len(app.pk_plan) == nfiles and nfiles >= 2,
          "%d 卷 / %d 文件" % (len(app.pk_plan), nfiles))
    check("没有 EP 编号的没被算进去", nfiles == 2, nfiles)
    import tkinter.messagebox as mb
    mb.askokcancel = lambda *a, **k: True
    app.var_pk_store.set(True) if hasattr(app, "var_pk_store") else None
    drive(app, [lambda a: a._pk_start()])
    zips = sorted(S.glob("*.zip"))
    check("zip 数量对得上卷数", len(zips) == len(app.pk_plan), [z.name for z in zips])
    total = 0
    for z in zips:
        with zipfile.ZipFile(z) as zf:
            total += len(zf.namelist())
            check("%s 内容完整" % z.name, zf.testzip() is None)
    check("文件一个不少", total == nfiles, total)
    app.destroy()

# ---------------------------------------------------------------- 配置
elif SCN == "cfg":
    print("[配置] 迁移 / 非法值兜底 / 保存后能读回来")
    d = B / "cfgdir"
    shutil.rmtree(d, ignore_errors=True)      # 上一轮存过设置，不清就走不到迁移分支
    d.mkdir(parents=True, exist_ok=True)
    vn.CONFIG_PATH = d / "video_normalizer.config.json"
    vn.LEGACY_CONFIG_PATH = d / "config.json"
    (d / "config.json").write_text(json.dumps({"target_w": 1080, "target_h": 1920}),
                                   encoding="utf-8")
    app = newapp()
    check("老 config.json 被迁移过来", vn.CONFIG_PATH.exists())
    check("旧配置使用快速 CPU 编码", app.var_cpu_preset.get() == "快速")
    check("迁移后值还在", (app.var_w.get(), app.var_h.get()) == ("1080", "1920"),
          (app.var_w.get(), app.var_h.get()))
    app.destroy()

    vn.CONFIG_PATH.write_text(json.dumps({
        "target_w": 1441,          # 奇数，编码器不接受
        "target_h": -5,            # 负数
        "tolerance": 99,           # 超范围
        "codec": "av1",            # 不支持
        "bitrate_scale": "很大",    # 类型都不对
        "out_mode": "月球",
        "guide_seen": "yes",
    }, ensure_ascii=False), encoding="utf-8")
    app = newapp()
    ok = (int(app.var_w.get()) % 2 == 0 and int(app.var_h.get()) > 0
          and app.var_codec.get() in ("h264", "h265")
          and 0 < float(app.var_tol.get()) <= 0.2
          and app.var_outmode.get() in ("sibling", "inside"))
    check("每个非法字段都被换回默认值", ok,
          dict(w=app.var_w.get(), h=app.var_h.get(), codec=app.var_codec.get(),
               tol=app.var_tol.get(), outmode=app.var_outmode.get()))
    # 启动期(load_config)那几行是在 __init__ 里就冲出去的，测试接管 app.log
    # 之前就发生了，只看 app.logs 会漏掉 —— 直接读日志控件
    app.update()
    lg = "\n".join(v.get("1.0", "end") for v in app.log_views)
    check("坏字段有提示", "[配置]" in lg and "回落" in lg,
          [x for x in lg.splitlines() if "配置" in x][:2])
    app.var_w.set("720"); app.var_h.set("1280"); app.var_codec.set("h265")
    app.var_cpu_preset.set("原版")
    app.save_config(silent=True)
    app.destroy()
    app = newapp()
    check("CPU 原版速度设置可以保存", app.cfg["cpu_preset"] == "slow"
          and app.var_cpu_preset.get() == "原版")
    check("保存的值下次能读回来",
          (app.var_w.get(), app.var_h.get(), app.var_codec.get()) == ("720", "1280", "h265"),
          (app.var_w.get(), app.var_h.get(), app.var_codec.get()))
    app.destroy()

print()
if FAIL:
    print(">>> %s 失败: %s" % (SCN, FAIL)); os._exit(1)
print(">>> %s 通过" % SCN)
os._exit(0)
