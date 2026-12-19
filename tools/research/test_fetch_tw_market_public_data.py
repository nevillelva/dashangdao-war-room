"""R40 資料蒐集工具測試。只連 127.0.0.1 本機測試伺服器；不連任何真實站台、正式 DB、Storage 或券商。"""
import ast, datetime as dt, hashlib, json, multiprocessing as mp, os, sys, tempfile, threading, time, unittest, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fetch_tw_market_public_data as T  # noqa: E402

D = dt.date


def _rb(p):
    with open(p, "rb") as f: return f.read()


def _rt(p):
    with open(p, encoding="utf-8") as f: return f.read()


def _wa(p, b):
    with open(p, "ab") as f: f.write(b)


def _wb(p, b):
    with open(p, "wb") as f: f.write(b)


def _ww(p, t):
    with open(p, "w") as f: f.write(t)


def _rj(p):
    with open(p, encoding="utf-8") as f: return json.load(f)




def twse_day(date, rows):
    f = ["證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額", "開盤價", "最高價", "最低價", "收盤價"]
    return json.dumps({"stat": "OK", "date": date.replace("-", ""), "tables": [{"title": "每日收盤行情", "fields": f, "data": rows}]}, ensure_ascii=False).encode()


def tpex_day(date, rows):
    f = ["代號", "名稱", "收盤", "漲跌", "開盤", "最高", "最低", "成交股數", "成交金額(元)", "成交筆數"]
    return json.dumps({"stat": "ok", "date": date.replace("-", ""), "tables": [{"fields": f, "data": rows, "totalCount": len(rows)}]}, ensure_ascii=False).encode()


def good_twse_rows(sym="2330"):
    return [[sym, "台積電", "1,000", "10", "600,000", "600.0", "605.0", "598.0", "602.0"]]


def good_tpex_rows(sym="2330"):  # 故意與 TWSE 同代號
    return [[sym, "某櫃買", "50.0", "0.5", "49.5", "51.0", "49.0", "2,000", "100,000", "20"]]


NODATA = json.dumps({"stat": "很抱歉，沒有符合條件的資料!"}, ensure_ascii=False).encode()


class Srv:
    """可程式化本機伺服器：behavior(path, query)->(status, body, delay)。"""
    def __init__(self, behavior):
        self.behavior, self.hits = behavior, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                q = dict(urllib.parse.parse_qsl(u.query))
                outer.hits.append((u.path, q))
                res = outer.behavior(u.path, q)
                status, body, delay = res[:3]
                ctype = res[3] if len(res) > 3 else "application/json"
                if delay:
                    time.sleep(delay)
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *a):
                pass
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.t = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.t.start()

    def rewrite(self, url):
        u = urllib.parse.urlparse(url)
        return f"http://127.0.0.1:{self.port}{u.path}" + (f"?{u.query}" if u.query else "")

    def close(self):
        self.httpd.shutdown(); self.httpd.server_close()


def std_behavior(path, q):
    if "MI_INDEX" in path:
        d = q["date"]; iso = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        return 200, twse_day(iso, good_twse_rows()), 0
    if "stk_quote_result" in path:
        d = T.parse_date(q["d"]).isoformat()
        return 200, tpex_day(d, good_tpex_rows()), 0
    return 404, b"", 0


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.out = self.tmp.name
        self.srv = None

    def tearDown(self):
        if self.srv: self.srv.close()
        self.tmp.cleanup()

    def run_t(self, behavior, ids, start="2026-12-14", end="2026-12-16", retries=2, timeout=5.0, allow_partial=False, srv=None):
        if srv is None:
            if self.srv: self.srv.close()
            self.srv = Srv(behavior)
        else:
            self.srv = srv
        f = T.Fetcher(self.out, timeout=timeout, retries=retries, backoff=0.01, sleep=lambda s: None, url_rewrite=self.srv.rewrite)
        return T.run_all(self.out, T.parse_date(start), T.parse_date(end), ids, f, allow_partial=allow_partial, today=D(2026, 12, 19)) + (f,)

    def staging(self, name): return os.path.join(self.out, "staging", name)


