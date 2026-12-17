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
print(f"斷言 {N[0]}；失敗 {len(FAILS)}")
for f_ in FAILS: print("FAIL", f_)
sys.exit(1 if FAILS else 0)
