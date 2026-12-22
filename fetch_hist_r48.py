"""R48 代理B:2019-01~2026-04 上市/上櫃普通股日線擴充(可重跑、快取、增量)。

主要來源:GitHub joy40217/TWSE-daily(第三方鏡像;其 README 載明資料抓自證交所、櫃買中心官網查詢功能)。
  https://github.com/joy40217/TWSE-daily  (未附 LICENSE 檔;僅供本專案研究,不再散布原始庫)
交叉比對:R47 官方 TWSE 檔(2330/0050)、櫃買中心官網單日全市場端點、mhwu1103/StockTracker。
下市櫃紀錄:櫃買中心官網終止上櫃清單;/home/claude/r47/listed.json、delisted.json(TWSE)。

用法: python3 fetch_hist_r48.py [--data ../r48_data] [--r47 ../r47] [--update] [--offline]
  --update  git fetch 鏡像最新版(增量);預設沿用快取中的 commit。
不推估、不內插:缺值留空;OHLC 不一致者整列價格留空並計數。
"""
import argparse, csv, glob, hashlib, json, os, random, subprocess, time, urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone

REPO = "https://github.com/joy40217/TWSE-daily.git"
TRACKER = "https://github.com/mhwu1103/StockTracker.git"
TPEX_DAY = "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date={y}%2F{m}%2F{d}&id=&response=json"
TPEX_DELIST = "https://www.tpex.org.tw/www/zh-tw/company/deListed?date={y}&response=json"
START, END = "2019-01-01", "2026-04-30"
QUOTA = {"TWSE": 160, "TPEx": 60}      # 事先固定;目標下限 150/50
MIN_TRADED = 120                        # 事先固定:期間內有成交日數下限(60MA 所需)
FIXED_OWNER = {"2330", "0050", "TAIEX"}  # 由代理A產出,不覆蓋、不列入抽樣
RAW_FIELDS = "date symbol market open high low close volume value source".split()
ACT_FIELDS = "symbol ex_date type cash ratio ref_price announce_date source_url status".split()
SPARSE = ["data/stock_day_all", "data/tpex_stock_day_all", "data/ex_rights", "data/tpex_ex_rights",
          "data/ex_rights_detail", "data/holiday_schedule", "data/taiex"]


def sh(*a, cwd=None):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    for i in range(4):
        r = subprocess.run(a, cwd=cwd, env=env, capture_output=True, text=True)
        if r.returncode == 0:
            return r.stdout.strip()
        time.sleep(2 ** (i + 1))
    raise SystemExit(f"指令失敗: {' '.join(a)}\n{r.stderr}")


def clone(url, path, sparse, update):
    if not os.path.isdir(os.path.join(path, ".git")):
        sh("git", "clone", "-q", "--depth", "1", "--filter=blob:none", "--no-checkout", url, path)
        sh("git", "sparse-checkout", "init", "--cone", cwd=path)
        sh("git", "sparse-checkout", "set", *sparse, cwd=path)
        sh("git", "checkout", "-q", cwd=path)
    elif update:
        sh("git", "fetch", "-q", "--depth", "1", "origin", cwd=path)
        sh("git", "reset", "-q", "--hard", "FETCH_HEAD", cwd=path)
    else:
        sh("git", "sparse-checkout", "set", *sparse, cwd=path)
    return sh("git", "rev-parse", "HEAD", cwd=path)


def http_json(url, cache, offline):
    if os.path.isfile(cache):
        return json.load(open(cache, encoding="utf-8"))
    if offline:
        return None
    for i in range(3):
        try:
            time.sleep(3)
            req = urllib.request.Request(url, headers={"User-Agent": "research-fetch/1.0 (low-frequency)"})
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
            j = json.loads(body)
            with open(cache, "wb") as f:
                f.write(body)
            return j
        except Exception as e:  # noqa: BLE001
            print("retry", url, type(e).__name__)
            time.sleep(10 * (i + 1))
    return None


def num(s):
    s = str(s).replace(",", "").strip()
    try:
        float(s)
        return s
    except ValueError:
        return ""


def roc(s):
    """1080102 / 108年01月02日 / 108-01-02 → ISO。"""
    s = str(s).strip().replace("年", "").replace("月", "").replace("日", "").replace("-", "").replace("/", "")
    return f"{int(s[:-4]) + 1911:04d}-{s[-4:-2]}-{s[-2:]}"


