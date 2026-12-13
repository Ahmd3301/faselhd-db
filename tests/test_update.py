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


def titles_on(module):
    """Turn SHOW_TITLES on for one test: the report ships English-only."""
    class _Ctx:
        def __enter__(self):
            self.old = module.SHOW_TITLES
            module.SHOW_TITLES = True

        def __exit__(self, *args):
            module.SHOW_TITLES = self.old
    return _Ctx()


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
        # Use real site data — backup mock-free section
        had = _backup(REAL_SECTION)
        try:
            result = subprocess.run(
                [sys.executable, "update.py", "--section", REAL_SECTION, "--dry-run"],
                cwd=BASE_DIR, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0)
            self.assertTrue(
                "no_changes" in result.stdout.lower() or
                "full_scrape_needed" in result.stdout.lower()
            )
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
    # TEST 10: Dual-source telegram report renders both blocks + total
    # ----------------------------------------------------------------
    def test_10_notify_dual_source(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        blocks = {
            "faselhd": {"run_time": "2026-09-17T14:46:56Z",
                        "updated": [("fd-series", 4), ("fd-movies", 2)],
                        "skipped": ["fd-anime"], "total_new": 6,
                        "changed": 2, "duration": "48s",
                        "failed": None, "full": False},
            "topcinma": {"run_time": "2026-09-17T14:47:50Z",
                         "updated": [("tc-movies-foreign", 3)],
                         "skipped": ["tc-series-anime"], "total_new": 3,
                         "changed": 1, "duration": "41s",
                         "failed": None, "full": False},
        }
        msg = tn.build_message(2169, blocks)
        self.assertIn("Auto Update Report #2169", msg)
        self.assertIn("FaselHD", msg)
        self.assertIn("TopCinma", msg)
        self.assertIn("Total: +9 new", msg)
        self.assertIn("fd-series", msg)
        self.assertIn("tc-movies-foreign", msg)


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
    # TEST 13: Triple-source report renders Ostora block + triple total
    # ----------------------------------------------------------------
    def test_13_notify_triple_source(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        blocks = {
            "faselhd": {"run_time": "2026-09-18T14:46:56Z", "updated": [("fd-series", 4)],
                        "skipped": [], "total_new": 4, "changed": 1,
                        "duration": "48s", "failed": None, "full": False},
            "topcinma": {"run_time": "2026-09-18T14:47:50Z", "updated": [],
                         "skipped": ["tc-series-anime"], "total_new": 0,
                         "changed": 0, "duration": "41s", "failed": None, "full": False},
            "ostora": {"run_time": "2026-09-18T14:48:10Z",
                       "updated": [("os-rn-series", 3)], "skipped": ["os-ar-series"],
                       "total_new": 3, "changed": 1, "duration": "12s",
                       "failed": None, "full": False},
        }
        msg = tn.build_message(2175, blocks)
        self.assertIn("Ostora", msg)
        self.assertIn("os-rn-series", msg)
        self.assertIn("Total: +7 new", msg)
        self.assertIn("FaselHD 4 + TopCinma 0 + Ostora 3", msg)

    # ----------------------------------------------------------------
    # TEST 14: the run decides its own shape
    # ----------------------------------------------------------------
    def _infos(self, **overrides):
        base = {}
        for tag in ("faselhd", "topcinma", "ostora", "krmzy"):
            base[tag] = {"run_time": "2026-12-13T13:31:09Z", "updated": [],
                         "skipped": ["x"], "total_new": 0, "changed": 0,
                         "duration": "30s", "failed": None, "full": False}
        for tag, patch in overrides.items():
            base[tag].update(patch)
        return base

    def test_14_notify_decides_shape(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn

        self.assertEqual(tn.decide(self._infos()), "silent")
        self.assertEqual(tn.decide(self._infos(faselhd={"total_new": 3})), "new")
        self.assertEqual(
            tn.decide(self._infos(topcinma={"failed": "HTTP 522"})), "failure")
        # one failure plus new items elsewhere still leads with the failure
        self.assertEqual(
            tn.decide(self._infos(topcinma={"failed": "HTTP 522"},
                                  faselhd={"total_new": 2})), "failure")
        # two failures, or a failure next to new items on two sites: table
        self.assertEqual(
            tn.decide(self._infos(topcinma={"failed": "HTTP 522"},
                                  ostora={"failed": "timeout"})), "table")
        self.assertEqual(
            tn.decide(self._infos(topcinma={"failed": "HTTP 522"},
                                  faselhd={"total_new": 2},
                                  ostora={"total_new": 5})), "table")

    # ----------------------------------------------------------------
    # TEST 15: the "new" message is a headline, counts and titles
    # ----------------------------------------------------------------
    def test_15_notify_new_shape(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        infos = self._infos(faselhd={"total_new": 3}, ostora={"total_new": 9})
        titles = [f"Title {i}" for i in range(1, 15)]
        with titles_on(tn):
            payload = tn.build_report("new", infos, titles, {}, "https://example.com/run")
        tn.validate_rich_message(payload)

        blocks = payload["blocks"]
        self.assertEqual(tn.plain_text(blocks[0]["text"]), "13:31 UTC - 12 new items")
        self.assertEqual(tn.plain_text(blocks[1]["text"]), "FaselHD 3 - Ostora 9")
        numbered = [tn.plain_text(b["text"]) for b in blocks
                    if re.match(r"^\d+\. ", tn.plain_text(b["text"]))]
        self.assertEqual(len(numbered), tn.TITLE_CAP)
        self.assertTrue(numbered[0].startswith("1. Title 1"))
        self.assertIn(f"+{14 - tn.TITLE_CAP} more", tn.plain_text(blocks[-2]["text"]))
        self.assertEqual(blocks[-1]["type"], "footer")
        self.assertIn("run log", json.dumps(blocks[-1], ensure_ascii=False))

    # ----------------------------------------------------------------
    # TEST 16: the failure message leads with the failure and its streak
    # ----------------------------------------------------------------
    def test_16_notify_failure_shape(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        infos = self._infos(topcinma={"failed": "HTTP 522 from topcinma.com"},
                            faselhd={"total_new": 2})
        payload = tn.build_report("failure", infos, ["A", "B"],
                                  {"topcinma": 2}, "")
        tn.validate_rich_message(payload)
        text = tn.render_rich_preview(payload)
        self.assertIn("13:31 UTC - TopCinma failed", text)
        self.assertIn("Reason: HTTP 522 from topcinma.com", text)
        self.assertIn("2nd failure in a row", text)
        self.assertIn("2 new items", text)
        self.assertLess(text.index("failed"), text.index("2 new items"))
        # a first failure reads differently from a streak
        first = tn.build_report("failure", infos, ["A", "B"], {"topcinma": 1}, "")
        self.assertIn("First failure", tn.render_rich_preview(first))

    # ----------------------------------------------------------------
    # TEST 17: the mixed message uses the table, no time column, no glyphs
    # ----------------------------------------------------------------
    def test_17_notify_table_shape(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        infos = self._infos(topcinma={"failed": "HTTP 522"},
                            ostora={"failed": "timeout after 30s"},
                            faselhd={"total_new": 4}, krmzy={"total_new": 6})
        payload = tn.build_report("table", infos, ["A", "B"], {"topcinma": 2}, "")
        tn.validate_rich_message(payload)
        table = next(b for b in payload["blocks"] if b["type"] == "table")
        self.assertEqual(len(table["cells"][0]), len(tn.TABLE_COLUMNS))
        self.assertEqual([tn.plain_text(c["text"]) for c in table["cells"][0]],
                         ["Site", "Status", "New"])
        self.assertEqual(len(table["cells"]), 1 + len(tn.SOURCES))
        # row 0 is the header and the only header row: he tried marking data
        # rows as headers for the darker fill and rejected it
        self.assertEqual([bool(c.get("is_header")) for c in table["cells"][0]],
                         [True, True, True])
        for row in table["cells"][1:]:
            self.assertEqual([bool(c.get("is_header")) for c in row],
                             [False, False, False])
            self.assertNotIn("is_header", json.dumps(row))
        # every cell centred, header and data alike
        self.assertEqual([c.get("align") for c in table["cells"][0]],
                         ["center", "center", "center"])
        for row in table["cells"][1:]:
            self.assertEqual([c.get("align") for c in row],
                             ["center", "center", "center"])
        # the preview centres Status and never invents a fourth column
        preview = tn.render_rich_preview(payload)
        self.assertIn("Status", preview)
        self.assertNotIn("<- header row", preview)
        self.assertEqual(tn.glyph_violations(payload), [])
        # no collapsed details block, no skipped slugs in the message
        self.assertFalse(any(b["type"] == "details" for b in payload["blocks"]))
        self.assertNotIn("skipped", tn.render_rich_preview(payload))
        # striped, bordered and compact are asked for; Telegram picks the shades
        self.assertTrue(table["is_striped"])
        self.assertTrue(table["is_bordered"])
        self.assertTrue(table["is_compact"])
        # the caption only appears when a site has no data
        self.assertNotIn("caption", table)
        payload2 = tn.build_report("table", self._infos(
            topcinma={"failed": "HTTP 522"}, ostora={"failed": "timeout"},
            krmzy={}), {}, {}, "")
        table2 = next(b for b in payload2["blocks"] if b["type"] == "table")
        self.assertNotIn("caption", table2)

    # ----------------------------------------------------------------
    # TEST 18: no emoji, and only scraped titles may be non-ASCII
    # ----------------------------------------------------------------
    def test_18_notify_no_glyphs(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        infos = self._infos(faselhd={"total_new": 3}, ostora={"total_new": 9})
        payload = tn.build_report("new", infos, ["Plain title"] * 3, {}, "")
        self.assertEqual(tn.non_ascii_strings(payload), [])
        self.assertEqual(tn.glyph_violations(payload), [])

        with titles_on(tn):
            # a real title with a glyph and Arabic text: glyph stripped, words kept
            payload = tn.build_report("new", infos, ["انمي Magical★Explorer"], {}, "")
            self.assertEqual(tn.glyph_violations(payload), [])
            self.assertIn("Magical", tn.render_rich_preview(payload))
            self.assertNotIn("\u2605", tn.render_rich_preview(payload))
            # every string the report writes itself stays ASCII even then
            chrome = [s for s in tn.iter_strings(payload)
                      if not re.match(r"^\d+\. ", s)]
            self.assertEqual([s for s in chrome if not s.isascii()], [])

    # ----------------------------------------------------------------
    # TEST 19: digest shapes, busy and clean
    # ----------------------------------------------------------------
    def test_19_notify_digest(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        busy = {"day": {"date": "2026-12-13", "runs": 37, "failed_runs": 2,
                        "new_total": 34,
                        "per_site": {"faselhd": {"new": 7, "failed": 0},
                                     "topcinma": {"new": 21, "failed": 2},
                                     "ostora": {"new": 6, "failed": 0},
                                     "krmzy": {"new": 0, "failed": 0}},
                        "longest_streak": {"site": "topcinma", "count": 2}}}
        payload = tn.build_digest(busy, "https://example.com/run")
        tn.validate_rich_message(payload)
        text = tn.render_rich_preview(payload)
        self.assertIn("Daily Digest - Sun, 13 Dec 2026", text)
        self.assertIn("34 new items across 37 runs", text)
        self.assertIn("2 runs failed. Longest failure streak: 2 (TopCinma).", text)
        self.assertTrue(any(b["type"] == "table" for b in payload["blocks"]))
        self.assertEqual(tn.glyph_violations(payload), [])
        self.assertEqual(tn.non_ascii_strings(payload), [])

        clean = {"day": {"date": "2026-12-14", "runs": 48, "failed_runs": 0,
                         "new_total": 0,
                         "per_site": {t: {"new": 0, "failed": 0} for t in
                                      ("faselhd", "topcinma", "ostora", "krmzy")},
                         "longest_streak": {"site": None, "count": 0}}}
        payload = tn.build_digest(clean)
        tn.validate_rich_message(payload)
        self.assertEqual(len(payload["blocks"]), 2)
        self.assertIn("Clean day: 48 runs, nothing new, no failures.",
                      tn.render_rich_preview(payload))
        self.assertFalse(any(b["type"] == "table" for b in payload["blocks"]))

        empty = tn.build_digest({"day": {"date": "2026-12-15", "runs": 0,
                                         "failed_runs": 0, "new_total": 0,
                                         "per_site": {}, "longest_streak": {}}})
        self.assertIn("No runs recorded", tn.render_rich_preview(empty))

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
    # TEST 21: the plain "new" message, exactly as it will read
    # ----------------------------------------------------------------
    def test_21_text_new_shape(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        infos = self._infos(faselhd={"total_new": 3}, ostora={"total_new": 9})
        with titles_on(tn):
            text = tn.build_text_report("new", infos,
                                        [f"Title {i}" for i in range(1, 13)],
                                        {}, "https://example.com/run")
        self.assertEqual(tn.text_problems(text), [])
        lines = text.split("\n")
        self.assertEqual(lines[0], "<b>13:31 UTC - 12 new items</b>")
        self.assertEqual(lines[1], "FaselHD 3 - Ostora 9")
        self.assertEqual(lines[2], "1. Title 1")
        self.assertEqual(lines[2 + tn.TITLE_CAP - 1], f"{tn.TITLE_CAP}. Title {tn.TITLE_CAP}")
        self.assertEqual(lines[2 + tn.TITLE_CAP], f"+{12 - tn.TITLE_CAP} more")
        self.assertEqual(lines[-1], '<a href="https://example.com/run">run log</a>')
        self.assertNotIn("|", text)

    # ----------------------------------------------------------------
    # TEST 22: the plain failure message leads with the failure
    # ----------------------------------------------------------------
    def test_22_text_failure_shape(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        infos = self._infos(topcinma={"failed": "HTTP 522 from topcinma.com"},
                            faselhd={"total_new": 2})
        with titles_on(tn):
            text = tn.build_text_report("failure", infos, ["A", "B"],
                                        {"topcinma": 2}, "")
        lines = text.split("\n")
        self.assertEqual(lines[0], "<b>13:31 UTC - TopCinma failed</b>")
        self.assertEqual(lines[1], "Reason: HTTP 522 from topcinma.com")
        self.assertEqual(lines[2], "2nd failure in a row.")
        self.assertEqual(lines[3], "Others: FaselHD new items, Ostora ok, Krmzy ok")
        self.assertEqual(lines[4], "<b>2 new items</b>")
        self.assertEqual(lines[5], "1. A")
        self.assertEqual(tn.text_problems(text), [])

    # ----------------------------------------------------------------
    # TEST 23: the plain mixed message is one line per site, no table
    # ----------------------------------------------------------------
    def test_23_text_mixed_shape(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        infos = self._infos(topcinma={"failed": "HTTP 522"},
                            ostora={"failed": "timeout after 30s"},
                            faselhd={"total_new": 4}, krmzy={"total_new": 6})
        text = tn.build_text_report("table", infos, ["A"], {"topcinma": 2}, "")
        lines = text.split("\n")
        self.assertEqual(lines[0], "<b>13:31 UTC - 2 sites failed</b>")
        self.assertEqual(lines[1], "FaselHD: NEW 4")
        self.assertEqual(lines[2], "TopCinma: FAILED - HTTP 522")
        self.assertEqual(lines[3], "Ostora: FAILED - timeout after 30s")
        self.assertEqual(lines[4], "Krmzy: NEW 6")
        self.assertEqual(lines[5], "Streaks: TopCinma 2 in a row")
        self.assertNotIn("|", text)
        self.assertEqual(tn.text_problems(text), [])

    # ----------------------------------------------------------------
    # TEST 24: the plain digest, busy and clean
    # ----------------------------------------------------------------
    def test_24_text_digest(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        busy = {"day": {"date": "2026-12-13", "runs": 37, "failed_runs": 2,
                        "new_total": 34,
                        "per_site": {"faselhd": {"new": 7, "failed": 0},
                                     "topcinma": {"new": 21, "failed": 2},
                                     "ostora": {"new": 6, "failed": 0},
                                     "krmzy": {"new": 0, "failed": 0}},
                        "longest_streak": {"site": "topcinma", "count": 2}}}
        text = tn.build_digest_text(busy, "https://example.com/run")
        lines = text.split("\n")
        self.assertEqual(lines[0], "<b>Daily Digest - Sun, 13 Dec 2026</b>")
        self.assertEqual(lines[1], "<b>34 new items across 37 runs</b>")
        self.assertEqual(lines[2], "FaselHD: 7 new")
        self.assertEqual(lines[3], "TopCinma: 21 new, 2 failed")
        self.assertEqual(lines[5], "Krmzy: nothing new")
        self.assertEqual(lines[6], "2 runs failed. Longest failure streak: 2 (TopCinma).")
        self.assertEqual(tn.text_problems(text), [])

        clean = {"day": {"date": "2026-12-14", "runs": 48, "failed_runs": 0,
                         "new_total": 0, "per_site": {},
                         "longest_streak": {"site": None, "count": 0}}}
        clean_text = tn.build_digest_text(clean)
        self.assertEqual(len(clean_text.split("\n")), 2)
        self.assertIn("Clean day: 48 runs, nothing new, no failures.", clean_text)

    # ----------------------------------------------------------------
    # TEST 27: the shipped report is English-only, Arabic titles included
    # ----------------------------------------------------------------
    def test_27_report_is_english_only(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        self.assertFalse(tn.SHOW_TITLES)
        arabic = ["مسلسل The Trials of Karen Read", "سكرة الحب", "انمي Magical★Explorer"]
        infos = self._infos(faselhd={"total_new": 3}, ostora={"total_new": 9},
                            topcinma={"failed": "KeyError: 'مسلسل شيء'"})
        for shape in ("new", "failure", "table"):
            payload = tn.build_report(shape, infos, arabic, {"topcinma": 2}, "")
            self.assertEqual(tn.non_ascii_strings(payload), [], shape)
            self.assertEqual(tn.glyph_violations(payload), [], shape)
            text = tn.build_text_report(shape, infos, arabic, {"topcinma": 2}, "")
            self.assertEqual([c for c in text if not c.isascii()], [], shape)
        # the news list falls back to section slugs and counts
        text = tn.build_text_report("new", infos, arabic, {}, "")
        self.assertIn("FaselHD: 3 new", text)
        # a reason that quotes Arabic is scrubbed, not passed through
        self.assertIn("KeyError: '? ?'", tn.build_text_report(
            "failure", infos, arabic, {"topcinma": 2}, ""))
        # and the digest stays English too
        digest = tn.build_digest({"day": {"date": "2026-12-13", "runs": 37,
                                          "failed_runs": 2, "new_total": 34,
                                          "per_site": {"topcinma": {"new": 21, "failed": 2}},
                                          "longest_streak": {"site": "topcinma", "count": 2}}})
        self.assertEqual(tn.non_ascii_strings(digest), [])

    # ----------------------------------------------------------------
    # TEST 26: the preview shows quotations and flags stray header rows
    # ----------------------------------------------------------------
    def test_26_preview_quotations_and_headers(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        payload = {"blocks": [
            {"type": "paragraph", "text": "lead"},
            {"type": "blockquote", "blocks": [{"type": "paragraph", "text": "quoted row"}]},
            {"type": "table", "cells": [
                [{"text": "Site", "is_header": True}, {"text": "New", "is_header": True}],
                [{"text": "FaselHD", "is_header": True}, {"text": "3"}],
                [{"text": "TopCinma"}, {"text": "-"}],
            ]},
        ]}
        preview = tn.render_rich_preview(payload)
        self.assertIn("> quoted row", preview)
        # a data row carrying is_header is a mistake, and the preview says so
        self.assertIn("<- header row", preview)
        clean = {"blocks": [{"type": "table", "cells": [
            [{"text": "Site", "is_header": True}],
            [{"text": "FaselHD"}],
        ]}]}
        self.assertNotIn("<- header row", tn.render_rich_preview(clean))

    # ----------------------------------------------------------------
    # TEST 25: plain-text rules: no glyphs, ASCII chrome, escaped, bounded
    # ----------------------------------------------------------------
    def test_25_text_rules(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        infos = self._infos(faselhd={"total_new": 3})
        with titles_on(tn):
            # glyphs stripped, Arabic kept
            text = tn.build_text_report("new", infos, ["انمي Magical★Explorer"], {}, "")
            self.assertNotIn("\u2605", text)
            self.assertIn("انمي Magical Explorer", text)
            self.assertEqual(tn.text_problems(text), [])
            # HTML is escaped in scraped titles
            text = tn.build_text_report("new", infos, ["Tom & Jerry <3"], {}, "")
            self.assertIn("Tom &amp; Jerry &lt;3", text)
            # every line the report writes itself is ASCII, titles aside
            chrome = [ln for ln in text.split("\n") if not re.match(r"^\d+\. ", ln)]
            self.assertEqual([ln for ln in chrome if not ln.isascii()], [])
            # a very long title list still fits sendMessage's limit
            long_titles = ["X" * 300] * 40
            text = tn.build_text_report("new", infos, long_titles, {}, "")
            self.assertLessEqual(len(text), tn.TEXT_LIMIT)
            self.assertEqual(tn.text_problems(text), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
