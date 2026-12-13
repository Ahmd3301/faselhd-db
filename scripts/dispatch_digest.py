#!/usr/bin/env python3
"""Ask GitHub for the daily digest when it is due and has not run yet.

The cron in daily_digest.yml is best-effort and it missed its only daily slot
on 2026-12-13. The update workflow, however, is dispatched every 30 minutes by
an external scheduler, so the first run at or after 19:00 UTC asks for the
digest instead of trusting the cron.

Run from the update workflow (GH_TOKEN is the workflow token, with
permissions: actions: write) or by hand with a PAT.

  python scripts/dispatch_digest.py            # dispatch only if due and missing
  python scripts/dispatch_digest.py --force    # dispatch regardless (proof, recovery)
  python scripts/dispatch_digest.py --dry-run  # say what it would do
"""
import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone

WORKFLOW = "daily_digest.yml"
# 19:00 UTC is 21:00 Cairo. After 22:00 UTC the report state has rolled to the
# next Cairo day, so a late digest would describe a day with no runs in it.
WINDOW_START_HOUR = 19
WINDOW_END_HOUR = 22


def _api(method, url, token, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw) if raw.strip() else {}


def digest_ran_today(token, repo, now):
    """True when a digest run already exists for the current UTC day."""
    url = (f"https://api.github.com/repos/{repo}/actions/workflows/{WORKFLOW}"
           f"/runs?per_page=20")
    runs = _api("GET", url, token).get("workflow_runs", [])
    today = now.strftime("%Y-%m-%d")
    for run in runs:
        if (run.get("created_at") or "").startswith(today) and \
                run.get("conclusion") != "cancelled":
            return run.get("id"), run.get("created_at")
    return None, None


def dispatch(token, repo, ref="main"):
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{WORKFLOW}/dispatches"
    _api("POST", url, token, {"ref": ref})
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description="Dispatch the daily digest when due")
    parser.add_argument("--force", action="store_true", help="dispatch even if one already ran today")
    parser.add_argument("--dry-run", action="store_true", help="say what it would do")
    args = parser.parse_args(argv)

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    repo = os.environ.get("GH_REPO") or os.environ.get("GITHUB_REPOSITORY") or ""
    if not token or not repo:
        print("GH_TOKEN and GH_REPO must be set")
        return 2

    now = datetime.now(timezone.utc)
    if not args.force and not (WINDOW_START_HOUR <= now.hour < WINDOW_END_HOUR):
        print(f"not due: {now.strftime('%H:%M')} UTC is outside "
              f"{WINDOW_START_HOUR}:00-{WINDOW_END_HOUR}:00")
        return 0

    run_id, created = digest_ran_today(token, repo, now)
    if run_id and not args.force:
        print(f"digest already ran today: run {run_id} at {created}, nothing to do")
        return 0

    if args.dry_run:
        print(f"would dispatch {WORKFLOW} on main")
        return 0

    dispatch(token, repo)
    print(f"dispatched {WORKFLOW} on main at {now.strftime('%Y-%m-%dT%H:%M:%SZ')}"
          + (" (forced)" if args.force else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
