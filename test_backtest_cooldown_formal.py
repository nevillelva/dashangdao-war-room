"""B-2 第一階段：獨立冷卻判定模組 backtest_cooldown_formal 的單元測試（純離線、純合成資料，不連資料庫、不連網）。

對照基準：正式 risk_gate.eval_cooldown ＋ FakeSB（模擬資料庫，非真實正式資料庫）。
既有 20 交易日判定：真實 backtest_winrate_tuning.apply_cooldown ＋合成交易日曆（週一至五扣除人工假期，非實際休市表）。
python3 test_backtest_cooldown_formal.py
環境變數 WR_COOLDOWN_TABLE_DIR 有設定時，把『新舊判定逐筆對照』寫成 CSV／Markdown（每列都來自實際執行）。
"""
import ast
import copy
import csv
import datetime as dt
import inspect
import os
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

import risk_gate as rg
import bt_strategy as bs
import backtest_winrate_tuning as bw
import backtest_cooldown_formal as cf

TT = bs.TRADE_TYPE
FAIL = []
N_CHECK = 0
TABLE = []
IDS = set()


def check(name, cond, extra=""):
    global N_CHECK
    N_CHECK += 1
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  <<{extra}>>"))
    if not cond:
        FAIL.append(name)


# ---------------------------------------------------------------- 合成交易日曆（假設）
HOL = {"2026-01-01", "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20", "2026-04-03", "2026-04-06"}
TD = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2025-01-01", "2027-12-31") if d.strftime("%Y-%m-%d") not in HOL]
TDX = {d: i for i, d in enumerate(TD)}


def D(s):
    return dt.date.fromisoformat(s)


def is_iso(s):
    try:
        return isinstance(s, str) and len(s) >= 10 and dt.date.fromisoformat(s[:10]) is not None and s[4] == "-"
    except ValueError:
        return False


def plus(s, n):
    return (D(s) + dt.timedelta(days=n)).isoformat()


def td_gap(a, b):
    return TDX[b] - TDX[a] if a in TDX and b in TDX else None


def td20(prior_dates, cur):
    """既有回測口徑：apply_cooldown（索引間距 ≥20 保留）。無法放進合成交易日曆者回傳不可比較。"""
    if not isinstance(cur, str) or cur not in TDX:
        return "不可比較（訊號日不是合成交易日曆的交易日）"
    pos = []
    for d in prior_dates:
        if d not in TDX:
            return "不可比較（紀錄日不是合成交易日曆的交易日）"
        if d == cur:
            return "不可比較（紀錄日與訊號日同一天）"
        pos.append(TDX[d])
    if not pos:
        return "放行"
    arr = np.array(sorted(set(pos + [TDX[cur]])), dtype=int)
    kept = {int(x) for x in bw.apply_cooldown(arr)}
    return "放行" if TDX[cur] in kept else "擋"


# ---------------------------------------------------------------- FakeSB（模擬資料庫行為，非真實正式資料庫）
class _Res:
    def __init__(self, data):
        self.data = data


class FakeSB:
    """模擬假設：eq 為相等；gte 對 NULL 為假；非字串日期視為資料庫拒絕（拋 TypeError）；字串以字典序比較。"""

    def __init__(self, rows, force=None, use_force=False):
        self.rows, self.force, self.use_force = rows, force, use_force

    def table(self, name):
        assert name == "system_portfolio"
        return _Q(self)


class _Q:
    def __init__(self, sb):
        self.sb, self.f = sb, []

    def select(self, *a):
        return self

    def eq(self, c, v):
        self.f.append(("eq", c, v))
        return self

    def gte(self, c, v):
        self.f.append(("gte", c, v))
        return self

    def execute(self):
        if self.sb.use_force:
            return _Res(self.sb.force)
        out = []
        for r in self.sb.rows:
            ok = True
            for op, c, v in self.f:
                x = r.get(c)
                if op == "eq":
                    ok = ok and x == v
                elif x is None:
                    ok = False
                elif not isinstance(x, str):
                    raise TypeError("invalid input syntax for type date")
                else:
                    ok = ok and x >= v
            if ok:
                out.append(r)
        return _Res(out)


