# -*- coding: utf-8 -*-
"""NVENC backend discovery, real encode probes, and human-readable diagnostics.

The main FFmpeg remains responsible for probing, remuxing, and CPU encoding.
A compatibility FFmpeg may run a complete NVENC transcode command; if that
older pipeline cannot process a particular input, the application retries the
same file with the modern FFmpeg CPU path.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable


CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ENCODERS = {"h264": "h264_nvenc", "h265": "hevc_nvenc"}
PROBE_TIMEOUT = 12


@dataclass(frozen=True)
class Backend:
    backend_id: str
    label: str
    path: str
    required_api: str = ""
    minimum_driver: str = ""


@dataclass(frozen=True)
class Failure:
    code: str
    summary: str
    detail: str


@dataclass(frozen=True)
class ProbeResult:
    backend: Backend
    codec: str
    ok: bool
    args_profile: str = ""
    driver_api: str = ""
    failure: Failure | None = None
    hq_failure: Failure | None = None


@dataclass
class Detection:
    selected: dict[str, ProbeResult]
    attempts: dict[str, list[ProbeResult]]


@dataclass(frozen=True)
class GpuInfo:
    name: str
    driver: str


Runner = Callable[..., subprocess.CompletedProcess]


def _run(args: list[str], *, timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW,
        timeout=timeout,
        check=False,
    )


def _read_build_info(directory: Path) -> dict[str, str]:
    info: dict[str, str] = {}
    path = directory / "BUILD_INFO.txt"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return info
    for line in lines:
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, value = line.split("=", 1)
        info[key.strip().lower()] = value.strip()
    return info


def _candidate_dirs(app_dir: Path, frozen: bool, meipass: Path | None):
    """Yield deterministic bundled layouts for source, onedir, and onefile."""
    modern = [app_dir / "vendor" / "ffmpeg", app_dir / "ffmpeg"]
    compat = [
        app_dir / "vendor" / "ffmpeg" / "compat",
        app_dir / "ffmpeg" / "compat",
    ]
    if frozen and meipass:
        # onefile 的已审核内嵌文件优先；onedir 的这些路径不存在，会自然落到
        # app_dir/ffmpeg，也就不改变文件夹版布局。
        modern.insert(0, meipass / "ffmpeg")
        compat.insert(0, meipass / "ffmpeg" / "compat")
    return (("modern", "新版内置引擎", modern), ("compat", "兼容内置引擎", compat))


def discover_backends(
    app_dir: str | Path,
    *,
    frozen: bool = False,
    meipass: str | Path | None = None,
    path_env: str | None = None,
    mode: str | None = None,
) -> list[Backend]:
    """Find NVENC-capable FFmpeg candidates without relying on PATH ordering.

    ``VIDEO_TOOLBOX_FFMPEG_MODE`` is a development/test override.  Normal users
    stay on ``auto`` and receive bundled modern -> bundled compatibility.
    Source runs without either bundled engine may use PATH; packaged runs only
    use PATH when a developer explicitly forces ``system``.
    """
    app = Path(app_dir).resolve()
    mei = Path(meipass).resolve() if meipass else None
    forced = (mode or os.environ.get("VIDEO_TOOLBOX_FFMPEG_MODE", "auto")).strip().lower()
    if forced not in {"auto", "modern", "compat", "system"}:
        forced = "auto"

    found: list[Backend] = []
    seen: set[str] = set()

    def add(backend_id: str, label: str, path: Path) -> None:
        if not path.is_file():
            return
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path.absolute()
        key = os.path.normcase(str(resolved))
        if key in seen:
            return
        seen.add(key)
        meta = _read_build_info(resolved.parent)
        found.append(
            Backend(
                backend_id=backend_id,
                label=label,
                path=str(resolved),
                required_api=meta.get("nvenc_api", ""),
                minimum_driver=meta.get("minimum_windows_driver", ""),
            )
        )

    for backend_id, label, directories in _candidate_dirs(app, frozen, mei):
        if forced not in {"auto", backend_id}:
            continue
        for directory in directories:
            add(backend_id, label, directory / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg"))

    # 发布版不自动执行 PATH 中任意同名程序；源码态也只有完全没有内置
    # 引擎时才把系统 FFmpeg 当兜底。开发者仍可显式强制 system。
    use_system = forced == "system" or (forced == "auto" and not frozen and not found)
    if use_system:
        system = shutil.which("ffmpeg", path=path_env)
        if system:
            add("system", "系统 FFmpeg", Path(system))
    return found


def ffmpeg_version(backend: Backend, *, runner: Runner | None = None) -> str:
    runner = runner or _run
    try:
        result = runner([backend.path, "-version"], timeout=5)
        text = (result.stdout or b"").decode("utf-8", "replace").splitlines()
        return text[0].strip() if text else "版本未知"
    except Exception as exc:
        return f"无法启动：{exc}"


def _last_lines(text: str, count: int = 5) -> str:
    lines = [line.strip() for line in text.replace("\r", "").split("\n") if line.strip()]
    return " | ".join(lines[-count:])


def classify_failure(stderr: bytes | str) -> Failure:
    text = stderr.decode("utf-8", "replace") if isinstance(stderr, bytes) else str(stderr)
    low = text.lower()
    detail = _last_lines(text)

    if "unknown encoder" in low or "encoder not found" in low:
        return Failure("unknown_encoder", "这份 FFmpeg 没有编入 NVENC 编码器", detail)

    if ("driver does not support the required nvenc api" in low
            or "minimum required nvidia driver" in low
            or ("required:" in low and "found:" in low and "nvenc" in low)):
        required = re.search(r"required:\s*([0-9.]+)", text, re.I)
        found = re.search(r"found:\s*([0-9.]+)", text, re.I)
        minimum = re.search(r"minimum required nvidia driver[^0-9]*([0-9.]+)", text, re.I)
        bits = []
        if required and found:
            bits.append(f"NVENC API 需要 {required.group(1)}，当前驱动只提供 {found.group(1)}")
        if minimum:
            bits.append(f"最低驱动 {minimum.group(1)}")
        extra = "；".join(bits)
        return Failure("driver_too_old", "NVIDIA 驱动太旧" + (f"（{extra}）" if extra else ""), detail)

    if any(token in low for token in (
        "cannot load nvcuda.dll", "cannot load nvencodeapi64.dll",
        "failed to load nvencodeapi64.dll", "failed to load nvencodeapi.dll",
    )):
        return Failure("driver_missing", "NVIDIA 驱动未安装完整，或驱动接口无法加载", detail)

    if any(token in low for token in (
        "no capable devices found", "does not support nvenc", "unsupported device",
        "no nvenc capable devices found", "no cuda capable device",
    )):
        return Failure("no_capable_device", "当前显卡/驱动没有提供可用的 NVENC", detail)

    if any(token in low for token in (
        "codec not supported", "unsupported codec", "encoding not supported",
    )):
        return Failure("codec_unsupported", "这块显卡不支持所选 NVENC 编码格式", detail)

    if any(token in low for token in (
        "too many concurrent sessions", "out of memory", "resource unavailable",
        "openencodesessionex failed", "device is busy",
    )):
        return Failure("resource_busy", "NVENC 正被占用或已达到并发/显存上限", detail)

    if any(token in low for token in (
        "invalid param", "invalid argument", "not supported with the current encoding settings",
        "initializeencoder failed", "invalid level", "lookahead not supported",
        "b frames as references are not supported", "spatial aq not supported",
        "temporal aq not supported", "provided device doesn't support required nvenc features",
        "lookahead level not supported", "multiple reference frames are not supported by the device",
        "unidirectional b-frames not supported by the device",
        "b-frames not supported by the device",
    )):
        return Failure("encoder_options", "显卡不支持当前这组 NVENC 参数", detail)

    if "timed out" in low or "timeout" in low:
        return Failure("timeout", "NVENC 试编码超时", detail)

    return Failure("unknown", "NVENC 试编码失败，原因未识别", detail)


def _probe_command(backend: Backend, codec: str, args_profile: str) -> list[str]:
    encoder = ENCODERS[codec]
    bitrate = "2000k"
    args = [
        backend.path, "-hide_banner", "-loglevel", "verbose",
        "-f", "lavfi", "-i", "color=c=black:s=256x256:r=24:d=0.1",
        "-c:v", encoder,
    ]
    if args_profile == "hq":
        args += ["-preset", "p6", "-tune", "hq", "-rc", "vbr",
        "-cq", "19", "-b:v", bitrate, "-maxrate", "3000k", "-bufsize", "4000k",
                 "-bf", "3", "-rc-lookahead", "20", "-spatial-aq", "1",
                 "-aq-strength", "8"]
    else:
        # 兼容档只保留所有 NVENC 代际都较稳定的基础能力。尤其是 Pascal
        # 等卡能编码 HEVC Main，但不支持 HEVC B 帧；不能因此判成无 NVENC。
        args += ["-preset", "p4", "-rc", "vbr", "-cq", "19",
                 "-b:v", bitrate, "-maxrate", "3000k", "-bufsize", "4000k",
                 "-bf", "0"]
    args += ["-profile:v", "main"] if codec == "h265" else ["-profile:v", "high"]
    args += ["-frames:v", "1", "-f", "null", "-"]
    return args


def _probe_once(
    backend: Backend,
    codec: str,
    args_profile: str,
    *,
    runner: Runner,
    timeout: int,
) -> ProbeResult:
    try:
        result = runner(_probe_command(backend, codec, args_profile), timeout=timeout)
    except subprocess.TimeoutExpired:
        failure = Failure("timeout", f"NVENC 试编码超过 {timeout} 秒", "")
        return ProbeResult(backend, codec, False, args_profile=args_profile, failure=failure)
    except Exception as exc:
        failure = Failure("launch_error", f"FFmpeg 无法启动：{exc}", str(exc))
        return ProbeResult(backend, codec, False, args_profile=args_profile, failure=failure)

    stderr = result.stderr or b""
    if result.returncode == 0:
        text = stderr.decode("utf-8", "replace")
        match = re.search(r"Loaded Nvenc version\s+([0-9.]+)", text, re.I)
        return ProbeResult(
            backend, codec, True, args_profile=args_profile,
            driver_api=match.group(1) if match else "",
        )
    return ProbeResult(
        backend, codec, False, args_profile=args_profile,
        failure=classify_failure(stderr),
    )


def probe_backend(
    backend: Backend,
    codec: str,
    *,
    runner: Runner | None = None,
    timeout: int = PROBE_TIMEOUT,
) -> ProbeResult:
    if codec not in ENCODERS:
        raise ValueError(f"unsupported codec key: {codec}")
    runner = runner or _run
    hq = _probe_once(backend, codec, "hq", runner=runner, timeout=timeout)
    if hq.ok or not hq.failure or hq.failure.code != "encoder_options":
        return hq
    safe = _probe_once(backend, codec, "safe", runner=runner, timeout=timeout)
    return ProbeResult(
        safe.backend,
        safe.codec,
        safe.ok,
        args_profile=safe.args_profile,
        driver_api=safe.driver_api,
        failure=safe.failure,
        hq_failure=hq.failure,
    )


def detect_nvenc(
    backends: Iterable[Backend],
    *,
    runner: Runner | None = None,
    timeout: int = PROBE_TIMEOUT,
) -> Detection:
    candidates = list(backends)
    selected: dict[str, ProbeResult] = {}
    attempts: dict[str, list[ProbeResult]] = {"h264": [], "h265": []}
    for codec in ("h264", "h265"):
        for backend in candidates:
            result = probe_backend(backend, codec, runner=runner, timeout=timeout)
            attempts[codec].append(result)
            if result.ok:
                selected[codec] = result
                break
    return Detection(selected=selected, attempts=attempts)


def classify_nvenc_runtime_failure(stderr: bytes | str) -> Failure | None:
    """只认明确来自 NVENC 初始化/会话的行，避免误伤滤镜和封装错误。"""
    text = stderr.decode("utf-8", "replace") if isinstance(stderr, bytes) else str(stderr)
    direct = (
        "driver does not support the required nvenc api",
        "minimum required nvidia driver",
        "cannot load nvcuda.dll",
        "cannot load nvencodeapi64.dll",
        "failed to load nvencodeapi64.dll",
        "no capable devices found",
        "no nvenc capable devices found",
        "openencodesessionex",
        "initializeencoder",
        "unknown encoder 'h264_nvenc'",
        "unknown encoder 'hevc_nvenc'",
    )
    lines = []
    for line in text.replace("\r", "").split("\n"):
        low = line.lower()
        if any(token in low for token in direct) or "_nvenc @" in low:
            lines.append(line)
    if not lines:
        return None
    focused = "\n".join(lines)
    failure = classify_failure(focused)
    if failure.code == "unknown":
        return Failure("encoder_runtime", "NVENC 编码器初始化失败", _last_lines(focused))
    return failure


def is_nvenc_runtime_failure(stderr: bytes | str) -> bool:
    return classify_nvenc_runtime_failure(stderr) is not None


def nvidia_smi_paths() -> list[str]:
    values: list[Path] = []
    windir = os.environ.get("WINDIR")
    if windir:
        values.append(Path(windir) / "System32" / "nvidia-smi.exe")
    program_files = os.environ.get("ProgramFiles")
    if program_files:
        values.append(Path(program_files) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe")
    found = shutil.which("nvidia-smi")
    if found:
        values.append(Path(found))
    out: list[str] = []
    seen: set[str] = set()
    for path in values:
        key = os.path.normcase(str(path))
        if key not in seen and path.is_file():
            seen.add(key)
            out.append(str(path))
    return out


def query_nvidia_gpus(*, runner: Runner | None = None) -> tuple[list[GpuInfo], str]:
    runner = runner or _run
    paths = nvidia_smi_paths()
    if not paths:
        return [], "找不到 nvidia-smi（仍以实际试编码结果为准）"
    errors = []
    for path in paths:
        try:
            result = runner(
                [path, "--query-gpu=name,driver_version", "--format=csv,noheader"],
                timeout=5,
            )
        except Exception as exc:
            errors.append(str(exc))
            continue
        if result.returncode != 0:
            detail = _last_lines((result.stderr or b"").decode("utf-8", "replace"))
            errors.append(detail or f"exit {result.returncode}")
            continue
        text = (result.stdout or b"").decode("utf-8", "replace")
        gpus: list[GpuInfo] = []
        for line in text.splitlines():
            if "," not in line:
                continue
            name, driver = line.rsplit(",", 1)
            if name.strip():
                gpus.append(GpuInfo(name.strip(), driver.strip()))
        if gpus:
            return gpus, ""
        errors.append("没有返回显卡信息")
    detail = errors[-1] if errors else "未知错误"
    return [], f"nvidia-smi 无法读取显卡信息：{detail}"


def best_failure(detection: Detection, codec: str) -> Failure | None:
    attempts = detection.attempts.get(codec, [])
    # 兼容引擎已越过 API 检查后报告的设备/格式/资源问题，比新版引擎较早的
    # “驱动太旧”更接近真正阻塞点。优先取最后一个到达深层阶段的失败。
    deep = [attempt.failure for attempt in attempts
            if attempt.failure and attempt.failure.code in {
                "driver_missing", "no_capable_device", "codec_unsupported",
                "resource_busy", "encoder_options", "encoder_runtime",
            }]
    if deep:
        return deep[-1]
    failures = [attempt.failure for attempt in attempts if attempt.failure]
    # 两份引擎都嫌驱动旧时，要显示兼容引擎（要求更低）的 Required/Found，
    # 而不是第一份新版引擎更高的门槛，因此其余情况也取最后实际尝试者。
    return failures[-1] if failures else None
