"""R74-A：法人資料不足時不得以 0 或舊值代替，受影響訊號要阻擋。全部合成資料、離線。"""
import math
import sys
import types
from datetime import datetime

import numpy as np
import pandas as pd

import system_scheduler as ss
import warroom_core as wc

FAILS = []


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {extra}"))
    if not ok:
        FAILS.append(name)


DAYS = ["2030-01-10", "2030-01-09", "2030-01-08", "2030-01-07", "2030-01-04",
        "2030-01-03", "2030-01-02", "2029-12-31", "2029-12-28", "2029-12-27"]


def frame(rows):
    return pd.DataFrame([{"trade_date": d, **v} for d, v in rows]).set_index("trade_date")


full = frame([(d, {"f_buy": 10.0, "t_buy": 5.0, "d_buy": 0.0}) for d in DAYS])
r = ss._derive_institutional_features(full, expected_days=DAYS, published_days=set(DAYS))
check("資料齊全：照常計算", r["inst_missing"] is False and r["f_single"] == 10 and r["f_5d"] == 50 and r["foreign_buy_streak3"] is True, r)

stale = full.drop(DAYS[0])
r = ss._derive_institutional_features(stale, expected_days=DAYS, published_days=set(DAYS))
check("最新日缺：不拿舊值當今天", r["inst_missing"] is True and r["f_single"] is None and r["f_5d"] is None, r)
check("最新日缺：回報實際最新日期", r["inst_date"] == DAYS[1], r)

# 融資列日期較新、法人欄是 NaN（正式庫 12/21~24 的實際形狀）
mix = full.drop(DAYS[0]).copy()
mix.loc[DAYS[0], "margin_diff"] = -3.0
r = ss._derive_institutional_features(mix, expected_days=DAYS, published_days=set(DAYS))
check("只有融資列：視為法人缺漏、不產生 NaN", r["inst_missing"] is True and r["f_single"] is None and r["t_single"] is None, r)
r = ss._derive_institutional_features(mix)
check("未給交易日曆時也不得回傳 NaN", not (isinstance(r["f_single"], float) and math.isnan(r["f_single"])), r)

only_margin = frame([(d, {"margin_diff": 1.0}) for d in DAYS])
r = ss._derive_institutional_features(only_margin, expected_days=DAYS, published_days=set(DAYS))
check("完全沒有法人欄：None 而非 0", r["inst_missing"] is True and r["f_single"] is None, r)
r = ss._derive_institutional_features(None, expected_days=DAYS)
check("查無資料：標記缺漏", r["inst_missing"] is True and r["f_single"] is None, r)

gap = full.drop([DAYS[2], DAYS[3]])
r = ss._derive_institutional_features(gap, expected_days=DAYS, published_days=set(DAYS) - {DAYS[2], DAYS[3]})
check("市場整日缺（近5日有洞）：阻擋", r["inst_missing"] is True and r["f_5d"] is None, r)
r = ss._derive_institutional_features(full.drop(DAYS[3]), expected_days=DAYS, published_days=set(DAYS))
check("市場有公布、僅此檔某日無交易：不阻擋", r["inst_missing"] is False, r)


# 預期交易日：17:00 前用前一交易日
def td(d):
    return d.weekday() < 5


tz = ss.TAIPEI_TZ
a = ss._expected_inst_days(datetime(2030, 1, 10, 22, 0, tzinfo=tz), n=3, trading=td)
b = ss._expected_inst_days(datetime(2030, 1, 10, 9, 0, tzinfo=tz), n=3, trading=td)
c = ss._expected_inst_days(datetime(2030, 1, 12, 22, 0, tzinfo=tz), n=1, trading=td)
check("盤後用當天", a == ["2030-01-10", "2030-01-09", "2030-01-08"], a)
check("盤前用前一交易日", b[0] == "2030-01-09", b)
check("週末用週五", c == ["2030-01-11"], c)

# 查3/4/5：缺法人資料時不得通過
card = {"inst_missing": True, "value_score": 90, "landmine": False, "rev_cycle_up": True,
        "t_buy": 5, "f_buy": 5, "has_margin": True, "margin_diff": -1}
for cmd in ("查3.價值投資與循環", "查4.投信買超", "查5.外資買超"):
    check(f"{cmd} 缺資料不通過", wc.evaluate_single_condition(cmd, card) is False)
    check(f"{cmd} 資料齊全照舊通過", wc.evaluate_single_condition(cmd, {**card, "inst_missing": False}) is True)

# 選股分流：缺法人資料的訊號不進做多/做空/舊評分候選，因子快照記 None
sigs = [{"symbol": "1111", "score": 8, "inst_missing": True}, {"symbol": "2222", "score": -8, "inst_missing": True},
        {"symbol": "3333", "score": 8, "inst_missing": False}, {"symbol": "4444", "score": -8}]
ok, blocked = ss._split_inst_blocked(sigs)
check("分流", [s["symbol"] for s in ok] == ["3333", "4444"] and [s["symbol"] for s in blocked] == ["1111", "2222"], (ok, blocked))
row = ss._factor_row("2030-01-10", {"symbol": "1111", "score": 8, "inst_missing": True,
                                    "factor_detail": {"ma_position": 1}})
check("缺漏時籌碼因子與總分為 None", row["f_foreign_buy"] is None and row["f_institutional_resonance"] is None
      and row["f_institutional_persistence"] is None and row["f_landmine"] is None and row["total_score_default_weight"] is None
      and row["f_ma_position"] == 1, row)
row = ss._factor_row("2030-01-10", {"symbol": "3333", "score": 8, "factor_detail": {"foreign_buy": 1}})
check("正常時維持原值", row["f_foreign_buy"] == 1 and row["total_score_default_weight"] == 8 and row["f_institutional_resonance"] == 0, row)

print("FAILS", len(FAILS))
sys.exit(1 if FAILS else 0)
