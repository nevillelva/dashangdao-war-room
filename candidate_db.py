"""【R76】隔離候選版的記憶體資料庫與合成資料。所有數字、名稱、持倉都是捏造的，只供操作介面，不能當研究結果。
沿用 r65_fake_env（合成表）與 r73_seed（掃描、ETF），這裡補上會篩選／排序／分頁／寫回的查詢，以及 R76 要驗的資料狀態。"""
import copy
import datetime as dt
import ipaddress
import json
import re
import socket

import tw_calendar

SCENARIOS = {"normal": "資料完整", "gap": "最新交易日上市法人整批缺、部分收盤缺", "empty": "清單與紀錄都是空的", "fail": "多個來源讀取失敗"}
SYMBOLS = {"2330": 1000.0, "2317": 200.0, "2303": 50.0, "2454": 1200.0, "2412": 120.0, "5871": 110.0, "1101": 40.0, "2881": 90.0,
           "2603": 180.0, "3008": 2400.0}


# ── 斷網 ─────────────────────────────
def block_network():
    """只准連本機。直接擋 socket 層，不管上面是哪個套件。"""
    def local(addr):
        host = addr[0] if isinstance(addr, tuple) else None
        if host is None or host in ("localhost", ""):      # Unix socket／本機
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    def guard(fn, pick):
        def inner(*a, **k):
            if not local(pick(a)):
                raise ConnectionError("候選版為隔離環境，不連外網")
            return fn(*a, **k)
        return inner
    s = socket.socket
    s.connect = guard(s.connect, lambda a: a[1])
    s.connect_ex = guard(s.connect_ex, lambda a: a[1])
    s.sendto = guard(s.sendto, lambda a: a[-1])
    info = socket.getaddrinfo
    socket.getaddrinfo = lambda host, *a, **k: info(host, *a, **k) if host is None or local((host,)) or host == "0.0.0.0" else _refuse()


def _refuse():
    raise ConnectionError("候選版為隔離環境，不連外網")


# ── 查詢 ─────────────────────────────
class Result:
    def __init__(self, data):
        self.data, self.count = data, len(data)


def _pick(row, spec):
    alias, _, expr = spec.rpartition(":")
    m = re.match(r"^(\w+)(?:(->>?)(\w+))?$", expr.strip())
    if not m:
        raise ValueError(f"候選資料庫不支援的欄位：{spec}")
    v = row.get(m[1])
    if m[2]:
        v = v.get(m[3]) if isinstance(v, dict) else None
        if m[2] == "->>" and v is not None and not isinstance(v, str):
            v = json.dumps(v, ensure_ascii=False)
    return (alias or m[3] or m[1]).strip(), v


def _cmp(a, b):
    """資料庫欄位有數字也有文字，查詢參數可能型別不同；空值一律不符合。"""
    if a is None or b is None:
        return None
    if isinstance(a, (int, float)) and not isinstance(a, bool):
        try:
            return (a > float(b)) - (a < float(b))
        except (TypeError, ValueError):
            pass
    return (str(a) > str(b)) - (str(a) < str(b))


