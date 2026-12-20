# -*- coding: utf-8 -*-
"""【R44】葛蘭碧八法則測試。注意：以下全部使用「人工合成」K線，只驗證程式規則是否照定義觸發，
與任何真實績效無關（不是回測結果）。執行：python3 test_granville.py   （或 python3 -m unittest test_granville -v）
另可 python3 test_granville.py --examples 印出每條規則的正反例（K線欄位值＋原因）。"""
import sys
import unittest

import numpy as np
import pandas as pd

import granville as G

U = list(np.linspace(100, 130, 90))   # 緩步上漲 → MA60 上揚
D = list(np.linspace(130, 100, 90))   # 緩步下跌 → MA60 下彎


def mk(closes, opens=None, patch=None):
    c = np.array(closes, float)
    o = np.array(opens, float) if opens is not None else np.r_[c[0], c[:-1]]
    df = pd.DataFrame({"Open": o, "High": np.maximum(o, c) * 1.003, "Low": np.minimum(o, c) * 0.997,
                       "Close": c, "Volume": 1000.0}, index=pd.bdate_range("2024-01-02", periods=len(c)))
    for (i, col), v in (patch or {}).items():
        df.iloc[i, df.columns.get_loc(col)] = v
    return df


def ma_end(c):
    return float(pd.Series(c).rolling(60).mean().iloc[-1])


def last_codes(df, cfg=None):
    d = df.index[-1].strftime("%Y-%m-%d")
    return [s["code"] for s in G.detect_signals(df, cfg) if s["date"] == d]


def b3_df(close=127.0):
    pre = U + [136, 138, 139, 138, 136, 133, 130, 127]
    c = pre + [close]
    m = ma_end(c)
    df = mk(c, opens=list(pd.Series(c).shift(1).fillna(c[0]))[:-1] + [close - 0.5])
    df.iloc[-1, df.columns.get_loc("Low")] = min(m * 1.004, close - 0.5)
    return df


def s3_df(close=104.0):
    pre = D + [96, 94, 93, 94, 96, 98, 100, 102]
    c = pre + [close]
    m = ma_end(c)
    df = mk(c, opens=list(pd.Series(c).shift(1).fillna(c[0]))[:-1] + [close + 0.5])
    df.iloc[-1, df.columns.get_loc("High")] = max(m * 0.996, close + 0.5)
    return df


# 名稱 → (要偵測的代碼, 期望最後一根是否觸發, df 工廠, 原因說明)
EXAMPLES = [
    ("B1 觸發", "B1", True, lambda: mk(U + [118] * 6 + [132]), "MA60 上揚；連續6日收盤低於MA60後，今日收盤站回MA60上（≥5日）"),
    ("B1 不觸發", "B1", False, lambda: mk(U + [118] * 3 + [132]), "僅跌破3日（<5日）→ 不是 B1（改判 B2 假跌破）"),
    ("B2 觸發", "B2", True, lambda: mk(U + [118] * 2 + [132]), "跌破僅2日、跌破首日MA60仍上揚、深度<5%，今日收復"),
    ("B2 不觸發", "B2", False, lambda: mk(U + [100] * 2 + [132]), "跌破深度約18%>5% → 不是假跌破（改判 B4 負乖離反彈）"),
    ("B3 觸發", "B3", True, b3_df, "MA60上揚；前兩日在MA60上；先高於MA60≥3%再回測，最低價貼MA60±1%，收紅不破"),
    ("B3 不觸發", "B3", False, lambda: mk(U + [136, 138, 139, 138, 136, 133, 130, 127, 127]), "收盤=前收、最低價未貼MA60（離MA60>1%）→ 無回測"),
    ("B4 觸發", "B4", True, lambda: mk(U + [100, 100, 132]), "前一日乖離≈−18%≤−15%，今日收盤>前收且收紅"),
    ("B4 不觸發", "B4", False, lambda: mk(U + [110, 110, 124]), "前一日乖離僅約−10%（未達−15%）→ 不觸發"),
    ("S1 觸發", "S1", True, lambda: mk(D + [112] * 6 + [104]), "MA60下彎；連續6日收盤高於MA60後，今日跌破MA60"),
    ("S1 不觸發", "S1", False, lambda: mk(D + [112] * 3 + [104]), "僅站上3日（<5日）→ 不是 S1（改判 S2）"),
    ("S2 觸發", "S2", True, lambda: mk(D + [112] * 2 + [104]), "站上僅2日、站上首日MA60仍下彎、幅度<5%，今日跌回"),
    ("S2 不觸發", "S2", False, lambda: mk(D + [112] * 6 + [104]), "站上6日>4日 → 不是假突破（是 S1）"),
    ("S3 觸發", "S3", True, s3_df, "MA60下彎；前兩日在MA60下；先低於MA60≥3%再反彈，最高價貼MA60±1%，收黑不過"),
    ("S3 不觸發", "S3", False, lambda: mk(D + [96, 94, 93, 94, 96, 98, 100, 102, 102]), "最高價未貼MA60（離>1%）、收盤=前收 → 無反彈遇壓"),
    ("S4 觸發", "S4", True, lambda: mk(D + [160, 150]), "前一日乖離≈+46%≥+20%，今日收盤<前收且收黑"),
    ("S4 不觸發", "S4", False, lambda: mk(D + [125, 124]), "前一日乖離僅約+13%（未達+20%）→ 不觸發"),
]