class T01_Empty(Base):
    def test_empty_body_is_nonzero_and_no_file(self):
        code, rep, f = self.run_t(lambda p, q: (200, b"", 0), ["twse_daily"])
        self.assertNotEqual(code, 0); self.assertEqual(code, T.EXIT["DATA_INVALID"])
        self.assertFalse(os.path.exists(self.staging("daily_twse_staging.csv")))
        self.assertIn("EMPTY_RESPONSE", rep["source_runs"]["twse_daily"]["error"])

    def test_all_no_data_days_never_exit_zero(self):  # T12
        code, rep, f = self.run_t(lambda p, q: (200, NODATA, 0), ["twse_daily"])
        self.assertNotEqual(code, 0)
        self.assertFalse(os.path.exists(self.staging("daily_twse_staging.csv")))
        self.assertEqual(rep["groups"]["daily_twse"]["hard_failures"], ["rows==0"])

    def test_cli_nonzero_on_empty(self):
        self.srv = Srv(lambda p, q: (200, b"", 0))
        T.http_get_orig = T.http_get
        code, rep, f = self.run_t(None, ["twse_daily"], srv=self.srv)
        self.assertNotEqual(code, 0)


class T02_HttpErrors(Base):
    def test_403_blocked_no_retry(self):
        code, rep, f = self.run_t(lambda p, q: (403, b"forbidden", 0), ["twse_daily"], retries=3)
        self.assertEqual(code, T.EXIT["SOURCE_BLOCKED"]); self.assertEqual(len(self.srv.hits), 1)
        self.assertEqual(rep["source_runs"]["twse_daily"]["status"], "SOURCE_BLOCKED")
        self.assertFalse(os.path.exists(self.staging("daily_twse_staging.csv")))
        ev = _rt(os.path.join(self.out, "evidence", "attempts.jsonl"))
        self.assertIn('"status": 403', ev)

    def test_429_retries_then_http_error(self):
        code, rep, f = self.run_t(lambda p, q: (429, b"slow", 0), ["twse_daily"], retries=2)
        self.assertEqual(code, T.EXIT["HTTP_ERROR"]); self.assertEqual(len(self.srv.hits), 3)

    def test_500_retries_then_http_error(self):
        code, rep, f = self.run_t(lambda p, q: (500, b"x", 0), ["twse_daily"], retries=1)
        self.assertEqual(code, T.EXIT["HTTP_ERROR"]); self.assertEqual(len(self.srv.hits), 2)

    def test_500_then_recovery_within_retries(self):
        n = {"c": 0}
        def b(p, q):
            n["c"] += 1
            return (500, b"x", 0) if n["c"] == 1 else std_behavior(p, q)
        code, rep, f = self.run_t(b, ["twse_daily"], start="2026-12-14", end="2026-12-14", retries=2)
        self.assertEqual(code, 0)

    def test_404_no_retry(self):
        code, rep, f = self.run_t(lambda p, q: (404, b"", 0), ["twse_daily"], retries=3)
        self.assertEqual(code, T.EXIT["HTTP_ERROR"]); self.assertEqual(len(self.srv.hits), 1)

    def test_proxy_connect_403_classified_blocked(self):
        def getter(url, timeout):
            raise T.SourceError("BLOCKED", "Tunnel connection failed: 403 Forbidden", status=403, url=url)
        f = T.Fetcher(self.out, retries=3, sleep=lambda s: None, getter=getter)
        code, rep = T.run_all(self.out, D(2026, 12, 14), D(2026, 12, 14), ["twse_daily"], f)
        self.assertEqual(code, T.EXIT["SOURCE_BLOCKED"]); self.assertEqual(f.requests, 1)

    def test_real_http_get_maps_proxy_403(self):
        import urllib.error
        orig = T.urllib.request.build_opener
        class FakeOpener:
            def open(self, req, timeout=None):
                raise urllib.error.URLError(OSError("Tunnel connection failed: 403 Forbidden"))
        T.urllib.request.build_opener = lambda *a: FakeOpener()
        try:
            with self.assertRaises(T.SourceError) as cm:
                T.http_get("https://www.twse.com.tw/x", 1)
            self.assertEqual(cm.exception.kind, "BLOCKED")
        finally:
            T.urllib.request.build_opener = orig


