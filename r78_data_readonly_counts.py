"""Opt-in Supabase HEAD-only count audit. No rows, portfolio, writes or artifacts.
Counts are existence only, NOT source validity, scan eligibility or full-market proof.
"""
import argparse
from datetime import date
import json
import os
from urllib.parse import urlparse, urlencode
from urllib.request import Request, urlopen


def count(url, key, table, field, day):
    query = urlencode({'select': 'symbol', field: 'eq.' + day})
    req = Request(url + '/rest/v1/' + table + '?' + query, method='HEAD', headers={
        'apikey': key, 'Authorization': 'Bearer ' + key, 'Prefer': 'count=exact'})
    with urlopen(req, timeout=30) as response:
        total = response.headers.get('Content-Range', '').rsplit('/', 1)[-1]
        return int(total) if total.isdigit() else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dates', nargs='+', type=lambda s: date.fromisoformat(s).isoformat())
    args = parser.parse_args()
    url, key = os.environ['SUPABASE_URL'].rstrip('/'), os.environ['SUPABASE_KEY']
    host = urlparse(url)
    if host.scheme != 'https' or not host.hostname or not host.hostname.endswith('.supabase.co') or host.username or host.query or host.fragment or host.path:
        raise ValueError('Expected Supabase HTTPS project origin')
    for day in args.dates:
        result = {'date': day, 'kind': 'existence_counts_only'}
        for table, field in [('inst_holding', 'date'), ('twse_market_snapshot', 'trade_date')]:
            try:
                result[table] = count(url, key, table, field, day)
            except Exception:
                result[table] = None  # Never print URL, credentials or HTTP response body.
        print(json.dumps(result))


if __name__ == '__main__':
    main()
