# -*- coding: utf-8 -*-
"""【R50】成交與基準收尾引擎（只讀本機檔案，不連網、不下單）。覆寫 r49_engine，不改 r49 行為。

重跑：python3 r50_engine.py --data /home/claude/r48_data --r49 /home/claude/r49_data \\
          --r50 /home/claude/r50_data --out /home/claude/r50_data/results

========================= 本輪規則（跑資料前寫死；未列者全部沿用 r49_engine 檔頭） =========================
不改：R46 訊號門檻、成本 0.00585、切分 2024-03-31、H=5/10/20、60 日事件協議、事前過濾、dedupe、bootstrap、校正。
主池：r49 coverage.csv level=full 之上市 161 檔（含 0050；排除 6423 與所有櫃買資料），同池基準只在池內取。

1. 漲跌停（分開保存 ex_ref＝除權息/恢復買賣參考價、open_basis＝開盤競價基準）
   優先序：官方 TWT49U/TWTAUU/TWTB8U 的漲停/跌停價 > 官方開盤競價基準推算 > R49 推算（參考價/前收）。
   初次上市普通股（listing.csv type=ipo）自掛牌日起前 5 個市場交易日無漲跌幅；上櫃轉上市、ETF、unknown 不適用；
   不以資料首日推定掛牌。
   unknown（證據不足）：推算值被當日最高/最低價推翻、無前收可推、官方事件列缺限價與基準。
   unknown 且一價棒：買進視為不可成交(unfill_limit_unknown)；conservative 不可賣(limit_unknown)，base 沿用推算值。
2. 無法出場(unexitable)：exit_date／actual_exit_date 留空；last_mark_date＝最後有價日（只供估值）；
   holding_until＝資料末日（保守界限：視為仍持有），exit_cal_idx＝holding_until 之日曆序（持有界限，非成交日）；
   主統計以最後收盤估值(value_basis=mark_last_close_estimate)，net_worst＝−100%。下市結算價無官方證據 → unknown。
   切分：訊號日 ≤ 切分且 unexitable → purged。dedupe：持倉未了結，之後同訊號一律 dedupe。
3. 同池基準（同儕：同一訊號日通過事前過濾且次日開盤可買；費用兩邊相同、相減抵銷；同儕<20 不提供）
   pool_ret（主，可成交口徑）：每檔同儕自「同一計畫出場日」套用同一 try_exit（可賣/順延），停牌/下市 ffill 不當成交；
       永遠賣不掉者以最後價估值（與策略端對稱），並列：pool_ret_sellonly（只算賣得掉者）、pool_ret_worst（−100%）。
   pool_ret_mark（市值標記口徑＝R49 作法）：策略實際出場日（unexitable 用最後估值日），缺 K 沿用前收。
   計數：pool_n、pool_n_deferred、pool_n_unexit、pool_n_missing（無可用價）、pool_n_stale（標記口徑用舊價檔數）。
4. 帳務：見 r50_ledger 檔頭。ret/net＝連續價格近似；ledger_*＝含息可核算（證據不足即 unknown）。

========================= 函式介面（與 r49_engine 同名相容） =========================
m = load(data, r49, trusted=None, adj_dir="adjusted", r50=None)   # r50 預設 $R50_DATA 或 r49 同層 r50_data
main_pool(m, r49) -> [sym]      # 主池代號（呼叫端自行限制 m.stocks）
signals(s)；try_enter(s, i)；try_exit(s, planned, mode, at)；make_trade(m, s, i, planned, mode, at, sell)
trades_for(m, s, sigs, horizons, modes)；add_pool_benchmark(m, df, min_peers)；summarize(df)
make_trade 多出欄位見 NEW_COLS。注意：unexitable 的 exit_date 為 NaN（str()='nan'），exit_cal_idx 為持有界限。
"""
from __future__ import annotations

import argparse
import contextlib
import glob
import hashlib
import json
import os
import re
import warnings
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

import r49_engine as E49
import r50_ledger as L
from r49_engine import (  # noqa: F401  （對外同名轉出）
    COST, SPLIT, HORIZONS, SIGNALS, SELL, LOOKBACK, MODES, PRIMARY_MODE, VOL_EVIDENCE,
    MIN_PEERS, MIN_N_P, SEED, N_BOOT, ENTERED, EPS, tick_size, limit_prices, exante_reject, signals, sample_of,
    boot, holm, bh, _ref_tables)

NEW_COLS = ["exit_at", "actual_exit_date", "last_mark_date", "last_mark_cal_idx", "holding_until",
            "holding_until_cal_idx", "value_basis", "settlement_status", "entry_limit_source",
            "exit_limit_source"] + L.COLS
