# -*- coding: utf-8 -*-
"""NVENC 双引擎选择、诊断与兼容 FFmpeg 的独立回归测试。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
WORK_ROOT = Path(os.environ.get("VIDEO_TOOLBOX_TEST_ROOT", Path(__file__).parent / ".work"))
B = WORK_ROOT / "nvenc"
shutil.rmtree(B, ignore_errors=True)
B.mkdir(parents=True)

import nvenc_support as ns
import video_normalizer as vn


FAIL: list[str] = []
ASSERTIONS = 0
SKIPS = 0


def check(name: str, condition: bool, detail="") -> None:
    global ASSERTIONS
    ASSERTIONS += 1
    suffix = ("   " + str(detail)) if detail else ""
    print("  %s  %s%s" % ("PASS" if condition else "FAIL", name, suffix))
    if not condition:
        FAIL.append(name)


def skip(name: str, detail="") -> None:
    global SKIPS
    SKIPS += 1
    suffix = ("   " + str(detail)) if detail else ""
    print("  SKIP  %s%s" % (name, suffix))


def completed(args, rc=0, stdout=b"", stderr=b""):
    return subprocess.CompletedProcess(args=args, returncode=rc, stdout=stdout, stderr=stderr)


def fake_exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ fake test executable")
    return path


def set_env(name: str, value: str | None):
    old = os.environ.get(name)
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value
    return old


def restore_env(name: str, value: str | None) -> None:
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value


print("\n[1] 失败原因分类")
failure_cases = [
    ("unknown_encoder", "Unknown encoder 'h264_nvenc'"),
    (
        "driver_too_old",
        "Driver does not support the required nvenc API version. "
        "Required: 13.1 Found: 13.0\nThe minimum required Nvidia driver for nvenc is 610.00 or newer",
    ),
    ("driver_missing", "Cannot load nvcuda.dll"),
    ("no_capable_device", "No capable devices found"),
    ("codec_unsupported", "Codec not supported"),
    ("resource_busy", "OpenEncodeSessionEx failed: device is busy"),
    ("encoder_options", "InitializeEncoder failed: invalid param"),
    ("timeout", "NVENC probe timed out"),
    ("unknown", "unexpected library failure"),
]
for expected, message in failure_cases:
    result = ns.classify_failure(message)
    check("分类 " + expected, result.code == expected, result)
    check("分类摘要非空 " + expected, bool(result.summary))

old_driver = ns.classify_failure(failure_cases[1][1])
check("旧驱动摘要包含 required/found", "13.1" in old_driver.summary and "13.0" in old_driver.summary,
      old_driver.summary)
check("旧驱动摘要包含最低驱动", "610.00" in old_driver.summary, old_driver.summary)
runtime_failure = ns.classify_nvenc_runtime_failure(
    "[h264_nvenc @ 0001] InitializeEncoder failed: invalid param")
check("识别明确的 NVENC 运行时错误",
      runtime_failure is not None and runtime_failure.code == "encoder_options", runtime_failure)
check("普通 FFmpeg 错误不算 NVENC 运行时错误", not ns.is_nvenc_runtime_failure("moov atom not found"))
check("普通滤镜 invalid argument 不误判成 NVENC 参数错误",
      ns.classify_nvenc_runtime_failure("[Parsed_scale_0] Invalid argument") is None)
runtime_unknown = ns.classify_nvenc_runtime_failure("[hevc_nvenc @ 0002] mysterious hardware failure")
check("带编码器上下文的未知错误归为 encoder_runtime",
      runtime_unknown is not None and runtime_unknown.code == "encoder_runtime", runtime_unknown)
check("没有编码器上下文的 NVENC 字样不误判",
      ns.classify_nvenc_runtime_failure("nvenc mysterious failure") is None)


print("\n[2] 路径发现、元数据和强制模式")
exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
app = B / "discover-app"
modern_path = fake_exe(app / "vendor" / "ffmpeg" / exe_name)
compat_path = fake_exe(app / "vendor" / "ffmpeg" / "compat" / exe_name)
(modern_path.parent / "BUILD_INFO.txt").write_text(
    "role=modern\nnvenc_api=13.1\nminimum_windows_driver=610.0\n", encoding="utf-8")
(compat_path.parent / "BUILD_INFO.txt").write_text(
    "role=compat\nnvenc_api=13.0\nminimum_windows_driver=570.0\n", encoding="utf-8")
system_path = fake_exe(B / "system-bin" / exe_name)

original_which = ns.shutil.which
which_calls: list[tuple[str, str | None]] = []


def fake_which(name, path=None):
    which_calls.append((name, path))
    return str(system_path) if name == "ffmpeg" else None


ns.shutil.which = fake_which
try:
    auto = ns.discover_backends(app, path_env="ONLY-THIS-PATH")
    check("auto 有内置引擎时只取 modern -> compat",
          [item.backend_id for item in auto] == ["modern", "compat"], auto)
    check("路径解析为绝对路径", all(Path(item.path).is_absolute() for item in auto))
    check("modern 读取 BUILD_INFO", auto[0].required_api == "13.1" and auto[0].minimum_driver == "610.0",
          auto[0])
    check("compat 读取 BUILD_INFO", auto[1].required_api == "13.0" and auto[1].minimum_driver == "570.0",
          auto[1])
    check("有内置引擎时不读取任意 PATH 程序", not which_calls, which_calls)

    source_fallback = ns.discover_backends(B / "empty-source-app", path_env="ONLY-THIS-PATH")
    check("源码态无内置引擎时才回退 system",
          [item.backend_id for item in source_fallback] == ["system"], source_fallback)
    check("system 回退把 path_env 交给 which", ("ffmpeg", "ONLY-THIS-PATH") in which_calls,
          which_calls)

    modern_only = ns.discover_backends(app, mode="modern")
    compat_only = ns.discover_backends(app, mode="compat")
    system_only = ns.discover_backends(app, mode="system")
    check("强制 modern", [item.backend_id for item in modern_only] == ["modern"], modern_only)
    check("强制 compat", [item.backend_id for item in compat_only] == ["compat"], compat_only)
    check("强制 system", [item.backend_id for item in system_only] == ["system"], system_only)
    check("非法强制值回退 auto", [item.backend_id for item in ns.discover_backends(app, mode="bad")]
          == ["modern", "compat"])

    old_mode = set_env("VIDEO_TOOLBOX_FFMPEG_MODE", "compat")
    try:
        from_env = ns.discover_backends(app)
    finally:
        restore_env("VIDEO_TOOLBOX_FFMPEG_MODE", old_mode)
    check("环境变量可强制 compat", [item.backend_id for item in from_env] == ["compat"], from_env)
finally:
    ns.shutil.which = original_which

frozen_app = B / "frozen-app"
meipass = B / "onefile-temp"
frozen_modern = fake_exe(meipass / "ffmpeg" / exe_name)
frozen_compat = fake_exe(meipass / "ffmpeg" / "compat" / exe_name)
original_which = ns.shutil.which
frozen_which_calls = []


def frozen_which(name, path=None):
    frozen_which_calls.append((name, path))
    return str(system_path)


ns.shutil.which = frozen_which
try:
    frozen = ns.discover_backends(
        frozen_app, frozen=True, meipass=meipass, mode="auto", path_env="MALICIOUS-PATH")
finally:
    ns.shutil.which = original_which
check("onefile _MEIPASS 发现 modern/compat",
      [item.path for item in frozen] == [str(frozen_modern.resolve()), str(frozen_compat.resolve())], frozen)
check("frozen auto 完全不查询 PATH/system", not frozen_which_calls, frozen_which_calls)

priority_app = B / "onefile-exe-dir"
priority_meipass = B / "onefile-unpack"
embedded_modern = fake_exe(priority_meipass / "ffmpeg" / exe_name)
embedded_compat = fake_exe(priority_meipass / "ffmpeg" / "compat" / exe_name)
external_modern = fake_exe(priority_app / "ffmpeg" / exe_name)
external_compat = fake_exe(priority_app / "ffmpeg" / "compat" / exe_name)
priority = ns.discover_backends(
    priority_app, frozen=True, meipass=priority_meipass, mode="auto")
modern_paths = [item.path for item in priority if item.backend_id == "modern"]
compat_paths = [item.path for item in priority if item.backend_id == "compat"]
check("onefile 内嵌 modern/compat 都优先于 EXE 同目录外部副本",
      modern_paths == [str(embedded_modern.resolve()), str(external_modern.resolve())]
      and compat_paths == [str(embedded_compat.resolve()), str(external_compat.resolve())],
      priority)

old_frozen, old_app_dir = vn.FROZEN, vn.APP_DIR
had_meipass = hasattr(sys, "_MEIPASS")
old_meipass = getattr(sys, "_MEIPASS", None)
vn.FROZEN = True
vn.APP_DIR = priority_app
sys._MEIPASS = str(priority_meipass)
try:
    chosen_tool = vn.find_tool("ffmpeg")
finally:
    vn.FROZEN, vn.APP_DIR = old_frozen, old_app_dir
    if had_meipass:
        sys._MEIPASS = old_meipass
    else:
        delattr(sys, "_MEIPASS")
check("主程序 find_tool 的 onefile 优先级一致",
      chosen_tool == str(embedded_modern), chosen_tool)

missing_app = B / "frozen-missing-exe-dir"
missing_meipass = B / "frozen-missing-unpack"
missing_app.mkdir(parents=True)
missing_meipass.mkdir(parents=True)
old_frozen, old_app_dir = vn.FROZEN, vn.APP_DIR
had_meipass = hasattr(sys, "_MEIPASS")
old_meipass = getattr(sys, "_MEIPASS", None)
original_vn_which = vn.shutil.which
missing_which_calls = []
vn.FROZEN = True
vn.APP_DIR = missing_app
sys._MEIPASS = str(missing_meipass)
vn.shutil.which = lambda name: missing_which_calls.append(name) or str(system_path)
try:
    missing_tool = vn.find_tool("ffmpeg")
finally:
    vn.FROZEN, vn.APP_DIR = old_frozen, old_app_dir
    vn.shutil.which = original_vn_which
    if had_meipass:
        sys._MEIPASS = old_meipass
    else:
        delattr(sys, "_MEIPASS")
check("frozen 内嵌工具缺失时返回 None 且绝不查询 PATH",
      missing_tool is None and not missing_which_calls,
      (missing_tool, missing_which_calls))

dedupe_app = B / "dedupe-app"
duplicate = fake_exe(dedupe_app / "ffmpeg" / exe_name)
deduped = ns.discover_backends(dedupe_app, frozen=True, meipass=dedupe_app, mode="modern")
check("app_dir 与 _MEIPASS 重叠时去重", [item.path for item in deduped] == [str(duplicate.resolve())], deduped)


print("\n[3] 单后端真实参数探针")
backend = ns.Backend("modern", "新版", str(modern_path), "13.1", "610.0")
probe_calls: list[tuple[list[str], int]] = []


def probe_success(args, *, timeout):
    probe_calls.append((args, timeout))
    return completed(args, stderr=b"[h264_nvenc] Loaded Nvenc version 13.0\n")


success = ns.probe_backend(backend, "h264", runner=probe_success, timeout=17)
check("HQ 成功探针结果", success.ok and success.args_profile == "hq"
      and success.failure is None and success.hq_failure is None
      and success.driver_api == "13.0", success)
check("探针传递 timeout", probe_calls[0][1] == 17, probe_calls[0][1])
command = probe_calls[0][0]
for option in ("h264_nvenc", "-preset", "p6", "-rc-lookahead", "20", "-spatial-aq", "-aq-strength"):
    check("探针包含生产参数 " + option, option in command, command)


def args_profile(args: list[str]) -> str:
    return "safe" if args[args.index("-bf") + 1] == "0" else "hq"


safe_calls: list[list[str]] = []


def hq_rejected_safe_ok(args, *, timeout):
    safe_calls.append(args)
    if args_profile(args) == "hq":
        return completed(args, rc=1, stderr=b"InitializeEncoder failed: invalid param")
    return completed(args, stderr=b"Loaded Nvenc version 13.0")


safe_success = ns.probe_backend(backend, "h265", runner=hq_rejected_safe_ok)
check("HQ 参数不兼容后同后端 safe 成功", safe_success.ok
      and safe_success.args_profile == "safe" and safe_success.driver_api == "13.0", safe_success)
check("safe 成功保留 HQ 失败原因",
      safe_success.hq_failure is not None and safe_success.hq_failure.code == "encoder_options",
      safe_success)
check("HQ -> safe 正好调用两次", [args_profile(item) for item in safe_calls] == ["hq", "safe"],
      safe_calls)
safe_command = safe_calls[1]
check("safe 使用 p4 且关闭 B 帧", safe_command[safe_command.index("-preset") + 1] == "p4"
      and safe_command[safe_command.index("-bf") + 1] == "0", safe_command)
check("safe 去掉 tune/lookahead/AQ",
      all(option not in safe_command for option in
          ("-tune", "-rc-lookahead", "-spatial-aq", "-aq-strength")), safe_command)

legacy_option_errors = [
    ("缺少所需特性", "Provided device doesn't support required NVENC features"),
    ("不支持 lookahead 等级", "Lookahead level not supported"),
    ("不支持多参考帧", "Multiple reference frames are not supported by the device"),
    ("不支持单向 B 帧", "Unidirectional B-Frames not supported by the device"),
    ("不支持 B 帧", "B-Frames not supported by the device"),
]
for label, legacy_error in legacy_option_errors:
    legacy_calls = []

    def legacy_hq_rejected(args, *, timeout, _error=legacy_error):
        legacy_calls.append(args)
        if args_profile(args) == "hq":
            return completed(args, rc=1, stderr=_error.encode())
        return completed(args, stderr=b"Loaded Nvenc version 13.0")

    legacy_result = ns.probe_backend(backend, "h265", runner=legacy_hq_rejected)
    check("老卡报错%s会触发 HQ -> safe" % label,
          legacy_result.ok and legacy_result.args_profile == "safe"
          and legacy_result.hq_failure is not None
          and legacy_result.hq_failure.code == "encoder_options"
          and [args_profile(item) for item in legacy_calls] == ["hq", "safe"],
          (legacy_result, legacy_calls))

safe_fail_calls: list[list[str]] = []


def hq_and_safe_fail(args, *, timeout):
    safe_fail_calls.append(args)
    if args_profile(args) == "hq":
        return completed(args, rc=1, stderr=b"InitializeEncoder failed: invalid param")
    return completed(args, rc=1, stderr=b"No capable devices found")


safe_failed = ns.probe_backend(backend, "h264", runner=hq_and_safe_fail)
check("safe 也失败时返回 safe 的最终原因",
      not safe_failed.ok and safe_failed.args_profile == "safe"
      and safe_failed.failure.code == "no_capable_device", safe_failed)
check("safe 失败仍保留 HQ 参数错误",
      safe_failed.hq_failure is not None and safe_failed.hq_failure.code == "encoder_options",
      safe_failed)


old_probe_calls = []


def probe_old(args, *, timeout):
    old_probe_calls.append(args)
    return completed(args, rc=1, stderr=(
        b"Driver does not support the required nvenc API version. Required: 13.1 Found: 13.0"))


failed_probe = ns.probe_backend(backend, "h265", runner=probe_old)
check("非零退出按 stderr 分类", not failed_probe.ok and failed_probe.failure.code == "driver_too_old",
      failed_probe)
check("非参数类失败不尝试 safe", len(old_probe_calls) == 1
      and failed_probe.args_profile == "hq" and failed_probe.hq_failure is None, old_probe_calls)


def probe_timeout(args, *, timeout):
    raise subprocess.TimeoutExpired(args, timeout)


timed_out = ns.probe_backend(backend, "h264", runner=probe_timeout, timeout=3)
check("TimeoutExpired 分类", not timed_out.ok and timed_out.failure.code == "timeout", timed_out)


def probe_launch_error(args, *, timeout):
    raise OSError("blocked executable")


launch_error = ns.probe_backend(backend, "h264", runner=probe_launch_error)
check("启动异常分类", not launch_error.ok and launch_error.failure.code == "launch_error", launch_error)
try:
    ns.probe_backend(backend, "av1", runner=probe_success)
except ValueError:
    bad_codec_raised = True
else:
    bad_codec_raised = False
check("未知 codec key 拒绝", bad_codec_raised)

version = ns.ffmpeg_version(backend, runner=lambda args, timeout: completed(
    args, stdout=b"ffmpeg version 7.1.1-essentials_build-www.gyan.dev\n"))
check("读取 FFmpeg 首行版本", version == "ffmpeg version 7.1.1-essentials_build-www.gyan.dev", version)
bad_version = ns.ffmpeg_version(backend, runner=lambda args, timeout: (_ for _ in ()).throw(OSError("no")))
check("版本命令异常可读", bad_version.startswith("无法启动："), bad_version)


print("\n[4] modern -> compat 选择和短路")
modern = ns.Backend("modern", "新版", "MODERN")
compat = ns.Backend("compat", "兼容", "COMPAT")


def encoder_from(args: list[str]) -> str:
    return "h265" if "hevc_nvenc" in args else "h264"


def loaded(args):
    return completed(args, stderr=b"Loaded Nvenc version 13.0")


calls: list[tuple[str, str]] = []


def all_modern_ok(args, *, timeout):
    calls.append((args[0], encoder_from(args)))
    return loaded(args)


det = ns.detect_nvenc([modern, compat], runner=all_modern_ok)
check("modern 成功时两种 codec 都选 modern",
      {key: value.backend.backend_id for key, value in det.selected.items()}
      == {"h264": "modern", "h265": "modern"}, det.selected)
check("modern 成功后不调用 compat", calls == [("MODERN", "h264"), ("MODERN", "h265")], calls)
check("modern 成功 attempts 各一条", all(len(det.attempts[key]) == 1 for key in ("h264", "h265")))
check("modern HQ 成功记录参数档", all(item.args_profile == "hq" for item in det.selected.values()))

calls.clear()


def modern_safe_ok(args, *, timeout):
    codec = encoder_from(args)
    calls.append((args[0], codec + ":" + args_profile(args)))
    if args[0] != "MODERN":
        return completed(args, rc=1, stderr=b"compat should not be called")
    if args_profile(args) == "hq":
        return completed(args, rc=1, stderr=b"InitializeEncoder failed: invalid param")
    return loaded(args)


det = ns.detect_nvenc([modern, compat], runner=modern_safe_ok)
check("modern safe 成功仍选择 modern",
      all(item.backend.backend_id == "modern" and item.args_profile == "safe"
          for item in det.selected.values()), det.selected)
check("modern safe 成功后不调用 compat",
      calls == [("MODERN", "h264:hq"), ("MODERN", "h264:safe"),
                ("MODERN", "h265:hq"), ("MODERN", "h265:safe")], calls)

calls.clear()


def compat_fallback(args, *, timeout):
    codec = encoder_from(args)
    calls.append((args[0], codec))
    if args[0] == "MODERN":
        return completed(args, rc=1, stderr=(
            b"Driver does not support the required nvenc API version. Required: 13.1 Found: 13.0"))
    return loaded(args)


det = ns.detect_nvenc([modern, compat], runner=compat_fallback)
check("modern 旧驱动时两种 codec 都回退 compat",
      {key: value.backend.backend_id for key, value in det.selected.items()}
      == {"h264": "compat", "h265": "compat"}, det.selected)
check("回退顺序逐 codec 为 modern -> compat",
      calls == [("MODERN", "h264"), ("COMPAT", "h264"),
                ("MODERN", "h265"), ("COMPAT", "h265")], calls)
check("回退 attempts 保留失败与成功", all(len(det.attempts[key]) == 2 for key in ("h264", "h265")))

calls.clear()


def both_fail(args, *, timeout):
    calls.append((args[0], encoder_from(args)))
    if args[0] == "MODERN":
        return completed(args, rc=1, stderr=(
            b"Driver does not support the required nvenc API version. Required: 13.1 Found: 13.0"))
    return completed(args, rc=1, stderr=b"No capable devices found")


det = ns.detect_nvenc([modern, compat], runner=both_fail)
check("两者失败时不选择后端", det.selected == {}, det.selected)
check("两者失败仍保留四次诊断", sum(map(len, det.attempts.values())) == 4, det.attempts)
check("兼容引擎深层失败比新版 API 门槛更有用",
      all(ns.best_failure(det, codec).code == "no_capable_device"
          for codec in ("h264", "h265")))

calls.clear()


def driver_missing(args, *, timeout):
    calls.append((args[0], encoder_from(args)))
    return completed(args, rc=1, stderr=b"Cannot load nvcuda.dll")


det = ns.detect_nvenc([modern, compat], runner=driver_missing)
check("modern 驱动接口失败后仍尝试 compat",
      calls == [("MODERN", "h264"), ("COMPAT", "h264"),
                ("MODERN", "h265"), ("COMPAT", "h265")], calls)
check("驱动缺失两种 codec 都未选择", det.selected == {}, det.selected)

calls.clear()


def split_support(args, *, timeout):
    codec = encoder_from(args)
    calls.append((args[0], codec))
    if args[0] == "MODERN" and codec == "h265":
        return completed(args, rc=1, stderr=b"Codec not supported")
    return loaded(args)


det = ns.detect_nvenc([modern, compat], runner=split_support)
check("H.264/H.265 可独立选择不同后端",
      det.selected["h264"].backend.backend_id == "modern"
      and det.selected["h265"].backend.backend_id == "compat", det.selected)
check("分 codec 选择没有多余调用",
      calls == [("MODERN", "h264"), ("MODERN", "h265"), ("COMPAT", "h265")], calls)


print("\n[5] 正式编码运行时回退与熔断")


class RuntimeHarness:
    """只提供 App 运行时回退 helper 所需的最小状态。"""

    def __init__(self, results, backend_id="modern"):
        label = "兼容引擎" if backend_id == "compat" else "新版引擎"
        gpu = ns.Backend(backend_id, label, "GPU")
        self.nvenc_backend = {"h264": gpu, "h265": gpu}
        self.nvenc_profile = {"h264": "hq", "h265": "hq"}
        self.nvenc_ok = {"h264": True, "h265": True}
        self.ffmpeg = "CPU"
        self.cancel_flag = threading.Event()
        self.results = list(results)
        self.calls = []
        self.logs = []
        self.published = 0

    def _run_killable(self, args, watch=None):
        self.calls.append((list(args), watch))
        return self.results.pop(0)

    def log(self, message):
        self.logs.append(message)

    def _publish_nvenc_state(self):
        self.published += 1


def runtime_args(executable, hardware, profile):
    return [executable, "gpu" if hardware else "cpu", profile]


runtime_tmp = B / "runtime-output.mp4"
hq_safe = RuntimeHarness([
    (1, b"[h264_nvenc @ 0001] InitializeEncoder failed: invalid param"),
    (0, b""),
])
rc, err = vn.App._run_encode_with_nvenc_fallback(
    hq_safe, "h264", True, runtime_tmp, runtime_args)
check("正式编码 HQ 参数错后 safe 成功", (rc, err) == (0, b""), (rc, err))
check("正式编码按 GPU HQ -> GPU safe 重试",
      [item[0] for item in hq_safe.calls] ==
      [["GPU", "gpu", "hq"], ["GPU", "gpu", "safe"]], hq_safe.calls)
check("safe 成功后缓存该 codec 参数档", hq_safe.nvenc_profile["h264"] == "safe")
check("safe 成功不熔断该 codec 的 GPU",
      hq_safe.nvenc_ok["h264"] and hq_safe.nvenc_backend["h264"] is not None)
check("safe 成功日志说明后续继续使用显卡",
      any("兼容参数档可用" in line and "继续使用显卡" in line for line in hq_safe.logs),
      hq_safe.logs)

busy = RuntimeHarness([
    (1, b"[h264_nvenc @ 0001] OpenEncodeSessionEx failed: device is busy"),
    (0, b""),
])
rc, err = vn.App._run_encode_with_nvenc_fallback(
    busy, "h264", True, runtime_tmp, runtime_args)
check("显卡资源忙时当前文件 CPU 重试成功", (rc, err) == (0, b""), (rc, err))
check("资源忙按 GPU -> CPU 重试",
      [item[0] for item in busy.calls] ==
      [["GPU", "gpu", "hq"], ["CPU", "cpu", "cpu"]], busy.calls)
check("资源忙后熔断该 codec 并刷新顶部状态",
      busy.nvenc_ok["h264"] is False and busy.published == 1, busy.published)
check("资源忙后清空该 codec 的 NVENC 后端", busy.nvenc_backend["h264"] is None)
check("资源忙日志明确当前及后续都改 CPU",
      any("当前文件自动改用 CPU" in line and "后续同格式也改用 CPU" in line
          for line in busy.logs), busy.logs)

mux_error = b"[mp4 @ 0001] Could not write header: Invalid argument"
mux = RuntimeHarness([(1, mux_error)])
rc, err = vn.App._run_encode_with_nvenc_fallback(
    mux, "h264", True, runtime_tmp, runtime_args)
check("封装 Invalid argument 原样返回、不假装 CPU 可修复",
      (rc, err) == (1, mux_error), (rc, err))
check("封装错误不重试且不熔断 GPU",
      [item[0] for item in mux.calls] == [["GPU", "gpu", "hq"]]
      and mux.nvenc_ok["h264"] and mux.nvenc_backend["h264"] is not None,
      (mux.calls, mux.nvenc_ok, mux.nvenc_backend))

compat_mux = RuntimeHarness([(1, mux_error), (0, b"")], backend_id="compat")
rc, err = vn.App._run_encode_with_nvenc_fallback(
    compat_mux, "h264", True, runtime_tmp, runtime_args)
check("compat 的非 NVENC 素材错误用 modern CPU 重试当前文件",
      (rc, err) == (0, b"") and [item[0] for item in compat_mux.calls] ==
      [["GPU", "gpu", "hq"], ["CPU", "cpu", "cpu"]],
      ((rc, err), compat_mux.calls))
check("compat 素材错误不熔断 codec",
      compat_mux.nvenc_ok["h264"] and compat_mux.nvenc_backend["h264"] is not None
      and compat_mux.published == 0
      and any("解码/滤镜/封装" in line and "CPU 重试" in line for line in compat_mux.logs),
      (compat_mux.logs, compat_mux.nvenc_ok, compat_mux.published))

compat_safe_mux = RuntimeHarness([
    (1, b"[h264_nvenc @ 0001] InitializeEncoder failed: invalid param"),
    (1, mux_error),
    (0, b""),
], backend_id="compat")
rc, err = vn.App._run_encode_with_nvenc_fallback(
    compat_safe_mux, "h264", True, runtime_tmp, runtime_args)
check("compat HQ -> safe 后的非 NVENC 错误仍只用 CPU 重试当前文件",
      (rc, err) == (0, b"") and [item[0] for item in compat_safe_mux.calls] ==
      [["GPU", "gpu", "hq"], ["GPU", "gpu", "safe"], ["CPU", "cpu", "cpu"]],
      ((rc, err), compat_safe_mux.calls))
check("compat safe 未编码成功时保持 HQ 且不熔断 codec",
      compat_safe_mux.nvenc_profile["h264"] == "hq"
      and compat_safe_mux.nvenc_ok["h264"]
      and compat_safe_mux.nvenc_backend["h264"] is not None
      and compat_safe_mux.published == 0
      and any("安全档无法处理本素材" in line for line in compat_safe_mux.logs),
      (compat_safe_mux.logs, compat_safe_mux.nvenc_profile,
       compat_safe_mux.nvenc_ok, compat_safe_mux.published))

for terminal_error in (b"cancelled", b"stalled"):
    safe_terminal = RuntimeHarness([
        (1, b"[h264_nvenc @ 0001] InitializeEncoder failed: invalid param"),
        (1, terminal_error),
    ], backend_id="compat")
    rc, err = vn.App._run_encode_with_nvenc_fallback(
        safe_terminal, "h264", True, runtime_tmp, runtime_args)
    check("safe 阶段 %s 不缓存参数档也不 CPU 重试" % terminal_error.decode(),
          (rc, err) == (1, terminal_error)
          and safe_terminal.nvenc_profile["h264"] == "hq"
          and [item[0] for item in safe_terminal.calls] ==
          [["GPU", "gpu", "hq"], ["GPU", "gpu", "safe"]]
          and safe_terminal.nvenc_ok["h264"]
          and safe_terminal.published == 0,
          ((rc, err), safe_terminal.nvenc_profile, safe_terminal.calls,
           safe_terminal.nvenc_ok, safe_terminal.published))


print("\n[6] nvidia-smi 路径和输出解析")
smi_root = B / "smi-windows"
smi_path = fake_exe(smi_root / "System32" / "nvidia-smi.exe")
extra_smi = fake_exe(B / "program-files" / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe")
original_which = ns.shutil.which
old_windir = set_env("WINDIR", str(smi_root))
old_program_files = set_env("ProgramFiles", str(B / "program-files"))
ns.shutil.which = lambda name, path=None: str(smi_path) if name == "nvidia-smi" else None
try:
    paths = ns.nvidia_smi_paths()
    check("nvidia-smi PATH/System32 去重且保留 NVSMI 兜底",
          paths == [str(smi_path), str(extra_smi)], paths)

    smi_calls = []

    def smi_ok(args, *, timeout):
        smi_calls.append((args, timeout))
        return completed(args, stdout=(
            "NVIDIA GeForce RTX 5070 Ti, 610.88\r\n"
            "NVIDIA RTX, Special Edition, 580.95\r\n").encode())

    gpus, error = ns.query_nvidia_gpus(runner=smi_ok)
    check("nvidia-smi 解析多卡", [(item.name, item.driver) for item in gpus]
          == [("NVIDIA GeForce RTX 5070 Ti", "610.88"),
              ("NVIDIA RTX, Special Edition", "580.95")], gpus)
    check("nvidia-smi 成功无错误文本", error == "", error)
    check("nvidia-smi 使用精确查询参数",
          smi_calls[0][0][1:] == ["--query-gpu=name,driver_version", "--format=csv,noheader"],
          smi_calls)

    gpus, error = ns.query_nvidia_gpus(runner=lambda args, timeout: completed(
        args, rc=1, stderr="权限不足".encode("utf-8")))
    check("nvidia-smi 非零退出", not gpus and "权限不足" in error, error)

    gpus, error = ns.query_nvidia_gpus(runner=lambda args, timeout: completed(
        args, stdout=b"malformed line\n"))
    check("nvidia-smi 空/畸形输出", not gpus and "没有返回显卡信息" in error, error)

    gpus, error = ns.query_nvidia_gpus(
        runner=lambda args, timeout: (_ for _ in ()).throw(OSError("blocked")))
    check("nvidia-smi 启动异常", not gpus and "blocked" in error, error)
finally:
    ns.shutil.which = original_which
    restore_env("WINDIR", old_windir)
    restore_env("ProgramFiles", old_program_files)

original_which = ns.shutil.which
old_windir = set_env("WINDIR", None)
old_program_files = set_env("ProgramFiles", None)
ns.shutil.which = lambda name, path=None: None
try:
    gpus, error = ns.query_nvidia_gpus()
    check("找不到 nvidia-smi 时给出软提示", not gpus and "找不到 nvidia-smi" in error, error)
finally:
    ns.shutil.which = original_which
    restore_env("WINDIR", old_windir)
    restore_env("ProgramFiles", old_program_files)


print("\n[7] 工程内 compat FFmpeg 一帧实测（无可用 NVIDIA 时跳过）")
real_compat_path = PROJECT_ROOT / "vendor" / "ffmpeg" / "compat" / exe_name
real_info = real_compat_path.parent / "BUILD_INFO.txt"
check("内置 compat FFmpeg 存在", real_compat_path.is_file(), real_compat_path)
check("内置 compat BUILD_INFO 存在", real_info.is_file(), real_info)
if real_compat_path.is_file():
    meta = ns._read_build_info(real_compat_path.parent)
    check("内置 compat 固定 NVENC API 13.0", meta.get("nvenc_api") == "13.0", meta)
    check("内置 compat 最低驱动为 570.0", meta.get("minimum_windows_driver") == "570.0", meta)
    real_backend = ns.Backend(
        "compat", "兼容内置引擎", str(real_compat_path),
        meta.get("nvenc_api", ""), meta.get("minimum_windows_driver", ""))
    real_version = ns.ffmpeg_version(real_backend)
    check("内置 compat 版本为 7.1.1", "7.1.1-essentials_build" in real_version, real_version)
    environmental = {
        "driver_too_old", "driver_missing", "no_capable_device", "codec_unsupported",
        "resource_busy", "encoder_options",
    }
    for codec in ("h264", "h265"):
        result = ns.probe_backend(real_backend, codec, timeout=20)
        accepted = result.ok or (result.failure and result.failure.code in environmental)
        check("compat %s 探针成功或给出明确环境分类" % codec, accepted, result)
        if result.ok:
            check("compat %s 返回驱动 API 与参数档" % codec,
                  bool(result.driver_api) and result.args_profile in {"hq", "safe"}, result)
        else:
            check("compat %s 跳过原因属于环境能力" % codec,
                  bool(result.failure and result.failure.code in environmental), result)
            skip("compat %s 实际编码" % codec, result.failure.summary if result.failure else result)
else:
    for codec in ("h264", "h265"):
        check("compat %s 因二进制缺失无法测试" % codec, False, real_compat_path)


print()
if FAIL:
    print(">>> 失败: %d/%d 条断言，%d 条跳过：%s" %
          (len(FAIL), ASSERTIONS, SKIPS, FAIL))
    raise SystemExit(1)
print(">>> 通过: %d 条断言，%d 条跳过" % (ASSERTIONS, SKIPS))
