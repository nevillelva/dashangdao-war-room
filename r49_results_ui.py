# -*- coding: utf-8 -*-
"""【R49】R48 vs R49 研究面板（唯讀：只讀本機結果檔；不下單、不寫資料庫、不影響正式策略與風控）。

目錄：參數 → 環境變數 R49_DATA／R48_DATA → ../r49_data、../r48_data。
讀不到、欄位缺漏或數值超出合理範圍一律顯示「尚無實測資料」。比率一律視為小數（0.01＝1%）。
本面板只陳列數字與資料品質狀態，不下「哪個比較好」之類的結論。"""
import functools
import hashlib
import json
import math
import os

import pandas as pd

import granville as G

NA = "尚無實測資料"
SMALL_N = 30
SMALL = f"樣本不足(<{SMALL_N})"
SMALL_PAIR = "樣本不足"
COST, SPLIT = 0.00585, "2024-03-31"
HORIZONS = (5, 10, 20)
SAMPLES = {"all": "全部", "train": "樣本內", "oos": "樣本外"}
SIGNALS = list(G.CODES) + ["B4_then_S3", "B4_then_B1"]
SELL = {"S1", "S2", "S3", "S4", "B4_then_S3"}
LABELS = {**{k: f"{k} {v}" for k, v in G.names().items()},
          "B4_then_S3": "B4_then_S3 反彈後遇下彎季線壓力", "B4_then_B1": "B4_then_B1 反彈後突破季線"}
MODES = {"conservative": "conservative（主口徑：跌停價視為賣不掉）", "base": "base（僅一價跌停且量能不足視為賣不掉）"}
ENTERED = ("filled", "deferred", "unexitable")
COMPARE = {**{f"s3_minus_H{h}": f"S3 出場 − 固定 {h} 日" for h in (5, 10, 20, 60)},
           "wait_sw_minus_direct": "等 B1 − 直接入場（同 60 日窗）",
           **{f"wait_H{h}_minus_direct": f"等 B1 − 直接入場（各持有 {h} 日）" for h in (5, 10, 20, 60)}}
GROUPS = {"trusted": "可信還原組（coverage=full）", "unadjusted": "未還原對照組（原始價）"}


def dirs(r49_dir=None, r48_dir=None):
    here = os.path.dirname(os.path.abspath(__file__))
    return (r49_dir or os.environ.get("R49_DATA") or os.path.join(here, "..", "r49_data"),
            r48_dir or os.environ.get("R48_DATA") or os.path.join(here, "..", "r48_data"))


# ---------- 驗證與格式 ----------
def num(x, lo=-10.0, hi=10.0):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if not isinstance(x, bool) and math.isfinite(v) and lo <= v <= hi else None


def count(x):
    v = num(x, 0, 1e12)
    return int(v) if v is not None and v == int(v) else None


def pct(v, signed=True, lo=-10.0, hi=10.0):
    v = num(v, lo, hi)
    return NA if v is None else (f"{v * 100:+.2f}%" if signed else f"{v * 100:.1f}%")


def rate(v):
    return pct(v, False, 0.0, 1.0)


def cnt(v):
    c = count(v)
    return NA if c is None else str(c)


def ci(lo, hi):
    return NA if num(lo) is None or num(hi) is None else f"{pct(lo)} ～ {pct(hi)}"


def pval(v):
    v = num(v, 0, 1)
    return NA if v is None else f"{v:.3f}"


def note(n):
    c = count(n)
    return NA if c is None else "無樣本" if c == 0 else SMALL if c < SMALL_N else ""


# ---------- 讀檔 ----------
def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            x = json.load(fh)
        return x if isinstance(x, dict) else {}
    except (OSError, ValueError):
        return {}


def read_csv(path, **kw):
    try:
        return pd.read_csv(path, dtype={"symbol": str}, **kw)
    except (OSError, ValueError):
        return pd.DataFrame()


@functools.lru_cache(maxsize=4)
def _trades(path, mtime):
    keep = {"universe", "mode", "symbol", "signal", "H", "signal_date", "sample", "status", "net", "ret"}
    return read_csv(path, usecols=lambda c: c in keep)