TRADE_COLS = E49.TRADE_COLS + NEW_COLS
IPO_DAYS = 5
NO_LIMIT = 9999.0


@dataclass
class Market(E49.Market):
    delist: dict = field(default_factory=dict)
    events: dict | None = None          # capital_events：None＝無檔
    covered: set = field(default_factory=set)   # 官方公司行動完整涵蓋的代號


# ---------- 載入附加證據 ----------
def _num(x) -> float:
    try:
        return float(str(x).replace(",", "").strip())
    except ValueError:
        return np.nan


def _roc_day(x):
    g = re.findall(r"\d+", str(x))
    if len(g) != 3:
        return None
    y = int(g[0])
    return pd.Timestamp(y + 1911 if y < 1911 else y, int(g[1]), int(g[2]))


def load_official(root: str) -> dict:
    """{symbol: {date: {ex_ref, open_basis, limit_up, limit_down}}}，只讀上市三表。"""
    out: dict = {}
    for path in sorted(glob.glob(os.path.join(root, "official", "twse_actions", "TWT*_*.json"))):
        with open(path, encoding="utf-8-sig") as f:
            doc = json.load(f)
        cols = [re.sub(r"<[^>]*>|\s", "", str(x)) for x in doc.get("fields") or []]
        for raw in doc.get("data") or []:
            r = dict(zip(cols, raw))
            day = _roc_day(r.get("資料日期") or r.get("恢復買賣日期"))
            sym = str(r.get("股票代號", "")).strip()
            if day is None or not sym:
                continue
            out.setdefault(sym, {})[day] = {
                "ex_ref": _num(r.get("除權息參考價", r.get("恢復買賣參考價", ""))),
                "open_basis": _num(r.get("開盤競價基準", r.get("開始交易基準價", ""))),
                "limit_up": _num(r.get("漲停價格", "")), "limit_down": _num(r.get("跌停價格", ""))}
    return out


def load_listing(path: str) -> dict:
    if not os.path.isfile(path):
        return {}
    d = pd.read_csv(path, dtype=str).fillna("")
    d.columns = [c.lstrip("\ufeff").lower() for c in d.columns]
    return {r["symbol"]: r for r in d.to_dict("records")}


def load_delist(data: str) -> dict:
    """只用上市下市日（櫃買清單屬隔離資料，不採用）。"""
    path = os.path.join(data, "universe", "coverage.csv")
    if not os.path.isfile(path):
        return {}
    d = pd.read_csv(path, dtype=str).fillna("")
    d.columns = [c.lstrip("\ufeff").lower() for c in d.columns]
    return {r["symbol"]: r["delisted_twse"] for r in d.to_dict("records") if r.get("delisted_twse")}


# ---------- 股票／漲跌停 ----------
def apply_limits(s, official=None, listing=None) -> None:
    n = len(s.d)
    s.open_basis, s.ex_ref = np.full(n, np.nan), np.full(n, np.nan)
    s.limit_unknown = np.zeros(n, bool)
    days = s.d.index
    official = official or {}
    for i in range(n):
        o = official.get(days[i])
        if o:
            s.open_basis[i], s.ex_ref[i] = o.get("open_basis", np.nan), o.get("ex_ref", np.nan)
            up, dn = o.get("limit_up", np.nan), o.get("limit_down", np.nan)
            if up > 0 and dn > 0:
                s.limit_up[i], s.limit_dn[i] = (np.inf, -np.inf) if up >= NO_LIMIT else (up, dn)
                s.ref_source[i] = "official_limit"
                continue
            if s.open_basis[i] > 0:
                s.limit_up[i], s.limit_dn[i] = limit_prices(s.open_basis[i], s.symbol)
                s.ref_source[i] = "official_open_basis"
                continue
        outside = s.raw_high[i] > s.limit_up[i] + EPS or s.raw_low[i] < s.limit_dn[i] - EPS
        if o or outside or not np.isfinite(s.limit_up[i]):
            s.limit_unknown[i], s.ref_source[i] = True, "unknown"
    if listing and listing.get("type") == "ipo" and listing.get("listed_date") and not s.symbol.startswith("0"):
        p0 = int(s.cal.searchsorted(pd.Timestamp(listing["listed_date"])))
        # 掛牌日早於資料期起點者無法定位前 5 日
        if pd.Timestamp(listing["listed_date"]) >= s.cal[0]:
            for i in np.flatnonzero((s.cal_of >= p0) & (s.cal_of < p0 + IPO_DAYS)):
                s.limit_up[i], s.limit_dn[i] = np.inf, -np.inf
                s.limit_unknown[i], s.ref_source[i] = False, "ipo_no_limit"


