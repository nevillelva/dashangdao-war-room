#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三套獨立模擬帳狀態機測試（合成資料，不含任何真實行情或績效）。直接執行：python3 test_paper_accounts.py"""
import copy
import json
import sys

import numpy as np
import pandas as pd

import paper_accounts as A


def frames(n=260, k=12, seed=7):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2025-01-01", periods=n)
    out = {}
    for j in range(k):
        c = 50 * np.exp(np.cumsum(rng.normal(0.0005, .025, n)))
        o = c * (1 + rng.normal(0, .01, n))
        out[f"T{j:03d}"] = pd.DataFrame({"Open": o, "High": np.maximum(o, c) * 1.01, "Low": np.minimum(o, c) * .99, "Close": c}, index=idx)
    return out


def signals_for(fr, day, seed=3):
    """只看代號與日期決定的合成訊號，與未來無關。"""
    out = []
    for i, s in enumerate(sorted(fr)):
        x = np.random.default_rng([seed, i, int(pd.Timestamp(day).strftime("%Y%m%d"))])
        if x.random() < .12:
            out.append({"symbol": s, "rule": ("chuan", "pullback", "revq", "oldpx")[int(x.integers(4))], "score": float(x.integers(1, 9)), "gate": None})
    return out


SECTOR = {f"T{j:03d}": f"S{j // 5}" for j in range(12)}


def run(fr, start=130, end=None, cfgs=A.CONFIGS):
    days = [str(d.date()) for d in fr["T000"].index[start:end]]
    books = A.new_books(days[0], cfgs)
    for d in days:
        books = A.advance_all(books, A.day_input(fr, d, signals_for(fr, d), SECTOR))
    return books, days


def test_three_independent():
    b, days = run(frames())
    assert set(b) == {"base", "chuan3", "near120"}
    for x in b.values():
        assert len(x["days"]) == len(days) and x["days"][-1]["equity"] is not None
        t = [t for r in x["days"] for t in r["exits"]]
        assert t and abs(x["days"][-1]["realized"] - sum(z["pnl"] for z in t)) < 1e-6
        assert max(r["held"] for r in x["days"]) <= 20 and max(len(r["orders"]) for r in x["days"]) <= 3
    held = 0
    for r in b["chuan3"]["days"]:
        held = max(held, r["by_rule"].get("chuan", 0))
    assert held <= 3
    assert json.dumps(b["base"]["days"]) != json.dumps(b["near120"]["days"])
    assert any(x["reason"] == "未達120日近高" for r in b["near120"]["days"] for x in r["rejects"])


def test_no_lookahead_truncation():
    fr = frames()
    full, days = run(fr)
    cut = 60
    last = pd.Timestamp(days[cut - 1])
    part, _ = run({s: d[d.index <= last] for s, d in fr.items()})
    for k in full:
        assert json.dumps(full[k]["days"][:cut], sort_keys=True) == json.dumps(part[k]["days"], sort_keys=True), k
    # 竄改未來資料也不影響過去
    bad = {s: d.copy() for s, d in fr.items()}
    for d in bad.values():
        d.loc[d.index > last] *= 3
    alt, _ = run(bad)
    assert json.dumps(full["base"]["days"][:cut]) == json.dumps(alt["base"]["days"][:cut])


def test_rerun_idempotent_and_resume():
    fr = frames()
    full, days = run(fr)
    # 中途存成 JSON 再載入接續
    b = A.new_books(days[0])
    for d in days:
        x = A.day_input(fr, d, signals_for(fr, d), SECTOR)
        b = json.loads(json.dumps(A.advance_all(b, x)))
        again = A.advance_all(copy.deepcopy(b), x)
        assert again == b                                   # 同日同資料重跑：完全不變
    assert json.dumps(b, sort_keys=True) == json.dumps(json.loads(json.dumps(full)), sort_keys=True)
    x = A.day_input(fr, days[-1], [], SECTOR)
    x["bars"]["T000"][3] += 1
    for bad in (x, A.day_input(fr, days[3], [], SECTOR)):       # 同日不同資料／回頭補舊日：拒絕，不默默覆寫
        try:
            A.advance_all(b, bad)
        except A.ReplayNeeded:
            continue
        raise AssertionError("must refuse")


def one(day, bars, signals=(), prev=None):
    return {"date": day, "bars": bars, "prev_close": prev or {}, "signals": list(signals), "sector": {}, "expected": sorted(bars)}


SIG = {"symbol": "A", "rule": "pullback", "score": 1, "gate": None, "near_high": True}


def held_book():
    b = A.new_book("base", "2026-01-05")
    b = A.advance(b, one("2026-01-05", {"A": [10, 10, 10, 10]}, [SIG]))
    return A.advance(b, one("2026-01-06", {"A": [10, 10.2, 9.9, 10.1]}))


