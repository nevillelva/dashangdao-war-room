# -*- coding: utf-8 -*-
"""【R54】用 R47 既有的證交所官方網址原始月檔（JSON）驗證匯入器版面。不連網；行情只進暫存目錄，結束即刪，輸出不含任何價格。

用法：python verify_real_r54.py --data <R47 套件>/raw --out <輸出目錄> [--symbols 0050 2330]
<data>/ 需有 manifest.json（每檔網址、HTTP 狀態、列數）、raw/<代號>_<年月>.json、std/<代號>.csv。
每檔檢查：manifest 記錄 HTTP 200、匯入器整檔接受且 0 拒收、代號年月與檔名相同、列數與 manifest 相同；再逐列比對標準化 CSV 的開高低收量。
結束碼：0 全過、1 有任何不符。【R55】來源標籤改用 official_archived_response（程式抓取後封存），網址、時間、雜湊取自 R47 manifest。
"""
import argparse
import csv
import json
import os
import sys
import tempfile
from decimal import Decimal

import official_import_r53 as M

FIELDS = "symbol month file sha256 url manifest_http manifest_rows accepted rejected header result".split()
KEYS = ("open", "high", "low", "close", "volume")
LIMITS = ("這些檔是證交所 STOCK_DAY 端點的 JSON 回應，可證明標題、欄名、民國日期、千分位、單位與註腳能正確讀取；"
          "不能證明網站「下載 CSV」檔的 Big5 編碼、引號與空欄排列相容，也不涵蓋櫃買檔。檔案沒有簽章，出處依 R47 manifest 記錄。")


def _std(path):
    with open(path, encoding="utf-8", newline="") as f:
        return {r["date"]: tuple(Decimal(r[k]) for k in KEYS) for r in csv.DictReader(f)}


def verify(data, out, symbols):
    man = os.path.join(data, "manifest.json")
    with open(man, encoding="utf-8") as f:
        items = {i["symbol"]: i for i in json.load(f)["items"]}
    rows, per, ok = [], [], True
    with tempfile.TemporaryDirectory() as store:
        for s in symbols:
            mine = []
            for m in items.get(s, {"months": []})["months"]:
                name = f"{s}_{m['ym']}.json"
                p = os.path.join(data, "raw", name)
                rec = dict.fromkeys(FIELDS, "") | {"symbol": s, "month": m["ym"], "file": name, "url": m["url"], "manifest_http": m["http"], "manifest_rows": m["rows"]}
                mine.append(rec)
                if not os.path.isfile(p):
                    rec["result"] = "缺檔"
                    continue
                r = M.import_file(p, store, "TWSE", M.ARCHIVED, archive_manifest=man, archive_location="R47 raw/manifest.json")
                rec.update(sha256=r["sha256"], accepted=r["accepted"], rejected=r["rejected"], header="、".join(v["header"] for v in r["field_mapping"].values()))
                bad = [f"{x['code']}：{x['detail']}" for x in r["fatal"]]
                if not bad:
                    month = f"{m['ym'][:4]}-{m['ym'][4:]}"
                    bad += [t for t, wrong in (("HTTP 不是 200", m["http"] != 200), ("有拒收列", r["status"] != "imported"), ("代號不同", r["symbols"] != [s]),
                                               ("年月不同", r["declared"]["month"] != month), ("列數與 manifest 不同", r["accepted"] != m["rows"])) if wrong]
                rec["result"] = "；".join(bad) or "通過"
            got = {r["date"]: tuple(Decimal(r["official_" + k]) if r["official_" + k] else None for k in KEYS)
                   for r in M.load_official(store) if r["symbol"] == s}
            sp = os.path.join(data, "std", s + ".csv")
            std = _std(sp) if os.path.isfile(sp) else {}
            diff = sum(got.get(d) != std.get(d) for d in set(got) | set(std))
            passed = sum(r["result"] == "通過" for r in mine)
            per.append({"symbol": s, "files": len(mine), "passed": passed, "rows": len(got), "rejected": sum(r["rejected"] or 0 for r in mine), "std_diff": diff})
            ok = ok and mine and got and passed == len(mine) and diff == 0
            rows += mine
    n, k = len(rows), sum(r["result"] == "通過" for r in rows)
    summary = {"result": "通過" if ok else "失敗", "symbols": per, "limits": LIMITS,
               "summary": f"R47 既有證交所官方網址原始月檔 {n} 個，匯入器通過 {k} 個，共 {sum(p['rows'] for p in per)} 列；"
                          f"與 R47 標準化 CSV 的開高低收量不同 {sum(p['std_diff'] for p in per)} 列。"}
    os.makedirs(out, exist_ok=True)
    M.write_atomic(os.path.join(out, "real_files.csv"), b"\xef\xbb\xbf" + M.csv_data(rows, FIELDS))
    M.write_atomic(os.path.join(out, "summary.json"), json.dumps(summary, ensure_ascii=False, indent=1).encode("utf-8"))
    print(f"真檔驗證：{summary['result']}。{summary['summary']}")
    for r in [r for r in rows if r["result"] != "通過"][:20]:
        print(f"  {r['file']}：{r['result']}")
    print("限制：" + LIMITS)
    return 0 if ok else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--symbols", nargs="+", default=["0050", "2330"])
    a = ap.parse_args()
    raise SystemExit(verify(a.data, a.out, a.symbols))
