#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ledger_stats 單一統計口徑測試。全部是合成資料，不含任何真實交易。直接執行：python3 test_ledger_stats.py"""
import sys
import ledger_stats as L


def T(i, tt="swing", side="long", ep=100.0, xp=110.0, sh=1, en="2026-01-05", ex="2026-01-06", trig="scheduler", status="closed", **k):
    sgn = 1 if side == "long" else -1
    r = dict(id=i, symbol=str(1000 + i), trade_type=tt, side=side, entry_price=ep, exit_price=xp, shares=sh, entry_date=en, exit_date=ex,
             trigger_source=trig, status=status, realized_pnl=round(sgn * (xp - ep) * sh * 1000), realized_roi=round(sgn * (xp / ep - 1) * 100, 2))
    if tt == "swing_bt":      # 正式程式：已扣 0.585%
        r["realized_roi"] = round(r["realized_roi"] - .585, 2)
        r["realized_pnl"] = round(r["realized_pnl"] - ep * sh * 1000 * .00585)
    r.update(k)
    return r


def test_classify():
    got = [L.bucket(T(1, tt, s)) for tt, s in (("swing", "long"), ("swing", "short"), ("swing_bt", "long"), ("intraday", "long"),
                                               ("intraday", "short"), ("intraday_shadow", "long"))]
    assert got == ["舊波段做多", "舊波段做空", "新波段做多", "當沖做多", "當沖做空", "當沖影子單做多"], got
    assert L.bucket({"trade_type": None, "side": "long"}) == "舊波段做多"
    assert L.bucket({"trade_type": "brand_new", "side": "long"}).startswith("未知")   # 新類別不可默默併進當沖


def test_trigger():
    assert [L.trigger(x) for x in ("scheduler", "scheduler_intraday", "bt_rule", "manual", "manual_test", None, "")] == \
        ["自動", "自動", "自動", "人工", "手動測試", "人工", "人工"]


def test_artifact_only_same_round():
    flat = dict(ep=20.0, xp=20.0)
    assert L.is_artifact(T(1, en="2026-09-29", ex="2026-09-29", **flat))
    assert L.is_artifact(T(2, en="2026-09-26", ex="2026-09-29", **flat))      # 10/5 修正前進場日記成選股日
    assert not L.is_artifact(T(3, en="2026-10-13", ex="2026-10-14", **flat))   # 隔夜持有、剛好平盤＝真實交易
    assert not L.is_artifact(T(4, tt="intraday", **flat)) and not L.is_artifact(T(5, tt="swing_bt", **flat))
    assert L.is_artifact({"entry_price": 5, "exit_price": 5, "realized_roi": 0})   # 缺日期沿用舊判定
    # 與正式共用函式同一套
    import warroom_core as W
    for r in (T(1, en="2026-09-29", ex="2026-09-29", **flat), T(3, en="2026-10-13", ex="2026-10-14", **flat)):
        assert W.is_instant_exit_artifact(r) == L.is_artifact(r)


def test_split_no_double_count():
    rows = [T(1), T(1), T(2, tt="intraday_shadow"), T(3, ep=5, xp=5, en="2026-09-01", ex="2026-09-01"), T(4, status="holding"),
            T(5, trig="manual_test"), T(6, realized_pnl=None)]
    s = L.split(rows)
    assert [r["id"] for r in s["performance"]] == [1, 5] and [r["id"] for r in s["shadow"]] == [2]
    assert [r["id"] for r in s["artifact"]] == [3] and [r["id"] for r in s["duplicate"]] == [1] and [r["id"] for r in s["invalid"]] == [6]
    assert sum(len(v) for v in s.values()) == 6           # 每筆已平倉恰好落在一格
    assert [r["id"] for r in L.split(rows, include_tests=False)["performance"]] == [1]
    # 沒有 id 欄位的舊查詢不可被誤判成重複
    a, b = T(1), T(1)
    a.pop("id"); b.pop("id")
    assert len(L.split([a, b])["performance"]) == 2


def test_fee_basis():
    assert abs(L.net_roi(T(1, tt="swing")) - (10 - .585)) < 1e-9
    assert abs(L.net_roi(T(1, tt="swing", side="short", xp=90)) - (10 - .685)) < 1e-9
    assert abs(L.net_roi(T(1, tt="intraday", xp=101)) - (1 - .435)) < 1e-9
    bt = T(1, tt="swing_bt")
    assert L.net_roi(bt) == bt["realized_roi"] and L.net_pnl(bt) == bt["realized_pnl"]     # 已含費用不可再扣一次
    assert L.net_pnl(T(1)) == 10000 - 585
    # 毛利 +0.2% 的交易，扣成本後是輸
    s = L.summarize([T(1, xp=100.2)])
    assert s["勝率%"] == 100.0 and s["扣成本勝率%"] == 0.0


def test_summary_and_curve():
    rows = [T(1, ex="2026-01-06", xp=110), T(2, ex="2026-01-06", xp=80), T(3, ex="2026-01-07", xp=100, en="2026-10-13"), T(4, ex="2026-01-08", xp=101)]
    s = L.summarize(rows)
    assert (s["筆數"], s["勝"], s["負"], s["平"]) == (4, 2, 1, 1) and s["勝率%"] == 50.0 and s["損益"] == -9000
    assert L.summarize([])["勝率%"] is None
    c, dd = L.daily_curve(rows)
    assert [x["cum_pnl"] for x in c] == [-10000, -10000, -9000] and dd == 10000    # 同日先加總，不受同日排序影響
    assert L.daily_curve(rows[::-1])[1] == dd


def test_reconcile():
    ok = [T(1), T(2, side="short"), T(3, tt="swing_bt"), T(4, tt="intraday")]
    assert not L.reconcile(ok)
    assert [x["id"] for x in L.reconcile(ok + [T(9, realized_pnl=123)])] == [9]
    assert [x["id"] for x in L.reconcile([T(8, realized_roi=-1)])] == [8]
    assert L.reconcile([T(7, exit_price=None)])[0]["原因"] == "缺價格或股數"


def test_report_rows():
    rows = [T(1), T(2, side="short", xp=90), T(3, tt="intraday_shadow"), T(4, tt="swing_bt"), T(5, trig="manual_test", tt="intraday")]
    out = L.report_rows(rows)
    assert [(r["類別"], r["觸發方式"]) for r in out] == [("舊波段做多", "自動"), ("舊波段做空", "自動"), ("新波段做多", "自動"), ("當沖做多", "手動測試"),
                                               ("當沖影子單做多（不計績效）", "自動")], out
    assert out[2]["損益口徑"] == "已扣成本" and out[0]["損益口徑"] == "未扣成本"


if __name__ == "__main__":
    fs = [f for n, f in sorted(globals().items()) if n.startswith("test_")]
    for f in fs:
        f()
        print(f.__name__, "OK")
    print(f"✅ {len(fs)} 組通過")
    sys.exit(0)
