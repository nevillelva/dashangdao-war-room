# -*- coding: utf-8 -*-
"""【R48】葛蘭碧實測回測結果面板（唯讀：只讀 summary.json；不下單、不寫資料庫、不影響正式策略與風控）。

資料來源：<results 目錄>/summary.json（格式見 R48 CONTRACT）。目錄依序：參數 results_dir →
環境變數 GRANVILLE_RESULTS_DIR → ../r48_data/results。讀不到或欄位缺漏／超出合理範圍一律顯示「尚無實測資料」。
單位：比率欄位預設為小數（0.01＝1%）；若整份檔案有任何 win_rate>1，視為整份以百分比記錄。"""
import json
import math
import os

import pandas as pd

import granville as G

NA = "尚無實測資料"
SMALL_N = 30
SIGNALS = list(G.CODES)
COMBOS = ["B4", "S3", "B4_then_S3", "B4_then_B1"]
HORIZONS = (5, 10, 20)
SAMPLES = {"all": "全部", "train": "樣本內", "oos": "樣本外"}
RATE_KEYS = ("win_rate", "mean_net", "median_net", "bench_excess_mean", "ci95_lo", "ci95_hi", "fill_rate",
             "excess_ci95_lo", "excess_ci95_hi", "fwd_mean", "fwd_median", "down_rate", "mean_net_worst_fill")
LABELS = {**{k: f"{k} {v}" for k, v in G.names().items()},
          "B4_then_S3": "B4_then_S3 反彈後遇下彎季線壓力", "B4_then_B1": "B4_then_B1 反彈後突破季線"}


def results_dir_default():
    return os.environ.get("GRANVILLE_RESULTS_DIR") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "r48_data", "results")


