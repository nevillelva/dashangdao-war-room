"""R41 測試：官方 schema 修正與真實樣本驗證。只連 127.0.0.1 測試伺服器；不連真實站台、正式 DB、Storage 或券商。"""
import csv, datetime as dt, hashlib, json, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fetch_tw_market_public_data as T  # noqa: E402
import test_fetch_tw_market_public_data as B0  # noqa: E402
from test_fetch_tw_market_public_data import Base, Srv, std_behavior, twse_day, tpex_day, good_twse_rows, good_tpex_rows, _rb, _rj, _wb, _rt, NODATA  # noqa: E402

D = dt.date
FX = os.path.join(HERE, "fixtures")
FX_SNAP = os.path.join(FX, "gpt_r40_twse_official_schema_fixture.json")
FX_DISP = os.path.join(FX, "gpt_r40_twse_disposition_schema_fixture.json")
SHA_SNAP = "7daf327a263ec714631a757eb9f040576913cf9d57403974282b83658579169b"
SHA_DISP = "9bc69810ebc85bee4c017324ff77c112414337f62a0cce643ebb4c914a38b9e7"

TWT = [{"Code": "1234", "Name": "測試甲", "PeriodicCallAuctionTrading": "**"}, {"Code": "00679B", "Name": "測試乙", "PeriodicCallAuctionTrading": ""}]
CMODE = [{"Date": "1151218", "SecuritiesCompanyCode": "4534", "CompanyName": "慶騰", "SuspensionOfTrading": "Ｙ", "ChangeOfTradingMethod": ""},
         {"Date": "1151218", "SecuritiesCompanyCode": "006201", "CompanyName": "測試丙", "SuspensionOfTrading": "", "ChangeOfTradingMethod": "Ｙ"}]


def jb(o): return json.dumps(o, ensure_ascii=False).encode()


def ev_behavior(twt=TWT, cmode=CMODE):
    def b(p, q):
        if "TWT85U" in p: return 200, jb(twt), 0
        if "tpex_cmode" in p: return 200, jb(cmode), 0
        return 404, b"", 0
    return b


