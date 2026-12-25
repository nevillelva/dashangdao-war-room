"""【R73-C】唯讀畫面／財報落後／ETF 股債配置／三種空狀態（合成資料、假資料庫、斷網；暫存副本內實跑整個 App）。
掃所有元素（含收合 expander 內容、表格、選項、help），不是只看可見文字。"""
import json, os, re, shutil, sys, tempfile, threading

SRC = os.path.dirname(os.path.abspath(__file__))
APP = tempfile.mkdtemp(prefix="r73ui_")
shutil.copytree(SRC, APP, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "54088_*", "__pycache__"))
os.chdir(APP); sys.path = [APP] + [p for p in sys.path if os.path.abspath(p or ".") != SRC]
os.environ.pop("WARROOM_UNIFIED_CENTERS", None)
import r65_fake_env as env
env.install(); env.MODE["quote"] = "ok"
import r73_seed
r73_seed.seed(env)
from streamlit.testing.v1 import AppTest
from google.protobuf.json_format import MessageToDict
import dashangdao_helpers as H
import warroom_core as W

# 【R74】即時訊號卡只在盤中時段渲染；不固定時間的話，台北收盤後／清晨跑 CI 會少掉訊號卡、兩項檢查失敗。
_gate_at = W.determine_active_intraday_gate
W.determine_active_intraday_gate = lambda now=None: _gate_at(W.datetime(2026, 12, 24, 10, 30, tzinfo=W.TAIPEI_TZ))

FAILS = []


def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {str(info)[:300]}"), flush=True)
    if not ok:
        FAILS.append(name)


def texts(node):
    out = []
    pr = getattr(node, "proto", None)
    if pr is not None and hasattr(pr, "DESCRIPTOR"):
        out.append(json.dumps(MessageToDict(pr), ensure_ascii=False))
    for c in (getattr(node, "children", None) or {}).values():
        out.extend(texts(c))
    return out


def screen(at):
    out = texts(at._tree)
    for d in at.dataframe:
        try:
            out.append(d.value.to_csv())
        except Exception:
            pass
    txt = "\n".join(out)
    return re.sub(r'"(data|arrowData|styler|url|id)": *"[^"]{40,}"', "", txt)


def app(role):
    at = AppTest.from_file(os.path.join(APP, "dashangdao.py"), default_timeout=600)
    at.secrets["radar_secrets"] = {"commander_pin": env.ADMIN_PIN, "viewer_pin": env.VIEWER_PIN}
    at.secrets["supabase"] = {"SUPABASE_URL": "http://x.invalid", "SUPABASE_KEY": "k"}
    at.run()
    at.text_input(key="login_pin_input").set_value(env.ADMIN_PIN if role == "admin" else env.VIEWER_PIN)
    next(b for b in at.button if "登入作戰室" in b.label).click(); at.run()
    for t in threading.enumerate():
        if t.name == "boot_sync":
            t.join(60)
    return at


def pages(at):
    res = {}
    for nav in list(at.radio(key="main_nav_section").options):
        at.radio(key="main_nav_section").set_value(nav); at.run()
        for _ in range(4):
            ts = [t for t in at.toggle if not t.value and t.label.startswith("▸")]
            if not ts:
                break
            for t in ts:
                t.set_value(True)
            at.run()
        if nav.endswith("情報覆盤"):
            at.button(key="fh_screener_btn").click(); at.run()
        res[nav[2:]] = screen(at)
        check(f"{nav} 無例外", not at.exception, [e.value for e in at.exception])
        errs = [e.value for e in at.error]
        check(f"{nav} 無紅色錯誤框", not errs, errs)
    return res


# ---- 唯讀 ----
v = pages(app("viewer"))
ALL_V = "\n".join(v.values())
for bad in ("19.8%", "bt_strategy_config", "regime_gate", "old_score_v2_dechase", "GitHub Actions", "system_scheduler", "bt_nightly",
            "symbol_stats", "backtest_cmd_rules", "entry_rule_symbol_stats", "stage_financial_health_scan", "etf_price_sync",
            "Telegram", "門檻校準", "門檻參數調整", "收縮後勝率", "勝率 70%", "勝率 41%", "勝率 53%", "勝率 48～53%", "勝率約五成",
            "尚無掃描紀錄", "目前還沒有任何回測規則的紀錄", "手動模擬倉", "我的持倉", "持倉提醒", "持倉／雷達", "持倉雷達", "持倉+雷達",
            "持倉/雷達", '"持倉"', "持倉管理", "貼上投信公告", "手動補充價格", "稅費設定\\n**債券", "確認此檔為海外利息"):
    hit = [k for k, t in v.items() if bad in t]
    check(f"唯讀全站不出現「{bad}」", not hit, hit)
