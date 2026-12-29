import csv, hashlib
from conftest import kb, FakeAPI
from sj5m.ledger import Ledger
from sj5m.fetcher import Fetcher
from sj5m.audit import build

def test_build_outputs(tmp_path):
    day = kb([("2020-03-02 09:01", 10, 10, 10, 10, 1), ("2020-03-05 09:01", 10, 10, 10, 10, 1)])
    lg = Ledger(tmp_path / "l.sqlite")
    lg.add("2330", "TSE", [("2020-03-02", "2020-03-06")])
    lg.add("9999", "OTC", [("2020-03-02", "2020-03-06")])
    api = FakeAPI([day, RuntimeError("x")])
    Fetcher(api, lg, tmp_path / "raw", contract_of=lambda s, m: s, sleep=lambda s: None,
            now=lambda: __import__("datetime").datetime(2026, 1, 3, 20), max_retries=1).run()
    cal = ["2020-03-02", "2020-03-03", "2020-03-04", "2020-03-05"]
    uni = [{"stock_id": "2330", "market": "TSE", "first_date": "2020-03-02", "last_date": "2020-03-05"},
           {"stock_id": "9999", "market": "OTC", "first_date": "2020-03-02", "last_date": "2020-03-03"}]
    s = build(lg, tmp_path / "raw", tmp_path / "out", uni, cal, volume_multiplier=1000)
    rows = list(csv.DictReader(open(tmp_path / "out/5m/2330.csv", encoding="utf-8")))
    assert list(rows[0]) == ["stock_id","datetime_tw","open","high","low","close","volume","source","fetched_at"]
    assert rows[0]["volume"] == "1000" and rows[0]["source"] == "shioaji_1m_to_5m_股"
    cov = list(csv.DictReader(open(tmp_path / "out/symbol_day_coverage.csv", encoding="utf-8")))
    assert len(cov) == 6 and s["expected_symbol_days"] == 6 and s["symbol_days_with_data"] == 2
    miss = list(csv.DictReader(open(tmp_path / "out/missing_periods.csv", encoding="utf-8")))
    assert [(m["stock_id"], m["start"], m["end"], m["reason"]) for m in miss] == [
        ("2330", "2020-03-03", "2020-03-04", "source_no_bars"), ("9999", "2020-03-02", "2020-03-03", "fetch_failed")]
    for line in (tmp_path / "out/SHA256SUMS.txt").read_text(encoding="utf-8").splitlines():
        h, name = line.split("  ")
        assert hashlib.sha256((tmp_path / "out" / name).read_bytes()).hexdigest() == h

def test_tampered_shard_is_rejected(tmp_path):
    import pytest
    lg = Ledger(tmp_path / "l.sqlite"); lg.add("2330", "TSE", [("2020-03-02", "2020-03-06")])
    Fetcher(FakeAPI([kb([("2020-03-02 09:01",1,1,1,1,1)])]), lg, tmp_path / "raw", contract_of=lambda s, m: s,
            sleep=lambda s: None, now=lambda: __import__("datetime").datetime(2026, 1, 3, 20)).run()
    (tmp_path / "raw" / lg.all()[0]["shard"]).write_bytes(b"x")
    with pytest.raises(ValueError):
        build(lg, tmp_path / "raw", tmp_path / "out", [], [], volume_multiplier=1000)