class TestEightRules(unittest.TestCase):
    def test_each_rule_trigger_and_nontrigger(self):
        for name, code, expect, f, why in EXAMPLES:
            with self.subTest(name):
                got = last_codes(f())
                self.assertEqual(code in got, expect, f"{name}: got {got}; {why}")

    def test_b4_independent_of_slope_and_not_rsi_or_cmd2(self):
        up = last_codes(mk(U + [100, 100, 132]))
        dn_prefix = D + [80, 80, 100]       # MA60 下彎仍可觸發 B4（不看斜率）
        dn = last_codes(mk(dn_prefix))
        self.assertIn("B4", up)
        self.assertIn("B4", dn)
        with open("granville.py", encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn("rsi", src.lower())
        self.assertNotIn("ma60_rising", src)

    def test_multi_signal_same_bar_all_kept(self):
        # 放寬 B4 門檻到 −1.5%（前日乖離約 −1.9%），讓「B2 假跌破收復」與「B4 負乖離反彈」同一根K線同時成立
        got = last_codes(mk(U + [118] * 2 + [132]), G.cfg_with(b4_dev_pct=-1.5))
        self.assertIn("B2", got)
        self.assertIn("B4", got)
        self.assertEqual(got, [c for c in G.CODES if c in got])  # 依 CODES 順序、不覆蓋

    def test_b4_threshold_boundary(self):
        c = U + [100, 100, 132]
        ix = G.indicators(G.clean_ohlc(mk(c)))
        dev = float(ix["dev_pct"].iloc[-2])
        self.assertIn("B4", last_codes(mk(c), G.cfg_with(b4_dev_pct=dev + 0.0001)))   # 剛好達標
        self.assertNotIn("B4", last_codes(mk(c), G.cfg_with(b4_dev_pct=dev - 0.0001)))  # 差一點
        # 同樣的門檻是否「≤」：等於門檻時觸發
        self.assertIn("B4", last_codes(mk(c), G.cfg_with(b4_dev_pct=dev)))

    def test_s4_threshold_boundary(self):
        c = D + [160, 150]
        ix = G.indicators(G.clean_ohlc(mk(c)))
        dev = float(ix["dev_pct"].iloc[-2])
        self.assertIn("S4", last_codes(mk(c), G.cfg_with(s4_dev_pct=dev)))
        self.assertNotIn("S4", last_codes(mk(c), G.cfg_with(s4_dev_pct=dev + 0.0001)))

    def test_slope_flat_blocks_b1(self):
        # 走平的 MA60（斜率≈0）：B1 不觸發
        flat = [100.0 + (0.01 if i % 2 else -0.01) for i in range(100)]
        self.assertEqual([c for c in last_codes(mk(flat + [96] * 6 + [104])) if c in ("B1", "B2", "B3")], [])

    def test_config_centralised_and_documented(self):
        for code in G.CODES:
            self.assertTrue(G.rule_text(code))
        self.assertIn("-15", G.rule_text("B4"))
        self.assertIn("-10", G.rule_text("B4", G.cfg_with(b4_dev_pct=-10.0)))
        with self.assertRaises(KeyError):
            G.cfg_with(not_a_key=1)


class TestMissingData(unittest.TestCase):
    def test_short_history_missing(self):
        df = mk(U[:40])
        st = G.status(df)
        self.assertEqual(st["status"], "MISSING_DATA")
        self.assertEqual(G.detect_signals(df), [])
        self.assertEqual(G.latest_signals(df), [])

    def test_empty_and_none(self):
        self.assertEqual(G.status(None)["status"], "MISSING_DATA")
        self.assertEqual(G.detect_signals(pd.DataFrame()), [])

    def test_nan_row_dropped_not_filled(self):
        df = mk(U + [118] * 6 + [132])
        df.iloc[-3, df.columns.get_loc("Close")] = np.nan
        clean = G.clean_ohlc(df)
        self.assertEqual(len(clean), len(df) - 1)

    def test_zero_volume_is_suspension_dropped(self):
        df = mk(U + [118] * 6 + [132])
        df.iloc[-3, df.columns.get_loc("Volume")] = 0
        self.assertEqual(len(G.clean_ohlc(df)), len(df) - 1)
        self.assertEqual(len(G.clean_ohlc(df, G.cfg_with(drop_zero_volume=0))), len(df))

    def test_missing_columns(self):
        self.assertEqual(G.detect_signals(mk(U + [1, 2, 3]).drop(columns=["High"])), [])

    def test_scan_reports_missing(self):
        r = G.scan_universe({"AAA": mk(U[:30]), "BBB": mk(U + [118] * 6 + [132])}, codes=["B1"])
        self.assertEqual([m["symbol"] for m in r["missing"]], ["AAA"])
        self.assertEqual([x["symbol"] for x in r["rows"]], ["BBB"])

    def test_scan_filter_by_code_and_lookback(self):
        frames = {"BBB": mk(U + [118] * 6 + [132, 133, 134])}
        self.assertEqual(G.scan_universe(frames, codes=["B1"])["rows"], [])          # 最後一根不是B1
        self.assertEqual(len(G.scan_universe(frames, codes=["B1"], lookback_days=3)["rows"]), 1)  # 近3日內有
        self.assertEqual(G.scan_universe(frames, codes=["S1"], lookback_days=3)["rows"], [])


class TestNoFutureLeak(unittest.TestCase):
    def test_truncation_invariance(self):
        """第 t 根的訊號，不因為 t 之後多出 K 線而改變（用全樣本算 vs 只給到 t 算）。"""
        rng = np.random.default_rng(7)
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, 400)))
        o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.004, 400))
        df = mk(c, opens=o)
        full = G.detect_signals(df)
        self.assertGreater(len(full), 0)  # 隨機漫步有出現訊號才有意義
        for cut in (150, 220, 300, 399):
            part = G.detect_signals(df.iloc[:cut])
            cutday = df.index[cut - 1].strftime("%Y-%m-%d")
            a = [(s["date"], s["code"]) for s in full if s["date"] <= cutday]
            b = [(s["date"], s["code"]) for s in part]
            self.assertEqual(a, b, f"cut={cut}")

    def test_future_bar_change_does_not_alter_past(self):
        df = mk(U + [118] * 6 + [132, 135, 140])
        a = [(s["date"], s["code"]) for s in G.detect_signals(df)][:]
        df2 = df.copy(); df2.iloc[-1, df2.columns.get_loc("Close")] = 10.0
        b = [(s["date"], s["code"]) for s in G.detect_signals(df2)]
        day = df.index[-2].strftime("%Y-%m-%d")
        self.assertEqual([x for x in a if x[0] <= day], [x for x in b if x[0] <= day])


