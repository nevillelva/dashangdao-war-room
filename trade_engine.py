"""P1-4 交易層回測器（研究用；純函式，不連資料庫／網路，不修改輸入）。

目的：在歷史價格上逐日重現「訊號 → 風控與名額 → 進場 → 出場」，且**直接呼叫正式端同一批函式**，不另寫一套：
  bt_strategy.evaluate_exit（出場）、pick_new_entries（每日上限＋持倉上限＋冷卻名單）、limit_rule_slots（規則名額）、
  sl_for（規則停損）、risk_budget.sector_cap_filter（同族群上限）、risk_budget.evaluate_breaker（連續虧損熔斷）。
過濾順序依 system_scheduler 現行寫法：族群上限 → 熔斷 → 規則名額 → pick_new_entries（含冷卻）。

輸入：
  prices   {代號: DataFrame(index=日期, Open/High/Low/Close；還原價，用於報酬)}
  signals  list of dict（symbol、signal_date、rule、其餘欄位原樣保留）；**同日順序即優先序**（呼叫端排好）
  cfg      bt_strategy 設定（merge_cfg 合併，缺的用預設）
  sector_of {代號: 族群}（沒給＝不限族群）
  opts     cost_mult（成本倍數，預設 1）、slippage（單邊滑價比例，預設 0）、
           raw_prices＋block_limit_up_buy（以未還原價判定：進場日開盤≥前收×1.10 視為漲停開盤，不可買；未模擬檔位 tick 進位）
進場：訊號日次一交易日開盤；出場：evaluate_exit（同日同時觸及＝先算停損，保守）。
未模擬（需另行敏感度）：跌停開盤不可賣、停利優先版本、波動調整部位（預設關閉）、營收公告提前 3 日。
資料結束前尚未出場者列為 unfinished，不計入已平倉統計。
輸入守恆：每筆有效訊號都會落在 trades／unfinished／dropped 其一（訊號日不在價格日期內也照常處理）；
進場日開盤不是有限正數者列為 dropped["bad_entry_price"]，只排除該筆。
"""
import math

import pandas as pd

import bt_strategy as bts
import risk_budget as rb

DROP_KEYS = ("sector_cap", "breaker", "rule_slots", "cooldown", "capacity", "limit_up_buy", "no_price", "no_next_day", "duplicate", "bad_entry_price")


def _opts(o):
    o = dict(o or {})
    cm, sl = o.get("cost_mult", 1.0), o.get("slippage", 0.0)
    if isinstance(cm, bool) or not isinstance(cm, (int, float)) or not math.isfinite(cm) or cm <= 0:
        raise ValueError("cost_mult 必須是 >0 的數字")
    if isinstance(sl, bool) or not isinstance(sl, (int, float)) or not math.isfinite(sl) or not (0 <= sl < 0.2):
        raise ValueError("slippage 必須在 0～0.2")
    o["cost_mult"], o["slippage"] = float(cm), float(sl)
    return o


def _ts(v):
    try:
        t = pd.Timestamp(v)
        return None if t != t else t.normalize()
    except Exception:  # noqa: BLE001
        return None