class T03_Timeout(Base):
    def test_timeout_nonzero(self):
        code, rep, f = self.run_t(lambda p, q: (200, std_behavior(p, q)[1], 1.5), ["twse_daily"], start="2026-12-14", end="2026-12-14", retries=1, timeout=0.3)
        self.assertEqual(code, T.EXIT["HTTP_ERROR"])
        self.assertIn("TIMEOUT", rep["source_runs"]["twse_daily"]["error"])
        self.assertFalse(os.path.exists(self.staging("daily_twse_staging.csv")))


class T04_Schema(Base):
    def test_renamed_column(self):
        def b(p, q):
            body = std_behavior(p, q)[1].replace("收盤價".encode(), "收盤價格".encode()); return 200, body, 0
        code, rep, f = self.run_t(b, ["twse_daily"])
        self.assertEqual(code, T.EXIT["DATA_INVALID"]); self.assertIn("missing required fields", rep["source_runs"]["twse_daily"]["error"])
        self.assertFalse(os.path.exists(self.staging("daily_twse_staging.csv")))
        self.assertFalse(os.path.exists(os.path.join(self.out, "raw", "twse_daily", "2026-12-14.raw")))  # 未驗證不進 raw

    def test_dropped_column_tpex(self):
        def b(p, q):
            j = json.loads(std_behavior(p, q)[1]); j["tables"][0]["fields"].remove("成交金額(元)")
            for r in j["tables"][0]["data"]: r.pop(8)
            return 200, json.dumps(j, ensure_ascii=False).encode(), 0
        code, rep, f = self.run_t(b, ["tpex_daily"])
        self.assertEqual(code, T.EXIT["DATA_INVALID"])

    def test_not_json_and_date_echo_mismatch(self):
        code, rep, f = self.run_t(lambda p, q: (200, b"<html>maintenance</html>", 0), ["twse_daily"])
        self.assertEqual(code, T.EXIT["DATA_INVALID"])
        code, rep, f = self.run_t(lambda p, q: (200, twse_day("2020-01-02", good_twse_rows()), 0), ["twse_daily"])
        self.assertIn("date echo mismatch", rep["source_runs"]["twse_daily"]["error"])

    def test_snapshot_schema_change(self):
        code, rep, f = self.run_t(lambda p, q: (200, json.dumps([{"代號X": "1", "名稱X": "a"}]).encode(), 0), ["twse_listed_current"])
        self.assertEqual(code, T.EXIT["DATA_INVALID"])


def _mut(fn):
    def b(p, q):
        j = json.loads(std_behavior(p, q)[1]); fn(j["tables"][0]["data"][0]); return 200, json.dumps(j, ensure_ascii=False).encode(), 0
    return b


class T05_BadValues(Base):
    def _assert_rejected(self, fn, key):
        code, rep, f = self.run_t(_mut(fn), ["twse_daily"], start="2026-12-14", end="2026-12-14")
        self.assertEqual(code, T.EXIT["DATA_INVALID"], rep["groups"]["daily_twse"])
        self.assertIn(key, rep["groups"]["daily_twse"]["hard_failures"])
        self.assertFalse(os.path.exists(self.staging("daily_twse_staging.csv")))

    def test_nan(self): self._assert_rejected(lambda r: r.__setitem__(8, "nan"), "nan_inf")
    def test_inf(self): self._assert_rejected(lambda r: r.__setitem__(5, "inf"), "nan_inf")
    def test_neg_inf(self): self._assert_rejected(lambda r: r.__setitem__(7, "-inf"), "nan_inf")
    def test_negative_volume(self): self._assert_rejected(lambda r: r.__setitem__(2, "-5"), "negative_volume_or_value")
    def test_ohlc_high_below_close(self): self._assert_rejected(lambda r: r.__setitem__(6, "590.0"), "ohlc_inconsistent")
    def test_ohlc_low_above_open(self): self._assert_rejected(lambda r: r.__setitem__(7, "610.0"), "ohlc_inconsistent")
    def test_nonpositive_price(self): self._assert_rejected(lambda r: r.__setitem__(8, "0"), "nonpositive_prices")
    def test_missing_price_with_volume(self): self._assert_rejected(lambda r: r.__setitem__(5, "--"), "null_price_with_volume")

    def test_no_trade_row_is_allowed(self):
        def b(p, q):
            return 200, twse_day("2026-12-14", [["1101", "台泥", "0", "0", "0", "--", "--", "--", "--"]] + good_twse_rows()), 0
        code, rep, f = self.run_t(b, ["twse_daily"], start="2026-12-14", end="2026-12-14")
        self.assertEqual(code, 0); self.assertEqual(rep["groups"]["daily_twse"]["quality"]["zero_volume_rows"], 1)

    def test_non_numeric_rejected(self):
        code, rep, f = self.run_t(_mut(lambda r: r.__setitem__(8, "abc")), ["twse_daily"], start="2026-12-14", end="2026-12-14")
        self.assertEqual(code, T.EXIT["DATA_INVALID"])