def test_missing_price_is_not_valued():
    b = held_book()
    assert b["days"][-1]["entries"][0]["price"] == 10 and abs(b["days"][-1]["equity"] - (2_000_000 + 100_000 * (.01 - .00585))) < 1e-6
    x = one("2026-01-07", {"B": [5, 5, 5, 5]})
    b2 = A.advance(b, x)
    r = b2["days"][-1]
    assert r["equity"] is None and r["drawdown"] is None and r["missing"] == ["A"] and r["equity_status"] == "缺價未估值"
    assert b2["state"]["holds"][0]["k"] == b["state"]["holds"][0]["k"]        # 缺價日不推進持有天數
    # 整批價格缺漏（像快照全空）：不推進、不刪掛單
    b3 = A.advance(b, dict(one("2026-01-07", {}), expected=["A", "B"]))
    assert b3["state"] == b["state"] and b3["days"][-1]["status"] == "資料未到齊，未推進" and b3["days"][-1]["equity"] is None
    # 之後補到資料可正常推進同一天
    b4 = A.advance(b3, one("2026-01-07", {"A": [10, 10.2, 9.9, 10]}))
    assert b4["days"][-1]["equity"] is not None and len(b4["days"]) == 3
    # NaN／0 價視同缺
    fr = {"A": pd.DataFrame({"Open": [1., np.nan], "High": [1., 1], "Low": [1., 1], "Close": [1., 1]}, index=pd.to_datetime(["2026-01-06", "2026-01-07"]))}
    assert A.day_input(fr, "2026-01-07", [], {})["bars"] == {}


def test_nan_score_is_deterministic():
    fr = {k: pd.DataFrame({"Open": [1.], "High": [1.], "Low": [1.], "Close": [1.]}, index=pd.to_datetime(["2026-01-05"])) for k in "AB"}
    S = [{"symbol": k, "rule": "revq", "score": float("nan"), "gate": None} for k in "AB"]
    a, b = (A.advance(A.new_book("base", "2026-01-05"), A.day_input(fr, "2026-01-05", x, {}))["days"][-1]["orders"] for x in (S, S[::-1]))
    assert a == b and [x["symbol"] for x in a] == ["A", "B"]


def test_missing_does_not_reset_peak():
    b = held_book()
    b = A.advance(b, one("2026-01-07", {"A": [10, 11, 10, 11]}))
    peak = b["state"]["peak"]
    b = A.advance(b, one("2026-01-08", {"B": [1, 1, 1, 1]}))
    b = A.advance(b, one("2026-01-09", {"A": [10, 10, 9.5, 9.5]}))
    assert b["state"]["peak"] == peak and b["days"][-1]["drawdown"] < 0


def test_exit_matches_live_rule():
    import bt_strategy as bs
    rng = np.random.default_rng(1)
    for _ in range(300):
        o = 100 * np.exp(np.cumsum(rng.normal(0, .04, 40)))
        c = o * (1 + rng.normal(0, .03, 40))
        df = pd.DataFrame({"Open": o, "High": np.maximum(o, c) * 1.01, "Low": np.minimum(o, c) * .99, "Close": c, "Volume": 1.0},
                          index=pd.bdate_range("2026-01-01", periods=40))
        live = bs.evaluate_exit(df, o[0], .12, .15, 20)
        for k in range(40):
            r = A.exit_bar(k, *df[["Open", "High", "Low", "Close"]].values[k], o[0], .12, .15, 20)
            if r:
                break
        assert abs(live["net_ret"] - (r[0] - A.COST)) < 1e-9 and live["exit_date"] == str(df.index[k].date())


def test_locked_limit():
    b = A.new_book("base", "2026-01-05")
    b = A.advance(b, one("2026-01-05", {"A": [10, 10, 10, 10]}, [SIG]))
    c = A.advance(b, one("2026-01-06", {"A": [11, 11, 11, 11]}, prev={"A": 10}))
    assert not c["state"]["holds"] and c["days"][-1]["rejects"][0]["reason"] == "一字漲停買不到"
    c = A.advance(b, one("2026-01-06", {"A": [10, 10, 10, 10]}, prev={"A": 10}))
    c = A.advance(c, one("2026-01-07", {"A": [8.4, 8.4, 8.4, 8.4]}, prev={"A": 9.4}))
    assert c["state"]["holds"][0]["defer"]                  # 一字跌停賣不掉，遞延
    c = A.advance(c, one("2026-01-08", {"A": [8, 8.2, 7.9, 8]}, prev={"A": 8.4}))
    t = c["days"][-1]["exits"][0]
    assert t["exit_price"] == 8 and "跌停遞延" in t["reason"]


def test_config_locked():
    b = A.new_book("base", "2026-01-05")
    b["config"]["rule_cap"] = {"chuan": 1}
    try:
        A.advance(b, one("2026-01-05", {"A": [1, 1, 1, 1]}))
    except A.ReplayNeeded:
        return
    raise AssertionError("改參數必須重開帳")


if __name__ == "__main__":
    fs = [f for n, f in sorted(globals().items()) if n.startswith("test_")]
    for f in fs:
        f()
        print(f.__name__, "OK")
    print(f"✅ {len(fs)} 組通過")
    sys.exit(0)
