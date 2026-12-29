"""由「每日成交清單」(date, stock_id, market) 推出當時上市櫃名單與交易日曆。"""
from .ledger import FIRST_DAY, LAST_DAY


def from_daily(rows):
    seen, days = {}, set()
    for date, sid, market in rows:
        if not FIRST_DAY <= date <= LAST_DAY:
            continue  # 2023-05-23 後新上市者自然不會出現
        days.add(date)
        u = seen.setdefault(sid, {"stock_id": sid, "market": market, "first_date": date, "last_date": date})
        u["first_date"] = min(u["first_date"], date)
        if date >= u["last_date"]:
            u["last_date"], u["market"] = date, market
    return [seen[k] for k in sorted(seen)], sorted(days)