class T06_Duplicates(Base):
    def test_identical_duplicate_deduped_and_counted(self):
        b = lambda p, q: (200, twse_day("2026-12-14", good_twse_rows() * 2), 0)
        code, rep, f = self.run_t(b, ["twse_daily"], start="2026-12-14", end="2026-12-14")
        q = rep["groups"]["daily_twse"]["quality"]
        self.assertEqual((code, q["rows"], q["duplicate_keys_identical"]), (0, 1, 1))

    def test_conflicting_duplicate_rejected(self):
        r2 = good_twse_rows(); r2[0][8] = "601.0"
        b = lambda p, q: (200, twse_day("2026-12-14", good_twse_rows() + r2), 0)
        code, rep, f = self.run_t(b, ["twse_daily"], start="2026-12-14", end="2026-12-14")
        self.assertEqual(code, T.EXIT["DATA_INVALID"]); self.assertIn("duplicate_keys_conflict", rep["groups"]["daily_twse"]["hard_failures"])
        self.assertFalse(os.path.exists(self.staging("daily_twse_staging.csv")))


def _lock_worker(args):
    out, name, q = args
    try:
        l = T.PublishLock(out, name).acquire()
    except T.PublishLocked:
        q.put("refused"); return
    q.put("acquired"); time.sleep(1.0); l.release()


class T07_Concurrent(Base):
    def test_only_one_process_gets_publish_lock(self):
        ctx = mp.get_context("fork"); q = ctx.Queue()
        ps = [ctx.Process(target=_lock_worker, args=((self.out, "same.csv", q),)) for _ in range(8)]
        [p.start() for p in ps]; [p.join() for p in ps]
        res = [q.get() for _ in ps]
        self.assertEqual(res.count("acquired"), 1); self.assertEqual(res.count("refused"), 7)

    def test_publish_refused_while_lock_held_and_existing_file_intact(self):
        code, rep, f = self.run_t(std_behavior, ["twse_daily"], start="2026-12-14", end="2026-12-14")
        self.assertEqual(code, 0)
        path = self.staging("daily_twse_staging.csv"); before = _rb(path)
        shutil_dir = os.path.join(self.out, "raw"); import shutil; shutil.rmtree(shutil_dir)
        lock = T.PublishLock(self.out, "daily_twse_staging.csv").acquire()
        try:
            r2 = list(std_behavior)  if False else None
            code2, rep2, f2 = self.run_t(lambda p, q_: (200, twse_day(q_["date"][:4] + "-" + q_["date"][4:6] + "-" + q_["date"][6:], good_twse_rows() + good_twse_rows("9999")), 0),
                                         ["twse_daily"], start="2026-12-14", end="2026-12-14")
        finally:
            lock.release()
        self.assertEqual(code2, T.EXIT["PUBLISH_LOCKED"]); self.assertTrue(rep2["groups"]["daily_twse"]["publish_locked"])
        self.assertEqual(_rb(path), before)

    def test_existing_lock_never_deleted_by_loser(self):
        l = T.PublishLock(self.out, "x.csv").acquire()
        with self.assertRaises(T.PublishLocked): T.PublishLock(self.out, "x.csv").acquire()
        self.assertTrue(os.path.exists(l.path)); l.release(); self.assertFalse(os.path.exists(l.path))


