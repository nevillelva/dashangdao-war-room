"""Offline full-universe accounting. Evidence supplied by operator; no DB/network access.
Input JSON: universe:[{date,market,symbol}], decisions:[{date,market,symbol,state,reason,evidence}].
Does not infer selection from score or manufacture missing pipeline decisions.
"""
import argparse
import collections
import json


def report(payload):
    def key(r):
        return tuple(str(r[k]) for k in ('date', 'market', 'symbol'))
    universe = {}
    for row in payload['universe']:
        k = key(row)
        if k in universe:
            raise ValueError('duplicate universe key: ' + str(k))
        universe[k] = row
    decisions = {}
    for row in payload['decisions']:
        k = key(row)
        if k not in universe or k in decisions:
            raise ValueError('out-of-universe or duplicate decision: ' + str(k))
        if row.get('state') not in ('candidate', 'rejected') or not row.get('reason') or not row.get('evidence'):
            raise ValueError('state/reason/evidence required: ' + str(k))
        decisions[k] = row
    rows = [dict(universe[k], **{f: decisions.get(k, {}).get(f, default) for f, default in
            [('state', 'unknown'), ('reason', 'missing_pipeline_receipt'), ('evidence', None)]})
            for k in sorted(universe)]
    counts = collections.Counter(r['state'] for r in rows)
    return {'scope': payload.get('scope', 'operator_supplied_universe'),
            'universe': len(rows), 'counts': {k: counts[k] for k in ('candidate','rejected','unknown')},
            'reasons': dict(collections.Counter(r['reason'] for r in rows)),
            'complete': counts['unknown'] == 0, 'rows': rows}


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('input'); p.add_argument('output')
    a = p.parse_args()
    with open(a.input) as f:
        result = report(json.load(f))
    with open(a.output, 'x') as f:
        json.dump(result, f, ensure_ascii=False, indent=2, allow_nan=False)
