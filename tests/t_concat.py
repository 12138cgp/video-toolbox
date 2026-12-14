# -*- coding: utf-8 -*-
"""按文件名集数拼接的真实媒体回归：顺序、音画、兼容处理及失败保护。"""
from __future__ import annotations

import array
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
import video_concat as vc

WORK_ROOT = Path(__file__).parent / ".work"
WORK_ROOT.mkdir(parents=True, exist_ok=True)
FF = PROJECT_ROOT / "vendor" / "ffmpeg" / "ffmpeg.exe"
FP = PROJECT_ROOT / "vendor" / "ffmpeg" / "ffprobe.exe"
FAIL: list[str] = []
ASSERTIONS = 0
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def check(name, condition, detail=""):
    global ASSERTIONS
    ASSERTIONS += 1
    print("  %s  %s%s" % ("PASS" if condition else "FAIL", name,
                          ("   " + str(detail)) if detail else ""))
    if not condition:
        FAIL.append(name)


def rejected(name, action, error=vc.ConcatError):
    try:
        action()
    except error as exc:
        check(name, True, str(exc).splitlines()[0])
        return exc
    except Exception as exc:
        check(name, False, f"应为 {error.__name__}，实际 {type(exc).__name__}: {exc}")
    else:
        check(name, False, "没有拒绝操作")
    return None


def run(executable, *args):
    result = subprocess.run([str(executable), *map(str, args)],
                            capture_output=True, timeout=60, creationflags=FLAGS)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace"))
    return result.stdout


def make_clip(path, color, *, size="160x120", fps=10, duration=1, tone=None):
    args = ["-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
            f"color=c={color}:s={size}:r={fps}:d={duration}"]
    if tone is not None:
        args += ["-f", "lavfi", "-i", f"sine=frequency={tone}:sample_rate=48000:duration={duration}"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "20",
             "-pix_fmt", "yuv420p", "-g", str(fps), "-video_track_timescale", "90000"]
    if tone is not None:
        args += ["-c:a", "aac", "-ar", "48000", "-ac", "2"]
    args += ["-t", str(duration), str(path)]
    run(FF, *args)
    return path


def probe(path):
    return json.loads(run(FP, "-v", "error", "-show_streams", "-show_format",
                          "-of", "json", path))


def frame_rgb(path, second):
    raw = run(FF, "-v", "error", "-ss", second, "-i", path, "-frames:v", "1",
              "-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1")
    if len(raw) != 3:
        raise AssertionError(f"{second}s 解码 RGB 帧长度异常：{len(raw)}")
    return tuple(raw)


