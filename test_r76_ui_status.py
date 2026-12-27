#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""【R76-C】資料狀態面板、ETF 狀態、財報篩選與清單讀取的判讀（合成資料，不需 streamlit）。python3 test_r76_ui_status.py"""
import datetime as dt
import sys
import types
import unittest

import pandas as pd

import ui_status as S

D = dt.date
DAY = {"date": "2026-12-24", "universe": 10, "close_valid": 10, "volume_valid": 10, "inst_valid": 10, "missing_close": [],
       "missing_inst": [], "status": "complete", "blocks_signal": False, "source": "twse_official"}


class Fake:
    """收集呼叫的假 st。"""
    def __init__(self):
        self.out = []

    def __getattr__(self, name):
        def f(*a, **k):
            self.out.append((name, a[0].to_csv() if hasattr(a[0], "to_csv") else str(a[0])) if a else (name, ""))
        return f

    def text(self):
        return "\n".join(t for _, t in self.out)


class DataStatus(unittest.TestCase):
    def run_panel(self, loader, sb=object()):
        st = Fake()
        S.render_data_status(st, *S.fetch_data_status(sb, ["2026-12-24"], loader))
        return st

    def test_recent_days_skips_closed_and_waits_for_the_evening_sync(self):
        self.assertEqual(S.recent_days(dt.datetime(2026, 12, 26, 10, 0), 3), ["2026-12-24", "2026-12-23", "2026-12-22"])
        self.assertEqual(S.recent_days(dt.datetime(2026, 12, 24, 15, 0), 1), ["2026-12-23"])
        self.assertEqual(S.recent_days(dt.datetime(2026, 12, 24, 22, 40), 1), ["2026-12-24"])

    def test_complete(self):
        t = self.run_panel(lambda sb, d: [DAY])
        self.assertIn("完整", t.text())
        self.assertFalse([x for x in t.out if x[0] in ("error", "warning")])

    def test_blocked_day_is_loud(self):
        t = self.run_panel(lambda sb, d: [dict(DAY, inst_valid=0, missing_inst=["1101", "1102"], status="partial", blocks_signal=True)])
        self.assertTrue([x for x in t.out if x[0] == "warning" and "不產生訊號" in x[1]])
        self.assertIn("缺法人 2", t.text())

    def test_unknown_values_never_read_as_complete(self):
        for row in (dict(DAY, status="unknown", universe=None), dict(DAY, status="怪值"), {"date": "2026-12-24"}):
            t = self.run_panel(lambda sb, d, row=row: [row])
            self.assertIn("未知", t.text())
            self.assertNotIn("完整", t.text())
            self.assertTrue([x for x in t.out if x[0] in ("warning", "error")])

    def test_module_reports_read_failure_per_day(self):
        """data_status.load_status 不丟例外，讀取失敗寫在 source；不可以顯示成單純未知。"""
        bad = {"date": "2026-12-24", "universe": None, "status": "unknown", "blocks_signal": True, "source": "讀取失敗：APIError"}
        self.assertEqual(S.fetch_data_status(object(), ["2026-12-24"], lambda sb, d: [bad]), ("error:APIError", []))
        self.assertEqual(S.fetch_data_status(object(), ["2026-12-24", "2026-12-23"], lambda sb, d: [bad, dict(DAY, date="2026-12-23")])[0], "ok")
        self.assertIn("未知", S.data_headline("ok", [bad])[1])
        self.assertIn("不產生訊號", S.data_headline("ok", [bad])[1])

    def test_requested_day_not_returned_is_unknown(self):
        t = self.run_panel(lambda sb, d: [dict(DAY, date="2026-12-23")])
        self.assertIn("2026-12-24", t.text())
        self.assertIn("未知", t.text())

    def test_four_empty_reasons_are_different(self):
        def boom(sb, d):
            raise PermissionError("secret-host:5432")
        fail, none, off, nomod = (self.run_panel(boom).text(), self.run_panel(lambda sb, d: []).text(),
                                  self.run_panel(None, sb=None).text(), None)
        sys.modules["data_status"] = None      # 模組未整合
        try:
            nomod = self.run_panel(None).text()
        finally:
            del sys.modules["data_status"]
        self.assertIn("讀取失敗", fail)
        self.assertNotIn("secret-host", fail)
        self.assertIn("沒有紀錄", none)
        self.assertIn("未連線", off)
        self.assertIn("資料狀態未知", nomod)
        self.assertEqual(len({fail, none, off, nomod}), 4)

    def test_lazy_import_uses_agreed_interface(self):
        m = types.ModuleType("data_status")
        m.load_status = lambda sb, days: [dict(DAY, date=d) for d in days]
        sys.modules["data_status"] = m
        try:
            self.assertIn("完整", self.run_panel(None).text())
        finally:
            del sys.modules["data_status"]


