#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""快照路徑的本益比必須取「最新」一筆。合成資料。直接執行：python3 test_pe_snapshot_order.py"""
import warroom_core as W

ROWS = [{"trade_date": f"2026-12-{d:02d}", "pe": p, "pb_ratio": 1, "dividend_yield": 1} for d, p in ((3, 100.0), (2, 50.0), (1, 10.0))]  # 查詢回傳新到舊


class Q:
    def __getattr__(self, name):
        return lambda *a, **k: self

    def execute(self):
        return type("R", (), {"data": list(ROWS)})()


class SB:
    def table(self, name):
        return Q()


def main():
    df = W.fetch_pe_history("0000", "", sb=SB())
    assert list(df["PER"]) == [10.0, 50.0, 100.0], list(df["PER"])      # 與 FinMind 路徑同樣由舊到新
    assert W.compute_landmine_flag("0000", 100.0, -1.0, -1.0, sb=SB())["pe"] == 100.0
    print("✅ 通過")


if __name__ == "__main__":
    main()
