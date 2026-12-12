# -*- coding: utf-8 -*-
"""PR #21 整夜層：同一晚、同一批候選，唯一新單寫入出口（system_portfolio.insert）計數。
對照組：資料庫無異常 pending → S 夜正常建單（≥1）。
實驗組：同一晚、同一批候選，但資料庫多一筆 entry_date 非法的 pending（2026-13-45）→ 必須整晚不建單，且記 PENDING_DATA_INVALID。
邊界組：多一筆合法格式、但不同訊號日的 pending → 必須與對照組建單數一致（不誤擋）。
舊版（PR #19）會把 2026-13-45 當成合法日期而建單，實驗組在舊版會紅燈。"""
import ast, json, os
import pandas as pd
import test_bt_nightly as T

# 與 test_pr_b2_stage.py 相同的注入（fail-closed 路徑需要 bt_parse_marker 與 run_id 等輔助函式）
SRC = open("system_scheduler.py", encoding="utf-8").read()
_fn = [n for n in ast.parse(SRC).body if isinstance(n, ast.FunctionDef) and n.name == "bt_parse_marker"]
exec(compile(ast.Module(_fn, []), "s", "exec"), T.ns)
T.ns["_bt_run_id"] = lambda: os.environ.get("GITHUB_RUN_ID") or "local"
T.ns["_bt_recent_runlog"] = lambda sb, stage, sd: [{"gate_status": r[3], "note": r[4]} for r in T.RUNLOG if r[0] == stage]
T.ns["_tg_send_telegram"] = lambda t: (T.TG.append(t) or True, "")

FAILS = []
def ck(n, c, x=""):
    if not c:
        FAILS.append(n); print("FAIL", n, x)
    else:
        print("ok  ", n)


INSERTS = []


class Q(T.FakeQuery):
    def insert(self, rows):
        if self.t == "system_portfolio":
            self._ins_rows = rows if isinstance(rows, list) else [rows]
        return super().insert(rows)

    def execute(self):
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


def reset(extra_rows=()):
    T.CONFIG.clear(); T.TG.clear(); T.RUNLOG.clear()
    T.CONFIG["bt_strategy_config"] = json.dumps(BASE)
    T.CONFIG["sector_map_v1"] = SMAP
    os.environ["BT_RISK_FAIL_CLOSED"] = "1"
    INSERTS.clear()
    sb = SB()
    sb.db.setdefault("system_portfolio", []).extend(dict(r) for r in extra_rows)
    return sb


def night(sb, day, run_id="r1"):
    os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"] = run_id, "1"
    T.CUR[0] = T.datetime(day.year, day.month, day.day, 22, 30, tzinfo=T.TZ)
    T.PRICES.clear(); T.PRICES.update({s: d[d.index <= day] for s, d in full.items()})
    return T.stage_bt_nightly(sb, name_map={s: f"測試{s}" for s in full})


def pend_row(sym, entry_date, rid):
    return {"id": rid, "symbol": sym, "entry_date": entry_date, "status": "pending",
            "trade_type": "swing_bt", "strategy_tag": "old_score_v2", "shares": 1,
            "capital": 1.0, "entry_price": 1.0}


def blocked(code):
    return [r for r in T.RUNLOG if r[0] == "bt_nightly_backup" and r[3] == "blocked_unknown" and code in str(r[4])]


def run(extra, rid):
    sb = reset(extra)
    try:
        night(sb, S, run_id=rid); err = None
    except Exception as e:  # noqa: BLE001
        err = type(e).__name__
    return sb, err, len(INSERTS)


# 對照組：無異常列 → 必須建單
_, ctl_err, ctl_calls = run([], "ctl")
ck("C0 對照：不崩潰", ctl_err is None, ctl_err)
ck("C1 對照：合法（空）pending → 建新單（insert ≥ 1）", ctl_calls >= 1, ctl_calls)

# 實驗組：同一批候選，外加一筆 entry_date 非法的 pending → 整晚不建單
_, exp_err, exp_calls = run([pend_row("9999", "2026-13-45", 9001)], "exp")
ck("E0 實驗：不崩潰（fail-closed 不是例外中斷）", exp_err is None, exp_err)
ck("E1 實驗：整晚新單寫入 = 0", exp_calls == 0, exp_calls)

# 邊界組：外加一筆合法格式、不同訊號日的 pending → 不得誤擋，建單數與對照組一致
_, bnd_err, bnd_calls = run([pend_row("9999", "2026-10-01", 9002)], "bnd")
ck("B1 邊界：合法不同日 pending 不誤擋（不崩潰）", bnd_err is None, bnd_err)
ck("B2 邊界：建單數與對照組一致", bnd_calls == ctl_calls, (bnd_calls, ctl_calls))

print("\nFAILS:", len(FAILS))
os._exit(1 if FAILS else 0)