def read_trades(path):
    try:
        return _trades(path, os.path.getmtime(path))
    except OSError:
        return pd.DataFrame()


def _key_rows(raw, fields):
    out = {}
    for r in raw.get("rows") if isinstance(raw.get("rows"), list) else []:
        try:
            out[tuple(int(r[f]) if f == "horizon" else str(r[f]) for f in fields)] = r
        except (KeyError, TypeError, ValueError):
            continue
    return out


def load(r49_dir=None, r48_dir=None):
    r49, r48 = dirs(r49_dir, r48_dir)
    res, act = os.path.join(r49, "results"), os.path.join(r49, "actions")
    s49, s48 = read_json(os.path.join(res, "summary.json")), read_json(os.path.join(r48, "results", "summary.json"))
    d = {"r49": r49, "r48": r48,
         "meta": s49.get("meta") if isinstance(s49.get("meta"), dict) else {},
         "rows": _key_rows(s49, ("universe", "mode", "signal", "horizon", "sample")),
         "meta48": s48.get("meta") if isinstance(s48.get("meta"), dict) else {},
         "rows48": _key_rows(s48, ("universe", "signal", "horizon", "sample")),
         "exec": read_csv(os.path.join(res, "exec_compare_summary.csv")),
         "restore_same": read_csv(os.path.join(res, "restore_compare.csv")),
         "coverage": read_csv(os.path.join(act, "coverage.csv")),
         "coverage_research": read_csv(os.path.join(act, "coverage_research.csv")),
         "actions": read_json(os.path.join(act, "summary.json")),
         "events": read_csv(os.path.join(act, "events.csv")),
         "diffs": read_csv(os.path.join(res, "paired_diffs.csv")),
         "arms": read_csv(os.path.join(res, "paired_arm_stats.csv")),
         "paired_meta": read_json(os.path.join(res, "paired_meta.json"))}
    rs = read_json(os.path.join(res, "research", "summary.json"))
    d["rows_mirror"] = _key_rows(rs, ("universe", "mode", "signal", "horizon", "sample"))
    d["meta_mirror"] = rs.get("meta") if isinstance(rs.get("meta"), dict) else {}
    d["trades_mirror"] = os.path.join(res, "research", "trades.csv")
    d["trades48"] = os.path.join(r48, "results", "trades.csv")
    d["trades49"] = os.path.join(res, "trades.csv")
    return d


def has_any(d):
    return bool(d["rows"]) or not d["exec"].empty or not d["diffs"].empty


# ---------- 資料品質 ----------
def levels(cov):
    if cov.empty:
        return None
    col = next((c for c in ("level", "coverage") if c in cov.columns), None)
    return None if col is None else cov[col].astype(str).str.strip().str.lower().value_counts().to_dict()


def coverage_alerts(d):
    """必須醒目顯示的資料限制（全部由檔案內容推得）。"""
    out = []
    lv = levels(d["coverage"])
    if lv is None:
        out.append(f"覆蓋率：{NA}（缺 actions/coverage.csv），還原前後無法比較。")
    else:
        full = lv.get("full", 0)
        line = f"公司行動覆蓋：full {full}／partial {lv.get('partial', 0)}／unavailable {lv.get('unavailable', 0)} 檔。"
        if full == 0:
            line += " 沒有任何股票達到 full（官方完整確認），官方確認的「還原前後」無法比較。"
        out.append(line)
    a = d["actions"]
    oc = a.get("official_complete")
    if isinstance(oc, dict) and not all(oc.values()):
        pr = a.get("official_problems") or {}
        out.append("官方公司行動表未完整取得：" + "；".join(
            f"{k} 缺漏 {pr.get(k, '?')} 項" for k, v in oc.items() if not v) + "。")
    return out


def action_facts(d):
    a, rows = d["actions"], []
    for k, v in (a.get("reconcile") or {}).items():
        rows.append(("官方與鏡像對帳", k, v))
    if "jumps" in a:
        rows.append(("價格跳動清單（jumps.csv）", "筆數", a["jumps"]))
    for k, v in (levels(d["coverage_research"]) or {}).items():
        rows.append(("研究用鏡像覆蓋（coverage_research，非官方）", k, v))
    e = d["events"]
    if "status" in e.columns:
        for k, v in e.status.value_counts().items():
            rows.append(("事件表 events.csv 狀態", k, v))
    for k, v in (d["meta"].get("ref_price_source_bars") or {}).items():
        rows.append(("漲跌停參考價來源（K 線根數）", k or "無（首根）", v))
    return pd.DataFrame([{"項目": x, "分類": y, "數值": str(z)} for x, y, z in rows])


