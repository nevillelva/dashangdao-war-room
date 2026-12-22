"""由 R47 官方原始檔產出 raw/、actions/、adjusted/ 與日曆檔(可重跑,不連網)。
用法: python3 build_r48_prices.py [r48_data 目錄]"""
import csv
import datetime as dt
import glob
import json
import os
import sys

import corp_actions as ca

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "r48_data")
INP = os.path.join(DATA, "input")
RAW_FIELDS = "date symbol market open high low close volume value source".split()
ACT_FIELDS = "symbol ex_date type cash ratio ref_price announce_date source_url status".split()
START, END = "2019-01-01", "2026-04-30"

TSMC_PR = "https://pr.tsmc.com/chinese/news/1996"
HISTOCK = "https://histock.tw/stock/2330/%E9%99%A4%E6%AC%8A%E9%99%A4%E6%81%AF"
UPTOGO = "https://uptogo.com.tw/?p=233349"
# (ex_date, 現金股利, 公告日, 來源)
DIV_2330 = [
    ("2019-06-24", "8", "2019-06-05", TSMC_PR),
    ("2019-09-19", "2", "", "https://www.cna.com.tw/news/afe/201909190036.aspx"),
    ("2019-12-19", "2.5", "", "https://www.businesstoday.com.tw/article/category/80392/post/201912190010/"),
    ("2020-03-19", "2.5", "", "https://cdnfinance.technews.tw/2020/03/19/tsmc-ex-dividend/"),
    ("2021-03-17", "2.5", "", "https://cdnfinance.technews.tw/2021/03/17/tsmc-ex-dividend-stock-price/"),
] + [(d, c, "", HISTOCK) for d, c in [
    ("2020-06-18", "2.5"), ("2020-09-17", "2.5"), ("2020-12-17", "2.5"), ("2021-06-17", "2.5"),
    ("2021-09-16", "2.75"), ("2021-12-16", "2.75"), ("2022-03-16", "2.75"), ("2022-06-16", "2.75"),
    ("2022-09-15", "2.75"), ("2022-12-15", "2.75"), ("2023-03-16", "2.75"), ("2023-06-15", "2.75"),
    ("2023-09-14", "3"), ("2023-12-14", "3"), ("2024-03-18", "3.5"), ("2024-06-13", "3.5"),
    ("2024-09-12", "4"), ("2024-12-12", "4"), ("2025-03-18", "4.5"), ("2025-06-12", "4.5"),
    ("2025-09-16", "5"), ("2025-12-11", "5")]
] + [("2026-03-17", "6.00003573", "", "https://uptogo.com.tw/?p=1447759")]
DIV_0050 = [(d, c, "", UPTOGO) for d, c in [
    ("2019-01-22", "2.3"), ("2019-07-19", "0.7"), ("2020-01-31", "2.9"), ("2020-07-21", "0.7"),
    ("2021-01-22", "3.05"), ("2021-07-21", "0.35"), ("2022-01-21", "3.2"), ("2022-07-18", "1.8"),
    ("2023-01-30", "2.6"), ("2023-07-18", "1.9"), ("2024-01-17", "3"), ("2024-07-16", "1"),
    ("2025-01-17", "2.7"), ("2025-07-21", "0.36"), ("2026-01-22", "1")]]
SPLIT_URL = "https://technews.tw/?p=1396416"


def num(s):
    s = str(s).replace(",", "").strip()
    try:
        float(s)
        return s
    except ValueError:
        return ""


def iso(roc):
    y, m, d = roc.split("/")
    return f"{int(y) + 1911}-{m}-{d}"


def load_raw(sym):
    """回傳 (raw rows, 除權息/分割記號日期)。"""
    rows, marks = [], set()
    for f in sorted(glob.glob(os.path.join(INP, "r47_official", "raw", f"{sym}_*.json"))):
        ym = os.path.basename(f)[-11:-5]
        url = f"https://www.twse.com.tw/exchangeReport/STOCK_DAY?response=json&date={ym}01&stockNo={sym}"
        with open(f, encoding="utf-8") as fh:
            data = json.load(fh)["data"]
        for r in data:
            d = iso(r[0])
            if "X" in r[7] or "*" in r[9]:
                marks.add(d)
            rows.append(dict(zip(RAW_FIELDS, [d, sym, "TWSE", num(r[3]), num(r[4]), num(r[5]), num(r[6]),
                                              num(r[1]), num(r[2]), url])))
    return rows, marks


