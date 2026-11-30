import hashlib
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import build_site

LIVE = "https://example.test/site"
RELEASE = {
    "tag_name": "v1.4.0",
    "assets": [
        {"name": "MeghTV-v1.4.0.apk", "browser_download_url": "https://example.test/MeghTV-v1.4.0.apk", "size": 3_703_152},
        {"name": "notes.txt", "browser_download_url": "https://example.test/notes.txt", "size": 1},
    ],
}
LISTING = {"channels": [{"id": str(i)} for i in range(1234)], "countries": [{"code": "FR"}], "categories": [{"id": "news"}, {"id": "music"}]}
TEMPLATE = "<a href=\"__APK_URL__\">Download __VERSION__ (__APK_SIZE__)</a> __CHANNELS__ / __COUNTRIES__ / __CATEGORIES__"


def not_found(url):
    raise urllib.error.HTTPError(url, 404, "Not Found", None, None)


class SiteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.web, self.site = Path(tmp.name, "web"), Path(tmp.name, "site")
        (self.web / "img").mkdir(parents=True)
        (self.web / "index.html").write_text(TEMPLATE, encoding="utf-8")
        (self.web / "img" / "a.svg").write_text("<svg/>", encoding="utf-8")
        self.site.mkdir()
        (self.site / "channels.json").write_text(json.dumps(LISTING), encoding="utf-8")
        for target in ("set_output", "warn"):
            patcher = patch.object(build_site, target)
            setattr(self, target, patcher.start())
            self.addCleanup(patcher.stop)

    def build(self, live_files: dict[str, bytes]):
        def fetch_live(live, path):
            if path not in live_files:
                not_found(path)
            return live_files[path]

        with patch.object(build_site, "fetch", return_value=json.dumps(RELEASE).encode()), patch.object(build_site, "fetch_live", fetch_live):
            build_site.build_page(self.web, self.site, LIVE, "owner/repo")

    def test_page_is_filled_from_the_release_and_the_list(self):
        self.build({})
        index = (self.site / "index.html").read_text(encoding="utf-8")
        self.assertEqual(index, '<a href="https://example.test/MeghTV-v1.4.0.apk">Download v1.4.0 (3.7 MB)</a> 1,234 / 1 / 2')
        self.assertTrue((self.site / "img" / "a.svg").exists())
        self.set_output.assert_called_once_with("page_changed", "true")

    def test_an_unchanged_page_is_not_redeployed(self):
        self.build({})
        digest = (self.site / "page.sha256").read_bytes()
        self.set_output.reset_mock()
        self.build({"page.sha256": digest})
        self.set_output.assert_called_once_with("page_changed", "false")

    def test_a_placeholder_left_unfilled_copies_nothing(self):
        (self.web / "index.html").write_text(TEMPLATE + " __NEW_THING__", encoding="utf-8")
        with self.assertRaises(SystemExit):
            self.build({})
        self.assertFalse((self.site / "index.html").exists())
        self.assertFalse((self.site / "img").exists())

    def test_a_release_needs_exactly_one_apk(self):
        for assets in ([], RELEASE["assets"] * 2):
            with patch.object(build_site, "fetch", return_value=json.dumps({**RELEASE, "assets": assets}).encode()):
                with self.assertRaises(SystemExit):
                    build_site.latest_release("owner/repo")

    def test_a_partly_copied_live_page_is_rebuilt_next_time(self):
        live = {"index.html": b"<html>", "page.sha256": b"abc\n"}
        with patch.object(build_site, "fetch_live", lambda _, path: live[path] if path in live else not_found(path)):
            build_site.keep_live_page(self.web, self.site, LIVE)
        self.assertEqual((self.site / "index.html").read_bytes(), b"<html>")
        self.assertFalse((self.site / "page.sha256").exists())

    def test_a_fully_copied_live_page_keeps_its_hash(self):
        live = {"index.html": b"<html>", "img/a.svg": b"<svg/>", "page.sha256": b"abc\n"}
        with patch.object(build_site, "fetch_live", lambda _, path: live[path]):
            build_site.keep_live_page(self.web, self.site, LIVE)
        self.assertEqual((self.site / "page.sha256").read_bytes(), b"abc\n")

    def test_the_live_list_is_kept_once_it_matches_its_manifest(self):
        body = json.dumps(LISTING).encode()
        good = json.dumps({"sha256": hashlib.sha256(body).hexdigest()}).encode()
        stale = json.dumps({"sha256": "old"}).encode()
        manifests = iter([stale, good])

        def fetch_live(live, path):
            return next(manifests) if path == "manifest.json" else body

        out = self.site / "kept"
        with patch.object(build_site, "fetch_live", fetch_live), patch.object(build_site.time, "sleep"):
            build_site.keep_live_list(out, LIVE)
        self.assertEqual((out / "channels.json").read_bytes(), body)
        self.assertEqual((out / "manifest.json").read_bytes(), good)

    def test_a_live_list_that_never_matches_fails(self):
        def fetch_live(live, path):
            return json.dumps({"sha256": "old"}).encode() if path == "manifest.json" else b"{}"

        clock = iter(range(0, 10_000, 100))
        with patch.object(build_site, "fetch_live", fetch_live), patch.object(build_site.time, "sleep"), patch.object(build_site.time, "monotonic", lambda: next(clock)):
            with self.assertRaises(SystemExit):
                build_site.keep_live_list(self.site / "kept", LIVE)
        self.assertFalse((self.site / "kept").exists())


if __name__ == "__main__":
    unittest.main()
