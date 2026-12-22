"""R49 代理A:以交易所除權息/減資/面額變更「參考價÷前收盤價」還原行情(可重跑、不連網)。

用法: python3 restore_r49.py [--data ../r48_data] [--out ../r49_data] [--mirror 鏡像 data 目錄]
      環境變數 R48_DATA / R49_DATA 亦可。

官方檔(人工下載後放入,檔名 {表}_{年}.json 或 .csv,2019~2026 每表每年一檔):
  {out}/official/twse_actions/  TWT49U(除權息) TWTAUU(減資) TWTB8U(面額變更)
  {out}/official/tpex_actions/  exDailyQ(除權息) revivt(減資) pvChgRslt(面額變更)
  (櫃買中心使用條款禁止未經同意以自動程式下載,本程式不連網抓取。)
  某市場三表 8 年齊備且通過驗證,該市場股票才可標 full;否則一律 unavailable。

還原定義:
  價格係數 = 官方參考價 / 官方事件前收盤價;最新價不動,事件日之前向前累乘(2330/0050 之外一致)。
  同一 (股票,日期) 多列:完全相同只算一次;可首尾相接(甲參考價=乙前收)則串成一次;
  參考價相同只算一次;其餘視為衝突 -> unavailable,不猜。減資表有「除權參考價」時以其為參考價。
  成交量:adj_volume = volume × 之後事件的股數倍數。僅除息=1;面額變更=前收/參考價;
  除權且公告有「每仟股無償配股」=1+配股/1000(現增不調整);除權無配股欄或減資=未知,
  該日之前 adj_volume 留空。成交金額 value 不調整。
  還原後相鄰成交日仍超過 ±11.5% 且無事件(該股前 5 個成交日除外):之前各列 unavailable,標 partial。

輸出:
  adjusted/           僅官方完整市場有還原值(2330/0050 沿用 R48)
  adjusted_research/  研究用:官方表未到的市場改用第三方鏡像所存交易所表(mirror_only,非官方確認,
                      且缺減資/面額變更表;不得當 full)
  actions/            events.csv coverage.csv coverage_research.csv reconcile.csv jumps.csv
"""
import argparse
import csv
import glob
import hashlib
import io
import json
import os
import re
import shutil

import corp_actions as ca

HERE = os.path.dirname(os.path.abspath(__file__))
YEARS = range(2019, 2027)
END = "2026-04-30"
JUMP = 0.115
ACT_FIELDS = "symbol ex_date type cash ratio ref_price announce_date source_url status".split()
EVENT_FIELDS = "symbol ex_date kind prev_close ref_price factor source_url status".split()
TABLES = {"TWSE": ("twse_actions", ("TWT49U", "TWTAUU", "TWTB8U")),
          "TPEx": ("tpex_actions", ("exDailyQ", "revivt", "pvChgRslt"))}
EXRIGHT = ("TWT49U", "exDailyQ")
REDUCTION = ("TWTAUU", "revivt")
COLS = {
    "date": ("除權息日期", "資料日期", "恢復買賣日期"),
    "symbol": ("股票代號", "證券代號", "代號"),
    "prev": ("除權息前收盤價", "停止買賣前收盤價格", "最後交易日之收盤價格", "最後交易日收盤價格"),
    "ref": ("除權息參考價", "恢復買賣參考價", "減資恢復買賣開始日參考價格", "恢復買賣開始日參考價格",
            "恢復買賣開始日參考價"),
    "rights_ref": ("除權參考價",),
    "kind": ("權/息", "權或息"),
    "stock": ("每仟股無償配股", "每千股無償配股"),
}
COV_FIELDS = "symbol market level reason events ok_rows rows raw_sha256 adjusted_sha256".split()


def roc(s):
    s = str(s).strip()
    m = re.fullmatch(r"(\d{2,3})\D(\d{1,2})\D(\d{1,2})\D?", s) or re.fullmatch(r"(\d{2,3})(\d\d)(\d\d)", s)
    if not m:
        raise ValueError("無法辨識的民國日期: " + s)
    y, mm, dd = map(int, m.groups())
    return f"{y + 1911:04d}-{mm:02d}-{dd:02d}"


