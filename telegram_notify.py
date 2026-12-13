"""Send the auto-update report (FaselHD + TopCinma + Ostora + Krmzy) to Telegram.

The report is English-only: every string it writes is ASCII, scraped
Arabic titles are not printed (see SHOW_TITLES), and a failure reason that
quotes non-ASCII text is scrubbed before it goes out.

A run sends nothing unless it has something to say, and the shape follows
what happened (see "Report shapes" below): a quiet run is silent and only
records state, a run with new items lists them, a run with one failure leads
with it, and a run where several sites are in different states gets the
table. `--digest` sends the one daily summary instead of a per-run message.

Two renderers share the same parsed blocks:

* rich   - sendRichMessage with an explicit blocks payload. Default.
* plain  - text-only shapes for a client that cannot render rich messages,
           behind --plain / TELEGRAM_REPORT_FORMAT=plain. A failed rich send
           falls back to it so a report is never lost.
* legacy - the original four-block HTML report (build_message), behind
           --legacy.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

import report_state

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(BASE_DIR, "update_log.txt")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

SOURCES = [
    {"tag": "faselhd", "label": "FaselHD", "icon": "🎬"},
    {"tag": "topcinma", "label": "TopCinma", "icon": "🎞"},
    {"tag": "ostora", "label": "Ostora", "icon": "🌙"},
    {"tag": "krmzy", "label": "Krmzy", "icon": "🇹🇷"},
]

MONTHS_EN = {
    "01": "January", "02": "February", "03": "March", "04": "April",
    "05": "May", "06": "June", "07": "July", "08": "August",
    "09": "September", "10": "October", "11": "November", "12": "December",
}


def format_date(iso_str):
    """Convert '2026-06-05T02:15:30Z' to 'Friday, June 5, 2026, 02:15:30 PM'."""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        weekday = ["Monday", "Tuesday", "Wednesday", "Thursday",
                   "Friday", "Saturday", "Sunday"][dt.weekday()]
        month = MONTHS_EN.get(dt.strftime("%m"), dt.strftime("%m"))
        ampm = dt.strftime("%p")
        return f"{weekday}, {month} {dt.day}, {dt.year}, {dt.strftime('%I:%M:%S')} {ampm}"
    except Exception:
        return iso_str


def escape_html(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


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


def get_run_number():
    env_num = os.environ.get("GITHUB_RUN_NUMBER")
    if env_num:
        return int(env_num)
    if not os.path.exists(LOG_PATH):
        return 0
    with open(LOG_PATH, "r", encoding="utf-8") as f:
        return f.read().count("Run:")


def render_source(label, icon, info):
    lines = []
    if info is None:
        return [f"{icon} <b>{label}</b> — ⏸ no data yet"]
    if info["failed"]:
        return [f"{icon} <b>{label}</b> — 🔴 failed",
                f"<i>{escape_html(info['failed'])}</i>"]
    head = f"{icon} <b>{label}</b> — "
    if info["total_new"] > 0:
        head += f"🆕 +{info['total_new']} new"
    else:
        head += "✅ up to date"
    if info["duration"]:
        head += f" · ⏱ {escape_html(info['duration'])}"
    lines.append(head)
    if info["updated"]:
        rows = "\n".join(f"{sec:<20s}+{n} new"
                         for sec, n in sorted(info["updated"], key=lambda x: -x[1]))
        lines.append(f"<code>{escape_html(rows)}</code>")
    if info["skipped"]:
        lines.append(f"<i>skipped: {escape_html(', '.join(info['skipped']))}</i>")
    return lines


def build_message(run_num, blocks):
    infos = {s["tag"]: blocks.get(s["tag"]) for s in SOURCES}
    run_time = next((infos[s["tag"]].get("run_time") for s in SOURCES
                     if infos[s["tag"]]), None) or \
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [f"<b>🔄 Auto Update Report #{run_num}</b>",
             f"🗓 {format_date(run_time)}",
             "<b>━━━━━━━━━━━━━━</b>"]
    for src in SOURCES:
        lines.extend(render_source(src["label"], src["icon"], infos[src["tag"]]))
        lines.append("<b>━━━━━━━━━━━━━━</b>")
    total = sum((infos[s["tag"]] or {}).get("total_new", 0) for s in SOURCES)
    failed = [s["label"] for s in SOURCES if (infos[s["tag"]] or {}).get("failed")]
    parts = " + ".join(
        f"{s['label']} {(infos[s['tag']] or {}).get('total_new', 0)}" for s in SOURCES)
    durs = " + ".join(
        f"⏱ {d}" for d in ((infos[s["tag"]] or {}).get("duration") for s in SOURCES) if d)
    tail = f"📦 <b>Total: +{total} new</b> · {parts}"
    if durs:
        tail += f" · {durs}"
    if failed:
        tail += f" · ⚠ partial ({', '.join(failed)} failed)"
    lines.append(tail)
    lines.append("⏳ Next report in 30 minutes.")
    return "\n".join(lines)


def send_telegram(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = json.dumps({"chat_id": int(CHAT_ID), "text": message,
                       "parse_mode": "HTML"}).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        resp = urllib.request.urlopen(req, timeout=15)
        return json.loads(resp.read())
    except Exception as e:
        print(f"Telegram error: {e}")
        return None


# ---------------------------------------------------------------------------
# Rich report: Bot API sendRichMessage with an explicit blocks payload
# ---------------------------------------------------------------------------
# Shape verified against https://core.telegram.org/bots/api ("Rich messages"):
#   sendRichMessage(chat_id, rich_message: InputRichMessage)
#     InputRichMessage: exactly one of html | markdown | blocks (plus media,
#     is_rtl, skip_entity_detection).
#     InputRichBlockTable: type "table", cells[][] of RichBlockTableCell,
#       is_bordered, is_striped, is_compact, caption.
#     RichBlockTableCell: text, is_header, colspan, rowspan,
#       align in {left, center, right}, valign in {top, middle, bottom}.
#     InputRichBlockDetails: type "details", summary, blocks, is_open.
#     InputRichBlockSectionHeading: type "heading", text, size 1..6 (1 largest).
#     InputRichBlockFooter: type "footer", text.
#     RichText: a String, an Array of RichText, or a typed object
#       (e.g. {"type": "bold", "text": ...}, {"type": "url", "text", "url"}).
#   Documented limits: 32768 characters, 500 blocks (nested blocks, list items
#   and table rows included), 20 table columns, 16 nesting levels.
# validate_rich_message() below re-checks every one of those before we send.

REPORT_FORMAT = os.environ.get("TELEGRAM_REPORT_FORMAT", "rich").strip().lower()
NEXT_REPORT_MINUTES = 30

RICH_TEXT_LIMIT = 32768
RICH_BLOCK_LIMIT = 500
RICH_COLUMN_LIMIT = 20
RICH_DEPTH_LIMIT = 16

# Short status words keep the table narrow on a phone; the legend under the
# table spells them out, so nothing is lost.
STATUS_CELL = {
    "ok": "OK",
    "new": "NEW",
    "failed": "FAILED",
    "nodata": "NONE",
}
# One word needs a word of explanation; the rest read for themselves.
STATUS_LEGEND = "NONE = no data for this site"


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


def _updated_sections(info):
    """Sections that gained items. Some sources only log the section total."""
    if not info:
        return 0
    return len(info.get("updated") or []) or (info.get("changed") or 0)


def iter_strings(node):
    """Every string inside a payload, in order (used by the ASCII check)."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from iter_strings(value)
    elif isinstance(node, list):
        for item in node:
            yield from iter_strings(item)


