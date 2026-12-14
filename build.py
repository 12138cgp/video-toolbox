# -*- coding: utf-8 -*-
"""Build the Windows application locally.

Usage::

    py -3.12 build.py             # build onedir and onefile
    py -3.12 build.py all
    py -3.12 build.py onefile
    py -3.12 build.py dir

All generated files stay below this project in ``build/`` and ``dist/``.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import NoReturn


PROJECT_ROOT = Path(__file__).resolve().parent
APP_NAME = "视频工具箱"
SOURCE = PROJECT_ROOT / "video_normalizer.py"
NVENC_SUPPORT = PROJECT_ROOT / "nvenc_support.py"
DURATION_STATS = PROJECT_ROOT / "duration_stats.py"
VIDEO_CONCAT = PROJECT_ROOT / "video_concat.py"
FOLDER_PICKER = PROJECT_ROOT / "folder_picker.py"
GUIDE_DIR = PROJECT_ROOT / "assets" / "guide"
ICON = PROJECT_ROOT / "icon.ico"
VERSION_FILE = PROJECT_ROOT / "version.txt"
USER_GUIDE = PROJECT_ROOT / "使用说明.txt"
SELF_CHECK = PROJECT_ROOT / "环境自检.bat"
THIRD_PARTY_NOTICES = PROJECT_ROOT / "THIRD_PARTY_NOTICES.md"
PROJECT_LICENSE = PROJECT_ROOT / "LICENSE"
PROJECT_NOTICE = PROJECT_ROOT / "NOTICE"
FFMPEG_DIR = PROJECT_ROOT / "vendor" / "ffmpeg"
FFMPEG_FILES = (
    FFMPEG_DIR / "ffmpeg.exe",
    FFMPEG_DIR / "ffprobe.exe",
)
FFMPEG_LICENSE = FFMPEG_DIR / "LICENSE.txt"
FFMPEG_BUILD_INFO = FFMPEG_DIR / "BUILD_INFO.txt"
FFMPEG_COMPAT_DIR = FFMPEG_DIR / "compat"
FFMPEG_COMPAT = FFMPEG_COMPAT_DIR / "ffmpeg.exe"
FFMPEG_COMPAT_LICENSE = FFMPEG_COMPAT_DIR / "LICENSE.txt"
FFMPEG_COMPAT_BUILD_INFO = FFMPEG_COMPAT_DIR / "BUILD_INFO.txt"
FFMPEG_COMPAT_README = FFMPEG_COMPAT_DIR / "GYAN-README.txt"

EXPECTED_HASHES = {
    FFMPEG_FILES[0]: "72A489ECCD008C2EC2C0A5856C5C75BC3D8BBFA90166C4566865C246445E6AA3",
    FFMPEG_FILES[1]: "19202B23C0043F15AD1B7BCE2344F406FD52BD6EFD8F995CE02E7392A1CEC52F",
    FFMPEG_COMPAT: "B90225987BDD042CCA09A1EFB5E34E9848F2D1DBF5FBCD388753A44145522997",
}

BUILD_ROOT = PROJECT_ROOT / "build"
DIST_ROOT = PROJECT_ROOT / "dist"


def fail(message: str) -> NoReturn:
    raise SystemExit(f"\n构建中止：{message}")


def inside_project(path: Path) -> Path:
    """Resolve a generated path and reject symlinks/paths escaping the project."""
    requested = Path(os.path.abspath(path))
    resolved = path.resolve()
    if os.path.normcase(str(requested)) != os.path.normcase(str(resolved)):
        fail(f"拒绝操作被链接或重定向的生成路径：{requested} -> {resolved}")
    try:
        resolved.relative_to(PROJECT_ROOT)
    except ValueError:
        fail(f"拒绝操作工程外的路径：{resolved}")
    if resolved == PROJECT_ROOT:
        fail("拒绝把工程根目录当作构建临时目录。")
    return resolved


def remove_generated_tree(path: Path) -> None:
    """Remove only a verified, project-local generated directory."""
    target = inside_project(path)
    if target.exists():
        if not target.is_dir():
            fail(f"生成目录被同名文件占用：{target}")
        shutil.rmtree(target)


def require_file(path: Path, label: str) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        fail(f"缺少{label}：{path}")


def read_build_info(path: Path) -> dict[str, str]:
    info: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        info[key.strip().lower()] = value.strip()
    return info


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def verify_tool_hash(path: Path, info: dict[str, str], key: str, label: str) -> None:
    actual = file_sha256(path)
    declared = info.get(key, "").upper()
    expected = EXPECTED_HASHES[path]
    if declared != expected:
        fail(f"{label} 的 BUILD_INFO 哈希不是已审核值：{declared or '未填写'}")
    if actual != expected:
        fail(f"{label} 哈希不匹配：期望 {expected}，实际 {actual}")


def preflight() -> None:
    if sys.version_info[:2] != (3, 12):
        fail(
            "本项目的构建环境使用 Python 3.12；"
            f"当前是 {sys.version.split()[0]}。\n"
            "请改用：py -3.12 build.py"
        )

    required = (
        (SOURCE, "可编辑主源码"),
        (NVENC_SUPPORT, "NVENC 兼容后端模块"),
        (DURATION_STATS, "原脚本时长统计模块"),
        (VIDEO_CONCAT, "多集拼接后端模块"),
        (FOLDER_PICKER, "文件夹选择窗口"),
        (PROJECT_ROOT / "update_helper.ps1", "Windows 更新助手"),
        (PROJECT_ROOT / "assets" / "cover-batch" / "index.html", "封面编辑器"),
        (PROJECT_ROOT / "assets" / "cover-batch" / "cover-guide.js", "封面操作引导"),
        (PROJECT_ROOT / "guided_tour.py", "桌面操作引导"),
        (PROJECT_ROOT / "tutorial.py", "视频章节和引导步骤"),
        (GUIDE_DIR / "player.html", "离线教程播放器"),
        (GUIDE_DIR / "tutorial.mp4", "视频教程"),
        (ICON, "图标 icon.ico"),
        (VERSION_FILE, "Windows 版本信息 version.txt"),
        (USER_GUIDE, "使用说明"),
        (SELF_CHECK, "环境自检脚本"),
        (FFMPEG_FILES[0], "ffmpeg.exe"),
        (FFMPEG_FILES[1], "ffprobe.exe"),
        (FFMPEG_LICENSE, "FFmpeg 许可证"),
        (FFMPEG_BUILD_INFO, "新版 FFmpeg 构建来源清单"),
        (FFMPEG_COMPAT, "兼容版 ffmpeg.exe"),
        (FFMPEG_COMPAT_LICENSE, "兼容版 FFmpeg 许可证"),
        (FFMPEG_COMPAT_BUILD_INFO, "兼容版 FFmpeg 构建来源清单"),
        (FFMPEG_COMPAT_README, "兼容版 Gyan 构建说明"),
        (THIRD_PARTY_NOTICES, "第三方组件说明"),
        (PROJECT_LICENSE, "项目许可证 LICENSE"),
        (PROJECT_NOTICE, "项目署名 NOTICE"),
    )
    for path, label in required:
        require_file(path, label)

    try:
        compile(SOURCE.read_bytes(), str(SOURCE), "exec")
        compile(NVENC_SUPPORT.read_bytes(), str(NVENC_SUPPORT), "exec")
        compile(DURATION_STATS.read_bytes(), str(DURATION_STATS), "exec")
        compile(VIDEO_CONCAT.read_bytes(), str(VIDEO_CONCAT), "exec")
        compile(FOLDER_PICKER.read_bytes(), str(FOLDER_PICKER), "exec")
        for name in ("guided_tour.py", "tutorial.py"):
            compile((PROJECT_ROOT / name).read_bytes(), name, "exec")
    except (OSError, SyntaxError) as exc:
        fail(f"应用源码未通过语法检查：{exc}")

    modern_info = read_build_info(FFMPEG_BUILD_INFO)
    compat_info = read_build_info(FFMPEG_COMPAT_BUILD_INFO)
    if modern_info.get("role") != "modern":
        fail("新版 FFmpeg BUILD_INFO 的 role 必须是 modern。")
    if compat_info.get("role") != "compat":
        fail("兼容版 FFmpeg BUILD_INFO 的 role 必须是 compat。")
    if compat_info.get("minimum_windows_driver") != "570.0":
        fail("兼容版最低 Windows 驱动边界必须在 BUILD_INFO 中固定为 570.0。")
    verify_tool_hash(FFMPEG_FILES[0], modern_info, "ffmpeg_sha256", "新版 ffmpeg.exe")
    verify_tool_hash(FFMPEG_FILES[1], modern_info, "ffprobe_sha256", "新版 ffprobe.exe")
    verify_tool_hash(FFMPEG_COMPAT, compat_info, "ffmpeg_sha256", "兼容版 ffmpeg.exe")

    if importlib.util.find_spec("tkinter") is None:
        fail("当前 Python 不含 Tkinter，无法打包图形界面。")

    if importlib.util.find_spec("PyInstaller") is None:
        fail(
            "当前 Python 3.12 未安装 PyInstaller。\n"
            f"请在工程目录运行：\n  "
            f'"{sys.executable}" -m pip install -r "{PROJECT_ROOT / "requirements-dev.txt"}"'
        )

    # Resolve these up front so a redirected build/dist path cannot be used later.
    inside_project(BUILD_ROOT)
    inside_project(DIST_ROOT)


def pyinstaller_command(mode: str, stage: Path, work: Path, spec: Path) -> list[str]:
    args = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--noupx",
        "--log-level",
        "WARN",
        "--windowed",
        "--name",
        APP_NAME,
        "--icon",
        str(ICON),
        "--version-file",
        str(VERSION_FILE),
        "--hidden-import",
        "nvenc_support",
        "--hidden-import",
        "duration_stats",
        "--hidden-import",
        "video_concat",
        "--add-data",
        f"{PROJECT_ROOT / 'assets' / 'cover-batch'}{os.pathsep}assets/cover-batch",
        "--add-data",
        f"{GUIDE_DIR}{os.pathsep}assets/guide",
        "--add-data",
        f"{PROJECT_ROOT / 'update_helper.ps1'}{os.pathsep}.",
        "--distpath",
        str(stage),
        "--workpath",
        str(work),
        "--specpath",
        str(spec),
    ]

    if mode == "onefile":
        args.append("--onefile")
        for binary in FFMPEG_FILES:
            args.extend(("--add-binary", f"{binary}{os.pathsep}ffmpeg"))
        for data_file in (FFMPEG_LICENSE, FFMPEG_BUILD_INFO):
            args.extend(("--add-data", f"{data_file}{os.pathsep}ffmpeg"))
        args.extend(("--add-binary", f"{FFMPEG_COMPAT}{os.pathsep}ffmpeg/compat"))
        for data_file in (
            FFMPEG_COMPAT_LICENSE,
            FFMPEG_COMPAT_BUILD_INFO,
            FFMPEG_COMPAT_README,
        ):
            args.extend(("--add-data", f"{data_file}{os.pathsep}ffmpeg/compat"))
        args.extend(("--add-data", f"{THIRD_PARTY_NOTICES}{os.pathsep}."))
        args.extend(("--add-data", f"{PROJECT_LICENSE}{os.pathsep}."))
        args.extend(("--add-data", f"{PROJECT_NOTICE}{os.pathsep}."))
    else:
        args.append("--onedir")

    args.append(str(SOURCE))
    return args


def copy_release_files(target: Path, *, external_ffmpeg: bool) -> None:
    shutil.copy2(USER_GUIDE, target / USER_GUIDE.name)
    shutil.copy2(SELF_CHECK, target / SELF_CHECK.name)
    shutil.copy2(THIRD_PARTY_NOTICES, target / THIRD_PARTY_NOTICES.name)
    shutil.copy2(PROJECT_LICENSE, target / PROJECT_LICENSE.name)
    shutil.copy2(PROJECT_NOTICE, target / PROJECT_NOTICE.name)

    if external_ffmpeg:
        shutil.copytree(FFMPEG_DIR, target / "ffmpeg")
    else:
        # Keep both licenses and provenance visible even though the executables
        # themselves are extracted by PyInstaller only while the app is running.
        modern_licenses = target / "licenses" / "ffmpeg-modern"
        compat_licenses = target / "licenses" / "ffmpeg-compat"
        modern_licenses.mkdir(parents=True)
        compat_licenses.mkdir(parents=True)
        for item in (FFMPEG_LICENSE, FFMPEG_BUILD_INFO):
            shutil.copy2(item, modern_licenses / item.name)
        for item in (FFMPEG_COMPAT_LICENSE, FFMPEG_COMPAT_BUILD_INFO, FFMPEG_COMPAT_README):
            shutil.copy2(item, compat_licenses / item.name)


def validate_stage(mode: str, stage: Path) -> None:
    if mode == "onefile":
        release_root = stage
    else:
        release_root = stage / APP_NAME

    require_file(release_root / f"{APP_NAME}.exe", "打包后的主程序")
    require_file(release_root / USER_GUIDE.name, "打包后的使用说明")
    require_file(release_root / SELF_CHECK.name, "打包后的自检脚本")
    require_file(release_root / THIRD_PARTY_NOTICES.name, "打包后的第三方组件说明")
    require_file(release_root / PROJECT_LICENSE.name, "打包后的项目许可证")
    require_file(release_root / PROJECT_NOTICE.name, "打包后的项目署名")

    if mode == "onefile":
        for relative in (
            Path("licenses/ffmpeg-modern/LICENSE.txt"),
            Path("licenses/ffmpeg-modern/BUILD_INFO.txt"),
            Path("licenses/ffmpeg-compat/LICENSE.txt"),
            Path("licenses/ffmpeg-compat/BUILD_INFO.txt"),
            Path("licenses/ffmpeg-compat/GYAN-README.txt"),
        ):
            require_file(release_root / relative, f"单文件版 {relative}")
    else:
        for name in ("ffmpeg.exe", "ffprobe.exe", "LICENSE.txt", "BUILD_INFO.txt"):
            require_file(release_root / "ffmpeg" / name, f"文件夹版 ffmpeg/{name}")
        for name in ("ffmpeg.exe", "LICENSE.txt", "BUILD_INFO.txt", "GYAN-README.txt"):
            require_file(
                release_root / "ffmpeg" / "compat" / name,
                f"文件夹版 ffmpeg/compat/{name}",
            )


def publish_stage(stage: Path, destination: Path) -> None:
    """Replace one completed mode only after its staged package validates."""
    stage = inside_project(stage)
    destination = inside_project(destination)
    backup = inside_project(BUILD_ROOT / "previous" / destination.name)
    destination.parent.mkdir(parents=True, exist_ok=True)
    backup.parent.mkdir(parents=True, exist_ok=True)

    # Recover an interrupted previous publication before starting another one.
    if backup.exists() and not destination.exists():
        backup.rename(destination)
    elif backup.exists():
        remove_generated_tree(backup)

    if destination.exists():
        if not destination.is_dir():
            fail(f"发布位置被同名文件占用：{destination}")
        destination.rename(backup)

    try:
        stage.rename(destination)
    except OSError:
        if backup.exists() and not destination.exists():
            backup.rename(destination)
        raise
    else:
        try:
            remove_generated_tree(backup)
        except OSError as exc:
            print(f"警告：新产物已发布，但旧产物备份未能清理：{exc}")


def build_mode(mode: str) -> Path:
    stage = BUILD_ROOT / "stage" / mode
    work = BUILD_ROOT / "work" / mode
    spec = BUILD_ROOT / "spec" / mode
    destination = DIST_ROOT / mode

    for path in (stage, work, spec):
        remove_generated_tree(path)
        path.mkdir(parents=True, exist_ok=True)

    label = "单文件版" if mode == "onefile" else "文件夹版"
    print(f"\n===== 构建{label} =====")
    command = pyinstaller_command(mode, stage, work, spec)
    print("$ " + subprocess.list2cmdline(command))
    result = subprocess.run(command, cwd=PROJECT_ROOT, check=False)
    if result.returncode:
        remove_generated_tree(stage)
        fail(
            f"PyInstaller 构建{label}失败（退出码 {result.returncode}）。\n"
            f"上一份 dist/{mode} 产物未被改动；详情可查看 {work}"
        )

    if mode == "onefile":
        copy_release_files(stage, external_ffmpeg=False)
    else:
        release_root = stage / APP_NAME
        if not release_root.is_dir():
            remove_generated_tree(stage)
            fail(f"PyInstaller 未产生预期的文件夹：{release_root}")
        copy_release_files(release_root, external_ffmpeg=True)

    try:
        validate_stage(mode, stage)
        publish_stage(stage, destination)
    except (OSError, shutil.Error) as exc:
        remove_generated_tree(stage)
        fail(f"组装或发布{label}失败：{exc}")

    print(f"完成：{destination}")
    return destination


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="在项目的 build/ 和 dist/ 目录中构建视频工具箱。"
    )
    parser.add_argument(
        "mode",
        nargs="?",
        choices=("all", "onefile", "dir", "release"),
        default="all",
        help="构建 all（默认）、onefile、dir 或可上传 GitHub 的 release",
    )
    return parser.parse_args()


def package_release() -> Path:
    from update_release import ASSETS
    source = SOURCE.read_text(encoding="utf-8")
    version_match = re.search(r'^APP_VER = "Beta (\d+\.\d+\.\d+)"$', source, re.MULTILINE)
    if not version_match:
        fail("无法识别源码版本。")
    version = version_match.group(1)
    if f"Beta {version}'" not in VERSION_FILE.read_text(encoding="utf-8"):
        fail("Windows 版本资源与应用版本不一致。")
    destination = DIST_ROOT / "releases" / ("v" + version)
    stage = BUILD_ROOT / "stage" / "release"
    remove_generated_tree(stage)
    stage.mkdir(parents=True)
    shutil.copyfile(DIST_ROOT / "onefile" / (APP_NAME + ".exe"), stage / ASSETS["onefile"])
    folder = DIST_ROOT / "dir" / APP_NAME
    with zipfile.ZipFile(stage / ASSETS["portable"], "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for file in sorted(folder.rglob("*")):
            if file.is_file():
                archive.write(file, file.relative_to(folder.parent))
    with zipfile.ZipFile(stage / ASSETS["portable"]) as archive:
        if archive.testzip():
            fail("便携版 ZIP 完整性校验失败。")
    publish_stage(stage, destination)
    return destination


def main() -> None:
    args = parse_args()
    preflight()
    started = time.monotonic()

    modes = ("dir", "onefile") if args.mode in ("all", "release") else (args.mode,)
    outputs = [build_mode(mode) for mode in modes]
    if args.mode == "release":
        outputs.append(package_release())

    print(f"\n全部完成，用时 {time.monotonic() - started:.1f} 秒。")
    for output in outputs:
        print(f"  {output}")
    print("产物仅用于本地构建；公开分发前需满足项目及第三方组件的许可证。")


if __name__ == "__main__":
    main()
