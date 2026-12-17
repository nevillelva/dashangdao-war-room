"""B-2 接入研究回測：冷卻閘門測試（純離線，合成資料）。
涵蓋：預設關閉不改輸出、三種口徑（無冷卻／20 交易日／正式口徑）、缺值與型別、輸入不被修改、重複與平行、
以及營收動能、舊評分回測的接入點（預設關閉時完全沿用原行為；開啟時只減少訊號、並附統計）。
任何失敗以 exit code 1 結束。"""
import sys, copy, json, datetime as dt, threading
import numpy as np
import pandas as pd
import backtest_cooldown_gate as g
import backtest_winrate_tuning as bw
import backtest_revenue as brv
import backtest_oldscore as bos

FAILS = []
N = [0]
def check(name, cond, detail=""):
    N[0] += 1
    if not cond:
        FAILS.append(f"{name} {detail}")

D = dt.date
def ev(sym, sig, ent, pos=None):
    e = {"sym": sym, "signal_date": sig, "entry_date": ent}
    if pos is not None: e["pos"] = pos
    return e

# --- 預設關閉：全部放行、不呼叫任何冷卻判定
for m in (None, "none", "off"):
    acc, st = g.gate_signal_events([ev("X", D(2026,1,5), D(2026,1,6)), ev("X", D(2026,1,6), D(2026,1,7))], m)
    check(f"off/{m}", acc == [True, True] and st["blocked"] == 0)
check("off/empty", g.gate_signal_events([], "formal")[0] == [])

# --- 正式口徑：以成交日起算，第 32 日擋、第 33 日解除（entry_date＝成交日）
first = ev("X", D(2026,1,5), D(2026,1,6))
for gap, want in ((1, False), (31, False), (32, False), (33, True), (34, True)):
    second_sig = D(2026,1,6) + dt.timedelta(days=gap)
    acc, st = g.gate_signal_events([first, ev("X", second_sig, second_sig + dt.timedelta(days=1))], "formal")
    check(f"formal/gap{gap}", acc == [True, want], f"got={acc}")
# 被擋的訊號不占冷卻：A 成交；B(第10日)被擋；C 在 A 成交日起第 33 日放行（若 B 占冷卻則會被擋）
a = ev("X", D(2026,1,5), D(2026,1,6)); b = ev("X", D(2026,1,16), D(2026,1,17)); c = ev("X", D(2026,2,8), D(2026,2,9))
acc, st = g.gate_signal_events([a, b, c], "formal")
check("formal/blocked-not-occupy", acc == [True, False, True] and st["blocked"] == 1, f"got={acc}")
# 不同股票互不影響；亂序輸入結果依日期處理且回傳對齊原順序
acc, _ = g.gate_signal_events([ev("Y", D(2026,1,10), D(2026,1,11)), a, ev("X", D(2026,1,20), D(2026,1,21))], "formal")
check("formal/order-aligned", acc == [True, True, False], f"got={acc}")
# 同日同股兩筆：只留一筆
acc, _ = g.gate_signal_events([ev("X", D(2026,1,5), D(2026,1,6)), ev("X", D(2026,1,5), D(2026,1,6))], "formal")
check("formal/same-day-dup", acc == [True, False], f"got={acc}")
# 型別等價：字串、datetime、pandas Timestamp、numpy datetime64
for conv in (lambda d: d.isoformat(), lambda d: dt.datetime(d.year, d.month, d.day), lambda d: pd.Timestamp(d), lambda d: np.datetime64(d)):
    acc, _ = g.gate_signal_events([ev("X", conv(D(2026,1,5)), conv(D(2026,1,6))), ev("X", conv(D(2026,2,8)), conv(D(2026,2,9)))], "formal")
    check("formal/type-equiv", acc == [True, True], f"got={acc}")

# --- 缺值與錯誤型別：不可比較，不放行、不拋例外、不影響其他股票
bad = [ev("X", None, D(2026,1,6)), ev("X", D(2026,1,5), None), ev("X", "abc", "def"), ev("X", True, False),
       ev("X", 20260105, 20260106), ev("X", float("nan"), D(2026,1,6)), ev("X", pd.NaT, pd.NaT),
       ev("X", D(2026,1,6), D(2026,1,5)), {"sym": None, "signal_date": D(2026,1,5), "entry_date": D(2026,1,6)}, {}, "notadict", None, 5]
