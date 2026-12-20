# -*- coding: utf-8 -*-
"""【R44】granville_bt 機制測試。全部用人工合成K線，只驗證計算流程（進場時點、成本、去重、不可成交、無未來函數、未驗證輸出），
不產生也不代表任何真實績效。執行：python3 test_granville_bt.py"""
import json
import os
import tempfile
import unittest

import numpy as np
import pandas as pd

import granville as G
import granville_bt as B
from test_granville import U, D, mk


def _read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def frames_b1(extra=()):
    c = U + [118] * 6 + [132] + list(extra)
    return {"AAA": mk(c)}


class TestBacktestMechanics(unittest.TestCase):
    def setUp(self):
        # 合成情境的跳空較大；機制測試時暫時放寬異常K線門檻（異常規則另有專屬測試用預設值）
        self._old = (B.ANOM_MOVE, B.ANOM_RANGE)
        B.ANOM_MOVE, B.ANOM_RANGE = 0.5, 1.0

    def tearDown(self):
        B.ANOM_MOVE, B.ANOM_RANGE = self._old

    def test_anomaly_guard_skips_event_with_default_threshold(self):
        B.ANOM_MOVE, B.ANOM_RANGE = self._old
        c = U + [118] * 6 + [132, 134, 136, 138, 140, 142, 144, 146, 148, 150, 152, 154]   # 118→132 = +11.9% > 11.5%
        clean, _ = B.prepare({"AAA": mk(c)})
        for k in B.SKIPPED:
            B.SKIPPED[k] = 0
        ev = B.events_for(clean, codes=["B1"])
        self.assertTrue(ev.empty)
        self.assertGreater(B.SKIPPED["anomaly"], 0)

    def test_entry_next_open_exit_close_and_cost(self):
        c = U + [118] * 6 + [132, 134, 136, 138, 140, 142, 144, 146, 148, 150, 152, 154]
        df = mk(c)
        clean, _ = B.prepare({"AAA": df})
        ev = B.events_for(clean, codes=["B1"])
        e = ev[(ev.code == "B1") & (ev.H == 10)].iloc[0]
        t = list(clean["AAA"].index).index(pd.Timestamp(e.date))
        d = clean["AAA"]
        self.assertAlmostEqual(e.ret, d.close.iloc[t + 10] / d.open.iloc[t + 1] - 1, places=12)   # 隔日開盤進、第10根收盤出
        s = B.summarize(ev)
        r = [x for x in s if x["code"] == "B1" and x["H"] == 10][0]
        self.assertAlmostEqual(r["all"]["mean_net"], e.ret - B.COST, places=12)                   # 扣成本

    def test_short_view_sign_and_cost(self):
        c = D + [112] * 6 + [104] + [102, 100, 98, 96, 94, 92, 90, 88, 86, 84, 82, 80]
        clean, _ = B.prepare({"AAA": mk(c)})
        ev = B.events_for(clean, codes=["S1"])
        e = ev[ev.H == 10].iloc[0]
        r = [x for x in B.summarize(ev) if x["code"] == "S1" and x["H"] == 10][0]
        self.assertEqual(r["view"], "放空視角")
        self.assertAlmostEqual(r["all"]["mean_net"], -e.ret - B.COST, places=12)
        self.assertAlmostEqual(r["raw_fwd_mean"], e.ret, places=12)                               # 原始前瞻報酬另列

    def test_no_event_without_enough_future_bars(self):
        clean, _ = B.prepare(frames_b1())
        self.assertTrue(B.events_for(clean, codes=["B1"]).empty)    # 訊號後沒有 5 根 → 不外插

    def test_one_price_bar_untradable_skipped(self):
        c = U + [118] * 6 + [132] + [134] * 12
        df = mk(c)
        i = len(U) + 7                                              # 訊號日隔日
        for col in ("Open", "High", "Low", "Close"):
            df.iloc[i, df.columns.get_loc(col)] = 134.0
        clean, _ = B.prepare({"AAA": df})
        self.assertTrue(B.events_for(clean, codes=["B1"]).empty)

    def test_dedupe_same_code_within_holding_period(self):
        rng = np.random.default_rng(3)
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, 500)))
        clean, _ = B.prepare({"AAA": mk(c, opens=np.r_[c[0], c[:-1]] * (1 + rng.normal(0, .004, 500)))})
        ev = B.events_for(clean)
        self.assertFalse(ev.empty)
        for (code, H), g in ev.groupby(["code", "H"]):
            idx = [list(clean["AAA"].index).index(pd.Timestamp(x)) for x in g.date]
            self.assertTrue(all(b - a > H for a, b in zip(idx, idx[1:])), (code, H))

    def test_no_lookahead_extra_future_data_does_not_change_past_events(self):
        rng = np.random.default_rng(11)
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, 600)))
        o = np.r_[c[0], c[:-1]]
        full, _ = B.prepare({"A": mk(c, opens=o)})
        part, _ = B.prepare({"A": mk(c[:450], opens=o[:450])})
        a = B.events_for(full); b = B.events_for(part)
        cut = part["A"].index[-21]
        a = a[pd.to_datetime(a.date) <= cut].drop(columns=["bench"]); b = b[pd.to_datetime(b.date) <= cut].drop(columns=["bench"])
        pd.testing.assert_frame_equal(a.reset_index(drop=True), b.reset_index(drop=True))

    def test_calendar_gap_event_skipped(self):
        c = U + [118] * 6 + [132] + [134] * 12
        df = mk(c)
        idx = df.index.to_list()
        shift = pd.Timedelta(days=40)
        df.index = pd.DatetimeIndex(idx[:len(U) + 9] + [x + shift for x in idx[len(U) + 9:]])   # 持有期中間缺40天
        clean, _ = B.prepare({"AAA": df})
        ev = B.events_for(clean, codes=["B1"])
        self.assertTrue(ev[ev.H == 10].empty)

    def test_unverified_output_has_no_numbers(self):
        with tempfile.TemporaryDirectory() as td:
            meta = B.run({}, td, "測試：無資料")
            self.assertEqual(meta["status"], "UNVERIFIED")
            rep = _read(os.path.join(td, "granville_bt_report.md"))
            self.assertIn("未驗證", rep); self.assertIn("非本輪重算", rep)
            self.assertNotIn("勝率 ", rep.split("## 固定規則與限制")[0].replace("勝率＝", ""))
            j = json.loads(_read(os.path.join(td, "granville_bt_summary.json")))
            self.assertEqual(j["summary"], []); self.assertEqual(j["b4_special"], [])

    def test_short_data_goes_to_gap_list(self):
        with tempfile.TemporaryDirectory() as td:
            meta = B.run({"AAA": mk(U[:30])}, td)
            self.assertEqual(meta["status"], "UNVERIFIED")
            j = json.loads(_read(os.path.join(td, "granville_bt_summary.json")))
            self.assertEqual([g["symbol"] for g in j["gaps"]], ["AAA"])

    def test_cli_runs_on_csv_dir_and_is_labelled_mechanics_only(self):
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as out:
            rng = np.random.default_rng(5)
            for s in ("X1", "X2"):
                c = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, 400)))
                d = mk(c, opens=np.r_[c[0], c[:-1]]).reset_index().rename(columns={"index": "date"})
                d.columns = [x.lower() for x in d.columns]
                d.to_csv(os.path.join(td, f"{s}.csv"), index=False)
            self.assertEqual(B.main(["--data-dir", td, "--out", out]), 0)
            self.assertTrue(os.path.exists(os.path.join(out, "granville_bt_report.md")))

    def test_b4_special_sensitivity_has_three_thresholds(self):
        rng = np.random.default_rng(9)
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.03, 700)))
        clean, _ = B.prepare({"A": mk(c, opens=np.r_[c[0], c[:-1]])})
        out = B.b4_special(clean)
        self.assertEqual(sorted({r["b4_dev_pct"] for r in out}), [-20.0, -15.0, -10.0])
        n = {thr: next(r for r in out if r["b4_dev_pct"] == thr and r["H"] == 10)["all"]["n"] for thr in (-10.0, -15.0, -20.0)}
        self.assertGreaterEqual(n[-10.0], n[-15.0]); self.assertGreaterEqual(n[-15.0], n[-20.0])   # 門檻越嚴樣本越少


if __name__ == "__main__":
    unittest.main(verbosity=2)
