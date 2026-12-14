# -*- coding: utf-8 -*-
"""Ordered episode concatenation with cancellable, transactional MP4 output.

Only a completed and decoded output is published.  Source videos are never
changed.  FFmpeg's concat demuxer requires identical stream parameters; when
that cannot be established, each episode is independently normalized first.
"""

from __future__ import annotations

import json
import math
import os
import queue
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Callable


VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm", ".flv", ".ts", ".wmv", ".mpg", ".mpeg"}
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
Progress = Callable[[float, str], None]
Log = Callable[[str], None]


class ConcatError(Exception):
    """No complete output was published."""


class ConcatCancelled(ConcatError):
    """The operation was cancelled and its temporary output removed."""


@dataclass(frozen=True)
class Episode:
    path: Path
    number: int


@dataclass(frozen=True)
class Clip:
    path: Path
    number: int
    duration: float
    video: dict = field(repr=False)
    audio: dict | None = field(repr=False)
    streams: tuple = field(repr=False)
    snapshot: tuple = field(repr=False)


@dataclass(frozen=True)
class ConcatPlan:
    clips: tuple[Clip, ...]
    duration: float
    copy_compatible: bool
    reason: str
    width: int
    height: int
    fps: float
    fps_expression: str = field(repr=False)
    folder: Path | None = field(default=None, repr=False)
    folder_files: tuple[str, ...] = field(default=(), repr=False)


def _cancel(cancel_event) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ConcatCancelled("视频拼接已取消，未生成成品")


def _log(log: Log | None, message: str) -> None:
    if log:
        log(message)


def _progress(callback: Progress | None, percent: float, message: str) -> None:
    if callback:
        callback(max(0.0, min(100.0, percent)), message)


def _chinese_number(value: str) -> int:
    digits = {c: i for i, c in enumerate("零一二三四五六七八九")}
    digits.update({"〇": 0, "两": 2})
    units = {"十": 10, "百": 100, "千": 1000, "万": 10000}
    if value.isdecimal():
        return int(value)
    if all(c in digits for c in value):
        return int("".join(str(digits[c]) for c in value))
    total = section = digit = 0
    for char in value:
        if char in digits:
            digit = digits[char]
        elif char == "万":
            total += (section + digit) * 10000
            section = digit = 0
        elif char in units:
            section += (digit or 1) * units[char]
            digit = 0
        else:
            raise ValueError(value)
    return total + section + digit


def explicit_episode_number(stem: str) -> int | None:
    """Read marked numbers for both ZIP grouping and the episode timeline."""
    name = unicodedata.normalize("NFKC", stem)
    # English titles often run directly into EP. Restrict only the single E,
    # which otherwise matches the last letter of a title like "Scene04".
    marked = re.findall(r"(?i)(?:episode|ep|(?<![a-z])e)[\s._-]*(\d+)", name)
    chinese = re.findall(r"第\s*([\d零〇一二三四五六七八九十百千万两]+)\s*[集话話]", name)
    try:
        values = [int(value) for value in marked] + [_chinese_number(value) for value in chinese]
    except ValueError as exc:
        raise ConcatError(f"文件名包含无法识别的集号：{stem}") from exc
    if values:
        if len(set(values)) != 1:
            raise ConcatError(f"文件名包含冲突的集号：{stem}")
        return values[0]
    return None


def _episode_number(path: Path) -> int | None:
    number = explicit_episode_number(path.stem)
    if number is not None:
        return number
    name = unicodedata.normalize("NFKC", path.stem)
    name = re.sub(r"(?i)\d+\s*[x×]\s*\d+|\d{3,4}p\d{0,3}(?![a-z0-9])|"
                  r"(?<!\d)[248]k(?![a-z0-9])|(?<![a-z])v\d+(?![a-z0-9])", " ", name)
    numbers = re.findall(r"\d+", name)
    return int(numbers[-1]) if numbers else None


