# -*- coding: utf-8 -*-
"""【R44】葛蘭碧八法則（日線 60MA）訊號偵測：純函式、不碰網路、不使用未來 K 線。

訊號代碼（買 B／賣 S）：
  B1 突破上揚季線｜B2 假跌破後收復上揚季線｜B3 回測上揚季線支撐｜B4 負乖離過大反彈
  S1 跌破下彎季線｜S2 假突破後跌回下彎季線下｜S3 反彈遇下彎季線壓力｜S4 正乖離過大

所有門檻集中在 GRANVILLE_CFG（可傳入 cfg 覆寫）；說明文字由 cfg 動態產生，不會與程式脫節。
一律以「收盤後」判斷：第 t 根 K 線的訊號只用 index ≤ t 的資料；進場時點由回測／使用者自行決定（回測用 t+1 開盤）。

定義（t＝訊號日；m＝MA60；dev＝(收盤/m−1)×100；斜率＝(m[t]/m[t−L]−1)×100，L＝slope_lookback）
  上揚＝斜率 > +slope_eps_pct；下彎＝斜率 < −slope_eps_pct；其餘為走平（B1/B2/B3、S1/S2/S3 皆不觸發）
  低於季線＝收盤 < m；高於季線＝收盤 > m；「連續天數 n」＝訊號日前一日往回連續在該側的收盤根數
  B1：上揚；前日收盤<m、今日收盤>m；n ≥ b1_min_below_days（真正的下方整理後突破）
  B2：上揚；前日收盤<m、今日收盤>m；1 ≤ n ≤ fake_max_days（短暫跌破）；跌破首日 m 仍上揚；
      n 日內最低收盤 ≥ m×(1−fake_max_depth_pct%)（假跌破、不是崩跌）
  B3：上揚；前兩日收盤皆≥m（沒有穿越）；今日收盤≥m；今日最低價在 m×(1±touch_pct%)；今日收盤≥開盤（止跌）；
      前 pullback_window 日內曾有收盤高於 m ≥ pullback_from_pct%（先漲離再回測）
  B4：前一日 dev ≤ b4_dev_pct（負乖離過大）且今日收盤>前日收盤、今日收盤>開盤（以紅K反彈確認）。不看 MA60 斜率
  S1~S4 為上列對稱：S1 下彎、前日收盤>m、今日收盤<m、n(高於)≥s1_min_above_days；
      S2 下彎、1≤n≤fake_max_days、突破首日 m 仍下彎、n 日內最高收盤≤m×(1+fake_max_depth_pct%)；
      S3 下彎、前兩日收盤皆≤m、今日收盤<m、今日最高價在 m×(1±touch_pct%)、今日收盤≤開盤、
      前 pullback_window 日內曾有收盤低於 m ≥ pullback_from_pct%；
      S4 前一日 dev ≥ s4_dev_pct，今日收盤<前日收盤、今日收盤<開盤（轉弱確認）

資料處理：缺 OHLC 的 K 線視為不存在；有 Volume 欄且 Volume==0 視為停牌日剔除（drop_zero_volume）；
不足 min_bars(cfg) 根 → 狀態 MISSING_DATA（不補造行情、不觸發）。
"""
from __future__ import annotations

from typing import Dict, Iterable, List, Optional

import numpy as np
import pandas as pd

CODES = ("B1", "B2", "B3", "B4", "S1", "S2", "S3", "S4")

GRANVILLE_CFG: Dict[str, float] = {
    "ma_n": 60,
    "slope_lookback": 5,
    "slope_eps_pct": 0.05,
    "b1_min_below_days": 5,
    "s1_min_above_days": 5,
    "fake_max_days": 4,
    "fake_max_depth_pct": 5.0,
    "touch_pct": 1.0,
    "pullback_from_pct": 3.0,
    "pullback_window": 10,
    "b4_dev_pct": -15.0,
    "s4_dev_pct": 20.0,
    "drop_zero_volume": 1,
}


