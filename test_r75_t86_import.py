"""Execute the real upload function with SQLite and a captured cloud writer."""
import ast
import io
import re
import sqlite3
import threading
import types
import unittest
from pathlib import Path
import pandas as pd

def load_functions(path, names, namespace):
    tree = ast.parse(Path(path).read_text())
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), path, "exec"), namespace)

class UploadTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("CREATE TABLE inst_holding(date TEXT,symbol TEXT,foreign_buy INTEGER,trust_buy INTEGER,dealer_buy INTEGER,margin REAL,big_holder REAL,big_holder_date TEXT,UNIQUE(date,symbol))")
        self.db.execute("INSERT INTO inst_holding VALUES('2026-12-24','2330',7,8,9,NULL,0,'')")
        self.db.commit()
        self.cloud = []
        self.messages = []
        stub = types.SimpleNamespace(warning=self.messages.append,toast=lambda *a,**k:None,rerun=lambda:None)
        self.ns = dict(pd=pd, io=io, re=re, st=stub, is_admin=lambda:True,
                       safe_float=lambda x:float(x), get_last_trading_date=lambda:"2026-12-24",
                       DB_LOCK=threading.Lock(), SQLITE_CONN=self.db,
                       sb_upsert_inst_holding=lambda rows:self.cloud.extend(rows))
        load_functions("dashangdao_helpers.py", {"_pick_col","t86_net_columns","t86_import_rows"}, self.ns)
        load_functions("dashangdao.py", {"process_twse_csv"}, self.ns)
    def upload(self, headers, rows, date="115年12月24日"):
        import csv
        f=io.StringIO()
        f.write(date+" 三大法人買賣超日報\n")
        w=csv.writer(f); w.writerow(headers); w.writerows(rows)
        self.ns["process_twse_csv"]([io.BytesIO(f.getvalue().encode("big5"))])
    def assert_rejected(self, headers, rows, date="115年12月24日"):
        self.upload(headers, rows, date)
        self.assertEqual(self.db.execute("SELECT foreign_buy,trust_buy,dealer_buy FROM inst_holding").fetchall(),[(7,8,9)])
        self.assertEqual(self.cloud,[])
        self.assertTrue(self.messages)
    def test_non_admin_cannot_write(self):
        self.ns["is_admin"] = lambda:False
        self.upload(H,[["2330",1000,2000,3000]])
        self.assertEqual(self.cloud,[])
        self.assertEqual(self.db.execute("SELECT foreign_buy FROM inst_holding").fetchall(),[(7,)])
    def test_modern_header(self):
        headers=[H[0],"外陸資買賣超股數(不含外資自營商)",H[2],H[3],
                 "外資自營商買賣超股數","自營商買賣超股數(避險)"]
        self.upload(headers,[["2330",1000,2000,3000,9000,8000]])
        self.assertEqual(self.cloud[0]["dealer_buy"],3)
    def test_ambiguous_header(self):
        self.assert_rejected(H+["投信買賣超"],[["2330",1000,2000,3000,4000]])
    def test_missing_columns(self):
        self.assert_rejected(["證券代號","外資買賣超股數"],[["2330",1000]])
    def test_partial_dealer(self):
        self.assert_rejected(H[:-1]+["自營商買賣超股數(自行買賣)"],[["2330",1000,2000,3000]])
    def test_missing_date(self):
        self.assert_rejected(H,[["2330",1000,2000,3000]],"三大法人")
    def test_invalid_date(self):
        self.assert_rejected(H,[["2330",1000,2000,3000]],"115年2月30日")
    def test_bad_values_are_atomic(self):
        for value in ["","--","NaN","inf","1.5","oops"]:
            with self.subTest(value=value):
                self.assert_rejected(H,[["2330",1000,2000,3000],["2317",value,2000,3000]])
    def test_duplicate_header(self):
        self.assert_rejected(H+[H[-1]],[["2330",1000,2000,3000,4000]])
    def test_duplicate_symbol(self):
        self.assert_rejected(H,[["2330",1000,2000,3000],["2330",4000,5000,6000]])
    def test_valid_zero_negative_and_rerun(self):
        rows=[["2330","-2,001",0,3500],["2317",1000,2000,-3000]]
        self.upload(H,rows); self.upload(H,rows)
        self.assertEqual(self.db.execute("SELECT symbol,foreign_buy,trust_buy,dealer_buy FROM inst_holding ORDER BY symbol").fetchall(),[("2317",1,2,-3),("2330",-2,0,3)])
        self.assertEqual(len(self.cloud),4)
        self.assertFalse(self.messages)
H=["證券代號","外資買賣超股數","投信買賣超股數","自營商買賣超股數"]
if __name__=="__main__": unittest.main()
