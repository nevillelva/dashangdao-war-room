# -*- coding: utf-8 -*-
"""模擬倉每日檢討（只讀交易、只寫報告；不下單、不改規則）。僅管理者可見。

時點規則
  · 決策時點＝掛單／建倉紀錄的 created_at：波段兩類是前一交易日收盤後夜間選股，當沖是盤中三關通過當下。
    created_at 晚於名目進場時點（補建）或缺漏 → 決策時點視為不明，不列任何「決策前」資訊。
  · 新聞可得時間＝max(published_at, fetched_at)。≤ 決策時點才列「決策前可得」；之後的一律列「事後資訊」。
  · 買賣原因只引用系統當時寫下的 select_reason／exit_reason；新聞是同時點背景，不代表系統用過。
  · 個股技術、產業、大盤環境都只用訊號日（含）以前的資料；美股用決策前最近一次已收盤／已產生的資料。
  · 查歷史日期時，當天之後才發生的出場一律遮蔽，不會倒灌。
缺資料寫「缺」，不以 0 或前日價代替。
"""
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

import ledger_stats as ls

TZ = timezone(timedelta(hours=8))
TABLE, PREFIX = "ui_selftest_reports", "paper_daily:"     # 私有表；策略結果不寫 system_config
KEEP_CREATED_AT = "2126-01-01T00:00:00+00:00"   # main 的清理只看 created_at（45 天）；前瞻列寫在遠未來，實際存檔時間見 report
CUTOFF = "23:00"          # 當日檢討的資料截止（台北）
US_MAX_AGE_H = 100         # 美股資料最舊容許（涵蓋週末加一天假日）
NEWS_DAYS = 3
EXIT_ZH = {"take_profit": "停利", "stop_loss": "停損", "time_stop": "持有期滿出場", "ma_break": "跌破均線", "support_reached": "來到支撐回補",
           "ma_reclaim": "站上均線回補", "hard_stop": "空單硬性停損", "resistance_reached": "漲多獲利了結", "morning_spike_exit": "早盤衝高出場",
           "intraday_force_exit_1325": "13:25 當沖強制出場", "intraday_stop_loss": "當沖停損", "manual": "手動平倉", "trail_stop": "移動停利"}
num = ls.num


def stamp(s):
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        m = re.match(r"(.+?\.\d+)([+-]\d\d(?::?\d\d)?)$", str(s))          # PostgREST 可能回 5 位小數秒
        try:
            t = datetime.fromisoformat(m[1][:26].ljust(26, "0") + (m[2] if len(m[2]) > 3 else m[2] + ":00")) if m else None
        except ValueError:
            return None
    return t.astimezone(TZ) if t is not None and t.tzinfo else None


def at(day, hm):
    return datetime.fromisoformat(f"{day}T{hm}:00+08:00")


def d10(v):
    return str(v)[:10] if v else None


def decision(t):
    """回傳 {時間, 進場時點, 說明}（ISO 字串；決策時點不明時 時間=None）。"""
    k, c, e = ls.kind(t), stamp(t.get("created_at")), d10(t.get("entry_date"))
    if k in ("intraday", ls.SHADOW):
        note, enter = "盤中三關通過當下建倉", c
    elif k == "swing_bt":
        note, enter = "前一交易日收盤後夜間選股掛單，隔日開盤成交", at(e, "09:00") if e else None
    else:
        note, enter = "夜間選股掛單，執行日尾盤 13:15 起成交", at(e, "13:15") if e else None
    if t.get("status") == "pending":
        note, enter = "夜間選股掛單，尚未成交", None
    if c is None:
        return {"時間": None, "進場時點": enter and enter.isoformat(), "說明": "缺建立時間，決策時點不明"}
    if enter is not None and c > enter:
        return {"時間": None, "進場時點": enter.isoformat(), "說明": "補建：建立時間晚於名目進場時點，決策時點不明"}
    return {"時間": c.isoformat(), "進場時點": enter and enter.isoformat(), "說明": note}


# ---------------------------------------------------------------- 市場與個股背景
def us_from_closes(series):
    """{名稱: [(美東交易日, 收盤)]} → 可得時間列表。可得時間＝該交易日紐約 16:00。"""
    from zoneinfo import ZoneInfo
    days = defaultdict(list)
    for name, rows in series.items():
        rows = sorted((d, num(v)) for d, v in rows)
        for (_, a), (d, b) in zip(rows, rows[1:]):
            if a and b:
                days[d].append(f"{name} {(b / a - 1) * 100:+.2f}%")
    return [{"avail": datetime.fromisoformat(d + "T16:00:00").replace(tzinfo=ZoneInfo("America/New_York")).astimezone(TZ).isoformat(),
             "date": d, "text": "｜".join(v), "src": "美股收盤"} for d, v in sorted(days.items())]


def _us_at(us, t):
    if t is None:
        return None
    ok = [(stamp(x["avail"]), x) for x in us if stamp(x.get("avail")) and stamp(x["avail"]) <= t]
    if not ok:
        return None
    a, x = max(ok, key=lambda z: z[0])
    return {"日期": x["date"], "內容": x["text"], "可得時間": a.isoformat(), "來源": x.get("src")} if t - a <= timedelta(hours=US_MAX_AGE_H) else None


class Prices:
    """收盤／量查詢；交易日以全市場出現過的日期為準，缺收盤不遞補。"""

    def __init__(self, rows):
        self.c, self.v = {}, {}
        for r in rows:
            k = (str(r["symbol"]), d10(r["trade_date"]))
            p, q = num(r.get("close_price")), num(r.get("trading_volume"))
            if p and p > 0:
                self.c[k] = p
            if q and q > 0:
                self.v[k] = q
        self.days = sorted({d10(r["trade_date"]) for r in rows})

    def upto(self, day):
        return [d for d in self.days if d <= day]

    def series(self, s, day, n, what="c"):
        ds = self.upto(day)[-n:]
        x = [getattr(self, what).get((s, d)) for d in ds]
        return x if len(x) == n and None not in x else None


