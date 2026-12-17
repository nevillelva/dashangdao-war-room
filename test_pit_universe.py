"""P1-2 時點母體測試（離線、合成資料）。任何失敗 exit 1。"""
import sys, datetime as dt
import numpy as np, pandas as pd
import pit_universe as pu
FAILS = []; N = [0]
def check(name, cond, detail=""):
    N[0] += 1
    if not cond: FAILS.append(f"{name} {detail}")

days = pd.bdate_range("2026-01-05", periods=60)
def panel(spec):
    """spec: {sym: (value_per_day, first_idx, last_idx)}；close=10，volume=value/10。"""
    rows = []
    for s, (v, a, b) in spec.items():
        for i, d in enumerate(days):
            if a <= i <= b: rows.append((s, d, 10.0, v / 10.0))
    return pd.DataFrame(rows, columns=["symbol", "date", "close_unadj", "volume"])
base = panel({"1101": (900, 0, 59), "1102": (800, 0, 59), "1103": (700, 0, 59), "1104": (600, 0, 59), "1105": (500, 0, 59)})

u, rep = pu.build_universe(base, {}, {}, top_n=3)
d30 = days[30]
check("topn/size", len(u[d30]) == 3)
check("topn/order", u[d30] == ["1101", "1102", "1103"], str(u[d30]))
check("warmup/none", all(len(u[d]) == 0 for d in days[:20]), "前 20 個交易日不足 20 日歷史應為空")
check("warmup/first-valid", len(u[days[20]]) == 3)
# 只用前一日資料：第 d 日以後（含 d）的資料被竄改，d 日母體不變
ref = pu.build_universe(base, {}, {}, top_n=3)[0]
for k in (25, 30, 45):
    p2 = base.copy(); m = p2["date"] >= days[k]
    p2.loc[m & (p2.symbol == "1105"), "volume"] = 1e9      # 1105 成交值暴增
    p2.loc[m & (p2.symbol == "1101"), "volume"] = 1.0
    got = pu.build_universe(p2, {}, {}, top_n=3)[0]
    check(f"nolookahead/same-through-{k}", all(got[d] == ref[d] for d in days[: k + 1]), f"k={k}")
p3 = base.copy(); p3.loc[(p3.date == days[29]) & (p3.symbol == "1105"), "volume"] = 1e12
check("lookahead/prev-day-matters", pu.build_universe(p3, {}, {}, top_n=3)[0][days[30]][0] == "1105")
# 未上市不入選／下市後不入選
lst = {"1101": days[40].date()}
u2, _ = pu.build_universe(base, lst, {}, top_n=3)
check("listing/before", "1101" not in u2[days[39]] and "1101" not in u2[days[30]])
check("listing/on-day", "1101" in u2[days[40]])
dl = {"1102": days[45].date()}
u3, r3 = pu.build_universe(base, {}, dl, top_n=3)
check("delist/before-in", "1102" in u3[days[44]])
check("delist/on-day-out", "1102" not in u3[days[45]] and "1102" not in u3[days[50]])
# 型別：字串／Timestamp
u4, _ = pu.build_universe(base, {"1101": "2026-03-02"}, {"1102": pd.Timestamp("2026-03-10")}, top_n=3)
check("types/str-ts", "1101" not in u4[pd.Timestamp("2026-02-27")] and "1102" not in u4[pd.Timestamp("2026-03-10")])
# 資料缺漏：中間缺一天 → 該窗不合格並計數
gap = base[~((base.symbol == "1101") & (base.date == days[35]))]
u5, r5 = pu.build_universe(gap, {}, {}, top_n=3)
check("gap/excluded", "1101" not in u5[days[36]] and "1101" not in u5[days[55]] and "1101" in u5[days[56]], str(u5[days[56]]))
check("gap/reported", r5["incomplete_window_symbol_days"] > 0)
# 上市日未知 → 以資料首日推定並列報
check("listing/inferred-reported", "1101" in r3["listing_inferred"])
# 壞資料：非正價、NaN、重複、缺欄位
bad = base.copy(); bad.loc[0, "close_unadj"] = -1
try: pu.build_universe(bad, {}, {}, top_n=3); check("bad/neg", False)
except ValueError: check("bad/neg", True)
try: pu.build_universe(base.drop(columns=["volume"]), {}, {}, top_n=3); check("bad/col", False)
except ValueError: check("bad/col", True)
try: pu.build_universe(pd.concat([base, base.iloc[:1]]), {}, {}, top_n=3); check("bad/dup", False)
except ValueError: check("bad/dup", True)
for n in (0, -1, True, 1.5, None):
    try: pu.build_universe(base, {}, {}, top_n=n); check(f"bad/topn-{n}", False)
    except ValueError: check(f"bad/topn-{n}", True)
