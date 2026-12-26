"""【R76-A】data_status：每日資料狀態。合成資料、不連網。"""
import sys

import data_status as DS
from r76_dryrun import MemoryDB

F = []


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {extra}"))
    if not ok:
        F.append(name)


U = {f"{1101 + i}" for i in range(1000)}


def row(s, **k):
    return {"symbol": s, "close_price": 10.0, "trading_volume": 1000, "foreign_buy": 5, "trust_buy": 0, "dealer_buy": -2, **k}


full = [row(s) for s in sorted(U)]
r = DS.summarize_day("2026-12-18", full, U)
check("齊全＝complete、不阻擋", r["status"] == "complete" and r["blocks_signal"] is False, r)
check("介面鍵齊全", {"date", "universe", "close_valid", "volume_valid", "inst_valid", "missing_close", "missing_inst",
                     "status", "blocks_signal", "source"} <= set(r))
check("法人淨額 0 是有效值，不算缺漏", r["inst_valid"] == 1000)

r = DS.summarize_day("2026-12-21", [row(s, foreign_buy=None, trust_buy=None, dealer_buy=None) for s in U], U)
check("法人整日缺＝missing、阻擋", r["status"] == "missing" and r["blocks_signal"] and len(r["missing_inst"]) == 1000, r["status"])
check("法人缺不影響行情計數", r["close_valid"] == 1000 and not r["missing_close"])

r = DS.summarize_day("2026-12-18", full[:-9], U)
check("少數缺＝partial、列出代號、不整體阻擋", r["status"] == "partial" and not r["blocks_signal"]
      and r["missing_close"] == sorted(U)[-9:], r)
r = DS.summarize_day("2026-10-02", full[:697], U)
check("覆蓋不足九成＝partial 且阻擋", r["status"] == "partial" and r["blocks_signal"])
r = DS.summarize_day("2026-12-02", full, None)
check("沒有母體＝unknown、阻擋（不得顯示安全）", r["status"] == "unknown" and r["blocks_signal"] and r["universe"] is None)
r = DS.summarize_day("2026-12-02", [], U)
check("沒有任何列＝missing、阻擋", r["status"] == "missing" and r["blocks_signal"] and r["close_valid"] == 0)
r = DS.summarize_day("2026-12-02", [], None)
check("沒有列也沒有母體＝unknown", r["status"] == "unknown" and r["blocks_signal"])
bad = [row(s, close_price=v) for s, v in zip(sorted(U)[:4], (0, float("nan"), float("inf"), -1))]
r = DS.summarize_day("2026-12-18", bad + full[4:], U)
check("0／NaN／Inf／負價不算有效行情", r["close_valid"] == 996 and len(r["missing_close"]) == 4, r["close_valid"])
r = DS.summarize_day("2026-12-18", full + full[:3], U)
check("重複列不重複計數", r["close_valid"] == 1000)
r = DS.summarize_day("2026-12-18", [row(s, dealer_buy=5) for s in U], U)
check("自營商＝外資（錯欄特徵）要標示", r["dealer_suspect"] == 1000 and r["blocks_signal"] is False, r.get("dealer_suspect"))

r = DS.summarize_day("2026-10-12", [row(s, trading_volume=None) for s in U], U)
check("有收盤但整批缺成交量：不得顯示 complete", r["status"] == "partial" and r["missing_volume"] == 1000, r["status"])

snap, inst = [], []
for d in ("2026-12-18", "2026-12-21"):
    snap += [{"trade_date": d, "symbol": s, "close_price": 10.0, "trading_volume": 1} for s in U]
inst += [{"date": "2026-12-18", "symbol": s, "foreign_buy": 1, "trust_buy": 0, "dealer_buy": 2} for s in U]
inst += [{"date": "2026-12-21", "symbol": f"{8000 + i}", "foreign_buy": 1, "trust_buy": 0, "dealer_buy": 2} for i in range(700)]
snap += [{"trade_date": "2026-12-22", "symbol": s, "close_price": 10.0, "trading_volume": 1} for s in sorted(U)[:157]]
db = MemoryDB({"twse_market_snapshot": snap, "inst_holding": inst})
got = {x["date"]: x for x in DS.load_status(db, ["2026-12-18", "2026-12-21", "2026-12-22", "2026-12-25"],
                                            is_trading_day=lambda d: d != "2026-12-25")}
check("分頁讀滿 1000 檔以上", got["2026-12-18"]["status"] == "complete" and got["2026-12-18"]["close_valid"] == 1000, got["2026-12-18"])
check("上櫃有資料不能掩蓋上市缺漏", got["2026-12-21"]["status"] == "missing" and got["2026-12-21"]["blocks_signal"]
      and got["2026-12-21"]["inst_valid"] == 0 and got["2026-12-21"]["otc_inst_valid"] == 700, got["2026-12-21"]["status"])
check("快照列數不足時母體取前一完整日，不得以當日列數當分母", got["2026-12-22"]["universe"] == 1000
      and got["2026-12-22"]["blocks_signal"], got["2026-12-22"]["universe"])
check("休市日：unknown 並註明休市", got["2026-12-25"]["status"] == "unknown" and "休市" in got["2026-12-25"]["source"])
check("唯讀", db.writes == [])
e = DS.load_status(MemoryDB({}, fail={"inst_holding", "twse_market_snapshot"}), ["2026-12-18"], is_trading_day=lambda d: True)
check("讀取失敗＝unknown、阻擋、不丟例外", e[0]["status"] == "unknown" and e[0]["blocks_signal"] and "讀取失敗" in e[0]["source"])
print("FAILS", len(F))
sys.exit(1 if F else 0)
