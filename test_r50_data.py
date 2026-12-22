"""R50 代理A:資料收尾測試(合成資料,不連網、不依賴本機固定路徑)。"""
import json
import os
import tempfile
import unittest

import restore_r50 as r50

F49 = ["資料日期", "股票代號", "股票名稱", "除權息前收盤價", "除權息參考價", "權值+息值", "權/息",
       "漲停價格", "跌停價格", "開盤競價基準", "減除股利參考價"]
ROW = ["108年07月01日", "1101", "台泥", "20.00", "19.00", "1.0", "息", "20.90", "17.10", "19.00", "19.00"]


def put(root, market, table, year, body, ext=".json"):
    d = os.path.join(root, "official", r50.r49.TABLES[market][0])
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, f"{table}_{year}{ext}"), "w", encoding="utf-8") as f:
        f.write(body if isinstance(body, str) else json.dumps(body, ensure_ascii=False))


def doc(table="TWT49U", year=2019, end=None, data=None):
    end = end or ("20260430" if year == 2026 else f"{year}1231")
    name = {"TWT49U": "除權除息計算結果表", "TWTAUU": "股票減資恢復買賣參考價格",
            "TWTB8U": "變更股票面額恢復買賣參考價格"}[table]
    return {"stat": "OK", "title": name, "strDate": f"{year}0101", "endDate": end,
            "fields": F49, "data": [ROW] if data is None else data}


def status(root, market="TWSE", table="TWT49U", year=2019):
    return next(s for s in r50.audit(root, market) if (s["table"], s["year"]) == (table, year))


class Audit(unittest.TestCase):
    def test_full_year_accepted(self):
        with tempfile.TemporaryDirectory() as t:
            put(t, "TWSE", "TWT49U", 2019, doc())
            self.assertEqual(status(t)["status"], "valid")

    def test_partial_year_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            put(t, "TWSE", "TWT49U", 2019, doc(end="20190630"))
            s = status(t)
            self.assertEqual(s["status"], "invalid")
            self.assertIn("未涵蓋", s["detail"])
            _, problems = r50.load_official_strict(t, "TWSE")
            self.assertTrue(any("TWT49U_2019" in p and "未涵蓋" in p for p in problems))

    def test_no_range_metadata_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            d = doc()
            del d["strDate"], d["endDate"]
            put(t, "TWSE", "TWT49U", 2019, d)
            self.assertEqual(status(t)["status"], "invalid")

    def test_conflicting_range_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            d = doc()
            d["title"] = "108年01月01日 至 108年03月31日 除權除息計算結果表"
            put(t, "TWSE", "TWT49U", 2019, d)
            self.assertEqual(status(t)["status"], "invalid")

    def test_empty_table_needs_official_response(self):
        with tempfile.TemporaryDirectory() as t:
            d = {"stat": "OK", "title": "變更股票面額恢復買賣參考價格", "fields": F49, "data": [],
                 "params": {"startDate": "20190101", "endDate": "20191231", "action": "TWTB8U"}}
            put(t, "TWSE", "TWTB8U", 2019, d)
            s = status(t, table="TWTB8U")
            self.assertEqual((s["status"], s["rows"]), ("valid", 0))
            put(t, "TWSE", "TWTB8U", 2019, {"data": [], "fields": F49})
            self.assertEqual(status(t, table="TWTB8U")["status"], "invalid")

    def test_wrong_report_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            put(t, "TWSE", "TWTAUU", 2019, doc("TWT49U"))
            self.assertEqual(status(t, table="TWTAUU")["status"], "invalid")

    def test_unknown_tpex_columns_fail_even_if_empty(self):
        with tempfile.TemporaryDirectory() as t:
            d = {"stat": "ok", "strDate": "20190101", "endDate": "20191231", "fields": ["甲", "乙"], "data": []}
            put(t, "TPEx", "revivt", 2019, d)
            s = status(t, "TPEx", "revivt")
            self.assertEqual(s["status"], "invalid")
            self.assertIn("欄位不認得", s["detail"])

    def test_all_missing(self):
        with tempfile.TemporaryDirectory() as t:
            st = r50.audit(t, "TPEx")
            self.assertEqual(len(st), 24)
            self.assertTrue(all(s["status"] == "missing" for s in st))


class Listing(unittest.TestCase):
    cal = ["2019-01-02", "2019-01-03", "2024-10-01", "2024-10-04", "2024-10-07"]

    def kind(self, listed, first, tpex=None):
        return r50.classify_listing("9999", listed, first, tpex, self.cal)[0]

    def test_ipo_after_holiday(self):
        self.assertEqual(self.kind("2024-10-02", "2024-10-04"), "ipo")

    def test_transfer(self):
        self.assertEqual(self.kind("2024-10-04", "2019-01-02", tpex="2019-01-02"), "transfer")

    def test_first_row_alone_is_not_ipo(self):
        self.assertEqual(self.kind("", "2024-10-04"), "unknown")
        self.assertEqual(self.kind("2024-10-01", "2024-10-07"), "unknown")
        self.assertEqual(self.kind("1994-09-05", "2019-01-02"), "unknown")

    def test_etf_unknown(self):
        self.assertEqual(r50.classify_listing("0050", "2024-10-04", "2024-10-04", None, self.cal)[0], "unknown")


class Capital(unittest.TestCase):
    def test_cash_dividend_official(self):
        r = r50.official_event("TWT49U", F49, ROW, "x.json")
        self.assertEqual((r["event_type"], r["cash_per_share"], r["evidence"], r["open_basis"]),
                         ("cash_div", "1", "official", "19.00"))

    def test_rights_without_detail_is_unknown(self):
        row = list(ROW)
        row[6] = "權"
        r = r50.official_event("TWT49U", F49, row, "x.json")
        self.assertEqual(r["evidence"], "unknown")
        self.assertIn("認購價", r["missing"])


if __name__ == "__main__":
    unittest.main()
