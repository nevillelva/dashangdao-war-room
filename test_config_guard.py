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

# ------------------------------------------------------------------ 6) 靜態掃描（第三輪強化）
# 原則：靜態掃描「沒找到受保護字串」不等於「確定安全」。凡是無法解析的資料表或 key，一律要登記並逐一核對實際可能值，
# 未登記就失敗；原始碼無法解析（SyntaxError）也失敗，不得略過。
import re
import tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
WRITE_OPS = {"upsert", "insert", "update", "delete"}
SKIP_DIRS = {".git", "archive", "node_modules", "__pycache__"}


def _parse_file(path):
    """回傳 (tree, 錯誤字串)；解析失敗不丟例外也不略過，由呼叫端判斷。"""
    try:
        return ast.parse(open(path, encoding="utf-8").read(), filename=path), None
    except SyntaxError as e:
        return None, f"{os.path.basename(path)} 第 {e.lineno} 行：{e.msg}"
    except (OSError, UnicodeDecodeError, ValueError) as e:
        return None, f"{os.path.basename(path)}：{type(e).__name__}"


def _walk_py():
    for dp, dn, fn in os.walk(ROOT):
        dn[:] = [d for d in dn if d not in SKIP_DIRS]
        for f in sorted(fn):
            if f.endswith(".py") and not f.startswith("test_"):
                yield os.path.relpath(os.path.join(dp, f), ROOT)


TREES, SRC, PARSE_ERRORS = {}, {}, []
for _rel in _walk_py():
    _tree, _err = _parse_file(os.path.join(ROOT, _rel))
    if _err:
        PARSE_ERRORS.append(_err)
        continue
    TREES[_rel] = _tree
    SRC[_rel] = open(os.path.join(ROOT, _rel), encoding="utf-8").read()
chk("E0 所有正式程式檔都能被掃描器解析（解析失敗＝測試失敗，不得略過）", not PARSE_ERRORS, str(PARSE_ERRORS))
with tempfile.TemporaryDirectory() as _d:
    _bad = os.path.join(_d, "bad.py")
    open(_bad, "w", encoding="utf-8").write("def broken(:\n    pass\n")
    _t, _e = _parse_file(_bad)
    chk("E0b 掃描器遇到 SyntaxError 會回報檔名與行號（不會當作沒事）", _t is None and "bad.py" in _e and "第 1 行" in _e, str(_e))
chk("E0c 掃描器涵蓋範圍沒有縮水（正式 .py 檔數 ≥ 100）", len(TREES) >= 100, str(len(TREES)))

MOD_CONSTS = {}   # rel -> {NAME: str}
for _rel, _tree in TREES.items():
    _c = {}
    for _n in _tree.body:
        if (isinstance(_n, ast.Assign) and len(_n.targets) == 1 and isinstance(_n.targets[0], ast.Name)
                and isinstance(_n.value, ast.Constant) and isinstance(_n.value.value, str)):
            _c[_n.targets[0].id] = _n.value.value
    MOD_CONSTS[_rel] = _c


def _outer_funcs(tree):
    m = {}

    def walk(n, cur):
        for c in ast.iter_child_nodes(n):
            nxt = c.name if (isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)) and cur == "<module>") else cur
            m[c] = nxt
            walk(c, nxt)
    walk(tree, "<module>")
    return m


ENC = {rel: _outer_funcs(tr) for rel, tr in TREES.items()}


def _table_call(node):
    """沿鏈往內找 .table(X)／.from_(X)，回傳 X 的 AST 節點；沒有回 None。"""
    while isinstance(node, (ast.Call, ast.Attribute)):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in ("table", "from_") and node.args:
                return node.args[0]
            node = f
        else:
            node = node.value
    return None


def _resolve_table(rel, arg):
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    if isinstance(arg, ast.Name) and arg.id in MOD_CONSTS[rel]:
        return MOD_CONSTS[rel][arg.id]
    return None


