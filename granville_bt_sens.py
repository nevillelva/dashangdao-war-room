# -*- coding: utf-8 -*-
"""【R46】B4 回測敏感度：異常K線分類、配對基準、排除數比較。（沿用 granville_bt 的成本、進出場與 IS/OOS 定義）

資料品質分類（逐根K線，以「訊號前一日到出場日」的窗口判斷）：
  impossible   ：OHLC 不可能（high < max(open,close) 或 low > min(open,close)）→ 所有模式都排除（來源錯誤）
  legal        ：大幅波動但屬合法來源：(a) 來源當日有除息/分割事件（corp_action=1）；(b) 上市前五個交易日的近似
                 （資料起點之後才出現的股票，前 5 根K線；無上市日資料，屬近似，見限制）
  unexplained  ：大幅波動且非上列合法情形（超過 ±11.5%、或日內振幅超過 25%）

排除模式（窗口內出現任一即整筆排除）：
  r45     ：R45 原規則＝窗口內出現任何大幅波動（含合法者）
  exempt  ：只排除 impossible 與 unexplained，保留合法極端報酬
  strict  ：較嚴格＝impossible 或 窗口內任一日 |報酬|/|開盤跳空| >10.5% 或振幅 >25%（合法與否都排除）

基準條件：
  pooled  ：R45 原做法，同一訊號日所有有報酬的股票等權平均（不套用任何排除）
  matched ：同一訊號日、只納入「在同一排除模式下，該股該事件也會通過」的股票（窗口乾淨、非一字K、無日曆斷層）

條件（B4 門檻 −10/−15/−20，H=5/10/20）：
  A = r45 + pooled（R45 原結果，應與 R45 報告一致）
  B = strict + pooled
  C = strict + matched
  D = exempt + matched（分類排除＋配對基準）
  E = r45 + matched

限制：無交易所官方資料交叉驗證；無上市日資料（上市前五日為近似）；無台灣加權指數資料（未列）；
存活者偏差（資料集內股票）；樣本內（≤2024-03-31）樣本數為 0。
"""
from __future__ import annotations

import json
import os
import re
from typing import Dict, List

import numpy as np
import pandas as pd

import granville as G
import granville_bt as B

COST = B.COST
SPLIT = B.SPLIT
BIG = B.ANOM_MOVE            # 11.5%
STRICT = 0.105               # 10.5%（嚴格模式）
RANGE = B.ANOM_RANGE         # 25%
GAP_DAYS = 10
LISTING_BARS = 5
LISTING_SLACK = 10           # 資料起點後 10 日以上才出現 → 視為可能於樣本期間上市
HORIZONS = (5, 10, 20)
THRS = (-10.0, -15.0, -20.0)
MODES = ("r45", "exempt", "strict")
CONDITIONS = [("A", "r45", "pooled"), ("B", "strict", "pooled"), ("C", "strict", "matched"),
              ("D", "exempt", "matched"), ("E", "r45", "matched")]


