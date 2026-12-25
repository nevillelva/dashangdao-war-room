"""【2026-10-12】證交所休市日：改用 OpenAPI（政府資料開放授權，可程式取用），取代 www.twse.com.tw 直連（使用條款第6條禁止自動化下載）。

端點：GET https://openapi.twse.com.tw/v1/holidaySchedule/holidaySchedule（只回當年度）
欄位：Name、Date（民國 yyyMMdd，例 1150101）、Weekday、Description。
判斷規則（與原本相同）：說明含「放假」或「補假」，或 名稱／說明含「無交易」→ 休市；
「開始交易日」「最後交易日」是交易日，不算休市。純函式，可離線測試。
"""
OPENAPI_HOLIDAY_URL = "https://openapi.twse.com.tw/v1/holidaySchedule/holidaySchedule"


def roc_to_iso(s):
    """'1150101' → '2026-01-01'；格式不對回 ''。"""
    s = str(s or "").strip()
    if not s.isdigit() or len(s) not in (6, 7):
        return ""
    y, m, d = int(s[:-4]) + 1911, int(s[-4:-2]), int(s[-2:])
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return ""
    return f"{y:04d}-{m:02d}-{d:02d}"


def is_closed_row(name, note):
    name, note = str(name or ""), str(note or "")
    if "交易日" in name:          # 「最後交易日」的說明常提到之後幾天無交易，當天本身照常交易
        return False
    return "放假" in note or "補假" in note or "無交易" in name or "無交易" in note


def parse_closed(rows, year):
    """rows：OpenAPI 回傳的 list[dict]。回傳 (該年度休市日集合, 該年度列數)。列數 0 代表 API 沒有這一年的資料。"""
    closed, n = set(), 0
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        iso = roc_to_iso(r.get("Date"))
        if not iso or int(iso[:4]) != int(year):
            continue
        n += 1
        if is_closed_row(r.get("Name"), r.get("Description")):
            closed.add(iso)
    return closed, n


# ── 模擬帳前瞻用的固定休市表（不靠連線）──────────────────────────
# 2026：與 system_scheduler._TW_MARKET_CLOSED_2026 相同（含颱風假）。
# 2027：證交所 OpenAPI holidaySchedule（政府資料開放授權），2026-12-25 取得；不含臨時停市（颱風假另以 FORWARD_CLOSED 加入）。
CLOSED = frozenset("""
2026-01-01 2026-02-12 2026-02-13 2026-02-15 2026-02-16 2026-02-17 2026-02-18 2026-02-19 2026-02-20 2026-02-27 2026-02-28
2026-04-03 2026-04-04 2026-04-05 2026-04-06 2026-05-01 2026-06-19 2026-09-25 2026-09-28 2026-10-09 2026-10-10 2026-10-23
2026-10-25 2026-10-26 2026-12-25
2027-01-01 2027-02-02 2027-02-03 2027-02-04 2027-02-05 2027-02-06 2027-02-07 2027-02-08 2027-02-09 2027-02-10 2027-02-28
2027-03-01 2027-04-04 2027-04-05 2027-04-06 2027-04-30 2027-05-01 2027-06-09 2027-09-15 2027-09-28 2027-10-10 2027-10-11
2027-10-25 2027-12-24 2027-12-25 2027-12-31
""".split())
CLOSED_YEARS = frozenset(int(d[:4]) for d in CLOSED)
