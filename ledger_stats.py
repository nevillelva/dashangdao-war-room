# -*- coding: utf-8 -*-
"""模擬倉（system_portfolio）單一統計口徑——純函式，不連網、不依賴 streamlit／supabase。

只供「顯示與統計」使用；熔斷（risk_gate／risk_budget）、偏離監控（strategy_monitor）等會回饋決策的統計刻意不改用本模組。

口徑
  · 績效母體＝已平倉，排除 ①影子單 ②同輪進場即出場的假單 ③同一 id 重複列 ④缺損益的列（另列，不當 0）。
  · 類別＝trade_type × side；不認得的 trade_type 標「未知」，不併進任何類別。
  · 費用：正式程式只有 swing_bt 寫入時已扣 0.585%；swing／intraday 是未扣成本的毛額。
    績效主欄一律用扣成本值（推估比例與各規則回測同一組常數；不含最低手續費 20 元、券商折讓與實際借券費率），帳面值只供對帳。
    扣過的列帶 fee_basis 標記，重複正規化或重新匯入只扣一次；算不出扣費的列不進扣成本合計，另列筆數與原因。
  · 平盤（報酬 0）不算勝，計入筆數。
"""
from math import isfinite

SHADOW = "intraday_shadow"
KIND = {"swing": "舊波段", "swing_bt": "新波段", "intraday": "當沖", SHADOW: "當沖影子單"}
ORDER = [k + s for k in ("舊波段", "新波段", "當沖", "當沖影子單") for s in ("做多", "做空")]
FEE_INCLUDED = frozenset({"swing_bt"})
# 來回成本（%）：與 backtest_rules.COST_ROUND_TRIP、backtest_sector.SHORT_EXTRA_COST、intraday_rules.DT_COST 一致
COST_PCT = {("swing", "long"): .585, ("swing", "short"): .685, ("swing_bt", "long"): .585, ("swing_bt", "short"): .685,
            ("intraday", "long"): .435, ("intraday", "short"): .435, (SHADOW, "long"): .435, (SHADOW, "short"): .435}
ARTIFACT_FIXED_ON = "2026-10-05"     # 尾盤同輪進出場缺陷修正日；之後同價但隔夜的單是真實平盤


