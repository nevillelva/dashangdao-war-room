import ast, json, pathlib
import pytest
from conftest import kb, FakeAPI
from sj5m.probe import probe, gate

def data_from(first):
    def f(contract, start, end):
        if end < first: return kb([])
        d = max(start, first)
        return kb([(f"{d} 09:01", 100, 100, 100, 100, 5), (f"{d} 13:30", 100, 100, 100, 100, 9)])
    return f

def test_probe_finds_earliest_date_unit_and_timestamp_style():
    r = probe(FakeAPI(data=data_from("2020-03-02")), [("2330","TSE"), ("6488","OTC")], contract_of=lambda s, m: s, sleep=lambda s: None)
    s = r["symbols"]["2330"]
    assert s["earliest_date"] == "2020-03-02" and s["volume_unit"] == "張" and s["ts_marks"] == "bar_end"
    assert r["reaches_2019_01"] is False and r["verdict"] == "STOP"
    with pytest.raises(SystemExit): gate(r, "2019-01-02")
    assert gate(r, "2020-03-02") == 1000

def test_probe_ok_when_2019_available():
    r = probe(FakeAPI(data=data_from("2019-01-02")), [("2330","TSE"), ("6488","OTC")], contract_of=lambda s, m: s, sleep=lambda s: None)
    assert r["verdict"] == "OK" and gate(r, "2019-01-02") == 1000

def test_probe_with_spent_quota_is_inconclusive_not_a_date():
    api = FakeAPI(data=lambda *a: kb([]), limit=1_000_000, per_call=2_000_000)
    r = probe(api, [("2330","TSE")], contract_of=lambda s, m: s, sleep=lambda s: None)
    assert r["verdict"] == "INCONCLUSIVE"

def test_source_never_calls_order_functions():
    root = pathlib.Path(__file__).resolve().parents[1]
    bad = {"place_order","update_order","cancel_order","activate_ca","place_comboorder","cancel_comboorder","reserve_stock","reserve_earmarking"}
    files = list(root.glob("*.py")) + list((root/"sj5m").glob("*.py"))
    assert files
    for p in files:
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Attribute): assert n.attr not in bad, (p, n.attr)

def test_delisted_lookup_is_reported_but_does_not_change_verdict():
    def f(contract, start, end):
        return kb([]) if contract == "1111" else data_from("2019-01-02")(contract, start, end)
    r = probe(FakeAPI(data=f), [("2330","TSE")], contract_of=lambda s, m: s, sleep=lambda s: None, delisted=("1111","TSE"))
    assert r["verdict"] == "OK" and r["delisted"]["earliest_date"] is None and gate(r, "2019-01-02") == 1000
