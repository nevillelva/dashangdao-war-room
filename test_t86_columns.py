"""【R75-A】證交所 T86 CSV 欄位辨識（人工上傳）。表頭為公開欄位名稱，資料不涉任何個人資訊。"""
import sys

import dashangdao_helpers as H

fails = []


def check(name, cond):
    print(("PASS: " if cond else "FAIL: ") + name)
    if not cond:
        fails.append(name)


NEW = ["證券代號", "證券名稱", "外陸資買進股數(不含外資自營商)", "外陸資賣出股數(不含外資自營商)",
       "外陸資買賣超股數(不含外資自營商)", "外資自營商買進股數", "外資自營商賣出股數", "外資自營商買賣超股數",
       "投信買進股數", "投信賣出股數", "投信買賣超股數", "自營商買賣超股數", "自營商買進股數(自行買賣)",
       "自營商賣出股數(自行買賣)", "自營商買賣超股數(自行買賣)", "自營商買進股數(避險)", "自營商賣出股數(避險)",
       "自營商買賣超股數(避險)", "三大法人買賣超股數"]
f, t, d = H.t86_net_columns(NEW)
check("外資＝不含外資自營商", f == "外陸資買賣超股數(不含外資自營商)")
check("投信", t == "投信買賣超股數")
check("自營商＝合計欄，不得誤取外資欄", d == "自營商買賣超股數")
OLD = ["證券代號", "證券名稱", "外資買賣超股數", "投信買賣超股數", "自營商買賣超股數"]
check("舊表頭", H.t86_net_columns(OLD) == ("外資買賣超股數", "投信買賣超股數", "自營商買賣超股數"))
src = open("dashangdao.py", encoding="utf-8").read()
check("匯入流程使用同一個辨識函式", "f_col, t_col, d_col = t86_net_columns(cols)" in src)
if fails:
    print(f"FAILED {len(fails)}")
    sys.exit(1)
print("ALL PASS")
