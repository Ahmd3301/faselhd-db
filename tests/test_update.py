#!/usr/bin/env python3
"""FaselHD Phase 2 — 8 tests using unittest + mock server."""

import json
import os
import re
import subprocess
import sys
import threading
import time
import unittest
from urllib.request import urlopen, Request
from urllib.error import URLError
from http.client import HTTPException

# Pre-import mock_server so it's available in the daemon thread later
_script_dir = os.path.dirname(os.path.abspath(__file__))
if _script_dir not in sys.path:
    sys.path.insert(0, _script_dir)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_DIR = os.path.join(BASE_DIR, "output")
TEST_ROOT = os.path.join(BASE_DIR, "output", ".test-tmp")
MOCK_URL = "http://localhost:8765"
REAL_SECTION = "fd-tvshows"  # small section for dry-run test against real site
MOCK_SECTION = "fd-series"  # section used for mock server tests (site path: series)
SITE_SECTION = "series"  # site path on fasel-hd.cam behind the fd- key


def _start_mock():
    import mock_server
    mock_server.run_mock_server()


def _output_path(section):
    return os.path.join(TEST_ROOT, f"{section}.json")


def _backup(section):
    return False


def _restore(section):
    path = _output_path(section)
    if os.path.exists(path):
        os.remove(path)


def _delete(section):
    path = _output_path(section)
    if os.path.exists(path):
        os.remove(path)


