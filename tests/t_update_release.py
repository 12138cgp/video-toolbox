"""Exercise update lookup and staging without a network or a GitHub account."""
import hashlib
import io
import json
import sys
import tempfile
import threading
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import update_release as up


PAYLOAD = b"fixture for an update package"


class Response(io.BytesIO):
    def __init__(self, data, length=None):
        super().__init__(data)
        self.headers = Message()
        if length is not None:
            self.headers["Content-Length"] = str(length)


def release(tag="v1.10.2"):
    return {
        "tag_name": tag, "draft": False, "prerelease": False, "body": "增加更新入口",
        "assets": [
            {"name": name, "state": "uploaded", "size": len(PAYLOAD),
             "digest": "sha256:" + hashlib.sha256(PAYLOAD).hexdigest(),
             "browser_download_url": f"{up.RELEASES_URL}/download/{tag}/{name}"}
            for name in up.ASSETS.values()
        ],
    }


def check(metadata, current="Beta 1.2.3", flavor="onefile"):
    with patch.object(up, "_open", return_value=Response(json.dumps(metadata).encode())) as opened:
        result = up.check_update(current, flavor)
        opened.assert_called_once_with(up.LATEST_URL, "application/vnd.github+json")
        return result


class ReleaseTests(unittest.TestCase):
    def test_newer_selects_exact_asset_and_compares_numbers(self):
        for flavor, name in up.ASSETS.items():
            with self.subTest(flavor=flavor):
                update = check(release(), flavor=flavor)
                self.assertEqual((update.version, update.notes, update.asset_name),
                                 ("1.10.2", "增加更新入口", name))
        self.assertIsNone(check(release(), "v1.10.2"))
        self.assertIsNone(check(release(), "2.0.0"))

    def test_404_and_network_failures(self):
        with patch.object(up, "_open", side_effect=HTTPError(up.LATEST_URL, 404, "", {}, None)):
            self.assertIsNone(up.check_update("1.0.0", "onefile"))
        for exc in [URLError("offline"), HTTPError(up.LATEST_URL, 403, "rate limit", {}, None)]:
            with patch.object(up, "_open", side_effect=exc), self.assertRaises(up.UpdateError):
                up.check_update("1.0.0", "onefile")

    def test_rejects_missing_malformatted_or_untrusted_release(self):
        for fields in ({"tag_name": "nightly"}, {"tag_name": "v1.2.3-beta"}, {"draft": True},
                       {"prerelease": True}, {"assets": []}):
            with self.subTest(fields=fields), self.assertRaises(up.UpdateError):
                check({**release(), **fields})
        for fields in ({"state": "new"}, {"size": False}, {"digest": None},
                       {"digest": "sha256:123"}, {"browser_download_url": "https://example.com/a"}):
            data = release()
            data["assets"][0].update(fields)
            with self.subTest(fields=fields), self.assertRaises(up.UpdateError):
                check(data)

    def test_download_downloads_verified_content_and_reports_size(self):
        update = check(release(), flavor="portable")
        reports = []
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(up, "_open", return_value=Response(PAYLOAD, len(PAYLOAD))):
                file = up.download_update(update, Path(folder), progress=lambda a, b: reports.append((a, b)))
            self.assertEqual(file.suffix, ".zip")
            self.assertEqual(file.read_bytes(), PAYLOAD)
            self.assertEqual(reports[-1], (len(PAYLOAD), len(PAYLOAD)))
            self.assertEqual(list(Path(folder).iterdir()), [file])

    def test_bad_digest_truncation_disconnect_and_cancellation_remove_partial(self):
        class Interrupted(Response):
            def read1(self, size):
                raise ConnectionResetError()

        update = check(release())
        with tempfile.TemporaryDirectory() as folder:
            for response in [Response(PAYLOAD, 5), Response(PAYLOAD[:3]), Response(PAYLOAD * 2),
                             Response(b"x" * len(PAYLOAD)), Interrupted(PAYLOAD)]:
                with patch.object(up, "_open", return_value=response), self.assertRaises(up.UpdateError):
                    up.download_update(update, Path(folder))
                self.assertEqual(list(Path(folder).iterdir()), [])
            event = threading.Event()
            with patch.object(up, "_open", return_value=Response(PAYLOAD)), self.assertRaises(up.UpdateCancelled):
                up.download_update(update, Path(folder), cancel_event=event, progress=lambda *_: event.set())
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_redirect_validation_precedes_following(self):
        handler = up._GitHubRedirects()
        request = Request(check(release()).url)
        location = "https://release-assets.githubusercontent.com/github-production-release-asset/1?sig=123"
        self.assertEqual(handler.redirect_request(request, Response(b""), 302, "", {}, location).full_url,
                         location)
        for url in ("https://evil.invalid/a", location.replace("https:", "http:"),
                    "https://objects.githubusercontent.com@evil.invalid/file"):
            with self.subTest(url=url), self.assertRaises(up.UpdateError):
                handler.redirect_request(request, Response(b""), 302, "", {}, url)


if __name__ == "__main__":
    unittest.main(verbosity=2)
