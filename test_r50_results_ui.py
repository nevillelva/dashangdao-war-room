# -*- coding: utf-8 -*-
"""【R50 代理D】面板／一鍵重跑測試：全部用暫存目錄的合成小檔，不依賴實際資料。"""
import json
import os
import tempfile
import unittest

import pandas as pd

import r50_results_ui as V


def _csv(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pd.DataFrame(rows).to_csv(path, index=False)


def _json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


def fixture(new_sample=False):
    d = tempfile.mkdtemp()
    r50, r49 = os.path.join(d, "r50"), os.path.join(d, "r49")
    res = os.path.join(r50, "results")
    _json(os.path.join(r50, "actions", "summary_a.json"),
          {"raw_symbols": 222, "main_pool": 161, "unavailable": 61, "newly_restored": 0,
           "official_valid": {"TWSE": "24/24", "TPEx": "0/24"}})
    row = {"universe": "all", "mode": "conservative", "signal": "B4", "horizon": 5, "sample": "oos", "n": 12,
           "fill_rate": 0.9, "n_unfillable": 1, "n_deferred": 2, "n_unexitable": 1, "mean_net": 0.02,
           "mean_net_unexit_worst": -0.05, "win_rate": 0.5, "excess_pool_mean": 0.001, "excess_pool_mark_mean": 0.002,
           "excess_pool_worst_mean": 0.003, "n_ledger_ok": 9, "n_ledger_ok_mirror": 1, "n_ledger_unknown": 2,
           "ledger_mean": None, "price_mean_on_ledger_ok": 0.02, "mean_holding_days": 5.0}
    _json(os.path.join(res, "summary.json"),
          {"meta": {"data_end": "2026-04-30", "cost": 0.00585, "split_date": "2024-03-31",
                    "status_counts": {"conservative": {"filled": 10, "unexitable": 1}}}, "rows": [row]})
    trades = [{"universe": "all", "mode": "conservative", "symbol": "1101", "signal": "B4", "H": 5, "status": "filled",
               "signal_date": "2025-01-02"}]
    if new_sample:
        trades.append({**trades[0], "signal_date": "2026-05-04"})
    _csv(os.path.join(res, "trades.csv"), trades + [{**trades[0], "status": "unexitable"}])
    _csv(os.path.join(r49, "results", "trades.csv"), trades[:1] + [{**trades[0], "universe": "all_unadjusted",
                                                                    "status": "unexitable"}])
    base = {"universe": "trusted", "mode": "conservative", "dedupe": "dedupe60", "arm": "s3", "p60_in_data": True,
            "sample": "oos"}
    _csv(os.path.join(res, "paired_events.csv"),
         [{**base, "status": "filled", "holding_days": h, "triggered": h < 60} for h in (3, 8, 15, 30, 50, 60)]
         + [{**base, "status": "unexitable", "holding_days": None, "triggered": False},
            {**base, "status": "filled", "holding_days": 2, "p60_in_data": False, "triggered": True}])
    _csv(os.path.join(res, "events_sell_ratios.csv"),
         [{"universe": "trusted", "mode": "conservative", "signal": "S3", "H": 5, "sample": "all", "n": 100,
           "下跌比例": 0.55, "上漲比例": 0.44, "price_change_mean": -0.001, "price_change_median": -0.002, "note": "x"}])
    _csv(os.path.join(res, "events_arm_metrics.csv"),
         [{"universe": "trusted", "mode": "conservative", "dedupe": "dedupe60", "arm": "s3", "sample": "oos",
           "n_observed": 12, "n_traded": 12, "n_cash": 0, "n_deferred": 0, "n_unexitable": 0, "holding_mean": 30.0,
           "holding_median": 28.0, "net_mean": 0.05, "net_median": 0.01, "win_rate": 0.6, "insufficient": True,
           "excess_pool_exec_mean": -0.01, "excess_pool_mtm_mean": -0.011, "ledger_n": 10, "ledger_net_mean": 0.06,
           "ledger_price_net_same_rows": 0.05}])
    _csv(os.path.join(res, "paired_r49_r50_summary.csv"),
         [{"arm": "s3", "mode": "conservative", "dedupe": "dedupe60", "sample": "all", "n_common": 60, "n_changed": 1},
          {"arm": "s3", "mode": "conservative", "dedupe": "dedupe60", "sample": "oos", "n_common": 40, "n_changed": 1,
           "r49_net_mean": 0.05, "r50_net_mean": 0.049, "diff_net_mean": -0.001, "r49_win": 0.6, "r50_win": 0.6,
           "r49_excess_pool_mean": -0.01, "r50_excess_pool_mean": -0.012}])
    _json(os.path.join(res, "paired_meta.json"), {"conclusion": {"label": "完成研究／策略有效性未證實"}})
    return r50, r49


class TestLoadAndGuards(unittest.TestCase):
    def test_missing_dir_is_na(self):
        d = V.load("/nonexistent50", "/nonexistent49")
        self.assertFalse(V.has_any(d))
        self.assertTrue(V.trust_table(d).empty)
        self.assertTrue(V.holding_dist(d, "conservative", "dedupe60", "all").empty)

    def test_trust_counts_and_ratio(self):
        t = V.trust_table(V.load(*fixture())).set_index("項目")["數值"]
        self.assertEqual(t["可信還原檔數"], "161（72.5%）")
        self.assertEqual(t["不可用檔數"], "61（27.5%）")
        self.assertEqual(t["本輪新增還原檔數"], "0")

    def test_oos_is_labelled_used_and_no_new_sample(self):
        self.assertIn("已使用", V.SAMPLES["oos"])
        t = V.sample_table(V.load(*fixture())).set_index("樣本")
        self.assertEqual(t.loc["真正新樣本（訊號日 ≥ 2026-05-01）", "不重複訊號數"], "0（尚無）")
        t = V.sample_table(V.load(*fixture(new_sample=True))).set_index("樣本")
        self.assertEqual(t.loc["真正新樣本（訊號日 ≥ 2026-05-01）", "不重複訊號數"], "1")


class TestTables(unittest.TestCase):
    def setUp(self):
        self.d = V.load(*fixture())

    def test_small_sample_marked(self):
        t = V.fill_table(self.d, "conservative", 5, "oos")
        r = t[t["訊號"].str.startswith("B4 ")].iloc[0]
        self.assertIn("樣本不足", r["樣本註記"])
        self.assertEqual((r["順延出場"], r["不可退出"]), ("2", "1"))

    def test_ledger_missing_is_na_not_zero(self):
        t = V.ledger_table(self.d, "conservative", 5, "oos")
        r = t[t["訊號"].str.startswith("B4 ")].iloc[0]
        self.assertEqual(r["可核算含息淨均值"], V.U.NA)
        self.assertEqual(r["無法核算筆數"], "2")

    def test_value_vs_executable(self):
        t = V.valuation_table(self.d, "conservative", 5, "oos")
        r = t[t["訊號"].str.startswith("B4 ")].iloc[0]
        self.assertEqual(r["同池超額（估值標記）"], "+0.20%")
        self.assertEqual(r["同池超額（可成交）"], "+0.10%")
        self.assertEqual(r["淨均值（不可退出以−100%）"], "-5.00%")

    def test_sell_is_ratio_not_short_profit(self):
        t = V.sell_table(self.d, "conservative", 5, "all")
        self.assertIn("下跌比例", t.columns)
        self.assertIn("上漲比例", t.columns)
        self.assertNotIn("勝率", "".join(t.columns))
        self.assertIn("非放空收益", V.NOTES["sell"])

    def test_holding_distribution_uses_primary60_and_excludes_unexitable(self):
        t = V.holding_dist(self.d, "conservative", "dedupe60", "all").set_index("持有交易日")["筆數"]
        self.assertEqual(t.astype(int).sum(), 6)
        self.assertEqual(t["1–5"], "1")
        self.assertEqual(t["60 以上"], "1")

    def test_version_diff_and_unexitable(self):
        t = V.version_table(self.d, "conservative", "dedupe60", "oos")
        self.assertEqual(t.iloc[0]["淨均值差(R50−R49)"], "-0.10%")
        self.assertEqual(t.iloc[0]["事件有變動"], "1")
        s = V.status_table(self.d, "conservative").set_index("成交狀態")
        self.assertEqual(tuple(s.loc["unexitable（不可退出）", ["R49", "R50"]]), ("0", "1"))

    def test_change_counts_reported_from_files(self):
        self.assertEqual(V.change_counts(self.d)[1], {"conservative": 1})
        t = V.change_table(self.d)
        self.assertIn("1", t[t["項目"].str.startswith("B4 事件")]["數值"].tolist())

    def test_conclusion_comes_from_file_only(self):
        self.assertEqual(V.conclusion(self.d), "完成研究／策略有效性未證實")
        self.assertEqual(V.conclusion(V.load("/nonexistent50", "/nonexistent49")), V.U.NA)


class TestWiringAndRunner(unittest.TestCase):
    def test_panel_hooked(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "granville_ui.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("r50_results_ui", src)
        self.assertIn("r49_results_ui", src)

    def test_report_builds(self):
        import build_report_r50 as B
        r50, r49 = fixture()
        path, ok = B.build(r50, r49)
        with open(path, encoding="utf-8") as fh:
            h = fh.read()
        self.assertTrue(ok)
        for s in ("真正新樣本", "非放空收益", "可核算含息", "樣本不足"):
            self.assertIn(s, h)
        self.assertNotIn("http://", h)

    def test_runner_fails_loudly_when_hand_input_missing(self):
        import run_r50
        d = tempfile.mkdtemp()
        with self.assertRaises(SystemExit) as c:
            run_r50.check_inputs(d, d, d)
        for name in ("mirror_events_source.json", "jump_research.csv", "jumps.csv", "citations_2330.csv"):
            self.assertIn(name, str(c.exception))

    def test_runner_requires_saved_mirror_evidence_without_mirror_dir(self):
        import run_r50
        d = tempfile.mkdtemp()
        with self.assertRaises(SystemExit) as c:
            run_r50.place_evidence(d, os.path.join(d, "out"), os.path.join(d, "none.json"))
        self.assertIn("mirror_evidence_a.json", str(c.exception))
        src = os.path.join(d, "mirror_evidence_a.json")
        with open(src, "w") as fh:
            fh.write("{}")
        run_r50.place_evidence(d, os.path.join(d, "out"), src)
        self.assertTrue(os.path.isfile(os.path.join(d, "out", "actions", "mirror_evidence_a.json")))


if __name__ == "__main__":
    unittest.main()
