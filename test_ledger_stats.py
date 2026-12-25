#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ledger_stats 單一統計口徑測試。全部是合成資料，不含任何真實交易。直接執行：python3 test_ledger_stats.py"""
import inspect
import json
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
        # 網頁端改用同一口徑是 PR #33 的變更；尚未併入時只驗本模組，不比對舊函式
        if "ledger_stats" in inspect.getsource(W.is_instant_exit_artifact):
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


def test_net_is_idempotent():
    once = L.net_rows([T(1)])
    assert once[0]["realized_pnl"] == 10000 - 585
    for again in (L.net_rows(once), L.net_rows(json.loads(json.dumps(once)))):   # 重複正規化／重新匯入只扣一次
        assert again[0]["realized_pnl"] == once[0]["realized_pnl"] and again[0]["realized_roi"] == once[0]["realized_roi"]
    s = L.summarize(once)
    assert s["扣成本損益"] == 10000 - 585 and s["損益"] == 10000            # 帳面仍是原值，供對帳


def test_missing_fee_field_never_mixes_gross():
    rows = [T(1), T(2, shares=None), T(3, tt="brand_new"), T(4, tt="swing_bt", shares=None)]
    ok, missing = L.net_split(rows)
    assert [r["id"] for r in ok] == [1, 4]                                   # 已扣費者不需股數
    assert [(r["id"], r["fee_basis"]) for r in missing] == [(2, "無法扣費：缺進價或股數"), (3, "無法扣費：類別或方向不明")]
    assert [r["id"] for r in L.net_rows(rows)] == [1, 4]
    assert [r["fee_basis"] for r in ok] == ["推估扣費", "帳面已扣"]
    s = L.summarize(rows)
    assert s["扣成本損益"] is None and s["扣成本涵蓋"] == "2/4" and "缺進價或股數 1 筆" in s["扣成本缺漏"] and "類別或方向不明 1 筆" in s["扣成本缺漏"]
    assert L.summarize([T(1)])["扣成本缺漏"] == ""


def test_net_view_one_source():
    rows = [T(1, ex="2026-01-06", xp=110), T(2, ex="2026-01-07", xp=100.2, en="2026-10-13"), T(3, ex="2026-01-08", shares=None)]
    v = L.net_view(rows)
    assert (v["母體筆數"], v["涵蓋筆數"]) == (3, 2) and v["勝率%"] == 50.0      # 毛利 0.2% 扣費後是輸
    assert v["損益"] == round((10000 - 585) + (200 - 585))
    assert [x["cum_pnl"] for x in v["曲線"]] == [9415, 9030] and v["最大回撤"] == 385
    assert v["帳面損益"] == 20200 and v["平均報酬%"] == round(((10 - .585) + (.2 - .585)) / 2, 2) and "缺進價或股數 1 筆" in v["缺漏"]
    assert L.net_view([])["勝率%"] is None


def test_open_position_roi_is_net():
    assert abs(L.net_open_roi(T(1), 2.0) - (2 - .585)) < 1e-9
    assert abs(L.net_open_roi(T(1, tt="swing_bt"), 2.0) - (2 - .585)) < 1e-9   # 未平倉時帳面尚未扣任何費用
    assert L.net_open_roi(T(1, tt="brand_new"), 2.0) is None


def test_report_rows_net_first():
    keys = list(L.report_rows([T(1)])[0])
    assert keys.index("扣成本勝率%") < keys.index("帳面勝率%") and keys.index("扣成本損益") < keys.index("帳面損益")
    assert "勝率%" not in keys and "損益" not in keys                           # 不再有未標示毛淨的欄名


def test_risk_inputs_all_net():
    sys_rows = [T(1), T(2, shares=None)]
    manual = [{"symbol": "9999", "side": "long", "entry_price": 10, "exit_price": 11, "qty": 1, "realized_pnl": 900, "realized_roi": 9.0,
               "exit_date": "2026-01-09"}]                                   # 手動紀錄寫入時已扣手續費與稅
    held = [T(3, status="holding"), T(4, side="short", status="holding"), T(5, tt="brand_new", status="holding"), T(6, status="holding")]
    price = {"1003": 102.0, "1004": 98.0, "1005": 102.0}                      # 1006 沒有即時價
    d = L.risk_inputs("系統模擬倉", sys_rows, manual, held, price)
    assert [t["realized_pnl"] for t in d["trades"]] == [9415]
    assert [round(x["realized_roi"], 3) for x in d["open"]] == [round(2 - .585, 3), round(2 - .685, 3)]
    assert "缺進價或股數 1 筆" in d["note"] and "持倉 1 檔類別不明" in d["note"] and "持倉 1 檔沒有即時價" in d["note"]
    m = L.risk_inputs("我自己的手動交易", sys_rows, manual, held, price)
    assert [t["realized_pnl"] for t in m["trades"]] == [900] and m["open"] == [] and m["note"] == ""
    both = L.risk_inputs("兩者合併", sys_rows, manual, held, price)
    assert [t["realized_pnl"] for t in both["trades"]] == [9415, 900] and len(both["open"]) == 2


if __name__ == "__main__":
    fs = [f for n, f in sorted(globals().items()) if n.startswith("test_")]
    for f in fs:
        f()
        print(f.__name__, "OK")
    print(f"✅ {len(fs)} 組通過")
    sys.exit(0)
