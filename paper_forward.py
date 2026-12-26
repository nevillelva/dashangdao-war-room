# -*- coding: utf-8 -*-
"""三套模擬帳的前瞻紀錄（只寫私有報告；不下單、不寫交易表或設定表）。

帳務推進沿用 paper_accounts 純函式，這裡只管「什麼可以算前瞻」：
  · 起算日＝實際啟用日：啟用當下不可回填；超過 MAX_LAG_DAYS 天才補跑的交易日一律拒絕（歷史重播不充當前瞻）。
  · 每個交易日一列（paper_daily:日期）。同日重跑一律從「前一列」的帳本重算並覆寫，不在自己身上累加。
  · 不得跳過交易日；後面的日子已推進時，不得改寫前面日子的輸入。
  · 候選、閘門原因、拒絕原因與當日輸入全部封存；帳本隨列帶著走（累積成交都在最新一列）。
  · 口徑以版本字串＋參數摘要鎖定；近高版滿 EVAL_MIN 筆新平倉前只列筆數，不列績效。
訊號與行情由呼叫端提供（day_input，格式同 paper_accounts.day_input），本模組不抓資料。
"""
import gzip
import hashlib
import json
import re
from datetime import date, timedelta

import paper_accounts as A
import tw_calendar

VERSION = "paper3-v1"
SIGNAL_SOURCE = "r59-four-rules/stable-gate"      # 產生 day_input 訊號的口徑；換訊號器就要換版本
LOCK = "ad468be64a1297b7"
EVAL_MIN = {"near120": 100}
MAX_LAG_DAYS = 4                                  # 容許週末加兩天假日後補跑
TABLE, PREFIX = "ui_selftest_reports", "paper_daily:"
ADVANCED = "已推進"
MIN_COVERAGE = .7                                 # 與 paper_accounts.advance 的 min_coverage 相同


def lock_digest():
    return A._digest([A.SCHEMA, A.CONFIGS, A.COST, A.CAPITAL, A.NOTIONAL, A.SLOTS, A.MAX_NEW, A.COOLDOWN, A.SECTOR_CAP, A.OLD_TOP, EVAL_MIN])


def next_trading_day(day, closed=(), inclusive=False):
    d = date.fromisoformat(day) + timedelta(days=0 if inclusive else 1)
    while True:
        if d.year not in tw_calendar.CLOSED_YEARS:
            raise A.ReplayNeeded(f"休市日曆只到 {max(tw_calendar.CLOSED_YEARS)} 年，{d.year} 年需先補官方開休市日期表")
        if d.weekday() <= 4 and d.isoformat() not in closed:
            return d.isoformat()
        d += timedelta(days=1)


def _rows(sb, make):
    return make(sb.table(TABLE).select("summary,report").like("summary", PREFIX + "%")).execute().data or []


def _load(sb, day):
    """(前一列的前瞻段, 本日既有前瞻段, 之後是否已有推進過的列)。"""
    key = PREFIX + day

    def first(rows):
        return next((r["report"]["前瞻"] for r in rows if (r.get("report") or {}).get("前瞻", {}).get("帳")), None)
    prior, off, size = None, 0, 5
    while prior is None:                 # 連續多日「拒絕推進」的列沒有帳本：一直往前找到為止，不可當成從沒啟用過
        rows = _rows(sb, lambda q: q.lt("summary", key).order("summary", desc=True).range(off, off + size - 1))
        prior, off = first(rows), off + len(rows)
        if len(rows) < size:
            break
    same = next((f for f in ((r.get("report") or {}).get("前瞻") or {} for r in _rows(sb, lambda q: q.eq("summary", key)))
                 if f.get("帳") or f.get("狀態") == ADVANCED), None)      # 已瘦身的舊列沒有「帳」，但仍算已推進
    later = any((r.get("report") or {}).get("前瞻", {}).get("狀態") == ADVANCED
                for r in _rows(sb, lambda q: q.gt("summary", key).order("summary").limit(60)))
    return prior, same, later


def evaluate(key, book):
    s = A.summary(book)
    need = EVAL_MIN.get(key, 0)
    if s["已平倉"] < need:
        return {**{k: s[k] for k in ("帳別", "開帳日", "最後日", "進場", "已平倉", "未平倉")}, "評估": f"未達{need}筆新平倉，不評估（{s['已平倉']}/{need}）"}
    return {**s, "評估": "可評估"}


