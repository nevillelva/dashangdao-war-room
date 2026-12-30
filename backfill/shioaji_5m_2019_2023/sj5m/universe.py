"""由「每日成交清單」(date, stock_id, market) 推出股票名單與交易日曆。

範圍（2026-12-30 使用者決定）：只抓仍上市的上市普通股；不含上櫃、ETF、TDR、特別股、下市股。
注意：排除下市股會有倖存者偏差，回測結果不能代表當時整個市場。
"""
import re

from .ledger import FIRST_DAY, LAST_DAY


def in_scope(stock_id, market):
    """上市、四位數代號、非 0 開頭（ETF）、非 91 開頭（TDR）。"""
    return market == "TSE" and re.fullmatch(r"[1-9]\d{3}", stock_id) is not None and not stock_id.startswith("91")


def from_daily(rows, still_listed=None):
    """still_listed：目前仍上市的代號集合；給了就排除下市股。交易日曆不受範圍影響。"""
    seen, days = {}, set()
    for date, sid, market in rows:
        if not FIRST_DAY <= date <= LAST_DAY:
            continue  # 2023-05-23 後新上市者自然不會出現
        days.add(date)
        if not in_scope(sid, market) or (still_listed is not None and sid not in still_listed):
            continue
        u = seen.setdefault(sid, {"stock_id": sid, "market": market, "first_date": date, "last_date": date})
        u["first_date"] = min(u["first_date"], date)
        u["last_date"] = max(u["last_date"], date)
    return [seen[k] for k in sorted(seen)], sorted(days)
