"""【R76-A】缺法人／缺行情時，掃描、掛單、出場都不得用舊資料硬做。合成資料、不連網。"""
import sys
from datetime import datetime

import pandas as pd

import inst_hist as IH
import system_scheduler as ss
from r76_dryrun import TZ, MemoryDB, patched

F = []


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {extra}"))
    if not ok:
        F.append(name)


CLOSED = {"2026-12-25"}
at = lambda s: datetime.fromisoformat(s).replace(tzinfo=TZ)  # noqa: E731


def bars(end, n=70, px=50.0):
    days = [d for d in pd.bdate_range(end=end, periods=n + 1) if d.strftime("%Y-%m-%d") not in CLOSED][-n:]
    return pd.DataFrame({"Open": px, "High": px * 1.01, "Low": px * .99, "Close": px, "Volume": 1000.0}, index=pd.DatetimeIndex(days))


TSE = [str(1101 + i) for i in range(1000)] + ["2330"]
OTC = [str(8000 + i) for i in range(700)] + ["8069"]
DAYS = ["2026-12-24", "2026-12-23", "2026-12-22", "2026-12-21", "2026-12-18", "2026-12-17"]


def inst(days, syms):
    return [{"date": d, "symbol": s, "foreign_buy": 1, "trust_buy": 1, "dealer_buy": 0} for d in days for s in syms]


def snap(syms=TSE):
    return [{"trade_date": "2026-12-24", "symbol": s, "close_price": 50.0, "margin_diff": 0} for s in syms]


NIGHT = at("2026-12-24T22:00")

# ---- 市場整日公布判斷：只看指標股會被「部分回補」騙過 ----
db = MemoryDB({"inst_holding": inst(DAYS, OTC) + inst(DAYS, ["2330"]) + inst(["2026-12-24"], TSE[:-1])
               + inst(["2026-12-21", "2026-12-22", "2026-12-23"], TSE[:446]), "twse_market_snapshot": snap()})
with patched(ss, NIGHT, {}, otc=OTC, closed=CLOSED):
    pub = ss._inst_published_days(db, "1999", DAYS[:5])
    check("只補了 446 檔的日子不算市場已公布", not ({"2026-12-21", "2026-12-22", "2026-12-23"} & set(pub or ())), pub)
    check("完整日仍算已公布", "2026-12-24" in (pub or ()), pub)
    check("上櫃各自判斷", ss._inst_published_days(db, "8001", DAYS[:5]) == set(DAYS[:5]))
with patched(ss, NIGHT, {}, otc=(), closed=CLOSED):       # tail_entry 等階段沒有設定 OTC_SCAN_CODES
    db2 = MemoryDB({"inst_holding": inst(DAYS, OTC) + inst(["2026-12-24"], TSE), "twse_market_snapshot": snap()})
    check("沒有上櫃名單時仍能分辨上櫃股（不可拿 2330 判斷）", ss._inst_published_days(db2, "8001", DAYS[:5]) == set(DAYS[:5]))
with patched(ss, NIGHT, {}, otc=OTC, closed=CLOSED):
    check("讀取失敗要回空集合（保守），不是 None", ss._inst_published_days(
        MemoryDB({}, fail={"inst_holding"}), "1999", DAYS[:5]) == set())

# ---- compute_full_signal_for：行情過期旗標 ----
full = {"inst_holding": inst(DAYS, TSE), "twse_market_snapshot": snap()}
H = {"1101": bars("2026-12-24"), "1102": bars("2026-12-22")}
quiet = {"fetch_revenue_history_lagged": lambda *a, **k: None, "fetch_latest_real_eps": lambda *a, **k: None,
         "compute_landmine_flag": lambda *a, **k: {"landmine": False, "pe_hist_df": None, "score_delta": 0}}
