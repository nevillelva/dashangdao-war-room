#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三帳前瞻紀錄測試（全部合成資料）。直接執行：python3 test_paper_forward.py"""
import json
import gzip
import sys

import paper_accounts as A
import paper_daily as P
import paper_forward as F
import paper_ledger as L
import test_paper_daily as T

D = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"]


def inp(day, price=100.0, signals=None):
    sig = [dict(symbol="1111", rule="chuan", score=2.0, gate=None, near_high=True), dict(symbol="2222", rule="pullback", score=1.0, gate="盤勢閘門", near_high=False)]
    return {"date": day, "bars": {s: [price, price * 1.01, price * .99, price] for s in ("1111", "2222")}, "prev_close": {}, "signals": sig if signals is None else signals,
            "sector": {"1111": "甲", "2222": "乙"}, "expected": ["1111", "2222"]}


def step(db, day, **k):
    """模擬一次每日執行：組前瞻段 → 寫私有表。"""
    k.setdefault("today", day)
    base = L.base(db, day)
    sec = F.section(db, day, k.pop("data", inp(day)), **k)
    P.save(db, {"日期": day, "前瞻": sec}, base=base)
    return sec


def fresh():
    return T.DB({})


def raises(fn, what=(ValueError,)):
    try:
        fn()
    except what:
        return True
    raise AssertionError("應該拒絕")


def test_not_activated_means_no_books():
    s = F.section(fresh(), D[0], inp(D[0]), activation=None, today=D[0])
    assert s["狀態"] == "尚未啟用" and s["起算日"] is None and "帳" not in s


def test_activation_starts_empty_and_archives_candidates_and_rejects():
    db = fresh()
    s = step(db, D[0], activation=D[0])
    assert s["狀態"] == "已推進" and s["起算日"] == D[0] and s["版本"] == F.VERSION and s["口徑鎖"] == F.LOCK
    assert s["輸入"]["signals"] == inp(D[0])["signals"]                                      # 全部候選封存
    for k in A.CONFIGS:
        day = s["當日"][k]
        assert {x["symbol"] for x in day["orders"]} | {x["symbol"] for x in day["rejects"]} == {"1111", "2222"}
        assert any(x["symbol"] == "2222" and x["reason"] for x in day["rejects"])


def test_rerun_same_day_is_idempotent_and_recomputes_from_prior():
    db = fresh()
    step(db, D[0], activation=D[0])
    a = step(db, D[1])
    rows = json.dumps(db.src[P.TABLE], sort_keys=True)
    assert step(db, D[1]) == a and json.dumps(db.src[P.TABLE], sort_keys=True) == rows and len(db.src[P.TABLE]) == 2
    b = step(db, D[1], data=inp(D[1], 101.0))                                                  # 同日資料更正：從前一日帳本重算，覆寫同一筆
    assert b["帳"]["base"]["state"]["holds"][0]["price"] == 101.0 and len(db.src[P.TABLE]) == 2
    assert step(db, D[1], data=None) == b                                                      # 沒帶輸入的重跑不得抹掉已推進結果


def test_cannot_rewrite_day_that_later_days_depend_on():
    db = fresh()
    step(db, D[0], activation=D[0]); step(db, D[1])
    raises(lambda: F.section(db, D[0], inp(D[0], 105.0), today=D[1]), A.ReplayNeeded)
    assert F.section(db, D[0], inp(D[0]), today=D[1])["狀態"] == "已推進"                        # 內容相同的重跑可以


def test_no_history_replay_and_no_gap():
    raises(lambda: F.section(fresh(), D[0], inp(D[0]), activation="2026-05-01", today=D[0]), A.ReplayNeeded)   # 啟用日不可回填
    raises(lambda: F.section(fresh(), D[0], inp(D[0]), activation=D[0], today="2027-01-20"), A.ReplayNeeded)   # 事後很久才補跑
    db = fresh()
    step(db, D[0], activation=D[0])
    raises(lambda: F.section(db, D[2], inp(D[2]), today=D[2]), A.ReplayNeeded)                   # 跳過 12-22
    assert F.section(db, D[2], inp(D[2]), today=D[2], closed={D[1]})["狀態"] == "已推進"           # 休市日不算缺口
    raises(lambda: F.section(db, D[1], inp(D[1]), activation=D[1], today=D[1]), A.ReplayNeeded)   # 啟用日不可改


