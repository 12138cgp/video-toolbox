# -*- coding: utf-8 -*-
"""审计里剩下的高危漏测。挑的都是「默认就走这条路」或者「错了看不出来」的。"""
import json, os, shutil, subprocess, sys, threading, zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
WORK_ROOT = Path(os.environ.get("VIDEO_TOOLBOX_TEST_ROOT", Path(__file__).parent / ".work"))
B = WORK_ROOT / "ext2"
FF, FP = shutil.which("ffmpeg"), shutil.which("ffprobe")
SCN = sys.argv[1] if len(sys.argv) > 1 else "all"
CASES = ["nvenc", "h265tag", "classify", "silent", "fpsmix", "vfr",
         "exists", "recur", "stale_part", "pk_batch", "pk_store",
         "pk_cancel", "cfg_bad", "verify"]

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


def mkv(dst, w=320, h=180, r=24, dur=2, audio=True, extra=()):
    dst.parent.mkdir(parents=True, exist_ok=True)
    a = [FF, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=s=%dx%d:r=%s:d=%s" % (w, h, r, dur)]
    a += (["-f", "lavfi", "-i", "sine=f=440:d=%s" % dur, "-c:a", "aac"]
          if audio else ["-an"])
    subprocess.run(a + ["-c:v", "libx264", "-preset", "ultrafast",
                        "-pix_fmt", "yuv420p"] + list(extra) + [str(dst)], check=True)


def probe(f, entries="stream=codec_type,codec_name,width,height,avg_frame_rate,"
                     "r_frame_rate,codec_tag_string"):
    r = sh(FP, "-v", "error", "-show_entries", entries, "-of", "json", str(f))
    try:
        return json.loads(r.stdout)["streams"]
    except Exception:
        return []


def vstream(f):
    for s in probe(f):
        if s["codec_type"] == "video":
            return s
    return {}


def rate(s):
    try:
        n, d = s.split("/")
        return float(n) / float(d) if float(d) else 0.0
    except Exception:
        return 0.0


import video_normalizer as vn
vn.DPI_SCALE = vn.enable_dpi_awareness()
vn.scale_spacing()
vn.CONFIG_PATH = B / ("c_" + SCN + ".json")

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


def skip(n, why):
    print("  SKIP  %s   %s" % (n, why))


def logtext(app):
    """读日志控件本身。启动期(load_config)的那些行是在 __init__ 里就冲出去的，
    测试接管 app.log 之前就发生了，只看 app.logs 会漏掉。"""
    return chr(10).join(v.get("1.0", "end") for v in app.log_views)


def newapp(nvenc=False):
    POPUPS.clear()
    a = App(); a.withdraw()
    a.var_nvenc.set(nvenc); a.var_bscale.set("0.4")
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


def norm(app, S, O, w=400, h=400, **kw):
    app.var_w.set(str(w)); app.var_h.set(str(h))
    app.var_tol.set(kw.get("tol", "0.01"))
    app.var_indir.set(str(S)); app.var_outdir.set(str(O))
    app.var_codec.set(kw.get("codec", "h264"))
    app.var_copyok.set(kw.get("copyok", True))
    app.var_fit.set(kw.get("fit", "pad"))
    app.var_fps.set(kw.get("fps", ""))
    app.var_silent.set(kw.get("silent", True))
    drive(app, [lambda a: a.on_scan(), lambda a: a.on_fix_all()])


S, O = B / ("s_" + SCN), B / ("o_" + SCN)
# 单独跑某个场景时目录里可能还留着上一轮的产物，会让断言看到假象
for _d in (S, O):
    shutil.rmtree(_d, ignore_errors=True)

# ================================================================ 编码路径
if SCN == "nvenc":
    print("[显卡加速] 默认就是勾着的那条路，之前一次都没跑过")
    app = newapp(nvenc=True)
    # 构造窗口时只启动异步探测，必须等实际结果再判断本机是否支持 NVENC。
    import time
    deadline = time.monotonic() + 60
    while app.nvenc_detection is None and time.monotonic() < deadline:
        app.update()
        time.sleep(0.03)
    check("显卡探测已完成", app.nvenc_detection is not None)
    avail = [k for k, v in app.nvenc_ok.items() if v]
    if not avail:
        skip("这台机器没有可用的 NVENC", "自检说两种都不可用")
    else:
        mkv(S / "a.mp4", 200, 200, dur=2)
        norm(app, S, O, 400, 400, copyok=False, codec=avail[0])
        f = O / "a.mp4"
        log = "\n".join(app.logs)
        check("产出存在", f.exists(), log[-300:] if not f.exists() else "")
        if f.exists():
            v = vstream(f)
            check("尺寸对", (v.get("width"), v.get("height")) == (400, 400), v)
            check("日志里写的是 nvenc 编码器", "nvenc" in log,
                  [l for l in app.logs if "->" in l][:2])
            r = sh(FF, "-v", "error", "-i", str(f), "-f", "null", "-")
            check("产出能完整解码无报错", not vn.decode_damage(r.stderr),
                  r.stderr.decode("utf-8", "replace")[:150])
    app.destroy()

elif SCN == "h265tag":
    print("[h265] 必须带 hvc1 标签，否则 ffprobe 正常但剪映打不开")
    mkv(S / "a.mp4", 200, 200, dur=1)
    app = newapp()
    norm(app, S, O, 400, 400, codec="h265", copyok=False)
    f = O / "a.mp4"
    check("产出存在", f.exists())
    if f.exists():
        v = vstream(f)
        check("编码是 hevc", v.get("codec_name") == "hevc", v.get("codec_name"))
        check("标签是 hvc1（不是 hev1）", v.get("codec_tag_string") == "hvc1",
              v.get("codec_tag_string"))
    app.destroy()

# ================================================================ 分类
elif SCN == "classify":
    print("[分类计数] 三个数字和列表状态列本身从没被断言过")
    mkv(S / "已合格.mp4", 400, 400, dur=1)
    mkv(S / "小了.mp4", 200, 200, dur=1)          # 1:1，只是分辨率不够
    mkv(S / "宽了.mp4", 640, 360, dur=1)          # 16:9，比例不符
    app = newapp()
    app.var_w.set("400"); app.var_h.set("400"); app.var_tol.set("0.01")
    app.var_indir.set(str(S)); app.var_outdir.set(str(O))
    drive(app, [lambda a: a.on_scan()])
    st = {j.path.name: j.status for j in app.jobs}
    check("已合格.mp4 判成 ok", st.get("已合格.mp4") == Job.STATUS_OK, st)
    check("小了.mp4 判成分辨率不符", st.get("小了.mp4") == Job.STATUS_RES, st)
    check("宽了.mp4 判成比例不符", st.get("宽了.mp4") == Job.STATUS_ASPECT, st)
    check("界面上三个数字对得上",
          (app.lbl_ok.cget("text"), app.lbl_res.cget("text"),
           app.lbl_asp.cget("text")) == ("1", "1", "1"),
          (app.lbl_ok.cget("text"), app.lbl_res.cget("text"), app.lbl_asp.cget("text")))
    # 容差放大到 0.2，16:9 和 1:1 的差(0.44)仍然大于它，应该还是比例不符
    app.var_tol.set("0.2")
    drive(app, [lambda a: a.on_scan()])
    st2 = {j.path.name: j.status for j in app.jobs}
    check("容差 0.2 下 16:9 仍判比例不符",
          st2.get("宽了.mp4") == Job.STATUS_ASPECT, st2)
    app.destroy()

# ================================================================ 音轨 / 帧率
elif SCN == "silent":
    print("[补静音音轨] 无声源要补出一条音轨，且不能因为 -shortest 丢了而转不完")
    mkv(S / "没声音.mp4", 200, 200, dur=2, audio=False)
    app = newapp()
    norm(app, S, O, 400, 400, copyok=False, silent=True)
    f = O / "没声音.mp4"
    check("产出存在", f.exists())
    if f.exists():
        types = [s["codec_type"] for s in probe(f)]
        check("补出了一条音轨", types.count("audio") == 1, types)
        d1 = sh(FP, "-v", "error", "-show_entries", "format=duration",
                "-of", "csv=p=0", str(S / "没声音.mp4")).stdout.decode().strip()
        d2 = sh(FP, "-v", "error", "-show_entries", "format=duration",
                "-of", "csv=p=0", str(f)).stdout.decode().strip()
        check("时长没被无限静音拖长", abs(float(d1) - float(d2)) < 0.4, (d1, d2))
    app.destroy()

elif SCN == "fpsmix":
    print("[已合格但帧率不符] 要改走重编码，不能原样复制")
    mkv(S / "三十帧.mp4", 400, 400, r=30, dur=1)
    mkv(S / "本来就对.mp4", 400, 400, r=24, dur=1)
    app = newapp()
    norm(app, S, O, 400, 400, copyok=True, fps="24")
    log = "\n".join(app.logs)
    f = O / "三十帧.mp4"
    check("产出存在", f.exists())
    if f.exists():
        check("帧率被统一到 24",
              abs(rate(vstream(f).get("avg_frame_rate", "0/1")) - 24) < 0.3,
              vstream(f).get("avg_frame_rate"))
    check("日志说明了为什么重编码", "帧率" in log,
          [l for l in app.logs if "帧率" in l][:2])
    f2 = O / "本来就对.mp4"
    check("本来就对的那个原样复制", f2.exists()
          and f2.read_bytes() == (S / "本来就对.mp4").read_bytes())
    app.destroy()

elif SCN == "vfr":
    print("[变帧率源] 平均帧率骗过判据，只有 avg 与 r 差值能抓住")
    # 前半 60fps 后半 15fps，拼起来平均正好 30
    a, b = B / "p1.mp4", B / "p2.mp4"
    mkv(a, 400, 400, r=60, dur=1, audio=False)
    mkv(b, 400, 400, r=15, dur=1, audio=False)
    lst = B / "cat.txt"
    lst.write_text("file '%s'\nfile '%s'\n" % (a.resolve(), b.resolve()),
                   encoding="utf-8")
    S.mkdir(parents=True, exist_ok=True)
    subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat",
                    "-safe", "0", "-i", str(lst), "-c", "copy",
                    str(S / "变帧率.mp4")], check=True)
    app = newapp()
    info = app._probe(S / "变帧率.mp4")
    check("被识别成变帧率", info and info["vfr"],
          info and (info["fps"], info["vfr"]))
    app.destroy()
    app = newapp()
    norm(app, S, O, 400, 400, copyok=True, fps="30")
    log = "\n".join(app.logs)
    f = O / "变帧率.mp4"
    check("产出存在", f.exists())
    check("没被原样复制（日志提到变帧率或重编码）",
          "变帧率" in log or "重编码" in log, [l for l in app.logs if "复制" in l
                                              or "重编码" in l][:3])
    if f.exists():
        v = vstream(f)
        check("产出是恒定帧率",
              abs(rate(v.get("avg_frame_rate", "0/1"))
                  - rate(v.get("r_frame_rate", "0/1"))) < 0.5, v)
    app.destroy()

