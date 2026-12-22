# -*- coding: utf-8 -*-
"""R49 成交引擎測試（合成資料僅供單元測試，不是行情、不進任何績效輸出）。"""
import numpy as np
import pandas as pd
import pytest

import r49_engine as E

IDX = pd.bdate_range("2020-01-01", periods=200)


def frame(price=100.0, n=200):
    d = pd.DataFrame(index=IDX[:n])
    d["open"] = price
    d["high"] = price + 1
    d["low"] = price - 1
    d["close"] = price
    d["volume"] = 1000.0
    return d


def bar(d, i, o, h, l, c, v=1000.0):
    d.loc[IDX[i], ["open", "high", "low", "close", "volume"]] = [o, h, l, c, v]


def stock(d, symbol="1234", restored=False, **kw):
    return E.build_stock(symbol, d, restored, IDX, **kw)


def market(*stocks, shares=None):
    tx = pd.DataFrame({"open": 1000.0, "close": np.linspace(1000, 1199, 200)}, index=IDX)
    return E.Market({s.symbol: s for s in stocks}, tx, shares or {}, {}, {})


def test_locked_constants():
    assert str(E.SPLIT.date()) == "2024-03-31" and E.COST == 0.00585 and E.PRIMARY_MODE == "conservative"


@pytest.mark.parametrize("ref,sym,up,dn", [
    (100.0, "1234", 110.0, 90.0), (9.53, "1234", 10.45, 8.58), (48.0, "1234", 52.8, 43.2),
    (503.0, "1234", 553.0, 453.0), (1005.0, "1234", 1105.0, 905.0), (33.33, "1234", 36.65, 30.0),
    (73.95, "0050", 81.30, 66.60)])
def test_limit_prices_tick(ref, sym, up, dn):
    assert E.limit_prices(ref, sym) == (pytest.approx(up), pytest.approx(dn))


def test_entry_one_price_limit_up_unfillable_but_non_limit_one_price_ok():
    d = frame()
    bar(d, 101, 110, 110, 110, 110)
    assert E.try_enter(stock(d), 100)["status"] == "unfill_limit_up"
    d = frame()
    bar(d, 101, 90, 90, 90, 90)          # 一價鎖跌停：買得到
    assert E.try_enter(stock(d), 100)["status"] == "filled"
    d = frame()
    bar(d, 101, 100, 100, 100, 100)      # 一價但未鎖漲停
    assert E.try_enter(stock(d), 100)["status"] == "filled"


def test_entry_suspended_and_no_future():
    d = frame().drop(IDX[101])
    assert E.try_enter(stock(d), 100)["status"] == "unfill_suspended"
    assert E.try_enter(stock(frame()), 199)["status"] == "no_future"


def test_exit_limit_up_one_price_sellable():
    d = frame()
    bar(d, 105, 110, 110, 110, 110)
    x = E.try_exit(stock(d), 105)
    assert x["status"] == "filled" and x["price_raw"] == 110


def test_exit_locked_limit_down_defers_to_next_open():
    d = frame()
    bar(d, 105, 90, 90, 90, 90, v=10)
    bar(d, 106, 81, 81, 81, 81, v=10)
    bar(d, 107, 80, 83, 79, 82)
    for mode in ("conservative", "base"):
        x = E.try_exit(stock(d), 105, mode)
        assert (x["status"], x["cal_idx"], x["price_point"], x["price_raw"], x["deferred_days"]) == ("deferred", 107, "open", 80, 2)


def test_exit_base_mode_uses_volume_evidence():
    d = frame()
    bar(d, 105, 90, 90, 90, 90, v=900)   # 量能足（>=20% 前20日中位數）
    assert E.try_exit(stock(d), 105, "base")["status"] == "filled"
    assert E.try_exit(stock(d), 105, "conservative")["status"] == "deferred"


def test_exit_close_at_limit_down_not_one_price():
    d = frame()
    bar(d, 105, 95, 96, 90, 90)
    assert E.try_exit(stock(d), 105, "base")["status"] == "filled"
    assert E.try_exit(stock(d), 105, "conservative")["cal_idx"] == 106


