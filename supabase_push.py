#!/usr/bin/env python3
"""Push FaselHD data to Supabase Postgres in single-request batches.

Replaces d1_push.py (Cloudflare D1 removed).
- FULL  (--full):        backfill from output/*.json, ord = 1..N per section
- DELTA (default):       new items from output/.delta/*.json,
                         ord reserved below current MIN(ord) so newest stays first
                         under ORDER BY ord ASC (same contract as D1).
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

# Krmzy only: the site listing order is the display order, and new series can
# appear anywhere in it (not just on top), so the delta contract (new rows
# below MIN(ord), existing rows untouched) cannot reproduce it. After every
# push, reconcile this one section exactly against its output file.
KRMZY_SECTION = "kr-series"
KRMZY_FILE = os.path.join(BASE_DIR, "output", "Krmzy", "kr-series.json")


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


def sync_krmzy(client, include_posters=False):
    """Reconcile kr-series in Supabase with output/Krmzy/kr-series.json.

    Desired state: exactly the file's items, ord = rank (site order).
    Reads current (slug, ord) once; if already exact, writes nothing.
    Otherwise one upsert (ignore_duplicates=False) inserts missing series
    and rewrites ord/name/img/link of existing ones. poster_cf is never
    sent, so hosted-poster URLs already in Supabase are preserved; new
    rows get poster_cf NULL, which the poster backfill picks up.
    Rows present in Supabase but absent from the file are reported, not
    deleted (a partial scrape must never delete known series).
    """
    if not os.path.isfile(KRMZY_FILE):
        eprint("  krmzy sync: %s missing, skipping" % KRMZY_FILE)
        return
    items = [it for it in load_section(KRMZY_FILE).get("items") or []
             if it.get("slug")]
    items.sort(key=lambda it: it.get("rank") or 0)
    desired = [(it["slug"], i + 1) for i, it in enumerate(items)]

    def current():
        res = (client.table("items").select("slug,ord")
               .eq("section_key", KRMZY_SECTION).order("ord")
               .range(0, 9999).execute())
        return [(r["slug"], int(r["ord"])) for r in (res.data or [])]

    before = current()
    if before == desired:
        eprint("  krmzy sync: already exact (%d rows, site order)" % len(desired))
        return
    extra = sorted({s for s, _ in before} - {s for s, _ in desired})
    if extra:
        eprint("  krmzy sync: %d rows in Supabase not in file (kept): %s"
               % (len(extra), ",".join(extra[:10])))
    rows = []
    for it, (_, rank) in zip(items, desired):
        row = to_row(KRMZY_SECTION, it, rank)
        if include_posters:
            row["poster_ws"] = it.get("img") or ""
        rows.append(row)
    for i in range(0, len(rows), BATCH_SIZE):
        chunk = rows[i:i + BATCH_SIZE]
        try:
            client.table("items").upsert(
                chunk, on_conflict="section_key,slug",
                ignore_duplicates=False).execute()
        except Exception as e:
            eprint(f"ERROR krmzy sync upsert rows {i}-{i + len(chunk)}: {e}")
            sys.exit(1)
    after = current()
    ok = [pair for pair in after if pair[0] in {s for s, _ in desired}] == desired
    eprint("  krmzy sync: before=%d after=%d desired=%d exact=%s"
           % (len(before), len(after), len(desired), ok))
    if not ok:
        eprint("ERROR: krmzy sync did not reach desired order")
        sys.exit(1)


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
    # Even with no delta (e.g. the output file was updated outside the
    # scraper), kr-series must match its file in count and site order.
    sync_krmzy(client, include_posters=include_posters)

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
