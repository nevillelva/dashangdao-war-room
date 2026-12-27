#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日檢討測試（全部合成資料；代號、價格、新聞皆虛構）。直接執行：python3 test_paper_daily.py"""
import json
import sys
from types import SimpleNamespace

import paper_daily as P

D0, D1, D2, D3 = "2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23"
DATES = [f"2026-09-{d:02d}" for d in range(1, 31)] + [f"2026-10-{d:02d}" for d in range(1, 32)] + [f"2026-11-{d:02d}" for d in range(1, 31)] + [D0, D1, D2, D3]


def tpe(d, hm):
    return f"{d}T{hm}:00+08:00"


def bt(i=1, **k):
    r = dict(id=i, symbol="1234", name="合成", trade_type="swing_bt", side="long", status="closed", trigger_source="bt_rule", strategy_tag="pullback_burst",
             created_at=tpe(D0, "22:15"), entry_date=D1, entry_price=100.0, shares=1.0, capital=100000, def_line=85.0, take_profit=112.0,
             exit_date=D3, exit_price=84.0, exit_reason="stop_loss", realized_pnl=-16585, realized_roi=-16.59, select_reason="合成理由：爆量＋回檔")
    return {**r, **k}


def news(title, pub, fetched=None, sym="1234"):
    return dict(title=title, symbols=[sym], published_at=pub, fetched_at=fetched or pub, source="合成")


def ctx(**k):
    prices = [dict(symbol=s, trade_date=d, close_price=100 + j + n * .1, trading_volume=1000 + n) for j, s in enumerate(("1234", "2222", "3333", "4444")) for n, d in enumerate(DATES)]
    c = dict(index=[dict(date=D3, change_pct=-3.0, final=True, saved_at=tpe(D3, "21:45"))], news=[], prices=prices, factors=[],
             sectors={s: "合成業" for s in ("1234", "2222", "3333", "4444")}, us=[], runs=[])
    c.update(k)
    return c


def item(rep, i=1):
    return next(x for x in rep["交易"] if x["編號"] == i)


def test_news_uses_decision_time():
    n = [news("甲", tpe(D0, "20:00")), news("乙", tpe(D0, "20:00"), tpe(D0, "22:30")), news("丙", tpe(D1, "08:30")), news("丁", tpe(D3, "13:15")),
         news("戊", tpe(D3, "23:30")), news("己", tpe(D0, "20:00"), None)]
    n[-1]["fetched_at"] = None
    x = item(P.review(D3, [bt()], **ctx(news=n)))
    assert [z["標題"] for z in x["新聞"]["決策前可得"]] == ["甲"]                     # 乙：發布在前、擷取在決策後，不可當原因
    assert [(z["標題"], z["時點"]) for z in x["新聞"]["事後資訊"]] == [("乙", "掛單後、進場前"), ("丙", "掛單後、進場前"), ("丁", "進場後")]
    assert x["新聞"]["時點不明"] == 1
    assert "甲" not in x["買賣原因"]["進場"] and "合成理由" in x["買賣原因"]["進場"]


def test_decision_time_by_type():
    a = P.decision(bt())
    assert a["時間"] == tpe(D0, "22:15") and a["進場時點"] == tpe(D1, "09:00")
    i = P.decision(bt(trade_type="intraday", created_at=tpe(D3, "10:06"), entry_date=D3))
    assert i["時間"] == i["進場時點"] == tpe(D3, "10:06")
    s = P.decision(bt(trade_type="swing", created_at="2026-12-18T14:15:00+00:00"))
    assert s["時間"] == tpe(D0, "22:15") and s["進場時點"] == tpe(D1, "13:15")
    # 補建：建立時間晚於名目成交時點 → 決策時點不可信，不列任何「決策前」新聞
    late = bt(created_at=tpe(D1, "12:48"))
    assert P.decision(late)["時間"] is None
    x = item(P.review(D3, [late], **ctx(news=[news("甲", tpe(D0, "20:00"))])))
    assert x["新聞"]["決策前可得"] == [] and "補建" in x["決策時點"]["說明"]
    assert P.decision(bt(created_at=None))["時間"] is None


