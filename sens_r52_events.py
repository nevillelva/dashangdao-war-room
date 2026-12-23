# -*- coding: utf-8 -*-
"""【R52】研究版事件臂敏感度：B4→S3、B4→B1（＝wait_sw）全期間與 OOS。
不覆寫 R50 主比較。資料改用 R49 已交付的 adjusted_research（含第三方鏡像公司行動、含 61 檔上櫃），
其餘一律沿用 R50 凍結規則：r50_engine（訊號、成本 0.00585、切分 2024-03-31、同池基準）＋ r50_research
（r49_paired 配對事件、去重、Holm、主樣本規則）。不改任何門檻、切分或成本。

池子與 R51 B4 敏感度（sens_r51_research.py）相同：adjusted_research 內所有 restored 代號（222 檔，含 6423）。
--exclude 可另排除代號（例如 6423，對齊 R50 主池排除規則）作對照。

用法：python3 sens_r52_events.py --data ../r48_data --r49 ../r49_data --r50 ../r50_data --out <目錄> [--exclude 6423]
"""
from __future__ import annotations

import argparse
import json
import os
import warnings

import pandas as pd

import r50_engine as E
import r50_research as R

P = R.P


def load_research(data: str, r49: str, r50: str | None, exclude=()):
    m = E.load(data, r49, adj_dir="adjusted_research", r50=r50)
    pool = sorted(k for k, s in m.stocks.items() if s.restored and k not in set(exclude))
    m.stocks = {k: m.stocks[k] for k in pool}
    for s in m.stocks.values():
        s.universe = R.UNIVERSE          # r50_research 以 universe 分組；同一標籤，池子內容不同
    m.sources = {k: v for k, v in m.sources.items() if k in m.stocks or not k[:1].isdigit()}
    return m, {"n_pool": len(pool), "pool": pool, "excluded": sorted(exclude),
               "markets": {k: m.markets.get(k, "TWSE") for k in pool}, "adj_dir": "adjusted_research"}


def run(data: str, r49: str, r50: str | None, out: str, exclude=()) -> dict:
    os.makedirs(out, exist_ok=True)
    m, info = load_research(data, r49, r50, exclude)
    sigs = {sym: E.signals(s) for sym, s in m.stocks.items()}
    ev = R.bound_holding(P.build_events(m, sigs))
    rejects = dict(P.build_events.rejects)
    ledger = getattr(m, "events", None)
    ev = R.ledger_columns(ev, ledger, m)
    stats, diffs = P.arm_stats(ev), P.paired_diffs(ev)
    met = R.arm_metrics(ev)
    ev["market"] = ev.symbol.map(info["markets"])
    ev.to_csv(os.path.join(out, "paired_events_research.csv.gz"), index=False)
    stats.to_csv(os.path.join(out, "paired_arm_stats_research.csv"), index=False)
    diffs.to_csv(os.path.join(out, "paired_diffs_research.csv"), index=False)
    met.to_csv(os.path.join(out, "events_arm_metrics_research.csv"), index=False)
    R.funnel(m, sigs).to_csv(os.path.join(out, "events_funnel_research.csv"), index=False)
    meta = {"groups": {k: v for k, v in info.items() if k != "markets"},
            "n_tpex": sum(v == "TPEx" for v in info["markets"].values()),
            "event_rejects": rejects, "data_end": str(m.cal[-1].date()), "cost": E.COST,
            "split": str(E.SPLIT.date()), "seed": E.SEED, "n_boot": E.N_BOOT, "block_trading_days": P.BLOCK,
            "conclusion": R.conclusion(stats), "ledger": "unavailable" if ledger is None else "ok",
            "engine_sha256": R._sha(E.__file__), "research_module_sha256": R._sha(R.__file__),
            "paired_base_sha256": R._sha(P.__file__), "this_sha256": R._sha(__file__),
            "inputs_sha256": {k: R._sha(v) for k, v in m.sources.items()},
            "note": "敏感度，含鏡像還原與上櫃行情；非正式結論"}
    with open(os.path.join(out, "paired_meta_research.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    return meta


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    for k in ("--data", "--r49", "--r50", "--out"):
        ap.add_argument(k, required=True)
    ap.add_argument("--exclude", default="")
    a = ap.parse_args()
    warnings.filterwarnings("ignore", message="Mean of empty slice")
    ex = tuple(x for x in a.exclude.split(",") if x)
    mt = run(a.data, a.r49, a.r50, a.out, ex)
    print(json.dumps({k: mt[k] for k in ("groups", "n_tpex", "event_rejects", "data_end", "conclusion", "ledger")},
                     ensure_ascii=False)[:1500])