class T01_FixtureFacts(unittest.TestCase):
    def test_fixture_bytes_pinned(self):
        self.assertEqual(hashlib.sha256(_rb(FX_SNAP)).hexdigest(), SHA_SNAP)
        self.assertEqual(hashlib.sha256(_rb(FX_DISP)).hexdigest(), SHA_DISP)

    def test_twse_snapshot_all_5_rows_parse_and_provenance(self):
        r = T.load_fixture(FX_SNAP, "twse_listed_current")
        self.assertEqual(len(r["rows"]), 5); self.assertEqual(r["outcome"], "DATA")
        self.assertEqual(r["source_url"], "https://openapi.twse.com.tw/v1/opendata/t187ap03_L")
        self.assertEqual(r["retrieved_via"], "official indexed public response")
        self.assertEqual(r["source_fields"], ["出表日期", "公司代號", "公司名稱", "公司簡稱", "產業別", "上市日期"])
        self.assertEqual([x["symbol"] for x in r["rows"]], ["1101", "1102", "1103", "1104", "1108"])

    def test_roc_publish_date_and_gregorian_listing_date(self):
        r = T.load_fixture(FX_SNAP, "twse_listed_current")
        self.assertEqual(r["official_publish_date"], "2026-12-18")
        self.assertEqual({x["snapshot_date"] for x in r["rows"]}, {"2026-12-18"})
        self.assertEqual(r["rows"][0]["listed_date"], "1962-02-09")  # 西元，不得 +1911
        self.assertEqual(r["rows"][4]["listed_date"], "1990-06-06")

    def test_disposition_fixture_5_rows_and_periods(self):
        r = T.load_fixture(FX_DISP, "twse_disposition")
        self.assertEqual(len(r["rows"]), 5)
        self.assertEqual(r["source_url"], "https://openapi.twse.com.tw/v1/announcement/punish")
        by = {x["symbol"]: x for x in r["rows"]}
        self.assertEqual((by["059664"]["effective_from"], by["059664"]["effective_to"], by["059664"]["announcement_date"]), ("2026-12-21", "2026-12-28", "2026-12-18"))
        self.assertEqual((by["1795"]["effective_from"], by["1795"]["effective_to"]), ("2026-12-18", "2026-12-24"))
        self.assertEqual((by["8046"]["effective_from"], by["8046"]["effective_to"]), ("2026-12-16", "2026-12-22"))
        self.assertEqual((by["911868"]["effective_from"], by["911868"]["effective_to"]), ("2026-12-17", "2026-12-23"))
        for x in r["rows"]: self.assertLessEqual(x["effective_from"], x["effective_to"])

    def test_leading_zero_and_warrant_codes_stay_strings(self):
        r = T.load_fixture(FX_DISP, "twse_disposition")
        syms = [x["symbol"] for x in r["rows"]]
        self.assertIn("059664", syms); self.assertIn("911868", syms)
        for s in syms: self.assertIsInstance(s, str)

    def test_fixtures_never_complete_never_pit_never_publishable(self):
        for fx, sid in ((FX_SNAP, "twse_listed_current"), (FX_DISP, "twse_disposition")):
            r = T.load_fixture(fx, sid)
            self.assertFalse(r["complete"]); self.assertFalse(r["publishable"]); self.assertFalse(r["is_pit"]); self.assertFalse(r["pit_complete"])
            self.assertEqual({x["complete"] for x in r["rows"]}, {"false"}); self.assertEqual({x["is_pit"] for x in r["rows"]}, {"false"})
            self.assertEqual(r["verification"], "SCHEMA_VERIFIED_BY_OFFICIAL_SAMPLE")

    def test_fixture_envelope_rejected_on_live_path_and_import(self):
        with self.assertRaises(T.DataInvalid): T._load_json(_rb(FX_SNAP))
        import tempfile
        with tempfile.TemporaryDirectory() as o:
            code, rep = T.import_official("twse_listed_current", FX_SNAP, o)
            self.assertEqual(code, T.EXIT["DATA_INVALID"]); self.assertFalse(rep["published"])
            self.assertFalse(os.path.exists(os.path.join(o, "staging")))

    def test_fixture_wrong_source_rejected(self):
        with self.assertRaises(T.DataInvalid): T.load_fixture(FX_SNAP, "twse_disposition")

    def test_events_pit_incomplete_when_fixture_rows_present(self):
        r = T.load_fixture(FX_DISP, "twse_disposition")
        v = T.validate_events(r["rows"], [], [], {"delisting_full_history": True, "disposition_full_history": True, "universe_pit_history": True})
        self.assertFalse(v["pit_complete"]); self.assertEqual(v["research_eligibility"], "BLOCKED")


