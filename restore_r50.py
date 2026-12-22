"""R50 代理A:資料收尾(不連網)。包裝 restore_r49,加上官方檔「查詢起訖」驗證,並輸出盤點表。

用法: python3 restore_r50.py [--data ../r48_data] [--r49 ../r49_data] [--out ../r50_data] [--r47 ../r47] [--recompute]
      環境變數 R48_DATA / R49_DATA / R50_DATA / R47_DIR 亦可。

規則:
  官方檔須自帶查詢起訖(strDate/endDate、params.startDate/endDate 或標題/前置列的日期區間),
  且涵蓋整年(2026 至 04-30);沒有、矛盾或不足一律 invalid,該市場不得標 full。
  這只能證明「查詢區間」涵蓋整年,不能獨立證明官方回應沒有漏列。
  上櫃 24 檔欄位格式未知:不猜欄名,restore_r49 不認得就記驗證失敗。
  上櫃 24 檔全部 valid(或指定 --recompute)才把 restore_r49 重算到 {out}/restore/,不覆蓋 R49。

輸出 {out}/actions/: official_audit.csv tpex_status.csv unavailable.csv provenance.csv
  quarantine_artifacts.csv listing.csv capital_events.csv references.csv summary_a.json
  mirror_evidence_a.json(鏡像子集;鏡像目錄不在時沿用,保持可重跑)
"""
import argparse
import csv
import glob
import io
import json
import os
import re
import shutil
from collections import Counter

import corp_actions as ca
import restore_r49 as r49

HERE = os.path.dirname(os.path.abspath(__file__))
TITLES = {"TWT49U": "除權除息計算結果表", "TWTAUU": "減資恢復買賣參考價格", "TWTB8U": "變更股票面額"}
RANGE = re.compile(r"(\d{2,3})\s*[年/](\d{1,2})[月/](\d{1,2})日?\s*(?:至|~|～|-|－)\s*(\d{2,3})\s*[年/](\d{1,2})[月/](\d{1,2})日?")
ST_FIELDS = "market table year status path sha256 range_start range_end rows detail".split()
CAP_FIELDS = ("symbol ex_date event_type market prev_close ref_price open_basis limit_up limit_down cash_per_share "
              "stock_ratio rights_ratio sub_price share_ratio rights_ref reason evidence price_evidence missing "
              "quarantined in_main_pool source").split()
REF_0050 = ("https://www.twse.com.tw/zh/ETFortune/announcement?company=A00005&date=20250617&fund=0050&seq=1&type=other")


# ---------- 官方檔起訖驗證 ----------

def _iso8(s):
    s = str(s).strip()
    return f"{s[:4]}-{s[4:6]}-{s[6:]}" if re.fullmatch(r"\d{8}", s) else None


def _meta(obj, ranges, titles):
    """走訪回應中「資料列以外」的欄位,收集起訖與標題。"""
    if isinstance(obj, dict):
        for a, b in (("strDate", "endDate"), ("startDate", "endDate")):
            if a in obj and b in obj and _iso8(obj[a]) and _iso8(obj[b]):
                ranges.add((_iso8(obj[a]), _iso8(obj[b])))
        for k, v in obj.items():
            if k not in ("data", "fields", "notes", "formula", "extraNotes"):
                _meta(v, ranges, titles)
    elif isinstance(obj, list):
        for v in obj:
            _meta(v, ranges, titles)
    elif isinstance(obj, str):
        titles.append(obj)
        for m in RANGE.finditer(obj):
            g = [int(x) for x in m.groups()]
            ranges.add(tuple(f"{g[i] + 1911:04d}-{g[i + 1]:02d}-{g[i + 2]:02d}" for i in (0, 3)))


