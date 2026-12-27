#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""【R76-C】PE 資料品質：日期語意、缺漏種類、顯示文字與下游接線（合成資料，不連網）。python3 test_r76_pe_quality.py"""
import ast
import json
import os
import unittest

import pandas as pd

import pe_quality as Q

TODAY = "2026-12-24"


def snap(day, pe, pb=1.0, dy=1.0, source="twse_official", created=None):
    return {"trade_date": day, "PER": pe, "PBR": pb, "dividend_yield": dy, "source": source,
            "created_at": created or f"{day}T14:04:00+00:00"}


def q(*rows):
    out = Q.describe_pe_history(pd.DataFrame(list(rows)))
    json.dumps(out, allow_nan=False)
    return out


def funcs(path, *names, **ns):
    tree = ast.parse(open(path, encoding="utf-8").read())
    exec(compile(ast.Module([n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names], []), path, "exec"), ns)
    return ns


class Dates(unittest.TestCase):
    def test_snapshot_pe_belongs_to_previous_trading_day(self):
        r = q(snap("2026-12-24", 20))
        self.assertEqual((r["pe_data_date"], r["pe_date_basis"]), ("2026-12-23", "prev_trading_day"))

    def test_previous_trading_day_skips_weekend_and_holiday(self):
        self.assertEqual(q(snap("2026-12-28", 20))["pe_data_date"], "2026-12-24")   # 12/25 休市＋週末
        self.assertEqual(q(snap("2026-10-12", 20))["pe_data_date"], "2026-10-08")   # 10/9 休市

    def test_unverified_era_and_source_leave_date_unknown(self):
        for r in (q(snap("2026-09-10", 20)), q(snap("2026-12-24", 20, source="other")), q(snap("2025-12-10", 20))):
            self.assertIsNone(r["pe_data_date"])
            self.assertEqual(r["pe_date_basis"], "unverified")

    def test_finmind_date_is_source_date_not_cross_checked(self):
        r = q({"date": "2026-12-23", "PER": 20})
        self.assertEqual((r["pe_data_date"], r["pe_date_basis"]), ("2026-12-23", "source_date"))

    def test_first_seen_time_and_late_backfill(self):
        r = q(snap("2026-12-24", 20))
        self.assertEqual(r["first_seen_at"], "2026-12-24 22:04")
        self.assertFalse(r["late_backfill"])
        late = q(snap("2026-12-02", 20, created="2026-12-24T02:00:34+00:00"))
        self.assertTrue(late["late_backfill"])
        self.assertFalse(late["availability_verified"])


class Missing(unittest.TestCase):
    def test_kind_and_last_usable_are_reported_not_used(self):
        r = q(snap("2026-12-23", 80), snap("2026-12-24", None))
        self.assertEqual((r["status"], r["missing_kind"]), ("missing", "source_blank"))
        self.assertEqual((r["last_usable_row_date"], r["last_usable_per"], r["latest_per"]), ("2026-12-23", 80.0, None))
        self.assertEqual(q(snap("2026-12-23", 80), snap("2026-12-24", None, None, None))["missing_kind"], "not_synced")
        self.assertFalse(r["loss_confirmed"])


