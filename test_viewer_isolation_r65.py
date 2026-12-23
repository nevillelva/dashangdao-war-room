"""R65：唯讀／身分不明的隔離閘門（離線；假 Supabase 與暫存 SQLite）。任何一項不符即非零結束。"""
import os, sys, sqlite3, threading, tempfile, inspect, json, ast
os.chdir(tempfile.mkdtemp()); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import streamlit as st
import dashangdao_helpers as h

FAILS = []
def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {info}"))
    if not ok: FAILS.append(name)

MODE = {"cloud": "ok"}; WRITES = []; READS = []; DATA = {}
class R:
    def __init__(s, d, c=None): s.data, s.count = d, (len(d) if c is None else c)
class Q:
    def __init__(s, t, op="select", payload=None): s.t, s.op, s.payload, s.f = t, op, payload, []
    def eq(s, k, v): s.f.append((k, v)); return s
    def __getattr__(s, m): return lambda *a, **k: s
    def execute(s):
        if MODE["cloud"] == "down": raise ConnectionError("down")
        if s.op != "select":
            WRITES.append((s.op, s.t))
            if MODE["cloud"] == "refuse": raise PermissionError("refused")
            return R([{"run_id": 7}])
        READS.append(s.t)
        return R([dict(r) for r in DATA.get(s.t, []) if all(str(r.get(k)) == str(v) for k, v in s.f)])
class T:
    def __init__(s, t): s.t = t
    def select(s, *a, **k): return Q(s.t)
    def insert(s, p, **k): return Q(s.t, "insert", p)
    def update(s, p, **k): return Q(s.t, "update", p)
    def upsert(s, p, **k): return Q(s.t, "upsert", p)
    def delete(s, **k): return Q(s.t, "delete")
class Fake:
    storage = "raw-storage"; postgrest = "raw-postgrest"
    def table(s, n): return T(n)
    def rpc(s, fn, *a, **k): return Q("rpc:" + fn, "rpc")

c = h.ViewerGuardedClient(Fake())
h.SUPABASE_CONN, h.SUPABASE_ENABLED = c, True
h.DB_LOCK = threading.RLock()
h.SQLITE_CONN = sqlite3.connect("t.db", check_same_thread=False)
h.SQLITE_CONN.executescript("""create table backtest_runs(run_id integer primary key, run_time text, stock_list text, years int,
 atr_multiplier real, enable_doomsday int, use_market_regime int, sample_count int, mode text);
 create table backtest_signals(id integer primary key, run_id int, stock text, date text, signal text, future_3d_ret real,
 future_10d_ret real, is_breached int, filter_name text);
 create table big_holder_history(code text, date text, percent real, unique(code,date));
 insert into backtest_runs(run_id,stock_list,mode) values(1,'9999','technical');""")
h.SQLITE_CONN.commit()
_runtime = [True]
h._runtime_exists = lambda: _runtime[0]
_role = [None]
h._current_role = (lambda orig: (lambda: getattr(h._TL, "role", None) or _role[0]))(h._current_role)

def writes(fn):
    before_w, before_db = len(WRITES), h.SQLITE_CONN.total_changes
    out = fn()
    return out, len(WRITES) - before_w, h.SQLITE_CONN.total_changes - before_db

rows = [{"stock": "2330", "date": "2026-01-01", "signal": "x", "future_3d_ret": 1.0, "future_5d_ret": 1.0,
         "future_10d_ret": 2.0, "is_breached": 0, "filter": "f"}]
save1 = lambda: h.save_backtest_run(["2330"], 1, 1.0, False, True, rows)
save2 = lambda: h.save_filter_backtest_run(["2330"], 1, rows)

# 1. 回測儲存：viewer／身分不明 × 雲端正常／拒絕／失聯 → 雲端 0 寫、SQLite 0 變化
for role in ("viewer", None):
    _role[0] = role
    for mode in ("ok", "refuse", "down"):
        MODE["cloud"] = mode
        for i, f in enumerate((save1, save2)):
            out, w, d = writes(f)
            check(f"{role}/{mode}/回測{i+1} 不儲存", out is None and w == 0 and d == 0, (out, w, d))
