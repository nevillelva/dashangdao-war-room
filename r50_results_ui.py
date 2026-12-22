# -*- coding: utf-8 -*-
"""【R50】研究收尾面板（唯讀：只讀本機結果檔；不下單、不寫資料庫、不影響正式策略與風控）。

目錄：參數 → 環境變數 R50_DATA／R49_DATA → ../r50_data、../r49_data。
讀不到或欄位缺漏一律顯示「尚無實測資料」，不以 0 補。比率一律視為小數（0.01＝1%）。
本面板只陳列檔案內的數字；唯一的結論字串取自 paired_meta.json（事前寫死的判定規則）。"""
import functools
import os

import pandas as pd

import r49_results_ui as U

NA = U.NA
NEW_SAMPLE_FROM = "2026-05-01"
SAMPLES = {"all": "全部", "train": "樣本內", "oos": "樣本外（已使用）"}
ENTERED = ("filled", "deferred", "unexitable")
BINS = (("1–5", 1, 5), ("6–10", 6, 10), ("11–20", 11, 20), ("21–40", 21, 40), ("41–59", 41, 59), ("60 以上", 60, 10**6))
ARMS = {**{f"direct_H{h}": f"B4 固定持有 {h} 日" for h in (5, 10, 20, 60)}, "s3": "B4→S3 出場（最長 60 日）",
        "wait_sw": "B4→等 B1（同 60 日窗）", **{f"wait_H{h}": f"B4→等 B1 再持有 {h} 日" for h in (5, 10, 20, 60)}}
STATUS = {"filled": "filled（如期成交）", "deferred": "deferred（順延成交）", "unexitable": "unexitable（不可退出）",
          "unfill_limit_up": "unfill_limit_up（漲停買不到）", "unfill_suspended": "unfill_suspended（停牌/缺日）",
          "unfill_limit_unknown": "unfill_limit_unknown（限價證據不足）"}
NOTES = {
    "sell": "賣訊只陳列訊號後價格「下跌比例／上漲比例」與平均價格變化：非放空收益、未扣成本、不含借券與放空限制。",
    "ledger": "「連續價格近似」＝還原價推得的報酬；「可核算含息」＝逐筆以公司行動現金／股數入帳（資料全為官方證據者）。"
              "無法核算的筆數不以 0 補，也不併入含息均值；兩者均值的樣本不同時，請看「同批價格均值」。",
    "value": "「估值標記」＝出場日（不可退出者用最後估值日）的市值比較；「可成交」＝同池同儕也套用相同可賣／順延規則。"
             "不可退出筆數以最後收盤估值，另列 −100% 最壞情況。",
    "sample": "樣本外（訊號日 > 2024-03-31）的 2024-04～2026-04 在前幾輪已被查看，不是新的獨立證據。"
              "真正新樣本須為 2026-05-01 之後的合法資料。",
    "paired": "事件＝B4 訊號。同一批事件比較不同出場；「等 B1」沒等到者為現金（報酬 0）。持有日分布只取窗口完整落在資料內的事件。",
}


def dirs(r50_dir=None, r49_dir=None):
    here = os.path.dirname(os.path.abspath(__file__))
    return (r50_dir or os.environ.get("R50_DATA") or os.path.join(here, "..", "r50_data"),
            r49_dir or os.environ.get("R49_DATA") or os.path.join(here, "..", "r49_data"))


@functools.lru_cache(maxsize=4)
def _trades(path, mtime):
    keep = {"universe", "mode", "symbol", "signal", "H", "signal_date", "status"}
    return U.read_csv(path, usecols=lambda c: c in keep)


def read_trades(path):
    try:
        return _trades(path, os.path.getmtime(path))
    except OSError:
        return pd.DataFrame()