def _pos(v):
    x = ca._num(v)
    return x if x is not None and x > 0 else None


def parse_table(fields, data, source_url, table, stock_ratio=None):
    """官方表列 -> 事件。欄位不認得就丟錯;缺值留 None,不推估。"""
    names = [re.sub(r"<[^>]*>|\s", "", str(f)) for f in fields]
    col = {k: next((names.index(a) for a in al if a in names), None) for k, al in COLS.items()}
    miss = [k for k in ("date", "symbol", "prev", "ref") if col[k] is None]
    if miss:
        raise ValueError(f"{source_url}: 欄位不認得,缺 {miss}: {names}")
    out = []
    for row in data:
        def get(k):
            return "" if col[k] is None or col[k] >= len(row) else str(row[col[k]]).strip()
        d, sym = roc(get("date")), get("symbol").strip('="')
        prev, ref = _pos(get("prev")), _pos(get("ref"))
        if table in EXRIGHT:
            k = get("kind").replace("除", "")
            kind = "除" + (k or "權息")
            if k == "息":
                shares = 1.0
            else:
                r = ca._num(get("stock"))
                if r is None and stock_ratio:
                    r = stock_ratio.get((d, sym))
                shares = None if r is None else 1 + r / 1000
        elif table in REDUCTION:
            kind, shares = "減資", None
            ref = _pos(get("rights_ref")) or ref
        else:
            kind = "面額變更"
            shares = prev / ref if prev and ref else None
        out.append({"symbol": sym, "ex_date": d, "kind": kind, "prev_close": prev, "ref_price": ref,
                    "shares": shares, "source_url": source_url})
    return out


def merge_events(events):
    """同 (股票,日期) 合併為單一事件;factor=None 表示不可用。"""
    groups = {}
    for e in events:
        g = groups.setdefault((e["symbol"], e["ex_date"]), [])
        if not any((e["prev_close"], e["ref_price"]) == (x["prev_close"], x["ref_price"]) for x in g):
            g.append(e)
    out = {}
    for key, g in groups.items():
        kind = "+".join(sorted({e["kind"] for e in g}, key=lambda k: (k != "減資", k)))
        prev = ref = factor = shares = None
        if all(e["prev_close"] and e["ref_price"] for e in g):
            # 首尾相接:起點=前收不是任何其他列參考價者
            chain, rest = [], list(g)
            start = [e for e in rest if not any(abs(e["prev_close"] - x["ref_price"]) < 0.011 for x in rest if x is not e)]
            while len(start) == 1:
                e = start[0]
                chain.append(e)
                rest.remove(e)
                start = [x for x in rest if abs(x["prev_close"] - e["ref_price"]) < 0.011]
            if not rest:
                prev, ref = chain[0]["prev_close"], chain[-1]["ref_price"]
                shares = 1.0
                for e in chain:
                    shares = None if shares is None or e["shares"] is None else shares * e["shares"]
            elif len({e["ref_price"] for e in g}) == 1 and len({e["prev_close"] for e in g}) == 1:
                prev, ref = g[0]["prev_close"], g[0]["ref_price"]
        if prev:
            factor = ref / prev
        out[key] = {"symbol": key[0], "ex_date": key[1], "kind": kind, "prev_close": prev, "ref_price": ref,
                    "factor": factor, "shares": shares,
                    "source_url": "|".join(sorted({e["source_url"] for e in g}))}
    return out


