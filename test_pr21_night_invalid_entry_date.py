# -*- coding: utf-8 -*-
"""PR #21 整夜層（第三輪強化）：同一晚、同一批候選，唯一新單寫入出口（system_portfolio.insert）。
情境：
  對照組 C：無異常 pending → 必須建單（8 筆，標的、價格、股數、進場日、規則一致）。
  實驗組 E：同一批候選，外加一筆 entry_date 非法（2026-13-45）的 pending → 整晚 0 建單；
            恰好 1 筆 bt_nightly_backup/blocked_unknown 且原因碼為 PENDING_DATA_INVALID；
            無 bt_nightly 完成列。
  邊界組 B：外加一筆合法格式、不同訊號日的 pending → 建單數、標的、必要欄位與對照組完全一致。
  逾時組 T：去重讀取拋 TimeoutError → 0 建單；恰好 1 筆 DB_READ_FAILED；無完成列。
每個情境的斷言都在下一次 reset 之前執行（先擷取 RUNLOG／INSERTS 快照，再斷言）。
舊版（PR #19）會把 2026-13-45 當成合法日期而建單，實驗組在舊版會紅燈。
原因碼被換成 WRONG_REASON 時，實驗組的原因碼斷言必須紅燈。"""
import ast, json, os
import pandas as pd
import test_bt_nightly as T
import risk_gate as _rg

# 與 test_pr_b2_stage.py 相同的注入（fail-closed 路徑需要 bt_parse_marker 與 run_id 等輔助函式）
SRC = open("system_scheduler.py", encoding="utf-8").read()
_fn = [n for n in ast.parse(SRC).body if isinstance(n, ast.FunctionDef) and n.name == "bt_parse_marker"]
exec(compile(ast.Module(_fn, []), "s", "exec"), T.ns)
T.ns["_bt_run_id"] = lambda: os.environ.get("GITHUB_RUN_ID") or "local"
T.ns["_bt_recent_runlog"] = lambda sb, stage, sd: [{"gate_status": r[3], "note": r[4]} for r in T.RUNLOG if r[0] == stage]
T.ns["_tg_send_telegram"] = lambda t: (T.TG.append(t) or True, "")
# 測試替身：營收動能不在本測試範圍（無 FinMind），以空訊號取代，消除既有 NameError
T.ns["_revenue_signals_for"] = lambda *a, **k: ([], {"mock": True})

FAILS = []
def ck(n, c, x=""):
    if not c:
        FAILS.append(n); print("FAIL", n, x)
    else:
        print("ok  ", n)


INSERTS = []
REQUIRED = ("symbol", "entry_date", "entry_price", "shares", "strategy_tag", "trade_type", "status")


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


def scenario(extra, rid, dedupe_override=None):
    """執行一晚並擷取快照（RUNLOG、INSERTS）。回傳 dict；呼叫端必須在下一次 reset 前完成斷言。"""
    sb = reset(extra)
    orig = _rg.dedupe_pending
    if dedupe_override is not None:
        _rg.dedupe_pending = dedupe_override
    err = None
    try:
        night(sb, S, run_id=rid)
    except Exception as e:  # noqa: BLE001
        err = type(e).__name__
    finally:
        _rg.dedupe_pending = orig
    rows = [dict(r) for batch in INSERTS for r in batch]
    return {"err": err, "log": list(T.RUNLOG), "rows": rows, "calls": len(INSERTS)}


def blocked_rows(log, code):
    """精確辨識：全部 bt_nightly_backup/blocked_unknown 列必須恰一筆，且解析後 kind==blocked、unknown_controls 完全等於 pending_dedupe_unknown(code)。"""
    rows = [r for r in log if r[0] == "bt_nightly_backup" and r[3] == "blocked_unknown"]
    if len(rows) != 1:
        return []
    m = T.ns["bt_parse_marker"](rows[0][4]) or {}
    ok = m.get("kind") == "blocked" and m.get("unknown_controls") == f"pending_dedupe_unknown({code})"
    return rows if ok else []


def completion_rows(log):
    return [r for r in log if r[0] == "bt_nightly" and r[3] in ("normal", "gated")]


def sym_fields(rows):
    """標的 → 必要欄位（用於比較）。"""
    return {str(r["symbol"]): tuple(r.get(k) for k in REQUIRED) for r in rows}


# ------------------------------------------------------------------ 對照組 C
C = scenario([], "ctl")
ck("C0 對照：不崩潰", C["err"] is None, C["err"])
ck("C1 對照：建單 8 筆（與候選一致）", len(C["rows"]) == 8, len(C["rows"]))
ck("C2 對照：必要欄位齊全", all(all(k in r and r[k] not in (None, "") for k in REQUIRED) for r in C["rows"]))
ck("C3 對照：恰一筆完成列", len(completion_rows(C["log"])) == 1, completion_rows(C["log"]))
C_FIELDS = sym_fields(C["rows"])
C_SYMS = sorted(C_FIELDS)

# ------------------------------------------------------------------ 實驗組 E（非法日期）
E = scenario([pend_row("9999", "2026-13-45", 9001)], "exp")
ck("E0 實驗：不崩潰（fail-closed 不是例外中斷）", E["err"] is None, E["err"])
ck("E1 實驗：整晚新單寫入 = 0", E["calls"] == 0 and len(E["rows"]) == 0, (E["calls"], len(E["rows"])))
eb = blocked_rows(E["log"], "PENDING_DATA_INVALID")
ck("E2 實驗：bt_nightly_backup/blocked_unknown 含 PENDING_DATA_INVALID 恰好一筆", len(eb) == 1,
   [r[4] for r in E["log"] if r[0] == "bt_nightly_backup"])
ck("E3 實驗：沒有錯誤寫入 bt_nightly 完成紀錄", completion_rows(E["log"]) == [], completion_rows(E["log"]))

# ------------------------------------------------------------------ 邊界組 B（合法、異日）
B = scenario([pend_row("9999", "2026-10-01", 9002)], "bnd")
ck("B0 邊界：不崩潰", B["err"] is None, B["err"])
ck("B1 邊界：建單筆數與對照組一致（8 筆）", len(B["rows"]) == len(C["rows"]) == 8, (len(B["rows"]), len(C["rows"])))
ck("B2 邊界：標的清單與對照組完全一致", sorted(sym_fields(B["rows"])) == C_SYMS, sorted(sym_fields(B["rows"])))
ck("B3 邊界：每檔必要欄位與對照組一致", sym_fields(B["rows"]) == C_FIELDS)
ck("B4 邊界：不寫 blocked_unknown", not [r for r in B["log"] if r[0] == "bt_nightly_backup" and r[3] == "blocked_unknown"])

# ------------------------------------------------------------------ 逾時組 T（讀取 Timeout）
def _timeout(*a, **k):
    raise TimeoutError("db read timeout")

TO = scenario([], "timeout", dedupe_override=_timeout)
ck("T0 逾時：不崩潰（fail-closed）", TO["err"] is None, TO["err"])
ck("T1 逾時：零建單", TO["calls"] == 0 and len(TO["rows"]) == 0, (TO["calls"], len(TO["rows"])))
ck("T2 逾時：恰好一筆 blocked_unknown 且原因為 DB_READ_FAILED",
   len(blocked_rows(TO["log"], "DB_READ_FAILED")) == 1, [r[4] for r in TO["log"] if r[0] == "bt_nightly_backup"])
ck("T3 逾時：沒有完成列", completion_rows(TO["log"]) == [], completion_rows(TO["log"]))

print("\nFAILS:", len(FAILS))
os._exit(1 if FAILS else 0)