def cfg_with(**kw) -> Dict[str, float]:
    c = dict(GRANVILLE_CFG)
    bad = [k for k in kw if k not in c]
    if bad:
        raise KeyError(f"unknown config keys: {bad}")
    c.update(kw)
    return c


def names(cfg: Optional[dict] = None) -> Dict[str, str]:
    return {"B1": "突破上揚季線", "B2": "假跌破後收復上揚季線", "B3": "回測上揚季線支撐", "B4": "負乖離過大反彈",
            "S1": "跌破下彎季線", "S2": "假突破後跌回下彎季線下", "S3": "反彈遇下彎季線壓力", "S4": "正乖離過大"}


def rule_text(code: str, cfg: Optional[dict] = None) -> str:
    c = cfg or GRANVILLE_CFG
    L, eps = int(c["slope_lookback"]), c["slope_eps_pct"]
    up, dn = f"MA60 上揚（{L}日斜率>+{eps}%）", f"MA60 下彎（{L}日斜率<−{eps}%）"
    return {
        "B1": f"{up}；前日收盤<MA60、今日收盤>MA60；之前連續低於MA60至少{int(c['b1_min_below_days'])}日",
        "B2": f"{up}；前日收盤<MA60、今日收盤>MA60；跌破僅{1}~{int(c['fake_max_days'])}日、跌破首日MA60仍上揚、最低收盤不低於MA60×(1−{c['fake_max_depth_pct']}%)",
        "B3": f"{up}；前兩日收盤≥MA60；今日最低價在MA60±{c['touch_pct']}%內、收盤≥MA60且≥開盤；前{int(c['pullback_window'])}日內曾高於MA60至少{c['pullback_from_pct']}%",
        "B4": f"前一日乖離≤{c['b4_dev_pct']}%（乖離＝(收盤/MA60−1)×100）；今日收盤>前日收盤且收紅（收盤>開盤）",
        "S1": f"{dn}；前日收盤>MA60、今日收盤<MA60；之前連續高於MA60至少{int(c['s1_min_above_days'])}日",
        "S2": f"{dn}；前日收盤>MA60、今日收盤<MA60；突破僅1~{int(c['fake_max_days'])}日、突破首日MA60仍下彎、最高收盤不高於MA60×(1+{c['fake_max_depth_pct']}%)",
        "S3": f"{dn}；前兩日收盤≤MA60；今日最高價在MA60±{c['touch_pct']}%內、收盤<MA60且≤開盤；前{int(c['pullback_window'])}日內曾低於MA60至少{c['pullback_from_pct']}%",
        "S4": f"前一日乖離≥+{c['s4_dev_pct']}%；今日收盤<前日收盤且收黑（收盤<開盤）",
    }[code]


def min_bars(cfg: Optional[dict] = None) -> int:
    c = cfg or GRANVILLE_CFG
    return int(c["ma_n"]) + int(c["slope_lookback"]) + int(max(c["pullback_window"], c["fake_max_days"] + 2, 3)) + 2


def clean_ohlc(df: pd.DataFrame, cfg: Optional[dict] = None) -> pd.DataFrame:
    """欄位名不分大小寫（Open/open…）；回傳依日期排序、去重、剔除缺值與停牌日的 DataFrame（小寫欄位 open/high/low/close）。"""
    c = cfg or GRANVILLE_CFG
    if df is None or len(df) == 0:
        return pd.DataFrame(columns=["open", "high", "low", "close"])
    d = df.copy()
    d.columns = [str(x).lower() for x in d.columns]
    if "date" in d.columns and not isinstance(d.index, pd.DatetimeIndex):
        d = d.set_index(pd.to_datetime(d["date"]))
    d = d[~d.index.duplicated(keep="last")].sort_index()
    need = ["open", "high", "low", "close"]
    if any(k not in d.columns for k in need):
        return pd.DataFrame(columns=need)
    for k in need:
        d[k] = pd.to_numeric(d[k], errors="coerce")
    d = d.dropna(subset=need)
    d = d[(d[["open", "high", "low", "close"]] > 0).all(axis=1) & np.isfinite(d[need]).all(axis=1)]
    if c.get("drop_zero_volume") and "volume" in d.columns:
        v = pd.to_numeric(d["volume"], errors="coerce")
        d = d[~(v == 0)]
    return d