CFG_SITES, DYN_SITES = [], []
for _rel, _tree in TREES.items():
    for _n in ast.walk(_tree):
        if isinstance(_n, ast.Call) and isinstance(_n.func, ast.Attribute) and _n.func.attr in WRITE_OPS:
            _a = _table_call(_n.func.value)
            if _a is None:
                continue
            _name = _resolve_table(_rel, _a)
            _site = (_rel, ENC[_rel].get(_n, "<module>"), _n.lineno, _n)
            if _name == "system_config":
                CFG_SITES.append(_site)
            elif _name is None:
                DYN_SITES.append(_site + (ast.unparse(_a),))

# --- 6a) 28 處 system_config 直接寫入點：數量與分布固定，掃描器改動不得讓盤點縮水
EXPECT_COUNTS = {"backtest_regime.py": 1, "backtest_sector.py": 1, "dashangdao_helpers.py": 1, "etf_price_sync.py": 1,
                 "etf_tab.py": 1, "ex_dividend_fill.py": 1, "inst_history_backfill.py": 1, "mops_gap.py": 1,
                 "system_scheduler.py": 20}
_got = {}
for _s in CFG_SITES:
    _got[_s[0]] = _got.get(_s[0], 0) + 1
chk("E1a 正式程式 system_config 直接寫入點恰為 28 處且分布如盤點（變動需有意識地更新本表）",
    len(CFG_SITES) == 28 and _got == EXPECT_COUNTS, f"{len(CFG_SITES)} {_got}")

REGISTRY = {
    ("dashangdao_helpers.py", "sb_set_config"): ("guarded", "UI 唯一寫入口，caller=ui"),
    ("system_scheduler.py", "set_config"): ("guarded", "排程唯一寫入口，caller=scheduler"),
    ("system_scheduler.py", "_bt_snapshot_write"): ("system_writer", "bt_old_cands_ 快照 once-only（排程）"),
    ("system_scheduler.py", "_bt_nightly_entry_core"): ("system_writer", "bt_old_cands_*_invalid_* 診斷鍵（排程）"),
    ("backtest_sector.py", "main"): ("system_writer", "sector_map_v1 指定寫入者（GitHub Actions）"),
    ("backtest_regime.py", "main"): ("const_key", "regime_policy_ref_v1"),
    ("etf_price_sync.py", "_cfg_set"): ("const_key", "etf_* 狀態鍵（腳本）"),
    ("etf_tab.py", "_cfg_save"): ("const_key", "etf_* 設定鍵（UI 分頁）"),
    ("ex_dividend_fill.py", "save_symbol"): ("const_key", "前綴 + 股號"),
    ("inst_history_backfill.py", "save_state"): ("const_key", "STATE_KEY"),
    ("mops_gap.py", "save_asof"): ("const_key", "mops_asof:日期"),
}
PROTECTED_TOKENS = ["bt_strategy_config", "risk_breaker_policy_v1", "risk_breaker_v1", "sector_map_v1",
                    "bt_old_cands_", "bt_unknown_", "breaker_enabled", "breaker_error_policy"]
unregistered, bad_const = [], []
for rel, func, ln, node in CFG_SITES:
    reg = REGISTRY.get((rel, func))
    if reg is None and rel == "system_scheduler.py":
        continue                       # 排程快取鍵：改由 6c 逐一解析 key 前綴
    if reg is None:
        unregistered.append((rel, func, ln))
        continue
    if reg[0] == "guarded":
        _fn = next(n for n in ast.walk(TREES[rel]) if isinstance(n, ast.FunctionDef) and n.name == func)
        _body = ast.get_source_segment(SRC[rel], _fn) or ""
        if "config_guard" not in _body or "return False" not in _body:
            bad_const.append((rel, func, ln, "函式內沒有 config_guard／fail-closed 回傳"))
    elif reg[0] == "const_key" and any(t in SRC[rel] for t in PROTECTED_TOKENS):
        bad_const.append((rel, func, ln, "const_key 檔案內出現受保護 key 字串"))
chk("E1 沒有未登記的 system_config 直接寫入點（新增繞過路徑會在這裡失敗）", not unregistered, str(unregistered))
chk("E2 登記為保護／一般的寫入點都符合其類別", not bad_const, str(bad_const))
_found = {(r, f) for r, f, *_ in CFG_SITES}
chk("E3 登記表沒有過期項目", not [k for k in REGISTRY if k not in _found], str([k for k in REGISTRY if k not in _found]))