def load(r50_dir=None, r49_dir=None):
    r50, r49 = dirs(r50_dir, r49_dir)
    res, act = os.path.join(r50, "results"), os.path.join(r50, "actions")
    s = U.read_json(os.path.join(res, "summary.json"))
    d = {"r50": r50, "r49": r49, "meta": s.get("meta") if isinstance(s.get("meta"), dict) else {},
         "rows": U._key_rows(s, ("universe", "mode", "signal", "horizon", "sample")),
         "audit": U.read_json(os.path.join(act, "summary_a.json")),
         "unavailable": U.read_csv(os.path.join(act, "unavailable.csv")),
         "trades50": os.path.join(res, "trades.csv"), "trades49": os.path.join(r49, "results", "trades.csv"),
         "paired_meta": U.read_json(os.path.join(res, "paired_meta.json"))}
    for key, name in (("exec", "exec_compare_r49_r50.csv"), ("unexit", "unexitable.csv"), ("events", "paired_events.csv"),
                      ("arms", "events_arm_metrics.csv"), ("funnel", "events_funnel.csv"),
                      ("sell", "events_sell_ratios.csv"), ("versions", "paired_r49_r50_summary.csv"),
                      ("diffs", "paired_diffs.csv")):
        d[key] = U.read_csv(os.path.join(res, name), low_memory=False)
    return d


def has_any(d):
    return bool(d["rows"]) or not d["arms"].empty or bool(d["audit"])


def conclusion(d):
    c = d["paired_meta"].get("conclusion")
    return str(c.get("label")) if isinstance(c, dict) and c.get("label") else NA


def _has(df, *cols):
    return not df.empty and set(cols) <= set(df.columns)


def _days(v):
    v = U.num(v, 0, 1e4)
    return NA if v is None else f"{v:.1f}"


def _small(n, flag=None):
    if str(flag).lower() == "true" and (U.count(n) or 0) >= U.SMALL_N:
        return U.SMALL + "（時間區塊不足）"
    return U.note(n)


# ---------- 資料可信度／樣本 ----------
def trust_table(d):
    a = d["audit"]
    total, main, bad = (U.count(a.get(k)) for k in ("raw_symbols", "main_pool", "unavailable"))
    if not total or main is None or bad is None:
        return pd.DataFrame()
    ov = a.get("official_valid") or {}
    rows = [("行情股票總數", str(total)), ("可信還原檔數", f"{main}（{main / total * 100:.1f}%）"),
            ("不可用檔數", f"{bad}（{bad / total * 100:.1f}%）"), ("本輪新增還原檔數", U.cnt(a.get("newly_restored"))),
            ("上市官方公司行動表通過驗證", str(ov.get("TWSE", NA))), ("上櫃官方公司行動表通過驗證", str(ov.get("TPEx", NA))),
            ("資料隔離股票數", U.cnt(a.get("quarantined_symbols")))]
    return pd.DataFrame(rows, columns=["項目", "數值"])


def sample_table(d):
    t = read_trades(d["trades50"])
    if not _has(t, "universe", "signal_date"):
        return pd.DataFrame()
    t = t[t.universe.astype(str) == "all"]
    t = t.drop_duplicates([c for c in ("symbol", "signal", "signal_date") if c in t.columns])
    day = t.signal_date.astype(str)
    split = str(d["meta"].get("split_date") or U.SPLIT)
    parts = [("樣本內（訊號日 ≤ %s）" % split, int((day <= split).sum()), "參數沿用前輪"),
             ("樣本外（已使用）", int(((day > split) & (day < NEW_SAMPLE_FROM)).sum()), "前幾輪已查看，非獨立證據"),
             (f"真正新樣本（訊號日 ≥ {NEW_SAMPLE_FROM}）", int((day >= NEW_SAMPLE_FROM).sum()), "")]
    return pd.DataFrame([{"樣本": a, "不重複訊號數": str(n) if n or i < 2 else "0（尚無）", "說明": c}
                         for i, (a, n, c) in enumerate(parts)])