def test_exit_and_missing_marks():
    c = ctx()
    c["prices"] = [r for r in c["prices"] if r["trade_date"] != D3]
    r = P.review(D3, [bt(), bt(2, status="holding", exit_date=None, exit_price=None, exit_reason=None, realized_pnl=None, realized_roi=None)], **c)
    x, h = item(r), item(r, 2)
    assert x["狀態"] == "出場" and x["買賣原因"]["出場"] == "停損" and x["停利停損"] == dict(停損線=85.0, 停利線=112.0, 出場價=84.0, 出場價對觸發線="比停損線差 1.18%（跳空或滑價）")
    assert x["損益"]["已實現"] == -16585 and x["損益"]["口徑"] == "已扣成本"
    assert h["狀態"] == "續抱" and h["損益"]["未實現"] is None and h["當日行情"] == "缺收盤價"
    assert any("缺當日收盤價" in w for w in r["缺漏"]) and any("美股" in w for w in x["缺漏"])
    ok = item(P.review(D3, [bt(2, status="holding", exit_date=None, realized_pnl=None, realized_roi=None)], **ctx()), 2)
    assert ok["損益"]["未實現"] is not None and ok["停利停損"]["距停損%"] < 0


def test_past_day_view_hides_future_exit():
    r = P.review(D2, [bt()], **ctx(index=[dict(date=D3, change_pct=-3, final=True)]))
    x = item(r)
    assert x["狀態"] == "續抱" and x["損益"]["已實現"] is None and x["買賣原因"]["出場"] is None
    assert "stop" not in json.dumps(r, ensure_ascii=False) and "-16585" not in json.dumps(r)
    assert r["大盤"]["漲跌%"] is None and any("大盤" in w for w in r["缺漏"])


def test_us_market_latest_before_decision():
    us = P.us_from_closes({"費半": [(D2_, v) for D2_, v in (("2026-12-16", 100.0), ("2026-12-17", 110.0), (D0, 99.0), (D1, 99.0))]})
    x = item(P.review(D3, [bt()], **ctx(us=us)))
    assert x["美股"]["決策前"]["日期"] == "2026-12-17" and "+10.00%" in x["美股"]["決策前"]["內容"]       # 台北 12/18 22:15 時美股 12/18 尚未收盤
    assert x["美股"]["進場前"]["日期"] == D0 and "-10.00%" in x["美股"]["進場前"]["內容"]                 # 週一開盤前可見週五收盤，另列
    old = P.us_from_closes({"費半": [("2026-12-01", 1.0), ("2026-12-02", 2.0)]})
    assert item(P.review(D3, [bt()], **ctx(us=old)))["美股"]["決策前"] is None                                # 太舊不冒充最近


def test_market_closure_rows_do_not_break_averages():
    """休市日誤建的空列不算交易日；整天沒有列的交易日要列為缺漏（R71 整合時補）。"""
    c = ctx()
    ds = sorted({r["trade_date"] for r in c["prices"]})
    weekdays = [d for d in ds if d < D0 and P.date.fromisoformat(d).weekday() < 5]
    shut, gap = weekdays[-6], weekdays[-3]
    for r in c["prices"]:
        if r["trade_date"] == shut:
            r["close_price"] = r["trading_volume"] = None
    assert item(P.review(D3, [bt()], **c))["個股技術"]["均線"]["MA20"] is None
    ok = P.review(D3, [bt()], **c, closed={shut})
    assert item(ok)["個股技術"]["均線"]["MA20"] is not None
    c["prices"] = [r for r in c["prices"] if r["trade_date"] != gap]
    assert any("整天" in w and gap in w for w in P.review(D3, [bt()], **c, closed={shut})["缺漏"])


def test_technical_and_industry_asof_signal():
    c = ctx()
    full = item(P.review(D3, [bt()], **c))
    assert full["個股技術"]["資料日"] == D0 and full["個股技術"]["均線"]["MA20"] is not None and full["產業"]["名稱"] == "合成業" and full["產業"]["平均漲跌%"] is not None
    for r in c["prices"]:
        if r["trade_date"] > D0:
            r["close_price"] *= 5
    assert item(P.review(D3, [bt()], **c))["個股技術"] == full["個股技術"] and item(P.review(D3, [bt()], **c))["產業"] == full["產業"]
    # 訊號日缺收盤 → 標缺，不往前找替代
    c = ctx(); c["prices"] = [r for r in c["prices"] if not (r["symbol"] == "1234" and r["trade_date"] == D0)]
    x = item(P.review(D3, [bt()], **c))
    assert x["個股技術"]["收盤"] is None and any("個股技術" in w for w in x["缺漏"])
    # 當沖：盤中決策只能看前一交易日
    i = item(P.review(D3, [bt(trade_type="intraday", created_at=tpe(D3, "10:06"), entry_date=D3)], **ctx()))
    assert i["個股技術"]["資料日"] == D2
    f = [dict(symbol="1234", trade_date=D0, created_at=tpe(D0, "23:59"), f_ma_position=2), dict(symbol="1234", trade_date=D0, created_at=tpe(D0, "22:10"), f_ma_position=-1)]
    assert item(P.review(D3, [bt()], **ctx(factors=f)))["個股技術"]["系統均線分"] == -1