def simulate(prices, signals, cfg=None, sector_of=None, opts=None):
    if not isinstance(prices, dict):
        raise TypeError("prices 必須是 dict")
    if signals is None or isinstance(signals, (str, bytes, dict)) or not hasattr(signals, "__iter__"):
        raise TypeError("signals 必須是清單")
    o = _opts(opts)
    c = bts.merge_cfg(cfg)
    raw = o.get("raw_prices") or {}
    cost = bts._cost()
    by_day, rejected = {}, 0
    for s in signals:
        d = _ts(s.get("signal_date")) if isinstance(s, dict) else None
        if d is None or not isinstance(s.get("symbol"), str) or not s.get("symbol"):
            rejected += 1
            continue
        by_day.setdefault(d, []).append(s)
    drops = {k: 0 for k in DROP_KEYS}
    out = {"trades": [], "dropped": drops, "rejected_signals": rejected, "unfinished": 0, "breaker_pause_days": 0,
           "breaker_paused_dates": [], "limit_unchecked": 0}
    if not by_day:
        return out
    all_days = sorted({t for df in prices.values() for t in df.index})
    panel = set(all_days)
    # 執行日＝價格日期（訊號區間內）∪ 所有訊號日：週末、早於首日、晚於末日或無價格的訊號都會被處理，不會無聲消失
    days = sorted({d for d in all_days if min(by_day) <= d <= max(by_day)} | set(by_day))
    pos = []                      # 已排程的部位：sym、rule、sig、entry、exit(None＝尚未出場)、net
    bstate = {}
    win = int(c["cooldown_days"]) * 3 // 2 + 2          # 與 system_scheduler 現行冷卻視窗同公式（20 → 32 日曆日）
    cap = int(c.get("sector_cap") or 0)
    for d in days:
        sigs = by_day.get(d, [])
        ds = str(d.date())
        open_pos = [p for p in pos if p["exit"] is None or p["exit"] > d]
        # 熔斷狀態每日更新（正式端每晚評估一次）
        if c.get("breaker_enabled"):
            closed = [{"exit_date": str(p["exit"].date()), "realized_roi": p["net"] * 100} for p in pos if p["exit"] is not None and p["exit"] <= d]
            closed.sort(key=lambda r: r["exit_date"], reverse=True)
            if d in panel:
                paused, _why, bstate = rb.evaluate_breaker(closed[:60], bstate, ds, c)
                if paused:
                    out["breaker_pause_days"] += 1
                    out["breaker_paused_dates"].append(ds)
            else:                                      # 非價格日的訊號日：只讀判定，不改熔斷狀態與暫停日數
                paused = rb.evaluate_breaker(closed[:60], bstate, ds, c)[0]
        else:
            paused = False
        if not sigs:
            continue
        seen, uniq = set(), []
        for s in sigs:
            if s["symbol"] in seen:
                drops["duplicate"] += 1
            else:
                seen.add(s["symbol"])
                uniq.append(s)
        sigs = uniq
        held = [p["sym"] for p in open_pos]
        sigs, dr = rb.sector_cap_filter(sigs, sector_of or {}, held, cap=cap)
        drops["sector_cap"] += len(dr)
        if paused:
            drops["breaker"] += len(sigs)
            sigs = []
        sigs, dr = bts.limit_rule_slots(sigs, [p["rule"] for p in open_pos], c.get("rule_slots"))
        drops["rule_slots"] += len(dr)
        recently = {p["sym"] for p in open_pos}
        for p in pos:
            visible = p["entry"] if p["entry"] <= d else p["sig"]        # 掛單期間 entry_date＝訊號日；成交後改成交日
            if visible >= d - pd.Timedelta(days=win):
                recently.add(p["sym"])
        picked = bts.pick_new_entries(sigs, len(open_pos), int(c["k_slots"]), int(c["max_new_per_day"]), recently)
        pk = {id(s) for s in picked}
        for s in sigs:
            if id(s) not in pk:
                drops["cooldown" if s["symbol"] in recently else "capacity"] += 1
        for s in picked:
            df = prices.get(s["symbol"])
            if df is None or len(df) == 0:
                drops["no_price"] += 1
                continue
            nxt = df.index[df.index > d]
            if len(nxt) == 0:
                drops["no_next_day"] += 1
                continue
            e = nxt[0]
            try:
                E = float(df.loc[e, "Open"])
            except (TypeError, ValueError, OverflowError):
                E = float("nan")
            if not (math.isfinite(E) and E > 0):          # NaN／Inf／0／負數／非數字：不建交易、不呼叫 evaluate_exit
                drops["bad_entry_price"] += 1
                continue
            if o.get("block_limit_up_buy"):
                rdf = raw.get(s["symbol"])
                if rdf is None or e not in rdf.index or rdf.index.get_loc(e) == 0:
                    out["limit_unchecked"] += 1
                else:
                    i = rdf.index.get_loc(e)
                    prev, op = float(rdf["Close"].iloc[i - 1]), float(rdf.loc[e, "Open"])
                    if op >= round(prev * 1.10, 2) - 1e-9:
                        drops["limit_up_buy"] += 1
                        continue
            res = bts.evaluate_exit(df.loc[e:], E, float(c["tp"]), bts.sl_for(c, s.get("rule")), int(c["hold"]))
            p = {"sym": s["symbol"], "rule": s.get("rule") or bts.STRATEGY_TAG, "sig": d, "entry": e, "exit": None, "net": 0.0}
            if res is None:
                out["unfinished"] += 1
                pos.append(p)
                continue
            net = res["gross_ret"] - cost * o["cost_mult"] - 2 * o["slippage"]
            p["exit"], p["net"] = _ts(res["exit_date"]), net
            pos.append(p)
            out["trades"].append({"symbol": s["symbol"], "rule": p["rule"], "signal_date": ds, "entry_date": str(e.date()),
                                  "entry_price": E, "exit_date": res["exit_date"], "exit_price": res["exit_price"], "reason": res["reason"],
                                  "gross_ret": res["gross_ret"], "net_ret": net, "days_held": res["days_held"]})
    return out


def summarize(trades):
    """交易層指標：n、勝率、平均淨報酬、Profit Factor、最差 5% 平均、最大連續虧損、出場原因占比。"""
    r = [float(t["net_ret"]) for t in trades or []]
    n = len(r)
    if n == 0:
        return {"n": 0, "win_pct": None, "avg_net_pct": None, "profit_factor": None, "worst5_avg_pct": None, "max_consecutive_losses": 0, "reasons": {}}
    gain, loss = sum(x for x in r if x > 0), -sum(x for x in r if x < 0)
    run = best = 0
    for x in r:
        run = run + 1 if x <= 0 else 0
        best = max(best, run)
    k = max(1, int(math.ceil(n * 0.05)))
    reasons = {}
    for t in trades:
        reasons[t.get("reason")] = reasons.get(t.get("reason"), 0) + 1
    return {"n": n, "win_pct": 100.0 * sum(1 for x in r if x > 0) / n, "avg_net_pct": 100.0 * sum(r) / n,
            "profit_factor": None if loss == 0 else gain / loss, "worst5_avg_pct": 100.0 * sum(sorted(r)[:k]) / k,
            "max_consecutive_losses": best, "reasons": {str(k_): v / n for k_, v in reasons.items()}}
