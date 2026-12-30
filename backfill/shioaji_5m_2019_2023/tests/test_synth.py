from conftest import kb
from sj5m.synth import synthesize, GRID

def test_grid_is_54_bars():
    assert len(GRID) == 54 and GRID[0] == "09:00" and GRID[-2] == "13:20" and GRID[-1] == "13:30"

def test_end_labelled_minutes_group_by_start_time_and_lots_become_shares():
    k = kb([("2020-03-02 09:01", 10, 11, 9, 10.5, 2), ("2020-03-02 09:05", 10.5, 12, 10, 11, 3),
            ("2020-03-02 09:06", 11, 11, 11, 11, 1)])
    bars, odd = synthesize(k, volume_multiplier=1000)
    assert odd == []
    assert bars[0] == {"datetime_tw": "2020-03-02 09:00:00", "open": 10, "high": 12, "low": 9, "close": 11, "volume": 5000}
    assert bars[1]["datetime_tw"] == "2020-03-02 09:05:00" and len(bars) == 2

def test_closing_auction_is_its_own_1330_bar():
    k = kb([("2020-03-02 13:25", 10, 10, 10, 10, 1), ("2020-03-02 13:30", 11, 11, 11, 11, 50)])
    bars, _ = synthesize(k, volume_multiplier=1000)
    assert [b["datetime_tw"][11:16] for b in bars] == ["13:20", "13:30"]

def test_off_grid_minutes_are_reported_not_merged():
    k = kb([("2020-03-02 14:30", 10, 10, 10, 10, 1), ("2020-03-02 13:28", 10, 10, 10, 10, 1)])
    bars, odd = synthesize(k, volume_multiplier=1000)
    assert bars == [] and len(odd) == 2

def test_no_trade_minutes_are_not_filled():
    k = kb([("2020-03-02 09:01", 10, 10, 10, 10, 1), ("2020-03-02 10:01", 10, 10, 10, 10, 1)])
    assert len(synthesize(k, volume_multiplier=1000)[0]) == 2

def test_duplicate_timestamp_counted_once():
    row = ("2020-03-02 09:01", 10, 10, 10, 10, 1)
    assert synthesize(kb([row, row]), volume_multiplier=1000)[0][0]["volume"] == 1000
