"""【R75】三大法人缺漏抓取：FinMind TaiwanStockInstitutionalInvestorsBuySell（逐檔）→ 私有暫存 bt_dataset，不寫任何正式表。

用途：補 inst_holding 上市缺漏日（上市列原本靠人工上傳證交所 T86 CSV；該網址禁止自動化，故不由程式抓證交所）。
FinMind 免費方案限非商業使用、不得再散布原始資料、需標示來源「FinMind」（https://finmind.github.io/Pricing/）；
免費註冊會員 600 次／小時。一檔一次請求可涵蓋整段日期。
控制列（bt_dataset set_name=r75_inst_control part=0）由主代理以 SQL 寫入：{start, end, dates[], symbols[]}。
  start～end：查詢區間（含已有資料的日期，用來和既有 T86 列交叉驗證）；dates：要補的缺漏日。
暫存：set_name=r75_inst_<end>、part=代號；meta={state, rows:{日:[外資,投信,自營]（張，只含 dates）},
  fix:{日:[...]}（既有列與來源不同者，只供人工審查）, overlap, mismatch, dealer_mismatch, incomplete}。
  state：ok（外資/投信與既有列全部相符）／mismatch／unverified（可比對列不足）／no_data。只有 ok 可升正式。
升正式由主代理用 SQL 執行（只補缺、不覆蓋）。公開日誌只有數量。
"""
import datetime as dt
import time

import inst_history_backfill as IH
import snapshot_hist as SH

CONTROL_SET = "r75_inst_control"
SET_PREFIX = "r75_inst_"
TABLE = "bt_dataset"
SOURCE = "FinMind TaiwanStockInstitutionalInvestorsBuySell"
DATASET = "TaiwanStockInstitutionalInvestorsBuySell"
MIN_OVERLAP = 3
DB_RETRIES = 3          # 資料庫暫時性錯誤（如 500）重試次數
DB_WAIT = 3.0


def _retry(fn, sleep):
    """讀取與「只插缺列」的寫入都可安全重試；超過次數把例外丟給呼叫端。"""
    for attempt in range(DB_RETRIES + 1):
        try:
            return fn()
        except Exception:  # noqa: BLE001
            if attempt == DB_RETRIES:
                raise
            sleep(DB_WAIT * (attempt + 1))


def _complete_dates(raw):
    """外資、投信、自營（Dealer 或 自行＋避險）齊全的日期；缺任一類的日期整天不採用（不代 0）。"""
    names = {}
    for r in raw:
        names.setdefault(str(r.get("date"))[:10], set()).add(str(r.get("name")))
    return {d for d, n in names.items()
            if {"Foreign_Investor", "Investment_Trust"} <= n
            and ("Dealer" in n or {"Dealer_self", "Dealer_Hedging"} <= n)}


def judge(raw, sym, start, end, targets, existing):
    """回傳 meta 欄位 dict；None＝來源列驗證不過（不暫存、下次重抓）。existing：{日: (f,t,d)}。"""
    if not isinstance(raw, list) or not all(isinstance(r, dict) for r in raw):
        return None
    base = {"rows": {}, "fix": {}, "overlap": 0, "mismatch": 0, "dealer_mismatch": 0, "incomplete": 0}
    if not raw:
        return {**base, "state": "no_data"}
    if any(str(r.get("stock_id")) != sym or not start <= str(r.get("date"))[:10] <= end for r in raw):
        return None
    parsed, problems = IH.parse_rows(sym, raw, start=start, today=dt.date.fromisoformat(end))
    if problems:
        return None
    full = _complete_dates(raw)
    for p in parsed:
        d, v = p["date"], [p["foreign_buy"], p["trust_buy"], p["dealer_buy"]]
        if d not in full:
            base["incomplete"] += d in targets
            continue
        old = existing.get(d)
        if old is None:
            if d in targets:
                base["rows"][d] = v
            continue
        base["overlap"] += 1
        bad_ft = abs(old[0] - v[0]) > IH.TOL_LOTS or abs(old[1] - v[1]) > IH.TOL_LOTS
        bad_d = abs(old[2] - v[2]) > IH.TOL_LOTS
        base["mismatch"] += bad_ft
        base["dealer_mismatch"] += bad_d
        if bad_ft or bad_d:
            base["fix"][d] = v
    base["state"] = ("mismatch" if base["mismatch"] else
                     "unverified" if base["overlap"] < MIN_OVERLAP else "ok")
    return base