check("唯讀回測規則區說明僅管理者可見", "僅管理者可見" in v["策略回測"], "")
check("唯讀仍有雷達／觀察篩選", '"雷達"' in v["盤中作戰"] and '"觀察"' in v["盤中作戰"])
check("唯讀隔夜掃描清單仍在", "隔夜自動掃描" in v["盤中作戰"] and "做多主力：查3∧查2（1檔）" in v["盤中作戰"])
check("唯讀掃描表不含回測績效欄", "最佳持有勝率" not in ALL_V and "勝率 41%" not in ALL_V)
check("唯讀股債配置有價格表與試算鈕", "最後同步日" in v["ETF月配"] and "試算股債配置" in v["ETF月配"], v["ETF月配"][-300:])
check("唯讀股債配置註明不需帳戶", "不需要持倉或買賣紀錄" in v["ETF月配"])
check("財務篩選顯示季度／抓取日／狀態", all(s in v["情報覆盤"] for s in ("抓取日", "資料季度", "同步落後", "2026-10-05")), v["情報覆盤"][-600:])

# ---- 管理者：功能保留 ----
a = pages(app("admin"))
ALL_A = "\n".join(a.values())
for good in ("19.8%", "bt_strategy_config", "手動模擬倉", "我的持倉與領息", "買賣紀錄", '"持倉"', "持倉雷達", "貼上投信公告",
             "手動補充價格", "門檻參數調整", "隔夜自動掃描", "最佳持有勝率", "抱約 60 個交易日", "不要當買進訊號", "最近一次掃描", "明日（下一個交易日）開盤進場名單", "單檔歷史勝率"):
    check(f"管理者仍看得到「{good}」", good in ALL_A)

# ---- 唯讀資料層：同樣的內部資料透過 client 也拿不到 ----
g = H.ViewerGuardedClient(env._Client())
for t, col, key in (("system_config", "config_key", "bt_last_scan"), ("system_config", "config_key", "bt_strategy_config"),
                    ("system_portfolio", None, None), ("entry_rule_symbol_stats", None, None), ("threshold_calibration_results", None, None),
                    ("filter_backtest_weekly_results", None, None), ("ui_selftest_reports", None, None), ("etf_trades", None, None),
                    ("manual_paper_trades", None, None)):
    q = g.table(t).select("*")
    if col:
        q = q.eq(col, key)
    check(f"資料層：身分不明／唯讀讀不到 {t} {key or ''}", q.execute().data == [])
got = g.table("system_config").select("config_value").eq("config_key", "etf_price_sync_state_v1").execute().data
check("資料層：ETF 價格同步日期（公開市場資料）可讀", bool(got), got)
check("資料層：價格跳動查證資料可讀、查證人欄位不給", [sorted(r) for r in g.table("etf_price_qc").select("*").execute().data] == [["evidence", "factor", "jump_date", "source_url", "status", "symbol"]])

# ---- 管理者的三種空狀態 ----
for label, mutate, want in (
        ("無紀錄", lambda: (env.TABLES.__setitem__("system_portfolio", []), r73_seed.drop_cfg(env, "bt_last_scan")),
         ("尚無掃描紀錄", "目前還沒有任何回測規則的紀錄")),
        ("來源錯誤", lambda: r73_seed.FAIL_TABLES.update({"system_portfolio", "system_config:bt_last_scan"}),
         ("掃描紀錄讀取失敗", "持倉紀錄讀取失敗"))):
    mutate()
    import streamlit as st
    st.cache_data.clear()
    at = app("admin")
    at.radio(key="main_nav_section").set_value("📊 策略回測"); at.run()
    t = screen(at)
    for w in want:
        check(f"管理者{label}：顯示「{w}」", w in t)
    if label == "來源錯誤":
        check("來源錯誤時不說「沒有紀錄」", "尚無掃描紀錄" not in t and "目前還沒有任何回測規則的紀錄" not in t)
r73_seed.FAIL_TABLES.clear()

# ---- 股債配置：沒有價格／來源失敗 ----
for label, mutate, want, never in (
        ("沒有同步紀錄", lambda: r73_seed.drop_cfg(env, "etf_price_sync_state_v1"), "尚未有價格資料", "讀取失敗"),
        ("來源失敗", lambda: r73_seed.FAIL_TABLES.add("system_config:etf_price_sync_state_v1"), "價格同步狀態讀取失敗", "尚未有價格資料")):
    mutate()
    st.cache_data.clear()
    at = app("viewer")
    at.radio(key="main_nav_section").set_value("💰 ETF月配"); at.run()
    t = screen(at)
    check(f"股債配置{label}：顯示「{want}」且不混用", want in t and never not in t, t[-400:])
r73_seed.FAIL_TABLES.clear()
r73_seed.seed(env); st.cache_data.clear()
env.TABLES["etf_price_daily"] = [r for r in env.TABLES["etf_price_daily"] if r["symbol"] != "00679B"]
at = app("viewer")
at.radio(key="main_nav_section").set_value("💰 ETF月配"); at.run()
at.button(key="etf_pf_btn").click(); at.run()
t = screen(at)
check("選到沒有價格的 ETF：指出是哪一檔、不造價格", "00679B" in t and "沒有價格資料" in t and "年化報酬%" not in "".join(x for x in texts(at._tree) if "股債組合" in x), t[-400:])

print("失敗", len(FAILS))
os.chdir("/"); shutil.rmtree(APP, ignore_errors=True)
sys.stdout.flush(); os._exit(1 if FAILS else 0)
