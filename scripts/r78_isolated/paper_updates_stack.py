#!/usr/bin/env python3
"""G04 真服務驗收；會清空本機 Supabase public/buckets，必須明確設定 R78_ISOLATED=1。"""
import argparse
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts/r76_isolated")]


def run():
    import paper_daily as P
    import paper_forward as F
    import paper_ledger as L
    from bt_cache_store import SupabaseStorage
    from stack import Stack

    pg = Stack()  # existing fixture accepts loopback endpoints only, real services only
    db = pg.client()
    store = SupabaseStorage(pg.url, pg.key, "r78-g04")
    store.ensure_bucket()
    checks = {}
    ds = ["2026-06-01"]
    while len(ds) < 25:
        ds.append(F.next_trading_day(ds[-1], F.tw_calendar.CLOSED))

    def step(day, activation=None):
        basis = L.base(db, day)
        inp = {"date": day, "bars": {"T001": [100, 101, 99, 100]}, "prev_close": {},
               "signals": [], "sector": {"T001": "合成"}, "expected": ["T001"]}
        sec = F.section(db, day, inp, activation=activation, today=day, closed=F.tw_calendar.CLOSED)
        P.save(db, {"日期": day, "版本": 3, "前瞻": sec}, "r78", base=basis)
        return sec

    def check(name, condition):
        checks[name] = bool(condition)
        if not condition:
            raise AssertionError(name)

    for i, day in enumerate(ds):
        step(day, ds[0] if i == 0 else None)
    check("initial_25_archives", len(L.archive_missing(db, store)) == 25)
    check("slim_15_rows", len(L.slim(db, store)["slimmed"]) == 15)
    check("unchanged_slim_no_duplicate_archive", L.archive_missing(db, store) == [])
    expected = {}
    for day in (ds[0], ds[10]):  # first is outside newest 20 rows, second is inside
        report = copy.deepcopy(P.load_report(db, day))
        full = F.restore(store, report["前瞻"]["帳封存"]["path"])
        report["檢討補正"] = "r78 synthetic review update " + day
        P.save(db, report, "r78-update", base=L.base(db, day))
        expected[day] = {**report, "前瞻": {**{k: v for k, v in report["前瞻"].items() if k != "帳封存"}, "帳": full["前瞻"]["帳"]}}
    paths = L.archive_missing(db, store)
    check("slim_updates_inside_and_outside_page_archived", len(paths) == 2)
    for path in paths:
        full = F.restore(store, path)
        check("full_books_roundtrip_" + full["日期"], full == expected[full["日期"]] and set(full["前瞻"]["帳"]) == {"base", "chuan3", "near120"})
    check("archive_updates_idempotent", L.archive_missing(db, store) == [])
    check("reslim_does_not_erase_updates", L.slim(db, store)["slimmed"] == [])
    # Simulated complete data loss: bypass trigger solely via isolated superuser SQL.
    pg.sql("set session_replication_role=replica; delete from public.ui_selftest_reports where summary like 'paper\\_daily:%'")
    check("restore_all_25", L.restore_chain(db, store)["restored"] == ds)
    for day, report in expected.items():
        check("restore_latest_review_and_full_book_" + day, P.load_report(db, day) == report)
    nxt = F.next_trading_day(ds[-1], F.tw_calendar.CLOSED)
    check("advance_after_restore", len(step(nxt)["帳"]["base"]["days"]) == 26)

    # Separate non-advanced reviews have no slimming to rescue a missed old page.
    pg.sql("set session_replication_role=replica; delete from public.ui_selftest_reports where summary like 'paper\\_daily:%'")
    store = SupabaseStorage(pg.url, pg.key, "r78-g04-unadvanced")
    store.ensure_bucket()
    for day in ds:
        P.save(db, {"日期": day, "前瞻": {"狀態": "尚未啟用"}})
    check("unadvanced_initial_25_archives", len(L.archive_missing(db, store)) == 25)
    report = copy.deepcopy(P.load_report(db, ds[0]))
    report["檢討補正"] = "r78 old page update"
    P.save(db, report, base=L.base(db, ds[0]))
    paths = L.archive_missing(db, store)
    check("unadvanced_old_page_archived", len(paths) == 1 and F.restore(store, paths[0]) == report)
    pg.sql("set session_replication_role=replica; delete from public.ui_selftest_reports where summary like 'paper\\_daily:%'")
    check("unadvanced_restore_all", len(L.restore_chain(db, store)["restored"]) == 25)
    check("unadvanced_restore_latest_review", P.load_report(db, ds[0]) == report)
    check("unadvanced_archive_idempotent", L.archive_missing(db, store) == [])
    return {"checks": checks, "components": pg.versions(), "cases": "synthetic market and injected dates; real DB/REST/Storage; no private module"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    args = parser.parse_args()
    receipt = {"created_at": datetime.now(timezone.utc).isoformat(), "status": "blocked", "all_passed": False,
               "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
               "dirty": bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip())}
    missing = [name for name in ("docker", "psql") if shutil.which(name) is None]
    if os.environ.get("R78_ISOLATED") != "1":
        receipt["reason"] = "requires R78_ISOLATED=1; destructive isolated fixture reset"
    elif missing:
        receipt["reason"] = "missing real service prerequisites: " + ", ".join(missing)
    else:
        try:
            receipt.update(run())
            receipt.update(status="passed", all_passed=True)
        except Exception as exc:
            receipt.update(status="failed", error_type=type(exc).__name__)
            raise
        finally:
            args.receipt.parent.mkdir(parents=True, exist_ok=True)
            args.receipt.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    if receipt["status"] == "blocked":
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
        print(receipt["reason"])
        return 2
    print("G04 real DB/REST/Storage checks passed:", len(receipt["checks"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
