"""R71 整合入口（績效中心／研究中心）離線測試：合成資料、假資料庫、斷網；在暫存副本內實跑整個 App。
開關關閉：導覽與內容不變；開啟：管理者看得到兩個中心且只跑選中的面板；唯讀看不到績效中心與任何私人面板。
另驗 MOPS 季度統計只在快取過期時整表讀取（原本側欄每次重跑都整表分頁讀）。"""
import json, os, re, shutil, sys, tempfile, threading

SRC = os.path.dirname(os.path.abspath(__file__))
APP = tempfile.mkdtemp(prefix="r71hub_")
shutil.copytree(SRC, APP, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "54088_*", "__pycache__"))
os.chdir(APP); sys.path = [APP] + [p for p in sys.path if os.path.abspath(p or ".") != SRC]
os.environ.pop("WARROOM_UNIFIED_CENTERS", None)
import r65_fake_env as env
env.install()
READS = []
_exec = env._Query.execute


def _counted(self):
    if self.op == "select":
        READS.append(self.t)
    return _exec(self)


env._Query.execute = _counted
env.TABLES["mops_financial_snapshot"] = [{"id": i, "year_roc": 115, "season": 2} for i in range(37)]
from streamlit.testing.v1 import AppTest
from google.protobuf.json_format import MessageToDict
import dashangdao_helpers  # noqa: F401

FAILS = []
BASE_NAV = ["🔴 盤中作戰", "📊 策略回測", "📖 情報覆盤", "💰 ETF月配", "📰 早盤情報"]
PERF, LAB = "📈 績效中心", "🧪 研究中心"
PRIVATE = {"lz_952c4d61", "lz_df155485", "lz_b5bc8cda", "lz_4f4d7af2", "lz_strategy_monitor", "lz_bt_lab", "lz_bcb57346", "lz_paper_daily"}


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
    txt = re.sub(r'"(data|arrowData|styler|url|id)": *"[^"]{40,}"', "", "\n".join(texts(at._tree)))   # 同 test_r65_gate：去掉元件雜湊與長小數
    return re.sub(r"\d+\.\d{6,}", "", txt)


def app(role, flag=None):
    at = AppTest.from_file(os.path.join(APP, "dashangdao.py"), default_timeout=600)
    at.secrets["radar_secrets"] = dict({"commander_pin": env.ADMIN_PIN, "viewer_pin": env.VIEWER_PIN},
                                       **({} if flag is None else {"unified_centers": flag}))
    at.secrets["supabase"] = {"SUPABASE_URL": "http://x.invalid", "SUPABASE_KEY": "k"}
    at.run()
    at.text_input(key="login_pin_input").set_value(env.ADMIN_PIN if role == "admin" else env.VIEWER_PIN)
    next(b for b in at.button if "登入作戰室" in b.label).click(); at.run()
    for t in threading.enumerate():
        if t.name == "boot_sync":
            t.join(60)
    return at


def go(at, nav):
    at.radio(key="main_nav_section").set_value(nav); at.run()
    check(f"{nav} 無例外", not at.exception, [e.value for e in at.exception])


def nav_of(at):
    return list(at.radio(key="main_nav_section").options)


def lazy_keys(at):
    return {t.key for t in at.toggle if str(t.key).startswith("lz_")}


# ── 開關關閉 ──
for flag in (None, "", "0", "false", "off"):
    at = app("admin", flag)
    check(f"關閉({flag!r}) 導覽與原本相同", nav_of(at) == BASE_NAV, nav_of(at))
go(at, "📊 策略回測")
check("關閉時策略回測面板都在", PRIVATE | {"lz_3a0fff09", "lz_67366c97"} <= lazy_keys(at), lazy_keys(at))
check("關閉時沒有中心字樣", "績效中心" not in screen(at) and "研究中心" not in screen(at))
check("關閉時回測規則區塊仍在", any("回測驗證規則" in e.label for e in at.expander))

# ── MOPS 季度統計：重跑不得再整表讀 ──
check("MOPS 季度統計內容正確", "民國115年第二季：**37** 檔" in screen(at))
READS.clear(); at.run(); at.run()
check("重跑兩次 MOPS 整表讀取 0 次", READS.count("mops_financial_snapshot") == 0, READS)

