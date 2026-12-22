# -*- coding: utf-8 -*-
"""R50 代理C 研究收斂測試（合成資料僅供單元測試，不是行情、不進任何績效輸出）。"""
import numpy as np
import pandas as pd
import pytest

import r50_engine as E
import r50_research as Q

IDX = pd.bdate_range("2020-01-01", periods=200)


def frame(price=100.0):
    d = pd.DataFrame(index=IDX)
    d["open"], d["high"], d["low"], d["close"], d["volume"] = price, price + 1, price - 1, price, 1000.0
    return d


def _write(path, d, adj=False):
    out = d.copy()
    if adj:
        for k in ("open", "high", "low", "close"):
            out["adj_" + k] = out[k]
        out["adj_status"] = "ok"
    out.index.name = "date"
    path.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(path)


def test_paired_logic_is_bound_to_r50_engine_without_touching_r49():
    import r49_engine
    import r49_paired
    assert Q.P.E is E and r49_paired.E is r49_engine


def test_main_pool_only_full_coverage_and_excludes_6423(tmp_path):
    data, r49 = tmp_path / "data", tmp_path / "r49"
    _write(data / "raw" / "TAIEX.csv", pd.DataFrame({"open": 1000.0, "close": 1000.0}, index=IDX))
    for s in ("1111", "2222", "6423"):
        _write(data / "raw" / f"{s}.csv", frame())
        _write(r49 / "adjusted" / f"{s}.csv", frame(), adj=True)
    (r49 / "actions").mkdir(parents=True)
    (r49 / "actions" / "coverage.csv").write_text("symbol,level\n1111,full\n2222,unavailable\n6423,full\n")
    m, info = Q.load_main(str(data), str(r49))
    assert sorted(m.stocks) == ["1111"] and m.stocks["1111"].universe == "trusted"
    assert info["n_main"] == 1 and info["excluded_6423"]


def _ev(**kw):
    base = dict(universe="trusted", mode="conservative", dedupe="dedupe60", arm="s3", symbol="1111",
                signal_cal_idx_event=100, signal_date_event="2024-05-01", sample="oos", status="filled",
                triggered=True, net=0.1, excess_pool=0.02, excess_pool_mark=0.02, excess_taiex=0.01, holding_days=10.0, p60_in_data=True,
                hold_in_data=False, exit_date="2024-05-20")
    base.update(kw)
    return base


def test_metrics_trigger_and_fill_denominators():
    ev = pd.DataFrame([_ev(), _ev(symbol="2", status="deferred"), _ev(symbol="3", triggered=False),
                       _ev(symbol="4", status="unexitable", net=-0.5, excess_pool=-0.5, excess_pool_mark=-0.6),
                       _ev(symbol="5", status="censored", triggered=False, net=np.nan)])
    r = Q.arm_metrics(ev).query("sample=='all'").iloc[0]
    assert r.n_observed == 4 and r.s3_trigger_den == 4 and r.s3_trigger_rate == pytest.approx(3 / 4)
    assert r.s3_exit_den == 3 and r.s3_exit_on_time_rate == pytest.approx(1 / 3)
    assert r.excess_pool_mtm_n == 4 and r.excess_pool_exec_n == 4 and r.n_sold == 3
    assert r.excess_pool_mtm_mean == pytest.approx((0.06 - 0.6) / 4)     # 市值標記基準欄
    assert r.excess_pool_exec_mean == pytest.approx((0.06 - 0.5) / 4)    # 可成交基準欄
    assert r.net_mean_sold_only == pytest.approx(0.1)


def test_wait_fill_rate_counts_cash_in_denominator():
    ev = pd.DataFrame([_ev(arm="wait_sw"), _ev(arm="wait_sw", symbol="2", status="cash", triggered=False, net=0.0,
                                                holding_days=0.0)])
    r = Q.arm_metrics(ev).query("sample=='all'").iloc[0]
    assert r.wait_fill_den == 2 and r.wait_fill_rate == 0.5 and r.net_mean == pytest.approx(0.05)


def test_funnel_denominator_is_all_b4_signals():
    f = Q.funnel_row(n_signals=10, filled=6, rejects={"dedupe": 2, "unfill_limit_up": 1, "exante_anomaly": 1})
    assert f["b4_fill_rate_all_signals"] == pytest.approx(0.6)
    assert f["b4_fill_rate_excl_dedupe"] == pytest.approx(6 / 8)


