#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""【R76】一條命令啟動隔離候選版。

    python start_candidate.py                      # 資料缺漏情境（預設，最能看出保護有沒有作用）
    python start_candidate.py --scenario normal    # 資料完整；另有 empty（沒有紀錄）、fail（來源失敗）
    python start_candidate.py --strict-pe          # 同時開啟本益比候選策略（預設關，會改變選股）

需要 requirements.txt 的套件（Python 3.11）。程式複製到暫存目錄執行，帶不進真的密鑰與本機資料，只綁本機、不連外網；
兩組登入碼每次隨機產生並印在畫面上。Ctrl+C 結束，暫存目錄一併刪除。"""
import argparse
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
KEEP_ENV = ("PATH", "LANG", "LC_ALL", "TZ", "SYSTEMROOT", "TEMP", "TMP", "VIRTUAL_ENV", "PYTHONPATH", "LD_LIBRARY_PATH")
SKIP = (".git", "secrets.toml", ".env*", "54088_*", "*.db", "*.log", "__pycache__", "node_modules", ".venv", "venv", "candidate_out")


def child_env(env, work, scenario, build, strict):
    """只帶必要的環境變數（白名單），真的密鑰與代理設定都不傳進去。"""
    out = {k: env[k] for k in KEEP_ENV if k in env}
    out.update(HOME=work, WARROOM_CANDIDATE_SCENARIO=scenario, WARROOM_CANDIDATE_BUILD=build, PYTHONDONTWRITEBYTECODE="1",
               STREAMLIT_BROWSER_GATHER_USAGE_STATS="false")
    if strict:
        out["WARROOM_PE_STRICT"] = "1"
    return out


def prepare(src, work):
    """複製程式到隔離目錄並寫入隨機登入碼，回傳 {'admin','viewer'}。"""
    shutil.copytree(src, work, ignore=shutil.ignore_patterns(*SKIP))
    os.makedirs(os.path.join(work, ".streamlit"), exist_ok=True)
    pins = {"admin": "admin-" + secrets.token_hex(4), "viewer": "viewer-" + secrets.token_hex(4)}
    fd = os.open(os.path.join(work, ".streamlit", "secrets.toml"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f'[radar_secrets]\ncommander_pin = "{pins["admin"]}"\nviewer_pin = "{pins["viewer"]}"\n'
                '[supabase]\nSUPABASE_URL = "http://candidate.invalid"\nSUPABASE_KEY = "synthetic"\n')
    return pins


def build_id():
    def git(*a):
        r = subprocess.run(["git", "-C", HERE, *a], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else ""
    try:
        sha = git("rev-parse", "--short=12", "HEAD")
        return (sha + ("（有未提交修改）" if git("status", "--porcelain") else "")) if sha else "未知（不在 git 目錄）"
    except OSError:
        return "未知（沒有 git）"


def launch(scenario="gap", port=8501, strict=False, build=None, extra=()):
    """啟動並回傳 (程序, 登入碼, 工作目錄, 版本)。呼叫端負責 stop()。"""
    root = tempfile.mkdtemp(prefix="warroom_candidate_")
    work, build = os.path.join(root, "app"), build or build_id()
    pins = prepare(HERE, work)
    p = subprocess.Popen([sys.executable, "-m", "streamlit", "run", "candidate_app.py", "--server.port", str(port), "--server.address", "127.0.0.1",
                          "--server.headless", "true", "--server.fileWatcherType", "none", *extra],
                         cwd=work, env=child_env(os.environ, work, scenario, build, strict),
                         stdout=open(os.path.join(root, "server.log"), "w", encoding="utf-8"), stderr=subprocess.STDOUT)
    return p, pins, root, build


def stop(p, root):
    p.terminate()
    try:
        p.wait(10)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
    shutil.rmtree(root, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="啟動隔離候選版（合成資料）")
    ap.add_argument("--scenario", choices=("normal", "gap", "empty", "fail"), default="gap")
    ap.add_argument("--port", type=int, default=8501)
    ap.add_argument("--strict-pe", action="store_true", help="開啟本益比候選策略（會改變選股，預設關）")
    ap.add_argument("--codespaces", action="store_true", help="在 GitHub Codespaces 的私人轉發網址後執行")
    a = ap.parse_args()
    if subprocess.run([sys.executable, "-c", "import streamlit, supabase, yfinance"], capture_output=True).returncode:
        sys.exit("缺少套件：請先用 Python 3.11 安裝 requirements.txt。")
    p, pins, root, build = launch(a.scenario, a.port, a.strict_pe,\n                                  extra=("--server.enableCORS", "false", "--server.enableXsrfProtection", "false") if a.codespaces else ())
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print(f"候選版 {build}｜情境 {a.scenario}｜合成資料\n網址 http://127.0.0.1:{a.port}\n管理者登入碼 {pins['admin']}\n唯讀登入碼   {pins['viewer']}\n"
          f"伺服器日誌 {os.path.join(root, 'server.log')}\nCtrl+C 結束", flush=True)
    try:
        code = p.wait()
        print(f"伺服器已停止（代碼 {code}），日誌最後幾行：")
        print("".join(open(os.path.join(root, "server.log"), encoding="utf-8").readlines()[-15:]))
        return code
    except KeyboardInterrupt:
        return 0
    finally:
        stop(p, root)


if __name__ == "__main__":
    sys.exit(main())