def indicators(d: pd.DataFrame, cfg: Optional[dict] = None) -> pd.DataFrame:
    c = cfg or GRANVILLE_CFG
    out = d.copy()
    out["ma60"] = out["close"].rolling(int(c["ma_n"])).mean()
    L = int(c["slope_lookback"])
    out["slope_pct"] = (out["ma60"] / out["ma60"].shift(L) - 1) * 100
    out["dev_pct"] = (out["close"] / out["ma60"] - 1) * 100
    return out


def status(df: pd.DataFrame, cfg: Optional[dict] = None) -> dict:
    d = clean_ohlc(df, cfg)
    need = min_bars(cfg)
    if len(d) < need:
        return {"status": "MISSING_DATA", "bars": int(len(d)), "need": need,
                "reason": f"有效日K {len(d)} 根，至少需要 {need} 根（MA60＋斜率＋回看）；不補造行情、不觸發訊號"}
    return {"status": "OK", "bars": int(len(d)), "need": need, "reason": ""}


def _evaluate(ix: pd.DataFrame, t: int, cfg: dict) -> List[str]:
    """只讀 ix.iloc[:t+1]。回傳 t 這根 K 線觸發的代碼清單。"""
    c = cfg
    L = int(c["slope_lookback"]); eps = float(c["slope_eps_pct"])
    cl, op, hi, lo = ix["close"].values, ix["open"].values, ix["high"].values, ix["low"].values
    m, sl, dev = ix["ma60"].values, ix["slope_pct"].values, ix["dev_pct"].values
    if t < 2 or not (np.isfinite(m[t]) and np.isfinite(m[t - 1]) and np.isfinite(sl[t])):
        return []
    rising = lambda j: bool(np.isfinite(sl[j]) and sl[j] > eps)
    falling = lambda j: bool(np.isfinite(sl[j]) and sl[j] < -eps)
    below = lambda j: bool(np.isfinite(m[j]) and cl[j] < m[j])
    above = lambda j: bool(np.isfinite(m[j]) and cl[j] > m[j])
    hit: List[str] = []

    def streak(fn):
        n, j = 0, t - 1
        while j >= 0 and fn(j):
            n += 1; j -= 1
        return n, j + 1  # n 日、連續區間首日索引

    if above(t) and below(t - 1) and rising(t):
        n, s = streak(below)
        if n >= int(c["b1_min_below_days"]):
            hit.append("B1")
        if 1 <= n <= int(c["fake_max_days"]) and rising(s) and cl[s:t].min() >= m[s:t][np.argmin(cl[s:t])] * (1 - c["fake_max_depth_pct"] / 100):
            # 以最低收盤當日的 MA60 計算跌破深度（用當日已知的 MA60，不看未來）
            hit.append("B2")
    if below(t) and above(t - 1) and falling(t):
        n, s = streak(above)
        if n >= int(c["s1_min_above_days"]):
            hit.append("S1")
        if 1 <= n <= int(c["fake_max_days"]) and falling(s) and cl[s:t].max() <= m[s:t][np.argmax(cl[s:t])] * (1 + c["fake_max_depth_pct"] / 100):
            hit.append("S2")
    W = int(c["pullback_window"]); tp = c["touch_pct"] / 100
    if rising(t) and cl[t] >= m[t] and cl[t - 1] >= m[t - 1] and cl[t - 2] >= m[t - 2] and cl[t] >= op[t] \
            and m[t] * (1 - tp) <= lo[t] <= m[t] * (1 + tp):
        w = dev[max(0, t - W):t]
        if len(w) and np.nanmax(w) >= c["pullback_from_pct"]:
            hit.append("B3")
    if falling(t) and cl[t] < m[t] and cl[t - 1] <= m[t - 1] and cl[t - 2] <= m[t - 2] and cl[t] <= op[t] \
            and m[t] * (1 - tp) <= hi[t] <= m[t] * (1 + tp):
        w = dev[max(0, t - W):t]
        if len(w) and np.nanmin(w) <= -c["pullback_from_pct"]:
            hit.append("S3")
    if np.isfinite(dev[t - 1]):
        if dev[t - 1] <= c["b4_dev_pct"] and cl[t] > cl[t - 1] and cl[t] > op[t]:
            hit.append("B4")
        if dev[t - 1] >= c["s4_dev_pct"] and cl[t] < cl[t - 1] and cl[t] < op[t]:
            hit.append("S4")
    return [h for h in CODES if h in hit]


