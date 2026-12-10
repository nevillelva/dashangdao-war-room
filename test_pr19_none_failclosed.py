# -*- coding: utf-8 -*-
"""PR #19：eval_cooldown、dedupe_pending 的 None fail-open 修正（只影響 BT_RISK_FAIL_CLOSED=1 的路徑）。
原則：成功讀取且為空、成功讀取且有資料、讀取失敗（結果未知）三者必須區分；第三種不得被當成第一種。
單元層：直接呼叫 risk_gate。整夜層：同一晚、同一批候選，攔截唯一新單寫入出口（system_portfolio.insert）。"""
import ast, json, os
from datetime import datetime
import pandas as pd
import risk_gate as rg
import test_bt_nightly as T

FAILS = []
def ck(n, c, x=""):
    if not c:
        FAILS.append(n); print("FAIL", n, x)
    else:
        print("ok  ", n)


# ======================================================== 單元層
class R:
    def __init__(self, d): self.data = d


class UQ:
    """最小假查詢：mode = rows（回傳 rows）／none／value（回傳任意值）／raise。"""
    def __init__(self, mode, val): self.mode, self.val = mode, val
    def select(self, *a): return self
    def eq(self, *a): return self
    def gte(self, *a): return self
    def execute(self):
        if self.mode == "raise": raise RuntimeError("db down")
        return R(self.val)


class USB:
    def __init__(self, mode, val=None): self.mode, self.val = mode, val
    def table(self, _t): return UQ(self.mode, self.val)


CFG = {"cooldown_days": 10}
D = datetime(2026, 12, 9)
OK_ROWS = [{"symbol": "2330", "entry_date": "2026-12-08"}]

# eval_cooldown
g, rec = rg.eval_cooldown(USB("rows", []), CFG, D, "swing_bt")
ck("CD1 正常空 list → ok、空集合", g["status"] == "ok" and rec == set())
g, rec = rg.eval_cooldown(USB("rows", OK_ROWS), CFG, D, "swing_bt")
ck("CD2 正常非空 list → ok、{2330}", g["status"] == "ok" and rec == {"2330"})
g, rec = rg.eval_cooldown(USB("none"), CFG, D, "swing_bt")
ck("CD3 data=None → unknown（不得當成空清單）", g["status"] == "unknown" and g["reason_code"] == "COOLDOWN_DATA_INVALID", g)
g, rec = rg.eval_cooldown(USB("raise"), CFG, D, "swing_bt")
ck("CD4 查詢例外 → unknown（COOLDOWN_READ_FAILED）", g["status"] == "unknown" and g["reason_code"] == "COOLDOWN_READ_FAILED")
for lbl, v in [("data={}", {}), ("data=字串", "x"), ("元素非 dict", [OK_ROWS[0], 1]), ("缺 symbol", [{"entry_date": "2026-12-08"}])]:
    g, _ = rg.eval_cooldown(USB("rows", v), CFG, D, "swing_bt")
    ck(f"CD5 {lbl} → unknown（COOLDOWN_DATA_INVALID）", g["status"] == "unknown" and g["reason_code"] == "COOLDOWN_DATA_INVALID", g)

# dedupe_pending
INS = [{"symbol": "2330"}, {"symbol": "2317"}]
ck("DD1 正常空 list → 全部保留", rg.dedupe_pending(USB("rows", []), "swing_bt", INS, "2026-12-08") == INS)
ck("DD2 正常非空 list → 去掉同訊號日已存在的 2330",
   [r["symbol"] for r in rg.dedupe_pending(USB("rows", OK_ROWS), "swing_bt", INS, "2026-12-08")] == ["2317"])
ck("DD2b 不同訊號日不擋", len(rg.dedupe_pending(USB("rows", OK_ROWS), "swing_bt", INS, "2026-12-09")) == 2)
for lbl, sb_ in [("data=None", USB("none")), ("查詢例外", USB("raise")), ("data={}", USB("rows", {})),
                 ("data=字串", USB("rows", "x")), ("元素非 dict", USB("rows", [OK_ROWS[0], 1])),
                 ("缺 symbol", USB("rows", [{"entry_date": "2026-12-08"}]))]:
    try:
        rg.dedupe_pending(sb_, "swing_bt", INS, "2026-12-08"); raised = False
    except Exception:  # noqa: BLE001
        raised = True
    ck(f"DD3 {lbl} → 丟例外（呼叫端 fail-closed 不建單），不得回傳原清單", raised)
