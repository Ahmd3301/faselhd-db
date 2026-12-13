"""Send the auto-update report (FaselHD + TopCinma + Ostora + Krmzy) to Telegram.

Two renderers share the same parsed blocks:

* rich   - sendRichMessage with an explicit blocks payload (native table).
           Default. Set TELEGRAM_REPORT_FORMAT=plain or pass --plain to go back.
* plain  - the original HTML sendMessage report (build_message), kept as the
           revert path and used automatically if the rich send fails.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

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


def format_date_short(iso_str):
    """'2026-12-13T13:01:05Z' -> 'Sun, 13 Dec 2026 · 1:01 PM UTC'."""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        clock = dt.strftime("%I:%M %p").lstrip("0")
        return f"{dt.strftime('%a, %d %b %Y')}, {clock} UTC"
    except Exception:
        return iso_str


def status_key(info):
    if info is None:
        return "nodata"
    if info.get("failed"):
        return "failed"
    if info.get("total_new", 0) > 0:
        return "new"
    return "ok"


def duration_seconds(value):
    m = re.match(r"(\d+)\s*s$", str(value or "").strip())
    return int(m.group(1)) if m else 0


def format_total_duration(seconds):
    if seconds <= 0:
        return ""
    if seconds < 60:
        return f"{seconds}s"
    return f"{seconds // 60}m {seconds % 60:02d}s"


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


def build_rich_message(run_num, blocks, next_minutes=NEXT_REPORT_MINUTES, run_url=""):
    """Build the InputRichMessage payload for sendRichMessage (blocks mode)."""
    infos = {s["tag"]: blocks.get(s["tag"]) for s in SOURCES}
    run_time = next((infos[s["tag"]].get("run_time") for s in SOURCES
                     if infos[s["tag"]]), None) or \
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    total_new = sum((infos[s["tag"]] or {}).get("total_new", 0) for s in SOURCES)
    failed = [s["label"] for s in SOURCES if (infos[s["tag"]] or {}).get("failed")]
    updated_sections = sum(_updated_sections(infos[s["tag"]]) for s in SOURCES)
    skipped_sections = sum(len((infos[s["tag"]] or {}).get("skipped") or [])
                           for s in SOURCES)
    total_seconds = sum(duration_seconds((infos[s["tag"]] or {}).get("duration"))
                        for s in SOURCES)

    # Header, two plain lines: report number and time, then the counts.
    # Words only - no emoji and no glyphs standing in for words.
    stamp = f"Auto Update Report #{run_num} - {format_date_short(run_time)}"
    if total_new or failed:
        headline = f"{total_new} new, {len(SOURCES)} sites"
        if updated_sections:
            headline += f", {updated_sections} sections updated"
        if failed:
            headline += f", {len(failed)} failed"
    else:
        headline = f"{total_new} new, {len(SOURCES)} sites, all up to date"

    # One row per site, five columns. No slug lists here.
    header = [
        {"text": [_bold("Site")], "is_header": True},
        {"text": [_bold("Status")], "is_header": True},
        {"text": [_bold("New")], "is_header": True, "align": "right"},
        {"text": [_bold("Time")], "is_header": True, "align": "right"},
        {"text": [_bold("Skipped")], "is_header": True, "align": "right"},
    ]
    rows = [header]
    for src in SOURCES:
        info = infos[src["tag"]]
        new_count = (info or {}).get("total_new", 0)
        rows.append([
            {"text": src["label"]},
            {"text": STATUS_CELL[status_key(info)]},
            {"text": str(new_count) if new_count else "-", "align": "right"},
            {"text": (info or {}).get("duration") or "-", "align": "right"},
            {"text": str(len((info or {}).get("skipped") or [])), "align": "right"},
        ])

    # Section-level detail lives behind one tap, collapsed by default.
    detail_blocks = []
    for src in SOURCES:
        info = infos[src["tag"]]
        if info is None:
            detail_blocks.append({"type": "paragraph",
                                  "text": [f"{src['label']} - no data yet"]})
            continue
        parts = []
        gained = {sec for sec, _ in (info.get("updated") or [])}
        if info.get("updated"):
            updated = sorted(info["updated"], key=lambda x: -x[1])
            parts.append("new: " + ", ".join(f"{sec} +{n}" for sec, n in updated))
        if info.get("failed"):
            parts.append("failed: " + info["failed"][:160])
        quiet = [sec for sec in (info.get("skipped") or []) if sec not in gained]
        if quiet:
            parts.append("skipped: " + ", ".join(quiet))
        if not parts:
            if info.get("total_new"):
                note = "full scrape" if info.get("full") else "no section detail"
                parts.append(f"{info['total_new']} new across "
                             f"{_updated_sections(info)} section(s) ({note})")
            else:
                parts.append("nothing to report")
        detail_blocks.append({
            "type": "paragraph",
            "text": [_bold(src["label"]), " - " +
                     ("; ".join(parts) if parts else "nothing to report")],
        })
    bits = []
    if skipped_sections:
        bits.append(f"{skipped_sections} skipped")
    if updated_sections:
        bits.append(f"{updated_sections} updated")
    summary = "Details - " + (", ".join(bits) + " sections" if bits
                              else "per-site breakdown")

    footer = [f"Next report in {next_minutes} minutes"]
    if run_url:
        footer.append(" - ")
        footer.append({"type": "url", "text": "run log", "url": run_url})

    payload = {
        "blocks": [
            {"type": "heading", "size": 4, "text": stamp},
            {"type": "paragraph", "text": headline},
            {"type": "table", "cells": rows,
             "is_striped": True, "is_compact": True,
             "caption": STATUS_LEGEND},
            {"type": "details", "summary": summary, "blocks": detail_blocks,
             "is_open": False},
            {"type": "footer", "text": footer},
        ],
        # Stop the server turning bare tokens into cashtags, hashtags, bot
        # commands or bank card numbers (slugs and durations sit in cells).
        "skip_entity_detection": True,
    }
    return payload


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
                        cells.append(value.rjust(widths[i]) if align == "right"
                                     else value.ljust(widths[i]))
                    lines.append(indent + "  ".join(cells).rstrip())
                    if r == 0:
                        lines.append(indent + "  ".join("-" * w for w in widths))
                caption = block.get("caption")
                if caption:
                    lines.append(indent + plain_text(caption))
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

def main(argv=None):
    """Send the report. --plain forces the old HTML report, --dry-run prints
    the rendering without sending, --json adds the payload to a dry run."""
    args = list(sys.argv[1:] if argv is None else argv)
    fmt = "plain" if REPORT_FORMAT == "plain" else "rich"
    if "--plain" in args:
        fmt = "plain"
    if "--rich" in args:
        fmt = "rich"
    dry_run = "--dry-run" in args
    dump_json = "--json" in args

    run_num = get_run_number()
    blocks = parse_blocks()

    if fmt == "plain":
        if blocks:
            msg = build_message(run_num, blocks)
        else:
            msg = (
                f"<b>🔄 Auto Update Report #{run_num}</b>\n"
                f"🗓 {format_date(datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))}\n"
                f"<b>━━━━━━━━━━━━━━</b>\n"
                f"No update data available\n"
                f"<b>━━━━━━━━━━━━━━</b>\n"
                f"⏳ Next report in 30 minutes."
            )
        if dry_run:
            print(msg)
            return
        result = send_telegram(msg)
    else:
        payload = build_rich_message(run_num, blocks, run_url=github_run_url())
        counters = validate_rich_message(payload)
        if dry_run:
            print(render_rich_preview(payload))
            if dump_json:
                print(json.dumps({"chat_id": CHAT_ID, "rich_message": payload},
                                 ensure_ascii=False, indent=2))
            print(f"\n[{counters['blocks']} blocks, {counters['chars']} chars, "
                  f"validated against the Bot API schema]", file=sys.stderr)
            return
        result = send_rich_message(payload)
        if not (result and result.get("ok")):
            # A rich send that fails must never cost the report: fall back.
            print("Rich send failed; sending the plain-text report instead")
            result = send_telegram(build_message(run_num, blocks))

    if result and result.get("ok"):
        print("Telegram notification sent OK")
    else:
        print(f"Telegram result: {result}")


if __name__ == "__main__":
    main()