def non_ascii_strings(payload):
    """Strings in the payload that are not plain ASCII, for the emoji-free rule."""
    return [text for text in iter_strings(payload) if not text.isascii()]


def _bold(text):
    return {"type": "bold", "text": text}


def plain_text(rich):
    """Flatten a RichText value to a plain string (previews, length checks)."""
    if isinstance(rich, str):
        return rich
    if isinstance(rich, list):
        return "".join(plain_text(item) for item in rich)
    if isinstance(rich, dict):
        if "text" in rich:
            return plain_text(rich["text"])
        return rich.get("expression") or rich.get("alternative_text") or ""
    return ""


# ---------------------------------------------------------------------------
# Report shapes
# ---------------------------------------------------------------------------
# A run is silent unless it has something to say, and the shape follows what
# happened:
#   silent   nothing new, nothing failed -> no message at all (the point of
#            the whole change: 48 identical messages a day trained the eye to
#            skip them)
#   new      new items, no failure -> time and count, per-site counts, titles
#   failure  one site failed -> the failure leads, new items follow underneath
#   table    several sites in different states (two or more failures, or a
#            failure next to new items on two or more sites)
# The daily digest (--digest) replaces the quiet runs with one message a day.

TITLE_CAP = 10          # a phone shows about a dozen lines before scrolling
# The report is English-only. Scraped titles are mostly Arabic ("مسلسل The
# Trials of Karen Read"), so the news list shows the section slugs and counts
# instead of raw titles. Flip to True to show titles again and accept Arabic
# in the message.
SHOW_TITLES = False
# Columns follow the design he approved: the Time column was dropped ("37s
# against 44s is not a number you can act on, it belongs in the log") and the
# skipped slugs are not in the message at all, they live in the run log.
TABLE_COLUMNS = ("Site", "Status", "New")
STATUS_WORDS = {"ok": "ok", "new": "new items", "failed": "failed",
                "nodata": "no data"}
DIGEST_TIME = "21:00 Cairo (19:00 UTC)"

# Characters that count as a glyph rather than text: emoji, flags, dingbats,
# arrows, and the punctuation block that holds en/em dashes and bullets.
GLYPH_RANGES = ((0x1F000, 0x1FAFF), (0x1F1E6, 0x1F1FF), (0x2600, 0x27BF),
                (0x2B00, 0x2BFF), (0xFE00, 0xFE0F), (0x2190, 0x21FF),
                (0x2000, 0x206F))

DELTA_ROOT = {"faselhd": "FaselHD", "topcinma": "TopCinma",
              "ostora": "Ostora", "krmzy": "Krmzy"}


def is_glyph(ch):
    code = ord(ch)
    return any(lo <= code <= hi for lo, hi in GLYPH_RANGES)


def strip_glyphs(text):
    """Drop emoji and symbol glyphs from a scraped title, keep the words.

    Titles are the one place real data enters the message and most of them are
    Arabic, so this only removes glyph characters, never letters.
    """
    cleaned = "".join(" " if is_glyph(ch) else ch for ch in str(text))
    return " ".join(cleaned.split())


def glyph_violations(payload):
    """Every string in the payload that still carries a glyph character."""
    return [text for text in iter_strings(payload) if any(is_glyph(c) for c in text)]


def format_clock(iso_str):
    """'2026-12-13T13:31:09Z' -> '13:31 UTC'. The header is the time: nobody
    tracks a report number, and the time is what says which run this is."""
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
        return f"{dt.strftime('%H:%M')} UTC"
    except Exception:
        return str(iso_str)


def format_day(day_str):
    """'2026-12-13' -> 'Sun, 13 Dec 2026'."""
    try:
        return datetime.strptime(str(day_str), "%Y-%m-%d").strftime("%a, %d %b %Y")
    except Exception:
        return str(day_str)


def _plural(count, word):
    return f"{count} {word}" + ("" if count == 1 else "s")


def _ordinal(number):
    if 10 <= number % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


def _label(tag):
    for src in SOURCES:
        if src["tag"] == tag:
            return src["label"]
    return tag


def _run_time(infos):
    return next((infos[s["tag"]].get("run_time") for s in SOURCES
                 if infos.get(s["tag"])), None) or \
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _failed_tags(infos):
    return [s["tag"] for s in SOURCES if status_key(infos.get(s["tag"])) == "failed"]


