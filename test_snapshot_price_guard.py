"""【R71-D】收盤快照價量守門測試（離線、合成資料、假 Supabase；不連網、不連資料庫）。
重現：證交所 OpenAPI STOCK_DAY_ALL 在 22:00 仍是前一交易日 → 當日價量全缺，但舊流程只印「同步完成」且不留紀錄。"""
import sys

import close_backfill as cb
import system_scheduler as ss
import warroom_core as w

fails = []


def check(name, cond):
    print(("PASS: " if cond else "FAIL: ") + name)
    if not cond:
        fails.append(name)


class R:
    def __init__(self, d):
        self.data = d


class Q:
    """模擬 PostgREST：upsert 只更新 payload 內出現的欄位；同一批列的欄位取聯集，缺的補 None（與 postgrest-py 行為相同）。"""
    def __init__(self, db, name):
        self.db, self.t = db, db.setdefault(name, [])
        self.f, self.flt, self.ord, self.lim, self.rng, self.up, self.ins = {}, [], None, None, None, None, None

    def select(self, *_a, **_k): return self
    def eq(self, k, v): self.flt.append(lambda x: x.get(k) == v); return self
    def lt(self, k, v): self.flt.append(lambda x: x.get(k) < v); return self
    def in_(self, k, v): self.flt.append(lambda x: x.get(k) in v); return self
    @property
    def not_(self): self._neg = True; return self
    def is_(self, k, _v): self.flt.append(lambda x: x.get(k) is not None); return self
    def order(self, k, desc=False): self.ord = (k, desc); return self
    def limit(self, n): self.lim = n; return self
    def range(self, a, b): self.rng = (a, b); return self
    def upsert(self, rows, on_conflict=None): self.up = rows; return self
    def insert(self, row): self.ins = row; return self

    def execute(self):
        if self.ins is not None:
            self.t.append(dict(self.ins)); return R([])
        if self.up is not None:
            cols = set().union(*[set(r) for r in self.up]) if self.up else set()
            for r in self.up:
                full = {c: r.get(c) for c in cols}
                hit = [x for x in self.t if x["trade_date"] == r["trade_date"] and x["symbol"] == r["symbol"]]
                if hit:
                    hit[0].update(full)
                else:
                    self.t.append(full)
            return R([])
        rows = [dict(x) for x in self.t if all(g(x) for g in self.flt)]
        if self.ord:
            rows.sort(key=lambda x: x[self.ord[0]], reverse=self.ord[1])
        if self.lim:
            rows = rows[: self.lim]
        if self.rng:
            rows = rows[self.rng[0]: self.rng[1] + 1]
        return R(rows)


class SB:
    def __init__(self, db=None): self.db = db if db is not None else {}
    def table(self, n): return Q(self.db, n)


D, P = "2026-12-23", "2026-12-22"
SYMS = [str(1000 + i) for i in range(1000)]
PV = {s: {"close": 100.0, "trading_value": 1000.0, "trading_volume": 10.0} for s in SYMS}


def sync(sb, price):
    names = ("fetch_twse_t86_snapshot", "fetch_twse_margin_detail_snapshot", "fetch_twse_pe_snapshot",
             "fetch_twse_monthly_revenue_snapshot", "fetch_twse_daily_price_value_snapshot")
    old = [getattr(w, n) for n in names]
    new = [lambda d: {}, lambda: {}, lambda: {s: {"pe": 10.0} for s in SYMS}, lambda: {}, lambda d: price]
    for n, f in zip(names, new):
        setattr(w, n, f)
    try:
        return w.sync_twse_market_snapshot(sb, trade_date=D)
    finally:
        for n, f in zip(names, old):
            setattr(w, n, f)


def closes(sb, d=D):
    return {r["symbol"]: r.get("close_price") for r in sb.db.get("twse_market_snapshot", []) if r["trade_date"] == d}


# ── ① sync：價量缺失必須有可判讀的狀態，不得算成功 ──
status = getattr(w, "LAST_SNAPSHOT_PRICE", None)
sb = SB()
n = sync(sb, {})
check("價量全缺：本益比等其他欄位仍寫入", n == 1000 and all(r["pe"] == 10.0 for r in sb.db["twse_market_snapshot"]))
check("價量全缺：狀態＝pending（不是 ok）", isinstance(status, dict) and status.get("status") == "pending" and status.get("date") == D)
sync(SB(), PV)
check("價量齊：狀態＝ok、覆蓋 1000/1000", isinstance(status, dict) and status.get("status") == "ok" and status.get("priced") == 1000)

# ── ② sync：部分回應不得覆蓋既有有效值 ──
sb = SB()
sync(sb, PV)
sync(sb, {s: {"close": 111.0, "trading_value": 1.0, "trading_volume": 1.0} for s in SYMS[:100]})
c = closes(sb)
check("只回 10% 的部分回應：整批價量退回、既有值不變", all(v == 100.0 for v in c.values()) and status and status.get("status") == "partial")
sb = SB()
sync(sb, PV)
sync(sb, {s: v for s, v in PV.items() if s != "1999"} | {"1000": {"close": 101.0, "trading_value": 1.0, "trading_volume": 1.0}})
c = closes(sb)
check("99.9% 齊：有值的更新、缺值那檔保留既有值（不被 None 蓋掉）", c["1000"] == 101.0 and c["1999"] == 100.0)