def signal_day(px, t):
    """決策當下最近一個「已收盤」的交易日：14:00 後可用當天，否則用前一交易日。"""
    if t is None:
        return None
    lim = t.date().isoformat() if t.hour >= 14 else (t.date() - timedelta(days=1)).isoformat()
    ds = px.upto(lim)
    return ds[-1] if ds and (t.date() - date.fromisoformat(ds[-1])).days <= 12 else None


def technical(px, s, day, factors, t):
    """訊號日個股技術（未還原收盤）。任何一段歷史有缺就把該項標 None，不跳過缺日硬算。"""
    c = px.c.get((s, day)) if day else None
    ma = {}
    for n in (5, 20, 60):
        x = px.series(s, day, n) if c else None
        ma[f"MA{n}"] = round(sum(x) / n, 2) if x else None
    two, six, hi = (px.series(s, day, n) if c else None for n in (2, 6, 120))
    v = px.series(s, day, 21, "v") if c else None
    f = [x for x in factors if str(x["symbol"]) == s and d10(x["trade_date"]) == day and stamp(x.get("created_at")) and stamp(x["created_at"]) <= t] if t else []
    f = max(f, key=lambda x: stamp(x["created_at"])) if f else {}
    return {"資料日": day, "收盤": c, "當日漲跌%": round((two[1] / two[0] - 1) * 100, 2) if two else None, "5日漲跌%": round((six[-1] / six[0] - 1) * 100, 2) if six else None,
            "均線": ma, "量比20日": round(v[-1] / (sum(v[:-1]) / 20), 2) if v else None, "距120日高%": round((c / max(hi) - 1) * 100, 2) if hi else None,
            "系統均線分": num(f.get("f_ma_position")), "系統量比分": num(f.get("f_volume_ratio"))}


def industry(px, sectors, s, day):
    name = sectors.get(s)
    out = {"名稱": name, "資料日": day, "平均漲跌%": None, "全市場平均%": None, "有效檔數": 0, "族群檔數": None}
    ds = px.upto(day)[-2:] if day else []
    if not name or len(ds) < 2:
        return out
    mv = {k: (px.c[(k, ds[1])] / px.c[(k, ds[0])] - 1) * 100 for (k, d) in list(px.c) if d == ds[1] and (k, ds[0]) in px.c}
    peers = [k for k, v in sectors.items() if v == name and any((k, d) in px.c for d in px.days)]
    x = [mv[k] for k in peers if k in mv]
    out.update(有效檔數=len(x), 族群檔數=len(peers))
    if len(x) >= 3 and len(x) >= .7 * len(peers):
        out.update({"平均漲跌%": round(sum(x) / len(x), 2), "全市場平均%": round(sum(mv.values()) / len(mv), 2)})
    return out


def news_split(news, s, dec, cut):
    """決策前可得／事後資訊／時點不明。同標題只留最早可得的一則。"""
    t, enter = stamp(dec["時間"]), stamp(dec["進場時點"])
    before, after, unknown = {}, {}, 0
    for n in news:
        if s not in [str(x) for x in (n.get("symbols") or [])]:
            continue
        p, f = stamp(n.get("published_at")), stamp(n.get("fetched_at"))
        if not p or not f:
            unknown += 1
            continue
        a, title = max(p, f), str(n.get("title") or "").strip()[:120]
        if not title or a > cut:
            continue
        if t is not None and a <= t:
            if p >= t - timedelta(days=NEWS_DAYS):
                before[title] = min(a, before.get(title, a))
        elif p >= (t or cut) - timedelta(days=NEWS_DAYS):
            after[title] = min(a, after.get(title, a))
    after = {k: v for k, v in after.items() if k not in before}

    def rows(d, late):
        o = [{"可得時間": v.isoformat(), "標題": k} for k, v in sorted(d.items(), key=lambda z: z[1])]
        if late:
            for r in o:
                v = stamp(r["可得時間"])
                r["時點"] = "決策時點不明" if t is None else "掛單後、進場前" if enter is not None and v < enter else "掛單後" if enter is None else "進場後"
        return o
    return {"決策前可得": rows(before, False)[-5:], "事後資訊": rows(after, True)[-5:], "決策前篇數": len(before), "事後篇數": len(after), "時點不明": unknown}


# ---------------------------------------------------------------- 逐筆
def as_of(t, day, cut):
    """還原成 day 收盤後的樣子；當時還不存在的列回 None。"""
    st, e, x = t.get("status"), d10(t.get("entry_date")), d10(t.get("exit_date"))
    c = stamp(t.get("created_at"))
    if c is not None and c > cut:
        return None
    hide = dict(exit_date=None, exit_price=None, exit_reason=None, realized_pnl=None, realized_roi=None)
    if st == "pending":
        return {**t, **hide} if c is not None and c.date().isoformat() == day else None
    if st not in ("holding", "closed") or not e:
        return None
    if e > day:                                            # 當晚已掛單、隔天才成交：還原成掛單
        return {**t, **hide, "status": "pending", "entry_price": None} if c is not None and c.date().isoformat() == day else None
    if st == "closed" and (not x or x > day):
        return {**t, **hide, "status": "holding"}
    if st == "closed" and x < e:
        return None
    return t if st == "closed" else {**t, **hide}


