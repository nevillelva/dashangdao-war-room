"""P1-4 交易層回測器測試（離線、合成價格）。逐項驗證每個限制，並證明直接呼叫 bt_strategy／risk_budget 同一批函式。"""
import sys, copy
import numpy as np, pandas as pd
import bt_strategy as bts, risk_budget as rb
import trade_engine as te
FAILS = []; N = [0]
def check(name, cond, detail=""):
    N[0] += 1
    if not cond: FAILS.append(f"{name} {detail}")

DAYS = pd.date_range("2026-01-01", periods=200, freq="D")           # 合成日曆：每天都交易
def flat(price=100.0, start=0, n=200, **over):
    d = DAYS[start:start + n]
    df = pd.DataFrame({"Open": price, "High": price * 1.005, "Low": price * 0.995, "Close": price}, index=d)
    for k, v in over.items():
        i, col = k.split("_"); df.loc[d[int(i)], col.capitalize()] = v
    return df
def sig(sym, i, rule="chuan_e_ma60_40", **kw): return {"symbol": sym, "signal_date": DAYS[i], "rule": rule, "ref_close": 100.0, **kw}
CFG = {"hold": 20, "k_slots": 20, "max_new_per_day": 3, "breaker_enabled": False, "sector_cap": 0}
COST = bts._cost()

# 1 單筆：次日開盤進場、持有 20 日收盤出場
P = {"A": flat()}
r = te.simulate(P, [sig("A", 10)], CFG)
t = r["trades"][0]
check("entry/next-open", t["entry_date"] == str(DAYS[11].date()) and abs(t["entry_price"] - 100.0) < 1e-9, str(t))
check("exit/time-stop", t["reason"] == "time_stop" and t["days_held"] == 20 and t["exit_date"] == str(DAYS[30].date()), str(t))
check("net/cost", abs(t["net_ret"] + COST) < 1e-12)
# 2 停利／停損／規則專屬停損
tp = te.simulate({"A": flat(**{"13_high": 113.0})}, [sig("A", 10)], CFG)["trades"][0]
check("tp", tp["reason"] == "take_profit" and abs(tp["gross_ret"] - 0.12) < 1e-9 and tp["days_held"] == 3)
sl = te.simulate({"A": flat(**{"13_low": 84.0})}, [sig("A", 10)], CFG)["trades"][0]
check("sl-15", sl["reason"] == "stop_loss" and abs(sl["gross_ret"] + 0.15) < 1e-9)
sl10 = te.simulate({"A": flat(**{"13_low": 89.0})}, [sig("A", 10, "old_score_v2")], CFG)["trades"][0]
check("sl-oldscore-10", sl10["reason"] == "stop_loss" and abs(sl10["gross_ret"] + 0.10) < 1e-9)
check("sl-global-not-hit", te.simulate({"A": flat(**{"13_low": 89.0})}, [sig("A", 10)], CFG)["trades"][0]["reason"] == "time_stop")
# 3 每日新進上限、順序保留
P5 = {s: flat() for s in "ABCDE"}
r = te.simulate(P5, [sig(s, 10) for s in "ABCDE"], CFG)
check("max_new_per_day", [t["symbol"] for t in r["trades"]] == ["A", "B", "C"] and r["dropped"]["capacity"] == 2, str(r["dropped"]))
# 4 持倉上限 k_slots，出場後釋放
cfg2 = dict(CFG, k_slots=2, hold=5)
r = te.simulate(P5, [sig("A", 10), sig("B", 10), sig("C", 11), sig("D", 17)], cfg2)
check("k_slots", [t["symbol"] for t in r["trades"]] == ["A", "B", "D"], str([t["symbol"] for t in r["trades"]]))
r = te.simulate(P5, [sig("A", 10), sig("B", 15)], dict(CFG, k_slots=1, hold=5))      # A 於 15 日收盤出場；15 日晚間的訊號可使用該名額
check("k_slots/exit-day-frees", [t["symbol"] for t in r["trades"]] == ["A", "B"], str([t["symbol"] for t in r["trades"]]))
r = te.simulate(P5, [sig("A", 10), sig("B", 14)], dict(CFG, k_slots=1, hold=5))
check("k_slots/day-before-exit-blocked", [t["symbol"] for t in r["trades"]] == ["A"])
# 5 規則名額（舊評分 4）
cfg3 = dict(CFG, max_new_per_day=10)
Q = {f"S{i}": flat() for i in range(6)}
r = te.simulate(Q, [sig(f"S{i}", 10, "old_score_v2") for i in range(6)], cfg3)
check("rule_slots", len(r["trades"]) == 4 and r["dropped"]["rule_slots"] == 2, str(r["dropped"]))
# 6 同族群上限
cfg4 = dict(CFG, max_new_per_day=10, sector_cap=3)
sec = {f"S{i}": "電子" for i in range(5)}
r = te.simulate(Q, [sig(f"S{i}", 10) for i in range(5)], cfg4, sector_of=sec)
check("sector_cap", len(r["trades"]) == 3 and r["dropped"]["sector_cap"] == 2, str(r["dropped"]))
# 7 冷卻：第 32 日（entry 起算）仍擋、第 33 日放行；pending 期間以訊號日起算
cfg5 = dict(CFG, hold=3)
first_entry = 11                                   # 訊號 10 → 進場日 11
for gap, want in ((10, False), (31, False), (32, False), (33, True)):
    r = te.simulate({"A": flat()}, [sig("A", 10), sig("A", first_entry + gap)], cfg5)
    check(f"cooldown/gap{gap}", (len(r["trades"]) == 2) == want, f"n={len(r['trades'])}")