class Query:
    def __init__(self, db, table, op="select", cols="*", payload=None, conflict=None):
        self.db, self.t, self.op, self.cols, self.p, self.conflict = db, table, op, cols, payload, conflict
        self.where, self.sort, self.span, self.neg = [], [], (0, None), False

    def _add(self, f):
        if self.neg:
            g, self.neg = f, False
            f = lambda r: not g(r)   # noqa: E731
        self.where.append(f)
        return self

    @property
    def not_(self):
        self.neg = True
        return self

    def eq(self, k, v): return self._add(lambda r: str(r.get(k)).lower() == str(v).lower() if isinstance(v, bool) else _cmp(r.get(k), v) == 0)
    def neq(self, k, v): return self._add(lambda r: _cmp(r.get(k), v) not in (0, None))
    def gt(self, k, v): return self._add(lambda r: _cmp(r.get(k), v) == 1)
    def gte(self, k, v): return self._add(lambda r: _cmp(r.get(k), v) in (0, 1))
    def lt(self, k, v): return self._add(lambda r: _cmp(r.get(k), v) == -1)
    def lte(self, k, v): return self._add(lambda r: _cmp(r.get(k), v) in (0, -1))
    def in_(self, k, vs): return self._add(lambda r, s=frozenset(map(str, vs)): str(r.get(k)) in s)
    def is_(self, k, v): return self._add(lambda r: r.get(k) is None if str(v).lower() in ("null", "none") else str(r.get(k)).lower() == str(v).lower())
    def contains(self, k, v): return self._add(lambda r: set(v if isinstance(v, (list, tuple)) else [v]) <= set(r.get(k) or []))
    def overlaps(self, k, v): return self._add(lambda r: bool(set(v) & set(r.get(k) or [])))

    def like(self, k, pat):
        rx = re.compile("^" + ".*".join(map(re.escape, re.split(r"[%*]", pat))) + "$", re.S)
        return self._add(lambda r: r.get(k) is not None and bool(rx.match(str(r[k]))))

    ilike = like

    def order(self, k, desc=False, **_):
        self.sort.append((k, desc))
        return self

    def limit(self, n, **_):
        self.span = (self.span[0], n)
        return self

    def range(self, a, b, **_):
        self.span = (a, b - a + 1)
        return self

    def execute(self):
        db, t = self.db, self.t
        keys = {t} | {f"{t}:{r.get('config_key')}" for r in db.tables.get(t, []) if t == "system_config" and all(f(r) for f in self.where)}
        if keys & db.fail:
            raise ConnectionError("合成的來源失敗")
        rows = db.tables.setdefault(t, [])
        if self.op in ("insert", "upsert"):
            out = []
            for p in copy.deepcopy(self.p if isinstance(self.p, list) else [self.p]):
                key = [k.strip() for k in (self.conflict or "id").split(",")]
                old = next((r for r in rows if self.op == "upsert" and all(k in p and r.get(k) == p[k] for k in key)), None)
                if old is not None:
                    old.update(p)
                else:
                    p.setdefault("id", max((r["id"] for r in rows if isinstance(r.get("id"), int)), default=0) + 1)
                    rows.append(p)
                out.append(copy.deepcopy(old or p))
            return Result(out)
        hit = [r for r in rows if all(f(r) for f in self.where)]
        if self.op == "update":
            for r in hit:
                r.update(copy.deepcopy(self.p))
        elif self.op == "delete":
            db.tables[t] = [r for r in rows if not any(r is h for h in hit)]
        else:
            for k, desc in reversed(self.sort):
                hit.sort(key=lambda r: (r.get(k) is None, r.get(k) if isinstance(r.get(k), (int, float)) else 0, str(r.get(k))), reverse=desc)
            a, n = self.span
            hit = hit[a:] if n is None else hit[a:a + n]
            if self.cols.strip() != "*":
                specs = [c for c in self.cols.split(",") if c.strip()]
                hit = [dict(_pick(r, c) for c in specs) for r in hit]
        return Result(copy.deepcopy(hit))


class Table:
    def __init__(self, db, name):
        self.db, self.n = db, name

    def select(self, *cols, **_): return Query(self.db, self.n, cols=",".join(cols) or "*")
    def insert(self, p, **_): return Query(self.db, self.n, "insert", payload=p)
    def upsert(self, p, on_conflict=None, **_): return Query(self.db, self.n, "upsert", payload=p, conflict=on_conflict)
    def update(self, p, **_): return Query(self.db, self.n, "update", payload=p)
    def delete(self, **_): return Query(self.db, self.n, "delete")


class Client:
    def __init__(self, tables):
        self.tables, self.fail = tables, set()

    def table(self, name):
        return Table(self, name)

    from_ = table

    def rpc(self, fn, *_a, **_k):
        raise ConnectionError(f"候選版沒有資料庫函式 {fn}")


