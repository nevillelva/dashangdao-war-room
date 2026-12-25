# -*- coding: utf-8 -*-
"""三套獨立模擬帳（紙上對照，不下單、不碰 system_portfolio、不改任何正式規則）。

  base    原版四策略
  chuan3  原版＋穿山惡龍同時最多三筆
  near120 收盤 ≥ 含當日 120 日最高收盤 × 90% 才接受訊號；停利 20%／停損 10%／最長 30 交易日

每套各自 200 萬、每筆固定 10 萬、20 個名額、每日最多 3 筆、同檔冷卻 32 日曆日、同族群最多 3 筆、連虧熔斷。
流程與回測引擎相同：T 日收盤後選股掛單 → 下一個有行情的交易日開盤成交 → 日 K 判定出場（同日雙觸先停損、跳空用開盤價）。

純函式狀態機：advance(book, day) 只吃「當日」一天的輸入與 JSON 可序列化的帳本，所以沒有管道看到未來資料。
  · 同日同資料重跑 → 帳本不變；同日資料變了或回頭補舊日 → ReplayNeeded（須從封存點重播，不默默覆寫）。
  · 持倉缺當日價 → 當日權益與回撤為 None（不用前日價冒充），持有天數不推進。
  · 公司行動：day["actions"]={代號: {factor, reason, resolve}}；factor＝行動日參考價／前收（此時 prev_close 須已是調整後參考價），
    持倉成本（停損停利基準）乘上 factor。factor 不明，或開盤相對前收超出漲跌幅限制 → 該持倉凍結：不判出場、不推進天數、
    不估值（權益 None）並列入 alerts，直到帶 resolve 的 factor 到來。
  · 整批行情不足 min_coverage → 不推進，掛單保留，待資料到齊再跑同一天。
"""
import copy
import hashlib
import json
from datetime import date
from math import isfinite

import risk_budget as rb
from sector_map import SMALL_NAME

SCHEMA = 1
COST = .00585                    # 與 backtest_rules.COST_ROUND_TRIP 相同
CAPITAL, NOTIONAL, SLOTS, MAX_NEW, COOLDOWN, SECTOR_CAP, OLD_TOP = 2_000_000, 100_000, 20, 3, 32, 3, 10
GAP_LIMIT = .11                  # 台股漲跌幅 ±10%（留 1% 進位容差）；超出者必有公司行動或資料錯誤
RULES = ("chuan", "pullback", "revq", "oldpx")
RULE_ZH = {"chuan": "穿山惡龍", "pullback": "爆量回檔", "revq": "營收動能", "oldpx": "舊評分修復版"}
_BASE_EXIT = {"chuan": [.12, .15, 20], "pullback": [.12, .15, 20], "revq": [.12, .15, 20], "oldpx": [.12, .10, 20]}
CONFIGS = {
    "base": {"name": "原版", "exits": _BASE_EXIT, "rule_cap": {"oldpx": 4}, "near_high": False},
    "chuan3": {"name": "穿山同時最多三筆", "exits": _BASE_EXIT, "rule_cap": {"oldpx": 4, "chuan": 3}, "near_high": False},
    "near120": {"name": "120日近高", "exits": {k: [.20, .10, 30] for k in RULES}, "rule_cap": {"oldpx": 4}, "near_high": True},
}


class ReplayNeeded(ValueError):
    """輸入與已封存的帳本不相容，必須從較早的封存點重播。"""


