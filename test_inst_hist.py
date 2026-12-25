"""【R75-A】法人歷史抓取階段（FinMind → 私有暫存 bt_dataset）。合成資料、假 Supabase、假 HTTP；不連網。"""
import os
import sys

import inst_hist as ih

fails = []


def check(name, cond):
    print(("PASS: " if cond else "FAIL: ") + name)
    if not cond:
        fails.append(name)


class R:
    def __init__(self, d): self.data = d


class Q:
    def __init__(self, db, name):
        self.db, self.name, self.t = db, name, db.setdefault(name, [])
        self.f, self.rng, self.up, self.kw = [], None, None, {}
    def select(self, *_a, **_k): return self
    def eq(self, k, v): self.f.append(lambda x: x.get(k) == v); return self
    def gte(self, k, v): self.f.append(lambda x: x.get(k) >= v); return self
    def lte(self, k, v): self.f.append(lambda x: x.get(k) <= v); return self
    def order(self, *_a, **_k): return self
    def range(self, a, b): self.rng = (a, b); return self
    def upsert(self, rows, **kw): self.up, self.kw = rows, kw; return self
    def execute(self):
        if self.up is not None:
            assert self.name == "bt_dataset", "只能寫私有暫存"
            assert self.kw.get("ignore_duplicates") is True and self.kw.get("on_conflict") == "set_name,part", "不得覆蓋"
            have = {(r["set_name"], r["part"]) for r in self.t}
            self.t.extend(dict(r) for r in self.up if (r["set_name"], r["part"]) not in have)
            return R([])
        rows = [x for x in self.t if all(f(x) for f in self.f)]
        return R(rows[self.rng[0]: self.rng[1] + 1] if self.rng else rows)


class SB:
    def __init__(self, db): self.db = db
    def table(self, n): return Q(self.db, n)


START, END = "2026-12-14", "2026-12-22"
HAVE = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"]   # 已有（人工 CSV）
MISS = ["2026-12-21", "2026-12-22"]


def raw(sym, date, f=5000_000, t=-2000_000, ds=300_000, dh=700_000, names=None):
    base = [("Foreign_Investor", f), ("Foreign_Dealer_Self", 9000), ("Investment_Trust", t),
            ("Dealer_self", ds), ("Dealer_Hedging", dh)]
    return [{"date": date, "stock_id": sym, "name": n, "buy": max(v, 0) + 1000, "sell": max(-v, 0) + 1000}
            for n, v in base if names is None or n in names]


def have_row(sym, d, f=5000, t=-2000, dl=1000):
    return {"date": d, "symbol": sym, "foreign_buy": f, "trust_buy": t, "dealer_buy": dl}


def db(symbols=("1101", "1102"), existing=None):
    return {"bt_dataset": [{"set_name": ih.CONTROL_SET, "part": 0, "payload": "",
                            "meta": {"start": START, "end": END, "dates": MISS, "symbols": list(symbols)}}],
            "inst_holding": existing if existing is not None else [have_row(s, d) for s in symbols for d in HAVE]}


def http(over=None, status=200, calls=None):
    def get(sym, start, end):
        if calls is not None:
            calls.append((sym, start, end))
        if status != 200:
            return status, None
        if over and sym in over:
            return 200, over[sym]
        return 200, [r for d in HAVE + MISS for r in raw(sym, d)]
    return get


def staged(d):
    return {r["meta"]["symbol"]: r["meta"] for r in d["bt_dataset"] if r["set_name"] == ih.SET_PREFIX + END}


nosleep = lambda _s: None
# 乾跑
d, calls = db(("1101", "1102", "1103", "1104")), []
r = ih.run(SB(d), http(calls=calls), sleep=nosleep, sample=2)
check("乾跑預設：不寫、只抽 2 次", r["status"] == "dry" and not staged(d) and len(calls) == 2)
check("乾跑回報交叉驗證：重疊 10 日、不一致 0", r["overlap"] == 10 and r["mismatch"] == 0 and r["new_rows"] == 4)
# 寫入
d, calls = db(), []
r = ih.run(SB(d), http(calls=calls), dry=False, sleep=nosleep)
s = staged(d)
check("寫入暫存 2 檔、inst_holding 不動", r["status"] == "complete" and sorted(s) == ["1101", "1102"] and len(d["inst_holding"]) == 10)
check("一檔一次請求、區間＝start～end", len(calls) == 2 and calls[0][1:] == (START, END))
check("只收缺的日期；單位股→張；自營＝自行＋避險", s["1101"]["rows"] == {m: [5000, -2000, 1000] for m in MISS}
      and s["1101"]["state"] == "ok" and s["1101"]["overlap"] == 5)
check("既有列相同時不產生修正列", s["1101"]["fix"] == {})
# 續跑
calls = []
r = ih.run(SB(d), http(calls=calls), dry=False, sleep=nosleep)
check("續跑不重抓", r["status"] == "complete" and not calls and r["targets"] == 0)
# 既有 dealer＝foreign（CSV 匯入錯欄）→ 另列修正值，不擋下補缺
d = db(("1101",), [have_row("1101", x, dl=5000) for x in HAVE])
r = ih.run(SB(d), http(), dry=False, sleep=nosleep)
m = staged(d)["1101"]
check("自營商不符只計數＋列修正值，狀態仍 ok", m["state"] == "ok" and r["dealer_mismatch"] == 5
      and m["fix"] == {x: [5000, -2000, 1000] for x in HAVE})
