"""Send the auto-update report (FaselHD + TopCinma + Ostora + Krmzy) to Telegram.

One shape, plain text, every time:

    Auto Update Report #3899
    ---
    Sunday, December 13, 2026, 05:00:57 PM
    ---
    01---
    FaselHD - up to date - 33s
    skipped: fd-movies, fd-series, fd-anime, fd-asian-series, fd-asian-movies, fd-hindi, fd-anime-movies, fd-tvshows
    ---
    02---
    TopCinma - up to date - 33s
    skipped: tc-movies-foreign, tc-movies-asian, tc-anime-movies, tc-series-foreign, tc-series-anime, tc-series-asian
    ---
    03---
    Ostora - up to date - 33s
    skipped: os-ar-series, os-rn-series, os-arall-movies, os-ar26-movies, os-ar25-movies, os-ar24-movies, os-ar23-movies, os-ar22-movies, os-ar21-movies, os-ar20-movies
    ---
    04---
    Krmzy - up to date - 33s
    skipped: kr-series
    ---
    Total: (+0 new) (20Sec)
    FaselHD 0 + TopCinma 0 + Ostora 0 + Krmzy 0
    ---
    Next report in 30 minutes.

No HTML, no markdown, no table: his client shows markup literally, so the
message is characters only. Numbers, sections and durations come from the run
log; the timestamp is the run's own time in Cairo.

A run sends nothing unless it has something to say (decide()): nothing new and
nothing failed means no message at all. --digest sends the one daily summary
instead of a per-run message.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import report_state

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(BASE_DIR, "update_log.txt")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

CAIRO = ZoneInfo("Africa/Cairo")

# The sections each scraper walks, in the order that scraper defines them
# (update.py, topcinma_update.py, ostora_update.py, krmzy_update.py). The
# skipped line is built from this list, so a block that only logged one section
# still reports the site's full set. A test fails if these drift from the
# scrapers themselves.
SOURCES = [
    {"tag": "faselhd", "label": "FaselHD",
     "sections": ["fd-movies", "fd-series", "fd-anime", "fd-asian-series",
                  "fd-asian-movies", "fd-hindi", "fd-anime-movies",
                  "fd-tvshows"]},
    {"tag": "topcinma", "label": "TopCinma",
     "sections": ["tc-movies-foreign", "tc-movies-asian", "tc-anime-movies",
                  "tc-series-foreign", "tc-series-anime", "tc-series-asian"]},
    {"tag": "ostora", "label": "Ostora",
     "sections": ["os-ar-series", "os-rn-series", "os-arall-movies",
                  "os-ar26-movies", "os-ar25-movies", "os-ar24-movies",
                  "os-ar23-movies", "os-ar22-movies", "os-ar21-movies",
                  "os-ar20-movies"]},
    # No emoji and no flag here: he asked for the text of the message and
    # nothing else, so every character in the report is plain ASCII.
    {"tag": "krmzy", "label": "Krmzy", "sections": ["kr-series"]},
]

NEXT_REPORT_MINUTES = 30
TEXT_LIMIT = 4096        # sendMessage's own limit, before the API rejects it

MONTHS_EN = {
    "01": "January", "02": "February", "03": "March", "04": "April",
    "05": "May", "06": "June", "07": "July", "08": "August",
    "09": "September", "10": "October", "11": "November", "12": "December",
}
WEEKDAYS_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
               "Saturday", "Sunday"]

# Characters that count as a glyph rather than text: emoji, flags, dingbats,
# arrows, and the punctuation block that holds en/em dashes and bullets.
GLYPH_RANGES = ((0x1F000, 0x1FAFF), (0x1F1E6, 0x1F1FF), (0x2600, 0x27BF),
                (0x2B00, 0x2BFF), (0xFE00, 0xFE0F), (0x2190, 0x21FF),
                (0x2000, 0x206F))


def is_glyph(ch):
    code = ord(ch)
    return any(lo <= code <= hi for lo, hi in GLYPH_RANGES)


def escape_html(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def format_local(iso_str):
    """'2026-12-13T15:00:57Z' -> 'Sunday, December 13, 2026, 05:00:57 PM'.

    The log is UTC; the report shows the run in his own clock, so the
    timestamp means something when he reads it on his phone.
    """
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
    except Exception:
        return str(iso_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(CAIRO)
    month = MONTHS_EN.get(local.strftime("%m"), local.strftime("%m"))
    return (f"{WEEKDAYS_EN[local.weekday()]}, {month} {local.day}, "
            f"{local.year}, {local.strftime('%I:%M:%S %p')}")


def format_day(day_str):
    """'2026-12-13' -> 'Sun, 13 Dec 2026'."""
    try:
        return datetime.strptime(str(day_str), "%Y-%m-%d").strftime("%a, %d %b %Y")
    except Exception:
        return str(day_str)


def parse_blocks():
    """Return {tag: latest block dict} for faselhd/topcinma (new + legacy formats)."""
    if not os.path.exists(LOG_PATH):
        return {}
    with open(LOG_PATH, "r", encoding="utf-8") as f:
        content = f.read()
    entries = [e for e in content.strip().split("\n\n") if e.strip()]
    found = {}
    for entry in reversed(entries):
        lines = entry.strip().split("\n")
        tag = None
        m = re.match(r"Run:\s*(\S+)(?:\s*\[(\w+)\])?", lines[0].strip())
        if not m:
            continue
        run_time, tag = m.group(1), m.group(2)
        if tag not in ("faselhd", "topcinma", "ostora", "krmzy"):
            tag = "faselhd"  # legacy untagged block
        if tag in found:
            continue
        info = {"run_time": run_time, "updated": [], "skipped": [],
                "total_new": 0, "changed": 0, "duration": "",
                "failed": None, "full": False}
        for line in lines[1:]:
            line = line.strip()
            if "FAILED:" in line:
                info["failed"] = line.split("FAILED:", 1)[1].strip()[:160]
            m2 = re.match(r"\[(.+?)\]\s*\+(\d+)\s*->\s*(.+)", line)
            if m2:
                sec, count = m2.group(1).strip(), int(m2.group(2))
                if count > 0:
                    info["updated"].append((sec, count))
                else:
                    info["skipped"].append(sec)
            m3 = re.match(r"Total new(?: \(\w+\))?: (\d+) items across (\d+) sections", line)
            if m3:
                info["total_new"], info["changed"] = int(m3.group(1)), int(m3.group(2))
            m4 = re.match(r"Duration(?: \(\w+\))?: (\S+)", line)
            if m4:
                info["duration"] = m4.group(1)
            if "full scrape" in line:
                info["full"] = True
        found[tag] = info
        if len(found) == 4:
            break
    return found


def get_run_number(state=None):
    """The run number he sees: GitHub's own, else the last one we recorded.

    Counting the log's blocks was never the run number (the log holds 894 of
    them against run 3907), so it is only the last resort.
    """
    env_num = os.environ.get("GITHUB_RUN_NUMBER")
    if env_num:
        try:
            return int(env_num)
        except ValueError:
            pass
    if state is None:
        state, _found = report_state.load_state(BASE_DIR)
    num = (state.get("last_run") or {}).get("num")
    if num:
        try:
            return int(num)
        except (TypeError, ValueError):
            pass
    if not os.path.exists(LOG_PATH):
        return 0
    with open(LOG_PATH, "r", encoding="utf-8") as f:
        return f.read().count("Run:")


def status_key(info):
    if info is None:
        return "nodata"
    if info.get("failed"):
        return "failed"
    if info.get("total_new", 0) > 0:
        return "new"
    return "ok"


def github_run_url():
    server = os.environ.get("GITHUB_SERVER_URL", "").rstrip("/")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    if server and repo and run_id:
        return f"{server}/{repo}/actions/runs/{run_id}"
    return ""


def _label(tag):
    for src in SOURCES:
        if src["tag"] == tag:
            return src["label"]
    return tag


def _run_time(infos):
    """The newest block time: the moment this report describes."""
    times = [infos[src["tag"]].get("run_time") for src in SOURCES
             if infos.get(src["tag"]) and infos[src["tag"]].get("run_time")]
    return max(times) if times else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _failed_tags(infos):
    return [s["tag"] for s in SOURCES if status_key(infos.get(s["tag"])) == "failed"]


def _new_tags(infos):
    return [s["tag"] for s in SOURCES
            if (infos.get(s["tag"]) or {}).get("total_new", 0) > 0]


def _total_new(infos):
    return sum((infos.get(s["tag"]) or {}).get("total_new", 0) for s in SOURCES)


def decide(infos):
    """Silence, or the report.

    A run with nothing new and nothing failed sends nothing: 48 identical
    messages a day is how the eye learns to skip them. Anything else gets the
    one message, every time.
    """
    if not _failed_tags(infos) and not _new_tags(infos):
        return "silent"
    return "report"


def _duration_seconds(info):
    """The block's duration in whole seconds, or None when the log has none."""
    if not info:
        return None
    m = re.match(r"(\d+)", str(info.get("duration") or ""))
    return int(m.group(1)) if m else None