def build_stock(symbol, df, restored, cal, ref_prices=None, limits=None, market="", official=None, listing=None):
    s = E49.build_stock(symbol, df, restored, cal, ref_prices, limits, market)
    apply_limits(s, official, listing)
    return s


def load(data: str = "/home/claude/r48_data", r49: str | None = "/home/claude/r49_data", trusted=None,
         adj_dir: str = "adjusted", r50: str | None = None) -> Market:
    b = E49.load(data, r49, trusted, adj_dir)
    if r50 is None:
        r50 = os.environ.get("R50_DATA") or (os.path.join(os.path.dirname(os.path.abspath(r49)), "r50_data") if r49 else "")
    official: dict = {}
    for root in [x for x in (r49, r50) if x]:
        for sym, v in load_official(root).items():
            official.setdefault(sym, {}).update(v)
    lst_path = os.path.join(r50, "actions", "listing.csv") if r50 else ""
    cap_path = os.path.join(r50, "actions", "capital_events.csv") if r50 else ""
    listing = load_listing(lst_path)
    for sym, s in b.stocks.items():
        apply_limits(s, official.get(sym), listing.get(sym))
    sources = dict(b.sources)
    for name, path in (("listing", lst_path), ("capital_events", cap_path)):
        if path and os.path.isfile(path):
            sources[name] = path
    for k, path in enumerate(sorted(glob.glob(os.path.join(r49 or "", "official", "twse_actions", "TWT*.json")))):
        sources[f"official_{k}"] = path
    m = Market(b.stocks, b.taiex, b.shares, b.markets, sources, load_delist(data), L.load_events(cap_path))
    m.covered = set(main_pool(m, r49)) if r49 else set()
    return m


def main_pool(m, r49: str) -> list:
    c = pd.read_csv(os.path.join(r49, "actions", "coverage.csv"), dtype={"symbol": str})
    c.columns = [x.lstrip("\ufeff").lower() for x in c.columns]
    col = next(x for x in ("coverage", "level") if x in c.columns)
    full = set(c.symbol[c[col].astype(str).str.lower() == "full"]) - {"6423"}
    return sorted(k for k, s in m.stocks.items() if k in full and s.restored and m.markets.get(k, "TWSE") != "TPEx")


# ---------- 成交 ----------
_R49_ENTER = E49.try_enter          # _bound() 期間 E49.try_enter 會指向本模組，故先保留原函式


def try_enter(s, i: int) -> dict:
    out = _R49_ENTER(s, i)
    if out["status"] in ("filled", "unfill_limit_up"):
        b = s.pos[out["cal_idx"]]
        if s.limit_unknown[b] and E49._one_price(s, b):
            out.update(status="unfill_limit_unknown", price_raw=np.nan, price_used=np.nan)
    return out


def _sell_at(s, b: int, mode: str, at: str):
    if mode == "conservative" and s.limit_unknown[b]:
        return None if E49._one_price(s, b) else at
    return E49._sell_at(s, b, mode, at)


def _why(s, b, mode) -> str:
    return "limit_unknown" if mode == "conservative" and s.limit_unknown[b] else "limit_down"


def try_exit(s, planned: int, mode: str = PRIMARY_MODE, at: str = "close") -> dict:
    if mode not in MODES:
        raise ValueError(mode)
    out = {"status": "no_future", "cal_idx": None, "date": None, "price_point": at, "price_raw": np.nan,
           "price_used": np.nan, "deferred_days": 0, "defer_reason": ""}
    if planned >= len(s.cal):
        return out
    reasons = []
    for j in range(planned, len(s.cal)):
        b = s.pos[j]
        if b < 0:
            reasons.append("suspended"); continue
        point = _sell_at(s, b, mode, at if j == planned else "open")
        if point is None:
            reasons.append(_why(s, b, mode)); continue
        raw, used = (s.raw_open, s.open) if point == "open" else (s.raw_close, s.close)
        out.update(status="filled" if j == planned else "deferred", cal_idx=int(j), date=str(s.cal[j].date()),
                   price_point=point, price_raw=float(raw[b]), price_used=float(used[b]),
                   deferred_days=int(j - planned), defer_reason="+".join(sorted(set(reasons))))
        return out
    j = int(s.cal_of[s.cal_of >= 0].max()); b = s.pos[j]
    # cal_idx/date＝最後估值日（不是成交日）；make_trade 會把出場日留空
    out.update(status="unexitable", cal_idx=j, date=str(s.cal[j].date()), price_point="close",
               price_raw=float(s.raw_close[b]), price_used=float(s.close[b]), deferred_days=int(len(s.cal) - planned),
               defer_reason="+".join(sorted(set(reasons))))
    return out


