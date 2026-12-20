# -*- coding: utf-8 -*-
"""R46 敏感度模組的精準測試（合成資料只用於機制測試，不作為績效證據）。"""
import unittest
import warnings

import numpy as np
import pandas as pd

import granville_bt as B
import granville_bt_sens as S


def frame(closes, opens=None, highs=None, lows=None, start="2024-03-04", ca=None):
    n = len(closes)
    idx = pd.bdate_range(start, periods=n)
    c = np.asarray(closes, float)
    o = np.asarray(opens if opens is not None else c, float)
    h = np.asarray(highs if highs is not None else np.maximum(o, c) * 1.001, float)
    l = np.asarray(lows if lows is not None else np.minimum(o, c) * 0.999, float)
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": 1000.0,
                         "corp_action": np.asarray(ca if ca is not None else [0] * n, int)}, index=idx)


def flat(n, start="2024-03-04", v=100.0):
    return frame([v] * n, start=start)


class TestFlags(unittest.TestCase):
    def test_impossible_ohlc_is_detected(self):
        d = frame([10, 10, 10], highs=[10.1, 9.0, 10.1], lows=[9.9, 9.9, 9.9])  # 第2根 high<close
        f = S.flags(d, d.index[0])
        self.assertFalse(f["impossible"][0])
        self.assertTrue(f["impossible"][1])

    def test_low_above_open_is_impossible(self):
        d = frame([10, 10], opens=[10, 10], lows=[10.5, 9.9], highs=[10.6, 10.1])
        f = S.flags(d, d.index[0])
        self.assertTrue(f["impossible"][0])
        self.assertFalse(f["impossible"][1])

    def test_move_above_legal_limit_without_action_is_unexplained(self):
        d = frame([100, 112.5, 112.5])  # 第2根 +12.5%
        f = S.flags(d, d.index[0])
        self.assertTrue(f["big"][1])
        self.assertTrue(f["unexplained_big"][1])
        self.assertFalse(f["legal_big"][1])

    def test_move_within_limit_is_not_flagged(self):
        d = frame([100, 110, 110])  # +10% 為台股漲跌幅範圍內
        f = S.flags(d, d.index[0])
        self.assertFalse(f["big"][1])

    def test_strict_threshold_catches_11_percent(self):
        d = frame([100, 111.0, 111.0])  # +11%：不超過 11.5%，但超過嚴格 10.5%
        f = S.flags(d, d.index[0])
        self.assertFalse(f["big"][1])
        self.assertTrue(S.flags(d, d.index[0])["ret"][1] > S.STRICT)

    def test_ex_dividend_day_is_legal_not_unexplained(self):
        d = frame([100, 80, 80], ca=[0, 1, 0])  # 除權息當日 -20%
        f = S.flags(d, d.index[0])
        self.assertTrue(f["big"][1])
        self.assertTrue(f["legal_big"][1])
        self.assertFalse(f["unexplained_big"][1])

    def test_listing_first_five_bars_exempt_when_listed_in_sample(self):
        # 資料起點為 2024-02-01；本股 2024-03-04 才出現（晚於起點 10 日以上）→ 前 5 根視為上市前五日
        data_start = pd.Timestamp("2024-02-01")
        d = frame([100, 130, 120, 120, 120, 120, 150, 150], start="2024-03-04")
        f = S.flags(d, data_start)
        self.assertTrue(f["legal_big"][1])          # 第 1 根（index1）為上市前五日內的大幅波動 → 合法
        self.assertFalse(f["unexplained_big"][1])
        self.assertTrue(f["big"][6])                # 第 6 根之後的大幅波動 → 不再豁免
        self.assertTrue(f["unexplained_big"][6])

    def test_no_listing_exemption_for_left_censored_stock(self):
        # 本股從資料起點就存在 → 無法判斷是否新上市，不得豁免
        d = frame([100, 130, 120], start="2024-02-01")
        f = S.flags(d, d.index[0])
        self.assertTrue(f["unexplained_big"][1])
        self.assertFalse(f["legal_big"][1])


