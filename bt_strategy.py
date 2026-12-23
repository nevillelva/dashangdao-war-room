#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bt_strategy.py —— 「回測驗證進場規則」的純函式層（2026-10-05 新增）

【為什麼存在】實盤(模擬倉)做多勝率只有 19.8%，但回測(backtest_entry_final.py，樣本內外 + 母體 300/500 檔
穩健性 + 投組層級模擬)找到一組勝率樣本內外皆 >50%、期望值為正的規則。這個模組讓「排程」使用和回測完全相同的
判斷與成交邏輯，避免實盤與回測各寫一套而悄悄分歧：

  進場訊號：穿山惡龍 MA60／前漲 40%（backtest_rules.find_chuan_e_events，參數與回測相同）＋ 大盤寬度閘門
            （母體中收盤站上 MA60 的比例 ≥ breadth_min；回測用 0.4/0.5）。
  進場價：訊號日隔日「開盤價」。
  出場：停利 12%（日內最高價觸及）／停損 15%（日內最低價觸及，同日兩者皆觸及視為先停損）／持有滿 20 個交易日
        收盤出；跳空越過停利/停損價時，以開盤價成交（與回測 simulate 完全一致）。
  成本：來回 0.585%（手續費買賣各 0.1425% + 賣出證交稅 0.3%，不計折讓）從報酬扣除。
  資金：每檔等額（notional，預設 10 萬）、同時最多 k_slots 檔、每日最多新進 max_new_per_day 檔，訊號依官網式均線分數高者優先。

