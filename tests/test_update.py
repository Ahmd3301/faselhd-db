#!/usr/bin/env python3
"""FaselHD Phase 2 — 8 tests using unittest + mock server."""

import json
import os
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
    # TEST 14: rich report payload is a valid sendRichMessage table
    # ----------------------------------------------------------------
    def test_14_notify_rich_payload(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        blocks = {
            "faselhd": {"run_time": "2026-12-13T13:01:05Z",
                        "updated": [("fd-series", 4)], "skipped": ["fd-anime"],
                        "total_new": 4, "changed": 1, "duration": "37s",
                        "failed": None, "full": False},
            "topcinma": {"run_time": "2026-12-13T13:01:05Z", "updated": [],
                         "skipped": ["tc-series-anime"], "total_new": 0,
                         "changed": 0, "duration": "44s", "failed": None,
                         "full": False},
        }
        payload = tn.build_rich_message(3892, blocks)
        counters = tn.validate_rich_message(payload)
        self.assertGreater(counters["blocks"], 0)
        self.assertLess(counters["chars"], tn.RICH_TEXT_LIMIT)

        kinds = [b["type"] for b in payload["blocks"]]
        self.assertEqual(kinds[0], "heading")
        self.assertIn("table", kinds)
        self.assertIn("details", kinds)
        self.assertEqual(kinds[-1], "footer")

        table = next(b for b in payload["blocks"] if b["type"] == "table")
        self.assertEqual(len(table["cells"]), 1 + len(tn.SOURCES))
        for row in table["cells"]:
            self.assertEqual(len(row), 5)
        self.assertTrue(all(cell["is_header"] for cell in table["cells"][0]))

        # exactly one of blocks/html/markdown, and entity detection off
        self.assertNotIn("html", payload)
        self.assertNotIn("markdown", payload)
        self.assertTrue(payload["skip_entity_detection"])

        # the +N lands in the row of the site that gained items, the slugs do not
        faselhd_row = table["cells"][1]
        self.assertIn("4", [cell["text"] for cell in faselhd_row])
        self.assertNotIn("+4", [cell["text"] for cell in faselhd_row])
        topcinma_row = table["cells"][2]
        self.assertEqual(topcinma_row[2]["text"], "-")
        self.assertNotIn("tc-series-anime", json.dumps(table, ensure_ascii=False))

        details = next(b for b in payload["blocks"] if b["type"] == "details")
        self.assertFalse(details["is_open"])
        self.assertIn("tc-series-anime", json.dumps(details, ensure_ascii=False))

    # ----------------------------------------------------------------
    # TEST 15: the table renders as readable plain text for review
    # ----------------------------------------------------------------
    def test_15_notify_rich_preview(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        blocks = {
            "faselhd": {"run_time": "2026-12-13T13:01:05Z", "updated": [],
                        "skipped": ["fd-anime"], "total_new": 0, "changed": 0,
                        "duration": "37s", "failed": None, "full": False},
        }
        payload = tn.build_rich_message(3892, blocks)
        text = tn.render_rich_preview(payload)
        self.assertIn("Auto Update Report #3892", text)
        self.assertIn("FaselHD", text)
        self.assertIn("Status", text)
        self.assertIn("Next report in 30 minutes", text)
        # all four sites appear even when only one has data
        for src in tn.SOURCES:
            self.assertIn(src["label"], text)

    # ----------------------------------------------------------------
    # TEST 16: validator rejects what Telegram would reject
    # ----------------------------------------------------------------
    def test_16_notify_rich_validator(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        import copy

        # no data at all is still a valid report
        tn.validate_rich_message(tn.build_rich_message(1, {}))

        payload = tn.build_rich_message(1, {})
        broken = copy.deepcopy(payload)
        broken["blocks"][0]["type"] = "table?"
        with self.assertRaises(ValueError):
            tn.validate_rich_message(broken)

        broken = copy.deepcopy(payload)
        table = next(b for b in broken["blocks"] if b["type"] == "table")
        table["cells"][1][0]["align"] = "middle"
        with self.assertRaises(ValueError):
            tn.validate_rich_message(broken)

        broken = copy.deepcopy(payload)
        table = next(b for b in broken["blocks"] if b["type"] == "table")
        table["cells"][1] = [{"text": "x"}] * (tn.RICH_COLUMN_LIMIT + 1)
        with self.assertRaises(ValueError):
            tn.validate_rich_message(broken)

        broken = copy.deepcopy(payload)
        broken["markdown"] = "| a | b |"
        with self.assertRaises(ValueError):
            tn.validate_rich_message(broken)

        broken = copy.deepcopy(payload)
        broken["blocks"].append({"type": "paragraph", "text": "x" * 40000})
        with self.assertRaises(ValueError):
            tn.validate_rich_message(broken)

    # ----------------------------------------------------------------
    # TEST 17: the report carries no emoji, no flags, no glyphs at all
    # ----------------------------------------------------------------
    def test_17_notify_report_is_ascii(self):
        sys.path.insert(0, BASE_DIR)
        import telegram_notify as tn
        blocks = {
            "faselhd": {"run_time": "2026-12-13T13:01:05Z",
                        "updated": [("fd-series", 4)], "skipped": ["fd-anime"],
                        "total_new": 4, "changed": 1, "duration": "37s",
                        "failed": None, "full": False},
            "topcinma": {"run_time": "2026-12-13T13:01:05Z", "updated": [],
                         "skipped": ["tc-series-anime"], "total_new": 0,
                         "changed": 0, "duration": "44s",
                         "failed": "HTTP 522 after 3 retries", "full": False},
        }
        payload = tn.build_rich_message(3892, blocks,
                                        run_url="https://github.com/x/y/actions/runs/1")
        self.assertEqual(tn.non_ascii_strings(payload), [])
        text = tn.render_rich_preview(payload)
        self.assertEqual([ch for ch in text if not ch.isascii()], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
