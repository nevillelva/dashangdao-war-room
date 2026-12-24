"""R72-C：依族群勝率表（勝率報表、模擬倉績效）主欄須扣成本。合成資料、不連網。"""
import dashangdao_helpers as H
import ledger_stats as ls

FAILS = []


def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {info}"))
    if not ok:
        FAILS.append(name)


H.get_sector_map = lambda: {"1111": "合成族群"}
# 帳面 +0.3% 的舊波段做多，扣 0.585% 後為虧損；第二筆類別不明（算不出扣成本值），不得以帳面值混入
rows = [{"symbol": "1111", "side": "long", "trade_type": "swing", "status": "closed", "realized_roi": 0.3},
        {"symbol": "1111", "side": "long", "trade_type": "unknown_kind", "status": "closed", "realized_roi": 9.0}]
want = round(0.3 - ls.cost_pct(rows[0]), 2)
check("前提：扣成本後為負、未知類別無成本", want < 0 and ls.net_roi(rows[1]) is None, want)

t = H.sector_winrate_table(rows)
check("勝率報表族群表只算扣得出成本的列", len(t) == 1 and t[0]["筆數"] == 1, t)
check("勝率報表族群表欄名標明扣成本", t and "扣成本勝率%" in t[0] and "扣成本平均報酬%" in t[0], t)
check("勝率報表族群表數值為扣成本", t and t[0].get("扣成本勝率%") == 0 and t[0].get("扣成本平均報酬%") == want, t)

b = H._by_sector_safe([rows[0], rows[1]], [])
check("模擬倉績效族群統計為扣成本", len(b["old"]) == 1 and b["old"][0]["win_pct"] == 0 and b["old"][0]["avg_roi_pct"] == want, b)
check("不改動呼叫端的原始列", rows[0]["realized_roi"] == 0.3)

print(f"失敗 {len(FAILS)} 項")
raise SystemExit(1 if FAILS else 0)
