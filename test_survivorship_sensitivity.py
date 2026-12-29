"""P1-3 存活偏差敏感度測試（離線、合成）。"""
import sys, datetime as dt
import survivorship_sensitivity as ss
FAILS = []; N = [0]
def check(name, cond, detail=""):
    N[0] += 1
    if not cond: FAILS.append(f"{name} {detail}")
D = dt.date
U = {D(2026,1,5): ["a"]*10, D(2026,1,6): ["a"]*10}
T = [{"signal_date": D(2026,1,5), "ret": 0.02}, {"signal_date": D(2026,1,5), "ret": 0.04}, {"signal_date": D(2026,1,6), "ret": -0.02}]
base = (0.02 + 0.04 - 0.02) / 3
# 沒有下市 → 與基準完全相同
r = ss.survivorship_sensitivity(T, U, {})
check("none/base", abs(r["baseline"]["mean"] - base) < 1e-12 and r["baseline"]["n"] == 3)
check("none/same", all(abs(s["mean"] - base) < 1e-12 for s in r["scenarios"].values()) and r["ghost_weight_total"] == 0)
# 1 檔在 1/5 之後 30 日下市（窗內）：1/5 兩筆各 w=2*1/10=0.2；1/6 也在窗內 w=1*1/10=0.1
dl = {"z": D(2026,2,4)}
r = ss.survivorship_sensitivity(T, U, dl, shocks=(-0.5,))
w = 0.2 + 0.1
want = (0.04 + (-0.5) * w) / (3 + w)
check("ghost/weight", abs(r["ghost_weight_total"] - w) < 1e-12, str(r["ghost_weight_total"]))
check("ghost/mean", abs(r["scenarios"]["-0.5"]["mean"] - want) < 1e-12, str(r["scenarios"]))
# 窗外（>60 日）與已下市（delist ≤ 訊號日）不計
r = ss.survivorship_sensitivity(T, U, {"z": D(2026,6,1), "y": D(2026,1,5)})
check("window/outside", r["ghost_weight_total"] == 0)
check("window/boundary-60", ss.survivorship_sensitivity([T[0]], U, {"z": D(2026,3,6)})["ghost_weight_total"] > 0)   # 1/5+60=3/6
check("window/boundary-61", ss.survivorship_sensitivity([T[0]], U, {"z": D(2026,3,7)})["ghost_weight_total"] == 0)
# 已有價格資料的下市股不當缺漏
r = ss.survivorship_sensitivity(T, U, dl, missing_symbols=set())
check("missing/filter", r["ghost_weight_total"] == 0)
# 轉負旗標：基準為正，−100% 情境轉負
big = {"z%d" % i: D(2026,2,4) for i in range(5)}
r = ss.survivorship_sensitivity(T, U, big, shocks=(-0.3, -1.0))
check("flip/flag", r["scenarios"]["-1.0"]["mean"] < 0 and r["scenarios"]["-1.0"]["turns_negative"] and r["baseline"]["mean"] > 0)
check("shock/monotone", r["scenarios"]["-1.0"]["mean"] < r["scenarios"]["-0.3"]["mean"])
# 壞資料：不可比較、不計入、不拋例外
bad = T + [{"signal_date": None, "ret": 0.1}, {"signal_date": D(2026,1,5), "ret": float("nan")}, {"signal_date": D(2026,1,5), "ret": "x"}, "z", None, {"signal_date": D(2026,1,5), "ret": True}, {"signal_date": D(2026,1,5), "ret": -1.5}]
r = ss.survivorship_sensitivity(bad, U, {})
check("bad/excluded", r["baseline"]["n"] == 3 and r["incomparable_trades"] == 7, str(r["incomparable_trades"]))
r = ss.survivorship_sensitivity([{"signal_date": D(2026,3,1), "ret": 0.1}], U, dl)
check("noU/reported", r["days_without_universe"] == 1 and r["baseline"]["n"] == 1)
check("empty", ss.survivorship_sensitivity([], U, dl)["baseline"]["n"] == 0 and ss.survivorship_sensitivity([], U, dl)["baseline"]["mean"] is None)
for bad_args in ({"shocks": ()}, {"shocks": (0.5,)}, {"shocks": (-1.5,)}, {"horizon_days": 0}, {"horizon_days": True}):
    try: ss.survivorship_sensitivity(T, U, dl, **bad_args); check(f"args/{bad_args}", False)
    except ValueError: check(f"args/{bad_args}", True)
try: ss.survivorship_sensitivity(None, U, dl); check("args/trades-none", False)
except (TypeError, ValueError): check("args/trades-none", True)
import copy; s1, s2, s3 = copy.deepcopy(T), copy.deepcopy(U), copy.deepcopy(dl)
a = ss.survivorship_sensitivity(T, U, dl); check("immutable", s1 == T and s2 == U and s3 == dl); check("repeat", a == ss.survivorship_sensitivity(T, U, dl))
print(f"斷言 {N[0]}；失敗 {len(FAILS)}")
for f in FAILS: print("FAIL", f)
sys.exit(1 if FAILS else 0)