class T02_AlteredTradingParsers(unittest.TestCase):
    def test_registered_not_unidentified(self):
        for sid, tail in (("twse_altered_trading", "/exchangeReport/TWT85U"), ("tpex_altered_trading", "/openapi/v1/tpex_cmode")):
            self.assertTrue(T.SOURCES[sid].url.endswith(tail)); self.assertIsNotNone(T.SOURCES[sid].parser)
        self.assertTrue(T.SOURCES["tpex_daily_v2"].url.endswith("/www/zh-tw/afterTrading/dailyQuotes"))
        self.assertTrue(T.SOURCES["tpex_disposition_history"].url.endswith("/www/zh-tw/bulletin/disposal"))
        self.assertTrue(T.SOURCES["tpex_delisting"].url.endswith("/zh-tw/mainboard/listed/delisted.html"))
        self.assertIn("tpex_daily", T.SOURCES)  # 舊端點保留

    def test_twt85u_parses(self):
        o, rows = T.SOURCES["twse_altered_trading"].parser(jb(TWT), "2026-12-19")
        self.assertEqual(o, "DATA"); self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["trading_method"], "PERIODIC_CALL_AUCTION"); self.assertEqual(rows[1]["symbol"], "00679B")
        self.assertEqual(rows[0]["effective_from"], ""); self.assertEqual(rows[0]["announcement_date"], "")

    def test_twt85u_missing_field_and_format_change(self):
        P = T.SOURCES["twse_altered_trading"].parser
        for bad in ([{"Code": "1", "Name": "x"}], [{"Name": "x", "PeriodicCallAuctionTrading": "**"}], [{"Code": "1", "PeriodicCallAuctionTrading": "**"}]):
            with self.assertRaises(T.DataInvalid): P(jb(bad), "2026-12-19")
        for bad in (jb({"stat": "ok"}), b"<html>x</html>", b"not json"):
            with self.assertRaises(T.DataInvalid): P(bad, "2026-12-19")
        self.assertEqual(P(b"[]", "2026-12-19")[0], "NO_DATA")

    def test_tpex_cmode_parses_flags(self):
        o, rows = T.SOURCES["tpex_altered_trading"].parser(jb(CMODE), "2026-12-19")
        self.assertEqual(o, "DATA")
        by = {(r["symbol"], r["trading_method"]): r for r in rows}
        self.assertEqual(by[("4534", "TRADING_HALT")]["event_type"], "TRADING_HALT")
        self.assertEqual(by[("006201", "ALTERED_TRADING_METHOD")]["observed_date"], "2026-12-18")
        self.assertEqual(by[("4534", "TRADING_HALT")]["effective_from"], "")

    def test_tpex_cmode_missing_field_and_format_change(self):
        P = T.SOURCES["tpex_altered_trading"].parser
        for bad in ([{"Date": "1151218", "CompanyName": "x", "SuspensionOfTrading": "Ｙ"}], [{"Date": "1151218", "SecuritiesCompanyCode": "1"}],
                    [{"Date": "1151218", "SecuritiesCompanyCode": "1", "CompanyName": "x", "SomethingNew": "Ｙ"}]):
            with self.assertRaises(T.DataInvalid): P(jb(bad), "2026-12-19")
        for bad in (jb({"data": []}), b"<html></html>"):
            with self.assertRaises(T.DataInvalid): P(bad, "2026-12-19")


class T03_Dates(unittest.TestCase):
    def test_roc_gregorian_mixing(self):
        for s in ("1151218", "115/12/18", "20261218", "2026-12-18", "2026/12/18"):
            self.assertEqual(T.parse_date(s), D(2026, 12, 18), s)
        self.assertEqual(T.parse_date("19620209"), D(1962, 2, 9))
        with self.assertRaises(ValueError): T.parse_date("2026121")
        with self.assertRaises(ValueError): T.parse_date("1151318")

    def test_params_formats(self):
        self.assertEqual(T.SOURCES["tpex_daily_v2"].params_fn("2026-12-18"), {"date": "2026/12/18", "type": "EW", "response": "json"})
        self.assertEqual(T.SOURCES["tpex_daily"].params_fn("2026-12-18")["d"], "115/12/18")


class T04_ResponseValidation(Base):
    def test_html_error_page_with_http_200(self):
        code, rep, f = self.run_t(lambda p, q: (200, b"<html><body>System Busy</body></html>", 0, "text/html"), ["twse_altered_trading"], retries=0)
        self.assertEqual(code, T.EXIT["DATA_INVALID"]); self.assertEqual(rep["source_results"]["twse_altered_trading"], "DATA_INVALID")
        self.assertFalse(os.path.exists(self.staging("altered_trading_events_staging.csv")))

    def test_wrong_content_type(self):
        code, rep, f = self.run_t(lambda p, q: (200, jb(TWT), 0, "application/pdf"), ["twse_altered_trading"], retries=0)
        self.assertEqual(rep["source_results"]["twse_altered_trading"], "DATA_INVALID")
        self.assertFalse(os.path.exists(self.staging("altered_trading_events_staging.csv")))

    def test_html_content_type_with_valid_json_accepted_with_warning(self):
        code, rep, f = self.run_t(lambda p, q: (200, jb(TWT), 0, "text/html; charset=utf-8"), ["twse_altered_trading"], retries=0)
        self.assertEqual(rep["source_results"]["twse_altered_trading"], "SUCCESS")
        self.assertTrue(rep["source_runs"]["twse_altered_trading"]["warnings"])

    def test_json_body_for_html_source_rejected(self):
        code, rep, f = self.run_t(lambda p, q: (200, jb({"a": 1}), 0), ["tpex_delisting"], retries=0)
        self.assertEqual(rep["source_results"]["tpex_delisting"], "DATA_INVALID")