def _candidate_paths(folder: Path) -> list[Path]:
    try:
        paths = []
        for path in folder.iterdir():
            if path.suffix.lower() not in VIDEO_EXTS:
                continue
            # is_file() can silently return False for a disappearing or broken
            # link. A supported video that cannot be stat'ed invalidates a scan.
            if stat.S_ISREG(path.stat().st_mode):
                paths.append(path)
        return sorted(paths, key=lambda p: (p.name.casefold(), p.name))
    except OSError as exc:
        raise ConcatError(f"无法读取文件夹：{folder}；{exc}") from exc


def discover_episodes(folder: str | Path) -> list[Episode]:
    """Read this folder only and require an unambiguous number on every video."""
    root = Path(folder).expanduser().resolve()
    if not root.is_dir():
        raise ConcatError(f"请选择存在的视频文件夹：{root}")
    episodes = []
    missing = []
    groups: dict[int, list[str]] = {}
    for path in _candidate_paths(root):
        if "\n" in path.name or "\r" in path.name:
            raise ConcatError(f"文件名含换行符，无法安全拼接：{path.name!r}")
        number = _episode_number(path)
        if number is None:
            missing.append(path.name)
            continue
        groups.setdefault(number, []).append(path.name)
        episodes.append(Episode(path, number))
    problems = []
    if missing:
        examples = "、".join(missing[:5])
        problems.append(f"以下视频没有可识别的集号，请重命名（例如 第1集.mp4 / EP02.mp4）：{examples}"
                        + (f" 等 {len(missing)} 个" if len(missing) > 5 else ""))
    duplicates = [(number, names) for number, names in groups.items() if len(names) > 1]
    if duplicates:
        problems.append("集号重复，无法确定顺序：" + "；".join(
            f"第 {number} 集：{'、'.join(names[:4])}" for number, names in duplicates[:5]))
    if problems:
        raise ConcatError("\n".join(problems))
    if len(episodes) < 2:
        raise ConcatError("文件夹中至少需要 2 个带集号的视频才能拼接（不包含子文件夹）")
    return sorted(episodes, key=lambda episode: episode.number)


def _snapshot(path: Path) -> tuple:
    try:
        stat = path.stat()
        if not path.is_file() or stat.st_size == 0:
            raise ConcatError(f"视频文件为空或不是普通文件：{path.name}")
        with path.open("rb") as source:
            source.read(1)
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns
    except OSError as exc:
        raise ConcatError(f"无法读取视频：{path.name}；{exc}") from exc


def _run(command: list[str], *, cancel_event, line_callback=None, timeout: float | None = None) -> str:
    """Drain stdout continuously; stderr goes to disk, never a blocked pipe."""
    _cancel(cancel_event)
    process = None
    reader = None
    lines: list[str] = []
    output_queue: queue.Queue = queue.Queue()
    started = time.monotonic()
    with tempfile.TemporaryFile(mode="w+b") as errors:
        try:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=errors,
                                       encoding="utf-8", errors="replace",
                                       creationflags=CREATE_NO_WINDOW)

            def read_stdout():
                try:
                    for line in process.stdout:
                        output_queue.put(line)
                except (OSError, ValueError) as exc:
                    output_queue.put(exc)
                finally:
                    output_queue.put(None)

            reader = threading.Thread(target=read_stdout, daemon=True)
            reader.start()
            finished = False
            while not finished or process.poll() is None:
                _cancel(cancel_event)
                if timeout is not None and time.monotonic() - started > timeout:
                    raise ConcatError("媒体探测超时，请检查文件是否可正常读取")
                if finished:
                    time.sleep(0.05)
                    continue
                try:
                    item = output_queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if item is None:
                    finished = True
                elif isinstance(item, Exception):
                    raise ConcatError(f"无法读取媒体工具输出：{item}")
                elif line_callback is not None:
                    line_callback(item.rstrip())
                else:
                    lines.append(item)
            process.wait()
            _cancel(cancel_event)
            errors.seek(0, os.SEEK_END)
            length = errors.tell()
            errors.seek(max(0, length - 16000))
            detail = errors.read().decode("utf-8", errors="replace").strip()
            if process.returncode != 0 or detail:
                raise ConcatError("媒体工具处理失败" + (f"：{detail}" if detail else f"（退出码 {process.returncode}）"))
            return "".join(lines)
        except OSError as exc:
            raise ConcatError(f"无法运行媒体工具：{exc}") from exc
        finally:
            if process is not None:
                if process.poll() is None:
                    try:
                        process.kill()
                    except OSError:
                        if process.poll() is None:
                            raise
                process.wait()
                if reader is not None:
                    reader.join()
                if process.stdout is not None:
                    process.stdout.close()


