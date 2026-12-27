"""【R76-A】唯讀乾跑：把匯出的真實資料快照餵給現行 system_scheduler 函式，看缺資料時多空掃描、掛單、停損、前瞻實際會做什麼。

- 不連網、不連正式庫：資料庫是記憶體替身，所有寫入只記在 db.writes，回報「若正式執行會寫什麼」。
- 快照含真實資料，放 repo 以外的私有目錄，用 --snapshot 指定；repo 內只放這支程式與合成測試。
- 行情取自快照的日K（未還原價），不是正式排程用的 yfinance 還原價，所以分數可能與正式紀錄不同；報告會並列正式紀錄。
用法：python3 r76_dryrun.py --snapshot <目錄> --out <目錄>
"""
import argparse
import contextlib
import json
import os
import re
from datetime import datetime, timedelta, timezone

import pandas as pd

TZ = timezone(timedelta(hours=8))


class _Res:
    def __init__(self, data):
        self.data = data
        self.count = len(data)


class _Query:
    def __init__(self, db, name):
        self.db, self.name = db, name
        self.filters, self.orders, self.lim, self.rng = [], [], None, None
        self.op, self.payload, self.cols = "select", None, "*"

    def select(self, cols="*", **_k):
        self.cols = cols
        return self

    def _f(self, fn):
        self.filters.append(fn)
        return self

    def eq(self, k, v): return self._f(lambda r: r.get(k) == v)
    def neq(self, k, v): return self._f(lambda r: r.get(k) != v)
    def gte(self, k, v): return self._f(lambda r: r.get(k) is not None and r[k] >= v)
    def gt(self, k, v): return self._f(lambda r: r.get(k) is not None and r[k] > v)
    def lte(self, k, v): return self._f(lambda r: r.get(k) is not None and r[k] <= v)
    def lt(self, k, v): return self._f(lambda r: r.get(k) is not None and r[k] < v)
    def in_(self, k, vs): return self._f(lambda r, s=set(vs): r.get(k) in s)

    def order(self, k, desc=False, **_k):
        self.orders.append((k, desc))
        return self

    def limit(self, n):
        self.lim = n
        return self

    def range(self, a, b):
        self.rng = (a, b)
        return self

    def _write(self, op, payload=None):
        self.op, self.payload = op, payload
        return self

    def insert(self, payload, **_k): return self._write("insert", payload)
    def update(self, payload, **_k): return self._write("update", payload)
    def upsert(self, payload, **_k): return self._write("upsert", payload)
    def delete(self, **_k): return self._write("delete")

    def execute(self):
        if self.name in self.db.fail:
            raise RuntimeError("讀取失敗（模擬）")
        rows = [r for r in self.db.data.get(self.name, []) if all(f(r) for f in self.filters)]
        if self.op != "select":
            self.db.writes.append({"table": self.name, "op": self.op, "payload": self.payload,
                                   "ids": [r.get("id") for r in rows] if self.filters else []})
            if self.op == "update":
                for r in rows:
                    r.update(self.payload)
            return _Res([])
        for k, desc in reversed(self.orders):
            rows = sorted(rows, key=lambda r, k=k: (r.get(k) is not None, r.get(k)), reverse=desc)
        if self.rng:
            rows = rows[self.rng[0]:self.rng[1] + 1]
        if self.lim is not None:
            rows = rows[:self.lim]
        if self.cols != "*":
            keep = [c.strip() for c in self.cols.split(",")]
            rows = [{k: r.get(k) for k in keep} for r in rows]
        return _Res([dict(r) for r in rows])


class MemoryDB:
    """supabase-py 的最小唯讀替身；寫入只記錄（update 會反映在記憶體，好讓後續步驟看得到）。"""

    def __init__(self, data, fail=()):
        self.data, self.writes, self.fail = data, [], set(fail)

    def table(self, name):
        return _Query(self, name)


def fake_datetime(now):
    class _DT(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)
    return _DT


