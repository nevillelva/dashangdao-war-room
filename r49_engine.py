# -*- coding: utf-8 -*-
"""【R49】可成交回測引擎（只讀本機檔案，不連網、不連資料庫、不下單）。不改 r48_backtest.py。

重跑：  python3 r49_engine.py --data /home/claude/r48_data --r49 /home/claude/r49_data
研究用（鏡像還原）：加 --adj adjusted_research（輸出到 results/research/，不與主口徑混合）

========================= 規則（跑資料前寫死，不得看結果後調整） =========================
訊號／參數：沿用 R46/R48（granville.GRANVILLE_CFG、COMBO_WINDOW=60、成本 0.00585、切分 2024-03-31、H=5/10/20）。
時間：T 收盤訊號 → T+1 開盤進 → T+H 收盤出（事件出場：planned = 事件日次一交易日，at='open'）。

1. 漲跌停（用原始價）
   參考價優先序：官方／公司行動檔 ref_price > 還原檔 adj_factor 推得（前收×前因子/當日因子） > 前一根原始收盤。
   公司行動檔有 limit_up/limit_down 欄時直接採用。
   漲停＝參考價×1.1 向下取至升降單位；跌停＝參考價×0.9 向上取。
   股票升降單位：<10:0.01、<50:0.05、<100:0.1、<500:0.5、<1000:1、其餘 5；代號 00 開頭(ETF)：<50:0.01、其餘 0.05。
   未模擬：新上市前 5 日無漲跌幅、個別 ETF 無漲跌幅。
2. 進場：當日無 K 線（停牌/缺日/零量）→ unfill_suspended（不追價）；一價（開=高=低=收）且 ≥ 漲停 → unfill_limit_up；
   其他（含一價鎖跌停、未鎖漲跌停的一價）可買，用開盤價。
3. 出場（賣）。一價鎖漲停可賣。停牌/缺日＝仍持倉，順延。
   conservative（主口徑 PRIMARY_MODE）：賣價點（計畫日收盤／開盤）≤ 跌停即視為賣不掉。
   base（一般情境）：僅「一價鎖跌停且量能不足」視為賣不掉；量能證據＝當日量 ≥ 前 20 根成交量中位數×20%。
                    有量的一價跌停、或非一價的跌停價（當日有其他成交價）→ 依跌停價成交。
   順延：之後第一個可賣交易日「開盤」成交；conservative 若開盤 ≤ 跌停但收盤 > 跌停，於該日收盤成交。
4. 到資料末仍賣不掉 → status=unexitable：保留在樣本內，以最後收盤估值（主統計），net_worst＝−100%（最壞估計）。
5. 事前過濾（只用訊號日(含)以前資料）：exante_anomaly（還原股 T-1~T；未還原股回看 76 根~T 有大跳動，R46 門檻）、
   exante_missing_day（T 前一交易日缺 K）、exante_adj_unavailable（回看 76 根~T 有 adj 不可用）。
6. 事後品質旗標（持有期 entry~exit）：flag_jump、flag_missing_day、flag_adj_unavailable。
   一律不剔除已入場交易；僅提供 *_noflag 敏感度。持有期內 adj 不可用時 ret 改用「原始價×股數調整」(price_ret)。
7. 切分：訊號日 > 2024-03-31 → oos；訊號日 ≤ 切分且實際出場日 > 切分 → purged（不計入 train；仍在 all）；其餘 train。
8. 去重：同股同訊號同 H 同 mode，前一筆尚未出場（實際出場日曆序 ≥ 本次訊號日）→ dedupe。
9. 基準（看結果前鎖定）
   主基準 pool：同股票池(universe)、同進場日開盤、同實際出場日與出場價點（收盤／開盤；缺 K 者用之前最後收盤）、
     同報酬口徑（還原股池用還原價、未還原池用原始價）、排除自身；同儕須通過相同的事前過濾與進場可成交規則。
     費用一致：同儕也扣 0.585%，故 excess_pool = ret − pool_ret（買賣兩側相同式）。同儕數 < 20 → 不提供。
     敏感度 pool_noflag：同儕再排除持有期內跳動/缺日者。
   次基準 TAIEX 價格對價格：excess_taiex = price_ret − taiex_ret −（買訊號扣 0.00585）。
10. 推論：CI/p 以「訊號日區塊 bootstrap」(區塊＝連續 H 個交易日，固定種子 20261222，N=10000)；
    另做股票群聚 bootstrap 敏感度。多重比較：同一 (universe, mode, sample) 內所有 signal×H 的主基準超額 p 值
    做 Holm(控 FWER) 與 Benjamini-Hochberg(控 FDR)。n<30 不給 p 值。
賣訊號 S1~S4、B4_then_S3：只報告訊號後價格變化（不扣成本、不視為可放空）。

========================= 函式介面（供事件出場重用） =========================
m = load(data="/home/claude/r48_data", r49="/home/claude/r49_data", trusted=None)
      -> Market(stocks{sym:Stock}, cal, taiex, shares, markets, sources)
      trusted=代號集合時只有這些股票用還原價（其餘原始價）；None 時讀 r49/actions/coverage.csv 的 coverage=full，
      沒有該欄則凡還原檔有 adj_status=ok 者視為還原。同儕股票池依 Stock.universe（可改名，trades 的 universe 欄要一致）。
s = m.stocks[sym]                     # s.d：K 線(open..=使用價, raw_*)；signal_idx＝s.d 的列位置；s.cal_of[i]＝大盤日曆序
signals(s) -> {code: [signal_idx,...]}  (8 法則 + B4_then_S3 / B4_then_B1)
exante_reject(s, signal_idx) -> None 或原因字串
try_enter(s, signal_idx) -> {status, cal_idx, date, price_raw, price_used}
      status: filled / no_future / data_not_in_calendar / exante_* / unfill_suspended / unfill_limit_up
try_exit(s, planned_cal_idx, mode="conservative", at="close") -> {status, cal_idx, date, price_point, price_raw,
      price_used, deferred_days, defer_reason}   status: filled / deferred / unexitable / no_future
make_trade(m, s, signal_idx, planned_cal_idx, mode="conservative", at="close", sell=False) -> dict（TRADE_COLS 子集）
      planned_cal_idx 必須 > 進場日曆序（當沖不允許）。事件出場：planned_cal_idx=事件訊號日曆序+1, at="open"。
      呼叫端自行補 universe(=s.universe)、signal、H 欄。
add_pool_benchmark(m, trades_df) -> df（加 pool_ret, pool_n, excess_pool, pool_ret_noflag, excess_pool_noflag）
summarize(trades_df) -> df（group: universe, mode, signal, H × sample all/train/oos；需有上述欄位）
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import math
import os
import warnings
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

import granville as G
import granville_bt as B
import r48_backtest as R

COST, SPLIT, HORIZONS, SIGNALS, SELL = R.COST, R.SPLIT, R.HORIZONS, R.SIGNALS, R.SELL
LOOKBACK = R.LOOKBACK
MODES = ("conservative", "base")
PRIMARY_MODE = "conservative"
VOL_EVIDENCE = 0.20
MIN_PEERS = 20
MIN_N_P = 30
SEED, N_BOOT = 20261222, 10000
ENTERED = ("filled", "deferred", "unexitable")
TRADE_COLS = ["universe", "mode", "symbol", "signal", "H", "t", "signal_cal_idx", "signal_date", "sample", "year", "status",
              "entry_cal_idx", "entry_date", "exit_cal_idx", "exit_date", "planned_exit_date", "price_point",
              "deferred_days", "defer_reason", "entry_raw", "exit_raw", "entry_used", "exit_used",
              "ret", "net", "net_worst", "net_worst_fill", "price_ret", "taiex_ret", "excess_taiex",
              "flag_jump", "flag_missing_day", "flag_adj_unavailable"]
EPS = 1e-6


def tick_size(price: float, symbol: str) -> float:
    if str(symbol).startswith("00"):
        return 0.01 if price < 50 else 0.05
    for bound, tick in ((10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1.0)):
        if price < bound - EPS:
            return tick
    return 5.0


def limit_prices(ref: float, symbol: str):
    up, dn = ref * 1.1, ref * 0.9
    tu, td = tick_size(up, symbol), tick_size(dn, symbol)
    return (round(math.floor(up / tu + 1e-7) * tu, 2), round(math.ceil(dn / td - 1e-7) * td, 2))


@dataclass
class Stock:
    symbol: str
    d: pd.DataFrame
    restored: bool
    cal: pd.DatetimeIndex
    universe: str = ""

    def __post_init__(self):
        self.universe = "all" if self.restored else "all_unadjusted"


def build_stock(symbol, df, restored, cal, ref_prices=None, limits=None, market="") -> Stock:
    """df：index=日期 OHLC(原始)+volume；restored 時另含 adj_*、adj_status（可含 adj_factor）。"""
    base = R.prepare_stock(symbol, df, restored)
    d = base["d"]
    s = Stock(symbol, d, restored, cal)
    s.market = market
    s.impossible = base["impossible"]
    s.anom = np.asarray(base["anom"], bool)
    s.cal_of = cal.get_indexer(d.index)
    s.pos = np.full(len(cal), -1)
    s.pos[s.cal_of[s.cal_of >= 0]] = np.arange(len(d))[s.cal_of >= 0]
    for k in ("open", "high", "low", "close"):
        setattr(s, k, d[k].to_numpy(float))
        setattr(s, "raw_" + k, d["raw_" + k].to_numpy(float))
    s.bad = d["bad_adj"].to_numpy(bool)
    # 股數倍數指標（還原檔 adj_volume/volume＝之後股數事件倍數）：可涵蓋配股/減資/面額變更
    s.share_k = None
    if restored and "adj_volume" in d.columns:
        with np.errstate(divide="ignore", invalid="ignore"):
            s.share_k = pd.to_numeric(d["adj_volume"], errors="coerce").to_numpy(float) / d["volume"].to_numpy(float)
    s.volume = d["volume"].to_numpy(float) if "volume" in d.columns else np.full(len(d), np.nan)
    s.vol_med = pd.Series(s.volume).shift(1).rolling(20, min_periods=1).median().to_numpy()
    factor = pd.to_numeric(d["adj_factor"], errors="coerce").to_numpy(float) if restored and "adj_factor" in d.columns else None
    n = len(d)
    s.limit_up, s.limit_dn = np.full(n, np.inf), np.full(n, -np.inf)
    s.ref_source = [""] * n
    ref_prices, limits = ref_prices or {}, limits or {}
    for i in range(n):
        day = d.index[i]
        ref, src = ref_prices.get(day), "official_or_actions"
        if ref is None or not ref > 0:
            if i == 0:
                ref, src = None, ""
            else:
                ref, src = s.raw_close[i - 1], "prev_close"
                if factor is not None and not s.bad[i] and not s.bad[i - 1] and factor[i] > 0 and factor[i - 1] > 0 \
                        and abs(factor[i] / factor[i - 1] - 1) > 1e-5:
                    ref, src = ref * factor[i - 1] / factor[i], "adj_factor"
        if ref is not None:
            s.limit_up[i], s.limit_dn[i] = limit_prices(ref, symbol)
            s.ref_source[i] = src
        if day in limits:
            s.limit_up[i], s.limit_dn[i] = limits[day]
    return s


def _one_price(s, i) -> bool:
    return s.raw_open[i] == s.raw_high[i] == s.raw_low[i] == s.raw_close[i]


def exante_reject(s: Stock, i: int):
    """只讀 index ≤ i 的資料。"""
    if s.bad[max(0, i - LOOKBACK):i + 1].any():
        return "exante_adj_unavailable"
    p = s.cal_of[i]
    if p > 0 and s.pos[p - 1] < 0 and i > 0:
        return "exante_missing_day"
    if s.anom[max(0, i - (1 if s.restored else LOOKBACK)):i + 1].any():
        return "exante_anomaly"
    return None


def try_enter(s: Stock, i: int) -> dict:
    out = {"status": "filled", "cal_idx": None, "date": None, "price_raw": np.nan, "price_used": np.nan}
    p = s.cal_of[i]
    if p < 0:
        out["status"] = "data_not_in_calendar"; return out
    why = exante_reject(s, i)
    if why:
        out["status"] = why; return out
    j = p + 1
    if j >= len(s.cal):
        out["status"] = "no_future"; return out
    out.update(cal_idx=int(j), date=str(s.cal[j].date()))
    b = s.pos[j]
    if b < 0:
        out["status"] = "unfill_suspended"
    elif _one_price(s, b) and s.raw_open[b] >= s.limit_up[b] - EPS:
        out["status"] = "unfill_limit_up"
    else:
        out.update(price_raw=float(s.raw_open[b]), price_used=float(s.open[b]))
    return out


def _sell_at(s: Stock, b: int, mode: str, at: str):
    """回傳 'open'/'close' 表示可於該價點賣出；None 表示賣不掉。"""
    ld = s.limit_dn[b] + EPS
    if mode == "base":
        if _one_price(s, b) and s.raw_close[b] <= ld:
            enough = s.volume[b] >= VOL_EVIDENCE * s.vol_med[b]
            return at if enough else None
        return at
    if at == "close":
        return "close" if s.raw_close[b] > ld else None
    if s.raw_open[b] > ld:
        return "open"
    return "close" if s.raw_close[b] > ld else None


def try_exit(s: Stock, planned: int, mode: str = PRIMARY_MODE, at: str = "close") -> dict:
    if mode not in MODES:
        raise ValueError(mode)
    out = {"status": "no_future", "cal_idx": None, "date": None, "price_point": at, "price_raw": np.nan,
           "price_used": np.nan, "deferred_days": 0, "defer_reason": ""}
    if planned >= len(s.cal):
        return out
    reasons = []
    for j in range(planned, len(s.cal)):
        b = s.pos[j]
        if b < 0:
            reasons.append("suspended"); continue
        point = _sell_at(s, b, mode, at if j == planned else "open")
        if point is None:
            reasons.append("limit_down"); continue
        raw, used = (s.raw_open, s.open) if point == "open" else (s.raw_close, s.close)
        out.update(status="filled" if j == planned else "deferred", cal_idx=int(j), date=str(s.cal[j].date()),
                   price_point=point, price_raw=float(raw[b]), price_used=float(used[b]), deferred_days=int(j - planned),
                   defer_reason="+".join(sorted(set(reasons))))
        return out
    held = s.cal_of[s.cal_of >= 0]
    j = int(held.max()); b = s.pos[j]
    out.update(status="unexitable", cal_idx=j, date=str(s.cal[j].date()), price_point="close",
               price_raw=float(s.raw_close[b]), price_used=float(s.close[b]), deferred_days=int(len(s.cal) - planned),
               defer_reason="+".join(sorted(set(reasons))))
    return out


def sample_of(signal_date: str, exit_date: str) -> str:
    split = str(SPLIT.date())
    if signal_date > split:
        return "oos"
    return "purged" if exit_date and exit_date > split else "train"


@dataclass
class Market:
    stocks: dict
    taiex: pd.DataFrame
    shares: dict
    markets: dict
    sources: dict
    cal: pd.DatetimeIndex = field(init=False)

    def __post_init__(self):
        self.cal = self.taiex.index


def make_trade(m: Market, s: Stock, i: int, planned: int, mode: str = PRIMARY_MODE, at: str = "close", sell: bool = False) -> dict:
    r = dict.fromkeys(TRADE_COLS, np.nan)
    day = s.d.index[i]
    p = int(s.cal_of[i])
    r.update(universe=s.universe, mode=mode, symbol=s.symbol, t=int(i), signal_cal_idx=p, signal_date=str(day.date()),
             year=day.year, flag_jump=False, flag_missing_day=False, flag_adj_unavailable=False, defer_reason="")
    r["sample"] = sample_of(r["signal_date"], "")
    e = try_enter(s, i)
    if e["status"] != "filled":
        r["status"] = e["status"]; return r
    if planned >= len(m.cal):
        r["status"] = "no_future"; return r
    if planned <= e["cal_idx"]:
        raise ValueError("planned exit must be after entry day")
    x = try_exit(s, planned, mode, at)
    be, bx = s.pos[e["cal_idx"]], s.pos[x["cal_idx"]]
    ed, xd = m.cal[e["cal_idx"]], m.cal[x["cal_idx"]]
    if s.share_k is not None and s.share_k[be] > 0 and s.share_k[bx] > 0:
        mult = round(float(s.share_k[be] / s.share_k[bx]), 5)
    else:
        mult = 1.0
        for xdate, k in m.shares.get(s.symbol, []):
            if ed < xdate <= xd:
                mult *= k
    bad = bool(s.bad[be:bx + 1].any())
    price_ret = x["price_raw"] * mult / e["price_raw"] - 1
    ret = price_ret if bad else x["price_used"] / e["price_used"] - 1
    tx = m.taiex[x["price_point"]].iloc[x["cal_idx"]] / m.taiex["open"].iloc[e["cal_idx"]] - 1
    net = np.nan if sell else ret - COST
    r.update(status=x["status"], entry_cal_idx=e["cal_idx"], entry_date=e["date"], exit_cal_idx=x["cal_idx"],
             exit_date=x["date"], planned_exit_date=str(m.cal[planned].date()), price_point=x["price_point"],
             deferred_days=x["deferred_days"], defer_reason=x["defer_reason"], entry_raw=e["price_raw"],
             exit_raw=x["price_raw"], entry_used=e["price_used"], exit_used=x["price_used"], ret=ret, net=net,
             net_worst=np.nan if sell else (-1.0 if x["status"] == "unexitable" else net),
             net_worst_fill=np.nan if sell else (x["price_used"] * e["price_raw"] / (e["price_used"] * s.raw_high[be]) - 1 - COST),
             price_ret=price_ret, taiex_ret=tx, excess_taiex=price_ret - tx - (0 if sell else COST),
             flag_jump=bool(s.anom[be:bx + 1].any()),
             flag_missing_day=bool((s.pos[e["cal_idx"]:x["cal_idx"] + 1] < 0).any()), flag_adj_unavailable=bad,
             sample=sample_of(r["signal_date"], x["date"]))
    return r


def signals(s: Stock) -> dict:
    calpos = {ts: i for i, ts in enumerate(s.cal)}
    return R.signal_positions({"d": s.d}, calpos)


def trades_for(m: Market, s: Stock, sigs: dict, horizons=HORIZONS, modes=MODES) -> pd.DataFrame:
    rows = []
    for mode in modes:
        for code, lst in sigs.items():
            for H in horizons:
                last_end = -1
                for i in lst:
                    p = int(s.cal_of[i])
                    if p >= 0 and last_end >= p:
                        r = dict.fromkeys(TRADE_COLS, np.nan)
                        day = str(s.d.index[i].date())
                        r.update(universe=s.universe, mode=mode, symbol=s.symbol, t=int(i), signal_cal_idx=p,
                                 signal_date=day, year=int(day[:4]), sample=sample_of(day, ""), status="dedupe")
                    else:
                        r = make_trade(m, s, i, p + H if p >= 0 else len(m.cal), mode, "close", code in SELL)
                        if r["status"] in ENTERED:
                            last_end = len(m.cal) if r["status"] == "unexitable" else r["exit_cal_idx"]
                    r.update(signal=code, H=H)
                    rows.append(r)
    return pd.DataFrame(rows, columns=TRADE_COLS)


# ---------- 同股票池基準 ----------
def _pool_matrices(m: Market, universe: str) -> dict:
    syms = sorted(k for k, s in m.stocks.items() if s.universe == universe)
    T, N = len(m.cal), len(syms)
    o, c, ox = (np.full((T, N), np.nan) for _ in range(3))
    elig = np.zeros((T, N), bool)          # [訊號日曆序] 同儕通過事前過濾且次日可買
    flag = np.zeros((T, N), int)
    for k, sym in enumerate(syms):
        s = m.stocks[sym]
        ok = s.cal_of >= 0
        cal_i = s.cal_of[ok]
        good = ~s.bad[ok]
        o[cal_i, k] = np.where(good, s.open[ok], np.nan)
        c[cal_i, k] = np.where(good, s.close[ok], np.nan)
        flag[cal_i, k] = s.anom[ok]
        flag[s.pos < 0, k] = 1
        for i in np.flatnonzero(ok):
            p = s.cal_of[i]
            elig[p, k] = try_enter(s, i)["status"] == "filled"
    cf = pd.DataFrame(c).ffill().to_numpy()
    ox = np.where(np.isnan(o), cf, o)
    return {"syms": {x: k for k, x in enumerate(syms)}, "o": o, "close": cf, "open": ox, "elig": elig,
            "cum": np.vstack([np.zeros((1, N), int), flag.cumsum(axis=0)])}


def add_pool_benchmark(m: Market, t: pd.DataFrame, min_peers: int = MIN_PEERS) -> pd.DataFrame:
    t = t.copy()
    cols = {k: np.full(len(t), np.nan) for k in ("pool_ret", "pool_n", "pool_ret_noflag")}
    ent = t.status.isin(ENTERED).to_numpy()
    mats, cache = {}, {}
    u_, sym_ = t.universe.to_numpy(), t.symbol.to_numpy()
    p_, e_, x_ = (pd.to_numeric(t[k], errors="coerce").to_numpy() for k in ("signal_cal_idx", "entry_cal_idx", "exit_cal_idx"))
    pt_ = t.price_point.to_numpy()
    for n in np.flatnonzero(ent):
        u = u_[n]
        if u not in mats:
            mats[u] = _pool_matrices(m, u)
        M = mats[u]
        key = (u, int(p_[n]), int(e_[n]), int(x_[n]), pt_[n])
        if key not in cache:
            p, e, x, pt = key[1:]
            v = M[pt][x] / M["o"][e] - 1
            v = np.where(M["elig"][p], v, np.nan)
            clean = np.where((M["cum"][x + 1] - M["cum"][e]) == 0, v, np.nan)
            cache[key] = (v, np.nansum(v), np.isfinite(v).sum(), clean, np.nansum(clean), np.isfinite(clean).sum())
        v, sv, nv, w, sw, nw = cache[key]
        k = M["syms"].get(sym_[n])
        for name, arr, tot, cnt in (("pool_ret", v, sv, nv), ("pool_ret_noflag", w, sw, nw)):
            if k is not None and np.isfinite(arr[k]):
                tot, cnt = tot - arr[k], cnt - 1
            if name == "pool_ret":
                cols["pool_n"][n] = cnt
            if cnt >= min_peers:
                cols[name][n] = tot / cnt
    for k, v in cols.items():
        t[k] = v
    ret = pd.to_numeric(t.ret, errors="coerce")
    t["excess_pool"] = ret - t.pool_ret
    t["excess_pool_noflag"] = ret - t.pool_ret_noflag
    return t


# ---------- 統計 ----------
def boot(values, groups, n_boot: int = N_BOOT, seed: int = SEED):
    """群聚 bootstrap：(lo, hi, 雙尾 p)。群數 < 2 → None。"""
    x = pd.DataFrame({"v": np.asarray(values, float), "g": np.asarray(groups)}).dropna()
    g = x.groupby("g")["v"].agg(["sum", "count"])
    k = len(g)
    if k < 2:
        return (None, None, None)
    idx = np.random.default_rng(seed).integers(0, k, size=(n_boot, k))
    mm = g["sum"].to_numpy()[idx].sum(axis=1) / g["count"].to_numpy()[idx].sum(axis=1)
    lo, hi = np.percentile(mm, [2.5, 97.5])
    p = min(1.0, 2 * (min((mm <= 0).sum(), (mm >= 0).sum()) + 1) / (n_boot + 1))
    return (float(lo), float(hi), float(p))


def _adjust(p, step_up: bool):
    p = np.asarray(p, float)
    out = np.full(len(p), np.nan)
    idx = np.flatnonzero(np.isfinite(p))
    n = len(idx)
    if not n:
        return out
    o = idx[np.argsort(p[idx], kind="stable")]
    if step_up:
        a = np.minimum.accumulate((p[o] * n / np.arange(1, n + 1))[::-1])[::-1]
    else:
        a = np.maximum.accumulate(p[o] * (n - np.arange(n)))
    out[o] = np.minimum(a, 1)
    return out


def holm(p):
    return _adjust(p, False)


def bh(p):
    return _adjust(p, True)


def _mean(x):
    x = pd.to_numeric(x, errors="coerce").dropna()
    return float(x.mean()) if len(x) else np.nan


def stat_row(t: pd.DataFrame, signal: str, H) -> dict:
    f = t[t.status.isin(ENTERED)]
    st = t.status.astype(str)
    sell = signal in SELL
    r = {"view": "price_change" if sell else "long_net", "n": len(f), "n_dates": f.signal_date.nunique(),
         "n_symbols": f.symbol.nunique(), "n_deferred": int((f.status == "deferred").sum()),
         "n_deferred_limit_down": int(f.defer_reason.astype(str).str.contains("limit_down").sum()),
         "n_deferred_suspended": int(f.defer_reason.astype(str).str.contains("suspended").sum()),
         "n_unexitable": int((f.status == "unexitable").sum()),
         "n_flagged": int((f.flag_jump.astype(bool) | f.flag_missing_day.astype(bool) | f.flag_adj_unavailable.astype(bool)).sum()),
         "n_unfillable": int(st.str.startswith("unfill").sum()), "n_exante": int(st.str.startswith("exante").sum()),
         "n_dedupe": int((st == "dedupe").sum()), "n_no_future": int((st == "no_future").sum())}
    if f.empty:
        return r
    main = pd.to_numeric(f.ret if sell else f.net, errors="coerce")
    noflag = ~(f.flag_jump.astype(bool) | f.flag_missing_day.astype(bool) | f.flag_adj_unavailable.astype(bool))
    block = max(int(H), 1) if str(H).isdigit() else 10
    blocks = pd.to_numeric(f.signal_cal_idx) // block
    r.update(win_rate=float((main > 0).mean()), mean_net=float(main.mean()), median_net=float(main.median()),
             mean_net_noflag=_mean(main[noflag]), mean_net_unexit_worst=np.nan if sell else _mean(f.net_worst),
             mean_net_worst_fill=np.nan if sell else _mean(f.net_worst_fill),
             excess_taiex_mean=_mean(f.excess_taiex), excess_taiex_median=float(pd.to_numeric(f.excess_taiex).median()),
             n_pool=int(pd.to_numeric(f.excess_pool, errors="coerce").notna().sum()),
             excess_pool_mean=_mean(f.excess_pool),
             excess_pool_median=float(pd.to_numeric(f.excess_pool, errors="coerce").median()),
             excess_pool_noflag_mean=_mean(f.excess_pool_noflag[noflag]))
    for name, col, grp in (("net_block", main, blocks), ("pool_block", f.excess_pool, blocks),
                           ("pool_symbol", f.excess_pool, f.symbol), ("taiex_block", f.excess_taiex, blocks)):
        lo, hi, p = boot(pd.to_numeric(col, errors="coerce"), grp)
        if len(f) < MIN_N_P:          # 樣本太少：不給 p 值、不納入多重比較
            p = None
        r.update({f"{name}_ci_lo": lo, f"{name}_ci_hi": hi, f"{name}_p": p})
    return r


def summarize(t: pd.DataFrame) -> pd.DataFrame:
    if "excess_pool" not in t.columns:
        t = t.assign(pool_ret=np.nan, excess_pool=np.nan, excess_pool_noflag=np.nan)
    rows = []
    for (u, mode, sig, H), g in t.groupby(["universe", "mode", "signal", "H"], sort=False):
        n_purged = int(((g["sample"] == "purged") & g.status.isin(ENTERED)).sum())
        for smp in ("all", "train", "oos"):
            y = g if smp == "all" else g[g["sample"] == smp]
            rows.append({"universe": u, "mode": mode, "signal": sig, "horizon": H, "sample": smp,
                         "n_purged": n_purged, **stat_row(y, sig, H)})
    out = pd.DataFrame(rows)
    if "pool_block_p" in out.columns:
        for name, fn in (("pool_block_p_holm", holm), ("pool_block_p_bh", bh)):
            out[name] = np.nan
            for _, idx in out.groupby(["universe", "mode", "sample"]).groups.items():
                out.loc[idx, name] = fn(pd.to_numeric(out.loc[idx, "pool_block_p"], errors="coerce"))
    return out


# ---------- 載入 ----------
def _ref_tables(data: str, r49, mirror: bool = False):
    """後讀者覆蓋前者：r48 corporate_actions < r49 actions/*.csv。
    鏡像資料(actions_extra、status=mirror_only)僅研究模式 mirror=True 使用，不進主口徑。"""
    paths = [os.path.join(data, "actions", "corporate_actions.csv")]
    if mirror:
        paths.insert(0, os.path.join(data, "universe", "actions_extra.csv"))
    if r49:
        paths += [os.path.join(r49, "actions", n) for n in ("corporate_actions.csv", "events.csv")]
    refs, limits, used = {}, {}, []
    for path in paths:
        if not os.path.isfile(path):
            continue
        a = pd.read_csv(path, dtype={"symbol": str})
        a.columns = [c.lstrip("\ufeff").lower() for c in a.columns]
        date = next((c for c in ("ex_date", "date", "resume_date") if c in a.columns), None)
        if "symbol" not in a.columns or date is None:
            continue
        used.append(path)
        if not mirror and "status" in a.columns:
            a = a[a.status.astype(str).str.strip().str.lower() != "mirror_only"].copy()
        a["day_"] = pd.to_datetime(a[date], errors="coerce")
        a = a.dropna(subset=["day_"])
        for col in ("ref_price", "limit_up", "limit_down"):
            a[col] = pd.to_numeric(a[col], errors="coerce") if col in a.columns else np.nan
        for x in a.itertuples():
            if x.ref_price > 0:
                refs.setdefault(x.symbol, {})[x.day_] = float(x.ref_price)
            if x.limit_up > 0 and x.limit_down > 0:
                limits.setdefault(x.symbol, {})[x.day_] = (float(x.limit_up), float(x.limit_down))
    return refs, limits, used


def trusted_symbols(r49):
    """r49/actions/coverage.csv：level(或 coverage)=full，另加沿用 R48 事件還原的代號；無此檔回 None。"""
    path = os.path.join(r49, "actions", "coverage.csv") if r49 else ""
    if not os.path.isfile(path):
        return None
    c = pd.read_csv(path, dtype={"symbol": str})
    c.columns = [x.lstrip("\ufeff").lower() for x in c.columns]
    col = next((x for x in ("coverage", "level") if x in c.columns), None)
    if "symbol" not in c.columns or col is None:
        return None
    ok = c[col].astype(str).str.strip().str.lower() == "full"
    if "reason" in c.columns:
        ok |= c.reason.astype(str).str.startswith("沿用 R48")
    return set(c.symbol[ok])


def default_trusted(r49, adj_dir: str):
    """官方白名單只限主口徑；研究模式載入研究目錄內全部還原檔。"""
    return trusted_symbols(r49) if adj_dir == "adjusted" else None


def load_shares(data: str, r49):
    """合併 r48 與 r49 的 corporate_actions.csv（同代號/日期/類型以 r49 為準）。回傳 (shares, 使用的路徑)。"""
    paths = [os.path.join(data, "actions", "corporate_actions.csv")]
    if r49:
        paths.append(os.path.join(r49, "actions", "corporate_actions.csv"))
    paths = [p for p in paths if os.path.isfile(p)]
    if not paths:
        return {}, []
    a = pd.concat([pd.read_csv(p, dtype={"symbol": str}) for p in paths], ignore_index=True)
    a["ex_date"] = pd.to_datetime(a["ex_date"], errors="coerce")
    a = a.dropna(subset=["ex_date"]).drop_duplicates(["symbol", "ex_date", "type"], keep="last")
    return R.share_events(a), paths


def load(data: str = "/home/claude/r48_data", r49: str | None = "/home/claude/r49_data", trusted=None,
         adj_dir: str = "adjusted") -> Market:
    """adj_dir="adjusted"（主口徑）或 "adjusted_research"（第三方鏡像、非官方確認；universe 另標 all_research_mirror）。"""
    std = os.path.join(data, "input", "r47_official", "std")
    files = {os.path.splitext(os.path.basename(f))[0]: f for f in glob.glob(os.path.join(data, "raw", "*.csv"))}
    sources = {}
    tx_path = files.pop("TAIEX", os.path.join(std, "TAIEX.csv"))
    taiex = R._read(tx_path)[["open", "close"]].apply(pd.to_numeric, errors="coerce").dropna().sort_index()
    sources["TAIEX"] = tx_path
    for sym in ("2330", "0050"):
        if sym not in files and os.path.isfile(os.path.join(std, sym + ".csv")):
            files[sym] = os.path.join(std, sym + ".csv")
    refs, limits, used = _ref_tables(data, r49, mirror=adj_dir != "adjusted")
    trusted = default_trusted(r49, adj_dir) if trusted is None else set(trusted)
    stocks, markets = {}, {}
    for sym, path in sorted(files.items()):
        restored, df = False, None
        roots = [(r49, adj_dir)] if r49 else []
        if adj_dir == "adjusted":
            roots.append((data, "adjusted"))
        for root in roots if trusted is None or sym in trusted else []:
            adj = os.path.join(root[0], root[1], sym + ".csv")
            if os.path.isfile(adj):
                a = R._read(adj)
                if "adj_status" in a.columns and (a["adj_status"] == "ok").any():
                    path, df, restored = adj, a, True
                    break
        if df is None:
            df = R._read(path)
        sources[sym] = path
        mk = str(df["market"].dropna().iloc[-1]) if "market" in df.columns and df["market"].notna().any() \
            else ("TWSE" if sym in ("2330", "0050") else "unknown")
        markets[sym] = mk
        stocks[sym] = build_stock(sym, df, restored, taiex.index, refs.get(sym), limits.get(sym), mk)
        if restored and adj_dir != "adjusted":
            stocks[sym].universe = "all_research_mirror"
    shares, share_paths = load_shares(data, r49)
    for k, path in enumerate(dict.fromkeys(used + share_paths)):
        sources[f"actions_{k}"] = path
    return Market(stocks, taiex, shares, markets, sources)


def run_trades(m: Market) -> pd.DataFrame:
    parts = [trades_for(m, s, signals(s)) for s in m.stocks.values()]
    return add_pool_benchmark(m, pd.concat(parts, ignore_index=True))


def _group_views(t: pd.DataFrame) -> pd.DataFrame:
    extra = [t[t.symbol == x].assign(universe=x) for x in ("2330", "0050")]
    return pd.concat([t] + extra, ignore_index=True)


# ---------- R48 vs R49 成交規則對照（相同資料：只用 R48 資料） ----------
def exec_compare(data: str, out: str) -> dict:
    m = load(data, None)
    stocks, taiex, shares, _, _ = R.load(data)
    calpos = {ts: i for i, ts in enumerate(taiex.index)}
    parts, flat_exit = [], []
    for s in stocks:
        t = R.trades_for(s, R.signal_positions(s, calpos), taiex, shares)
        t["universe"] = "all" if s["restored"] else "all_unadjusted"
        d = s["d"]
        one = (d.raw_open == d.raw_high) & (d.raw_high == d.raw_low) & (d.raw_low == d.raw_close)
        keys = set(d.index[one].strftime("%Y-%m-%d"))
        t["r48_one_price_exit"] = (t.status == "filled") & t.exit_date.astype(str).isin(keys)
        parts.append(t)
    old = pd.concat(parts, ignore_index=True)
    old["r48_cross_split"] = (old.status == "filled") & (old["sample"] == "train") & (old.exit_date.astype(str) > str(SPLIT.date()))
    old["r48_future_excluded"] = old.status.isin(["data_anomaly", "data_missing_day", "data_adj_unavailable"])

    rows = []
    for x in old[old.status != "dedupe"].itertuples():
        s = m.stocks[x.symbol]
        base = {"universe": x.universe, "symbol": x.symbol, "signal": x.signal, "H": x.H, "signal_date": x.signal_date,
                "r48_status": x.status, "r48_sample": x.sample, "r48_exit_date": x.exit_date,
                "r48_ret": x.ret, "r48_net": x.net, "r48_one_price_exit": x.r48_one_price_exit,
                "r48_cross_split": x.r48_cross_split, "r48_future_excluded": x.r48_future_excluded}
        i = int(x.t)
        p = int(s.cal_of[i])
        for mode in MODES:
            r = make_trade(m, s, i, p + x.H if p >= 0 else len(m.cal), mode, "close", x.signal in SELL)
            base.update({f"r49_{mode}_{k}": r[k] for k in ("status", "sample", "exit_date", "ret", "net",
                                                          "deferred_days", "defer_reason")})
        if x.r48_one_price_exit:
            b = s.pos[calpos[pd.Timestamp(x.exit_date)]]
            base["one_price_type"] = ("limit_down" if s.raw_close[b] <= s.limit_dn[b] + EPS else
                                      "limit_up" if s.raw_close[b] >= s.limit_up[b] - EPS else "not_at_limit")
        rows.append(base)
    c = pd.DataFrame(rows)
    changed = c.r48_one_price_exit | c.r48_cross_split | c.r48_future_excluded
    for mode in MODES:
        a, b = c.r48_status, c[f"r49_{mode}_status"]
        same = ((a == "filled") & (b == "filled")) | ((a == "no_future") & (b == "no_future")) \
            | ((a == "unfill_suspended") & (b == "unfill_suspended"))
        changed |= ~same
    c[changed].to_csv(os.path.join(out, "exec_compare.csv"), index=False)

    new = run_trades(m)
    summ = []
    for (u, sig, H), g in old.groupby(["universe", "signal", "H"]):
        for smp in ("all", "train", "oos"):
            a = g[(g.status == "filled") & ((g["sample"] == smp) | (smp == "all"))]
            for mode in MODES:
                b = new[(new.universe == u) & (new.signal == sig) & (new.H == H) & (new["mode"] == mode)
                        & new.status.isin(ENTERED) & ((new["sample"] == smp) | (smp == "all"))]
                col = "ret" if sig in SELL else "net"
                av, bv = pd.to_numeric(a[col], errors="coerce"), pd.to_numeric(b[col], errors="coerce")
                summ.append({"universe": u, "signal": sig, "horizon": H, "sample": smp, "mode": mode,
                             "r48_n": len(a), "r49_n": len(b), "r48_mean": _mean(av), "r49_mean": _mean(bv),
                             "diff_mean": _mean(bv) - _mean(av),
                             "r48_win": float((av > 0).mean()) if len(a) else np.nan,
                             "r49_win": float((bv > 0).mean()) if len(b) else np.nan})
    pd.DataFrame(summ).to_csv(os.path.join(out, "exec_compare_summary.csv"), index=False)

    facts = {"r48_filled": int((old.status == "filled").sum()), "r48_one_price_exit": int(c.r48_one_price_exit.sum()),
             "r48_cross_split": int(c.r48_cross_split.sum()), "r48_future_excluded": int(c.r48_future_excluded.sum())}
    o = c[c.r48_one_price_exit]
    facts["one_price_type"] = o.one_price_type.value_counts().to_dict() if len(o) else {}
    for mode in MODES:
        st, rt = o[f"r49_{mode}_status"], pd.to_numeric(o[f"r49_{mode}_ret"], errors="coerce")
        facts[f"one_price_{mode}"] = {"status": st.value_counts().to_dict(),
                                      "mean_ret_r48": _mean(o.r48_ret), "mean_ret_r49": _mean(rt),
                                      "n_ret_changed": int((abs(rt - pd.to_numeric(o.r48_ret)) > 1e-9).sum())}
        facts[f"future_excluded_{mode}"] = c[c.r48_future_excluded][f"r49_{mode}_status"].value_counts().to_dict()
        fx = c[c.r48_future_excluded & c[f"r49_{mode}_status"].isin(ENTERED) & ~c.signal.isin(SELL)]
        facts[f"future_excluded_{mode}_buy"] = {"n": len(fx), "mean_net": _mean(fx[f"r49_{mode}_net"])}
    cr = c[c.r48_cross_split]
    facts["cross_split_r49_conservative_sample"] = cr.r49_conservative_sample.value_counts(dropna=False).to_dict()
    facts["cross_split_buy"] = {"n": int((~cr.signal.isin(SELL)).sum()), "mean_net_r48": _mean(cr[~cr.signal.isin(SELL)].r48_net)}
    return facts


def _clean(x):
    if isinstance(x, dict):
        return {str(k): _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, np.integer):
        return int(x)
    if isinstance(x, float) and not math.isfinite(x):
        return None
    return x


def run(data: str, r49: str, out: str, adj_dir: str = "adjusted") -> dict:
    os.makedirs(out, exist_ok=True)
    m = load(data, r49, adj_dir=adj_dir)
    tr = run_trades(m)
    tr.to_csv(os.path.join(out, "trades.csv"), index=False)
    summ = summarize(_group_views(tr))
    summ.to_csv(os.path.join(out, "summary.csv"), index=False)
    ent = tr[tr.status.isin(ENTERED)]
    ref = pd.Series([x for s in m.stocks.values() for x in s.ref_source]).value_counts()
    meta = {"data_end": str(m.cal[-1].date()), "symbols_total": len(m.stocks),
            "symbols_restored": sorted(k for k, s in m.stocks.items() if s.restored),
            "n_restored": sum(s.restored for s in m.stocks.values()), "primary_mode": PRIMARY_MODE,
            "cost": COST, "split_date": str(SPLIT.date()), "bootstrap": {"seed": SEED, "n": N_BOOT},
            "min_peers": MIN_PEERS, "ref_price_source_bars": ref.to_dict(),
            "status_counts": {mode: tr[tr["mode"] == mode].status.value_counts().to_dict() for mode in MODES},
            "quality_counts": {mode: {"entered": len(g), "deferred": int((g.status == "deferred").sum()),
                                      "defer_reason": g.defer_reason[g.defer_reason != ""].value_counts().to_dict(),
                                      "unexitable": int((g.status == "unexitable").sum()),
                                      "flag_jump": int(g.flag_jump.astype(bool).sum()),
                                      "flag_missing_day": int(g.flag_missing_day.astype(bool).sum()),
                                      "flag_adj_unavailable": int(g.flag_adj_unavailable.astype(bool).sum()),
                                      "purged": int((g["sample"] == "purged").sum())}
                               for mode, g in ((x, ent[ent["mode"] == x]) for x in MODES)},
            "adj_dir": adj_dir,
            "exec_compare": exec_compare(data, out) if adj_dir == "adjusted" else None,
            "inputs": {k: {"path": v, "sha256": hashlib.sha256(open(v, "rb").read()).hexdigest()} for k, v in m.sources.items()},
            "rules": __doc__}
    rows = json.loads(summ.to_json(orient="records"))
    with open(os.path.join(out, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(_clean({"meta": meta, "rows": rows}), f, ensure_ascii=False, indent=1, allow_nan=False, default=int)
    return meta


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="/home/claude/r48_data")
    ap.add_argument("--r49", default="/home/claude/r49_data")
    ap.add_argument("--out")
    ap.add_argument("--adj", default="adjusted", choices=["adjusted", "adjusted_research"])
    a = ap.parse_args()
    warnings.filterwarnings("ignore", message="Mean of empty slice")
    default_out = os.path.join(a.r49, "results") if a.adj == "adjusted" else os.path.join(a.r49, "results", "research")
    meta = run(a.data, a.r49, a.out or default_out, a.adj)
    print(json.dumps({k: meta[k] for k in ("symbols_total", "n_restored", "ref_price_source_bars", "status_counts",
                                           "quality_counts", "exec_compare")}, ensure_ascii=False, indent=1, default=int))
