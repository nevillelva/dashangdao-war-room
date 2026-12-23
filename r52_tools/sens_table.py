# -*- coding: utf-8 -*-
"""【R52】把 R50 主池 161、R51 B4 研究敏感度、R52 B4→S3／B4→B1 研究敏感度並列成一張長表。
只讀既有輸出，不重算策略。口徑：conservative、dedupe60（事件臂）；B4 為 H10 同池基準。

用法：python3 sens_table.py --r50 <r50_data/results> --r51 <r51_sensitivity> --r52 <sens_events_222> [--r52x <sens_events_221_ex6423>] --out <csv>
"""
import argparse
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import paired_fixed_audit_r53 as A  # noqa: E402  【R53】最小 Holm p 必須連同比較名稱、方向、raw p、家族大小一起列

SRC = {
    "R50_conservative_161": "161 檔 R50 conservative pool：159 檔鏡像價（joy40217/TWSE-daily@7b4bb6a）＋2 檔證交所網址價（0050、2330）；還原用官方三表",
    "R51_research_222": "222 檔研究版：220 檔鏡像價＋2 檔證交所網址價；還原用官方表＋鏡像事件（adjusted_research）",
    "R52_research_222": "同 R51_research_222",
    "R52_research_221_ex6423": "R52_research_222 排除 6423（對齊 R50 主池排除規則）",
}
ARMS = {"s3": "B4→S3", "wait_sw": "B4→B1", "direct_H60": "B4 固定持有 60 日（對照）"}
NONE = A.minimum(pd.DataFrame(), "", "")


def b4_rows(path, pool, universe):
    s = pd.read_csv(path)
    out = []
    for smp in ("all", "oos"):
        q = s[(s.universe == universe) & (s["mode"] == "conservative") & (s.signal == "B4") & (s.horizon == 10)
              & (s["sample"] == smp)]
        if "view" in s.columns and len(q) > 1:
            q = q[q.view.astype(str).isin(["main", "nan", ""])] if q.view.astype(str).isin(["main"]).any() else q.iloc[:1]
        q = q.iloc[0]
        out.append({"pool": pool, "strategy": "B4 H10", "sample": smp, "n_events": int(q.n), "n_traded": int(q.n),
                    "n_symbols": int(q.n_symbols), "n_unexitable": int(q.n_unexitable),
                    "holding_mean": q.get("mean_holding_days", np.nan), "holding_median": np.nan,
                    "net_mean": q.mean_net, "net_median": q.median_net, "win_rate": q.win_rate,
                    "excess_pool_exec_mean": q.excess_pool_mean, "excess_pool_mtm_mean": q.get("excess_pool_mark_mean", np.nan),
                    "excess_pool_p_holm": q.pool_block_p_holm, **NONE,
                    "excess_taiex_mean": q.excess_taiex_mean, "source_basis": SRC[pool]})
    return out


def arm_rows(res, pool, prefix=""):
    m = pd.read_csv(os.path.join(res, f"events_arm_metrics{prefix}.csv"))
    t = A.audit(pd.read_csv(os.path.join(res, f"paired_diffs{prefix}.csv")), pool)
    out = []
    for arm, name in ARMS.items():
        for smp in ("all", "oos"):
            q = m[(m["mode"] == "conservative") & (m.dedupe == "dedupe60") & (m.arm == arm) & (m["sample"] == smp)]
            if not len(q):
                continue
            q = q.iloc[0]
            out.append({"pool": pool, "strategy": name, "sample": smp, "n_events": int(q.n_events),
                        "n_traded": int(q.n_traded), "n_symbols": np.nan, "n_unexitable": int(q.n_unexitable),
                        "holding_mean": q.holding_mean, "holding_median": q.holding_median, "net_mean": q.net_mean,
                        "net_median": q.net_median, "win_rate": q.win_rate,
                        "excess_pool_exec_mean": q.excess_pool_exec_mean, "excess_pool_mtm_mean": q.excess_pool_mtm_mean,
                        "excess_pool_p_holm": q.excess_pool_exec_p_holm, **A.minimum(t, name, smp),
                        "excess_taiex_mean": q.excess_taiex_mean, "source_basis": SRC[pool]})
    return out


def market_split(res, pool):
    """上市／上櫃分組的簡單平均（不另算 Holm，只看方向）。"""
    p = os.path.join(res, "paired_events_research.csv.gz")
    if not os.path.isfile(p):
        return []
    e = pd.read_csv(p, dtype={"symbol": str}, low_memory=False)
    e = e[(e["mode"] == "conservative") & (e.dedupe == "dedupe60") & e.arm.isin(list(ARMS))]
    e = e[e.p60_in_data.astype(bool)]
    out = []
    for (arm, mk), g in e.groupby(["arm", "market"]):
        for smp in ("all", "oos"):
            h = g if smp == "all" else g[g["sample"] == "oos"]
            tr = h[h.status.isin(["filled", "deferred", "unexitable", "censored"])]
            net = pd.to_numeric(tr.net, errors="coerce").dropna()
            ex = pd.to_numeric(tr.excess_pool, errors="coerce").dropna()
            out.append({"pool": f"{pool}|{mk}", "strategy": ARMS[arm], "sample": smp, "n_events": len(h),
                        "n_traded": len(tr), "n_symbols": h.symbol.nunique(),
                        "n_unexitable": int((h.status == "unexitable").sum()),
                        "holding_mean": pd.to_numeric(tr.holding_days, errors="coerce").mean(),
                        "holding_median": pd.to_numeric(tr.holding_days, errors="coerce").median(),
                        "net_mean": net.mean() if len(net) else np.nan, "net_median": net.median() if len(net) else np.nan,
                        "win_rate": (net > 0).mean() if len(net) else np.nan,
                        "excess_pool_exec_mean": ex.mean() if len(ex) else np.nan, "excess_pool_mtm_mean": np.nan,
                        "excess_pool_p_holm": np.nan, **NONE, "excess_taiex_mean": np.nan,
                        "source_basis": SRC[pool] + f"；僅 {mk} 子集，報酬與勝率只算有成交列（B4→B1 的現金列不計），簡單平均、未做區塊自助法與 Holm"})
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--r50", required=True)
    ap.add_argument("--r51", required=True)
    ap.add_argument("--r52", required=True)
    ap.add_argument("--r52x")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    rows = b4_rows(os.path.join(a.r50, "summary.csv"), "R50_conservative_161", "all")
    rows += arm_rows(a.r50, "R50_conservative_161")
    rows += b4_rows(os.path.join(a.r51, "summary_research.csv"), "R51_research_222", "all_research_mirror")
    rows += arm_rows(a.r52, "R52_research_222", "_research")
    if a.r52x:
        rows += arm_rows(a.r52x, "R52_research_221_ex6423", "_research")
    rows += market_split(a.r52, "R52_research_222")
    df = pd.DataFrame(rows)
    df.to_csv(a.out, index=False)
    with pd.option_context("display.width", 250, "display.max_columns", 30):
        print(df.drop(columns=["source_basis"]).to_string())