class T08_Resume(Base):
    def test_resume_skips_validated_and_refetches_failed(self):
        fail = {"on": True}
        def b(p, q):
            if q["date"] == "20261216" and fail["on"]: return 500, b"x", 0
            return std_behavior(p, q)
        code, rep, f = self.run_t(b, ["twse_daily"], retries=0)
        self.assertEqual(code, T.EXIT["HTTP_ERROR"])
        self.assertFalse(os.path.exists(self.staging("daily_twse_staging.csv")))  # 不完整 → 不發布
        dates1 = [h[1]["date"] for h in self.srv.hits]
        fail["on"] = False
        n_before = len(self.srv.hits)
        code, rep, f = self.run_t(None, ["twse_daily"], retries=0, srv=self.srv)
        self.assertEqual(code, 0)
        self.assertEqual([h[1]["date"] for h in self.srv.hits[n_before:]], ["20261216"])
        self.assertEqual(len(rep["source_runs"]["twse_daily"]["keys_resumed"]), 2)
        self.assertTrue(rep["groups"]["daily_twse"]["complete"])

    def test_tampered_or_unvalidated_raw_is_not_trusted(self):
        self.run_t(std_behavior, ["twse_daily"], start="2026-12-14", end="2026-12-15")
        rp = os.path.join(self.out, "raw", "twse_daily", "2026-12-14.raw")
        _wa(rp, b" ")  # 內容與 meta.sha256 不符
        mp_ = os.path.join(self.out, "raw", "twse_daily", "2026-12-15.meta.json")
        m = _rj(mp_); m["validated"] = False; _ww(mp_, json.dumps(m))
        n = len(self.srv.hits)
        code, rep, f = self.run_t(None, ["twse_daily"], start="2026-12-14", end="2026-12-15", srv=self.srv)
        self.assertEqual(code, 0); self.assertEqual(len(self.srv.hits) - n, 2)
        self.assertEqual(rep["source_runs"]["twse_daily"]["keys_resumed"], [])

    def test_interrupted_partial_temp_file_ignored(self):
        os.makedirs(os.path.join(self.out, "raw", "twse_daily"))
        _wb(os.path.join(self.out, "raw", "twse_daily", "2026-12-14.raw.tmp.123"), b"{partial")
        code, rep, f = self.run_t(std_behavior, ["twse_daily"], start="2026-12-14", end="2026-12-14")
        self.assertEqual(code, 0)


class T09_NoOverwrite(Base):
    def test_failed_download_keeps_old_valid_file(self):
        code, rep, f = self.run_t(std_behavior, ["twse_daily"], start="2026-12-14", end="2026-12-14")
        path = self.staging("daily_twse_staging.csv"); before = _rb(path); mt = os.stat(path).st_mtime_ns
        import shutil; shutil.rmtree(os.path.join(self.out, "raw"))
        for beh, want in ((lambda p, q: (403, b"", 0), 2), (lambda p, q: (500, b"", 0), 4), (lambda p, q: (200, b"", 0), 3),
                          (lambda p, q: (200, NODATA, 0), 3)):
            code, rep, f = self.run_t(beh, ["twse_daily"], start="2026-12-14", end="2026-12-14", retries=0)
            self.assertEqual(code, want); self.assertEqual(_rb(path), before); self.assertEqual(os.stat(path).st_mtime_ns, mt)
        self.assertFalse([n for n in os.listdir(os.path.join(self.out, "staging")) if ".tmp." in n])

    def test_blocked_source_does_not_clobber_successful_source(self):
        def b(p, q):
            return (403, b"", 0) if "stk_quote_result" in p else std_behavior(p, q)
        code, rep, f = self.run_t(b, ["twse_daily", "tpex_daily"], start="2026-12-14", end="2026-12-15")
        self.assertEqual(code, T.EXIT["SOURCE_BLOCKED"])
        self.assertTrue(os.path.exists(self.staging("daily_twse_staging.csv")))
        self.assertFalse(os.path.exists(self.staging("daily_tpex_staging.csv")))
        self.assertTrue(rep["groups"]["daily_twse"]["published"] and not rep["groups"]["daily_tpex"]["published"])

    def test_partial_not_published_unless_allowed_and_flagged_incomplete(self):
        def b(p, q): return (500, b"", 0) if q["date"] == "20261215" else std_behavior(p, q)
        code, rep, f = self.run_t(b, ["twse_daily"], retries=0)
        self.assertFalse(rep["groups"]["daily_twse"]["published"])
        import shutil; shutil.rmtree(os.path.join(self.out, "raw"))
        code, rep, f = self.run_t(b, ["twse_daily"], retries=0, allow_partial=True)
        self.assertTrue(rep["groups"]["daily_twse"]["published"]); self.assertFalse(rep["groups"]["daily_twse"]["complete"])
        self.assertFalse(_rj(self.staging("daily_twse_staging.csv") + ".meta.json")["complete"])

    def test_publish_csv_refuses_empty(self):
        with self.assertRaises(T.DataInvalid): T.publish_csv(self.out, "e.csv", [], T.COLUMNS["daily"], {})
        self.assertFalse(os.path.exists(os.path.join(self.out, "staging", "e.csv")))