def flags(d: pd.DataFrame, data_start: pd.Timestamp) -> dict:
    """逐根K線旗標（bool 陣列，長度 = len(d)）。只用當根與前一根資料（無未來函數）。"""
    o, h, l, c = (d[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    n = len(d)
    pc = np.r_[np.nan, c[:-1]]
    with np.errstate(invalid="ignore", divide="ignore"):
        ret = c / pc - 1
        og = o / pc - 1
        rng = h / l - 1
    impossible = (h < np.maximum(o, c) - 1e-9) | (l > np.minimum(o, c) + 1e-9)
    ca = d["corp_action"].to_numpy(int) if "corp_action" in d.columns else np.zeros(n, int)
    listed_in_sample = (d.index[0] - data_start).days > LISTING_SLACK
    listing = (np.arange(n) < LISTING_BARS) & listed_in_sample
    big = (np.abs(ret) > BIG) | (np.abs(og) > BIG) | (rng > RANGE)
    strict_big = (np.abs(ret) > STRICT) | (np.abs(og) > STRICT) | (rng > RANGE)
    legal = ((ca == 1) | listing) & big
    unexplained = big & ~legal
    gap = np.r_[False, np.diff(d.index.values).astype("timedelta64[D]").astype(int) > GAP_DAYS]
    one = (o == h) & (h == l) & (l == c)
    bad = {"r45": big, "exempt": impossible | unexplained, "strict": impossible | strict_big}
    return {"ret": ret, "bad": bad, "gap": gap, "one": one, "legal_big": legal,
            "unexplained_big": unexplained, "impossible": impossible, "big": big, "n": n}


def per_stock(d: pd.DataFrame, data_start: pd.Timestamp) -> dict:
    """對每個 H 回傳：事件報酬、窗口旗標（依模式）、一字K、日曆斷層（皆已對齊到訊號日 t）。"""
    f = flags(d, data_start)
    o, h, l, c = (d[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    n = f["n"]
    out: Dict[int, dict] = {"n": n, "H": {}, "legal_big": int(f["legal_big"].sum()),
                            "unexplained_big": int(f["unexplained_big"].sum()), "impossible": int(f["impossible"].sum()),
                            "big": int(f["big"].sum())}
    one_next = pd.Series(f["one"]).shift(-1, fill_value=False).to_numpy(bool)
    gap_roll_src = pd.Series(f["gap"].astype(float))
    for H in HORIZONS:
        exitc = pd.Series(c).shift(-H).to_numpy()
        entry = pd.Series(o).shift(-1).to_numpy()
        with np.errstate(invalid="ignore", divide="ignore"):
            ret = exitc / entry - 1
        gapT = gap_roll_src.rolling(H, min_periods=H).max().shift(-H, fill_value=1.0).to_numpy() > 0
        badT = {}
        for m in MODES:
            src = pd.Series(f["bad"][m].astype(float))
            # min_periods=1：資料起點附近的窗口取可得部分（不可把 NaN 當成乾淨）
            badT[m] = src.rolling(H + 2, min_periods=1).max().shift(-H, fill_value=1.0).to_numpy() > 0
        out["H"][H] = {"ret": ret, "entry": entry, "badT": badT, "oneT": one_next, "gapT": gapT,
                       "low": l, "high": h, "n": n}
    return out


def build_store(clean: Dict[str, pd.DataFrame], data_start: pd.Timestamp) -> Dict[str, dict]:
    return {s: per_stock(d, data_start) for s, d in clean.items()}


def _ok_mask(st: dict, H: int, mode: str) -> np.ndarray:
    s = st["H"][H]
    return (~s["badT"][mode]) & (~s["oneT"]) & (~s["gapT"]) & np.isfinite(s["ret"])


def benchmarks(store: Dict[str, dict]) -> dict:
    """{H: {"pooled": Series, "matched": {mode: Series}, "n_pooled": Series, "n_matched": {mode: Series}}}"""
    out = {}
    for H in HORIZONS:
        cols, okc = {}, {m: {} for m in MODES}
        for s, st in store.items():
            idx = st["H"][H]
            cols[s] = pd.Series(idx["ret"], index=_dates[s])
            for m in MODES:
                okc[m][s] = pd.Series(_ok_mask(st, H, m), index=_dates[s])
        R = pd.DataFrame(cols)
        pooled = R.mean(axis=1)
        n_pooled = R.notna().sum(axis=1)
        matched, n_matched = {}, {}
        for m in MODES:
            O = pd.DataFrame(okc[m]).reindex(R.index, fill_value=False).astype(bool)
            RM = R.where(O)
            matched[m] = RM.mean(axis=1)
            n_matched[m] = O.sum(axis=1)
        out[H] = {"pooled": pooled, "n_pooled": n_pooled, "matched": matched, "n_matched": n_matched}
    return out


_dates: Dict[str, pd.DatetimeIndex] = {}


def b4_signals(clean: Dict[str, pd.DataFrame], thr: float) -> Dict[str, List[tuple]]:
    cfg = G.cfg_with(b4_dev_pct=thr)
    res = {}
    for s, d in clean.items():
        sigs = G.detect_signals(d, cfg, codes=["B4"])
        if not sigs:
            continue
        pos = {ts: i for i, ts in enumerate(d.index)}
        res[s] = [(pos[pd.Timestamp(x["date"])], x["date"]) for x in sigs]
    return res


def events(store, sigs, H, mode, bench):
    rows = []
    excl = {"dedupe": 0, "anomaly": 0, "one_price": 0, "calendar_gap": 0}
    for sym, lst in sigs.items():
        st = store[sym]["H"][H]
        last_end = -1
        for ti, dt in lst:
            if ti + H >= store[sym]["n"]:
                continue
            if last_end >= ti:
                excl["dedupe"] += 1; continue
            if st["badT"][mode][ti]:
                excl["anomaly"] += 1; continue
            if st["oneT"][ti]:
                excl["one_price"] += 1; continue
            if st["gapT"][ti]:
                excl["calendar_gap"] += 1; continue
            entry = st["entry"][ti]
            ret = st["ret"][ti]
            mae_long = np.nanmin(st["low"][ti + 1:ti + H + 1]) / entry - 1
            mae_short = np.nanmax(st["high"][ti + 1:ti + H + 1]) / entry - 1
            ts = pd.Timestamp(dt)
            rows.append({"symbol": sym, "date": dt, "H": H, "mode": mode, "ret": float(ret),
                         "mae_long": float(mae_long), "mae_short": float(mae_short),
                         "bench_pooled": float(bench["pooled"].get(ts, np.nan)),
                         "bench_matched": float(bench["matched"][mode].get(ts, np.nan)),
                         "n_bench_matched": int(bench["n_matched"][mode].get(ts, 0)),
                         "n_bench_pooled": int(bench["n_pooled"].get(ts, 0))})
            last_end = ti + H
    return pd.DataFrame(rows), excl


def stats(ev: pd.DataFrame, bench_col: str) -> dict:
    if ev.empty:
        return {"n": 0}
    net = ev["ret"] - COST
    ex = (ev["ret"] - ev[bench_col] - COST).dropna()
    return {"n": int(len(ev)), "win_rate": float((net > 0).mean()), "mean_net": float(net.mean()),
            "median_net": float(net.median()), "excess_n": int(len(ex)),
            "excess_mean": float(ex.mean()) if len(ex) else None,
            "excess_win": float((ex > 0).mean()) if len(ex) else None,
            "mae_mean": float(ev["mae_long"].mean()), "mae_worst": float(ev["mae_long"].min()),
            "n_IS": int((pd.to_datetime(ev["date"]) <= SPLIT).sum()),
            "n_OOS": int((pd.to_datetime(ev["date"]) > SPLIT).sum()),
            "bench_cov_mean": float(ev[bench_col.replace("bench_", "n_bench_")].mean()) if bench_col.startswith("bench") else None,
            "bench_cov_min": int(ev[bench_col.replace("bench_", "n_bench_")].min()) if bench_col.startswith("bench") else None,
            "events_bench_lt20": int((ev[bench_col.replace("bench_", "n_bench_")] < 20).sum()) if bench_col.startswith("bench") else None}


def run_sensitivity(frames: Dict[str, pd.DataFrame], out_dir: str, only_4digit: bool = True) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    if only_4digit:
        frames = {s: d for s, d in frames.items() if re.fullmatch(r"\d{4}", str(s))}
    clean, gaps = B.prepare(frames)
    if not clean:
        raise SystemExit("沒有可用資料（需要 4 碼普通股日K）")
    data_start = min(d.index[0] for d in clean.values())
    _dates.clear(); _dates.update({s: d.index for s, d in clean.items()})
    store = build_store(clean, data_start)
    bench = benchmarks(store)
    rows, all_events, excl_tab = [], [], {}
    for thr in THRS:
        sigs = b4_signals(clean, thr)
        for H in HORIZONS:
            for mode in MODES:
                ev, excl = events(store, sigs, H, mode, bench[H])
                excl_tab[f"{thr}|{H}|{mode}"] = excl
                if not ev.empty:
                    ev = ev.assign(threshold=thr)
                    all_events.append(ev)
                for cid, cmode, ckind in CONDITIONS:
                    if cmode != mode:
                        continue
                    evc = ev
                    col = "bench_pooled" if ckind == "pooled" else "bench_matched"
                    rows.append({"condition": cid, "threshold": thr, "H": H, "mode": mode, "bench": ckind,
                                 "excluded": excl, **stats(evc, col)})
    ev_all = pd.concat(all_events, ignore_index=True) if all_events else pd.DataFrame()
    cov = {"r45": {"legal_big_bars": sum(store[s]["legal_big"] for s in store),
                   "unexplained_big_bars": sum(store[s]["unexplained_big"] for s in store),
                   "impossible_bars": sum(store[s]["impossible"] for s in store),
                   "big_bars": sum(store[s]["big"] for s in store)}}
    meta = {"stocks": len(clean), "gap_list": gaps, "data_start": str(data_start.date()),
            "first": str(min(d.index[0] for d in clean.values()).date()),
            "last": str(max(d.index[-1] for d in clean.values()).date()),
            "bars_total": int(sum(len(d) for d in clean.values())), "coverage": cov,
            "split": str(SPLIT.date()), "cost": COST, "rules": {"big": BIG, "strict": STRICT, "range": RANGE,
            "gap_days": GAP_DAYS, "listing_bars": LISTING_BARS, "listing_slack": LISTING_SLACK}}
    res = {"meta": meta, "rows": rows, "exclusions": excl_tab}
    with open(os.path.join(out_dir, "granville_bt_sens_summary.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1, default=float)
    ev_all.to_csv(os.path.join(out_dir, "granville_bt_sens_events.csv"), index=False)
    with open(os.path.join(out_dir, "granville_bt_sens_report.md"), "w", encoding="utf-8") as f:
        f.write(render(res))
    return res


def _p(v):
    return "—" if v is None or (isinstance(v, float) and v != v) else f"{v*100:+.2f}%"


def render(res: dict) -> str:
    m = res["meta"]
    L = ["# R46 B4 回測敏感度報告（真實資料，探索性）", "",
         f"- 資料池：{m['stocks']} 檔四碼普通股；期間 {m['first']} ~ {m['last']}；資料起點 {m['data_start']}。",
         f"- 樣本內（≤{m['split']}）事件數：見表內 n_IS，預期為 0；**不得稱為樣本內外驗證。**",
         f"- 成本 {COST:.3%}（來回）；進場＝訊號隔日開盤；出場＝第 H 根收盤；超額＝方向報酬−基準−成本。",
         "- 基準：pooled＝R45 原做法（同日全部有報酬股票等權）；matched＝同日、同排除模式下也通過的股票等權。",
         "- 無台灣加權指數資料，未列；無交易所官方資料交叉驗證；存活者偏差；上市前五日為近似（無上市日資料）。", "",
         "## 一、B4 三套（五組）條件比較：門檻 −15%，H=10", ""]
    def pick(c, thr, H):
        return next(r for r in res["rows"] if r["condition"] == c and r["threshold"] == thr and r["H"] == H)
    L += ["| 條件 | 排除模式 | 基準 | n | 扣成本勝率 | 淨平均 | 淨中位數 | 超額平均 | 超額勝率 | 平均不利 | 最差不利 | 基準檔數均值(最小) | 基準<20檔事件 |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for cid, mode, bk in [(c[0], c[1], c[2]) for c in CONDITIONS]:
        r = pick(cid, -15.0, 10)
        cov = f"{r['bench_cov_mean']:.0f}（{r['bench_cov_min']}）" if r.get("bench_cov_mean") is not None else "—"
        L.append(f"| {cid} | {mode} | {bk} | {r['n']} | {_p(r.get('win_rate'))} | {_p(r.get('mean_net'))} | {_p(r.get('median_net'))} | "
                 f"{_p(r.get('excess_mean'))} | {_p(r.get('excess_win'))} | {_p(r.get('mae_mean'))} | {_p(r.get('mae_worst'))} | {cov} | {r.get('events_bench_lt20')} |")
    L += ["", "## 二、完整敏感度（全部門檻 × H × 條件）", "",
          "| 條件 | 門檻 | H | 排除模式 | 基準 | n | 扣成本勝率 | 淨平均 | 淨中位數 | 超額平均 | 超額勝率 | 平均不利 | 最差不利 | n_IS | n_OOS |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in res["rows"]:
        L.append(f"| {r['condition']} | {r['threshold']} | {r['H']} | {r['mode']} | {r['bench']} | {r['n']} | {_p(r.get('win_rate'))} | "
                 f"{_p(r.get('mean_net'))} | {_p(r.get('median_net'))} | {_p(r.get('excess_mean'))} | {_p(r.get('excess_win'))} | "
                 f"{_p(r.get('mae_mean'))} | {_p(r.get('mae_worst'))} | {r.get('n_IS', 0)} | {r.get('n_OOS', 0)} |")
    L += ["", "## 三、排除數（事件計次；每組 門檻×H×模式）", "",
          "| 門檻 | H | 模式 | 重複持有期 | 窗口異常 | 一字K | 日曆斷層 |", "|---|---|---|---|---|---|---|"]
    for k, e in res["exclusions"].items():
        t, h, mo = k.split("|")
        L.append(f"| {t} | {h} | {mo} | {e['dedupe']} | {e['anomaly']} | {e['one_price']} | {e['calendar_gap']} |")
    cv = m["coverage"]["r45"]
    L += ["", "## 四、K線分類（全資料池，逐根）", "",
          f"- 大幅波動（|報酬|或|跳空|>11.5%，或振幅>25%）：{cv['big_bars']} 根",
          f"- 其中屬合法情形（除權息/分割當日，或上市前五根近似）：{cv['legal_big_bars']} 根",
          f"- 無法解釋（非上列情形）：{cv['unexplained_big_bars']} 根",
          f"- OHLC 不可能（high<max(o,c) 或 low>min(o,c)）：{cv['impossible_bars']} 根", "",
          "## 五、資料缺口", ""]
    L += [f"- {g['symbol']}：{g['reason']}" for g in m["gap_list"]] or ["- 無"]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    import argparse, sys
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", required=True); ap.add_argument("--out", required=True)
    a = ap.parse_args()
    fr = B.load_dir(a.data_dir)
    r = run_sensitivity(fr, a.out)
    print(json.dumps({"stocks": r["meta"]["stocks"], "rows": len(r["rows"])}, ensure_ascii=False))