def adjust_symbol(rows, events, complete):
    """回傳 (adjusted rows, 問題清單)。complete=False -> 全部 unavailable。"""
    rows = sorted(rows, key=lambda r: r["date"])
    sym, first, last = rows[0]["symbol"], rows[0]["date"], rows[-1]["date"]
    ev = {d: e for (s, d), e in events.items() if s == sym and first < d <= last}
    if not complete:
        return ca.adjust(rows, [], None), []
    why, marks, acts, unknown_vol, traded, prev, n = [], [], [], [], {}, None, 0
    for i, r in enumerate(rows):
        c = ca._num(r["close"])
        between = [d for d in ev if (rows[i - 1]["date"] if i else first) < d <= r["date"]]
        for d in between:
            e = ev[d]
            before = prev
            if e["factor"] is None:
                why.append(f"{d} 事件衝突或缺參考價")
            elif i and ca._num(rows[i - 1]["close"]) and abs(ca._num(rows[i - 1]["close"]) / e["prev_close"] - 1) > 0.001:
                why.append(f"{d} 前收不符(公告 {e['prev_close']:g}/行情 {rows[i - 1]['close']})")
            elif before:
                traded[d] = e["factor"] * before[1]
                continue
            else:
                why.append(f"{d} 事件前無收盤價")
            acts.append({"symbol": sym, "ex_date": d, "type": "cash_div", "status": "unverified"})
        if c is None:
            continue
        if prev and n >= 5:
            f = 1.0
            hit = [e for d, e in ev.items() if prev[0] < d <= r["date"]]
            for e in hit:
                f *= e["factor"] or 1.0
            if not hit and abs(c / (prev[1] * f) - 1) > JUMP:
                why.append(f"{r['date']} 無事件跳動 {prev[1]:g}->{c:g}")
                marks.append(r["date"])
        prev, n = (r["date"], c), n + 1
    for d, ref in traded.items():
        # 重用 corp_actions:以 rights(指定參考價)帶入官方係數,split 僅帶股數倍數
        acts.append({"symbol": sym, "ex_date": d, "type": "rights", "ref_price": repr(ref), "status": "verified"})
        m = ev[d]["shares"]
        if m is None:
            unknown_vol.append(d)
        elif m != 1:
            acts.append({"symbol": sym, "ex_date": d, "type": "split", "ratio": repr(m), "status": "verified"})
    out = ca.adjust(rows, acts, ("2019-01-01", END), marks)
    cut = max(unknown_vol, default="")
    for r in out:
        r["event"] = ""
        if r["date"] < cut:
            r["adj_volume"] = ""
    for d, e in ev.items():
        x = next(r for r in out if r["date"] >= d)
        x["event"] = "+".join(filter(None, [x["event"], e["kind"]]))
    return out, why


# ---------- 讀檔 ----------

def _read_table_file(path):
    """JSON(fields+data 或 tables[]) 或官網下載 CSV。回傳 (fields, data)。"""
    with open(path, "rb") as f:
        body = f.read()
    for enc in ("utf-8-sig", "cp950"):
        try:
            text = body.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("編碼無法辨識")
    if path.endswith(".json"):
        j = json.loads(text)
        t = j["tables"][0] if j.get("tables") else j
        stat = str(j.get("stat", "OK"))
        if stat.lower() != "ok":
            if "沒有符合" in stat:
                return None, []
            raise ValueError("stat=" + stat)
        return t.get("fields"), t.get("data") or []
    lines = list(csv.reader(io.StringIO(text)))
    for i, row in enumerate(lines):
        names = [re.sub(r"\s", "", x) for x in row]
        if any(a in names for a in COLS["symbol"]) and any(a in names for a in COLS["date"]):
            si = next(names.index(a) for a in COLS["symbol"] if a in names)
            return row, [x for x in lines[i + 1:] if len(x) > si + 1 and re.fullmatch(r'="?[0-9A-Z]{4,7}"?|[0-9A-Z]{4,7}', x[si].strip())]
    raise ValueError("找不到表頭列")


def load_official(out, market):
    """回傳 (events, 缺漏/錯誤清單)。清單空才算完整。"""
    folder, tables = TABLES[market]
    events, problems = [], []
    for table in tables:
        for y in YEARS:
            paths = [p for p in (os.path.join(out, "official", folder, f"{table}_{y}{x}") for x in (".json", ".csv"))
                     if os.path.isfile(p)]
            if not paths:
                problems.append(f"缺 {table}_{y}")
                continue
            rel = os.path.relpath(paths[0], out)
            try:
                fields, data = _read_table_file(paths[0])
                got = parse_table(fields, data, rel, table) if data else []
                if any(e["ex_date"][:4] != str(y) for e in got):
                    raise ValueError("含其他年度資料")
                if table in EXRIGHT and (not got or (y == 2026 and max(e["ex_date"] for e in got) < "2026-04-01")):
                    raise ValueError("除權息表空白或未涵蓋至 2026-04")
            except (ValueError, KeyError, IndexError) as e:
                problems.append(f"{rel} 驗證失敗: {e}")
                continue
            events += got
    return events, problems