def _status_word(info):
    key = status_key(info)
    if key == "nodata":
        return "no data"
    if key == "failed":
        return "failed"
    if key == "new":
        return f"{info['total_new']} new"
    return "up to date"


def _skipped_sections(sections, info):
    """The site's sections that gained nothing, in the scraper's own order.

    A site that failed or never ran gets no skipped line: its sections were
    attempted (or never reached), not skipped, and saying otherwise would be
    the report guessing.
    """
    if not info or info.get("failed"):
        return []
    updated = {sec for sec, _count in info.get("updated") or []}
    return [sec for sec in sections if sec not in updated]


def build_report_text(infos, run_num):
    """The report, exactly as he wrote it: plain text, numbered blocks."""
    lines = [f"Auto Update Report #{run_num}", "---",
             format_local(_run_time(infos)), "---"]
    total_seconds = 0
    for index, src in enumerate(SOURCES, 1):
        info = infos.get(src["tag"])
        seconds = _duration_seconds(info)
        if seconds is not None:
            total_seconds += seconds
        name = src["label"]
        head = f"{name} - {_status_word(info)}"
        if seconds is not None:
            head += f" - {seconds}s"
        lines += [f"{index:02d}---", head]
        skipped = _skipped_sections(src["sections"], info)
        if skipped:
            lines.append("skipped: " + ", ".join(skipped))
        lines.append("---")
    lines.append(f"Total: (+{_total_new(infos)} new) ({total_seconds}Sec)")
    lines.append(" + ".join(
        f"{src['label']} {(infos.get(src['tag']) or {}).get('total_new', 0)}"
        for src in SOURCES))
    lines += ["---", f"Next report in {NEXT_REPORT_MINUTES} minutes."]
    return "\n".join(lines)