MODE["cloud"] = "ok"; _role[0] = "admin"
for f in (save1, save2):
    out, w, d = writes(f); check("admin 回測可存(雲端)", out == 7 and w >= 1, (out, w, d))
MODE["cloud"] = "down"
out, w, d = writes(save1); check("admin 雲端失聯退本機", out is not None and d >= 1, (out, w, d))

# 2. 歷史回測：viewer 讀不到雲端也讀不到本機
for role in ("viewer", None):
    _role[0] = role
    for mode in ("ok", "down"):
        MODE["cloud"] = mode
        check(f"{role}/{mode} 歷史清單為空", h.list_backtest_runs().empty)
        check(f"{role}/{mode} 歷史明細為空", h._bt_load_signals(1).empty)
MODE["cloud"] = "ok"

# 3. 寫入與 RPC
ADMIN_ONLY_WRITE = ["broker_flows", "big_holder_history", "inst_holding", "news_items", "system_config", "user_state",
                    "system_portfolio", "backtest_runs", "industry_pe_stats"]
for role in ("viewer", None):
    _role[0] = role
    for t in ADMIN_ONLY_WRITE:
        _, w, _d = writes(lambda: [getattr(c.table(t), m)({"a": 1}).execute() for m in ("insert", "update", "upsert")] + [c.table(t).delete().execute()])
        check(f"{role} 不可寫 {t}", w == 0, WRITES[-4:])
    for t in ("perf_log", "warcard_cache", "live_quote_cache"):
        _, w, _d = writes(lambda: c.table(t).delete().execute()); check(f"{role} 不可刪 {t}", w == 0)
    _, w, _d = writes(lambda: c.table("app_data_cache").upsert({"cache_key": "private:x", "value": 1}).execute()); check(f"{role} 不可寫任意快取鍵", w == 0)
    # 【R66】公開快取也不可寫（預熱除外）；日誌只能新增
    for t in ("warcard_cache", "live_quote_cache", "app_data_cache"):
        _, w, _d = writes(lambda: [getattr(c.table(t), m)({"cache_key": "revenue:2330"}).execute() for m in ("insert", "upsert")])
        check(f"{role} 不可寫快取 {t}", w == 0)
    for t in ("perf_log", "data_source_health_log"):
        _, w, _d = writes(lambda: c.table(t).insert({"a": 1}).execute()); check(f"{role} 可新增日誌 {t}", w == 1)
        _, w, _d = writes(lambda: c.table(t).upsert({"a": 1}).execute()); check(f"{role} 不可覆蓋日誌 {t}", w == 0)
    for fn in ("get_stats", "do_write"):
        _, w, _d = writes(lambda: c.rpc(fn).execute()); check(f"{role} rpc {fn} 拒絕", w == 0)
    for a in ("storage", "postgrest"):
        check(f"{role} 不可繞過代理 {a}", getattr(c, a, None) != f"raw-{a}")
# 原始工作執行緒（沒有身分）
_role[0] = None; before = len(WRITES)
th = threading.Thread(target=lambda: c.table("broker_flows").insert({"a": 1}).execute()); th.start(); th.join()
check("raw worker 不可寫", len(WRITES) == before)
_role[0] = "viewer"; before = len(WRITES)
h._sb_safe(lambda: c.table("system_config").upsert({"config_key": "x"}).execute()); check("_sb_safe viewer 不可寫", len(WRITES) == before)
_role[0] = "admin"; before = len(WRITES)
h._sb_safe(lambda: c.table("system_config").upsert({"config_key": "x"}).execute()); check("_sb_safe admin 可寫", len(WRITES) == before + 1)

# 4. 可信排程：需明示宣告，且只在沒有網頁程序時有效
_role[0] = None; _runtime[0] = False
_, w, _d = writes(lambda: c.table("system_portfolio").insert({"a": 1}).execute()); check("未宣告的無網頁程序不可寫", w == 0)
h.declare_trusted_process()
_, w, _d = writes(lambda: c.table("system_portfolio").insert({"a": 1}).execute()); check("宣告的排程可寫", w == 1)
_runtime[0] = True
_, w, _d = writes(lambda: c.table("system_portfolio").insert({"a": 1}).execute()); check("網頁程序內宣告無效", w == 0)