def load_mirror(mirror, symbols):
    """鏡像保存的交易所除權息表(欄位與官方相同)。"""
    ratio, rows = {}, {"TWSE": [], "TPEx": []}
    for p in glob.glob(os.path.join(mirror, "ex_rights_detail", "20*", "*.csv")):
        d = os.path.basename(p)[:-4]
        for r in ca.read_csv(p):
            v = ca._num(r.get("每千股無償配股", ""))
            if v is not None:
                ratio[(d, r["股票代號"].strip())] = v
    for market, folder, table in (("TWSE", "ex_rights", "TWT49U"), ("TPEx", "tpex_ex_rights", "exDailyQ")):
        for p in sorted(glob.glob(os.path.join(mirror, folder, "20*", "*.csv"))):
            d = os.path.basename(p)[:-4]
            if not "2019-01-01" <= d <= END:
                continue
            with open(p, encoding="utf-8-sig", newline="") as f:
                t = list(csv.reader(f))
            si = t[0].index("股票代號")
            data = [x for x in t[1:] if x[si].strip() in symbols]
            if data:
                rows[market] += parse_table(t[0], data, f"mirror:{folder}/{d[:4]}/{d}.csv", table, ratio)
    return rows


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _g(x):
    return "" if x is None else f"{x:.10g}"


def reconcile(acts, official, complete, market_of, ranges):
    out, seen = [], set()
    for a in acts:
        key = (a["symbol"], a["ex_date"])
        seen.add(key)
        m = market_of.get(key) or market_of.get((a["symbol"], ""))
        e = official.get(key)
        if not complete.get(m):
            res = "官方未取得"
        elif not e:
            res = "官方無"
        else:
            ref = ca._num(a["ref_price"])
            res = "一致" if ref is not None and e["ref_price"] and abs(ref - e["ref_price"]) <= 0.011 else "不一致"
        out.append({"symbol": key[0], "ex_date": key[1], "type": a["type"], "market": m, "mirror_ref": a["ref_price"],
                    "official_ref": _g(e["ref_price"]) if e else "", "result": res})
    for (s, d), e in sorted(official.items()):
        if (s, d) not in seen and s in ranges and ranges[s][0] < d <= ranges[s][1]:
            out.append({"symbol": s, "ex_date": d, "type": e["kind"], "market": market_of.get((s, "")),
                        "mirror_ref": "", "official_ref": _g(e["ref_price"]), "result": "鏡像無"})
    return out