def text_problems(text):
    """Checks the message before it is sent: length, no markup, no glyphs.

    Every character in the report is ASCII. His client renders markup
    literally, and an emoji is not part of the format he wrote.
    """
    problems = []
    if not text or not text.strip():
        return ["message is empty"]
    if len(text) > TEXT_LIMIT:
        problems.append(f"{len(text)} characters exceeds {TEXT_LIMIT}")
    for char in "<>|*`_":
        if char in text:
            problems.append(f"markup character {char!r} present")
    stray = [c for c in text if not c.isascii()]
    if stray:
        problems.append(f"non-ASCII characters present: {stray[:5]}")
    glyphs = [c for c in text if is_glyph(c)]
    if glyphs:
        problems.append(f"glyph characters present: {glyphs[:5]}")
    return problems


def build_digest_text(state, run_url=""):
    """One message for the day: totals, per-site, runs, failures, streak."""
    day = (state or {}).get("day") or {}
    date_label = format_day(day.get("date", ""))
    runs = int(day.get("runs") or 0)
    failed_runs = int(day.get("failed_runs") or 0)
    total = int(day.get("new_total") or 0)
    streak = day.get("longest_streak") or {"site": None, "count": 0}

    lines = [f"<b>Daily Digest - {date_label}</b>"]
    if not runs:
        lines.append("No runs recorded for this day.")
        return "\n".join(lines)
    if not total and not failed_runs:
        lines.append(f"Clean day: {_plural(runs, 'run')}, nothing new, no failures.")
        return "\n".join(lines)

    lines.append(f"<b>{_plural(total, 'new item')} across {_plural(runs, 'run')}</b>")
    for src in SOURCES:
        site = day.get("per_site", {}).get(src["tag"], {})
        new_count = int(site.get("new") or 0)
        failed = int(site.get("failed") or 0)
        bits = []
        if new_count:
            bits.append(f"{new_count} new")
        if failed:
            bits.append(f"{failed} failed")
        lines.append(escape_html(f"{src['label']}: " + (", ".join(bits) or "nothing new")))
    tail = f"{_plural(failed_runs, 'run')} failed."
    if int(streak.get("count") or 0) > 1 and streak.get("site"):
        tail += (f" Longest failure streak: {streak['count']} "
                 f"({_label(streak['site'])}).")
    else:
        tail += " No failure repeated."
    lines.append(escape_html(tail))
    if run_url:
        lines.append(f'<a href="{escape_html(run_url)}">workflow</a>')
    return "\n".join(lines)