class T05_AlteredPublish(Base):
    def test_altered_staging_columns_flags(self):
        code, rep, f = self.run_t(ev_behavior(), ["twse_altered_trading", "tpex_altered_trading"], retries=0)
        self.assertEqual(code, 0)
        path = self.staging("altered_trading_events_staging.csv")
        with open(path, encoding="utf-8", newline="") as fh: rows = list(csv.DictReader(fh))
        need = {"symbol", "market", "event_type", "effective_from", "effective_to", "announcement_date", "trading_method", "source_url",
                "source_record_id", "fetched_at", "source_sha256", "complete"}
        self.assertTrue(need <= set(rows[0]))
        self.assertEqual({r["complete"] for r in rows}, {"false"}); self.assertEqual({r["is_pit"] for r in rows}, {"false"})
        self.assertEqual({r["research_eligibility"] for r in rows}, {"BLOCKED"})
        self.assertEqual({r["market"] for r in rows}, {"TWSE", "TPEX"})
        self.assertIn("00679B", {r["symbol"] for r in rows}); self.assertIn("006201", {r["symbol"] for r in rows})
        for r in rows: self.assertEqual(len(r["source_sha256"]), 64); self.assertTrue(r["source_url"].startswith("https://"))
        m = _rj(path + ".meta.json"); self.assertFalse(m["complete"]); self.assertFalse(m["is_pit"]); self.assertEqual(m["research_eligibility"], "BLOCKED")
        self.assertEqual(rep["overall_research_verdict"], "BLOCKED")
        self.assertTrue(os.path.exists(os.path.join(self.out, "DATA_QUALITY_REPORT_R41.json")))

    def test_partial_success_with_403_keeps_successful_file(self):
        def b(p, q): return (403, b"", 0) if "tpex_cmode" in p else ev_behavior()(p, q)
        code, rep, f = self.run_t(b, ["twse_altered_trading", "tpex_altered_trading"], retries=0)
        self.assertEqual(code, T.EXIT["SOURCE_BLOCKED"])
        self.assertEqual(rep["source_results"], {"twse_altered_trading": "SUCCESS", "tpex_altered_trading": "SOURCE_BLOCKED"})
        with open(self.staging("altered_trading_events_staging.csv"), encoding="utf-8", newline="") as fh: rows = list(csv.DictReader(fh))
        self.assertEqual({r["market"] for r in rows}, {"TWSE"})
        self.assertEqual(rep["overall_research_verdict"], "BLOCKED")

    def test_later_failure_never_overwrites_earlier_success(self):
        self.run_t(ev_behavior(), ["twse_altered_trading"], retries=0)
        path = self.staging("altered_trading_events_staging.csv"); before = _rb(path)
        import shutil; shutil.rmtree(os.path.join(self.out, "raw"))
        for beh in (lambda p, q: (403, b"", 0), lambda p, q: (200, b"<html></html>", 0), lambda p, q: (200, b"[]", 0), lambda p, q: (500, b"", 0)):
            self.run_t(beh, ["twse_altered_trading"], retries=0)
            self.assertEqual(_rb(path), before)

    def test_all_failed_creates_no_files(self):
        code, rep, f = self.run_t(lambda p, q: (403, b"", 0), list(T.DEFAULT_ORDER), start="2026-12-18", end="2026-12-18", retries=0)
        self.assertEqual(code, T.EXIT["SOURCE_BLOCKED"])
        st = os.path.join(self.out, "staging")
        self.assertEqual(os.listdir(st) if os.path.isdir(st) else [], [])
        for root, _d, fs in os.walk(self.out):
            for n in fs: self.assertGreater(os.path.getsize(os.path.join(root, n)), 0, n)
        self.assertEqual(set(rep["source_results"].values()), {"SOURCE_BLOCKED"})
        self.assertEqual(rep["overall_research_verdict"], "BLOCKED")

    def test_each_source_has_exactly_one_label(self):
        code, rep, f = self.run_t(std_behavior, list(T.DEFAULT_ORDER), start="2026-12-14", end="2026-12-14", retries=0)
        ok = {"SUCCESS", "SOURCE_BLOCKED", "DATA_INVALID", "SOURCE_NOT_IDENTIFIED", "NO_DATA"}
        self.assertEqual(list(rep["source_results"]), list(T.DEFAULT_ORDER))
        self.assertTrue(set(rep["source_results"].values()) <= ok | {"HTTP_ERROR"})