class T10_MarketCollision(Base):
    def test_same_symbol_in_both_markets_kept_separate(self):
        code, rep, f = self.run_t(std_behavior, ["twse_daily", "tpex_daily"], start="2026-12-14", end="2026-12-14")
        self.assertEqual(code, 0)
        a = _rt(self.staging("daily_twse_staging.csv")); b = _rt(self.staging("daily_tpex_staging.csv"))
        self.assertIn("TWSE,2026-12-14,2330", a); self.assertNotIn("TPEX", a)
        self.assertIn("TPEX,2026-12-14,2330", b); self.assertNotIn("TWSE", b)
        self.assertNotEqual(a.splitlines()[1].split(",")[3:], b.splitlines()[1].split(",")[3:])  # 欄位語意各自映射

    def test_mixed_market_rows_not_flagged_duplicate(self):
        rows = [{"market": "TWSE", "date": "2026-12-14", "symbol": "2330", "name": "a", "volume_shares": 1, "trades": 1, "value_twd": 1, "open": 1, "high": 1, "low": 1, "close": 1},
                {"market": "TPEX", "date": "2026-12-14", "symbol": "2330", "name": "b", "volume_shares": 2, "trades": 1, "value_twd": 1, "open": 2, "high": 2, "low": 2, "close": 2}]
        st = T.quality_stats(rows, "daily", ("2026-12-14", "2026-12-14"), [])
        self.assertEqual((st["rows"], st["duplicate_keys_conflict"]), (2, 0))

    def test_tpex_column_semantics_not_twse(self):
        code, rep, f = self.run_t(std_behavior, ["tpex_daily"], start="2026-12-14", end="2026-12-14")
        line = _rt(self.staging("daily_tpex_staging.csv")).splitlines()[1].split(",")
        h = _rt(self.staging("daily_tpex_staging.csv")).splitlines()[0].split(",")
        r = dict(zip(h, line)); self.assertEqual((r["open"], r["high"], r["low"], r["close"], r["volume_shares"]), ("49.5", "51.0", "49.0", "50.0", "2000.0"))


