"""補充分析（看過 TAIEX 結果後才加做）：訊號的價格報酬減去「同進場日、同持有期、同股票池」全部股票平均。
只用未還原股票組；含大跳動（回看76日至出場）的股票日排除，與 r48_backtest 一致。未扣成本。"""
import sys
import numpy as np
import pandas as pd
import r48_backtest as R

data = sys.argv[1] if len(sys.argv) > 1 else "/home/claude/r48_data"
stocks, taiex, *_ = R.load(data)
cal = taiex.index
base = {}
for H in R.HORIZONS:
    cols = []
    for s in stocks:
        if s["restored"]:
            continue
        d = s["d"]
        bad = pd.Series(s["anom"].astype(float), index=d.index).rolling(R.LOOKBACK + 1, min_periods=1).max().reindex(cal)
        o, c = d.raw_open.reindex(cal), d.raw_close.reindex(cal)
        flat = ((d.raw_open == d.raw_high) & (d.raw_high == d.raw_low) & (d.raw_low == d.raw_close)).reindex(cal, fill_value=False)
        a = pd.Series(s["anom"].astype(float), index=d.index).reindex(cal)
        ret = c.shift(-H) / o.shift(-1) - 1
        ok = (bad == 0) & (a[::-1].rolling(H + 1, min_periods=1).max()[::-1] == 0) & ~flat.shift(-1, fill_value=False)
        cols.append(ret.where(ok))
    base[H] = pd.concat(cols, axis=1).mean(axis=1)
t = pd.read_csv(f"{data}/results/trades.csv", dtype={"symbol": str}, low_memory=False)
t = t[(t.status == "filled") & (t.universe == "all_unadjusted")].copy()
t["pool"] = [base[H].get(pd.Timestamp(d), np.nan) for d, H in zip(t.signal_date, t.H)]
t["diff"] = t.price_ret.astype(float) - t.pool
rows = []
for (sig, H), g in t.groupby(["signal", "H"]):
    for sample, x in (("all", g), ("train", g[g["sample"] == "train"]), ("oos", g[g["sample"] == "oos"])):
        x = x.dropna(subset=["diff"])
        lo, hi = R.cluster_ci(x["diff"], x.signal_date) if len(x) else (None, None)
        rows.append(dict(signal=sig, horizon=H, sample=sample, n=len(x), pool_excess_mean=x["diff"].mean(),
                         pool_excess_median=x["diff"].median(), ci95_lo=lo, ci95_hi=hi))
out = pd.DataFrame(rows)
out.to_csv(f"{data}/results/pool_baseline.csv", index=False)
print(out[(out.horizon.isin([5, 10, 20])) & (out.signal.isin(["B4", "S3", "B4_then_B1", "B4_then_S3"]))].round(4).to_string(index=False))
print(out[(out.horizon == 10) & (out["sample"] != "train")].round(4).to_string(index=False))