def read(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write(path, rows, fields):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fields, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def day_files(repo, folder):
    out = []
    for f in sorted(glob.glob(os.path.join(repo, "data", folder, "20*", "*.csv"))):
        d = os.path.basename(f)[:-4]
        if START <= d <= END:
            out.append((d, f, os.path.relpath(f, repo)))
    return out


def is_common(code):
    # 四碼、首碼非 0(排除 ETF)、非 91xx(存託憑證)
    return len(code) == 4 and code.isdigit() and code[0] != "0" and not code.startswith("91")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(here, "..", "r48_data"))
    ap.add_argument("--r47", default=os.path.join(here, "..", "r47"))
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--offline", action="store_true")
    a = ap.parse_args()
    data = os.path.abspath(a.data)
    uni, cache, rawdir = (os.path.join(data, p) for p in ("universe", "universe/cache", "raw"))
    for d in (uni, cache, rawdir, os.path.join(cache, "tpex_official")):
        os.makedirs(d, exist_ok=True)
    repo = os.path.join(cache, "TWSE-daily")
    commit = clone(REPO, repo, SPARSE, a.update)
    short = commit[:7]
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # ---- 1. 掃描全部日檔 ----
    rows = defaultdict(dict)          # code -> date -> row
    names = {}
    calendar = set()
    dup = Counter()
    for market, folder in (("TWSE", "stock_day_all"), ("TPEx", "tpex_stock_day_all")):
        for d, path, rel in day_files(repo, folder):
            calendar.add(d)
            src = f"joy40217/TWSE-daily@{short}:{rel}"
            for r in read(path):
                code = r["Code"].strip()
                if not is_common(code):
                    continue
                if roc(r["Date"]) != d:
                    raise SystemExit(f"日期不符: {path} {r['Date']}")
                if d in rows[code]:
                    dup[code] += 1
                    continue
                o, h, l, c = (num(r[k]) for k in ("OpeningPrice", "HighestPrice", "LowestPrice", "ClosingPrice"))
                bad = 0
                if any((o, h, l, c)):
                    if not all((o, h, l, c)):
                        bad = 1
                    else:
                        fo, fh, fl, fc = map(float, (o, h, l, c))
                        bad = int(min(fo, fh, fl, fc) <= 0 or fh < max(fo, fc) - 1e-9 or fl > min(fo, fc) + 1e-9)
                if bad:
                    o = h = l = c = ""
                rows[code][d] = {"date": d, "symbol": code, "market": market, "open": o, "high": h, "low": l,
                                 "close": c, "volume": num(r["TradeVolume"]), "value": num(r["TradeValue"]),
                                 "source": src, "_bad": bad}
                names[code] = r["Name"].strip()
    cal = sorted(calendar)

    # ---- 2. 固定規則抽樣(不看價格/績效) ----
    first_mkt = {c: v[min(v)]["market"] for c, v in rows.items() if v}
    traded = {c: sum(1 for r in v.values() if r["close"]) for c, v in rows.items()}
    selected, frame_n = {}, {}
    for m, q in QUOTA.items():
        frame = sorted(c for c in rows if first_mkt[c] == m and c not in FIXED_OWNER and traded[c] >= MIN_TRADED)
        frame_n[m] = len(frame)
        k = min(q, len(frame))
        for i in range(k):
            selected[frame[(2 * i + 1) * len(frame) // (2 * k)]] = m

    # ---- 3. 上市/下市紀錄 ----
    listed, delisted = {}, {}
    for r in json.load(open(os.path.join(a.r47, "listed.json"), encoding="utf-8")):
        s = r.get("上市日期", "").strip()
        if len(s) == 8:
            listed[r["公司代號"].strip()] = f"{s[:4]}-{s[4:6]}-{s[6:]}"
    for r in json.load(open(os.path.join(a.r47, "delisted.json"), encoding="utf-8")):
        y, mm, dd = r["DelistingDate"].split("/")
        delisted.setdefault(r["Code"].strip(), {})["TWSE"] = f"{int(y) + 1911}-{mm}-{dd}"
    tpex_delist_rows = []
    for y in range(2019, 2027):
        j = http_json(TPEX_DELIST.format(y=y), os.path.join(cache, f"tpex_delisted_{y}.json"), a.offline)
        if not j:
            print("終止上櫃清單取得失敗", y)
            continue
        for r in j["tables"][0]["data"]:
            yy, mm, dd = r[2].split("-")
            iso = f"{int(yy) + 1911}-{mm}-{dd}"
            delisted.setdefault(r[0].strip(), {})["TPEx"] = iso
            tpex_delist_rows.append({"symbol": r[0].strip(), "name": r[1], "date": iso})
    write(os.path.join(uni, "tpex_delisted.csv"), sorted({(x["symbol"], x["date"]): x for x in tpex_delist_rows}.values(),
          key=lambda x: (x["date"], x["symbol"])), ["symbol", "name", "date"])

    # ---- 4. 公司行動(官方除權除息計算結果表,經鏡像) ----
    detail = {}
    for d, path, rel in day_files(repo, "ex_rights_detail"):
        for r in read(path):
            detail[(d, r["股票代號"].strip())] = (r, rel)
    actions, act_missing = [], Counter()

    def act(sym, d, typ, cash, ratio, ref, rel, status):
        actions.append(dict(zip(ACT_FIELDS, [sym, d, typ, cash, ratio, ref, "",
                                             f"https://github.com/joy40217/TWSE-daily/blob/{commit}/{rel}", status])))

    def per_k(v):
        v = num(v)
        return f"{float(v) / 1000:.10g}" if v and float(v) else ""

    for market, folder in (("TWSE", "ex_rights"), ("TPEx", "tpex_ex_rights")):
        for d, path, rel in day_files(repo, folder):
            for r in read(path):
                s = r["股票代號"].strip()
                if s not in selected:
                    continue
                kind, ref = r["權/息"].strip(), num(r["除權息參考價"])
                n0 = len(actions)
                if market == "TPEx":
                    cash, sd, rt = num(r["現金股利"]), per_k(r["每仟股無償配股"]), per_k(r["按持股比例仟股認購"])
                    if cash and float(cash):
                        act(s, d, "cash_div", cash, "", ref, rel, "verified")
                    if sd:
                        act(s, d, "stock_div", "", sd, ref, rel, "verified")
                    if rt:
                        act(s, d, "rights", num(r["現金增資認購價"]), rt, ref, rel, "verified")
                elif kind == "息":
                    act(s, d, "cash_div", num(r["權值+息值"]), "", ref, rel, "verified")
                elif (d, s) in detail:
                    x, xrel = detail[(d, s)]
                    cash, sd, rt = num(x["每股現金股利"]), per_k(x["每千股無償配股"]), per_k(x["每千股認購"])
                    if cash and float(cash):
                        act(s, d, "cash_div", cash, "", ref, xrel, "verified")
                    if sd:
                        act(s, d, "stock_div", "", sd, ref, xrel, "verified")
                    if rt:
                        act(s, d, "rights", num(x["每股認購金額"]), rt, ref, xrel, "verified")
                if len(actions) == n0:  # 有事件但缺明細:只記參考價,比率不推估
                    typ = "cash_div" if "權" not in kind else "stock_div"
                    act(s, d, typ, "", "", ref, rel, "unverified")
                    act_missing[s] += 1
    actions.sort(key=lambda x: (x["symbol"], x["ex_date"], x["type"]))
    write(os.path.join(uni, "actions_extra.csv"), actions, ACT_FIELDS)

    # ---- 5. 輸出 raw 與 coverage ----
    ex_dates = defaultdict(set)
    for x in actions:
        ex_dates[x["symbol"]].add(x["ex_date"])
    jumps, cov, year_rows, year_syms = [], [], Counter(), defaultdict(set)
    for code in sorted(rows):
        v = rows[code]
        ds = sorted(v)
        m = first_mkt[code]
        sel = code in selected
        if sel:
            status, why = "selected", ""
        elif code in FIXED_OWNER:
            status, why = "owner_A", "由代理A以官方檔產出,不覆蓋"
        elif traded[code] < MIN_TRADED:
            status, why = "excluded", f"期間有成交日<{MIN_TRADED}"
        else:
            status, why = "not_sampled", "固定等距抽樣未抽中"
        gap = len([d for d in cal if ds[0] <= d <= ds[-1] and d not in v])
        nj = 0
        if sel:
            write(os.path.join(rawdir, code + ".csv"), [v[d] for d in ds], RAW_FIELDS)
            prev, n_tr = None, 0
            for d in ds:
                year_rows[(d[:4], v[d]["market"])] += 1
                year_syms[(d[:4], v[d]["market"])].add(code)
                if not v[d]["close"]:
                    continue
                c = float(v[d]["close"])
                if prev and abs(c / prev[1] - 1) > 0.105 and n_tr >= 5:
                    hit = any(prev[0] < e <= d for e in ex_dates[code])
                    if not hit:
                        jumps.append({"symbol": code, "prev_date": prev[0], "date": d, "prev_close": prev[1],
                                      "close": c, "ratio": round(c / prev[1], 4)})
                        nj += 1
                prev = (d, c)
                n_tr += 1
        dl = delisted.get(code, {})
        cov.append({"symbol": code, "name": names[code], "market": m,
                    "markets_seen": "|".join(sorted({r["market"] for r in v.values()})), "status": status,
                    "first": ds[0], "last": ds[-1], "rows": len(ds), "traded_days": traded[code],
                    "missing_days_inside": gap, "bad_ohlc_blanked": sum(r["_bad"] for r in v.values()),
                    "listed_twse": listed.get(code, ""), "delisted_twse": dl.get("TWSE", ""),
                    "delisted_tpex": dl.get("TPEx", ""), "ended_before_period_end": int(ds[-1] < cal[-1]),
                    "actions_no_detail": act_missing[code] if sel else "",
                    "unexplained_jumps": nj if sel else "",
                    "source": f"joy40217/TWSE-daily@{short}", "排除原因": why})
    write(os.path.join(uni, "coverage.csv"), cov, list(cov[0]))
    write(os.path.join(uni, "unexplained_jumps.csv"), jumps,
          ["symbol", "prev_date", "date", "prev_close", "close", "ratio"])
    write(os.path.join(uni, "coverage_by_year.csv"),
          [{"year": y, "market": m, "symbols": len(year_syms[(y, m)]), "rows": n,
            "trading_days_in_source": sum(1 for d in cal if d[:4] == y)} for (y, m), n in sorted(year_rows.items())],
          ["year", "market", "symbols", "rows", "trading_days_in_source"])

    # ---- 6. 交叉比對 ----
    checks = []

    def compare(label, symbol, date, ours, ref):
        diff = [k for k in ref if ref[k] != "" or ours.get(k, "") != ""
                if ref[k] == "" or ours.get(k, "") == "" or abs(float(ours[k]) - float(ref[k])) > 1e-6]
        checks.append({"check": label, "symbol": symbol, "date": date, "fields": len(ref),
                       "mismatch": "|".join(f"{k}:{ours.get(k)}!={ref[k]}" for k in diff)})

    # 6a. 2330/0050 鏡像 vs R47 官方 TWSE
    off_dates = {}
    for sym in ("2330", "0050"):
        std = {r["date"]: r for r in read(os.path.join(data, "input", "r47_official", "std", sym + ".csv"))}
        off_dates[sym] = {d for d in std if START <= d <= END}
        mirror = rows.get(sym, {})
        if sym == "0050":
            mirror = {}
            for d, path, rel in day_files(repo, "stock_day_all"):
                for r in read(path):
                    if r["Code"].strip() == sym:
                        mirror[d] = {"open": num(r["OpeningPrice"]), "high": num(r["HighestPrice"]),
                                     "low": num(r["LowestPrice"]), "close": num(r["ClosingPrice"]),
                                     "volume": num(r["TradeVolume"])}
        for d in sorted(off_dates[sym]):
            ref = {k: num(std[d][k]) for k in ("open", "high", "low", "close", "volume")}
            compare("TWSE官方R47", sym, d, mirror.get(d, {}), ref)
    off_cal = off_dates["2330"]
    # 6b. TPEx 官網單日端點抽樣(固定:交易日序列每 60 日取 1)
    tpex_sel = sorted(c for c in selected if selected[c] == "TPEx")
    for d in cal[30::60]:
        y, mm, dd = d.split("-")
        j = http_json(TPEX_DAY.format(y=y, m=mm, d=dd), os.path.join(cache, "tpex_official", d + ".json"), a.offline)
        if not j or j.get("date") != y + mm + dd:
            print("TPEx 官網抽樣缺", d)
            continue
        t = j["tables"][0]
        f = {n.strip().replace(" ", ""): i for i, n in enumerate(t["fields"])}
        off = {r[0].strip(): r for r in t["data"]}
        vol = next(i for n, i in f.items() if n.startswith("成交股數"))
        for c in random.Random(48).sample(tpex_sel, 20):
            if c in off and d in rows[c] and rows[c][d]["market"] == "TPEx":
                r = off[c]
                ref = {"open": num(r[f["開盤"]]), "high": num(r[f["最高"]]), "low": num(r[f["最低"]]),
                       "close": num(r[f["收盤"]]), "volume": num(r[vol])}
                compare("TPEx官網", c, d, rows[c][d], ref)
    # 6c. 上市抽樣 vs StockTracker(另一獨立抓取者;僅 2024-12 起;量單位為張,只比 OHLC)
    tr = os.path.join(cache, "StockTracker")
    picks = random.Random(48).sample(sorted(c for c in selected if selected[c] == "TWSE"), 30)
    tcommit = clone(TRACKER, tr, [f"docs/data/kline/twse/{c}" for c in picks], a.update)
    for c in picks:
        for p in sorted(glob.glob(os.path.join(tr, "docs/data/kline/twse", c, "*.json"))):
            j = json.load(open(p, encoding="utf-8"))
            for dd, q in zip(j["d"], j["q"]):
                d = f"{j['month']}-{dd:02d}"
                if d > END or d not in rows[c] or rows[c][d]["market"] != "TWSE" or not rows[c][d]["close"]:
                    continue
                compare("StockTracker", c, d, rows[c][d],
                        {k: num(x) for k, x in zip(("open", "high", "low", "close"), q[:4])})
    write(os.path.join(uni, "crosscheck.csv"), checks, ["check", "symbol", "date", "fields", "mismatch"])

    # ---- 7. 摘要、雜湊、抽樣文件 ----
    summ = {}
    for x in checks:
        s = summ.setdefault(x["check"], {"rows": 0, "mismatch_rows": 0})
        s["rows"] += 1
        s["mismatch_rows"] += bool(x["mismatch"])
    used = []
    for folder in ("stock_day_all", "tpex_stock_day_all", "ex_rights", "tpex_ex_rights", "ex_rights_detail"):
        used += [p for _, p, _ in day_files(repo, folder)]
    used += sorted(glob.glob(os.path.join(cache, "*.json")) + glob.glob(os.path.join(cache, "tpex_official", "*.json")))
    with open(os.path.join(uni, "SOURCE_SHA256SUMS"), "w", encoding="utf-8") as f:
        for p in used:
            f.write(f"{sha256(p)}  {os.path.relpath(p, cache)}\n")
    stats = {"fetched_at_utc": fetched_at, "mirror": REPO, "mirror_commit": commit, "tracker_commit": tcommit,
             "calendar_days_source": len(cal), "calendar_days_official_2330": len(off_cal),
             "calendar_missing": sorted(off_cal - calendar), "calendar_extra": sorted(calendar - off_cal),
             "frame": frame_n, "selected": dict(Counter(selected.values())),
             "selected_ended_early": sum(1 for c in cov if c["status"] == "selected" and c["ended_before_period_end"]),
             "selected_rows": sum(c["rows"] for c in cov if c["status"] == "selected"),
             "bad_ohlc_selected": sum(c["bad_ohlc_blanked"] for c in cov if c["status"] == "selected"),
             "duplicate_code_date": sum(dup.values()), "actions": dict(Counter(x["type"] for x in actions)),
             "actions_unverified": sum(x["status"] != "verified" for x in actions),
             "unexplained_jumps": len(jumps), "crosscheck": summ}
    json.dump(stats, open(os.path.join(uni, "fetch_summary.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    with open(os.path.join(uni, "SELECTION.md"), "w", encoding="utf-8") as f:
        f.write(f"""# R48 股票抽樣規則(事先固定,不看價格或績效)

1. 母體:鏡像日檔 {START}~{END} 曾出現的四碼普通股(首碼非 0、非 91xx),含期間內下市櫃者。
2. 市場分層:依期間內第一次出現的市場(TWSE / TPEx);之後轉板者仍留在原層,raw 的 market 欄逐日標示。
3. 排除:期間有成交日 < {MIN_TRADED};2330(代理A已有官方檔,不覆蓋、另計)。
4. 抽樣:各層依代號升冪排序,取第 floor((2i+1)N/2k) 個(i=0..k-1),k:上市 {QUOTA['TWSE']}、上櫃 {QUOTA['TPEx']}。
5. 母體數:{frame_n};抽中:{stats['selected']};抽中且資料在期末前結束:{stats['selected_ended_early']}。

## 來源
- {REPO} commit {commit}(取用 {fetched_at})。第三方鏡像,抓自證交所/櫃買中心官網;未附 LICENSE。原檔雜湊見 SOURCE_SHA256SUMS。
- {TRACKER} commit {tcommit}(僅交叉比對)。
- 櫃買中心官網 dailyQuotes(抽樣比對)與 deListed(終止上櫃清單)。
- R47 listed.json / delisted.json(上市日、終止上市日)。

## 限制
- 上市日僅現行上市公司有(listed.json);上櫃上市日未取得。first/last 為資料首末日,不等於掛牌/下市日。
- 四碼代號可能含少數非普通股的特殊證券;未逐檔人工核對。
- 公司行動僅涵蓋除權除息計算結果表;減資、面額變更/分割未取得,見 unexplained_jumps.csv(只標記、不推估)。
- actions_extra:ratio 為每股配股/認股率;rights 列的 cash 為每股認購價;status=unverified 表示只有參考價、缺明細。
  同一 (symbol, ex_date) 多列共用同一 ref_price,還原時只可套用一次。
""")
    print(json.dumps(stats, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
