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
# 16【R30】輸入守恆與進場開盤檢查（每筆有效訊號都要有去向；壞開盤只排除自己）
def run(*a, **k):
    try: return te.simulate(*a, **k)
    except Exception as ex: return ex  # noqa: BLE001
def acct(r): return len(r["trades"]) + r["unfinished"] + r["rejected_signals"] + sum(r["dropped"].values()) if isinstance(r, dict) else -1
def bframe(start="2026-01-05", n=40, op=100.0):
    return pd.DataFrame({"Open": op, "High": 101.0, "Low": 99.0, "Close": 100.0}, index=pd.bdate_range(start, periods=n))
def bsig(sym, d): return {"symbol": sym, "signal_date": pd.Timestamp(d), "rule": "chuan_e_ma60_40"}
CFGR = {"hold": 2, "k_slots": 10, "max_new_per_day": 10, "breaker_enabled": False, "sector_cap": 0}
FRI, SAT, MON = "2026-01-09", "2026-01-10", "2026-01-12"
r = run({"A": bframe(), "B": bframe()}, [bsig("A", FRI), bsig("B", SAT)], CFGR)
ok = isinstance(r, dict)
check("r30/weekend-conserve", ok and acct(r) == 2, str(r if not ok else (acct(r), r["dropped"])))
eb = [t for t in r["trades"] if t["symbol"] == "B"] if ok else []
check("r30/weekend-next-trading-day", len(eb) == 1 and eb[0]["entry_date"] == MON and eb[0]["signal_date"] == SAT, str(eb))
ea = [t for t in r["trades"] if t["symbol"] == "A"] if ok else []
check("r30/friday-unchanged", len(ea) == 1 and ea[0]["entry_date"] == MON, str(ea))
last = bframe().index[-1]
r = run({"A": bframe()}, [bsig("A", last + pd.Timedelta(days=3))], CFGR)
check("r30/after-last-no_next_day", isinstance(r, dict) and r["dropped"]["no_next_day"] == 1 and acct(r) == 1, str(r if not isinstance(r, dict) else r["dropped"]))
r = run({"A": bframe()}, [bsig("A", last)], CFGR)
check("r30/on-last-no_next_day", isinstance(r, dict) and r["dropped"]["no_next_day"] == 1 and acct(r) == 1)
r = run({"A": bframe()}, [bsig("A", "2026-01-01")], CFGR)
check("r30/before-first-uses-first-day", isinstance(r, dict) and len(r["trades"]) == 1 and r["trades"][0]["entry_date"] == "2026-01-05" and acct(r) == 1, str(r if not isinstance(r, dict) else r["trades"]))
r = run({}, [bsig("A", FRI), bsig("B", SAT)], CFGR)
check("r30/empty-prices-no_price", isinstance(r, dict) and r["dropped"]["no_price"] == 2 and acct(r) == 2, str(r if not isinstance(r, dict) else r["dropped"]))
r = run({"A": bframe().iloc[0:0]}, [bsig("A", FRI)], CFGR)
check("r30/empty-frame-no_price", isinstance(r, dict) and r["dropped"]["no_price"] == 1 and acct(r) == 1)
# 非交易日的額外訊號不改變交易日訊號的結果與熔斷狀態
for bcfg in (CFGR, dict(CFGR, breaker_enabled=True)):
    base_r = run({"A": bframe()}, [bsig("A", FRI)], bcfg)
    plus_r = run({"A": bframe()}, [bsig("A", FRI), bsig("X", SAT)], bcfg)
    check(f"r30/extra-weekend-isolated-breaker{bcfg['breaker_enabled']}", isinstance(plus_r, dict) and plus_r["trades"] == base_r["trades"]
          and plus_r["breaker_pause_days"] == base_r["breaker_pause_days"] and plus_r["dropped"]["no_price"] == base_r["dropped"]["no_price"] + 1)
# 進場開盤：NaN／Inf／-Inf／0／負數／非數字 → bad_entry_price，不建交易、不呼叫 evaluate_exit
def bad_open(v):
    df = bframe(); df["Open"] = df["Open"].astype(object); df.loc[df.index[5], "Open"] = v
    return df
