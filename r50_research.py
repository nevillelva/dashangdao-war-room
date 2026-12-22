# -*- coding: utf-8 -*-
"""【R50 代理C】策略效果研究收斂（只讀本機檔案）。規則見 r50_data/R50_PROTOCOL.md。
配對邏輯直接載入 r49_paired.py 並換綁 r50_engine（不改 R49 模組、不另寫成交邏輯）。

一鍵重跑：  python3 r50_research.py   （可加 --data --r49 --out --baseline）
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import warnings

import numpy as np
import pandas as pd

import r50_engine as E


def _bind_paired():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "r49_paired.py")
    spec = importlib.util.spec_from_file_location("_r50_paired_base", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.E = E
    return mod


P = _bind_paired()
_BASE_SET_EXCESS = P._set_excess


def _set_excess(ev: pd.DataFrame) -> pd.DataFrame:
    """沿用 R49 §5（現金列與同窗口臂用直接臂基準），市值標記口徑欄 excess_pool_mark 同樣處理。"""
    ev = _BASE_SET_EXCESS(ev)
    if "pool_ret_mark" not in ev.columns:
        return ev
    key = ["universe", "mode", "dedupe", "symbol", "signal_cal_idx_event"]
    ix = ev.set_index(key + ["arm"])
    for h, arm in [(h, f"wait_H{h}") for h in P.FIXED] + [(P.MAX_HOLD, "wait_sw")]:
        mask = (ev.arm == arm) & ev.status.isin(P.OBS)
        if arm != "wait_sw":
            mask &= ev.status == "cash"
        if not mask.any():
            continue
        ref = ix.xs(f"direct_H{h}", level="arm").reindex(pd.MultiIndex.from_frame(ev.loc[mask, key]))
        net = _num(ev.loc[mask, "net"]).to_numpy(float)
        ev.loc[mask, "excess_pool_mark"] = net - (_num(ref.pool_ret_mark).to_numpy(float) - E.COST)
    return ev


P._set_excess = _set_excess
SAMPLES = ("all", "train", "oos")
UNIVERSE = "trusted"
EXECUTED = ("filled", "deferred")          # 實際賣出成交
KEY = ["symbol", "signal_date_event", "arm", "mode", "dedupe"]
SELL_NOTE = "訊號後價格下跌/上漲比例；非放空收益、未扣成本"
EXCLUDE = ("6423",)


def _num(x):
    return pd.to_numeric(x, errors="coerce")


def _mean(x):
    x = _num(pd.Series(x)).dropna()
    return float(x.mean()) if len(x) else np.nan


def _rate(num, den):
    return num / den if den else np.nan


def load_main(data: str, r49: str, r50: str | None = None):
    """主池＝coverage.csv 的 full（排除 6423）；其他股票不載入任何統計。"""
    c = pd.read_csv(os.path.join(r49, "actions", "coverage.csv"), dtype={"symbol": str})
    c.columns = [x.lstrip("\ufeff").lower() for x in c.columns]
    col = next(x for x in ("coverage", "level") if x in c.columns)
    listed = set(c.symbol[c[col].astype(str).str.strip().str.lower() == "full"])
    main = listed - set(EXCLUDE)
    m = E.load(data, r49, trusted=main, r50=r50)
    m.stocks = {k: s for k, s in m.stocks.items() if k in main and s.restored}
    for s in m.stocks.values():
        s.universe = UNIVERSE
    m.sources = {k: v for k, v in m.sources.items() if k in m.stocks or not k[:1].isdigit()}
    return m, {"n_main": len(m.stocks), "n_coverage_full": len(listed), "missing_adjusted": sorted(main - set(m.stocks)),
               "excluded_6423": "6423" not in m.stocks, "universe": UNIVERSE}


def _primary(g: pd.DataFrame, arm: str) -> pd.DataFrame:
    if arm.startswith("wait_H"):
        return g[g.hold_in_data.astype(bool)]
    return g[g.p60_in_data.astype(bool)]


def arm_metrics(ev: pd.DataFrame) -> pd.DataFrame:
    """主樣本（同一批事件、窗口完整落在資料內）的各臂指標；分母欄位一併輸出。"""
    out = []
    for (u, mode, dd, arm), g in ev.groupby(["universe", "mode", "dedupe", "arm"]):
        x = _primary(g, arm)
        for smp in SAMPLES:
            y = x if smp == "all" else x[x["sample"] == smp]
            f = y[y.status.isin(P.OBS)]
            ent = f[f.status.isin(E.ENTERED)]
            ex = f[f.status.isin(EXECUTED)]
            net = _num(f.net)
            blocks = _num(f.signal_cal_idx_event) // P.BLOCK
            r = {"universe": u, "mode": mode, "dedupe": dd, "arm": arm, "sample": smp, "n_events": len(y),
                 "n_observed": len(f), "n_traded": len(ent), "n_cash": int((f.status == "cash").sum()),
                 "n_deferred": int((f.status == "deferred").sum()), "n_unexitable": int((f.status == "unexitable").sum()),
                 "n_blocks": int(blocks.nunique()),
                 "n_holding": int(_num(f.holding_days).notna().sum()),
                 "holding_mean": _mean(f.holding_days), "holding_median": float(_num(f.holding_days).median()),
                 "net_mean": _mean(net), "net_median": float(net.median()), "win_rate": _rate(int((net > 0).sum()), len(f))}
            r["insufficient"] = r["n_observed"] < P.MIN_N or r["n_blocks"] < P.MIN_BLOCKS
            # 市值標記＝出場日收盤/開盤標記基準（R49 作法）；可成交＝同儕同樣套用可賣/順延規則（引擎主基準）
            for name, col in (("mtm", "excess_pool_mark"), ("exec", "excess_pool")):
                z = ent
                v = _num(z[col] if col in z.columns else pd.Series(np.nan, index=z.index)).dropna()
                lo, hi, p = E.boot(v, _num(z.loc[v.index, "signal_cal_idx_event"]) // P.BLOCK)
                r.update({f"excess_pool_{name}_n": len(v), f"excess_pool_{name}_mean": _mean(v),
                          f"excess_pool_{name}_median": float(v.median()), f"excess_pool_{name}_ci_lo": lo,
                          f"excess_pool_{name}_ci_hi": hi, f"excess_pool_{name}_p": p})
            sold = _num(ex.net)                     # 僅實際賣出者（事後篩選，對照用）
            r.update(n_sold=len(sold), net_mean_sold_only=_mean(sold),
                     net_mean_unexit_worst=_mean(np.where(f.status == "unexitable", -1.0, net)))
            for name, col, ok in (("ledger", "ledger_net", ("ok",)), ("ledger_mirror", "ledger_net_mirror", ("ok", "ok_mirror"))):
                if col in ent.columns:
                    z = ent[ent.ledger_status.isin(ok)]
                    v = _num(z[col]).dropna()
                    r.update({f"{name}_n": len(v), f"{name}_net_mean": _mean(v), f"{name}_net_median": float(v.median()),
                              f"{name}_win": _rate(int((v > 0).sum()), len(v)),
                              f"{name}_price_net_same_rows": _mean(z.loc[v.index, "net"])})
            t = _num(f.excess_taiex)
            lo, hi, p = E.boot(t, blocks)
            r.update(excess_taiex_mean=_mean(t), excess_taiex_ci_lo=lo, excess_taiex_ci_hi=hi, excess_taiex_p=p)
            if arm == "s3":
                trig = f[f.triggered.astype(bool)]
                r.update(s3_trigger_den=len(f), s3_trigger_rate=_rate(len(trig), len(f)), s3_exit_den=len(trig),
                         s3_exit_on_time_rate=_rate(int((trig.status == "filled").sum()), len(trig)),
                         s3_exit_deferred=int((trig.status == "deferred").sum()),
                         s3_exit_unexitable=int((trig.status == "unexitable").sum()))
            if arm.startswith("wait"):
                r.update(wait_fill_den=len(f), wait_fill_rate=_rate(len(ent), len(f)))
            out.append(r)
    res = pd.DataFrame(out)
    for col in ("excess_pool_mtm_p", "excess_pool_exec_p", "excess_taiex_p"):
        res[col + "_holm"] = np.nan
        for _, idx in res.groupby(["universe", "mode", "dedupe", "sample"]).groups.items():
            res.loc[idx, col + "_holm"] = E.holm(_num(res.loc[idx, col]))
    return res


def funnel_row(n_signals: int, filled: int, rejects: dict) -> dict:
    r = {"b4_signals": n_signals, "b4_filled_events": filled,
         "b4_fill_rate_all_signals": _rate(filled, n_signals),
         "b4_fill_rate_excl_dedupe": _rate(filled, n_signals - rejects.get("dedupe", 0))}
    r.update({f"reject_{k}": v for k, v in sorted(rejects.items())})
    return r


def funnel(m, signal_lists: dict) -> pd.DataFrame:
    rows = []
    for dname, flag in (("dedupe60", True), ("all", False)):
        for smp in SAMPLES:
            n, filled, rej = 0, 0, {}
            for sym, s in m.stocks.items():
                b4 = signal_lists[sym]["B4"]
                events, r = P.select_events(m, s, b4, flag)
                # 事前可知的分段：依訊號日切分（purge 依出場日，屬臂層級）
                is_oos = {i: str(s.d.index[i].date()) > str(E.SPLIT.date()) for i in b4}
                if smp == "all":
                    n, filled = n + len(b4), filled + len(events)
                    for k, v in r.items():
                        rej[k] = rej.get(k, 0) + v
                    continue
                want = smp == "oos"
                n += sum(is_oos[i] == want for i in b4)
                kept, last = set(events), None
                for i in sorted(b4):
                    p = int(s.cal_of[i])
                    if i in kept:
                        last, why = p, None
                    elif flag and last is not None and p - last <= P.MAX_HOLD:
                        why = "dedupe"
                    else:
                        why = E.try_enter(s, i)["status"]
                    if is_oos[i] == want:
                        if why is None:
                            filled += 1
                        else:
                            rej[why] = rej.get(why, 0) + 1
            label = {"all": "all", "train": "signal_to_split", "oos": "oos"}[smp]
            rows.append({"dedupe": dname, "sample": label, **funnel_row(n, filled, rej)})
    return pd.DataFrame(rows).fillna({c: 0 for c in pd.DataFrame(rows).columns if c.startswith("reject_")})


def sell_ratios(trades: pd.DataFrame) -> pd.DataFrame:
    out = []
    t = trades[trades.signal.isin(E.SELL) & trades.status.isin(E.ENTERED)]
    for (u, mode, sig, H), g in t.groupby(["universe", "mode", "signal", "H"]):
        for smp in SAMPLES:
            y = g if smp == "all" else g[g["sample"] == smp]
            v = _num(y.ret).dropna()
            out.append({"universe": u, "mode": mode, "signal": sig, "H": H, "sample": smp, "n": len(v),
                        "下跌比例": _rate(int((v < 0).sum()), len(v)), "上漲比例": _rate(int((v > 0).sum()), len(v)),
                        "price_change_mean": _mean(v), "price_change_median": float(v.median()), "note": SELL_NOTE})
    return pd.DataFrame(out)


def compare_versions(old: pd.DataFrame, new: pd.DataFrame):
    cols = KEY + ["status", "net", "exit_date", "sample", "excess_pool"]
    a, b = (x[cols].astype({"symbol": str, "signal_date_event": str}) for x in (old, new))
    r = a.merge(b, on=KEY, how="outer", suffixes=("_r49", "_r50"), indicator="where", validate="one_to_one")
    both = r["where"] == "both"
    na, nb = _num(r.net_r49), _num(r.net_r50)
    same_net = ((na - nb).abs() <= 1e-9) | (na.isna() & nb.isna())
    r["changed"] = both & ~(same_net & (r.status_r49 == r.status_r50)
                            & (r.exit_date_r49.astype(str) == r.exit_date_r50.astype(str)))
    r["diff_net"] = nb - na
    r["sample"] = r.sample_r50.fillna(r.sample_r49)
    out = []
    for (arm, mode, dd), g in r.groupby(["arm", "mode", "dedupe"]):
        for smp in SAMPLES:
            y = g if smp == "all" else g[g["sample"] == smp]
            c = y[y["where"] == "both"]
            o = c[c.status_r49.isin(P.OBS) & c.status_r50.isin(P.OBS)]
            out.append({"arm": arm, "mode": mode, "dedupe": dd, "sample": smp, "n_common": len(c),
                        "n_r49_only": int((y["where"] == "left_only").sum()),
                        "n_r50_only": int((y["where"] == "right_only").sum()), "n_changed": int(c.changed.sum()),
                        "n_status_changed": int((c.status_r49 != c.status_r50).sum()),
                        "n_net_changed": int((_num(c.diff_net).abs() > 1e-9).sum()), "n_both_observed": len(o),
                        "r49_net_mean": _mean(o.net_r49), "r50_net_mean": _mean(o.net_r50),
                        "diff_net_mean": _mean(o.diff_net),
                        "r49_win": _rate(int((_num(o.net_r49) > 0).sum()), len(o)),
                        "r50_win": _rate(int((_num(o.net_r50) > 0).sum()), len(o)),
                        "r49_excess_pool_mean": _mean(o.excess_pool_r49), "r50_excess_pool_mean": _mean(o.excess_pool_r50)})
    return r, pd.DataFrame(out)


def bound_holding(ev: pd.DataFrame) -> pd.DataFrame:
    """unexitable 沒有實際出場日：holding_days 留空，「持有到資料末日」的界限另欄保存，不併入平均持有日。"""
    out = ev.copy()
    un = out.status == "unexitable"
    out["holding_bound_days"] = np.where(un, _num(out.holding_days), np.nan)
    out.loc[un, "holding_days"] = np.nan
    return out


def ledger_columns(ev: pd.DataFrame, ledger, m) -> pd.DataFrame:
    """含息可核算報酬欄由引擎（r50_ledger）逐筆輸出；引擎無此欄時標 unavailable（不以 0 補）。"""
    out = ev.copy()
    if ledger is None or "ledger_status" not in out.columns:
        out["ledger_status"], out["ledger_net"] = "unavailable", np.nan
    return out


def conclusion(stats: pd.DataFrame) -> dict:
    """樣本外主口徑：同池超額與 TAIEX 超額 CI 下界皆 >0 且 Holm<0.05 才算描述性正超額。"""
    s = stats[(stats.universe == UNIVERSE) & (stats["mode"] == "conservative") & (stats.dedupe == "dedupe60")
              & (stats["sample"] == "oos") & (stats.set.isin(["primary60"]) | stats.arm.str.startswith("wait_H"))]
    s = s[~s.insufficient.astype(bool)]
    s = s[(~s.arm.str.startswith("wait_H")) | (s.set == "same_hold")] if len(s) else s
    passed = []
    if len(s) and "pool_p" in s.columns:
        holm = E.holm(_num(s.pool_p))
        ok = (_num(s.pool_ci_lo) > 0) & (_num(s.taiex_ci_lo) > 0) & (holm < 0.05)
        passed = sorted(s.arm[ok])
    label = ("已查看區間內有描述性正超額，需新樣本驗證（未證實）" if passed else "完成研究／策略有效性未證實")
    return {"label": label, "arms_passing": passed, "arms_tested": sorted(s.arm),
            "new_sample": "無 2026-05-01 之後資料；2024-04~2026-04 已查看"}


def _sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def run(data: str, r49: str, out: str, baseline: str | None = None, signal_lists: dict | None = None,
        r50: str | None = None) -> dict:
    os.makedirs(out, exist_ok=True)
    m, info = load_main(data, r49, r50)
    sigs = signal_lists or {sym: E.signals(s) for sym, s in m.stocks.items()}
    ev = bound_holding(P.build_events(m, sigs))
    rejects = dict(P.build_events.rejects)
    ledger = getattr(m, "events", None)
    ev = ledger_columns(ev, ledger, m)
    stats, diffs = P.arm_stats(ev), P.paired_diffs(ev)
    met = arm_metrics(ev)
    ev.to_csv(os.path.join(out, "paired_events.csv"), index=False)
    stats.to_csv(os.path.join(out, "paired_arm_stats.csv"), index=False)
    diffs.to_csv(os.path.join(out, "paired_diffs.csv"), index=False)
    met.to_csv(os.path.join(out, "events_arm_metrics.csv"), index=False)
    funnel(m, sigs).to_csv(os.path.join(out, "events_funnel.csv"), index=False)

    if signal_lists is None:
        sell = pd.concat([E.trades_for(m, s, {k: v for k, v in sigs[sym].items() if k in E.SELL})
                          for sym, s in m.stocks.items()], ignore_index=True)
        sell_ratios(sell).to_csv(os.path.join(out, "events_sell_ratios.csv"), index=False)

    cmp_info = {"baseline": baseline, "status": "unavailable"}
    if baseline and os.path.isfile(baseline):
        old = pd.read_csv(baseline, dtype={"symbol": str})
        rows, summ = compare_versions(old[old.universe == UNIVERSE], ev)
        rows.to_csv(os.path.join(out, "paired_r49_r50_events.csv"), index=False)
        summ.to_csv(os.path.join(out, "paired_r49_r50_summary.csv"), index=False)
        cmp_info = {"baseline": baseline, "status": "ok", "sha256": _sha(baseline)}

    proto = os.path.join(r50 or os.environ.get("R50_DATA", "/home/claude/r50_data"), "R50_PROTOCOL.md")
    meta = {"groups": info, "event_rejects": rejects, "data_end": str(m.cal[-1].date()), "cost": E.COST,
            "split": str(E.SPLIT.date()), "seed": E.SEED, "n_boot": E.N_BOOT, "block_trading_days": P.BLOCK,
            "conclusion": conclusion(stats), "compare_r49": cmp_info,
            "ledger": "unavailable" if ledger is None else "ok",
            "engine_sha256": _sha(E.__file__), "module_sha256": _sha(__file__),
            "paired_base_sha256": _sha(P.__file__),
            "protocol_sha256": _sha(proto) if os.path.isfile(proto) else None,
            "inputs_sha256": {k: _sha(v) for k, v in m.sources.items()}}
    with open(os.path.join(out, "paired_meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    return meta


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.environ.get("R48_DATA", "/home/claude/r48_data"))
    ap.add_argument("--r49", default=os.environ.get("R49_DATA", "/home/claude/r49_data"))
    ap.add_argument("--out", default=os.environ.get("R50_OUT", "/home/claude/r50_data/results"))
    ap.add_argument("--r50", default=os.environ.get("R50_DATA", "/home/claude/r50_data"))
    ap.add_argument("--baseline")
    a = ap.parse_args()
    warnings.filterwarnings("ignore", message="Mean of empty slice")
    mt = run(a.data, a.r49, a.out, a.baseline or os.path.join(a.r49, "results", "paired_events.csv"), r50=a.r50)
    print(json.dumps({k: mt[k] for k in ("groups", "event_rejects", "data_end", "conclusion", "ledger")}, ensure_ascii=False))
