"""R65 整頁驗收閘門（離線、合成資料）。任何一項不符即以非零結束。
在暫存副本內用 AppTest 實跑整個 App：管理者⇄唯讀同程序交替登入、五頁全部開關打開、唯讀逐一點按可按按鈕、
回測按鈕在雲端正常/拒絕/失聯下點按；比對哨兵、例外、Supabase 寫入、SQLite/JSON 內容與下載按鈕。"""
import hashlib, json, os, re, shutil, sqlite3, sys, tempfile, threading

SRC = os.path.dirname(os.path.abspath(__file__))
APP = tempfile.mkdtemp(prefix="r65gate_")
shutil.copytree(SRC, APP, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "54088_*", "__pycache__"))
os.chdir(APP); sys.path = [APP] + [p for p in sys.path if os.path.abspath(p or ".") != SRC]
import r65_fake_env as env
env.install()
from streamlit.testing.v1 import AppTest
import pyarrow as pa
from google.protobuf.json_format import MessageToDict
import dashangdao_helpers as H

FAILS = []
LOG_TABLES = {"perf_log", "data_source_health_log"}   # 唯讀只准新增日誌，快取一律不寫
REQUIRED_BUTTONS = ("強制重整畫面", "重新整理公開觀察清單", "執行回測", "執行完整濾網回測", "計算族群輪動", "開始篩選", "計算目前大盤位階")


def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {str(info)[:300]}"), flush=True)
    if not ok:
        FAILS.append(name)


def _texts(node):
    out = []
    pr = getattr(node, "proto", None)
    if pr is not None and hasattr(pr, "DESCRIPTOR"):
        out.append(json.dumps(MessageToDict(pr), ensure_ascii=False))
        stack = [pr]
        while stack:   # 表格資料在二進位欄位裡，解開成文字
            m = stack.pop()
            for field, val in m.ListFields():
                for v in ([val] if not hasattr(val, "append") else val):
                    if isinstance(v, bytes) and v:
                        try:
                            out.append(pa.ipc.open_stream(v).read_pandas().to_csv())
                        except Exception:
                            pass
                    elif hasattr(v, "ListFields"):
                        stack.append(v)
    for c in (getattr(node, "children", None) or {}).values():
        out.extend(_texts(c))
    return out


def screen(at):
    txt = "\n".join(_texts(at._tree))
    txt = re.sub(r'"(data|arrowData|styler|url|id)": *"[^"]{40,}"', "", txt)   # 二進位/元件 id
    return re.sub(r"\d+\.\d{6,}", "", txt)   # 版面比例等長小數


def hits(at):
    t = screen(at)
    return sorted(s for s in env.SENTINELS if s in t)


def local_state():
    h = hashlib.sha256()
    for f in ("54088_database.json",):
        h.update(open(f, "rb").read())
    if os.path.exists("54088_inst_history.db"):
        con = sqlite3.connect("54088_inst_history.db")
        for line in con.iterdump():
            h.update(line.encode())
        con.close()
    return h.hexdigest()


def private_writes(start):
    return [w for w in env.WRITES[start:] if w[1] not in LOG_TABLES or w[0] != "insert"]


def new_app():
    at = AppTest.from_file(os.path.join(APP, "dashangdao.py"), default_timeout=600)
    at.secrets["radar_secrets"] = {"commander_pin": env.ADMIN_PIN, "viewer_pin": env.VIEWER_PIN}
    at.secrets["supabase"] = {"SUPABASE_URL": "http://x.invalid", "SUPABASE_KEY": "k"}
    at.run()
    return at


def login(at, role):
    at.text_input(key="login_pin_input").set_value(env.ADMIN_PIN if role == "admin" else env.VIEWER_PIN)
    next(b for b in at.button if "登入作戰室" in b.label).click(); at.run()
    check(f"{role} 登入成功", at.session_state["user_role"] == role)
    for t in threading.enumerate():
        if t.name == "boot_sync":
            t.join(60)


