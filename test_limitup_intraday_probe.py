"""test_limitup_intraday_probe.py — 漲停候選當沖可行性 R1 探針測試（離線、不連網、不碰正式服務）"""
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

import limitup_intraday_probe as L

P = L.Params()
HERE = os.path.dirname(os.path.abspath(__file__))
D0 = pd.Timestamp("2026-03-10")


def tr(sods, prices, qtys=None):
    n = len(sods)
    return pd.DataFrame({"sod": np.asarray(sods, float), "price": np.asarray(prices, float),
                         "quantity": np.asarray(qtys if qtys is not None else [100000.0] * n, float)})


def qt(rows):
    """rows: [(sod, bid1, bid_q1, ask1, ask_q1)]"""
    d = {"sod": [r[0] for r in rows]}
    for lv in L.LV:
        d[f"bid_price_{lv}"] = [r[1] for r in rows]; d[f"bid_qty_{lv}"] = [r[2] if lv == 1 else 0.0 for r in rows]
        d[f"ask_price_{lv}"] = [r[3] for r in rows]; d[f"ask_qty_{lv}"] = [r[4] if lv == 1 else 0.0 for r in rows]
    return pd.DataFrame(d)


def small(seed=3, n_sym=8, n_days=70):
    return L.make_synthetic(n_sym, n_days, seed=seed)


def deep_copy(fr):
    return {k: (v.copy(deep=True) if isinstance(v, pd.DataFrame) else v) for k, v in fr.items()}


class CleaningTests(unittest.TestCase):
    def test_empty_and_single_row(self):
        fr = small()
        e = deep_copy(fr); e["daily"] = e["daily"].iloc[0:0]
        s = L.Store(e, P)
        self.assertEqual(len(s.daily), 0); self.assertEqual(s.cal, [])
        one = deep_copy(fr); one["daily"] = one["daily"].iloc[:1]
        s = L.Store(one, P)
        self.assertEqual(len(s.daily), 1)
        self.assertEqual(s.dfeat["feat_ok"].sum(), 0)  # 單列不足以算特徵
        self.assertEqual(L.day_candidates(s, P, s.cal[0]), ([], []))

    def test_nan_inf_zero_volume_fail_closed(self):
        fr = small(); d = fr["daily"].copy()
        d.loc[0, "close"] = np.nan; d.loc[1, "high"] = np.inf; d.loc[2, "low"] = -np.inf
        d["volume"] = d["volume"].astype(float); d.loc[5, "volume"] = np.nan; d.loc[6, "volume"] = -1.0
        fr["daily"] = d
        s = L.Store(fr, P)
        self.assertEqual(s.quarantine["daily_BAD_PRICE"], 3)
        self.assertEqual(s.quarantine["daily_BAD_VOLUME_OR_TURNOVER"], 2)
        # 零成交量：視窗內任一日 volume=0 → 該日起 26 日內特徵 fail-closed
        fr = small(); d = fr["daily"].copy()
        sym = d["symbol"].iloc[0]; idx = d.index[(d.symbol == sym)][40]
        d.loc[idx, "volume"] = 0.0; fr["daily"] = d
        s = L.Store(fr, P)
        f = s.dfeat.xs(sym, level="symbol")
        dt = pd.Timestamp(d.loc[idx, "date"])
        win = f.loc[(f.index >= dt) & (f.index <= dt + pd.Timedelta(days=30))]
        self.assertFalse(win.loc[win.index <= dt + pd.Timedelta(days=20), "feat_ok"].any())

    def test_duplicate_unordered_and_conflicts(self):
        fr = small(); d = fr["daily"]
        same = d.iloc[[3]].copy(); conf = d.iloc[[7]].copy(); conf["close"] = conf["close"] * 1.01; conf["high"] = conf["high"] * 1.02
        fr["daily"] = pd.concat([d, same, conf]).sample(frac=1, random_state=1)
        s = L.Store(fr, P)
        self.assertEqual(s.quarantine["daily_DUP_CONFLICT_KEYS"], 1)
        self.assertFalse(s.daily.duplicated(["symbol", "date"]).any())
        self.assertTrue(s.daily.groupby("symbol")["date"].apply(lambda x: x.is_monotonic_increasing).all())
        # 逐筆：同 trade_id 衝突整鍵隔離；相同重複去重
        t = fr["trades"]; a = t.iloc[[0]].copy(); b = t.iloc[[1]].copy(); b["trade_id"] = t.iloc[0]["trade_id"]; b["symbol"] = t.iloc[0]["symbol"]; b["price"] = b["price"] + 1
        fr2 = small(); fr2["trades"] = pd.concat([fr2["trades"], fr2["trades"].iloc[[0]], b])
        s2 = L.Store(fr2, P)
        self.assertEqual(s2.quarantine["trades_DUP_CONFLICT_KEYS"], 1)

    def test_timezone_aware_converted_and_naive_utc_rejected(self):
        s = pd.Series(["2026-03-10T01:00:00Z", "2026-03-10 09:00:00+08:00"])
        t = L._ts(s)
        self.assertEqual(list(t), [pd.Timestamp("2026-03-10 09:00:00")] * 2)
        fr = small()
        tz = fr["trades"].copy(); tz["timestamp"] = pd.to_datetime(tz["timestamp"]) - pd.Timedelta(hours=8)  # 把台北時間誤當 UTC 存成 naive
        fr["trades"] = tz
        with self.assertRaises(L.DataInvalid):
            L.Store(fr, P)

    def test_input_frames_not_modified(self):
        fr = small(); before = deep_copy(fr)
        s = L.Store(fr, P); R = L.Runner(s, P); sp = L.split_dates(s.cal, P)
        R.events(P, sp["train"][:5])
        for k in L.REQUIRED:
            pd.testing.assert_frame_equal(fr[k], before[k])

    def test_bad_types_fail_closed(self):
        fr = small()
        for k in ("daily", "trades", "quotes", "auction_snapshots", "opening_status", "universe"):
            bad = dict(fr); bad[k] = [1, 2, 3]
            with self.assertRaises(L.ProbeError):
                L.Store(bad, P)
            miss = dict(fr); miss[k] = fr[k].iloc[:, :2]
            with self.assertRaises(L.DataMissing):
                L.Store(miss, P)
        with self.assertRaises(L.ProbeError):
            L.Params(pool_method="x")
        with self.assertRaises(L.ProbeError):
            L.Params(gap_lo=0.05, gap_hi=0.02)
        with self.assertRaises(L.ProbeError):
            L.Params(slip=float("nan"))


