"""P1-2 時點母體（研究用，純 pandas；不連資料庫、不連網、不修改輸入）。

每個訊號日 d 的母體：
  * 只用 d 之前（不含 d）的資料：前一個交易日為終點、連續 window（預設 20）個交易日的平均「成交值」
    （未還原收盤價 × 成交量）排序，取前 top_n 檔；同分以代號排序。
  * 排除 d 當日尚未上市者（d < 上市日）與已下市者（d ≥ 下市日）。
  * 視窗內任一天缺資料者不合格，並計入報告（資料缺漏明列，不補值）。
  * 訊號日 d 當天在 panel 沒有行情者（停牌、漏資料、最後資料日之後）當日不合格，
    計入報告 missing_signal_day_symbol_days；只看 d 當天，不用面板最後觀察日推定下市，
    也不因未來無資料而回頭排除過去日期。排名仍只用 d 之前的資料。
  * 代號（panel、listing、delisting 的鍵）只接受非空白 Python str，原樣保留（含前導零），
    不自動轉型；listing／delisting 有 panel 中不存在的代號時直接 ValueError。
  * 上市日未知者以資料首日推定，並列入報告 listing_inferred（不默默吃進去）。
正式使用中的 backtest_rules.load_universe 不動；本模組只供 Phase 1 回測使用。
"""
import datetime as _dt

import numpy as np
import pandas as pd

REQUIRED = ("symbol", "date", "close_unadj", "volume")


def _d(v, what):
    if isinstance(v, pd.Timestamp):
        return v.normalize()
    if isinstance(v, _dt.datetime):
        return pd.Timestamp(v).normalize()
    if isinstance(v, _dt.date):
        return pd.Timestamp(v)
    if isinstance(v, str):
        try:
            return pd.Timestamp(_dt.date.fromisoformat(v[:10]))
        except ValueError:
            pass
    raise ValueError(f"{what} 日期格式不合法")


def _sym(v, what):
    """代號只接受非空白 str，原樣回傳；不做 str() 轉換。"""
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f"{what} 代號必須是非空白字串，收到 {type(v).__name__} {v!r:.30}")
    return v


def _keyed(m, what):
    out = {}
    for k, v in (m or {}).items():
        k = _sym(k, what)
        if k in out:
            raise ValueError(f"{what} 代號重複：{k}")
        out[k] = _d(v, what)
    return out


def _check_panel(panel):
    if not isinstance(panel, pd.DataFrame) or any(c not in panel.columns for c in REQUIRED):
        raise ValueError("panel 缺少必要欄位 " + ",".join(REQUIRED))
    if len(panel) == 0:
        return panel
    p = panel[list(REQUIRED)].copy()
    p["date"] = pd.to_datetime(p["date"]).dt.normalize()
    if p["date"].isna().any() or p["symbol"].isna().any():
        raise ValueError("panel 的 date／symbol 有缺值")
    p["symbol"] = pd.Series([_sym(v, "panel symbol") for v in p["symbol"].tolist()], index=p.index, dtype=object)
    for c in ("close_unadj", "volume"):
        x = pd.to_numeric(p[c], errors="coerce")
        if x.isna().any() or (x < 0).any() or (c == "close_unadj" and (x <= 0).any()):
            raise ValueError(f"panel 的 {c} 有缺值或不合理數值")
        p[c] = x.astype(float)
    if p.duplicated(["symbol", "date"]).any():
        raise ValueError("panel 有重複的 (symbol, date)")
    return p


def build_universe(panel, listing, delisting, top_n=300, window=20):
    """回傳 ({日期 Timestamp: [代號…]}, 報告 dict)。"""
    for nm, v in (("top_n", top_n), ("window", window)):
        if not isinstance(v, int) or isinstance(v, bool) or v < 1:
            raise ValueError(f"{nm} 必須是 ≥1 的整數")
    lst = _keyed(listing, "listing")
    dl = _keyed(delisting, "delisting")
    p = _check_panel(panel)
    known = set(p["symbol"]) if len(p) else set()
    for nm, m in (("listing", lst), ("delisting", dl)):
        miss = sorted(k for k in m if k not in known)
        if miss:
            raise ValueError(f"{nm} 有 panel 中不存在的代號（型別或內容不符）：{miss[:10]}")
    if len(p) == 0:
        return {}, {"listing_inferred": [], "incomplete_window_symbol_days": 0,
                    "missing_signal_day_symbol_days": 0, "n_symbols": 0, "n_days": 0}
    value = (p["close_unadj"] * p["volume"]).rename("v")
    mat = pd.concat([p[["symbol", "date"]], value], axis=1).pivot(index="date", columns="symbol", values="v").sort_index()
    cnt = mat.notna().astype(int).rolling(window, min_periods=1).sum().shift(1)
    avg = mat.rolling(window, min_periods=window).mean().shift(1)
    dates = list(mat.index)
    ok = avg.notna()
    inferred = sorted(s for s in mat.columns if s not in lst)
    first = {s: mat[s].first_valid_index() for s in mat.columns}
    for s in mat.columns:
        start = lst.get(s, first[s])
        ok.loc[mat.index < start, s] = False
        if s in dl:
            ok.loc[mat.index >= dl[s], s] = False
    elig_date = pd.DataFrame(True, index=mat.index, columns=mat.columns)
    for s in mat.columns:
        elig_date.loc[mat.index < lst.get(s, first[s]), s] = False
        if s in dl:
            elig_date.loc[mat.index >= dl[s], s] = False
    incomplete = int(((cnt > 0) & avg.isna() & elig_date).to_numpy().sum())
    present = mat.notna()  # 訊號日 d 當天有行情；只用於資格，不進排名
    missing_signal = int((ok & ~present).to_numpy().sum())
    ok = ok & present
    out = {}
    syms = np.array(mat.columns, dtype=object)
    for d in dates:
        row = avg.loc[d]
        sel = ok.loc[d]
        cand = [(-float(row[s]), s) for s in syms[sel.to_numpy()]]
        cand.sort()
        out[d] = [s for _, s in cand[:top_n]]
    return out, {"listing_inferred": inferred, "incomplete_window_symbol_days": incomplete,
                 "missing_signal_day_symbol_days": missing_signal,
                 "n_symbols": int(mat.shape[1]), "n_days": len(dates)}


def compare_universes(a, b):
    """兩份母體清單的差異（供與現行 load_universe 對照）。"""
    sa, sb = set(a), set(b)
    u = sa | sb
    return {"only_a": sorted(sa - sb), "only_b": sorted(sb - sa), "both": len(sa & sb),
            "jaccard": None if not u else len(sa & sb) / len(u)}
