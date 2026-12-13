#!/usr/bin/env python3
"""FaselHD refresh alerts, sent from our side.

FaselHD is no longer scraped in CI: faselhd.cc answers datacenter clients with
a Cloudflare challenge, so its sections are refreshed from a real browser
session here. That means CI cannot report FaselHD failures, and a silent stop
would look exactly like a quiet run. This decides when the user hears about it:

  ok -> failed   one message, when it starts failing
  failed         one reminder a day while it lasts
  failed -> ok   one line when it recovers

State lives in .faselhd-alert.json at the repo root.

Usage:
  python faselhd_alert.py --status failed --reason "HTTP 403 bot challenge"
  python faselhd_alert.py --status ok --new 12
  python faselhd_alert.py --status failed --reason "..." --dry-run
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(BASE_DIR, ".faselhd-alert.json")
REMIND_AFTER_HOURS = 24
CAIRO_OFFSET_HOURS = 2  # winter; the site owner's clock, used for wording only


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(iso):
    try:
        return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def clock(dt):
    """Local wall clock for the message, e.g. 21:17."""
    if dt is None:
        return "unknown time"
    local = dt.timestamp() + CAIRO_OFFSET_HOURS * 3600
    return datetime.fromtimestamp(local, tz=timezone.utc).strftime("%H:%M")


def span(start, end):
    """A readable gap, e.g. 3 hours or 2 days."""
    if start is None or end is None:
        return "a while"
    hours = max(0, int((end - start).total_seconds() // 3600))
    if hours < 1:
        minutes = max(1, int((end - start).total_seconds() // 60))
        return f"{minutes} minutes"
    if hours < 48:
        return f"{hours} hour" + ("" if hours == 1 else "s")
    days = hours // 24
    return f"{days} day" + ("" if days == 1 else "s")


def load_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    state.setdefault("status", "ok")
    state.setdefault("since", None)
    state.setdefault("last_alert", None)
    state.setdefault("last_ok", None)
    return state


def save_state(state):
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, sort_keys=True)
        f.write("\n")


def decide(state, status, reason="", new=0, now=None):
    """Return the message to send, or None. Pure, so it can be tested."""
    now = now or _now()
    previous = state.get("status", "ok")

    if status == "failed":
        if previous != "failed":
            since = now
            last_ok = _parse(state.get("last_ok"))
            behind = f" The last good refresh was at {clock(last_ok)}." if last_ok else ""
            return (f"FaselHD: the refresh failed at {clock(since)}"
                    f" ({reason or 'unknown error'}).{behind} "
                    f"Nothing new is being added. It retries every 30 minutes, "
                    f"and I will tell you once a day if it keeps failing.")
        last_alert = _parse(state.get("last_alert"))
        if last_alert is None or (now - last_alert).total_seconds() >= REMIND_AFTER_HOURS * 3600:
            since = _parse(state.get("since"))
            return (f"FaselHD: still failing after {span(since, now)}"
                    f" ({reason or 'unknown error'}). Nothing new since "
                    f"{clock(_parse(state.get('last_ok')))}.")
        return None

    if previous == "failed":
        since = _parse(state.get("since"))
        added = f" {new} new title{'s' if new != 1 else ''} added." if new else ""
        return (f"FaselHD: the refresh is working again at {clock(now)} after "
                f"{span(since, now)}.{added}")
    return None


def send(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat:
        raise RuntimeError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set")
    body = json.dumps({"chat_id": chat, "text": text,
                       "disable_web_page_preview": True}).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=body,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main(argv=None):
    parser = argparse.ArgumentParser(description="FaselHD refresh alerts")
    parser.add_argument("--status", choices=["ok", "failed"], required=True)
    parser.add_argument("--reason", default="", help="why it failed, one short phrase")
    parser.add_argument("--new", type=int, default=0, help="titles added since the last good run")
    parser.add_argument("--dry-run", action="store_true", help="print the message, send nothing")
    args = parser.parse_args(argv)

    state = load_state()
    now = _now()
    message = decide(state, args.status, args.reason, args.new, now)

    if args.status == "ok":
        state["last_ok"] = _iso(now)
    state["status"] = args.status
    if args.status == "failed" and not state.get("since"):
        state["since"] = _iso(now)
    if args.status == "ok":
        state["since"] = None

    if message is None:
        print("no alert: nothing changed enough to say")
    elif args.dry_run:
        print("would send:", message)
    else:
        result = send(message)
        ok = bool(result and result.get("ok"))
        print(("sent: " if ok else "send failed: ") + message)
        if ok:
            state["last_alert"] = _iso(now)

    if not args.dry_run:
        save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
