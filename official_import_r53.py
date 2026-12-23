# -*- coding: utf-8 -*-
"""【R53，R55 加封存來源】證交所／櫃買官方檔匯入器（CSV／XLSX／JSON）。只讀本機檔案，不連網、不自動下載。

用法：
  python official_import_r53.py validate 檔案 --market TWSE --label official_manual_download --source-page <下載頁網址>
  python official_import_r53.py import   檔案 --store <庫目錄> --market TPEx --label ... [--mirror-dir r48_data/raw]
  python official_import_r53.py import   封存檔.json --store <庫目錄> --market TWSE --label official_archived_response \
         --archive-manifest <原 manifest.json> --archive-location "R47_validation_package.zip!/raw/manifest.json"
  python official_import_r53.py list --store <庫目錄>
來源標籤：official_manual_download＝使用者聲明自己從官網下載；official_archived_response＝程式抓取後封存的官方網址回應，
  網址、抓取時間、列數一律取自原 manifest 並逐項核對；synthetic_parser_test＝編造的測試檔。JSON 是端點回應，不收人工下載標籤。
結束碼：0 全部接受（或同檔已匯入）、2 部分列拒收、3 整檔拒收、4 用法錯誤。

庫目錄：<store>/<official|synthetic_test>/
  originals/ 原檔（檔名前綴為 SHA256 前 16 碼）、prices/<市場>_<代號>.csv、reports/<匯入編號>.json＋_rejects.csv、
  manifest.jsonl（每次嘗試一列，含失敗；封存檔多一欄 provenance）、superseded.csv（獲准更正時被換下的舊列）、
  source_manifests/（封存檔的原 manifest 副本）。舊庫不改寫：同一檔已用別的標籤匯入過時只回報，不改標籤。
規則：
  - 官方值與鏡像值分欄（official_* / mirror_*），不修改鏡像原檔。
  - 與庫內既有官方值不同 → 整檔拒收；要更正必須 --allow-replace 並寫 --replace-reason，舊列留在 superseded.csv。
  - 含 SYNTHETIC 標記的檔只能用 synthetic_parser_test 標籤，另放 synthetic_test/，load_official() 不會讀到。
  - 來源是使用者聲明＋檔內線索，本工具無法證明檔案真的由官方網站下載。
"""
import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import statistics
import sys
import unicodedata
from contextlib import contextmanager
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import table_reader_r53 as T

try:
    import fcntl
except ImportError:      # Windows
    fcntl = None
    import msvcrt

HERE = os.path.dirname(os.path.abspath(__file__))
OFFICIAL, ARCHIVED, SYNTHETIC = "official_manual_download", "official_archived_response", "synthetic_parser_test"
OFFICIAL_LABELS = (OFFICIAL, ARCHIVED)
CLASS_DIR = {OFFICIAL: "official", ARCHIVED: "official", SYNTHETIC: "synthetic_test"}
LABEL_ZH = {OFFICIAL: "官方人工下載（使用者聲明）", ARCHIVED: "官方封存回應（程式抓取，依原 manifest）", SYNTHETIC: "SYNTHETIC 測試檔，非市場資料"}
EVIDENCE = {OFFICIAL: "使用者聲明由官方網站人工下載；本工具只核對網域、版面與數值，不能證明出處",
            ARCHIVED: "程式抓取後封存的官方網址回應；代號、年月、網址、HTTP 狀態與列數已和原 manifest 核對，檔案沒有官方簽章",
            SYNTHETIC: "編造的解析器測試檔，不是市場資料"}
HOSTS = {"TWSE": "twse.com.tw", "TPEx": "tpex.org.tw"}
MARK = "SYNTHETIC"
FORBIDDEN_STORE = {"r47", "r48_data", "r49_data", "r50_data"}
CALENDAR = os.path.join(HERE, "data", "twse_calendar_2019_2026.csv")
PRICE = ("open", "high", "low", "close")
VALUES = PRICE + ("volume", "value")
SYMBOL_RE = re.compile(r"[0-9][0-9A-Z]{3,6}")
NUMBER_RE = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?")
BLANK = {"", "-", "--", "---", "----", "－", "－－"}
# 標準欄 → {檔內欄名（去空白與括號單位後）: (單位, 換算倍數)}
HEADERS = {
    "date": {"日期": None}, "symbol": {"證券代號": None, "股票代號": None, "代號": None},
    "open": {"開盤價": None, "開盤": None}, "high": {"最高價": None, "最高": None},
    "low": {"最低價": None, "最低": None}, "close": {"收盤價": None, "收盤": None},
    "volume": {"成交股數": ("股", 1), "成交仟股": ("仟股", 1000), "成交千股": ("千股", 1000), "成交張數": ("張", 1000)},
    "value": {"成交金額": ("元", 1), "成交仟元": ("仟元", 1000), "成交千元": ("千元", 1000)},
}
PAREN_UNITS = {"volume": {"股": 1, "仟股": 1000, "千股": 1000, "張": 1000}, "value": {"元": 1, "仟元": 1000, "千元": 1000}}
FIELDS = (["date", "symbol", "market"] + ["official_" + k for k in VALUES] + ["volume_precision", "value_precision", "flags",
          "source_label", "source_file", "source_sha256", "import_id"] + ["mirror_" + k for k in VALUES] + ["mirror_source", "mirror_check"])


