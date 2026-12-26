#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""【R76-C】戰卡 HTML：本益比不可用時一定出現「無法判定」，不寫虧損、不留空白讓人以為安全。只取出畫卡函式來跑，不需 streamlit。"""
import ast
import re

import types

import pandas as pd

import pe_quality as Q


class NS(dict):
    """卡片用到的其他格式化函式與本題無關，一律給空字串。"""
    def __missing__(self, k):
        if k.startswith("__") or hasattr(__import__("builtins"), k):
            raise KeyError(k)
        return lambda *a, **kw: ""


ns = NS(st=types.SimpleNamespace(session_state={}), esc=str, pe_quality=Q, PE_FAIR_MULT=15.0, PE_DREAM_MULT=20.0, YIELD_DEF_RATE=0.05, get_industry_pe_stats=lambda: {},
        fetch_industry_map=lambda: ({}, {}), safe_float=lambda v, d=0.0: float(v or d), is_admin=lambda: False,
        score_zone1_fundamental=lambda *a, **k: ("", "#888", ""), score_zone2_technical=lambda *a, **k: ("", "#888", ""),
        get_latest_big_holder_ratio=lambda s: (None, None, None), get_big_holder_trend=lambda s: (None, 0, None),
        apply_timeframe_resonance=lambda v, *a, **k: (v, ""), score_zone3_chips=lambda *a, **k: ("", "#888", ""), __builtins__=__builtins__)
tree = ast.parse(open("dashangdao.py", encoding="utf-8").read())
exec(compile(ast.Module([n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "render_stock_card_ui"], []), "card", "exec"), ns)

today = pd.Timestamp.now(tz="Asia/Taipei").strftime("%Y-%m-%d")
prev = (pd.Timestamp(today) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")


def q(*rows):
    return Q.describe_pe_history(pd.DataFrame([{"date": d, "PER": p} for d, p in rows]))


BASE = {"code": "0000", "name": "合成股", "price": 100.0, "gain": 0.0, "value_score": 90, "landmine": False, "rev_yoy": -1.0, "rev_mom": 0.0,
        "pe": 25.0, "eps": 4.0, "eps_source": "pe_inverse", "pe_hist_ok": True, "pe_percentile": 50.0, "score": 0, "signal_text": "⚖️ 中立震盪",
        "color_border": "#888", "signal_bg": "#000", "reasons": []}
for k in ("ma5 ma20 ma60 def_line atk_zone buffer_pct trail_stop bb_upper vol_ratio atr_val bias_val rsi_val f_buy t_buy d_buy f_5d t_5d f_10d "
          "t_10d margin_diff f_pct t_pct f_5d_pct t_5d_pct f_10d_pct t_10d_pct high_20 fair_price dream_price cheap_price def_price div_yield big_holder vol").split():
    BASE[k] = 1.0


def html(quality, **k):
    return ns["render_stock_card_ui"](dict(BASE, pe_quality=quality, **k))


for name, quality in {"空白": q((prev, 80), (today, None)), "零": q((prev, 80), (today, 0)), "負": q((today, -2)), "衝突": q((today, 10), (today, 40)),
                      "沒有紀錄": None}.items():
    h = html(quality)
    assert "地雷無法判定" in h and "官方本益比無法判定" in h, name
    assert not re.search("公司目前無正EPS|（虧損", h), name
    h = html(quality, landmine=True)
    assert "依較早本益比" in h and "基本面地雷警告" in h, name
ok = html(q((today, 25)))
assert "地雷無法判定" not in ok and "官方本益比無法判定" not in ok
none = html(q((today, 0)), eps=0, pe=0, pe_hist_ok=False)
assert "無正EPS" not in none and "虧損或" not in none and "無法判定" in none, "無 EPS"
print("✅ 通過")
