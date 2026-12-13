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

# ===== B-1.1：出場後／出場前的異常價格（GPT 第九輪 High）=====
from concurrent.futures import ThreadPoolExecutor
BARS = {"反例停損": (100, 101, 89.5, 96), "停利": (100, 113, 99, 110), "雙觸及": (100, 113, 89, 96)}
BADV = [np.nan, np.inf, -np.inf, 0, -1]


def frame21(bar):
    return mkdf([(99, 100, 98, 99), bar] + [(96, 97, 95, 96)] * 20)   # 訊號日 + 進場日(出場) + 20 根後續


def formal_ref(df):
    ent = df.iloc[1:]
    r = bs.evaluate_exit(ent, float(ent["Open"].iloc[0]), TP, SL, HOLD)
    return None if r is None else (r["net_ret"], r["days_held"], r["reason"])


def eval_n(df):
    A_ = bo.Arrays({"X": df})
    P_ = pd.DataFrame({"date": [df.index[0]], "sym": ["X"]})
    return bo.eval_trades(A_, P_, [0], bo.EXIT_RULES[KEY], df.index[1])["n"]


miss = 0; ok21 = 0; tot = 0
for nm, bar in BARS.items():
    base = frame21(bar)
    ref = formal_ref(base)
    for day in (2, 20, 21):
        for v in BADV:
            f = base.copy(); f.iloc[day, 3] = v
            r = back(f); tot += 1
            same = (r is not None and ref is not None and r[2] == ref[2] and r[1] == ref[1] and abs(r[0] - ref[0]) < 1e-12 and eval_n(f) == 1)
            if day == 21: ok21 += same
            elif not same: miss += 1
check("出場後異常（第2/20日×NaN/±Inf/0/負，3 種出場）全部保留已平倉樣本", miss == 0, f"漏計 {miss}")
check("第21日異常（窗外）維持正常", ok21 == len(BARS) * len(BADV), ok21)
check("驗證案例總數 3×3×5=45", tot == 45, tot)
# 任一欄位異常、出場後：保留
for col in range(4):
    f = frame21(BARS["反例停損"]); f.iloc[3, col] = np.nan
    check(f"出場後第{col+1}欄異常→已平倉保留", back(f) is not None and back(f)[2] == "stop_loss")
# 異常在出場日或之前：不得判有效、不得拼接後續行情
bad_entry = frame21(BARS["反例停損"]); bad_entry.iloc[1, 0] = np.nan          # 進場日開盤異常
check("進場日異常→None", back(bad_entry) is None)
for col in range(4):
    f = frame21(BARS["反例停損"]); f.iloc[1, col] = np.nan                       # 出場當日任一欄異常
    check(f"出場當日第{col+1}欄異常→None（不誤判有效）", back(f) is None, back(f))
# 出場前異常：先平盤兩天、第3日才停損；第2日壞列 → None，且不可跳過壞列拼接第3日停損
mid = mkdf([(99, 100, 98, 99), (100, 101, 99, 100), (100, 101, 99, 100), (100, 101, 89, 95)] + [(96, 97, 95, 96)] * 20)
check("基準：第3日停損 days=3", back(mid)[1] == 3 and back(mid)[2] == "stop_loss")
f = mid.copy(); f.iloc[2, 3] = np.nan
check("出場前壞列→None（不跳過拼接後續停損）", back(f) is None, back(f))
# 無異常到期、第20日壞列 → None；第21日壞列 → 仍到期
exp = mkdf([S] + [(100, 101, 99, 100)] * 19 + [(100, 101, 99, 103)] + FLAT100)
f = exp.copy(); f.iloc[20, 3] = np.nan
check("第20日(到期日)壞列→None", back(f) is None, back(f))
f = exp.copy(); f.iloc[21, 3] = np.nan
check("第21日壞列→到期仍保留", back(f) is not None and back(f)[2] == "time_stop" and back(f)[1] == 20)
# 型別安全：None / 字串 / 非數值
fo = dfc.copy().astype(object); fo.iloc[3, 3] = None
try:
    r = back(fo.astype(float)); check("None（轉 float 為 NaN）出場後→保留", r is not None and r[2] == "stop_loss", r)
except Exception as e:
    check("None 型別安全", False, repr(e))
Ax = bo.Arrays({"X": dfc})
Ax.d["X"]["c"] = np.array(Ax.d["X"]["c"], dtype=object); Ax.d["X"]["c"][3] = "abc"
try:
    r = bo.exit_trade(Ax, "X", dfc.index[0], bo.EXIT_RULES[KEY])
    check("非數值字串（出場後）不拋例外、保留已平倉", r is not None and r[2] == "stop_loss", r)
