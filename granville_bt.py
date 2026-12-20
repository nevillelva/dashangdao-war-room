# -*- coding: utf-8 -*-
"""【R44】葛蘭碧八法則回測工具（可重跑；只讀本機價格檔，不連網、不連資料庫、不下單）。

用法：
  python3 granville_bt.py --data-dir <每檔一個 csv：date,open,high,low,close[,volume]> --out <輸出資料夾>
  python3 granville_bt.py --long-csv <長表 csv：date,sym,open,high,low,close[,volume]> --out <輸出資料夾>
沒有資料（目錄不存在／空）→ 產出「未驗證」報告與資料缺口清單，不產生任何績效數字。

固定規則（全部在報告中揭露）：
  訊號：收盤後以 granville.detect_signals（只用當日以前資料）。進場＝訊號日隔一交易日開盤；
  出場＝訊號日起第 H 根有效K線的收盤（H＝5/10/20，主要看 10）。有效K線＝剔除缺值與成交量 0（停牌）後的日K。
  成本＝來回 0.585%（手續費＋證交稅，沿用 cmd_deep_bt 慣例）；賣出訊號（S1~S4）同時給「原始前瞻報酬」與
  「放空視角（−報酬−成本）」，放空未計借券費、不保證借得到券。
  去重：同一檔、同一代碼，持有期（H 根）內再度出現的同碼訊號略過（避免重複事件抽樣）。不同代碼獨立計。
  不可成交：隔日一字K（開=高=低=收）視為買不到／賣不掉，事件略過；進出場之間任兩根相鄰K線日曆日差>10天（疑似長期停牌／資料斷層）略過。
  除權息：假設輸入價格已還原（yfinance auto_adjust 或 FinMind 還原價）；未還原的資料會在除權息日產生假跳空，報告無法偵測，列為限制。
  基準：同一進場日、同一持有期，「資料池內所有有該兩根K線的股票」的等權平均報酬；超額＝方向調整後報酬 − 基準（扣成本）。
  勝率＝扣成本後方向報酬>0 的比例；超額勝率＝超額>0 的比例。最大不利波動：多方＝進場後 H 日內最低價/進場價−1；空方視角＝最高價/進場價−1。
  樣本內外：訊號日 ≤ 2024-03-31 為樣本內、≥ 2024-04-01 為樣本外（沿用既有慣例）。
  限制：存活者偏差（只含資料池內的股票）、基準為資料池平均而非大盤、成交量過濾僅剔除0、未模擬漲跌停鎖死以外的流動性衝擊。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

import granville as G

COST = 0.00585
HORIZONS = (5, 10, 20)
MAIN_H = 10
SPLIT = pd.Timestamp("2024-03-31")


# ---------- 載入 ----------
def load_dir(path: str) -> Dict[str, pd.DataFrame]:
    out = {}
    for f in sorted(glob.glob(os.path.join(path, "*.csv"))):
        try:
            out[os.path.splitext(os.path.basename(f))[0]] = pd.read_csv(f)
        except Exception:
            out[os.path.splitext(os.path.basename(f))[0]] = pd.DataFrame()
    return out


def load_long(df: pd.DataFrame) -> Dict[str, pd.DataFrame]:
    d = df.copy(); d.columns = [str(c).lower() for c in d.columns]
    return {str(s): g.drop(columns=["sym"]) for s, g in d.groupby("sym")}


def prepare(frames: Dict[str, pd.DataFrame], cfg: Optional[dict] = None):
    """→ (乾淨資料 dict, 資料缺口清單)"""
    clean, gaps = {}, []
    for sym, df in frames.items():
        d = G.clean_ohlc(df, cfg)
        st = G.status(df, cfg)
        if st["status"] != "OK":
            gaps.append({"symbol": sym, "bars": st["bars"], "need": st["need"], "reason": st["reason"]})
            continue
        clean[sym] = d
    return clean, gaps


# ---------- 回測核心（純函式） ----------
def _bench(clean: Dict[str, pd.DataFrame]) -> Dict[int, pd.Series]:
    """{H: Series(index=進場日(訊號日隔日)→池內等權平均報酬)}。以日期對齊（非位置）。"""
    res = {}
    for H in HORIZONS:
        rows = []
        for sym, d in clean.items():
            o = d["open"].shift(-1)                 # 訊號日 t 的隔日開盤
            c = d["close"].shift(-H)                # 第 t+H 根收盤
            r = (c / o - 1).dropna()
            rows.append(r.rename(sym))
        res[H] = pd.concat(rows, axis=1).mean(axis=1) if rows else pd.Series(dtype=float)
    return res


ANOM_MOVE = 0.115      # 單日收盤／開盤相對前收超過 ±11.5%（台股漲跌幅 10%，新上市前5日、ETF 另計）視為疑似資料異常
ANOM_RANGE = 0.25      # 單日 高/低−1 > 25% 視為疑似資料異常
EVENT_COLS = ["symbol", "date", "code", "H", "ret", "bench", "mae_long", "mfe_long", "mae_short", "side", "dev_prev"]


def anomaly_mask(d: pd.DataFrame) -> np.ndarray:
    """疑似資料異常的K線（跳空／漲跌幅超過限制、日內振幅過大）。未還原的股票分割、錯誤報價、缺日造成的多日跳空都會被抓到；
    回測時含這些K線的事件整筆略過並計數，不修補。"""
    pc = d["close"].shift(1)
    a = ((d["close"] / pc - 1).abs() > ANOM_MOVE) | ((d["open"] / pc - 1).abs() > ANOM_MOVE) | ((d["high"] / d["low"] - 1) > ANOM_RANGE)
    return a.fillna(False).to_numpy()


SKIPPED = {"anomaly": 0, "one_price_bar": 0, "calendar_gap": 0, "dedupe": 0}


def events_for(clean: Dict[str, pd.DataFrame], cfg: Optional[dict] = None, codes=None) -> pd.DataFrame:
    bench = _bench(clean)
    recs: List[dict] = []
    for sym, d in clean.items():
        sigs = G.detect_signals(d, cfg, codes)
        pos = {ts: i for i, ts in enumerate(d.index)}
        anom = anomaly_mask(d)
        last_end: Dict[str, Dict[int, int]] = {}
        for s in sigs:
            t = pos[pd.Timestamp(s["date"])]
            for H in HORIZONS:
                if t + H >= len(d):
                    continue                                   # 尚無足夠後續K線（不外插）
                key = last_end.setdefault(s["code"], {})
                if key.get(H, -1) >= t:                        # 同碼持有期內重複 → 略過
                    SKIPPED["dedupe"] += 1
                    continue
                if anom[max(0, t - 1):t + H + 1].any():        # 訊號前一日到出場日之間有疑似資料異常 → 略過
                    SKIPPED["anomaly"] += 1
                    continue
                ent = d.iloc[t + 1]
                if ent.open == ent.high == ent.low == ent.close:   # 一字K：買不到
                    SKIPPED["one_price_bar"] += 1
                    continue
                ex = d.iloc[t + H]
                gaps = np.diff(d.index[t:t + H + 1].values).astype("timedelta64[D]").astype(int)
                if (gaps > 10).any():
                    SKIPPED["calendar_gap"] += 1
                    continue
                win = d.iloc[t + 1:t + H + 1]
                ret = ex.close / ent.open - 1
                b = bench[H].get(d.index[t], np.nan)
                side = 1 if s["code"][0] == "B" else -1
                recs.append({"symbol": sym, "date": s["date"], "code": s["code"], "H": H, "ret": float(ret),
                             "bench": float(b) if pd.notna(b) else np.nan,
                             "mae_long": float(win.low.min() / ent.open - 1), "mfe_long": float(win.high.max() / ent.open - 1),
                             "mae_short": float(win.high.max() / ent.open - 1), "side": side,
                             "dev_prev": s["prev_dev_pct"]})
                key[H] = t + H
    return pd.DataFrame(recs, columns=EVENT_COLS)


def _stat(g: pd.DataFrame, short_view: bool) -> dict:
    if g.empty:
        return {"n": 0}
    sgn = -1 if short_view else 1
    net = sgn * g["ret"] - COST
    ex = (sgn * (g["ret"] - g["bench"]) - COST).dropna()
    mae = (g["mae_short"] if short_view else g["mae_long"])
    return {"n": int(len(g)), "win_rate": float((net > 0).mean()), "mean_net": float(net.mean()), "median_net": float(net.median()),
            "excess_mean": float(ex.mean()) if len(ex) else None, "excess_win": float((ex > 0).mean()) if len(ex) else None,
            "adverse_mean": float(mae.mean()), "adverse_worst": float(mae.max() if short_view else mae.min())}


def summarize(ev: pd.DataFrame) -> List[dict]:
    rows = []
    if ev.empty:
        return rows
    for code in G.CODES:
        for H in HORIZONS:
            g = ev[(ev.code == code) & (ev.H == H)]
            if g.empty:
                continue
            sv = code[0] == "S"
            gi, go_ = g[pd.to_datetime(g.date) <= SPLIT], g[pd.to_datetime(g.date) > SPLIT]
            rows.append({"code": code, "H": H, "view": "放空視角" if sv else "做多視角",
                         "all": _stat(g, sv), "IS": _stat(gi, sv), "OOS": _stat(go_, sv),
                         "raw_fwd_mean": float(g["ret"].mean())})
    return rows


def b4_special(clean, base_cfg=None) -> List[dict]:
    out = []
    for thr in (-10.0, -15.0, -20.0):
        cfg = G.cfg_with(**{**(base_cfg or {}), "b4_dev_pct": thr})
        ev = events_for(clean, cfg, codes=["B4"])
        for H in HORIZONS:
            g = ev[ev.H == H] if not ev.empty else ev
            gi = g[pd.to_datetime(g.date) <= SPLIT] if not g.empty else g
            go_ = g[pd.to_datetime(g.date) > SPLIT] if not g.empty else g
            out.append({"b4_dev_pct": thr, "H": H, "all": _stat(g, False), "IS": _stat(gi, False), "OOS": _stat(go_, False)})
    return out


# ---------- 報告 ----------
def _f(v, pct=True):
    if v is None or (isinstance(v, float) and v != v):
        return "—"
    return f"{v*100:+.2f}%" if pct else f"{v:.2f}"


def render_report(summary, b4, gaps, meta) -> str:
    L = ["# 葛蘭碧八法則回測報告", ""]
    if meta["status"] != "VERIFIED":
        L += ["## 狀態：**未驗證**（沒有可用的歷史價格資料）", "",
              f"- 原因：{meta['reason']}", "- 本報告**沒有任何績效數字**，也不得引用為績效。",
              "- 既有記錄「查2 +0.30%、查3∧查2 +1.08%（10日超額）」是舊回測記錄，**非本輪重算、非葛蘭碧績效**。", ""]
    else:
        L += [f"## 狀態：已執行（資料池 {meta['n_symbols']} 檔，{meta['first']} ~ {meta['last']}；不足資料 {len(gaps)} 檔）", "",
              "> 既有記錄「查2 +0.30%、查3∧查2 +1.08%」為舊回測記錄，**非本輪重算、非葛蘭碧績效**。",
              "> 存活者偏差、基準為資料池平均、未計借券費；樣本小的格子請勿過度解讀。",
              f"> 略過事件（H=5/10/20 各別計次）：{meta['skipped_events']}；異常K線規則：{meta['anomaly_rule']}。", "",
              "## 一、八法則（成本 0.585%；進場＝訊號隔日開盤；出場＝第 H 根收盤）", "",
              "| 代碼 | H | 視角 | 區間 | n | 勝率 | 平均 | 中位數 | 超額平均 | 超額勝率 | 平均不利 | 最差不利 |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in summary:
            for part in ("all", "IS", "OOS"):
                s = r[part]
                if s["n"] == 0:
                    L.append(f"| {r['code']} | {r['H']} | {r['view']} | {part} | 0 | — | — | — | — | — | — | — |"); continue
                L.append(f"| {r['code']} | {r['H']} | {r['view']} | {part} | {s['n']} | {_f(s['win_rate'])} | {_f(s['mean_net'])} | {_f(s['median_net'])} | "
                         f"{_f(s['excess_mean'])} | {_f(s['excess_win'])} | {_f(s['adverse_mean'])} | {_f(s['adverse_worst'])} |")
        L += ["", "## 二、B4 負乖離反彈專項（門檻敏感度，做多視角）", "", "| B4門檻 | H | 區間 | n | 勝率 | 平均 | 中位數 | 超額平均 | 平均不利 |", "|---|---|---|---|---|---|---|---|---|"]
        for r in b4:
            for part in ("all", "IS", "OOS"):
                s = r[part]
                if s["n"] == 0:
                    L.append(f"| {r['b4_dev_pct']} | {r['H']} | {part} | 0 | — | — | — | — | — |"); continue
                L.append(f"| {r['b4_dev_pct']} | {r['H']} | {part} | {s['n']} | {_f(s['win_rate'])} | {_f(s['mean_net'])} | {_f(s['median_net'])} | {_f(s['excess_mean'])} | {_f(s['adverse_mean'])} |")
    L += ["", "## 資料缺口清單", ""]
    if meta["status"] == "VERIFIED":
        L += [f"- {g['symbol']}：{g['reason']}" for g in gaps] or ["- （資料池內無個股因長度不足被排除）"]
    if meta["status"] != "VERIFIED":
        L += ["- 需要：台股個股還原日K（date, open, high, low, close, volume），建議 ≥ 5 年、涵蓋 2024-03-31 前後各一段，≥ 200 檔；",
              "- 此環境的網路政策擋住行情來源（yfinance／TWSE／FinMind），需由 GitHub Actions 或有權限的環境匯出 csv 後以 --data-dir 重跑；",
              "- 專案 Drive 內未發現已存的價格檔（查過 csv/parquet/ohlcv 關鍵字）。"]
    L += ["", "## 固定規則與限制", "", "```", (__doc__ or "").strip(), "```"]
    return "\n".join(L) + "\n"


def run(frames: Dict[str, pd.DataFrame], out_dir: str, reason_if_empty: str = "") -> dict:
    os.makedirs(out_dir, exist_ok=True)
    clean, gaps = prepare(frames)
    if not clean:
        meta = {"status": "UNVERIFIED", "reason": reason_if_empty or "沒有任何一檔有足夠長度的有效日K", "n_symbols": 0}
        summary, b4 = [], []
        ev = pd.DataFrame()
    else:
        for k in SKIPPED:
            SKIPPED[k] = 0
        ev = events_for(clean)
        skipped_main = dict(SKIPPED)
        summary, b4 = summarize(ev), b4_special(clean)
        meta = {"status": "VERIFIED", "reason": "", "n_symbols": len(clean),
                "first": str(min(d.index[0] for d in clean.values()).date()), "last": str(max(d.index[-1] for d in clean.values()).date()),
                "skipped_events": skipped_main, "anomaly_rule": f"|close或open/前收−1|>{ANOM_MOVE:.1%} 或 高/低−1>{ANOM_RANGE:.0%}"}
    with open(os.path.join(out_dir, "granville_bt_report.md"), "w", encoding="utf-8") as f:
        f.write(render_report(summary, b4, gaps, meta))
    with open(os.path.join(out_dir, "granville_bt_summary.json"), "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "summary": summary, "b4_special": b4, "gaps": gaps, "cost": COST, "split": str(SPLIT.date())},
                  f, ensure_ascii=False, indent=1, default=float)
    ev.to_csv(os.path.join(out_dir, "granville_bt_events.csv"), index=False)
    return meta


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir"); ap.add_argument("--long-csv"); ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.long_csv and os.path.isfile(a.long_csv):
        frames, why = load_long(pd.read_csv(a.long_csv)), ""
    elif a.data_dir and os.path.isdir(a.data_dir):
        frames, why = load_dir(a.data_dir), ""
    else:
        frames, why = {}, "未提供或找不到資料（--data-dir／--long-csv）"
    if not frames and not why:
        why = "資料來源存在但沒有任何檔案"
    meta = run(frames, a.out, why)
    print(json.dumps({"status": meta["status"], "n_symbols": meta.get("n_symbols", 0)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
