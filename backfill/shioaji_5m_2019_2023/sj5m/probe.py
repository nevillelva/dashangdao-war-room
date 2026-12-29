"""探針：實測永豐 1 分K 最早日期、單次回應大小、量的單位、時間戳意義。只查詢。

輸出不含任何價格或金鑰，可安心放進公開倉庫。
"""
import datetime as dt
import json
import statistics
import sys

from .fetcher import to_dict
from .synth import bar_time

# 由舊到新逐月往後找；找到第一個有資料的月份即停
MONTHS = ["2019-01", "2019-04", "2019-07", "2019-10", "2020-01", "2020-03", "2020-04", "2021-01"]


def _window(month):
    y, m = map(int, month.split("-"))
    a = dt.date(y, m, 1)
    if month == "2019-01":
        a = dt.date(2019, 1, 2)
    return a.isoformat(), (dt.date(y, m, 1) + dt.timedelta(days=29 if m != 2 else 27)).isoformat()


def _unit(d):
    ratios = [a / (c * v) for a, c, v in zip(d["Amount"], d["Close"], d["Volume"]) if c and v]
    if not ratios:
        return "unknown", None
    r = statistics.median(ratios)
    if 900 <= r <= 1100:
        return "張", round(r, 1)
    if 0.9 <= r <= 1.1:
        return "股", round(r, 3)
    return "unknown", round(r, 3)


def probe(api, symbols, contract_of, sleep, delisted=None):
    report = {"generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "symbols": {}}
    extra = [tuple(delisted)] if delisted else []
    for sid, market in [*symbols, *extra]:
        info = {"market": market, "earliest_date": None, "requests": []}
        if (sid, market) in extra:
            info["stock_id"] = sid
            report["delisted"] = info
        else:
            report["symbols"][sid] = info
        for month in MONTHS:
            start, end = _window(month)
            try:
                before = api.usage().bytes
                d = to_dict(api.kbars(contract_of(sid, market), start=start, end=end, timeout=60000))
                after = api.usage()
            except Exception as ex:  # noqa: BLE001
                info["error"] = type(ex).__name__
                break
            info["requests"].append({"start": start, "end": end, "rows": len(d["ts"]),
                                     "usage_bytes": after.bytes - before,
                                     "json_bytes": len(json.dumps(d))})
            sleep(0.3)
            if not d["ts"]:
                if after.remaining_bytes <= 0:
                    info["error"] = "quota_exhausted"
                    break
                continue
            times = [bar_time(t) for t in d["ts"]]
            first = min(times)
            clocks = {t.strftime("%H:%M") for t in times}
            info["earliest_date"] = first.date().isoformat()
            info["volume_unit"], info["amount_ratio"] = _unit(d)
            info["ts_marks"] = ("bar_end" if "09:00" not in clocks and "09:01" in clocks
                                else "bar_start" if "09:00" in clocks else "unknown")
            info["rows_per_day"] = round(len(times) / len({t.date() for t in times}), 1)
            break
    u = api.usage()
    report["usage"] = {"bytes": u.bytes, "limit_bytes": u.limit_bytes, "remaining_bytes": u.remaining_bytes}
    infos = report["symbols"].values()
    dates = [i["earliest_date"] for i in infos]
    report["reaches_2019_01"] = all(x and x.startswith("2019-01") for x in dates)
    if report["reaches_2019_01"]:
        report["verdict"] = "OK"
    elif any("error" in i for i in infos):
        report["verdict"] = "INCONCLUSIVE"
    else:
        report["verdict"] = "STOP"
    return report


def gate(report, start):
    """抓全市場前的閘門。通過回傳張→股乘數，否則停機。"""
    if report["verdict"] == "INCONCLUSIVE":
        sys.exit("停機：探針結果不完整，請重跑探針")
    found = [i for i in report["symbols"].values() if i["earliest_date"]]
    if len(found) < len(report["symbols"]):
        sys.exit("停機：有探針股查不到資料")
    latest_first = max(i["earliest_date"] for i in found)
    # 起始日可能遇假日，容許 6 天
    if dt.date.fromisoformat(latest_first) - dt.date.fromisoformat(start) > dt.timedelta(days=6):
        sys.exit(f"停機：永豐最早只到 {latest_first}，取不到起點 {start}；要改起點請明確指定 --start")
    units = {i["volume_unit"] for i in found}
    if units == {"張"}:
        mult = 1000
    elif units == {"股"}:
        mult = 1
    else:
        sys.exit(f"停機：量的單位無法確認 {units}")
    if any(i["ts_marks"] != "bar_end" for i in found):
        sys.exit("停機：時間戳不是結束時間，合成規則需先修改")
    return mult