# ---------- R49 → R50 ----------
def status_table(d, mode):
    """同為主池（universe=all）的成交狀態筆數。"""
    counts = []
    for key in ("trades49", "trades50"):
        t = read_trades(d[key])
        if not _has(t, "universe", "mode", "status"):
            return pd.DataFrame()
        counts.append(t[(t.universe.astype(str) == "all") & (t["mode"] == mode)].status.value_counts())
    a, b = counts
    keys = [k for k in STATUS if k in a.index or k in b.index or k == "unexitable"]
    keys += sorted((set(a.index) | set(b.index)) - set(STATUS))
    return pd.DataFrame([{"成交狀態": STATUS.get(k, k), "R49": str(int(a.get(k, 0))), "R50": str(int(b.get(k, 0))),
                          "差": f"{int(b.get(k, 0)) - int(a.get(k, 0)):+d}"} for k in keys])


def exec_table(d, mode, h, sample):
    x = d["exec"]
    if not _has(x, "mode", "signal", "H", "sample", "metric", "r49_n", "r50_n"):
        return pd.DataFrame()
    x = x[(x["mode"] == mode) & (x.H == h) & (x["sample"] == sample)]
    out = []
    for r in x.to_dict("records"):
        sell = r["metric"] != "net"
        out.append({"訊號": U.LABELS.get(r["signal"], r["signal"]), "口徑": "訊號後價格變化" if sell else "淨報酬",
                    "R49 n": U.cnt(r["r49_n"]), "R50 n": U.cnt(r["r50_n"]),
                    "樣本註記": U.note(min(r["r49_n"], r["r50_n"])),
                    "出場或報酬有變": U.cnt(r.get("n_exit_or_ret_changed")),
                    "R49 均值": U.pct(r.get("r49_mean")), "R50 均值": U.pct(r.get("r50_mean")),
                    "均值差(R50−R49)": U.pct(r.get("diff_mean")),
                    "R49 勝率": "—" if sell else U.rate(r.get("r49_win")),
                    "R50 勝率": "—" if sell else U.rate(r.get("r50_win")),
                    "R49 同池超額(估值標記)": U.pct(r.get("r49_excess_pool_mark")),
                    "R50 同池超額(可成交)": U.pct(r.get("r50_excess_pool_exec"))})
    return pd.DataFrame(out)


def version_table(d, mode, dedupe, sample):
    x = d["versions"]
    if not _has(x, "arm", "mode", "dedupe", "sample", "n_common"):
        return pd.DataFrame()
    x = x[(x["mode"] == mode) & (x.dedupe == dedupe) & (x["sample"] == sample)]
    order = list(ARMS)
    return pd.DataFrame([{"出場方式": ARMS.get(r["arm"], r["arm"]), "兩版共同事件": U.cnt(r["n_common"]),
                          "樣本註記": U.note(r.get("n_both_observed", r["n_common"])),
                          "事件有變動": U.cnt(r.get("n_changed")), "R49 淨均值": U.pct(r.get("r49_net_mean")),
                          "R50 淨均值": U.pct(r.get("r50_net_mean")),
                          "淨均值差(R50−R49)": U.pct(r.get("diff_net_mean")),
                          "R49 勝率": U.rate(r.get("r49_win")), "R50 勝率": U.rate(r.get("r50_win")),
                          "R49 同池超額": U.pct(r.get("r49_excess_pool_mean")),
                          "R50 同池超額(可成交)": U.pct(r.get("r50_excess_pool_mean"))}
                         for r in sorted(x.to_dict("records"),
                                         key=lambda r: order.index(r["arm"]) if r["arm"] in order else 99)])


def unexit_table(d):
    x = d["unexit"]
    if not _has(x, "symbol", "mode", "signal", "H", "r50_status"):
        return pd.DataFrame()
    cols = {"symbol": "代號", "mode": "口徑", "signal": "訊號", "H": "持有", "signal_date": "訊號日",
            "in_main_pool": "在主池", "note": "備註", "r49_exit_date": "R49 記的出場日",
            "r49_exit_before_planned": "R49 出場日早於計畫日", "r50_status": "R50 狀態", "last_mark_date": "最後有價日",
            "actual_exit_date": "實際出場日", "settlement_status": "下市結算", "net_mark_estimate": "淨估值",
            "net_worst": "最壞"}
    out = x[[c for c in cols if c in x.columns]].copy()
    for c in ("net_mark_estimate", "net_worst"):
        if c in out.columns:
            out[c] = out[c].map(U.pct)
    return out.astype(object).where(out.notna(), "—").astype(str).rename(columns=cols)


