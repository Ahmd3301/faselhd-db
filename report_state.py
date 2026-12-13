"""Durable state for the auto-update reports.

Why this exists: the failure streak and the day's totals need memory that
outlives a single run. update_log.txt cannot provide it, because
github_push.py only commits when a section gained items, so during a quiet
spell the committed log stays frozen at the last run that had news (on
2026-12-13 the committed log was 37 hours behind the live reports).

Where it lives: an orphan branch, `report-state`, holding one file,
report_state.json. It is written with git plumbing (hash-object, mktree,
commit-tree, push), so the working tree, main and the scrapers' own commits
are never touched. Nothing else reads or writes that branch, so there is
nothing to race with, and no workflow watches it, so nothing can loop.

If the branch or the push is unavailable the report still goes out; state is
an input to the message, never a reason to lose one.
"""
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone

STATE_BRANCH = "report-state"
STATE_FILE = "report_state.json"
SOURCES = ("faselhd", "topcinma", "ostora", "krmzy")


def cairo_now(now=None):
    """The run time in Africa/Cairo, with a fixed offset if tzdata is missing."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return now.astimezone(ZoneInfo("Africa/Cairo"))
    except Exception:
        return now.astimezone(timezone(timedelta(hours=2)))


def parse_time(value):
    if not value:
        return datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def cairo_day(value=None):
    """The Cairo calendar date for a run time, as YYYY-MM-DD."""
    return cairo_now(parse_time(value)).date().isoformat()


def _day_block(day):
    return {
        "date": day,
        "runs": 0,
        "failed_runs": 0,
        "new_total": 0,
        "per_site": {tag: {"new": 0, "failed": 0} for tag in SOURCES},
        "longest_streak": {"site": None, "count": 0},
        "digest_sent": None,
    }


def mark_digest_sent(state, day=None):
    """Record that the day's digest went out, so a second trigger stays quiet."""
    day = day or state.get("day", {}).get("date")
    state.setdefault("day", {})["digest_sent"] = day
    return state


def digest_already_sent(state, day=None):
    day = day or state.get("day", {}).get("date")
    return bool(state.get("day", {}).get("digest_sent")) and \
        state["day"]["digest_sent"] == day


def empty_state(day=None):
    return {
        "version": 1,
        "updated_at": None,
        "last_run": None,
        "streaks": {tag: 0 for tag in SOURCES},
        "day": _day_block(day or cairo_day()),
    }


def _normalise(state):
    base = empty_state(state.get("day", {}).get("date"))
    for key, value in base.items():
        state.setdefault(key, value)
    for tag in SOURCES:
        state["streaks"].setdefault(tag, 0)
        state["day"]["per_site"].setdefault(tag, {"new": 0, "failed": 0})
    state["day"].setdefault("longest_streak", {"site": None, "count": 0})
    return state


def _git(args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


# commit-tree needs a committer identity. A CI runner has none configured, and
# the notify step does not set one, so every state save failed with
# "empty ident name" and the streaks never accumulated.
def _identity_args():
    name = os.environ.get("GIT_USER_NAME") or "faselhd-bot"
    email = os.environ.get("GIT_USER_EMAIL") or "faselhd-bot@users.noreply.github.com"
    return ["-c", f"user.name={name}", "-c", f"user.email={email}"]


def load_state(repo_dir=".", fetch=True):
    """Read the last committed state. Returns (state, found)."""
    day = cairo_day()
    if not fetch:
        return empty_state(day), False
    got = _git(["fetch", "--depth=1", "origin", STATE_BRANCH], repo_dir)
    if got.returncode != 0:
        return empty_state(day), False
    show = _git(["show", f"FETCH_HEAD:{STATE_FILE}"], repo_dir)
    if show.returncode != 0:
        return empty_state(day), False
    try:
        state = json.loads(show.stdout)
    except Exception:
        return empty_state(day), False
    if not isinstance(state, dict):
        return empty_state(day), False
    return _normalise(state), True


def update_state(state, run):
    """Fold one run into the state: streaks, day counters, last run.

    run = {"at": iso, "num": int, "sites": {tag: {"failed": bool, "new": int}}}
    """
    at = run.get("at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    day = cairo_day(at)
    if state["day"].get("date") != day:
        state["day"] = _day_block(day)

    state["day"]["runs"] += 1
    any_failed = False
    for tag, info in (run.get("sites") or {}).items():
        if tag not in SOURCES:
            continue
        failed = bool(info.get("failed"))
        new = int(info.get("new") or 0)
        state["day"]["per_site"][tag]["new"] += new
        state["day"]["new_total"] += new
        if failed:
            state["day"]["per_site"][tag]["failed"] += 1
            state["streaks"][tag] = int(state["streaks"].get(tag, 0)) + 1
            any_failed = True
        else:
            state["streaks"][tag] = 0
        streak = state["streaks"].get(tag, 0)
        if streak > state["day"]["longest_streak"].get("count", 0):
            state["day"]["longest_streak"] = {"site": tag, "count": streak}

    if any_failed:
        state["day"]["failed_runs"] += 1
    state["updated_at"] = at
    state["last_run"] = {"num": run.get("num"), "at": at}
    return state


def save_state(state, repo_dir=".", message=None, attempts=2):
    """Commit the state to the report-state branch. Returns (ok, detail)."""
    path = os.path.join(repo_dir, STATE_FILE + ".tmp")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, sort_keys=True)
        f.write("\n")
    try:
        blob = _git(["hash-object", "-w", path], repo_dir)
        if blob.returncode != 0:
            return False, f"hash-object failed: {blob.stderr.strip()}"
        blob_sha = blob.stdout.strip()
        tree_line = f"100644 blob {blob_sha}\t{STATE_FILE}\n"
        tree = subprocess.run(["git", "mktree"], cwd=repo_dir, input=tree_line,
                              capture_output=True, text=True)
        if tree.returncode != 0:
            return False, f"mktree failed: {tree.stderr.strip()}"
        tree_sha = tree.stdout.strip()

        detail = ""
        for attempt in range(attempts):
            # Re-read the branch tip on every attempt so a concurrent run that
            # pushed in between just moves our parent forward.
            got = _git(["fetch", "--depth=1", "origin", STATE_BRANCH], repo_dir)
            parent = _git(["rev-parse", "FETCH_HEAD"], repo_dir).stdout.strip() if got.returncode == 0 else ""
            msg = message or f"state: run {state.get('last_run', {}).get('num')} {state.get('updated_at')}"
            cmd = [*_identity_args(), "commit-tree", tree_sha, "-m", msg]
            if parent:
                cmd += ["-p", parent]
            commit = _git(cmd, repo_dir)
            if commit.returncode != 0:
                return False, f"commit-tree failed: {commit.stderr.strip()}"
            commit_sha = commit.stdout.strip()
            push = _git(["push", "origin", f"{commit_sha}:refs/heads/{STATE_BRANCH}"], repo_dir)
            if push.returncode == 0:
                return True, commit_sha
            detail = push.stderr.strip() or push.stdout.strip()
        return False, f"push failed after {attempts} attempts: {detail}"
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