class UsageError(Exception):
    pass


class Fatal(Exception):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code, self.detail = code, detail


# ------------------------------------------------------------------ 基本轉換
def nfkc(s):
    return unicodedata.normalize("NFKC", str(s if s is not None else "")).strip()


def norm_symbol(s):
    s = nfkc(s)
    if s.startswith('="') and s.endswith('"'):
        s = s[2:-1]
    return s.strip().upper()


def parse_date(s):
    """民國（113/01/02、1130102、113年01月02日）或西元（2024-01-02、20240102）→ ISO；認不得回 None。"""
    s = nfkc(s).rstrip("*").strip()
    m = (re.fullmatch(r"(\d{4}|\d{2,3})[/年.-](\d{1,2})[/月.-](\d{1,2})日?", s) or re.fullmatch(r"(\d{4})(\d\d)(\d\d)", s)
         or re.fullmatch(r"(\d{3})(\d\d)(\d\d)", s))
    if not m:
        return None
    y, mo, d = map(int, m.groups())
    try:
        return dt.date(y if y >= 1911 else y + 1911, mo, d).isoformat()
    except ValueError:
        return None


def parse_number(s):
    """回傳 Decimal；空值符號回 None；其他文字丟 ValueError（不猜）。"""
    s = nfkc(s)
    if s in BLANK:
        return None
    if not NUMBER_RE.fullmatch(s):
        raise ValueError(s)
    return Decimal(s.replace(",", ""))