def restore_table(d):
    m8, m9 = d["meta48"], d["meta"]
    lv = levels(d["coverage"])

    def syms(m):
        x = m.get("symbols_restored")
        return "、".join(map(str, x[:12])) + ("…" if len(x) > 12 else "") if isinstance(x, list) and x else NA
    return pd.DataFrame([
        {"項目": "使用還原價的檔數", "R48": cnt(m8.get("n_restored")), "R49": cnt(m9.get("n_restored"))},
        {"項目": "使用還原價的代號", "R48": syms(m8), "R49": syms(m9)},
        {"項目": "股票總數", "R48": cnt(m8.get("symbols_total")), "R49": cnt(m9.get("symbols_total"))},
        {"項目": "官方完整覆蓋（full）檔數", "R48": "未分級", "R49": NA if lv is None else str(lv.get("full", 0))}])


def quality_table(d, mode):
    q = (d["meta"].get("quality_counts") or {}).get(mode) or {}
    reasons = q.get("defer_reason") or {}
    st_ = (d["meta"].get("status_counts") or {}).get(mode) or {}
    items = [("入場筆數", q.get("entered")), ("順延出場", q.get("deferred")),
             *[(f"　順延原因 {k}", v) for k, v in reasons.items()],
             ("資料末仍無法出場（unexitable）", q.get("unexitable")), ("持有期旗標：價格跳動", q.get("flag_jump")),
             ("持有期旗標：缺日", q.get("flag_missing_day")), ("持有期旗標：還原不可用", q.get("flag_adj_unavailable")),
             ("跨切分日剔出樣本內（purged）", q.get("purged")),
             *[(f"狀態 {k}（不可評估／未入場）", v) for k, v in st_.items() if k not in ENTERED]]
    return pd.DataFrame([{"項目": k, "筆數": cnt(v)} for k, v in items])


def exec_facts(d):
    x = d["meta"].get("exec_compare") or {}
    return pd.DataFrame([{"R48 成交中的問題": k, "筆數": cnt(x.get(f))} for k, f in (
        ("R48 成交總筆數", "r48_filled"), ("出場日為一價（開=高=低=收）仍當可成交", "r48_one_price_exit"),
        ("訊號在樣本內、出場跨過切分日", "r48_cross_split"), ("因持有期內資訊而被 R48 事後排除", "r48_future_excluded"))])


def consistency(d):
    out = []
    m = d["meta"]
    if m:
        if num(m.get("cost"), 0, 1) != COST:
            out.append(f"summary.json 的成本（{m.get('cost')}）與鎖定值 {COST} 不符。")
        if m.get("split_date") != SPLIT:
            out.append(f"summary.json 的切分日（{m.get('split_date')}）與鎖定值 {SPLIT} 不符。")
    bad = 0
    for r in d["exec"].to_dict("records"):
        k = (str(r.get("universe")), str(r.get("mode")), str(r.get("signal")), count(r.get("horizon")), str(r.get("sample")))
        if k in d["rows"] and count(d["rows"][k].get("n")) != count(r.get("r49_n")):
            bad += 1
    if bad:
        out.append(f"交叉比對：exec_compare_summary 的 r49_n 與 summary.json 的 n 有 {bad} 格不一致"
                   "（兩者輸入資料不同：R48 資料 vs R49 資料）。")
    sha = d["paired_meta"].get("engine_sha256")
    engine = os.path.join(os.path.dirname(os.path.abspath(__file__)), "r49_engine.py")
    if sha and os.path.isfile(engine):
        with open(engine, "rb") as fh:
            if hashlib.sha256(fh.read()).hexdigest() != sha:
                out.append("配對結果是用另一版 r49_engine.py 產生的（sha256 不符），需重跑 r49_paired.py。")
    return out


