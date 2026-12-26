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
