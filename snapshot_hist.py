"""【R74】歷史日收盤抓取：FinMind TaiwanStockPrice（逐檔）→ 私有暫存 bt_dataset，不寫任何正式表。

用途：補官方 OpenAPI 已換日的缺口（如 2026-12-02）。FinMind 免費方案限非商業使用、不得再散布原始資料、
需標示來源「FinMind」（https://finmind.github.io/Pricing/）；免費註冊會員 600 次／小時。
控制列（bt_dataset set_name=r74_hist_control part=0）由主代理以 SQL 寫入：{date, prev_date, listed[], otc[], suffix?, recheck?}。
暫存：set_name=r74_hist_<date>、part=代號、meta=該檔該日驗證結果；只插入缺的，可分批續跑。
暫存 → 正式表另用驗證 SQL，本模組不做。公開日誌只有數量。
"""
import datetime as dt
import math
import time

CONTROL_SET = "r74_hist_control"
SET_PREFIX = "r74_hist_"
TABLE = "bt_dataset"
SOURCE = "FinMind TaiwanStockPrice"
URL = "https://api.finmindtrade.com/api/v4/data"
MAX_MOVE = 0.105
MAX_REQUESTS = 450      # 單次上限：600/小時額度留餘裕
INTERVAL = 1.0
RETRIES = 2
BATCH = 25


def _all(make_query, page=1000):
    out, off = [], 0
    while True:
        rows = make_query().range(off, off + page - 1).execute().data or []
        out += rows
        if len(rows) < page:
            return out
        off += page


def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def judge(rows, sym, date, prev_date):
    """回傳 (state, fields)。state：ok／flag_move／no_trade／bad／missing。"""
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        return "bad", {}
    if any(str(r.get("stock_id")) != sym or not prev_date <= str(r.get("date")) <= date for r in rows):
        return "bad", {}
    day = [r for r in rows if r.get("date") == date]
    if not day:
        return "missing", {}
    if len(day) > 1:
        return "bad", {}
    r = day[0]
    o, h, lo, c, vol, val = (_num(r.get(k)) for k in ("open", "max", "min", "close", "Trading_Volume", "Trading_money"))
    if vol == 0 or c == 0:
        return "no_trade", {}
    if None in (o, h, lo, c, vol, val) or not (0 < lo <= min(o, c) and max(o, c) <= h and vol > 0 and val > 0):
        return "bad", {}
    if vol >= 1000 and not lo * 0.98 <= val / vol <= h * 1.02:
        return "bad", {}
    # 【R75】前收＝區間內 date 之前最近一個有成交的收盤（區間只有前一交易日時，行為與原本相同）
    prev = sorted((x["date"], _num(x.get("close"))) for x in rows
                  if x["date"] < date and (_num(x.get("close")) or 0) > 0)
    prev_close_date, prev_close = prev[-1] if prev else (None, None)
    prev_bar = next((x for x in rows if x["date"] == prev_close_date), {})
    fields = {"open": o, "high": h, "low": lo, "close": c, "volume": int(vol), "value": int(val),
              "prev_close": prev_close, "prev_close_date": prev_close_date,
              "prev_volume": _num(prev_bar.get("Trading_Volume")), "prev_value": _num(prev_bar.get("Trading_money"))}
    state = "flag_move" if prev_close and abs(c / prev_close - 1) > MAX_MOVE else "ok"
    return state, fields


def run(sb, http_get, dry=True, max_requests=MAX_REQUESTS, interval=INTERVAL, sample=3, sleep=time.sleep):
    """http_get(symbol, start, end) -> (status_code, data_list)。回傳只含數量與狀態的摘要。
    乾跑（預設）：只抽 sample 檔驗證來源，不寫入。非 200 立即停止、不重試；傳輸錯誤最多重試 RETRIES 次。"""
    ctl = sb.table(TABLE).select("meta").eq("set_name", CONTROL_SET).eq("part", 0).execute().data or []
    meta = (ctl[0].get("meta") if ctl else None) or {}
    date, prev_date = meta.get("date"), meta.get("prev_date")
    if not (date and prev_date and prev_date < date):
        return {"status": "no_control"}
    set_name = SET_PREFIX + date + str(meta.get("suffix") or "")   # 回看重查另存，不覆蓋原暫存
    done = {r["part"] for r in _all(lambda: sb.table(TABLE).select("part").eq("set_name", set_name).order("part"))}
    have_listed = {str(r["symbol"]) for r in _all(lambda: sb.table("twse_market_snapshot").select("symbol,close_price")
                                                  .eq("trade_date", date).order("symbol")) if r.get("close_price")}
    have_otc = {str(r["symbol"]) for r in _all(lambda: sb.table("official_open_data").select("symbol")
                                               .eq("dataset", "close_otc").eq("data_date", date).order("symbol"))}
    if meta.get("recheck"):      # 【R75】對帳重抓：已有資料者也抓（仍只寫私有暫存）
        have_listed, have_otc = set(), set()
    todo = [(s, m) for m, have in (("listed", have_listed), ("otc", have_otc))
            for s in map(str, meta.get(m) or []) if s.isdigit() and s not in have and int(s) not in done]
    res = {"status": "dry" if dry else "complete", "date": date, "targets": len(todo), "requests": 0, "valid": 0,
           "written": 0, "no_trade": 0, "bad": 0, "flagged": 0, "missing": 0}
    limit = min(sample, max_requests) if dry else max_requests
    buf = []

    def flush():
        if buf and not dry:
            sb.table(TABLE).upsert(list(buf), on_conflict="set_name,part", ignore_duplicates=True).execute()
            res["written"] += len(buf)
        buf.clear()

    stop = None
    for sym, market in todo[:limit]:
        for attempt in range(RETRIES + 1):
            if res["requests"]:
                sleep(interval)
            res["requests"] += 1
            try:
                code, rows = http_get(sym, prev_date, date)
            except Exception:  # noqa: BLE001  傳輸層
                code, rows = None, None
            if code is not None and code < 500:
                break
            if attempt < RETRIES:
                sleep(interval * 5 * (attempt + 1))
        if code != 200:
            stop = "stopped_transport" if code is None else f"stopped_http_{code}"
            break
        state, fields = judge(rows, sym, date, prev_date)
        if state in ("bad", "missing"):
            res[state] += 1
            continue
        if state == "no_trade":
            res["no_trade"] += 1
        else:
            res["valid"] += 1
            res["flagged"] += state == "flag_move"
        buf.append({"set_name": set_name, "part": int(sym), "payload": "",
                    "meta": {"symbol": sym, "market": market, "date": date, "state": state, "source": SOURCE,
                             "retrieved_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), **fields}})
        if len(buf) >= BATCH:
            flush()
    flush()
    if stop:
        res["status"] = stop
    elif not dry:
        res["remaining"] = max(len(todo) - limit, 0)
        if res["remaining"]:
            res["status"] = "partial"
    return res
