"""Read the public GitHub release and stage a verified Windows update."""
import hashlib
import http.client
import json
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


REPOSITORY = "12138cgp/video-toolbox"
LATEST_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
RELEASES_URL = f"https://github.com/{REPOSITORY}/releases"
ASSETS = {
    "onefile": "video-toolbox-windows-x64.exe",
    "portable": "video-toolbox-windows-x64-portable.zip",
}
_VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
_CDNS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
_MAX_METADATA = 2 * 1024 * 1024


class UpdateError(Exception):
    """An update could not be checked or downloaded."""


class UpdateCancelled(UpdateError):
    """The caller stopped the download."""


@dataclass(frozen=True)
class ReleaseUpdate:
    version: str
    notes: str
    size: int
    asset_name: str
    sha256: str

    @property
    def url(self):
        return f"{RELEASES_URL}/download/v{self.version}/{self.asset_name}"


class _GitHubRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if req.full_url == LATEST_URL or target.scheme != "https" or target.netloc not in _CDNS:
            fp.close()
            raise UpdateError("GitHub 返回了不受支持的下载地址。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url, accept):
    request = Request(url, headers={"User-Agent": "video-toolbox-updater", "Accept": accept})
    return build_opener(_GitHubRedirects()).open(request, timeout=15)


def _version_tuple(version):
    return tuple((len(part), part) for part in version.split("."))


def check_update(current_version: str, flavor: str) -> ReleaseUpdate | None:
    """Return a newer, non-prerelease build for this distribution, if available."""
    match = re.fullmatch(rf"(?:Beta |v)?({_VERSION})", current_version.strip())
    if not match or flavor not in ASSETS:
        raise UpdateError("无法识别当前工具箱的版本或安装类型。")
    try:
        with _open(LATEST_URL, "application/vnd.github+json") as response:
            content = response.read(_MAX_METADATA + 1)
    except HTTPError as exc:
        exc.close()
        if exc.code == 404:
            return None
        if exc.code in (403, 429):
            raise UpdateError("GitHub 暂时限制了更新查询，请稍后再试。") from exc
        raise UpdateError(f"GitHub 更新查询失败（HTTP {exc.code}）。") from exc
    except (OSError, URLError, http.client.HTTPException) as exc:
        raise UpdateError(f"连接 GitHub 失败，请检查网络后重试。\n{exc}") from exc
    if len(content) > _MAX_METADATA:
        raise UpdateError("GitHub 版本信息过大。")
    try:
        release = json.loads(content)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise UpdateError("GitHub 返回的版本信息无法解析。") from exc
    if not isinstance(release, dict):
        raise UpdateError("GitHub 版本信息格式异常。")
    if release.get("draft") is not False or release.get("prerelease") is not False:
        raise UpdateError("未找到可安装的正式发布版本。")
    tag = release.get("tag_name")
    if not isinstance(tag, str) or not re.fullmatch(rf"v{_VERSION}", tag):
        raise UpdateError("GitHub 的版本标签应使用 v1.2.3 格式。")
    if _version_tuple(tag[1:]) <= _version_tuple(match[1]):
        return None
    name = ASSETS[flavor]
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("GitHub 缺少版本附件信息。")
    candidates = [a for a in assets if isinstance(a, dict) and a.get("name") == name]
    if len(candidates) != 1 or candidates[0].get("state") != "uploaded":
        raise UpdateError(f"新版本 {tag} 尚未提供完整的 {name}。")
    asset = candidates[0]
    size, digest = asset.get("size"), asset.get("digest")
    if type(size) is not int or size <= 0 or not isinstance(digest, str) or not re.fullmatch(
            r"sha256:[0-9a-fA-F]{64}", digest):
        raise UpdateError(f"新版本 {tag} 缺少有效的文件大小或 SHA-256 校验值。")
    body = release.get("body")
    update = ReleaseUpdate(tag[1:], body if isinstance(body, str) else "", size, name, digest[7:].lower())
    if asset.get("browser_download_url") != update.url:
        raise UpdateError("下载附件地址与该仓库的发布版本不符。")
    return update


def _check_cancel(event):
    if event is not None and event.is_set():
        raise UpdateCancelled("更新下载已取消。")


def download_update(update: ReleaseUpdate, directory: Path, *, cancel_event=None, progress=None) -> Path:
    """Download into a private temporary file and publish its path only after verification."""
    if (not re.fullmatch(_VERSION, update.version) or update.asset_name not in ASSETS.values()
            or update.size <= 0 or not re.fullmatch(r"[0-9a-f]{64}", update.sha256)):
        raise UpdateError("更新附件信息无效。")
    _check_cancel(cancel_event)
    partial = None
    try:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, prefix="video-toolbox-", suffix=".part",
                                         delete=False) as output:
            partial = Path(output.name)
            digest = hashlib.sha256()
            received = 0
            last_report = 0.0
            with _open(update.url, "application/octet-stream") as response:
                length = response.headers.get("Content-Length")
                if length is not None and length != str(update.size):
                    raise UpdateError("GitHub 返回的附件大小与版本信息不符。")
                while True:
                    _check_cancel(cancel_event)
                    block = response.read1(256 * 1024)
                    if not block:
                        break
                    received += len(block)
                    if received > update.size:
                        raise UpdateError("更新文件超过发布的大小。")
                    output.write(block)
                    digest.update(block)
                    now = time.monotonic()
                    if progress is not None and (received == update.size or now - last_report >= 0.1):
                        progress(received, update.size)
                        last_report = now
        _check_cancel(cancel_event)
        if received != update.size or digest.hexdigest() != update.sha256:
            raise UpdateError("更新文件不完整或 SHA-256 校验失败，请重新下载。")
        ready = partial.with_suffix(Path(update.asset_name).suffix)
        partial.rename(ready)
        return ready
    except HTTPError as exc:
        exc.close()
        raise UpdateError(f"GitHub 下载失败（HTTP {exc.code}），请稍后重试。") from exc
    except (OSError, URLError, http.client.HTTPException) as exc:
        _check_cancel(cancel_event)
        raise UpdateError(f"下载更新失败，请检查网络和可用磁盘空间。\n{exc}") from exc
    finally:
        if partial is not None:
            partial.unlink(missing_ok=True)