class TestChartOutput(unittest.TestCase):
    def test_marker_traces_and_hover(self):
        import plotly.graph_objects as go
        df = mk(U + [118] * 2 + [132])
        sigs = G.detect_signals(df, G.cfg_with(b4_dev_pct=-1.5))
        days = [d.strftime("%Y-%m-%d") for d in df.index]
        tr = G.marker_traces(go, sigs, days, df)
        self.assertTrue(tr)
        buy = [t for t in tr if "買" in t.name][0]
        last_day = days[-1]
        i = list(buy.x).index(last_day)
        self.assertIn("B2", buy.text[i]); self.assertIn("B4", buy.text[i])            # 同日多訊號合併保留
        self.assertIn("負乖離過大反彈", buy.hovertext[i])                            # 中文名稱
        self.assertIn("條件：", buy.hovertext[i]); self.assertIn("MA60", buy.hovertext[i])  # 條件與實際值
        fig = go.Figure(tr)
        self.assertEqual([t.name for t in fig.data], ["葛蘭碧買訊號"])

    def test_markers_outside_view_not_drawn(self):
        import plotly.graph_objects as go
        df = mk(U + [100] * 6 + [132])
        self.assertEqual(G.marker_traces(go, G.detect_signals(df), ["1999-01-01"], df), [])


