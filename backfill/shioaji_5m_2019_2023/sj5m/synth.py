"""永豐 1 分K → 5 分K。純函式、不碰網路。

永豐 SDK 1.8.1 註明：ts 是 K 棒「結束時間」（台北牆鐘、naive epoch 奈秒）。
本管線輸出的 datetime_tw 是「起始時間」，所以先減 1 分鐘再分組；13:30 收盤集合競價單獨成一根。
"""
import datetime as dt

GRID = [f"{m // 60:02d}:{m % 60:02d}" for m in range(9 * 60, 13 * 60 + 21, 5)] + ["13:30"]
_EPOCH = dt.datetime(1970, 1, 1)


def bar_time(ns):
    return _EPOCH + dt.timedelta(microseconds=ns // 1000)


def _bucket(t):
    """回傳 5 分K 起始時間；不在 54 根格點上則回 None。"""
    hm = t.hour * 60 + t.minute
    if hm == 13 * 60 + 30:
        return t.replace(second=0)
    if hm < 9 * 60 or hm > 13 * 60 + 25:
        return None
    start = max(hm - 1, 9 * 60)
    start -= start % 5
    if start > 13 * 60 + 20:
        return None
    return t.replace(hour=start // 60, minute=start % 60, second=0)


def synthesize(kbars, volume_multiplier):
    """kbars：{ts,Open,High,Low,Close,Volume} → (5 分K 清單, 格點外 1 分K 時間清單)。
    沒有成交的時段不補；重複 ts 只取最後一筆；格點外資料列出、不併入。"""
    rows = {}
    for i, ns in enumerate(kbars["ts"]):
        rows[ns] = tuple(kbars[k][i] for k in ("Open", "High", "Low", "Close", "Volume"))
    bars, odd = {}, []
    for ns in sorted(rows):
        t = bar_time(ns)
        key = _bucket(t)
        if key is None:
            odd.append(t.strftime("%Y-%m-%d %H:%M:%S"))
            continue
        o, h, l, c, v = rows[ns]
        v = int(v) * volume_multiplier
        b = bars.get(key)
        if b is None:
            bars[key] = {"datetime_tw": key.strftime("%Y-%m-%d %H:%M:%S"),
                         "open": o, "high": h, "low": l, "close": c, "volume": v}
        else:
            b["high"] = max(b["high"], h)
            b["low"] = min(b["low"], l)
            b["close"] = c
            b["volume"] += v
    return [bars[k] for k in sorted(bars)], odd
