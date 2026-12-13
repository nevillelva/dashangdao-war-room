"""B-1：舊評分『停利12%/停損10%/20日』回測成交口徑須與正式端 bt_strategy.evaluate_exit 逐筆一致。
純合成資料、不連網。python3 test_oldscore_formal_exit.py（輸出逐筆對照表）"""
import math
import numpy as np
import pandas as pd
import backtest_oldscore as bo
import bt_strategy as bs

FAIL = []
KEY = "停利12%/停損10%/20日"
TP, SL, HOLD = 0.12, 0.10, 20
ROWS = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  {extra}"))
    if not cond:
        FAIL.append(name)


def mkdf(bars, start="2025-03-03"):
    """bars：第 0 筆為訊號日 S；之後每筆 (O,H,L,C)。"""
    idx = pd.bdate_range(start, periods=len(bars))
    return pd.DataFrame(bars, index=idx, columns=["Open", "High", "Low", "Close"], dtype=float)


def formal(df):
    """正式端：訊號日次一交易日開盤進場，由進場日(含)起判定（同 stage_bt_nightly 口徑）。"""
    ent = df.iloc[1:]
    if ent.empty:
        return None
    E = float(ent["Open"].iloc[0])
    return E, bs.evaluate_exit(ent, E, TP, SL, HOLD)


def back(df):
    A = bo.Arrays({"X": df})
    return bo.exit_trade(A, "X", df.index[0], bo.EXIT_RULES[KEY])


def cmp_case(label, bars, expect_reason=None, expect_days=None, expect_net=None):
    df = mkdf(bars)
    fe, fr = formal(df)
    b = back(df)
    if fr is None:
        check(f"{label}：正式端未出場→回測端 None（未完成不列已平倉）", b is None, b)
        ROWS.append((label, fe, "-", "-", "-", "-", "-", "None", "-", "-", "-", "-", "-", "-", "一致" if b is None else "不一致"))
        return
    ok = (b is not None and b[2] == fr["reason"] and b[1] == fr["days_held"]
          and abs(b[0] - fr["net_ret"]) < 1e-12)
    check(f"{label}：與正式端一致（原因/日數/淨報酬）", ok, f"formal={fr} back={b}")
    if expect_reason: check(f"{label}：原因={expect_reason}", fr["reason"] == expect_reason, fr)
    if expect_days: check(f"{label}：持有日數={expect_days}", fr["days_held"] == expect_days, fr)
    if expect_net is not None: check(f"{label}：淨報酬={expect_net}", abs(fr["net_ret"] - expect_net) < 1e-9, fr)
    eb = bo.exit_trade_formal(bo.Arrays({"X": df}), "X", df.index[0], TP, SL, HOLD)
    ROWS.append((label, fe, fr["exit_price"], fr["reason"], fr["days_held"], round(fr["gross_ret"], 6), round(fr["net_ret"], 6),
                 eb["entry_price"], eb["exit_price"], eb["reason"], eb["days_held"], round(eb["gross_ret"], 6), round(b[0], 6),
                 "", "一致" if ok and eb["exit_price"] == fr["exit_price"] and eb["entry_price"] == fe else "不一致"))


S = (100, 100, 100, 100)
FLAT96 = [(96, 96, 96, 96)] * 25
FLAT100 = [(100, 100, 100, 100)] * 25
C = bs._cost()

# 1 GPT 反例：訊號日後第一根 100/101/89.5/96，之後 96
cmp_case("反例 首根100/101/89.5/96", [S, (100, 101, 89.5, 96)] + FLAT96, "stop_loss", 1, -0.10 - C)
check("反例 淨報酬 = −10.585%", abs(back(mkdf([S, (100, 101, 89.5, 96)] + FLAT96))[0] - (-0.10585)) < 1e-9)
# 2 首日停利 / 3 首日停損 / 4 同根雙觸及
cmp_case("首日停利", [S, (100, 113, 99, 110)] + FLAT100, "take_profit", 1, TP - C)
cmp_case("首日停損", [S, (100, 101, 89, 95)] + FLAT100, "stop_loss", 1, -SL - C)
cmp_case("同根雙觸及→停損", [S, (100, 113, 89, 100)] + FLAT100, "stop_loss", 1, -SL - C)
# 5/6 跳空（k>0 以開盤成交）
cmp_case("跳空停損", [S, (100, 100, 100, 100), (100, 100, 100, 100), (85, 86, 84, 85)] + FLAT100, "stop_loss", 3, 85 / 100 - 1 - C)
cmp_case("跳空停利", [S, (100, 100, 100, 100), (100, 100, 100, 100), (115, 116, 114, 115)] + FLAT100, "take_profit", 3, 0.15 - C)
# 7 第 20 日到期（含進場日共 20 根，收盤出）
cmp_case("第20日到期", [S] + [(100, 101, 99, 100)] * 19 + [(100, 101, 99, 103)] + FLAT100, "time_stop", 20, 0.03 - C)
# 第19根不到期、資料剛好19根不足 → None
cmp_case("19根且未出場→None", [S] + [(100, 101, 99, 100)] * 19)
# 8 資料不足但已提前出場
cmp_case("資料不足但已提前停損", [S, (100, 101, 99, 100), (100, 101, 88, 90)], "stop_loss", 2, -SL - C)
cmp_case("資料不足但已提前停利", [S, (100, 101, 99, 100), (100, 114, 99, 112)], "take_profit", 2, TP - C)
# 9 資料不足且未出場
cmp_case("資料不足且未出場→None", [S, (100, 101, 99, 100), (100, 101, 99, 100)])