def test_exit_suspension_defers_and_unexitable_kept():
    d = frame().drop(IDX[105:108])
    x = E.try_exit(stock(d), 105)
    assert x["status"] == "deferred" and x["cal_idx"] == 108 and x["price_point"] == "open"
    d = frame().iloc[:104]
    x = E.try_exit(stock(d), 105)
    assert x["status"] == "unexitable" and x["price_raw"] == 100 and x["date"] == str(IDX[103].date())
    s = stock(d)
    t = E.make_trade(market(s), s, 98, 105)
    assert t["status"] == "unexitable" and t["net"] == pytest.approx(-0.00585) and t["net_worst"] == -1.0


def test_event_exit_at_open():
    d = frame()
    bar(d, 110, 103, 104, 102, 102)
    x = E.try_exit(stock(d), 110, at="open")
    assert x["status"] == "filled" and x["price_point"] == "open" and x["price_raw"] == 103


def test_official_reference_price_overrides_prev_close():
    d = frame()
    bar(d, 105, 45, 45, 45, 45, v=10)     # 前收100、參考價50 → 45 為跌停
    s = stock(d, ref_prices={IDX[105]: 50.0})
    assert s.limit_dn[105] == pytest.approx(45.0) and s.ref_source[105] == "official_or_actions"
    s = stock(d, ref_prices={IDX[105]: 41.0})  # 參考價41 → 45 不是跌停
    assert E.try_exit(s, 105)["status"] == "filled"


def test_posthoc_flags_do_not_exclude_entered_trade():
    d = frame().drop(IDX[103])
    bar(d, 104, 130, 131, 129, 130)
    s = stock(d)
    t = E.make_trade(market(s), s, 100, 104)     # 計畫出場日本身即跳動日（105 會是相對 130 的跌停）
    assert t["status"] == "filled" and t["flag_jump"] and t["flag_missing_day"]


def test_exante_reject_uses_only_past():
    d = frame()
    bar(d, 70, 130, 131, 129, 130)
    assert E.exante_reject(stock(d), 100) == "exante_anomaly"
    assert E.try_enter(stock(d), 100)["status"] == "exante_anomaly"
    d = frame()
    bar(d, 120, 130, 131, 129, 130)
    assert E.exante_reject(stock(d), 100) is None
    assert E.exante_reject(stock(frame().drop(IDX[99])), 100 - 1) == "exante_missing_day"


def test_purged_train_sample():
    assert E.sample_of("2024-03-01", "2024-03-29") == "train"
    assert E.sample_of("2024-03-25", "2024-04-02") == "purged"
    assert E.sample_of("2024-04-01", "2024-04-10") == "oos"


def test_dedupe_extends_with_deferred_exit():
    d = frame().drop(IDX[105:110])
    s = stock(d)
    pos = {ts: i for i, ts in enumerate(s.d.index)}
    t = E.trades_for(market(s), s, {"B4": [100, pos[IDX[111]]]}, horizons=(5,), modes=("conservative",))
    assert list(t.status) == ["deferred", "filled"]
    t = E.trades_for(market(s), s, {"B4": [100, pos[IDX[104]]]}, horizons=(5,), modes=("conservative",))
    assert t.status.iloc[1] == "dedupe"


def test_split_multiplier_price_ret():
    d = frame()
    for k in ("open", "high", "low", "close"):
        d["adj_" + k] = d[k]
    d["adj_status"] = "ok"
    d.loc[IDX[103]:, ["open", "close"]] = 25.0
    d.loc[IDX[103]:, "high"] = 25.25
    d.loc[IDX[103]:, "low"] = 24.75
    s = stock(d, restored=True)
    t = E.make_trade(market(s, shares={"1234": [(IDX[103], 4.0)]}), s, 100, 105)
    assert t["price_ret"] == pytest.approx(0) and t["ret"] == pytest.approx(0)


