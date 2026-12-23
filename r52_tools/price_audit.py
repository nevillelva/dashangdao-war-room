# -*- coding: utf-8 -*-
"""【R52】價格來源核對（只讀；不改 R49/R50 原件）。

對 r48_data/raw 每一檔：
  1. 檔案雜湊對 R49 coverage.csv 的 raw_sha256；逐列 source 欄位分類（鏡像上市／鏡像上櫃／證交所網址）與 commit。
  2. 每一列鏡像價回到上游 joy40217/TWSE-daily 指定 commit 的原檔（--mirror 為該 commit 的檢出目錄）逐欄比對
     開高低收、成交股數、成交金額。
  3. 缺日：以 TAIEX（證交所網址）交易日為曆，檢查首末日之間缺的日子，並查上游當日檔是否其實有該代號。
控制組：0050、2330 的證交所網址價 vs 上游鏡像同日列（同一管線若正確，兩者應一致），另比對交易日集合。

用法：python3 price_audit.py --raw r48_data/raw --coverage r49_data/actions/coverage.csv --mirror <檢出目錄> \
        --commit <40 碼 commit> --pool <pool161.txt> --out <目錄>
"""
import argparse
import csv
import glob
import hashlib
import os
import subprocess
from collections import Counter, defaultdict

FIELDS = (("open", "OpeningPrice"), ("high", "HighestPrice"), ("low", "LowestPrice"), ("close", "ClosingPrice"),
          ("volume", "TradeVolume"), ("value", "TradeValue"))
OFFICIAL_PREFIX = "https://www.twse.com.tw/"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def num(x):
    x = (x or "").strip().replace(",", "")
    if x in ("", "--", "---", "----", "X", "nan", "None"):
        return None
    try:
        return round(float(x), 6)
    except ValueError:
        return None


def roc_to_iso(s):
    s = s.strip()
    if "-" in s:
        return s
    y, m, d = int(s[:-4]) + 1911, s[-4:-2], s[-2:]
    return f"{y}-{m}-{d}"


class Mirror:
    """讀上游檢出目錄的日檔（以相對路徑快取：{代號: 列}）。"""

    def __init__(self, root):
        self.root, self.cache = root, {}

    def day(self, rel):
        if rel not in self.cache:
            p = os.path.join(self.root, rel)
            rows = {}
            if os.path.isfile(p):
                with open(p, encoding="utf-8-sig", newline="") as f:
                    for r in csv.DictReader(f):
                        rows[r["Code"].strip()] = r
            self.cache[rel] = rows if os.path.isfile(p) else None
        return self.cache[rel]

    def twse_rel(self, date):
        return f"data/stock_day_all/{date[:4]}/{date}.csv"


def parse_source(src):
    if src.startswith(OFFICIAL_PREFIX):
        return "official_twse_url", "", ""
    if src.startswith("joy40217/TWSE-daily@"):
        head, rel = src.split(":", 1)
        commit = head.split("@", 1)[1]
        kind = "mirror_tpex" if rel.startswith("data/tpex_stock_day_all/") else "mirror_twse"
        return kind, commit, rel
    return "other", "", ""


def compare_row(raw, up):
    """回傳 (狀態, 欄位差異 dict)。"""
    diffs = {}
    blanked = False
    for a, b in FIELDS:
        x, y = num(raw.get(a)), num(up.get(b))
        if x is None and y is not None:
            blanked = True
            diffs[a] = (raw.get(a), up.get(b))
        elif x != y:
            diffs[a] = (raw.get(a), up.get(b))
    if not diffs:
        return "match", diffs
    return ("raw_blanked" if blanked and all(num(raw.get(k)) is None for k in diffs) else "mismatch"), diffs


