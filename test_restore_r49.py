"""R49 代理A 測試。fixture 僅依官方欄位名稱手造,只供測解析,不是行情資料。"""
import csv
import json
import os
import tempfile
import unittest

import restore_r49 as r

T49 = ["資料日期", "股票代號", "股票名稱", "除權息前收盤價", "除權息參考價", "權值+息值", "權/息"]
TAU = ["恢復買賣日期", "股票代號", "名稱", "停止買賣前收盤價格", "恢復買賣參考價", "除權參考價", "減資原因"]
TB8 = ["恢復買賣日期", "股票代號", "名稱", "停止買賣前收盤價格", "恢復買賣參考價"]
TPX = ["除權息日期", "代號", "名稱", "除權息前收盤價", "除權息參考價", "權或息", "每仟股無償配股"]


def raw(closes, sym="1111", market="TWSE", vol="1000"):
    return [{"date": d, "symbol": sym, "market": market, "open": c, "high": c, "low": c, "close": c,
             "volume": vol if c else "0", "value": "", "source": "fixture"} for d, c in closes]


def ev(date, kind, prev, ref, shares=1.0, table="TWT49U", sym="1111"):
    return {"symbol": sym, "ex_date": date, "kind": kind, "prev_close": prev, "ref_price": ref,
            "shares": shares, "source_url": table}


class Parse(unittest.TestCase):
    def test_roc_dates(self):
        for s in ("108/07/15", "108年07月15日", "1080715", "108-07-15"):
            self.assertEqual(r.roc(s), "2019-07-15")

    def test_twse_exright(self):
        out = r.parse_table(T49, [["108年07月15日", "1111", "甲", "1,000.00", "950.00", "50", "息"]], "x", "TWT49U")
        self.assertEqual((out[0]["ex_date"], out[0]["prev_close"], out[0]["ref_price"], out[0]["kind"],
                          out[0]["shares"]), ("2019-07-15", 1000.0, 950.0, "除息", 1.0))

    def test_stock_right_without_ratio_leaves_shares_unknown(self):
        out = r.parse_table(T49, [["108/07/15", "1111", "甲", "20", "18", "2", "權"]], "x", "TWT49U")
        self.assertIsNone(out[0]["shares"])

    def test_reduction_uses_rights_ref_when_present(self):
        row = ["111/09/19", "1111", "甲", "10.00", "20.00", "18.00", "彌補虧損"]
        out = r.parse_table(TAU, [row], "x", "TWTAUU")
        self.assertEqual((out[0]["kind"], out[0]["ref_price"]), ("減資", 18.0))
        row[5] = "--"
        self.assertEqual(r.parse_table(TAU, [row], "x", "TWTAUU")[0]["ref_price"], 20.0)

    def test_par_change_share_multiplier(self):
        out = r.parse_table(TB8, [["114/07/21", "1111", "甲", "1,200.00", "120.00"]], "x", "TWTB8U")
        self.assertEqual((out[0]["kind"], out[0]["shares"]), ("面額變更", 10.0))

    def test_tpex_stock_dividend_ratio(self):
        out = r.parse_table(TPX, [["108/07/15", "5555", "乙", "22", "20", "除權", "100"]], "x", "exDailyQ")
        self.assertAlmostEqual(out[0]["shares"], 1.1)

    def test_unknown_header_fails_loudly(self):
        with self.assertRaises(ValueError):
            r.parse_table(["a", "b"], [["1", "2"]], "x", "TWT49U")

    def test_missing_price_is_not_guessed(self):
        out = r.parse_table(T49, [["108/07/15", "1111", "甲", "20", "--", "", "息"]], "x", "TWT49U")
        self.assertIsNone(out[0]["ref_price"])


class ManualCsv(unittest.TestCase):
    """人工下載 CSV(cp950、表頭前有標題列、="代號")。"""

    def test_cp950_csv_with_title_lines(self):
        body = ('"除權除息計算結果表"\n"資料日期:108/07/15"\n' + ",".join(TPX) + '\n'
                '"108/07/15","=""5555""","乙","22","20","除息",""\n"共1筆"\n')
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "exDailyQ_2019.csv")
            with open(p, "wb") as f:
                f.write(body.encode("cp950"))
            fields, data = r._read_table_file(p)
        out = r.parse_table(fields, data, "x", "exDailyQ")
        self.assertEqual([(e["symbol"], e["ref_price"]) for e in out], [("5555", 20.0)])


class Merge(unittest.TestCase):
    def test_duplicate_applied_once(self):
        e = ev("2020-01-03", "除息", 100.0, 90.0)
        m = r.merge_events([e, dict(e)])
        self.assertAlmostEqual(m[("1111", "2020-01-03")]["factor"], 0.9)

    def test_reduction_and_exdiv_same_day_chain_once(self):
        m = r.merge_events([ev("2020-01-03", "除息", 200.0, 180.0),
                            ev("2020-01-03", "減資", 100.0, 200.0, None, "TWTAUU")])
        x = m[("1111", "2020-01-03")]
        self.assertAlmostEqual(x["factor"], 1.8)
        self.assertEqual((x["prev_close"], x["ref_price"], x["kind"]), (100.0, 180.0, "減資+除息"))
        self.assertIsNone(x["shares"])

    def test_same_day_same_ref_from_two_tables_once(self):
        m = r.merge_events([ev("2020-01-03", "除權", 100.0, 80.0, 1.25),
                            ev("2020-01-03", "減資", 100.0, 80.0, None, "TWTAUU")])
        self.assertAlmostEqual(m[("1111", "2020-01-03")]["factor"], 0.8)

    def test_conflict_is_unavailable(self):
        m = r.merge_events([ev("2020-01-03", "除息", 100.0, 90.0), ev("2020-01-03", "減資", 100.0, 150.0)])
        self.assertIsNone(m[("1111", "2020-01-03")]["factor"])


