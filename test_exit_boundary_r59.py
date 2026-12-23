# -*- coding: utf-8 -*-
"""【R59】停損／停利價格邊界：五套出場模擬對同一組手算 K 線必須給相同結果（合成資料，只驗成交規則）。"""
import numpy as np
import pandas as pd

import backtest_entry_final as entry_final
import backtest_revenue as revenue
import backtest_rules as br
import backtest_sector as sector
import backtest_winrate_tuning as tuning
import bt_strategy

TP, SL, HOLD = 0.12, 0.10, 3
FLAT = (100, 100, 100, 100)
# 名稱：(進場日起三根 OHLC, 手算毛報酬)。進場價＝第一根開盤 100。
CASES = {
    "停損恰好觸價": ([(100, 101, 90, 95), (101, 113, 100, 112), FLAT], -0.10),
    "停損差一檔": ([(100, 101, 90.1, 95), (101, 113, 100, 112), FLAT], 0.12),
    "停利恰好觸價": ([(100, 112, 99, 110), (100, 100, 80, 80), FLAT], 0.12),
    "停利差一檔": ([(100, 111.9, 99, 110), (100, 101, 89, 90), FLAT], -0.10),
    "同日雙觸先停損": ([(100, 112, 90, 100), FLAT, FLAT], -0.10),
    "跳空跌破停損": ([FLAT, (85, 86, 84, 85), FLAT], -0.15),
    "跳空越過停利": ([FLAT, (115, 116, 114, 115), FLAT], 0.15),
    "到期收盤出場": ([(100, 105, 95, 101), (101, 106, 96, 102), (102, 107, 97, 103)], 0.03),
}


def _frame(bars):
    rows = [FLAT] + bars + [FLAT]
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close"], index=pd.date_range("2024-01-01", periods=len(rows)), dtype=float)


def five_paths(df):
    """回傳五套實作的淨報酬。"""
    t = np.array([0])
    one = bt_strategy.evaluate_exit(df.iloc[1:1 + HOLD], 100.0, TP, SL, HOLD)["net_ret"]
    two = entry_final.sim_cfg(df, t, TP, SL, HOLD)[0][0]
    three = revenue.simulate_exits(df, t, exits=[(TP, SL, HOLD)], max_hold=HOLD)[(TP, SL, HOLD)][0]
    old = sector.EXITS, tuning.TP_GRID, tuning.SL_GRID, tuning.HOLD_GRID, tuning.MAX_HOLD
    try:
        sector.EXITS = [(TP, SL, HOLD)]
        tuning.TP_GRID, tuning.SL_GRID, tuning.HOLD_GRID, tuning.MAX_HOLD = [TP], [SL], [HOLD], HOLD
        x = df.iloc[1:1 + HOLD]
        m = [(x[k].values / 100.0 - 1)[None, :] for k in ("High", "Low", "Open", "Close")]
        four = float(sector.exit_returns(*m, br.COST_ROUND_TRIP)[0, 0])
        five = tuning.simulate_family(df, t)[0][(TP, SL, HOLD)][0]
    finally:
        sector.EXITS, tuning.TP_GRID, tuning.SL_GRID, tuning.HOLD_GRID, tuning.MAX_HOLD = old
    return {"bt_strategy": one, "entry_final": two, "revenue": three, "sector": four, "winrate_tuning": five}


def test_five_paths_match_hand_calculation():
    bad = [(name, k, round(float(v), 5)) for name, (bars, gross) in CASES.items()
           for k, v in five_paths(_frame(bars)).items() if abs(v - (gross - br.COST_ROUND_TRIP)) > 1e-6]
    assert not bad, bad


if __name__ == "__main__":
    test_five_paths_match_hand_calculation()
    print("OK", len(CASES), "cases x 5 paths")