def main(a):
    os.makedirs(a.out, exist_ok=True)
    mir = Mirror(a.mirror)
    pool = set(open(a.pool).read().split()) if a.pool else set()
    cov = {}
    with open(a.coverage, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            cov[r["symbol"]] = r
    taiex = []
    with open(os.path.join(a.raw, "TAIEX.csv"), encoding="utf-8", newline="") as f:
        taiex = [r["date"] for r in csv.DictReader(f)]
    cal = sorted(set(taiex))
    files_used = Counter()
    per, diffs_out, gaps_out = [], [], []
    for path in sorted(glob.glob(os.path.join(a.raw, "*.csv"))):
        sym = os.path.basename(path)[:-4]
        if sym == "TAIEX":
            continue
        with open(path, encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        kinds, commits, st = Counter(), Counter(), Counter()
        fieldbad, maxdiff = Counter(), 0.0
        for r in rows:
            kind, commit, rel = parse_source(r["source"])
            kinds[kind] += 1
            if commit:
                commits[commit] += 1
            if kind.startswith("mirror"):
                files_used[rel] += 1
                day = mir.day(rel)
                if day is None:
                    st["upstream_file_missing"] += 1
                    continue
                up = day.get(sym)
                if up is None:
                    st["upstream_row_missing"] += 1
                    diffs_out.append({"symbol": sym, "date": r["date"], "status": "upstream_row_missing", "field": "",
                                      "raw": "", "upstream": "", "source": r["source"]})
                    continue
                if roc_to_iso(up["Date"]) != r["date"]:
                    st["date_mismatch"] += 1
                s, d = compare_row(r, up)
                st[s] += 1
                for k, (x, y) in d.items():
                    fieldbad[k] += 1
                    xv, yv = num(x), num(y)
                    if xv is not None and yv is not None and k in ("open", "high", "low", "close"):
                        maxdiff = max(maxdiff, abs(xv - yv))
                    diffs_out.append({"symbol": sym, "date": r["date"], "status": s, "field": k, "raw": x,
                                      "upstream": y, "source": r["source"]})
        dates = [r["date"] for r in rows]
        first, last = (min(dates), max(dates)) if dates else ("", "")
        span = [d for d in cal if first <= d <= last]
        have = set(dates)
        miss = [d for d in span if d not in have]
        miss_in_up = 0
        for d in miss:
            day = mir.day(mir.twse_rel(d)) if cov.get(sym, {}).get("market", "TWSE") == "TWSE" else \
                mir.day(f"data/tpex_stock_day_all/{d[:4]}/{d}.csv")
            present = bool(day and sym in day)
            miss_in_up += present
            gaps_out.append({"symbol": sym, "date": d, "upstream_has_row": present})
        bad_ohlc = sum(1 for r in rows if None in (num(r["open"]), num(r["high"]), num(r["low"]), num(r["close"])))
        incons = 0
        for r in rows:
            o, h, l, c = (num(r[k]) for k in ("open", "high", "low", "close"))
            if None not in (o, h, l, c) and not (l <= min(o, c) <= max(o, c) <= h):
                incons += 1
        zero_vol = sum(1 for r in rows if (num(r["volume"]) or 0) == 0)
        fsha = sha256(path)
        cv = cov.get(sym, {})
        mirror_rows = kinds["mirror_twse"] + kinds["mirror_tpex"]
        per.append({
            "symbol": sym, "market": rows[0]["market"] if rows else "", "in_r50_conservative_161": sym in pool,
            "price_source_class": "official_twse_url" if kinds["official_twse_url"] == len(rows) else
            ("mirror" if mirror_rows == len(rows) else "mixed"),
            "rows": len(rows), "first_date": first, "last_date": last,
            "rows_mirror_twse_file": kinds["mirror_twse"], "rows_mirror_tpex_file": kinds["mirror_tpex"],
            "rows_official_twse_url": kinds["official_twse_url"], "rows_other_source": kinds["other"],
            "commits": "|".join(sorted(commits)), "raw_sha256": fsha,
            "r49_coverage_raw_sha256_match": (cv.get("raw_sha256") == fsha) if cv else "",
            "r49_coverage_level": cv.get("level", ""),
            "upstream_rows_compared": sum(st.values()), "upstream_match": st["match"],
            "upstream_mismatch": st["mismatch"], "upstream_raw_blanked": st["raw_blanked"],
            "upstream_row_missing": st["upstream_row_missing"], "upstream_file_missing": st["upstream_file_missing"],
            "upstream_date_mismatch": st["date_mismatch"],
            "mismatch_fields": "|".join(f"{k}:{v}" for k, v in sorted(fieldbad.items())),
            "max_abs_price_diff": maxdiff,
            "calendar_days_in_span": len(span), "missing_days_vs_taiex": len(miss),
            "missing_days_upstream_has_row": miss_in_up,
            "rows_blank_ohlc": bad_ohlc, "rows_ohlc_inconsistent": incons, "rows_zero_volume": zero_vol,
        })
    keys = list(per[0])
    with open(os.path.join(a.out, "R52_price_source_audit.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, keys)
        w.writeheader()
        w.writerows(per)
    with open(os.path.join(a.out, "R52_mirror_vs_upstream_diffs.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, ["symbol", "date", "status", "field", "raw", "upstream", "source"])
        w.writeheader()
        w.writerows(diffs_out)
    with open(os.path.join(a.out, "R52_missing_days_vs_taiex.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, ["symbol", "date", "upstream_has_row"])
        w.writeheader()
        w.writerows(gaps_out)

    # 用到的上游檔：git blob 與 sha256
    with open(os.path.join(a.out, "R52_upstream_files_used.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["path", "rows_referenced", "git_blob_sha1_at_commit", "sha256"])
        paths = sorted(files_used)
        blobs = {}
        for i in range(0, len(paths), 400):
            chunk = paths[i:i + 400]
            out = subprocess.run(["git", "-C", a.mirror, "rev-parse"] + [f"{a.commit}:{p}" for p in chunk],
                                 capture_output=True, text=True, check=True).stdout.split()
            blobs.update(dict(zip(chunk, out)))
        for p in paths:
            fp = os.path.join(a.mirror, p)
            w.writerow([p, files_used[p], blobs.get(p, ""), sha256(fp) if os.path.isfile(fp) else ""])

    # 控制組
    ctrl, ctrl_sum = [], []
    for sym in ("0050", "2330"):
        with open(os.path.join(a.raw, f"{sym}.csv"), encoding="utf-8", newline="") as f:
            off = {r["date"]: r for r in csv.DictReader(f)}
        span = [d for d in cal if min(off) <= d <= max(off)]
        stc, fld = Counter(), Counter()
        for d in span:
            day = mir.day(mir.twse_rel(d))
            up = day.get(sym) if day else None
            o = off.get(d)
            if o is None and up is None:
                s, dd = "both_missing", {}
            elif o is None:
                s, dd = "official_missing_mirror_has", {}
            elif up is None:
                s, dd = ("mirror_file_missing" if day is None else "mirror_row_missing"), {}
            else:
                s, dd = compare_row(o, up)
            stc[s] += 1
            for k in dd:
                fld[k] += 1
            ctrl.append({"symbol": sym, "date": d, "status": s,
                         **{f"official_{k}": (o or {}).get(k, "") for k, _ in FIELDS},
                         **{f"mirror_{k}": (up or {}).get(b, "") for k, b in FIELDS},
                         "diff_fields": "|".join(sorted(dd))})
        ctrl_sum.append({"symbol": sym, "official_rows": len(off), "official_first": min(off), "official_last": max(off),
                         "taiex_days_in_span": len(span), **{f"n_{k}": v for k, v in sorted(stc.items())},
                         "mismatch_fields": "|".join(f"{k}:{v}" for k, v in sorted(fld.items()))})
    with open(os.path.join(a.out, "R52_control_0050_2330_official_vs_mirror.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, list(ctrl[0]))
        w.writeheader()
        w.writerows(ctrl)
    allk = sorted({k for r in ctrl_sum for k in r}, key=lambda k: list(ctrl_sum[0]).index(k) if k in ctrl_sum[0] else 99)
    with open(os.path.join(a.out, "R52_control_summary.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, allk)
        w.writeheader()
        w.writerows(ctrl_sum)

    # 交易日集合：上游上市日檔 vs TAIEX
    up_dates = sorted(os.path.basename(p)[:-4] for p in glob.glob(os.path.join(a.mirror, "data/stock_day_all/20*/*.csv")))
    up_in = [d for d in up_dates if cal[0] <= d <= cal[-1]]
    with open(os.path.join(a.out, "R52_calendar_check.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "in_taiex_official", "in_upstream_stock_day_all"])
        for d in sorted(set(up_in) | set(cal)):
            w.writerow([d, d in set(cal), d in set(up_in)])
    return per, ctrl_sum


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    for k in ("--raw", "--coverage", "--mirror", "--commit", "--out"):
        ap.add_argument(k, required=True)
    ap.add_argument("--pool")
    per, cs = main(ap.parse_args())
    print(len(per), "symbols")
    for r in cs:
        print(r)
