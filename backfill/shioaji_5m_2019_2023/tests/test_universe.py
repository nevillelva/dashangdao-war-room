from sj5m.universe import from_daily

ROWS = [("2019-01-02","1111","TSE"), ("2023-05-22","2330","TSE"), ("2019-01-02","2330","TSE"),
        ("2023-05-23","7777","TSE"), ("2018-12-28","8888","TSE"), ("2019-01-02","6488","OTC"),
        ("2019-01-02","0050","TSE"), ("2019-01-02","9105","TSE"), ("2019-01-02","2881A","TSE")]

def test_scope_is_listed_common_stocks_only():
    uni, cal = from_daily(ROWS)
    assert [u["stock_id"] for u in uni] == ["1111","2330"]
    assert cal == ["2019-01-02","2023-05-22"]

def test_delisted_stocks_are_dropped_when_current_list_given():
    uni, cal = from_daily(ROWS, still_listed={"2330"})
    assert [u["stock_id"] for u in uni] == ["2330"] and uni[0]["first_date"] == "2019-01-02"
    assert cal == ["2019-01-02","2023-05-22"]
