# -*- coding: utf-8 -*-
"""R49 代理C 配對研究測試（合成資料僅供單元測試，不是行情、不進任何績效輸出）。"""
import numpy as np
import pandas as pd
import pytest

import r49_engine as E
import r49_paired as P
from test_r49_engine import IDX, bar, frame, market, stock


def arms(d, i=100, s3=(), b1=(), mode="conservative"):
    s = stock(d)
    s.universe = "unadjusted"
    m = market(s)
    return {r["arm"]: r for r in P.event_arms(m, s, i, list(s3), list(b1), mode)}


def test_s3_exit_next_open_first_after_entry():
    d = frame()
    bar(d, 102, 105, 106, 104, 104)
    a = arms(d, s3=[99, 100, 101, 110])          # 訊號日(含)前的 S3 不算；入場日 101 收盤的算
    x = a["s3"]
    assert (x["entry_cal_idx"], x["exit_cal_idx"], x["price_point"], x["exit_raw"]) == (101, 102, "open", 105)
    assert x["triggered"] and x["holding_days"] == 1
    assert x["net"] == pytest.approx(0.05 - E.COST)


def test_no_s3_exits_close_at_max_hold():
    for s3 in ([], [160], [170]):
        a = arms(frame(), s3=s3)
        x = a["s3"]
        assert (x["exit_cal_idx"], x["price_point"], x["triggered"], x["holding_days"]) == (160, "close", False, 60)
    a = arms(frame(), s3=[159])
    assert (a["s3"]["exit_cal_idx"], a["s3"]["price_point"], a["s3"]["holding_days"]) == (160, "open", 59)
    assert [a[f"direct_H{h}"]["holding_days"] for h in (5, 10, 20, 60)] == [5, 10, 20, 60]


def test_wait_same_window_and_same_hold():
    d = frame()
    bar(d, 111, 90, 101, 90, 100)
    a = arms(d, b1=[110])
    w = a["wait_sw"]
    assert (w["entry_cal_idx"], w["exit_cal_idx"], w["holding_days"]) == (111, 160, 50)
    assert w["net"] == pytest.approx(100 / 90 - 1 - E.COST) and w["triggered"]
    assert (a["wait_H10"]["entry_cal_idx"], a["wait_H10"]["exit_cal_idx"]) == (111, 120)


def test_no_b1_is_cash_zero_without_cost():
    a = arms(frame())
    for k in ("wait_sw", "wait_H5", "wait_H60"):
        assert (a[k]["status"], a[k]["net"], a[k]["holding_days"], a[k]["triggered"]) == ("cash", 0.0, 0, False)


def test_b1_window_boundaries():
    a = arms(frame(), b1=[100])                     # b−p=0 不算
    assert a["wait_sw"]["status"] == "cash" and a["wait_H5"]["status"] == "cash"
    a = arms(frame(), b1=[159])                     # b−p=59：same_window 會變當日進出 → 現金
    assert a["wait_sw"]["status"] == "cash" and a["wait_H5"]["status"] == "filled"
    a = arms(frame(), b1=[158])
    assert a["wait_sw"]["status"] == "filled"
    a = arms(frame(), b1=[160])
    assert a["wait_H5"]["exit_cal_idx"] == 165
    a = arms(frame(), b1=[161])
    assert a["wait_H5"]["status"] == "cash"


def test_first_b1_unfillable_not_retried():
    d = frame()
    bar(d, 111, 110, 110, 110, 110)                 # 一價鎖漲停
    a = arms(d, b1=[110, 120])
    assert a["wait_sw"]["status"] == "cash" and a["wait_sw"]["wait_reason"] == "unfill_limit_up"


def test_censored_at_data_end():
    a = arms(frame(), i=170)
    assert a["s3"]["status"] == "censored" and a["direct_H5"]["status"] == "filled"
    assert a["direct_H60"]["status"] == "no_future" and a["wait_sw"]["status"] == "censored"
    a = arms(frame(), i=170, s3=[175])
    assert a["s3"]["status"] == "filled" and a["s3"]["exit_cal_idx"] == 176


def test_select_events_dedupe_and_unfillable():
    s = stock(frame())
    ev, rej = P.select_events(market(s), s, [100, 130, 160, 161], dedupe=True)
    assert ev == [100, 161] and rej["dedupe"] == 2
    ev, rej = P.select_events(market(s), s, [100, 130], dedupe=False)
    assert ev == [100, 130]
    d = frame()
    bar(d, 101, 110, 110, 110, 110)
    s = stock(d)
    ev, rej = P.select_events(market(s), s, [100, 130], dedupe=True)
    assert ev == [130] and rej["unfill_limit_up"] == 1