class TestChartDatetimeIndexIntegration(unittest.TestCase):
    """【R45】主程式實際型別：日K 的 index 是 DatetimeIndex（非字串），訊號日期是 YYYY-MM-DD 字串。"""

    def _go(self):
        import plotly.graph_objects as go
        return go

    def test_marker_traces_accepts_datetimeindex_for_both_args(self):
        df = mk(U + [118] * 2 + [132])
        self.assertIsInstance(df.index, pd.DatetimeIndex)
        sigs = G.detect_signals(df, G.cfg_with(b4_dev_pct=-1.5))
        tr = G.marker_traces(self._go(), sigs, df.index, df)                 # visible_dates 直接給 DatetimeIndex
        self.assertEqual([t.name for t in tr], ["葛蘭碧買訊號"])
        t = tr[0]
        last = df.index[-1]
        self.assertEqual(list(t.x), [last.strftime("%Y-%m-%d")])
        self.assertAlmostEqual(t.y[0], float(df.loc[last, "Low"]) * 0.985, places=6)   # 買訊號在最低價下方
        self.assertEqual(t.text[0], "B2+B4")
        self.assertIn("假跌破後收復上揚季線", t.hovertext[0]); self.assertIn("負乖離過大反彈", t.hovertext[0])
        self.assertIn("MA60", t.hovertext[0]); self.assertIn("乖離", t.hovertext[0])

    def test_sell_marker_above_high_with_datetimeindex(self):
        df = mk(D + [160, 150])
        tr = G.marker_traces(self._go(), G.detect_signals(df), df.index, df)
        t = [x for x in tr if x.name == "葛蘭碧賣訊號"][0]
        last = df.index[-1]
        self.assertAlmostEqual(t.y[0], float(df.loc[last, "High"]) * 1.015, places=6)
        self.assertIn("S4", t.text[0])

    def test_tz_aware_and_date_objects(self):
        df = mk(U + [118] * 6 + [132])
        tz = df.copy(); tz.index = tz.index.tz_localize("Asia/Taipei")
        sigs = G.detect_signals(df)
        self.assertTrue(G.marker_traces(self._go(), sigs, tz.index, tz))
        self.assertTrue(G.marker_traces(self._go(), sigs, [d.date() for d in df.index], df))
        self.assertTrue(G.marker_traces(self._go(), sigs, [d.strftime("%Y-%m-%d") for d in df.index], df))

    def test_chart_markers_main_path_like_dashangdao(self):
        """仿 render_kline_chart：full＝完整歷史（DatetimeIndex），view＝尾端 60 根並把 index 轉成字串。"""
        full = mk(U + [118] * 6 + [132] + [133] * 20)
        view = full.tail(60).copy(); view.index = view.index.strftime("%Y-%m-%d")
        tr, note = G.chart_markers(self._go(), full, view)
        self.assertEqual(note, "")
        self.assertTrue(any("B1" in x for t in tr for x in t.text))
        for t in tr:
            self.assertTrue(set(t.x) <= set(view.index))               # 標記 x 必須是圖上實際類別標籤
        view2 = full.tail(60).copy()                                   # index 保持 DatetimeIndex 也要能用
        tr2, note2 = G.chart_markers(self._go(), full, view2)
        self.assertEqual([list(t.x) for t in tr2], [list(t.x) for t in tr])

    def test_notice_when_no_signal_in_view(self):
        full = mk(U + [118] * 6 + [132] + [133] * 80)
        view = full.tail(30)                                            # B1 在畫面之外
        tr, note = G.chart_markers(self._go(), full, view)
        self.assertEqual(tr, []); self.assertIn("沒有觸發", note)

    def test_notice_when_insufficient_data(self):
        full = mk(U[:40]); tr, note = G.chart_markers(self._go(), full, full)
        self.assertEqual(tr, []); self.assertIn("資料不足", note)

    def test_real_render_kline_chart_source_draws_markers(self):
        """抽出 dashangdao.py 內真正的 render_kline_chart 原始碼，用 AppTest 執行（見 granville_ui_check.py）；
        資料為合成 K 線（單元測試用），真實行情版本見交付的 UI 截圖與 markers json。"""
        import tempfile
        import granville_ui_check as C
        with tempfile.TemporaryDirectory() as td:
            full = mk(U + [118] * 6 + [132] + [133] * 20)
            csvp = td + "/x.csv"
            full.rename(columns=str.lower).rename_axis("date").reset_index().to_csv(csvp, index=False)
            info = C.main(csvp, "TST", td)
            self.assertEqual(info["exceptions"], [])
            self.assertTrue(any("葛蘭碧" in c for c in info["checkboxes"]))
            import json
            with open(td + "/markers_TST.json", encoding="utf-8") as fh:
                j = json.load(fh)
            self.assertEqual(j["index_type"], "DatetimeIndex")
            self.assertTrue(any(m["codes"] == "B1" for m in j["markers"]))


