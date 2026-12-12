# -*- coding: utf-8 -*-
"""PR #21（GPT 第二輪 R11）：dedupe_pending 的 entry_date 驗證漏洞。
漏洞：舊版用 _DATE_RE.match（只比對開頭），且不檢查日期是否存在，
因此 "2026-12-12x"、"2026-13-45"、"2026-02-30" 都會被當成合法日期。
合法格式（已在 DB 實查 1,453 筆全部符合）：嚴格 YYYY-MM-DD 文字、可解析為真實日曆日期。
紅燈：修補前下列 BAD 案例不會丟例外，本測試會失敗。"""
import os
import risk_gate as rg

FAILS = []
def ck(n, c, x=""):
    if not c:
        FAILS.append(n); print("FAIL", n, x)
    else:
        print("ok  ", n)


class R:
    def __init__(self, d): self.data = d


class Q:
    def __init__(self, rows): self.rows = rows
    def select(self, *a): return self
    def eq(self, *a): return self
    def execute(self): return R(self.rows)


class SB:
    def __init__(self, rows): self.rows = rows
    def table(self, _t): return Q(self.rows)


INS = [{"symbol": "2330", "entry_date": "2026-12-12"}]
SIG = "2026-12-12"

# 帶時間尾綴：PR #19 DD6 已決定視為有效（去重比對前 10 碼），本輪維持
GOOD = ["2026-12-12", "2024-02-29", "2026-01-01",
        "2026-12-12T00:00:00", "2026-12-12T09:30", "2026-12-12T00:00:00.123"]
# 每一筆都應被判為無效（丟 PendingDataInvalid）
BAD = [
    "2026-12-12x",          # 尾端多字元（舊版 match 會通過）
    "2026-12-12 junk",      # 尾端空白與文字
    " 2026-12-12",          # 前端空白
    "2026-13-45",           # 月、日不存在（舊版會通過）
    "2026-02-30",           # 2 月 30 日不存在
    "2025-02-29",           # 非閏年的 2/29
    "9999-99-99",           # 全部超界
    "2026-12-1",            # 位數不足
    "20261212",             # 無分隔符
    "2026-12-12T25:00",     # 時 超界
    "2026-12-12T00:61:00",  # 分 超界
    "2026-12-12T00:00:00+08:00",  # 時區尾綴（系統不產生，拒絕）
    "2026-12-12T",          # 只有 T 沒有時間
    "",                     # 空字串
    "２０２６-12-12",        # 全形數字（不接受）
]


def run(rows):
    try:
        rg.dedupe_pending(SB(rows), "swing_bt", INS, SIG)
        return "ok"
    except rg.PendingDataInvalid:
        return "invalid"
    except Exception as e:
        return "other:" + type(e).__name__


# 1. 合法日期仍可正常使用（不得過度擋單）
for g in GOOD:
    ck("GOOD_accepted_" + g, run([{"symbol": "1101", "entry_date": g}]) == "ok",
       run([{"symbol": "1101", "entry_date": g}]))

# 2. 每個非法日期都必須 fail-closed
for b in BAD:
    res = run([{"symbol": "1101", "entry_date": b}])
    ck("BAD_rejected_" + repr(b), res == "invalid", "got=" + res)

# 3. 混在合法資料中的單一非法列也必須整批拒絕（不可只丟掉壞列）
ck("mixed_bad_row_rejects_all",
   run([{"symbol": "1101", "entry_date": "2026-12-12"},
        {"symbol": "1102", "entry_date": "2026-13-45"}]) == "invalid")

# 4. 非字串型別仍拒絕（既有行為不得退步）
ck("non_str_rejects", run([{"symbol": "1101", "entry_date": None}]) == "invalid")
ck("non_str_int_rejects", run([{"symbol": "1101", "entry_date": 20261212}]) == "invalid")

# 5. 空 pending 清單仍合法（不因新驗證而誤判為讀取失敗）
ck("empty_list_ok", run([]) == "ok")

print("\nFAILS:", len(FAILS))
os._exit(1 if FAILS else 0)