@contextlib.contextmanager
def _bound():
    """暫時讓 r49 的共用函式走 R50 成交規則；離開即還原。"""
    old = E49.try_enter, E49.try_exit
    E49.try_enter, E49.try_exit = try_enter, try_exit
    try:
        yield
    finally:
        E49.try_enter, E49.try_exit = old


def make_trade(m, s, i: int, planned: int, mode: str = PRIMARY_MODE, at: str = "close", sell: bool = False) -> dict:
    with _bound():
        r = E49.make_trade(m, s, i, planned, mode, at, sell)
    for k in NEW_COLS:
        r[k] = np.nan
    r["exit_at"] = at
    if r["status"] not in ENTERED:
        return r
    be = s.pos[int(r["entry_cal_idx"])]
    r["entry_limit_source"] = s.ref_source[be]
    r["exit_limit_source"] = s.ref_source[s.pos[int(r["exit_cal_idx"])]]
    if r["status"] == "unexitable":
        end = len(m.cal) - 1
        gone = getattr(m, "delist", {}).get(s.symbol)
        r.update(last_mark_date=r["exit_date"], last_mark_cal_idx=int(r["exit_cal_idx"]), exit_date=np.nan,
                 exit_cal_idx=end, holding_until=str(m.cal[end].date()), holding_until_cal_idx=end,
                 value_basis="mark_last_close_estimate",
                 settlement_status=(f"delisted_{gone}_settlement_unknown" if gone else "no_quotes_settlement_unknown"),
                 sample="oos" if r["signal_date"] > str(SPLIT.date()) else "purged")
    else:
        r.update(actual_exit_date=r["exit_date"], holding_until=r["exit_date"],
                 holding_until_cal_idx=r["exit_cal_idx"], value_basis="realized")
    ev = getattr(m, "events", None)
    r.update(L.compute(None if ev is None else ev.get(s.symbol, []), r["entry_date"], r["actual_exit_date"],
                       r["entry_raw"], r["exit_raw"], covered=s.symbol in getattr(m, "covered", set())))
    if sell:
        r["ledger_net"] = r["ledger_net_mirror"] = np.nan
    return r


def trades_for(m, s, sigs: dict, horizons=HORIZONS, modes=MODES) -> pd.DataFrame:
    rows = []
    for mode in modes:
        for code, lst in sigs.items():
            for H in horizons:
                last_end = -1
                for i in lst:
                    p = int(s.cal_of[i])
                    if p >= 0 and last_end >= p:
                        r = dict.fromkeys(TRADE_COLS, np.nan)
                        day = str(s.d.index[i].date())
                        r.update(universe=s.universe, mode=mode, symbol=s.symbol, t=int(i), signal_cal_idx=p,
                                 signal_date=day, year=int(day[:4]), sample=sample_of(day, ""), status="dedupe")
                    else:
                        r = make_trade(m, s, i, p + H if p >= 0 else len(m.cal), mode, "close", code in SELL)
                        if r["status"] in ENTERED:
                            last_end = len(m.cal) if r["status"] == "unexitable" else r["exit_cal_idx"]
                    r.update(signal=code, H=H)
                    rows.append(r)
    return pd.DataFrame(rows, columns=TRADE_COLS)


# ---------- 同股票池基準 ----------
def _exit_vectors(s, mode: str, at: str):
    """每個計畫出場日曆序 → (出場使用價, 出場日曆序, 是否永遠賣不掉)。與 try_exit 等價（有測試）。"""
    T = len(s.cal)
    used, idx, unex = np.full(T, np.nan), np.full(T, -1), np.zeros(T, bool)
    held = s.cal_of[s.cal_of >= 0]
    if not len(held):
        return used, idx, unex
    last = int(held.max())
    nxt = None                                   # planned 之後第一個可「開盤起」賣出的 (j, price)
    for j in range(T - 1, -1, -1):
        b = s.pos[j]
        point = _sell_at(s, b, mode, at) if b >= 0 else None
        if point is not None:
            used[j], idx[j] = (s.open if point == "open" else s.close)[b], j
        elif nxt is not None:
            idx[j], used[j] = nxt
        else:
            used[j], idx[j], unex[j] = s.close[s.pos[last]], last, True
        if b >= 0:
            p2 = _sell_at(s, b, mode, "open")
            if p2 is not None:
                nxt = (j, (s.open if p2 == "open" else s.close)[b])
    return used, idx, unex