def _row(ix: pd.DataFrame, t: int, code: str, cfg: dict) -> dict:
    r = ix.iloc[t]
    nm = names()[code]
    vals = {"close": float(r["close"]), "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]),
            "ma60": float(r["ma60"]), "ma60_slope_pct": float(r["slope_pct"]), "dev_pct": float(r["dev_pct"]),
            "prev_close": float(ix["close"].iloc[t - 1]), "prev_dev_pct": float(ix["dev_pct"].iloc[t - 1])}
    detail = (f"{code} {nm}｜收{vals['close']:.2f} 開{vals['open']:.2f} 高{vals['high']:.2f} 低{vals['low']:.2f}｜"
              f"MA60 {vals['ma60']:.2f}（{cfg['slope_lookback']:.0f}日斜率{vals['ma60_slope_pct']:+.2f}%）｜"
              f"乖離 {vals['dev_pct']:+.2f}%（前日 {vals['prev_dev_pct']:+.2f}%）")
    return {"date": ix.index[t].strftime("%Y-%m-%d"), "code": code, "name": nm, "side": "買" if code[0] == "B" else "賣",
            "condition": rule_text(code, cfg), "detail": detail, **vals}


def detect_signals(df: pd.DataFrame, cfg: Optional[dict] = None, codes: Optional[Iterable[str]] = None,
                   start: Optional[str] = None, end: Optional[str] = None) -> List[dict]:
    """回傳所有訊號（同一根 K 線多條規則各一列）。資料不足回空清單（用 status() 看原因）。"""
    c = cfg or GRANVILLE_CFG
    d = clean_ohlc(df, c)
    if len(d) < min_bars(c):
        return []
    ix = indicators(d, c)
    want = set(codes) if codes else set(CODES)
    s = pd.Timestamp(start) if start else None
    e = pd.Timestamp(end) if end else None
    out = []
    for t in range(int(c["ma_n"]) + int(c["slope_lookback"]), len(ix)):
        day = ix.index[t]
        if (s is not None and day < s) or (e is not None and day > e):
            continue
        for code in _evaluate(ix, t, c):
            if code in want:
                out.append(_row(ix, t, code, c))
    return out


def latest_signals(df: pd.DataFrame, cfg: Optional[dict] = None, codes: Optional[Iterable[str]] = None) -> List[dict]:
    """只看最後一根 K 線（掃描用）。"""
    c = cfg or GRANVILLE_CFG
    d = clean_ohlc(df, c)
    if len(d) < min_bars(c):
        return []
    ix = indicators(d, c)
    want = set(codes) if codes else set(CODES)
    return [_row(ix, len(ix) - 1, k, c) for k in _evaluate(ix, len(ix) - 1, c) if k in want]


def scan_universe(frames: Dict[str, pd.DataFrame], codes: Optional[Iterable[str]] = None, cfg: Optional[dict] = None,
                  lookback_days: Optional[int] = None) -> dict:
    """依訊號篩選：frames＝{代號: 日K DataFrame}。lookback_days=None 只看最後一根；否則看最近 N 根內所有訊號。
    回傳 {"rows": [...], "missing": [{"symbol","reason"}]}"""
    rows, missing = [], []
    for sym, df in frames.items():
        st = status(df, cfg)
        if st["status"] != "OK":
            missing.append({"symbol": sym, "reason": st["reason"]}); continue
        if lookback_days is None:
            sig = latest_signals(df, cfg, codes)
        else:
            d = clean_ohlc(df, cfg)
            sig = detect_signals(d, cfg, codes, start=d.index[max(0, len(d) - int(lookback_days))].strftime("%Y-%m-%d"))
        rows += [{"symbol": sym, **s} for s in sig]
    return {"rows": rows, "missing": missing}


