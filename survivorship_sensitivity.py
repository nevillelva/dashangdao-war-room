"""P1-3 存活偏差敏感度（A0 第 7 節；研究用純函式，不連資料庫、不連網、不修改輸入）。

問題：回測價格只含「現存股票」，下市股票的價格常取不到，會高估績效。
做法（假設性敏感度，不是還原真實下市股的報酬）：
  對每個訊號日 d，找出『下市日在 (d, d+horizon_days 日曆日]、且價格缺漏』的股票數 m_d；
  該日母體大小 U_d；假設每筆訊號有 m_d/U_d 的機率實際選到缺漏股票，
  即該日額外加入 n_d * m_d / U_d 筆「幽靈交易」，報酬設為 shock（預設 −30%、−50%、−100%）。
  情境期望值 = (Σ實際報酬 + Σ 幽靈權重×shock) / (n + Σ 幽靈權重)。
輸出只有數量與平均（不含個股）。價格缺漏的下市股清單由呼叫端提供（missing_symbols；None＝全部下市股都當缺漏）。
"""
import datetime as _dt
import math

DEFAULT_SHOCKS = (-0.3, -0.5, -1.0)


def _date(v):
    if isinstance(v, _dt.datetime):
        return v.date()
    if isinstance(v, _dt.date):
        return v
    if isinstance(v, str):
        try:
            return _dt.date.fromisoformat(v[:10])
        except ValueError:
            return None
    try:                       # pandas Timestamp / numpy datetime64
        import pandas as pd
        t = pd.Timestamp(v)
        return None if t != t else t.date()
    except Exception:  # noqa: BLE001
        return None


def _num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if math.isfinite(v) and v > -1.0 else None   # 淨報酬 ≤ −100% 視為壞資料


def survivorship_sensitivity(trades, universe_by_date, delisting, shocks=DEFAULT_SHOCKS, horizon_days=60, missing_symbols=None):
    if not isinstance(horizon_days, int) or isinstance(horizon_days, bool) or horizon_days < 1:
        raise ValueError("horizon_days 必須是 ≥1 的整數")
    shocks = tuple(shocks)
    if not shocks or any((isinstance(s, bool) or not isinstance(s, (int, float)) or not (-1.0 <= s < 0)) for s in shocks):
        raise ValueError("shocks 必須是 −1～0（不含 0）的數字")
    if trades is None or isinstance(trades, (str, bytes, dict)):
        raise TypeError("trades 必須是清單")
    dl = {}
    for s, d in (delisting or {}).items():
        dd = _date(d)
        if dd is None:
            raise ValueError("delisting 日期格式不合法")
        if missing_symbols is None or s in missing_symbols:
            dl[str(s)] = dd
    uni = {_date(k): len(v) for k, v in (universe_by_date or {}).items() if _date(k) is not None}
    n_by, rets, bad = {}, [], 0
    for t in trades:
        if not isinstance(t, dict):
            bad += 1
            continue
        d, r = _date(t.get("signal_date")) if t.get("signal_date") is not None else None, _num(t.get("ret"))
        if d is None or r is None:
            bad += 1
            continue
        rets.append(r)
        n_by[d] = n_by.get(d, 0) + 1
    n = len(rets)
    s_ret = sum(rets)
    ghost, no_u = 0.0, 0
    for d, nd in n_by.items():
        u = uni.get(d, 0)
        if u <= 0:
            no_u += 1
            continue
        hi = d + _dt.timedelta(days=horizon_days)
        m = sum(1 for dd in dl.values() if d < dd <= hi)
        ghost += nd * m / u
    base = None if n == 0 else s_ret / n
    out = {"baseline": {"n": n, "mean": base}, "ghost_weight_total": ghost, "incomparable_trades": bad,
           "days_without_universe": no_u, "horizon_days": horizon_days, "scenarios": {}}
    for sh in shocks:
        mean = None if n == 0 else (s_ret + ghost * sh) / (n + ghost)
        out["scenarios"][str(float(sh))] = {"mean": mean, "turns_negative": bool(base is not None and base > 0 and mean is not None and mean <= 0)}
    return out
