"""R67 回補腳本離線測試(假資料庫、假供應商)。"""
import datetime
import backfill_research_history_r67 as m

SYMS = ['1101', '2330']
fails = []


def check(name, cond):
    print(('PASS ' if cond else 'FAIL ') + name)
    if not cond:
        fails.append(name)


class Store:
    def __init__(self):
        self.rows = []

    def load_metas(self):
        return [(r[0], r[1]) for r in self.rows]

    def save(self, part, meta, payload):
        assert part not in [r[0] for r in self.rows], 'duplicate part'
        self.rows.append((part, meta, payload))


def row(sym, kind, date):
    r = {'stock_id': sym, 'date': date}
    if kind == 'TaiwanStockPrice':
        r.update(open=10, max=11, min=9, close=10, Trading_Volume=1000)
    return r


def provider(limit=10 ** 6, empty=(), bad=False):
    calls = []

    def fetch(kind, sym, start, end):
        calls.append((kind, sym, start, end))
        if len(calls) > limit:
            return 402, None
        if (kind, sym) in empty:
            return 200, []
        return 200, [row('9999' if bad else sym, kind, start)]
    return fetch, calls


jobs = m.build_jobs(SYMS)
check('工作數 = 價格(含0050)3檔x2段 + 2檔x2類', len(jobs) == 10)
check('0050 只抓價格', {j[0] for j in jobs if j[1] == '0050'} == {'TaiwanStockPrice'})
check('不重抓 2019–2026/04 價格', all(j[3] <= '2018-12-31' or j[2] >= '2026-05-01' for j in jobs if j[0] == 'TaiwanStockPrice'))

s = Store(); f, calls = provider(limit=4)
rc = m.run(SYMS, s, f, sleep=0)
check('額度用完回傳 2 且不寫失敗資料', rc == 2 and len(s.rows) == 4)
f, calls = provider()
rc = m.run(SYMS, s, f, sleep=0)
check('續跑只抓剩下的 6 筆', rc == 0 and len(calls) == 6 and len(s.rows) == 10)
f, calls = provider()
check('全部完成後不再呼叫供應商', m.run(SYMS, s, f, sleep=0) == 0 and not calls)

s = Store(); f, _ = provider(empty={('TaiwanStockPrice', '2330')})
check('空結果記為 empty、不算失敗', m.run(SYMS, s, f, sleep=0) == 0 and sum(r[1]['state'] == 'empty' for r in s.rows) == 2)
s = Store(); f, _ = provider(bad=True)
check('代號不符整筆拒收', m.run(SYMS, s, f, sleep=0) == 2 and not s.rows)
bad_px = dict(row('2330', 'TaiwanStockPrice', '2017-01-03'), open=8.5)
check('開高低收不一致:列出日期', m.anomaly_dates('TaiwanStockPrice', [bad_px]) == ['2017-01-03'])
check('非價格資料不做價格檢查', m.anomaly_dates('TaiwanStockMonthRevenue', [{'date': 'x'}]) == [])
check('負價仍整筆拒收', not m.valid_rows('TaiwanStockPrice', '2330', '2017-01-01', '2018-12-31', [dict(bad_px, open=-1)]))
s = Store()
m.run(SYMS, s, lambda k, sym, a, b: (200, [dict(row(sym, k, a), open=8.5) if k == 'TaiwanStockPrice' else row(sym, k, a)]), sleep=0)
check('異常價格照存但標記 anomaly', len(s.rows) == 10 and sum(r[1]['state'] == 'anomaly' and len(r[1]['anomaly_dates']) == 1 for r in s.rows) == 6)
check('日期超出範圍拒收', not m.valid_rows('TaiwanStockMonthRevenue', '2330', '2026-04-01', '2026-12-23', [row('2330', 'x', '2025-01-01')]))
check('重複價格日期拒收', not m.valid_rows('TaiwanStockPrice', '2330', '2017-01-01', '2018-12-31', [row('2330', 'TaiwanStockPrice', '2017-01-03')] * 2))

print('失敗', len(fails))
raise SystemExit(1 if fails else 0)