def test_sell_ratios_are_price_change_not_short_profit():
    t = pd.DataFrame({"universe": "trusted", "mode": "conservative", "signal": "S3", "H": 5, "sample": "oos",
                      "status": ["filled"] * 4, "ret": [-0.1, -0.2, 0.1, 0.0]})
    r = Q.sell_ratios(t).query("sample=='all'").iloc[0]
    assert r["下跌比例"] == 0.5 and r["上漲比例"] == 0.25 and r.n == 4
    assert "非放空收益" in r.note and "win_rate" not in r.index


def test_version_compare_matches_same_stock_and_signal_day():
    old = pd.DataFrame([_ev(net=0.10), _ev(symbol="2", net=0.3), _ev(symbol="9")])
    new = pd.DataFrame([_ev(net=0.08, exit_date="2024-05-21"), _ev(symbol="2", net=0.3), _ev(symbol="8")])
    rows, summ = Q.compare_versions(old, new)
    r = summ.query("sample=='all'").iloc[0]
    assert (r.n_common, r.n_r49_only, r.n_r50_only, r.n_changed) == (2, 1, 1, 1)
    assert r.diff_net_mean == pytest.approx(-0.01) and len(rows) == 4


def test_conclusion_label():
    base = dict(universe="trusted", mode="conservative", dedupe="dedupe60", sample="oos", set="primary60", arm="s3",
                insufficient=False, pool_ci_lo=-0.02, taiex_ci_lo=0.01, excess_pool_mean=0.0, pool_p=0.5, taiex_p=0.01)
    assert "未證實" in Q.conclusion(pd.DataFrame([base]))["label"]


def test_ledger_missing_is_unavailable_not_zero():
    out = Q.ledger_columns(pd.DataFrame([_ev()]), None, None)
    assert out.ledger_status.iloc[0] == "unavailable" and np.isnan(out.ledger_net.iloc[0])


def test_end_to_end_synthetic(tmp_path):
    data, r49, out = tmp_path / "data", tmp_path / "r49", tmp_path / "out"
    _write(data / "raw" / "TAIEX.csv", pd.DataFrame({"open": 1000.0, "close": 1000.0}, index=IDX))
    _write(data / "raw" / "1111.csv", frame())
    _write(r49 / "adjusted" / "1111.csv", frame(), adj=True)
    (r49 / "actions").mkdir(parents=True)
    (r49 / "actions" / "coverage.csv").write_text("symbol,level\n1111,full\n")
    meta = Q.run(str(data), str(r49), str(out), baseline=None, signal_lists={"1111": {"B4": [100], "S3": [110], "B1": []}})
    for f in ("paired_events.csv", "paired_arm_stats.csv", "paired_diffs.csv", "events_arm_metrics.csv",
              "events_funnel.csv", "paired_meta.json"):
        assert (out / f).is_file(), f
    assert meta["groups"]["n_main"] == 1 and meta["conclusion"]["label"]


def test_cash_rows_get_both_pool_views():
    base = dict(universe="trusted", mode="conservative", dedupe="dedupe60", symbol="1111", signal_cal_idx_event=100,
                price_ret=0.0, taiex_ret=0.0, excess_taiex=0.0, excess_pool=np.nan, excess_pool_mark=np.nan)
    ev = pd.DataFrame([dict(base, arm=f"direct_H{h}", status="filled", net=0.1, pool_ret=0.05, pool_ret_mark=0.07)
                       for h in (5, 10, 20, 60)]
                      + [dict(base, arm="wait_sw", status="cash", net=0.0, pool_ret=np.nan, pool_ret_mark=np.nan)])
    w = Q.P._set_excess(ev).query("arm=='wait_sw'").iloc[0]
    assert w.excess_pool == pytest.approx(-(0.05 - E.COST))
    assert w.excess_pool_mark == pytest.approx(-(0.07 - E.COST))


def test_unexitable_holding_bound_not_averaged_as_exit():
    ev = pd.DataFrame([_ev(), _ev(symbol="2", status="unexitable", holding_days=900.0)])
    out = Q.bound_holding(ev)
    assert np.isnan(out.holding_days.iloc[1]) and out.holding_bound_days.iloc[1] == 900
    r = Q.arm_metrics(out).query("sample=='all'").iloc[0]
    assert r.holding_mean == 10 and r.n_holding == 1 and r.n_observed == 2
