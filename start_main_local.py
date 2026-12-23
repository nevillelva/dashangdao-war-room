# -*- coding: utf-8 -*-
"""【R56】在本機啟動戰情室主介面。

用法：python start_main_local.py [--mode auto|existing|standin] [--port 8600] [--dir 執行目錄]
auto：有既有本地設定（.streamlit/secrets.toml）就照平常方式啟動，沒有就用本機測試替身。只檢查設定檔在不在，不讀、不印內容。
standin：同一支 dashangdao.py，登入碼隨機產生並印在終端機；不連資料庫與外網，資料寫在執行目錄。不是正式上線驗收。
需要 requirements.txt 的套件（Python 3.11）。
"""
import argparse
import os
import secrets
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS = [os.path.join(HERE, ".streamlit", "secrets.toml"), os.path.join(os.path.expanduser("~"), ".streamlit", "secrets.toml")]
KEEP_ENV = ("PATH", "LANG", "LC_ALL", "TZ", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT", "VIRTUAL_ENV", "LD_LIBRARY_PATH")


def pick_mode(mode, settings=None):
    have = any(os.path.isfile(p) for p in (SETTINGS if settings is None else settings))
    if mode == "existing" and not have:
        raise SystemExit("找不到既有本地設定 .streamlit/secrets.toml")
    return mode if mode != "auto" else "existing" if have else "standin"


def prepare(folder, port):
    """建立替身的執行目錄與設定；環境變數只留執行必要的幾項，不把外面的金鑰帶進去。"""
    folder = os.path.abspath(folder)
    os.makedirs(folder, exist_ok=True)
    admin, viewer = "admin-" + secrets.token_hex(4), "viewer-" + secrets.token_hex(4)
    sec = os.path.join(folder, "standin_secrets.toml")
    with open(sec, "w", encoding="utf-8") as f:
        f.write(f'# 本機測試碼，不是正式帳密\n[radar_secrets]\ncommander_pin = "{admin}"\nviewer_pin = "{viewer}"\n')
    env = {k: os.environ[k] for k in KEEP_ENV if k in os.environ}
    env.update(HOME=folder, USERPROFILE=folder, PYTHONUTF8="1", RESEARCH_IMPORT_STORE=os.path.join(folder, "research_import_store"))
    cmd = [sys.executable, "-m", "streamlit", "run", os.path.join(HERE, "main_standin_r56.py"), "--server.address", "127.0.0.1", "--server.port", str(port),
           "--server.headless", "true", "--server.fileWatcherType", "none", "--server.maxUploadSize", "50",
           "--browser.gatherUsageStats", "false", "--secrets.files", sec]
    return {"dir": folder, "admin": admin, "viewer": viewer, "env": env, "cmd": cmd, "url": f"http://127.0.0.1:{port}"}


def main(argv=None):
    ap = argparse.ArgumentParser(description="本機啟動戰情室主介面")
    ap.add_argument("--mode", choices=("auto", "existing", "standin"), default="auto")
    ap.add_argument("--port", type=int, default=8600)
    ap.add_argument("--dir", help="替身的執行目錄；不填就用新的暫存目錄")
    a = ap.parse_args(argv)
    if pick_mode(a.mode) == "existing":
        print("使用既有本地設定啟動。這會連到設定檔裡的資料庫。", flush=True)
        return subprocess.call([sys.executable, "-m", "streamlit", "run", "dashangdao.py", "--server.address", "127.0.0.1", "--server.port", str(a.port)], cwd=HERE)
    p = prepare(a.dir or tempfile.mkdtemp(prefix="warroom_standin_"), a.port)
    print(f"本機測試替身（不是正式環境）\n網址：{p['url']}\n管理者登入碼：{p['admin']}\n唯讀登入碼：{p['viewer']}\n執行目錄：{p['dir']}\n結束：Ctrl+C", flush=True)
    return subprocess.call(p["cmd"], cwd=p["dir"], env=p["env"])


if __name__ == "__main__":
    raise SystemExit(main())