class DailyFeatureTests(unittest.TestCase):
    def _daily(self, closes, vols, sym="X"):
        n = len(closes)
        dts = pd.bdate_range("2026-01-05", periods=n)
        return pd.DataFrame({"symbol": sym, "date": dts, "open": closes, "high": np.array(closes) * 1.01, "low": np.array(closes) * 0.99,
                             "close": closes, "volume": vols, "turnover_value": np.array(closes) * np.array(vols),
                             "upper_limit_price": np.array(closes) * 1.1}), {d: i for i, d in enumerate(dts)}

    def test_slow_rise_small_volume_ma_rising(self):
        c = list(np.linspace(100, 100, 21)) + [100.5, 101.0, 101.8, 102.5, 103.3, 104.0]
        v = [1000.0] * 21 + [1100, 1200, 1250, 1300, 1400, 1500]
        d, ci = self._daily(c, v)
        f = L.daily_features(d, ci, P).iloc[-1]
        self.assertTrue(f["feat_ok"])
        self.assertGreater(f["slope5"], 0); self.assertGreaterEqual(f["pos_days"], 3)
        self.assertTrue(f["ma5_up"] and f["ma10_up"] and f["ma20_up"])
        self.assertTrue(1.0 <= f["ratio5"] <= 2.0); self.assertLess(f["relvol"], 3.0)

    def test_zero_nan_inf_volume_and_gap_dates_fail_closed(self):
        c = list(np.linspace(100, 110, 30)); v = [1000.0] * 30
        d, ci = self._daily(c, v)
        self.assertTrue(L.daily_features(d, ci, P).iloc[-1]["feat_ok"])
        for bad in (0.0, np.nan, np.inf):
            v2 = list(v); v2[-3] = bad
            d2, ci2 = self._daily(c, v2)
            self.assertFalse(L.daily_features(d2, ci2, P).iloc[-1]["feat_ok"], bad)
        d3 = d.drop(d.index[10]); self.assertFalse(L.daily_features(d3, ci, P).iloc[-1]["feat_ok"])  # 缺交易日→不連續

    def test_limit_up_close_and_prev_type(self):
        c = list(np.linspace(100, 100, 29)) + [110.0]; v = [1000.0] * 29 + [1200.0]
        d, ci = self._daily(c, v); d.loc[d.index[-1], "upper_limit_price"] = 110.0
        f = L.daily_features(d, ci, P).iloc[-1].to_dict()
        self.assertTrue(f["limit_close"]); self.assertEqual(L.prev_type(f, P), "limit_up_low_volume")
        v2 = [1000.0] * 29 + [9000.0]; d2, ci2 = self._daily(c, v2); d2.loc[d2.index[-1], "upper_limit_price"] = 110.0
        f2 = L.daily_features(d2, ci2, P).iloc[-1].to_dict()
        self.assertEqual(L.prev_type(f2, P), "limit_up_explosive")
        self.assertEqual(L.prev_type({"limit_close": False, "relvol": 1}, P), "normal_up")


class AuctionOpeningActivityTests(unittest.TestCase):
    def _auc(self, start=8 * 3600 + 1800, end=9 * 3600, price=102.0, drift_to=None, vol=1000.0, bidq=300, askq=100, skip=None):
        ts = np.arange(start, end, 5.0)
        if skip is not None:
            ts = ts[(ts < skip[0]) | (ts >= skip[1])]
        p = np.full(len(ts), price)
        if drift_to is not None:
            p[ts >= S(8, 57)] = drift_to
        d = {"sod": ts, "indicative_price": p, "indicative_volume": np.full(len(ts), vol)}
        for lv in L.LV:
            d[f"bid_price_{lv}"] = p * 0.999; d[f"ask_price_{lv}"] = p * 1.001
            d[f"bid_qty_{lv}"] = np.full(len(ts), float(bidq)); d[f"ask_qty_{lv}"] = np.full(len(ts), float(askq))
        return pd.DataFrame(d)

    def test_855_features_and_book_imbalance(self):
        f = L.auction_features(self._auc(), 100.0, [800.0] * 12, P)
        self.assertTrue(f["ok"])
        self.assertAlmostEqual(f["gap855"], 0.02); self.assertAlmostEqual(f["imb855"], (300 - 100) / (300 + 100))
        self.assertAlmostEqual(f["volratio855"], 1000 / 800)

    def test_855_missing_or_stale_snapshot(self):
        self.assertFalse(L.auction_features(None, 100.0, [], P)["ok"])
        f = L.auction_features(self._auc(skip=(S(8, 54), S(9, 0))), 100.0, [], P)
        self.assertFalse(f["ok"]); self.assertIn("AUCTION_855_MISSING_OR_STALE", f["reasons"])
        f2 = L.auction_features(self._auc(start=S(8, 56)), 100.0, [], P)   # 8:55 前沒有任何快照
        self.assertIn("AUCTION_855_MISSING_OR_STALE", f2["reasons"])

    def test_snapshot_after_855_is_never_used_for_855(self):
        a = self._auc(); a.loc[a["sod"] > S(8, 55), "indicative_price"] = 150.0
        f = L.auction_features(a, 100.0, [], P)
        self.assertAlmostEqual(f["gap855"], 0.02)          # 8:55 之後的價格不得影響 8:55 特徵
        self.assertGreater(f["max_abs_drift"], 0.4)        # 但會被後續穩定度捕捉

    def test_indicative_price_changes_drastically_flags_instability(self):
        f = L.auction_features(self._auc(drift_to=110.0), 100.0, [800.0] * 12, P)
        self.assertGreater(f["max_abs_drift"], P.drift_max)
        row = pd.DataFrame([{"open_status": "OPEN", "auc_ok": True, "gap855": f["gap855"], "imb855": f["imb855"], "max_abs_drift": f["max_abs_drift"]}])
        e_ok = row["auc_ok"] & (row["gap855"] >= P.g855_min) & (row["imb855"] >= 0) & (row["max_abs_drift"] <= P.drift_max)
        self.assertFalse(bool(e_ok.iloc[0]))

    def test_heavy_cancel_modify_between_859_and_900(self):
        small_ = [(S(8, 58, k), "add", f"s{k}", 100.0) for k in range(5)]
        rows = small_ + [(S(8, 59, 10), "add", "big", 1000.0), (S(8, 59, 13), "cancel", "big", 1000.0), (S(8, 59, 50), "modify", "s1", 100.0)]
        o = pd.DataFrame({"sod": [r_[0] for r_ in rows], "action": [r_[1] for r_ in rows], "order_id": [r_[2] for r_ in rows],
                          "side": ["bid"] * len(rows), "quantity": [r_[3] for r_ in rows]})
        r = L.order_features(o, P, S(8, 55), S_900)
        self.assertAlmostEqual(r["cancel_ratio"], 1100 / 1500); self.assertTrue(r["spoofing_warning"])
        o2 = o[~o["order_id"].eq("big") | o["action"].eq("add")]
        self.assertFalse(L.order_features(o2, P, S(8, 55), S_900)["spoofing_warning"])   # 大單沒被撤 → 無旗標
        n = L.order_features(None, P, S(8, 55), S_900)
        self.assertIsNone(n["cancel_ratio"]); self.assertIsNone(n["spoofing_warning"]); self.assertFalse(n["has_order_data"])

    def test_delayed_open_not_filled_with_900_price(self):
        fr = small(); op = fr["opening_status"].copy()
        d0 = pd.Timestamp(op["date"].iloc[40])
        m = pd.to_datetime(op["date"]) == d0
        op.loc[m, "delayed_open_flag"] = True; op.loc[m, "actual_open_time"] = "09:20:00"
        fr["opening_status"] = op
        s = L.Store(fr, P); pool, uni = L.day_candidates(s, P, d0)
        self.assertTrue(pool)
        self.assertTrue(all(r["open_status"] == "DELAYED" for r in pool))
        self.assertTrue(all("gap" not in r and "open_price" not in r for r in pool))   # 不得填 9:00 假開盤價
        self.assertEqual(uni, [])
        g = L.select_groups(pd.DataFrame(pool), P)
        self.assertTrue(all(len(x) == 0 for x in g.values()))                          # 排除組
        # 缺價/晚於 9:00:59 但未標暫緩 → fail-closed 視為暫緩
        q = {}
        o2 = pd.DataFrame({"symbol": ["A", "B"], "date": [D0, D0], "actual_open_time": ["09:00:00", "09:03:00"], "delayed_open_flag": [0, 0],
                           "delay_reason": ["", ""], "opening_price": [np.nan, 100.0], "opening_volume": [1.0, 1.0]})
        c = L.clean_opening(o2, q)
        self.assertTrue(c["delayed"].all()); self.assertEqual(q["opening_TREATED_AS_DELAYED_invalid_or_late"], 2)

    def test_no_trades_before_904_means_no_activity_features(self):
        t = tr([S(9, 6), S(9, 7)], [100, 101])
        r = L.activity_features(t, None, None, S_900, 100.0, [1e6] * 12, [100.0] * 12, P)
        self.assertFalse(r["ok"]); self.assertIn("NO_OPENING_TRADES", r["reasons"])
        self.assertTrue(np.isnan(r["executed_notional_5m"]))
        r2 = L.activity_features(None, None, None, S_900, 100.0, [], [], P)
        self.assertIn("NO_OPENING_TRADES", r2["reasons"])

    def test_auction_trade_not_classified_and_unknown_kept(self):
        t = tr([S_900, S_900 + 3, S_900 + 6, S_900 + 9], [100.0, 100.6, 99.4, 100.0])
        q = qt([(S_900 + 1, 99.9, 50, 100.1, 50), (S_900 + 4, 100.0, 50, 100.2, 50)])
        side = L.classify_trades(t, q, S_900, 100.0, P)
        self.assertEqual(side[0], 0)                  # 集合競價成交：無法分類主動方
        self.assertEqual(side[1], 1)                  # 價 100.6 > 中價 100.0（報價 9:00:01）
        self.assertEqual(side[2], -1)                 # 99.4 < 中價 100.1
        self.assertEqual(side[3], -1)                 # 價==中價，tick test：上一筆較高→下跌→賣
        side2 = L.classify_trades(t, None, S_900, 100.0, P)
        self.assertTrue((side2 == 0).all())           # 沒有報價 → 全部 unknown，不強制歸類
        # 成交與報價同時戳：報價需『嚴格早於』成交
        side3 = L.classify_trades(tr([S_900 + 10], [101.0]), qt([(S_900 + 10, 99.0, 1, 100.0, 1)]), np.nan, np.nan, P)
        self.assertEqual(side3[0], 0)

    def test_activity_features_values_and_unknown_share(self):
        ts = [S_900, S_900 + 20, S_900 + 40, S_900 + 60]
        t = tr(ts, [100.0, 100.5, 100.6, 99.5], [1000, 1000, 1000, 1000])
        q = qt([(S_900 - 5, 99.9, 100, 100.1, 100), (S_900 + 10, 100.0, 300, 100.2, 100), (S_900 + 100, 100.0, 300, 100.2, 100)])
        r = L.activity_features(t, q, None, S_900, 100.0, [1e5] * 12, [100.0] * 12, P)
        self.assertAlmostEqual(r["executed_notional_5m"], 100000 + 100500 + 100600 + 99500)
        self.assertAlmostEqual(r["relative_opening_notional"], r["executed_notional_5m"] / 1e5)
        self.assertGreater(r["unknown_share"], 0)      # 第一筆為集合競價 unknown
        self.assertGreater(r["aggressor_buy_ratio"], 0.4)
        self.assertGreater(r["book_imbalance_5m"], 0)
        self.assertEqual(r["large_bid_percentile"], 1.0)
        self.assertIsNone(r["cancellation_ratio"])    # 沒有 order-level 資料不推測

    def test_historical_baselines_need_enough_history(self):
        t = tr([S_900, S_900 + 20], [100.0, 100.5]); q = qt([(S_900 - 5, 99.9, 100, 100.1, 100)])
        r = L.activity_features(t, q, None, S_900, 100.0, [1e5] * 3, [100.0] * 3, P)   # <10 日歷史
        self.assertTrue(np.isnan(r["relative_opening_notional"])); self.assertFalse(r["ok"])