def test_pending_and_shadow_separated():
    p = bt(5, status="pending", created_at=tpe(D3, "22:20"), entry_date=D3, exit_date=None, realized_pnl=None, realized_roi=None)
    s = bt(6, trade_type="intraday_shadow", created_at=tpe(D3, "10:05"), entry_date=D3, realized_pnl=9999)
    r = P.review(D3, [bt(), p, s, bt(7, status="cancelled")], **ctx())
    assert [x["編號"] for x in r["次日掛單"]] == [5] and r["次日掛單"][0]["損益"]["已實現"] is None
    assert r["當日彙總"]["平倉筆數"] == 1 and r["當日彙總"]["影子單筆數"] == 1
    assert all(z["類別"] != "當沖影子單做多" for z in r["近90日"])


def test_shadow_and_concentration():
    rows = [bt(i, entry_date="2026-12-01", exit_date="2026-12-02", realized_pnl=-10) for i in range(10)]
    assert P.pause_trial(rows, "2026-12-01") == [] and P.pause_trial(rows, "2026-12-02")[0]["模擬略過"] == 0
    rows.append(bt(11, entry_date="2026-12-03", exit_date="2026-12-04", realized_pnl=20))
    r = P.pause_trial(rows, "2026-12-04")[0]
    assert r["錯過獲利筆數"] == 1 and r["不補位損益差"] == -20
    xs = [bt(i, entry_date="2026-12-01", exit_date="2026-12-02", realized_pnl=-5) for i in range(4)] + [bt(6, entry_date="2026-12-03", exit_date=None, status="holding")]
    r = P.concentration(xs, "2026-12-03")[0]
    assert r["原倉最高同時筆數"] == 4 and r["不補位損益差"] == 5 and r["次日可用名額"] == 2


class DB:
    """記憶體假庫：支援 collect()／save() 用到的查詢，記錄所有寫入（表, 動作）。"""
    def __init__(self, data):
        self.src, self.writes, self.nid = data, [], 0

    def table(self, t):
        return Q(self, t)

    def rpc(self, name, params):
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=json.loads(json.dumps(Ledger(self).call(name, params)))))


class Ledger:
    """supabase_migration_r76_paper_ledger_guard.sql 的記憶體版（只供離線測試；與 SQL 的一致性由 test_r76_paper_ledger.py 對真 PostgreSQL 驗證）。"""
    def __init__(self, db):
        self.db, self.rows = db, db.src.setdefault("ui_selftest_reports", [])

    @staticmethod
    def adv(r):
        return ((r or {}).get("前瞻") or {}).get("狀態") == "已推進"

    def has(self, r):
        return bool(((r or {}).get("前瞻") or {}).get("帳")) or self.adv(r)

    def call(self, name, p):
        day = p["p_day"]
        key = "paper_daily:" + day
        days = sorted((r for r in self.rows if str(r.get("summary")).startswith("paper_daily:")), key=lambda r: r["summary"])
        cur = next((r for r in days if r["summary"] == key), None)
        prior = next((r for r in reversed(days) if r["summary"] < key and self.has(r["report"])), None)
        after = [r for r in days if r["summary"] > key]
        rev = lambda r: r and r.get("ledger_rev")
        if name == "paper_ledger_base":
            return {"api": 1, "same_rev": rev(cur), "prior_day": prior and prior["summary"][-10:], "prior_rev": rev(prior)}
        no = lambda why: {"status": "conflict", "reason": why}
        if name == "paper_ledger_slim":
            if not cur or rev(cur) != p["p_rev"] or not self.adv(cur["report"]) or not cur["report"]["前瞻"].get("帳"):
                return no("same_day_changed")
            if sum(self.adv(r["report"]) for r in after) < 10:
                return no("too_recent")
            f = {k: v for k, v in cur["report"]["前瞻"].items() if k != "帳"}
            return self.write(cur, key, {**cur["report"], "前瞻": {**f, "帳封存": p["p_archive"]}}, cur["run_id"])
        assert name == "paper_ledger_put", name
        new, old = json.loads(json.dumps(p["p_report"], allow_nan=False)), cur and cur["report"]
        assert new["日期"] == day and not new.get("預覽")
        if cur and old == new:
            return {"status": "unchanged", "rev": rev(cur)}
        restore = p["p_mode"] == "restore"
        later = any((self.has if restore else self.adv)(r["report"]) for r in after)
        if restore:
            if cur and (self.has(old) or not self.has(new)):
                return no("same_day_exists")
            if later:
                return no("newer_ledger")
        elif rev(cur) != p["p_same_rev"]:
            return no("same_day_changed")
        if not cur or old.get("前瞻") != new.get("前瞻"):
            if self.has(old) and not self.has(new):
                return no("would_erase")
            if self.adv(old) and not self.adv(new):
                return no("would_regress")
            if later and (self.has(old) or self.has(new)):
                return no("later_advanced")
            if self.has(new):
                if not restore and (rev(prior) != p["p_prior_rev"] or (prior and prior["summary"][-10:] != p["p_prior_day"])):
                    return no("prior_changed")
                if prior and self.adv(prior["report"]) and self.adv(new) and not any(
                        d["date"] == prior["summary"][-10:] and d["digest"] == prior["report"]["前瞻"]["輸入摘要"] for d in new["前瞻"]["帳"]["base"]["days"]):
                    return no("chain_broken")
        return self.write(cur, key, new, p["p_run_id"])

    def write(self, cur, key, report, run_id):
        self.db.rev = getattr(self.db, "rev", 0) + 1
        row = json.loads(json.dumps({"run_id": run_id, "summary": key, "report": report, "created_at": P.KEEP_CREATED_AT, "ledger_rev": self.db.rev}))
        self.db.writes.append(("ui_selftest_reports", "rpc"))
        if cur:
            cur.update(row)
        else:
            self.db.nid += 1
            self.rows.append({"id": self.db.nid, **row})
        return {"status": "saved", "rev": self.db.rev}