def change_counts(d):
    """(固定持有交易出場或報酬改變筆數, B4 事件臂改變列數)；口徑分開。缺檔回 None。"""
    x, v, a, b = d["exec"], d["versions"], None, None
    if _has(x, "mode", "sample", "n_exit_or_ret_changed"):
        a = x[x["sample"] == "all"].groupby("mode").n_exit_or_ret_changed.sum().astype(int).to_dict()
    if _has(v, "mode", "dedupe", "sample", "n_changed"):
        b = v[(v["sample"] == "all") & (v.dedupe == "dedupe60")].groupby("mode").n_changed.sum().astype(int).to_dict()
    return a, b


def change_table(d):
    """R50 成交／帳務模型實際動到多少（全部由結果檔讀出）。"""
    m, rows = d["meta"], []
    a, b = change_counts(d)
    for mode in U.MODES:
        if a is not None:
            rows.append((f"八訊號固定持有：出場或報酬改變筆數｜{mode}", U.cnt(a.get(mode, 0))))
        if b is not None:
            rows.append((f"B4 事件各出場方式：改變列數（60 日去重）｜{mode}", U.cnt(b.get(mode, 0))))
    le = m.get("limit_evidence") if isinstance(m.get("limit_evidence"), dict) else {}
    src = le.get("bar_limit_source") or {}
    for label, v in (("漲跌停取自官方限價的 K 線根數", le.get("official_limit_bars")),
                     ("其中與 R49 推算不同的根數", le.get("official_bars_limit_differs_from_r49")),
                     ("新上市前 5 日無漲跌幅 K 線根數", src.get("ipo_no_limit")),
                     ("限價證據不足(unknown)K 線根數", src.get("unknown"))):
        if v is not None:
            rows.append((label, U.cnt(v)))
    for mode, c in (m.get("ledger_status_counts") or {}).items():
        rows.append((f"含息帳：可核算(官方)／含鏡像／無法核算｜{mode}",
                     "／".join(U.cnt(c.get(k, 0)) for k in ("ok", "ok_mirror", "unknown"))))
    return pd.DataFrame(rows, columns=["項目", "數值"])


# ---------- 訊號主表 ----------
def _signal_rows(d, universe, mode, h, sample, sell=False):
    for s in U.SIGNALS:
        if (s in U.SELL) == sell:
            r = d["rows"].get((universe, mode, s, h, sample))
            if r:
                yield {"訊號": U.LABELS[s], "樣本數": U.cnt(r.get("n")), "樣本註記": U.note(r.get("n"))}, r


def fill_table(d, mode, h, sample, universe="all"):
    return pd.DataFrame([{**base, "進場成交率": U.rate(r.get("fill_rate")), "買不到": U.cnt(r.get("n_unfillable")),
                          "順延出場": U.cnt(r.get("n_deferred")), "不可退出": U.cnt(r.get("n_unexitable")),
                          "平均持有交易日": _days(r.get("mean_holding_days")),
                          "勝率": U.rate(r.get("win_rate")), "淨均值": U.pct(r.get("mean_net"))}
                         for base, r in _signal_rows(d, universe, mode, h, sample)])


def ledger_table(d, mode, h, sample, universe="all"):
    return pd.DataFrame([{**base, "連續價格近似淨均值": U.pct(r.get("mean_net")),
                          "可核算筆數(官方)": U.cnt(r.get("n_ledger_ok")),
                          "可核算(含鏡像證據)": U.cnt(r.get("n_ledger_ok_mirror")),
                          "無法核算筆數": U.cnt(r.get("n_ledger_unknown")),
                          "可核算含息淨均值": U.pct(r.get("ledger_mean")),
                          "同批價格均值": U.pct(r.get("price_mean_on_ledger_ok")),
                          "含鏡像含息淨均值(敏感度)": U.pct(r.get("ledger_mean_incl_mirror"))}
                         for base, r in _signal_rows(d, universe, mode, h, sample)])


