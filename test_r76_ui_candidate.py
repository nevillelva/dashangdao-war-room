#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""【R76-C】隔離候選版：合成資料庫的查詢語意、資料內容、環境清理與斷網。不需 streamlit。python3 test_r76_ui_candidate.py"""
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

import candidate_db as C
import start_candidate as SC


class Db(unittest.TestCase):
    def setUp(self):
        self.db = C.Client({"t": [{"id": i, "s": "a" if i % 2 else "b", "d": f"2026-01-{i:02d}", "j": {"x": {"y": i}, "z": "字"}} for i in range(1, 31)]})

    def q(self, *a):
        return self.db.table("t").select(*a or ("*",))

    def test_filters_order_paging(self):
        self.assertEqual(len(self.q().eq("s", "a").execute().data), 15)
        self.assertEqual([r["id"] for r in self.q().gte("d", "2026-01-28").order("d", desc=True).execute().data], [30, 29, 28])
        self.assertEqual([r["id"] for r in self.q().in_("id", [3, 5]).neq("id", 5).execute().data], [3])
        self.assertEqual([r["id"] for r in self.q().order("id").range(10, 11).execute().data], [11, 12])
        self.assertEqual(len(self.q().order("id").limit(4).execute().data), 4)
        self.assertEqual([r["id"] for r in self.q().order("s").order("id", desc=True).limit(2).execute().data], [29, 27])

    def test_json_alias_projection(self):
        r = self.q("id,lbl:j->>z,obj:j->x,miss:j->nope").eq("id", 7).execute().data[0]
        self.assertEqual(r, {"id": 7, "lbl": "字", "obj": {"y": 7}, "miss": None})

    def test_writes_stay_in_memory_and_upsert_replaces(self):
        t = self.db.table("t")
        t.upsert({"id": 1, "s": "z"}, on_conflict="id").execute()
        self.assertEqual(self.q("s,d").eq("id", 1).execute().data, [{"s": "z", "d": "2026-01-01"}])
        t.insert({"s": "n"}).execute()
        self.assertEqual(len(self.q().execute().data), 31)
        t.update({"s": "u"}).eq("id", 2).execute()
        t.delete().eq("id", 3).execute()
        self.assertEqual((self.q().eq("id", 2).execute().data[0]["s"], self.q().eq("id", 3).execute().data), ("u", []))

    def test_result_rows_are_copies(self):
        self.q().eq("id", 1).execute().data[0]["j"]["x"]["y"] = 99
        self.assertEqual(self.q().eq("id", 1).execute().data[0]["j"]["x"]["y"], 1)

    def test_failed_table_raises(self):
        self.db.fail.add("t")
        with self.assertRaises(ConnectionError):
            self.q().execute()