class Q:
    def __init__(self, db, t):
        self.db, self.t, self.rows, self.mode, self.row, self.flt = db, t, list(db.src.setdefault(t, [])), "select", None, []

    def _f(self, fn):
        self.rows = [r for r in self.rows if fn(r)]
        return self

    def eq(self, k, v): return self._f(lambda r: r.get(k) == v)
    def in_(self, k, v): return self._f(lambda r: r.get(k) in v)
    def gte(self, k, v): return self._f(lambda r: str(r.get(k)) >= v)
    def lte(self, k, v): return self._f(lambda r: str(r.get(k)) <= v)
    def lt(self, k, v): return self._f(lambda r: str(r.get(k)) < v)
    def gt(self, k, v): return self._f(lambda r: str(r.get(k)) > v)
    def like(self, k, v): return self._f(lambda r: str(r.get(k)).startswith(v.rstrip("%")))

    @property
    def not_(self):
        return SimpleNamespace(like=lambda k, v: self._f(lambda r: not str(r.get(k)).startswith(v.rstrip("%"))))

    def order(self, k, desc=False):
        self.rows = sorted(self.rows, key=(lambda r: str(r.get(k))) if desc or k != "id" else (lambda r: r.get(k) or 0), reverse=desc)
        return self

    def limit(self, n):
        self.rows = self.rows[:n]
        return self

    def range(self, a, b):
        self.rows = self.rows[a:b + 1]
        return self

    def select(self, *a): return self
    def overlaps(self, *a): return self

    def insert(self, r):
        self.mode, self.row = "insert", r
        return self

    def update(self, r):
        self.mode, self.row = "update", r
        return self

    def upsert(self, r, **k):
        self.mode, self.row = "upsert", r
        return self

    def delete(self):
        self.mode = "delete"
        return self

    def execute(self):
        if self.mode != "select":
            self.db.writes.append((self.t, self.mode))
            data = self.db.src[self.t]
            if self.mode == "insert":
                self.db.nid += 1
                data.append(json.loads(json.dumps({"id": self.db.nid, **self.row})))
            elif self.mode == "update":
                for r in self.rows:
                    r.update(json.loads(json.dumps(self.row)))
            elif self.mode == "delete":
                self.db.src[self.t] = [r for r in data if r not in self.rows]
            return SimpleNamespace(data=[])
        return SimpleNamespace(data=json.loads(json.dumps(self.rows)))


def database():
    c = ctx()
    return DB(dict(system_portfolio=[bt(), bt(2, status="holding", exit_date=None, realized_pnl=None)], twse_market_snapshot=c["prices"], factor_snapshot=[],
                   news_items=[news("甲", tpe(D0, "20:00"))], premarket_brief=[dict(brief_date=D1, generated_at=tpe(D1, "05:32"), brief=dict(us_line="費半 +1%"))],
                   system_run_log=[dict(run_date=D0, stage="bt_nightly", note="[kind=run x=1] 寬度41%", created_at=tpe(D0, "22:16"))],
                   system_config=[dict(config_key="taiex_last", config_value=json.dumps(dict(date=D3, final=True, change_pct=-3))),
                                  dict(config_key="sector_map_v1", config_value=json.dumps(dict(map=c["sectors"])))]))