def stops(t, close):
    sg = 1 if t.get("side") != "short" else -1
    sl, tp, e, x = (num(t.get(k)) for k in ("def_line", "take_profit", "entry_price", "exit_price"))
    if ls.kind(t) in ("intraday", ls.SHADOW) and sl is None:
        return {"停損線": None, "停利線": None, "說明": "當沖無固定停利；停損規則由程式於 13:25 回看判定，未存價位"}
    out = {"停損線": sl, "停利線": tp}
    if t["status"] == "closed":
        out["出場價"] = x
        line, zh = {"stop_loss": (sl, "停損線"), "take_profit": (tp, "停利線")}.get(t.get("exit_reason"), (None, ""))
        if line and x:
            g = sg * (x / line - 1) * 100
            out["出場價對觸發線"] = f"與{zh}相符" if abs(g) < .05 else f"比{zh}{'好' if g > 0 else '差'} {abs(g):.2f}%（跳空或滑價）"
    elif close and e:
        out["距停損%"] = round((sl / close - 1) * 100, 2) if sl else None
        out["距停利%"] = round((tp / close - 1) * 100, 2) if tp else None
    return out


def _note(r):
    return re.sub(r"^\[kind=[^\]]*\] *", "", str(r.get("note") or ""))[:200]


def one(t, day, cut, c, px):
    s, dec = str(t["symbol"]), decision(t)
    dt, st = stamp(dec["時間"]), t["status"]
    sig = signal_day(px, dt)
    close = px.c.get((s, day))
    today_in, today_out = d10(t.get("entry_date")) == day, st == "closed" and d10(t.get("exit_date")) == day
    state = "次日掛單" if st == "pending" else "當日進出" if today_in and today_out else "出場" if today_out else "進場" if today_in else "續抱"
    miss = []
    pnl = {"口徑": ls.fee_label([t]), "已實現": None, "報酬%": None, "扣成本損益": None, "未實現": None}
    e, sh = num(t.get("entry_price")), num(t.get("shares"))
    if today_out:
        pnl.update({"已實現": num(t.get("realized_pnl")), "報酬%": num(t.get("realized_roi")), "扣成本損益": None if ls.net_pnl(t) is None else round(ls.net_pnl(t))})
        if pnl["已實現"] is None:
            miss.append("缺已實現損益")
        elif ls.reconcile([t]):
            miss.append("帳面損益與進出價不一致：" + ls.reconcile([t])[0]["原因"])
    elif st == "holding":
        cost = ls.COST_PCT.get((ls.kind(t), t.get("side")))
        if close and e and sh and cost is not None:
            pnl["未實現"] = round((1 if t.get("side") == "long" else -1) * (close - e) * sh * 1000 - e * sh * 10 * cost)
            pnl["口徑"] = "推估扣成本"
        else:
            miss.append("缺當日收盤價，未估算未實現損益" if not close else "缺進場價或股數，未估算未實現損益")
    tech, ind = technical(px, s, sig, c["factors"], dt), industry(px, c["sectors"], s, sig)
    us = {"決策前": _us_at(c["us"], dt), "進場前": _us_at(c["us"], stamp(dec["進場時點"])) if ls.kind(t) not in ("intraday", ls.SHADOW) else None}
    env = [f"{stamp(r['created_at']):%H:%M} {r['stage']}：{_note(r)}" for r in c["runs"]
           if dt is not None and stamp(r.get("created_at")) and stamp(r["created_at"]).date() == dt.date() and stamp(r["created_at"]) <= dt + timedelta(minutes=5)]
    nw = news_split(c["news"], s, dec, cut)
    if dt is None:
        miss.append("決策時點不明：" + dec["說明"])
    else:
        if tech["收盤"] is None:
            miss.append(f"個股技術缺訊號日（{sig or '不明'}）收盤")
        elif [k for k, v in tech["均線"].items() if v is None]:
            miss.append("均線歷史不足：" + "、".join(k for k, v in tech["均線"].items() if v is None))
        if ind["名稱"] is None:
            miss.append("缺產業分類")
        elif ind["平均漲跌%"] is None:
            miss.append("產業同日漲跌資料不足")
        if us["決策前"] is None:
            miss.append("缺決策前美股資料")
        if not env:
            miss.append("缺決策當晚大盤／閘門紀錄")
    if not t.get("select_reason"):
        miss.append("缺進場原因")
    if today_out and not t.get("exit_reason"):
        miss.append("缺出場原因")
    if not nw["決策前篇數"]:
        miss.append("決策前查無匹配新聞（不等於沒有新聞）")
    why = []
    m = num(c["taiex"].get("change_pct"))
    sg = 1 if t.get("side") == "long" else -1
    if m is not None and m * sg <= -2 and st != "pending":
        why.append(f"大盤 {m:+.2f}% 與部位反向，先分辨系統性虧損與選股失誤")
    if today_out and t.get("exit_reason") == "stop_loss":
        why.append("停損出場：核對進場後是否一路走弱、停損寬度是否合理")
    if "差" in str(stops(t, close).get("出場價對觸發線") or ""):
        why.append("出場價劣於停損線，回測若假設停損價成交會高估")
    hot = tech["5日漲跌%"]
    if hot is not None and hot * sg >= 10:
        why.append(f"進場前 5 日已{'漲' if sg > 0 else '跌'} {abs(hot):.1f}%，檢查是否追價")
    if tech["均線"]["MA20"] and tech["收盤"] and (tech["收盤"] - tech["均線"]["MA20"]) * sg < 0:
        why.append("進場時價格在 20 日均線逆向側")
    return {"編號": t["id"], "代碼": s, "名稱": t.get("name"), "類別": ls.bucket(t), "策略": t.get("strategy_tag") or "未分類", "來源": ls.trigger(t.get("trigger_source")),
            "狀態": state, "進場日": d10(t.get("entry_date")) if st != "pending" else None, "進場價": e if st != "pending" else None, "股數張": sh, "決策時點": dec,
            "買賣原因": {"進場": t.get("select_reason"), "出場": EXIT_ZH.get(t.get("exit_reason"), t.get("exit_reason")) if today_out else None},
            "損益": pnl, "停利停損": stops(t, close), "當日行情": "有收盤價" if close else "缺收盤價", "當日收盤": close,
            "大盤環境": env, "美股": us, "產業": ind, "個股技術": tech, "新聞": nw, "檢討重點": why, "缺漏": miss}