try:
    rg.dedupe_pending(USB("none"), "swing_bt", INS, "2026-12-08")
except Exception as e:  # noqa: BLE001
    ck("DD3b data=None → PendingDataInvalid（與查詢例外可區分）", isinstance(e, rg.PendingDataInvalid))
try:
    rg.dedupe_pending(USB("raise"), "swing_bt", INS, "2026-12-08")
except Exception as e:  # noqa: BLE001
    ck("DD3c 查詢例外 → 非 PendingDataInvalid（記為 DB_READ_FAILED）", not isinstance(e, rg.PendingDataInvalid))
# GPT 第三方審查：entry_date 無效時同標的可能被當成「尚未存在」而重複建單 → 必須 fail-closed
for lbl, ed in [("entry_date=None", None), ("entry_date 空字串", ""), ("entry_date 格式錯誤", "12/08/2026"),
                ("entry_date 非日期字串", "abc"), ("entry_date 數字", 20261208)]:
    try:
        rg.dedupe_pending(USB("rows", [{"symbol": "2330", "entry_date": ed}]), "swing_bt", INS, "2026-12-08"); raised = False
    except rg.PendingDataInvalid:
        raised = True
    except Exception:  # noqa: BLE001
        raised = False
    ck(f"DD5 同標的 {lbl} → PendingDataInvalid（不得當成不存在而重建）", raised)
ck("DD6 entry_date 含時間仍視為有效", [r["symbol"] for r in rg.dedupe_pending(
    USB("rows", [{"symbol": "2330", "entry_date": "2026-12-08T00:00:00"}]), "swing_bt", INS, "2026-12-08")] == ["2317"])
ck("DD4 沒有要建的單時不讀取（維持既有行為）", rg.dedupe_pending(USB("raise"), "swing_bt", [], "2026-12-08") == [])

# ======================================================== 整夜層
SRC = open("system_scheduler.py", encoding="utf-8").read()
_fn = [n for n in ast.parse(SRC).body if isinstance(n, ast.FunctionDef) and n.name == "bt_parse_marker"]
exec(compile(ast.Module(_fn, []), "s", "exec"), T.ns)
T.ns["_bt_run_id"] = lambda: os.environ.get("GITHUB_RUN_ID") or "local"
T.ns["_bt_recent_runlog"] = lambda sb, stage, sd: [{"gate_status": r[3], "note": r[4]} for r in T.RUNLOG if r[0] == stage]
T.ns["_tg_send_telegram"] = lambda t: (T.TG.append(t) or True, "")

INJECT = {"target": None}     # "cooldown" 或 "dedupe"：讓該查詢回傳 data=None
INSERTS = []


class Q(T.FakeQuery):
    def select(self, *a, **k):
        self._cols = a[0] if a else ""
        self._gte, self._pending = False, False
        return super().select(*a, **k)

    def gte(self, k, v):
        self._gte = True
        return super().gte(k, v)

    def eq(self, k, v):
        if (k, v) == ("status", "pending"):
            self._pending = True
        return super().eq(k, v)

    def insert(self, rows):
        if self.t == "system_portfolio":
            self._ins = rows if isinstance(rows, list) else [rows]
        return super().insert(rows)

    def _kind(self):
        if self.t != "system_portfolio" or getattr(self, "_cols", None) != "symbol,entry_date":
            return None
        if self._gte and not self._pending:
            return "cooldown"
        if self._pending and not self._gte:
            return "dedupe"
        return None

    def execute(self):
        if self.op == "select" and INJECT["target"] and self._kind() == INJECT["target"]:
            return type("R", (), {"data": None})()
        if getattr(self, "_ins", None) is not None:
            INSERTS.append([dict(r) for r in self._ins])
        return super().execute()


