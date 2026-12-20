"""R42 測試：TWSE TWT85U 官方原始樣本（GPT official sample）接入。

只連 127.0.0.1 測試伺服器；不連真實站台、正式 DB、Storage 或券商。
此樣本是 GPT 獨立自官方端點取得的當日快照（裸 JSON list），不是 Claude live fetch；
只證明 parser／schema 可解析，不具 PIT 歷史，不可作回測 universe。
"""
import contextlib, csv, datetime as dt, hashlib, io, json, os, shutil, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fetch_tw_market_public_data as T  # noqa: E402
from test_fetch_tw_market_public_data import Base, _rb, _rj, _wb  # noqa: E402

D = dt.date
FX = os.path.join(HERE, "fixtures")
FX_TWT = os.path.join(FX, "gpt_r42_twse_twt85u_official_sample.json")
SHA_TWT = "8d197f0c2828eb7e10602dc1e40faa0adf499754d96a6e2d899348dfad6b945e"
LEN_TWT = 633
URL_TWT = "https://openapi.twse.com.tw/v1/exchangeReport/TWT85U"
SID = "twse_altered_trading"
STG = "altered_trading_events_staging.csv"
KEY = "2026-12-19"
EXPECT_ORDER = ["1213", "1538", "2321", "2424", "3593", "4943", "6225", "8101", "9110"]
PERIODIC = {"3593", "4943"}
ALTERED = {"1213", "1538", "2321", "2424", "6225", "8101", "9110"}


def clock_1219():  # 固定為 2026-12-19 台北時間，讓 snapshot 鍵可重現
    return dt.datetime(2026, 12, 19, 2, 0, tzinfo=dt.timezone.utc)


def sha(b): return hashlib.sha256(b).hexdigest()


def jb(o): return json.dumps(o, ensure_ascii=False).encode("utf-8")


def raw_records():
    return json.loads(_rb(FX_TWT).decode("utf-8"))


