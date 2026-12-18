"""P1-1 資料層（離線部分）：日期解析、清單解析、K 線驗證與隔離、manifest。"""
import sys, datetime as dt, json
import pandas as pd
import bt_history_download as h
FAILS = []; N = [0]
def check(name, cond, detail=""):
    N[0] += 1
    if not cond: FAILS.append(f"{name} {detail}")
D = dt.date
# ROC 與西元日期
check("roc/slash", h.parse_roc_date("115/11/18") == D(2026,11,18))
check("roc/cjk", h.parse_roc_date("115年09月01日") == D(2026,9,1))
check("roc/7digit", h.parse_roc_date("1151215") == D(2026,12,15))
for b in ("", None, "abc", "115/13/01", "115/02/30", 1151215, "99/1/1x"):
    check(f"roc/bad-{b!r}", h.parse_roc_date(b) is None)
check("ymd8", h.parse_ymd8("19620209") == D(1962,2,9) and h.parse_ymd8("2026-1-1") is None and h.parse_ymd8(None) is None and h.parse_ymd8("20261301") is None)
# 下市清單（欄位與樣本取自 TWSE openapi 實際回應結構）
rows = [{"DelistingDate":"115/11/18","Company":"永冠-KY","Code":"1589"}, {"DelistingDate":"115/09/01","Company":"三商壽","Code":"2867"},
        {"DelistingDate":"bad","Company":"x","Code":"1111"}, {"DelistingDate":"115/01/01","Company":"y","Code":""}, "notdict", {"DelistingDate":"115/01/01","Company":"z","Code":"abc!"}]
dl, rep = h.parse_twse_delisting(rows)
check("delist/ok", dl == {"1589": D(2026,11,18), "2867": D(2026,9,1)} and rep["rejected"] == 4, str((dl, rep)))
dup = h.parse_twse_delisting([{"DelistingDate":"115/01/01","Code":"1234"}, {"DelistingDate":"115/02/01","Code":"1234"}])
check("delist/dup-conflict", dup[0] == {} and dup[1]["conflicts"] == ["1234"], str(dup))     # 同代號日期互相矛盾 → 不使用（死規則 3）
check("delist/dup-same", h.parse_twse_delisting([{"DelistingDate":"115/01/01","Code":"1234"}]*2)[0] == {"1234": D(2026,1,1)})
try: h.parse_twse_delisting(None); check("delist/none", False)
except TypeError: check("delist/none", True)
lst, lrep = h.parse_twse_listing([{"公司代號":"1101","上市日期":"19620209"}, {"公司代號":"2330","上市日期":"19941105"}, {"公司代號":"9999","上市日期":""}, {"公司代號":"1102"}])
check("listing/ok", lst == {"1101": D(1962,2,9), "2330": D(1994,11,5)} and lrep["rejected"] == 2, str((lst, lrep)))
# K 線驗證
def frame(**kw):
    d = pd.DataFrame({"date": pd.bdate_range("2026-01-05", periods=5), "open": [10,10.1,10.2,10.3,10.4], "high": [10.5]*5, "low": [9.8]*5,
                      "close": [10.1,10.2,10.3,10.4,10.5], "adj_close": [9.9]*5, "volume": [1000]*5})
    for k, v in kw.items(): d[k] = v
    return d