def _day_key(x) -> str:
    """任何日期型別（Timestamp／datetime／date／numpy datetime64／字串）統一成 YYYY-MM-DD；無法解析回傳空字串。"""
    try:
        return pd.Timestamp(x).strftime("%Y-%m-%d")
    except Exception:
        return ""


def marker_traces(go, signals: List[dict], visible_dates, price_df: pd.DataFrame) -> list:
    """圖表標記：回傳 plotly traces（買進訊號畫在最低價下方、賣出畫在最高價上方）。
    visible_dates：圖上的日期（字串、Timestamp、DatetimeIndex 皆可，內部統一成 YYYY-MM-DD 比對）；不在圖內的訊號不畫。
    price_df：圖上用的 OHLC（index 同樣可為任何日期型別）。x 座標輸出為圖上實際使用的日期字串（與類別軸標籤一致）。
    同日多訊號合併成一個標記，hover 列出全部。"""
    vis = {k for k in (_day_key(d) for d in list(visible_dates)) if k}
    pdf = price_df.copy()
    pdf.index = [_day_key(d) for d in pdf.index]
    pdf = pdf[~pdf.index.duplicated(keep="last")]
    by_day: Dict[str, list] = {}
    for s in signals:
        k = _day_key(s["date"])
        if k in vis and k in pdf.index:
            by_day.setdefault(k, []).append(s)
    traces = []
    lo = pdf["Low"] if "Low" in pdf.columns else pdf["low"]
    hi = pdf["High"] if "High" in pdf.columns else pdf["high"]
    for side, sym, color, pos in (("買", "triangle-up", "#ffd54f", "below"), ("賣", "triangle-down", "#40c4ff", "above")):
        xs, ys, txt, hov = [], [], [], []
        for day, ss in sorted(by_day.items()):
            mine = [s for s in ss if s["side"] == side]
            if not mine:
                continue
            xs.append(day)
            ys.append(float(lo.loc[day]) * 0.985 if pos == "below" else float(hi.loc[day]) * 1.015)
            txt.append("+".join(s["code"] for s in mine))
            hov.append("<br>".join(f"<b>{s['code']} {s['name']}</b><br>條件：{s['condition']}<br>{s['detail']}" for s in mine))
        if xs:
            traces.append(go.Scatter(x=xs, y=ys, mode="markers+text", text=txt, textposition="bottom center" if pos == "below" else "top center",
                                     marker=dict(symbol=sym, size=11, color=color, line=dict(width=1, color="#000")),
                                     textfont=dict(color=color, size=11), hovertext=hov, hoverinfo="text",
                                     name=f"葛蘭碧{side}訊號"))
    return traces


def chart_markers(go, full_df: pd.DataFrame, view_df: pd.DataFrame, cfg: Optional[dict] = None):
    """主圖用：full_df＝完整日K（用來算訊號，只含當日以前資料的規則），view_df＝畫面內K線（index 任何日期型別）。
    回傳 (traces, notice)：notice 為給使用者看的說明（資料不足／畫面內無訊號／空字串＝有標記）。"""
    st = status(full_df, cfg)
    if st["status"] != "OK":
        return [], f"葛蘭碧訊號：資料不足（{st['reason']}）"
    start = _day_key(view_df.index[0])
    sigs = detect_signals(full_df, cfg, start=start)
    traces = marker_traces(go, sigs, list(view_df.index), view_df)
    if not traces:
        return [], "葛蘭碧訊號：畫面內這段期間沒有觸發任何一條規則。"
    return traces, ""