# --- 6b) 以變數指定資料表的寫入點：逐一登記，並以「實際資料表清單」核對，無法解析者一律失敗
def _lit(rel, name):
    for n in TREES[rel].body:
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in n.targets):
            v = n.value
            if isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id in ("frozenset", "set", "tuple", "list") and v.args:
                v = v.args[0]
            return ast.literal_eval(v)
    raise KeyError(f"{rel}:{name}")


def _call_args(rel_filter, fname, idx):
    """全部正式程式中對 fname 的呼叫，第 idx 個實參：字面值回字串，其餘回 ('?', 原文)。"""
    out = []
    for rel, tr in TREES.items():
        if rel_filter and rel != rel_filter:
            continue
        for n in ast.walk(tr):
            if isinstance(n, ast.Call):
                f = n.func
                nm = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else None)
                if nm == fname and len(n.args) > idx:
                    a = n.args[idx]
                    r = _resolve_table(rel, a)
                    out.append(r if r is not None else ("?", rel, ast.unparse(a)))
    return out


def _tablespec_names():
    out = set()
    for n in ast.walk(TREES["db_retention.py"]):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "TableSpec" and n.args:
            if isinstance(n.args[0], ast.Constant):
                out.add(n.args[0].value)
    return out


def _retention_tables():
    """RETENTION 內含常數名稱（如 BROKER_FLOWS_KEEP_DAYS），不能 literal_eval；直接取每個 tuple 第一個字串。"""
    for n in TREES["db_maintenance.py"].body:
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "RETENTION" for t in n.targets):
            return {e.elts[0].value for e in n.value.elts if isinstance(e.elts[0], ast.Constant)}
    raise KeyError("RETENTION")


def _prune_tables():
    s = _retention_tables()
    for a in _call_args(None, "prune_table", 1):      # 其他呼叫者（如排程）傳入的字面資料表
        if isinstance(a, str):
            s.add(a)
    return s


DYN_REGISTRY = {
    ("db_maintenance.py", "prune_table"): lambda: _prune_tables(),
    ("db_retention.py", "delete_table_rows"): lambda: _tablespec_names(),
    ("cleanup_batch.py", "delete_flagged"): lambda: set(_lit("cleanup_batch.py", "ALLOWED_TABLES")),
    ("official_open_data.py", "_upsert"): lambda: {a for a in _call_args("official_open_data.py", "_upsert", 1) if isinstance(a, str)},
}
_cleanup_func = next((f for r, f, ln, n, e in DYN_SITES if r == "system_scheduler.py" and e == "table"), None)
if _cleanup_func:
    DYN_REGISTRY[("system_scheduler.py", _cleanup_func)] = lambda: set(_lit("system_scheduler.py", "_CLEANUP_TARGET_TABLES"))

dyn_unreg, dyn_bad = [], []
for rel, func, ln, node, expr in DYN_SITES:
    r = DYN_REGISTRY.get((rel, func))
    if r is None:
        dyn_unreg.append((rel, func, ln, expr))
        continue
    try:
        tabs = r()
    except Exception as e:  # noqa: BLE001
        dyn_bad.append((rel, func, f"解析實際資料表清單失敗 {type(e).__name__}"))
        continue
    if not tabs or "system_config" in tabs:
        dyn_bad.append((rel, func, sorted(tabs)))
chk("E7 以變數指定資料表的寫入點全部登記（無法解析者不視為安全）", not dyn_unreg, str(dyn_unreg))
chk("E7b 各動態資料表寫入點的『實際資料表清單』非空且不含 system_config", not dyn_bad, str(dyn_bad))
chk("E7c cleanup_batch 刪除前確實用白名單檢查", "not in ALLOWED_TABLES" in SRC["cleanup_batch.py"])
chk("E7d 動態資料表寫入點數量沒有縮水（現況 5 處：db_maintenance／db_retention／cleanup_batch／official_open_data／scheduler 清理）",
    len(DYN_SITES) >= 5, str(len(DYN_SITES)))
