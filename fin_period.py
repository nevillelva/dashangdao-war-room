"""【R73-C】財報季度：法定申報期限、是否同步落後、排程挑檔（純函式，無網路、無資料庫）。

期限依據
- 證券交易法§36：Q1～Q3 季終後 45 日內；年度 3 個月內。https://law.moj.gov.tw/LawClass/LawSingle.aspx?flno=36&pcode=G0400001
- 遇週末順延到週一；115 年 Q3：金控以外 11/16、金控 11/30（證交所公告）
  https://accessibility.twse.com.tw/zh/about/news/news/content.html?8a8216d6a19afd9c01a19ba971f80329
- 限制：國定假日順延未處理；金控 Q1／Q2 期限未核實，這裡用季終後 60 日（寧可晚一點才說落後）。"""
import datetime as dt

# 13 家金控
_FHC = frozenset("2880 2881 2882 2883 2884 2885 2886 2887 2889 2890 2891 2892 5880".split())
_ENDS = ((3, 31), (6, 30), (9, 30), (12, 31))
RETRY_DAYS = 7        # 落後／無季度：同一檔最多每週重查一次
REFRESH_DAYS = 30     # 尚未到期限：每月回頭看有沒有提早公告


def _date(v):
    try:
        return dt.date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


def deadline(quarter_end, symbol):
    y, m = quarter_end.year, quarter_end.month
    if m == 12:
        d = dt.date(y + 1, 3, 31)
    elif str(symbol) in _FHC:
        d = dt.date(y, 11, 30) if m == 9 else quarter_end + dt.timedelta(days=60)
    else:
        d = {3: dt.date(y, 5, 15), 6: dt.date(y, 8, 14), 9: dt.date(y, 11, 14)}[m]
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


def _ended(today):
    """今天之前已結束的季度末日，新到舊。"""
    out = [dt.date(y, m, d) for y in (today.year, today.year - 1, today.year - 2) for m, d in _ENDS]
    return sorted((q for q in out if q < today), reverse=True)


def required_quarter(today, symbol):
    """法定期限已過、現在一定該有的最新季度。"""
    return next(q for q in _ended(today) if deadline(q, symbol) < today)


def status(quarter_date, symbol, today):
    """{code: current|not_due|stale|unknown, label: 給畫面的一句話}"""
    q = _date(quarter_date)
    if q is None:
        return {"code": "unknown", "label": "無季度資料"}
    req, newest = required_quarter(today, symbol), _ended(today)[0]
    if q < req:
        return {"code": "stale", "label": f"同步落後（{req} 的期限 {deadline(req, symbol)} 已過）"}
    if q < newest:
        nxt = min(x for x in _ended(today) if x > q)
        return {"code": "not_due", "label": f"最新（{nxt} 尚未公告，期限 {deadline(nxt, symbol)}）"}
    return {"code": "current", "label": "最新"}


def pick_targets(symbols, rows, today):
    """排程要查的股票：沒查過的優先，其次依上次抓取日由舊到新。已是最新或剛查過的跳過。"""
    have = {r.get("symbol"): r for r in rows or []}
    newest = _ended(today)[0]
    out = []
    for i, s in enumerate(symbols):
        r = have.get(s)
        if r is None:
            out.append((dt.date.min, i, s))
            continue
        q, seen = _date(r.get("quarter_date")), _date(r.get("scan_date")) or dt.date.min
        if q is not None and q >= newest:
            continue
        wait = REFRESH_DAYS if q is not None and q >= required_quarter(today, s) else RETRY_DAYS
        if (today - seen).days >= wait:
            out.append((seen, i, s))
    return [s for _, _, s in sorted(out)]