def test_collect_and_save_idempotent():
    db = database()
    a, b = P.collect(db, D3), P.collect(db, D3)
    assert a == b and len(a["交易"]) == 2 and a["大盤"]["漲跌%"] == -3
    x = item(a)
    assert x["美股"]["進場前"]["內容"] == "費半 +1%" and x["美股"]["決策前"] is None and x["大盤環境"] == ["22:16 bt_nightly：寬度41%"]
    assert not db.writes                                      # 蒐集只讀
    assert "事後資訊（不可當進場原因）" in P.to_markdown(a)


def test_save_private_table_only_and_overwrites():
    db = database()
    a = P.collect(db, D3)
    P.save(db, a, "run1"); P.save(db, a, "run2")                             # 同內容重跑：不重寫，保留首次執行編號
    rows = db.src["ui_selftest_reports"]
    assert len(rows) == 1 and rows[0]["summary"] == "paper_daily:" + D3 and rows[0]["report"] == a and rows[0]["run_id"] == "run1"
    assert {t for t, _ in db.writes} == {"ui_selftest_reports"}          # 不寫 system_config、不寫交易
    assert P.load_report(db, D3) == a and P.load_report(db, D2) is None
    P.save(db, {**a, "說明": "更新"}, "run3")
    assert [(r["id"], r["run_id"]) for r in db.src["ui_selftest_reports"]] == [(rows[0]["id"], "run3")]
    assert not any(w == ("system_config", m) for w in db.writes for m in ("insert", "update", "upsert", "delete"))


def test_preview_cannot_write():
    db = database()
    ro = P.ReadOnly(db)
    r = P.collect(ro, D3)
    assert len(r["交易"]) == 2
    try:
        P.save(ro, r)
    except RuntimeError:
        assert not db.writes
    else:
        raise AssertionError("唯讀預覽不得寫入")
    try:
        P.save(db, {**r, "預覽": True})
    except RuntimeError:
        assert not db.writes
        return
    raise AssertionError("預覽報告不得寫入")


def test_viewer_sees_nothing():
    class Boom:
        def __getattr__(self, k):
            raise AssertionError("唯讀不得觸發任何查詢或畫面：" + k)
    for role in ("viewer", None, ""):
        class UI:
            session_state = {"user_role": role}
            def __getattr__(self, k):
                raise AssertionError("唯讀不得看到任何元件：" + k)
        P.render(Boom(), UI())
    # 就算直接查，唯讀用的連線也讀不到報告鍵
    import dashangdao_helpers as h
    assert P.TABLE == "ui_selftest_reports" and not any(k.startswith("paper_") for k in h.VIEWER_CONFIG_KEYS)


def _app():
    import streamlit as st
    import paper_daily as P
    import test_paper_daily as T
    r = P.review(T.D3, [T.bt(select_reason="哨兵理由"), T.bt(2, status="holding", exit_date=None, realized_pnl=None)], **T.ctx(news=[T.news("哨兵新聞", T.tpe(T.D0, "20:00"))]))

    class Any(T.DB):
        def table(self, t):
            q = T.Q(self, t)
            q.eq = lambda k, v: q
            return q
    P.render(Any({P.TABLE: [{"id": 1, "summary": "paper_daily:x", "report": r}]}), st)


def test_ui_admin_vs_viewer():
    from streamlit.testing.v1 import AppTest
    for role in ("admin", "viewer", ""):
        at = AppTest.from_function(_app, default_timeout=60)
        at.session_state["user_role"] = role
        at.run()
        assert not at.exception, at.exception
        if role == "admin":
            assert not [w.value for w in at.warning if "失敗" in w.value] and len(at.dataframe) == 5 and at.metric[1].value.startswith("1（")
            assert "哨兵理由" in at.dataframe[1].value.to_string() and "哨兵新聞" in at.dataframe[1].value.to_string()
        else:
            assert len(at.main.children) == 0, role


def test_workflow_not_scheduled():
    import os
    y = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".github/workflows/paper_daily.yml"), encoding="utf-8").read()
    body = "\n".join(l for l in y.splitlines() if not l.lstrip().startswith("#"))
    assert "workflow_dispatch" in body and "schedule" not in body and "cron" not in body


if __name__ == "__main__":
    fs = [f for n, f in sorted(globals().items()) if n.startswith("test_")]
    for f in fs:
        f()
        print(f.__name__, "OK")
    print(f"✅ {len(fs)} 組通過")
    sys.exit(0)
