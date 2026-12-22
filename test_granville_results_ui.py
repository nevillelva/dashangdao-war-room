# -*- coding: utf-8 -*-
"""【R48】葛蘭碧實測結果面板測試。所有數字皆為「測試用假值」，只寫在系統暫存目錄，不是回測結果。
執行：python3 -m unittest test_granville_results_ui -v"""
import json
import os
import tempfile
import unittest

import pandas as pd
from streamlit.testing.v1 import AppTest

HERE = os.path.dirname(os.path.abspath(__file__))


def row(signal="B4", universe="all", horizon=10, sample="all", n=123, **kw):
    r = {"universe": universe, "signal": signal, "horizon": horizon, "sample": sample, "n": n, "win_rate": 0.5,
         "mean_net": 0.0123, "median_net": -0.004, "bench_excess_mean": 0.002, "ci95_lo": -0.01, "ci95_hi": 0.03,
         "fill_rate": 0.98}
    r.update(kw)
    return r


META = {"data_start": "1999-01-01", "data_end": "1999-12-31", "symbols_listed": 3, "symbols_otc": 1,
        "split_date": "1999-07-01", "cost": 0.00585}


def write(d, rows, meta=META):
    with open(os.path.join(d, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump({"meta": meta, "rows": rows}, fh)


def app(d):
    script = (f"import sys; sys.path.insert(0, {HERE!r})\nimport streamlit as st\n"
              f"import granville_results_ui as R\nR.render_granville_results(st, {d!r})\n")
    at = AppTest.from_string(script, default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def text(at):
    out = [e.value for k in ("markdown", "caption", "info", "warning", "error", "subheader") for e in getattr(at, k)]
    out += [d.value.to_csv(index=False) for d in at.dataframe]
    return "\n".join(map(str, out))


class TestResultsPanel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def test_no_file(self):
        at = app(self.d)
        self.assertIn("尚無實測資料", text(at))
        self.assertEqual(len(at.dataframe), 0)

    def test_broken_json_and_missing_keys(self):
        for body in ("{oops", json.dumps({"rows": "x"}), "[]"):
            with open(os.path.join(self.d, "summary.json"), "w") as fh:
                fh.write(body)
            at = app(self.d)
            self.assertIn("尚無實測資料", text(at))
            self.assertEqual(len(at.dataframe), 0)

    def test_shows_metrics_meta_and_label(self):
        write(self.d, [row(), row(sample="oos", n=45), row("S3"), row("B4_then_S3", n=12), row("B4_then_B1", n=40)])
        at = app(self.d)
        t = text(at)
        self.assertIn("分項｜樣本外", [x.label for x in at.tabs])
        for s in ("1999-01-01", "1999-12-31", "上市 3", "上櫃 1", "未驗證", "探索性", "123", "45", "50.0%",
                  "+1.23%", "-0.40%", "+0.20%", "B4_then_S3", "B4_then_B1", "樣本不足"):
            self.assertIn(s, t)

    def test_missing_fields_and_zero_n(self):
        r = row("B1", n=0, win_rate=None, mean_net=None, median_net=None, bench_excess_mean=None)
        bad = row("B2", win_rate=7777, mean_net="abc"); del bad["median_net"]
        write(self.d, [r, bad], meta={})
        at = app(self.d)
        df = pd.concat([at.dataframe[0].value, at.dataframe[1].value]).set_index("訊號")
        b1 = df[df.index.str.startswith("B1")].iloc[0]
        self.assertEqual(b1["樣本數"], "0"); self.assertEqual(b1["勝率"], "尚無實測資料")
        b2 = df[df.index.str.startswith("B2")].iloc[0]
        for c in ("勝率", "淨報酬均值", "淨報酬中位數"):
            self.assertEqual(b2[c], "尚無實測資料")
        s4 = df[df.index.str.startswith("S4")].iloc[0]          # 整列不存在
        self.assertEqual(s4["樣本數"], "尚無實測資料")
        self.assertIn("資料期間：尚無實測資料", text(at))

    def test_sell_signal_shows_price_change_not_fake_winrate(self):
        r = row("S3", view="price_change", win_rate=None, mean_net=None, median_net=None, fwd_mean=-0.0211,
                fwd_median=-0.0099, down_rate=0.61, n_unfillable=4)
        write(self.d, [r, row("B4", universe="all_unadjusted", n_unfillable=2, mean_net_worst_fill=-0.0333)])
        at = app(self.d)
        t = text(at)
        for s in ("-2.11%", "-0.99%", "61.0%"):
            self.assertIn(s, t)
        for f in at.dataframe:
            if f.value["訊號"].str.startswith("S3").any():
                self.assertNotIn("勝率", f.value.columns)          # 賣訊不給勝率
        self.assertTrue(any("未還原" in o for o in at.selectbox[0].options))
        at.selectbox[0].select("all_unadjusted").run()
        self.assertIn("-3.33%", text(at))

    def test_report_builds_and_escapes(self):
        import build_report_r48 as B
        os.makedirs(os.path.join(self.d, "results"))
        write(os.path.join(self.d, "results"), [row()], meta=dict(META, notes="<script>x</script>"))
        out, ok = B.build(self.d)
        with open(out, encoding="utf-8") as fh:
            h = fh.read()
        self.assertTrue(ok)
        self.assertIn("+1.23%", h); self.assertIn("未驗證", h); self.assertNotIn("<script>", h)
        os.remove(os.path.join(self.d, "results", "summary.json"))
        out, ok = B.build(self.d)
        with open(out, encoding="utf-8") as fh:
            h = fh.read()
        self.assertFalse(ok); self.assertIn("尚無實測資料", h); self.assertNotIn("+1.23%", h)

    def test_wired_into_scan_panel(self):
        write(self.d, [row()])
        script = (f"import sys, os; sys.path.insert(0, {HERE!r}); os.environ['GRANVILLE_RESULTS_DIR']={self.d!r}\n"
                  "import streamlit as st\nimport granville_ui as U\nU.render_granville_scan(st, ['2330'], lambda s: None)\n")
        old = os.environ.get("GRANVILLE_RESULTS_DIR")
        try:
            at = AppTest.from_string(script, default_timeout=60).run()
        finally:
            os.environ.pop("GRANVILLE_RESULTS_DIR", None)
            if old:
                os.environ["GRANVILLE_RESULTS_DIR"] = old
        self.assertEqual([e.value for e in at.exception], [])
        self.assertIn("+1.23%", text(at))


if __name__ == "__main__":
    unittest.main()