class FillAndLabelTests(unittest.TestCase):
    UP = 110.0

    def _base(self):
        pre = ([S_900 + 10 * k for k in range(30)], [102.0] * 30)
        return pre

    def _sim(self, post_s, post_p, post_q=None, quotes=None, up=None, date=D0, ref=102.0):
        s, p = self._base()
        t = tr(s + post_s, p + post_p, [100000.0] * len(s) + (post_q or [100000.0] * len(post_s)))
        return L.simulate_day(t, quotes, self.UP if up is None else up, date, ref, P)

    def test_m1_m2_entries_and_labels(self):
        r = self._sim([S_905 + 1, S_905 + 30, S_905 + 90, S_905 + 700, S_905 + 2000, S_1330 - 100],
                      [102.0, 103.0, 106.0, 110.0, 108.0, 107.0],
                      post_q=[100000.0] * 6, quotes=qt([(S_905 - 10, 101.9, 1000, 102.1, 1000), (S_905 + 600, 109.9, 1000, 110.0, 1000)]))
        m1, m2 = r["M1"], r["M2"]
        self.assertEqual(m1["status"], "FILLED"); self.assertEqual(m2["status"], "FILLED")
        self.assertAlmostEqual(m1["entry_price"], 102.0 * 1.002)
        vw = (102.0 + 103.0) / 2
        self.assertAlmostEqual(m2["entry_price"], vw * 1.002)
        self.assertTrue(m1["hit"] and m2["hit"] and r["raw_limit_up_hit"])
        self.assertAlmostEqual(m1["time_to_limit_up"], 699.0)            # 自 9:05:01 進場起
        self.assertAlmostEqual(m2["time_to_limit_up"], (S_905 + 700) - S_906)
        self.assertAlmostEqual(m1["mfe"], 110.0 / m1["entry_price"] - 1)
        self.assertAlmostEqual(m1["mae"], 103.0 / m1["entry_price"] - 1)   # 進場後最低價（進場筆本身不算）
        self.assertAlmostEqual(m1["close_ret"], 107.0 / m1["entry_price"] - 1)
        c = L.cost_for(D0)
        self.assertAlmostEqual(m1["net_close_ret"], 107.0 * (1 - P.slip) / m1["entry_price"] - 1 - 2 * c["fee_per_side"] - c["daytrade_tax"])
        self.assertAlmostEqual(m1["ret10m"], 106.0 / m1["entry_price"] - 1)     # 進場後 10 分內最後一筆
        self.assertLess(m1["intraday_mdd"], 0)
        self.assertTrue(m1["stop_touched"] is False or m1["stop_touched"] is np.False_ or not m1["stop_touched"])

    def test_locked_limit_up_no_ask_is_unfilled_never_success(self):
        s, p = self._base()
        t = tr(s + [S_905 + 1, S_905 + 5], p + [110.0, 110.0])
        lock_q = qt([(S_905 - 5, 110.0, 5000, 0.0, 0.0)])
        t2 = tr(s[:-1] + [S_905 - 1, S_905 + 1, S_905 + 5], p[:-1] + [110.0, 110.0, 110.0])
        r = L.simulate_day(t2, lock_q, 110.0, D0, 110.0, P)
        for m in L.MODELS:
            self.assertEqual(r[m]["status"], "UNFILLED"); self.assertEqual(r[m]["reason"], "LOCKED_NO_ASK")
            self.assertNotIn("hit", r[m])
        self.assertTrue(r["raw_limit_up_hit"])                     # raw 命中但 executable 不得成立
        # 鎖漲停但無報價資料 → 無法證明可買，同樣 UNFILLED
        r2 = L.simulate_day(t2, None, 110.0, D0, 110.0, P)
        self.assertEqual(r2["M1"]["reason"], "LOCKED_UNKNOWN_BOOK")
        # 漲停但有賣單 → 可成交
        ok_q = qt([(S_905 - 5, 109.9, 5000, 110.0, 800)])
        r3 = L.simulate_day(t2, ok_q, 110.0, D0, 110.0, P)
        self.assertEqual(r3["M1"]["status"], "FILLED")

    def test_limit_up_after_signal_executable_only_if_filled_before(self):
        # 9:05 前未漲停；9:05:20 才第一次漲停：已成交者 executable_hit=True
        r = self._sim([S_905 + 1, S_905 + 20], [102.0, 110.0], quotes=qt([(S_905 - 5, 101.9, 1000, 102.1, 1000), (S_905 + 10, 109.9, 1000, 110.0, 1000)]))
        self.assertTrue(r["M1"]["hit"])
        # 進場價本身就是漲停價且無賣單 → 未成交
        r2 = self._sim([S_905 + 1, S_905 + 20], [110.0, 110.0], quotes=qt([(S_905 - 5, 101.9, 1000, 102.1, 1000), (S_905 + 0.5, 110.0, 9000, 0.0, 0.0)]))
        self.assertEqual(r2["M1"]["status"], "UNFILLED"); self.assertIn(r2["M1"]["reason"], ("LOCKED_NO_ASK", "SLIP_EXCEEDED"))
        s_, p_ = self._base(); p_ = [109.5] * len(p_)          # 接近漲停但未鎖；9:05 後第一筆即漲停價且無賣單
        t3 = tr(s_ + [S_905 + 1, S_905 + 20], p_ + [110.0, 110.0], [100000.0] * (len(s_) + 2))
        r3 = L.simulate_day(t3, qt([(S_905 - 5, 109.4, 1000, 109.5, 1000), (S_905 + 0.5, 110.0, 9000, 0.0, 0.0)]), 110.0, D0, 109.5, P)
        self.assertEqual(r3["M1"]["status"], "UNFILLED"); self.assertEqual(r3["M1"]["reason"], "LOCKED_NO_ASK")

    def test_no_tradable_price_after_905(self):
        r = self._sim([], [], quotes=None)
        self.assertEqual(r["M1"]["reason"], "NO_TRADE_AFTER_905"); self.assertEqual(r["M2"]["reason"], "NO_TRADE_IN_WINDOW")
        self.assertFalse(r["raw_limit_up_hit"])
        r2 = self._sim([S_906 + 100, S_906 + 200], [103.0, 103.5])      # 9:05:59 窗內沒有成交，只有之後
        self.assertEqual(r2["M1"]["status"], "FILLED"); self.assertEqual(r2["M2"]["reason"], "NO_TRADE_IN_WINDOW")
        e = L.simulate_day(None, None, 110.0, D0, 102.0, P)
        self.assertEqual(e["M1"]["reason"], "NO_TRADES_DATA")

    def test_slip_and_capacity_and_cost_undefined(self):
        r = self._sim([S_905 + 1, S_905 + 2], [109.0, 109.5], quotes=qt([(S_905 - 5, 101.9, 1000, 102.1, 1000), (S_905, 108.9, 1000, 109.0, 1000)]))
        self.assertEqual(r["M1"]["reason"], "SLIP_EXCEEDED"); self.assertEqual(r["M2"]["reason"], "SLIP_EXCEEDED")
        r = self._sim([S_905 + 1, S_905 + 30], [102.0, 103.0], post_q=[100.0, 100.0], quotes=qt([(S_905 - 5, 101.9, 1000, 102.1, 1000)]))
        self.assertEqual(r["M1"]["reason"], "CAPACITY")
        r = self._sim([S_905 + 1, S_905 + 30], [102.0, 103.0], date=pd.Timestamp("2028-01-03"))
        self.assertEqual(r["M1"]["reason"], "COST_UNDEFINED")
        r = self._sim([S_905 + 1, S_905 + 30], [102.0, 103.0], up=np.nan)
        self.assertEqual(r["M1"]["reason"], "NO_UPPER_LIMIT_PRICE")

    def test_cost_schedule_boundaries_and_dated(self):
        self.assertEqual(L.cost_for("2017-04-27")["daytrade_tax"], 0.003)
        self.assertEqual(L.cost_for("2017-04-28")["daytrade_tax"], 0.0015)
        self.assertEqual(L.cost_for("2027-12-31")["daytrade_tax"], 0.0015)
        self.assertIsNone(L.cost_for("2028-01-03")); self.assertIsNone(L.cost_for("2010-01-04"))
        for c in L.COST_SCHEDULE:
            self.assertTrue(c["start"] and c["end"] and c["status"])

    def test_filled_without_post_entry_trades_is_label_invalid_not_success(self):
        s, p = self._base()
        t = tr(s + [S_905 + 1], p + [102.0])
        r = L.simulate_day(t, qt([(S_905 - 5, 101.9, 1000, 102.1, 1000)]), 110.0, D0, 102.0, P)
        self.assertEqual(r["M1"]["status"], "FILLED_LABEL_INVALID")

    def test_signal_uses_only_data_before_905(self):
        fr = small(); s = L.Store(fr, P); T = s.cal[40]
        pool, _ = L.day_candidates(s, P, T)
        fr2 = deep_copy(fr)
        for k in ("trades", "quotes"):
            ts = L._sod(L._ts(fr2[k]["timestamp"])); m = ts >= S_905
            for c in (["price", "quantity"] if k == "trades" else [f"bid_qty_{i}" for i in L.LV]):
                fr2[k].loc[m, c] = fr2[k].loc[m, c] * 7
        s2 = L.Store(fr2, P); pool2, _ = L.day_candidates(s2, P, T)
        self.assertEqual(len(pool), len(pool2))
        for a, b in zip(pool, pool2):
            for k, v in a.items():
                w = b[k]
                if isinstance(v, float) and np.isnan(v):
                    self.assertTrue(isinstance(w, float) and np.isnan(w), k)
                else:
                    self.assertEqual(v, w, k)