def R(sym, entry, status="holding", typ=TT, tag=None):
    return {"symbol": sym, "entry_date": entry, "trade_type": typ, "status": status, "strategy_tag": tag}


def formal_verdict(rows, asof, typ, days=20, force=None, use_force=False):
    gate, recent = rg.eval_cooldown(FakeSB(rows, force, use_force), {"cooldown_days": days}, asof, typ)
    if gate["status"] != "ok":
        return "unknown", gate.get("reason_code")
    return recent, None


ZH = {"block": "擋", "release": "放行", "incomparable": "不可比較", "unknown": "無法判定(unknown)", "N/A": "不適用"}


def consistency(fv, mv):
    if fv == "N/A":
        return "不適用"
    if mv == "incomparable":
        return "一致（皆無法判定）" if fv == "unknown" else "不可比較"
    if fv == "unknown":
        return "不可比較"
    return "一致" if fv == mv else "不一致"


def run_case(cid, rows, sym, asof, typ=TT, days=20, expect="comparable", strat="-", note="", frows=None,
             td_prior="auto", formal="auto"):
    """expect：comparable＝模組與正式必須一致；both_unknown＝兩邊都無法判定；incomparable＝模組須標不可比較；na＝正式端不適用。"""
    assert cid not in IDS, f"Case ID 重複：{cid}"
    IDS.add(cid)
    before = copy.deepcopy(rows)
    asof_f = D(asof) if is_iso(asof) and len(asof) == 10 else asof
    if formal == "na":
        fv, fcode = "N/A", None
    else:
        rec, fcode = formal_verdict(frows if frows is not None else rows, asof_f, typ, days)
        fv = "unknown" if rec == "unknown" else ("block" if sym in rec else "release")
    res = cf.evaluate_cooldown(rows, asof, typ, days)
    mv = cf.verdict(res, sym)
    check(f"{cid} 輸入資料未被修改", rows == before)
    cons = consistency(fv, mv)
    if expect == "replay":      # 正式查詢無上界：含未來列時兩邊必然不同，屬時點規則差異，不算正式一致性比較
        check(f"{cid} 重播時點差異：正式端把未來列計入、模組排除（兩者必須不同）", fv != mv and "unknown" != fv, (fv, mv))
        cons = "不可比較（重播時點差異）"
        expect = "replay_done"
    want = {"comparable": "一致", "both_unknown": "一致（皆無法判定）", "incomparable": "不可比較", "na": "不適用",
            "replay_done": "不可比較（重播時點差異）"}[expect]
    check(f"{cid} 與正式端判定關係＝{want}", cons == want, (fv, mv, cons))
    mine = [r for r in rows if isinstance(r, dict) and r.get("symbol") == sym] if isinstance(rows, list) else []
    ents = [r.get("entry_date") or r.get("signal_date") for r in mine]
    ents_s = [e for e in ents if isinstance(e, str)]
    prior = ents_s if td_prior == "auto" else td_prior
    if td_prior == "NA":
        t20 = "不可比較（紀錄日期無法解讀）"
    elif is_iso(asof) and prior is not None:
        t20 = td20([p for p in prior if p < asof], asof)
    else:
        t20 = "不可比較（無日期字串）"
    gaps = [(D(asof) - D(e[:10])).days for e in ents_s if is_iso(asof) and is_iso(e) and e[:10] <= asof]
    t20_zh = t20
    reason = []
    if note:
        reason.append(note)
    if t20 in ("擋", "放行") and mv in ("block", "release") and ZH[mv] != t20:
        tg = td_gap(max([p for p in prior if p < asof]), asof) if prior and [p for p in prior if p < asof] else None
        reason.append(f"20交易日口徑與{res.window_days}日曆日口徑不同（日曆日{min(gaps) if gaps else '-'}、交易日{tg}）")
    if cons == "不可比較" and not note:
        reason.append("模組標示不可比較：" + ",".join(res.global_reasons or [c for _, c in res.symbol_reasons]))
    TABLE.append({
        "Case ID": cid, "股票代號": sym, "交易類型": typ, "策略": strat, "訊號日期": str(asof),
        "交易紀錄日期": "、".join(str(e) for e in ents) or "-", "交易狀態": "、".join(str(r.get("status")) for r in mine) or "-",
        "日曆日間距": min(gaps) if gaps else "-", "既有20交易日判定": t20_zh,
        "正式端判定": ZH[fv] + (f"({fcode})" if fcode else ""), "新增模組判定": ZH[mv],
        "是否一致": cons, "差異原因": "；".join(reason) or "無",
    })
    return fv, mv, res