# 5. 讀取：逐表逐欄
SECRET = "SENTINEL-PRIVATE"
ADMIN_ONLY_READ = ["api_key_usage_snapshot", "backtest_runs", "backtest_signals", "cleanup_flags", "cost_calibration", "data_health_alerts",
    "data_source_health_log", "entry_rule_symbol_stats", "filter_backtest_weekly_results", "threshold_calibration_results",
    "ui_selftest_reports", "intraday_candidate_pool", "intraday_gate_results", "perf_log", "system_portfolio", "manual_paper_trades",
    "etf_trades", "system_run_log", "a_brand_new_table"]
for t in ADMIN_ONLY_READ: DATA[t] = [{"x": SECRET, "symbol": SECRET, "summary": "cmd_sym_stats"}]
DATA["inst_holding"] = [{"symbol": "2330", "foreign_buy": 1, "my_note": SECRET}]
DATA["overnight_scan_results"] = [{"symbol": "2330", "added_to_radar": SECRET, "sig": "ok"}]
DATA["app_data_cache"] = [{"cache_key": "private:x", "value": SECRET}, {"cache_key": "revenue:2330", "value": 5}]
DATA["system_config"] = [{"config_key": "bt_strategy_config", "config_value": SECRET}, {"config_key": "preheat_token", "config_value": SECRET}]
DATA["user_state"] = [{"state_key": "commander_main", "state_value": {"portfolio": {"2330": SECRET}, "pinned_stocks": {"2330": SECRET, SECRET: 1},
    "revenue_override": {"2330": {"yoy": 1.5, "month": "2026-11", "memo": SECRET}}}}]
DATA["premarket_brief"] = [{"brief_date": "d", "brief": {"us_line": "ok", "ai_overview": SECRET, "brand_new_key": SECRET, "source_status": SECRET,
    "calendar": {"own_flags": [SECRET], "meetings": []}, "picks": [{"symbol": "1", "own": True, "name": SECRET}, {"symbol": "2", "own": False, "extra": SECRET}]},
    "supplement": {"overview": SECRET, "own_flags": [SECRET]}}]
for role in ("viewer", None):
    _role[0] = role
    for t in ADMIN_ONLY_READ:
        check(f"{role} 讀不到 {t}", c.table(t).select("*").execute().data == [])
    for t in ("inst_holding", "overnight_scan_results", "user_state", "premarket_brief"):
        got = repr(c.table(t).select("*").execute().data); check(f"{role} {t} 無哨兵", SECRET not in got, got)
    check(f"{role} 公開欄位保留", c.table("inst_holding").select("*").execute().data == [{"symbol": "2330", "foreign_buy": 1}])
    check(f"{role} 公開快取可讀", c.table("app_data_cache").select("value").eq("cache_key", "revenue:2330").execute().data == [{"value": 5}] or
          c.table("app_data_cache").select("value").eq("cache_key", "revenue:2330").execute().data[0]["value"] == 5)
    check(f"{role} 私有快取不可讀", c.table("app_data_cache").select("value").eq("cache_key", "private:x").execute().data == [])
    check(f"{role} 快取未指定鍵不可讀", c.table("app_data_cache").select("*").execute().data == [])
    check(f"{role} 內部策略設定不可讀", c.table("system_config").select("*").eq("config_key", "bt_strategy_config").execute().data == [])
_role[0] = "viewer"
check("viewer 不可讀預熱 token", c.table("system_config").select("*").eq("config_key", "preheat_token").execute().data == [])
_role[0] = "admin"
check("admin 全讀", c.table("system_portfolio").select("*").execute().data[0]["x"] == SECRET)

# 6. 本機寫入函式入口
_role[0] = "viewer"
_, w, d = writes(lambda: h.safe_upsert_big_holder("2330", "2026-01-01", 50.0)); check("viewer 大戶比例不寫本機", w == 0 and d == 0, (w, d))