def S(h, m=0, s=0):
    return h * 3600 + m * 60 + s


S_900, S_905, S_906, S_1330 = L.S_900, L.S_905, L.S_906, L.S_1330


class SelectionTests(unittest.TestCase):
    def _row(self, sym, **kw):
        base = dict(date=D0, symbol=sym, stratum="normal", industry="I", prev_close=100.0, turnover=1e8, ret1=0.03, relvol=1.0, ratio5=1.2,
                    slope5=0.01, pos_days=4, max_early=0.02, cum5=0.05, ma5_up=True, ma10_up=True, ma20_up=True, ma_stack=True, limit_close=False,
                    prev_type="normal_up", regime="broad_up", open_status="OPEN", open_price=102.5, open_sec=S_900, gap=0.025,
                    gap855=0.02, imb855=0.3, max_abs_drift=0.001, auc_ok=True, relative_opening_notional=2.0, aggressor_buy_ratio=0.7,
                    book_imbalance_5m=0.2, large_bid_percentile=0.9, act_ok=True)
        base.update(kw); return base

    def test_nested_groups_and_pick_limit(self):
        rows = [self._row(f"S{k}", turnover=1e8 + k) for k in range(6)]
        g = L.select_groups(pd.DataFrame(rows), P)
        self.assertEqual(len(g["B"]), 6)
        for n in "CDEF":
            self.assertEqual(len(g[n]), P.pick_n)
        self.assertTrue(set(g["F"]["symbol"]) <= set(g["E"]["symbol"].tolist() + [r["symbol"] for r in rows]))

    def test_fewer_than_three_candidates(self):
        rows = [self._row("A"), self._row("B", gap=0.10), self._row("C", gap=0.01)]
        g = L.select_groups(pd.DataFrame(rows), P)
        self.assertEqual(list(g["C"]["symbol"]), ["A"]); self.assertEqual(len(g["F"]), 1)
        self.assertEqual(len(L.select_groups(pd.DataFrame([self._row("A", open_status="DELAYED")]), P)["C"]), 0)

    def test_deterministic_ranking_with_ties(self):
        rows = [self._row(s) for s in ("S5", "S1", "S9", "S3", "S7")]   # 全部分數相同
        a = L.select_groups(pd.DataFrame(rows), P); b = L.select_groups(pd.DataFrame(rows[::-1]), P)
        self.assertEqual(list(a["F"]["symbol"]), ["S1", "S3", "S5"]); self.assertEqual(list(a["F"]["symbol"]), list(b["F"]["symbol"]))
        self.assertEqual(list(a["F"]["pick_rank"]), [1, 2, 3])

    def test_multiple_stocks_same_day_and_condition_flags(self):
        rows = [self._row("A"), self._row("B", slope5=-0.01), self._row("C", cum5=0.30), self._row("D", ratio5=3.0), self._row("E", relvol=5.0),
                self._row("F", ma10_up=False), self._row("G", max_early=0.09), self._row("H", pos_days=2)]
        g = L.select_groups(pd.DataFrame(rows), P)
        self.assertEqual(list(g["D"]["symbol"]), ["A"])
        self.assertEqual(len(g["C"]), 3)

    def test_e_and_f_conditions(self):
        rows = [self._row("A"), self._row("B", gap855=0.0), self._row("C", imb855=-0.2), self._row("D", max_abs_drift=0.05),
                self._row("E", auc_ok=False), self._row("F", relative_opening_notional=0.5), self._row("G", aggressor_buy_ratio=0.3),
                self._row("H", book_imbalance_5m=-0.1), self._row("I", large_bid_percentile=0.1), self._row("J", act_ok=False)]
        g = L.select_groups(pd.DataFrame(rows), replace(P, pick_n=10))
        self.assertEqual(list(g["F"]["symbol"]), ["A"])
        self.assertEqual(set(g["E"]["symbol"]), {"A", "F", "G", "H", "I", "J"})

    def test_spoofing_is_risk_flag_not_buy_evidence(self):
        rows = [self._row("A", spoofing_warning=True), self._row("B", spoofing_warning=False)]
        g = L.select_groups(pd.DataFrame(rows), P)
        self.assertEqual(set(g["F"]["symbol"]), {"A", "B"})      # 旗標不影響入選，也不加分
        self.assertEqual(float(g["F"].loc[g["F"].symbol == "A", "score"].iloc[0]), float(g["F"].loc[g["F"].symbol == "B", "score"].iloc[0]))

    def test_disposition_and_altered_are_separate_strata(self):
        fr = small(); s = L.Store(fr, P)
        T = s.cal[45]
        pool, _ = L.day_candidates(s, P, T)
        sts = {r["stratum"] for r in pool}
        self.assertIn("normal", sts)
        self.assertEqual(s.stratum("S01", s.cal[44]), "disposition")
        for st in sts:
            self.assertIn(st, L.STRATA)

    def test_pool_is_ranked_by_preregistered_single_method(self):
        fr = small(); s = L.Store(fr, P); T = s.cal[45]
        p1, _ = L.day_candidates(s, P, T)
        p2, _ = L.day_candidates(s, replace(P, pool_method="relvol"), T)
        self.assertLessEqual(len(p1), P.pool_n)
        for r in p1:
            self.assertIn("rank_turnover", r); self.assertIn("rank_relvol", r)    # 兩種排名都保留
        a = [r["symbol"] for r in p1 if r["stratum"] == "normal"]; b = [r["symbol"] for r in p2 if r["stratum"] == "normal"]
        self.assertEqual(sorted(a, key=lambda x: next(r["rank_turnover"] for r in p1 if r["symbol"] == x)), a)

    def test_group_A_matches_day_gap_band_and_count(self):
        fr = small(n_sym=12, n_days=70, seed=9); s = L.Store(fr, P); R = L.Runner(s, P); sp = L.split_dates(s.cal, P)
        ev = R.events(P, sp["train"] + sp["validation"])
        a, c = ev[ev.group == "A"], ev[ev.group == "C"]
        self.assertLessEqual(len(a), len(c))
        self.assertTrue(a["gap"].between(P.gap_lo, P.gap_hi).all())
        for d, x in a.groupby("date"):
            self.assertLessEqual(len(x), (c["date"] == d).sum())
            self.assertFalse(set(x.symbol) & set(c[c.date == d].symbol))