def audio_rms(path, second):
    raw = run(FF, "-v", "error", "-ss", second, "-i", path, "-t", "0.2",
              "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "pipe:1")
    pcm = array.array("h")
    pcm.frombytes(raw)
    if not pcm:
        raise AssertionError(f"{second}s 音轨为空")
    return math.sqrt(sum(value * value for value in pcm) / len(pcm))


def snapshot(paths):
    return {path: (path.stat().st_size, path.stat().st_mtime_ns,
                   hashlib.sha256(path.read_bytes()).hexdigest()) for path in paths}


def planned(folder, cancel=None):
    return vc.build_plan(vc.discover_episodes(folder), ffprobe=FP,
                         cancel_event=cancel or threading.Event())


def concatenate(plan, output, *, cancel=None, progress=None, ffmpeg=FF):
    return vc.concatenate(plan, output, ffmpeg=ffmpeg, ffprobe=FP,
                          cancel_event=cancel or threading.Event(), progress=progress)


def assert_media(name, output, duration, colors, *, audio=None, size=None, fps=None):
    data = probe(output)
    streams = data["streams"]
    video = next(stream for stream in streams if stream["codec_type"] == "video")
    observed_duration = float(data["format"]["duration"])
    check(name + "总时长未缺集", abs(observed_duration - duration) < 0.25,
          f"{observed_duration:.3f}s / {duration:.3f}s")
    for second, channel in colors:
        rgb = frame_rgb(output, second)
        other = [value for index, value in enumerate(rgb) if index != channel]
        check(name + f" {second:.1f}s画面颜色与集序一致",
              rgb[channel] > 70 and rgb[channel] > max(other) + 50, rgb)
    if audio is not None:
        check(name + "音轨数量", sum(s["codec_type"] == "audio" for s in streams) == audio)
    if size is not None:
        check(name + "统一首集画幅", (video["width"], video["height"]) == size,
              f'{video["width"]}x{video["height"]}')
    if fps is not None:
        numerator, denominator = map(int, video["avg_frame_rate"].split("/"))
        check(name + "统一首集帧率", abs(numerator / denominator - fps) < 0.01,
              video["avg_frame_rate"])
    # 整片解码，而非只检查封装头或抽样帧，损坏的中间一集同样应暴露。
    run(FF, "-v", "error", "-xerror", "-i", output, "-f", "null", "-")
    check(name + "整片音画解码无错误", True)


def assert_clean(name, directory, before):
    check(name + "临时文件已清理", set(directory.iterdir()) == before,
          sorted(path.name for path in directory.iterdir()))


check("内置 FFmpeg / FFprobe 可用", FF.is_file() and FP.is_file())
with tempfile.TemporaryDirectory(prefix="concat_", dir=WORK_ROOT) as temporary:
    root = Path(temporary)
    print("\n[1] 文件名数字按集序排序，显式集号优先，限制当前目录")
    names = root / "names"
    names.mkdir()
    expected_names = ["剧2026 第1集 2160p.MP4", "剧2026 EP02 1080p.mp4",
                      "剧2026 episode 10 720p.mkv", "剧2026 第十二集 1080p.mov"]
    for name in reversed(expected_names):
        (names / name).write_bytes(b"not probed by discovery")
    (names / "说明.txt").write_text("只扫描视频", encoding="utf-8")
    (names / "subfolder").mkdir()
    (names / "subfolder" / "EP999.mp4").write_bytes(b"ignored")
    episodes = vc.discover_episodes(names)
    check("数字顺序 1、2、10、12，分辨率和年份不冒充集数",
          [episode.number for episode in episodes] == [1, 2, 10, 12])
    check("返回的文件顺序正确且只扫描当前目录",
          [episode.path.name for episode in episodes] == expected_names)
    fallback = root / "fallback"
    fallback.mkdir()
    for name in ("剧2026_010.mp4", "剧2026_002.mp4", "剧2026_001.mp4"):
        (fallback / name).touch()
    check("无显式标记采用文件名最后一组数字",
          [episode.number for episode in vc.discover_episodes(fallback)] == [1, 2, 10])
    for filename, expected in (
        ("LoveStoryEP01_1080p.mp4", 1), ("LoveStoryep02_720p.mp4", 2),
        ("SeaEpisode-004_v2.mov", 4), ("短剧第十二集_1080P.mp4", 12),
        ("S02E08_4k.mp4", 8), ("剧_037_1920x1080_v2.mp4", 37),
        ("仅清晰度_720p.mp4", None), ("Scene03_v5.mp4", 3),
        ("短剧_03_4K.mp4", 3), ("影集_05_1080p60.mp4", 5),
    ):
        check("区分集号、分辨率与版本 " + filename, vc._episode_number(Path(filename)) == expected)
    check("无标记时打包不取普通数字", vc.explicit_episode_number("Scene04") is None)
    rejected("中英文集号冲突", lambda: vc.explicit_episode_number("LoveStoryEP01_第二集"))

    invalid = root / "invalid"
    invalid.mkdir()
    rejected("空目录不能拼接", lambda: vc.discover_episodes(invalid))
    (invalid / "EP1.mp4").touch()
    rejected("只有一集不能拼接", lambda: vc.discover_episodes(invalid))
    (invalid / "EP2.mp4").touch()
    (invalid / "未标集号.mp4").touch()
    rejected("无集号的视频不能被静默漏掉", lambda: vc.discover_episodes(invalid))
    (invalid / "未标集号.mp4").unlink()
    (invalid / "第1集.mov").touch()
    rejected("重复集号拒绝按路径任意排列", lambda: vc.discover_episodes(invalid))
    rejected("目录不存在有明确错误", lambda: vc.discover_episodes(root / "missing"))

    print("\n[2] 无损拼接真实 EP1 红、EP2 绿、EP10 蓝，支持中文、空格、单引号路径")
    source = root / "中文 剧's 源素材"
    source.mkdir()
    clips = [make_clip(source / "剧's EP1.mp4", "red", tone=440),
             make_clip(source / "剧's EP2.mp4", "green", tone=660),
             make_clip(source / "剧's EP10.mp4", "blue", tone=880)]
    originals = snapshot(clips)
    plan = planned(source)
    check("相同编码参数选择直接拼接", plan.copy_compatible, plan.reason)
    check("计划按数值集号排列", [clip.number for clip in plan.clips] == [1, 2, 10])
    check("计划准确统计总时长", abs(plan.duration - 3) < 0.1, plan.duration)
    outputs = root / "中文 输出's 目录"
    outputs.mkdir()
    output = outputs / "整剧's 拼接.mp4"
    progress = []
    result = concatenate(plan, output, progress=lambda percent, message: progress.append((percent, message)))
    check("返回成功的实际输出路径", Path(result).resolve() == output.resolve() and output.is_file())
    check("进度在 0 到 100 之间且成功达到 100", bool(progress)
          and all(0 <= percent <= 100 for percent, _ in progress)
          and progress[-1][0] == 100, progress)
    check("进度不后退", all(a[0] <= b[0] for a, b in zip(progress, progress[1:])))
    assert_media("直接拼接", output, 3, [(0.5, 0), (1.5, 1), (2.5, 2)], audio=1)
    check("直接拼接保留三集音频", all(audio_rms(output, t) > 100 for t in (0.5, 1.5, 2.5)))
    check("拼接成功不修改原始视频", snapshot(clips) == originals)
    assert_clean("成功后", outputs, {output})
    same_folder_output = source / "全集.mp4"
    concatenate(plan, same_folder_output)
    check("允许在素材目录内另存新文件", same_folder_output.is_file())
    check("同目录另存不修改原始视频", snapshot(clips) == originals)
    same_folder_output.unlink()

    print("\n[3] 有声和无声混合时补齐静音，三集音画都保留")
    mixed = root / "mixed"
    mixed.mkdir()
    mixed_clips = [make_clip(mixed / "EP1.mp4", "red", tone=440),
                   make_clip(mixed / "EP2.mp4", "green"),
                   make_clip(mixed / "EP10.mp4", "blue", tone=880)]
    mixed_before = snapshot(mixed_clips)
    mixed_plan = planned(mixed)
    check("有声无声混合要求统一参数", not mixed_plan.copy_compatible, mixed_plan.reason)
    mixed_output = outputs / "混合音轨.mp4"
    concatenate(mixed_plan, mixed_output)
    assert_media("音轨混合", mixed_output, 3, [(0.5, 0), (1.5, 1), (2.5, 2)], audio=1)
    levels = [audio_rms(mixed_output, t) for t in (0.5, 1.5, 2.5)]
    check("中间静音保持原位置，两侧音频未移位", levels[0] > 100 and levels[1] < 5 and levels[2] > 100,
          [round(value, 1) for value in levels])
    check("混合音轨处理不修改原始视频", snapshot(mixed_clips) == mixed_before)
    silent_first = root / "silent first"
    silent_first.mkdir()
    shutil.copyfile(mixed_clips[1], silent_first / "EP1.mp4")
    shutil.copyfile(mixed_clips[2], silent_first / "EP2.mp4")
    silent_first_plan = planned(silent_first)
    check("第一集无声也不能丢弃后续音轨", not silent_first_plan.copy_compatible)
    silent_first_output = outputs / "首集无声.mp4"
    concatenate(silent_first_plan, silent_first_output)
    assert_media("首集无声", silent_first_output, 2, [(0.5, 1), (1.5, 2)], audio=1)
    check("第一集静音且第二集保留声音", audio_rms(silent_first_output, 0.5) < 5
          and audio_rms(silent_first_output, 1.5) > 100)

    print("\n[4] 不同画幅和帧率统一为首集，完整保留每一集")
    varying = root / "varying"
    varying.mkdir()
    varying_clips = [make_clip(varying / "EP1.mp4", "red", size="160x120", fps=10),
                     make_clip(varying / "EP2.mp4", "green", size="120x160", fps=15),
                     make_clip(varying / "EP10.mp4", "blue", size="240x120", fps=20)]
    varying_plan = planned(varying)
    check("不同参数要求统一处理", not varying_plan.copy_compatible, varying_plan.reason)
    check("计划画幅和帧率取首集", (varying_plan.width, varying_plan.height) == (160, 120)
          and abs(float(varying_plan.fps) - 10) < 0.01)
    varying_output = outputs / "统一参数.mp4"
    concatenate(varying_plan, varying_output)
    assert_media("统一参数", varying_output, 3, [(0.5, 0), (1.5, 1), (2.5, 2)],
                 size=(160, 120), fps=10)

    print("\n[4a] 首个画面和首个声音的时间差保留")
    offset = root / "offset"
    offset.mkdir()
    late_video = offset / "LoveStoryEP01_1080p.mp4"
    late_sound = offset / "LoveStoryEP02_720p.mp4"
    run(FF, "-v", "error", "-itsoffset", "0.6", "-f", "lavfi", "-i", "color=red:s=160x120:r=25:d=2",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2.6",
        "-vf", "drawbox=t=fill:color=blue:enable='gte(n,25)'", "-fps_mode", "passthrough",
        "-c:v", "libx264", "-c:a", "aac", late_video)
    run(FF, "-v", "error", "-f", "lavfi", "-i", "color=green:s=240x160:r=30:d=2",
        "-itsoffset", "0.6", "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=1.4",
        "-vf", "select='lt(t,1)+not(mod(n,2))'", "-fps_mode", "vfr",
        "-c:v", "libx264", "-c:a", "aac", late_sound)
    offset_plan = planned(offset)
    check("英文剧名按明确集号拼接", [c.number for c in offset_plan.clips] == [1, 2])
    check("确认测试源画面延迟及变帧率", abs(float(offset_plan.clips[0].video["start_time"]) - .6) < .01 and
          offset_plan.clips[1].video["avg_frame_rate"] != offset_plan.clips[1].video["r_frame_rate"])
    check("测试源在 1.6 秒处变色", frame_rgb(late_video, 1.49)[0] > 220 and frame_rgb(late_video, 1.72)[2] > 220)
    offset_output = outputs / "音画起点.mp4"
    concatenate(offset_plan, offset_output)
    assert_media("不同起点", offset_output, 4.6, [(0.2, 0), (1.49, 0), (1.72, 2), (2.8, 1)], audio=1)
    check("第一集声音从片头开始", audio_rms(offset_output, .1) > 100)
    check("第二集延迟的声音前段补静音", audio_rms(offset_output, 2.8) < 10)
    check("第二集声音按原时间出现", audio_rms(offset_output, 3.4) > 100)

    print("\n[5] 已有输出、输入覆盖及预览后素材变化保护")
    existing_hash = hashlib.sha256(output.read_bytes()).hexdigest()
    rejected("拒绝覆写已存在的输出", lambda: concatenate(plan, output))
    check("已有输出内容保持不变", hashlib.sha256(output.read_bytes()).hexdigest() == existing_hash)
    rejected("拒绝以原输入作为输出", lambda: concatenate(plan, clips[0]))
    check("同路径拒绝后所有输入保持不变", snapshot(clips) == originals)
    rejected("非 MP4 输出不会悄悄写入错误封装", lambda: concatenate(plan, outputs / "wrong.avi"))
    check("拒绝非 MP4 后未写出文件", not (outputs / "wrong.avi").exists())

    changed = root / "changed"
    changed.mkdir()
    changed_clips = [changed / "EP1.mp4", changed / "EP2.mp4"]
    for src, dst in zip(clips, changed_clips):
        shutil.copyfile(src, dst)
    changed_plan = planned(changed)
    with changed_clips[1].open("ab") as handle:
        handle.write(b"changed-after-preview")
    changed_before = snapshot(changed_clips)
    changed_output = outputs / "stale-preview.mp4"
    rejected("预览后素材被修改必须重新预览", lambda: concatenate(changed_plan, changed_output))
    check("过期预览不发布输出", not changed_output.exists())
    check("检测素材变化不修改用户文件", snapshot(changed_clips) == changed_before)
    added_plan = planned(source)
    shutil.copyfile(clips[0], source / "EP3.mp4")
    rejected("预览后新加入一集不能静默漏拼", lambda: concatenate(added_plan, outputs / "stale-list.mp4"))
    check("文件列表变化不发布输出", not (outputs / "stale-list.mp4").exists())
    (source / "EP3.mp4").unlink()

    print("\n[6] 取消和 FFmpeg 失败不留半成品，不改动输入")
    error_dir = root / "cancel and failure"
    error_dir.mkdir()
    preset_cancel = threading.Event()
    preset_cancel.set()
    rejected("预览前已取消可中止", lambda: planned(source, preset_cancel), vc.ConcatCancelled)
    cancelled_output = error_dir / "cancelled.mp4"
    rejected("执行前已取消不启动拼接", lambda: concatenate(plan, cancelled_output, cancel=preset_cancel),
             vc.ConcatCancelled)
    assert_clean("执行前取消", error_dir, set())
    rejected("FFmpeg 程序不存在返回明确错误",
             lambda: concatenate(plan, error_dir / "missing-tool.mp4", ffmpeg=root / "missing.exe"))
    assert_clean("程序启动失败", error_dir, set())
    # 用实际 ffprobe 作为错误的执行程序，它必然拒绝 FFmpeg 参数并非零退出。
    rejected("FFmpeg 非零退出不会伪报成功",
             lambda: concatenate(plan, error_dir / "tool-failed.mp4", ffmpeg=FP))
    assert_clean("编码程序失败", error_dir, set())

    cancel = threading.Event()
    processes = []
    original_popen = subprocess.Popen
    started = threading.Event()

    def realtime_popen(args, *positional, **kwargs):
        # 限制测试中的真实 FFmpeg 读取速度，稳定覆盖进程运行期间的取消。
        args = list(args)
        is_encoder = Path(args[0]).resolve() == FF.resolve()
        if is_encoder:
            input_index = args.index("-i")
            args[input_index:input_index] = ["-re"]
        process = original_popen(args, *positional, **kwargs)
        if is_encoder:
            processes.append(process)
            started.set()
        return process

    def request_cancel():
        if started.wait(timeout=5):
            time.sleep(0.25)
            cancel.set()

    cancel_thread = threading.Thread(target=request_cancel, daemon=True)
    cancel_thread.start()
    cancel_start = time.monotonic()
    with patch.object(subprocess, "Popen", side_effect=realtime_popen):
        rejected("正在编码时取消可回收子进程",
                 lambda: concatenate(mixed_plan, error_dir / "inflight.mp4", cancel=cancel),
                 vc.ConcatCancelled)
    cancel_thread.join(timeout=6)
    check("取消确实发生在 FFmpeg 已启动之后", started.is_set() and cancel.is_set() and bool(processes))
    check("取消在合理时间内完成", time.monotonic() - cancel_start < 10)
    check("取消后所有 FFmpeg 子进程都已结束", all(process.poll() is not None for process in processes))
    assert_clean("执行中取消", error_dir, set())
    check("失败和取消均不修改原素材", snapshot(clips) == originals and snapshot(mixed_clips) == mixed_before)

print()
if FAIL:
    print(">>> 失败: %d/%d 条断言：%s" % (len(FAIL), ASSERTIONS, FAIL))
    raise SystemExit(1)
print(">>> 通过: %d 条断言" % ASSERTIONS)