# ================================================================ 覆盖 / 递归
elif SCN == "exists":
    print("[输出已存在] 已合格的跳过并记日志；要转码的才覆盖")
    mkv(S / "已合格.mp4", 400, 400, dur=1)
    mkv(S / "要转码.mp4", 200, 200, dur=1)
    app = newapp()
    norm(app, S, O, 400, 400, copyok=True)
    ok_f, tr_f = O / "已合格.mp4", O / "要转码.mp4"
    check("两个都出来了", ok_f.exists() and tr_f.exists())
    ok_m, tr_m = ok_f.stat().st_mtime_ns, tr_f.stat().st_mtime_ns
    app.logs = []
    norm(app, S, O, 400, 400, copyok=True)
    log = "\n".join(app.logs)
    check("已合格的第二遍跳过没重写",
          ok_f.stat().st_mtime_ns == ok_m and "已存在" in log,
          [l for l in app.logs if "已存在" in l][:2])
    check("要转码的第二遍重做了", tr_f.stat().st_mtime_ns != tr_m)
    app.destroy()

elif SCN == "recur":
    print("[递归子目录] 产出要保持相对目录结构")
    mkv(S / "第01集" / "a.mp4", 200, 200, dur=1)
    mkv(S / "第02集" / "深一层" / "b.mp4", 200, 200, dur=1)
    app = newapp()
    norm(app, S, O, 400, 400, copyok=False)
    rels = sorted(str(p.relative_to(O)).replace("\\", "/")
                  for p in O.rglob("*.mp4")) if O.exists() else []
    check("两个都出来了", len(rels) == 2, rels)
    check("目录结构原样保留",
          rels == ["第01集/a.mp4", "第02集/深一层/b.mp4"], rels)
    app.destroy()