def _compact(book):
    keep = ("date", "digest", "status", "entries", "exits", "equity", "drawdown", "equity_status", "alerts")
    return {**book, "days": [{k: d[k] for k in keep if k in d} for d in book["days"]]}


def _first_advanced(sec):
    if sec.get("首個成功推進日"):
        return sec["首個成功推進日"]
    return next((x["date"] for x in ((sec.get("帳") or {}).get("base") or {}).get("days", []) if x.get("status") == ADVANCED), None)


def data_warnings(books, day):
    """持倉凍結與連續缺價：[{帳別, 代號, 狀態, 最後有價日}]。缺價期間不判出場、不估值，必須讓人看見。"""
    out = []
    for b in books.values():
        if b["state"]["last"] != day:
            continue
        for h in b["state"]["holds"]:
            last = (h.get("last") or [None])[0]
            why = f"凍結：{h['frozen']}" if h.get("frozen") else None if last == day else "缺當日行情，未判出場、未估值"
            if why:
                out.append({"帳別": b["config"]["name"], "代號": h["symbol"], "狀態": why, "最後有價日": last})
    return out


def section(sb, day, day_input=None, activation=None, today=None, closed=()):
    """組出 day 的前瞻段（只讀 sb）。today 為實際執行日。"""
    date.fromisoformat(day)
    today = today or day
    prior, same, later = _load(sb, day)
    start = next((x["起算日"] for x in (prior, same) if x), None)
    if activation and start and activation != start:
        if later or any(x and _first_advanced(x) for x in (prior, same)):
            raise A.ReplayNeeded(f"啟用日已鎖定為 {start}，不得改成 {activation}")
        prior, start = None, None                                      # 先前登記的啟用日從未成功推進：以實際成功日重新起算
        same = None
    start = start or activation
    head = {"版本": VERSION, "口徑鎖": LOCK, "訊號來源": SIGNAL_SOURCE, "起算日": start}
    if start is None:
        return {**head, "狀態": "尚未啟用"}
    for x in (prior, same):
        if x and (x.get("版本"), x.get("口徑鎖"), x.get("訊號來源")) != (VERSION, LOCK, SIGNAL_SOURCE):
            raise A.ReplayNeeded("既有帳本的版本或口徑不同，需另開新帳")
    if lock_digest() != LOCK:
        raise A.ReplayNeeded("程式參數與鎖定口徑不符，需改版本字串後另開新帳")
    if day < start:
        return {**head, "狀態": "早於啟用日，不列前瞻"}
    lag = (date.fromisoformat(today) - date.fromisoformat(day)).days
    dig = None if day_input is None else A._digest(day_input)
    if same and same.get("狀態") == ADVANCED:
        if dig is None:
            return same                                            # 沒帶輸入的重跑不抹掉已推進結果
        if later and dig != same.get("輸入摘要"):
            raise A.ReplayNeeded(f"{day} 之後的日子已推進，不得改寫本日輸入")
        if dig == same.get("輸入摘要"):
            return same
        if not day_input.get("bars") or len(day_input["bars"]) < MIN_COVERAGE * len(day_input.get("expected") or []):
            raise A.ReplayNeeded(f"{day} 已推進，新的輸入資料未到齊，不得蓋掉既有結果")
    elif later:
        raise A.ReplayNeeded(f"{day} 之後的日子已推進，不得回頭補入")
    if not 0 <= lag <= MAX_LAG_DAYS:
        raise A.ReplayNeeded(f"{day} 與執行日 {today} 相差 {lag} 天，屬歷史重播，不列前瞻")
    if prior:
        books = prior["帳"]
    else:
        if not same and (date.fromisoformat(today) - date.fromisoformat(start)).days > MAX_LAG_DAYS:
            raise A.ReplayNeeded(f"找不到既有帳本且啟用日 {start} 已久，需由私有封存還原，不重新回填")
        books = A.new_books(start)
    if day_input is None:
        return {**head, "狀態": "缺當日訊號／行情輸入，未推進", "帳": books, "彙總": {k: evaluate(k, b) for k, b in books.items()}}
    if day_input.get("date") != day:
        raise ValueError("當日輸入日期與檢討日不符")
    last = books["base"]["state"]["last"]
    expect = next_trading_day(last, closed) if last else next_trading_day(start, closed, inclusive=True)
    if day != expect:
        raise A.ReplayNeeded(f"應先推進 {expect}，不得跳過交易日")
    books = A.advance_all(books, day_input)
    today_rec = {k: b["days"][-1] for k, b in books.items()}
    books = {k: _compact(b) for k, b in books.items()}
    head["首個成功推進日"] = next((x["date"] for x in books["base"]["days"] if x["status"] == ADVANCED), None)
    return {**head, "狀態": today_rec["base"]["status"], "資料警示": data_warnings(books, day), "輸入摘要": dig, "輸入": day_input, "當日": today_rec, "帳": books,
            "彙總": {k: evaluate(k, b) for k, b in books.items()}}