@contextlib.contextmanager
def patched(ss, now, hist, otc=(), closed=(), **extra):
    """把 system_scheduler 的時間、行情、外部服務換成快照；離開時全部還原。hist：{代號: 日K DataFrame}。"""
    cut = pd.Timestamp(now.date())
    msgs = []

    def trading(d=None):
        d = d or now
        return d.weekday() < 5 and d.strftime("%Y-%m-%d") not in closed

    def price_hist(sym, period="3mo"):
        df = hist.get(sym)
        df = df[df.index <= cut] if df is not None else None
        return df if df is not None and len(df) >= 20 else None

    rep = {
        "datetime": fake_datetime(now), "is_trading_day": trading, "fetch_price_hist": price_hist,
        "is_twse_market_hours": lambda *a, **k: False, "fetch_twii_regime_history": lambda *a, **k: None,
        "notify_telegram": lambda m, *a, **k: msgs.append(m), "OTC_SCAN_CODES": set(otc),
        "fetch_name_map": lambda *a, **k: {"x": "x"}, "fetch_taiwan_stock_info_raw": lambda *a, **k: [],
        "stage_focus_tail_check": lambda *a, **k: None, "_get_dividend_db_cached": lambda *a, **k: {}, **extra}
    missing = object()
    old = {k: getattr(ss, k, missing) for k in rep}
    old_sleep = ss.time.sleep
    for c in ("_INST_PUBLISHED_CACHE", "_TSE_CACHE"):
        getattr(ss, c, {}).clear()
    try:
        for k, v in rep.items():
            setattr(ss, k, v)
        ss.time.sleep = lambda *_a: None
        yield msgs
    finally:
        ss.time.sleep = old_sleep
        for k, v in old.items():
            if v is missing:
                delattr(ss, k)
            else:
                setattr(ss, k, v)
        for c in ("_INST_PUBLISHED_CACHE", "_TSE_CACHE"):
            getattr(ss, c, {}).clear()


# ---------------------------------------------------------------- 命令列：用真實快照乾跑
NIGHTS = ["2026-12-18T22:00", "2026-12-21T22:00", "2026-12-22T22:00", "2026-12-23T22:00", "2026-12-24T22:00", "2026-12-25T22:20"]
CLOSED = {"2026-10-09", "2026-10-23", "2026-10-26", "2026-12-25"}
at = lambda s: datetime.fromisoformat(s).replace(tzinfo=TZ)  # noqa: E731


def load_snapshot(path):
    """讀匯出檔 → 日K、法人列、行情列、可核實但尚未寫入正式庫的法人值、模擬倉。"""
    def rd(name):
        with open(os.path.join(path, name), encoding="utf-8") as f:
            return json.load(f)
    col = ["Open", "High", "Low", "Close", "Volume"]
    hist = {s: pd.DataFrame([[r["open"], r["max"], r["min"], r["close"], r["Trading_Volume"]] for r in rows], columns=col,
                            index=pd.to_datetime([r["date"] for r in rows]), dtype=float) for s, rows in rd("finmind_price_158.json").items() if rows}
    real = set(hist)
    # 沒有完整日K的模擬倉代號：只有收盤與量，開高低以收盤代入（只用來看阻擋與否，不看分數）
    for s, rows in rd("close_hist_16.json").items():
        if s not in hist:
            hist[s] = pd.DataFrame([[r[1]] * 4 + [r[2] or 0] for r in rows], columns=col, index=pd.to_datetime([r[0] for r in rows]), dtype=float)
    day = pd.Timestamp("2026-12-24")
    for r in rd("stock_day_all_1224.json"):
        if r["Code"] in hist and r["ClosingPrice"]:
            hist[r["Code"]].loc[day] = [float(r[k].replace(",", "")) for k in ("OpeningPrice", "HighestPrice", "LowestPrice", "ClosingPrice", "TradeVolume")]
    hist = {s: d[(d.Close > 0)].sort_index() for s, d in hist.items()}
    row = lambda d, s, f, t, q: {"date": d, "symbol": s, "foreign_buy": f, "trust_buy": t, "dealer_buy": q}  # noqa: E731
    inst = [row(*r) for r in rd("inst_holding.json")]
    have = {(r["date"], r["symbol"]) for r in inst}
    extra = [row(d, s, f, t, q) for d, s, _src, f, t, q in rd("verified_source.json") if (d, s) not in have]
    return {"hist": hist, "real": real, "inst": inst, "extra": extra, "market": rd("market_snapshot.json"), "portfolio": rd("portfolio.json"),
            "config": [{"config_key": k, "config_value": v} for k, v in rd("system_config.json").items()],
            "closed": [ln.split("|") for ln in open(os.path.join(path, "closed_swing_bt.txt"), encoding="utf-8").read().split()]}