elif SCN == "stale_part":
    print("[残骸回收] 只删自己的、只删一小时前的，别人的 .part 一根汗毛都不能动")
    mkv(S / "a.mp4", 200, 200, dur=1)
    O.mkdir(parents=True, exist_ok=True)
    mine_old = O / ("x.mp4.vn-%d-1.part" % (os.getpid() + 12345))
    mine_new = O / ("y.mp4.vn-%d-2.part" % (os.getpid() + 12345))
    other = O / "浏览器下载.part"
    for p in (mine_old, mine_new, other):
        p.write_bytes(b"x" * 10)
    old = 60 * 60 * 3
    os.utime(mine_old, (os.path.getatime(mine_old) - old,
                        os.path.getmtime(mine_old) - old))
    os.utime(other, (os.path.getatime(other) - old, os.path.getmtime(other) - old))
    app = newapp()
    norm(app, S, O, 400, 400, copyok=False)
    check("自己的旧残骸被删了", not mine_old.exists())
    check("自己刚动过的没被删", mine_new.exists())
    check("别人的 .part 原样保留", other.exists() and other.read_bytes() == b"x" * 10)
    check("日志写明了清理", any("清理" in l for l in app.logs),
          [l for l in app.logs if "清理" in l])
    app.destroy()

# ================================================================ 打包
elif SCN == "pk_batch":
    print("[每个子文件夹各打一套] 整条分支之前零覆盖")
    for d in ("剧A", "剧B"):
        for i in (1, 2):
            mkv(S / d / ("EP%02d.mp4" % i), 320, 180, dur=1)
    mkv(S / "EP09.mp4", 320, 180, dur=1)      # 直接放父目录里的
    app = newapp()
    app.var_pk_dir.set(str(S)); app.var_pk_size.set("1"); app.var_pk_skip.set("")
    app.var_pk_mode.set("batch")
    app._pk_preview()
    folders = {os.path.basename(p["folder"]) for p in app.pk_plan}
    check("两个子文件夹各出一套", folders == {"剧A", "剧B"}, folders)
    check("父目录里那个没被算进去",
          all("EP09.mp4" not in [os.path.basename(f[0]) for f in p["files"]]
              for p in app.pk_plan), [p["zip"] for p in app.pk_plan])
    drive(app, [lambda a: a._pk_start()])
    zips = sorted(str(p.relative_to(S)) for p in S.rglob("*.zip"))
    check("zip 生成在各自的子文件夹里", len(zips) == 2 and all("\\" in z for z in zips),
          zips)
    app.destroy()