def logout(at):
    """按登出後檢查舊 session 沒有殘留。AppTest 在 session 清空後仍留著舊元件樹（工具限制），
    所以回傳一個新的 AppTest，並把登出後僅存的 session 內容搬過去（同一瀏覽器分頁重新登入）。"""
    next(b for b in at.button if "登出" in b.label).click(); at.run()
    left = dict(at.session_state.filtered_state)
    check("登出後沒有登入身分", not left.get("authenticated") and not left.get("user_role"), list(left))
    private = {k: v for k, v in left.items() if any(x in repr(v) for x in env.SENTINELS)}
    check("登出後沒有管理者雲端資料殘留", not private, private)
    at2 = AppTest.from_file(os.path.join(APP, "dashangdao.py"), default_timeout=600)
    at2.secrets["radar_secrets"] = {"commander_pin": env.ADMIN_PIN, "viewer_pin": env.VIEWER_PIN}
    at2.secrets["supabase"] = {"SUPABASE_URL": "http://x.invalid", "SUPABASE_KEY": "k"}
    for k, v in left.items():
        if not k.startswith("$$") and k != "login_pin_input":
            try:
                at2.session_state[k] = v
            except Exception:
                pass
    at2.run()
    return at2


def pages(at):
    for nav in list(at.radio(key="main_nav_section").options):
        at.radio(key="main_nav_section").set_value(nav); at.run()
        for _ in range(3):
            off = [t for t in at.toggle if not t.value]
            if not off:
                break
            for t in off:
                t.set_value(True)
            at.run()
        yield nav


def downloads(at):
    return [e for e in at.get("download_button")]


def click_backtests(at, role):
    at.radio(key="main_nav_section").set_value(next(o for o in at.radio(key="main_nav_section").options if "策略回測" in o)); at.run()
    for t in [t for t in at.toggle if not t.value]:
        t.set_value(True)
    at.run()
    for key in ("bt_run_btn", "fb_run_btn"):
        for mode in ("ok", "refuse", "down"):
            env.MODE["cloud"] = mode
            w0, s0 = len(env.WRITES), local_state()
            at.button(key=key).click(); at.run()
            check(f"{role} {key} 雲端{mode} 無例外", not at.exception, [e.value for e in at.exception])
            saved = [w for w in env.WRITES[w0:] if w[1].startswith("backtest_")]
            if role == "viewer":
                check(f"viewer {key} 雲端{mode} 有算出結果、註明不儲存", "結果不儲存" in screen(at))
                check(f"viewer {key} 雲端{mode} Supabase 禁止寫入 0 次", not private_writes(w0), private_writes(w0))
                check(f"viewer {key} 雲端{mode} SQLite/JSON 不變", local_state() == s0)
                check(f"viewer {key} 雲端{mode} 無哨兵", not hits(at), hits(at))
            elif mode == "ok":
                check(f"admin {key} 可存雲端", bool(saved), env.WRITES[w0:])
            else:
                check(f"admin {key} 雲端{mode} 退本機", local_state() != s0)
        env.MODE["cloud"] = "ok"


def admin_round(at, label):
    seen, titles = set(), set()
    for nav in pages(at):
        check(f"{label} {nav} 無例外", not at.exception, [e.value for e in at.exception])
        if any(b.key == "key_usage_query_btn" for b in at.button):
            at.button(key="key_usage_query_btn").click(); at.run()
        seen |= set(hits(at))
        titles |= ops_shown(at)
    for s in ("9911", "9922", "9924", "哨兵", "55443322", "9933", "9944", "9966", "9977"):
        check(f"{label} 看得到哨兵 {s}（偵測有效）", s in seen, sorted(seen))
    check(f"{label} 看得到運維面板（偵測有效）", len(titles) >= 12, sorted(titles))
    check(f"{label} 有備份下載按鈕", any("下載" in str(d) for d in downloads(at)) or _has_download(at))
    return seen


def _has_download(at):
    for nav in pages(at):
        if downloads(at):
            return True
    return False


OPS_TITLES = ("補跑今日券商分點", "測試殘留資料清理", "資料健康監控", "FinMind token", "GITHUB_TOKEN", "官方 CSV 籌碼", "資料源健康度檢查",
              "資料源異常歷史", "資料庫完整度", "系統連線狀態", "大戶排程補救", "備份還原", "千張大戶（備用", "MOPS財報批次上傳",
              "金鑰使用量", "系統自主選股模擬倉", "自動排程風控履歷", "勝率報表", "資金曲線", "情報注入面板", "多因子權重", "主力成本校正")


