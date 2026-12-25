"""【R75-D】已終止上市的 ETF 不再用下市日（含）以前的舊價當現價（合成資料）。"""
import datetime as dt

import etf_core as E

today = dt.date(2026, 12, 25)
m = [{"symbol": "OLD", "last_price": 10, "price_date": "2026-09-17"},
     {"symbol": "LIVE", "last_price": 20, "price_date": "2026-12-24"},
     {"symbol": "REUSED", "last_price": 30, "price_date": "2026-12-24"},   # 下市日後又有新價（代號重用）
     {"symbol": "FUTURE", "last_price": 40, "price_date": "2026-12-24"},   # 公告了、還沒下市
     {"symbol": "NOPX", "last_price": None, "price_date": None}]
d = {"OLD": "2026-09-17", "REUSED": "2020-01-01", "FUTURE": "2027-01-15", "NOPX": "2023-01-01"}
assert E.drop_delisted_prices(m, d, today) == ["OLD"]
assert [x["last_price"] for x in m] == [None, 20, 30, 40, None]
assert E.drop_delisted_prices(m, {}, today) == [] and E.drop_delisted_prices(m, None, today) == []
assert E.stale_price_count(m) == 0
src = open("etf_tab.py", encoding="utf-8").read()
assert "drop_delisted_prices(master" in src, "ETF 分頁要套用"
print("PASS test_r75_etf_delisted")
