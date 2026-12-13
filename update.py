#!/usr/bin/env python3
import argparse
import json
import os
import random
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error
from urllib.parse import urljoin, urlparse, urlunparse, unquote
from datetime import datetime, timezone

import parsel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(BASE_DIR, "output", "FaselHD")
DELTA_DIR = os.path.join(OUTPUT_DIR, ".delta")

SOURCE_TAG = "faselhd"

SECTIONS = [
    "fd-movies", "fd-series", "fd-anime", "fd-asian-series",
    "fd-asian-movies", "fd-hindi", "fd-anime-movies", "fd-tvshows",
]

# fd- key -> site path on fasel-hd.cam (prefix stripped)
SITE_PATHS = {s: s[3:] if s.startswith("fd-") else s for s in SECTIONS}

# The site moved: fasel-hd.cam/.co now 301 to faselhd.cc, which is the
# canonical host behind Cloudflare.
DEFAULT_BASE_URL = "https://www.faselhd.cc"

# A truncated UA (no Chrome/Safari tokens) is served a bot challenge.
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# Markers of a Cloudflare interstitial. A challenge page is not an empty
# listing: treating it as one is how 20 days of runs reported "no changes".
CHALLENGE_MARKERS = (
    "Just a moment",
    "_cf_chl_opt",
    "challenge-platform",
    "cf-challenge",
    "Attention Required",
    "cf_chl_",
)

# How far down a listing one run may look, and how many clean pages in a row
# are enough to call a section unchanged. The listing is not append-only: a
# re-upload moves an old title back to the top, so "stop at the first slug we
# know" silently cuts off everything newer below it.
MAX_SCAN_PAGES = 6
STOP_AFTER_CLEAN = 2


class PageBlocked(Exception):
    """The site answered with a bot challenge instead of the listing."""


class PageShapeChanged(Exception):
    """The page came back without the listing container we parse."""


def eprint(*args, **kwargs):
    print(*args, **kwargs, flush=True)


def looks_like_challenge(status, body):
    """True when this response is a bot challenge, not the real page."""
    if status in (403, 503):
        return True
    return any(marker in (body or "") for marker in CHALLENGE_MARKERS)


