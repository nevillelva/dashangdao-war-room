"""【R73-C】財報季度期限／是否落後／排程挑檔（純函式，合成資料）。python3 test_r73_fin_period.py
期限依據：證交法§36（季終後45日、年度3個月內）https://law.moj.gov.tw/LawClass/LawSingle.aspx?flno=36&pcode=G0400001 ；
115年Q3：一般 11/16、金控 11/30（證交所公告 https://accessibility.twse.com.tw/zh/about/news/news/content.html?8a8216d6a19afd9c01a19ba971f80329）。"""
import datetime as dt
import sys
import fin_period as F

FAILS = []


def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {info}"))
    if not ok:
        FAILS.append(name)


D = dt.date
check("Q3 2026 一般公司期限順延到 11/16", F.deadline(D(2026, 9, 30), "2330") == D(2026, 11, 16), F.deadline(D(2026, 9, 30), "2330"))
check("Q3 2026 金控期限 11/30", F.deadline(D(2026, 9, 30), "2881") == D(2026, 11, 30))
check("年報期限隔年 3/31", F.deadline(D(2026, 12, 31), "2330") == D(2027, 3, 31))
check("Q2 期限 8/14", F.deadline(D(2026, 6, 30), "2330") == D(2026, 8, 14))
for today, want in ((D(2026, 11, 16), D(2026, 6, 30)), (D(2026, 11, 17), D(2026, 9, 30)), (D(2026, 12, 25), D(2026, 9, 30)),
                    (D(2027, 3, 31), D(2026, 9, 30)), (D(2027, 4, 1), D(2026, 12, 31))):
    check(f"{today} 應公告最新={want}", F.required_quarter(today, "2330") == want, F.required_quarter(today, "2330"))

T = D(2026, 12, 25)
s = F.status("2026-06-30", "2330", T)
check("6/30 在 12/25＝同步落後", s["code"] == "stale" and "落後" in s["label"] and "2026-09-30" in s["label"], s)
s = F.status("2026-09-30", "2330", T)
check("9/30 在 12/25＝最新", s["code"] == "current" and "落後" not in s["label"], s)
s = F.status("2026-09-30", "2330", D(2027, 1, 20))
check("Q4 期限前＝尚未公告，不算落後", s["code"] == "not_due" and "尚未公告" in s["label"] and "2027-03-31" in s["label"], s)
s = F.status("2026-06-30", "2881", D(2026, 11, 20))
check("金控 11/30 前仍是尚未公告", s["code"] == "not_due", s)
for bad in (None, "", "abc"):
    check(f"季度 {bad!r}＝無資料", F.status(bad, "2330", T)["code"] == "unknown")

# 排程挑檔
rows = [
    {"symbol": "1101", "quarter_date": "2026-06-30", "scan_date": "2026-10-05"},   # 落後、很久沒抓 → 要抓
    {"symbol": "1102", "quarter_date": "2026-09-30", "scan_date": "2026-10-28"},   # 已是應公告最新 → 近期不用
    {"symbol": "1103", "quarter_date": "2026-06-30", "scan_date": "2026-12-22"},   # 落後但剛抓過 → 本週不重打
    {"symbol": "1104", "quarter_date": None, "scan_date": "2026-11-13"},           # 無季度 → 要重試
    {"symbol": "1105", "quarter_date": "2026-06-30", "scan_date": "2026-09-01"},
]
got = F.pick_targets(["1101", "1102", "1103", "1104", "1105", "1106"], rows, T)
check("挑檔：沒抓過優先，再依抓取日由舊到新；最新與剛抓過的跳過", got == ["1106", "1105", "1101", "1104"], got)
got = F.pick_targets(["1102"], rows, D(2027, 1, 15))
check("期限前超過 30 天沒抓 → 重抓（提早公告的年報）", got == ["1102"], got)
got = F.pick_targets(["1102"], [{"symbol": "1102", "quarter_date": "2026-12-31", "scan_date": "2027-01-10"}], D(2027, 3, 15))
check("已有最新期末季度 → 不抓", got == [], got)
# R74-D：期限核實（金控 Q2、金融業／KY Q2、年報 75 日、國定假日順延）
# 依據：law.moj.gov.tw G0400152§3（KY 半年報 2 個月、實收資本額 100 億以上年報 75 日）、行政程序法§48（末日遇休息日順延）、
# law.fsc.gov.tw GL000473（金控 Q1/Q3 45 日、作業不及 60 日補正；半年報 2 個月）、
# 證交所 115Q2 公告 https://accessibility.twse.com.tw/zh/about/news/news/content.html?8a8216d69f96ff79019fc738a3f100ca
check("金控 Q2 2027 期限＝8/31（不是季末+60日）", F.deadline(D(2027, 6, 30), "2881") == D(2027, 8, 31), F.deadline(D(2027, 6, 30), "2881"))
check("金控 Q1 2026：5/30 週六順延 6/1", F.deadline(D(2026, 3, 31), "2881") == D(2026, 6, 1))
check("上市金融業（非金控）Q2 2026＝8/31", F.deadline(D(2026, 6, 30), "2801") == D(2026, 8, 31), F.deadline(D(2026, 6, 30), "2801"))
check("上市金融業（非金控）Q3＝一般期限", F.deadline(D(2026, 9, 30), "2801") == D(2026, 11, 16))
check("KY 公司 Q2＝8/31", F.deadline(D(2026, 6, 30), "1590", "亞德客-KY") == D(2026, 8, 31))
check("KY 公司 8/20 不算落後", F.status("2026-03-31", "1590", D(2026, 8, 20), "亞德客-KY")["code"] == "not_due")
check("國定假日順延：2025-05-30（端午補假）金控→6/2", F.roll(D(2025, 5, 30), {"2025-05-30"}) == D(2025, 6, 2))
check("休市表接上：2027-04-30 休市→5/3", F.roll(D(2027, 4, 30)) == D(2027, 5, 3), F.roll(D(2027, 4, 30)))
s = F.status("2026-09-30", "2330", D(2027, 3, 20))
check("年報 75 日與 3/31 之間＝未知（本站沒有實收資本額）", s["code"] == "unknown" and "未知" in s["label"], s)
s = F.status("2026-09-30", "2330", D(2027, 3, 10))
check("75 日之前＝尚未公告", s["code"] == "not_due", s)
s = F.status("2026-03-31", "5820", D(2026, 8, 20))
check("上櫃金融業 Q2 8/14～8/31＝未知（未核實）", s["code"] == "unknown", s)
s = F.status("2027-12-31", "2330", D(2028, 5, 16))
check("休市表沒有的年度、期限剛過 7 天內＝未知", s["code"] == "unknown", s)
print("失敗", len(FAILS))
sys.exit(1 if FAILS else 0)