r = te.simulate({"A": flat()}, [sig("A", 10), sig("A", 11)], cfg5)
check("cooldown/same-or-next-day", len(r["trades"]) == 1 and r["dropped"]["cooldown"] == 1)
check("cooldown/other-symbol-free", len(te.simulate({"A": flat(), "B": flat()}, [sig("A", 10), sig("B", 11)], cfg5)["trades"]) == 2)
# 8 熔斷：連續虧損 12 筆後暫停新進場
cfgb = dict(CFG, breaker_enabled=True, max_new_per_day=5, hold=5)
syms = {f"L{i}": flat(**{f"{i + 12}_low": 80.0}) for i in range(14)}     # 每檔進場後次日跌破停損
syms.update({f"Z{i}": flat() for i in range(10)})
sigs = [sig(f"L{i}", i + 10) for i in range(14)] + [sig(f"Z{i}", 30 + i) for i in range(10)]
r = te.simulate(syms, sigs, cfgb)
check("breaker/triggered", r["breaker_pause_days"] > 0 and r["dropped"]["breaker"] > 0, str((r["breaker_pause_days"], r["dropped"])))
paused_days = set(r["breaker_paused_dates"])
check("breaker/no-entry-while-paused", all(pd.Timestamp(t["signal_date"]) not in {pd.Timestamp(x) for x in paused_days} for t in r["trades"]))
check("breaker/resumes", any(t["symbol"].startswith("Z") for t in r["trades"]))
# 9 漲停開盤不可買（以未還原價判定）
raw = {"A": flat(**{"11_open": 110.0, "11_high": 110.0, "11_close": 110.0})}
adj = {"A": flat()}
r = te.simulate(adj, [sig("A", 10)], CFG, opts={"raw_prices": raw, "block_limit_up_buy": True})
check("limit-up/blocked", len(r["trades"]) == 0 and r["dropped"]["limit_up_buy"] == 1)
check("limit-up/off-by-default", len(te.simulate(adj, [sig("A", 10)], CFG, opts={"raw_prices": raw})["trades"]) == 1)
# 10 成本壓力與滑價
b = te.simulate(P, [sig("A", 10)], CFG)["trades"][0]["net_ret"]
c = te.simulate(P, [sig("A", 10)], CFG, opts={"cost_mult": 1.5, "slippage": 0.001})["trades"][0]["net_ret"]
check("cost/slippage", abs((b - c) - (0.5 * COST + 0.002)) < 1e-12, f"{b} {c}")
# 11 資料不足以出場者不計入已平倉；無價格、壞訊號列入報告
r = te.simulate({"A": flat(n=15)}, [sig("A", 10), sig("ZZZ", 10), {"symbol": "A"}, "x", None], CFG)
check("unfinished", len(r["trades"]) == 0 and r["unfinished"] == 1 and r["dropped"]["no_price"] == 1 and r["rejected_signals"] == 3, str((r["unfinished"], r["dropped"], r["rejected_signals"])))
# 12 無前視：截掉出場日之後的資料，已完成交易不變
full = te.simulate({"A": flat(**{"13_high": 113.0})}, [sig("A", 10)], CFG)["trades"]
cut = te.simulate({"A": flat(**{"13_high": 113.0}, n=14)}, [sig("A", 10)], CFG)["trades"]
check("nolookahead/trade-same", full == cut)
# 13 直接呼叫同一批函式（不是另寫一套）
calls = {"exit": 0, "pick": 0, "slots": 0, "cap": 0, "breaker": 0}
orig = (bts.evaluate_exit, bts.pick_new_entries, bts.limit_rule_slots, rb.sector_cap_filter, rb.evaluate_breaker)
def w(name, f):
    def g(*a, **k): calls[name] += 1; return f(*a, **k)
    return g