def test_pair_sample_purge():
    assert P.pair_sample("2024-03-01", ["2024-03-08", "2024-03-29"]) == "train"
    assert P.pair_sample("2024-03-01", ["2024-03-08", "2024-05-29"]) == "purged"
    assert P.pair_sample("2024-04-01", ["2024-05-29"]) == "oos"


def _write(path, d, adj=None):
    out = d.copy()
    if adj is not None:
        for k in ("open", "high", "low", "close"):
            out["adj_" + k] = out[k] * adj
        out["adj_status"] = "ok"
    out.index.name = "date"
    path.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(path)


def test_load_groups_full_vs_unadjusted(tmp_path):
    data, r49 = tmp_path / "data", tmp_path / "r49"
    tx = pd.DataFrame({"open": 1000.0, "close": 1000.0}, index=IDX)
    _write(data / "raw" / "TAIEX.csv", tx)
    for sym in ("1111", "2222", "3333"):
        _write(data / "raw" / f"{sym}.csv", frame())
    for sym in ("1111", "2222"):
        _write(r49 / "adjusted" / f"{sym}.csv", frame(), adj=0.5)
    (r49 / "actions").mkdir(parents=True)
    (r49 / "actions" / "coverage.csv").write_text("symbol,coverage\n1111,full\n2222,partial\n3333,full\n")
    m, info = P.load_groups(str(data), str(r49))
    assert {k: s.universe for k, s in m.stocks.items()} == {"1111": "trusted", "2222": "unadjusted", "3333": "unadjusted"}
    assert m.stocks["1111"].d.close.iloc[0] == 50 and m.stocks["2222"].d.close.iloc[0] == 100
    assert info["full_but_no_adjusted"] == ["3333"]
    (r49 / "actions" / "coverage.csv").unlink()
    m, info = P.load_groups(str(data), str(r49))
    assert {s.universe for s in m.stocks.values()} == {"unadjusted"} and info["data_incomplete"]


def test_run_end_to_end_cash_excess_and_outputs(tmp_path):
    data, r49 = tmp_path / "data", tmp_path / "r49"
    tx = pd.DataFrame({"open": 1000.0, "close": 1010.0}, index=IDX)
    _write(data / "raw" / "TAIEX.csv", tx)
    for n in range(1001, 1024):
        _write(data / "raw" / f"{n}.csv", frame())
    m, info = P.load_groups(str(data), str(r49))
    ev = P.build_events(m, signal_lists={k: {"B4": [100], "S3": [], "B1": []} for k in m.stocks})
    assert len(ev) and set(ev.dedupe) == {"dedupe60", "all"}
    c = ev[(ev.arm == "wait_sw") & (ev["mode"] == "conservative")].iloc[0]
    assert c.net == 0 and c.excess_pool == pytest.approx(E.COST) and c.excess_taiex == pytest.approx(-0.01)
    stats, diffs = P.arm_stats(ev), P.paired_diffs(ev)
    x = diffs[(diffs.comparison == "wait_sw_minus_direct") & (diffs["mode"] == "conservative")
              & (diffs["sample"] == "all") & (diffs.dedupe == "dedupe60")].iloc[0]
    assert x.n == 23 and x.diff_mean == pytest.approx(E.COST) and x.insufficient
    assert {"s3_minus_H5", "s3_minus_H60", "wait_H10_minus_direct"} <= set(diffs.comparison)
    assert (stats[stats.arm == "wait_sw"].n_cash > 0).any()
    P.run(str(data), str(r49), str(tmp_path / "out"))
    assert (tmp_path / "out" / "paired_meta.json").exists()


def test_load_groups_accepts_level_column(tmp_path):
    """代理A 實際產出的 coverage.csv 用 level 欄表示覆蓋等級。"""
    data, r49 = tmp_path / "data", tmp_path / "r49"
    _write(data / "raw" / "TAIEX.csv", pd.DataFrame({"open": 1000.0, "close": 1000.0}, index=IDX))
    _write(data / "raw" / "1111.csv", frame())
    _write(r49 / "adjusted" / "1111.csv", frame(), adj=0.5)
    (r49 / "actions").mkdir(parents=True)
    (r49 / "actions" / "coverage.csv").write_text("symbol,market,level\n1111,TWSE,full\n")
    m, info = P.load_groups(str(data), str(r49))
    assert m.stocks["1111"].universe == "trusted" and not info["coverage_problem"]