# ---------------------------------------------------------------- 對照試算（只看紀錄，不改交易）
def _closed90(trades, day, kinds):
    a = (date.fromisoformat(day) - timedelta(days=89)).isoformat()
    return [t for t in trades if t.get("status") == "closed" and ls.kind(t) in kinds and t.get("entry_date") and t.get("exit_date")
            and d10(t["entry_date"]) <= d10(t["exit_date"]) and a <= d10(t["exit_date"]) <= day and ls.net_pnl(t) is not None]


def pause_trial(trades, day):
    """近 20 筆（至少 10）合計虧損且勝率 <45% 就跳過新倉的試算；只用進場日前已出場的單，原倉照常供學習。"""
    g = defaultdict(list)
    for t in _closed90(trades, day, ("swing_bt", "intraday")):
        g[(ls.bucket(t), t.get("strategy_tag") or "未分類")].append(t)
    out = []
    for (b, tag), xs in sorted(g.items()):
        xs.sort(key=lambda t: (t["exit_date"], str(t["id"])))

        def pause(cut):
            v = [ls.net_pnl(t) for t in xs if d10(t["exit_date"]) < cut][-20:]
            return len(v) >= 10 and sum(v) < 0 and sum(x > 0 for x in v) / len(v) < .45
        skip = [ls.net_pnl(x) for x in xs if pause(d10(x["entry_date"]))]
        out.append({"類別": b, "策略": tag, "次日試算": "跳過新倉" if pause((date.fromisoformat(day) + timedelta(days=1)).isoformat()) else "跟隨原版",
                    "可評估平倉": len(xs), "模擬略過": len(skip), "避開虧損筆數": sum(x < 0 for x in skip), "錯過獲利筆數": sum(x > 0 for x in skip),
                    "不補位損益差": round(-sum(skip))})
    return out


def concentration(trades, day):
    """新波段每策略同時最多三筆的試算；同日先進後出，不遞補。"""
    a, g = (date.fromisoformat(day) - timedelta(days=89)).isoformat(), defaultdict(list)
    for t in trades:
        e, x = d10(t.get("entry_date")), d10(t.get("exit_date"))
        if ls.kind(t) != "swing_bt" or t.get("status") not in ("holding", "closed") or not e or e > day:
            continue
        if t["status"] == "closed" and (not x or x < max(a, e)):
            continue
        g[t.get("strategy_tag") or "未分類"].append((e, t["id"], x if t["status"] == "closed" and x <= day else "9999-12-31", t))
    out = []
    for tag, xs in sorted(g.items()):
        held, orig, skip, peak = [], [], [], 0
        for e, _, end, t in sorted(xs, key=lambda z: z[:2]):
            orig, held = [z for z in orig if z >= e], [z for z in held if z >= e]
            orig.append(end)
            peak = max(peak, len(orig))
            if e >= a and len(held) >= 3:
                skip.append((end, t))
            else:
                held.append(end)
        done = [num(t["realized_pnl"]) for end, t in skip if end <= day and num(t.get("realized_pnl")) is not None]
        out.append({"策略": tag, "原倉最高同時筆數": peak, "略過已平倉": len(done), "略過未結算或缺值": len(skip) - len(done), "略過獲利": sum(x > 0 for x in done),
                    "不補位損益差": round(-sum(done)), "次日可用名額": max(0, 3 - sum(z > day for z in held))})
    return out


# ---------------------------------------------------------------- 組報告
def review(day, trades, index=(), news=(), prices=(), factors=(), sectors=None, us=(), runs=(), closed=()):
    """closed：已知休市日（含颱風假）。快照在休市日可能誤建沒有價格的列，不算交易日。"""
    date.fromisoformat(day)
    prices = [r for r in prices if d10(r["trade_date"]) not in closed]
    cut, px, flags = at(day, CUTOFF), Prices(prices), []
    tx = next((x for x in index if isinstance(x, dict) and d10(x.get("date")) == day and x.get("final") is True and num(x.get("change_pct")) is not None
               and (not x.get("saved_at") or (stamp(x["saved_at"]) and stamp(x["saved_at"]) <= cut))), {})
    if not tx:
        flags.append("當日大盤收盤未確認或未保存")
    if closed and px.days:   # 整天沒有快照列的平日：均線與漲跌會跨過它，必須說明
        d0, d1 = max(date.fromisoformat(px.days[0]), date.fromisoformat(day) - timedelta(days=90)), date.fromisoformat(day)
        gone = [x for x in ((d0 + timedelta(days=i)).isoformat() for i in range((d1 - d0).days)) if date.fromisoformat(x).weekday() < 5 and x not in closed and x not in px.days]
        if gone:
            flags.append("行情快照整天沒有資料：" + "、".join(gone) + "（均線與漲跌以其餘交易日計算）")
    c = dict(news=list(news), factors=list(factors), sectors=sectors or {}, us=list(us), runs=list(runs), taiex=tx)
    view, seen = [], set()
    for t in sorted(trades, key=lambda t: t["id"]):
        v = None if t["id"] in seen else as_of(t, day, cut)
        seen.add(t["id"])
        if v and (v["status"] != "closed" or d10(v["exit_date"]) == day):
            view.append(one(v, day, cut, c, px))
    live = [x for x in view if x["狀態"] != "次日掛單"]
    miss = sorted({x["代碼"] for x in live if not x["當日收盤"]})
    if miss:
        flags.append(f"缺當日收盤價 {len(miss)}/{len({x['代碼'] for x in live})} 檔，暫停價格歸因：" + ",".join(miss))
    n_day = sum(1 for k in px.c if k[1] == day)
    if prices and not n_day:
        flags.append("當日行情快照收盤價全數缺漏（不是個股停牌）")
    done = [t for t in trades if t.get("status") == "closed" and d10(t.get("exit_date")) == day]
    p = ls.split(done)
    tot = ls.summarize(p["performance"]) if p["performance"] else None
    if p["invalid"]:
        flags.append("已平倉但缺損益：" + ",".join(str(t["id"]) for t in p["invalid"]))
    g = defaultdict(list)
    for t in ls.performance_rows(_closed90(trades, day, tuple(ls.KIND))):
        g[(ls.bucket(t), t.get("strategy_tag") or "未分類")].append(t)
    stats = []
    for (b, tag), xs in sorted(g.items()):
        m = ls.summarize(xs)
        n, v = m["筆數"], m["扣成本損益"]
        stats.append({"類別": b, "策略": tag, "筆數": n, "勝": m["勝"], "勝率%": m["勝率%"], "扣成本勝率%": m["扣成本勝率%"], "帳面損益": m["損益"], "扣成本損益": v,
                      "檢討": "累積樣本" if n < 10 else "檢查虧損來源" if v < 0 else "保留觀察"})
    return {"版本": 3, "日期": day, "資料截止": cut.isoformat(), "大盤": {"漲跌%": num(tx.get("change_pct")), "收盤": num(tx.get("close")), "來源": tx.get("src")},
            "美股（當日開盤前）": _us_at(c["us"], at(day, "09:00")), "缺漏": flags,
            "當日彙總": {"平倉筆數": len(p["performance"]), "影子單筆數": len(p["shadow"]), "勝": tot["勝"] if tot else 0, "負": tot["負"] if tot else 0,
                     "帳面損益": tot["損益"] if tot else 0, "扣成本損益": tot["扣成本損益"] if tot else 0, "續抱": sum(x["狀態"] in ("續抱", "進場") for x in live)},
            "交易": live, "次日掛單": [x for x in view if x["狀態"] == "次日掛單"], "近90日": stats,
            "暫停試算": pause_trial(trades, day), "集中度試算": concentration(trades, day),
            "說明": "只做模擬檢討，未修改任何規則。新聞可得時間＝發布與擷取較晚者；晚於決策時點者只列事後資訊，不作為買賣原因。"}