_missing = [k for k in DYN_REGISTRY if k not in {(r, f) for r, f, *_ in DYN_SITES}]
chk("E7e 動態資料表登記沒有過期項目", not _missing, str(_missing))

# --- 6c) 動態 key：逐一解析來源與前綴；無法解析者必須登記實際可能值並核對
PROT_PREFIXES = HUMAN_PFX = tuple(cg.HUMAN_PREFIXES) + tuple(cg.SYSTEM_PREFIXES)
PROT_ALL = sorted(set(cg.HUMAN_KEYS) | set(cg.SYSTEM_KEYS) | set(cg.HUMAN_PREFIXES) | set(cg.SYSTEM_PREFIXES))
IMPORT_ALIAS = {}   # rel -> {別名: 模組檔}
for _rel, _tree in TREES.items():
    _m = {}
    for _n in ast.walk(_tree):
        if isinstance(_n, ast.Import):
            for _a in _n.names:
                _m[_a.asname or _a.name] = _a.name + ".py"
    IMPORT_ALIAS[_rel] = _m


def _func_node(rel, name):
    return next((n for n in ast.walk(TREES[rel]) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name), None)


def _key_values(rel, fn, expr, depth=0):
    """回傳 [(字串, exact)]；exact=False 表示只知道前綴。無法解析回 None。"""
    if depth > 6:
        return None
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return [(expr.value, True)]
    if isinstance(expr, ast.JoinedStr):
        pre, exact = "", True
        for p in expr.values:
            if isinstance(p, ast.Constant):
                pre += p.value
            else:
                exact = False
                break
        return [(pre, exact)] if pre else None
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left = _key_values(rel, fn, expr.left, depth + 1)
        if left is None:
            return None
        out = []
        for p, ex in left:
            if not ex:
                out.append((p, False))
                continue
            right = _key_values(rel, fn, expr.right, depth + 1)
            out += [(p, False)] if right is None else [(p + rp, rex) for rp, rex in right]
        return out
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.func.attr == "format":
        base = _key_values(rel, fn, expr.func.value, depth + 1)
        if base is None:
            return None
        return [(b.split("{", 1)[0], "{" not in b) for b, _ in base]
    if isinstance(expr, ast.Name):
        if expr.id in MOD_CONSTS[rel]:
            return [(MOD_CONSTS[rel][expr.id], True)]
        if fn is None:
            return None
        vals, found = [], False
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == expr.id for t in n.targets):
                found = True
                v = _key_values(rel, fn, n.value, depth + 1)
                if v is None:
                    return None
                vals += v
        return vals if found else None
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
        mod = IMPORT_ALIAS[rel].get(expr.value.id)
        if mod in MOD_CONSTS and expr.attr in MOD_CONSTS[mod]:
            return [(MOD_CONSTS[mod][expr.attr], True)]
    return None


def _value_safe(v, exact):
    """一般設定且不可能被擴充成受保護 key。前綴情況：前綴不得以受保護前綴開頭，且不得是任何受保護 key／前綴的開頭。"""
    if exact:
        return cg.classify(v) == "normal"
    if not v or v.startswith(PROT_PREFIXES):
        return False
    return not any(tok.startswith(v) for tok in PROT_ALL)


chk("E8a 值安全判斷自測：risk_ 前綴、過短前綴、受保護精確 key 都判不安全",
    not _value_safe("risk_", False) and not _value_safe("b", False) and not _value_safe("bt_", False)
    and not _value_safe("bt_strategy_config", True) and _value_safe("tp_snap:", False) and _value_safe("focus_list:", False))