sig_day = bframe().index[4]
for v in (float("nan"), float("inf"), float("-inf"), 0.0, -5.0, "abc", None):
    calls_e = [0]; o_e = bts.evaluate_exit
    def spy(*a, **k): calls_e[0] += 1; return o_e(*a, **k)
    bts.evaluate_exit = spy
    try: r = run({"N": bad_open(v)}, [{"symbol": "N", "signal_date": sig_day, "rule": "chuan_e_ma60_40"}], CFGR)
    finally: bts.evaluate_exit = o_e
    check(f"r30/bad-open-{v!r}", isinstance(r, dict) and r["trades"] == [] and r["unfinished"] == 0 and r["dropped"].get("bad_entry_price") == 1
          and acct(r) == 1 and calls_e[0] == 0, str(r if not isinstance(r, dict) else (r["trades"], r["dropped"], calls_e[0])))
for v in (0.0, float("nan"), "abc"):
    two = [{"symbol": "Z", "signal_date": sig_day, "rule": "chuan_e_ma60_40"}, {"symbol": "G", "signal_date": sig_day, "rule": "chuan_e_ma60_40"}]
    r = run({"Z": bad_open(v), "G": bframe()}, two, CFGR)
    okg = isinstance(r, dict) and [t["symbol"] for t in r["trades"]] == ["G"] and r["dropped"].get("bad_entry_price") == 1 and acct(r) == 2
    check(f"r30/bad-open-isolated-{v!r}", okg, str(r if not isinstance(r, dict) else (r["trades"], r["dropped"])))
    sm = te.summarize(r["trades"]) if isinstance(r, dict) else {}
    check(f"r30/summary-clean-{v!r}", sm.get("n") == 1 and sm.get("avg_net_pct") is not None and np.isfinite(sm["avg_net_pct"]), str(sm))
# 綜合批次守恆＋64 執行緒一致＋輸入與模組預設值不被修改
from concurrent.futures import ThreadPoolExecutor
MIXP = {"A": bframe(), "B": bframe(), "Z": bad_open(0.0), "N": bad_open(float("nan")), "S": bad_open("abc")}
MIXS = [bsig("A", FRI), bsig("B", SAT), bsig("A", FRI), bsig("Q", FRI), bsig("A", "2025-12-31"), bsig("B", last + pd.Timedelta(days=5)),
        {"symbol": "Z", "signal_date": sig_day, "rule": "chuan_e_ma60_40"}, {"symbol": "N", "signal_date": sig_day, "rule": "chuan_e_ma60_40"},
        {"symbol": "S", "signal_date": sig_day, "rule": "chuan_e_ma60_40"}, {"symbol": "", "signal_date": FRI}, {"symbol": "A", "signal_date": "bad"}, "x"]
MIXC = dict(CFGR, max_new_per_day=3, k_slots=4)
P0, S0m, C0 = {k: v.copy(deep=True) for k, v in MIXP.items()}, copy.deepcopy(MIXS), copy.deepcopy(MIXC)
D0 = (copy.deepcopy(bts.DEFAULT_CFG), copy.deepcopy(rb.DEFAULTS), tuple(te.DROP_KEYS))
ser = run(MIXP, MIXS, MIXC)
check("r30/mixed-conserve", isinstance(ser, dict) and acct(ser) == len(MIXS), str(ser if not isinstance(ser, dict) else (acct(ser), len(MIXS), ser["dropped"])))
with ThreadPoolExecutor(64) as ex:
    par = list(ex.map(lambda _: run(MIXP, MIXS, MIXC), range(64)))
check("r30/threads64-same", all(repr(x) == repr(ser) for x in par) and isinstance(ser, dict))
check("r30/inputs-unchanged", MIXS == S0m and MIXC == C0 and all(MIXP[k].equals(P0[k]) and list(MIXP[k].dtypes) == list(P0[k].dtypes) for k in P0))
check("r30/module-defaults-unchanged", bts.DEFAULT_CFG == D0[0] and rb.DEFAULTS == D0[1] and tuple(te.DROP_KEYS) == D0[2])
print(f"斷言 {N[0]}；失敗 {len(FAILS)}")
for f in FAILS: print("FAIL", f)
sys.exit(1 if FAILS else 0)
