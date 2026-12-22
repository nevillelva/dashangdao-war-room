# -*- coding: utf-8 -*-
"""R48 回測測試（合成資料僅用於單元測試，不是行情、不進任何績效輸出）。"""
import numpy as np
import pandas as pd
import unittest
import pytest

import granville as G
import r48_backtest as R

IDX = pd.bdate_range("2020-01-01", periods=200)


def frame(n=200, price=100.0):
    d = pd.DataFrame(index=IDX[:n])
    for k in ("open", "high", "low", "close"):
        d[k] = price
    d["high"] = price + 1
    d["low"] = price - 1
    d["volume"] = 1000.0
    d["adj_status"] = "ok"
    for k in ("open", "high", "low", "close"):
        d["adj_" + k] = d[k]
    return d


def taiex(n=200):
    return pd.DataFrame({"open": 1000.0, "close": np.linspace(1000, 1199, 200)[:n]}, index=IDX[:n])


def run1(d, sigs, **kw):
    s = R.prepare_stock("X", d, restored=True)
    return R.trades_for(s, sigs, taiex(), {}, **kw)


def test_params_locked_to_r46():
    assert G.GRANVILLE_CFG["b4_dev_pct"] == -15.0 and G.GRANVILLE_CFG["ma_n"] == 60
    assert str(R.SPLIT.date()) == "2024-03-31" and R.COST == 0.00585
    assert R.COMBO_WINDOW == 60 and R.PARAMS_VERSION.startswith("R46")


def test_entry_next_open_exit_t_plus_h_and_net():
    d = frame()
    d.loc[IDX[101], ["open", "adj_open"]] = 99.5
    d.loc[IDX[105], ["close", "adj_close"]] = 100.8
    r = run1(d, {"B4": [100]})
    r = r[(r.H == 5)].iloc[0]
    assert r.status == "filled" and r.entry_date == str(IDX[101].date()) and r.exit_date == str(IDX[105].date())
    assert r.ret == pytest.approx(100.8 / 99.5 - 1)
    assert r.net == pytest.approx(r.ret - 0.00585)
    tx = taiex()
    assert r.excess == pytest.approx(r.ret - 0.00585 - (tx.close.iloc[105] / tx.open.iloc[101] - 1))


def test_sell_signal_is_price_change_without_cost():
    r = run1(frame(), {"S3": [100]}).iloc[0]
    assert r.status == "filled" and pd.isna(r.net) and r.ret == pytest.approx(0)
    tx = taiex()
    assert r.excess == pytest.approx(0 - (tx.close.iloc[105] / tx.open.iloc[101] - 1))


@pytest.mark.parametrize("case,reason", [("oneprice", "unfill_one_price"), ("vol0", "unfill_suspended"),
                                         ("missing_entry", "unfill_suspended"), ("missing_mid", "data_missing_day"),
                                         ("unavail", "data_adj_unavailable"), ("jump", "data_anomaly")])
def test_skips(case, reason):
    d = frame()
    if case == "oneprice":
        d.loc[IDX[101], ["open", "high", "low", "close"]] = 100.0
    if case == "vol0":
        d.loc[IDX[101], "volume"] = 0
    if case == "missing_entry":
        d = d.drop(IDX[101])
    if case == "missing_mid":
        d = d.drop(IDX[103])
    if case == "unavail":
        d.loc[IDX[60], "adj_status"] = "unavailable"   # 落在指標回看窗
    if case == "jump":
        d.loc[IDX[103], ["close", "adj_close", "high", "adj_high"]] = 130.0
    r = run1(d, {"B4": [100]})
    assert r[r.H == 5].iloc[0].status == reason


def test_dedupe_and_no_future():
    r = run1(frame(), {"B4": [100, 102, 110, 197]})
    r5 = r[r.H == 5].set_index("t")
    assert r5.loc[100].status == "filled" and r5.loc[102].status == "dedupe"
    assert r5.loc[110].status == "filled" and r5.loc[197].status == "no_future"


def test_price_only_excess_uses_split_multiplier_and_drops_dividend():
    d = frame()
    # 原始價在 103 分割 1:4；還原價不變；超額需用僅分割調整的原始價
    d.loc[IDX[103]:, ["open", "close"]] = 25.0
    d.loc[IDX[103]:, "high"] = 25.25
    d.loc[IDX[103]:, "low"] = 24.75
    s = R.prepare_stock("X", d, restored=True)
    r = R.trades_for(s, {"B4": [100]}, taiex(), {"X": [(IDX[103], 4.0)]}).iloc[0]
    assert r.status == "filled" and r.price_ret == pytest.approx(0)


def test_combo_window():
    sig = {"B4": [50], "S3": [50, 60, 200], "B1": [110, 111, 300]}
    assert R.combo_dates(sig["B4"], sig["S3"]) == [60]          # 同日不算，>60 根不算
    assert R.combo_dates(sig["B4"], sig["B1"]) == [110]         # 111-50=61 超窗


def test_shares_multiplier_parsing():
    a = pd.DataFrame([{"symbol": "0050", "ex_date": "2025-06-18", "type": "split", "cash": None, "ratio": 4},
                      {"symbol": "9999", "ex_date": "2025-01-02", "type": "cash_div", "cash": 1, "ratio": None}])
    m = R.share_events(a)
    assert m["0050"] == [(pd.Timestamp("2025-06-18"), 4.0)] and "9999" not in m


def test_summary_no_fake_zero_and_ci_seeded():
    row = R.stat_row(pd.DataFrame(columns=R.TRADE_COLS), "B4")
    assert row["n"] == 0 and row["mean_net"] is None and row["win_rate"] is None
    v = np.array([0.01, 0.02, -0.03, 0.04]); g = np.array(["a", "a", "b", "c"])
    assert R.cluster_ci(v, g) == R.cluster_ci(v, g)
    assert R.cluster_ci(v, np.array(["a"] * 4)) == (None, None)


class TestUnadjustedJumpInLookback(unittest.TestCase):
    """未還原股票：均線回看期內有無法解釋的大跳動時，訊號須排除。"""

    def _run(self, restored):
        import numpy as np
        import pandas as pd
        import r48_backtest as R
        idx = pd.bdate_range("2020-01-01", periods=160)
        d = pd.DataFrame({k: 100.0 for k in ("open", "high", "low", "close")}, index=idx)
        d["high"], d["low"], d["volume"] = 101.0, 99.0, 1000.0
        for k in ("open", "high", "low", "close"):
            d["raw_" + k] = d[k]
        d["bad_adj"] = False
        anom = np.zeros(len(d), dtype=bool)
        anom[70] = True  # 訊號前 30 根的跳動
        s = {"symbol": "9999", "d": d, "restored": restored, "anom": anom}
        taiex = d[["open", "high", "low", "close"]].copy()
        return R.trades_for(s, {"B1": [100]}, taiex, {})

    def test_unadjusted_excluded(self):
        self.assertEqual(set(self._run(False).status), {"data_anomaly"})

    def test_restored_unchanged(self):
        self.assertEqual(set(self._run(True).status), {"filled"})