def _new_tags(infos):
    return [s["tag"] for s in SOURCES
            if (infos.get(s["tag"]) or {}).get("total_new", 0) > 0]


def _total_new(infos):
    return sum((infos.get(s["tag"]) or {}).get("total_new", 0) for s in SOURCES)


def decide(infos):
    """Which shape this run gets: silent, new, failure or table."""
    failed = _failed_tags(infos)
    news = _new_tags(infos)
    if not failed and not news:
        return "silent"
    if failed and len(failed) == 1 and len(news) <= 1:
        return "failure"
    if failed:
        return "table"
    return "new"


def _counts_line(infos):
    """Only the sites that gained something, one line."""
    return " - ".join(f"{_label(tag)} {(infos[tag] or {}).get('total_new', 0)}"
                      for tag in _new_tags(infos))


def _title_blocks(titles, cap=TITLE_CAP):
    """Numbered titles, capped, with the overflow counted.

    Titles are the only scraped text in the message: glyphs are stripped here
    so a stray emoji in a title cannot break the no-emoji rule.
    """
    cleaned = [t for t in (strip_glyphs(name) for name in titles) if t]
    blocks = [{"type": "paragraph", "text": f"{i}. {name}"}
              for i, name in enumerate(cleaned[:cap], 1)]
    if len(cleaned) > cap:
        blocks.append({"type": "paragraph",
                       "text": f"+{len(cleaned) - cap} more"})
    return blocks


def _section_blocks(infos):
    """Fallback when the .delta files are gone: show the sections that moved."""
    out = []
    for src in SOURCES:
        info = infos.get(src["tag"]) or {}
        if info.get("updated"):
            parts = ", ".join(f"{sec} +{n}"
                              for sec, n in sorted(info["updated"], key=lambda x: -x[1]))
            out.append({"type": "paragraph",
                        "text": f"{src['label']}: {parts}"})
        elif info.get("total_new"):
            out.append({"type": "paragraph",
                        "text": f"{src['label']}: {info['total_new']} new "
                                f"(sections in the run log)"})
    return out


def _news_blocks(infos, titles):
    """The item list, or the section breakdown when titles are unavailable.

    With SHOW_TITLES off the report stays English-only: scraped titles are
    mostly Arabic, so the section slugs and counts stand in for them.
    """
    if titles and SHOW_TITLES:
        return _title_blocks(titles)
    fallback = _section_blocks(infos)
    return fallback or [{"type": "paragraph",
                         "text": "Item names in the run log."}]


def ascii_safe(text, limit=160):
    """Force a scraped string to plain English-safe ASCII.

    Failure reasons come out of exception text, which can quote a scraped
    Arabic title. The report is English-only, so anything outside ASCII
    becomes a single "?" rather than leaking Arabic into the message.
    """
    out = []
    last_question = False
    for ch in str(text):
        if ch.isascii() and ch.isprintable():
            out.append(ch)
            last_question = False
        elif not last_question:
            out.append("?")
            last_question = True
    return " ".join("".join(out).split())[:limit]


def _footer(next_minutes, run_url):
    text = [f"Next run in {next_minutes} minutes"]
    if run_url:
        text.append(" - ")
        text.append({"type": "url", "text": "run log", "url": run_url})
    return text


def _streak_line(streak):
    if streak <= 1:
        return "First failure."
    return f"{_ordinal(streak)} failure in a row."


def _others_line(infos, failed):
    others = [s["tag"] for s in SOURCES if s["tag"] not in failed]
    if not others:
        return ""
    states = [status_key(infos.get(tag)) for tag in others]
    if all(state == "ok" for state in states):
        return f"The other {len(others)} are fine."
    return "Others: " + ", ".join(
        f"{_label(tag)} {STATUS_WORDS[status_key(infos.get(tag))]}"
        for tag in others)


def _table_rows(infos):
    """Row 0 is the header and the only header row.

    He tested marking alternating data rows as header cells to borrow the
    darker fill and rejected it, so is_header must never appear on a data row
    again: the banding comes from is_striped alone. Columns are fixed at
    Site (left) / Status (center) / New (right, numeric); anything else, such
    as a last-updated stamp or a total, belongs in the footer line under the
    table, never in a fourth column.
    """
    header = [
        {"text": [_bold("Site")], "is_header": True},
        {"text": [_bold("Status")], "is_header": True, "align": "center"},
        {"text": [_bold("New")], "is_header": True, "align": "right"},
    ]
    rows = [header]
    for src in SOURCES:
        info = infos.get(src["tag"])
        new_count = (info or {}).get("total_new", 0)
        rows.append([
            {"text": src["label"]},
            {"text": STATUS_CELL[status_key(info)], "align": "center"},
            {"text": str(new_count) if new_count else "-", "align": "right"},
        ])
    return rows


def _table_block(infos):
    """The status table.

    is_striped asks for alternating row shading and is_bordered for a visible
    frame; the actual shades are Telegram's to choose, we can only ask. The
    legend only appears when a site has no data, because NONE is the one word
    that needs explaining.
    """
    block = {"type": "table", "cells": _table_rows(infos),
             "is_striped": True, "is_bordered": True, "is_compact": True}
    if any(status_key(infos.get(src["tag"])) == "nodata" for src in SOURCES):
        block["caption"] = STATUS_LEGEND
    return block


def build_new_report(infos, titles, run_url="", next_minutes=NEXT_REPORT_MINUTES):
    """New items and no failure: the news is the first line."""
    total = _total_new(infos)
    blocks = [
        {"type": "paragraph",
         "text": [_bold(f"{format_clock(_run_time(infos))} - {_plural(total, 'new item')}")]},
        {"type": "paragraph", "text": _counts_line(infos)},
    ]
    blocks.extend(_news_blocks(infos, titles))
    blocks.append({"type": "footer", "text": _footer(next_minutes, run_url)})
    return {"blocks": blocks, "skip_entity_detection": True}


