#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_config_guard.py —— PR-P1：安全相關 system_config 設定的程式層保護。離線、不連資料庫、不需金鑰。

驗收對應：
  A) 一般設定仍可正常寫入（UI 與排程兩條路徑）
  B) 後台（UI，含 admin 與 viewer）不能改「人工授權類」與「系統狀態類」設定
  C) 排程可寫系統狀態類、不可寫人工授權類；sector_map_v1 另允許 backtest_sector.py
  D) 拒絕紀錄只有 key／呼叫端／角色／原因，絕不含設定值；同一小時同組合只記一次；記錄失敗不影響結果
  E) 靜態掃描：所有直接寫 system_config 的呼叫點都已登記，未登記者一律失敗（防止新增繞過路徑）
注意：這是程式層防護，不是身分驗證（持有金鑰者仍可繞過）。
"""
import ast
import json
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.pop("GITHUB_RUN_ID", None)

ok_all = True


def chk(name, cond, extra=""):
    global ok_all
    print(("✅ " if cond else "❌ ") + name + ("" if cond or not extra else f"  [{extra}]"))
    ok_all = ok_all and bool(cond)


import config_guard as cg  # noqa: E402

# ------------------------------------------------------------------ 共用假物件
class FakeSB:
    """記錄寫入的假 client。fail_log=True 時 system_run_log 寫入會丟例外。"""
    def __init__(self, fail_log=False):
        self.ops = []          # (table, op, payload)
        self.fail_log = fail_log

    def table(self, name):
        sb = self

        class _B:
            def __init__(s):
                s.name, s.op, s.payload = name, None, None

            def upsert(s, payload, **k): s.op, s.payload = "upsert", payload; return s
            def insert(s, payload, **k): s.op, s.payload = "insert", payload; return s
            def select(s, *a, **k): s.op = "select"; return s
            def eq(s, *a, **k): return s
            def limit(s, *a, **k): return s

            def execute(s):
                if s.name == "system_run_log" and sb.fail_log:
                    raise RuntimeError("log down")
                if s.op in ("upsert", "insert"):
                    sb.ops.append((s.name, s.op, s.payload))
                return types.SimpleNamespace(data=[])
        return _B()

    def writes(self, table):
        return [o for o in self.ops if o[0] == table]


# ------------------------------------------------------------------ 1) 分類
HUMAN = ["bt_strategy_config", "breaker_enabled", "breaker_error_policy", "risk_breaker_policy_v1"]
SYSTEM = ["risk_breaker_v1", "sector_map_v1", "bt_old_cands_2026-12-04", "bt_unknown_2026-12-04",
          "bt_old_cands_2026-12-04_invalid_123"]
NORMAL = ["div_yield_min", "boot_refill_days", "factor_weights_json", "system_pick_daily_capital",
          "trail_stop_enabled", "trail_stop_mult", "trail_activate_mult", "rotation_scan_cache",
          "etf_composition_v1", "tw_market_closed_dates", "stage_crash_bt_nightly", "tp_snap:2026-12-04:09:30",
          "regime_state_v1", "bt_last_scan", "sector_winrate_ref_v1", "intraday_mode", "taiex_last"]
for k in HUMAN:
    chk(f"分類：{k} = 人工授權類", cg.classify(k) == "human")
for k in SYSTEM:
    chk(f"分類：{k} = 系統狀態類", cg.classify(k) == "system")
for k in NORMAL:
    chk(f"分類：{k} = 一般設定", cg.classify(k) == "normal")
chk("前綴防護：risk_ 開頭的未知 key 當人工授權類", cg.classify("risk_foo") == "human")
chk("前綴防護：breaker_ 開頭的未知 key 當人工授權類", cg.classify("breaker_whatever") == "human")
chk("risk_breaker_v1 精確比對優先於 risk_ 前綴（仍是系統狀態類）", cg.classify("risk_breaker_v1") == "system")
chk("大小寫與前後空白不能繞過", cg.classify("  BT_Strategy_Config ") == "human" and cg.classify("Sector_Map_V1") == "system")
chk("非字串 key 保守當人工授權類", cg.classify(None) == "human" and cg.classify(123) == "human" and cg.classify("") == "human")

# ------------------------------------------------------------------ 2) 權限矩陣
for role in ("admin", "viewer", None):
    for k in HUMAN + SYSTEM:
        ok, why = cg.check_write(k, "ui", role)
        chk(f"UI({role})不可寫 {k}", (not ok) and bool(why))
    for k in NORMAL:
        chk(f"UI({role})可寫一般設定 {k}", cg.check_write(k, "ui", role)[0])
for k in HUMAN:
    chk(f"排程不可寫人工授權類 {k}", not cg.check_write(k, "scheduler")[0])
for k in SYSTEM:
    chk(f"排程可寫系統狀態類 {k}", cg.check_write(k, "scheduler")[0])
for k in NORMAL:
    chk(f"排程可寫一般設定 {k}", cg.check_write(k, "scheduler")[0])
chk("backtest_sector.py 可寫 sector_map_v1", cg.check_write("sector_map_v1", "script:backtest_sector.py")[0])
chk("其他腳本不可寫 sector_map_v1", not cg.check_write("sector_map_v1", "script:other.py")[0])
chk("backtest_sector.py 不可寫 risk_breaker_v1", not cg.check_write("risk_breaker_v1", "script:backtest_sector.py")[0])
chk("backtest_sector.py 不可寫人工授權類", not cg.check_write("bt_strategy_config", "script:backtest_sector.py")[0])
chk("未知呼叫端不可寫受保護 key", not cg.check_write("risk_breaker_v1", "mystery")[0])
chk("未知呼叫端寫一般設定不受影響", cg.check_write("div_yield_min", "mystery")[0])

# ------------------------------------------------------------------ 3) 拒絕紀錄
cg.reset_dedupe()
SECRET = "SUPER-SECRET-VALUE-9f3a"
sb = FakeSB()
ok, why = cg.check_write("bt_strategy_config", "ui", "admin")
cg.log_denial(sb, "bt_strategy_config", "ui", "admin", why, now=1_000_000.0)
rows = sb.writes("system_run_log")
chk("拒絕會寫一筆 system_run_log", len(rows) == 1)
r = rows[0][2] if rows else {}
chk("stage=config_guard、gate_status=denied", r.get("stage") == "config_guard" and r.get("gate_status") == "denied")
note = r.get("note", "")
chk("紀錄含 key／呼叫端／角色／原因", all(x in note for x in ("bt_strategy_config", "ui", "admin")) and why in note)
chk("紀錄不含設定值（函式簽章根本不收 value）",
    "value" not in cg.log_denial.__code__.co_varnames[:cg.log_denial.__code__.co_argcount]
    and SECRET not in json.dumps(r, ensure_ascii=False))
chk("同小時同 (key,呼叫端,角色) 只記一次",
    (cg.log_denial(sb, "bt_strategy_config", "ui", "admin", why, now=1_000_100.0) is False) and len(sb.writes("system_run_log")) == 1)
cg.log_denial(sb, "bt_strategy_config", "ui", "viewer", why, now=1_000_200.0)
chk("角色不同另記一筆", len(sb.writes("system_run_log")) == 2)
cg.log_denial(sb, "bt_strategy_config", "ui", "admin", why, now=1_000_000.0 + 3601)
chk("超過一小時再記一筆", len(sb.writes("system_run_log")) == 3)
chk("記錄失敗只回 False 不拋例外", cg.log_denial(FakeSB(fail_log=True), "breaker_enabled", "ui", "admin", "x", now=9e9) is False)
chk("sb 為 None 不拋例外", cg.log_denial(None, "breaker_enabled", "ui", "admin", "x", now=9e9) is False)

# ------------------------------------------------------------------ 4) sb_set_config 掛鉤（UI）
try:
    import openai  # noqa: F401
except ImportError:
    _m = types.ModuleType("openai"); _m.OpenAI = object; sys.modules["openai"] = _m
import dashangdao_helpers as H  # noqa: E402

cg.reset_dedupe()
fake = FakeSB()
H.SUPABASE_ENABLED, H.SUPABASE_CONN = True, fake
import streamlit as st  # noqa: E402
st.session_state["user_role"] = "admin"
r1 = H.sb_set_config("div_yield_min", "3.5", "測試")
chk("sb_set_config：一般設定照常寫入並回 True", r1 is True and len(fake.writes("system_config")) == 1)
w = fake.writes("system_config")[0][2]
chk("寫入內容格式不變（key/value 字串/description）",
    w == {"config_key": "div_yield_min", "config_value": "3.5", "description": "測試"})
n_before = len(fake.writes("system_config"))
for k in ("bt_strategy_config", "breaker_enabled", "risk_breaker_v1", "sector_map_v1", "bt_old_cands_2026-12-04"):
    try:
        res = H.sb_set_config(k, SECRET, "x")
        raised = False
    except Exception:
        res, raised = None, True
    chk(f"sb_set_config：{k} 被拒（回 False、不拋例外）", (res is False) and not raised)
chk("sb_set_config：被拒的 key 完全沒有送到資料庫", len(fake.writes("system_config")) == n_before)
chk("sb_set_config：拒絕紀錄不含設定值", SECRET not in json.dumps(fake.writes("system_run_log"), ensure_ascii=False, default=str))
chk("sb_set_config：拒絕有留下 config_guard 紀錄", any(o[2].get("stage") == "config_guard" for o in fake.writes("system_run_log")))
st.session_state["user_role"] = "viewer"
chk("viewer 身分也不能寫受保護 key", H.sb_set_config("bt_strategy_config", SECRET) is False)

# ------------------------------------------------------------------ 5) set_config 掛鉤（排程）
import system_scheduler as ss  # noqa: E402

cg.reset_dedupe()
sb2 = FakeSB()
chk("set_config：一般設定照常寫入", ss.set_config(sb2, "today_gate_mode", "bull") is True)
chk("set_config：寫入內容格式不變", sb2.writes("system_config")[0][2] == {"config_key": "today_gate_mode", "config_value": "bull"})
chk("set_config：risk_breaker_v1（系統狀態）排程可寫", ss.set_config(sb2, "risk_breaker_v1", json.dumps({"paused": False})) is True)
chk("set_config：bt_old_cands_ 排程可寫", ss.set_config(sb2, "bt_old_cands_2026-12-04", "{}") is True)
n2 = len(sb2.writes("system_config"))
for k in ("bt_strategy_config", "breaker_enabled", "breaker_error_policy", "risk_breaker_policy_v1", "risk_x", "breaker_y"):
    chk(f"set_config：{k} 被拒（回 False）", ss.set_config(sb2, k, SECRET) is False)
chk("set_config：被拒的 key 沒送到資料庫", len(sb2.writes("system_config")) == n2)
chk("set_config：拒絕紀錄不含設定值", SECRET not in json.dumps(sb2.writes("system_run_log"), ensure_ascii=False, default=str))
chk("set_config：拒絕紀錄 gate_status=denied",
    all(o[2].get("gate_status") == "denied" for o in sb2.writes("system_run_log") if o[2].get("stage") == "config_guard") and
    any(o[2].get("stage") == "config_guard" for o in sb2.writes("system_run_log")))
sb3 = FakeSB(fail_log=True)
chk("set_config：拒絕紀錄寫入失敗不影響回傳（仍 False）", ss.set_config(sb3, "bt_strategy_config", "x") is False)
chk("set_config：舊行為——資料庫寫入例外回 False",
    ss.set_config(types.SimpleNamespace(table=lambda n: (_ for _ in ()).throw(RuntimeError("down"))), "div_yield_min", "1") is False)

# ------------------------------------------------------------------ 5b) 防護本身故障時必須 fail-closed（第二輪審查）
cg.reset_dedupe()
PROT = ["bt_strategy_config", "breaker_enabled", "risk_breaker_v1", "sector_map_v1", "bt_old_cands_2026-12-04"]


def _with_broken_guard(mode, fn):
    """mode='import'：config_guard 無法匯入；mode='raise'：guard_write 執行時丟例外。"""
    saved_mod, saved_fn = sys.modules.get("config_guard"), cg.guard_write
    try:
        if mode == "import":
            sys.modules["config_guard"] = None          # import 會丟 ImportError
        else:
            def _boom(*a, **k): raise RuntimeError("guard broken")
            cg.guard_write = _boom
        return fn()
    finally:
        cg.guard_write = saved_fn
        if saved_mod is not None:
            sys.modules["config_guard"] = saved_mod


for mode in ("import", "raise"):
    fk = FakeSB()
    H.SUPABASE_ENABLED, H.SUPABASE_CONN = True, fk
    st.session_state["user_role"] = "admin"
    for k in PROT:
        def _go(k=k):
            try:
                return H.sb_set_config(k, SECRET, "x"), False
            except Exception:
                return None, True
        res, raised = _with_broken_guard(mode, _go)
        chk(f"UI guard 故障({mode})：受保護 {k} 回 False、不拋例外", res is False and not raised)
    chk(f"UI guard 故障({mode})：受保護 key 完全沒有 upsert", len(fk.writes("system_config")) == 0)
    res, _ = _with_broken_guard(mode, lambda: (H.sb_set_config("div_yield_min", "3", ""), 0))
    chk(f"UI guard 故障({mode})：一般設定同樣 fail-closed（回 False、不寫）", res is False and len(fk.writes("system_config")) == 0)

    fs = FakeSB()
    for k in PROT:
        def _go2(k=k):
            try:
                return ss.set_config(fs, k, SECRET), False
            except Exception:
                return None, True
        res, raised = _with_broken_guard(mode, _go2)
        chk(f"排程 guard 故障({mode})：受保護 {k} 回 False、不拋例外", res is False and not raised)
    chk(f"排程 guard 故障({mode})：沒有任何 upsert", len(fs.writes("system_config")) == 0)
    chk(f"排程 guard 故障({mode})：紀錄沒有設定值", SECRET not in json.dumps(fs.ops, ensure_ascii=False, default=str))

# 故障恢復後行為回復正常（確認測試沒有污染模組）
fk2 = FakeSB(); H.SUPABASE_CONN = fk2
chk("guard 恢復後 UI 一般設定正常寫入", H.sb_set_config("div_yield_min", "3", "") is True and len(fk2.writes("system_config")) == 1)
chk("guard 恢復後排程一般設定正常寫入", ss.set_config(FakeSB(), "today_gate_mode", "bull") is True)

# ------------------------------------------------------------------ 6) 靜態掃描：直接寫 system_config 的呼叫點必須登記
ROOT = os.path.dirname(os.path.abspath(__file__))
WRITE_OPS = {"upsert", "insert", "update", "delete"}

# (檔案, 外層函式) → (類別, 說明)
#   guarded      : 該函式本身已呼叫 config_guard（程式層保護）
#   system_writer: 允許碰系統狀態類的指定寫入者
#   const_key    : 一般設定，key 為常數或常數前綴；本檔不得出現任何受保護 key 字串
REGISTRY = {
    ("dashangdao_helpers.py", "sb_set_config"): ("guarded", "UI 唯一寫入口，caller=ui"),
    ("system_scheduler.py", "set_config"): ("guarded", "排程唯一寫入口，caller=scheduler"),
    ("system_scheduler.py", "_bt_snapshot_write"): ("system_writer", "bt_old_cands_ 快照 once-only（排程）"),
    ("system_scheduler.py", "_bt_nightly_entry_core"): ("system_writer", "bt_old_cands_*_invalid_* 診斷鍵（排程）"),
    ("backtest_sector.py", "main"): ("system_writer", "sector_map_v1 允許寫入者（GitHub Actions）"),
    ("backtest_regime.py", "main"): ("const_key", "regime_policy_ref_v1"),
    ("etf_price_sync.py", "_cfg_set"): ("const_key", "etf_* 狀態鍵（腳本）"),
    ("etf_tab.py", "_cfg_save"): ("const_key", "etf_* 設定鍵（UI 分頁）"),
    ("ex_dividend_fill.py", "save_symbol"): ("const_key", "前綴 + 股號"),
    ("inst_history_backfill.py", "save_state"): ("const_key", "STATE_KEY"),
    ("mops_gap.py", "save_asof"): ("const_key", "mops_asof:日期"),
}
# 其餘 system_scheduler.py 內的直接 upsert 皆為排程產出的快取鍵（常數／f-string 前綴），類別 const_key，
# 以「(檔案, 外層函式)」逐一登記；新增者必須先登記並說明。
SCHEDULER_CONST_FUNCS = None  # 於掃描後自動比對：scheduler 內非上列函式者，key 前綴必須不受保護


def _enclosing_funcs(tree):
    """回傳 {node: 外層函式名}。"""
    m = {}

    def walk(n, cur):
        for c in ast.iter_child_nodes(n):
            nxt = c.name if (isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)) and cur == "<module>") else cur  # 取最外層函式
            m[c] = nxt
            walk(c, nxt)
    walk(tree, "<module>")
    return m


def _chain_table_name(node):
    while isinstance(node, (ast.Call, ast.Attribute)):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in ("table", "from_") and node.args:
                a = node.args[0]
                return a.value if isinstance(a, ast.Constant) else None
            node = f
        else:
            node = node.value
    return None


def _scan_sites():
    sites = []
    for dp, dn, fn in os.walk(ROOT):
        dn[:] = [d for d in dn if d not in (".git", "archive", "node_modules", "__pycache__")]
        for f in fn:
            if not f.endswith(".py") or f.startswith("test_"):
                continue
            p = os.path.join(dp, f)
            rel = os.path.relpath(p, ROOT)
            if rel == "config_guard.py":
                continue
            src = open(p, encoding="utf-8").read()
            try:
                tree = ast.parse(src)
            except SyntaxError:
                continue
            enc = _enclosing_funcs(tree)
            for n in ast.walk(tree):
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in WRITE_OPS
                        and _chain_table_name(n.func.value) == "system_config"):
                    key_src = ast.unparse(n.args[0]) if n.args else ""
                    sites.append((rel, enc.get(n, "<module>"), n.lineno, key_src, src))
    return sites


sites = _scan_sites()
chk("靜態掃描有找到直接寫入點（防呆：掃描本身沒壞）", len(sites) >= 20, f"只找到 {len(sites)}")

PROTECTED_TOKENS = ["bt_strategy_config", "risk_breaker_policy_v1", "risk_breaker_v1", "sector_map_v1",
                    "bt_old_cands_", "bt_unknown_", "breaker_enabled", "breaker_error_policy"]
unregistered, bad_const = [], []
for rel, func, ln, key_src, src in sites:
    reg = REGISTRY.get((rel, func))
    if reg is None and rel == "system_scheduler.py":
        # 排程內其餘直接 upsert：key 運算式本身不得含受保護字串
        if any(t in key_src for t in PROTECTED_TOKENS):
            bad_const.append((rel, func, ln, key_src))
        continue
    if reg is None:
        unregistered.append((rel, func, ln))
        continue
    cat = reg[0]
    if cat == "guarded":
        fsrc = ast.get_source_segment(src, next(n for n in ast.walk(ast.parse(src))
                                               if isinstance(n, ast.FunctionDef) and n.name == func)) or ""
        if "config_guard" not in fsrc:
            bad_const.append((rel, func, ln, "函式內沒有呼叫 config_guard"))
    elif cat == "const_key":
        if any(t in src for t in PROTECTED_TOKENS):
            bad_const.append((rel, func, ln, "const_key 檔案內出現受保護 key 字串"))
chk("E1 沒有未登記的 system_config 直接寫入點（新增繞過路徑會在這裡失敗）", not unregistered, str(unregistered))
chk("E2 登記為保護／一般的寫入點都符合其類別", not bad_const, str(bad_const))
found = {(rel, func) for rel, func, *_ in sites}
stale = [k for k in REGISTRY if k not in found]
chk("E3 登記表沒有過期項目（登記的寫入點都還存在）", not stale, str(stale))

# 允許寫入系統狀態類的函式，其受保護 key 只能是自己負責的那幾個
sector_src = open(os.path.join(ROOT, "backtest_sector.py"), encoding="utf-8").read()
chk("E4 backtest_sector.py 只碰 sector_map_v1（不含 risk_breaker／bt_strategy_config／bt_old_cands）",
    all(t not in sector_src for t in ("risk_breaker_v1", "bt_strategy_config", "bt_old_cands_", "bt_unknown_", "breaker_enabled")))
chk("E5 Worker JS 對 system_config 只讀不寫",
    "method: \"POST\"" not in "".join(l for l in open(os.path.join(ROOT, "warroom_monitor_worker.js"), encoding="utf-8")
                                       if "system_config" in l))
chk("E6 以變數指定資料表的刪除/寫入，其資料表清單不含 system_config",
    all("system_config" not in open(os.path.join(ROOT, f), encoding="utf-8").read()
        for f in ("cleanup_batch.py", "db_retention.py", "od_retention.py", "db_maintenance.py",
                  "decision_snapshot.py", "official_open_data.py")))

print("\n" + ("全部通過" if ok_all else "有失敗項目"))
sys.exit(0 if ok_all else 1)