class T11_DateTime(unittest.TestCase):
    def test_parse_variants(self):
        for s in ("20261218", "2026-12-18", "2026/12/18", "115/12/18", "1151218", "115-12-18"):
            self.assertEqual(T.parse_date(s), D(2026, 12, 18), s)
        self.assertEqual(T.parse_date("099/01/05"), D(2010, 1, 5))
        self.assertEqual(T.roc_str(D(2026, 12, 18)), "115/12/18"); self.assertEqual(T.roc_str(D(2026, 12, 18), False), "115/12")

    def test_invalid_dates_rejected(self):
        for s in ("", "abc", "2026-13-01", "115/02/30", "20261", "26/12/18x"):
            with self.assertRaises(ValueError, msg=s): T.parse_date(s)

    def test_taipei_conversion(self):
        t = dt.datetime(2026, 12, 18, 17, 30, tzinfo=dt.timezone.utc)
        self.assertEqual(T.stamp(t), {"utc": "2026-12-18T17:30:00Z", "taipei": "2026-12-19T01:30:00+08:00"})
        naive_plus8 = dt.datetime(2026, 12, 19, 1, 30, tzinfo=dt.timezone(dt.timedelta(hours=8)))
        self.assertEqual(T.stamp(naive_plus8)["utc"], "2026-12-18T17:30:00Z")

    def test_request_params_use_roc_for_tpex_and_gregorian_for_twse(self):
        self.assertEqual(T.SOURCES["tpex_daily"].params_fn("2026-12-18")["d"], "115/12/18")
        self.assertEqual(T.SOURCES["twse_daily"].params_fn("2026-12-18")["date"], "20261218")
        self.assertEqual(T.SOURCES["tpex_index"].params_fn("2026-12")["d"], "115/12")

    def test_roc_response_dates_parsed_in_index(self):
        body = json.dumps({"stat": "OK", "fields": ["日期", "開盤指數", "最高指數", "最低指數", "收盤指數"],
                           "data": [["115/12/01", "28,000.00", "28,100.00", "27,900.00", "28,050.00"]]}, ensure_ascii=False).encode()
        o, rows = T.parse_index("TWSE")(body, "2026-12"); self.assertEqual(rows[0]["date"], "2026-12-01"); self.assertEqual(rows[0]["close"], 28050.0)
        with self.assertRaises(T.DataInvalid): T.parse_index("TWSE")(body, "2026-11")

    def test_weekdays_skip_weekend(self):
        self.assertEqual(T.keys_for(T.SOURCES["twse_daily"], D(2026, 12, 18), D(2026, 12, 21)), ["2026-12-18", "2026-12-21"])