# 無法解析的 key 運算式 → 必須登記實際可能值、呼叫端與理由
#   (檔案, 外層函式) -> (實際可能值, 允許的 caller, 理由)
MANUAL_KEYS = {
    ("system_scheduler.py", "_bt_snapshot_write"): (["bt_old_cands_"], "scheduler", "參數 key 由 BT_SNAP_PREFIX + signal_date 組成"),
    ("system_scheduler.py", "_bt_nightly_entry_core"): (["bt_old_cands_"], "scheduler", "key = BT_SNAP_PREFIX + sd，後綴 _invalid_<run_id>"),
    ("backtest_sector.py", "main"): (["sector_map_v1", "sector_winrate_ref_v1"], "script:backtest_sector.py", "迴圈固定兩個 key"),
    ("etf_price_sync.py", "_cfg_set"): ([], None, "參數 key；呼叫點由 6d 逐一解析"),
    ("etf_tab.py", "_cfg_save"): ([], None, "參數 key；呼叫點由 6d 逐一解析"),
    ("ex_dividend_fill.py", "save_symbol"): (["ex_div_fill_v1:"], None, "KEY_PREFIX + 股號"),
    ("dashangdao_helpers.py", "sb_set_config"): ([], None, "受 guard 保護；呼叫點由 6d 逐一解析"),
    ("system_scheduler.py", "set_config"): ([], None, "受 guard 保護；呼叫點由 6d 逐一解析"),
}
key_unresolved, key_unsafe = [], []
for rel, func, ln, node in CFG_SITES:
    if not node.args:
        key_unresolved.append((rel, func, ln, "沒有參數"))
        continue
    a0 = node.args[0]
    kexpr = None
    if isinstance(a0, ast.Dict):
        for k, v in zip(a0.keys, a0.values):
            if isinstance(k, ast.Constant) and k.value == "config_key":
                kexpr = v
    fn = _func_node(rel, func)
    vals = _key_values(rel, fn, kexpr, 0) if kexpr is not None else None
    if vals is None:
        reg = MANUAL_KEYS.get((rel, func))
        if reg is None:
            key_unresolved.append((rel, func, ln, ast.unparse(kexpr)[:60] if kexpr is not None else ast.unparse(a0)[:60]))
            continue
        shown, caller, why = reg
        src_ok = all(s in SRC[rel] for s in shown)
        pol_ok = all(cg.check_write(s if s.endswith(("_", ":")) is False else s + "x", caller)[0] for s in shown) if shown else True
        if not (src_ok and pol_ok):
            key_unsafe.append((rel, func, ln, f"登記值與原始碼或 guard 政策不符 {shown}"))
        continue
    for v, ex in vals:
        reg = MANUAL_KEYS.get((rel, func))
        if _value_safe(v, ex):
            continue
        if reg and any(s == v or v.startswith(s) for s in reg[0]):
            if cg.check_write(v if ex else v + "x", reg[1])[0]:
                continue
        key_unsafe.append((rel, func, ln, f"{v!r} exact={ex}"))
chk("E8 所有 system_config 直接寫入點的 key 來源都已解析或登記（無法解析不視為安全）", not key_unresolved, str(key_unresolved))
chk("E8b 解析出的 key／前綴都是一般設定，或是已登記且 guard 政策允許的系統寫入者", not key_unsafe, str(key_unsafe))
_stale = [k for k in MANUAL_KEYS if k not in {(r, f) for r, f, *_ in CFG_SITES}]
chk("E8c MANUAL_KEYS 沒有過期項目", not _stale, str(_stale))

# --- 6d) 包裝函式的每個呼叫點：key 實參逐一解析（受 guard 的寫入口與未掛鉤的包裝函式皆檢查）
WRAPPERS = {"set_config": 1, "_setcfg": 1, "sb_set_config": 0, "_cfg_save": 1, "_cfg_set": 1}
call_unres, call_unsafe, n_calls = [], [], 0
SYSTEM_OK_CALLS = {("system_scheduler.py", "risk_breaker_v1")}   # 排程寫 breaker 狀態（系統狀態類，允許）
SYSTEM_OK_PREFIX = {("system_scheduler.py", "bt_unknown_")}      # PR-B：unknown 告警一次性認領（系統狀態類前綴，排程可寫）
for rel, tr in TREES.items():
    for n in ast.walk(tr):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        nm = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else None)
        if nm not in WRAPPERS or len(n.args) <= WRAPPERS[nm]:
            continue
        func = ENC[rel].get(n, "<module>")
        n_calls += 1
        expr = n.args[WRAPPERS[nm]]
        fn = _func_node(rel, func)
        vals = _key_values(rel, fn, expr, 0)
        if vals is None:
            call_unres.append((rel, func, n.lineno, ast.unparse(expr)[:50]))
            continue
        for v, ex in vals:
            if _value_safe(v, ex):
                continue
            if (rel, v) in SYSTEM_OK_CALLS and ex and cg.check_write(v, "scheduler")[0]:
                continue
            if (rel, v) in SYSTEM_OK_PREFIX and not ex and cg.check_write(v + "x", "scheduler")[0] and not cg.check_write(v + "x", "ui", "admin")[0]:
                continue
            call_unsafe.append((rel, func, n.lineno, v))