# ---------------------------------------------------------------- 讀寫
def pages(make, size=1000):
    off = 0
    while True:
        b = make().range(off, off + size - 1).execute().data or []
        yield from b
        off += len(b)
        if len(b) < size:
            return


def collect(sb, day):
    D = date.fromisoformat(day)
    cut = at(day, CUTOFF)
    back = lambda n: (D - timedelta(days=n)).isoformat()
    cols = ("id,symbol,name,entry_date,entry_price,shares,def_line,take_profit,status,exit_date,exit_price,exit_reason,realized_pnl,realized_roi,"
            "created_at,side,select_reason,trigger_source,trade_type,strategy_tag")

    def tbl(status):
        return sb.table("system_portfolio").select(cols).eq("status", status)
    trades = list(pages(lambda: tbl("closed").gte("exit_date", back(89)).order("id")))
    trades += list(pages(lambda: tbl("holding").order("id"))) + list(pages(lambda: tbl("pending").order("id")))
    act = [v for v in (as_of(t, day, cut) for t in trades) if v and (v["status"] != "closed" or d10(v["exit_date"]) == day)]
    syms = sorted({str(t["symbol"]) for t in act})
    decs = [x for x in (stamp(decision(t)["時間"]) for t in act) if x]

    def cfg(k):
        r = sb.table("system_config").select("config_value").eq("config_key", k).limit(1).execute().data
        v = r[0]["config_value"] if r else {}
        return json.loads(v) if isinstance(v, str) and v.strip() else (v or {})
    from tw_calendar import CLOSED as closed   # 2026 部分與排程清單相同
    snap = "symbol,trade_date,close_price,trading_volume"
    # 個股歷史（均線、近高）＋訊號日前後的全市場截面（產業漲跌）
    prices = list(pages(lambda: sb.table("twse_market_snapshot").select(snap).in_("symbol", syms).gte("trade_date", back(230)).lte("trade_date", day)
                        .order("trade_date").order("symbol"))) if syms else []
    prices = [r for r in prices if d10(r["trade_date"]) not in closed]
    ds = sorted({d10(r["trade_date"]) for r in prices})
    want = {day}
    for t in decs:
        s = signal_day(Prices(prices), t)
        if s:
            want |= set(ds[max(0, ds.index(s) - 1):ds.index(s) + 1])
    have = {(str(r["symbol"]), d10(r["trade_date"])) for r in prices}
    for d in sorted(want):
        prices += [r for r in pages(lambda: sb.table("twse_market_snapshot").select(snap).eq("trade_date", d).order("symbol")) if (str(r["symbol"]), d10(r["trade_date"])) not in have]
    first = min(decs).date().isoformat() if decs else day
    news, factors = [], []
    if syms:
        n0 = (date.fromisoformat(first) - timedelta(days=NEWS_DAYS)).isoformat() + "T00:00:00+08:00"
        news = list(pages(lambda: sb.table("news_items").select("id,title,symbols,published_at,fetched_at,source").overlaps("symbols", syms).gte("published_at", n0).order("id")))
        factors = list(pages(lambda: sb.table("factor_snapshot").select("trade_date,symbol,f_ma_position,f_volume_ratio,created_at").in_("symbol", syms)
                             .gte("trade_date", first).lte("trade_date", day).order("id")))
    us = [{"avail": r["generated_at"], "date": d10(r["brief_date"]) + " 早盤", "text": r["brief"]["us_line"], "src": "早盤情報"}
          for r in pages(lambda: sb.table("premarket_brief").select("brief_date,generated_at,brief").gte("brief_date", (date.fromisoformat(first) - timedelta(days=6)).isoformat())
                         .lte("brief_date", day).order("brief_date")) if isinstance(r.get("brief"), dict) and r["brief"].get("us_line")]
    runs = list(pages(lambda: sb.table("system_run_log").select("run_date,stage,note,created_at").in_("stage", ["gate", "bt_nightly"]).gte("run_date", first)
                      .lte("run_date", day).order("id")))
    return review(day, trades, [cfg("taiex_last")], news, prices, factors, (cfg("sector_map_v1") or {}).get("map") or {}, us, runs, closed)