def _num(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        return None
    return float(x)


def load_results(results_dir=None):
    """→ {"meta": dict, "rows": {(universe, signal, horizon, sample): row}} 或 None。"""
    path = os.path.join(results_dir or results_dir_default(), "summary.json")
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        items = raw["rows"]
        if not isinstance(items, list):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    items = [r for r in items if isinstance(r, dict)]
    scale = 100.0 if any((_num(r.get("win_rate")) or 0) > 1 for r in items) else 1.0
    rows = {}
    for r in items:
        try:
            key = (str(r["universe"]), str(r["signal"]), int(r["horizon"]), str(r["sample"]))
        except (KeyError, ValueError, TypeError):
            continue
        n = _num(r.get("n"))
        clean = {"n": int(n) if n is not None and n >= 0 and n == int(n) else None}
        for k in RATE_KEYS:
            v = _num(r.get(k))
            v = None if v is None else v / scale
            unit = k in ("win_rate", "fill_rate", "down_rate")
            lo = 0.0 if unit else -1.5 if k in ("mean_net", "median_net", "mean_net_worst_fill") else -10.0
            hi = 1.0 if unit else 10.0
            clean[k] = v if v is not None and lo <= v <= hi and clean["n"] != 0 else None
        u = _num(r.get("n_unfillable"))
        clean["n_unfillable"] = int(u) if u is not None and u >= 0 else None
        rows[key] = clean
    meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
    return {"meta": meta, "rows": rows} if rows else None


def meta_lines(meta):
    def g(k):
        v = meta.get(k)
        return None if v is None or v == "" else v
    period = f"{g('data_start')} ～ {g('data_end')}" if g("data_start") and g("data_end") else NA
    stocks = (f"上市 {g('symbols_listed')} 檔／上櫃 {g('symbols_otc')} 檔"
              if g("symbols_listed") is not None and g("symbols_otc") is not None else NA)
    c = _num(g("cost"))
    cost = f"{c * 100:.3f}%（來回）" if c is not None and 0 <= c < 0.1 else (str(g("cost")) if g("cost") else NA)
    return [f"資料期間：{period}", f"股票數：{stocks}", f"樣本內外切分日：{g('split_date') or NA}", f"交易成本：{cost}"]


def _pct(v, signed=True):
    return NA if v is None else (f"{v * 100:+.2f}%" if signed else f"{v * 100:.1f}%")


SELL = {"S1", "S2", "S3", "S4", "B4_then_S3"}
SELL_NA = "不適用（賣訊）"


def _ci(r, a, b):
    lo, hi = r.get(a), r.get(b)
    return NA if lo is None or hi is None else f"{_pct(lo)} ～ {_pct(hi)}"


def cells(row, signal):
    """單一列 → 顯示字串；row=None 代表該組合沒有實測資料。賣訊只報「訊號後價格變化」，不給勝率與淨報酬。"""
    r = row or {}
    n, sell = r.get("n"), signal in SELL

    def long_only(k, signed=True):
        return SELL_NA if sell else _pct(r.get(k), signed)

    def sell_only(k, signed=True):
        return _pct(r.get(k), signed) if sell else "—"
    return {"樣本數": NA if n is None else str(n),
            "樣本註記": NA if n is None else "無樣本" if n == 0 else f"樣本不足(<{SMALL_N})" if n < SMALL_N else "",
            "勝率": long_only("win_rate", False),
            "淨報酬均值": long_only("mean_net"), "淨報酬中位數": long_only("median_net"),
            "基準超額均值": _pct(r.get("bench_excess_mean")),
            "超額95%CI": _ci(r, "excess_ci95_lo", "excess_ci95_hi"),
            "淨報酬95%CI": SELL_NA if sell else _ci(r, "ci95_lo", "ci95_hi"),
            "最差成交淨報酬均值": long_only("mean_net_worst_fill"),
            "賣訊後漲跌均值": sell_only("fwd_mean"), "賣訊後漲跌中位數": sell_only("fwd_median"),
            "賣訊後下跌比例": sell_only("down_rate", False),
            "成交率": _pct(r.get("fill_rate"), signed=False),
            "不可成交數": NA if r.get("n_unfillable") is None else str(r["n_unfillable"])}


def signal_table(data, universe, horizon, sample, signals=SIGNALS):
    return pd.DataFrame([{"訊號": LABELS[s], **cells(data["rows"].get((universe, s, horizon, sample)), s)} for s in signals])


def compare_table(data, universe, sample):
    return pd.DataFrame([{"訊號": LABELS[s], "持有日": h, **cells(data["rows"].get((universe, s, h, sample)), s)}
                         for s in COMBOS for h in HORIZONS])


ULABEL = {"all": "全部還原股票", "all_unadjusted": "未還原股票（原始價，另列不混合）"}


def ulabel(x):
    return ULABEL.get(x, x)


def adjust_line(meta):
    a, b = meta.get("n_restored"), meta.get("n_unadjusted")
    if a is None or b is None:
        return f"還原涵蓋：{NA}"
    return f"還原涵蓋：已還原 {a} 檔／未還原 {b} 檔（「全部還原股票」僅含已還原者）"


LONG_COLS = ["樣本數", "樣本註記", "勝率", "淨報酬均值", "淨報酬中位數", "基準超額均值", "超額95%CI",
             "淨報酬95%CI", "最差成交淨報酬均值", "成交率", "不可成交數"]
SELL_COLS = ["樣本數", "樣本註記", "賣訊後漲跌均值", "賣訊後漲跌中位數", "賣訊後下跌比例", "基準超額均值",
             "超額95%CI", "成交率", "不可成交數"]


def show_split(st, df):
    """買訊與賣訊口徑不同，分兩張表顯示，各自只留適用欄位。"""
    sell = df["訊號"].isin([LABELS[s] for s in SELL])
    keys = ["訊號"] + (["持有日"] if "持有日" in df.columns else [])
    for title, part, cols in (("買訊（扣成本淨報酬）", df[~sell], LONG_COLS), ("賣訊（僅訊號後價格變化）", df[sell], SELL_COLS)):
        if len(part):
            st.caption(title)
            st.dataframe(part[keys + cols], hide_index=True, width="stretch")


def universes(data):
    have = {k[0] for k in data["rows"]}
    return [u for u in ("all", "2330", "0050", "all_unadjusted") if u in have] + sorted(have - {"all", "2330", "0050", "all_unadjusted"})


def render_granville_results(st, results_dir=None):
    st.markdown("**葛蘭碧 MA60 實測回測結果（R48）**　`未驗證／探索性`")
    data = load_results(results_dir)
    if data is None:
        st.info(f"{NA}（找不到可讀的 summary.json，或內容不符格式）。")
        return
    st.warning("未驗證／探索性研究結果：尚未經獨立驗證，不構成買賣建議，也未接入正式策略與風控。"
               f"樣本數小於 {SMALL_N} 者標示「樣本不足」。")
    st.markdown("　｜　".join(meta_lines(data["meta"]) + [adjust_line(data["meta"])]))
    us = universes(data)
    c1, c2 = st.columns(2)
    u = c1.selectbox("股票池", us, format_func=ulabel, key="gvr_u")
    h = c2.selectbox("持有交易日", HORIZONS, index=1, key="gvr_h")
    st.markdown(f"**八大法則分項（持有 {h} 日）**")
    for tab, sample in zip(st.tabs([f"分項｜{v}" for v in SAMPLES.values()]), SAMPLES):
        with tab:
            show_split(st, signal_table(data, u, h, sample))
    st.markdown("**B4／S3／組合訊號比較（5／10／20 日）**")
    for tab, sample in zip(st.tabs([f"比較｜{SAMPLES[s]}" for s in ("all", "oos", "train")]), ("all", "oos", "train")):
        with tab:
            show_split(st, compare_table(data, u, sample))
    st.caption("淨報酬＝扣交易成本後；基準超額＝相對回測所用基準；成交率＝訊號中可成交比例。"
               "賣訊（S1～S4、B4_then_S3）只報訊號後價格變化：超額未扣成本，不視為可放空。"
               "同一股票持有期內重複訊號已去重；相鄰訊號日持有期重疊未處理，信賴區間可能偏窄。")
