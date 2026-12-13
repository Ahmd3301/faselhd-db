#!/usr/bin/env python3
"""Show exactly what each run would send, without sending anything.

    python scripts/report_harness.py            # all cases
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
RUN_URL = "https://github.com/Ahmd3301/faselhd-db/actions/runs/49112596586"


def info(run_time, skipped=(), updated=(), total_new=0, duration="", failed=None,
         full=False):
    return {"run_time": run_time, "updated": list(updated),
            "skipped": list(skipped), "total_new": total_new,
            "changed": len(updated), "duration": duration, "failed": failed,
            "full": full}


def real_run(name):
    """Parse a captured log tail exactly as the job does (.txt because
    the repo ignores *.log)."""
    tn.LOG_PATH = os.path.join(FIXTURES, name)
    blocks = tn.parse_blocks()
    return {src["tag"]: blocks.get(src["tag"]) for src in tn.SOURCES}


QUIET = {"faselhd": info("2026-12-13T13:01:05Z", skipped=["fd-movies", "fd-series", "fd-anime", "fd-asian-series", "fd-asian-movies", "fd-hindi", "fd-anime-movies", "fd-tvshows"], duration="37s"),
         "topcinma": info("2026-12-13T13:01:49Z", skipped=["tc-movies-foreign", "tc-movies-asian", "tc-anime-movies", "tc-series-foreign", "tc-series-anime", "tc-series-asian"], duration="44s"),
         "ostora": info("2026-12-13T13:02:18Z", skipped=["os-ar-series", "os-rn-series", "os-arall-movies", "os-ar26-movies", "os-ar25-movies", "os-ar24-movies", "os-ar23-movies", "os-ar22-movies", "os-ar21-movies", "os-ar20-movies"], duration="29s"),
         "krmzy": info("2026-12-13T13:02:22Z", skipped=["kr-series"], duration="4s")}

TITLES = [
    "مسلسل The Trials of Karen Read",
    "The Gorge",
    "انمي Magical★Explorer",
    "سكرة الحب",
    "Silo الموسم الثاني",
    "Tinker Bell and the Legend of the NeverBeast 2014",
    "مسلسل هذا البحر سوف يفيض",
    "Dune Part Two",
    "فيلم The Fall Guy مترجم",
    "The Last of Us",
    "Inside Out 2",
    "مسلسل الشبح",
    "Deadpool and Wolverine",
    "Oppenheimer",
]

NEW_RUN = dict(QUIET)
NEW_RUN["faselhd"] = info("2026-12-13T14:01:05Z", updated=[("fd-movies", 3)],
                          skipped=["fd-series", "fd-anime"], total_new=3,
                          duration="36s")
NEW_RUN["ostora"] = info("2026-12-13T14:02:18Z", updated=[("os-ar-series", 9)],
                         skipped=["os-rn-series"], total_new=9, duration="31s")
NEW_RUN["topcinma"] = info("2026-12-13T14:01:49Z", skipped=["tc-movies-foreign"],
                           duration="40s")
NEW_RUN["krmzy"] = info("2026-12-13T14:02:22Z", skipped=["kr-series"], duration="3s")

FAILURE_RUN = dict(QUIET)
FAILURE_RUN["topcinma"] = info("2026-12-13T14:31:32Z",
                               failed="HTTP 522 from topcinma.com after 3 retries",
                               duration="", total_new=0)
FAILURE_RUN["faselhd"] = info("2026-12-13T14:31:09Z", updated=[("fd-series", 2)],
                              skipped=["fd-movies"], total_new=2, duration="38s")

MIXED_RUN = dict(QUIET)
MIXED_RUN["topcinma"] = info("2026-12-13T15:01:32Z",
                             failed="HTTP 522 from topcinma.com after 3 retries")
MIXED_RUN["ostora"] = info("2026-12-13T15:02:00Z", failed="timeout after 30s")
MIXED_RUN["faselhd"] = info("2026-12-13T15:01:09Z", updated=[("fd-movies", 4)],
                            skipped=["fd-series"], total_new=4, duration="41s")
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


def show(name, payload, note=""):
    print("=" * 78)
    print(f"CASE {name}{('  ' + note) if note else ''}")
    if payload is None:
        print("RESULT: no message sent")
        print()
        return
    counters = tn.validate_rich_message(payload)
    print(f"RESULT: message sent ({counters['blocks']} blocks, "
          f"{counters['chars']} chars)")
    print("-" * 78)
    print(tn.render_rich_preview(payload))
    print("-" * 78)
    glyphs = tn.glyph_violations(payload)
    print(f"glyph check: {'clean' if not glyphs else glyphs}")
    print()


def run(only=None):
    cases = []

    cases.append(("real-3891-quiet", None, real_run("run-3891.txt"), "real log, #3891"))
    cases.append(("real-3892-quiet", None, real_run("run-3892.txt"), "real log, #3892"))
    cases.append(("new", "new", NEW_RUN, "12 new items, 14 titles"))
    cases.append(("failure", "failure", FAILURE_RUN, "TopCinma failed, 2nd in a row"))
    cases.append(("mixed", "table", MIXED_RUN, "2 failed + 10 new"))

    for name, shape, infos, note in cases:
        if only and only not in name:
            continue
        decided = tn.decide(infos)
        wanted = tn._total_new(infos)
        payload = tn.build_report(decided, infos, TITLES[:wanted] if wanted else TITLES,
                                  {"topcinma": 2, "ostora": 1}, RUN_URL)
        show(name, payload, f"{note} | shape={decided}"
             + ("" if not shape or shape == decided else f" (expected {shape})"))

    if not only or "digest" in only:
        show("digest-busy", tn.build_digest(DIGEST_BUSY, RUN_URL), "34 new, 37 runs, 2 failed")
        show("digest-clean", tn.build_digest(DIGEST_CLEAN, RUN_URL), "clean day")


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else None)
