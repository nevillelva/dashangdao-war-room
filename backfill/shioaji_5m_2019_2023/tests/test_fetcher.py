import datetime as dt, gzip, hashlib
from conftest import kb, FakeAPI
from sj5m.ledger import Ledger
from sj5m.fetcher import Fetcher

NIGHT = dt.datetime(2026, 1, 5, 20, 0)
ONE = kb([("2020-03-02 09:01", 10, 10, 10, 10, 1)])

def make(tmp_path, api, n=1, now=NIGHT, **kw):
    lg = Ledger(tmp_path / "l.sqlite")
    lg.add("2330", "TSE", [(f"2020-0{i+3}-01", f"2020-0{i+3}-20") for i in range(n)])
    slept = []
    f = Fetcher(api, lg, tmp_path / "raw", contract_of=lambda s, m: s, sleep=slept.append,
                now=lambda: now, **kw)
    return f, lg, slept

def test_saves_shard_with_sha256(tmp_path):
    f, lg, _ = make(tmp_path, FakeAPI([ONE]))
    f.run()
    row = lg.all()[0]
    data = (tmp_path / "raw" / row["shard"]).read_bytes()
    assert row["status"] == "done" and row["rows"] == 1 and row["sha256"] == hashlib.sha256(data).hexdigest()

def test_empty_reply_when_quota_is_spent_is_not_done(tmp_path):
    api = FakeAPI([kb([])], limit=10_000_000, per_call=10_000_000)
    f, lg, _ = make(tmp_path, api, reserve_bytes=1_000_000, max_quota_waits=0)
    f.run()
    assert lg.all()[0]["status"] == "quota_exceeded"

def test_stops_before_eating_reserved_quota_then_resumes_after_reset(tmp_path):
    api = FakeAPI([ONE, ONE], limit=10_000_000, per_call=9_500_000)
    f, lg, slept = make(tmp_path, api, n=2, reserve_bytes=1_000_000, max_quota_waits=3)
    def sleep(s):
        slept.append(s)
        if s >= 600: api.used = 0
    f.sleep = sleep
    f.run()
    assert [r["status"] for r in lg.all()] == ["done", "done"] and any(s >= 600 for s in slept)

def test_daily_budget_caps_own_usage(tmp_path):
    api = FakeAPI([ONE, ONE, ONE], per_call=6_000_000)
    f, lg, _ = make(tmp_path, api, n=3, budget_bytes=10_000_000, max_quota_waits=0)
    f.run()
    assert len(api.calls) == 2

def test_retries_with_exponential_backoff_then_failed(tmp_path):
    api = FakeAPI([RuntimeError("k=SECRET123 timeout")] * 4)
    f, lg, slept = make(tmp_path, api, max_retries=4, secrets=["SECRET123"])
    f.run()
    row = lg.all()[0]
    assert row["status"] == "failed" and "SECRET123" not in row["error"]
    assert [s for s in slept if s >= 1] == [2, 4, 8]

def test_no_requests_during_market_hours(tmp_path):
    clock = [dt.datetime(2026, 1, 5, 10, 0)]
    api = FakeAPI([ONE]); f, lg, slept = make(tmp_path, api)
    f.now = lambda: clock[0]
    def sleep(s):
        if s > 1:
            assert not api.calls
        clock[0] = clock[0] + dt.timedelta(seconds=s)
    f.sleep = sleep
    f.run()
    assert clock[0].hour >= 14 and len(api.calls) == 1

def test_stops_after_many_consecutive_failures(tmp_path):
    api = FakeAPI([RuntimeError("session gone")] * 9)
    f, lg, _ = make(tmp_path, api, n=5, max_retries=1, max_consecutive_failures=2)
    f.run()
    assert len(api.calls) == 2 and lg.counts() == {"failed": 2, "pending": 3}