with patched(ss, NIGHT, H, closed=CLOSED, **quiet):
    a, b = ss.compute_full_signal_for("1101", sb=MemoryDB(full)), ss.compute_full_signal_for("1102", sb=MemoryDB(full))
    check("最新日K＝當日：不標過期", a.get("price_stale") is False and a.get("price_date") == "2026-12-24", a.get("price_date"))
    check("日K停在前兩天：標過期", b.get("price_stale") is True and b.get("price_date") == "2026-12-22")
with patched(ss, at("2026-12-25T22:20"), H, closed=CLOSED, **quiet):
    check("休市日以前一交易日為準", ss.compute_full_signal_for("1101", sb=MemoryDB(full)).get("price_stale") is False)
with patched(ss, at("2026-12-28T13:20"), H, closed=CLOSED, **quiet):
    check("盤中拿不到當日價＝過期", ss.compute_full_signal_for("1101", sb=MemoryDB(full)).get("price_stale") is True)


# ---- 尾盤：掛單與出場 ----
def sig(sym, **k):
    return {"symbol": sym, "price": 50.0, "ma5": 60.0, "ma10": 60.0, "ma60": 40.0, "vol_ratio": 1.0, "score": -8,
            "reasons": ["x"], "is_overheated": False, "inst_missing": False, "inst_date": "2026-12-24",
            "price_stale": False, "hist_gap": False, "price_date": "2026-12-28", **k}


def order(i, sym, **k):
    return {"id": i, "symbol": sym, "side": "long", "status": "pending", "entry_date": "2026-12-24", "entry_price": 49.0,
            "shares": 1, "trade_type": "swing", **k}


def tail(rows, sigs, stage=None, now="2026-12-28T13:20"):
    d = MemoryDB({"system_portfolio": rows, "system_config": [
        {"config_key": "today_gate_mode", "config_value": "bull"}, {"config_key": "today_gate_date", "config_value": "2026-12-28"}]})
    with patched(ss, at(now), {}, closed=CLOSED, compute_full_signal_for=lambda s, sb=None: sigs.get(s)) as msgs:
        (stage or ss.stage_tail_entry)(d)
    return {r["id"]: r for r in rows}, d, "\n".join(msgs)


out, d, m = tail([order(1, "1101"), order(2, "1102"), order(3, "1103")],
                 {"1101": sig("1101"), "1102": sig("1102", inst_missing=True), "1103": sig("1103", price_stale=True, price_date="2026-12-24")})
check("資料齊全照常進場", out[1]["status"] == "holding", out[1])
check("法人缺漏的掛單取消並記原因", out[2]["status"] == "cancelled" and out[2].get("exit_reason") == "data_incomplete_inst", out[2])
check("沒有當日價不進場、保留掛單", out[3]["status"] == "pending", out[3])
check("推播說明因資料不足未進場", "資料不足" in m, m)
hold = lambda i, s: order(i, s, status="holding", entry_date="2026-12-15")  # noqa: E731
out, d, m = tail([hold(1, "1101"), hold(2, "1102")], {"1101": sig("1101", inst_missing=True), "1102": sig("1102", price_stale=True)})
check("停損出場不看法人：缺法人仍可出場", out[1]["status"] == "closed", out[1])
check("價格過期不得用舊價平倉", out[2]["status"] == "holding", out[2])
check("推播列出缺價凍結檔數", "缺價" in m, m)
out, _, _ = tail([hold(1, "1101")], {"1101": sig("1101", hist_gap=True)})
check("有當日價、只是歷史缺一天：仍可停損", out[1]["status"] == "closed")
out, _, _ = tail([hold(1, "1101")], {"1101": sig("1101", price=60.0, price_stale=True)}, ss.stage_morning_exit, "2026-12-28T09:15")
check("早盤衝高：過期價不得出場", out[1]["status"] == "holding", out[1])
out, _, _ = tail([hold(1, "1101")], {"1101": sig("1101", price=40.0, price_stale=True)}, ss.stage_time_stop_check, "2026-12-28T13:00")
check("時間停損：過期價不得出場", out[1]["status"] == "holding", out[1])

