from sj5m.ledger import Ledger, windows

def test_windows_never_exceed_30_days_and_cover_range():
    import datetime as dt
    w = windows("2019-01-02", "2023-05-22")
    assert w[0][0] == "2019-01-02" and w[-1][1] == "2023-05-22"
    for i, (a, b) in enumerate(w):
        a, b = dt.date.fromisoformat(a), dt.date.fromisoformat(b)
        assert (b - a).days <= 29
        if i: assert (a - dt.date.fromisoformat(w[i-1][1])).days == 1

def test_windows_never_reach_fugle_era():
    import pytest
    with pytest.raises(ValueError):
        windows("2023-05-01", "2023-05-23")

def test_resume_skips_done_and_retries_the_rest(tmp_path):
    lg = Ledger(tmp_path / "l.sqlite")
    lg.add("2330", "TSE", [("2020-03-02", "2020-03-31"), ("2020-04-01", "2020-04-30"), ("2020-05-01", "2020-05-30")])
    t = lg.todo()
    lg.mark(t[0], "done", rows=3, sha256="x"); lg.mark(t[1], "failed", error="boom")
    lg.close(); lg = Ledger(tmp_path / "l.sqlite")
    lg.add("2330", "TSE", [("2020-03-02", "2020-03-31")])
    assert [x["start"] for x in lg.todo()] == ["2020-04-01", "2020-05-01"]
    assert lg.counts() == {"done": 1, "failed": 1, "pending": 1}
