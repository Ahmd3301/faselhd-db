"""The auto-update report: one plain-text message, built from the run log.

His format, character for character: a numbered block per site, the skipped
sections, one total, and nothing else. These tests hold the shape, the wording
and the silence rule, and check that the section lists the report prints are
still the ones the scrapers walk.
"""
import os
import sys
import unittest
from unittest import mock

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import telegram_notify as tn  # noqa: E402

FIXTURES = os.path.join(BASE_DIR, "tests", "fixtures")

FASELHD_SKIPPED = ("fd-movies, fd-series, fd-anime, fd-asian-series, "
                   "fd-asian-movies, fd-hindi, fd-anime-movies, fd-tvshows")
TOPCINMA_SKIPPED = ("tc-movies-foreign, tc-movies-asian, tc-anime-movies, "
                    "tc-series-foreign, tc-series-anime, tc-series-asian")
OSTORA_SKIPPED = ("os-ar-series, os-rn-series, os-arall-movies, os-ar26-movies, "
                  "os-ar25-movies, os-ar24-movies, os-ar23-movies, os-ar22-movies, "
                  "os-ar21-movies, os-ar20-movies")

# The message he asked for, from the real run captured in
# tests/fixtures/run-3892.txt (all four sites, nothing new).
EXPECTED_QUIET = f"""Auto Update Report #3892
---
Sunday, December 13, 2026, 03:32:04 PM
---
01---
FaselHD - up to date - 37s
skipped: {FASELHD_SKIPPED}
---
02---
TopCinma - up to date - 23s
skipped: {TOPCINMA_SKIPPED}
---
03---
Ostora - up to date - 28s
skipped: {OSTORA_SKIPPED}
---
04---
\U0001F1F9\U0001F1F7 Krmzy - up to date - 3s
skipped: kr-series
---
Total: (+0 new) (91Sec)
FaselHD 0 + TopCinma 0 + Ostora 0 + Krmzy 0
---
Next report in 30 minutes."""


def info(run_time, updated=(), total_new=0, duration="", failed=None):
    return {"run_time": run_time, "updated": list(updated), "skipped": [],
            "total_new": total_new, "changed": len(updated),
            "duration": duration, "failed": failed, "full": False}


def quiet_infos():
    return {src["tag"]: info("2026-12-13T13:31:09Z", duration="30s")
            for src in tn.SOURCES}


def fixture_infos(name):
    """Parse a captured log tail exactly as the job does."""
    with mock.patch.object(tn, "LOG_PATH", os.path.join(FIXTURES, name)):
        blocks = tn.parse_blocks()
    return {src["tag"]: blocks.get(src["tag"]) for src in tn.SOURCES}


class TestReport(unittest.TestCase):

    def test_1_report_is_his_format(self):
        text = tn.build_report_text(fixture_infos("run-3892.txt"), 3892)
        self.assertEqual(text, EXPECTED_QUIET)
        self.assertEqual(tn.text_problems(text), [])

    def test_2_numbers_come_from_the_run(self):
        infos = quiet_infos()
        infos["faselhd"] = info("2026-12-13T13:31:09Z",
                                updated=[("fd-movies", 24), ("fd-series", 5)],
                                total_new=29, duration="55s")
        infos["ostora"] = info("2026-12-13T13:31:09Z",
                               updated=[("os-ar-series", 9)], total_new=9,
                               duration="12s")
        text = tn.build_report_text(infos, 3907)
        lines = text.split("\n")
        self.assertEqual(lines[0], "Auto Update Report #3907")
        self.assertEqual(lines[4], "01---")
        self.assertEqual(lines[5], "FaselHD - 29 new - 55s")
        # a section that gained items is not also listed as skipped
        self.assertEqual(lines[6], "skipped: " + FASELHD_SKIPPED.replace(
            "fd-movies, fd-series, ", ""))
        self.assertIn("Ostora - 9 new - 12s", lines)
        self.assertIn("TopCinma - up to date - 30s", lines)
        # the total is the sum of the run's new items, and of its durations
        self.assertIn("Total: (+38 new) (127Sec)", lines)
        self.assertEqual(lines[-3], "FaselHD 29 + TopCinma 0 + Ostora 9 + Krmzy 0")
        self.assertEqual(lines[-2], "---")
        self.assertEqual(lines[-1], "Next report in 30 minutes.")

    def test_3_a_failed_site_says_failed_and_skips_nothing(self):
        infos = quiet_infos()
        infos["topcinma"] = info("2026-12-13T13:31:09Z", duration="2s",
                                 failed="HTTP 522 from topcinma.com")
        text = tn.build_report_text(infos, 1)
        self.assertIn("TopCinma - failed - 2s", text)
        # no skipped line for a site that was attempted and failed, and no
        # scraped reason in the message
        self.assertNotIn("tc-movies-foreign", text)
        self.assertNotIn("HTTP 522", text)
        self.assertNotIn("topcinma.com", text)

    def test_4_a_site_with_no_block_says_no_data(self):
        infos = quiet_infos()
        infos["krmzy"] = None
        text = tn.build_report_text(infos, 1)
        self.assertIn("Krmzy - no data", text)
        self.assertNotIn("skipped: kr-series", text)
        # an unknown duration is left out rather than invented
        self.assertNotIn("Krmzy - no data - ", text)

    def test_5_plain_text_only(self):
        infos = quiet_infos()
        infos["faselhd"] = info("2026-12-13T13:31:09Z",
                                updated=[("fd-movies", 3)], total_new=3,
                                duration="40s")
        text = tn.build_report_text(infos, 1)
        for char in "<>|*`_":
            self.assertNotIn(char, text)
        # the Krmzy flag is the only non-ASCII character, and it appears once
        flag = "\U0001F1F9\U0001F1F7"
        self.assertEqual(text.count(flag), 1)
        self.assertEqual([c for c in text.replace(flag, "") if not c.isascii()], [])
        self.assertEqual(tn.text_problems(text), [])

    def test_6_the_run_decides_whether_to_speak(self):
        self.assertEqual(tn.decide(quiet_infos()), "silent")
        self.assertEqual(tn.decide(fixture_infos("run-3891.txt")), "silent")
        infos = quiet_infos()
        infos["faselhd"] = info("2026-12-13T13:31:09Z", total_new=3)
        self.assertEqual(tn.decide(infos), "report")
        failed = quiet_infos()
        failed["ostora"] = info("2026-12-13T13:31:09Z", failed="timeout")
        self.assertEqual(tn.decide(failed), "report")

    def test_7_timestamp_is_cairo_local(self):
        self.assertEqual(tn.format_local("2026-12-13T15:00:57Z"),
                         "Sunday, December 13, 2026, 05:00:57 PM")
        # Cairo is UTC+3 under summer time, UTC+2 in winter
        self.assertEqual(tn.format_local("2026-07-01T12:00:00Z"),
                         "Wednesday, July 1, 2026, 03:00:00 PM")
        self.assertEqual(tn.format_local("2026-12-13T19:59:55Z"),
                         "Sunday, December 13, 2026, 09:59:55 PM")

    def test_8_run_number_prefers_github_then_the_state(self):
        state = {"last_run": {"at": "2026-12-13T19:50:09Z", "num": 3907}}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_NUMBER": "3912"}):
            self.assertEqual(tn.get_run_number(state), 3912)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(tn.get_run_number(state), 3907)
            # nothing recorded anywhere: the log count is the last resort
            with mock.patch.object(tn, "LOG_PATH", os.path.join(FIXTURES, "run-3891.txt")):
                self.assertEqual(tn.get_run_number({}), 4)

    def test_9_sources_match_the_scrapers(self):
        import update
        import topcinma_update
        import ostora_update
        import krmzy_update
        self.assertEqual(tn.SOURCES[0]["sections"], list(update.SECTIONS))
        self.assertEqual(tn.SOURCES[1]["sections"],
                         [s["key"] for s in topcinma_update.SECTIONS])
        self.assertEqual(tn.SOURCES[2]["sections"],
                         [s["key"] for s in ostora_update.SECTIONS])
        self.assertEqual(tn.SOURCES[3]["sections"], [krmzy_update.SECTION_KEY])
        self.assertEqual([s["label"] for s in tn.SOURCES],
                         ["FaselHD", "TopCinma", "Ostora", "Krmzy"])


