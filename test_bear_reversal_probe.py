"""test_bear_reversal_probe.py — 空頭反轉點可行性 R1 探針測試（離線、不連網、不碰正式服務）"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from dataclasses import replace

import numpy as np
import pandas as pd

import bear_reversal_probe as B

P = B.Params()
HERE = os.path.dirname(os.path.abspath(__file__))


def small():
    return B.make_synthetic_panel(n_sym=4, n_days=400, seed=7, with_delisted=True)


def one_symbol(n=300, seed=1):
    p, m, u = B.make_synthetic_panel(n_sym=1, n_days=n, seed=seed, with_delisted=False)
    return p, m, u


def feats(p, m, P_=P):
    mk = B.market_bear(m, P_)
    g = p.sort_values("date").reset_index(drop=True)
    return B.compute_features(g, mk, P_), g, mk


class SanitizeTests(unittest.TestCase):
    def test_empty_frame(self):
        p, m, u = small()
        c, rep = B.sanitize_prices(p.iloc[0:0], u)
        self.assertEqual(len(c), 0)
        self.assertEqual(rep["rows_clean"], 0)

    def test_single_row_no_crash_and_insufficient_history(self):
        p, m, u = small()
        c, rep = B.sanitize_prices(p.iloc[:1], u)
        self.assertEqual(len(c), 1)
        clean, rep2, mk, frames, ind = B._prepare(p.iloc[:1], m, u, P)
        self.assertEqual(frames, {})
        self.assertTrue(rep2["symbols_insufficient_history"])

    def test_nan_posinf_neginf_quarantined(self):
        p, m, u = small()
        p = p.copy()
        p.loc[0, "close"] = np.nan
        p.loc[1, "high"] = np.inf
        p.loc[2, "low"] = -np.inf
        c, rep = B.sanitize_prices(p, u)
        self.assertEqual(rep["quarantine"]["NONFINITE_OR_NONNUMERIC_PRICE"], 3)
        self.assertEqual(len(c), len(p) - 3 - rep["quarantine"]["OUTSIDE_MEMBERSHIP_PERIOD"])

    def test_duplicate_and_unordered_dates(self):
        p, m, u = small()
        a = p[p.symbol == "S00"].copy()
        dup_same = a.iloc[[5]].copy()
        dup_conf = a.iloc[[8]].copy()
        dup_conf["close"] = dup_conf["close"] * 1.01
        dup_conf["high"] = dup_conf["high"] * 1.02
        x = pd.concat([a, dup_same, dup_conf]).sample(frac=1, random_state=3)
        c, rep = B.sanitize_prices(x, u)
        c0 = c[c.symbol == "S00"]
        self.assertTrue(c0["date"].is_monotonic_increasing)
        self.assertFalse(c0.duplicated("date").any())
        self.assertEqual(rep["quarantine"]["DUPLICATE_CONFLICT_KEYS"], 1)
        self.assertEqual(len(c0), len(a) - 1)  # 相同重複去重、衝突整鍵隔離

    def test_timezone_dates_map_to_taipei_calendar_day(self):
        p, m, u = small()
        a = p[p.symbol == "S00"].iloc[:5].copy()
        a["date"] = pd.to_datetime(a["date"]).dt.tz_localize("Asia/Taipei")  # 00:00+08 = 前一日 16:00 UTC
        c, _ = B.sanitize_prices(a, u)
        self.assertEqual(list(c["date"]), list(pd.to_datetime(p[p.symbol == "S00"].iloc[:5]["date"])))
        b = a.copy()
        b["date"] = b["date"].dt.tz_convert("UTC").astype(str)  # 字串帶 offset
        c2, _ = B.sanitize_prices(b, u)
        self.assertEqual(list(c2["date"]), list(c["date"]))

    def test_non_numeric_price_and_volume(self):
        p, m, u = small()
        p = p.copy()
        p["open"] = p["open"].astype(object)
        p.loc[0, "open"] = "abc"
        p["volume"] = p["volume"].astype(object)
        p.loc[1, "volume"] = "x"
        p.loc[2, "volume"] = -5
        c, rep = B.sanitize_prices(p, u)
        self.assertEqual(rep["quarantine"]["NONFINITE_OR_NONNUMERIC_PRICE"], 1)
        self.assertEqual(rep["quarantine"]["VOLUME_INVALID"], 2)

    def test_volume_zero_valid_and_counted(self):
        p, m, u = small()
        p = p.copy()
        p.loc[3, "volume"] = 0.0
        c, rep = B.sanitize_prices(p, u)
        self.assertEqual(rep["volume_zero_bars"], 1)
        self.assertEqual(rep["quarantine"]["VOLUME_INVALID"], 0)

    def test_suspension_gap_reported(self):
        p, m, u = small()
        a = p[p.symbol == "S00"]
        gap = pd.concat([a.iloc[:100], a.iloc[130:]])
        c, rep = B.sanitize_prices(gap, u)
        self.assertGreaterEqual(rep["gaps_gt7_calendar_days"], 1)

    def test_delisted_universe_and_missing_price_reported(self):
        p, m, u = small()
        c, rep = B.sanitize_prices(p, u)
        self.assertEqual(rep["universe_delisted_symbols"], 0 + int(u["delist_date"].notna().sum()))
        u2 = pd.concat([u, pd.DataFrame([{"symbol": "GONE", "list_date": pd.Timestamp("2019-01-02"),
                                           "delist_date": pd.Timestamp("2020-01-01"), "industry": "X"}])])
        c, rep = B.sanitize_prices(p, u2)
        self.assertEqual(rep["universe_symbols_without_prices"], 1)

    def test_rows_after_delist_dropped(self):
        p, m, u = small()
        u = u.copy()
        u.loc[u.symbol == "S00", "delist_date"] = pd.Timestamp("2019-06-28")
        c, rep = B.sanitize_prices(p, u)
        self.assertLessEqual(c[c.symbol == "S00"]["date"].max(), pd.Timestamp("2019-06-28"))
        self.assertGreater(rep["quarantine"]["OUTSIDE_MEMBERSHIP_PERIOD"], 0)

    def test_bad_types_fail_closed(self):
        p, m, u = small()
        with self.assertRaises(B.ProbeError):
            B.sanitize_prices([1, 2, 3], u)
        with self.assertRaises(B.ProbeError):
            B.sanitize_prices(p.drop(columns=["close"]), u)
        with self.assertRaises(B.DataMissing):
            B.sanitize_prices(p, None)
        with self.assertRaises(B.ProbeError):
            B.sanitize_prices(p, u.drop(columns=["delist_date"]))
        with self.assertRaises(B.ProbeError):
            B.Params(mode="whatever")
        with self.assertRaises(B.ProbeError):
            B.Params(dd_thr=float("nan"))
        with self.assertRaises(B.ProbeError):
            B.Params(horizon=0)
        with self.assertRaises(B.ProbeError):
            B.market_bear("x", P)

    def test_input_dataframe_unchanged(self):
        p, m, u = small()
        p0, m0, u0 = p.copy(deep=True), m.copy(deep=True), u.copy(deep=True)
        B._prepare(p, m, u, P)
        pd.testing.assert_frame_equal(p, p0)
        pd.testing.assert_frame_equal(m, m0)
        pd.testing.assert_frame_equal(u, u0)
        f, g, mk = feats(*one_symbol()[:2])
        B.detect_events(f, (2,), P, "S00")


class TimingTests(unittest.TestCase):
    def test_pre_open_view_is_shifted_post_close_not(self):
        p, m, _ = one_symbol()
        g = p.sort_values("date").reset_index(drop=True)
        v1, v2 = B._view(g, "post_close"), B._view(g, "pre_open")
        self.assertTrue(np.allclose(v1["close"], g["close"]))
        self.assertTrue(np.allclose(v2["close"].iloc[1:], g["close"].iloc[:-1]))
        self.assertTrue(np.isnan(v2["close"].iloc[0]))

    def test_pre_open_tamper_today_does_not_change_today_signal(self):
        p, m, _ = one_symbol(300)
        g = p.sort_values("date").reset_index(drop=True)
        t = 200
        g2 = g.copy()
        for c in ("open", "high", "low", "close"):
            g2.loc[t, c] = g2.loc[t, c] * 0.5
        g2.loc[t, "high"] = g.loc[t, "high"] * 0.5
        Pp = replace(P, mode="pre_open")
        mk = B.market_bear(m, Pp)
        a, b = B.compute_features(g, mk, Pp), B.compute_features(g2, mk, Pp)
        for col in ["bear"] + [f"c{i}" for i in B.COND_IDS]:
            self.assertEqual(a[col].iloc[t], b[col].iloc[t], col)  # 盤前訊號不得看到當日價
        Pc = P
        mk = B.market_bear(m, Pc)
        a, b = B.compute_features(g, mk, Pc), B.compute_features(g2, mk, Pc)
        self.assertNotEqual(a["close_v"].iloc[t], b["close_v"].iloc[t])  # 盤後版本可用當日收盤

    def test_label_windows_differ_by_mode(self):
        n = 40
        d = pd.bdate_range("2020-01-01", periods=n)
        c = np.full(n, 100.0)
        raw = pd.DataFrame({"date": d, "open": c, "high": c + 1, "low": c - 1, "close": c})
        raw.loc[11, "high"] = 120.0  # 在 pos=10 的次日
        atr = np.full(n, 2.0)
        lp = B.label_all(raw, atr, replace(P, mode="post_close"))
        self.assertTrue(lp.loc[10, "succ_atr"])      # 次日 (11) 在視窗內
        raw.loc[11, "high"] = 101.0
        raw.loc[10, "high"] = 120.0                   # 訊號日當天高點
        lp = B.label_all(raw, atr, replace(P, mode="post_close"))
        self.assertFalse(lp.loc[10, "succ_atr"])     # post_close 不得把訊號日當天算入
        lo = B.label_all(raw, atr, replace(P, mode="pre_open"))
        self.assertTrue(lo.loc[10, "succ_atr"])      # pre_open 以當日開盤進場，當日高點可算


class StateMachineTests(unittest.TestCase):
    def _f(self, close, high, low_min):
        n = len(close)
        return pd.DataFrame({"date": pd.bdate_range("2021-01-04", periods=n), "close_v": close, "high_v": high,
                             "low_min": low_min})

    def test_confirm_then_one_event(self):
        close = [10, 10, 10.5, 11, 11, 11]
        high = [10.2, 10.2, 10.6, 11.1, 11.1, 11.1]
        f = self._f(close, high, [9] * 6)
        raw = np.array([0, 1, 1, 1, 1, 0], bool)
        st, ev, rd = B.run_state(f, raw, P, "X")
        self.assertEqual(len(ev), 1)            # 連續多日同一候選只算 1 件
        self.assertEqual(ev[0]["outcome"], "confirmed")
        self.assertEqual(rd, 4)
        self.assertEqual(list(st[:4]), ["no_signal", "candidate", "confirmed", "no_signal"])

    def test_fail_line_break(self):
        f = self._f([10, 10, 8.5, 8, 8], [10.2] * 5, [9] * 5)
        st, ev, _ = B.run_state(f, np.array([0, 1, 0, 0, 0], bool), P, "X")
        self.assertEqual(ev[0]["outcome"], "failed")
        self.assertEqual(st[2], "failed")

    def test_timeout_failed(self):
        n = 10
        f = self._f([10] * n, [10.5] * n, [9] * n)
        st, ev, _ = B.run_state(f, np.array([0, 1] + [0] * 8, bool), replace(P, confirm_window=3), "X")
        self.assertEqual(ev[0]["outcome"], "failed")
        self.assertEqual(ev[0]["resolve"], 4)

    def test_rearm_only_after_raw_false(self):
        close = [10, 10, 10.5, 11, 11, 10, 10, 10.6]
        high = [10.2] * 8
        high[1] = 10.2
        f = self._f(close, [x + 0.1 for x in close], [9] * 8)
        raw = np.array([0, 1, 1, 1, 1, 0, 1, 1], bool)
        st, ev, _ = B.run_state(f, raw, P, "X")
        ids = [e["event_id"] for e in ev]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ev), 2)  # raw 中斷後才允許新事件

    def test_multiple_same_day_signals_distinct_symbols(self):
        p, m, u = small()
        clean, rep, mk, frames, ind = B._prepare(p, m, u, P)
        evs = []
        for sym, g in frames.items():
            f = B.compute_features(g, mk, P)
            evs += [e for e, _ in B.detect_events(f, (2,), P, sym)["C"]]
        self.assertEqual(len(evs), len(set(evs)))  # event_id 全域唯一（含同日多標的）

    def test_open_event_at_end_of_data(self):
        f = self._f([10, 10, 10], [10.5] * 3, [9] * 3)
        st, ev, _ = B.run_state(f, np.array([0, 0, 1], bool), P, "X")
        self.assertEqual(ev[0]["outcome"], "open")


class ConditionTests(unittest.TestCase):
    def test_conditions_only_in_bear_state_and_boolean(self):
        p, m, _ = one_symbol(400, seed=4)
        f, g, mk = feats(p, m)
        for i in B.COND_IDS:
            col = f[f"c{i}"]
            self.assertEqual(col.dtype, bool)
            self.assertFalse((col & ~f["bear"]).any())

    def test_empty_and_short_history_yield_no_signals(self):
        p, m, _ = one_symbol(30)
        f, g, mk = feats(p, m)
        self.assertFalse(f["bear"].any())
        det = B.detect_events(f, (2,), P, "S00")
        self.assertEqual(det["C"], [])
        e = B.compute_features(p.iloc[0:0].reset_index(drop=True), mk, P)
        self.assertEqual(len(e), 0)
        one = B.compute_features(p.iloc[:1].reset_index(drop=True), mk, P)
        self.assertFalse(one["bear"].any())

    def test_zero_denominators_safe(self):
        n = 120
        d = pd.bdate_range("2020-01-01", periods=n)
        flat = pd.DataFrame({"date": d, "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0, "volume": 0.0})
        mkt = pd.DataFrame({"date": d, "close": 100.0})
        mk = B.market_bear(mkt, P)
        f = B.compute_features(flat, mk, P)  # ATR=0、價量全平：不得拋例外、不得產生訊號
        self.assertFalse(f["bear"].any())
        lab = B.label_all(flat, f["atr"].to_numpy(), P)
        self.assertFalse(lab["valid"].any())  # ATR=0 → 標籤無效而非除零

    def test_insufficient_forward_days_invalid(self):
        n = 30
        d = pd.bdate_range("2020-01-01", periods=n)
        c = np.linspace(10, 12, n)
        raw = pd.DataFrame({"date": d, "open": c, "high": c + .2, "low": c - .2, "close": c})
        lab = B.label_all(raw, np.full(n, 0.5), P)
        self.assertTrue(lab["valid"].iloc[0])
        self.assertFalse(lab["valid"].iloc[-1])
        self.assertFalse(lab["valid"].iloc[n - P.horizon])  # post_close 差 1 根
        self.assertTrue(lab["valid"].iloc[n - P.horizon - 1])
        self.assertTrue(np.isnan(lab["ret20"].iloc[n - 10]))  # 不足 20 日 → NaN，不補值

    def test_label_atr_and_pct_independent_and_tie_is_failure(self):
        n = 30
        d = pd.bdate_range("2020-01-01", periods=n)
        c = np.full(n, 100.0)
        raw = pd.DataFrame({"date": d, "open": c, "high": c + 0.1, "low": c - 0.1, "close": c})
        raw.loc[3, "high"], raw.loc[3, "low"] = 110.0, 90.0  # 同日同時觸及目標與停損
        lab = B.label_all(raw, np.full(n, 3.0), P)
        self.assertFalse(lab.loc[0, "succ_atr"])
        self.assertTrue(lab.loc[0, "fail_atr"])
        self.assertTrue(lab.loc[0, "fail_pct"])
        self.assertEqual(lab.loc[0, "dlow"], 3)  # 低點在訊號後第 3 個交易日

    def test_zero_valid_baseline_metrics_no_nan_string(self):
        ev = pd.DataFrame(columns=["valid", "succ_atr", "succ_pct", "fail_atr", "fail_pct", "mfe", "mae", "ret5", "ret10", "ret20", "dlow", "date"])
        m = B._metrics(ev, {"atr": 0, "pct": 0}, P, 0)
        self.assertEqual(m["valid_events"], 0)
        self.assertIsNone(m["precision_atr"])
        self.assertNotIn("nan", json.dumps(m).lower())


class PointInTimeTests(unittest.TestCase):
    def _tamper(self, g, T):
        g2 = g.copy()
        mk = g2["date"] > T
        for c in ("open", "high", "low", "close"):
            g2.loc[mk, c] = g2.loc[mk, c] * 3.1
        g2.loc[mk, "high"] *= 1.2
        return g2

    def test_future_price_tampering_does_not_change_history(self):
        for mode in ("post_close", "pre_open"):
            Pm = replace(P, mode=mode)
            p, m, _ = one_symbol(400, seed=11)
            g = p.sort_values("date").reset_index(drop=True)
            T = g["date"].iloc[250]
            g2 = self._tamper(g, T)
            m2 = m.copy()
            m2.loc[m2["date"] > T, "close"] *= 0.4
            a = B.compute_features(g, B.market_bear(m, Pm), Pm)
            b = B.compute_features(g2, B.market_bear(m2, Pm), Pm)
            sel = (a["date"] <= T).to_numpy()
            for col in ["bear"] + [f"c{i}" for i in B.COND_IDS]:
                self.assertTrue((a[col].to_numpy()[sel] == b[col].to_numpy()[sel]).all(), (mode, col))
            for spec in B.SPECS:
                da, db = B.detect_events(a, spec, Pm, "S"), B.detect_events(b, spec, Pm, "S")
                self.assertTrue((da["states"][sel] == db["states"][sel]).all(), (mode, spec))
                self.assertEqual([x for x in da["C"] if a["date"].iloc[x[1]] <= T],
                                 [x for x in db["C"] if b["date"].iloc[x[1]] <= T])

    def test_labels_never_enter_features(self):
        p, m, _ = one_symbol(300)
        f, g, mk = feats(p, m)
        for bad in ("succ", "fail", "mfe", "mae", "ret", "dlow"):
            self.assertFalse([c for c in f.columns if c.startswith(bad)])

    def test_pit_self_check_detects_leak(self):
        p, m, u = small()
        clean, rep, mk, frames, ind = B._prepare(p, m, u, P)
        self.assertTrue(B.pit_self_check(frames, mk, (2,), P))
        orig = B.compute_features

        def leaky(df, mk_, P_):
            f = orig(df, mk_, P_)
            f["c2"] = f["c2"] | (f["close_v"].shift(-3) > f["close_v"])  # 偷看未來
            return f
        B.compute_features = leaky
        try:
            self.assertFalse(B.pit_self_check(frames, mk, (2,), P))
        finally:
            B.compute_features = orig


class ConcurrencyTests(unittest.TestCase):
    def test_32_threads_repeated_runs_identical(self):
        p, m, _ = one_symbol(300, seed=5)
        g = p.sort_values("date").reset_index(drop=True)
        mk = B.market_bear(m, P)
        ref = None
        out, errs = [], []

        def work():
            try:
                for _ in range(3):
                    f = B.compute_features(g, mk, P)
                    d = B.detect_events(f, (2,), P, "S00")
                    lab = B.label_all(g, f["atr"].to_numpy(), P)
                    out.append((tuple(d["C"]), tuple(d["D"]), tuple(d["B"]), tuple(d["states"]),
                                lab["succ_atr"].to_numpy().tobytes(), np.nan_to_num(lab["ret10"].to_numpy()).tobytes()))
            except Exception as e:  # noqa
                errs.append(e)
        ts = [threading.Thread(target=work) for _ in range(32)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errs, [])
        self.assertEqual(len(out), 96)
        self.assertEqual(len(set(out)), 1)

    def test_pipeline_deterministic_across_runs(self):
        p, m, u = small()
        clean, rep, mk, frames, ind = B._prepare(p, m, u, P)
        lo, hi = clean["date"].min(), clean["date"].max()
        r1, e1 = B._eval(dict(frames), mk, ind, (2,), P, lo, hi)
        r2, e2 = B._eval(dict(frames), mk, ind, (2,), P, lo, hi)
        self.assertEqual(json.dumps(r1, sort_keys=True, default=str), json.dumps(r2, sort_keys=True, default=str))
        pd.testing.assert_frame_equal(e1["A"], e2["A"])


class BaselineAndVerdictTests(unittest.TestCase):
    def test_four_baselines_same_universe_and_costs(self):
        p, m, u = small()
        clean, rep, mk, frames, ind = B._prepare(p, m, u, P)
        res, ev = B._eval(frames, mk, ind, (2,), P, clean["date"].min(), clean["date"].max())
        self.assertEqual(set(ev), {"A", "B", "C", "D"})
        self.assertLessEqual(len(ev["A"]), len(ev["C"]))
        self.assertLessEqual(len(ev["D"]), len(ev["C"]))
        for k in "ABCD":
            if res[k]["valid_events"]:
                self.assertAlmostEqual(res[k]["net_mean_ret10"], res[k]["mean_ret10"] - P.cost)
        self.assertTrue(set(ev["A"]["symbol"]) <= set(frames))

    def test_missing_data_dir_is_BLOCKED(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as o:
            rc = B.main(["run", "--data-dir", d, "--out", o])
            self.assertEqual(rc, 2)
            with open(os.path.join(o, "report.json")) as fh:
                rep = json.load(fh)
            self.assertEqual(rep["verdict"], "BLOCKED")
            self.assertTrue(os.path.exists(os.path.join(o, "events_detail.csv")))

    def test_missing_universe_is_BLOCKED(self):
        p, m, _ = small()
        rep, ev = B.run_probe(p, m, None, P)
        self.assertEqual(rep["verdict"], "BLOCKED")

    def test_short_history_is_INCONCLUSIVE_and_never_PASS(self):
        p, m, u = small()
        rep, ev = B.run_probe(p, m, u, P)
        self.assertIn(rep["verdict"], ("INCONCLUSIVE",))
        self.assertNotEqual(rep["verdict"], "PASS")

    def test_no_delisted_universe_cannot_pass(self):
        p, m, u = B.make_synthetic_panel(n_sym=3, n_days=300, seed=2, with_delisted=False)
        rep, ev = B.run_probe(p, m, u, P)
        self.assertTrue(any("存活者偏差" in r for r in rep["reasons"]))
        self.assertNotEqual(rep["verdict"], "PASS")

    def test_verdict_vocabulary_closed(self):
        p, m, u = small()
        rep, _ = B.run_probe(p, m, u, P)
        self.assertIn(rep["verdict"], ("PASS", "FAIL", "INCONCLUSIVE", "BLOCKED"))

    def test_dominance_flags_single_symbol(self):
        base = {"valid": True, "succ_atr": True, "succ_pct": True, "date": pd.Timestamp("2022-03-01"), "industry": "I"}
        C = pd.DataFrame([dict(base, symbol="A") for _ in range(60)])
        Bd = pd.DataFrame([dict(base, symbol="A", succ_atr=False, succ_pct=False) for _ in range(60)])
        dom = B._dominance({"C": C, "B": Bd}, P)
        self.assertTrue(dom["symbol"]["dominated"])  # 全部事件來自單一個股 → 移除後無事件 → 判定被主導

    def test_criteria_require_all(self):
        res = {"C": {"valid_events": 80, "precision_atr": .4, "precision_pct": .4, "mean_mfe10": .06, "mean_mae10": -.03,
                     "net_mean_ret10": .01, "net_mean_mfe10": .05},
               "B": {"valid_events": 200, "precision_atr": .25, "precision_pct": .25, "mean_mfe10": .05, "mean_mae10": -.03,
                     "net_mean_ret10": .0, "net_mean_mfe10": .04}}
        self.assertTrue(all(B._criteria(res, {}, P).values()))
        res["C"]["precision_pct"] = .30  # 固定% 標籤只提升 5pp → 不通過（不得事後挑較好的標籤）
        self.assertFalse(all(B._criteria(res, {}, P).values()))
        res["C"]["precision_pct"] = .4
        res["C"]["mean_mae10"] = -.05
        self.assertFalse(B._criteria(res, {}, P)["mae_not_worse"])

    def test_final_holdout_runs_once(self):
        p, m, u = small()
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "final_run.lock"), "w") as fh:
                fh.write("x")
            # 小資料到不了最終階段（INCONCLUSIVE），但鎖檔存在時若到達最終階段必拒絕；此處確認鎖檔不被誤刪
            B.run_probe(p, m, u, P, out_dir=d)
            self.assertTrue(os.path.exists(os.path.join(d, "final_run.lock")))

    def test_synthetic_cli_banner_and_no_research_verdict(self):
        with tempfile.TemporaryDirectory() as o:
            r = subprocess.run([sys.executable, "-W", "error", os.path.join(HERE, "bear_reversal_probe.py"), "synthetic", "--out", o],
                               capture_output=True, text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stderr[-500:])
            with open(os.path.join(o, "report.json")) as fh:
                rep = json.load(fh)
            self.assertIn("SYNTHETIC_MECHANICS_ONLY_NOT_A_RESULT", rep["BANNER"])
            self.assertNotIn("verdict", rep)


if __name__ == "__main__":
    unittest.main(verbosity=2)