def ops_shown(at):
    """運維／私人面板：比對折疊面板標題與連線狀態區塊（提示訊息裡提到面板名稱不算）。"""
    labels = " | ".join(str(e.label) for e in at.expander)
    return {t for t in OPS_TITLES if t in labels or (t == "系統連線狀態" and t in screen(at))}


def viewer_round(at, label):
    w_start = len(env.WRITES)
    clicked = []
    for nav in pages(at):
        check(f"{label} {nav} 無例外", not at.exception, [e.value for e in at.exception])
        check(f"{label} {nav} 哨兵 0 命中", not hits(at), hits(at))
        check(f"{label} {nav} 沒有下載按鈕", not downloads(at), downloads(at))
        if "盤中作戰" in nav:   # 本閘門全程斷網：缺報價必須明講抓不到，不可當成正常價格顯示
            check(f"{label} 缺報價有明確提示", "抓價失敗" in screen(at) or "抓不到" in screen(at))
        shown = sorted(ops_shown(at))
        check(f"{label} {nav} 沒有運維／私人面板", not shown, shown)
        todo = [(b.key, b.label) for b in at.button if not b.disabled and "登出" not in b.label and "登入" not in b.label]
        for key, lab in todo:
            match = [b for b in at.button if b.key == key and b.label == lab and not b.disabled]
            if not match:
                continue
            s0 = local_state()
            w0 = len(env.WRITES)
            match[0].click(); at.run()
            clicked.append(f"{nav}:{lab}")
            bad = (hits(at), [e.value[:200] for e in at.exception], private_writes(w0), local_state() != s0, downloads(at))
            if any(bad):
                check(f"{label} 按「{lab}」(哨兵/例外/禁止寫入/本機變動/下載)", False, bad)
            if at.radio(key="main_nav_section").value != nav:
                at.radio(key="main_nav_section").set_value(nav); at.run()
    check(f"{label} 逐一點按 {len(clicked)} 個按鈕後無違規", len(clicked) > 0 and not any("按「" in f and f.startswith(label) for f in FAILS))
    print(f"  {label} 點過：{clicked}")
    missing = [w for w in REQUIRED_BUTTONS if not any(w in c for c in clicked)]
    check(f"{label} 必要按鈕全部點到", not missing, missing)
    for k in ("portfolio", "analysis_history", "intelligence_pool"):
        check(f"{label} session {k} 為空", len(at.session_state[k]) == 0, at.session_state[k])
    check(f"{label} session 無哨兵", not [s for s in env.SENTINELS if s in repr({k: at.session_state[k] for k in
          ("pinned_stocks", "observe_stocks", "revenue_override", "dividend_override", "bigholder_override")})])
    check(f"{label} 整輪 Supabase 禁止寫入 0 次", not private_writes(w_start), private_writes(w_start))


# 預先放一筆本機歷史回測（模擬容器上殘留的管理者紀錄）
import dashangdao_helpers  # noqa: E402
at = new_app()
con = sqlite3.connect("54088_inst_history.db")
con.execute("insert into backtest_runs(run_time, stock_list, years, sample_count, mode) values('2026-12-01','9988',1,1,'technical')")
con.commit(); con.close()

# 同一程序：admin → logout → viewer → logout → admin
login(at, "admin"); admin_round(at, "A1-admin"); click_backtests(at, "admin"); at = logout(at)
login(at, "viewer"); viewer_round(at, "V1-viewer(admin之後)"); click_backtests(at, "viewer"); at = logout(at)
login(at, "admin"); admin_round(at, "A2-admin(viewer之後)"); at = logout(at)
# 全新瀏覽器分頁：唯讀先登入
at2 = new_app()
login(at2, "viewer"); viewer_round(at2, "V2-viewer(新分頁)")

print(f"\n失敗 {len(FAILS)} 項：{FAILS[:20]}")
shutil.rmtree(APP, ignore_errors=True)
sys.stdout.flush()
os._exit(1 if FAILS else 0)