def _offline(ss):
    """營收、EPS、地雷、除權息、AI 等要連網的來源一律視為沒有；分數因此只含技術與籌碼。"""
    none = lambda *a, **k: None  # noqa: E731
    return {"fetch_revenue_history_lagged": none, "fetch_latest_real_eps": none, "run_close_backfill": none, "bt_nightly_entry": none,
            "compute_landmine_flag": lambda *a, **k: {"landmine": False, "pe_hist_df": None, "score_delta": 0},
            "sync_twse_market_snapshot": lambda *a, **k: 0, "_log_snapshot_price_sync": none, "generate_ai_reason": none}


def scan(ss, S, now, inst):
    """跑真正的 stage_signal；股票池固定為有日K的代號。回傳統計與會寫入的掛單。"""
    db = MemoryDB({"inst_holding": [r for r in inst if r["date"] <= now[:10]], "twse_market_snapshot": S["market"], "system_portfolio": [], "system_config": S["config"]})
    pool, cards = sorted(set(S["hist"]) - {"0050"}), {}
    orig = ss.compute_full_signal_for

    def keep(sym, *a, **k):
        cards[sym] = orig(sym, *a, **k)
        return cards[sym]
    with patched(ss, at(now), S["hist"], closed=CLOSED, compute_full_signal_for=keep, get_scan_pool=lambda *a, **k: (pool, len(pool)),
                 **_offline(ss)) as msgs:
        ss.stage_signal(db)
    got = [c for c in cards.values() if c]
    use = [c for c in got if ss._signal_block_reason(c) is None]
    orders = [r for w in db.writes if w["table"] == "system_portfolio" and w["op"] == "insert" for r in w["payload"]]
    return {"night": now, "pool": len(pool), "scored": len(got), "blocked_inst": sum(bool(c["inst_missing"]) for c in got),
            "blocked_price": sum(bool(c["price_stale"] or c["hist_gap"]) for c in got), "usable": len(use),
            "long_ge6": sum(c["score"] >= 6 for c in use), "short_le6": sum(c["score"] <= -6 for c in use),
            "would_be_short_if_not_blocked": sum(c["score"] <= -6 for c in got if ss._signal_block_reason(c)),
            "orders": [f"{o['symbol']}:{o['side']}" for o in orders],
            "snapshot_rows": sum(len(w["payload"]) for w in db.writes if w["table"] == "market_signal_snapshot" and w["op"] == "upsert"),
            "alerts": [m.splitlines()[0][:160] for m in msgs if "⚠️" in m]}


def tail(ss, S, now, inst, ids, regime="calm", mode="hedge"):
    """跑真正的 stage_tail_entry。regime/mode 是測試條件（放行做空），用來看到資料阻擋那一關。"""
    prev = "2026-12-24"
    rows = [dict(r, status="pending" if r["id"] in ids else r["status"], exit_reason=None) for r in S["portfolio"]
            if r["id"] in ids or r["status"] == "holding"]
    db = MemoryDB({"inst_holding": inst, "twse_market_snapshot": S["market"], "system_portfolio": rows, "system_config": S["config"] + [
        {"config_key": "today_gate_mode", "config_value": mode}, {"config_key": "today_gate_date", "config_value": now[:10]}]})
    with patched(ss, at(now), S["hist"], closed=CLOSED, **_offline(ss)) as msgs:
        old = ss._sg.short_regime_ok
        if regime == "calm":
            ss._sg.short_regime_ok = lambda *_a, **_k: (True, "乾跑：假設盤勢放行")
        try:
            ss.stage_tail_entry(db)
        finally:
            ss._sg.short_regime_ok = old
    return {"now": now, "asof": prev, "result": [{k: r.get(k) for k in ("id", "symbol", "side", "status", "exit_reason")} for r in rows],
            "message": "\n".join(msgs)}