def _exec_matrices(m, syms, mode, at):
    T, N = len(m.cal), len(syms)
    px, ix, un = np.full((T, N), np.nan), np.full((T, N), -1), np.zeros((T, N), bool)
    for k, sym in enumerate(syms):
        s = m.stocks[sym]
        px[:, k], ix[:, k], un[:, k] = _exit_vectors(s, mode, at)
        if s.bad.any():
            bad = np.zeros(T, bool)
            ok = s.cal_of >= 0
            bad[s.cal_of[ok]] = s.bad[ok]
            px[:, k] = np.where((ix[:, k] >= 0) & bad[np.maximum(ix[:, k], 0)], np.nan, px[:, k])
    return px, ix, un


POOL_COLS = ["pool_ret", "pool_n", "pool_ret_noflag", "pool_ret_sellonly", "pool_ret_worst", "pool_ret_mark",
             "pool_n_mark", "pool_n_deferred", "pool_n_unexit", "pool_n_missing", "pool_n_stale"]


def add_pool_benchmark(m, t: pd.DataFrame, min_peers: int = MIN_PEERS) -> pd.DataFrame:
    t = t.copy()
    cols = {k: np.full(len(t), np.nan) for k in POOL_COLS}
    ent = t.status.isin(ENTERED).to_numpy()
    calpos = {str(d.date()): i for i, d in enumerate(m.cal)}
    num = lambda k: pd.to_numeric(t[k], errors="coerce").to_numpy(float) if k in t.columns else np.full(len(t), np.nan)
    u_, sym_, mode_, pt_ = t.universe.to_numpy(), t.symbol.to_numpy(), t["mode"].to_numpy(), t.price_point.to_numpy()
    p_, e_, x_, lm_ = num("signal_cal_idx"), num("entry_cal_idx"), num("exit_cal_idx"), num("last_mark_cal_idx")
    at_ = t.exit_at.to_numpy() if "exit_at" in t.columns else None
    plan_ = t.planned_exit_date.to_numpy()
    mats, execs, cache = {}, {}, {}
    for n in np.flatnonzero(ent):
        u, mode = u_[n], mode_[n]
        if u not in mats:
            with _bound():
                mats[u] = E49._pool_matrices(m, u)
            syms = sorted(mats[u]["syms"], key=mats[u]["syms"].get)
            raw_has = np.stack([m.stocks[s].pos >= 0 for s in syms], axis=1) if syms else None
            mats[u].update(list=syms, has=raw_has)
        M = mats[u]
        planned = calpos[str(plan_[n])]
        at = at_[n] if at_ is not None and at_[n] in ("open", "close") else \
            ("close" if "H" in t.columns and str(t.H.iloc[n]).replace(".0", "").isdigit() else "open")
        if (u, mode, at) not in execs:
            execs[(u, mode, at)] = _exec_matrices(m, M["list"], mode, at)
        px, ix, un = execs[(u, mode, at)]
        mx = int(lm_[n]) if np.isfinite(lm_[n]) else int(x_[n])
        key = (u, mode, at, int(p_[n]), int(e_[n]), planned, mx, pt_[n])
        if key not in cache:
            p, e = int(p_[n]), int(e_[n])
            elig, entry = M["elig"][p], M["o"][e]
            base = np.where(elig, entry, np.nan)
            v = px[planned] / base - 1                              # 含無法退出者（最後價估值）
            have = np.isfinite(v)
            unex = have & un[planned]
            col = np.arange(len(M["list"]))
            clean = have & ((M["cum"][np.maximum(ix[planned], e - 1) + 1, col] - M["cum"][e]) == 0)
            mark = M[pt_[n]][mx] / base - 1
            arrs = {"pool_ret": v, "pool_ret_noflag": np.where(clean, v, np.nan),
                    "pool_ret_sellonly": np.where(unex, np.nan, v),
                    "pool_ret_worst": np.where(unex, -1.0, v), "pool_ret_mark": mark}
            counts = {"pool_n_deferred": have & ~unex & (ix[planned] > planned), "pool_n_unexit": unex,
                      "pool_n_missing": elig & ~have, "pool_n_stale": np.isfinite(mark) & ~M["has"][mx]}
            cache[key] = ({k: (a, np.nansum(a), int(np.isfinite(a).sum())) for k, a in arrs.items()},
                          {k: (a, int(a.sum())) for k, a in counts.items()})
        arrs, counts = cache[key]
        k = M["syms"].get(sym_[n])
        for name, (a, tot, cnt) in arrs.items():
            if k is not None and np.isfinite(a[k]):
                tot, cnt = tot - a[k], cnt - 1
            if name == "pool_ret":
                cols["pool_n"][n] = cnt
            if name == "pool_ret_mark":
                cols["pool_n_mark"][n] = cnt
            if cnt >= min_peers:
                cols[name][n] = tot / cnt
        for name, (a, tot) in counts.items():
            cols[name][n] = tot - (int(a[k]) if k is not None else 0)
    for k, v in cols.items():
        t[k] = v
    ret = pd.to_numeric(t.ret, errors="coerce")
    t["excess_pool"] = ret - t.pool_ret
    t["excess_pool_noflag"] = ret - t.pool_ret_noflag
    t["excess_pool_sellonly"] = ret.where(t.status != "unexitable") - t.pool_ret_sellonly
    t["excess_pool_mark"] = ret - t.pool_ret_mark
    t["excess_pool_worst"] = ret.where(t.status != "unexitable", -1.0) - t.pool_ret_worst
    return t