# 外資不符 → mismatch，不得升正式
d = db(("1101",), [have_row("1101", x, f=1) for x in HAVE])
r = ih.run(SB(d), http(), dry=False, sleep=nosleep)
check("外資/投信對不上：state=mismatch", staged(d)["1101"]["state"] == "mismatch" and r["mismatch"] == 5 and r["flagged"] == 1)
# 沒有可比對的既有列
d = db(("1101",), [])
ih.run(SB(d), http(), dry=False, sleep=nosleep)
check("無既有列可驗：state=unverified", staged(d)["1101"]["state"] == "unverified")
# 某日缺投信列 → 該日不補（不得代 0）
d = db(("1101",))
rows = [r_ for x in HAVE for r_ in raw("1101", x)] + raw("1101", MISS[0]) + raw("1101", MISS[1], names={"Foreign_Investor"})
r = ih.run(SB(d), http(over={"1101": rows}), dry=False, sleep=nosleep)
check("法人別不齊的日期不補、不代 0", list(staged(d)["1101"]["rows"]) == [MISS[0]] and r["incomplete"] == 1)
# 來源空、代號錯
d = db()
r = ih.run(SB(d), http(over={"1101": [], "1102": raw("9999", MISS[0])}), dry=False, sleep=nosleep)
s = staged(d)
check("空回應：記 no_data（不重抓）；代號不符：不入暫存", s["1101"]["state"] == "no_data" and s["1101"]["rows"] == {}
      and "1102" not in s and r["bad"] == 1 and r["missing"] == 1)
# 分批、被拒、傳輸
d, calls = db(("1101", "1102", "1103")), []
r = ih.run(SB(d), http(calls=calls), dry=False, sleep=nosleep, max_requests=2)
check("分批：剩 1", r["status"] == "partial" and r["remaining"] == 1 and len(calls) == 2)
for code in (400, 402, 403, 429):
    d, calls = db(), []
    r = ih.run(SB(d), http(status=code, calls=calls), dry=False, sleep=nosleep)
    check(f"HTTP {code}：立即停", r["status"] == f"stopped_http_{code}" and len(calls) == 1 and not staged(d))


def flaky(*_a):
    raise TimeoutError("x")


r = ih.run(SB(db()), flaky, dry=False, sleep=nosleep)
check("傳輸錯誤：重試 2 次後停", r["status"] == "stopped_transport" and r["requests"] == 3)
check("缺控制列：拒絕", ih.run(SB({}), http(), sleep=nosleep)["status"] == "no_control")
check("公開摘要只有狀態與數量", all(k == "status" or isinstance(v, int) for k, v in r.items()))



# 暫時性資料庫錯誤（例如 500）：有限重試
def flaky_db(table, fail_times, op):
    class FQ(Q):
        def execute(self):
            is_op = (self.up is not None) == (op == "write")
            if self.name == table and is_op and left[0] > 0 and (op == "write" or self.f):
                left[0] -= 1
                raise RuntimeError("500")
            return super().execute()

    class FSB(SB):
        def table(self, n): return FQ(self.db, n)

    left = [fail_times]
    return FSB


d, slept = db(), []
r = ih.run(flaky_db("inst_holding", 2, "read")(d), http(), dry=False, sleep=slept.append)
check("讀既有列失敗 2 次後成功", r["status"] == "complete" and sorted(staged(d)) == ["1101", "1102"])
d = db()
r = ih.run(flaky_db("bt_dataset", 1, "write")(d), http(), dry=False, sleep=nosleep)
check("寫暫存失敗 1 次後成功", r["status"] == "complete" and r["written"] == 2 and len(staged(d)) == 2)
d, calls = db(), []


class Dead(Q):
    def execute(self):
        if self.name == "inst_holding" and any(f({"symbol": "1102"}) for f in self.f[:1]):
            calls.append(1)
            raise RuntimeError("500")
        return super().execute()


class DeadSB(SB):
    def table(self, n): return Dead(self.db, n)


r = ih.run(DeadSB(d), http(), dry=False, sleep=nosleep)
check("持續失敗：有限次後停、已抓到的仍寫入暫存", r["status"] == "stopped_db" and len(calls) == 1 + ih.DB_RETRIES
      and sorted(staged(d)) == ["1101"] and r["written"] == 1)

here = os.path.dirname(os.path.abspath(__file__))
yml = open(os.path.join(here, ".github/workflows/system_scheduler.yml"), encoding="utf-8").read()
src = open(os.path.join(here, "system_scheduler.py"), encoding="utf-8").read()
check("yml：stage 列在選單", "- inst_hist_fetch" in yml)
check("scheduler：choices 與分派", src.count('"inst_hist_fetch"') >= 2 and "def stage_inst_hist_fetch" in src)

if fails:
    print(f"FAILED {len(fails)}")
    sys.exit(1)
print("ALL PASS")
