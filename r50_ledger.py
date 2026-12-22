# -*- coding: utf-8 -*-
"""【R50】公司行動現金／股數帳（含息可核算報酬）。只讀本機 capital_events.csv，不連網。

========================= 事前寫死的假設（不得看結果後調整） =========================
1. 1 股、以進場原始開盤價為成本；持有權利：entry_date < ex_date <= exit_date（除權息日買進無權、除權息日賣出有權）。
2. 現金股利：股數×每股現金（不扣所得稅、二代健保，不計發放日時間差、不再投入）。
3. 股票股利：股數×(1+配股率)，零股按比例保留，假設以出場價可賣（新股上市日時間差不模擬）。
4. 彌補虧損減資／面額變更／分割：股數×share_ratio（代理A以官方前收÷參考價反推者含進位誤差）。
5. 退還股款減資：需有換股率與每股退款（share_ratio、cash_per_share）且 evidence 足夠，否則 unknown。
6. 現金增資：假設「不認購、不繳款」；認股權利無公開成交價，價值未知 → 整筆 unknown（不以 0 代替）。
7. 除權/權息而無法拆出股利/配股/現增 → unknown。
8. 證據層級：全部 official → ledger_status=ok（輸出 ledger_ret/ledger_net）；
   含 mirror（非官方原文）→ ok_mirror，只輸出 ledger_*_mirror 作敏感度，且須通過
   「(前收−現金)÷(1+配股率) 與官方參考價相差 ≤0.5%」交叉檢查，否則 unknown；evidence=unknown → unknown。
9. 無 capital_events.csv、股票不在官方完整涵蓋池、未實際賣出 → unknown。
10. 成本 0.00585 與價格代理相同。ledger_* 與 ret（連續價格近似）分欄，不互相覆蓋。

介面：load_events(path) -> {symbol: [dict]} 或 None
      compute(events, entry_date, exit_date, entry_raw, exit_raw, covered=True) -> dict(COLS)
"""
from __future__ import annotations

import os

import numpy as np
import pandas as pd

from r48_backtest import COST

COLS = ["ledger_status", "ledger_reason", "ledger_ret", "ledger_net", "ledger_ret_mirror", "ledger_net_mirror",
        "ledger_cash", "ledger_shares", "ledger_events"]
TOL = 0.005


def load_events(path: str):
    if not path or not os.path.isfile(path):
        return None
    d = pd.read_csv(path, dtype={"symbol": str, "ex_date": str})
    d.columns = [c.lstrip("\ufeff").lower() for c in d.columns]
    out: dict = {}
    for r in d.to_dict("records"):
        out.setdefault(r["symbol"], []).append(r)
    return out


def _num(x) -> float:
    v = pd.to_numeric(x, errors="coerce")
    return float(v) if pd.notna(v) else np.nan


def _group(rows):
    """同一除權息日的各列 → (cash_per_share, share_multiplier, mirror?, 失敗原因)。"""
    cash, stock, mult, mirror = 0.0, 0.0, 1.0, False
    for r in rows:
        typ, evd = str(r.get("event_type")), str(r.get("evidence"))
        if typ == "rights":
            return None, None, None, "rights_value_unknown"
        if evd not in ("official", "mirror"):
            return None, None, None, f"evidence_{evd}:{typ}"
        mirror |= evd == "mirror"
        c, sr, k = _num(r.get("cash_per_share")), _num(r.get("stock_ratio")), _num(r.get("share_ratio"))
        if typ == "cash_div":
            if not c > 0:
                return None, None, None, "cash_amount_missing"
            cash += c
        elif typ == "stock_div":
            if not sr > 0:
                return None, None, None, "stock_ratio_missing"
            stock += sr
        elif typ in ("reduction", "par_change", "split"):
            if not k > 0:
                return None, None, None, "share_ratio_missing"
            mult *= k
            if typ == "reduction" and "彌補虧損" not in str(r.get("reason")):
                if not c > 0:
                    return None, None, None, "refund_missing"
                cash += c
        else:
            return None, None, None, f"unsupported:{typ}"
    mult *= 1 + stock
    if mirror:
        prev = next((_num(r.get("prev_close")) for r in rows if _num(r.get("prev_close")) > 0), np.nan)
        ref = next((_num(r.get("ref_price")) for r in rows if _num(r.get("ref_price")) > 0), np.nan)
        div_only = all(str(r.get("event_type")) in ("cash_div", "stock_div") for r in rows)
        if div_only and prev > 0 and ref > 0 and abs((prev - cash) / (1 + stock) / ref - 1) > TOL:
            return None, None, None, "mirror_inconsistent_with_official_ref"
    return cash, mult, mirror, ""


def compute(events, entry_date, exit_date, entry_raw, exit_raw, covered: bool = True) -> dict:
    """events：該股事件列（None＝無帳務資料檔；[]＝有資料檔且無事件）。"""
    out = dict.fromkeys(COLS, np.nan)
    out.update(ledger_status="unknown", ledger_reason="")

    def fail(why):
        out["ledger_reason"] = why
        return out

    if events is None:
        return fail("no_capital_events_file")
    if not covered:
        return fail("action_coverage_incomplete")
    if exit_date is None or pd.isna(exit_date) or str(exit_date) == "":
        return fail("not_realized")
    a, b = str(entry_date), str(exit_date)
    by_day: dict = {}
    for r in events:
        if a < str(r["ex_date"])[:10] <= b:
            by_day.setdefault(str(r["ex_date"])[:10], []).append(r)
    cash, shares, mirror = 0.0, 1.0, False
    for day in sorted(by_day):
        c, mult, mir, why = _group(by_day[day])
        if why:
            return fail(f"{day}:{why}")
        cash += shares * c
        shares *= mult
        mirror |= mir
    ret = (float(exit_raw) * shares + cash) / float(entry_raw) - 1
    out.update(ledger_status="ok_mirror" if mirror else "ok", ledger_cash=cash, ledger_shares=shares,
               ledger_events=len(by_day), ledger_ret_mirror=ret, ledger_net_mirror=ret - COST)
    if not mirror:
        out.update(ledger_ret=ret, ledger_net=ret - COST)
    return out
