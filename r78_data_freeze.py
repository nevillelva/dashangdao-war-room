"""Offline immutable backup and rollback preview; never applies to a database.
Input is an audited plan of {key,before,after}, not mutable source-stage rows.
Absent before means inserted row. JSON full-row comparison also guards metadata.
"""
import copy
import json
from pathlib import Path


def freeze(plan, path):
    keys = [tuple(p['key']) for p in plan]
    if len(set(keys)) != len(keys) or any(p.get('after') is None for p in plan):
        raise ValueError('duplicate key or missing after image')
    text = json.dumps({'format': 'r78-full-row-v1', 'plan': plan}, sort_keys=True,
                      ensure_ascii=False, allow_nan=False, indent=2)
    with Path(path).open('x') as f:
        f.write(text)
    return text


def rollback_preview(current, frozen):
    """Pure synthetic model of SQL CAS; returns changed copy, counts, conflicts."""
    out = copy.deepcopy(current)
    counts = dict(restored=0, removed=0, unchanged=0, conflicts=0)
    for p in frozen['plan']:
        key = tuple(p['key'])
        existing = out.get(key)
        if existing == p['before']:
            counts['unchanged'] += 1
        elif existing != p['after']:
            counts['conflicts'] += 1
        elif p['before'] is None:
            del out[key]
            counts['removed'] += 1
        else:
            out[key] = copy.deepcopy(p['before'])
            counts['restored'] += 1
    return out, counts
