#!/usr/bin/env python3
"""永豐 5 分K 回補指令列。

  python run.py probe    --delisted 代號:TSE
  python run.py universe --daily daily.csv --still-listed listed.txt   # 欄位 date,stock_id,market
  python run.py fetch    [--start 2020-03-02]
  python run.py build    [--start 2020-03-02]

金鑰只讀環境變數 SHIOAJI_API_KEY / SHIOAJI_SECRET_KEY（或 SJ_API_KEY / SJ_SEC_KEY）。
"""
import argparse
import csv
import json
import os
import pathlib
import sys
import time

from sj5m import audit, ledger as lg, universe as un
from sj5m.fetcher import Fetcher, in_market_hours, scrub, taipei_now
from sj5m.probe import gate, probe

HERE = pathlib.Path(__file__).resolve().parent
WORK = HERE / "work"


def keys():
    k = os.environ.get("SHIOAJI_API_KEY") or os.environ.get("SJ_API_KEY") or ""
    s = os.environ.get("SHIOAJI_SECRET_KEY") or os.environ.get("SJ_SEC_KEY") or ""
    if not k or not s:
        sys.exit("缺少環境變數 SHIOAJI_API_KEY / SHIOAJI_SECRET_KEY")
    return k, s


def login():
    import shioaji as sj
    k, s = keys()
    api = sj.Shioaji()
    try:
        api.login(api_key=k, secret_key=s, subscribe_trade=False)  # 不訂閱帳務、不啟用憑證
    except Exception as ex:  # noqa: BLE001
        sys.exit("登入失敗：" + scrub(f"{type(ex).__name__}: {ex}", (k, s)))

    def contract_of(sid, market):
        try:
            c = api.Contracts.Stocks[sid]
        except Exception:  # noqa: BLE001
            c = None
        # 下市股不在合約清單，改用代號直接組查詢物件（能否查到由探針實測）
        return c or sj.BaseContract(security_type="STK", exchange=market, code=sid)

    return api, contract_of, (k, s)


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows, cols):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, cols, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["probe", "universe", "fetch", "build"])
    ap.add_argument("--delisted", help="加測一檔下市股，格式 代號:TSE 或 代號:OTC")
    ap.add_argument("--daily")
    ap.add_argument("--still-listed", help="目前仍上市代號清單（一行一檔），用來排除下市股")
    ap.add_argument("--start", default=lg.FIRST_DAY)
    ap.add_argument("--reserve-mb", type=int, default=150, help="保留給正式線的流量")
    ap.add_argument("--budget-mb", type=int, default=None, help="本程式每日自用上限")
    a = ap.parse_args(argv)
    WORK.mkdir(exist_ok=True)

    if a.cmd == "universe":
        rows = [(r["date"], r["stock_id"], r["market"]) for r in read_csv(a.daily)]
        listed = None
        if a.still_listed:
            listed = set(pathlib.Path(a.still_listed).read_text(encoding="utf-8-sig").split())
        uni, cal = un.from_daily(rows, listed)
        write_csv(WORK / "universe.csv", uni, ["stock_id", "market", "first_date", "last_date"])
        write_csv(WORK / "calendar.csv", [{"date": d} for d in cal], ["date"])
        print(f"標的 {len(uni)} 檔、交易日 {len(cal)} 天（規格為 1,063 天，不符請先查清單）")
        return

    if a.cmd == "probe":
        if in_market_hours(taipei_now()):
            sys.exit("平日 08:30～14:00 不跑探針（避免影響正式線）")
        api, contract_of, _ = login()
        symbols = [("2330", "TSE"), ("6488", "OTC")]
        delisted = tuple(a.delisted.split(":")) if a.delisted else None
        try:
            rep = probe(api, symbols, contract_of, time.sleep, delisted=delisted)
        finally:
            api.logout()
        (HERE / "probe_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"verdict={rep['verdict']}，詳見 probe_report.json")
        sys.exit(0 if rep["verdict"] == "OK" else 2)

    mult = gate(json.loads((HERE / "probe_report.json").read_text(encoding="utf-8")), a.start)
    uni = read_csv(WORK / "universe.csv")
    cal = [r["date"] for r in read_csv(WORK / "calendar.csv") if r["date"] >= a.start]
    book = lg.Ledger(WORK / "ledger.sqlite")
    if a.cmd == "fetch":
        for u in uni:
            first, last = max(u["first_date"], a.start), u["last_date"]
            if first <= last:
                book.add(u["stock_id"], u["market"], lg.windows(first, last))
        api, contract_of, secrets = login()
        try:
            f = Fetcher(api, book, WORK / "raw", contract_of, secrets=secrets,
                        reserve_bytes=a.reserve_mb * 1_000_000,
                        budget_bytes=a.budget_mb * 1_000_000 if a.budget_mb else None)
            print(f.run())
        finally:
            api.logout()
    else:
        print(audit.build(book, WORK / "raw", HERE / "output", uni, cal, mult))


if __name__ == "__main__":
    main()