class StatsAndVerdictTests(unittest.TestCase):
    def _ev(self, n_f=120, f_hit=0.4, d_hit=0.2, f_ret=0.01, d_ret=0.0, same_symbol=False, noise=0.003):
        rows = []
        dates = pd.bdate_range("2026-06-01", periods=60)
        rng = np.random.default_rng(1)
        for g, hr, rt, n in (("F", f_hit, f_ret, n_f), ("D", d_hit, d_ret, n_f), ("C", 0.15, -0.002, n_f), ("B", 0.1, -0.003, n_f)):
            for k in range(n):
                rows.append({"group": g, "date": dates[k % 60], "symbol": "ONE" if same_symbol else f"S{k % 17}", "industry": f"I{k % 4}",
                             "month": dates[k % 60].strftime("%Y-%m"), "regime": "broad_up" if k % 2 else "broad_down", "stratum": "normal",
                             "raw_hit": True, "prev_type": "normal_up", "posthoc_day_continuation": "continuation"})
                for m in L.MODELS:
                    hit = bool(rng.random() < hr)
                    rows[-1].update({f"{m}_status": "FILLED", f"{m}_reason": "", f"{m}_hit": hit, f"{m}_mfe": 0.05 if g == "F" else 0.03,
                                     f"{m}_mae": -0.01 if g == "F" else -0.02, f"{m}_net_close_ret": rt + rng.normal(0, noise),
                                     f"{m}_ret10m": 0.0, f"{m}_ret30m": 0.0, f"{m}_close_ret": rt, f"{m}_intraday_mdd": -0.01,
                                     f"{m}_stop_touched": False, f"{m}_time_to_limit_up": 100.0, f"{m}_entry_price": 100.0})
        return pd.DataFrame(rows)

    def test_all_criteria_pass_on_constructed_good_case(self):
        ev = self._ev(); c = L.criteria(ev, "M1", replace(P, boot_n=300))
        self.assertTrue(all(c["checks"].values()), c["checks"])

    def test_each_requirement_can_fail_independently(self):
        pp = replace(P, boot_n=300)
        self.assertFalse(L.criteria(self._ev(n_f=60), "M1", pp)["checks"]["filled_signals>=100"])
        self.assertFalse(L.criteria(self._ev(f_hit=0.22), "M1", pp)["checks"]["hit_lift_vs_D>=10pp"])
        self.assertFalse(L.criteria(self._ev(f_ret=-0.01), "M1", pp)["checks"]["net_close_ret_mean>0"])
        self.assertFalse(L.criteria(self._ev(f_ret=0.0005, noise=0.05), "M1", pp)["checks"]["ci95_net_ret_excludes_zero_positive"])
        bad = self._ev(); bad.loc[bad.group == "F", "M1_mae"] = -0.05
        self.assertFalse(L.criteria(bad, "M1", pp)["checks"]["mae_not_worse_vs_D"])
        bad = self._ev(); bad.loc[bad.group == "F", "M1_mfe"] = 0.01
        self.assertFalse(L.criteria(bad, "M1", pp)["checks"]["mfe_improves_vs_D"])
        self.assertFalse(L.criteria(self._ev(same_symbol=True), "M1", pp)["checks"]["not_dominated_symbol_industry_month_regime"])

    def test_hits_floor_20(self):
        ev = self._ev(f_hit=0.05); c = L.criteria(ev, "M1", replace(P, boot_n=200))
        self.assertFalse(c["checks"]["executable_limit_up_hits>=20"])

    def test_unfilled_excluded_from_returns_and_hits(self):
        ev = self._ev(); ev.loc[ev.index[:30], "M1_status"] = "UNFILLED"
        ev.loc[ev.index[:30], "M1_reason"] = "LOCKED_NO_ASK"
        ev.loc[ev.index[:30], ["M1_hit", "M1_net_close_ret"]] = [True, 0.5]       # 即使殘留數字也不得被算入
        m = L.group_metrics(ev[ev.group == "F"], "M1")
        self.assertEqual(m["unfilled"] + m["filled"] + m["label_invalid"], m["signals"])
        self.assertLess(m["mean_net_close_ret"], 0.1)
        self.assertEqual(m["unfilled_reasons"], {"LOCKED_NO_ASK": 30})

    def test_bootstrap_deterministic(self):
        ev = self._ev(); a = L.criteria(ev, "M1", replace(P, boot_n=300))["ci95_net_close_ret"]
        b = L.criteria(ev, "M1", replace(P, boot_n=300))["ci95_net_close_ret"]
        self.assertEqual(a, b)

    def test_stratification_reports_prev_type_and_posthoc_split(self):
        s = L.stratification(self._ev(), "M1")
        for k in ("prev_type", "posthoc_day_continuation", "stratum", "month", "industry", "symbol", "regime"):
            self.assertIn(k, s)
        self.assertIn("normal_up", s["prev_type"]["F"])


