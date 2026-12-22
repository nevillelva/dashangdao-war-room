# -*- coding: utf-8 -*-
"""R50 代理B 成交／基準／帳務測試（合成資料僅供單元測試，不是行情、不進任何績效輸出）。
實資料檢查以環境變數 R50_DATA 指定（未指定或缺檔則略過）。"""
import json
import os

import numpy as np
import pandas as pd
import pytest

import r49_engine as E49
import r50_engine as E
import r50_ledger as L

IDX = pd.bdate_range("2020-01-01", periods=200)


def frame(price=100.0, n=200):
    d = pd.DataFrame(index=IDX[:n])
    d["open"], d["high"], d["low"], d["close"], d["volume"] = price, price + 1, price - 1, price, 1000.0
    return d


def bar(d, i, o, h, l, c, v=1000.0):
    d.loc[IDX[i], ["open", "high", "low", "close", "volume"]] = [o, h, l, c, v]


def stock(d, symbol="1234", restored=False, **kw):
    return E.build_stock(symbol, d, restored, IDX, **kw)


def market(*stocks, **kw):
    tx = pd.DataFrame({"open": 1000.0, "close": np.linspace(1000, 1199, 200)}, index=IDX)
    return E.Market({s.symbol: s for s in stocks}, tx, {}, {}, {}, **kw)


def row(m, s, i, planned, mode="conservative", at="close"):
    return dict(E.make_trade(m, s, i, planned, mode, at), signal="B4", H=planned - int(s.cal_of[i]))


# ---------- 漲跌停 ----------
def test_official_limits_override_computed_and_basis_differs_from_exref():
    d = frame()
    bar(d, 105, 45.5, 45.5, 45.5, 45.5, v=10)
    off = {IDX[105]: {"ex_ref": 48.0, "open_basis": 50.0, "limit_up": 55.0, "limit_down": 45.5}}
    s = stock(d, official=off)
    assert (s.limit_up[105], s.limit_dn[105]) == (55.0, 45.5) and s.ref_source[105] == "official_limit"
    assert s.open_basis[105] == 50.0 and s.ex_ref[105] == 48.0
    assert E.try_exit(s, 105)["status"] == "deferred"


def test_open_basis_used_when_no_official_limit():
    s = stock(frame(50.0), official={IDX[105]: {"ex_ref": 48.0, "open_basis": 50.0}})
    assert (s.limit_up[105], s.limit_dn[105]) == (55.0, 45.0) and s.ref_source[105] == "official_open_basis"


def test_bar_outside_computed_limit_is_unknown_and_one_price_conservative():
    d = frame()
    bar(d, 101, 130, 130, 130, 130)      # 超出前收推得的漲跌停：推估被推翻
    s = stock(d)
    assert s.ref_source[101] == "unknown" and s.limit_unknown[101]
    assert E.try_enter(s, 100)["status"] == "unfill_limit_unknown"
    x = E.try_exit(s, 101, "conservative")
    assert x["status"] == "deferred" and "limit_unknown" in x["defer_reason"]
    assert E.try_exit(s, 101, "base")["status"] == "filled"


@pytest.mark.parametrize("code", ["6862", "6957"])
def test_ipo_first_five_days_have_no_limit(code):
    d = frame().iloc[50:]
    bar(d, 52, 150, 150, 150, 150)
    s = stock(d, symbol=code, listing={"listed_date": str(IDX[50].date()), "type": "ipo"})
    assert [s.ref_source[i] for i in range(5)] == ["ipo_no_limit"] * 5
    assert np.isinf(s.limit_up[:5]).all() and np.isfinite(s.limit_up[5])
    assert not s.limit_unknown[:5].any()
    assert E.try_enter(s, 1)["status"] != "unfill_limit_up"


@pytest.mark.parametrize("sym,typ", [("1234", "transfer"), ("1234", "unknown"), ("0099", "ipo")])
def test_no_ipo_exemption_for_transfer_unknown_etf(sym, typ):
    s = stock(frame().iloc[50:], symbol=sym, listing={"listed_date": str(IDX[50].date()), "type": typ})
    assert "ipo_no_limit" not in s.ref_source


def test_first_data_day_alone_is_not_ipo():
    s = stock(frame().iloc[50:])
    assert "ipo_no_limit" not in s.ref_source


# ---------- 無法出場 ----------
def test_unexitable_has_no_fake_exit_date_and_conservative_bound():
    s = stock(frame().iloc[:104])
    m = market(s, delist={"1234": str(IDX[120].date())})
    t = E.make_trade(m, s, 98, 110)
    assert t["status"] == "unexitable"
    assert pd.isna(t["exit_date"]) and pd.isna(t["actual_exit_date"])
    assert t["last_mark_date"] == str(IDX[103].date()) and t["last_mark_cal_idx"] == 103
    assert t["planned_exit_date"] == str(IDX[110].date())
    assert t["holding_until"] == str(IDX[-1].date()) and t["exit_cal_idx"] == 199
    assert t["value_basis"] == "mark_last_close_estimate" and t["net_worst"] == -1.0
    assert t["settlement_status"].startswith("delisted_") and "unknown" in t["settlement_status"]