class View(unittest.TestCase):
    def card(self, quality, **k):
        return dict({"landmine": False, "rev_yoy": -5.0, "pe_quality": quality}, **k)

    def test_every_bad_status_is_unknown_never_clear(self):
        for rows in ([snap("2026-12-24", None)], [snap("2026-12-24", 0)], [snap("2026-12-24", -3)], [snap("2026-12-24", "x")],
                     [{"PER": 20}], [snap("2026-12-24", 10), snap("2026-12-24", 40)]):
            v = Q.landmine_view(self.card(q(*rows)), TODAY)
            self.assertEqual(v["state"], "unknown")
            self.assertIn("無法判定", v["text"])
            for bad in ("安全", "虧損股", "否"):
                self.assertNotIn(bad, v["text"])

    def test_old_positive_pe_does_not_make_it_clear(self):
        self.assertEqual(Q.landmine_view(self.card(q(snap("2026-12-23", 80), snap("2026-12-24", None))), TODAY)["state"], "unknown")

    def test_no_quality_info_is_unknown(self):
        self.assertEqual(Q.landmine_view({"landmine": False, "rev_yoy": 1.0}, TODAY)["state"], "unknown")
        self.assertEqual(Q.landmine_view(None, TODAY)["state"], "unknown")

    def test_stale_row_is_unknown(self):
        self.assertEqual(Q.landmine_view(self.card(q(snap("2026-11-20", 20))), TODAY)["state"], "unknown")

    def test_missing_revenue_or_inst_is_unknown(self):
        good = q(snap("2026-12-24", 20))
        self.assertEqual(Q.landmine_view(self.card(good, rev_yoy=None), TODAY)["state"], "unknown")
        self.assertEqual(Q.landmine_view(self.card(good, inst_missing=True), TODAY)["state"], "unknown")

    def test_clear_and_warning(self):
        good = q(snap("2026-12-24", 20))
        self.assertEqual(Q.landmine_view(self.card(good), TODAY)["state"], "clear")
        self.assertIn("未觸發", Q.landmine_view(self.card(good), TODAY)["text"])
        self.assertEqual(Q.landmine_view(self.card(good, landmine=True), TODAY)["state"], "warning")
        old = Q.landmine_view(self.card(q(snap("2026-12-23", 80), snap("2026-12-24", None)), landmine=True), TODAY)
        self.assertEqual(old["state"], "warning_unverified")      # 警訊保留，但講明依據是舊 PE
        self.assertIn("2026-12-23", old["text"] + old["reason"])

    def test_compact_keeps_the_same_verdict(self):
        for rows in ([snap("2026-12-24", None)], [snap("2026-12-24", 20)], [snap("2026-12-23", 80), snap("2026-12-24", None)]):
            full = q(*rows)
            self.assertEqual(Q.landmine_view(self.card(full), TODAY), Q.landmine_view(self.card(Q.compact(full)), TODAY))
            self.assertLess(len(json.dumps(Q.compact(full))), 200)

    def test_summary_counts(self):
        cards = [self.card(q(snap("2026-12-24", None))), self.card(q(snap("2026-12-24", 20))), {"landmine": False}]
        s = Q.summarize(cards, TODAY)
        self.assertEqual((s["total"], s["usable"], s["unknown"]), (3, 1, 2))
        self.assertEqual(sum(s["by_reason"].values()), 2)