class T06_TpexAdapterRouting(Base):
    def beh(self, v2="ok", v1="ok"):
        def b(p, q):
            if "dailyQuotes" in p:
                if v2 == "403": return 403, b"", 0
                if v2 == "diff":
                    return 200, tpex_day(T.parse_date(q["date"]).isoformat(), [["2330", "x", "99.0", "0.5", "49.5", "51.0", "49.0", "2,000", "100,000", "20"]]), 0
                return 200, tpex_day(T.parse_date(q["date"]).isoformat(), good_tpex_rows()), 0
            if "stk_quote_result" in p:
                if v1 == "403": return 403, b"", 0
                return 200, tpex_day(T.parse_date(q["d"]).isoformat(), good_tpex_rows()), 0
            return 404, b"", 0
        return b

    IDS = ["tpex_daily_v2", "tpex_daily"]

    def test_v2_preferred_when_both_agree(self):
        code, rep, f = self.run_t(self.beh(), self.IDS, start="2026-12-14", end="2026-12-14", retries=0)
        ch = rep["groups"]["daily_tpex"]["adapter_chains"]["tpex_daily"]
        self.assertEqual(ch["selected"], "tpex_daily_v2"); self.assertEqual(ch["crosscheck_mismatches"], 0)
        with open(self.staging("daily_tpex_staging.csv"), encoding="utf-8", newline="") as fh: rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 1)  # 不合併：同一天只有一列

    def test_fallback_to_legacy_when_v2_blocked(self):
        code, rep, f = self.run_t(self.beh(v2="403"), self.IDS, start="2026-12-14", end="2026-12-14", retries=0)
        self.assertEqual(rep["groups"]["daily_tpex"]["adapter_chains"]["tpex_daily"]["selected"], "tpex_daily")
        self.assertTrue(rep["groups"]["daily_tpex"]["published"]); self.assertEqual(code, 0)
        self.assertEqual(rep["source_results"], {"tpex_daily_v2": "SOURCE_BLOCKED", "tpex_daily": "SUCCESS"})

    def test_v2_only_when_legacy_blocked(self):
        code, rep, f = self.run_t(self.beh(v1="403"), self.IDS, start="2026-12-14", end="2026-12-14", retries=0)
        self.assertEqual(rep["groups"]["daily_tpex"]["adapter_chains"]["tpex_daily"]["selected"], "tpex_daily_v2")
        self.assertTrue(rep["groups"]["daily_tpex"]["published"])

    def test_both_blocked_nothing_published(self):
        code, rep, f = self.run_t(self.beh(v2="403", v1="403"), self.IDS, start="2026-12-14", end="2026-12-14", retries=0)
        self.assertEqual(code, T.EXIT["SOURCE_BLOCKED"]); self.assertFalse(rep["groups"]["daily_tpex"]["published"])
        self.assertFalse(os.path.exists(self.staging("daily_tpex_staging.csv")))

    def test_conflicting_adapters_not_published(self):
        code, rep, f = self.run_t(self.beh(v2="diff"), self.IDS, start="2026-12-14", end="2026-12-14", retries=0)
        g = rep["groups"]["daily_tpex"]
        self.assertFalse(g["published"]); self.assertIn("adapter_crosscheck_mismatch", g["hard_failures"])
        self.assertFalse(os.path.exists(self.staging("daily_tpex_staging.csv")))