# ================================================================ 1. 參數
check("DEFAULT_COOLDOWN_DAYS＝20", cf.DEFAULT_COOLDOWN_DAYS == 20)
check("預設換算 20×3//2+2＝32 日曆日", cf.cooldown_window_days() == 20 * 3 // 2 + 2 == 32)


def formal_window(days):
    """從正式 eval_cooldown 的實際行為探測視窗：最大仍被擋的日曆日間距。"""
    asof = "2026-06-30"
    best = None
    for g in range(0, 200):
        rec, _ = formal_verdict([R("2330", plus(asof, -g))], D(asof), TT, days)
        if rec != "unknown" and "2330" in rec:
            best = g
    return best


for days in (1, 2, 5, 10, 20, 30, 40, 60):
    check(f"自訂 cooldown_days={days}：模組視窗＝正式端實測視窗＝公式", cf.cooldown_window_days(days) == formal_window(days) == days * 3 // 2 + 2,
          (cf.cooldown_window_days(days), formal_window(days)))
for bad in (0, -1, True, False, 1.5, "20", None, [], -3):
    try:
        cf.cooldown_window_days(bad)
        raised = False
    except ValueError:
        raised = True
    check(f"cooldown_window_days 拒絕非法值 {bad!r}", raised)
    run_case(f"PARAM-BAD-{type(bad).__name__}-{str(bad)[:6]}", [R("2330", "2026-03-05")], "2330", "2026-04-02", days=bad,
             expect="both_unknown", note="非法 cooldown_days：正式端 CONFIG_INVALID（unknown），模組不可比較")
for days in (1, 10, 30):
    w = days * 3 // 2 + 2
    asof = "2026-06-30"
    run_case(f"PARAM-{days}-W", [R("2330", plus(asof, -w))], "2330", asof, days=days, expect="comparable", note=f"自訂 cooldown_days={days}，視窗{w}日，邊界日仍擋")
    run_case(f"PARAM-{days}-W1", [R("2330", plus(asof, -(w + 1)))], "2330", asof, days=days, expect="comparable", note=f"自訂 cooldown_days={days}，視窗外一日解除")

# ================================================================ 2. 日曆日間距（GPT 指定日期）與交易日間距對照
for cid, prior, sig, g in (("GAP-28", "2026-03-05", "2026-04-02", 28), ("GAP-31", "2026-02-27", "2026-03-30", 31),
                           ("GAP-32", "2026-02-26", "2026-03-30", 32), ("GAP-33", "2026-03-06", "2026-04-08", 33)):
    check(f"{cid} 實際日曆日間距＝{g}", (D(sig) - D(prior)).days == g)
    fv, mv, _ = run_case(cid, [R("2330", prior, "holding", tag=bs.RULE_PULLBACK)], "2330", sig, strat="爆量回檔")
    check(f"{cid} 判定（由 20×3//2+2 獨立推得）", mv == ("block" if g <= 20 * 3 // 2 + 2 else "release"), mv)
base = "2026-03-02"
for g in (19, 20, 21):
    sig = TD[TDX[base] + g]
    check(f"IDX-{g} 交易日間距＝{g}", td_gap(base, sig) == g)
    run_case(f"IDX-{g}", [R("2330", base, "holding", tag=bs.RULE_PULLBACK)], "2330", sig, strat="爆量回檔",
             note=f"交易日間距{g}（日曆{(D(sig)-D(base)).days}日）")
check("IDX 差異對照：交易日20、21 回測放行而正式／模組仍擋",
      td20([base], TD[TDX[base] + 20]) == "放行" and cf.check_symbol([R("2330", base)], "2330", TD[TDX[base] + 20], TT) == "block")

# ================================================================ 3. 日曆邊界
run_case("CAL-WEEKEND", [R("2330", "2026-03-06")], "2330", "2026-03-09", note="跨週末（週五→週一）")
run_case("CAL-MONTH-32", [R("2330", "2026-01-30")], "2330", "2026-03-03", note="跨月（1/30→3/3 共32日）")
run_case("CAL-MONTH-33", [R("2330", "2026-01-29")], "2330", "2026-03-03", note="跨月（1/29→3/3 共33日）")
run_case("CAL-YEAR-30", [R("2330", "2025-12-31")], "2330", "2026-01-30", note="跨年（30日）")
run_case("CAL-YEAR-33", [R("2330", "2025-12-31")], "2330", "2026-02-02", note="跨年（33日）")
run_case("CAL-HOLIDAYS", [R("2330", "2026-02-13")], "2330", "2026-02-23", note="連續假期（2/16–2/20 合成）")
run_case("CAL-LEAP-FREE", [R("2330", "2028-02-01")], "2330", "2028-03-04", note="閏年 2/29 後（32日）", td_prior=None)

# ================================================================ 4. 同股／跨策略／他股／他 trade_type
run_case("SAME-STRAT", [R("2330", "2026-03-20", tag=bs.RULE_PULLBACK)], "2330", "2026-04-08", strat="爆量回檔（前筆同策略）")
run_case("CROSS-STRAT", [R("2330", "2026-03-20", tag=bs.RULE_REVENUE)], "2330", "2026-04-08", strat="爆量回檔（前筆營收動能）",
         note="同 trade_type、同股不同策略不得規避冷卻")
run_case("OTHER-SYMBOL-SELF", [R("2317", "2026-03-20")], "2317", "2026-04-08")
run_case("OTHER-SYMBOL", [R("2317", "2026-03-20")], "2330", "2026-04-08", note="他股紀錄不影響")
run_case("OTHER-TYPE", [R("2330", "2026-03-20", typ="other_type")], "2330", "2026-04-08",
         note="不同 trade_type 不互相影響；既有回測無 trade_type 概念")
run_case("MIXED-TYPES", [R("2330", "2026-03-20", typ="other_type"), R("2330", "2026-03-25", typ=TT)], "2330", "2026-04-08",
         note="同股兩種 trade_type，只有同型別紀錄計入")

# ================================================================ 5. 狀態：pending／holding／closed／cancelled／不存在／名額不足
for st in ("pending", "holding", "closed", "cancelled"):
    run_case(f"STATUS-{st}", [R("2330", "2026-03-20", st)], "2330", "2026-04-08", note=f"留存的 {st} 紀錄於期限內仍計入")
run_case("STATUS-CANCEL-GONE", [], "2330", "2026-04-08", note="取消且紀錄不存在→不占冷卻")
run_case("SLOT-NO-RECORD", [], "2330", "2026-04-13", td_prior=["2026-04-08"],
         note="前一訊號未取得名額、未建立紀錄：正式端與模組不占冷卻；既有回測仍把該訊號計入")

# 同股多筆歷史交易
run_case("HIST-OLD-ONLY", [R("2330", "2026-01-05", "closed"), R("2330", "2026-02-10", "closed")], "2330", "2026-04-08", note="只有視窗外歷史")
run_case("HIST-ONE-IN", [R("2330", "2026-01-05", "closed"), R("2330", "2026-02-10", "closed"), R("2330", "2026-03-20", "closed")],
         "2330", "2026-04-08", note="多筆歷史，只有最近一筆在視窗內")
run_case("HIST-EDGE", [R("2330", "2026-03-06", "closed"), R("2330", "2026-03-05", "closed")], "2330", "2026-04-07",
         note="多筆歷史：第32日（3/6）仍擋、第33日（3/5）已解除")

# ================================================================ 6. 判定當時可見：未來紀錄、生命週期
run_case("FUTURE-ROW", [R("2330", "2026-04-13", "holding")], "2330", "2026-04-08", expect="replay", td_prior=[],
         note="輸入含判定日之後的列：正式查詢無上界，未設計用於重播；新模組排除未來列（以時點規則為準）",
         formal="auto")
res_f = cf.evaluate_cooldown([R("2330", "2026-04-13")], "2026-04-08", TT)
check("FUTURE-ROW：未來列被排除並計數", res_f.excluded_future == 1 and cf.verdict(res_f, "2330") == "release", res_f)


def snap(kind, sym, sig, fill, cancel, retained, asof):
    """測試端獨立重建『判定當時資料表會看到的列』（不使用被測模組）。"""
    if asof < sig:
        return []
    if kind == "fill":
        return [R(sym, fill if asof >= fill else sig, "holding" if asof >= fill else "pending")]
    if asof >= cancel and not retained:
        return []
    return [R(sym, sig, "cancelled" if asof >= cancel else "pending")]


SCEN = [
    ("LIFE-PENDING", "fill", dict(status="pending"), None),
    ("LIFE-FILL-HOLDING", "fill", dict(status="holding", fill_date="2026-03-06"), None),
    ("LIFE-FILL-CLOSED", "fill", dict(status="closed", fill_date="2026-03-06", closed_date="2026-03-20"), None),
    ("LIFE-CANCEL-KEPT", "cancel", dict(status="cancelled", cancel_date="2026-03-10", retained=True), True),
    ("LIFE-CANCEL-GONE", "cancel", dict(status="cancelled", cancel_date="2026-03-10", retained=False), False),
]
SIG0 = "2026-03-05"
for cid, kind, extra, retained in SCEN:
    rec = {"symbol": "2330", "trade_type": TT, "signal_date": SIG0, **extra}
    fill = extra.get("fill_date", "2099-01-01")
    cancel = extra.get("cancel_date", "2099-01-01")
    bad, blocks, total = [], 0, 0
    for off in range(-4, 50):
        a = plus(SIG0, off)
        want_rec, _ = formal_verdict(snap(kind if extra["status"] != "pending" else "fill", "2330", SIG0, fill, cancel, retained, a),
                                     D(a), TT)
        fv = "block" if "2330" in want_rec else "release"
        mv = cf.check_symbol([rec], "2330", a, TT)
        total += 1
        blocks += mv == "block"
        if fv != mv:
            bad.append((a, fv, mv))
    check(f"{cid}：{total} 個判定日逐日與正式端（測試端重建的當時資料列）一致", not bad, bad[:3])
    check(f"{cid}：此情境同時有擋與放行日（非空轉）", 0 < blocks < total, blocks)
    IDS.add(cid)
    TABLE.append({"Case ID": cid, "股票代號": "2330", "交易類型": TT, "策略": "-", "訊號日期": f"{plus(SIG0,-4)}～{plus(SIG0,49)}（逐日）",
                  "交易紀錄日期": f"訊號{SIG0}" + (f"→成交{extra['fill_date']}" if "fill_date" in extra else "") + (f"→取消{extra['cancel_date']}" if "cancel_date" in extra else ""),
                  "交易狀態": extra["status"] + ("（保留）" if retained is True else "（已不存在）" if retained is False else ""),
                  "日曆日間距": "-4～49", "既有20交易日判定": "不可比較（回測無生命週期狀態）", "正式端判定": f"逐日判定，擋 {blocks}／{total} 日",
                  "新增模組判定": f"逐日判定，不一致 {len(bad)} 日", "是否一致": "一致" if not bad else "不一致", "差異原因": "無"})
# 不得使用判定後才知道的狀態：成交日改成其他日期，判定日在成交日之前結果不變
for fill_alt in ("2026-03-07", "2026-04-20", "2027-01-01"):
    a = "2026-03-06"            # 判定日早於 fill_alt，且 fill_alt 皆晚於判定日
    v_ref = cf.check_symbol([{"symbol": "2330", "trade_type": TT, "signal_date": SIG0, "status": "pending"}], "2330", a, TT)
    v_alt = cf.check_symbol([{"symbol": "2330", "trade_type": TT, "signal_date": SIG0, "status": "holding", "fill_date": fill_alt}], "2330", a, TT)
    check(f"未來成交日 {fill_alt} 不影響較早判定日 {a}", v_ref == v_alt == "block", (v_ref, v_alt))
# pending→holding 邊界（entry_date 改寫）：訊號日 3/5、成交 3/6
life = {"symbol": "2330", "trade_type": TT, "signal_date": SIG0, "status": "holding", "fill_date": "2026-03-06"}
run_case("PEND-FILL-D32", [life], "2330", "2026-04-07", frows=[R("2330", "2026-03-06", "holding")],
         note="成交後 entry_date 改為成交日：距成交日32日仍擋（距訊號日33日）", td_prior=[SIG0])
run_case("PEND-FILL-D33", [life], "2330", "2026-04-08", frows=[R("2330", "2026-03-06", "holding")],
         note="距成交日33日解除", td_prior=[SIG0])
run_case("PEND-BEFORE-FILL", [{**life, "fill_date": "2026-04-30"}], "2330", "2026-04-07", frows=[R("2330", SIG0, "pending")],
         note="判定日成交尚未發生：以訊號日為 entry_date（距訊號日33日→已解除）；成交日 4/30 屬未來狀態不得使用", td_prior=[SIG0])

# ================================================================ 7. 資料缺漏／錯誤型別／格式／例外
run_case("INV-EMPTY-LIST", [], "2330", "2026-04-08", note="空 list：合法，沒有近期紀錄")
for nm, empty in (("TUPLE", ()), ("SET", set()), ("GEN", (x for x in []))):
    check(f"INV-EMPTY-{nm}：空集合型別皆可判定放行", cf.check_symbol(empty, "2330", "2026-04-08", TT) == "release")
check("INV-NONE：records=None→不可比較（不假設放行）", cf.check_symbol(None, "2330", "2026-04-08", TT) == "incomparable")
TABLE.append({"Case ID": "INV-NONE", "股票代號": "2330", "交易類型": TT, "策略": "-", "訊號日期": "2026-04-08", "交易紀錄日期": "None",
              "交易狀態": "-", "日曆日間距": "-", "既有20交易日判定": "不可比較", "正式端判定": "無法判定(unknown)（data=None）",
              "新增模組判定": ZH[cf.check_symbol(None, "2330", "2026-04-08", TT)], "是否一致": "一致（皆無法判定）", "差異原因": "None 不能證明近期沒有進場"})
IDS.add("INV-NONE")
rec_n, code_n = formal_verdict([], D("2026-04-08"), TT, force=None, use_force=True)
check("INV-NONE：正式端 data=None 同為 unknown（COOLDOWN_DATA_INVALID）", rec_n == "unknown" and code_n == "COOLDOWN_DATA_INVALID", (rec_n, code_n))
run_case("INV-DATE-NULL", [R("2330", None)], "2330", "2026-04-08", expect="incomparable",
         note="entry_date 缺值：正式端（FakeSB 假設 NULL 被濾掉）放行，但缺必要日期不得假設放行", td_prior="NA")
run_case("INV-DATE-INT", [R("2330", 20260401)], "2330", "2026-04-08", expect="both_unknown", note="entry_date 錯誤型別（整數）", td_prior="NA")
run_case("INV-DATE-BADSTR", [R("2330", "abc")], "2330", "2026-04-08", expect="incomparable",
         note="entry_date 非日期字串：FakeSB 以字串比較而擋，真實資料庫行為未驗證", td_prior="NA")
run_case("INV-DATE-NOPAD", [R("2330", "2026-3-6")], "2330", "2026-04-08", expect="incomparable",
         note="entry_date 格式非 YYYY-MM-DD", td_prior="NA")
run_case("INV-DATE-OBJ", [R("2330", D("2026-03-20"))], "2330", "2026-04-08", expect="incomparable",
         note="entry_date 為 date 物件：FakeSB 視為資料庫拒絕（模擬），模組可解讀", td_prior="NA")
run_case("INV-DATE-TIME", [R("2330", "2026-03-20T09:30:00")], "2330", "2026-04-08", note="entry_date 含時間字串", td_prior=["2026-03-20"])
run_case("INV-STATUS-NONE", [R("2330", "2026-03-20", None)], "2330", "2026-04-08", expect="incomparable",
         note="缺交易狀態：正式查詢不看狀態而擋，但模組不假設已成交，標不可比較", td_prior="NA")
run_case("INV-STATUS-UNKNOWN", [R("2330", "2026-03-20", "weird")], "2330", "2026-04-08", expect="incomparable", note="未知狀態值", td_prior="NA")
run_case("INV-TYPE-MISSING", [R("2330", "2026-03-20", typ=None)], "2330", "2026-04-08", expect="incomparable",
         note="紀錄缺 trade_type：無法判斷是否同型別", td_prior="NA")
run_case("INV-NOT-DICT", [5], "2330", "2026-04-08", expect="both_unknown", note="紀錄不是 dict", td_prior="NA")
run_case("INV-SYMBOL-EMPTY", [R("", "2026-03-20")], "2330", "2026-04-08", expect="both_unknown", note="symbol 為空", td_prior="NA")
run_case("INV-ASOF-NONE", [R("2330", "2026-03-20")], "2330", None, expect="both_unknown", note="as_of 缺值", td_prior="NA")
run_case("INV-ASOF-BADSTR", [R("2330", "2026-03-20")], "2330", "2026/04/08", expect="both_unknown", note="as_of 格式錯誤", td_prior="NA")
run_case("INV-ASOF-INT", [R("2330", "2026-03-20")], "2330", 20260408, expect="both_unknown", note="as_of 為整數", td_prior="NA")
run_case("INV-TT-NONE", [R("2330", "2026-03-20")], "2330", "2026-04-08", typ=None, expect="na", formal="na", note="trade_type 缺值（模組不可比較；正式端不適用）", td_prior="NA")
check("INV-TT-NONE：模組判定不可比較", cf.check_symbol([R("2330", "2026-03-20")], "2330", "2026-04-08", None) == "incomparable")
check("INV-SYMBOL-QUERY：查詢 symbol 非字串→不可比較", cf.check_symbol([], None, "2026-04-08", TT) == "incomparable")
# 部分紀錄壞掉：不影響其他股票，也不放行壞掉那一檔
mixed = [R("2317", "2026-03-20"), R("2330", None), R("2454", "2026-01-01")]
check("部分壞列：他股照常判定（2317 擋）", cf.check_symbol(mixed, "2317", "2026-04-08", TT) == "block")
check("部分壞列：他股照常判定（2454 放行）", cf.check_symbol(mixed, "2454", "2026-04-08", TT) == "release")
check("部分壞列：壞掉那一檔不可比較（2330）", cf.check_symbol(mixed, "2330", "2026-04-08", TT) == "incomparable")
check("壞列不會推翻已確定的擋（同股另有有效紀錄）", cf.check_symbol([R("2330", None), R("2330", "2026-03-20")], "2330", "2026-04-08", TT) == "block")


class Boom(list):
    def __iter__(self):
        raise RuntimeError("boom")


class BadDict(dict):
    def get(self, *a, **k):
        raise RuntimeError("bad get")


for nm, recs in (("ITER", Boom([1])), ("GET", [BadDict(symbol="2330")])):
    try:
        v = cf.check_symbol(recs, "2330", "2026-04-08", TT)
        check(f"例外處理 {nm}：不拋例外、標不可比較", v == "incomparable", v)
    except Exception as e:  # noqa: BLE001
        check(f"例外處理 {nm}：不拋例外、標不可比較", False, repr(e))
check("records 為字串→不可比較", cf.check_symbol("2330", "2330", "2026-04-08", TT) == "incomparable")
check("records 為 dict（非紀錄清單）→不可比較", cf.check_symbol({"symbol": "2330"}, "2330", "2026-04-08", TT) == "incomparable")
# as_of 型別等價
for nm, a in (("str", "2026-04-08"), ("date", D("2026-04-08")), ("datetime", dt.datetime(2026, 4, 8, 15, 0)), ("Timestamp", pd.Timestamp("2026-04-08"))):
    check(f"as_of 型別 {nm} 判定相同", cf.check_symbol([R("2330", "2026-03-20")], "2330", a, TT) == "block")
check("as_of＝NaT→不可比較", cf.check_symbol([], "2330", pd.NaT, TT) == "incomparable")

# ================================================================ 8. 不修改輸入、一致性、無外部依賴
big = [R("2330", "2026-03-20", "holding"), {"symbol": "2317", "trade_type": TT, "signal_date": "2026-03-01", "status": "cancelled",
                                          "cancel_date": "2026-03-02", "retained": True}, R("2454", None)]
snap_big = copy.deepcopy(big)
cf.evaluate_cooldown(big, "2026-04-08", TT)
check("evaluate_cooldown 不修改輸入（含生命週期與壞列）", big == snap_big)
res1 = cf.evaluate_cooldown(big, "2026-04-08", TT)
check("結果為不可變（blocked 為 frozenset）", isinstance(res1.blocked, frozenset))
rows_r = [R("2330", "2026-03-09", "holding")]
outs = {(cf.check_symbol(rows_r, "2330", "2026-04-08", TT), formal_verdict(rows_r, D("2026-04-08"), TT)[0] == {"2330"}) for _ in range(100)}
check("重複執行 100 次結果一致", len(outs) == 1, outs)
with ThreadPoolExecutor(8) as ex:
    outs = set(ex.map(lambda _: (cf.check_symbol(rows_r, "2330", "2026-04-08", TT), tuple(sorted(cf.evaluate_cooldown(rows_r, "2026-04-08", TT).blocked))), range(200)))
check("8 執行緒平行 200 次結果一致", len(outs) == 1, outs)
for cid, nm in (("REPEAT-100", "重複 100 次"), ("PARALLEL-200", "8 執行緒平行 200 次")):
    IDS.add(cid)
    TABLE.append({"Case ID": cid, "股票代號": "2330", "交易類型": TT, "策略": "-", "訊號日期": "2026-04-08", "交易紀錄日期": "2026-03-09",
                  "交易狀態": "holding", "日曆日間距": 30, "既有20交易日判定": td20(["2026-03-09"], "2026-04-08"), "正式端判定": "擋",
                  "新增模組判定": ZH[cf.check_symbol(rows_r, "2330", "2026-04-08", TT)], "是否一致": "一致", "差異原因": nm + "結果一致（純函式讀取，不代表資料庫寫入併發驗證）"})
src = inspect.getsource(cf)
tree = ast.parse(src)
imports = set()
for n in ast.walk(tree):
    if isinstance(n, ast.Import):
        imports |= {a.name.split(".")[0] for a in n.names}
    elif isinstance(n, ast.ImportFrom):
        imports.add((n.module or "").split(".")[0])
check("模組只用標準函式庫（無網路／資料庫／正式模組依賴）", imports <= {"__future__", "dataclasses", "datetime", "re", "collections"}, imports)
check("模組原始碼不含 requests／socket／supabase／urllib", not any(k in src for k in ("requests", "socket", "supabase", "urllib", "http")))

# ================================================================ 9. 表格一致性與輸出
cols = ["Case ID", "股票代號", "交易類型", "策略", "訊號日期", "交易紀錄日期", "交易狀態", "日曆日間距", "既有20交易日判定",
        "正式端判定", "新增模組判定", "是否一致", "差異原因"]
check("Case ID 唯一", len({r["Case ID"] for r in TABLE}) == len(TABLE))
check("對照表沒有任何『不一致』", all(not r["是否一致"].startswith("不一致") for r in TABLE), [r["Case ID"] for r in TABLE if r["是否一致"] == "不一致"])
out_dir = os.environ.get("WR_COOLDOWN_TABLE_DIR")
if out_dir:
    os.makedirs(out_dir, exist_ok=True)
    cp, mp = os.path.join(out_dir, "cooldown_formal_逐筆對照.csv"), os.path.join(out_dir, "cooldown_formal_逐筆對照.md")
    with open(cp, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in TABLE:
            w.writerow({c: str(r[c]) for c in cols})

    def render(rows):
        L = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
        for r in rows:
            L.append("| " + " | ".join(str(r[c]).replace("|", "／").replace("\n", " ") for c in cols) + " |")
        return "\n".join(L) + "\n"
    with open(mp, "w", encoding="utf-8") as fh:
        fh.write(render(TABLE))
    with open(cp, encoding="utf-8-sig", newline="") as fh:
        back = list(csv.DictReader(fh))
    check("CSV 讀回後與 Markdown 內容一致", render(back) == open(mp, encoding="utf-8").read())
    check("CSV 列數＝對照表列數", len(back) == len(TABLE))

print(f"\n斷言 {N_CHECK}，失敗 {len(FAIL)}；對照表資料列 {len(TABLE)}")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
print("ALL PASS")
