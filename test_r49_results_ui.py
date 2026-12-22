# -*- coding: utf-8 -*-
"""【R49】R48 vs R49 研究面板測試。所有數字皆為「測試用假值」，只寫在系統暫存目錄，不是回測結果。
執行：python3 -m unittest test_r49_results_ui -v"""
import json
import os
import tempfile
import unittest

import pandas as pd
from streamlit.testing.v1 import AppTest

HERE = os.path.dirname(os.path.abspath(__file__))


def srow(**kw):
    r = {"universe": "all", "mode": "conservative", "signal": "B4", "horizon": 10, "sample": "all", "n": 123,
         "n_dates": 80, "n_purged": 7, "win_rate": 0.5, "mean_net": 0.0123, "median_net": -0.004,
         "excess_pool_mean": 0.0021, "excess_taiex_mean": -0.0033, "net_block_ci_lo": -0.01, "net_block_ci_hi": 0.03,
         "pool_block_ci_lo": -0.0044, "pool_block_ci_hi": 0.0088, "pool_block_p_holm": 0.4321, "n_pool": 100,
         "n_deferred": 17, "n_unexitable": 2, "n_flagged": 9, "n_unfillable": 3, "n_exante": 11}
    r.update(kw)
    return r


def jdump(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


def csv(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pd.DataFrame(rows).to_csv(path, index=False)


def trade(**kw):
    r = {"universe": "all", "mode": "conservative", "symbol": "1111", "signal": "B4", "H": 10,
         "signal_date": "1999-01-05", "sample": "train", "status": "filled", "net": 0.0111, "ret": 0.0169}
    r.update(kw)
    return r


def make(d, rows=None, full=0):
    r48, r49 = os.path.join(d, "r48"), os.path.join(d, "r49")
    res = os.path.join(r49, "results")
    jdump(os.path.join(res, "summary.json"), {"meta": {
        "data_end": "1999-12-31", "symbols_total": 5, "n_restored": 2, "symbols_restored": ["1111", "2222"],
        "cost": 0.00585, "split_date": "2024-03-31", "primary_mode": "conservative",
        "quality_counts": {"conservative": {"entered": 4321, "deferred": 379, "unexitable": 3, "flag_jump": 132,
                                            "flag_missing_day": 949, "flag_adj_unavailable": 0, "purged": 303,
                                            "defer_reason": {"limit_down": 188}}},
        "exec_compare": {"r48_filled": 43367, "r48_one_price_exit": 335, "r48_cross_split": 301,
                         "r48_future_excluded": 4654}},
        "rows": rows if rows is not None else [srow(), srow(sample="oos", n=12), srow(signal="S3", n=55),
                                               srow(mode="base", mean_net=0.0456)]})
    csv(os.path.join(res, "exec_compare_summary.csv"),
        [{"universe": "all", "signal": "B4", "horizon": 10, "sample": s, "mode": "conservative", "r48_n": 120,
          "r49_n": 123, "r48_mean": 0.0222, "r49_mean": 0.0123, "diff_mean": -0.0099, "r48_win": 0.6, "r49_win": 0.5}
         for s in ("all", "train", "oos")])
    csv(os.path.join(res, "trades.csv"), [trade(net=0.02), trade(signal_date="1999-02-01", net=0.04),
                                          trade(signal_date="1999-03-01", status="unfill_limit_up", net=None)])
    csv(os.path.join(r48, "results", "trades.csv"),
        [trade(net=0.01), trade(signal_date="1999-02-01", net=0.03), trade(signal_date="1999-04-01", net=0.5)])
    csv(os.path.join(r49, "actions", "coverage.csv"),
        [{"symbol": str(1000 + i), "market": "TWSE", "level": v, "reason": "假", "events": 1, "ok_rows": 1, "rows": 1}
         for i, v in enumerate(["full"] * full + ["partial"] * 2 + ["unavailable"] * 3)])
    jdump(os.path.join(r49, "actions", "summary.json"),
          {"official_complete": {"TWSE": False, "TPEx": False}, "official_problems": {"TWSE": 24, "TPEx": 24},
           "reconcile": {"一致": 0, "官方未取得": 1306}, "jumps": 34})
    csv(os.path.join(r49, "actions", "events.csv"),
        [{"symbol": "3333", "ex_date": "1999-05-05", "ref_price": 10.5, "status": "mirror_only"}])
    jdump(os.path.join(res, "paired_meta.json"),
          {"groups": {"n_trusted": full, "n_unadjusted": 5 - full, "data_incomplete": full == 0,
                      "coverage_problem": ""}})
    d0 = {"universe": "unadjusted", "mode": "conservative", "dedupe": "dedupe60", "comparison": "s3_minus_H10",
          "subset": "all_events", "sample": "all", "n": 77, "n_blocks": 9, "insufficient": False, "a_net_mean": 0.0155,
          "b_net_mean": 0.0055, "diff_mean": 0.01, "diff_ci_lo": -0.002, "diff_ci_hi": 0.022, "diff_p_holm": 0.618}
    csv(os.path.join(res, "paired_diffs.csv"),
        [d0, dict(d0, sample="oos", n=4, insufficient=True), dict(d0, subset="s3_triggered", diff_mean=0.0777)])
    csv(os.path.join(res, "paired_arm_stats.csv"),
        [{"universe": "unadjusted", "mode": "conservative", "dedupe": "dedupe60", "arm": "s3", "set": "primary60",
          "sample": "all", "n": 77, "n_cash": 0, "n_censored": 1, "n_deferred": 2, "n_unexitable": 0,
          "insufficient": False, "holding_mean": 21.5, "win_rate": 0.44, "net_mean": 0.0155, "net_median": 0.001,
          "excess_pool_mean": 0.002, "net_ci_lo": -0.01, "net_ci_hi": 0.04}])
    jdump(os.path.join(res, "research", "summary.json"), {"meta": {"n_restored": 4, "cost": 0.00585}, "rows": [
        srow(universe="all_research_mirror", n=131, mean_net=0.0666, win_rate=0.61)]})
    base = [srow(universe="all_unadjusted", n=140, mean_net=0.0555, win_rate=0.52)]
    with open(os.path.join(res, "summary.json"), encoding="utf-8") as fh:
        s = json.load(fh)
    s["rows"] += base
    jdump(os.path.join(res, "summary.json"), s)
    t = pd.read_csv(os.path.join(res, "trades.csv"), dtype={"symbol": str})
    extra = [trade(universe="all_unadjusted", symbol="3333", net=0.07),
             trade(universe="all_unadjusted", symbol="3333", signal_date="1999-06-01", net=0.9)]
    pd.concat([t, pd.DataFrame(extra)]).to_csv(os.path.join(res, "trades.csv"), index=False)
    csv(os.path.join(res, "research", "trades.csv"), [trade(universe="all_research_mirror", symbol="3333", net=0.09)])
    return r48, r49


def app(r48, r49):
    script = (f"import sys; sys.path.insert(0, {HERE!r})\nimport streamlit as st\nimport r49_results_ui as R\n"
              f"R.render_r49(st, {r49!r}, {r48!r})\n")
    at = AppTest.from_string(script, default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    if any(x.key == "r49_u" for x in at.selectbox):
        sel = at.selectbox(key="r49_u")
        sel.select("all").run()          # 假資料的主要列在 all
        assert not at.exception, [e.value for e in at.exception]
    return at


def text(at):
    out = [e.value for k in ("markdown", "caption", "info", "warning", "error", "subheader") for e in getattr(at, k)]
    out += [d.value.to_csv(index=False) for d in at.dataframe]
    return "\n".join(map(str, out))


class TestR49Panel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def test_default_universe_is_large_population(self):
        r48, r49 = make(self.d)
        import r49_results_ui as R
        self.assertEqual(R.universes(R.load(r49, r48))[0], "all_unadjusted")

    def test_nothing_there(self):
        at = app(os.path.join(self.d, "a"), os.path.join(self.d, "b"))
        self.assertIn("尚無實測資料", text(at))
        self.assertEqual(len(at.dataframe), 0)

    def test_coverage_and_quality_facts(self):
        at = app(*make(self.d))
        t = text(at)
        errs = "\n".join(e.value for e in at.error)
        for s in ("full 0", "partial 2", "unavailable 3", "官方", "無法比較"):
            self.assertIn(s, errs)
        for s in ("1306", "34", "335", "301", "4654", "379", "949", "303", "樣本不足", "未驗證"):
            self.assertIn(s, t)

    def test_same_stock_restore_table_marks_small_samples(self):
        row = {"signal": "B4", "horizon": 10, "mode": "conservative", "sample": "oos", "n_raw": 12, "n_adj": 11,
               "n_matched": 10, "mean_raw": 0.01, "mean_adj": 0.02, "win_raw": 0.5, "win_adj": 0.6,
               "excess_pool_raw": 0.0, "excess_pool_adj": 0.001, "matched_diff": 0.01}
        import r49_results_ui as R
        t = R.same_restore_table({"restore_same": pd.DataFrame([row])}, "conservative", 10, "oos")
        self.assertEqual(t["樣本註記"].tolist(), ["樣本不足"])
        self.assertEqual(len(R.same_restore_table({"restore_same": None}, "conservative", 10, "oos")), 0)

    def test_before_after_same_data_and_matched_same_signals(self):
        t = text(app(*make(self.d)))
        for s in ("+2.22%", "+1.23%", "-0.99%"):          # 規則前後（成交集合不同）
            self.assertIn(s, t)
        for s in ("+2.00%", "+3.00%", "+1.00%"):          # 同一批訊號：R48 2% → R49 3%
            self.assertIn(s, t)
        self.assertNotIn("+50.00%", t)                    # 只在 R48 成交者不得混入同樣本均值

    def test_main_results_ci_counts_and_oos_flag(self):
        t = text(app(*make(self.d)))
        for s in ("123", "+1.23%", "50.0%", "+0.21%", "-0.33%", "-0.44% ～ +0.88%", "-1.00% ～ +3.00%", "0.432",
                  "樣本不足"):
            self.assertIn(s, t)

    def test_sell_signal_has_no_winrate(self):
        at = app(*make(self.d))
        found = False
        for f in at.dataframe:
            v = f.value
            if "訊號" in v.columns and v["訊號"].astype(str).str.startswith("S3").any():
                found = True
                self.assertNotIn("勝率", v.columns)
        self.assertTrue(found)

    def test_mode_switch(self):
        at = app(*make(self.d))
        at.selectbox(key="r49_mode").select("base").run()
        self.assertIn("+4.56%", text(at))

    def test_paired(self):
        at = app(*make(self.d))
        t = text(at)
        for s in ("+1.55%", "+0.55%", "-0.20% ～ +2.20%", "0.618", "樣本不足", "可信還原組 0 檔"):
            self.assertIn(s, t)
        self.assertNotIn("+7.77%", t)                     # 事後條件子樣本不得混入主表

    def test_research_mirror_restore_compare_is_flagged(self):
        at = app(*make(self.d))
        t = text(at)
        for s in ("研究用", "非官方", "+5.55%", "+6.66%", "140", "131"):
            self.assertIn(s, t)
        for s in ("+7.00%", "+9.00%", "+2.00%"):            # 同一批訊號：未還原 7% → 鏡像 9%
            self.assertIn(s, t)
        self.assertNotIn("+90.00%", t)

    def test_invalid_values_rejected(self):
        t = text(app(*make(self.d, rows=[srow(win_rate=77, n=-3, mean_net="x")])))
        self.assertNotIn("7700", t)
        self.assertIn("尚無實測資料", t)

    def test_report(self):
        import build_report_r49 as B
        r48, r49 = make(self.d)
        out, ok = B.build(r49, r48)
        with open(out, encoding="utf-8") as fh:
            h = fh.read()
        self.assertTrue(ok)
        for s in ("R48", "R49", "樣本不足", "+1.23%", "無法比較", "未驗證", 'class="bad"', "研究用", "+6.66%"):
            self.assertIn(s, h)
        self.assertNotIn("http://", h.split("<body>")[0])
        out, ok = B.build(os.path.join(self.d, "none"), r48)
        with open(out, encoding="utf-8") as fh:
            self.assertIn("尚無實測資料", fh.read())
        self.assertFalse(ok)

    def test_wired_into_scan_panel(self):
        r48, r49 = make(self.d)
        script = (f"import sys, os; sys.path.insert(0, {HERE!r}); os.environ['R49_DATA']={r49!r}; "
                  f"os.environ['R48_DATA']={r48!r}; os.environ['GRANVILLE_RESULTS_DIR']={r48!r}\n"
                  "import streamlit as st\nimport granville_ui as U\nU.render_granville_scan(st, ['2330'], lambda s: None)\n")
        keys = ("R49_DATA", "R48_DATA", "GRANVILLE_RESULTS_DIR")
        old = {k: os.environ.get(k) for k in keys}
        try:
            at = AppTest.from_string(script, default_timeout=60).run()
        finally:
            for k, v in old.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v
        self.assertEqual([e.value for e in at.exception], [])
        self.assertIn("R48 vs R49", text(at))


if __name__ == "__main__":
    unittest.main()
