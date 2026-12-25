"""【R73-C／R74-D】財報季度：法定申報期限、是否同步落後、排程挑檔（純函式，無網路、無資料庫）。

期限依據（2026-12-25 取得）
- 一般公司：年度終了後 3 個月；Q1～Q3 季終後 45 日（證交法§36）
  https://law.moj.gov.tw/LawClass/LawSingle.aspx?flno=36&pcode=G0400001
- 第一上市櫃（KY）半年報：季終後 2 個月；實收資本額 100 億元以上年報 75 日（本站沒有實收資本額）
  https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=G0400152 （§3 第 3、4 款）
- 金控：Q1／Q3 45 日、作業不及 60 日補正；半年報 2 個月（金管會 GL000473 原文頁仍讀不到）
  https://law.fsc.gov.tw/LawContent.aspx?id=GL000473
  R75（2026-12-25）讀到函令原文：金管銀法字第10110002230號（101/05/18）金控半年報 2 個月、Q1／Q3 45 日、作業不及 60 日補正
  https://law.banking.gov.tw/Chi/FLAW/FLAWDOC03.aspx?datatype=etype&cnt=6&sdate=20120501&edate=20120531&eadmin=1&recordNo=3
  115Q1 金控 6/1（證交所公告之媒體報導）https://wantrich.chinatimes.com/news/20260511900703-420101
  115Q3 金控 11/30、其他 11/16（證交所）https://accessibility.twse.com.tw/zh/about/news/news/content.html?8a8216d6a19afd9c01a19ba971f80329
- 上市金融保險業半年報 8/31（證交所 115Q2 公告，取自搜尋摘要）
  https://accessibility.twse.com.tw/zh/about/news/news/content.html?8a8216d69f96ff79019fc738a3f100ca
- 末日遇休息日順延（行政程序法§48）https://law.moj.gov.tw/LawClass/LawSingle.aspx?flno=48&pcode=A0030055
- 未核實（顯示「未知」）：上櫃金融業半年報、大型公司年報 75 日是否適用、休市表沒有的年度的國定假日。
  臨時停班（颱風）只含 tw_calendar 休市表已登錄者。"""
import datetime as dt

from tw_calendar import CLOSED, CLOSED_YEARS

# 13 家金控
_FHC = frozenset("2880 2881 2882 2883 2884 2885 2886 2887 2889 2890 2891 2892 5880".split())
# 非金控的金融業普通股。來源：system_config.industry_map_backup_cache（FinMind 產業別），2026-12-25 讀取
_FIN_LISTED = frozenset("2801 2807 2809 2812 2816 2820 2823 2827 2831 2832 2833 2834 2836 2837 2838 2845 2847 2849 "
                        "2850 2851 2852 2854 2855 2856 2867 2888 2897 5854 5876 6004 6005 6012 6024".split())
_FIN_OTC = frozenset("5820 5859 5863 5864 5878 6015 6016 6020 6021 6023 6026 6027 6028 6035 6878".split())
_ENDS = ((3, 31), (6, 30), (9, 30), (12, 31))
RETRY_DAYS = 7        # 落後／無季度：同一檔最多每週重查一次
REFRESH_DAYS = 30     # 尚未到期限：每月回頭看有沒有提早公告


def _date(v):
    try:
        return dt.date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


def roll(d, closed=CLOSED):
    """期限末日遇週末或休市日就順延。"""
    while d.weekday() >= 5 or d.isoformat() in closed:
        d += dt.timedelta(days=1)
    return d


def deadline(quarter_end, symbol, name=""):
    """法定期限的最晚日（大型公司年報可能更早，見 status）。"""
    y, m, sym = quarter_end.year, quarter_end.month, str(symbol)
    if m == 12:
        d = dt.date(y + 1, 3, 31)
    elif m == 6 and (sym in _FHC or sym in _FIN_LISTED or "-KY" in str(name or "")):
        d = dt.date(y, 8, 31)
    elif sym in _FHC:
        d = quarter_end + dt.timedelta(days=60)
    else:
        d = {3: dt.date(y, 5, 15), 6: dt.date(y, 8, 14), 9: dt.date(y, 11, 14)}[m]
    return roll(d)


def _ended(today):
    """今天之前已結束的季度末日，新到舊。"""
    out = [dt.date(y, m, d) for y in (today.year, today.year - 1, today.year - 2) for m, d in _ENDS]
    return sorted((q for q in out if q < today), reverse=True)


def required_quarter(today, symbol, name=""):
    """法定期限已過、現在一定該有的最新季度。"""
    return next(q for q in _ended(today) if deadline(q, symbol, name) < today)


def _unknown_why(q_next, symbol, name, today):
    """下一個應公告季度 q_next 的期限本站無法確定時回傳原因，否則 ''。"""
    due = deadline(q_next, symbol, name)
    if q_next.month == 12 and today > roll(q_next + dt.timedelta(days=75)) and today <= due:
        return "年報期限依實收資本額而異，本站未核對"
    if q_next.month == 6 and str(symbol) in _FIN_OTC and dt.date(q_next.year, 8, 14) < today <= dt.date(q_next.year, 9, 1):
        return "上櫃金融業半年報期限未核實"
    if due.year not in CLOSED_YEARS and due < today <= due + dt.timedelta(days=7):
        return "該年度國定假日表未建立"
    return ""


def status(quarter_date, symbol, today, name=""):
    """{code: current|not_due|stale|unknown, label: 給畫面的一句話}"""
    q = _date(quarter_date)
    if q is None:
        return {"code": "unknown", "label": "無季度資料"}
    newest = _ended(today)[0]
    if q >= newest:
        return {"code": "current", "label": "最新"}
    nxt = min(x for x in _ended(today) if x > q)
    why = _unknown_why(nxt, symbol, name, today)
    if why:
        return {"code": "unknown", "label": f"未知（{nxt}：{why}）"}
    req = required_quarter(today, symbol, name)
    if q < req:
        return {"code": "stale", "label": f"同步落後（{req} 的期限 {deadline(req, symbol, name)} 已過）"}
    return {"code": "not_due", "label": f"最新（{nxt} 尚未公告，期限 {deadline(nxt, symbol, name)}）"}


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
