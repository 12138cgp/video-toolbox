# -*- coding: utf-8 -*-
"""Duration statistics compatible with the project baseline, with cancellation.

The calculation and file-selection rules intentionally match the original:
``os.walk`` visits every normal subdirectory, the original eight extensions
are accepted, and only ``format.duration`` is read.  Successful positive raw
float durations are added with ``+=`` in ``as_completed`` order; rounding is
reserved for the display.  Do not reuse the transcoder's stream duration or
its output-directory/file-identity exclusions here.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, Protocol


MAX_WORKERS = (os.cpu_count() or 1) * 4
VIDEO_EXTENSIONS = (".mp4", ".avi", ".mov", ".mkv", ".flv", ".wmv", ".mpeg", ".mpg")
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_CANCEL_POLL_SECONDS = 0.1


class DurationCancelled(Exception):
    """Statistics were cancelled; no partial result is valid."""


class _Event(Protocol):
    def is_set(self) -> bool: ...


class _Cancellation:
    """Stop sibling workers after cancellation or a fatal scan/callback error."""

    def __init__(self, external: _Event | None):
        self.external = external
        self.abort_event = threading.Event()

    def is_set(self) -> bool:
        return self.abort_event.is_set() or (
            self.external is not None and self.external.is_set()
        )

    def abort(self) -> None:
        self.abort_event.set()


def _check_cancelled(cancel_event: _Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise DurationCancelled("时长统计已取消，未保留部分统计结果")


def _log(log: Callable[[str], None] | None, message: str) -> None:
    if log is not None:
        log(message)


def _reap_process(process: subprocess.Popen) -> None:
    """Terminate an unfinished ffprobe and always reap it before returning."""
    if process.poll() is None:
        try:
            process.kill()
        except OSError:
            # Windows can report an already-exited process as PermissionError
            # if it ends between poll() and kill().  Ignore only that race.
            if process.poll() is None:
                raise
        # There is no partial-success path on cancellation.  communicate also
        # closes both pipes and joins Python's Windows pipe-reader threads.
        try:
            process.communicate()
        except (OSError, UnicodeError):
            process.wait()
    else:
        process.wait()
    for pipe in (process.stdout, process.stderr):
        if pipe is not None:
            pipe.close()


def read_probe_metadata(
    file_path: str | Path,
    *,
    ffprobe: str | Path,
    entries: str,
    cancel_event: _Event | None = None,
    timeout: float | None = None,
) -> dict:
    """Run one cancellable ffprobe, reaping it even on timeout or parse failure."""
    process = None
    try:
        _check_cancelled(cancel_event)
        command = [
            str(ffprobe),
            "-v", "error",
            "-show_entries", entries,
            "-of", "json",
            str(file_path),
        ]
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            _check_cancelled(cancel_event)
            try:
                stdout, stderr = process.communicate(timeout=_CANCEL_POLL_SECONDS)
                break
            except subprocess.TimeoutExpired:
                if deadline is not None and time.monotonic() >= deadline:
                    raise
        _check_cancelled(cancel_event)
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command, stderr=stderr)
        return json.loads(stdout)
    finally:
        if process is not None:
            _reap_process(process)


def get_video_duration_with_ffmpeg(
    file_path: str | Path,
    *,
    ffprobe: str | Path = "ffprobe",
    cancel_event: _Event | None = None,
    log: Callable[[str], None] | None = None,
) -> float:
    """Read only the container duration, without a deadline or stream fallback."""
    try:
        data = read_probe_metadata(file_path, ffprobe=ffprobe, entries="format=duration",
                                   cancel_event=cancel_event)
        return float(data["format"]["duration"])
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip()
        _log(log, f"[时长] 无法解析文件：{file_path}" + (f"；{detail}" if detail else ""))
        return 0
    except DurationCancelled:
        raise
    except Exception as exc:
        _check_cancelled(cancel_event)
        _log(log, f"[时长] 文件处理失败：{file_path}；{exc}")
        return 0


def convert_seconds_to_decimal(seconds: float) -> tuple[float, float]:
    """Preserve the original raw decimal conversions (without rounding)."""
    return seconds / 3600, seconds / 60


def process_single_video(
    file_path: Path,
    *,
    ffprobe: str | Path = "ffprobe",
    cancel_event: _Event | None = None,
    log: Callable[[str], None] | None = None,
    read_duration: Callable[[Path, _Event | None], float] | None = None,
) -> dict | None:
    _check_cancelled(cancel_event)
    # The original performs stat before probing and does not silently ignore
    # a stat failure.  Keep that behavior so an incomplete scan is not success.
    try:
        file_size_mb = file_path.stat().st_size / (1024 * 1024)
    except OSError as exc:
        _log(log, f"[时长] 无法读取文件：{file_path}；{exc}")
        raise
    if read_duration is None:
        duration = get_video_duration_with_ffmpeg(
            str(file_path), ffprobe=ffprobe, cancel_event=cancel_event, log=log
        )
    else:
        duration = read_duration(file_path, cancel_event)
    _check_cancelled(cancel_event)
    if duration > 0:
        hours, minutes = convert_seconds_to_decimal(duration)
        size_mb = round(file_size_mb, 2)
        _log(log, f"[时长] {file_path.name} | {minutes:.2f} 分钟 | {size_mb} MB")
        return {
            "path": str(file_path),
            "duration_seconds": duration,
            "duration_hours": hours,
            "duration_minutes": minutes,
            "size_mb": size_mb,
        }
    return None


def calculate_total_video_duration(
    folder_path: str | Path,
    video_extensions=None,
    *,
    ffprobe: str | Path = "ffprobe",
    cancel_event: _Event | None = None,
    progress: Callable[[int, int], None] | None = None,
    log: Callable[[str], None] | None = None,
    read_duration: Callable[[Path, _Event | None], float] | None = None,
    max_workers: int = MAX_WORKERS,
) -> tuple[float, list[dict]]:
    """Return ``(raw_total_seconds, original_info_dicts)`` or raise on cancel.

    ``progress(done, total)`` includes unsuccessful probes in ``done``.
    ``log(message)`` may be called from worker threads.  Callers must only
    publish the returned tuple after this function completes successfully.
    """
    cancellation = _Cancellation(cancel_event)
    _check_cancelled(cancellation)
    if video_extensions is None:
        video_extensions = VIDEO_EXTENSIONS

    _log(log, f"[时长] 正在按原脚本扫描文件夹：{folder_path}")
    video_files = []
    for root, dirs, files in os.walk(folder_path):
        _check_cancelled(cancellation)
        for file in files:
            _check_cancelled(cancellation)
            file_path = Path(root) / file
            if file_path.suffix.lower() in video_extensions:
                video_files.append(file_path)
    _check_cancelled(cancellation)

    if not video_files:
        _log(log, "[时长] 未找到原脚本支持的视频文件")
        if progress is not None:
            progress(0, 0)
        _check_cancelled(cancellation)
        return 0.0, []

    count = len(video_files)
    _log(log, f"[时长] 共找到 {count} 个视频文件，开始统计")
    if progress is not None:
        progress(0, count)
    total_duration = 0.0
    video_files_info = []
    futures = []
    executor = ThreadPoolExecutor(max_workers=max_workers)
    try:
        for file_path in video_files:
            _check_cancelled(cancellation)
            futures.append(executor.submit(
                process_single_video,
                file_path,
                ffprobe=ffprobe,
                cancel_event=cancellation,
                log=log,
                read_duration=read_duration,
            ))
        for done, future in enumerate(as_completed(futures), 1):
            _check_cancelled(cancellation)
            result = future.result()
            if result:
                # This exact sequential float += and completion ordering are
                # deliberate: do not replace with sum, fsum, Decimal or round.
                total_duration += result["duration_seconds"]
                video_files_info.append(result)
            if progress is not None:
                progress(done, count)
        _check_cancelled(cancellation)
    except BaseException:
        cancellation.abort()
        for future in futures:
            future.cancel()
        raise
    finally:
        executor.shutdown(wait=True, cancel_futures=True)

    _check_cancelled(cancellation)
    return total_duration, video_files_info