chk("E9 包裝函式呼叫點數量沒有縮水（防掃描器失效）", n_calls >= 60, str(n_calls))
chk("E9a 每個呼叫點的 key 都能解析成常數／前綴（無法解析者不視為安全）", not call_unres, str(call_unres))
chk("E9b 解析出的 key 都是一般設定（唯一例外：排程寫 risk_breaker_v1）", not call_unsafe, str(call_unsafe))

# --- 6e) 允許寫入系統狀態類的指定寫入者，其受保護 key 範圍
_sector_src = SRC["backtest_sector.py"]
chk("E4 backtest_sector.py 只碰 sector_map_v1（不含 risk_breaker／bt_strategy_config／bt_old_cands）",
    all(t not in _sector_src for t in ("risk_breaker_v1", "bt_strategy_config", "bt_old_cands_", "bt_unknown_", "breaker_enabled")))

# --- 6f) Worker JS：解析所有 fetch(...) 區塊（含多行），逐一核對 URL、HTTP method、是否涉及 system_config
def _strip_js_comments(s):
    s = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), s, flags=re.S)
    return re.sub(r"(?<!:)//[^\n]*", "", s)


def _balanced(s, i):
    """s[i] 為 '('，回傳對應 ')' 之前的內容與結尾位置。"""
    depth, j, q = 0, i, None
    while j < len(s):
        c = s[j]
        if q:
            if c == "\\":
                j += 1
            elif c == q:
                q = None
        elif c in "\"'`":
            q = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return s[i + 1:j], j
        j += 1
    raise ValueError("括號不成對")


def _js_fetch_blocks(js):
    out = []
    for m in re.finditer(r"\bfetch\s*\(", js):
        body, _ = _balanced(js, m.end() - 1)
        first = body.split(",", 1)[0].strip() if not body.lstrip().startswith("`") else body[:body.index("`", body.index("`") + 1) + 1].strip()
        meth = re.search(r"method\s*:\s*[\"'](\w+)[\"']", body)
        line = js.count("\n", 0, m.start()) + 1
        out.append({"line": line, "first": first, "body": body, "method": (meth.group(1).upper() if meth else "GET")})
    return out


def _js_resolve_url(js, blk):
    """把 fetch 第一個參數裡出現的識別字，往上找最近的 const／let 賦值，展開兩層後回傳文字。"""
    text, seen = blk["first"], set()
    for _ in range(2):
        for ident in set(re.findall(r"\b([A-Za-z_]\w*)\b", text)) - seen:
            seen.add(ident)
            lines = js.split("\n")[:blk["line"]]
            for ln in reversed(lines):
                mm = re.match(r"\s*(?:const|let|var)\s+" + re.escape(ident) + r"\s*=\s*(.*)", ln)
                if mm:
                    text += " " + mm.group(1)
                    break
    return text


JS_FILE = os.path.join(ROOT, "warroom_monitor_worker.js")
_js = _strip_js_comments(open(JS_FILE, encoding="utf-8").read())
_blocks = _js_fetch_blocks(_js)
chk("E5a Worker JS 解析到的 fetch 區塊數量合理（≥ 8，防解析器失效）", len(_blocks) >= 8, str(len(_blocks)))
for _b in _blocks:
    _b["url_text"] = _js_resolve_url(_js, _b)
_cfg_blocks = [b for b in _blocks if "system_config" in b["url_text"] or "system_config" in b["body"]]
chk("E5b Worker JS 觸及 system_config 的請求（含多行、含經變數組成的 URL）都存在、都是 GET、都沒有 body",
    len(_cfg_blocks) >= 2 and all(b["method"] == "GET" and not re.search(r"\bbody\s*:", b["body"]) for b in _cfg_blocks),
    str([(b["line"], b["method"]) for b in _cfg_blocks]))