class Wiring(unittest.TestCase):
    def test_text_report(self):
        f = funcs("dashangdao_helpers.py", "build_card_text_report")["build_card_text_report"]
        t = f({"landmine": False, "rev_yoy": -1.0, "pe": 25.0, "pe_quality": q(snap("2026-12-23", 80), snap("2026-12-24", None))})
        self.assertIn("無法判定", t)
        self.assertNotIn("地雷 否", t)

    def test_ai_prompt(self):
        f = funcs("warroom_core.py", "build_ai_strategy_prompt", TW_STOCK_NAMES={})["build_ai_strategy_prompt"]
        card = {"landmine": False, "code": "0000", "name": "合成", "price": 1.0, "gain": 0.0, "f_5d": 0.0}
        self.assertIn("地雷:無法判定", f(card)[1])

    def test_landmine_flag_strategy_unchanged_and_candidate_off_by_default(self):
        ns = dict(PE_LANDMINE=30.0, fetch_pe_history=None)
        f = funcs("warroom_core.py", "compute_landmine_flag", "compute_pe_percentile_score", **ns)["compute_landmine_flag"]
        df = pd.DataFrame([snap("2026-12-23", 80), snap("2026-12-24", None)])
        os.environ.pop("WARROOM_PE_STRICT", None)
        old = f("0000", 100.0, -1.0, -1.0, pe_hist_df=df)
        self.assertTrue(old["landmine"])                       # 正式行為不變：仍沿用前一筆有效 PE
        os.environ["WARROOM_PE_STRICT"] = "1"
        try:
            new = f("0000", 100.0, -1.0, -1.0, pe_hist_df=df)
        finally:
            os.environ.pop("WARROOM_PE_STRICT")
        self.assertFalse(new["landmine"])
        self.assertIsNone(new["pe"])
        self.assertEqual(Q.landmine_view(dict(new, rev_yoy=-1.0), TODAY)["state"], "unknown")

    def test_command3_candidate_blocks_unknown_only_when_enabled(self):
        card = {"value_score": 90, "landmine": False, "rev_cycle_up": True, "pe_quality": q(snap("2026-12-24", None))}
        f = funcs("warroom_core.py", "evaluate_single_condition", BASELINE_CMD="x", get_threshold=lambda k: 1.5)["evaluate_single_condition"]
        cmd = "查3.價值投資與循環"
        os.environ.pop("WARROOM_PE_STRICT", None)
        self.assertTrue(f(cmd, card))
        os.environ["WARROOM_PE_STRICT"] = "1"
        try:
            self.assertFalse(f(cmd, card))
            self.assertTrue(f(cmd, dict(card, pe_quality=q(snap("2026-12-24", 10)))))
        finally:
            os.environ.pop("WARROOM_PE_STRICT")

    def test_river_does_not_call_old_pe_today(self):
        rows = [{"date": d.strftime("%Y-%m-%d"), "PER": 50 - i * 0.3} for i, d in enumerate(pd.bdate_range("2026-08-03", periods=100))]
        f = funcs("warroom_core.py", "compute_valuation_river", fetch_pe_history=lambda *a, **k: pd.DataFrame(rows), pd=pd)["compute_valuation_river"]
        self.assertEqual(f("0000", "")["verdict"], "低估")
        rows[-1]["PER"] = 0
        r = f("0000", "")
        self.assertEqual(r["verdict"], "無法判定")
        self.assertIsNone(r["today_pe"])

    def test_valuation_returns_quality_and_eps_source_without_changing_score(self):
        def safe_float(v, d=0.0):
            try:
                return float(v)
            except (TypeError, ValueError):
                return d
        f = funcs("dashangdao_helpers.py", "build_valuation", safe_float=safe_float, PE_FAIR_MULT=15.0, PE_DREAM_MULT=20.0,
                  PE_LANDMINE=30.0, YIELD_DEF_RATE=0.05)["build_valuation"]
        df = pd.DataFrame([{"date": "2026-12-22", "PER": 40.0}, {"date": "2026-12-23", "PER": 0.0}])
        v = f({}, 100.0, -5.0, -1.0, 0.0, df)
        self.assertEqual((v["pe"], v["landmine"], v["eps_source"]), (40.0, True, "pe_inverse"))   # 分數與旗標維持原行為
        self.assertEqual(v["pe_quality"]["status"], "non_positive")
        self.assertEqual(f({"trailingEps": 5}, 100.0, -5.0, -1.0, 0.0, df)["eps_source"], "trailing")
        self.assertEqual(f({}, 100.0, -5.0, -1.0, 0.0, None)["eps_source"], "none")

    def test_viewer_may_read_the_quality_fields(self):
        src = open("dashangdao_helpers.py", encoding="utf-8").read()
        block = src[src.index("CARD_PUBLIC_KEYS = "):src.index("NEUTRAL_PIN_LABEL = ")]
        for k in ("pe_quality", "eps_source"):
            self.assertIn(k, block.split())

    def test_history_query_carries_source_and_time(self):
        src = open("warroom_core.py", encoding="utf-8").read()
        self.assertIn("trade_date,pe,pb_ratio,dividend_yield,source,created_at", src)


if __name__ == "__main__":
    unittest.main()
