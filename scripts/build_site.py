"""Builds the landing page into the Pages site next to the channel list, or keeps the live copy of either.

Usage:
  build_site.py page WEB SITE --live URL       fill web/ from the latest release and SITE/channels.json into SITE
  build_site.py live-page WEB SITE --live URL  copy the live page into SITE, when the page can't be built
  build_site.py live-list SITE --live URL      copy the live channel list into SITE, when it can't be built

Every Pages deploy replaces the whole site, so it must carry both the list and the page.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PLACEHOLDER = re.compile(r"__[A-Z_]+__")
# The page also fills these into a JSON-LD <script>, where HTML escaping does nothing; these characters need none.
SAFE_TAG = re.compile(r"v?[0-9][0-9A-Za-z.\-]*")
SAFE_URL = re.compile(r"https://github\.com/[0-9A-Za-z._/\-]+")
# Pages caches each file for up to 10 minutes, so a new manifest can arrive before its list.
LIVE_LIST_WAIT_SECONDS = 600


def fetch(url: str, attempts: int = 3, token: str | None = None) -> bytes:
    headers = {"User-Agent": "meghtv-build-site"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as response:
                return response.read()
        except urllib.error.HTTPError as e:
            if e.code == 404 or attempt == attempts - 1:
                raise
        except OSError:  # URLError, and a timeout while reading the body
            if attempt == attempts - 1:
                raise
        time.sleep(10 * (attempt + 1))
    raise AssertionError("unreachable")


def fetch_live(live: str, path: str) -> bytes:
    """A file from the published site; the query skips the CDN's copy."""
    return fetch(f"{live}/{path}?t={time.time_ns()}")


def set_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")


def warn(message: str) -> None:
    print(f"::warning::{message}" if os.environ.get("GITHUB_ACTIONS") else f"warning: {message}", file=sys.stderr)


def latest_release(repo: str) -> dict[str, str]:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    release = json.loads(fetch(f"https://api.github.com/repos/{repo}/releases/latest", token=token))
    apks = [a for a in release["assets"] if a["name"].endswith(".apk")]
    if len(apks) != 1:
        sys.exit(f"{release['tag_name']} has {len(apks)} APK files, expected one")
    tag, url = release["tag_name"], apks[0]["browser_download_url"]
    if not SAFE_TAG.fullmatch(tag) or not SAFE_URL.fullmatch(url):
        sys.exit(f"unexpected release tag or APK URL: {tag!r} {url!r}")
    return {
        "__VERSION__": tag,
        "__VERSION_NUMBER__": tag.removeprefix("v"),
        "__APK_URL__": url,
        "__APK_SIZE__": f"{apks[0]['size'] / 1_000_000:.1f} MB",
    }


def list_counts(site: Path) -> dict[str, str]:
    listing = json.loads((site / "channels.json").read_bytes())
    return {
        "__CHANNELS__": f"{len(listing['channels']):,}",
        "__COUNTRIES__": f"{len(listing['countries']):,}",
        "__CATEGORIES__": f"{len(listing['categories']):,}",
    }


def page_files(web: Path) -> list[Path]:
    return sorted(p.relative_to(web) for p in web.rglob("*") if p.is_file())


def page_hash(site: Path, files: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in files:
        digest.update(str(path).encode() + b"\0" + (site / path).read_bytes() + b"\0")
    return digest.hexdigest()


def fill(index: str, values: dict[str, str]) -> str:
    # One pass, so a filled-in value is never searched for placeholders itself.
    index = PLACEHOLDER.sub(lambda m: html.escape(values.get(m.group(), m.group())), index)
    left = sorted(set(key for key in PLACEHOLDER.findall(index) if key not in values))
    if left:
        sys.exit(f"unfilled placeholders: {', '.join(left)}")
    return index


def build_page(web: Path, site: Path, live: str, repo: str) -> None:
    values = {**latest_release(repo), **list_counts(site)}
    # Filled before anything is copied, so a failure leaves no raw template in the site.
    index = fill((web / "index.html").read_text(encoding="utf-8"), values)
    files = page_files(web)
    for path in files:
        (site / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(web / path, site / path)
    (site / "index.html").write_text(index, encoding="utf-8")

    digest = page_hash(site, files)
    (site / "page.sha256").write_text(digest + "\n", encoding="utf-8")
    try:
        changed = fetch_live(live, "page.sha256").decode().strip() != digest
    except OSError:
        changed = True  # an extra deploy is harmless
    print(f"page {values['__VERSION__']}, {values['__CHANNELS__']} channels, {'changed' if changed else 'unchanged'}")
    set_output("page_changed", str(changed).lower())


def keep_live_page(web: Path, site: Path, live: str) -> None:
    complete = True
    for path in page_files(web):
        try:
            body = fetch_live(live, path.as_posix())
        except OSError as e:
            warn(f"the page wasn't built and the live {path} couldn't be copied ({e}); this deploy may miss it")
            complete = False
            continue
        (site / path).parent.mkdir(parents=True, exist_ok=True)
        (site / path).write_bytes(body)
    # Without page.sha256 the next run sees the page as changed and rebuilds it.
    if complete:
        try:
            (site / "page.sha256").write_bytes(fetch_live(live, "page.sha256"))
        except OSError:
            pass
    warn("the page wasn't built, so the live page was copied as it is")


def keep_live_list(site: Path, live: str) -> None:
    deadline = time.monotonic() + LIVE_LIST_WAIT_SECONDS
    while True:
        manifest = fetch_live(live, "manifest.json")
        body = fetch_live(live, "channels.json")
        if hashlib.sha256(body).hexdigest() == json.loads(manifest)["sha256"]:
            break
        if time.monotonic() > deadline:
            sys.exit("the live channels.json doesn't match the live manifest")
        print("the live list and manifest don't match yet; retrying in a minute")
        time.sleep(60)
    site.mkdir(parents=True, exist_ok=True)
    (site / "channels.json").write_bytes(body)
    (site / "manifest.json").write_bytes(manifest)
    warn("the channel list wasn't built, so the live list was copied as it is")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["page", "live-page", "live-list"])
    parser.add_argument("dirs", nargs="+", type=Path)
    parser.add_argument("--live", required=True)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "meghsohor/meghtv"))
    args = parser.parse_args()
    live = args.live.rstrip("/")

    if args.mode == "live-list":
        keep_live_list(args.dirs[0], live)
        return
    if len(args.dirs) != 2:
        parser.error(f"{args.mode} takes WEB and SITE")
    web, site = args.dirs
    if args.mode == "page":
        build_page(web, site, live, args.repo)
    else:
        keep_live_page(web, site, live)


if __name__ == "__main__":
    main()
