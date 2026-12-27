"""Describe PE source rows without changing strategy inputs or inferring earnings.

【R76】三個日期要分開：
- latest_row_date：資料列日期。快照表的 trade_date 是同步執行日。
- pe_data_date：PE 實際對應的交易日。快照走 BWIBBU_ALL（不帶日期），22:04 同步時拿到的是前一交易日；
  依據：2026-10-05～12-24 逐檔比對「PE 日變動比」與「收盤價日變動比」，可辨識的 14,225 筆中 13,947 筆吻合前一日、2 筆吻合當日
  （其餘集中在 10/30～11/17，與季報更新 EPS 的時段重疊，成因未逐檔核實）。
  更早的列混有其他回補來源，不推定。FinMind 的 date 是來源自稱的日期，本站沒有交叉核對。
- first_seen_at：該列首次寫入時間（決策最早可得時間的下限）。之後的覆寫沒有紀錄，所以 availability_verified 一律 False。
來源空白或非正值，本站無法確認是虧損或不適用，一律「無法判定」。
"""
import math
import os
from datetime import date, datetime, timedelta, timezone

import tw_calendar

LAG_VERIFIED_FROM = "2026-10-05"
STALE_DAYS = 14        # 最新一列距今超過這麼多日曆天就不當「目前」（農曆年封關約 12 天）
_TPE = timezone(timedelta(hours=8))
STATUS_TEXT = {
    "missing": "最新一筆本益比空白", "non_positive": "最新一筆本益比不是正值", "unknown_date": "本益比日期不明",
    "ambiguous": "同一天有互相衝突的本益比", "invalid": "本益比不是有效數字", "stale": "本益比資料過舊",
    "no_info": "沒有本益比品質紀錄", "no_revenue": "缺營收年增率", "no_inst": "缺法人資料",
}


def strict_enabled():
    """候選策略開關（預設關）：最新 PE 不可用時不沿用舊 PE，且查3 不把未知當非地雷。會改變選股，正式切換待審查。"""
    return os.environ.get("WARROOM_PE_STRICT", "").strip() == "1"


def _prev_trading_day(day):
    d = date.fromisoformat(day) - timedelta(days=1)
    while d.weekday() >= 5 or d.isoformat() in tw_calendar.CLOSED:
        d -= timedelta(days=1)
    return d.isoformat() if d.year in tw_calendar.CLOSED_YEARS else None


def _pe_date(field, row):
    day = row["day"]
    if field == "date":
        return day, "source_date"
    if day >= LAG_VERIFIED_FROM and str(row["raw"].get("source") or "").startswith("twse_official"):
        prev = _prev_trading_day(day)
        if prev:
            return prev, "prev_trading_day"
    return None, "unverified"


def _first_seen(value):
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(_TPE).strftime("%Y-%m-%d %H:%M")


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
         "loss_confirmed":False,"availability_verified":False,
         "pe_data_date":None,"pe_date_basis":"unverified","first_seen_at":None,"late_backfill":False,
         "missing_kind":None,"last_usable_row_date":None,"last_usable_per":None}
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
        rows.append({"day":day,"value":_value(row["PER"]),"raw":row})
    latest=max(r["day"] for r in rows)
    last=[r for r in rows if r["day"]==latest]
    values={r["value"] for r in last}
    out.update(latest_row_date=latest,date_field=field)
    out["pe_data_date"],out["pe_date_basis"]=_pe_date(field,last[-1])
    out["first_seen_at"]=_first_seen(last[-1]["raw"].get("created_at"))
    out["late_backfill"]=bool(out["first_seen_at"] and out["first_seen_at"][:10]>latest)
    usable=max((r for r in rows if r["day"]<latest and r["value"][0]=="usable"),key=lambda r:r["day"],default=None)
    if usable:
        out.update(last_usable_row_date=usable["day"],last_usable_per=usable["value"][1])
    if len(values)!=1:
        return {**out,"status":"ambiguous"}
    status,number=values.pop()
    if status=="missing":
        others=[last[-1]["raw"].get(k) for k in ("PBR","dividend_yield")]
        out["missing_kind"]="source_blank" if any(_value(v)[0]!="missing" for v in others) else "not_synced"
    return {**out,"status":status,"latest_per":number}


_COMPACT = ("status", "latest_row_date", "pe_data_date", "missing_kind", "last_usable_row_date")


def compact(quality):
    """寫進資料庫 JSON 用的精簡版；landmine_view 對精簡版與完整版的判讀相同。"""
    return {k: quality[k] for k in _COMPACT if quality.get(k) is not None} if quality else None


def problem(quality, today=None):
    """最新 PE 不能用的原因代碼；可用時回傳 None。"""
    if not isinstance(quality, dict) or not quality.get("status"):
        return "no_info"
    if quality["status"] != "usable":
        return quality["status"]
    now = date.fromisoformat(str(today)[:10]) if today else datetime.now(_TPE).date()
    return "stale" if (now - date.fromisoformat(quality["latest_row_date"])).days > STALE_DAYS else None


def pe_text(quality, today=None):
    """給畫面的一句話：可用時說明資料日，不可用時說明原因。不推論虧損。"""
    why = problem(quality, today)
    if why is None:
        d = quality.get("pe_data_date")
        return f"本益比資料日 {d}" if d else f"本益比列日期 {quality['latest_row_date']}（實際資料日未核實）"
    t = f"本益比無法判定（{STATUS_TEXT[why]}"
    if isinstance(quality, dict) and quality.get("latest_row_date"):
        t += f"，資料列 {quality['latest_row_date']}"
    if why == "missing" and quality.get("missing_kind") == "not_synced":
        t += "，該日整列估值未同步"
    if isinstance(quality, dict) and why != "stale" and quality.get("last_usable_row_date"):
        t += f"；較早的有效值在 {quality['last_usable_row_date']}，不是目前"
    return t + "）"


def landmine_view(card, today=None):
    """地雷欄位怎麼顯示。state：warning／warning_unverified／clear／unknown。未知絕不顯示成「否」或安全。"""
    c = card or {}
    quality = c.get("pe_quality")
    why = problem(quality, today)
    if c.get("landmine"):
        if why:
            return {"state": "warning_unverified", "text": "⚠️ 地雷警訊（依較早的本益比，目前無法判定）", "reason": pe_text(quality, today)}
        return {"state": "warning", "text": "💀 地雷警訊", "reason": pe_text(quality, today)}
    reasons = [pe_text(quality, today)] if why else []
    if c.get("rev_yoy") is None:
        why = why or "no_revenue"
        reasons.append(STATUS_TEXT["no_revenue"])
    if c.get("inst_missing"):
        why = why or "no_inst"
        reasons.append(STATUS_TEXT["no_inst"])
    if why:
        return {"state": "unknown", "text": "❓ 地雷無法判定", "reason": "；".join(reasons)}
    return {"state": "clear", "text": "未觸發地雷條件", "reason": pe_text(quality, today)}


def summarize(cards, today=None):
    """一批卡片的 PE 可用狀況，給掃描結果與診斷用。"""
    by = {}
    for c in cards or []:
        why = problem((c or {}).get("pe_quality"), today)
        if why:
            by[STATUS_TEXT[why]] = by.get(STATUS_TEXT[why], 0) + 1
    total = len(cards or [])
    return {"total": total, "usable": total - sum(by.values()), "unknown": sum(by.values()), "by_reason": by}