def valuation_table(d, mode, h, sample, universe="all"):
    return pd.DataFrame([{**base, "淨均值（估值）": U.pct(r.get("mean_net")),
                          "淨均值（不可退出以−100%）": U.pct(r.get("mean_net_unexit_worst")),
                          "同池超額（估值標記）": U.pct(r.get("excess_pool_mark_mean")),
                          "同池超額（可成交）": U.pct(r.get("excess_pool_mean")),
                          "同池超額（同儕最壞）": U.pct(r.get("excess_pool_worst_mean")),
                          "可成交超額95%CI": U.ci(r.get("pool_block_ci_lo"), r.get("pool_block_ci_hi")),
                          "超額p(Holm)": U.pval(r.get("pool_block_p_holm"))}
                         for base, r in _signal_rows(d, universe, mode, h, sample)])


def sell_table(d, mode, h, sample):
    x = d["sell"]
    if not _has(x, "mode", "signal", "H", "sample", "n", "下跌比例", "上漲比例"):
        return pd.DataFrame()
    x = x[(x["mode"] == mode) & (x.H == h) & (x["sample"] == sample)]
    return pd.DataFrame([{"賣訊": U.LABELS.get(r["signal"], r["signal"]), "樣本數": U.cnt(r["n"]),
                          "樣本註記": U.note(r["n"]), "下跌比例": U.rate(r["下跌比例"]), "上漲比例": U.rate(r["上漲比例"]),
                          "價格變化均值": U.pct(r.get("price_change_mean")),
                          "價格變化中位數": U.pct(r.get("price_change_median"))} for r in x.to_dict("records")])


# ---------- B4 事件：出場方式 ----------
def arm_table(d, mode, dedupe, sample):
    x = d["arms"]
    if not _has(x, "arm", "mode", "dedupe", "sample", "n_observed"):
        return pd.DataFrame()
    x = x[(x["mode"] == mode) & (x.dedupe == dedupe) & (x["sample"] == sample)]
    order = list(ARMS)
    return pd.DataFrame([{"出場方式": ARMS.get(r["arm"], r["arm"]), "事件 n": U.cnt(r["n_observed"]),
                          "樣本註記": _small(r["n_observed"], r.get("insufficient")),
                          "實際入場": U.cnt(r.get("n_traded")), "現金": U.cnt(r.get("n_cash")),
                          "順延": U.cnt(r.get("n_deferred")), "不可退出": U.cnt(r.get("n_unexitable")),
                          "持有日均值": _days(r.get("holding_mean")), "持有日中位數": _days(r.get("holding_median")),
                          "勝率": U.rate(r.get("win_rate")), "淨均值": U.pct(r.get("net_mean")),
                          "淨中位數": U.pct(r.get("net_median")),
                          "同池超額(估值標記)": U.pct(r.get("excess_pool_mtm_mean")),
                          "同池超額(可成交)": U.pct(r.get("excess_pool_exec_mean")),
                          "TAIEX超額": U.pct(r.get("excess_taiex_mean")),
                          "可核算含息筆數": U.cnt(r.get("ledger_n")), "含息淨均值": U.pct(r.get("ledger_net_mean")),
                          "同批價格淨均值": U.pct(r.get("ledger_price_net_same_rows"))}
                         for r in sorted(x.to_dict("records"),
                                         key=lambda r: order.index(r["arm"]) if r["arm"] in order else 99)])


def _s3(d, mode, dedupe, sample):
    x = d["events"]
    if not _has(x, "arm", "mode", "dedupe", "sample", "status", "holding_days", "p60_in_data"):
        return pd.DataFrame()
    m = (x.arm == "s3") & (x["mode"] == mode) & (x.dedupe == dedupe) & (x.p60_in_data.astype(str) == "True")
    if sample != "all":
        m &= x["sample"] == sample
    return x[m & x.status.isin(("filled", "deferred"))]