def test_pool_benchmark_same_window_excludes_self():
    frames = {}
    for i, c in enumerate([100.0, 102.0, 104.0]):
        d = frame()
        bar(d, 105, 100, 105, 99, c)
        frames[str(1000 + i)] = stock(d, symbol=str(1000 + i))
    m = market(*frames.values())
    s = frames["1000"]
    t = pd.DataFrame([dict(E.make_trade(m, s, 100, 105), universe="all_unadjusted", signal="B4", H=5)])
    out = E.add_pool_benchmark(m, t, min_peers=2)
    assert out.pool_n.iloc[0] == 2
    assert out.pool_ret.iloc[0] == pytest.approx(0.03)
    assert out.excess_pool.iloc[0] == pytest.approx(0 - 0.03)     # 兩邊費用相同，抵銷


def test_multiple_testing_adjustment():
    p = [0.01, 0.04, 0.03, np.nan]
    assert E.holm(p)[:3] == pytest.approx([0.03, 0.06, 0.06])
    assert E.bh(p)[:3] == pytest.approx([0.03, 0.04, 0.04])
    assert np.isnan(E.holm(p)[3])


def test_summarize_counts():
    s = stock(frame())
    m = market(s)
    t = E.trades_for(m, s, {"B4": [100, 120, 197]}, horizons=(5,), modes=("conservative",))
    t["universe"] = "all_unadjusted"
    r = E.summarize(E.add_pool_benchmark(m, t))
    a = r[r["sample"] == "all"].iloc[0]
    assert a.n == 2 and a.n_no_future == 1 and a.n_unexitable == 0
    assert a.mean_net == pytest.approx(-0.00585)


def test_ref_tables_read_and_override(tmp_path):
    (tmp_path / "data" / "actions").mkdir(parents=True)
    (tmp_path / "r49" / "actions").mkdir(parents=True)
    (tmp_path / "data" / "actions" / "corporate_actions.csv").write_text("symbol,ex_date,ref_price\n1234,2020-01-02,50\n")
    (tmp_path / "r49" / "actions" / "events.csv").write_text("symbol,ex_date,ref_price,limit_up,limit_down\n1234,2020-01-02,48,52.8,43.2\n")
    refs, limits, used = E._ref_tables(str(tmp_path / "data"), str(tmp_path / "r49"))
    day = pd.Timestamp("2020-01-02")
    assert refs["1234"][day] == 48 and limits["1234"][day] == (52.8, 43.2) and len(used) == 2


def test_trusted_symbols_and_share_merge(tmp_path):
    a, b = tmp_path / "data" / "actions", tmp_path / "r49" / "actions"
    a.mkdir(parents=True), b.mkdir(parents=True)
    assert E.trusted_symbols(str(tmp_path / "r49")) is None
    (b / "coverage.csv").write_text("symbol,coverage\n1234,full\n5678,partial\n")
    assert E.trusted_symbols(str(tmp_path / "r49")) == {"1234"}
    (a / "corporate_actions.csv").write_text("symbol,ex_date,type,cash,ratio\n0050,2025-06-18,split,,4\n")
    (b / "corporate_actions.csv").write_text("symbol,ex_date,type,cash,ratio\n1234,2024-01-02,stock_div,,0.1\n0050,2025-06-18,split,,4\n")
    shares, _ = E.load_shares(str(tmp_path / "data"), str(tmp_path / "r49"))
    assert shares["0050"] == [(pd.Timestamp("2025-06-18"), 4.0)] and shares["1234"][0][1] == pytest.approx(1.1)


def test_share_multiplier_from_adj_volume():
    d = frame()
    for k in ("open", "high", "low", "close"):
        d["adj_" + k] = d[k]
    d["adj_status"] = "ok"
    d["adj_volume"] = d["volume"]
    d.loc[IDX[:103], "adj_volume"] = d["volume"] * 1.25          # 103 配股 0.25
    d.loc[IDX[103]:, ["open", "close"]] = 80.0
    d.loc[IDX[103]:, "high"] = 81.0
    d.loc[IDX[103]:, "low"] = 79.0
    s = stock(d, restored=True)
    assert E.make_trade(market(s), s, 100, 105)["price_ret"] == pytest.approx(0)
