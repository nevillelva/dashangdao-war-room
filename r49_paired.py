# -*- coding: utf-8 -*-
"""【R49 代理C】策略效果配對研究（只讀本機檔案）。規則見 r49_data/results/PAIRED_PROTOCOL.md（鎖定，不得事後改）。
成交、事前過濾、同池基準、bootstrap 與多重校正一律呼叫 r49_engine，本模組不另寫成交邏輯。

一鍵重跑：  python3 r49_paired.py            （可加 --data --r49 --out）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os

import numpy as np
import pandas as pd

import r49_engine as E
import r48_backtest as R

MAX_HOLD = R.COMBO_WINDOW            # 60
FIXED = (5, 10, 20, 60)
BLOCK = 60
MIN_N, MIN_BLOCKS = 30, 5
GROUPS = ("trusted", "unadjusted")
OBS = E.ENTERED + ("cash",)


def load_groups(data: str, r49: str):
    """trusted＝coverage.csv 為 full 且引擎載到還原價；其餘一律用原始價歸 unadjusted。"""
    m = E.load(data, r49)
    cov_path = os.path.join(r49, "actions", "coverage.csv")
    full, problem = set(), ""
    if not os.path.isfile(cov_path):
        problem = "缺 actions/coverage.csv"
    else:
        c = pd.read_csv(cov_path, dtype={"symbol": str})
        c.columns = [x.lstrip("\ufeff").lower() for x in c.columns]
        col = next((k for k in ("coverage", "level") if k in c.columns), None)
        if "symbol" not in c.columns or col is None:
            problem = f"coverage.csv 缺 symbol/coverage|level 欄（實際欄位 {list(c.columns)}）"
        else:
            full = set(c.symbol[c[col].astype(str).str.strip().str.lower() == "full"])
    refs, limits, _ = E._ref_tables(data, r49)
    missing = []
    for sym, s in list(m.stocks.items()):
        if sym in full and s.restored:
            s.universe = "trusted"
            continue
        if sym in full:
            missing.append(sym)
        if s.restored:
            raw = os.path.join(data, "raw", sym + ".csv")
            if not os.path.isfile(raw):
                raw = os.path.join(data, "input", "r47_official", "std", sym + ".csv")
            s = E.build_stock(sym, R._read(raw), False, m.cal, refs.get(sym), limits.get(sym), m.markets.get(sym, ""))
            m.stocks[sym] = s
            m.sources[sym] = raw
        s.universe = "unadjusted"
    info = {"coverage_problem": problem, "n_coverage_full": len(full), "full_but_no_adjusted": sorted(missing),
            "n_trusted": sum(s.universe == "trusted" for s in m.stocks.values()),
            "n_unadjusted": sum(s.universe == "unadjusted" for s in m.stocks.values())}
    info["data_incomplete"] = bool(problem) or bool(missing) or info["n_trusted"] == 0
    return m, info


def select_events(m, s, b4_idx, dedupe: bool):
    """直接入場可成交的 B4；dedupe 時與前一接受事件需相距 > 60 交易日。回傳 (idx list, 拒絕計數)。"""
    out, rej, last = [], {}, None
    for i in sorted(b4_idx):
        p = int(s.cal_of[i])
        if dedupe and last is not None and p - last <= MAX_HOLD:
            why = "dedupe"
        else:
            why = E.try_enter(s, i)["status"]
        if why == "filled":
            out.append(i)
            last = p
        else:
            rej[why] = rej.get(why, 0) + 1
    return out, rej


def pair_sample(signal_date: str, exit_dates) -> str:
    return E.sample_of(signal_date, max(str(x) for x in exit_dates))


def event_arms(m, s, i: int, s3_idx, b1_idx, mode: str) -> list:
    """一個 B4 事件的所有臂：direct_H*, s3, wait_sw, wait_H*。"""
    p, n = int(s.cal_of[i]), len(m.cal)
    end = p + MAX_HOLD
    day = str(s.d.index[i].date())

    def blank(arm, status, **kw):
        r = dict.fromkeys(E.TRADE_COLS, np.nan)
        r.update(universe=s.universe, mode=mode, symbol=s.symbol, signal_cal_idx=p, signal_date=day, year=int(day[:4]),
                 status=status, sample=E.sample_of(day, ""), arm=arm, holding_days=np.nan, triggered=False,
                 wait_reason="", flag_jump=False, flag_missing_day=False, flag_adj_unavailable=False)
        r.update(kw)
        return r

    def trade(arm, sig_i, planned, at="close", **kw):
        r = E.make_trade(m, s, sig_i, planned, mode, at)
        r.update(arm=arm, triggered=False, wait_reason="", holding_days=np.nan)
        r.update(kw)
        if r["status"] in E.ENTERED:
            r["holding_days"] = int(r["exit_cal_idx"] - r["entry_cal_idx"] + (r["price_point"] == "close"))
        # 配對以 B4 事件日為準
        r.update(signal_cal_idx_event=p, signal_date_event=day)
        return r

    rows = [trade(f"direct_H{h}", i, p + h) for h in FIXED]

    s3 = sorted(int(s.cal_of[j]) for j in s3_idx if p + 1 <= s.cal_of[j] <= end - 1)
    if s3 and s3[0] + 1 < n:
        rows.append(trade("s3", i, s3[0] + 1, "open", triggered=True))
    elif not s3 and end < n:
        rows.append(trade("s3", i, end))
    else:
        rows.append(blank("s3", "censored", triggered=bool(s3)))

    b1 = sorted((int(s.cal_of[j]), j) for j in b1_idx if 1 <= s.cal_of[j] - p <= MAX_HOLD)
    b, bj = b1[0] if b1 else (None, None)
    entry = E.try_enter(s, bj) if b1 else None

    def cash(arm, window_end, why):
        return blank(arm, "cash", net=0.0, ret=0.0, holding_days=0, wait_reason=why,
                     exit_date=str(m.cal[window_end].date()), exit_cal_idx=window_end,
                     sample=E.sample_of(day, str(m.cal[window_end].date())))

    if end >= n:
        rows.append(blank("wait_sw", "censored"))
    elif not b1:
        rows.append(cash("wait_sw", end, "no_b1"))
    elif b - p > MAX_HOLD - 2:
        rows.append(cash("wait_sw", end, "b1_too_late"))
    elif entry["status"] != "filled":
        rows.append(cash("wait_sw", end, entry["status"]))
    else:
        rows.append(trade("wait_sw", bj, end, triggered=True))

    for h in FIXED:
        arm = f"wait_H{h}"
        if b1 and entry["status"] == "filled":
            rows.append(trade(arm, bj, b + h, triggered=True))
        elif (b1 and entry["status"] == "no_future") or (not b1 and end >= n) or p + h >= n:
            rows.append(blank(arm, "censored"))
        else:
            rows.append(cash(arm, p + h, entry["status"] if b1 else "no_b1"))

    for r in rows:
        r["signal_cal_idx_event"], r["signal_date_event"] = p, day
        r["p60_in_data"] = end < n
        h = int(r["arm"].rsplit("H", 1)[1]) if "_H" in r["arm"] else None
        r["hold_in_data"] = h is not None and end + h < n
    return rows


def _set_excess(ev: pd.DataFrame) -> pd.DataFrame:
    """現金列與 same_window 等待臂改用直接臂的同窗口基準（協議 §5）。"""
    key = ["universe", "mode", "dedupe", "symbol", "signal_cal_idx_event"]
    ix = ev.set_index(key + ["arm"])
    for h, arm in [(h, f"wait_H{h}") for h in FIXED] + [(MAX_HOLD, "wait_sw")]:
        mask = (ev.arm == arm) & ev.status.isin(OBS)
        if arm != "wait_sw":
            mask &= ev.status == "cash"
        if not mask.any():
            continue
        ref = ix.xs(f"direct_H{h}", level="arm").reindex(pd.MultiIndex.from_frame(ev.loc[mask, key]))
        cash = (ev.loc[mask, "status"] == "cash").to_numpy()
        net = pd.to_numeric(ev.loc[mask, "net"]).to_numpy(float)
        price_net = np.where(cash, 0.0, pd.to_numeric(ev.loc[mask, "price_ret"], errors="coerce").to_numpy(float) - E.COST)
        ev.loc[mask, "excess_pool"] = net - (pd.to_numeric(ref.pool_ret, errors="coerce").to_numpy(float) - E.COST)
        ev.loc[mask, "excess_taiex"] = price_net - pd.to_numeric(ref.taiex_ret, errors="coerce").to_numpy(float)
    return ev


def build_events(m, signal_lists=None) -> pd.DataFrame:
    rows, build_events.rejects = [], {}
    for sym, s in m.stocks.items():
        sigs = signal_lists[sym] if signal_lists is not None else E.signals(s)
        for dname, flag in (("dedupe60", True), ("all", False)):
            events, rej = select_events(m, s, sigs["B4"], flag)
            for k, v in rej.items():
                key = f"{s.universe}|{dname}|{k}"
                build_events.rejects[key] = build_events.rejects.get(key, 0) + v
            for mode in E.MODES:
                for i in events:
                    for r in event_arms(m, s, i, sigs["S3"], sigs["B1"], mode):
                        r["dedupe"] = dname
                        rows.append(r)
    if not rows:
        return pd.DataFrame()
    ev = pd.DataFrame(rows)
    ev = E.add_pool_benchmark(m, ev)
    return _set_excess(ev.reset_index(drop=True))


def _num(x) -> pd.Series:
    return pd.to_numeric(x, errors="coerce")


def _mm(x):
    x = _num(pd.Series(x)).dropna()
    return (float(x.mean()), float(x.median()), len(x)) if len(x) else (np.nan, np.nan, 0)


def _infer(values, blocks, symbols, prefix):
    lo, hi, p = E.boot(values, blocks)
    slo, shi, _ = E.boot(values, symbols)
    return {f"{prefix}_ci_lo": lo, f"{prefix}_ci_hi": hi, f"{prefix}_p": p,
            f"{prefix}_symci_lo": slo, f"{prefix}_symci_hi": shi}


def arm_stats(ev: pd.DataFrame) -> pd.DataFrame:
    out = []
    for (u, mode, dd, arm), g in ev.groupby(["universe", "mode", "dedupe", "arm"]):
        sets = {"own": g}
        if arm == "s3" or arm == "wait_sw" or arm.startswith("direct"):
            sets["primary60"] = g[g.p60_in_data]
        if "_H" in arm:
            sets["same_hold"] = g[g.hold_in_data]
        for set_name, x in sets.items():
            for smp in ("all", "train", "oos"):
                y = x if smp == "all" else x[x["sample"] == smp]
                f = y[y.status.isin(OBS)]
                net, blocks = _num(f.net), _num(f.signal_cal_idx_event) // BLOCK
                r = {"universe": u, "mode": mode, "dedupe": dd, "arm": arm, "set": set_name, "sample": smp,
                     "n": len(f), "n_traded": int(f.status.isin(E.ENTERED).sum()), "n_cash": int((f.status == "cash").sum()),
                     "n_censored": int(y.status.isin(["censored", "no_future"]).sum()),
                     "n_not_filled": int((~y.status.isin(OBS + ("censored", "no_future"))).sum()),
                     "n_unexitable": int((f.status == "unexitable").sum()), "n_deferred": int((f.status == "deferred").sum()),
                     "n_triggered": int(f.triggered.astype(bool).sum()), "n_blocks": int(blocks.nunique()),
                     "n_purged": int(((x["sample"] == "purged") & x.status.isin(OBS)).sum())}
                r["insufficient"] = r["n"] < MIN_N or r["n_blocks"] < MIN_BLOCKS
                if len(f):
                    r["holding_mean"], r["holding_median"], _ = _mm(f.holding_days)
                    r["net_mean"], r["net_median"], _ = _mm(net)
                    r["win_rate"] = float((net > 0).mean())
                    r["net_mean_unexit_worst"] = _mm(np.where(f.status == "unexitable", -1.0, net))[0]
                    r["excess_pool_mean"], r["excess_pool_median"], r["n_pool"] = _mm(f.excess_pool)
                    r["excess_taiex_mean"], r["excess_taiex_median"], _ = _mm(f.excess_taiex)
                    for name, col in (("net", net), ("pool", _num(f.excess_pool)), ("taiex", _num(f.excess_taiex))):
                        r.update(_infer(col, blocks, f.symbol, name))
                out.append(r)
    return pd.DataFrame(out)


COMPARISONS = [(f"s3_minus_H{h}", "s3", f"direct_H{h}", None) for h in FIXED] \
    + [("wait_sw_minus_direct", "wait_sw", f"direct_H{MAX_HOLD}", None)] \
    + [(f"wait_H{h}_minus_direct", f"wait_H{h}", f"direct_H{h}", h) for h in FIXED]


def paired_diffs(ev: pd.DataFrame) -> pd.DataFrame:
    out = []
    key = ["symbol", "signal_cal_idx_event"]
    for (u, mode, dd), g in ev.groupby(["universe", "mode", "dedupe"]):
        for name, a_arm, b_arm, hold in COMPARISONS:
            a, b = g[g.arm == a_arm], g[g.arm == b_arm]
            a = a[a.hold_in_data] if hold else a[a.p60_in_data]
            x = a.merge(b, on=key, suffixes=("_a", "_b"))
            x = x[x.status_a.isin(OBS) & x.status_b.isin(E.ENTERED)]
            x = x.assign(pair=[pair_sample(d, (ea, eb)) for d, ea, eb in
                               zip(x.signal_date_event_a, x.exit_date_a, x.exit_date_b)])
            flagged = np.zeros(len(x), bool)
            for c in ("flag_jump", "flag_missing_day", "flag_adj_unavailable"):
                flagged |= x[c + "_a"].astype(bool).to_numpy() | x[c + "_b"].astype(bool).to_numpy()
            trig = x.triggered_a.astype(bool).to_numpy()
            subsets = {"all_events": np.ones(len(x), bool), "noflag": ~flagged}
            if a_arm.startswith("wait"):
                subsets["triggered"] = trig
            if a_arm == "s3":
                subsets["s3_triggered"], subsets["s3_not_triggered"] = trig, ~trig
            for sub, mask in subsets.items():
                for smp in ("all", "train", "oos", "purged"):
                    y = x[mask] if smp == "all" else x[mask & (x.pair == smp).to_numpy()]
                    blocks = _num(y.signal_cal_idx_event) // BLOCK
                    r = {"universe": u, "mode": mode, "dedupe": dd, "comparison": name, "subset": sub, "sample": smp,
                         "n": len(y), "n_blocks": int(blocks.nunique()), "n_symbols": int(y.symbol.nunique()),
                         "a_traded": int(y.status_a.isin(E.ENTERED).sum()), "a_cash": int((y.status_a == "cash").sum()),
                         "b_traded": int(y.status_b.isin(E.ENTERED).sum()),
                         "n_purged_excluded_from_train": int((x[mask].pair == "purged").sum())}
                    r["insufficient"] = r["n"] < MIN_N or r["n_blocks"] < MIN_BLOCKS
                    if len(y):
                        d = _num(y.net_a) - _num(y.net_b)
                        r["a_net_mean"], r["a_net_median"], _ = _mm(y.net_a)
                        r["b_net_mean"], r["b_net_median"], _ = _mm(y.net_b)
                        r["a_win"], r["b_win"] = float((_num(y.net_a) > 0).mean()), float((_num(y.net_b) > 0).mean())
                        r["a_holding"], r["b_holding"] = _mm(y.holding_days_a)[0], _mm(y.holding_days_b)[0]
                        r["diff_mean"], r["diff_median"], _ = _mm(d)
                        r["diff_pos_share"] = float((d > 0).mean())
                        r["diff_excess_pool_mean"] = _mm(_num(y.excess_pool_a) - _num(y.excess_pool_b))[0]
                        r["diff_excess_taiex_mean"] = _mm(_num(y.excess_taiex_a) - _num(y.excess_taiex_b))[0]
                        r.update(_infer(d, blocks, y.symbol, "diff"))
                    out.append(r)
    res = pd.DataFrame(out)
    if "diff_p" not in res.columns:
        return res
    res["diff_p_holm"] = res["diff_p_bh"] = np.nan
    main = res[res.subset == "all_events"]
    for _, idx in main.groupby(["universe", "mode", "sample", "dedupe"]).groups.items():
        p = _num(res.loc[idx, "diff_p"])
        res.loc[idx, "diff_p_holm"], res.loc[idx, "diff_p_bh"] = E.holm(p), E.bh(p)
    return res


def _sha(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def run(data: str, r49: str, out: str) -> dict:
    os.makedirs(out, exist_ok=True)
    m, info = load_groups(data, r49)
    ev = build_events(m)
    stats, diffs = (arm_stats(ev), paired_diffs(ev)) if len(ev) else (pd.DataFrame(), pd.DataFrame())
    ev.to_csv(os.path.join(out, "paired_events.csv"), index=False)
    stats.to_csv(os.path.join(out, "paired_arm_stats.csv"), index=False)
    diffs.to_csv(os.path.join(out, "paired_diffs.csv"), index=False)
    proto = os.path.join(r49, "results", "PAIRED_PROTOCOL.md")
    meta = {"groups": info, "event_rejects": getattr(build_events, "rejects", {}),
            "data_end": str(m.cal[-1].date()), "cost": E.COST, "split": str(E.SPLIT.date()),
            "seed": E.SEED, "n_boot": E.N_BOOT, "block_trading_days": BLOCK,
            "engine_sha256": _sha(E.__file__), "module_sha256": _sha(__file__),
            "protocol_sha256": _sha(proto) if os.path.isfile(proto) else None,
            "trusted_symbols": sorted(k for k, s in m.stocks.items() if s.universe == "trusted"),
            "inputs_sha256": {k: _sha(v) for k, v in m.sources.items()}}
    with open(os.path.join(out, "paired_meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    return meta


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.environ.get("R48_DATA", "/home/claude/r48_data"))
    ap.add_argument("--r49", default=os.environ.get("R49_DATA", "/home/claude/r49_data"))
    ap.add_argument("--out")
    a = ap.parse_args()
    mt = run(a.data, a.r49, a.out or os.path.join(a.r49, "results"))
    print(json.dumps({k: mt[k] for k in ("groups", "event_rejects", "data_end")}, ensure_ascii=False))
