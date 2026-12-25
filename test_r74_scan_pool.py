"""R74-A：上市法人資料連續多日沒進來時，掃描池不得默默縮掉上市與上櫃。合成資料、離線。"""
import sys

import system_scheduler as ss

FAILS = []


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {extra}"))
    if not ok:
        FAILS.append(name)


class Q:
    def __init__(s, rows):
        s.rows, s.f, s.r, s.desc, s.n = rows, {}, None, False, None

    def select(s, *a, **k):
        return s

    def eq(s, k, v):
        s.f[k] = v
        return s

    def order(s, k, desc=False):
        s.desc = desc
        return s

    def range(s, a, b):
        s.r = (a, b)
        return s

    def limit(s, n):
        s.n = n
        return s

    def execute(s):
        out = [x for x in s.rows if all(x[k] == v for k, v in s.f.items())]
        out.sort(key=lambda x: x["date"], reverse=s.desc)
        if s.r:
            out = out[s.r[0]:s.r[1] + 1]
        if s.n:
            out = out[:s.n]
        return type("R", (), {"data": out})


class DB:
    def __init__(s, rows):
        s.rows = rows

    def table(s, _):
        return Q(s.rows)


listed = [str(2000 + i) for i in range(600)] + ["2330"]
otc = [str(8000 + i) for i in range(60)]
ss.OTC_SCAN_CODES = set(otc)
rows = [{"date": "2030-01-01", "symbol": s} for s in listed + otc]
rows += [{"date": f"2030-01-{d:02d}", "symbol": s} for d in range(2, 12) for s in otc]   # 之後 10 天只有上櫃
pool, _ = ss.get_scan_pool(DB(rows), set(listed) | set(otc))
check("超過 6 天沒有上市資料：仍掃得到上市（用最後齊全日的名單）", len([x for x in pool if x in set(listed)]) == 600, len(pool))
check("上櫃不受影響", len([x for x in pool if x in set(otc)]) == 60, len(pool))
pool, _ = ss.get_scan_pool(DB([r for r in rows if r["date"] != "2030-01-01"]), set(listed) | set(otc))
check("完全沒有上市資料：上櫃仍要掃", len(pool) == 60, len(pool))
pool, _ = ss.get_scan_pool(DB([r for r in rows if r["date"] != "2030-01-01"]), set(listed))
check("上市清單不含上櫃代號時，上櫃也不得消失", len(pool) == 60, len(pool))
print("FAILS", len(FAILS))
sys.exit(1 if FAILS else 0)
