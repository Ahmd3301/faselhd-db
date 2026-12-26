#!/usr/bin/env python3
"""Push FaselHD data to Supabase Postgres in single-request batches.

Replaces d1_push.py (Cloudflare D1 removed).
- FULL  (--full):        backfill from output/*.json, ord = 1..N per section
- DELTA (default):       new items from output/.delta/*.json,
                         ord reserved below current MIN(ord) so newest stays first
                         under ORDER BY ord ASC (same contract as D1).
- RECONCILE (always, after the delta/full push): every section file under
  output/<Source>/*.json is matched against Supabase in count and order
  (ord = rank). Delta-only sync cannot see manual edits or backfill fixes
  to the files (the Krmzy 192-vs-196 miss), so the file is the truth here.
  Only missing rows and rows whose ord differs are written; a section that
  already matches exactly is not written at all. poster_ws/poster_cf are
  never sent, so hosted posters are preserved. Rows in Supabase that are
  absent from the file are reported and kept, never deleted: a partial or
  truncated file must not be able to wipe a section.
- Each batch of up to BATCH_SIZE rows = ONE HTTP request
  (POST /rest/v1/items?on_conflict=section_key,slug, ignore_duplicates=True
   == INSERT OR IGNORE).

Env (GitHub Secrets in CI):
  SUPABASE_URL                https://<ref>.supabase.co
  SUPABASE_SERVICE_ROLE_KEY   sb_secret_... (or legacy service_role JWT)
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Source roots in scrape order (FaselHD, TopCinma, Ostora, Krmzy).
SOURCE_ROOTS = [
    os.path.join(BASE_DIR, "output", "FaselHD"),
    os.path.join(BASE_DIR, "output", "TopCinma"),
    os.path.join(BASE_DIR, "output", "Ostora"),
    os.path.join(BASE_DIR, "output", "Krmzy"),
]

BATCH_SIZE = 1000

# Reconcile reads (slug, ord) in pages of this size. PostgREST caps a single
# response (1000 rows by default), so a plain range(0, 9999) would silently
# truncate FaselHD-sized sections; paging is what makes the read exact.
RECONCILE_PAGE = 1000
# A file holding less than this fraction of the rows Supabase has (for a
# section with at least PARTIAL_MIN_ROWS rows) is treated as partial or
# truncated: the section is reported and left completely untouched rather
# than renumbered from a suspect file. Nothing is ever deleted either way.
PARTIAL_FRACTION = 0.5
PARTIAL_MIN_ROWS = 100


def eprint(*args, **kwargs):
    print(*args, flush=True, **kwargs)


def get_client():
    try:
        from supabase import create_client
    except ImportError:
        eprint("ERROR: supabase package not installed (pip install -r requirements.txt)")
        sys.exit(1)
    url = os.environ.get("SUPABASE_URL", "").strip()
    key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "") or
           os.environ.get("SUPABASE_SECRET_KEY", "")).strip()
    if not url or not key:
        eprint("ERROR: missing SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY env vars")
        sys.exit(1)
    return create_client(url, key)


def load_section(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def collect_items(full_mode):
    """Collect {section: items} from every source root.

    FULL: <root>/*.json ; DELTA: <root>/.delta/*.json (missing .delta = skip root).
    TopCinma items carry name+link only — img defaults to "" (NOT NULL safe).
    """
    sections = {}
    for root in SOURCE_ROOTS:
        src_dir = root if full_mode else os.path.join(root, ".delta")
        if not os.path.isdir(src_dir):
            continue
        for fname in sorted(os.listdir(src_dir)):
            if not fname.endswith(".json"):
                continue
            with open(os.path.join(src_dir, fname), "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            items = data.get("items") or []
            key = data.get("section") or fname[:-5]
            sections.setdefault(key, []).extend(items)
    return sections or None


def query_min_ord(client, section):
    try:
        res = (client.table("items").select("ord")
               .eq("section_key", section).order("ord").limit(1).execute())
    except Exception as e:
        eprint(f"ERROR: cannot read MIN(ord) for {section}: {e}")
        eprint("HINT: run supabase_schema.sql in Supabase Dashboard > SQL Editor first.")
        sys.exit(1)
    rows = res.data or []
    return int(rows[0]["ord"]) if rows else 0


def to_row(section, item, ord, include_posters=False):
    row = {
        "section_key": section,
        "slug": item.get("slug"),
        "name": item.get("name"),
        "img": item.get("img") or "",
        "link": item.get("link"),
        "ord": ord,
    }
    if include_posters:
        row["poster_ws"] = item.get("poster_ws") or item.get("img") or ""
        row["poster_cf"] = item.get("poster_cf") or ""
    if item.get("added_at"):
        row["added_at"] = item.get("added_at")
    return row


def poster_columns_available(client):
    """True when poster_ws/poster_cf exist (migration applied)."""
    try:
        client.table("items").select("poster_cf").limit(1).execute()
        return True
    except Exception as e:  # noqa: BLE001
        eprint("NOTE: poster_ws/poster_cf columns unavailable "
               "(run supabase_posters_migration.sql); pushing without them. "
               f"({str(e)[:120]})")
        return False


def build_rows(sections, full_mode, client, include_posters=False):
    all_rows = {}
    for section, items in sections.items():
        valid = [it for it in items if it.get("slug")]
        total = len(valid)
        if full_mode:
            next_ord = 1
        else:
            current_min = query_min_ord(client, section)
            # Delta items are newest-first; the newest must get the smallest
            # ord so it appears first under ORDER BY ord ASC.
            next_ord = current_min - total
        rows = []
        for item in valid:
            rows.append(to_row(section, item, next_ord, include_posters))
            next_ord += 1
        all_rows[section] = rows
    return all_rows


def push_rows(client, all_rows):
    for section, rows in all_rows.items():
        if not rows:
            continue
        for i in range(0, len(rows), BATCH_SIZE):
            chunk = rows[i:i + BATCH_SIZE]
            try:
                client.table("items").upsert(
                    chunk,
                    on_conflict="section_key,slug",
                    ignore_duplicates=True,
                ).execute()
            except Exception as e:
                eprint(f"ERROR upsert {section} rows {i}-{i + len(chunk)}: {e}")
                eprint("FAILED: delta files kept for retry")
                sys.exit(1)
            eprint("  pushed %s [%d/%d] (1 request)" % (section, i + len(chunk), len(rows)))


def section_files():
    """[(section_key, path)] for every output/<Source>/*.json, scrape order."""
    found = []
    for root in SOURCE_ROOTS:
        if not os.path.isdir(root):
            continue
        for fname in sorted(os.listdir(root)):
            if fname.endswith(".json"):
                found.append((fname[:-5], os.path.join(root, fname)))
    return found


def desired_items(path):
    """File items in display order, or (None, reason) when unusable.

    Order is rank order when every item carries a unique integer rank,
    otherwise file order. Duplicate slugs keep their first occurrence.
    An empty/corrupt file returns None so the caller skips the section
    instead of reconciling Supabase down to nothing.
    """
    try:
        data = load_section(path)
    except Exception as e:  # noqa: BLE001
        return None, "unreadable (%s)" % str(e)[:120]
    raw = data.get("items") if isinstance(data, dict) else None
    if not raw:
        return None, "no items in file"
    items, seen = [], set()
    for it in raw:
        slug = it.get("slug") if isinstance(it, dict) else None
        if not slug or slug in seen:
            continue
        seen.add(slug)
        items.append(it)
    if not items:
        return None, "no items with a slug"
    ranks = [it.get("rank") for it in items]
    if all(isinstance(r, int) and not isinstance(r, bool) for r in ranks) \
            and len(set(ranks)) == len(ranks):
        items.sort(key=lambda it: it["rank"])
    return items, ""


def fetch_current(client, section):
    """All (slug, ord) pairs for a section, ord ASC, read in exact pages."""
    pairs, start = [], 0
    while True:
        res = (client.table("items").select("slug,ord")
               .eq("section_key", section).order("ord").order("slug")
               .range(start, start + RECONCILE_PAGE - 1).execute())
        rows = res.data or []
        pairs.extend((r["slug"], int(r["ord"])) for r in rows)
        if len(rows) < RECONCILE_PAGE:
            return pairs
        start += RECONCILE_PAGE


def reconcile_section(client, section, path):
    """Match one section in Supabase to its file: count + ord = rank.

    Returns a summary dict. Writes only rows that are missing or whose ord
    differs from rank; writes nothing when the section already matches.
    poster_ws/poster_cf are never sent (hosted posters survive), added_at
    is never sent (existing values survive, new rows take the DB default),
    and rows absent from the file are kept and reported, never deleted.
    """
    summary = {"section": section, "status": "error", "desired": 0,
               "before": 0, "after": 0, "written": 0, "extra": 0,
               "missing": 0, "detail": ""}
    items, reason = desired_items(path)
    if items is None:
        summary.update(status="skipped", detail=reason)
        eprint("  reconcile %-18s SKIPPED: %s" % (section, reason))
        return summary
    desired = [(it["slug"], i + 1) for i, it in enumerate(items)]
    summary["desired"] = len(desired)
    try:
        before = fetch_current(client, section)
    except Exception as e:  # noqa: BLE001
        summary["detail"] = "read failed: %s" % str(e)[:160]
        eprint("  reconcile %-18s ERROR %s" % (section, summary["detail"]))
        return summary
    summary["before"] = summary["after"] = len(before)
    current_ord = dict(before)
    desired_slugs = {slug for slug, _ in desired}
    extra = [slug for slug, _ in before if slug not in desired_slugs]
    summary["extra"] = len(extra)
    to_write = [(it, rank) for it, (slug, rank) in zip(items, desired)
                if current_ord.get(slug) != rank]
    summary["missing"] = sum(1 for slug, _ in desired
                             if slug not in current_ord)
    if len(before) >= PARTIAL_MIN_ROWS and \
            len(desired) < PARTIAL_FRACTION * len(before):
        summary.update(
            status="skipped",
            detail="file has %d rows vs %d in Supabase; treated as partial, "
                   "section left untouched" % (len(desired), len(before)))
        eprint("  reconcile %-18s SKIPPED: %s" % (section, summary["detail"]))
        return summary
    if not to_write:
        summary["status"] = "exact"
        eprint("  reconcile %-18s exact (%d rows, ord=rank, extra kept=%d)"
               % (section, len(desired), len(extra)))
        return summary
    # Uniform keys in every row: PostgREST fills a key missing from some
    # rows of an upsert batch with the column default and would write that
    # default over existing values on conflict.
    rows = [{
        "section_key": section,
        "slug": it["slug"],
        "name": it.get("name") or "",
        "img": it.get("img") or "",
        "link": it.get("link") or "",
        "ord": rank,
    } for it, rank in to_write]
    for i in range(0, len(rows), BATCH_SIZE):
        chunk = rows[i:i + BATCH_SIZE]
        # Upsert is idempotent, so a transient failure (timeout, 5xx) is
        # safe to retry; run 4490 lost two whole sections to one failed
        # first batch each. Three attempts, then report the section.
        last_error = None
        for attempt in range(3):
            try:
                client.table("items").upsert(
                    chunk, on_conflict="section_key,slug",
                    ignore_duplicates=False).execute()
                last_error = None
                break
            except Exception as e:  # noqa: BLE001
                last_error = e
                if attempt < 2:
                    time.sleep(2 * (attempt + 1))
        if last_error is not None:
            summary["detail"] = "upsert rows %d-%d failed after 3 tries: %s" % (
                i, i + len(chunk), str(last_error)[:160])
            summary["written"] = i
            eprint("  reconcile %-18s ERROR %s" % (section, summary["detail"]))
            return summary
    summary["written"] = len(rows)
    try:
        after = fetch_current(client, section)
    except Exception as e:  # noqa: BLE001
        summary["detail"] = "read-back failed: %s" % str(e)[:160]
        eprint("  reconcile %-18s ERROR %s" % (section, summary["detail"]))
        return summary
    summary["after"] = len(after)
    exact = [pair for pair in after if pair[0] in desired_slugs] == desired
    summary["status"] = "updated" if exact else "error"
    if not exact:
        summary["detail"] = "read-back does not match file order"
    eprint("  reconcile %-18s before=%d after=%d desired=%d written=%d "
           "missing=%d extra kept=%d exact=%s"
           % (section, len(before), len(after), len(desired), len(rows),
              summary["missing"], len(extra), exact))
    return summary


def reconcile_all(client):
    """Reconcile every section file; returns (summaries, failed_count).

    One section failing does not stop the rest, but the caller exits
    non-zero afterwards so the run is visibly failed, not silently partial.
    A one-block summary is appended to update_log.txt (not in the
    "Run: ... [tag]" shape, so the Telegram report parser ignores it as a
    scraper block); telegram_notify folds it into report_state.json as
    the durable receipt.
    """
    files = section_files()
    try:
        res = client.table("sections").select("key").execute()
        known_sections = {r["key"] for r in (res.data or [])}
    except Exception as e:  # noqa: BLE001
        known_sections = None
        eprint("  reconcile: cannot list sections (%s); continuing"
               % str(e)[:120])
    summaries = []
    for section, path in files:
        if known_sections is not None and section not in known_sections:
            eprint("  reconcile %-18s SKIPPED: not a known section" % section)
            summaries.append({"section": section, "status": "skipped",
                              "desired": 0, "before": 0, "after": 0,
                              "written": 0, "extra": 0, "missing": 0,
                              "detail": "not a known section"})
            continue
        summaries.append(reconcile_section(client, section, path))
    failed = [x for x in summaries if x["status"] == "error"]
    total_desired = sum(x["desired"] for x in summaries)
    total_written = sum(x["written"] for x in summaries)
    eprint("  reconcile: %d sections, %d file rows, %d written, %d failed"
           % (len(summaries), total_desired, total_written, len(failed)))
    try:
        lines = ["Supabase reconcile: %s" % datetime.now(timezone.utc)
                 .strftime("%Y-%m-%dT%H:%M:%SZ")]
        for x in summaries:
            lines.append(
                "reconcile %-18s %s desired=%d before=%d after=%d "
                "written=%d missing=%d extra=%d%s"
                % (x["section"], x["status"], x["desired"], x["before"],
                   x["after"], x["written"], x["missing"], x["extra"],
                   (" " + x["detail"]) if x["detail"] else ""))
        lines.append("reconcile total: sections=%d file_rows=%d written=%d "
                     "failed=%d" % (len(summaries), total_desired,
                                    total_written, len(failed)))
        lines.append("")
        with open(os.path.join(BASE_DIR, "update_log.txt"), "a",
                  encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception as e:  # noqa: BLE001
        eprint("  reconcile: could not append update_log.txt (%s)"
               % str(e)[:120])
    return summaries, len(failed)


def verify_counts(client, all_rows):
    for section, rows in all_rows.items():
        if not rows:
            continue
        try:
            res = (client.table("items").select("id", count="exact")
                   .eq("section_key", section).limit(0).execute())
            eprint("  verify %-15s count=%s" % (section, res.count))
        except Exception as e:
            eprint(f"  WARN verify {section}: {e}")


def main():
    parser = argparse.ArgumentParser(description="Push FaselHD data to Supabase")
    parser.add_argument("--full", action="store_true",
                        help="Full backfill from output/*.json instead of .delta files")
    parser.add_argument("--keep-delta", action="store_true",
                        help="Do not delete delta files after success")
    args = parser.parse_args()

    sections = collect_items(args.full) or {}
    total = sum(len(v) for v in sections.values())
    eprint("Mode: %s | sections=%d | items=%d" % (
        "FULL" if args.full else "DELTA", len(sections), total))

    client = get_client()
    include_posters = poster_columns_available(client)
    all_rows = build_rows(sections, args.full, client, include_posters=include_posters)
    if any(all_rows.values()):
        push_rows(client, all_rows)
        verify_counts(client, all_rows)
    else:
        eprint("No delta/full rows to push")
    # Even with no delta (e.g. an output file was updated outside the
    # scrapers), every section must match its file in count and order.
    _summaries, reconcile_failed = reconcile_all(client)
    if reconcile_failed:
        eprint("FAILED: reconcile failed for %d section(s); "
               "delta files kept for retry" % reconcile_failed)
        sys.exit(1)

    if not args.full and not args.keep_delta:
        import shutil
        for root in SOURCE_ROOTS:
            delta = os.path.join(root, ".delta")
            if os.path.isdir(delta):
                shutil.rmtree(delta, ignore_errors=True)
        eprint("Delta files removed")

    counts = ",".join("%s=%d" % (k, len(v)) for k, v in all_rows.items())
    eprint("Done at %s [%s]" % (datetime.now(timezone.utc).isoformat(), counts))


if __name__ == "__main__":
    main()