def check_file(path, table, year):
    """回傳 (起, 訖, 列數);不合格丟 ValueError。"""
    fields, data = r49._read_table_file(path)
    ranges, titles = set(), []
    with open(path, "rb") as f:
        body = f.read()
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = body.decode("cp950")
    params_action = None
    if path.endswith(".json"):
        j = json.loads(text)
        if str(j.get("stat", "")).lower() != "ok" and "沒有符合" not in str(j.get("stat", "")):
            raise ValueError("回應缺 stat,無法確認是官方回應")
        _meta(j, ranges, titles)
        params_action = (j.get("params") or {}).get("action") if isinstance(j.get("params"), dict) else None
    else:  # CSV:只看表頭列之前的文字
        for row in csv.reader(io.StringIO(text)):
            names = [re.sub(r"\s", "", x) for x in row]
            if any(a in names for a in r49.COLS["symbol"]) and any(a in names for a in r49.COLS["date"]):
                break
            _meta(" ".join(row), ranges, titles)
    if table in TITLES:
        if params_action and params_action != table:
            raise ValueError(f"回應屬於 {params_action},不是 {table}")
        if not any(TITLES[table] in t for t in titles):
            raise ValueError("標題與報表不符或缺標題")
    if fields is not None:
        r49.parse_table(fields, [], path, table)  # 欄名不認得就丟錯(空表也檢查)
    got = r49.parse_table(fields, data, path, table) if data else []
    if not ranges:
        raise ValueError("回應內沒有查詢起訖,無法證明涵蓋整年")
    if len(ranges) > 1:
        raise ValueError(f"起訖資訊互相矛盾: {sorted(ranges)}")
    a, b = ranges.pop()
    need = (f"{year}-01-01", "2026-04-30" if year == 2026 else f"{year}-12-31")
    if a > need[0] or b < need[1]:
        raise ValueError(f"查詢區間 {a}~{b} 未涵蓋 {need[0]}~{need[1]}")
    if any(not a <= e["ex_date"] <= b or e["ex_date"][:4] != str(year) for e in got):
        raise ValueError("資料日期超出查詢區間或年度")
    return a, b, len(got)


def audit(out, market):
    """某市場 3 表 × 8 年逐檔狀態。"""
    folder, tables = r49.TABLES[market]
    res = []
    for table in tables:
        for y in r49.YEARS:
            s = dict.fromkeys(ST_FIELDS, "")
            s.update(market=market, table=table, year=y, status="missing",
                     path=f"official/{folder}/{table}_{y}.{{csv|json}}", detail="尚未取得")
            paths = [p for p in (os.path.join(out, "official", folder, f"{table}_{y}{x}") for x in (".json", ".csv"))
                     if os.path.isfile(p)]
            if paths:
                s.update(path=os.path.relpath(paths[0], out), sha256=r49.sha(paths[0]))
                try:
                    a, b, n = check_file(paths[0], table, y)
                    s.update(status="valid", range_start=a, range_end=b, rows=n, detail="")
                except (ValueError, KeyError, IndexError, AttributeError) as e:
                    s.update(status="invalid", detail=str(e))
            res.append(s)
    return res


_ORIG_LOAD = r49.load_official


def load_official_strict(out, market):
    events, problems = _ORIG_LOAD(out, market)
    for s in audit(out, market):
        if s["status"] == "invalid":
            problems.append(f"{s['path']} 驗證失敗(R50): {s['detail']}")
    return events, problems


def recompute(data, r49_dir, work, mirror=None):
    """以嚴格驗證重跑 restore_r49 到 work(官方檔複製過去,不動 R49)。"""
    shutil.copytree(os.path.join(r49_dir, "official"), os.path.join(work, "official"), dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("*.7z"))
    r49.load_official = load_official_strict
    try:
        return r49.run(data, work, mirror)
    finally:
        r49.load_official = _ORIG_LOAD


# ---------- 掛牌日 ----------

def classify_listing(symbol, listed, first_row, first_tpex, calendar):
    """回傳 (type, 理由)。只有官方上市日+無上櫃前史+首列=上市日起首個交易日,才判 ipo。"""
    if symbol.startswith("0"):
        return "unknown", "ETF/非普通股,不適用初次上市規則"
    if not listed:
        return "unknown", "離線資料沒有官方上市日;資料首日不能當掛牌日"
    if first_tpex and first_tpex < listed:
        return "transfer", f"上市日前鏡像上櫃日檔已有成交列(首見 {first_tpex}),屬上櫃轉上市"
    if listed <= calendar[0]:
        return "unknown", "上市日早於資料期,無法判定當年型態(不影響本期前5日規則)"
    nxt = next((d for d in calendar if d >= listed), None)
    if first_row != nxt:
        return "unknown", f"資料首列 {first_row} 與上市日後首個交易日 {nxt} 不一致"
    if first_row < listed:
        return "unknown", "上市日前已有資料列"
    return "ipo", "官方上市日;鏡像上市/上櫃日檔在上市日前均無此代號;首列=上市日起首個交易日"