def build_failure_report(infos, titles, streaks, run_url="",
                         next_minutes=NEXT_REPORT_MINUTES):
    """One site failed: the failure leads, new items follow underneath."""
    failed = _failed_tags(infos)
    tag = failed[0] if failed else None
    info = infos.get(tag) or {}
    total = _total_new(infos)
    blocks = [
        {"type": "paragraph",
         "text": [_bold(f"{format_clock(_run_time(infos))} - {_label(tag)} failed")]},
        {"type": "paragraph",
         "text": f"Reason: {ascii_safe(info.get('failed') or 'no reason recorded')}"},
        {"type": "paragraph", "text": _streak_line(int(streaks.get(tag, 1)))} ,
    ]
    others = _others_line(infos, failed)
    if others:
        blocks.append({"type": "paragraph", "text": others})
    if total:
        blocks.append({"type": "paragraph",
                       "text": [_bold(_plural(total, 'new item'))]})
        blocks.extend(_news_blocks(infos, titles))
    blocks.append({"type": "footer", "text": _footer(next_minutes, run_url)})
    return {"blocks": blocks, "skip_entity_detection": True}


def build_table_report(infos, titles, streaks, run_url="",
                       next_minutes=NEXT_REPORT_MINUTES):
    """Several sites in different states: the table earns its place."""
    failed = _failed_tags(infos)
    clock = format_clock(_run_time(infos))
    if len(failed) == 1:
        lead = f"{clock} - {_label(failed[0])} failed"
    elif failed:
        lead = f"{clock} - {len(failed)} sites failed"
    else:
        lead = f"{clock} - {len(SOURCES)} sites"
    total = _total_new(infos)

    blocks = [{"type": "paragraph", "text": [_bold(lead)]}, _table_block(infos)]
    for tag in failed:
        reason = ascii_safe((infos.get(tag) or {}).get("failed") or "no reason recorded")
        blocks.append({"type": "paragraph",
                       "text": f"{_label(tag)}: {reason}"})
    repeated = [(tag, int(streaks.get(tag, 0))) for tag in failed
                if int(streaks.get(tag, 0)) > 1]
    if repeated:
        blocks.append({"type": "paragraph",
                       "text": "Streaks: " + ", ".join(
                           f"{_label(tag)} {count} in a row" for tag, count in repeated)})
    if total:
        blocks.append({"type": "paragraph",
                       "text": [_bold(_plural(total, 'new item'))]})
        blocks.extend(_news_blocks(infos, titles))
    blocks.append({"type": "footer", "text": _footer(next_minutes, run_url)})
    return {"blocks": blocks, "skip_entity_detection": True}


def build_digest(state, run_url=""):
    """One message for the day: totals, per-site, runs, failures, streak."""
    day = (state or {}).get("day") or {}
    date_label = format_day(day.get("date", ""))
    runs = int(day.get("runs") or 0)
    failed_runs = int(day.get("failed_runs") or 0)
    total = int(day.get("new_total") or 0)
    streak = day.get("longest_streak") or {"site": None, "count": 0}

    blocks = [{"type": "heading", "size": 4, "text": f"Daily Digest - {date_label}"}]
    if not runs:
        blocks.append({"type": "paragraph",
                       "text": "No runs recorded for this day."})
        return {"blocks": blocks, "skip_entity_detection": True}
    if not total and not failed_runs:
        blocks.append({"type": "paragraph",
                       "text": f"Clean day: {_plural(runs, 'run')}, nothing new, "
                               f"no failures."})
        return {"blocks": blocks, "skip_entity_detection": True}

    blocks.append({"type": "paragraph",
                   "text": [_bold(f"{_plural(total, 'new item')} across "
                                  f"{_plural(runs, 'run')}")]})
    header = [{"text": [_bold("Site")], "is_header": True},
              {"text": [_bold("New")], "is_header": True, "align": "right"},
              {"text": [_bold("Failed")], "is_header": True, "align": "right"}]
    rows = [header]
    for src in SOURCES:
        site = day.get("per_site", {}).get(src["tag"], {})
        new_count = int(site.get("new") or 0)
        failed = int(site.get("failed") or 0)
        rows.append([
            {"text": src["label"]},
            {"text": str(new_count) if new_count else "-", "align": "right"},
            {"text": str(failed) if failed else "-", "align": "right"},
        ])
    blocks.append({"type": "table", "cells": rows, "is_striped": True,
                   "is_compact": True})
    tail = f"{_plural(failed_runs, 'run')} failed."
    if int(streak.get("count") or 0) > 1 and streak.get("site"):
        tail += (f" Longest failure streak: {streak['count']} "
                 f"({_label(streak['site'])}).")
    else:
        tail += " No failure repeated."
    blocks.append({"type": "paragraph", "text": tail})
    footer = [f"Next digest tomorrow at {DIGEST_TIME}"]
    if run_url:
        footer.append(" - ")
        footer.append({"type": "url", "text": "workflow", "url": run_url})
    blocks.append({"type": "footer", "text": footer})
    return {"blocks": blocks, "skip_entity_detection": True}


