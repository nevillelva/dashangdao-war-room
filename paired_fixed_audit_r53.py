# -*- coding: utf-8 -*-
"""【R53】稽核 S3／B1「對固定持有」配對檢定：逐比較列出樣本、方向、raw p、Holm p 與校正家族，並更正 R52 敏感度表。

R52 的 paired_vs_fixed_min_holm_p 只留最小 Holm p，沒寫是哪個比較、哪個方向；本工具改列完整明細。
只讀既有輸出，不重跑策略。--recalc 會用逐筆配對事件重算（同一函式、同一亂數種子）並要求完全一致。

用法：python paired_fixed_audit_r53.py --pool 名稱=paired_diffs.csv[,paired_events.csv(.gz)] ... --r52-table R52_sensitivity_B4_S3_B1.csv --out 目錄 [--recalc]
"""
import argparse
import os

import numpy as np
import pandas as pd

import r49_engine as E

KEY = dict(mode="conservative", dedupe="dedupe60", subset="all_events")
SAMPLES = ("all", "train", "oos")
HORIZONS = ("H5", "H10", "H20", "H60")
SCOPE = {"all": "含訓練期，不是 OOS 證據", "train": "訓練期，不是 OOS 證據", "oos": "OOS"}
# 比較名稱 → (策略, 對照的固定持有)
COMPARISONS = {**{f"s3_minus_{h}": ("B4→S3", h) for h in HORIZONS}, "wait_sw_minus_direct": ("B4→B1", "H60"),
               **{f"wait_{h}_minus_direct": (f"B4 等 B1 後固定持有 {h}", h) for h in HORIZONS}}
NOTE = {"B4→S3": "平均持有天數與固定持有天數不同；原始報酬差含持有較久的市場漲幅，請併看同池超額差",
        "B4→B1": "策略邊多數事件未成交、以現金 0 報酬計入"}


def direction(d):
    return "" if pd.isna(d) else "策略較高" if d > 0 else "策略較低" if d < 0 else "相同"


def audit(diffs, pool):
    d = diffs[np.logical_and.reduce([diffs[k] == v for k, v in KEY.items()])]
    out = []
    for smp in SAMPLES:
        g = d[d["sample"] == smp].reset_index(drop=True)
        if sorted(g.comparison) != sorted(COMPARISONS):
            raise ValueError(f"{pool}/{smp}：比較集合與預期 9 項不同：{sorted(g.comparison)}")
        holm = E.holm(g.diff_p)
        if not np.allclose(holm, g.diff_p_holm, rtol=0, atol=1e-12):
            raise ValueError(f"{pool}/{smp}：由 raw p 重算的 Holm p 與檔案不符")
        rank = g.diff_p.rank(method="first").astype(int)
        fam = f"{pool}｜conservative｜dedupe60｜all_events｜{smp}（S3 對 H5/H10/H20/H60、B1 對 H60、等待臂對同天數）"
        for i, r in g.iterrows():
            st, h = COMPARISONS[r.comparison]
            out.append(dict(pool=pool, strategy=st, fixed_horizon=h, sample=smp, comparison=r.comparison, tested=True, n_pairs=int(r.n),
                            n_blocks=int(r.n_blocks), strategy_traded=int(r.a_traded), strategy_cash=int(r.a_cash),
                            strategy_net_mean=r.a_net_mean, fixed_net_mean=r.b_net_mean, diff_mean=r.diff_mean, direction=direction(r.diff_mean),
                            diff_excess_pool_mean=r.diff_excess_pool_mean, diff_ci_lo=r.diff_ci_lo, diff_ci_hi=r.diff_ci_hi, raw_p=r.diff_p,
                            holm_rank=int(rank[i]), holm_multiplier=len(g) + 1 - int(rank[i]), holm_p=r.diff_p_holm, family_name=fam,
                            family_size=len(g), evidence_scope=SCOPE[smp], note=NOTE.get(st, "輔助比較，同屬校正家族")))
        for h in HORIZONS[:3]:
            out.append(dict(pool=pool, strategy="B4→B1", fixed_horizon=h, sample=smp, comparison="", tested=False,
                            evidence_scope=SCOPE[smp], note="未檢定：R50 凍結協議只定義 B1 對 H60；不事後加做，以免改變校正家族"))
    t = pd.DataFrame(out)
    ints = ["n_pairs", "n_blocks", "strategy_traded", "strategy_cash", "holm_rank", "holm_multiplier", "family_size"]
    t[ints] = t[ints].astype("Int64")
    order = {s: i for i, s in enumerate(["B4→S3", "B4→B1"])}
    t["_a"], t["_h"], t["_s"] = t.strategy.map(order).fillna(9), t.fixed_horizon.map(HORIZONS.index), t["sample"].map(SAMPLES.index)
    return t.sort_values(["_a", "_h", "_s"], kind="stable").drop(columns=["_a", "_h", "_s"]).reset_index(drop=True)