# ── 合成資料 ─────────────────────────────
def trading_days(n, today=None):
    d, out = today or dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date(), []
    while len(out) < n:
        if d.weekday() < 5 and d.isoformat() not in tw_calendar.CLOSED:
            out.append(d.isoformat())
        d -= dt.timedelta(days=1)
    return out[::-1]


def pe_rows(sym):
    """FinMind 樣式的合成本益比：各種品質狀態都有一檔。"""
    if sym == "2303":
        return []                                     # 沒有資料
    days = trading_days(260)
    rows = [{"date": d, "stock_id": sym, "PER": round(12 + (i % 120) * 0.1 + i * 0.03, 2), "PBR": 2.0, "dividend_yield": 3.0} for i, d in enumerate(days)]
    if sym == "2317":
        rows[-1]["PER"] = 0.0                         # 最新非正值、較早為正
    if sym == "5871":
        rows[-1]["PER"] = None                        # 最新空白
    if sym == "2454":
        rows.append(dict(rows[-1], PER=rows[-1]["PER"] + 20))   # 同日衝突
    return rows


def _snapshot(scenario):
    rows, days = [], trading_days(8)
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    if now.time() < dt.time(22, 30) and days[-1] == now.date().isoformat():
        days = days[:-1]                              # 跟正式流程一樣，晚上才有當日資料
    for i, d in enumerate(days):
        for j, (s, px) in enumerate(SYMBOLS.items()):
            last = d == days[-1]
            pe = {"2317": None, "5871": None}.get(s, round(15 + j + i * 0.1, 2)) if last else round(15 + j + i * 0.1, 2)
            inst = None if scenario == "gap" and last else 100 * (j - 4) + i
            close = None if scenario == "gap" and last and s in ("2603", "3008") else round(px * (1 + i * 0.002), 2)
            rows.append({"trade_date": d, "symbol": s, "f_buy": inst, "t_buy": inst, "d_buy": inst, "margin_diff": 1, "pe": pe,
                         "pb_ratio": None if last and s == "5871" else 1.5, "dividend_yield": None if last and s == "5871" else 3.0 + j * 0.3,
                         "source": "twse_official", "created_at": f"{d}T14:04:00+00:00", "rev_yoy": 5.0, "rev_mom": 1.0, "revenue_ym": "2026-11",
                         "close_price": close, "trading_value": None if close is None else close * 1e6, "trading_volume": None if close is None else 1e6})
    return rows


def _inst(snap):
    """法人在正式庫放 inst_holding（快照表的法人欄是空的）；缺漏的日子整列都沒有。"""
    out = []
    for r in snap:
        v, r["f_buy"], r["t_buy"], r["d_buy"] = r["f_buy"], None, None, None
        if v is not None:
            out.append({"date": r["trade_date"], "symbol": r["symbol"], "foreign_buy": v, "trust_buy": v // 2, "dealer_buy": v // 4,
                        "margin": 1000, "big_holder": 60.0, "big_holder_date": r["trade_date"]})
    return out