def num(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if isfinite(v) else None


def kind(r):
    return r.get("trade_type") or "swing"


def side_zh(r):
    return {"long": "做多", "short": "做空"}.get(r.get("side"), "方向不明")


def bucket(r):
    return KIND.get(kind(r), f"未知類別({kind(r)})") + side_zh(r)


def trigger(source):
    s = str(source or "")
    if s == "manual_test":
        return "手動測試"
    return "自動" if s.startswith("scheduler") or s == "bt_rule" else "人工"


def source_label(r):
    return {"自動": "🤖排程", "手動測試": "🧪手動測試"}.get(trigger(r.get("trigger_source")), "🧪手動")


def is_artifact(r):
    """舊版尾盤「同一輪剛進場就出場」假單：波段、進出同價、報酬 0，且同日或在缺陷修正日前出場。"""
    if kind(r) != "swing":
        return False
    e, x, roi = num(r.get("entry_price")), num(r.get("exit_price")), num(r.get("realized_roi") or 0)
    if e is None or x is None or roi is None or e != x or abs(roi) >= 1e-9:
        return False
    a, b = str(r.get("entry_date") or "")[:10], str(r.get("exit_date") or "")[:10]
    return not a or not b or a == b or b < ARTIFACT_FIXED_ON


def split(rows, include_tests=True):
    """把已平倉列分到互斥的格子。status 欄位不在查詢內時視為呼叫端已篩過。"""
    out = {k: [] for k in ("performance", "shadow", "artifact", "duplicate", "invalid", "test")}
    seen = set()
    for r in rows or []:
        if r.get("status", "closed") != "closed":
            continue
        if r.get("id") is not None:
            if r["id"] in seen:
                out["duplicate"].append(r)
                continue
            seen.add(r["id"])
        if num(r.get("realized_pnl")) is None or num(r.get("realized_roi")) is None:
            k = "invalid"
        elif is_artifact(r):
            k = "artifact"
        elif kind(r) == SHADOW:
            k = "shadow"
        elif not include_tests and trigger(r.get("trigger_source")) == "手動測試":
            k = "test"
        else:
            k = "performance"
        out[k].append(r)
    if include_tests:
        out.pop("test")
    return out


def performance_rows(rows):
    return split(rows)["performance"]


ESTIMATED, BOOKED = "推估扣費", "帳面已扣"
NETTED = frozenset({ESTIMATED, BOOKED})      # net_rows 寫出的標記：這一列的 realized_* 已是淨值


def cost_pct(r):
    """尚未計入 realized_* 的推估成本（%）；已含費用者為 0，未知類別為 None。"""
    if r.get("fee_basis") in NETTED or kind(r) in FEE_INCLUDED:
        return 0.0
    return COST_PCT.get((kind(r), r.get("side")))


def net_roi(r):
    v, c = num(r.get("realized_roi")), cost_pct(r)
    return None if v is None or c is None else v - c


def net_pnl(r):
    v, c = num(r.get("realized_pnl")), cost_pct(r)
    if v is None or c is None:
        return None
    if c == 0:
        return v
    e, s = num(r.get("entry_price")), num(r.get("shares"))
    return None if e is None or s is None else v - e * s * 1000 * c / 100


def _fee_problem(r):
    if cost_pct(r) is None:
        return "類別或方向不明"
    if net_pnl(r) is None or net_roi(r) is None:
        return "缺進價或股數" if num(r.get("realized_pnl")) is not None and num(r.get("realized_roi")) is not None else "缺帳面損益"
    return ""


def net_split(rows):
    """回傳 (淨值列, 算不出扣費的列)。淨值列保留 book_pnl／book_roi 供對帳；後者維持原值並標明原因。"""
    ok, missing = [], []
    for r in rows or []:
        why = _fee_problem(r)
        if why:
            missing.append({**r, "fee_basis": "無法扣費：" + why})
            continue
        basis = r["fee_basis"] if r.get("fee_basis") in NETTED else BOOKED if kind(r) in FEE_INCLUDED else ESTIMATED
        ok.append({**r, "realized_pnl": net_pnl(r), "realized_roi": net_roi(r), "fee_basis": basis,
                   "book_pnl": book_pnl(r), "book_roi": book_roi(r)})
    return ok, missing


def net_rows(rows):
    """只回傳算得出扣成本值的列；缺費用欄位的列不混入（需要知道缺幾筆用 net_split）。"""
    return net_split(rows)[0]


def book_pnl(r):
    return num(r.get("book_pnl") if r.get("fee_basis") in NETTED else r.get("realized_pnl"))


def book_roi(r):
    return num(r.get("book_roi") if r.get("fee_basis") in NETTED else r.get("realized_roi"))


def net_open_roi(r, gross_roi):
    """未平倉浮動報酬扣估計來回成本（帳面尚未扣任何費用，含 swing_bt）。類別不明回 None。"""
    c = COST_PCT.get((kind(r), r.get("side")))
    return None if c is None or num(gross_roi) is None else num(gross_roi) - c


def missing_note(missing):
    n = {}
    for r in missing:
        why = r["fee_basis"].split("：", 1)[-1]
        n[why] = n.get(why, 0) + 1
    return "、".join(f"{k} {v} 筆" for k, v in sorted(n.items()))


def risk_inputs(source, system_closed, manual_closed, holdings, price_by_symbol):
    """風報比／回撤的輸入一律是淨值：系統列扣估計成本；手動紀錄寫入時已扣；持倉浮動損益也扣估計來回成本。"""
    manual_only = source == "我自己的手動交易"
    netted, missing = net_split(system_closed)
    trades = [] if manual_only else list(netted)
    if source != "系統模擬倉":
        trades += list(manual_closed or [])
    opened, unknown, unpriced = [], 0, 0
    for h in [] if manual_only else holdings or []:
        e, now = num(h.get("entry_price")), num((price_by_symbol or {}).get(str(h.get("symbol", ""))))
        if not e or e <= 0 or not now:
            unpriced += 1
            continue
        roi = net_open_roi(h, (now - e) / e * 100 * (-1 if h.get("side") == "short" else 1))
        if roi is None:
            unknown += 1
            continue
        opened.append({"realized_roi": roi})
    notes = [] if manual_only else ([f"已平倉未納入：{missing_note(missing)}"] if missing else []) + \
        ([f"持倉 {unknown} 檔類別不明未納入"] if unknown else []) + ([f"持倉 {unpriced} 檔沒有即時價未納入"] if unpriced else [])
    return {"trades": trades, "open": opened, "note": "；".join(notes)}


def net_view(rows):
    """工作台／體檢用：勝率、淨損益、回撤都取自同一批算得出扣費的已平倉列。rows 應先經 split()。"""
    ok, missing = net_split(rows)
    p = [r["realized_pnl"] for r in ok]
    win, loss = [x for x in p if x > 0], [x for x in p if x < 0]
    curve, dd = daily_curve(ok)
    book = [book_pnl(r) for r in rows or []]
    return {"母體筆數": len(rows or []), "涵蓋筆數": len(ok), "缺漏": missing_note(missing), "列": ok,
            "勝率%": _r(len(win) / len(ok) * 100) if ok else None, "損益": round(sum(p)) if ok else None,
            "平均報酬%": _r(_mean([r["realized_roi"] for r in ok])),
            "獲利因子": _r(sum(win) / -sum(loss)) if loss else None, "曲線": curve, "最大回撤": round(dd),
            "帳面損益": round(sum(x for x in book if x is not None))}


def _mean(v):
    return sum(v) / len(v) if v else None


def _r(v, n=2):
    return None if v is None else round(v, n)


def summarize(rows):
    """rows 應先經 split()。「勝率%／損益」是帳面值；「扣成本*」任一列算不出就回 None（不以部分加總冒充），並註明涵蓋筆數與原因。"""
    p = [book_pnl(r) for r in rows]
    roi = [book_roi(r) for r in rows]
    if any(x is None for x in p + roi):
        raise ValueError("含缺損益的列，請先用 split() 排除")
    n, win, loss = len(p), [x for x in p if x > 0], [x for x in p if x < 0]
    netted, missing = net_split(rows)
    np_, nr = [r["realized_pnl"] for r in netted], [r["realized_roi"] for r in netted]
    ok = n and not missing
    return {"筆數": n, "勝": len(win), "負": len(loss), "平": n - len(win) - len(loss), "勝率%": _r(len(win) / n * 100) if n else None,
            "平均報酬%": _r(_mean(roi)), "損益": round(sum(p)), "平均獲利": _r(_mean(win), 0), "平均虧損": _r(_mean(loss), 0),
            "獲利因子": _r(sum(win) / -sum(loss)) if loss else None,
            "扣成本勝率%": _r(sum(x > 0 for x in nr) / n * 100) if ok else None, "扣成本平均報酬%": _r(_mean(nr)) if ok else None,
            "扣成本損益": round(sum(np_)) if ok else None,
            "扣成本涵蓋": f"{len(netted)}/{n}", "扣成本缺漏": missing_note(missing)}


def fee_label(rows):
    """帳面值的口徑。"""
    s = {kind(r) in FEE_INCLUDED for r in rows}
    return "—" if not s else "混合" if len(s) > 1 else "已扣成本" if True in s else "未扣成本"


def by_bucket(rows):
    g = {}
    for r in rows:
        g.setdefault(bucket(r), []).append(r)
    return {k: g[k] for k in sorted(g, key=lambda k: (ORDER.index(k) if k in ORDER else 99, k))}


def report_rows(rows):
    """勝率報表列：類別（含多空）× 觸發方式；影子單列在最後並註明不計績效。"""
    s, out = split(rows), []
    for part, note in ((s["performance"], ""), (s["shadow"], "（不計績效）")):
        for b, xs in by_bucket(part).items():
            for t in ("自動", "人工", "手動測試"):
                ys = [r for r in xs if trigger(r.get("trigger_source")) == t]
                if ys:
                    m = summarize(ys)
                    out.append(report_row(b + note, t, m, fee_label(ys)))
    return out


def report_row(label, trig, m, book_basis):
    """勝率報表單列：扣成本欄在前，帳面欄在後供對帳。"""
    return {"類別": label, "觸發方式": trig, "筆數": m["筆數"], "扣成本涵蓋": m["扣成本涵蓋"],
            "扣成本勝率%": m["扣成本勝率%"], "扣成本平均報酬%": m["扣成本平均報酬%"], "扣成本損益": m["扣成本損益"],
            "帳面勝率%": m["勝率%"], "帳面平均報酬%": m["平均報酬%"], "帳面損益": m["損益"], "損益口徑": book_basis,
            "缺漏原因": m["扣成本缺漏"]}


def daily_curve(rows):
    """依出場日先加總再累積，回傳 (曲線, 最大回撤金額)。逐筆累積會讓同日回撤隨排序改變。"""
    d = {}
    for r in rows:
        v = num(r.get("realized_pnl"))
        day = str(r.get("exit_date") or r.get("entry_date") or "")[:10]
        if v is not None:
            x = d.setdefault(day, [0.0, 0])
            x[0] += v
            x[1] += 1
    cum = peak = dd = 0.0
    out = []
    for day in sorted(d):
        cum += d[day][0]
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
        out.append({"date": day, "pnl": d[day][0], "n": d[day][1], "cum_pnl": cum})
    return out, dd


def reconcile(rows, pnl_tol=60.0, roi_tol=.05):
    """帳面損益與 (進價, 出價, 股數, 方向, 費用口徑) 是否一致；回傳不一致的列。
    容差涵蓋出場價四捨五入到 0.01 元與小數張數（swing_bt 每筆約 10 萬元）。"""
    bad = []
    for r in rows or []:
        e, x, s, p, q = (num(r.get(k)) for k in ("entry_price", "exit_price", "shares", "realized_pnl", "realized_roi"))
        if None in (e, x, s, p, q) or e <= 0 or s <= 0:
            bad.append({"id": r.get("id"), "原因": "缺價格或股數"})
            continue
        sg = 1 if r.get("side") == "long" else -1
        fee = COST_PCT[("swing_bt", r.get("side") or "long")] if kind(r) in FEE_INCLUDED else 0.0
        ep, eq = sg * (x - e) * s * 1000 - e * s * 10 * fee, sg * (x / e - 1) * 100 - fee
        if abs(ep - p) > pnl_tol or abs(eq - q) > roi_tol or (p > 0) != (q > 0) and abs(p) > 1:
            bad.append({"id": r.get("id"), "原因": "損益不一致", "帳面損益": p, "重算損益": round(ep, 1), "帳面報酬%": q, "重算報酬%": round(eq, 3)})
    return bad
