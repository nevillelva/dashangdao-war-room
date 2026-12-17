"""B-2 接入層：把獨立冷卻判定（backtest_cooldown_formal）套到研究回測的訊號事件上。純函式、不連資料庫、不連網。

gate_signal_events(events, mode) → (accepted, stats)
  events：list，每筆 dict，欄位 sym、signal_date、entry_date（td20 口徑另需 pos＝該股交易日序號）。
  mode ：None／'none'／'off'＝全部放行（預設，行為與接入前完全相同）；
         'td20'＝既有研究口徑（apply_cooldown，20 個交易日序號）；
         'formal'＝正式口徑（日曆日視窗 32 日；從判定當時可見的 entry_date 起算，同股不分策略）。
  accepted：與 events 同順序的 bool 清單；stats：只含數量（不含個股、不含價格）。

規則（formal）：依 signal_date 由舊到新逐筆判定；只有「被放行」的事件會建立紀錄、占用冷卻，被擋的不占；
  判定時 as_of＝該筆 signal_date；先前放行事件在 as_of 當時尚未成交者視為 pending（entry_date＝signal_date）。
  任一事件缺值／型別錯誤／日期矛盾／無法歸屬 → 標「不可比較」、不放行、不影響其他事件。
注意：本模組的 entry_date 為回測假設的進場日（不是真實成交紀錄）；沒有名額／掛單／取消的模擬，
  因此「只有取得名額者占冷卻」在此等同「被放行者占冷卻」。
"""
import datetime as _dt

import numpy as np

import backtest_cooldown_formal as _cf

MODES_OFF = (None, "none", "off")
MODES = ("td20", "formal")
TRADE_TYPE = "long"


def normalize_mode(mode):
    if mode in MODES_OFF:
        return None
    if mode in MODES:
        return mode
    raise ValueError(f"cooldown_mode 不合法：{mode!r}")


def _date(v):
    """date／datetime／pandas Timestamp／numpy datetime64／'YYYY-MM-DD' → date；其他 → None。"""
    if isinstance(v, np.datetime64):
        try:
            x = v.astype("datetime64[D]").item()
        except Exception:  # noqa: BLE001
            return None
        return x if isinstance(x, _dt.date) and not isinstance(x, _dt.datetime) else None
    return _cf._to_date(v)


def _int_pos(v):
    return isinstance(v, (int, np.integer)) and not isinstance(v, (bool, np.bool_)) and int(v) >= 0


def _prep(e):
    """回傳 (sym, signal, entry, pos) 或 None（不可比較）。"""
    if not isinstance(e, dict):
        return None
    sym = e.get("sym")
    if not isinstance(sym, str) or not sym.strip():
        return None
    sig, ent = _date(e.get("signal_date")), _date(e.get("entry_date"))
    if sig is None or ent is None or ent < sig:
        return None
    return sym, sig, ent, e.get("pos")


def gate_signal_events(events, mode):
    m = normalize_mode(mode)
    if events is None or isinstance(events, (str, bytes, dict)) or not hasattr(events, "__iter__"):
        raise TypeError("events 必須是事件清單")
    evs = list(events)
    n = len(evs)
    stats = {"mode": m or "none", "n_events": n, "accepted": 0, "blocked": 0, "incomparable": 0}
    if m is None:
        stats["accepted"] = n
        return [True] * n, stats
    acc = [False] * n
    prepped = []
    for i, e in enumerate(evs):
        p = _prep(e)
        if p is None:
            stats["incomparable"] += 1
        else:
            prepped.append((i,) + p)
    if m == "td20":
        import backtest_winrate_tuning as bw
        by = {}
        for i, sym, sig, ent, pos in prepped:
            if not _int_pos(pos):
                stats["incomparable"] += 1
                continue
            by.setdefault(sym, []).append((int(pos), i))
        for sym, lst in by.items():
            lst.sort()
            keep = set(bw.apply_cooldown([p for p, _ in lst]).tolist())
            seen = set()
            for p, i in lst:
                if p in keep and p not in seen:
                    acc[i] = True
                    seen.add(p)
    else:  # formal
        recs = {}
        for i, sym, sig, ent, pos in sorted(prepped, key=lambda t: (t[2], t[0])):
            rows = recs.setdefault(sym, [])
            v = _cf.check_symbol(rows, sym, sig, TRADE_TYPE)
            if v == "release":
                acc[i] = True
                rows.append({"symbol": sym, "trade_type": TRADE_TYPE, "status": "holding",
                             "signal_date": sig, "fill_date": ent})
            elif v == "incomparable":
                stats["incomparable"] += 1
    stats["accepted"] = sum(acc)
    stats["blocked"] = n - stats["accepted"] - stats["incomparable"]
    return acc, stats
