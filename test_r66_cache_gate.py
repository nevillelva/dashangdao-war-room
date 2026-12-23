"""R66 整頁閘門：報價成功情境下的快取寫入。離線、合成資料；任何一項不符即非零結束。
唯讀一般登入 0 次快取寫入；管理者寫入的戰卡不含任何人的釘選標籤；開盤前預熱仍能暖快取。"""
import json, os, shutil, sys, tempfile, threading

SRC = os.path.dirname(os.path.abspath(__file__))
APP = tempfile.mkdtemp(prefix="r66gate_")
shutil.copytree(SRC, APP, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "54088_*", "__pycache__"))
os.chdir(APP); sys.path = [APP] + [p for p in sys.path if os.path.abspath(p or ".") != SRC]
import r65_fake_env as env
env.MODE["quote"] = "ok"
env.install()
from streamlit.testing.v1 import AppTest

FAILS = []
CACHE = {"warcard_cache", "live_quote_cache", "app_data_cache"}


def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {str(info)[:300]}"), flush=True)
    if not ok:
        FAILS.append(name)


def new_app(params=None):
    at = AppTest.from_file(os.path.join(APP, "dashangdao.py"), default_timeout=600)
    at.secrets["radar_secrets"] = {"commander_pin": env.ADMIN_PIN, "viewer_pin": env.VIEWER_PIN}
    at.secrets["supabase"] = {"SUPABASE_URL": "http://x.invalid", "SUPABASE_KEY": "k"}
    for k, v in (params or {}).items():
        at.query_params[k] = v
    at.run()
    return at


def login(role):
    at = new_app()
    at.text_input(key="login_pin_input").set_value(env.ADMIN_PIN if role == "admin" else env.VIEWER_PIN)
    next(b for b in at.button if "登入作戰室" in b.label).click(); at.run()
    check(f"{role} 登入成功", at.session_state["user_role"] == role)
    for t in threading.enumerate():
        if t.name == "boot_sync":
            t.join(60)
    return at


def cache_writes(start):
    return [w for w in env.WRITES[start:] if w[1] in CACHE]


def cards(start):
    rows = []
    for t, p in env.PAYLOADS[start:]:
        if t == "warcard_cache":
            rows += p if isinstance(p, list) else [p]
    return rows


def quote_shown(at):
    return any(str(env.QUOTE_PRICE) in str(d.value.to_csv()) for d in at.dataframe)


# 1. 唯讀先登入（快取是冷的，會自己算）：看得到合成報價，但一筆快取都不寫
w0 = len(env.WRITES)
at = login("viewer")
check("viewer 無例外", not at.exception, [e.value for e in at.exception])
check("viewer 看得到即時報價", quote_shown(at), [list(d.value.columns) for d in at.dataframe])
check("viewer 沒有下載按鈕", not at.get("download_button"))
check("viewer 快取寫入 0 次", not cache_writes(w0), cache_writes(w0))

# 2. 管理者：照常寫快取，寫入值不帶任何人的釘選標籤
w0, p0 = len(env.WRITES), len(env.PAYLOADS)
at = login("admin")
check("admin 無例外", not at.exception, [e.value for e in at.exception])
written = cards(p0)
check("admin 有寫戰卡快取", bool(written), cache_writes(w0))
labels = {json.loads(r["payload"]).get("blood_line") for r in written}
check("戰卡快取的標籤一律中性", labels == {"手動強制加入"}, labels)
check("戰卡快取沒有自由文字標籤", "哨兵標籤" not in repr(written))
check("admin 有寫即時報價快取", any(w[1] == "live_quote_cache" for w in cache_writes(w0)), cache_writes(w0))

# 3. 開盤前預熱（token 正確）仍能暖快取；token 錯誤停在登入頁、不寫
import streamlit as st
st.cache_data.clear()
w0, p0 = len(env.WRITES), len(env.PAYLOADS)
at = new_app({"preheat": env.PREHEAT_TOKEN})
check("預熱以唯讀身分進入", at.session_state["user_role"] == "viewer" and at.session_state["_preheat_mode"])
check("預熱無例外", not at.exception, [e.value for e in at.exception])
check("預熱有寫戰卡快取", bool(cards(p0)), cache_writes(w0))
check("預熱沒有寫私人表", not [w for w in env.WRITES[w0:] if w[1] not in CACHE | {"perf_log", "data_source_health_log"}], env.WRITES[w0:])
w0 = len(env.WRITES)
at = new_app({"preheat": "wrong"})
check("錯誤 token 不登入", "user_role" not in at.session_state.filtered_state or not at.session_state["user_role"])
check("錯誤 token 快取寫入 0 次", not cache_writes(w0), cache_writes(w0))

print(f"\n失敗 {len(FAILS)} 項：{FAILS}")
shutil.rmtree(APP, ignore_errors=True)
sys.stdout.flush()
os._exit(1 if FAILS else 0)