try: pu.build_universe(base, {}, {"1101": "garbage"}, top_n=3); check("bad/date", False)
except ValueError: check("bad/date", True)
check("empty/panel", pu.build_universe(base.iloc[0:0], {}, {}, top_n=3)[0] == {})
# 輸入不被修改、可重現
snap = base.copy(); a = pu.build_universe(base, lst, dl, top_n=3)
check("immutable", base.equals(snap)); check("repeat", a == pu.build_universe(base, lst, dl, top_n=3))
# 同分以代號排序（穩定）
tie = panel({"2002": (500, 0, 59), "2001": (500, 0, 59), "2003": (500, 0, 59)})
check("tie/by-symbol", pu.build_universe(tie, {}, {}, top_n=2)[0][days[30]] == ["2001", "2002"])
# 比較
c = pu.compare_universes(["1101", "1102", "1103"], ["1102", "1103", "1104"])
check("compare", c["only_a"] == ["1101"] and c["only_b"] == ["1104"] and abs(c["jaccard"] - 0.5) < 1e-9)
check("compare/empty", pu.compare_universes([], [])["jaccard"] is None)
N_ORIG = N[0]; F_ORIG = len(FAILS)

# ===== R25：PR #26 兩項 Medium（訊號日當日無行情；代號型別失配）=====
def run(*a, **k):
    try: return ("ok", pu.build_universe(*a, **k))
    except Exception as e: return ("exc", e)
def is_verr(r): return r[0] == "exc" and isinstance(r[1], ValueError)
full = pu.build_universe(base, {}, {}, top_n=3)
# M1-a 排名第一的 1101 只缺訊號日 d30 當天行情，d31 起恢復
miss = base[~((base.symbol == "1101") & (base.date == days[30]))]
r = run(miss, {}, {}, top_n=3)
check("r25/m1-signal-day-missing-out", r[0] == "ok" and "1101" not in r[1][0][days[30]], str(r[1])[:120])
check("r25/m1-day-before-in", r[0] == "ok" and r[1][0][days[29]] == full[0][days[29]])
check("r25/m1-recover-after-window", r[0] == "ok" and "1101" in r[1][0][days[51]])
check("r25/m1-missing-count", r[0] == "ok" and r[1][1].get("missing_signal_day_symbol_days") == 1, str(r[1][1] if r[0] == "ok" else r[1])[:160])
# M1-b 最後資料日 d44、未提供下市表：d45 不入選，d0–d44 與完整資料相同（不提前排除）
gone = base[~((base.symbol == "1101") & (base.date >= days[45]))]
r = run(gone, {}, {}, top_n=3)
check("r25/m1-last-day-next-out", r[0] == "ok" and "1101" not in r[1][0][days[45]], str(r[1])[:120])
check("r25/m1-no-early-exclusion", r[0] == "ok" and all(r[1][0][d] == full[0][d] for d in days[:45]))
check("r25/m1-last-day-count", r[0] == "ok" and r[1][1].get("missing_signal_day_symbol_days") == 1)
# M1-c 已知下市日 d45（下市後無資料）：d44 在、d45 起不在；下市後不計入缺行情
r = run(gone, {}, {"1101": days[45].date()}, top_n=3)
check("r25/m1-known-delist", r[0] == "ok" and "1101" in r[1][0][days[44]] and "1101" not in r[1][0][days[45]])
check("r25/m1-known-delist-count0", r[0] == "ok" and r[1][1].get("missing_signal_day_symbol_days") == 0)
# M1-d 正常連續行情：結果不變、計數 0
r = run(base, {}, {}, top_n=3)
check("r25/m1-normal-same", r[0] == "ok" and r[1][0] == full[0])
check("r25/m1-normal-count0", r[0] == "ok" and r[1][1].get("missing_signal_day_symbol_days") == 0)
# M1-e 未來資料竄改／截斷：含缺行情面板仍無 look-ahead
ref_g = run(gone, {}, {}, top_n=3)
for k in (30, 44, 45):
    t = gone.copy(); m = t["date"] >= days[k]
    t.loc[m & (t.symbol == "1105"), "volume"] = 1e9
    rt = run(t, {}, {}, top_n=3); rc = run(gone[gone.date <= days[k]], {}, {}, top_n=3)
    check(f"r25/m1-tamper-{k}", rt[0] == "ok" and ref_g[0] == "ok" and all(rt[1][0][d] == ref_g[1][0][d] for d in days[: k + 1]))
    check(f"r25/m1-truncate-{k}", rc[0] == "ok" and ref_g[0] == "ok" and all(rc[1][0][d] == ref_g[1][0][d] for d in days[: k + 1]))
