"""P1-1 資料層：下載上市＋上櫃日 K（未還原與還原）、上市日、下市清單，驗證後寫成 Parquet＋manifest。

本檔分兩層：
  * 純函式（日期／清單解析、K 線驗證與隔離、manifest）：離線單元測試涵蓋。
  * main()：實際下載（yfinance、證交所開放資料），只能在 GitHub Actions 執行（本研究環境連不上這些主機）。
驗證原則（死規則 1）：不合格的列隔離並計數、寫進 manifest，不默默吃進去；同代號下市日互相矛盾者不使用。
公開日誌只印數量（public_log_line），不印代號與價格。
來源：證交所開放資料 t187ap03_L（上市日期，西元 8 碼）、suspendListingCsvAndHtml（終止上市，民國 YYY/MM/DD）。
櫃買中心（上櫃）的上櫃日與終止上櫃清單：開放資料端點目前未能取得，來源未解，manifest 的 gaps 欄位會明列。
"""
import datetime as _dt
import hashlib
import json
import os
import re
import sys

import numpy as np
import pandas as pd

BAR_COLS = ("date", "open", "high", "low", "close", "adj_close", "volume")
_SYM = re.compile(r"^[1-9]\d{3}$")


def valid_symbol(s):
    return isinstance(s, str) and bool(_SYM.match(s))