# ---------- 統計 ----------
def _mean(x):
    x = pd.to_numeric(x, errors="coerce").dropna()
    return float(x.mean()) if len(x) else np.nan


def extra_stats(f: pd.DataFrame, sell: bool) -> dict:
    ok = f[f.ledger_status == "ok"]
    mir = f[f.ledger_status.isin(["ok", "ok_mirror"])]
    real = f[f.status != "unexitable"]
    hold = pd.to_numeric(real.exit_cal_idx) - pd.to_numeric(real.entry_cal_idx) + (real.price_point == "close")
    r = {"excess_pool_mark_mean": _mean(f.get("excess_pool_mark", pd.Series(dtype=float))),
         "excess_pool_sellonly_mean": _mean(f.get("excess_pool_sellonly", pd.Series(dtype=float))),
         "excess_pool_worst_mean": _mean(f.get("excess_pool_worst", pd.Series(dtype=float))),
         "n_mark_estimate": int((f.status == "unexitable").sum()), "mean_holding_days": _mean(hold),
         "n_ledger_ok": len(ok), "n_ledger_ok_mirror": int((f.ledger_status == "ok_mirror").sum()),
         "n_ledger_unknown": int((f.ledger_status == "unknown").sum()),
         "ledger_mean": _mean(ok.ledger_ret if sell else ok.ledger_net),
         "price_mean_on_ledger_ok": _mean(ok.ret if sell else ok.net),
         "ledger_mean_incl_mirror": _mean(mir.ledger_ret_mirror if sell else mir.ledger_net_mirror)}
    return r


def summarize(t: pd.DataFrame) -> pd.DataFrame:
    out = E49.summarize(t)
    rows = []
    for (u, mode, sig, H), g in t.groupby(["universe", "mode", "signal", "H"], sort=False):
        for smp in ("all", "train", "oos"):
            y = g if smp == "all" else g[g["sample"] == smp]
            f = y[y.status.isin(ENTERED)]
            unf = int(y.status.astype(str).str.startswith("unfill").sum())
            rows.append({"universe": u, "mode": mode, "signal": sig, "horizon": H, "sample": smp,
                         "fill_rate": len(f) / (len(f) + unf) if len(f) + unf else np.nan, **extra_stats(f, sig in SELL)})
    return out.merge(pd.DataFrame(rows), on=["universe", "mode", "signal", "horizon", "sample"], how="left")


# ---------- 產出 ----------
KEY = ["mode", "symbol", "signal", "H", "signal_date"]