# 10 空資料與異常價格
A = bo.Arrays({"X": mkdf([S])})
check("僅訊號日、無次日→None", bo.exit_trade(A, "X", A.d["X"]["idx"][0], bo.EXIT_RULES[KEY]) is None)
check("訊號日不在資料→None", bo.exit_trade(A, "X", pd.Timestamp("2000-01-03"), bo.EXIT_RULES[KEY]) is None)
for nm, bad in [("開盤=0", (0, 1, 0, 1)), ("開盤負值", (-5, 1, -6, 1)), ("開盤NaN", (np.nan, 101, 99, 100)),
                ("窗內NaN", None)]:
    bars = [S, (100, 101, 99, 100), bad if bad else (np.nan, np.nan, np.nan, np.nan)] + FLAT100 if nm == "窗內NaN" else [S, bad] + FLAT100
    r = back(mkdf(bars))
    check(f"異常價格 {nm}→None 或有限值", r is None or math.isfinite(r[0]), r)
    if nm != "窗內NaN":
        check(f"異常價格 {nm}→None", r is None, r)

# 11 既有其他出場實驗不受影響
legacy = {"停利8%/停損8%/10日": ("tpsl", 0.08, 0.08, 10), "持有5日": ("hold", 5), "持有10日": ("hold", 10), "持有20日": ("hold", 20),
          "跌破MA20(滿2日後)": ("ma20", 2, 30), "ATR3倍移動停損": ("atr", 3.0, 30), "連2日收破MA10(滿3日後)": ("ma_conf", 3, 30),
          "實盤現行(破5/10MA+時間停損+早盤+5%)": ("live",)}
check("其他 8 組出場實驗規則定義未變", all(bo.EXIT_RULES[k] == v for k, v in legacy.items()), bo.EXIT_RULES)
dfc = mkdf([S, (100, 101, 89.5, 96)] + FLAT96)
Ac = bo.Arrays({"X": dfc})
r = bo.exit_trade(Ac, "X", dfc.index[0], ("tpsl", 0.08, 0.08, 10))
check("舊『tpsl』路徑行為不變（次日收盤進場，−0.585%、10日、hold）", r is not None and abs(r[0] - (-bo.COST)) < 1e-9 and r[1] == 10 and r[2] == "hold", r)
# 修正路徑僅此一組，且用正式引擎
check("修正組改用 tpsl_formal", bo.EXIT_RULES[KEY][0] == "tpsl_formal" and bo.EXIT_RULES[KEY][1:] == (TP, SL, HOLD), bo.EXIT_RULES[KEY])
check("成本只扣一次（淨=毛−成本）", abs(back(dfc)[0] - ((-0.10) - C)) < 1e-12)

# 12 隨機合成：逐筆與正式端一致
rng = np.random.default_rng(7)
bad_n = 0; n_cases = 400
for t in range(n_cases):
    L = int(rng.integers(3, 40))
    c = 100 * np.cumprod(1 + rng.normal(0, 0.03, L + 1))
    o = c * (1 + rng.normal(0, 0.02, L + 1)); h = np.maximum(o, c) * (1 + abs(rng.normal(0, 0.015, L + 1)))
    l = np.minimum(o, c) * (1 - abs(rng.normal(0, 0.015, L + 1)))
    df = pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c}, index=pd.bdate_range("2025-01-02", periods=L + 1))
    fe, fr = formal(df); b = back(df)
    if fr is None:
        bad_n += b is not None
    else:
        bad_n += not (b is not None and b[2] == fr["reason"] and b[1] == fr["days_held"] and abs(b[0] - fr["net_ret"]) < 1e-12)
check(f"隨機合成 {n_cases} 筆與正式端逐筆一致", bad_n == 0, f"不一致 {bad_n}")

# 逐筆對照表
print("\n=== 逐筆對照（正式端 evaluate_exit vs 回測端）===")
print("案例|正式進場|正式出場價|正式原因|正式日數|正式毛|正式淨|回測進場|回測出場價|回測原因|回測日數|回測毛|回測淨|-|結果")
for r in ROWS:
    print("|".join(str(x) for x in r))

print("\nFAILED:" if FAIL else "\n全部通過", FAIL if FAIL else "")
raise SystemExit(1 if FAIL else 0)
