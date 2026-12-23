"""EPS basis for this project's legacy database contract.

Imported rows through 2023 store single-quarter EPS. The OpenAPI snapshot
series from 2024 stores year-to-date EPS. This explicit cutover is a data
contract, not a heuristic for arbitrary financial statements.
"""
import math


def ttm_from_rows(rows, single_through_year=2023):
    values={}
    for r in rows:
        try:y=int(r['year_roc'])+1911;q=int(r['season']);v=float(r['eps'])
        except (TypeError,ValueError,KeyError):continue
        if not 1<=q<=4 or not math.isfinite(v):continue
        k=(y,q)
        if k in values and values[k]!=v:return None
        values[k]=v
    if not values:return None
    y,q=max(values)
    def ytd(year,quarter):
        if year>single_through_year:return values.get((year,quarter))
        v=[values.get((year,k)) for k in range(1,quarter+1)]
        return sum(v) if all(x is not None for x in v) else None
    if y<=single_through_year:
        parts=[];current=y*4+q-1
        for i in range(4):
            yy,qq=divmod(current-i,4);value=values.get((yy,qq+1))
            if value is None:break
            parts.append(value)
        return dict(ttm_eps=round(sum(parts),2),seasons_used=len(parts),is_ttm_complete=len(parts)==4,latest_single_eps=round(values[y,q],2))
    now=ytd(y,q)
    single=now if q==1 else None
    if q>1 and (prior:=ytd(y,q-1)) is not None:single=now-prior
    if q==4:total=now
    else:
        annual=ytd(y-1,4);prior=ytd(y-1,q)
        if annual is None or prior is None:return None
        total=now+annual-prior
    return dict(ttm_eps=round(total,2),seasons_used=4,is_ttm_complete=True,latest_single_eps=None if single is None else round(single,2))
