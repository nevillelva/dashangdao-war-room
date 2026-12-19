"""limitup_intraday_probe.py — 漲停候選當沖可行性 R1（離線研究探針）

僅離線研究：不連線、不讀寫正式 Supabase/Storage、不接正式選股/買賣/風控/通知/排程。
目的：檢驗「T-1 候選池 → 8:55 試撮 → 9:00 實際開盤 → 9:00~9:04:59 資金活躍度 → 9:05 進場」流程，
是否能提高 (1) 9:05 後可成交前提下觸及漲停的機率 (2) 成本後當日淨報酬 (3) 相對簡單高開策略的表現。
不預測漲停；不以日K替代逐筆/五檔；不用收盤後資料重建 8:55 或 9:04 狀態。

時間語意（固定）：
  T-1 收盤後：只用 date<=T-1 的日線建立候選池（T 日日線列絕不使用）。
  T 日 8:55:00：只讀 timestamp<=8:55:00 且不過期的最新試撮快照（僅縮減候選，不視為成交）。
  T 日 9:00：只用 opening_status 的實際開盤成交；暫緩開盤不得填 9:00 假價。
  T 日 9:00:00~9:04:59：實際逐筆/五檔特徵；9:05:00 起才產生研究訊號與進場。
  進場模型 M1=9:05:00 後第一筆實際成交；M2=9:05:00~9:05:59 VWAP。兩者分開報告，PASS 需兩者皆過。
結果只有 PASS / FAIL / INCONCLUSIVE / BLOCKED。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

MARKET_TZ = "Asia/Taipei"
S_855, S_900, S_905, S_906, S_1330 = 8 * 3600 + 55 * 60, 9 * 3600, 9 * 3600 + 300, 9 * 3600 + 360, 13 * 3600 + 1800
EPS = 1e-9
LV = range(1, 6)

DAILY_COLS = ["symbol", "date", "open", "high", "low", "close", "volume", "turnover_value", "upper_limit_price"]
UNIV_COLS = ["symbol", "list_date", "delist_date", "industry", "disposition_flag", "altered_trading_flag"]
BOOK_COLS = [f"{s}_{k}_{i}" for i in LV for s in ("bid", "ask") for k in ("price", "qty")]
AUC_COLS = ["symbol", "timestamp", "indicative_price", "indicative_volume"] + BOOK_COLS
TRADE_COLS = ["symbol", "timestamp", "price", "quantity", "trade_id"]
QUOTE_COLS = ["symbol", "timestamp"] + BOOK_COLS
OPEN_COLS = ["symbol", "date", "actual_open_time", "delayed_open_flag", "delay_reason", "opening_price", "opening_volume"]
ORDER_COLS = ["symbol", "timestamp", "action", "order_id", "side", "price", "quantity"]
REQUIRED = {"daily": DAILY_COLS, "universe": UNIV_COLS, "auction_snapshots": AUC_COLS, "trades": TRADE_COLS,
            "quotes": QUOTE_COLS, "opening_status": OPEN_COLS}
OPTIONAL = {"order_events": ORDER_COLS}

WEIGHT_SETS = {"turnover_only": (1, 0, 0, 0), "equal": (1, 1, 1, 1), "trend": (1, 2, 1, 1), "book": (1, 1, 2, 1)}
R_MIN_GRID = (1.0, 1.5, 2.0)
GROUPS = ("A", "B", "C", "D", "E", "F")
MODELS = ("M1", "M2")
STRATA = ("normal", "disposition", "altered")


class ProbeError(Exception):
    """無法安全處理的輸入：fail-closed。"""


class DataMissing(ProbeError):
    """必要資料來源缺少 → BLOCKED。"""


class DataInvalid(DataMissing):
    """資料存在但無法信任（時區錯亂等）→ BLOCKED。"""


# 成本表：必須標明適用期間；日期不在任何期間 → 事件無效（COST_UNDEFINED）。
# 稅率來源：證券交易稅條例；現股當沖 0.3%→0.15% 自 2017-04-28 起，2024-12-31 三讀延長至 2027-12-31（新聞：工商時報 2025-01-01、Taipei Times 2025-01-01）。
# 開放現股當沖為 2014-01（天下 Web only 2026 文），本表起點 2014-01-06 為「待以官方公告核對」之假設。
# 手續費為法定上限 0.1425%/邊，券商折讓未知，故預設不折讓（保守）。
COST_SCHEDULE = (
    {"start": "2014-01-06", "end": "2017-04-27", "fee_per_side": 0.001425, "daytrade_tax": 0.003,
     "status": "tax=法定；start 待官方核對；fee=法定上限未折讓"},
    {"start": "2017-04-28", "end": "2027-12-31", "fee_per_side": 0.001425, "daytrade_tax": 0.0015,
     "status": "tax=法定(2017-04-28 起；2024-12-31 三讀延長至 2027-12-31)；fee=法定上限未折讓"},
)


@dataclass(frozen=True)
class Params:
    gain_top_n: int = 30
    pool_n: int = 10
    pool_method: str = "turnover"            # 預先登記單一方法：turnover | relvol（不得看結果後改）
    pick_n: int = 3
    spike_thr: float = 0.07                  # slow_rise：前 4 日任一單日漲幅上限
    cum5_lo: float = 0.02
    cum5_hi: float = 0.15
    vol_exp_lo: float = 1.0                  # small_volume_expansion：近5日均量/前20日中位數
    vol_exp_hi: float = 2.0
    explosion_thr: float = 3.0               # no_prior_volume_explosion：T-1 量比上限
    low_vol_limit_ratio: float = 1.5         # low_volume_limit_up：T-1 量比上限
    gap_lo: float = 0.02
    gap_hi: float = 0.04
    g855_min: float = 0.01
    drift_max: float = 0.02
    max_stale_s: float = 15.0
    quote_stale_s: float = 30.0
    min_hist_days: int = 10
    hist_days: int = 20
    aggr_min: float = 0.5
    classified_min: float = 0.5
    imb5_min: float = 0.0
    large_bid_pct_min: float = 0.5
    slip: float = 0.002
    max_slip_gap: float = 0.02
    order_notional: float = 200_000.0
    cap_frac: float = 0.05
    stop_obs: float = 0.03
    weights: str = "equal"
    r_min: float = 1.0
    boot_n: int = 1000
    seed: int = 20261219
    tick_tol: float = 0.005                  # 日線高低與逐筆極值最大容許差
    spoof_mult: float = 5.0
    spoof_cancel_s: float = 5.0

    def __post_init__(self):
        if self.pool_method not in ("turnover", "relvol"):
            raise ProbeError("pool_method 必須是 turnover 或 relvol")
        if self.weights not in WEIGHT_SETS:
            raise ProbeError("weights 不在預先登記集合")
        for k, v in self.__dict__.items():
            if isinstance(v, bool) or (not isinstance(v, (int, float, str))):
                raise ProbeError(f"參數 {k} 型別錯誤")
            if isinstance(v, (int, float)) and not math.isfinite(v):
                raise ProbeError(f"參數 {k} 必須有限")
        if self.gap_lo >= self.gap_hi or self.pool_n < 1 or self.pick_n < 1 or self.pool_n < self.pick_n:
            raise ProbeError("參數範圍不合理")

    def scaled(self, s: float) -> "Params":
        """±20% 敏感度：只縮放『門檻』，不動時間窗/成本/成交假設。"""
        return replace(self, spike_thr=self.spike_thr * s, cum5_lo=self.cum5_lo * s, cum5_hi=self.cum5_hi * s,
                       vol_exp_lo=self.vol_exp_lo * s, vol_exp_hi=self.vol_exp_hi * s, explosion_thr=self.explosion_thr * s,
                       low_vol_limit_ratio=self.low_vol_limit_ratio * s, gap_lo=self.gap_lo * s, gap_hi=self.gap_hi * s,
                       g855_min=self.g855_min * s, drift_max=self.drift_max * s, r_min=self.r_min * s,
                       aggr_min=self.aggr_min, large_bid_pct_min=self.large_bid_pct_min)


def cost_for(date) -> dict | None:
    d = pd.Timestamp(date).normalize()
    for c in COST_SCHEDULE:
        if pd.Timestamp(c["start"]) <= d <= pd.Timestamp(c["end"]):
            return c
    return None


# ───────────────────────── 解析與清理（fail-closed） ─────────────────────────
def _need(df, cols, name):
    if not isinstance(df, pd.DataFrame):
        raise ProbeError(f"{name} 不是 DataFrame（收到 {type(df).__name__}）")
    miss = [c for c in cols if c not in df.columns]
    if miss:
        raise DataMissing(f"{name} 缺欄位 {miss}")


def _ts(s: pd.Series) -> pd.Series:
    """→ naive 台北時間 Timestamp；無法解析 → NaT。tz-aware 先轉台北。"""
    def one(x):
        try:
            t = pd.Timestamp(x)
        except Exception:
            return pd.NaT
        if t is pd.NaT or pd.isna(t):
            return pd.NaT
        return t.tz_convert(MARKET_TZ).tz_localize(None) if t.tzinfo is not None else t
    try:
        d = pd.to_datetime(s, errors="coerce")
        bad = d.isna() & s.notna()
        if not bad.any():
            if isinstance(d.dtype, pd.DatetimeTZDtype):
                return d.dt.tz_convert(MARKET_TZ).dt.tz_localize(None)
            if str(d.dtype).startswith("datetime64"):
                return d
    except Exception:
        pass
    return s.map(one).astype("datetime64[ns]")


def _date(s):
    return _ts(s).dt.normalize()


def _sod(t: pd.Series) -> np.ndarray:
    return (t - t.dt.normalize()).dt.total_seconds().to_numpy(dtype=float)


def _num(df, cols):
    for c in cols:
        df[c] = pd.to_numeric(df[c], errors="coerce")


def _boolish(s: pd.Series) -> pd.Series:
    m = {"1": True, "true": True, "y": True, "yes": True, "t": True, "0": False, "false": False, "n": False, "no": False, "f": False}
    return s.map(lambda x: m.get(str(x).strip().lower(), None) if not isinstance(x, (bool, np.bool_)) else bool(x))


def _check_tz(sod, name):
    if len(sod) and np.mean((sod < 8 * 3600) | (sod > 14 * 3600)) > 0.5:
        raise DataInvalid(f"{name} 時間戳超過一半落在 08:00~14:00(台北)之外：疑似時區錯誤（TIMEZONE_SUSPECT）")


def _dedupe(df, key, q, tag):
    dup = df.duplicated(key, keep=False)
    if not dup.any():
        q[tag] = 0
        return df
    conf = df[dup].groupby(key).apply(lambda g: len(g.drop_duplicates()) > 1, include_groups=False)
    ck = conf[conf].index
    q[tag] = int(len(ck))
    if len(ck):
        df = df[~df.set_index(key).index.isin(ck)]
    return df.drop_duplicates(key, keep="first")


def clean_daily(daily, universe, q):
    _need(daily, DAILY_COLS, "daily")
    df = daily.copy()
    df["symbol"] = df["symbol"].astype(str).str.strip()
    df["date"] = _date(df["date"])
    _num(df, ["open", "high", "low", "close", "volume", "turnover_value", "upper_limit_price"])
    bad = df["date"].isna() | (df["symbol"] == "")
    q["daily_BAD_DATE_OR_SYMBOL"] = int(bad.sum()); df = df[~bad]
    px = df[["open", "high", "low", "close"]].to_numpy(dtype=float)
    nf = ~np.isfinite(px).all(axis=1) | (px <= 0).any(axis=1) if len(df) else np.zeros(0, bool)
    q["daily_BAD_PRICE"] = int(nf.sum()); df = df[~nf]
    inc = (df["high"] < df[["open", "close", "low"]].max(axis=1)) | (df["low"] > df[["open", "close", "high"]].min(axis=1))
    q["daily_OHLC_INCONSISTENT"] = int(inc.sum()); df = df[~inc]
    vb = ~np.isfinite(df["volume"].to_numpy(dtype=float)) | (df["volume"] < 0) | ~np.isfinite(df["turnover_value"].to_numpy(dtype=float)) | (df["turnover_value"] < 0)
    q["daily_BAD_VOLUME_OR_TURNOVER"] = int(vb.sum()); df = df[~vb]
    ul = df["upper_limit_price"]
    q["daily_MISSING_UPPER_LIMIT_kept_as_NaN"] = int((~np.isfinite(ul.to_numpy(dtype=float)) | (ul <= 0)).sum())
    df.loc[~np.isfinite(ul.to_numpy(dtype=float)) | (ul <= 0), "upper_limit_price"] = np.nan
    df = _dedupe(df, ["symbol", "date"], q, "daily_DUP_CONFLICT_KEYS")
    return df.sort_values(["symbol", "date"], kind="mergesort").reset_index(drop=True)


def clean_universe(u, q):
    _need(u, UNIV_COLS, "universe")
    df = u.copy()
    df["symbol"] = df["symbol"].astype(str).str.strip()
    df["list_date"], df["delist_date"] = _date(df["list_date"]), _date(df["delist_date"])
    for c in ("disposition_flag", "altered_trading_flag"):
        b = _boolish(df[c])
        q[f"universe_BAD_{c}"] = int(b.isna().sum())
        df[c] = b.fillna(True).astype(bool)  # 無法解析 → 視為有旗標（保守，進分層而非正常組）
    df["industry"] = df["industry"].fillna("UNKNOWN").astype(str)
    return df[df["symbol"] != ""].reset_index(drop=True)


def _pit_flags(u: pd.DataFrame) -> bool:
    return "flag_date" in u.columns


def clean_book(df, name, extra_num, q):
    cols = {"auction_snapshots": AUC_COLS, "quotes": QUOTE_COLS}[name]
    _need(df, cols, name)
    d = df[cols].copy()
    d["symbol"] = d["symbol"].astype(str).str.strip()
    d["timestamp"] = _ts(d["timestamp"])
    _num(d, [c for c in cols if c not in ("symbol", "timestamp")])
    bad = d["timestamp"].isna()
    q[f"{name}_BAD_TIMESTAMP"] = int(bad.sum()); d = d[~bad]
    num = d[[c for c in cols if c not in ("symbol", "timestamp")]].to_numpy(dtype=float)
    neg = (~np.isfinite(num) | (num < 0)).any(axis=1) if len(d) else np.zeros(0, bool)
    q[f"{name}_NONFINITE_OR_NEGATIVE"] = int(neg.sum()); d = d[~neg]
    d = _dedupe(d, ["symbol", "timestamp"], q, f"{name}_DUP_CONFLICT_KEYS")
    sod = _sod(d["timestamp"]); _check_tz(sod, name)
    d["date"] = d["timestamp"].dt.normalize(); d["sod"] = _sod(d["timestamp"])
    return d.sort_values(["symbol", "timestamp"], kind="mergesort").reset_index(drop=True)


def clean_trades(df, q):
    _need(df, TRADE_COLS, "trades")
    d = df[TRADE_COLS].copy()
    d["symbol"] = d["symbol"].astype(str).str.strip()
    d["timestamp"] = _ts(d["timestamp"])
    _num(d, ["price", "quantity"])
    bad = d["timestamp"].isna() | d["trade_id"].isna()
    q["trades_BAD_TIMESTAMP_OR_ID"] = int(bad.sum()); d = d[~bad]
    nf = ~np.isfinite(d[["price", "quantity"]].to_numpy(dtype=float)).all(axis=1) | (d["price"] <= 0) | (d["quantity"] <= 0) if len(d) else np.zeros(0, bool)
    q["trades_NONFINITE_OR_NONPOSITIVE"] = int(nf.sum()); d = d[~nf]
    d["trade_id"] = d["trade_id"].astype(str)
    d = _dedupe(d, ["symbol", "trade_id"], q, "trades_DUP_CONFLICT_KEYS")
    _check_tz(_sod(d["timestamp"]), "trades")
    d["date"] = d["timestamp"].dt.normalize(); d["sod"] = _sod(d["timestamp"])
    return d.sort_values(["symbol", "timestamp", "trade_id"], kind="mergesort").reset_index(drop=True)


def clean_opening(df, q):
    _need(df, OPEN_COLS, "opening_status")
    d = df[OPEN_COLS].copy()
    d["symbol"] = d["symbol"].astype(str).str.strip()
    d["date"] = _date(d["date"])
    _num(d, ["opening_price", "opening_volume"])
    d["delayed"] = _boolish(d["delayed_open_flag"])
    bad = d["date"].isna() | d["delayed"].isna()
    q["opening_BAD_DATE_OR_FLAG"] = int(bad.sum()); d = d[~bad]

    def tod(x):
        if x is None or (isinstance(x, float) and math.isnan(x)) or str(x).strip() == "":
            return np.nan
        try:
            t = pd.Timestamp(x)
        except Exception:
            return np.nan
        if t is pd.NaT or pd.isna(t):
            return np.nan
        if t.tzinfo is not None:
            t = t.tz_convert(MARKET_TZ).tz_localize(None)
        return t.hour * 3600 + t.minute * 60 + t.second + t.microsecond / 1e6
    d["open_sec"] = d["actual_open_time"].map(tod).astype(float)
    d["delayed"] = d["delayed"].astype(bool)
    # fail-closed：非暫緩但缺價/缺時間/開盤時間晚於 9:00:59 → 視為暫緩（不得當 9:00 開盤）
    inv = ~d["delayed"] & (~np.isfinite(d["opening_price"]) | (d["opening_price"] <= 0) | ~np.isfinite(d["open_sec"]) | (d["open_sec"] > S_900 + 59))
    q["opening_TREATED_AS_DELAYED_invalid_or_late"] = int(inv.sum())
    d.loc[inv, "delayed"] = True
    d = _dedupe(d, ["symbol", "date"], q, "opening_DUP_CONFLICT_KEYS")
    return d.reset_index(drop=True)


def clean_orders(df, q):
    _need(df, ORDER_COLS, "order_events")
    d = df[ORDER_COLS].copy()
    d["symbol"] = d["symbol"].astype(str).str.strip()
    d["timestamp"] = _ts(d["timestamp"]); _num(d, ["price", "quantity"])
    d["action"] = d["action"].astype(str).str.lower().str.strip(); d["side"] = d["side"].astype(str).str.lower().str.strip()
    bad = d["timestamp"].isna() | ~d["action"].isin(["add", "cancel", "modify"]) | ~np.isfinite(d["quantity"].to_numpy(dtype=float)) | (d["quantity"] < 0)
    q["orders_BAD_ROWS"] = int(bad.sum()); d = d[~bad]
    d["date"] = d["timestamp"].dt.normalize(); d["sod"] = _sod(d["timestamp"])
    return d.sort_values(["symbol", "timestamp"], kind="mergesort").reset_index(drop=True)


# ───────────────────────── 資料盤點（DATA_AVAILABILITY） ─────────────────────────
def availability(data_dir: str) -> dict:
    out = {"data_dir": data_dir, "items": {}, "missing_required": [], "data_source": "UNKNOWN"}
    if not os.path.isdir(data_dir):
        out["missing_required"] = [f"{k}.csv" for k in REQUIRED]
        out["items"] = {k: {"present": False, "reason": "資料目錄不存在"} for k in REQUIRED}
        return out
    out["data_source"] = read_source_tag(data_dir)
    for k, cols in {**REQUIRED, **OPTIONAL}.items():
        fp = os.path.join(data_dir, f"{k}.csv")
        it = {"file": f"{k}.csv", "required": k in REQUIRED}
        if not os.path.isfile(fp):
            it.update(present=False, reason="檔案不存在")
            if k in REQUIRED:
                out["missing_required"].append(f"{k}.csv")
        else:
            try:
                head = pd.read_csv(fp, nrows=5, dtype=str)
                with open(fp, "rb") as fh_:
                    nrows = sum(1 for _ in fh_) - 1
                miss = [c for c in cols if c not in head.columns]
                it.update(present=True, rows=int(nrows), missing_columns=miss)
                if miss or nrows <= 0:
                    it["reason"] = "缺欄位" if miss else "無資料列"
                    if k in REQUIRED:
                        out["missing_required"].append(f"{k}.csv({it['reason']})")
            except Exception as e:  # noqa
                it.update(present=True, reason=f"無法讀取：{type(e).__name__}")
                if k in REQUIRED:
                    out["missing_required"].append(f"{k}.csv(unreadable)")
        out["items"][k] = it
    return out


def read_source_tag(data_dir):
    fp = os.path.join(data_dir, "DATA_SOURCE.txt")
    if not os.path.isfile(fp):
        return "UNKNOWN"
    with open(fp, encoding="utf-8") as fh:
        txt = fh.read().strip()
    return txt.split()[0] if txt else "UNKNOWN"


def load_dir(data_dir):
    av = availability(data_dir)
    if av["missing_required"]:
        raise DataMissing("缺少必要資料：" + "；".join(av["missing_required"]))
    fr = {k: pd.read_csv(os.path.join(data_dir, f"{k}.csv"), dtype={"symbol": str}, low_memory=False) for k in REQUIRED}
    op = os.path.join(data_dir, "order_events.csv")
    fr["order_events"] = pd.read_csv(op, dtype={"symbol": str}, low_memory=False) if os.path.isfile(op) else None
    return fr, read_source_tag(data_dir)


# ───────────────────────── 儲存層 ─────────────────────────
class Store:
    """清理後資料與索引。所有查詢都以（symbol,date）為鍵；不修改輸入。"""

    def __init__(self, frames: dict, P: Params):
        for k in REQUIRED:
            if k not in frames or not isinstance(frames[k], pd.DataFrame):
                raise DataMissing(f"缺 {k}")
        self.P = P
        q = self.quarantine = {}
        self.universe = clean_universe(frames["universe"], q)
        self.pit_flags = _pit_flags(frames["universe"])
        daily = clean_daily(frames["daily"], self.universe, q)
        u1 = self.universe.drop_duplicates("symbol", keep="first").set_index("symbol")
        self.uinfo = u1
        m = daily.merge(u1[["list_date", "delist_date"]], left_on="symbol", right_index=True, how="left")
        notin = m["list_date"].isna() & ~m["symbol"].isin(u1.index)
        out = (m["list_date"].notna() & (m["date"] < m["list_date"])) | (m["delist_date"].notna() & (m["date"] > m["delist_date"]))
        q["daily_NOT_IN_UNIVERSE"] = int(notin.sum()); q["daily_OUTSIDE_MEMBERSHIP"] = int((out & ~notin).sum())
        self.daily = m[~notin & ~out][DAILY_COLS].reset_index(drop=True)
        self.cal = sorted(pd.unique(self.daily["date"]))
        self.cidx = {d: i for i, d in enumerate(self.cal)}
        self.auction = self._split(clean_book(frames["auction_snapshots"], "auction_snapshots", None, q))
        self.quotes = self._split(clean_book(frames["quotes"], "quotes", None, q))
        self.trades = self._split(clean_trades(frames["trades"], q))
        op = clean_opening(frames["opening_status"], q)
        self.opening = {(r.symbol, r.date): r for r in op.itertuples(index=False)}
        self.orders = self._split(clean_orders(frames["order_events"], q)) if frames.get("order_events") is not None else None
        self.dfeat = daily_features(self.daily, self.cidx, P)
        self.daily_by = {k: g.set_index("date") for k, g in self.daily.groupby("symbol", sort=True)}
        self.regime = self._regime()

    @staticmethod
    def _split(df):
        return {k: g.reset_index(drop=True) for k, g in df.groupby(["symbol", "date"], sort=False)}

    def _regime(self):
        d = self.daily.sort_values(["symbol", "date"]).copy()
        d["prev"] = d.groupby("symbol")["close"].shift(1)
        d["pcal"] = d.groupby("symbol")["date"].shift(1).map(self.cidx)
        d["ccal"] = d["date"].map(self.cidx)
        d = d[(d["ccal"] - d["pcal"]) == 1]
        b = (d["close"] > d["prev"]).groupby(d["date"]).mean()
        return {k: ("broad_up" if v >= 0.5 else "broad_down") for k, v in b.items()}

    def member(self, sym, d):
        if sym not in self.uinfo.index:
            return False
        r = self.uinfo.loc[sym]
        return not ((pd.notna(r["list_date"]) and d < r["list_date"]) or (pd.notna(r["delist_date"]) and d > r["delist_date"]))

    def stratum(self, sym, d):
        u = self.universe[self.universe["symbol"] == sym]
        if u.empty:
            return "unknown"
        if self.pit_flags:
            fd = _date(u["flag_date"]) if "flag_date" in u.columns else None
            u = u[(fd <= d) | fd.isna()].sort_values("flag_date")
            if u.empty:
                return "normal"
        r = u.iloc[-1]
        return "disposition" if r["disposition_flag"] else ("altered" if r["altered_trading_flag"] else "normal")


def daily_features(daily: pd.DataFrame, cidx: dict, P: Params) -> pd.DataFrame:
    """每個（symbol,date）的『截至該日收盤』因果特徵；任何視窗含 volume<=0/NaN/±Inf、價格非法或日期不連續 → feat_ok=False。"""
    rows = []
    for sym, g in daily.groupby("symbol", sort=True):
        c = g["close"].to_numpy(float); v = g["volume"].to_numpy(float); u = g["upper_limit_price"].to_numpy(float)
        tv = g["turnover_value"].to_numpy(float); dts = g["date"].to_numpy()
        ci = np.array([cidx.get(pd.Timestamp(x), -10 ** 9) for x in dts])
        for i in range(len(g)):
            r = {"symbol": sym, "date": pd.Timestamp(dts[i]), "turnover": tv[i], "close": c[i], "feat_ok": False}
            if i >= 25 and ci[i] - ci[i - 25] == 25:
                cw, vw = c[i - 25:i + 1], v[i - 25:i + 1]
                if np.isfinite(cw).all() and (cw > 0).all() and np.isfinite(vw).all() and (vw > 0).all():
                    med20 = float(np.median(v[i - 20:i])); med_prev = float(np.median(v[i - 24:i - 4]))
                    rets = c[i - 5:i + 1] / c[i - 6:i] - 1.0
                    ma = lambda k, j: float(np.mean(c[j - k + 1:j + 1]))  # noqa: E731
                    r.update(feat_ok=True, ret1=float(c[i] / c[i - 1] - 1), relvol=float(v[i] / med20),
                             ratio5=float(np.mean(v[i - 4:i + 1]) / med_prev),
                             slope5=float((-2 * c[i - 4] - c[i - 3] + c[i - 1] + 2 * c[i]) / 10.0 / np.mean(c[i - 4:i + 1])),
                             pos_days=int((rets > 0).sum()), max_early=float(rets[:4].max()), cum5=float(c[i] / c[i - 5] - 1),
                             ma5_up=ma(5, i) > ma(5, i - 1), ma10_up=ma(10, i) > ma(10, i - 1), ma20_up=ma(20, i) > ma(20, i - 1),
                             ma_stack=bool(ma(5, i) > ma(10, i) > ma(20, i)),
                             limit_close=bool(np.isfinite(u[i]) and abs(c[i] - u[i]) <= EPS * max(1.0, u[i])))
            rows.append(r)
    df = pd.DataFrame(rows)
    return df.set_index(["symbol", "date"]) if len(df) else pd.DataFrame(columns=["symbol", "date"]).set_index(["symbol", "date"])


# ───────────────────────── 8:55 試撮 / 開盤 / 9:00~9:04:59 特徵 ─────────────────────────
def _book_sums(b: pd.DataFrame):
    bq = b[[f"bid_qty_{i}" for i in LV]].to_numpy(float).sum(axis=1)
    aq = b[[f"ask_qty_{i}" for i in LV]].to_numpy(float).sum(axis=1)
    return bq, aq


def _imb(bq, aq):
    den = bq + aq
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(den > 0, (bq - aq) / den, np.nan)


def auction_features(auc: pd.DataFrame | None, close_prev: float, hist_vols, P: Params) -> dict:
    """只使用 timestamp<=8:55:00 的最新快照；8:55~8:59:59 的後續路徑另存（穩定度）。回傳 dict，reasons 列缺口。"""
    r = {"ok": False, "reasons": [], "gap855": np.nan, "volratio855": np.nan, "imb855": np.nan, "max_abs_drift": np.nan,
         "vol_drift": np.nan, "depth_change": np.nan, "n_tail": 0}
    if auc is None or len(auc) == 0:
        r["reasons"].append("AUCTION_MISSING"); return r
    t = auc["sod"].to_numpy(float)
    k = int(np.searchsorted(t, S_855, side="right")) - 1
    if k < 0 or S_855 - t[k] > P.max_stale_s:
        r["reasons"].append("AUCTION_855_MISSING_OR_STALE"); return r
    row = auc.iloc[k]
    p0 = float(row["indicative_price"])
    if not (np.isfinite(p0) and p0 > 0 and np.isfinite(close_prev) and close_prev > 0):
        r["reasons"].append("AUCTION_855_INVALID_PRICE"); return r
    r["gap855"] = p0 / close_prev - 1.0
    bq, aq = _book_sums(auc.iloc[[k]])
    r["imb855"] = float(_imb(bq, aq)[0])
    if not np.isfinite(r["imb855"]):
        r["reasons"].append("BOOK_EMPTY_855")
    hv = np.asarray([x for x in hist_vols if np.isfinite(x)], float)
    if len(hv) >= P.min_hist_days and np.median(hv) > 0:
        r["volratio855"] = float(row["indicative_volume"]) / float(np.median(hv))
    else:
        r["reasons"].append("NO_HISTORICAL_SAME_TIME_VOLUME")
    tail = auc[(auc["sod"] > S_855) & (auc["sod"] < S_900)]
    r["n_tail"] = int(len(tail))
    if len(tail) == 0 or S_900 - tail["sod"].iloc[-1] > P.max_stale_s:
        r["reasons"].append("AUCTION_TAIL_MISSING")
    else:
        pp = tail["indicative_price"].to_numpy(float)
        r["max_abs_drift"] = float(np.max(np.abs(pp / p0 - 1.0)))
        v0 = float(row["indicative_volume"]); v1 = float(tail["indicative_volume"].iloc[-1])
        r["vol_drift"] = (v1 / v0 - 1.0) if v0 > 0 else np.nan
        b1, a1 = _book_sums(tail.iloc[[-1]]); b0, a0 = _book_sums(auc.iloc[[k]])
        d0 = float(b0[0] + a0[0]); d1 = float(b1[0] + a1[0])
        r["depth_change"] = (d1 / d0 - 1.0) if d0 > 0 else np.nan
    r["ok"] = bool(np.isfinite(r["gap855"]) and np.isfinite(r["imb855"]) and np.isfinite(r["max_abs_drift"]))
    return r


def order_features(orders: pd.DataFrame | None, P: Params, lo: float, hi: float) -> dict:
    """撤改比例與 spoofing 風險旗標；沒有 order-level 資料 → 全 None，不推測。"""
    if orders is None:
        return {"cancel_ratio": None, "spoofing_warning": None, "has_order_data": False}
    w = orders[(orders["sod"] >= lo) & (orders["sod"] < hi)]
    add = float(w.loc[w["action"] == "add", "quantity"].sum())
    chg = float(w.loc[w["action"].isin(["cancel", "modify"]), "quantity"].sum())
    ratio = (chg / add) if add > 0 else None
    spoof = False
    bids = w[(w["action"] == "add") & (w["side"].isin(["bid", "buy"]))]
    if len(bids):
        thr = P.spoof_mult * float(np.median(bids["quantity"]))
        for r in bids[bids["quantity"] >= thr].itertuples(index=False):
            c = w[(w["order_id"] == r.order_id) & (w["action"] == "cancel") & (w["sod"] >= r.sod) & (w["sod"] - r.sod <= P.spoof_cancel_s)]
            if len(c):
                spoof = True; break
    return {"cancel_ratio": ratio, "spoofing_warning": spoof, "has_order_data": True}


def classify_trades(tr: pd.DataFrame, qt: pd.DataFrame | None, open_sec: float, opening_price: float, P: Params) -> np.ndarray:
    """+1 主動買 / −1 主動賣 / 0 unknown。開盤集合競價成交（t==實際開盤時間且價==開盤價）、無有效報價 → unknown，不強制歸類。
    規則：成交價 vs 前一筆報價中價（報價需嚴格早於成交且未過期）；等於中價時用 tick test，仍無法判斷 → unknown。"""
    t = tr["sod"].to_numpy(float); p = tr["price"].to_numpy(float)
    side = np.zeros(len(tr), int)
    qtm = None
    if qt is not None and len(qt):
        qtm = (qt["sod"].to_numpy(float), qt["bid_price_1"].to_numpy(float), qt["ask_price_1"].to_numpy(float))
    last_p, last_dir = None, 0
    for i in range(len(tr)):
        auction = np.isfinite(open_sec) and abs(t[i] - open_sec) < 1e-9 and np.isfinite(opening_price) and abs(p[i] - opening_price) < 1e-9
        d = 0
        if not auction and qtm is not None:
            j = int(np.searchsorted(qtm[0], t[i], side="left")) - 1  # 嚴格早於
            if j >= 0 and t[i] - qtm[0][j] <= P.quote_stale_s and qtm[1][j] > 0 and qtm[2][j] >= qtm[1][j] > 0:
                mid = (qtm[1][j] + qtm[2][j]) / 2.0
                if p[i] > mid + 1e-12:
                    d = 1
                elif p[i] < mid - 1e-12:
                    d = -1
                elif last_p is not None and last_dir != 0:
                    d = last_dir
        side[i] = d
        if last_p is None or p[i] != last_p:
            last_dir = 0 if last_p is None else (1 if p[i] > last_p else -1)
        last_p = p[i]
    return side


def activity_features(tr, qt, orders, open_sec, opening_price, hist_notional, hist_bidmax, P: Params) -> dict:
    """9:00:00~9:04:59 的 7 項資金活躍度；資料不足 → NaN 並列 reasons（fail-closed，不推測）。"""
    r = {"ok": False, "reasons": [], "executed_notional_5m": np.nan, "relative_opening_notional": np.nan,
         "aggressor_buy_ratio": np.nan, "unknown_share": np.nan, "book_imbalance_5m": np.nan,
         "large_bid_percentile": np.nan, "cancellation_ratio": None, "spoofing_warning": None}
    if tr is None or len(tr) == 0:
        r["reasons"].append("NO_OPENING_TRADES"); return r
    w = tr[(tr["sod"] >= S_900) & (tr["sod"] < S_905)]
    if len(w) == 0:
        r["reasons"].append("NO_OPENING_TRADES"); return r
    notional = float((w["price"] * w["quantity"]).sum())
    r["executed_notional_5m"] = notional
    hn = np.asarray([x for x in hist_notional if np.isfinite(x)], float)
    if len(hn) >= P.min_hist_days and np.median(hn) > 0:
        r["relative_opening_notional"] = notional / float(np.median(hn))
    else:
        r["reasons"].append("NO_HISTORY_OPENING_NOTIONAL")
    side = classify_trades(w, qt, open_sec, opening_price, P)
    nv = (w["price"] * w["quantity"]).to_numpy(float)
    buy, sell, unk = nv[side == 1].sum(), nv[side == -1].sum(), nv[side == 0].sum()
    r["unknown_share"] = float(unk / nv.sum())
    if (buy + sell) > 0 and (1 - r["unknown_share"]) >= P.classified_min:
        r["aggressor_buy_ratio"] = float(buy / (buy + sell))
    else:
        r["reasons"].append("TOO_MANY_UNCLASSIFIED_TRADES")
    if qt is None or len(qt) == 0:
        r["reasons"].append("NO_QUOTES")
    else:
        q = qt[qt["sod"] < S_905]
        pre = q[q["sod"] < S_900]; inw = q[(q["sod"] >= S_900)]
        seg_t, seg_b = [], []
        if len(pre) and S_900 - pre["sod"].iloc[-1] <= P.quote_stale_s:
            seg_t.append(S_900); seg_b.append(pre.iloc[[-1]])
        if len(inw):
            seg_t += list(inw["sod"].to_numpy(float)); seg_b.append(inw)
        if seg_t:
            bt = pd.concat(seg_b); bq, aq = _book_sums(bt); im = _imb(bq, aq)
            ts = np.array(seg_t + [S_905]); dur = np.diff(ts)
            ok = np.isfinite(im) & (dur > 0)
            if ok.any():
                r["book_imbalance_5m"] = float(np.sum(im[ok] * dur[ok]) / np.sum(dur[ok]))
            lm = float(np.max(bt[[f"bid_qty_{i}" for i in LV]].to_numpy(float))) if len(inw) else np.nan
            hb = np.asarray([x for x in hist_bidmax if np.isfinite(x)], float)
            if np.isfinite(lm) and len(hb) >= P.min_hist_days:
                r["large_bid_percentile"] = float(np.mean(hb <= lm))
            else:
                r["reasons"].append("NO_HISTORY_LARGE_BID")
        if not np.isfinite(r["book_imbalance_5m"]):
            r["reasons"].append("NO_BOOK_IMBALANCE_5M")
    r.update({k: v for k, v in order_features(orders, P, S_900, S_905).items() if k in ("cancel_ratio", "spoofing_warning")})
    r["ok"] = bool(all(np.isfinite(r[k]) for k in ("relative_opening_notional", "aggressor_buy_ratio", "book_imbalance_5m", "large_bid_percentile")))
    return r


# ───────────────────────── 成交模擬與標籤（兩種進場模型） ─────────────────────────
def _ask_empty(qt: pd.DataFrame | None, t: float, P: Params):
    """回傳 True=賣方無單、False=有賣單、None=無法判斷（無報價）。使用 timestamp<=t 的最新報價。"""
    if qt is None or len(qt) == 0:
        return None
    s = qt["sod"].to_numpy(float)
    j = int(np.searchsorted(s, t, side="right")) - 1
    if j < 0 or t - s[j] > P.quote_stale_s:
        return None
    a, aq = float(qt["ask_price_1"].iloc[j]), float(qt["ask_qty_1"].iloc[j])
    return bool((not np.isfinite(a)) or a <= 0 or aq <= 0)


def _labels(tr: pd.DataFrame, i0: int, entry_t: float, entry: float, upper: float, close_px_exit: float, c: dict, P: Params) -> dict:
    """i0=第一筆『進場後』逐筆的索引。只用進場後逐筆計算標籤。"""
    post = tr.iloc[i0:]
    post = post[post["sod"] <= S_1330]
    if len(post) == 0:
        return {"label_valid": False, "label_reason": "NO_POST_ENTRY_TRADES"}
    p = post["price"].to_numpy(float); t = post["sod"].to_numpy(float)
    hit = np.isfinite(upper) & (p >= upper * (1 - EPS))
    out = {"label_valid": True, "label_reason": "", "hit": bool(hit.any()),
           "time_to_limit_up": float(t[np.argmax(hit)] - entry_t) if hit.any() else np.nan,
           "mfe": float(p.max() / entry - 1), "mae": float(p.min() / entry - 1)}
    for tag, sec in (("ret10m", 600), ("ret30m", 1800)):
        m = t <= entry_t + sec
        out[tag] = float(p[m][-1] / entry - 1) if m.any() and entry_t + sec <= S_1330 else np.nan
    cp = float(p[-1])
    out["close_ret"] = float(cp / entry - 1)
    out["net_close_ret"] = float(cp * (1 - P.slip) / entry - 1 - 2 * c["fee_per_side"] - c["daytrade_tax"])
    peak = np.maximum.accumulate(np.maximum(p, entry))
    out["intraday_mdd"] = float((p / peak - 1).min())
    out["stop_touched"] = bool(out["mae"] <= -P.stop_obs)
    return out


def simulate_day(tr, qt, upper: float, date, ref_open: float, P: Params) -> dict:
    """9:05 研究訊號之後的成交與標籤。回傳 {'raw_limit_up_hit', 'M1': {...}, 'M2': {...}}；UNFILLED 絕不計為成功買進。"""
    base = {"raw_limit_up_hit": False}
    c = cost_for(date)
    res = {"M1": {"status": "UNFILLED", "reason": ""}, "M2": {"status": "UNFILLED", "reason": ""}}
    if tr is None or len(tr) == 0:
        for m in MODELS:
            res[m]["reason"] = "NO_TRADES_DATA"
        return {**base, **res}
    t = tr["sod"].to_numpy(float); p = tr["price"].to_numpy(float); q = tr["quantity"].to_numpy(float)
    has_lim = np.isfinite(upper) and upper > 0
    if has_lim:
        base["raw_limit_up_hit"] = bool(((t >= S_905) & (t <= S_1330) & (p >= upper * (1 - EPS))).any())
    if c is None:
        for m in MODELS:
            res[m]["reason"] = "COST_UNDEFINED"
        return {**base, **res}
    if not has_lim:
        for m in MODELS:
            res[m]["reason"] = "NO_UPPER_LIMIT_PRICE"
        return {**base, **res}
    pre = np.flatnonzero(t < S_905)
    ref = float(p[pre[-1]]) if len(pre) else (ref_open if np.isfinite(ref_open) else np.nan)
    if not np.isfinite(ref):
        for m in MODELS:
            res[m]["reason"] = "NO_REFERENCE_PRICE"
        return {**base, **res}
    # 訊號當下已鎖漲停且無賣單 → 不得假設成交
    if ref >= upper * (1 - EPS):
        ae = _ask_empty(qt, S_905, P)
        if ae is None or ae:
            for m in MODELS:
                res[m]["reason"] = "LOCKED_NO_ASK" if ae else "LOCKED_UNKNOWN_BOOK"
            return {**base, **res}
    w1 = np.flatnonzero((t >= S_905) & (t < S_906))
    wvol = float(q[w1].sum()) if len(w1) else 0.0
    day_close_exit = None

    def cap_ok(price, vol):
        return math.floor(P.order_notional / price) <= P.cap_frac * vol

    # M1：9:05:00 後第一筆實際成交
    post = np.flatnonzero((t >= S_905) & (t <= S_1330))
    if len(post) == 0:
        res["M1"]["reason"] = "NO_TRADE_AFTER_905"
    else:
        k = int(post[0]); px = float(p[k])
        if px / ref - 1 > P.max_slip_gap:
            res["M1"]["reason"] = "SLIP_EXCEEDED"
        elif px >= upper * (1 - EPS) and _ask_empty(qt, float(t[k]), P) in (True, None):
            res["M1"]["reason"] = "LOCKED_NO_ASK"
        else:
            ent = min(px * (1 + P.slip), upper)
            m1vol = float(q[(t >= t[k]) & (t < t[k] + 60.0)].sum())   # 進場後 60 秒內成交量
            if not cap_ok(ent, m1vol):
                res["M1"]["reason"] = "CAPACITY"
            else:
                lab = _labels(tr, k + 1, float(t[k]), ent, upper, 0, c, P)
                res["M1"] = {"status": "FILLED", "entry_price": ent, "entry_sod": float(t[k]), "reason": "", **lab}
    # M2：9:05:00~9:05:59 VWAP
    if len(w1) == 0:
        res["M2"]["reason"] = "NO_TRADE_IN_WINDOW"
    else:
        vw = float((p[w1] * q[w1]).sum() / q[w1].sum())
        if vw / ref - 1 > P.max_slip_gap:
            res["M2"]["reason"] = "SLIP_EXCEEDED"
        elif p[w1[-1]] >= upper * (1 - EPS) and _ask_empty(qt, float(t[w1[-1]]), P) in (True, None):
            res["M2"]["reason"] = "LOCKED_NO_ASK"
        else:
            ent = min(vw * (1 + P.slip), upper)
            if not cap_ok(ent, wvol):
                res["M2"]["reason"] = "CAPACITY"
            else:
                i0 = int(np.searchsorted(t, S_906, side="left"))
                lab = _labels(tr, i0, S_906, ent, upper, 0, c, P)
                res["M2"] = {"status": "FILLED", "entry_price": ent, "entry_sod": S_906, "reason": "", **lab}
    for m in MODELS:
        if res[m]["status"] == "FILLED" and not res[m].get("label_valid", False):
            res[m] = {"status": "FILLED_LABEL_INVALID", "reason": res[m].get("label_reason", "")}
    return {**base, **res}


# ───────────────────────── 候選池、分組與評估 ─────────────────────────
def _hist(store: Store, sym, T, fn, P: Params):
    i = store.cidx.get(T)
    if i is None:
        return []
    return [fn(sym, d) for d in store.cal[max(0, i - P.hist_days):i]]


def _h_indvol(store, P):
    def f(sym, d):
        a = store.auction.get((sym, d))
        if a is None:
            return np.nan
        a = a[a["sod"] <= S_855]
        if len(a) == 0 or S_855 - a["sod"].iloc[-1] > P.max_stale_s:
            return np.nan
        return float(a["indicative_volume"].iloc[-1])
    return f


def _h_notional(store):
    def f(sym, d):
        t = store.trades.get((sym, d))
        if t is None:
            return np.nan
        w = t[(t["sod"] >= S_900) & (t["sod"] < S_905)]
        return float((w["price"] * w["quantity"]).sum()) if len(w) else np.nan
    return f


def _h_bidmax(store):
    def f(sym, d):
        q = store.quotes.get((sym, d))
        if q is None:
            return np.nan
        w = q[(q["sod"] >= S_900) & (q["sod"] < S_905)]
        return float(np.max(w[[f"bid_qty_{i}" for i in LV]].to_numpy(float))) if len(w) else np.nan
    return f


def prev_type(r, P: Params) -> str:
    if r.get("limit_close"):
        if r["relvol"] <= P.low_vol_limit_ratio:
            return "limit_up_low_volume"
        return "limit_up_explosive" if r["relvol"] > P.explosion_thr else "limit_up_other"
    return "normal_up"


def day_candidates(store: Store, P: Params, T) -> tuple[list, list]:
    """回傳 (pool_rows, universe_rows)。只使用 date<=T-1 的日線與 T 日 9:05 以前的資料。"""
    i = store.cidx.get(T)
    if i is None or i < 1:
        return [], []
    d = store.cal[i - 1]
    try:
        fx = store.dfeat.xs(d, level="date")
    except KeyError:
        return [], []
    fx = fx[fx["feat_ok"] == True]  # noqa: E712
    fx = fx[fx["ret1"] > 0] if len(fx) else fx
    h_iv, h_nt, h_bm = _h_indvol(store, P), _h_notional(store), _h_bidmax(store)
    pool_rows, uni_rows = [], []

    def enrich(sym, r, stratum, rk):
        row = {"date": T, "symbol": sym, "stratum": stratum, "industry": str(store.uinfo.loc[sym, "industry"]) if sym in store.uinfo.index else "UNKNOWN",
               "prev_close": float(r["close"]), "turnover": float(r["turnover"]), **rk}
        for k in ("ret1", "relvol", "ratio5", "slope5", "pos_days", "max_early", "cum5", "ma5_up", "ma10_up", "ma20_up", "ma_stack", "limit_close"):
            row[k] = r[k]
        row["prev_type"] = prev_type(row, P)
        row["regime"] = store.regime.get(d, "unknown")
        op = store.opening.get((sym, T))
        if op is None:
            row["open_status"] = "NO_OPENING_STATUS"; return row
        if op.delayed:
            row["open_status"] = "DELAYED"; row["delayed_open_sec"] = op.open_sec; return row
        row["open_status"] = "OPEN"; row["open_price"] = float(op.opening_price); row["open_sec"] = float(op.open_sec)
        row["gap"] = row["open_price"] / row["prev_close"] - 1.0
        return row

    # 全體（A 組抽樣母體）：feat_ok 且成員
    for sym, r in fx.iterrows():
        if not store.member(sym, T):
            continue
        op = store.opening.get((sym, T))
        if op is not None and not op.delayed:
            uni_rows.append({"date": T, "symbol": sym, "turnover": float(r["turnover"]),
                             "gap": float(op.opening_price) / float(r["close"]) - 1.0, "stratum": store.stratum(sym, d)})
    cand = [(sym, r) for sym, r in fx.iterrows() if store.member(sym, T)]
    by_st = {s: [] for s in STRATA}
    for sym, r in cand:
        s = store.stratum(sym, d)
        if s in by_st:
            by_st[s].append((sym, r))
    for st, items in by_st.items():
        if not items:
            continue
        items.sort(key=lambda x: (-x[1]["ret1"], x[0]))
        top = items[:P.gain_top_n]
        key = (lambda x: (-x[1]["turnover"], x[0])) if P.pool_method == "turnover" else (lambda x: (-x[1]["relvol"], x[0]))
        tn_rank = {s: k + 1 for k, (s, _) in enumerate(sorted(top, key=lambda x: (-x[1]["turnover"], x[0])))}
        rv_rank = {s: k + 1 for k, (s, _) in enumerate(sorted(top, key=lambda x: (-x[1]["relvol"], x[0])))}
        gn_rank = {s: k + 1 for k, (s, _) in enumerate(top)}
        for sym, r in sorted(top, key=key)[:P.pool_n]:
            row = enrich(sym, r, st, {"rank_gain": gn_rank[sym], "rank_turnover": tn_rank[sym], "rank_relvol": rv_rank[sym]})
            if row["open_status"] == "OPEN":
                a = store.auction.get((sym, T))
                a = a[a["sod"] < S_900] if a is not None else None
                af = auction_features(a, row["prev_close"], _hist(store, sym, T, h_iv, P), P)
                tr = store.trades.get((sym, T)); tr = tr[tr["sod"] < S_905] if tr is not None else None
                qt = store.quotes.get((sym, T)); qt = qt[qt["sod"] < S_905] if qt is not None else None
                od = store.orders.get((sym, T)) if store.orders is not None else None
                od = od[od["sod"] < S_905] if od is not None else None
                if store.orders is None:
                    od = None
                act = activity_features(tr, qt, od if store.orders is not None else None, row["open_sec"], row["open_price"],
                                        _hist(store, sym, T, h_nt, P), _hist(store, sym, T, h_bm, P), P)
                for k in ("gap855", "volratio855", "imb855", "max_abs_drift", "vol_drift", "depth_change"):
                    row[k] = af[k]
                row["auc_ok"], row["auc_reasons"] = af["ok"], ";".join(af["reasons"])
                for k in ("executed_notional_5m", "relative_opening_notional", "aggressor_buy_ratio", "unknown_share",
                          "book_imbalance_5m", "large_bid_percentile", "cancellation_ratio", "spoofing_warning"):
                    row[k] = act[k]
                row["act_ok"], row["act_reasons"] = act["ok"], ";".join(act["reasons"])
            pool_rows.append(row)
    return pool_rows, uni_rows


def _pct_rank(s: pd.Series) -> pd.Series:
    n = int(s.notna().sum())
    if n <= 1:
        return s.where(s.isna(), 1.0)
    return (s.rank(method="average") - 1) / (n - 1)


def select_groups(df: pd.DataFrame, P: Params) -> dict:
    """df：同一日同一分層的候選池列。回傳 {group: DataFrame(含 pick_rank)}；B=池內正常開盤者全部，C~F 各取分數前 pick_n。"""
    empty = {g: df.iloc[0:0].assign(pick_rank=pd.Series(dtype=int)) for g in "BCDEF"}
    if df.empty:
        return empty
    for c in ("gap", "gap855", "imb855", "max_abs_drift", "relative_opening_notional", "aggressor_buy_ratio",
              "book_imbalance_5m", "large_bid_percentile", "cum5", "slope5", "turnover"):
        if c not in df.columns:
            df[c] = np.nan
    for c in ("auc_ok", "act_ok"):
        if c not in df.columns:
            df[c] = False
    op = df[df["open_status"] == "OPEN"].copy()
    if op.empty:
        return empty
    op["c_tn"] = _pct_rank(op["turnover"]) if P.pool_method == "turnover" else _pct_rank(op["relvol"])
    op["c_tr"] = _pct_rank(op["slope5"]); op["c_bi"] = _pct_rank(op["imb855"]); op["c_st"] = _pct_rank(-op["max_abs_drift"])
    w = WEIGHT_SETS[P.weights]

    def score(x, comps):
        ws = [(w[k], f"c_{n}") for k, n in enumerate(("tn", "tr", "bi", "st")) if n in comps and w[k] > 0] or [(1, "c_tn")]
        tot = sum(a for a, _ in ws)
        return sum(a * x[b].fillna(-1.0) for a, b in ws) / tot

    def pick(x, comps):
        if x.empty:
            return x.assign(pick_rank=pd.Series(dtype=int))
        x = x.assign(score=score(x, comps)).sort_values(["score", "symbol"], ascending=[False, True], kind="mergesort")
        return x.head(P.pick_n).assign(pick_rank=range(1, min(len(x), P.pick_n) + 1))

    slow = (op["slope5"] > 0) & (op["pos_days"] >= 3) & (op["max_early"] <= P.spike_thr) & op["cum5"].between(P.cum5_lo, P.cum5_hi)
    sve = op["ratio5"].between(P.vol_exp_lo, P.vol_exp_hi)
    nex = op["relvol"] <= P.explosion_thr
    mar = op["ma5_up"].astype(bool) & op["ma10_up"].astype(bool) & op["ma20_up"].astype(bool)
    d5 = slow & sve & nex & mar
    e_ok = op["auc_ok"].astype(bool) & (op["gap855"] >= P.g855_min) & (op["imb855"] >= 0) & (op["max_abs_drift"] <= P.drift_max)
    f_ok = op["act_ok"].astype(bool) & (op["relative_opening_notional"] >= P.r_min) & (op["aggressor_buy_ratio"] >= P.aggr_min) \
        & (op["book_imbalance_5m"] >= P.imb5_min) & (op["large_bid_percentile"] >= P.large_bid_pct_min)
    cmask = op["gap"].between(P.gap_lo, P.gap_hi)
    out = {"B": op.assign(pick_rank=range(1, len(op) + 1))}
    out["C"] = pick(op[cmask], ("tn",))
    out["D"] = pick(op[cmask & d5], ("tn", "tr"))
    out["E"] = pick(op[cmask & d5 & e_ok], ("tn", "tr", "bi", "st"))
    out["F"] = pick(op[cmask & d5 & e_ok & f_ok], ("tn", "tr", "bi", "st"))
    return out


class Runner:
    """快取每日候選與成交模擬；不同設定（權重/門檻/±20%）共用同一份模擬結果。"""

    def __init__(self, store: Store, P: Params):
        self.s, self.P = store, P
        self._cand, self._sim = {}, {}

    def cands(self, T):
        if T not in self._cand:
            self._cand[T] = day_candidates(self.s, self.P, T)
        return self._cand[T]

    def sim(self, sym, T, upper, ref_open):
        k = (sym, T)
        if k not in self._sim:
            tr, qt = self.s.trades.get(k), self.s.quotes.get(k)
            self._sim[k] = simulate_day(tr, qt, upper, T, ref_open, self.P)
        return self._sim[k]

    def upper(self, sym, T):
        try:
            return float(self.s.daily_by[sym].loc[T, "upper_limit_price"])
        except Exception:
            return np.nan

    def events(self, P: Params, dates) -> pd.DataFrame:
        rows = []
        for T in dates:
            pool, uni = self.cands(T)
            if not pool:
                continue
            allpool = pd.DataFrame(pool)
            picked_C = []
            for st in STRATA:
                sub = allpool[allpool["stratum"] == st].copy()
                if sub.empty:
                    continue
                g = select_groups(sub, P)
                for name, x in g.items():
                    for r in x.to_dict("records"):
                        r["group"] = name; rows.append(r)
                    if name == "C":
                        picked_C = [(r["symbol"], r["prev_close"], r["turnover"], r["gap"]) for r in x.to_dict("records")] if st == "normal" else picked_C
            # A：同日、同流動性分位、同高開區間的隨機股票，數量與 C 相同
            if uni and picked_C:
                u = pd.DataFrame(uni); u = u[u["stratum"] == "normal"]
                u = u[u["gap"].between(P.gap_lo, P.gap_hi) & ~u["symbol"].isin([c[0] for c in picked_C])].copy()
                if len(u):
                    u["q"] = pd.qcut(u["turnover"].rank(method="first"), q=min(5, len(u)), labels=False, duplicates="drop")
                    allu = pd.DataFrame(uni); allu = allu[allu["stratum"] == "normal"]
                    allu["q"] = pd.qcut(allu["turnover"].rank(method="first"), q=min(5, len(allu)), labels=False, duplicates="drop")
                    qmap = dict(zip(allu["symbol"], allu["q"]))
                    rng = np.random.default_rng([P.seed, int(pd.Timestamp(T).strftime("%Y%m%d"))])
                    used = set()
                    for (sym, pc, tv, gp) in picked_C:
                        qq = qmap.get(sym)
                        opts = sorted(u[(u["q"] == qq) & ~u["symbol"].isin(used)]["symbol"])
                        if not opts:
                            continue
                        s2 = opts[int(rng.integers(len(opts)))]; used.add(s2)
                        r = u[u["symbol"] == s2].iloc[0]
                        op = self.s.opening[(s2, T)]
                        rows.append({"date": T, "symbol": s2, "stratum": "normal", "industry": str(self.s.uinfo.loc[s2, "industry"]),
                                     "group": "A", "pick_rank": len(used), "gap": float(r["gap"]), "open_status": "OPEN",
                                     "open_price": float(op.opening_price), "prev_type": "n/a", "regime": self.s.regime.get(self.s.cal[self.s.cidx[T] - 1], "unknown"),
                                     "turnover": float(r["turnover"])})
        if not rows:
            return pd.DataFrame()
        ev = pd.DataFrame(rows)
        sims = [self.sim(r.symbol, r.date, self.upper(r.symbol, r.date), getattr(r, "open_price", np.nan)) for r in ev.itertuples(index=False)]
        ev["raw_hit"] = [s["raw_limit_up_hit"] for s in sims]
        for m in MODELS:
            L = [s[m] for s in sims]
            ev[f"{m}_status"] = [x.get("status") for x in L]
            ev[f"{m}_reason"] = [x.get("reason", "") for x in L]
            for k in ("entry_price", "hit", "time_to_limit_up", "mfe", "mae", "ret10m", "ret30m", "close_ret", "net_close_ret", "intraday_mdd", "stop_touched"):
                ev[f"{m}_{k}"] = [x.get(k, np.nan) for x in L]
        ev["month"] = pd.to_datetime(ev["date"]).dt.strftime("%Y-%m")
        # 事後（不得作為特徵）：隔日延續/反轉分層用
        ev["posthoc_day_continuation"] = [self._cont(r.symbol, r.date) for r in ev.itertuples(index=False)]
        return ev

    def _cont(self, sym, T):
        try:
            c1 = float(self.s.daily_by[sym].loc[T, "close"]); i = self.s.cidx[T]
            c0 = float(self.s.daily_by[sym].loc[self.s.cal[i - 1], "close"])
            return "continuation" if c1 > c0 else "reversal"
        except Exception:
            return "unknown"


# ───────────────────────── 指標、CI、判準 ─────────────────────────
def group_metrics(ev: pd.DataFrame, m: str) -> dict:
    n = len(ev)
    out = {"signals": n}
    if n == 0:
        out.update(filled=0, unfilled=0, label_invalid=0)
        return out
    st = ev[f"{m}_status"]
    f = ev[st == "FILLED"]
    out.update(filled=int(len(f)), unfilled=int((st == "UNFILLED").sum()), label_invalid=int((st == "FILLED_LABEL_INVALID").sum()),
               unfilled_reasons={k: int(v) for k, v in ev.loc[st == "UNFILLED", f"{m}_reason"].value_counts().items()},
               raw_limit_up_hit_rate=float(ev["raw_hit"].astype(bool).mean()))
    if len(f):
        h = f[f"{m}_hit"].astype(bool)
        out["executable_limit_up_hits"] = int(h.sum())
        out["executable_limit_up_hit_rate"] = float(h.mean())
        for k in ("time_to_limit_up", "mfe", "mae", "ret10m", "ret30m", "close_ret", "net_close_ret", "intraday_mdd"):
            v = pd.to_numeric(f[f"{m}_{k}"], errors="coerce")
            out[f"mean_{k}"] = float(v.mean()) if v.notna().any() else None
        out["stop_touched_rate"] = float(f[f"{m}_stop_touched"].astype(bool).mean())
    return out


def _boot(sub_by_day: list, P: Params):
    """sub_by_day：[(sum_a, n_a, sum_b, n_b)] 以交易日為單位的集群 bootstrap，固定 seed。"""
    a = np.asarray(sub_by_day, float)
    if len(a) == 0:
        return None
    rng = np.random.default_rng(P.seed)
    idx = rng.integers(0, len(a), size=(P.boot_n, len(a)))
    sa, na = a[:, 0][idx].sum(1), a[:, 1][idx].sum(1)
    with np.errstate(invalid="ignore", divide="ignore"):
        x = np.where(na > 0, sa / na, np.nan)
        if a.shape[1] > 2:
            sb, nb = a[:, 2][idx].sum(1), a[:, 3][idx].sum(1)
            x = x - np.where(nb > 0, sb / nb, np.nan)
    x = x[np.isfinite(x)]
    return None if len(x) < 10 else (float(np.percentile(x, 2.5)), float(np.percentile(x, 97.5)))


def _filled(ev, g, m):
    x = ev[(ev["group"] == g) & (ev[f"{m}_status"] == "FILLED")]
    return x


def criteria(ev: pd.DataFrame, m: str, P: Params) -> dict:
    F, D, B, C = (_filled(ev, g, m) for g in "FDBC")
    gm = {g: group_metrics(ev[ev["group"] == g], m) for g in "ABCDEF"}
    hr = lambda g: gm[g].get("executable_limit_up_hit_rate")  # noqa: E731
    def lift(a, b):
        return None if hr(a) is None or hr(b) is None else hr(a) - hr(b)
    chk = {}
    chk["filled_signals>=100"] = gm["F"].get("filled", 0) >= 100
    chk["executable_limit_up_hits>=20"] = gm["F"].get("executable_limit_up_hits", 0) >= 20
    l = lift("F", "D"); chk["hit_lift_vs_D>=10pp"] = l is not None and l >= 0.10
    chk["hit_lift_vs_B>0"] = (lift("F", "B") or 0) > 0
    chk["hit_lift_vs_C>0"] = (lift("F", "C") or 0) > 0
    chk["net_close_ret_mean>0"] = (gm["F"].get("mean_net_close_ret") or 0) > 0
    chk["mfe_improves_vs_D"] = gm["F"].get("mean_mfe") is not None and gm["D"].get("mean_mfe") is not None and gm["F"]["mean_mfe"] > gm["D"]["mean_mfe"]
    chk["mae_not_worse_vs_D"] = gm["F"].get("mean_mae") is not None and gm["D"].get("mean_mae") is not None and gm["F"]["mean_mae"] >= gm["D"]["mean_mae"]
    ci_ret = ci_lift = None
    if len(F):
        per = F.groupby("date")[f"{m}_net_close_ret"].agg(["sum", "count"]).to_numpy()
        ci_ret = _boot(per.tolist(), P)
        fd = F.groupby("date")[f"{m}_hit"].agg(lambda s: s.astype(bool).sum()).rename("fs").to_frame().join(F.groupby("date").size().rename("fn"))
        dd = D.groupby("date")[f"{m}_hit"].agg(lambda s: s.astype(bool).sum()).rename("ds").to_frame().join(D.groupby("date").size().rename("dn")) if len(D) else pd.DataFrame(columns=["ds", "dn"])
        j = fd.join(dd, how="outer").fillna(0)
        ci_lift = _boot(j[["fs", "fn", "ds", "dn"]].to_numpy().tolist(), P)
    chk["ci95_net_ret_excludes_zero_positive"] = ci_ret is not None and ci_ret[0] > 0
    chk["ci95_hit_lift_vs_D_excludes_zero_positive"] = ci_lift is not None and ci_lift[0] > 0
    chk["unfilled_excluded_from_returns"] = bool((ev.loc[ev[f"{m}_status"] != "FILLED", f"{m}_net_close_ret"].isna()).all()) if len(ev) else True
    dom = dominance(ev, m)
    chk["not_dominated_symbol_industry_month_regime"] = not any(v["dominated"] for v in dom.values())
    return {"checks": chk, "group_metrics": gm, "ci95_net_close_ret": ci_ret, "ci95_hit_lift_vs_D": ci_lift, "dominance": dom}


def dominance(ev: pd.DataFrame, m: str) -> dict:
    out = {}
    F = _filled(ev, "F", m); D = _filled(ev, "D", m)
    for dim in ("symbol", "industry", "month", "regime"):
        if F.empty:
            out[dim] = {"top_group": None, "dominated": True, "reason": "no_F_filled"}; continue
        top = F[dim].value_counts().idxmax()
        f2, d2 = F[F[dim] != top], D[D[dim] != top]
        lf = (f2[f"{m}_hit"].astype(bool).mean() - d2[f"{m}_hit"].astype(bool).mean()) if len(f2) and len(d2) else None
        nr = pd.to_numeric(f2[f"{m}_net_close_ret"], errors="coerce").mean() if len(f2) else None
        dom = lf is None or lf < 0.10 or nr is None or not (nr > 0)
        out[dim] = {"top_group": str(top), "top_share": float((F[dim] == top).mean()), "lift_without_top": None if lf is None else float(lf),
                    "net_ret_without_top": None if nr is None or pd.isna(nr) else float(nr), "dominated": bool(dom)}
    return out


def stratification(ev: pd.DataFrame, m: str) -> dict:
    out = {}
    for dim in ("stratum", "prev_type", "posthoc_day_continuation", "month", "industry", "symbol", "regime"):
        out[dim] = {}
        for g in "BCDEF":
            x = ev[ev["group"] == g]
            if x.empty or dim not in x.columns:
                continue
            out[dim][g] = {str(k): group_metrics(v, m) for k, v in x.groupby(dim)}
    return out


def lift_stat(ev: pd.DataFrame, min_f=30):
    """訓練/驗證用：F 與 D 的可成交漲停命中率差（兩模型平均）；樣本不足 → None。"""
    ls = []
    for m in MODELS:
        F, D = _filled(ev, "F", m), _filled(ev, "D", m)
        if len(F) < min_f or len(D) == 0:
            return None
        ls.append(F[f"{m}_hit"].astype(bool).mean() - D[f"{m}_hit"].astype(bool).mean())
    return float(np.mean(ls))


def _tamper(frames: dict, T0) -> dict:
    out = {k: (v.copy() if isinstance(v, pd.DataFrame) else v) for k, v in frames.items()}
    dd = out["daily"]; m = _date(dd["date"]) >= T0
    for c in ("open", "high", "low", "close", "volume", "turnover_value"):
        dd[c] = pd.to_numeric(dd[c], errors="coerce"); dd.loc[m, c] = dd.loc[m, c] * 3.7
    for k, cols in (("trades", ("price", "quantity")), ("quotes", [f"bid_qty_{i}" for i in LV] + [f"ask_qty_{i}" for i in LV])):
        d = out[k]; s = _sod(_ts(d["timestamp"])); mm = s >= S_905
        for c in cols:
            d[c] = pd.to_numeric(d[c], errors="coerce"); d.loc[mm, c] = d.loc[mm, c] * 2.9
    return out


def pit_check(frames: dict, P: Params, T0) -> bool:
    """未來竄改：T0 起的日線與每天 9:05 起的逐筆/五檔全部竄改，T0 以前（含）的候選與分組必須完全相同。"""
    a, b = Runner(Store(frames, P), P), Runner(Store(_tamper(frames, T0), P), P)
    for T in [d for d in a.s.cal if d <= T0]:
        ca, cb = a.cands(T), b.cands(T)
        if len(ca[0]) != len(cb[0]):
            return False
        for r1, r2 in zip(ca[0], cb[0]):
            for k in r1:
                v1, v2 = r1[k], r2.get(k)
                if isinstance(v1, float) and np.isnan(v1) and isinstance(v2, float) and np.isnan(v2):
                    continue
                if v1 != v2:
                    return False
    return True


def split_dates(cal, P, warm=26, include_final=True):
    """include_final=False 時完全不產生/不回傳最終保留區日期（鎖取得前不得讀取 final split）。"""
    d = [x for k, x in enumerate(cal) if k >= warm]
    n = len(d)
    if n < 30:
        raise ProbeError("可用交易日不足以做 60/20/20 切分")
    a, b = int(n * 0.6), int(n * 0.8)
    out = {"train": d[:a - 1], "validation": d[a:b - 1]}
    if include_final:
        out["final"] = d[b:]
    return out


def final_dates(cal, P, warm=26):
    """只在 final_run.lock 取得之後才可呼叫。"""
    return split_dates(cal, P, warm)["final"]


# ───────────────────────── final holdout 跨程序原子鎖 ─────────────────────────
class FinalLockError(ProbeError):
    """final holdout 鎖無法取得（已存在、損壞、目錄不可寫或未提供 out_dir）；一律拒絕，不讀 final。"""


FINAL_LOCK_NAME = "final_run.lock"
_TAIPEI = timezone(timedelta(hours=8))   # 台灣無日光節約時間


def _head_sha() -> str:
    try:
        r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=os.path.dirname(os.path.abspath(__file__)),
                           capture_output=True, text=True, timeout=10)
        v = r.stdout.strip()
        return v if r.returncode == 0 and len(v) == 40 and all(c in "0123456789abcdef" for c in v) else "UNKNOWN"
    except Exception:
        return "UNKNOWN"


def _params_summary(P) -> dict:
    blob = json.dumps(P.__dict__, ensure_ascii=False, sort_keys=True, default=str)
    return {"params_sha256": hashlib.sha256(blob.encode("utf-8")).hexdigest(), "params_head": blob[:512], "params_truncated": len(blob) > 512}


class FinalLock:
    """以 O_CREAT|O_EXCL 原子建立；內容記錄 UTC/Taipei 時間、PID、head SHA、參數摘要與狀態。
    取得後任何例外/崩潰都不自動釋放（鎖檔保留，狀態停在 ACQUIRED_RUNNING 或 FAILED_AFTER_LOCK）。"""

    def __init__(self, path: str, fd: int, info: dict):
        self.path, self._fd, self.info = path, fd, info

    def _write(self):
        data = json.dumps(self.info, ensure_ascii=False, sort_keys=True).encode("utf-8")
        os.ftruncate(self._fd, 0)
        os.lseek(self._fd, 0, os.SEEK_SET)
        off = 0
        while off < len(data):
            off += os.write(self._fd, data[off:])
        os.fsync(self._fd)

    def finish(self, status: str, error: str | None = None):
        now = datetime.now(timezone.utc)
        self.info.update(status=status, finished_utc=now.isoformat(), finished_taipei=now.astimezone(_TAIPEI).isoformat())
        if error:
            self.info["error_type"] = error[:200]
        try:
            self._write()
        finally:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = -1


def acquire_final_lock(out_dir, P) -> FinalLock:
    """必須在第一次讀取 final holdout（final 日期、pit_check、Runner.events(final)）之前呼叫。
    鎖已存在（含空檔／損壞內容）→ FinalLockError，不刪除、不覆寫、不讀內容。"""
    if not out_dir or not isinstance(out_dir, (str, os.PathLike)):
        raise FinalLockError("未提供 out_dir：無法建立 final_run.lock，拒絕執行最終保留區")
    out_dir = os.fspath(out_dir)
    path = os.path.join(out_dir, FINAL_LOCK_NAME)
    try:
        os.makedirs(out_dir, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        raise FinalLockError("最終保留區已被取得或已執行（final_run.lock 已存在）；拒絕執行，鎖保持原狀") from None
    except OSError as e:
        raise FinalLockError(f"無法建立 final_run.lock（{type(e).__name__}）：拒絕執行最終保留區") from None
    now = datetime.now(timezone.utc)
    info = {"status": "ACQUIRED_RUNNING", "pid": os.getpid(), "acquired_utc": now.isoformat(),
            "acquired_taipei": now.astimezone(_TAIPEI).isoformat(), "head_sha": _head_sha(), **_params_summary(P)}
    lk = FinalLock(path, fd, info)
    try:
        lk._write()
    except OSError:
        # 鎖檔已存在（由本程序建立）；寫入狀態失敗時仍保留鎖，不自動重跑
        try:
            os.close(fd)
        except OSError:
            pass
        raise FinalLockError("final_run.lock 已建立但無法寫入狀態：鎖保留，拒絕執行最終保留區") from None
    return lk


def run_probe(frames: dict, P: Params, out_dir: str | None = None, data_source: str = "UNKNOWN"):
    """完整管線。BLOCKED=資料缺；最終保留區只會跑一次；合成/未標示來源的資料絕不 PASS。"""
    rep = {"params": P.__dict__.copy(), "data_source": data_source, "verdict": None, "reasons": []}
    try:
        store = Store(frames, P)
    except DataMissing as e:
        rep.update(verdict="BLOCKED", reasons=[str(e)]); return rep, pd.DataFrame()
    rep["quarantine"] = store.quarantine
    if not store.pit_flags:
        rep["reasons"].append("universe 的處置/變更交易旗標沒有 flag_date：非 point-in-time，不得 PASS")
    if store.universe["delist_date"].notna().sum() == 0:
        rep["reasons"].append("universe 無任何下市標的：無法證明沒有存活者偏差，不得 PASS")
    if data_source != "REAL":
        rep["reasons"].append(f"資料來源標示為 {data_source}（非 REAL）：不得產生研究 PASS")
    try:
        sp = split_dates(store.cal, P, include_final=False)   # 鎖取得前不讀 final 日期
    except ProbeError as e:
        rep.update(verdict="INCONCLUSIVE", reasons=rep["reasons"] + [str(e)]); return rep, pd.DataFrame()
    rep["splits"] = {k: [str(v[0])[:10], str(v[-1])[:10], len(v)] for k, v in sp.items()}
    R = Runner(store, P)
    grid = [(w, r) for w in WEIGHT_SETS for r in R_MIN_GRID]
    tr_stats = {}
    for w, r in grid:
        ev = R.events(replace(P, weights=w, r_min=r), sp["train"])
        tr_stats[f"{w}|{r}"] = lift_stat(ev) if len(ev) else None
    rep["training"] = {"grid_lift_F_minus_D": tr_stats}
    ok = [(v, k) for k, v in tr_stats.items() if v is not None]
    if not ok:
        rep.update(verdict="INCONCLUSIVE", reasons=rep["reasons"] + ["訓練區沒有任何設定達 F 組 30 筆可成交，無法固定權重/門檻"]); return rep, pd.DataFrame()
    top3 = [k for _, k in sorted(ok, key=lambda x: (-x[0], x[1]))[:3]]
    val = {}
    for k in top3:
        w, r = k.split("|"); ev = R.events(replace(P, weights=w, r_min=float(r)), sp["validation"])
        val[k] = lift_stat(ev) if len(ev) else None
    rep["validation"] = {"candidates_from_training": top3, "lift_F_minus_D": val}
    okv = [(v, k) for k, v in val.items() if v is not None]
    if not okv:
        rep.update(verdict="INCONCLUSIVE", reasons=rep["reasons"] + ["驗證區沒有任何設定達 F 組 30 筆可成交，不選規格、不動用最終保留區"]); return rep, pd.DataFrame()
    best = sorted(okv, key=lambda x: (-x[0], x[1]))[0][1]
    w, r = best.split("|"); Pf = replace(P, weights=w, r_min=float(r))
    rep["validation"]["chosen"] = best
    # ── final holdout 閘門：先以 O_EXCL 原子取得鎖，之後才可讀 final 日期／pit_check／events(final) ──
    lock = acquire_final_lock(out_dir, P)
    try:
        sp_final = final_dates(store.cal, P)
        rep["splits"]["final"] = [str(sp_final[0])[:10], str(sp_final[-1])[:10], len(sp_final)]
        T0 = sp_final[len(sp_final) // 2]
        pit_ok = bool(pit_check(frames, Pf, T0))
        ev = R.events(Pf, sp_final)
        res = {}
        for m in MODELS:
            c = criteria(ev, m, Pf)
            sens = {}
            for s in (0.8, 1.2):
                es = R.events(Pf.scaled(s), sp_final)
                sens[str(s)] = all(criteria(es, m, Pf.scaled(s))["checks"].values()) if len(es) else False
            c["checks"]["sensitivity_pm20_no_flip"] = all(sens.values())
            c["sensitivity_each_all_pass"] = sens
            c["checks"]["point_in_time_future_tamper_ok"] = pit_ok
            c["stratification"] = stratification(ev, m)
            res[m] = c
    except BaseException as e:      # 例外或 KeyboardInterrupt：鎖保留並標記，禁止自動重跑 final
        lock.finish("FAILED_AFTER_LOCK", error=type(e).__name__)
        raise
    lock.finish("COMPLETED")
    rep["final"] = {"config": best, "models": res}
    nF = min(res[m]["group_metrics"]["F"].get("filled", 0) for m in MODELS)
    flags = [r_ for r_ in rep["reasons"]]
    if flags:
        rep["verdict"] = "INCONCLUSIVE"
    elif nF < 100:
        rep["verdict"] = "INCONCLUSIVE"; rep["reasons"].append("最終保留區 F 組可成交訊號 <100")
    elif all(all(res[m]["checks"].values()) for m in MODELS):
        rep["verdict"] = "PASS"
    else:
        rep["verdict"] = "FAIL"
        rep["reasons"].append("未通過：" + ";".join(f"{m}:{k}" for m in MODELS for k, v in res[m]["checks"].items() if not v))
    return rep, ev


# ───────────────────────── 合成資料（僅機制測試；SYNTHETIC） ─────────────────────────
def make_synthetic(n_sym=10, n_days=90, seed=1, with_delisted=True, with_orders=False):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2026-01-05", periods=n_days)
    syms = [f"S{k:02d}" for k in range(n_sym)]
    uni = [{"symbol": s, "list_date": dates[0] - pd.Timedelta(days=400), "delist_date": (dates[int(n_days * 0.85)] if with_delisted and k == n_sym - 1 else pd.NaT),
            "industry": f"IND{k % 3}", "disposition_flag": (k == 1), "altered_trading_flag": False, "flag_date": dates[0] - pd.Timedelta(days=400)}
           for k, s in enumerate(syms)]
    D, A, T, Q, O = [], [], [], [], []
    for k, s in enumerate(syms):
        prev = 50.0 + k
        for di, d in enumerate(dates):
            if with_delisted and k == n_sym - 1 and di > int(n_days * 0.85):
                break
            upper = round(prev * 1.10, 2)
            gap = float(np.clip(rng.normal(0.012, 0.02), -0.05, 0.10))
            op = round(min(prev * (1 + gap), upper), 2)
            delayed = bool(rng.random() < 0.02)
            t_first = 9 * 3600 + (720 if delayed else 0)
            ts_early = np.arange(t_first, S_905, 10.0); ts_late = np.arange(max(S_905, t_first), S_1330, 60.0)
            ts = np.concatenate([ts_early, ts_late])
            drift = float(rng.normal(0.002, 0.004)) / len(ts)
            steps = rng.normal(drift, 0.0015, len(ts)); steps[0] = 0
            px = np.clip(op * np.cumprod(1 + steps), prev * 0.9, upper); px[0] = op
            if rng.random() < 0.06:
                j = int(rng.integers(40, len(px) - 5)); px[j:] = upper
            px = np.round(px, 2)
            qty = (rng.lognormal(6.5, 0.8, len(ts)) * 300).astype(int) + 1.0
            base = d.normalize() + pd.to_timedelta(ts, unit="s")
            T.append(pd.DataFrame({"symbol": s, "timestamp": base, "price": px, "quantity": qty, "trade_id": [f"{s}-{di}-{n}" for n in range(len(ts))]}))
            qts = np.concatenate([np.arange(9 * 3600, 9 * 3600 + 1800, 10.0), np.arange(9 * 3600 + 1800, S_1330, 60.0)])
            qp = np.interp(qts, ts, px)
            qd = {"symbol": s, "timestamp": d.normalize() + pd.to_timedelta(qts, unit="s")}
            for lv in LV:
                qd[f"bid_price_{lv}"] = np.round(qp * (1 - 0.001 * lv), 2); qd[f"ask_price_{lv}"] = np.round(qp * (1 + 0.001 * lv), 2)
                qd[f"bid_qty_{lv}"] = rng.integers(10, 500, len(qts)) * 1.0; qd[f"ask_qty_{lv}"] = rng.integers(10, 500, len(qts)) * 1.0
            Q.append(pd.DataFrame(qd))
            ats = np.arange(8 * 3600 + 1800, 9 * 3600, 5.0)
            ap = np.round(op * (1 + rng.normal(0, 0.001, len(ats))), 2)
            ad = {"symbol": s, "timestamp": d.normalize() + pd.to_timedelta(ats, unit="s"), "indicative_price": ap,
                  "indicative_volume": rng.integers(100, 3000, len(ats)) * 1.0}
            for lv in LV:
                ad[f"bid_price_{lv}"] = np.round(ap * (1 - 0.001 * lv), 2); ad[f"ask_price_{lv}"] = np.round(ap * (1 + 0.001 * lv), 2)
                ad[f"bid_qty_{lv}"] = rng.integers(10, 500, len(ats)) * 1.0; ad[f"ask_qty_{lv}"] = rng.integers(10, 500, len(ats)) * 1.0
            A.append(pd.DataFrame(ad))
            D.append({"symbol": s, "date": d, "open": op, "high": float(px.max()), "low": float(px.min()), "close": float(px[-1]),
                      "volume": float(qty.sum()), "turnover_value": float((px * qty).sum()), "upper_limit_price": upper})
            O.append({"symbol": s, "date": d, "actual_open_time": ("09:12:00" if delayed else "09:00:00"), "delayed_open_flag": delayed,
                      "delay_reason": ("synthetic" if delayed else ""), "opening_price": op, "opening_volume": float(qty[0])})
            prev = float(px[-1])
    fr = {"daily": pd.DataFrame(D), "universe": pd.DataFrame(uni), "auction_snapshots": pd.concat(A, ignore_index=True),
          "trades": pd.concat(T, ignore_index=True), "quotes": pd.concat(Q, ignore_index=True), "opening_status": pd.DataFrame(O),
          "order_events": None}
    return fr


def write_dir(frames, d, source):
    os.makedirs(d, exist_ok=True)
    for k, v in frames.items():
        if v is not None:
            v.to_csv(os.path.join(d, f"{k}.csv"), index=False)
    with open(os.path.join(d, "DATA_SOURCE.txt"), "w", encoding="utf-8") as fh:
        fh.write(f"{source}\n")


# ───────────────────────── CLI ─────────────────────────
EVENT_COLS = ["group", "date", "symbol", "industry", "stratum", "pick_rank", "prev_type", "regime", "gap", "raw_hit"] + \
             [f"{m}_{k}" for m in MODELS for k in ("status", "reason", "entry_price", "hit", "time_to_limit_up", "mfe", "mae", "ret10m", "ret30m", "close_ret", "net_close_ret", "intraday_mdd", "stop_touched")]


def _dump(rep, ev, out):
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=2, default=str)
    e = ev if ev is not None and len(ev) else pd.DataFrame(columns=EVENT_COLS)
    e[[c for c in EVENT_COLS if c in e.columns] if len(e) else EVENT_COLS].to_csv(os.path.join(out, "events_detail.csv"), index=False)
    fcols = ["group", "date", "symbol"] + [f"{m}_{k}" for m in MODELS for k in ("status", "reason")]
    (e[[c for c in fcols if c in e.columns]] if len(e) else pd.DataFrame(columns=fcols)).to_csv(os.path.join(out, "fills_and_unfilled_detail.csv"), index=False)


EXIT = {"PASS": 0, "BLOCKED": 2, "INCONCLUSIVE": 3, "FAIL": 4, "LOCKED": 5}


def main(argv=None):
    ap = argparse.ArgumentParser(description="漲停候選當沖可行性 R1（離線研究）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("run", "inventory"):
        p = sub.add_parser(n); p.add_argument("--data-dir", required=True); p.add_argument("--out", required=True)
    s = sub.add_parser("synthetic"); s.add_argument("--out", required=True)
    s.add_argument("--n-sym", type=int, default=10); s.add_argument("--n-days", type=int, default=90)
    a = ap.parse_args(argv)
    if a.cmd == "inventory":
        av = availability(a.data_dir); os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, "data_availability.json"), "w", encoding="utf-8") as fh:
            json.dump(av, fh, ensure_ascii=False, indent=2)
        print("missing_required:", len(av["missing_required"]))
        return 2 if av["missing_required"] else 0
    if a.cmd == "run":
        try:
            fr, src = load_dir(a.data_dir)
        except DataMissing as e:
            rep = {"verdict": "BLOCKED", "reasons": [str(e)], "availability": availability(a.data_dir)}
            _dump(rep, None, a.out); print("verdict: BLOCKED —", e); return EXIT["BLOCKED"]
        try:
            rep, ev = run_probe(fr, Params(), out_dir=a.out, data_source=src)
        except FinalLockError as e:
            print("verdict: LOCKED —", e); return EXIT["LOCKED"]   # 不寫入 out_dir，不覆寫既有報告或鎖
        except DataMissing as e:
            rep, ev = {"verdict": "BLOCKED", "reasons": [str(e)]}, None
        _dump(rep, ev, a.out); print("verdict:", rep["verdict"]); return EXIT[rep["verdict"]]
    fr = make_synthetic(a.n_sym, a.n_days)
    rep, ev = run_probe(fr, Params(), out_dir=a.out, data_source="SYNTHETIC")
    rep["BANNER"] = "SYNTHETIC_MECHANICS_ONLY_NOT_A_RESULT：隨機合成資料僅驗證管線機制，不構成任何研究結論"
    rep["synthetic_pipeline_label_not_a_research_verdict"] = rep.pop("verdict")
    _dump(rep, ev, a.out); print("SYNTHETIC mechanics-only run complete; no research verdict."); return 0


if __name__ == "__main__":
    sys.exit(main())