def holding_dist(d, mode, dedupe, sample):
    x = _s3(d, mode, dedupe, sample)
    if x.empty:
        return pd.DataFrame()
    h = pd.to_numeric(x.holding_days, errors="coerce").dropna()
    n = len(h)
    return pd.DataFrame([{"持有交易日": lab, "筆數": str(int(((h >= lo) & (h <= hi)).sum())),
                          "占比": U.rate(((h >= lo) & (h <= hi)).sum() / n if n else None)} for lab, lo, hi in BINS])


def holding_note(d, mode, dedupe, sample):
    x = _s3(d, mode, dedupe, sample)
    if x.empty:
        return NA
    h = pd.to_numeric(x.holding_days, errors="coerce").dropna()
    trig = int((x.triggered.astype(str) == "True").sum()) if "triggered" in x.columns else None
    return (f"B4→S3 實際成交 {len(h)} 筆：最短 {h.min():.0f}／25% {h.quantile(.25):.0f}／中位 {h.median():.0f}／"
            f"75% {h.quantile(.75):.0f}／最長 {h.max():.0f} 交易日"
            + ("" if trig is None else f"；其中由 S3 觸發 {trig} 筆、未觸發（期滿出場） {len(x) - trig} 筆")
            + "。不可退出者沒有實際出場日，不計入分布。" + (f" {U.SMALL}。" if len(h) < U.SMALL_N else ""))


def diff_table(d, mode, dedupe, sample):
    x = d["diffs"]
    if not _has(x, "mode", "dedupe", "sample", "comparison", "subset", "n"):
        return pd.DataFrame()
    x = x[(x["mode"] == mode) & (x.dedupe == dedupe) & (x["sample"] == sample) & (x.subset == "all_events")]
    order = list(U.COMPARE)
    return pd.DataFrame([{"比較(A−B)": U.COMPARE.get(r["comparison"], r["comparison"]), "配對 n": U.cnt(r["n"]),
                          "樣本註記": _small(r["n"], r.get("insufficient")),
                          "A 淨均值": U.pct(r.get("a_net_mean")), "B 淨均值": U.pct(r.get("b_net_mean")),
                          "配對差均值": U.pct(r.get("diff_mean")),
                          "配對差95%CI": U.ci(r.get("diff_ci_lo"), r.get("diff_ci_hi")),
                          "p(Holm)": U.pval(r.get("diff_p_holm"))}
                         for r in sorted(x.to_dict("records"), key=lambda r: order.index(r["comparison"])
                                         if r["comparison"] in order else 99)])


def funnel_table(d):
    x = d["funnel"]
    if not _has(x, "dedupe", "sample", "b4_signals", "b4_filled_events"):
        return pd.DataFrame()
    return pd.DataFrame([{"事件去重": r["dedupe"],
                          "樣本": {"all": "全部", "signal_to_split": "樣本內", "oos": "樣本外（已使用）"}.get(r["sample"], r["sample"]),
                          "B4 訊號數": U.cnt(r["b4_signals"]), "可成交事件": U.cnt(r["b4_filled_events"]),
                          "可成交率(扣除去重)": U.rate(r.get("b4_fill_rate_excl_dedupe")),
                          **{f"未入場 {k[7:]}": U.cnt(v) for k, v in r.items() if k.startswith("reject_")}}
                         for r in x.to_dict("records")])