def test_unexitable_train_signal_is_purged_and_blocks_later_signals():
    idx = pd.bdate_range("2024-01-01", periods=200)
    d = frame().iloc[:40]
    d.index = idx[:40]
    s = E.build_stock("1234", d, False, idx)
    tx = pd.DataFrame({"open": 1000.0, "close": 1000.0}, index=idx)
    m = E.Market({"1234": s}, tx, {}, {}, {})
    t = E.trades_for(m, s, {"B4": [30, 38]}, horizons=(20,), modes=("conservative",))
    assert t.status.tolist() == ["unexitable", "dedupe"] and t["sample"].iloc[0] == "purged"


def test_realized_trade_actual_exit_date():
    s = stock(frame())
    t = E.make_trade(market(s), s, 100, 105)
    assert t["actual_exit_date"] == t["exit_date"] == str(IDX[105].date()) and t["value_basis"] == "realized"


# ---------- 同池基準兩口徑 ----------
def _pool(min_peers=1, mode="conservative"):
    base = stock(frame(), symbol="1000")
    susp = frame()
    susp = susp.drop(IDX[105:108])
    bar(susp, 108, 120, 121, 119, 120)         # 停牌後復牌
    gone = frame().iloc[:103]                   # 下市
    bar(gone, 102, 100, 101, 90, 90)
    s2, s3 = stock(susp, symbol="1001"), stock(gone, symbol="1002")
    m = market(base, s2, s3)
    t = pd.DataFrame([row(m, base, 100, 105, mode)])
    t["universe"] = "all_unadjusted"
    return m, E.add_pool_benchmark(m, t, min_peers=min_peers).iloc[0]


def test_pool_mark_view_ffills_but_exec_view_does_not():
    _, r = _pool()
    assert r.pool_ret_mark == pytest.approx((0.0 - 0.10) / 2)   # 停牌沿用 100、下市沿用 90
    assert r.pool_n_stale == 2
    assert r.pool_ret == pytest.approx((0.20 - 0.10) / 2)       # 順延開盤 120；無法退出者以最後價估值
    assert (r.pool_n, r.pool_n_deferred, r.pool_n_unexit) == (2, 1, 1)
    assert r.pool_ret_sellonly == pytest.approx(0.20)
    assert r.pool_ret_worst == pytest.approx((0.20 - 1.0) / 2)
    assert r.excess_pool == pytest.approx(r.ret - r.pool_ret)
    assert r.excess_pool_mark == pytest.approx(r.ret - r.pool_ret_mark)


def test_vectorised_exit_equals_try_exit():
    rng = np.random.default_rng(1)
    d = frame()
    for i in range(60, 190):
        if rng.random() < 0.4:
            p = float(rng.choice([90, 100, 110]))
            bar(d, i, p, p + float(rng.choice([0, 1])), p, p, v=float(rng.choice([10, 1000])))
    d = d.drop(IDX[list(range(70, 75)) + list(range(180, 200))])
    s = stock(d)
    for mode in E.MODES:
        for at in ("open", "close"):
            used, idx, unex = E._exit_vectors(s, mode, at)
            for j in range(60, 200):
                x = E.try_exit(s, j, mode, at)
                if x["status"] == "unexitable":
                    assert unex[j] and used[j] == x["price_used"]
                else:
                    assert not unex[j] and idx[j] == x["cal_idx"] and used[j] == x["price_used"], (mode, at, j)


# ---------- 帳務 ----------
def ev(event_type, date="2020-06-01", evidence="official", **kw):
    r = {"symbol": "1234", "ex_date": date, "event_type": event_type, "evidence": evidence,
         "prev_close": np.nan, "ref_price": np.nan, "cash_per_share": np.nan, "stock_ratio": np.nan,
         "share_ratio": np.nan, "rights_ratio": np.nan, "sub_price": np.nan, "reason": ""}
    r.update(kw)
    return r


def calc(events, covered=True, **kw):
    a = dict(entry_date="2020-05-01", exit_date="2020-07-01", entry_raw=100.0, exit_raw=100.0)
    a.update(kw)
    return L.compute(events, covered=covered, **a)


def test_ledger_cash_and_stock_dividend():
    r = calc([ev("cash_div", cash_per_share=5.0)])
    assert r["ledger_status"] == "ok" and r["ledger_ret"] == pytest.approx(0.05)
    assert r["ledger_net"] == pytest.approx(0.05 - 0.00585)
    r = calc([ev("stock_div", stock_ratio=0.1, evidence="mirror", prev_close=110.0, ref_price=100.0)], exit_raw=95.0)
    assert r["ledger_status"] == "ok_mirror" and np.isnan(r["ledger_ret"])
    assert r["ledger_ret_mirror"] == pytest.approx(0.045)


def test_ledger_mirror_inconsistent_with_official_ref_is_unknown():
    r = calc([ev("stock_div", stock_ratio=0.5, evidence="mirror", prev_close=110.0, ref_price=100.0)])
    assert r["ledger_status"] == "unknown" and "mirror_inconsistent" in r["ledger_reason"]