_write_blocks = [b for b in _blocks if b["method"] != "GET"]
chk("E5c Worker JS 所有非 GET 請求（POST/PATCH…）的目標 URL 都不涉及 system_config",
    _write_blocks and all("system_config" not in b["url_text"] and "system_config" not in b["body"] for b in _write_blocks),
    str([(b["line"], b["method"], b["first"][:60]) for b in _write_blocks]))
_unresolved_write = [b for b in _write_blocks if not re.search(r"https?://|rest/v1/|\$\{", b["url_text"])]
chk("E5d 非 GET 請求的 URL 都能解析出具體目標（無法解析者不視為安全）", not _unresolved_write,
    str([(b["line"], b["first"][:60]) for b in _unresolved_write]))
_occ_all = len(re.findall(r"system_config", _js))
_occ_in_blocks = sum(len(re.findall(r"system_config", b["url_text"])) for b in _cfg_blocks)
chk("E5e Worker JS 程式碼（不含註解）中每一次出現 system_config，都落在已核對為 GET 的請求 URL 內", _occ_all <= _occ_in_blocks,
    f"出現 {_occ_all} 次，已核對 {_occ_in_blocks} 次")
_synthetic = _strip_js_comments('async function x(env){\n const u = `${env.U}/rest/v1/system_config?a=1`;\n const r = await fetch(u, {\n  method: "POST",\n  body: "x"\n });\n}')
_sb = _js_fetch_blocks(_synthetic)
chk("E5f 解析器自測：多行 POST 到 system_config 會被抓到",
    len(_sb) == 1 and _sb[0]["method"] == "POST" and "system_config" in _js_resolve_url(_synthetic, {**_sb[0]}))

if os.environ.get("CG_REPORT") == "1":     # 只供產出盤點報告：列出每個寫入點與解析結果
    print("\n##REPORT 動態資料表寫入點與實際資料表清單")
    for rel, func, ln, node, expr in DYN_SITES:
        print(f"{rel}:{ln} {func} table={expr} -> {sorted(DYN_REGISTRY[(rel, func)]())}")
    print("##REPORT system_config 直接寫入點與 key 解析")
    for rel, func, ln, node in sorted(CFG_SITES, key=lambda s: (s[0], s[2])):
        a0 = node.args[0]
        kx = next((v for k, v in zip(a0.keys, a0.values) if isinstance(k, ast.Constant) and k.value == "config_key"), None) if isinstance(a0, ast.Dict) else None
        vals = _key_values(rel, _func_node(rel, func), kx, 0) if kx is not None else None
        print(f"{rel}:{ln} {func} key={ast.unparse(kx)[:48] if kx is not None else ast.unparse(a0)[:30]} -> {vals if vals is not None else '登記(' + str(MANUAL_KEYS.get((rel, func), ('?',))[0]) + ')'}")
    print("##REPORT 包裝函式呼叫點 key 解析（唯一前綴／值）")
    _u = {}
    for rel, tr in TREES.items():
        for n in ast.walk(tr):
            if isinstance(n, ast.Call):
                f = n.func
                nm = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else None)
                if nm in WRAPPERS and len(n.args) > WRAPPERS[nm]:
                    for v, ex in (_key_values(rel, _func_node(rel, ENC[rel].get(n, "<module>")), n.args[WRAPPERS[nm]], 0) or [("?", False)]):
                        _u.setdefault((nm, v, ex), []).append(f"{rel}:{n.lineno}")
    for (nm, v, ex), locs in sorted(_u.items(), key=lambda x: (x[0][0], x[0][1])):
        print(f"{nm} {v!r} {'完整值' if ex else '前綴'} x{len(locs)} {locs[0]}")
    print("##REPORT Worker JS fetch 區塊")
    for b in _blocks:
        print(f"L{b['line']} {b['method']} cfg={'system_config' in b['url_text']} url={b['first'][:60]}")

print("\n" + ("全部通過" if ok_all else "有失敗項目"))
sys.exit(0 if ok_all else 1)