def universe_label(d, u):
    syms = d["meta"].get("symbols_restored") or []
    if u == "all":
        extra = f"：{'、'.join(map(str, syms))}" if 0 < len(syms) <= 6 else f"：{len(syms)} 檔"
        return f"官方完整還原股票{extra}"
    return {"all_unadjusted": "未還原股票（原始價，不混合）"}.get(u, u)


def universes(d):
    have = {k[0] for k in d["rows"]} | set(d["exec"].get("universe", pd.Series(dtype=str)).astype(str))
    large = (num(d.get("meta", {}).get("n_restored"), 0, 1e6) or 0) >= 30  # 還原組夠大才預設
    first = (["all", "all_unadjusted"] if large else ["all_unadjusted", "all"]) + ["2330", "0050"]
    return [u for u in first if u in have] + sorted(have - set(first))


# ---------- 結果表 ----------
def main_table(d, u, mode, h, sample, sell):
    out = []
    for s in SIGNALS:
        if (s in SELL) != sell:
            continue
        r = d["rows"].get((u, mode, s, h, sample)) or {}
        row = {"訊號": LABELS[s], "樣本數": cnt(r.get("n")), "樣本註記": note(r.get("n")), "訊號日數": cnt(r.get("n_dates"))}
        if sell:
            row.update({"訊號後價格變化均值": pct(r.get("mean_net")), "訊號後價格變化中位數": pct(r.get("median_net")),
                        "價格變化95%CI": ci(r.get("net_block_ci_lo"), r.get("net_block_ci_hi"))})
        else:
            row.update({"勝率": rate(r.get("win_rate")), "淨報酬均值": pct(r.get("mean_net")),
                        "淨報酬中位數": pct(r.get("median_net")),
                        "淨報酬95%CI": ci(r.get("net_block_ci_lo"), r.get("net_block_ci_hi"))})
        row.update({"同池超額均值": pct(r.get("excess_pool_mean")),
                    "同池超額95%CI": ci(r.get("pool_block_ci_lo"), r.get("pool_block_ci_hi")),
                    "超額p(Holm)": pval(r.get("pool_block_p_holm")), "TAIEX超額均值": pct(r.get("excess_taiex_mean")),
                    "順延": cnt(r.get("n_deferred")), "無法出場": cnt(r.get("n_unexitable")),
                    "帶品質旗標": cnt(r.get("n_flagged")), "不可成交": cnt(r.get("n_unfillable")),
                    "事前排除": cnt(r.get("n_exante")), "跨切分purged": cnt(r.get("n_purged"))})
        out.append(row)
    return pd.DataFrame(out)


def exec_table(d, u, mode, h, sample):
    e = d["exec"]
    need = {"universe", "signal", "horizon", "sample", "mode", "r48_n", "r49_n", "r48_mean", "r49_mean"}
    if e.empty or not need <= set(e.columns):
        return pd.DataFrame()
    x = e[(e.universe.astype(str) == u) & (e["mode"] == mode) & (e.horizon == h) & (e["sample"] == sample)]
    out = []
    for r in sorted(x.to_dict("records"), key=lambda r: SIGNALS.index(r["signal"]) if r["signal"] in SIGNALS else 99):
        s = r["signal"]
        a = d["rows48"].get((u, s, h, sample)) or {}
        b = d["rows"].get((u, mode, s, h, sample)) or {}
        small = min(count(r["r48_n"]) or 0, count(r["r49_n"]) or 0)
        out.append({"訊號": LABELS.get(s, s), "口徑": "訊號後價格變化" if s in SELL else "淨報酬",
                    "R48 n": cnt(r["r48_n"]), "R49 n": cnt(r["r49_n"]), "樣本註記": note(small),
                    "R48 均值": pct(r["r48_mean"]), "R49 均值": pct(r["r49_mean"]), "差(R49−R48)": pct(r.get("diff_mean")),
                    "R48 勝率": "—" if s in SELL else rate(r.get("r48_win")),
                    "R49 勝率": "—" if s in SELL else rate(r.get("r49_win")),
                    "R48 95%CI": "—" if s in SELL else ci(a.get("ci95_lo"), a.get("ci95_hi")),
                    "R49(R49資料) 95%CI": ci(b.get("net_block_ci_lo"), b.get("net_block_ci_hi"))})
    return pd.DataFrame(out)