def _digest(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()[:16]


def new_book(key, start, config=None):
    cfg = copy.deepcopy(config or CONFIGS[key])
    return {"schema": SCHEMA, "key": key, "start": start, "config": cfg, "config_digest": _digest(cfg), "days": [],
            "state": {"last": None, "realized": 0.0, "peak": float(CAPITAL), "holds": [], "pending": [], "last_entry": {}, "breaker": None, "closed": []}}


def new_books(start, configs=None):
    return {k: new_book(k, start, v) for k, v in (configs or CONFIGS).items()}


# ---------------------------------------------------------------- 當日輸入
def _bar(row):
    v = [float(x) for x in row]
    return v if all(isfinite(x) and x > 0 for x in v) else None


def near_high(closes, n=120, pct=.9):
    """收盤 ≥ 近 n 日（含當日）最高收盤 × pct；不足 n 日回 None。"""
    c = [float(x) for x in closes[-n:]]
    if len(c) < n or not all(isfinite(x) for x in c):
        return None
    return c[-1] >= max(c) * pct


def _score(v):
    """排序分數；缺值（NaN／None）一律當 0，避免排序結果依賴輸入順序。"""
    v = float(v) if v is not None else 0.0
    return v if isfinite(v) else 0.0


def day_input(frames, day, signals, sector, expected=None):
    """由 {代號: OHLC DataFrame} 組當日輸入；先截到 day 為止，之後的列一律不看。
    signals：[{symbol, rule, score, gate}]，gate 為閘門擋下原因或 None。"""
    import pandas as pd
    t = pd.Timestamp(day)
    bars, prev, near = {}, {}, {}
    want = {s["symbol"] for s in signals}
    for s, df in frames.items():
        k = df.index.searchsorted(t, side="right")
        if not k or df.index[k - 1] != t:
            continue
        v = _bar(df[["Open", "High", "Low", "Close"]].values[k - 1])
        if v is None:
            continue
        bars[s] = v
        if k > 1 and isfinite(float(df["Close"].values[k - 2])):
            prev[s] = float(df["Close"].values[k - 2])
        if s in want:
            near[s] = near_high(df["Close"].values[max(0, k - 120):k])
    sig = [{**{f: x.get(f) for f in ("symbol", "rule", "gate")}, "score": _score(x.get("score")),
            "near_high": x.get("near_high", near.get(x["symbol"]))} for x in signals]
    return {"date": str(day)[:10], "bars": bars, "prev_close": prev, "signals": sig, "sector": {s: sector.get(s) for s in sorted(set(bars) | want)},
            "expected": sorted(expected if expected is not None else bars)}


# ---------------------------------------------------------------- 推進一天
def exit_bar(k, o, h, l, c, entry, tp, sl, hold):
    """與 bt_strategy.evaluate_exit 同一套判定。回傳 (毛報酬, 原因) 或 None。"""
    if l / entry - 1 <= -sl + 1e-12:
        return min(-sl, o / entry - 1 if k > 0 else -sl), "停損"
    if h / entry - 1 >= tp - 1e-12:
        return max(tp, o / entry - 1 if k > 0 else tp), "停利"
    return (c / entry - 1, "到期") if k >= hold - 1 else None


def _days_between(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def advance(book, day, min_coverage=.7):
    """回傳新帳本（不改動傳入物件）。"""
    if book.get("schema") != SCHEMA or _digest(book["config"]) != book["config_digest"]:
        raise ReplayNeeded("帳本版本或參數已改變，需另開新帳")
    d, dig, st = day["date"], _digest(day), book["state"]
    date.fromisoformat(d)
    if d < book["start"]:
        raise ReplayNeeded(f"{d} 早於開帳日 {book['start']}")
    days = book["days"]
    if st["last"] and d <= st["last"]:
        if d == st["last"] and days and days[-1]["date"] == d and days[-1]["digest"] == dig:
            return book
        raise ReplayNeeded(f"{d} 已推進過且資料不同，或早於最後推進日 {st['last']}")
    out = copy.deepcopy({k: v for k, v in book.items() if k != "days"})
    out["days"] = [x for x in days if x["date"] != d]          # 只可能是先前「未推進」的同日紀錄
    st, cfg = out["state"], out["config"]
    bars, prev, sector = day["bars"], day.get("prev_close") or {}, day.get("sector") or {}
    expected = day.get("expected") or []
    base = {"date": d, "digest": dig, "status": "已推進", "entries": [], "exits": [], "orders": [], "rejects": [], "missing": [], "alerts": []}
    if not bars or len(bars) < min_coverage * len(expected):
        out["days"].append({**base, "status": "資料未到齊，未推進", "coverage": [len(bars), len(expected)], "equity": None, "drawdown": None,
                            "equity_status": "缺價未估值", "realized": st["realized"], "held": len(st["holds"]), "by_rule": {}})
        return out

    def sec(s):
        return sector.get(s) or SMALL_NAME

    def reject(p, why, stage):
        base["rejects"].append({"symbol": p["symbol"], "rule": p["rule"], "signal": p.get("signal", d), "reason": why, "stage": stage})

    # 0) 公司行動：只調整既有持倉（今天開盤才進場的掛單本來就是行動後價格）
    actions = day.get("actions") or {}
    for x in st["holds"]:
        s, v, a = x["symbol"], bars.get(x["symbol"]), actions.get(x["symbol"])
        if a:
            f = a.get("factor")
            if f and isfinite(f) and f > 0:
                x["price"] *= f
                if a.get("resolve"):
                    x.pop("frozen", None)
            else:
                x["frozen"] = a.get("reason") or "公司行動比率不明"
        if not x.get("frozen") and v and s in prev and abs(v[0] / prev[s] - 1) > GAP_LIMIT:
            x["frozen"] = "開盤相對前收超出漲跌幅限制，疑似公司行動"
        if x.get("frozen"):
            base["alerts"].append({"symbol": s, "reason": x["frozen"]})
    # 1) 前一日掛單 → 今日開盤
    holds = {h["symbol"]: h for h in st["holds"]}
    for p in st["pending"]:
        s, v = p["symbol"], bars.get(p["symbol"])
        why = None
        if v is None:
            why = "當日無成交資料"
        elif s in prev and v[1] == v[2] and v[0] >= prev[s] * 1.095:
            why = "一字漲停買不到"
        elif len(holds) >= SLOTS:
            why = "名額已滿"
        if why:
            reject(p, why, "成交")
            continue
        tp, sl, hd = cfg["exits"][p["rule"]]
        holds[s] = {**p, "entry": d, "price": v[0], "k": 0, "tp": tp, "sl": sl, "hold": hd, "defer": None, "sector": p["sector"]}
        st["last_entry"][s] = d
        base["entries"].append({"symbol": s, "rule": p["rule"], "signal": p["signal"], "price": v[0], "take_profit": v[0] * (1 + tp), "stop_loss": v[0] * (1 - sl)})
    # 2) 出場
    for s in list(holds):
        x, v = holds[s], bars.get(s)
        if v is None:
            base["missing"].append(s)
            continue
        if x.get("frozen"):
            continue
        o, h, l, c = v
        res = (o / x["price"] - 1, x["defer"]) if x["defer"] else exit_bar(x["k"], o, h, l, c, x["price"], x["tp"], x["sl"], x["hold"])
        locked = s in prev and h == l and c <= prev[s] * .905
        if res and locked and x["k"] > 0:
            x["defer"] = res[1] if x["defer"] else res[1] + "(跌停遞延)"
        elif res:
            net = res[0] - COST
            st["realized"] += NOTIONAL * net
            base["exits"].append({"symbol": s, "rule": x["rule"], "signal": x["signal"], "entry": x["entry"], "exit": d, "entry_price": x["price"],
                                  "exit_price": x["price"] * (1 + res[0]), "net": net, "pnl": NOTIONAL * net, "days": x["k"] + 1, "reason": res[1]})
            st["closed"].append({"exit_date": d, "realized_roi": net * 100})
            del holds[s]
            continue
        x["k"] += 1
        x["last"] = [d, c]
    st["closed"] = st["closed"][-200:]
    unreal = {s: NOTIONAL * (bars[s][3] / x["price"] - 1 - COST) for s, x in holds.items() if s in bars and not x.get("frozen")}
    if len(unreal) == len(holds):
        eq = CAPITAL + st["realized"] + sum(unreal.values())
        st["peak"] = max(st["peak"], eq)
        base.update(equity=eq, drawdown=eq / st["peak"] - 1, equity_status="完整")
    else:
        base.update(equity=None, drawdown=None, equity_status="缺價未估值")
    # 3) 收盤後選股
    base["breaker"] = None
    todays = []
    for x in day["signals"]:
        if cfg["near_high"] and x.get("near_high") is not True:
            reject(x, "近高資料不足" if x.get("near_high") is None else "未達120日近高", "選股")
        else:
            todays.append(x)
    pend = []
    if todays:
        paused, why_b, st["breaker"] = rb.evaluate_breaker(st["closed"], st["breaker"], d)
        base["breaker"] = why_b or None
        sec_n, rule_n, old_seen = {}, {}, 0
        for x in holds.values():
            sec_n[x["sector"]] = sec_n.get(x["sector"], 0) + 1
            rule_n[x["rule"]] = rule_n.get(x["rule"], 0) + 1
        for x in sorted(todays, key=lambda x: (RULES.index(x["rule"]), -x["score"], x["symbol"])):
            s, r = x["symbol"], x["rule"]
            if r == "oldpx":
                old_seen += 1
                if old_seen > OLD_TOP:
                    reject(x, "舊評分超出前10", "選股")
                    continue
            if paused:
                why = "連虧熔斷暫停"
            elif x.get("gate"):
                why = x["gate"]
            elif s in holds or any(p["symbol"] == s for p in pend):
                why = "已持有/已掛單"
            elif s in st["last_entry"] and _days_between(st["last_entry"][s], d) <= COOLDOWN:
                why = "冷卻期"
            elif rule_n.get(r, 0) >= cfg["rule_cap"].get(r, SLOTS):
                why = "個別規則名額上限"
            elif sec_n.get(sec(s), 0) >= SECTOR_CAP and sec(s) != SMALL_NAME:
                why = "同族群上限"
            elif len(pend) >= MAX_NEW:
                why = "每日新進上限"
            elif len(holds) + len(pend) >= SLOTS:
                why = "名額已滿"
            else:
                why = None
            if why:
                reject(x, why, "選股")
                continue
            pend.append({"symbol": s, "rule": r, "signal": d, "sector": sec(s)})
            sec_n[sec(s)] = sec_n.get(sec(s), 0) + 1
            rule_n[r] = rule_n.get(r, 0) + 1
    base["orders"] = [{k: p[k] for k in ("symbol", "rule", "signal")} for p in pend]
    by_rule = {}
    for x in holds.values():
        by_rule[x["rule"]] = by_rule.get(x["rule"], 0) + 1
    base.update(realized=st["realized"], held=len(holds), by_rule=by_rule, cash=CAPITAL + st["realized"] - NOTIONAL * len(holds),
                holdings=[{"symbol": s, "rule": x["rule"], "entry": x["entry"], "price": x["price"], "unrealized": unreal.get(s)} for s, x in holds.items()])
    st.update(last=d, holds=list(holds.values()), pending=pend)
    out["days"].append(base)
    return out


def advance_all(books, day, **k):
    """三帳吃同一份當日輸入；任何一帳拒絕就整批不更新。"""
    return {key: advance(b, day, **k) for key, b in books.items()}


def summary(book):
    """區間彙總。權益只用「完整」日；最後一日缺價時明列最後可估值日。"""
    ds = book["days"]
    ok = [x for x in ds if x["equity"] is not None]
    t = [x for r in ds for x in r["exits"]]
    w = [x["net"] for x in t if x["net"] > 0]
    l = [x["net"] for x in t if x["net"] <= 0]
    return {"帳別": book["config"]["name"], "開帳日": book["start"], "最後日": ds[-1]["date"] if ds else None, "最後可估值日": ok[-1]["date"] if ok else None,
            "進場": sum(len(r["entries"]) for r in ds), "已平倉": len(t), "未平倉": len(book["state"]["holds"]), "勝": len(w),
            "勝率%": round(len(w) / len(t) * 100, 2) if t else None, "平均獲利%": round(sum(w) / len(w) * 100, 2) if w else None,
            "平均虧損%": round(sum(l) / len(l) * 100, 2) if l else None, "已實現損益": round(book["state"]["realized"]),
            "期末權益": round(ok[-1]["equity"]) if ok else None, "報酬%": round((ok[-1]["equity"] / CAPITAL - 1) * 100, 2) if ok else None,
            "最大回撤%": round(min(x["drawdown"] for x in ok) * 100, 2) if ok else None, "缺價未估值日": len(ds) - len(ok)}