def _plural(count, word):
    return f"{count} {word}" + ("" if count == 1 else "s")


def send_telegram(message, parse_mode="HTML"):
    """POST sendMessage. parse_mode=None sends the text with no markup at all."""
    payload = {"chat_id": int(CHAT_ID), "text": message}
    if parse_mode:
        payload["parse_mode"] = parse_mode
    data = json.dumps(payload).encode("utf-8")
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        resp = urllib.request.urlopen(req, timeout=15)
        return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        print(f"Telegram error {e.code}: {e.read().decode('utf-8', 'replace')}")
        return None
    except Exception as e:
        print(f"Telegram error: {e}")
        return None


def _mark_failed_steps(infos):
    """A scraper step that died before writing a block still counts as failed."""
    raw = os.environ.get("REPORT_FAILED_STEPS", "")
    known = {src["tag"] for src in SOURCES}
    for tag in raw.replace(",", " ").split():
        if tag not in known:
            continue
        info = infos.get(tag)
        if info is None:
            infos[tag] = {"run_time": None, "updated": [], "skipped": [],
                          "total_new": 0, "changed": 0, "duration": "",
                          "failed": "scraper step failed before writing a block",
                          "full": False}
        elif not info.get("failed"):
            info["failed"] = "scraper step exited non-zero"
    return infos


def parse_reconcile_block():
    """Latest Supabase reconcile summary from the log, or None.

    supabase_push.py appends one block per run; the scrapers commit
    update_log.txt before that step runs, so the block never reaches the
    repo on its own. Folding it into the report state (saved after the
    Supabase step) is the durable receipt: per-section desired/before/
    after/written counts, readable without Actions log access. The
    Telegram message format is unchanged.
    """
    if not os.path.exists(LOG_PATH):
        return None
    with open(LOG_PATH, "r", encoding="utf-8") as f:
        entries = [e for e in f.read().strip().split("\n\n") if e.strip()]
    for entry in reversed(entries):
        lines = entry.strip().split("\n")
        m = re.match(r"Supabase reconcile:\s*(\S+)", lines[0].strip())
        if not m:
            continue
        result = {"at": m.group(1), "sections": {}}
        for line in lines[1:]:
            line = line.strip()
            total = re.match(
                r"reconcile total: sections=(\d+) file_rows=(\d+) "
                r"written=(\d+) failed=(\d+)", line)
            if total:
                result.update(sections_count=int(total.group(1)),
                              file_rows=int(total.group(2)),
                              written=int(total.group(3)),
                              failed=int(total.group(4)))
                continue
            sec = re.match(
                r"reconcile\s+(\S+)\s+(\w+) desired=(\d+) before=(\d+) "
                r"after=(\d+) written=(\d+) missing=(\d+) extra=(\d+)"
                r"(?:\s+(.*))?",
                line)
            if sec:
                result["sections"][sec.group(1)] = {
                    "status": sec.group(2),
                    "desired": int(sec.group(3)),
                    "before": int(sec.group(4)),
                    "after": int(sec.group(5)),
                    "written": int(sec.group(6)),
                    "missing": int(sec.group(7)),
                    "extra": int(sec.group(8)),
                }
                if sec.group(9):
                    result["sections"][sec.group(1)]["detail"] = \
                        sec.group(9)[:200]
        return result
    return None