def matched_table(d, u, mode, h, sample):
    """同一批訊號（同股、訊號、持有日、訊號日），R48 與 R49 都有成交者的配對比較。"""
    a, b = read_trades(d["trades48"]), read_trades(d["trades49"])
    need = {"universe", "symbol", "signal", "H", "signal_date", "status", "net", "ret"}
    if not need <= set(a.columns) or not (need | {"mode", "sample"}) <= set(b.columns):
        return pd.DataFrame()

    def pick(t, statuses):
        mask = (t.H == h) & t.status.isin(statuses)
        return t[mask & ((t.symbol == u) if u in ("2330", "0050") else (t.universe == u))]
    a, b = pick(a, ("filled",)), pick(b[b["mode"] == mode], ENTERED)
    if sample == "oos":
        a, b = a[a.signal_date.astype(str) > SPLIT], b[b.signal_date.astype(str) > SPLIT]
    elif sample == "train":
        a, b = a[a.signal_date.astype(str) <= SPLIT], b[b["sample"] == "train"]
    key = ["symbol", "signal", "signal_date"]
    j = a.merge(b, on=key, how="outer", suffixes=("_48", "_49"), indicator=True)
    out = []
    for s in SIGNALS:
        x = j[j.signal == s]
        if x.empty:
            continue
        col = "ret" if s in SELL else "net"
        both = x[x["_merge"] == "both"]
        va, vb = pd.to_numeric(both[col + "_48"], errors="coerce"), pd.to_numeric(both[col + "_49"], errors="coerce")
        out.append({"訊號": LABELS[s], "口徑": "訊號後價格變化" if s in SELL else "淨報酬", "兩版皆成交 n": str(len(both)),
                    "樣本註記": note(len(both)), "R48 均值": pct(va.mean()), "R49 均值": pct(vb.mean()),
                    "差(R49−R48)": pct((vb - va).mean()),
                    "R48 勝率": "—" if s in SELL else rate((va > 0).mean() if len(va) else None),
                    "R49 勝率": "—" if s in SELL else rate((vb > 0).mean() if len(vb) else None),
                    "僅 R48 成交": str(int((x["_merge"] == "left_only").sum())),
                    "僅 R49 成交": str(int((x["_merge"] == "right_only").sum()))})
    return pd.DataFrame(out)


MIRROR_WARNING = ("研究用混合還原：上市股依證交所官方表，上櫃股依第三方鏡像所存的表（非官方確認）。"
                  "上櫃部分不得視為官方還原。")


def mirror_table(d, mode, h, sample):
    """未還原（主口徑 all_unadjusted）與鏡像還原（all_research_mirror）各自完整成交集合並列。"""
    if not d["rows_mirror"]:
        return pd.DataFrame()
    out = []
    for s in SIGNALS:
        a = d["rows"].get(("all_unadjusted", mode, s, h, sample)) or {}
        b = d["rows_mirror"].get(("all_research_mirror", mode, s, h, sample)) or {}
        na, nb = count(a.get("n")), count(b.get("n"))
        sell = s in SELL
        out.append({"訊號": LABELS[s], "口徑": "訊號後價格變化" if sell else "淨報酬",
                    "未還原 n": cnt(na), "鏡像還原 n": cnt(nb),
                    "樣本註記": NA if na is None or nb is None else note(min(na, nb)),
                    "未還原均值": pct(a.get("mean_net")), "鏡像還原均值": pct(b.get("mean_net")),
                    "未還原勝率": "—" if sell else rate(a.get("win_rate")),
                    "鏡像還原勝率": "—" if sell else rate(b.get("win_rate")),
                    "未還原同池超額": pct(a.get("excess_pool_mean")),
                    "未還原超額95%CI": ci(a.get("pool_block_ci_lo"), a.get("pool_block_ci_hi")),
                    "鏡像同池超額": pct(b.get("excess_pool_mean")),
                    "鏡像超額95%CI": ci(b.get("pool_block_ci_lo"), b.get("pool_block_ci_hi"))})
    return pd.DataFrame(out)