# ---------- 公司行動 ----------

def official_event(table, fields, row, source):
    """官方表一列 -> 股數/現金帳證據列(只填表內有的欄位)。"""
    f = dict(zip([re.sub(r"<[^>]*>|\s", "", str(x)) for x in fields], [str(x).strip() for x in row]))

    def get(*names):
        v = next((f[n] for n in names if n in f), "")
        return "" if v in ("--", "-") else v.replace(",", "")

    e = r49.parse_table(fields, [row], source, table)[0]
    r = dict.fromkeys(CAP_FIELDS, "")
    r.update(symbol=e["symbol"], ex_date=e["ex_date"], prev_close=r49._g(e["prev_close"]),
             ref_price=r49._g(ca._num(get(*r49.COLS["ref"]))), open_basis=get("開盤競價基準", "開始交易基準價"),
             limit_up=get("漲停價格", "漲停價"), limit_down=get("跌停價格", "跌停價"),
             price_evidence="official", source=source)
    if table in r49.EXRIGHT:
        if e["kind"] == "除息":
            cash = ca._num(get("權值+息值", "息值"))
            r.update(event_type="cash_div", cash_per_share=r49._g(cash), evidence="official" if cash else "unknown",
                     missing="發放日" if cash else "現金股利;發放日")
        else:
            r.update(event_type="exright_unknown", evidence="unknown",
                     missing="現金股利;無償配股率;現增認購率;認購價;繳款期限;發放/上市日")
    elif table in r49.REDUCTION:
        reason, rref = get("減資原因"), ca._num(get("除權參考價"))
        r.update(event_type="reduction", reason=reason, rights_ref=r49._g(rref))
        if "彌補虧損" in reason and not rref and e["prev_close"] and r["ref_price"]:
            r.update(share_ratio=r49._g(e["prev_close"] / float(r["ref_price"])), evidence="official",
                     missing="換股率原值(share_ratio 由官方公式反推,含進位誤差)")
        else:
            r.update(evidence="unknown", missing="減資換股率;每股退還股款" + (";現增認購率;認購價" if rref else ""))
    else:
        r.update(event_type="par_change", share_ratio=r49._g(e["shares"]), evidence="official",
                 missing="換股率原值(share_ratio 由官方公式反推)")
    return r


def split_exright(base, detail):
    """除權/權息:以鏡像保存的詳細資料拆成現金/配股/現增三列(非官方)。"""
    out = []
    for typ, col, key, per in (("cash_div", "每股現金股利", "cash_per_share", 1),
                               ("stock_div", "每千股無償配股", "stock_ratio", 1000),
                               ("rights", "每千股認購", "rights_ratio", 1000)):
        v = ca._num(detail.get(col, ""))
        if v:
            r = dict(base, event_type=typ, evidence="mirror", missing="官方原文未取得;發放/上市日")
            r[key] = f"{v / per:.10g}"
            if typ == "rights":
                r["sub_price"] = f"{ca._num(detail.get('每股認購金額', '')) or ''}"
                r["missing"] = "官方原文未取得;繳款期限;實際認股率;新股上市日"
            out.append(r)
    return out or [base]