class ReadOnly:
    """唯讀預覽用連線：任何寫入一律拒絕。"""
    read_only = True

    def __init__(self, sb):
        self._sb = sb

    def table(self, t):
        return _ReadQuery(self._sb.table(t))


class _ReadQuery:
    def __init__(self, q):
        self._q = q

    def __getattr__(self, name):
        if name in ("insert", "update", "upsert", "delete"):
            raise RuntimeError("唯讀預覽不得寫入")
        a = getattr(self._q, name)
        if not callable(a):
            return a

        def call(*args, **kw):
            r = a(*args, **kw)
            return r if name == "execute" else _ReadQuery(r)
        return call


def _ids(sb, key):
    return [r["id"] for r in (sb.table(TABLE).select("id").eq("summary", key).order("id").execute().data or [])]


def load_report(sb, day):
    r = sb.table(TABLE).select("report").eq("summary", PREFIX + day).order("id").limit(1).execute().data
    return r[0]["report"] if r else None


def save(sb, report, run_id="", base=None):
    """只寫私有表 ui_selftest_reports：同一檢討日一列，由資料庫函式鎖定、比版次後寫入，再回讀；不符就失敗。

    base＝計算報告「之前」取得的 paper_ledger.base()；含帳本的報告必須提供。資料庫未安裝保護時拒絕寫入。"""
    import paper_ledger
    if getattr(sb, "read_only", False) or report.get("預覽"):
        raise RuntimeError("預覽不寫入")
    day = date.fromisoformat(report["日期"]).isoformat()
    json.dumps(report, allow_nan=False)
    out = paper_ledger.put(sb, report, run_id, base)
    if len(_ids(sb, PREFIX + day)) != 1 or load_report(sb, day) != json.loads(json.dumps(report)):
        raise RuntimeError("review write not verified")
    return out


def forward_section(sb, day, day_input, activation, today, closed):
    """三帳前瞻段。拒絕推進時不擋當日檢討；本日已有帳本就原樣保留。"""
    import paper_forward as pf
    try:
        return pf.section(sb, day, day_input, activation, today, closed)
    except pf.A.ReplayNeeded as e:
        old = (load_report(sb, day) or {}).get("前瞻") or {}
        return old if old.get("帳") or old.get("狀態") == pf.ADVANCED else {"版本": pf.VERSION, "狀態": "拒絕推進", "原因": str(e)}


def verify_closures(sb, days):
    """人工填的臨時停市日若其實有成交行情，就拒絕：不可用「停市」跳過漏跑的交易日。"""
    import paper_ledger
    for d in sorted(days):
        date.fromisoformat(d)
        rows = sb.table("twse_market_snapshot").select("close_price,trading_volume").eq("trade_date", d).order("symbol").limit(1000).execute().data or []
        n = sum(bool(num(r.get("close_price")) and num(r.get("trading_volume"))) for r in rows)
        if n >= 100:
            raise paper_ledger.LedgerError(f"{d} 有 {n} 檔成交行情，不是休市日，不得用臨時停市跳過")


# ---------------------------------------------------------------- 呈現
def _v(x, suf=""):
    return "缺" if x is None else f"{x:,.2f}".rstrip("0").rstrip(".") + suf if isinstance(x, (int, float)) else str(x)


def detail_rows(x):
    """單筆明細 → [(項目, 內容)]，畫面與匯出共用。"""
    d, p, s, i, t, u, n = x["決策時點"], x["損益"], x["停利停損"], x["產業"], x["個股技術"], x["美股"], x["新聞"]
    hm = lambda v: "不明" if not v else str(v)[:16].replace("T", " ")
    rows = [("決策時點", f"{hm(d['時間'])}（{d['說明']}）"), ("進場", f"{x['進場日'] or '尚未成交'}｜價 {_v(x['進場價'])}｜{_v(x['股數張'])} 張"),
            ("進場原因", x["買賣原因"]["進場"] or "缺"), ("出場原因", x["買賣原因"]["出場"] or "—"),
            ("損益", f"已實現 {_v(p['已實現'])}（{p['口徑']}）｜報酬 {_v(p['報酬%'], '%')}｜扣成本 {_v(p['扣成本損益'])}" if x["狀態"] in ("出場", "當日進出")
             else "尚未成交" if x["狀態"] == "次日掛單" else f"未實現 {_v(p['未實現'])}（{p['口徑'] if p['未實現'] is not None else '缺收盤價，不估算'}）"),
            ("停利停損", "｜".join(f"{k} {_v(v)}" for k, v in s.items())), ("大盤環境（決策當晚）", "；".join(x["大盤環境"]) or "缺"),
            ("美股（決策前）", f"{u['決策前']['日期']}：{u['決策前']['內容']}" if u["決策前"] else "缺"),
            ("美股（進場前，選股時尚未知道）", f"{u['進場前']['日期']}：{u['進場前']['內容']}" if u["進場前"] else "缺或不適用"),
            ("產業", f"{i['名稱'] or '缺'}｜{i['資料日'] or '缺'} 平均 {_v(i['平均漲跌%'], '%')}（有效 {i['有效檔數']}/{_v(i['族群檔數'])} 檔），全市場平均 {_v(i['全市場平均%'], '%')}"),
            ("個股技術（訊號日）", f"{t['資料日'] or '缺'} 收盤 {_v(t['收盤'])}｜當日 {_v(t['當日漲跌%'], '%')}｜5日 {_v(t['5日漲跌%'], '%')}｜"
             + "、".join(f"{k} {_v(v)}" for k, v in t["均線"].items()) + f"｜量比 {_v(t['量比20日'])}｜距120日高 {_v(t['距120日高%'], '%')}｜系統均線分 {_v(t['系統均線分'])}"),
            ("決策前可得新聞", "；".join(f"[{hm(z['可得時間'])}] {z['標題']}" for z in n["決策前可得"]) or "查無匹配"),
            ("事後資訊（不可當進場原因）", "；".join(f"[{hm(z['可得時間'])}｜{z['時點']}] {z['標題']}" for z in n["事後資訊"]) or "查無匹配"),
            ("檢討重點", "；".join(x["檢討重點"]) or "追蹤原方案"), ("缺漏", "；".join(x["缺漏"]) or "無")]
    return rows