class TestSending(unittest.TestCase):

    def _run(self, fixture, send, dry_run=False):
        with mock.patch.object(tn, "LOG_PATH", os.path.join(FIXTURES, fixture)), \
             mock.patch.object(tn.report_state, "load_state",
                               return_value=(tn.report_state.empty_state("2026-12-13"), True)), \
             mock.patch.object(tn.report_state, "save_state",
                               return_value=(True, "ok")), \
             mock.patch.dict(os.environ, {"GITHUB_RUN_NUMBER": "3892"}), \
             mock.patch.object(tn, "send_telegram", send):
            tn.run_report(dry_run=dry_run)

    def test_10_a_quiet_run_sends_nothing(self):
        send = mock.Mock()
        self._run("run-3892.txt", send)
        send.assert_not_called()

    def test_11_a_run_with_news_sends_the_report_as_plain_text(self):
        import tempfile
        with open(os.path.join(FIXTURES, "run-3892.txt"), encoding="utf-8") as f:
            body = f.read()
        body += ("\n\nRun: 2026-12-13T13:41:00Z [topcinma]\n"
                 "[tc-movies-foreign ] +7 -> new total\n"
                 "[tc-movies-asian   ] +0  -> skipped\n"
                 "Total new (topcinma): 7 items across 1 sections\n"
                 "Duration (topcinma): 33s\n")
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                         encoding="utf-8") as tmp:
            tmp.write(body)
            path = tmp.name
        try:
            send = mock.Mock(return_value={"ok": True, "result": {"message_id": 42}})
            with mock.patch.object(tn, "LOG_PATH", path):
                self._run(path, send)
            send.assert_called_once()
            text, kwargs = send.call_args[0][0], send.call_args[1]
            self.assertEqual(kwargs, {"parse_mode": None})
            self.assertTrue(text.startswith("Auto Update Report #3892\n---\n"))
            self.assertIn("TopCinma - 7 new - 33s", text)
            self.assertEqual(tn.text_problems(text), [])
        finally:
            os.unlink(path)


class TestDigest(unittest.TestCase):

    def test_12_digest_text(self):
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

        clean = {"day": {"date": "2026-12-14", "runs": 48, "failed_runs": 0,
                         "new_total": 0, "per_site": {},
                         "longest_streak": {"site": None, "count": 0}}}
        self.assertIn("Clean day: 48 runs, nothing new, no failures.",
                      tn.build_digest_text(clean))
        empty = {"day": {"date": "2026-12-15", "runs": 0, "failed_runs": 0,
                         "new_total": 0, "per_site": {}, "longest_streak": {}}}
        self.assertIn("No runs recorded", tn.build_digest_text(empty))


if __name__ == "__main__":
    unittest.main(verbosity=2)
