#!/usr/bin/env python3
"""Show exactly what each run would send, without sending anything.

    python scripts/report_harness.py            # every case
    python scripts/report_harness.py failure    # one case

Cases marked "real" feed the actual update_log.txt tail captured from the
Actions run of that report, through the real parser, so the decision path is
exercised end to end. The rest are synthetic blocks shaped like the parser's
output, to cover the states a real day has not produced yet.

Nothing here touches the network, the vault or git state.
"""
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import telegram_notify as tn  # noqa: E402

FIXTURES = os.path.join(BASE_DIR, "tests", "fixtures")


def info(run_time, updated=(), total_new=0, duration="", failed=None):
    return {"run_time": run_time, "updated": list(updated), "skipped": [],
            "total_new": total_new, "changed": len(updated), "duration": duration,
            "failed": failed, "full": False}


def real_run(name):
    """Parse a captured log tail exactly as the job does (.txt because the
    repo ignores *.log)."""
    tn.LOG_PATH = os.path.join(FIXTURES, name)
    blocks = tn.parse_blocks()
    return {src["tag"]: blocks.get(src["tag"]) for src in tn.SOURCES}


QUIET = {src["tag"]: info("2026-12-13T13:31:09Z", duration="30s")
         for src in tn.SOURCES}

NEW_RUN = dict(QUIET)
NEW_RUN["faselhd"] = info("2026-12-13T14:01:05Z", updated=[("fd-movies", 3)],
                          total_new=3, duration="36s")
NEW_RUN["ostora"] = info("2026-12-13T14:02:18Z", updated=[("os-ar-series", 9)],
                         total_new=9, duration="31s")

FAILURE_RUN = dict(QUIET)
FAILURE_RUN["topcinma"] = info("2026-12-13T14:31:32Z",
                               failed="HTTP 522 from topcinma.com after 3 retries")
FAILURE_RUN["faselhd"] = info("2026-12-13T14:31:09Z", updated=[("fd-series", 2)],
                              total_new=2, duration="38s")

MIXED_RUN = dict(QUIET)
MIXED_RUN["topcinma"] = info("2026-12-13T15:01:32Z",
                             failed="HTTP 522 from topcinma.com after 3 retries")
MIXED_RUN["ostora"] = info("2026-12-13T15:02:00Z", failed="timeout after 30s")
MIXED_RUN["faselhd"] = info("2026-12-13T15:01:09Z", updated=[("fd-movies", 4)],
                            total_new=4, duration="41s")
MIXED_RUN["krmzy"] = info("2026-12-13T15:02:04Z", updated=[("kr-series", 6)],
                          total_new=6, duration="5s")

DIGEST_BUSY = {"day": {"date": "2026-12-13", "runs": 37, "failed_runs": 2,
                       "new_total": 34,
                       "per_site": {"faselhd": {"new": 7, "failed": 0},
                                    "topcinma": {"new": 21, "failed": 2},
                                    "ostora": {"new": 6, "failed": 0},
                                    "krmzy": {"new": 0, "failed": 0}},
                       "longest_streak": {"site": "topcinma", "count": 2}}}
DIGEST_CLEAN = {"day": {"date": "2026-12-14", "runs": 48, "failed_runs": 0,
                        "new_total": 0,
                        "per_site": {t: {"new": 0, "failed": 0} for t in
                                     ("faselhd", "topcinma", "ostora", "krmzy")},
                        "longest_streak": {"site": None, "count": 0}}}


def show(name, text, note="", digest=False):
    print("=" * 78)
    print(f"CASE {name}{('  ' + note) if note else ''}")
    if text is None:
        print("RESULT: no message sent")
        print()
        return
    problems = tn.text_problems(text) if not digest else []
    print(f"RESULT: message sent ({len(text)} characters, "
          f"{'clean' if not problems else problems})")
    print(text)
    print()


def run(only=None):
    cases = [
        ("real-3891-quiet", real_run("run-3891.txt"), 3891, "real log, report #3891"),
        ("real-3892-quiet", real_run("run-3892.txt"), 3892, "real log, report #3892"),
        ("new", NEW_RUN, 3907, "synthetic: 12 new items"),
        ("failure", FAILURE_RUN, 3907, "synthetic: TopCinma down"),
        ("mixed", MIXED_RUN, 3907, "synthetic: 2 failed, 10 new"),
    ]
    for name, infos, num, note in cases:
        if only and only not in name:
            continue
        shape = tn.decide(infos)
        text = None if shape == "silent" else tn.build_report_text(infos, num)
        show(name, text, f"{note} | shape={shape}")

    if not only or "digest" in only:
        for name, state, note in (("digest-busy", DIGEST_BUSY, "34 new, 37 runs, 2 failed"),
                                  ("digest-clean", DIGEST_CLEAN, "a clean day")):
            if only and only not in name:
                continue
            show(name, tn.build_digest_text(state), note, digest=True)


if __name__ == "__main__":
    run(next((a for a in sys.argv[1:] if not a.startswith("-")), None))