class Etf(unittest.TestCase):
    M = [{"symbol": "A", "last_price": 10, "price_date": "2026-12-24"}, {"symbol": "B", "last_price": None, "price_date": None},
         {"symbol": "C", "last_price": 5, "price_date": "2026-11-01"}]

    def test_counts(self):
        s = S.etf_status(self.M, {"A": "2026-12-24", "C": "2026-11-01"}, {"C": [1]}, D(2026, 12, 25))
        self.assertEqual((s["total"], s["priced"], s["missing"], s["old"]), (3, 2, ["B"], ["C"]))
        self.assertEqual((s["synced_to"], s["never_synced"], s["qc_pending"]), ("2026-12-24", ["B"], ["C"]))

    def test_failures_are_not_zero(self):
        t = S.etf_lines(S.etf_status(self.M, None, None, D(2026, 12, 25)))
        self.assertIn("同步狀態讀取失敗", t["sync"])
        self.assertIn("查證資料讀取失敗", t["qc"])
        self.assertNotIn("0 檔", t["qc"])

    def test_no_record(self):
        self.assertIn("沒有同步紀錄", S.etf_lines(S.etf_status(self.M, {}, {}, D(2026, 12, 25)))["sync"])


class Fin(unittest.TestCase):
    def test_summary(self):
        rows = [{"symbol": "2330", "quarter_date": "2026-09-30", "scan_date": "2026-12-20"},
                {"symbol": "2317", "quarter_date": "2026-06-30", "scan_date": "2026-10-05"}, {"symbol": "1101", "quarter_date": None}]
        s = S.fin_summary(rows, D(2026, 12, 25))
        self.assertEqual((s["total"], s["stale"], s["unknown"], s["last_scan"]), (3, 1, 1, "2026-12-20"))
        self.assertEqual(S.fin_summary([], D(2026, 12, 25))["last_scan"], None)

    def test_screener_messages_separate_failure_empty_and_no_match(self):
        a, b, c = (S.screener_message(err, n, m) for err, n, m in (("X", 0, 0), (None, 0, 0), (None, 5, 0)))
        self.assertEqual((a[0], b[0], c[0]), ("error", "info", "info"))
        self.assertIn("讀取失敗", a[1])
        self.assertIn("沒有任何掃描紀錄", b[1])
        self.assertIn("沒有符合", c[1])
        self.assertIsNone(S.screener_message(None, 5, 2))


class Pe(unittest.TestCase):
    def test_market_rows(self):
        s = S.pe_market_summary([{"trade_date": "2026-12-24", "symbol": "1", "pe": 10, "pb_ratio": 1, "source": "twse_official"},
                                 {"trade_date": "2026-12-24", "symbol": "2", "pe": None, "pb_ratio": 1, "source": "twse_official"},
                                 {"trade_date": "2026-12-24", "symbol": "3", "pe": None, "pb_ratio": None, "source": "twse_official"}])
        self.assertEqual((s["row_date"], s["pe_data_date"], s["usable"], s["source_blank"], s["not_synced"]),
                         ("2026-12-24", "2026-12-23", 1, 1, 1))
        self.assertIsNone(S.pe_market_summary([]))

    def test_scan_cell(self):
        self.assertIn("無法判定", S.scan_pe_cell({"peq": {"status": "missing", "latest_row_date": "2026-12-24"}, "scan_date": "2026-12-24"}))
        self.assertIn("無法判定", S.scan_pe_cell({"scan_date": "2026-12-24"}))
        self.assertEqual("可用", S.scan_pe_cell({"peq": '{"status":"usable","latest_row_date":"2026-12-24"}', "scan_date": "2026-12-24"}))


class Hydrate(unittest.TestCase):
    def test_words(self):
        seen = {k: S.hydrate_text(k, admin) for k in ("ok", "empty", "error", "disabled", None) for admin in (True,)}
        self.assertEqual(len(set(seen.values())), 5)
        self.assertIn("讀取失敗", seen["error"])
        self.assertIn("預設清單", seen["error"])
        self.assertIn("沒有存過", seen["empty"])
        self.assertNotIn("持倉", "".join(S.hydrate_text(k, False) for k in ("ok", "empty", "error", "disabled", None)))


if __name__ == "__main__":
    unittest.main()