def _brief(x):
    return {"代碼": x["代碼"], "名稱": x["名稱"], "類別": x["類別"], "狀態": x["狀態"], "進場日": x["進場日"], "進場價": _v(x["進場價"]), "已實現": _v(x["損益"]["已實現"]) if x["狀態"] in ("出場", "當日進出") else "—",
            "未實現": _v(x["損益"]["未實現"]) if x["狀態"] in ("續抱", "進場") else "—", "停損線": _v(x["停利停損"]["停損線"]), "停利線": _v(x["停利停損"]["停利線"]),
            "出場原因": x["買賣原因"]["出場"] or "—", "行情": x["當日行情"], "決策前新聞": x["新聞"]["決策前篇數"], "事後新聞": x["新聞"]["事後篇數"]}


def to_markdown(r):
    esc = lambda v: str(v).replace("|", "｜").replace("\n", " ")

    def tab(rows):
        if not rows:
            return ["（無）", ""]
        k = list(rows[0])
        return ["| " + " | ".join(k) + " |", "|" + "---|" * len(k)] + ["| " + " | ".join(esc(x[c]) for c in k) + " |" for x in rows] + [""]
    a, u = r["當日彙總"], r["美股（當日開盤前）"]
    L = [f"# 模擬倉每日檢討 {r['日期']}", "", r["說明"], "", f"- 資料截止：{r['資料截止']}", f"- 加權指數：{_v(r['大盤']['漲跌%'], '%')}（收盤 {_v(r['大盤']['收盤'])}）",
         f"- 美股（當日開盤前最近）：{u['日期'] + '：' + u['內容'] if u else '缺'}",
         f"- 當日平倉 {a['平倉筆數']} 筆（{a['勝']} 勝 {a['負']} 負），帳面 {_v(a['帳面損益'])} 元、扣成本 {_v(a['扣成本損益'])} 元；續抱 {a['續抱']} 筆；影子單 {a['影子單筆數']} 筆", ""]
    L += ["**資料缺漏**", ""] + [f"- {w}" for w in r["缺漏"] or ["無"]] + ["", "## 當日總表", ""] + tab([_brief(x) for x in r["交易"]])
    for title, xs in (("逐筆檢討", r["交易"]), ("次日掛單", r["次日掛單"])):
        L += [f"## {title}", ""]
        for x in xs:
            L += [f"### {x['代碼']} {x['名稱'] or ''}｜{x['類別']}｜{x['狀態']}", ""] + [f"- **{k}**：{esc(v)}" for k, v in detail_rows(x)] + [""]
        if not xs:
            L += ["（無）", ""]
    L += ["## 近 90 日已平倉策略", ""] + tab(r["近90日"]) + ["## 對照試算（事後診斷，不自動套用）", "", "近 20 筆轉弱就暫停新倉", ""] + tab(r["暫停試算"]) + ["每策略同時最多三筆", ""] + tab(r["集中度試算"])
    return "\n".join(L)


def render(sb, st):
    if st.session_state.get("user_role") != "admin" or sb is None:
        return
    with st.expander("模擬倉每日檢討", expanded=True):
        when = st.date_input("檢討日", value=(datetime.now(TZ) - timedelta(hours=23)).date(), key="paper_review_day")
        try:
            r = load_report(sb, when.isoformat())
            if not r or "當日彙總" not in r:
                st.info("這一天還沒有檢討報告（排程尚未啟用，或當日無交易）。")
                return
            f = r.get("前瞻") or {}
            s, u = r["當日彙總"], r["美股（當日開盤前）"]
            st.caption(r["說明"])
            m = [*st.columns(2), *st.columns(2)]   # 四欄一排在 1440 寬會把勝負數截成刪節號
            m[0].metric("加權指數", _v(r["大盤"]["漲跌%"], "%"))
            m[1].metric("平倉（勝／負）", f"{s['平倉筆數']}（{s['勝']}／{s['負']}）")
            m[2].metric("扣成本損益", _v(s["扣成本損益"]))
            m[3].metric("續抱", f"{s['續抱']} 筆")
            st.text("美股（開盤前最近）：" + (u["日期"] + "：" + u["內容"] if u else "缺"))
            for w in r["缺漏"]:
                st.warning(w)
            allx = r["交易"] + r["次日掛單"]
            if allx:
                st.dataframe([_brief(x) for x in allx], hide_index=True, width="stretch")
                k = st.selectbox("逐筆檢討", range(len(allx)), format_func=lambda i: f"{allx[i]['代碼']} {allx[i]['名稱'] or ''}｜{allx[i]['狀態']}｜{allx[i]['類別']}", key="paper_review_pick")
                st.dataframe([{"項目": a_, "內容": str(b_)} for a_, b_ in detail_rows(allx[k])], hide_index=True, width="stretch",
                             column_config={"內容": st.column_config.TextColumn(width="large")})
            st.write(f"三帳前瞻｜{f.get('狀態', '尚未啟用')}｜起算日 {f.get('起算日') or '未啟用'}｜首個成功推進日 {f.get('首個成功推進日') or '尚無'}")
            if f.get("原因"):
                st.warning(f"三帳未推進：{f['原因']}")
            if f.get("資料警示"):
                st.warning(f"三帳有 {len(f['資料警示'])} 筆持倉凍結或缺價，期間不判出場、不估值")
                st.dataframe(f["資料警示"], hide_index=True, width="stretch")
            if f.get("彙總"):
                st.dataframe(list(f["彙總"].values()), hide_index=True, width="stretch")
            st.write("近 90 日已平倉策略")
            st.dataframe(r["近90日"], hide_index=True, width="stretch")
            st.write("對照試算｜事後診斷，不自動套用")
            st.dataframe(r["暫停試算"], hide_index=True, width="stretch")
            st.dataframe(r["集中度試算"], hide_index=True, width="stretch")
            st.download_button("下載本日檢討", to_markdown(r), file_name=f"paper_review_{r['日期']}.md", key="paper_review_dl")
        except Exception as e:  # noqa: BLE001
            print(f"[每日檢討] 讀取失敗：{type(e).__name__}")
            st.warning("檢討讀取失敗，請檢查當日報告及連線。")