def stops(S):
    """真實持倉用回測同一個出場函式 evaluate_exit 逐日判斷；沒有完整日K的代號標示無法判定。"""
    import bt_strategy as bts
    cfg = bts.merge_cfg({})
    out = []
    for h in S["portfolio"]:
        if h["status"] != "holding":
            continue
        base = {"id": h["id"], "symbol": h["symbol"], "entry_date": h["entry_date"], "entry": h["entry_price"]}
        if h["symbol"] not in S["real"]:
            d = S["hist"].get(h["symbol"])
            seg = d[d.index >= h["entry_date"]].Close if d is not None else []
            sl = bts.sl_for(cfg, h["strategy_tag"])
            out.append({**base, "result": "無完整日K，無法判定盤中觸價", "days": len(seg),
                        "close_only": "" if not len(seg) else f"收盤最低 {min(seg) / h['entry_price'] - 1:+.2%}／最高 {max(seg) / h['entry_price'] - 1:+.2%}（停損 {-sl:.0%}、停利 {cfg['tp']:.0%}）"})
            continue
        seg = S["hist"][h["symbol"]]
        seg = seg[seg.index >= h["entry_date"]]
        res = bts.evaluate_exit(seg, h["entry_price"], cfg["tp"], bts.sl_for(cfg, h["strategy_tag"]), cfg["hold"])
        out.append({**base, "result": "未觸及，續抱" if res is None else f"{res['reason']} {res['exit_date']}", "days": len(seg), "close_only": ""})
    for i, s, d, ep, xd, xp, why, tag in S["closed"]:       # 已平倉的真實單：用未還原日K重判，和正式紀錄對照
        seg = S["hist"][s]
        seg = seg[seg.index >= d]
        res = bts.evaluate_exit(seg, float(ep), cfg["tp"], bts.sl_for(cfg, tag), cfg["hold"])
        out.append({"id": int(i), "symbol": s, "entry_date": d, "entry": float(ep), "days": len(seg), "recorded": f"{why} {xd} {xp}",
                    "result": "未觸及" if res is None else f"{res['reason']} {res['exit_date']} {res['exit_price']:.2f}",
                    "same": bool(res) and (res["reason"], res["exit_date"]) == (why, xd)})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    import socket

    def refuse(*_a, **_k):
        raise OSError("乾跑禁止連線")
    socket.socket.connect = refuse
    socket.getaddrinfo = refuse
    import data_status as ds
    import system_scheduler as ss
    S = load_snapshot(a.snapshot)
    both = S["inst"] + S["extra"]
    days = ["2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25", "2026-12-02", "2026-10-12", "2026-10-13"]
    trading = lambda d: d not in CLOSED  # noqa: E731
    res = {"status_formal": ds.load_status(MemoryDB({"inst_holding": S["inst"], "twse_market_snapshot": S["market"]}), days, trading),
           "status_with_staged": ds.load_status(MemoryDB({"inst_holding": both, "twse_market_snapshot": S["market"]}), days, trading),
           "scan_formal": [scan(ss, S, n, S["inst"]) for n in NIGHTS], "scan_with_staged": [scan(ss, S, n, both) for n in NIGHTS],
           "tail_cancelled_10": tail(ss, S, "2026-12-28T13:20", S["inst"], range(2181, 2191)),
           "tail_pending_10": tail(ss, S, "2026-12-28T13:20", S["inst"], range(2191, 2201)),
           "tail_pending_10_real_gate": tail(ss, S, "2026-12-28T13:20", S["inst"], range(2191, 2201), regime="real"),
           "stops": stops(S)}
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "dryrun.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1, default=str)
    for k in ("scan_formal", "scan_with_staged"):
        print(k, *[{x: r[x] for x in r if x not in ("alerts",)} for r in res[k]], sep="\n  ")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
