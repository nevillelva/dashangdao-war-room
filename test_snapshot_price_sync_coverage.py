"""【R74-B】22:00 同步紀錄 snapshot_price_sync 的 ok/partial 判定：分母＝當日上市母體（與 close_backfill.coverage 同一口徑）。
合成資料、假 Supabase；不連網、不連資料庫。"""
import sys

import system_scheduler as ss

fails = []


def check(name, cond):
    print(("PASS: " if cond else "FAIL: ") + name)
    if not cond:
        fails.append(name)


class R:
    def __init__(self, d): self.data = d


class Q:
    def __init__(self, db, name):
        self.t, self.f, self.rng, self.ins = db.setdefault(name, []), [], None, None
    def select(self, *_a, **_k): return self
    def eq(self, k, v): self.f.append((k, v)); return self
    def order(self, *_a, **_k): return self
    def range(self, a, b): self.rng = (a, b); return self
    def insert(self, row): self.ins = row; return self
    def execute(self):
        if self.ins is not None:
            self.t.append(dict(self.ins)); return R([])
        rows = [x for x in self.t if all(x.get(k) == v for k, v in self.f)]
        return R(rows[self.rng[0]: self.rng[1] + 1] if self.rng else rows)


class SB:
    def __init__(self, db): self.db = db
    def table(self, n): return Q(self.db, n)


D = "2026-12-23"
SYMS = [str(1000 + i) for i in range(1092)]


def snap(priced):
    return SB({"twse_market_snapshot": [{"trade_date": D, "symbol": s, "close_price": 10.0 if i < priced else None}
                                        for i, s in enumerate(SYMS)]})


pop = [None]
orig = ss._listed_population
ss._listed_population = lambda _d, _rows: pop[0]
FULL = {"codes": set(SYMS), "no_trade": set(), "source": "test"}


def run(priced, state, population):
    pop[0] = population
    sb = snap(priced)
    fn = getattr(ss, "_log_snapshot_price_sync", None)
    if fn:
        fn(sb, D, len(SYMS), state)
    log = [r for r in sb.db.get("system_run_log", []) if r["stage"] == "snapshot_price_sync"]
    return log[-1] if log else {}


try:
    # 舊分母（本次回應的代號聯集）會把 157/157 當 ok
    r = run(157, {"status": "ok", "priced": 157, "total": 157}, FULL)
    check("157/1092：不得記成功", r.get("gate_status") == "pending" and "157/1092" in r.get("note", "") and "partial" in r.get("note", ""))
    r = run(1092, {"status": "ok", "priced": 1092, "total": 1092}, FULL)
    check("1092/1092：normal、狀態 ok、picked=1092", r.get("gate_status") == "normal" and "狀態=ok" in r.get("note", "") and r.get("picked_count") == 1092)
    r = run(1092, {"status": "ok", "priced": 1092, "total": 1092}, None)
    check("母體缺：unknown、不算成功", r.get("gate_status") == "warning" and "unknown" in r.get("note", "") and "1092/1092" not in r.get("note", ""))
    r = run(0, {"status": "pending", "priced": 0, "total": 1092}, FULL)
    check("來源尚未更新且庫內無價：pending", r.get("gate_status") == "pending" and "狀態=pending" in r.get("note", "") and "0/1092" in r.get("note", ""))

    def boom(*_a): raise RuntimeError("x")
    ss._listed_population = boom
    sb = snap(1092)
    fn = getattr(ss, "_log_snapshot_price_sync", None)
    if fn:
        fn(sb, D, 1092, {"status": "ok"})
    log = sb.db.get("system_run_log", [])
    check("母體取得例外：unknown、不往外丟", bool(log) and log[-1]["gate_status"] == "warning")
finally:
    ss._listed_population = orig

import inspect  # noqa: E402
check("stage_signal 改用共用判定", "_log_snapshot_price_sync(" in inspect.getsource(ss.stage_signal))

if fails:
    print(f"\n{len(fails)} 項失敗"); sys.exit(1)
print("\n全部通過")