def run(data, out, mirror=None):
    acts_dir = os.path.join(out, "actions")
    for d in ("adjusted", "adjusted_research", "actions"):
        os.makedirs(os.path.join(out, d), exist_ok=True)
    raws = {}
    for p in sorted(glob.glob(os.path.join(data, "raw", "*.csv"))):
        s = os.path.basename(p)[:-4]
        if s != "TAIEX":
            raws[s] = ca.read_csv(p)
    ranges = {s: (r[0]["date"], r[-1]["date"]) for s, r in raws.items()}
    market_of = {}
    for s, rows in raws.items():
        market_of[(s, "")] = rows[0]["market"]
        market_of.update({(s, r["date"]): r["market"] for r in rows})

    official_ev, complete, problems = [], {}, {}
    for m in TABLES:
        ev, problems[m] = load_official(out, m)
        complete[m] = not problems[m]
        official_ev += ev
    official = merge_events([e for e in official_ev if e["symbol"] in raws])

    # 鏡像事件(研究用);鏡像目錄不在時沿用上次存下的子集,保持可重跑
    subset = os.path.join(acts_dir, "mirror_events_source.json")
    mirror = mirror or os.path.join(data, "universe", "cache", "TWSE-daily", "data")
    if os.path.isdir(mirror):
        mev = load_mirror(mirror, set(raws) - {"2330", "0050"})
        with open(subset, "w", encoding="utf-8") as f:
            json.dump(mev, f, ensure_ascii=False, separators=(",", ":"))
    elif os.path.isfile(subset):
        with open(subset, encoding="utf-8") as f:
            mev = json.load(f)
    else:
        mev = {"TWSE": [], "TPEx": []}
    mirrored = merge_events(mev["TWSE"] + mev["TPEx"])

    r48_acts_path = os.path.join(data, "actions", "corporate_actions.csv")
    r48_acts = ca.read_csv(r48_acts_path) if os.path.isfile(r48_acts_path) else []
    events_out, cov, cov_res, jumps_auto = [], [], [], []

    for s, rows in raws.items():
        raw_path = os.path.join(data, "raw", s + ".csv")
        markets = {r["market"] for r in rows}
        full_ok = all(complete[m] for m in markets)
        adj_path = os.path.join(out, "adjusted", s + ".csv")
        res_path = os.path.join(out, "adjusted_research", s + ".csv")
        mine = {k: v for k, v in official.items() if k[0] == s}
        r48_file = os.path.join(data, "adjusted", s + ".csv")
        is_r48 = s in ("2330", "0050") and os.path.isfile(r48_file)
        if is_r48 and s == "0050" and full_ok:
            prev = {r["date"]: ca._num(r["close"]) for r in rows}
            for a in r48_acts:
                if a["symbol"] == s and a["type"] == "split" and (s, a["ex_date"]) not in mine:
                    p = prev[max(d for d in prev if d < a["ex_date"] and prev[d])]
                    mine.update(merge_events([{"symbol": s, "ex_date": a["ex_date"], "kind": "分割", "prev_close": p,
                                               "ref_price": p / float(a["ratio"]), "shares": float(a["ratio"]),
                                               "source_url": a["source_url"]}]))
        if is_r48 and not full_ok:
            shutil.copyfile(r48_file, adj_path)
            shutil.copyfile(r48_file, res_path)
            res = ca.read_csv(adj_path)
            why = ["沿用 R48 還原(股利金額為公司/媒體來源,記號與證交所日成交檔一致);交易所除權息表未取得"]
            level = "partial"
            used = {}
            for a in r48_acts:
                if a["symbol"] == s:
                    used[a["ex_date"]] = a
            for d, a in sorted(used.items()):
                i = next(i for i, r in enumerate(res) if r["date"] >= d)
                f = float(res[i - 1]["adj_factor"]) / float(res[i]["adj_factor"])
                p = float(res[i - 1]["close"])
                events_out.append(dict(zip(EVENT_FIELDS, [s, d, a["type"], _g(p), _g(p * f), _g(f),
                                                          a["source_url"], "mirror_only"])))
        else:
            res, why = adjust_symbol(rows, mine, full_ok)
            ca.write_csv(adj_path, res, list(res[0]))
            level = "unavailable" if not full_ok else ("partial" if why else "full")
            if not full_ok:
                why = [f"{m} 官方表未完整取得({len(problems[m])} 項缺漏)" for m in sorted(markets) if not complete[m]]
            # 研究序列:完整市場用官方,其餘用鏡像
            use = {k: v for k, v in mirrored.items() if k[0] == s
                   and not complete[market_of.get(k) or rows[0]["market"]]}
            use.update(mine)
            rres, rwhy = adjust_symbol(rows, use, True)
            ca.write_csv(res_path, rres, list(rres[0]))
            for (_, d), e in sorted(use.items()):
                if ranges[s][0] < d <= ranges[s][1]:
                    st = "unavailable" if e["factor"] is None or any(w.startswith(d) for w in rwhy) else (
                        "official" if (s, d) in mine else "mirror_only")
                    events_out.append(dict(zip(EVENT_FIELDS, [s, d, e["kind"], _g(e["prev_close"]), _g(e["ref_price"]),
                                                              _g(e["factor"]), e["source_url"], st])))
            ok = sum(r["adj_status"] == "ok" for r in rres)
            cov_res.append(dict(zip(COV_FIELDS, [
                s, rows[0]["market"], "full_official" if level == "full" else ("mirror_partial" if rwhy else "mirror_only"),
                ";".join(rwhy) or "除權息採鏡像;減資/面額變更表未取得", sum(k[0] == s for k in use), ok, len(rres),
                sha(raw_path), sha(res_path)])))
        cov.append(dict(zip(COV_FIELDS, [s, rows[0]["market"], level, ";".join(why),
                                         sum(e["symbol"] == s for e in events_out),
                                         sum(r["adj_status"] == "ok" for r in res), len(res), sha(raw_path),
                                         sha(adj_path)])))
        if is_r48 and not full_ok:
            cov_res.append(dict(cov[-1]))

    events_out.sort(key=lambda e: (e["symbol"], e["ex_date"]))
    ca.write_csv(os.path.join(acts_dir, "events.csv"), events_out, EVENT_FIELDS)
    ca.write_csv(os.path.join(acts_dir, "coverage.csv"), cov, COV_FIELDS)
    ca.write_csv(os.path.join(acts_dir, "coverage_research.csv"), cov_res, COV_FIELDS)

    acts = ca.read_csv(os.path.join(data, "universe", "actions_extra.csv"))
    rec = reconcile(acts, official, complete, market_of, ranges)
    ca.write_csv(os.path.join(acts_dir, "reconcile.csv"), rec,
                 "symbol ex_date type market mirror_ref official_ref result".split())

    # 34 筆跳動
    notes_path = os.path.join(acts_dir, "jump_research.csv")
    notes = {(x["symbol"], x["date"]): x for x in ca.read_csv(notes_path)} if os.path.isfile(notes_path) else {}
    calendar = sorted({r["date"] for rows in raws.values() for r in rows})
    for j in ca.read_csv(os.path.join(data, "universe", "unexplained_jumps.csv")):
        s, a, b = j["symbol"], j["prev_date"], j["date"]
        m = market_of.get((s, b))
        gap = sum(a < d < b for d in calendar)
        off = [e for (x, d), e in official.items() if x == s and a < d <= b]
        mir = [e for (x, d), e in mirrored.items() if x == s and a < d <= b]
        n = notes.get((s, b), {})
        if off and complete.get(m):
            verdict = "官方事件解釋:" + "+".join(e["kind"] for e in off)
        elif mir:
            verdict = "鏡像除權息事件(官方未取得)"
        else:
            verdict = (f"停牌{gap}個交易日後恢復" if gap else "相鄰交易日") + ",無除權息紀錄;" + (
                "官方表無事件,未解釋" if complete.get(m) else "官方減資/面額表未取得,未解釋")
        jumps_auto.append({**j, "market": m, "gap_days": gap, "verdict": verdict,
                           "research_cause": n.get("cause", ""), "research_url": n.get("url", "")})
    fields = ("symbol market prev_date date prev_close close ratio gap_days verdict research_cause research_url").split()
    ca.write_csv(os.path.join(acts_dir, "jumps.csv"), jumps_auto, fields)

    def count(rows_, key):
        c = {}
        for r in rows_:
            k = f"{r['market']}/{r[key]}"
            c[k] = c.get(k, 0) + 1
        return dict(sorted(c.items()))

    summary = {"official_complete": complete, "official_problems": {m: len(p) for m, p in problems.items()},
               "official_validation_errors": [p for v in problems.values() for p in v if "失敗" in p],
               "coverage": count(cov, "level"), "coverage_research": count(cov_res, "level"),
               "events": {k: sum(e["status"] == k for e in events_out) for k in ("official", "mirror_only", "unavailable")},
               "reconcile": {k: sum(r["result"] == k for r in rec) for k in ("一致", "不一致", "官方無", "鏡像無", "官方未取得")},
               "jumps": len(jumps_auto)}
    with open(os.path.join(acts_dir, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.environ.get("R48_DATA", os.path.join(HERE, "..", "r48_data")))
    ap.add_argument("--out", default=os.environ.get("R49_DATA", os.path.join(HERE, "..", "r49_data")))
    ap.add_argument("--mirror")
    a = ap.parse_args()
    print(json.dumps(run(a.data, a.out, a.mirror), ensure_ascii=False, indent=1))