def same_restore_table(d, mode, h, sample):
    """同一批官方完整還原股票：原始價 vs 還原價（股票池相同）。"""
    t = d.get("restore_same")
    if t is None or not len(t):
        return pd.DataFrame()
    t = t[(t["mode"] == mode) & (t.horizon == h) & (t["sample"] == sample)]
    return pd.DataFrame([{"訊號": r.signal, "原始價 n": cnt(r.n_raw), "還原後 n": cnt(r.n_adj),
                          "樣本註記": "樣本不足" if min(r.n_raw, r.n_adj) < 30 else "",
                          "原始價均值": pct(r.mean_raw), "還原後均值": pct(r.mean_adj),
                          "原始價勝率": "—" if r.signal.startswith("S") or r.signal.endswith("S3") else rate(r.win_raw),
                          "還原後勝率": "—" if r.signal.startswith("S") or r.signal.endswith("S3") else rate(r.win_adj),
                          "原始價同池超額": pct(r.excess_pool_raw), "還原後同池超額": pct(r.excess_pool_adj),
                          "同一批訊號 n": cnt(r.n_matched), "同批差(後−前)": pct(r.matched_diff)} for r in t.itertuples()])


def mirror_matched_table(d, mode, h, sample):
    """同股、同訊號、同訊號日、兩邊皆成交（僅原本未還原的股票）。"""
    if not d["rows_mirror"]:
        return pd.DataFrame()
    a, b = read_trades(d["trades49"]), read_trades(d["trades_mirror"])
    need = {"universe", "mode", "symbol", "signal", "H", "signal_date", "sample", "status", "net", "ret"}
    if not need <= set(a.columns) or not need <= set(b.columns):
        return pd.DataFrame()

    def pick(t, u):
        m = (t.universe == u) & (t["mode"] == mode) & (t.H == h) & t.status.isin(ENTERED)
        if sample != "all":
            m &= t["sample"] == sample
        return t[m]
    j = pick(a, "all_unadjusted").merge(pick(b, "all_research_mirror"), on=["symbol", "signal", "signal_date"],
                                        suffixes=("_a", "_b"))
    out = []
    for s in SIGNALS:
        x = j[j.signal == s]
        if x.empty:
            continue
        col = "ret" if s in SELL else "net"
        va, vb = pd.to_numeric(x[col + "_a"], errors="coerce"), pd.to_numeric(x[col + "_b"], errors="coerce")
        out.append({"訊號": LABELS[s], "口徑": "訊號後價格變化" if s in SELL else "淨報酬", "兩邊皆成交 n": str(len(x)),
                    "樣本註記": note(len(x)), "未還原均值": pct(va.mean()), "鏡像還原均值": pct(vb.mean()),
                    "差(鏡像−未還原)": pct((vb - va).mean()),
                    "未還原勝率": "—" if s in SELL else rate((va > 0).mean()),
                    "鏡像還原勝率": "—" if s in SELL else rate((vb > 0).mean())})
    return pd.DataFrame(out)


def paired_table(d, group, mode, dedupe, sample, subset="all_events"):
    x = d["diffs"]
    need = {"universe", "mode", "dedupe", "comparison", "subset", "sample", "n"}
    if x.empty or not need <= set(x.columns):
        return pd.DataFrame()
    x = x[(x.universe == group) & (x["mode"] == mode) & (x.dedupe == dedupe) & (x["sample"] == sample) & (x.subset == subset)]
    order = list(COMPARE)
    out = []
    for r in sorted(x.to_dict("records"), key=lambda r: order.index(r["comparison"]) if r["comparison"] in order else 99):
        small = str(r.get("insufficient")).lower() == "true" or (count(r.get("n")) or 0) < SMALL_N
        out.append({"比較(A−B)": COMPARE.get(r["comparison"], r["comparison"]), "配對 n": cnt(r.get("n")),
                    "時間區塊": cnt(r.get("n_blocks")), "樣本註記": SMALL_PAIR if small else "",
                    "A 淨報酬均值": pct(r.get("a_net_mean")), "B 淨報酬均值": pct(r.get("b_net_mean")),
                    "配對差均值": pct(r.get("diff_mean")), "配對差95%CI": ci(r.get("diff_ci_lo"), r.get("diff_ci_hi")),
                    "p(Holm)": pval(r.get("diff_p_holm")) if subset == "all_events" else "未納入校正"})
    return pd.DataFrame(out)