def _positive_number(value) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _probe(path: Path, *, ffprobe, cancel_event) -> dict:
    try:
        raw = _run([str(ffprobe), "-v", "error", "-show_streams", "-show_format",
                    "-show_data_hash", "sha256", "-of", "json", str(path)],
                   cancel_event=cancel_event, timeout=60)
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("无效的媒体信息")
        return result
    except (json.JSONDecodeError, ValueError) as exc:
        raise ConcatError(f"媒体信息无法解析：{path.name}；{exc}") from exc
    except ConcatCancelled:
        raise
    except ConcatError as exc:
        raise ConcatError(f"无法探测 {path.name}：{exc}") from exc


def _video_stream(streams) -> dict | None:
    return next((stream for stream in streams if stream.get("codec_type") == "video"
                 and not stream.get("disposition", {}).get("attached_pic")), None)


def _duration(data: dict, video: dict) -> float:
    duration = _positive_number(data.get("format", {}).get("duration")) or _positive_number(video.get("duration"))
    if duration is None:
        raise ConcatError("无法获得有效视频时长")
    return duration


def _fps(video: dict) -> Fraction:
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            result = Fraction(str(video.get(key, "0/1")))
            if 0 < result <= 240:
                return result
        except (ValueError, ZeroDivisionError):
            pass
    raise ConcatError("首集没有可识别的有效帧率（支持 0～240 fps）")


def _rotation(video: dict) -> float:
    for item in video.get("side_data_list", []):
        if "rotation" in item:
            return float(item["rotation"])
    try:
        return float(video.get("tags", {}).get("rotate", 0))
    except (ValueError, TypeError):
        return 0


