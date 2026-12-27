"""
dashangdao_helpers.py
──────────────────────
【R98續110新增，深層系統檢視：dashangdao.py拆檔第一階段】

這裡收錄的是從dashangdao.py搬出來的「純函式」——不呼叫st.*、不碰
session_state、不依賴dashangdao.py自己專屬的全域變數（如SUPABASE_CONN/
SQLITE_CONN這類連線物件）、也不呼叫任何還留在dashangdao.py裡的其他函式。

篩選方法：不是憑肉眼判斷，是用Python直譯器編譯後的`__code__.co_names`
（這是Python自己分辨「區域變數 vs 全域變數」的權威依據，比自己手刻的
AST掃描可靠——手刻的方法在這次搬移前實際踩過兩次坑：一次漏抓
try/except區塊裡的全域賦值，一次把函式內部的區域變數誤判成全域依賴）。
每一個搬過來的函式都逐一驗證：①零全域變數依賴 ②零呼叫其他dashangdao
專屬函式 ③零st.*/session_state引用，三個條件同時成立才搬。

這只是拆檔的第一階段（39個函式，約1,080行），dashangdao.py主體的UI渲染
流程（st.markdown/st.button照頁面順序執行的部分）完全沒有動，那部分
風險太高，這次不處理。
"""
import html
import json
import math
import os
import random
import re
import queue
import tempfile
import time
import threading
import sqlite3
import base64
from openai import OpenAI
import concurrent.futures
from datetime import datetime, date, time as dt_time, timedelta, timezone
import pandas as pd
import yfinance as yf
import streamlit as st
import broker_style as _bstyle   # 分點型態分類（純函式；排程端同一份）
from safe_html import esc         # 外部文字放進 HTML 前跳脫
import sector_map as _sector     # 族群對照／族群勝率統計（純函式；回測 backtest_sector.py 與實盤共用同一份分類）

from warroom_core import (
    DEF_LINE_ATR_MULT, _SESSION, fetch_market_turnover_ranking_with_value,
    get_threshold, TAIPEI_TZ, fetch_branch_data_with_fallback,
    get_dynamic_day_trader_brokers, check_day_trader_alert,
    FinMindAPIError, PE_LANDMINE, _finmind_get, _lookup_lagged_revenue,
    _lookup_point_in_time_ttm_eps, calculate_atr, compute_higher_high_low_streak,
    detect_attack_streak_reversal, detect_bollinger_overheat, determine_signal,
    fetch_day_trading_info, fetch_industry_map_raw, fetch_institutional_history,
    fetch_mops_history_df, fetch_pe_history, fetch_revenue_history_lagged,
    fetch_tpex_disposal_stocks, fetch_twse_attention_stocks, fetch_twse_disposal_stocks,
    safe_float, summarize_filter_backtest,
    # 【R98續110第四輪新增】
    _parse_holding_level_lower, check_disposal_attention_status,
    fetch_twii_price_history, fetch_twii_regime_history,
    compute_forward_return,
    # 【R98續110第七輪，遞迴稽核抓到的漏接】
    fetch_finnhub_quote, fetch_financial_health,
    # 【R98續110第八輪，遞迴稽核抓到的漏接】
    NIM_FALLBACK_MODELS, fetch_live_quotes_resilient,
    # 【R98續110第九輪】
    calc_intraday_vwap_from_bars, compute_buyer_seller_branch_diff_proxy, is_broker_date_fresh,
    evaluate_daytrade_recommendation, evaluate_order_book_pressure,
    evaluate_today_liquidity_by_avg, evaluate_vwap_position,
)

# 【R98續110新增，拆檔第三輪：依賴注入用的佔位符】
# 這幾個是Supabase/SQLite連線物件、FinMind多帳號輪替池——dashangdao.py
# 主畫面script流程裡也會直接用到，初始化沒辦法搬過來，改用依賴注入：
# dashangdao.py在自己完成初始化後，會把真正的值寫進這幾個名字
# (dashangdao_helpers.SQLITE_CONN = 真正的連線...)。Python函式查找全域
# 變數是在「被呼叫的當下」才查找，不是定義時就固定，所以只要注入發生在
# 「這個檔案裡的函式真正被呼叫之前」就完全正確，已用最小範例驗證過這個
# 模式可靠。
SQLITE_CONN = None
DB_LOCK = threading.Lock()
SUPABASE_ENABLED = False
SUPABASE_CONN = None
FINMIND_TOKENS = [""]
# 【R98續110第八輪新增，依賴注入用佔位符】
NVIDIA_API_KEY = ""
SHIOAJI_API_KEY = ""
SHIOAJI_SECRET_KEY = ""
TW_STOCK_NAMES = {}
GLOBAL_MARKET_CODES = []
SCAN_COMMAND_MAP = {}

# 這兩個是這個檔案內部自己完整的懶初始化單例，不需要注入，跟原本在
# dashangdao.py裡的行為完全一致（獨立的執行緒池/持久快取字典）。
_SB_CALL_EXECUTOR = None
_SMART_CACHE_STORE = {}

# 【R98續110新增，第四輪稽核抓到的漏接】跟dashangdao.py完全一樣的定義，
# 用dis模組精確稽核(區分真正的LOAD_GLOBAL跟方法呼叫的LOAD_ATTR/
# LOAD_METHOD)才抓到這兩個真正遺漏的依賴，不是猜的。
ERR_RATE_LIMIT = "[⛔ API限流]"
ERR_NO_DATA    = "[📭 官方未公佈]"
ERR_CONN       = "[🔌 連線失敗]"
ERR_PERMISSION = "[🔒 需付費方案]"

# 【R98續110第七輪，用遞迴檢查巢狀lambda/內部函式的方式才抓到這批遺漏】
# 之前的稽核方法(dis.get_instructions只看外層code object的LOAD_GLOBAL)
# 沒看到藏在lambda裡的呼叫，例如
# `_smart_cached_call(..., lambda: _fetch_real_stock_data_impl(symbol))`
# ——lambda會被編譯成獨立的code object，不會出現在外層函式的co_names裡。
# 這裡補上USER_STATE_KEY(單純字串常數)跟四個自成一體的單例變數(dict/Lock，
# 跟_SB_CALL_EXECUTOR/_SMART_CACHE_STORE同一種模式，內部函式自己lazy
# 初始化用，不需要依賴注入)。
USER_STATE_KEY = "commander_main"
_EXT_HINT = {}
_YF_CIRCUIT_BREAKER = {'consecutive_fails': 0, 'open_until': 0}
_LAST_GOOD_LOCK = threading.Lock()
_LAST_GOOD_REVENUE = {}

# 【R98續110第八輪，直接複製的靜態常數——跟dashangdao.py完全一樣的
# 定義，這些值不涉及執行期狀態，不需要注入，複製一份保持同步即可】
SQLITE_DB_FILE = "54088_inst_history.db"
EXIT_REASON_ZH = {
    'stop_loss': '🔴 停損',
    'take_profit': '🟢 停利',
    'trail_stop': '📈 移動停利',
    'manual': '🧪 手動平倉',
    'duplicate_skip': '⏭️ 重複略過',
    'duplicate_holding_cleanup': '🧹 重複持倉清除',
    'duplicate_cleanup_0719': '🧹 歷史重複清理',
    'duplicate_closed_cleanup_0719': '🧹 歷史重複清理',
    'ma_break': '📉 跌破均線',
    'ma_reclaim': '📈 站回均線(空單回補)',
    'support_reached': '🧱 觸及支撐(空單獲利)',
    'resistance_reached': '🧱 觸及壓力',
    'time_stop': '⏱️ 時間停損',
    'morning_spike_exit': '🌅 早盤衝高出場',
    'hard_stop': '🔴 硬性停損',
    'intraday_force_exit_1325': '⏰ 13:25當沖強制出場',
}
PE_FAIR_MULT   = 15.0   # 合理本益比
PE_DREAM_MULT  = 20.0   # 樂觀本益比
YIELD_DEF_RATE = 0.05   # 殖利率防守價：以 5% 殖利率回推
NIM_PREFERRED_KEYWORDS = ["deepseek", "llama-3.3", "glm", "kimi", "qwen", "nemotron", "mistral"]
_OVERNIGHT_MACRO_MEM_CACHE = {"data": None, "fetched_ts": 0.0}
_OVERNIGHT_MACRO_MEM_TTL_SEC = 120  # 2分鐘內重複呼叫直接用記憶體，不重打8檔yfinance
USER_DB_FILE = "54088_database.json"

try:
    from streamlit.runtime.scriptrunner import add_script_run_ctx, get_script_run_ctx
except Exception:  # 舊版 Streamlit 相容
    def add_script_run_ctx(*a, **k): return None
    def get_script_run_ctx(*a, **k): return None


def fetch_market_turnover_ranking():
    """
    【R97改為薄包裝，本體已搬進warroom_core.py的
    fetch_market_turnover_ranking_with_value()】保留這個函式名稱與原本
    回傳格式（純代碼清單），既有呼叫端不用改。
    """
    return [c for c, _val, _ex in fetch_market_turnover_ranking_with_value()]


def _style_pnl_columns(df, cols):
    """
    【V160 新增】損益/報酬%欄位上色：紅=正（賺）、綠=負（賠），符合台股「紅漲綠跌」慣例。
    總指揮官回報：目前這些數字都沒有顏色，要一個個讀數字判斷正負很難一眼掃過去。

    用 pandas Styler 上色；若環境缺 matplotlib（Styler某些功能依賴它）導致失敗，
    優雅退回不上色的原始表格，不讓這個裝飾性功能搞掛整個績效表的顯示。
    """
    def _color(val):
        try:
            v = float(val)
        except (TypeError, ValueError):
            return ''
        if v > 0:
            return 'color: #ff4d4d; font-weight: bold;'
        if v < 0:
            return 'color: #00c853; font-weight: bold;'
        return ''
    try:
        _valid = [c for c in cols if c in df.columns]
        # 【V160 修復】Styler 會取消 Streamlit 原本的自動數字格式化，導致
        # 100.0 被顯示成 100.000000（總指揮官回報「數字太長佔版面」）。
        # 這裡明確指定四捨五入到小數點後2位。用 na_rep 避免空值顯示成 nan。
        return (df.style
                  .map(_color, subset=_valid)
                  .format(precision=2, na_rep="—", thousands=","))
    except Exception:
        try:
            # 舊版 pandas 用 applymap（新版才有 map），兩個都試一次
            return (df.style
                      .applymap(_color, subset=[c for c in cols if c in df.columns])
                      .format(precision=2, na_rep="—", thousands=","))
        except Exception:
            return df


def _ensure_schema(conn):
    conn.execute('''
        CREATE TABLE IF NOT EXISTS inst_holding (
            date TEXT, symbol TEXT,
            foreign_buy REAL, trust_buy REAL, dealer_buy REAL,
            margin REAL, big_holder REAL, big_holder_date TEXT,
            PRIMARY KEY (date, symbol)
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS big_holder_history (
            code TEXT, date TEXT, percent REAL,
            PRIMARY KEY (code, date)
        )
    ''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_inst_symbol ON inst_holding(symbol, date DESC)')

    # 【V158 新增】命中率回測持久化：一次 run 對應多筆訊號明細，結果永久保存，
    # 不用每次重開網頁就砍掉重測，也能拿不同 ATR 倍數的歷史 run 互相比較。
    conn.execute('''
        CREATE TABLE IF NOT EXISTS backtest_runs (
            run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_time TEXT, stock_list TEXT, years INTEGER,
            atr_multiplier REAL, enable_doomsday INTEGER, use_market_regime INTEGER,
            sample_count INTEGER, mode TEXT DEFAULT 'technical'
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS backtest_signals (
            run_id INTEGER, stock TEXT, date TEXT, signal TEXT,
            future_3d_ret REAL, future_10d_ret REAL, is_breached INTEGER, filter_name TEXT
        )
    ''')
    # 【V159】舊版 V158 建出來的 DB 沒有 mode / filter_name 欄位，CREATE TABLE IF NOT EXISTS
    # 不會幫已存在的表補欄位，這裡用 ALTER TABLE 做遷移安全升級；欄位已存在時會丟例外，忽略即可。
    for alter_sql in ("ALTER TABLE backtest_runs ADD COLUMN mode TEXT DEFAULT 'technical'",
                      "ALTER TABLE backtest_signals ADD COLUMN filter_name TEXT"):
        try:
            conn.execute(alter_sql)
        except Exception:
            pass
    conn.execute('CREATE INDEX IF NOT EXISTS idx_bt_run ON backtest_signals(run_id)')
    conn.commit()


def build_card_text_report(c):
    """
    【V160 B#12】把整張戰卡轉成純文字報告，供一鍵複製貼到外部AI分析。
    包含三大戰區所有關鍵數據。
    """
    from pe_quality import landmine_view
    _lm = landmine_view(c)
    lines = []
    lines.append(f"【{c.get('name')} ({c.get('code')}) 戰情快照】")
    lines.append(f"現價 {c.get('price')} | 漲跌 {c.get('gain')}% | 決策判定 {c.get('signal_text')}（評分{c.get('score')}）")
    lines.append("")
    lines.append("[第一戰區 基本財報估價]")
    lines.append(f"營收年增 {c.get('rev_yoy')}% ({c.get('rev_month')}) | 月增 {c.get('rev_mom')}%")
    lines.append(f"PE {c.get('pe')}（歷史百分位 {c.get('pe_percentile')}%）| EPS {c.get('eps')}")
    lines.append(f"便宜價 {c.get('cheap_price')} | 合理價 {c.get('fair_price')} | 樂觀價 {c.get('dream_price')} | 殖利率防守價 {c.get('def_price')}")
    lines.append(f"殖利率 {c.get('div_yield')}% | 綜合價值分數 {c.get('value_score')} | {_lm['text']}（{_lm['reason']}）")
    lines.append("")
    lines.append("[第二戰區 技術防守]")
    lines.append(f"5MA {c.get('ma5')} | 20MA {c.get('ma20')} | 60MA {c.get('ma60')}")
    lines.append(f"MACD {c.get('macd_str')} | RSI {c.get('rsi_val')} | 乖離率 {c.get('bias_val')}%")
    lines.append(f"短線停利點 {c.get('atk_zone')} | 防守停損 {c.get('def_line')}（緩衝 {c.get('buffer_pct')}%）| ATR {c.get('atr_val')}")
    lines.append(f"動態移動停利 {c.get('trail_stop')} | 布林上軌 {c.get('bb_upper')} | 爆量比 {c.get('vol_ratio')}")
    lines.append("")
    lines.append("[第三戰區 三大法人籌碼]")
    lines.append(f"外資 單日 {c.get('f_buy')}張 | 5日 {c.get('f_5d')}張 | 10日 {c.get('f_10d')}張")
    lines.append(f"投信 單日 {c.get('t_buy')}張 | 5日 {c.get('t_5d')}張 | 10日 {c.get('t_10d')}張")
    lines.append(f"自營商 {c.get('d_buy')}張 | 融資增減 {c.get('margin_diff')}張 | 千張大戶 {c.get('big_holder')}%")
    lines.append("")
    lines.append("請以台灣股市操盤幕僚身分，針對以上數據做多空分析與明日進出場建議。")
    return "\n".join(lines)


def compute_trail_stop(side, entry, peak, atr, mult=2.0, activate_mult=1.0):
    """
    【V160 延伸4】計算移動停利線。回傳 (停利線, 是否已啟動)。

    設計重點（刻意寫清楚，讓判斷邏輯可被檢視）：
      1. peak = 進場後的「最高價」（做多）或「最低價」（做空），是單調的——
         只會往有利方向更新，不會退回去。這是移動停利的核心語意，
         跟戰卡上那個「近20日最高-1.5ATR」不同（那是滾動窗，不綁進場點）。
      2. 只有在獲利超過 activate_mult × ATR 之後才啟動，否則一進場就掛一條
         很近的停損線，等於把正常波動當成出場訊號，會被洗掉。
      3. 未啟動時回傳 (0, False)，呼叫端就沿用原本的固定防守線，不會變成沒有停損。
    """
    if atr <= 0 or entry <= 0 or peak <= 0:
        return 0.0, False
    if side == 'long':
        # 獲利幅度不足 → 還不啟動
        if peak - entry < activate_mult * atr:
            return 0.0, False
        return round(peak - mult * atr, 2), True
    else:  # short：peak 存的是進場後最低價
        if entry - peak < activate_mult * atr:
            return 0.0, False
        return round(peak + mult * atr, 2), True


def safe_json_write(filepath, data):
    dir_name = os.path.dirname(os.path.abspath(filepath)) or "."
    with tempfile.NamedTemporaryFile('w', dir=dir_name, delete=False, suffix='.tmp', encoding='utf-8') as tmp:
        json.dump(data, tmp, ensure_ascii=False, indent=4)
        tmp_path = tmp.name
    os.replace(tmp_path, filepath)


def _clean_symbol(raw):
    """
    【R95續23新增】股票代號清洗——跟system_scheduler.py的_clean_symbol是
    同一個問題的兩邊各一份修復（兩個檔案不共用模組，scheduler獨立在
    GitHub Actions跑）。這次總指揮官的log截圖顯示網頁版本身也在對
    "$5304"這種帶$前綴的代號打yfinance，每個代號連續失敗4次（.TW/.TWO
    各重試一次）——這代表雲端存的portfolio/pinned_stocks資料本身就帶著
    $前綴髒污，網頁版直接原樣載入使用，從未清洗過。這是續6只修了排程端
    症狀、沒發現網頁版有同一個病根的地方，見下面_clean_symbol_keyed_dict
    在hydrate_state_from_cloud()套用的地方。
    """
    s = str(raw).strip()
    if s.startswith('$'):
        s = s[1:].strip()
    return s


def calc_real_profit(cost, price, qty=1):
    if cost <= 0 or price <= 0:
        return 0, 0
    buy_val = cost * qty * 1000
    sell_val = price * qty * 1000
    profit = (sell_val - buy_val
              - max(20, int(buy_val * 0.001425))
              - max(20, int(sell_val * 0.001425))
              - int(sell_val * 0.003))
    return profit, (profit / buy_val) * 100 if buy_val > 0 else 0


def calc_real_profit_v2(entry_price, current_price, qty=1, side='long'):
    """
    【V160 新增：觀察區轉持倉做空支援】方向感知的損益計算，取代原本
    只支援做多的 calc_real_profit（該函式保留不變，向下相容——凡是沒傳
    side的舊呼叫端行為完全不受影響）。

    台灣證交稅（賣出時課徵0.3%）的課稅時機依方向而不同：
      做多：買進(entry)不課稅，賣出(exit)才課稅——稅算在 exit_val 上。
      做空：放空賣出(entry，你是先賣)才課稅，回補買進(exit)不課稅——
            稅算在 entry_val 上。這不是隨便選的，是台灣證券交易稅的
            實際課稅規則（賣出動作本身觸發課稅，不分是「多單出場賣」
            還是「空單進場放空賣」，都是賣出動作）。

    手續費（買賣雙邊各0.1425%，最低20元）維持雙邊都收，這點多空一致。

    回傳 (損益金額, 報酬率%)，報酬率以進場成本(entry_val)為分母，
    多空兩邊定義一致，可以直接放在同一張表格裡比較。
    """
    if entry_price <= 0 or current_price <= 0:
        return 0, 0
    entry_val = entry_price * qty * 1000
    exit_val = current_price * qty * 1000
    fee_entry = max(20, int(entry_val * 0.001425))
    fee_exit = max(20, int(exit_val * 0.001425))
    if side == 'short':
        tax = int(entry_val * 0.003)
        profit = entry_val - exit_val - fee_entry - fee_exit - tax
    else:
        tax = int(exit_val * 0.003)
        profit = exit_val - entry_val - fee_entry - fee_exit - tax
    roi = (profit / entry_val * 100) if entry_val > 0 else 0
    return profit, roi


def build_short_trade_zones(current_price, ma5, atr, hist=None):
    """
    【V160 新增：觀察區轉持倉做空支援】做空持倉的防守線／移動停利計算，
    做多版本(build_trade_zones，在warroom_core.py)的鏡像對照。

    做空短線防守線 = MA5 + DEF_LINE_ATR_MULT×ATR（0.5倍，總指揮官確認沿用
    跟做多同一個倍數，不採用規格書原本建議的1.5倍——這個決定在R39就確認過
    一次，這裡延續同一個決定，不重新引入分歧）。現價「站上」這條線代表
    走勢轉強、做空該停損。

    做空移動停利 = 20日最低價 + 1.5×ATR——這裡刻意採用「跟現有做多版本
    完全相同的參數」(20日窗口、1.5倍ATR)，但方向鏡像：做多版本是
    「20日最高價 − 1.5×ATR」(停利線在現價之下、隨價格上漲往上移動、
    保護多單獲利)；做空要保護的是「價格下跌」的獲利，所以停利線必須
    在現價之上、隨價格下跌往下移動——對應公式是「20日最低價 + 1.5×ATR」，
    不是把做多公式原封不動照抄（那樣方向會反過來，變成停利線在現價下方，
    對做空毫無意義）。這個鏡像關係已經在回覆總指揮官時說明過。

    回傳跟 build_trade_zones 對稱的欄位名，方便UI共用同一套顯示邏輯。
    """
    def_line = round(ma5 + DEF_LINE_ATR_MULT * atr, 2)
    atk_zone = round(current_price - atr, 2)   # 做空的「進攻延伸區」對稱地往下

    trail_stop, low_20 = 0.0, 0.0
    if hist is not None and len(hist) >= 20:
        low_20 = float(hist['Low'].tail(20).min())
        trail_stop = round(low_20 + 1.5 * atr, 2)

    # 做空的移動停利只有在「現價仍低於停利線」時才是有效的持股保護
    trail_active = bool(trail_stop > 0 and current_price < trail_stop)

    return {'atk_zone': atk_zone, 'def_line': def_line, 'atr': round(atr, 2),
            'trail_stop': trail_stop, 'trail_active': trail_active, 'low_20': round(low_20, 2)}


def calc_volume_change(today_vol_lots, yesterday_vol_lots):
    vol_diff = today_vol_lots - yesterday_vol_lots
    vol_pct = ((vol_diff / yesterday_vol_lots) * 100) if yesterday_vol_lots else 0.0
    if vol_diff > 0:
        label, icon = f"量增 +{vol_diff:,.0f}張", "🔥"
    elif vol_diff < 0:
        label, icon = f"量縮 {vol_diff:,.0f}張", "🧊"
    else:
        label, icon = "量平", "➖"
    return f"{icon} {label} | {vol_pct:+.1f}%"


def _roc_date_to_display(date_str):
    """
    【V160 新增】把日期字串轉成好讀的西元日期。同時處理兩種來源格式：
      - TWSE 預告表：民國年 YYYMMDD（例：'1150729' = 2026-07-29）
      - FinMind 股利政策表：西元 ISO 格式（例：'2026-07-29'，本身已經可讀，原樣回傳）
    格式不對就照原樣回傳，不猜。
    """
    s = str(date_str).strip()
    if len(s) == 10 and s[4] == '-' and s[7] == '-':   # 已經是西元 ISO 格式
        return s
    if len(s) == 7 and s.isdigit():
        roc_y, m, d = int(s[:3]), int(s[3:5]), int(s[5:7])
        return f"{roc_y + 1911}-{m:02d}-{d:02d}"
    if len(s) == 8 and s.isdigit():   # 保險：萬一哪天格式改回西元年
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def parse_broker_csv(raw_bytes):
    """
    【V160 新增：單檔分點CSV拖曳區「隔日沖照妖鏡」】解析證交所買賣日報表查詢
    系統（bsr.twse.com.tw/bshtm/）下載的CSV——這個格式是總指揮官提供2303.csv
    範例檔驗證過的：Big5編碼、每行「兩筆記錄並排」(序號,券商,價格,買進股數,
    賣出股數,,序號,券商,價格,買進股數,賣出股數)，不是單純一列一筆的標準CSV。

    正確性驗證原理：買賣日報表裡「總買進股數必定等於總賣出股數」（每一筆成交
    都有一個買方一個賣方）——解析完後這兩個數字若相等，代表解析完整、
    沒有漏行也沒有重複計算。

    回傳 DataFrame[券商, 買進股數, 賣出股數]（單一券商在同一份報表可能出現在
    多個價位，這裡先回傳明細，彙總留給呼叫端依需求處理），或 None（解析失敗，
    例如檔案不是這個格式）。
    """
    try:
        text = raw_bytes.decode('big5', errors='ignore')
    except Exception:
        return None
    lines = text.split('\n')
    if len(lines) < 4:
        return None
    recs = []
    for ln in lines[3:]:   # 前3行是標題列
        parts = [p.strip() for p in ln.split(',')]
        if len(parts) < 5:
            continue
        for blk in (parts[0:5], parts[6:11] if len(parts) >= 11 else []):
            if len(blk) < 5 or not blk[1]:
                continue
            try:
                recs.append({'券商': blk[1], '買進股數': int(blk[3] or 0), '賣出股數': int(blk[4] or 0)})
            except (ValueError, IndexError):
                continue
    if not recs:
        return None
    return pd.DataFrame(recs)


def _sort_key(code):
    try:
        return (0, int(code))   # 純數字代碼優先，按數值排序
    except ValueError:
        return (1, code)


def _yf_ticker(sym):
    """新版 yfinance 對 requests.Session 有相容性問題，做雙軌降級。"""
    try:
        return yf.Ticker(sym, session=_SESSION)
    except Exception:
        return yf.Ticker(sym)


def evaluate_overnight_gate(macro, market_bull=True):
    """
    【V160 R43 更新】開盤前總經閘門——跟排程端 system_scheduler.py 的
    classify_gate_mode 改用同一套三態設計（多頭順風/對沖模式/恐慌熔斷），
    取代原本的binary正常/暫緩。這裡是網頁版HUD的純顯示用途，不直接下單
    （真正的下單決策在排程那邊），但用同一套判斷邏輯、同一組門檻，避免
    使用者在網頁上看到「隔夜平穩」，但排程那邊其實已經進入對沖或熔斷模式
    的認知落差。

    回傳 (status, reason)，status: 'bull' / 'hedge' / 'panic'（配合舊有
    呼叫端預期的2元組格式，只是status的可能值從2種變成3種）。
    """
    if not macro:
        return 'bull', '無隔夜資料，預設多頭順風'

    sox = macro.get('費城半導體', {})
    tsm = macro.get('台積電ADR', {})
    sox_pct = sox.get('pct') if sox.get('ok') else None
    tsm_pct = tsm.get('pct') if tsm.get('ok') else None

    def _colored_pct(pct):
        """
        【R98續R7修復，總指揮官反映「台積電ADR是正的卻顯示綠字」】原本
        reason字串裡的數字，全部跟著外層_gate_color(整體閘門狀態顏色)
        統一染色——但恐慌熔斷可能只是費半單獨觸發(<=-2.0%)，台積電ADR
        沒有觸發(甚至可能是正值)，卻因為共用同一行文字的panic綠色，
        看起來像是「兩者都是負面訊號」，誤導使用者。改成每個數字依照
        自己的正負值紅漲綠跌各自上色(用內層span蓋掉外層_gate_color)，
        「🚨恐慌熔斷：」這幾個字本身仍維持外層_gate_color，代表的是
        整體閘門判定結果，跟個別數字的顏色分開，兩者不衝突。
        """
        if pct is None:
            return "無資料"
        _c = "#ff4d4d" if pct > 0 else ("#00c853" if pct < 0 else "#999")
        return f"<span style='color:{_c};'>{pct:+.1f}%</span>"

    if (sox_pct is not None and sox_pct <= -2.0) or (tsm_pct is not None and tsm_pct <= -2.5):
        return 'panic', f"🚨 恐慌熔斷：費半{_colored_pct(sox_pct)}／台積電ADR{_colored_pct(tsm_pct)}"
    elif sox_pct is not None and -1.9 <= sox_pct <= -0.5 and not market_bull:
        return 'hedge', f"🟡 對沖模式：費半{_colored_pct(sox_pct)}且大盤破20MA"
    else:
        return 'bull', '🟢 多頭順風：隔夜平穩或上漲'


def apply_timeframe_resonance(verdict, score, weekly):
    """
    【V160 延伸3】用週線趨勢調整日線結論，回傳 (調整後verdict, 說明字串或None)。

    調整規則（刻意保守，只降級不升級）：
      - 日線看多但週線走空 → 降級（這是「反彈而非反轉」的典型樣態）
      - 日線看空但週線走多 → 降級空方力道（避免在多頭回檔時搶空）
      - 週線資料不足(unknown) → 完全不調整，並且不顯示共振資訊，不假裝有判斷
    刻意「只降級不升級」的原因：升級等於放大部位風險，而週線同向本來就已經
    反映在日線分數裡了，再加成會變成重複計算同一個訊號。
    """
    wt = weekly.get('trend', 'unknown')
    if wt == 'unknown':
        return verdict, None
    bullish_verdicts = ('🔥 建議進攻', '🟡 觀望偏多')
    bearish_verdicts = ('🔵 建議撤退', '⚠️ 轉弱警戒')

    if verdict in bullish_verdicts and wt == 'bear':
        return '🟡 觀望偏多' if verdict == '🔥 建議進攻' else '⚖️ 中性等待', \
               "⛰️ 週線仍空：日線轉強但週線結構未翻多，較可能是反彈而非反轉，已降級"
    if verdict in bearish_verdicts and wt == 'bull':
        return '⚖️ 中性等待' if verdict == '🔵 建議撤退' else '⚖️ 中性等待', \
               "⛰️ 週線仍多：日線轉弱但週線結構仍多頭，較可能是回檔而非轉空，已降級"
    if verdict in bullish_verdicts and wt == 'bull':
        return verdict, "✅ 日週同步偏多：多時間框架共振，訊號可信度較高"
    if verdict in bearish_verdicts and wt == 'bear':
        return verdict, "✅ 日週同步偏空：多時間框架共振，訊號可信度較高"
    return verdict, None


def compute_risk_metrics(closed_trades, min_samples=10, open_positions=None):
    """
    【V160 R44 新增】風報比(盈虧比) + 最大拉回(MDD) + 累積報酬率曲線。

    風報比 = 已平倉平均獲利金額 / 平均虧損金額（絕對值）——數字越高代表
    「贏的時候贏得比輸的時候輸得多」，是比單純勝率更能反映策略真實期望值
    的指標（勝率60%但賺1賠3，整體還是虧錢；勝率40%但賺3賠1，整體是賺錢的）。

    最大拉回(MDD) = 用平倉紀錄依時間序累加成淨值曲線，找出「從最高點到
    最低點」的最大跌幅百分比。

    【R67改善】原本的限制：MDD只計入已平倉損益，沒把「還沒平倉的浮動虧損」
    算進去，數字會比真實風險樂觀（少算了抱著虧損部位不賣那段時間的痛苦）。
    完整解法需要「每天記錄持倉市值」的歷史，我們沒有；但有一個實務上有效的
    近似：把「當下持倉的未實現損益」當作淨值曲線的最後一個點接上去。

    這樣算出來的 max_drawdown_incl_open 回答的是真正該問的問題——
    「如果現在把所有部位清掉，我從歷史最高點到現在總共回落多少」。
    它會抓到「已平倉看起來很賺，但現在抱著三檔大虧的股票不肯認賠」這種
    最危險的情況，那正是純已平倉MDD完全看不到的盲點。

    open_positions：list of dict，每筆要有 realized_roi 欄位語意的未實現
    報酬率（呼叫端算好傳進來，這裡不重算，避免跟畫面上的損益數字不一致）。
    不傳就維持原本只算已平倉的行為，完全向下相容。

    樣本數 < min_samples(預設10) 時不給任何數字——回傳 sample_count 讓
    呼叫端顯示「累積中 X/10筆」，不是假裝有統計意義的結果硬要顯示出來。
    """
    n = len(closed_trades)
    if n < min_samples:
        return {'ready': False, 'sample_count': n, 'min_samples': min_samples}

    rois = [float(t.get('realized_roi', 0) or 0) for t in closed_trades]
    pnls = [float(t.get('realized_pnl', 0) or 0) for t in closed_trades]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x < 0]

    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = abs(sum(losses) / len(losses)) if losses else 0.0
    profit_factor = round(avg_win / avg_loss, 2) if avg_loss > 0 else None

    # 依exit_date排序，累加報酬率曲線算MDD
    sorted_trades = sorted(closed_trades, key=lambda t: t.get('exit_date', ''))
    cum_ret = 0.0
    equity_curve = []
    peak = 0.0
    max_dd = 0.0
    for t in sorted_trades:
        cum_ret += float(t.get('realized_roi', 0) or 0)
        equity_curve.append({'date': t.get('exit_date', ''), 'cum_return': round(cum_ret, 2)})
        peak = max(peak, cum_ret)
        dd = peak - cum_ret
        max_dd = max(max_dd, dd)

    win_rate = round(sum(1 for x in pnls if x > 0) / n * 100, 1)

    # 【R67新增】把當下持倉的未實現損益接在曲線最後，算出含未實現的MDD
    max_dd_incl_open = None
    open_unrealized_roi = None
    if open_positions:
        open_unrealized_roi = sum(float(p.get('realized_roi', 0) or 0) for p in open_positions)
        _cum_now = cum_ret + open_unrealized_roi
        _peak_incl = max(peak, _cum_now)
        max_dd_incl_open = round(max(max_dd, _peak_incl - _cum_now), 2)
        equity_curve.append({'date': '現在(含未實現)', 'cum_return': round(_cum_now, 2)})

    return {
        'ready': True, 'sample_count': n,
        'profit_factor': profit_factor, 'avg_win': round(avg_win, 0), 'avg_loss': round(avg_loss, 0),
        'win_rate': win_rate, 'max_drawdown_pct': round(max_dd, 2), 'equity_curve': equity_curve,
        'max_drawdown_incl_open': max_dd_incl_open,
        'open_unrealized_roi': round(open_unrealized_roi, 2) if open_unrealized_roi is not None else None,
        'open_count': len(open_positions) if open_positions else 0,
    }


def summarize_calibration(rows):
    """
    把校正紀錄整理成可讀的準確度摘要。
    回傳 dict：筆數、平均絕對誤差%、中位數誤差%、是否偏高/偏低（有系統性偏差就講出來）。
    """
    if not rows:
        return None
    errs = [float(r['error_pct']) for r in rows if r.get('error_pct') is not None]
    if not errs:
        return None
    abs_errs = sorted(abs(e) for e in errs)
    n = len(abs_errs)
    median_abs = abs_errs[n // 2] if n % 2 else (abs_errs[n // 2 - 1] + abs_errs[n // 2]) / 2
    mean_signed = sum(errs) / len(errs)
    # 系統性偏差判定：平均帶符號誤差明顯偏離0，代表估計法一致地高估或低估
    if mean_signed > 3:
        bias = "系統性高估"
    elif mean_signed < -3:
        bias = "系統性低估"
    else:
        bias = "無明顯系統性偏差"
    return {
        'count': len(errs),
        'mean_abs_err': round(sum(abs_errs) / len(abs_errs), 2),
        'median_abs_err': round(median_abs, 2),
        'mean_signed_err': round(mean_signed, 2),
        'bias': bias,
        'within_10pct': round(100.0 * sum(1 for e in abs_errs if e <= 10) / len(abs_errs), 1),
    }


def build_rotation_advice(rows):
    """
    【V160 延伸1】把熱力圖數字轉成「所以我該往哪找股票」的結論。
    判讀標準寫死並公開，讓你知道建議怎麼來的，不是黑箱。

    【V160 新增：雙引擎族群透視】加入「平均數 vs 中位數」夾擊判讀——
    均值代表極端爆發力(少數飆股拉動)，中位數代表產業普及率(過半數公司的
    真實狀況)。兩者一起看能戳破「假族群起漲」：均值很高但中位數很低，
    代表只有少數龍頭在漲、底層公司其實沒跟上。

    只有 rev_sample_count 有值(該產業至少5檔有YoY資料)的產業才會套用這三條
    規則——樣本不足的產業，均值/中位數本身就不可信，套用判讀規則只會產生
    誤導性的結論，不如不判讀。

    【優先順序，總指揮官確認過】「衰退偽裝」比「龍頭領漲」優先檢查——
    這兩條規則在數學上會重疊(龍頭領漲要求median<5%，衰退偽裝要求median<0%，
    median<0必然也<5)，衰退偽裝是風險警告，蓋過樂觀解讀比較安全，
    不能讓兩條同時成立時系統只顯示比較好聽的那個。
    """
    if not rows:
        return ["資料不足，無法判讀族群輪動。"]
    out = []
    strong = [r for r in rows if r['5日%'] is not None and r['5日%'] > 2]
    weak = [r for r in rows if r['5日%'] is not None and r['5日%'] < -2]
    # 短期轉強：5日明顯強於20日 → 資金剛開始流入，屬於「起漲」型態
    turning = [r for r in rows
               if r['5日%'] is not None and r['20日%'] is not None
               and r['5日%'] > 1 and r['5日%'] > r['20日%']]

    if turning:
        names = "、".join(f"{r['產業']}({r['5日%']:+.1f}%)" for r in turning[:3])
        out.append(f"🚀 **資金剛流入（5日強於20日，起漲型態）**：{names} "
                   f"—— 這類族群短期動能剛轉強，是選股優先掃描的方向。")
    if strong:
        names = "、".join(f"{r['產業']}({r['5日%']:+.1f}%)" for r in strong[:3])
        out.append(f"🔥 **近5日最強族群**：{names} —— 順勢做多優先在這裡面找。")
    if weak:
        names = "、".join(f"{r['產業']}({r['5日%']:+.1f}%)" for r in weak[:3])
        out.append(f"🔵 **近5日最弱族群**：{names} —— 做多要避開；如果你做空，這裡是主戰場。")
    if not strong and not weak:
        out.append("⚖️ 各產業近5日漲跌都在 ±2% 內，沒有明顯的族群輪動，"
                   "這種盤選股要更依賴個股本身的訊號，族群過濾幫助有限。")

    # 【R95新增】資金佔比＋動能組合訊號——單看動能，小池子噴出5%跟真正
    # 主力大金流噴出5%看起來一樣強，這裡疊上資金佔比(今天成交值佔全市場
    # 比例)。門檻：資金佔比>=5%且5日%>2%，合理但主觀的起始值。
    combo = [r for r in rows
             if r.get('資金佔比%') is not None and r['資金佔比%'] >= 5
             and r['5日%'] is not None and r['5日%'] > 2]
    if combo:
        combo_sorted = sorted(combo, key=lambda r: r['資金佔比%'], reverse=True)
        names = "、".join(f"{r['產業']}(資金佔比{r['資金佔比%']:.1f}%／5日{r['5日%']:+.1f}%)"
                         for r in combo_sorted[:3])
        out.append(f"💰 **資金重兵＋動能雙強**：{names} —— 這不只是噴出來的小池子，"
                   f"是真正有大量資金駐紮、同時動能也轉強的族群，比單看5日%的訊號更有份量。")

    # 【V160 新增】平均vs中位數夾擊判讀——只對有足夠營收樣本的產業套用
    for r in rows:
        if r.get('rev_sample_count') is None:
            continue
        d5, mean, median = r['5日%'], r.get('yoy_mean'), r.get('yoy_median')
        if d5 is None or mean is None or median is None or d5 <= 1.5:
            continue
        if median < 0:
            out.append(f"⚠️ **衰退偽裝族群：{r['產業']}**（5日{d5:+.1f}%，"
                       f"營收YoY均值{mean:+.1f}%／中位數{median:+.1f}%）—— "
                       f"熱錢正在炒作，但過半數公司營收處於衰退。此為純籌碼資金戰，"
                       f"隨時有獲利了結崩盤風險，操作需嚴守技術面停損，見好就收。")
        elif mean > 15 and median < 5:
            out.append(f"🚀 **龍頭領漲族群：{r['產業']}**（5日{d5:+.1f}%，"
                       f"營收YoY均值{mean:+.1f}%／中位數{median:+.1f}%）—— "
                       f"少數極端飆股拉動整個產業，底層半數公司其實未見成長。"
                       f"操作必須『強者恆強只買龍頭』，切忌盲目追價同族群的無基之彈跟風股。")
        elif median > 10 and mean > 10:
            out.append(f"🌟 **全面繁榮族群：{r['產業']}**（5日{d5:+.1f}%，"
                       f"營收YoY均值{mean:+.1f}%／中位數{median:+.1f}%）—— "
                       f"資金湧入且過半數公司營收強勁。產業雨露均霑，不僅龍頭強勢，"
                       f"佈局二線落後補漲股也具備基本面保護傘。")

    out.append("＿＿＿\n提醒：這是「同產業分類」的族群強弱，不是真正的供應鏈上下游關聯；"
               "且統計只涵蓋本次掃描池內的股票，不是全市場普查。營收YoY統計來自"
               "最近一次全市場掃描，樣本<5檔的產業不顯示營收判讀。")
    return out


def calc_rsi(df, period=14):
    delta = df['Close'].diff()
    gain = delta.where(delta > 0, 0).rolling(period).mean()
    loss = -delta.where(delta < 0, 0).rolling(period).mean()
    rs = gain / (loss + 1e-9)
    return 100 - (100 / (1 + rs))


def calc_bias(df, period=20):
    ma = df['Close'].rolling(period).mean()
    return (df['Close'] - ma) / (ma + 1e-9) * 100


def calc_disposal_risk_proxy(hist, vol_ratio):
    """
    【V157 新增，簡化版風險提示，非官方模型】
    證交所實際的注意股／處置股判定，涉及證券交易法規約 9 項主法條、12 項副法條，
    且門檻依股價級距、上市／上櫃分別調整，本系統沒有能力也不打算重現完整規則。
    這裡只用市場最常被引用的「六個營業日累計漲跌幅 + 成交量異常倍增」作為粗略代理，
    純粹是「這檔股票最近激進程度已經到需要提高警覺」的提醒，不是精準預測，
    也不保證與官方公告一致，請勿單獨依賴此標籤做交易決策。
    """
    if hist is None or len(hist) < 7:
        return {'flag': False, 'level': 'none', 'six_day_gain': 0.0}
    close6 = float(hist['Close'].iloc[-7])
    close0 = float(hist['Close'].iloc[-1])
    six_day_gain = ((close0 - close6) / close6 * 100) if close6 > 0 else 0.0
    abs_gain = abs(six_day_gain)

    # 【R88新增】改讀可調整門檻，不再寫死數字——側欄「🎛️門檻參數調整」
    # 面板改的值，這裡會直接生效。
    _gain_high = get_threshold('six_day_gain_high')
    _gain_watch = get_threshold('six_day_gain_watch')
    _vol_surge = get_threshold('vol_ratio_surge')

    if abs_gain >= _gain_high or (abs_gain >= _gain_watch and vol_ratio >= _vol_surge):
        level = 'high'
    elif abs_gain >= _gain_watch or (abs_gain >= _gain_watch * 0.6 and vol_ratio >= _vol_surge * 0.9):
        level = 'watch'
    else:
        level = 'none'

    return {'flag': level != 'none', 'level': level, 'six_day_gain': round(six_day_gain, 1)}


def _fmt_closing_strength(c):
    """
    【R96新增】收盤強弱代查的顯示區塊——策略框架圖「波段續抱資格三關·
    第三關」：收盤位置決定強弱。跟 _fmt_main_force_cost 同一種「單獨一小塊，
    抓不到就明講」風格，缺值時不畫這塊（正常不會缺值，因為 open/high/low/
    close 是戰卡運算最早期就一定會有的資料，這裡防呆純粹避免舊快取資料
    沒有這個欄位時整頁崩潰）。

    【R96追加】標籤加上滑動說明（跟PE等既有欄位同一套m-tooltip機制）——
    總指揮官反映光看「收高檔(100%)」這種數字，沒有上下文解釋，看不懂
    這個百分比代表什麼意思。
    """
    cs = c.get('closing_strength')
    if not cs:
        return ""
    color = {"strong": "#ff4d4d", "weak": "#00e676", "neutral": "#aaa"}.get(cs.get('verdict'), "#aaa")
    shadow_tag = (' <span style="color:#f1c40f; font-size:11px;">⚠️長上影</span>'
                  if cs.get('has_long_upper_shadow') else "")
    _tip = ("收盤價落在「當日最高價～最低價」區間裡的百分位：100%＝收在當日最高點，"
            "0%＝收在當日最低點。≥75%（前25%高檔區）→明天有戲；≤25%（後25%低檔區）"
            "→今天該走；其餘為中段區。")
    return (f'<div style="font-size:12px; border-top:1px dashed #444; padding-top:6px; '
            f'margin-top:6px; color:#aaa;">'
            f"<span class='m-tooltip'>📍 收盤強弱<span class='m-tooltiptext'>{_tip}</span></span>："
            f'<strong style="color:{color};">{esc(cs.get("label"))}（{esc(cs.get("pct"))}%）</strong>'
            f'{shadow_tag}<div style="font-size:11px; color:#888; margin-top:2px;">'
            f'{esc(cs.get("detail"))}</div></div>')


def _fmt_volume_followthrough(c):
    """
    【R96新增】量能達標代查的顯示區塊——策略框架圖「波段續抱資格三關·
    第二關」：股價創新高，成交量是否跟得上。跟 _fmt_closing_strength 同一種
    「單獨一小塊，抓不到就明講」風格。verdict='unknown'（找不到攻擊K棒基準）
    時只用灰色淡淡顯示一行提示，不用紅綠強調色，避免讓「沒有基準可比較」
    看起來像是某種警訊——那只是「還沒有夠格的攻擊K棒可以拿來比較」，跟
    weak（有基準、但量能真的不足）意義不同，顏色要分開。

    【R96追加】標籤加上滑動說明，理由跟 _fmt_closing_strength 一致。
    """
    vf = c.get('volume_followthrough')
    if not vf:
        return ""
    _tip = ("先找出近20個交易日內最近一根「攻擊K棒」（爆量收紅的起漲點），比較「今天成交量」"
            "占「攻擊K棒成交量」的百分比——但只有在今天創近20日新高時才判斷："
            "≥80%→量能達標，有新資金進場；<50%→量能不足，沒人願意高檔承接；"
            "沒創新高時這一關先不適用（不是不合格，是還沒輪到判斷）。")
    if vf.get('verdict') == 'unknown':
        return (f'<div style="font-size:11px; color:#666; border-top:1px dashed #444; '
                f'padding-top:6px; margin-top:6px;">'
                f"<span class='m-tooltip'>📊 量能達標<span class='m-tooltiptext'>{_tip}</span></span>："
                f'{esc(vf.get("detail"))}</div>')
    color = {"strong": "#ff4d4d", "weak": "#00e676", "neutral": "#aaa"}.get(vf.get('verdict'), "#aaa")
    _ratio_txt = f"{vf.get('ratio_pct')}%" if vf.get('ratio_pct') is not None else "—"
    return (f'<div style="font-size:12px; border-top:1px dashed #444; padding-top:6px; '
            f'margin-top:6px; color:#aaa;">'
            f"<span class='m-tooltip'>📊 量能達標<span class='m-tooltiptext'>{_tip}</span></span>："
            f'<strong style="color:{color};">{esc(vf.get("label"))}（{esc(_ratio_txt)}）</strong>'
            f'<div style="font-size:11px; color:#888; margin-top:2px;">'
            f'{esc(vf.get("detail"))}</div></div>')


def _fmt_pullback_health(c):
    """
    【R96新增】拉回體檢母關的顯示區塊——策略框架圖整合Step 3，合併新A-1
    (盤中)/新B-1(波段)。跟前兩關（收盤強弱/量能達標）同一種顯示風格。
    verdict='unknown'時（找不到攻擊基準，或攻擊K棒本身就是最新一根、
    還沒有拉回可以體檢）同樣用灰色淡淡顯示，不用紅綠強調色，理由跟
    _fmt_volume_followthrough一致。

    【R96追加】標籤加上滑動說明，理由跟前兩關一致。這裡固定用swing模式的
    說明文字（目前戰卡日線版只跑swing模式），intraday模式的說明留給之後
    5分K版本的顯示函式另外處理，不在這裡混講兩種模式增加混淆。
    """
    ph = c.get('pullback_health')
    if not ph:
        return ""
    _tip = ("先找出近20個交易日內最近一根「攻擊K棒」，以那根K棒本身的最高價～最低價"
            "為0%~100%的參考範圍，看現在的價格拉回到這個範圍的第幾%位置（超過100%代表"
            "現在價格已經比攻擊K棒當時的最高點還高）：≥50%（守住一半以上）→續抱合格；"
            "<33%（跌破三分之一）或跌破攻擊K棒最低點（起漲點）→出場訊號。")
    if ph.get('verdict') == 'unknown':
        return (f'<div style="font-size:11px; color:#666; border-top:1px dashed #444; '
                f'padding-top:6px; margin-top:6px;">'
                f"<span class='m-tooltip'>🔄 拉回體檢<span class='m-tooltiptext'>{_tip}</span></span>："
                f'{esc(ph.get("detail"))}</div>')
    color = {"strong": "#ff4d4d", "weak": "#00e676", "neutral": "#aaa"}.get(ph.get('verdict'), "#aaa")
    _price_txt = f"{ph.get('price_pct')}%位置" if ph.get('price_pct') is not None else "—"
    return (f'<div style="font-size:12px; border-top:1px dashed #444; padding-top:6px; '
            f'margin-top:6px; color:#aaa;">'
            f"<span class='m-tooltip'>🔄 拉回體檢<span class='m-tooltiptext'>{_tip}</span></span>："
            f'<strong style="color:{color};">{esc(ph.get("label"))}（{esc(_price_txt)}）</strong>'
            f'<div style="font-size:11px; color:#888; margin-top:2px;">'
            f'{esc(ph.get("detail"))}</div></div>')


def _fmt_rebound_health(c):
    """
    【R96新增】反彈健康度的顯示區塊——累積清單第6項，依批次五分析修正版：
    急殺當下量大是正常生理反應，真正的判斷點在「反彈階段」的量。跟
    _fmt_pullback_health是對稱的一組（一個看多頭攻擊後拉回，一個看空頭
    急殺後反彈），顯示風格一致。
    """
    rh = c.get('rebound_health')
    if not rh:
        return ""
    _tip = ("先找出近20個交易日內最近一根「急殺K棒」（爆量收黑），比較之後反彈階段的"
            "平均量 ÷ 急殺當天的量：<70%（反彈量縮）→賣壓在減輕，虛跌可以等；"
            "≥100%（反彈量增）但股價彈不回去→賣壓沒減輕，有人趁反彈倒貨，該走就走。")
    if rh.get('verdict') == 'unknown':
        return (f'<div style="font-size:11px; color:#666; border-top:1px dashed #444; '
                f'padding-top:6px; margin-top:6px;">'
                f"<span class='m-tooltip'>📉 反彈健康度<span class='m-tooltiptext'>{_tip}</span></span>："
                f'{esc(rh.get("detail"))}</div>')
    color = {"strong": "#ff4d4d", "weak": "#00e676", "neutral": "#aaa"}.get(rh.get('verdict'), "#aaa")
    _vt = f"{rh.get('vol_ratio_pct')}%" if rh.get('vol_ratio_pct') is not None else "—"
    return (f'<div style="font-size:12px; border-top:1px dashed #444; padding-top:6px; '
            f'margin-top:6px; color:#aaa;">'
            f"<span class='m-tooltip'>📉 反彈健康度<span class='m-tooltiptext'>{_tip}</span></span>："
            f'<strong style="color:{color};">{esc(rh.get("label"))}（{esc(_vt)}）</strong>'
            f'<div style="font-size:11px; color:#888; margin-top:2px;">'
            f'{esc(rh.get("detail"))}</div></div>')


def _fmt_trend_regime_tag(c):
    """
    【R96新增】趨勢/趨勢中休息/盤整三態徽章——總指揮官明確要求放在戰卡
    最前面（跟股票名稱同一行），因為這是「判斷框架」本身：同一個訊號
    在不同態下意義不同（例如RSI偏低，趨勢股是空頭佔優、盤整股是超賣
    機會、趨勢中休息是正常整理），要先知道現在是哪一態，後面看其他
    判斷才有正確的參考框架。跟k_tags同一種徽章樣式，掛在同一行。

    trend_regime為None時（均線缺值，通常是上市時間太短不足60日均線）
    回傳空字串，不畫這個徽章——沒有足夠資料時，不該顯示一個看似確定
    的分類。
    """
    regime = c.get('trend_regime')
    if not regime:
        return ""
    _cfg = {
        'trending': ("🚀 趨勢股", "#4a1515", "#ff8080",
                     "MA5/20/60分散(未糾結)，有明確趨勢方向，RSI判斷用動能追蹤版。"),
        'trend_resting': ("😴 趨勢中休息", "#4a3a10", "#f1c40f",
                          "均線短期糾結，但過去約半年內曾出現明顯漲幅、且還沒被大部分回吃，"
                          "研判是大趨勢中的健康整理，不是真的沒方向。RSI判斷用趨勢休息版"
                          "（比動能版保守、比均值回歸版謹慎）。"),
        'ranging': ("📦 區間盤整", "#1a3a4a", "#5ac8fa",
                    "均線糾結，且過去約半年內沒有出現明顯趨勢（或曾經有漲幅但已被大部分"
                    "回吃），研判是真正的區間震盪，RSI判斷用均值回歸版（高了留意回檔、"
                    "低了留意反彈）。"),
    }
    if regime not in _cfg:
        return ""
    label, bg, fg, tip = _cfg[regime]
    # 【R96修復】徽章位在卡片最頂端，加m-tooltip-down這個class覆蓋展開
    # 方向(往下展開)，避免說明文字被螢幕邊界切掉。m-tooltip本身要保留，
    # 兩個class要同時掛在同一個span上。
    return (f"<span class='m-tooltip m-tooltip-down k-tag' style='background:{bg}; color:{fg};'>{label}"
            f"<span class='m-tooltiptext'>{tip}</span></span>")


def _fmt_order_book_pressure(c):
    """
    【R96新增】五檔買盤結構的顯示區塊——策略框架圖整合Step 5（新A-3／
    附件38）。跟前三關同一種顯示風格。這一關資料只在盤中才會有（收盤後
    /非交易時段查不到掛單，attach_live_quotes那邊查不到即時報價時
    c.get('order_book')就會是None，這裡直接不畫這塊，不強行顯示過時的
    盤中資料）。
    """
    ob = c.get('order_book')
    if not ob:
        return ""
    # 【R96修復——文字沒跟上功能升級】原本這裡的tooltip還寫著「還沒做到
    # 成交是打在買價還是賣價...系統還沒接上」，但內外盤成交比率這個功能
    # 上幾輪已經做完了（見evaluate_order_book_pressure的outer_volume/
    # inner_volume參數）——總指揮官反映看到這個舊警語，會誤以為功能還沒
    # 做，這裡改成依data_completeness動態顯示正確的完整度說明，不再是
    # 寫死的「還沒接上」。
    if ob.get('data_completeness') == 'full':
        _tip = ("五檔委買（買方掛單）總張數 ÷ 五檔委賣（賣方掛單）總張數：≥1.5倍→買盤掛單墊高；"
                "≤0.67倍→賣盤掛單較重。同時已疊加外盤/內盤成交比率（tick rule逐筆分類）：買盤墊高"
                "+外盤成交為主=真買；買盤雖厚但內盤成交為主=疑似偷出貨，可信度較高的完整判斷。")
    else:
        _tip = ("五檔委買（買方掛單）總張數 ÷ 五檔委賣（賣方掛單）總張數：≥1.5倍→買盤掛單墊高；"
                "≤0.67倍→賣盤掛單較重；其餘為均衡。⚠️ 這次沒有拿到外盤/內盤成交比率資料"
                "（可能是今天5分K還沒收集到足夠資料、或尚未執行supabase_migration_r96_"
                "outer_inner_volume.sql），只做到「掛單厚不厚」，判斷還不完整，僅供參考。")
    if ob.get('verdict') == 'unknown':
        return (f'<div style="font-size:11px; color:#666; border-top:1px dashed #444; '
                f'padding-top:6px; margin-top:6px;">'
                f"<span class='m-tooltip'>📖 五檔買盤<span class='m-tooltiptext'>{_tip}</span></span>："
                f'{esc(ob.get("detail"))}</div>')
    color = {"strong": "#ff4d4d", "weak": "#00e676", "neutral": "#aaa"}.get(ob.get('verdict'), "#aaa")
    _ratio_txt = f"{ob.get('depth_ratio')}倍" if ob.get('depth_ratio') is not None else "—"
    _thicken_tag = ""
    if ob.get('is_thickening') is True:
        _thicken_tag = ' <span style="color:#f1c40f; font-size:11px;">📈買盤墊高中</span>'
    return (f'<div style="font-size:12px; border-top:1px dashed #444; padding-top:6px; '
            f'margin-top:6px; color:#aaa;">'
            f"<span class='m-tooltip'>📖 五檔買盤<span class='m-tooltiptext'>{_tip}</span></span>："
            f'<strong style="color:{color};">{esc(ob.get("label"))}（{esc(_ratio_txt)}）</strong>'
            f'{_thicken_tag}<div style="font-size:11px; color:#888; margin-top:2px;">'
            f'{esc(ob.get("detail"))}</div></div>')


def _fmt_today_liquidity(c):
    """
    【R96新增】今日流動性過濾器的顯示區塊——累積清單第9項。跟五檔買盤
    同一種顯示風格，資料只在有即時報價時才會有（attach_live_quotes
    查不到即時累計量時c.get('liquidity')就會是None，這裡直接不畫這塊）。
    """
    liq = c.get('liquidity')
    if not liq:
        return ""
    _tip = ("今天累計到目前為止的真實成交量 ÷ 近5日平均成交量：≥60%→流動性充足，"
            "可積極找標的；≤30%→量能清淡，滑價大，進場容易被磨損，建議觀望。")
    if liq.get('verdict') == 'unknown':
        return ""   # 資料不足時安靜不顯示，不強行畫一個灰色空白區塊
    color = {"adequate": "#ff4d4d", "thin": "#00e676", "moderate": "#aaa"}.get(liq.get('verdict'), "#aaa")
    _pct_txt = f"{liq.get('pct_of_avg')}%" if liq.get('pct_of_avg') is not None else "—"
    return (f'<div style="font-size:12px; border-top:1px dashed #444; padding-top:6px; '
            f'margin-top:6px; color:#aaa;">'
            f"<span class='m-tooltip'>💧 今日流動性<span class='m-tooltiptext'>{_tip}</span></span>："
            f'<strong style="color:{color};">{esc(liq.get("label"))}（{esc(_pct_txt)}）</strong>'
            f'<div style="font-size:11px; color:#888; margin-top:2px;">'
            f'{esc(liq.get("detail"))}</div></div>')


def _fmt_day_trader_and_margin(c):
    """
    【R96新增】當沖佔比+融資餘額籌碼濾網的顯示區塊——累積清單第5項，
    依附件26。兩個判斷合併在同一塊顯示（都屬於「市場情緒」這個主題），
    任一個沒有資料就只顯示有資料的那個，兩個都沒有就整塊不顯示。
    """
    dtr = c.get('day_trader_ratio')
    mgr = c.get('margin_regime')
    _parts = []

    if dtr and dtr.get('verdict') != 'unknown':
        _color = {"strong": "#ff4d4d", "weak": "#00e676", "neutral": "#aaa"}.get(dtr.get('verdict'), "#aaa")
        _parts.append(f'<div>當沖佔比：<strong style="color:{_color};">{esc(dtr.get("label"))}'
                      f'（{esc(dtr.get("ratio_pct"))}%）</strong></div>')
    if mgr and mgr.get('verdict') != 'unknown':
        _color = {"strong": "#ff4d4d", "weak": "#00e676", "neutral": "#aaa"}.get(mgr.get('verdict'), "#aaa")
        _parts.append(f'<div>融資水位：<strong style="color:{_color};">{esc(mgr.get("label"))}</strong></div>')

    if not _parts:
        return ""

    _tip = ("依附件26：融資餘額低檔/下降+當沖佔比<30%=散戶還沒進場、情緒偏冷，續抱空間還在；"
            "融資餘額創高+當沖佔比>40%=散戶大量進場接盤、投機過熱，主力容易趁高檔出貨。")
    return (f'<div style="font-size:12px; border-top:1px dashed #444; padding-top:6px; '
            f'margin-top:6px; color:#aaa;">'
            f"<span class='m-tooltip'>🎯 籌碼情緒<span class='m-tooltiptext'>{_tip}</span></span>："
            f'<div style="font-size:11px; margin-top:2px;">{"".join(_parts)}</div></div>')


def _load_official_chip_extras(symbol):
    """【2026-10-16】讀證交所／櫃買 OpenAPI 彙整資料（official_open_data）與融資券比率。10 分鐘進程內快取。
    回傳 {"alerts": [(級別, 文字)], "margin": {...}|None}；查不到或未啟用 Supabase 回空結構，不影響戰卡。"""
    empty = {"alerts": [], "margin": None}
    if SUPABASE_CONN is None:
        return empty
    cache = st.session_state.setdefault('_official_extras_cache', {})
    now = time.time()
    hit = cache.get(symbol)
    if hit and (now - hit[1]) < 600:
        return hit[0]
    out = {"alerts": [], "margin": None}
    try:
        import official_open_data as _OD
        from warroom_core import calc_margin_ratios as _cmr
        info = _OD.load_symbol(SUPABASE_CONN, symbol)
        out["alerts"] = _OD.summarize_alerts(info)
        mo = info.get("margin_otc")
        if mo:
            out["margin"] = {"use_pct": mo.get("margin_use_pct"), "ratio": mo.get("short_margin_ratio"),
                             "short_balance": mo.get("short_balance"), "date": mo.get("data_date")}
        else:
            r = (SUPABASE_CONN.table("twse_market_snapshot")
                 .select("trade_date,margin_balance,margin_limit,short_balance")
                 .eq("symbol", symbol).not_.is_("margin_balance", "null")
                 .order("trade_date", desc=True).limit(1).execute().data) or []
            if r:
                m = _cmr(r[0].get("margin_balance"), r[0].get("margin_limit"), r[0].get("short_balance"))
                out["margin"] = {"use_pct": m["margin_use_pct"], "ratio": m["short_margin_ratio"],
                                 "short_balance": r[0].get("short_balance"), "date": r[0].get("trade_date")}
        sbl = info.get("sbl_otc")
        if sbl and out["margin"] is not None:
            out["margin"]["sbl_balance"] = sbl.get("sbl_balance")
        q = info.get("qfii_otc")
        if q:
            out["qfii_pct"] = q.get("qfii_pct")
    except Exception as e:
        print(f"[_load_official_chip_extras] {symbol} 失敗（不影響戰卡）：{type(e).__name__}: {e}")
    cache[symbol] = (out, now)
    return out


def _fmt_official_open_data(c):
    """【2026-10-16】戰卡「官方公開資料」區塊：董監質押、內部人轉讓、停資停券、注意累計、交易狀態、券資比、融資使用率。
    全部來自證交所／櫃買 OpenAPI（政府資料開放授權）；沒有任何一項就整塊不顯示。"""
    code = c.get('code')
    if not code:
        return ""
    ex = _load_official_chip_extras(str(code))
    parts = []
    color = {"danger": "#ff4d4d", "warn": "#ffab00", "info": "#aaa"}
    for lvl, txt in ex["alerts"]:
        icon = {"danger": "🚨", "warn": "⚠️", "info": "ℹ️"}[lvl]
        parts.append(f'<div style="color:{color[lvl]};">{icon} {esc(txt)}</div>')
    m = ex.get("margin")
    if m and (m.get("ratio") is not None or m.get("use_pct") is not None):
        bits = []
        if m.get("ratio") is not None:
            bits.append(f'券資比 <strong>{m["ratio"]:.1f}%</strong>')
        if m.get("use_pct") is not None:
            bits.append(f'融資使用率 <strong>{m["use_pct"]:.1f}%</strong>')
        if m.get("short_balance") is not None:
            bits.append(f'融券餘額 {int(m["short_balance"]):,}張')
        if m.get("sbl_balance") is not None:
            bits.append(f'借券賣出餘額 {int(m["sbl_balance"]) // 1000:,}張')
        parts.append(f'<div style="color:#aaa;">📉 ' + "｜".join(bits) + f' <span style="color:#666;">（{esc(m.get("date"))}）</span></div>')
    if ex.get("qfii_pct") is not None:
        parts.append(f'<div style="color:#aaa;">🌏 外資持股比 <strong>{ex["qfii_pct"]:.1f}%</strong></div>')
    if not parts:
        return ""
    _tip = ("資料來源：證交所／櫃買中心 OpenAPI（董監質押比=設質股數/董監持股，≥30%警示、≥50%危險；"
            "券資比=融券餘額/融資餘額，偏高代表軋空題材但也代表空方壓力；融資使用率=融資餘額/融資限額，偏高代表散戶槓桿擁擠）。")
    return (f'<div style="font-size:12px; border-top:1px dashed #444; padding-top:6px; margin-top:6px; color:#aaa;">'
            f"<span class='m-tooltip'>🏛️ 官方公開資料<span class='m-tooltiptext'>{_tip}</span></span>"
            f'<div style="font-size:11px; margin-top:2px; line-height:1.7;">{"".join(parts)}</div></div>')


def _fmt_vwap_position(c):
    """
    【R96新增】VWAP位置的顯示區塊——累積清單第7項，Step 1收盤強弱的補充
    判斷角度（用均價線，不是用當日高低區間百分位）。只在有5分K資料時
    才會有值（attach_live_quotes批次查Supabase算出來的），沒有資料時
    安靜不顯示。
    """
    vp = c.get('vwap_position')
    if not vp or vp.get('verdict') == 'unknown':
        return ""
    color = {"strong": "#ff4d4d", "weak": "#00e676"}.get(vp.get('verdict'), "#aaa")
    _tip = ("用今天的5分K反推近似VWAP（成交量加權平均價），現價站上VWAP=多方守住，"
            "明天有機會延續；跌破VWAP=空方壓境，該注意風險。（依附件29「收盤前30分鐘的方向表態」，"
            "均價線是當天多空的分水嶺）")
    return (f'<div style="font-size:12px; border-top:1px dashed #444; padding-top:6px; '
            f'margin-top:6px; color:#aaa;">'
            f"<span class='m-tooltip'>📐 VWAP位置<span class='m-tooltiptext'>{_tip}</span></span>："
            f'<strong style="color:{color};">{esc(vp.get("label"))}（{vp.get("deviation_pct"):+.2f}%）</strong>'
            f'<div style="font-size:11px; color:#888; margin-top:2px;">VWAP≈{esc(vp.get("vwap"))}</div></div>')


def _fmt_daytrade_verdict_banner(c):
    """
    【R96新增】當沖建議橫幅——顯示evaluate_daytrade_recommendation()的
    綜合結論，跟波段建議橫幅並列但分開顯示、分開的顏色邏輯（不是同一套
    determine_signal()評分）。verdict值對應色彩沿用這個app既有的紅漲綠跌
    慣例：積極/偏多用紅色系，避開/否決用藍色系（呼應「🔵偏空防守」的
    既有配色），中性/資料不足用灰色。

    沒有daytrade_recommendation資料時（精簡路徑，fetch_intraday_extras=
    False，例如戰情速覽——雖然速覽根本不會呼叫這個函式，但持倉/雷達的
    完整卡片萬一這次沒查到當沖延伸資料，也不該顯示一個誤導的橫幅）
    完全不顯示，不留空白區塊或錯誤的「資料不足」大字報。
    """
    dr = c.get('daytrade_recommendation')
    if not dr or dr.get('verdict') == 'unknown':
        return ""

    _style = {
        'veto': ("#0d2b5c", "#2979ff", "🔵"),
        'avoid': ("#0d2b5c", "#2979ff", "🔵"),
        'watch_negative': ("#3a2f0d", "#f1c40f", "🟡"),
        'neutral': ("#2a2a2a", "#aaaaaa", "⚪"),
        'watch_positive': ("#3a2f0d", "#f1c40f", "🟡"),
        'aggressive': ("#5c1a0d", "#ff4d4d", "🔥"),
    }.get(dr['verdict'], ("#2a2a2a", "#aaaaaa", "⚪"))
    _bg, _color, _icon = _style

    _score_txt = f"分數 {dr['score']:+d}" if dr.get('score') is not None else ""   # :+d 強制整數格式，非數字會直接拋錯而不會夾帶標籤
    _veto_note = f"（{dr['veto_reason']}）" if dr.get('veto_reason') else ""

    return (f'<div style="background:{_bg}; border:1px solid {_color}; border-radius:6px; '
            f'padding:10px 12px; margin-bottom:10px;">'
            f'<div style="font-size:10px; color:#888; margin-bottom:2px;">⚡ 當沖建議</div>'
            f'<div style="display:flex; justify-content:space-between; align-items:center;">'
            f'<span style="font-size:18px; font-weight:bold; color:{_color};">'
            f'{_icon} {esc(dr["label"])}{esc(_veto_note)}</span>'
            f'<span style="font-size:11px; color:#888;">{_score_txt}</span></div>'
            f'<div style="font-size:12px; color:#ddd; margin-top:4px;">{esc(dr.get("detail", ""))}</div></div>')


_EVT_CACHE = {"key": None, "ts": 0.0, "data": {}}


def load_recent_events_map(codes, days=14):
    """【2026-10-07 F7】戰卡「📰 事件時間軸」：近 days 天重大訊息（mops_events）＋最新早盤情報的行事曆旗標（處置／注意／除權息／法說會）。
    回傳 {代號: {'flags':[...], 'events':[...]}}（只含有內容者）。失敗 → {}（不影響其他功能）；5 分鐘進程內快取。"""
    if SUPABASE_CONN is None or not codes:
        return {}
    import premarket as _pm
    codes = sorted({str(c) for c in codes})
    key = (tuple(codes), days)
    _now = time.time()
    if _EVT_CACHE["key"] == key and _now - _EVT_CACHE["ts"] < 300:
        return _EVT_CACHE["data"]
    out = {}
    try:
        today_s = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
        since = (date.fromisoformat(today_s) - timedelta(days=days)).isoformat()
        ev = []
        for i in range(0, len(codes), 100):
            ev += (SUPABASE_CONN.table("mops_events").select("symbol,ev_date,ev_time,category,direction,importance,subject")
                   .in_("symbol", codes[i:i + 100]).gte("ev_date", since).gte("importance", 1)
                   .order("ev_date", desc=True).limit(1000).execute().data) or []
        cal = {}
        try:
            b = (SUPABASE_CONN.table("premarket_brief").select("brief").order("brief_date", desc=True).limit(1).execute().data) or []
            if b:
                br_ = b[0].get("brief")
                br_ = json.loads(br_) if isinstance(br_, str) else (br_ or {})
                cal = br_.get("calendar") or {}
        except Exception:
            cal = {}
        for c in codes:
            v = _pm.card_event_view(c, ev, cal, today_s)
            if v["flags"] or v["events"]:
                out[c] = v
        _EVT_CACHE.update({"key": key, "ts": _now, "data": out})
    except Exception as e:
        print(f"[事件時間軸-讀取] 失敗（不影響其他功能）：{type(e).__name__}: {str(e)[:100]}")
        return {}
    return out


def _fmt_events_block(c):
    """戰卡「📰 近期事件」一小塊：行事曆旗標＋最近 3 筆重大訊息；沒有任何事件就不顯示（不佔版面）。純顯示，不影響評分。"""
    ev = c.get("recent_events")
    if not ev:
        return ""
    _dir = {1: "🔺", -1: "🔻"}
    lines = []
    if ev.get("flags"):
        lines.append('<div style="font-size:12px; color:#ffb74d;">' + "　".join(esc(f) for f in ev["flags"]) + "</div>")
    for e in ev.get("events") or []:
        lines.append(f'<div style="font-size:11px; color:#aaa;">{esc(e["date"])} {esc(e["time"])} '
                     f'{_dir.get(e["direction"], "")}[{esc(e["category"])}] {esc(e["subject"])}</div>')
    return ('<div style="background:#14181f; border-left:3px solid #ffb74d; padding:6px 8px; margin-bottom:8px; border-radius:3px;">'
            '<div style="font-size:10px; color:#888; margin-bottom:2px;">📰 近期事件（官方重大訊息／行事曆）</div>' + "".join(lines) + "</div>")


_BSTYLE_CACHE = {"key": None, "ts": 0.0, "data": {}}
_BSTYLE_TTL_SEC = 300


def load_broker_style_map(codes, hist_days=5):
    """
    【2026-10-05 新增】讀 broker_style_daily（排程端算好的分點型態彙總），給戰卡與戰情速覽用。
    回傳 {代號: {'latest': 最新一筆, 'hist': [最新→較舊，最多 hist_days 筆], 'stale': 該檔最新資料日是否落後全市場最新資料日}}。
    失敗/表不存在 → {}（呼叫端顯示「暫無資料」，不影響其他功能）。5 分鐘進程內快取，避免每次互動都打資料庫。
    """
    if SUPABASE_CONN is None or not codes:
        return {}
    codes = sorted({str(c) for c in codes})
    key = (tuple(codes), hist_days)
    _now = time.time()
    if _BSTYLE_CACHE["key"] == key and _now - _BSTYLE_CACHE["ts"] < _BSTYLE_TTL_SEC:
        return _BSTYLE_CACHE["data"]
    out = {}
    try:
        top = (SUPABASE_CONN.table("broker_style_daily").select("log_date")
               .order("log_date", desc=True).limit(1).execute().data or [])
        if not top:
            return {}
        latest = str(top[0]["log_date"])[:10]
        since = (date.fromisoformat(latest) - timedelta(days=max(hist_days * 2, 6))).isoformat()
        for i in range(0, len(codes), 100):
            chunk = codes[i:i + 100]
            res = (SUPABASE_CONN.table("broker_style_daily").select("*")
                   .in_("symbol", chunk).gte("log_date", since)
                   .order("log_date", desc=True).limit(1000).execute())
            for r in (res.data or []):
                out.setdefault(r["symbol"], {"hist": []})["hist"].append(r)
        for e in out.values():
            e["hist"] = sorted(e["hist"], key=lambda r: str(r["log_date"]), reverse=True)[:hist_days]
            e["latest"] = e["hist"][0] if e["hist"] else None
            e["stale"] = bool(e["latest"] and str(e["latest"]["log_date"])[:10] < latest)
        _BSTYLE_CACHE.update({"key": key, "ts": _now, "data": out})
    except Exception as e:
        print(f"[分點型態-讀取] 失敗（不影響其他功能）：{type(e).__name__}: {str(e)[:100]}")
        return {}
    return out


def broker_style_short_text(c):
    """戰情速覽用的一格文字：『🏗️建倉主導 建41/沖9/外12』；沒有資料 → '—'。"""
    bs = (c or {}).get("broker_style") or {}
    return _bstyle.short_label(bs.get("latest"))


def _fmt_broker_style_block(c):
    """
    【2026-10-05 新增，取代已取消的「隔日沖候選／持倉」橫幅】戰卡上的「分點型態」區塊：
    一眼看出今天前15大買超分點裡，是「隔日沖型」買得多，還是「真建倉型」買得多。
    資料來自 broker_style_daily（排程算好；規則見 broker_style.py）。純顯示，不影響任何評分/決策。
    """
    bs = c.get("broker_style")
    rec = (bs or {}).get("latest")
    if not rec:
        return ('<div style="font-size:11px; color:#666; margin-bottom:8px;">'
                '🏦 分點型態：此檔未納入分點追蹤，或彙總尚未產生</div>')
    detail = rec.get("detail") or {}
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except Exception:
            detail = {}
    verdict = rec.get("verdict") or "nodata"
    emoji, vtext = _bstyle.VERDICT_LABELS.get(verdict, ("⚪", "天數不足"))
    vcolor = {"build": "#ff4d4d", "flip": "#b794ff", "foreign": "#4da6ff", "mixed": "#f1c40f"}.get(verdict, "#aaaaaa")
    vbg = {"build": "#2a1515", "flip": "#241a3a", "foreign": "#122338", "mixed": "#2e2810"}.get(verdict, "#1f1f1f")
    n_days = int(rec.get("hist_days") or 0)
    d_txt = esc(str(rec.get("log_date", ""))[5:10].replace("-", "/"))   # 顯示用；下方與 price_date 比對時用同一個 str（日期不含需跳脫字元）
    stale_txt = "（非最新資料日）" if (bs or {}).get("stale") else ""

    def _lots(v):
        return f"{int(v or 0):,}"

    fp, bp, gp = float(rec.get("flip_pct") or 0), float(rec.get("build_pct") or 0), float(rec.get("foreign_pct") or 0)
    up = max(0.0, 100.0 - fp - bp - gp)
    cnt = detail.get("cnt") or {}
    bar = (f'<div style="display:flex; height:10px; border-radius:5px; overflow:hidden; margin:6px 0; background:#333;">'
           f'<div style="width:{fp}%; background:#9b6dff;" title="隔日沖型 {fp:.0f}%"></div>'
           f'<div style="width:{bp}%; background:#ff4d4d;" title="建倉型 {bp:.0f}%"></div>'
           f'<div style="width:{gp}%; background:#2979ff;" title="外資型 {gp:.0f}%"></div>'
           f'<div style="width:{up}%; background:#666;" title="未判 {up:.0f}%"></div></div>')
    legend = (f'<span style="color:#b794ff;">🎲 隔日沖型 {_lots(rec.get("flip_buy"))}張({esc(cnt.get("flip", 0))}家)</span>　'
              f'<span style="color:#ff6b6b;">🏗️ 建倉型 {_lots(rec.get("build_buy"))}張({esc(cnt.get("build", 0))}家)</span>　'
              f'<span style="color:#6db3ff;">🌐 外資型 {_lots(rec.get("foreign_buy"))}張({esc(cnt.get("foreign", 0))}家)</span>　'
              f'<span style="color:#999;">❔ 未判 {_lots(rec.get("other_buy"))}張({esc(cnt.get("unknown", 0))}家)</span>')
    notes = []
    if int(rec.get("flip_buy") or 0) > 0:
        _share = ""
        try:   # 只有「價格資料日＝分點資料日」時才能拿成交量對比，否則不顯示（避免拿別天的量比）
            _vol = float(c.get("vol") or 0)
            if _vol > 0 and str(c.get("price_date", "")) == d_txt:
                _share = f"，約占當日成交量 {int(rec['flip_buy']) / _vol * 100:.1f}%"
        except Exception:
            _share = ""
        notes.append(f"🎲 隔日沖型買超 {_lots(rec['flip_buy'])}張 → 明日潛在賣壓{_share}")
    if int(rec.get("flip_sell") or 0) > 0:
        notes.append(f"🎲 隔日沖型今日賣超 {_lots(rec['flip_sell'])}張（前一日隔日沖買盤倒貨中）")
    if int(rec.get("build_buy") or 0) > 0 or int(rec.get("build_net_win") or 0) != 0:
        notes.append(f"🏗️ 建倉型近{esc(detail.get('window', ''))}日累計淨買 {int(rec.get('build_net_win') or 0):+,}張")
    if int(rec.get("build_sell") or 0) > 0:
        notes.append(f'<span style="color:#f1c40f;">⚠️ 建倉型今日賣超 {_lots(rec["build_sell"])}張（建倉者有人出貨）</span>')

    def _names(key, extra):
        items = []
        for x in (detail.get(key) or [])[:3]:
            tag = extra(x)
            items.append(f'{esc(x.get("b", ""))} {int(x.get("n", 0)):+,}{tag}')   # tag 由 extra() 產生，已在其內跳脫
        return "、".join(items)

    name_lines = []
    _fl = _names("flip", lambda x: f'({esc(x.get("why"))})' if x.get("why") else "")
    _bl = _names("build", lambda x: f'(連買{esc(x.get("k", 0))}日)' if int(x.get("k", 0) or 0) >= 2 else "")
    _gl = _names("foreign", lambda x: "")
    if _fl:
        name_lines.append(f'<span style="color:#b794ff;">🎲</span> {_fl}')
    if _bl:
        name_lines.append(f'<span style="color:#ff6b6b;">🏗️</span> {_bl}')
    if _gl:
        name_lines.append(f'<span style="color:#6db3ff;">🌐</span> {_gl}')

    trend = ""
    _hist = list(reversed((bs or {}).get("hist") or []))
    if len(_hist) >= 2:
        parts = [f'{esc(str(h["log_date"])[5:10].replace("-", "/"))}{_bstyle.VERDICT_LABELS.get(h.get("verdict"), ("⚪", ""))[0]}'
                 for h in _hist]
        trend = ('<div style="font-size:11px; color:#888; margin-top:3px;">近' + str(len(_hist)) + '日：'
                 + " → ".join(parts) + '</div>')
    maturity = (f'<span style="color:#f1c40f;">（僅累積{n_days}個資料日，判讀僅供參考）</span>'
                if 0 < n_days < 10 else f'<span style="color:#666;">（累積{n_days}個資料日）</span>')
    _tip = ("只看每檔每天『買超前15＋賣超前15』的分點（不是全市場）。分類是啟發式規則：①隔日沖型＝這家分點在這檔『買超後隔天賣出≥50%』"
            "的次數佔多數（實測），或在隔日沖名單且還沒有觀察結果（名單）；②建倉型＝買超後隔天沒賣、近期累計淨買為正；"
            "③外資型＝外資券商（美林/摩根/高盛/瑞銀…），不歸入隔日沖也不歸入建倉；④未判＝新進、沒有歷史可判。"
            "百分比＝各型態買超張數 ÷ 前15大買超合計。同一分點底下客戶眾多，只能當參考，不是結論。")
    return (f'<div style="background:{vbg}; border:1px solid {vcolor}; border-radius:6px; '
            f'padding:10px 12px; margin-bottom:10px;">'
            f"<div style=\"font-size:10px; color:#888; margin-bottom:2px;\">🏦 分點型態　資料日 {d_txt}{stale_txt} {maturity}"
            f" <span class='m-tooltip'>ⓘ<span class='m-tooltiptext'>{_tip}</span></span></div>"
            f'<div style="display:flex; justify-content:space-between; align-items:center;">'
            f'<span style="font-size:18px; font-weight:bold; color:{vcolor};">{emoji} {vtext}</span>'
            f'<span style="font-size:11px; color:#aaa;">隔日沖 {fp:.0f}% ｜ 建倉 {bp:.0f}% ｜ 外資 {gp:.0f}%</span></div>'
            f'{bar}'
            f'<div style="font-size:12px; color:#ddd;">{legend}</div>'
            + ("".join(f'<div style="font-size:12px; color:#ddd; margin-top:3px;">{n}</div>' for n in notes))
            + ("".join(f'<div style="font-size:12px; color:#bbb; margin-top:3px;">{n}</div>' for n in name_lines))
            + trend + '</div>')


def _fmt_main_force_cost(c):
    """
    【V160 延伸2】主力成本免費替代估計的顯示區塊。

    刻意把三個數字分開列而不是合成一個「主力成本」：它們語意不同——
    VWAP20/60 是「整體市場平均成本」，爆量日均價才偏向「大資金成本」。
    合成一個數字會讓你無法判斷該信哪個，也無法跟籌碼K線對照校正。
    抓不到就明講「資料不足」，不填假數字。
    """
    mf = c.get('mf_cost')
    if not mf:
        return ('<div style="font-size:12px; color:#888; border-top:1px dashed #444; '
                'padding-top:6px; margin-top:6px;">📐 主力成本估計：股價資料不足，無法估算</div>')

    def _one(label, val, dev, tip):
        if val is None:
            return f'<span style="color:#666;">{label} —</span>'
        dev_color = "#ff4d4d" if (dev or 0) > 0 else ("#00c853" if (dev or 0) < 0 else "#888")
        dev_txt = f'<span style="color:{dev_color};">({dev:+.1f}%)</span>' if dev is not None else ""
        return (f"<span class='m-tooltip' style='color:#aaa;'>{label}"
                f"<span class='m-tooltiptext'>{tip}</span></span> "
                f"<strong style='color:#00d2ff;'>{esc(val)}</strong> {dev_txt}")

    parts = [
        _one("VWAP20", mf.get('vwap20'), mf.get('dev_vwap20'),
             "近20日成交量加權平均價＝短期市場平均成本。現價高於它代表短線持有者平均在賺。"),
        _one("VWAP60", mf.get('vwap60'), mf.get('dev_vwap60'),
             "近60日成交量加權平均價＝中期市場平均成本，比VWAP20更能代表波段持有者的成本。"),
        _one(f"爆量均價({esc(mf.get('heavy_days', 0))}日)", mf.get('heavy_vwap'), mf.get('dev_heavy'),
             "只取近60日成交量最大的25%個交易日算加權均價。大單進場通常伴隨爆量，"
             "所以這個數字比一般VWAP更偏向「大資金的成本」，是分點主力成本的免費近似。"),
    ]
    return (f'<div style="font-size:12px; border-top:1px dashed #444; padding-top:6px; '
            f'margin-top:6px; color:#aaa;">📐 <b style="color:#f1c40f;">主力成本估計</b>'
            f'<span style="color:#666;">（免費替代，非分點實際成本）</span><br>'
            f'{" ｜ ".join(parts)}</div>')


def _fmt_vwap(c, key, label, color):
    """把 VWAP 區塊壓成單行 HTML；無資料時明確顯示原因，不用 0 帶過。"""
    v = c.get(key)
    price = float(c.get('price', 0) or 0)
    tip = ("<span class='m-tooltiptext'>回推法人「連續同方向買/賣超」區間，以每日典型價(H+L+C)/3"
           "對法人張數加權，估算其真實平均成本。現價低於買超成本＝法人套牢，反彈易遇解套賣壓；"
           "現價高於買超成本＝法人有浮額獲利，拉抬意願較高。</span>")
    if not v:
        return (f"<div style='font-size:12px; color:#a8bccf;'>{esc(label)}: <span class='m-tooltip'>"
                f"— 需先同步近日籌碼{tip}</span></div>")
    dev = ((price - v['vwap']) / v['vwap'] * 100) if v['vwap'] > 0 else 0.0
    dev_c = "#ff4d4d" if dev > 0 else "#00FF00"
    # 【R96修復】原本這裡「連續N日(±X張)」的顏色用呼叫端傳進來的固定color參數
    # （外資固定紅、投信固定黃），不管實際是買超還是賣超都一樣——「連續賣超」
    # 顯示紅色，違反這個app「紅漲綠跌」的既有慣例（賣超是偏空訊號，該用綠色）。
    # 改成依v['side']判斷：買超用紅、賣超用綠，不再用呼叫端傳入的color（那個
    # 參數保留給呼叫端未來若有其他用途，這裡先不用它決定這個顏色）。
    _side_color = "#ff4d4d" if v['side'] == '買超' else "#00c853"
    return (f"<div style='font-size:12px; color:#bbb;'><span class='m-tooltip'>{esc(label)}{tip}</span>: "
            f"連續{esc(v['side'])} <strong style='color:{_side_color};'>{esc(v['days'])}日 ({v['lots']:+,}張)</strong> | "
            f"成本 <strong style='color:#00d2ff;'>{v['vwap']:.2f}元</strong> | "
            f"現價乖離 <strong style='color:{dev_c};'>{dev:+.1f}%</strong></div>")


def _pick_col(cols, must_all, must_none=()):
    for c in cols:
        s = str(c)
        if all(k in s for k in must_all) and not any(k in s for k in must_none):
            return c
    return None


def t86_net_columns(cols):
    """T86 CSV 表頭 → (外資, 投信, 自營商) 買賣超欄名。
    【R75】「外陸資買賣超股數(不含外資自營商)」同時含「自營商」「買賣超」，自營商欄必須排除含「外」的欄位。"""
    def unique(predicate):
        matches = [c for c in cols if predicate(str(c))]
        return matches[0] if len(matches) == 1 else None
    f = unique(lambda c: '外陸資' in c and '買賣超' in c)
    if f is None:
        f = unique(lambda c: '外資' in c and '買賣超' in c and '自營' not in c)
    t = unique(lambda c: '投信' in c and '買賣超' in c)
    d = unique(lambda c: '自營商' in c and '買賣超' in c
               and not any(word in c for word in ('外', '自行買賣', '避險')))
    return f, t, d


def t86_import_rows(df, file_date, code_col, f_col, t_col, d_col):
    """Validate the whole file before either local or cloud writes. Share units stay integer."""
    from datetime import date
    from decimal import Decimal, InvalidOperation
    date.fromisoformat(file_date)
    if not all((code_col, f_col, t_col, d_col)) or len(set(df.columns)) != len(df.columns):
        raise ValueError("法人合計欄位缺漏或重複")
    # pandas mangles duplicate CSV headers as '.1'; reject those before selecting values.
    if any(re.search(r"\.\d+$", str(c)) for c in df.columns):
        raise ValueError("CSV 欄位重複或不明")
    def lots(value):
        try:
            number = Decimal(str(value).strip().replace(',', ''))
        except InvalidOperation:
            raise ValueError("法人數值無效") from None
        if not number.is_finite() or number != number.to_integral_value():
            raise ValueError("法人數值缺漏或非整數股數")
        return int(number / 1000)
    rows, seen = [], set()
    for _, row in df.iterrows():
        code = str(row[code_col]).strip()
        if len(code) != 4 or not code.isdigit():
            continue  # ETF、權證及合計列不屬此匯入母體。
        if code in seen:
            raise ValueError("證券代號重複")
        seen.add(code)
        rows.append((file_date, code, lots(row[f_col]), lots(row[t_col]), lots(row[d_col])))
    if not rows:
        raise ValueError("沒有有效普通股資料")
    return rows



def _detect_mops_industry(cols):
    """
    【R98續33新增，總指揮官方向：MOPS財報自助上傳，避免每次都要透過對話
    貼SQL消耗大量資源】用CSV表頭的欄位組合，自動判斷這份MOPS財報CSV
    屬於哪個產業別（不需要總指揮官自己選，系統自動辨識）。判斷順序刻意
    講究：先判斷「有沒有這個產業獨有的欄位」，避免用太籠統的關鍵字
    (例如「收益」兩個字，一般業的「其他收益及費損淨額」欄位裡也有這
    兩個字，若隨便用substring比對會誤判)。

    回傳 (industry_note, revenue_col, gross_profit_col, operating_income_col,
          net_income_col, eps_col) 或 None（辨識不出來）。
    """
    eps_col = next((c for c in cols if c.startswith('基本每股盈餘')), None)
    if '保險服務結果' in cols:
        return ('保險業', '保險服務結果', None, '營業利益（損失）', '本期淨利（淨損）', eps_col)
    if '營業收入' in cols:
        gp_col = '營業毛利（毛損）淨額' if '營業毛利（毛損）淨額' in cols else None
        return ('一般業', '營業收入', gp_col, '營業利益（損失）', '本期淨利（淨損）', eps_col)
    if '保險其他營業成本' in cols:
        return ('金控業', '淨收益', None, None, '本期稅後淨利（淨損）', eps_col)
    if '呆帳費用、承諾及保證責任準備提存' in cols:
        return ('銀行業', '利息淨收益', None, None, '本期稅後淨利（淨損）', eps_col)
    if '收益' in cols and '支出及費用' in cols:
        return ('證券期貨業', '收益', None, '營業利益', '本期淨利（淨損）', eps_col)
    if '收入' in cols and '支出' in cols:
        return ('其他業', '收入', None, None, '本期淨利（淨損）', eps_col)
    return None


def build_backtest_advice(summary_df):
    """
    【V160 新增】把回測數字轉成「所以我該怎麼做」的總結建議。

    總指揮官回報：回測跑完只給一張表，還要自己解讀。這裡直接把結論講白：
    哪個訊號值得照做、哪個訊號在這檔股票身上不準、樣本夠不夠。

    判讀標準（刻意寫死並公開，讓你知道建議是怎麼來的，不是黑箱）：
      勝率 ≥ 60% 且樣本 ≥ 10 → 值得照做
      勝率 45~60%           → 跟丟銅板差不多，需搭配其他條件
      勝率 < 45% 且樣本 ≥ 10 → 這檔在此訊號上反指標，反向思考
      樣本 < 10             → 樣本太少，不做結論（不是「不準」，是「不知道」）
    """
    if summary_df is None or summary_df.empty:
        return ["樣本不足，無法產生建議。"]

    good, bad, weak, thin = [], [], [], []
    for _, r in summary_df.iterrows():
        sig = r.get('訊號', '')
        n = int(r.get('樣本數', 0) or 0)
        wr = r.get('10日勝率%', r.get('3日勝率%'))
        if n < 10 or wr is None or (isinstance(wr, float) and pd.isna(wr)):
            thin.append(f"{sig}（樣本{n}）")
            continue
        wr = float(wr)
        if wr >= 60:
            good.append(f"{sig}：勝率 {wr:.0f}%／樣本 {n}")
        elif wr < 45:
            bad.append(f"{sig}：勝率 {wr:.0f}%／樣本 {n}")
        else:
            weak.append(f"{sig}：勝率 {wr:.0f}%／樣本 {n}")

    out = []
    if good:
        out.append("✅ **值得照做**：" + "；".join(good)
                   + " —— 這些訊號在這檔股票上歷史命中率夠高，出現時可提高信心。")
    if bad:
        out.append("🔄 **反指標**：" + "；".join(bad)
                   + " —— 勝率低於擲硬幣，這檔在此訊號出現時反而常走反向，別照做。")
    if weak:
        out.append("⚖️ **不具參考性**：" + "；".join(weak)
                   + " —— 接近隨機，單看這個訊號等於沒有優勢，必須搭配籌碼或大盤條件。")
    if thin:
        out.append("📭 **樣本不足**：" + "、".join(thin)
                   + " —— 樣本太少不下結論。這是「還不知道」，不是「不準」，可拉長回測年數再看。")
    if not (good or bad):
        out.append("⚠️ 整體結論：這檔股票沒有任何訊號達到可信賴的勝率水準，"
                   "代表它的走勢對這套技術訊號不敏感，建議別把它當主力標的。")
    out.append("＿＿＿\n提醒：以上只是這**單一檔股票**的歷史統計，"
               "不等於整體策略勝率，也不保證未來重現。要看策略整體表現請用「手動vs系統PK」。")
    return out


def assess_filter_stability(walkforward_df):
    """
    【R77新增】把滾動驗證的結果，濃縮成「這個濾網穩不穩定」的判讀，不用
    自己盯著一堆數字猜。

    判讀邏輯：算每個濾網在所有窗口間命中率的標準差。標準差小＝各期間表現
    接近（穩定，是「高原區」）；標準差大＝某些期間好、某些期間差（不穩定，
    可能只是特定市場環境下的「孤峰」巧合，不是普遍有效的訊號）。

    這是簡單的統計判讀，不是複雜模型——標準差門檻(15/25個百分點)是合理但
    主觀的起始值，之後可以根據實際觀察到的分佈調整，不是寫死不能改的鐵律。

    回傳DataFrame[濾網條件, 窗口數, 命中率平均%, 命中率標準差, 穩定性判讀]，
    依命中率平均由高到低排序。

    【R98續124修復，總指揮官指示3日改5日】summarize_filter_backtest_
    walkforward()回傳的欄位已經改成'5日勝率%'(不再是'3日勝率%')，這裡
    跟著改，不然會直接KeyError——這支函式直接消費那支函式的輸出，兩邊
    欄位名稱本來就要保持一致。
    """
    if walkforward_df.empty:
        return pd.DataFrame()
    out = []
    for f, grp in walkforward_df.groupby('濾網條件'):
        rates = grp['5日勝率%']
        n = len(rates)
        mean_rate = round(rates.mean(), 1)
        std_rate = round(rates.std(), 1) if n > 1 else None
        if n < 2:
            verdict = "⚪ 只有1個窗口，還無法判斷穩定性"
        elif std_rate is not None and std_rate < 15:
            verdict = "🟢 穩定（高原區，各期間表現接近）"
        elif std_rate is not None and std_rate < 25:
            verdict = "🟡 中等波動（部分期間效果較弱）"
        else:
            verdict = "🔴 高度不穩定（疑似孤峰，可能只在特定市況有效）"
        out.append({
            '濾網條件': f, '窗口數': n, '命中率平均%': mean_rate,
            '命中率標準差': std_rate if std_rate is not None else '—',
            '穩定性判讀': verdict,
        })
    return pd.DataFrame(out).sort_values('命中率平均%', ascending=False)


def _clean_symbol_keyed_dict(d):
    """
    把一個「以股票代號為key」的dict，key清洗過(去除$前綴等)後回傳新dict。
    清洗後兩個key撞在一起是可接受的（後面覆蓋前面），理論上不該同時存在
    "$2330"和"2330"兩個代表同一檔股票的key。
    """
    if not isinstance(d, dict):
        return d
    return {_clean_symbol(k): v for k, v in d.items()}


def _classify_dividend_date(date_str):
    """
    【V160 新增】判斷這個除權息日期是「已經過去」還是「還沒到」，回傳 'past'／'future'／'unknown'。
    同時處理民國格式（TWSE）與西元ISO格式（FinMind 備援來源）。
    總指揮官回報：原本只顯示一串數字日期，要自己心算比對今天日期才知道是不是已經除完了，
    容易誤判成「還沒資料」。這裡直接把結論算出來。
    """
    s = str(date_str).strip()
    try:
        if len(s) == 10 and s[4] == '-' and s[7] == '-':
            div_date = datetime.strptime(s, '%Y-%m-%d').date()
        elif len(s) == 7 and s.isdigit():
            roc_y, m, d = int(s[:3]), int(s[3:5]), int(s[5:7])
            div_date = datetime(roc_y + 1911, m, d).date()
        elif len(s) == 8 and s.isdigit():
            div_date = datetime(int(s[:4]), int(s[4:6]), int(s[6:8])).date()
        else:
            return 'unknown'
        return 'past' if div_date < datetime.now(TAIPEI_TZ).date() else 'future'
    except (ValueError, TypeError):
        return 'unknown'


def summarize_calibration_by_broker(rows):
    """
    【V160 新增】把校正紀錄按券商分組，回答總指揮官的問題：
    「前五大券商裡，哪家的買均價數字跟我們的估計比較一致？」

    ⚠️ 誠實說明這個比較的真正意義：我們沒有「絕對正確」的主力成本可以當標準答案，
    能比的只是「哪家券商的買均價，長期下來跟我們的免費估計法算出的數字比較接近」。
    這回答的是「哪家券商的數字最貼近我們的估計」，不是「哪家券商客觀上最準」——
    如果我們的估計法本身有系統性偏差，這個排名也會跟著偏。這點必須先講清楚，
    不能讓這個功能看起來像在下一個它給不出的結論。

    回傳 dict: {券商名稱: {筆數, 平均絕對誤差, 系統性偏差}}，依平均絕對誤差排序（越準排越前面）。
    """
    if not rows:
        return {}
    by_broker = {}
    for r in rows:
        b = r.get('broker_name') or r.get('source_note') or '未分類'
        by_broker.setdefault(b, []).append(r)
    out = {}
    for b, rs in by_broker.items():
        s = summarize_calibration(rs)
        if s:
            out[b] = s
    return dict(sorted(out.items(), key=lambda kv: kv[1]['mean_abs_err']))


def get_intraday_projection(vol_today):
    """
    【V157 新增】統一的「今日推估全天量」計算，讓總量列的量增縮判斷跟爆量比
    使用同一套基準，不再各算各的。
    回傳 (is_intraday, projected_vol_today, time_ratio)：
    - is_intraday=False 時，projected_vol_today 就是 vol_today 本身（已收盤或非交易日）。
    - time_ratio 過小（剛開盤）時的估算值波動很大，UI 端會加註警語，不單獨隱藏數字。

    【R96修復——重大bug】原本用datetime.now()（沒有指定時區），在Streamlit
    Cloud的UTC執行環境下，會把「現在UTC時間」誤當「現在台灣時間」直接跟
    09:00/13:30比較——台灣整段交易時段(09:00-13:30)換算成UTC是
    (01:00-05:30)，永遠落在這裡寫死的09:00門檻之前，導致「盤中量能推估」
    在真正的盤中時段反而一直誤判成「還沒開盤」，回傳projected_vol_today=0，
    這正是總指揮官反映「爆量比顯示0.0x、量縮-100%」這個離譜數字的根因。
    改用datetime.now(TAIPEI_TZ)明確取得正確時區的當下時間，不管執行環境
    系統時鐘是哪個時區，這裡都會拿到正確的台灣時間。
    """
    now = datetime.now(TAIPEI_TZ)
    if now.weekday() >= 5:
        return False, vol_today, 1.0
    start_time = datetime.combine(now.date(), dt_time(9, 0), tzinfo=TAIPEI_TZ)
    end_time = datetime.combine(now.date(), dt_time(13, 30), tzinfo=TAIPEI_TZ)
    if now < start_time:
        return True, 0.0, 0.0
    if now > end_time:
        return False, vol_today, 1.0
    elapsed_mins = (now - start_time).total_seconds() / 60.0
    time_ratio = max(0.05, elapsed_mins / 270.0)   # 下限 0.05，避免開盤瞬間除以極小值失真爆表
    projected = vol_today / time_ratio
    return True, projected, time_ratio


def _format_live_date_human(raw_date):
    """
    【R98續24新增，總指揮官反映速覽表格「即時日期」欄位看不懂】原始值
    是TWSE MIS回傳的"d"欄位，格式是純數字字串"20260825"這種——要心算
    才知道是不是今天，總指揮官反映容易看錯/誤判成今天剛抓到的新資料。
    改成人話：等於今天就直接顯示「今日」，不是今天就顯示「8月25日」
    這種好讀格式。查無資料/格式不對時誠實顯示"—"，不編造。
    """
    if not raw_date:
        return "—"
    raw_date = str(raw_date).strip()
    today_str = datetime.now(TAIPEI_TZ).strftime('%Y%m%d')
    if raw_date == today_str:
        return "今日"
    try:
        # 支援"20260825"或"2026-08-25"兩種常見格式，其他格式誠實原樣顯示
        _digits = raw_date.replace('-', '').replace('/', '')
        if len(_digits) == 8 and _digits.isdigit():
            _month = int(_digits[4:6])
            _day = int(_digits[6:8])
            return f"{_month}月{_day}日"
        return raw_date
    except Exception:
        return raw_date


def _fmt_daytrade_summary(c):
    """
    【R96架構調整】當沖摘要區——現在每次渲染完整戰卡都會呼叫（不再需要
    先切換「當沖模式」）。把當沖時效性最高的幾項資訊濃縮成單行、集中
    顯示在卡片價格區正下方——原本三大戰區完整保留在下面當詳細參考，
    這裡不刪減、不取代任何既有資訊，純粹是「加一個更快能看到重點的
    捷徑視窗」。

    這塊會顯示多少內容，取決於呼叫端在attach_live_quotes()有沒有傳
    fetch_intraday_extras=True：True時（查看單一檔完整戰卡、持倉/雷達
    區塊）VWAP跟9:30三關才會有資料；戰情速覽的精簡表格根本不會呼叫
    render_stock_card_ui()（那是表格不是完整卡片），所以這個函式也不
    會在那裡被呼叫，不用擔心速覽變慢。

    設計原則：每一項都用「有資料才顯示該行，沒資料完全不留空行」的方式
    處理，避免波段股票或非交易時段查看時，這塊變成一堆「資料不足」的
    灰色雜訊——寧可整塊看起來精簡，也不要塞滿等待中的提示佔版面。
    只有當「一項都沒有資料」時，才顯示一行極簡的等待提示，而不是完全
    不顯示這個區塊（讓使用者知道這是有在運作的功能、只是現在沒東西，
    不是功能故障）。
    """
    _rows = []

    # 9:30三關（查15）——排程算好、Supabase讀取的結果
    _gate = c.get('intraday_gate')
    if _gate and _gate.get('overall_verdict'):
        _gv = _gate['overall_verdict']
        _gcolor = {"pass": "#ff4d4d", "fail": "#00e676"}.get(_gv, "#888")
        _glabel = _gate.get("overall_label", "")
        # 【R97修復，見開發歷程.md「等待9:30資料誤導文字排查」章節】
        # "等待9:30資料"是09:24-10:00當天早上輪詢期間，gate1資料還不夠
        # 判斷時寫進資料庫的靜態標籤，早上那個時間點顯示是準確的（真的
        # 還在等），但存進資料庫後，這句話會原封不動顯示一整天——下午
        # 甚至隔天看，都還是講「等待9:30資料」，讓人誤以為系統卡住，
        # 其實是「今天早上的輪詢時段內，這檔股票就是沒抓到足夠的5分K
        # 資料」，跟現在幾點無關。這裡依現在時間判斷，超過10:00就換成
        # 更準確、不會誤導的說法。
        if _glabel == "等待9:30資料" and datetime.now(TAIPEI_TZ).time() >= dt_time(10, 0):
            _glabel = "今天資料不足，無法判斷（可能沒被列入輪詢清單，或早上輪詢時沒抓到足夠5分K）"
        _rows.append(f'<div>⏱️ 9:30三關：<strong style="color:{_gcolor};">'
                     f'{esc(_glabel)}</strong></div>')

    # 五檔盤口（Step 5，本來就已經算好，這裡複用）
    ob = c.get('order_book')
    if ob and ob.get('verdict') not in (None, 'unknown'):
        _obcolor = {"strong": "#ff4d4d", "weak": "#00e676", "neutral": "#aaa"}.get(ob.get('verdict'), "#aaa")
        _ratio_txt = f"{ob.get('depth_ratio')}倍" if ob.get('depth_ratio') is not None else "—"
        _rows.append(f'<div>📖 五檔盤口：<strong style="color:{_obcolor};">'
                     f'{esc(ob.get("label"))}（{esc(_ratio_txt)}）</strong></div>')

    # VWAP位置（累積清單第7項，複用）
    vp = c.get('vwap_position')
    if vp and vp.get('verdict') != 'unknown':
        _vpcolor = {"strong": "#ff4d4d", "weak": "#00e676"}.get(vp.get('verdict'), "#aaa")
        _rows.append(f'<div>📐 VWAP：<strong style="color:{_vpcolor};">'
                     f'{esc(vp.get("label"))}（{vp.get("deviation_pct"):+.2f}%）</strong></div>')

    # 反彈健康度（累積清單第6項，複用——當沖更需要這種盤中急殺後的即時判斷）
    rh = c.get('rebound_health')
    if rh and rh.get('verdict') not in (None, 'unknown'):
        _rhcolor = {"strong": "#ff4d4d", "weak": "#00e676", "neutral": "#aaa"}.get(rh.get('verdict'), "#aaa")
        _rows.append(f'<div>📉 反彈健康度：<strong style="color:{_rhcolor};">'
                     f'{esc(rh.get("label"))}</strong></div>')

    # 今日流動性（累積清單第9項，複用——當沖尤其該避開清淡盤）
    liq = c.get('liquidity')
    if liq and liq.get('verdict') != 'unknown':
        _liqcolor = {"adequate": "#ff4d4d", "thin": "#00e676", "moderate": "#aaa"}.get(liq.get('verdict'), "#aaa")
        _rows.append(f'<div>💧 流動性：<strong style="color:{_liqcolor};">'
                     f'{esc(liq.get("label"))}</strong></div>')

    if not _rows:
        return ('<div style="background:#12161c; border:1px dashed #444; border-radius:6px; '
                'padding:8px 10px; margin-bottom:10px; font-size:12px; color:#666;">'
                '⚡ 當沖摘要：目前沒有可顯示的盤中資料（可能是非交易時段，或今天'
                '5分K資料還沒開始收集）。</div>')

    return (f'<div style="background:#12161c; border:1px solid #3a3f4a; border-radius:6px; '
            f'padding:8px 10px; margin-bottom:10px;">'
            f'<div style="font-size:12px; color:#f1c40f; font-weight:bold; margin-bottom:4px;">'
            f'⚡ 當沖摘要</div>'
            f'<div style="font-size:12px; color:#ddd; line-height:1.9;">{"".join(_rows)}</div></div>')


def sync_broker_flows_batch(symbols_to_fetch, sb_conn, max_symbols=None, consecutive_fail_limit=8, progress_cb=None):
    """
    【R95續11新增】網頁版直接連HiStock、批次補跑全市場券商分點——這是
    「用網頁版的IP去抓，而不是靠GitHub Actions」這條路的核心邏輯，跟排程版
    stage_broker_flows用同一支fetch_histock_branch_data、同一套連續失敗
    斷路器設計（見system_scheduler.py的說明），差別只在於執行的地方換成
    網頁版（已證實這個IP目前連得到HiStock，GitHub Actions這組IP目前連不到）。

    max_symbols：這次最多抓幾檔就停（不是「一定要抓完全部」，讓使用者能
    自己決定要跑多久——網頁版分頁一旦關掉就會中斷，抓太多不划算；跑幾批、
    每批抓多少，交給總指揮官自己控制，比我們幫你決定要好）。

    連續失敗達consecutive_fail_limit時提早中止，理由跟排程版斷路器一致：
    如果連這個平常暢通的路徑這次也開始連續失敗，代表HiStock這次可能真的
    是全站有問題，不是特定一個IP的事，硬撐著抓完只是浪費時間。

    【R98續110修改，拆檔用】原本直接讀全域SUPABASE_CONN——這個函式本身
    不碰UI/session_state，但SUPABASE_CONN是@st.cache_resource包起來的
    Streamlit資源快取物件，跟純函式的定義精神不同，改成明確傳參數，
    呼叫端傳SUPABASE_CONN進來，函式本體維持完全不變的邏輯。

    回傳 dict：{ok_count, fail_count, tested_count, aborted_early, done_now}
    done_now是這次真的成功寫入的代號清單，供呼叫端顯示。
    """
    ok_count, fail_count, consecutive_fail = 0, 0, 0
    aborted_early = False
    done_now = []
    today = datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d')
    targets = symbols_to_fetch[:max_symbols] if max_symbols else symbols_to_fetch
    total = len(targets)

    for i, code in enumerate(targets):
        if progress_cb:
            try:
                progress_cb(i, total, code)
            except Exception:
                pass
        df = fetch_branch_data_with_fallback(code, today)
        if df is None or df.empty:
            fail_count += 1
            consecutive_fail += 1
            if consecutive_fail >= consecutive_fail_limit:
                aborted_early = True
                break
            continue
        consecutive_fail = 0
        try:
            rows = [{
                'symbol': code, 'log_date': today,
                'broker_name': str(r['broker_name']),
                'buy_shares': int(r['buy_shares']), 'sell_shares': int(r['sell_shares']),
                'net_shares': int(r['net_shares']),
            } for _, r in df.iterrows()]
            sb_conn.table("broker_flows").upsert(
                rows, on_conflict="symbol,log_date,broker_name").execute()
            ok_count += 1
            done_now.append(code)
        except Exception:
            fail_count += 1
        # 【R95續12/續20】網頁版抓HiStock固定間隔改小範圍隨機，且加大到
        # 2~4秒——實測發現連續抓45檔後34檔開始失敗，像是短時間請求量
        # 累積觸發限制，加大間隔用時間換穩定性（全市場拉長到40-70分鐘）。
        time.sleep(random.uniform(2.0, 4.0))

    if progress_cb:
        try:
            progress_cb(ok_count + fail_count, total, "完成")
        except Exception:
            pass
    return {
        'ok_count': ok_count, 'fail_count': fail_count,
        'tested_count': ok_count + fail_count, 'aborted_early': aborted_early,
        'done_now': done_now,
    }


def analyze_broker_csv(df, sb_conn, vol_today_shares=None):
    """
    【V160 新增：單檔分點CSV拖曳區「隔日沖照妖鏡」】把解析出來的分點明細，
    彙總成「隔日沖照妖鏡」需要的統計數字。

    vol_today_shares：當日總成交股數。優先用呼叫端傳入的真實成交量；沒傳的話
    退回「用這份CSV自己買進股數加總」估算（買賣日報表理論上買=賣，用買方
    加總當作總量的估計值，跟真正的成交量會有微小落差但同一個量級，抓不到
    真正成交量時的合理備援，不是憑空編造）。

    【R98續110修改，拆檔用】原本直接讀全域SUPABASE_CONN，改成明確傳參數
    （理由同sync_broker_flows_batch：SUPABASE_CONN是Streamlit資源快取
    物件，不是單純常數）。

    回傳 dict：總成交量、前五大買超彙總、隔日沖分點買超彙總與佔比、週轉率
    （需另外傳入發行股數才會算，見呼叫端）。
    """
    if df is None or df.empty:
        return None
    g = df.groupby('券商').agg(買進=('買進股數', 'sum'), 賣進=('賣出股數', 'sum'))
    g = g.rename(columns={'賣進': '賣出'})
    g['買超股數'] = g['買進'] - g['賣出']
    g = g.sort_values('買超股數', ascending=False)

    total_shares = vol_today_shares if vol_today_shares else int(df['買進股數'].sum())

    top5 = g.head(5)
    top5_buy_shares = int(top5['買超股數'].clip(lower=0).sum())
    concentration_pct = round(top5_buy_shares / total_shares * 100, 2) if total_shares > 0 else None

    # 隔日沖警示：買超為正的分點裡，命中已知名單(靜態+動態)的加總買超 ÷ 當日總量
    _dyn_brokers2 = get_dynamic_day_trader_brokers(sb_conn) if sb_conn else {}
    day_trader_buy_shares = int(sum(
        row['買超股數'] for broker, row in g.iterrows()
        if row['買超股數'] > 0 and check_day_trader_alert(broker, _dyn_brokers2)
    ))
    day_trader_pct = round(day_trader_buy_shares / total_shares * 100, 2) if total_shares > 0 else None

    top5_table = [{'券商': idx, '買超張': round(row['買超股數'] / 1000, 1)}
                  for idx, row in top5.iterrows()]

    return {
        'total_shares': total_shares, 'top5_table': top5_table,
        'concentration_pct': concentration_pct,
        'day_trader_buy_shares': day_trader_buy_shares, 'day_trader_pct': day_trader_pct,
    }


@st.cache_data(ttl=86400, show_spinner=False)
def fetch_trading_calendar():
    """
    【R67新增】台股官方交易日曆——解除「只處理週末、國定假日仍可能落空」
    這個已知限制。

    FinMind的TaiwanStockTradingDate是免費方案可用的資料集（已查證官方文件），
    列出所有實際有開盤的日期，直接涵蓋農曆年、颱風假、補班日這些用「週幾」
    永遠算不出來的情況。快取24小時——交易日曆一天查一次綽綽有餘。

    回傳日期字串的set；抓不到回傳None，呼叫端會退回原本的週末判斷邏輯
    （degrade成舊行為，不會整個壞掉）。
    """
    try:
        _start = (datetime.now(TAIPEI_TZ) - timedelta(days=400)).strftime('%Y-%m-%d')
        payload = _finmind_get('https://api.finmindtrade.com/api/v4/data',
                               {'dataset': 'TaiwanStockTradingDate', 'start_date': _start},
                               max_retries=2, timeout=15)
        rows = payload.get('data', [])
        if not rows:
            return None
        _dates = {str(r.get('date', ''))[:10] for r in rows if r.get('date')}
        return _dates or None
    except Exception as e:
        print(f"[fetch_trading_calendar-診斷] 抓交易日曆失敗：{type(e).__name__}: {e}")
        return None


@st.cache_resource
# 【V160 Round39】get_safe_session/_SESSION已搬進warroom_core.py共用。
#
# 【V160新增，Round34起未使用】執行緒層級逾時包裝在@st.cache_data環境下
# 會卡住共用_SESSION連線，已改回原生timeout參數，這裡保留定義供參考，
# 不要再拿它包用到_SESSION的呼叫。
def _call_with_hard_timeout(fn, timeout_sec=5):
    """在獨立執行緒跑 fn()，超過 timeout_sec 秒就丟 TimeoutError，
    不管 fn 本身有沒有提供 timeout 參數都能強制擋住。

    【重要，自己測試時抓到的坑】原本用 ThreadPoolExecutor 實作，結果實測
    發現：ThreadPoolExecutor 產生的執行緒預設不是 daemon，Python直譯器
    結束時有一個全域的 atexit 機制會等「所有 ThreadPoolExecutor 建立過的
    執行緒」真正跑完才讓程式退出——就算對這個executor呼叫shutdown(wait=False)
    也豁免不了這個全域行為。實測時我自己的測試腳本因此直接卡死超時，
    完全重現了fast_info沒設逾時導致整個Streamlit程式卡住的那個bug，只是
    這次是我自己的timeout-wrapper又踩了一次同一種坑。
    改用 threading.Thread(daemon=True)：daemon執行緒不會被那個全域atexit
    等待，就算底層呼叫真的永遠不回應，這條執行緒會被丟著（不會真的被殺掉，
    但也不會回頭卡住呼叫端或拖累程式退出），呼叫端會準時在 timeout_sec 秒後
    拿到 TimeoutError 繼續往下走備援邏輯。
    """
    result_q = queue.Queue(maxsize=1)

    def _worker():
        try:
            result_q.put(('ok', fn()))
        except Exception as e:
            result_q.put(('error', e))

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    try:
        status, payload = result_q.get(timeout=timeout_sec)
    except queue.Empty:
        raise TimeoutError(f"呼叫超過 {timeout_sec} 秒未回應")
    if status == 'error':
        raise payload
    return payload


def get_latest_big_holder(code):
    with DB_LOCK:
        try:
            cursor = SQLITE_CONN.cursor()
            cursor.execute(
                "SELECT date, percent FROM big_holder_history WHERE code = ? AND percent > 0 ORDER BY date DESC LIMIT 1",
                (code,))
            row = cursor.fetchone()
            if row:
                return {'date': row[0], 'percent': row[1]}
            return None
        except Exception:
            return None


def get_big_holder_batch(codes):
    """
    【R98續117新增，總指揮官反映戰情速覽/持倉速覽登入耗時大增，查證後
    發現的根因之一】get_latest_big_holder()跟get_inst_data_from_db()都用
    `with DB_LOCK:`保護——這是必要的，因為SQLITE_CONN是全部thread共用的
    「同一個」sqlite3.Connection物件(不是每個thread各自開一條)，即使開了
    WAL模式，共用同一個connection物件本身在多執行緒下還是不安全，鎖是
    對的、不能拿掉。但這代表：ThreadPoolExecutor(max_workers=8)看起來是
    8檔平行算，一旦算到這兩個DB呼叫，會完全序列化——8個worker排隊等
    同一把鎖，21檔股票 × 2次DB呼叫(各約0.1~0.2秒)輪流排隊，實測加總下來
    是好幾秒，「平行運算」在這一小段完全沒發生效果。

    修法：批次查詢版本——一次SQL查完這一批全部代號的大戶持股，只拿一次
    鎖、只等一次(不是N次)，回傳{code: {'date':..., 'percent':...}}字典，
    呼叫端(戰情速覽等ThreadPoolExecutor迴圈)在送進executor「之前」先呼叫
    這個函式一次，每個worker再從這份already算好的字典裡直接查表，不用
    各自再去搶DB_LOCK。

    單檔calculate_signals_worker()本身的DB_LOCK呼叫完全沒有拿掉、也沒有
    改——這個批次版本只是「多一種可選的更快路徑」，config裡沒有帶批次
    資料的呼叫端(單檔查看完整戰卡等)行為完全不受影響。
    """
    if not codes:
        return {}
    with DB_LOCK:
        try:
            cursor = SQLITE_CONN.cursor()
            _placeholders = ",".join("?" * len(codes))
            cursor.execute(
                f"SELECT code, date, percent FROM big_holder_history "
                f"WHERE code IN ({_placeholders}) AND percent > 0 "
                f"ORDER BY code, date DESC", list(codes))
            rows = cursor.fetchall()
        except Exception as e:
            print(f"[大戶DB批次查詢] 失敗（退回逐檔查詢）：{type(e).__name__}: {e}")
            return {}
    result = {}
    for code, date_str, percent in rows:
        # 每個code只留第一筆(SQL已經ORDER BY code, date DESC，第一筆就是最新)
        if code not in result:
            result[code] = {'date': date_str, 'percent': percent}
    return result


def get_db_stats():
    with DB_LOCK:
        try:
            cursor = SQLITE_CONN.cursor()
            cursor.execute("SELECT COUNT(DISTINCT date) FROM inst_holding")
            days = cursor.fetchone()[0]
            cursor.execute("SELECT date, COUNT(symbol) FROM inst_holding GROUP BY date ORDER BY date DESC LIMIT 5")
            details = cursor.fetchall()
            return days, details
        except Exception:
            return 0, []


def get_inst_data_from_db(symbol, limit=30):
    """【擴充】預設抓 30 日，供連續買賣超 VWAP 回推使用。"""
    with DB_LOCK:
        try:
            df = pd.read_sql(
                'SELECT * FROM inst_holding WHERE symbol=? ORDER BY date DESC LIMIT ?',
                SQLITE_CONN, params=(symbol, limit))
            return df
        except Exception:
            return pd.DataFrame()


def get_inst_data_batch(symbols, limit=30):
    """
    【R98續117新增】跟get_big_holder_batch()同一組修復，同樣道理——見
    那個函式的docstring說明DB_LOCK序列化的問題。這裡一次查完整批代號的
    籌碼資料，只搶一次鎖，回傳{symbol: DataFrame}，每個DataFrame維持跟
    get_inst_data_from_db()一樣「該代號最近limit筆、日期新到舊排序」的
    格式，呼叫端(calculate_signals_worker)拿到後的後續運算完全不用改。
    """
    if not symbols:
        return {}
    with DB_LOCK:
        try:
            _placeholders = ",".join("?" * len(symbols))
            # 【正確性設計】故意不在SQL裡加LIMIT——如果直接對整批IN查詢的
            # 結果做全域LIMIT，會變成「不分symbol、只留全部結果裡日期最新
            # 的N筆」，資料量不均時會讓某些symbol的資料被排擠掉。這裡撈出
            # 這批symbol的全部歷史列(inst_holding單一symbol的歷史列數本來
            # 就有限，SQLite本機查詢，即使多抓也很快)，靠下面pandas依
            # symbol分組後再各自取前limit筆，正確性等同對每個symbol各自
            # 下一次「WHERE symbol=? LIMIT ?」查詢，只是省掉N次搶鎖等待。
            df_all = pd.read_sql(
                f'SELECT * FROM inst_holding WHERE symbol IN ({_placeholders}) '
                f'ORDER BY symbol, date DESC', SQLITE_CONN, params=list(symbols))
        except Exception as e:
            print(f"[籌碼DB批次查詢] 失敗（退回逐檔查詢）：{type(e).__name__}: {e}")
            return {}
    if df_all.empty:
        return {}
    result = {}
    for sym, group in df_all.groupby('symbol'):
        result[sym] = group.head(limit).reset_index(drop=True)
    return result


def _get_sb_call_executor():
    """
    【R95續7新增】_sb_safe共用的小型執行緒池，只負責幫Supabase呼叫加逾時
    防護，不是給一般平行運算用。獨立一個小池子，跟頁面裡其他地方
    (掃描/回測)自己開的ThreadPoolExecutor完全不共用，避免互相搶執行緒
    額度、也避免每次呼叫都重新建立執行緒池的開銷。

    【R95續19修復——真正的登入後戰情速覽卡住根因】原本這裡只給4條執行緒，
    當初(續7)設計時只是為了保護登入路徑那種零星、低頻的Supabase呼叫。
    但續15把_smart_cached_call接上Supabase共享快取後，戰情速覽這種
    「8檔股票平行算」的場景，變成8個worker各自要幫營收/股利各打一次
    Supabase查詢（還沒算寫入），全部擠著搶同一個只有4條執行緒的池子——
    等於把原本8路平行的效果，在Supabase這一段打回接近4路甚至更少，
    total等待時間疊加起來，這正是總指揮官反映「戰情速覽10檔要等超過
    2分鐘、連第一列都畫不出來」的真正根因，比純粹「FinMind本身慢」更
    直接：不是外部API慢，是我們自己家裡的執行緒池不夠用、大家在排隊。
    改成16條，15秒的逾時防護完全不變，只是讓更多呼叫能同時進行、減少
    排隊等待。
    """
    global _SB_CALL_EXECUTOR
    if _SB_CALL_EXECUTOR is None:
        _SB_CALL_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=16, thread_name_prefix="sb_safe")
    return _SB_CALL_EXECUTOR


def _get_smart_cache_store():
    """
    process-wide 持久字典，跨頁面重整/跨使用者session都共用同一份（不像
    session_state 每次重新整理就重置）。用來實作「已知的成功值固定保留，只有真的
    抓到新資料才覆蓋」的快取邏輯。

    【R95續15重大修復】這個函式原本寫成「return {}」——每次呼叫都建立一個全新的
    空字典就直接回傳，等於從來沒有真正保存過任何東西！上面那段docstring講的
    「process-wide持久」根本沒有實現，`_smart_cached_call`每次都拿到空字典、
    entry永遠是None、永遠判定成「快取沒命中」，直接穿透去打FinMind——這個
    「智慧快取」機制從被寫出來的那天起就從未真正快取過一筆資料，這輪追查
    「戰情速覽10檔要4-5分鐘」才把這個地基問題挖出來，影響的不只是戰情速覽，
    是所有呼叫fetch_finmind_revenue/fetch_finmind_dividend_fallback等函式的
    地方，全部都在承受這個bug。
    改成真的回傳同一個模組層級全域字典，才會有實際的持久效果。
    """
    return _SMART_CACHE_STORE


def _is_ok_value(v):
    """判斷一筆結果是不是成功：優先看'ok'欄位，沒有的話看'error'欄位，都沒有就當成功。"""
    if isinstance(v, dict):
        if 'ok' in v:
            return bool(v.get('ok'))
        if 'error' in v:
            return v.get('error') is None
    # 【R95續21】DataFrame真假值是ambiguous的，bool(v)會直接拋ValueError。
    # DataFrame/Series改用「非None且非空」判斷，其餘型別維持bool(v)。
    if isinstance(v, (pd.DataFrame, pd.Series)):
        return v is not None and not v.empty
    # 【R95續24】(hist, info)二元組回傳值接上快取時，bool(v)只看元組
    # 有沒有元素、跟內容無關，會讓失敗結果被誤判成功。改成看第一個
    # 元素(慣例是主要資料)是不是有效。
    if isinstance(v, tuple) and len(v) >= 1:
        first = v[0]
        if isinstance(first, (pd.DataFrame, pd.Series)):
            return first is not None and not first.empty
        return first is not None
    return bool(v)


def _reason_to_label(reason):
    if reason == 'rate_limited':
        return ERR_RATE_LIMIT
    if reason == 'permission_denied':
        return ERR_PERMISSION
    if reason in ('timeout', 'connection_error', 'http_error'):
        return ERR_CONN
    return ERR_NO_DATA


@st.cache_data(ttl=86400, show_spinner=False)
def fetch_stock_names():
    """
    【V160 修復】名稱對照表改以 FinMind TaiwanStockInfo 為主源。

    先前只用 TWSE BWIBBU_ALL（本益比/殖利率/淨值比）＋ TPEx 本益比分析當來源，
    但那兩個端點只涵蓋「有本益比資料」的個股 —— 虧損股、無配息股會被排除。
    這造成兩個問題：
      (1) 名稱查不到就退回顯示代號（總指揮官看到 2409 名稱欄顯示 2409）
      (2) 更嚴重：GLOBAL_MARKET_CODES 是直接取這份表的 keys，
          等於「全市場掃描池」從一開始就漏掉這些個股，根本掃不到。
    改用 TaiwanStockInfo（涵蓋上市/上櫃/興櫃全市場）當主源，
    原本兩個端點降為補充，抓不到名稱時仍退回顯示代號，不編造。
    """
    names = {}
    # 主源：FinMind TaiwanStockInfo（全市場）
    try:
        payload = _finmind_get('https://api.finmindtrade.com/api/v4/data',
                               {'dataset': 'TaiwanStockInfo'}, max_retries=2, timeout=15)
        for item in payload.get('data', []) or []:
            c = str(item.get('stock_id', '')).strip()
            n = str(item.get('stock_name', '')).strip()
            if len(c) == 4 and c.isdigit() and n:
                names[c] = n
    except Exception as e:
        print(f"[fetch_stock_names-診斷] 主源(FinMind TaiwanStockInfo)失敗，"
              f"退回TWSE/TPEx備援：{type(e).__name__}: {e}")

    # 備援：TWSE / TPEx 公開端點
    for url in ["https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL",
                "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis"]:
        try:
            res = _SESSION.get(url, timeout=5)
            if res.status_code == 200:
                for item in res.json():
                    c = str(item.get('Code', item.get('SecuritiesCompanyCode', ''))).strip()
                    n = str(item.get('Name', item.get('CompanyName', ''))).strip()
                    if len(c) == 4 and c.isdigit() and n:
                        names.setdefault(c, n)
        except Exception as e:
            print(f"[fetch_stock_names-診斷] 備援端點{url}失敗：{type(e).__name__}: {e}")
    for k, v in {"2330": "台積電", "2303": "聯電", "2317": "鴻海", "2308": "台達電",
                 "5871": "中租-KY", "3481": "群創", "2454": "聯發科",
                 "2409": "友達"}.items():
        names.setdefault(k, v)
    if len(names) < 100:
        # 【R96新增，診斷用】全市場正常應該有數千檔，如果最後總數異常少，
        # 代表三層來源可能全部大幅失敗，只剩硬寫的8檔在撐——這種情況
        # 光看單一層的log可能會漏看，這裡加一個總結性的警示。
        print(f"[fetch_stock_names-診斷] ⚠️ 最終只收集到{len(names)}檔名稱"
              f"（正常應有數千檔），三層來源可能都出了問題，請檢查上面各層的診斷log。")
    return names


def fetch_broker_avg_price(symbol, limit=5):
    """
    【R98續102新增，R98續103重構為通用函式支援「查看完整清單」功能】
    主力成本校正輸入介面(手動填券商買均價，跟系統估計互相比對)原本
    完全從零手動輸入——R98續50抓的HiStock均價資料(broker_flows.avg_
    price)其實已經有現成參考值，卻沒有拿來預先帶入這個UI，讓總指揮官
    每次都要重打一次已經有的資料。

    查最新一天這檔股票買超前N大的券商名稱+均價，供UI組裝時當預設值
    帶入——總指揮官依然可以直接修改/覆蓋，不是強制鎖定，純粹省去
    「已經有系統知道的資料還要重打一次」這個負擔。

    【R98續103新增背景】總指揮官問「極致能到多少」，查證發現排程端
    抓HiStock時沒有硬性上限(頁面呈現多少存多少)，實測最多見過28家
    ——UI的5家上限純粹是版面設計選擇(5個並排欄位)，不是資料不夠。
    這裡改成通用函式，5家快速輸入用limit=5，「查看完整清單」用更大
    的limit(例如30，涵蓋實測過的最大值再留餘裕)。

    查無資料(這檔還沒有分點歷史、或HiStock均價還沒抓到)回傳空list，
    UI端會優雅退回原本「完全空白手動輸入」的行為，不影響既有功能。
    """
    if not SUPABASE_ENABLED or SUPABASE_CONN is None:
        return []
    try:
        _latest = (SUPABASE_CONN.table("broker_flows").select("log_date")
                  .eq("symbol", str(symbol)).order("log_date", desc=True)
                  .limit(1).execute())
        if not _latest.data:
            return []
        _latest_date = _latest.data[0]["log_date"]
        _res = (SUPABASE_CONN.table("broker_flows").select("broker_name,avg_price,net_shares")
               .eq("symbol", str(symbol)).eq("log_date", _latest_date)
               .gt("net_shares", 0).order("net_shares", desc=True)
               .limit(limit).execute())
        return [r for r in (_res.data or []) if r.get("avg_price") is not None]
    except Exception as e:
        print(f"[主力成本校正-自動帶入] {symbol} 查詢HiStock均價失敗(優雅退回手動輸入)："
              f"{type(e).__name__}: {e}")
        return []


@st.cache_data(ttl=1800, show_spinner=False)
def fetch_market_gainers_with_industry():
    """
    【R96新增，累積清單第4項】抓全市場漲跌幅排行 + 對照產業分類，供
    evaluate_market_gainer_concentration()判斷「今天漲幅榜是不是集中在
    同一個族群」使用。複用fetch_market_turnover_ranking()同樣的兩個免費
    端點（TWSE STOCK_DAY_ALL + TPEx daily quotes），這兩個端點本身就有
    Change(漲跌價差)欄位可以算漲跌幅，不新增任何資料源依賴。

    【誠實的技術限制，總指揮官部署後請留意】TWSE OpenAPI的Change欄位
    格式沒有查到權威文件明確保證絕對乾淨（例如平盤日是否會用特殊字元
    表示），這裡用正規表示式只抓「數字+正負號+小數點」部分，解析失敗
    的那一檔直接跳過、不強行湊一個可能錯誤的漲跌幅——這代表如果這個
    欄位真的有意料外的格式，最壞情況是「漏掉幾檔」，不會是「算出錯誤
    的漲跌幅」。這個函式部署後建議實際跑一次，確認抓到的漲跌幅數字跟
    真實市場對得上，這是我這邊沒有網路連線能力驗證的部分。

    掛@st.cache_data(ttl=1800)——漲跌幅排行30分鐘內不用重複抓，跟其他
    「全市場一次性」端點的快取邏輯一致。

    回傳 list of (code, gain_pct, industry)，資料抓取失敗時回傳空list
    （呼叫端會自然得到evaluate_market_gainer_concentration的'unknown'
    判斷，不會整個壞掉）。
    """
    import re
    gainers = []

    def _parse_change_pct(change_raw, close):
        if close is None or close <= 0:
            return None
        m = re.search(r'[-+]?\d+\.?\d*', str(change_raw))
        if not m:
            return None
        try:
            change = float(m.group())
        except ValueError:
            return None
        prev_close = close - change
        if prev_close <= 0:
            return None
        return change / prev_close * 100

    try:
        res = _SESSION.get("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", timeout=8)
        if res.status_code == 200:
            for item in res.json():
                code = str(item.get('Code', '')).strip()
                if len(code) != 4 or not code.isdigit():
                    continue
                close = safe_float(item.get('ClosingPrice', 0))
                gain_pct = _parse_change_pct(item.get('Change', ''), close)
                if gain_pct is not None:
                    gainers.append((code, gain_pct))
    except Exception as e:
        print(f"[漲幅榜族群性] 上市端點失敗：{e}")

    try:
        res = _SESSION.get("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
                           timeout=8)
        if res.status_code == 200:
            for item in res.json():
                code = str(item.get('SecuritiesCompanyCode', item.get('Code', ''))).strip()
                if len(code) != 4 or not code.isdigit():
                    continue
                close = safe_float(str(item.get('Close', item.get('ClosingPrice', 0))).replace(',', ''))
                gain_pct = _parse_change_pct(item.get('Change', item.get('DiffPrice', '')), close)
                if gain_pct is not None:
                    gainers.append((code, gain_pct))
    except Exception as e:
        print(f"[漲幅榜族群性] 上櫃端點失敗：{e}")

    if not gainers:
        return []

    stock_to_ind, _ = fetch_industry_map_raw()
    return [(code, gain, stock_to_ind.get(code)) for code, gain in gainers]


@st.cache_data(ttl=86400, show_spinner=False)
def fetch_industry_map():
    """
    【V160 R47 修復】這個函式本來就該有 @st.cache_data(ttl=86400)——程式裡至少
    5處呼叫端的註解都寫著「這個函式本身有24小時快取，呼叫幾乎零成本」
    （render_stock_card_ui 每張戰卡都呼叫一次），但裝飾器本身在某次改動中遺失，
    註解沒有跟著移除，變成一個「大家都以為有快取、實際上沒有」的陷阱。
    後果：render_stock_card_ui 每渲染一張卡片就真的打一次 FinMind TaiwanStockInfo
    （全市場批次端點），全市場掃描結果一次渲染幾十~幾百張卡片=幾十~幾百次
    不必要的重複API呼叫，短時間內燒光真實token額度，落到訪客300/hr也很快
    跟著用盡——這才是R46修好token分類後，「產業分類資料抓取失敗」「PE同業/
    營收同業空白」「掃描到一半沒跑完」這幾個症狀還繼續出現的真正原因：
    R46修的是「壞token時要不要換下一組」，這裡的問題是「根本不該一直打同一
    個請求」，兩個是不同層次的bug，R46沒有、也不可能覆蓋到這個。
    加回裝飾器後，這份全市場代碼→產業對照表一天只會真的向FinMind要一次，
    同一個session/24小時內其餘呼叫全部吃快取，API用量從「每卡一次」變回
    「每天一次」。

    【V159 新增，簡化版產業鏈】用 FinMind TaiwanStockInfo 一次性批次拉取產業分類，
    取代真正的供應鏈上下游圖譜（那個要維護一份供應鏈關聯資料庫，工程量太大）。
    這裡只做「同產業分類」，用來快速看同族群個股今日強弱，滿足「找同族群輪動股」
    這個實際需求的大部分場景，但不是真正的上下游供應鏈關聯。
    回傳 (stock_to_industry, industry_to_stocks) 兩個字典。
    """
    return fetch_industry_map_raw()


@st.cache_data(ttl=300, show_spinner=False)
def get_market_regime():
    """【任務二】大盤位階風控濾網：TWII 收盤 vs 20MA。"""
    try:
        tk = _yf_ticker("^TWII")
        # 【V160修復】原本這個函式沒設timeout，網路壅塞時會無上限卡住
        # 拖累整個開機流程。加上6秒逾時，抓不到就走except分支。
        hist = tk.history(period="3mo", timeout=6, auto_adjust=True)  # 技術：20MA 大盤濾網用還原價
        hist = hist.dropna(subset=['Close'])
        if len(hist) >= 20:
            # 【V160 Round34修復】跟大盤氣象同一個根因，移除fast_info改回單純用
            # 日K最後一筆收盤——這裡的取捨跟大盤氣象不同：位階濾網是拿收盤價跟
            # 20MA比，就算延遲一天影響有限，穩定性優先於即時性。
            _closes = [float(x) for x in hist['Close'].tolist()]
            # 【2026-10-20 老闆：左側面板大盤數字還是舊的】yfinance 的 ^TWII 常慢一天。排程 taiex_close_sync 存的
            # 已驗證收盤值（永豐金，system_config.taiex_last）若日期比 yfinance 最後一根新，就補成最新一根再算 20MA。
            try:
                if SUPABASE_CONN is not None:
                    import json as _json
                    _r = (SUPABASE_CONN.table("system_config").select("config_value")
                          .eq("config_key", "taiex_last").limit(1).execute().data) or []
                    _tl = _json.loads(_r[0]["config_value"]) if _r else None
                    _last_d = hist.index[-1].strftime('%Y-%m-%d')
                    _cl = float(_tl["close"]) if _tl else 0.0
                    # 驗證：已定版、日期較新、數值合理（與 yfinance 最後收盤差 ≤12%）
                    if (_tl and _tl.get("final") and str(_tl.get("date", "")) > _last_d and _cl > 0
                            and abs(_cl / _closes[-1] - 1) <= 0.12):
                        _closes.append(_cl)
            except Exception:
                pass
            ma20 = sum(_closes[-20:]) / 20
            close = _closes[-1]
            dev = (close - ma20) / ma20 * 100 if ma20 else 0.0
            return {'close': close, 'ma20': ma20, 'bull': close >= ma20,
                    'dev': dev, 'known': True}
    except Exception:
        pass
    # 抓不到大盤時「不降級」，避免誤殺；但明確標示未知
    return {'close': 0.0, 'ma20': 0.0, 'bull': True, 'dev': 0.0, 'known': False}


@st.cache_data(ttl=120, show_spinner=False)
def calc_weekly_resonance(hist):
    """
    【V160 延伸3】多時間框架共振：把日線資料重新取樣成週線，判斷週線趨勢方向。

    為什麼要這個：目前所有訊號都基於日線。日線雜訊大，常出現「日線轉強但其實
    只是下降趨勢裡的反彈」。加上週線確認，能過濾掉相當比例的假突破——這是最
    經典的假訊號過濾器，也是「買在反彈」與「買在反轉」的分水嶺。

    成本考量：刻意用既有的日線資料 resample，不另外呼叫 yfinance 抓週線，
    所以這個功能完全不增加 API 負擔與載入時間。

    回傳 dict：
      trend: 'bull'／'bear'／'neutral'／'unknown'（資料不足時誠實回 unknown，不猜）
      close/ma5/ma10: 週線數值
      bars: 實際可用的週線根數（讓呼叫端知道樣本夠不夠）
    """
    unknown = {'trend': 'unknown', 'close': 0.0, 'ma5': 0.0, 'ma10': 0.0, 'bars': 0}
    if hist is None or len(hist) < 50:
        # 週線MA10需要10根週線＝約50個交易日，不足就誠實說不知道
        return unknown
    try:
        wk = hist.resample('W').agg({
            'Open': 'first', 'High': 'max', 'Low': 'min',
            'Close': 'last', 'Volume': 'sum'}).dropna(subset=['Close'])
        if len(wk) < 10:
            return unknown
        wk_ma5 = wk['Close'].rolling(5).mean()
        wk_ma10 = wk['Close'].rolling(10).mean()
        close = float(wk['Close'].iloc[-1])
        ma5 = float(wk_ma5.iloc[-1]) if pd.notna(wk_ma5.iloc[-1]) else 0.0
        ma10 = float(wk_ma10.iloc[-1]) if pd.notna(wk_ma10.iloc[-1]) else 0.0
        if ma5 <= 0 or ma10 <= 0:
            return unknown
        # MA5 斜率：跟上一根比，判斷週線動能方向
        prev_ma5 = float(wk_ma5.iloc[-2]) if pd.notna(wk_ma5.iloc[-2]) else ma5
        rising = ma5 > prev_ma5

        if close > ma5 and ma5 > ma10 and rising:
            trend = 'bull'
        elif close < ma5 and ma5 < ma10 and not rising:
            trend = 'bear'
        else:
            trend = 'neutral'
        return {'trend': trend, 'close': round(close, 2), 'ma5': round(ma5, 2),
                'ma10': round(ma10, 2), 'bars': len(wk)}
    except Exception:
        return unknown


def estimate_main_force_cost(hist, inst_df=None, big_holder_pct=None):
    """
    【V160 延伸2】主力成本的「免費替代估計」。

    背景：真正的主力成本要靠券商分點資料（籌碼K線的招牌功能），但 FinMind 的
    分點資料集限 sponsor 付費方案。這裡用免費資料做合理近似。

    三個估計來源（各有不同的成本語意，刻意分開列出而不是混成一個數字，
    因為它們代表不同的東西，混在一起會失去可解讀性）：
      1. VWAP20／VWAP60：成交量加權平均價 = 「整體市場的平均成本」。
         這是最穩健的代理，因為大資金的成交必然反映在成交量權重上。
      2. 近期爆量日均價：只取成交量前25%的交易日算加權均價。
         大單進場通常伴隨爆量，所以這個數字更偏向「大戶的成本」而非散戶。
      3. 籌碼集中度變化：大戶持股比例的變化方向（需要有大戶資料才算得出來）。

    ⚠️ 這是「估計」不是「實際分點成本」，準確度需要靠校正機制驗證
    （見 sb_log_cost_calibration）。抓不到就回 None，不編造數字。

    回傳 dict 或 None。
    """
    if hist is None or len(hist) < 20:
        return None
    try:
        df = hist.copy()
        # 典型價（TP）比單純用收盤更接近真實成交分布
        tp = (df['High'] + df['Low'] + df['Close']) / 3.0
        vol = df['Volume']

        def _vwap(n):
            t, v = tp.tail(n), vol.tail(n)
            tot = float(v.sum())
            return round(float((t * v).sum() / tot), 2) if tot > 0 else None

        vwap20, vwap60 = _vwap(20), _vwap(min(60, len(df)))

        # 【注意】原本用r_vol>=quantile(0.75)，成交量分布偏斜時會失真
        # (例如83%的值都相同，quantile會落在該值，>=把全部都選進來)。
        # 改用nlargest直接取前N大，不受分布形狀影響。
        recent = df.tail(min(60, len(df)))
        r_tp = (recent['High'] + recent['Low'] + recent['Close']) / 3.0
        r_vol = recent['Volume']
        _n_heavy = max(3, int(len(r_vol) * 0.25))
        if len(r_vol) >= 8 and float(r_vol.sum()) > 0:
            heavy_idx = r_vol.nlargest(_n_heavy).index
            hv_tot = float(r_vol.loc[heavy_idx].sum())
            heavy_vwap = (round(float((r_tp.loc[heavy_idx] * r_vol.loc[heavy_idx]).sum() / hv_tot), 2)
                          if hv_tot > 0 else None)
            heavy_days = len(heavy_idx)
        else:
            heavy_vwap, heavy_days = None, 0

        cur = float(df['Close'].iloc[-1])
        # 現價相對各成本的乖離：正=市場平均在賺，負=市場平均套牢
        def _dev(base):
            return round((cur - base) / base * 100, 2) if base and base > 0 else None

        return {
            'vwap20': vwap20, 'vwap60': vwap60,
            'heavy_vwap': heavy_vwap, 'heavy_days': heavy_days,
            'dev_vwap20': _dev(vwap20), 'dev_vwap60': _dev(vwap60),
            'dev_heavy': _dev(heavy_vwap),
            'big_holder_pct': big_holder_pct,
            'current': round(cur, 2),
        }
    except Exception:
        return None


def calc_inst_streak_vwap(inst_df, hist, col='foreign_buy'):
    """
    從最新一日往回推，找出同方向的「連續買超（或賣超）」區間，
    以該期間每日『典型價 (H+L+C)/3』對法人自身張數加權，算出真實持有成本。
    回傳 None 表示資料不足。
    """
    if inst_df is None or inst_df.empty or hist is None or len(hist) == 0:
        return None

    price_map = {}
    for idx, row in hist.iterrows():
        try:
            d = idx.strftime('%Y-%m-%d')
        except Exception:
            continue
        price_map[d] = (float(row['High']) + float(row['Low']) + float(row['Close'])) / 3.0

    df = inst_df.sort_values('date', ascending=False)
    rows, sign = [], 0
    for _, r in df.iterrows():
        v = safe_float(r.get(col, 0))
        if v == 0:
            break                      # 買賣超為 0 視為斷點
        s = 1 if v > 0 else -1
        if sign == 0:
            sign = s
        elif s != sign:
            break                      # 方向翻轉 → 連續區間結束
        d = str(r['date'])
        p = price_map.get(d)
        if p is None:
            break                      # 找不到對應價格，寧可停止也不亂估
        rows.append((v, p))

    if not rows:
        return None
    total_lots = sum(abs(v) for v, _ in rows)
    if total_lots <= 0:
        return None
    vwap = sum(abs(v) * p for v, p in rows) / total_lots
    net = sum(v for v, _ in rows)
    # 【R76修復】標籤寫「賣超」但數字是正的，兩者矛盾。改成標籤直接讀
    # net自己的正負號，不管迴圈裡的sign變數對不對，畫面上永遠保證一致。
    return {'side': '買超' if net > 0 else '賣超', 'sign': (1 if net > 0 else -1),
            'days': len(rows), 'lots': int(round(net)), 'vwap': round(vwap, 2)}


@st.cache_data(ttl=3600, show_spinner=False)
def _get_cached_disposal_attention_lists():
    """
    【R79新增】真正對照官方公告的處置股/注意股判斷——這是calc_disposal_
    risk_proxy() docstring裡明講「本系統沒有能力也不打算重現完整規則」
    那句話的解方，不是重現規則，是直接查官方公布的名單。

    快取1小時——這三份官方清單一天內變化不大，不用每次渲染卡片都重打
    三次API。回傳(attention_list, disposal_twse_list, disposal_tpex_list)，
    任一份抓不到就是None，呼叫端(check_disposal_attention_status)會正確
    處理成「無法確認」而不是「確認沒有」。
    """
    return (fetch_twse_attention_stocks(), fetch_twse_disposal_stocks(),
            fetch_tpex_disposal_stocks())


def get_time_weighted_vol_ratio(vol_today, vol_5ma):
    _, projected_vol, _ = get_intraday_projection(vol_today)
    return projected_vol / vol_5ma if vol_5ma > 0 else 0.0


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def fetch_day_trading_info_cached(symbol):
    return fetch_day_trading_info(symbol)


def fetch_margin_diff(code, token, target_date):
    """【新增】融資增減（張）。V155 的 margin 永遠是 0，導致查5/查10 永遠掃不到東西。"""
    url = 'https://api.finmindtrade.com/api/v4/data'
    start = (datetime.strptime(target_date, "%Y-%m-%d") - timedelta(days=10)).strftime('%Y-%m-%d')
    params = {'dataset': 'TaiwanStockMarginPurchaseShortSale', 'data_id': code,
              'start_date': start, 'end_date': target_date}
    if token:
        params['token'] = token
    try:
        payload = _finmind_get(url, params)
        df = pd.DataFrame(payload.get('data', [])).sort_values('date')
        if df.empty:
            return None
        last = df.iloc[-1]
        today_bal = safe_float(last.get('MarginPurchaseTodayBalance', 0))
        yest_bal = safe_float(last.get('MarginPurchaseYesterdayBalance', 0))
        return today_bal - yest_bal
    except FinMindAPIError as _e:
        print(f"[fetch_margin_diff-診斷] FinMind抓融資增減失敗：{type(_e).__name__}: {_e}")
        return None


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def fetch_margin_balance_history(code, token, target_date, lookback_days=20):
    """
    【R96新增，累積清單第5項】抓近lookback_days天的融資餘額序列，供
    evaluate_margin_balance_regime()判斷「今天餘額相對近期是高檔還是
    低檔」使用。跟fetch_margin_diff同一個資料集(TaiwanStockMarginPurchase
    ShortSale)，這裡只是多抓一段時間範圍、多取MarginPurchaseTodayBalance
    這個欄位（這個資料集本身就有，只是fetch_margin_diff只算了「今天-昨天」
    的差額，沒有把整段序列傳出去），不新增任何API依賴。

    掛6小時快取——融資餘額一天只公告一次，不用重複抓。

    回傳 (current_balance, balance_history) — current_balance是最新一筆，
    balance_history是「不含最新一筆」的近期序列（給evaluate_margin_
    balance_regime當比較基準用，不能把「今天」也混進「近期」裡比較，
    否則今天跟自己比較沒有意義）。抓不到資料時回傳(None, [])。
    """
    url = 'https://api.finmindtrade.com/api/v4/data'
    start = (datetime.strptime(target_date, "%Y-%m-%d") - timedelta(days=lookback_days + 15)).strftime('%Y-%m-%d')
    params = {'dataset': 'TaiwanStockMarginPurchaseShortSale', 'data_id': code,
              'start_date': start, 'end_date': target_date}
    if token:
        params['token'] = token
    try:
        payload = _finmind_get(url, params)
        df = pd.DataFrame(payload.get('data', [])).sort_values('date')
        if df.empty or 'MarginPurchaseTodayBalance' not in df.columns:
            return None, []
        balances = df['MarginPurchaseTodayBalance'].apply(safe_float).dropna().tolist()
        if not balances:
            return None, []
        current = balances[-1]
        history = balances[-(lookback_days + 1):-1] if len(balances) > 1 else []
        return current, history
    except FinMindAPIError as _e:
        print(f"[fetch_margin_balance_history-診斷] FinMind抓融資餘額歷史失敗：{type(_e).__name__}: {_e}")
        return None, []


def _backtest_one_stock(stock_code, years, atr_multiplier, enable_doomsday, twii_regime, token="",
                         twii_price=None):
    """
    單一股票的訊號回測迴圈，回傳該股所有訊號日的明細 list[dict]。

    【V160 R42 修復】原本這裡完全沒有籌碼/營收資料——foreign_buy寫死0、
    landmine寫死False，代表R41新增的均線糾結+爆量/法人共振/法人持續性/
    營收動能四個因子，在回測時全部因為缺資料而不觸發，回測結果只反映了
    技術面因子。這裡改抓真實歷史籌碼(fetch_institutional_history)+營收
    (fetch_revenue_history_lagged)——這兩個函式是_filter_backtest_one_stock
    (查X條件回測)已經在用、驗證過disclosure-lag正確處理的既有函式，直接
    重用不重新造輪子。這樣R42的回測校準才是真的在測R41的完整評分邏輯，
    不是只測了一部分。

    【R66補上landmine】舊交接文件記錄的剩餘缺口：landmine需要PE百分位歷史，
    現在用fetch_pe_history取得，並在下方迴圈用「只看這個日期之前的PE值」
    算rolling百分位（避免用到未來資料、造成回測膨風的look-ahead bias）。
    樣本不足60筆時percentile維持None，改走下面R68補上的PE>30備援。
    【R68修復】上一輪誤判PE>30備援路徑「需要EPS歷史」，重查後發現判斷錯了：
    TaiwanStockPER資料集直接就有PER數值，pe_hist裡本來就有，不需要另外抓
    EPS反推。現在樣本不足60筆時會直接拿pe_hist當天的PE跟30比，跟即時版
    (calculate_signals_worker的is_expensive)完全對齊，不再有殘餘限制。
    """
    try:
        tk_obj = yf.Ticker(f"{stock_code}.TW", session=_SESSION)
        df = tk_obj.history(period=f"{years}y", auto_adjust=False, timeout=10)
        if df.empty:
            tk_obj = yf.Ticker(f"{stock_code}.TWO", session=_SESSION)
            df = tk_obj.history(period=f"{years}y", auto_adjust=False, timeout=10)
        df = df.dropna(subset=['Close'])
        if df.empty or len(df) < 40:
            return []
    except Exception:
        return []

    df = df.copy()
    df['MA5'] = df['Close'].rolling(5).mean()
    df['MA20'] = df['Close'].rolling(20).mean()
    df['MA60'] = df['Close'].rolling(60).mean()
    df['Vol_5MA'] = df['Volume'].rolling(5).mean()
    df['ATR'] = calculate_atr(df, 14)
    date_strs = df.index.strftime('%Y-%m-%d')

    # 【R42新增】真實歷史籌碼+營收，取代原本寫死的0/False
    inst_hist = fetch_institutional_history(stock_code, years, token)
    rev_hist = fetch_revenue_history_lagged(stock_code, years, token)
    # 【R66新增】重用fetch_pe_history多抓3年當rolling lookback緩衝——
    # 不多抓的話回測區間最前面幾年會因為歷史不足60筆永遠算不出百分位。
    pe_hist = None
    _pe_hist_df = fetch_pe_history(stock_code, token, years=years + 3)
    if _pe_hist_df is not None and not _pe_hist_df.empty and 'PER' in _pe_hist_df.columns:
        _s = _pe_hist_df.dropna(subset=['PER']).set_index('date')['PER']
        _s = _s[_s > 0].sort_index()
        pe_hist = _s if not _s.empty else None

    # 【R98續37新增，總指揮官指示方案B：回測look-ahead bias修復】
    # mops_financial_snapshot現在有完整10季歷史(民國113Q1~115Q2)，終於
    # 能真正解鎖上面financial_risk_score那段註解講的限制——舊的
    # financial_health_snapshot只存「最新一季」沒有歷史時間序列，用
    # 現在的分數判斷過去某一天必定是look-ahead bias，只能誠實傳None。
    # 現在用fetch_mops_history_df()一次撈完整歷史，迴圈裡用
    # _lookup_point_in_time_ttm_eps()查「回測當天當下已公告」的TTM EPS，
    # 這是真正時間點正確的用法，不是走捷徑用現在的數字回填過去。
    mops_hist = fetch_mops_history_df(stock_code, SUPABASE_CONN)

    rows = []
    for i in range(20, len(df) - 10):
        curr_price = float(df['Close'].iloc[i])
        open_price = float(df['Open'].iloc[i])
        prev_price = float(df['Close'].iloc[i - 1])
        ma5 = float(df['MA5'].iloc[i])
        ma20 = float(df['MA20'].iloc[i])
        ma60_v = df['MA60'].iloc[i]
        ma60 = float(ma60_v) if pd.notna(ma60_v) else None
        vol_today = float(df['Volume'].iloc[i])
        vol_5ma = float(df['Vol_5MA'].iloc[i])
        atr = float(df['ATR'].iloc[i]) if pd.notna(df['ATR'].iloc[i]) else 0.0
        if pd.isna(ma5) or pd.isna(ma20) or pd.isna(vol_5ma) or vol_5ma <= 0:
            continue

        vol_ratio = vol_today / vol_5ma
        # 【修復】沿用正式版定義（開盤高於昨收、收盤低於今開），而非「單純收黑K」
        is_open_high_close_low = (open_price > prev_price) and (curr_price < open_price)

        def_line = ma5 - (atr * atr_multiplier)
        buffer_pct = ((curr_price - def_line) / curr_price) * 100 if curr_price > 0 else 0.0
        gain = ((curr_price - prev_price) / prev_price) * 100 if prev_price > 0 else 0.0

        market_bull = True
        if twii_regime is not None:
            d = date_strs[i]
            if d in twii_regime.index:
                market_bull = bool(twii_regime.loc[d])

        # 【R42新增】查當天的真實法人買賣超（單日），以及過去5/10日加總
        foreign_buy, trust_buy, f_5d, f_10d = 0.0, None, None, None
        if inst_hist is not None:
            _d = date_strs[i]
            if _d in inst_hist.index:
                foreign_buy = float(inst_hist.loc[_d].get('f_buy', 0.0) or 0.0)
                trust_buy = float(inst_hist.loc[_d].get('t_buy', 0.0) or 0.0)
            # 過去5/10個交易日的外資買超加總（用位置索引，不是日期索引，
            # 避免非交易日造成的視窗長度誤差）
            _window_dates = date_strs[max(0, i - 9): i + 1]
            _avail = inst_hist.reindex(_window_dates)['f_buy'].fillna(0.0) if not inst_hist.empty else None
            if _avail is not None and len(_avail) > 0:
                f_10d = float(_avail.sum())
                f_5d = float(_avail.tail(5).sum())

        rev_yoy, rev_mom = _lookup_lagged_revenue(rev_hist, df.index[i]) if rev_hist is not None else (None, None)

        # 【R66/R68】歷史PE百分位只用「回測日期之前」的PE值，避免用未來
        # 資訊判斷過去。PE>30備援路徑：TaiwanStockPER本身就給PER數值，
        # 不需要另外抓EPS歷史反推。
        pe_percentile = None
        _pe_raw = None
        if pe_hist is not None:
            _d = date_strs[i]
            if _d in pe_hist.index:
                _cur_pe = pe_hist.loc[_d]
                if isinstance(_cur_pe, pd.Series):  # 同一天理論上不會重複，防呆保留
                    _cur_pe = _cur_pe.iloc[-1]
                _pe_raw = float(_cur_pe)
                _window = pe_hist[pe_hist.index < _d]
                if len(_window) >= 60:
                    pe_percentile = round(float((_window < _pe_raw).mean() * 100), 1)
        is_expensive_hist = ((pe_percentile is not None and pe_percentile >= 80)
                             or (pe_percentile is None and _pe_raw is not None and _pe_raw > PE_LANDMINE))
        landmine_hist = bool(is_expensive_hist and (rev_yoy is not None and rev_yoy < 0)
                             and (f_5d is not None and f_5d < 0))

        signal_text, _, _, _ = determine_signal(
            curr_price, ma5, ma20, foreign_buy=foreign_buy, vol_ratio=vol_ratio,
            is_open_high_close_low=is_open_high_close_low, buffer_pct=buffer_pct,
            gain=gain, enable_doomsday=enable_doomsday, market_bull=market_bull, landmine=landmine_hist,
            ma60=ma60, trust_buy=trust_buy, foreign_buy_5d=f_5d, foreign_buy_10d=f_10d,
            rev_mom=rev_mom, rev_yoy=rev_yoy,
            # 【R98新增】連續遞增突破——無未來函數：只用截至第i天(含)為止
            # 的High/Low切片，不能用df全長，否則會夾帶未來資料造成回測
            # look-ahead bias(跟future_3d_ret那類「量測未來」的用法完全
            # 不同，這裡是「產生訊號」，訊號絕對不能看到未來)。
            higher_high_low_streak=compute_higher_high_low_streak(
                df['High'].iloc[:i + 1], df['Low'].iloc[:i + 1]),
            # 【R98新增】過熱煞車+連續攻擊熄燈反轉——同樣是無未來函數，
            # 用df.iloc[:i+1]切片(只到第i天含)，兩支函式內部用.iloc[-1]/
            # .tail()取「最新一筆」，傳入切片後「最新」自然對應到第i天，
            # 不會夾帶未來資料。
            is_overheated=bool(detect_bollinger_overheat(df.iloc[:i + 1]).get("is_overheated")),
            attack_reversal_triggered=bool(
                detect_attack_streak_reversal(df.iloc[:i + 1]).get("reversal_triggered")),
            # 【R98】買賣家數差代理指標回測端固定傳None——broker_flows只保留
            # 近365天且是「當前」分點快照，無法還原「回測當天第i天」的歷史
            # 分點買賣家數，硬要用當前資料算會造成look-ahead bias(用未來的
            # 籌碼資料判斷過去的訊號)。誠實傳None讓這個因子在回測中不參與，
            # 是正確的做法——回測結果會略保守(少一個加分因子)，但不會失真。
            buyer_seller_diff_proxy=None,
            # 【R98續17新增】financial_risk_score回測端同理固定傳None——
            # financial_health_snapshot用upsert只存「最新一季」的體質分數，
            # 沒有歷史時間序列，無法還原「回測當天第i天」當下的財務體質，
            # 用現在的risk_score去判斷過去某一天的訊號一樣是look-ahead
            # bias。誠實傳None讓financial_risk因子在回測中不參與，理由
            # 跟上面buyer_seller_diff_proxy完全一致。
            financial_risk_score=None,
        )

        future_3d_ret = (float(df['Close'].iloc[i + 3]) - curr_price) / curr_price * 100 if curr_price > 0 else 0.0
        future_10d_ret = (float(df['Close'].iloc[i + 10]) - curr_price) / curr_price * 100 if curr_price > 0 else 0.0
        future_window = df.iloc[i + 1: i + 11]
        is_breached = bool((future_window['Low'] < def_line).any())

        # 【R98新增，策略統計驗證模組】多天期報酬矩陣：5/10/20/60/120天，
        # 取代原本只有3日/10日兩個天期。用None-safe寫法——i+N超出df範圍時
        # (資料最後幾個月的訊號沒有足夠未來資料可以量測120天後報酬)該天期
        # 回傳None，不是0，避免「量不到」被誤讀成「量到報酬是0」。個股
        # 報酬用收盤價，大盤同期報酬用fetch_twii_price_history()查同一天
        # 出發、同一個天期長度的TWII報酬，兩者用同一組(i, N)算，可直接比較。
        _HOLDING_PERIODS = (5, 10, 20, 60, 120)
        multi_period_ret = {}
        for _n in _HOLDING_PERIODS:
            if i + _n < len(df) and curr_price > 0:
                multi_period_ret[f'ret_{_n}d'] = round(
                    (float(df['Close'].iloc[i + _n]) - curr_price) / curr_price * 100, 2)
            else:
                multi_period_ret[f'ret_{_n}d'] = None
            _bench_ret = None
            if twii_price is not None:
                _d0 = date_strs[i]
                if i + _n < len(df):
                    _d1 = date_strs[i + _n]
                    try:
                        if _d0 in twii_price.index and _d1 in twii_price.index:
                            _p0, _p1 = float(twii_price[_d0]), float(twii_price[_d1])
                            if _p0 > 0:
                                _bench_ret = round((_p1 - _p0) / _p0 * 100, 2)
                    except Exception:
                        _bench_ret = None
            multi_period_ret[f'bench_ret_{_n}d'] = _bench_ret

        rows.append({
            'stock': stock_code, 'date': date_strs[i], 'signal': signal_text,
            'future_3d_ret': round(future_3d_ret, 2), 'future_10d_ret': round(future_10d_ret, 2),
            'is_breached': is_breached, **multi_period_ret,
            # 【R98續37新增】時間點正確的TTM EPS——用當天(df.index[i])當
            # signal_date_ts查詢，只會用到那一天當下已公告的財報，不會
            # look-ahead。查不到(太早期/該股不在mops_financial_snapshot
            # 涵蓋範圍)時是None，不是硬湊的0，呼叫端(彙總分析)要自己
            # decide怎麼處理缺值，不在這裡假裝有資料。
            'ttm_eps_pit': _lookup_point_in_time_ttm_eps(mops_hist, df.index[i])[0],
        })
    return rows


_BT_LAST_STORE = {"where": "local"}   # 最近一次存檔寫到哪（'cloud'=Supabase / 'local'=本機 SQLite），給畫面說明用


def backtest_storage_label():
    """回傳 '雲端 Supabase' 或 '本機 SQLite（雲端不可用時的暫存，重啟會消失）'，供 UI 顯示。"""
    return "雲端 Supabase" if _BT_LAST_STORE.get("where") == "cloud" else "本機 SQLite（雲端不可用時的暫存，容器重啟會消失）"


def _bt_cloud_ok():
    return bool(SUPABASE_ENABLED and SUPABASE_CONN is not None)


def _bt_num(v):
    """NaN/Inf 不是合法 JSON，雲端 insert 會整批失敗；一律轉 None（等同 SQL NULL）。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _bt_cloud_insert_signals(rows):
    """分批寫入 backtest_signals（每批 1000 筆，PostgREST 單次上限）。任何一批失敗就丟例外，由呼叫端回收整次 run。"""
    for i in range(0, len(rows), 1000):
        SUPABASE_CONN.table("backtest_signals").insert(rows[i:i + 1000]).execute()


def _bt_cloud_save(run_meta, signal_rows):
    """寫 backtest_runs 一筆 + backtest_signals 多筆到 Supabase；中途失敗會刪掉半套資料並丟例外。回傳 run_id。"""
    res = SUPABASE_CONN.table("backtest_runs").insert(run_meta).execute()
    run_id = int(res.data[0]["run_id"])
    try:
        _bt_cloud_insert_signals([{**r, "run_id": run_id} for r in signal_rows])
    except Exception:
        try:
            SUPABASE_CONN.table("backtest_signals").delete().eq("run_id", run_id).execute()
            SUPABASE_CONN.table("backtest_runs").delete().eq("run_id", run_id).execute()
        except Exception as _ce:
            print(f"[回測雲端存檔] 回收半套資料失敗：{type(_ce).__name__}: {_ce}")
        raise
    return run_id


def _bt_cloud_load_signals(run_id, columns):
    """分頁讀回某次 run 的所有 signals（PostgREST 單次最多回 1000 列）。"""
    out, off = [], 0
    while True:
        page = (SUPABASE_CONN.table("backtest_signals").select(columns).eq("run_id", int(run_id))
                .order("id").range(off, off + 999).execute().data) or []
        out.extend(page)
        if len(page) < 1000:
            break
        off += 1000
    return pd.DataFrame(out)


def save_backtest_run(stock_list, years, atr_multiplier, enable_doomsday, use_market_regime, all_rows):
    """把這次回測結果存起來，不用每次重開網頁就砍掉重測。
    【2026-10-05】改存雲端 Supabase（backtest_runs / backtest_signals）：Streamlit Cloud 容器重啟會清掉本機 SQLite，
    之前存的回測紀錄會憑空消失。雲端寫入失敗才退回本機 SQLite（並在畫面註明）。"""
    if not _full_read_access():   # 【R65】唯讀／身分不明只能試算，不儲存；權限拒絕不可退回本機寫入
        _note_viewer_block("backtest.save", "technical")
        return None
    meta = {"run_time": datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M'), "stock_list": ','.join(stock_list),
            "years": years, "atr_multiplier": atr_multiplier, "enable_doomsday": int(enable_doomsday),
            "use_market_regime": int(use_market_regime), "sample_count": len(all_rows), "mode": "technical"}
    if _bt_cloud_ok():
        try:
            rid = _bt_cloud_save(meta, [{"stock": r['stock'], "date": r['date'], "signal": r['signal'],
                                         "future_3d_ret": _bt_num(r['future_3d_ret']), "future_10d_ret": _bt_num(r['future_10d_ret']),
                                         "is_breached": int(r['is_breached'])} for r in all_rows])
            _BT_LAST_STORE["where"] = "cloud"
            return rid
        except Exception as e:
            print(f"[回測存檔] 雲端寫入失敗，改存本機 SQLite：{type(e).__name__}: {str(e)[:120]}")
    _BT_LAST_STORE["where"] = "local"
    with DB_LOCK:
        cur = SQLITE_CONN.execute('''
            INSERT INTO backtest_runs (run_time, stock_list, years, atr_multiplier,
                enable_doomsday, use_market_regime, sample_count, mode)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'technical')
        ''', (meta["run_time"], meta["stock_list"], years,
              atr_multiplier, int(enable_doomsday), int(use_market_regime), len(all_rows)))
        run_id = cur.lastrowid
        SQLITE_CONN.executemany('''
            INSERT INTO backtest_signals (run_id, stock, date, signal, future_3d_ret, future_10d_ret, is_breached)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', [(run_id, r['stock'], r['date'], r['signal'], r['future_3d_ret'],
               r['future_10d_ret'], int(r['is_breached'])) for r in all_rows])
        SQLITE_CONN.commit()
    return run_id


_BT_RUN_COLS = ['run_id', 'run_time', 'stock_list', 'years', 'atr_multiplier', 'enable_doomsday',
                'use_market_regime', 'sample_count', 'mode']


def list_backtest_runs(limit=20, mode=None):
    """歷史回測紀錄清單。雲端 Supabase 優先；雲端讀取失敗/不可用才讀本機 SQLite。"""
    if not _full_read_access():
        return pd.DataFrame()
    if _bt_cloud_ok():
        try:
            q = SUPABASE_CONN.table("backtest_runs").select(",".join(_BT_RUN_COLS))
            if mode:
                q = q.eq("mode", mode)
            data = q.order("run_id", desc=True).limit(int(limit)).execute().data or []
            _BT_LAST_STORE["where"] = "cloud"
            return pd.DataFrame(data, columns=_BT_RUN_COLS) if data else pd.DataFrame()
        except Exception as e:
            print(f"[回測紀錄] 雲端讀取失敗，改讀本機 SQLite：{type(e).__name__}: {str(e)[:120]}")
    _BT_LAST_STORE["where"] = "local"
    with DB_LOCK:
        try:
            if mode:
                return pd.read_sql(
                    'SELECT run_id, run_time, stock_list, years, atr_multiplier, enable_doomsday, '
                    'use_market_regime, sample_count, mode FROM backtest_runs WHERE mode=? '
                    'ORDER BY run_id DESC LIMIT ?', SQLITE_CONN, params=(mode, limit))
            return pd.read_sql(
                'SELECT run_id, run_time, stock_list, years, atr_multiplier, enable_doomsday, '
                'use_market_regime, sample_count, mode FROM backtest_runs ORDER BY run_id DESC LIMIT ?',
                SQLITE_CONN, params=(limit,))
        except Exception:
            return pd.DataFrame()


def _bt_load_signals(run_id):
    """讀某次 run 的 signals：目前清單來自哪（雲端/本機）就從哪讀，避免兩邊 run_id 撞號。"""
    if not _full_read_access():
        return pd.DataFrame()
    if _BT_LAST_STORE.get("where") == "cloud" and _bt_cloud_ok():
        try:
            return _bt_cloud_load_signals(run_id, "stock,date,signal,future_3d_ret,future_10d_ret,is_breached,filter_name")
        except Exception as e:
            print(f"[回測紀錄] 雲端讀取明細失敗：{type(e).__name__}: {str(e)[:120]}")
            return pd.DataFrame()
    with DB_LOCK:
        try:
            return pd.read_sql('SELECT * FROM backtest_signals WHERE run_id=?', SQLITE_CONN, params=(run_id,))
        except Exception:
            return pd.DataFrame()


def load_backtest_summary(run_id):
    df = _bt_load_signals(run_id)
    if df.empty:
        return df
    summary_rows = []
    for sig in ["🔥 偏多攻擊", "🟡 觀察偏多", "⚖️ 中立震盪", "⚠️ 轉弱謹慎", "🔵 偏空防守"]:
        subset = df[df['signal'] == sig]
        count = len(subset)
        if count == 0:
            continue
        summary_rows.append({
            '訊號': sig, '樣本數': count,
            '3日勝率%': round((subset['future_3d_ret'] > 0).mean() * 100, 1),
            '3日平均報酬%': round(subset['future_3d_ret'].mean(), 2),
            '10日平均報酬%': round(subset['future_10d_ret'].mean(), 2),
            '10日防守擊穿率%': round(subset['is_breached'].mean() * 100, 1)
        })
    return pd.DataFrame(summary_rows)


def save_filter_backtest_run(stock_list, years, all_rows):
    # 【R98續124修復，總指揮官指示3日改5日】run_filter_backtest()回傳的all_rows現在用future_5d_ret這個key；
    # 資料表裡的欄位名稱 future_3d_ret 保留不變(改欄位名要改 schema)，只是寫進去的值現在是5日報酬。
    # 【2026-10-05】與 save_backtest_run 同：雲端 Supabase 優先、失敗才退本機 SQLite。
    if not _full_read_access():   # 【R65】唯讀／身分不明只能試算，不儲存；權限拒絕不可退回本機寫入
        _note_viewer_block("backtest.save", "filter")
        return None
    meta = {"run_time": datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M'), "stock_list": ','.join(stock_list),
            "years": years, "sample_count": len(all_rows), "mode": "filter"}
    if _bt_cloud_ok():
        try:
            rid = _bt_cloud_save(meta, [{"stock": r['stock'], "date": r['date'], "future_3d_ret": _bt_num(r['future_5d_ret']),
                                         "future_10d_ret": _bt_num(r['future_10d_ret']), "filter_name": r['filter']}
                                        for r in all_rows])
            _BT_LAST_STORE["where"] = "cloud"
            return rid
        except Exception as e:
            print(f"[濾網回測存檔] 雲端寫入失敗，改存本機 SQLite：{type(e).__name__}: {str(e)[:120]}")
    _BT_LAST_STORE["where"] = "local"
    with DB_LOCK:
        cur = SQLITE_CONN.execute('''
            INSERT INTO backtest_runs (run_time, stock_list, years, sample_count, mode)
            VALUES (?, ?, ?, ?, 'filter')
        ''', (meta["run_time"], meta["stock_list"], years, len(all_rows)))
        run_id = cur.lastrowid
        SQLITE_CONN.executemany('''
            INSERT INTO backtest_signals (run_id, stock, date, future_3d_ret, future_10d_ret, filter_name)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', [(run_id, r['stock'], r['date'], r['future_5d_ret'], r['future_10d_ret'], r['filter'])
              for r in all_rows])
        SQLITE_CONN.commit()
    return run_id


def load_filter_backtest_summary(run_id):
    # 【R98續124修復】SQLite欄位名稱維持future_3d_ret(內容語意已是5日，
    # 見save_filter_backtest_run()的說明)，讀出來後要重新命名成
    # future_5d_ret，因為下面呼叫的summarize_filter_backtest()現在讀的
    # 是future_5d_ret這個key，兩邊要對得上。
    df = _bt_load_signals(run_id)
    if df.empty or 'filter_name' not in df.columns:
        return pd.DataFrame()
    df = df.dropna(subset=['filter_name']).rename(
        columns={'filter_name': 'filter', 'future_3d_ret': 'future_5d_ret'})
    if df.empty:
        return df
    return summarize_filter_backtest(df.to_dict('records'))


def get_current_or_last_trading_date():
    """
    【V160 新增】回傳「今天若是交易日就用今天，否則往前找到最近的交易日」。

    get_last_trading_date() 是固定從「昨天」起算往前找，適合用在「要抓已收盤資料」
    的情境；但建倉日不一樣 —— 平日盤中/盤後建倉就該記今天。
    週六日或非交易時段執行時，才往前retreat到最近交易日，
    避免把建倉日寫成 07/18(六) 這種沒開盤的日期。

    【R67修復】原本只用weekday()判斷週末，國定假日（農曆年、清明、颱風假等）
    會落空——例如農曆年封關期間建倉，日期會被寫成一個根本沒開盤的日子。
    現在優先查FinMind官方交易日曆(fetch_trading_calendar)，查不到才退回
    原本的週末判斷。交易日曆只涵蓋過去，所以「今天」如果比日曆最後一天還新
    （例如今天剛好是還沒被收錄的最新交易日），也會退回週末判斷，不會誤判成
    假日往前跳。
    """
    _cal = fetch_trading_calendar()
    d = datetime.now(TAIPEI_TZ)
    if _cal:
        _newest = max(_cal)
        # 只有當「今天」落在日曆涵蓋範圍內時才信任日曆；超出範圍代表日曆還沒
        # 更新到今天，這時用日曆判斷會誤把今天當成假日，不如退回週末邏輯。
        if d.strftime('%Y-%m-%d') <= _newest:
            for _ in range(30):     # 最多往前找30天，避免資料異常時無限迴圈
                if d.strftime('%Y-%m-%d') in _cal:
                    return d.strftime('%Y-%m-%d')
                d -= timedelta(days=1)
            d = datetime.now(TAIPEI_TZ)      # 30天內都找不到 → 資料有問題，退回週末邏輯
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime('%Y-%m-%d')


def get_last_trading_date():
    """
    【R67修復】同樣補上國定假日處理：固定從「昨天」起算往前找最近的交易日。
    優先用官方交易日曆，抓不到才退回原本的週末判斷。
    """
    _cal = fetch_trading_calendar()
    d = datetime.now(TAIPEI_TZ) - timedelta(days=1)
    if _cal:
        for _ in range(30):
            if d.strftime('%Y-%m-%d') in _cal:
                return d.strftime('%Y-%m-%d')
            d -= timedelta(days=1)
        d = datetime.now(TAIPEI_TZ) - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime('%Y-%m-%d')


_FH_WEB_LOG_LAST = {}   # 【2026-10-07】網頁端 Finnhub 健康紀錄節流：同一標的同一結果 30 分鐘內只寫一筆


def _fh_web_log_allowed(key, ttl=1800):
    """同一個 (標的, 成功/失敗) 在 ttl 秒內只允許寫一次 data_source_health_log，
    避免每次 Streamlit 重新整理（每 3 分鐘 × 多標的 × 多分頁）都寫一筆，把資料庫塞滿（原本佔 data_source_health_log 的大宗）。"""
    now = time.time()
    last = _FH_WEB_LOG_LAST.get(key, 0)
    if now - last < ttl:
        return False
    _FH_WEB_LOG_LAST[key] = now
    return True


def _sb_safe(fn, *args, _timeout=15, **kwargs):
    """
    包裝所有 Supabase 呼叫：未啟用直接回 None，發生例外只記警告不中斷主流程。
    回傳 (ok_bool, result_or_None)。

    【R95續7新增_timeout防呆】supabase-py底層client建立時沒有指定明確的
    網路逾時，正常情況下底層httpx有自己的預設值，但總指揮官回報「登入後
    小人跑好幾分鐘卡住」，追查發現登入按鈕點下去的當下就會呼叫
    hydrate_state_from_cloud()→sb_load_user_state()→這裡，這是整個開機
    流程裡「連進度條都還沒機會畫出來」的最早一個Supabase呼叫，如果底層
    連線真的卡住（網路異常、DNS問題等），使用者會看到畫面完全沒反應、
    不知道是卡在哪裡。這裡用一個獨立執行緒＋join逾時，幫「每一個」Supabase
    呼叫都加上一道最後防線——不管supabase-py底層實際版本的timeout設定是
    什麼，15秒內沒回來就當作失敗、放行讓主流程繼續（本機/雲端資料不同步
    總比整個畫面卡死好，而且下次rerun還會再試一次）。這是共用包裝函式，
    修好這裡等於所有呼叫端（開機同步、單檔同步、情報準確度...幾十個呼叫
    點）一次性受益，不用一個一個去追。
    """
    if not SUPABASE_ENABLED or SUPABASE_CONN is None:
        return False, None
    _executor = _get_sb_call_executor()
    try:
        _run = carry_identity(lambda: fn(*args, **kwargs))
        future = _executor.submit(_run)
        return True, future.result(timeout=_timeout)
    except concurrent.futures.TimeoutError:
        print(f"[Supabase 警告] {getattr(fn, '__name__', 'call')} 逾時（{_timeout}秒），已放棄本次呼叫")
        return False, None
    except Exception as e:
        try:
            print(f"[Supabase 警告] {getattr(fn, '__name__', 'call')} 失敗: {e}")
        except Exception:
            pass
        return False, None


def _fetch_big_holder_with_recursion_impl(code, token, target_date, initial_lookback=20, max_lookback=180):
    url = 'https://api.finmindtrade.com/api/v4/data'
    target_dt = datetime.strptime(target_date, "%Y-%m-%d")
    lookback = initial_lookback
    last_err = "empty_data"
    while lookback <= max_lookback:
        start_date = (target_dt - timedelta(days=lookback)).strftime('%Y-%m-%d')
        params = {'dataset': 'TaiwanStockHoldingSharesPer', 'data_id': code,
                  'start_date': start_date, 'end_date': target_date}
        if token:
            params['token'] = token
        try:
            payload = _finmind_get(url, params)
            raw = payload.get('data', [])
            if raw:
                df = pd.DataFrame(raw)
                # 【V160關鍵修復】HoldingSharesLevel是FinMind官方schema的
                # 字串級距('1-999'等)，舊寫法pd.to_numeric()必然變NaN、dropna
                # 把整張表刪光，這才是「千張大戶永久顯示未公佈」的真正根因。
                # 改成解析每個級距下界，挑>=1,000,000股(1000張)的級距加總。
                df['_lower'] = df['HoldingSharesLevel'].apply(_parse_holding_level_lower)
                df = df.dropna(subset=['_lower'])
                if not df.empty:
                    latest_date_all = df['date'].max()
                    day_df = df[df['date'] == latest_date_all]
                    if not day_df.empty:
                        # 千張＝1000張＝1,000,000股；取下界達標的所有級距
                        big = day_df[day_df['_lower'] >= 1_000_000]
                        if big.empty:
                            # 保險：若 schema 改版導致沒有任何級距達標，
                            # 退而取當日最高級距（維持舊有意圖，不會整個失效）
                            big = day_df[day_df['_lower'] == day_df['_lower'].max()]
                        df = big
                if not df.empty:
                    latest_date = df['date'].max()
                    pct = round(df[df['date'] == latest_date]['percent'].sum(), 2)
                    return {'big_holder': pct,
                            'big_holder_date': latest_date,
                            'is_stale': latest_date != target_date,
                            'error': None}
            last_err = "empty_data"
        except FinMindAPIError as e:
            last_err = e.reason
            # 權限不足（Backer 專屬）/ IP 封鎖 / 額度用盡：拉長回看天數也不會變好，立刻停止
            if last_err in ('rate_limited', 'permission_denied', 'ip_banned'):
                break
        lookback *= 2

    label = _reason_to_label(last_err)
    return {'big_holder': label, 'big_holder_date': label, 'is_stale': False, 'error': label}


@st.cache_data(ttl=86400, show_spinner=False)
def _fetch_finmind_dividend_impl(symbol, token, max_lookback=1200):
    """
    【V160 新增】TWSE 除權除息「預告」表（TWT48U_ALL）是前瞻性的，只列近期即將發生的事件——
    事件一旦過了，通常就會從表裡被移除，不會保留歷史。所以「已經除完權息、但已經是
    幾天前甚至更早」的股票（總指揮官回報的南亞科、環球晶就是這種情況）在預告表裡
    會直接查無此股，顯示「無近期資訊」，但這不是抓取失敗，是這個資料源本質上的限制。

    備援：FinMind 的股利政策表 TaiwanStockDividend 是「已公告股利」的永久紀錄，不會
    隨事件過去而消失，用來補這個缺口。取最近一筆公告，加總現金股利兩個子項
    （盈餘轉增資 + 法定盈餘公積），用除息交易日判斷過去/未來。
    """
    url = 'https://api.finmindtrade.com/api/v4/data'
    lookback = 500
    df = None
    last_err = "empty_data"
    while df is None and lookback <= max_lookback:
        start_date = (datetime.now(TAIPEI_TZ) - timedelta(days=lookback)).strftime('%Y-%m-%d')
        params = {'dataset': 'TaiwanStockDividend', 'data_id': symbol, 'start_date': start_date}
        try:
            payload = _finmind_get(url, params)
            tmp = pd.DataFrame(payload.get('data', []))
            if not tmp.empty:
                df = tmp
            else:
                lookback *= 2
        except FinMindAPIError as e:
            last_err = e.reason
            if last_err in ('rate_limited', 'permission_denied'):
                break
            lookback *= 2

    if df is not None and not df.empty:
        d = df.copy()
        # 用公告日期排序取最新一筆已公告的股利政策
        sort_col = 'AnnouncementDate' if 'AnnouncementDate' in d.columns else 'date'
        d = d.sort_values(sort_col)
        latest = d.iloc[-1]
        cash = (safe_float(latest.get('CashEarningsDistribution', 0))
                + safe_float(latest.get('CashStatutorySurplus', 0)))
        stock = (safe_float(latest.get('StockEarningsDistribution', 0))
                + safe_float(latest.get('StockStatutorySurplus', 0)))
        ex_date = str(latest.get('CashExDividendTradingDate') or
                     latest.get('StockExDividendTradingDate') or '').strip()
        if cash > 0 or stock > 0:
            return {'cash': cash, 'stock': stock, 'ex_date': ex_date, 'ok': True}
        last_err = "empty_data"

    return {'cash': 0.0, 'stock': 0.0, 'ex_date': '', 'ok': False,
            'reason': _reason_to_label(last_err)}


@st.cache_data(ttl=86400, show_spinner=False)
def fetch_all_institutional_by_date(target_date, token=None):
    """
    ⚠️【目前未啟用 — 需要 FinMind 付費方案】⚠️

    這個函式用 FinMind「不帶 data_id 的全市場模式」一次抓當日整個市場的三大法人。
    Round19 建置時我假設這是免費功能，**這個假設是錯的**——總指揮官實測後回報
    http_error，查證確認免費帳號呼叫這個模式會收到 "Your level is free." 錯誤，
    那是 sponsor/backer 付費方案專屬的功能。

    保留這段程式碼的原因：如果哪天升級 FinMind 付費方案，把側邊欄的批次同步
    改回呼叫這個函式就能立刻用（一次呼叫解決全市場，比逐檔同步有效率得多）。
    在那之前，側邊欄改用「批次同步我關注的股票」——逐檔呼叫免費的單檔模式，
    只涵蓋持倉/雷達/觀察清單，額度完全在免費方案內。

    回傳 (rows, error_reason)。
    """
    url = 'https://api.finmindtrade.com/api/v4/data'
    # 【V160修復】全市場模式查證FinMind官方文件範例只傳start_date、不傳
    # end_date，改成只傳start_date、拿到結果後自己過濾目標日期，行為可預期。
    params = {'dataset': 'TaiwanStockInstitutionalInvestorsBuySell', 'start_date': target_date}
    if token:
        params['token'] = token
    try:
        payload = _finmind_get(url, params)
        df = pd.DataFrame(payload.get('data', []))
        if df.empty:
            return [], "FinMind 回傳空結果（可能該日尚未公布，或選到非交易日）"
        if 'date' in df.columns:
            df = df[df['date'].astype(str) == str(target_date)]
        if df.empty:
            return [], f"回應中沒有 {target_date} 這天的資料（可能該日尚未公布）"
        df['net'] = (pd.to_numeric(df['buy'], errors='coerce').fillna(0)
                     - pd.to_numeric(df['sell'], errors='coerce').fillna(0))
        piv = df.pivot_table(index=['date', 'stock_id'], columns='name',
                             values='net', aggfunc='sum').reset_index()
        rows = []
        for _, r in piv.iterrows():
            sym = str(r['stock_id']).strip()
            if not sym:
                continue
            rows.append({
                'date': str(r['date']),
                'symbol': sym,
                'foreign_buy': int(float(r.get('Foreign_Investor', 0) or 0) / 1000),
                'trust_buy': int(float(r.get('Investment_Trust', 0) or 0) / 1000),
                'dealer_buy': int(float(r.get('Dealer', 0) or 0) / 1000),
            })
        return rows, None
    except FinMindAPIError as e:
        # 【V160】把實際的 HTTP 狀態碼一起顯示出來——例如 402 代表方案權限不足、
        # 403 代表拒絕存取，兩者的處理方式完全不同，只寫「連線失敗」看不出差別。
        return [], f"API錯誤：{_reason_to_label(e.reason)}｜{e.reason}｜{e.detail}"
    except Exception as e:
        return [], f"例外：{type(e).__name__}: {e}"


def get_disposal_attention_badge(symbol):
    """
    【R79新增】給戰卡用的處置/注意股徽章——包一層，讓呼叫端不用自己管快取
    跟三份清單的組裝細節。回傳HTML片段字串，沒有警示或查不到資料時回傳
    空字串(不顯示任何東西，不是顯示"正常"這種容易被誤讀成"已確認安全"
    的訊息——查不到官方資料時，誠實的作法是不顯示，不是宣稱安全)。
    """
    try:
        _att, _disp_t, _disp_x = _get_cached_disposal_attention_lists()
        status = check_disposal_attention_status(symbol, _att, _disp_t, _disp_x)
    except Exception:
        return ""
    if status.get('disposal'):
        return (f"<span class='m-tooltip k-tag' style='background:#5a0d0d; color:#ff6b6b;'>"
               f"🚨 處置股<span class='m-tooltiptext'>{esc(status.get('detail', ''))}"
               f"（資料源：TWSE/TPEx官方公告，非本系統推測）</span></span>")
    if status.get('attention'):
        return (f"<span class='m-tooltip k-tag' style='background:#3d3510; color:#e6c34d;'>"
               f"⚠️ 注意股<span class='m-tooltiptext'>{esc(status.get('detail', ''))}"
               f"（資料源：TWSE官方公告，非本系統推測）</span></span>")
    return ""


def run_signal_backtest(stock_list, years, atr_multiplier, enable_doomsday, use_market_regime,
                         progress_callback=None, max_workers=8, token=""):
    """
    批次回測引擎（多執行緒抓歷史資料，沿用掃描功能同一套並行模式）。
    回傳 (all_rows, summary_df)。

    【V160 R42】新增 token 參數，往下傳給 _backtest_one_stock 抓真實歷史
    籌碼+營收資料——沒有token也能跑(FinMind免費額度可用guest tier)，只是
    額度較低，多檔一起回測時容易碰到限流，建議有token時盡量帶。
    """
    twii_regime = fetch_twii_regime_history(years) if use_market_regime else None
    # 【R98新增】多天期報酬矩陣需要大盤同期報酬對比，不管use_market_regime
    # 開關有沒有開都抓——這是「策略統計驗證」的必要基準，不是原本
    # market_bull濾網那個獨立開關管的範圍，兩者概念不同（一個是評分濾網、
    # 一個是回測時的比較基準），刻意不共用同一個開關以免混淆。
    twii_price = fetch_twii_price_history(years)
    all_rows = []
    total = max(1, len(stock_list))

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(_backtest_one_stock, code, years, atr_multiplier,
                                   enable_doomsday, twii_regime, token, twii_price): code
                   for code in stock_list}
        for i, future in enumerate(concurrent.futures.as_completed(futures)):
            if progress_callback:
                progress_callback(i + 1, total, futures[future])
            try:
                all_rows.extend(future.result())
            except Exception:
                continue

    if not all_rows:
        return all_rows, pd.DataFrame()

    res_df = pd.DataFrame(all_rows)
    summary_rows = []
    _MIN_SIGNAL_COUNT = 30  # 【R98新增】訊號次數門檻——低於此數視為樣本不足，UI需誠實標示
    _HOLDING_PERIODS = (5, 10, 20, 60, 120)
    for sig in ["🔥 偏多攻擊", "🟡 觀察偏多", "⚖️ 中立震盪", "⚠️ 轉弱謹慎", "🔵 偏空防守"]:
        subset = res_df[res_df['signal'] == sig]
        count = len(subset)
        row = {'訊號': sig, '樣本數': count,
               '樣本是否足夠': ('✅ 足夠' if count >= _MIN_SIGNAL_COUNT
                              else f'⚠️ 樣本不足(<{_MIN_SIGNAL_COUNT})，參考價值有限')}
        if count == 0:
            row['3日勝率%'] = None
            row['3日平均報酬%'] = None
            row['10日平均報酬%'] = None
            row['10日防守擊穿率%'] = None
            for _n in _HOLDING_PERIODS:
                row[f'{_n}日勝率%'] = None
                row[f'{_n}日均報酬%'] = None
                row[f'{_n}日大盤同期均報酬%'] = None
                row[f'{_n}日累積報酬%'] = None
                row[f'{_n}日大盤累積報酬%'] = None
            summary_rows.append(row)
            continue
        win_rate_3d = (subset['future_3d_ret'] > 0).mean() * 100
        avg_ret_3d = subset['future_3d_ret'].mean()
        avg_ret_10d = subset['future_10d_ret'].mean()
        breach_rate = subset['is_breached'].mean() * 100
        row['3日勝率%'] = round(win_rate_3d, 1)
        row['3日平均報酬%'] = round(avg_ret_3d, 2)
        row['10日平均報酬%'] = round(avg_ret_10d, 2)
        row['10日防守擊穿率%'] = round(breach_rate, 1)
        # 【R98新增】多天期矩陣：對每個天期，各自算勝率/均報酬/大盤同期均
        # 報酬/累積報酬/大盤累積報酬。用dropna排除該天期沒有未來資料的列
        # （比照_backtest_one_stock的None-safe設計，不是每個天期樣本數
        # 都一樣多——越長天期，最近幾個月的訊號會因為還沒有足夠未來資料
        # 而被排除，這是正確行為不是bug）。
        for _n in _HOLDING_PERIODS:
            _ret_col, _bench_col = f'ret_{_n}d', f'bench_ret_{_n}d'
            if _ret_col not in subset.columns:
                row[f'{_n}日勝率%'] = None
                row[f'{_n}日均報酬%'] = None
                row[f'{_n}日大盤同期均報酬%'] = None
                row[f'{_n}日累積報酬%'] = None
                row[f'{_n}日大盤累積報酬%'] = None
                continue
            _valid = subset.dropna(subset=[_ret_col])
            if _valid.empty:
                row[f'{_n}日勝率%'] = None
                row[f'{_n}日均報酬%'] = None
                row[f'{_n}日大盤同期均報酬%'] = None
                row[f'{_n}日累積報酬%'] = None
                row[f'{_n}日大盤累積報酬%'] = None
                continue
            row[f'{_n}日勝率%'] = round((_valid[_ret_col] > 0).mean() * 100, 1)
            row[f'{_n}日均報酬%'] = round(_valid[_ret_col].mean(), 2)
            row[f'{_n}日累積報酬%'] = round(_valid[_ret_col].sum(), 2)
            _valid_bench = _valid.dropna(subset=[_bench_col]) if _bench_col in _valid.columns else pd.DataFrame()
            if not _valid_bench.empty:
                row[f'{_n}日大盤同期均報酬%'] = round(_valid_bench[_bench_col].mean(), 2)
                row[f'{_n}日大盤累積報酬%'] = round(_valid_bench[_bench_col].sum(), 2)
            else:
                row[f'{_n}日大盤同期均報酬%'] = None
                row[f'{_n}日大盤累積報酬%'] = None
        summary_rows.append(row)
    return all_rows, pd.DataFrame(summary_rows)


def sb_upsert_inst_holding(rows):
    """
    rows: list of dict，每筆含 date/symbol/foreign_buy/trust_buy/dealer_buy/margin。
    對應 Supabase inst_holding 表，用 (date, symbol) 為衝突鍵做 upsert。
    【V160】分批寫入（每批 500 筆），避免單次 payload 過大被拒或逾時。
    """
    def _do_batch(batch_payload):
        return SUPABASE_CONN.table("inst_holding").upsert(batch_payload, on_conflict="date,symbol").execute()

    payload = []
    for r in rows:
        payload.append({
            "date": r["date"], "symbol": r["symbol"],
            "foreign_buy": r.get("foreign_buy", 0), "trust_buy": r.get("trust_buy", 0),
            "dealer_buy": r.get("dealer_buy", 0),
            # 【R95修復】margin預設值改成None(不是0)——呼叫端大多不帶這個
            # key代表「不動融資欄位」，default=0會把「不知道」誤寫成「變化是0」。
            "margin": r.get("margin", None),
            "big_holder": r.get("big_holder", 0), "big_holder_date": r.get("big_holder_date", ""),
        })

    all_ok = True
    BATCH = 500
    for i in range(0, len(payload), BATCH):
        ok, _ = _sb_safe(_do_batch, payload[i:i + BATCH])
        all_ok = all_ok and ok
    return all_ok


def sb_upsert_big_holder(code, date_str, percent_value):
    def _do():
        data = {"code": code, "date": date_str, "percent": percent_value}
        return SUPABASE_CONN.table("big_holder_history").upsert(data, on_conflict="code,date").execute()
    ok, _ = _sb_safe(_do)
    return ok


# 【2026-11-15 完整性修正】分頁抓取必須有穩定排序（以主鍵為準），否則 PostgREST 在
# 無序的 .range() 分頁間可能重複或漏列，靜默造成資料不完整。這裡列出已確認主鍵的表；
# 未列出的表維持原本行為（不加排序），避免排序欄位不存在時整批失敗被靜默吞掉。
_SB_STABLE_ORDER = {
    "inst_holding": ("date", "symbol"),
    "big_holder_history": ("code", "date"),
    "big_holder_weekly": ("id",),
    "broker_flows": ("id",),
    "twse_market_snapshot": ("trade_date", "symbol"),
    "market_signal_snapshot": ("trade_date", "symbol"),
    "etf_price_daily": ("symbol", "trade_date"),
    "official_open_data": ("id",),
    "system_portfolio": ("id",),
    "factor_snapshot": ("id",),
    "intel_performance": ("id",),
    "watchlist_entry_log": ("id",),
    "mops_financial_snapshot": ("id",),
    "live_quote_cache": ("symbol",),
}


def _sb_fetch_all(table_name, gte_col=None, gte_val=None, page_size=1000, max_seconds=None, stats=None):
    """
    【V160 修復】supabase-py 單次查詢預設最多回傳 1000 筆。這裡用 .range() 分頁，
    一批一批撈直到撈完，突破 1000 筆上限。回傳所有 row 的 list。
    任何一批失敗就停止並回傳目前已撈到的資料（盡力而為，不中斷主流程）。

    【R95續7新增】max_seconds：可選的總耗時安全上限——開機回填隨著資料量
    自然增長（尤其這輪修好幾個「以前一直失敗、現在開始正常寫入」的資料源
    之後，累積速度只會更快），分頁撈取的批次數會跟著變多，總指揮官反映
    「登入後小人跑好幾分鐘卡住」，這是最直接的防線：撈到這個秒數還沒撈完，
    就帶著目前已經撈到的資料誠實提早結束，不讓開機流程被無上限地拖住。
    只在明確傳入時生效，不傳(None)完全維持原本行為(例如手動補推那種要求
    完整性優先於速度的場景)。

    【2026-11-15 增量同步】stats：可選 dict，供呼叫端判斷「這次撈取是否完整」（不傳則行為與原本完全相同）。
    寫入 stats["complete"]=True 代表正常撈到尾（最後一頁不足一頁或空頁且查詢成功）；
    False 代表中途因查詢失敗/逾時、max_seconds 或安全上限而提早結束（資料可能不完整）。
    """
    all_rows = []
    start = 0
    _t0 = time.time()
    if stats is not None:
        stats["complete"] = False
    while True:
        if max_seconds is not None and (time.time() - _t0) > max_seconds:
            break
        def _do():
            q = SUPABASE_CONN.table(table_name).select("*")
            if gte_col is not None and gte_val is not None:
                q = q.gte(gte_col, gte_val)
            for _oc in _SB_STABLE_ORDER.get(table_name, ()):
                q = q.order(_oc)
            # range 是包含兩端的閉區間，所以每批抓 page_size 筆
            return q.range(start, start + page_size - 1).execute()
        ok, res = _sb_safe(_do)
        if not ok or res is None:
            break
        if not getattr(res, "data", None):
            if stats is not None:
                stats["complete"] = True   # 查詢成功但沒有（更多）資料 → 撈到尾
            break
        batch = res.data
        all_rows.extend(batch)
        if len(batch) < page_size:   # 最後一批（不足一頁）→ 撈完了
            if stats is not None:
                stats["complete"] = True
            break
        start += page_size
        if start > 500000:           # 安全上限，避免異常情況無限迴圈
            break
    return all_rows


def sb_get_config(config_key, default=None):
    """讀系統設定；Supabase 未啟用或查無資料時回 default。"""
    def _do():
        return SUPABASE_CONN.table("system_config").select("config_value").eq("config_key", config_key).limit(1).execute()
    ok, res = _sb_safe(_do)
    if ok and res is not None and getattr(res, "data", None):
        try:
            return res.data[0]["config_value"]
        except Exception:
            return default
    return default


def push_all_local_to_supabase(progress_cb=None):
    """
    【V160】手動補推：把本機 SQLite 的全部籌碼 + 大戶資料補推到 Supabase。
    用途：雙寫功能上線前匯入的舊資料、或 Supabase 當機期間漏寫的資料，一鍵補平。
    upsert 以主鍵為衝突鍵，重複推不會產生重複列（冪等）。
    回傳 (inst_pushed, bh_pushed)。
    """
    if not SUPABASE_ENABLED or SUPABASE_CONN is None:
        return 0, 0
    inst_pushed = bh_pushed = 0

    # 籌碼
    with DB_LOCK:
        try:
            inst_df = pd.read_sql('SELECT * FROM inst_holding', SQLITE_CONN)
        except Exception:
            inst_df = pd.DataFrame()
    if not inst_df.empty:
        rows = inst_df.to_dict('records')
        BATCH = 500
        for i in range(0, len(rows), BATCH):
            batch = rows[i:i + BATCH]
            def _do_inst():
                return SUPABASE_CONN.table("inst_holding").upsert(batch, on_conflict="date,symbol").execute()
            ok, _ = _sb_safe(_do_inst)
            if ok:
                inst_pushed += len(batch)
            if progress_cb:
                progress_cb('inst', min(i + BATCH, len(rows)), len(rows))

    # 大戶
    with DB_LOCK:
        try:
            bh_df = pd.read_sql('SELECT * FROM big_holder_history WHERE percent > 0', SQLITE_CONN)
        except Exception:
            bh_df = pd.DataFrame()
    if not bh_df.empty:
        rows = bh_df.to_dict('records')
        BATCH = 500
        for i in range(0, len(rows), BATCH):
            batch = rows[i:i + BATCH]
            def _do_bh():
                return SUPABASE_CONN.table("big_holder_history").upsert(batch, on_conflict="code,date").execute()
            ok, _ = _sb_safe(_do_bh)
            if ok:
                bh_pushed += len(batch)
            if progress_cb:
                progress_cb('bh', min(i + BATCH, len(rows)), len(rows))

    return inst_pushed, bh_pushed


def log_intel_performance(symbol, source, tag, intel_date=None):
    """
    【V160 B#13】情報準確度追蹤：情報輸入當下只記錄一筆待辦，base_price 留 0，
    之後由「計算情報準確度」時再補抓歷史基準價（用 intel_date 當天的收盤）。
    【V160 效能修復】不在儲存當下同步抓 yfinance 報價——10檔各抓一次會讓儲存卡好幾分鐘。

    【R88新增】intel_date：允許補登過去的情報（例如手上有幾天前的舊報告，
    想馬上驗證當時的判斷準不準，不用等到「現在才輸入」導致基準日期算錯）。
    不傳就沿用原本行為(用今天)，向下相容既有呼叫端。
    """
    def _do():
        data = {"symbol": symbol, "source": source, "tag": tag,
                "intel_date": intel_date or datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d'), "base_price": 0.0}
        return SUPABASE_CONN.table("intel_performance").insert(data).execute()
    _sb_safe(_do)


def log_watchlist_entry(symbol, source_type):
    """【V160 B#14】記錄一檔加入雷達的來源(manual/查X)、日期，供勝率PK。
    【V160 效能】不在當下抓報價（勝率PK計算時再從歷史補 entry_date 收盤），避免加入卡頓。"""
    def _do():
        data = {"symbol": symbol, "source_type": source_type,
                "entry_date": datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d'), "entry_price": 0.0, "is_active": 1}
        return SUPABASE_CONN.table("watchlist_entry_log").insert(data).execute()
    _sb_safe(_do)


def log_watchlist_entries_batch(entries):
    """
    【R98續114新增，總指揮官反映「加入雷達/批次部署」速度慢，查證後優化】
    log_watchlist_entry()原本設計是單檔用，但總指揮官常見的操作是一次選
    多檔（戰情速覽多選加雷達／批次部署掃描結果），這些呼叫端原本用
    `for c in picked: log_watchlist_entry(c, ...)`——選N檔就是N次獨立的
    Supabase INSERT網路往返，逐一序列等待，是「按加入雷達卡頓」的其中一個
    實際成本來源。

    這裡用同一張表(watchlist_entry_log)的陣列insert，一次網路往返寫入
    整批，行為對資料庫來說完全等價於逐筆insert（每筆還是一列獨立資料），
    只是省掉N-1次網路來回時間。

    entries: [(symbol, source_type), ...] 的list。
    """
    if not entries:
        return
    _today = datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d')
    rows = [{"symbol": sym, "source_type": src, "entry_date": _today,
             "entry_price": 0.0, "is_active": 1} for sym, src in entries]

    def _do():
        return SUPABASE_CONN.table("watchlist_entry_log").insert(rows).execute()
    _sb_safe(_do)


def sb_set_config(config_key, config_value, description=""):
    # 【WIN-01 PR-P1】安全相關設定（人工授權類／系統狀態類）後台一律不可寫；拒絕回 False、不拋例外、紀錄不含設定值
    # 防護本身故障（匯入失敗、檢查時出錯）一律 fail-closed：不寫入、回 False。
    try:
        import config_guard as _cg
    except Exception:  # noqa: BLE001
        return False
    try:
        _role = st.session_state.get("user_role")
    except Exception:  # noqa: BLE001
        _role = None
    try:
        _allowed = _cg.guard_write(SUPABASE_CONN, config_key, "ui", _role)
    except Exception:  # noqa: BLE001
        return False
    if not _allowed:
        return False

    def _do():
        data = {"config_key": config_key, "config_value": str(config_value), "description": description}
        return SUPABASE_CONN.table("system_config").upsert(data, on_conflict="config_key").execute()
    ok, _ = _sb_safe(_do)
    return ok


def sb_update_peak_price(position_id, peak):
    """把最新的進場後極值寫回 Supabase，讓移動停利線能單調前進。"""
    def _do():
        return (SUPABASE_CONN.table("system_portfolio")
                .update({"peak_price": peak}).eq("id", position_id).execute())
    _sb_safe(_do)


def sb_insert_system_portfolio(entries):
    """批次寫入系統模擬倉持倉。"""
    if not entries:
        return False
    def _do():
        return SUPABASE_CONN.table("system_portfolio").insert(entries).execute()
    ok, _ = _sb_safe(_do)
    return ok


def sb_get_system_holdings(status='holding'):
    """讀系統模擬倉持倉。"""
    def _do():
        return SUPABASE_CONN.table("system_portfolio").select("*").eq("status", status).execute()
    ok, res = _sb_safe(_do)
    if ok and res is not None and getattr(res, "data", None):
        return res.data
    return []


def sb_get_system_occupied():
    """
    【V160 修復】取得「已被佔用」的標的集合，同時涵蓋 holding（已持倉）與 pending（待執行）。

    為什麼需要這個：原本選股只排除 status='holding' 的標的，但排程流程是
    22:00 選股寫入 pending → 隔日 9:01 才轉 holding。若同一天選股跑了兩次
    （手動測試 + 排程各一次），第二次看不到第一次留下的 pending 紀錄，
    就會對同一檔重複建倉，隔日兩筆一起轉 holding、之後各出場一次
    （症狀：Telegram 出場通知同一檔出現兩次、獲利%完全相同）。

    回傳 (occupied_long, occupied_short) 兩個 set。
    """
    def _do():
        return (SUPABASE_CONN.table("system_portfolio")
                .select("symbol,side,status")
                .in_("status", ["holding", "pending"]).execute())
    ok, res = _sb_safe(_do)
    rows = res.data if (ok and res is not None and getattr(res, "data", None)) else []
    occ_long = {r.get('symbol') for r in rows if r.get('side') == 'long' and r.get('symbol')}
    occ_short = {r.get('symbol') for r in rows if r.get('side') == 'short' and r.get('symbol')}
    return occ_long, occ_short


def sb_log_system_run(run_date, stage, picked, executed, gate_status, note):
    def _do():
        data = {"run_date": run_date, "stage": stage, "picked_count": picked,
                "executed_count": executed, "gate_status": gate_status, "note": note}
        return SUPABASE_CONN.table("system_run_log").insert(data).execute()
    _sb_safe(_do)


def system_apply_exits(exits):
    """把出場更新寫回 Supabase（status→closed）。"""
    for e in exits:
        def _do():
            return SUPABASE_CONN.table("system_portfolio").update({
                "status": "closed", "exit_date": datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d'),
                "exit_price": e['exit_price'], "exit_reason": e['exit_reason'],
                "realized_pnl": e['realized_pnl'], "realized_roi": e['realized_roi'],
            }).eq("id", e['id']).execute()
        _sb_safe(_do)


def system_apply_add_reduce(actions):
    """
    把加減碼動作寫回 Supabase：更新張數、重算加權平均進場成本、累加加/減碼次數。
    加權平均：新成本 = (舊張數×舊成本 + 加碼張數×加碼價) / 總張數
    """
    for a in actions:
        old_shares = a['old_shares']
        add_shares = a['add_shares']
        old_entry = a['old_entry']
        add_price = a['price']
        new_shares = old_shares + add_shares
        new_avg = ((old_shares * old_entry + add_shares * add_price) / new_shares) if new_shares > 0 else old_entry
        update_fields = {
            "shares": new_shares,
            "entry_price": round(new_avg, 2),
            "capital": round(new_shares * new_avg * 1000, 0),
        }
        if a['action'] == 'add':
            update_fields["add_count"] = a['add_count'] + 1
        else:
            update_fields["reduce_count"] = a['reduce_count'] + 1

        def _do():
            return SUPABASE_CONN.table("system_portfolio").update(update_fields).eq("id", a['id']).execute()
        _sb_safe(_do)


def sb_save_user_state(payload):
    """把整包使用者狀態 upsert 進 Supabase user_state 表（單筆 JSONB）。"""
    def _do():
        data = {"state_key": USER_STATE_KEY, "state_value": payload}
        return SUPABASE_CONN.table("user_state").upsert(data, on_conflict="state_key").execute()
    ok, _ = _sb_safe(_do)
    return ok


def sb_load_user_state():
    """從 Supabase 讀回使用者狀態；未啟用或查無資料回 None。"""
    return _load_user_state()[1]


def _load_user_state():
    """【R76】回傳 (狀態, 內容)。狀態 ok／empty／error：讀取失敗不可以跟「沒有存過」混在一起。"""
    def _do():
        return SUPABASE_CONN.table("user_state").select("state_value").eq("state_key", USER_STATE_KEY).limit(1).execute()
    ok, res = _sb_safe(_do)
    if ok and res is not None and getattr(res, "data", None):
        try:
            v = res.data[0]["state_value"]
            return ("ok", v) if isinstance(v, dict) and v else ("empty", None)
        except Exception:
            return "error", None
    return ("empty" if ok and res is not None else "error"), None


def sb_get_data_cache(cache_key):
    """
    【R95續15新增】跟_get_smart_cache_store()的process-wide記憶體快取是互補
    關係，不是取代：記憶體快取撐的是「同一個容器運作期間」，但Streamlit Cloud
    的容器會因為重新部署、休眠喚醒等原因重啟，記憶體就整個歸零。這裡把同一批
    「查了不會馬上變」的資料（月營收、股利）額外多存一份進Supabase，撐過容器
    重啟這一關——新容器起來的第一次查詢，能先問Supabase有沒有還夠新鮮的資料，
    不用每次重新部署後都要重新熱身一次。

    回傳 (value, updated_ts)：value是存的內容(dict)，updated_ts是Unix時間戳，
    查無資料或Supabase未啟用回傳 (None, None)。
    """
    if not SUPABASE_ENABLED:
        return None, None

    def _do():
        return (SUPABASE_CONN.table("app_data_cache").select("value,updated_at")
                .eq("cache_key", cache_key).limit(1).execute())
    ok, res = _sb_safe(_do)
    if ok and res and getattr(res, 'data', None):
        row = res.data[0]
        try:
            ts = datetime.fromisoformat(row['updated_at'].replace('Z', '+00:00')).timestamp()
        except Exception:
            ts = None
        return row.get('value'), ts
    return None, None


def sb_set_data_cache(cache_key, value):
    """寫入/更新Supabase共享快取，盡力而為(失敗不影響主流程，_sb_safe已經處理)。"""
    if not SUPABASE_ENABLED:
        return

    def _do():
        return (SUPABASE_CONN.table("app_data_cache")
                .upsert({"cache_key": cache_key, "value": value,
                        "updated_at": datetime.now(timezone.utc).isoformat()},
                       on_conflict="cache_key").execute())
    _sb_safe(_do)


def get_todays_broker_flow_progress(pool):
    """
    【R95續11新增】網頁版「補跑今日全市場分點」的斷點續傳核心——不用另外
    維護一個「上次跑到第幾檔」的游標，直接把Supabase裡`broker_flows`當天
    已經存在的symbol集合當成進度真相：已經有紀錄的代表做過了，沒有的就是
    還沒抓。這樣不管是第一次點、還是分頁斷線後重新點，邏輯完全一樣——
    永遠只抓「今天還缺的」，天生支援斷點續傳，不需要額外的狀態管理。

    回傳 (done_set, remaining_list)：done_set是今天已經有紀錄的代號集合，
    remaining_list是pool裡還沒抓的部分，維持pool原本的順序。

    【R98修復，總指揮官反映「持倉共10檔、已抓34檔」這種矛盾數字】原本的
    查詢沒有用.in_("symbol", pool)限制範圍，等於把broker_flows今天全部
    有紀錄的代號（包含GitHub Actions排程另外抓的turnover_universe/全市場
    候選池等，跟這裡的persona持倉+雷達清單完全是兩回事）都算進done——
    remaining的判斷本身是對的（remaining = pool - done，done集合大不影響
    remaining篩選），但畫面上顯示的len(done)卻是「全站今天有紀錄的檔數」
    而不是「這個pool裡已經抓到的檔數」，才會出現done(34) > pool總數(10)
    這種矛盾畫面。改成查詢時就用.in_("symbol", pool)限定範圍，done就會
    正確是done ⊆ pool，len(done)+len(remaining)必定等於len(pool)。
    """
    if not SUPABASE_ENABLED or not pool:
        return set(), list(pool)
    today = datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d')

    def _do():
        return (SUPABASE_CONN.table("broker_flows").select("symbol")
                .eq("log_date", today).in_("symbol", list(pool)).execute())
    ok, res = _sb_safe(_do)
    done = {r['symbol'] for r in (res.data if (ok and res and getattr(res, 'data', None)) else [])}
    # 保底：萬一未來.in_篩選因故失效或版本行為不同，再用交集強制限制在pool內，
    # 確保done一定是pool的子集合，畫面數字不會再出現矛盾。
    done &= set(pool)
    remaining = [c for c in pool if c not in done]
    return done, remaining


def sb_log_broker_flows(symbol, log_date, df, top_n=15):
    """
    【R67新增】把分點CSV解析出來的每日分點進出存進Supabase，讓分點資料
    從「看完就丟」變成「會累積的歷史」。

    這是券商分點功能真正的價值所在：單獨看一天，你只知道「今天誰買最多」；
    累積幾天之後才能回答真正重要的問題——「這家分點是連續好幾天在買（真的
    在建倉），還是買完隔天就倒貨（隔日沖）」。籌碼K線的招牌功能就是這個，
    而這個用免費的證交所CSV+自己累積就能做到，不需要FinMind的付費分點API
    （已查證FinMind的TaiwanStockTradingDailyReport是sponsor會員限定）。

    只存前top_n名買超+前top_n名賣超的分點——一份買賣日報表動輒上百家分點，
    全存會讓資料表迅速膨脹，而尾巴那些買賣各幾張的分點對判斷完全沒有意義。

    回傳成功寫入的筆數；Supabase未連線或寫入失敗回傳0（不拋例外，
    不影響畫面上已經算好的當日分析）。
    """
    if df is None or df.empty or not SUPABASE_ENABLED:
        return 0
    try:
        g = df.groupby('券商').agg(買進=('買進股數', 'sum'), 賣出=('賣出股數', 'sum'))
        g['買超股數'] = g['買進'] - g['賣出']
        g = g.sort_values('買超股數', ascending=False)
        _picked = pd.concat([g.head(top_n), g.tail(top_n)])
        _picked = _picked[~_picked.index.duplicated(keep='first')]
        rows = [{
            'symbol': str(symbol), 'log_date': str(log_date),
            'broker_name': str(idx),
            'buy_shares': int(r['買進']), 'sell_shares': int(r['賣出']),
            'net_shares': int(r['買超股數']),
        } for idx, r in _picked.iterrows()]
        if not rows:
            return 0

        def _do():
            return SUPABASE_CONN.table("broker_flows").upsert(
                rows, on_conflict="symbol,log_date,broker_name").execute()
        ok, _ = _sb_safe(_do)
        return len(rows) if ok else 0
    except Exception:
        return 0


@st.cache_data(ttl=300, show_spinner=False)
def get_broker_data_maturity(symbol):
    """
    【R95續26新增】分點成熟度標示——總指揮官先前提出的疑慮：分點資料只能
    往後累積、沒有歷史回補，剛開始關注的股票資料天數不足，拿來判斷連續買超
    /隔日沖的趨勢容易失真。但畫面上原本完全沒有標示「這檔的分點資料到底
    累積了幾天」，使用者沒辦法自己判斷這次的分點判讀可不可信。

    這裡查這檔股票在broker_flows裡有幾個「不同的log_date」（不是幾家分點，
    是累積了幾個交易日），回傳(天數, 是否足夠成熟)。門檻抓10個交易日——
    這是一個合理但主觀的起始值，可以之後再調整，不是精算出來的門檻。

    【R98續108新增】原本這個函式完全沒有快取保護，而它所在的「資料校正／
    單檔同步／分點分析／人工覆寫」展開區在R98續104被改成預設展開
    (expanded=True，為了解決「太隱蔽」的問題)——兩者疊加的結果是：只要
    使用者正在看某一檔完整戰卡，「頁面上任何互動」都會觸發整支script
    重新執行，這裡就會被無條件重新查一次Supabase，即使那次互動明明跟
    這檔股票、跟分點資料完全無關。加上5分鐘快取(broker_flows本來就是
    排程每20分鐘批次更新，5分鐘內看到的資料保證是新鮮的)，直接消除
    這個不必要的重複查詢——這是「持倉速覽編輯還是卡30秒」這個持續回報
    的效能問題，經過完整追查後找到的另一個真正根因。
    """
    if not SUPABASE_ENABLED:
        return 0, False

    def _do():
        return SUPABASE_CONN.table("broker_flows").select("log_date").eq("symbol", symbol).execute()
    ok, res = _sb_safe(_do)
    if not ok or not res or not getattr(res, 'data', None):
        return 0, False
    _days = len({r['log_date'] for r in res.data if r.get('log_date')})
    return _days, _days >= 10


def sb_log_big_holder_weekly(ratios, week_date, small_ratios=None):
    """
    【R69新增，R90補上散戶比例】存進Supabase big_holder_weekly表，累積成
    歷史，才能算趨勢。一次CSV通常涵蓋全市場1000+檔，全存沒問題（一週一筆，
    資料量遠比分點CSV小很多）。回傳成功寫入筆數；Supabase未連線或失敗
    回傳0，不拋例外。

    【R90新增】small_ratios：選填，散戶（十張以下）比例的dict，格式跟
    ratios一樣。不傳就只存大戶比例（向下相容既有呼叫端，例如手動快速
    回補單一數字時通常只有大戶那一個數字）。
    """
    if not ratios or not SUPABASE_ENABLED:
        return 0
    try:
        small_ratios = small_ratios or {}
        rows = [{'symbol': s, 'week_date': str(week_date), 'ratio_pct': r,
                'small_holder_pct': small_ratios.get(s)}
                for s, r in ratios.items()]

        def _do():
            return SUPABASE_CONN.table("big_holder_weekly").upsert(
                rows, on_conflict="symbol,week_date").execute()
        ok, _ = _sb_safe(_do)
        return len(rows) if ok else 0
    except Exception:
        return 0


@st.cache_data(ttl=3600, show_spinner=False)
def get_latest_big_holder_ratio(symbol):
    """
    【R85新增】直接查big_holder_weekly最新一筆——這是解決「戰卡千張大戶顯示
    官方未公佈，但玩股網明明看得到」這個混淆的正解。

    查證後發現戰卡上「千張大戶」那行其實疊了兩個完全不同的資料來源：
    ①舊的FinMind欄位(TaiwanStockHoldingSharesPer)，這是最一開始查證過的
    付費限定資料集，永遠會是「官方未公佈」，跟後來做的TDCC自動化完全
    無關；②新的TDCC趨勢徽章，需要累積滿3週才顯示判讀。兩者疊在同一行，
    讓人以為整個功能沒用，其實是舊欄位天生卡死、新欄位還在累積。

    這個函式直接給「最新一週的實際比例數字」，不用等3週累積趨勢才有東西
    可看——只要排程跑過一次，馬上就有真實數字可以顯示，用這個取代永遠
    卡住的FinMind欄位。

    【R90新增】順便回傳散戶（十張以下）比例——同一筆weekly資料本來就有
    這個欄位（R90新增small_holder_pct），不用另外查一次。

    回傳 (ratio_pct, week_date, small_holder_pct)，任一筆缺資料時對應位置
    是None。
    """
    if not SUPABASE_ENABLED:
        # 【R95修復】原本這裡回傳2個值(None, None)，但呼叫端一律用
        # _bh_ratio_result[0]/[1]/[2]三個索引解讀（見render_stock_card_ui），
        # Supabase沒連線時會直接IndexError、把整張卡片的渲染中斷掉。
        return None, None, None

    def _do():
        return (SUPABASE_CONN.table("big_holder_weekly").select("*")
                .eq("symbol", str(symbol)).order("week_date", desc=True).limit(1).execute())
    ok, res = _sb_safe(_do)
    rows = res.data if (ok and res is not None and getattr(res, "data", None)) else []
    if not rows:
        return None, None, None
    _small = rows[0].get('small_holder_pct')
    return (float(rows[0]['ratio_pct']), rows[0]['week_date'],
            float(_small) if _small is not None else None)


def get_big_holder_trend(symbol, min_weeks=3):
    """
    【R69新增，R75升級為連續分數】千張大戶趨勢因子——這是舊交接文件待辦
    項目，之前卡在FinMind的千張大戶資料集是付費限定；現在改用TDCC官方CSV
    自動化，不再卡住。

    【R75】原本只有up/down/flat三態，總指揮官指出這樣看不出力道——「這週
    比例+0.05%」跟「這週+0.8%」都會被歸類成同一個「up」，但兩者的意義
    差很多。這裡加上slope_per_week：用簡單線性迴歸(x=第幾週、y=比例)算出
    「平均每週變化幾個百分點」，這是連續數字，不是三個籠統的類別，之後
    要接進評分引擎當因子輸入也比三態更有鑑別力。三態分類保留（給畫面快速
    判讀用），連續分數是額外附加，不是取代。

    回傳 (trend, weeks_count, slope_per_week)：
      trend：'up'(比例上升，籌碼往大戶集中)／'down'(比例下降，籌碼分散)／
             'flat'(變化不明顯)／None(資料不足，還沒累積到min_weeks筆)。
      weeks_count：目前累積了幾週的資料，供畫面顯示「累積中 X/N週」。
      slope_per_week：每週平均變化幾個百分點（正=集中中、負=分散中），
             資料不足時為None。

    判讀用首尾比較（不是複雜的迴歸）決定trend分類，差距要超過0.5個百分點
    才算有意義的變化——單週波動0.1~0.2%是正常雜訊，不該被講成「趨勢」。
    slope_per_week則是給想看力道細節的人用的連續數字，不受這個0.5門檻限制。
    """
    if not SUPABASE_ENABLED:
        return None, 0, None

    def _do():
        return (SUPABASE_CONN.table("big_holder_weekly").select("*")
                .eq("symbol", str(symbol)).order("week_date", desc=True).limit(20).execute())
    ok, res = _sb_safe(_do)
    rows = res.data if (ok and res is not None and getattr(res, "data", None)) else []
    if len(rows) < min_weeks:
        return None, len(rows), None
    rows = sorted(rows, key=lambda r: r['week_date'])
    ratios = [float(r['ratio_pct']) for r in rows]
    diff = ratios[-1] - ratios[0]
    if diff > 0.5:
        trend = 'up'
    elif diff < -0.5:
        trend = 'down'
    else:
        trend = 'flat'

    # 【R75新增】連續分數：簡單最小二乘法算斜率，不需要額外套件。
    n = len(ratios)
    xs = list(range(n))
    x_mean = sum(xs) / n
    y_mean = sum(ratios) / n
    _num = sum((xs[i] - x_mean) * (ratios[i] - y_mean) for i in range(n))
    _den = sum((xs[i] - x_mean) ** 2 for i in range(n))
    slope_per_week = round(_num / _den, 3) if _den > 0 else 0.0
    return trend, len(rows), slope_per_week


def sb_log_cost_calibration(symbol, our_estimate, actual_value, source_note="", broker_name=None,
                            buy_shares=None, holding_period=None, concentration_pct=None):
    """
    【V160 延伸2 校正機制】記錄一筆「我們的估計 vs 你從籌碼K線抄回來的實際值」。

    這是總指揮官提出的構想，我認為它比功能本身更有價值：它把「猜測」變成
    「有已知誤差範圍的估計」。累積夠多筆之後，就能回答「我們的主力成本估計
    平均差多少%」——如果誤差穩定在10%內就可以信任，如果忽大忽小代表這個
    估計法在某些股票上不適用，而這個資訊本身就有用。

    【V160 新增】broker_name：記錄這筆數字是哪家券商的買均價（或"三家均值"），
    讓 summarize_calibration_by_broker 能分券商統計，回答「哪家券商的買均價
    跟我們的估計比較一致」。

    【V160 R41 新增】buy_shares：這家券商當日買超張數，用來算籌碼集中度
    （前5大買超張數 / 當日總成交量）——只走「方案A」，只影響戰卡顯示，
    不進排程自動選股評分，避免400檔裡只有少數幾檔有這個資料造成分數
    不可比。holding_period：天期標記（5日/10日/20日/60日），讓歷史校正
    紀錄能區分「這家券商在哪個天期建倉的均價比較準」，之後覆盤時能看出
    例如「這家券商在20日波段的均價特別準，但5日極短線的誤差比較大」。
    兩者皆選填(None時不影響既有欄位)，向下相容既有呼叫端。

    【R66新增】concentration_pct：當次算出來的籌碼集中度(前5大買超張數/
    當日總成交量)，只存在"五家均值"那筆(source_note=='五家均值')，避免
    同一天存6筆重複值。這是舊交接文件待辦「籌碼集中度跟自己歷史比」的
    資料基礎——之前只有算完當場顯示、沒有存下來，永遠只能用寫死的5%
    門檻，因為沒有歷史數字可以比。存下來後，累積到10筆同一檔的紀錄，
    就能改用「這次比這檔股票過去的百分之幾高」取代死板的5%。
    """
    def _do():
        return SUPABASE_CONN.table("cost_calibration").insert({
            "symbol": str(symbol),
            "log_date": datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d'),
            "our_estimate": float(our_estimate),
            "actual_value": float(actual_value),
            "error_pct": round((float(our_estimate) - float(actual_value))
                               / float(actual_value) * 100, 2) if float(actual_value) else None,
            "source_note": source_note,
            "broker_name": broker_name,
            "buy_shares": float(buy_shares) if buy_shares is not None else None,
            "holding_period": holding_period,
            "concentration_pct": float(concentration_pct) if concentration_pct is not None else None,
        }).execute()
    ok, _ = _sb_safe(_do)
    return ok


def sb_log_manual_trade(symbol, entry_price, exit_price, qty, entry_date=None, side='long'):
    """
    【V160 R44 新增，V160 後續擴充做空】記錄一筆你自己手動持倉的完整交易
    （進場→出場），供風報比/MDD/資金曲線統計用。之前「從持倉移除」是直接
    刪除，沒有留下任何紀錄——這代表「你自己選股的績效」完全算不出來，
    只有系統模擬倉才有數字可看。

    這裡不影響「從持倉移除」原本的行為（沒填出場價一樣可以直接移除，這筆
    就不記錄，不強迫），只是多一個「順便記一筆」的選項。

    【觀察區轉持倉支援做空】side參數決定損益方向，直接複用
    calc_real_profit_v2（跟持倉卡片顯示用的是同一套計算，不重複寫一份
    可能算法會漂移的邏輯）。
    """
    if exit_price <= 0 or entry_price <= 0:
        return False
    pnl, roi = calc_real_profit_v2(entry_price, exit_price, qty, side=side)
    def _do():
        return SUPABASE_CONN.table("manual_trade_log").insert({
            "symbol": str(symbol), "entry_date": entry_date or datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d'),
            "exit_date": datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d'), "side": side,
            "entry_price": float(entry_price), "exit_price": float(exit_price), "qty": float(qty),
            "realized_pnl": round(pnl, 0), "realized_roi": round(roi, 2),
        }).execute()
    ok, _ = _sb_safe(_do)
    return ok


def sb_get_manual_trade_log():
    """讀取你自己手動交易的完整結算紀錄，供風報比/MDD/資金曲線用。"""
    def _do():
        return SUPABASE_CONN.table("manual_trade_log").select("*").order("exit_date").execute()
    ok, res = _sb_safe(_do)
    return res.data if (ok and res is not None and getattr(res, "data", None)) else []


def sb_get_cost_calibration(symbol=None):
    """讀取校正紀錄。symbol=None 讀全部（用來算整體平均誤差）。"""
    def _do():
        q = SUPABASE_CONN.table("cost_calibration").select("*")
        if symbol:
            q = q.eq("symbol", str(symbol))
        return q.order("log_date", desc=True).limit(500).execute()
    ok, res = _sb_safe(_do)
    return res.data if (ok and res is not None and getattr(res, "data", None)) else []


def compute_and_store_industry_pe(cards, stock_to_ind, min_members=5):
    """
    【V160 R42 新增】PE 同業中位數——只在全市場掃描時算一次，存進 Supabase，
    之後登入登出都直接讀已存的數字，不用每次重跑（總指揮官明確要求：
    「不用每次登入都要跑一次」）。

    設計取捨：這裡故意選「全市場掃描時順便算」而不是「每檔戰卡各自查一次
    同業資料」——後者要為每檔額外抓同業資料，API用量會大增、拖慢戰卡載入；
    前者反正掃描時400檔資料都已經算好在手上，分組算中位數幾乎零成本。
    代價：沒跑過全市場掃描的話，同業中位數就是空的（不會假裝有資料）。

    同產業樣本 < min_members(預設5) 時不存這個產業——樣本太少的中位數沒有
    統計意義，寧可不顯示也不要給一個看起來很專業但不可信的數字。

    cards：本次掃描算出來的戰卡 dict 清單（不分是否通過篩選條件，全部納入——
    篩選條件是「使用者想看哪些」，跟「這檔股票該不該算進同業統計」是兩件事）。
    stock_to_ind：代號→產業分類字典（來自既有的 fetch_industry_map）。
    """
    from pe_quality import problem as _pe_problem
    from collections import defaultdict
    by_ind = defaultdict(list)
    for c in cards:
        code = c.get('code', '')
        pe = None if _pe_problem(c.get('pe_quality')) else c.get('pe')   # 【R76】用較早本益比反推的不算進同業
        ind = stock_to_ind.get(code)
        if ind and pe and pe > 0:
            by_ind[ind].append(pe)

    today = datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d')
    stored = 0
    for ind, pe_list in by_ind.items():
        if len(pe_list) < min_members:
            continue
        median_pe = round(float(pd.Series(pe_list).median()), 1)

        def _do(_ind=ind, _median=median_pe, _n=len(pe_list)):
            return SUPABASE_CONN.table("industry_pe_stats").upsert({
                "industry": _ind, "median_pe": _median, "sample_count": _n,
                "updated_date": today,
            }, on_conflict="industry").execute()
        ok, _ = _sb_safe(_do)
        if ok:
            stored += 1
    return stored


@st.cache_data(ttl=3600, show_spinner=False)
def get_industry_pe_stats():
    """
    讀取已存的同業PE中位數（不重新計算，只讀 Supabase）。回傳
    {industry: {median_pe, sample_count, updated_date}}。抓不到時回空字典，
    呼叫端會誠實地不顯示同業比較，不編造數字。快取1小時——這個數字變動
    很慢（要跑過一次新的全市場掃描才會變），不需要每次都重新查。
    """
    def _do():
        return SUPABASE_CONN.table("industry_pe_stats").select("*").execute()
    ok, res = _sb_safe(_do)
    if not (ok and res is not None and getattr(res, "data", None)):
        return {}
    return {row["industry"]: {"median_pe": row["median_pe"], "sample_count": row["sample_count"],
                              "updated_date": row.get("updated_date", "")}
            for row in res.data}


def compute_and_store_industry_revenue(cards, stock_to_ind, min_members=5):
    """
    【V160 新增：雙引擎族群透視】產業營收YoY「平均數 vs 中位數」統計——
    只在全市場掃描時算一次，存進 Supabase，之後族群輪動熱力圖直接讀現成
    數字，不用每次點開熱力圖都額外打上百次 FinMind API。跟 R42 的PE同業
    中位數用同一套設計（compute_and_store_industry_pe），這裡是同樣模式
    套用到營收YoY，多算一個「平均數」是因為這次要拿平均vs中位數互相對照，
    戳破「少數飆股拉動整個族群、其實過半數公司沒成長」這種假族群起漲。

    平均數(yoy_mean)代表極端爆發力——少數飆股會把它拉得很高。
    中位數(yoy_median)代表產業普及率——不受極端值影響，反映「過半數公司」
    的真實狀況。兩者一起看，才看得出「族群普遍成長」跟「少數龍頭硬拉」的差別。

    同產業樣本 < min_members(預設5) 時不存——樣本太少的平均/中位數沒有
    統計意義，理由跟PE同業中位數一致，這裡沿用同一個門檻不另外發明一個。
    """
    from collections import defaultdict
    by_ind = defaultdict(list)
    for c in cards:
        code = c.get('code', '')
        yoy = c.get('rev_yoy')
        ind = stock_to_ind.get(code)
        if ind and yoy is not None:
            by_ind[ind].append(float(yoy))

    today = datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d')
    stored = 0
    for ind, yoy_list in by_ind.items():
        if len(yoy_list) < min_members:
            continue
        s = pd.Series(yoy_list)
        yoy_mean = round(float(s.mean()), 1)
        yoy_median = round(float(s.median()), 1)

        def _do(_ind=ind, _mean=yoy_mean, _median=yoy_median, _n=len(yoy_list)):
            return SUPABASE_CONN.table("industry_revenue_stats").upsert({
                "industry": _ind, "yoy_mean": _mean, "yoy_median": _median,
                "sample_count": _n, "updated_date": today,
            }, on_conflict="industry").execute()
        ok, _ = _sb_safe(_do)
        if ok:
            stored += 1
    return stored


@st.cache_data(ttl=3600, show_spinner=False)
def get_industry_revenue_stats():
    """
    讀取已存的產業營收YoY平均/中位數統計（不重新計算，只讀 Supabase）。
    回傳 {industry: {yoy_mean, yoy_median, sample_count, updated_date}}。
    抓不到時回空字典，呼叫端誠實地不顯示營收欄，不編造數字。
    """
    def _do():
        return SUPABASE_CONN.table("industry_revenue_stats").select("*").execute()
    ok, res = _sb_safe(_do)
    if not (ok and res is not None and getattr(res, "data", None)):
        return {}
    return {row["industry"]: {"yoy_mean": row["yoy_mean"], "yoy_median": row["yoy_median"],
                              "sample_count": row["sample_count"], "updated_date": row.get("updated_date", "")}
            for row in res.data}


def get_symbol_performance(symbol):
    """
    【V160 新增】單檔績效查詢：這檔股票在系統模擬倉裡的所有進出紀錄與累計成績。

    總指揮官回報：績效表只有多空總計，看不到「某一檔到底幫我賺多少賠多少」。
    回傳 (已結算列表, 持倉中列表, 統計dict)。抓不到就回空，不編造數字。
    """
    def _do():
        return (SUPABASE_CONN.table("system_portfolio").select("*")
                .eq("symbol", str(symbol).strip()).execute())
    ok, res = _sb_safe(_do)
    rows = res.data if (ok and res is not None and getattr(res, "data", None)) else []
    import ledger_stats as _ls
    closed = _ls.performance_rows(rows)   # 【R71】影子單、假單不計入單檔績效
    holding = [r for r in rows if r.get('status') in ('holding', 'pending')]
    v = _ls.net_view(closed)   # 【R72】主欄一律扣成本；帳面值只供對帳
    stats = {
        'closed_count': len(closed),
        'holding_count': len(holding),
        'covered_count': v['涵蓋筆數'],
        'missing_note': v['缺漏'],
        'win_rate': None if v['勝率%'] is None else round(v['勝率%'], 1),
        'total_pnl': v['損益'],
        'avg_roi': v['平均報酬%'],
        'book_pnl': v['帳面損益'],
    }
    return closed, holding, stats


def safe_upsert_big_holder(code, date_str, percent_value):
    if not _full_read_access():
        _note_viewer_block("local_sqlite", "safe_upsert_big_holder")
        return False
    is_valid = (percent_value is not None and percent_value != ''
                and isinstance(percent_value, (int, float)) and percent_value > 0.0)
    if not is_valid:
        return False
    local_ok = False
    with DB_LOCK:
        try:
            SQLITE_CONN.execute("""
                INSERT INTO big_holder_history (code, date, percent) VALUES (?, ?, ?)
                ON CONFLICT(code, date) DO UPDATE SET percent = excluded.percent
            """, (code, date_str, percent_value))
            SQLITE_CONN.commit()
            local_ok = True
        except Exception:
            local_ok = False
    # 【V160 雙寫】雲端寫失敗不影響本機結果（盡力而為，不阻斷主流程）
    sb_upsert_big_holder(code, date_str, percent_value)
    return local_ok


_BOOT_SYNC_META = {"last_full_ts": 0.0, "last_mode": None}
_BOOT_FULL_REFRESH_SECONDS = 24 * 3600   # 增量模式下，至少每 24 小時完整重抓一次（吸收歷史列的補登，例如融資）
_BOOT_INC_OVERLAP_DAYS = {"inst": 7, "bh": 14}   # 增量時往前多抓的天數（週資料用 14 天）
_BOOT_COVER_TOLERANCE_DAYS = 7   # 本機最早日期容許比 cutoff 晚幾天（週末/連假），超過視為未涵蓋整個視窗


def _boot_incremental_plan(cutoff):
    """回傳 (inst_since, bh_since)；None 代表該表要走全量。
    增量條件（全部成立才增量，否則全量）：本程序在 24 小時內完成過「兩表皆完整」的全量同步；本機該表有資料、
    最新日期 >= cutoff、最早日期不晚於 cutoff+容許天數（確認本機已涵蓋整個視窗，沒有缺頭）。
    since = max(cutoff, 本機最新日期 - 重疊天數)；任何例外都回全量。"""
    try:
        if (time.time() - _BOOT_SYNC_META.get("last_full_ts", 0.0)) > _BOOT_FULL_REFRESH_SECONDS:
            return None, None
        with DB_LOCK:
            _i = SQLITE_CONN.execute("SELECT MIN(date), MAX(date) FROM inst_holding WHERE date >= ?", (cutoff,)).fetchone()
            _b = SQLITE_CONN.execute("SELECT MIN(date), MAX(date) FROM big_holder_history WHERE date >= ?", (cutoff,)).fetchone()
        _tol = (datetime.strptime(cutoff, '%Y-%m-%d') + timedelta(days=_BOOT_COVER_TOLERANCE_DAYS)).strftime('%Y-%m-%d')

        def _since(mm, overlap):
            mn, mx = (mm or (None, None))
            if not mn or not mx or len(str(mx)) < 10 or str(mn)[:10] > _tol:
                return None
            _s = (datetime.strptime(str(mx)[:10], '%Y-%m-%d') - timedelta(days=overlap)).strftime('%Y-%m-%d')
            return max(cutoff, _s)
        return _since(_i, _BOOT_INC_OVERLAP_DAYS["inst"]), _since(_b, _BOOT_INC_OVERLAP_DAYS["bh"])
    except Exception:
        return None, None


def sync_from_supabase_on_boot(days_back=None, progress_cb=None, incremental=True):
    """
    App 開機時呼叫一次：把 Supabase 上最近 days_back 天的籌碼 + 大戶資料，
    回填本機 SQLite。這樣就算 Streamlit Cloud 容器把本機 DB 清空，開機一次就補回。
    只在 Supabase 啟用時執行；未啟用直接跳過（純本機模式）。
    回傳補回的筆數 (inst_rows, bh_rows)，失敗回 (0, 0)。

    【V160】days_back 改為可從 system_config 調整（側邊欄「⚙️開機回填天數設定」），
    預設仍是45天。總指揮官若覺得每次重開容器等太久，可以縮小這個天數換取更快登入——
    這只影響「本機讀取快取」的涵蓋範圍，Supabase 雲端的完整歷史不受影響，
    之後要看更久的資料，個股同步/查詢仍會即時從雲端補齊。

    【V160】progress_cb：可選的進度回報函式，簽名 progress_cb(pct, label)，
    pct 是 0.0~1.0。總指揮官要求把 spinner 換成百分比進度條，這是資料來源。
    沒傳就完全不影響原本行為（純本機模式或排程呼叫時就不需要）。

    【2026-11-15】incremental=True（預設）：同程序內已完整全量同步過、且本機涵蓋整個視窗時，只抓上次同步後
    的新資料；incremental=False 強制全量。回傳筆數為「本次實際寫入筆數」。
    """
    def _report(pct, label):
        if progress_cb:
            try:
                progress_cb(pct, label)
            except Exception:
                pass   # 進度回報失敗不該影響實際同步
    if days_back is None:
        try:
            days_back = int(float(sb_get_config('boot_refill_days', '45')))
        except (TypeError, ValueError):
            days_back = 45
    if not SUPABASE_ENABLED or SUPABASE_CONN is None:
        return 0, 0
    cutoff = (datetime.now(TAIPEI_TZ) - timedelta(days=days_back)).strftime('%Y-%m-%d')
    inst_rows = bh_rows = 0
    _report(0.05, "連線雲端中")
    # 【2026-11-15 開機增量】本機已有完整涵蓋視窗的資料時，只向雲端抓「上次同步之後」的新資料（含重疊回看天數
    # 以吸收補登/修正）；條件不滿足或增量失敗一律回退全量，語意與原本相同。每 24 小時至少完整跑一次。
    _inc_inst = _inc_bh = None
    if incremental:
        _inc_inst, _inc_bh = _boot_incremental_plan(cutoff)
    _inst_since = _inc_inst or cutoff
    _bh_since = _inc_bh or cutoff

    # 【V160修復】用分頁撈取45天內全部籌碼。
    # 【R95續7】max_seconds=20——開機同步是使用者等待的關鍵路徑，寧可提早
    # 結束、資料撈不完整(下次會補)，也不要卡好幾分鐘。
    # 【2026-11-15 開機效能】籌碼(inst_holding)與大戶(big_holder_weekly)是兩張互不相依的表，
    # 原本依序各撈一遍，開機耗時 = 兩段加總。改成並行送出（仍走 _sb_safe 執行緒池，每頁 15 秒逾時防護不變）；
    # 兩段都 .result() 收齊後，才依原本順序寫入本機 SQLite。撈取範圍、分頁迴圈、max_seconds 上限、
    # 失敗語意與寫入路徑(DB_LOCK)全部與原本相同，不減少同步的資料範圍。
    _report(0.15, "下載籌碼與大戶資料中")
    _inst_stats, _bh_stats = {}, {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as _boot_fetch_ex:
        _inst_fut = _boot_fetch_ex.submit(_sb_fetch_all, "inst_holding", gte_col="date", gte_val=_inst_since,
                                          max_seconds=20, stats=_inst_stats)
        _bh_fut = _boot_fetch_ex.submit(_sb_fetch_all, "big_holder_weekly", gte_col="week_date", gte_val=_bh_since,
                                        max_seconds=15, stats=_bh_stats)
        inst_data = _inst_fut.result()
        bh_data_raw = _bh_fut.result()
    # 增量撈取若不完整（失敗/逾時）→ 該表回退成全量重撈，不留下「以為有同步、其實缺一段」的資料
    if _inc_inst and not _inst_stats.get("complete"):
        print(f"[Supabase 開機同步] inst_holding 增量(自{_inst_since})不完整，回退全量(自{cutoff})")
        _inst_stats = {}
        inst_data = _sb_fetch_all("inst_holding", gte_col="date", gte_val=cutoff, max_seconds=20, stats=_inst_stats)
        _inc_inst = None
    if _inc_bh and not _bh_stats.get("complete"):
        print(f"[Supabase 開機同步] big_holder_weekly 增量(自{_bh_since})不完整，回退全量(自{cutoff})")
        _bh_stats = {}
        bh_data_raw = _sb_fetch_all("big_holder_weekly", gte_col="week_date", gte_val=cutoff, max_seconds=15, stats=_bh_stats)
        _inc_bh = None
    # 只有「兩表都是完整全量撈取」才刷新全量時間戳，之後 24 小時內才允許增量
    if not _inc_inst and not _inc_bh and _inst_stats.get("complete") and _bh_stats.get("complete"):
        _BOOT_SYNC_META["last_full_ts"] = time.time()
    _BOOT_SYNC_META["last_mode"] = ("incremental" if (_inc_inst and _inc_bh) else
                                    "mixed" if (_inc_inst or _inc_bh) else "full")
    _report(0.45, f"寫入籌碼資料（{len(inst_data):,} 筆）")
    if inst_data:
        try:
            # 【V160效能修復】改用executemany()批次寫入取代逐列execute()，減少
            # Python層呼叫次數，數十倍加速。
            # 【R95修復】margin預設值改成None，維持Supabase上NULL的語意。
            _rows_tuples = [
                (r.get("date"), r.get("symbol"), r.get("foreign_buy", 0), r.get("trust_buy", 0),
                 r.get("dealer_buy", 0), r.get("margin", None), r.get("big_holder", 0),
                 r.get("big_holder_date", ""))
                for r in inst_data
            ]
            with DB_LOCK:
                # 【R95續7修復】原本ON CONFLICT無條件覆蓋margin，Supabase
                # NULL時會把本機真實數字洗成NULL。改用COALESCE，NULL時保留
                # 本機原值，只有Supabase真的有數字才覆蓋。
                SQLITE_CONN.executemany('''
                    INSERT INTO inst_holding (date, symbol, foreign_buy, trust_buy, dealer_buy, margin, big_holder, big_holder_date)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(date, symbol) DO UPDATE SET
                        foreign_buy=excluded.foreign_buy, trust_buy=excluded.trust_buy,
                        dealer_buy=excluded.dealer_buy,
                        margin=COALESCE(excluded.margin, inst_holding.margin)
                ''', _rows_tuples)
                SQLITE_CONN.commit()
            inst_rows = len(inst_data)
        except Exception as e:
            print(f"[Supabase 開機同步] 回填 inst_holding 失敗: {e}")

    _report(0.70, "整理大戶資料中")
    # 【R98續R6修正，2026-09-13 查明大戶管線分岔】原本讀 big_holder_history，
    # 但排程 stage_big_holder 早已改寫進 big_holder_weekly(symbol/week_date/
    # ratio_pct)，big_holder_history 這張表沒人再更新、卡在07-17——導致速覽/
    # 持倉卡片的大戶欄位(get_latest_big_holder/get_big_holder_batch，讀本機
    # 這張表)是過期兩個月的資料，跟完整戰卡(直接讀big_holder_weekly)矛盾。
    # 改成讀新表、映射欄位名後一樣寫進本機 big_holder_history，消費端(讀本機
    # 的函式)完全不用改，繼續享有「讀本機不打網路」的速度。
    bh_data = [{"code": r.get("symbol"), "date": str(r.get("week_date") or ""),
                "percent": r.get("ratio_pct")} for r in bh_data_raw]
    _report(0.85, f"寫入大戶資料（{len(bh_data):,} 筆）")
    if bh_data:
        try:
            # 同樣改用 executemany，過濾邏輯（percent>0）先在 Python list 端做完
            _bh_tuples = [(r.get("code"), r.get("date"), r.get("percent"))
                         for r in bh_data if r.get("percent") and r.get("percent") > 0]
            if _bh_tuples:
                with DB_LOCK:
                    SQLITE_CONN.executemany('''
                        INSERT INTO big_holder_history (code, date, percent) VALUES (?, ?, ?)
                        ON CONFLICT(code, date) DO UPDATE SET percent=excluded.percent
                    ''', _bh_tuples)
                    SQLITE_CONN.commit()
            bh_rows = len(bh_data)
        except Exception as e:
            print(f"[Supabase 開機同步] 回填 big_holder_history(來源big_holder_weekly) 失敗: {e}")

    return inst_rows, bh_rows


def log_perf(metric, ms, n_items=None, detail=None):
    """
    【R98續R6】把執行期效能計時寫進 Supabase perf_log，供離線分析登入/速覽/
    報價速度(總指揮官要求:讓Claude能直接讀實測數據,不用截圖)。純診斷、
    fail-safe:任何失敗只印一行、絕不影響畫面。單筆 insert，overhead 極小。

    【R98續R6補強，2026-09-13 真實重啟驗證後發現】boot_sync 那筆計時曾在容器
    冷啟動剛醒來、網路堆疊還不穩定(當時log同時出現SSLError/BrokenPipeError)
    的瞬間悄悄寫入失敗——不影響boot_sync本體(它自己的抓取有獨立容錯)，只是
    讓這筆「耗時多少」的紀錄遺失、總指揮官反映調查時查無此筆。加一次輕量重試
    (短延遲0.5秒)來撐過這種瞬斷，仍然完全fail-safe：兩次都失敗就放棄、只印
    一行，絕不拋例外影響主流程。
    """
    if not SUPABASE_ENABLED or SUPABASE_CONN is None:
        return
    _payload = {
        "metric": str(metric)[:60],
        "ms": round(float(ms), 1) if ms is not None else None,
        "n_items": int(n_items) if n_items is not None else None,
        "detail": (str(detail)[:300] if detail is not None else None),
    }
    # 【2026-10-05 效能優化(稽核 5.3 遙測批次)】原本每筆各打一次 Supabase（約 20 分鐘 155 次、且在畫面渲染途中同步等待）。
    # 改成：先進記憶體緩衝，累積 ≥8 筆或距上次寫入 ≥90 秒才「背景執行緒」一次批次寫入；
    # 緩衝只在這個容器內，容器重啟最多遺失幾筆診斷紀錄（純診斷資料，可接受）。
    with _PERF_BUF_LOCK:
        _PERF_BUF.append(_payload)
        _due = len(_PERF_BUF) >= _PERF_BATCH_N or (time.time() - _PERF_LAST_FLUSH[0]) >= _PERF_BATCH_SECONDS
        if not _due:
            return
        _rows = list(_PERF_BUF)
        _PERF_BUF.clear()
        _PERF_LAST_FLUSH[0] = time.time()
    threading.Thread(target=_flush_perf_rows, args=(_rows,), daemon=True, name="perf_flush").start()


class BlockTimer:
    """【2026-11-15 速覽 7 秒尾端分區塊計時】純計時、不改任何行為。依序呼叫 mark("區塊名")，
    記下「距上一個 mark（或建立時）」的耗時；同名區塊會累加。detail() 輸出 'a=12,b=345' 形式的字串，
    塞進 perf_log.detail（上限 300 字）供離線分析。任何方法都不拋例外。"""

    def __init__(self):
        self._last = time.perf_counter()
        self._t0 = self._last
        self.blocks = {}   # 保持插入順序

    def mark(self, name):
        try:
            _now = time.perf_counter()
            self.blocks[name] = self.blocks.get(name, 0.0) + (_now - self._last) * 1000.0
            self._last = _now
        except Exception:
            pass

    def total_ms(self):
        return (time.perf_counter() - self._t0) * 1000.0

    def detail(self, limit=290):
        try:
            _s = ",".join(f"{k}={v:.0f}" for k, v in self.blocks.items())
            return _s if len(_s) <= limit else _s[:limit]
        except Exception:
            return ""


_PERF_BUF = []
_PERF_BUF_LOCK = threading.Lock()
_PERF_LAST_FLUSH = [time.time()]
_PERF_BATCH_N = 8
_PERF_BATCH_SECONDS = 90


def _flush_perf_rows(rows):
    """批次寫入 perf_log（一次 insert 多筆）。失敗重試 1 次後放棄，絕不拋例外。"""
    for _attempt in (1, 2):
        try:
            SUPABASE_CONN.table("perf_log").insert(rows).execute()
            return
        except Exception as e:
            if _attempt == 2:
                print(f"[perf_log] 批次寫入失敗(重試1次後放棄，不影響畫面)：{type(e).__name__}: {e}")
            else:
                time.sleep(0.5)


def load_warcard_quickview_cache(codes, trade_date):
    """
    【R98續R4】戰卡速覽「讀取型」持久化快取——載入時先讀。回傳
    {code: card_dict}，只含今天(trade_date)已算好、且成功還原+驗證通過的檔。
    session_state 逐檔快取在容器回收後會消失，這裡從 Supabase warcard_cache
    把今天已算好的卡片讀回來，命中的就不用重算(省掉冷啟動那16秒重算)。

    純加速器、絕不阻斷：受 system_config.warcard_cache_enabled 控制(非true
    直接回空 dict=不啟用)；任何一步失敗都回目前收集到的(通常是空)，呼叫端照常
    即時重算 miss 的部分。payload 是 json.dumps(allow_nan=True) 的文字，
    json.loads 還原後數字(含NaN)無損、型別不漂移。還原後驗證是 dict 且含
    'signal_text' 核心鍵才採用，否則視為無效不用(退回重算)，避免壞資料上畫面。
    """
    if not codes or not SUPABASE_ENABLED or SUPABASE_CONN is None:
        return {}
    try:
        if str(sb_get_config('warcard_cache_enabled', 'true')).strip().lower() != 'true':
            return {}
    except Exception:
        return {}
    out = {}
    try:
        res = (SUPABASE_CONN.table("warcard_cache")
               .select("symbol,payload")
               .eq("trade_date", trade_date)
               .eq("is_full", False)
               .in_("symbol", list(codes))
               .execute())
        for row in (res.data or []):
            try:
                card = json.loads(row['payload'])
                if isinstance(card, dict) and card.get('signal_text') is not None:
                    # 【R66】共享快取不含任何人的釘選標籤；顯示時套用目前身分自己的
                    card['blood_line'] = st.session_state.get('pinned_stocks', {}).get(row['symbol'], NEUTRAL_PIN_LABEL)
                    out[row['symbol']] = card
            except Exception:
                continue   # 單筆還原失敗只跳過該檔、改重算，不影響其他檔
    except Exception as e:
        print(f"[戰卡快取-讀取] 失敗(退回即時計算)：{type(e).__name__}: {e}")
        return out
    if out:
        print(f"[戰卡快取-讀取] 命中 {len(out)}/{len(codes)} 檔(跨session/冷啟動免重算)")
    return out


def save_warcard_quickview_cache(cards_map, trade_date):
    """
    【R98續R4】戰卡速覽 write-through 寫入——算完把新算好的卡片寫回 Supabase，
    供下次冷啟動/跨session 直接讀。這裡刻意在 attach_live_quotes 之前呼叫，存的
    是「訊號計算」的穩定部分(日K/評分/估值，一天變一次)，不含即時報價——即時
    報價每次載入都由 attach_live_quotes 重新疊加，不會被快取鎖成舊價。

    純加速器：受 warcard_cache_enabled 控制；payload 用 json.dumps(allow_nan=
    True, default=str) 讓數字(含NaN)無損、非JSON型別(如Timestamp)退回字串不噴錯；
    任何失敗只印診斷、不影響畫面。
    """
    if not cards_map or not SUPABASE_ENABLED or SUPABASE_CONN is None:
        return
    try:
        if str(sb_get_config('warcard_cache_enabled', 'true')).strip().lower() != 'true':
            return
    except Exception:
        return
    try:
        _now_iso = datetime.now(TAIPEI_TZ).isoformat()
        rows = []
        for _sym, _card in cards_map.items():
            if not isinstance(_card, dict):
                continue
            try:
                _payload = json.dumps({**_card, "blood_line": NEUTRAL_PIN_LABEL}, allow_nan=True, default=str,
                                      ensure_ascii=False)
            except (TypeError, ValueError):
                continue   # 這檔序列化不了就跳過，不寫、不影響其他檔
            rows.append({"symbol": _sym, "trade_date": trade_date, "is_full": False,
                         "payload": _payload, "computed_at": _now_iso})
        if rows:
            SUPABASE_CONN.table("warcard_cache").upsert(
                rows, on_conflict="symbol,trade_date,is_full").execute()
    except Exception as e:
        print(f"[戰卡快取-寫入] 失敗(不影響畫面)：{type(e).__name__}: {e}")


def get_intel_accuracy_summary(custom_days=None, progress_callback=None):
    """
    【V160 B#13】情報來源準確度彙總：依「來源」分組，算 3/10/20 日（+自訂天數）平均報酬與勝率。
    從 Supabase intel_performance 讀所有紀錄，即時補算報酬（無未來函數）。

    【R51新增】progress_callback(done, total)——compute_forward_return每筆都要真的
    打一次yfinance，紀錄一多就不快，原本完全看不出算到第幾筆。
    """
    if not SUPABASE_ENABLED:
        return pd.DataFrame(), pd.DataFrame()
    rows = _sb_fetch_all("intel_performance")
    if not rows:
        return pd.DataFrame(), pd.DataFrame()

    windows = [3, 10, 20]
    if custom_days and custom_days not in windows:
        windows.append(custom_days)

    enriched = []
    _total = len(rows)
    for _i, r in enumerate(rows):
        sym, src, tag = r.get('symbol'), r.get('source', '未知'), r.get('tag', '')
        bp, idate = r.get('base_price'), r.get('intel_date')
        rec = {'symbol': sym, 'source': src, 'tag': tag}
        for w in windows:
            rec[f'ret_{w}'] = compute_forward_return(sym, bp, idate, w)
        enriched.append(rec)
        if progress_callback:
            progress_callback(_i + 1, _total)
    edf = pd.DataFrame(enriched)

    def _summarize(group_col):
        out = []
        for key, sub in edf.groupby(group_col):
            row = {group_col: key, '樣本數': len(sub)}
            for w in windows:
                col = f'ret_{w}'
                valid = sub[col].dropna()
                if len(valid) > 0:
                    row[f'{w}日勝率%'] = round((valid > 0).mean() * 100, 1)
                    row[f'{w}日均報酬%'] = round(valid.mean(), 2)
                else:
                    row[f'{w}日勝率%'] = None
                    row[f'{w}日均報酬%'] = None
            out.append(row)
        return pd.DataFrame(out)

    return _summarize('source'), _summarize('tag')


def list_intel_sources():
    """
    【R95新增】情報雷達回測支援用：列出intel_performance裡出現過的所有不重複
    來源(source)，供「完整濾網回測」頁籤的多選清單使用。只抓原始欄位，不觸發
    compute_forward_return的yfinance查價(那個成本留到真的按下「執行回測」才付)，
    所以這裡很便宜，可以放心在頁籤一展開就呼叫。
    """
    if not SUPABASE_ENABLED:
        return []
    rows = _sb_fetch_all("intel_performance")
    if not rows:
        return []
    return sorted({r.get('source', '未知') for r in rows if r.get('source')})


def get_manual_vs_system_pk(progress_callback=None):
    """
    【V160 B#14】手動加入 vs 系統查詢 勝率PK：從 watchlist_entry_log 讀取，
    依 source_type（manual vs 查X）分兩組，算「加入日到今天」的報酬率與勝率。

    【R51新增】progress_callback(done, total)——每筆都要真的打一次yfinance。
    """
    if not SUPABASE_ENABLED:
        return pd.DataFrame()
    rows = _sb_fetch_all("watchlist_entry_log")
    if not rows:
        return pd.DataFrame()

    manual_rets, system_rets = [], []
    _total = len(rows)
    for _i, r in enumerate(rows):
        sym, stype, edate, eprice = r.get('symbol'), r.get('source_type', ''), r.get('entry_date'), r.get('entry_price')
        try:
            tk = _yf_ticker(f"{sym}.TW")
            hist = tk.history(period="1y", timeout=8, auto_adjust=False).dropna(subset=['Close'])  # 報酬：與實際進場價(watchlist_entry_log)比較，用實際成交價
            if hist.empty:
                tk = _yf_ticker(f"{sym}.TWO")
                hist = tk.history(period="1y", timeout=8, auto_adjust=False).dropna(subset=['Close'])  # 同上（上櫃）：實際成交價
            if hist.empty:
                continue
            # entry_price 為 0 → 從歷史補 entry_date 當天（或次一交易日）收盤
            if not eprice or eprice <= 0:
                hist_idx = hist.copy()
                hist_idx.index = hist_idx.index.strftime('%Y-%m-%d')
                after = [d for d in hist_idx.index if d >= edate]
                if not after:
                    continue
                eprice = float(hist_idx.loc[after[0], 'Close'])
            if not eprice or eprice <= 0:
                continue
            cur_price = float(hist['Close'].iloc[-1])
            ret = (cur_price - eprice) / eprice * 100
            if stype == 'manual':
                manual_rets.append(ret)
            else:
                system_rets.append(ret)
        except Exception:
            continue
        finally:
            if progress_callback:
                progress_callback(_i + 1, _total)

    def _stats(rets, label):
        if not rets:
            return {'選股方式': label, '樣本數': 0, '平均報酬%': None, '勝率%': None}
        import statistics
        return {'選股方式': label, '樣本數': len(rets),
                '平均報酬%': round(statistics.mean(rets), 2),
                '勝率%': round(sum(1 for x in rets if x > 0) / len(rets) * 100, 1)}

    return pd.DataFrame([_stats(manual_rets, '👤 手動選股'), _stats(system_rets, '🤖 系統查詢')])


def get_system_capital():
    """讀每日系統選股總額（可在網頁調整，存 system_config）。預設30萬。"""
    v = sb_get_config('system_pick_daily_capital', '300000')
    try:
        return int(float(v))
    except Exception:
        return 300000


def get_trail_config():
    """
    【V160 延伸4】ATR 移動停利設定。存 system_config，可在網頁開關與調參。

    為什麼要有這個功能：原本的出場規則B是「固定停利點」，一碰到就出場，
    這會在真正的大波段行情裡提早砍掉獲利（賺賠比被壓低）。移動停利改成
    「隨著價格往有利方向走，停損線跟著往上抬，只有回檔超過 N×ATR 才出場」，
    讓賺的單能抱久一點。

    注意：移動停利提高的是「賺賠比」，不是「勝率」——實務上它甚至可能小幅
    降低勝率（因為部分原本會碰到固定停利的單，改成回檔出場時價格較低）。
    所以做成可開關，讓總指揮官能自己A/B比較，而不是我單方面替你決定。

    回傳 dict：enabled（是否啟用）、mult（回檔幾倍ATR出場）、activate_mult（獲利幾倍ATR才啟動）。
    """
    enabled = sb_get_config('trail_stop_enabled', '0') == '1'
    try:
        mult = float(sb_get_config('trail_stop_mult', '2.0'))
    except (TypeError, ValueError):
        mult = 2.0
    try:
        act = float(sb_get_config('trail_stop_activate_mult', '1.0'))
    except (TypeError, ValueError):
        act = 1.0
    return {'enabled': enabled, 'mult': mult, 'activate_mult': act}


SECTOR_MAP_KEY = "sector_map_v1"
SECTOR_REF_KEY = "sector_winrate_ref_v1"


def _load_json_config(key):
    """讀 system_config 裡存成 JSON 字串的設定；讀不到/壞掉回 None（不拋例外）。"""
    try:
        raw = sb_get_config(key, None)
        if not raw:
            return None
        return json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return None


@st.cache_data(ttl=1800, show_spinner=False)
def get_sector_map():
    """{代號: 族群}。優先讀回測腳本(backtest_sector.py)寫入的 system_config.sector_map_v1——與回測同一份分類，
    族群勝率才對得上；讀不到才退回 FinMind 產業分類（粗分類較多，僅備援）。"""
    d = _load_json_config(SECTOR_MAP_KEY)
    m = (d or {}).get("map") or {}
    if m:
        return m
    try:
        s2i, _ = fetch_industry_map()
        return _sector.sector_map_from_flat(s2i)
    except Exception:
        return {}


@st.cache_data(ttl=1800, show_spinner=False)
def get_sector_winrate_ref():
    """族群別多空勝率回測參考表（近2年；backtest_sector.py 產生，存 system_config.sector_winrate_ref_v1）。沒有回 {}。"""
    return _load_json_config(SECTOR_REF_KEY) or {}


def render_sector_winrate_panel(by_sector, ref):
    """【10/6 新增】依族群（做多／做空分開，不混全體市場）看勝率。
    上半：模擬倉『已實現』實績依族群拆開（筆數少的族群勝率沒有參考價值，會標示）。
    下半：近 2 年回測參考（backtest_sector.py）——同族群、同方向的隨機進場基準、實盤兩條規則、與可行出場。"""
    by_sector = by_sector or {}
    with st.expander("🏷️ 依族群看勝率（做多／做空分開，不混全體市場）", expanded=False):
        rows = []
        for key, lab in (("old", None), ("bt", "🐉做多（回測規則）")):
            for r in by_sector.get(key) or []:
                if key == "bt":
                    name = lab
                else:
                    name = "🔴做多（舊評分規則）" if r["side"] == "long" else "🔵做空"
                rows.append({"方向": name, "族群": r["sector"], "筆數": r["n"], "扣成本勝率%": r["win_pct"],
                             "扣成本平均報酬%": r["avg_roi_pct"], "樣本": "⚠️太少" if r["n"] < 10 else ""})
        st.markdown("**模擬倉已實現實績（依族群）**")
        if rows:
            st.dataframe(_style_pnl_columns(pd.DataFrame(rows), ['扣成本平均報酬%']), width="stretch", hide_index=True)
            st.caption("模擬倉只有約一個月、單一盤勢；每個族群多半只有個位數筆數，「⚠️太少」者勝率不具參考價值。"
                       "要看較可靠的族群勝率，請看下方「近 2 年回測參考」。")
        else:
            st.caption("目前沒有已實現交易可依族群統計。")
        st.markdown("**近 2 年回測參考（同族群）**")
        st.caption("📌 實盤『族群閘門』自 10/7 起改用**近 5 年**版（regime_policy_ref_v1，樣本內外各自達標才放行）；此表保留近 2 年版供對照，兩者不一致時以 5 年版為準。")
        if not ref:
            st.info("尚未產生族群回測參考表（Actions →「手動-族群別多空勝率回測」跑完且勾選寫入後才會出現）。")
            return
        ctx = ref.get("market_context") or {}
        win = ref.get("window") or {}
        st.caption(f"評估窗 {win.get('eval_start')} ～ {win.get('end')}；樣本內／外切點 {win.get('split')}；"
                   f"全市場等權重漲幅：樣本內 {ctx.get('eqw_IS_pct')}%／樣本外 {ctx.get('eqw_OOS_pct')}%（偏多頭，做多勝率會被盤勢墊高、做空天生吃虧）。"
                   f"勝率與期望已扣成本（做多 {((ref.get('cost') or {}).get('long'))}%／做空 {((ref.get('cost') or {}).get('short'))}%）。")
        side_pick = st.radio("方向", ["🔴 做多", "🔵 做空"], horizontal=True, key="sector_ref_side_pick")
        side = "long" if side_pick.startswith("🔴") else "short"
        t1, t2 = _sector.ref_rows(ref, side)
        if not t1:
            st.caption("這個方向沒有回測資料。")
            return
        st.markdown(f"表1：隨機進場（只看族群自身趨勢，出場＝{ref.get('live_exit')}）與實盤兩條規則；閘門✅＝樣本內外勝率皆>50%且期望皆>0")
        st.dataframe(_style_pnl_columns(pd.DataFrame(t1), ['內_期望%', '外_期望%']), width="stretch", hide_index=True)
        if t2:
            st.markdown("表2：樣本內外『勝率都>50% 且期望都>0』的出場組合（每族群最多列前幾名）")
            st.dataframe(_style_pnl_columns(pd.DataFrame(t2), ['內_期望%', '外_期望%']), width="stretch", hide_index=True)
        else:
            st.caption("沒有任何族群×出場在樣本內外同時達到『勝率>50% 且期望>0』。")
        st.caption("⚠️ 族群×規則×出場的組合很多，純運氣也會有一些達標；是否優於純運氣請看回測報告的『虛無家族校準』。"
                   "樣本數少（尤其做空）時請勿單看勝率。")


def _net_roi_rows(rows):
    """【R72】族群統計一律用扣成本報酬；算不出扣成本值的列略過，不拿帳面值混入。回傳複本。"""
    import ledger_stats as _ls
    return [{**r, "realized_roi": v} for r, v in ((r, _ls.net_roi(r)) for r in rows or []) if v is not None]


def sector_winrate_table(rows):
    """已實現交易(list of dict：symbol/side/realized_roi)依『族群×方向』統計，回傳可直接顯示的列。失敗回空 list。"""
    try:
        out = _sector.winrate_by_sector(_net_roi_rows(rows), get_sector_map())
    except Exception as e:
        print(f"[族群勝率] 統計失敗：{type(e).__name__}: {e}")
        return []
    return [{"方向": "🔴做多" if r["side"] == "long" else "🔵做空", "族群": r["sector"], "筆數": r["n"],
             "扣成本勝率%": r["win_pct"], "扣成本平均報酬%": r["avg_roi_pct"], "樣本": "⚠️太少" if r["n"] < 10 else ""} for r in out]


def _by_sector_safe(old_closed, bt_closed):
    """已實現交易依『族群×方向』統計（不混全體市場）。任何失敗回空，不影響原本績效統計。"""
    try:
        smap = get_sector_map()
        return {'old': _sector.winrate_by_sector(_net_roi_rows(old_closed), smap),
                'bt': _sector.winrate_by_sector(_net_roi_rows(bt_closed), smap)}
    except Exception as e:
        print(f"[族群勝率] 統計失敗（不影響績效表）：{type(e).__name__}: {e}")
        return {'old': [], 'bt': []}


def get_system_portfolio_stats():
    """
    系統模擬倉績效統計。口徑集中在 ledger_stats（【R71】原本「做多（舊評分規則）」與「做空」把舊波段、當沖、
    影子單混在一起；已平倉也沒分頁，超過 1000 列會默默少算）。
    """
    import ledger_stats as _ls
    holding = sb_get_system_holdings('holding')

    def _do():
        import warroom_core as _wc_pg
        return _wc_pg.sb_fetch_all(lambda: SUPABASE_CONN.table("system_portfolio").select("*").eq("status", "closed").order("id"))
    ok, rows = _sb_safe(_do)
    parts = _ls.split(rows if ok and rows else [])
    closed, artifacts = parts["performance"], parts["artifact"]
    return {
        'closed_loaded': bool(ok),
        'artifact_count': len(artifacts),
        'artifact_long': sum(1 for r in artifacts if r.get('side') == 'long'),
        'artifact_short': sum(1 for r in artifacts if r.get('side') == 'short'),
        'shadow_count': len(parts["shadow"]),
        'invalid_count': len(parts["invalid"]),
        'buckets': {k: dict(_ls.summarize(v), 口徑=_ls.fee_label(v)) for k, v in _ls.by_bucket(closed).items()},
        'by_sector': _by_sector_safe([r for r in closed if _ls.kind(r) == 'swing'], [r for r in closed if _ls.kind(r) == 'swing_bt']),
        'holding_count': len(holding),
        'holding': holding,
        'closed': closed,   # 績效母體（不含影子單與假單），供明細與風險指標用
    }


def _smart_cached_call(cache_key, fetch_fn, recheck_interval=1800, fail_retry=120, use_shared_cache=False):
    """
    【V160】千張大戶／月營收這類資料，本質上是「有新的才會變，沒新的就固定不動」
    （營收一個月才更新一次、大戶一週才更新一次），所以快取邏輯改成：
    - 已經抓到成功值 → 這個值會被「固定保留」，之後每隔 recheck_interval（預設30分鐘）
      才去檢查一次「有沒有新資料出來」；檢查成功且真的有新值，才覆蓋舊值。
    - 如果那次檢查剛好失敗（暫時性問題）→ 繼續沿用上一次成功的舊值顯示，
      不會突然從「有數字」變回「官方未公佈」，畫面不會忽有忽無。
    - 只有「從來沒有成功過」的情況，才會顯示查詢失敗，而且會用較短的 fail_retry
      （預設2分鐘）鼓勵盡快重試，直到第一次成功為止。

    【R95續15新增use_shared_cache】記憶體沒有(容器剛重啟)時，多問一次Supabase
    共享快取——這一層只在記憶體真的沒有東西時才會問(不會每次都多打一次
    Supabase，記憶體命中的話跟原本一樣快)。只有明確傳true的呼叫端(目前是
    月營收/股利)才會用這一層，避免所有呼叫者都被迫多一次Supabase往返。
    """
    store = _get_smart_cache_store()
    now_ts = time.time()
    entry = store.get(cache_key)

    # 還沒到重新檢查的時間點 → 不管上次是成功還失敗，直接沿用，不打API
    if entry and (now_ts - entry['checked_ts']) < entry.get('recheck', recheck_interval):
        return entry['value']

    if use_shared_cache and not entry:
        _shared_value, _shared_ts = sb_get_data_cache(cache_key)
        if _shared_value is not None and _shared_ts and (now_ts - _shared_ts) < recheck_interval:
            store[cache_key] = {'value': _shared_value, 'checked_ts': _shared_ts, 'recheck': recheck_interval}
            return _shared_value

    new_value = fetch_fn()
    if _is_ok_value(new_value):
        # 查詢成功：覆蓋成新值（可能是全新資料，也可能剛好跟舊值一樣，都沒關係）
        store[cache_key] = {'value': new_value, 'checked_ts': now_ts, 'recheck': recheck_interval}
        if use_shared_cache:
            sb_set_data_cache(cache_key, new_value)
        return new_value

    # 這次查詢失敗：如果之前有成功過的舊值，繼續沿用舊值顯示，只是縮短下次重試間隔
    if entry and _is_ok_value(entry['value']):
        store[cache_key] = {'value': entry['value'], 'checked_ts': now_ts, 'recheck': fail_retry}
        return entry['value']

    # 從來沒有成功過 → 顯示這次的失敗結果，但很快就會重試
    store[cache_key] = {'value': new_value, 'checked_ts': now_ts, 'recheck': fail_retry}
    return new_value


def _get_overnight_macro_uncached():
    """
    【V160 A階段】隔夜總經 HUD：抓那斯達克、標普500、費半SOX、美元台幣、TSM/UMC ADR。
    這些是台股（尤其電子權值）的先行指標，供開盤前判斷+系統選股閘門使用。
    每個標的獨立 try + 5秒逾時，抓不到就標示、不影響其他標的、也不會拖慢整體載入。
    【V160 移除】台指期(FITX=F)已移除——Yahoo沒有可靠的免費台指期即時資料，這類期貨
    即時報價通常是券商付費API才有，長期顯示「無資料」對總指揮官沒有實質幫助，直接拿掉。
    開盤前閘門改用那斯達克/標普/費半/NQ期貨/ES期貨判斷，準確度已足夠。

    【R97續18修復，總指揮官實測：程式更新後登入頁本身要等3-4分鐘】根因：
    這裡原本是for迴圈序列查詢8檔yfinance海外指標，每檔timeout=5秒，一旦
    Yahoo Finance那端連線異常（附件log顯示大量HTTPSConnectionPool連線
    失敗，不是單純逾時，是連線層級就失敗），urllib3/requests的連線失敗
    往往比timeout設定值花更久（DNS解析/連線重試疊加），8檔全部序列跑
    下來輕易累積到1分鐘以上；而且這個HUD是登入頁本身就會顯示的內容
    （見程式檔案結構：get_market_weather_real()/get_overnight_macro()都
    在登入判斷之前的模組層級呼叫），代表**連還沒輸入密碼，都要先等這8檔
    序列查詢跑完**，不管是不是真的總指揮官本人在等。

    改成ThreadPoolExecutor平行查詢，8檔同時發送，最壞情況（8檔全部都
    真的卡滿5秒timeout）也只要5秒左右，不會因為序列疊加變成40秒以上，
    加上重試/連線層級失敗的額外開銷更是差好幾倍。
    """
    tickers = {
        '那斯達克': '^IXIC',
        '標普500': '^GSPC',
        '費城半導體': '^SOX',
        '美元台幣': 'TWD=X',
        '台積電ADR': 'TSM',
        '聯電ADR': 'UMC',
        '那斯達克期貨': 'NQ=F',    # 【V160新增】幾乎24小時交易，比昨日美股收盤更即時反映當下情緒
        '標普期貨': 'ES=F',
    }

    # 【R98續新增，總指揮官指示：最徹底解法，換成有API key的正式資料源】
    # Finnhub免費版60次/分鐘、金鑰綁帳號不受Streamlit Cloud共享IP限流影響，
    # 但免費版不支援指數代號(^IXIC/^GSPC/^SOX)本身的報價，改用高度追蹤這些
    # 指數的ETF代理（QQQ追蹤那斯達克100、SPY追蹤標普500、SOXX追蹤費半），
    # 漲跌%足夠接近可以當市場情緒判斷用，但**不是**原始指數的絕對值——
    # 這裡刻意標記is_etf_proxy=True，畫面顯示時要讓你知道這是代理不是原始
    # 指數（R62誠實顯示原則）。
    #
    # 那斯達克期貨(NQ=F)/標普期貨(ES=F)：查證後找不到Finnhub免費版有期貨
    # 報價，這兩項保留在yfinance，不強行代理——期貨的核心價值是「近24小時
    # 反映盤後情緒」，用一般股票/ETF代理會失去這個特性(一般股票只在自己
    # 交易所時段內更新)，寧可保留原本yfinance(即使偶爾被限流)也不要用會
    # 誤導的代理硬撐。
    #
    # 美元台幣：Finnhub免費版外匯端點一律403，【2026-10-16】已移除該呼叫，
    # 直接走yfinance(TWD=X)。
    _FINNHUB_SYMBOL_MAP = {
        '那斯達克': ('etf', 'QQQ'), '標普500': ('etf', 'SPY'), '費城半導體': ('etf', 'SOXX'),
        '台積電ADR': ('etf', 'TSM'), '聯電ADR': ('etf', 'UMC'),
    }
    _finnhub_token = globals().get('FINNHUB_TOKEN', '')

    def _fetch_finnhub(name):
        """回傳跟_fetch_one同樣格式的dict，或None代表這個名稱沒有Finnhub對照
        或查詢失敗（呼叫端會自動退回yfinance）。"""
        mapping = _FINNHUB_SYMBOL_MAP.get(name)
        if not mapping:
            return None
        if not _finnhub_token:
            # 【R98續2新增】token是空字串時也要留記錄，不然Supabase裡完全
            # 查不到「網頁端到底有沒有讀到token」這個關鍵資訊。
            if SUPABASE_CONN and _fh_web_log_allowed((name, "no_token")):
                try:
                    SUPABASE_CONN.table("data_source_health_log").insert({
                        "log_date": datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d"),
                        "source": "finnhub_web", "symbol": name, "ok": False, "fallback_used": True,
                        "note": f"隔夜總經HUD({name})查詢｜失敗原因：_finnhub_token為空字串"
                               f"（Streamlit Cloud的radar_secrets.finnhub_token可能沒設定，"
                               f"或設定了但這個session沒讀到）",
                    }).execute()
                except Exception as _e:
                    print(f"[隔夜總經HUD-監控] 寫入data_source_health_log失敗：{_e}")
            return None
        kind, sym = mapping
        q = fetch_finnhub_quote(sym, _finnhub_token)
        # 【R98續2新增，總指揮官指示：確認兩地(GitHub Actions/Streamlit Cloud)
        # secrets是否一致】跟排程端stage_gate()寫進同一張data_source_
        # health_log表，source標記"finnhub_web"區分是網頁端還是排程端
        # (source="finnhub")查詢的，之後可以直接從Supabase比對兩邊狀況，
        # 不用分別登入兩個平台各自確認。這裡故意不用sb.table直接寫（網頁層
        # 沒有現成的run_date/sb物件跟排程端一致的慣例），改用SUPABASE_CONN
        # 全域物件，跟系統其他網頁端寫入邏輯一致。
        if SUPABASE_CONN and _fh_web_log_allowed((name, bool(q.get("ok")))):
            try:
                SUPABASE_CONN.table("data_source_health_log").insert({
                    "log_date": datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d"),
                    "source": "finnhub_web", "symbol": sym if kind == 'etf' else f"{sym[0]}/{sym[1]}",
                    "ok": bool(q.get("ok")), "fallback_used": not bool(q.get("ok")),
                    "note": f"隔夜總經HUD({name})查詢" + (f"｜失敗原因：{q.get('error', '')}"
                                                       if not q.get("ok") else ""),
                }).execute()
            except Exception as _e:
                print(f"[隔夜總經HUD-監控] 寫入data_source_health_log失敗（不影響HUD顯示）：{_e}")
        if not q.get('ok'):
            return None
        # 【人工閱讀測試修復】data_date原本直接填「查詢當天(台北)」，週一早上看到的
        # 其實是上週五的收盤卻標成「週一 收盤」。改用Finnhub最後成交時間換算成
        # 美東交易日；外匯沒有時間戳就留空（寧可不標日期也不標錯）。
        _us_date, _us_closed = us_quote_session(q.get('t'))
        return {'value': q['c'], 'pct': round(q.get('dp', 0.0), 2),
               'pt_change': round(q.get('d', 0.0), 2), 'data_date': _us_date,
               'us_session_closed': _us_closed, 'ok': True,
               'is_etf_proxy': (kind == 'etf' and name in ('那斯達克', '標普500', '費城半導體'))}

    def _fetch_one(name_sym):
        name, sym = name_sym
        # 【R98續】Finnhub優先，成功就不用再打yfinance；失敗(含沒有對照/
        # 沒設定金鑰)才退回原本的yfinance邏輯，向下相容——FINNHUB_TOKEN
        # 沒設定時，行為完全等同這次修改之前，不會壞掉。
        _fh_result = _fetch_finnhub(name)
        if _fh_result is not None:
            return name, _fh_result
        try:
            tk = _yf_ticker(sym)
            hist = tk.history(period="5d", timeout=5, auto_adjust=False).dropna(subset=['Close'])  # 報價：海外指數/ETF 漲跌%，看盤實際價
            if len(hist) >= 2:
                cur, prev = float(hist['Close'].iloc[-1]), float(hist['Close'].iloc[-2])
                pct = (cur - prev) / prev * 100 if prev else 0.0
                pt_change = cur - prev
                data_date = hist.index[-1].strftime('%m/%d')
                return name, {'value': cur, 'pct': round(pct, 2), 'pt_change': round(pt_change, 2),
                             'data_date': data_date, 'ok': True}
            return name, {'value': 0, 'pct': 0, 'pt_change': 0, 'data_date': '', 'ok': False}
        except Exception:
            return name, {'value': 0, 'pct': 0, 'pt_change': 0, 'data_date': '', 'ok': False}

    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(tickers)) as executor:
        for name, result in executor.map(_fetch_one, tickers.items()):
            out[name] = result

    # 【R98新增，總指揮官反映：HUD在Yahoo限流時整片空白+每次重載都重打8檔
    # 浪費5秒】根因（已上網查證）：yfinance在Streamlit Cloud的共享IP上會被
    # Yahoo Finance限流（2024/11起Yahoo對免費API設每小時約360次上限，共享IP
    # 上很快撞到），這不是本系統的bug，是yfinance在雲端的普遍已知問題。這些
    # 海外指數（美股/期貨/匯率）證交所端點抓不到，只能靠yfinance，沒辦法像
    # 大盤氣象(t00)那樣換官方端點。
    #
    # 解法：套用系統既有的app_data_cache持久化快取機制（跟月營收/股利同一套
    # sb_get_data_cache/sb_set_data_cache）——
    #   1. 這次有抓到的（ok=True）→ 寫回快取當「最後成功值」
    #   2. 這次沒抓到的（ok=False，Yahoo限流）→ 用快取裡最後成功的值遞補，
    #      並標記is_carried=True + 帶上快取當時的資料日期，畫面誠實顯示「這是
    #      幾點的資料」，不是假裝即時（跟live_quote_cache的🧊沿用同一個誠實
    #      顯示原則）
    # 這樣即使Yahoo這一刻在限流，HUD也不會整片空白，會顯示最近一次成功的
    # 隔夜指數（對開盤前判斷來說，昨晚美股收盤數字本來變動就不大，遞補完全
    # 堪用）。
    _CACHE_KEY = "overnight_macro_last_good"
    _any_ok = any(v.get('ok') for v in out.values())
    if _any_ok:
        # 有任何一檔成功，把「這批成功的部分」合併進快取（不是整批覆蓋——
        # 避免這次剛好NQ=F成功但^IXIC失敗時，把快取裡上次成功的^IXIC洗掉）
        try:
            _cached, _ = sb_get_data_cache(_CACHE_KEY)
            _merged = dict(_cached) if isinstance(_cached, dict) else {}
            for _name, _v in out.items():
                if _v.get('ok'):
                    _merged[_name] = _v
            sb_set_data_cache(_CACHE_KEY, _merged)
        except Exception as _e:
            print(f"[隔夜總經-快取寫回] 失敗（不影響顯示）：{type(_e).__name__}: {_e}")
    # 對這次失敗的標的，嘗試用快取裡最後成功的值遞補
    _failed = [n for n, v in out.items() if not v.get('ok')]
    if _failed:
        try:
            _cached, _cached_ts = sb_get_data_cache(_CACHE_KEY)
            if isinstance(_cached, dict):
                for _name in _failed:
                    _fallback = _cached.get(_name)
                    if _fallback and _fallback.get('ok'):
                        _carried = dict(_fallback)
                        _carried['is_carried'] = True   # 供HUD顯示這是遞補值
                        out[_name] = _carried
        except Exception as _e:
            print(f"[隔夜總經-快取遞補] 失敗（維持原本誠實的無資料顯示）：{type(_e).__name__}: {_e}")
    return out


def get_concentration_percentile(symbol, today_pct):
    """
    【R66新增】舊交接文件待辦：籌碼集中度「跟自己歷史比」機制。

    讀這檔股票過去存過的concentration_pct(排除今天剛存的那筆)，如果累積
    不到10筆，誠實回傳None——不足以支撐百分位判斷，呼叫端應該退回原本的
    固定5%門檻，不要用樣本太少的百分位假裝精確。累積到10筆以上，才計算
    「今天這個集中度，比過去百分之幾的紀錄都高」。

    回傳 (percentile, history_count)；percentile為0-100的數字，None代表
    樣本不足或查無資料。
    """
    rows = sb_get_cost_calibration(symbol)
    if not rows:
        return None, 0
    _hist = [r.get('concentration_pct') for r in rows
             if r.get('source_note') == '五家均值' and r.get('concentration_pct') is not None]
    if len(_hist) < 10:
        return None, len(_hist)
    _below = sum(1 for v in _hist if v < today_pct)
    _pctl = round(_below / len(_hist) * 100, 1)
    return _pctl, len(_hist)


def save_rotation_cache(rot_rows, meta):
    """
    【R59新增】把族群輪動掃描結果存進Supabase system_config（跟其他系統設定
    共用同一張表），跨session/跨裝置/重新整理都能直接看到上次掃描結果，不用
    每次都重新燒一次FinMind/yfinance額度——這是總指揮官明確要求的：至少保留
    一天可看，不然每次重按都要重新花時間掃。存快取失敗不影響這次畫面顯示，
    只是代表下次得重新掃一次，不阻斷任何流程。
    【R98修復】原本誤植在「策略回測」if區塊內，導致只選「情報覆盤」頁籤時
    （族群輪動熱力圖所在頁）這個函式從未被定義過，一按就是NameError。
    三個nav_section區塊（盤中作戰/策略回測/情報覆盤）互不執行，所以共用函式
    一律要放在所有if nav_section區塊之外（module top-level）。
    """
    try:
        payload = json.dumps({'rows': rot_rows, 'meta': meta}, ensure_ascii=False)
        sb_set_config('rotation_scan_cache', payload, description='族群輪動熱力圖上次掃描結果快取（R59）')
    except Exception:
        pass


def load_rotation_cache():
    """讀回上次掃描結果；找不到或格式壞掉時回 (None, None)，呼叫端據此判斷要不要顯示。
    【R98修復】同上，原本誤植在「策略回測」if區塊內，移出到module top-level。"""
    raw = sb_get_config('rotation_scan_cache')
    if not raw:
        return None, None
    try:
        data = json.loads(raw)
        return data.get('rows'), data.get('meta')
    except Exception:
        return None, None


def fetch_financial_health_cached(symbol, token, progress_cb=None):
    """
    【V160】按需查詢的包裝層。財報一季才更新一次，不需要跟著全市場掃描一起打，
    那樣400檔掃描會多消耗1200次API額度（3張表×400檔），對免費額度是災難性的浪費。
    改成只有使用者在戰卡展開查詢時才呼叫，並用長效快取（6小時才重查一次）記住結果，
    同一次使用中重複展開同一檔不會重複打API。

    【R95新增】progress_cb只在真的需要重新查詢（快取沒命中）時才會被觸發到，
    快取命中時本來就是毫秒級，不需要進度條。
    """
    cache_key = f"fin_health:{symbol}"
    return _smart_cached_call(cache_key, lambda: fetch_financial_health(symbol, token, progress_cb=progress_cb),
                              recheck_interval=21600, fail_retry=300)


def fetch_finmind_revenue(symbol, token, max_lookback=1200):
    """
    【V160】改用智慧快取（成功20小時／失敗2分鐘），取代原本固定TTL的 st.cache_data。
    月營收本來就是月頻資料，收盤後到隔天開盤前完全不會變，長時間快取成功結果很安全；
    失敗時短快取則讓查詢能快速自我修復，不會卡住一整天。

    【V160 關鍵修復】這裡原本預設 max_lookback=400，但內層 _fetch_finmind_revenue_impl
    的起始回看天數是 500（算年增需要去年同月）。while 迴圈條件是
    `lookback <= max_lookback`，500 <= 400 一開始就是假，
    導致迴圈一次都沒跑、連一次 API 都沒打，就直接回報「查無資料」。
    這個 bug 讓月營收從功能上線後就 100% 必然失敗，跟快取、跟帳號額度、
    跟股票代號完全無關——不管抓哪一檔都一樣會踩到。
    現在改成 1200，跟內層函式自己的預設值一致，且 1200 > 500 起跳值，迴圈才會真的執行。

    【R95續15】cache_key不再包含token——營收資料本身跟「用哪一組憑證查到的」
    無關，只跟symbol有關；原本帶token進去，多帳號輪替時同一檔股票會因為
    這次剛好輪到哪組token而對應到不同的cache_key，讓快取意外失效、重複打API。
    """
    cache_key = f"revenue:{symbol}"
    # 【R96修復】docstring寫「成功20小時」但原本沒把recheck_interval傳
    # 進去，實際用了函式預設值30分鐘，導致月營收每30分鐘就回頭真的打一次
    # FinMind。補上72000秒(20小時)，符合docstring原本的設計意圖。
    return _smart_cached_call(cache_key, lambda: _fetch_finmind_revenue_impl(symbol, token, max_lookback),
                              recheck_interval=72000, use_shared_cache=True)


def fetch_big_holder_with_recursion(code, token, target_date, initial_lookback=20, max_lookback=180):
    """
    【V160】改用智慧快取（成功20小時／失敗2分鐘），取代原本固定TTL的 st.cache_data。
    千張大戶是週頻資料，收盤後到隔天開盤前不會變，長時間快取成功結果很安全；
    失敗時短快取則讓查詢能快速自我修復。
    """
    cache_key = f"big_holder:{code}:{token}:{target_date}"
    return _smart_cached_call(cache_key, lambda: _fetch_big_holder_with_recursion_impl(
        code, token, target_date, initial_lookback, max_lookback))


def fetch_finmind_dividend_fallback(symbol, token, max_lookback=1200):
    # 【R95續15】cache_key拿掉token，理由同fetch_finmind_revenue。
    # 【R96修復】recheck_interval同樣缺漏，股利公告是低頻資料，補上20小時。
    cache_key = f"dividend_fallback:{symbol}"
    return _smart_cached_call(cache_key, lambda: _fetch_finmind_dividend_impl(symbol, token, max_lookback),
                              recheck_interval=72000, use_shared_cache=True)


def fetch_listed_only_codes():
    """
    【V160 Round39 新增】取得「上市」(twse) 股票代號集合，供自動掃描池過濾用。

    背景：總指揮官決定自動掃描池只掃上市，上櫃股需要評估時手動加入雷達/觀察區
    即可（那條路徑完全不受這個過濾影響）。原因：(1) 上櫃籌碼資料覆蓋率一直
    不如上市完整（inst_holding主要來源是上市T86 CSV）；(2) 縮小掃描範圍讓
    選股速度更快。

    用 FinMind TaiwanStockInfo 的 type 欄位判斷（twse=上市／tpex=上櫃），
    這是我們已經在用的同一個資料集(fetch_industry_map也是抓這個)，沒有額外
    打新的API。抓不到時回傳空集合，呼叫端會誠實地不過濾（不假裝知道哪些是
    上市，避免誤刪整個掃描池）。

    【R95續26重大修復】原本這裡是`@st.cache_data(ttl=21600)`直接包住整個
    函式，而函式內部自己把例外吞掉、回傳空集合——這代表只要FinMind剛好有
    一次暫時性失敗（這整個對話反覆證實過FinMind在盤中尖峰時段確實會不穩），
    Streamlit的快取機制會把這個「空集合」當成「成功回傳的結果」鎖住快取
    6小時！總指揮官回報「10點左右，15檔即時報價只有1檔查得到，重新整理
    也沒用」——追出來正是這個：一旦這個函式在某一刻不巧失敗過一次，接下來
    6小時內，attach_live_quotes()對每一檔股票的上市/上櫃判斷全部會退回
    不準確的猜測法，猜錯的那些直接查不到任何即時報價，不管重新整理幾次
    都一樣（因為問題不是這次查詢失敗，是「這次查詢用的判斷依據」6小時內
    都是錯的）。
    改用智慧快取（成功值長效保留、失敗2分鐘後就能重試，不會把一次失敗
    誤鎖成6小時的錯誤結果）——跟月營收/股利/本益比/股價這幾個資料源同一套
    已經驗證過的修復模式。
    """
    def _do_fetch():
        payload = _finmind_get('https://api.finmindtrade.com/api/v4/data',
                               {'dataset': 'TaiwanStockInfo'}, max_retries=2, timeout=20)
        df = pd.DataFrame(payload.get('data', []))
        if df.empty or 'type' not in df.columns:
            return set()
        return set(df.loc[df['type'] == 'twse', 'stock_id'])

    try:
        return _smart_cached_call("listed_only_codes", _do_fetch,
                                  recheck_interval=21600, fail_retry=10)
    except Exception as _e:
        print(f"[fetch_listed_only_codes-診斷] 抓上市代號清單失敗(將退回_EXT_HINT猜測)：{type(_e).__name__}: {_e}")
        return set()


def _fetch_finmind_revenue_impl(symbol, token, max_lookback=1200):
    """
    【V160 關鍵修復】月營收年增/月增改為「自己算」。

    根因：舊版讀 row['revenue_YearOnYearRatio'] 和 row['revenue_MonthOverMonthRatio']，
    但依 FinMind 官方 schema，TaiwanStockMonthRevenue 只有
    date / stock_id / country / revenue / revenue_month / revenue_year / create_time
    —— 那兩個比率欄位根本不存在。每一列都取到 None，被 pd.isna() 全部略過，
    所以這個功能 100% 永遠回「查無資料」，跟快取、跟帳號額度都無關。

    正確做法：抓原始 revenue，自己算
      月增 MoM = (本月 - 上月) / 上月 × 100
      年增 YoY = (本月 - 去年同月) / 去年同月 × 100
    因為 YoY 需要去年同月，起始回看天數必須 >= 400 天（舊版 120 天連一年都不到）。
    """
    url = 'https://api.finmindtrade.com/api/v4/data'
    lookback = 760                      # 至少涵蓋去年同月（YoY 需要）；760 天才湊得出近 6 期年增率（查3 循環）
    df = None
    last_err = "empty_data"
    while df is None and lookback <= max_lookback:
        start_date = (datetime.now(TAIPEI_TZ) - timedelta(days=lookback)).strftime('%Y-%m-%d')
        params = {'dataset': 'TaiwanStockMonthRevenue', 'data_id': symbol, 'start_date': start_date}
        try:
            payload = _finmind_get(url, params)
            tmp = pd.DataFrame(payload.get('data', []))
            if not tmp.empty:
                df = tmp
            else:
                lookback *= 2
        except FinMindAPIError as e:
            last_err = e.reason
            if last_err in ('rate_limited', 'permission_denied'):
                break                   # 換帳號已在底層試過，這裡不再重打
            lookback *= 2

    if df is not None and not df.empty and 'revenue' in df.columns:
        d = df.copy()
        d['revenue'] = pd.to_numeric(d['revenue'], errors='coerce')
        d['revenue_year'] = pd.to_numeric(d.get('revenue_year'), errors='coerce')
        d['revenue_month'] = pd.to_numeric(d.get('revenue_month'), errors='coerce')
        d = d.dropna(subset=['revenue', 'revenue_year', 'revenue_month'])
        if not d.empty:
            # 用「營收所屬年月」排序，不是用公布日期（公布日可能同月多筆）
            d = d.sort_values(['revenue_year', 'revenue_month'])
            d = d.drop_duplicates(subset=['revenue_year', 'revenue_month'], keep='last')
            # 建索引方便查上月／去年同月
            by_ym = {(int(r['revenue_year']), int(r['revenue_month'])): float(r['revenue'])
                     for _, r in d.iterrows()}
            latest = d.iloc[-1]
            y, m = int(latest['revenue_year']), int(latest['revenue_month'])
            cur = float(latest['revenue'])

            prev_y, prev_m = (y - 1, 12) if m == 1 else (y, m - 1)
            prev_rev = by_ym.get((prev_y, prev_m))
            last_year_rev = by_ym.get((y - 1, m))

            mom = round((cur - prev_rev) / prev_rev * 100, 2) if prev_rev else None
            yoy = round((cur - last_year_rev) / last_year_rev * 100, 2) if last_year_rev else None

            # 【2026-10-17】查3「循環」用：近 6 期年增率（由舊到新）
            _ys = []
            for (yy, mm), rv in sorted(by_ym.items())[-6:]:
                base = by_ym.get((yy - 1, mm))
                if base:
                    _ys.append(round((rv - base) / base * 100, 2))
            if yoy is not None or mom is not None:
                result = {'yoy': yoy, 'mom': mom, 'month': f"{m:02d}月",
                          'stale': False, 'ok': True, 'yoy_series': _ys}
                with _LAST_GOOD_LOCK:
                    _LAST_GOOD_REVENUE[symbol] = result
                return result
            last_err = "empty_data"      # 有資料但湊不出可比較的基期

    with _LAST_GOOD_LOCK:
        last_good = _LAST_GOOD_REVENUE.get(symbol)
    if last_good:
        stale = dict(last_good)
        stale['stale'] = True
        return stale

    # 【任務一】不再用 0.0 混過去，明確標示失敗原因
    return {'yoy': None, 'mom': None, 'month': _reason_to_label(last_err), 'stale': False, 'ok': False}


def _exit_reason_zh(reason):
    """把出場原因代碼轉成中文。代碼不在對照表裡就照原樣顯示，不隱藏、不猜。"""
    if not reason:
        return '—'
    return EXIT_REASON_ZH.get(reason, str(reason))


def _expand_blood_line(bl):
    """
    【V160】把血統字串裡的「查N」換成完整條件敘述。

    總指揮官回報：只看到「查13」不知道當初是用什麼條件掃到這檔的，
    之後要回頭檢討「哪種條件選出來的股票勝率高」就無從查起。
    對照表若還沒建好（例如尚未按過掃描），就原樣回傳，不編造。
    """
    if not bl:
        return ""
    out = str(bl)
    for tag, desc in sorted(SCAN_COMMAND_MAP.items(), key=lambda kv: -len(kv[0])):
        if tag in out:
            out = out.replace(tag, f"{tag}（{desc}）")
    return out


def get_db_conn():
    conn = sqlite3.connect(SQLITE_DB_FILE, check_same_thread=False, timeout=15)
    conn.execute('PRAGMA journal_mode=WAL')
    return conn


def init_sqlite_db():
    """【2026-10-16 修復】雲端暫存庫偶發 sqlite3.OperationalError（被鎖、殘留 -wal/-shm 損壞、重新部署時檔案被換）
    會讓整個網頁在啟動時當掉。這裡加自動復原：①短暫重試 ②清掉殘留 -wal/-shm 再試 ③仍失敗就改用備用檔名，
    籌碼庫本機檔只是快取（正式資料在 Supabase），不能因它壞掉讓畫面全停。"""
    import os as _os
    import time as _time
    global SQLITE_DB_FILE
    last = None
    for attempt in range(4):
        try:
            with DB_LOCK:
                conn = get_db_conn()
                _ensure_schema(conn)
                return conn
        except sqlite3.DatabaseError as e:
            last = e
            if attempt == 0:
                _time.sleep(1.0)
            elif attempt == 1:
                for suf in ("-wal", "-shm", "-journal"):
                    try:
                        _os.remove(SQLITE_DB_FILE + suf)
                    except OSError:
                        pass
                _time.sleep(0.5)
            elif attempt == 2:
                SQLITE_DB_FILE = f"54088_inst_history_{int(_time.time())}.db"
    raise last


def get_scan_pool_ordered():
    """
    【V160 新增】把掃描池改成「依當日成交值由大到小」排序。

    為什麼重要：掃描池滑桿設300檔時，取的應該是「最值得看的300檔」，
    而不是「代碼數字最小的300檔」。成交值是最直接的「市場關注度」代理指標——
    成交值大代表有資金在裡面，才有籌碼訊號可言；冷門股就算技術面型態漂亮，
    也常因為量太小而無法成交或滑價嚴重。

    抓不到排行時（假日、端點異常）誠實退回原本的代碼排序，不讓功能整個停擺。
    快取6小時，一天最多打2次，額度成本可忽略。

    【V160 Round39 新增】只保留上市(twse)標的——這個過濾只影響「自動掃描池」
    本身，不影響你手動加進雷達/觀察區的上櫃股（那些走完全不同的路徑，加入時
    不會經過這個函式）。抓不到上市清單時（fetch_listed_only_codes回傳空集合）
    不過濾，避免誤刪整個掃描池。
    """
    ranked = fetch_market_turnover_ranking()
    if not ranked:
        pool, _used_turnover = GLOBAL_MARKET_CODES, False
    else:
        known = set(TW_STOCK_NAMES.keys())
        ordered = [c for c in ranked if c in known]
        # 排行裡沒出現的（當日無成交等）接在後面，確保沒有股票被永久排除
        rest = [c for c in GLOBAL_MARKET_CODES if c not in set(ordered)]
        pool, _used_turnover = ordered + rest, True

    listed = fetch_listed_only_codes()
    if listed:
        pool = [c for c in pool if c in listed]
    return pool, _used_turnover


@st.cache_data(ttl=30, show_spinner=False)
def _get_mis_circuit_breaker_setting():
    """
    【R98續R7新增，總指揮官指示：把MIS斷路器開關從warroom_core.py的
    模組常數改成DB驅動】warroom_core.py沒有Supabase連線能力，這裡(有
    連線能力的helpers層)讀system_config.mis_circuit_breaker_enabled，
    轉成布林值後由呼叫端明確傳進fetch_live_quotes_resilient()的
    circuit_breaker_enabled參數，總指揮官改Supabase設定值就能免redeploy
    切換。ttl=30秒快取，不是每次報價查詢都真的打一次DB（即時報價熱路徑
    本身就該避免額外延遲，這也是斷路器想省時間的初衷）；查詢失敗時保守
    預設為True(維持斷路器啟用，這是目前驗證過對系統有益的狀態)。
    """
    try:
        return str(sb_get_config('mis_circuit_breaker_enabled', 'true')).strip().lower() == 'true'
    except Exception:
        return True


@st.cache_data(ttl=15, show_spinner=False)
def _get_live_quotes_cached(pairs_tuple):
    """
    【V160 Round38】fetch_twse_mis_batch 的短快取包裝——15秒內同一批代號的
    重複請求（例如你連續點了幾次畫面互動，Streamlit 每次互動都會重跑整支程式）
    直接吃快取，不會每次都真的打證交所端點，兼顧「夠即時」跟「不要打太兇」。
    pairs_tuple 必須是 tuple 不是 list，st.cache_data 才能拿去當快取key。

    【R98續32改版，總指揮官指示P0主線開始動工】原本「TWSE MIS+重試+
    永豐金備援」這套邏輯直接寫在這支函式裡，現在抽成warroom_core.py的
    fetch_live_quotes_resilient()共用函式(排程端的P0升級也要用同一套，
    不要兩邊各自維護)，這裡改成薄包裝層，只保留這個函式原本就有的
    Supabase健康度紀錄寫入(那段是網頁專屬邏輯，留在這裡)。
    """
    _cb_enabled = _get_mis_circuit_breaker_setting()
    _live, _diag = fetch_live_quotes_resilient(
        list(pairs_tuple), SHIOAJI_API_KEY, SHIOAJI_SECRET_KEY,
        circuit_breaker_enabled=_cb_enabled)
    _retry_count = _diag.get('retry_count', 0)
    _mass_no_trade = _diag.get('mass_no_trade', False)
    _no_trade_ratio = _diag.get('no_trade_ratio', 0)
    try:
        # 【R98續25修復，總指揮官反映「戰情速覽全部股票都停在08/25收盤」
        # 這種大規模同時卡住的狀況】原本只在rate_limited或truly_missing_
        # syms時才寫紀錄——但如果「這批幾乎每一檔都被歸類成no_trade_syms」
        # (單一個股當天還沒成交是正常事，但同一批幾十檔全部同時沒成交，
        # 尤其是接近收盤時段，這不可能是正常現象，是異常訊號)，這裡完全
        # 沒被記錄下來，變成一個沒人看得到的盲點。現在只要no_trade_syms
        # 佔這批查詢超過一半，就當成異常記錄下來，不再只看rate_limited/
        # truly_missing_syms這兩個原本設想的狹窄情境。_no_trade_ratio/
        # _mass_no_trade這裡沿用上面重試後的最終值，不重算。
        if SUPABASE_CONN is not None and (_diag.get('rate_limited') or _diag.get('truly_missing_syms')
                                          or _mass_no_trade):
            _note_parts = [f"查詢{len(pairs_tuple)}檔"]
            if _retry_count:
                _note_parts.append(f"已重試{_retry_count}次")
            if _diag.get('rate_limited'):
                _note_parts.append(f"疑似限流(rtcode樣本={_diag.get('rtcode_samples')})")
            if _mass_no_trade:
                _note_parts.append(f"⚠️異常大量同時沒成交({_no_trade_ratio:.0%})："
                                   f"{(_diag.get('no_trade_syms') or [])[:20]}")
            elif _diag.get('no_trade_syms'):
                _note_parts.append(f"今天還沒成交{len(_diag['no_trade_syms'])}檔："
                                   f"{_diag['no_trade_syms'][:15]}")
            if _diag.get('truly_missing_syms'):
                _note_parts.append(f"查不到原因不明{len(_diag['truly_missing_syms'])}檔："
                                   f"{_diag['truly_missing_syms'][:15]}")
            SUPABASE_CONN.table("data_source_health_log").insert({
                "log_date": datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d"),
                "source": "twse_mis_web",
                "symbol": f"批次{len(pairs_tuple)}檔",
                "ok": not (_diag.get('rate_limited') or _mass_no_trade),
                "fallback_used": bool(_diag.get('rate_limited') or _diag.get('truly_missing_syms')
                                     or _mass_no_trade),
                "note": "｜".join(_note_parts),
            }).execute()
    except Exception as _e:
        print(f"[即時報價-監控] 寫入data_source_health_log失敗（不影響即時報價顯示）：{_e}")
    # 【R98續R6新增，總指揮官指示：埋點顆粒不足，找出最佳解決方式】原本只
    # return _live，把_diag(含mis_success_count/mis_attempted_count等MIS
    # 專屬診斷)整個丟掉，導致上層log_perf永遠只能記錄「整體管線」的hits，
    # 沒辦法回答「MIS自己」的真實成功率——這正是評估#3(MIS斷路器)前提時
    # 卡住的地方。改回傳(_live, _diag)，讓診斷資料能往上傳遞。這支函式只有
    # 兩個呼叫點(dashangdao.py一處、_get_live_quotes_pair_cached一處)，
    # 已一併更新解包，不會漏改。
    return _live, _diag


def _get_live_quotes_pair_cached(pairs):
    """
    【R98續117新增，總指揮官反映「速覽跟持倉分別查16檔/15檔，第二次
    render完全沒吃到快取又整批重查」】根因：上面_get_live_quotes_cached
    的@st.cache_data快取key是「整批pairs的tuple」——戰情速覽的cards_map
    (通常是持倉+雷達+觀察全部)跟持倉速覽的cards_map(通常只有持倉，是
    前者的子集)幾乎每次都不會是完全一樣的集合，就算99%的股票重疊，只要
    整批tuple有一檔不一樣，就是完全不同的快取key，15秒內連續兩次render
    等於重複打了兩次幾乎一樣的查詢——這正是這次登入60秒裡「同一批股票
    的即時報價查了兩次」的其中一個成本來源。

    這裡改成跟_qo_per_stock_cache(戰情速覽逐檔快取，R97修復同一類問題)
    同樣的精神：快取粒度改成「每一檔股票自己的15秒新鮮度」，不是「整批
    的新鮮度」。呼叫端不管這次cards_map裡有幾檔、是哪個組合，都只有
    「這次真的不在15秒內快取裡」的那幾檔才會真的觸發網路查詢，其餘直接
    沿用——戰情速覽跟持倉速覽兩個呼叫端第二個開始執行的那個，理論上
    應該幾乎全部命中快取、不再重複整批查詢。

    pairs: [(code, exchange), ...]
    回傳格式：(quote_dict, mis_stats)——quote_dict跟原本一致{code: quote_dict}；
    mis_stats是{'success':N,'attempted':M}或None(這次全部命中15秒內快取、
    沒有真的觸發新查詢時，沒有新的MIS資料可報告)。
    """
    if not pairs:
        return {}, None
    _pair_cache = st.session_state.setdefault('_live_quote_pair_cache', {})
    _now = time.time()
    _fresh, _stale_pairs = {}, []
    for p in pairs:
        _code = p[0]
        _entry = _pair_cache.get(p)
        if _entry and (_now - _entry[1]) < 15:
            _fresh[_code] = _entry[0]
        else:
            _stale_pairs.append(p)

    _mis_stats = None
    if _stale_pairs:
        _newly_fetched, _mis_diag = _get_live_quotes_cached(tuple(sorted(_stale_pairs)))
        if _mis_diag:
            _mis_stats = {'success': _mis_diag.get('mis_success_count'),
                         'attempted': _mis_diag.get('mis_attempted_count')}
        for p in _stale_pairs:
            _code = p[0]
            if _code in _newly_fetched:
                _pair_cache[p] = (_newly_fetched[_code], _now)
                _fresh[_code] = _newly_fetched[_code]
        print(f"[即時報價-逐檔快取] 這次共{len(pairs)}檔，{len(pairs)-len(_stale_pairs)}檔"
              f"沿用15秒內快取，實際重新查詢{len(_stale_pairs)}檔。")
    return _fresh, _mis_stats


def get_overnight_macro():
    """
    【R98新增外層記憶體快取】總指揮官反映登入慢——這個函式是模組層級呼叫、
    在登入判斷之前就執行（見下方原註解「連還沒輸入密碼都要先等這8檔跑完」），
    每次Streamlit重跑腳本（每個互動都會重跑整個py檔）都重打8檔yfinance，
    即使平行也要等最慢那檔。加一層2分鐘記憶體快取：同一個容器2分鐘內的
    重複呼叫直接回傳上次結果，不重打——登入頁、按任何按鈕觸發的rerun都能
    直接用快取，把「每次都等5秒」變成「2分鐘才真正等一次」。這層純記憶體，
    容器重啟會清空，但容器重啟本來就會走下面的app_data_cache持久化層遞補，
    兩層互補。
    """
    _now = time.time()
    _mc = _OVERNIGHT_MACRO_MEM_CACHE
    if _mc["data"] is not None and (_now - _mc["fetched_ts"]) < _OVERNIGHT_MACRO_MEM_TTL_SEC:
        return _mc["data"]
    _result = _get_overnight_macro_uncached()
    _mc["data"] = _result
    _mc["fetched_ts"] = _now
    return _result


def build_valuation(info, curr_price, rev_yoy, f_5d, cash_div, pe_hist_df=None):
    """
    【V157 升級】戰情室專屬估價模型。
    - 有足夠歷史 PE 樣本（>=60筆）時：用「現在 PE 的歷史百分位」評分，
      並用 25/50/75 百分位 × EPS 算出便宜價／合理價／樂觀價。
    - 樣本不足時（新股、資料源沒有）：退回 V156 的固定倍數，並標記 pe_hist_ok=False，
      UI 端會提示「样本不足，退回估算」，不會假裝有精確依據。
    - 殖利率防守價：現金股利 ÷ 目標殖利率（不變）。
    - 地雷：PE 落在自身歷史最貴 20% 區間（或樣本不足時 PE > 30）且營收衰退且法人賣超。
    """
    # 【R96修復，重大bug：PE估價系統性失效，見開發歷程.md】原本EPS只有
    # yfinance一個來源，FinMind成功時info是空字典導致eps永遠0。改成缺值
    # 時退回用pe_hist_df反推(現價÷最新PER)。
    eps = safe_float(info.get('trailingEps', 0)) if info else 0.0
    from pe_quality import describe_pe_history
    quality = describe_pe_history(pe_hist_df)   # 【R76】只描述來源，不改分數與旗標
    eps_source = 'trailing' if eps > 0 else 'none'
    if eps <= 0 and pe_hist_df is not None and not pe_hist_df.empty and 'PER' in pe_hist_df.columns:
        try:
            _per_df = pe_hist_df.dropna(subset=['PER'])
            _per_df = _per_df[_per_df['PER'] > 0]
            if 'date' in _per_df.columns:
                _per_df = _per_df.sort_values('date')
            if not _per_df.empty and curr_price > 0:
                _latest_per = float(_per_df['PER'].iloc[-1])
                if _latest_per > 0:
                    eps = round(curr_price / _latest_per, 2)
                    eps_source = 'pe_inverse'
        except Exception:
            pass   # 反推失敗就維持eps=0，呼叫端原本就有「無正EPS」的正確退回行為
    pe = round(curr_price / eps, 1) if eps > 0 and curr_price > 0 else 0.0

    percentile = None
    pe_p25 = pe_p50 = pe_p75 = 0.0
    fair_price = dream_price = cheap_price = 0.0
    pe_hist_ok = False

    valid_pe = None
    if pe_hist_df is not None and not pe_hist_df.empty and 'PER' in pe_hist_df.columns:
        valid_pe = pe_hist_df['PER'].dropna()
        valid_pe = valid_pe[valid_pe > 0]

    if valid_pe is not None and len(valid_pe) >= 60:
        pe_hist_ok = True
        pe_p25 = round(float(valid_pe.quantile(0.25)), 1)
        pe_p50 = round(float(valid_pe.quantile(0.50)), 1)
        pe_p75 = round(float(valid_pe.quantile(0.75)), 1)
        if pe > 0:
            percentile = round(float((valid_pe < pe).mean() * 100), 1)
        if eps > 0:
            cheap_price = round(pe_p25 * eps, 2)
            fair_price = round(pe_p50 * eps, 2)
            dream_price = round(pe_p75 * eps, 2)
    elif eps > 0:
        fair_price = round(eps * PE_FAIR_MULT, 2)
        dream_price = round(eps * PE_DREAM_MULT, 2)

    def_price = round(cash_div / YIELD_DEF_RATE, 2) if cash_div > 0 else 0.0

    score = 40
    if percentile is not None:
        if percentile <= 20:   score += 30     # 現在的估值落在自己歷史最便宜兩成
        elif percentile <= 40: score += 18
        elif percentile <= 60: score += 5
        elif percentile <= 80: score -= 10
        else:                  score -= 20     # 落在自己歷史最貴兩成
    elif eps > 0:
        if pe <= 12:   score += 20
        elif pe <= 18: score += 10
        elif pe > PE_LANDMINE: score -= 12
    else:
        score -= 15                                   # 虧損或無 EPS 資料

    if rev_yoy is not None:
        if rev_yoy > 20:  score += 22
        elif rev_yoy > 0: score += 12
        elif rev_yoy < -10: score -= 18
        elif rev_yoy < 0:   score -= 10

    div_y = (cash_div / curr_price * 100) if curr_price > 0 else 0.0
    if div_y >= 4.5:  score += 15
    elif div_y >= 3.0: score += 8

    # 【V160修正】拿掉外資5日買超/賣超的加減分——籌碼面混進基本面價值分數
    # 會讓第一戰區結論不純粹，外資因子改由第三戰區獨立評分。地雷判定仍保留
    # f_5d，因為那是刻意設計的跨面向複合警訊。
    score = int(max(0, min(100, score)))

    is_expensive = (percentile is not None and percentile >= 80) or (percentile is None and eps > 0 and pe > PE_LANDMINE)
    landmine = bool(is_expensive and (rev_yoy is not None and rev_yoy < 0) and f_5d < 0)

    # 【V159 新增】PE百分位極端值提示：跟地雷警告不同，這裡不要求營收衰退或法人賣超，
    # 單純標示「現在的估值已經遠遠偏離自己過去3年的常態」，常見於重大題材重估
    # （例如被納入新供應鏈、合作題材發酵），不代表基本面轉差，只是提醒去對照消息面。
    pe_extreme = bool(percentile is not None and percentile >= 95)

    return {'eps': round(eps, 2), 'pe': pe, 'pe_percentile': percentile,
            'pe_p25': pe_p25, 'pe_p50': pe_p50, 'pe_p75': pe_p75, 'pe_hist_ok': pe_hist_ok,
            'fair_price': fair_price, 'dream_price': dream_price, 'cheap_price': cheap_price,
            'def_price': def_price, 'value_score': score, 'landmine': landmine,
            'pe_extreme': pe_extreme, 'div_y': round(div_y, 2),
            'pe_quality': quality, 'eps_source': eps_source}


@st.cache_data(ttl=3600, show_spinner=False)
def discover_nim_models():
    """
    【V160】呼叫 NIM /v1/models 自動探索當前可用模型清單。
    成功回傳挑選後的模型ID list（依偏好排序），失敗回退靜態 fallback。
    快取1小時，避免每次推演都打一次。

    【R98續76修正，總指揮官反映「戰略推演全部模型都無法使用」+要求
    「加一個手動更新按鈕」】查證發現這支函式本身邏輯完全正確——附件
    截圖裡看到的kimi-k2.6/kimi-k3/deepseek-v4-flash-0731/deepseek-
    v4-pro-0813/mistral-nemotron這5個，正是這支函式動態查詢+關鍵字
    篩選後正確挑出來的候選(不是寫死猜的)，這個機制本身沒壞。真正
    問題在於：①picked[:5]只取前5個候選，如果NVIDIA那邊剛好這幾個
    暫時不穩定(這幾個當下顯示的是「連線逾時」不是「模型不存在」，
    符合暫時性問題的特徵)，就會呈現「全部失敗」的假象，即使清單裡
    其實還有其他能用的模型沒被嘗試到②1小時快取TTL，NVIDIA暫時性
    問題如果剛好被快取住，要等1小時才會自動重新查詢一次，總指揮官
    沒辦法自己主動觸發重新查。

    這裡把候選數量從5個提高到8個(降低「剛好選到的幾個都暫時故障」
    的機率)，並在下面新增手動清除快取的按鈕(discover_nim_models.
    clear())，總指揮官懷疑NVIDIA有問題時可以自己按一下立刻重新查，
    不用等1小時。
    """
    if not NVIDIA_API_KEY:
        return NIM_FALLBACK_MODELS
    try:
        import requests as _rq
        resp = _rq.get("https://integrate.api.nvidia.com/v1/models",
                       headers={"Authorization": f"Bearer {NVIDIA_API_KEY}"}, timeout=8)
        if resp.status_code != 200:
            return NIM_FALLBACK_MODELS
        data = resp.json().get("data", [])
        all_ids = [m.get("id", "") for m in data if m.get("id")]
        if not all_ids:
            return NIM_FALLBACK_MODELS
        # 依偏好關鍵字挑選聊天型模型（排除embed/rerank/vision/ocr等非聊天模型）
        # 【V160修復】也排除純程式碼模型與小參數模型(避免擠掉真正能用的大模型)。
        # 【R98續112修復，總指揮官反映「推演結果是nemotron-3.5-content-safety
        # 回的User Safety: safe，完全牛頭不對馬嘴」】根因：exclude清單裡有
        # guard但沒有safety，NVIDIA目錄上的nemotron-3.5-content-safety這種
        # 內容安全分類器（不是聊天/推理模型，輸入一段文字只會回「安不安全」，
        # 不會真的分析股票）剛好命中「nemotron」關鍵字、又沒被排除，就混進
        # 候選名單，被call_ai_models_parallel的「哪個先回來就用哪個」邏輯
        # 選中。這裡一併排除同類型「不是生成式聊天模型」的常見命名：
        # safety(內容安全分類器)、reward(獎勵模型，訓練用不是給人看回覆的)、
        # moderat(moderation，同樣是分類器)、classif(classifier，分類器)。
        exclude = ("embed", "rerank", "ocr", "vision", "riva", "bio", "diffusion", "guard",
                   "vila", "tts", "asr", "coder", "safety", "reward", "moderat", "classif",
                   "-1.5b", "-3b", "-6.7b", "-7b", "-8b")
        picked = []
        for kw in NIM_PREFERRED_KEYWORDS:
            for mid in all_ids:
                low = mid.lower()
                if kw in low and not any(x in low for x in exclude) and mid not in picked:
                    picked.append(mid)
        # 至少保底幾個；若挑不到就用 fallback
        # 【R98續78調整，總指揮官指示】8個提高到15個，進一步降低「剛好
        # 選到的幾個候選都暫時故障」的機率——call_ai_models_parallel本身
        # 是平行送出全部候選、哪個先成功就用哪個，候選數量增加只會增加
        # 「找到能用的」機率，不會讓正常情況變慢(平行送出，不是依序等待)。
        return picked[:15] if picked else NIM_FALLBACK_MODELS
    except Exception:
        return NIM_FALLBACK_MODELS


def analyze_intel_image(image_bytes, mime_type='image/jpeg', prompt=None, max_tokens=1500):
    """
    【V160 新增】上傳截圖（例如股癌節目截圖、券商報告截圖）→ AI辨識圖片文字內容，
    填回情報注入面板的文字框，加快手動輸入的速度。

    刻意設計：這裡只做「圖片轉文字」，不讓AI在同一次呼叫裡順便判斷相關標的
    ——round29 的教訓是「AI一次做太多推理判斷」品質不穩定（總指揮官實測後
    回報摘要抓不到重點）。這次拆開：AI只負責它真正擅長的「看圖辨字」，
    辨識出來的文字填回文字框後，走的是既有、已經驗證過的規則比對＋人工
    確認多選框流程（round28），不是重新發明一套判斷邏輯。

    【2026-10-13】prompt／max_tokens 為選用參數：圖片收件（image_intake）用來要求「輸出 Tab 分隔表格」，
    預設值與原行為完全相同（情報注入面板不受影響）。

    回傳 dict: {ok, error, text, model}
    """
    if not NVIDIA_API_KEY:
        return {'ok': False, 'error': '未配置 NVIDIA API 金鑰', 'text': None}

    b64 = base64.b64encode(image_bytes).decode('utf-8')
    data_url = f"data:{mime_type};base64,{b64}"
    client = OpenAI(base_url="https://integrate.api.nvidia.com/v1", api_key=NVIDIA_API_KEY)

    # 視覺模型跟純文字模型是分開的catalog，這裡用專門支援圖片輸入的模型，
    # 不能沿用 get_nim_models() 抓到的純文字模型清單
    vision_models = ["meta/llama-3.2-90b-vision-instruct", "meta/llama-3.2-11b-vision-instruct"]
    errors = []
    for model_id in vision_models:
        try:
            completion = client.chat.completions.create(
                model=model_id,
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt or ("請完整辨識這張圖片裡的所有文字內容（繁體中文），"
                                                 "原封不動照抄出來，不要摘要、不要省略、不要加自己的評論。"
                                                 "如果圖片裡有股票代號或公司名稱，務必逐字辨識準確。")},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }],
                temperature=0.1, max_tokens=max_tokens, timeout=60
            )
            text = completion.choices[0].message.content.strip()
            if text:
                return {'ok': True, 'error': None, 'text': text, 'model': model_id.split('/')[-1]}
            errors.append(f"{model_id.split('/')[-1]}: 回傳空白")
        except Exception as e:
            emsg = str(e).lower()
            short = model_id.split('/')[-1]
            if '404' in emsg or 'not found' in emsg:
                errors.append(f"{short}: 模型不存在")
            elif '429' in emsg or 'rate' in emsg:
                errors.append(f"{short}: 限流/額度不足")
            elif 'timeout' in emsg:
                errors.append(f"{short}: 連線逾時")
            else:
                errors.append(f"{short}: 解析失敗或例外")
            continue
    return {'ok': False, 'error': "；".join(errors), 'text': None}


def get_all_traded_symbols():
    """
    【V160 新增】列出系統模擬倉裡「有交易紀錄」的全部標的（去重），供單檔績效查詢用選單挑選。

    總指揮官回報：要手動輸入代號才能查，但根本不知道有哪幾檔做過交易可以查。
    這裡回傳 (symbol, name, 筆數) 的清單，依最近進場日排序在前，方便找最近交易的標的。
    """
    def _do():
        # 【2026-10-07】分頁：總筆數已接近 PostgREST 單次 1000 列上限，沒分頁會漏掉較新的標的
        import warroom_core as _wc_pg
        return _wc_pg.sb_fetch_all(lambda: SUPABASE_CONN.table("system_portfolio")
                                   .select("symbol,name,entry_date").order("id"))
    ok, res = _sb_safe(_do)
    rows = res if (ok and isinstance(res, list)) else []
    latest_date, count = {}, {}
    for r in rows:
        sym = r.get('symbol')
        if not sym:
            continue
        count[sym] = count.get(sym, 0) + 1
        d = r.get('entry_date') or ''
        if d > latest_date.get(sym, ''):
            latest_date[sym] = d
    symbols = sorted(count.keys(), key=lambda s: latest_date.get(s, ''), reverse=True)
    return [(s, TW_STOCK_NAMES.get(s, s), count[s]) for s in symbols]


def _init_supabase():
    """
    嘗試建立 Supabase 連線。任何一步失敗都安全降級為 None，並記錄原因。
    回傳 (client_or_None, enabled_bool, message)。
    """
    try:
        from supabase import create_client
    except Exception:
        return None, False, "supabase 套件未安裝（純本機模式運行）"
    try:
        url = st.secrets["supabase"]["SUPABASE_URL"]
        key = st.secrets["supabase"]["SUPABASE_KEY"]
    except Exception:
        return None, False, "secrets 未設定 supabase 區塊（純本機模式運行）"
    if not url or not key or "你的專案" in str(url):
        return None, False, "secrets 的 SUPABASE_URL/KEY 尚未填入有效值（純本機模式運行）"
    try:
        client = ViewerGuardedClient(create_client(url, key))   # 【資安補強】viewer 唯讀代理
        return client, True, "Supabase 雙軌已啟用"
    except Exception as e:
        # 【R96資安修正】原本直接把例外內容(e)塞進要顯示在UI上的訊息——
        # requests/httpx這類網路函式庫的連線例外，訊息內容常常會包含
        # 完整的請求URL(在這裡就是SUPABASE_URL，等於直接洩漏Supabase
        # 專案端點給任何登入這個系統的人看)。改成print完整例外到伺服器
        # log供總指揮官自己排查，UI上顯示的訊息不含任何例外內容本身。
        print(f"[Supabase初始化-診斷] 連線建立失敗：{type(e).__name__}: {e}")
        return None, False, "Supabase 連線建立失敗，降級純本機模式（詳細原因已寫入伺服器log）"


def init_session_state():
    defaults = {
        'db_loaded': False, 'pinned_stocks': {"2303": "手動強制加入", "5871": "手動強制加入"},
        'portfolio': {}, 'revenue_override': {}, 'dividend_override': {},
        'bigholder_override': {}, 'scan_results': [], 'scan_mode': "",
        'active_key_index': 0, 'single_ai_trigger': "", 'single_ai_report': {},
        'intelligence_pool': {}, 'analysis_history': {}, 'last_refresh': time.time(),
        'last_uploaded_csv': None, 'trigger_scan': False,
        'anomaly_snapshot': {}, 'anomaly_log': [],
        'sb_synced': False, 'sb_sync_result': (0, 0),
        'authenticated': False, 'cloud_hydrated': False,
        'observe_stocks': {}, 'card_cache': {}, 'card_cache_token': ''
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


def load_and_isolate_db():
    if not _full_read_access():   # 【R65】本機存檔只給管理者；登入前與唯讀一律不讀進 session
        return
    if not st.session_state.get('db_loaded', False):
        if os.path.exists(USER_DB_FILE):
            try:
                with open(USER_DB_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    # 【R95續23】本機JSON備份跟雲端是同一份資料的兩個副本，
                    # 一樣可能帶著$前綴髒污，這裡套用同一個清洗，跟
                    # hydrate_state_from_cloud()保持一致。
                    st.session_state.pinned_stocks = _clean_symbol_keyed_dict(
                        data.get("pinned_stocks", st.session_state.pinned_stocks))
                    st.session_state.observe_stocks = data.get("observe_stocks", {})
                    st.session_state.portfolio = _clean_symbol_keyed_dict(data.get("portfolio", {}))
                    st.session_state.revenue_override = _clean_symbol_keyed_dict(
                        data.get("revenue_override", {}))
                    st.session_state.dividend_override = _clean_symbol_keyed_dict(
                        data.get("dividend_override", {}))
                    st.session_state.bigholder_override = _clean_symbol_keyed_dict(
                        data.get("bigholder_override", {}))
                    st.session_state.intelligence_pool = _clean_symbol_keyed_dict(
                        data.get("intelligence_pool", {}))
                    st.session_state.analysis_history = data.get("analysis_history", {})
            except Exception:
                pass

        now_ts = datetime.now(TAIPEI_TZ).timestamp()
        for d_dict in [st.session_state.revenue_override,
                       st.session_state.bigholder_override,
                       st.session_state.dividend_override]:
            for k in list(d_dict.keys()):
                if now_ts - d_dict[k].get('ts', now_ts) > 7 * 86400:
                    del d_dict[k]
        st.session_state.db_loaded = True


def save_local_db_isolated():
    if is_readonly_session():   # 【資安補強】唯讀帳號不寫本機狀態檔（本機檔是容器共用的）
        _note_viewer_block("local_state", "save_local_db_isolated")
        return
    payload = {
        "pinned_stocks": st.session_state.get('pinned_stocks', {}),
        "observe_stocks": st.session_state.get('observe_stocks', {}),
        "portfolio": st.session_state.get('portfolio', {}),
        "revenue_override": st.session_state.get('revenue_override', {}),
        "dividend_override": st.session_state.get('dividend_override', {}),
        "bigholder_override": st.session_state.get('bigholder_override', {}),
        "intelligence_pool": st.session_state.get('intelligence_pool', {}),
        "analysis_history": st.session_state.get('analysis_history', {})
    }
    safe_json_write(USER_DB_FILE, payload)
    # 【V160 第二階段】狀態同步雲端：整包使用者狀態寫進 Supabase user_state 表，
    # 這樣換裝置登入、或容器清空後，都能從雲端把雷達/持倉/情報讀回來。
    sb_save_user_state(payload)


def _find_secret_anywhere(key):
    """
    【R84新增】TOML的區塊(section)行為容易讓人誤踩——已經實際發生過一次：
    總指揮官把GITHUB_TOKEN/GITHUB_REPO加在SUPABASE_URL/SUPABASE_KEY後面，
    結果因為前面有個[supabase]區塊標題，這兩行被自動歸類進supabase這個
    區塊底下，不在最外層，導致st.secrets.get("GITHUB_TOKEN")找不到。

    與其每次多一個新secrets就要祈禱使用者剛好加在正確位置、或是每次多寫
    一個寫死的分類名稱去試，這裡直接掃過st.secrets最外層的每一個欄位——
    如果最外層直接就有這個key就用；如果某個欄位底下還有子欄位（代表是
    一個區塊），也一併往裡面找一層。這樣不管使用者把新secrets加在檔案
    的哪個區塊底下，都找得到，不用要求使用者對TOML格式的區塊行為有
    正確理解才能設定成功。

    回傳找到的值（字串），或空字串（真的哪裡都找不到）。
    """
    try:
        _direct = st.secrets.get(key, "")
        if _direct:
            return _direct
        for _top_key in st.secrets.keys():
            _val = st.secrets[_top_key]
            if hasattr(_val, 'get'):
                _found = _val.get(key, "")
                if _found:
                    return _found
    except Exception:
        pass
    return ""


def hydrate_state_from_cloud():
    """
    開機時（每 session 一次）從雲端把使用者狀態灌進 session_state。
    雲端有資料就用雲端的（較新、跨裝置一致）；雲端沒有就維持本機 JSON 載入的結果。
    """
    if not SUPABASE_ENABLED:
        st.session_state['cloud_hydrate_status'] = 'disabled'
        return False
    st.session_state['cloud_hydrate_status'], cloud = _load_user_state()
    if not cloud or not isinstance(cloud, dict):
        return False
    # 【R95續23】股票代號dict如果帶$前綴髒污，會讓後續每個用到代號的地方
    # 對假代號打API浪費重試時間。在載入當下就清洗，不用後面各自補丁。
    _symbol_keyed = {"pinned_stocks", "portfolio", "revenue_override", "dividend_override",
                     "bigholder_override", "intelligence_pool"}
    for k in ("pinned_stocks", "observe_stocks", "portfolio", "revenue_override", "dividend_override",
              "bigholder_override", "intelligence_pool", "analysis_history"):
        if k in cloud and cloud[k]:
            st.session_state[k] = (_clean_symbol_keyed_dict(cloud[k]) if k in _symbol_keyed else cloud[k])
    return True


# ==============================================================================
# 【資安補強 2026-10-05，總指揮官指示】第二組密碼(viewer)完整唯讀防護
# ------------------------------------------------------------------------------
# 原本 viewer 只有 8 個按鈕被 is_admin() 擋住，其餘 77 個按鈕與約 12 處 Supabase 寫入都沒擋。
# 這裡用「集中式、預設拒絕」補強，不必逐一修改幾十個呼叫點：
#   1) UI 層：viewer 登入時，st.button/form_submit_button/file_uploader/download_button
#      只有「唯讀白名單」內的按鈕可按，其餘一律 disabled（按不下去、也回傳 False）。
#   2) 資料層：Supabase client 外包一層代理，viewer 的 insert/update/upsert/delete/rpc 只允許
#      「系統快取/日誌表」（白名單），其餘一律不送出。
#   3) 本機狀態檔(save_local_db_isolated)與 GitHub 遠端觸發：viewer 一律拒絕。
# 判斷「目前是不是 viewer」只看 Streamlit session 的 user_role；沒有 session 的背景執行緒
# 看不出身分，仍只能寫入白名單內的快取/日誌表之外的情況由 UI 層與各函式守門負責（已知限制）。
# ==============================================================================
# 【R66】唯讀／身分不明只能新增日誌；公開快取僅限「開盤前預熱」這個由伺服器 token 驗證、沒有使用者輸入的流程。
VIEWER_LOG_TABLES = frozenset({"perf_log", "data_source_health_log"})
PREHEAT_CACHE_TABLES = frozenset({"warcard_cache", "live_quote_cache", "app_data_cache"})
VIEWER_WRITABLE_TABLES = VIEWER_LOG_TABLES | PREHEAT_CACHE_TABLES   # ui_selftest 判讀用的聯集
# viewer 可按的按鈕：只做「查詢/計算/重新整理/顯示」，不改資料、不呼叫付費 AI、不觸發排程。
VIEWER_BUTTON_ALLOW = (
    "登出", "強制重整畫面", "重新從雲端還原", "查詢", "計算", "開始篩選", "執行回測", "執行完整濾網回測",
    "K線圖", "查看", "重新整理", "重新查詢", "立即檢查所有資料源", "匯出戰卡純文字", "取消", "預覽", "試算",
)
VIEWER_BLOCKED_LOG = []   # 最近被擋下的動作（診斷用，最多保留200筆）


# 【2026-12-23 資料隔離 R65】唯讀帳號會給外部人員。原則：預設拒絕——只有管理者（或明示宣告的可信排程）全權；
# 唯讀與身分不明一律只能讀「列明的公開行情／公開市場分析欄位」，只能新增/覆蓋公開快取與日誌。
# 沒列在下面的表、欄位、快取鍵、設定鍵、RPC，一律只給管理者。
_c = lambda s_: frozenset(s_.split())
VIEWER_PUBLIC_COLUMNS = {
    # 交易所／集保／公開資訊觀測站／投信公告等公開資料
    "inst_holding": _c("date symbol foreign_buy trust_buy dealer_buy margin big_holder big_holder_date"),
    "twse_market_snapshot": _c("trade_date symbol f_buy t_buy d_buy margin_diff pe dividend_yield pb_ratio source created_at rev_yoy rev_mom "
                               "revenue_ym close_price trading_value trading_volume margin_balance margin_limit short_balance short_diff"),
    "official_open_data": _c("id dataset data_date symbol payload source_url created_at"),
    "big_holder_history": _c("code date percent"),
    "big_holder_weekly": _c("id symbol week_date ratio_pct created_at small_holder_pct"),
    "broker_flows": _c("id symbol log_date broker_name buy_shares sell_shares net_shares created_at avg_price broker_code pct_of_volume"),
    "tpex_broker_top": _c("log_date symbol stock_name stock_rank firm firm_rank buy_shares sell_shares updated_at"),
    "mops_events": _c("id ev_key ev_date ev_time market symbol name subject clause category direction importance event_date body_excerpt fetched_at"),
    "mops_financial_snapshot": _c("id symbol year_roc season quarter_end_date disclosure_date_est revenue gross_profit operating_income net_income "
                                  "eps market scraped_at total_assets total_liabilities current_assets current_liabilities equity_total debt_ratio"),
    "news_items": _c("id url_hash source title url published_at symbols ai_ok fetched_at summary"),
    "etf_dividend_events": _c("symbol ex_date cash_per_unit pay_date pay_date_estimated source updated_at"),
    "etf_dividend_result": _c("symbol ex_date cash before_price after_price kind source updated_at"),
    "etf_holdings": _c("symbol as_of stock_name stock_code weight shares source created_at"),
    "etf_master": _c("symbol name market last_price price_date freq updated_at first_seen listed_date active div_income_ratio price_1y "
                     "price_1y_date vol_1y mdd_1y sharpe_1y beta_1y aum_twd units_out aum_date holdings_date holdings_source"),
    "etf_price_daily": _c("symbol trade_date close source updated_at"),
    "stock_shares_outstanding": _c("symbol shares updated_at last_attempt_at"),
    # 【R73】價格大幅跳動清單與查證結果（公開行情＋公開來源網址）；唯讀缺它會把未查證的價格算進組合回測
    "etf_price_jumps": _c("symbol prev_date jump_date prev_close close"),
    "etf_price_qc": _c("symbol jump_date status factor source_url evidence"),
    "intraday_5min_bars": _c("id symbol trade_date bar_time open high low close volume sample_count created_at outer_volume inner_volume"),
    "live_quote_cache": _c("symbol price quote_time quote_date change_pct open high low prev_close updated_at"),
    # 由公開資料算出的市場面分析（不含持倉、成本、損益）
    "broker_style_daily": _c("symbol log_date verdict top15_buy flip_buy build_buy foreign_buy other_buy flip_pct build_pct foreign_pct flip_sell "
                             "build_sell build_net_win hist_days detail updated_at"),
    "factor_snapshot": _c("id trade_date symbol f_ma_position f_foreign_buy f_volume_ratio f_open_high_close_low f_buffer_pct f_landmine "
                          "f_ma_compression_breakout f_institutional_resonance f_institutional_persistence f_revenue_momentum "
                          "total_score_default_weight created_at"),
    "market_signal_snapshot": _c("trade_date symbol score reasons created_at"),
    "smart_money_candidates": _c("id trade_date symbol patterns turnover_pct vol_ratio_5d created_at trading_value inst_net_5d foreign_streak "
                                 "trust_streak shares above_ma20 above_ma60 broke_20d_high rev_yoy"),
    "overnight_scan_results": _c("symbol scan_date matched_commands score name price card_snapshot sig peq"),
    "premarket_outcome": _c("brief_date symbol category direction score close_prev ret_1d ret_5d updated_at"),
    "financial_health_snapshot": _c("id symbol scan_quarter scan_date quarter_date gross_margin roe cash_quality cash_quality_note created_at "
                                    "updated_at debt_ratio interest_coverage free_cash_flow risk_score risk_level current_ratio"),
    "industry_pe_stats": _c("industry median_pe sample_count updated_date created_at"),
    "industry_revenue_stats": _c("industry yoy_mean yoy_median sample_count updated_date created_at"),
    # 戰卡快取：計算函式只用公開行情與觀察清單，不讀持倉或內部研究表（見 test_viewer_isolation_r65）
    "warcard_cache": _c("symbol trade_date is_full payload computed_at"),
}
# 內容混合的表：欄位清單之外，另外限制可讀的鍵值或逐列遮蔽
VIEWER_PUBLIC_COLUMNS.update({
    "app_data_cache": _c("cache_key value updated_at"),
    "system_config": _c("config_key config_value updated_at"),
    "user_state": _c("state_key state_value updated_at"),
    "premarket_brief": _c("brief_date generated_at sent_at status brief supplement supplement_sent_at"),
})
VIEWER_READABLE_TABLES = frozenset(VIEWER_PUBLIC_COLUMNS)
VIEWER_CACHE_PREFIXES = ("revenue:", "dividend_fallback:", "pe_hist:", "overnight_macro_last_good")
VIEWER_CONFIG_KEYS = frozenset({
    "div_yield_min", "boot_refill_days", "warcard_cache_enabled", "trail_stop_enabled", "trail_stop_mult",
    "trail_stop_activate_mult", "rotation_scan_cache", "taiex_last",
    "industry_map_backup_cache", "mis_circuit_breaker_enabled", "etf_corp_actions_v1",
    "etf_no_trade_v1", "sector_map_v1",
    "etf_price_sync_state_v1",   # 【R73】各 ETF 最後同步日（公開市場資料）；缺它唯讀的股債配置會誤報沒有價格
})
# 依查詢條件放行：(欄位, 允許判斷)。沒帶這個條件的查詢一律回空。
VIEWER_KEYED_TABLES = {
    "system_config": ("config_key", lambda k: k in VIEWER_CONFIG_KEYS),
    "app_data_cache": ("cache_key", lambda k: str(k or "").startswith(VIEWER_CACHE_PREFIXES)),
}
# 唯讀／身分不明可寫的只有這些（只准 insert／upsert，不准 update／delete）
VIEWER_WRITE_METHODS = ("insert", "upsert")
_TL = threading.local()   # 把呼叫端身分帶進 _sb_safe 的工作執行緒
_TRUSTED_PROCESS = False


def declare_trusted_process():
    """排程／維護腳本明示自己是可信程序。只在沒有網頁伺服器的程序內有效。"""
    global _TRUSTED_PROCESS
    _TRUSTED_PROCESS = True


def _runtime_exists():
    try:
        from streamlit import runtime
        return runtime.exists()
    except Exception:
        return True   # 判斷不出來就當作網頁程序（fail closed）


def _current_role():
    """'admin'／'viewer'／None（判斷不出來）。"""
    role = getattr(_TL, "role", None)
    if role is not None:
        return role
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        if get_script_run_ctx() is None:
            return None
        return st.session_state.get("user_role") or None
    except Exception:
        return None


def _is_preheat():
    """目前是否為開盤前預熱（唯讀身分＋伺服器驗過 token 的 session）。"""
    if getattr(_TL, "preheat", False):
        return True
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        if get_script_run_ctx() is None:
            return False
        return bool(st.session_state.get("_preheat_mode")) and st.session_state.get("user_role") == "viewer"
    except Exception:
        return False


def carry_identity(fn):
    """把目前身分帶進之後在其他執行緒執行的 callback。"""
    role, preheat = _current_role(), _is_preheat()

    def run(*a, **k):
        old = (getattr(_TL, "role", None), getattr(_TL, "preheat", False))
        _TL.role, _TL.preheat = role, preheat
        try:
            return fn(*a, **k)
        finally:
            _TL.role, _TL.preheat = old
    return run


def _full_read_access():
    """管理者，或明示宣告的可信排程。身分不明一律不是。"""
    role = _current_role()
    return role == "admin" or (role is None and _TRUSTED_PROCESS and not _runtime_exists())


def is_readonly_session():
    """目前這個呼叫是不是 viewer（唯讀）。"""
    return _current_role() == "viewer"


_SYMBOL_RE = re.compile(r"^[0-9]{4,6}[A-Z]?$")
_PLAIN_RE = re.compile(r"^[0-9月年/\-: T.%+]{0,32}$")
_OVERRIDE_FIELDS = ("ts", "date", "ratio", "mom", "yoy", "month")


def _public_watchlist(v):
    """觀察／釘選清單：只留股票代號，自由文字標籤一律換掉。"""
    if not isinstance(v, dict):
        return {}
    return {k: "觀察清單" for k in v if isinstance(k, str) and _SYMBOL_RE.match(k)}


def _public_override(v):
    """人工覆寫值：只留股票代號與數值／日期欄位。"""
    if not isinstance(v, dict):
        return {}
    out = {}
    for k, d in v.items():
        if isinstance(k, str) and _SYMBOL_RE.match(k) and isinstance(d, dict):
            out[k] = {f: x for f, x in d.items() if f in _OVERRIDE_FIELDS
                      and (isinstance(x, (int, float)) or (isinstance(x, str) and _PLAIN_RE.match(x)))}
    return out


_USER_STATE_PUBLIC = {"pinned_stocks": _public_watchlist, "observe_stocks": _public_watchlist, "revenue_override": _public_override,
                      "dividend_override": _public_override, "bigholder_override": _public_override}


def _redact_user_state(row):
    v = row.get("state_value")
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except Exception:
            v = None
    clean = {k: f(v[k]) for k, f in _USER_STATE_PUBLIC.items() if k in v} if isinstance(v, dict) else {}
    return dict(row, state_value=clean)


_BRIEF_KEYS = ("date", "generated_hm", "ai_status", "regime_line", "us_line", "attribution", "podcast", "n_new_events")
_PICK_KEYS = ("symbol", "name", "bias", "own", "rank_score", "sector", "why", "risk", "tech", "ai_direction",
              "card_signal", "card_score", "card_align", "events")


def _redact_brief_part(part):
    """早盤簡報：只保留列明的公開欄位；持倉個股、持倉提醒、AI 總評與新聞挑選都不給。"""
    if not isinstance(part, dict):
        return {}
    out = {k: part[k] for k in _BRIEF_KEYS if k in part}
    if "picks" in part:
        out["picks"] = [{k: p[k] for k in _PICK_KEYS if k in p} for p in (part["picks"] or []) if not p.get("own")]
    if isinstance(part.get("calendar"), dict):
        out["calendar"] = {k: part["calendar"][k] for k in ("exdiv", "disposal", "notice", "meetings") if k in part["calendar"]}
    return out


def _redact_brief(row):
    out = dict(row)
    for k in ("brief", "supplement"):
        if k in out:
            out[k] = _redact_brief_part(out[k])
    return out


# 【R66】戰卡是整包 JSON：唯讀只拿列明的欄位；巢狀內容再剔除持倉／成本類鍵；釘選標籤一律換掉。
CARD_PUBLIC_KEYS = _c("""above_all_ma atk_zone atr_val bb_upper bias_val big_holder big_holder_date buffer_pct
    cheap_price closing_strength code color_border d_buy d_val day_trader_ratio day_trading def_line def_price
    detected_patterns disposal_risk div_display div_yield dream_price eps eps_source error f_10d f_10d_pct f_5d f_5d_pct f_buy
    f_pct f_vwap fair_price future gain has_margin hi20_break high_20 high_today intraday_str is_first_red is_red
    is_yesterday_strong k_val kd_cross_today kdj_str landmine latest_db_date limit_up_close low_today ma20 ma5 ma60
    ma60_rising ma_converge_prev macd_color macd_str manual_div_mode manual_mode margin_diff margin_regime mf_cost
    mkt_bull name near_ma20_pct ok open_today past pe pe_extreme pe_hist_ok pe_p25 pe_p50 pe_p75 pe_percentile pe_quality
    prev_close price price_date price_is_stale pullback_health reason reasons rebound_health records rev_cycle_up
    rev_mom rev_month rev_ok rev_yoy rsi_dual rsi_val score season_end_warning signal_bg signal_text sparkline_html
    t_10d t_10d_pct t_5d t_5d_pct t_buy t_pct t_vwap today_up trail_active trail_stop trend_gate trend_regime uptrend
    uptrend_prev value_score vol vol_5d_mean vol_change_str vol_ratio vol_ratio_label volume_followthrough warning
    weekly weekly_trend_gate""")
NEUTRAL_PIN_LABEL = "手動強制加入"
_PRIVATE_NESTED = re.compile(r"cost|pnl|profit|portfolio|holding|note|capital|entry|ent_p|lots|blood_line|secret", re.I)


def _scrub_nested(v):
    if isinstance(v, dict):
        return {k: _scrub_nested(x) for k, x in v.items() if not _PRIVATE_NESTED.search(str(k))}
    if isinstance(v, list):
        return [_scrub_nested(x) for x in v]
    return v


def _public_card(card):
    if not isinstance(card, dict):
        return None
    out = {k: _scrub_nested(v) for k, v in card.items() if k in CARD_PUBLIC_KEYS}
    if "blood_line" in card:
        out["blood_line"] = NEUTRAL_PIN_LABEL
    return out


def _redact_warcard(row):
    if "payload" in row:
        try:
            card = _public_card(json.loads(row["payload"]))
        except (TypeError, ValueError):
            card = None
        row["payload"] = None if card is None else json.dumps(card, allow_nan=True, ensure_ascii=False)
    return row


def _redact_scan(row):
    if "card_snapshot" in row:
        row["card_snapshot"] = _public_card(row["card_snapshot"])
    return row


_VIEWER_ROW_FILTERS = {"user_state": _redact_user_state, "premarket_brief": _redact_brief,
                       "warcard_cache": _redact_warcard, "overnight_scan_results": _redact_scan}


def _public_row(name, row):
    allowed = VIEWER_PUBLIC_COLUMNS[name]
    row = {k: v for k, v in row.items() if k in allowed}
    flt = _VIEWER_ROW_FILTERS.get(name)
    return flt(row) if flt else row


class _Rows:
    def __init__(self, data, count=None):
        self.data = data
        self.count = count if count is not None else (len(data) if isinstance(data, list) else None)


class _ReadQuery:
    """包住 select 查詢鏈，執行當下依身分決定給全部、公開欄位、或空結果。"""

    def __init__(self, builder, name, key=None):
        self._b, self._name, self._key = builder, name, key

    def __getattr__(self, n):
        attr = getattr(self._b, n)
        if not callable(attr):
            return _ReadQuery(attr, self._name, self._key) if hasattr(attr, "execute") else attr

        def f(*a, **k):
            column = VIEWER_KEYED_TABLES.get(self._name, (None,))[0]
            key = a[1] if (n == "eq" and len(a) > 1 and a[0] == column) else self._key
            res = attr(*a, **k)
            return _ReadQuery(res, self._name, key) if hasattr(res, "execute") or res is self._b else res
        return f

    def execute(self, *a, **k):
        if _full_read_access():
            return self._b.execute(*a, **k)
        name = self._name
        allowed = name in VIEWER_PUBLIC_COLUMNS
        if name in VIEWER_KEYED_TABLES:
            allowed = self._key is not None and (VIEWER_KEYED_TABLES[name][1](self._key) or (
                # preheat_token 只在登入前（身分未定）比對用
                name == "system_config" and self._key == "preheat_token" and _current_role() is None))
        if not allowed:
            return _Rows([])
        res = self._b.execute(*a, **k)
        data = res.data
        if isinstance(data, dict):
            return _Rows(_public_row(name, data))
        return _Rows([_public_row(name, r) for r in (data or [])], getattr(res, "count", None))


def scrub_private_session():
    """唯讀 session 不得留有持倉等私人資料（容器上的本機存檔、前一位登入者殘留）。"""
    if st.session_state.get("user_role", "") == "admin":
        return
    for k in ("portfolio", "intelligence_pool", "analysis_history"):
        st.session_state[k] = {}
    # 本機存檔可能帶著管理者的自由文字標籤，一併清成公開版本
    for k, f in _USER_STATE_PUBLIC.items():
        if k in st.session_state:
            st.session_state[k] = f(st.session_state[k])
    for k in ("pf_full_compute_cache", "nightly_report_cache", "single_ai_report"):
        st.session_state.pop(k, None)


def _note_viewer_block(kind, what):
    try:
        VIEWER_BLOCKED_LOG.append((kind, str(what)[:80]))
        del VIEWER_BLOCKED_LOG[:-200]
        print(f"[viewer-guard] 擋下唯讀帳號的動作：{kind} {str(what)[:80]}")
    except Exception:
        pass


class _BlockedQuery:
    """被擋下的寫入回傳這個空結果，讓呼叫端的 .eq().execute() 鏈不會爆例外。"""
    data = []
    count = None

    def __getattr__(self, _n):
        return lambda *a, **k: self

    def execute(self, *a, **k):
        return self


def _public_write_allowed(name, method, payload):
    """唯讀／身分不明的寫入：只准新增日誌；預熱流程另准新增/覆蓋公開快取。"""
    if name in VIEWER_LOG_TABLES:
        return method == "insert"
    if method not in VIEWER_WRITE_METHODS or name not in PREHEAT_CACHE_TABLES or not _is_preheat():
        return False
    if name == "app_data_cache":
        rows = payload if isinstance(payload, list) else [payload]
        ok = VIEWER_KEYED_TABLES["app_data_cache"][1]
        return all(isinstance(r, dict) and ok(r.get("cache_key")) for r in rows)
    return True


class _ViewerGuardedTable:
    def __init__(self, builder, name):
        self._b = builder
        self._name = name

    def _guard(self, method, *a, **k):
        if not _full_read_access() and not _public_write_allowed(self._name, method, a[0] if a else k.get("json")):
            _note_viewer_block(f"supabase.{method}", self._name)
            return _BlockedQuery()
        return getattr(self._b, method)(*a, **k)

    def select(self, *a, **k):
        return _ReadQuery(self._b.select(*a, **k), self._name)

    def insert(self, *a, **k):
        return self._guard("insert", *a, **k)

    def update(self, *a, **k):
        return self._guard("update", *a, **k)

    def upsert(self, *a, **k):
        return self._guard("upsert", *a, **k)

    def delete(self, *a, **k):
        return self._guard("delete", *a, **k)

    def __getattr__(self, n):
        if not _full_read_access():
            raise AttributeError(n)
        return getattr(self._b, n)


class ViewerGuardedClient:
    """包住 supabase client：非管理者只能讀公開欄位、寫公開快取/日誌；RPC 與其他介面一律不開放。"""

    def __init__(self, client):
        self._c = client

    def table(self, name):
        return _ViewerGuardedTable(self._c.table(name), name)

    def from_(self, name):
        return self.table(name)

    def rpc(self, fn, *a, **k):
        if not _full_read_access():
            _note_viewer_block("supabase.rpc", fn)
            return _BlockedQuery()
        return self._c.rpc(fn, *a, **k)

    def __getattr__(self, n):
        if not _full_read_access():
            raise AttributeError(n)
        return getattr(self._c, n)


def _viewer_label_allowed(label):
    lab = str(label)
    return any(w in lab for w in VIEWER_BUTTON_ALLOW)


def install_viewer_guards():
    """安裝 UI 層守門（整個 process 只裝一次；每次呼叫時才依當下 session 角色判斷）。"""
    if getattr(st, "_viewer_guard_installed", False):
        return
    from streamlit.delta_generator import DeltaGenerator

    def _wrap_button(orig, is_method, kind):
        def f(*args, **kwargs):
            if is_method:
                self_, rest = args[0], args[1:]
            else:
                self_, rest = None, args
            label = rest[0] if rest else kwargs.get("label", "")
            if kind == "download_button" and not _full_read_access():
                _note_viewer_block("ui.download_button", label)
                return False
            if is_readonly_session() and (kind in ("file_uploader", "download_button") or not _viewer_label_allowed(label)):
                _note_viewer_block(f"ui.{kind}", label)
                kwargs["disabled"] = True
                kwargs["help"] = "唯讀帳號不可使用這個功能"
                out = orig(*args, **kwargs)
                return None if kind == "file_uploader" else (False if kind != "download_button" else out)
            return orig(*args, **kwargs)
        return f

    for kind in ("button", "form_submit_button", "file_uploader", "download_button"):
        orig_dg = getattr(DeltaGenerator, kind, None)
        if orig_dg is not None:
            setattr(DeltaGenerator, kind, _wrap_button(orig_dg, True, kind))
        orig_st = getattr(st, kind, None)
        if orig_st is not None:
            setattr(st, kind, _wrap_button(orig_st, False, kind))
    st._viewer_guard_installed = True



def is_admin():
    """
    【R98續70新增】判斷目前登入身分是不是總指揮官等級——viewer角色
    (例如Playwright自動化診斷腳本、未來要開放的唯讀訪客)呼叫這個函式
    會回傳False，UI各處可以用這個結果決定要不要隱藏/disable「會修改
    資料」的按鈕。沒有登入過（理論上不該發生，因為require_login()會
    先擋住）或角色標記遺失時，保守回傳False（寧可誤擋住admin一次要求
    重新登入，也不要誤放行viewer去動到不該碰的功能）。
    """
    return st.session_state.get('user_role', '') == 'admin'


def get_active_fm_token():
    idx = st.session_state.get('active_key_index', 0) % max(1, len(FINMIND_TOKENS))
    return FINMIND_TOKENS[idx]


def attach_live_quotes(cards_map, fetch_intraday_extras=False):
    """
    【V160 Round38 新增】幫一批已經算好的戰卡（持倉/雷達/觀察）疊加「即時報價」
    顯示層，解決總指揮官反映的「戰卡股價跟不上盤中變化」問題。

    【R96架構調整】原本用一個全域的側邊欄「波段/當沖模式」開關，決定要不要
    多查VWAP/9:30三關這兩項需要額外Supabase查詢的資料——總指揮官實測後
    指出：這樣切換「兩者資料沒有太大變化」，因為五檔/反彈健康度/流動性
    這些當沖真正需要的東西，本來就不受這個開關影響、任何時候都會顯示。
    真正該用開關控制的，其實是「現在是在看戰情速覽這種大批量表格，還是
    在看單一檔的完整戰卡」——前者要快、後者不在乎多查一點。這裡改成由
    呼叫端明確傳入fetch_intraday_extras（不是猜的、不是全域狀態），
    True時才會多查VWAP/9:30三關；戰情速覽這種大批量呼叫維持False（快），
    查看單一檔完整戰卡的呼叫端傳True（資料完整）。拿掉全域模式開關後，
    不用再擔心「使用者忘記切換模式」這種問題。

    刻意設計：只加 live_price/live_time/live_change_pct 這幾個新欄位，
    **完全不動 c['price']/c['gain'] 這些既有欄位**——那些是技術指標、評分、
    出場檢查、模擬倉損益在用的，這次的問題只是「顯示跟不上」，不是「判斷邏輯
    要即時」，動了判斷用的價格反而會帶來新的風險（例如評分算出來的分數突然
    跟畫面上其他還沒更新的東西對不上）。即時報價純粹是多顯示一行給你看，
    不影響任何決策計算。

    只有一次批次網路呼叫（不管幾檔股票），符合證交所端點的頻率限制考量。

    【R92修復】總指揮官回報：一次查8檔，即時報價只有2檔查得到，按重新整理
    也不會補齊。查出根因：原本_EXT_HINT.get(code)沒有值時，直接猜"tse"
    （預設多數股票是上市）——如果那檔股票其實是上櫃(otc)，猜錯的話對
    TWSE MIS查詢會用錯交易所前綴，那一檔就完全查不到資料，而_EXT_HINT
    只有在「該股票剛好在別的地方走過yfinance fallback路徑」時才會被動
    補上，不是每次都會發生，這解釋了「重新整理也不會補齊」——因為問題
    根本不是網路暫時失敗，是猜錯之後這次呼叫本來就查不到。

    改成優先查fetch_listed_only_codes()（已經是快取6小時的既有資料集，
    不用多打API）：在這個集合裡→確定是上市(tse)；不在→視為上櫃(otc)，
    不再靠運氣猜。_EXT_HINT仍然保留當作次要來源（例如興櫃股不在
    fetch_listed_only_codes的上市清單裡，但可能之前yfinance fallback時
    已經正確判斷過）。
    """
    if not cards_map:
        return cards_map
    try:
        _listed_set = fetch_listed_only_codes()
    except Exception as e:
        print(f"[attach_live_quotes-診斷] fetch_listed_only_codes失敗，退回_EXT_HINT猜測："
              f"{type(e).__name__}: {e}")
        _listed_set = set()
    pairs = []
    for code in cards_map:
        if _listed_set:
            ex = "tse" if code in _listed_set else "otc"
        else:
            # fetch_listed_only_codes整個抓失敗時的保底：退回原本的_EXT_HINT
            # 猜測法，總比完全不查好，但誠實承認這種情況下準確度較低。
            _hint = _EXT_HINT.get(code)
            ex = "otc" if _hint == ".TWO" else "tse"
        pairs.append((code, ex))
    # 【R96新增，診斷用】總指揮官反映部分股票的即時報價長期顯示"—"，懷疑
    # 是交易所判斷錯誤——這裡把這次批次查詢用的tse/otc完整記錄下來，跟
    # fetch_twse_mis_batch內部「這批完全沒回應」的診斷log對照，就能直接
    # 確認是不是判斷錯了：如果某代號這裡猜tse、但那個代號其實是otc股，
    # 這批查詢對TWSE伺服器來說等於查一個根本不存在的組合，會落在
    # 「完全沒回應」那個分支，兩邊log的代號應該要能對得上。
    print(f"[attach_live_quotes-診斷] 本次交易所判斷（前20筆）：{pairs[:20]}"
          f"{'...(還有' + str(len(pairs)-20) + '筆)' if len(pairs) > 20 else ''}")
    try:
        _lq_t0 = time.time()
        live, _mis_stats = _get_live_quotes_pair_cached(pairs)
        # 【R98續R6】即時報價計時寫進 perf_log，供離線分析報價延遲。
        # 【R98續R6新增】detail多帶mis=成功/嘗試——這是判斷MIS斷路器前提
        # (MIS是否真的長期低成功率)所需的關鍵數據，_mis_stats為None代表
        # 這次全部命中15秒內的逐檔快取、沒有觸發新查詢，沒有新樣本可報告。
        _detail = f"hits={len(live)}/{len(pairs)}"
        if _mis_stats:
            _detail += f"|mis={_mis_stats.get('success')}/{_mis_stats.get('attempted')}"
        log_perf("live_quotes", (time.time() - _lq_t0) * 1000.0,
                 n_items=len(pairs), detail=_detail)
    except Exception as e:
        print(f"[戰卡即時報價] 批次抓取失敗：{e}")
        live = {}
    # 【R95續14修復】查不到「這一刻」成交時，退回沿用「上一次真的查到」的
    # 那筆資料(含真實時間戳，不是冒充現在)，不再直接顯示「—」誤會成沒資料。
    # 快取存在session_state，跟著瀏覽器session活。
    _last_cache = st.session_state.setdefault('_last_live_quote_cache', {})
    # 【R97續4新增，總指揮官要求：冷啟動也能秒補上一筆】_last_cache是
    # session_state，container剛重開機/使用者第一次進站時是空的，這種
    # 情況下即使上一個使用者一分鐘前才成功抓過同一檔，這次還是會顯示
    # "—"，要重新輪詢到才會補上。這裡加一層跨session的持久化快取
    # (live_quote_cache表)——只對這次session_state裡完全沒有的代號才
    # 查(避免每次都多打Supabase)，查到就當退回值使用，並標記
    # live_is_carried_persistent=True（跟同session內的⏳沿用要分開標示，
    # 這筆可能是幾分鐘前甚至上一個交易時段的資料，可信度更低，要更明顯
    # 提醒使用者這不是「這個session剛查到過」那麼新鮮）。
    _persistent_cache = {}
    if SUPABASE_CONN is not None:
        _need_persistent = [c for c in cards_map if c not in _last_cache]
        if _need_persistent:
            try:
                _pc_res = (SUPABASE_CONN.table("live_quote_cache")
                          .select("symbol,price,quote_time,quote_date,change_pct,"
                                  "open,high,low,prev_close,updated_at")
                          .in_("symbol", _need_persistent).execute())
                for _row in (_pc_res.data or []):
                    _persistent_cache[_row['symbol']] = _row
            except Exception as e:
                print(f"[即時報價-持久化快取] 批次查詢失敗（不影響其他功能，退回原本"
                      f"「—」的誠實顯示）：{type(e).__name__}: {e}")
    _persistent_writeback = []   # 這次成功查到的，迴圈跑完後一次批次寫回，不逐檔寫
    # 【R96新增，Step 5五檔節奏】跟即時報價共用同一批網路請求，fetch_twse_
    # mis_batch已多回傳bids/asks。prev_bids存session_state供is_thickening
    # 判斷墊高趨勢。
    _prev_bids_cache = st.session_state.setdefault('_prev_order_book_bids', {})

    # 【R96新增，累積清單第7項】批次查詢今天的5分K bars供VWAP計算，一次
    # IN查詢不逐檔查。
    # 【R96修復，效能回歸bug，見開發歷程.md】原本沒限定只在需要時才查，
    # 是速覽變慢的根因，改用fetch_intraday_extras參數控制。
    _bars_by_code = {}
    if SUPABASE_CONN is not None and cards_map and fetch_intraday_extras:
        try:
            _today_str = get_current_or_last_trading_date()
            _res = (SUPABASE_CONN.table("intraday_5min_bars")
                    .select("symbol,bar_time,open,high,low,close,volume,outer_volume,inner_volume")
                    .eq("trade_date", _today_str)
                    .in_("symbol", list(cards_map.keys()))
                    .execute())
            for row in (_res.data or []):
                _bars_by_code.setdefault(row['symbol'], []).append(row)
        except Exception as e:
            print(f"[VWAP] 批次查詢5分K失敗：{e}")

    # 【R96新增】批次查詢今天的5分K三關（查15）判斷結果，system_scheduler.py
    # 算好寫進Supabase，這裡只讀取。同樣只在fetch_intraday_extras=True時查，
    # 一次IN查詢拿齊全部代號。
    _gate_results_by_code = {}
    if SUPABASE_CONN is not None and cards_map and fetch_intraday_extras:
        try:
            _today_str = get_current_or_last_trading_date()
            _gres = (SUPABASE_CONN.table("intraday_gate_results")
                    .select("symbol,direction,overall_verdict,overall_label,gate1_verdict,gate2_verdict,gate3_verdict,detail")
                    .eq("trade_date", _today_str)
                    .in_("symbol", list(cards_map.keys()))
                    .execute())
            for row in (_gres.data or []):
                _gate_results_by_code[row['symbol']] = row
        except Exception as e:
            print(f"[9:30三關-讀取] 批次查詢失敗：{e}")

    # 【2026-10-05 新增】分點型態（隔日沖型 vs 建倉型）：排程算好寫進 broker_style_daily，這裡一次批次讀回
    # （含近5日趨勢），戰卡顯示區塊與戰情速覽「分點」欄共用。取代已取消的「隔日沖候選／持倉」。
    # 不受 fetch_intraday_extras 控制（速覽也要顯示），5 分鐘進程內快取，查詢失敗回 {} 不影響其他功能。
    _broker_style_by_code = {}
    if SUPABASE_CONN is not None and cards_map:
        try:
            _broker_style_by_code = load_broker_style_map(list(cards_map.keys()))
        except Exception as e:
            print(f"[分點型態-讀取] 批次查詢失敗：{e}")

    _events_by_code = {}
    if SUPABASE_CONN is not None and cards_map:
        try:
            _events_by_code = load_recent_events_map(list(cards_map.keys()))
        except Exception as e:
            print(f"[事件時間軸-讀取] 批次查詢失敗：{e}")

    for code, c in cards_map.items():
        c['recent_events'] = _events_by_code.get(code)
        # 【R96新增，當沖模式】不管這次即時報價有沒有查到（q是否為None），
        # 9:30三關的結果都先掛上去——那是排程另外算好的，不依賴這次即時
        # 報價成不成功。
        c['intraday_gate'] = _gate_results_by_code.get(code)
        c['broker_style'] = _broker_style_by_code.get(code)
        q = live.get(code)
        if q and q.get('ok'):
            # 這次真的查到最新成交，用最新的，同時更新快取供下次沒查到時沿用。
            c['live_price'] = q['price']
            c['live_time'] = q.get('time', '')
            c['live_date'] = q.get('date', '')
            c['live_change_pct'] = q.get('change_pct')
            c['live_is_carried'] = False
            # 【R97修復，見開發歷程.md「開高低對不上排查」章節】總指揮官
            # 實測抓到：yfinance的每日資料在盤中對某些股票會慢一整天才
            # 更新，導致open_today/high_today/low_today/prev_close這幾個
            # 欄位(算法是拿hist最後一列當「今天」)實際上顯示的是前一天的
            # 資料，跟真實奇摩股市的今天開高低對不起來。這裡即時報價本來
            # 就有真正即時的open/high/low/prev_close欄位(來自mis.twse.com.tw
            # 這個真正即時的來源)，查到的話優先覆蓋這幾格，不再讓它們
            # 依賴容易延遲一整天的yfinance每日資料——跟「即時價優先於
            # 決策基準價」是同一個道理，只是這次補齊到開高低這幾格。
            if q.get('open') is not None:
                c['open_today'] = q['open']
            if q.get('high') is not None:
                c['high_today'] = q['high']
            if q.get('low') is not None:
                c['low_today'] = q['low']
            if q.get('prev_close') is not None:
                c['prev_close'] = q['prev_close']
            _last_cache[code] = {
                'price': q['price'], 'time': q.get('time', ''),
                'date': q.get('date', ''), 'change_pct': q.get('change_pct'),
                'open': q.get('open'), 'high': q.get('high'),
                'low': q.get('low'), 'prev_close': q.get('prev_close'),
            }
            # 【R97續4新增】這次真的查到，順便累積供迴圈跑完後批次寫回
            # live_quote_cache，供下一個冷啟動的session/使用者沿用。
            _persistent_writeback.append({
                'symbol': code, 'price': q['price'], 'quote_time': q.get('time', ''),
                'quote_date': q.get('date', ''), 'change_pct': q.get('change_pct'),
                'open': q.get('open'), 'high': q.get('high'),
                'low': q.get('low'), 'prev_close': q.get('prev_close'),
                'updated_at': datetime.now(TAIPEI_TZ).isoformat(),
            })
            try:
                _bids, _asks = q.get('bids', []), q.get('asks', [])
                # 【R96新增，內外盤成交比率】用_bars_by_code(前面已批次
                # 查過)加總outer_volume/inner_volume，補完附件38的完整判斷。
                # 沒有內外盤資料時函式自動退回只看掛單厚度的partial版本。
                _today_bars_for_ob = _bars_by_code.get(code)
                _outer_sum = _inner_sum = None
                if _today_bars_for_ob:
                    _outer_sum = sum(float(b.get('outer_volume') or 0) for b in _today_bars_for_ob)
                    _inner_sum = sum(float(b.get('inner_volume') or 0) for b in _today_bars_for_ob)
                c['order_book'] = evaluate_order_book_pressure(
                    _bids, _asks, prev_bids=_prev_bids_cache.get(code),
                    outer_volume=_outer_sum, inner_volume=_inner_sum)
                if _bids:
                    _prev_bids_cache[code] = _bids
            except Exception as e:
                print(f"[attach_live_quotes-診斷] {code} 五檔買盤結構計算失敗：{type(e).__name__}: {e}")
                c['order_book'] = None
            # 【R96新增，累積清單第9項】今日流動性過濾器——跟五檔共用
            # 同一次請求，用即時累計量對比戰卡已算好的vol_5d_mean。
            try:
                c['liquidity'] = evaluate_today_liquidity_by_avg(
                    q.get('volume_cum'), c.get('vol_5d_mean'))
            except Exception as e:
                print(f"[attach_live_quotes-診斷] {code} 今日流動性計算失敗：{type(e).__name__}: {e}")
                c['liquidity'] = None
            # 【R96新增，累積清單第7項】Step 1收盤強弱升級版——用今天的
            # 5分K反推近似VWAP，跟原本的高低區間百分位是互補的兩種角度。
            try:
                _today_bars = _bars_by_code.get(code)
                _vwap = calc_intraday_vwap_from_bars(_today_bars) if _today_bars else None
                c['vwap_position'] = evaluate_vwap_position(q.get('price'), _vwap)
            except Exception as e:
                print(f"[attach_live_quotes-診斷] {code} VWAP位置計算失敗：{type(e).__name__}: {e}")
                c['vwap_position'] = None
            # 【R96新增】當沖操作建議整合層——這是這張卡此刻所有當沖
            # 相關欄位第一次全部到齊的時間點，在這裡統一綜合，不用使用者
            # 自己一項一項比對數字。
            try:
                c['daytrade_recommendation'] = evaluate_daytrade_recommendation({
                    'trend_gate': c.get('trend_gate'),
                    'intraday_gate': c.get('intraday_gate'),
                    'pullback_health': c.get('pullback_health'),
                    'closing_strength': c.get('closing_strength'),
                    'volume_followthrough': c.get('volume_followthrough'),
                    'rebound_health': c.get('rebound_health'),
                    'day_trader_ratio': c.get('day_trader_ratio'),
                    'margin_regime': c.get('margin_regime'),
                    'vwap_position': c.get('vwap_position'),
                    'order_book': c.get('order_book'),
                    'rsi_dual': c.get('rsi_dual'),
                    'liquidity': c.get('liquidity'),
                })
            except Exception as e:
                print(f"[attach_live_quotes-診斷] {code} 當沖操作建議整合失敗：{type(e).__name__}: {e}")
                c['daytrade_recommendation'] = None
        elif code in _last_cache:
            # 這次沒有最新成交，沿用上一次真的查到的那筆——時間戳也是沿用
            # 那筆「當時」的時間，不是現在，畫面上會誠實顯示是幾點的資料。
            #
            # 【R98續67新增，總指揮官反映戰情速覽出現8小時前的異常時間戳】
            # 查明是R98續66修復Shioaji時區bug前寫進這份session快取的舊
            # 資料殘留——機制本身設計合理(沿用比顯示"—"好、且有誠實標示)，
            # 但沒有「太舊就不要再沿用」的保護，導致有bug的舊快取污染
            # 可能會被無限期一直沿用下去，直到剛好又抓到新資料為止。這裡
            # 加上30分鐘的沿用時限——盤中報價本來就不該延遲這麼久，超過
            # 這個時限的舊快取，寧可誠實顯示「查不到」，不要繼續假裝是
            # 堪用的參考資料，也能讓類似這次的殘留污染問題自然在30分鐘內
            # 停止影響畫面，不用等使用者自己發現才重新整理。
            _prev = _last_cache[code]
            _prev_date = _prev.get('date', '')
            _is_stale = True
            if _prev_date == datetime.now(TAIPEI_TZ).strftime('%Y%m%d') and _prev.get('time'):
                try:
                    _prev_dt = datetime.strptime(
                        f"{_prev_date} {_prev['time']}", '%Y%m%d %H:%M:%S').replace(tzinfo=TAIPEI_TZ)
                    # 【R98續67修復，獨立測試抓到的邊界bug】原本用
                    # (now - prev_dt) > 1800單方向判斷「太舊」，但這次
                    # 真實案例的time是異常地「超前」於現在(8小時時區偏移
                    # 導致顯示的時刻比現在還晚)，(now - prev_dt)會是負數，
                    # 負數不會大於1800，反而被誤判成「沒有過期」，這個
                    # 防護對這次真實情境完全沒作用。改用絕對值：不管是
                    # 「太舊(過去)」還是「時刻異常超前(看起來像未來)」，
                    # 只要跟現在的時間差距超過30分鐘，都是不可信的異常
                    # 資料，一律不沿用——正常的即時報價time本來就不該
                    # 比現在的查詢時間還晚，這種情況本身就是異常訊號。
                    _is_stale = abs((datetime.now(TAIPEI_TZ) - _prev_dt).total_seconds()) > 1800
                except (ValueError, TypeError):
                    _is_stale = True
            if _is_stale:
                pass   # 太舊，誠實跳過沿用，這格維持原本查詢失敗時的預設值(通常顯示"—")
            else:
                c['live_price'] = _prev['price']
                c['live_time'] = _prev['time']
                c['live_date'] = _prev['date']
                c['live_change_pct'] = _prev['change_pct']
                c['live_is_carried'] = True
                # 【R97新增】開高低/昨收也一併沿用上次真的查到的即時值，跟
                # live_price同一套邏輯，不要這幾格繼續退回容易延遲一天的
                # yfinance每日資料。
                if _prev.get('open') is not None:
                    c['open_today'] = _prev['open']
                if _prev.get('high') is not None:
                    c['high_today'] = _prev['high']
                if _prev.get('low') is not None:
                    c['low_today'] = _prev['low']
                if _prev.get('prev_close') is not None:
                    c['prev_close'] = _prev['prev_close']
        elif code in _persistent_cache:
            # 【R97續4新增】這個session從沒查到過，但跨session的持久化
            # 快取有上一次(可能是別的使用者、或這個session更早的頁面)真的
            # 查到的那筆——沿用，並用🧊(不是⏳)明確標示「這不是這次頁面
            # 期間查到的，是冷啟動補的，可能已經有一段時間」，可信度標示
            # 要跟同session內的⏳沿用區分開。
            #
            # 【R98續69新增，總指揮官反映「重新整理後問題依然存在」】
            # 這是真正的根因——這個live_quote_cache表存在Supabase(跨
            # session)，完全不受瀏覽器重新整理影響(重新整理只會清空
            # session_state裡的_last_live_quote_cache，這張Supabase表
            # 完全不受影響)。R98續67只修了session內的_last_cache，這裡
            # 是第三個獨立的快取層，同樣完全沒有時效性判斷，一旦寫入了
            # 帶bug的舊資料(例如R98續66修復前寫入的異常時間戳)，會一直
            # 被沿用到「剛好又有一次新的成功查詢覆蓋它」為止，可能持續
            # 好幾天。加上同一套30分鐘時限防護，邏輯跟_last_cache那邊
            # 完全一致(包含用abs()處理「異常超前」的情況，不是只判斷
            # 「太舊」)。
            _pc = _persistent_cache[code]
            _pc_date = _pc.get('quote_date', '')
            _pc_is_stale = True
            if _pc_date == datetime.now(TAIPEI_TZ).strftime('%Y%m%d') and _pc.get('quote_time'):
                try:
                    _pc_dt = datetime.strptime(
                        f"{_pc_date} {_pc['quote_time']}", '%Y%m%d %H:%M:%S').replace(tzinfo=TAIPEI_TZ)
                    _pc_is_stale = abs((datetime.now(TAIPEI_TZ) - _pc_dt).total_seconds()) > 1800
                except (ValueError, TypeError):
                    _pc_is_stale = True
            if not _pc_is_stale:
                c['live_price'] = _pc['price']
                c['live_time'] = _pc.get('quote_time', '')
                c['live_date'] = _pc.get('quote_date', '')
                c['live_change_pct'] = _pc.get('change_pct')
                c['live_is_carried'] = True
                c['live_is_carried_persistent'] = True   # 供畫面顯示🧊而不是⏳
                if _pc.get('open') is not None:
                    c['open_today'] = _pc['open']
                if _pc.get('high') is not None:
                    c['high_today'] = _pc['high']
                if _pc.get('low') is not None:
                    c['low_today'] = _pc['low']
                if _pc.get('prev_close') is not None:
                    c['prev_close'] = _pc['prev_close']
        # 三種情況都沒有(從來沒查到過這檔的即時成交，連持久化快取都沒有)：
        # 維持原樣不加欄位，畫面上該欄位仍然是"—"——這種情況下顯示"—"
        # 才是誠實的，不是bug，因為根本沒有任何一筆真實成交可以沿用，
        # 很可能是這檔股票整個系統從沒成功查過一次(新加入雷達/剛掛牌)。
        else:
            print(f"[即時報價-診斷] {code}：這次沒查到，session快取跟持久化快取"
                  f"都沒有上一筆可沿用——這檔股票整個系統目前沒有任何一筆"
                  f"成功查到過的即時報價紀錄。")

    # 【R97續4新增】批次寫回這次成功查到的，供下次冷啟動沿用。放在迴圈
    # 外一次upsert，不逐檔寫，不增加額外的Supabase呼叫次數。任何失敗都
    # 不影響本次畫面顯示——這只是「幫下一次」，不是這次判斷邏輯的一部分。
    if SUPABASE_CONN is not None and _persistent_writeback:
        try:
            SUPABASE_CONN.table("live_quote_cache").upsert(
                _persistent_writeback, on_conflict="symbol").execute()
        except Exception as e:
            print(f"[即時報價-持久化快取] 批次寫回失敗（不影響本次畫面顯示）："
                  f"{type(e).__name__}: {e}")
    return cards_map


def _compute_bs_diff_for_web(symbol):
    """
    【R98新增】網頁端算買賣家數差代理指標的小包裝——帶進程內記憶體快取
    (5分鐘)，避免戰情速覽這種大批量呼叫時每檔都多打一次Supabase拖慢速覽。
    查不到/失敗/SUPABASE未啟用一律回None(對應的因子會靜默跳過)。
    """
    if SUPABASE_CONN is None:
        return None
    _cache = st.session_state.setdefault('_bs_diff_web_cache', {})
    _now = time.time()
    _hit = _cache.get(symbol)
    if _hit and (_now - _hit[1]) < 300:
        return _hit[0]
    _result = None
    try:
        _bf_latest = (SUPABASE_CONN.table("broker_flows").select("log_date")
                      .eq("symbol", symbol).order("log_date", desc=True).limit(1).execute())
        if _bf_latest.data:
            _bf_date = _bf_latest.data[0]["log_date"]
            if is_broker_date_fresh(_bf_date):           # 【2026-10-16】過期的分點資料不評分
                _bs = compute_buyer_seller_branch_diff_proxy(SUPABASE_CONN, symbol, _bf_date)
                _result = _bs.get("diff_proxy")
    except Exception as e:
        print(f"[_compute_bs_diff_for_web] {symbol} 失敗（不影響評分，因子靜默跳過）："
              f"{type(e).__name__}: {e}")
    _cache[symbol] = (_result, _now)
    return _result


def _get_financial_risk_score_for_web(symbol):
    """
    【R98續17新增，總指揮官方向C：價值面融合進短波段判斷】網頁端讀
    financial_health_snapshot.risk_score的小包裝，跟_compute_bs_diff_
    for_web同一套設計(進程內記憶體快取5分鐘，避免戰情速覽大批量呼叫
    時每檔都多打一次Supabase)。

    risk_score是排程(stage_financial_health_scan)已經算好存進DB的，
    這裡純讀取，不重新呼叫fetch_financial_health/compute_financial_
    risk_score(那兩個都要打FinMind，網頁端即時算太貴)。查不到(還沒
    被排程掃到這一季、或不在掃描範圍內)一律回None，對應的
    financial_risk因子會靜默跳過，不假裝知道。
    """
    if SUPABASE_CONN is None:
        return None
    _cache = st.session_state.setdefault('_fin_risk_web_cache', {})
    _now = time.time()
    _hit = _cache.get(symbol)
    if _hit and (_now - _hit[1]) < 300:
        return _hit[0]
    _result = None
    try:
        _res = (SUPABASE_CONN.table("financial_health_snapshot").select("risk_score")
                .eq("symbol", symbol).limit(1).execute())
        if _res.data and _res.data[0].get("risk_score") is not None:
            _result = int(_res.data[0]["risk_score"])
    except Exception as e:
        print(f"[_get_financial_risk_score_for_web] {symbol} 失敗（不影響評分，"
              f"financial_risk因子靜默跳過）：{type(e).__name__}: {e}")
    _cache[symbol] = (_result, _now)
    return _result


def get_nim_models():
    """
    取得當前要用的模型清單（自動探索優先）。
    【V160 新功能】如果使用者在側邊欄手動選過偏好模型，把它排到最前面優先嘗試，
    其餘自動偵測到的模型仍保留在後面當備援——選的那個萬一剛好失效，不會整個掛掉，
    會自動退回下一個可用模型。
    """
    models = discover_nim_models()
    try:
        preferred_short = st.session_state.get('preferred_nim_model')
    except Exception:
        preferred_short = None
    if preferred_short:
        matched = [m for m in models if m.split('/')[-1] == preferred_short]
        if matched:
            rest = [m for m in models if m not in matched]
            return matched + rest
    return models


def us_quote_session(ts, now=None):
    """
    【人工閱讀測試修復】把報價的最後成交時間(Unix秒)換算成「美股交易日(MM/DD)」，
    並判斷該交易日現在是否已收盤。回傳 (日期字串, 是否已收盤)。
    ts為空/0/無法解析 → ('', True)：不標日期，避免拿查詢日期頂替造成誤導。
    已收盤判斷：報價的美東日期早於現在美東日期，或現在美東已過16:00，或週末。
    """
    try:
        ts = int(ts or 0)
    except (TypeError, ValueError):
        ts = 0
    if ts <= 0:
        return '', True
    from zoneinfo import ZoneInfo
    ny = ZoneInfo('America/New_York')
    q_dt = datetime.fromtimestamp(ts, tz=ny)
    now_ny = (now or datetime.now(ny)).astimezone(ny)
    closed = (q_dt.date() < now_ny.date() or now_ny.weekday() >= 5
              or (now_ny.hour, now_ny.minute) >= (16, 0))
    return q_dt.strftime('%m/%d'), closed


def is_tw_intraday_session(now=None):
    """
    【人工閱讀測試修復】台股盤中時段判斷（09:00–13:30，含收盤集合競價緩衝到13:35）。
    週末一律False；平日再查官方交易日曆確認今天是交易日（國定假日回False）。
    給盤中異常偵測用：休市時段的報價是舊的，不該產生「剛突破」警示或Telegram推播。
    """
    now = now or datetime.now(TAIPEI_TZ)
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    if not (9 * 60 <= minutes <= 13 * 60 + 35):
        return False
    try:
        _cal = fetch_trading_calendar()
        _today = now.strftime('%Y-%m-%d')
        if _cal and _today <= max(_cal) and _today not in _cal:
            return False                    # 日曆涵蓋今天卻沒有今天 → 國定假日休市
    except Exception:
        pass                                # 日曆查不到就信任週一到週五+時段判斷
    return True


def detect_intraday_anomalies(current_cards, now=None):
    """
    盤中異常偵測：比對「上一輪」快照，只回報這一輪新跨過門檻的標的。

    【人工閱讀測試修復】原本沒有上一輪快照時一律當作 0，導致：
      1) 剛開網頁的第一輪，所有已經跌破-5%／爆量的標的都被當成「剛突破」；
      2) 休市時段（晚上、週末）報價是舊的，仍然顯示警示並推播Telegram。
    現在：(a) 該代號沒有上一輪紀錄、或快照不是今天的 → 只建立基準線不警示；
          (b) 不在盤中時段 → 只更新基準線不警示。
    """
    now = now or datetime.now(TAIPEI_TZ)
    today_str = now.strftime('%Y-%m-%d')
    prev = st.session_state.get('anomaly_snapshot', {})
    if st.session_state.get('anomaly_snapshot_date') != today_str:
        prev = {}                           # 跨日的舊快照不能當基準
    session_open = is_tw_intraday_session(now)
    alerts = []
    new_snapshot = {}
    for c in current_cards:
        code = c.get('code', '')
        if not code:
            continue
        vr = float(c.get('vol_ratio', 0) or 0)
        gain = float(c.get('gain', 0) or 0)
        p = prev.get(code)
        new_snapshot[code] = {'vol_ratio': vr, 'gain': gain}
        if not session_open or not p:
            continue                        # 沒有基準線或休市：只記錄不警示
        prev_vr = float(p.get('vol_ratio', 0) or 0)
        prev_gain = float(p.get('gain', 0) or 0)

        if vr >= 2.0 and prev_vr < 2.0:
            alerts.append(f"🔥 {c.get('name')}({code}) 爆量比剛突破 2.0x（現在 {vr:.1f}x）")
        if gain >= 5.0 and prev_gain < 5.0:
            alerts.append(f"🚀 {c.get('name')}({code}) 漲幅剛突破 +5%（現在 {gain:+.2f}%）")
        if gain <= -5.0 and prev_gain > -5.0:
            alerts.append(f"📉 {c.get('name')}({code}) 跌幅剛突破 -5%（現在 {gain:+.2f}%）")

    st.session_state['anomaly_snapshot'] = new_snapshot
    st.session_state['anomaly_snapshot_date'] = today_str
    st.session_state.setdefault('anomaly_log', [])
    if alerts:
        # 【R96修復，見開發歷程.md時區bug章節】異常偵測時間戳記要指定台北時區。
        ts = now.strftime('%H:%M:%S')
        for a in alerts:
            st.session_state['anomaly_log'].insert(0, f"[{ts}] {a}")
        st.session_state['anomaly_log'] = st.session_state['anomaly_log'][:30]   # 只留最近30則
    return alerts