def compare_r49(old: pd.DataFrame, new: pd.DataFrame, new_summ: pd.DataFrame, old_summ: pd.DataFrame) -> pd.DataFrame:
    old = old[(old.universe == "all") & old.symbol.isin(set(new.symbol))]
    j = old.merge(new, on=KEY, how="outer", suffixes=("_49", "_50"), indicator=True)
    rows = []
    for (mode, sig, H), g in j.groupby(["mode", "signal", "H"]):
        sell = sig in SELL
        col = "ret" if sell else "net"
        for smp in ("all", "train", "oos"):
            a = g[g.status_49.isin(ENTERED) & ((g.sample_49 == smp) | (smp == "all"))]
            b = g[g.status_50.isin(ENTERED) & ((g.sample_50 == smp) | (smp == "all"))]
            y = g if smp == "all" else g[(g.sample_49 == smp) | (g.sample_50 == smp)]
            both = y[y.status_49.isin(ENTERED) & y.status_50.isin(ENTERED)]
            exit_chg = (both.exit_date_49.astype(str) != both.exit_date_50.astype(str)) | \
                       ((pd.to_numeric(both.ret_49) - pd.to_numeric(both.ret_50)).abs() > 1e-9)
            av, bv = pd.to_numeric(a[col + "_49"]), pd.to_numeric(b[col + "_50"])
            r = {"mode": mode, "signal": sig, "H": H, "sample": smp, "metric": "price_change" if sell else "net",
                 "only_in_one_run": int((y._merge != "both").sum()),
                 "n_status_changed": int((y.status_49.astype(str) != y.status_50.astype(str)).sum()),
                 "n_sample_changed": int((y.sample_49.astype(str) != y.sample_50.astype(str)).sum()),
                 "n_exit_or_ret_changed": int(exit_chg.sum()), "r49_n": len(a), "r50_n": len(b),
                 "r49_mean": _mean(av), "r50_mean": _mean(bv), "diff_mean": _mean(bv) - _mean(av),
                 "r49_win": float((av > 0).mean()) if len(a) else np.nan,
                 "r50_win": float((bv > 0).mean()) if len(b) else np.nan,
                 "r49_excess_pool_mark": _mean(a.excess_pool_49), "r50_excess_pool_exec": _mean(b.excess_pool_50),
                 "r50_excess_pool_mark": _mean(b.excess_pool_mark), "r50_excess_pool_worst": _mean(b.excess_pool_worst),
                 "diff_excess_exec_vs_r49": _mean(b.excess_pool_50) - _mean(a.excess_pool_49)}
            for tag, s in (("r49", old_summ), ("r50", new_summ)):
                x = s[(s.universe == "all") & (s["mode"] == mode) & (s.signal == sig) & (s.horizon == H)
                      & (s["sample"] == smp)]
                for k, name in (("pool_block_ci_lo", "excess_ci_lo"), ("pool_block_ci_hi", "excess_ci_hi"),
                                ("pool_block_p_holm", "excess_p_holm")):
                    r[f"{tag}_{name}"] = x[k].iloc[0] if len(x) and k in x.columns else np.nan
            rows.append(r)
    return pd.DataFrame(rows)