except Exception as e:
    check("非數值字串不拋例外", False, repr(e))
Ax.d["X"]["o"] = np.array(Ax.d["X"]["o"], dtype=object); Ax.d["X"]["o"][1] = "abc"
try:
    check("非數值字串（進場日）→None", bo.exit_trade(Ax, "X", dfc.index[0], bo.EXIT_RULES[KEY]) is None)
except Exception as e:
    check("非數值字串（進場日）不拋例外", False, repr(e))
# 不修改輸入、重複與平行一致
Ar = bo.Arrays({"X": mid}); snap = {k: (v.copy() if hasattr(v, "copy") else v) for k, v in Ar.d["X"].items() if k in ("o", "h", "l", "c")}
res = [bo.exit_trade(Ar, "X", mid.index[0], bo.EXIT_RULES[KEY]) for _ in range(20)]
check("重複執行 20 次結果一致", len(set(res)) == 1, set(res))
check("不修改輸入陣列", all(np.array_equal(Ar.d["X"][k], snap[k], equal_nan=True) for k in snap))
with ThreadPoolExecutor(8) as ex:
    pr = list(ex.map(lambda _: bo.exit_trade(Ar, "X", mid.index[0], bo.EXIT_RULES[KEY]), range(200)))
check("平行 8 執行緒×200 次結果一致", len(set(pr)) == 1 and pr[0] == res[0], set(pr))

# ===== B-1.2：原始 DataFrame 非數值價格（GPT 第十輪）＝從原始輸入注入，不在 Arrays 之後改 =====
import copy as _copy

RAW_BADS = ["abc", "", None, np.nan, np.inf, 0, -1, "1,000"]   # 字串／空字串／None／NaN／Inf／零／負值／不可轉字串
RAW_CONV = ["96", " 96.0 "]                                        # 可合法轉換的數值字串：須維持原值
COLS = ["Open", "High", "Low", "Close"]


def raw_frame(bar, n_after=20, rows_pre=None):
    rows = [(99, 100, 98, 99), bar] + [(96, 97, 95, 96)] * n_after
    df = pd.DataFrame(rows, columns=COLS, index=pd.bdate_range("2025-01-01", periods=len(rows)))
    return df.astype(object)                                       # 原始輸入以 object 形式進入


def inject(df, row, col, val):
    f = df.copy(); f.iloc[row, COLS.index(col)] = val
    return f


def raw_exit(df):
    """回傳出場結果；若入口拋例外，回傳 ('EXC', 例外名)，讓每項檢查各自記錄而不中止腳本。"""
    try:
        A_ = bo.Arrays({"X": df})
        return bo.exit_trade(A_, "X", df.index[0], bo.EXIT_RULES[KEY])
    except Exception as e:  # noqa: BLE001
        return ("EXC", type(e).__name__)


# 1) Arrays 入口：每欄×每種壞值×三個位置 都不得拋例外
exc = []
ok_entry = 0
for col in COLS:
    for bad in RAW_BADS:
        for row in (1, 2, 21):
            f = inject(raw_frame((100, 101, 89.5, 96)), row, col, bad)
            r_ = raw_exit(f)
            if isinstance(r_, tuple) and r_ and r_[0] == "EXC":
                exc.append((col, bad, row, r_[1]))
            else:
                ok_entry += 1
check("Arrays 原始入口：4欄×8種壞值×3位置 不拋例外", not exc, exc[:3])

# 2) 原始 DataFrame 不被修改（dtype 與內容保留）
src = inject(raw_frame((100, 101, 89.5, 96)), 2, "High", "abc")
snap = src.copy(deep=True)
_ok2 = not (isinstance(raw_exit(src), tuple) and raw_exit(src)[0] == "EXC")
check("原始 DataFrame 不被修改（且入口不中斷）", _ok2 and src.equals(snap) and src.iloc[2, 1] == "abc")

# 3) 可合法轉換的數值字串：與對應純數字結果逐項一致（不得因字串而改變）
for conv, num in [("96", 96.0), (" 96.0 ", 96.0)]:
    base_df = raw_frame((100, 101, 89.5, 96))
    f_conv = inject(base_df, 2, "Close", conv)
    f_num = inject(base_df, 2, "Close", num)
    _rc, _rn = raw_exit(f_conv), raw_exit(f_num)
    check(f"可轉換數值字串 {conv!r} 與數字 {num} 結果一致", _rc == _rn and _rc is not None and _rc[0] != "EXC", (_rc, _rn))

