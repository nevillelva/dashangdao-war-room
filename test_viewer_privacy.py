# 唯讀帳號資料隔離：持倉成本／張數／損益不得進到 viewer session（假資料庫，不連網）
import ast, re
import dashangdao_helpers as h


class Q:
    def __init__(s, db, name): s.db, s.name, s.op = db, name, "select"
    def __getattr__(s, m):
        def f(*a, **k):
            if m in ("insert", "update", "upsert", "delete"): s.op = m
            return s
        return f
    def execute(s):
        if s.op != "select": s.db.writes.append((s.op, s.name))
        class R: pass
        r = R(); r.data = [dict(x) for x in s.db.rows.get(s.name, [])]; r.count = len(r.data)
        return r


class Fake:
    def __init__(s):
        s.writes = []
        s.rows = {
            "system_portfolio": [{"symbol": "1111", "entry_price": 10, "shares": 3, "realized_pnl": 5}],
            "manual_paper_trades": [{"lots": 1}], "manual_trade_log": [{"pnl": 1}], "etf_trades": [{"price": 1}],
            "portfolio_value_snapshot": [{"v": 1}], "nightly_analysis_report": [{"c": 1}], "system_run_log": [{"note": "x"}],
            "overnight_flip_positions": [{"x": 1}], "watchlist_entry_log": [{"x": 1}], "some_new_table": [{"x": 1}],
            "mops_events": [{"symbol": "2222"}],
            "user_state": [{"state_value": {"pinned_stocks": {"2222": "a"}, "observe_stocks": {"3333": "b"},
                                            "portfolio": {"1111": {"entry_price": 10, "qty": 3}},
                                            "intelligence_pool": {"1111": 1}, "analysis_history": {"1111": "成本10"}}}],
            "system_config": [{"config_value": "v"}],
            "premarket_brief": [{"brief_date": "d", "brief": {"picks": [{"symbol": "1111", "own": True}, {"symbol": "2222", "own": False}],
                                                            "calendar": {"own_flags": ["甲(1111)"], "meetings": [1]}, "ai_overview": "甲"},
                                 "supplement": {"picks": [{"symbol": "1111", "own": True}], "own_flags": ["甲(1111)"], "overview": "甲", "news": [{"title": "甲"}]}}],
        }
    def table(s, n): return Q(s, n)


PRIVATE = ["system_portfolio", "manual_paper_trades", "manual_trade_log", "etf_trades", "portfolio_value_snapshot",
           "nightly_analysis_report", "system_run_log", "overnight_flip_positions", "watchlist_entry_log", "some_new_table"]
h._runtime_exists = lambda: True          # 模擬在 Streamlit 網頁程序內
fake = Fake(); c = h.ViewerGuardedClient(fake)
h.SUPABASE_CONN, h.SUPABASE_ENABLED = c, True
rd = lambda t: c.table(t).select("*").eq("a", 1).order("a").execute().data
cfg = lambda k: c.table("system_config").select("config_value").eq("config_key", k).limit(1).execute().data

for role in ("viewer", None):              # None＝判斷不出身分，一律當外人
    h._TL.role = role
    for t in PRIVATE:
        assert rd(t) == [], (role, t)
h._TL.role = "viewer"
assert rd("mops_events") == [{"symbol": "2222"}]
us = rd("user_state")[0]["state_value"]
assert set(us) == {"pinned_stocks", "observe_stocks"}, us
assert cfg("div_yield_min") and cfg("trail_stop_enabled")
for k in ("risk_breaker_v1", "strategy_monitor_v1", "system_pick_daily_capital", "preheat_token", "bt_last_scan", "new_key"):
    assert cfg(k) == [], k
row = rd("premarket_brief")[0]
assert "1111" not in str(row) and "甲" not in str(row), row
assert [p["symbol"] for p in row["brief"]["picks"]] == ["2222"] and row["brief"]["calendar"]["meetings"] == [1]
h._TL.role = None
assert cfg("preheat_token"), "登入前仍要讀得到預熱 token"

# 寫入：經 _sb_safe 的工作執行緒也必須擋得住
for role in ("viewer", None):
    h._TL.role = role; fake.writes.clear()
    h._sb_safe(lambda: c.table("user_state").upsert({}).execute())
    h._sb_safe(lambda: c.table("system_portfolio").delete().execute())
    assert fake.writes == [], (role, fake.writes)
    h._sb_safe(lambda: c.table("perf_log").insert({}).execute())
    assert fake.writes == [("insert", "perf_log")]

# 管理者經 _sb_safe 不受影響
h._TL.role = "admin"; fake.writes.clear()
assert h._sb_safe(lambda: rd("system_portfolio"))[1], "admin 要讀得到持倉"
assert "portfolio" in h._sb_safe(lambda: rd("user_state"))[1][0]["state_value"]
h._sb_safe(lambda: c.table("user_state").upsert({}).execute())
assert fake.writes == [("upsert", "user_state")]

# 排程（沒有網頁程序）不受影響
h._TL.role = None; h._runtime_exists = lambda: False
assert rd("system_portfolio") == [], "未宣告的程序不可全讀"
h.declare_trusted_process()
assert rd("system_portfolio") and cfg("risk_breaker_v1")

# 快取是跨使用者共用的：會讀私有／遮蔽資料的快取函式必須用身分當快取鍵
bad = []
for f in ("dashangdao.py", "dashangdao_helpers.py", "etf_tab.py", "premarket_tab.py", "bt_lab_tab.py"):
    src = open(f, encoding="utf-8").read()
    for n in ast.walk(ast.parse(src)):
        if isinstance(n, ast.FunctionDef) and any("cache_data" in ast.unparse(d) for d in n.decorator_list):
            seg = ast.get_source_segment(src, n)
            tables = set(re.findall(r'table\(\s*["\'](\w+)["\']\s*\)\s*\.select', seg))   # 只看讀取
            private = {t for t in tables if t not in h.VIEWER_READABLE_TABLES or t in ("user_state", "premarket_brief")}
            if private and "role" not in [a.arg for a in n.args.args]:
                bad.append((f, n.name, sorted(private)))
assert not bad, bad

# 進入 viewer session 時清掉持倉（本機存檔／前一位登入者殘留）
class SS(dict):
    __getattr__ = dict.get
    def __setattr__(s, k, v): s[k] = v
real = h.st.session_state
try:
    h.st.session_state = SS(user_role="viewer", portfolio={"1111": 1}, analysis_history={"1111": 1},
                            intelligence_pool={"1111": 1}, pf_full_compute_cache={"x": 1}, pinned_stocks={"2222": 1})
    h.scrub_private_session()
    s = h.st.session_state
    assert s["portfolio"] == {} and s["analysis_history"] == {} and s["intelligence_pool"] == {}
    assert "pf_full_compute_cache" not in s and s["pinned_stocks"] == {"2222": "觀察清單"}
    h.st.session_state = SS(user_role="admin", portfolio={"1111": 1}); h.scrub_private_session()
    assert h.st.session_state["portfolio"] == {"1111": 1}
finally:
    h.st.session_state = real
src = open("dashangdao.py", encoding="utf-8").read()
assert re.search(r"^require_login\(\)\nscrub_private_session\(\)", src, re.M), "登入後要立刻清除"
assert "st.session_state.clear()" in src.split('st.button("🚪 登出"')[1][:300], "登出要清空 session"
print("OK 唯讀資料隔離")
