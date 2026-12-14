# -*- coding: utf-8 -*-
"""原 duration.py 逐项对照、实素材对照与分钟显示回归，不启动 GUI。"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
import duration_stats as ds
import video_normalizer as vn

FIXTURE = Path(__file__).parent / "fixtures" / "duration_original.py"
spec = importlib.util.spec_from_file_location("duration_original_fixture", FIXTURE)
original = importlib.util.module_from_spec(spec)
spec.loader.exec_module(original)
WORK_ROOT = Path(os.environ.get("VIDEO_TOOLBOX_TEST_ROOT", Path(__file__).parent / ".work"))
WORK_ROOT.mkdir(parents=True, exist_ok=True)
FF = PROJECT_ROOT / "vendor" / "ffmpeg" / "ffmpeg.exe"
FP = PROJECT_ROOT / "vendor" / "ffmpeg" / "ffprobe.exe"
FAIL: list[str] = []
ASSERTIONS = 0


def check(name, condition, detail=""):
    global ASSERTIONS
    ASSERTIONS += 1
    print("  %s  %s%s" % ("PASS" if condition else "FAIL", name,
                          ("   " + str(detail)) if detail else ""))
    if not condition:
        FAIL.append(name)


class FakeWidget:
    def __init__(self, **options):
        self.options = dict(options)

    def config(self, **options):
        self.options.update(options)

    configure = config


class FakeTree:
    def __init__(self):
        self.rows = {"stale": {"values": ("旧扫描结果",)}}
        self.deleted = []

    def get_children(self):
        return tuple(self.rows)

    def delete(self, *items):
        self.deleted.extend(items)
        for item in items:
            self.rows.pop(item)

    def insert(self, parent, position, **options):
        self.rows[str(len(self.rows))] = options


class FakeApp:
    def __init__(self, jobs, duration_result=None):
        self.jobs, self.duration_result, self.scan_key = jobs, duration_result, None
        self.cfg = {"target_w": 1440, "target_h": 2560}
        self.tree = FakeTree()
        for name in ("lbl_total", "lbl_duration", "lbl_ok", "lbl_res", "lbl_asp", "lbl_prog"):
            setattr(self, name, FakeWidget(text="旧状态"))
        self.pbar, self.logs = FakeWidget(value=99), []
        self.hint_updates = self.button_updates = 0

    def log(self, message):
        self.logs.append(message)

    def _toggle_empty_hint(self):
        self.hint_updates += 1

    def _update_action_buttons(self):
        self.button_updates += 1


def job(duration, status=vn.Job.STATUS_OK, w=1440, h=2560, rel="测试.mp4"):
    return SimpleNamespace(duration=duration, status=status, w=w, h=h, rel=rel)


def info_for(path, seconds):
    return {"path": str(path), "duration_seconds": seconds,
            "duration_hours": seconds / 3600, "duration_minutes": seconds / 60,
            "size_mb": 0.0}


def result_for(durations):
    total, info = 0.0, []
    for index, seconds in enumerate(durations):
        if seconds > 0:
            total += seconds
            info.append(info_for(f"第{index + 1}集.mp4", seconds))
    return total, info


def render(durations):
    # 转码清单的文件数和视频流时长刻意与统计源不一致。
    app = FakeApp([job(999999, rel="不参与统计.webm")], result_for(durations))
    vn.App._render_scan(app)
    return app


print("\n[1] 原脚本统计独立于转码清单，最终统一显示两位小数分钟")
cases = [
    ("10分30秒", [630], "10.50", "10.50"),
    ("超过一小时", [5400], "90.00", "90.00"),
    ("整小时", [3600], "60.00", "60.00"),
    ("小于一分钟", [30], "0.50", "0.50"),
    ("接近一分钟保留小数秒", [59.9], "1.00", "1.00"),
    ("亚秒不能先截断", [0.6], "0.01", "0.01"),
    ("分钟后的亚秒不能截断", [60.6], "1.01", "1.01"),
    ("舍入向下", [60.29], "1.00", "1.00"),
    ("舍入向上", [60.31], "1.01", "1.01"),
    ("极短正时长仍显示", [0.01], "0.00", "0.00"),
    ("多集平均", [630, 1230], "31.00", "15.50"),
    ("先求和再换算舍入", [0.49, 0.49, 0.49], "0.02", "0.01"),
    ("平均不能用已舍入总分钟算", [0.2, 0.2], "0.01", "0.00"),
    ("平均分母只含原脚本有效文件", [630, 0, -1], "10.50", "10.50"),
]
for name, durations, total, average in cases:
    app = render(durations)
    text, count = app.lbl_duration.options["text"], len(app.duration_result[1])
    expected = (f"时长统计（原脚本）：共 {count} 个 · 总时长 {total} 分钟"
                f"（单集均 {average} 分钟）")
    check(name + "完整统计文案", text == expected, text)
    check(name + "不混入小时或秒", "小时" not in text and "秒" not in text)
    check(name + "转码清单不冒充统计", app.lbl_total.options["text"] ==
          "转码清单 1 个   目标 1440×2560（9:16）")

print("\n[2] 未完成与已完成空结果明确区分，不展示过期或部分时长")
incomplete = FakeApp([job(630)], None)
vn.App._render_scan(incomplete)
check("未完成不能从Job计算伪统计", incomplete.lbl_duration.options["text"] ==
      "时长统计：未完成，请重新扫描", incomplete.lbl_duration.options["text"])
check("未完成不能写成功统计日志", not any("总时长" in line for line in incomplete.logs))
for name, durations in (("没有文件", []), ("零时长", [0]), ("未知负时长", [-1]),
                        ("零与未知混合", [0, -1])):
    empty = render(durations)
    check(name + "完成空结果显示0.00", empty.lbl_duration.options["text"] ==
          "时长统计（原脚本）：共 0 个 · 总时长 0.00 分钟（单集均 0.00 分钟）")
empty_jobs = FakeApp([], result_for([630, 1230]))
vn.App._render_scan(empty_jobs)
check("转码清单为空统计仍可有结果", "共 2 个 · 总时长 31.00 分钟" in
      empty_jobs.lbl_duration.options["text"])
check("空转码清单不影响统计平均", "单集均 15.50 分钟" in
      empty_jobs.lbl_duration.options["text"])

print("\n[3] 扫描分类、列表和状态更新不受统计口径改变影响")
app = FakeApp([
    job(630, vn.Job.STATUS_OK, rel="合格.mp4"),
    job(300, vn.Job.STATUS_RES, 720, 1280, "需放大.mp4"),
    job(60, vn.Job.STATUS_RES, 2160, 3840, "需缩小.mp4"),
    job(0, vn.Job.STATUS_ASPECT, 1920, 1080, "横屏.mp4"),
], result_for([630, 1230]))
vn.App._render_scan(app)
check("4个转码文件和目标尺寸保留", app.lbl_total.options["text"] ==
      "转码清单 4 个   目标 1440×2560（9:16）")
check("统计只用独立结果而非Job", app.lbl_duration.options["text"] ==
      "时长统计（原脚本）：共 2 个 · 总时长 31.00 分钟（单集均 15.50 分钟）")
check("旧列表已清理", app.tree.deleted == ["stale"])
rows = list(app.tree.rows.values())
check("新列表行数与文件数一致", len(rows) == 4)
check("行内容及分类文字保留", [row["values"] for row in rows] == [
    ("合格.mp4", "1440×2560", "9:16", "已合格"),
    ("需放大.mp4", "720×1280", "9:16", "分辨率不符（需放大）"),
    ("需缩小.mp4", "2160×3840", "9:16", "分辨率不符（需缩小）"),
    ("横屏.mp4", "1920×1080", "16:9", "比例不符")])
check("分类和间隔行样式保留", [row["tags"] for row in rows] == [
    ("ok",), ("res", "odd"), ("res",), ("aspect", "odd")])
check("三类文件计数保留", [label.options["text"] for label in
      (app.lbl_ok, app.lbl_res, app.lbl_asp)] == ["1", "2", "1"])
check("三类有文件时颜色保留", [label.options["fg"] for label in
      (app.lbl_ok, app.lbl_res, app.lbl_asp)] == [vn.C["ok"], vn.C["warn"], vn.C["err"]])
check("转码汇总文字颜色保留", app.lbl_total.options["fg"] == vn.C["text2"])
check("时长及扫描完成日志均保留", app.logs == ["[时长] " + app.lbl_duration.options["text"],
      "[扫描] 完成：已合格 1 / 分辨率不符 2 / 比例不符 1"])
check("进度条归零", app.pbar.options["value"] == 0)
check("旧进度文案清空", app.lbl_prog.options["text"] == "")
check("空列表提示和操作按钮均刷新", app.hint_updates == 1 and app.button_updates == 1)
check("空列表三类计数为零", all(label.options["text"] == "0" for label in
      (empty_jobs.lbl_ok, empty_jobs.lbl_res, empty_jobs.lbl_asp)))
check("空列表分类颜色保持弱化", all(label.options["fg"] == vn.C["text3"] for label in
      (empty_jobs.lbl_ok, empty_jobs.lbl_res, empty_jobs.lbl_asp)))


class FakeProcess:
    def __init__(self, stdout, returncode=0, stderr=""):
        self.output, self.error, self.returncode = stdout, stderr, returncode
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        self.waited = False

    def communicate(self, timeout=None):
        return self.output, self.error

    def poll(self):
        return self.returncode

    def wait(self):
        self.waited = True
        return self.returncode


print("\n[4] ffprobe字段、失败处理与原脚本逐项一致，不回退视频流")
probe_cases = [
    ("保留容器原始小数", '{"format":{"duration":"630.123456"}}', 0, 630.123456),
    ("视频流时长不同不采用", '{"format":{"duration":"630.5"},"streams":[{"duration":"600"}]}', 0, 630.5),
    ("容器缺失不回退视频流", '{"streams":[{"duration":"999"}]}', 0, 0),
    ("容器字段缺失不回退视频流", '{"format":{},"streams":[{"duration":"999"}]}', 0, 0),
    ("N/A不回退视频流", '{"format":{"duration":"N/A"},"streams":[{"duration":"999"}]}', 0, 0),
    ("非法JSON为失败", 'not json', 0, 0),
    ("失败退出不采用输出时长", '{"format":{"duration":"999"}}', 1, 0),
    ("零时长原样返回", '{"format":{"duration":"0"}}', 0, 0),
    ("负时长原样返回", '{"format":{"duration":"-3.5"}}', 0, -3.5),
]
for name, payload, rc, expected in probe_cases:
    process = FakeProcess(payload, rc)
    with patch.object(ds.subprocess, "Popen", return_value=process) as spawn:
        actual = ds.get_video_duration_with_ffmpeg("素材.mp4", ffprobe=FP)
    with patch.object(original.subprocess, "run", return_value=SimpleNamespace(
            returncode=rc, stdout=payload, stderr="")), contextlib.redirect_stdout(io.StringIO()):
        old = original.get_video_duration_with_ffmpeg("素材.mp4")
    check(name + "与原脚本一致", actual == old == expected, actual)
    check(name + "只调用format.duration一次", spawn.call_count == 1 and
          spawn.call_args.args[0] == [str(FP), "-v", "error", "-show_entries",
                                     "format=duration", "-of", "json", "素材.mp4"])
    check(name + "子进程与管道已回收", process.waited and process.stdout.closed and
          process.stderr.closed)
for seconds in (0.0, -1.0, float("nan"), 0.000001, 630.123456):
    with patch.object(ds, "get_video_duration_with_ffmpeg", return_value=seconds):
        actual = ds.process_single_video(FIXTURE, ffprobe=FP)
    with patch.object(original, "get_video_duration_with_ffmpeg", return_value=seconds), \
            contextlib.redirect_stdout(io.StringIO()):
        old = original.process_single_video(FIXTURE)
    check(f"仅正值入统计 {seconds}", actual == old)
    if seconds > 0:
        check(f"明细字段及未舍入秒数 {seconds}", set(actual) == {
            "path", "duration_seconds", "duration_hours", "duration_minutes", "size_mb"}
              and actual["duration_seconds"] == seconds)

print("\n[5] 原始float +=及as_completed顺序不替换成预先舍入或其他求和")
check("默认8种后缀与原脚本相同", tuple(ds.VIDEO_EXTENSIONS) ==
      (".mp4", ".avi", ".mov", ".mkv", ".flv", ".wmv", ".mpeg", ".mpg"))
check("线程数沿用cpu_count乘4", ds.MAX_WORKERS == original.MAX_WORKERS)
for name, values, reverse in (
        ("原始浮点小数", [0.1, 0.2, 0.3], False),
        ("大数后小数不改用fsum", [1e16, 1.0, 1.0], False),
        ("先完成小数保持完成顺序", [1e16, 1.0, 1.0], True),
        ("逐集不能先舍入分钟", [0.49, 0.49, 0.49], False)):
    names = [f"{i}.mp4" for i in range(len(values))]
    def fake_item(path, **kwargs):
        return info_for(path, values[int(path.stem)])
    def completed(futures):
        return iter(list(reversed(futures)) if reverse else futures)
    with patch.object(ds.os, "walk", return_value=[("fixture", [], names)]) as walk, \
            patch.object(ds, "process_single_video", side_effect=fake_item), \
            patch.object(ds, "as_completed", side_effect=completed):
        actual = ds.calculate_total_video_duration("fixture", ffprobe=FP)
    check(name + "walk使用默认参数", walk.call_args.args == ("fixture",) and not walk.call_args.kwargs)
    with patch.object(original.os, "walk", return_value=[("fixture", [], names)]), \
            patch.object(original, "process_single_video", side_effect=fake_item), \
            patch.object(original, "as_completed", side_effect=completed), \
            contextlib.redirect_stdout(io.StringIO()):
        old = original.calculate_total_video_duration("fixture")
    check(name + "总秒和明细完全一致", actual == old, repr(actual[0]))
    sequential = 0.0
    for item in actual[1]:
        sequential += item["duration_seconds"]
    check(name + "按完成顺序逐个float累加", actual[0] == sequential)


def run_ffmpeg(*args):
    result = subprocess.run([str(FF), "-hide_banner", "-loglevel", "error", "-y", *args],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError(result.stderr)


def original_result(folder, extensions=None):
    # 原脚本固定从PATH找ffprobe；只在测试进程临时注入项目同一内置版本。
    path = str(FP.parent) + os.pathsep + os.environ.get("PATH", "")
    with patch.dict(os.environ, {"PATH": path}), contextlib.redirect_stdout(io.StringIO()):
        return original.calculate_total_video_duration(folder, extensions)


def index_info(info):
    return {item["path"]: item for item in info}


print("\n[6] 相同内置ffprobe：原脚本与新统计实素材逐文件、计数、总秒数对照")
check("内置ffmpeg和ffprobe均存在", FF.is_file() and FP.is_file())
with tempfile.TemporaryDirectory(prefix="duration_", dir=WORK_ROOT) as temp:
    root = Path(temp)
    base = root / "音画不同长.mp4"
    run_ffmpeg("-f", "lavfi", "-i", "testsrc2=s=64x64:r=10:d=1",
               "-f", "lavfi", "-i", "sine=f=440:d=2", "-c:v", "libx264",
               "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(base))
    probe = subprocess.run([str(FP), "-v", "error", "-show_entries",
                            "format=duration:stream=codec_type,duration", "-of", "json", str(base)],
                           capture_output=True, text=True, encoding="utf-8", check=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    data = json.loads(probe.stdout)
    container_duration = float(data["format"]["duration"])
    stream_duration = float(next(item["duration"] for item in data["streams"]
                                 if item["codec_type"] == "video"))
    check("素材确实是音频长于视频", container_duration > stream_duration,
          f"format={container_duration}; video={stream_duration}")
    # 相同内容更换后缀，验证原脚本后缀筛选、不另加封装解码条件。
    for suffix in (".avi", ".mov", ".mkv", ".flv", ".wmv", ".mpeg", ".mpg", ".MP4"):
        shutil.copyfile(base, root / ("原后缀" + suffix))
    for suffix in (".webm", ".ts", ".m4v"):
        shutil.copyfile(base, root / ("不应统计" + suffix))
    output = root / "output" / "子目录"
    output.mkdir(parents=True)
    shutil.copyfile(base, output / "已有输出.mp4")
    hidden = root / ".hidden"
    hidden.mkdir()
    shutil.copyfile(base, hidden / "隐藏目录素材.mp4")
    hardlink = root / "同物理文件另一路径.mp4"
    os.link(base, hardlink)
    audio = root / "只有音轨.mp4"
    run_ffmpeg("-f", "lavfi", "-i", "sine=f=600:d=2", "-vn", "-c:a", "aac", str(audio))
    (root / "损坏.mp4").write_bytes(b"not a valid media file")
    progress_calls, logs = [], []
    actual = ds.calculate_total_video_duration(root, ffprobe=FP,
        progress=lambda done, total: progress_calls.append((done, total)), log=logs.append)
    old = original_result(root)
    actual_index, old_index = index_info(actual[1]), index_info(old[1])
    check("成功计数与原脚本完全一致", len(actual[1]) == len(old[1]) == 13,
          f"new={len(actual[1])}; original={len(old[1])}")
    check("文件路径集合与原脚本完全一致", set(actual_index) == set(old_index))
    for path, item in old_index.items():
        check("逐文件明细一致 " + str(Path(path).relative_to(root)), actual_index.get(path) == item)
    check("实素材总秒数与原脚本完全一致", actual[0] == old[0],
          f"new={actual[0]!r}; original={old[0]!r}")
    check("音画不同长统计容器而非视频流", actual_index[str(base)]["duration_seconds"] ==
          container_duration and actual_index[str(base)]["duration_seconds"] != stream_duration)
    check("嵌套输出目录没有排除", str(output / "已有输出.mp4") in actual_index)
    check("普通隐藏目录没有排除", str(hidden / "隐藏目录素材.mp4") in actual_index)
    check("硬链接不按物理文件去重", str(base) in actual_index and str(hardlink) in actual_index)
    check("音频only的mp4也统计", str(audio) in actual_index)
    check("坏文件跳过但进度完成", str(root / "损坏.mp4") not in actual_index and
          progress_calls[0] == (0, 14) and progress_calls[-1] == (14, 14), progress_calls)
    check("webm/ts/m4v不额外计入", not any(Path(path).suffix in
          (".webm", ".ts", ".m4v") for path in actual_index))
    check("错误文件有明确日志", any("损坏.mp4" in line for line in logs))

    # 用 GUI 的真实扫描入口和同一份输入验证共享探测。时长与转码选流
    # 各自保留完整口径，低配机不按逻辑核数 × 4 同时启动 ffprobe。
    scan = vn.App.__new__(vn.App)
    scan.cfg = dict(vn.DEFAULT_CONFIG, in_dir=str(root), out_dir=str(root / "output"))
    scan.ffprobe, scan.cancel_flag, scan.msgq = str(FP), threading.Event(), queue.Queue()
    scan.log = logs.append
    with patch.object(ds.subprocess, "Popen", wraps=subprocess.Popen) as probes, \
            patch.object(ds, "ThreadPoolExecutor", wraps=ds.ThreadPoolExecutor) as pool:
        scan._scan_thread()
    check("共享扫描与原脚本实素材统计、分文件明细一致",
          scan.duration_result[0] == old[0] and index_info(scan.duration_result[1]) == old_index)
    check("GUI 时长探测并发不超过四个进程", 1 <= pool.call_args.kwargs["max_workers"] <= 4)
    scanned = {j.path: j for j in scan.jobs}
    check("仅转码扩展名、重复路径、输出目录和无视频轨仍按转码规则筛选",
          all((root / ("不应统计" + ext)) in scanned for ext in (".webm", ".ts", ".m4v"))
          and len({base, hardlink} & scanned.keys()) == 1 and audio not in scanned
          and output / "已有输出.mp4" not in scanned)
    check("共享探测保留独立视频流时长", next(iter(scanned.values())).duration == stream_duration)
    base_file = root / "原后缀.MP4"
    commands = [call.args[0] for call in probes.call_args_list if call.args[0][-1] == str(base_file)]
    check("正常 MP4 只启动一次详细 ffprobe", len(commands) == 1 and vn.App.PROBE_FULL in commands[0])
    check("嵌套输出文件仅查 format.duration",
          [c.args[0][4] for c in probes.call_args_list if c.args[0][-1] ==
           str(output / "已有输出.mp4")] == ["format=duration"])

    def legacy_probe(path, **kwargs):
        if kwargs["entries"] == vn.App.PROBE_FULL:
            raise subprocess.CalledProcessError(1, "ffprobe")
        return ds.read_probe_metadata(path, **kwargs)
    with patch.object(vn, "read_probe_metadata", side_effect=legacy_probe):
        scan._scan_thread()
    check("旧 ffprobe 精简查询仍得到视频流和独立容器时长",
          {j.path for j in scan.jobs} == set(scanned) and index_info(scan.duration_result[1]) == old_index)

    def cancel_shared_probe(path, **kwargs):
        scan.cancel_flag.set()
        return ds.read_probe_metadata(path, **kwargs)
    with patch.object(vn, "read_probe_metadata", side_effect=cancel_shared_probe):
        scan._scan_thread()
    check("共享详细查询中取消不会发布旧统计或半份转码清单",
          scan.duration_result is None and scan.jobs == [] and scan.scan_key is None)
    scan.cancel_flag.clear()

    def reject_stream_fields(path, **kwargs):
        raise subprocess.CalledProcessError(1, "ffprobe")
    with patch.object(vn, "read_probe_metadata", side_effect=reject_stream_fields):
        scan._scan_thread()
    check("详细和精简流查询都失败时仍按容器独立统计",
          scan.jobs == [] and index_info(scan.duration_result[1]) == old_index)
    custom = ds.calculate_total_video_duration(root, [".webm", ".ts", ".m4v"], ffprobe=FP)
    old_custom = original_result(root, [".webm", ".ts", ".m4v"])
    check("显式后缀覆盖与原脚本一致", custom[0] == old_custom[0] and
          index_info(custom[1]) == index_info(old_custom[1]) and len(custom[1]) == 3)
    empty_folder = root / "empty"
    empty_folder.mkdir()
    check("空目录返回已完成空结果", ds.calculate_total_video_duration(empty_folder, ffprobe=FP)
          == original_result(empty_folder) == (0.0, []))

    print("\n[7] 取消不能返回可被显示的半份统计")
    for name, cancel_at in (("开始前取消", -1), ("扫描后开始前取消", 0),
                            ("完成首文件后取消", 1), ("最后一个完成后取消", 14)):
        event = threading.Event()
        if cancel_at == -1:
            event.set()
        def cancel_progress(done, total):
            if done == cancel_at:
                event.set()
        returned, cancelled = None, False
        try:
            returned = ds.calculate_total_video_duration(root, ffprobe=FP, cancel_event=event,
                                                         progress=cancel_progress)
        except ds.DurationCancelled:
            cancelled = True
        check(name + "明确抛取消且无部分返回值", cancelled and returned is None)

print("\n[8] App扫描实际接入、取消与旧结果失效，不影响转码安全筛选")


class FakeVar:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


class ScanApp(FakeApp):
    _settings_key = vn.App._settings_key
    _invalidate_scan = vn.App._invalidate_scan

    def __init__(self, folder):
        super().__init__([job(999)], result_for([999]))
        self.cfg.update(in_dir=str(folder), tolerance=0.01)
        self.scan_key = self._settings_key()
        self.unreadable = [Path("上一轮坏文件.mp4")]
        self.cancel_flag, self.msgq, self.ffprobe = threading.Event(), queue.Queue(), str(FP)
        self.var_indir = FakeVar(str(folder))
        self.var_w, self.var_h, self.var_tol = FakeVar("1440"), FakeVar("2560"), FakeVar("0.01")
        self.probed, self.cancel_during_probe = [], False

    def _out_dir_from_cfg(self):
        return Path(self.cfg["in_dir"]) / "output"

    def _compute_out_dir(self):
        return Path(self.var_indir.get()) / "output"

    def _probe(self, path, cancel_event=None):
        self.probed.append(path)
        if self.cancel_during_probe:
            self.cancel_flag.set()
        return dict(w=1440, h=2560, fps=24, vindex=0, vcodec="h264", acodecs=["aac"],
                    rotation=0, square=True, interlaced=False, duration=123.0)


with tempfile.TemporaryDirectory(prefix="duration_scan_", dir=WORK_ROOT) as temp:
    folder = Path(temp)
    (folder / "a.mp4").write_bytes(b"mock probe")
    (folder / "b.webm").write_bytes(b"mock probe")
    os.link(folder / "a.mp4", folder / "same.mp4")
    (folder / "output").mkdir()
    (folder / "output" / "existing.mp4").write_bytes(b"mock probe")
    scan = ScanApp(folder)
    expected_result = result_for([630, 300, 630])
    reset_observed = []
    def calculate(folder_arg, **kwargs):
        reset_observed.append(scan.duration_result is None)
        kwargs["progress"](3, 3)
        return expected_result
    with patch.object(vn, "calculate_total_video_duration", side_effect=calculate) as calculate_call:
        vn.App._scan_thread(scan)
    check("扫描先清旧统计再调用原算法模块", reset_observed == [True])
    check("统计传入完整输入目录与内置ffprobe", calculate_call.call_args.args == (folder,) and
          calculate_call.call_args.kwargs["ffprobe"] == str(FP) and
          calculate_call.call_args.kwargs["cancel_event"] is scan.cancel_flag)
    check("完整tuple原样发布未二次汇总", scan.duration_result is expected_result)
    check("转码仍排除输出目录且物理文件去重", len(scan.jobs) == 2 and
          len(scan.probed) == 2 and not any("output" in p.parts for p in scan.probed))
    check("统计没有改变Job视频流秒数", all(item.duration == 123.0 for item in scan.jobs))
    check("成功扫描清除旧坏文件清单", scan.unreadable == [])
    messages = list(scan.msgq.queue)
    check("扫描成功发布完成并解除busy", messages[0] == ("busy", True) and
          messages[-1] == ("busy", False) and ("scan_done", None) in messages)
    vn.App._render_scan(scan)
    check("App显示有效统计3文件而非转码2文件", "共 3 个 · 总时长 26.00 分钟" in
          scan.lbl_duration.options["text"] and "转码清单 2 个" in scan.lbl_total.options["text"])
    previous_logs = list(scan.logs)
    scan.var_indir.value = str(folder / "新输入")
    vn.App._render_scan(scan)
    check("输入变化丢弃旧统计和清单", scan.duration_result is None and scan.jobs == [] and
          scan.scan_key is None and scan.unreadable == [])
    check("异步旧结果不回写到新目录界面", scan.lbl_duration.options["text"] ==
          "时长统计：设置已变，请重新扫描" and scan.logs == previous_logs)

    for name, error in (("统计被取消", ds.DurationCancelled()),
                        ("统计异常", RuntimeError("test scan error"))):
        scan = ScanApp(folder)
        with patch.object(vn, "calculate_total_video_duration", side_effect=error):
            vn.App._scan_thread(scan)
        check(name + "清除旧数且不进入转码probe", scan.duration_result is None and
              scan.jobs == [] and scan.unreadable == [] and scan.scan_key is None and
              scan.probed == [])
        messages = list(scan.msgq.queue)
        check(name + "最终解除busy并通知渲染", messages[-1] == ("busy", False) and
              ("scan_done", None) in messages)
        vn.App._render_scan(scan)
        check(name + "不显示部分或旧统计", scan.lbl_duration.options["text"] ==
              "时长统计：未完成，请重新扫描")

    scan = ScanApp(folder)
    scan.cancel_during_probe = True
    with patch.object(vn, "calculate_total_video_duration", return_value=expected_result):
        vn.App._scan_thread(scan)
    check("统计完成后转码扫描被取消仍不发布半份结果", scan.duration_result is None and
          scan.jobs == [] and scan.unreadable == [] and scan.scan_key is None)


print("\n[9] 探测中途取消会终止子进程、回收管道且不吞取消异常")
event = threading.Event()


class RunningProcess(FakeProcess):
    def __init__(self):
        super().__init__("", None)
        self.killed = self.reaped = False

    def communicate(self, timeout=None):
        if timeout is not None:
            event.set()
            raise subprocess.TimeoutExpired("ffprobe", timeout)
        self.reaped = True
        return "", ""

    def kill(self):
        self.killed, self.returncode = True, -9


process = RunningProcess()
cancelled = False
with patch.object(ds.subprocess, "Popen", return_value=process):
    try:
        ds.get_video_duration_with_ffmpeg("slow.mp4", ffprobe=FP, cancel_event=event)
    except ds.DurationCancelled:
        cancelled = True
check("探测取消异常传播", cancelled)
check("未完成ffprobe被kill并回收", process.killed and process.reaped)
check("取消后stdout和stderr关闭", process.stdout.closed and process.stderr.closed)

print()
if FAIL:
    print(">>> 失败: %d/%d 条断言：%s" % (len(FAIL), ASSERTIONS, FAIL))
    raise SystemExit(1)
print(">>> 通过: %d 条断言，0 条跳过" % ASSERTIONS)