def _display_size(video: dict) -> tuple[int, int]:
    width, height = int(video["width"]), int(video["height"])
    try:
        sar = Fraction(str(video.get("sample_aspect_ratio", "1:1")).replace(":", "/"))
        if sar > 0:
            width = round(width * float(sar))
    except (ValueError, ZeroDivisionError):
        pass
    if abs(round(_rotation(video))) % 180 == 90:
        width, height = height, width
    return max(2, (width + 1) // 2 * 2), max(2, (height + 1) // 2 * 2)


_VIDEO_KEYS = ("codec_name", "profile", "level", "codec_tag_string", "width", "height", "coded_width", "coded_height",
               "pix_fmt", "field_order", "sample_aspect_ratio", "r_frame_rate", "avg_frame_rate", "time_base",
               "color_range", "color_space", "color_transfer", "color_primaries", "chroma_location", "extradata_hash")
_AUDIO_KEYS = ("codec_name", "profile", "codec_tag_string", "sample_fmt", "sample_rate", "channels", "channel_layout",
               "time_base", "extradata_hash")


def _copy_compatibility(clips: list[Clip]) -> tuple[bool, str]:
    first = clips[0]
    for clip in clips:
        if len(clip.streams) != 1 + (clip.audio is not None):
            return False, "素材含额外声轨、字幕或数据流，将采用每集首条视频和首条音频统一后拼接"
        if clip.video.get("codec_name") not in {"h264", "hevc"}:
            return False, "视频编码需要统一为 H.264"
        if not clip.video.get("extradata_hash"):
            return False, "无法确认视频编码参数完全一致，需要统一编码"
        if _rotation(clip.video) % 360 != 0 or clip.video.get("sample_aspect_ratio", "1:1") not in {"1:1", "N/A"}:
            return False, "素材包含旋转或非方形像素，需要统一显示画幅"
        if bool(clip.audio) != bool(first.audio):
            return False, "部分集数没有音频，将补静音并统一编码"
        if clip.audio and (clip.audio.get("codec_name") != "aac" or not clip.audio.get("extradata_hash")):
            return False, "音频需要统一为 AAC"
        if tuple(s.get("codec_type") for s in clip.streams) != tuple(s.get("codec_type") for s in first.streams):
            return False, "音视频流顺序不同，需要统一编码"
        for key in _VIDEO_KEYS:
            if clip.video.get(key) != first.video.get(key):
                return False, "各集视频编码参数不同，需要统一为首集画幅与帧率"
        if clip.audio:
            for key in _AUDIO_KEYS:
                if clip.audio.get(key) != first.audio.get(key):
                    return False, "各集音频编码参数不同，需要统一为 AAC 48 kHz 双声道"
    return True, "各集音视频参数一致，可直接拼接，不重新编码"


def build_plan(episodes, *, ffprobe, cancel_event, log: Log | None = None) -> ConcatPlan:
    """Probe all inputs and freeze their identities before any output is written."""
    _cancel(cancel_event)
    episodes = sorted(list(episodes), key=lambda episode: episode.number)
    if len(episodes) < 2:
        raise ConcatError("至少需要 2 集视频才能拼接")
    if len({episode.number for episode in episodes}) != len(episodes):
        raise ConcatError("集号重复，请先修正文件名")
    if len({str(Path(episode.path).resolve()).casefold() for episode in episodes}) != len(episodes):
        raise ConcatError("同一个视频不能重复加入拼接")
    clips = []
    for index, episode in enumerate(episodes, 1):
        _cancel(cancel_event)
        path = Path(episode.path).resolve()
        before = _snapshot(path)
        _log(log, f"[拼接] 探测 {index}/{len(episodes)}：第 {episode.number} 集 · {path.name}")
        data = _probe(path, ffprobe=ffprobe, cancel_event=cancel_event)
        streams = data.get("streams", [])
        video = _video_stream(streams)
        if video is None or not video.get("codec_name") or not _positive_number(video.get("width")) or not _positive_number(video.get("height")):
            raise ConcatError(f"没有可用的视频画面：{path.name}")
        audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
        if audio is not None and (not audio.get("codec_name") or not _positive_number(audio.get("sample_rate"))):
            raise ConcatError(f"音轨参数无效：{path.name}")
        try:
            duration = _duration(data, video)
        except ConcatError as exc:
            raise ConcatError(f"{path.name}：{exc}") from exc
        if _snapshot(path) != before:
            raise ConcatError(f"探测期间视频发生变化，请重新扫描：{path.name}")
        clips.append(Clip(path, episode.number, duration, video, audio, tuple(streams), before))
    width, height = _display_size(clips[0].video)
    fps = _fps(clips[0].video)
    compatible, reason = _copy_compatibility(clips)
    folder = clips[0].path.parent if all(clip.path.parent == clips[0].path.parent for clip in clips) else None
    folder_files = tuple(str(path) for path in _candidate_paths(folder)) if folder is not None else ()
    # A file added/removed between discovery and probing invalidates the order.
    if folder is not None and set(folder_files) != {str(clip.path) for clip in clips}:
        raise ConcatError("文件夹的视频清单已变化，请重新扫描后再拼接")
    plan = ConcatPlan(tuple(clips), sum(clip.duration for clip in clips), compatible, reason,
                      width, height, float(fps), str(fps), folder, folder_files)
    _check_inputs(plan, cancel_event)
    _log(log, f"[拼接] {reason}")
    return plan


def _check_inputs(plan: ConcatPlan, cancel_event) -> None:
    _cancel(cancel_event)
    if plan.folder is not None and tuple(str(path) for path in _candidate_paths(plan.folder)) != plan.folder_files:
        raise ConcatError("文件夹的视频清单已变化，请重新扫描后再拼接")
    for clip in plan.clips:
        _check_clip(clip, cancel_event)


def _check_clip(clip: Clip, cancel_event) -> None:
    _cancel(cancel_event)
    if _snapshot(clip.path) != clip.snapshot:
        raise ConcatError(f"视频已变化，请重新扫描：{clip.path.name}")


def _ffmpeg_progress(callback: Progress | None, *, base: float, span: float, duration: float, message: str):
    def report(line: str):
        key, sep, value = line.partition("=")
        if sep and key in {"out_time_us", "out_time_ms"}:
            try:
                elapsed = max(0, int(value)) / 1_000_000
            except ValueError:
                return
            _progress(callback, base + span * min(1, elapsed / duration), message)
    return report


def _encode_clip(clip: Clip, destination: Path, plan: ConcatPlan, *, ffmpeg, cancel_event, progress, base, span):
    command = [str(ffmpeg), "-hide_banner", "-nostdin", "-v", "error", "-xerror", "-err_detect", "explode", "-i", str(clip.path)]
    if clip.audio is None:
        command += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
    command += ["-map", f"0:{clip.video['index']}", "-map", f"0:{clip.audio['index']}" if clip.audio else "1:a:0", "-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1"]
    # Scale in display coordinates before fitting the first episode's canvas.
    # FFmpeg gives both streams the same input time origin. Pad a late first
    # frame or sample to time zero before filling the tails. Independently
    # resetting video PTS would erase the audio lead on delayed-video clips.
    duration = f"{clip.duration:.9f}"
    vf = (f"scale=trunc(iw*sar/2)*2:ih,setsar=1,"
          f"scale={plan.width}:{plan.height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
          f"pad={plan.width}:{plan.height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,"
          f"fps={plan.fps_expression}:start_time=0,tpad=stop_mode=clone:stop_duration={duration},format=yuv420p")
    command += ["-vf", vf, "-af", "aresample=48000:async=1:first_pts=0,apad",
                "-t", duration, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                "-r", plan.fps_expression, "-fps_mode", "cfr", "-video_track_timescale", "90000",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", "-n", str(destination)]
    _run(command, cancel_event=cancel_event,
         line_callback=_ffmpeg_progress(progress, base=base, span=span, duration=clip.duration,
                                         message=f"正在统一第 {clip.number} 集"))


def _concat_list(paths: list[Path], destination: Path) -> None:
    lines = ["ffconcat version 1.0"]
    for path in paths:
        value = path.resolve().as_posix()
        if "\n" in value or "\r" in value:
            raise ConcatError("文件路径含换行符，无法安全拼接")
        lines.append("file '" + value.replace("'", "'\\''") + "'")
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _publish_no_replace(source: Path, destination: Path) -> None:
    # Windows rename and POSIX hard-link both fail when the target exists.
    # There is deliberately no check-then-os.replace race that could overwrite.
    try:
        if os.name == "nt":
            os.rename(source, destination)
        else:
            os.link(source, destination)
            source.unlink()
    except FileExistsError as exc:
        raise ConcatError(f"输出文件已存在，未覆盖：{destination}") from exc
    except OSError as exc:
        raise ConcatError(f"无法发布拼接成品：{exc}") from exc


def _cleanup_temp(temp_root: Path, output_parent: Path) -> None:
    resolved = temp_root.resolve()
    parent = output_parent.resolve()
    if resolved.parent != parent or not resolved.name.startswith(".video-concat-") or temp_root.is_symlink():
        raise ConcatError(f"临时目录位置异常，未自动清理：{temp_root}")
    shutil.rmtree(resolved)


def concatenate(plan: ConcatPlan, output: str | Path, *, ffmpeg, ffprobe, cancel_event,
                progress: Progress | None = None, log: Log | None = None) -> Path:
    """Create, verify and atomically publish one MP4 without replacing a file."""
    _cancel(cancel_event)
    destination = Path(output).expanduser().absolute()
    if destination.suffix.lower() != ".mp4":
        raise ConcatError("拼接输出文件必须使用 .mp4 扩展名")
    if destination.is_symlink() or destination.exists():
        raise ConcatError(f"输出文件已存在，未覆盖：{destination}")
    if not destination.parent.is_dir():
        raise ConcatError(f"输出文件夹不存在：{destination.parent}")
    destination = destination.parent.resolve() / destination.name
    if any(str(destination).casefold() == str(clip.path).casefold() for clip in plan.clips):
        raise ConcatError("输出路径不能与任一输入视频相同")
    _check_inputs(plan, cancel_event)
    temp_root = None
    published = False
    try:
        temp_root = Path(tempfile.mkdtemp(prefix=".video-concat-", dir=destination.parent))
        _progress(progress, 0, "准备拼接")
        _log(log, f"[拼接] 共 {len(plan.clips)} 集，输出：{destination}")
        if plan.copy_compatible:
            paths = [clip.path for clip in plan.clips]
            merge_base, merge_span = 0.0, 85.0
        else:
            paths = []
            processed = 0.0
            for index, clip in enumerate(plan.clips):
                _check_clip(clip, cancel_event)
                normalized = temp_root / f"episode_{index:06d}.mp4"
                _log(log, f"[拼接] 正在统一第 {clip.number} 集：{clip.path.name}")
                _encode_clip(clip, normalized, plan, ffmpeg=ffmpeg, cancel_event=cancel_event, progress=progress,
                             base=processed / plan.duration * 75, span=clip.duration / plan.duration * 75)
                _check_clip(clip, cancel_event)
                paths.append(normalized)
                processed += clip.duration
            merge_base, merge_span = 75.0, 10.0
        concat_file = temp_root / "episodes.ffconcat"
        _concat_list(paths, concat_file)
        candidate = temp_root / "complete.mp4"
        _progress(progress, merge_base, "正在拼接各集")
        # Independent AAC encodes can overlap by one priming packet at a
        # boundary. The MP4 muxer repairs these timestamps. Do not promote that
        # warning to a fatal -xerror; actual muxing errors still fail, and the
        # result undergoes a strict full decode before publication.
        _run([str(ffmpeg), "-hide_banner", "-nostdin", "-v", "error", "-f", "concat", "-safe", "0",
              "-i", str(concat_file), "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn", "-map_metadata", "-1",
              "-map_chapters", "-1", "-c", "copy", "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", "-n", str(candidate)],
             cancel_event=cancel_event,
             line_callback=_ffmpeg_progress(progress, base=merge_base, span=merge_span,
                                             duration=plan.duration, message="正在拼接各集"))
        _check_inputs(plan, cancel_event)
        _progress(progress, 85, "正在校验时长与音视频")
        result = _probe(candidate, ffprobe=ffprobe, cancel_event=cancel_event)
        video = _video_stream(result.get("streams", []))
        if video is None or not candidate.is_file() or candidate.stat().st_size == 0:
            raise ConcatError("拼接结果没有有效视频，未发布成品")
        actual_duration = _duration(result, video)
        tolerance = max(0.25, len(plan.clips) * (1 / plan.fps + 1024 / 48000) + 0.05)
        if abs(actual_duration - plan.duration) > tolerance:
            raise ConcatError(f"拼接结果时长不符：预期 {plan.duration:.3f} 秒，实际 {actual_duration:.3f} 秒，未发布成品")
        should_have_audio = not plan.copy_compatible or plan.clips[0].audio is not None
        has_audio = any(stream.get("codec_type") == "audio" for stream in result.get("streams", []))
        if has_audio != should_have_audio:
            raise ConcatError("拼接结果音轨不完整，未发布成品")
        # Copying packet data alone cannot prove it is decodable. A full decode
        # catches corruption in later episodes as well as truncated outputs.
        _run([str(ffmpeg), "-hide_banner", "-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
              "-i", str(candidate), "-map", "0:v:0", "-map", "0:a:0?", "-progress", "pipe:1", "-nostats", "-f", "null", "-"],
             cancel_event=cancel_event,
             line_callback=_ffmpeg_progress(progress, base=85, span=14, duration=actual_duration,
                                             message="正在校验完整视频"))
        _check_inputs(plan, cancel_event)
        _cancel(cancel_event)
        _publish_no_replace(candidate, destination)
        published = True
        _log(log, f"[拼接完成] {destination}")
        _progress(progress, 100, "拼接完成")
        return destination
    except ConcatError:
        raise
    except (OSError, ValueError, TypeError) as exc:
        raise ConcatError(f"拼接失败：{exc}") from exc
    finally:
        if temp_root is not None and temp_root.exists():
            try:
                _cleanup_temp(temp_root, destination.parent)
            except OSError as exc:
                # A finished output is valid even if antivirus briefly locks a
                # temp file. Never remove a published, already validated file.
                if log:
                    _log(log, f"[拼接] 临时文件清理失败：{temp_root}；{exc}")
                if not published:
                    raise ConcatError(f"临时文件清理失败：{temp_root}；{exc}") from exc