bts.evaluate_exit, bts.pick_new_entries, bts.limit_rule_slots, rb.sector_cap_filter, rb.evaluate_breaker = (w("exit", orig[0]), w("pick", orig[1]), w("slots", orig[2]), w("cap", orig[3]), w("breaker", orig[4]))
te.simulate(P, [sig("A", 10)], dict(CFG, breaker_enabled=True, sector_cap=3))
bts.evaluate_exit, bts.pick_new_entries, bts.limit_rule_slots, rb.sector_cap_filter, rb.evaluate_breaker = orig
check("same-functions", all(v > 0 for v in calls.values()), str(calls))
# 14 輸入不被修改、可重現、壞輸入
Pc, Sc, Cc = copy.deepcopy(P), [sig("A", 10)], dict(CFG)
S0 = copy.deepcopy(Sc); a = te.simulate(Pc, Sc, Cc)
check("immutable", Sc == S0 and Cc == CFG and all(Pc[k].equals(P[k]) for k in P)); check("repeat", a == te.simulate(Pc, Sc, Cc))
for bad in (None, "x", {"a": 1}):
    try: te.simulate(P, bad, CFG); check(f"bad-signals-{bad}", False)
    except TypeError: check(f"bad-signals-{bad}", True)
try: te.simulate(None, [], CFG); check("bad-prices", False)
except TypeError: check("bad-prices", True)
check("empty", te.simulate(P, [], CFG)["trades"] == [])
for bo in ({"cost_mult": 0}, {"cost_mult": True}, {"slippage": -0.1}, {"slippage": 0.5}):
    try: te.simulate(P, [sig("A", 10)], CFG, opts=bo); check(f"bad-opts-{bo}", False)
    except ValueError: check(f"bad-opts-{bo}", True)
# 15 統計
s = te.summarize([{"net_ret": 0.1, "reason": "take_profit"}, {"net_ret": -0.05, "reason": "stop_loss"}, {"net_ret": -0.05, "reason": "stop_loss"}, {"net_ret": 0.02, "reason": "time_stop"}])
check("summ/basic", s["n"] == 4 and abs(s["win_pct"] - 50.0) < 1e-9 and abs(s["avg_net_pct"] - 0.5) < 1e-9 and s["max_consecutive_losses"] == 2 and abs(s["profit_factor"] - 1.2) < 1e-9, str(s))
check("summ/empty", te.summarize([])["n"] == 0 and te.summarize([])["win_pct"] is None)
print(f"斷言 {N[0]}；失敗 {len(FAILS)}")
for f in FAILS: print("FAIL", f)
sys.exit(1 if FAILS else 0)