c, q = h.validate_bars(frame())
check("bars/clean", len(c) == 5 and q["quarantined"] == 0)
f = frame(); f.loc[2, ["open","high","low","close","adj_close"]] = None; f.loc[2, "volume"] = 0
c, q = h.validate_bars(f); check("bars/nan-row", len(c) == 4 and q["quarantined"] == 1 and q["reasons"].get("NAN_PRICE") == 1, str(q))
f = frame(); f.loc[1, "high"] = 9.0
c, q = h.validate_bars(f); check("bars/high<low", len(c) == 4 and q["reasons"].get("OHLC_INCONSISTENT") == 1, str(q))
f = frame(); f.loc[3, "close"] = 11.0
c, q = h.validate_bars(f); check("bars/close-out-of-range", len(c) == 4 and q["reasons"].get("OHLC_INCONSISTENT") == 1)
f = frame(); f.loc[0, "close"] = -1
c, q = h.validate_bars(f); check("bars/nonpos", len(c) == 4)
f = frame(); f.loc[0, "volume"] = -5
c, q = h.validate_bars(f); check("bars/neg-vol", len(c) == 4 and q["reasons"].get("VOLUME_INVALID") == 1)
dupf = pd.concat([frame(), frame().iloc[:1]])
c, q = h.validate_bars(dupf); check("bars/dup", len(c) == 5 and q["reasons"].get("DUPLICATE_DATE") == 1)
c, q = h.validate_bars(frame().iloc[::-1]); check("bars/sorted", list(c["date"]) == sorted(c["date"]))
c, q = h.validate_bars(frame().drop(columns=["adj_close"])); check("bars/missing-col", len(c) == 0 and q["reasons"].get("COLUMNS_MISSING") == 1)
c, q = h.validate_bars(frame().iloc[0:0]); check("bars/empty", len(c) == 0 and q["quarantined"] == 0)
src = frame(); snap = src.copy(); h.validate_bars(src); check("bars/immutable", src.equals(snap))
# manifest
m = h.build_manifest({"1101": frame(), "2330": frame().iloc[:3]}, {"1101": {"quarantined": 0, "reasons": {}}}, run_utc="2026-12-17T00:00:00+00:00")
check("manifest/fields", m["n_symbols"] == 2 and m["symbols"]["1101"]["rows"] == 5 and m["symbols"]["2330"]["first"] == "2026-01-05" and len(m["symbols"]["1101"]["sha256"]) == 64)
check("manifest/deterministic", m == h.build_manifest({"2330": frame().iloc[:3], "1101": frame()}, {"1101": {"quarantined": 0, "reasons": {}}}, run_utc="2026-12-17T00:00:00+00:00"))
check("manifest/hash-changes", h.build_manifest({"1101": frame(close=[10.1,10.2,10.3,10.4,10.6])}, {}, run_utc="x")["symbols"]["1101"]["sha256"] != m["symbols"]["1101"]["sha256"])
check("manifest/json", json.loads(json.dumps(m)) == m)
check("manifest/no-prices-in-log", "close" not in h.public_log_line(m) and "1101" not in h.public_log_line(m))
check("symbols/valid", h.valid_symbol("2330") and h.valid_symbol("00878") is False and h.valid_symbol("23A0") is False and h.valid_symbol(None) is False)

# ======================================================================== R34 五項 Medium（先紅後綠）
import contextlib, io, math, os, tempfile
INF = float("inf")
PXC = ["open", "high", "low", "close", "adj_close"]
def ffl(**kw):
    f_ = frame(**kw); f_[PXC + ["volume"]] = f_[PXC + ["volume"]].astype(float); return f_
# M1 非有限數值：OHLC／adj_close／volume 的 ±Inf 整列隔離；volume=0 合法；NaN 舊語意不變
for col in PXC + ["volume"]:
    for v, nm in ((INF, "+Inf"), (-INF, "-Inf")):
        f = ffl(); f.loc[2, col] = v
        c, q = h.validate_bars(f)
        want = "VOLUME_INVALID" if col == "volume" else "NONFINITE_PRICE"
        check(f"M1/{col}/{nm}/isolated", len(c) == 4 and q["quarantined"] == 1 and q["reasons"].get(want) == 1, str((len(c), q)))
        ok_all_finite = all(math.isfinite(x) for x in c[PXC + ["volume"]].to_numpy().ravel())
        check(f"M1/{col}/{nm}/output-finite", ok_all_finite)
f = ffl(volume=[0, 0, 0, 0, 0]); c, q = h.validate_bars(f)
check("M1/volume-zero-valid", len(c) == 5 and q["quarantined"] == 0, str(q))
f = ffl(); f.loc[1, "close"] = float("nan"); c, q = h.validate_bars(f)
check("M1/nan-price-semantics", len(c) == 4 and q["reasons"] == {"NAN_PRICE": 1}, str(q))
f = ffl(); f.loc[1, "volume"] = float("nan"); c, q = h.validate_bars(f)
check("M1/nan-volume-semantics", len(c) == 4 and q["reasons"] == {"VOLUME_INVALID": 1}, str(q))
f = ffl(); f.loc[0, "open"] = INF; f.loc[3, "volume"] = INF; c, q = h.validate_bars(f)
check("M1/multi-rows", len(c) == 3 and q["quarantined"] == 2, str(q))