def _run_sites(infos):
    return {src["tag"]: {"failed": status_key(infos.get(src["tag"])) == "failed",
                         "new": int((infos.get(src["tag"]) or {}).get("total_new") or 0)}
            for src in SOURCES}


def run_report(dry_run=False):
    """One scheduled run: decide, build, send (or stay silent), remember."""
    blocks = parse_blocks()
    infos = {src["tag"]: blocks.get(src["tag"]) for src in SOURCES}
    _mark_failed_steps(infos)
    shape = decide(infos)
    run_time = _run_time(infos)

    state, found = report_state.load_state(BASE_DIR)
    run_num = get_run_number(state)
    state = report_state.update_state(state, {"at": run_time, "num": run_num,
                                              "sites": _run_sites(infos)})
    reconcile = parse_reconcile_block()
    state["supabase_reconcile"] = reconcile or {
        "status": "no_block", "run": run_num}

    if shape == "silent":
        print("No message: nothing new and nothing failed.")
        if dry_run:
            print("(dry run: state not written)")
            return
        ok, detail = report_state.save_state(state, BASE_DIR)
        print(f"State {'saved' if ok else 'NOT saved'}: {detail}")
        return

    text = build_report_text(infos, run_num)
    problems = text_problems(text)
    if problems:
        raise ValueError("invalid report: " + "; ".join(problems))

    print(f"shape: {shape} | state {'found' if found else 'fresh'}")
    if dry_run:
        print(text)
        return

    result = send_telegram(text, parse_mode=None)
    ok, detail = report_state.save_state(state, BASE_DIR)
    print(f"State {'saved' if ok else 'NOT saved'}: {detail}")
    if result and result.get("ok"):
        message_id = (result.get("result") or {}).get("message_id")
        print(f"Telegram notification sent OK (message {message_id})")
    else:
        print(f"Telegram result: {result}")


def run_digest(dry_run=False):
    """The daily digest: one message for the day, from the state file."""
    state, found = report_state.load_state(BASE_DIR)
    print(f"digest | state {'found' if found else 'fresh'}")

    # Two triggers can ask for the same day's digest (the cron, and the update
    # workflow that dispatches it). The day flag makes the second one a no-op,
    # so a duplicate trigger can never send a second digest.
    if report_state.digest_already_sent(state):
        print(f"digest already sent for {state['day']['date']}, nothing to do")
        return

    text = build_digest_text(state, github_run_url())
    if dry_run:
        print(text)
        return

    result = send_telegram(text)
    if result and result.get("ok"):
        report_state.mark_digest_sent(state)
        ok, detail = report_state.save_state(
            state, BASE_DIR,
            message=f"state: digest sent {state['day']['date']}")
        print("Telegram digest sent OK"
              + (f" (message {result.get('result', {}).get('message_id')})"
                 if isinstance(result.get("result"), dict) else ""))
        print("state saved" if ok else f"state NOT saved: {detail}")
    else:
        print(f"Telegram result: {result}")


def main(argv=None):
    """Per-run report by default; --digest for the daily summary.

    --dry-run prints the message and sends nothing.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    dry_run = "--dry-run" in args
    if "--digest" in args:
        return run_digest(dry_run=dry_run)
    return run_report(dry_run=dry_run)


if __name__ == "__main__":
    main()