for i, e in enumerate(bad):
    try:
        acc, st = g.gate_signal_events([e, ev("Z", D(2026,1,5), D(2026,1,6))], "formal")
        check(f"bad-{i}", acc == [False, True] and st["incomparable"] == 1, f"got={acc} st={st}")
    except Exception as ex:  # noqa
        check(f"bad-{i}", False, f"拋例外 {type(ex).__name__}")
try:
    g.gate_signal_events([a], "unknown-mode"); check("mode-invalid", False, "未拋 ValueError")
except ValueError:
    check("mode-invalid", True)
try:
    g.gate_signal_events(None, "formal"); check("events-none", False)
except Exception:
    check("events-none", True)

# --- 20 交易日口徑：與既有 apply_cooldown 完全一致
rng = np.random.default_rng(5)
pos = sorted(rng.choice(400, size=60, replace=False).tolist())
evs = [ev("X", D(2026,1,1) + dt.timedelta(days=p), D(2026,1,2) + dt.timedelta(days=p), pos=p) for p in pos]
acc, st = g.gate_signal_events(evs, "td20")
want = set(bw.apply_cooldown(pos).tolist())
check("td20/equals-apply_cooldown", [e["pos"] in want for e in evs] == acc)
acc, st = g.gate_signal_events([ev("X", D(2026,1,5), D(2026,1,6))], "td20")
check("td20/missing-pos", acc == [False] and st["incomparable"] == 1)

# --- 輸入不被修改、重複與平行
evs0 = [a, b, c, ev("Y", D(2026,1,10), D(2026,1,11))]
snap = copy.deepcopy(evs0)
ref = g.gate_signal_events(evs0, "formal")
check("immutable", evs0 == snap)
for _ in range(100):
    check("repeat", g.gate_signal_events(evs0, "formal") == ref)
errs = []
def worker():
    for _ in range(200):
        if g.gate_signal_events(evs0, "formal") != ref: errs.append(1)
ts = [threading.Thread(target=worker) for _ in range(8)]
[t.start() for t in ts]; [t.join() for t in ts]
check("parallel", not errs)

# --- 接入點：營收動能（合成資料）
prices, rev = brv.synthetic()
base = brv.run_backtest(prices, rev, null_reps=20, seed=7)
off = brv.run_backtest(prices, rev, null_reps=20, seed=7, cooldown_mode=None)
check("rev/off-identical", json.dumps(base, sort_keys=True, default=str) == json.dumps(off, sort_keys=True, default=str))
check("rev/off-no-cooldown-key", "cooldown" not in base)
on = brv.run_backtest(prices, rev, null_reps=20, seed=7, cooldown_mode="formal")
check("rev/on-has-stats", on.get("cooldown", {}).get("mode") == "formal" and on["cooldown"]["blocked"] >= 0)
for fam, v in base["families"].items():
    n0 = v.get("n_signal", 0); n1 = on["families"][fam].get("n_signal", 0)
    check(f"rev/on-not-more/{fam}", n1 <= n0, f"{n0}->{n1}")
check("rev/on-some-blocked", sum(on["cooldown"]["blocked_by_family"].values()) > 0)
check("rev/on-deterministic", json.dumps(on, sort_keys=True, default=str) == json.dumps(brv.run_backtest(prices, rev, null_reps=20, seed=7, cooldown_mode="formal"), sort_keys=True, default=str))
td = brv.run_backtest(prices, rev, null_reps=20, seed=7, cooldown_mode="td20")
check("rev/td20-stats", td.get("cooldown", {}).get("mode") == "td20")
# --- 接入點：舊評分（合成資料）
p2, c2, r2 = bos.synthetic()
b2 = bos.run_backtest(p2, c2, r2, eval_years=5, reps=20)
o2 = bos.run_backtest(p2, c2, r2, eval_years=5, reps=20, cooldown_mode=None)
for d in (b2, o2): d.pop("elapsed_s", None)
check("old/off-identical", json.dumps(b2, sort_keys=True, default=str) == json.dumps(o2, sort_keys=True, default=str))
check("old/off-no-cooldown-key", "cooldown" not in b2)
n2 = bos.run_backtest(p2, c2, r2, eval_years=5, reps=20, cooldown_mode="formal")
check("old/on-has-stats", n2.get("cooldown", {}).get("mode") == "formal")
for nm, v in b2["sets"].items():
    check(f"old/on-not-more/{nm}", n2["sets"][nm]["n_picks"] <= v["n_picks"])
check("old/entry-basis-label", n2.get("cooldown", {}).get("entry_basis") == "main:次日收盤")

print(f"斷言 {N[0]}；失敗 {len(FAILS)}")
for f in FAILS: print("FAIL", f)
sys.exit(1 if FAILS else 0)