def archive_path(report):
    raw = json.dumps(report, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    return f"paper_daily/{report['日期']}/{hashlib.sha256(raw).hexdigest()}.json.gz"


def archive(store, report):
    """把一份每日報告壓縮寫入私有 Storage 並回讀校驗（45 天清理之外的長期保存）。"""
    raw = json.dumps(report, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    data = gzip.compress(raw, mtime=0)
    path = archive_path(report)                                  # 內容定址：重跑不覆蓋舊版
    store.ensure_bucket()
    store.put(path, data)
    back = store.get(path)
    if back != data:
        raise RuntimeError("封存回讀校驗失敗")
    return {"path": path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _validate_restored_report(report, day):
    """Validate report identity and the current account format before returning it."""
    if not isinstance(report, dict) or report.get("日期") != day:
        raise RuntimeError("封存報告日期與路徑不符")
    date.fromisoformat(day)
    if report.get("預覽") or report.get("版本", 3) != 3:
        raise RuntimeError("封存報告為預覽或不支援的版本")
    sec = report.get("前瞻")
    if sec is None:
        return
    if not isinstance(sec, dict):
        raise RuntimeError("封存前瞻格式無效")
    if "帳" not in sec:
        return  # 未啟用／拒絕推進的每日報告可以沒有帳本。
    if (sec.get("版本"), sec.get("口徑鎖"), sec.get("訊號來源")) != (VERSION, LOCK, SIGNAL_SOURCE):
        raise RuntimeError("封存帳本版本或口徑不同")
    start = sec.get("起算日")
    if not isinstance(start, str):
        raise RuntimeError("封存帳本缺啟用日")
    date.fromisoformat(start)
    books = sec["帳"]
    if start > day or not isinstance(books, dict) or set(books) != set(A.CONFIGS):
        raise RuntimeError("封存帳別或啟用日無效")
    for key, book in books.items():
        if not isinstance(book, dict):
            raise RuntimeError("封存帳本格式無效")
        if (book.get("schema") != A.SCHEMA or book.get("key") != key
                or book.get("start") != start or book.get("config") != A.CONFIGS[key]
                or book.get("config_digest") != A._digest(A.CONFIGS[key])
                or not isinstance(book.get("days"), list)
                or not isinstance(book.get("state"), dict)):
            raise RuntimeError("封存帳本結構或參數不符")
        last = book["state"].get("last")
        if last is not None:
            date.fromisoformat(last)
            if not start <= last <= day:
                raise RuntimeError("封存帳本日期超出報告範圍")


def restore(store, path):
    """Read and validate an archive; callers must separately protect newer DB state."""
    match = re.fullmatch(r"paper_daily/(\d{4}-\d{2}-\d{2})/([0-9a-f]{64})\.json\.gz", path)
    if not match:
        raise RuntimeError("封存路徑無效")
    day, digest = match.groups()
    date.fromisoformat(day)
    data = store.get(path)
    if data is None:
        raise RuntimeError("封存物件不存在")
    raw = gzip.decompress(data)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise RuntimeError("封存雜湊不符")
    def reject_constant(value):
        raise ValueError("封存 JSON 含非有限數值")
    report = json.loads(raw, parse_constant=reject_constant)
    json.dumps(report, allow_nan=False)  # 也拒絕指數溢位解析出的 infinity。
    _validate_restored_report(report, day)
    return report
