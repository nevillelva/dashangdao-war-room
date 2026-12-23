"""Fetch missing history into private research staging rows. Resumable. Never modifies portfolio or source tables.

公開 CI 日誌只印數量;股票清單讀自私有控制列,不寫進公開倉庫。
"""
import base64
import datetime
import hashlib
import json
import os
import time
import zlib

SET_NAME = 'r67_history'
CHUNK = 400000
PRICE = 'TaiwanStockPrice'
OTHER = ('TaiwanStockMonthRevenue', 'TaiwanStockInstitutionalInvestorsBuySell')
PRICE_RANGES = (('2017-01-01', '2018-12-31'), ('2026-05-01', '2026-12-23'))
OTHER_RANGE = ('2026-04-01', '2026-12-23')


def build_jobs(symbols):
    jobs = [(PRICE, s, a, b) for s in ['0050'] + list(symbols) for a, b in PRICE_RANGES]
    return jobs + [(k, s) + OTHER_RANGE for s in symbols for k in OTHER]


def valid_rows(kind, sym, start, end, rows):
    """結構驗證(整批退回):代號、日期範圍、價格可解析且非負、價格日期不重複。"""
    for r in rows:
        if str(r.get('stock_id', '')) != sym or not start <= str(r.get('date', '')) <= end:
            return False
        if kind == PRICE:
            try:
                if min(float(r[x]) for x in ('open', 'max', 'min', 'close')) < 0:
                    return False
            except (KeyError, TypeError, ValueError):
                return False
    return kind != PRICE or len({r['date'] for r in rows}) == len(rows)


def anomaly_dates(kind, rows):
    """開高低收互相矛盾的日期。原值照存研究暫存列並標記;未經官方來源核對不得用於回測。"""
    if kind != PRICE:
        return []
    out = []
    for r in rows:
        o, h, l, c = (float(r[x]) for x in ('open', 'max', 'min', 'close'))
        if h < l or (l > 0 and not (l <= o <= h and l <= c <= h)):
            out.append(r['date'])
    return out


def run(symbols, store, fetch, sleep=1.0):
    """回傳 0=全部完成;2=中止(額度或驗證失敗),再次執行會從缺的地方續抓。"""
    jobs = build_jobs(symbols)
    seen = {}
    used = -1
    for part, meta in store.load_metas():
        used = max(used, part)
        key = (meta['dataset'], meta['symbol'], meta['start'], meta['end'])
        seen.setdefault(key, {}).setdefault(meta['sha256'], (meta.get('chunks', 1), set()))[1].add(meta.get('chunk', 0))
    done = {k for k, v in seen.items() if any(len(got) == n for n, got in v.values())}
    part, saved, empty, flagged, stop = used + 1, 0, 0, 0, ''
    for kind, sym, start, end in jobs:
        if (kind, sym, start, end) in done:
            continue
        status, rows = fetch(kind, sym, start, end)
        if status != 200:
            stop = 'provider_status_%s' % status
            break
        if not valid_rows(kind, sym, start, end, rows):
            stop = 'invalid_rows'
            print('invalid', kind, 'job', jobs.index((kind, sym, start, end)))
            break
        raw = json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode()
        packed = base64.b64encode(zlib.compress(raw)).decode()
        pieces = [packed[i:i + CHUNK] for i in range(0, len(packed), CHUNK)]
        odd = anomaly_dates(kind, rows)
        meta = {'format': 'json-zlib-base64', 'dataset': kind, 'symbol': sym, 'start': start, 'end': end,
                'rows': len(rows), 'state': 'anomaly' if odd else 'ok' if rows else 'empty', 'anomaly_dates': odd, 'chunks': len(pieces),
                'sha256': hashlib.sha256(raw).hexdigest(),
                'retrieved_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}
        for i, piece in enumerate(pieces):
            store.save(part, dict(meta, chunk=i), piece)
            part += 1
        saved += 1
        empty += not rows
        flagged += bool(odd)
        time.sleep(sleep)
    print('required', len(jobs), 'already', len(done), 'saved', saved, 'empty', empty, 'flagged', flagged, 'stop', stop or 'none')
    return 2 if stop else 0


class SupabaseStore:
    def __init__(self, session, url):
        self.sb, self.url = session, url

    def load_metas(self):
        out, offset = [], 0
        while True:
            r = self.sb.get(self.url, params={'set_name': 'eq.' + SET_NAME, 'select': 'part,meta', 'order': 'part',
                                              'limit': 1000, 'offset': offset}, timeout=60)
            r.raise_for_status()
            batch = r.json()
            out += [(x['part'], x['meta']) for x in batch]
            if len(batch) < 1000:
                return out
            offset += 1000

    def save(self, part, meta, payload):
        r = self.sb.post(self.url, json={'set_name': SET_NAME, 'part': part, 'meta': meta, 'payload': payload}, timeout=60)
        if not r.ok:
            raise SystemExit('private write failed HTTP ' + str(r.status_code))


def main():
    import requests
    url = os.environ['SUPABASE_URL'].rstrip('/') + '/rest/v1/bt_dataset'
    key = os.environ['SUPABASE_KEY']
    token = os.environ.get('FINMIND_TOKEN', '').split(',')[0].strip()
    if not token:
        raise SystemExit('FINMIND_TOKEN missing')
    sb = requests.Session()
    sb.headers.update({'apikey': key, 'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    r = sb.get(url, params={'set_name': 'eq.r62_backfill_control', 'part': 'eq.0', 'select': 'meta'}, timeout=60)
    r.raise_for_status()
    symbols = r.json()[0]['meta']['symbols']

    def fetch(kind, sym, start, end):
        # 不讓例外訊息帶出含 token 的網址
        try:
            x = requests.get('https://api.finmindtrade.com/api/v4/data',
                             params={'dataset': kind, 'data_id': sym, 'start_date': start, 'end_date': end, 'token': token}, timeout=70)
            if x.status_code != 200:
                return x.status_code, None
            body = x.json()
        except (requests.RequestException, ValueError):
            return 'transport', None
        return body.get('status'), body.get('data') or []

    return run(symbols, SupabaseStore(sb, url), fetch)


if __name__ == '__main__':
    raise SystemExit(main())