def test_missing_or_partial_input_does_not_advance():
    db = fresh()
    s = step(db, D[0], activation=D[0], data=None)
    assert s["狀態"].startswith("缺當日") and s["帳"]["base"]["state"]["last"] is None
    part = inp(D[0]); part["bars"] = {}
    assert step(db, D[0], data=part)["狀態"].startswith("資料未到齊")
    raises(lambda: F.section(db, D[1], inp(D[1]), today=D[1]), A.ReplayNeeded)                   # 前一日未補不可跳過
    raises(lambda: F.section(db, D[0], inp(D[1]), today=D[1]))                                   # 輸入日期不符


def test_version_lock():
    assert F.LOCK == F.lock_digest()                                                            # 改任何參數都要換版本字串
    db = fresh()
    step(db, D[0], activation=D[0])
    db.src[P.TABLE][0]["report"]["前瞻"]["版本"] = "paper3-other"
    raises(lambda: F.section(db, D[1], inp(D[1]), today=D[1]), A.ReplayNeeded)


def test_near_high_not_evaluated_before_100_closed():
    db = fresh()
    s = step(db, D[0], activation=D[0])
    near = s["彙總"]["near120"]
    assert near["評估"].startswith("未達100筆") and "勝率%" not in near and "報酬%" not in near and near["已平倉"] == 0
    assert "勝率%" in s["彙總"]["base"]
    book = A.new_book("near120", D[0])
    book["days"] = [{"date": D[0], "entries": [], "exits": [{"net": .01}] * 100, "equity": 2_000_000, "drawdown": 0.0}]
    assert "勝率%" in F.evaluate("near120", book) and F.evaluate("near120", book)["評估"] == "可評估"


def test_compact_books_keep_cumulative_trades():
    db = fresh()
    step(db, D[0], activation=D[0]); step(db, D[1])
    last = step(db, D[2], data=inp(D[2], 130.0, []))                                            # 停利出場
    b = last["帳"]["base"]
    assert sum(len(x["exits"]) for x in b["days"]) == 1 and "rejects" not in b["days"][0]
    assert last["彙總"]["base"]["已平倉"] == 1
    assert {t for t, _ in db.writes} == {P.TABLE}


def test_archive_readback():
    from fake_supabase_for_tests import FakeStorage
    db, st = fresh(), FakeStorage()
    step(db, D[0], activation=D[0])
    r = F.archive(st, P.load_report(db, D[0]))
    assert r["path"].startswith("paper_daily/" + D[0]) and r["path"] in st.objects and st.bucket_created
    st.corrupt_get = True
    raises(lambda: F.archive(st, P.load_report(db, D[0])), RuntimeError)


def test_restore_from_archive_verifies_and_round_trips():
    from fake_supabase_for_tests import FakeStorage
    db, st = fresh(), FakeStorage()
    step(db, D[0], activation=D[0])
    report = P.load_report(db, D[0])
    path = F.archive(st, report)["path"]
    assert F.restore(st, path) == report
    raises(lambda: F.restore(st, path + "x"), RuntimeError)                      # 不存在
    st.objects[path] = gzip.compress(b'{"\\u65e5\\u671f": "2000-01-01"}')        # 內容被換掉
    raises(lambda: F.restore(st, path), RuntimeError)


def test_refused_forward_does_not_block_review_or_erase_books():
    db = fresh()
    step(db, D[0], activation=D[0])
    s = P.forward_section(db, D[2], inp(D[2]), None, D[2], ())                                  # 跳日：拒絕但檢討仍可寫
    assert s["狀態"] == "拒絕推進" and "帳" not in s and D[1] in s["原因"]
    P.save(db, {"日期": D[2], "前瞻": s})
    ok = step(db, D[1])                                                                          # 被拒的列不影響補跑順序
    assert ok["狀態"] == "已推進"
    bad = P.forward_section(db, D[0], inp(D[0], 105.0), None, D[1], ())                          # 改寫舊日被拒：保留原帳
    assert bad == P.load_report(db, D[0])["前瞻"]


if __name__ == "__main__":
    fs = [f for n, f in sorted(globals().items()) if n.startswith("test_")]
    for f in fs:
        f()
        print(f.__name__, "OK")
    print(f"✅ {len(fs)} 組通過")
    sys.exit(0)
