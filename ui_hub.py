# -*- coding: utf-8 -*-
"""【R71】整合入口：把散在「策略回測」頁的績效面板與研究面板，收成「績效中心」「研究中心」兩個分頁。
只負責導覽與口徑說明，不查資料、不算數字；畫面沿用 dashangdao.py 原本的面板函式（由 _lazy_panel 決定哪一個要畫）。
預設關閉；開啟方式：Streamlit secrets [radar_secrets] unified_centers = "1"，或環境變數 WARROOM_UNIFIED_CENTERS=1。
關閉時不增加任何畫面元素；原本的「策略回測」頁在開啟後仍完整保留。

要加新面板（例如統一口徑的總覽、每日檢討）：在 dashangdao.py 照現有寫法用 _lazy_panel(標題, 鍵) 包起來，
再到 HUBS 加一列 Panel；私人面板的鍵同時要列進 dashangdao.ADMIN_ONLY_PANELS。"""
import os
from collections import namedtuple

import streamlit as st

Panel = namedtuple("Panel", "key label scope private")

HUBS = {
    "績效中心": [
        Panel("lz_paper_daily", "每日檢討",
              "指定日的平倉、續抱與次日掛單逐筆檢討。新聞與行情只取決策當時已能取得的；缺資料會標示，不估算。"
              "只讀已產生的報告，不改交易。", True),
        Panel("lz_952c4d61", "勝率報表",
              "已平倉，依類別（含多空）× 自動／人工分列。已排除進場即出場假單；當沖影子單列在最後、不計績效。"
              "舊波段與當沖帳面未扣成本，跨類別請比『扣成本』欄（推估）。隔日沖另計。", True),
        Panel("lz_df155485", "模擬倉",
              "已平倉依舊波段、新波段、當沖各分多空，另有持倉與操作按鈕。已排除進場即出場假單，影子單不計入。"
              "跨類別請比『扣成本』欄（推估）。", True),
        Panel("lz_b5bc8cda", "累計損益",
              "已平倉損益金額依出場日加總後累計，可篩模式／觸發方式／方向。已排除進場即出場假單，影子單不計入（可單獨選看）。"
              "淨損益、勝率、回撤與曲線取自同一批扣成本列（推估），算不出的列不計；帳面欄只供對帳。最大回撤是金額。", True),
        Panel("lz_4f4d7af2", "風險體檢",
              "已平倉報酬率（推估扣成本後）直接相加，單位是點，不是帳戶報酬。已排除進場即出場假單，影子單不計入。"
              "「風報比」是平均賺 ÷ 平均賠，跟累計損益頁的「獲利因子」（總賺 ÷ 總賠）不是同一個數字。", True),
        Panel("lz_strategy_monitor", "偏離監控",
              "只看回測規則的已平倉單，跟 5 年回測勝率比較；由排程每晚算好，這裡只讀結果。", True),
    ],
    "研究中心": [
        Panel("lz_bt_lab", "自助回測",
              "5 年重建分數資料集，可設進場分數、出場方式、成本；扣成本後判定。不含模擬倉實際成交。", True),
        Panel("lz_3a0fff09", "訊號實驗室",
              "指定股票池即時抓歷史價，量測訊號後 3／10 日漲跌與命中率。沒有出場規則，也沒扣交易成本，"
              "不能當成實際交易勝率。", False),
        Panel("lz_bcb57346", "情報與選股",
              "情報發布後 3／10／20 日報酬，以及手動加入與系統加入標的的比較；不是實際成交損益。", True),
    ],
}
_NAV = {"績效中心": "📈 績效中心", "研究中心": "🧪 研究中心"}
_ON = ("1", "true", "yes", "on")
_STATE = "_ui_hub"
HOST_SECTION = "策略回測"   # 面板程式都在這個分類底下


def enabled():
    if str(os.environ.get("WARROOM_UNIFIED_CENTERS", "")).strip().lower() in _ON:
        return True
    try:
        return str(st.secrets["radar_secrets"].get("unified_centers", "")).strip().lower() in _ON
    except Exception:  # noqa: BLE001  沒有 secrets 就當作關閉
        return False


def panels(hub, admin):
    return [p for p in HUBS.get(hub, ()) if admin or not p.private]


def resolve(nav, admin, on):
    """回傳（實際要跑的分類, 目前中心或 None）。沒開啟、或沒有任何可看面板時，中心一律是 None。"""
    if on and panels(nav, admin):
        return HOST_SECTION, nav
    return nav, None


def nav_options(base, admin):
    if not enabled():
        return base
    at = next((i + 1 for i, o in enumerate(base) if HOST_SECTION in o), len(base))
    # 績效中心整個是私人頁：唯讀連入口都不顯示
    return base[:at] + [_NAV[h] for h in HUBS if panels(h, admin)] + base[at:]


def enter(nav, admin):
    """每次整頁執行時呼叫一次：記住目前中心，回傳實際要跑的分類。"""
    nav, hub = resolve(nav, admin, enabled())
    if hub:
        st.session_state[_STATE] = hub
    else:
        st.session_state.pop(_STATE, None)
    return nav


def active():
    return st.session_state.get(_STATE)


def is_selected(key):
    """中心頁裡這個面板是不是目前選中的。"""
    ps = {p.label: p for p in HUBS.get(active(), ())}
    p = ps.get(st.session_state.get(f"ui_hub_pick_{active()}"))
    return bool(p and p.key == key)


def render_header(admin):
    """中心頁的標題、面板選單與口徑說明（面板本體由各自的函式接著畫）。"""
    hub = active()
    if not hub:
        return
    ps = panels(hub, admin)
    st.markdown(f"## {_NAV[hub]}")
    pick = st.radio("選擇要看的內容", [p.label for p in ps], horizontal=True, key=f"ui_hub_pick_{hub}",
                    label_visibility="collapsed")
    st.caption("📏 口徑：" + next(p.scope for p in ps if p.label == pick))
