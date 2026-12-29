from sj5m.universe import from_daily

def test_universe_from_daily_rows_uses_listing_at_the_time():
    rows = [("2019-01-02","1111","TSE"), ("2023-05-22","2330","TSE"), ("2019-01-02","2330","TSE"),
            ("2023-05-23","7777","OTC"), ("2018-12-28","8888","OTC")]
    uni, cal = from_daily(rows)
    assert [u["stock_id"] for u in uni] == ["1111","2330"] and uni[0]["last_date"] == "2019-01-02"
    assert cal == ["2019-01-02","2023-05-22"]