def load_db(section):
    path = os.path.join(OUTPUT_DIR, f"{section}.json")
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_db(section, data):
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    path = os.path.join(OUTPUT_DIR, f"{section}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    eprint(f"  wrote {len(data['items'])} items -> {path}")


def save_delta(section, items):
    if not items:
        return
    os.makedirs(DELTA_DIR, exist_ok=True)
    path = os.path.join(DELTA_DIR, f"{section}.json")
    payload = {"section": section, "items": items}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    eprint(f"  delta {len(items)} items -> {path}")


def _normalize_link(url, base_url=None):
    """Absolute link on the configured host, so the data does not depend on
    whichever mirror the listing happened to print."""
    base = (base_url or DEFAULT_BASE_URL).rstrip("/") + "/"
    absolute = urljoin(base, (url or "").strip())
    parsed = urlparse(absolute)
    host = urlparse(base).netloc
    return urlunparse(parsed._replace(scheme="https", netloc=host))


def _extract_slug(url):
    path = urlparse(url).path
    decoded = unquote(path)
    return decoded.rstrip("/").split("/")[-1]


def site_path(section):
    return SITE_PATHS.get(section, section)


# When set (--pages-dir), pages come from files a real browser session saved.
PAGES_DIR = None


def parse_listing(html, section, base_url=None):
    """Parse one listing page into items. The single place that knows the shape.

    Works on a full page or on just the #postList container, so a page saved
    from a real browser session parses exactly like a page fetched by urllib.
    Raises PageShapeChanged when the listing container is missing.
    """
    sel = parsel.Selector(text=html)
    containers = sel.css("#postList .postDiv")
    if not containers:
        raise PageShapeChanged(f"no #postList .postDiv in the {section} page")

    items = []
    for container in containers:
        anchor = container.css("a")
        if not anchor:
            continue
        img = anchor.css("img")
        if not img:
            continue
        name = img.attrib.get("alt", "").strip()
        img_url = img.attrib.get("data-src") or img.attrib.get("src", "")
        link = anchor.attrib.get("href", "")
        if not name or not img_url or not link:
            continue
        norm_link = _normalize_link(link, base_url)
        items.append({
            "section_key": section,
            "rank": 0,
            "slug": _extract_slug(norm_link),
            "name": name,
            "img": img_url.strip(),
            "link": norm_link,
        })
    return items


def fetch_page(section, page_num, base_url, retries=5, cookie_header=None, ua=None):
    """Fetch one listing page, or raise.

    A challenge, a shape change and a network error are all raised: only a
    page with no listing container at all (end of pagination) comes back empty.

    With PAGES_DIR set (--pages-dir) the page comes from a file a real browser
    session saved, and a missing file means "not fetched that deep", which ends
    the walk the same way the last page of a listing does.
    """
    if PAGES_DIR:
        path = os.path.join(PAGES_DIR, site_path(section), f"page-{page_num}.html")
        if not os.path.exists(path):
            return []
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return parse_listing(f.read(), section, base_url)

    url = f"{base_url}/{site_path(section)}/page/{page_num}"
    status = 0
    html = ""
    for attempt in range(1, retries + 1):
        try:
            headers = {"User-Agent": ua or UA}
            if cookie_header:
                headers["Cookie"] = cookie_header
            req = urllib.request.Request(url, headers=headers)
            resp = urllib.request.urlopen(req, timeout=30)
            status = resp.status
            html = resp.read().decode("utf-8", errors="replace")
            break
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace") if e.fp else ""
            if e.code == 429:
                wait = 2 ** attempt
                eprint(f"  [429] {section} p{page_num} rate limited, "
                       f"retry {attempt}/{retries} (wait {wait}s)")
                time.sleep(wait)
                continue
            if e.code == 404:
                return []
            if looks_like_challenge(e.code, body):
                raise PageBlocked(f"HTTP {e.code} bot challenge on {url}")
            raise PageShapeChanged(f"HTTP {e.code} on {url}")
        except urllib.error.URLError as e:
            raise PageShapeChanged(f"network error on {url}: {e.reason}")
    else:
        raise PageBlocked(f"HTTP 429 never cleared on {url}")

    if looks_like_challenge(status, html):
        raise PageBlocked(f"HTTP {status} bot challenge on {url}")

    return parse_listing(html, section, base_url)


def _run_spider(spider_name, section, max_pages, base_url, extra_settings=None):
    with tempfile.NamedTemporaryFile(suffix=".jl", delete=False, dir=BASE_DIR) as tmp:
        tmp_path = tmp.name

    args = [
        sys.executable, "-m", "scrapy", "crawl", spider_name,
        "-a", f"section={section}",
        "-a", f"max_pages={max_pages}",
        "-a", f"base_url={base_url}",
        "-o", tmp_path,
        "-s", "LOG_LEVEL=ERROR",
    ]
    if extra_settings:
        for k, v in extra_settings.items():
            args.extend(["-s", f"{k}={v}"])

    result = subprocess.run(args, cwd=BASE_DIR, capture_output=True, text=True)
    if result.returncode != 0:
        eprint(f"  spider {spider_name} failed: {result.stderr}")
        return []

    items = []
    if os.path.exists(tmp_path):
        with open(tmp_path, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    items.append(json.loads(line))
        os.unlink(tmp_path)
    return items


def _run_full_scrape(section, base_url):
    # Spider works with site keys; pipeline writes output/<site>.json,
    # then we move it to <root>/<fd-key>.json and rewrite key fields.
    site = site_path(section)
    items = _run_spider("faselhd", site, max_pages=9999, base_url=base_url,
                        extra_settings={"LOG_LEVEL": "ERROR"})
    pipeline_path = os.path.join(BASE_DIR, "output", f"{site}.json")
    if os.path.exists(pipeline_path):
        try:
            with open(pipeline_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            data["section"] = section
            for it in data.get("items", []):
                it["section_key"] = section
            save_db(section, data)
        finally:
            if os.path.exists(pipeline_path):
                os.remove(pipeline_path)
    return len(items)


def update_section(section, base_url, dry_run, cookie_header=None, ua=None):
    if PAGES_DIR and not os.path.exists(
            os.path.join(PAGES_DIR, site_path(section), "page-1.html")):
        return {"section": section, "status": "error",
                "reason": "no page saved for this section "
                          "(the browser fetch was blocked or failed)"}
    db = load_db(section)

    if db is None or not db.get("items"):
        if dry_run:
            try:
                items = fetch_page(section, 1, base_url,
                                   cookie_header=cookie_header, ua=ua)
            except (PageBlocked, PageShapeChanged) as e:
                return {"section": section, "status": "error", "reason": str(e)}
            return {"section": section, "status": "full_scrape_needed", "new_count": len(items)}
        count = _run_full_scrape(section, base_url)
        fresh = load_db(section)
        if fresh and fresh.get("items"):
            save_delta(section, fresh["items"])
        return {"section": section, "status": "full_scrape", "new_count": count}

    db_slugs = {item["slug"] for item in db["items"]}
    all_new_items = []
    seen = set()
    page = 1

    try:
        while page <= MAX_SCAN_PAGES:
            items = fetch_page(section, page, base_url,
                               cookie_header=cookie_header, ua=ua)
            if not items:
                break

            for item in items:
                if item["slug"] in db_slugs or item["slug"] in seen:
                    continue
                seen.add(item["slug"])
                all_new_items.append(item)

            # Nothing new in the top pages: the section is unchanged, and there
            # is no reason to walk further. Once anything is new, walk the whole
            # window, because a re-upload can push a new title below an old one.
            # With saved pages the walk costs nothing, so it always runs to the
            # deepest page the browser saved: a hole below the top two pages is
            # exactly what the early stop would hide.
            if not PAGES_DIR and not all_new_items and page >= STOP_AFTER_CLEAN:
                break

            page += 1
            time.sleep(1)
    except (PageBlocked, PageShapeChanged) as e:
        return {"section": section, "status": "error", "reason": str(e)}

    if not all_new_items:
        return {"section": section, "status": "no_changes"}

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    for i, item in enumerate(all_new_items):
        item["rank"] = i + 1
        item["added_at"] = timestamp

    for i, item in enumerate(db["items"]):
        item["rank"] = len(all_new_items) + i + 1

    db["items"] = all_new_items + db["items"]
    db["total"] = len(db["items"])
    db["scraped_at"] = timestamp

    if not dry_run:
        save_db(section, db)
        save_delta(section, all_new_items)

    return {"section": section, "status": "updated", "new_count": len(all_new_items)}


def write_log(results, elapsed):
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [f"Run: {timestamp} [{SOURCE_TAG}]"]
    total_new = 0
    changed_sections = []

    for r in results:
        sec = r["section"]
        if r["status"] == "updated":
            lines.append(f"[{sec:15s}] +{r['new_count']} -> new total")
            total_new += r["new_count"]
            changed_sections.append(sec)
        elif r["status"] == "no_changes":
            lines.append(f"[{sec:15s}] +0  -> skipped")
        elif r["status"] == "full_scrape":
            lines.append(f"[{sec:15s}] full scrape -> {r['new_count']} total")
            total_new += r["new_count"]
            changed_sections.append(sec)
        elif r["status"] == "full_scrape_needed":
            lines.append(f"[{sec:15s}] full scrape needed (~{r['new_count']} items)")
            total_new += r["new_count"]
        elif r["status"] == "error":
            # "FAILED:" is the token the report reads. Without it a blocked
            # scrape looks like a quiet run and nobody hears about it.
            lines.append(f"[{sec:15s}] FAILED: {r.get('reason', 'unknown error')}")
        else:
            lines.append(f"[{sec:15s}] ERROR: {r.get('reason', 'unknown')}")

    lines.append(f"Total new ({SOURCE_TAG}): {total_new} items across {len(changed_sections)} sections")
    lines.append(f"Duration ({SOURCE_TAG}): {elapsed:.0f}s")
    lines.append("")

    log_path = os.path.join(BASE_DIR, "update_log.txt")
    with open(log_path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    return changed_sections


def _cf_session(base_url):
    """Optional Cloudflare clearance, off unless FASELHD_CF=1.

    The bypass needs a real browser (patchright) on an egress Cloudflare will
    clear. When it is not available the scrape still runs plain, and a
    challenge then surfaces as a FAILED section instead of a silent skip.
    """
    if os.environ.get("FASELHD_CF", "").strip() not in ("1", "true", "yes"):
        return None
    try:
        import cf_bypass
        return cf_bypass.get_session(base_url)
    except Exception as e:  # noqa: BLE001
        eprint(f"  [cf] bypass unavailable: {e}")
        return None


def main():
    parser = argparse.ArgumentParser(description="FaselHD Phase 2 — Auto-Update")
    parser.add_argument("--section", type=str, default=None, help="Single section only")
    parser.add_argument("--base-url", type=str, default=None, help="Override base URL (for testing)")
    parser.add_argument("--dry-run", action="store_true", help="Scrape and compare only, no writes")
    parser.add_argument("--root", type=str, default=None, help="Output root dir (default: output/FaselHD)")
    parser.add_argument("--pages-dir", type=str, default=None,
                        help="Read saved listing pages from DIR/<site-path>/page-N.html "
                             "instead of the network (a real browser session fills it)")

    args = parser.parse_args()

    global OUTPUT_DIR, DELTA_DIR, PAGES_DIR
    if args.pages_dir:
        PAGES_DIR = args.pages_dir if os.path.isabs(args.pages_dir) \
            else os.path.join(BASE_DIR, args.pages_dir)
    if args.root:
        OUTPUT_DIR = args.root if os.path.isabs(args.root) else os.path.join(BASE_DIR, args.root)
        DELTA_DIR = os.path.join(OUTPUT_DIR, ".delta")

    base_url = args.base_url or DEFAULT_BASE_URL
    sections = [args.section] if args.section else SECTIONS

    session = _cf_session(base_url)
    cookie_header = session.get("cookie") if session else None
    session_ua = session.get("user_agent") if session else None

    start = time.time()
    results = []

    for i, sec in enumerate(sections):
        if i > 0:
            time.sleep(random.uniform(3, 6))
        r = update_section(sec, base_url=base_url, dry_run=args.dry_run,
                           cookie_header=cookie_header, ua=session_ua)
        results.append(r)
        status_icon = {"updated": "+", "no_changes": "=", "full_scrape": "*",
                       "full_scrape_needed": "?", "error": "!"}.get(r["status"], "?")
        extra = f"+{r['new_count']}" if r.get("new_count") else ""
        eprint(f"  [{status_icon}] {sec:15s} {r['status']:20s} {extra}")
        if r["status"] == "error":
            eprint(f"      {r.get('reason', '')}")

    elapsed = time.time() - start

    if not args.dry_run:
        try:
            changed = write_log(results, elapsed)
            if changed and not os.environ.get("SKIP_GITHUB_PUSH"):
                eprint(f"\n{len(changed)} sections changed -> committing via github_push.py")
                subprocess.run(
                    [sys.executable, "github_push.py", "--root", OUTPUT_DIR,
                     "--sections", ",".join(changed)],
                    cwd=BASE_DIR,
                )
        except Exception as e:
            with open(os.path.join(BASE_DIR, "update_log.txt"), "a", encoding="utf-8") as f:
                f.write(f"Run: {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} "
                        f"[{SOURCE_TAG}] FAILED: {e}\n\n")
            raise

    eprint(f"\nDone in {elapsed:.0f}s")


if __name__ == "__main__":
    main()
