"""Describe PE source rows without changing strategy inputs or inferring earnings."""
import math
from datetime import date

def _value(value):
    if value is None or (isinstance(value,str) and not value.strip()):
        return "missing",None
    if isinstance(value,bool):
        return "invalid",None
    try:
        number=float(value)
    except (ValueError,TypeError,OverflowError):
        return "invalid",None
    if math.isnan(number):
        return "missing",None
    if not math.isfinite(number):
        return "invalid",None
    return ("usable" if number>0 else "non_positive"),number

def describe_pe_history(frame):
    """latest_row_date is the feed row date, not a verified publication/PE date."""
    out={"status":"missing","latest_row_date":None,"date_field":None,"latest_per":None,
         "loss_confirmed":False,"availability_verified":False}
    if frame is None or frame.empty or "PER" not in frame.columns:
        return out
    field=next((f for f in ("trade_date","date") if f in frame.columns),None)
    if field is None:
        return {**out,"status":"unknown_date"}
    rows=[]
    for row in frame.to_dict("records"):
        try:
            day=date.fromisoformat(str(row[field])[:10]).isoformat()
        except (ValueError,TypeError):
            return {**out,"status":"unknown_date","date_field":field}
        rows.append((day,_value(row["PER"])))
    latest=max(day for day,_ in rows)
    values={value for day,value in rows if day==latest}
    out.update(latest_row_date=latest,date_field=field)
    if len(values)!=1:
        return {**out,"status":"ambiguous"}
    status,number=values.pop()
    return {**out,"status":status,"latest_per":number}