# main() 離線重現：換掉網路與下載函式，不連任何外部主機
def _raw(sym, start=None, end=None, bad=False):
    d = frame(); d["suffix"] = ".TW"
    if bad:
        for c_ in PXC: d[c_] = float("nan")
    return d
LST = lambda *codes: [{"公司代號": c_, "上市日期": "20000101"} for c_ in codes]
DLT = lambda *codes: [{"Code": c_, "DelistingDate": "115/01/01"} for c_ in codes]
def run_main(listing, delisting, downloader, extra=(), symbols=None):
    out = tempfile.mkdtemp()
    orig = (h._get_json, h._download_symbol)
    def gj(url, timeout=60):
        r = listing if "t187ap03_L" in url else delisting
        if isinstance(r, Exception): raise r
        return r
    h._get_json, h._download_symbol = gj, downloader
    argv = ["--out", out] + list(extra)
    if symbols is not None:
        sf = os.path.join(out, "syms.txt"); open(sf, "w").write(symbols); argv += ["--symbols-file", sf]
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = h.main(argv)
    finally:
        h._get_json, h._download_symbol = orig
    mf = os.path.join(out, "manifest.json")
    man = json.load(open(mf, encoding="utf-8")) if os.path.exists(mf) else None
    return rc, out, man, buf.getvalue()
def _boom(sym, start, end): raise RuntimeError("download failed")
def _none(sym, start, end): return None
def _allnan(sym, start, end): return _raw(sym, bad=True)
def _ok(sym, start, end): return _raw(sym)

# M2 空包與全部失敗 → 非零；有至少一檔有效 → 0
rc, out, man, log = run_main([], [], _ok)
check("M2/empty-listing-no-symbols-file", rc != 0, f"rc={rc}")
rc, out, man, log = run_main([{"code": "1101", "date": "20000101"}, {"x": 1}], [], _ok)
check("M2/listing-all-rejected", rc != 0, f"rc={rc}")
rc, out, man, log = run_main(LST("1101", "2330"), [], _boom)
check("M2/all-downloads-raise", rc != 0, f"rc={rc}")
rc, out, man, log = run_main(LST("1101", "2330"), [], _none)
check("M2/all-downloads-empty", rc != 0, f"rc={rc}")
rc, out, man, log = run_main(LST("1101", "2330"), [], _allnan)
check("M2/all-zero-valid-rows", rc != 0, f"rc={rc}")
check("M2/diagnostics-written", man is not None and "NO_VALID_FRAMES" in man["gaps"] and man["n_symbols"] >= 0, str(man and man["gaps"][:4]))
rc, out, man, log = run_main([], [], _ok, symbols="1101\n")
check("M2/symbols-file-success-exit0", rc == 0 and man["n_symbols"] == 1, f"rc={rc}")
rc, out, man, log = run_main(LST("1101", "2330"), [], lambda s, a, b: _raw(s) if s == "1101" else None)
check("M2/partial-success-exit0", rc == 0 and list(man["symbols"]) == ["1101"] and "NO_DATA" in man["gaps"], f"rc={rc}")
rc, out, man, log = run_main(LST("1101", "2330"), [], lambda s, a, b: _raw(s) if s == "1101" else _raw(s, bad=True))
check("M2/one-valid-one-zero-exit0", rc == 0 and man["symbols"]["1101"]["rows"] == 5, f"rc={rc}")
check("M2/log-counts-only", "1101" not in log and "close" not in log, log)

# M4 上市日衝突：同代號不同上市日整體排除並計數；相同重複列去重；不採 first/last-wins
base_rows = [{"公司代號": "1101", "上市日期": "19620209"}, {"公司代號": "1101", "上市日期": "19620209"}]
confl = [{"公司代號": "2330", "上市日期": "19941105"}, {"公司代號": "2330", "上市日期": "19941106"}]
for nm, rows_ in (("order-a", base_rows + confl), ("order-b", confl[::-1] + base_rows)):
    L, R = h.parse_twse_listing(rows_)
    check(f"M4/{nm}/dedupe-and-exclude", L == {"1101": D(1962, 2, 9)} and "2330" not in L, str(L))
    check(f"M4/{nm}/conflicts-reported", R.get("conflicts") == ["2330"] and R["rejected"] == 0, str(R))