# ---------- 畫面 ----------
def headline(d):
    """畫面最上方四行：結論字串、新樣本、可信還原比例、相對 R49 的實際變動量。"""
    s = sample_table(d)
    new = NA if s.empty else s.iloc[2]["不重複訊號數"]
    t = trust_table(d)
    cover = NA if t.empty else f"{t.iloc[1]['數值']}，不可用 {t.iloc[2]['數值']}"
    a, b = change_counts(d)
    changed = NA if a is None or b is None else (
        f"固定持有 conservative {a.get('conservative', 0)} 筆、base {a.get('base', 0)} 筆；"
        f"B4 事件臂 conservative {b.get('conservative', 0)} 列、base {b.get('base', 0)} 列")
    return [f"研究判定：{conclusion(d)}", f"真正新樣本（{NEW_SAMPLE_FROM} 起）：{new}", f"可信還原：{cover}",
            f"R49→R50 出場或報酬有改變：{changed}"]


def render_r50(st, r50_dir=None, r49_dir=None):
    st.markdown("#### R50 研究收尾（R49 vs R50）　`未驗證／探索性`")
    d = load(r50_dir, r49_dir)
    if not has_any(d):
        st.info(f"{NA}（找不到可讀的 R50 結果檔）。")
        return
    for line in headline(d):
        st.error(line)
    st.warning("研究用結果，不構成買賣建議，未接入正式策略與風控。" + NOTES["sample"])
    c1, c2, c3, c4 = st.columns(4)
    mode = c1.selectbox("成交口徑", list(U.MODES), format_func=U.MODES.get, key="r50_mode")
    h = c2.selectbox("持有交易日", U.HORIZONS, index=1, key="r50_h")
    sample = c3.selectbox("樣本", list(SAMPLES), index=2, format_func=SAMPLES.get, key="r50_sample")
    dedupe = c4.selectbox("事件去重", ["dedupe60", "all"],
                          format_func={"dedupe60": "同股 60 日內只取一次", "all": "不去重（敏感度）"}.get, key="r50_dd")
    tabs = st.tabs(["R49→R50 差異", "B4→S3 與固定持有", "可成交與估值", "含息可核算", "賣訊比例", "資料可信度"])
    with tabs[0]:
        U.show(st, change_table(d), "R50 相對 R49 實際改變了多少")
        U.show(st, version_table(d, mode, dedupe, sample), "B4 事件各出場方式：R49 vs R50（同一事件配對）")
        U.show(st, exec_table(d, mode, h, sample), f"八訊號固定持有 {h} 日：R49 vs R50（主池）")
        U.show(st, status_table(d, mode), "成交狀態筆數（主池、全部訊號與持有日合計）")
        U.show(st, unexit_table(d), "不可退出紀錄逐筆（含不在主池者）")
    with tabs[1]:
        U.show(st, arm_table(d, mode, dedupe, sample), "B4 事件：各出場方式")
        st.caption(holding_note(d, mode, dedupe, sample))
        dist = holding_dist(d, mode, dedupe, sample)
        U.show(st, dist, "B4→S3 實際持有交易日分布")
        if not dist.empty:
            st.bar_chart(dist.assign(筆數=dist["筆數"].astype(int)), x="持有交易日", y="筆數", sort=False)
        U.show(st, diff_table(d, mode, dedupe, sample), "配對差（同一事件 A − B）")
        st.caption(NOTES["paired"])
    with tabs[2]:
        U.show(st, fill_table(d, mode, h, sample), "可成交情況")
        U.show(st, funnel_table(d), "B4 訊號 → 可成交事件")
        U.show(st, valuation_table(d, mode, h, sample), "估值 vs 實際可成交")
        st.caption(NOTES["value"])
    with tabs[3]:
        U.show(st, ledger_table(d, mode, h, sample), "連續價格近似 vs 可核算含息（固定持有）")
        st.caption(NOTES["ledger"] + " B4 各出場方式的含息數字在「B4→S3 與固定持有」分頁右側欄位。")
    with tabs[4]:
        U.show(st, sell_table(d, mode, h, sample), "賣訊：訊號後價格下跌比例／上漲比例")
        st.caption(NOTES["sell"])
    with tabs[5]:
        U.show(st, sample_table(d), "樣本切分")
        U.show(st, trust_table(d), "還原資料可信度")
        if not d["unavailable"].empty:
            U.show(st, d["unavailable"].astype(str), "不可用股票清單")
