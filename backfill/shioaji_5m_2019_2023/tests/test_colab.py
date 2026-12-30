import csv, datetime as dt, gzip, hashlib, shutil
from conftest import kb, FakeAPI
from sj5m.ledger import Ledger
from sj5m.fetcher import Fetcher
from sj5m.session import run_session

NIGHT = dt.datetime(2026, 1, 5, 20, 0)

def data(contract, start, end):
    return kb([(f"{start} 09:01", 10, 10, 10, 10, 1)])

UNI = [{"stock_id": "2330", "market": "TSE", "first_date": "2023-04-01", "last_date": "2023-05-22"},
       {"stock_id": "1101", "market": "TSE", "first_date": "2023-04-01", "last_date": "2023-05-22"}]

def go(tmp_path, api, home="drive", local="local", now=NIGHT, **kw):
    return run_session(api, UNI, tmp_path / home, tmp_path / local, contract_of=lambda s, m: s,
                       multiplier=1000, sleep=lambda s: None, now=lambda: now, **kw)

def files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}

def test_complete_stocks_are_published_with_hash_and_audit(tmp_path):
    s = go(tmp_path, FakeAPI(data=data))
    d = tmp_path / "drive"
    f = d / "5m" / "2330.csv.gz"
    assert s["stocks_done"] == 2 and s["tasks_left"] == 0
    assert (d / "5m" / "2330.csv.gz.sha256").read_text().split()[0] == hashlib.sha256(f.read_bytes()).hexdigest()
    rows = list(csv.DictReader(gzip.open(f, "rt", encoding="utf-8")))
    assert rows[0]["volume"] == "1000" and rows[0]["stock_id"] == "2330"
    rep = next((d / "reports").iterdir())
    assert {p.name for p in rep.iterdir()} == {"symbol_day_coverage.csv", "missing_periods.csv", "summary.json", "SHA256SUMS.txt"}

def test_next_day_resumes_and_never_overwrites(tmp_path):
    api = FakeAPI(data=data, limit=500_000_000, per_call=100_000_000)
    s1 = go(tmp_path, api, reserve_bytes=200_000_000, budget_bytes=200_000_000)
    assert s1["tasks_left"] > 0 and len(api.calls) == 2
    before = {k: v for k, v in files(tmp_path / "drive").items() if k.startswith(("raw/", "5m/"))}
    api2 = FakeAPI(data=data)
    s2 = go(tmp_path, api2, now=NIGHT + dt.timedelta(days=1))
    assert s2["tasks_left"] == 0 and len(api2.calls) == 2
    after = files(tmp_path / "drive")
    assert all(after[k] == v for k, v in before.items())
    assert len(list((tmp_path / "drive" / "reports").iterdir())) == 2

def test_lost_progress_file_adopts_saved_shards_without_refetching(tmp_path):
    go(tmp_path, FakeAPI(data=data))
    (tmp_path / "drive" / "state" / "ledger.sqlite").unlink()
    shutil.rmtree(tmp_path / "local")
    api = FakeAPI(data=data)
    s = go(tmp_path, api, now=NIGHT + dt.timedelta(hours=1))
    assert api.calls == [] and s["tasks_left"] == 0

def test_market_hours_stop_instead_of_sleeping(tmp_path):
    api = FakeAPI(data=data)
    s = go(tmp_path, api, now=dt.datetime(2026, 1, 5, 10, 0))
    assert api.calls == [] and s["stopped"] == "market_hours"

def test_broken_stock_does_not_block_others_and_is_reported(tmp_path):
    uni = [dict(UNI[0], stock_id="1001", first_date="2019-01-02"), *UNI]
    def bad(contract, start, end):
        if contract == "1001":
            raise RuntimeError("no such contract")
        return data(contract, start, end)
    def run(n):
        return run_session(FakeAPI(data=bad), uni, tmp_path / "drive", tmp_path / "local", contract_of=lambda s, m: s,
                           multiplier=1000, sleep=lambda s: None, now=lambda: NIGHT + dt.timedelta(days=n))
    s1 = run(0)
    assert s1["stopped"] == "errors"
    s2 = run(1)
    assert s2["stocks_done"] == 2

def test_2330_is_fetched_first(tmp_path):
    api = FakeAPI(data=data)
    go(tmp_path, api)
    assert api.calls[0][0] == "2330"