def capital_events(r49_dir, raws, evidence, extra, r48_acts, main_pool, quarantined):
    rows = []

    def inside(s, d):
        return s in raws and raws[s][0]["date"] < d <= raws[s][-1]["date"]

    folder, tables = r49.TABLES["TWSE"]
    for table in tables:
        for y in r49.YEARS:
            p = os.path.join(r49_dir, "official", folder, f"{table}_{y}.json")
            if not os.path.isfile(p):
                continue
            fields, data = r49._read_table_file(p)
            for row in data:
                r = official_event(table, fields, row, f"official/{folder}/{table}_{y}.json")
                s, d = r["symbol"], r["ex_date"]
                if not inside(s, d):
                    continue
                r["market"] = "TWSE"
                det = evidence["detail"].get(f"{d}|{s}")
                rows += split_exright(r, det) if det and r["event_type"] == "exright_unknown" else [r]
    seen = {(r["symbol"], r["ex_date"]) for r in rows}
    for a in extra:  # 官方上市表沒有的(上櫃期間)事件:僅鏡像
        s, d = a["symbol"], a["ex_date"]
        if (s, d) in seen or not inside(s, d):
            continue
        r = dict.fromkeys(CAP_FIELDS, "")
        r.update(symbol=s, ex_date=d, event_type=a["type"], ref_price=a["ref_price"], source=a["source_url"],
                 market=next(x["market"] for x in raws[s] if x["date"] >= d),
                 evidence="mirror" if a["status"] == "verified" else "unknown",
                 price_evidence="mirror", missing="官方原文;前收;開始交易基準價;漲跌停;發放/繳款日")
        if a["type"] == "cash_div":
            r["cash_per_share"] = a["cash"]
        elif a["type"] == "stock_div":
            r["stock_ratio"] = a["ratio"]
        else:
            r.update(rights_ratio=a["ratio"], sub_price=a["cash"])
        rows.append(r)
    for a in r48_acts:  # 0050 分割(官方除權息表不含分割)
        if a["symbol"] == "0050" and a["type"] == "split" and inside("0050", a["ex_date"]):
            r = dict.fromkeys(CAP_FIELDS, "")
            r.update(symbol="0050", ex_date=a["ex_date"], event_type="split", market="TWSE", share_ratio=a["ratio"],
                     evidence="mirror", source=a["source_url"],
                     missing="官方公告未於本機抓取(見 references.csv);evidence=mirror 代表媒體來源")
            rows.append(r)
    for r in rows:
        r["quarantined"] = int(r["symbol"] in quarantined)
        r["in_main_pool"] = int(r["symbol"] in main_pool)
    return sorted(rows, key=lambda r: (r["symbol"], r["ex_date"], r["event_type"]))


# ---------- 鏡像子集 ----------