def text(x):
    if x is None:
        return ""
    s = format(x, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


# ------------------------------------------------------------------ 表頭、標題
def map_header(row):
    """回傳 (對映, 未使用欄名)；同一標準欄對到兩欄丟 Fatal。"""
    got, extra = {}, []
    for i, raw in enumerate(row):
        name = re.sub(r"\s", "", nfkc(raw))
        m = re.fullmatch(r"(.+?)\(([^)]*)\)", name)
        base, unit = (m.group(1), m.group(2)) if m else (name, None)
        key = next((k for k, al in HEADERS.items() if base in al), None)
        if key is None or (unit is not None and unit not in PAREN_UNITS.get(key, {})):
            if name:
                extra.append(name)
            continue
        if key in got:
            raise Fatal("ambiguous_columns", f"「{got[key]['header']}」與「{name}」都對到 {key}，無法決定用哪一欄")
        u = (unit, PAREN_UNITS[key][unit]) if unit is not None else HEADERS[key][base]
        got[key] = {"index": i, "header": name, **({"unit": u[0], "multiplier": u[1]} if u else {})}
    return got, extra


def find_header(rows):
    """找含價格欄的表頭列。回傳 (列號, 對映, 未使用欄)；找不到時指出最接近的一列缺哪些欄。"""
    best = None
    for i, row in enumerate(rows):
        names = {re.sub(r"\s", "", nfkc(x)) for x in row}
        score = sum(any(re.sub(r"\(.*", "", n) in al for n in names) for k, al in HEADERS.items())
        if best is None or score > best[0]:
            best = (score, i)
        if score >= 5 and ("date" in _loose(names) or "symbol" in _loose(names)):
            got, extra = map_header(row)
            miss = [k for k in PRICE + ("volume",) if k not in got]
            if miss:
                raise Fatal("missing_columns", f"第 {i + 1} 列表頭缺必要欄 {miss}；檔內欄名：{sorted(names - {''})}")
            return i, got, extra
    raise Fatal("missing_columns", f"找不到行情表頭（最接近第 {best[1] + 1} 列，只認得 {best[0]} 欄）" if best else "沒有任何列")


def _loose(names):
    return {k for k, al in HEADERS.items() if any(re.sub(r"\(.*", "", n) in al for n in names)}


def read_preamble(rows):
    """表頭之前的文字 → 宣告的代號、單日日期、年月、市場線索。"""
    txt = " ".join(nfkc(c) for r in rows for c in r if nfkc(c))
    out = {"text": txt, "symbol": None, "date": None, "month": None, "market": None}
    m = re.search(r"(\d{2,4})年\s*(\d{1,2})月(?:\s*(\d{1,2})日)?", txt) or re.search(r"資料日期\s*[::]\s*(\d{2,4})/(\d{1,2})(?:/(\d{1,2}))?", txt)
    if m:
        y = int(m[1]) if int(m[1]) >= 1911 else int(m[1]) + 1911
        out["month"] = f"{y:04d}-{int(m[2]):02d}"
        if m[3]:
            out["date"] = parse_date(f"{y}/{m[2]}/{m[3]}")
            if out["date"] is None:
                raise Fatal("bad_declared_date", f"標題日期不合法：{m[0]}")
    m = re.search(r"(?:股票|證券)代號\s*[::]\s*([0-9A-Z]{4,7})", txt) or re.search(r"\d年\s*\d{1,2}月\s+([0-9][0-9A-Z]{3,6})\s", txt)
    if m:
        out["symbol"] = m[1]
    if re.search(r"上櫃|櫃買|櫃檯買賣|TPEx", txt, re.I):
        out["market"] = "TPEx"
    elif re.search(r"證券交易所|上市(?:股票|公司|證券)", txt):
        out["market"] = "TWSE"
    return out


# ------------------------------------------------------------------ 檢查一張表
def closed_days(path):
    if not path or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8", newline="") as f:
        return {r["date"] for r in csv.DictReader(f) if r["kind"] == "market_closed"}


def missing_days(dates, closed):
    lo, hi = dt.date.fromisoformat(min(dates)), dt.date.fromisoformat(max(dates))
    have, out = set(dates), []
    while lo <= hi:
        s = lo.isoformat()
        if lo.weekday() < 5 and s not in have and s not in (closed or ()):
            out.append(s)
        lo += dt.timedelta(days=1)
    return out


def parse_row(raw, cols, pre, symbol, today):
    """一列 → (值 dict, 拒收原因, 說明)。"""
    def cell(k):
        return raw[cols[k]["index"]] if k in cols and cols[k]["index"] < len(raw) else ""
    sym = norm_symbol(cell("symbol")) if "symbol" in cols else symbol
    d = parse_date(cell("date")) if "date" in cols else pre["date"]
    row = {"symbol": sym, "date": d}
    if not SYMBOL_RE.fullmatch(sym or ""):
        return row, "bad_symbol", f"代號「{sym}」不是 4–7 碼（試算表可能吃掉前導零，不自動補）"
    if d is None:
        return row, "bad_date", f"日期「{nfkc(cell('date'))}」不合法"
    if d > today:
        return row, "future_date", f"{d} 晚於今天 {today}"
    if (pre["date"] and d != pre["date"]) or (pre["month"] and not d.startswith(pre["month"])):
        return row, "date_outside_declared_period", f"{d} 不在標題宣告的 {pre['date'] or pre['month']}"
    try:
        for k in VALUES:
            v = parse_number(cell(k)) if k in cols else None
            if v is not None and k in ("volume", "value"):
                v *= cols[k]["multiplier"]
                if v < 0 or v != v.to_integral_value():
                    raise ValueError(f"{k}={text(v)}")
            row[k] = v
    except ValueError as e:
        return row, "bad_number", f"數值無法辨識：{e}"
    if row["volume"] is None:
        return row, "bad_number", "成交量空白"
    p = [row[k] for k in PRICE]
    if any(x is None for x in p) and any(x is not None for x in p):
        return row, "partial_blank_price", "開高低收只有部分空白"
    flags = []
    if p[0] is None:
        flags.append("no_trade" if row["volume"] == 0 else "blank_price_with_volume")
    else:
        if min(p) <= 0:
            return row, "bad_price", "價格不是正數"
        if row["high"] < max(p) or row["low"] > min(p):
            return row, "suspicious_ohlc", f"開 {p[0]} 高 {p[1]} 低 {p[2]} 收 {p[3]} 順序矛盾"
        if row["volume"] == 0:
            flags.append("price_with_zero_volume")
    row["flags"] = ";".join(flags)
    return row, None, ""


def check_units(rows, cols):
    """用 成交金額÷成交量÷收盤價 檢查單位；中位數偏離 1 太多代表欄名單位與實際不符。"""
    r = [float(x["value"] / x["volume"] / x["close"]) for x in rows
         if x.get("value") and x.get("volume") and x.get("close")]
    if not r:
        return None
    med = statistics.median(r)
    if not 0.5 <= med <= 2:
        raise Fatal("unit_mismatch", f"成交金額÷成交量約為收盤價的 {med:.6g} 倍，單位與欄名（{cols['volume']['header']}、{cols['value']['header']}）不符")
    return round(med, 6)


def pick_table(tables, sheet):
    if sheet is not None:
        if sheet not in tables:
            raise Fatal("sheet_not_found", f"沒有工作表「{sheet}」；現有：{list(tables)}")
        tables = {sheet: tables[sheet]}
    ok, err = [], None
    for n, rows in tables.items():
        try:
            ok.append((n, rows, *find_header(rows)))
        except Fatal as e:
            err = err or e
    if not ok:
        raise err
    if len(ok) > 1:
        raise Fatal("sheet_ambiguous", f"多個工作表都有行情：{[x[0] for x in ok]}，請用 --sheet 指定")
    return ok[0]


def official_url(url, market):
    try:
        u = urlsplit(url or "")
        host = (u.hostname or "").lower()
    except ValueError:
        return False
    return u.scheme == "https" and (host == HOSTS[market] or host.endswith("." + HOSTS[market]))


def archive_evidence(path, location, market, rep):
    """用原 manifest 核對封存回應，回傳 (來源紀錄, manifest 位元組)；任何一項對不上就整檔拒收。manifest 沒寫的值記 unknown。"""
    def bad(why):
        raise Fatal("archive_mismatch", why)
    with open(path, "rb") as f:
        raw = f.read()
    sym, month = rep["declared"]["symbol"], (rep["declared"]["month"] or "").replace("-", "")
    if not sym or not month:
        bad("檔案標題沒有代號與年月，無法對應 manifest")
    try:
        man = json.loads(raw.decode("utf-8-sig"))
        hits = [m for i in man["items"] if i["symbol"] == sym for m in i["months"] if m["ym"] == month]
        if man.get("source") not in (None, market):
            bad(f"manifest 的來源是 {man['source']}，不是 {market}")
        if len(hits) != 1:
            bad(f"manifest 有 {len(hits)} 筆 {sym}／{month}，需要剛好一筆")
        m = hits[0]
        url, http, rows, fsha, at = str(m["url"]), m["http"], m["rows"], m.get("sha256"), man.get("fetched_at")
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        bad(f"manifest 無法讀取或缺必要欄位：{type(e).__name__}")
    if not official_url(url, market):
        bad(f"manifest 網址不是 {HOSTS[market]} 的 https 網址")
    q = parse_qs(urlsplit(url).query)
    if q.get("stockNo") != [sym] or not q.get("date", [""])[0].startswith(month):
        bad("manifest 網址的代號或年月與檔案不同")
    if http != 200:
        bad(f"manifest 記錄的 HTTP 狀態是 {http}，不是 200")
    if rows != rep["data_rows"]:
        bad(f"manifest 記錄 {rows} 列，檔案有 {rep['data_rows']} 列")
    if fsha is not None and fsha != rep["sha256"]:
        bad("檔案雜湊與 manifest 記錄不同")
    sha = sha256_bytes(raw)
    return {"fetch_method": "程式抓取（原 manifest 逐檔記錄網址與 HTTP 狀態）", "source_url": url, "http_status": http,
            "fetched_at": at if isinstance(at, str) and at else "unknown", "fetched_at_scope": "原 manifest 的整批時間，不是逐檔時間",
            "manifest_location": location, "manifest_sha256": sha, "manifest_entry": f"symbol={sym}, ym={month}, rows={rows}",
            "manifest_file_hash": "與 manifest 記錄相同" if fsha else "manifest 未記錄檔案雜湊；original_sha256 是匯入時計算",
            "manifest_kept": f"source_manifests/{sha[:16]}_{safe_name(path)}", "original_sha256": rep["sha256"]}, raw


def check_source(tables, name, market, label, source_page):
    marked = MARK in name.upper() or any(MARK in nfkc(c).upper() for rows in tables.values() for r in rows for c in r)
    if label == SYNTHETIC:
        if not marked:
            raise Fatal("synthetic_without_marker", "測試標籤只收含 SYNTHETIC 標記的假檔")
        return
    if marked:
        raise Fatal("synthetic_labelled_official", "檔案含 SYNTHETIC 標記，不能標成官方檔")
    if label == ARCHIVED:                 # 網址取自原 manifest，見 archive_evidence
        return
    if not official_url(source_page, market):
        raise Fatal("source_page_not_official", f"官方檔需附 {HOSTS[market]} 的 https 下載頁網址（只記錄，不連線）")


def analyse(body, name, market, label, source_page, symbol, sheet, calendar, today, rep):
    """填好 rep 並回傳接受列；整檔問題丟 Fatal。"""
    try:
        tables = T.read_tables(body)
    except T.ReadError as e:
        raise Fatal("unreadable", str(e))
    check_source(tables, name, market, label, source_page)
    if label == OFFICIAL and T.is_json(body):
        raise Fatal("json_labelled_manual", f"JSON 是官方端點的回應，不是網站下載檔；請用 {ARCHIVED} 並附原 manifest")
    sname, rows, hi, cols, extra = pick_table(tables, sheet)
    pre = read_preamble(rows[:hi])
    rep.update(sheet=sname, header_row=hi + 1, declared={k: pre[k] for k in ("symbol", "date", "month", "market")},
               field_mapping={k: {"header": v["header"], "column": v["index"] + 1} for k, v in cols.items()}, unmapped_columns=extra,
               units={k: {x: cols[k][x] for x in ("header", "unit", "multiplier")} for k in ("volume", "value") if k in cols})
    hint = pre["market"] or ("TPEx" if cols["volume"]["multiplier"] != 1 else None)
    rep["market_evidence"] = f"檔內文字／單位顯示 {hint}" if hint else "檔內未載明市場，依使用者聲明"
    if hint and hint != market:
        raise Fatal("market_mismatch", f"聲明 {market}，但檔內線索是 {hint}")
    if "symbol" not in cols:
        want = norm_symbol(symbol) if symbol else None
        if want and pre["symbol"] and want != pre["symbol"]:
            raise Fatal("symbol_mismatch", f"指定代號 {want} 與標題 {pre['symbol']} 不同")
        symbol = want or pre["symbol"]
        if not symbol:
            raise Fatal("symbol_missing", "檔內沒有代號欄也沒有標題代號，請用 --symbol 指定")
    elif symbol:
        raise Fatal("symbol_mismatch", "檔案有代號欄，不能再用 --symbol 指定單一代號")
    if "date" not in cols and not pre["date"]:
        raise Fatal("date_missing", "檔內沒有日期欄，標題也沒有完整日期")

    rejects, parsed, order = [], [], []
    for n, raw in enumerate(rows[hi + 1:], hi + 2):
        filled = [nfkc(c) for c in raw if nfkc(c)]
        if not filled:
            continue
        if len(filled) < 5:       # 註腳（說明、共 N 筆），不是資料列；原文留在報告
            rep["skipped_notes"].append(" ".join(filled))
            continue
        row, why, detail = parse_row(raw, cols, pre, symbol, today)
        row.update(line=n, raw=[str(c) for c in raw])
        rep["data_rows"] += 1
        if row["date"]:
            order.append((row["symbol"], row["date"]))
        if why:
            rejects.append({"line": n, "reason": why, "detail": detail, "symbol": row["symbol"], "date": row["date"], "raw": row["raw"]})
        else:
            parsed.append(row)
    groups = {}
    for r in parsed:
        groups.setdefault((r["symbol"], r["date"]), []).append(r)
    good = []
    for (s, d), g in groups.items():
        same = all(all(x[k] == g[0][k] for k in VALUES) for x in g)
        if len(g) > 1:
            rep["duplicate_keys"].append(f"{s}@{d}")
        bad = g[1:] if same else g
        for x in bad:
            rejects.append({"line": x["line"], "reason": "duplicate_identical" if same else "duplicate_conflict",
                            "detail": f"同代號同日 {len(g)} 列" + ("，內容相同，保留第一列" if same else "，內容不同，全部拒收"),
                            "symbol": s, "date": d, "raw": x["raw"]})
        if same:
            good.append(g[0])
    by = {}
    for s, d in order:
        by.setdefault(s, []).append(d)
    rising = all(v == sorted(v) for v in by.values())
    falling = all(v == sorted(v, reverse=True) for v in by.values())
    rep["date_order"] = "single_date" if len({d for _, d in order}) <= 1 else "ascending" if rising else "descending" if falling else "unsorted"
    rejects.sort(key=lambda x: x["line"])
    rep.update(rejects=rejects, rejected=len(rejects), accepted=len(good),
               suspicious_ohlc=[f"{x['symbol']}@{x['date']}" for x in rejects if x["reason"] == "suspicious_ohlc"])
    if not good:
        raise Fatal("no_valid_rows", "沒有任何可接受的資料列")
    good.sort(key=lambda r: (r["symbol"], r["date"]))
    dates = [r["date"] for r in good]
    closed = closed_days(calendar)
    rep["missing_days_basis"] = ("平日扣除 " + os.path.basename(calendar) + " 的休市日；個股停牌也會列在這裡" if closed is not None
                                 else "只扣週末，未扣國定假日")
    miss = {s: missing_days([r["date"] for r in good if r["symbol"] == s], closed) for s in sorted({r["symbol"] for r in good})}
    rep.update(date_range=[min(dates), max(dates)], symbols=sorted(miss), missing_days={s: v for s, v in miss.items() if v},
               blank_price_rows=sum(r["close"] is None for r in good), zero_volume_rows=sum(r["volume"] == 0 for r in good),
               blank_value_rows=sum(r["value"] is None for r in good), value_volume_close_ratio_median=check_units(good, cols))
    for r in good:
        r["volume_precision"] = cols["volume"]["multiplier"]
        r["value_precision"] = cols["value"]["multiplier"] if "value" in cols else ""
    return good


# ------------------------------------------------------------------ 鏡像、庫
def attach_mirror(rows, mirror_dir, market, rep):
    cache, count, sources, diffs = {}, {"same": 0, "diff": 0, "no_mirror_row": 0}, {}, []
    for r in rows:
        s = r["symbol"]
        if s not in cache:
            p = os.path.join(mirror_dir, s + ".csv")
            cache[s] = {}
            if os.path.isfile(p):
                try:
                    cache[s] = {x["date"]: x for x in read_csv(p)}
                    for x in cache[s].values():
                        for k in VALUES:
                            parse_number(x[k])
                except (ValueError, KeyError, csv.Error) as e:
                    raise Fatal("mirror_unreadable", f"鏡像檔 {s}.csv 無法讀取：{type(e).__name__} {e}")
        m = cache[s].get(r["date"])
        if m is None:
            r["mirror_check"] = "no_mirror_row"
            count["no_mirror_row"] += 1
            continue
        diff = [] if m.get("market") in ("", None, market) else ["market"]
        for k in VALUES:
            v = parse_number(m.get(k, ""))
            r["mirror_" + k] = text(v)
            tol = Decimal(r["volume_precision"]) if k == "volume" else Decimal(r["value_precision"] or 1) if k == "value" else 0
            tol = tol if tol and tol > 1 else 0
            if (v is None) != (r[k] is None) or (v is not None and abs(v - r[k]) > tol):
                diff.append(k)
        r["mirror_source"] = m.get("source") or ""
        sources[r["mirror_source"]] = sources.get(r["mirror_source"], 0) + 1
        diffs += [{"symbol": s, "date": r["date"], "field": k, "official": market if k == "market" else text(r[k]),
                   "mirror": m["market"] if k == "market" else r["mirror_" + k]} for k in diff]
        r["mirror_check"] = "diff:" + ",".join(diff) if diff else "same"
        count["diff" if diff else "same"] += 1
    rep.update(mirror_compare=count, mirror_sources=sources, mirror_differences=diffs)


def read_csv(path):
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def write_atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def csv_data(rows, fields):
    s = io.StringIO()
    w = csv.DictWriter(s, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return s.getvalue().encode("utf-8")


@contextmanager
def locked(root):
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, ".lock"), "w") as f:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX)
        else:
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        yield


