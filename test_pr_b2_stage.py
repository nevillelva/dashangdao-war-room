# -*- coding: utf-8 -*-
"""PR-B2：fail-closed 路徑強化（開關開啟時）。
M1：讀取現有 pending 失敗 → 不崩潰，判 unknown（OPEN_PENDING_READ_FAILED），照常計數、告警，且出場/成交照常。
M3：本晚實際使用的參數（_bt_cfg，fail-open 讀取）與嚴格讀取的設定不一致 → 判 unknown（CONFIG_INCONSISTENT），不建新單。
"""
import ast, json, os
import pandas as pd
import test_bt_nightly as T

SRC = open("system_scheduler.py", encoding="utf-8").read()
_fn = [n for n in ast.parse(SRC).body if isinstance(n, ast.FunctionDef) and n.name == "bt_parse_marker"]
exec(compile(ast.Module(_fn, []), "s", "exec"), T.ns)
T.ns["_bt_run_id"] = lambda: os.environ.get("GITHUB_RUN_ID") or "local"
T.ns["_bt_recent_runlog"] = lambda sb, stage, sd: [{"gate_status": r[3], "note": r[4]} for r in T.RUNLOG if r[0] == stage]
T.ns["_tg_send_telegram"] = lambda t: (T.TG.append(t) or True, "")
_REAL_GET = T.ns["get_config"]

FAILS = []
def ck(n, c, x=""):
    if not c:
        FAILS.append(n); print("FAIL", n, x)
    else:
        print("ok  ", n)

FAIL_PEND = [False]
PEND_MODE = ["raise"]


INSERTS = []          # 每次 system_portfolio.insert(...).execute() 寫入的列（新單寫入路徑的唯一出口）


class Q(T.FakeQuery):
    def insert(self, rows):
        if self.t == "system_portfolio":
            self._ins_rows = rows if isinstance(rows, list) else [rows]
        return super().insert(rows)

    def select(self, *a, **k):
        if FAIL_PEND[0] and self.t == "system_portfolio" and a and a[0] == "symbol,entry_date,strategy_tag":
            self._boom = True
        return super().select(*a, **k)

    def execute(self):
        if getattr(self, "_boom", False):
            if PEND_MODE[0] == "none":
                return type("R", (), {"data": None})()      # 回傳格式異常：data=None（不是空 list）
            raise RuntimeError("pending read failed")
        if getattr(self, "_ins_rows", None) is not None:
            INSERTS.append([dict(r) for r in self._ins_rows])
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


def reset(cfg=None):
    T.CONFIG.clear(); T.TG.clear(); T.RUNLOG.clear()
    T.CONFIG["bt_strategy_config"] = json.dumps(cfg or BASE)
    T.CONFIG["sector_map_v1"] = SMAP
    os.environ["BT_RISK_FAIL_CLOSED"] = "1"
    FAIL_PEND[0] = False
    T.ns["get_config"] = _REAL_GET
    return SB()


def night(sb, day, run_id="r1"):
    os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"] = run_id, "1"
    T.CUR[0] = T.datetime(day.year, day.month, day.day, 22, 30, tzinfo=T.TZ)
    T.PRICES.clear(); T.PRICES.update({s: d[d.index <= day] for s, d in full.items()})
    return T.stage_bt_nightly(sb, name_map={s: f"測試{s}" for s in full})


def pend(sb, day=None):
    return [x for x in sb.db.get("system_portfolio", []) if x["status"] == "pending"
            and (day is None or str(x["entry_date"])[:10] == str(day)[:10])]


def backup(code):
    return [r for r in T.RUNLOG if r[0] == "bt_nightly_backup" and r[3] == "blocked_unknown" and code in r[4]]


def done():
    return [r for r in T.RUNLOG if r[0] == "bt_nightly" and r[3] in ("normal", "gated")]


# ---------- M1：讀取現有 pending 失敗
sb = reset(); night(sb, S)                      # S 夜正常掛單
n0 = len(pend(sb)); ck("M1 前置：S 夜有掛單", n0 >= 1)
day2 = S + pd.offsets.BDay(1)
T.RUNLOG.clear(); T.TG.clear(); FAIL_PEND[0] = True
try:
    night(sb, day2, run_id="m1a"); crashed = None
except Exception as e:   # noqa: BLE001
    crashed = type(e).__name__
ck("M1a 不崩潰", crashed is None, crashed)
ck("M1b 不建新單", not pend(sb, day2))
ck("M1c 寫 blocked_unknown（OPEN_PENDING_READ_FAILED）", backup("OPEN_PENDING_READ_FAILED"), T.RUNLOG[-2:])
ck("M1d 不寫完成列", not done())
ck("M1e 發一次 unknown 告警", len([m for m in T.TG if "風險控制無法判定" in m]) == 1, T.TG)
ck("M1f 出場/成交照常（S 夜掛單已成交）", any(x["status"] == "holding" for x in sb.db["system_portfolio"]))
for i in (2, 3, 4):
    try:
        night(sb, day2, run_id=f"m1{i}")
    except Exception:   # noqa: BLE001
        pass
_blk = [r for r in T.RUNLOG if r[0] == "bt_nightly_backup" and r[3] == "blocked_unknown"]
_exh = [r for r in T.RUNLOG if r[0] == "bt_nightly" and r[3] == "unknown_exhausted"]
ck("M1g 補派計數精確：blocked_unknown 4 列、unknown_exhausted 恰 1 列", len(_blk) == 4 and len(_exh) == 1, (len(_blk), len(_exh)))
ck("M1h 用盡告警恰 1 則", len([m for m in T.TG if "自動補派已達上限" in m]) == 1)