def minimum(t, strategy, sample):
    """某策略某期間 Holm p 最小的那一項；空表回空欄位。"""
    g = t[(t.strategy == strategy) & (t["sample"] == sample) & t.tested.astype(bool)] if len(t) else t
    if not len(g):
        return dict(paired_min_comparison="", paired_min_direction="", paired_min_diff_mean=np.nan, paired_min_raw_p=np.nan,
                    paired_min_holm_p=np.nan, paired_family_size=np.nan, paired_evidence_scope="")
    r = g.sort_values(["holm_p", "raw_p"], kind="stable").iloc[0]
    return dict(paired_min_comparison=r.comparison, paired_min_direction=r.direction, paired_min_diff_mean=r.diff_mean,
                paired_min_raw_p=r.raw_p, paired_min_holm_p=r.holm_p, paired_family_size=int(r.family_size), paired_evidence_scope=r.evidence_scope)


def correct_table(old, audits):
    """把舊欄換成可追溯的明細欄；其他欄不動。舊數字追不到來源就丟錯。"""
    col, rows = "paired_vs_fixed_min_holm_p", []
    for _, r in old.iterrows():
        m = minimum(audits[audits.pool == r.pool], r.strategy, r["sample"])
        if pd.notna(r[col]) and not (abs(m["paired_min_holm_p"] - r[col]) < 1e-12):
            raise ValueError(f"{r.pool}/{r.strategy}/{r['sample']}：舊值 {r[col]} 追不到來源")
        rows.append(m)
    i = list(old.columns).index(col)
    new = pd.concat([old.iloc[:, :i].reset_index(drop=True), pd.DataFrame(rows), old.iloc[:, i + 1:].reset_index(drop=True)], axis=1)
    return new


def recalc(events_csv, diffs):
    """由逐筆事件重跑 paired_diffs（含 bootstrap），回傳與交付檔的最大絕對差。"""
    import r50_research as R
    ev = pd.read_csv(events_csv, dtype={"symbol": str}, low_memory=False)
    ev = ev[(ev["mode"] == KEY["mode"]) & (ev.dedupe == KEY["dedupe"])]
    got = R.P.paired_diffs(ev)
    ref = diffs[(diffs["mode"] == KEY["mode"]) & (diffs.dedupe == KEY["dedupe"])]
    k = ["comparison", "subset", "sample"]
    m = ref.merge(got, on=k, suffixes=("_a", "_b"), how="outer", indicator=True)
    if set(m._merge) != {"both"}:
        raise ValueError("重算列數不同")
    out = {}
    for c in ("n", "diff_mean", "diff_ci_lo", "diff_ci_hi", "diff_p", "diff_p_holm"):
        a, b = m[c + "_a"], m[c + "_b"]
        if (a.isna() != b.isna()).any():
            raise ValueError(f"{c} 空值位置不同")
        out[c] = float((a - b).abs().max())
    if max(out.values()) > 1e-12:
        raise ValueError(f"重算不符：{out}")
    return len(m), out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pool", action="append", required=True)
    ap.add_argument("--r52-table", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--recalc", action="store_true")
    a = ap.parse_args()
    parts = []
    for spec in a.pool:
        name, files = spec.split("=", 1)
        files = files.split(",")
        d = pd.read_csv(files[0])
        parts.append(audit(d, name))
        if a.recalc:
            n, diff = recalc(files[1], d)
            print(f"{name}：由逐筆事件重算 {n} 列，最大差 {max(diff.values()):.3g}（n、差值、CI、raw p、Holm p）")
    t = pd.concat(parts, ignore_index=True)
    new = correct_table(pd.read_csv(a.r52_table), t)
    os.makedirs(a.out, exist_ok=True)
    t.to_csv(os.path.join(a.out, "R53_paired_fixed_audit.csv"), index=False, encoding="utf-8-sig")
    new.to_csv(os.path.join(a.out, "R53_sensitivity_B4_S3_B1_corrected.csv"), index=False, encoding="utf-8-sig")


if __name__ == "__main__":
    main()
