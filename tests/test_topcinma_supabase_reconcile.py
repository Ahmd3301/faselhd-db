"""TopCinma fixed-depth scan + generalized Supabase reconcile.

Regression tests for two silent-miss bugs:
1. TopCinma stopped scanning at the first known slug (movies and series),
   so a new title sitting below a known one was never recorded.
2. Only kr-series was reconciled against its file in Supabase; every other
   section reached Supabase through .delta files only, so manual file
   edits never arrived.
"""
import json
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import parsel  # noqa: F401
except ImportError:  # local runs without requirements installed
    sys.modules["parsel"] = types.SimpleNamespace(Selector=object)

import supabase_push
import topcinma_update as tc


def item(slug, rank=None, **kw):
    it = {"slug": slug, "name": slug, "link": "https://x/" + slug,
          "img": "https://img/" + slug}
    if rank is not None:
        it["rank"] = rank
    it.update(kw)
    return it


# ---------------------------------------------------------------- TopCinma

def _tc_env(monkeypatch, tmp_path, known_slugs):
    monkeypatch.setattr(tc, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(tc, "DELTA_DIR", str(tmp_path / ".delta"))
    monkeypatch.setattr(tc.time, "sleep", lambda *_: None)
    db = {"section": "x", "total": len(known_slugs),
          "items": [item(s, i + 1) for i, s in enumerate(known_slugs)]}
    return db


def test_rest_scan_collects_new_below_known(monkeypatch, tmp_path):
    db = _tc_env(monkeypatch, tmp_path, ["k1", "k2", "k3", "k4"])
    (tmp_path / "tc-movies-foreign.json").write_text(json.dumps(db))
    monkeypatch.setattr(tc, "REST_PER_PAGE", 3)
    pages = {
        1: ([item("k1"), item("new1"), item("k2")], 3),
        2: ([item("k3"), item("new2"), item("new1")], 3),  # dup new1
        3: ([item("new3"), item("k4")], 3),
    }
    calls = []
    monkeypatch.setattr(tc, "fetch_rest_page",
                        lambda wp, page: (calls.append(page), pages[page])[1])
    cfg = {"key": "tc-movies-foreign", "kind": "rest", "wp_id": 3}
    result = tc.update_rest_section(cfg, dry_run=False, full=False)
    assert result == {"section": "tc-movies-foreign", "status": "updated",
                      "new_count": 3}
    assert calls == [1, 2, 3]
    saved = json.loads((tmp_path / "tc-movies-foreign.json").read_text())
    assert [i["slug"] for i in saved["items"]] == [
        "new1", "new2", "new3", "k1", "k2", "k3", "k4"]
    assert [i["rank"] for i in saved["items"]] == [1, 2, 3, 4, 5, 6, 7]
    delta = json.loads((tmp_path / ".delta" / "tc-movies-foreign.json")
                       .read_text())
    assert [i["slug"] for i in delta["items"]] == ["new1", "new2", "new3"]


def test_html_scan_collects_new_below_known(monkeypatch, tmp_path):
    db = _tc_env(monkeypatch, tmp_path, ["k1", "k2"])
    (tmp_path / "tc-series-foreign.json").write_text(json.dumps(db))
    pages = {
        1: ([item("k1"), item("new1")], 2),
        2: ([item("new2"), item("k2")], 2),
    }
    calls = []
    monkeypatch.setattr(tc, "fetch_html_page",
                        lambda slug, page: (calls.append(page), pages[page])[1])
    cfg = {"key": "tc-series-foreign", "kind": "html", "wp_id": 7,
           "cat_slug": "x"}
    result = tc.update_html_section(cfg, dry_run=False, full=False)
    assert result["new_count"] == 2
    assert calls == [1, 2]
    saved = json.loads((tmp_path / "tc-series-foreign.json").read_text())
    assert [i["slug"] for i in saved["items"]] == ["new1", "new2", "k1", "k2"]


def test_scan_is_fixed_depth_and_capped(monkeypatch, tmp_path):
    """All-known pages still walk the whole window; the window is capped."""
    db = _tc_env(monkeypatch, tmp_path, ["k%d" % i for i in range(50)])
    (tmp_path / "tc-movies-asian.json").write_text(json.dumps(db))
    monkeypatch.setattr(tc, "REST_PER_PAGE", 2)
    calls = []

    def fake(wp, page):
        calls.append(page)
        return [item("k%d" % (page * 2)), item("k%d" % (page * 2 + 1))], 99

    monkeypatch.setattr(tc, "fetch_rest_page", fake)
    cfg = {"key": "tc-movies-asian", "kind": "rest", "wp_id": 4}
    result = tc.update_rest_section(cfg, dry_run=False, full=False)
    assert result["status"] == "no_changes"
    assert calls == list(range(1, tc.MAX_SCAN_PAGES + 1))


# ---------------------------------------------------------------- Supabase

class FakeQuery:
    def __init__(self, client, table):
        self.client, self.table = client, table
        self.filters, self.orders, self.rng = {}, [], None
        self.upsert_rows, self.ignore = None, None

    def select(self, *_a, **_k):
        return self

    def eq(self, col, val):
        self.filters[col] = val
        return self

    def order(self, col):
        self.orders.append(col)
        return self

    def range(self, a, b):
        self.rng = (a, b)
        return self

    def limit(self, _n):
        return self

    def upsert(self, rows, on_conflict=None, ignore_duplicates=None):
        self.upsert_rows, self.ignore = rows, ignore_duplicates
        return self

    def execute(self):
        c = self.client
        if self.upsert_rows is not None:
            c.upsert_calls.append([dict(r) for r in self.upsert_rows])
            for row in self.upsert_rows:
                key = (row["section_key"], row["slug"])
                if key in c.items and self.ignore:
                    continue
                merged = dict(c.items.get(key, {}))
                merged.update(row)
                c.items[key] = merged
            return types.SimpleNamespace(data=[])
        if self.table == "sections":
            return types.SimpleNamespace(
                data=[{"key": k} for k in c.sections])
        rows = [r for (sec, _), r in c.items.items()
                if sec == self.filters.get("section_key")]
        for col in reversed(self.orders):
            rows.sort(key=lambda r: r[col])
        if self.rng:
            a, b = self.rng
            rows = rows[a:b + 1]  # PostgREST range is inclusive
        return types.SimpleNamespace(
            data=[{"slug": r["slug"], "ord": r["ord"]} for r in rows],
            count=len(rows))


class FakeClient:
    def __init__(self, sections=()):
        self.items = {}       # (section, slug) -> row
        self.sections = list(sections)
        self.upsert_calls = []

    def table(self, name):
        return FakeQuery(self, name)

    def seed(self, section, slug, ord_, **kw):
        row = {"section_key": section, "slug": slug, "name": slug,
               "img": "old-img", "link": "old-link", "ord": ord_,
               "poster_ws": "ws-" + slug, "poster_cf": "cf-" + slug,
               "added_at": "2020-01-01T00:00:00Z"}
        row.update(kw)
        self.items[(section, slug)] = row


def write_section(tmp_path, section, items):
    path = tmp_path / (section + ".json")
    path.write_text(json.dumps({"section": section, "items": items}))
    return str(path)


def test_reconcile_exact_writes_nothing(tmp_path):
    client = FakeClient()
    for i, s in enumerate(["a", "b", "c"]):
        client.seed("fd-movies", s, i + 1)
    path = write_section(tmp_path, "fd-movies",
                         [item(s, i + 1) for i, s in enumerate("abc")])
    summary = supabase_push.reconcile_section(client, "fd-movies", path)
    assert summary["status"] == "exact"
    assert client.upsert_calls == []


def test_reconcile_missing_and_shift_preserves_posters(tmp_path):
    client = FakeClient()
    # delta-style ords: existing rows below zero, one file row missing,
    # one extra row in Supabase that must be kept, never deleted.
    client.seed("tc-movies-foreign", "b", -2)
    client.seed("tc-movies-foreign", "c", -1)
    client.seed("tc-movies-foreign", "extra", 50)
    path = write_section(tmp_path, "tc-movies-foreign",
                         [item("a", 1), item("b", 2), item("c", 3)])
    summary = supabase_push.reconcile_section(
        client, "tc-movies-foreign", path)
    assert summary["status"] == "updated"
    assert summary["missing"] == 1 and summary["extra"] == 1
    written = [r for call in client.upsert_calls for r in call]
    assert [(r["slug"], r["ord"]) for r in written] == [
        ("a", 1), ("b", 2), ("c", 3)]
    for row in written:  # posters / added_at are never sent
        assert "poster_cf" not in row and "poster_ws" not in row
        assert "added_at" not in row
    assert client.items[("tc-movies-foreign", "b")]["poster_cf"] == "cf-b"
    assert client.items[("tc-movies-foreign", "b")]["added_at"] == \
        "2020-01-01T00:00:00Z"
    assert ("tc-movies-foreign", "extra") in client.items  # kept
    # second run: exact despite the extra row, so no write at all
    client.upsert_calls.clear()
    again = supabase_push.reconcile_section(client, "tc-movies-foreign", path)
    assert again["status"] == "exact" and again["extra"] == 1
    assert client.upsert_calls == []


def test_reconcile_partial_file_is_skipped(tmp_path):
    client = FakeClient()
    for i in range(1000):
        client.seed("fd-movies", "s%d" % i, i + 1)
    path = write_section(tmp_path, "fd-movies",
                         [item("s%d" % i, i + 1) for i in range(10)])
    summary = supabase_push.reconcile_section(client, "fd-movies", path)
    assert summary["status"] == "skipped"
    assert client.upsert_calls == []
    assert len(client.items) == 1000  # nothing deleted


def test_reconcile_empty_and_corrupt_files_are_skipped(tmp_path):
    client = FakeClient()
    client.seed("fd-movies", "a", 1)
    empty = write_section(tmp_path, "fd-movies", [])
    assert supabase_push.reconcile_section(
        client, "fd-movies", empty)["status"] == "skipped"
    corrupt = tmp_path / "fd-series.json"
    corrupt.write_text("{not json")
    assert supabase_push.reconcile_section(
        client, "fd-series", str(corrupt))["status"] == "skipped"
    assert client.upsert_calls == []


def test_reconcile_paginates_large_section(tmp_path):
    client = FakeClient()
    n = 2500
    for i in range(n):
        client.seed("fd-movies", "s%04d" % i, i + 1)
    path = write_section(tmp_path, "fd-movies",
                         [item("s%04d" % i, i + 1) for i in range(n)])
    summary = supabase_push.reconcile_section(client, "fd-movies", path)
    assert summary["status"] == "exact" and summary["before"] == n
    assert client.upsert_calls == []
    # one wrong ord at the very end: exactly one row written
    client.items[("fd-movies", "s2499")]["ord"] = 99999
    summary = supabase_push.reconcile_section(client, "fd-movies", path)
    assert summary["status"] == "updated" and summary["written"] == 1


def test_desired_items_rank_order_and_dedup(tmp_path):
    path = write_section(tmp_path, "kr-series",
                         [item("b", 2), item("a", 1), item("a", 3),
                          {"name": "no slug"}])
    items, reason = supabase_push.desired_items(path)
    assert [i["slug"] for i in items] == ["a", "b"] and reason == ""


def test_reconcile_all_skips_unknown_and_logs(monkeypatch, tmp_path):
    root = tmp_path / "output" / "FaselHD"
    root.mkdir(parents=True)
    (root / "fd-movies.json").write_text(json.dumps(
        {"section": "fd-movies", "items": [item("a", 1)]}))
    (root / "zz-unknown.json").write_text(json.dumps(
        {"section": "zz-unknown", "items": [item("a", 1)]}))
    monkeypatch.setattr(supabase_push, "SOURCE_ROOTS", [str(root)])
    monkeypatch.setattr(supabase_push, "BASE_DIR", str(tmp_path))
    client = FakeClient(sections=["fd-movies"])
    summaries, failed = supabase_push.reconcile_all(client)
    assert failed == 0
    by_section = {s["section"]: s["status"] for s in summaries}
    assert by_section == {"fd-movies": "updated", "zz-unknown": "skipped"}
    log = (tmp_path / "update_log.txt").read_text()
    assert "reconcile fd-movies" in log and "reconcile total:" in log
    # the block must not look like a scraper block to the report parser
    assert "Run:" not in log and "[faselhd]" not in log


def test_first_page_empty_is_error_not_no_changes(monkeypatch, tmp_path):
    db = _tc_env(monkeypatch, tmp_path, ["k1"])
    (tmp_path / "tc-movies-foreign.json").write_text(json.dumps(db))
    monkeypatch.setattr(tc, "fetch_rest_page", lambda wp, page: ([], 0))
    cfg = {"key": "tc-movies-foreign", "kind": "rest", "wp_id": 3}
    assert tc.update_rest_section(cfg, False, False)["status"] == "error"
    (tmp_path / "tc-series-foreign.json").write_text(json.dumps(db))
    monkeypatch.setattr(tc, "fetch_html_page", lambda slug, page: ([], 1))
    cfg = {"key": "tc-series-foreign", "kind": "html", "wp_id": 7,
           "cat_slug": "x"}
    assert tc.update_html_section(cfg, False, False)["status"] == "error"


def test_parse_reconcile_block_receipt(monkeypatch, tmp_path):
    import telegram_notify as tn
    log = tmp_path / "update_log.txt"
    log.write_text(
        "Run: 2026-12-25T23:01:24Z [topcinma]\n"
        "[tc-movies-foreign] +0  -> skipped\n\n"
        "Supabase reconcile: 2026-12-25T23:02:40Z\n"
        "reconcile fd-movies          updated desired=9000 before=8999 "
        "after=9000 written=9000 missing=1 extra=0\n"
        "reconcile kr-series          exact desired=196 before=196 "
        "after=196 written=0 missing=0 extra=0\n"
        "reconcile total: sections=24 file_rows=40000 written=9000 failed=0\n\n")
    monkeypatch.setattr(tn, "LOG_PATH", str(log))
    parsed = tn.parse_reconcile_block()
    assert parsed["at"] == "2026-12-25T23:02:40Z"
    assert parsed["sections_count"] == 24 and parsed["written"] == 9000
    assert parsed["sections"]["fd-movies"]["after"] == 9000
    assert parsed["sections"]["kr-series"]["status"] == "exact"
    # scraper-block parsing is unaffected by the reconcile block
    blocks = tn.parse_blocks()
    assert blocks["topcinma"]["total_new"] == 0
    assert "faselhd" not in blocks


def test_reconcile_upsert_retries_transient_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(supabase_push.time, "sleep", lambda *_: None)
    client = FakeClient()
    client.seed("fd-movies", "a", -5)
    path = write_section(tmp_path, "fd-movies", [item("a", 1)])
    real_table = client.table
    attempts = {"n": 0}

    class FlakyQuery(FakeQuery):
        def execute(self):
            if self.upsert_rows is not None:
                attempts["n"] += 1
                if attempts["n"] < 3:
                    raise RuntimeError("transient 502")
            return super().execute()

    client.table = lambda name: FlakyQuery(client, name)
    summary = supabase_push.reconcile_section(client, "fd-movies", path)
    assert summary["status"] == "updated" and attempts["n"] == 3
    client.table = real_table
