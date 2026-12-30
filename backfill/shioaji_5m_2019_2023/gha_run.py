#!/usr/bin/env python3
"""GitHub Actions 入口。公開日誌只印以 [回補] 開頭的行（數量與狀態，不含行情、金鑰、權杖）。"""
import csv
import os
import pathlib
import sys
import tempfile

from run import login
from sj5m.drive import DriveStore
from sj5m.fetcher import in_market_hours, taipei_now
from sj5m.remote import ROOT, run_remote

HERE = pathlib.Path(__file__).resolve().parent
DRIVE_ENV = ("GDRIVE_CLIENT_ID", "GDRIVE_CLIENT_SECRET", "GDRIVE_REFRESH_TOKEN")


def say(text):
    print("[回補] " + text, flush=True)


def main():
    missing = [k for k in DRIVE_ENV if not os.environ.get(k)]
    if missing:
        say("缺少密鑰：" + ", ".join(missing))
        return 1
    if in_market_hours(taipei_now()):
        say("平日 08:30～14:00 不抓，本次略過")
        return 0
    store = DriveStore(*(os.environ[k].strip() for k in DRIVE_ENV))
    store.find_folder(ROOT)  # 先確認授權有效，再登入永豐
    universe = list(csv.DictReader(open(HERE / "universe.csv", encoding="utf-8")))
    try:
        api, contract_of, secrets = login()
    except SystemExit:
        say("永豐登入失敗（檢查 SHIOAJI 兩個密鑰）")
        return 1
    try:
        with tempfile.TemporaryDirectory() as work:
            s = run_remote(api, store, universe, work, contract_of, multiplier=1000, secrets=secrets,
                           log=say,
                           reserve_bytes=int(os.environ.get("RESERVE_MB") or 200) * 1_000_000,
                           budget_bytes=int(os.environ.get("BUDGET_MB") or 300) * 1_000_000)
    finally:
        api.logout()
    say(f"模式={'驗證' if s['mode'] == 'test' else '全市場'} 完成股票={s['stocks_done']}/{s['stocks_total']} "
        f"剩餘段落={s['tasks_left']} 停止原因={s['stopped'] or '清單跑完'} 段落狀態={s['task_status']}")
    if s["passed"]:
        say("驗證通過，下一次起抓全部")
    return 1 if s["stopped"] == "errors" else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as ex:  # noqa: BLE001 公開日誌不印完整錯誤內容
        from sj5m.drive import DriveError
        say(f"失敗：{type(ex).__name__}" + (f" {ex}" if isinstance(ex, DriveError) else ""))
        sys.exit(1)