# M2-a panel symbol 不合法型別或空白 → ValueError（不得自動轉字串）
for nm, v in (("empty", ""), ("blank", "   "), ("int", 1101), ("float", 1101.0), ("bool", True),
              ("bytes", b"1101"), ("none", None), ("nan", float("nan"))):
    t = base.copy(); t["symbol"] = t["symbol"].astype(object); t.loc[0, "symbol"] = v
    check(f"r25/m2-panel-symbol-{nm}", is_verr(run(t, {}, {}, top_n=3)))
for nm, cast in (("int", int), ("float", float)):
    check(f"r25/m2-panel-column-{nm}", is_verr(run(base.assign(symbol=base.symbol.map(cast)), {}, {}, top_n=3)))
# M2-b listing/delisting key 型別不符或未匹配 → ValueError（不得靜默略過）
etf = panel({"0050": (5000, 0, 59), "0056": (4000, 0, 59), "1101": (900, 0, 59)})
check("r25/m2-delist-key-int50", is_verr(run(etf, {}, {50: days[45].date()}, top_n=3)))
check("r25/m2-listing-key-int50", is_verr(run(etf, {50: days[0].date()}, {}, top_n=3)))
for nm, k in (("empty", ""), ("blank", " "), ("int", 1101), ("float", 1101.0), ("bool", True), ("bytes", b"1101")):
    check(f"r25/m2-listing-key-{nm}", is_verr(run(etf, {k: days[0].date()}, {}, top_n=3)))
    check(f"r25/m2-delist-key-{nm}", is_verr(run(etf, {}, {k: days[45].date()}, top_n=3)))
check("r25/m2-listing-key-unmatched", is_verr(run(etf, {"9999": days[0].date()}, {}, top_n=3)))
check("r25/m2-delist-key-unmatched", is_verr(run(etf, {}, {"0051": days[45].date()}, top_n=3)))
# M2-c 前導零保留；正規字串代號（含 pandas string dtype）不受影響
r = run(etf, {"0050": days[0].date(), "0056": days[0].date()}, {"0056": days[45].date()}, top_n=3)
check("r25/m2-leading-zero", r[0] == "ok" and r[1][0][days[30]] == ["0050", "0056", "1101"]
      and all(type(x) is str for x in r[1][0][days[30]]), str(r[1])[:120])
check("r25/m2-leading-zero-delist", r[0] == "ok" and r[1][0][days[45]] == ["0050", "1101"] and r[1][1]["listing_inferred"] == ["1101"])
r = run(etf.assign(symbol=etf.symbol.astype("string")), {}, {"0056": days[45].date()}, top_n=3)
r0 = run(etf, {}, {"0056": days[45].date()}, top_n=3)
check("r25/m2-string-dtype-same", r[0] == "ok" and r0[0] == "ok" and r[1] == r0[1])
check("r25/m2-dup-after-validate", is_verr(run(pd.concat([etf, etf.iloc[:1]]), {}, {}, top_n=3)))
print(f"原有斷言 {N_ORIG}（失敗 {F_ORIG}）；R25 新增斷言 {N[0] - N_ORIG}（失敗 {len(FAILS) - F_ORIG}）")
print(f"斷言 {N[0]}；失敗 {len(FAILS)}")
for f in FAILS: print("FAIL", f)
sys.exit(1 if FAILS else 0)