elif SCN == "pk_store":
    print("[不压缩] 勾了要真的用 STORED，不是照样 deflate")
    for i in (1, 2):
        mkv(S / ("EP%02d.mp4" % i), 320, 180, dur=1)
    app = newapp()
    app.var_pk_dir.set(str(S)); app.var_pk_size.set("1"); app.var_pk_skip.set("")
    app.var_pk_store.set(True)
    app._pk_preview()
    drive(app, [lambda a: a._pk_start()])
    zips = list(S.glob("*.zip"))
    check("打出来了", len(zips) == 1, [z.name for z in zips])
    if zips:
        with zipfile.ZipFile(zips[0]) as zf:
            methods = {i.compress_type for i in zf.infolist()}
            check("用的是 STORED", methods == {zipfile.ZIP_STORED}, methods)
            check("内容完整", zf.testzip() is None)
    app.destroy()

elif SCN == "pk_cancel":
    print("[打包中止] 停下来不能留半个 zip")
    # zip 要打得够久才停得下来：6 个 12MB 的文件，deflate 一遍要几秒
    S.mkdir(parents=True, exist_ok=True)
    for i in range(1, 7):
        subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=12",
                        "-c:v", "libx264", "-preset", "ultrafast",
                        "-b:v", "8000k", "-pix_fmt", "yuv420p",
                        str(S / ("EP%02d.mp4" % i))], check=True)
    app = newapp()
    app.var_pk_dir.set(str(S)); app.var_pk_skip.set("")
    one = min(p.stat().st_size for p in S.glob("*.mp4"))
    app.var_pk_size.set("%.9f" % max(0.0011, one * 1.1 / 1024 ** 3))
    app._pk_preview()
    n_plan = len(app.pk_plan)
    st = {"phase": 0}
    def tick():
        if app.worker and app.worker.is_alive():
            if st["phase"] == 1:
                st["phase"] = 2
                app.after(400, app.on_cancel)
            app.after(150, tick); return
        st["phase"] += 1
        if st["phase"] == 1:
            app._pk_start(); app.after(150, tick)
        else:
            app.after(600, app.quit)
    app.after(100, tick); app.mainloop()
    zips = sorted(S.glob("*.zip"))
    check("切成了多卷（才有中途可停）", n_plan >= 2, n_plan)
    check("没有 .part 残骸", not list(S.glob("*.part")),
          [p.name for p in S.glob("*.part")])
    broken = []
    for z in zips:
        try:
            with zipfile.ZipFile(z) as zf:
                if zf.testzip() is not None:
                    broken.append(z.name)
        except Exception:
            broken.append(z.name)
    check("已生成的 zip 都是完好的", not broken, broken)
    lg = logtext(app)
    check("日志写了已中止", "中止" in lg,
          [x for x in lg.splitlines() if "中止" in x or "=====" in x][-3:])
    check("没打完的卷没留下半个 zip", len(zips) < n_plan or "中止" not in lg,
          "%d/%d 卷" % (len(zips), n_plan))
    app.destroy()