def mirror_evidence(mirror, symbols, saved):
    """各代號在鏡像上市/上櫃日檔的首見日,與上市除權息詳細資料。鏡像不在就讀已存子集。"""
    if not os.path.isdir(mirror):
        with open(saved, encoding="utf-8") as f:
            return json.load(f)
    ev = {"first": {"TWSE": {}, "TPEx": {}}, "detail": {}}
    for m, folder in (("TWSE", "stock_day_all"), ("TPEx", "tpex_stock_day_all")):
        for p in sorted(glob.glob(os.path.join(mirror, folder, "20*", "*.csv"))):
            d = os.path.basename(p)[:-4]
            if d > r49.END:
                continue
            for r in ca.read_csv(p):
                s = r["Code"].strip()
                if s in symbols:
                    ev["first"][m].setdefault(s, d)
    for p in sorted(glob.glob(os.path.join(mirror, "ex_rights_detail", "20*", "*.csv"))):
        d = os.path.basename(p)[:-4]
        if d <= r49.END:
            for r in ca.read_csv(p):
                if r["股票代號"].strip() in symbols:
                    ev["detail"][f"{d}|{r['股票代號'].strip()}"] = r
    with open(saved, "w", encoding="utf-8") as f:
        json.dump(ev, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return ev


def _opt(path):
    return ca.read_csv(path) if os.path.isfile(path) else []


def run(data, r49_dir, out, r47, mirror=None, force_recompute=False):
    acts = os.path.join(out, "actions")
    os.makedirs(acts, exist_ok=True)
    mirror = mirror or os.path.join(data, "universe", "cache", "TWSE-daily", "data")
    raws = {os.path.basename(p)[:-4]: ca.read_csv(p) for p in sorted(glob.glob(os.path.join(data, "raw", "*.csv")))}
    raws.pop("TAIEX", None)
    cov48 = {r["symbol"]: r for r in _opt(os.path.join(data, "universe", "coverage.csv"))}
    cov49 = {r["symbol"]: r for r in _opt(os.path.join(r49_dir, "actions", "coverage.csv"))}

    st = audit(r49_dir, "TWSE") + audit(r49_dir, "TPEx")
    ca.write_csv(os.path.join(acts, "official_audit.csv"), st, ST_FIELDS)
    tpex = [s for s in st if s["market"] == "TPEx"]
    ca.write_csv(os.path.join(acts, "tpex_status.csv"), tpex, ST_FIELDS)
    ok = {m: sum(s["status"] == "valid" for s in st if s["market"] == m) for m in ("TWSE", "TPEx")}

    # 來源盤點與隔離
    xcheck = Counter(r["symbol"] for r in _opt(os.path.join(data, "universe", "crosscheck.csv")) if r["check"] == "TPEx官網")
    prov = []
    for s, rows in raws.items():
        kinds = sorted({"joy40217鏡像:" + r["source"].split(":data/")[1].split("/")[0] if ":data/" in r["source"]
                        else "官網URL:" + r["source"].split("/")[2] for r in rows})
        prog = sum("tpex.org.tw" in r["source"] for r in rows)
        mir = sum(r["market"] == "TPEx" for r in rows)
        why = []
        if prog:
            why.append(f"{prog} 列為本專案程式向櫃買站下載")
        if mir:
            why.append(f"{mir} 列為上櫃行情,來自鏡像以自動程式向櫃買中心抓取(授權未核實)")
        if s == "6423":
            why.append("上市後轉入上櫃期間,一併排除")
        prov.append({"symbol": s, "market": "|".join(sorted({r["market"] for r in rows})), "source": "|".join(kinds),
                     "tpex_program_rows": prog, "quarantined": int(bool(why)), "reason": ";".join(why),
                     "tpex_mirror_rows": mir, "rows": len(rows), "tpex_program_crosscheck_rows": xcheck[s],
                     "r49_level": cov49.get(s, {}).get("level", ""),
                     "main_pool": int(cov49.get(s, {}).get("level") == "full" and not why)})
    ca.write_csv(os.path.join(acts, "provenance.csv"), prov, list(prov[0]))
    main_pool = {p["symbol"] for p in prov if p["main_pool"]}
    quarantined = {p["symbol"] for p in prov if p["quarantined"]}

    arts = []
    for pat, why in (("universe/cache/tpex_official/*.json", "R48 程式下載櫃買單日行情(僅交叉比對,未寫入 raw)"),
                     ("universe/cache/tpex_delisted_*.json", "R48 程式下載櫃買終止上櫃清單"),
                     ("universe/tpex_delisted.csv", "由上述清單產生"),
                     ("universe/coverage.csv", "僅 delisted_tpex 欄來自上述清單"),
                     ("universe/crosscheck.csv", "僅 check=TPEx官網 列來自上述下載")):
        arts += [{"root": "r48_data", "path": os.path.relpath(p, data), "reason": why, "sha256": r49.sha(p)}
                 for p in sorted(glob.glob(os.path.join(data, pat)))]
    for p in sorted(glob.glob(os.path.join(r49_dir, "official", "tpex", "*"))):
        arts.append({"root": "r49_data", "path": os.path.relpath(p, r49_dir),
                     "reason": "R49 程式取得的櫃買開放資料/條款頁,未用於還原;R50 不使用", "sha256": r49.sha(p)})
    ca.write_csv(os.path.join(acts, "quarantine_artifacts.csv"), arts, ["root", "path", "reason", "sha256"])

    # 61 檔
    missing = [f"{s['table']}_{s['year']}" for s in tpex if s["status"] != "valid"]
    jumps = Counter(r["symbol"] for r in _opt(os.path.join(data, "universe", "unexplained_jumps.csv")))
    extra = _opt(os.path.join(data, "universe", "actions_extra.csv"))
    n_ev = Counter(r["symbol"] for r in extra)
    unav = []
    for s, c in cov49.items():
        if c["level"] == "full":
            continue
        why = []
        if missing:
            why.append(f"缺上櫃官方表 {len(missing)}/24")
        p = next(x for x in prov if x["symbol"] == s)
        why.append(f"上櫃行情 {p['tpex_mirror_rows']} 列授權未核實(隔離)")
        if s == "6423":
            why.append("橫跨上市/上櫃,上櫃期間缺官方公司行動")
        unav.append({"symbol": s, "name": cov48.get(s, {}).get("name", ""), "market": p["market"],
                     "r49_level": c["level"], "tpex_rows": p["tpex_mirror_rows"], "mirror_events": n_ev[s],
                     "unexplained_jumps_r48": jumps[s], "missing_official_files": len(missing), "reason": ";".join(why)})
    unav.sort(key=lambda r: r["symbol"])
    ca.write_csv(os.path.join(acts, "unavailable.csv"), unav,
                 "symbol name market r49_level tpex_rows mirror_events unexplained_jumps_r48 missing_official_files reason".split())

    # 掛牌日
    ev = mirror_evidence(mirror, set(raws), os.path.join(acts, "mirror_evidence_a.json"))
    listed_path = os.path.join(r47, "listed.json")
    listed = {}
    if os.path.isfile(listed_path):
        with open(listed_path, encoding="utf-8") as f:
            for r in json.load(f):
                d = _iso8(r.get("上市日期", ""))
                if d:
                    listed[r["公司代號"].strip()] = d
        src = "r47/listed.json(上市公司基本資料,出表1151219;欄位同 TWSE OpenAPI t187ap03_L,檔內未記下載網址)"
    else:
        listed = {s: r["listed_twse"] for s, r in cov48.items() if r.get("listed_twse")}
        src = "r48_data/universe/coverage.csv listed_twse(源自 r47/listed.json)"
    calendar = sorted({r["date"] for rows in raws.values() for r in rows})
    lst = []
    for s, rows in raws.items():
        d = listed.get(s) or cov48.get(s, {}).get("listed_twse", "")
        typ, why = classify_listing(s, d, rows[0]["date"], ev["first"]["TPEx"].get(s), calendar)
        note = [why]
        if d:
            note.append(src)
        if typ == "ipo":
            c = [float(r["close"]) for r in rows[:6] if r["close"]]
            big = sum(abs(b / a - 1) > 0.105 for a, b in zip(c, c[1:]))
            note.append(f"佐證(非判定依據):首列 {rows[0]['date']},第2~6列收盤變動逾10.5% 共 {big} 次")
        lst.append({"symbol": s, "listed_date": d, "type": typ, "evidence": ";".join(note),
                    "first_row": rows[0]["date"]})
    ca.write_csv(os.path.join(acts, "listing.csv"), lst, "symbol listed_date type evidence first_row".split())

    cap = capital_events(r49_dir, raws, ev, extra, _opt(os.path.join(data, "actions", "corporate_actions.csv")),
                         main_pool, quarantined)
    ca.write_csv(os.path.join(acts, "capital_events.csv"), cap, CAP_FIELDS)
    ca.write_csv(os.path.join(acts, "references.csv"), [{
        "symbol": "0050", "event": "分割(2025-06-18,1拆4)", "url": REF_0050,
        "note": "由 GPT R47 提供、本機未抓取(該站禁止自動化)"}], ["symbol", "event", "url", "note"])

    redo = None
    if ok["TPEx"] == 24 or force_recompute:
        redo = recompute(data, r49_dir, os.path.join(out, "restore"), mirror if os.path.isdir(mirror) else None)
    pool = [p for p in prov if p["main_pool"]]
    main_cap = [r for r in cap if r["in_main_pool"]]
    summary = {
        "official_valid": {m: f"{n}/24" for m, n in ok.items()},
        "raw_symbols": len(prov), "raw_rows": sum(p["rows"] for p in prov),
        "tpex_program_rows_total": sum(p["tpex_program_rows"] for p in prov),
        "quarantined_symbols": len(quarantined), "main_pool": len(pool),
        "main_pool_tpex_program_rows": sum(p["tpex_program_rows"] for p in pool),
        "main_pool_tpex_market_rows": sum(p["tpex_mirror_rows"] for p in pool),
        "unavailable": len(unav), "newly_restored": 0 if ok["TPEx"] < 24 else None,
        "listing": dict(Counter(r["type"] for r in lst)),
        "listing_main_pool_ipo": [r["symbol"] for r in lst if r["type"] == "ipo" and r["symbol"] in main_pool],
        "capital_events": len(cap),
        "capital_events_main_pool": {f"{t}/{e}": n for (t, e), n in
                                     sorted(Counter((r["event_type"], r["evidence"]) for r in main_cap).items())},
        "recompute": None if redo is None else {"official_complete": redo["official_complete"],
                                                "coverage": redo["coverage"]},
    }
    with open(os.path.join(acts, "summary_a.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    for flag, env, rel in (("--data", "R48_DATA", "r48_data"), ("--r49", "R49_DATA", "r49_data"),
                           ("--out", "R50_DATA", "r50_data"), ("--r47", "R47_DIR", "r47")):
        ap.add_argument(flag, default=os.environ.get(env, os.path.join(HERE, "..", rel)))
    ap.add_argument("--mirror")
    ap.add_argument("--recompute", action="store_true")
    a = ap.parse_args()
    print(json.dumps(run(a.data, a.r49, a.out, a.r47, a.mirror, a.recompute), ensure_ascii=False, indent=1))