def parse_roc_date(v):
    """'115/11/18'、'115年09月01日'、'1151215' → date；其他 → None。"""
    if not isinstance(v, str):
        return None
    m = re.match(r"^\s*(\d{2,3})\s*[/年]\s*(\d{1,2})\s*[/月]\s*(\d{1,2})\s*日?\s*$", v) or re.match(r"^\s*(\d{3})(\d{2})(\d{2})\s*$", v)
    if not m:
        return None
    try:
        return _dt.date(int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def parse_ymd8(v):
    if not isinstance(v, str) or not re.fullmatch(r"\d{8}", v.strip()):
        return None
    try:
        return _dt.date(int(v[:4]), int(v[4:6]), int(v[6:8]))
    except ValueError:
        return None


def _rows(rows):
    if rows is None or isinstance(rows, (str, bytes, dict)):
        raise TypeError("rows 必須是清單")
    return list(rows)


def parse_twse_delisting(rows):
    """證交所終止上市清單 → ({代號: 日期}, 報告)。壞列計入 rejected；同代號日期矛盾者整檔不使用並列入 conflicts。"""
    seen, rejected = {}, 0
    for r in _rows(rows):
        if not isinstance(r, dict):
            rejected += 1
            continue
        code, d = r.get("Code"), parse_roc_date(r.get("DelistingDate"))
        if not valid_symbol(code) or d is None:
            rejected += 1
            continue
        seen.setdefault(code, set()).add(d)
    conflicts = sorted(c for c, ds in seen.items() if len(ds) > 1)
    out = {c: next(iter(ds)) for c, ds in seen.items() if len(ds) == 1}
    return out, {"rejected": rejected, "conflicts": conflicts}


def parse_twse_listing(rows):
    """證交所上市公司清單 → ({代號: 上市日}, 報告)。壞列計入 rejected；同代號上市日互相矛盾者整檔不使用並列入 conflicts（語意比照下市清單，不採 first／last-wins）。"""
    seen, rejected = {}, 0
    for r in _rows(rows):
        code, d = (r.get("公司代號"), parse_ymd8(r.get("上市日期"))) if isinstance(r, dict) else (None, None)
        if not valid_symbol(code) or d is None:
            rejected += 1
            continue
        seen.setdefault(code, set()).add(d)
    conflicts = sorted(c for c, ds in seen.items() if len(ds) > 1)
    out = {c: next(iter(ds)) for c, ds in seen.items() if len(ds) == 1}
    return out, {"rejected": rejected, "conflicts": conflicts}


def validate_bars(df, eps=1e-9):
    """回傳 (乾淨 DataFrame 依日期排序, 隔離報告)。不修改輸入。"""
    q = {"quarantined": 0, "reasons": {}}

    def bump(reason, n=1):
        q["quarantined"] += n
        q["reasons"][reason] = q["reasons"].get(reason, 0) + n

    if df is None or any(c not in df.columns for c in BAR_COLS):
        bump("COLUMNS_MISSING")
        return pd.DataFrame(columns=list(BAR_COLS)), q
    d = df[list(BAR_COLS)].copy()
    if len(d) == 0:
        return d, q
    d["date"] = pd.to_datetime(d["date"], errors="coerce")
    bad_date = d["date"].isna()
    if bad_date.any():
        bump("DATE_INVALID", int(bad_date.sum()))
        d = d[~bad_date]
    dup = d.duplicated("date", keep="first")
    if dup.any():
        bump("DUPLICATE_DATE", int(dup.sum()))
        d = d[~dup]
    px = ["open", "high", "low", "close", "adj_close"]
    for c in px + ["volume"]:
        d[c] = pd.to_numeric(d[c], errors="coerce")
    nan_px = d[px].isna().any(axis=1)
    if nan_px.any():
        bump("NAN_PRICE", int(nan_px.sum()))
        d = d[~nan_px]
    inf_px = ~np.isfinite(d[px].to_numpy(dtype="float64")).all(axis=1)   # ±Inf（NaN 已在上一步處理）
    if inf_px.any():
        bump("NONFINITE_PRICE", int(inf_px.sum()))
        d = d[~inf_px]
    badv = d["volume"].isna() | ~np.isfinite(d["volume"].to_numpy(dtype="float64")) | (d["volume"] < 0)
    if badv.any():
        bump("VOLUME_INVALID", int(badv.sum()))
        d = d[~badv]
    incons = ((d[px] <= 0).any(axis=1) | (d["high"] < d["low"] - eps) | (d["close"] > d["high"] + eps) | (d["close"] < d["low"] - eps)
              | (d["open"] > d["high"] + eps) | (d["open"] < d["low"] - eps))
    if incons.any():
        bump("OHLC_INCONSISTENT", int(incons.sum()))
        d = d[~incons]
    return d.sort_values("date").reset_index(drop=True), q


def _frame_sha(df):
    return hashlib.sha256(df.to_csv(index=False, date_format="%Y-%m-%d").encode("utf-8")).hexdigest()


def build_manifest(frames, quarantine, run_utc, gaps=None):
    syms = {}
    for s in sorted(frames):
        f = frames[s]
        syms[s] = {"rows": int(len(f)), "first": None if len(f) == 0 else str(pd.Timestamp(f["date"].min()).date()),
                   "last": None if len(f) == 0 else str(pd.Timestamp(f["date"].max()).date()),
                   "sha256": _frame_sha(f), "quarantine": (quarantine or {}).get(s, {"quarantined": 0, "reasons": {}})}
    return {"version": 1, "run_utc": run_utc, "n_symbols": len(syms), "symbols": syms, "gaps": list(gaps or [])}


def public_log_line(m):
    rows = sum(v["rows"] for v in m["symbols"].values())
    q = sum(v["quarantine"].get("quarantined", 0) for v in m["symbols"].values())
    return f"[歷史資料] 檔數={m['n_symbols']} 筆數={rows} 隔離={q} 缺漏來源={len(m['gaps'])}"


# ---------------------------------------------------------------- 實際下載（只在 Actions 執行）
def _get_json(url, timeout=60):
    import requests
    r = requests.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0 (research; low-frequency)"})
    r.raise_for_status()
    return r.json()


def _download_symbol(sym, start, end):
    import yfinance as yf
    for suffix in (".TW", ".TWO"):
        t = yf.download(sym + suffix, start=start, end=end, auto_adjust=False, progress=False, threads=False)
        if t is not None and len(t) > 0:
            t = t.copy()
            if isinstance(t.columns, pd.MultiIndex):
                t.columns = t.columns.get_level_values(0)
            t = t.reset_index().rename(columns={"Date": "date", "Open": "open", "High": "high", "Low": "low", "Close": "close", "Adj Close": "adj_close", "Volume": "volume"})
            t["suffix"] = suffix
            return t
    return None


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--start", default="2020-12-01")
    ap.add_argument("--end", default="2026-12-01")
    ap.add_argument("--symbols-file", default="")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args(argv)
    os.makedirs(os.path.join(a.out, "prices"), exist_ok=True)
    gaps = ["TPEX_LISTING_DATES_SOURCE_UNRESOLVED", "TPEX_DELISTING_SOURCE_UNRESOLVED"]
    listing, lrep = parse_twse_listing(_get_json("https://openapi.twse.com.tw/v1/opendata/t187ap03_L"))
    delisting, drep = parse_twse_delisting(_get_json("https://openapi.twse.com.tw/v1/company/suspendListingCsvAndHtml"))
    if lrep["conflicts"]:
        gaps.append("TWSE_LISTING_CONFLICTS=%d" % len(lrep["conflicts"]))
    if drep["conflicts"]:
        gaps.append("TWSE_DELISTING_CONFLICTS=%d" % len(drep["conflicts"]))
    # 下載母體＝有效上市代號 ∪ 有效下市代號（∪ 明確 symbols-file）：只在下市清單的代號也要嘗試下載，避免存活偏差
    syms = set(listing) | set(delisting)
    extra = set()
    if a.symbols_file:
        extra = {x.strip() for x in open(a.symbols_file, encoding="utf-8").read().replace(",", "\n").split() if valid_symbol(x.strip())}
        syms |= extra
    syms = sorted(syms)
    if not listing and not extra:
        gaps.append("LISTING_EMPTY_NO_SYMBOLS_FILE")   # 上市清單來源漂移／空包：不得只用下市清單當完整母體
        syms = []
    if a.limit > 0:
        syms = syms[:a.limit]
    frames, quar = {}, {}
    for i, s in enumerate(syms):
        try:
            raw = _download_symbol(s, a.start, a.end)
        except Exception:  # noqa: BLE001 — 單檔失敗不中斷，列入缺漏
            raw = None
        if raw is None:
            gaps.append("NO_DATA")
            continue
        clean, q = validate_bars(raw)
        if len(clean) == 0:
            gaps.append("NO_VALID_ROWS")
        frames[s], quar[s] = clean, q
        clean.to_parquet(os.path.join(a.out, "prices", f"{s}.parquet"), index=False)
    has_valid = any(len(f) > 0 for f in frames.values())
    if not has_valid:
        gaps.append("NO_VALID_FRAMES")
    m = build_manifest(frames, quar, _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"), gaps)
    json.dump(m, open(os.path.join(a.out, "manifest.json"), "w", encoding="utf-8"), ensure_ascii=False, sort_keys=True)
    json.dump({k: str(v) for k, v in listing.items()}, open(os.path.join(a.out, "listing.json"), "w"), sort_keys=True)
    json.dump({k: str(v) for k, v in delisting.items()}, open(os.path.join(a.out, "delisting.json"), "w"), sort_keys=True)
    print(public_log_line(m))
    if not has_valid:
        gaps_summary = sorted({g.split("=")[0] for g in gaps})
        print("[歷史資料] 失敗：沒有任何非空有效資料（缺漏類別=%s）；不得上傳" % ",".join(gaps_summary))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
