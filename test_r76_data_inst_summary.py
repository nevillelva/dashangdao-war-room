#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""【R76】主力偵測的法人摘要：缺值不當 0、資料過舊不當目前值；資料狀態表列出缺成交量與自營商疑似錯欄。"""
import unittest
from datetime import datetime, timedelta

import warroom_core as W
import ui_status as S


class _Q:
    def __init__(self, rows):
        self.rows = rows

    def __getattr__(self, _n):
        return lambda *a, **k: self

    def execute(self):
        return type("R", (), {"data": self.rows})()


class _SB:
    def __init__(self, rows):
        self.rows = rows

    def table(self, _n):
        return _Q(self.rows)


def rows(n, age=1, **over):
    today = datetime.now(W.TAIPEI_TZ)
    out = [{"date": (today - timedelta(days=age + i)).strftime("%Y-%m-%d"), "foreign_buy": 10, "trust_buy": 1, "dealer_buy": 1} for i in range(n)]
    out[0].update(over)
    return out


class Summary(unittest.TestCase):
    def get(self, data):
        return W._load_institutional_summary_for_smart_money(_SB(data), "2330")

    def test_complete_rows_sum(self):
        self.assertEqual(self.get(rows(5))["inst_net_5d"], 60.0)

    def test_missing_value_is_unknown_not_zero(self):
        for col in ("foreign_buy", "trust_buy", "dealer_buy"):
            self.assertIsNone(self.get(rows(5, **{col: None}))["inst_net_5d"], col)

    def test_stale_rows_are_unknown(self):
        out = self.get(rows(5, age=30))
        self.assertIsNone(out["inst_net_5d"])
        self.assertEqual((out["foreign_streak"], out["trust_streak"]), (0, 0))


class Panel(unittest.TestCase):
    def test_volume_and_dealer_flags_are_listed(self):
        r = S.day_row({"date": "2026-10-12", "status": "partial", "universe": 1000, "missing_volume": 930, "dealer_suspect": 12})
        self.assertIn("缺成交量 930", r["缺漏"])
        self.assertIn("自營商欄疑似錯置 12", r["缺漏"])


if __name__ == "__main__":
    unittest.main()
