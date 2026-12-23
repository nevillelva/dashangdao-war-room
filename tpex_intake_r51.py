# -*- coding: utf-8 -*-
"""【R51】上櫃官方年度表收件與驗證（只讀本機檔案，不連網，不自動下載）。

用法：python3 tpex_intake_r51.py --r49 ../r49_data --unavailable ../r50_data/actions/unavailable.csv --out <輸出目錄>
檔案放置：<r49>/official/tpex_actions/{exDailyQ|revivt|pvChgRslt}_{2019..2026}.csv（或 .json）
檢查：檔名／年份、查詢起訖涵蓋整年（2026 至 04-30）、欄名可辨識（不猜欄名）、日期落在區間、
      代號正規化、重複列、與 61 檔隔離代號的覆蓋、逐檔 SHA256。結果寫 tpex_intake_report.json／.csv
      與 tpex_manual_download.csv（缺件或不合格者，附頁面網址與放置路徑）。
不合格檔不刪除、不改名；本工具不改 R49/R50 任何檔案。
"""
import argparse, csv, json, os, unicodedata
from collections import Counter

import restore_r49 as r49
import restore_r50 as r50

PAGES = {"exDailyQ": ("除權息", "https://www.tpex.org.tw/zh-tw/announce/market/ex/cal.html"),
         "revivt": ("減資恢復買賣參考價", "https://www.tpex.org.tw/zh-tw/announce/market/reduction/reference.html"),
         "pvChgRslt": ("變更面額", "https://www.tpex.org.tw/zh-tw/announce/market/change/reference.html")}
FOLDER = "official/tpex_actions"


def expected_files():
    out = []
    for t, (label, url) in PAGES.items():
        for y in r49.YEARS:
            out.append({"file": f"{t}_{y}", "table": t, "label": label, "year": y, "page_url": url,
                        "range_start": f"{y}-01-01", "range_end": "2026-04-30" if y == 2026 else f"{y}-12-31",
                        "target": f"r49_data/{FOLDER}/{t}_{y}.csv"})
    return out


def norm_symbol(s):
    s = unicodedata.normalize("NFKC", str(s or "")).strip()
    if s.startswith('="') and s.endswith('"'):
        s = s[2:-1]
    return s.strip().strip('"').strip()


def duplicates(rows):
    c = Counter((norm_symbol(r["symbol"]), r["ex_date"]) for r in rows)
    return sorted(k for k, n in c.items() if n > 1)


def symbol_coverage(rows, symbols):
    ev = Counter(norm_symbol(r["symbol"]) for r in rows)
    hit = {s: ev[s] for s in sorted(symbols) if ev[s]}
    return {"present": sorted(hit), "absent": sorted(s for s in symbols if not ev[s]), "events": hit}


def scan(r49_dir, symbols):
    files, manual = [], []
    for e in expected_files():
        rec = dict(e, status="missing", path="", sha256="", rows="", query_start="", query_end="",
                   duplicates="", symbols_present="", error="尚未取得")
        paths = [os.path.join(r49_dir, FOLDER, e["file"] + x) for x in (".csv", ".json")]
        paths = [p for p in paths if os.path.isfile(p)]
        if paths:
            p = paths[0]
            rec.update(path=os.path.relpath(p, r49_dir), sha256=r49.sha(p), error="")
            try:
                a, b, n = r50.check_file(p, e["table"], e["year"])
                fields, data = r49._read_table_file(p)
                got = r49.parse_table(fields, data, p, e["table"]) if data else []
                dup = duplicates(got)
                cov = symbol_coverage(got, symbols)
                rec.update(status="valid" if not dup else "invalid", rows=n, query_start=a, query_end=b,
                           duplicates=";".join(f"{s}@{d}" for s, d in dup), symbols_present=";".join(cov["present"]),
                           error="" if not dup else "有重複列")
            except Exception as ex:  # 欄名不認得、起訖不足、矛盾等一律 invalid，保留原因
                rec.update(status="invalid", error=f"{type(ex).__name__}: {ex}")
        if rec["status"] != "valid":
            manual.append({k: rec[k] for k in ("file", "label", "year", "range_start", "range_end", "page_url", "target",
                                                "status", "error")})
        files.append(rec)
    summ = Counter(r["status"] for r in files)
    return {"summary": {"expected": len(files), "valid": summ["valid"], "invalid": summ["invalid"],
                        "missing": summ["missing"]}, "files": files, "manual_download": manual}


def _write(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        if rows:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader(); w.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--r49", required=True)
    ap.add_argument("--unavailable", help="R50 unavailable.csv（取 61 檔代號）")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    syms = set()
    if a.unavailable:
        with open(a.unavailable, encoding="utf-8") as fh:
            syms = {norm_symbol(r["symbol"]) for r in csv.DictReader(fh)}
    rep = scan(a.r49, syms)
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "tpex_intake_report.json"), "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=1)
    _write(os.path.join(a.out, "tpex_intake_report.csv"), rep["files"])
    _write(os.path.join(a.out, "tpex_manual_download.csv"), rep["manual_download"])
    print(json.dumps(rep["summary"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
