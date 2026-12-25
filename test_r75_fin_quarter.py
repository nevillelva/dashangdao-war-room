"""【R75-D】損益表沒有毛利／稅後淨利科目時（金融業型態），資料季度仍要記下來（合成資料，無網路）。"""
import warroom_core as W


def run(fs, bs, cf):
    data = {"TaiwanStockFinancialStatements": fs, "TaiwanStockBalanceSheet": bs, "TaiwanStockCashFlowsStatement": cf}
    W._finmind_get = lambda url, params, **kw: {"data": data[params["dataset"]]}
    return W.fetch_financial_health("9999", "")


def row(d, t, v):
    return {"date": d, "stock_id": "9999", "type": t, "value": v}


bs = [row("2026-09-30", "TotalAssets", 1000), row("2026-09-30", "EquityAttributableToOwnersOfParent", 100)]
fs = [row("2026-06-30", "NetInterestIncome", 1), row("2026-09-30", "NetInterestIncome", 2)]
r = run(fs, bs, [])
assert r and r["quarter_date"] == "2026-09-30", r
assert r["debt_ratio"] == 90.0 and r["gross_margin"] is None and r["roe"] is None, r
# 損益表沒抓到：退回資產負債表的最新季
r = run([], bs, [])
assert r and r["quarter_date"] == "2026-09-30", r
# 什麼指標都算不出來仍回 None，不因有日期就當成功
assert run(fs, [], []) is None
print("PASS test_r75_fin_quarter")