# 7. 唯讀登入的 session 清理
st.session_state.clear()
st.session_state.update(user_role="viewer", portfolio={"2330": SECRET}, pinned_stocks={"2330": SECRET}, observe_stocks={SECRET: 1},
                        revenue_override={"2330": {"memo": SECRET}}, dividend_override={}, bigholder_override={})
h.scrub_private_session()
check("viewer session 無哨兵", SECRET not in repr(dict(st.session_state)), dict(st.session_state))

# 8. 【R66】預熱身分：只能寫公開快取，經 carry_identity 帶到其他執行緒
_role[0] = "viewer"
h._TL.preheat = True
for t in ("warcard_cache", "live_quote_cache"):
    _, w, _d = writes(lambda: c.table(t).upsert({"a": 1}).execute()); check(f"預熱可寫 {t}", w == 1)
_, w, _d = writes(lambda: c.table("app_data_cache").upsert({"cache_key": "private:x"}).execute()); check("預熱仍不可寫任意快取鍵", w == 0)
_, w, _d = writes(lambda: c.table("system_portfolio").insert({"a": 1}).execute()); check("預熱不可寫私人表", w == 0)
later = h.carry_identity(lambda: c.table("warcard_cache").upsert({"a": 1}).execute())
h._TL.preheat = False; _role[0] = None
def _in_thread(fn):
    t = threading.Thread(target=fn); t.start(); t.join()
_, w, _d = writes(lambda: _in_thread(later)); check("callback 帶著預熱身分", w == 1)
_, w, _d = writes(lambda: _in_thread(h.carry_identity(lambda: c.table("warcard_cache").upsert({"a": 1}).execute())))
check("callback 不會憑空取得寫入權", w == 0)

# 9. 【R66】戰卡公開投影：巢狀私人欄位、釘選標籤、未列明的鍵都不外流
_role[0] = "viewer"
card = {"signal_text": "x", "score": 1, "blood_line": SECRET, "brand_new_key": SECRET,
        "weekly": {"trend": "up", "entry_price": SECRET, "deep": [{"holding_note": SECRET, "ok": 1}]}}
DATA["warcard_cache"] = [{"symbol": "2330", "trade_date": "d", "is_full": False, "payload": json.dumps(card)},
                         {"symbol": "2317", "trade_date": "d", "is_full": False, "payload": "not-json"}]
DATA["overnight_scan_results"] = [{"symbol": "2330", "card_snapshot": card}]
got = c.table("warcard_cache").select("*").execute().data
check("viewer 戰卡快取無私人值", SECRET not in repr(got), got)
check("viewer 戰卡保留公開欄位", json.loads(got[0]["payload"]) == {"signal_text": "x", "score": 1, "blood_line": "手動強制加入",
      "weekly": {"trend": "up", "deep": [{"ok": 1}]}}, got)
check("壞掉的戰卡不原樣回傳", got[1]["payload"] is None, got)
got = c.table("overnight_scan_results").select("*").execute().data
check("viewer 掃描快照無私人值", SECRET not in repr(got), got)
_role[0] = "admin"
check("admin 戰卡快取原樣", json.loads(c.table("warcard_cache").select("*").execute().data[0]["payload"])["blood_line"] == SECRET)

# 10. 【R66】戰卡的每個輸出欄位都要在公開清單裡（新增欄位時這裡會提醒）
src = os.path.dirname(os.path.abspath(__file__))
def _fn(path, name):
    return next(n for n in ast.parse(open(os.path.join(src, path), encoding="utf-8").read()).body
                if isinstance(n, ast.FunctionDef) and n.name == name)
keys = set()
for path, name in (("dashangdao.py", "calculate_signals_worker"), ("warroom_core.py", "compute_rule_features")):
    for n in ast.walk(_fn(path, name)):
        d = n.value if isinstance(n, ast.Return) else None
        if isinstance(d, ast.Dict):
            keys |= {k.value for k in d.keys if isinstance(k, ast.Constant)}
check("戰卡欄位都已分類", len(keys) > 60 and not keys - h.CARD_PUBLIC_KEYS - {"blood_line"}, (len(keys), sorted(keys - h.CARD_PUBLIC_KEYS)))

print(f"\n失敗 {len(FAILS)} 項")
sys.exit(1 if FAILS else 0)
