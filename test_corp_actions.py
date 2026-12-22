"""corp_actions.py 單元測試(離線、合成數字僅供驗算公式,非行情)。"""
import os
import unittest

import corp_actions as ca


def row(d, close, vol=1000, sym="T"):
    s = "" if close is None else str(close)
    return {"date": d, "symbol": sym, "market": "TWSE", "open": s, "high": s, "low": s,
            "close": s, "volume": str(vol), "value": "", "source": "test"}


def act(d, typ, cash="", ratio="", ref="", status="verified", sym="T"):
    return {"symbol": sym, "ex_date": d, "type": typ, "cash": cash, "ratio": ratio,
            "ref_price": ref, "announce_date": "", "source_url": "u", "status": status}


ROWS = [row("2020-01-02", 100), row("2020-01-03", 98), row("2020-01-06", 99)]
COV = ("2020-01-01", "2020-12-31")


class TestAdjust(unittest.TestCase):
    def test_cash_dividend(self):
        o = ca.adjust(ROWS, [act("2020-01-03", "cash_div", cash="2")], COV)
        self.assertAlmostEqual(float(o[0]["adj_close"]), 98.0)
        self.assertAlmostEqual(float(o[1]["adj_close"]), 98.0)
        self.assertEqual(o[0]["close"], "100")
        self.assertEqual(o[1]["event"], "cash_div")

    def test_split_factor_and_volume(self):
        o = ca.adjust(ROWS, [act("2020-01-03", "split", ratio="4")], COV)
        self.assertAlmostEqual(float(o[0]["adj_factor"]), 0.25)
        self.assertAlmostEqual(float(o[0]["adj_volume"]), 4000)
        self.assertAlmostEqual(float(o[1]["adj_volume"]), 1000)

    def test_stock_dividend(self):
        o = ca.adjust(ROWS, [act("2020-01-03", "stock_div", ratio="0.25")], COV)
        self.assertAlmostEqual(float(o[0]["adj_close"]), 80.0)

    def test_same_day_cash_and_stock(self):
        o = ca.adjust(ROWS, [act("2020-01-03", "cash_div", cash="10"),
                             act("2020-01-03", "stock_div", ratio="0.25")], COV)
        self.assertAlmostEqual(float(o[0]["adj_close"]), 72.0)

    def test_cumulative(self):
        o = ca.adjust(ROWS, [act("2020-01-03", "cash_div", cash="2"),
                             act("2020-01-06", "split", ratio="2")], COV)
        self.assertAlmostEqual(float(o[0]["adj_factor"]), 0.49)
        self.assertEqual(float(o[2]["adj_factor"]), 1.0)

    def test_unverified_event_blocks_earlier_rows(self):
        o = ca.adjust(ROWS, [act("2020-01-03", "cash_div", cash="2", status="unverified")], COV)
        self.assertEqual(o[0]["adj_status"], "unavailable")
        self.assertEqual(o[0]["adj_close"], "")
        self.assertEqual(o[1]["adj_status"], "ok")

    def test_missing_amount_and_rights_without_ref(self):
        for a in (act("2020-01-03", "cash_div"), act("2020-01-03", "rights")):
            self.assertEqual(ca.adjust(ROWS, [a], COV)[0]["adj_status"], "unavailable")

    def test_no_coverage_is_unavailable(self):
        o = ca.adjust(ROWS, [], None)
        self.assertEqual({r["adj_status"] for r in o}, {"unavailable"})

    def test_outside_coverage(self):
        o = ca.adjust(ROWS, [], ("2020-01-03", "2020-01-03"))
        self.assertEqual([r["adj_status"] for r in o], ["unavailable", "ok", "unavailable"])

    def test_mark_without_action_blocks(self):
        o = ca.adjust(ROWS, [], COV, marks={"2020-01-03"})
        self.assertEqual([r["adj_status"] for r in o], ["unavailable", "ok", "ok"])

    def test_no_rows_added_and_halt_gap(self):
        o = ca.adjust(ROWS, [act("2020-01-04", "split", ratio="2")], COV)
        self.assertEqual([r["date"] for r in o], [r["date"] for r in ROWS])
        self.assertEqual(o[2]["event"], "split")
        self.assertAlmostEqual(float(o[1]["adj_factor"]), 0.5)

    def test_prev_close_skips_no_trade_day(self):
        rows = [row("2020-01-02", 100), row("2020-01-03", None), row("2020-01-06", 99)]
        o = ca.adjust(rows, [act("2020-01-06", "cash_div", cash="2")], COV)
        self.assertAlmostEqual(float(o[0]["adj_factor"]), 0.98)
        self.assertEqual(o[1]["adj_close"], "")

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "r48_data")


@unittest.skipUnless(os.path.exists(os.path.join(DATA, "adjusted", "0050.csv")), "無 R48 實際資料")
class TestRealData(unittest.TestCase):
    def setUp(self):
        self.a = {s: {r["date"]: r for r in ca.read_csv(os.path.join(DATA, "adjusted", s + ".csv"))}
                  for s in ("2330", "0050", "TAIEX")}

    def test_0050_split_return(self):
        r = self.a["0050"]
        ret = float(r["2025-06-18"]["adj_close"]) / float(r["2025-06-10"]["adj_close"]) - 1
        self.assertAlmostEqual(ret, 47.57 * 4 / 188.65 - 1, places=6)
        self.assertAlmostEqual(ret, 0.008640, places=5)

    def test_halt_days_have_no_bars(self):
        for d in ("2025-06-11", "2025-06-13", "2025-06-17"):
            self.assertNotIn(d, self.a["0050"])
            self.assertIn(d, self.a["TAIEX"])

    def test_ex_div_return_is_total_return(self):
        r = self.a["2330"]
        ret = float(r["2019-09-19"]["adj_close"]) / float(r["2019-09-18"]["adj_close"])
        self.assertAlmostEqual(ret, float(r["2019-09-19"]["close"]) / (267 - 2), places=6)

    def test_all_ok_latest_unchanged_index_untouched(self):
        for s, rows in self.a.items():
            self.assertEqual({r["adj_status"] for r in rows.values()}, {"ok"}, s)
            last = rows[max(rows)]
            self.assertEqual(float(last["adj_close"]), float(last["close"]))
        self.assertTrue(all(float(r["adj_close"]) == float(r["close"]) for r in self.a["TAIEX"].values()))


if __name__ == "__main__":
    unittest.main()
