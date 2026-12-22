import pandas as pd
import restore_compare_r49 as R


def _t(rows):
    cols = ["symbol", "signal_date", "signal", "H", "mode", "status", "sample", "net", "ret", "excess_pool"]
    return pd.DataFrame(rows, columns=cols)


def test_same_stocks_before_after_and_matched_pairs():
    raw = _t([["1", "d1", "B4", 10, "conservative", "filled", "oos", 0.02, 0.0, 0.01],
              ["1", "d2", "B4", 10, "conservative", "filled", "oos", -0.04, 0.0, -0.01]])
    adj = _t([["1", "d1", "B4", 10, "conservative", "filled", "oos", 0.06, 0.0, 0.03]])
    row = R.compare(raw, adj).query("sample=='oos'").iloc[0]
    assert (row.n_raw, row.n_adj, row.n_matched) == (2, 1, 1)
    assert abs(row.mean_raw - (-0.01)) < 1e-12 and abs(row.mean_adj - 0.06) < 1e-12
    assert abs(row.matched_diff - 0.04) < 1e-12


def test_restored_universe_listed_first():
    import r49_results_ui as ui
    d = {"rows": {("all_unadjusted",): {}, ("all",): {}}, "exec": pd.DataFrame(), "meta": {"n_restored": 161}}
    assert ui.universes(d)[0] == "all"