def read_csv(p):
    with open(p, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def tree(d):
    out = []
    for root, _ds, fs in os.walk(d):
        for n in fs:
            out.append(os.path.relpath(os.path.join(root, n), d))
    return sorted(out)


class R42_01_FixtureBytes(unittest.TestCase):
    def test_sha256_pinned(self):
        self.assertEqual(sha(_rb(FX_TWT)), SHA_TWT)

    def test_length_633(self):
        self.assertEqual(len(_rb(FX_TWT)), LEN_TWT)
        self.assertEqual(os.path.getsize(FX_TWT), LEN_TWT)

    def test_bare_json_list_not_fixture_envelope(self):
        j = raw_records()
        self.assertIsInstance(j, list); self.assertEqual(len(j), 9)
        for rec in j:
            self.assertEqual(list(rec), ["Code", "Name", "PeriodicCallAuctionTrading"])
        with self.assertRaises(T.DataInvalid):  # 裸 list 不走 load_fixture 信封路徑
            T.load_fixture(FX_TWT, SID)

    def test_provenance_md_lists_sample(self):
        with open(os.path.join(FX, "PROVENANCE.md"), encoding="utf-8") as fh:
            t = fh.read()
        self.assertIn("gpt_r42_twse_twt85u_official_sample.json", t)
        self.assertIn(SHA_TWT, t); self.assertIn(URL_TWT, t); self.assertIn("633", t)
        self.assertIn("GPT official sample", t); self.assertIn("SOURCE_BLOCKED", t)


class R42_02_ParserOnOfficialBytes(unittest.TestCase):
    def setUp(self):
        self.outcome, self.rows = T.SOURCES[SID].parser(_rb(FX_TWT), KEY)

    def test_outcome_data_all_9_rows(self):
        self.assertEqual(self.outcome, "DATA"); self.assertEqual(len(self.rows), 9)

    def test_trading_methods(self):
        by = {r["symbol"]: r["trading_method"] for r in self.rows}
        for s in PERIODIC: self.assertEqual(by[s], "PERIODIC_CALL_AUCTION", s)
        for s in ALTERED: self.assertEqual(by[s], "ALTERED_TRADING_METHOD", s)
        self.assertEqual(sum(1 for r in self.rows if r["trading_method"] == "PERIODIC_CALL_AUCTION"), 2)
        self.assertEqual(sum(1 for r in self.rows if r["trading_method"] == "ALTERED_TRADING_METHOD"), 7)

    def test_symbols_are_str_and_exactly_raw_code(self):
        raw = [rec["Code"] for rec in raw_records()]
        self.assertEqual([r["symbol"] for r in self.rows], raw)
        for r in self.rows: self.assertIsInstance(r["symbol"], str)

    def test_row_order_preserved(self):
        self.assertEqual([r["symbol"] for r in self.rows], EXPECT_ORDER)

    def test_event_type_market_and_no_dates(self):
        for r in self.rows:
            self.assertEqual(r["event_type"], "ALTERED_TRADING"); self.assertEqual(r["market"], "TWSE")
            self.assertEqual((r["effective_from"], r["effective_to"], r["announcement_date"]), ("", "", ""))
            self.assertEqual(r["observed_date"], KEY)
            self.assertEqual(r["source_fields"], "Code|Name|PeriodicCallAuctionTrading")

    def test_leading_zero_code_kept_as_string(self):  # 同一 parser，前導零代號（合成單列，非官方樣本）不得掉零
        o, rows = T.SOURCES[SID].parser(jb([{"Code": "00679B", "Name": "x", "PeriodicCallAuctionTrading": "  "},
                                            {"Code": "0050", "Name": "y", "PeriodicCallAuctionTrading": "**"}]), KEY)
        self.assertEqual([r["symbol"] for r in rows], ["00679B", "0050"])


class R42_03_VerificationLevel(unittest.TestCase):
    def test_level_and_flags(self):
        s = T.SOURCES[SID]
        self.assertEqual(s.verification, "SCHEMA_VERIFIED_BY_OFFICIAL_SAMPLE")
        self.assertIs(s.endpoint_verified_live, False)
        self.assertIs(s.snapshot_only, True)
        self.assertEqual(s.url, URL_TWT)
        self.assertIn("8d197f0c", s.note); self.assertIn("403", s.note); self.assertIn("endpoint_verified_live=False", s.note)

    def test_no_source_claims_live_verified(self):
        for sid, s in T.SOURCES.items():
            self.assertIs(s.endpoint_verified_live, False, sid)
            self.assertIn(s.verification, ("UNVERIFIED_LIVE", "SCHEMA_VERIFIED_BY_OFFICIAL_SAMPLE"), sid)

    def test_tpex_altered_trading_still_unverified_live(self):
        self.assertEqual(T.SOURCES["tpex_altered_trading"].verification, "UNVERIFIED_LIVE")


class R42_04_ImportOfficial(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.d = self.tmp.name
        self.out = os.path.join(self.d, "out")
        self.inp = os.path.join(self.d, "in", "TWT85U.json")
        os.makedirs(os.path.dirname(self.inp))
        shutil.copyfile(FX_TWT, self.inp)
        self.assertEqual(sha(_rb(self.inp)), SHA_TWT)

    def tearDown(self): self.tmp.cleanup()

    def imp(self, path=None, h=SHA_TWT):
        return T.import_official(SID, path or self.inp, self.out, expected_sha256=h, clock=clock_1219)

    def test_import_ok_9_rows_published_incomplete(self):
        code, rep = self.imp()
        self.assertEqual(code, 0); self.assertIs(rep["published"], True); self.assertEqual(rep["rows"], 9)
        self.assertEqual(rep["sha256"], SHA_TWT); self.assertEqual(rep["provenance"], "SHA256_MATCHES_REFERENCE")
        self.assertEqual(rep["key"], KEY); self.assertIs(rep["group"]["complete"], False)
        rr = _rj(os.path.join(self.out, f"import_report_{SID}.json"))
        self.assertEqual((rr["exit_code"], rr["published"], rr["rows"]), (0, True, 9))

    def test_staging_csv_9_rows_complete_false_is_pit_false(self):
        self.imp()
        rows = read_csv(os.path.join(self.out, "staging", STG))
        self.assertEqual(len(rows), 9)
        self.assertEqual({r["complete"] for r in rows}, {"false"}); self.assertEqual({r["is_pit"] for r in rows}, {"false"})
        self.assertEqual({r["research_eligibility"] for r in rows}, {"BLOCKED"})
        self.assertEqual({r["source_sha256"] for r in rows}, {SHA_TWT})
        self.assertEqual([r["symbol"] for r in rows], EXPECT_ORDER)
        by = {r["symbol"]: r["trading_method"] for r in rows}
        self.assertEqual({s for s, m in by.items() if m == "PERIODIC_CALL_AUCTION"}, PERIODIC)

    def test_staging_meta(self):
        self.imp()
        m = _rj(os.path.join(self.out, "staging", STG + ".meta.json"))
        self.assertIs(m["complete"], False); self.assertIs(m["is_pit"], False); self.assertEqual(m["research_eligibility"], "BLOCKED")
        self.assertEqual(m["symbol_dtype"], "string"); self.assertIs(m["synthetic"], False)
        self.assertEqual(m["sources"][SID]["verification"], "SCHEMA_VERIFIED_BY_OFFICIAL_SAMPLE")
        self.assertIs(m["sources"][SID]["endpoint_verified_live"], False)

    def test_raw_meta(self):
        self.imp()
        rd = os.path.join(self.out, "raw", SID)
        self.assertEqual(sorted(os.listdir(rd)), [f"{KEY}.meta.json", f"{KEY}.raw"])
        self.assertEqual(_rb(os.path.join(rd, f"{KEY}.raw")), _rb(FX_TWT))  # 原始位元組保存
        m = _rj(os.path.join(rd, f"{KEY}.meta.json"))
        self.assertEqual(m["retrieved_via"], "offline-import")
        self.assertEqual(m["import_provenance"], "SHA256_MATCHES_REFERENCE")
        self.assertIs(m["complete_flag"], False)
        self.assertIs(m["endpoint_verified_live"], False)
        self.assertEqual(m["sha256"], SHA_TWT); self.assertEqual(m["bytes"], LEN_TWT)
        self.assertIsNone(m["http_status"])  # 沒有 HTTP 回應：不是 live fetch

    def test_cli_main_import_official(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = T.main(["import-official", "--source", SID, "--input", self.inp, "--out", self.out, "--sha256", SHA_TWT])
        self.assertEqual(code, 0); self.assertIn("published=True", buf.getvalue())


class R42_05_WrongHashRejected(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.out = os.path.join(self.tmp.name, "out")

    def tearDown(self): self.tmp.cleanup()

    def assert_rejected(self, code, rep):
        self.assertEqual(code, 3); self.assertIs(rep["published"], False)
        self.assertTrue(rep["error"].startswith("REJECTED: SHA256_MISMATCH"), rep["error"])
        self.assertFalse(os.path.exists(os.path.join(self.out, "staging")))
        self.assertFalse(os.path.exists(os.path.join(self.out, "raw")))
        self.assertEqual(tree(self.out), [f"import_report_{SID}.json"])  # 只有拒收報告

    def test_wrong_hash(self):
        self.assert_rejected(*T.import_official(SID, FX_TWT, self.out, expected_sha256="0" * 64, clock=clock_1219))

    def test_one_char_off_hash(self):
        bad = SHA_TWT[:-1] + ("f" if SHA_TWT[-1] != "f" else "e")
        self.assert_rejected(*T.import_official(SID, FX_TWT, self.out, expected_sha256=bad, clock=clock_1219))

    def test_tampered_bytes_with_original_hash(self):
        p = os.path.join(self.tmp.name, "tampered.json")
        _wb(p, _rb(FX_TWT).replace(b'"3593"', b'"3594"'))
        self.assert_rejected(*T.import_official(SID, p, self.out, expected_sha256=SHA_TWT, clock=clock_1219))


def _mutations():
    recs = raw_records()
    no_periodic = [{k: v for k, v in r.items() if k != "PeriodicCallAuctionTrading"} for r in recs]
    one_row_no_periodic = [dict(r) for r in recs]; del one_row_no_periodic[4]["PeriodicCallAuctionTrading"]
    code_renamed = [{("SecurityCode" if k == "Code" else k): v for k, v in r.items()} for r in recs]
    no_name = [{k: v for k, v in r.items() if k != "Name"} for r in recs]
    return {
        "missing_PeriodicCallAuctionTrading_all_rows": jb(no_periodic),
        "missing_PeriodicCallAuctionTrading_one_row": jb(one_row_no_periodic),
        "Code_renamed_SecurityCode": jb(code_renamed),
        "Name_missing": jb(no_name),
        "top_level_dict_wrapper": jb({"data": recs}),
        "top_level_fixture_envelope_records": jb({"source": URL_TWT, "retrieved_via": "x", "complete": False, "records": recs}),
        "rows_are_lists": jb([[r["Code"], r["Name"], r["PeriodicCallAuctionTrading"]] for r in recs]),
        "rows_are_strings": jb([r["Code"] for r in recs]),
        "html_error_page": b"<html><body>System Busy</body></html>",
    }


class R42_06_FormatChangeFailsClosed(unittest.TestCase):
    """每個情境都在臨時檔上測，且帶「該臨時檔」正確 SHA-256：擋下的是格式，不是 hash。"""

    def test_each_mutation_rejected_no_staging(self):
        for name, body in _mutations().items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as d:
                p = os.path.join(d, "in.json"); out = os.path.join(d, "out"); _wb(p, body)
                code, rep = T.import_official(SID, p, out, expected_sha256=sha(body), clock=clock_1219)
                self.assertNotEqual(code, 0, name); self.assertEqual(code, T.EXIT["DATA_INVALID"], name)
                self.assertIs(rep["published"], False, name)
                self.assertNotIn("SHA256_MISMATCH", rep.get("error", ""), name)
                self.assertTrue(rep["error"].startswith("INVALID:"), (name, rep["error"]))
                self.assertFalse(os.path.exists(os.path.join(out, "staging")), name)
                self.assertFalse(os.path.exists(os.path.join(out, "raw")), name)

    def test_each_mutation_rejected_by_parser_directly(self):
        P = T.SOURCES[SID].parser
        for name, body in _mutations().items():
            with self.subTest(name=name):
                with self.assertRaises(T.DataInvalid): P(body, KEY)


class R42_07_ExistingStagingNotOverwritten(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.out = os.path.join(self.tmp.name, "out")
        code, rep = T.import_official(SID, FX_TWT, self.out, expected_sha256=SHA_TWT, clock=clock_1219)
        self.assertEqual(code, 0)
        self.p = os.path.join(self.out, "staging", STG)
        self.snap = {q: (_rb(q), os.stat(q).st_mtime_ns) for q in (self.p, self.p + ".meta.json")}

    def tearDown(self): self.tmp.cleanup()

    def assert_unchanged(self):
        for q, (b, mt) in self.snap.items():
            self.assertEqual(_rb(q), b, q); self.assertEqual(os.stat(q).st_mtime_ns, mt, q)

    def test_wrong_hash_does_not_touch_existing(self):
        code, rep = T.import_official(SID, FX_TWT, self.out, expected_sha256="0" * 64, clock=clock_1219)
        self.assertEqual(code, 3); self.assertFalse(rep["published"]); self.assert_unchanged()

    def test_bad_format_does_not_touch_existing(self):
        for name, body in _mutations().items():
            with self.subTest(name=name):
                p = os.path.join(self.tmp.name, f"{name}.json"); _wb(p, body)
                code, rep = T.import_official(SID, p, self.out, expected_sha256=sha(body), clock=clock_1219)
                self.assertNotEqual(code, 0); self.assertFalse(rep["published"]); self.assert_unchanged()

    def test_empty_list_does_not_touch_existing(self):
        p = os.path.join(self.tmp.name, "empty.json"); _wb(p, b"[]")
        code, rep = T.import_official(SID, p, self.out, expected_sha256=sha(b"[]"), clock=clock_1219)
        self.assertEqual(code, 3); self.assertFalse(rep["published"]); self.assert_unchanged()


def blocked_403(path, q):
    if "TWT85U" in path:
        return 403, b"", 0
    return 404, b"", 0


class R42_08_LivePath403FailClosed(Base):
    def assert_blocked(self, code, rep):
        self.assertEqual(code, 2); self.assertEqual(rep["exit_name"], "SOURCE_BLOCKED")
        self.assertEqual(rep["source_results"], {SID: "SOURCE_BLOCKED"})
        self.assertTrue(any("TWT85U" in p for p, _q in self.srv.hits))  # 403 確實來自本機伺服器回應
        sr = rep["source_runs"][SID]
        self.assertEqual(sr["status"], "SOURCE_BLOCKED"); self.assertEqual(sr["keys_data"], [])
        self.assertIn("HTTP 403", sr["error"])
        g = rep["groups"]["altered_trading_events"]
        self.assertIs(g["published"], False); self.assertEqual(g["rows_seen"], 0)
        self.assertEqual(g["sources"][SID]["rows_parsed"], 0)
        self.assertIs(g["sources"][SID]["endpoint_verified_live"], False)
        self.assertEqual(g["sources"][SID]["verification"], "SCHEMA_VERIFIED_BY_OFFICIAL_SAMPLE")
        self.assertEqual(rep["pit_validation"]["altered_trading"]["rows"], 0)
        self.assertEqual(rep["overall_research_verdict"], "BLOCKED")
        self.assertFalse(os.path.exists(os.path.join(self.out, "raw", SID)))

    def test_403_source_blocked_zero_rows_no_staging(self):
        code, rep, f = self.run_t(blocked_403, [SID], retries=0)
        self.assert_blocked(code, rep)
        st = os.path.join(self.out, "staging")
        self.assertEqual(os.listdir(st) if os.path.isdir(st) else [], [])

    def test_403_does_not_overwrite_existing_staging(self):
        # 事先放好既有 staging（以官方樣本匯入產生），再移除 raw/ 以免 live 路徑 resume
        code0, _r = T.import_official(SID, FX_TWT, self.out, expected_sha256=SHA_TWT, clock=clock_1219)
        self.assertEqual(code0, 0)
        shutil.rmtree(os.path.join(self.out, "raw"))
        p = self.staging(STG)
        snap = {q: (_rb(q), os.stat(q).st_mtime_ns) for q in (p, p + ".meta.json")}
        code, rep, f = self.run_t(blocked_403, [SID], retries=2)
        self.assert_blocked(code, rep)
        self.assertEqual(len([h for h in self.srv.hits if "TWT85U" in h[0]]), 1)  # 403 不重試
        for q, (b, mt) in snap.items():
            self.assertEqual(_rb(q), b); self.assertEqual(os.stat(q).st_mtime_ns, mt)

    def test_offline_import_raw_is_not_reported_as_live_success(self):
        """R43 修補：同一 out 目錄先 import-official 再 live，離線 raw 不得被 live resume；必須真的送 HTTP。"""
        code0, imp = T.import_official(SID, FX_TWT, self.out, expected_sha256=SHA_TWT, clock=clock_1219)
        self.assertEqual(code0, 0); self.assertEqual(imp["rows"], 9)
        rawp = os.path.join(self.out, "raw", SID, KEY + ".raw"); metap = os.path.join(self.out, "raw", SID, KEY + ".meta.json")
        p = self.staging(STG)
        snap = {q: (_rb(q), os.stat(q).st_mtime_ns) for q in (rawp, metap, p, p + ".meta.json")}
        code, rep, f = self.run_t(blocked_403, [SID], retries=0)  # today=2026-12-19，與匯入鍵相同
        self.assertTrue(any("TWT85U" in q for q, _x in self.srv.hits))  # HTTP 確實被呼叫
        self.assertEqual(rep["source_results"][SID], "SOURCE_BLOCKED")
        sr = rep["source_runs"][SID]
        self.assertEqual((sr["status"], sr["keys_data"], sr["keys_resumed"]), ("SOURCE_BLOCKED", [], []))
        g = rep["groups"]["altered_trading_events"]
        self.assertEqual(g["sources"][SID]["rows_parsed"], 0); self.assertEqual(g["rows_seen"], 0)
        self.assertEqual(code, T.EXIT["SOURCE_BLOCKED"])
        for q, (b, mt) in snap.items():  # offline raw/meta 與既有 staging 位元組、mtime 皆不變
            self.assertEqual(_rb(q), b, q); self.assertEqual(os.stat(q).st_mtime_ns, mt, q)
        self.assertEqual(_rj(metap)["retrieved_via"], "offline-import")


class R43_01_CacheProvenance(Base):
    def setUp(self):
        super().setUp()
        self.src = T.SOURCES[SID]
        T.import_official(SID, FX_TWT, self.out, expected_sha256=SHA_TWT, clock=clock_1219)

    def test_live_resume_requires_http_provenance(self):
        self.assertIsNone(T.load_valid_raw(self.out, self.src, KEY, {}, require_via="http"))
        self.assertIsNotNone(T.load_valid_raw(self.out, self.src, KEY, {}, require_via="offline-import"))
        self.assertIsNotNone(T.load_valid_raw(self.out, self.src, KEY, {}))  # 預設（build_group／import 報告）仍可讀

    def test_import_report_and_staging_unchanged_by_design(self):
        rows = read_csv(self.staging(STG))
        self.assertEqual([r["symbol"] for r in rows], EXPECT_ORDER)
        self.assertEqual({r["complete"] for r in rows}, {"false"}); self.assertEqual({r["is_pit"] for r in rows}, {"false"})
        self.assertEqual(_rj(os.path.join(self.out, "import_report_%s.json" % SID))["rows"], 9)

    def test_legacy_meta_without_retrieved_via_treated_as_http(self):
        metap = os.path.join(self.out, "raw", SID, KEY + ".meta.json"); m = _rj(metap); del m["retrieved_via"]
        _wb(metap, jb(m))
        self.assertIsNotNone(T.load_valid_raw(self.out, self.src, KEY, {}, require_via="http"))

    def test_http_cache_still_resumes_without_request(self):
        shutil.rmtree(os.path.join(self.out, "raw"))
        def ok(p, q): return 200, _rb(FX_TWT), 0
        self.run_t(ok, [SID], retries=0)
        n = len(self.srv.hits); self.assertGreaterEqual(n, 1)
        self.assertEqual(_rj(os.path.join(self.out, "raw", SID, KEY + ".meta.json"))["retrieved_via"], "http")
        code, rep, f = self.run_t(ok, [SID], retries=0, srv=self.srv)
        self.assertEqual(len(self.srv.hits), n)  # 同為 http 的快取仍 resume
        self.assertEqual(rep["source_runs"][SID]["keys_resumed"], [KEY]); self.assertEqual(rep["source_results"][SID], "SUCCESS")

    def test_live_success_after_import_is_labelled_http(self):
        def ok(p, q): return 200, _rb(FX_TWT), 0
        code, rep, f = self.run_t(ok, [SID], retries=0)
        self.assertGreaterEqual(len(self.srv.hits), 1)  # 沒有走離線快取
        self.assertEqual(rep["source_runs"][SID]["keys_resumed"], [])
        self.assertEqual(_rj(os.path.join(self.out, "raw", SID, KEY + ".meta.json"))["retrieved_via"], "http")

    def test_other_http_errors_after_import_also_not_success(self):
        for beh in (lambda p, q: (500, b"", 0), lambda p, q: (200, b"<html>x</html>", 0, "text/html")):
            code, rep, f = self.run_t(beh, [SID], retries=0)
            self.assertNotEqual(rep["source_results"][SID], "SUCCESS")
            self.assertEqual(rep["source_runs"][SID]["keys_data"], [])
            self.assertGreaterEqual(len(self.srv.hits), 1)


if __name__ == "__main__":
    unittest.main(verbosity=1)
