#!/usr/bin/env python3
"""Validate host robots.txt, personal + PACE XML sitemaps, and key HTML/Scholar metadata."""

from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

HOST = "https://mahmoudsajjadi.github.io"
ROBOTS_URL = f"{HOST}/robots.txt"
PERSONAL_SITEMAP = f"{HOST}/sitemap.xml"
PACE_SITEMAP = f"{HOST}/pace/sitemap.xml"
INDEXNOW_KEY = "25a1b920a0c11be947cc6"
INDEXNOW_KEY_URL = f"{HOST}/{INDEXNOW_KEY}.txt"
SM_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def fetch(url: str, timeout: int = 20, retries: int = 2) -> tuple[int, str, dict[str, str], bytes]:
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "PACE-Site-Validator/1.0 (+https://mahmoudsajjadi.github.io/pace/)",
                    "Accept-Encoding": "gzip",
                    "Cache-Control": "no-cache",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                return resp.status, resp.url, dict(resp.headers), raw
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Failed to fetch {url}: {last_exc}")


def check_robots(errors: list[str]) -> dict:
    status, final, _, raw = fetch(ROBOTS_URL)
    body = raw.decode("utf-8", errors="replace")
    has_personal = PERSONAL_SITEMAP in body
    has_pace = PACE_SITEMAP in body
    if status != 200:
        errors.append(f"robots.txt returned HTTP {status}")
    if not has_personal:
        errors.append(f"robots.txt missing {PERSONAL_SITEMAP}")
    if not has_pace:
        errors.append(f"robots.txt missing {PACE_SITEMAP}")
    return {
        "url": ROBOTS_URL,
        "final": final,
        "status": status,
        "has_personal_sitemap": has_personal,
        "has_pace_sitemap": has_pace,
    }


def check_sitemap(url: str, expected_prefix: str, errors: list[str]) -> dict:
    status, final, hdrs, raw = fetch(url)
    if status != 200:
        errors.append(f"Sitemap {url} returned HTTP {status}")
        return {"url": url, "status": status, "urls": []}
    try:
        root = ET.fromstring(raw.decode("utf-8"))
    except ET.ParseError as exc:
        errors.append(f"Sitemap {url} invalid XML: {exc}")
        return {"url": url, "status": status, "urls": []}

    locs = [el.text.strip() for el in root.findall("sm:url/sm:loc", SM_NS) if el.text]
    if not locs:
        errors.append(f"Sitemap {url} contains zero <loc> entries")
    if len(locs) != len(set(locs)):
        errors.append(f"Sitemap {url} contains duplicate URLs")
    for loc in locs:
        if not loc.startswith(expected_prefix):
            errors.append(f"Sitemap {url} has out-of-scope URL: {loc}")
    return {
        "url": url,
        "final": final,
        "status": status,
        "content_type": hdrs.get("Content-Type"),
        "url_count": len(locs),
        "urls": locs,
    }


def check_html_page(url: str, require_scholar: bool, errors: list[str]) -> dict:
    status, final, hdrs, raw = fetch(url)
    html = raw.decode("utf-8", errors="replace")
    title = re.findall(r"<title>(.*?)</title>", html, re.S | re.I)
    desc = re.findall(r'<meta\b[^>]*name=["\']description["\'][^>]*content=["\'](.*?)["\']', html, re.S | re.I)
    canon = re.findall(r'<link\b[^>]*rel=["\']canonical["\'][^>]*href=["\'](.*?)["\']', html, re.S | re.I)
    noindex = bool(re.search(r'<meta\b[^>]*name=["\']robots["\'][^>]*noindex', html, re.I))
    x_robots = hdrs.get("X-Robots-Tag", "")
    has_scholar = bool(re.search(r'name=["\']citation_title["\']', html, re.I))

    if status != 200:
        errors.append(f"{url}: HTTP {status}")
    if final != url:
        errors.append(f"{url}: redirected to {final}")
    if noindex or "noindex" in x_robots.lower():
        errors.append(f"{url}: unexpected noindex directive")
    if not title or not title[0].strip():
        errors.append(f"{url}: missing <title>")
    if not desc or not desc[0].strip():
        errors.append(f"{url}: missing meta description")
    if len(canon) != 1 or canon[0].strip() != url:
        errors.append(f"{url}: canonical mismatch ({canon})")
    if require_scholar and not has_scholar:
        errors.append(f"{url}: missing citation_title Highwire meta tag")

    return {
        "url": url,
        "status": status,
        "title": title[0].strip() if title else None,
        "canonical_ok": len(canon) == 1 and canon[0].strip() == url,
        "has_scholar_meta": has_scholar,
        "noindex": noindex,
    }


def submit_indexnow(urls: list[str], errors: list[str]) -> dict:
    k_status, _, _, k_raw = fetch(INDEXNOW_KEY_URL)
    if k_status != 200 or INDEXNOW_KEY not in k_raw.decode("utf-8", errors="replace"):
        msg = f"IndexNow key file verification failed at {INDEXNOW_KEY_URL} (HTTP {k_status})"
        errors.append(msg)
        return {"submitted": False, "error": msg}

    payload = {
        "host": "mahmoudsajjadi.github.io",
        "key": INDEXNOW_KEY,
        "keyLocation": INDEXNOW_KEY_URL,
        "urlList": urls,
    }
    req = urllib.request.Request(
        "https://api.indexnow.org/indexnow",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return {"submitted": True, "status": resp.status, "url_count": len(urls)}
    except urllib.error.HTTPError as exc:
        msg = f"IndexNow HTTP error {exc.code}: {exc.reason}"
        errors.append(msg)
        return {"submitted": False, "status": exc.code, "error": msg}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="site-seo-report.json", help="Output JSON report path")
    parser.add_argument("--submit-indexnow", action="store_true", help="Explicitly submit discovered HTML URLs to IndexNow")
    args = parser.parse_args()

    errors: list[str] = []
    report: dict = {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "robots": check_robots(errors),
        "sitemaps": {
            "personal": check_sitemap(PERSONAL_SITEMAP, f"{HOST}/", errors),
            "pace": check_sitemap(PACE_SITEMAP, f"{HOST}/pace/", errors),
        },
        "pages": [],
        "indexnow": None,
        "errors": errors,
    }

    pace_html = [
        u for u in report["sitemaps"]["pace"].get("urls", [])
        if u.endswith("/") or u.endswith(".html")
    ]
    for url in pace_html:
        report["pages"].append(check_html_page(url, require_scholar=(url == f"{HOST}/pace/"), errors=errors))

    if args.submit_indexnow and not errors:
        report["indexnow"] = submit_indexnow([f"{HOST}/"] + pace_html, errors)

    Path(args.out).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if errors:
        print(f"Site SEO verification FAILED ({len(errors)} error(s)):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(
        f"Site SEO verification PASSED (robots.txt, 2 sitemaps, {len(report['pages'])} PACE HTML pages verified)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