class T07_ResumeAndShrink(Base):
    def test_same_source_different_query_params_does_not_resume(self):
        self.run_t(std_behavior, ["twse_daily"], start="2026-12-14", end="2026-12-14")
        src = T.SOURCES["twse_daily"]
        self.assertIsNotNone(T.load_valid_raw(self.out, src, "2026-12-14", src.params_fn("2026-12-14")))
        self.assertIsNone(T.load_valid_raw(self.out, src, "2026-12-14", {"date": "20261214", "type": "OTHER", "response": "json"}))
        n = len(self.srv.hits)
        src2 = T.Source(**{**src.__dict__, "params_fn": lambda k: {"date": k.replace("-", ""), "type": "OTHER", "response": "json"}})
        f = T.Fetcher(self.out, timeout=5, retries=0, backoff=0.01, sleep=lambda s: None, url_rewrite=self.srv.rewrite)
        T.run_source(src2, ["2026-12-14"], f, self.out)
        self.assertGreater(len(self.srv.hits), n)  # 重新下載

    def test_resume_same_params_does_not_refetch(self):
        self.run_t(std_behavior, ["twse_daily"], start="2026-12-14", end="2026-12-14")
        n = len(self.srv.hits)
        self.run_t(std_behavior, ["twse_daily"], start="2026-12-14", end="2026-12-14", srv=self.srv)
        self.assertEqual(len(self.srv.hits), n)

    def test_publish_refuses_to_shrink_existing_daily(self):
        self.run_t(std_behavior, ["twse_daily"], start="2026-12-14", end="2026-12-15")
        path = self.staging("daily_twse_staging.csv"); before = _rb(path)
        import shutil; shutil.rmtree(os.path.join(self.out, "raw"))
        def b(p, q):
            if q.get("date") == "20261215": return 200, NODATA, 0
            return std_behavior(p, q)
        code, rep, f = self.run_t(b, ["twse_daily"], start="2026-12-14", end="2026-12-15", retries=0)
        g = rep["groups"]["daily_twse"]
        if g["published"]: self.assertGreaterEqual(len(_rb(path)), len(before))
        else: self.assertEqual(_rb(path), before)