# ================================================================ 配置 / 校验
elif SCN == "cfg_bad":
    print("[配置坏了] 不能崩，也不能默默丢掉用户的设置")
    d = B / "cfgdir"; d.mkdir(parents=True, exist_ok=True)
    vn.CONFIG_PATH = d / "video_normalizer.config.json"
    vn.LEGACY_CONFIG_PATH = d / "config.json"
    vn.CONFIG_PATH.write_text("{ 这不是 json", encoding="utf-8")
    app = newapp()
    check("窗口照样起得来", app.winfo_exists())
    check("坏文件被备份成 .bad", any(p.suffix == ".bad" for p in d.iterdir()),
          [p.name for p in d.iterdir()])
    check("用的是默认值", app.var_codec.get() in ("h264", "h265"))
    app.update()
    lg = logtext(app)
    check("日志里说了这件事（含启动期那几行）",
          "[配置]" in lg and "备份" in lg,
          [x for x in lg.splitlines() if "配置" in x][:2])
    app.destroy()
    # nan / inf 能骗过 float()，必须单独拦
    vn.CONFIG_PATH.unlink(missing_ok=True)
    app = newapp()
    for bad in ("nan", "inf", "-1", "0"):
        app.var_tol.set(bad)
        POPUPS.clear()
        okc = app._collect_config_from_ui()
        check("容差=%s 被拦下" % bad, not okc and POPUPS, (okc, POPUPS[:1]))
    app.var_tol.set("0.01")
    for bad in ("nan", "inf", "0", "-5"):
        app.var_bscale.set(bad)
        POPUPS.clear()
        okc = app._collect_config_from_ui()
        check("码率倍率=%s 被拦下" % bad, not okc and POPUPS, (okc, POPUPS[:1]))
    app.destroy()

elif SCN == "verify":
    print("[产出校验] 空文件 / 截断源都要被拦，不能当成功")
    mkv(B / "good.mp4", 320, 180, dur=3)
    sh(FF, "-hide_banner", "-loglevel", "error", "-y", "-i", str(B / "good.mp4"),
       "-c", "copy", "-movflags", "+faststart", str(B / "fs.mp4"))
    data = (B / "fs.mp4").read_bytes()
    S.mkdir(parents=True, exist_ok=True)
    (S / "截断.mp4").write_bytes(data[:int(len(data) * 0.45)])
    (S / "空的.mp4").write_bytes(b"")
    mkv(S / "好的.mp4", 320, 180, dur=1)
    app = newapp()
    norm(app, S, O, 400, 400, copyok=False)
    names = {p.name for p in O.rglob("*.mp4")} if O.exists() else set()
    check("截断的没产出", "截断.mp4" not in names, names)
    check("空文件没产出", "空的.mp4" not in names, names)
    check("好的产出了", "好的.mp4" in names, names)
    check("没有 .part 残骸", not list(O.rglob("*.part")) if O.exists() else True)
    app.destroy()

print()
if FAIL:
    print(">>> %s 失败: %s" % (SCN, FAIL)); os._exit(1)
print(">>> %s 通过" % SCN)
os._exit(0)