# ── ③ close_backfill：覆蓋率與狀態 ──
def snap(filled):
    rows = [{"trade_date": P, "symbol": s, "close_price": 100.0} for s in SYMS]
    rows += [{"trade_date": D, "symbol": s, "close_price": 100.0 if i < filled else None} for i, s in enumerate(SYMS)]
    return SB({"twse_market_snapshot": rows})


def api(roc="1151223", syms=SYMS):
    return [{"Date": roc, "Code": s, "ClosingPrice": "101", "TradeValue": "1000", "TradeVolume": "10"} for s in syms]


cov = getattr(cb, "coverage", lambda *_a, **_k: {})
POP = {"codes": set(SYMS), "no_trade": set(), "source": "test"}
check("覆蓋率：全缺＝0、不健康", cov(snap(0), D, population=POP).get("ratio") == 0 and cov(snap(0), D, population=POP).get("ok") is False)
check("覆蓋率：99% ＝健康（少數停牌／無成交屬正常）", cov(snap(990), D, population=POP).get("ok") is True)
check("覆蓋率：該日沒有任何列 ＝不健康", cov(SB({"twse_market_snapshot": []}), D, population=POP).get("ok") is False)

# ── ③b 【R73】分母＝當日有效上市母體，不是快照現有列數 ──
SYMS92 = [str(1000 + i) for i in range(1092)]
POP92 = {"codes": set(SYMS92), "no_trade": set(), "source": "test"}


def only(n, syms=SYMS92):
    return SB({"twse_market_snapshot": [{"trade_date": D, "symbol": s, "close_price": 100.0} for s in syms[:n]]})


r = cov(only(157), D, population=POP92)
check("157/1092：列全部有價仍不健康", r.get("ok") is False and r.get("total") == 1092 and r.get("priced") == 157 and r.get("ratio") == 0.1438)
r = cov(only(1092), D, population=POP92)
check("完整：1092/1092 健康", r.get("ok") is True and r.get("ratio") == 1.0)
r = cov(only(0), D, population=POP92)
check("0 列：0/1092 不健康", r.get("ok") is False and r.get("ratio") == 0 and r.get("total") == 1092)
r = cov(only(157), D)
check("缺母體：未知（不是成功、沒有比例）", r.get("ok") is None and r.get("ratio") is None and r.get("total") is None and r.get("status") == "unknown")
check("缺母體但一筆價都沒有：確定不健康", cov(only(0), D).get("ok") is False)
r = cov(only(0), D, population=POP92, is_trading_day=lambda _d: False)
check("非交易日：不判成功也不判失敗", r.get("ok") is None and r.get("status") == "non_trading")
r = cov(only(1000), D, population={"codes": set(SYMS92), "no_trade": set(SYMS92[1000:]), "source": "test"})
check("明確無成交者不列入分母", r.get("ok") is True and r.get("total") == 1000 and r.get("no_trade") == 92)
r = cov(only(1092), D, population={"codes": set(SYMS92[:1000]), "no_trade": set(), "source": "test"})
check("母體外（已下市）的列不灌進分子", r.get("priced") == 1000 and r.get("ratio") == 1.0)

dayrows = [{"Date": "1151223", "Code": s, "ClosingPrice": "" if i < 3 else "10"} for i, s in enumerate(SYMS92)]
dayrows += [{"Date": "1151223", "Code": "0050", "ClosingPrice": "10"}]
pfd = getattr(cb, "population_from_day_rows", lambda *_: None)
p = pfd(dayrows, D) or {}
check("日成交母體：普通股全列入、空收盤＝無成交", len(p.get("codes", ())) == 1092 and len(p.get("no_trade", ())) == 3)
check("日成交母體：日期不是當日 → 無母體", pfd(dayrows, P) is None)
check("日成交母體：筆數異常少 → 無母體（不可拿來當分母）", pfd(dayrows[:157], D) is None)
pfc = getattr(cb, "population_from_company", lambda *_: None)
comp = [{"公司代號": s, "上市日期": "20000101"} for s in SYMS92] + [{"公司代號": "9999", "上市日期": "20261224"}]
delist = [{"DelistingDate": "115/12/24", "Code": "8001"}, {"DelistingDate": "115/12/23", "Code": "8002"},
          {"DelistingDate": "090/01/20", "Code": "8003"}]