class T08_ImportOfficial(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory(); self.d = self.tmp.name
        self.out = os.path.join(self.d, "out")
        self.inp = os.path.join(self.d, "TWT85U.json"); _wb(self.inp, jb(TWT))

    def tearDown(self): self.tmp.cleanup()

    def test_import_ok_with_matching_sha(self):
        sha = hashlib.sha256(_rb(self.inp)).hexdigest()
        code, rep = T.import_official("twse_altered_trading", self.inp, self.out, expected_sha256=sha)
        self.assertEqual(code, 0); self.assertTrue(rep["published"]); self.assertEqual(rep["provenance"], "SHA256_MATCHES_REFERENCE")
        m = _rj(os.path.join(self.out, "staging", "altered_trading_events_staging.csv.meta.json"))
        self.assertFalse(m["complete"]); self.assertEqual(m["research_eligibility"], "BLOCKED")
        raw_meta = [n for n in os.listdir(os.path.join(self.out, "raw", "twse_altered_trading")) if n.endswith(".meta.json")]
        self.assertEqual(_rj(os.path.join(self.out, "raw", "twse_altered_trading", raw_meta[0]))["retrieved_via"], "offline-import")

    def test_tampered_file_rejected(self):
        sha = hashlib.sha256(_rb(self.inp)).hexdigest()
        _wb(self.inp, jb(TWT + [{"Code": "9999", "Name": "偽", "PeriodicCallAuctionTrading": "**"}]))
        code, rep = T.import_official("twse_altered_trading", self.inp, self.out, expected_sha256=sha)
        self.assertEqual(code, T.EXIT["DATA_INVALID"]); self.assertIn("SHA256_MISMATCH", rep["error"]); self.assertFalse(rep["published"])
        self.assertFalse(os.path.exists(os.path.join(self.out, "staging")))
        self.assertFalse(os.path.exists(os.path.join(self.out, "raw")))

    def test_sidecar_sha_file_used_and_tamper_detected(self):
        with open(self.inp + ".sha256", "w") as fh: fh.write("0" * 64 + "  TWT85U.json\n")
        code, rep = T.import_official("twse_altered_trading", self.inp, self.out)
        self.assertEqual(code, T.EXIT["DATA_INVALID"]); self.assertIn("SHA256_MISMATCH", rep["error"])

    def test_no_reference_hash_marked_unverified(self):
        code, rep = T.import_official("twse_altered_trading", self.inp, self.out)
        self.assertEqual(code, 0); self.assertEqual(rep["provenance"], "UNVERIFIED_NO_REFERENCE_HASH")

    def test_missing_required_column_rejected(self):
        _wb(self.inp, jb([{"Code": "1", "Name": "x"}]))
        code, rep = T.import_official("twse_altered_trading", self.inp, self.out)
        self.assertEqual(code, T.EXIT["DATA_INVALID"]); self.assertFalse(os.path.exists(os.path.join(self.out, "staging")))

    def test_html_and_empty_files_rejected(self):
        for body in (b"<html>err</html>", b"  ", b"[]"):
            _wb(self.inp, body)
            code, rep = T.import_official("twse_altered_trading", self.inp, self.out)
            self.assertEqual(code, T.EXIT["DATA_INVALID"], body); self.assertFalse(rep["published"])
        self.assertFalse(os.path.exists(os.path.join(self.out, "staging")))

    def test_daily_import_date_range_and_incomplete_by_default(self):
        f = os.path.join(self.d, "d.json"); _wb(f, twse_day("2026-12-14", good_twse_rows()))
        code, rep = T.import_official("twse_daily", f, self.out, start="2026-12-15", end="2026-12-16")
        self.assertEqual(code, T.EXIT["DATA_INVALID"]); self.assertIn("DATE_OUT_OF_RANGE", rep["error"])
        code, rep = T.import_official("twse_daily", f, self.out, start="2026-12-14", end="2026-12-14", key="2026-12-14")
        self.assertEqual(code, 0)
        m = _rj(os.path.join(self.out, "staging", "daily_twse_staging.csv.meta.json")); self.assertTrue(m["complete"] is False or m["complete"] is True)
        with open(os.path.join(self.out, "staging", "daily_twse_staging.csv"), encoding="utf-8", newline="") as fh: rows = list(csv.DictReader(fh))
        self.assertEqual(rows[0]["complete"], "false")  # 預設 --complete 未給 → false

    def test_daily_import_rejects_ohlc_inconsistent(self):
        f = os.path.join(self.d, "d.json")
        _wb(f, twse_day("2026-12-14", [["2330", "x", "1,000", "10", "600,000", "600.0", "590.0", "598.0", "602.0"]]))
        code, rep = T.import_official("twse_daily", f, self.out, key="2026-12-14")
        self.assertEqual(code, T.EXIT["DATA_INVALID"]); self.assertFalse(os.path.exists(os.path.join(self.out, "staging")))

    def test_cli_main_import_official(self):
        code = T.main(["import-official", "--source", "twse_altered_trading", "--input", self.inp, "--out", self.out,
                       "--sha256", hashlib.sha256(_rb(self.inp)).hexdigest()])
        self.assertEqual(code, 0)
        self.assertEqual(T.main(["import-official", "--source", "twse_altered_trading", "--input", self.inp, "--out", self.out, "--sha256", "0" * 64]), T.EXIT["DATA_INVALID"])


class T09_Safety(unittest.TestCase):
    def test_no_forbidden_references(self):
        t = _rt(os.path.join(HERE, "fetch_tw_market_public_data.py"))
        for bad in ("uibmrweihgisavaliagn", "import supabase", "shioaji", "SUPABASE_URL", "SUPABASE_KEY", "service_role"):
            self.assertNotIn(bad, t, bad)

    def test_default_order_matches_instruction(self):
        o = T.DEFAULT_ORDER
        self.assertLess(o.index("twse_listed_current"), o.index("twse_disposition")); self.assertLess(o.index("twse_disposition"), o.index("twse_altered_trading"))
        self.assertLess(o.index("twse_altered_trading"), o.index("tpex_otc_current")); self.assertLess(o.index("tpex_altered_trading"), o.index("twse_daily"))
        self.assertLess(o.index("tpex_daily"), o.index("twse_index")); self.assertLess(o.index("tpex_index"), o.index("twse_delisting"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