def load_index():
    with open(os.path.join(INP, "r47_official", "manifest.json"), encoding="utf-8") as f:
        items = json.load(f)["items"]
    urls = {m["ym"]: m["url"] for i in items if i["symbol"] == "TAIEX" for m in i["months"]}
    return [{"date": r["date"], "symbol": "TAIEX", "market": "TWSE", "open": r["open"], "high": r["high"],
             "low": r["low"], "close": r["close"], "volume": "", "value": "",
             "source": urls[r["date"][:7].replace("-", "")]}
            for r in ca.read_csv(os.path.join(INP, "r47_official", "std", "TAIEX.csv"))]


def actions():
    out = []
    for sym, divs in (("2330", DIV_2330), ("0050", DIV_0050)):
        for d, cash, ann, url in divs:
            out.append(dict(zip(ACT_FIELDS, [sym, d, "cash_div", cash, "", "", ann, url, "verified"])))
    out.append(dict(zip(ACT_FIELDS, ["0050", "2025-06-18", "split", "", "4", "", "", SPLIT_URL, "verified"])))
    return sorted(out, key=lambda a: (a["symbol"], a["ex_date"]))


def calendar():
    src = ca.read_csv(os.path.join(INP, "GPT_R47_CALENDAR_SUPPLEMENT.csv"))
    out = []
    for r in src:
        halt = r["類型"].startswith("停止交易")
        out.append({"date": r["日期"], "kind": "symbol_halt" if halt else "market_closed",
                    "symbol": "0050" if halt else "", "reason": r["休市原因"], "evidence_type": r["類型"],
                    "source_url": r["來源網址"]})
    return sorted(out, key=lambda x: x["date"])


def trading_days(cal):
    closed = {c["date"] for c in cal if c["kind"] == "market_closed"}
    d, end, out = dt.date.fromisoformat(START), dt.date.fromisoformat(END), []
    while d <= end:
        if d.weekday() < 5 and d.isoformat() not in closed:
            out.append(d.isoformat())
        d += dt.timedelta(1)
    return out


def main():
    for sub in ("raw", "actions", "adjusted"):
        os.makedirs(os.path.join(DATA, sub), exist_ok=True)
    acts, cal = actions(), calendar()
    ca.write_csv(os.path.join(DATA, "actions", "corporate_actions.csv"), acts, ACT_FIELDS)
    cov = [{"symbol": s, "start": START, "end": END, "basis": b} for s, b in (
        ("0050", "官方漲跌欄15個X與1個分割**記號逐一對應;其餘列價差與前收一致"),
        ("2330", "官方漲跌欄28個記號逐一對應;其餘列價差與前收一致"),
        ("TAIEX", "價格指數,不還原"))]
    ca.write_csv(os.path.join(DATA, "actions", "coverage.csv"), cov, ["symbol", "start", "end", "basis"])
    os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
    ca.write_csv(os.path.join(HERE, "data", "twse_calendar_2019_2026.csv"), cal, list(cal[0]))
    days = trading_days(cal)
    for sym in ("2330", "0050", "TAIEX"):
        rows, marks = (load_index(), set()) if sym == "TAIEX" else load_raw(sym)
        halts = {c["date"] for c in cal if c["kind"] == "symbol_halt" and c["symbol"] == sym}
        expect = set(days) - halts
        got = {r["date"] for r in rows}
        if sym == "TAIEX":
            expect = set(days)
        print(sym, "rows", len(rows), "缺日", sorted(expect - got), "多日", sorted(got - expect))
        if expect != got or len(got) != len(rows):
            raise SystemExit("日曆核對失敗: " + sym)
        ev = {a["ex_date"] for a in acts if a["symbol"] == sym}
        if marks != ev:
            raise SystemExit(f"{sym} 記號與事件不一致: {sorted(marks ^ ev)}")
        raw = os.path.join(DATA, "raw", f"{sym}.csv")
        ca.write_csv(raw, rows, RAW_FIELDS)
        out = ca.adjust_file(raw, acts, cov, os.path.join(DATA, "adjusted", f"{sym}.csv"), marks)
        print(sym, "marks", len(marks), "events", len(ev),
              "unavailable", sum(r["adj_status"] != "ok" for r in out))


if __name__ == "__main__":
    main()
