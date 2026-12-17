"""P1-5 歷史重播分類與隨機對照產生器測試（離線、合成）。"""
import sys, copy
import replay_control as rc
FAILS = []; N = [0]
def check(name, cond, detail=""):
    N[0] += 1
    if not cond: FAILS.append(f"{name} {detail}")
A = {"symbol": "1101", "rule": "pullback_burst", "signal_date": "2026-10-05", "entry_date": "2026-10-06", "entry_price": 50.0,
     "exit_date": "2026-10-20", "exit_price": 56.0, "reason": "take_profit", "net_ret": 0.1141, "code_version_ok": True, "data_version_ok": True}
R = {"symbol": "1101", "rule": "pullback_burst", "signal_date": "2026-10-05", "entry_date": "2026-10-06", "entry_price": 50.0,
     "exit_date": "2026-10-20", "exit_price": 56.0, "reason": "take_profit", "net_ret": 0.1141}
c = lambda a, r, **k: rc.classify_trade(a, r, **k)["class"]
check("match", c(A, R) == "MATCH")
check("match/tiny-price-noise", c(A, dict(R, entry_price=50.1, exit_price=56.05, net_ret=0.1143)) == "MATCH")
check("signal-diff", c(A, None) == "SIGNAL_DIFF")
check("price-diff/entry-price", c(A, dict(R, entry_price=52.0)) == "PRICE_DIFF")
check("price-diff/entry-date", c(A, dict(R, entry_date="2026-10-07")) == "PRICE_DIFF")
check("exit-diff/date", c(A, dict(R, exit_date="2026-10-19")) == "EXIT_DIFF")
check("exit-diff/reason", c(A, dict(R, reason="time_stop")) == "EXIT_DIFF")
check("exit-diff/net", c(A, dict(R, net_ret=0.05)) == "EXIT_DIFF")
check("priority/price-before-exit", c(A, dict(R, entry_price=52.0, exit_date="2026-10-19")) == "PRICE_DIFF")
# 版本或資料無法確認者不得判 MATCH
for k in ("code_version_ok", "data_version_ok"):
    for v in (False, None, "yes"):
        check(f"notrepro/{k}-{v}", c(dict(A, **{k: v}), R) == "NOT_REPRODUCIBLE")
    d = dict(A); d.pop(k)
    check(f"notrepro/missing-{k}", c(d, R) == "NOT_REPRODUCIBLE")
# 缺必要欄位或價格資料不足 → NO_DATA
for k in ("symbol", "signal_date", "entry_price", "exit_date", "net_ret"):
    d = dict(A); d.pop(k); check(f"nodata/{k}", c(d, R) == "NO_DATA")
check("nodata/nan", c(dict(A, net_ret=float("nan")), R) == "NO_DATA")
check("nodata/replay-flag", c(A, None, replay_has_data=False) == "NO_DATA")
check("nodata/not-dict", rc.classify_trade(None, R)["class"] == "NO_DATA" and rc.classify_trade("x", R)["class"] == "NO_DATA")
check("never-match-when-flag", all(c(dict(A, code_version_ok=x), R) != "MATCH" for x in (False, None)))
# 彙總與一致率
rows = [rc.classify_trade(A, R), rc.classify_trade(A, None), rc.classify_trade(dict(A, code_version_ok=False), R)]
s = rc.summarize_classes(rows)
check("summ", s["n"] == 3 and s["counts"]["MATCH"] == 1 and s["counts"]["SIGNAL_DIFF"] == 1 and s["counts"]["NOT_REPRODUCIBLE"] == 1 and abs(s["match_rate_of_comparable"] - 0.5) < 1e-9, str(s))
check("summ/empty", rc.summarize_classes([])["n"] == 0 and rc.summarize_classes([])["match_rate_of_comparable"] is None)
for bad in (None, "x"):
    try: rc.summarize_classes(bad); check(f"summ-bad-{bad}", False)
    except TypeError: check(f"summ-bad-{bad}", True)
# 輸入不被修改
a0, r0 = copy.deepcopy(A), copy.deepcopy(R); rc.classify_trade(A, R); check("immutable", A == a0 and R == r0)
# 隨機對照
U = {"2026-10-05": [f"{1000 + i}" for i in range(50)][::-1], "2026-10-06": [f"{1000 + i}" for i in range(5)]}
counts = {"2026-10-05": 3, "2026-10-06": 2}
s0 = rc.random_signals(counts, U, sim_index=0, base_seed=2026)
s0b = rc.random_signals(counts, U, sim_index=0, base_seed=2026)
s1 = rc.random_signals(counts, U, sim_index=1, base_seed=2026)
check("rand/count", len(s0) == 5 and sum(1 for x in s0 if x["signal_date"] == "2026-10-05") == 3)
check("rand/deterministic", s0 == s0b); check("rand/differs-by-index", s0 != s1)
check("rand/no-dup-per-day", all(len({x["symbol"] for x in s0 if x["signal_date"] == d}) == n for d, n in counts.items()))
check("rand/in-universe", all(x["symbol"] in U[x["signal_date"]] for x in s0))
U2 = {"2026-10-05": list(reversed(U["2026-10-05"])), "2026-10-06": U["2026-10-06"]}
check("rand/universe-order-irrelevant", rc.random_signals(counts, U2, 0, 2026) == s0)
check("rand/seed-matters", rc.random_signals(counts, U, 0, 7) != s0)
check("rand/cap", rc.random_signals({"2026-10-06": 9}, U, 0, 1)[0:1] != [] and len(rc.random_signals({"2026-10-06": 9}, U, 0, 1)) == 5)
check("rand/empty-universe-day", rc.random_signals({"2026-10-09": 2}, U, 0, 1) == [])
for bad in ({"2026-10-05": -1}, {"2026-10-05": True}, {"2026-10-05": 1.5}):
    try: rc.random_signals(bad, U, 0, 1); check(f"rand-bad-{bad}", False)
    except ValueError: check(f"rand-bad-{bad}", True)
for bad in ((-1, 1), (True, 1), (0, "a"), (0, None)):
    try: rc.random_signals(counts, U, bad[0], bad[1]); check(f"rand-badseed-{bad}", False)
    except ValueError: check(f"rand-badseed-{bad}", True)
check("rand/rule-tag", all(x["rule"] == "random_control" for x in s0) and rc.random_signals(counts, U, 0, 1, rule="r2")[0]["rule"] == "r2")
print(f"斷言 {N[0]}；失敗 {len(FAILS)}")
for f in FAILS: print("FAIL", f)
sys.exit(1 if FAILS else 0)
