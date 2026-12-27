#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三帳長期保存、日曆、公司行動、缺價凍結與容量（本機 Supabase 站、全部合成行情、注入日期；不是前瞻紀錄）。

  python3 scripts/r76_isolated/long_run.py 收據.json [交易日數=130] [檔數=160]
"""
import json
import os
import random
import sys
from datetime import date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(os.path.dirname(HERE)), HERE]
import paper_accounts as A  # noqa: E402
import paper_daily as P  # noqa: E402
import paper_forward as F  # noqa: E402
import paper_ledger as L  # noqa: E402
import stack  # noqa: E402
from bt_cache_store import SupabaseStorage  # noqa: E402

START, BUCKET = "2026-06-01", "db-archive"
SPLIT, GAP, HALT = 20, 30, 40                 # 第幾個交易日：已知比率公司行動／不明跳空／持倉缺價三日


class Market:
    def __init__(self, n):
        self.r = random.Random(76)
        self.c = {f"T{i:03d}": 100.0 for i in range(n)}

    def day(self, d, i, held):
        syms, prev, bars, actions = list(self.c), dict(self.c), {}, {}
        pick = sorted(held)
        for s in syms:
            k = 1.0
            if pick and s == pick[0] and i == SPLIT:
                k, actions[s] = .5, {"factor": .5, "reason": "合成分割"}
            if pick and s == pick[-1] and i == GAP:
                k = .6                                     # 沒有任何公告的大跳空
            o = prev[s] * k * (1 + self.r.gauss(0, .003))
            c = o * (1 + max(-.09, min(.09, self.r.gauss(.001, .015))))
            bars[s] = [round(x, 2) for x in (o, max(o, c) * 1.004, min(o, c) * .996, c)]
            self.c[s] = bars[s][3]
        base = {s: prev[s] * (actions[s]["factor"] if s in actions else 1) for s in syms}
        self.gone = pick[0] if i == HALT and pick else getattr(self, "gone", None)
        if HALT <= i < HALT + 3 and self.gone:
            del bars[self.gone]
        sig = [{"symbol": s, "rule": self.r.choice(A.RULES), "score": self.r.random(), "gate": None, "near_high": self.r.random() < .6} for s in self.r.sample(syms, 12)]
        return {"date": d, "bars": bars, "prev_close": base, "expected": syms, "sector": {s: f"族群{j % 12}" for j, s in enumerate(syms)}, "signals": sig, "actions": actions}


def main(argv):
    out, n, m = argv[0], *(int(x) for x in (argv[1:] + ["130", "160"][len(argv) - 1:]))
    pg = stack.Stack()
    sb, store, mk = pg.client(), SupabaseStorage(pg.url, pg.key, BUCKET), Market(m)
    store.ensure_bucket()
    typhoon = "2026-06-10"                                # 合成的臨時停市
    closed = F.tw_calendar.CLOSED | {typhoon}
    d, curve, checks, held, days = START, [], {}, set(), []
    disk = lambda: int(pg.sql(f"select pg_total_relation_size('public.{P.TABLE}')"))
    zero = disk()
    for i in range(n):
        basis = L.base(sb, d)
        inp = mk.day(d, i, held)
        sec = F.section(sb, d, inp, activation=START if not i else None, today=d, closed=closed)
        P.save(sb, {"日期": d, "版本": 3, "前瞻": sec}, "long", base=basis)
        L.archive_missing(sb, store)
        L.slim(sb, store)
        days.append(d)
        st = sec["帳"]["base"]["state"]
        warn = {w["狀態"] for w in sec["資料警示"]}
        if i == SPLIT:
            checks["已知比率公司行動不誤觸停損、不凍結"] = not any(x["symbol"] in inp["actions"] for x in sec["當日"]["base"]["exits"]) and bool(inp["actions"])
        if i == GAP:
            checks["不明跳空凍結並出現警示"] = any("凍結" in w for w in warn)
        if HALT <= i < HALT + 3:
            ok = any("缺當日行情" in w for w in warn) and sec["當日"]["base"]["equity"] is None and sec["當日"]["base"]["equity_status"] == "缺價未估值"
            checks["持倉缺價：不判出場、不估值、有警示"] = checks.get("持倉缺價：不判出場、不估值、有警示", True) and ok
        held = {x["symbol"] for x in st["holds"] if not x.get("frozen")}
        if i % 10 == 9 or i == n - 1:
            curve.append({"交易日數": i + 1, "日期": d, "最新列原文bytes": len(json.dumps(P.load_report(sb, d), ensure_ascii=False).encode()), "表含索引與TOAST bytes": disk() - zero,
                          "累積平倉": A.summary(sec["帳"]["base"])["已平倉"]})
            print(curve[-1], flush=True)
        d = F.next_trading_day(d, closed)
    checks["休市日（含臨時停市與國定假日）都沒有帳本列"] = not (set(days) & closed) and typhoon not in days
    try:
        F.next_trading_day("2027-12-31", closed); checks["日曆未涵蓋的年份拒絕推進"] = False
    except A.ReplayNeeded:
        checks["日曆未涵蓋的年份拒絕推進"] = True
    rows = L._all_rows(sb)
    slimmed = sum(bool(r["report"]["前瞻"].get("帳封存")) for r in rows)
    checks["每個交易日一列、舊列已瘦身"] = len(rows) == n and slimmed == max(0, n - L.KEEP_FULL)
    last = P.load_report(sb, days[-1])
    checks["累積紀錄涵蓋全部交易日"] = [x["date"] for x in last["前瞻"]["帳"]["base"]["days"]] == days
    objs = pg.sql("select count(*), sum((metadata->>'size')::bigint) from storage.objects where bucket_id='db-archive'").strip().split("|")
    # 資料庫遺失 → 只靠私有 Storage 還原整條帳本
    pg.sql(f"set session_replication_role = replica; delete from public.{P.TABLE} where summary like 'paper\\_daily:%'")
    done = L.restore_chain(sb, store)
    checks["全部遺失後由封存還原整條帳本，末日內容一致"] = len(done["restored"]) == n and P.load_report(sb, days[-1]) == last
    pg.sql(f"vacuum full public.{P.TABLE}")
    full = disk()
    checks["還原後可再次瘦身"] = len(L.slim(sb, store)["slimmed"]) == max(0, n - L.KEEP_FULL)
    pg.sql(f"vacuum full public.{P.TABLE}")
    thin = disk()
    basis = L.base(sb, d)
    sec = F.section(sb, d, mk.day(d, n, held), today=d, closed=closed)
    P.save(sb, {"日期": d, "版本": 3, "前瞻": sec}, "long", base=basis)
    checks["還原並瘦身後可再推進"] = len(sec["帳"]["base"]["days"]) == n + 1
    end = date.fromisoformat(START) + timedelta(days=round(n * 365 / 245))
    rec = {"說明": "合成行情、注入日期、本機 Supabase 站；只量測程式與容量，不是前瞻紀錄", "元件": pg.versions(), "交易日數": n, "檔數": m, "期間": [days[0], days[-1], f"換算約 {(end - date.fromisoformat(START)).days} 曆日"],
           "檢查": checks, "成長": curve, "未瘦身（重整後）bytes": full, "已瘦身（重整後）bytes": thin, "每交易日平均bytes（已瘦身）": round(thin / n), "估一年245日MB": round(thin / n * 245 / 1048576, 2),
           "封存物件": {"數量": int(objs[0]), "bytes": int(objs[1])}}
    json.dump(rec, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in rec.items() if k != "成長"}, ensure_ascii=False, indent=1))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