class T13_BClass(Base):
    def test_unidentified_sources_exit_nonzero_no_file(self):
        dummy = T.Source("dummy_unidentified", "TWSE", "altered_trading_events", "events", None, T._none, None, note="未識別")
        T.SOURCES["dummy_unidentified"] = dummy
        try:
            code, rep, f = self.run_t(std_behavior, ["dummy_unidentified"])
        finally:
            del T.SOURCES["dummy_unidentified"]
        self.assertEqual(code, T.EXIT["DATA_INVALID"]); self.assertEqual(len(self.srv.hits), 0)
        self.assertEqual(rep["source_runs"]["dummy_unidentified"]["status"], "SOURCE_NOT_IDENTIFIED")
        self.assertEqual(os.listdir(os.path.join(self.out, "staging")) if os.path.isdir(os.path.join(self.out, "staging")) else [], [])

    def test_formerly_unidentified_sources_are_now_registered(self):  # R41 Medium 1
        for sid in ("twse_altered_trading", "tpex_altered_trading", "tpex_delisting"):
            self.assertIsNotNone(T.SOURCES[sid].url, sid); self.assertIsNotNone(T.SOURCES[sid].parser, sid)
        self.assertTrue(T.SOURCES["twse_altered_trading"].url.endswith("/exchangeReport/TWT85U"))
        self.assertTrue(T.SOURCES["tpex_altered_trading"].url.endswith("/openapi/v1/tpex_cmode"))

    def test_snapshot_never_pit_and_pit_incomplete(self):
        snap = json.dumps([{"公司代號": "2330", "公司簡稱": "台積電", "產業別": "24", "上市日期": "19940905", "出表日期": "20261219"}], ensure_ascii=False).encode()
        disp = json.dumps([{"公布日期": "1151210", "證券代號": "1234", "證券名稱": "甲", "處置起迄時間": "115/12/11～115/12/24"},
                           {"公布日期": "1151210", "證券代號": "5678", "證券名稱": "乙", "處置起迄時間": ""}], ensure_ascii=False).encode()
        dl = json.dumps([{"公司代號": "9999", "公司名稱": "丙", "終止上市日期": "1141231"}], ensure_ascii=False).encode()
        def b(p, q):
            return 200, (snap if "t187ap03_L" in p else disp if "punish" in p else dl), 0
        code, rep, f = self.run_t(b, ["twse_listed_current", "twse_disposition", "twse_delisting"])
        v = rep["pit_validation"]
        self.assertFalse(v["pit_complete"]); self.assertEqual(v["research_eligibility"], "BLOCKED")
        self.assertEqual(v["events_missing_effective_from"], 1); self.assertFalse(v["current_snapshot_is_pit"])
        self.assertEqual(rep["overall_research_verdict"], "BLOCKED")
        rows = _rt(self.staging("listed_current_staging.csv")); self.assertIn("false", rows)
        ev = _rt(self.staging("disposition_events_staging.csv")); self.assertIn("true", ev.splitlines()[2] + ev.splitlines()[1])
        self.assertEqual(_rj(self.staging("listed_current_staging.csv") + ".meta.json")["is_pit"], False)

    def test_validate_events_reuse_switch_conflict(self):
        snaps = [{"market": "TWSE", "symbol": "1111", "name": "舊名"}, {"market": "TPEX", "symbol": "1111", "name": "新名"},
                 {"market": "TWSE", "symbol": "2222", "name": "甲"}, {"market": "TPEX", "symbol": "2222", "name": "甲"}]
        disp = [{"symbol": "3333", "market": "TWSE", "event_type": "DISPOSITION", "effective_from": "2026-01-02", "effective_to": "2026-01-10", "announcement_date": "2026-01-01"},
                {"symbol": "3333", "market": "TWSE", "event_type": "DISPOSITION", "effective_from": "2026-01-02", "effective_to": "2026-01-12", "announcement_date": "2026-01-01"}]
        dl = [{"symbol": "3333", "market": "TWSE", "event_type": "DELISTED", "effective_from": "2026-01-02", "effective_to": "", "announcement_date": ""}]
        v = T.validate_events(disp, dl, snaps, {"delisting_full_history": True, "disposition_full_history": True, "universe_pit_history": True})
        self.assertEqual(v["symbol_reuse_candidates"], ["1111"]); self.assertEqual(sorted(v["market_switch_candidates"]), ["1111", "2222"])
        self.assertEqual(v["conflicting_event_types_same_symbol_date"], 1); self.assertEqual(v["disposition_conflicting_effective_to"], 1)
        self.assertTrue(v["pit_complete"])  # 只有在三項覆蓋皆被證明且無缺日期時才為 true

    def test_missing_flag_date_blocks_even_if_coverage_claimed(self):
        disp = [{"symbol": "1", "market": "TWSE", "event_type": "DISPOSITION", "effective_from": "", "effective_to": "", "announcement_date": "2026-01-01"}]
        v = T.validate_events(disp, [], [], {"delisting_full_history": True, "disposition_full_history": True, "universe_pit_history": True})
        self.assertFalse(v["pit_complete"]); self.assertEqual(v["research_eligibility"], "BLOCKED"); self.assertEqual(v["announcement_without_full_effective_range"], 1)


class T14_Safety(unittest.TestCase):
    def test_no_prod_clients_imported(self):
        tree = ast.parse(_rt(os.path.join(HERE, "fetch_tw_market_public_data.py")))
        mods = {n.names[0].name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)} | {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        for bad in ("supabase", "shioaji", "requests", "boto3", "psycopg2", "storage3", "postgrest"):
            self.assertNotIn(bad, mods)

    def test_usage_errors(self):
        for argv in (["--out", "/tmp/x", "--start", "bad", "--end", "2026-01-01"], ["--out", "/tmp/x", "--start", "2026-02-01", "--end", "2026-01-01"],
                     ["--out", "/tmp/x", "--start", "2026-01-01", "--end", "2026-01-02", "--sources", "nope"]):
            self.assertEqual(T.main(argv), T.EXIT["USAGE"])

    def test_source_registry_has_license_and_mapping_version(self):
        for s in T.SOURCES.values():
            self.assertTrue(s.license_url.startswith("https://")); self.assertFalse(s.endpoint_verified_live and s.url is None)
        self.assertEqual(T.MAPPING_VERSION, "r40-map-1")


if __name__ == "__main__":
    unittest.main()