def main():
    """手動執行入口。公開日誌只印日期與筆數，不印代號與損益。

    REVIEW_WRITE=1 才寫入私有表；否則唯讀預覽（REVIEW_OUT 可指定把報告存成本機檔）。
    FORWARD_AUTO=1 由私有模組（private_code 載入）抓行情、驗證並組當日輸入，或用 FORWARD_INPUT 指定 JSON 檔；
    FORWARD_ACTIVATION＝三帳啟用日（只在首次啟用需要）；FORWARD_CLOSED＝臨時停市日（逗號分隔）。
    REVIEW_ARCHIVE=1 另存一份到私有 Storage（45 天清理之外）。
    """
    import os
    from supabase import create_client
    import paper_ledger
    env = lambda k: os.environ.get(k, "").strip()
    today = datetime.now(TZ).date().isoformat()
    day = env("REVIEW_DAY") or (datetime.now(TZ) - timedelta(hours=23)).date().isoformat()
    if date.fromisoformat(day).weekday() > 4:
        print("週末，不產生")
        return 0
    try:
        import tw_calendar
        extra = {x.strip() for x in env("FORWARD_CLOSED").split(",") if x.strip()}         # 臨時停市（颱風假）
        closed = tw_calendar.CLOSED | extra
        if int(day[:4]) not in tw_calendar.CLOSED_YEARS:
            print(f"警示：休市日曆未涵蓋 {day[:4]} 年，請補官方開休市日期表；本次不執行")
            return 2
        if day in closed:
            print("休市日，不產生")
            return 0
        sb = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
        write = env("REVIEW_WRITE") == "1"
        verify_closures(sb, extra)
        basis = paper_ledger.base(sb, day) if write else None      # 沒裝資料庫保護就在這裡停；基準必須早於任何帳本讀取
        if not write:
            sb = ReadOnly(sb)
        r = collect(sb, day)
        day_input, input_error = None, None
        if env("FORWARD_INPUT"):
            with open(env("FORWARD_INPUT"), encoding="utf-8") as f:
                day_input = json.load(f)
        elif env("FORWARD_AUTO") == "1":
            import db_archive
            import private_code
            private_code.load(sb, private_code.PIN)
            import paper_inputs
            try:
                day_input = paper_inputs.from_sources(sb, day, db_archive.storage_from_env(),
                                                      token=env("FINMIND_TOKEN").split(",")[0], closed=closed)
            except paper_inputs.InputError as e:
                input_error = str(e)                      # 原因只含檔數與日期，不含代號
                print(f"前瞻輸入驗證不過：{input_error}")
        activation = None if input_error else env("FORWARD_ACTIVATION") or None   # 輸入驗不過就不登記啟用日
        r["前瞻"] = forward_section(sb, day, day_input, activation, today, closed)
        if day_input is None and r["大盤"]["漲跌%"] is None and not r["當日彙總"]["平倉筆數"] and not any(x["狀態"] == "進場" for x in r["交易"]):
            print("當日無確認收盤也無交易異動，不寫入")
            return 2 if input_error else 0
        if env("REVIEW_OUT"):
            with open(env("REVIEW_OUT"), "w", encoding="utf-8") as f:
                json.dump(r, f, ensure_ascii=False, indent=1)
        if write:
            save(sb, r, env("GITHUB_RUN_ID"), base=basis)
            if env("REVIEW_ARCHIVE") == "1":
                import db_archive
                store = db_archive.storage_from_env()
                for path in paper_ledger.archive_missing(sb, store):      # 含先前封存失敗的日子；路徑只含日期與內容雜湊
                    print(f"封存 {path}")
                print(f"舊列瘦身 {len(paper_ledger.slim(sb, store)['slimmed'])} 列")
    except paper_ledger.LedgerError as e:                             # 訊息只含日期與原因
        print(f"每日檢討未寫入：{e}")
        return 1
    except Exception as e:  # noqa: BLE001
        print(f"每日檢討失敗：{type(e).__name__}")
        return 1
    print(f"每日檢討 {day}｜交易 {len(r['交易'])}｜掛單 {len(r['次日掛單'])}｜缺漏 {len(r['缺漏'])}｜前瞻 {r['前瞻']['狀態']}｜{'已寫入' if write else '預覽未寫入'}")
    frozen = len(((r["前瞻"].get("當日") or {}).get("base") or {}).get("alerts") or [])
    if frozen:
        print(f"警示：原版帳 {frozen} 筆持倉因公司行動凍結，需查證")
    return 2 if r["前瞻"]["狀態"] == "拒絕推進" or input_error else 0


if __name__ == "__main__":
    raise SystemExit(main())