def test_ledger_rights_and_unknown_and_reduction():
    assert calc([ev("rights", evidence="mirror", rights_ratio=0.1, sub_price=50.0)])["ledger_status"] == "unknown"
    assert calc([ev("exright_unknown", evidence="unknown")])["ledger_status"] == "unknown"
    assert calc([ev("reduction", evidence="unknown", reason="退還股款")])["ledger_status"] == "unknown"
    r = calc([ev("reduction", share_ratio=0.5, reason="彌補虧損")], exit_raw=220.0)
    assert r["ledger_status"] == "ok" and r["ledger_ret"] == pytest.approx(0.10)
    r = calc([ev("par_change", share_ratio=2.0)], exit_raw=55.0)
    assert r["ledger_ret"] == pytest.approx(0.10)


def test_ledger_entitlement_window_and_missing_inputs():
    assert calc([ev("cash_div", date="2020-05-01", cash_per_share=5.0)])["ledger_ret"] == 0   # 除息日買進無權
    assert calc([ev("cash_div", date="2020-07-01", cash_per_share=5.0)])["ledger_ret"] == pytest.approx(0.05)
    assert calc(None)["ledger_status"] == "unknown"
    assert calc([], covered=False)["ledger_status"] == "unknown"
    assert calc([], exit_date=None)["ledger_status"] == "unknown"


def test_load_files_and_trade_has_ledger(tmp_path):
    data, r49, r50 = tmp_path / "data", tmp_path / "r49", tmp_path / "r50_data"
    for p in (data / "raw", r49 / "adjusted", r49 / "actions", r50 / "actions", r49 / "official" / "twse_actions"):
        p.mkdir(parents=True)
    d = frame()
    d.index.name = "date"
    d.to_csv(data / "raw" / "1111.csv")
    pd.DataFrame({"open": 1000.0, "close": 1000.0}, index=IDX.rename("date")).to_csv(data / "raw" / "TAIEX.csv")
    a = d.copy()
    for k in ("open", "high", "low", "close"):
        a["adj_" + k] = a[k]
    a["adj_status"] = "ok"
    a.to_csv(r49 / "adjusted" / "1111.csv")
    (r49 / "actions" / "coverage.csv").write_text("symbol,level\n1111,full\n")
    day = IDX[103]
    roc = f"{day.year - 1911}年{day:%m}月{day:%d}日"
    json.dump({"fields": ["資料日期", "股票代號", "除權息參考價", "漲停價格", "跌停價格", "開盤競價基準"],
               "data": [[roc, "1111", "99.00", "1,089.00", "89.10", "99.00"]]},
              open(r49 / "official" / "twse_actions" / "TWT49U_2020.json", "w"))
    pd.DataFrame([ev("cash_div", date=str(day.date()), symbol="1111", cash_per_share=1.0)]).to_csv(
        r50 / "actions" / "capital_events.csv", index=False)
    m = E.load(str(data), str(r49), r50=str(r50))
    s = m.stocks["1111"]
    assert s.limit_up[103] == 1089.0 and E.main_pool(m, str(r49)) == ["1111"]
    t = E.make_trade(m, s, 100, 105)
    assert t["ledger_status"] == "ok" and t["ledger_ret"] == pytest.approx(0.01) and t["ret"] == 0


def test_r49_behaviour_untouched():
    d = frame()
    bar(d, 101, 130, 130, 130, 130)
    s = E49.build_stock("1234", d, False, IDX)
    assert E49.try_enter(s, 100)["status"] == "unfill_limit_up"
    before = (E49.try_enter, E49.try_exit)
    m = market(stock(frame()))
    E.make_trade(m, m.stocks["1234"], 100, 105)
    E.add_pool_benchmark(m, pd.DataFrame([row(m, m.stocks["1234"], 100, 105)]))
    assert (E49.try_enter, E49.try_exit) == before


def test_summarize_has_both_pool_views_and_ledger():
    s = stock(frame())
    m = market(s)
    t = E.trades_for(m, s, {"B4": [100, 120]}, horizons=(5,), modes=("conservative",))
    r = E.summarize(E.add_pool_benchmark(m, t))
    a = r[r["sample"] == "all"].iloc[0]
    for k in ("excess_pool_mean", "excess_pool_mark_mean", "excess_pool_worst_mean", "n_mark_estimate",
              "n_ledger_ok", "mean_holding_days", "fill_rate"):
        assert k in r.columns
    assert a.n == 2 and a.mean_holding_days == pytest.approx(5)


@pytest.mark.parametrize("code,day", [("6862", "2024-10-23"), ("6957", "2024-06-25")])
def test_real_listing_file_if_present(code, day):
    path = os.path.join(os.environ.get("R50_DATA", ""), "actions", "listing.csv")
    if not os.path.isfile(path):
        pytest.skip("R50_DATA 未提供 listing.csv")
    x = E.load_listing(path)[code]
    assert x["type"] == "ipo" and x["listed_date"] == day