純函式，不碰網路/資料庫（下載價格與寫表在 system_scheduler.py）。
"""
import numpy as np
import pandas as pd

DEFAULT_CFG = {
    "enabled": True,
    "rule": "chuan_e_ma60_40",
    # 2026-10-05 第二條通過「樣本內外 >50%＋期望值>0＋贏同出場隨機基準＋逐年穩定」的規則（backtest_cmd_rules.py，結果在私有表
    # ui_selftest_reports）：查9「均線糾結爆量突破」(量比≥2) ＋ 3日回檔≥5%，同一組出場(停利12%/停損15%/20日)：樣本內 60.2%／樣本外 63.4%。
    # 注意：這條『不加大盤寬度閘門』——回測顯示加寬度≥50% 反而不過關。
    # 【2026-10-07】第三條：營收動能（backtest_revenue.py 5 年回測；兩個子條件各自通過「樣本內外勝率>50%＋期望>0＋贏非訊號＋逐年穩定」，
    #   合併後同樣檢定；詳見 HANDOFF 十三）。訊號日＝營收次月 11 日起第一個交易日，隔日開盤進場，同一組出場(12%/15%/20日)。
    # 【2026-10-07 治本】第四條：舊評分修復版（old_score_v2）。5 年回測（backtest_oldscore.py，私有表 ui_selftest_reports）：
    #   舊做多賠錢的主因是出場——『破5/10MA＋時間停損＋早盤+5%』連隨機選股都每筆 −0.40%（勝率 26%、平均只抱 2 天，來回成本 0.585% 吃光）；
    #   同一批舊評分選股改『停利12%/停損10%/20日』→ 勝率 53.7%、每筆 +1.31%（樣本內 +1.29%／樣本外 +1.33%；backtest_oldscore r5）。
    #   所以不是「停止進場」，而是進場照舊評分（含趨勢資格閘門）、出場換成回測驗證過的組合；停損 10% 見 sl_by_rule。
    "rules": ["chuan_e_ma60_40", "pullback_burst", "revenue_momentum", "old_score_v2"],
    "old_score_v2_dechase": True,   # 候選用『不扣追高懲罰』的分數（布林過熱上限／連續攻擊熄燈 −2 在回測中方向是反的）；證據中等，可關閉
    "old_score_v2_max": 10,         # 每晚最多納入候選數（取評分最高者）
    "sl_by_rule": {"old_score_v2": 0.10},   # 個別規則的停損（其餘規則用 sl）
    "rule_slots": {"old_score_v2": 4},      # 個別規則同時持倉(含待成交)上限：避免舊評分修復版每晚都有候選而占滿 k_slots、擠掉三條已驗證規則
    "rev_late_days": 2,            # 訊號日之後最多再等幾個交易日仍可進場（保險：某晚排程漏跑）
    "pb_vol_ratio": 2.0, "pb_drop3": 0.05,
    "ma_n": 60, "rally_min": 0.40, "body_min": 0.03, "fast_days": 3, "slow_wait": 10,
    "breadth_min": 0.40,
    "tp": 0.12, "sl": 0.15, "hold": 20,
    "k_slots": 20, "max_new_per_day": 3,   # 2026-10-09 持倉上限 10→20
    "notional": 100000,
    "universe_n": 300, "years": 2,
    "cooldown_days": 20,
    "old_long_enabled": False,     # 舊規則（評分≥6 的做多）是否仍新增部位；預設停用，只保留既有持倉自然出場
    # 【10/6】族群閘門（依 backtest_sector.py 的近2年族群別回測參考表）：
    #   off    不過濾；
    #   soft   只擋「該族群這條規則在近2年樣本內外有足夠樣本、卻達不到『勝率>50%且期望>0』」的訊號；訊號太少/沒參考表一律放行；
    #   strict 只放行回測閘門✅的族群（沒參考表時不擋，避免參考表缺失造成整個系統停擺）。
    "sector_gate": "soft",
    # 【10/6 第二輪】盤勢閘門（依 backtest_regime.py 近5年盤勢分層回測；參考表 system_config.regime_policy_ref_v1）：
    #   每條規則在『今天成立的盤勢旗標』之下，若回測有足夠樣本且達不到『樣本內外勝率>50%且期望>0』、而且沒有任何成立的旗標是達標的，
    #   就不新掛單（例：大盤在 MA60 之上、低波動時，『爆量回檔』歷史勝率只有 42~48%）。
    #   off 不過濾；soft 只擋「盤勢不利」(fail)，沒參考表/樣本不足一律放行；strict 只放行「盤勢有利」(pass) 或沒參考表。
    "regime_gate": "soft",
    # 【2026-10-07】舊評分做空三道防線（見 short_gate.py）：
    #   old_short_enabled=false 完全不再新增舊做空；old_short_gate 控制『盤勢=calm＋弱勢族群』過濾；short_hard_stop_pct 為空單硬性停損%。
    "old_short_enabled": True,
    "old_short_gate": True,
    "short_hard_stop_pct": 6.0,
}
# 【2026-10-07 F6】持倉風險預算的預設值（同族群上限／連續虧損熔斷／波動調整部位）；定義與說明見 risk_budget.py
from risk_budget import DEFAULTS as _RISK_DEFAULTS
DEFAULT_CFG.update(_RISK_DEFAULTS)
STRATEGY_TAG = "chuan_e_ma60_40"
RULE_PULLBACK = "pullback_burst"
RULE_REVENUE = "revenue_momentum"
RULE_OLDSCORE = "old_score_v2"
RULE_LABELS = {"chuan_e_ma60_40": "穿山惡龍 MA60／前漲≥40%／大盤寬度閘門",
               "pullback_burst": "查9 爆量(量比≥2)＋3日回檔≥5%",
               "revenue_momentum": "營收動能：創12個月新高且年增≥20%，或累計3月年增≥30%且月增>0",
               "old_score_v2": "舊評分修復版：評分≥6（含趨勢資格閘門、不扣追高懲罰），出場改停利12%/停損10%/20日"}
# 【10/6 第二輪】掛單價參考（只用於推播提示、不改模擬倉的「隔日開盤進場」）：
# 近5年 900 檔回測，爆量回檔(全盤勢)用「訊號日收盤 -2% 限價」：成交約 48~52%，成交單每筆期望 +1.30%(樣本內)／+2.42%(樣本外)，
# 隔日開盤進場則為 +1.12%／+1.09%。限制：①『碰到就算成交』是樂觀假設 ②母體含存活者偏誤 ③沒成交的單不追。
LIMIT_HINT_PCT = {"pullback_burst": 0.02}


def limit_hint(rule, ref_close):
    """推播用的掛單價參考；沒有建議的規則回 None。純函式。"""
    pct = LIMIT_HINT_PCT.get(rule)
    try:
        px = float(ref_close)
    except Exception:
        return None
    if not pct or not (px > 0):
        return None
    return round(px * (1 - pct), 2)


TRADE_TYPE = "swing_bt"
TRIGGER_SOURCE = "bt_rule"


def merge_cfg(raw):
    cfg = dict(DEFAULT_CFG)
    if isinstance(raw, dict):
        for k, v in raw.items():
            if k in cfg and v is not None:
                if k in ("sl_by_rule", "rule_slots") and isinstance(v, dict) and isinstance(cfg[k], dict):
                    cfg[k] = {**cfg[k], **v}      # 逐鍵合併：只改某條規則不會把其他規則的預設弄丟
                else:
                    cfg[k] = v
    return cfg


def sl_for(cfg, rule):
    """某條規則的停損比例：sl_by_rule 有設就用它（必須 0<x<1），否則用全域 sl。純函式，壞值一律退回全域 sl。"""
    base = float(cfg.get("sl", 0.15))
    try:
        v = float(((cfg.get("sl_by_rule") or {}) if isinstance(cfg.get("sl_by_rule"), dict) else {}).get(rule))
        if 2 <= v <= 50:          # 寫成百分比（10 代表 10%）也接受，避免悄悄退回全域停損（1~2 之間意圖不明，視為無效）
            v = v / 100.0
        return v if 0 < v < 1 else base
    except (TypeError, ValueError):
        return base


def limit_rule_slots(signals, open_tags, caps):
    """個別規則的同時持倉上限。signals：已排序的訊號；open_tags：目前持倉＋待成交各筆的 strategy_tag 清單；caps：{規則: 上限}。
    依序走過訊號，某規則（已持有＋本次接受）達上限就擋掉。回傳 (kept, dropped[(sig, 原因)])；沒設上限的規則不受限。純函式。"""
    caps = caps if isinstance(caps, dict) else {}
    cnt = {}
    for t in open_tags or []:
        cnt[t] = cnt.get(t, 0) + 1
    kept, dropped = [], []
    for sg in signals:
        r = sg.get("rule")
        cap = caps.get(r)
        try:
            cap = None if cap is None else int(cap)
        except (TypeError, ValueError):
            cap = None
        if cap is not None and cnt.get(r, 0) >= cap:
            dropped.append((sg, f"規則 {r} 已有 {cnt.get(r, 0)} 檔（上限 {cap}）"))
            continue
        cnt[r] = cnt.get(r, 0) + 1
        kept.append(sg)
    return kept, dropped


def oldscore_signals(cands, prices, as_of, max_n=10, dechase=True, price_tol=0.01):
    """舊評分修復版訊號。cands：stage_signal 算好的候選（dict：symbol, score, score_nochase, price, reasons…，**已排除重大事件否決**）；
    prices：{代號: 日K}（只用來取訊號日收盤；沒有該檔或最後一根不是訊號日 → 略過，因為隔日開盤成交需要該檔日K）；
    dechase=True 用 score_nochase（缺值退回 score），門檻 ≥6；依分數高→低取前 max_n 檔。回傳 signals（格式同 find_signals）。純函式。"""
    out = []
    t = pd.Timestamp(as_of)
    for c in cands or []:
        sym = str(c.get("symbol") or "")
        sc = c.get("score_nochase") if (dechase and c.get("score_nochase") is not None) else c.get("score")
        try:
            sc = float(sc)
        except (TypeError, ValueError):
            continue
        df = prices.get(sym)
        if df is None or len(df) < 300 or df.index[-1] != t or not (sc >= 6):
            continue
        # 分數與訊號日對齊檢查：候選分數是另一次抓價算的（盤中可能用即時價／半根K）；候選價與訊號日收盤差超過 price_tol 就不採用，避免前視或錯位
        try:
            cp = float(c.get("price"))
            ref = float(df["Close"].iloc[-1])
            if price_tol is not None and cp > 0 and ref > 0 and abs(cp / ref - 1) > float(price_tol):
                continue
        except (TypeError, ValueError):
            pass
        out.append({"symbol": sym, "signal_date": str(t.date()), "ref_close": float(df["Close"].iloc[-1]),
                    "score15": sc, "breadth": None, "rule": RULE_OLDSCORE,
                    "old": {"score": c.get("score"), "score_nochase": c.get("score_nochase"),
                            "reasons": "、".join(c.get("reasons") or [])[:160] if not isinstance(c.get("reasons"), str) else str(c.get("reasons"))[:160]}})
    out.sort(key=lambda r: (-r["score15"], r["symbol"]))
    return out[:max(0, int(max_n))]


def _cost():
    import backtest_rules as br
    return br.COST_ROUND_TRIP


def append_future_rows(df, n=3):
    """在日K尾端補 n 列「虛擬未來列」（複製最後一列，日期往後遞增），僅供 find_chuan_e_events 能在最後一個真實
    交易日找到『隔日進場』的事件；不影響任何 <= 最後真實日的指標（均線等皆為因果計算）。"""
    last = df.iloc[-1]
    idx = [df.index[-1] + pd.Timedelta(days=i + 1) for i in range(n)]
    fut = pd.DataFrame([last.values] * n, index=pd.DatetimeIndex(idx), columns=df.columns)
    return pd.concat([df, fut])


def compute_breadth(prices):
    """母體中收盤站上 MA60 的比例（只用當日以前資料）。回傳 Series(index=日期)。"""
    import backtest_winrate_tuning as bt
    return bt.market_breadth(prices)


def pullback_burst_mask(df, vol_ratio=2.0, drop3=0.05):
    """
    「查9 爆量＋3日回檔」規則在每一天是否成立（布林陣列，與 backtest_cmd_rules.py 的『查9 均線糾結爆量突破 +3日回檔≥5%』同一套定義）：
      量比 = 當日量 ÷ 含當日的5日均量 ≥ vol_ratio（與 warroom_core._filter_backtest_one_stock 的 vol_ratio 同定義）
      且 近3日報酬 ≤ -drop3（收盤 ÷ 3日前收盤 − 1）
      且 近20日平均成交值 ≥ 流動性下限（point-in-time）且 官網式分數可計算（>=360日資料）。
    """
    import backtest_rules as br
    c, v = df["Close"], df["Volume"]
    vr = (v / v.rolling(5).mean()).values
    ret3 = (c / c.shift(3) - 1).values
    s15 = br.official_score_series(c).values
    liq = br.liq_ok_array(df)
    m = liq & np.isfinite(s15) & (vr >= float(vol_ratio)) & (ret3 <= -float(drop3))
    return np.nan_to_num(m.astype(float), nan=0.0).astype(bool)


# ------------------------------------------------------------------ 營收動能（第三條規則）
def revenue_target_month(as_of):
    """as_of（日期）→ 目前『已過公告基準日』的最新營收月份 (year, month)；基準日＝營收月份次月 11 日（backtest_revenue.announce_signal_date）。"""
    d = pd.Timestamp(as_of)
    y, m = d.year, d.month
    back = 1 if d.day >= 11 else 2
    t = y * 12 + (m - 1) - back
    return t // 12, t % 12 + 1


def revenue_signal_day(trading_days, sig_date):
    """訊號日＝基準日(含)之後第一個交易日；trading_days：已排序的交易日（DatetimeIndex）。找不到回 None。"""
    idx = pd.DatetimeIndex(trading_days)
    p = idx.searchsorted(pd.Timestamp(sig_date), side="left")
    return None if p >= len(idx) else idx[p]


def revenue_window_ok(trading_days, as_of, y, m, late_days=2):
    """as_of 是否落在『訊號日…訊號日+late_days 個交易日』內。回傳 (ok, 訊號日 or None)。"""
    import backtest_revenue as brv
    idx = pd.DatetimeIndex(trading_days)
    sd = revenue_signal_day(idx, brv.announce_signal_date(y, m))
    if sd is None:
        return False, None
    a = pd.Timestamp(as_of)
    if a < sd or a not in idx:
        return False, sd
    return bool(idx.get_loc(a) - idx.get_loc(sd) <= int(late_days)), sd


def revenue_pass(feat):
    """營收動能條件（與 backtest_revenue.FAMILIES『營收動能(…)』同一份定義）。feat：revenue_features 的一筆。純函式。"""
    if not feat:
        return False
    yoy, yoy3, mom = feat.get("yoy"), feat.get("yoy3"), feat.get("mom")
    a = bool(feat.get("new_high")) and yoy is not None and yoy >= 0.20
    b = yoy3 is not None and yoy3 >= 0.30 and mom is not None and mom > 0
    return bool(a or b)


def find_revenue_signals(prices, rev_rows, cfg, as_of, preview=False):
    """營收動能訊號。prices：{代號: 日K}（母體）；rev_rows：{代號: [(year, month, revenue)]}（FinMind 月營收）。
    回傳 (signals, info)。訊號格式同 find_signals（rule='revenue_momentum'，另帶 rev：yoy/yoy3/mom/new_high 與 rev_ym）。
    非 preview：as_of 不在『訊號日…+rev_late_days 交易日』內 → 不出訊號（info['window']=False），不浪費額度抓營收的判斷在呼叫端。
    preview（乾跑）：忽略時窗，直接用目前最新『已過基準日』的月份算一次，用來驗證整條資料管線。"""
    import backtest_rules as br
    import backtest_revenue as brv
    y, m = revenue_target_month(as_of)
    days = None
    for df in prices.values():
        if len(df) > 300:
            days = df.index
            break
    info = {"rev_ym": f"{y:04d}-{m:02d}", "window": None, "signal_day": None, "n_rows": len(rev_rows or {}), "n_pass": 0}
    if days is None:
        return [], info
    ok, sd = revenue_window_ok(days, as_of, y, m, cfg.get("rev_late_days", 2))
    info["window"], info["signal_day"] = bool(ok), (None if sd is None else str(sd.date()))
    if not ok and not preview:
        return [], info
    out = []
    for sym, rows in (rev_rows or {}).items():
        df = prices.get(sym)
        if df is None or len(df) < 300 or pd.Timestamp(as_of) not in df.index:
            continue
        feats = {(f["year"], f["month"]): f for f in brv.revenue_features(rows)}
        f = feats.get((y, m))
        if not revenue_pass(f):
            continue
        L = df.index.get_loc(pd.Timestamp(as_of))
        s15 = br.official_score_series(df["Close"]).values[L]
        out.append({"symbol": sym, "signal_date": str(pd.Timestamp(as_of).date()), "ref_close": float(df["Close"].iloc[L]),
                    "score15": float(s15) if np.isfinite(s15) else 0.0, "breadth": None, "rule": RULE_REVENUE,
                    "rev": {k: (None if f.get(k) is None else (bool(f[k]) if k == "new_high" else round(float(f[k]), 4)))
                            for k in ("yoy", "yoy3", "mom", "new_high")},
                    "rev_ym": info["rev_ym"]})
    info["n_pass"] = len(out)
    return out, info


def find_signals(prices, cfg, breadth=None, as_of=None, extra=None):
    """
    回傳 (signals, info)。
    signals：list of {symbol, signal_date, ref_close, score15, breadth, rule}，依「規則優先序（cfg['rules'] 順序）→ score15 高者」排序。
    as_of：要偵測的「訊號日」(Timestamp/str)；預設取母體中最新的共同交易日。
    info：{signal_date, breadth, gated, n_scanned, n_candidates, by_rule}。gated＝穿山惡龍因大盤寬度不足而整條停手（爆量回檔規則不受寬度閘門影響）。
    """
    import backtest_rules as br
    rules = [r for r in (cfg.get("rules") or [cfg.get("rule") or "chuan_e_ma60_40"])]
    if not prices:
        return [], {"signal_date": None, "breadth": None, "gated": False, "n_scanned": 0, "n_candidates": 0, "by_rule": {}}
    breadth = compute_breadth(prices) if breadth is None else breadth
    if as_of is None:
        as_of = max(df.index[-1] for df in prices.values())
    as_of = pd.Timestamp(as_of)
    b_now = float(breadth.reindex([as_of]).iloc[0]) if as_of in breadth.index else float("nan")
    info = {"signal_date": str(as_of.date()), "breadth": None if np.isnan(b_now) else round(b_now, 4),
            "gated": False, "n_scanned": 0, "n_candidates": 0, "by_rule": {}}
    out = []
    use_chuan = "chuan_e_ma60_40" in rules
    use_pb = RULE_PULLBACK in rules
    gated = np.isnan(b_now) or b_now < float(cfg["breadth_min"])
    if use_chuan and gated:
        info["gated"] = True
    scan_chuan = use_chuan and not gated
    for sym, df in prices.items():
        if len(df) < 300 or df.index[-1] != as_of:
            continue
        info["n_scanned"] += 1
        L = len(df) - 1
        s15 = None
        if scan_chuan:
            d2 = append_future_rows(df, 3)
            evs = br.find_chuan_e_events(d2, int(cfg["ma_n"]), float(cfg["rally_min"]), float(cfg["body_min"]),
                                         int(cfg["fast_days"]), int(cfg["slow_wait"]), entries_only=True)
            if any(e[0] == L + 1 for e in evs):
                s15 = br.official_score_series(df["Close"]).values[L]
                out.append({"symbol": sym, "signal_date": str(as_of.date()), "ref_close": float(df["Close"].iloc[L]),
                            "score15": float(s15) if np.isfinite(s15) else 0.0, "breadth": info["breadth"],
                            "rule": "chuan_e_ma60_40"})
        if use_pb:
            m = pullback_burst_mask(df, cfg.get("pb_vol_ratio", 2.0), cfg.get("pb_drop3", 0.05))
            if m[L]:
                if s15 is None:
                    s15 = br.official_score_series(df["Close"]).values[L]
                out.append({"symbol": sym, "signal_date": str(as_of.date()), "ref_close": float(df["Close"].iloc[L]),
                            "score15": float(s15) if np.isfinite(s15) else 0.0, "breadth": info["breadth"],
                            "rule": RULE_PULLBACK})
    if extra:
        out.extend(extra)          # 例如營收動能訊號（資料取得在呼叫端，這裡只負責排序/去重/計數）
    prio = {r: i for i, r in enumerate(rules)}
    out.sort(key=lambda r: (prio.get(r["rule"], 99), -r["score15"], r["symbol"]))
    # 同一檔被兩條規則同時選中：只留優先序高的那一筆（一檔只掛一張單）
    seen, dedup = set(), []
    for r in out:
        if r["symbol"] in seen:
            continue
        seen.add(r["symbol"])
        dedup.append(r)
    out = dedup
    info["n_candidates"] = len(out)
    for r in out:
        info["by_rule"][r["rule"]] = info["by_rule"].get(r["rule"], 0) + 1
    return out, info


def apply_sector_gate(signals, mode, sector_of, ref):
    """依族群回測參考表過濾做多訊號。純函式。
    signals：find_signals 的輸出（每筆含 symbol、rule）；mode：off/soft/strict；sector_of：{代號: 族群}；ref：sector_winrate_ref_v1。
    回傳 (kept, dropped)；kept 的每筆會加上 'sector'、'gate'（pass/fail/nodata/noref）；dropped 為 [(signal, 狀態, 說明)]。
    沒有參考表('noref')永遠放行——參考表缺失不能讓整個系統停擺。"""
    import sector_map as sm
    mode = str(mode or "off").lower()
    if mode not in ("soft", "strict"):
        return list(signals), []
    kept, dropped = [], []
    for sg in signals:
        sec = (sector_of or {}).get(str(sg.get("symbol"))) or sm.SMALL_NAME
        st, note = sm.sector_gate_status(ref, "long", sec, sg.get("rule"))
        sg = dict(sg, sector=sec, gate=st)
        block = (st == "fail") or (mode == "strict" and st in ("nodata",))
        if block:
            dropped.append((sg, st, note))
        else:
            kept.append(sg)
    return kept, dropped


def apply_sector_gate_5y(signals, mode, sector_of, ref5):
    """【2026-10-07】族群閘門 5 年版：同 apply_sector_gate 的介面，但用近 5 年 regime_policy_ref_v1 與
    sector_map.sector_gate_status_5y（只對爆量回檔做白名單；穿山惡龍不分族群）。純函式。
    ref5 缺失（noref）或樣本不足（nodata）一律放行（strict 模式才擋 nodata）。"""
    import sector_map as sm
    mode = str(mode or "off").lower()
    if mode not in ("soft", "strict"):
        return list(signals), []
    kept, dropped = [], []
    for sg in signals:
        sec = (sector_of or {}).get(str(sg.get("symbol"))) or sm.SMALL_NAME
        st, note = sm.sector_gate_status_5y(ref5, sec, sg.get("rule"))
        sg = dict(sg, sector=sec, gate=st)
        block = (st == "fail") or (mode == "strict" and st == "nodata" and sg.get("rule") == "pullback_burst")
        if block:
            dropped.append((sg, st, note))
        else:
            kept.append(sg)
    return kept, dropped


REGIME_REF_SECTOR = "全體市場(對照)"


def regime_gate_status(ref, rule, flags):
    """某條規則在『今天成立的盤勢旗標 flags』下能不能進場。純函式。
    ref：regime_policy_ref_v1（backtest_regime.build_ref 的輸出）；flags：{旗標名: bool}（regime.today_flags 的第二個回傳值）。
    判斷（只看『全體市場』這一列，樣本最多）：
      good＝今天成立、且該規則在該旗標下回測達標(gate_ok：樣本內外勝率>50%且期望>0)的旗標；
      bad ＝今天成立、樣本足夠(n_enough)卻沒達標的旗標。
      有 good → pass（盤勢有利，不管同時有哪些 bad）；沒 good 但有 bad → fail；都沒有 → nodata；沒有參考表 → noref。
    回傳 (status, 說明)。status ∈ pass / fail / nodata / noref。"""
    rules = ((((ref or {}).get("long") or {}).get("sectors") or {}).get(REGIME_REF_SECTOR) or {}).get("rules") or {}
    rr = rules.get(rule)
    if not rr:
        return "noref", "沒有盤勢參考表"
    labels = (ref or {}).get("regimes") or {}
    nm = (lambda k: (labels.get(k) if isinstance(labels, dict) else None) or k)
    good, bad = [], []
    for reg, v in rr.items():
        if reg == "all" or not (flags or {}).get(reg):
            continue
        if v.get("gate_ok"):
            good.append((reg, v))
        elif v.get("n_enough"):
            bad.append((reg, v))

    def _fmt(items):
        return "、".join(f"{nm(r)}(樣本內{v['IS']['win']*100:.0f}%/外{v['OOS']['win']*100:.0f}%)" for r, v in items[:3])

    if good:
        return "pass", "盤勢有利：" + _fmt(good)
    if bad:
        return "fail", "盤勢不利：" + _fmt(bad)
    return "nodata", "今天的盤勢旗標在回測中樣本不足"


def apply_regime_gate(signals, mode, flags, ref):
    """依盤勢過濾做多訊號（見 regime_gate_status）。回傳 (kept, dropped)；kept 每筆加 'regime_gate'（pass/fail/nodata/noref）。
    沒有參考表('noref')、沒有旗標資料永遠放行——參考表缺失不能讓整個系統停擺。"""
    mode = str(mode or "off").lower()
    if mode not in ("soft", "strict") or not flags:
        return list(signals), []
    kept, dropped = [], []
    for sg in signals:
        st, note = regime_gate_status(ref, sg.get("rule"), flags)
        sg = dict(sg, regime_gate=st, regime_note=note)
        if st == "fail" or (mode == "strict" and st == "nodata"):
            dropped.append((sg, st, note))
        else:
            kept.append(sg)
    return kept, dropped


def pick_new_entries(signals, n_open, k_slots, max_new_per_day, recently_traded=()):
    """依名額與每日上限挑出今天要新增的訊號（已持有/冷卻期內的標的先排除）。"""
    room = max(0, int(k_slots) - int(n_open))
    n = min(room, int(max_new_per_day))
    if n <= 0:
        return []
    banned = set(recently_traded)
    picked = []
    for s in signals:
        if s["symbol"] in banned:
            continue
        picked.append(s)
        if len(picked) >= n:
            break
    return picked


def evaluate_exit(rows, entry_price, tp, sl, hold):
    """
    與 backtest_entry_final.sim_cfg 同一套成交規則。
    rows：從「進場日」(含)開始的日K DataFrame（欄位 Open/High/Low/Close，index=日期，已收盤的 K 棒）。
    回傳 None（尚未出場）或 dict(exit_date, exit_price, reason, gross_ret, net_ret, days_held)。
    進場日當天(k=0)只看最高/最低（開盤就是進場價）；k>0 若跳空越過停損/停利價，以開盤價成交。
    """
    cost = _cost()
    E = float(entry_price)
    for k, (dt, r) in enumerate(rows.iterrows()):
        o, h, l, c = float(r["Open"]), float(r["High"]), float(r["Low"]), float(r["Close"])
        hit_sl = (l / E - 1) <= -sl + 1e-12
        hit_tp = (h / E - 1) >= tp - 1e-12
        if hit_sl:
            gross = min(-sl, (o / E - 1) if k > 0 else -sl)
            reason = "stop_loss"
        elif hit_tp:
            gross = max(tp, (o / E - 1) if k > 0 else tp)
            reason = "take_profit"
        elif k >= hold - 1:
            gross = c / E - 1
            reason = "time_stop"
        else:
            continue
        return {"exit_date": str(pd.Timestamp(dt).date()), "exit_price": round(E * (1 + gross), 4), "reason": reason,
                "gross_ret": gross, "net_ret": gross - cost, "days_held": k + 1}
    return None


def mark_to_market(entry_price, last_close):
    """未實現報酬（淨，已預扣來回成本；用於顯示，與已實現口徑一致）。"""
    return float(last_close) / float(entry_price) - 1 - _cost()