def _existing(sb, sym, start, end):
    rows = (sb.table("inst_holding").select("date,foreign_buy,trust_buy,dealer_buy").eq("symbol", sym)
            .gte("date", start).lte("date", end).range(0, 999).execute().data) or []
    keys = ("foreign_buy", "trust_buy", "dealer_buy")
    return {str(r["date"])[:10]: tuple(int(r[k]) for k in keys)      # 有空值的既有列不能當 0 比對，視為沒有這筆
            for r in rows if all(r.get(k) is not None for k in keys)}


def run(sb, http_get, dry=True, max_requests=SH.MAX_REQUESTS, interval=SH.INTERVAL, sample=3, sleep=time.sleep):
    """http_get(symbol, start, end) -> (status_code, data_list)。回傳只含狀態與數量。
    乾跑（預設）：只抽 sample 檔驗證來源與交叉比對，不寫入。非 200 立即停止、不重試；傳輸錯誤最多重試 SH.RETRIES 次。"""
    ctl = _retry(lambda: sb.table(TABLE).select("meta").eq("set_name", CONTROL_SET).eq("part", 0).execute(), sleep).data or []
    meta = (ctl[0].get("meta") if ctl else None) or {}
    start, end, targets = meta.get("start"), meta.get("end"), set(meta.get("dates") or [])
    if not (start and end and targets and all(start <= d <= end for d in targets)):
        return {"status": "no_control"}
    set_name = SET_PREFIX + end

    def parts():
        return {r["part"] for r in _retry(
            lambda: SH._all(lambda: sb.table(TABLE).select("part").eq("set_name", set_name).order("part")), sleep)}

    done = parts()
    todo = [s for s in map(str, meta.get("symbols") or []) if s.isdigit() and int(s) not in done]
    res = {"status": "dry" if dry else "complete", "targets": len(todo), "requests": 0, "staged": 0,
           "attempted": 0, "written": 0, "already": 0, "read_back": 0,   # 【R76】要求寫入／新插入／原已存在／寫後回讀
           "new_rows": 0, "overlap": 0, "mismatch": 0, "dealer_mismatch": 0, "incomplete": 0, "bad": 0,
           "flagged": 0, "missing": 0}
    limit = min(sample, max_requests) if dry else max_requests
    buf = []

    def flush():
        if buf and not dry:
            rows_, want = list(buf), {r["part"] for r in buf}
            before = parts() & want
            _retry(lambda: sb.table(TABLE).upsert(rows_, on_conflict="set_name,part", ignore_duplicates=True).execute(), sleep)
            after = parts() & want
            res["attempted"] += len(want)
            res["already"] += len(before)
            res["written"] += len(after - before)
            res["read_back"] += len(after)
        buf.clear()

    stop = None
    for sym in todo[:limit]:
        for attempt in range(SH.RETRIES + 1):
            if res["requests"]:
                sleep(interval)
            res["requests"] += 1
            try:
                code, rows = http_get(sym, start, end)
            except Exception:  # noqa: BLE001  傳輸層
                code, rows = None, None
            if code is not None and code < 500:
                break
            if attempt < SH.RETRIES:
                sleep(interval * 5 * (attempt + 1))
        if code != 200:
            stop = "stopped_transport" if code is None else f"stopped_http_{code}"
            break
        try:
            old = _retry(lambda: _existing(sb, sym, start, end), sleep)
        except Exception:  # noqa: BLE001  讀不到既有列就不能交叉驗證：停下，已抓到的照常寫暫存
            stop = "stopped_db"
            break
        got = judge(rows, sym, start, end, targets, old)
        if got is None:
            res["bad"] += 1
            continue
        res["staged"] += 1
        res["missing"] += got["state"] == "no_data"
        res["flagged"] += got["state"] == "mismatch"
        res["new_rows"] += len(got["rows"])
        for k in ("overlap", "mismatch", "dealer_mismatch", "incomplete"):
            res[k] += got[k]
        buf.append({"set_name": set_name, "part": int(sym), "payload": "",
                    "meta": {"symbol": sym, "source": SOURCE,
                             "retrieved_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), **got}})
        if len(buf) >= SH.BATCH:
            flush()
    flush()
    if stop:
        res["status"] = stop
    elif not dry:
        res["remaining"] = max(len(todo) - limit, 0)
        if res["remaining"]:
            res["status"] = "partial"
    return res