class TestCmd2WordingUnchanged(unittest.TestCase):
    def test_cmd2_logic_and_text(self):
        import warroom_core as W
        W.get_threshold = lambda k: W.DEFAULT_THRESHOLDS[k]
        E = W.evaluate_single_condition
        c2 = {"price": 100, "ma60": 90, "vol_ratio": 0.8, "ma60_rising": True, "near_ma20_pct": 2.0}
        self.assertTrue(E("查2.", c2))
        self.assertFalse(E("查2.", dict(c2, vol_ratio=0.0)))     # 量比須 >0
        self.assertTrue(E("查2.", dict(c2, vol_ratio=1.0)))      # 量比 ≤1
        self.assertFalse(E("查2.", dict(c2, vol_ratio=1.01)))
        self.assertTrue(E("查2.", dict(c2, near_ma20_pct=0)))    # 0~5 含端點
        self.assertTrue(E("查2.", dict(c2, near_ma20_pct=5)))
        self.assertFalse(E("查2.", dict(c2, near_ma20_pct=5.01)))
        self.assertFalse(E("查2.", dict(c2, price=89)))          # 收盤須 > MA60
        tip = [v for k, v in W.CMD_TIP.items() if k.startswith("查2.")][0][1]
        self.assertIn("MA60 上揚", tip); self.assertIn("MA20 上方 0–5%", tip); self.assertIn("量比大於 0 且不超過 1", tip)


class TestNoStaleCmd2Wording(unittest.TestCase):
    OLD = ["股價站上季線(60MA) + 爆量>=1.2", "季線上揚、貼月線、量縮", "查2 新：季線上揚、貼MA20(0~5%)、量縮", "季線上揚＋貼MA20＋量縮"]
    def test_no_old_wording_in_sources(self):
        import glob
        for f in glob.glob("*.py"):
            if f.startswith("test_granville"):
                continue
            with open(f, encoding="utf-8") as fh:
                txt = fh.read()
            for o in self.OLD:
                self.assertNotIn(o, txt, f"{f} 仍含舊查2描述：{o}")
    def test_unified_text_present(self):
        import warroom_core as W
        self.assertEqual(W.CMD2_RULE_TEXT, "MA60 上揚；收盤價高於 MA60；價格位於 MA20 上方 0–5%；量比大於 0 且不超過 1")


def print_examples():
    print("# 葛蘭碧八法則 正反例（人工合成K線；僅驗證規則，非績效）\n")
    for name, code, expect, f, why in EXAMPLES:
        df = f(); sig = [s for s in G.detect_signals(df) if s["date"] == df.index[-1].strftime("%Y-%m-%d")]
        ix = G.indicators(G.clean_ohlc(df)); r = ix.iloc[-1]; p = ix.iloc[-2]
        print(f"## {name}（{code}）→ 實際最後一根觸發：{[s['code'] for s in sig] or '無'}（預期{'觸發' if expect else '不觸發'}）")
        print(f"- 日期 {ix.index[-1].date()}｜開 {r.open:.2f} 高 {r.high:.2f} 低 {r.low:.2f} 收 {r.close:.2f}｜前收 {p.close:.2f}")
        print(f"- MA60 {r.ma60:.2f}｜5日斜率 {r.slope_pct:+.3f}%｜乖離 {r.dev_pct:+.2f}%（前日 {p.dev_pct:+.2f}%）")
        print(f"- 原因：{why}\n")
    df = mk(D + [80, 80, 100]); ix = G.indicators(G.clean_ohlc(df)); r = ix.iloc[-1]
    print(f"## B4 特例（MA60 下彎仍可觸發，不看斜率）→ {last_codes(df)}")
    print(f"- 收 {r.close:.2f}｜MA60 {r.ma60:.2f}｜斜率 {r.slope_pct:+.3f}%｜前日乖離 {ix.dev_pct.iloc[-2]:+.2f}%")


if __name__ == "__main__":
    if "--examples" in sys.argv:
        print_examples()
    else:
        unittest.main(verbosity=2)