def arm_table(d, group, mode, dedupe, sample):
    x = d["arms"]
    need = {"universe", "mode", "dedupe", "arm", "set", "sample", "n"}
    if x.empty or not need <= set(x.columns):
        return pd.DataFrame()
    x = x[(x.universe == group) & (x["mode"] == mode) & (x.dedupe == dedupe) & (x["sample"] == sample)]
    return pd.DataFrame([{"出場臂": r["arm"], "樣本集合": r["set"], "n": cnt(r.get("n")),
                          "樣本註記": SMALL_PAIR if str(r.get("insufficient")).lower() == "true" else note(r.get("n")),
                          "持有日均值": NA if num(r.get("holding_mean"), 0, 1e4) is None else f"{float(r['holding_mean']):.1f}",
                          "勝率": rate(r.get("win_rate")), "淨報酬均值": pct(r.get("net_mean")),
                          "淨報酬中位數": pct(r.get("net_median")), "淨報酬95%CI": ci(r.get("net_ci_lo"), r.get("net_ci_hi")),
                          "同池超額均值": pct(r.get("excess_pool_mean")), "現金": cnt(r.get("n_cash")),
                          "資料末截斷": cnt(r.get("n_censored")), "順延": cnt(r.get("n_deferred")),
                          "無法出場": cnt(r.get("n_unexitable"))} for r in x.to_dict("records")])


def paired_status(d):
    g = d["paired_meta"].get("groups") or {}
    if not g:
        return ""
    s = f"配對分組：可信還原組 {cnt(g.get('n_trusted'))} 檔／未還原對照組 {cnt(g.get('n_unadjusted'))} 檔（原始價）。"
    if g.get("data_incomplete"):
        s += " 資料未到齊，未還原對照組含除權息造成的價差，不可當作還原後結果。"
    if g.get("coverage_problem"):
        s += f" {g['coverage_problem']}"
    return s


def small_count(df):
    return 0 if df.empty or "樣本註記" not in df.columns else int(df["樣本註記"].astype(str).str.contains("樣本不足|無樣本").sum())


# ---------- 畫面 ----------
def show(st, df, title=""):
    if title:
        st.caption(title)
    if df.empty:
        st.info(f"{NA}。")
        return
    k = small_count(df)
    if k:
        st.markdown(f":red[**本表 {len(df)} 列中有 {k} 列樣本不足或無樣本（紅底），數字不足以判讀。**]")

    def paint(row):
        bad = "樣本不足" in str(row.get("樣本註記", "")) or "無樣本" in str(row.get("樣本註記", ""))
        return ["background-color: #fbdada; color: #7a0000" if bad else ""] * len(row)
    st.dataframe(df.style.apply(paint, axis=1), hide_index=True, width="stretch", height=35 * (len(df) + 1) + 3)


NOTES = {
    "exec": "兩版使用相同的 R48 輸入資料，只差成交／出場／事前過濾規則；上表成交集合不同（n 並列），下表只取兩版都成交的同一批訊號。"
            "R48 CI 以訊號日群聚、R49 CI 以時間區塊 bootstrap，算法不同；R49 CI 欄取自 R49 資料的主結果。",
    "main": "淨報酬已扣來回成本 0.585%。同池超額＝相對同股票池、同進出場日的平均。賣訊只報訊號後價格變化（未扣成本，不視為可放空）。"
            "p(Holm) 為同一股票池／口徑／樣本內多重比較校正值。",
    "mirror": "左右兩欄的股票池與成交集合不同（未還原不含已用還原價的股票；鏡像含全部可還原股票），還原也會改變訊號本身；"
              "同一批訊號表只取兩邊都出現且都成交者。超額 CI 為時間區塊 bootstrap，含 0 與否請直接看區間。",
    "paired": "本分頁不受上方「股票池」「持有交易日」選單影響（成交口徑仍有效）。CI 的重抽單位為 60 交易日區塊，區塊數少時區間不穩定。事件＝B4 訊號。只列全部事件（all_events）；noflag 與「僅觸發」子樣本以事後資訊篩選，不可當作可交易結果。"}


