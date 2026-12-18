"""bear_reversal_probe.py — 空頭反轉點可行性 R1（離線研究探針）

僅離線研究：不連線、不讀寫正式 Supabase/Storage、不接正式選股/交易/風控/排程。
目的：在「明確空頭趨勢」中，以訊號當下可得資料辨識 no_signal / candidate / confirmed / failed，
並檢驗候選條件相對於基準是否有可量測的增益。不預測最低價。

時間語意（二選一，絕不混用，由 Params.mode 固定）：
  post_close：收盤後訊號，可使用「當日完整收盤」；進場價 = 訊號日收盤，標籤視窗 = 訊號日後 1..H 個交易日。
  pre_open  ：開盤前訊號，所有價量特徵先 shift(1)；進場價 = 訊號日開盤，標籤視窗 = 訊號日起 0..H-1 個交易日。
標籤（後見之明）只用於評分，絕不進入特徵。

判定只可能是 PASS / FAIL / INCONCLUSIVE / BLOCKED，不用「接近成功」之類描述。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

__all__ = ["Params", "ProbeError", "DataMissing", "sanitize_prices", "compute_features",
           "run_state", "detect_events", "label_all", "run_probe", "make_synthetic_panel"]

MARKET_TZ = "Asia/Taipei"
COND_IDS = (1, 2, 3, 4, 5, 6, 7, 8)
# 預先登記的候選規格（每個 spec = 同時成立的條件 id 組合）；驗證期最多從中選一次
SPECS = ((1,), (2,), (3,), (4,), (5,), (6,), (7,), (8,), (1, 2), (1, 5), (3, 7))
DD_GRID = (0.10, 0.15, 0.20)


class ProbeError(Exception):
    """任何無法安全處理的輸入：fail-closed。"""


class DataMissing(ProbeError):
    """必要資料來源缺少 → BLOCKED。"""


@dataclass(frozen=True)
class Params:
    mode: str = "post_close"
    ma_fast: int = 5
    ma_mid: int = 10
    ma20: int = 20
    ma60: int = 60
    slope_n: int = 5
    dd_window: int = 20
    dd_thr: float = 0.15
    atr_n: int = 14
    atr_pct_thr: float = 0.04
    low_win: int = 20
    newlow_n: int = 3
    rs_k: int = 3
    reclaim_n: int = 5
    confirm_window: int = 5
    horizon: int = 10
    atr_up: float = 2.0
    atr_dn: float = 1.0
    pct_up: float = 0.08
    pct_dn: float = 0.05
    cost: float = 0.00585          # 來回：手續費 0.1425%*2 + 證交稅 0.3%
    min_history: int = 80
    seed: int = 20261219

    def __post_init__(self):
        if self.mode not in ("post_close", "pre_open"):
            raise ProbeError(f"mode 必須是 post_close 或 pre_open，收到 {self.mode!r}")
        for k in ("ma_fast", "ma_mid", "ma20", "ma60", "slope_n", "dd_window", "atr_n", "low_win",
                  "newlow_n", "rs_k", "reclaim_n", "confirm_window", "horizon", "min_history"):
            v = getattr(self, k)
            if not isinstance(v, int) or isinstance(v, bool) or v < 1:
                raise ProbeError(f"參數 {k} 必須是正整數")
        for k in ("dd_thr", "atr_pct_thr", "atr_up", "atr_dn", "pct_up", "pct_dn", "cost"):
            v = getattr(self, k)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) or v < 0:
                raise ProbeError(f"參數 {k} 必須是有限非負數")

    def scaled(self, s: float) -> "Params":
        return replace(self, dd_thr=self.dd_thr * s, atr_pct_thr=self.atr_pct_thr * s,
                       atr_up=self.atr_up * s, atr_dn=self.atr_dn * s,
                       pct_up=self.pct_up * s, pct_dn=self.pct_dn * s)


# ───────────────────────── 資料清理（fail-closed，隔離而非默默吞入） ─────────────────────────
def _need(df, cols, name):
    if not isinstance(df, pd.DataFrame):
        raise ProbeError(f"{name} 不是 DataFrame（收到 {type(df).__name__}）")
    miss = [c for c in cols if c not in df.columns]
    if miss:
        raise ProbeError(f"{name} 缺欄位 {miss}")


def _to_dates(s: pd.Series) -> pd.Series:
    """轉成『台北時區日曆日』的 naive Timestamp；無法解析 → NaT。"""
    def one(x):
        try:
            ts = pd.Timestamp(x)
        except Exception:
            return pd.NaT
        if ts is pd.NaT or pd.isna(ts):
            return pd.NaT
        if ts.tzinfo is not None:
            ts = ts.tz_convert(MARKET_TZ).tz_localize(None)
        return ts.normalize()
    try:
        d = pd.to_datetime(s, errors="coerce")
        if isinstance(d.dtype, pd.DatetimeTZDtype):
            return d.dt.tz_convert(MARKET_TZ).dt.tz_localize(None).dt.normalize()
        if str(d.dtype).startswith("datetime64"):
            return d.dt.normalize()
    except Exception:
        pass
    return s.map(one).astype("datetime64[ns]")


def sanitize_prices(prices: pd.DataFrame, universe: pd.DataFrame | None):
    """回傳 (clean, report)。不修改輸入。

    隔離原因：日期無法解析 / OHLC 非數值或非有限或 ≤0 / high<low 或 OHLC 內部矛盾 /
    volume 非數值或 <0 / 同鍵重複且內容衝突 / 不在 point-in-time 成分期間。
    volume=0 視為有效（停牌/無成交），另行計數。
    """
    _need(prices, ["symbol", "date", "open", "high", "low", "close", "volume"], "prices")
    if universe is None:
        raise DataMissing("缺 point-in-time 成分（universe）資料")
    _need(universe, ["symbol", "list_date", "delist_date"], "universe")
    rep = {"rows_in": int(len(prices)), "quarantine": {}}
    q = rep["quarantine"]
    df = prices.copy()
    df["symbol"] = df["symbol"].astype(str).str.strip()
    df["date"] = _to_dates(df["date"])
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    bad = df["date"].isna() | (df["symbol"] == "") | (df["symbol"].str.lower() == "nan")
    q["BAD_DATE_OR_SYMBOL"] = int(bad.sum())
    df = df[~bad]
    ohlc = df[["open", "high", "low", "close"]]
    nonfin = ~np.isfinite(ohlc.to_numpy(dtype=float)).all(axis=1) if len(df) else np.zeros(0, bool)
    q["NONFINITE_OR_NONNUMERIC_PRICE"] = int(nonfin.sum())
    df = df[~nonfin]
    nonpos = (df[["open", "high", "low", "close"]] <= 0).any(axis=1)
    q["NONPOSITIVE_PRICE"] = int(nonpos.sum())
    df = df[~nonpos]
    incons = (df["high"] < df[["open", "close", "low"]].max(axis=1)) | (df["low"] > df[["open", "close", "high"]].min(axis=1))
    q["OHLC_INCONSISTENT"] = int(incons.sum())
    df = df[~incons]
    vbad = ~np.isfinite(df["volume"].to_numpy(dtype=float)) | (df["volume"] < 0)
    q["VOLUME_INVALID"] = int(vbad.sum())
    df = df[~vbad]
    # 重複鍵：完全相同 → 去重；內容衝突 → 整鍵隔離（不猜哪一筆對）
    key = ["symbol", "date"]
    dup = df.duplicated(key, keep=False)
    if dup.any():
        d = df[dup]
        conflict_keys = d.groupby(key).apply(lambda g: len(g.drop_duplicates()) > 1, include_groups=False)
        ck = conflict_keys[conflict_keys].index
        q["DUPLICATE_CONFLICT_KEYS"] = int(len(ck))
        if len(ck):
            idx = df.set_index(key).index.isin(ck)
            df = df[~idx]
        df = df.drop_duplicates(key, keep="first")
    else:
        q["DUPLICATE_CONFLICT_KEYS"] = 0
    # point-in-time 成分期間
    u = universe.copy()
    u["symbol"] = u["symbol"].astype(str).str.strip()
    u["list_date"] = _to_dates(u["list_date"])
    u["delist_date"] = _to_dates(u["delist_date"])
    if "industry" not in u.columns:
        u["industry"] = "UNKNOWN"
    u = u.drop_duplicates("symbol", keep="first")
    m = df.merge(u[["symbol", "list_date", "delist_date", "industry"]], on="symbol", how="left")
    not_in_u = m["list_date"].isna() & m["delist_date"].isna() & ~m["symbol"].isin(u["symbol"])
    out_range = (m["list_date"].notna() & (m["date"] < m["list_date"])) | (m["delist_date"].notna() & (m["date"] > m["delist_date"]))
    q["SYMBOL_NOT_IN_UNIVERSE"] = int(not_in_u.sum())
    q["OUTSIDE_MEMBERSHIP_PERIOD"] = int((out_range & ~not_in_u).sum())
    m = m[~not_in_u & ~out_range]
    m = m.sort_values(["symbol", "date"], kind="mergesort").reset_index(drop=True)
    rep["rows_clean"] = int(len(m))
    rep["volume_zero_bars"] = int((m["volume"] == 0).sum()) if len(m) else 0
    gaps = m.groupby("symbol")["date"].diff().dt.days if len(m) else pd.Series(dtype=float)
    rep["gaps_gt7_calendar_days"] = int((gaps > 7).sum()) if len(m) else 0
    cnt = m.groupby("symbol").size() if len(m) else pd.Series(dtype=int)
    rep["symbols_clean"] = int(len(cnt))
    rep["symbols_insufficient_history"] = sorted(map(str, cnt[cnt < 1].index))  # 之後依 Params 補
    rep["universe_symbols"] = int(len(u))
    rep["universe_delisted_symbols"] = int(u["delist_date"].notna().sum())
    rep["universe_symbols_without_prices"] = int((~u["symbol"].isin(m["symbol"])).sum())
    rep["delisted_symbols_with_prices"] = int(u[u["delist_date"].notna()]["symbol"].isin(m["symbol"]).sum())
    return m.drop(columns=["list_date", "delist_date"]), rep


# ───────────────────────── 特徵（全部因果；pre_open 先整體 shift(1)） ─────────────────────────
def _view(df: pd.DataFrame, mode: str) -> pd.DataFrame:
    v = df[["date", "open", "high", "low", "close", "volume"]].copy().reset_index(drop=True)
    if mode == "pre_open":
        v[["open", "high", "low", "close", "volume"]] = v[["open", "high", "low", "close", "volume"]].shift(1)
    return v


def market_bear(mkt: pd.DataFrame, P: Params) -> pd.Series:
    """大盤空頭：Close<MA60、MA20<MA60、MA60 斜率<0。回傳以 date 為索引的 bool（NaN→False）。"""
    _need(mkt, ["date", "close"], "market")
    m = mkt.copy()
    m["date"] = _to_dates(m["date"])
    m["close"] = pd.to_numeric(m["close"], errors="coerce")
    m = m[m["date"].notna() & np.isfinite(m["close"]) & (m["close"] > 0)]
    m = m.drop_duplicates("date", keep="first").sort_values("date")
    c = m["close"].reset_index(drop=True)
    ma20, ma60 = c.rolling(P.ma20).mean(), c.rolling(P.ma60).mean()
    slope = ma60 - ma60.shift(P.slope_n)
    ok = ma60.notna() & ma20.notna() & slope.notna()
    bear = ((c < ma60) & (ma20 < ma60) & (slope < 0) & ok).astype(float)
    bear[~ok] = np.nan
    if P.mode == "pre_open":
        bear = bear.shift(1)
        cc = c.shift(1)
    else:
        cc = c
    return pd.DataFrame({"date": m["date"].to_numpy(), "mbear": (bear.fillna(0.0) > 0).to_numpy(),
                         "mclose": cc.to_numpy()}).set_index("date")


def _days_since_min(a: np.ndarray, w: int) -> np.ndarray:
    out = np.full(len(a), np.nan)
    for i in range(w - 1, len(a)):
        seg = a[i - w + 1:i + 1]
        if np.isnan(seg).any():
            continue
        out[i] = (w - 1) - int(np.argmin(seg))
    return out


def compute_features(df: pd.DataFrame, mk: pd.DataFrame, P: Params) -> pd.DataFrame:
    """單一標的特徵表（view 時間軸）。df 需已排序、無重複。條件欄 c1..c8 為 bool；資料不足 → False。"""
    v = _view(df, P.mode)
    o, h, l, c = (v[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    cs, ls, hs = pd.Series(c), pd.Series(l), pd.Series(h)
    f = pd.DataFrame({"date": v["date"]})
    ma5, ma10 = cs.rolling(P.ma_fast).mean(), cs.rolling(P.ma_mid).mean()
    ma20, ma60 = cs.rolling(P.ma20).mean(), cs.rolling(P.ma60).mean()
    pc = cs.shift(1)
    tr = pd.concat([hs - ls, (hs - pc).abs(), (ls - pc).abs()], axis=1).max(axis=1, skipna=False)
    atr = tr.rolling(P.atr_n).mean()
    f["close_v"], f["high_v"], f["low_v"], f["atr"] = c, h, l, atr.to_numpy()
    dd = 1.0 - cs / cs.rolling(P.dd_window).max()
    mj = mk.reindex(v["date"].to_numpy())
    mbear = np.array([bool(x) if x is not None and x == x else False for x in mj["mbear"].to_numpy(dtype=object)], dtype=bool)
    mclose = mj["mclose"].to_numpy(dtype=float)
    below = (cs < ma20) | (cs < ma60)
    vol_ok = (dd >= P.dd_thr) | ((atr / cs) >= P.atr_pct_thr)
    valid = ma60.notna() & atr.notna() & dd.notna() & np.isfinite(mclose)
    f["bear"] = (mbear & below.to_numpy() & vol_ok.to_numpy() & valid.to_numpy())
    # c1 近期新低 N 日內未再破
    dsl = _days_since_min(l, P.low_win)
    c1 = np.where(np.isnan(dsl), False, dsl >= P.newlow_n)
    # c2/c3 站回 MA5/MA10
    c2 = (cs > ma5).to_numpy(dtype=bool)
    c3 = (cs > ma10).to_numpy(dtype=bool)
    # c4 MA5 斜率由負轉非負
    d5 = ma5.diff()
    c4 = ((d5 >= 0) & (d5.shift(1) < 0)).to_numpy(dtype=bool)
    # c5 相對強度（個股/大盤）連續 rs_k 日改善
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = pd.Series(np.where(mclose > 0, c / mclose, np.nan))
    c5 = ((rs.diff() > 0).astype(float).where(rs.diff().notna()).rolling(P.rs_k).sum() == P.rs_k).to_numpy(dtype=bool)
    # c6 下檔波動收斂後出現正向價格擴張
    ret = cs.pct_change(fill_method=None)
    dsd = np.sqrt((ret.clip(upper=0) ** 2).rolling(5).mean())
    contr = (dsd < 0.7 * dsd.shift(5)).shift(1, fill_value=False).to_numpy(dtype=bool)
    c6 = (contr & (ret > 0).to_numpy() & (tr > atr.shift(1)).to_numpy())
    # c7 跌破前低後 reclaim_n 日內收復
    prior_low = ls.rolling(P.low_win).min().shift(1)
    broke = (ls < prior_low)
    c7 = np.zeros(len(c), dtype=bool)
    for k in range(P.reclaim_n):
        c7 |= (broke.shift(k, fill_value=False) & (cs > prior_low.shift(k))).to_numpy(dtype=bool)
    # c8 價格/動能背離：close 低於前窗最低收盤，但 ROC5 高於該最低點當時的 ROC5
    roc5 = cs.pct_change(5, fill_method=None).to_numpy()
    c8 = np.zeros(len(c), dtype=bool)
    lo_w, hi_w = 20, 11
    for i in range(lo_w, len(c)):
        seg = c[i - lo_w:i - hi_w + 1]
        if np.isnan(seg).any() or np.isnan(c[i]) or np.isnan(roc5[i]):
            continue
        j = i - lo_w + int(np.argmin(seg))
        if np.isnan(roc5[j]):
            continue
        c8[i] = bool(c[i] < seg.min() and roc5[i] > roc5[j])
    for i, arr in zip(COND_IDS, (c1, c2, c3, c4, c5, c6, c7, c8)):
        f[f"c{i}"] = np.asarray(arr, dtype=bool) & f["bear"].to_numpy()  # 條件只在空頭狀態下有意義
    f["low_min"] = ls.rolling(P.low_win).min().to_numpy()
    return f


# ───────────────────────── 狀態機（一事件一 ID；連續同候選不重複計） ─────────────────────────
def run_state(f: pd.DataFrame, raw: np.ndarray, P: Params, symbol: str):
    """回傳 (states, events, raw_days)。states 長度=len(f)，逐日因果。"""
    n = len(f)
    close, high, lmin = f["close_v"].to_numpy(), f["high_v"].to_numpy(), f["low_min"].to_numpy()
    dates = f["date"].to_numpy()
    states = np.array(["no_signal"] * n, dtype=object)
    events, cur, armed = [], None, True
    for i in range(n):
        r = bool(raw[i])
        if cur is not None:
            age = i - cur["start"]
            if close[i] > cur["trig_high"]:
                cur["outcome"], cur["resolve"] = "confirmed", i
            elif close[i] < cur["fail_line"]:
                cur["outcome"], cur["resolve"] = "failed", i
            elif age >= P.confirm_window:
                cur["outcome"], cur["resolve"] = "failed", i
            if cur["outcome"] is not None:
                states[i] = cur["outcome"]
                events.append(cur)
                cur, armed = None, False
            else:
                states[i] = "candidate"
            continue
        if not r:
            armed = True
            continue
        if armed and np.isfinite(high[i]) and np.isfinite(lmin[i]):
            ts = pd.Timestamp(dates[i])
            cur = {"event_id": f"{symbol}:{ts:%Y%m%d}", "symbol": symbol, "start": i, "trig_high": float(high[i]),
                   "fail_line": float(lmin[i]), "outcome": None, "resolve": None}
            armed = False
            states[i] = "candidate"
    if cur is not None:
        cur["outcome"] = "open"
        events.append(cur)
    return states, events, int(np.asarray(raw, dtype=bool).sum())


def _first_true_runs(raw: np.ndarray) -> list[int]:
    raw = np.asarray(raw, dtype=bool)
    prev = np.concatenate([[False], raw[:-1]]) if len(raw) else raw
    return list(np.flatnonzero(raw & ~prev))


def detect_events(f: pd.DataFrame, spec, P: Params, symbol: str):
    """回傳 dict：C 候選事件、D 確認事件、B 簡單收復 MA5 事件（皆為 signal 位置清單）、狀態序列與計數。"""
    raw_c = f["bear"].to_numpy().copy()
    for cid in spec:
        raw_c &= f[f"c{cid}"].to_numpy()
    states, evs, raw_days = run_state(f, raw_c, P, symbol)
    raw_b = f["bear"].to_numpy() & f["c2"].to_numpy()
    return {
        "states": states, "events": evs, "raw_days": raw_days,
        "C": [(e["event_id"], e["start"]) for e in evs],
        "D": [(e["event_id"], e["resolve"]) for e in evs if e["outcome"] == "confirmed"],
        "B": [(f"{symbol}:B:{pd.Timestamp(f['date'].iloc[i]):%Y%m%d}", i) for i in _first_true_runs(raw_b)],
        "bear_days": np.flatnonzero(f["bear"].to_numpy()),
    }


# ───────────────────────── 標籤（後見之明，僅評分） ─────────────────────────
def label_all(raw: pd.DataFrame, atr: np.ndarray, P: Params) -> pd.DataFrame:
    """對每個位置計算標籤（向量化）。raw 為『原始時間軸』價格（不 shift）。"""
    n = len(raw)
    H = P.horizon
    o, h, l, c = (raw[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    off = 1 if P.mode == "post_close" else 0
    pos = np.arange(n)
    idx = pos[:, None] + off + np.arange(H)[None, :]
    valid = idx[:, -1] < n
    ic = np.minimum(idx, n - 1)
    E = c if P.mode == "post_close" else o
    hi, lo = h[ic], l[ic]
    out = {"valid": valid & np.isfinite(E) & (E > 0) & np.isfinite(atr) & (atr > 0)}

    def first(m):
        any_ = m.any(axis=1)
        return np.where(any_, m.argmax(axis=1), 10 ** 6)

    for tag, up, dn in (("atr", E + P.atr_up * atr, E - P.atr_dn * atr),
                        ("pct", E * (1 + P.pct_up), E * (1 - P.pct_dn))):
        iu, idn = first(hi >= up[:, None]), first(lo <= dn[:, None])
        out[f"succ_{tag}"] = (iu < 10 ** 6) & (iu < idn)       # 同日同時觸及 → 保守視為失敗
        out[f"fail_{tag}"] = (idn < 10 ** 6) & (idn <= iu)
    vm = valid[:, None]
    with np.errstate(invalid="ignore", divide="ignore"):
        out["mfe"] = np.where(valid, np.where(vm, hi, -np.inf).max(axis=1) / E - 1, np.nan) if n else np.array([])
        out["mae"] = np.where(valid, np.where(vm, lo, np.inf).min(axis=1) / E - 1, np.nan) if n else np.array([])
        for k in (5, 10, 20):
            j = pos + off + k - 1
            ok = j < n
            out[f"ret{k}"] = np.where(ok, c[np.minimum(j, n - 1)] / E - 1, np.nan)
    out["dlow"] = np.where(valid, np.where(vm, lo, np.inf).argmin(axis=1) + off, -1) if n else np.array([])
    df = pd.DataFrame(out)
    for k in ("mfe", "mae", "ret5", "ret10", "ret20"):
        df.loc[~df["valid"], k] = np.nan
    return df


# ───────────────────────── 指標 ─────────────────────────
def _metrics(ev: pd.DataFrame, bear_oracle: dict, P: Params, n_bear_days: int) -> dict:
    """ev：已貼標籤的事件表（含 valid 欄）。"""
    tot = int(len(ev))
    v = ev[ev["valid"]]
    n = int(len(v))
    m = {"events_total": tot, "valid_events": n, "invalid_events": tot - n}
    if n == 0:
        m["precision_atr"] = m["precision_pct"] = None
        return m
    m["precision_atr"] = float(v["succ_atr"].mean())
    m["precision_pct"] = float(v["succ_pct"].mean())
    m["false_reversal_atr"] = float(v["fail_atr"].mean())
    m["false_reversal_pct"] = float(v["fail_pct"].mean())
    for k in ("ret5", "ret10", "ret20"):
        m[f"mean_{k}"] = _mean(v[k])
        m[f"net_mean_{k}"] = None if m[f"mean_{k}"] is None else m[f"mean_{k}"] - P.cost
    m["mean_mfe10"], m["mean_mae10"] = _mean(v["mfe"]), _mean(v["mae"])
    m["net_mean_mfe10"] = None if m["mean_mfe10"] is None else m["mean_mfe10"] - P.cost
    m["mean_days_to_low"] = _mean(v["dlow"])
    m["signal_coverage"] = float(tot / n_bear_days) if n_bear_days else None
    for tag in ("atr", "pct"):
        orc = bear_oracle.get(tag, 0)
        hit = int(v.loc[v["is_signal_day_unique"], f"succ_{tag}"].sum()) if "is_signal_day_unique" in v else int(v[f"succ_{tag}"].sum())
        m[f"recall_{tag}"] = float(hit / orc) if orc else None
    net = (v.sort_values("date")["ret10"].dropna() - P.cost).to_numpy()
    if len(net):
        eq = np.cumprod(1 + net)
        m["max_drawdown_net10_sequence"] = float((eq / np.maximum.accumulate(eq) - 1).min())
    return m


def _mean(s):
    s = pd.Series(s).dropna()
    return float(s.mean()) if len(s) else None


# ───────────────────────── 管線 ─────────────────────────
def _prepare(prices, market, universe, P):
    clean, rep = sanitize_prices(prices, universe)
    mk = market_bear(market, P)
    frames, short = {}, []
    for sym, g in clean.groupby("symbol", sort=True):
        if len(g) < P.min_history:
            short.append(str(sym))
            continue
        frames[str(sym)] = g.reset_index(drop=True)
    rep["symbols_insufficient_history"] = short
    ind = dict(zip(clean["symbol"], clean["industry"])) if len(clean) else {}
    return clean, rep, mk, frames, ind


def _collect(frames, mk, ind, spec, P, lo_date, hi_date, rng_seed):
    """對一段日期（含端點）蒐集四個基準的已標籤事件。回傳 (dict[name]->DataFrame, n_bear_days, oracle, stats)。"""
    rows = {"A": [], "B": [], "C": [], "D": []}
    bear_pool, oracle = [], {"atr": 0, "pct": 0}
    n_bear, raw_days_c, starts_c, states_ct = 0, 0, 0, {"candidate": 0, "confirmed": 0, "failed": 0, "open": 0}
    for sym, g in frames.items():
        f = compute_features(g, mk, P)
        det = detect_events(f, spec, P, sym)
        lab = label_all(g, f["atr"].to_numpy(), P)
        dates = f["date"].to_numpy()
        inseg = (dates >= np.datetime64(lo_date)) & (dates <= np.datetime64(hi_date))
        bd = det["bear_days"]
        bd = bd[inseg[bd]]
        n_bear += int(len(bd))
        okb = bd[lab["valid"].to_numpy()[bd]]
        oracle["atr"] += int(lab["succ_atr"].to_numpy()[okb].sum())
        oracle["pct"] += int(lab["succ_pct"].to_numpy()[okb].sum())
        bear_pool += [(sym, int(i)) for i in bd]
        for name in ("B", "C", "D"):
            for eid, i in det[name]:
                if i is None or not inseg[i]:
                    continue
                r = lab.iloc[i].to_dict()
                r.update(event_id=eid, symbol=sym, industry=ind.get(sym, "UNKNOWN"), date=pd.Timestamp(dates[i]), pos=i)
                rows[name].append(r)
        e_in = [e for e in det["events"] if inseg[e["start"]]]
        starts_c += len(e_in)
        raw_days_c += int(det["raw_days"]) if inseg.any() else 0
        for e in e_in:
            states_ct[e["outcome"]] += 1
        frames[sym] = g  # no-op，保持不變
    # A：同一批空頭日隨機抽樣，數量 = C 事件數
    rng = np.random.default_rng(rng_seed)
    k = len(rows["C"])
    if bear_pool and k:
        pick = rng.choice(len(bear_pool), size=min(k, len(bear_pool)), replace=False)
        cache = {}
        for pi in sorted(pick):
            sym, i = bear_pool[pi]
            if sym not in cache:
                g = frames[sym]
                f = compute_features(g, mk, P)
                cache[sym] = (f, label_all(g, f["atr"].to_numpy(), P))
            f, lab = cache[sym]
            r = lab.iloc[i].to_dict()
            r.update(event_id=f"{sym}:A:{pd.Timestamp(f['date'].iloc[i]):%Y%m%d}", symbol=sym,
                     industry=ind.get(sym, "UNKNOWN"), date=pd.Timestamp(f["date"].iloc[i]), pos=i)
            rows["A"].append(r)
    out = {k_: (pd.DataFrame(v) if v else pd.DataFrame(columns=["valid", "succ_atr", "succ_pct", "fail_atr", "fail_pct",
                                                              "mfe", "mae", "ret5", "ret10", "ret20", "dlow", "event_id",
                                                              "symbol", "industry", "date", "pos"]))
           for k_, v in rows.items()}
    stats = {"raw_candidate_days": raw_days_c, "candidate_events": starts_c,
             "consecutive_trigger_rate": (float(1 - starts_c / raw_days_c) if raw_days_c else None),
             "outcomes": states_ct}
    return out, n_bear, oracle, stats


def _eval(frames, mk, ind, spec, P, lo, hi):
    ev, n_bear, orc, stats = _collect(frames, mk, ind, spec, P, lo, hi, P.seed)
    res = {k: _metrics(v, orc, P, n_bear) for k, v in ev.items()}
    res["_meta"] = {"bear_state_days": n_bear, "oracle_successes": orc, **stats}
    return res, ev


def _lift(res, tag="atr"):
    c, b = res["C"].get(f"precision_{tag}"), res["B"].get(f"precision_{tag}")
    return None if c is None or b is None else c - b


def _criteria(res, ev, P, min_events=50, min_lift=0.10):
    c, b = res["C"], res["B"]
    chk = {}
    chk["n_valid_candidate>=50"] = c["valid_events"] >= min_events
    for tag in ("atr", "pct"):
        lf = _lift(res, tag)
        chk[f"precision_lift_{tag}>=10pp"] = lf is not None and lf >= min_lift
    chk["mfe10_improves"] = c.get("mean_mfe10") is not None and b.get("mean_mfe10") is not None and c["mean_mfe10"] > b["mean_mfe10"]
    chk["mae_not_worse"] = c.get("mean_mae10") is not None and b.get("mean_mae10") is not None and c["mean_mae10"] >= b["mean_mae10"]
    chk["net_of_cost_improves"] = (c.get("net_mean_ret10") is not None and b.get("net_mean_ret10") is not None
                                   and c["net_mean_ret10"] > b["net_mean_ret10"]
                                   and c.get("net_mean_mfe10") > b.get("net_mean_mfe10"))
    return chk


def _dominance(ev, P, min_lift=0.10):
    """移除各維度（個股/產業/年度）事件數最多的組後，兩種標籤的精準度提升仍須 ≥10pp。"""
    out = {}
    C, B = ev["C"][ev["C"]["valid"]], ev["B"][ev["B"]["valid"]]
    for dim in ("symbol", "industry", "year"):
        c, b = C.copy(), B.copy()
        for d in (c, b):
            d["year"] = pd.to_datetime(d["date"]).dt.year if len(d) else []
        if not len(c):
            out[dim] = {"top_group": None, "dominated": True, "reason": "no_candidate_events"}
            continue
        top = c[dim].value_counts().idxmax()
        share = float((c[dim] == top).mean())
        c2, b2 = c[c[dim] != top], b[b[dim] != top]
        lifts = {}
        for tag in ("atr", "pct"):
            lifts[tag] = (float(c2[f"succ_{tag}"].mean() - b2[f"succ_{tag}"].mean()) if len(c2) and len(b2) else None)
        dom = any(v is None or v < min_lift for v in lifts.values())
        out[dim] = {"top_group": str(top), "top_share": share, "lift_without_top": lifts, "dominated": bool(dom)}
    return out


def _strat(ev_c):
    v = ev_c[ev_c["valid"]].copy()
    if not len(v):
        return {}
    v["year"] = pd.to_datetime(v["date"]).dt.year
    res = {}
    for dim in ("year", "industry", "symbol"):
        g = v.groupby(dim).agg(n=("valid", "size"), precision_atr=("succ_atr", "mean"), precision_pct=("succ_pct", "mean"),
                               mean_ret10=("ret10", "mean"))
        res[dim] = {str(k): {kk: (None if pd.isna(vv) else float(vv)) for kk, vv in row.items()} for k, row in g.iterrows()}
    return res


def pit_self_check(frames, mk, spec, P, frac=0.7):
    """未來竄改測試（實資料版）：把最後 (1-frac) 的日期之後的價格全部竄改，截止日前訊號/狀態必須完全相同。"""
    for sym, g in list(frames.items())[:20]:
        T = g["date"].iloc[int(len(g) * frac)]
        g2 = g.copy()
        m = g2["date"] > T
        for c in ("open", "high", "low", "close"):
            g2.loc[m, c] = g2.loc[m, c] * 7.3
        g2.loc[m, "high"] = g2.loc[m, "high"] * 1.5
        a, b = compute_features(g, mk, P), compute_features(g2, mk, P)
        da, db = detect_events(a, spec, P, sym), detect_events(b, spec, P, sym)
        sel = (a["date"] <= T).to_numpy()
        if not (da["states"][sel] == db["states"][sel]).all():
            return False
        for cid in COND_IDS:
            if not (a[f"c{cid}"].to_numpy()[sel] == b[f"c{cid}"].to_numpy()[sel]).all():
                return False
    return True


def _split_dates(dates, P, fracs=(0.6, 0.2)):
    d = np.array(sorted(pd.unique(pd.to_datetime(dates))))
    n = len(d)
    if n < 3 * (P.horizon + 20) + 30:
        raise ProbeError("交易日數不足以做 訓練/驗證/最終保留 切分")
    a, b = int(n * fracs[0]), int(n * (fracs[0] + fracs[1]))
    emb = P.horizon + 20
    return {"train": (d[0], d[a - emb - 1]), "validation": (d[a], d[b - emb - 1]), "final": (d[b], d[-1]),
            "embargo_trading_days": emb, "n_dates": n}


def run_probe(prices, market, universe, P: Params, out_dir: str | None = None, specs=SPECS):
    """完整管線。最終保留區只會執行一次（out_dir/final_run.lock 存在即拒絕）。"""
    report = {"mode": P.mode, "params": P.__dict__.copy(), "verdict": None, "reasons": []}
    try:
        clean, rep, mk, frames, ind = _prepare(prices, market, universe, P)
    except DataMissing as e:
        report.update(verdict="BLOCKED", reasons=[str(e)])
        return report, {}
    report["data"] = rep
    if not frames:
        report.update(verdict="INCONCLUSIVE", reasons=["清理後沒有任何歷史長度足夠的標的"])
        return report, {}
    if rep["universe_delisted_symbols"] == 0:
        report["reasons"].append("universe 內無任何下市標的：無法證明沒有存活者偏差，不得 PASS")
    if rep["universe_symbols_without_prices"] > 0 or (rep["universe_delisted_symbols"] > 0 and rep["delisted_symbols_with_prices"] < rep["universe_delisted_symbols"]):
        report["reasons"].append("部分（含下市）標的缺價格資料：存活者偏差風險，不得 PASS")
    try:
        sp = _split_dates(clean["date"], P)
    except ProbeError as e:
        report.update(verdict="INCONCLUSIVE", reasons=report["reasons"] + [str(e)])
        return report, {}
    report["splits"] = {k: ([str(x)[:10] for x in v] if isinstance(v, tuple) else v) for k, v in sp.items()}
    # 訓練：固定回撤門檻（只在訓練期挑，網格 DD_GRID）
    best = (None, -9)
    train_tbl = {}
    for dd in DD_GRID:
        Pd = replace(P, dd_thr=dd)
        lifts = []
        for spec in specs:
            r, _ = _eval(frames, mk, ind, spec, Pd, *sp["train"])
            if r["C"]["valid_events"] >= 30 and _lift(r) is not None:
                lifts.append(_lift(r))
        train_tbl[str(dd)] = {"n_specs_eligible": len(lifts), "mean_lift_atr": (float(np.mean(lifts)) if lifts else None)}
        if lifts and np.mean(lifts) > best[1]:
            best = (dd, float(np.mean(lifts)))
    report["training"] = {"dd_grid": train_tbl, "chosen_dd_thr": best[0]}
    if best[0] is None:
        report.update(verdict="INCONCLUSIVE", reasons=report["reasons"] + ["訓練期沒有任何規格達 30 個有效事件，無法固定門檻"])
        return report, {}
    Pf = replace(P, dd_thr=best[0])
    # 驗證：最多選一次規格
    vtab, chosen = {}, (None, -9)
    for spec in specs:
        r, _ = _eval(frames, mk, ind, spec, Pf, *sp["validation"])
        lf = _lift(r)
        vtab[str(spec)] = {"valid_events": r["C"]["valid_events"], "lift_atr": lf, "lift_pct": _lift(r, "pct")}
        if r["C"]["valid_events"] >= 30 and lf is not None and lf > chosen[1]:
            chosen = (spec, lf)
    report["validation"] = {"table": vtab, "chosen_spec": list(chosen[0]) if chosen[0] else None}
    if chosen[0] is None:
        report.update(verdict="INCONCLUSIVE", reasons=report["reasons"] + ["驗證期沒有任何規格達 30 個有效事件，不選規格、不動用最終保留區"])
        return report, {}
    spec = chosen[0]
    lock = os.path.join(out_dir, "final_run.lock") if out_dir else None
    if lock and os.path.exists(lock):
        raise ProbeError("最終保留區已執行過一次（final_run.lock 存在），拒絕再次執行/調參")
    pit_ok = pit_self_check(frames, mk, spec, Pf)
    res, ev = _eval(frames, mk, ind, spec, Pf, *sp["final"])
    crit = _criteria(res, ev, Pf)
    dom = _dominance(ev, Pf)
    sens = {}
    for s in (0.8, 1.2):
        rs_, ev_s = _eval(frames, mk, ind, spec, Pf.scaled(s), *sp["final"])
        sens[str(s)] = {"criteria": _criteria(rs_, ev_s, Pf.scaled(s)), "C": rs_["C"], "B": rs_["B"]}
    crit["not_dominated_by_symbol_industry_year"] = not any(d["dominated"] for d in dom.values())
    crit["sensitivity_pm20_no_flip"] = all(all(v["criteria"].values()) for v in sens.values())
    crit["point_in_time_future_tamper_ok"] = bool(pit_ok)
    survivorship = [r for r in report["reasons"] if "存活者偏差" in r]
    report["final"] = {"spec": list(spec), "results": res, "criteria": crit, "dominance": dom, "sensitivity": sens,
                       "stratification": _strat(ev["C"]), "primary_label": "atr（固定%標籤另列，PASS 需兩者皆過）"}
    if lock:
        os.makedirs(out_dir, exist_ok=True)
        with open(lock, "w") as fh:
            fh.write("final holdout executed once\n")
    if survivorship:
        report["verdict"] = "INCONCLUSIVE"
    elif res["C"]["valid_events"] < 50:
        report["verdict"] = "INCONCLUSIVE"
        report["reasons"].append("最終保留區有效候選事件 <50")
    elif all(crit.values()):
        report["verdict"] = "PASS"
    else:
        report["verdict"] = "FAIL"
        report["reasons"].append("未通過：" + ",".join(k for k, v in crit.items() if not v))
    return report, ev


# ───────────────────────── 合成資料（只用於機制測試；結果無任何研究意義） ─────────────────────────
def make_synthetic_panel(n_sym=12, n_days=900, seed=1, with_delisted=True):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2019-01-02", periods=n_days)
    mret = rng.normal(0, 0.009, n_days)
    mret[250:450] -= 0.0025
    mclose = 10000 * np.cumprod(1 + mret)
    market = pd.DataFrame({"date": dates, "close": mclose})
    rows, uni = [], []
    for k in range(n_sym):
        sym = f"S{k:02d}"
        r = 0.9 * mret + rng.normal(0, 0.013, n_days)
        cl = 50 * np.cumprod(1 + r)
        op = cl * (1 + rng.normal(0, 0.003, n_days))
        hi = np.maximum(op, cl) * (1 + np.abs(rng.normal(0, 0.006, n_days)))
        lo = np.minimum(op, cl) * (1 - np.abs(rng.normal(0, 0.006, n_days)))
        vol = rng.integers(1000, 9000, n_days).astype(float)
        end = n_days - 1
        delist = pd.NaT
        if with_delisted and k % 5 == 4:
            end = int(n_days * 0.8)
            delist = dates[end]
        rows.append(pd.DataFrame({"symbol": sym, "date": dates[:end + 1], "open": op[:end + 1], "high": hi[:end + 1],
                                  "low": lo[:end + 1], "close": cl[:end + 1], "volume": vol[:end + 1]}))
        uni.append({"symbol": sym, "list_date": dates[0], "delist_date": delist, "industry": f"IND{k % 3}"})
    return pd.concat(rows, ignore_index=True), market, pd.DataFrame(uni)


# ───────────────────────── CLI ─────────────────────────
def _load_dir(d):
    need = {"prices": "prices.csv", "market": "market.csv", "universe": "universe.csv"}
    miss = [fn for fn in need.values() if not os.path.isfile(os.path.join(d, fn))]
    if miss:
        raise DataMissing("資料目錄缺少必要檔案：" + ",".join(miss))
    return tuple(pd.read_csv(os.path.join(d, fn), dtype={"symbol": str}) for fn in need.values())


def _dump(report, ev, out):
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2, default=str)
    if ev:
        cols = ["event_id", "symbol", "industry", "date", "valid", "succ_atr", "fail_atr", "succ_pct", "fail_pct", "mfe", "mae", "ret5", "ret10", "ret20", "dlow"]
        allv = pd.concat([v.assign(baseline=k)[["baseline"] + cols] for k, v in ev.items() if len(v)], ignore_index=True)
        allv.to_csv(os.path.join(out, "events_detail.csv"), index=False)
    else:
        pd.DataFrame(columns=["baseline", "event_id", "symbol", "industry", "date", "valid", "succ_atr", "fail_atr",
                              "succ_pct", "fail_pct", "mfe", "mae", "ret5", "ret10", "ret20", "dlow"]).to_csv(
            os.path.join(out, "events_detail.csv"), index=False)


def main(argv=None):
    ap = argparse.ArgumentParser(description="空頭反轉點可行性 R1（離線研究）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--data-dir", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--mode", default="post_close", choices=["post_close", "pre_open"])
    s = sub.add_parser("synthetic")
    s.add_argument("--out", required=True)
    s.add_argument("--mode", default="post_close", choices=["post_close", "pre_open"])
    a = ap.parse_args(argv)
    P = Params(mode=a.mode)
    if a.cmd == "run":
        try:
            prices, market, universe = _load_dir(a.data_dir)
        except DataMissing as e:
            rep = {"verdict": "BLOCKED", "reasons": [str(e)], "mode": a.mode}
            _dump(rep, {}, a.out)
            print("verdict: BLOCKED —", e)
            return 2
        rep, ev = run_probe(prices, market, universe, P, out_dir=a.out)
        _dump(rep, ev, a.out)
        print("verdict:", rep["verdict"])
        return 0 if rep["verdict"] in ("PASS", "FAIL", "INCONCLUSIVE", "BLOCKED") else 1
    prices, market, universe = make_synthetic_panel()
    rep, ev = run_probe(prices, market, universe, P, out_dir=a.out)
    rep["BANNER"] = "SYNTHETIC_MECHANICS_ONLY_NOT_A_RESULT：隨機合成資料僅驗證管線機制，不構成任何研究結論"
    rep["synthetic_pipeline_verdict_field_is_not_a_research_verdict"] = rep.pop("verdict")
    _dump(rep, ev, a.out)
    print("SYNTHETIC mechanics-only run complete; no research verdict.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