p = pfc(comp, delist, D) or {}
codes = p.get("codes", set())
check("基本資料母體：當日後才上市者排除", "9999" not in codes and len(codes) == 1093)
check("基本資料母體：當日之後下市者仍算、當日已下市者排除", "8001" in codes and "8002" not in codes and "8003" not in codes)
p2 = pfc(comp, delist + [{"DelistingDate": "091/11/04", "Code": "1005"}], D) or {}
check("基本資料母體：現行清單內的代號曾有舊下市紀錄（代號沿用）不得剔除", "1005" in p2.get("codes", set()))
check("基本資料母體：任一來源空／壞 → 無母體", pfc([], delist, D) is None and pfc(comp, [], D) is None and pfc(dayrows, delist, D) is None)

sb = only(157)
res = cb.backfill_latest(sb, lambda: api(syms=SYMS92), "2026-12-24", lambda _d: True)
check("現有列都有價但缺 935 列：不得回報 already_ok", res["status"] == "rows_absent" and res.get("rows_absent") == 935)
check("缺列時不寫入、不憑空新增", len(sb.db["twse_market_snapshot"]) == 157)
sb = snap(995)
res = cb.backfill_latest(sb, lambda: api(syms=SYMS[:995]), "2026-12-24", lambda _d: True)
check("沒有可補的列（只剩無成交）→ already_ok，不得回報 filled 寫入 0", res["status"] == "already_ok")

# ── ④ 排程：補不到時留紀錄；08:00 仍缺才告警；補到就不吵 ──
sent, orig = [], (ss.notify_telegram, ss.is_trading_day, ss._prev_trading_day)
ss.notify_telegram = lambda m: sent.append(m)
ss.is_trading_day = lambda d=None: True
import requests as rq  # noqa: E402
import datetime as dt  # noqa: E402
ss._prev_trading_day = lambda d: dt.date(2026, 12, 23)


class Resp:
    def __init__(self, rows):
        import json
        self.text = json.dumps(rows)
    def raise_for_status(self): pass


def run(sb, rows, **k):
    g = rq.get
    rq.get = lambda *_a, **_k: Resp(rows)
    try:
        return ss.run_close_backfill(sb, "-測試", **k)
    finally:
        rq.get = g


try:
    sb = snap(0)
    res = run(sb, api("1151222"))
    log = [r for r in sb.db.get("system_run_log", []) if r["stage"] == "close_backfill"]
    check("API 還停在前一日：system_run_log 留 warning", len(log) == 1 and log[0]["gate_status"] == "warning" and D in log[0]["note"])
    check("早盤第一次未補到：先不推播", not sent)
    try:
        run(sb, api("1151222"), alert=True)
    except TypeError:
        pass
    check("最後一次重試仍缺：推播一次、訊息含日期", len(sent) == 1 and D in sent[0])
    sent.clear()
    try:
        res = run(sb, api("1151223"), alert=True)
    except TypeError:
        res = {}
    log = [r for r in sb.db.get("system_run_log", []) if r["stage"] == "close_backfill"]
    check("API 更新後重試：補齊 1000 檔、紀錄 normal、不推播", res.get("written") == 1000 and log and log[-1]["gate_status"] == "normal" and not sent
          and all(v == 101.0 for v in closes(sb).values()))
    # 【R73】只有 157/1092 列：紀錄 warning、推播；母體取不到：標示未知、不得記 normal
    sent.clear()
    sb = only(157)
    run(sb, api(syms=SYMS92), alert=True)
    log = [r for r in sb.db.get("system_run_log", []) if r["stage"] == "close_backfill"]
    check("157/1092：warning、推播含 157/1092", log and log[-1]["gate_status"] == "warning" and len(sent) == 1 and "157/1092" in sent[0])
    sent.clear()
    sb = only(157)
    run(sb, [], alert=True)
    log = [r for r in sb.db.get("system_run_log", []) if r["stage"] == "close_backfill"]
    check("母體取不到：warning、紀錄與推播寫「未知」、不出現 157/157",
          log and log[-1]["gate_status"] == "warning" and "未知" in log[-1]["note"] and len(sent) == 1 and "無法確認" in sent[0]
          and "157/157" not in log[-1]["note"])
    # API 已換到別天 → 改用公司基本資料＋下市清單當母體
    sent.clear()
    sb = only(1092)
    by_url = {"STOCK_DAY_ALL": api("1151224", SYMS92), "t187ap03_L": comp, "suspendListingCsvAndHtml": delist[2:]}
    g = rq.get
    rq.get = lambda url, *_a, **_k: Resp(by_url[url.rsplit("/", 1)[-1]])
    try:
        cov_res = ss._check_snapshot_price(sb, {"status": "already_ok"}, "-測試", alert=True, day_rows=by_url["STOCK_DAY_ALL"])
    finally:
        rq.get = g
    check("日成交已是別天：用基本資料母體判斷完整", (cov_res or {}).get("ok") is True and cov_res.get("total") == 1092 and not sent)
finally:
    ss.notify_telegram, ss.is_trading_day, ss._prev_trading_day = orig

if fails:
    print(f"\n{len(fails)} 項失敗"); sys.exit(1)
print("\n全部通過")
