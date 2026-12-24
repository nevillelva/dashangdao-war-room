"""【R72】上櫃每日收盤接入：櫃買 OpenAPI → official_open_data（dataset=close_otc），與上市快照分開存放（市場分流）。

依據：櫃買網站使用條款第 5 條禁止自動化下載，但「經櫃買同意之方式」除外；OpenAPI 是站方公開提供的介接方式，資料並列入
政府資料開放平臺（data.gov.tw/dataset/11370「上櫃股票行情」，政府資料開放授權條款第 1 版，需標示來源櫃買中心）。
被拒絕（非 200／安全頁）即停，不重試、不改走其他路徑。端點只有「最新資料日」，錯過的日子本模組補不了。

不寫 twse_market_snapshot：母體、主力偵測等讀該表全部代號，混入上櫃會改變策略輸入。
只插入缺的 (資料日, 代號)，既有列一律不覆蓋。驗證不過整批退回。純函式＋薄薄的 I/O，可離線測試。
"""
import datetime as dt
import hashlib
import json
import re

from tw_calendar import roc_to_iso

URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes"
DATASET = "close_otc"
TABLE = "official_open_data"
MIN_ROWS = 700          # 2026-12-23 樣本：4 碼普通股 900 檔、有成交 861 檔
MAX_AGE_DAYS = 5
MAX_BAD = 0.02
MAX_OVERLAP = 0.02      # 與上市快照同日代號重疊上限
MAX_MOVE = 0.105
MAX_PREV_MOVE = 0.12
MIN_MOVE_OK = 0.97
_CODE = re.compile(r"^[1-9]\d{3}$")


def _num(v):
    try:
        x = float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def parse(rows):
    """回傳 (data_date, {代號: 價量}, info)。整批層級的問題放 info['reason']。"""
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        return "", {}, {"reason": "bad_format"}
    common = [(str(r.get("SecuritiesCompanyCode") or "").strip(), r) for r in rows]
    common = [(c, r) for c, r in common if _CODE.match(c)]
    if not common:
        return "", {}, {"reason": "too_few_rows", "n": 0}
    dates = {roc_to_iso(r.get("Date")) for _, r in common}
    if len(dates) != 1 or "" in dates:
        return "", {}, {"reason": "mixed_dates"}
    if len({c for c, _ in common}) != len(common):
        return "", {}, {"reason": "duplicate_code"}
    out, no_trade, bad, moves, moves_ok = {}, 0, 0, 0, 0
    for code, r in common:
        close, o, hi, lo = (_num(r.get(k)) for k in ("Close", "Open", "High", "Low"))
        vol, val = _num(r.get("TradingShares")), _num(r.get("TransactionAmount"))
        if close is None or vol == 0:
            no_trade += 1
            continue
        ok = None not in (o, hi, lo, vol, val) and 0 < lo <= min(o, close) and max(o, close) <= hi and vol > 0 and val > 0
        # 均價（金額÷股數）應落在當日高低價內；不足一張的零星成交不檢查
        if ok and vol >= 1000:
            ok = lo * 0.98 <= val / vol <= hi * 1.02
        if not ok:
            bad += 1
            continue
        chg = _num(r.get("Change"))
        if chg is not None and close - chg > 0:
            moves += 1
            moves_ok += abs(chg / (close - chg)) <= MAX_MOVE
        out[code] = {"close": close, "open": o, "high": hi, "low": lo, "volume": int(vol), "value": int(val),
                     "name": str(r.get("CompanyName") or "").strip()}
    info = {"no_trade": no_trade, "bad_rows": bad, "n": len(out)}
    if bad > (len(out) + bad) * MAX_BAD:
        info["reason"] = "too_many_bad_rows"
    elif len(out) < MIN_ROWS:
        info["reason"] = "too_few_rows"
    elif moves and moves_ok / moves < MIN_MOVE_OK:
        info["reason"] = "move_check_failed"
    return dates.pop(), out, info


def _all(make_query, page=1000):
    out, off = [], 0
    while True:
        rows = make_query().range(off, off + page - 1).execute().data or []
        out += rows
        if len(rows) < page:
            return out
        off += page


def sync(sb, fetch_rows, today_iso, is_trading_day, dry=False):
    """回傳 dict(status, date, written, reason…)；status：filled／already_ok／dry／rejected／no_data。例外由呼叫端接。"""
    rows = fetch_rows()
    if rows == []:
        return {"status": "no_data"}
    d, out, info = parse(rows)
    reason = info.pop("reason", None)

    def rej(why, **kw):
        return {"status": "rejected", "date": d, "reason": why, **info, **kw}

    if reason:
        return rej(reason)
    if d > today_iso or not is_trading_day(d):
        return rej("bad_date")
    if (dt.date.fromisoformat(today_iso) - dt.date.fromisoformat(d)).days > MAX_AGE_DAYS:
        return rej("stale")
    listed = {str(r.get("symbol")) for r in _all(lambda: sb.table("twse_market_snapshot").select("symbol")
                                                 .eq("trade_date", d).order("symbol"))}
    overlap = set(out) & listed
    if len(overlap) > len(out) * MAX_OVERLAP:
        return rej("market_overlap", overlap=len(overlap))
    for s in overlap:
        del out[s]
    prev = (sb.table(TABLE).select("data_date").eq("dataset", DATASET).lt("data_date", d)
            .order("data_date", desc=True).limit(1).execute().data) or []
    if prev:
        before = {r["symbol"]: (r.get("payload") or {}).get("close") for r in _all(
            lambda: sb.table(TABLE).select("symbol,payload").eq("dataset", DATASET)
            .eq("data_date", prev[0]["data_date"]).order("symbol"))}
        both = [(v["close"], before[s]) for s, v in out.items() if before.get(s)]
        if both and sum(abs(c / p - 1) <= MAX_PREV_MOVE for c, p in both) / len(both) < MIN_MOVE_OK:
            return rej("prev_check_failed")
    have = {r["symbol"] for r in _all(lambda: sb.table(TABLE).select("symbol").eq("dataset", DATASET)
                                      .eq("data_date", d).order("symbol"))}
    base = {"date": d, "overlap": len(overlap), **info}
    todo = sorted(set(out) - have)
    if not todo:
        return {"status": "already_ok", "written": 0, **base}
    if dry:
        return {"status": "dry", "would_write": len(todo), **base}
    sha = hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    recs = [{"dataset": DATASET, "data_date": d, "symbol": s, "source_url": URL,
             "payload": {**out[s], "retrieved_at": at, "batch_sha256": sha}} for s in todo]
    for i in range(0, len(recs), 500):
        sb.table(TABLE).upsert(recs[i:i + 500], on_conflict="dataset,data_date,symbol", ignore_duplicates=True).execute()
    return {"status": "filled", "written": len(recs), **base}
