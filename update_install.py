"""Stage verified GitHub Release assets next to the installed Windows application."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import stat
import struct
import subprocess
import tempfile
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath


APP_EXE = "视频工具箱.exe"
PORTABLE_FILES = {
    APP_EXE, "使用说明.txt", "环境自检.bat", "LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md",
}
PACKAGE_DIRS = {"_internal", "ffmpeg"}
MINIMUM_FILES = {APP_EXE, "ffmpeg/ffmpeg.exe", "ffmpeg/ffprobe.exe"}
MAX_EXPANDED = 2 * 1024 ** 3


def _digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _check_executable(path):
    with path.open("rb") as handle:
        header = handle.read(64)
        if len(header) == 64 and header[:2] == b"MZ":
            handle.seek(struct.unpack_from("<I", header, 60)[0])
            if handle.read(6) == b"PE\x00\x00\x64\x86":
                return
    raise ValueError("更新包中的主程序不是有效的 Windows x64 EXE。")


def _entry_path(entry):
    """Only accept canonical relative ZIP names in the published portable layout."""
    name = entry.orig_filename
    if name.endswith("/"):
        name = name[:-1]
    parts = name.split("/")
    if parts[0] != "视频工具箱":
        raise ValueError("文件夹版更新包的顶层目录不正确。")
    for part in parts:
        if (not part or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
                or any(ord(c) < 32 or c in '<>:"\\|?*' for c in part)):
            raise ValueError(f"更新包包含无效路径：{name!r}")
    attributes = entry.external_attr
    mode = stat.S_IFMT(attributes >> 16)
    if (mode not in (0, stat.S_IFREG, stat.S_IFDIR) or attributes & 0x400
            or entry.flag_bits & 1):
        raise ValueError("更新包中包含链接、特殊文件或加密文件。")
    relative = parts[1:]
    if relative and not (relative[0] in PACKAGE_DIRS or
                         (len(relative) == 1 and relative[0] in PORTABLE_FILES)):
        raise ValueError(f"更新包包含不属于软件的路径：{name!r}")
    if not entry.is_dir() and (not relative or (len(relative) == 1 and relative[0] in PACKAGE_DIRS)):
        raise ValueError(f"更新包的目录结构无效：{name!r}")
    return relative


def _unpack_portable(download, new_dir, exe_name):
    copied = set()
    seen = set()
    with zipfile.ZipFile(download) as archive:
        if len(archive.infolist()) > 20000 or sum(e.file_size for e in archive.infolist()) > MAX_EXPANDED:
            raise ValueError("文件夹版更新包超出预期大小。")
        for entry in archive.infolist():
            parts = _entry_path(entry)
            canonical = "/".join(parts)
            if canonical.casefold() in seen:
                raise ValueError(f"更新包中有重名文件：{canonical}")
            seen.add(canonical.casefold())
            if entry.is_dir():
                continue
            target = new_dir.joinpath(*parts) if canonical != APP_EXE else new_dir / exe_name
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            copied.add(canonical)
    if not MINIMUM_FILES <= copied or not any(new_dir.glob("_internal/python3*.dll")):
        raise ValueError("文件夹版更新包缺少主程序、FFmpeg 或 Python 运行库。")


def _safe_target(root, relative):
    path = root / relative
    for item in (path, *path.parents):
        if item == root:
            break
        if item.is_symlink() or item.is_junction():
            raise ValueError(f"安装目录包含重定向的路径：{item}")
    if path.exists() and not path.is_file():
        raise ValueError(f"更新目标被同名目录占用：{path}")
    return path


def _prepare(download, exe, flavor, work):
    new = work / "new"
    new.mkdir()
    if flavor == "onefile":
        shutil.copyfile(download, new / exe.name)
    elif flavor == "portable":
        _unpack_portable(download, new, exe.name)
    else:
        raise ValueError("未知的软件包类型。")
    _check_executable(new / exe.name)
    changes = []
    # Commit the entry point last. Unchanged binaries need no backup or replacement.
    for source in sorted((p for p in new.rglob("*") if p.is_file()), key=lambda p: p.name == exe.name):
        relative = source.relative_to(new)
        target = _safe_target(exe.parent, relative)
        original = _digest(target) if target.exists() else None
        if original is not None and original == _digest(source):
            continue
        changes.append({"relative": str(relative), "original": original})
    manifest = {"pid": os.getpid(), "exe": exe.name, "changes": changes,
                "mutex": _mutex_name(exe)}
    (work / "plan.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8-sig")
    helper = Path(__file__).with_name("update_helper.ps1")
    # Windows PowerShell 5 requires a BOM for non-ASCII scripts.
    (work / "install.ps1").write_text(helper.read_text(encoding="utf-8-sig"), encoding="utf-8-sig")


def _mutex_name(exe):
    key = hashlib.sha256(os.path.normcase(str(exe.parent)).encode("utf-8")).hexdigest()
    return "Local\\VideoToolboxUpdate-" + key


@contextmanager
def _installation_lock(exe):
    """The helper opens a separate, non-inheritable handle before acknowledging startup."""
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    api.CreateMutexW.restype = ctypes.c_void_p
    api.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = api.CreateMutexW(None, False, _mutex_name(exe))
    error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error)
    try:
        if error == 183:  # ERROR_ALREADY_EXISTS
            raise RuntimeError("这个安装目录已有更新正在进行。")
        yield
    finally:
        api.CloseHandle(handle)


def install_update(download: Path, *, exe: Path, flavor: str) -> None:
    """Prepare a verified asset and hand off to the helper. The caller must then exit."""
    if os.name != "nt":
        raise OSError("自动安装目前支持 Windows。")
    exe = Path(exe).resolve(strict=True)
    if not exe.is_file() or exe.suffix.lower() != ".exe":
        raise ValueError("没有找到正在运行的主程序。")
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    with _installation_lock(exe):
        work = Path(tempfile.mkdtemp(prefix=".vt-update-", dir=exe.parent))
        try:
            _prepare(Path(download), exe, flavor, work)
            env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1",
                       VIDEO_TOOLBOX_INSTALL_SCRIPT=str(work / "install.ps1"))
            # Windows PowerShell 5 expands even the argument to -File as a wildcard.
            # Keep the command fixed; pass the real (possibly Chinese or bracketed) path as data.
            helper = subprocess.Popen(
                [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                 "Bypass", "-Command", "& ([WildcardPattern]::Escape($env:VIDEO_TOOLBOX_INSTALL_SCRIPT))"],
                cwd=powershell.parent, env=env, close_fds=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            deadline = time.monotonic() + 20
            while not (work / "ready").is_file():
                if helper.poll() is not None:
                    raise OSError("更新助手未能启动，请检查 Windows PowerShell 是否可运行。")
                if time.monotonic() >= deadline:
                    helper.kill()
                    helper.wait()
                    raise TimeoutError("更新助手启动超时。")
                time.sleep(0.05)
        except BaseException:
            shutil.rmtree(work)
            raise