def build(scenario):
    import r65_fake_env as env
    import r73_seed
    backup = copy.deepcopy(env.TABLES)
    try:
        r73_seed.seed(env)
        t = copy.deepcopy(env.TABLES)
    finally:
        env.TABLES.clear()
        env.TABLES.update(backup)
    snap = _snapshot(scenario)
    last = max(r["trade_date"] for r in snap)
    t = json.loads(json.dumps(t, ensure_ascii=False).replace("哨兵", "合成私人").replace(env.TODAY, last))
    t["twse_market_snapshot"], t["inst_holding"] = snap, _inst(snap)
    t["user_state"] = [{"state_key": "commander_main", "state_value": {
        "portfolio": {"2881": {"entry_price": 88.88, "qty": 7, "side": "long"}},
        "pinned_stocks": {"2330": "合成私人標籤", "2317": "合成私人標籤", "2303": "合成私人標籤", "2454": "合成私人標籤"},
        "observe_stocks": {"2412": "合成私人標籤", "5871": "合成私人標籤"}, "analysis_history": {"2881": "合成私人分析"}}}]
    t["etf_master"] += [{"symbol": "0056", "name": "合成缺價", "last_price": None, "price_date": None, "active": True},
                        {"symbol": "00878", "name": "合成舊價", "last_price": 20.0, "price_date": "2026-10-01", "active": True}]
    for r in t["etf_master"][:2]:
        r["price_date"] = last
    t["etf_dividend_events"] = [{"symbol": s, "ex_date": d, "cash_per_unit": 1.0, "pay_date": None, "pay_date_estimated": True, "source": "synthetic"}
                                for s in ("0050", "00679B") for d in ("2026-03-18", "2026-06-18", "2026-09-17", "2026-12-17")]
    t["etf_price_jumps"] = [{"symbol": "00679B", "prev_date": "2026-05-05", "jump_date": "2026-05-20", "prev_close": 33.05, "close": 24.0}]
    t["financial_health_snapshot"].append({"symbol": "1101", "scan_quarter": "2026Q4", "scan_date": last, "quarter_date": None, "risk_score": 50,
                                           "risk_level": "中風險", "roe": None})
    import pandas as pd
    import pe_quality
    for r in t["overnight_scan_results"]:
        rows = pe_rows(r["symbol"])
        r["card_snapshot"] = {"signal_text": "🟡 觀察偏多", "landmine": False, "rev_yoy": 5.0,
                              "pe_quality": pe_quality.compact(pe_quality.describe_pe_history(pd.DataFrame(rows) if rows else None))}
    db = Client(t)
    if scenario == "empty":
        for k in ("user_state", "overnight_scan_results", "financial_health_snapshot", "system_portfolio", "etf_trades", "manual_paper_trades",
                  "twse_market_snapshot", "inst_holding", "premarket_brief"):
            t[k] = []
        t["system_config"] = [r for r in t["system_config"] if r["config_key"] not in ("bt_last_scan", "etf_price_sync_state_v1")]
    if scenario == "fail":
        db.fail |= {"user_state", "twse_market_snapshot", "financial_health_snapshot", "system_portfolio", "etf_price_qc",
                    "system_config:etf_price_sync_state_v1", "system_config:bt_last_scan"}
    return db


def install(scenario):
    """在 streamlit 程序內、匯入 dashangdao 之前呼叫一次。"""
    block_network()
    try:
        import data_status
        data_status.MIN_UNIVERSE = len(SYMBOLS)        # 合成母體只有這幾檔；正式門檻不變
    except ImportError:
        pass
    import r65_fake_env as env
    env.TODAY = trading_days(2)[0]
    env.install()
    env.MODE["quote"] = "ok"
    with open("54088_database.json", "w", encoding="utf-8") as f:
        f.write("{}")
    import supabase
    db = build(scenario)
    supabase.create_client = lambda *a, **k: db
    import dashangdao_helpers as H
    import warroom_core as W
    base = H._get_live_quotes_pair_cached

    def quotes(pairs):
        q, meta = base(pairs)
        out = {}
        for s, v in (q or {}).items():
            px = SYMBOLS.get(str(s), 100.0)
            out[s] = dict(v, price=px, open=px, high=px * 1.01, low=px * 0.99, prev_close=round(px * 0.99, 2))
        return out, meta
    H._get_live_quotes_pair_cached = quotes
    old = W._finmind_get

    def finmind(url, params, *a, **k):
        if (params or {}).get("dataset") == "TaiwanStockPER":
            return {"status": 200, "data": pe_rows(str(params.get("data_id")))}
        return old(url, params, *a, **k)
    W._finmind_get = finmind
    return db
