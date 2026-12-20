# -*- coding: utf-8 -*-
"""【R45】由公開 GitHub 資料集 voidful/tw_stocker 的 5 分K（yfinance 來源）彙整成「還原日K」csv，供 granville_bt.py 使用。
可重現：
  git clone --depth 1 https://github.com/voidful/tw_stocker.git <dir>
  python3 granville_data_tw_stocker.py <dir>/data <out_dir>      → 每檔 <out_dir>/<代號>.csv ＋ build_report.json
彙整規則：
  - 只用 manifest 中 frequency=intraday 的檔案；時間轉台北時區取日期；同日 open＝第一根開盤、high＝最高、low＝最低、close＝最後一根收盤、volume＝加總。
  - 驗證：開高低收需有限且>0、high≥max(open,close)、low≤min(open,close)（違反的日子剔除並計數）；
  - R46：輸出多一欄 corp_action（1＝來源當日有現金股利或分割事件，原始價已用於還原；供回測區分企業行動日）；當日第一根K晚於09:30、或最後一根K早於13:20、或成交量為0，視為資料不完整日（剔除並計數，不補造）；冷門股因 5 分K 缺格，日K開盤可能晚於真實開盤，列為限制。
  - 除權息還原：來源每根K有 Dividends／Stock Splits 欄；除息日 d（當日 Dividends>0）以 (前一日收盤−股利)/前一日收盤 為因子、
    Stock Splits（>0 且≠1）以 1/split 為因子，往前連乘，調整除權息日以前的 OHL C；成交量不調整。這是 yfinance 風格的還原，不等同交易所公告參考價。
  - 沒有任何個股外部交叉驗證（此環境擋 TWSE/Yahoo 等來源），這是已知限制。
"""
import glob
import json
import os
import sys

import numpy as np
import pandas as pd

SESSION_FIRST_MAX = 9 * 60 + 30   # 當日第一根K須在 09:30 以前
SESSION_LAST_MIN = 13 * 60 + 20   # 當日最後一根K須在 13:20 以後（5分K 13:25 為收盤前最後一根）


def daily_from_intraday(path):
    raw = pd.read_csv(path, usecols=lambda c: c in ("Datetime", "Open", "High", "Low", "Close", "Volume", "Dividends", "Stock Splits"))
    if raw.empty:
        return None, {"rows": 0}
    raw["Datetime"] = pd.to_datetime(raw["Datetime"], utc=True, errors="coerce").dt.tz_convert("Asia/Taipei")
    raw = raw.dropna(subset=["Datetime"]).drop_duplicates("Datetime", keep="last").sort_values("Datetime")
    raw["day"] = raw["Datetime"].dt.tz_localize(None).dt.normalize()
    raw["mins"] = raw["Datetime"].dt.hour * 60 + raw["Datetime"].dt.minute
    for c in ("Open", "High", "Low", "Close", "Volume"):
        raw[c] = pd.to_numeric(raw[c], errors="coerce")
    bad_ohlc = raw[["Open", "High", "Low", "Close"]].isna().any(axis=1) | (raw[["Open", "High", "Low", "Close"]] <= 0).any(axis=1)
    raw = raw[~bad_ohlc]
    g = raw.groupby("day")
    d = pd.DataFrame({"open": g["Open"].first(), "high": g["High"].max(), "low": g["Low"].min(), "close": g["Close"].last(),
                      "volume": g["Volume"].sum(), "bars": g.size(),
                      "t_first": g["mins"].min(), "t_last": g["mins"].max()})
    div = raw.groupby("day")["Dividends"].sum() if "Dividends" in raw else pd.Series(0.0, index=d.index)
    spl = raw.groupby("day")["Stock Splits"].max() if "Stock Splits" in raw else pd.Series(0.0, index=d.index)
    d["div"], d["split"] = div.reindex(d.index).fillna(0.0), spl.reindex(d.index).fillna(0.0)
    stats = {"rows": int(len(raw)), "days_raw": int(len(d))}
    ok = (d.high >= d[["open", "close"]].max(axis=1) - 1e-9) & (d.low <= d[["open", "close"]].min(axis=1) + 1e-9)
    stats["ohlc_inconsistent_days"] = int((~ok).sum())
    part = (d.t_first > SESSION_FIRST_MAX) | (d.t_last < SESSION_LAST_MIN) | (d.volume <= 0)
    stats["partial_days"] = int(part.sum())
    d = d[ok & ~part]
    # 除權息還原（往前連乘）
    f = pd.Series(1.0, index=d.index)
    prev_close = d["close"].shift(1)
    step = pd.Series(1.0, index=d.index)
    m = (d["div"] > 0) & prev_close.notna()
    step[m] = ((prev_close[m] - d["div"][m]) / prev_close[m]).clip(lower=0.05)
    ms = (d["split"] > 0) & (d["split"] != 1.0)
    step[ms] = step[ms] / d["split"][ms]
    # 第 t 日的因子＝t 之後所有除權息 step 的乘積
    fac = step[::-1].shift(1).fillna(1.0).cumprod()[::-1]
    for c in ("open", "high", "low", "close"):
        d[c] = d[c] * fac
    stats["adjust_events"] = int(((step != 1.0)).sum())
    d["corp_action"] = ((d["div"] > 0) | ((d["split"] > 0) & (d["split"] != 1.0))).astype(int)
    d = d.reset_index().rename(columns={"day": "date"})
    return d[["date", "open", "high", "low", "close", "volume", "corp_action"]], stats


def main(src, out):
    os.makedirs(out, exist_ok=True)
    man = json.load(open(os.path.join(src, "manifest.json"), encoding="utf-8"))
    files = [f for f in man["files"] if f["frequency"] == "intraday"]
    rep = {"source": "https://github.com/voidful/tw_stocker", "manifest_range": man.get("date_range"), "n_files": len(files),
           "per_ticker": {}, "skipped": []}
    for f in files:
        p = os.path.join(src, os.path.basename(f["path"]))
        try:
            d, st = daily_from_intraday(p)
        except Exception as e:
            rep["skipped"].append({"ticker": f["ticker"], "reason": type(e).__name__}); continue
        if d is None or d.empty:
            rep["skipped"].append({"ticker": f["ticker"], "reason": "no daily rows"}); continue
        d.to_csv(os.path.join(out, f"{f['ticker']}.csv"), index=False, date_format="%Y-%m-%d")
        st.update({"days": int(len(d)), "first": str(d.date.iloc[0].date()), "last": str(d.date.iloc[-1].date())})
        rep["per_ticker"][f["ticker"]] = st
    json.dump(rep, open(os.path.join(out, "build_report.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps({"tickers": len(rep["per_ticker"]), "skipped": len(rep["skipped"])}))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