class Seed(unittest.TestCase):
    def test_every_scenario_builds_and_is_labelled_synthetic(self):
        for s in C.SCENARIOS:
            db = C.build(s)
            self.assertIn("合成私人", json.dumps(db.tables, ensure_ascii=False))
            self.assertNotIn("哨兵", json.dumps(db.tables, ensure_ascii=False))

    def test_gap_scenario_has_no_listed_inst_on_latest_day(self):
        t = C.build("gap").tables
        last = max(r["trade_date"] for r in t["twse_market_snapshot"])
        self.assertFalse([r for r in t["inst_holding"] if r["date"] == last])
        self.assertEqual(len({r["date"] for r in t["inst_holding"]}), len({r["trade_date"] for r in t["twse_market_snapshot"]}) - 1)
        self.assertTrue([r for r in C.build("normal").tables["inst_holding"] if r["date"] == last])

    @unittest.skipUnless(importlib.util.find_spec("data_status"), "資料狀態模組由另一分支提供，整合後才測")
    def test_status_module_on_synthetic_data(self):
        import datetime as dt
        import data_status
        import ui_status
        days = ui_status.recent_days(dt.datetime.now(dt.timezone(dt.timedelta(hours=8))))
        with unittest.mock.patch.object(data_status, "MIN_UNIVERSE", len(C.SYMBOLS)):
            got = {s: ui_status.fetch_data_status(C.build(s), days) for s in C.SCENARIOS}
        self.assertEqual([r["status"] for r in got["normal"][1]], ["complete"] * 3)
        self.assertEqual((got["gap"][1][0]["status"], got["gap"][1][0]["blocks_signal"], got["gap"][1][1]["status"]), ("missing", True, "complete"))
        self.assertTrue(got["fail"][0].startswith("error:"))
        self.assertEqual({r["status"] for r in got["empty"][1]}, {"unknown"})

    def test_pe_cases_cover_every_state(self):
        import pandas as pd
        import pe_quality
        got = {pe_quality.describe_pe_history(pd.DataFrame(rows) if rows else None)["status"] for rows in (C.pe_rows(s) for s in C.SYMBOLS)}
        self.assertEqual(got, {"usable", "missing", "non_positive", "ambiguous"})

    def test_empty_and_fail(self):
        self.assertEqual(C.build("empty").tables["user_state"], [])
        self.assertIn("user_state", C.build("fail").fail)


class Isolation(unittest.TestCase):
    def test_env_drops_real_credentials(self):
        e = SC.child_env({"PATH": "/bin", "SUPABASE_URL": "x", "SUPABASE_KEY": "y", "FINMIND_TOKEN": "z", "GH_TOKEN": "t", "TELEGRAM_CHAT_ID": "1",
                          "HOME": "/h", "HTTPS_PROXY": "http://p"}, "/w", "normal", "abc", False)
        self.assertEqual([k for k in e if k in ("SUPABASE_URL", "SUPABASE_KEY", "FINMIND_TOKEN", "GH_TOKEN", "TELEGRAM_CHAT_ID", "HTTPS_PROXY")], [])
        self.assertEqual(e["HOME"], "/w")
        self.assertNotIn("WARROOM_PE_STRICT", e)
        self.assertEqual(SC.child_env({}, "/w", "normal", "abc", True)["WARROOM_PE_STRICT"], "1")

    def test_outside_network_is_blocked_and_loopback_works(self):
        code = ("import candidate_db as C,socket\nC.block_network()\n"
                "s=socket.create_server(('127.0.0.1',0)); c=socket.create_connection(s.getsockname()); c.close()\n"
                "for f in (lambda: socket.create_connection(('192.0.2.1',80),1), lambda: socket.getaddrinfo('example.com',443),"
                " lambda: socket.socket().connect_ex(('192.0.2.1',80)), lambda: socket.socket(socket.AF_INET,socket.SOCK_DGRAM).sendto(b'x',('192.0.2.1',53))):\n"
                "    try: f()\n    except ConnectionError: continue\n    raise SystemExit('沒擋住')\nprint('ok')")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=os.path.dirname(os.path.abspath(__file__)))
        self.assertEqual(r.stdout.strip(), "ok", r.stderr)

    def test_workdir_has_no_secrets_or_local_data_and_random_pins(self):
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(src, ".streamlit")); os.makedirs(os.path.join(src, ".git"))
            for f in (".streamlit/secrets.toml", "54088_database.json", "x.db", ".env", "app.py", ".git/config"):
                open(os.path.join(src, f), "w").write("REAL")
            a = SC.prepare(src, os.path.join(d, "a"))
            b = SC.prepare(src, os.path.join(d, "b"))
            self.assertNotEqual(a, b)
            self.assertEqual(sorted(os.listdir(os.path.join(d, "a"))), [".streamlit", "app.py"])
            text = open(os.path.join(d, "a", ".streamlit", "secrets.toml")).read()
            self.assertNotIn("REAL", text)
            self.assertIn(a["admin"], text)
            self.assertIn(".invalid", text)


if __name__ == "__main__":
    unittest.main()