class PipelineTests(unittest.TestCase):
    def test_synthetic_never_PASS_even_if_criteria_forced(self):
        fr = small(n_sym=8, n_days=80)
        orig_c, orig_l = L.criteria, L.lift_stat
        L.lift_stat = lambda ev, min_f=30: 0.0
        def fake(ev, m, P_):
            gm = {g: {"filled": 500} for g in "ABCDEF"}
            return {"checks": {"x": True}, "group_metrics": gm, "ci95_net_close_ret": (0.1, 0.2), "ci95_hit_lift_vs_D": (0.1, 0.2), "dominance": {}}
        L.criteria = fake
        try:
            with tempfile.TemporaryDirectory() as d:
                rep, ev = L.run_probe(fr, P, out_dir=d, data_source="SYNTHETIC")
            self.assertNotEqual(rep["verdict"], "PASS")
            self.assertTrue(any("非 REAL" in r for r in rep["reasons"]))
            fr2 = small(n_sym=8, n_days=80)
            with tempfile.TemporaryDirectory() as d:
                rep2, _ = L.run_probe(fr2, P, out_dir=d, data_source="REAL")
            self.assertEqual(rep2["verdict"], "PASS")   # 只有來源為 REAL 且全部判準成立才可能 PASS（此處判準為測試替身）
        finally:
            L.criteria, L.lift_stat = orig_c, orig_l

    def test_final_holdout_runs_once_and_lock(self):
        fr = small(n_sym=8, n_days=80)
        orig = L.lift_stat
        L.lift_stat = lambda ev, min_f=30: 0.0
        try:
            with tempfile.TemporaryDirectory() as d:
                rep, ev = L.run_probe(fr, P, out_dir=d, data_source="SYNTHETIC")
                self.assertTrue(os.path.exists(os.path.join(d, "final_run.lock")))
                self.assertIn("final", rep)
                self.assertTrue(rep["final"]["models"]["M1"]["checks"]["point_in_time_future_tamper_ok"])
                with self.assertRaises(L.ProbeError):
                    L.run_probe(fr, P, out_dir=d, data_source="SYNTHETIC")
        finally:
            L.lift_stat = orig

    def test_tiny_data_is_INCONCLUSIVE_without_touching_final(self):
        fr = small(n_sym=8, n_days=70)
        with tempfile.TemporaryDirectory() as d:
            rep, _ = L.run_probe(fr, P, out_dir=d, data_source="REAL")
            self.assertEqual(rep["verdict"], "INCONCLUSIVE")
            self.assertFalse(os.path.exists(os.path.join(d, "final_run.lock")))
        one = deep_copy(fr); one["daily"] = one["daily"].iloc[:30]
        rep, _ = L.run_probe(one, P, data_source="REAL")
        self.assertEqual(rep["verdict"], "INCONCLUSIVE")

    def test_flag_without_flag_date_blocks_pass(self):
        fr = small(n_sym=8, n_days=70); fr["universe"] = fr["universe"].drop(columns=["flag_date"])
        rep, _ = L.run_probe(fr, P, data_source="REAL")
        self.assertTrue(any("flag_date" in r for r in rep["reasons"])); self.assertNotEqual(rep["verdict"], "PASS")

    def test_missing_source_is_BLOCKED(self):
        fr = small(); fr.pop("quotes")
        rep, ev = L.run_probe(fr, P, data_source="REAL")
        self.assertEqual(rep["verdict"], "BLOCKED"); self.assertEqual(len(ev), 0)

    def test_future_tampering_does_not_change_signals(self):
        fr = small(n_sym=8, n_days=70); s = L.Store(fr, P)
        self.assertTrue(L.pit_check(fr, P, s.cal[45]))
        orig = L.auction_features
        def leaky(auc, cp, hv, P_):
            r = orig(auc, cp, hv, P_)
            r["gap855"] = r["gap855"] + (1e-3 if auc is not None and len(auc) else 0)   # 偷看某種不一致的狀態
            return r
        # 偷看未來的實作：把 9:05 後成交量混入特徵
        orig_act = L.activity_features
        def leaky_act(tr_, *a, **k):
            r = orig_act(tr_, *a, **k)
            r["relative_opening_notional"] = float(r["relative_opening_notional"]) if False else r["relative_opening_notional"]
            return r
        L.day_candidates, orig_dc = (lambda s_, P_, T: _leaky_dc(s_, P_, T, orig_day)), L.day_candidates
        orig_day = orig_dc
        try:
            self.assertFalse(L.pit_check(fr, P, s.cal[45]))
        finally:
            L.day_candidates = orig_dc

    def test_32_threads_identical(self):
        fr = small(n_sym=6, n_days=60); s = L.Store(fr, P)
        T = s.cal[40]; pool, _ = L.day_candidates(s, P, T)
        df = pd.DataFrame(pool)
        k = (df.symbol.iloc[0], T)
        t_, q_ = s.trades[k], s.quotes[k]
        up = float(s.daily_by[k[0]].loc[T, "upper_limit_price"])
        out, errs = [], []
        def work():
            try:
                for _ in range(3):
                    g = L.select_groups(df.copy(), P)
                    sim = L.simulate_day(t_, q_, up, T, 100.0, P)
                    side = L.classify_trades(t_[t_["sod"] < S_905], q_, S_900, 100.0, P)
                    out.append((json.dumps({n: list(x["symbol"]) for n, x in g.items()}), json.dumps(sim, sort_keys=True, default=str), side.tobytes()))
            except Exception as e:  # noqa
                errs.append(e)
        th = [threading.Thread(target=work) for _ in range(32)]
        [x.start() for x in th]; [x.join() for x in th]
        self.assertEqual(errs, []); self.assertEqual(len(out), 96); self.assertEqual(len(set(out)), 1)

    def test_events_deterministic_across_runs(self):
        fr = small(n_sym=8, n_days=60)
        a = L.Runner(L.Store(fr, P), P); b = L.Runner(L.Store(fr, P), P); sp = L.split_dates(a.s.cal, P)
        e1, e2 = a.events(P, sp["train"][:8]), b.events(P, sp["train"][:8])
        pd.testing.assert_frame_equal(e1.reset_index(drop=True), e2.reset_index(drop=True))


def _leaky_dc(s_, P_, T, orig):
    pool, uni = orig(s_, P_, T)
    for r in pool:   # 洩漏：用 T 日整日收盤（9:05 後才知道）改變特徵
        try:
            r["turnover"] = float(s_.daily_by[r["symbol"]].loc[T, "close"])
        except Exception:
            pass
    return pool, uni