# 4) 出場後異常不影響已平倉（原始入口，四欄）
for col in COLS:
    for bad in RAW_BADS:
        r = raw_exit(inject(raw_frame((100, 101, 89.5, 96)), 2, col, bad))
        if r is None or r[0] == "EXC" or r[2] != "stop_loss" or r[1] != 1 or abs(r[0] - (-0.10585)) > 1e-9:
            FAIL.append(f"出場後異常保留 {col} {bad!r}"); print("FAIL 出場後異常保留", col, repr(bad), r)
check("出場後異常（4欄×8種）仍保留首日停損 −10.585%", not any(x.startswith("出場後異常保留") for x in FAIL))

# 5) 出場當日或之前異常 → None（不誤判有效、不拼接）
for col in COLS:
    for bad in RAW_BADS:
        r = raw_exit(inject(raw_frame((100, 101, 89.5, 96)), 1, col, bad))
        if r is not None:
            FAIL.append(f"出場日異常 {col} {bad!r}"); print("FAIL 出場日異常", col, repr(bad), r)
check("進場日（出場當日）異常 → None（4欄×8種）", not any(x.startswith("出場日異常") for x in FAIL))

# 6) build_panel 與 run_backtest 完整流程：不中斷、其他股票不受污染、原始輸入不被改
pr, ch, rv = bo.synthetic(n=6, seed=5)
clean = {k: v.copy() for k, v in pr.items()}
dirty = {k: v.copy() for k, v in pr.items()}
bad_sym = next(iter(dirty))
for col in COLS:
    x = dirty[bad_sym].copy().astype(object)
    x.iloc[len(x) // 2, COLS.index(col)] = "abc"
    dirty[bad_sym] = x
dirty_snap = {k: v.copy(deep=True) for k, v in dirty.items()}
start = next(iter(clean.values())).index[-1] - pd.DateOffset(years=3)
try:
    Pd, Fd = bo.build_panel(dirty, ch, rv, start); built = True
except Exception as e:  # noqa: BLE001
    built = False; Pd = None; print("build_panel 例外", type(e).__name__, e)
check("build_panel 原始非數值輸入不中斷", built)
if built:
    Pc, Fc = bo.build_panel(clean, ch, rv, start)
    good = [k for k in clean if k != bad_sym]
    a = Pd[Pd["sym"].isin(good)].sort_values(["sym", "date"]).reset_index(drop=True)
    b_ = Pc[Pc["sym"].isin(good)].sort_values(["sym", "date"]).reset_index(drop=True)
    check("有效股票面板不受其他股票非數值污染", a.shape == b_.shape and np.allclose(a[["close", "open", "high", "low"]].values, b_[["close", "open", "high", "low"]].values, equal_nan=True))
check("build_panel 後原始 DataFrame 未被修改", all(dirty[k].equals(dirty_snap[k]) for k in dirty))
try:
    rep = bo.run_backtest(dirty, ch, rv, eval_years=2, reps=20)
    check("run_backtest 原始非數值輸入完整跑完", isinstance(rep, dict) and "buckets_old" in rep)
except Exception as e:  # noqa: BLE001
    check("run_backtest 原始非數值輸入完整跑完", False, f"{type(e).__name__}: {e}")

# 7) Arrays 同源：非數值出現在原始入口也不拋例外（與 1) 重複保證）
try:
    bo.Arrays(dirty); check("Arrays(dirty 原始 dict) 不中斷", True)
except Exception as e:  # noqa: BLE001
    check("Arrays(dirty 原始 dict) 不中斷", False, repr(e))

# 8) 平行與重複執行一致（原始入口）
mid = inject(raw_frame((100, 101, 89.5, 96)), 2, "Close", "abc")
res8 = [raw_exit(mid) for _ in range(20)]
check("原始非數值入口重複 20 次一致", len(set(res8)) == 1, set(res8))
with ThreadPoolExecutor(8) as ex:
    pr8 = list(ex.map(lambda _: raw_exit(mid), range(160)))
check("原始非數值入口平行 8 執行緒一致", len(set(pr8)) == 1 and pr8[0] == res8[0])

# 逐筆對照表
print("\n=== 逐筆對照（正式端 evaluate_exit vs 回測端）===")
print("案例|正式進場|正式出場價|正式原因|正式日數|正式毛|正式淨|回測進場|回測出場價|回測原因|回測日數|回測毛|回測淨|-|結果")
for r in ROWS:
    print("|".join(str(x) for x in r))

print("\nFAILED:" if FAIL else "\n全部通過", FAIL if FAIL else "")
raise SystemExit(1 if FAIL else 0)