# ---------- M1-None：pending 讀取回傳 data=None（PR #18 第二輪）
sb = reset(); night(sb, S)
ck("M1N 前置：S 夜有掛單", len(pend(sb)) >= 1)
T.RUNLOG.clear(); T.TG.clear(); FAIL_PEND[0] = True; PEND_MODE[0] = "none"
try:
    night(sb, day2, run_id="m1n"); crashed = None
except Exception as e:   # noqa: BLE001
    crashed = type(e).__name__
ck("M1N-a 不崩潰", crashed is None, crashed)
ck("M1N-b 不建新單", not pend(sb, day2), len(pend(sb, day2)))
ck("M1N-c 寫 blocked_unknown（OPEN_PENDING_READ_FAILED）", backup("OPEN_PENDING_READ_FAILED"), T.RUNLOG[-2:])
ck("M1N-d 不寫正常完成列", not done())
ck("M1N-e 發一次 unknown 告警", len([m for m in T.TG if "風險控制無法判定" in m]) == 1, T.TG)
ck("M1N-f 出場/成交照常（S 夜掛單已成交）", any(x["status"] == "holding" for x in sb.db["system_portfolio"]))
PEND_MODE[0] = "raise"

# ---------- 第三輪：確定性擋單（同一晚、同一批候選；對照組先證明「本來一定會建新單」）
# 對照組：pending 讀取正常 → 必須建立新單，記下被選中的候選標的
sb = reset(); INSERTS.clear(); night(sb, S, run_id="ctl")
ctl_calls = len(INSERTS)
ctl_rows = [r for call in INSERTS for r in call]
ctl_syms = sorted({str(r["symbol"]) for r in ctl_rows})
ck("D0 對照：同一晚 pending 讀取正常 → 新單寫入呼叫 ≥1、建立新單 ≥1", ctl_calls >= 1 and len(ctl_syms) >= 1,
   (len(INSERTS), ctl_syms))
ck("D0b 對照：寫正常完成列、無 blocked_unknown", done() and not backup("OPEN_PENDING_READ_FAILED"))
# 實驗組：同一晚、同一批候選，pending 讀取回傳 data=None
sb = reset(); INSERTS.clear(); FAIL_PEND[0] = True; PEND_MODE[0] = "none"
try:
    night(sb, S, run_id="exp"); crashed = None
except Exception as e:   # noqa: BLE001
    crashed = type(e).__name__
exp_rows = [r for call in INSERTS for r in call]
print(f"     新單寫入：對照組 insert 呼叫 {ctl_calls} 次、{len(ctl_rows)} 列（{','.join(ctl_syms)}）／實驗組 insert 呼叫 {len(INSERTS)} 次、{len(exp_rows)} 列")
ck("D1 不崩潰", crashed is None, crashed)
ck("D2 新單寫入呼叫次數 = 0", len(INSERTS) == 0, len(INSERTS))
ck("D3 對照組選中的候選標的皆未建立新單", not ({str(x["symbol"]) for x in pend(sb)} & set(ctl_syms)), [x["symbol"] for x in pend(sb)])
ck("D4 資料表中沒有任何 pending", not pend(sb))
ck("D5 寫 blocked_unknown，reason 為 OPEN_PENDING_READ_FAILED", backup("OPEN_PENDING_READ_FAILED"), T.RUNLOG[-2:])
ck("D6 沒有正常完成紀錄", not done())
ck("D7 unknown 告警恰 1 則", len([m for m in T.TG if "風險控制無法判定" in m]) == 1, T.TG)
PEND_MODE[0] = "raise"; FAIL_PEND[0] = False
# 實驗組恢復正常讀取，再跑同一晚 → 必須能建立相同候選的新單（證明擋單原因只是讀取失敗）
INSERTS.clear(); night(sb, S, run_id="exp-recover")
ck("D8 恢復正常讀取 → 相同候選建立新單", sorted({str(r["symbol"]) for c in INSERTS for r in c}) == ctl_syms,
   sorted({str(r["symbol"]) for c in INSERTS for r in c}))

# ---------- M3：參數來源不一致
STRICT = dict(BASE, sector_cap=1, max_new_per_day=1)
sb = reset(STRICT)
_calls = {"n": 0}
def flaky_get(sb_, k, d):
    if k == "bt_strategy_config":          # 第一次（_bt_cfg）讀取暫時失敗 → 回傳預設
        _calls["n"] += 1
        return d
    return _REAL_GET(sb_, k, d)
T.ns["get_config"] = flaky_get
night(sb, S)
ck("M3a 前置：確實走到 fail-open 讀取", _calls["n"] >= 1)
ck("M3b 不建新單", not pend(sb), len(pend(sb)))
ck("M3c 寫 blocked_unknown（CONFIG_INCONSISTENT）", backup("CONFIG_INCONSISTENT"), T.RUNLOG[-2:])
ck("M3d 不寫完成列", not done())

# 對照：參數一致時正常
sb = reset(STRICT); night(sb, S)
ck("M3e 對照：參數一致 → 正常掛單＋完成列", pend(sb) and done() and not backup("CONFIG_INCONSISTENT"))
# 對照：設定鍵不存在（兩邊都是預設）→ 正常
sb = reset(); T.CONFIG.pop("bt_strategy_config"); T.CONFIG["bt_strategy_config"] = ""
night(sb, S)
ck("M3f 對照：設定為空（兩邊皆預設）→ 不誤判不一致", not backup("CONFIG_INCONSISTENT"))

os.environ.pop("BT_RISK_FAIL_CLOSED", None)
print(f"\nPR-B2 stage：失敗 {len(FAILS)}")
raise SystemExit(1 if FAILS else 0)