def manifest(root):
    p = os.path.join(root, "manifest.jsonl")
    if not os.path.isfile(p):
        return []
    with open(p, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def safe_name(name):
    return re.sub(r"[^\w.\-()一-鿿]", "_", os.path.basename(name))[-120:]


def new_import_id(sha):
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "_" + sha[:8]


def plain_row(r, market):
    """接受列 → 文字值與單位精度，供同批跨檔比對與預覽。"""
    return {"market": market, "symbol": r["symbol"], "date": r["date"], **{k: text(r[k]) for k in VALUES},
            "volume_precision": r["volume_precision"], "value_precision": r["value_precision"]}


def value_diff(a, b):
    """比較同一市場／代號／日期的兩筆值（文字）。回傳 (不同的欄位, 是否只差在仟股／仟元的進位)。"""
    f = [k for k in VALUES if a[k] != b[k]]
    return f, bool(f) and all(k in ("volume", "value") and a[k] and b[k] and abs(Decimal(a[k]) - Decimal(b[k]))
                              < max(int(a[k + "_precision"] or 1), int(b[k + "_precision"] or 1)) for k in f)


def compare_store(rows, root, market, rep):
    """回傳 {檔案路徑: 既有列}，並把衝突寫進 rep。"""
    have = {}
    for r in rows:
        p = os.path.join(root, "prices", f"{market}_{r['symbol']}.csv")
        if p not in have:
            have[p] = {x["date"]: x for x in read_csv(p)}
        old = have[p].get(r["date"])
        if old:
            f, rounding = value_diff({**{k: old["official_" + k] for k in VALUES}, "volume_precision": old["volume_precision"],
                                      "value_precision": old["value_precision"]}, plain_row(r, market))
            if rounding:                       # 只差在仟股／仟元的進位：不是衝突，保留庫內原值
                rep["precision_only_differences"].append(f"{r['symbol']}@{r['date']}")
            elif f:
                rep["overwrite_conflicts"].append({"symbol": r["symbol"], "date": r["date"], "fields": f,
                                                   "stored": {k: old["official_" + k] for k in f}, "incoming": {k: text(r[k]) for k in f}})
    rep["overwrites_existing"] = bool(rep["overwrite_conflicts"])
    return have


def commit(rows, have, root, market, rep, reason):
    changed, superseded = {}, []
    clash = {(x["symbol"], x["date"]) for x in rep["overwrite_conflicts"]}
    for r in rows:
        p = os.path.join(root, "prices", f"{market}_{r['symbol']}.csv")
        old = have[p].get(r["date"])
        if old and (r["symbol"], r["date"]) not in clash:
            rep["unchanged"] += 1
            continue
        if old:
            superseded.append(dict(old, replaced_by_import=rep["import_id"], replaced_at=rep["imported_at"], replace_reason=reason))
            rep["replaced"] += 1
        else:
            rep["added"] += 1
        rec = {k: "" for k in FIELDS}
        rec.update({"official_" + k: text(r[k]) for k in VALUES})
        rec.update({k: r[k] for k in FIELDS if k in r}, market=market, source_label=rep["source_label"], source_file=rep["source_file"],
                   source_sha256=rep["sha256"], import_id=rep["import_id"])
        have[p][r["date"]] = rec
        changed[p] = have[p]
    if superseded:                       # 先留舊值，再換新值
        sp = os.path.join(root, "superseded.csv")
        write_atomic(sp, csv_data(read_csv(sp) + superseded, FIELDS + ["replaced_by_import", "replaced_at", "replace_reason"]))
    for p, d in changed.items():
        write_atomic(p, csv_data([d[k] for k in sorted(d)], FIELDS))


def import_file(path, store, market, source_label, source_page=None, symbol=None, sheet=None, mirror_dir=None, calendar=CALENDAR,
                allow_replace=False, replace_reason="", dry_run=False, today=None, archive_manifest=None, archive_location="", collect=None):
    """collect：給一個 list 就附上每筆接受列（plain_row＋in_store＝庫內是否已有同值），供預覽跨檔比對；不影響寫入。"""
    if market not in HOSTS:
        raise UsageError(f"市場只能是 {list(HOSTS)}")
    if source_label not in CLASS_DIR:
        raise UsageError(f"來源標籤只能是 {list(CLASS_DIR)}")
    if (source_label == ARCHIVED) != bool(archive_manifest):
        raise UsageError(f"{ARCHIVED} 必須附原 manifest，其他標籤不能附")
    if archive_manifest and (source_page or not archive_location.strip()):
        raise UsageError("封存回應的網址取自原 manifest，不另填下載頁；並且必須寫原 manifest 的位置")
    if archive_manifest and not os.path.isfile(archive_manifest):
        raise UsageError(f"找不到 manifest：{archive_manifest}")
    if allow_replace and not replace_reason.strip():
        raise UsageError("--allow-replace 必須同時寫 --replace-reason")
    if not dry_run and (not store or FORBIDDEN_STORE & set(os.path.realpath(store).split(os.sep))):
        raise UsageError("匯入庫不可放在既有研究資料夾（r47／r48_data／r49_data／r50_data）內")
    if mirror_dir and not os.path.isdir(mirror_dir):
        raise UsageError(f"鏡像目錄不存在：{mirror_dir}")
    if not os.path.isfile(path):
        raise UsageError(f"找不到檔案：{path}")
    if os.path.getsize(path) > T.MAX_BYTES:
        raise UsageError("檔案超過 50 MB")
    with open(path, "rb") as f:
        body = f.read()
    sha = sha256_bytes(body)
    official = source_label in OFFICIAL_LABELS
    rep = {"import_id": new_import_id(sha), "status": "", "exit_code": 3, "market": market, "source_label": source_label,
           "is_official": official, "source_page": source_page or "", "source_file": os.path.basename(path), "bytes": len(body),
           "sha256": sha, "source_evidence": EVIDENCE[source_label],
           "imported_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "fatal": [], "data_rows": 0, "accepted": 0,
           "rejected": 0, "added": 0, "unchanged": 0, "replaced": 0, "date_range": [], "symbols": [], "field_mapping": {}, "units": {},
           "date_order": "", "duplicate_keys": [], "missing_days": {}, "missing_days_basis": "", "blank_price_rows": 0,
           "zero_volume_rows": 0, "suspicious_ohlc": [], "overwrites_existing": False, "overwrite_conflicts": [], "precision_only_differences": [], "skipped_notes": [],
           "rejects": [], "original_kept": ""}
    root = os.path.join(store, CLASS_DIR[source_label]) if store else None
    today = today or dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat()

    def work():
        done = [m for m in manifest(root) if m["sha256"] == sha and m["market"] == market and m["accepted"]
                and m["status"].startswith("imported")] if root else []
        if done:
            rep.update(status="already_imported", exit_code=0,
                       already_recorded={k: done[0][k] for k in ("import_id", "imported_at", "source_label")})
            return
        archive = None
        try:
            rows = analyse(body, rep["source_file"], market, source_label, source_page, symbol, sheet, calendar, today, rep)
            if archive_manifest:
                rep["provenance"], archive = archive_evidence(archive_manifest, archive_location.strip(), market, rep)
                rep["source_page"] = rep["provenance"]["source_url"]
            if mirror_dir:
                attach_mirror(rows, mirror_dir, market, rep)
            have = compare_store(rows, root, market, rep) if root else {}
            if rep["overwrite_conflicts"] and not allow_replace:
                raise Fatal("would_overwrite", f"{len(rep['overwrite_conflicts'])} 列與庫內既有官方值不同；整檔不寫入")
        except Fatal as e:
            rep["fatal"].append({"code": e.code, "detail": e.detail})
            rep.update(status="rejected", exit_code=3, accepted=0)
            rows = None
        else:
            code = 2 if rep["rejected"] else 0
            rep.update(status=("valid" if dry_run else "imported") + ("_with_rejects" if code else ""), exit_code=code)
        if rows and collect is not None:
            old = {(x["symbol"], d) for v in have.values() for d, x in v.items()}
            collect.extend(dict(plain_row(r, market), in_store=(r["symbol"], r["date"]) in old) for r in rows)
        if dry_run:
            if rows:
                rep["sample_rows"] = [{"symbol": r["symbol"], "date": r["date"], **{k: text(r[k]) for k in VALUES}} for r in rows[:5]]
            return
        keep = os.path.join("originals" if rows else "rejected_originals", f"{sha[:16]}_{safe_name(path)}")
        if not any(x["code"] == "synthetic_labelled_official" for x in rep["fatal"]):   # 假檔不留在官方區，只記錄嘗試
            write_atomic(os.path.join(root, keep), body)
            rep["original_kept"] = keep
        if rows and archive:
            write_atomic(os.path.join(root, rep["provenance"]["manifest_kept"]), archive)
        if rows:
            commit(rows, have, root, market, rep, replace_reason)
        base = os.path.join(root, "reports", rep["import_id"])
        write_atomic(base + ".json", json.dumps(rep, ensure_ascii=False, indent=1).encode("utf-8"))
        if rep["rejects"]:
            write_atomic(base + "_rejects.csv", csv_data([dict(x, raw=json.dumps(x["raw"], ensure_ascii=False)) for x in rep["rejects"]],
                                                         ["line", "reason", "detail", "symbol", "date", "raw"]))
        keys = ("import_id imported_at status is_official market source_label source_page source_file bytes sha256 original_kept date_range "
                "symbols data_rows accepted rejected added unchanged replaced fatal").split()
        line = {k: rep[k] for k in keys}
        if "provenance" in rep:
            line["provenance"] = rep["provenance"]
        if rep["replaced"]:
            line["replace_reason"] = replace_reason
        with open(os.path.join(root, "manifest.jsonl"), "a", encoding="utf-8") as f:   # 最後才記，前面中斷時可重跑
            f.write(json.dumps(line, ensure_ascii=False) + "\n")

    if dry_run:
        work()
    else:
        with locked(root):
            work()
    return rep


def load_official(store):
    """只回傳官方區的列；混入非官方標籤就丟錯。測試區永遠不讀。"""
    d, out = os.path.join(store, CLASS_DIR[OFFICIAL], "prices"), []
    for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if n.endswith(".csv"):
            for r in read_csv(os.path.join(d, n)):
                if r["source_label"] not in OFFICIAL_LABELS:
                    raise ValueError(f"{n} 混入非官方列：{r['source_label']}")
                out.append(r)
    return out


# ------------------------------------------------------------------ CLI
ZH = {"imported": "已匯入", "imported_with_rejects": "已匯入，部分列拒收", "rejected": "整檔拒收", "already_imported": "同一檔已匯入過，未重寫",
      "valid": "驗證通過（未寫入）", "valid_with_rejects": "可匯入，但部分列會拒收（未寫入）"}


def summary(r):
    u = "、".join(f"{v['header']}（{v['unit']}×{v['multiplier']}）" for v in r["units"].values())
    L = [f"結果：{ZH[r['status']]}（結束碼 {r['exit_code']}）",
         f"來源：{r['market']}／{LABEL_ZH[r['source_label']]}／{r['source_file']}",
         f"SHA256：{r['sha256']}"]
    if r["status"] == "already_imported":
        old = r["already_recorded"]
        return "\n".join(L + [f"既有紀錄 {old['import_id']} 的來源標籤是 {old['source_label']}，未改寫"])
    if "provenance" in r:
        v = r["provenance"]
        L += [f"取得方式：{v['fetch_method']}", f"來源網址：{v['source_url']}（HTTP {v['http_status']}）", f"抓取時間：{v['fetched_at']}（{v['fetched_at_scope']}）",
              f"原 manifest：{v['manifest_location']}，SHA256 {v['manifest_sha256']}"]
    L += [f"整檔問題：{x['code']}：{x['detail']}" for x in r["fatal"]]
    L += [f"日期：{'～'.join(r['date_range']) or '—'}；排序 {r['date_order'] or '—'}",
          f"代號：{len(r['symbols'])} 檔 {','.join(r['symbols'][:10])}",
          "欄位：" + ("、".join(f"{k}←{v['header']}" for k, v in r["field_mapping"].items()) or "—"),
          f"單位：{u or '—'}",
          f"資料列 {r['data_rows']}：接受 {r['accepted']}、拒收 {r['rejected']}（新增 {r['added']}、不變 {r['unchanged']}、更正 {r['replaced']}）",
          f"重複鍵 {len(r['duplicate_keys'])}、缺日 {sum(map(len, r['missing_days'].values()))}、價格空白 {r['blank_price_rows']}、"
          f"零量 {r['zero_volume_rows']}、可疑開高低收 {len(r['suspicious_ohlc'])}",
          f"會覆蓋既有資料：{'是，' + str(len(r['overwrite_conflicts'])) + ' 列' if r['overwrites_existing'] else '否'}"]
    if "mirror_compare" in r:
        m = r["mirror_compare"]
        L.append(f"對鏡像：相同 {m['same']}、不同 {m['diff']}、鏡像無此列 {m['no_mirror_row']}")
    L += [f"  拒收第 {x['line']} 列 {x['reason']}：{x['detail']}" for x in r["rejects"][:20]]
    return "\n".join(L)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):       # 主控台編碼印不出的字改成 ?，不中斷匯入
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description="證交所／櫃買官方檔匯入器（不連網）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("validate", "import"):
        p = sub.add_parser(c)
        p.add_argument("file")
        p.add_argument("--market", required=True)
        p.add_argument("--label", required=True, help="、".join(CLASS_DIR))
        p.add_argument("--store", required=c == "import")
        for k in ("--source-page", "--symbol", "--sheet", "--mirror-dir", "--archive-manifest"):
            p.add_argument(k)
        p.add_argument("--archive-location", default="", help="原 manifest 原本放在哪裡，例如 套件.zip!/raw/manifest.json")
        p.add_argument("--calendar", default=CALENDAR)
        p.add_argument("--allow-replace", action="store_true")
        p.add_argument("--replace-reason", default="")
        p.add_argument("--json", action="store_true", help="輸出完整 JSON 報告")
    sub.add_parser("list").add_argument("--store", required=True)
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 4 if e.code else 0
    if a.cmd == "list":
        for c in CLASS_DIR.values():
            for m in manifest(os.path.join(a.store, c)):
                print(f"[{c}] {m['imported_at']} {ZH[m['status']]} {m['market']} {m['source_file']} 接受 {m['accepted']} 拒收 {m['rejected']} {m['sha256'][:12]}")
        return 0
    try:
        r = import_file(a.file, a.store, a.market, a.label, a.source_page, a.symbol, a.sheet, a.mirror_dir, a.calendar,
                        a.allow_replace, a.replace_reason, dry_run=a.cmd == "validate",
                        archive_manifest=a.archive_manifest, archive_location=a.archive_location)
    except UsageError as e:
        print(f"用法錯誤：{e}", file=sys.stderr)
        return 4
    print(json.dumps(r, ensure_ascii=False, indent=1) if a.json else summary(r))
    return r["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
