#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""實際呼叫 paper_daily.save()（假資料庫）：重跑冪等與各種失敗行為；私有前瞻列不被 45 天清理刪掉。"""
import sys
from datetime import datetime

import db_maintenance as M
import paper_daily as P
import test_paper_daily as T

R = {"日期": "2026-12-28", "x": 1}


def raises(fn, what=(RuntimeError, ValueError)):
    try:
        fn()
    except what:
        return True
    raise AssertionError("應該失敗")


class Broken(T.DB):
    """op：insert/update 時拋例外（fail）或靜默不寫（drop）。"""
    def __init__(self, data, op, how):
        super().__init__(data)
        self.op, self.how = op, how

    def table(self, t):
        q, db = super().table(t), self
        real = q.execute

        def execute():
            if q.mode == db.op:
                if db.how == "fail":
                    raise RuntimeError("db down")
                return T.SimpleNamespace(data=[])
            return real()
        q.execute = execute
        return q


def test_rerun_keeps_one_row_same_id():
    db = T.DB({})
    P.save(db, R, "a"); first = db.src[P.TABLE][0]["id"]
    P.save(db, R, "b")
    assert len(db.src[P.TABLE]) == 1 and db.src[P.TABLE][0]["id"] == first and P.load_report(db, R["日期"]) == R


def test_silent_or_loud_write_failure_is_reported():
    for how in ("fail", "drop"):
        raises(lambda: P.save(Broken({}, "insert", how), R))
    old = {P.TABLE: [{"id": 1, "summary": "paper_daily:2026-12-28", "report": {"日期": "2026-12-28", "x": 0}}]}
    for how in ("fail", "drop"):
        db = Broken({k: [dict(r) for r in v] for k, v in old.items()}, "update", how)
        raises(lambda: P.save(db, R))
        assert db.src[P.TABLE][0]["report"]["x"] == 0                      # 舊列保持原樣


def test_bad_values_never_reach_database():
    db = T.DB({})
    raises(lambda: P.save(db, {**R, "x": float("nan")}))
    raises(lambda: P.save(db, {**R, "日期": "2026-13-01"}))
    assert db.writes == []


def test_retention_spares_forward_rows_only():
    rows = [{"created_at": "2026-01-01T00:00:00", "summary": "paper_daily:2026-01-01"},
            {"created_at": "2026-01-02T00:00:00", "summary": "runlog:old"},
            {"created_at": "2026-12-01T00:00:00", "summary": "keep:recent"}]
    db = T.DB({"ui_selftest_reports": rows})
    r = M.prune_table(db, "ui_selftest_reports", "created_at", 45, today=datetime(2026, 12, 25))
    assert r["error"] is None, r
    assert [x["summary"] for x in db.src["ui_selftest_reports"]] == ["paper_daily:2026-01-01", "keep:recent"]



def test_saved_row_is_never_older_than_cleanup_cutoff():
    """合併前 main 的清理沒有排除條件，只看 created_at：前瞻列寫入時就把它放在遠未來。"""
    db = T.DB({})
    P.save(db, R)
    assert db.src[P.TABLE][0]["created_at"] == P.KEEP_CREATED_AT and P.KEEP_CREATED_AT > "2100"
    P.save(db, R)
    assert db.src[P.TABLE][0]["created_at"] == P.KEEP_CREATED_AT


if __name__ == "__main__":
    fs = [f for n, f in sorted(globals().items()) if n.startswith("test_")]
    for f in fs:
        f()
        print(f.__name__, "OK")
    print(f"✅ {len(fs)} 組通過")
    sys.exit(0)