# ── 管理者開啟 ──
at = app("admin", "1")
check("開啟後管理者多兩個中心、原入口保留", nav_of(at) == BASE_NAV[:2] + [PERF, LAB] + BASE_NAV[2:], nav_of(at))
go(at, "📊 策略回測")
check("開啟後原策略回測面板仍完整", PRIVATE | {"lz_3a0fff09", "lz_67366c97"} <= lazy_keys(at), lazy_keys(at))
env.TABLES["nightly_analysis_report"][0]["run_date"] = env.TODAY
check("原頁仍有隔夜報告", any("哨兵報告" in e.label for e in at.expander))
for nav, want in ((PERF, {"每日檢討": "lz_paper_daily", "勝率報表": "lz_952c4d61", "模擬倉": "lz_df155485", "累計損益": "lz_b5bc8cda",
                          "風險體檢": "lz_4f4d7af2", "偏離監控": "lz_strategy_monitor"}),
                  (LAB, {"自助回測": "lz_bt_lab", "訊號實驗室": "lz_3a0fff09", "情報與選股": "lz_bcb57346"})):
    go(at, nav)
    pick = at.radio(key="ui_hub_pick_" + nav[2:])
    check(f"{nav} 分頁齊全", list(pick.options) == list(want), pick.options)
    check(f"{nav} 不混入回測規則區塊", not any("回測驗證規則" in e.label or "單檔歷史勝率" in e.label for e in at.expander))
    for lab in want:
        READS.clear()
        at.radio(key="ui_hub_pick_" + nav[2:]).set_value(lab); at.run()
        check(f"{nav}/{lab} 無例外", not at.exception, [e.value for e in at.exception])
        s = screen(at)
        check(f"{nav}/{lab} 直接展開、不再多一層開關", not lazy_keys(at), lazy_keys(at))
        check(f"{nav}/{lab} 有口徑說明", "口徑" in s)
        check(f"{nav}/{lab} 不重複顯示隔夜報告", not any("哨兵報告" in e.label for e in at.expander))
        if lab == "每日檢討":
            check("每日檢討有畫面、未啟用時說清楚", "還沒有檢討報告" in s, s[:200])
        if lab in ("模擬倉", "累計損益", "風險體檢"):
            check(f"{lab} 說明已是統一口徑（影子單不計入）", "影子單不計入" in s and "含當沖影子單" not in s)
        if lab == "勝率報表":
            check("勝率報表有內容", "回測規則(穿山惡龍" in s or "統計範圍" in s)
            check("只跑選中的面板（system_portfolio 只查 1 次）", READS.count("system_portfolio") == 1, READS)
        if lab == "訊號實驗室":
            check("訊號實驗室有內容", any(b.key == "bt_run_btn" for b in at.button))
go(at, "📊 策略回測")
check("離開中心後恢復原面板開關", "lz_952c4d61" in lazy_keys(at), lazy_keys(at))

# ── 唯讀開啟 ──
vt = app("viewer", "1")
check("唯讀沒有績效中心", PERF not in nav_of(vt) and LAB in nav_of(vt), nav_of(vt))
go(vt, LAB)
check("唯讀研究中心只有訊號實驗室", list(vt.radio(key="ui_hub_pick_研究中心").options) == ["訊號實驗室"])
s = screen(vt)
check("唯讀研究中心無哨兵", not [x for x in env.SENTINELS if x in s], [x for x in env.SENTINELS if x in s])
check("唯讀看不到私人面板名稱", not any(x in s for x in ("自助回測", "模擬倉每日檢討", "勝率報表：", "系統自主選股模擬倉", "資金曲線", "情報來源準確度 & 選股勝率PK")))
# 竄改狀態也進不去
import ui_hub
import streamlit as st
check("函式層：唯讀不可進績效中心", ui_hub.resolve("績效中心", admin=False, on=True) == ("績效中心", None))
check("函式層：關閉時不可進中心", ui_hub.resolve("績效中心", admin=True, on=False) == ("績效中心", None))
check("函式層：唯讀選不到私人面板", ui_hub.panels("研究中心", admin=False) == [p for p in ui_hub.HUBS["研究中心"] if p.key == "lz_3a0fff09"])
src = open(os.path.join(APP, "dashangdao.py"), encoding="utf-8").read()
i, j = src.index("if key in ADMIN_ONLY_PANELS and not is_admin()"), src.index("_uh.is_selected(")
check("權限檢查在中心判斷之前", i < j)
check("所有私人面板鍵都在 ADMIN_ONLY", all(f'"{k}"' in src[src.index("ADMIN_ONLY_PANELS"):src.index("def _lazy_panel")] for k in PRIVATE))

print(f"\n失敗 {len(FAILS)} 項：{FAILS[:20]}")
os.chdir("/"); shutil.rmtree(APP, ignore_errors=True)
sys.stdout.flush()
os._exit(1 if FAILS else 0)
