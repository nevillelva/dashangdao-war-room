#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨公司行動（除權息／減資／分割）的持倉不可誤觸停損停利（合成資料）。直接執行：python3 test_paper_actions.py"""
import sys

import paper_accounts as A


def day(d, bar, prev=None, **more):
    return {"date": d, "bars": {"1111": bar}, "prev_close": {} if prev is None else {"1111": prev}, "signals": [],
            "sector": {"1111": "甲"}, "expected": ["1111"], **more}


def held():
    """1111 於 2026-12-29 以 100 進場（停利 12%、停損 15%）。"""
    b = A.new_book("base", "2026-12-28")
    b = A.advance(b, {**day("2026-12-28", [100, 101, 99, 100]), "signals": [{"symbol": "1111", "rule": "chuan", "score": 1, "gate": None, "near_high": True}]})
    b = A.advance(b, day("2026-12-29", [100, 101, 99, 100], 100))
    assert b["state"]["holds"][0]["price"] == 100
    return b


def test_known_factor_rescales_reference_instead_of_stopping_out():
    b = A.advance(held(), day("2026-12-30", [80, 81, 79, 80], 80, actions={"1111": {"factor": .8, "reason": "除息"}}))
    r = b["days"][-1]
    assert not r["exits"] and b["state"]["holds"][0]["price"] == 80 and not b["state"]["holds"][0].get("frozen")
    assert r["equity_status"] == "完整"


def test_unexplained_gap_freezes_both_directions_and_alerts():
    for bar in ([70, 71, 69, 70], [150, 151, 149, 150]):
        b = A.advance(held(), day("2026-12-30", bar, 100))
        r = b["days"][-1]
        assert not r["exits"] and b["state"]["holds"][0]["frozen"] and r["alerts"][0]["symbol"] == "1111"
        assert r["equity"] is None and r["drawdown"] is None                    # 不拿未調整價估值
        b = A.advance(b, day("2026-12-31", bar, bar[3]))                        # 隔天仍凍結、持有天數不推進
        assert not b["days"][-1]["exits"] and b["state"]["holds"][0]["frozen"] and b["state"]["holds"][0]["k"] == 1


def test_action_without_factor_freezes_even_without_big_gap():
    b = A.advance(held(), day("2026-12-30", [84, 85, 83, 84], 100, actions={"1111": {"factor": None, "reason": "權：比率未公告"}}))
    assert not b["days"][-1]["exits"] and b["state"]["holds"][0]["frozen"] == "權：比率未公告"


def test_resolving_factor_unfreezes():
    b = A.advance(held(), day("2026-12-30", [70, 71, 69, 70], 100))
    b = A.advance(b, day("2026-12-31", [70, 71, 69, 70], 70, actions={"1111": {"factor": .7, "reason": "人工查證", "resolve": True}}))
    h = b["state"]["holds"][0]
    assert not h.get("frozen") and h["price"] == 70 and b["days"][-1]["equity_status"] == "完整"


def test_routine_factor_does_not_unfreeze():
    b = A.advance(held(), day("2026-12-30", [70, 71, 69, 70], 100))
    b = A.advance(b, day("2026-12-31", [66, 67, 65, 66], 66, actions={"1111": {"factor": .95, "reason": "除息"}}))
    assert b["state"]["holds"][0]["frozen"] and not b["days"][-1]["exits"]


def test_normal_limit_move_still_stops():
    b = A.advance(held(), day("2026-12-30", [91, 92, 90, 91], 100))
    b = A.advance(b, day("2026-12-31", [83, 85, 82, 83], 91))
    assert b["days"][-1]["exits"][0]["reason"] == "停損"


def test_entry_on_action_day_is_not_rescaled():
    b = A.new_book("base", "2026-12-28")
    b = A.advance(b, {**day("2026-12-28", [100, 101, 99, 100]), "signals": [{"symbol": "1111", "rule": "chuan", "score": 1, "gate": None, "near_high": True}]})
    b = A.advance(b, day("2026-12-29", [80, 81, 79, 80], 80, actions={"1111": {"factor": .8, "reason": "除息"}}))
    assert b["state"]["holds"][0]["price"] == 80


if __name__ == "__main__":
    fs = [f for n, f in sorted(globals().items()) if n.startswith("test_")]
    for f in fs:
        f()
        print(f.__name__, "OK")
    print(f"✅ {len(fs)} 組通過")
    sys.exit(0)