class TestEventWindowModes(unittest.TestCase):
    def _store(self, d, data_start=None):
        data_start = data_start or d.index[0]
        return {"T": S.per_stock(d, data_start)}

    def test_r45_mode_excludes_legal_extremes_exempt_mode_keeps_them(self):
        # 訊號 t=0；窗口內第 2 根為除權息當日 -20%（合法）
        closes = [100, 100, 80, 80, 80, 80, 80, 80, 80, 80, 80, 80, 80, 80]
        ca = [0, 0, 1] + [0] * 11
        d = frame(closes, ca=ca, start="2024-02-01")
        st = self._store(d, pd.Timestamp("2024-02-01"))
        bench = {"pooled": pd.Series(dtype=float), "n_pooled": pd.Series(dtype=float),
                 "matched": {m: pd.Series(dtype=float) for m in S.MODES},
                 "n_matched": {m: pd.Series(dtype=float) for m in S.MODES}}
        sigs = {"T": [(0, str(d.index[0].date()))]}
        ev_r45, ex_r45 = S.events(st, sigs, 5, "r45", bench)
        ev_ex, ex_ex = S.events(st, sigs, 5, "exempt", bench)
        self.assertEqual(len(ev_r45), 0)
        self.assertEqual(ex_r45["anomaly"], 1)
        self.assertEqual(len(ev_ex), 1)

    def test_impossible_ohlc_excluded_in_every_mode(self):
        closes = [100, 100, 100, 100, 100, 100, 100, 100]
        d = frame(closes, highs=[100.1, 100.1, 90, 100.1, 100.1, 100.1, 100.1, 100.1], lows=[99.9] * 8)
        f = S.flags(d, d.index[0])
        self.assertTrue(f["impossible"][2])
        # R45 基準模式（r45）維持 R45 原規則，不含不可能 OHLC，以保證 A 組可重現 R45
        self.assertFalse(f["bad"]["r45"][2])
        # 較嚴格與分類排除模式必須排除不可能 OHLC
        self.assertTrue(f["bad"]["exempt"][2])
        self.assertTrue(f["bad"]["strict"][2])

    def test_split_factor_row_counts_as_corporate_action(self):
        closes = [100, 100, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50]
        ca = [0, 0, 1] + [0] * 9  # 分割 1→2 當日
        d = frame(closes, ca=ca)
        f = S.flags(d, d.index[0])
        self.assertTrue(f["legal_big"][2])


class TestMatchedBenchmark(unittest.TestCase):
    def test_matched_benchmark_drops_stock_with_bad_window(self):
        good = frame([100] * 12, start="2024-02-01")
        # 壞股：第 2 根 +20%（無企業行動、非上市前五日，且資料起點較早 → unexplained）
        bad_closes = [100, 120, 120, 120, 120, 120, 120, 120, 120, 120, 120, 120]
        bad = frame(bad_closes, start="2024-02-01")
        data_start = pd.Timestamp("2024-02-01")
        clean = {"G": good, "X": bad}
        store = {s: S.per_stock(d, data_start) for s, d in clean.items()}
        S._dates.clear(); S._dates.update({s: d.index for s, d in clean.items()})
        bench = S.benchmarks(store)
        t0 = good.index[0]  # 2024-02-01 起點；兩檔皆在此日有窗口
        self.assertEqual(int(bench[5]["n_matched"]["r45"].get(t0)), 1)
        self.assertEqual(int(bench[5]["n_pooled"].get(t0)), 2)

    def test_matched_benchmark_nan_when_no_stock_qualifies(self):
        d = frame([100, 120, 120, 120, 120, 120, 120, 120], start="2024-02-01")
        data_start = pd.Timestamp("2024-02-01")
        S._dates.clear(); S._dates.update({"X": d.index})
        bench = S.benchmarks({"X": S.per_stock(d, data_start)})
        self.assertEqual(int(bench[5]["n_matched"]["r45"].get(d.index[0])), 0)
        self.assertTrue(np.isnan(bench[5]["matched"]["r45"].get(d.index[0])))


class TestNoFutureLeak(unittest.TestCase):
    def test_flags_at_t_do_not_depend_on_bars_after_exit(self):
        base = [100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111]
        a = frame(base)
        b = frame(base[:7] + [300, 50, 20, 10, 5])  # 第 7 根之後改寫
        fa = S.flags(a, a.index[0])
        fb = S.flags(b, b.index[0])
        # 訊號 t=0、H=5 的窗口只看 1..5；改寫第 7 根以後不得影響 t=0 的旗標
        for m in S.MODES:
            self.assertEqual(bool(fa["bad"][m][0]), bool(fb["bad"][m][0]))


class TestRunnerAndWarnings(unittest.TestCase):
    def test_render_contains_required_sections(self):
        res = {"meta": {"stocks": 1, "first": "a", "last": "b", "data_start": "a", "split": "2024-03-31",
                        "gap_list": [], "coverage": {"r45": {"big_bars": 0, "legal_big_bars": 0,
                        "unexplained_big_bars": 0, "impossible_bars": 0}}},
               "rows": [{"condition": c, "threshold": -15.0, "H": 10, "mode": m, "bench": b, "n": 0}
                        for c, m, b in S.CONDITIONS],
               "exclusions": {}}
        txt = S.render(res)
        for needle in ("B4 三套", "條件比較", "完整敏感度", "排除數", "資料缺口"):
            self.assertIn(needle, txt)


if __name__ == "__main__":
    unittest.main()
