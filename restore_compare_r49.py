"""同一批官方完整還原股票：還原前(原始價) 對 還原後，成交規則與股票池相同。
python3 restore_compare_r49.py [--data r48_data] [--r49 r49_data]"""
import argparse, os, warnings
import numpy as np
import pandas as pd
import r49_engine as E

SELL = {"S1", "S2", "S3", "S4", "B4_then_S3"}
KEY = ["signal", "H", "mode"]


def compare(raw: pd.DataFrame, adj: pd.DataFrame) -> pd.DataFrame:
    out = []
    raw, adj = (t[t.status.isin(E.ENTERED)] for t in (raw, adj))
    keys = pd.concat([raw[KEY], adj[KEY]]).drop_duplicates()
    for sig, H, mode in keys.itertuples(index=False):
        col = "ret" if sig in SELL else "net"
        for smp in ("all", "train", "oos"):
            a, b = (t[(t.signal == sig) & (t.H == H) & (t["mode"] == mode)
                      & ((t["sample"] == smp) if smp != "all" else (t["sample"] != ""))] for t in (raw, adj))
            j = a.merge(b, on=["symbol", "signal_date"], suffixes=("_raw", "_adj"))
            row = {"signal": sig, "horizon": H, "mode": mode, "sample": smp,
                   "n_raw": len(a), "n_adj": len(b), "n_matched": len(j)}
            for tag, x in (("raw", a), ("adj", b)):
                v = pd.to_numeric(x[col], errors="coerce")
                row[f"mean_{tag}"] = v.mean()
                row[f"win_{tag}"] = (v > 0).mean() if len(v) else np.nan
                row[f"excess_pool_{tag}"] = pd.to_numeric(x.excess_pool, errors="coerce").mean()
            row["matched_diff"] = (pd.to_numeric(j[col + "_adj"]) - pd.to_numeric(j[col + "_raw"])).mean()
            out.append(row)
    return pd.DataFrame(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="/home/claude/r48_data")
    ap.add_argument("--r49", default="/home/claude/r49_data")
    a = ap.parse_args()
    warnings.filterwarnings("ignore", message="Mean of empty slice")
    adj = E.load(a.data, a.r49)
    syms = sorted(k for k, s in adj.stocks.items() if s.restored)
    raw = E.load(a.data, a.r49, trusted=set())
    for m in (adj, raw):
        for k in [k for k in m.stocks if k not in syms]:
            del m.stocks[k]
    assert not any(s.restored for s in raw.stocks.values()) and sorted(raw.stocks) == syms
    tr_raw, tr_adj = E.run_trades(raw), E.run_trades(adj)
    out = os.path.join(a.r49, "results")
    compare(tr_raw, tr_adj).to_csv(os.path.join(out, "restore_compare.csv"), index=False)
    print(f"同股票還原前後：{len(syms)} 檔，輸出 {out}/restore_compare.csv")


if __name__ == "__main__":
    main()