def _scrape_mock_to_file(section, output_path):
    import tempfile

    tmp = tempfile.NamedTemporaryFile(
        suffix=".jl", delete=False, dir=BASE_DIR
    )
    tmp_path = tmp.name
    tmp.close()

    # Spider works with site keys; fd- keys map back for the mock section.
    spider_section = SITE_SECTION if section == MOCK_SECTION else section
    args = [
        sys.executable, "-m", "scrapy", "crawl", "faselhd_update",
        "-a", f"section={spider_section}",
        "-a", f"max_pages=3",
        "-a", f"base_url={MOCK_URL}",
        "-o", tmp_path,
        "-s", "LOG_LEVEL=ERROR",
    ]
    result = subprocess.run(args, cwd=BASE_DIR, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"Spider failed: {result.stderr}")

    items = []
    if os.path.exists(tmp_path):
        with open(tmp_path, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    items.append(json.loads(line))
        os.unlink(tmp_path)

    timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    data = {
        "section": section,
        "base_url": MOCK_URL,
        "scraped_at": timestamp,
        "total": len(items),
        "items": [
            {
                "rank": i + 1,
                "slug": it["slug"],
                "name": it["name"],
                "img": it["img"],
                "link": it["link"],
                "added_at": timestamp,
            }
            for i, it in enumerate(items)
        ],
    }
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return data


def _run_update(section, extra_args=None):
    args = [
        sys.executable, "update.py",
        "--section", section,
        "--base-url", MOCK_URL,
        "--root", TEST_ROOT,
    ]
    if extra_args:
        args.extend(extra_args)
    env = dict(os.environ, SKIP_GITHUB_PUSH="1")
    result = subprocess.run(args, cwd=BASE_DIR, capture_output=True, text=True, env=env)
    return result


def _site_section(section):
    return SITE_SECTION if section == MOCK_SECTION else section


def _admin_inject(section, count):
    url = f"{MOCK_URL}/admin/inject?section={_site_section(section)}&count={count}"
    req = Request(url, method="POST")
    resp = urlopen(req)
    return json.loads(resp.read())


def _admin_reset(section=None):
    sec = _site_section(section) if section else None
    qs = f"?section={sec}" if sec else ""
    url = f"{MOCK_URL}/admin/reset{qs}"
    req = Request(url, method="POST")
    urlopen(req)


class MockOutputManager:
    """Context manager to save/restore a section's output file around a test."""

    def __init__(self, section):
        self.section = section
        self.had_backup = False

    def __enter__(self):
        self.had_backup = _backup(self.section)
        return self

    def __exit__(self, *args):
        _delete(self.section)
        if self.had_backup:
            _restore(self.section)


class TestPhase2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock_thread = threading.Thread(target=_start_mock, daemon=True)
        cls.mock_thread.start()
        time.sleep(0.3)

    # ----------------------------------------------------------------
    # TEST 1: Mock server reachable
    # ----------------------------------------------------------------
    def test_1_mock_reachable(self):
        for attempt in range(10):
            try:
                resp = urlopen(f"{MOCK_URL}/{SITE_SECTION}/page/1", timeout=2)
                break
            except Exception:
                if attempt == 9:
                    raise
                time.sleep(1)
        self.assertEqual(resp.status, 200)
        html = resp.read().decode("utf-8")
        self.assertIn('<div id="postList">', html)
        self.assertEqual(html.count("postDiv"), 24)

    # ----------------------------------------------------------------
    # TEST 2: Mock server 404 on nonexistent page
    # ----------------------------------------------------------------
    def test_2_mock_404_last_page(self):
        try:
            urlopen(f"{MOCK_URL}/{SITE_SECTION}/page/4")
            self.fail("Expected 404")
        except HTTPException as e:
            self.assertEqual(e.code, 404)
        except URLError as e:
            self.assertEqual(getattr(e, 'code', None), 404)

    # ----------------------------------------------------------------
    # TEST 3: Full scrape on mock server
    # ----------------------------------------------------------------
    def test_3_full_scrape_on_mock(self):
        _admin_reset(MOCK_SECTION)
        with MockOutputManager(MOCK_SECTION):
            data = _scrape_mock_to_file(MOCK_SECTION, _output_path(MOCK_SECTION))
            self.assertEqual(data["total"], 72)
            self.assertEqual(data["items"][0]["rank"], 1)
            self.assertEqual(data["items"][-1]["rank"], 72)
            slugs = [it["slug"] for it in data["items"]]
            self.assertEqual(len(slugs), len(set(slugs)), "slugs must be unique")

    # ----------------------------------------------------------------
    # TEST 4: Update detects injected items
    # ----------------------------------------------------------------
    def test_4_update_detects_injected_items(self):
        _admin_reset(MOCK_SECTION)
        with MockOutputManager(MOCK_SECTION):
            _scrape_mock_to_file(MOCK_SECTION, _output_path(MOCK_SECTION))
            _admin_inject(MOCK_SECTION, 5)

            result = _run_update(MOCK_SECTION)
            self.assertEqual(result.returncode, 0)

            with open(_output_path(MOCK_SECTION), "r") as f:
                data = json.load(f)
            self.assertEqual(data["total"], 77)
            for i in range(5):
                self.assertIn("NEW", data["items"][i]["slug"])
            self.assertIn("scraped_at", data)

    # ----------------------------------------------------------------
    # TEST 5: Update detects full page of new items
    # ----------------------------------------------------------------
    def test_5_update_detects_full_page(self):
        _admin_reset(MOCK_SECTION)
        with MockOutputManager(MOCK_SECTION):
            _scrape_mock_to_file(MOCK_SECTION, _output_path(MOCK_SECTION))
            _admin_inject(MOCK_SECTION, 24)

            result = _run_update(MOCK_SECTION)
            self.assertEqual(result.returncode, 0)

            with open(_output_path(MOCK_SECTION), "r") as f:
                data = json.load(f)
            self.assertEqual(data["total"], 96)

    # ----------------------------------------------------------------
    # TEST 6: Update skips unchanged section
    # ----------------------------------------------------------------
    def test_6_update_skips_unchanged(self):
        _admin_reset(MOCK_SECTION)
        with MockOutputManager(MOCK_SECTION):
            _scrape_mock_to_file(MOCK_SECTION, _output_path(MOCK_SECTION))
            with open(_output_path(MOCK_SECTION), "r") as f:
                before = json.load(f)

            result = _run_update(MOCK_SECTION)
            self.assertEqual(result.returncode, 0)

            with open(_output_path(MOCK_SECTION), "r") as f:
                after = json.load(f)
            self.assertEqual(before["total"], after["total"])
            self.assertEqual(before["scraped_at"], after["scraped_at"])
            self.assertIn("no_changes", result.stdout.lower())

    # ----------------------------------------------------------------
    # TEST 7: Dry-run against real site
    # ----------------------------------------------------------------
    def test_7_dry_run_real_site(self):
        # Use real site data — backup mock-free section.
        # The live site sits behind a Cloudflare challenge: from a datacenter IP
        # the honest outcome is "error" with a reason, never a silent
        # "no_changes". Any of the three outcomes is fine, silence is not.
        had = _backup(REAL_SECTION)
        try:
            result = subprocess.run(
                [sys.executable, "update.py", "--section", REAL_SECTION, "--dry-run"],
                cwd=BASE_DIR, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0)
            out = result.stdout.lower()
            self.assertTrue(
                "no_changes" in out or
                "full_scrape_needed" in out or
                "error" in out
            )
            if "error" in out:
                self.assertIn("challenge", out)
        finally:
            _delete(REAL_SECTION)
            if had:
                _restore(REAL_SECTION)

    # ----------------------------------------------------------------
    # TEST 8: github_push.py dry-run
    # ----------------------------------------------------------------
    def test_8_github_push_dry_run(self):
        result = subprocess.run(
            [sys.executable, "github_push.py", "--dry-run",
             "--root", "output/FaselHD", "--sections", "fd-series"],
            cwd=BASE_DIR, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("[DRY-RUN]", result.stdout)


    # ----------------------------------------------------------------
    # TEST 9: TopCinma clean_title (name-only, port of bot.js cleanTitle)
    # ----------------------------------------------------------------
    def test_9_topcinma_clean_title(self):
        try:
            sys.path.insert(0, BASE_DIR)
            from topcinma_update import clean_title
        except ImportError:
            self.skipTest("parsel not installed")
        self.assertEqual(clean_title("فيلم The Gorge مترجم اون لاين"), "The Gorge")
        self.assertEqual(clean_title("<b>مسلسل</b> Silo الموسم الأول مترجمة"), "Silo الموسم الأول")
        self.assertEqual(clean_title("فيلم Dune مترجم"), "Dune")

    # ----------------------------------------------------------------
    # TEST 9b: pick_poster drops placeholders (bot.js cover.jpg rule)
    # ----------------------------------------------------------------
    def test_9b_topcinma_pick_poster(self):
        try:
            sys.path.insert(0, BASE_DIR)
            from topcinma_update import pick_poster
        except ImportError:
            self.skipTest("parsel not installed")
        self.assertEqual(pick_poster("https://x.com/p/abc.jpg"), "https://x.com/p/abc.jpg")
        self.assertEqual(pick_poster("https://x.com/cover.jpg"), "")
        self.assertEqual(pick_poster(""), "")
        self.assertEqual(pick_poster(None), "")

    # ----------------------------------------------------------------
    # TEST 11: Ostora AES round-trip (no network — encrypt then decrypt)
    # ----------------------------------------------------------------
    def test_11_ostora_decrypt(self):
        sys.path.insert(0, BASE_DIR)
        import base64
        import json as _json
        from ostora_update import decrypt_aes, AES_KEY, AES_IV
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        payload = _json.dumps({"data": {"items": [{"id": 7}]}}).encode()
        pad = 16 - len(payload) % 16
        enc = Cipher(algorithms.AES(AES_KEY), modes.CBC(AES_IV)).encryptor()
        blob = base64.b64encode(enc.update(payload + bytes([pad]) * pad) + enc.finalize()).decode()
        out = decrypt_aes(blob)
        self.assertEqual(out["data"]["items"][0]["id"], 7)

    # ----------------------------------------------------------------
    # TEST 12: Ostora set-diff keeps stored order under API reshuffle
    # ----------------------------------------------------------------
    def test_12_ostora_setdiff(self):
        sys.path.insert(0, BASE_DIR)
        from ostora_update import compute_new_order, reorder_drift
        stored = ["1", "2", "3"]
        fetched = ["3", "1", "9", "2", "8"]  # reshuffled + 2 brand-new
        self.assertEqual(compute_new_order(stored, fetched), ["9", "8"])
        pos = {s: i for i, s in enumerate(fetched)}
        self.assertGreater(reorder_drift(stored, pos), 0.0)
        self.assertEqual(reorder_drift(["1", "2"], {"1": 0, "2": 1}), 0.0)

    # ----------------------------------------------------------------
    # TEST 20: state keeps streaks and day totals across runs
    # ----------------------------------------------------------------
    def test_20_report_state_streaks(self):
        sys.path.insert(0, BASE_DIR)
        import report_state as rs
        state = rs.empty_state("2026-12-13")
        run = {"at": "2026-12-13T13:31:09Z", "num": 1,
               "sites": {"faselhd": {"failed": False, "new": 0},
                         "topcinma": {"failed": True, "new": 0},
                         "ostora": {"failed": False, "new": 0},
                         "krmzy": {"failed": False, "new": 0}}}
        rs.update_state(state, run)
        self.assertEqual(state["streaks"]["topcinma"], 1)
        run2 = dict(run, at="2026-12-13T14:01:09Z",
                    sites={"faselhd": {"failed": False, "new": 3},
                           "topcinma": {"failed": True, "new": 0},
                           "ostora": {"failed": False, "new": 9},
                           "krmzy": {"failed": False, "new": 0}})
        rs.update_state(state, run2)
        self.assertEqual(state["streaks"]["topcinma"], 2)
        self.assertEqual(state["day"]["runs"], 2)
        self.assertEqual(state["day"]["failed_runs"], 2)
        self.assertEqual(state["day"]["new_total"], 12)
        self.assertEqual(state["day"]["per_site"]["ostora"]["new"], 9)
        self.assertEqual(state["day"]["longest_streak"], {"site": "topcinma", "count": 2})
        # a good run clears the streak
        rs.update_state(state, {"at": "2026-12-13T14:31:09Z", "num": 3,
                                "sites": {"topcinma": {"failed": False, "new": 0}}})
        self.assertEqual(state["streaks"]["topcinma"], 0)
        self.assertEqual(state["day"]["longest_streak"]["count"], 2)
        # the day rolls over at Cairo midnight (22:00 UTC in winter)
        rs.update_state(state, {"at": "2026-12-13T22:01:09Z", "num": 4,
                                "sites": {"faselhd": {"failed": False, "new": 1}}})
        self.assertEqual(state["day"]["date"], "2026-12-14")
        self.assertEqual(state["day"]["runs"], 1)
        self.assertEqual(state["day"]["new_total"], 1)
        self.assertEqual(state["streaks"]["topcinma"], 0)

    # ----------------------------------------------------------------
    # TEST 28: a challenge page is an error, not an empty listing
    # ----------------------------------------------------------------
    def test_28_challenge_is_not_an_empty_listing(self):
        sys.path.insert(0, BASE_DIR)
        import update as up

        self.assertTrue(up.looks_like_challenge(403, ""))
        self.assertTrue(up.looks_like_challenge(503, ""))
        self.assertTrue(up.looks_like_challenge(200, "<title>Just a moment...</title>"))
        self.assertTrue(up.looks_like_challenge(200, "window._cf_chl_opt = {}"))
        self.assertTrue(up.looks_like_challenge(200, "Attention Required! | Cloudflare"))
        self.assertFalse(up.looks_like_challenge(200, "<div id='postList'></div>"))

    # ----------------------------------------------------------------
    # TEST 29: a blocked section is written to the log as FAILED
    # ----------------------------------------------------------------
    def test_29_blocked_section_reports_failed(self):
        sys.path.insert(0, BASE_DIR)
        import update as up

        log_path = os.path.join(BASE_DIR, "update_log.txt")
        before = ""
        if os.path.exists(log_path):
            with open(log_path, encoding="utf-8") as f:
                before = f.read()
        try:
            up.write_log([{"section": "fd-series", "status": "error",
                           "reason": "HTTP 403 bot challenge on /series/page/1"}], 3.0)
            with open(log_path, encoding="utf-8") as f:
                after = f.read()
            self.assertIn("FAILED:", after[len(before):])
            self.assertIn("bot challenge", after[len(before):])
        finally:
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(before)

    # ----------------------------------------------------------------
    # TEST 30: a saved browser page parses with the same shape as a fetched one
    # ----------------------------------------------------------------
    def test_30_parse_listing_from_saved_page(self):
        sys.path.insert(0, BASE_DIR)
        import update as up

        html = '''<div id="postList">
          <div class="postDiv"><a href="/seasons/%D9%85%D8%B3%D9%84%D8%B3%D9%84-alpha">
            <img alt="\u0645\u0633\u0644\u0633\u0644 Alpha" data-src="https://static.faselhdcdn.com/a.jpg"></a></div>
          <div class="postDiv"><a href="https://www.faselhd.cc/seasons/%D9%85%D8%B3%D9%84%D8%B3%D9%84-beta">
            <img alt="\u0645\u0633\u0644\u0633\u0644 Beta" src="https://static.faselhdcdn.com/b.jpg"></a></div>
        </div>'''
        items = up.parse_listing(html, "fd-series", "https://www.faselhd.cc")
        self.assertEqual(len(items), 2)
        self.assertEqual(set(items[0]), {"section_key", "rank", "slug", "name", "img", "link"})
        self.assertEqual(items[0]["slug"], "\u0645\u0633\u0644\u0633\u0644-alpha")
        self.assertEqual(items[1]["link"],
                         "https://www.faselhd.cc/seasons/%D9%85%D8%B3%D9%84%D8%B3%D9%84-beta")
        with self.assertRaises(up.PageShapeChanged):
            up.parse_listing("<html><body>nothing</body></html>", "fd-series")

    # ----------------------------------------------------------------
    # TEST 31: a section with no saved page is an error, not "no changes"
    # ----------------------------------------------------------------
    def test_31_missing_saved_page_is_an_error(self):
        sys.path.insert(0, BASE_DIR)
        import update as up

        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            up.PAGES_DIR = tmp
            try:
                result = up.update_section("fd-series", "https://www.faselhd.cc", True)
            finally:
                up.PAGES_DIR = None
        self.assertEqual(result["status"], "error")
        self.assertIn("browser fetch", result["reason"])

    # ----------------------------------------------------------------
    # TEST 32: FaselHD alerts fire once, then daily, then on recovery
    # ----------------------------------------------------------------
    def test_32_alert_transitions(self):
        sys.path.insert(0, BASE_DIR)
        import faselhd_alert as fa
        from datetime import datetime, timedelta, timezone

        t0 = datetime(2026, 12, 13, 18, 0, tzinfo=timezone.utc)
        ok = {"status": "ok", "since": None, "last_alert": None,
              "last_ok": "2026-12-13T17:30:00Z"}
        start = fa.decide(ok, "failed", "HTTP 403 bot challenge", 0, t0)
        self.assertIn("refresh failed", start)
        self.assertIn("HTTP 403", start)
        self.assertIn("once a day", start)

        failing = {"status": "failed", "since": "2026-12-13T18:00:00Z",
                   "last_alert": "2026-12-13T18:00:00Z",
                   "last_ok": "2026-12-13T17:30:00Z"}
        self.assertIsNone(fa.decide(failing, "failed", "HTTP 403", 0,
                                    t0 + timedelta(hours=6)))
        daily = fa.decide(failing, "failed", "HTTP 403", 0,
                          t0 + timedelta(hours=25))
        self.assertIn("still failing after 25 hours", daily)

        back = fa.decide(failing, "ok", "", 12, t0 + timedelta(hours=2))
        self.assertIn("working again", back)
        self.assertIn("12 new titles", back)
        self.assertIsNone(fa.decide(ok, "ok", "", 0, t0))

        # the alert text is plain English with no glyphs the report forbids
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        for msg in (start, daily, back):
            self.assertEqual([c for c in msg if tn.is_glyph(c)], [])

    # ----------------------------------------------------------------
    # TEST 33: one digest per Cairo day, whichever trigger asks for it
    # ----------------------------------------------------------------
    def test_33_digest_sends_once_a_day(self):
        sys.path.insert(0, BASE_DIR)
        import report_state as rs

        state = rs.empty_state("2026-12-13")
        self.assertFalse(rs.digest_already_sent(state))
        rs.mark_digest_sent(state)
        self.assertTrue(rs.digest_already_sent(state))
        self.assertEqual(state["day"]["digest_sent"], "2026-12-13")
        state["day"] = rs._day_block("2026-12-14")
        self.assertFalse(rs.digest_already_sent(state))


if __name__ == "__main__":
    unittest.main(verbosity=2)