def render_r49(st, r49_dir=None, r48_dir=None):
    st.markdown("#### R48 vs R49 研究比較　`未驗證／探索性`")
    d = load(r49_dir, r48_dir)
    if not has_any(d):
        st.info(f"{NA}（找不到可讀的 R49 結果檔）。")
        return
    st.warning("未驗證／探索性研究結果：尚未經獨立驗證，不構成買賣建議，也未接入正式策略與風控。")
    for a in coverage_alerts(d):
        st.error(a)
    for a in consistency(d):
        st.warning(a)
    m = d["meta"]
    c = num(m.get("cost"), 0, 1)
    st.markdown(f"資料截止：{m.get('data_end') or NA}　｜　樣本外：訊號日 > {m.get('split_date') or NA}　｜　來回成本："
                + (NA if c is None else f"{c * 100:.3f}%"))
    us = universes(d)
    c1, c2, c3 = st.columns(3)
    u = c1.selectbox("股票池", us, format_func=lambda x: universe_label(d, x), key="r49_u") if us else None
    mode = c2.selectbox("成交口徑", list(MODES), format_func=MODES.get, key="r49_mode")
    h = c3.selectbox("持有交易日", HORIZONS, index=1, key="r49_h")
    t_res, t_exec, t_adj, t_q, t_pair = st.tabs(["R49 主結果", "R48→R49 出場修正前後", "還原前後",
                                                 "資料覆蓋與品質", "配對出場（B4 事件）"])
    with t_adj:
        st.error(MIRROR_WARNING)
        for tab, s in zip(st.tabs([f"還原｜{v}" for v in SAMPLES.values()]), SAMPLES):
            with tab:
                show(st, same_restore_table(d, mode, h, s), "同一批官方完整還原股票：還原前後（股票池相同）")
                show(st, mirror_table(d, mode, h, s), "各自成交集合")
                show(st, mirror_matched_table(d, mode, h, s), "同一批訊號")
        st.caption(NOTES["mirror"])
    with t_res:
        for tab, s in zip(st.tabs([f"R49｜{v}" for v in SAMPLES.values()]), SAMPLES):
            with tab:
                show(st, main_table(d, u, mode, h, s, False), "買訊（扣成本淨報酬）")
                show(st, main_table(d, u, mode, h, s, True), "賣訊（僅訊號後價格變化）")
        st.caption(NOTES["main"])
    with t_exec:
        show(st, exec_facts(d), "R48 既有問題筆數（全部訊號與持有日合計）")
        for tab, s in zip(st.tabs([f"前後｜{v}" for v in SAMPLES.values()]), SAMPLES):
            with tab:
                show(st, exec_table(d, u, mode, h, s), "各版自身成交集合")
                show(st, matched_table(d, u, mode, h, s), "同一批訊號（兩版皆成交）")
        st.caption(NOTES["exec"])
    with t_q:
        show(st, restore_table(d), "還原前後：使用還原價的檔數")
        show(st, quality_table(d, mode), "順延／不可評估／品質旗標（全部訊號與持有日合計）")
        show(st, action_facts(d), "公司行動資料狀態")
    with t_pair:
        msg = paired_status(d)
        if msg:
            st.error(msg)
        c4, c5 = st.columns(2)
        g = c4.selectbox("配對分組", ["unadjusted", "trusted"], format_func=GROUPS.get, key="r49_pg")
        dd = c5.selectbox("事件去重", ["dedupe60", "all"],
                          format_func={"dedupe60": "同股 60 日內只取一次", "all": "不去重（敏感度）"}.get, key="r49_pd")
        for tab, s in zip(st.tabs([f"配對｜{v}" for v in SAMPLES.values()]), SAMPLES):
            with tab:
                show(st, paired_table(d, g, mode, dd, s), "配對差（同一事件 A 臂 − B 臂）")
                show(st, arm_table(d, g, mode, dd, s), "各出場臂")
        st.caption(NOTES["paired"])