class Adjust(unittest.TestCase):
    def test_official_factor_prices_and_volume(self):
        rows = raw([("2020-01-02", "100"), ("2020-01-03", "50")])
        out, why = r.adjust_symbol(rows, r.merge_events([ev("2020-01-03", "面額變更", 100.0, 50.0, 2.0)]), True)
        self.assertEqual((out[0]["adj_close"], out[0]["adj_volume"], out[0]["event"]), ("50", "2000", ""))
        self.assertEqual((out[1]["adj_close"], out[1]["event"], why), ("50", "面額變更", []))

    def test_unknown_shares_blanks_volume_only(self):
        rows = raw([("2020-01-02", "10"), ("2020-01-03", "20")])
        out, _ = r.adjust_symbol(rows, r.merge_events([ev("2020-01-03", "減資", 10.0, 20.0, None)]), True)
        self.assertEqual((out[0]["adj_close"], out[0]["adj_volume"], out[1]["adj_volume"]), ("20", "", "1000"))

    def test_unexplained_jump_blocks_earlier_rows(self):
        rows = raw([(f"2020-01-{d:02d}", c) for d, c in
                    [(2, "10"), (3, "10"), (6, "10"), (7, "10"), (8, "10"), (9, "20")]])
        out, why = r.adjust_symbol(rows, {}, True)
        self.assertEqual([x["adj_status"] for x in out], ["unavailable"] * 5 + ["ok"])
        self.assertIn("2020-01-09", why[0])

    def test_prev_close_mismatch_is_unavailable(self):
        rows = raw([("2020-01-02", "100"), ("2020-01-03", "90")])
        out, why = r.adjust_symbol(rows, r.merge_events([ev("2020-01-03", "除息", 120.0, 110.0)]), True)
        self.assertEqual(out[0]["adj_status"], "unavailable")
        self.assertIn("前收不符", why[0])

    def test_official_prev_used_when_previous_day_not_traded(self):
        rows = raw([("2020-01-01", "100"), ("2020-01-02", ""), ("2020-01-03", "99")])
        out, why = r.adjust_symbol(rows, r.merge_events([ev("2020-01-03", "除息", 110.0, 99.0)]), True)
        self.assertEqual((out[0]["adj_close"], why), ("90", []))

    def test_market_table_missing_means_unavailable(self):
        out, why = r.adjust_symbol(raw([("2020-01-02", "10")]), {}, False)
        self.assertEqual((out[0]["adj_status"], out[0]["adj_close"]), ("unavailable", ""))


class EndToEnd(unittest.TestCase):
    """官方檔到位即一鍵納入。"""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.data, self.out = os.path.join(t.name, "r48"), os.path.join(t.name, "r49")
        for d in ("raw", "universe", "adjusted", "actions"):
            os.makedirs(os.path.join(self.data, d))
        rows = raw([("2019-07-12", "100"), ("2019-07-15", "95")])
        r.ca.write_csv(os.path.join(self.data, "raw", "1111.csv"), rows, list(rows[0]))
        r.ca.write_csv(os.path.join(self.data, "universe", "actions_extra.csv"),
                       [dict(zip(r.ACT_FIELDS, ["1111", "2019-07-15", "cash_div", "5", "", "95", "", "m", "verified"]))],
                       r.ACT_FIELDS)
        r.ca.write_csv(os.path.join(self.data, "universe", "unexplained_jumps.csv"), [],
                       "symbol prev_date date prev_close close ratio".split())

    def put_twse(self, years=range(2019, 2027)):
        d = os.path.join(self.out, "official", "twse_actions")
        os.makedirs(d, exist_ok=True)
        for y in years:
            for name, fields in (("TWT49U", T49), ("TWTAUU", TAU), ("TWTB8U", TB8)):
                data = [["108/07/15", "1111", "甲", "100", "95", "5", "息"]] if (name, y) == ("TWT49U", 2019) else []
                if name == "TWT49U" and not data:
                    data = [[f"{y - 1911}/04/20", "9999", "丙", "10", "9", "1", "息"]]
                with open(os.path.join(d, f"{name}_{y}.json"), "w", encoding="utf-8") as f:
                    json.dump({"stat": "OK", "fields": fields, "data": data}, f)

    def level(self):
        with open(os.path.join(self.out, "actions", "coverage.csv"), encoding="utf-8") as f:
            return {x["symbol"]: x for x in csv.DictReader(f)}["1111"]

    def reconcile(self):
        return [x["result"] for x in r.ca.read_csv(os.path.join(self.out, "actions", "reconcile.csv"))]

    def test_without_official_unavailable(self):
        r.run(self.data, self.out)
        self.assertEqual(self.level()["level"], "unavailable")
        self.assertEqual(self.reconcile(), ["官方未取得"])

    def test_incomplete_years_still_unavailable(self):
        self.put_twse(range(2019, 2026))
        r.run(self.data, self.out)
        self.assertEqual(self.level()["level"], "unavailable")

    def test_complete_official_becomes_full(self):
        self.put_twse()
        r.run(self.data, self.out)
        x = self.level()
        self.assertEqual((x["level"], len(x["raw_sha256"]), len(x["adjusted_sha256"])), ("full", 64, 64))
        self.assertEqual(self.reconcile(), ["一致"])
        adj = r.ca.read_csv(os.path.join(self.out, "adjusted", "1111.csv"))
        self.assertEqual(adj[0]["adj_close"], "95")


if __name__ == "__main__":
    unittest.main()
