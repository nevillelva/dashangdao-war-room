# -*- coding: utf-8 -*-
"""【R48】葛蘭碧八法則真實歷史回測（只讀本機檔案，不連網、不連資料庫、不下單）。

重跑（一個指令，含日後新增的 raw/*.csv）：  python3 r48_backtest.py --data /home/claude/r48_data

參數鎖定（跑資料前寫死，不得事後調參）
  訊號：granville.GRANVILLE_CFG（R46 既定值，含 B4 乖離 ≤−15%、MA60、斜率 5 日/0.05%）
  成本來回 0.585%；T 收盤訊號、T+1 開盤進、T+H 收盤出（H=5/10/20）；樣本外＝訊號日 > 2024-03-31
  去重：同股同訊號同 H，持有期內再出現略過；一價鎖死（原始價 開=高=低=收）不可成交
  疑似異常（沿用 R46 r45 規則）：訊號前一日～出場日任一根 |收/開相對前收|>11.5% 或 振幅>25% → 排除
組合定義（跑資料前寫死）
  B4_then_S3／B4_then_B1：第二個訊號日距之前某次 B4 為 1～60 個交易日（COMBO_WINDOW），事件日＝第二個訊號日。
  理由：60＝策略本身的季線週期；B4 要求乖離 ≤−15%，股價回到季線、季線由下彎轉上揚需要以季為單位的時間。
  B1、S3 一律用原定義（B1 需季線上揚且先前連續 ≥5 日在季線下）。
與 R46 的差異（資料品質規則，非策略參數）
  缺日判定改用 TAIEX 交易日曆：窗口（訊號前一日～出場日）缺任何一個大盤交易日即跳過
  （R46 用相鄰 K 線相距 >10 日曆日，會誤殺春節長假、又漏掉短期停牌）。
  還原樣本另要求指標回看窗（76 根）～出場日之間沒有 adj_status=unavailable。
口徑
  多方 ret/net：還原價（含除權息調整，屬可交易報酬）；無還原檔者用原始價（另列 all_unadjusted，不混合）。
  超額：價格對價格＝（僅做分割/股票股利股數調整的原始價報酬）−（TAIEX 價格指數同進出場報酬）；多方再扣成本。
  賣訊號 S1～S4、B4_then_S3：只報告「訊號後價格變化」，不扣成本、不視為可放空。
  勝率＝淨報酬>0；CI＝以訊號日為群聚單位的 bootstrap（固定種子），同日多股視為一群；
  相鄰訊號日的持有期重疊未處理，CI 可能偏窄。
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os

import numpy as np
import pandas as pd

import granville as G
import granville_bt as B

PARAMS_VERSION = "R46-locked/R48-combo1"
COST, SPLIT, HORIZONS = B.COST, B.SPLIT, B.HORIZONS
COMBO_WINDOW = 60
SEED, N_BOOT = 20261222, 2000
SIGNALS = list(G.CODES) + ["B4_then_S3", "B4_then_B1"]
SELL = {"S1", "S2", "S3", "S4", "B4_then_S3"}
LOOKBACK = G.min_bars() - 1
TRADE_COLS = ["universe", "symbol", "signal", "H", "t", "signal_date", "sample", "year", "regime", "status",
              "entry_date", "exit_date", "entry_raw", "exit_raw", "entry_used", "exit_used",
              "ret", "net", "net_worst_fill", "price_ret", "taiex_ret", "excess"]
OHLC = ["open", "high", "low", "close"]


def prepare_stock(sym: str, df: pd.DataFrame, restored: bool) -> dict:
    """df：index=日期，含 OHLC(原始)、volume；restored 時另含 adj_*、adj_status。回傳訊號用框架（open..=使用價、raw_*）。"""
    d = df.copy()
    d = d[~d.index.duplicated(keep="last")].sort_index()
    for k in OHLC + ["volume"] + (["adj_" + x for x in OHLC] if restored else []):
        d[k] = pd.to_numeric(d[k], errors="coerce")
    impossible = (d.high < d[["open", "close"]].max(axis=1) - 1e-9) | (d.low > d[["open", "close"]].min(axis=1) + 1e-9)
    d = d[~impossible]
    for k in OHLC:
        d["raw_" + k] = d[k]
    d["bad_adj"] = False
    if restored:
        ok = (d["adj_status"] == "ok") & d[["adj_" + x for x in OHLC]].notna().all(axis=1)
        d["bad_adj"] = ~ok
        for k in OHLC:
            d[k] = d["adj_" + k].where(ok, d["raw_" + k])
    c = G.clean_ohlc(d)
    return {"symbol": sym, "d": c, "restored": restored, "anom": B.anomaly_mask(c), "impossible": int(impossible.sum())}


def combo_dates(first, second, window: int = COMBO_WINDOW):
    return [t for t in second if any(1 <= t - a <= window for a in first)]


def signal_positions(s: dict, calpos: dict) -> dict:
    d = s["d"]
    out = {k: [] for k in SIGNALS}
    pos = {ts: i for i, ts in enumerate(d.index)}
    for x in G.detect_signals(d):
        out[x["code"]].append(pos[pd.Timestamp(x["date"])])
    cal_of = [calpos.get(ts) for ts in d.index]
    b4 = [cal_of[i] for i in out["B4"] if cal_of[i] is not None]
    for name, code in (("B4_then_S3", "S3"), ("B4_then_B1", "B1")):
        second = {cal_of[i]: i for i in out[code] if cal_of[i] is not None}
        out[name] = [second[c] for c in combo_dates(b4, sorted(second))]
    return out


def trades_for(s: dict, sigs: dict, taiex: pd.DataFrame, shares: dict) -> pd.DataFrame:
    d, sym = s["d"], s["symbol"]
    cal = taiex.index
    calpos = {ts: i for i, ts in enumerate(cal)}
    pos = {ts: i for i, ts in enumerate(d.index)}
    ma = taiex["close"].rolling(60).mean()
    ev = shares.get(sym, [])
    bad = d["bad_adj"].to_numpy(bool)
    rows = []
    for code, lst in sigs.items():
        for H in HORIZONS:
            last_end = -1
            for t in lst:
                day = d.index[t]
                reg = "unknown" if day not in calpos or pd.isna(ma[day]) else ("bull" if taiex.close[day] > ma[day] else "bear")
                r = dict.fromkeys(TRADE_COLS, np.nan)
                r.update(symbol=sym, signal=code, H=H, t=t, signal_date=str(day.date()), year=day.year,
                         sample="oos" if day > SPLIT else "train", regime=reg)
                rows.append(r)
                p = calpos.get(day)
                if p is None:
                    r["status"] = "data_not_in_calendar"; continue
                if p + H >= len(cal):
                    r["status"] = "no_future"; continue
                if last_end >= p:
                    r["status"] = "dedupe"; continue
                ed, xd = cal[p + 1], cal[p + H]
                r.update(entry_date=str(ed.date()), exit_date=str(xd.date()))
                if bad[max(0, t - LOOKBACK):t + 1].any() or any(x in pos and bad[pos[x]] for x in cal[p + 1:p + H + 1]):
                    r["status"] = "data_adj_unavailable"; continue
                if ed not in pos:
                    r["status"] = "unfill_suspended"; continue
                if any(x not in pos for x in cal[max(0, p - 1):p + H + 1]):
                    r["status"] = "data_missing_day"; continue
                # 未還原股票：回看期內的大跳動（除權息/減資/分割）會污染均線，一併排除
                if s["anom"][max(0, t - (1 if s["restored"] else LOOKBACK)):t + H + 1].any():
                    r["status"] = "data_anomaly"; continue
                e, x = d.iloc[pos[ed]], d.iloc[pos[xd]]
                if e.raw_open == e.raw_high == e.raw_low == e.raw_close:
                    r["status"] = "unfill_one_price"; continue
                mult = 1.0
                for xdate, m in ev:
                    if ed < xdate <= xd:
                        mult *= m
                ret = x.close / e.open - 1
                price_ret = x.raw_close * mult / e.raw_open - 1
                tx = taiex.close[xd] / taiex.open[ed] - 1
                sell = code in SELL
                r.update(status="filled", entry_raw=e.raw_open, exit_raw=x.raw_close, entry_used=e.open,
                         exit_used=x.close, ret=ret, price_ret=price_ret, taiex_ret=tx,
                         net=np.nan if sell else ret - COST,
                         net_worst_fill=np.nan if sell else x.close / e.high - 1 - COST,
                         excess=price_ret - tx - (0 if sell else COST))
                last_end = p + H
    return pd.DataFrame(rows, columns=TRADE_COLS)


def cluster_ci(values, groups, n_boot: int = N_BOOT, seed: int = SEED):
    g = pd.DataFrame({"v": np.asarray(values, float), "g": np.asarray(groups)}).groupby("g")["v"].agg(["sum", "count"])
    k = len(g)
    if k < 2:
        return (None, None)
    idx = np.random.default_rng(seed).integers(0, k, size=(n_boot, k))
    m = g["sum"].to_numpy()[idx].sum(axis=1) / g["count"].to_numpy()[idx].sum(axis=1)
    lo, hi = np.percentile(m, [2.5, 97.5])
    return (float(lo), float(hi))


def stat_row(t: pd.DataFrame, signal: str) -> dict:
    f = t[t.status == "filled"]
    unf = int(t.status.astype(str).str.startswith("unfill").sum())
    sell = signal in SELL
    out = {"view": "price_change" if sell else "long_net", "n": int(len(f)), "n_dates": int(f.signal_date.nunique()),
           "n_symbols": int(f.symbol.nunique()), "win_rate": None, "mean_net": None, "median_net": None,
           "bench_excess_mean": None, "bench_excess_median": None, "ci95_lo": None, "ci95_hi": None,
           "excess_ci95_lo": None, "excess_ci95_hi": None, "fwd_mean": None, "fwd_median": None, "down_rate": None,
           "mean_net_worst_fill": None, "fill_rate": len(f) / (len(f) + unf) if len(f) + unf else None,
           "n_unfillable": unf, "n_data_excluded": int(t.status.astype(str).str.startswith("data_").sum()),
           "n_dedupe": int((t.status == "dedupe").sum()), "n_no_future": int((t.status == "no_future").sum())}
    if f.empty:
        return out
    main = f.ret.astype(float) if sell else f.net.astype(float)
    ex = f.excess.astype(float)
    out["ci95_lo"], out["ci95_hi"] = cluster_ci(main, f.signal_date)
    out["excess_ci95_lo"], out["excess_ci95_hi"] = cluster_ci(ex, f.signal_date)
    out.update(bench_excess_mean=float(ex.mean()), bench_excess_median=float(ex.median()),
               fwd_mean=float(f.ret.astype(float).mean()), fwd_median=float(f.ret.astype(float).median()),
               down_rate=float((f.ret.astype(float) < 0).mean()))
    if not sell:
        out.update(win_rate=float((main > 0).mean()), mean_net=float(main.mean()), median_net=float(main.median()),
                   mean_net_worst_fill=float(f.net_worst_fill.astype(float).mean()))
    return out


def share_events(actions: pd.DataFrame) -> dict:
    """分割／股票股利 → {symbol: [(ex_date, 股數倍數)]}。split 的 ratio＝倍數；stock_div 的 ratio＝每股配股率（倍數 1+ratio）。"""
    out: dict = {}
    for _, a in actions.iterrows():
        if a["type"] not in ("split", "stock_div"):
            continue
        r = pd.to_numeric(a["ratio"], errors="coerce")
        if not (pd.notna(r) and r > 0):
            continue
        out.setdefault(str(a["symbol"]), []).append((pd.Timestamp(a["ex_date"]), float(r if a["type"] == "split" else 1 + r)))
    return out


def _read(path: str) -> pd.DataFrame:
    d = pd.read_csv(path, dtype={"symbol": str})
    d.columns = [c.lstrip("\ufeff").lower() for c in d.columns]
    d.index = pd.to_datetime(d["date"])
    return d


def load(data: str):
    std = os.path.join(data, "input", "r47_official", "std")
    files = {os.path.splitext(os.path.basename(f))[0]: f for f in glob.glob(os.path.join(data, "raw", "*.csv"))}
    sources = {}
    tx_path = files.pop("TAIEX", os.path.join(std, "TAIEX.csv"))
    taiex = _read(tx_path)[["open", "close"]].apply(pd.to_numeric, errors="coerce").dropna().sort_index()
    sources["TAIEX"] = tx_path
    for sym in ("2330", "0050"):
        if sym not in files and os.path.isfile(os.path.join(std, sym + ".csv")):
            files[sym] = os.path.join(std, sym + ".csv")
    stocks, markets = [], {}
    for sym, path in sorted(files.items()):
        adj = os.path.join(data, "adjusted", sym + ".csv")
        restored = False
        if os.path.isfile(adj):
            a = _read(adj)
            if (a.get("adj_status") == "ok").any():
                path, df, restored = adj, a, True
        if not restored:
            df = _read(path)
        sources[sym] = path
        if "market" in df.columns and df["market"].notna().any():
            markets[sym] = str(df["market"].dropna().iloc[-1])
        else:
            markets[sym] = "TWSE" if sym in ("2330", "0050") else "unknown"
        stocks.append(prepare_stock(sym, df, restored))
    ap = os.path.join(data, "actions", "corporate_actions.csv")
    shares = share_events(pd.read_csv(ap, dtype={"symbol": str})) if os.path.isfile(ap) else {}
    return stocks, taiex, shares, markets, sources


def run(data: str, out: str) -> dict:
    os.makedirs(out, exist_ok=True)
    stocks, taiex, shares, markets, sources = load(data)
    calpos = {ts: i for i, ts in enumerate(taiex.index)}
    parts, raw_counts = [], {}
    for s in stocks:
        sigs = signal_positions(s, calpos)
        for k, v in sigs.items():
            raw_counts[k] = raw_counts.get(k, 0) + len(v)
        t = trades_for(s, sigs, taiex, shares)
        t["universe"] = "all" if s["restored"] else "all_unadjusted"
        parts.append(t)
    tr = pd.concat(parts, ignore_index=True)
    tr.to_csv(os.path.join(out, "trades.csv"), index=False)

    groups = {}
    for name in ("2330", "0050"):
        groups[name] = tr[tr.symbol == name]
    groups["all"] = tr[tr.universe == "all"]
    groups["all_unadjusted"] = tr[tr.universe == "all_unadjusted"]
    restored_syms = {s["symbol"] for s in stocks if s["restored"]}
    rows, breakdown = [], []
    for u, g in groups.items():
        for sig in SIGNALS:
            for H in HORIZONS:
                x = g[(g.signal == sig) & (g.H == H)]
                for smp in ("all", "train", "oos"):
                    y = x if smp == "all" else x[x["sample"] == smp]
                    rows.append({"universe": u, "signal": sig, "horizon": H, "sample": smp, **stat_row(y, sig)})
                for dim in ("year", "regime"):
                    for val, y in x.groupby(dim):
                        breakdown.append({"universe": u, "signal": sig, "horizon": H, "dim": dim, "value": str(val),
                                          **stat_row(y, sig)})
    meta = {"data_start": str(min(s["d"].index[0] for s in stocks).date()),
            "data_end": str(max(s["d"].index[-1] for s in stocks).date()),
            "symbols_listed": sum(m == "TWSE" for m in markets.values()),
            "symbols_otc": sum(m == "TPEx" for m in markets.values()),
            "symbols_total": len(stocks), "symbols_restored": sorted(restored_syms),
            "n_restored": len(restored_syms), "n_unadjusted": len(stocks) - len(restored_syms),
            "split_date": str(SPLIT.date()), "cost": COST, "params_version": PARAMS_VERSION,
            "params": G.GRANVILLE_CFG, "combo_window": COMBO_WINDOW, "bootstrap": {"seed": SEED, "n": N_BOOT},
            "params_sha256": hashlib.sha256(json.dumps([G.GRANVILLE_CFG, COMBO_WINDOW, COST, str(SPLIT)], sort_keys=True).encode()).hexdigest(),
            "impossible_rows_dropped": sum(s["impossible"] for s in stocks),
            "raw_signal_counts": raw_counts,
            "status_counts": {k: int(v) for k, v in tr.status.value_counts().items()},
            "inputs": {k: {"path": v, "sha256": hashlib.sha256(open(v, "rb").read()).hexdigest()} for k, v in sources.items()},
            "notes": __doc__}
    res = {"meta": meta, "rows": rows, "breakdown": breakdown}
    with open(os.path.join(out, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1, allow_nan=False)
    pd.DataFrame(rows).to_csv(os.path.join(out, "summary.csv"), index=False)
    pd.DataFrame(breakdown).to_csv(os.path.join(out, "breakdown.csv"), index=False)
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="/home/claude/r48_data")
    ap.add_argument("--out")
    a = ap.parse_args()
    m = run(a.data, a.out or os.path.join(a.data, "results"))["meta"]
    print(json.dumps({k: m[k] for k in ("symbols_total", "n_restored", "n_unadjusted", "data_start", "data_end", "status_counts")}, ensure_ascii=False))