# ---- 路線2：不得拿更早的分數快照當昨晚 ----
seen = []
d = MemoryDB({"market_signal_snapshot": [{"trade_date": "2026-12-23", "symbol": "1101", "score": 9}]})
with patched(ss, at("2026-12-28T09:10"), {}, closed=CLOSED,
             fetch_live_quotes_resilient=lambda *a, **k: (seen.append(1) or {}, {})):
    ss.stage_route2_confirm_scan(d)
check("昨晚分數快照缺（只剩更早的）：停止、不確認", not seen and any("2026-12-23" in str(w["payload"]) for w in d.writes), d.writes)

# ---- 訊號阻擋共用判斷 ----
check("可用訊號判斷", [getattr(ss, "_signal_block_reason", lambda _x: "未實作")(x) for x in (sig("a"), sig("a", inst_missing=True), sig("a", price_stale=True),
                                                       sig("a", hist_gap=True))] == [None, "inst", "price", "price"])

import inspect  # noqa: E402
check("當沖候選池評分後先過資料阻擋", "_signal_block_reason(sig)" in inspect.getsource(ss.stage_build_intraday_pool))

# ---- inst_hist 收據：要求／新插入／已存在／回讀分開 ----
CTL = {"start": "2026-12-14", "end": "2026-12-22", "dates": ["2026-12-21"], "symbols": ["1101", "1102", "1103"]}


class StageDB(MemoryDB):
    """upsert ignore_duplicates 會真的寫進記憶體；lose=True 時第一次寫入成功但回應遺失。"""
    lose = False

    def table(self, name):
        q, outer = super().table(name), self
        if name != "bt_dataset":
            return q
        run = q.execute

        def execute():
            if q.op != "upsert":
                return run()
            have = {(r["set_name"], r["part"]) for r in outer.data[name]}
            outer.data[name] += [dict(r) for r in q.payload if (r["set_name"], r["part"]) not in have]
            if outer.lose:
                outer.lose = False
                raise TimeoutError("回應遺失")
        q.execute = execute
        return q


def fetch(sym, start, end, hook=None):
    if hook:
        hook(sym)
    return 200, [{"date": f"2026-12-{x}", "stock_id": sym, "name": n, "buy": 5000, "sell": 1000}
                 for x in (14, 15, 16, 17, 21) for n in ("Foreign_Investor", "Investment_Trust", "Dealer_self", "Dealer_Hedging")]


def stage_db():
    return StageDB({"bt_dataset": [{"set_name": IH.CONTROL_SET, "part": 0, "meta": CTL}], "inst_holding": []})


d = stage_db()
d.lose = True
res = IH.run(d, fetch, dry=False, sleep=lambda _s: None)
check("寫入成功但回應遺失後重試：要求 3、新插入 3、回讀 3、不重複", (res.get("attempted"), res.get("written"), res.get("already"),
      res.get("read_back")) == (3, 3, 0, 3) and len(d.data["bt_dataset"]) == 4, res)
d = stage_db()
other = {"set_name": IH.SET_PREFIX + CTL["end"], "part": 1102, "meta": {"other": 1}}
res = IH.run(d, lambda *a: fetch(*a, hook=lambda s: s == "1103" and d.data["bt_dataset"].append(other)), dry=False, sleep=lambda _s: None)
check("執行中已被別人寫入的列：計入 already、不算新插入", (res.get("attempted"), res.get("written"), res.get("already"),
      res.get("read_back")) == (3, 2, 1, 3), res)
d = stage_db()
d.data["inst_holding"] = [{"date": f"2026-12-{x}", "symbol": "1101", "foreign_buy": 8, "trust_buy": 8, "dealer_buy": None if x == 14 else 8}
                          for x in (14, 15, 16, 17)]
old = IH._existing(d, "1101", "2026-12-14", "2026-12-22")
check("既有列有空值：不得當 0 拿來比對", "2026-12-14" not in old and len(old) == 3, old)
print("FAILS", len(F))
sys.exit(1 if F else 0)