def pool_compare(t: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for (mode, sig, H), g in t[t.status.isin(ENTERED)].groupby(["mode", "signal", "H"]):
        for smp in ("all", "train", "oos"):
            f = g if smp == "all" else g[g["sample"] == smp]
            r = {"mode": mode, "signal": sig, "H": H, "sample": smp, "n": len(f),
                 "n_with_pool": int(f.excess_pool.notna().sum()),
                 "n_without_pool": int(f.excess_pool.isna().sum())}
            for k in ("pool_ret_mark", "pool_ret", "pool_ret_sellonly", "pool_ret_worst", "excess_pool_mark",
                      "excess_pool", "excess_pool_sellonly", "excess_pool_worst", "pool_n", "pool_n_mark"):
                r[k + "_mean"] = _mean(f[k])
            for k in ("pool_n_deferred", "pool_n_unexit", "pool_n_missing", "pool_n_stale"):
                r[k + "_peer_obs"] = int(f[k].sum())
            r["trades_with_unexit_peer"] = int((f.pool_n_unexit > 0).sum())
            r["trades_with_stale_peer"] = int((f.pool_n_stale > 0).sum())
            rows.append(r)
    return pd.DataFrame(rows)


def unexitable_report(m, r49: str) -> pd.DataFrame:
    """R49 的 unexitable 逐筆以 R50 重算（含櫃買隔離股，僅供紀錄、不進驗收）。"""
    old = pd.read_csv(os.path.join(r49, "results", "trades.csv"), dtype={"symbol": str}, low_memory=False)
    pool = set(main_pool(m, r49))
    rows = []
    for x in old[old.status == "unexitable"].itertuples():
        s = m.stocks[x.symbol]
        p = int(s.cal_of[int(x.t)])
        n = make_trade(m, s, int(x.t), p + int(x.H), x.mode, "close", x.signal in SELL)
        rows.append({
            "symbol": x.symbol, "mode": x.mode, "signal": x.signal, "H": x.H, "signal_date": x.signal_date,
            "in_main_pool": x.symbol in pool, "note": "" if x.symbol in pool else "櫃買資料隔離，不進驗收",
            "entry_date": x.entry_date, "planned_exit_date": x.planned_exit_date, "r49_exit_date": x.exit_date,
            "r49_exit_before_planned": x.exit_date < x.planned_exit_date, "r49_sample": x.sample,
            "r50_status": n["status"], "last_mark_date": n["last_mark_date"], "last_mark_price_raw": n["exit_raw"],
            "actual_exit_date": n["actual_exit_date"], "holding_until": n["holding_until"],
            "value_basis": n["value_basis"], "settlement_status": n["settlement_status"], "settlement_price": np.nan,
            "r50_sample": n["sample"], "net_mark_estimate": n["net"], "net_worst": n["net_worst"],
            "defer_reason": n["defer_reason"], "ledger_status": n["ledger_status"]})
    return pd.DataFrame(rows)


def limit_evidence(m, old) -> dict:
    """old：同資料以 r49_engine 載入的 Market（比較 R49 實際使用的漲跌停）。"""
    src = pd.Series([x for k in m.stocks for x in m.stocks[k].ref_source]).value_counts().to_dict()
    diff = basis_ne = off_n = 0
    for k, s in m.stocks.items():
        off = np.array([x == "official_limit" for x in s.ref_source])
        off_n += int(off.sum())
        tick = np.array([tick_size(x, k) if np.isfinite(x) else np.inf for x in s.ex_ref])
        basis_ne += int((np.abs(s.open_basis - s.ex_ref) >= tick - 1e-9).sum())
        o = old.stocks[k]
        diff += int(((s.limit_up[off] != o.limit_up[off]) | (s.limit_dn[off] != o.limit_dn[off])).sum())
    unknown = [{"symbol": k, "date": str(s.d.index[i].date())} for k, s in m.stocks.items()
               for i in np.flatnonzero(s.limit_unknown)]
    return {"bar_limit_source": {str(k): int(v) for k, v in src.items()}, "official_limit_bars": off_n,
            "official_bars_open_basis_differs_exref_by_tick": basis_ne,
            "official_bars_limit_differs_from_r49": diff, "unknown_bars": unknown}


def run(data: str, r49: str, r50: str, out: str) -> dict:
    os.makedirs(out, exist_ok=True)
    m = load(data, r49, r50=r50)
    unexitable_report(m, r49).to_csv(os.path.join(out, "unexitable.csv"), index=False)
    pool = main_pool(m, r49)
    m.stocks = {k: m.stocks[k] for k in pool}
    tr = pd.concat([trades_for(m, s, signals(s)) for s in m.stocks.values()], ignore_index=True)
    tr = add_pool_benchmark(m, tr)
    tr.to_csv(os.path.join(out, "trades.csv"), index=False)
    views = pd.concat([tr] + [tr[tr.symbol == x].assign(universe=x) for x in ("2330", "0050")], ignore_index=True)
    summ = summarize(views)
    summ.to_csv(os.path.join(out, "summary.csv"), index=False)
    pool_compare(tr).to_csv(os.path.join(out, "pool_compare.csv"), index=False)
    old = pd.read_csv(os.path.join(r49, "results", "trades.csv"), dtype={"symbol": str}, low_memory=False)
    old_summ = pd.read_csv(os.path.join(r49, "results", "summary.csv"))
    compare_r49(old, tr, summ, old_summ).to_csv(os.path.join(out, "exec_compare_r49_r50.csv"), index=False)
    ent = tr[tr.status.isin(ENTERED)]
    meta = {"data_end": str(m.cal[-1].date()), "n_main_pool": len(pool), "symbols": pool, "cost": COST,
            "split_date": str(SPLIT.date()), "primary_mode": PRIMARY_MODE, "bootstrap": {"seed": SEED, "n": N_BOOT},
            "capital_events_loaded": m.events is not None,
            "limit_evidence": limit_evidence(m, E49.load(data, r49)),
            "status_counts": {x: tr[tr["mode"] == x].status.value_counts().to_dict() for x in MODES},
            "ledger_status_counts": {x: ent[ent["mode"] == x].ledger_status.value_counts().to_dict() for x in MODES},
            "ledger_unknown_reasons": ent[ent.ledger_status == "unknown"].ledger_reason.astype(str)
            .str.replace(r"^\d{4}-\d{2}-\d{2}:", "", regex=True).value_counts().to_dict(),
            "inputs": {k: {"path": v, "sha256": hashlib.sha256(open(v, "rb").read()).hexdigest()}
                       for k, v in m.sources.items()},
            "rules": __doc__}
    with open(os.path.join(out, "summary.json"), "w", encoding="utf-8") as f:
        json.dump({"meta": E49._clean(meta), "rows": E49._clean(json.loads(summ.to_json(orient="records")))}, f,
                  ensure_ascii=False, indent=1, default=int)
    return meta


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="/home/claude/r48_data")
    ap.add_argument("--r49", default="/home/claude/r49_data")
    ap.add_argument("--r50", default="/home/claude/r50_data")
    ap.add_argument("--out")
    a = ap.parse_args()
    warnings.filterwarnings("ignore", message="Mean of empty slice")
    meta = run(a.data, a.r49, a.r50, a.out or os.path.join(a.r50, "results"))
    print(json.dumps({k: meta[k] for k in ("n_main_pool", "capital_events_loaded", "limit_evidence", "status_counts",
                                           "ledger_status_counts", "ledger_unknown_reasons")},
                     ensure_ascii=False, indent=1, default=int))