class CliAndDataContractTests(unittest.TestCase):
    def test_blocked_exit_nonzero_and_not_success(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as o:
            rc = L.main(["run", "--data-dir", d, "--out", o])
            self.assertNotEqual(rc, 0); self.assertEqual(rc, 2)
            with open(os.path.join(o, "report.json")) as fh:
                rep = json.load(fh)
            self.assertEqual(rep["verdict"], "BLOCKED")
            self.assertTrue(len(rep["availability"]["missing_required"]) >= 6)
            ev = pd.read_csv(os.path.join(o, "events_detail.csv"))
            self.assertEqual(len(ev), 0); self.assertIn("M1_status", ev.columns)
            self.assertTrue(os.path.exists(os.path.join(o, "fills_and_unfilled_detail.csv")))

    def test_inventory_lists_each_gap(self):
        with tempfile.TemporaryDirectory() as d:
            pd.DataFrame({"symbol": ["A"], "date": ["2026-01-05"]}).to_csv(os.path.join(d, "daily.csv"), index=False)
            av = L.availability(d)
            self.assertTrue(av["items"]["daily"]["present"]); self.assertIn("close", av["items"]["daily"]["missing_columns"])
            self.assertFalse(av["items"]["trades"]["present"]); self.assertFalse(av["items"]["auction_snapshots"]["present"])
            self.assertEqual(len([x for x in av["missing_required"]]), 6)
            with self.assertRaises(L.DataMissing):
                L.load_dir(d)
        self.assertEqual(len(L.availability("/nonexistent_dir_xyz")["missing_required"]), 6)

    def test_missing_one_required_file_is_BLOCKED(self):
        fr = small(n_sym=5, n_days=40)
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as o:
            L.write_dir(fr, d, "REAL"); os.remove(os.path.join(d, "quotes.csv"))
            self.assertEqual(L.main(["run", "--data-dir", d, "--out", o]), 2)

    def test_synthetic_cli_banner_no_research_verdict(self):
        with tempfile.TemporaryDirectory() as o:
            r = subprocess.run([sys.executable, "-W", "error", os.path.join(HERE, "limitup_intraday_probe.py"), "synthetic", "--out", o,
                                "--n-sym", "6", "--n-days", "60"], capture_output=True, text=True, timeout=900)
            self.assertEqual(r.returncode, 0, r.stderr[-400:])
            with open(os.path.join(o, "report.json")) as fh:
                rep = json.load(fh)
            self.assertIn("SYNTHETIC_MECHANICS_ONLY_NOT_A_RESULT", rep["BANNER"]); self.assertNotIn("verdict", rep)
            self.assertNotEqual(rep["synthetic_pipeline_label_not_a_research_verdict"], "PASS")

    def test_roundtrip_csv_dir_loads_as_synthetic_source(self):
        fr = small(n_sym=5, n_days=40)
        with tempfile.TemporaryDirectory() as d:
            L.write_dir(fr, d, "SYNTHETIC")
            fr2, src = L.load_dir(d)
            self.assertEqual(src, "SYNTHETIC")
            s = L.Store(fr2, P); self.assertGreater(len(s.daily), 0)
            self.assertEqual(L.availability(d)["missing_required"], [])




# ───────────────────────── R39：final_run.lock 跨程序原子鎖 ─────────────────────────
import inspect  # noqa: E402

_LOCK_WORKER = r"""
import sys, os, json, time
sys.path.insert(0, sys.argv[1])
import limitup_intraday_probe as L
out, start = sys.argv[2], sys.argv[3]
while not os.path.exists(start):
    time.sleep(0.005)
try:
    lk = L.acquire_final_lock(out, L.Params())
    time.sleep(0.2)
    lk.finish("COMPLETED")
    print(json.dumps({"outcome": "ACQUIRED", "pid": os.getpid()}))
except L.FinalLockError:
    print(json.dumps({"outcome": "REFUSED", "pid": os.getpid()}))
"""

_PIPE_WORKER = r"""
import sys, os, json, time
sys.path.insert(0, sys.argv[1])
import limitup_intraday_probe as L
out, start = sys.argv[2], sys.argv[3]
rec = {"pit_called": False, "final_dates_called": False, "events_dates": [], "outcome": None}
L.lift_stat = lambda ev, min_f=30: 0.0
def _pit(*a, **k):
    rec["pit_called"] = True; time.sleep(3); return True
L.pit_check = _pit
_fd = L.final_dates
def _final_dates(*a, **k):
    rec["final_dates_called"] = True; return _fd(*a, **k)
L.final_dates = _final_dates
_ev = L.Runner.events
def _events(self, P, dates):
    rec["events_dates"].extend(str(d)[:10] for d in dates); return _ev(self, P, dates)
L.Runner.events = _events
fr = L.make_synthetic(6, 60, seed=5)
P = L.Params()
while not os.path.exists(start):
    time.sleep(0.005)
try:
    rep, ev = L.run_probe(fr, P, out_dir=out, data_source="SYNTHETIC")
    rec["outcome"] = "COMPLETED"
except L.FinalLockError:
    rec["outcome"] = "LOCKED"
cal = L.Store(fr, P).cal
rec["final_range"] = [str(d)[:10] for d in L.split_dates(cal, P)["final"]]
print(json.dumps(rec))
"""


def _run_workers(script, n, extra_args_fn, timeout=900):
    import time as _t
    with tempfile.TemporaryDirectory() as td:
        w = os.path.join(td, "worker.py")
        with open(w, "w", encoding="utf-8") as fh:
            fh.write(script)
        start = os.path.join(td, "GO")
        procs = [subprocess.Popen([sys.executable, "-W", "error", w, HERE] + extra_args_fn(td, start, i), stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) for i in range(n)]
        _t.sleep(1.0)
        with open(start, "w") as fh:
            fh.write("go")
        outs = []
        for pr in procs:
            o, e = pr.communicate(timeout=timeout)
            outs.append((pr.returncode, o, e))
        return outs


def _read_lock(out_dir):
    with open(os.path.join(out_dir, "final_run.lock"), "rb") as fh:
        return fh.read()


class FinalLockAtomicTests(unittest.TestCase):
    def test_source_uses_o_excl_not_check_then_act(self):
        src = inspect.getsource(L.acquire_final_lock)
        self.assertIn("O_EXCL", src); self.assertIn("O_CREAT", src)
        self.assertNotIn("os.path.exists", src)
        self.assertNotIn("os.remove", src); self.assertNotIn("os.unlink", src)
        rp = inspect.getsource(L.run_probe)
        self.assertNotIn("os.path.exists", rp)
        self.assertLess(rp.index("acquire_final_lock"), rp.index("final_dates("))
        self.assertLess(rp.index("acquire_final_lock"), rp.index("pit_check("))

    def test_16_processes_exactly_one_acquires(self):
        with tempfile.TemporaryDirectory() as out:
            outs = _run_workers(_LOCK_WORKER, 16, lambda td, start, i: [out, start])
            res = [json.loads(o.strip().splitlines()[-1]) for rc, o, e in outs if rc == 0]
            self.assertEqual(len(res), 16, [e[-300:] for rc, o, e in outs if rc != 0])
            self.assertEqual(sum(r["outcome"] == "ACQUIRED" for r in res), 1)
            self.assertEqual(sum(r["outcome"] == "REFUSED" for r in res), 15)
            info = json.loads(_read_lock(out))
            winner = [r["pid"] for r in res if r["outcome"] == "ACQUIRED"][0]
            self.assertEqual(info["pid"], winner); self.assertEqual(info["status"], "COMPLETED")

    def test_two_pipeline_processes_same_out_dir_loser_never_touches_final(self):
        with tempfile.TemporaryDirectory() as out:
            outs = _run_workers(_PIPE_WORKER, 2, lambda td, start, i: [out, start])
            for rc, o, e in outs:
                self.assertEqual(rc, 0, e[-500:])
            recs = [json.loads(o.strip().splitlines()[-1]) for rc, o, e in outs]
            won = [r for r in recs if r["outcome"] == "COMPLETED"]; lost = [r for r in recs if r["outcome"] == "LOCKED"]
            self.assertEqual((len(won), len(lost)), (1, 1))
            fin = set(lost[0]["final_range"])
            self.assertFalse(lost[0]["pit_called"]); self.assertFalse(lost[0]["final_dates_called"])
            self.assertFalse(set(lost[0]["events_dates"]) & fin)           # 敗者沒有對 final 日期算過任何事件
            self.assertTrue(won[0]["pit_called"] and won[0]["final_dates_called"])
            self.assertTrue(set(won[0]["events_dates"]) & fin)
            self.assertEqual(json.loads(_read_lock(out))["status"], "COMPLETED")

    def test_exception_after_lock_keeps_lock_and_blocks_rerun(self):
        fr = L.make_synthetic(6, 60, seed=5)
        calls = {"pit": 0, "final_dates": 0}
        o_lift, o_pit, o_fd = L.lift_stat, L.pit_check, L.final_dates
        def boom(*a, **k):
            calls["pit"] += 1; raise RuntimeError("injected failure after lock")
        def fd(*a, **k):
            calls["final_dates"] += 1; return o_fd(*a, **k)
        L.lift_stat = lambda ev, min_f=30: 0.0; L.pit_check = boom; L.final_dates = fd
        try:
            with tempfile.TemporaryDirectory() as out:
                with self.assertRaises(RuntimeError):
                    L.run_probe(fr, P, out_dir=out, data_source="SYNTHETIC")
                self.assertEqual(calls, {"pit": 1, "final_dates": 1})
                raw = _read_lock(out); info = json.loads(raw)
                self.assertEqual(info["status"], "FAILED_AFTER_LOCK"); self.assertEqual(info["error_type"], "RuntimeError")
                for k in ("pid", "head_sha", "params_sha256", "acquired_utc", "acquired_taipei", "finished_utc"):
                    self.assertIn(k, info)
                self.assertEqual(info["pid"], os.getpid())
                with self.assertRaises(L.FinalLockError):
                    L.run_probe(fr, P, out_dir=out, data_source="SYNTHETIC")
                self.assertEqual(calls, {"pit": 1, "final_dates": 1})     # 再跑沒有碰 final
                self.assertEqual(_read_lock(out), raw)                   # 鎖原封不動
        finally:
            L.lift_stat, L.pit_check, L.final_dates = o_lift, o_pit, o_fd

    def test_lock_content_fields_and_time_zones(self):
        with tempfile.TemporaryDirectory() as out:
            lk = L.acquire_final_lock(out, P)
            info = json.loads(_read_lock(out))      # 取得後、結束前：狀態為執行中
            self.assertEqual(info["status"], "ACQUIRED_RUNNING")
            self.assertTrue(info["acquired_utc"].endswith("+00:00")); self.assertTrue(info["acquired_taipei"].endswith("+08:00"))
            self.assertRegex(info["head_sha"], r"^([0-9a-f]{40}|UNKNOWN)$")
            self.assertEqual(len(info["params_sha256"]), 64)
            lk.finish("COMPLETED")
            self.assertEqual(json.loads(_read_lock(out))["status"], "COMPLETED")

    def test_no_out_dir_or_empty_refuses_without_creating_anything(self):
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as d:
            os.chdir(d)
            try:
                for bad in (None, "", 0, [], b""):
                    with self.assertRaises(L.FinalLockError):
                        L.acquire_final_lock(bad, P)
                self.assertEqual(os.listdir(d), [])
                fr = L.make_synthetic(6, 60, seed=5)
                o_lift = L.lift_stat; L.lift_stat = lambda ev, min_f=30: 0.0
                called = []
                o_fd = L.final_dates; L.final_dates = lambda *a, **k: called.append(1) or o_fd(*a, **k)
                try:
                    with self.assertRaises(L.FinalLockError):
                        L.run_probe(fr, P, out_dir=None, data_source="SYNTHETIC")
                    self.assertEqual(called, [])
                finally:
                    L.lift_stat, L.final_dates = o_lift, o_fd
                self.assertEqual(os.listdir(d), [])
            finally:
                os.chdir(cwd)

    def test_unwritable_locations_refuse(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "afile"); open(f, "w").close()
            with self.assertRaises(L.FinalLockError):
                L.acquire_final_lock(os.path.join(f, "sub"), P)          # 父層是檔案
            if os.geteuid() != 0:                                          # root 不受權限位限制
                ro = os.path.join(d, "ro"); os.mkdir(ro); os.chmod(ro, 0o555)
                try:
                    with self.assertRaises(L.FinalLockError):
                        L.acquire_final_lock(ro, P)
                    self.assertEqual(os.listdir(ro), [])
                finally:
                    os.chmod(ro, 0o755)

    def test_existing_corrupt_or_odd_locks_are_never_touched(self):
        cases = {"empty": b"", "garbage": b"\x00\xff not json {{{", "huge": b"x" * 200000, "valid_other": b'{"status":"COMPLETED","pid":1}'}
        for name, content in cases.items():
            with tempfile.TemporaryDirectory() as out:
                path = os.path.join(out, "final_run.lock")
                with open(path, "wb") as fh:
                    fh.write(content)
                before = os.stat(path)
                with self.assertRaises(L.FinalLockError):
                    L.acquire_final_lock(out, P)
                self.assertEqual(_read_lock(out), content, name)
                self.assertEqual(os.stat(path).st_mtime_ns, before.st_mtime_ns, name)
        with tempfile.TemporaryDirectory() as out:                         # 同名目錄
            os.mkdir(os.path.join(out, "final_run.lock"))
            with self.assertRaises(L.FinalLockError):
                L.acquire_final_lock(out, P)
            self.assertTrue(os.path.isdir(os.path.join(out, "final_run.lock")))
        with tempfile.TemporaryDirectory() as out:                         # 懸空符號連結
            os.symlink(os.path.join(out, "nowhere"), os.path.join(out, "final_run.lock"))
            with self.assertRaises(L.FinalLockError):
                L.acquire_final_lock(out, P)
            self.assertFalse(os.path.exists(os.path.join(out, "nowhere")))

    def test_very_long_params_are_summarized_not_dumped(self):
        class Fat:
            def __init__(self):
                self.blob = "參" * 300000
        with tempfile.TemporaryDirectory() as out:
            lk = L.acquire_final_lock(out, Fat())
            raw = _read_lock(out)
            self.assertLess(len(raw), 4000)
            info = json.loads(raw)
            self.assertTrue(info["params_truncated"]); self.assertLessEqual(len(info["params_head"]), 512)
            lk.finish("FAILED_AFTER_LOCK", error="E" * 5000)
            self.assertLessEqual(len(json.loads(_read_lock(out))["error_type"]), 200)

    def test_non_ascii_paths(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "終局保留區_輸出 目錄", "子資料夾")
            lk = L.acquire_final_lock(out, P)
            with self.assertRaises(L.FinalLockError):
                L.acquire_final_lock(out, P)
            lk.finish("COMPLETED")
            self.assertEqual(json.loads(_read_lock(out))["status"], "COMPLETED")

    def test_cli_refuses_with_exit_5_and_does_not_overwrite(self):
        fr = L.make_synthetic(6, 60, seed=5)
        o_lift = L.lift_stat; L.lift_stat = lambda ev, min_f=30: 0.0
        try:
            with tempfile.TemporaryDirectory() as dd, tempfile.TemporaryDirectory() as out:
                L.write_dir(fr, dd, "SYNTHETIC")
                with open(os.path.join(out, "final_run.lock"), "wb") as fh:
                    fh.write(b'{"status":"COMPLETED"}')
                with open(os.path.join(out, "report.json"), "w") as fh:
                    fh.write("PRIOR REPORT")
                rc = L.main(["run", "--data-dir", dd, "--out", out])
                self.assertEqual(rc, 5); self.assertNotEqual(rc, 0)
                self.assertEqual(_read_lock(out), b'{"status":"COMPLETED"}')
                with open(os.path.join(out, "report.json")) as fh:
                    self.assertEqual(fh.read(), "PRIOR REPORT")
                self.assertFalse(os.path.exists(os.path.join(out, "events_detail.csv")))
        finally:
            L.lift_stat = o_lift


if __name__ == "__main__":
    unittest.main(verbosity=2)
