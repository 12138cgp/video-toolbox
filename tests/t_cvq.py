# -*- coding: utf-8 -*-
"""封面画质验证：无损路径要真的没重编码原片，不支持的源要能自动回退。"""
import json, os, shutil, subprocess, sys, threading
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
WORK_ROOT = Path(os.environ.get("VIDEO_TOOLBOX_TEST_ROOT", Path(__file__).parent / ".work"))
B = WORK_ROOT / "cvq"
FF, FP = shutil.which("ffmpeg"), shutil.which("ffprobe")
SCN = sys.argv[1] if len(sys.argv) > 1 else "all"
CASES = ["lossless", "roundtrip", "fallback", "hevc", "cjk", "metadata"]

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


def mkv(dst, vc="libx264", w=720, h=1280, r=24, dur=3, audio="aac", extra=()):
    """造一条像真交付片的源：有 B 帧、有音轨、码率正常。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    a = [FF, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=s=%dx%d:r=%s:d=%s" % (w, h, r, dur)]
    if audio:
        a += ["-f", "lavfi", "-i", "sine=f=440:d=%s" % dur, "-c:a", audio, "-b:a", "128k"]
    else:
        a += ["-an"]
    a += ["-c:v", vc, "-pix_fmt", "yuv420p", "-b:v", "3500k"] + list(extra) + [str(dst)]
    subprocess.run(a, check=True)


def mkimg(dst, w=720, h=1280, color="orange"):
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "color=c=%s:s=%dx%d:d=0.04" % (color, w, h),
                    "-frames:v", "1", str(dst)], check=True)


def framemd5(f, skip=0):
    r = sh(FF, "-v", "error", "-i", str(f), "-map", "0:v:0", "-f", "framemd5", "-")
    rows = [ln.split(",")[-1].strip() for ln in r.stdout.decode().splitlines()
            if ln and not ln.startswith("#")]
    return rows[skip:]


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
    a.var_nvenc.set(False)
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


def run_cover(app, vdir, cdir, odir, op="add", frames=1, quality="lossless"):
    app.var_cv_op.set(op); app._cv_op_changed()
    app.var_cv_quality.set(quality)
    app.var_cv_vdir.set(str(vdir))
    if cdir:
        app.var_cv_cdir.set(str(cdir))
    app.var_cv_odir.set(str(odir))
    app.var_cv_frames.set(str(frames))
    drive(app, [lambda a: a._cv_preview(), lambda a: a._cv_start()])


S, Cv, O = B / ("v_" + SCN), B / ("c_" + SCN), B / ("o_" + SCN)

if SCN == "lossless":
    print("[无损加封面] 原片必须逐帧不变，只多出封面那一帧")
    mkv(S / "EP01.mp4")
    mkimg(Cv / "01.jpg", 1080, 1920)      # 故意不同尺寸，看会不会缩放对齐
    src, before = S / "EP01.mp4", framemd5(S / "EP01.mp4")
    ssize = src.stat().st_size
    app = newapp()
    run_cover(app, S, Cv, O, "add", 1)
    out = O / "EP01.mp4"
    log = "\n".join(app.logs)
    check("走的是无损路径", "无损完成，原片未重编码" in log,
          [l for l in app.logs if "无损" in l or "重编码" in l])
    check("产出存在", out.exists())
    if out.exists():
        after = framemd5(out, skip=1)
        check("原片 %d 帧逐帧哈希全一致" % len(before), after == before,
              "不一致 %d 帧" % sum(1 for a, b in zip(after, before) if a != b))
        check("正好多 1 帧", frames_of(out) == frames_of(src) + 1,
              "%d -> %d" % (frames_of(src), frames_of(out)))
        grow = out.stat().st_size - ssize
        check("体积只涨一点点（<3%）", 0 < grow < ssize * 0.03,
              "+%d bytes (%.2f%%)" % (grow, grow * 100.0 / ssize))
        r = sh(FP, "-v", "error", "-show_entries",
               "stream=codec_type,codec_name,width,height,profile,pix_fmt",
               "-of", "json", str(out))
        st = json.loads(r.stdout)["streams"]
        v = next(x for x in st if x["codec_type"] == "video")
        check("编码参数与原片一致", (v["codec_name"], v["profile"], v["pix_fmt"],
                                    v["width"], v["height"])
              == ("h264", "High", "yuv420p", 720, 1280), v)
        check("音轨还在", any(x["codec_type"] == "audio" for x in st))
    check("没有 .part 残骸", not list(O.rglob("*.part")), [p.name for p in O.rglob("*.part")])
    app.destroy()

elif SCN == "roundtrip":
    print("[无损往返] 加完再去掉，要和原片逐帧一模一样")
    mkv(S / "EP01.mp4")
    orig = framemd5(S / "EP01.mp4")
    app = newapp()
    mkimg(Cv / "01.jpg")
    run_cover(app, S, Cv, O, "add", 1)
    O2 = B / ("o2_" + SCN)
    app.logs = []
    run_cover(app, O, None, O2, "del", 1)
    log = "\n".join(app.logs)
    check("去封面也走无损", "无损完成，原片未重编码" in log,
          [l for l in app.logs if "无损" in l or "重编码" in l])
    back = framemd5(O2 / "EP01.mp4")
    check("往返后逐帧哈希与原片完全一致", back == orig,
          "%d vs %d 帧，不一致 %d" % (len(back), len(orig),
                                     sum(1 for a, b in zip(back, orig) if a != b)))
    app.destroy()

elif SCN == "metadata":
    app = App.__new__(App)
    app.log, app.ffprobe, app.cancel_flag = print, FP, threading.Event()
    src, rotated, multi = (S / name for name in ("single.mp4", "rotated.mp4", "multi.mp4"))
    mkv(src, w=160, h=90, dur=1)
    subprocess.run([FF, "-v", "error", "-y", "-display_rotation", "90", "-i", str(src),
                    "-map", "0", "-c", "copy", str(rotated)], check=True)
    subprocess.run([FF, "-v", "error", "-y", "-i", str(src), "-f", "lavfi", "-i",
                    "testsrc2=s=320x180:r=24:d=1", "-map", "0:v", "-map", "1:v",
                    "-c:v:0", "copy", "-c:v:1", "libx264", str(multi)], check=True)
    for path in (src, rotated, multi):
        expected = (app._probe(path), app._cv_srcparams(path))
        cfg = {"cv_frames": 1, "cv_op": "del", "cv_quality": "reencode"}
        with patch.object(app, "_cv_reencode", return_value=True) as encode, \
                patch.object(subprocess, "Popen", wraps=subprocess.Popen) as probes:
            app._cv_one({"video": path}, O / "out.mp4", cfg, 1, 1)
        info, sp = encode.call_args.args[3:5]
        check(path.name + "一次探测与原来两次读取的字段全部一致",
              probes.call_count == 1 and (info, sp) == expected)
        if path == rotated:
            check("显示旋转保留，不能误走无损", info["rotation"] % 180 == 90
                  and (info["w"], info["h"]) == (90, 160) and app._cv_why_not_lossless(sp, info))
        if path == multi:
            check("双视频流选最大画面并禁用无损", info["vindex"] == 1 and info["w"] == 320 and sp is None)

    actual_probe = vn.read_probe_metadata
    def reject_combined(path, **kwargs):
        if ":stream_tags=rotate" in kwargs["entries"] and App.CV_PROBE in kwargs["entries"]:
            raise subprocess.CalledProcessError(1, "ffprobe")
        return actual_probe(path, **kwargs)
    with patch.object(vn, "read_probe_metadata", side_effect=reject_combined), \
            patch.object(app, "_cv_reencode", return_value=True) as encode:
        app._cv_one({"video": rotated}, O / "out.mp4", cfg, 1, 1)
    check("旧 ffprobe 拒绝组合时分开读取参数和旋转",
          encode.call_args.args[3:5] == (app._probe(rotated), app._cv_srcparams(rotated)))

elif SCN == "fallback":
    print("[自动回退] 不支持的源不能失败，要自己转成重编码")
    mkv(S / "EP01.mp4", vc="libvpx-vp9", w=320, h=180, dur=2)   # vp9 走不了无损
    mkimg(Cv / "01.jpg", 320, 180)
    before = frames_of(S / "EP01.mp4")
    app = newapp()
    run_cover(app, S, Cv, O, "add", 1)
    log = "\n".join(app.logs)
    check("说明了为什么用不了无损", "无损模式用不了" in log,
          [l for l in app.logs if "无损" in l])
    out = O / "EP01.mp4"
    check("仍然出片了", out.exists())
    if out.exists():
        check("帧数还是对的", abs(frames_of(out) - before - 1) <= 2,
              "%d -> %d" % (before, frames_of(out)))
    app.destroy()

elif SCN == "hevc":
    print("[H.265 源] hevc 也要能无损拼，拼不动至少不能出坏片")
    mkv(S / "EP01.mp4", vc="libx265", w=720, h=1280, dur=2,
        extra=("-tag:v", "hvc1", "-x265-params", "log-level=error"))
    mkimg(Cv / "01.jpg", 720, 1280)
    src = S / "EP01.mp4"
    before, bmd5 = frames_of(src), framemd5(src)
    app = newapp()
    run_cover(app, S, Cv, O, "add", 1)
    out = O / "EP01.mp4"
    log = "\n".join(app.logs)
    lossless = "无损完成，原片未重编码" in log
    print("       （本次走的是 %s）" % ("无损" if lossless else "重编码回退"))
    check("出片了", out.exists())
    if out.exists():
        check("正好多 1 帧", abs(frames_of(out) - before - 1) <= 1,
              "%d -> %d" % (before, frames_of(out)))
        if lossless:
            check("原片逐帧哈希不变", framemd5(out, skip=1) == bmd5)
        r = sh(FF, "-v", "error", "-i", str(out), "-f", "null", "-")
        check("整片能完整解码无报错", not vn.decode_damage(r.stderr),
              r.stderr.decode("utf-8", "replace")[:120])
    app.destroy()

elif SCN == "cjk":
    print("[中文路径] concat 清单必须能认中文文件名")
    mkv(S / "剧名 第01集 终.mp4", dur=2)
    mkimg(Cv / "封面 01.jpg")
    src = S / "剧名 第01集 终.mp4"
    before, bmd5 = frames_of(src), framemd5(src)
    app = newapp()
    run_cover(app, S, Cv, O, "add", 1)
    out = O / "剧名 第01集 终.mp4"
    log = "\n".join(app.logs)
    check("中文路径也走无损", "无损完成，原片未重编码" in log,
          [l for l in app.logs if "无损" in l or "重编码" in l])
    check("产出存在", out.exists(), [p.name for p in O.rglob("*")])
    if out.exists():
        check("正好多 1 帧", frames_of(out) == before + 1,
              "%d -> %d" % (before, frames_of(out)))
        check("原片逐帧哈希不变", framemd5(out, skip=1) == bmd5)
    check("没有 .part 残骸", not list(O.rglob("*.part")))
    app.destroy()

print()
if FAIL:
    print(">>> %s 失败: %s" % (SCN, FAIL)); os._exit(1)
print(">>> %s 通过" % SCN)
os._exit(0)