L, R = h.parse_twse_listing([{"公司代號": "2330", "上市日期": "19941105"}, {"公司代號": "2330", "上市日期": "bad"}])
check("M4/invalid-date-not-conflict", L == {"2330": D(1994, 11, 5)} and R.get("conflicts") == [] and R["rejected"] == 1, str((L, R)))
seen = []
rc, out, man, log = run_main(base_rows + confl, [], lambda s, a, b: (seen.append(s), _raw(s))[1])
check("M4/main-excludes-conflict", seen == ["1101"] and "2330" not in man["symbols"], str(seen))
check("M4/main-gap-count-only", "TWSE_LISTING_CONFLICTS=1" in man["gaps"] and not any("2330" in g_ for g_ in man["gaps"]), str(man["gaps"]))
check("M4/listing-json-excludes", "2330" not in json.load(open(os.path.join(out, "listing.json"))))

# M5 下市股存活偏差：下載母體 = 有效 listing ∪ 有效 delisting（∪ symbols-file）
seen = []
rc, out, man, log = run_main(LST("1101"), DLT("1589", "2867"), lambda s, a, b: (seen.append(s), _raw(s))[1])
check("M5/universe-union", sorted(seen) == ["1101", "1589", "2867"] and rc == 0, str(seen))
check("M5/delisted-in-manifest", sorted(man["symbols"]) == ["1101", "1589", "2867"])
seen = []
rc, out, man, log = run_main(LST("1101"), DLT("1589", "2867", "bad!"), lambda s, a, b: (seen.append(s), (_raw(s) if s != "1589" else None))[1])
check("M5/delisted-no-data-failclosed", rc == 0 and "1589" not in man["symbols"] and man["gaps"].count("NO_DATA") == 1 and "1589" in seen, str((man["gaps"], seen)))
check("M5/invalid-delist-code-not-attempted", "bad!" not in seen)
seen = []
rc, out, man, log = run_main(LST("1101"), DLT("1101", "1589"), lambda s, a, b: (seen.append(s), _raw(s))[1])
check("M5/overlap-no-dup", sorted(seen) == ["1101", "1589"], str(seen))
seen = []
rc, out, man, log = run_main(LST("1101"), DLT("1589"), lambda s, a, b: (seen.append(s), _raw(s))[1], symbols="2330\n")
check("M5/symbols-file-still-unioned", sorted(seen) == ["1101", "1589", "2330"], str(seen))
rc, out, man, log = run_main(LST("1101"), DLT("1234") + [{"Code": "1234", "DelistingDate": "115/02/01"}], _ok)
check("M5/conflicting-delisting-not-used", sorted(man["symbols"]) == ["1101"], str(sorted(man["symbols"])))

# workflow 靜態檢查（M2／M3：不得在下載失敗後上傳；上傳用 strict；權限與 secrets 範圍）
import yaml
_wf_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".github", "workflows", "bt_history_download.yml")
_wf_txt = open(_wf_path, encoding="utf-8").read()
_wf = yaml.safe_load(_wf_txt)
_steps = _wf["jobs"]["download"]["steps"]
_dl = [i for i, s_ in enumerate(_steps) if "bt_history_download.py" in str(s_.get("run", ""))]
_up = [i for i, s_ in enumerate(_steps) if "bt_cache_store.py" in str(s_.get("run", ""))]
check("WF/permissions-contents-read-only", _wf["permissions"] == {"contents": "read"}, str(_wf.get("permissions")))
check("WF/download-before-upload", len(_dl) == 1 and len(_up) == 1 and _dl[0] < _up[0])
check("WF/upload-strict", len(_up) == 1 and "--strict" in _steps[_up[0]]["run"] and "push hist_out" in _steps[_up[0]]["run"], str([_steps[i].get("run") for i in _up]))
check("WF/upload-not-conditional-always", len(_up) == 1 and "if" not in _steps[_up[0]])
check("WF/secrets-only-in-upload-step", all(("secrets." not in str(s_)) == (i not in _up) for i, s_ in enumerate(_steps)), "secrets 出現位置不符")
check("WF/download-step-no-secret", all("secrets." not in str(_steps[i]) for i in _dl))
check("WF/no-continue-on-error", "continue-on-error" not in _wf_txt)

print(f"斷言 {N[0]}；失敗 {len(FAILS)}")
for f_ in FAILS: print("FAIL", f_)
sys.exit(1 if FAILS else 0)
