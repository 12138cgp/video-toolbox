"""Launch the bundled cover editor from a stable, offline browser location."""

import os
import shutil
import tempfile
import webbrowser
from pathlib import Path


def open_editor(*, guided=False):
    assets = Path(__file__).resolve().parent / "assets" / "cover-batch"
    index = assets / "index.html"
    if not index.is_file():
        raise FileNotFoundError("封面编辑器资源不完整，请重新解压或安装视频工具箱。")
    cache = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Freegive" / "VideoToolbox" / "cover-editor"
    # Single-file builds unpack in a temporary directory. A stable document URL
    # lets the browser keep templates across restarts and application updates.
    files = sorted((p for p in assets.rglob("*") if p.is_file()), key=lambda p: p == index)
    for source in files:
        target = cache / source.relative_to(assets)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and source.read_bytes() == target.read_bytes():
            continue
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            pending = Path(tmp.name)
        try:
            shutil.copyfile(source, pending)
            os.replace(pending, target)
        finally:
            pending.unlink(missing_ok=True)
    url = (cache / "index.html").as_uri()
    if not webbrowser.open(url + ("#guide" if guided else "")):
        raise OSError("无法启动默认浏览器。请在 Windows 设置中选择默认浏览器后重试。")