class SB(T.FakeSB):
    def table(self, name):
        if name == "system_config":
            self.db["system_config"] = [{"config_key": k, "config_value": v} for k, v in T.CONFIG.items()]
        return Q(self.db, name)


S = pd.Timestamp("2026-10-02")
full = T.build_world(S)
T.UNIVERSE[:] = sorted(full)
BASE = {"max_new_per_day": 10, "k_slots": 20, "sector_gate": "off", "regime_gate": "off"}
SMAP = json.dumps({"map": {s: f"族群{i}" for i, s in enumerate(sorted(full))}})


def run(target=None, switch="1"):
    T.CONFIG.clear(); T.TG.clear(); T.RUNLOG.clear(); INSERTS.clear()
    T.CONFIG["bt_strategy_config"] = json.dumps(BASE); T.CONFIG["sector_map_v1"] = SMAP
    if switch is None: os.environ.pop("BT_RISK_FAIL_CLOSED", None)
    else: os.environ["BT_RISK_FAIL_CLOSED"] = switch
    INJECT["target"] = target
    os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"] = f"r-{target}-{switch}", "1"
    T.CUR[0] = T.datetime(S.year, S.month, S.day, 22, 30, tzinfo=T.TZ)
    T.PRICES.clear(); T.PRICES.update({s: d[d.index <= S] for s, d in full.items()})
    sb = SB()
    try:
        T.stage_bt_nightly(sb, name_map={s: f"測試{s}" for s in full}); crashed = None
    except Exception as e:  # noqa: BLE001
        crashed = type(e).__name__
    INJECT["target"] = None
    rows = [r for c in INSERTS for r in c]
    return {"sb": sb, "crashed": crashed, "calls": len(INSERTS), "syms": sorted({str(r["symbol"]) for r in rows}),
            "blocked": [r for r in T.RUNLOG if r[0] == "bt_nightly_backup" and r[3] == "blocked_unknown"],
            "done": [r for r in T.RUNLOG if r[0] == "bt_nightly" and r[3] in ("normal", "gated")],
            "alerts": [m for m in T.TG if "風險控制無法判定" in m]}


ctl = run()
print(f"     對照組：insert 呼叫 {ctl['calls']} 次、建立 {len(ctl['syms'])} 檔（{','.join(ctl['syms'])}）")
ck("N0 對照（讀取正常）：本晚確有新單", ctl["calls"] >= 1 and ctl["syms"] and ctl["done"] and not ctl["blocked"])

for target, code in [("cooldown", "cooldown_unknown(COOLDOWN_DATA_INVALID)"), ("dedupe", "pending_dedupe_unknown(PENDING_DATA_INVALID)")]:
    r = run(target)
    print(f"     {target} data=None：insert 呼叫 {r['calls']} 次、{len(r['syms'])} 檔")
    ck(f"N1[{target}] 不崩潰", r["crashed"] is None, r["crashed"])
    ck(f"N2[{target}] 新單寫入呼叫 = 0", r["calls"] == 0, r["calls"])
    ck(f"N3[{target}] 對照組的候選皆未建單", not (set(r["syms"]) & set(ctl["syms"])))
    ck(f"N4[{target}] blocked_unknown 含 {code}", any(code in b[4] for b in r["blocked"]), [b[4][-120:] for b in r["blocked"]])
    ck(f"N5[{target}] 無正常完成列", not r["done"])
    ck(f"N6[{target}] unknown 告警恰 1 則", len(r["alerts"]) == 1, len(r["alerts"]))

# 開關關閉：既有行為不變（注入不會被讀到，因為兩個函式只在開關開啟時呼叫）
off = run("cooldown", switch=None)
ck("N7 開關關閉：行為同對照組（建立相同新單）", off["syms"] == ctl["syms"] and off["done"], off["syms"])

os.environ.pop("BT_RISK_FAIL_CLOSED", None)
print(f"\nPR #19：失敗 {len(FAILS)}")
raise SystemExit(1 if FAILS else 0)