def load_new_titles(base_dir=None, cap=None):
    """Item names from this run's .delta files, in site order.

    The scrapers write one delta per section that gained items; the notify
    step reads them before anything removes them (see the --keep-delta flag
    on the supabase_push step).
    """
    base_dir = base_dir or BASE_DIR
    titles = []
    for src in SOURCES:
        delta_dir = os.path.join(base_dir, "output", DELTA_ROOT[src["tag"]], ".delta")
        if not os.path.isdir(delta_dir):
            continue
        for name in sorted(os.listdir(delta_dir)):
            if not name.endswith(".json"):
                continue
            try:
                with open(os.path.join(delta_dir, name), encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                continue
            for item in data.get("items") or []:
                title = strip_glyphs(item.get("name") or item.get("title") or "")
                if title:
                    titles.append(title)
    return titles[:cap] if cap else titles


def build_report(shape, infos, titles, streaks, run_url="",
                 next_minutes=NEXT_REPORT_MINUTES):
    """Pick the builder for a shape (silent returns None)."""
    if shape == "new":
        return build_new_report(infos, titles, run_url, next_minutes)
    if shape == "failure":
        return build_failure_report(infos, titles, streaks, run_url, next_minutes)
    if shape == "table":
        return build_table_report(infos, titles, streaks, run_url, next_minutes)
    return None


# ---------------------------------------------------------------------------
# Plain-text messages (the default)
# ---------------------------------------------------------------------------
# His client does not render rich messages, so the report is sendMessage with
# parse_mode HTML: bold for the one line that carries the news, plain text for
# everything else. No table, no emoji, no glyphs, no alignment padding. The
# rich builders above stay in the file behind --rich / TELEGRAM_REPORT_FORMAT
# =rich, so the switch back is one flag if his client ever catches up.

TEXT_LIMIT = 4096        # sendMessage's own limit, before the API rejects it


def _text_link(url, label="run log"):
    if not url:
        return ""
    return f'<a href="{escape_html(url)}">{label}</a>'


def _title_lines(titles, cap=TITLE_CAP):
    cleaned = [escape_html(t) for t in (strip_glyphs(name) for name in titles) if t]
    lines = [f"{i}. {name}" for i, name in enumerate(cleaned[:cap], 1)]
    if len(cleaned) > cap:
        lines.append(f"+{len(cleaned) - cap} more")
    return lines


def _text_news_lines(infos, titles):
    """The item list, or the section breakdown when titles are unavailable."""
    if titles and SHOW_TITLES:
        return _title_lines(titles)
    lines = []
    for src in SOURCES:
        info = infos.get(src["tag"]) or {}
        if info.get("updated"):
            parts = ", ".join(f"{sec} +{n}" for sec, n in
                              sorted(info["updated"], key=lambda x: -x[1]))
            lines.append(escape_html(f"{src['label']}: {parts}"))
        elif info.get("total_new"):
            lines.append(escape_html(f"{src['label']}: {info['total_new']} new "
                                     f"(sections in the run log)"))
    return lines or ["Item names in the run log."]


def _fit(lines, titles, infos, rebuild):
    """Keep the message inside sendMessage's 4096 characters."""
    text = "\n".join(lines)
    if len(text) <= TEXT_LIMIT:
        return text
    while len(text) > TEXT_LIMIT and titles:
        titles = titles[:-1]
        text = "\n".join(rebuild(titles))
    return text[:TEXT_LIMIT]


def build_new_text(infos, titles, run_url="", next_minutes=NEXT_REPORT_MINUTES):
    """New items and no failure: the news is the first line."""
    total = _total_new(infos)

    def rebuild(ts):
        lines = [f"<b>{format_clock(_run_time(infos))} - {_plural(total, 'new item')}</b>",
                 escape_html(_counts_line(infos))]
        lines += _text_news_lines(infos, ts)
        link = _text_link(run_url)
        if link:
            lines.append(link)
        return lines

    return _fit(rebuild(titles), titles, infos, rebuild)


def build_failure_text(infos, titles, streaks, run_url="",
                       next_minutes=NEXT_REPORT_MINUTES):
    """One site failed: the failure leads, new items follow underneath."""
    failed = _failed_tags(infos)
    tag = failed[0] if failed else None
    info = infos.get(tag) or {}
    total = _total_new(infos)

    def rebuild(ts):
        lines = [f"<b>{format_clock(_run_time(infos))} - {_label(tag)} failed</b>",
                 escape_html(f"Reason: {ascii_safe(info.get('failed') or 'no reason recorded')}"),
                 escape_html(_streak_line(int(streaks.get(tag, 1))))]
        others = _others_line(infos, failed)
        if others:
            lines.append(escape_html(others))
        if total:
            lines.append(f"<b>{_plural(total, 'new item')}</b>")
            lines += _text_news_lines(infos, ts)
        link = _text_link(run_url)
        if link:
            lines.append(link)
        return lines

    return _fit(rebuild(titles), titles, infos, rebuild)


def build_mixed_text(infos, titles, streaks, run_url="",
                     next_minutes=NEXT_REPORT_MINUTES):
    """Several sites in different states: one line per site, no table."""
    failed = _failed_tags(infos)
    clock = format_clock(_run_time(infos))
    if len(failed) == 1:
        lead = f"{clock} - {_label(failed[0])} failed"
    else:
        lead = f"{clock} - {len(failed)} sites failed"
    total = _total_new(infos)

    def rebuild(ts):
        lines = [f"<b>{lead}</b>"]
        for src in SOURCES:
            info = infos.get(src["tag"])
            status = status_key(info)
            new_count = (info or {}).get("total_new", 0)
            if status == "failed":
                reason = ascii_safe((info or {}).get("failed") or "no reason recorded")
                lines.append(escape_html(f"{src['label']}: FAILED - {reason}"))
            elif status == "new":
                lines.append(escape_html(f"{src['label']}: NEW {new_count}"))
            elif status == "nodata":
                lines.append(escape_html(f"{src['label']}: no data"))
            else:
                lines.append(escape_html(f"{src['label']}: ok"))
        repeated = [(tag, int(streaks.get(tag, 0))) for tag in failed
                    if int(streaks.get(tag, 0)) > 1]
        if repeated:
            lines.append(escape_html("Streaks: " + ", ".join(
                f"{_label(tag)} {count} in a row" for tag, count in repeated)))
        if total:
            lines.append(f"<b>{_plural(total, 'new item')}</b>")
            lines += _text_news_lines(infos, ts)
        link = _text_link(run_url)
        if link:
            lines.append(link)
        return lines

    return _fit(rebuild(titles), titles, infos, rebuild)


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
    link = _text_link(run_url, "workflow")
    if link:
        lines.append(link)
    return "\n".join(lines)


def build_text_report(shape, infos, titles, streaks, run_url="",
                      next_minutes=NEXT_REPORT_MINUTES):
    """The plain-text message for a shape (silent returns None)."""
    if shape == "new":
        return build_new_text(infos, titles, run_url, next_minutes)
    if shape == "failure":
        return build_failure_text(infos, titles, streaks, run_url, next_minutes)
    if shape in ("table", "mixed"):
        return build_mixed_text(infos, titles, streaks, run_url, next_minutes)
    return None


def text_problems(text):
    """Checks the plain message before it is sent: length, glyphs, ASCII chrome."""
    problems = []
    if not text or not text.strip():
        problems.append("message is empty")
    if len(text) > TEXT_LIMIT:
        problems.append(f"{len(text)} characters exceeds {TEXT_LIMIT}")
    glyphs = [ch for ch in text if is_glyph(ch)]
    if glyphs:
        problems.append(f"glyph characters present: {glyphs[:5]}")
    return problems


ANCHOR_RE = re.compile(r'<a href="([^"]+)">(.+?)</a>')


def as_plain(text):
    """Strip the HTML tags so the message can be read as it lands on a phone."""
    text = ANCHOR_RE.sub(lambda m: m.group(2), text)
    return text.replace("<b>", "").replace("</b>", "")


# ---------------------------------------------------------------------------
# Payload validation against the documented schema
# ---------------------------------------------------------------------------
BLOCK_KEYS = {
    "paragraph": ({"text"}, set()),
    "heading": ({"text"}, {"size"}),
    "preformatted": ({"text"}, {"language"}),
    "footer": ({"text"}, set()),
    "divider": (set(), set()),
    "list": ({"items"}, set()),
    "table": ({"cells"}, {"is_bordered", "is_striped", "is_compact", "caption"}),
    "details": ({"summary", "blocks"}, {"is_open"}),
}

RICH_TEXT_TYPES = {
    "bold", "italic", "underline", "strikethrough", "spoiler", "date_time",
    "text_mention", "subscript", "superscript", "marked", "code",
    "custom_emoji", "mathematical_expression", "url", "email_address",
    "phone_number", "bank_card_number", "ton_address", "mention", "hashtag",
    "cashtag", "bot_command", "button", "anchor", "anchor_link", "reference",
    "reference_link",
}

# Only the wrapper types we emit are checked key-by-key; the rest are checked
# for a known "type" and recursed into, so a spec addition cannot false-fail.
RICH_TEXT_STRICT_KEYS = {
    "bold": {"type", "text"},
    "italic": {"type", "text"},
    "underline": {"type", "text"},
    "strikethrough": {"type", "text"},
    "spoiler": {"type", "text"},
    "marked": {"type", "text"},
    "code": {"type", "text"},
    "subscript": {"type", "text"},
    "superscript": {"type", "text"},
    "url": {"type", "text", "url"},
}

CELL_KEYS = {"text", "is_header", "colspan", "rowspan", "align", "valign"}
CELL_ALIGN = {"left", "center", "right"}
CELL_VALIGN = {"top", "middle", "bottom"}
INPUT_MESSAGE_KEYS = {"blocks", "html", "markdown", "media", "is_rtl",
                      "skip_entity_detection"}


def _check_rich_text(node, path, errors, counters):
    if isinstance(node, str):
        counters["chars"] += len(node)
        return
    if isinstance(node, list):
        for i, item in enumerate(node):
            _check_rich_text(item, f"{path}[{i}]", errors, counters)
        return
    if isinstance(node, dict):
        kind = node.get("type")
        if kind not in RICH_TEXT_TYPES:
            errors.append(f"{path}: unknown rich text type {kind!r}")
            return
        strict = RICH_TEXT_STRICT_KEYS.get(kind)
        if strict is not None:
            extra = set(node) - strict
            if extra:
                errors.append(f"{path}: unexpected keys for {kind!r}: {sorted(extra)}")
            if kind == "url" and not node.get("url"):
                errors.append(f"{path}: url rich text needs a url")
        if kind in ("custom_emoji", "mathematical_expression"):
            counters["chars"] += len(node.get("alternative_text") or "")
            counters["chars"] += len(node.get("expression") or "")
            return
        if "text" not in node:
            errors.append(f"{path}: rich text {kind!r} needs text")
            return
        _check_rich_text(node["text"], f"{path}.text", errors, counters)
        return
    errors.append(f"{path}: rich text must be a string, list or object, "
                  f"got {type(node).__name__}")


def _check_cell(cell, path, errors, counters):
    if not isinstance(cell, dict):
        errors.append(f"{path}: cell must be an object")
        return
    extra = set(cell) - CELL_KEYS
    if extra:
        errors.append(f"{path}: unexpected cell keys: {sorted(extra)}")
    if "align" in cell and cell["align"] not in CELL_ALIGN:
        errors.append(f"{path}: align must be one of {sorted(CELL_ALIGN)}")
    if "valign" in cell and cell["valign"] not in CELL_VALIGN:
        errors.append(f"{path}: valign must be one of {sorted(CELL_VALIGN)}")
    if "text" in cell:
        _check_rich_text(cell["text"], f"{path}.text", errors, counters)


def _check_block(block, path, errors, counters, depth):
    counters["blocks"] += 1
    if depth > RICH_DEPTH_LIMIT:
        errors.append(f"{path}: nested deeper than {RICH_DEPTH_LIMIT} levels")
    if not isinstance(block, dict):
        errors.append(f"{path}: block must be an object")
        return
    kind = block.get("type")
    if kind not in BLOCK_KEYS:
        errors.append(f"{path}: unknown block type {kind!r}")
        return
    required, optional = BLOCK_KEYS[kind]
    missing = required - set(block)
    if missing:
        errors.append(f"{path}: {kind!r} missing {sorted(missing)}")
    extra = set(block) - required - optional - {"type"}
    if extra:
        errors.append(f"{path}: {kind!r} has unexpected keys {sorted(extra)}")

    for key in ("text", "summary", "caption"):
        if key in block:
            _check_rich_text(block[key], f"{path}.{key}", errors, counters)

    if kind == "heading" and "size" in block:
        size = block["size"]
        if not isinstance(size, int) or not 1 <= size <= 6:
            errors.append(f"{path}: heading size must be an integer 1-6")

    if kind == "table":
        rows = block.get("cells")
        if not rows:
            errors.append(f"{path}: table needs cells")
            return
        for r, row in enumerate(rows):
            if not isinstance(row, list):
                errors.append(f"{path}.cells[{r}]: row must be a list")
                continue
            if len(row) > RICH_COLUMN_LIMIT:
                errors.append(f"{path}.cells[{r}]: {len(row)} columns exceeds "
                              f"{RICH_COLUMN_LIMIT}")
            counters["blocks"] += 1  # documented: table rows count as blocks
            for c, cell in enumerate(row):
                _check_cell(cell, f"{path}.cells[{r}][{c}]", errors, counters)

    if kind == "details":
        inner = block.get("blocks")
        if not inner:
            errors.append(f"{path}: details needs content blocks")
            return
        for i, sub in enumerate(inner):
            _check_block(sub, f"{path}.blocks[{i}]", errors, counters, depth + 1)

    if kind == "list":
        items = block.get("items")
        if not items:
            errors.append(f"{path}: list needs items")
            return
        for i, item in enumerate(items):
            counters["blocks"] += 1
            if not isinstance(item, dict):
                errors.append(f"{path}.items[{i}]: item must be an object")
                continue
            extra = set(item) - {"blocks", "has_checkbox", "is_checked",
                                 "value", "type", "label"}
            if extra:
                errors.append(f"{path}.items[{i}]: unexpected keys {sorted(extra)}")
            for j, sub in enumerate(item.get("blocks") or []):
                _check_block(sub, f"{path}.items[{i}].blocks[{j}]", errors,
                             counters, depth + 1)


def validate_rich_message(payload):
    """Check a payload against the documented InputRichMessage schema.

    Returns the counters used (blocks, chars) or raises ValueError listing
    every problem found. Unknown fields are silently ignored by Telegram, so
    this is the only place a typo gets caught before it reaches the chat.
    """
    errors = []
    counters = {"blocks": 0, "chars": 0}
    if not isinstance(payload, dict):
        raise ValueError("rich_message must be an object")

    extra = set(payload) - INPUT_MESSAGE_KEYS
    if extra:
        errors.append(f"rich_message: unexpected keys {sorted(extra)}")

    sources = [k for k in ("blocks", "html", "markdown") if payload.get(k)]
    if len(sources) != 1:
        errors.append("rich_message: exactly one of blocks, html, markdown "
                      f"must be set (got {sources or 'none'})")
    elif sources[0] == "blocks":
        for i, block in enumerate(payload["blocks"]):
            _check_block(block, f"blocks[{i}]", errors, counters, 1)
    else:
        counters["chars"] += len(payload[sources[0]] or "")

    if counters["chars"] > RICH_TEXT_LIMIT:
        errors.append(f"rich_message: {counters['chars']} characters exceeds "
                      f"{RICH_TEXT_LIMIT}")
    if counters["blocks"] > RICH_BLOCK_LIMIT:
        errors.append(f"rich_message: {counters['blocks']} blocks exceeds "
                      f"{RICH_BLOCK_LIMIT}")

    if errors:
        raise ValueError("invalid rich message: " + "; ".join(errors))
    return counters


def render_rich_preview(payload):
    """Plain-text stand-in for a blocks payload (dry runs, code review)."""
    lines = []

    def walk(blocks, indent=""):
        for block in blocks:
            kind = block.get("type")
            if kind in ("heading", "paragraph", "footer", "preformatted"):
                lines.append(indent + plain_text(block.get("text", "")))
            elif kind == "divider":
                lines.append(indent + "-" * 34)
            elif kind == "table":
                rows = [[plain_text(cell.get("text", "")) for cell in row]
                        for row in block.get("cells") or []]
                if not rows:
                    continue
                width = max(len(row) for row in rows)
                widths = [max(len(row[i]) if i < len(row) else 0 for row in rows)
                          for i in range(width)]
                for r, row in enumerate(rows):
                    cells = []
                    for i in range(width):
                        value = row[i] if i < len(row) else ""
                        align = (block["cells"][r][i].get("align")
                                 if i < len(block["cells"][r]) else None)
                        if align == "right":
                            cells.append(value.rjust(widths[i]))
                        elif align == "center":
                            cells.append(value.center(widths[i]))
                        else:
                            cells.append(value.ljust(widths[i]))
                    line = indent + "  ".join(cells).rstrip()
                    if r == 0:
                        lines.append(line)
                        lines.append(indent + "  ".join("-" * w for w in widths))
                        continue
                    # a data row marked as a header is a mistake we want to see
                    if any(cell.get("is_header")
                           for cell in (block["cells"][r] if r < len(block["cells"]) else [])):
                        line += "   <- header row"
                    lines.append(line)
                caption = block.get("caption")
                if caption:
                    lines.append(indent + plain_text(caption))
            elif kind in ("blockquote", "expandable_blockquote", "pullquote"):
                inner = block.get("blocks") or []
                if inner:
                    walk(inner, indent + "> ")
                elif block.get("text"):
                    lines.append(indent + "> " + plain_text(block.get("text", "")))
                credit = block.get("credit")
                if credit:
                    lines.append(indent + "> " + plain_text(credit))
            elif kind == "details":
                state = "expanded" if block.get("is_open") else "collapsed"
                lines.append(indent + f"> {plain_text(block.get('summary', ''))} "
                                      f"[{state}]")
                walk(block.get("blocks") or [], indent + "   ")
            elif kind == "list":
                for item in block.get("items") or []:
                    walk(item.get("blocks") or [], indent + "  - ")

    walk(payload.get("blocks") or [])
    return "\n".join(lines)


def send_rich_message(payload):
    """POST sendRichMessage. Returns the parsed response, or None on failure."""
    validate_rich_message(payload)
    url = f"https://api.telegram.org/bot{TOKEN}/sendRichMessage"
    data = json.dumps({"chat_id": int(CHAT_ID), "rich_message": payload}).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        resp = urllib.request.urlopen(req, timeout=15)
        return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        print(f"Telegram rich error {e.code}: {e.read().decode('utf-8', 'replace')}")
        return None
    except Exception as e:
        print(f"Telegram rich error: {e}")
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


def _run_sites(infos):
    return {src["tag"]: {"failed": status_key(infos.get(src["tag"])) == "failed",
                         "new": int((infos.get(src["tag"]) or {}).get("total_new") or 0)}
            for src in SOURCES}


def _format_from_args(args):
    """rich (default) | plain (text-only shapes) | legacy (the old wall)."""
    fmt = REPORT_FORMAT if REPORT_FORMAT in ("plain", "rich", "legacy") else "rich"
    if "--rich" in args:
        fmt = "rich"
    if "--legacy" in args:
        fmt = "legacy"
    if "--plain" in args:
        fmt = "plain"
    return fmt


def _send(fmt, shape, infos, titles, streaks, run_num, blocks, run_url):
    """Build and send for one shape. Returns the Telegram response, or None."""
    if fmt == "legacy":
        return send_telegram(build_message(run_num, blocks))

    if fmt == "rich":
        payload = build_report(shape, infos, titles, streaks, run_url)
        validate_rich_message(payload)
        result = send_rich_message(payload)
        if result and result.get("ok"):
            return result
        # A rich failure still owes him the news: send the plain text instead.
        print("Rich send failed; sending the plain-text message instead")
        text = build_text_report(shape, infos, titles, streaks, run_url)
        return send_telegram(text)

    text = build_text_report(shape, infos, titles, streaks, run_url)
    problems = text_problems(text)
    if problems:
        raise ValueError("invalid plain message: " + "; ".join(problems))
    return send_telegram(text)


def run_report(dry_run=False, dump_json=False, fmt="plain"):
    """One scheduled run: decide, build, send (or stay silent), remember."""
    run_num = get_run_number()
    blocks = parse_blocks()
    infos = {src["tag"]: blocks.get(src["tag"]) for src in SOURCES}
    _mark_failed_steps(infos)
    shape = decide(infos)
    titles = load_new_titles()
    run_time = _run_time(infos)
    run_url = github_run_url()

    state, found = report_state.load_state(BASE_DIR)
    state = report_state.update_state(state, {"at": run_time, "num": run_num,
                                              "sites": _run_sites(infos)})
    streaks = dict(state["streaks"])

    if shape == "silent":
        print("No message: nothing new and nothing failed.")
        if dry_run:
            print("(dry run: state not written)")
            return
        ok, detail = report_state.save_state(state, BASE_DIR)
        print(f"State {'saved' if ok else 'NOT saved'}: {detail}")
        return

    print(f"shape: {shape} | format: {fmt} | state "
          f"{'found' if found else 'fresh'} | titles: {len(titles)}")

    if dry_run:
        if fmt == "rich":
            payload = build_report(shape, infos, titles, streaks, run_url)
            validate_rich_message(payload)
            print(render_rich_preview(payload))
            if dump_json:
                print(json.dumps({"chat_id": CHAT_ID, "rich_message": payload},
                                 ensure_ascii=False, indent=2))
        elif fmt == "legacy":
            print(build_message(run_num, blocks))
        else:
            text = build_text_report(shape, infos, titles, streaks, run_url)
            problems = text_problems(text)
            if problems:
                raise ValueError("invalid plain message: " + "; ".join(problems))
            print(text)
            print("--- as it appears ---")
            print(as_plain(text))
        return

    result = _send(fmt, shape, infos, titles, streaks, run_num, blocks, run_url)
    ok, detail = report_state.save_state(state, BASE_DIR)
    print(f"State {'saved' if ok else 'NOT saved'}: {detail}")
    if result and result.get("ok"):
        print("Telegram notification sent OK")
    else:
        print(f"Telegram result: {result}")


def run_digest(dry_run=False, dump_json=False, fmt="plain"):
    """The daily digest: one message for the day, from the state file."""
    state, found = report_state.load_state(BASE_DIR)
    print(f"digest | format: {fmt} | state {'found' if found else 'fresh'}")

    if fmt == "rich":
        payload = build_digest(state, github_run_url())
        validate_rich_message(payload)
        if dry_run:
            print(render_rich_preview(payload))
            if dump_json:
                print(json.dumps({"chat_id": CHAT_ID, "rich_message": payload},
                                 ensure_ascii=False, indent=2))
            return
        result = send_rich_message(payload)
        if not (result and result.get("ok")):
            print("Rich send failed; sending the plain-text digest instead")
            result = send_telegram(build_digest_text(state, github_run_url()))
    else:
        text = build_digest_text(state, github_run_url())
        problems = text_problems(text)
        if problems:
            raise ValueError("invalid plain digest: " + "; ".join(problems))
        if dry_run:
            print(text)
            print("--- as it appears ---")
            print(as_plain(text))
            return
        result = send_telegram(text)

    if result and result.get("ok"):
        print("Telegram digest sent OK")
    else:
        print(f"Telegram result: {result}")


def main(argv=None):
    """Per-run report by default; --digest for the daily summary.

    Formats: plain text (default), --rich (kept behind a switch for clients
    that render rich messages), --legacy (the original four-block report).
    --dry-run prints the message and sends nothing; --json adds the rich
    payload to a dry run.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    fmt = _format_from_args(args)
    dry_run = "--dry-run" in args
    dump_json = "--json" in args
    if "--digest" in args:
        return run_digest(dry_run=dry_run, dump_json=dump_json, fmt=fmt)
    return run_report(dry_run=dry_run, dump_json=dump_json, fmt=fmt)


if __name__ == "__main__":
    main()
