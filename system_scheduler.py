#!/usr/bin/env python3
# ══════════════════════════════════════════════════════════════════════════
# 🛑🛑🛑 任何人／任何AI，動這個檔案的程式碼之前，先讀完這三條規則 🛑🛑🛑
# ══════════════════════════════════════════════════════════════════════════
#
# 【規則一】A方案不行就換B，B不行就換C——一定找得到能用的方法或解法。
#   遇到卡關（某個資料源被擋、某個欄位查無資料、某個API不支援、某條路走
#   不通），不要卡在原地重試同一招，換個角度／換個資料源／換個技術方案
#   繼續往前，不要因為一個方案失敗就放棄整個目標。
#   （R98續21實例：MOPS的ajax_t163sb04內部端點被referer-wall擋住，改用
#   TWSE官方OpenAPI(openapi.twse.com.tw)繞開，最終解決全市場財報掃描。）
#
# 【規則二】改任何程式碼都要記得會有連動——改A可能牽動B或C。
#   改完之後，務必主動檢查有沒有連動受影響的地方：呼叫端、平行組裝的
#   ctx/dict、資料庫欄位、UI顯示文字、其他呼叫這個函式/欄位的位置。
#   不是只確認「這裡改對了」就結束，要確認「連動的地方也都跟著對了」。
#
# 【規則三】只要程式碼有改動，一定要做以下完整檢查，不能只做其中一項：
#   1. ast.parse 語法檢查（三個核心檔案都要跑一次）
#   2. audit_scoring_wiring.py（determine_signal參數接線檢查）
#   3. python3 -c "import 模組名"——真正的匯入測試，不是只看語法。
#      語法正確不代表函式真的存在、沒有被意外刪除。
#      （R98續20血淋淋的教訓：一次str_replace編輯不小心把
#      fetch_financial_health()的def這一行刪掉了，函式的docstring/
#      本體都還在、語法完全合法，但函式名稱消失了——ast.parse跟
#      audit_scoring_wiring.py兩個檢查都沒抓到，這個bug被推上GitHub
#      main分支好幾個小時，直到真正執行import才發現。之後每次改完
#      都要用python3 -c "import dashangdao; import warroom_core;
#      import system_scheduler"這種方式實際測試三個模組都能完整載入。）
#   如果之後找到新的、更有效的檢查工具或檢查方式，也要一併加進這個
#   清單——這個清單會持續擴充，不是寫死不變的。
#
# ══════════════════════════════════════════════════════════════════════════
"""
54088 戰情室 — 系統自主選股排程腳本 (V160 A階段)
================================================================================
這支腳本由 GitHub Actions 排程觸發，「不用開網頁」就能自動跑，分三個階段：

  --stage signal   每交易日 22:00 執行：全市場掃描 → 選多空候選 → 寫入待執行清單
  --stage gate     隔日 8:55 執行：檢查隔夜總經，劇變則標記暫緩
  --stage execute  隔日 9:01 執行：用開盤價把待執行清單正式進場 + 檢查既有持倉出場

用法：
  python system_scheduler.py --stage signal
  python system_scheduler.py --stage gate
  python system_scheduler.py --stage execute

環境變數（在 GitHub Actions secrets 設定）：
  SUPABASE_URL, SUPABASE_KEY  — 同 Streamlit secrets
  FINMIND_TOKEN               — FinMind API token（逗號分隔多組）
  TELEGRAM_BOT_TOKEN          — Telegram Bot token（選填，設了才推播）
  TELEGRAM_CHAT_ID            — 你的 Telegram chat id（選填）

注意：這支腳本是獨立的，不 import Streamlit。它重用選股/出場的「純邏輯」，
      但資料存取直接走 Supabase（因為 GitHub Actions 環境沒有本機 SQLite）。
================================================================================
"""
import os
import sys
import json
import re
import math
import threading
import argparse
import time
import concurrent.futures
from datetime import datetime, date, timedelta, time as dt_time, timezone
from zoneinfo import ZoneInfo

import requests
import pandas as pd  # 【R97新增】系統A評分需要的_derive_*_features()用pd.to_datetime/pd.notna

# 【R96修復，見開發歷程.md時區bug章節】GitHub Actions是UTC不是台灣時間，
# 需要具體時分時一律用datetime.now(TAIPEI_TZ)。
TAIPEI_TZ = ZoneInfo("Asia/Taipei")

try:
    from supabase import create_client
except ImportError:
    print("需要安裝 supabase 套件：pip install supabase")
    sys.exit(1)

import broker_style as _bstyle   # 【2026-10-05】分點型態分類（純函式，與網頁端共用）
from tg_send import send_telegram as _tg_send_telegram   # 【2026-10-07】Telegram 統一分段發送器
import short_gate as _sg   # 【2026-10-07】舊評分做空：盤勢／弱勢族群／硬性停損（純函式）

# 【V160 Round39新增】共用核心模組——跟網頁版共同import，常數/ATR算法
# 只維護一份。warroom_core.py不import streamlit，GitHub Actions環境安全可用。
try:
    import warroom_core as _wc
    from warroom_core import (
        DEF_LINE_ATR_MULT, calculate_atr, build_trade_zones,
        set_finmind_tokens, get_fm_quota_status, _finmind_get, FinMindAPIError,
        fetch_tdcc_holding_csv_direct, parse_tdcc_holding_csv, compute_big_holder_ratios,
        compute_small_holder_ratios,
        fetch_branch_data_with_fallback,  # 【R96新增】FinMind優先、失敗才退回HiStock爬蟲
        fetch_twse_attention_stocks, fetch_twse_disposal_stocks, fetch_tpex_disposal_stocks,
        check_disposal_attention_status, fetch_twse_material_announcements,
        filter_self_compiled_announcements,
        scan_volume_ratio_sensitivity, scan_six_day_gain_sensitivity,
        # 【R95續新增】查1~14+情報雷達 每週自動回測校準
        run_filter_backtest, summarize_filter_backtest, run_intel_radar_backtest,
        probe_price_data_availability,
        # 【R95續28新增】自建5分K 第一階段資料收集
        fetch_twse_mis_batch, aggregate_intraday_snapshots_to_bars,
        # 【R95續29新增】自建5分K 回溯驗證
        validate_intraday_bars_vs_daily,
        # 【R96新增】自建5分K 第二階段：9:30三關（查15）判斷邏輯
        fetch_industry_map_raw, get_industry_leader_for_symbol, is_fixed_industry_leader,
        evaluate_930_three_gate, evaluate_short_gate3_rebound, evaluate_overnight_flip_candidate, FIXED_INDUSTRY_LEADERS,
        # 【R97新增，總指揮官確認：排程評分統一改用系統A】原本compute_signal_for
        # 是簡化版（只有技術面），跟網頁版determine_signal（技術+籌碼+基本面，
        # ±10分尺度）不是同一套標準——如果系統自動選股跟總指揮官手動判斷用不同
        # 評分基準，兩者勝率沒有辦法公平比較。這裡把網頁版的完整評分引擎、以及
        # 籌碼/基本面資料抓取函式一併接進排程，讓兩邊用同一把尺。
        determine_signal, run_additive_factors_detailed, fetch_institutional_history,
        fetch_revenue_history_lagged,
        # 【R97新增】候選池篩選(週轉率+系統A評分)+空方三關支援
        # （fetch_shares_outstanding/fetch_stock_price_and_value_history/safe_float/
        # evaluate_gate2_leader_deviation_short/evaluate_short_position_precheck
        # 只在core.py內部被compute_interval_turnover/evaluate_930_three_gate呼叫，
        # 排程端自己不用直接呼叫，不用重複import——R97稽核時順便清掉）
        fetch_market_turnover_ranking_with_value, compute_interval_turnover,
        # 【R97補做，評分邏輯稽核抓到的漏接】
        fetch_twii_regime_history, compute_landmine_flag, evaluate_single_condition,
        detect_k_line_patterns_v152, fetch_latest_real_eps, PE_LANDMINE,
        # 【R98續106新增】PE歷史百分位評分共用函式，value_score升級用
        compute_pe_percentile_score,
        # 【R98續109新增】div_yield缺口欄位補齊用
        fetch_twse_dividends,
        # 【R97新增】候選池最終候選標記當沖比過熱（只對Stage2篩出的最終
        # 候選加查，不是對Stage0b全部30檔，控制成本）
        fetch_day_trading_info, evaluate_day_trader_ratio,
        # 【R97新增】事件驅動系統：十大會影響股價事件的分類+否決/標記
        # （fetch_twse_material_announcements已經在上面import過，這裡
        # 只需要補classify_material_announcements）
        classify_material_announcements,
        # 【R97補做，這輪全面稽核抓到的真bug】趨勢資格硬閘門——文件裡明講
        # 是整套框架信心最高、最不可退讓的核心規則，但排程端compute_full_
        # signal_for完全沒有接上，見下面的修復。
        evaluate_trend_qualification_gate,
        # 【R97續2修復，總指揮官抓到根本原因】get_fm_real_quota_status之前
        # 失敗是因為函式本身沒帶正常瀏覽器身分(User-Agent)被FinMind端點
        # 擋掉，跟token/認證方式無關，已經修好、改回真實額度查詢，見下面
        # stage_build_intraday_pool的說明。
        get_fm_real_quota_status,
        check_api_key_usage_anomaly,
        # 【R97新增】NVIDIA AI推演共用核心，跟網頁版(warroom_v160.py)共用
        build_ai_strategy_prompt, call_ai_models_parallel, NIM_FALLBACK_MODELS,
        # 【R97續5新增，見對話紀錄「FinMind限流根因排查」】TWSE官方批次端點，
        # 取代選股迴圈逐檔打FinMind——一次選股從4000+次FinMind請求降到3次
        # TWSE官方請求，真實資料驗證過不會被限流。
        sync_twse_market_snapshot,
        # 【R97續10新增】四維度主力偵測，取材CMoney選股法
        detect_smart_money_patterns,
        # 【R97續10新增，總指揮官要求：分段計時+快取命中率診斷，不要用猜的】
        reset_snapshot_cache_counters, get_snapshot_cache_counters,
        # 【R97續14新增】股本快取批次backfill階段(stage_backfill_shares_
        # outstanding)要直接呼叫，跟原本「排程端不用直接呼叫」的註記不同——
        # 這支階段的存在目的就是主動把快取表補滿，其他stage仍維持不直接呼叫。
        fetch_shares_outstanding, SHARES_CACHE_TTL_DAYS, SHARES_ATTEMPT_BACKOFF_DAYS,
        # 【R98新增，總指揮官方案二拍板第5項】隔日沖動態統計，見
        # stage_overnight_flip_dealer_stats的完整說明。
        compute_overnight_flip_dealer_stats, classify_overnight_flip_dealer_tier,
        # 【R98續132新增，總指揮官指示隔日沖進場篩選要接上既有的隔日沖
        # 分點警示標籤(靜態DAY_TRADER_BROKERS+動態統計名單)】
        get_dynamic_day_trader_brokers, check_day_trader_alert,
        # 【R98新增】連續遞增突破因子需要的計算函式，見determine_signal
        # 新增的higher_high_low_streak參數。
        compute_higher_high_low_streak,
        # 【R98新增】過熱煞車+連續攻擊熄燈反轉，見determine_signal新增的
        # is_overheated/attack_reversal_triggered參數。
        detect_bollinger_overheat, detect_attack_streak_reversal,
        # 【R98新增】買賣家數差代理指標，接入評分(buyer_seller_concentration因子)。
        compute_buyer_seller_branch_diff_proxy, is_broker_date_fresh,
        # 【R98續新增】Finnhub報價查詢，供stage_gate()的SOX/TSM漲跌幅
        # 判斷優先使用，不受Yahoo限流影響。
        fetch_finnhub_quote,
        # 【R98續2新增】TAIEX 20MA判斷，同樣供stage_gate()優先使用。
        fetch_taiex_ma20_bull_status,
        # 【R98新增，總指揮官方案二P1】財報體質排程化——原本按需查詢，
        # 見stage_financial_health_scan的完整說明。
        fetch_financial_health,
        compute_financial_risk_score,
        fetch_mops_financial_batch,
        fetch_mops_balance_sheet_batch,
        fetch_finmind_balance_sheet_history,
        fetch_finmind_income_statement_history,
        _mops_quarter_dates,
        fetch_shioaji_snapshot,
        fetch_live_quotes_resilient,
        is_twse_market_hours,
    )
except ImportError as _e:
    # 【R97續14修復，總指揮官實測抓到：這段訊息會誤導人】原本固定印
    # 「找不到warroom_core.py」，不管背後真正的ImportError是什麼都是
    # 同一句話——總指揮官這輪抓到file確實存在、但排程還是報這個錯，
    # 查了老半天才發現是這句話本身把真正原因吃掉了。改成把_e的內容
    # 直接印出來，下次再發生能直接看到真正卡在哪個名字/哪個套件，
    # 不用再靠人工在乾淨環境重現才找得到。
    print(f"匯入warroom_core.py內容失敗：{type(_e).__name__}: {_e}")
    print("（這代表warroom_core.py檔案存在，但裡面某個名字對不上、或它"
          "依賴的某個套件沒裝——不是檔案真的找不到。上面這行錯誤訊息"
          "會直接告訴你是哪個名字/套件。）")
    sys.exit(1)

# 【R60新增】版本相容性檢查——避免排程端踩到「warroom_core.py沒跟著換版」
# 這個已經真實發生過兩次的bug類型。
_REQUIRED_CORE_VERSION = 113
if getattr(_wc, "CORE_VERSION", 0) < _REQUIRED_CORE_VERSION:
    print(f"[版本不同步] 這份 system_scheduler.py 需要 warroom_core.py "
          f"CORE_VERSION >= {_REQUIRED_CORE_VERSION}，但目前是 "
          f"{getattr(_wc, 'CORE_VERSION', '未知（太舊）')}。請確認 repo 裡的 "
          f"warroom_core.py 也已經換成最新版，兩個檔案要一起更新。")
    sys.exit(1)

# 【R47】改用共用模組的FinMind多帳號輪替+illegal-token判斷，取代原本這支
# 排程腳本自己另一份獨立、無輪替的實作，順便修掉「只取token第一組」的bug。
set_finmind_tokens((os.environ.get("FINMIND_TOKEN") or "").split(","))
# 【R97新增，見開發歷程.md「NVIDIA AI推演接進排程」章節】排程端讀
# os.environ（GitHub Actions secrets），跟網頁版讀st.secrets來源不同，
# 但下游呼叫的是同一套warroom_core.py共用邏輯（build_ai_strategy_prompt/
# call_ai_models_parallel），只有「金鑰從哪裡讀」這件事各自處理。
NVIDIA_API_KEY = (os.environ.get("NVIDIA_API_KEY") or "").strip()


# ------------------------------------------------------------------------------
# 連線與工具
# ------------------------------------------------------------------------------
def get_supabase():
    url = os.environ.get("SUPABASE_URL", "")
    key = os.environ.get("SUPABASE_KEY", "")
    if not url or not key:
        print("❌ 缺少 SUPABASE_URL / SUPABASE_KEY 環境變數")
        sys.exit(1)
    return create_client(url, key)


_TG_SB = [None]   # main() 設定；分流用的私有表連線（沒有就不分流去重、只靠 classify）


def _tg_seen_today(key):
    """異常警報去重：同一種警報今天推過就不再推。記在 system_config tg_seen:日期。失敗當作沒推過（寧可多一則）。"""
    sb = _TG_SB[0]
    if sb is None:
        return False
    day = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        raw = get_config(sb, f"tg_seen:{day}", None)
        seen = json.loads(raw) if isinstance(raw, str) else (raw or [])
        if key in seen:
            return True
        set_config(sb, f"tg_seen:{day}", json.dumps((seen + [key])[-300:]))
    except Exception:  # noqa: BLE001
        return False
    return False


def _tg_digest_add(msg, why):
    """沒推播的訊息記到 tg_digest:日期（私有表，每則只存前 160 字，最多 300 則）。失敗不影響主流程。"""
    sb = _TG_SB[0]
    if sb is None:
        return
    day = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        raw = get_config(sb, f"tg_digest:{day}", None)
        rows = json.loads(raw) if isinstance(raw, str) else (raw or [])
        rows.append({"t": datetime.now(TAIPEI_TZ).strftime("%H:%M"), "why": why, "m": str(msg).replace("\n", " ")[:160]})
        set_config(sb, f"tg_digest:{day}", json.dumps(rows[-300:], ensure_ascii=False))
    except Exception:  # noqa: BLE001
        pass


def _tg_shadow(msg, route, tier=None, why=None):
    """【2026-11-15】影子記錄：分類、原因、前 80 字（已遮機敏）寫私有表 ui_selftest_reports（tg_shadow:日期）。失敗不影響推播。
    tier／why 省略時（不經分流的直送路徑）就地用 tg_policy 分類，記下「若走分流會歸哪類」。"""
    try:
        import tg_shadow as _TS
        if tier is None:
            import tg_policy as _TP2
            tier, why = _TP2.classify(msg)
        _TS.record(_TG_SB[0], msg, tier, why or "", route, os.environ.get("GITHUB_RUN_ID", ""))
    except Exception:  # noqa: BLE001
        pass


def _tg_daily_digest(sb, run_date):
    """【2026-10-29 老闆：照建議】每天晚上一則「今日系統摘要」：今天沒推播的訊息筆數與最近幾則；0 則就不發。直接送、不再分流。"""
    try:
        raw = get_config(sb, f"tg_digest:{run_date}", None)
        rows = json.loads(raw) if isinstance(raw, str) else (raw or [])
        if not rows:
            return
        by = {}
        for r in rows:
            by[r.get("why", "")] = by.get(r.get("why", ""), 0) + 1
        head = f"📊 今日系統摘要 {run_date[5:7]}/{run_date[8:10]}：未即時推播 {len(rows)} 則（" + "、".join(f"{k} {v}" for k, v in by.items()) + "）"
        last = [f"・{r.get('t', '')} {r.get('m', '')[:60]}" for r in rows[-5:]]
        _tg_send_telegram(head + "\n最近 " + str(len(last)) + " 則：\n" + "\n".join(last))
    except Exception as e:  # noqa: BLE001
        print(f"[今日摘要] 略過：{type(e).__name__}")


def notify_telegram(msg):
    """推播到 Telegram（若有設定 token）。無設定則只印出。
    【2026-10-07 改】統一走 tg_send.send_telegram：超過 3,800 字自動切成多則（避免單則 >4096 被整則拒收），
    失敗會重試（429 依 retry_after），每一則的結果都印出。仍為純文字模式（避免 <>& 造成 400）。
    """
    print(msg)
    if not os.environ.get("TELEGRAM_BOT_TOKEN", "") or not os.environ.get("TELEGRAM_CHAT_ID", ""):
        print("⚠️ Telegram 推播已跳過：TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID 未設定")
        return
    # 【2026-10-29 老闆：以主戰區買進與早上新聞為主，其餘分流】標準見 tg_policy.py；不確定的一律照推（不漏交易訊息）
    try:
        import tg_policy as _TP
        _tier, _why = _TP.classify(msg)
        if _tier == "digest" or (_tier == "alert" and _tg_seen_today(_TP.alert_key(msg))):
            _tg_digest_add(msg, "摘要" if _tier == "digest" else "同內容今天已推過")
            _tg_shadow(msg, "digest" if _tier == "digest" else "dedup", _tier, _why)
            print(f"[Telegram分流] 不推播（{_why}），已記入今日摘要")
            return
        _tg_shadow(msg, "sent", _tier, _why)
    except Exception as _pe:  # noqa: BLE001
        _tg_shadow(msg, "policy_error", "push", f"判斷失敗：{type(_pe).__name__}")
        print(f"[Telegram分流] 判斷失敗，照常推播：{type(_pe).__name__}")
    try:
        ok, details = _tg_send_telegram(msg)
        if ok:
            print(f"✅ Telegram 推播成功（{len(details)} 則）")
        else:
            bad = [d for d in details if not d.get("ok")]
            print(f"❌ Telegram 推播失敗（{len(bad)}/{len(details)} 則）：{bad[:3]}")
    except Exception as e:
        print(f"❌ Telegram 推播失敗（例外）: {e}")


def _tg_name_map():
    """【2026-10-15】Telegram 訊息用：股票代號→名稱。抓不到回 {}，呼叫端 .get(code, '') 自然退回只顯示代號。"""
    try:
        return fetch_name_map(fetch_taiwan_stock_info_raw()) or {}
    except Exception as _e:   # noqa: BLE001
        print(f"[Telegram名稱對照] 抓取失敗（訊息退回只顯示代號）：{type(_e).__name__}: {_e}")
        return {}


def _tg_label(name_map, sym):
    """『華新(1605)』；沒有名稱時只回代號。"""
    nm = (name_map or {}).get(sym, "")
    return f"{nm}({sym})" if nm and nm != sym else str(sym)


def _clean_symbol(raw):
    """
    【R95續6新增】股票代號清洗——總指揮官回報排程log顯示「$5347.TW: possibly
    delisted」這種每一檔都失敗的狀況，追查後發現Supabase存的symbol本身帶了
    一個「$」字元前綴（很可能是使用者或情報雷達從社群貼文的cashtag寫法
    如"$2330"擷取進來的，那類平台常見用$開頭標記股票代號），變成
    yfinance查詢"$5347.TW"這種不存在的代號，每一檔都100%查無資料——不是
    yfinance被擋、也不是這批股票真的沒訊號，是代號本身格式錯了。

    這個函式在「使用symbol去打yfinance之前」統一清洗，去除常見的髒污：
    前後空白、開頭的$字元。之後如果發現其他髒污格式(例如小數點/全形字元)，
    在這裡加規則即可，不用每個呼叫端各自處理。
    """
    s = str(raw).strip()
    if s.startswith('$'):
        s = s[1:].strip()
    return s


def _wc_baseline_cmd():
    import warroom_core as _w
    return _w.BASELINE_CMD


def get_backtest_symbol_pool(sb, limit=60):
    """
    【R97新增，總指揮官回報：filter_backtest手動測試log出現大量重複的
    "$5347.TW: No data found, symbol may be delisted"，追查後發現這是
    system_portfolio/user_state裡殘留的真正已下市/變更代號股票，不是R95續6
    修過的$字元前綴問題（那個是格式髒污，這個是資料本身過期）——兩者外觀
    很像，容易搞混，這裡用不同機制個別處理。

    這段邏輯原本在 stage_threshold_calibration 跟 stage_filter_backtest
    各自複製一份完全相同的代碼（讀system_portfolio + user_state.portfolio +
    pinned_stocks），這正是本檔案開頭module docstring警告過的「同一套邏輯
    分散維護」問題——這輪順便合併成一份共用函式，並加上下市代號過濾。

    做法：抓到候選代碼後，用FinMind TaiwanStockInfo（涵蓋上市/上櫃/興櫃
    全市場，不是只有上市)反查每個代碼是否還在「目前有效」的清單裡，過濾掉
    查無此代碼的（很可能已下市/被合併/代碼變更），並印出清單方便總指揮官
    去system_portfolio/pinned_stocks手動清掉——這裡刻意不自動刪除持倉/雷達
    清單資料，那是使用者自己的資料，排程沒有權限自己動手清，只負責回報。

    抓不到TaiwanStockInfo時（API異常）不過濾，避免誤殺全部候選（寧可讓
    backtest多跑幾檔查無資料的舊代碼，也不要因為驗證清單本身抓取失敗
    而不小心把整批正常股票也濾掉）。

    回傳 (valid_symbols, stale_symbols)，兩者都是排序過的list。
    """
    symbols = set()
    try:
        rows = (sb.table("system_portfolio").select("symbol")
                .in_("status", ["holding", "pending"]).execute().data or [])
        symbols.update(_clean_symbol(r.get("symbol")) for r in rows if r.get("symbol"))
    except Exception as e:
        print(f"[候選池] 讀取system_portfolio失敗：{e}")
    try:
        res = sb.table("user_state").select("state_value").eq("state_key", "commander_main").limit(1).execute()
        if res.data:
            state = res.data[0].get("state_value", {}) or {}
            symbols.update(_clean_symbol(k) for k in (state.get("portfolio") or {}).keys())
            symbols.update(_clean_symbol(k) for k in (state.get("pinned_stocks") or {}).keys())
    except Exception as e:
        print(f"[候選池] 讀取user_state失敗：{e}")

    symbols = sorted(s for s in symbols if s)

    stale = []
    try:
        _info_rows = fetch_taiwan_stock_info_raw()
        if _info_rows:
            _all_active_codes = {str(x.get("stock_id", "")).strip() for x in _info_rows
                                 if str(x.get("stock_id", "")).strip()}
            valid = [s for s in symbols if s in _all_active_codes]
            stale = [s for s in symbols if s not in _all_active_codes]
            symbols = valid
        else:
            print("[候選池] TaiwanStockInfo抓不到資料，本次跳過下市代號過濾（避免誤殺全部候選）。")
    except Exception as e:
        print(f"[候選池] 下市代號過濾失敗：{e}，本次跳過過濾。")

    if stale:
        print(f"[候選池] 偵測到 {len(stale)} 檔可能已下市/代碼變更，本次已排除不跑回測："
              f"{', '.join(stale)}（建議去Supabase system_portfolio或網頁版持倉/雷達清單"
              f"手動確認並清除，排程不會自動刪除你的持倉/雷達資料）。")

    return symbols[:limit], stale


def get_config(sb, key, default):
    try:
        r = sb.table("system_config").select("config_value").eq("config_key", key).limit(1).execute()
        if r.data:
            return r.data[0]["config_value"]
    except Exception:
        pass
    return default


def set_config(sb, key, value):
    """
    【V160 R43 新增】寫入 system_config 設定值——目前主要給08:55總經閘門
    存放今天的三態判斷結果(多頭順風/對沖模式/恐慌熔斷)，讓13:00-13:20的
    尾盤進場階段能讀回來決定要執行哪些候選標的。用upsert，同一個key
    每天覆蓋，不會累積歷史紀錄(如果需要歷史，system_run_log已經有記錄)。
    """
    # 【WIN-01 PR-P1】人工授權類設定排程也不可寫；系統狀態類（risk_breaker_v1、bt_old_cands_* 等）允許
    # 防護本身故障（匯入失敗、檢查時出錯）一律 fail-closed：不寫入、回 False（與本函式既有「失敗回 False」契約一致）
    try:
        import config_guard as _cg
        if not _cg.guard_write(sb, key, "scheduler"):
            return False
    except Exception:  # noqa: BLE001
        return False
    try:
        sb.table("system_config").upsert(
            {"config_key": key, "config_value": str(value)}, on_conflict="config_key"
        ).execute()
        return True
    except Exception:
        return False


# ------------------------------------------------------------------------------
# 資料抓取（yfinance + FinMind），與網頁版邏輯一致但獨立實作
# ------------------------------------------------------------------------------
def fetch_price_hist(symbol, period="3mo"):
    """抓個股歷史股價（yfinance）。回傳 DataFrame 或 None。

    【R98續130新增period參數，總指揮官指示隔日沖策略要用回測驗證】原本
    寫死period="3mo"，這裡改成可選參數、預設值不變——現有4處呼叫端完全
    不用改，行為100%不變。backtest_overnight_flip()需要抓2年歷史資料
    才能有足夠樣本回測，才需要用到這個新參數。
    """
    import yfinance as yf
    _last_err = None
    for suffix in (".TW", ".TWO"):
        try:
            tk = yf.Ticker(f"{symbol}{suffix}")
            hist = tk.history(period=period, timeout=8, auto_adjust=True).dropna(subset=["Close"])  # 技術/回測：個股日K用還原價（呼叫端含回測與技術指標）
            if len(hist) >= 20:
                return hist
        except Exception as e:
            _last_err = e
            continue
    # 【R96新增，診斷用】.TW跟.TWO都試過還是失敗，才印一次總結——單一
    # 後綴失敗是正常的（例如上市股試.TWO本來就會失敗），不用每次都印，
    # 兩個都失敗才代表這檔股票真的抓不到，值得留下線索。
    print(f"[fetch_price_hist-診斷] {symbol} 試過.TW跟.TWO都抓不到（近期最後一次例外："
          f"{type(_last_err).__name__}: {_last_err}）")
    return None


def _calc_overnight_flip_net_profit(entry_price, exit_price, qty=1):
    """
    【R98續130新增】隔日沖損益計算，含手續費+證交稅——跟dashangdao_helpers.py
    的calc_real_profit_v2()用完全相同的費率(手續費雙邊各0.1425%、最低20元；
    證交稅賣出時0.3%)，這裡沒有直接import那支函式重複使用，是因為
    system_scheduler.py(排程端)跟dashangdao_helpers.py(網頁端專屬)是
    分開的模組，排程端本來就不import網頁端的檔案——寫一份邏輯完全一致
    的內嵌版本，比硬拉一條跨模組依賴更符合這個專案既有的架構分工。

    【重要】隔日沖(尾盤進場、隔天早盤出場)不是當日沖銷，不適用當沖
    降稅(0.15%)——買賣不同交易日完成，依台灣證交稅法規，這個是「一般
    交易」的完整0.3%稅率，不是當沖稅率減半。這裡刻意不套用當沖的稅率
    優惠，避免高估策略的真實淨報酬。

    回傳 (損益金額, 報酬率%)。
    """
    if entry_price <= 0 or exit_price <= 0:
        return 0, 0
    entry_val = entry_price * qty * 1000
    exit_val = exit_price * qty * 1000
    fee_entry = max(20, int(entry_val * 0.001425))
    fee_exit = max(20, int(exit_val * 0.001425))
    tax = int(exit_val * 0.003)
    profit = exit_val - entry_val - fee_entry - fee_exit - tax
    roi = (profit / entry_val * 100) if entry_val > 0 else 0
    return profit, roi


def backtest_overnight_flip(symbols, years=2, min_gain_pct=8.5, min_vol_multiple=2.0, min_vol_lots=3000):
    """
    【R98續130新增，總指揮官指示：隔日沖策略先用回測驗證值不值得做，
    不用等模擬倉慢慢累積】

    回測「尾盤漲停鎖碼進場、隔天早盤出場」這套規則過去years年的歷史
    表現，含手續費+證交稅的淨報酬。

    【誠實的資料粒度限制，這是這次回測方法論最重要的一段說明，務必讀完】
    這個策略設計時假設有Tick逐筆資料+即時五檔委託簿串流，能精準判斷
    「試撮最後15秒急殺」「跌破VWAP持續15秒」這種秒級動作。但yfinance
    的多年歷史資料只有「日K」(開高低收)，沒有分鐘級、更沒有秒級的歷史
    資料——這是yfinance/Yahoo Finance本身的限制，不是這支函式沒做好，
    也沒有其他管道能免費取得台股多年份的分鐘級歷史資料。

    因此這裡沒辦法精確重現階段3的四條出場規則，改用「日K能提供的資訊」
    做誠實的近似，而且刻意算出「樂觀」「保守」兩個邊界，不是假裝算得出
    一個精確數字：

    - 開盤不及格(開盤價<=進場價)：這條規則本身就是用「日K的開盤價」
      判斷，樂觀/保守都在開盤價出清，這條是唯一能精確重現的規則。
    - 開盤價>進場價的情況(代表沒有立刻認賠出場)：
      樂觀情境：假設在開盤價附近就乾淨出清(對應規則4「09:15不管賺賠
      都出清」，如果09:00-09:15這段時間價格還沒有大幅偏離開盤價，這是
      合理的估計)。
      保守情境：如果當天最低價<開盤價(代表這一天股價曾經跌破開盤價，
      但日K不知道「什麼時候」跌破——可能在09:00-09:15的關鍵窗口，也
      可能是當天稍晚)，假設用當天最低價出清，代表規則2/3(跌破開盤價/
      跌破VWAP)觸發時最糟的情況；如果當天最低價沒有跌破開盤價，保守
      情境一樣用開盤價(沒有更糟的資訊可以用，不能無中生有)。

    真實績效應該落在這兩個邊界之間。如果連「保守邊界」扣掉稅費都還是
    正報酬，代表這個策略有相當的把握是賺錢的；如果連「樂觀邊界」都是
    負的，代表這個策略在台股的稅費結構下大概率不值得做；如果兩個邊界
    橫跨正負，代表這個粒度的資料回答不了「到底賺不賺錢」，需要真的
    累積模擬倉數據(用即時盤中資料，不受日K粒度限制)才能進一步確認。

    進場條件：
    - 當日漲幅>=min_gain_pct%(預設8.5%，對應規則書的漲停/近漲停)
    - 當日成交量>=前5日均量的min_vol_multiple倍(預設2倍)
    - 當日成交量>=min_vol_lots張(預設3000張，yfinance的Volume是股數，
      除以1000換算成張)
    這裡沒有回測「五檔委買鎖單品質」(買一委買量/當日成交量>=20%)——
    委買量是即時盤中資料，日K歷史資料完全沒有這個欄位，這是誠實的
    範圍限制，不是遺漏。

    回傳 dict：{trades: [...], summary: {...}}
    """
    all_trades = []
    _fetch_errors = 0

    def _scan_one_symbol(symbol):
        hist = fetch_price_hist(symbol, period=f"{years}y")
        if hist is None or len(hist) < 30:
            return []
        _local_trades = []
        # i從5開始(需要前5日均量)，到len-2結束(需要隔天i+1的資料當出場)
        for i in range(5, len(hist) - 1):
            try:
                day1 = hist.iloc[i]
                prev_close = float(hist['Close'].iloc[i - 1])
                if prev_close <= 0:
                    continue
                gain_pct = (float(day1['Close']) - prev_close) / prev_close * 100
                if gain_pct < min_gain_pct:
                    continue
                avg_vol_5d = float(hist['Volume'].iloc[i - 5:i].mean())
                if avg_vol_5d <= 0 or float(day1['Volume']) < avg_vol_5d * min_vol_multiple:
                    continue
                vol_lots = float(day1['Volume']) / 1000.0
                if vol_lots < min_vol_lots:
                    continue

                entry_price = float(day1['Close'])
                day2 = hist.iloc[i + 1]
                day2_open = float(day2['Open'])
                day2_low = float(day2['Low'])
                if day2_open <= 0 or entry_price <= 0:
                    continue

                if day2_open <= entry_price:
                    exit_optimistic = exit_conservative = day2_open
                    exit_rule = "開盤不及格(規則1，精確重現)"
                    dipped_below_open = None   # 這個分類本來就不適用「有沒有跌破開盤」這個問題
                elif day2_low < day2_open:
                    exit_optimistic = day2_open
                    exit_conservative = day2_low
                    exit_rule = "早盤出場近似(規則2-4，樂觀/保守邊界)"
                    dipped_below_open = True
                else:
                    exit_optimistic = exit_conservative = day2_open
                    exit_rule = "早盤出場近似(規則2-4，樂觀/保守邊界)"
                    dipped_below_open = False

                _p_opt, _r_opt = _calc_overnight_flip_net_profit(entry_price, exit_optimistic)
                _p_con, _r_con = _calc_overnight_flip_net_profit(entry_price, exit_conservative)

                _local_trades.append({
                    "symbol": symbol,
                    "entry_date": hist.index[i].strftime("%Y-%m-%d"),
                    "exit_date": hist.index[i + 1].strftime("%Y-%m-%d"),
                    "entry_price": round(entry_price, 2), "day1_gain_pct": round(gain_pct, 2),
                    "vol_multiple": round(float(day1['Volume']) / avg_vol_5d, 2),
                    "exit_rule": exit_rule, "dipped_below_open": dipped_below_open,
                    "roi_optimistic_pct": round(_r_opt, 2), "roi_conservative_pct": round(_r_con, 2),
                    "profit_optimistic": round(_p_opt, 0), "profit_conservative": round(_p_con, 0),
                })
            except (IndexError, ValueError, TypeError, KeyError):
                continue
        return _local_trades

    print(f"[隔日沖回測] 開始掃描{len(symbols)}檔股票近{years}年歷史資料...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        _futures = {executor.submit(_scan_one_symbol, s): s for s in symbols}
        for _i, _future in enumerate(concurrent.futures.as_completed(_futures)):
            try:
                _trades = _future.result()
                all_trades.extend(_trades)
            except Exception:
                _fetch_errors += 1
            if (_i + 1) % 100 == 0:
                print(f"[隔日沖回測] 已處理{_i + 1}/{len(symbols)}檔，目前累積{len(all_trades)}筆符合進場條件的樣本...")

    if not all_trades:
        return {"trades": [], "summary": {
            "sample_count": 0, "note": f"掃描{len(symbols)}檔股票，近{years}年沒有任何一天同時符合"
                                       f"漲幅+量能進場條件，樣本數0，無法評估。",
        }}

    n = len(all_trades)
    win_opt = sum(1 for t in all_trades if t["roi_optimistic_pct"] > 0)
    win_con = sum(1 for t in all_trades if t["roi_conservative_pct"] > 0)
    avg_roi_opt = sum(t["roi_optimistic_pct"] for t in all_trades) / n
    avg_roi_con = sum(t["roi_conservative_pct"] for t in all_trades) / n
    total_profit_opt = sum(t["profit_optimistic"] for t in all_trades)
    total_profit_con = sum(t["profit_conservative"] for t in all_trades)

    # 【R98續131新增，總指揮官回測結果樂觀/保守差距很大(62.7% vs 21.4%勝率)，
    # 追查這個差距從哪裡來】把樣本拆成三層，才看得出「不確定性」真正集中
    # 在哪一段，而不是含糊地說「真實值落在中間」：
    # ①開盤不及格——精確結果，沒有樂觀/保守的差別，這段的數字是「確定」的。
    # ②跳空上漲、全天沒跌破開盤價——樂觀=保守，這段的數字也是「確定」的
    #   (規則2/3不會被觸發，只有規則4的09:15硬止損，用開盤價當估計雖然
    #   不是09:15當下的精確價格，但至少沒有「這天曾經跌破開盤」這個額外
    #   不確定性)。
    # ③跳空上漲、但當天曾經跌破開盤價——這段才是樂觀/保守真正分岔的來源，
    #   因為日K不知道「跌破開盤」發生在09:00-09:15這個關鍵窗口內、還是
    #   當天稍晚才發生(稍晚發生的話，用規則4的09:15硬止損，根本不會用
    #   到那個更低的價格)。
    def _tier_stats(_trades):
        if not _trades:
            return None
        _n = len(_trades)
        return {
            "count": _n,
            "win_rate_optimistic_pct": round(sum(1 for t in _trades if t["roi_optimistic_pct"] > 0) / _n * 100, 1),
            "win_rate_conservative_pct": round(sum(1 for t in _trades if t["roi_conservative_pct"] > 0) / _n * 100, 1),
            "avg_roi_optimistic_pct": round(sum(t["roi_optimistic_pct"] for t in _trades) / _n, 2),
            "avg_roi_conservative_pct": round(sum(t["roi_conservative_pct"] for t in _trades) / _n, 2),
        }

    tier_fail = [t for t in all_trades if t["dipped_below_open"] is None]
    tier_clean = [t for t in all_trades if t["dipped_below_open"] is False]
    tier_dipped = [t for t in all_trades if t["dipped_below_open"] is True]

    # 【day1_gain_pct分組】驗證「越接近真正漲停鎖死，隔天表現是不是真的
    # 比較穩定」——如果分組後高漲幅那組的樂觀/保守差距明顯比低漲幅那組
    # 小，代表進場門檻拉高(更接近真鎖單)有機會縮小這個不確定性，值得
    # 考慮把min_gain_pct門檻調更嚴；如果沒有明顯差異，代表這個門檻本身
    # 不是問題的根源。
    tier_near_limit = [t for t in all_trades if t["day1_gain_pct"] >= 9.5]
    tier_partial = [t for t in all_trades if t["day1_gain_pct"] < 9.5]

    summary = {
        "sample_count": n, "symbols_scanned": len(symbols), "fetch_errors": _fetch_errors,
        "years": years,
        "win_rate_optimistic_pct": round(win_opt / n * 100, 1),
        "win_rate_conservative_pct": round(win_con / n * 100, 1),
        "avg_roi_optimistic_pct": round(avg_roi_opt, 2),
        "avg_roi_conservative_pct": round(avg_roi_con, 2),
        "total_profit_optimistic": round(total_profit_opt, 0),
        "total_profit_conservative": round(total_profit_con, 0),
        "tier_open_fail": _tier_stats(tier_fail),
        "tier_gap_clean": _tier_stats(tier_clean),
        "tier_gap_dipped": _tier_stats(tier_dipped),
        "tier_near_limit_up": _tier_stats(tier_near_limit),
        "tier_partial_gain": _tier_stats(tier_partial),
        "note": "樂觀/保守是資料粒度限制下的兩個邊界估計，不是同一組交易的兩種可能結果——"
                "真實績效預期落在這兩者之間，詳見函式docstring的完整方法論說明。"
                "已扣除手續費(雙邊0.1425%，最低20元)+證交稅(賣出0.3%，非當沖稅率)。"
                "tier_gap_dipped那組才是樂觀/保守真正分岔的來源，其餘各組樂觀=保守"
                "(確定結果，不是估計)。",
    }
    return {"trades": all_trades, "summary": summary}


def stage_diag_backtest_overnight_flip(sb):
    """
    【R98續130新增，總指揮官指示：隔日沖策略先回測驗證，不用等模擬倉
    累積】backtest_overnight_flip()的排程端執行入口——一次性診斷用
    stage(跟diag_開頭其他工具同一類，不是每天排程跑的常態stage，用
    workflow_dispatch手動觸發)，因為多年份歷史資料的回測只需要跑一次
    看結果，不需要每天重算。

    股票池用get_scan_pool()（跟stage_signal/stage_smart_money_scan
    同一個約1074檔上市股票池）——回測要看的是「這個策略規則本身有沒有
    普遍的edge」，用全市場範圍才不會因為股票池選得太窄而漏掉真正該
    抓到的樣本，也不會因為只挑「現在熱門的股票」而有倖存者偏差。

    近2年歷史窗——這個策略的核心事件(漲停鎖碼)在市場上本來就是相對
    稀有事件，樣本數要夠才有統計意義，年數太短可能連幾十筆樣本都
    湊不到。

    結果透過Telegram推播完整摘要(樂觀/保守雙邊界的勝率+平均報酬+總
    損益，已扣手續費/證交稅)，讓總指揮官不用自己去查資料庫或log就能
    直接看到「這個策略到底值不值得投入」的答案。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    _info_rows = fetch_taiwan_stock_info_raw()
    listed_codes = fetch_listed_only_codes(_info_rows)
    pool, _raw_count = get_scan_pool(sb, listed_codes)
    if not pool:
        print("[隔日沖回測] 掃描池為空，本次無法執行。")
        _log_stage_run(sb, "diag_backtest_overnight_flip", run_date, gate_status="error",
                       note="掃描池為空，本次無法執行。")
        return

    result = backtest_overnight_flip(pool, years=2)
    summary = result["summary"]

    if summary["sample_count"] == 0:
        _msg = (f"🧪 [{run_date}] 隔日沖策略回測完成，但近2年掃描{len(pool)}檔股票"
               f"完全沒有任何一天同時符合「漲幅≥8.5%+量能≥2倍均量且≥3000張」的進場"
               f"條件，樣本數0，無法評估這套規則的績效。建議：可能是進場門檻設得偏嚴，"
               f"或近2年台股真的很少出現這種極端漲停鎖碼的情況，兩種都值得跟總指揮官"
               f"討論要不要放寬門檻再測一次。")
        notify_telegram(_msg)
        _log_stage_run(sb, "diag_backtest_overnight_flip", run_date, gate_status="error", note=_msg[:500])
        return

    _msg_lines = [
        f"🧪 [{run_date}] 隔日沖策略回測完成（近{summary['years']}年、"
        f"掃描{summary['symbols_scanned']}檔股票、{summary['sample_count']}筆符合進場條件的樣本）",
        "",
        f"📗 樂觀情境（假設早盤乾淨出清，接近開盤價）：",
        f"　勝率 {summary['win_rate_optimistic_pct']}%｜平均報酬 {summary['avg_roi_optimistic_pct']:+.2f}%"
        f"｜總損益 {summary['total_profit_optimistic']:+,.0f} 元（1張為單位加總）",
        "",
        f"📕 保守情境（假設盤中曾跌破開盤價、用當天最低價出清）：",
        f"　勝率 {summary['win_rate_conservative_pct']}%｜平均報酬 {summary['avg_roi_conservative_pct']:+.2f}%"
        f"｜總損益 {summary['total_profit_conservative']:+,.0f} 元（1張為單位加總）",
        "",
        "⚠️ 以上已扣除手續費(雙邊0.1425%)+證交稅(賣出0.3%，非當沖稅率)。樂觀/保守是"
        "日K資料粒度限制下的兩個邊界，不是兩種交易結果——真實績效預期落在中間。"
        "如果連保守情境扣稅費都是正的，這套規則值得認真考慮；如果連樂觀情境都是負的，"
        "大概率不值得投入；如果橫跨正負，這個粒度的資料還無法下定論，需要用模擬倉的"
        "即時盤中資料才能進一步確認。",
    ]
    _msg = "\n".join(_msg_lines)
    notify_telegram(_msg)
    print(f"[隔日沖回測] {_msg}")

    # 【R98續131新增，總指揮官反映樂觀/保守差距很大(62.7% vs 21.4%勝率)，
    # 追查這個差距的來源】分開推播第二則訊息，把樣本拆成三層，才看得出
    # 不確定性真正集中在哪一段，不是含糊地說「真實值落在中間」。
    def _fmt_tier(label, stats):
        if not stats:
            return f"・{label}：無樣本"
        if stats["win_rate_optimistic_pct"] == stats["win_rate_conservative_pct"]:
            return (f"・{label}（{stats['count']}筆，確定結果非估計）：勝率"
                   f"{stats['win_rate_optimistic_pct']}%｜均報酬{stats['avg_roi_optimistic_pct']:+.2f}%")
        return (f"・{label}（{stats['count']}筆，樂觀/保守有分岔）：樂觀勝率"
               f"{stats['win_rate_optimistic_pct']}%/保守{stats['win_rate_conservative_pct']}%"
               f"｜樂觀均報酬{stats['avg_roi_optimistic_pct']:+.2f}%/保守{stats['avg_roi_conservative_pct']:+.2f}%")

    _tier_lines = [
        f"🔬 [{run_date}] 隔日沖回測分層拆解（追查樂觀/保守差距的來源）",
        "",
        "【依隔天走勢分三層，只有第三層才有樂觀/保守之分】",
        _fmt_tier("①開盤不及格(規則1)", summary.get("tier_open_fail")),
        _fmt_tier("②跳空上漲、全天未跌破開盤", summary.get("tier_gap_clean")),
        _fmt_tier("③跳空上漲、但盤中曾跌破開盤", summary.get("tier_gap_dipped")),
        "",
        "👉 第③層筆數佔比越高，代表整體樂觀/保守差距主要是這層的不確定性"
        "撐起來的——這層才是「進場後隔天到底會不會被甩轎」的關鍵，也是原始"
        "規格書設計「跌破開盤價出50%/跌破VWAP全出」這兩條規則要處理的情境。",
        "",
        "【依當日漲幅分兩組，驗證「越接近真正漲停鎖死，表現是不是越穩定」】",
        _fmt_tier("漲幅≥9.5%(接近/等於漲停)", summary.get("tier_near_limit_up")),
        _fmt_tier("漲幅8.5%~9.5%(未到漲停)", summary.get("tier_partial_gain")),
        "",
        "👉 如果「接近漲停」那組的樂觀/保守差距明顯比較小、且平均報酬更好，"
        "代表把進場門檻拉高更接近真正鎖死，有機會提升這套策略的穩定性，"
        "值得下一輪測試調整門檻；如果兩組差不多，代表門檻本身不是問題根源。",
    ]
    _tier_msg = "\n".join(_tier_lines)
    notify_telegram(_tier_msg)
    print(f"[隔日沖回測] {_tier_msg}")

    _log_stage_run(sb, "diag_backtest_overnight_flip", run_date,
                   picked_count=summary["symbols_scanned"], executed_count=summary["sample_count"],
                   gate_status="normal",
                   note=f"樂觀勝率{summary['win_rate_optimistic_pct']}%/保守勝率"
                        f"{summary['win_rate_conservative_pct']}%，"
                        f"樂觀均報酬{summary['avg_roi_optimistic_pct']:+.2f}%/保守均報酬"
                        f"{summary['avg_roi_conservative_pct']:+.2f}%。")


def stage_overnight_flip_scan(sb):
    """
    【R98續132新增，R98續133改用永豐金Shioaji即時報價，總指揮官指示隔日沖
    策略路線A：進場篩選排程】

    13:13觸發，篩選當日符合「尾盤漲停鎖碼」條件的股票，寫進overnight_
    flip_positions表(status='pending')，推播Telegram讓總指揮官自己決定
    要不要手動下單——這支函式從頭到尾不會呼叫任何下單函式，跟check_
    shioaji_safety.py的鐵律完全一致。

    【R98續133修正R98續132的時間點誤判，總指揮官指出操作原理】R98續132
    原本排在收盤後5分鐘(13:35)，理由是「避開TWSE MIS全市場規模沒驗證過」
    ——但這個判斷漏看了策略的操作原理：要在13:25前掃完並下單，收盤後
    掃完等於進場視窗已經關了、這批股票今天已經沒辦法用限價單排隊排
    進去，整個進場篩選失去意義。這是判斷優先順序錯了——不能為了資料源
    穩定度犧牲策略本身能不能執行，總指揮官指示：TWSE不穩就換永豐金。

    【改用永豐金Shioaji的理由】永豐金是正式券商API，本來就是為了「批次
    查詢報價」這種用途設計的，不是像TWSE MIS那樣的非官方端點，而且
    R98續121已經把連線常駐快取做好——一次觸發只需要付一次login
    成本(常駐連線)，不需要每批重新登入。直接呼叫fetch_shioaji_
    snapshot()，跳過fetch_live_quotes_resilient()原本「先試TWSE MIS、
    失敗才退回永豐金」的判斷順序——這裡要快、要準，沒有必要先賭一次
    大概率失敗的TWSE MIS嘗試。

    【批次大小，防呆設計】1074檔全市場一次性傳給api.snapshots()，這個
    規模在這個系統裡從沒驗證過永豐金這支API能不能一次處理——用150檔
    一批分批查詢，任一批失敗只跳過那一批繼續下一批，不會因為一批壞掉
    拖垮整個掃描。用的是R98續121已經做好的常駐連線，批次之間不需要
    重新login。

    【prev_close/5日均量基準用yfinance，不是即時資料】yfinance的歷史
    日K在盤中查詢時，最後一筆本來就是「昨天」(今天還沒收盤，日K不會有
    今天)，這剛好就是我要的基準值，不用額外處理。5日均量用最近5筆
    (iloc[-5:])。

    【進場門檻，R98續131回測驗證過的版本】原始規格書是漲幅≥8.5%，
    R98續131的回測分層拆解證實：漲幅≥9.5%(接近/等於真正漲停)那組樂觀
    勝率65.5%/保守22.7%，明顯優於8.5%-9.5%那組(樂觀38.5%/保守10.8%)，
    而且拿掉8.5%-9.5%只損失10.4%的樣本量——這裡改用9.5%當門檻，不是
    照抄規格書原始數字。

    【隔日沖分點警示，總指揮官指示要接上既有標籤】查broker_flows今天
    買超第一名的分點，比對DAY_TRADER_BROKERS靜態名單+動態統計名單——
    這個標籤在系統裡的既有用法是「⚠️警示」(dashangdao.py既有的用法：
    「同一分點底下客戶眾多，這不代表這筆一定是隔日沖操作，但今天大買，
    留意隔天是否開高倒貨」)，不是加分項。這裡沿用同一個定位：命中的
    股票會特別標記警示，但不會被自動排除——是否要因為這個警示放棄
    這檔標的，留給總指揮官自己判斷，跟現有系統的用法一致。

    【R98續134新增備援觸發點，R98續136調整時間，仿照stage_intraday_kbar
    既有的09:24+09:29雙觸發點設計】GitHub Actions排程觸發延遲是平台
    層級風險，這個排程只有12分鐘可用視窗(13:13觸發到13:25下單截止)，
    比intraday_kbar的09:24(還有到10:00約36分鐘可用)更禁不起delay。
    加一個13:16的備援觸發點(見system_scheduler.yml)，觸發時先檢查今天
    13:13那次是否已經正常跑過——如果today已經有一筆gate_status='normal'
    的紀錄，
    代表主要觸發已經成功執行過(不管有沒有找到候選標的，只要正常跑完
    就算成功)，備援就直接跳過，不重複執行；如果今天完全沒有紀錄、或
    紀錄顯示是error，備援才真的接手執行。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    MIN_GAIN_PCT = 9.5
    MIN_VOL_MULTIPLE = 2.0
    MIN_VOL_LOTS = 3000
    SHIOAJI_CHUNK_SIZE = 150

    try:
        _today_runs = (sb.table("system_run_log").select("gate_status")
                      .eq("run_date", run_date).eq("stage", "overnight_flip_scan")
                      .execute().data) or []
        _healthy_prior_run = any(r.get("gate_status") == "normal" for r in _today_runs)
        if _healthy_prior_run:
            print(f"[隔日沖進場篩選] 今天({run_date})已經有一筆gate_status=normal的紀錄，"
                  f"本次判斷是備援觸發點接手到已經正常執行過的情況，跳過重複執行，"
                  f"避免同一天重複掃描造成資料重複寫入。")
            return
        if _today_runs:
            print(f"[隔日沖進場篩選] 今天已有{len(_today_runs)}筆紀錄，但都不是"
                  f"gate_status=normal(可能是13:13那次觸發delay或失敗)，"
                  f"本次視為備援接手，正常繼續執行。")
    except Exception as e:
        print(f"[隔日沖進場篩選] 檢查今天既有執行紀錄失敗：{e}，保守起見繼續正常執行"
              f"（查詢本身失敗不該擋住掃描執行）。")

    sj_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
    sj_secret = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
    if not sj_key or not sj_secret:
        _msg = (f"⚠️ [{run_date}] 隔日沖進場篩選：沒有設定永豐金Shioaji金鑰"
               f"(SHIOAJI_API_KEY/SHIOAJI_SECRET_KEY)，這個排程需要即時報價"
               f"才能在收盤前掃完全市場，本次無法執行。")
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_scan", run_date, gate_status="error", note=_msg[:500])
        return

    _info_rows = fetch_taiwan_stock_info_raw()
    name_map = fetch_name_map(_info_rows)
    listed_codes = fetch_listed_only_codes(_info_rows)
    pool, raw_count = get_scan_pool(sb, listed_codes)
    if not pool:
        _msg = f"⚠️ [{run_date}] 隔日沖進場篩選：掃描池為空，本次無法執行。"
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_scan", run_date, gate_status="error", note=_msg[:500])
        return

    # 【永豐金即時報價，分批查詢】
    print(f"[隔日沖進場篩選] 對{len(pool)}檔股票查詢永豐金即時報價(每批{SHIOAJI_CHUNK_SIZE}檔)...")
    live_quotes = {}
    _chunk_fail_count = 0
    for _i in range(0, len(pool), SHIOAJI_CHUNK_SIZE):
        _chunk = pool[_i:_i + SHIOAJI_CHUNK_SIZE]
        try:
            _chunk_result = fetch_shioaji_snapshot(_chunk, sj_key, sj_secret)
            live_quotes.update(_chunk_result)
        except Exception as e:
            _chunk_fail_count += 1
            print(f"[隔日沖進場篩選] 第{_i // SHIOAJI_CHUNK_SIZE + 1}批"
                  f"({len(_chunk)}檔)查詢失敗，跳過這批繼續下一批：{type(e).__name__}: {e}")
            continue

    if not live_quotes:
        _msg = (f"⚠️ [{run_date}] 隔日沖進場篩選：永豐金即時報價全部查詢失敗"
               f"(嘗試了{len(pool)}檔、{_chunk_fail_count}批全部失敗)，本次無法執行。"
               f"請檢查Shioaji連線狀態。")
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_scan", run_date, gate_status="error", note=_msg[:500])
        return

    print(f"[隔日沖進場篩選] 即時報價查詢完成，{len(live_quotes)}/{len(pool)}檔取得報價"
          f"（{_chunk_fail_count}批查詢失敗）。開始比對歷史資料算漲幅/量能...")

    # 只對「有即時報價」的股票才去查歷史資料，避免浪費yfinance查詢額度
    _quoted_symbols = [s for s in pool if live_quotes.get(s, {}).get('price')]

    # 【R99】量比自我檢查(canary)用：收集所有有算出量比的股票，之後看中位數量級
    _all_vol_multiples = []

    def _check_one(symbol):
        live = live_quotes.get(symbol)
        if not live or not live.get('price'):
            return None
        # period="2mo"：只需要近幾週資料算5日均量+昨收，不用像
        # backtest_overnight_flip()那樣抓2年歷史，這裡要快、要涵蓋
        # 全市場，抓越少資料越好。
        hist = fetch_price_hist(symbol, period="2mo")
        if hist is None or len(hist) < 6:
            return None
        try:
            # 盤中查詢時，yfinance日K最後一筆本來就是「昨天」，直接當prev_close。
            prev_close = float(hist['Close'].iloc[-1])
            # 【R99單位修正】即時量是「張」、日K Volume是「股」，統一在純函式
            # evaluate_overnight_flip_candidate內換算（見該函式docstring）。
            ev = evaluate_overnight_flip_candidate(
                live.get('price'), live.get('volume'), prev_close,
                list(hist['Volume'].iloc[-5:]),
                min_gain_pct=MIN_GAIN_PCT, min_vol_multiple=MIN_VOL_MULTIPLE,
                min_vol_lots=MIN_VOL_LOTS)
            if ev["vol_multiple"] is not None:
                _all_vol_multiples.append(ev["vol_multiple"])
            if not ev["passed"]:
                return None
            return {
                "symbol": symbol, "entry_price": round(float(live['price']), 2),
                "day1_gain_pct": ev["gain_pct"],
                "vol_multiple": ev["vol_multiple"],
            }
        except (IndexError, ValueError, TypeError, KeyError):
            return None

    print(f"[隔日沖進場篩選] {len(_quoted_symbols)}檔有即時報價，開始比對歷史資料...")
    candidates = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        _futures = {executor.submit(_check_one, s): s for s in _quoted_symbols}
        for _future in concurrent.futures.as_completed(_futures):
            try:
                r = _future.result()
            except Exception:
                r = None
            if r:
                candidates.append(r)

    # 【R99 canary】13:13時全市場累計量約為均量的0.5~1.5倍，量比中位數應落在
    # 0.05~20之間；若落在區間外，幾乎必定是單位(張/股)又錯了，直接推播警告，
    # 避免再次「靜默0候選16次」。
    try:
        if len(_all_vol_multiples) >= 30:
            _sorted_vm = sorted(_all_vol_multiples)
            _median_vm = _sorted_vm[len(_sorted_vm) // 2]
            if not (0.05 <= _median_vm <= 20):
                notify_telegram(f"⚠️ [{run_date}] 隔日沖進場篩選量級自我檢查異常：全市場"
                                f"量比中位數={_median_vm}（正常約0.05~20），疑似成交量單位"
                                f"(張/股)不一致，本次候選結果不可信，請人工確認。")
            else:
                print(f"[隔日沖進場篩選] 量級自我檢查通過：量比中位數={_median_vm}"
                      f"（樣本{len(_all_vol_multiples)}檔）。")
    except Exception as _cn_e:
        print(f"[隔日沖進場篩選] 量級自我檢查失敗(不影響結果)：{_cn_e}")

    if not candidates:
        _msg = (f"🔍 [{run_date}] 隔日沖進場篩選完成，掃描{len(pool)}檔股票"
               f"（{len(_quoted_symbols)}檔取得即時報價），"
               f"今天沒有任何一檔同時符合「漲幅≥{MIN_GAIN_PCT}%+量能≥{MIN_VOL_MULTIPLE}倍"
               f"均量且≥{MIN_VOL_LOTS}張」的進場條件，今晚沒有候選標的。")
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_scan", run_date, picked_count=len(pool),
                       executed_count=0, gate_status="normal", note=_msg[:500])
        return

    # 排除已經在追蹤中的標的，避免同一檔重複進場(例如前一天進場、還沒
    # 出場，今天又剛好再次符合條件)。
    try:
        _held = (sb.table("overnight_flip_positions").select("symbol")
                .in_("status", ["pending", "holding"]).execute().data) or []
        _held_symbols = {h["symbol"] for h in _held}
    except Exception as e:
        print(f"[隔日沖進場篩選] 查詢既有持倉失敗，視為沒有既有持倉繼續："
              f"{type(e).__name__}: {e}")
        _held_symbols = set()
    _before_dedup = len(candidates)
    candidates = [c for c in candidates if c["symbol"] not in _held_symbols]
    if _before_dedup > len(candidates):
        print(f"[隔日沖進場篩選] {_before_dedup - len(candidates)}檔已經在追蹤中，本次跳過。")

    if not candidates:
        _msg = (f"🔍 [{run_date}] 隔日沖進場篩選完成，符合條件的標的都已經在追蹤中，"
               f"今天沒有新的候選標的。")
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_scan", run_date, picked_count=len(pool),
                       executed_count=0, gate_status="normal", note=_msg[:500])
        return

    _dyn_brokers = {}
    try:
        _dyn_brokers = get_dynamic_day_trader_brokers(sb) or {}
    except Exception as e:
        print(f"[隔日沖進場篩選] 讀取動態隔日沖分點名單失敗(退回純靜態名單判斷)："
              f"{type(e).__name__}: {e}")

    rows_to_save = []
    for c in candidates:
        _broker_name, _caution = None, False
        try:
            _res = (sb.table("broker_flows").select("broker_name,net_shares")
                   .eq("symbol", c["symbol"]).eq("log_date", run_date)
                   .order("net_shares", desc=True).limit(1).execute())
            if _res.data and _res.data[0].get("net_shares", 0) > 0:
                _broker_name = _res.data[0]["broker_name"]
                _caution = check_day_trader_alert(_broker_name, _dyn_brokers)
        except Exception as e:
            print(f"[隔日沖進場篩選] {c['symbol']} 查詢買超分點失敗(不影響進場判斷，"
                  f"只是這檔不會有分點警示標記)：{type(e).__name__}: {e}")
        rows_to_save.append({
            "symbol": c["symbol"], "name": name_map.get(c["symbol"], c["symbol"]),
            "entry_date": run_date, "entry_price": c["entry_price"],
            "day1_gain_pct": c["day1_gain_pct"], "vol_multiple": c["vol_multiple"],
            "day_trader_caution": _caution, "day_trader_broker": _broker_name,
            "status": "pending",
        })

    try:
        sb.table("overnight_flip_positions").insert(rows_to_save).execute()
        print(f"[隔日沖進場篩選] 已存入{len(rows_to_save)}檔候選標的。")
    except Exception as e:
        _msg = (f"⚠️ [{run_date}] 隔日沖進場篩選：找到{len(rows_to_save)}檔候選，"
               f"但寫入overnight_flip_positions失敗：{e}"
               f"（可能是尚未在Supabase建立這張表）")
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_scan", run_date, gate_status="error", note=_msg[:500])
        return

    rows_to_save.sort(key=lambda x: x["day1_gain_pct"], reverse=True)
    _lines = [f"🔍 [{run_date}] 隔日沖進場篩選完成（漲幅≥{MIN_GAIN_PCT}%門檻，"
             f"掃描{len(pool)}檔、{len(rows_to_save)}檔符合條件）", ""]
    for r in rows_to_save:
        _caution_mark = "\n　　⚠️買超第一名疑似隔日沖分點，留意隔天開高倒貨風險" if r["day_trader_caution"] else ""
        _lines.append(f"・{r['symbol']} {r['name']}　漲幅{r['day1_gain_pct']}%｜"
                      f"量能{r['vol_multiple']}倍｜現價{r['entry_price']}(13:13即時報價){_caution_mark}")
    _lines.append("")
    _lines.append("⏰ 13:25前是這批股票的下單視窗，只是提醒、不會自動下單。"
                  "如果要進場，記得用限價單掛漲停價、留意撤單防呆(明天開盤如果"
                  "沒鎖住，不要追價)。隔天09:00-09:15會有出場監控排程提醒你"
                  "四條出場規則的觸發狀況。")
    _msg = "\n".join(_lines)
    notify_telegram(_msg)
    print(f"[隔日沖進場篩選] {_msg}")
    _log_stage_run(sb, "overnight_flip_scan", run_date, picked_count=len(pool),
                   executed_count=len(rows_to_save), gate_status="normal",
                   note=f"{len(rows_to_save)}檔符合條件，其中"
                        f"{sum(1 for r in rows_to_save if r['day_trader_caution'])}檔有隔日沖分點警示。")


_OVERNIGHT_FLIP_EXIT_REASON_ZH = {
    "open_fail": "開盤不及格",
    "break_open": "跌破開盤價(出50%)",
    "break_vwap": "跌破VWAP持續約15秒",
    "hard_stop_0915": "09:15時間硬止損",
}


def _process_overnight_flip_tick(state, entry_price, price, volume, tick_open, now_dt, is_new_tick=True):
    """
    【R98續137改寫，總指揮官指示：出場監控原本每10秒呼叫一次snapshots()
    的輪詢設計，經上網查證Shioaji官方文件證實違反使用規範——官方明文
    「snapshots/ticks/kbars是請求型查詢，設計給盤後分析用，不是即時
    報價來源。最常見的誤用就是在交易時段內反覆輪詢snapshots當作即時
    報價...超過請求頻率限制或造成系統過載，帳號會被停權」，而且即使
    沒踩到明確的數字門檻，官方也保留「持續監控系統負載，過度使用一樣
    可能停權」的權利。R98續135的10秒輪詢設計正是這個「最常見誤用」的
    典型案例，必須改掉。

    正確做法是api.subscribe()(訂閱式)+callback(事件驅動)：訂閱後由
    永豐金伺服器主動推播每一筆新報價，不用自己反覆去問，官方文件明確
    說「訂閱推播不計入流量」，這是文件建議的正確即時資料取得方式。

    這支函式是新架構下的核心判斷邏輯：不再是「每次輪詢處理一批股票」，
    改成「每次收到一筆tick(或主執行緒定期重新檢查時間)，處理一檔股票」
    ——因為訂閱式資料是每檔股票各自非同步推送，不是像輪詢那樣同步一批
    一起到。一樣抽成純函式(不碰時間流逝、不碰I/O)方便測試，呼叫端
    (stage_overnight_flip_exit_monitor)才是真正碰Shioaji callback/
    threading的地方。

    【VWAP近似算法】沒有真實逐筆全市場成交資料可以算「真正」的VWAP
    (那需要交易所層級的完整成交紀錄)，這裡用「收到的每一筆tick，其
    volume視為這筆tick的增量成交量」累加成近似VWAP——這比R98續135的
    版本更準確，因為現在是真正的tick事件，不是每10秒才抽樣一次。

    【規則3「持續15秒」，這次是真正的15秒，不是近似】改用真實時間戳
    (below_vwap_since記錄「價格第一次跌破VWAP」的實際時間，跟now_dt
    的差距直接比對是否>=15秒)——不再像輪詢版本那樣受限於「連續2輪
    (10-20秒)」這種粗略近似，這是訂閱式架構帶來的精確度提升。

    state: 單一symbol的狀態dict，欄位：
      remaining_pct(100/50/0), today_open, cum_vol_base,
      vwap_num, vwap_den, below_vwap_since(datetime或None),
      last_price, last_vwap
    entry_price: 這檔的進場價
    price/volume/tick_open: 這次tick的收盤價/總量/開盤價(is_new_tick=True
      時才有意義；is_new_tick=False時這三個參數不會被使用，純粹是主
      執行緒定期用now_dt重新檢查「跌破VWAP的時間是否已經到15秒」，
      不需要新報價，用state裡已經記錄的值即可判斷)
    now_dt: 當下時間(TAIPEI_TZ)
    is_new_tick: True=真的收到新tick，會更新VWAP累加值；False=主執行緒
      定期重新檢查(沒有新報價時，時間仍在流逝，「已經跌破15秒」這件事
      本身不需要新報價才能確認，只需要時間到)

    回傳這次新觸發的出場事件list：[{"pct":, "price":, "reason":, "time":}, ...]
    (呼叫端會補上symbol欄位，這裡不重複帶，因為呼叫端本來就知道是哪一檔)
    """
    events = []
    if state["remaining_pct"] <= 0:
        return events

    now_iso = now_dt.strftime("%H:%M:%S")

    if is_new_tick:
        if state["today_open"] is None:
            # 優先用tick自帶的open欄位(Shioaji的Tick物件本來就有這個
            # 欄位，反映「今天的開盤價」，比「假設第一筆tick=開盤價」
            # 更可靠——萬一訂閱在開盤瞬間漏接第一筆，用tick.open欄位
            # 還是能正確拿到真正的開盤價，不會因為漏接第一筆而錯亂)。
            state["today_open"] = float(tick_open) if tick_open else price
            if entry_price and price <= entry_price:
                events.append({"pct": state["remaining_pct"], "price": price,
                               "reason": "open_fail", "time": now_iso})
                state["remaining_pct"] = 0
                state["last_price"] = price
                return events

        d_vol = max(0.0, volume - (state["cum_vol_base"] or 0.0))
        state["cum_vol_base"] = volume
        if d_vol > 0:
            state["vwap_num"] += price * d_vol
            state["vwap_den"] += d_vol
        state["last_price"] = price
        state["last_vwap"] = (state["vwap_num"] / state["vwap_den"]) if state["vwap_den"] > 0 else price

        # 規則2：跌破開盤價——只在還沒出過場(100%)時觸發，出50%，只
        # 觸發一次。
        if state["remaining_pct"] == 100 and state["today_open"] and price < state["today_open"]:
            events.append({"pct": 50, "price": price, "reason": "break_open", "time": now_iso})
            state["remaining_pct"] = 50

        # 更新「跌破VWAP的起始時間」——第一次跌破時記錄時間戳，回到
        # VWAP之上就清掉(代表這次「跌破」的觀察中止，下次再跌破要重新
        # 算15秒，不能延續之前已經清掉的計時)。
        if price < state["last_vwap"]:
            if state["below_vwap_since"] is None:
                state["below_vwap_since"] = now_dt
        else:
            state["below_vwap_since"] = None

    # 規則3：不管是不是新tick觸發的，只要「已經跌破VWAP的時間」達到
    # 15秒門檻，就出清剩餘部位——這一段不需要新報價才能判斷，時間到
    # 了就是到了，用state裡已經記錄的last_price(不管是剛才這筆新tick
    # 更新的、還是之前某一筆tick留下的最後已知價格)。
    if state["below_vwap_since"] is not None and state["remaining_pct"] > 0:
        elapsed = (now_dt - state["below_vwap_since"]).total_seconds()
        if elapsed >= 15:
            events.append({"pct": state["remaining_pct"], "price": state["last_price"],
                           "reason": "break_vwap", "time": now_iso})
            state["remaining_pct"] = 0

    return events


def stage_overnight_flip_exit_monitor(sb):
    """
    【R98續135新增，R98續137改用訂閱式(subscribe+callback)重寫，總指揮官
    指示隔日沖策略路線A：出場監控排程】

    09:00觸發，對昨天進場篩選排程篩出、還沒出場(status='pending')的
    持倉，訂閱永豐金Shioaji的即時Tick報價，監控到09:15，依序判斷規格書
    的四條出場規則，觸發時即時推播Telegram提醒總指揮官手動執行。全程
    不呼叫任何下單函式，check_shioaji_safety.py確認通過。

    【R98續137重寫的原因，重要】R98續135原本用「每10秒呼叫一次
    fetch_shioaji_snapshot()」的輪詢設計，總指揮官要求動工前先上網
    查證，結果發現Shioaji官方文件明文警告：snapshots/ticks/kbars是
    「請求型」查詢，設計給盤後分析用，「最常見的誤用就是在交易時段內
    反覆輪詢snapshots當作即時報價」，這樣做「即使沒有踩到明確的請求
    頻率數字門檻，公司持續監控系統負載，過度使用一樣可能被停權」。
    R98續135的設計正是這個誤用模式的典型案例。

    改用api.subscribe()(訂閱式，事件驅動)+callback——官方文件明確說
    「訂閱推播不計入流量」，是文件建議的正確做法：訂閱後由永豐金伺服器
    主動把每一筆新報價推送過來，觸發我們註冊的callback，不用自己反覆
    去問。

    【架構】callback執行緒(Shioaji SDK內部管理)收到新tick時：
    ①用_process_overnight_flip_tick()判斷這筆tick有沒有觸發任何出場
    規則 ②有觸發的事件丟進thread-safe的queue，不在callback裡直接做
    I/O(官方建議「callback裡避免繁重運算」，Telegram推播/DB寫入這種
    網路I/O更不該放在callback裡)。主執行緒每秒醒來一次(純粹檢查queue
    +檢查時間，不呼叫任何Shioaji API，不算輪詢誤用)：處理queue裡的
    事件(推播+標記)、順便讓_process_overnight_flip_tick()重新檢查
    「跌破VWAP的時間是否已經到15秒」(這一段不需要新tick、只是時間
    在走，用主執行緒的定期喚醒順便確認，這個檢查本身是純運算，不是
    對Shioaji的API呼叫)。

    【規則4的09:15硬止損，這次不用額外查詢】舊版在09:15時額外呼叫一次
    fetch_shioaji_snapshot()拿最後價格——新版直接用訂閱過程中callback
    持續更新的state[symbol]["last_price"](真正的最後一筆成交價)，
    不需要也不應該在收尾時再多打一次API，訂閱期間累積的資料本來就夠。

    【多階段出場的損益計算，跟R98續135版本相同】一個部位可能先出50%
    (規則2)、剩下50%之後才出(規則3或規則4)，用「各階段出場比例」當
    權重算加權平均出場價，套進_calc_overnight_flip_net_profit()算
    最終損益。

    【備援觸發機制，跟R98續136一致】函式開頭用「宣告」機制檢查今天
    有沒有任何一筆執行紀錄，避免主要(09:00)/備援(09:03)兩個觸發點
    同時搶同一批持倉的監控權。
    """
    import threading
    import queue as _queue_module

    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    END_HOUR, END_MINUTE = 9, 15
    MAIN_LOOP_INTERVAL_SEC = 1   # 純粹檢查queue+時間，不呼叫任何API，不算輪詢誤用

    # 【R98續136新增備援觸發點的「宣告」機制，維持不變】
    try:
        _today_claims = (sb.table("system_run_log").select("id")
                        .eq("run_date", run_date).eq("stage", "overnight_flip_exit_monitor")
                        .execute().data) or []
        if _today_claims:
            print(f"[隔日沖出場監控] 今天({run_date})已經有overnight_flip_exit_monitor的"
                  f"執行紀錄(不管是主要觸發已經開始、還是已經完成)，本次判斷是備援觸發點，"
                  f"為避免同時跑兩個監控互相干擾，直接跳過。")
            return
    except Exception as e:
        print(f"[隔日沖出場監控] 檢查今天既有執行紀錄失敗：{e}，保守起見繼續正常執行"
              f"（查詢本身失敗不該擋住監控執行，寧可偶爾重複跑，也不要該跑的時候沒跑）。")

    _log_stage_run(sb, "overnight_flip_exit_monitor", run_date, gate_status="running",
                   note="監控已開始(可能是主要或備援觸發點)，此紀錄防止另一個觸發點重複執行。")

    sj_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
    sj_secret = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
    if not sj_key or not sj_secret:
        _msg = f"⚠️ [{run_date}] 隔日沖出場監控：沒有設定永豐金Shioaji金鑰，本次無法執行監控。"
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_exit_monitor", run_date, gate_status="error", note=_msg[:500])
        return

    try:
        positions = (sb.table("overnight_flip_positions").select("*")
                    .eq("status", "pending").execute().data) or []
    except Exception as e:
        _msg = f"⚠️ [{run_date}] 隔日沖出場監控：讀取持倉失敗：{e}"
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_exit_monitor", run_date, gate_status="error", note=_msg[:500])
        return

    if not positions:
        print(f"[隔日沖出場監控] 沒有status='pending'的持倉，今天沒有需要監控的部位。")
        _log_stage_run(sb, "overnight_flip_exit_monitor", run_date, gate_status="normal",
                       note="沒有待出場的持倉。")
        return

    entry_prices = {p["symbol"]: float(p["entry_price"]) for p in positions}
    name_map = {p["symbol"]: p.get("name", p["symbol"]) for p in positions}
    state = {p["symbol"]: {
        "remaining_pct": 100, "today_open": None, "cum_vol_base": None,
        "vwap_num": 0.0, "vwap_den": 0.0, "below_vwap_since": None,
        "last_price": None, "last_vwap": None,
    } for p in positions}
    all_events = []
    _state_lock = threading.Lock()
    _event_queue = _queue_module.Queue()

    try:
        import shioaji as sj
    except ImportError as e:
        _msg = f"⚠️ [{run_date}] 隔日沖出場監控：shioaji套件未安裝：{e}"
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_exit_monitor", run_date, gate_status="error", note=_msg[:500])
        return

    # 【2026-10-12 修正】原呼叫網頁版專用的 Streamlit 快取函式（排程環境不存在→NameError），改用共用的唯讀登入
    api = _wc.open_shioaji_readonly(sj_key, sj_secret)
    if api is None:
        _msg = f"⚠️ [{run_date}] 隔日沖出場監控：Shioaji 唯讀登入失敗"
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_exit_monitor", run_date, gate_status="error", note=_msg[:500])
        return

    def _on_tick(exchange, tick):
        # 【官方建議：callback裡避免繁重運算】這裡只做輕量的純運算+
        # 把事件丟進queue，不在這裡做任何I/O(Telegram/DB都留給主執行緒)。
        _sym = tick.code
        if _sym not in state:
            return
        _now = datetime.now(TAIPEI_TZ)
        with _state_lock:
            _new_events = _process_overnight_flip_tick(
                state[_sym], entry_prices.get(_sym), float(tick.close), float(tick.total_volume),
                float(tick.open) if tick.open else None, _now, is_new_tick=True)
        for ev in _new_events:
            ev["symbol"] = _sym
            _event_queue.put(ev)

    api.set_on_tick_stk_v1_callback(_on_tick)

    contracts = []
    for sym in state.keys():
        try:
            c = api.Contracts.Stocks[sym]
            if c is not None:
                contracts.append(c)
        except Exception as e:
            print(f"[隔日沖出場監控] {sym} 查不到Contract物件，這檔無法訂閱：{type(e).__name__}: {e}")

    if not contracts:
        _msg = f"⚠️ [{run_date}] 隔日沖出場監控：{len(state)}檔持倉全部查不到Contract物件，無法訂閱。"
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_exit_monitor", run_date, gate_status="error", note=_msg[:500])
        return

    for c in contracts:
        try:
            api.subscribe(c, quote_type=sj.QuoteType.Tick)
        except Exception as e:
            print(f"[隔日沖出場監控] {c.code} 訂閱失敗：{type(e).__name__}: {e}")

    _end_dt = datetime.now(TAIPEI_TZ).replace(hour=END_HOUR, minute=END_MINUTE, second=0, microsecond=0)
    print(f"[隔日沖出場監控] 已訂閱{len(contracts)}檔持倉的即時報價：{list(state.keys())}，"
          f"監控到{_end_dt.strftime('%H:%M')}為止(訂閱式，非輪詢)。")

    while datetime.now(TAIPEI_TZ) < _end_dt and any(st["remaining_pct"] > 0 for st in state.values()):
        # 處理queue裡累積的事件(callback執行緒放進來的)——這段才是真正
        # 做I/O(Telegram推播)的地方，刻意留在主執行緒，不放進callback。
        while True:
            try:
                ev = _event_queue.get_nowait()
            except _queue_module.Empty:
                break
            all_events.append(ev)
            _reason_zh = _OVERNIGHT_FLIP_EXIT_REASON_ZH.get(ev["reason"], ev["reason"])
            _msg = (f"🔔 [{ev['time']}] {ev['symbol']} {name_map.get(ev['symbol'], '')} "
                   f"觸發「{_reason_zh}」，建議出清{ev['pct']}%部位，目前價格{ev['price']:.2f}")
            notify_telegram(_msg)
            print(f"[隔日沖出場監控] {_msg}")

        # 定期重新檢查「跌破VWAP的時間是否已經到15秒」——這段不呼叫
        # 任何Shioaji API，純粹是本地時間比對，不算輪詢誤用。
        _now = datetime.now(TAIPEI_TZ)
        with _state_lock:
            for sym, st in state.items():
                if st["remaining_pct"] <= 0:
                    continue
                _recheck_events = _process_overnight_flip_tick(
                    st, entry_prices.get(sym), 0, 0, None, _now, is_new_tick=False)
                for ev in _recheck_events:
                    ev["symbol"] = sym
                    _event_queue.put(ev)

        time.sleep(MAIN_LOOP_INTERVAL_SEC)

    # 把迴圈結束前最後可能還沒處理到的事件清空(定期檢查跟while條件之間
    # 有極小的時間差，這裡確保不漏接)。
    while True:
        try:
            ev = _event_queue.get_nowait()
        except _queue_module.Empty:
            break
        all_events.append(ev)
        _reason_zh = _OVERNIGHT_FLIP_EXIT_REASON_ZH.get(ev["reason"], ev["reason"])
        _msg = (f"🔔 [{ev['time']}] {ev['symbol']} {name_map.get(ev['symbol'], '')} "
               f"觸發「{_reason_zh}」，建議出清{ev['pct']}%部位，目前價格{ev['price']:.2f}")
        notify_telegram(_msg)
        print(f"[隔日沖出場監控] {_msg}")

    for c in contracts:
        try:
            api.unsubscribe(c, quote_type=sj.QuoteType.Tick)
        except Exception as e:
            print(f"[隔日沖出場監控] {c.code} 取消訂閱失敗(不影響已經記錄的結果)：{type(e).__name__}: {e}")

    # 規則4：09:15時間硬止損——還沒出清的部位，不管賺賠強制出清。用
    # 訂閱過程中callback持續更新的last_price，不額外呼叫API。
    now_iso = datetime.now(TAIPEI_TZ).strftime("%H:%M:%S")
    for sym, st in state.items():
        if st["remaining_pct"] > 0:
            _price = st.get("last_price")
            _pct_before_reset = st["remaining_pct"]
            if _price:
                all_events.append({"symbol": sym, "pct": _pct_before_reset, "price": _price,
                                   "reason": "hard_stop_0915", "time": now_iso})
                st["remaining_pct"] = 0
                _msg = (f"⏰ [{now_iso}] {sym} {name_map.get(sym, '')} 到達09:15時間硬止損，"
                       f"建議出清剩餘{_pct_before_reset}%部位，目前價格{_price:.2f}")
                notify_telegram(_msg)
                print(f"[隔日沖出場監控] {_msg}")
            else:
                print(f"[隔日沖出場監控] {sym} 09:15仍完全沒收到任何tick，這檔無法計算"
                      f"出場結果，維持status='pending'，需要總指揮官人工確認。")

    # 彙總每個部位最終結果(可能分階段出場)，寫回DB。
    _events_by_symbol = {}
    for ev in all_events:
        _events_by_symbol.setdefault(ev["symbol"], []).append(ev)

    _summary_lines = []
    for sym, evs in _events_by_symbol.items():
        _total_pct = sum(e["pct"] for e in evs)
        if _total_pct <= 0:
            continue
        _blended_price = sum(e["pct"] * e["price"] for e in evs) / _total_pct
        _reasons = "+".join(dict.fromkeys(_OVERNIGHT_FLIP_EXIT_REASON_ZH.get(e["reason"], e["reason"]) for e in evs))
        _entry = entry_prices[sym]
        _pnl, _roi = _calc_overnight_flip_net_profit(_entry, _blended_price)
        try:
            sb.table("overnight_flip_positions").update({
                "status": "exited", "exit_date": run_date, "exit_price": round(_blended_price, 2),
                "exit_reason": _reasons, "realized_roi": round(_roi, 2), "realized_pnl": round(_pnl, 0),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }).eq("symbol", sym).eq("status", "pending").execute()
        except Exception as e:
            print(f"[隔日沖出場監控] {sym} 寫回出場結果失敗：{type(e).__name__}: {e}")
            continue
        _summary_lines.append(f"・{sym} {name_map.get(sym, '')}　{_reasons}｜"
                              f"出場均價{_blended_price:.2f}｜報酬{_roi:+.2f}%")

    if _summary_lines:
        _msg = (f"📋 [{run_date}] 隔日沖出場監控完成，{len(_summary_lines)}檔已出場：\n\n"
               + "\n".join(_summary_lines) +
               "\n\n⚠️ 以上是根據訂閱式即時報價近似計算的結果(不是真實逐筆成交)，"
               "實際出場請以總指揮官自己手動執行的成交價為準。")
        notify_telegram(_msg)
        print(f"[隔日沖出場監控] {_msg}")

    _log_stage_run(sb, "overnight_flip_exit_monitor", run_date,
                   picked_count=len(positions), executed_count=len(_summary_lines),
                   gate_status="normal",
                   note=f"監控{len(positions)}檔持倉(訂閱式)，{len(_summary_lines)}檔完成出場。")


def _process_overnight_flip_premarket_tick(state, price, prev_close, now_dt, critical_window_start):
    """
    【R98續138新增，總指揮官指示：完成隔日沖策略設計，補上階段2盤前
    試撮監控】規格書原文：「08:30:00–08:58:00：僅記錄價格與量能，過濾
    虛假委託，不動作。08:59:45–08:59:59(核心判定窗)：預期崩塌保護：
    若最後15秒試撮價格由高檔急速滑落至平盤或負值，預備在09:00:00
    第一秒以市價/跌停價送出賣出委託避險。」

    這裡「只提醒不下單」——偵測到崩塌訊號時推播Telegram，讓總指揮官在
    09:00:00開盤瞬間自己決定要不要立刻賣出，不是這支函式自己送單
    (規則就是不串接下單，跟出場監控一致)。

    跟出場監控用同一套訂閱式(subscribe+callback)架構——這是這次上網
    查證Shioaji使用規範後才確認的正確做法，不會重蹈R98續135輪詢版本
    違反官方使用規範的覆轍。

    【誠實的近似，這段判定邏輯本來就是規格書的質化描述，不是精確公式】
    規格書寫「由高檔急速滑落至平盤或負值」，這裡實作成：
    - 「高檔」：08:30~進入關鍵判定窗之前，這段時間曾經出現過的最高
      漲跌幅(peak_change_rate)，門檻抓>=3%(至少曾經有像樣的漲幅，
      不是隨便一個微小正值都算「高檔」)。
    - 「滑落至平盤或負值」：進入關鍵判定窗後，當下漲跌幅<=0%。
    - 「最後15秒」：規格書寫08:59:45-08:59:59，這裡用critical_window_
      start這個時間點當分界(呼叫端傳入，通常是當天08:59:45)——但
      實務上試撮更新頻率不確定，如果剛好在這14秒視窗內沒有任何新
      報價推送進來，就抓不到訊號。這是資料頻率不確定性下的誠實限制，
      不是邏輯設計的問題，需要總指揮官在真實盤前時段驗證一次試撮
      推播的實際頻率，才能確認這個窄視窗夠不夠用(見函式呼叫端的
      docstring說明)。

    state: {"peak_change_rate": float或None, "alerted": bool}
    回傳: 偵測到崩塌時回傳事件dict，否則回傳None。
    """
    if prev_close <= 0 or price <= 0:
        return None
    change_rate = (price - prev_close) / prev_close * 100

    if now_dt < critical_window_start:
        # 規格書明講這段「僅記錄，不動作」——只更新歷史高點，不做任何
        # 判定。
        if state["peak_change_rate"] is None or change_rate > state["peak_change_rate"]:
            state["peak_change_rate"] = change_rate
        return None

    if state["alerted"]:
        return None   # 已經警示過，不重複推播

    PEAK_THRESHOLD_PCT = 3.0
    if (state["peak_change_rate"] is not None and state["peak_change_rate"] >= PEAK_THRESHOLD_PCT
            and change_rate <= 0):
        state["alerted"] = True
        return {"peak_change_rate": round(state["peak_change_rate"], 2),
                "current_change_rate": round(change_rate, 2), "price": price}
    return None


def stage_overnight_flip_premarket_monitor(sb):
    """
    【R98續138新增，總指揮官指示：完成隔日沖策略設計，這是四個階段裡
    最後補上的一塊——階段2盤前試撮監控】

    08:29觸發(提前1分鐘，確保訂閱在08:30試撮開始前就已經建立好)，對
    昨天進場篩選排程篩出、還沒出場(status='pending')的持倉，訂閱永豐金
    Shioaji的即時Tick報價，監控到09:00為止，在08:59:45之後的關鍵判定窗
    偵測「從高檔急殺到平盤或負值」的崩塌訊號，偵測到就推播Telegram
    提醒總指揮官在09:00開盤瞬間自己決定要不要立刻賣出。09:00之後的
    正式出場判斷交給另一支排程stage_overnight_flip_exit_monitor()
    接手，這支函式本身不做任何出場判斷、不寫回overnight_flip_positions
    的status——這支的角色純粹是「提前預警」，不是「執行出場」。

    跟出場監控用同一套訂閱式(subscribe+callback)架構，理由跟出場監控
    完全一樣：Shioaji官方文件明文警告輪詢snapshots()當即時報價來源是
    「最常見的誤用」，會有帳號停權風險，正確做法是訂閱式。

    【重要：這段程式碼還沒有經過真實盤前時段驗證，需要總指揮官幫忙
    確認】試撮期間Shioaji的Tick推播行為(更新頻率、simtrade欄位是否
    確實在試撮期間標示True、08:59:45-08:59:59這14秒的窄視窗內到底
    收不收得到足夠的報價更新)，這些都是只能在真實盤前時段驗證的行為，
    我沒有辦法在動工階段先確認。建議總指揮官第一次讓這支排程實際跑過
    盤前時段後，幫忙看一次log(有沒有正常收到tick、peak_change_rate
    有沒有正常更新)，確認資料行為符合預期，這支功能才算真正驗證完成。
    """
    import threading
    import queue as _queue_module

    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")

    try:
        _today_claims = (sb.table("system_run_log").select("id")
                        .eq("run_date", run_date).eq("stage", "overnight_flip_premarket_monitor")
                        .execute().data) or []
        if _today_claims:
            print(f"[隔日沖盤前監控] 今天({run_date})已經有執行紀錄，判斷是備援觸發點，直接跳過。")
            return
    except Exception as e:
        print(f"[隔日沖盤前監控] 檢查今天既有執行紀錄失敗：{e}，保守起見繼續正常執行。")

    _log_stage_run(sb, "overnight_flip_premarket_monitor", run_date, gate_status="running",
                   note="監控已開始(可能是主要或備援觸發點)，此紀錄防止另一個觸發點重複執行。")

    sj_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
    sj_secret = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
    if not sj_key or not sj_secret:
        _msg = f"⚠️ [{run_date}] 隔日沖盤前監控：沒有設定永豐金Shioaji金鑰，本次無法執行監控。"
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_premarket_monitor", run_date, gate_status="error", note=_msg[:500])
        return

    try:
        positions = (sb.table("overnight_flip_positions").select("*")
                    .eq("status", "pending").execute().data) or []
    except Exception as e:
        _msg = f"⚠️ [{run_date}] 隔日沖盤前監控：讀取持倉失敗：{e}"
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_premarket_monitor", run_date, gate_status="error", note=_msg[:500])
        return

    if not positions:
        print(f"[隔日沖盤前監控] 沒有status='pending'的持倉，今天沒有需要監控的部位。")
        _log_stage_run(sb, "overnight_flip_premarket_monitor", run_date, gate_status="normal",
                       note="沒有待監控的持倉。")
        return

    # prev_close需要昨天收盤價當基準——用entry_price當近似值(entry_price
    # 本來就是進場那天收盤附近的鎖死價，如果那天真的鎖死，entry_price
    # 差不多等於「今天開盤前的參考價」；如果不是真的鎖死，這裡容忍一點
    # 誤差，反正這支只是預警，不是精確出場判斷)。
    prev_closes = {p["symbol"]: float(p["entry_price"]) for p in positions}
    name_map = {p["symbol"]: p.get("name", p["symbol"]) for p in positions}
    state = {p["symbol"]: {"peak_change_rate": None, "alerted": False} for p in positions}
    _state_lock = threading.Lock()
    _event_queue = _queue_module.Queue()

    try:
        import shioaji as sj
    except ImportError as e:
        _msg = f"⚠️ [{run_date}] 隔日沖盤前監控：shioaji套件未安裝：{e}"
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_premarket_monitor", run_date, gate_status="error", note=_msg[:500])
        return

    # 【2026-10-12 修正】原呼叫網頁版專用的 Streamlit 快取函式（排程環境不存在→NameError），改用共用的唯讀登入
    api = _wc.open_shioaji_readonly(sj_key, sj_secret)
    if api is None:
        _msg = f"⚠️ [{run_date}] 隔日沖盤前監控：Shioaji 唯讀登入失敗"
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_premarket_monitor", run_date, gate_status="error", note=_msg[:500])
        return
    _critical_window_start = datetime.now(TAIPEI_TZ).replace(hour=8, minute=59, second=45, microsecond=0)

    def _on_tick(exchange, tick):
        _sym = tick.code
        if _sym not in state:
            return
        _now = datetime.now(TAIPEI_TZ)
        with _state_lock:
            _event = _process_overnight_flip_premarket_tick(
                state[_sym], float(tick.close), prev_closes.get(_sym, 0), _now, _critical_window_start)
        if _event:
            _event["symbol"] = _sym
            _event_queue.put(_event)

    api.set_on_tick_stk_v1_callback(_on_tick)

    contracts = []
    for sym in state.keys():
        try:
            c = api.Contracts.Stocks[sym]
            if c is not None:
                contracts.append(c)
        except Exception as e:
            print(f"[隔日沖盤前監控] {sym} 查不到Contract物件，這檔無法訂閱：{type(e).__name__}: {e}")

    if not contracts:
        _msg = f"⚠️ [{run_date}] 隔日沖盤前監控：{len(state)}檔持倉全部查不到Contract物件，無法訂閱。"
        notify_telegram(_msg)
        _log_stage_run(sb, "overnight_flip_premarket_monitor", run_date, gate_status="error", note=_msg[:500])
        return

    for c in contracts:
        try:
            api.subscribe(c, quote_type=sj.QuoteType.Tick)
        except Exception as e:
            print(f"[隔日沖盤前監控] {c.code} 訂閱失敗：{type(e).__name__}: {e}")

    _end_dt = datetime.now(TAIPEI_TZ).replace(hour=9, minute=0, second=0, microsecond=0)
    print(f"[隔日沖盤前監控] 已訂閱{len(contracts)}檔持倉的試撮報價：{list(state.keys())}，"
          f"監控到{_end_dt.strftime('%H:%M')}為止(訂閱式，非輪詢)，"
          f"08:59:45起進入崩塌保護判定窗。")

    _alert_count = 0
    while datetime.now(TAIPEI_TZ) < _end_dt:
        while True:
            try:
                ev = _event_queue.get_nowait()
            except _queue_module.Empty:
                break
            _alert_count += 1
            _msg = (f"🚨 [{ev.get('time', datetime.now(TAIPEI_TZ).strftime('%H:%M:%S'))}] "
                   f"{ev['symbol']} {name_map.get(ev['symbol'], '')} 盤前試撮出現崩塌訊號！"
                   f"曾經漲幅{ev['peak_change_rate']:+.2f}%，現在滑落到{ev['current_change_rate']:+.2f}%"
                   f"(現價{ev['price']:.2f})。建議09:00開盤第一時間就考慮出清，"
                   f"不用等09:00-09:15出場監控的規則判斷。")
            notify_telegram(_msg)
            print(f"[隔日沖盤前監控] {_msg}")
        time.sleep(1)

    for c in contracts:
        try:
            api.unsubscribe(c, quote_type=sj.QuoteType.Tick)
        except Exception as e:
            print(f"[隔日沖盤前監控] {c.code} 取消訂閱失敗(不影響已經記錄的結果)：{type(e).__name__}: {e}")

    with _state_lock:
        _peak_summary = {s: st["peak_change_rate"] for s, st in state.items()}
    print(f"[隔日沖盤前監控] 監控結束，各檔盤前最高漲幅：{_peak_summary}，"
          f"觸發崩塌警示{_alert_count}檔。")
    _log_stage_run(sb, "overnight_flip_premarket_monitor", run_date,
                   picked_count=len(positions), executed_count=_alert_count, gate_status="normal",
                   note=f"監控{len(positions)}檔持倉(訂閱式)，{_alert_count}檔觸發崩塌警示。"
                        f"各檔盤前最高漲幅：{_peak_summary}")




def compute_signal_for(symbol):
    """
    【R97起停用，見開發歷程.md】原本是排程專用的簡化版評分（只有技術面，
    ±3分尺度），總指揮官確認排程評分要統一改用系統A（compute_full_signal_for，
    呼叫determine_signal，跟網頁版同一套引擎），stage_signal/stage_gate/
    stage_execute/stage_holding_check全部已經改call compute_full_signal_for，
    這個函式目前沒有任何production路徑在用。

    保留這個函式不刪除，是為了A/B對照用——見 stage_score_ab_compare()，
    拿同一批股票分別跑這個(系統B)跟compute_full_signal_for(系統A)，
    比較兩者判定是否有系統性差異，驗證完全面切換到系統A沒有意外之後，
    這個函式才考慮真的移除。

    精簡版訊號計算：算評分、防守線、停利點，只用技術面（均線/爆量/ATR）。

    【V160 Round39 修復】ATR跟防守線倍數改用 warroom_core 共用版本：
    - ATR原本是 (high-low).tail(14).mean()，只看當日高低差，漏掉跳空缺口的
      真實波動，會系統性低估有跳空的股票的ATR，導致防守線設太窄。
      calculate_atr() 用真實的True Range（同時考慮跳空），跟網頁版同一套算法。
    - 防守線倍數原本寫死0.5，改讀 DEF_LINE_ATR_MULT，跟網頁版共用同一個數字，
      以後這個常數永遠不會再兩邊不同步（這正是round36修過的健康檢查誤報、
      round24的token崩潰同一類「兩份程式碼各自維護」的問題）。
    回傳 dict 或 None。
    """
    hist = fetch_price_hist(symbol)
    if hist is None:
        return None
    close = hist["Close"]
    cur = float(close.iloc[-1])
    ma5 = float(close.tail(5).mean())
    ma10 = float(close.tail(10).mean()) if len(close) >= 10 else ma5
    ma20 = float(close.tail(20).mean())
    ma60 = float(close.tail(60).mean()) if len(close) >= 60 else ma20
    prev = float(close.iloc[-2])
    gain = (cur - prev) / prev * 100 if prev else 0.0
    atr = calculate_atr(hist)
    if atr <= 0:
        atr = cur * 0.02   # 資料不足時的保守預設，跟calculate_atr本身的防呆邏輯一致
    # 【V160 Round39緊急修復】改用calculate_atr()時漏拿掉的high/low中間
    # 變數，下面「爆量下殺」判定還要用，原本會NameError崩潰，這裡補回來。
    high, low = hist["High"], hist["Low"]
    vol = hist["Volume"]
    vol_ratio = float(vol.iloc[-1] / vol.tail(20).mean()) if vol.tail(20).mean() > 0 else 1.0
    def_line = round(ma5 - DEF_LINE_ATR_MULT * atr, 2)
    take_profit = round(cur + atr, 2)

    # 評分（與網頁 determine_signal 精神一致的精簡版）
    score = 0
    if cur > ma5 > ma20:
        score += 2
    elif cur > ma5:
        score += 1
    elif cur < ma5:
        score -= 2
    if vol_ratio > 2.0:
        score += 1
    elif vol_ratio < 0.6:
        score -= 1
    # 爆量下殺強制偏空
    day_low = float(low.iloc[-1]); day_high = float(high.iloc[-1])
    rng = day_high - day_low
    close_near_low = rng > 0 and (cur - day_low) / rng <= 0.35
    if vol_ratio >= 2.0 and cur < float(hist["Open"].iloc[-1]) and gain < -1.0 and close_near_low:
        score = min(score, -3)

    return {"symbol": symbol, "price": cur, "score": score, "gain": round(gain, 2),
            "def_line": def_line, "take_profit": take_profit, "vol_ratio": round(vol_ratio, 2),
            "ma5": round(ma5, 2), "ma10": round(ma10, 2), "ma20": round(ma20, 2), "ma60": round(ma60, 2)}


INST_READY_HOUR = 17          # 台北 17:00 後才預期拿得到當天的三大法人資料
_INST_PUBLISHED_CACHE = {}


def _expected_inst_days(now=None, n=10, trading=None):
    """此刻「應該已有法人資料」的最近 n 個交易日（iso，新到舊）。"""
    now = now or datetime.now(TAIPEI_TZ)
    trading = trading or is_trading_day
    d = now if now.hour >= INST_READY_HOUR else now - timedelta(days=1)
    out = []
    for _ in range(60):
        if len(out) >= n:
            break
        if trading(d):
            out.append(d.strftime("%Y-%m-%d"))
        d -= timedelta(days=1)
    return out


PUBLISHED_MIN_TSE = 900       # 某日上市法人至少要有這麼多檔才算「整個市場已公布」（正常日 ≥1,050；部分回補不算）
PUBLISHED_MIN_OTC = 500       # 上櫃同理（正常日 ≥740）
_TSE_CACHE = {}
_INST_PUBLISHED_LOCK = threading.Lock()


def _tse_symbols(sb):
    """上市代號（最近一個快照日）。有些階段沒有設定 OTC_SCAN_CODES，不能只靠它分市場。讀不到回空集合。"""
    if "v" not in _TSE_CACHE:
        try:
            d = (sb.table("twse_market_snapshot").select("trade_date").eq("symbol", "2330")
                 .order("trade_date", desc=True).limit(1).execute().data) or []
            syms, off = set(), 0
            while d:
                page = (sb.table("twse_market_snapshot").select("symbol").eq("trade_date", d[0]["trade_date"])
                        .order("symbol").range(off, off + 999).execute().data) or []
                syms |= {str(r["symbol"]) for r in page}
                if len(page) < 1000:
                    break
                off += 1000
            _TSE_CACHE["v"] = syms
        except Exception as e:
            print(f"[inst_published] 上市名單查詢失敗：{type(e).__name__}")
            return set()
    return _TSE_CACHE["v"]


def _inst_published_days(sb, symbol, days):
    """那幾天該股所屬市場的法人資料「整個市場有沒有進來」。以當日檔數判斷，不看單一指標股：
    【R76】只補一部分股票的日子（指標股剛好在內）不算已公布，否則沒補到的股票會帶著缺口照算 5 日合計。
    查詢失敗回空集合：該股只要近 5 日自己有缺就阻擋。沒有資料庫連線才回 None。"""
    if sb is None or not days:
        return None
    with _INST_PUBLISHED_LOCK:
        tse = _tse_symbols(sb)
        otc = symbol not in tse if tse else symbol in OTC_SCAN_CODES
        key = (otc, tuple(days))
        if key not in _INST_PUBLISHED_CACHE:
            got = set()
            try:
                for d in days:
                    plain = {x for x in _symbols_on_date(sb, d) if len(x) == 4 and x.isdigit() and not x.startswith("00")}
                    in_tse = plain & tse if tse else plain - set(OTC_SCAN_CODES)
                    if len(plain - in_tse if otc else in_tse) >= (PUBLISHED_MIN_OTC if otc else PUBLISHED_MIN_TSE):
                        got.add(d)
            except Exception as e:
                print(f"[inst_published] 查詢失敗：{type(e).__name__}")
                return set()
            _INST_PUBLISHED_CACHE[key] = got
        return _INST_PUBLISHED_CACHE[key]


def _expected_price_day(now=None):
    """此刻現價應該屬於哪一天（iso）：交易日 09:00 後是今天，否則是前一個交易日。"""
    now = now or datetime.now(TAIPEI_TZ)
    if is_trading_day(now) and now.hour >= 9:
        return now.strftime("%Y-%m-%d")
    p = _prev_trading_day(now)
    return p.strftime("%Y-%m-%d") if p else ""


def _price_freshness(hist, is_live, now=None):
    """【R76】price_date＝現價屬於哪天；price_stale＝現價不是最新（拿舊收盤當現價）；
    hist_gap＝日K缺了最近一個已收盤交易日（均線、量比會用錯天）。停牌或整天無成交也會落在這裡：沒有當日價就不該下決定。"""
    now = now or datetime.now(TAIPEI_TZ)
    last = str(hist.index[-1])[:10]
    price_date = now.strftime("%Y-%m-%d") if is_live else last
    prev = _prev_trading_day(now)
    return {"price_date": price_date, "price_stale": price_date < _expected_price_day(now),
            "hist_gap": bool(prev) and last < prev.strftime("%Y-%m-%d")}


def _signal_block_reason(sig):
    """資料不足以產生或執行新訊號的原因：'inst'／'price'／None。出場不用這個（停損不看法人，只看 price_stale）。"""
    if sig.get("inst_missing"):
        return "inst"
    return "price" if sig.get("price_stale") or sig.get("hist_gap") else None


def _derive_institutional_features(inst_df, expected_days=None, published_days=None):
    """
    【R97新增】從fetch_institutional_history()回傳的DataFrame（欄位：
    f_buy/t_buy/d_buy/margin_diff，依日期排序不保證）derive出
    determine_signal()需要的f_single/t_single/f_5d/f_10d/
    foreign_buy_streak3——語意對齊warroom_v160.py calculate_signals_worker
    裡對inst_df的處理（該處欄位命名foreign_buy/trust_buy，是網頁版另一條
    走本機SQLite快取的路徑算出來的，這裡改成直接對fetch_institutional_
    history的原始欄位做同一件事，數值意義相同，只是資料來源不同）。

    【R74】資料不足一律回 None 並標 inst_missing=True，呼叫端必須阻擋受影響訊號：
      ・只有融資、沒有法人值的列不算法人資料（原本會算出 NaN 或 0）；
      ・最新法人日期早於 expected_days[0]（舊資料不可當今天）；
      ・近 5 個交易日中有「整個市場沒公布」的日子（published_days 判斷）。
    """
    empty = {"f_single": None, "t_single": None, "f_5d": None, "f_10d": None,
             "foreign_buy_streak3": None, "inst_missing": True, "inst_date": None}
    if inst_df is None or inst_df.empty or "f_buy" not in inst_df:
        return empty
    df = inst_df[inst_df["f_buy"].notna()].copy()
    df.index = pd.to_datetime(df.index, errors="coerce")
    df = df[df.index.notna()].sort_index(ascending=False)   # 新到舊
    if df.empty:
        return empty
    have = [d.strftime("%Y-%m-%d") for d in df.index]
    if expected_days:
        window = expected_days[:5]
        gap = published_days is not None and any(d not in published_days and d not in have for d in window)
        if have[0] < expected_days[0] or gap:
            return dict(empty, inst_date=have[0])
    latest = df.iloc[0]
    f_single = float(latest["f_buy"])
    t_single = float(latest["t_buy"]) if "t_buy" in df and pd.notna(latest["t_buy"]) else None
    df_5d, df_10d = df.head(5), df.head(10)
    f_5d = float(df_5d["f_buy"].sum())
    f_10d = float(df_10d["f_buy"].sum())
    df_3d = df.head(3)
    foreign_buy_streak3 = bool((df_3d["f_buy"] > 0).all()) if len(df_3d) >= 3 else None
    return {"f_single": f_single, "t_single": t_single, "f_5d": f_5d, "f_10d": f_10d,
            "foreign_buy_streak3": foreign_buy_streak3, "inst_missing": False, "inst_date": have[0]}


def _split_inst_blocked(sigs):
    """回傳 (可用, 因法人資料不足被阻擋)。"""
    return ([s for s in sigs if not s.get("inst_missing")], [s for s in sigs if s.get("inst_missing")])


def _factor_row(run_date, sig):
    """factor_snapshot 一列。法人資料不足時，依賴它的因子與總分記 None（不是 0）。"""
    fd = sig.get("factor_detail") or {}
    row = {"trade_date": run_date, "symbol": sig["symbol"]}
    for k in ("ma_position", "foreign_buy", "volume_ratio", "open_high_close_low", "buffer_pct", "landmine",
              "ma_compression_breakout", "institutional_resonance", "institutional_persistence", "revenue_momentum"):
        row["f_" + k] = fd.get(k, 0)
    row["total_score_default_weight"] = sig["score"]
    if sig.get("inst_missing"):
        for k in ("f_foreign_buy", "f_landmine", "f_institutional_resonance", "f_institutional_persistence",
                  "total_score_default_weight"):
            row[k] = None
    return row


def _derive_revenue_features(rev_df):
    """
    【R97新增】從fetch_revenue_history_lagged()回傳的DataFrame
    （欄位：available_date, yoy, mom）取出「今天可用」的最新一期
    rev_yoy/rev_mom——原函式已經處理好揭露延遲，這裡只要取
    available_date <= 今天 的最後一筆即可，不用重算延遲邏輯。
    """
    if rev_df is None or rev_df.empty:
        return {"rev_yoy": None, "rev_mom": None}
    df = rev_df.copy()
    df["available_date"] = pd.to_datetime(df["available_date"], errors="coerce")
    today = pd.Timestamp(datetime.now(TAIPEI_TZ).date())
    usable = df[df["available_date"] <= today].sort_values("available_date")
    if usable.empty:
        return {"rev_yoy": None, "rev_mom": None}
    last = usable.iloc[-1]
    return {"rev_yoy": float(last["yoy"]) if pd.notna(last.get("yoy")) else None,
            "rev_mom": float(last["mom"]) if pd.notna(last.get("mom")) else None}


_DIVIDEND_DB_CACHE = None


def _get_dividend_db_cached():
    """
    【R98續109新增，深層系統檢視P1-2】fetch_twse_dividends()是全市場
    一次抓完的批次端點，這裡用模組級變數包一層lazy cache——同一次
    `python system_scheduler.py --stage X`執行過程中，不管
    compute_full_signal_for()被呼叫幾次（可能是幾百檔），TWSE股利
    端點只會真的打一次，其餘直接複用記憶體裡的結果。
    """
    global _DIVIDEND_DB_CACHE
    if _DIVIDEND_DB_CACHE is None:
        try:
            _DIVIDEND_DB_CACHE = fetch_twse_dividends()
        except Exception as e:
            print(f"[div_yield補齊] 抓取TWSE股利資料失敗，本次執行div_yield留空："
                  f"{type(e).__name__}: {e}")
            _DIVIDEND_DB_CACHE = {}
    return _DIVIDEND_DB_CACHE


def compute_full_signal_for(symbol, fm_token="", sb=None):
    """
    【R97新增，總指揮官確認：排程評分統一改用系統A(determine_signal)】
    見開發歷程.md——原本的compute_signal_for是簡化版（只有技術面，±3分
    尺度），跟網頁版determine_signal（技術+籌碼+基本面，±10分尺度，
    classify_score()校準過2/6/-2/-6四個分級）不是同一套標準。如果排程
    自動選股跟總指揮官手動判斷用不同評分基準，之後比較「系統選的」vs
    「人工選的」勝率，基準就不公平。

    技術面部分（價格/均線/量比/OHCL/ATR/buffer_pct）沿用compute_signal_for
    已經驗證穩定的算法，只是改用determine_signal當評分引擎本體。

    籌碼/基本面：直接呼叫fetch_institutional_history/
    fetch_revenue_history_lagged即時抓（不是讀網頁版的本機SQLite快取
    get_inst_data_from_db——那份快取只存在於Streamlit容器本機，GitHub
    Actions排程是完全獨立的執行環境，讀不到，必須自己抓一份）。這兩個
    抓取各自獨立try/except，任一個失敗都用None優雅降級——determine_signal
    對None的處理是「這個因子沒有資料，不觸發」，不會報錯、不會硬猜，
    整體流程不會因為籌碼或基本面某一段抓取失敗就中斷。

    回傳的dict保留跟compute_signal_for相同的核心欄位(symbol/price/score/
    gain/def_line/take_profit/vol_ratio/ma5/ma10/ma20/ma60)，呼叫端不用
    改欄位存取方式，只有score的計算依據換了；另外多回傳signal_text/
    reasons供log/推播顯示判定文字跟理由。

    回傳 dict 或 None。
    """
    hist = fetch_price_hist(symbol)
    if hist is None:
        return None
    close = hist["Close"]
    ma5 = float(close.tail(5).mean())
    ma10 = float(close.tail(10).mean()) if len(close) >= 10 else ma5
    ma20 = float(close.tail(20).mean())
    ma60 = float(close.tail(60).mean()) if len(close) >= 60 else ma20
    prev = float(close.iloc[-2])
    high, low = hist["High"], hist["Low"]
    vol = hist["Volume"]

    # 【R98續32新增，總指揮官指示P0主線開始動工：compute_full_signal_for
    # 徹底升級成「TWSE MIS優先、歷史資料備援」】這正是交接文件記錄的P0
    # 根因：這支函式被stage_signal/stage_morning_exit/stage_tail_entry
    # 等5個排程呼叫，全部都在盤中執行，但cur/day_high/day_low/open_price
    # 原本全部來自hist(yfinance每日K棒)的最後一筆——yfinance的每日K棒盤中
    # 不會即時更新，代表這些排程盤中拿到的可能是舊資料，跟總指揮官反映的
    # 「出場價=進場價」異常模式(2026-08-19單日超過40檔同時觸發)是同一個
    # 根因家族。
    #
    # 【設計決策，刻意的取捨】只在is_twse_market_hours()判斷確實是盤中
    # 時，才嘗試用fetch_live_quotes_resilient()(TWSE MIS+重試+永豐金
    # 備援，跟網頁端R98續32抽出來的同一套共用邏輯)拿當下真正即時的
    # 現價/開高低；查詢失敗、或收盤後(此時歷史資料的最後一筆本來就已經
    # 是正確的收盤價，不需要多此一舉)，優雅退回原本的行為(歷史資料
    # 最後一筆)，不會比升級前更差，只會更好或不變。
    #
    # 【刻意不變動的部分】MA5/10/20/60、higher_high_low_streak(用完整
    # high/low歷史序列算的多日型態)全部維持用歷史資料計算，不混用即時
    # 價——這些定義上就是「過去N天」的計算，用盤中還在跳動的即時價去
    # 替換其中一天會讓計算失去一致性，不在這次升級範圍內。
    _price_source = 'historical_close'
    if is_twse_market_hours():
        try:
            _sj_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
            _sj_secret = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
            _live_map, _live_diag = fetch_live_quotes_resilient(
                [(symbol, 'tse')], shioaji_api_key=_sj_key, shioaji_secret_key=_sj_secret)
            _live_quote = _live_map.get(symbol)
        except Exception as e:
            print(f"[compute_full_signal_for] {symbol} 即時報價查詢失敗，退回歷史資料"
                  f"最後一筆(不影響其餘計算流程)：{type(e).__name__}: {e}")
            _live_quote = None
    else:
        _live_quote = None

    if _live_quote is not None and _live_quote.get('price'):
        cur = float(_live_quote['price'])
        day_high = float(_live_quote['high']) if _live_quote.get('high') else float(high.iloc[-1])
        day_low = float(_live_quote['low']) if _live_quote.get('low') else float(low.iloc[-1])
        open_price = float(_live_quote['open']) if _live_quote.get('open') else float(hist["Open"].iloc[-1])
        _price_source = _live_quote.get('source') or 'twse_mis'
    else:
        cur = float(close.iloc[-1])
        day_high = float(high.iloc[-1])
        day_low = float(low.iloc[-1])
        open_price = float(hist["Open"].iloc[-1])

    gain = (cur - prev) / prev * 100 if prev else 0.0
    atr = calculate_atr(hist)
    if atr <= 0:
        atr = cur * 0.02
    vol_ratio = float(vol.iloc[-1] / vol.tail(20).mean()) if vol.tail(20).mean() > 0 else 1.0
    def_line = round(ma5 - DEF_LINE_ATR_MULT * atr, 2)
    take_profit = round(cur + atr, 2)
    is_open_high_close_low = (open_price > prev) and (cur < open_price)
    zones = build_trade_zones(cur, ma5, ma20, atr, hist)

    # 【R97補做，這輪全面稽核抓到的真bug，見開發歷程.md】爆量下殺強制
    # 偏空——舊版compute_signal_for(系統B)有這段判斷(vol_ratio>=2.0 且
    # 當日收黑且跌幅>1%且收在當日低點附近，強制score上限為-3)，
    # determine_signal()本身也有對應機制(apply_override_rules裡的
    # is_volume_dump參數)，但這個函式一開始沒有計算is_volume_dump傳進去
    # （預設False），導致這個機制被靜默停用——分數看起來正常，不會報錯，
    # 但爆量下殺這種典型主力出貨型態不會再被強制降到偏空，是這輪系統A/B
    # 切換時真正遺漏掉的部分，不是無害的技術債。跟網頁版
    # calculate_signals_worker用同一套判斷公式(day_low/day_high/
    # close_near_low)，只是vol_ratio門檻用系統B原本的2.0(網頁版是
    # get_threshold('vol_ratio_surge')可調參數，排程端沒有這個機制，
    # 先用同樣驗證過的2.0)。
    _day_range = day_high - day_low
    close_near_low = (_day_range > 0 and (cur - day_low) / _day_range <= 0.35)
    is_volume_dump = bool(vol_ratio >= 2.0 and cur < open_price and gain < -1.0 and close_near_low)

    # 【R98續97新增，總指揮官指示：查1/查12要補上】原本compute_full_
    # signal_for()沒有算KDJ/is_first_red/detected_patterns，導致查1
    # (主升段突擊)/查12(K線型態尋寶型)在隔夜自動掃描裡永遠不會命中
    # ——不是bug，是刻意的第一版範圍限制，這裡補齊。跟網頁端
    # calculate_signals_worker用同一套計算公式(hist本來就已經抓好了，
    # 不用重新抓取，只是多算幾個技術指標)，確保排程端跟網頁端算出
    # 同樣的結果，不會有兩套邏輯各自為政、結果不一致的風險。
    try:
        low_min_kdj, high_max_kdj = hist['Low'].rolling(9).min(), hist['High'].rolling(9).max()
        rsv = (hist['Close'] - low_min_kdj) / (high_max_kdj - low_min_kdj + 1e-9) * 100
        calc_k = rsv.bfill().ffill().ewm(com=2, adjust=False).mean()
        calc_d = calc_k.ewm(com=2, adjust=False).mean()
        k_val = round(float(calc_k.iloc[-1]), 1) if pd.notna(calc_k.iloc[-1]) else None
        kdj_str = (f"金叉 (K:{calc_k.iloc[-1]:.1f})" if calc_k.iloc[-1] > calc_d.iloc[-1]
                   else f"死叉 (K:{calc_k.iloc[-1]:.1f})")
    except Exception:
        k_val, kdj_str = None, ""

    try:
        o1_kdj, c1_kdj = float(hist['Open'].iloc[-2]), float(prev)
        body_ref_kdj = atr if atr > 0 else cur * 0.02
        is_first_red = bool((cur > open_price) and (c1_kdj < o1_kdj)
                            and (abs(cur - open_price) > body_ref_kdj * 0.5))
    except Exception:
        is_first_red = False

    try:
        detected_patterns = detect_k_line_patterns_v152(hist, atr)
    except Exception:
        detected_patterns = []

    # 【R97補做，這輪全面稽核抓到的真bug，見開發歷程.md】趨勢資格硬閘門
    # ——文件裡明講是整套框架信心最高、最不可退讓的核心規則（連續3天收在
    # 月線下方，無條件判定出場，不管其他因子分數多高），但這個函式一開始
    # 完全沒有計算/傳入trend_gate_triggered，跟is_volume_dump是同一類型
    # 的疏漏：機制在determine_signal裡就緒，只是排程端沒接上輸入。
    _trend_gate = evaluate_trend_qualification_gate(hist)
    trend_gate_triggered = bool(_trend_gate.get("triggered"))

    # 【R97補做，稽核抓到的漏接】大盤(加權指數TWII)多空位階——大盤破20MA
    # 時，偏多攻擊門檻從6提高到8（見apply_override_rules）。用yfinance
    # 抓TWII，不吃FinMind額度，而且fetch_twii_regime_history()自己有
    # process內快取，同一次執行對多檔股票重複呼叫不會重複打API。
    try:
        _twii_regime = fetch_twii_regime_history(years=1)
        if _twii_regime is not None and len(_twii_regime) > 0:
            market_bull = bool(_twii_regime.iloc[-1])
        else:
            market_bull = True   # 抓不到時維持修復前的行為，不誤判成空頭
    except Exception as e:
        print(f"[compute_full_signal_for] 抓大盤位階失敗，本次評分假設多頭市場："
              f"{type(e).__name__}: {e}")
        market_bull = True

    # 籌碼——各自獨立try/except，失敗就是None，不中斷整體流程
    # 【R97新增，總指揮官要求：不要用預測式額度查詢(已證實不可靠)，
    # 改用反應式——真的偵測到FinMindAPIError(reason='rate_limited')這個
    # 真實發生的事實，才是可靠的訊號，比事先猜測剩多少額度準確，也比
    # 靠「連續N檔空結果」這種間接跡象更快、更直接。】
    _finmind_rate_limited = False
    inst_feat = _derive_institutional_features(None)
    try:
        inst_df = fetch_institutional_history(symbol, years=0.2, token=fm_token, sb=sb)
        _inst_days = _expected_inst_days()
        inst_feat = _derive_institutional_features(inst_df, expected_days=_inst_days,
                                                   published_days=_inst_published_days(sb, symbol, _inst_days[:5]))
    except FinMindAPIError as e:
        if e.reason == "rate_limited":
            _finmind_rate_limited = True
        print(f"[compute_full_signal_for] {symbol} 籌碼資料抓取失敗，本次評分不含籌碼因子："
              f"{type(e).__name__}: {e}")
    except Exception as e:
        print(f"[compute_full_signal_for] {symbol} 籌碼資料抓取失敗，本次評分不含籌碼因子："
              f"{type(e).__name__}: {e}")

    # 基本面——同樣獨立try/except
    rev_feat = {"rev_yoy": None, "rev_mom": None}
    _rev_yoys = []
    try:
        # 【2026-10-17】years=2：查3「循環」要近 6 期年增率（年增率本身需要去年同月）
        rev_df = fetch_revenue_history_lagged(symbol, years=2, token=fm_token, sb=sb)
        rev_feat = _derive_revenue_features(rev_df)
        _rev_yoys = _wc._rev_yoys_asof(rev_df, pd.Timestamp(datetime.now(TAIPEI_TZ).date()))
    except FinMindAPIError as e:
        if e.reason == "rate_limited":
            _finmind_rate_limited = True
        print(f"[compute_full_signal_for] {symbol} 營收資料抓取失敗，本次評分不含基本面因子："
              f"{type(e).__name__}: {e}")
    except Exception as e:
        print(f"[compute_full_signal_for] {symbol} 營收資料抓取失敗，本次評分不含基本面因子："
              f"{type(e).__name__}: {e}")

    # 【R97補做，稽核抓到的漏接】地雷警訊——需要估值百分位(fetch_pe_history，
    # 額外1次FinMind呼叫) + rev_yoy(已有) + f_5d(已有)。獨立try/except，
    # 失敗保守回傳False，不中斷整體評分流程。
    # 【R98續106修改】compute_landmine_flag()現在回傳dict（不再是單純bool），
    # 順便把fetch_pe_history()抓到的pe_hist_df跟算好的PE評分delta一起帶出來，
    # 下面value_score區塊直接複用，不用為了同一份歷史PE資料再打一次FinMind。
    from pe_quality import describe_pe_history
    _pe_quality_shared = describe_pe_history(None)
    landmine = False
    _pe_hist_df_shared = None
    _pe_score_delta_shared = 0
    try:
        _landmine_result = compute_landmine_flag(symbol, cur, rev_feat["rev_yoy"],
                                                  inst_feat["f_5d"], token=fm_token, sb=sb)
        landmine = _landmine_result['landmine']
        _pe_hist_df_shared = _landmine_result['pe_hist_df']
        _pe_score_delta_shared = _landmine_result['score_delta']
        _pe_quality_shared = _landmine_result.get('pe_quality') or _pe_quality_shared
    except Exception as e:
        print(f"[compute_full_signal_for] {symbol} 地雷警訊計算失敗，本次評分不含此因子："
              f"{type(e).__name__}: {e}")

    # 【R98續106升級，總指揮官指示：value_score從絕對PE門檻升級為歷史百分位】
    # 原本（R98續97）PE分級用固定門檻，因為「額外抓歷史PE、工程量較大」而
    # 暫時簡化。現在直接複用上面compute_landmine_flag()已經抓好的
    # pe_hist_df（同一次FinMind呼叫，不多花額度），改用
    # compute_pe_percentile_score()算「現在PE相對自己過去3年的百分位」，
    # 跟網頁版build_valuation()同一套評分標準，不再各自為政。EPS依然用
    # fetch_latest_real_eps()的TTM真實財報數字（比landmine那邊反推法更
    # 準確），只有PE的評分規則升級，EPS來源不變。
    value_score = None
    try:
        _eps_result = fetch_latest_real_eps(symbol, sb)
        _eps = _eps_result.get('ttm_eps') if _eps_result else None
        if _eps is not None and _eps > 0:
            _pe = cur / _eps
            _vs = 50   # 中性起點，不像網頁端從0開始，避免簡化版偏向極端分數
            _pe_score = compute_pe_percentile_score(_pe_hist_df_shared, _pe)
            _vs += _pe_score['score_delta']
            if rev_feat["rev_yoy"] is not None:
                if rev_feat["rev_yoy"] > 20:
                    _vs += 22
                elif rev_feat["rev_yoy"] > 0:
                    _vs += 12
                elif rev_feat["rev_yoy"] < -10:
                    _vs -= 18
                elif rev_feat["rev_yoy"] < 0:
                    _vs -= 10
            value_score = int(max(0, min(100, _vs)))
        else:
            value_score = 15   # 虧損或無EPS資料，比照網頁端邏輯給偏低分數，不是0(避免過度懲罰資料暫缺)
    except Exception as e:
        print(f"[compute_full_signal_for] {symbol} 簡化版value_score計算失敗，本次評分不含此因子："
              f"{type(e).__name__}: {e}")

    # 【R98新增，總指揮官指示：買賣家數差代理指標接入評分】算出代理指標傳給
    # determine_signal。只在sb存在時查，查該股票broker_flows最新一天的分點
    # 資料算「買超家數−賣超家數」。查不到（大部分股票沒有分點資料、或查詢
    # 失敗）就傳None，buyer_seller_concentration因子會靜默跳過，不影響評分。
    # 效能考量：這裡多一次DB查詢，但compute_full_signal_for本來就是每檔會
    # 打多次Supabase的重量級函式（籌碼/營收/地雷都在查），多這一次影響有限；
    # 且只查最新一天、limit在DB端，不是全量掃描。
    _bs_diff_proxy = None
    if sb is not None:
        try:
            _bf_latest = (sb.table("broker_flows").select("log_date")
                          .eq("symbol", symbol).order("log_date", desc=True)
                          .limit(1).execute())
            if _bf_latest.data:
                _bf_date = _bf_latest.data[0]["log_date"]
                if is_broker_date_fresh(_bf_date):       # 【2026-10-16】過期的分點資料不評分
                    _bs_result = compute_buyer_seller_branch_diff_proxy(sb, symbol, _bf_date)
                    _bs_diff_proxy = _bs_result.get("diff_proxy")
        except Exception as e:
            print(f"[compute_full_signal_for] {symbol} 買賣家數差代理計算失敗，本次評分不含此因子："
                  f"{type(e).__name__}: {e}")

    # 【R98續17新增，總指揮官方向C：價值面融合進短波段判斷】讀
    # financial_health_snapshot.risk_score傳給determine_signal。跟上面
    # _bs_diff_proxy同一套設計：純讀取排程(stage_financial_health_scan)
    # 已經算好存進DB的分數，不重新呼叫fetch_financial_health/compute_
    # financial_risk_score(那兩個都要打FinMind，這裡是選股排程，不該
    # 為了一個因子多打一次FinMind額度)。查不到(還沒被financial_health_
    # scan掃到這一季)就傳None，financial_risk因子靜默跳過，不影響評分。
    _financial_risk_score = None
    if sb is not None:
        try:
            _fh_res = (sb.table("financial_health_snapshot").select("risk_score")
                       .eq("symbol", symbol).limit(1).execute())
            if _fh_res.data and _fh_res.data[0].get("risk_score") is not None:
                _financial_risk_score = int(_fh_res.data[0]["risk_score"])
        except Exception as e:
            print(f"[compute_full_signal_for] {symbol} 財務風險分數查詢失敗，本次評分不含此因子："
                  f"{type(e).__name__}: {e}")

    # 【R98新增，R98續126改成先算好變數重複使用】過熱煞車判斷——這裡先
    # 算一次存起來，determine_signal()的is_overheated參數、下面回傳dict、
    # decide_exit_reason()的做多獲利了結判斷都會用到同一份，不要各自
    # 呼叫detect_bollinger_overheat()好幾次(雖然都是純CPU運算成本可
    # 忽略，但重複呼叫容易之後改動時漏改其中一處，維護risk比重算一次
    # CPU還高)。
    _overheat_info = detect_bollinger_overheat(hist)
    _flag_overheated = bool(_overheat_info.get("is_overheated"))
    _flag_reversal = bool(detect_attack_streak_reversal(hist).get("reversal_triggered"))

    signal_text, _color, score, reasons = determine_signal(
        # 【R97修復】foreign_buy是determine_signal的必要位置參數(不是R41新增
        # 的向下相容選填參數)，網頁版一律傳0.0(不是None)，這裡比照同樣
        # 慣例——即使已經修好core.py那邊的None防護，這裡仍保留這層防護，
        # 避免同一類問題以後在其他沒防護到的因子上重演。
        cur, ma5, ma20, inst_feat["f_single"] if inst_feat["f_single"] is not None else 0.0,
        vol_ratio, is_open_high_close_low,
        zones["buffer_pct"], gain=gain, ma60=ma60, is_volume_dump=is_volume_dump,
        trend_gate_triggered=trend_gate_triggered, market_bull=market_bull, landmine=landmine,
        # 【R97總指揮官決議，刻意寫死，不做成system_config可調設定】
        # 排程是全自動下單/賣出流程，跟網頁版讓人工決定要不要開啟末日熔斷
        # 的情境不同，這裡固定關閉，跟網頁版預設值一致。
        enable_doomsday=False,
        trust_buy=inst_feat["t_single"], foreign_buy_5d=inst_feat["f_5d"],
        foreign_buy_10d=inst_feat["f_10d"], rev_mom=rev_feat["rev_mom"],
        rev_yoy=rev_feat["rev_yoy"], foreign_buy_streak3=inst_feat["foreign_buy_streak3"],
        # 【R98新增】連續遞增突破——用hist['High']/hist['Low']算，跟本函式
        # 前面trend_gate用的是同一份hist，不多抓資料。
        higher_high_low_streak=compute_higher_high_low_streak(high, low),
        # 【R98新增】過熱煞車+連續攻擊熄燈反轉——同樣用hist，不多抓資料。
        is_overheated=_flag_overheated,
        attack_reversal_triggered=_flag_reversal,
        # 【R98新增】買賣家數差代理指標，見上方_bs_diff_proxy計算。
        buyer_seller_diff_proxy=_bs_diff_proxy,
        # 【R98續17新增】財務風險分數，見上方_financial_risk_score計算。
        financial_risk_score=_financial_risk_score,
    )

    # 【2026-10-07 治本】『不扣追高懲罰』版分數（只給舊評分修復版 old_score_v2 當候選用，不影響原本 score／其他任何下游）。
    # 5 年回測（backtest_oldscore.py）：布林過熱、連續攻擊熄燈這兩個追高防護，被標到的股票之後報酬反而『更高』
    # （布林過熱 樣本外 +1.5%、熄燈 +0.8%，年度 5/6、6/6 同向；單項 t 值 <2＝證據中等）。
    # 只在兩個旗標至少有一個成立時才重算一次（其餘情況分數必然相同），重算失敗一律退回原分數。
    score_nochase = score
    if _flag_overheated or _flag_reversal:
        try:
            score_nochase = determine_signal(
                cur, ma5, ma20, inst_feat["f_single"] if inst_feat["f_single"] is not None else 0.0,
                vol_ratio, is_open_high_close_low,
                zones["buffer_pct"], gain=gain, ma60=ma60, is_volume_dump=is_volume_dump,
                trend_gate_triggered=trend_gate_triggered, market_bull=market_bull, landmine=landmine,
                enable_doomsday=False,
                trust_buy=inst_feat["t_single"], foreign_buy_5d=inst_feat["f_5d"],
                foreign_buy_10d=inst_feat["f_10d"], rev_mom=rev_feat["rev_mom"],
                rev_yoy=rev_feat["rev_yoy"], foreign_buy_streak3=inst_feat["foreign_buy_streak3"],
                higher_high_low_streak=compute_higher_high_low_streak(high, low),
                is_overheated=False, attack_reversal_triggered=False,
                buyer_seller_diff_proxy=_bs_diff_proxy,
                financial_risk_score=_financial_risk_score,
            )[2]
        except Exception as e:
            print(f"[score_nochase] {symbol} 重算失敗，退回原分數：{type(e).__name__}: {e}")
            score_nochase = score

    # 【R97續20新增，多因子權重可視化(深版)+回測工作台的共用地基】
    # 刻意不改determine_signal()的簽名/回傳值——那個函式有audit_scoring_
    # wiring.py強制規定的參數稽核機制，牽動所有呼叫端，風險/效益不划算。
    # 這裡另外組一份跟determine_signal()內部完全一致的ctx，直接呼叫明細版
    # 因子函式(run_additive_factors_detailed)算一次因子明細——這是同一組
    # 輸入的重複運算(純CPU運算，不是網路請求)，成本可忽略，換到的是zero
    # risk：不動determine_signal分毫，也不用重新走一次全呼叫端稽核。
    _factor_ctx = {"price": cur, "ma5": ma5, "ma20": ma20, "ma60": ma60,
                   "foreign_buy": inst_feat["f_single"] if inst_feat["f_single"] is not None else 0.0,
                   "trust_buy": inst_feat["t_single"],
                   "foreign_buy_5d": inst_feat["f_5d"], "foreign_buy_10d": inst_feat["f_10d"],
                   "foreign_buy_streak3": inst_feat["foreign_buy_streak3"],
                   "vol_ratio": vol_ratio, "is_ohcl": is_open_high_close_low,
                   "buffer_pct": zones["buffer_pct"], "landmine": landmine, "gain": gain,
                   "rev_mom": rev_feat["rev_mom"], "rev_yoy": rev_feat["rev_yoy"],
                   # 【R98新增】跟上面determine_signal()呼叫用同一份high/low算，
                   # 保持這份平行ctx跟真正評分用的ctx內容一致，避免深版權重
                   # 可視化畫面顯示的因子明細跟實際評分依據對不上。
                   "higher_high_low_streak": compute_higher_high_low_streak(high, low),
                   "buyer_seller_diff_proxy": _bs_diff_proxy,
                   # 【R98續17新增】同步financial_risk_score，理由同上一行——
                   # 保持這份平行ctx跟真正評分用的ctx內容一致。
                   "financial_risk_score": _financial_risk_score}
    _, _, factor_detail = run_additive_factors_detailed(_factor_ctx)

    # 【R98續109新增，深層系統檢視P1-2：補齊查X條件的缺口欄位】
    # is_yesterday_strong：昨日漲幅>5%——用hist（已經抓過的歷史K棒）
    # 反推，close.iloc[-2]是昨天收盤、close.iloc[-3]是前天收盤，跟
    # warroom_core.py的run_filter_backtest()裡同一套定義一致。
    _is_yesterday_strong = False
    try:
        if len(close) >= 3 and float(close.iloc[-3]) > 0:
            _prev_gain = (float(close.iloc[-2]) - float(close.iloc[-3])) / float(close.iloc[-3]) * 100
            _is_yesterday_strong = _prev_gain > 5.0
    except Exception as e:
        print(f"[is_yesterday_strong補齊] {symbol} 計算失敗，保守給False：{type(e).__name__}: {e}")

    # div_yield：用TWSE官方除權息預告表(fetch_twse_dividends，模組級
    # lazy cache，整次執行只打一次)取得現金股利，除以現價算殖利率。
    _div_yield = None
    try:
        _div_info = _get_dividend_db_cached().get(symbol)
        _cash_div = _div_info.get('cash', 0.0) if _div_info else 0.0
        _div_yield = round((_cash_div / cur * 100), 2) if cur > 0 else 0.0
    except Exception as e:
        print(f"[div_yield補齊] {symbol} 計算失敗，保守給None：{type(e).__name__}: {e}")

    return {"symbol": symbol, "price": cur, "score": score, "score_nochase": score_nochase, "gain": round(gain, 2),
            "def_line": def_line, "take_profit": take_profit, "vol_ratio": round(vol_ratio, 2),
            "ma5": round(ma5, 2), "ma10": round(ma10, 2), "ma20": round(ma20, 2),
            "ma60": round(ma60, 2), "signal_text": signal_text, "reasons": reasons,
            "is_volume_dump": is_volume_dump, "trend_gate_triggered": trend_gate_triggered,
            "factor_detail": factor_detail,
            # 【R98續126新增，做多獲利了結機制需要這個欄位判斷】
            # is_overheated：股價是否已經超過布林通道上緣(MA20+3倍標準差)，
            # 統計上的極端偏離值，見detect_bollinger_overheat()的docstring。
            # decide_exit_reason()用這個當做多的獲利了結觸發條件，跟做空
            # 用ma60(support_reached)的精神對稱：做空等「跌到支撐該回補」，
            # 做多等「漲到統計極端值該先了結」。
            "is_overheated": bool(_overheat_info.get("is_overheated")),
            # 【R98續83新增，總指揮官指示：查X掃描指令排程化】原本這裡
            # 沒有t_buy/f_buy/rev_yoy/landmine這幾個欄位——但函式內部
            # 其實已經算好了(inst_feat/rev_feat/landmine這幾個中間
            # 變數)，只是組裝最終回傳值時沒有保留下來。這裡補上，讓
            # evaluate_scan_conditions()(查X判斷邏輯，warroom_core.py
            # 共用層)能在排程端直接使用，不用重新抓取/計算。
            #
            # 【R98續109更新】is_yesterday_strong/div_yield已補齊真實
            # 計算（見上方），不再是安全預設值——查8(昨日強勢動能延續)/
            # 查11(殖利率)現在能在排程端正確判斷了。
            "t_buy": inst_feat["t_single"], "f_buy": inst_feat["f_single"],
            "inst_missing": inst_feat["inst_missing"], "inst_date": inst_feat["inst_date"],
            **_price_freshness(hist, _price_source != 'historical_close'),
            "rev_yoy": rev_feat["rev_yoy"], "landmine": landmine,
            "pe_quality": _pe_quality_shared,
            # 【2026-10-17】查指令名實相符所需特徵（與回測同一個函式）
            "rev_mom": rev_feat["rev_mom"], "rev_cycle_up": _wc.rev_cycle_up(_rev_yoys),
            **_wc.compute_rule_features(hist),
            "margin_diff": 0.0, "has_margin": False,
            "kdj_str": kdj_str, "k_val": k_val, "is_first_red": is_first_red,
            "is_yesterday_strong": _is_yesterday_strong,
            "detected_patterns": detected_patterns, "value_score": value_score, "div_yield": _div_yield,
            # 【R97新增，供NVIDIA AI推演的prompt使用，見開發歷程.md】排程端
            # 原本這些欄位算完就丟掉，AI推演需要用到，這裡一併回傳。
            # big_holder/pe/macd_str/f_vwap排程端目前沒有抓這些資料，維持None，
            # build_ai_strategy_prompt對None欄位有妥善的預設文字，不會報錯。
            # 【修正】value_score上面(約2182行)已是真實計算值；這裡原本又把value_score
            # 寫成None一次，Python字典「同鍵後者覆蓋前者」，導致算好的價值分
            # 被None蓋掉、查3(價值分>=60且非地雷)永遠判不通過。已移除此重複鍵，
            # landmine/rev_yoy上面也已寫過同值，一併移除重複。
            # 之後請勿在同一個字典字面值重複寫鍵：check_duplicate_dict_keys.py 會擋。
            "code": symbol, "name": symbol, "f_5d": inst_feat["f_5d"] or 0.0,
            "big_holder": None, "pe": None, "macd_str": None, "f_vwap": None,
            # 【R97新增，反應式額度保護】真的偵測到FinMindAPIError(rate_limited)
            # 才是True，呼叫端(Stage2迴圈)看到這個就該立刻停止，不用再猜。
            "finmind_rate_limited": _finmind_rate_limited,
            # 【R98續32新增，P0升級】這次評分的cur/day_high/day_low/open_price
            # 是用即時報價還是歷史資料算的——'historical_close'/'twse_mis'/
            # 'shioaji'三種，供log/未來排查用，呼叫端不強制使用這個欄位。
            "price_source": _price_source}


def fetch_taiwan_stock_info_raw():
    """
    取得 FinMind TaiwanStockInfo 的原始資料列，供 fetch_name_map /
    fetch_listed_only_codes 共用同一次抓取結果衍生。
    含重試+失敗log，兩個衍生函式共用同一套錯誤處理。

    【R47 修復】改用共用的 _finmind_get()——原本這裡是自己一份獨立、原始的
    requests.get，只帶「第一組」token，遇到那組token失效（"Token is
    illegal."）或額度用盡，不會像網頁版一樣自動換下一組、退回訪客額度，
    會直接卡死回傳空資料。現在跟網頁版共用同一套多帳號輪替+illegal判斷邏輯
    （見 warroom_core.py），不再需要自己帶token參數。
    """
    for _attempt in range(2):
        try:
            payload = _finmind_get(
                "https://api.finmindtrade.com/api/v4/data",
                {"dataset": "TaiwanStockInfo"}, max_retries=2, timeout=20)
            rows = payload.get("data", []) or []
            if rows:
                return rows
            print(f"[TaiwanStockInfo] 第{_attempt+1}次嘗試回傳空資料（原始回應：{str(payload)[:300]}）")
        except FinMindAPIError as e:
            print(f"[TaiwanStockInfo] 第{_attempt+1}次嘗試失敗：{e.reason} - {e.detail[:200]}")
        except Exception as e:
            print(f"[TaiwanStockInfo] 第{_attempt+1}次嘗試失敗：{e}")
        if _attempt == 0:
            time.sleep(2)
    return []


def fetch_name_map(rows):
    """
    【V160 修復】取得代號→名稱對照表。

    先前排程寫入持倉時是 "name": c["symbol"]，直接把代號當名稱塞進資料庫，
    所以畫面上「名稱」欄看到的全是數字（例如 2409 顯示成 2409 而不是友達）。
    這裡改用 FinMind TaiwanStockInfo（涵蓋上市/上櫃/興櫃全市場）建立真正的對照表。
    抓不到時回空 dict，呼叫端會退回顯示代號 —— 寧可顯示代號，也不編造名稱。

    【V160 Round39-hotfix】改成接收已經抓好的 rows（見 fetch_taiwan_stock_info_raw），
    不再自己打一次API——這樣跟 fetch_listed_only_codes 共用同一次抓取結果，
    同一份資料在同一次執行裡不會被打兩次。
    """
    name_map = {str(x.get("stock_id", "")).strip(): str(x.get("stock_name", "")).strip()
               for x in rows
               if str(x.get("stock_id", "")).strip() and str(x.get("stock_name", "")).strip()}
    return name_map


SCAN_INCLUDE_OTC = os.environ.get("WARROOM_SCAN_OTC", "1") != "0"     # 設 0 可立即退回只掃上市
OTC_SCAN_CAP = 150            # 上櫃最多納入檔數（依當日成交值由大到小）
OTC_MIN_TURNOVER = 5e7        # 上櫃當日成交值下限（元）；與回測的流動性門檻一致
OTC_SCAN_CODES = set()        # 本次執行納入掃描的上櫃代號（get_scan_pool 用它分群找各自的最新資料日）
_OTC_CODES_CACHE = {}


def fetch_otc_scan_codes(rows, get=None):
    """【2026-10-16】納入自動掃描的上櫃股：FinMind 標示為 tpex 的 4 碼普通股，且櫃買 OpenAPI 當日成交值 ≥ 5,000 萬，取前 150 檔。
    依據：backtest_otc（上市 vs 上櫃同一套進場訊號的 5 年回測，OOS 勝率與期望值相近，關鍵訊號 3/5 通過）。
    任何失敗回空集合（退回只掃上市），不中斷選股。"""
    import re as _re
    key = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    if key in _OTC_CODES_CACHE:
        return _OTC_CODES_CACHE[key]
    out = set()
    try:
        ids = {str(x.get("stock_id", "")).strip() for x in rows if x.get("type") == "tpex"}
        ids = {i for i in ids if _re.fullmatch(r"[1-9]\d{3}", i)}
        import requests as _rq
        r = (get or _rq.get)("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
                             headers={"Accept": "application/json", "User-Agent": "warroom-research/1.0"}, timeout=30)
        r.raise_for_status()
        ranked = []
        for it in r.json():
            c = str(it.get("SecuritiesCompanyCode", "")).strip()
            if c not in ids:
                continue
            try:
                amt = float(str(it.get("TradingAmount", it.get("TransactionAmount", 0))).replace(",", ""))
            except ValueError:
                continue
            if amt >= OTC_MIN_TURNOVER:
                ranked.append((c, amt))
        ranked.sort(key=lambda x: -x[1])
        out = {c for c, _ in ranked[:OTC_SCAN_CAP]}
    except Exception as e:
        print(f"[上櫃掃描池] 取得失敗，本次只掃上市：{type(e).__name__}: {str(e)[:80]}")
    _OTC_CODES_CACHE[key] = out
    return out


def fetch_listed_only_codes(rows):
    """
    【V160 Round39 新增】取得「上市」(twse) 股票代號集合，供選股掃描池過濾用。
    【2026-10-16 更新】老闆指示「先回測上櫃勝率再納入」：回測通過後，加入流動性夠的上櫃股（見 fetch_otc_scan_codes）。
    SCAN_INCLUDE_OTC=False（環境變數 WARROOM_SCAN_OTC=0）時回到只掃上市。

    原決定(R39)：自動排程只掃上市，理由 (1) 上櫃籌碼資料覆蓋率不如上市；(2) 縮小掃描範圍讓選股更快。
    現況：(1) 已解——櫃買 OpenAPI 提供上櫃三大法人／融資融券，每日自動寫入（official_open_data.py）。
    """
    global OTC_SCAN_CODES
    codes = {str(x.get("stock_id", "")).strip() for x in rows if x.get("type") == "twse"}
    OTC_SCAN_CODES = fetch_otc_scan_codes(rows) if SCAN_INCLUDE_OTC else set()
    return codes | OTC_SCAN_CODES


# 【休市日曆修復 2026-10-05，總指揮官指出 9/25 中秋節、9/28 教師節休市】
# 原本 is_trading_day 只擋週末（註解寫「免費資料源沒有可靠的台股行事曆」），結果國定假日排程照跑：
# intraday_5min_bars 在 9/25、9/28 兩個休市日各寫入 162/171 筆（正常日約 90 筆）、市場快照預建了
# 沒有收盤價的列。實測證交所官方 API（holidaySchedule；2026-10-12 起改用 OpenAPI 版）涵蓋全年（含未來日期）、免費、免金鑰，
# 在 GitHub Actions 可連線，因此改用它判斷休市；連不上時退回下方「2026 內建休市日」，再不行才退回只擋週末。
# 判斷規則：說明含「放假」或 名稱/說明含「無交易」→ 休市；「開始交易日／最後交易日」是交易日，不算。
_TW_MARKET_CLOSED_2026 = frozenset({
    "2026-01-01", "2026-02-12", "2026-02-13", "2026-02-15", "2026-02-16", "2026-02-17", "2026-02-18",
    "2026-02-19", "2026-02-20", "2026-02-27", "2026-02-28", "2026-04-03", "2026-04-04", "2026-04-05",
    "2026-04-06", "2026-05-01", "2026-06-19", "2026-09-25", "2026-09-28", "2026-10-09", "2026-10-10",
    "2026-10-23",   # 【2026-10-27】颱風假休市（證交所 OpenAPI 未列入時也要擋；快照 10/23 無成交價、無成交值為實證）
    "2026-10-25", "2026-10-26", "2026-12-25",
})
_TW_CLOSED_CACHE = {}
_TW_CLOSED_SOURCE = {}   # 年度 → 'api'（證交所官方）或 'builtin'（內建/查無）


def _tw_closed_dates(year):
    """回傳該年度證交所休市日集合（YYYY-MM-DD）。同一程序只抓一次；失敗退回內建清單。"""
    if year in _TW_CLOSED_CACHE:
        return _TW_CLOSED_CACHE[year]
    closed = None
    try:
        # 【2026-10-12】改用證交所 OpenAPI（政府資料開放授權）；原 www.twse.com.tw 直連違反使用條款第6條。
        # OpenAPI 只回當年度；查無該年度資料時退回內建清單。解析規則見 tw_calendar.py（含「補假」「無交易」）。
        import requests as _rq
        import tw_calendar as _twc
        r = _rq.get(_twc.OPENAPI_HOLIDAY_URL, headers={"Accept": "application/json"}, timeout=15)
        _closed, _n = _twc.parse_closed(r.json(), year)
        if _n > 0:
            closed = _closed
    except Exception as e:
        print(f"[休市日曆] 證交所 OpenAPI 失敗，改用內建清單：{type(e).__name__}: {str(e)[:80]}")
    _TW_CLOSED_SOURCE[year] = "api" if closed is not None else "builtin"
    if closed is None:
        closed = set(_TW_MARKET_CLOSED_2026) if year == 2026 else set()
    elif year == 2026:
        closed = set(closed) | set(_TW_MARKET_CLOSED_2026)   # 內建清單是已核對過的官方日期；API 解析若又漏了什麼，至少不會比內建少
    _TW_CLOSED_CACHE[year] = closed
    return closed


def is_market_holiday(d=None):
    """是否為「平日但休市」（國定假日/補假/春節結算日）。週末不在這裡處理。"""
    d = d or datetime.now(TAIPEI_TZ)
    return d.strftime("%Y-%m-%d") in _tw_closed_dates(d.year)


def is_trading_day(d=None):
    """
    非交易日防呆：週六日一律不建倉、不出場；並且國定假日/補假/春節休市也一律視為非交易日
    （見上方休市日曆說明）。
    """
    d = d or datetime.now(TAIPEI_TZ)
    if d.weekday() >= 5:            # 5=週六 6=週日
        return False
    return not is_market_holiday(d)


def _prev_trading_day(d):
    """d 的前一個交易日(date)。最多回溯 14 天，找不到回傳 None。"""
    p = d - timedelta(days=1)
    for _ in range(14):
        if is_trading_day(p):
            return p
        p -= timedelta(days=1)
    return None


def _symbols_on_date(sb, d):
    syms, start, page = set(), 0, 1000
    while True:
        batch = (sb.table("inst_holding").select("symbol").eq("date", d).order("symbol").range(start, start + page - 1).execute().data) or []
        syms.update(row["symbol"] for row in batch)
        if len(batch) < page:
            break
        start += page
    return syms


MIN_TSE_ROWS = 500       # 某天的上市法人資料至少要有這麼多檔，才算「上市資料已齊」
MIN_OTC_ROWS = 50


def get_scan_pool(sb, listed_codes=None):
    """
    取得掃描池：從 Supabase inst_holding 抓各市場「最新一個資料齊全的交易日」的代號清單。
    【V160 修復】原本 limit(1000) 會漏掉，且可能混到跨日期的舊代號（含已停用者）。
    改成：先找日期，再對那一天分頁抓完整代號（突破1000筆上限）。

    【2026-10-16 改版】上櫃股納入後，上市與上櫃的法人資料來源不同（上市：人工／FinMind；上櫃：櫃買 OpenAPI 每日 19:45 自動寫入），
    兩邊寫入時間不同步。若仍取「全表最新日期」，有可能某天只有上櫃資料、上市還沒到，掃描池就縮成上櫃而已。
    所以分群：上市取「最近 6 個資料日中、上市代號 ≥ 500 檔的最新一天」；上櫃同理（≥ 50 檔）。兩群各自挑日期後合併。
    listed_codes 為 None 或空集合時不過濾（避免誤刪整個掃描池）。上櫃代號由 OTC_SCAN_CODES 指出。
    回傳 (掃描池清單, 過濾前的原始檔數) 供呼叫端記錄/推播。
    """
    try:
        dates, off = [], 0
        while len(dates) < 6 and off < 12000:
            page = (sb.table("inst_holding").select("date").order("date", desc=True).range(off, off + 999).execute().data) or []
            for r in page:
                if r["date"] not in dates:
                    dates.append(r["date"])
            if len(page) < 1000:
                break
            off += 1000
        dates = dates[:6]
        if not dates:
            return [], 0
        otc = set(OTC_SCAN_CODES)
        tse_pool, otc_pool, raw_total = None, None, 0
        for d in dates:
            syms = _symbols_on_date(sb, d)
            if not syms:
                continue
            if not listed_codes:                      # 沒有過濾清單：維持舊行為，取最新一天
                return sorted(syms), len(syms)
            t = {x for x in syms if x in listed_codes and x not in otc}
            o = {x for x in syms if x in otc}
            if tse_pool is None and len(t) >= MIN_TSE_ROWS:
                tse_pool = t
                raw_total += len(syms - o) if otc else len(syms)
            if otc_pool is None and len(o) >= MIN_OTC_ROWS:
                otc_pool = o
                raw_total += len(o)
            if tse_pool is not None and (otc_pool is not None or not otc):
                break
        if tse_pool is None:
            # 【R74】近 6 天上市資料都不齊（人工上傳中斷）：往回找指標股 2330 有資料的日子取上市名單，
            # 否則掃描池會默默縮掉上市甚至整個變空；缺法人資料的訊號另由 inst_missing 阻擋。
            ref = (sb.table("inst_holding").select("date").eq("symbol", "2330").order("date", desc=True)
                   .limit(3).execute().data) or []
            for r in ref:
                syms = _symbols_on_date(sb, r["date"])
                t = {x for x in syms if x in listed_codes and x not in otc}
                if len(t) >= MIN_TSE_ROWS:
                    tse_pool = t
                    raw_total += len(syms - otc)
                    break
        if tse_pool is None:                          # 仍找不到：最新一天（舊行為）＋上櫃名單，避免空池
            syms = _symbols_on_date(sb, dates[0])
            return sorted({x for x in syms if x in listed_codes} | (otc_pool or set())), len(syms)
        return sorted(tse_pool | (otc_pool or set())), raw_total
    except Exception:
        return [], 0


# ------------------------------------------------------------------------------
# 各階段
# ------------------------------------------------------------------------------
def stage_health(sb):
    """
    【V160 新增】資料源健康度檢查 + 異常時 Telegram 告警。

    要解決的結構性風險：先前除權息欄位改名、營收參數矛盾這類問題，畫面上都只顯示
    「查無資料」，跟「本來就沒資料」長得一模一樣，每次都拖好幾輪才被發現。
    這個階段每天自動實測各資料源，壞掉當天就推播通知，不用等你察覺畫面怪怪的。

    刻意設計：只有「異常時」才推播。全部正常就安靜寫進 log 就好——
    每天推一則「一切正常」只會讓你對通知麻痺，真的出事時反而被忽略。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    checks = []

    def _probe(name, fn, ok_test, detail_fn):
        try:
            r = fn()
            ok = ok_test(r)
            checks.append((name, ok, detail_fn(r)))
        except Exception as e:
            checks.append((name, False, f"例外：{type(e).__name__}: {e}"))

    # 【V160 Round36/R47修復】原本探測全市場模式(付費限定)永遠回報0列誤報，
    # 改用2330單檔近10天，免費方案打得到的真實探測；改用共用_finmind_get()，
    # token失效時自動換組。
    def _inst():
        url = "https://api.finmindtrade.com/api/v4/data"
        _start = (datetime.now(TAIPEI_TZ) - timedelta(days=10)).strftime("%Y-%m-%d")
        params = {"dataset": "TaiwanStockInstitutionalInvestorsBuySell",
                  "data_id": "2330", "start_date": _start}
        return _finmind_get(url, params, max_retries=2, timeout=20).get("data", [])
    _probe("FinMind 法人(單檔)", _inst, lambda r: len(r) > 0, lambda r: f"2330近10天 {len(r)} 列")

    # 2) 證交所除權息預告表（欄位名稱改過一次，最容易再壞）
    def _div():
        return requests.get("https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL",
                            timeout=15).json()
    _probe("證交所除權息表", _div, lambda r: isinstance(r, list) and len(r) > 0,
           lambda r: f"{len(r) if isinstance(r, list) else 0} 筆")

    # 3) 證交所個股日成交（掃描池排序依賴）
    def _turnover():
        return requests.get("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
                            timeout=15).json()
    _probe("證交所個股成交值", _turnover, lambda r: isinstance(r, list) and len(r) > 500,
           lambda r: f"{len(r) if isinstance(r, list) else 0} 檔")

    # 4) Supabase 連線（所有持倉/績效的家）
    def _sb_check():
        return sb.table("system_portfolio").select("id").limit(1).execute()
    _probe("Supabase 雲端", _sb_check, lambda r: r is not None, lambda r: "連線正常")

    bad = [c for c in checks if not c[1]]
    summary = "；".join(f"{n}={'OK' if ok else 'FAIL'}" for n, ok, _ in checks)
    # 【R47新增】每次健康檢查順便把FinMind額度用量印進log（不推播，只留紀錄），
    # 這樣排程端額度是不是快撞牆，也能像網頁版一樣事後查得到，不用只靠猜。
    for _row in get_fm_quota_status():
        print(f"[FinMind額度] {_row}")
    try:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "health", "picked_count": 0,
            "executed_count": 0, "gate_status": "normal" if not bad else "error",
            "note": summary,
        }).execute()
    except Exception as e:
        print(f"[健康檢查] 寫入log失敗：{e}")

    if bad:
        # 只在異常時推播——每天推「一切正常」會讓你對通知麻痺
        lines = "\n".join(f"❌ {n}：{d}" for n, _, d in bad)
        notify_telegram(f"🩺 [{run_date}] 資料源異常警報\n{lines}\n\n"
                        f"（其餘 {len(checks) - len(bad)} 項正常）")
    print(f"[健康檢查] {summary}")


def stage_score_ab_compare(sb):
    """
    【R97新增，總指揮官要求：系統A/B對照驗證】不寫入system_portfolio、
    不影響任何實際交易/持倉——純診斷用途，全面依賴compute_full_signal_for
    (系統A)之前，先跑一次同一批股票在系統A/系統B下的判定差異，人工確認
    合理再放心用。

    做法：對現有scan pool（跟stage_signal同一套抓法，一致才有可比性）
    各自跑一次compute_signal_for(系統B)、compute_full_signal_for(系統A)，
    列出：①分數本身的差異分佈 ②判定方向（多/空/中性）不一致的個股
    （這種最需要人工看一下，因為代表兩套系統對同一檔股票的方向判斷不同，
    不只是分數高低差異）。結果印進log+存進system_run_log的note欄位，
    不推播Telegram（避免這種一次性診斷變成每天的推播雜訊）。

    建議手動觸發（workflow_dispatch指定stage=score_ab_compare）跑1-2次
    確認沒問題即可，不需要排進日常排程。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    _info_rows = fetch_taiwan_stock_info_raw()
    listed_codes = fetch_listed_only_codes(_info_rows)
    pool, _raw_count = get_scan_pool(sb, listed_codes)
    if not pool:
        print("[A/B對照] 掃描池是空的，無法對照。")
        return
    pool = pool[:60]   # 跟其他診斷型階段同樣的規模上限，避免單次執行時間過長

    print(f"[A/B對照] 對 {len(pool)} 檔股票分別跑系統A/系統B評分...")
    rows = []
    direction_mismatch = []
    for sym in pool:
        sig_b = compute_signal_for(sym)
        sig_a = compute_full_signal_for(sym, sb=sb)
        if not sig_b or not sig_a:
            continue
        score_b, score_a = sig_b["score"], sig_a["score"]

        def _direction(s, pos_th, neg_th):
            if s >= pos_th:
                return "多"
            if s <= neg_th:
                return "空"
            return "中性"

        # 系統B自己的分級只有±3（分數本身就是原始加減分，沒有分級門檻），
        # 這裡用0當多空分界；系統A用±2（觀察偏多/轉弱謹慎）當多空分界，
        # 兩邊都用「較寬鬆」的門檻判方向，才是公平比較兩套系統「傾向」
        # 是否一致，不是比較「要不要進場」（進場門檻是另一件事，見
        # stage_signal裡的±6）。
        dir_b = _direction(score_b, 1, -1)
        dir_a = _direction(score_a, 2, -2)
        rows.append({"symbol": sym, "score_b": score_b, "score_a": score_a,
                     "dir_b": dir_b, "dir_a": dir_a})
        if dir_b != dir_a and dir_b != "中性" and dir_a != "中性":
            direction_mismatch.append(sym)

    if not rows:
        print("[A/B對照] 沒有任何一檔同時算出系統A/B分數，無法對照。")
        return

    avg_b = sum(r["score_b"] for r in rows) / len(rows)
    avg_a = sum(r["score_a"] for r in rows) / len(rows)
    detail_lines = "\n".join(
        f"  {r['symbol']}：系統B={r['score_b']}({r['dir_b']}) / 系統A={r['score_a']}({r['dir_a']})"
        for r in rows)
    summary = (f"共比對 {len(rows)} 檔，系統B平均分數={avg_b:.2f}，系統A平均分數={avg_a:.2f}，"
              f"方向判定不一致 {len(direction_mismatch)} 檔"
              + (f"（{', '.join(direction_mismatch)}）" if direction_mismatch else ""))
    print(f"[A/B對照] {summary}")
    print(detail_lines)

    try:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "score_ab_compare", "picked_count": len(rows),
            "executed_count": len(direction_mismatch), "gate_status": "normal",
            "note": summary,
        }).execute()
    except Exception as e:
        print(f"[A/B對照] 寫入system_run_log失敗：{e}")


def _parallel_map(fn, items, max_workers=6, timeout=None):
    """
    【2026-10-05 新增，Actions 用量控制】把「逐檔、網路等待為主」的迴圈改成小量並行（預設 6 條）。
    GitHub Actions 依「執行分鐘」計費，signal 逐檔序列要 25~38 分鐘，並行後預期降到 ≤10 分鐘。
    依輸入順序回傳 [(item, result, exception)]：單項失敗不影響其他；整體超時(秒)後，未完成者以 TimeoutError 標記。
    max_workers<=1 時退回純序列（行為與舊版完全相同，用於除錯）。
    """
    items = list(items)
    out = [None] * len(items)
    if max_workers <= 1 or len(items) <= 1:
        for i, it in enumerate(items):
            try:
                out[i] = (it, fn(it), None)
            except Exception as e:  # noqa: BLE001
                out[i] = (it, None, e)
        return out
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)
    futs = {ex.submit(fn, it): i for i, it in enumerate(items)}
    try:
        for f in concurrent.futures.as_completed(futs, timeout=timeout):
            i = futs[f]
            try:
                out[i] = (items[i], f.result(), None)
            except Exception as e:  # noqa: BLE001
                out[i] = (items[i], None, e)
    except concurrent.futures.TimeoutError:
        pass
    for f, i in futs.items():
        if out[i] is None:
            f.cancel()
            out[i] = (items[i], None, TimeoutError("parallel_map 整體超時，此項未完成"))
    ex.shutdown(wait=False, cancel_futures=True)
    return out


def _log_stage_run(sb, stage, run_date, picked_count=0, executed_count=0,
                   gate_status="normal", note=""):
    """
    【R98續26新增，總指揮官反映smart_money_scan/route2_confirm_scan
    「查了好幾天都沒有任何執行紀錄」——查證後發現這兩支函式從一開始
    就沒有寫system_run_log這個習慣（不管成功、找到候選、還是0檔，
    通通只有print()跟notify_telegram()，完全沒有留下可查詢的紀錄），
    不是排程沒執行，是排程本來就沒有留下「有沒有執行過」這件事的
    證據，才會讓人誤以為壞掉了。這裡統一補一個輕量寫入函式，讓這兩支
    (以及未來其他新排程)不用重複寫一樣的try/except樣板，任何一次
    執行結束(不管有沒有找到東西)都留下一筆查得到的紀錄。
    """
    try:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": stage,
            "picked_count": picked_count, "executed_count": executed_count,
            "gate_status": gate_status, "note": note[:500] if note else "",
        }).execute()
    except Exception as e:
        print(f"[{stage}] 寫入system_run_log失敗（不影響本次排程結果）：{e}")


def stage_route2_confirm_scan(sb):
    """
    【R97續11新增，路線2「最後一塊拼圖」的資料產生端，見對話紀錄「路線2
    雙重確認設計」】

    路線2設計（總指揮官確認的方向）：
      波段評分(昨晚已算好，market_signal_snapshot) ∩ 今日開盤確認
      (真的照劇本方向啟動) ∩ 週轉率≥2 → 寫進route2_watchlist，供追蹤
      面板/雷達使用。

    這裡刻意不重跑一次完整系統A評分當「當沖評分」——如果當沖評分用的是
    同一份昨晚才更新一次的官方資料(法人/融資/PE/營收)，跟波段評分算出來
    的數字會一模一樣，「兩邊都要≥6」這個條件會變成恆真句，沒有實質意義。
    真正該讓「當沖」有別於「波段」的，是多確認「今天早上開盤後，價格有
    沒有真的照昨晚訊號的方向啟動」——這裡用一次全市場批次即時報價查詢
    達成(mis.twse.com.tw，不是FinMind，1074檔分批約11次請求，跟既有
    補位掃描用同一支已驗證安全的端點，只是範圍從24檔擴大到1074檔)。

    建議排程時間：09:10（開盤後10分鐘，有基本報價可查，早於09:24三關
    輪詢，這裡跟三關輪詢是完全獨立的兩條路，互不影響）。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")

    # 找昨晚(或最近一次)的波段評分快照，取通過±6門檻的
    try:
        _snap_res = (sb.table("market_signal_snapshot").select("trade_date")
                    .order("trade_date", desc=True).limit(1).execute())
        _night_dates = _snap_res.data or []
        if not _night_dates:
            print("[路線2] market_signal_snapshot沒有任何資料，本次跳過"
                  "（可能stage_signal還沒用新版跑過）。")
            _log_stage_run(sb, "route2_confirm_scan", run_date, gate_status="error",
                          note="market_signal_snapshot沒有任何資料，本次跳過")
            return
        night_date = _night_dates[0]["trade_date"]
        # 【R76】昨晚因資料不足沒寫快照時，最新一筆會是更早的日期；不可當成昨晚的訊號去確認。
        _want = _prev_trading_day(datetime.now(TAIPEI_TZ))
        if _want and str(night_date)[:10] < _want.strftime("%Y-%m-%d"):
            print(f"[路線2] 最新波段評分只到 {night_date}，前一交易日（{_want:%Y-%m-%d}）沒有快照，本次跳過。")
            _log_stage_run(sb, "route2_confirm_scan", run_date, gate_status="data_incomplete",
                          note=f"最新波段評分只到{night_date}，缺前一交易日{_want:%Y-%m-%d}，本次跳過")
            return
        _rows = (sb.table("market_signal_snapshot").select("symbol,score")
                .eq("trade_date", night_date).execute().data) or []
    except Exception as e:
        print(f"[路線2] 讀取market_signal_snapshot失敗：{type(e).__name__}: {e}")
        _log_stage_run(sb, "route2_confirm_scan", run_date, gate_status="error",
                      note=f"讀取market_signal_snapshot失敗：{e}")
        return

    strong_longs = {r["symbol"]: r["score"] for r in _rows if r.get("score") is not None and r["score"] >= 6}
    strong_shorts = {r["symbol"]: r["score"] for r in _rows if r.get("score") is not None and r["score"] <= -6}
    all_strong = set(strong_longs) | set(strong_shorts)
    if not all_strong:
        print(f"[路線2] {night_date}波段評分裡沒有任何一檔達±6門檻，本次跳過。")
        _log_stage_run(sb, "route2_confirm_scan", run_date, gate_status="normal",
                      note=f"{night_date}波段評分裡沒有任何一檔達±6門檻")
        return
    print(f"[路線2] 波段評分({night_date})：{len(strong_longs)}檔多方強勢／"
          f"{len(strong_shorts)}檔空方強勢，開始今日開盤確認...")

    # 今日開盤確認：一次批次查全部即時報價
    # 【R98續58修復，總指揮官指示系統性排查】改用fetch_live_quotes_
    # resilient()(含TWSE MIS重試+永豐金Shioaji備援)，原本直接呼叫沒有
    # 備援的fetch_twse_mis_batch()，TWSE MIS失效時這個盤中確認排程會
    # 完全查不到報價。
    try:
        _pairs = [(sym, 'tse') for sym in all_strong]
        _sj_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
        _sj_secret = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
        _quotes, _ = fetch_live_quotes_resilient(
            _pairs, shioaji_api_key=_sj_key, shioaji_secret_key=_sj_secret)
    except Exception as e:
        print(f"[路線2] 批次查詢今日報價失敗：{type(e).__name__}: {e}")
        _log_stage_run(sb, "route2_confirm_scan", run_date, executed_count=len(all_strong),
                      gate_status="error", note=f"批次查詢今日報價失敗：{e}")
        return

    candidates = []
    for sym in all_strong:
        q = _quotes.get(sym)
        if not q or q.get("change_pct") is None:
            continue
        today_gain = q["change_pct"]
        is_long_candidate = sym in strong_longs and today_gain > 0
        is_short_candidate = sym in strong_shorts and today_gain < 0
        if not (is_long_candidate or is_short_candidate):
            continue   # 波段強勢但今天開盤方向沒有照劇本走，不列入

        turnover_info = compute_interval_turnover(sym, days=10, sb=sb)
        turnover_pct = turnover_info.get("turnover_pct")
        if turnover_pct is None or turnover_pct < 2.0:
            continue   # 週轉率不足，資金活躍度不夠，不列入

        direction = "long" if is_long_candidate else "short"
        candidates.append({
            "trade_date": run_date, "symbol": sym, "direction": direction,
            "night_score": strong_longs.get(sym) or strong_shorts.get(sym),
            "night_score_date": night_date, "today_gain_pct": today_gain,
            "turnover_pct": turnover_pct,
            "note": f"波段{('多方' if direction=='long' else '空方')}評分" 
                   f"{strong_longs.get(sym) or strong_shorts.get(sym)}，今日開盤{today_gain:+.2f}%照劇本走，"
                   f"週轉率{turnover_pct}%",
        })

    # 【R97續19修復，深度複查抓到】原本0檔候選時直接return，跳過DELETE——
    # 如果同一天這個stage被觸發第二次以上（例如手動重跑），且這次候選數
    # 剛好變成0，第一次寫進去的舊資料會永久殘留，不會被清掉。改成不論
    # candidates是否為空，都先刪掉今天日期的舊資料，確保這次執行結果
    # 才是「今天」的唯一真相，不會有新舊資料混雜的情況。
    try:
        sb.table("route2_watchlist").delete().eq("trade_date", run_date).execute()
    except Exception as e:
        print(f"[路線2] 清除今日舊資料失敗：{type(e).__name__}: {e}")
        _log_stage_run(sb, "route2_confirm_scan", run_date, executed_count=len(all_strong),
                      gate_status="error", note=f"清除今日舊資料失敗：{e}")
        return

    if not candidates:
        print(f"[路線2] {len(all_strong)}檔波段強勢股，今天沒有任何一檔同時滿足"
              f"「開盤方向確認+週轉率≥2」，本次不寫入（今日舊資料已清除）。")
        _log_stage_run(sb, "route2_confirm_scan", run_date, executed_count=len(all_strong),
                      gate_status="normal",
                      note=f"{len(all_strong)}檔波段強勢股，今天沒有任何一檔同時滿足開盤方向確認+週轉率≥2")
        return

    try:
        sb.table("route2_watchlist").upsert(candidates, on_conflict="trade_date,symbol").execute()
    except Exception as e:
        print(f"[路線2] 寫入route2_watchlist失敗：{type(e).__name__}: {e}")
        _log_stage_run(sb, "route2_confirm_scan", run_date, executed_count=len(all_strong),
                      gate_status="error", note=f"寫入route2_watchlist失敗：{e}")
        return

    print(f"[路線2] {run_date}雙重確認完成，{len(all_strong)}檔波段強勢裡"
          f"有{len(candidates)}檔通過今日開盤確認+週轉率篩選。")
    _log_stage_run(sb, "route2_confirm_scan", run_date, picked_count=len(candidates),
                  executed_count=len(all_strong), gate_status="normal",
                  note=f"{len(all_strong)}檔波段強勢裡有{len(candidates)}檔通過雙重確認")
    lines = [f"🎯 [{run_date}] 路線2雙重確認清單（共{len(candidates)}檔）："]
    for c in candidates[:10]:
        arrow = "🔴多" if c["direction"] == "long" else "🔵空"
        # 【R98續2新增，總指揮官反映：Telegram通知只顯示代號沒有股名】
        # 股名不寫進route2_watchlist表(該表沒有這個欄位，不為了通知顯示
        # 就改資料庫schema)，改用_quotes(fetch_twse_mis_batch的原始結果，
        # 現在有name欄位)當場查，只用在這則訊息格式化。
        _name = _quotes.get(c["symbol"], {}).get("name", "")
        _label = f"{c['symbol']} {_name}" if _name else c["symbol"]
        lines.append(f"・{arrow} {_label}｜波段{c['night_score']}｜"
                     f"今日{c['today_gain_pct']:+.2f}%｜週轉{c['turnover_pct']}%")
    if len(candidates) > 10:
        lines.append(f"...其餘{len(candidates)-10}檔請至網頁版查看")
    notify_telegram("\n".join(lines))


def stage_smart_money_scan(sb):
    """
    【R97續10新增】四維度主力偵測，取材CMoney「週轉率高的熱門股/週轉率
    異常/週轉率高的反轉股」三篇選股法+總指揮官提出的週轉率逐步墊高。
    見warroom_core.py的detect_smart_money_patterns()完整說明。

    掃描範圍跟stage_signal同一個1074檔上市掃描池，全部從twse_market_
    snapshot累積歷史計算，不逐檔打FinMind——建議排在stage_signal(22:00)
    之後執行，這樣當天的官方批次快照已經同步完成，這裡才有資料可讀。

    符合任一維度的股票寫進smart_money_candidates表，供之後的追蹤面板
    （路線2功能）使用；同時推播Telegram摘要。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    _info_rows = fetch_taiwan_stock_info_raw()
    listed_codes = fetch_listed_only_codes(_info_rows)
    pool, _raw_count = get_scan_pool(sb, listed_codes)
    if not pool:
        print("[主力偵測] 掃描池為空，本次不執行。")
        _log_stage_run(sb, "smart_money_scan", run_date, gate_status="error",
                      note="掃描池為空，本次不執行")
        return

    # 【R97續15新增，硬地板：處置/注意股一次抓，掃描時直接排除】
    # 這層不是策略選擇，是「這檔能不能實際交易」的門檻——處置股有分盤集合
    # 競價、預收款券等限制，不適合當沖/波段標的，不管籌碼多漂亮都先剔除。
    # 用已驗證的check_disposal_attention_status逐檔比對（清單只抓一次）。
    _att_list = _disp_twse = _disp_tpex = None
    try:
        _att_list = fetch_twse_attention_stocks()
        _disp_twse = fetch_twse_disposal_stocks()
        _disp_tpex = fetch_tpex_disposal_stocks()
        _has_disposal_data = any([_att_list, _disp_twse, _disp_tpex])
        print(f"[主力偵測] 處置/注意股清單已抓取（注意{len(_att_list or [])}／"
              f"上市處置{len(_disp_twse or [])}／上櫃處置{len(_disp_tpex or [])}）。")
    except Exception as e:
        _has_disposal_data = False
        print(f"[主力偵測] 抓處置/注意股清單失敗（本次不套用這層硬地板）：{type(e).__name__}: {e}")

    # 流動性硬地板門檻：今日成交金額 < 此值就剔除（避免抓到根本沒量、
    # 買不太到也賣不太掉的股票）。可用環境變數覆蓋，預設1億(新台幣元)。
    _min_value = float(os.environ.get("SMART_MONEY_MIN_TRADING_VALUE") or str(1_0000_0000))

    candidates = []
    _floor_liquidity = _floor_disposal = 0

    def _sm_one(sym):
        # 處置/注意股硬地板（清單抓得到才套用，抓不到不因這層誤剔）
        if _has_disposal_data:
            _st = check_disposal_attention_status(sym, _att_list, _disp_twse, _disp_tpex)
            if _st.get("attention") or _st.get("disposal"):
                return ("disposal", None)
        r = detect_smart_money_patterns(sb, sym, trade_date=run_date)
        if not r["patterns"]:
            return ("none", None)
        # 流動性硬地板：成交金額算得出來且低於門檻→剔除（算不出來的
        # 不因為這層被剔，交給其他濾網，誠實不猜）
        _tv = r.get("trading_value")
        if _tv is not None and _tv < _min_value:
            return ("liquidity", None)
        return ("ok", r)

    # 【2026-10-05】逐檔偵測改為小量並行（SMART_MONEY_MAX_WORKERS，預設 6；1 = 舊的純序列），降低 Actions 分鐘。
    _sm_workers = int(os.environ.get("SMART_MONEY_MAX_WORKERS") or "6")
    _t_sm = time.time()
    for sym, _res, _exc in _parallel_map(_sm_one, pool, max_workers=_sm_workers, timeout=1800):
        if _exc is not None:
            print(f"[主力偵測] {sym} 判斷失敗：{type(_exc).__name__}: {_exc}")
            continue
        _kind, r = _res
        if _kind == "disposal":
            _floor_disposal += 1
        elif _kind == "liquidity":
            _floor_liquidity += 1
        elif _kind == "ok":
            candidates.append(r)
    print(f"[主力偵測] 逐檔偵測完成：{len(pool)}檔、並行{_sm_workers}、耗時{time.time() - _t_sm:.0f}秒")

    print(f"[主力偵測] 硬地板剔除：處置/注意{_floor_disposal}檔、流動性不足{_floor_liquidity}檔。")

    if not candidates:
        print(f"[主力偵測] {run_date} 掃描完成，{len(pool)}檔裡沒有任何一檔通過"
              f"四維度+硬地板。")
        _log_stage_run(sb, "smart_money_scan", run_date, executed_count=len(pool),
                      gate_status="normal",
                      note=f"{len(pool)}檔裡沒有任何一檔通過四維度+硬地板"
                           f"（處置/注意剔除{_floor_disposal}檔、流動性不足剔除{_floor_liquidity}檔）")
        return

    rows = [{
        "trade_date": run_date, "symbol": c["symbol"], "patterns": c["patterns"],
        "turnover_pct": c["turnover_pct"], "vol_ratio_5d": c["vol_ratio_5d"], "note": c["note"],
        # R97續15 enrich欄位
        "trading_value": c.get("trading_value"), "inst_net_5d": c.get("inst_net_5d"),
        "foreign_streak": c.get("foreign_streak"), "trust_streak": c.get("trust_streak"),
        "shares": c.get("shares"), "above_ma20": c.get("above_ma20"),
        "above_ma60": c.get("above_ma60"), "broke_20d_high": c.get("broke_20d_high"),
        "rev_yoy": c.get("rev_yoy"),
    } for c in candidates]
    try:
        sb.table("smart_money_candidates").delete().eq("trade_date", run_date).execute()
        sb.table("smart_money_candidates").upsert(rows, on_conflict="trade_date,symbol").execute()
    except Exception as e:
        print(f"[主力偵測] 寫入smart_money_candidates失敗：{type(e).__name__}: {e}")
        notify_telegram(f"⚠️ [{run_date}] 主力偵測掃描完成但寫入資料庫失敗：{e}")
        _log_stage_run(sb, "smart_money_scan", run_date, executed_count=len(pool),
                      gate_status="error", note=f"寫入smart_money_candidates失敗：{e}")
        return

    print(f"[主力偵測] {run_date} 掃描完成，{len(pool)}檔裡有{len(candidates)}檔符合。")
    _log_stage_run(sb, "smart_money_scan", run_date, picked_count=len(candidates),
                  executed_count=len(pool), gate_status="normal",
                  note=f"{len(pool)}檔裡有{len(candidates)}檔符合四維度+硬地板")

    # 依維度分類統計，推播摘要（只列前5檔避免訊息過長）
    by_pattern = {}
    for c in candidates:
        for p in c["patterns"]:
            by_pattern.setdefault(p, []).append(c["symbol"])
    lines = [f"🔍 [{run_date}] 主力偵測掃描完成，共{len(candidates)}檔符合："]
    # 【R98續2新增，總指揮官反映：Telegram通知只顯示代號沒有股名】
    # _info_rows開頭已經抓過，用既有的fetch_name_map()衍生對照表，
    # 不多打任何API。
    _name_map = fetch_name_map(_info_rows)
    for p, syms in by_pattern.items():
        _labeled = [f"{s} {_name_map.get(s, '')}".strip() for s in syms[:5]]
        preview = "、".join(_labeled) + ("..." if len(syms) > 5 else "")
        lines.append(f"・{p}（{len(syms)}檔）：{preview}")
    notify_telegram("\n".join(lines))


def _json_cfg(raw, default):
    """system_config 的 JSON 字串 → 物件；壞掉或空白一律回預設值（不讓單一設定壞掉整個階段）。"""
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
        return v if isinstance(v, type(default)) else default
    except (TypeError, ValueError):
        return default


ETF_COMP_BATCH = 300  # 待確認推播每次最多幾筆（2026-10-10 老闆指示：一天內全部推完，不再每天只推 40 筆）
_SOURCED_RATIO_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "etf_54c_sourced.json")


def _load_sourced_ratios():
    """讀 repo 內的『來源占比檔』（投信公告／官方頁面整理，每筆附來源網址）。檔不存在或格式壞 → 回 []，不影響排程。"""
    try:
        with open(_SOURCED_RATIO_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


_ISSUER_PDF_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "etf_issuer_pdfs.json")


def stage_etf_issuer_scan(sb):
    """【2026-10-10 老闆指示：全部一起做】夜間掃描投信公告：
    ① 逐一讀各投信公告列表（etf_issuer_crawl.LISTING_SOURCES，分頁），收收益分配相關 PDF 連結
    ② 另讀 etf_issuer_pdfs.json（人工登錄的代號＋網址）
    ③ 已掃過的網址不重抓（system_config.etf_issuer_seen_v1 記錄結果）
    ④ 每份 PDF：先過 robots.txt；公告內必須對到『恰好一檔』追蹤代號；解析組成／除息日／金額
    ⑤ 成功結果存 system_config.etf_issuer_scan_v1，由 etf_composition 併入（仍需 apply_sourced 驗證）。"""
    import etf_issuer_scan as IS
    import etf_issuer_crawl as IC
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        universe = sorted({str(r.get("symbol")) for r in (sb.table("etf_dividend_events").select("symbol").execute().data or [])
                           if r.get("symbol")})
        urls = {}   # url -> title
        list_fail = []
        per_src = {}   # 來源名稱 -> 本次列表找到的收益分配 PDF 數（診斷用）
        max_pages_cfg = int(get_config(sb, "etf_issuer_max_pages", "10") or 10)
        for src in IC.LISTING_SOURCES:
            pages = range(1, max(1, min(max_pages_cfg, src.get("max_pages", 1))) + 1) if "{page}" in src["url"] else [None]
            for pg in pages:
                page_url = src["url"].format(page=pg) if pg is not None else src["url"]
                try:
                    if not IS.robots_allows(page_url):
                        list_fail.append(f"{src['name']}:robots不允許")
                        break
                    r = requests.get(page_url, timeout=30)
                    if r.status_code != 200:
                        list_fail.append(f"{src['name']}:HTTP{r.status_code}")
                        break
                except requests.RequestException as e:
                    list_fail.append(f"{src['name']}:{type(e).__name__}")
                    break
                _all_pdf = IC.extract_links(r.text, page_url)
                found = [(u, t) for u, t in _all_pdf if IC.is_dividend_notice(t, u)]
                per_src[src["name"]] = f"HTTP{r.status_code}/PDF{len(_all_pdf)}/收益分配{len(found)}/{len(r.text)}字"
                if not found:
                    break
                for u, t in found:
                    urls.setdefault(u, t)
        for it in (_json_cfg(open(_ISSUER_PDF_FILE, encoding="utf-8").read() if os.path.exists(_ISSUER_PDF_FILE) else "[]", [])):
            if isinstance(it, dict) and it.get("url"):
                urls.setdefault(str(it["url"]), str(it.get("note") or it.get("symbol") or ""))
        seen = _json_cfg(get_config(sb, "etf_issuer_seen_v1", "{}"), {})
        results = _json_cfg(get_config(sb, "etf_issuer_scan_v1", "[]"), [])
        by_key = {f"{x.get('symbol')}|{x.get('ex_date')}": x for x in results if isinstance(x, dict)}
        # 基金名稱對應（etf_master.name）：代號對不到時才用名稱，且須恰好一檔
        name_map = {}
        try:
            for r in (sb.table("etf_master").select("symbol,name").execute().data or []):
                if r.get("symbol") and r.get("name"):
                    name_map[str(r["symbol"])] = str(r["name"])
        except Exception:  # noqa: BLE001
            name_map = {}
        new_ok, new_fail, cap = 0, 0, 300
        # 之前因『公告未對到』失敗的，名稱對應上線後會重試一次（其餘失敗原因不重抓）
        # 【2026-10-10 止血】『公告未對到』最多重試一次（以 retry1 標記）；標題含『系列』的多檔家族公告不下載
        todo = []
        for u in urls:
            st = str(seen.get(u, ""))
            if "系列" in str(urls[u]) and u not in seen:
                seen[u] = "skip:多檔家族公告（標題含系列）"
                continue
            if u not in seen:
                todo.append(u)
            elif st.startswith("fail:公告未對到") and not st.startswith("fail:公告未對到(retry1)"):
                todo.append(u)
        todo = todo[:cap]
        for u in todo:
            res, why = IS.scan_pdf_any(u, universe, name_map=name_map)
            if res:
                seen[u] = "ok"
            elif str(why).startswith("公告未對到"):
                seen[u] = f"fail:公告未對到(retry1){str(why)[5:]}"
            else:
                seen[u] = f"fail:{why}"
            if res:
                by_key[f"{res['symbol']}|{res['ex_date']}"] = res
                new_ok += 1
            else:
                new_fail += 1
        set_config(sb, "etf_issuer_seen_v1", json.dumps(seen, ensure_ascii=False))
        set_config(sb, "etf_issuer_scan_v1", json.dumps(list(by_key.values()), ensure_ascii=False))
        note = (f"列表PDF {len(urls)} 份（本次新掃 {len(todo)}：成功 {new_ok}、未採用 {new_fail}）；"
                f"累計可用 {len(by_key)} 筆｜各來源列表 PDF：{per_src}" + (f"；列表問題：{'；'.join(list_fail[:4])}" if list_fail else ""))
        _log_stage_run(sb, "etf_issuer_scan", run_date, picked_count=len(urls), executed_count=len(by_key),
                       gate_status="normal", note=note[:600])
        return note
    except Exception as e:  # noqa: BLE001
        err = f"投信公告掃描失敗：{type(e).__name__}: {e}"
        print(f"[IssuerScan] {err}")
        _log_stage_run(sb, "etf_issuer_scan", run_date, gate_status="error", note=err[:300])
        return err


def stage_factor_card_shadow(sb):
    """【2026-10-11 P7】戰卡（warcard_cache）分數 vs factor_snapshot 分數 影子紀錄＋累積評估。
    只讀兩張表；配對結果與評估存私有表 ui_selftest_reports（summary=factor_card_shadow:日期 / factor_card_shadow_eval），
    公開日誌只印數量。回補現存所有日期；≥5 個交易日且配對 ≥60 筆才標 ready。"""
    import factor_card_shadow as FS
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        # 【優化】不等每晚新增：一次回補 warcard_cache 還留著的所有日期（保留約 14 天），與同日 factor_snapshot 配對，
        # 次日報酬用 twse_market_snapshot 現成收盤價算，立刻就有樣本；之後每晚只增量。
        dates = sorted({r["trade_date"] for r in (sb.table("warcard_cache").select("trade_date").limit(5000).execute().data or [])})
        if not dates:
            _log_stage_run(sb, "factor_card_shadow", run_date, gate_status="skip", note="warcard_cache 無資料")
            return
        try:
            _lt = (sb.table("twse_market_snapshot").select("trade_date").gt("trading_value", 0)
                   .order("trade_date", desc=True).limit(1).execute().data or [{}])[0].get("trade_date")
        except Exception:  # noqa: BLE001
            _lt = None
        pairs, d, cards, facs = [], "", [], []
        for td in dates:
            d = FS.norm_date(td)
            cards = sb.table("warcard_cache").select("symbol,payload").eq("trade_date", td).execute().data or []
            facs = sb.table("factor_snapshot").select("symbol,total_score_default_weight").eq("trade_date", d).limit(5000).execute().data or []
            # 補算只在『戰卡日＝最新交易日』時做（補算用執行當下最新資料，日期錯位會汙染樣本）
            extra = []
            if bool(_lt) and str(_lt) == d:
                have = {str(r.get("symbol")) for r in facs}
                for r in cards[:30]:
                    sym = str(r.get("symbol"))
                    if sym in have:
                        continue
                    try:
                        sg = compute_full_signal_for(sym, sb=sb)
                    except Exception:  # noqa: BLE001
                        sg = None
                    if sg and isinstance(sg.get("score"), (int, float)):
                        extra.append({"symbol": sym, "total_score_default_weight": sg["score"]})
            pairs = FS.pair_scores(cards, list(facs) + extra)
            key = f"factor_card_shadow:{d}"
            sb.table("ui_selftest_reports").delete().eq("summary", key).execute()
            sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": key,
                                                    "report": {"date": d, "pairs": pairs, "n_cards": len(cards), "n_factor": len(facs)}}).execute()
        # 累積評估：每個已存日期，取該日與下一個有收盤價的交易日報酬
        saved = sb.table("ui_selftest_reports").select("summary,report").like("summary", "factor_card_shadow:%").limit(200).execute().data or []
        allp, days = [], 0
        for r in saved:
            rep = r.get("report") or {}
            dd, ps = rep.get("date"), rep.get("pairs") or []
            if not dd or not ps:
                continue
            nxt = (sb.table("twse_market_snapshot").select("trade_date").gt("trade_date", dd).gt("trading_value", 0)
                   .order("trade_date").limit(1).execute().data or [])
            if not nxt:
                continue
            syms = [x["symbol"] for x in ps]
            c0 = {x["symbol"]: x["close_price"] for x in (sb.table("twse_market_snapshot").select("symbol,close_price")
                  .eq("trade_date", dd).in_("symbol", syms).execute().data or []) if x.get("close_price")}
            c1 = {x["symbol"]: x["close_price"] for x in (sb.table("twse_market_snapshot").select("symbol,close_price")
                  .eq("trade_date", nxt[0]["trade_date"]).in_("symbol", syms).execute().data or []) if x.get("close_price")}
            got = 0
            for x in ps:
                a, b = c0.get(x["symbol"]), c1.get(x["symbol"])
                if a and b:
                    allp.append({**x, "ret": float(b) / float(a) - 1})
                    got += 1
            days += 1 if got else 0
        ev = FS.summarize(allp)
        ev.update({"days": days, "ready": bool(days >= 5 and ev["n"] >= 60)})
        sb.table("ui_selftest_reports").delete().eq("summary", "factor_card_shadow_eval").execute()
        sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "factor_card_shadow_eval", "report": ev}).execute()
        print(f"[factor_card_shadow] {d} 配對 {len(pairs)} 檔；累積 {days} 日、{ev['n']} 筆；可下結論={ev['ready']}")
        _log_stage_run(sb, "factor_card_shadow", run_date, picked_count=len(cards), executed_count=len(pairs),
                       gate_status="normal", note=f"配對 {len(pairs)}；累積 {days} 日/{ev['n']} 筆；ready={ev['ready']}")
    except Exception as e:  # noqa: BLE001  影子紀錄失敗不影響主流程
        err = f"{type(e).__name__}: {e}"
        print(f"[factor_card_shadow] 失敗：{err[:200]}")
        _log_stage_run(sb, "factor_card_shadow", run_date, gate_status="error", note=err[:300])


def stage_mops_gap_measure(sb):
    """【2026-11-15 盤中重訊缺口】每日量測：前一交易日盤中重訊數、涉及候選數、戰卡看不到的數。
    實作在 mops_gap_measure.py（可離線測試）；明細只寫私有表 ui_selftest_reports（mops_gap_daily:日期），公開日誌只印數量。只讀，不推播。"""
    import mops_gap_measure as MM
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        prev = _prev_trading_day(datetime.now(TAIPEI_TZ).date())
        if not prev:
            _log_stage_run(sb, "mops_gap_measure", run_date, gate_status="skip", note="找不到前一交易日")
            return
        day = prev.strftime("%Y-%m-%d")
        rep = MM.measure(sb, day)
        MM.save(sb, rep, os.environ.get("GITHUB_RUN_ID", ""))
        line = MM.public_line(rep)
        print(f"[mops_gap_measure] {day} {line}")
        _log_stage_run(sb, "mops_gap_measure", run_date, picked_count=rep["intraday_cand"], executed_count=rep["intraday_total"],
                       gate_status="normal", note=f"{day} {line}")
    except Exception as e:  # noqa: BLE001  量測失敗不影響主流程
        err = f"{type(e).__name__}: {e}"
        print(f"[mops_gap_measure] 失敗：{err[:200]}")
        _log_stage_run(sb, "mops_gap_measure", run_date, gate_status="error", note=err[:300])


def stage_tg_replay(sb):
    """【2026-11-15】Telegram 分流回放（唯讀）：近 30 天 tg_digest＋影子記錄餵 tg_policy.classify()，輸出三類則數與疑似誤殺清單。
    實作在 tg_replay.py；清單只寫私有表 ui_selftest_reports（summary=tg_replay），公開日誌只印數量。不改任何規則、不推播。"""
    import tg_replay as TR
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        items, cov = TR.load_from_db(sb, 30)
        res = TR.replay(items)
        TR.save(sb, res, cov, os.environ.get("GITHUB_RUN_ID", ""))
        line = TR.public_line(res, cov)
        print(f"[tg_replay] {line}")
        _log_stage_run(sb, "tg_replay", run_date, picked_count=res["n"], executed_count=len(res["suspects"]), gate_status="normal", note=line)
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
        print(f"[tg_replay] 失敗：{err[:200]}")
        _log_stage_run(sb, "tg_replay", run_date, gate_status="error", note=err[:300])


def stage_etf_issuer_probe(sb):
    """【2026-10-10 P5】只讀探測各投信網站：robots 是否允許、HTTP 狀態、頁面內 PDF／收益分配 PDF 連結數。
    不解析內容、不寫台帳；結果寫 system_run_log，供決定哪些投信值得寫解析器。robots 不允許就不送 GET。
    【2026-10-12 死規則5】清單中各投信的使用條款尚未逐家讀過，不得再以程式探測 → 停用；
    新增投信來源時，先以瀏覽器讀條款、寫進 etf_issuer_crawl 註解，再加入 LISTING_SOURCES。"""
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    if True:
        _log_stage_run(sb, "etf_issuer_probe", run_date, gate_status="blocked",
                       note="已停用：各投信使用條款未逐家查核（死規則5）；已查核可用者為富邦、第一金（etf_issuer_crawl）")
        print("[etf_issuer_probe] 已停用（死規則5：條款未逐家查核）")
        return
    import etf_issuer_scan as IS
    import etf_issuer_crawl as IC
    targets = [
        ("國泰", "https://www.cathaysite.com.tw/"),
        ("群益", "https://www.capitalfund.com.tw/service/news/1198"),
        ("玉山", "https://www.esunam.com/"),
        ("安聯", "https://tw.allianzgi.com/"),
        ("野村", "https://www.nomurafunds.com.tw/"),
        ("元大ETF", "https://www.yuantaetfs.com/"),
        ("第一金", "https://www.fsitc.com.tw/ImportantNotice.aspx"),
        ("復華", "https://www.fhtrust.com.tw/"),
        ("中信", "https://www.ctbcinvestments.com/"),
        ("統一", "https://www.ezmoney.com.tw/"),
        ("凱基", "https://www.kgifunds.com.tw/"),
        ("永豐", "https://sitc.sinopac.com/"),
        ("兆豐", "https://www.megafunds.com.tw/"),
        ("台新", "https://www.tsit.com.tw/"),
        ("大華", "https://www.cmoney.tw/"),
    ]
    out = []
    for name, url in targets:
        try:
            if not IS.robots_allows(url):
                out.append(f"{name}:robots不允許/無法讀取")
                continue
            r = requests.get(url, timeout=25, headers={"User-Agent": IS.AGENT})
            if r.status_code != 200:
                out.append(f"{name}:HTTP{r.status_code}")
                continue
            links = IC.extract_links(r.text, url)
            div = [1 for u, t in links if IC.is_dividend_notice(t, u)]
            out.append(f"{name}:可讀 PDF{len(links)}/收益分配{len(div)}")
        except requests.RequestException as e:
            out.append(f"{name}:{type(e).__name__}")
    note = "；".join(out)
    print(f"[IssuerProbe] {note}")
    _log_stage_run(sb, "etf_issuer_probe", run_date, picked_count=len(targets), executed_count=sum(1 for x in out if "可讀" in x),
                   gate_status="normal", note=note[:300])
    return note


def stage_etf_twse_scan(sb):
    """【2026-10-10 備案 B｜證交所 ETF e添富收益分配公告】全部投信的收益分配公告集中在證交所（官方、robots 允許）。
    每則公告有『預估收益分配組成占比』（股利所得／利息所得／收益平準金／資本利得…）。
    ① 逐頁讀 announcementList?type=distribution（新到舊）→ 收公告內頁連結
    ② 已掃過的不重抓（system_config.etf_twse_seen_v1）；每次最多 etf_twse_cap（預設 150）則；請求間隔 2 秒，遇限流立即停止
    ③ 解析（etf_twse_scan.parse_announcement）→ 除息日必須是該檔已知配息日、金額與 etf_dividend_events 相符才採用
    ④ 結果併入 system_config.etf_issuer_scan_v1，再由 etf_composition 走 apply_sourced 驗證。
    補完全部歷史後（列表走到底且沒有新的）設 etf_twse_done_v1=1，之後每晚只看前 15 頁。"""
    # 【2026-10-11 停用】證交所 ETF e添富『使用條款』第6條禁止以自動化裝置、指令碼、爬蟲等方式下載網站資料
    # （先前只查 robots.txt 而漏看使用條款，已更正）。依死規則不繞過網站條款，預設停用；
    # 僅在取得證交所同意並由老闆明確指示後，將 system_config.etf_twse_enabled 設為 1 才會執行。
    try:
        _en = str(get_config(sb, "etf_twse_enabled", "0")).strip()
    except Exception:  # noqa: BLE001
        _en = "0"
    if _en != "1":
        _log_stage_run(sb, "etf_twse_scan", datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d"), gate_status="blocked",
                       note="已停用：證交所 e添富使用條款第6條禁止自動化下載")
        print("[etf_twse_scan] 已停用（使用條款禁止自動化下載）")
        return
    import etf_issuer_scan as IS
    import etf_twse_scan as TS
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        if not IS.robots_allows(TS.LIST_URL.format(offset=0)):
            note = "證交所 robots.txt 不允許或無法讀取，未抓"
            _log_stage_run(sb, "etf_twse_scan", run_date, gate_status="blocked", note=note)
            return note
        events, off = [], 0
        while True:
            r = (sb.table("etf_dividend_events").select("symbol,ex_date,cash_per_unit")
                 .range(off, off + 999).execute().data or [])
            events += r
            if len(r) < 1000:
                break
            off += 1000
        ex_known, cash_by = {}, {}
        for e in events:
            sym, exd = str(e.get("symbol") or ""), str(e.get("ex_date") or "")[:10]
            ex_known.setdefault(sym, set()).add(exd)
            try:
                cash_by[(sym, exd)] = float(e.get("cash_per_unit"))
            except (TypeError, ValueError):
                pass
        seen = _json_cfg(get_config(sb, "etf_twse_seen_v1", "{}"), {})
        # 暫時性失敗（限流、下載錯誤）不算已掃：清掉讓這次重試
        seen = {u: v for u, v in seen.items() if not str(v).startswith(("fail:HTTP", "fail:下載"))}
        import collections as _co
        fund_cnt, fund_ok = _co.Counter(), set()
        for _u, _v in seen.items():
            _m = re.search(r"[?&]fund=([0-9A-Za-z]+)", _u)
            if not _m:
                continue
            if str(_v) == "ok":
                fund_ok.add(_m.group(1))
            if str(_v) == "ok" or str(_v).startswith("fail:公告沒有"):
                fund_cnt[_m.group(1)] += 1
        # 還沒有任何『有組成』公告的檔：之前因『每檔最新3則』被略過的較舊公告重新開放（上限 8 則），因為評價結果公告沒有組成、實際配發公告才有
        seen = {u: v for u, v in seen.items()
                if not (str(v).startswith("skip:較舊") and (re.search(r"[?&]fund=([0-9A-Za-z]+)", u) or [None, None])[1] not in fund_ok)}
        done = str(get_config(sb, "etf_twse_done_v1", "0")) == "1"
        cap = max(20, int(get_config(sb, "etf_twse_cap", "150") or 150))
        max_pages = 15 if done else int(get_config(sb, "etf_twse_max_pages", "120") or 120)
        hdr = {"User-Agent": IS.AGENT}
        todo, reached_end, list_fail, pages, cap_hit = [], False, "", 0, False
        for pg in range(max_pages):
            try:
                r = requests.get(TS.LIST_URL.format(offset=pg * 10), timeout=30, headers=hdr)
            except requests.RequestException as e:
                list_fail = f"列表:{type(e).__name__}"
                break
            if r.status_code != 200:
                list_fail = f"列表:HTTP{r.status_code}（可能限流，下次續跑）"
                break
            links = TS.extract_announcement_links(r.text)
            pages += 1
            if not links:
                reached_end = True
                if pg == 0:
                    list_fail = "列表第1頁沒有公告連結（頁面可能需 JS 渲染）"
                break
            for u, f in links:
                if u in seen or (u, f) in todo:
                    continue
                if not done and fund_cnt[f] >= (3 if f in fund_ok else 8):   # 回補：已有組成的檔取最新3則，還沒有的最多8則
                    seen[u] = "skip:較舊（回補每檔上限）"
                    continue
                fund_cnt[f] += 1
                todo.append((u, f))
            if len(todo) >= cap:
                cap_hit = True
                break
            time.sleep(1.0)
        results = _json_cfg(get_config(sb, "etf_issuer_scan_v1", "[]"), [])
        by_key = {f"{x.get('symbol')}|{x.get('ex_date')}": x for x in results if isinstance(x, dict)}
        this_run, ok, nocomp, rej, defer = set(), 0, 0, 0, 0
        for u, f in todo[:cap]:
            try:
                rr = requests.get(u, timeout=30, headers=hdr)
            except requests.RequestException as e:
                list_fail = f"下載:{type(e).__name__}，已停止，下次續跑"
                break
            if rr.status_code != 200:     # 限流（307/403/429/503…）：立刻停止，不繞過，下次續跑
                list_fail = f"證交所回 HTTP{rr.status_code}（限流），已停止，下次續跑"
                break
            res, why = TS.parse_announcement(rr.text, f, u)
            if res is None:
                seen[u] = f"fail:{why}"
                nocomp += 1
            elif f not in ex_known:
                seen[u] = "skip:非追蹤範圍（無配息事件）"
                rej += 1
            elif res["ex_date"] not in ex_known[f]:
                defer += 1      # 事件表尚未收到這個除息日：不標記已掃，下次再試
            elif res.get("amount") is not None and (f, res["ex_date"]) in cash_by and abs(res["amount"] - cash_by[(f, res["ex_date"])]) > 0.0011:
                seen[u] = f"fail:金額對不上（公告{res['amount']}／事件{cash_by[(f, res['ex_date'])]}）"
                rej += 1
            else:
                key = f"{f}|{res['ex_date']}"
                if key not in this_run:        # 列表新到舊：同一檔同除息日以最新一則為準
                    by_key[key] = res
                    this_run.add(key)
                seen[u] = "ok"
                ok += 1
            time.sleep(2.0)
        complete = (not cap_hit) and not list_fail and not any(u not in seen for u, _ in todo)
        if complete and not done:      # 回補範圍列完且全數處理完 → 之後每晚只看前 15 頁
            set_config(sb, "etf_twse_done_v1", "1")
        set_config(sb, "etf_twse_seen_v1", json.dumps(seen, ensure_ascii=False))
        set_config(sb, "etf_issuer_scan_v1", json.dumps(list(by_key.values()), ensure_ascii=False))
        note = (f"讀 {pages} 頁；本次掃 {len(todo[:cap])} 則：採用 {ok}、無組成 {nocomp}、退回 {rej}、待事件表 {defer}；"
                f"累計可用 {len(by_key)} 筆、已掃 {len(seen)} 則" + ("；回補完成" if complete else "")
                + (f"；{list_fail}" if list_fail else ""))
        _log_stage_run(sb, "etf_twse_scan", run_date, picked_count=len(todo[:cap]), executed_count=ok,
                       gate_status="normal", note=note[:300])
        return note
    except Exception as e:  # noqa: BLE001
        err = f"證交所公告掃描失敗：{type(e).__name__}: {e}"
        print(f"[TwseScan] {err}")
        _log_stage_run(sb, "etf_twse_scan", run_date, gate_status="error", note=err[:300])
        return err


def stage_etf_price_sync(sb):
    """【P5 資料｜2026-10-12，老闆確認 FinMind 條款允許程式化取用】每日收盤後同步（bundle_evening 內執行）：
    公司行為（分割、下市，各 1 次）→ ETF 日收盤（TaiwanStockPrice，未還原）→ 配息（TaiwanStockDividendResult，每檔每 7 天、每日上限 70 檔）。
    實作在 etf_price_sync.py（可離線測試）；FinMind 呼叫走 _finmind_get（多 token 輪替與額度追蹤）。"""
    today = datetime.now(TAIPEI_TZ).date()
    try:
        import etf_price_sync
        msg, summ = etf_price_sync.run_all(sb, _finmind_get, today=today)
        print(f"[ETF股價] {msg}")
        p_, d_ = summ.get("price", {}), summ.get("dividend", {})
        for item in (p_.get("rejected", []) + d_.get("rejected", []))[:10]:
            print(f"[ETF股價] 退回：{item}")
        bad = p_.get("stopped_early") or d_.get("stopped_early") or p_.get("errors") or d_.get("errors")
        _log_stage_run(sb, "etf_price_sync", today.strftime("%Y-%m-%d"),
                       picked_count=int(p_.get("symbols", 0)), executed_count=int(p_.get("rows_written", 0)),
                       gate_status="warning" if bad else "normal", note=msg[:900])
        return msg
    except Exception as e:
        err = f"ETF股價同步失敗：{type(e).__name__}: {e}"
        print(f"[ETF股價] {err}")
        _log_stage_run(sb, "etf_price_sync", today.strftime("%Y-%m-%d"), gate_status="error", note=err[:300])
        notify_telegram(f"⚠️ {err}")
        return err


def stage_ex_div_fill_sync(sb):
    """【2026-10-16】查11 除權息尋寶雷達的「近 5 年填息回測」：對最近一次隔夜掃描命中查11的股票，
    補算每次除息是否填息、多久填息（FinMind 未還原股價＋除權息結果，免費方案）。
    每檔 30 天內不重算、每次上限 150 檔；結果存 system_config（ex_div_fill_v1:代號），網頁端直接讀。
    實作在 ex_dividend_fill.py（可離線測試）。bundle_evening 內執行。"""
    today = datetime.now(TAIPEI_TZ).date()
    run_date = today.strftime("%Y-%m-%d")
    try:
        import ex_dividend_fill as XF
        last = (sb.table("overnight_scan_results").select("scan_date").order("scan_date", desc=True)
                .limit(1).execute().data) or []
        if not last:
            msg = "沒有隔夜掃描結果，略過填息回測"
            _log_stage_run(sb, "ex_div_fill_sync", run_date, gate_status="normal", note=msg)
            return msg
        rows = (sb.table("overnight_scan_results").select("symbol,matched_commands")
                .eq("scan_date", last[0]["scan_date"]).execute().data) or []
        syms = [r["symbol"] for r in rows
                if any("查11" in str(c) for c in (r.get("matched_commands") or []))]
        # 【2026-10-16】除息前觀察清單（官方預告表、未來 45 天內）的股票優先補算填息紀錄
        try:
            _up = (sb.table("official_open_data").select("symbol").eq("dataset", "exdiv_upcoming")
                   .gte("data_date", run_date).lte("data_date", (today + timedelta(days=45)).isoformat())
                   .execute().data) or []
            _up_syms = [u["symbol"] for u in _up]
            syms = list(dict.fromkeys(_up_syms + syms))
        except Exception as _ue:
            print(f"[填息回測] 讀除息預告失敗，只算查11命中股：{type(_ue).__name__}")
        msg, summ = XF.sync(sb, _finmind_get, syms, today=today)
        msg = f"查11填息回測（掃描日{last[0]['scan_date']}）：{msg}"
        print(f"[填息回測] {msg}")
        bad = summ.get("stopped_early") or summ.get("errors")
        _log_stage_run(sb, "ex_div_fill_sync", run_date, picked_count=int(summ.get("due", 0)),
                       executed_count=int(summ.get("ok", 0)),
                       gate_status="warning" if bad else "normal", note=msg[:900])
        return msg
    except Exception as e:
        err = f"查11填息回測失敗：{type(e).__name__}: {e}"
        print(f"[填息回測] {err}")
        _log_stage_run(sb, "ex_div_fill_sync", run_date, gate_status="error", note=err[:300])
        return err


def stage_finmind_quota_probe(sb):
    """【2026-10-12】用 FinMind 官方 user_info 端點查各 token 本期用量，寫進 system_run_log（只記『第幾組：已用／上限』，不印 token）。
    排在 bundle_evening 結尾（晚間尖峰後）與 bundle_late；任一組 ≥80% 推播提醒。實作在 finmind_quota.py（可離線測試）。"""
    today = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        import finmind_quota as FQ

        def _get(url, headers):
            r = requests.get(url, headers=headers, timeout=15)
            try:
                return r.status_code, r.json()
            except ValueError:
                return r.status_code, None
        rows = FQ.probe(FQ.split_tokens(os.environ.get("FINMIND_TOKEN", "")), _get)
        msg, hot = FQ.summarize(rows)
        print(f"[FinMind額度] {msg}")
        _log_stage_run(sb, "finmind_quota_probe", today, picked_count=len(rows),
                       executed_count=sum(r["used"] or 0 for r in rows if r["ok"]),
                       gate_status="warning" if hot or not all(r["ok"] for r in rows) else "normal", note=msg[:900])
        if hot:
            notify_telegram(f"⚠️ {msg}")
        return msg
    except Exception as e:
        err = f"FinMind 額度探測失敗：{type(e).__name__}"
        print(f"[FinMind額度] {err}")
        _log_stage_run(sb, "finmind_quota_probe", today, gate_status="error", note=err)
        return err


def stage_taiex_close_sync(sb):
    """【2026-10-19 老闆：HUD 大盤數字和今天收盤不符】證交所開放資料（MI_INDEX／FMTQIK）當天收盤後仍是前一交易日，
    網頁即時層又偶爾失敗而退回舊資料。這裡用永豐金 Shioaji（IX0001）在收盤後（及盤中）取加權指數，驗證後寫入
    system_config「taiex_last」，網頁在即時層失敗時先讀這筆（日期＝今天才用），不再顯示舊日期。
    驗證（死規則 1）：①價格需為正且與資料庫最近一次已知收盤差 ≤12%；②漲跌點／漲跌幅互相吻合（容差 0.06 個百分點）；
    ③13:30 後才標 final。驗證不過不寫、只印原因。"""
    now = datetime.now(TAIPEI_TZ)
    today = now.strftime("%Y-%m-%d")
    try:
        sj_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
        sj_secret = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
        if not (sj_key and sj_secret):
            print("[大盤收盤同步] 沒有 Shioaji 金鑰，略過")
            _log_stage_run(sb, "taiex_close_sync", today, gate_status="warning", note="no_key")
            return "no_key"
        # fetch_live_quotes_resilient 在收盤後會略過永豐金備援（只回 {}），所以這裡直接查快照
        live = fetch_shioaji_snapshot(["t00"], sj_key, sj_secret)
        q = (live or {}).get("t00")
        # 驗證快照日期：Shioaji ts 為「台北當地時間當成 UTC」的奈秒；非今天（休市日／尚未開盤）就不當今天的值寫入
        _snap_date = None
        try:
            if q and q.get("raw_ts"):
                _snap_date = datetime.fromtimestamp(q["raw_ts"] / 1e9, tz=timezone.utc).strftime("%Y-%m-%d")
        except Exception:
            _snap_date = None
        if q and _snap_date != today:
            print(f"[大盤收盤同步] 快照日期 {_snap_date} 不是今天，不寫入")
            _log_stage_run(sb, "taiex_close_sync", today, gate_status="warning", note=f"snap_date={_snap_date}")
            return "stale"
        if not q or q.get("price") is None or q.get("change_pct") is None or q.get("change_pt") is None:
            print("[大盤收盤同步] 取不到加權指數（Shioaji 無資料）")
            _log_stage_run(sb, "taiex_close_sync", today, gate_status="warning", note="no_data")
            return "no_data"
        price, pt, pct = float(q["price"]), float(q["change_pt"]), float(q["change_pct"])
        prev = price - pt
        if not (price > 0 and prev > 0):
            print("[大盤收盤同步] 驗證不過：價格或前收非正")
            _log_stage_run(sb, "taiex_close_sync", today, gate_status="warning", note="bad_price")
            return "bad"
        if abs(pt / prev * 100 - pct) > 0.06:
            print(f"[大盤收盤同步] 驗證不過：漲跌點與漲跌幅不吻合（{pt / prev * 100:.2f} vs {pct:.2f}）")
            _log_stage_run(sb, "taiex_close_sync", today, gate_status="warning", note="pt_pct_mismatch")
            return "bad"
        last = None
        try:
            r = sb.table("system_config").select("config_value").eq("config_key", "taiex_last").limit(1).execute().data
            if r:
                last = json.loads(r[0]["config_value"])
        except Exception:
            last = None
        if last and last.get("date") != today and last.get("close"):
            if abs(price / float(last["close"]) - 1) > 0.12:
                print("[大盤收盤同步] 驗證不過：與前次收盤差超過 12%")
                _log_stage_run(sb, "taiex_close_sync", today, gate_status="warning", note="jump_over_12pct")
                return "bad"
        final = now.hour * 60 + now.minute >= 13 * 60 + 30
        payload = {"date": today, "close": round(price, 2), "change_pt": round(pt, 2), "change_pct": round(pct, 2),
                   "time": q.get("time") or now.strftime("%H:%M:%S"), "final": bool(final), "src": "shioaji_IX0001",
                   "saved_at": now.isoformat(timespec="seconds")}
        # 已經存了今天的 final 值就不讓盤中值覆蓋
        if last and last.get("date") == today and last.get("final") and not final:
            print("[大盤收盤同步] 今天已有收盤值，略過盤中值")
            return "kept"
        sb.table("system_config").upsert({"config_key": "taiex_last", "config_value": json.dumps(payload, ensure_ascii=False)},
                                         on_conflict="config_key").execute()
        print(f"[大盤收盤同步] 已寫入 {today} {'收盤' if final else '盤中'}值（驗證通過）")
        _log_stage_run(sb, "taiex_close_sync", today, picked_count=1, executed_count=1, note=f"final={final}")
        return "ok"
    except Exception as e:
        print(f"[大盤收盤同步] 失敗：{type(e).__name__}")
        _log_stage_run(sb, "taiex_close_sync", today, gate_status="error", note=type(e).__name__)
        return "error"


def stage_diag_p5_real(sb):
    """【2026-10-12】P5 股債配置：用資料庫真實資料（etf_price_daily、etf_dividend_result、官方分割）跑 ETF 分頁同一套引擎。
    DIAG_SYMBOL＝'股票代號,債券代號'（預設 0050,00679B）。結果寫 ui_selftest_reports（diag_p5_real:…），只手動觸發。"""
    import etf_portfolio as PF
    import etf_price_sync as PS
    today = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    parts = [x.strip().upper() for x in (os.environ.get("DIAG_SYMBOL") or "0050,00679B").split(",") if x.strip()]
    stock, bond = (parts + ["0050", "00679B"])[:2] if len(parts) >= 2 else ("0050", "00679B")

    def _prices(sym):
        out, off = [], 0
        while True:
            rows = (sb.table("etf_price_daily").select("trade_date,close").eq("symbol", sym)
                    .order("trade_date").range(off, off + 999).execute().data) or []
            out += [(str(r["trade_date"])[:10], float(r["close"])) for r in rows]
            if len(rows) < 1000:
                return out
            off += 1000

    def _divs(sym):
        rows = (sb.table("etf_dividend_result").select("ex_date,cash").eq("symbol", sym)
                .order("ex_date").range(0, 999).execute().data) or []
        return [(str(r["ex_date"])[:10], float(r["cash"])) for r in rows]

    corp = PS._cfg_get(sb, PS.CORP_KEY, {})
    rep = {"kind": "diag_p5_real", "stock": stock, "bond": bond, "symbols": {}}
    monthly = {}
    for sym in (stock, bond):
        px, dv = _prices(sym), _divs(sym)
        sp = [(x["date"], float(x["factor"])) for x in (corp.get("splits") or []) if x.get("symbol") == sym]
        monthly[sym] = PF.monthly_returns(PF.total_return_daily(px, dv, splits=sp)) if len(px) >= 2 else {}
        price_only = PF.monthly_returns(PF.total_return_daily(px, [], splits=sp)) if len(px) >= 2 else {}
        rep["symbols"][sym] = {"price_rows": len(px), "first": px[0][0] if px else "", "last": px[-1][0] if px else "",
                               "dividends": len(dv), "splits": sp, "unexplained_breaks": PF.count_breaks(px, splits=sp),
                               "total_return": PF._metrics(list(monthly[sym][m] for m in sorted(monthly[sym]))),
                               "price_only": PF._metrics(list(price_only[m] for m in sorted(price_only)))}
    for w in (0.6, 1.0, 0.0):
        r = PF.mix_backtest(monthly[stock], monthly[bond], w)
        rep[f"mix_{int(w * 100)}"] = {"period": r["period"], "metrics": r["mix"]}
    m60 = rep["mix_60"]["metrics"]
    msg = (f"P5 實資料：{stock} 60%／{bond} 40%，{(rep['mix_60']['period'] or {}).get('start')}～{(rep['mix_60']['period'] or {}).get('end')}，"
           f"{m60.get('months')} 個月；年化 {m60.get('cagr_pct')}%、波動 {m60.get('vol_pct')}%、MDD {m60.get('mdd_pct')}%｜"
           + "；".join(f"{k} 配息 {v['dividends']} 筆、官方分割 {len(v['splits'])}、未解釋跳動 {v['unexplained_breaks']}、"
                      f"含息年化 {v['total_return'].get('cagr_pct')}%／價格年化 {v['price_only'].get('cagr_pct')}%"
                      for k, v in rep["symbols"].items()))
    print(f"[P5實資料] {msg}")
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""),
                                            "summary": f"diag_p5_real:{stock}/{bond}", "report": rep}).execute()
    _log_stage_run(sb, "diag_p5_real", today, picked_count=2, executed_count=int(m60.get("months") or 0),
                   gate_status="normal", note=msg[:900])
    return msg


def stage_etf_price_qc_scan(sb):
    """【2026-10-13】ETF 價格大幅跳動「先確認、再標記」實資料盤點（只手動觸發）。
    讀 etf_price_jumps、官方分割、除息、etf_price_qc、持股資料（判斷國外成分），用與 ETF 分頁相同的分類器統計各類數量。
    公開日誌只印數量；待確認清單（代號、日期、幅度、缺的依據）存私有表 ui_selftest_reports（summary=etf_price_qc_scan）。"""
    import etf_core as E
    import etf_qc as QC
    today = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    master = (sb.table("etf_master").select("symbol,name").range(0, 1999).execute().data) or []
    wide = {m["symbol"] for m in master if m.get("symbol") and (E.etf_kind(m["symbol"], m.get("name") or "") == "lev" or E.is_foreign(m.get("name") or ""))}
    ctx, jr = QC.load_ctx(sb, wide=wide)
    summ = QC.summarize(jr, ctx)
    n_pend = sum(len(v) for v in summ["pending"].values())
    msg = (f"ETF 價格跳動盤點：共 {summ['total']} 次；" + "、".join(f"{k} {v}" for k, v in sorted(summ["by_status"].items()))
           + f"；仍待確認 {n_pend} 次／{len(summ['pending'])} 檔；人工查證登錄 {len(ctx['qc'])} 筆")
    print(f"[ETF價格查證] {msg}")
    rep = {"kind": "etf_price_qc_scan", "by_status": summ["by_status"], "pending": summ["pending"], "qc_rows": len(ctx["qc"])}
    sb.table("ui_selftest_reports").delete().eq("summary", "etf_price_qc_scan").execute()
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "etf_price_qc_scan", "report": rep}).execute()
    _log_stage_run(sb, "etf_price_qc_scan", today, picked_count=len(summ["pending"]), executed_count=summ["total"],
                   gate_status="normal", note=msg[:900])
    return msg


def stage_etf_gap_probe(sb):
    """【2026-10-13】ETF 日線「空檔」診斷（只手動觸發）：空檔是缺資料，還是冷門 ETF 根本沒成交？
    對資料庫有 >14 天空檔的 ETF，重新向 FinMind 取 TaiwanStockPrice 原始資料（含 0 占位列與成交量），
    與 etf_price_daily 比對。公開日誌只印數量；各段明細存私有表 ui_selftest_reports（summary=etf_gap_probe）。
    預設只查「還沒確認過的新空檔」（沒有就略過，不花 FinMind 額度），排進 bundle_evening 每晚跑；
    環境變數 GAP_SYMBOLS 可指定代號（逗號分隔）、GAP_FORCE=1 強制重查全部有空檔的代號。"""
    import etf_price_sync as P
    import etf_qc as QC
    today = datetime.now(TAIPEI_TZ).date()
    # 用檢視 etf_price_gaps 讀「>14 天的空檔」（很小），不把 32 萬列日線讀回來
    gap_rows, off = [], 0
    while True:
        r = sb.table("etf_price_gaps").select("symbol,prev_date,next_date").range(off, off + 999).execute().data or []
        gap_rows += r
        if len(r) < 1000:
            break
        off += 1000
    nt_ctx = QC.build_ctx(no_trade=QC.load_no_trade(sb))
    uncovered = sorted({g["symbol"] for g in gap_rows
                        if not QC.no_trade_covers(nt_ctx, g["symbol"], g["prev_date"], g["next_date"])})
    want = [x.strip().upper() for x in os.environ.get("GAP_SYMBOLS", "").split(",") if x.strip()]
    force = bool(want) or os.environ.get("GAP_FORCE", "") == "1"
    if not want:
        want = uncovered if not force else sorted({g["symbol"] for g in gap_rows})
    if not want:
        msg = f"ETF 日線空檔診斷：{len(gap_rows)} 段空檔都已確認過（沒成交），沒有新空檔，略過"
        print(f"[ETF空檔診斷] {msg}")
        _log_stage_run(sb, "etf_gap_probe", today.strftime("%Y-%m-%d"), picked_count=0, executed_count=0,
                       gate_status="normal", note=msg[:900])
        return msg
    by = {}
    for sym in want:
        ds, off = [], 0
        while True:
            r = (sb.table("etf_price_daily").select("trade_date").eq("symbol", sym).order("trade_date")
                 .range(off, off + 999).execute().data or [])
            ds += [str(x["trade_date"])[:10] for x in r]
            if len(r) < 1000:
                break
            off += 1000
        by[sym] = ds
    out, errors = {}, 0
    start = (today - timedelta(days=365 * P.BACKFILL_YEARS + 10)).isoformat()
    for sym in want:
        raw, kind = P._fetch_data(_finmind_get, {"dataset": P.DATASET, "data_id": sym, "start_date": start, "end_date": today.isoformat()})
        if kind == "error":
            errors += 1
            out[sym] = {"error": str(raw)[:160]}
            continue
        out[sym] = QC.gap_probe(raw if kind == "ok" else [], by.get(sym, []))
        time.sleep(P.PACING_SEC)
    # 空檔內 0 日有價、且有 0 占位列 → 寫入「已確認沒成交」；只要有一日有價就不寫（那是真缺資料）
    confirmed = {}
    for sym, v in out.items():
        segs = [{"from": g["from"], "to": g["to"], "days": g["days"], "placeholder_days": g["raw_placeholder_inside"]}
                for g in v.get("gaps", []) if g["raw_positive_inside"] == 0 and g["raw_placeholder_inside"] > 0]
        if segs:
            confirmed[sym] = {"segments": segs, "checked": today.strftime("%Y-%m-%d"),
                              "source": "FinMind TaiwanStockPrice 空檔內逐日收盤0、成交量0的占位列，0 日有價"}
    # 與既有紀錄合併：只更新這次查詢成功的代號（查詢失敗的代號保留原有確認，不被洗掉）
    merged = QC.load_no_trade(sb)
    for sym, v in out.items():
        if "error" not in v:
            merged.pop(sym, None)
    merged.update(confirmed)
    set_config(sb, QC.NO_TRADE_KEY, json.dumps(merged, ensure_ascii=False))
    tot_gaps = sum(len(v.get("gaps", [])) for v in out.values())
    tot_pos = sum(g["raw_positive_inside"] for v in out.values() for g in v.get("gaps", []))
    tot_ph = sum(g["raw_placeholder_inside"] for v in out.values() for g in v.get("gaps", []))
    miss = sum(v.get("positive_not_in_db", 0) for v in out.values())
    msg = (f"ETF 日線空檔診斷：{len(want)} 檔、{tot_gaps} 段空檔；空檔內 FinMind 有價日 {tot_pos}、0 占位日 {tot_ph}；"
           f"原始有價但資料庫沒有的日期 {miss}；確認為沒成交的段數 {sum(len(v['segments']) for v in confirmed.values())}；查詢失敗 {errors} 檔")
    print(f"[ETF空檔診斷] {msg}")
    sb.table("ui_selftest_reports").delete().eq("summary", "etf_gap_probe").execute()
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "etf_gap_probe",
                                            "report": {"kind": "etf_gap_probe", "symbols": out}}).execute()
    _log_stage_run(sb, "etf_gap_probe", today.strftime("%Y-%m-%d"), picked_count=len(want), executed_count=tot_gaps,
                   gate_status="normal" if not errors else "partial", note=msg[:900])
    return msg


def stage_diag_live_quotes(sb):
    """【2026-10-12】MIS 依證交所條款停用後，實測「永豐金取代」整條即時報價路徑（含加權指數 t00）。
    只手動觸發；公開日誌只印數量與來源，報價明細寫 ui_selftest_reports（diag_live_quotes:…）。"""
    sj_key = (os.environ.get("SHIOAJI_API_KEY") or "").strip()
    sj_secret = (os.environ.get("SHIOAJI_SECRET_KEY") or "").strip()
    now = datetime.now(TAIPEI_TZ)
    pairs = [("2330", "tse"), ("2317", "tse"), ("0050", "tse"), ("6488", "otc"), ("t00", "tse")]
    import warroom_core as _W
    rep = {"kind": "diag_live_quotes", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "mis_allowed": _W.MIS_ALLOWED,
           "keys_set": bool(sj_key and sj_secret), "in_session": _W.is_twse_trading_session_now()}
    try:
        live, diag = _W.fetch_live_quotes_resilient(pairs, sj_key, sj_secret, circuit_breaker_enabled=False)
        rep["quotes"] = {k: {f: v.get(f) for f in ("price", "change_pt", "change_pct", "time", "source", "volume_cum", "bids", "asks")}
                         for k, v in live.items()}
        rep["diag"] = {k: diag.get(k) for k in ("mis_disabled_terms", "mis_circuit_open", "retry_count",
                                                 "mass_no_trade", "no_trade_ratio", "skipped_fallback_market_closed",
                                                 "mis_success_count", "mis_attempted_count")}
        rep["checks"] = {
            "t00_ok": bool(live.get("t00", {}).get("price")) and live.get("t00", {}).get("change_pt") is not None,
            "t00_sign_consistent": (live.get("t00", {}).get("change_pt") or 0) * (live.get("t00", {}).get("change_pct") or 0) >= 0,
            "stocks_ok": sum(1 for s, _ in pairs if s != "t00" and live.get(s, {}).get("price")),
            "book_ok": sum(1 for s, _ in pairs if s != "t00" and live.get(s, {}).get("bids") and live.get(s, {}).get("asks")),
            "mis_calls": diag.get("mis_attempted_count") if not diag.get("mis_circuit_open") else 0,
        }
        status = "normal" if rep["checks"]["t00_ok"] and rep["checks"]["stocks_ok"] >= 3 else "partial"
    except Exception as e:
        rep["error"] = f"{type(e).__name__}: {e}"[:300]
        status = "error"
    c = rep.get("checks", {})
    msg = (f"即時報價（MIS 停用、永豐金取代）：盤中={rep['in_session']}｜金鑰={'有' if rep['keys_set'] else '無'}｜"
           f"個股 {c.get('stocks_ok', 0)}/4、加權指數 {'有' if c.get('t00_ok') else '無'}、指數方向一致 {c.get('t00_sign_consistent')}｜"
           f"MIS 呼叫 {c.get('mis_calls', 0)}" + (f"｜錯誤 {rep['error']}" if rep.get("error") else ""))
    print(f"[即時報價診斷] {msg}")
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""),
                                            "summary": f"diag_live_quotes:{status}", "report": rep}).execute()
    _log_stage_run(sb, "diag_live_quotes", now.strftime("%Y-%m-%d"), picked_count=len(pairs),
                   executed_count=int(c.get("stocks_ok", 0)) + (1 if c.get("t00_ok") else 0),
                   gate_status=status, note=msg[:900])
    return msg


def stage_b4_macd_backfill(sb):
    """【2026-10-12｜B4｜死規則 4 回補式】用永豐金歷史 1 分K（api.kbars 區間查詢，每檔 1 次）回補近 ~30 個交易日，
    合成 15／60 分K 後檢定盤中 MACD 金叉／死叉的當日／次日超額報酬。只查行情、不下單；請在收盤後手動觸發。
    結果寫私有表 ui_selftest_reports（b4_macd_backfill:…），公開日誌只印數量。"""
    import intraday_macd_bt as MB
    now = datetime.now(TAIPEI_TZ)
    rep = {"kind": "b4_macd_backfill", "at": now.strftime("%Y-%m-%d %H:%M:%S")}
    n_basket = int(get_config(sb, "b4_basket", "150") or 150)
    try:
        last = (sb.table("twse_market_snapshot").select("trade_date").not_.is_("trading_value", "null")   # 【2026-10-17】避開成交值全空的日子（DESC 排序 NULL 在前＝隨機母體）
                .order("trade_date", desc=True).limit(1).execute().data or [{}])[0].get("trade_date")
        rows = (sb.table("twse_market_snapshot").select("symbol,trading_value").eq("trade_date", last)
                .order("trading_value", desc=True).limit(600).execute().data) or []
        basket = [r["symbol"] for r in rows if str(r.get("symbol", "")).isdigit() and len(str(r["symbol"])) == 4
                  and not str(r["symbol"]).startswith("00")][:n_basket]
        rep["basket_date"], rep["basket_n"] = last, len(basket)
        api = _wc.open_shioaji_readonly(os.environ.get("SHIOAJI_API_KEY", "").strip(), os.environ.get("SHIOAJI_SECRET_KEY", "").strip())
        if api is None:
            raise RuntimeError("Shioaji 登入失敗")
        start = (now - timedelta(days=48)).strftime("%Y-%m-%d")
        end = now.strftime("%Y-%m-%d")
        per15, per60, got, errs, nrows = {}, {}, 0, [], 0
        raw_by_day, kept_by_day, raw_total, tod_hist, sample_ts = {}, {}, 0, {}, []
        try:
            for sym in basket:
                try:
                    c = api.Contracts.Stocks[sym]
                    kb = api.kbars(c, start=start, end=end, timeout=30000)
                    ts, op, hi, lo, cl, vo = (list(getattr(kb, k, []) or []) for k in ("ts", "Open", "High", "Low", "Close", "Volume"))
                    mrows = [{"ts": ts[i], "Open": op[i], "High": hi[i], "Low": lo[i], "Close": cl[i], "Volume": vo[i]}
                             for i in range(min(len(ts), len(op), len(hi), len(lo), len(cl), len(vo)))]
                    raw_total += len(mrows)
                    for _r in mrows:
                        _dt = MB._to_dt(_r["ts"])
                        _d = _dt.strftime("%Y-%m-%d")
                        raw_by_day[_d] = raw_by_day.get(_d, 0) + 1
                        if got < 2:
                            _k = _dt.strftime("%H")
                            tod_hist[_k] = tod_hist.get(_k, 0) + 1
                            if len(sample_ts) < 12 and _d == end:
                                sample_ts.append(_dt.strftime("%H:%M:%S"))
                    b1 = MB.minute_bars(mrows)
                    for _t in b1:
                        kept_by_day[_t[0].strftime("%Y-%m-%d")] = kept_by_day.get(_t[0].strftime("%Y-%m-%d"), 0) + 1
                    if b1:
                        nrows += len(b1)
                        per15[sym], per60[sym] = MB.resample(b1, 15), MB.resample(b1, 60)
                        got += 1
                except Exception as e:  # noqa: BLE001
                    errs.append(f"{sym}:{type(e).__name__}")
                time.sleep(0.4)
        finally:
            try:
                api.logout()
            except Exception:  # noqa: BLE001
                pass
        days = sorted({b["date"].isoformat() for v in per15.values() for b in v})
        rep.update({"raw_rows": raw_total, "raw_by_day": dict(sorted(raw_by_day.items())), "tod_hist_first2": tod_hist, "sample_ts_today": sample_ts,
                    "kept_by_day": dict(sorted(kept_by_day.items())), "got": got, "errors": errs[:10], "minute_rows": nrows, "days": len(days),
                    "first_day": days[0] if days else None, "last_day": days[-1] if days else None})
        rep["m15"] = MB.evaluate(per15, "15m")
        rep["m60"] = MB.evaluate(per60, "60m", window=("10:00", "12:00"))
        rep["caveat"] = "近 ~30 個交易日、同一段盤勢；同日多檔訊號不獨立；t 值偏高；未含來回成本約 0.585%"
        status = "normal" if got >= 20 and days else "error"
    except Exception as e:  # noqa: BLE001
        rep["error"] = f"{type(e).__name__}: {e}"[:300]
        status = "error"
    msg = (f"B4 盤中 MACD 回補：籃子 {rep.get('basket_n', 0)} 檔｜取得 {rep.get('got', 0)} 檔｜{rep.get('days', 0)} 個交易日｜"
           f"1 分K {rep.get('minute_rows', 0)} 根" + (f"｜錯誤 {rep['error']}" if rep.get("error") else ""))
    print(f"[B4回補] {msg}")
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""),
                                            "summary": f"b4_macd_backfill:{status}", "report": rep}).execute()
    _log_stage_run(sb, "b4_macd_backfill", now.strftime("%Y-%m-%d"), picked_count=rep.get("basket_n", 0),
                   executed_count=rep.get("got", 0), gate_status=status, note=msg[:300])
    return msg


def stage_gate1_backtest(sb):
    """【2026-10-16】第一關「只看單根 K」回測（邏輯與限制見 gate1_backtest.py）。用永豐 1 分K 合成 5 分K，
    套用與盤中相同的 warroom_core.evaluate_930_gate1（end_label=True）。BT_N（預設 150）、BT_DAYS（預設 400 日曆天）。
    只查行情、不下單；結果只寫 ui_selftest_reports（summary=gate1_single_bar）。"""
    import pandas as _pd
    import intraday_macd_bt as MB
    import gate1_backtest as GB
    now = datetime.now(TAIPEI_TZ)
    n = int(os.environ.get("BT_N") or 150)
    span = int(os.environ.get("BT_DAYS") or 400)
    rep = {"kind": "gate1_single_bar", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "span_days": span}
    status = "normal"
    try:
        last = (sb.table("twse_market_snapshot").select("trade_date").not_.is_("trading_value", "null")   # 【2026-10-17】避開成交值全空的日子（DESC 排序 NULL 在前＝隨機母體）
                .order("trade_date", desc=True).limit(1).execute().data or [{}])[0].get("trade_date")
        rows = (sb.table("twse_market_snapshot").select("symbol,trading_value").eq("trade_date", last)
                .order("trading_value", desc=True).limit(600).execute().data) or []
        basket = [r["symbol"] for r in rows if str(r.get("symbol", "")).isdigit() and len(str(r["symbol"])) == 4
                  and not str(r["symbol"]).startswith("00")][:n]
        api = _wc.open_shioaji_readonly(os.environ.get("SHIOAJI_API_KEY", "").strip(), os.environ.get("SHIOAJI_SECRET_KEY", "").strip())
        if api is None:
            raise RuntimeError("Shioaji 登入失敗")
        start = (now - timedelta(days=span)).strftime("%Y-%m-%d")
        end = now.strftime("%Y-%m-%d")
        per, errs = {}, []
        try:
            for sym in basket:
                try:
                    c = api.Contracts.Stocks[sym]
                    kb = api.kbars(c, start=start, end=end, timeout=60000)
                    ts, op, hi, lo, cl, vo = (list(getattr(kb, k, []) or []) for k in ("ts", "Open", "High", "Low", "Close", "Volume"))
                    mrows = [{"ts": ts[i], "Open": op[i], "High": hi[i], "Low": lo[i], "Close": cl[i], "Volume": vo[i]}
                             for i in range(min(len(ts), len(op), len(hi), len(lo), len(cl), len(vo)))]
                    b1 = MB.minute_bars(mrows)
                    if b1:
                        per[sym] = MB.resample(b1, 5)
                except Exception as e:  # noqa: BLE001
                    errs.append(f"{sym}:{type(e).__name__}")
                time.sleep(0.4)
        finally:
            try:
                api.logout()
            except Exception:  # noqa: BLE001
                pass

        def _gate(b25, b30):
            df = _pd.DataFrame({"Open": [b25["o"], b30["o"]], "High": [b25["h"], b30["h"]], "Low": [b25["l"], b30["l"]],
                                "Close": [b25["c"], b30["c"]], "Volume": [b25["v"], b30["v"]]}, index=["09:20", "09:25"])
            return _wc.evaluate_930_gate1(df, end_label=True).get("verdict")

        days_all = sorted({b["date"] for v in per.values() for b in v})
        split = days_all[len(days_all) // 2].isoformat() if len(days_all) >= 20 else None
        rep.update(GB.analyze(per, _gate, split_date=split))
        # 候選條件版：前一晚評分（market_signal_snapshot）≥6 多方／≤−6 空方 → 隔天第一關
        try:
            _cand = {}
            for _sym in list(per):
                _rows = (sb.table("market_signal_snapshot").select("trade_date,score").eq("symbol", _sym)
                         .limit(500).execute().data) or []
                for _r in _rows:
                    try:
                        _sc = float(_r["score"])
                    except (TypeError, ValueError):
                        continue
                    if _sc >= 6 or _sc <= -6:
                        _cand[(_sym, datetime.strptime(str(_r["trade_date"])[:10], "%Y-%m-%d").date())] = "long" if _sc >= 6 else "short"
            rep["candidates"] = GB.analyze_candidates(per, _gate, _cand)
            rep["candidates_n_signals"] = len(_cand)
        except Exception as _e:  # noqa: BLE001
            rep["candidates_error"] = f"{type(_e).__name__}"
        rep.update({"basket_n": len(basket), "got": len(per), "errors": errs[:10], "first_day": days_all[0].isoformat() if days_all else None,
                    "last_day": days_all[-1].isoformat() if days_all else None, "split_date": split})
        if len(per) < 20 or not days_all:
            status = "error"
    except Exception as e:  # noqa: BLE001
        rep["error"] = f"{type(e).__name__}: {e}"[:300]
        status = "error"
    msg = (f"第一關單根K回測：籃子 {rep.get('basket_n', 0)}｜取得 {rep.get('got', 0)} 檔｜{rep.get('n_days', 0)} 個交易日｜{rep.get('n_rows', 0)} 列"
           + (f"｜錯誤 {rep['error']}" if rep.get("error") else ""))
    print(f"[第一關回測] {msg}")
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "gate1_single_bar", "report": rep}).execute()
    _log_stage_run(sb, "gate1_backtest", now.strftime("%Y-%m-%d"), picked_count=rep.get("basket_n", 0),
                   executed_count=rep.get("got", 0), gate_status=status, note=msg[:300])
    return msg


def stage_gate23_backtest(sb):
    """【2026-10-17】三關第二、三關回測（邏輯與限制見 gate23_backtest.py）。永豐 1 分K→5 分K，龍頭對照與盤中相同
    （FIXED 表＋system_config.industry_leader_map 動態補）。BT_N（預設 120）、BT_DAYS（預設 200 日曆天）。
    只查行情、不下單；結果只寫 ui_selftest_reports（summary=gate23_bt）。"""
    import intraday_macd_bt as MB
    import gate23_backtest as GB
    now = datetime.now(TAIPEI_TZ)
    n = int(os.environ.get("BT_N") or 120)
    span = int(os.environ.get("BT_DAYS") or 200)
    rep = {"kind": "gate23_bt", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "span_days": span}
    status = "normal"
    try:
        last = (sb.table("twse_market_snapshot").select("trade_date").not_.is_("trading_value", "null")   # 【2026-10-17】避開成交值全空的日子（DESC 排序 NULL 在前＝隨機母體）
                .order("trade_date", desc=True).limit(1).execute().data or [{}])[0].get("trade_date")
        rows0 = (sb.table("twse_market_snapshot").select("symbol,trading_value").eq("trade_date", last)
                 .order("trading_value", desc=True).limit(600).execute().data) or []
        basket = [r["symbol"] for r in rows0 if str(r.get("symbol", "")).isdigit() and len(str(r["symbol"])) == 4
                  and not str(r["symbol"]).startswith("00")][:n]
        _stock_to_ind, _ = get_industry_map_with_fallback(sb)
        leader_of, self_leader = {}, set()
        for s in basket:
            _ld, _ = get_industry_leader_for_symbol(s, _stock_to_ind)
            if _ld:
                leader_of[s] = _ld
            elif is_fixed_industry_leader(s, _stock_to_ind):
                self_leader.add(s)
        try:
            _lm = sb.table("system_config").select("config_value").eq("config_key", "industry_leader_map").execute().data
            if _lm:
                _map = json.loads(_lm[0]["config_value"])
                for s in basket:
                    if s in leader_of:
                        continue
                    _c = _map.get(_stock_to_ind.get(s)) if _stock_to_ind.get(s) else None
                    if _c and _c[0] == s:
                        self_leader.add(s)
                    elif _c and _c[0]:
                        leader_of[s] = _c[0]
        except Exception:  # noqa: BLE001
            pass
        fetch_list = list(dict.fromkeys(basket + sorted(set(leader_of.values()))))
        api = _wc.open_shioaji_readonly(os.environ.get("SHIOAJI_API_KEY", "").strip(), os.environ.get("SHIOAJI_SECRET_KEY", "").strip())
        if api is None:
            raise RuntimeError("Shioaji 登入失敗")
        start, end = (now - timedelta(days=span)).strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d")
        per, errs = {}, []
        try:
            for sym in fetch_list:
                try:
                    kb = api.kbars(api.Contracts.Stocks[sym], start=start, end=end, timeout=60000)
                    ts, op, hi, lo, cl, vo = (list(getattr(kb, k, []) or []) for k in ("ts", "Open", "High", "Low", "Close", "Volume"))
                    mrows = [{"ts": ts[i], "Open": op[i], "High": hi[i], "Low": lo[i], "Close": cl[i], "Volume": vo[i]}
                             for i in range(min(len(ts), len(op), len(hi), len(lo), len(cl), len(vo)))]
                    b1 = MB.minute_bars(mrows)
                    if b1:
                        per[sym] = MB.resample(b1, 5)
                except Exception as e:  # noqa: BLE001
                    errs.append(f"{sym}:{type(e).__name__}")
                time.sleep(0.4)
            try:
                rep["shioaji_usage"] = str(api.usage())[:300]
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                api.logout()
            except Exception:  # noqa: BLE001
                pass
        # 備案（死規則 2）：永豐 1 分K 取不到（例如每日行情額度用完）→ 改用 yfinance 5 分K（近 60 天，起始時間標記）
        if len(per) < max(10, len(fetch_list) // 4):
            import yfinance as _yf
            rep["fallback"] = "yfinance_5m_60d"
            for sym in fetch_list:
                if sym in per:
                    continue
                try:
                    h = _yf.Ticker(f"{sym}.TW").history(period="60d", interval="5m", auto_adjust=False, timeout=20)
                    if h is None or h.empty:
                        continue
                    h = h.tz_convert("Asia/Taipei") if h.index.tz is not None else h
                    bars = []
                    for ts, r in h.iterrows():
                        if not (r["Close"] > 0) or r["Volume"] <= 0:
                            continue
                        st_ = ts.to_pydatetime().replace(tzinfo=None)
                        if st_.hour * 60 + st_.minute < 9 * 60 or st_.hour * 60 + st_.minute >= 13 * 60 + 30:
                            continue
                        bars.append({"date": st_.date(), "end": st_ + timedelta(minutes=5), "o": float(r["Open"]), "h": float(r["High"]),
                                     "l": float(r["Low"]), "c": float(r["Close"]), "v": float(r["Volume"]), "full": True})
                    if bars:
                        per[sym] = bars
                except Exception as e:  # noqa: BLE001
                    errs.append(f"yf:{sym}:{type(e).__name__}")
                time.sleep(0.3)
        per_basket = {s: v for s, v in per.items() if s in basket}
        leaders_only = {s: v for s, v in per.items() if s not in basket}
        rows = GB.build({**per_basket, **leaders_only}, leader_of, self_leader, _wc.evaluate_930_three_gate,
                        _wc.evaluate_short_gate3_rebound)
        rows = [r for r in rows if r["sym"] in basket]
        rep["uncond"] = GB.analyze(rows)
        # 候選條件版
        cand = {}
        for _sym in per_basket:
            for _r in (sb.table("market_signal_snapshot").select("trade_date,score").eq("symbol", _sym).limit(500).execute().data or []):
                try:
                    _sc = float(_r["score"])
                except (TypeError, ValueError):
                    continue
                if _sc >= 6 or _sc <= -6:
                    cand[(_sym, datetime.strptime(str(_r["trade_date"])[:10], "%Y-%m-%d").date())] = "long" if _sc >= 6 else "short"
        nxt = {}
        for _sym, _bars in per_basket.items():
            _ds = sorted({b["date"] for b in _bars})
            for i in range(len(_ds) - 1):
                if (_sym, _ds[i]) in cand:
                    nxt[(_sym, _ds[i + 1])] = cand[(_sym, _ds[i])]
        crow = GB.build({**per_basket, **leaders_only}, leader_of, self_leader, _wc.evaluate_930_three_gate,
                        _wc.evaluate_short_gate3_rebound, cand=nxt)
        rep["cand"] = GB.analyze([r for r in crow if r["sym"] in basket])
        rep.update({"basket_n": len(basket), "got": len(per_basket), "leaders": len(set(leader_of.values())),
                    "with_leader": sum(1 for s in basket if s in leader_of), "self_leader": len(self_leader),
                    "rows": len(rows), "cand_signals": len(nxt), "errors": errs[:10]})
        if len(per_basket) < 20:
            status = "error"
    except Exception as e:  # noqa: BLE001
        rep["error"] = f"{type(e).__name__}: {e}"[:300]
        status = "error"
    msg = (f"第二三關回測：籃子 {rep.get('basket_n', 0)}｜取得 {rep.get('got', 0)}｜有龍頭 {rep.get('with_leader', 0)}｜{rep.get('rows', 0)} 列"
           + (f"｜錯誤 {rep['error']}" if rep.get("error") else ""))
    print(f"[第二三關回測] {msg}")
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "gate23_bt", "report": rep}).execute()
    _log_stage_run(sb, "gate23_backtest", now.strftime("%Y-%m-%d"), picked_count=rep.get("basket_n", 0),
                   executed_count=rep.get("got", 0), gate_status=status, note=msg[:300])
    return msg


def stage_intraday_hist_backfill(sb):
    """【2026-10-17 老闆：回測以 5 年為主】永豐 1 分K → 5 分K，5 年歷史分夜回補到 GitHub Actions 快取（目錄 IHIST_DIR，邏輯見 intraday_hist.py）。
    母體固定（第一次建立後存在 manifest）：全部上市普通股固定種子隨機 120 檔＋成交值前 80 檔＋其產業龍頭（第二關要用）。
    每檔每年一段，剩餘額度 < IHIST_RESERVE_MB（預設 120MB，留給盤中）就停，下次接著抓。只查行情、不下單；公開日誌只印數量。"""
    import random as _rnd
    import intraday_hist as H
    import intraday_macd_bt as MB
    now = datetime.now(TAIPEI_TZ)
    d = os.environ.get("IHIST_DIR") or "ihist"
    # 【2026-10-22】保留量 120MB → 30MB：額度在早上 06:33～09:55 間重置，10:40 回補之後當天只剩 13:20 尾盤確認、13:25 當沖平倉
    # 會查 1 分K（各 ≤20 檔、只有當天，幾 KB），30MB 綽綽有餘；每天可多抓約 9 檔。
    reserve = int(os.environ.get("IHIST_RESERVE_MB") or 30) * 1024 * 1024
    years = int(os.environ.get("BT_YEARS") or 5)
    m = H.load_manifest(d)
    if not m:
        syms_all, off = [], 0
        last = (sb.table("twse_market_snapshot").select("trade_date").not_.is_("trading_value", "null")
                .order("trade_date", desc=True).limit(1).execute().data or [{}])[0].get("trade_date")
        ok = lambda x: len(str(x)) == 4 and str(x).isdigit() and str(x)[0] != "0"  # noqa: E731
        while True:
            pp = (sb.table("twse_market_snapshot").select("symbol,trading_value").eq("trade_date", last).order("symbol")
                  .range(off, off + 999).execute().data) or []
            syms_all += [r for r in pp if ok(r["symbol"])]
            if len(pp) < 1000:
                break
            off += 1000
        u = sorted({r["symbol"] for r in syms_all})
        rnd = sorted(_rnd.Random(20261017).sample(u, min(120, len(u))))
        top = [r["symbol"] for r in sorted(syms_all, key=lambda r: -(float(r.get("trading_value") or 0)))][:80]
        basket = list(dict.fromkeys(rnd + top))
        _stock_to_ind, _ = get_industry_map_with_fallback(sb)
        leader_of, self_leader = {}, []
        for s_ in basket:
            _ld, _ = get_industry_leader_for_symbol(s_, _stock_to_ind)
            if _ld:
                leader_of[s_] = _ld
            elif is_fixed_industry_leader(s_, _stock_to_ind):
                self_leader.append(s_)
        start = (now - timedelta(days=365 * years)).strftime("%Y-%m-%d")
        m = {"created": now.strftime("%Y-%m-%d"), "start": start, "end": (now - timedelta(days=1)).strftime("%Y-%m-%d"),
             "random": rnd, "top": top, "basket": basket, "leader_of": leader_of, "self_leader": self_leader,
             "fetch": list(dict.fromkeys(basket + sorted(set(leader_of.values())))), "coverage": {}}
        H.save_manifest(d, m)
    # 【2026-10-22 老闆：回測不應該只有 193 檔，要以全市場上市股票為主】母體擴到全部上市普通股（與 cmd_playbook_bt 的 1,089 檔同口徑）。
    # 既有 193 檔順序不動（已抓的不重抓）；新加的用固定種子亂數排序，補到一半時的中途結果也不會偏向大型股。
    if not m.get("full_market"):
        try:
            _all, _off = [], 0
            _last = (sb.table("twse_market_snapshot").select("trade_date").not_.is_("trading_value", "null")
                     .order("trade_date", desc=True).limit(1).execute().data or [{}])[0].get("trade_date")
            _ok = lambda x: len(str(x)) == 4 and str(x).isdigit() and str(x)[0] != "0"  # noqa: E731
            while _last:
                _pp = (sb.table("twse_market_snapshot").select("symbol").eq("trade_date", _last).order("symbol")
                       .range(_off, _off + 999).execute().data) or []
                _all += [r["symbol"] for r in _pp if _ok(r["symbol"])]
                if len(_pp) < 1000:
                    break
                _off += 1000
            _new = sorted(set(_all) - set(m["fetch"]))
            _rnd.Random(20261022).shuffle(_new)
            if len(_all) > 500:            # 驗證：上市普通股應有約 1,000 檔，太少代表快照沒抓到，不擴（下次再試）
                m["fetch"] = list(m["fetch"]) + _new
                m["full_market"] = {"date": now.strftime("%Y-%m-%d"), "listed": len(set(_all)), "added": len(_new)}
                H.save_manifest(d, m)
                print(f"[盤中5年回補] 母體擴到全上市：新增 {len(_new)} 檔（上市普通股 {len(set(_all))} 檔）")
            else:
                print(f"[盤中5年回補] 上市清單只有 {len(_all)} 檔，疑似快照不完整，這次不擴")
        except Exception as _fe:  # noqa: BLE001
            print(f"[盤中5年回補] 擴母體略過：{type(_fe).__name__}")
    api = _wc.open_shioaji_readonly(os.environ.get("SHIOAJI_API_KEY", "").strip(), os.environ.get("SHIOAJI_SECRET_KEY", "").strip())
    if api is None:
        msg = "盤中5年回補：永豐登入失敗"
        _log_stage_run(sb, "intraday_hist_backfill", now.strftime("%Y-%m-%d"), gate_status="error", note=msg)
        return msg
    got, errs, stopped = 0, 0, False
    try:
        for sym in m["fetch"]:
            todo = H.missing_chunks(m["coverage"].get(sym), m["start"], m["end"])
            if not todo:
                continue
            data = H.load(d, sym)
            for (cs, ce) in todo:
                try:
                    u = api.usage()
                    if getattr(u, "remaining_bytes", 10 ** 9) < reserve:
                        stopped = True
                        break
                except Exception:  # noqa: BLE001
                    pass
                try:
                    kb = api.kbars(api.Contracts.Stocks[sym], start=cs, end=ce, timeout=120000)
                    ts, op, hi, lo, cl, vo = (list(getattr(kb, k, []) or []) for k in ("ts", "Open", "High", "Low", "Close", "Volume"))
                    mrows = [{"ts": ts[j], "Open": op[j], "High": hi[j], "Low": lo[j], "Close": cl[j], "Volume": vo[j]}
                             for j in range(min(len(ts), len(op), len(hi), len(lo), len(cl), len(vo)))]
                    data = H.merge(data, H.bars5_from_1m(MB.minute_bars(mrows)))
                    m["coverage"].setdefault(sym, []).append([cs, ce])
                    got += 1
                except Exception:  # noqa: BLE001
                    errs += 1
                time.sleep(0.3)
            if data is not None:
                H.save(d, sym, data)
            H.save_manifest(d, m)
            if stopped:
                break
        try:
            usage = str(api.usage())[:200]
        except Exception:  # noqa: BLE001
            usage = ""
    finally:
        try:
            api.logout()
        except Exception:  # noqa: BLE001
            pass
    need = sum(len(H.year_chunks(m["start"], m["end"])) for _ in m["fetch"])
    done = sum(len(v) for v in m["coverage"].values())
    msg = f"盤中5年回補：本次 {got} 段、失敗 {errs}、累計 {done}/{need} 段（{round(100 * done / max(need, 1))}%）" + ("｜額度到門檻暫停" if stopped else "")
    print(f"[盤中5年回補] {msg}")
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "intraday_hist_backfill",
                                            "report": {"got": got, "errs": errs, "done": done, "need": need, "stopped": stopped,
                                                       "usage": usage, "symbols": len(m["fetch"]), "start": m["start"], "end": m["end"]}}).execute()
    _log_stage_run(sb, "intraday_hist_backfill", now.strftime("%Y-%m-%d"), picked_count=need, executed_count=done,
                   gate_status="normal", note=msg[:300])
    return msg


def stage_intraday_hist_analyze(sb):
    """【2026-10-17】讀 5 年盤中快取做全部盤中回測，每項都分「全部／大盤多頭／大盤空頭」：
    第二三關（多空，含空方第三關）、多方進場型態（part_f）、查8 買點網格（part_d）、隔日沖 13:15 選股（part_e）、多方替代條件（part_a）。
    資料未抓滿也照跑並標註覆蓋率。結果只寫 ui_selftest_reports（summary=intraday_hist_bt）。"""
    import gate23_backtest as GB
    import intraday_hist as H
    import intraday_research as IR
    now = datetime.now(TAIPEI_TZ)
    d = os.environ.get("IHIST_DIR") or "ihist"
    m = H.load_manifest(d)
    rep = {"kind": "intraday_hist_bt", "at": now.strftime("%Y-%m-%d %H:%M:%S")}
    if not m:
        rep["error"] = "尚無快取"
    else:
        bull = _mkt_bull_map(6)
        per, gate_bars = {}, {}
        first, last = None, None
        for sym in m["fetch"]:
            data = H.load(d, sym)
            if data is None or not len(data["t"]):
                continue
            ird = H.to_ir_days(data)
            per[sym] = {dd: IR.day_stats(v) for dd, v in ird.items() if v}
            gate_bars[sym] = H.to_gate_bars(ird)
            ks = sorted(ird)
            first = min(first, ks[0]) if first else ks[0]
            last = max(last, ks[-1]) if last else ks[-1]
            del ird, data
        basket = [s_ for s_ in m["basket"] if s_ in per]
        dates_all = {dd for s_ in basket for dd in per[s_]}
        sets = {"all": None, "bull": {dd for dd in dates_all if bull.get(dd.strftime("%Y-%m-%d")) is True},
                "bear": {dd for dd in dates_all if bull.get(dd.strftime("%Y-%m-%d")) is False}}
        pb = {s_: per[s_] for s_ in basket}
        for tag, ds_ in sets.items():
            for key, fn in (("F", IR.part_f), ("D", IR.part_d), ("E", IR.part_e), ("A", IR.part_a), ("G", IR.part_g)):
                try:
                    rep[f"{key}_{tag}"] = fn(pb, dates=ds_)
                except Exception as e:  # noqa: BLE001
                    rep[f"{key}_{tag}"] = {"error": f"{type(e).__name__}: {e}"[:200]}
        try:
            rows = GB.build(gate_bars, m.get("leader_of") or {}, set(m.get("self_leader") or []), _wc.evaluate_930_three_gate,
                            _wc.evaluate_short_gate3_rebound)
            rows = [r for r in rows if r["sym"] in basket]
            for tag, ds_ in sets.items():
                sub = rows if ds_ is None else [r for r in rows if r["date"] in ds_]
                rep[f"gates_{tag}"] = GB.analyze(sub)
                rep[f"gates_{tag}_IS"] = GB.analyze([r for r in sub if str(r["date"]) <= "2024-03-31"])
                rep[f"gates_{tag}_OOS"] = GB.analyze([r for r in sub if str(r["date"]) > "2024-03-31"])
            rep["gate_rows"] = len(rows)
        except Exception as e:  # noqa: BLE001
            rep["gates_error"] = f"{type(e).__name__}: {e}"[:200]
        need = sum(len(H.year_chunks(m["start"], m["end"])) for _ in m["fetch"])
        done = sum(len(v) for v in m["coverage"].values())
        rep.update({"coverage_pct": round(100 * done / max(need, 1), 1), "symbols": len(per), "basket": len(basket),
                    "first": str(first), "last": str(last), "bull_days": len(sets["bull"]), "bear_days": len(sets["bear"])})
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "intraday_hist_bt", "report": rep}).execute()
    msg = f"盤中5年回測：{rep.get('symbols', 0)} 檔、覆蓋 {rep.get('coverage_pct', 0)}%" + (f"｜{rep['error']}" if rep.get("error") else "")
    print(f"[盤中5年回測] {msg}")
    _log_stage_run(sb, "intraday_hist_analyze", now.strftime("%Y-%m-%d"), gate_status="normal" if not rep.get("error") else "warning",
                   note=msg[:300])
    return msg


def _dt_limit_up_flags(sb, before_date, max_n=40):
    """【2026-10-19】昨日（before_date 之前最近交易日）漲停股的「自建隔日沖分點」買超佔比。
    漲停以收盤比前一交易日漲 ≥9.5% 近似；元大 DJ 單日分點頁（一般性條款、低頻 ≥2.5 秒、附快取）。
    名單 system_config「dt_self_list」由 dt_broker_backfill 用 2024/3 前資料建立。回傳 [{symbol, pct, ref_close}]。"""
    cfg = (sb.table("system_config").select("config_value").eq("config_key", "dt_self_list").limit(1).execute().data or [{}])[0].get("config_value")
    cfg = json.loads(cfg) if isinstance(cfg, str) else (cfg or {})
    names = cfg.get("names") or []
    if not names:
        return []
    ds = [r["trade_date"] for r in ((sb.table("twse_market_snapshot").select("trade_date").lt("trade_date", before_date)
                                     .not_.is_("close_price", "null").order("trade_date", desc=True).limit(1).execute().data) or [])]
    if not ds:
        return []
    d1 = ds[0]
    d0 = ((sb.table("twse_market_snapshot").select("trade_date").lt("trade_date", d1).not_.is_("close_price", "null")
           .order("trade_date", desc=True).limit(1).execute().data or [{}])[0]).get("trade_date")
    if not d0:
        return []
    def _load(d):
        out, off = {}, 0
        while True:
            part = (sb.table("twse_market_snapshot").select("symbol,close_price,trading_value").eq("trade_date", d)
                    .range(off, off + 999).execute().data) or []
            for r in part:
                if r.get("close_price"):
                    out[r["symbol"]] = (float(r["close_price"]), float(r.get("trading_value") or 0))
            if len(part) < 1000:
                break
            off += 1000
        return out
    p1, p0 = _load(d1), _load(d0)
    cand = sorted(((s_, c) for s_, (c, tv) in p1.items() if len(s_) == 4 and s_.isdigit() and s_[0] != "0"
                   and s_ in p0 and p0[s_][0] > 0 and c / p0[s_][0] - 1 >= 0.095), key=lambda x: -p1[x[0]][1])[:max_n]
    out = []
    for sym, close in cand:
        pct = _flip_pct(sym, d1, names)
        if pct is not None and pct >= 20:
            out.append({"symbol": sym, "pct": round(pct, 1), "ref_close": close})
    return out


def _dj_day_rows(sym, d1):
    """元大 DJ 單日分點（附 bt_cache 快取；資料日期不符回 None）。"""
    import bt_cache as _BC
    pth = _BC._p("dj_day", f"{sym}_{d1}")
    rows = _BC._read(pth) if os.path.exists(pth) else None
    if rows is None:
        df = _wc.fetch_dj_branch_data(sym, d1, d1)
        if df is None or df.empty or (df.attrs.get("data_date") and df.attrs.get("data_date") != d1):
            return None
        rows = [{"b": str(r["broker_name"]), "net": int(r["net_shares"]),
                 "pct": (float(r["pct_of_volume"]) if "pct_of_volume" in df.columns and pd.notna(r.get("pct_of_volume")) else None)}
                for _, r in df.iterrows()]
        _BC._write(pth, rows)
    return rows


def _flip_pct(sym, d1, names):
    """自建隔日沖分點（names）當天買超佔成交量 %；查不到分點回 None。"""
    rows = _dj_day_rows(sym, d1)
    if rows is None:
        return None
    return round(sum(r["pct"] or 0 for r in rows if r["net"] > 0 and any(k in r["b"] for k in names)), 1)


def _focus_enrich(sb, run_date, lst):
    """【2026-10-20 老闆】主戰清單每檔補三個註記：①是否熱門股（前一交易日成交值排名，前 150＝熱門；短線動能只對熱門股有效）
    ②隔日沖分點買超佔比（自建名單、元大 DJ 單日分點，低頻附快取）③連漲天數（收盤連續高於前一日）。失敗的欄位留 None，不影響清單。"""
    if not lst:
        return
    ds = [r["trade_date"] for r in ((sb.table("twse_market_snapshot").select("trade_date").lt("trade_date", run_date)
                                     .not_.is_("trading_value", "null").order("trade_date", desc=True).limit(1).execute().data) or [])]
    if not ds:
        return
    d1 = ds[0]
    tv, off = {}, 0
    while True:
        part = (sb.table("twse_market_snapshot").select("symbol,trading_value").eq("trade_date", d1)
                .range(off, off + 999).execute().data) or []
        for r in part:
            s_ = str(r["symbol"])
            if len(s_) == 4 and s_.isdigit() and s_[0] != "0" and r.get("trading_value"):
                tv[s_] = float(r["trading_value"])
        if len(part) < 1000:
            break
        off += 1000
    rank = {s_: i + 1 for i, (s_, _) in enumerate(sorted(tv.items(), key=lambda x: -x[1]))}
    syms = sorted({x["symbol"] for x in lst})
    since = (datetime.strptime(d1, "%Y-%m-%d") - timedelta(days=40)).strftime("%Y-%m-%d")
    hist = (sb.table("twse_market_snapshot").select("symbol,trade_date,close_price").in_("symbol", syms)
            .gte("trade_date", since).lte("trade_date", d1).not_.is_("close_price", "null").limit(2000).execute().data) or []
    by = {}
    for r in hist:
        by.setdefault(r["symbol"], []).append((r["trade_date"], float(r["close_price"])))
    cfg = (sb.table("system_config").select("config_value").eq("config_key", "dt_self_list").limit(1).execute().data or [{}])[0].get("config_value")
    cfg = json.loads(cfg) if isinstance(cfg, str) else (cfg or {})
    names = cfg.get("names") or []
    fp = {}
    for sym in syms:
        try:
            fp[sym] = _flip_pct(sym, d1, names) if names else None
        except Exception:  # noqa: BLE001
            fp[sym] = None
    for x in lst:
        sym = x["symbol"]
        x["tv_rank"] = rank.get(sym)
        x["hot"] = (rank.get(sym) or 9999) <= 150
        cl = [c for _, c in sorted(by.get(sym, []))]
        up = 0
        for i in range(len(cl) - 1, 0, -1):
            if cl[i] > cl[i - 1]:
                up += 1
            else:
                break
        x["up_days"] = up if len(cl) >= 2 else None
        x["flip_pct"] = fp.get(sym)
        x["enrich_date"] = d1


def _focus_levels(lst, run_date=None):
    """【2026-10-22 老闆】主戰清單每檔補日K價位 x["lv"]（focus_list.levels_from_daily）；日K 取自 bt_cache（yfinance 未還原，上市失敗再試上櫃）。
    失敗的檔不補，頁面就只顯示通用提示。公開日誌只印數量。"""
    import focus_list as FL
    import bt_cache as _BC
    import yfinance as _yf
    ok = 0
    for x in lst or []:
        sym = x["symbol"]
        df = _BC.get_daily(sym, 1, False, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=False, timeout=20), min_rows=20)
        if df is None or len(df) == 0:
            df = _BC.get_daily(sym + "_O", 1, False, lambda per, _s=sym: _yf.Ticker(f"{_s}.TWO").history(period=per, auto_adjust=False, timeout=20), min_rows=20)
        lv = FL.levels_from_daily(df, run_date) if df is not None and len(df) else None
        if lv:
            x["lv"] = lv
            ok += 1
    print(f"[主戰清單] 價位補齊 {ok}/{len(lst or [])} 檔")


def stage_focus_list_build(sb):
    """【2026-10-17】盤前主戰清單（邏輯見 focus_list.py）：隔夜掃描做多主力＋主力偵測＋查8 → 濃縮成 ≤10 檔。
    寫入 system_config「focus_list:日期」供頁面顯示，並補進 intraday_candidate_pool（source=focus_main），
    讓 09:24~10:00 的 5 分K 輪詢涵蓋這些股票、10:00 能做修正。只讀行情與既有表、不下單；公開日誌只印數量。"""
    import focus_list as FL
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        last_scan = (sb.table("overnight_scan_results").select("scan_date").lt("scan_date", run_date)
                     .order("scan_date", desc=True).limit(1).execute().data or [{}])[0].get("scan_date")
        scan_rows, off = [], 0
        while last_scan:
            part = (sb.table("overnight_scan_results").select("symbol,matched_commands,score,card_snapshot")
                    .eq("scan_date", last_scan).range(off, off + 999).execute().data) or []
            scan_rows += part
            if len(part) < 1000:
                break
            off += 1000
        last_sm = (sb.table("smart_money_candidates").select("trade_date").lt("trade_date", run_date)
                   .order("trade_date", desc=True).limit(1).execute().data or [{}])[0].get("trade_date")
        smart = ((sb.table("smart_money_candidates").select("symbol,patterns,rev_yoy,broke_20d_high,foreign_streak,trust_streak,turnover_pct")
                  .eq("trade_date", last_sm).limit(1000).execute().data) or []) if last_sm else []
        last_sig = (sb.table("market_signal_snapshot").select("trade_date").lt("trade_date", run_date)
                    .order("trade_date", desc=True).limit(1).execute().data or [{}])[0].get("trade_date")
        score_map, off = {}, 0
        while last_sig:
            part = (sb.table("market_signal_snapshot").select("symbol,score").eq("trade_date", last_sig)
                    .range(off, off + 999).execute().data) or []
            for r in part:
                if r.get("score") is not None:
                    score_map[r["symbol"]] = r["score"]
            if len(part) < 1000:
                break
            off += 1000
        good = bad = None
        try:
            rep = (sb.table("ui_selftest_reports").select("report").eq("summary", "cmd_deep_bt")
                   .order("id", desc=True).limit(1).execute().data or [{}])[0].get("report") or {}
            _f = (rep.get("_focus") or {}).get("c32_and") or {}
            # 【2026-10-17】標籤效果在不同母體方向不同，排程固定用 focus_list 的跨母體一致預設，不吃單次回測結果（只記錄）
            _ = _f.get("bad_tags")
        except Exception:  # noqa: BLE001
            good = bad = None
        bull = bull20 = None
        try:
            import yfinance as _yf
            _tw = _yf.Ticker("^TWII").history(period="6mo", auto_adjust=False, timeout=20)["Close"].dropna()
            if len(_tw) >= 60:
                bull = bool(_tw.iloc[-1] > _tw.iloc[-60:].mean())
                bull20 = bool(_tw.iloc[-1] > _tw.iloc[-20:].mean())   # 【2026-10-21】查8 改看 20 日線（線上不列）
        except Exception:  # noqa: BLE001
            bull = bull20 = None
        dt_flags = []
        try:   # 昨日漲停＋自建隔日沖分點≥20%（失敗不影響其他軌道）
            dt_flags = _dt_limit_up_flags(sb, run_date)
        except Exception as _de:  # noqa: BLE001
            print(f"[主戰清單] 分點旗標略過：{type(_de).__name__}")
        lst = FL.build_preopen(scan_rows, smart, score_map, good_tags=good, bad_tags=bad, bull=bull, dt_flags=dt_flags, bull20=bull20)
        try:
            _focus_enrich(sb, run_date, lst)
        except Exception as _fe:  # noqa: BLE001
            print(f"[主戰清單] 註記略過：{type(_fe).__name__}")
        try:   # 【2026-10-22】每檔補戰卡同義價位（昨收、MA5、ATR、防守線、短線上緣），主戰區直接顯示進場區間／停損
            _focus_levels(lst, run_date)
        except Exception as _le:  # noqa: BLE001
            print(f"[主戰清單] 價位略過：{type(_le).__name__}")
        payload = {"date": run_date, "built_at": datetime.now(TAIPEI_TZ).strftime("%H:%M"), "scan_date": last_scan,
                   "smart_date": last_sm, "signal_date": last_sig, "bull": bull,
                   "good_tags": list(FL.DEFAULT_GOOD_TAGS) if good is None else good,
                   "bad_tags": list(FL.DEFAULT_BAD_TAGS) if bad is None else bad, "dt_flags": dt_flags, "list": lst}
        sb.table("system_config").upsert({"config_key": f"focus_list:{run_date}", "config_value": json.dumps(payload, ensure_ascii=False)},
                                         on_conflict="config_key").execute()
        added = 0
        if lst and is_trading_day():
            have = {(r["symbol"], r.get("direction")) for r in ((sb.table("intraday_candidate_pool").select("symbol,direction")
                                                                  .eq("trade_date", run_date).execute().data) or [])}
            rows = [{"trade_date": run_date, "symbol": x["symbol"], "direction": x["direction"], "source": "focus_main",
                     "note": f"🎯主戰清單｜{x['track']}｜{x['why']}"[:300]} for x in lst if (x["symbol"], x["direction"]) not in have]
            if rows:
                sb.table("intraday_candidate_pool").insert(rows).execute()
                added = len(rows)
        msg = f"盤前主戰清單：{len(lst)} 檔（新增進候選池 {added}）"
        status = "normal"
    except Exception as e:  # noqa: BLE001
        msg, status = f"盤前主戰清單失敗：{type(e).__name__}", "error"
    print(f"[主戰清單] {msg}")
    _log_stage_run(sb, "focus_list_build", run_date, picked_count=0, executed_count=0, gate_status=status, note=msg[:300])
    return msg


def stage_focus_track(sb):
    """【2026-10-19 老闆：每天主推 10 檔要做勝率分析】結算主戰清單實際結果（邏輯見 focus_track.py）。
    ①真實清單：system_config「focus_list:日期」逐日結算，結果存「focus_result:日期」；
    ②回補：隔夜掃描有紀錄、但當天沒有真實清單的日子，用同一套規則重建清單（source=replay）一起結算，立刻有樣本。
    彙總（分 real／replay）只寫私有表 ui_selftest_reports（summary=focus_track）；公開日誌只印數量。只讀行情、不下單。"""
    import focus_list as FL
    import focus_track as FT
    import bt_cache as _BC
    import yfinance as _yf
    today = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        tw = _yf.Ticker("^TWII").history(period="2y", auto_adjust=False, timeout=20).dropna(subset=["Open", "Close"])
    except Exception:  # noqa: BLE001
        tw = None
    lists = {}
    for r in (sb.table("system_config").select("config_key,config_value").like("config_key", "focus_list:%").execute().data) or []:
        try:
            v = r["config_value"]
            v = json.loads(v) if isinstance(v, str) else v
            lists[r["config_key"].split(":", 1)[1]] = ("real", v.get("list") or [])
        except Exception:  # noqa: BLE001
            continue
    # 回補：每個隔夜掃描日 S → 下一個交易日 D 的清單
    scan_days = sorted({r["scan_date"] for r in ((sb.table("overnight_scan_results").select("scan_date").execute().data) or [])})
    tdays = sorted(tw.index.strftime("%Y-%m-%d")) if tw is not None else []
    for S in scan_days:
        D = next((d for d in tdays if d > S), None)
        if not D or D >= today or D in lists:
            continue
        scan_rows, off = [], 0
        while True:
            part = (sb.table("overnight_scan_results").select("symbol,matched_commands,score,card_snapshot")
                    .eq("scan_date", S).range(off, off + 999).execute().data) or []
            scan_rows += part
            if len(part) < 1000:
                break
            off += 1000
        sm_d = (sb.table("smart_money_candidates").select("trade_date").lte("trade_date", S).order("trade_date", desc=True)
                .limit(1).execute().data or [{}])[0].get("trade_date")
        smart = ((sb.table("smart_money_candidates").select("symbol,patterns,rev_yoy,broke_20d_high,foreign_streak,trust_streak,turnover_pct")
                  .eq("trade_date", sm_d).limit(1000).execute().data) or []) if sm_d else []
        sg_d = (sb.table("market_signal_snapshot").select("trade_date").lte("trade_date", S).order("trade_date", desc=True)
                .limit(1).execute().data or [{}])[0].get("trade_date")
        score_map = {}
        if sg_d:
            for r in (sb.table("market_signal_snapshot").select("symbol,score").eq("trade_date", sg_d).limit(1000).execute().data) or []:
                if r.get("score") is not None:
                    score_map[r["symbol"]] = r["score"]
        bull = bull20 = None
        if tw is not None:
            c = tw["Close"][tw.index.strftime("%Y-%m-%d") <= S]
            if len(c) >= 60:
                bull = bool(c.iloc[-1] > c.iloc[-60:].mean())
                bull20 = bool(c.iloc[-1] > c.iloc[-20:].mean())
        try:
            lists[D] = ("replay", FL.build_preopen(scan_rows, smart, score_map, bull=bull, bull20=bull20))
        except Exception:  # noqa: BLE001
            continue
    allres = {"real": [], "replay": []}
    dfs = {}
    for D in sorted(lists):
        if D >= today:
            continue
        src, items = lists[D]
        for it in items:
            sym = it["symbol"]
            if sym not in dfs:
                df = _BC.get_daily(sym, 1, False, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=False, timeout=20), min_rows=20)
                if df is None or len(df) == 0:
                    df = _BC.get_daily(sym + "_O", 1, False, lambda per, _s=sym: _yf.Ticker(f"{_s}.TWO").history(period=per, auto_adjust=False, timeout=20), min_rows=20)
                dfs[sym] = df
            r = FT.settle_item(it, D, dfs[sym], tw)
            r["date"] = D
            allres[src].append(r)
        if src == "real":
            try:
                sb.table("system_config").upsert({"config_key": f"focus_result:{D}", "config_value": json.dumps(
                    [x for x in allres["real"] if x["date"] == D], ensure_ascii=False)}, on_conflict="config_key").execute()
            except Exception:  # noqa: BLE001
                pass
    report = {"kind": "focus_track", "at": datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S"),
              "days_real": len({r["date"] for r in allres["real"]}), "days_replay": len({r["date"] for r in allres["replay"]}),
              "real": FT.aggregate(allres["real"]), "replay": FT.aggregate(allres["replay"]),
              "note": "【2026-10-22 口徑對齊回測】strategy＝照規則做（波段主力抱 20 日／−10% 停損、動能抱 5 日／−5% 停損、查8 開高 3～7% 開盤空收盤補、查7 持有者開盤賣）；h1～h20＝單純持有；進場用清單日開盤價；非交易日清單不算；樣本<30 僅供觀察；replay＝用同規則重建的歷史清單"}
    try:
        sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID") or "local", "summary": "focus_track",
                                                "report": report}).execute()
    except Exception as e:  # noqa: BLE001
        print(f"[主戰清單追蹤] 寫入失敗：{type(e).__name__}")
    msg = f"主戰清單追蹤：真實 {report['days_real']} 天／回補 {report['days_replay']} 天，結算 {len(allres['real'])}＋{len(allres['replay'])} 筆"
    print(f"[主戰清單追蹤] {msg}")
    return msg


def stage_provisional_eval(sb):
    """【2026-10-20 老闆：10:00 多方規則與查7 13:15 買進版先做暫定版，測近兩天實際勝率】邏輯與限制見 provisional_eval.py。
    ①10:00 多方：近 N 天（預設 4）候選池做多股，用庫存 5 分K（只到 09:55）判 long_entry_hint，比較通過／未通過的 10:00 進場→當日收盤／次日開盤。
    ②查7 13:15：清單「漲停隔日賣」項目，以進場日 13:15 的 1 分K 價買、次日開盤賣；13:15 已鎖漲停視為買不到。
    只查行情、不下單；結果只寫 ui_selftest_reports（summary=provisional_eval），公開日誌只印數量。"""
    import focus_list as FL
    import provisional_eval as PE
    import bt_cache as _BC
    import intraday_macd_bt as MB
    import yfinance as _yf
    now = datetime.now(TAIPEI_TZ)
    today = now.strftime("%Y-%m-%d")
    nd = int(os.environ.get("PE_DAYS") or 4)
    rep = {"kind": "provisional_eval", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "long10": {}, "q7": {}, "errors": []}
    dfs = {}

    def _df(sym):
        if sym not in dfs:   # 不走回測快取（快取可能留著盤中未完成的當日列）；只抓約 15 檔近 1 個月
            df = None
            for suf in (".TW", ".TWO"):
                try:
                    h = _yf.Ticker(f"{sym}{suf}").history(period="1mo", auto_adjust=False, timeout=20)
                    if h is not None and len(h):
                        df = h
                        break
                except Exception:  # noqa: BLE001
                    continue
            dfs[sym] = df
        return dfs[sym]
    try:
        days = sorted({r["trade_date"] for r in ((sb.table("intraday_candidate_pool").select("trade_date").gte(
            "trade_date", (now - timedelta(days=nd + 6)).strftime("%Y-%m-%d")).execute().data) or [])})
        days = [d for d in days if d <= today][-nd:]
        rows10 = []
        for d in days:
            pool = (sb.table("intraday_candidate_pool").select("symbol,direction,source").eq("trade_date", d).eq("direction", "long").execute().data) or []
            for it in pool:
                bars = (sb.table("intraday_5min_bars").select("bar_time,open,high,low,close").eq("trade_date", d).eq("symbol", it["symbol"])
                        .order("bar_time").execute().data) or []
                r = PE.eval_long10(bars, _df(it["symbol"]), d, FL.long_entry_hint)
                r.update(date=d, symbol=it["symbol"], source=it["source"])
                rows10.append(r)
        for lab, flt in (("全部", lambda r: True), ("僅主戰清單", lambda r: r["source"] == "focus_main")):
            sub = [r for r in rows10 if flt(r)]
            grp = {}
            for v in ("pass", "fail", "unknown"):
                g = [r for r in sub if r["verdict"] == v]
                grp[v] = {"n_all": len(g), "r_e10_close": PE.summarize(g, "r_e10_close"), "r_e10_nextopen": PE.summarize(g, "r_e10_nextopen"),
                          "r_open_close": PE.summarize(g, "r_open_close")}
            rep["long10"][lab] = grp
        try:   # 診斷：日K 最後幾列（只看資料是否到當日、有無空值；寫私有表）
            _sy = next(iter(dfs), None)
            if _sy is not None and dfs[_sy] is not None:
                _t = dfs[_sy].tail(4)
                rep["diag_tail"] = {"sym": _sy, "rows": [{"d": i.strftime("%Y-%m-%d"), "o": None if v["Open"] != v["Open"] else round(float(v["Open"]), 2),
                                                          "c": None if v["Close"] != v["Close"] else round(float(v["Close"]), 2)} for i, v in _t.iterrows()]}
        except Exception as _de:  # noqa: BLE001
            rep["errors"].append(f"diag:{type(_de).__name__}")
        rep["long10_rows"] = [{k: r.get(k) for k in ("date", "symbol", "source", "verdict", "r_open_close", "r_e10_close", "r_e10_nextopen")} for r in rows10]
        # ②查7
        items = []
        for d in days:
            cfg = (sb.table("system_config").select("config_value").eq("config_key", f"focus_list:{d}").execute().data or [{}])[0].get("config_value")
            lst = []
            if cfg:
                v = json.loads(cfg) if isinstance(cfg, str) else cfg
                lst = [x for x in (v.get("list") or []) if x.get("direction") == "exit"]
            src = "real"
            if not lst:
                S = (sb.table("overnight_scan_results").select("scan_date").lt("scan_date", d).order("scan_date", desc=True).limit(1).execute().data or [{}])[0].get("scan_date")
                if S:
                    sc, off = [], 0
                    while True:
                        part = (sb.table("overnight_scan_results").select("symbol,matched_commands,score,card_snapshot").eq("scan_date", S).range(off, off + 999).execute().data) or []
                        sc += part
                        if len(part) < 1000:
                            break
                        off += 1000
                    try:
                        lst = [x for x in FL.build_preopen(sc, [], {}, bull=True) if x.get("direction") == "exit"]
                        src = "replay"
                    except Exception as e:  # noqa: BLE001
                        rep["errors"].append(f"q7_replay:{type(e).__name__}")
            for x in lst:
                items.append({"sell_day": d, "symbol": x["symbol"], "src": src})
        q7rows = []
        if items:
            api = _wc.open_shioaji_readonly(os.environ.get("SHIOAJI_API_KEY", "").strip(), os.environ.get("SHIOAJI_SECRET_KEY", "").strip())
            try:
                for it in items:
                    sym, dsell = it["symbol"], it["sell_day"]
                    df = _df(sym)
                    idx = [i.strftime("%Y-%m-%d") for i in df.index] if df is not None and len(df) else []
                    E = idx[idx.index(dsell) - 1] if dsell in idx and idx.index(dsell) > 0 else None
                    r = {"status": "no_data"}
                    if api is not None and E:
                        try:
                            kb = api.kbars(api.Contracts.Stocks[sym], start=E, end=E, timeout=60000)
                            ts, op, hi, lo, cl, vo = (list(getattr(kb, k, []) or []) for k in ("ts", "Open", "High", "Low", "Close", "Volume"))
                            b1 = MB.minute_bars([{"ts": ts[j], "Open": op[j], "High": hi[j], "Low": lo[j], "Close": cl[j], "Volume": vo[j]} for j in range(min(len(ts), len(cl)))])
                            b1 = [b for b in b1 if b[0].strftime("%Y-%m-%d") == E and b[0].hour * 60 + b[0].minute <= 13 * 60 + 14]
                            if b1:
                                _o, _c, pc, _n, _m = PE._daily_pair(df, E)
                                r = PE.eval_q7(b1[-1][4], pc, None, df, dsell)
                            else:
                                r = {"status": "no_1m"}
                        except Exception as e:  # noqa: BLE001
                            r = {"status": "no_1m"}
                            rep["errors"].append(f"{sym}:{type(e).__name__}")
                        time.sleep(0.4)
                    r.update(sell_day=dsell, entry_day=E, symbol=sym, src=it["src"])
                    q7rows.append(r)
            finally:
                try:
                    if api is not None:
                        api.logout()
                except Exception:  # noqa: BLE001
                    pass
        rep["q7"] = {"n_items": len(q7rows), "buy_1315_sell_open": PE.summarize(q7rows, "r_sell_open"),
                     "buy_1315_sell_close": PE.summarize(q7rows, "r_sell_close"),
                     "locked_skip": sum(1 for r in q7rows if r.get("status") == "locked_skip"),
                     "no_data": sum(1 for r in q7rows if r.get("status") in ("no_data", "no_1m"))}
        rep["q7_rows"] = q7rows
        rep["note"] = "樣本僅近數個交易日、同日多檔非獨立，n<30 僅供觀察；10:00 規則 5 分K 只到 09:55；查7 鎖漲停(≥+9.4%)視為買不到；成本 0.585%"
        status = "normal"
    except Exception as e:  # noqa: BLE001
        rep["error"] = f"{type(e).__name__}: {e}"[:300]
        status = "error"
    try:
        sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID") or "local", "summary": "provisional_eval", "report": rep}).execute()
    except Exception as e:  # noqa: BLE001
        print(f"[暫定規則實測] 寫入失敗：{type(e).__name__}")
    msg = f"暫定規則實測：10:00 多方 {len(rep.get('long10_rows', []))} 筆、查7 13:15 {rep.get('q7', {}).get('n_items', 0)} 筆（{status}）"
    print(f"[暫定規則實測] {msg}")
    return msg


def stage_mdj_archive(sb):
    """【2026-10-21 老闆：MoneyDJ 資料備份後刪除】mdj_trust_hold（official_open_data）→ 壓縮 CSV → Supabase Storage 私有桶 archive（不佔 500MB 資料庫額度）
    → 下載回來逐列驗證（列數、sha256）→ 驗證通過且手動指定 diag_symbol=DELETE 才分日刪除資料庫內該資料集。
    只動 dataset=mdj_trust_hold；公開日誌只印數量；結果寫私有表 ui_selftest_reports（summary=mdj_archive）。"""
    import csv
    import gzip
    import hashlib
    import io
    now = datetime.now(TAIPEI_TZ)
    name = "mdj_trust_hold_20261021.csv.gz"
    cols = ["t_sh", "t_net", "f_sh", "f_net", "d_sh", "d_net", "tot_sh", "f_pct", "inst_pct", "t_pct", "shares_implied"]
    rep = {"kind": "mdj_archive", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "file": name}
    do_delete = (os.environ.get("DIAG_SYMBOL") or "").strip().upper() == "DELETE"   # 手動觸發時 diag_symbol=DELETE 才刪
    try:
        total = sb.table("official_open_data").select("id", count="exact").eq("dataset", "mdj_trust_hold").limit(1).execute().count
        rep["db_rows"] = total
        dates = []
        off = 0
        # 取全部日期（每日約 989 列；以日期分批避免單次回傳上限與逾時）
        d0 = datetime(2025, 10, 1).date()
        d1 = now.date()
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["symbol", "data_date"] + cols)
        n = 0
        d = d0
        while d <= d1:
            ds = d.strftime("%Y-%m-%d")
            part = (sb.table("official_open_data").select("symbol,data_date,payload").eq("dataset", "mdj_trust_hold").eq("data_date", ds)
                    .limit(2000).execute().data) or []
            for r in sorted(part, key=lambda x: x["symbol"]):
                pl = r.get("payload") or {}
                w.writerow([r["symbol"], str(r["data_date"])[:10]] + [pl.get(c) for c in cols])
                n += 1
            if part:
                dates.append(ds)
            d += timedelta(days=1)
        raw = buf.getvalue().encode("utf-8")
        gz = gzip.compress(raw, 9)
        sha = hashlib.sha256(gz).hexdigest()
        rep.update(exported_rows=n, days=len(dates), raw_bytes=len(raw), gz_bytes=len(gz), sha256=sha)
        try:
            sb.storage.create_bucket("archive", options={"public": False})
        except Exception as e:  # noqa: BLE001
            rep["bucket_note"] = f"{type(e).__name__}"   # 已存在也會到這裡
        sb.storage.from_("archive").upload(name, gz, {"content-type": "application/gzip", "upsert": "true"})
        back = sb.storage.from_("archive").download(name)
        ok_sha = hashlib.sha256(back).hexdigest() == sha
        rows_back = sum(1 for _ in csv.reader(io.StringIO(gzip.decompress(back).decode("utf-8")))) - 1
        rep.update(downloaded_ok=ok_sha, rows_back=rows_back)
        verified = bool(ok_sha and rows_back == n == total and n > 0)
        rep["verified"] = verified
        deleted = 0
        if verified and do_delete:
            for ds in dates:
                sb.table("official_open_data").delete().eq("dataset", "mdj_trust_hold").eq("data_date", ds).execute()
                deleted += 1
            left = sb.table("official_open_data").select("id", count="exact").eq("dataset", "mdj_trust_hold").limit(1).execute().count
            rep.update(deleted_days=deleted, rows_left=left)
        status = "normal" if verified else "error"
    except Exception as e:  # noqa: BLE001
        rep["error"] = f"{type(e).__name__}: {e}"[:300]
        status = "error"
    try:
        sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID") or "local", "summary": "mdj_archive", "report": rep}).execute()
    except Exception as e:  # noqa: BLE001
        print(f"[MDJ備份] 寫入失敗：{type(e).__name__}")
    msg = (f"MDJ 備份：資料庫 {rep.get('db_rows')} 列、匯出 {rep.get('exported_rows')} 列、驗證={rep.get('verified')}、"
           f"刪除天數={rep.get('deleted_days', 0)}" + (f"｜錯誤 {rep['error'][:80]}" if rep.get("error") else ""))
    print(f"[MDJ備份] {msg}")
    return msg


def stage_intraday_research(sb):
    """【2026-10-17】盤中研究（邏輯與限制見 intraday_research.py）：多方盤中替代條件、查8 買賣時點網格、時段驗證。
    母體 A＝成交值前 RA（預設 60）；母體 B＝近一年單日漲>5% 次數最多的 RB 檔（預設 80，查8 用）。永豐 1 分K BT_DAYS（預設 330）天，
    剩餘額度<40MB 即停止抓取。只查行情、不下單；結果只寫 ui_selftest_reports（summary=intraday_research）。"""
    import yfinance as _yf
    import intraday_macd_bt as MB
    import intraday_research as IR
    now = datetime.now(TAIPEI_TZ)
    ra, rb = int(os.environ.get("RA") or 60), int(os.environ.get("RB") or 80)
    span = int(os.environ.get("BT_DAYS") or 330)
    rep = {"kind": "intraday_research", "at": now.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        last = (sb.table("twse_market_snapshot").select("trade_date").not_.is_("trading_value", "null")   # 【2026-10-17】避開成交值全空的日子（DESC 排序 NULL 在前＝隨機母體）
                .order("trade_date", desc=True).limit(1).execute().data or [{}])[0].get("trade_date")
        rows0 = (sb.table("twse_market_snapshot").select("symbol,trading_value").eq("trade_date", last)
                 .order("trading_value", desc=True).limit(700).execute().data) or []
        pool = [r["symbol"] for r in rows0 if str(r.get("symbol", "")).isdigit() and len(str(r["symbol"])) == 4 and not str(r["symbol"]).startswith("00")]
        A = pool[:ra]
        cnt = {}
        for sym in pool[:500]:
            if sym in A:
                continue
            try:
                h = _yf.Ticker(f"{sym}.TW").history(period="1y", auto_adjust=False, timeout=15)
                c = h["Close"].dropna()
                cnt[sym] = int(((c / c.shift(1) - 1) > 0.05).sum())
            except Exception:  # noqa: BLE001
                continue
            time.sleep(0.1)
        B = [s for s, _ in sorted(cnt.items(), key=lambda x: -x[1])[:rb]]
        if (os.environ.get("RB_MODE") or os.environ.get("DIAG_SYMBOL") or "").strip() == "turnover":   # 不挑「過去常大漲」的股票，避免選樣偏誤
            B = [s for s in pool[ra:] if s in cnt][:rb]
        api = _wc.open_shioaji_readonly(os.environ.get("SHIOAJI_API_KEY", "").strip(), os.environ.get("SHIOAJI_SECRET_KEY", "").strip())
        if api is None:
            raise RuntimeError("Shioaji 登入失敗")
        start, end = (now - timedelta(days=span)).strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d")
        raw, errs, stopped = {}, [], False
        try:
            for i, sym in enumerate(A + B):
                if i % 10 == 0:
                    try:
                        u = api.usage()
                        if getattr(u, "remaining_bytes", 10 ** 9) < 40 * 1024 * 1024:
                            stopped = True
                            break
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    kb = api.kbars(api.Contracts.Stocks[sym], start=start, end=end, timeout=60000)
                    ts, op, hi, lo, cl, vo = (list(getattr(kb, k, []) or []) for k in ("ts", "Open", "High", "Low", "Close", "Volume"))
                    mrows = [{"ts": ts[j], "Open": op[j], "High": hi[j], "Low": lo[j], "Close": cl[j], "Volume": vo[j]}
                             for j in range(min(len(ts), len(op), len(hi), len(lo), len(cl), len(vo)))]
                    b1 = MB.minute_bars(mrows)
                    if b1:
                        raw[sym] = IR.day_map(b1)
                except Exception as e:  # noqa: BLE001
                    errs.append(f"{sym}:{type(e).__name__}")
                time.sleep(0.4)
            try:
                rep["shioaji_usage"] = str(api.usage())[:200]
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                api.logout()
            except Exception:  # noqa: BLE001
                pass
        per = {s: {d: IR.day_stats(v) for d, v in dd.items() if v} for s, dd in raw.items()}
        rep["A"] = IR.part_a({s: per[s] for s in A if s in per})
        rep["B"] = IR.part_b({s: per[s] for s in (A + B) if s in per}, raw)
        rep["C"] = IR.part_c({s: raw[s] for s in A if s in raw})
        allp = {s: per[s] for s in (A + B) if s in per}
        for _k, _fn in (("D", IR.part_d), ("E", IR.part_e), ("F", IR.part_f)):
            try:
                rep[_k] = _fn(allp)
            except Exception as e:  # noqa: BLE001
                rep[_k] = {"error": f"{type(e).__name__}: {e}"[:200]}
        rep.update({"n_A": sum(1 for s in A if s in raw), "n_B": sum(1 for s in B if s in raw), "stopped_by_quota": stopped,
                    "errors": errs[:10]})
        status = "normal"
    except Exception as e:  # noqa: BLE001
        rep["error"] = f"{type(e).__name__}: {e}"[:300]
        status = "error"
    msg = f"盤中研究：A {rep.get('n_A', 0)} 檔、B {rep.get('n_B', 0)} 檔" + (f"｜錯誤 {rep['error']}" if rep.get("error") else "")
    print(f"[盤中研究] {msg}")
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "intraday_research", "report": rep}).execute()
    _log_stage_run(sb, "intraday_research", now.strftime("%Y-%m-%d"), picked_count=ra + rb, executed_count=len(rep.get("errors", [])),
                   gate_status=status, note=msg[:300])
    return msg


def stage_diag_issuer_lists(sb):
    """【2026-10-12｜54C】已讀條款、確認可用的投信（中信／群益／台新／凱基）公告列表頁，實測：robots 是否允許、
    一般 requests 是否取得、HTML 內有幾個 PDF 連結、其中收益分配相關幾個。只讀；明細寫 ui_selftest_reports（diag_issuer_lists:…）。"""
    import etf_issuer_scan as IS
    import etf_issuer_crawl as IC
    now = datetime.now(TAIPEI_TZ)
    cands = {
        "凱基": ["https://www.kgifund.com.tw/", "https://www.kgifund.com.tw/Fund/DividendList?Type=ETF",
                 "https://www.kgifund.com.tw/Service/InfoExpose?Tab=6175", "https://www.kgifund.com.tw/Service/InfoExpose?Tab=6177"],
        "中信": ["https://www.ctbcinvestments.com.tw/Etf", "https://www.ctbcinvestments.com.tw/"],
        "群益": ["https://www.capitalfund.com.tw/etfdividend", "https://www.capitalfund.com.tw/service/news",
                 "https://www.capitalfund.com.tw/etf"],
        "台新": ["https://www.tsit.com.tw/News/ImportantAnnouncement", "https://www.tsit.com.tw/ETF",
                 "https://www.tsit.com.tw/Fund/FundListDIV"],
    }
    rep = {"kind": "diag_issuer_lists", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "items": []}
    for issuer, urls in cands.items():
        for u in urls:
            it = {"issuer": issuer, "url": u}
            try:
                it["robots_ok"] = bool(IS.robots_allows(u))
                if it["robots_ok"]:
                    r = requests.get(u, timeout=30)
                    it["status"] = r.status_code
                    links = IC.extract_links(r.text, u) if r.status_code == 200 else []
                    it["pdf_links"] = len(links)
                    div = [(a, t) for a, t in links if IC.is_dividend_notice(t, a)]
                    it["dividend_pdf_links"] = len(div)
                    it["sample"] = [{"u": a[-90:], "t": t[:60]} for a, t in div[:3]]
                    it["all_sample"] = [{"u": a[-110:], "t": t[:40]} for a, t in links[:4]]
            except Exception as e:  # noqa: BLE001
                it["error"] = f"{type(e).__name__}: {e}"[:150]
            rep["items"].append(it)
    tot = sum(i.get("dividend_pdf_links", 0) for i in rep["items"])
    msg = f"投信列表探測：{len(rep['items'])} 頁｜可抓 {sum(1 for i in rep['items'] if i.get('status') == 200)} 頁｜收益分配 PDF 連結共 {tot} 個"
    print(f"[投信列表探測] {msg}")
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""),
                                            "summary": "diag_issuer_lists:normal", "report": rep}).execute()
    _log_stage_run(sb, "diag_issuer_lists", now.strftime("%Y-%m-%d"), picked_count=len(rep["items"]), executed_count=tot,
                   gate_status="normal", note=msg[:300])
    return msg


def stage_diag_tpex_broker(sb):
    """【2026-10-12】實測櫃買 OpenAPI「上櫃熱門股證券商進出排行」能否當分點替代來源（條款第5條：官方 OpenAPI 屬站方同意之介接方式；
    資料授權見政府資料開放平臺）。只手動觸發；公開日誌只印數量，樣本寫 ui_selftest_reports（diag_tpex_broker:…）。"""
    import requests as _rq
    now = datetime.now(TAIPEI_TZ)
    base = "https://www.tpex.org.tw/openapi/v1/"
    rep = {"kind": "diag_tpex_broker", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "endpoints": {}}
    for name in ("tpex_active_broker_volume", "tpex_daily_broker2", "tpex_mainboard_daily_close_quotes"):
        item = {}
        try:
            r = _rq.get(base + name, headers={"Accept": "application/json", "User-Agent": "warroom-research/1.0"}, timeout=30)
            item["status"] = r.status_code
            rows = r.json() if r.status_code == 200 else []
            item["rows"] = len(rows)
            if rows:
                item["keys"] = list(rows[0].keys())
                item["dates"] = sorted({str(x.get("Date")) for x in rows})[:5]
                item["sample"] = rows[:6]
                if name == "tpex_active_broker_volume":
                    stocks = {}
                    for x in rows:
                        stocks.setdefault(x.get("SecuritiesCompanyCodeAndCompanyName"), []).append(x)
                    item["distinct_stocks"] = len(stocks)
                    item["firms_per_stock_max"] = max(len(v) for v in stocks.values())
                    item["firms_per_stock_min"] = min(len(v) for v in stocks.values())
                    item["stock_sample"] = list(stocks)[:12]
        except Exception as e:
            item["error"] = f"{type(e).__name__}: {e}"[:200]
        rep["endpoints"][name] = item
    ab = rep["endpoints"].get("tpex_active_broker_volume", {})
    ok = ab.get("status") == 200 and ab.get("rows", 0) > 0
    status = "normal" if ok else "error"
    msg = (f"櫃買券商進出排行：HTTP {ab.get('status')}｜{ab.get('rows', 0)} 列｜{ab.get('distinct_stocks', 0)} 檔｜"
           f"每檔 {ab.get('firms_per_stock_min', 0)}~{ab.get('firms_per_stock_max', 0)} 家券商｜資料日 {ab.get('dates')}")
    print(f"[櫃買券商診斷] {msg}")
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""),
                                            "summary": f"diag_tpex_broker:{status}", "report": rep}).execute()
    _log_stage_run(sb, "diag_tpex_broker", now.strftime("%Y-%m-%d"), picked_count=ab.get("distinct_stocks", 0),
                   executed_count=ab.get("rows", 0), gate_status=status, note=msg[:900])
    return msg


def stage_inst_history_backfill(sb):
    """【2026-10-16】三大法人歷史回補（2024-10-01 起，約2年）。手動觸發、可續跑；每次最多 250 檔，
    來源 FinMind 免費單檔；已有日期不覆蓋；實作與判斷依據見 inst_history_backfill.py。"""
    today = datetime.now(TAIPEI_TZ).date()
    run_date = today.strftime("%Y-%m-%d")
    try:
        import inst_history_backfill as IB
        syms = IB.list_symbols(sb)
        msg, summ = IB.sync(sb, _finmind_get, syms, today=today)
        print(f"[法人回補] {msg}")
        bad = summ.get("stopped_early") or summ.get("errors")
        _log_stage_run(sb, "inst_history_backfill", run_date, picked_count=int(summ.get("todo", 0)),
                       executed_count=int(summ.get("ok", 0)), gate_status="warning" if bad else "normal", note=msg[:900])
        return msg
    except Exception as e:
        err = f"法人歷史回補失敗：{type(e).__name__}: {e}"
        print(f"[法人回補] {err}")
        _log_stage_run(sb, "inst_history_backfill", run_date, gate_status="error", note=err[:300])
        return err


def stage_official_open_data_sync(sb):
    """【2026-10-16】證交所／櫃買 OpenAPI 公開資料每日同步：董監質押、內部人轉讓、停資停券、當沖註記、上櫃融資融券／借券／外資持股、
    注意累計、交易狀態、重大訊息、股東會；另把上櫃三大法人買賣超寫進 inst_holding（讓上櫃股進自動掃描）。
    實作與驗證規則在 official_open_data.py；排在 bundle_evening 第一個（早於 22:00 選股）。"""
    today = datetime.now(TAIPEI_TZ).date()
    run_date = today.strftime("%Y-%m-%d")
    try:
        import official_open_data as OD
        import requests as _rq
        msg, summ = OD.sync(sb, _rq.get, today=today)
        print(f"[官方公開資料] {msg}")
        _log_stage_run(sb, "official_open_data_sync", run_date, picked_count=len(summ.get("datasets", {})),
                       executed_count=int(summ.get("rows", 0)), gate_status="warning" if summ.get("errors") else "normal", note=msg[:900])
        return msg
    except Exception as e:
        err = f"官方公開資料同步失敗：{type(e).__name__}: {e}"
        print(f"[官方公開資料] {err}")
        _log_stage_run(sb, "official_open_data_sync", run_date, gate_status="error", note=err[:300])
        return err


def stage_trust_window_backtest(sb):
    """【2026-10-16】查4 投信買超 × 季底作帳窗口回測。實作與限制見 trust_window_backtest.py。
    只手動觸發；母體＝get_backtest_symbol_pool（BT_N 檔，預設 150）、近 BT_YEARS 年（預設 3）；結果只寫 ui_selftest_reports。"""
    import yfinance as _yf
    import trust_window_backtest as TW
    now = datetime.now(TAIPEI_TZ)
    n = int(os.environ.get("BT_N") or 150)
    years = int(os.environ.get("BT_YEARS") or 3)
    if (os.environ.get("BT_POOL") or "turnover") == "turnover":
        # 母體：最新一天上市成交值前 N（比追蹤清單更廣；仍有存活者偏誤）
        _last = (sb.table("twse_market_snapshot").select("trade_date").not_.is_("trading_value", "null")   # 【2026-10-17】避開成交值全空的日子
             .order("trade_date", desc=True).limit(1).execute().data) or []
        _rows = (sb.table("twse_market_snapshot").select("symbol,trading_value").eq("trade_date", _last[0]["trade_date"])
                 .order("trading_value", desc=True).limit(n * 2).execute().data) if _last else []
        symbols = [r["symbol"] for r in (_rows or []) if len(str(r["symbol"])) == 4 and str(r["symbol"])[0] != "0"][:n]
    else:
        symbols, _stale = get_backtest_symbol_pool(sb, limit=n)
    per, fail = [], 0
    for sym in symbols:
        try:
            df = _yf.Ticker(f"{sym}.TW").history(period=f"{years}y", auto_adjust=True, timeout=15)
            if df is None or df.empty:
                df = _yf.Ticker(f"{sym}.TWO").history(period=f"{years}y", auto_adjust=True, timeout=15)
            df = df.dropna(subset=["Close"])
            if len(df) < 120:
                fail += 1
                continue
            inst = fetch_institutional_history(sym, years, "")
            if inst is None or inst.empty or "t_buy" not in inst.columns:
                fail += 1
                continue
            tb = {str(k)[:10]: float(v) for k, v in inst["t_buy"].dropna().items()}
            per.append({"sym": sym, "dates": list(df.index.strftime("%Y-%m-%d")),
                        "px": [float(x) for x in df["Close"]], "tbuy": tb,
                        "vol": [float(x) for x in df["Volume"]]})
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[投信窗口回測] {sym} 略過：{type(e).__name__}")
        time.sleep(0.3)
    res = TW.analyze(TW.build_rows(per))
    res.update({"kind": "trust_window", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "years": years, "pool": len(symbols), "fail": fail})
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""),
                                            "summary": "trust_window", "report": res}).execute()
    msg = f"投信窗口回測：{res['n_stocks']} 檔、{res['n_rows']} 列、失敗 {fail}"
    print(f"[投信窗口回測] {msg}")
    _log_stage_run(sb, "trust_window_backtest", now.strftime("%Y-%m-%d"), picked_count=len(symbols),
                   executed_count=int(res["n_stocks"]), gate_status="warning" if fail > len(symbols) // 3 else "normal", note=msg)
    return msg


def stage_ex_div_runup_backtest(sb):
    """【2026-10-16】除息「前」行情回測（買在除息前 k 日、除息前一日賣）。實作與限制見 ex_div_runup.py。
    只手動觸發；每檔 1 次 FinMind 股價查詢；結果只寫 ui_selftest_reports（kind=ex_div_runup）。"""
    import json as _j
    import ex_div_runup as RU
    import etf_price_sync as PS
    now = datetime.now(TAIPEI_TZ)
    rows = (sb.table("system_config").select("config_key,config_value").like("config_key", "ex_div_fill_v1:%")
            .limit(2000).execute().data) or []
    per, fail = [], 0
    start = (now - timedelta(days=365 * 5 + 120)).strftime("%Y-%m-%d")
    for r in rows[:320]:
        sym = r["config_key"].split(":", 1)[1]
        try:
            v = r["config_value"]
            v = _j.loads(v) if isinstance(v, str) else v
            events = [(e[0], float(e[1])) for e in (v.get("events") or []) if e and float(e[1]) > 0]
        except Exception:
            continue
        if len(events) < 2:
            continue
        raw, kind = PS._fetch_data(_finmind_get, {"dataset": PS.DATASET, "data_id": sym, "start_date": start,
                                                  "end_date": now.strftime("%Y-%m-%d")})
        if kind == "error":
            fail += 1
            if fail >= 5:
                break
            continue
        closes, problems = PS.validate_rows(sym, raw)
        if problems or len(closes) < 300:
            fail += 1
            continue
        per.append({"sym": sym, "dates": [d for d, _ in closes], "px": [c for _, c in closes], "events": events})
        time.sleep(0.4)
    res = RU.analyze(per)
    res.update({"kind": "ex_div_runup", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "n_stocks": len(per), "fail": fail})
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""),
                                            "summary": "ex_div_runup", "report": res}).execute()
    msg = f"除息前行情回測：{len(per)} 檔、{res['n_events_total']} 次事件、失敗 {fail}"
    print(f"[除息前回測] {msg}")
    _log_stage_run(sb, "ex_div_runup_backtest", now.strftime("%Y-%m-%d"), picked_count=len(per),
                   executed_count=int(res["n_events_total"]), gate_status="warning" if fail else "normal", note=msg[:300])
    return msg


def _kinds(rows):
    """探測用：標的種類欄位的值分佈（前 12 種）。"""
    hdr = next((i for i, r in enumerate(rows) if any("標的代號" in c for c in r)), None)
    if hdr is None:
        return {"no_header": len(rows)}
    n = len(rows[hdr])
    ik = next((i for i, c in enumerate(rows[hdr]) if "標的種類" in c), None)
    cnt = {}
    for r in rows[hdr + 1:]:
        if ik is None or len(r) not in (n, n - 1):
            continue
        k = r[ik] if len(r) == n else r[ik - 1]
        cnt[k] = cnt.get(k, 0) + 1
    return dict(sorted(cnt.items(), key=lambda x: -x[1])[:12])


def stage_sitca_probe(sb):
    """【2026-10-16】投信投顧公會「季占基金淨資產1%以上」持股明細可行性探測（只手動）。
    環境變數 SITCA_YM（預設 202609）、SITCA_COMIDS（預設 A0005,A0010）。只印數量，結構摘要寫 ui_selftest_reports。"""
    import sitca_holdings as SH
    now = datetime.now(TAIPEI_TZ)
    ym = os.environ.get("SITCA_YM") or os.environ.get("DIAG_SYMBOL") or "202609"
    comids = [c.strip() for c in (os.environ.get("SITCA_COMIDS") or "A0005,A0010").split(",") if c.strip()]
    sess = requests.Session()
    sess.headers.update({"User-Agent": "Mozilla/5.0 (war-room research; low-frequency)"})
    out, total = [], {}
    for cid in comids:
        try:
            if "_base" not in locals():
                _base = SH.prepare_ym(sess, ym)
            rows, info = SH.fetch(sess, ym, cid, base_form=_base)
            agg = SH.aggregate(rows)
            hdr = next((r for r in rows if any("標的代號" in c for c in r)), [])
            out.append({"comid": cid, "status": info["status"], "bytes": info["bytes"], "rows": info["rows"],
                        "pager": info["pager"], "n_domestic": len(agg), "kinds": _kinds(rows), "header": [c[:30] for c in hdr[:12]],
                        "sample": [[c[:24] for c in r[:9]] for r in rows[1:6]]})
            for k, v in agg.items():
                total.setdefault(k, 0.0)
                total[k] += v["amt_all"]
            print(f"[SITCA探測] {cid} 狀態{info['status']} 列{info['rows']} 分頁{info['pager']} 國內個股{len(agg)}")
        except Exception as e:  # noqa: BLE001
            out.append({"comid": cid, "error": type(e).__name__})
            print(f"[SITCA探測] {cid} 失敗：{type(e).__name__}")
        time.sleep(1.5)
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "sitca_probe",
                                            "report": {"kind": "sitca_probe", "ym": ym, "at": now.strftime("%Y-%m-%d %H:%M:%S"),
                                                       "per_company": out, "n_symbols": len(total)}}).execute()
    msg = f"SITCA 探測：{len(comids)} 家、合計國內個股 {len(total)} 檔"
    _log_stage_run(sb, "sitca_probe", now.strftime("%Y-%m-%d"), picked_count=len(comids), executed_count=len(total),
                   gate_status="normal", note=msg)
    return msg


def stage_sitca_holdings_sync(sb):
    """【2026-10-16】SITCA 季持股明細（淨值占比≥1%）→ 逐檔彙總 → official_open_data(dataset=sitca_trust_hold)。
    SITCA_YMS＝逗號年月（預設最新一季；'ALL'＝頁面所有季）。驗證：國內個股 ≥100 檔且含 2330，否則整季退回不寫入。
    公開頁、低頻率（每請求 ≥1.5 秒）。限制見 sitca_holdings.py。只印數量。"""
    import sitca_holdings as SH
    now = datetime.now(TAIPEI_TZ)
    sess = requests.Session()
    sess.headers.update({"User-Agent": "Mozilla/5.0 (war-room research; low-frequency)"})
    coms, yms_all = SH.list_companies_months(sess)
    want = (os.environ.get("SITCA_YMS") or os.environ.get("DIAG_SYMBOL") or "").strip()
    yms = yms_all if want.upper() == "ALL" else ([w.strip() for w in want.split(",") if w.strip()] or yms_all[-1:])
    ok_q, bad_q, written = 0, [], 0
    for ym in yms:
        tot, fails, seen = {}, 0, set()
        try:
            base = SH.prepare_ym(sess, ym)
        except Exception as e:  # noqa: BLE001
            print(f"[SITCA持股] {ym} 切換年月失敗：{type(e).__name__}")
            bad_q.append(ym)
            continue
        for cid in coms:
            try:
                rows, info = SH.fetch(sess, ym, cid, base_form=base)
                agg = SH.aggregate(rows)
                _sig = hash(tuple(tuple(r) for r in rows[:30]))
                if rows and _sig in seen:
                    fails += 1
                    print(f"[SITCA持股] {ym} {cid} 與其他公司結果相同（疑似未切換公司），略過")
                    continue
                if rows:
                    seen.add(_sig)
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"[SITCA持股] {ym} {cid} 失敗：{type(e).__name__}")
                continue
            for k, v in agg.items():
                d = tot.setdefault(k, {"amt_all": 0.0, "funds_all": 0, "amt_active": 0.0, "funds_active": 0})
                for f in d:
                    d[f] += v[f]
            time.sleep(1.5)
        if len(tot) < 100 or "2330" not in tot or fails > len(coms) // 3:
            bad_q.append(ym)
            print(f"[SITCA持股] {ym} 驗證不過（個股{len(tot)}、失敗{fails}），退回不寫入")
            continue
        dd = SH.quarter_end(ym)
        recs = [{"dataset": "sitca_trust_hold", "data_date": dd, "symbol": k,
                 "payload": {kk: (round(vv, 0) if isinstance(vv, float) else vv) for kk, vv in v.items()},
                 "source_url": SH.URL} for k, v in tot.items()]
        for i in range(0, len(recs), 500):
            sb.table("official_open_data").upsert(recs[i:i + 500], on_conflict="dataset,data_date,symbol").execute()
        ok_q += 1
        written += len(recs)
        print(f"[SITCA持股] {ym} 寫入 {len(recs)} 檔（失敗公司 {fails}）")
    msg = f"SITCA 持股：{ok_q}/{len(yms)} 季通過、寫入 {written} 列、退回 {len(bad_q)} 季"
    _log_stage_run(sb, "sitca_holdings_sync", now.strftime("%Y-%m-%d"), picked_count=len(yms), executed_count=written,
                   gate_status="warning" if bad_q else "normal", note=msg[:300])
    return msg


def stage_trust_hold_backtest(sb):
    """【2026-10-16】投信持股占比（SITCA 季持股彙總 ÷ 市值）× 後續報酬回測。限制見 trust_hold_backtest.py。
    只手動；母體＝SITCA 資料中主動型持有金額前 BT_N（預設 200）且有股數者；yfinance 近 5 年；結果只寫 ui_selftest_reports。"""
    import yfinance as _yf
    import trust_hold_backtest as TH
    now = datetime.now(TAIPEI_TZ)
    n = int(os.environ.get("BT_N") or 200)
    holds, qs = {}, set()
    for off in range(0, 40000, 1000):
        rows = (sb.table("official_open_data").select("data_date,symbol,payload").eq("dataset", "sitca_trust_hold")
                .range(off, off + 999).execute().data) or []
        for r in rows:
            holds.setdefault(r["data_date"], {})[r["symbol"]] = r["payload"]
            qs.add(r["data_date"])
        if len(rows) < 1000:
            break
    quarters = sorted(qs)
    if len(quarters) < 4:
        msg = f"SITCA 季數不足（{len(quarters)}）"
        print(f"[投信持股回測] {msg}")
        return msg
    latest = holds[quarters[-1]]
    cand = sorted(latest, key=lambda s: -float(latest[s].get("amt_active") or 0))
    cand = [s for s in cand if len(s) == 4 and s.isdigit() and s[0] != "0"][:n * 2]
    sh = {}
    for i in range(0, len(cand), 200):
        for r in (sb.table("stock_shares_outstanding").select("symbol,shares").in_("symbol", cand[i:i + 200]).execute().data or []):
            sh[r["symbol"]] = float(r["shares"])
    per, fail = {}, 0
    for sym in [s for s in cand if s in sh][:n]:
        try:
            df = _yf.Ticker(f"{sym}.TW").history(period="6y", auto_adjust=False, timeout=15)
            if df is None or df.empty:
                df = _yf.Ticker(f"{sym}.TWO").history(period="6y", auto_adjust=False, timeout=15)
            df = df.dropna(subset=["Close"])
            if len(df) < 300:
                fail += 1
                continue
            per[sym] = {"dates": list(df.index.strftime("%Y-%m-%d")), "px": [float(x) for x in df["Close"]], "shares": sh[sym]}
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[投信持股回測] {sym} 略過：{type(e).__name__}")
        time.sleep(0.3)
    rows = TH.build_rows(per, holds, quarters)
    res = TH.analyze(rows)
    res.update({"kind": "trust_hold", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "n_stocks": len(per), "fail": fail,
                "quarters": quarters})
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "trust_hold",
                                            "report": res}).execute()
    msg = f"投信持股回測：{len(per)} 檔、{len(quarters)} 季、{len(rows)} 列、失敗 {fail}"
    print(f"[投信持股回測] {msg}")
    _log_stage_run(sb, "trust_hold_backtest", now.strftime("%Y-%m-%d"), picked_count=len(per), executed_count=len(rows),
                   gate_status="normal", note=msg[:300])
    return msg


def stage_mdj_trust_sync(sb):
    """【2026-10-16】MoneyDJ 個股法人持股（逐日投信估計持股/比率）→ official_open_data(dataset=mdj_trust_hold)。
    DIAG_SYMBOL＝逗號代號或 ALL（預設 ALL＝最新交易日上市櫃 4 碼個股）；MDJ_DAYS＝回補天數（預設 364，每日增量可設 12）。
    驗證見 mdj_trust.py（加總一致、比重範圍、推算股數穩定）；不過的整檔退回。低頻率、只印數量。"""
    import mdj_trust as MJ
    now = datetime.now(TAIPEI_TZ)
    if not MJ.MDJ_ALLOWED:
        msg = "MDJ 投信持股：MoneyDJ 使用條款明確禁止自動化下載，已停用（未取得同意前不抓）"
        print(f"[MDJ投信] {msg}")
        _log_stage_run(sb, "mdj_trust_sync", now.strftime("%Y-%m-%d"), picked_count=0, executed_count=0,
                       gate_status="normal", note=msg)
        return msg
    want = (os.environ.get("DIAG_SYMBOL") or "ALL").strip()
    days = int(os.environ.get("MDJ_DAYS") or 364)
    if want.upper() == "ALL":
        _last = (sb.table("twse_market_snapshot").select("trade_date").not_.is_("trading_value", "null")   # 【2026-10-17】避開成交值全空的日子
             .order("trade_date", desc=True).limit(1).execute().data) or []
        rows0 = (sb.table("twse_market_snapshot").select("symbol,trading_value").eq("trade_date", _last[0]["trade_date"])
                 .order("trading_value", desc=True).limit(1500).execute().data) if _last else []
        syms = [r["symbol"] for r in rows0 if len(str(r["symbol"])) == 4 and str(r["symbol"]).isdigit() and str(r["symbol"])[0] != "0"]
        syms = syms[int(os.environ.get("MDJ_OFFSET") or 0):][:int(os.environ.get("MDJ_LIMIT") or 1500)]
    else:
        syms = [s.strip() for s in want.split(",") if s.strip()]
    d1 = now.date()
    d0 = d1 - timedelta(days=min(days, 364))
    sess = requests.Session()
    sess.headers.update({"User-Agent": "Mozilla/5.0 (war-room research; low-frequency)"})
    ok, bad, empty, nrows = 0, 0, 0, 0
    for sym in syms:
        try:
            r = sess.get(MJ.BASE, params={"a": sym, "c": d0.isoformat(), "d": d1.isoformat()}, timeout=30)
            rows, rej = MJ.parse(r.text)
        except Exception as e:  # noqa: BLE001
            bad += 1
            print(f"[MDJ投信] {sym} 失敗：{type(e).__name__}")
            time.sleep(1.2)
            continue
        if not rows:
            empty += 1
        else:
            stable, dev = MJ.stability_ok(rows)
            if rej > max(2, len(rows) // 5) or not stable:
                bad += 1
                print(f"[MDJ投信] {sym} 驗證不過（列{len(rows)} 退回{rej} 股數偏離{dev:.2%}）")
            else:
                recs = [{"dataset": "mdj_trust_hold", "data_date": x["date"], "symbol": sym,
                         "payload": {k: x[k] for k in ("f_net", "t_net", "d_net", "f_sh", "t_sh", "d_sh", "tot_sh", "f_pct", "inst_pct", "t_pct", "shares_implied")},
                         "source_url": MJ.BASE} for x in rows]
                for i in range(0, len(recs), 500):
                    sb.table("official_open_data").upsert(recs[i:i + 500], on_conflict="dataset,data_date,symbol").execute()
                ok += 1
                nrows += len(recs)
        time.sleep(1.2)
    msg = f"MDJ 投信持股：{len(syms)} 檔、成功 {ok}、無資料 {empty}、退回/失敗 {bad}、寫入 {nrows} 列"
    print(f"[MDJ投信] {msg}")
    _log_stage_run(sb, "mdj_trust_sync", now.strftime("%Y-%m-%d"), picked_count=len(syms), executed_count=nrows,
                   gate_status="warning" if bad > len(syms) // 5 else "normal", note=msg[:300])
    return msg


def stage_cmd_deep_backtest(sb):
    """【2026-10-17】查指令深度回測（原規則＋名稱忠實版變體；隔日開盤進場、5/10/20 日、MAE、樣本內外、逐年）。
    邏輯與限制見 cmd_deep_bt.py。BT_N（預設 150）、BT_YEARS（預設 5）。FinMind 每檔 3 次（法人、營收、本益比）。
    只手動；結果只寫 ui_selftest_reports（summary=cmd_deep_bt）。"""
    import yfinance as _yf
    import cmd_deep_bt as CB
    now = datetime.now(TAIPEI_TZ)
    n = int(os.environ.get("BT_N") or 150)
    years = int(os.environ.get("BT_YEARS") or 5)
    _wc.get_threshold = lambda k: _wc.DEFAULT_THRESHOLDS[k]   # 排程環境不用 streamlit session（避免大量警告）
    _last = (sb.table("twse_market_snapshot").select("trade_date").not_.is_("trading_value", "null")   # 【2026-10-17】避開成交值全空的日子
             .order("trade_date", desc=True).limit(1).execute().data) or []
    _rows = (sb.table("twse_market_snapshot").select("symbol,trading_value").eq("trade_date", _last[0]["trade_date"])
             .order("trading_value", desc=True).limit(n * 2).execute().data) if _last else []
    symbols = [r["symbol"] for r in (_rows or []) if len(str(r["symbol"])) == 4 and str(r["symbol"]).isdigit() and str(r["symbol"])[0] != "0"][:n]
    # 【2026-10-17】母體選法會大幅改變結論（成交值前 N＝近期熱門股，偏向動能；之前一次因成交值全空變成隨機母體）。
    # DIAG_SYMBOL=random:N → 從全部上市普通股以固定種子隨機抽 N 檔（較少選樣偏誤），結果標註 pool_mode。
    pool_mode = "turnover_top"
    _dg = (os.environ.get("DIAG_SYMBOL") or "").strip()
    if _dg.startswith("random"):
        import random as _rnd
        _alln, _off = [], 0
        while True:
            _pp = (sb.table("twse_market_snapshot").select("symbol").eq("trade_date", _last[0]["trade_date"])
                   .order("symbol").range(_off, _off + 999).execute().data) or []
            _alln += [r["symbol"] for r in _pp if len(str(r["symbol"])) == 4 and str(r["symbol"]).isdigit() and str(r["symbol"])[0] != "0"]
            if len(_pp) < 1000:
                break
            _off += 1000
        _t2 = _dg.split(":")[1].strip().lower() if ":" in _dg else ""
        n = 99999 if _t2 in ("all", "全部") else (int(_t2) if _t2.isdigit() else n)
        symbols, pool_mode = _bt_pool(sb, n)   # 【2026-10-19】與 FinMind 補抓／分點回補同一組母體（原 300 檔固定＋再抽 n−300）
    rows, fail, cover = [], 0, {"inst": 0, "rev": 0, "pe": 0}
    mkt_bull = {}
    try:   # 大盤多頭濾網：加權指數收盤 > 60 日均線（當天收盤後可知，無前視）
        _tw = _yf.Ticker("^TWII").history(period=f"{years + 1}y", auto_adjust=False, timeout=20)
        _c = _tw["Close"]
        _m = _c.rolling(60).mean()
        mkt_bull = {d.strftime("%Y-%m-%d"): bool(c > m) for d, c, m in zip(_c.index, _c, _m) if m == m}
    except Exception as e:  # noqa: BLE001
        print(f"[查指令深度回測] 加權指數取得失敗，大盤濾網組留空：{type(e).__name__}")
    for sym in symbols:
        try:
            import bt_cache as _BC   # 【2026-10-17】回測資料留存快取（見 bt_cache.py）
            df = _BC.get_daily(sym, years + 1, True, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=True, timeout=20))
            df = df.dropna(subset=["Close"]) if df is not None else None
            if df is None or len(df) < 300:
                fail += 1
                continue
            df.index = df.index.tz_localize(None) if df.index.tz is not None else df.index
            inst = rev = pe = None
            try:
                inst = _BC.get_obj("fm_inst", f"{sym}_{years}", lambda: _wc.fetch_institutional_history(sym, years, ""))
                cover["inst"] += int(inst is not None and len(inst) > 0)
            except Exception:  # noqa: BLE001
                inst = None
            try:
                rev = _BC.get_obj("fm_rev", f"{sym}_{years}", lambda: _wc.fetch_revenue_history_lagged(sym, years, ""))
                cover["rev"] += int(rev is not None and len(rev) > 0)
            except Exception:  # noqa: BLE001
                rev = None
            try:
                _p = _BC.get_obj("fm_pe", f"{sym}_{years + 3}", lambda: _wc.fetch_pe_history(sym, "", years=years + 3))
                if _p is not None and not _p.empty and "PER" in _p.columns:
                    _s = _p.dropna(subset=["PER"]).set_index("date")["PER"]
                    _s = _s[_s > 0].sort_index()
                    _s.index = [str(x)[:10] for x in _s.index]
                    pe = _s if not _s.empty else None
                    cover["pe"] += int(pe is not None)
            except Exception:  # noqa: BLE001
                pe = None
            rows += CB.build_rows(sym, df, inst=inst, rev=rev, pe=pe, eval_fn=_wc.evaluate_single_condition,
                                  lookup_rev=_wc._lookup_lagged_revenue, pe_landmine=_wc.PE_LANDMINE,
                                  vol_surge=_wc.DEFAULT_THRESHOLDS["vol_ratio_surge"], vol_low=_wc.DEFAULT_THRESHOLDS["vol_ratio_low"],
                                  feat_fn=_wc.compute_rule_features, cycle_fn=_wc.rev_cycle_up, yoys_fn=_wc._rev_yoys_asof,
                                  mkt_bull=mkt_bull, kline_fn=_wc.detect_k_line_patterns_v152)
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[查指令深度回測] {sym} 略過：{type(e).__name__}")
        time.sleep(0.3)
    res = CB.analyze(rows)
    try:
        res["_focus"] = {k: CB.analyze_focus(rows, key=k) for k in ("c32_and", "c32_or", "c3", "m2", "m3")}
        try:   # 【2026-10-19】5 年回補主戰清單波段軌道（前 1／3／5 檔，持有 5／10／20 日）
            res["_live_replay"] = CB.replay_live(rows)
        except Exception as _le:  # noqa: BLE001
            print(f"[查指令深度回測] 清單回補略過：{type(_le).__name__}")
    except Exception as e:  # noqa: BLE001
        res["_focus"] = {"error": type(e).__name__}
    try:
        import bt_cache as _BC
        res["_cache"] = _BC.summary()
    except Exception:  # noqa: BLE001
        pass
    res["_meta"] = {"kind": "cmd_deep_bt", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "pool": len(symbols), "fail": fail, "pool_mode": pool_mode,
                    "rows": len(rows), "coverage": cover, "years": years, "is_end": CB.IS_END,
                    "first": min((r["date"] for r in rows), default=None), "last": max((r["date"] for r in rows), default=None)}
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "cmd_deep_bt", "report": res}).execute()
    try:   # 【2026-10-20】每檔個股各條件 × 5/10/20 日（不重疊事件）的勝率，供頁面「最佳持有勝率」改看本股；只寫私有表
        _ps = CB.per_symbol_stats(rows)
        sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "cmd_sym_stats",
                                                "report": {"_meta": {"at": now.strftime("%Y-%m-%d %H:%M:%S"), "pool": len(symbols),
                                                                     "pool_mode": pool_mode, "years": years, "cost": CB.SYM_COST,
                                                                     "horizons": [5, 10, 20]}, "s": _ps}}).execute()
        print(f"[查指令深度回測] 個股勝率：{len(_ps)} 檔")
    except Exception as _pe:  # noqa: BLE001
        print(f"[查指令深度回測] 個股勝率寫入失敗：{type(_pe).__name__}")
    msg = f"查指令深度回測：{len(symbols)} 檔、{len(rows)} 列、失敗 {fail}、法人覆蓋 {cover['inst']}、營收 {cover['rev']}、本益比 {cover['pe']}"
    print(f"[查指令深度回測] {msg}")
    _log_stage_run(sb, "cmd_deep_backtest", now.strftime("%Y-%m-%d"), picked_count=len(symbols), executed_count=len(rows),
                   gate_status="warning" if fail > len(symbols) // 3 else "normal", note=msg[:300])
    return msg


def stage_cmd_playbook_bt(sb):
    """【2026-10-21 老闆：重寫回測——全部查X × 台股大盤 × 美股，5 年，每個指令用自己的進出場規則；查4 要看季底前一月與當月】
    邏輯、規則依據與限制見 cmd_playbook_bt.py。訊號判斷沿用 cmd_deep_bt.build_rows（與線上 evaluate_single_condition 同一套）。
    母體：DIAG_SYMBOL=random:all（全部上市普通股）或預設成交值前 BT_N。FinMind 資料走回測快取（與 cmd_deep_backtest 共用）。
    結果只寫 ui_selftest_reports（summary=cmd_playbook_bt）；公開日誌只印數量。"""
    import yfinance as _yf
    import cmd_deep_bt as CB
    import cmd_playbook_bt as CP
    import bt_cache as _BC
    now = datetime.now(TAIPEI_TZ)
    years = int(os.environ.get("BT_YEARS") or 5)
    _wc.get_threshold = lambda k: _wc.DEFAULT_THRESHOLDS[k]
    symbols, pool_mode = _bt_pool(sb, int(os.environ.get("BT_N") or 300))
    hist = lambda t, adj: _yf.Ticker(t).history(period=f"{years + 1}y", auto_adjust=adj, timeout=20)  # noqa: E731
    twii, etf = hist("^TWII", False), hist("0050.TW", True)
    for _d in (twii, etf):
        if _d is not None and _d.index.tz is not None:
            _d.index = _d.index.tz_localize(None)
    tw, px0050 = CP.build_tw(twii.dropna(subset=["Close"]), etf.dropna(subset=["Close"]))
    usd = {}
    for k, t in (("sox", "^SOX"), ("ndx", "^IXIC"), ("spx", "^GSPC"), ("tsm", "TSM")):
        try:
            _d = hist(t, False).dropna(subset=["Close"])
            _d.index = _d.index.tz_localize(None) if _d.index.tz is not None else _d.index
            usd[k] = _d
        except Exception as e:  # noqa: BLE001
            print(f"[指令專屬回測] 美股 {t} 取得失敗：{type(e).__name__}")
    us = CP.build_us(usd, list(tw.keys()))
    mkt_bull = {d: v["bull60"] for d, v in tw.items() if "bull60" in v}
    if len(tw) < 900 or len(px0050) < 900 or len(us) < 900:
        raise RuntimeError(f"大盤／美股資料不足：台股 {len(tw)}、0050 {len(px0050)}、美股 {len(us)}")
    events, tv_by_date, fail, cover, ew_acc = [], {}, 0, {"inst": 0, "rev": 0, "pe": 0}, {}
    for sym in symbols:
        try:
            df = _BC.get_daily(sym, years + 1, True, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=True, timeout=20))
            df = df.dropna(subset=["Close"]) if df is not None else None
            if df is None or len(df) < 300:
                fail += 1
                continue
            df.index = df.index.tz_localize(None) if df.index.tz is not None else df.index
            CP.ew_accumulate(ew_acc, df)
            inst = rev = pe = None
            try:
                inst = _BC.get_obj("fm_inst", f"{sym}_{years}", lambda: _wc.fetch_institutional_history(sym, years, ""))
                cover["inst"] += int(inst is not None and len(inst) > 0)
            except Exception:  # noqa: BLE001
                inst = None
            try:
                rev = _BC.get_obj("fm_rev", f"{sym}_{years}", lambda: _wc.fetch_revenue_history_lagged(sym, years, ""))
                cover["rev"] += int(rev is not None and len(rev) > 0)
            except Exception:  # noqa: BLE001
                rev = None
            try:
                _p = _BC.get_obj("fm_pe", f"{sym}_{years + 3}", lambda: _wc.fetch_pe_history(sym, "", years=years + 3))
                if _p is not None and not _p.empty and "PER" in _p.columns:
                    _s = _p.dropna(subset=["PER"]).set_index("date")["PER"]
                    _s = _s[_s > 0].sort_index()
                    _s.index = [str(x)[:10] for x in _s.index]
                    pe = _s if not _s.empty else None
                    cover["pe"] += int(pe is not None)
            except Exception:  # noqa: BLE001
                pe = None
            rows = CB.build_rows(sym, df, inst=inst, rev=rev, pe=pe, eval_fn=_wc.evaluate_single_condition,
                                 lookup_rev=_wc._lookup_lagged_revenue, pe_landmine=_wc.PE_LANDMINE,
                                 vol_surge=_wc.DEFAULT_THRESHOLDS["vol_ratio_surge"], vol_low=_wc.DEFAULT_THRESHOLDS["vol_ratio_low"],
                                 feat_fn=_wc.compute_rule_features, cycle_fn=_wc.rev_cycle_up, yoys_fn=_wc._rev_yoys_asof,
                                 mkt_bull=mkt_bull, kline_fn=_wc.detect_k_line_patterns_v152)
            for r in rows:
                tv_by_date.setdefault(r["date"], []).append(r.get("tv20"))
            events += CP.events_for_symbol(sym, df, rows, tw, px0050, us)
            del rows
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[指令專屬回測] {sym} 略過：{type(e).__name__}")
        time.sleep(0.1)
    CP.attach_ew(events, CP.build_ew(ew_acc))
    res = CP.analyze(events, CP.tercile_cuts(tv_by_date), CP.hot_cuts(tv_by_date))
    try:   # 【2026-10-22】組合層級模擬：每天只買前 N 檔、依停損規則逐日按市價，算資金曲線 vs 0050、核心＋衛星、成本兩版
        scen = [("波段主力 每天1檔 最多10檔 成本0.585%", "c32_and", 1, 10, 0.585, False, False),
                ("波段主力 每天3檔 最多15檔 成本0.585%", "c32_and", 3, 15, 0.585, False, False),
                ("波段主力 每天3檔 最多15檔 成本0.38%（券商折扣）", "c32_and", 3, 15, 0.38, False, False),
                ("波段主力 每天3檔 最多15檔 大盤季線下減半", "c32_and", 3, 15, 0.585, True, False),
                ("動能(含營收>20%) 熱門前150 每天3檔 最多9檔 −5%停損", "m2", 3, 9, 0.585, False, True),
                ("動能(含營收>20%) 全母體 每天3檔 最多9檔 −5%停損", "m2", 3, 9, 0.585, False, False)]
        res["_portfolio"] = CP.portfolio_report(events, px0050, scen)
    except Exception as _pe:  # noqa: BLE001
        res["_portfolio"] = {"error": f"{type(_pe).__name__}: {_pe}"}
    for _e in events:
        _e.pop("path", None)
    res["_meta"] = {"kind": "cmd_playbook_bt", "benchmarks": "ex＝比0050含息；ew＝比同母體等權（選股本身）", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "pool": len(symbols), "fail": fail, "pool_mode": pool_mode,
                    "events": len(events), "coverage": cover, "years": years, "is_end": CP.IS_END, "tw_days": len(tw), "us_days": len(us),
                    "first": min((e["date"] for e in events), default=None), "last": max((e["date"] for e in events), default=None)}
    try:
        res["_cache"] = _BC.summary()
    except Exception:  # noqa: BLE001
        pass
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "cmd_playbook_bt", "report": res}).execute()
    msg = f"指令專屬回測：{len(symbols)} 檔、事件 {len(events)} 筆、失敗 {fail}、法人 {cover['inst']}、營收 {cover['rev']}、本益比 {cover['pe']}"
    print(f"[指令專屬回測] {msg}")
    _log_stage_run(sb, "cmd_playbook_bt", now.strftime("%Y-%m-%d"), picked_count=len(symbols), executed_count=len(events),
                   gate_status="warning" if fail > len(symbols) // 3 else "normal", note=msg[:300])
    return msg


def _daily_tw_or_two(sym, years, adj=False):
    """日K：先上市(.TW)、沒有再試上櫃(.TWO)，走回測快取。回傳 DataFrame（index 去時區）或 None。"""
    import yfinance as _yf
    import bt_cache as _BC
    df = _BC.get_daily(sym, years, adj, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=adj, timeout=20), min_rows=20)
    if df is None or len(df) == 0:
        df = _BC.get_daily(sym + "_O", years, adj, lambda per, _s=sym: _yf.Ticker(f"{_s}.TWO").history(period=per, auto_adjust=adj, timeout=20), min_rows=20)
    if df is None or len(df) == 0:
        return None
    df = df.dropna(subset=["Close"])
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def stage_c6_track(sb):
    """【2026-10-29 老闆】全部查6 推薦的追蹤（邏輯見 c6_track.py）：每檔以「首次出現在隔夜掃描」那天為準，不論之後漲跌；
    掃描日收盤後出現 → 隔天開盤買、抱 20 日，不設停損／−10%／−15% 各算一次；對照『沒有查6 的掃描股』。
    結果只存 system_config（c6_track:result），公開日誌只印數量。只讀行情、不下單。"""
    import c6_track as C6
    scan, off = [], 0
    while True:
        part = (sb.table("overnight_scan_results").select("symbol,scan_date,matched_commands").order("scan_date")
                .range(off, off + 999).execute().data) or []
        scan += part
        if len(part) < 1000:
            break
        off += 1000
    first = {}
    for r in scan:
        sym = str(r.get("symbol") or "")
        if sym and (sym not in first or str(r["scan_date"]) < first[sym][0]):
            first[sym] = (str(r["scan_date"]), str(r.get("matched_commands") or ""))
    rows, no_data = [], 0
    for sym, (d, m) in first.items():
        df = _daily_tw_or_two(sym, 1, False)
        res = C6.settle_all(df, d) if df is not None else None
        if not res:
            no_data += 1
            continue
        rows.append({"cohort": "查6" if "查6" in m else "沒有查6", "sym": sym, "d": d, "res": res})
    agg = C6.aggregate(rows)
    result = {"at": datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S"), "scan_days": sorted({str(r["scan_date"]) for r in scan})[:1] + sorted({str(r["scan_date"]) for r in scan})[-1:],
              "symbols": len(first), "no_data": no_data, "agg": agg,
              "note": "進場＝首次出現後隔日開盤；成本 0.585%；進行中（未滿 20 日）只看未實現報酬，不能當最終成績；樣本 <30 只當觀察。"}
    try:
        sb.table("system_config").upsert({"config_key": "c6_track:result", "config_value": json.dumps(result, ensure_ascii=False, default=str)},
                                         on_conflict="config_key").execute()
    except Exception as e:  # noqa: BLE001
        print(f"[查6追蹤] 存檔失敗：{type(e).__name__}")
    print(f"[查6追蹤] 追蹤 {len(rows)} 檔（無資料 {no_data}）；" + "；".join(f"{k} n={v['n']}" for k, v in agg.items()))


def stage_chuan_stop_bt(sb):
    """【2026-10-29 老闆】穿山惡龍停損寬度／前晚美股大跌／追高的 5 年回測（邏輯與限制見 chuan_stop_bt.py）。
    結果只存 system_config（chuan_stop_bt:result），公開日誌只印數量與結論條數。只讀行情、不下單、不改任何規則。"""
    import yfinance as _yf
    import backtest_rules as BR
    import chuan_stop_bt as CB
    years = int(os.environ.get("BT_YEARS") or 5)
    if not (os.environ.get("DIAG_SYMBOL") or "").strip():
        os.environ["DIAG_SYMBOL"] = "random:all"
    symbols, pool_mode = _bt_pool(sb, 2000)

    def _series(t):
        d = _yf.Ticker(t).history(period=f"{years + 1}y", auto_adjust=False, timeout=20).dropna(subset=["Close"])
        if d.index.tz is not None:
            d.index = d.index.tz_localize(None)
        return list(d.index.strftime("%Y-%m-%d")), [float(x) for x in d["Close"].values]
    tw_d, tw_c = _series("^TWII")
    sx_d, sx_c = _series("^SOX")
    if len(tw_d) < 900 or len(sx_d) < 900:
        raise RuntimeError(f"大盤／費半資料不足：加權 {len(tw_d)}、費半 {len(sx_d)}")
    finder = lambda d: BR.find_chuan_e_events(d, 60, 0.40, 0.03, 3, 10, entries_only=True)  # noqa: E731
    events, fail = [], 0
    for sym in symbols:
        try:
            df = _daily_tw_or_two(sym, years + 1, True)
            if df is None or len(df) < 300:
                fail += 1
                continue
            events += CB.events_for_stock(df, finder, tw_d, tw_c, sx_d, sx_c)
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[穿山停損回測] {sym} 略過：{type(e).__name__}")
    summ = CB.summarize(events)
    notes = CB.verdict(summ)
    result = {"at": datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S"), "pool": pool_mode, "symbols": len(symbols), "fail": fail,
              "summary": summ, "verdict": notes,
              "limits": "母體只有現在還上市的股票（存活者偏誤）；不含實盤寬度／族群閘門；事件同日高度相關；樣本內 ≤2024-03-31。"}
    try:
        sb.table("system_config").upsert({"config_key": "chuan_stop_bt:result", "config_value": json.dumps(result, ensure_ascii=False, default=str)},
                                         on_conflict="config_key").execute()
    except Exception as e:  # noqa: BLE001
        print(f"[穿山停損回測] 存檔失敗：{type(e).__name__}")
    print(f"[穿山停損回測] 事件 {summ['n_events']} 筆、{len(symbols) - fail} 檔有效；結論 {len(notes)} 條（內容只存私有表）")


def stage_counter_replay(sb):
    """【2026-10-28】反方審查回放（第 2 階段）：歷史熱門區域事件（Z1～Z3，2025-02 起）只給「條件＋日期」，請 LLM 判斷
    避開／維持／觀察；LLM 回答存檔後才對照事件實際報酬（E1|H20，扣成本）。結果只存 system_config（counter_replay:result），不改任何規則、不推播。
    Gemini 知識截止約 2025 年初，所以只用截止後的事件；面板與回測口徑同 stage_hot_zone_bt。"""
    import random
    import numpy as np
    import yfinance as _yf
    import bt_cache as _BC
    import cmd_playbook_bt as CP
    import warroom_core as _wc
    import tail_card as TK
    import counter_review as CR
    import hot_zone_bt as HZ
    now = datetime.now(TAIPEI_TZ)
    years = int(os.environ.get("BT_YEARS") or 5)
    if not (os.environ.get("DIAG_SYMBOL") or "").strip():
        os.environ["DIAG_SYMBOL"] = "random:all"
    symbols, pool_mode = _bt_pool(sb, 2000)
    hist = lambda t, adj: _yf.Ticker(t).history(period=f"{years + 1}y", auto_adjust=adj, timeout=20)  # noqa: E731
    twii, etf = hist("^TWII", False), hist("0050.TW", True)
    for _d in (twii, etf):
        if _d is not None and _d.index.tz is not None:
            _d.index = _d.index.tz_localize(None)
    tw, _px = CP.build_tw(twii.dropna(subset=["Close"]), etf.dropna(subset=["Close"]))
    usd = {}
    for k, t in (("sox", "^SOX"), ("ndx", "^IXIC"), ("spx", "^GSPC"), ("tsm", "TSM")):
        try:
            _d = hist(t, False).dropna(subset=["Close"])
            _d.index = _d.index.tz_localize(None) if _d.index.tz is not None else _d.index
            usd[k] = _d
        except Exception as e:  # noqa: BLE001
            print(f"[熱門區域回測] 美股 {t} 取得失敗：{type(e).__name__}")
    if any(k not in usd for k in ("sox", "ndx", "tsm")):   # 死規則 1：任一美股序列缺就不跑（10/23 實測 ^IXIC 偶發抓不到，旗標會全為假）
        raise RuntimeError(f"美股資料不齊：{sorted(usd)}")
    us = CP.build_us(usd, list(tw.keys()))
    if len(tw) < 900 or len(us) < 900:
        raise RuntimeError(f"大盤／美股資料不足：台股 {len(tw)}、美股 {len(us)}")
    per, all_dates, fail, cover = [], set(), 0, 0
    for sym in symbols:
        try:
            df = _BC.get_daily(sym, years + 1, True, lambda p, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=p, auto_adjust=True, timeout=20))
            df = df.dropna(subset=["Close"]) if df is not None else None
            if df is None or len(df) < 300:
                fail += 1
                continue
            df.index = df.index.tz_localize(None) if df.index.tz is not None else df.index
            ds = list(df.index.strftime("%Y-%m-%d"))
            inst = None
            try:
                _i = _BC.get_obj("fm_inst", f"{sym}_{years}", lambda _s=sym: _wc.fetch_institutional_history(_s, years, ""))
                if _i is not None and len(_i):
                    _i = _i.copy()
                    _i.index = [str(x)[:10] for x in _i.index]
                    _i = _i[~_i.index.duplicated(keep="last")].reindex(ds)
                    inst = {"f": _i.get("f_buy").to_numpy(dtype=float) if "f_buy" in _i else None,
                            "t": _i.get("t_buy").to_numpy(dtype=float) if "t_buy" in _i else None,
                            "d": _i.get("d_buy").to_numpy(dtype=float) if "d_buy" in _i else None,
                            "m": _i.get("margin_diff").to_numpy(dtype=float) if "margin_diff" in _i else None}
                    inst = {k: v for k, v in inst.items() if v is not None}
                    cover += 1
            except Exception:  # noqa: BLE001
                inst = None
            a = HZ.stock_arrays(ds, *(df[k].to_numpy(dtype=float) for k in ("Open", "High", "Low", "Close", "Volume")), inst=inst, tw=tw, us=us)
            per.append((ds, a))
            all_dates.update(ds)
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[熱門區域回測] {sym} 略過：{type(e).__name__}")
    P = HZ.build_panel(per, sorted(all_dates))
    del per
    _start = os.environ.get("HZ_START") or "2021-11-01"   # 法人歷史（5 年）從 2021-10 底起；之前的日子籌碼條件全為假，排除以免拉偏基準
    import numpy as _np
    P = P.subset(_np.array([P.dates[int(k)] >= _start for k in P.day]))
    dates_ = P.dates
    col = HZ.COLS.index("E1|H20")
    keys_ = _gemini_keys()
    if not keys_:
        print("[反方回放] 沒有 Gemini 金鑰，略過")
        return
    key_ = keys_[0]
    model_ = _gemini_pick_model(key_)
    n_max = int(os.environ.get("REPLAY_N") or "300")
    gap_s = float(os.environ.get("REPLAY_SLEEP") or "20")   # 10/28 實測 300 筆×6 秒把免費額度打到 429 → 全部失敗
    cand = []
    for z in TK.ZONES:
        m = 0
        for k_ in z["need"]:
            m |= 1 << HZ.FIDX[k_]
        sel = np.where(((P.flags & m) == m) & np.isfinite(P.R[:, col]))[0]
        for i in sel:
            if dates_[int(P.day[i])] >= CR.REPLAY_START:
                cand.append((z, int(i)))
    total = len(cand)
    rng_ = random.Random(7)
    if len(cand) > n_max:
        cand = rng_.sample(cand, n_max)
    score_mode = (os.environ.get("REPLAY_MODE") or "score").strip() != "category"   # 第一版（避開／維持／觀察）已證明無辨別力，預設改評分制
    if score_mode:
        # 【2026-10-29 第二版】評分制：每筆打 1～5 風險分（NVIDIA→Gemini→DeepSeek 鏈），比較高／低風險組；平行 4 個
        from concurrent.futures import ThreadPoolExecutor
        chain_ = _strategy_llm_chain("long", validate=lambda t: CR.parse_score(t) is not None)
        t0_ = time.time()
        budget_ = float(os.environ.get("REPLAY_MAX_MIN") or "90") * 60

        def _one(zi):
            z, i = zi
            if time.time() - t0_ > budget_:
                return None
            labels = [lab for b, (k, lab, _c) in enumerate(HZ.FLAGS) if (int(P.flags[i]) >> b) & 1]
            ok_, text_, via_ = chain_(CR.SCORE_PROMPT, CR.replay_pack(labels, dates_[int(P.day[i])], z["label"]))
            sc_ = CR.parse_score(text_) if ok_ else None
            return None if sc_ is None else {"risk": sc_["risk"], "r": float(P.R[i, col]) / 100.0, "zone": z["key"], "via": via_}
        with ThreadPoolExecutor(max_workers=4) as ex_:
            out_ = list(ex_.map(_one, cand))
        recs_ = [x for x in out_ if x]
        errs = len(cand) - len(recs_)
        summ = CR.summarize_score(recs_)
        summ["via"] = {v: sum(1 for x in recs_ if x["via"] == v) for v in {x["via"] for x in recs_}}
        result = {"at": now.strftime("%Y-%m-%d %H:%M:%S"), "mode": "score", "replay_start": CR.REPLAY_START, "events_total": total,
                  "sampled": len(cand), "errors": errs, "summary": summ,
                  "note": "第二版評分制：事件只給條件與日期；Gemini／NVIDIA 知識可能涵蓋部分事件期間，需保守解讀。"}
        try:
            sb.table("system_config").upsert({"config_key": "counter_replay:result_score", "config_value": json.dumps(result, ensure_ascii=False, default=str)},
                                             on_conflict="config_key").execute()
        except Exception as e:  # noqa: BLE001
            print(f"[反方回放] 存檔失敗：{type(e).__name__}")
        print(f"[反方回放-評分制] 抽樣 {len(cand)}、有效 {len(recs_)}、分布 {summ.get('dist')}、placebo_p={summ.get('placebo_p')}（不作為判定依據）")
        return
    records, errs = [], 0
    # 【2026-10-29 查明】10/28 重跑被取消：面板建完後 LLM 階段無時間上限，Gemini 429 時每筆退避 20+40+80+160 秒、120 筆跑滿 340 分鐘上限。
    # 加時間預算（REPLAY_MAX_MIN，預設 90 分鐘）、連續失敗中止、每 10 筆輸出進度；超時或中止就用已完成的樣本存結果（誠實標註 partial）。
    t_llm0 = time.time()
    budget_s = float(os.environ.get("REPLAY_MAX_MIN") or "90") * 60
    consec_fail, stopped = 0, ""
    for n_done, (z, i) in enumerate(cand, 1):
        if time.time() - t_llm0 > budget_s:
            stopped = f"超過時間預算 {budget_s / 60:.0f} 分鐘，只完成 {n_done - 1}/{len(cand)} 筆"
            break
        if consec_fail >= 8:
            stopped = f"連續失敗 8 筆（疑似額度用盡）中止，只完成 {n_done - 1}/{len(cand)} 筆"
            break
        labels = [lab for b, (k, lab, _c) in enumerate(HZ.FLAGS) if (int(P.flags[i]) >> b) & 1]
        pack = CR.replay_pack(labels, dates_[int(P.day[i])], z["label"])
        ok_, text_ = False, ""
        for attempt_ in range(3):   # 429 限流：指數退避重試，最多 3 次（20+40 秒）
            ok_, text_ = _wc.call_openai_compatible(_GEMINI_BASE, key_, model_, CR.SYSTEM_PROMPT, pack, timeout=40, max_tokens=400)
            if ok_ or "429" not in str(text_):
                break
            time.sleep(gap_s * (2 ** attempt_))
        parsed = CR.parse_verdict(text_) if ok_ else None
        if parsed is None:
            errs += 1
            consec_fail += 1
        else:
            consec_fail = 0
            records.append({"verdict": parsed["verdict"], "r": float(P.R[i, col]) / 100.0, "zone": z["key"]})
        if n_done % 10 == 0:
            print(f"[反方回放] 進度 {n_done}/{len(cand)}，有效 {len(records)}，失敗 {errs}，已用 {(time.time() - t_llm0) / 60:.0f} 分鐘")
        time.sleep(gap_s)
    if stopped:
        print(f"[反方回放] {stopped}")
    summ = CR.summarize_replay(records)
    result = {"at": now.strftime("%Y-%m-%d %H:%M:%S"), "model": model_, "replay_start": CR.REPLAY_START,
              "events_total": total, "sampled": len(cand), "errors": errs, "partial": stopped or None, "summary": summ,
              "note": "事件只給條件與日期；LLM 回答存檔後才讀報酬。Gemini 截止約 2025 初，之後的事件仍可能被它的新聞知識影響，需保守解讀。"}
    try:
        sb.table("system_config").upsert({"config_key": "counter_replay:result", "config_value": json.dumps(result, ensure_ascii=False, default=str)},
                                         on_conflict="config_key").execute()
    except Exception as e:  # noqa: BLE001
        print(f"[反方回放] 存檔失敗：{type(e).__name__}")
    print(f"[反方回放] 抽樣 {len(cand)}／總事件 {total}，有效 {len(records)}，格式退回或失敗 {errs}；placebo_p={summ.get('placebo_p')}（不作為判定依據）")


def stage_hot_zone_bt(sb):
    """【2026-10-23 老闆：只挑熱門股前 100 檔＋籌碼（投信／外資）＋技術面＋美股，找勝率真的比較高的區域】邏輯與限制見 hot_zone_bt.py。
    母體固定為全部上市普通股（排名才正確）；日K／法人走回測快取（與 cmd_playbook_bt 共用）。結果只寫 ui_selftest_reports（summary=hot_zone_bt）。"""
    import yfinance as _yf
    import bt_cache as _BC
    import cmd_playbook_bt as CP
    import hot_zone_bt as HZ
    now = datetime.now(TAIPEI_TZ)
    years = int(os.environ.get("BT_YEARS") or 5)
    if not (os.environ.get("DIAG_SYMBOL") or "").strip():
        os.environ["DIAG_SYMBOL"] = "random:all"
    symbols, pool_mode = _bt_pool(sb, 2000)
    hist = lambda t, adj: _yf.Ticker(t).history(period=f"{years + 1}y", auto_adjust=adj, timeout=20)  # noqa: E731
    twii, etf = hist("^TWII", False), hist("0050.TW", True)
    for _d in (twii, etf):
        if _d is not None and _d.index.tz is not None:
            _d.index = _d.index.tz_localize(None)
    tw, _px = CP.build_tw(twii.dropna(subset=["Close"]), etf.dropna(subset=["Close"]))
    usd = {}
    for k, t in (("sox", "^SOX"), ("ndx", "^IXIC"), ("spx", "^GSPC"), ("tsm", "TSM")):
        try:
            _d = hist(t, False).dropna(subset=["Close"])
            _d.index = _d.index.tz_localize(None) if _d.index.tz is not None else _d.index
            usd[k] = _d
        except Exception as e:  # noqa: BLE001
            print(f"[熱門區域回測] 美股 {t} 取得失敗：{type(e).__name__}")
    if any(k not in usd for k in ("sox", "ndx", "tsm")):   # 死規則 1：任一美股序列缺就不跑（10/23 實測 ^IXIC 偶發抓不到，旗標會全為假）
        raise RuntimeError(f"美股資料不齊：{sorted(usd)}")
    us = CP.build_us(usd, list(tw.keys()))
    if len(tw) < 900 or len(us) < 900:
        raise RuntimeError(f"大盤／美股資料不足：台股 {len(tw)}、美股 {len(us)}")
    per, all_dates, fail, cover = [], set(), 0, 0
    for sym in symbols:
        try:
            df = _BC.get_daily(sym, years + 1, True, lambda p, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=p, auto_adjust=True, timeout=20))
            df = df.dropna(subset=["Close"]) if df is not None else None
            if df is None or len(df) < 300:
                fail += 1
                continue
            df.index = df.index.tz_localize(None) if df.index.tz is not None else df.index
            ds = list(df.index.strftime("%Y-%m-%d"))
            inst = None
            try:
                _i = _BC.get_obj("fm_inst", f"{sym}_{years}", lambda _s=sym: _wc.fetch_institutional_history(_s, years, ""))
                if _i is not None and len(_i):
                    _i = _i.copy()
                    _i.index = [str(x)[:10] for x in _i.index]
                    _i = _i[~_i.index.duplicated(keep="last")].reindex(ds)
                    inst = {"f": _i.get("f_buy").to_numpy(dtype=float) if "f_buy" in _i else None,
                            "t": _i.get("t_buy").to_numpy(dtype=float) if "t_buy" in _i else None,
                            "d": _i.get("d_buy").to_numpy(dtype=float) if "d_buy" in _i else None,
                            "m": _i.get("margin_diff").to_numpy(dtype=float) if "margin_diff" in _i else None}
                    inst = {k: v for k, v in inst.items() if v is not None}
                    cover += 1
            except Exception:  # noqa: BLE001
                inst = None
            a = HZ.stock_arrays(ds, *(df[k].to_numpy(dtype=float) for k in ("Open", "High", "Low", "Close", "Volume")), inst=inst, tw=tw, us=us)
            per.append((ds, a))
            all_dates.update(ds)
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[熱門區域回測] {sym} 略過：{type(e).__name__}")
    P = HZ.build_panel(per, sorted(all_dates))
    del per
    _start = os.environ.get("HZ_START") or "2021-11-01"   # 法人歷史（5 年）從 2021-10 底起；之前的日子籌碼條件全為假，排除以免拉偏基準
    import numpy as _np
    P = P.subset(_np.array([P.dates[int(k)] >= _start for k in P.day]))
    res = {"_meta": {"kind": "hot_zone_bt", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "pool": len(symbols), "pool_mode": pool_mode, "fail": fail,
                     "inst_cover": cover, "events_all": int(len(P.day)), "is_end": HZ.IS_END, "cost": HZ.COST,
                     "first": P.dates[int(P.day.min())] if len(P.day) else None, "last": P.dates[int(P.day.max())] if len(P.day) else None,
                     "flags": [f"{k}:{lab}" for k, lab, _c in HZ.FLAGS], "cols": HZ.COLS}}
    _all = HZ.col_stats(P.R, P.is_, P.day)
    res["全上市基準"] = HZ.base_table(_all)
    topn = int(os.environ.get("HOT_TOPN") or 100)
    for key, mask in ((f"熱門前{topn}(20日均成交值)", P.rank20 <= topn), (f"熱門前{topn}(當日成交值)", P.rank1 <= topn)):
        t0 = time.time()
        res[key] = HZ.analyze_universe(P.subset(mask), key, placebo_rounds=2 if "20日" in key else 1)
        res[key]["secs"] = round(time.time() - t0, 1)
        print(f"[熱門區域回測] {key}：事件 {res[key]['events']}、測試 {res[key]['tested']}、通過 {res[key]['passed']}、安慰劑 {res[key]['placebo_passed']}")
    try:   # 已上線的熱門區域（tail_card.ZONES）逐一拆解：加上／排除其他條件時的勝率（例：費半重挫日要不要避開）
        import tail_card as _TK
        _Ph = P.subset(P.rank20 <= topn)
        res["zones_check"] = {z["key"]: {"label": z["label"], "need": z["need"], **HZ.zone_splits(_Ph, z["need"])} for z in _TK.ZONES}
    except Exception as _ze:  # noqa: BLE001
        res["zones_check"] = {"error": f"{type(_ze).__name__}: {_ze}"}
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "hot_zone_bt", "report": res}).execute()
    msg = f"熱門區域回測：{len(symbols)} 檔、失敗 {fail}、法人 {cover}、事件 {len(P.day)}"
    print(f"[熱門區域回測] {msg}")
    _log_stage_run(sb, "hot_zone_bt", now.strftime("%Y-%m-%d"), picked_count=len(symbols), executed_count=int(len(P.day)),
                   gate_status="normal", note=msg[:300])
    return msg


def stage_wave_screen_5y(sb):
    """【2026-11-01 老闆方案1】5 年上市股「長期潛伏→爆量突破→主升段→趨勢結束」型態篩選（規則與限制見 wave_screen.py）。
    母體＝全部上市普通股（twse_market_snapshot 代號，排除 0 開頭 ETF）；日K走回測快取（同 hot_zone_bt，adjusted 做型態；
    未還原價另走 daily_raw 快取，算 raw_gain_pct 與看盤一致、div_contrib_pct＝股利貢獻）；
    美股對照＝費城半導體 ^SOX、那斯達克 ^IXIC 同期日報酬相關。結果只寫私有表 ui_selftest_reports（summary=wave_screen_5y），
    公開日誌只印數量。純統計，不改任何交易規則、不推播、不下單。"""
    import yfinance as _yf
    import bt_cache as _BC
    import wave_screen as WS
    now = datetime.now(TAIPEI_TZ)
    years = int(os.environ.get("BT_YEARS") or 5)
    if not (os.environ.get("DIAG_SYMBOL") or "").strip():
        os.environ["DIAG_SYMBOL"] = "random:all"
    symbols, pool_mode = _bt_pool(sb, 2000)
    us = {}
    for k, t in (("sox", "^SOX"), ("ndx", "^IXIC")):
        try:
            d = _yf.Ticker(t).history(period=f"{years + 1}y", auto_adjust=False, timeout=20).dropna(subset=["Close"])
            d.index = d.index.tz_localize(None) if d.index.tz is not None else d.index
            dd = [x.strftime("%Y-%m-%d") for x in d.index]
            cc = d["Close"].to_numpy(float)
            us[k] = {dd[i]: cc[i] / cc[i - 1] - 1 for i in range(1, len(cc)) if cc[i - 1] > 0}
        except Exception as e:  # noqa: BLE001
            print(f"[波段篩選] 美股 {t} 取得失敗：{type(e).__name__}")
    if "sox" not in us or "ndx" not in us:   # 死規則 1：美股序列缺就不跑，避免相關欄位全部空白卻看似正常
        raise RuntimeError(f"美股資料不齊：{sorted(us)}")
    events, surge_total, fail, n_ok = [], 0, 0, 0
    for sym in symbols:
        try:
            df = _BC.get_daily(sym, years + 1, True, lambda p, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=p, auto_adjust=True, timeout=20))
            df = df.dropna(subset=["Close"]) if df is not None else None
            if df is None or len(df) < WS.BASE_N + WS.VOL_N + 60:
                fail += 1
                continue
            df.index = df.index.tz_localize(None) if df.index.tz is not None else df.index
            ds = [x.strftime("%Y-%m-%d") for x in df.index]
            # 未還原價（auto_adjust=False，獨立快取 daily_raw）：依日期對齊到還原價序列；覆蓋不足 95% 就略過該檔
            raw = _BC.get_daily(sym, years + 1, False, lambda p, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=p, auto_adjust=False, timeout=20))
            raw = raw.dropna(subset=["Close"]) if raw is not None else None
            if raw is None or len(raw) == 0:
                fail += 1
                print(f"[波段篩選] {sym} 略過：未還原價無資料")
                continue
            raw.index = raw.index.tz_localize(None) if raw.index.tz is not None else raw.index
            rmap = {x.strftime("%Y-%m-%d"): float(cv) for x, cv in zip(raw.index, raw["Close"].to_numpy(float))}
            raw_c = [rmap.get(d, float("nan")) for d in ds]
            if sum(1 for x in raw_c if x == x) < 0.95 * len(ds):   # x==x 排除 NaN
                fail += 1
                print(f"[波段篩選] {sym} 略過：未還原價覆蓋不足")
                continue
            arr = {k: df[col].to_numpy(float) for k, col in (("o", "Open"), ("h", "High"), ("l", "Low"), ("c", "Close"), ("v", "Volume"))}
            evs, sn = WS.detect_events(ds, arr["o"], arr["h"], arr["l"], arr["c"], arr["v"], us=us, raw_c=raw_c)
            for ev in evs:
                ev["symbol"] = str(sym)
            events += evs
            surge_total += sn
            n_ok += 1
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[波段篩選] {sym} 略過：{type(e).__name__}")
    summ = WS.summarize(events, surge_total, n_ok)
    summ["fail"] = fail
    top = sorted(events, key=lambda e: -e["gain_pct"])[:300]
    full = [e for e in sorted(events, key=lambda e: -e["gain_pct"]) if e["full"]][:300]
    res = {"_meta": {"kind": "wave_screen_5y", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "pool": len(symbols), "pool_mode": pool_mode,
                     "years": years, "rules": WS.RULES_TEXT,
                     "note": "歷史型態統計；事後才知道結束點；不含營收與消息面；gain_pct＝還原價（含息）、raw_gain_pct＝未還原價（看盤一致）、div_contrib_pct＝差額（股利貢獻百分點）；未還原價不扣除分割／面額變更，波段內若有分割，raw_gain_pct 會失真，需人工檢視"},
           "summary": summ, "full_match": full, "top_gain": top}
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "wave_screen_5y", "report": res}).execute()
    msg = f"波段型態篩選：母體 {len(symbols)} 檔、有效 {n_ok}、失敗 {fail}、爆量突破日 {surge_total}、波段事件 {len(events)}、完整特徵 {len(full)}"
    print(f"[波段篩選] {msg}")
    _log_stage_run(sb, "wave_screen_5y", now.strftime("%Y-%m-%d"), picked_count=len(symbols), executed_count=len(events),
                   gate_status="normal", note=msg[:300])
    return msg


def stage_trust_est_validate(sb):
    """【2026-10-17】驗證自建投信估計持股（SITCA 錨點＋每日投信買賣超）：用上一季錨點＋期間買賣超預測下一季 SITCA。
    買賣超用 inst_holding（2024-12 起），季底收盤用 yfinance（未還原）。只印數量；結果寫 ui_selftest_reports（trust_est_validate）。"""
    import yfinance as _yf
    import trust_est as TE
    now = datetime.now(TAIPEI_TZ)
    holds = {}
    for off in range(0, 40000, 1000):
        rows = (sb.table("official_open_data").select("data_date,symbol,payload").eq("dataset", "sitca_trust_hold")
                .gte("data_date", "2024-12-31").range(off, off + 999).execute().data) or []
        for r in rows:
            holds.setdefault(r["symbol"], {})[r["data_date"]] = float(r["payload"].get("amt_all") or 0)
        if len(rows) < 1000:
            break
    qs = sorted({q for v in holds.values() for q in v})
    syms = [s for s in holds if len(s) == 4 and s.isdigit() and s[0] != "0"]
    syms = sorted(syms, key=lambda s: -max(holds[s].values()))[:int(os.environ.get("BT_N") or 250)]
    pairs, fail = [], 0
    for sym in syms:
        try:
            df = _yf.Ticker(f"{sym}.TW").history(period="2y", auto_adjust=False, timeout=15)
            if df is None or df.empty:
                df = _yf.Ticker(f"{sym}.TWO").history(period="2y", auto_adjust=False, timeout=15)
            df = df.dropna(subset=["Close"])
            df.index = [x.strftime("%Y-%m-%d") for x in df.index]
            fl = (sb.table("inst_holding").select("date,trust_buy").eq("symbol", sym).gte("date", qs[0]).limit(1000).execute().data) or []
            fl = {str(r["date"])[:10]: float(r["trust_buy"] or 0) for r in fl if r.get("trust_buy") is not None}
            def px(q):
                c = [d for d in df.index if d <= q]
                return float(df.loc[c[-1], "Close"]) if c else None
            for a, b in zip(qs, qs[1:]):
                if a not in holds[sym] and b not in holds[sym]:
                    continue
                pa, pb = px(a), px(b)
                if not pa or not pb:
                    continue
                l0 = holds[sym].get(a, 0.0) / pa / 1000
                l1 = holds[sym].get(b, 0.0) / pb / 1000
                days = [d for d in fl if a < d <= b]
                if len(days) < 40:
                    continue
                pairs.append((sym, a, b, l0, l1, sum(fl[d] for d in days)))
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[投信估計驗證] {sym} 略過：{type(e).__name__}")
        time.sleep(0.2)
    res = {"kind": "trust_est_validate", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "symbols": len(syms), "fail": fail,
           "all": TE.validate(pairs)}
    res["by_pair"] = {f"{a}->{b}": TE.validate([p for p in pairs if p[1] == a]) for a, b in zip(qs, qs[1:])}
    both = [p for p in pairs if p[3] > 0 and p[4] > 0]
    res["both_quarters_present"] = TE.validate(both)
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "trust_est_validate", "report": res}).execute()
    msg = f"投信估計驗證：{len(syms)} 檔、{len(pairs)} 組季對、失敗 {fail}"
    print(f"[投信估計驗證] {msg}")
    _log_stage_run(sb, "trust_est_validate", now.strftime("%Y-%m-%d"), picked_count=len(syms), executed_count=len(pairs),
                   gate_status="normal", note=msg)
    return msg


def stage_trust_est_sync(sb):
    """【2026-10-17】每日「投信估計持股」：最新一季 SITCA 錨點 ＋ 季底後每日投信買賣超（inst_holding）→ official_open_data
    (dataset=trust_hold_est, data_date=最新買賣超日)。驗證（trust_est_validate，7 組季對、1,092 筆）：預測下一季 SITCA 中位數誤差 9%，
    持股變化與買賣超相關 0.95、方向一致 87.5%。估計值，非官方庫存；只含基金淨值≥1% 部位當錨點（偏低）。"""
    import trust_est as TE
    now = datetime.now(TAIPEI_TZ)
    last_q = (sb.table("official_open_data").select("data_date").eq("dataset", "sitca_trust_hold")
              .order("data_date", desc=True).limit(1).execute().data or [{}])[0].get("data_date")
    if not last_q:
        return "無 SITCA 錨點"
    anchors = {}
    for off in range(0, 5000, 1000):
        rows = (sb.table("official_open_data").select("symbol,payload").eq("dataset", "sitca_trust_hold").eq("data_date", last_q)
                .range(off, off + 999).execute().data) or []
        for r in rows:
            anchors[r["symbol"]] = float(r["payload"].get("amt_all") or 0)
        if len(rows) < 1000:
            break
    syms = [s for s in anchors if len(s) == 4 and s.isdigit()]
    _pq = (sb.table("twse_market_snapshot").select("trade_date").lte("trade_date", last_q).order("trade_date", desc=True).limit(1).execute().data or [{}])[0].get("trade_date")
    px = {}
    if _pq:
        for i in range(0, len(syms), 200):
            for r in (sb.table("twse_market_snapshot").select("symbol,close_price").eq("trade_date", _pq).in_("symbol", syms[i:i + 200]).execute().data or []):
                if r.get("close_price"):
                    px[r["symbol"]] = float(r["close_price"])
    sh = {}
    for i in range(0, len(syms), 200):
        for r in (sb.table("stock_shares_outstanding").select("symbol,shares").in_("symbol", syms[i:i + 200]).execute().data or []):
            sh[r["symbol"]] = float(r["shares"] or 0)
    recs, last_flow_date, miss_px = [], None, 0
    for sym in syms:
        if sym not in px:
            miss_px += 1
            continue
        fl = (sb.table("inst_holding").select("date,trust_buy").eq("symbol", sym).gt("date", last_q).limit(400).execute().data) or []
        fl = [r for r in fl if r.get("trust_buy") is not None]
        if not fl:
            continue
        d1 = max(str(r["date"])[:10] for r in fl)
        last_flow_date = max(last_flow_date or d1, d1)
        flow = sum(float(r["trust_buy"]) for r in fl)
        lots, pct = TE.estimate(anchors[sym], px[sym], flow, sh.get(sym))
        if lots is None:
            continue
        recs.append({"dataset": "trust_hold_est", "data_date": d1, "symbol": sym,
                     "payload": {"anchor_q": last_q, "anchor_lots": round(anchors[sym] / px[sym] / 1000, 1), "flow_lots": round(flow, 1),
                                 "est_lots": lots, "est_pct": pct, "method": "SITCA季錨點+每日投信買賣超"},
                     "source_url": "https://www.sitca.org.tw/ROC/Industry/IN2630.aspx?pid=IN22601_05"})
    for i in range(0, len(recs), 500):
        sb.table("official_open_data").upsert(recs[i:i + 500], on_conflict="dataset,data_date,symbol").execute()
    msg = f"投信估計持股：錨點 {last_q}、{len(recs)} 檔、缺季底價 {miss_px}、最新買賣超日 {last_flow_date}"
    print(f"[投信估計持股] {msg}")
    _log_stage_run(sb, "trust_est_sync", now.strftime("%Y-%m-%d"), picked_count=len(syms), executed_count=len(recs),
                   gate_status="normal" if recs else "warning", note=msg)
    return msg


def _bt_pool(sb, n):
    """【2026-10-17】回測母體：預設成交值前 n（避開成交值全空日）；DIAG_SYMBOL=random:N → 全部上市普通股固定種子隨機抽 N（較少選樣偏誤）。
    回傳 (symbols, pool_mode)。"""
    last = (sb.table("twse_market_snapshot").select("trade_date").not_.is_("trading_value", "null")
            .order("trade_date", desc=True).limit(1).execute().data or [{}])[0].get("trade_date")
    if not last:
        return [], "none"
    ok = lambda x: len(str(x)) == 4 and str(x).isdigit() and str(x)[0] != "0"  # noqa: E731
    dg = (os.environ.get("DIAG_SYMBOL") or "").strip()
    if dg.startswith("random"):
        import random as _rnd
        alln, off = [], 0
        while True:
            pp = (sb.table("twse_market_snapshot").select("symbol").eq("trade_date", last).order("symbol")
                  .range(off, off + 999).execute().data) or []
            alln += [r["symbol"] for r in pp if ok(r["symbol"])]
            if len(pp) < 1000:
                break
            off += 1000
        u = sorted(set(alln))
        _tok = dg.split(":")[1].strip().lower() if ":" in dg else ""
        n = len(u) if _tok in ("all", "全部") else (int(_tok) if _tok.isdigit() else n)   # random:all＝全部上市普通股（2026-10-19 老闆）
        base = sorted(_rnd.Random(20261017).sample(u, min(300, len(u))))      # 原本的 300 檔固定不變（快取、已回補的分點都沿用）
        if n > 300:   # 【2026-10-19 老闆：測更多檔更準】擴充＝原 300 檔＋從剩下的上市普通股再用固定種子抽 n−300 檔
            rest = sorted(set(u) - set(base))
            base = sorted(set(base) | set(_rnd.Random(20261019).sample(rest, min(n - 300, len(rest)))))
        return base, (f"all_listed_{len(base)}" if n >= len(u) else f"random_seed20261017_{len(base)}")
    rows = (sb.table("twse_market_snapshot").select("symbol,trading_value").eq("trade_date", last)
            .not_.is_("trading_value", "null").order("trading_value", desc=True).limit(n * 2).execute().data) or []
    return [r["symbol"] for r in rows if ok(r["symbol"])][:n], f"turnover_top_{n}"


def _mkt_bull_map(years):
    """加權指數收盤 > 60 日均線（當天收盤後可知）→ {日期: bool}。取不到回 {}。"""
    try:
        import yfinance as _yf
        c = _yf.Ticker("^TWII").history(period=f"{years + 1}y", auto_adjust=False, timeout=20)["Close"]
        m = c.rolling(60).mean()
        return {d.strftime("%Y-%m-%d"): bool(x > y) for d, x, y in zip(c.index, c, m) if y == y}
    except Exception as e:  # noqa: BLE001
        print(f"[大盤濾網] 加權指數取得失敗：{type(e).__name__}")
        return {}


def stage_c8_short_backtest(sb):
    """【2026-10-17】查8 當空方候選的短天期回測（邏輯見 c8_short_bt.py）。只用 yfinance 日K，不耗 FinMind。
    BT_N（預設 300）、BT_YEARS（預設 5）。結果只寫 ui_selftest_reports（summary=c8_short_bt）。"""
    import yfinance as _yf
    import c8_short_bt as CS
    now = datetime.now(TAIPEI_TZ)
    n = int(os.environ.get("BT_N") or 300)
    years = int(os.environ.get("BT_YEARS") or 5)
    symbols, pool_mode = _bt_pool(sb, n)
    mkt_bull = _mkt_bull_map(years)
    rows, fail = [], 0
    for sym in symbols:
        try:
            import bt_cache as _BC   # 【2026-10-17】回測資料留存快取
            df = _BC.get_daily(sym, years, False, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=False, timeout=20))
            df = df.dropna(subset=["Close"]) if df is not None else None
            if df is None or len(df) < 200:
                fail += 1
                continue
            rows += CS.build_rows(sym, df, mkt_bull=mkt_bull)
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[查8空方回測] {sym} 略過：{type(e).__name__}")
        time.sleep(0.2)
    res = CS.analyze(rows)
    try:
        import bt_cache as _BC
        res["_cache"] = _BC.summary()
    except Exception:  # noqa: BLE001
        pass
    res["_meta"] = {"kind": "c8_short_bt", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "pool": len(symbols), "fail": fail, "rows": len(rows),
                    "pool_mode": pool_mode}
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "c8_short_bt", "report": res}).execute()
    msg = f"查8空方回測：{len(symbols)} 檔、{len(rows)} 列、失敗 {fail}"
    print(f"[查8空方回測] {msg}")
    _log_stage_run(sb, "c8_short_backtest", now.strftime("%Y-%m-%d"), picked_count=len(symbols), executed_count=len(rows),
                   gate_status="normal", note=msg)
    return msg


def stage_conflict_bt(sb):
    """【2026-10-20 老闆：查8 做空與強勢特徵打架，要找出所有類似問題】衝突／否決條件回測（邏輯見 conflict_bt.py）。
    只用 yfinance 日K（有快取）、不耗 FinMind。BT_N（預設 500）、BT_YEARS（預設 5）。結果只寫 ui_selftest_reports（summary=conflict_bt）。"""
    import yfinance as _yf
    import conflict_bt as CB
    import bt_cache as _BC
    now = datetime.now(TAIPEI_TZ)
    n = int(os.environ.get("BT_N") or 500)
    years = int(os.environ.get("BT_YEARS") or 5)
    symbols, pool_mode = _bt_pool(sb, n)
    mkt_bull = _mkt_bull_map(years)
    rows, fail = [], 0
    for sym in symbols:
        try:
            df = _BC.get_daily(sym, years, False, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=False, timeout=20))
            df = df.dropna(subset=["Close"]) if df is not None else None
            if df is None or len(df) < 200:
                fail += 1
                continue
            rows += CB.build_rows(sym, df, mkt_bull=mkt_bull)
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[衝突回測] {sym} 略過：{type(e).__name__}")
        time.sleep(0.2)
    res = CB.analyze(rows)
    res["_meta"] = {"kind": "conflict_bt", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "pool": len(symbols), "fail": fail, "rows": len(rows), "pool_mode": pool_mode}
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "conflict_bt", "report": res}).execute()
    msg = f"衝突回測：{len(symbols)} 檔、{len(rows)} 列、失敗 {fail}、否決候選 " + "/".join(f"{k}:{len(v.get('veto', []))}" for k, v in res.items() if k != "_meta")
    print(f"[衝突回測] {msg}")
    _log_stage_run(sb, "conflict_bt", now.strftime("%Y-%m-%d"), picked_count=len(symbols), executed_count=len(rows), gate_status="normal", note=msg)
    return msg


def stage_c8_mkt_bt(sb):
    """【2026-10-21 老闆：大盤大漲、個股近漲停時做當沖空有問題，回測要把大盤考慮進去】查8 當沖空 × 大盤當日走勢（邏輯見 c8_mkt_bt.py）。
    大盤事前可知條件（開盤跳空、前日漲幅、60 日線）vs 事後大盤漲幅（僅診斷）；並模擬鎖漲停回補不了的損失。
    BT_N（預設 800）、BT_YEARS（預設 5）。只用 yfinance 日K；結果只寫 ui_selftest_reports（summary=c8_mkt_bt），公開日誌只印數量。"""
    import yfinance as _yf
    import c8_mkt_bt as CM
    import bt_cache as _BC
    now = datetime.now(TAIPEI_TZ)
    n = int(os.environ.get("BT_N") or 800)
    years = int(os.environ.get("BT_YEARS") or 5)
    symbols, pool_mode = _bt_pool(sb, n)
    mdf = _yf.Ticker("^TWII").history(period=f"{years + 1}y", auto_adjust=False, timeout=20)
    mkt = CM.build_mkt(mdf.dropna(subset=["Close"]) if mdf is not None else None)
    if len(mkt) < 500:
        raise RuntimeError(f"加權指數日K 只取得 {len(mkt)} 天，不足以回測")
    events, fail = [], 0
    for sym in symbols:
        try:
            df = _BC.get_daily(sym, years, False, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=False, timeout=20))
            df = df.dropna(subset=["Close"]) if df is not None else None
            if df is None or len(df) < 200:
                fail += 1
                continue
            events += CM.build_events(sym, df, mkt)
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[查8大盤回測] {sym} 略過：{type(e).__name__}")
        time.sleep(0.2)
    res = CM.analyze(events)
    res["_meta"] = {"kind": "c8_mkt_bt", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "pool": len(symbols), "fail": fail, "events": len(events),
                    "mkt_days": len(mkt), "pool_mode": pool_mode, "rejected_price_jump": CM.REJECTED["n"]}
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "c8_mkt_bt", "report": res}).execute()
    msg = f"查8大盤回測：{len(symbols)} 檔、事件 {len(events)} 筆、失敗 {fail}、大盤 {len(mkt)} 天"
    print(f"[查8大盤回測] {msg}")
    _log_stage_run(sb, "c8_mkt_bt", now.strftime("%Y-%m-%d"), picked_count=len(symbols), executed_count=len(events), gate_status="normal", note=msg)
    return msg


def stage_c8_intraday_mkt(sb):
    """【2026-10-21 老闆：大盤大漲時做當沖空有問題】查8 盤中版（邏輯見 c8_intraday_mkt.py）：讀 5 年 5 分K 快取（IHIST_DIR），
    看 10:00 的大盤代理與個股距漲停，能不能提早平倉。事件日K 用 yfinance（母體＝快取內的股票）。只查行情、不下單；
    結果只寫 ui_selftest_reports（summary=c8_intraday_mkt）；公開日誌只印數量。"""
    import yfinance as _yf
    import c8_intraday_mkt as CX
    import intraday_hist as H
    import intraday_research as IR
    import bt_cache as _BC
    now = datetime.now(TAIPEI_TZ)
    d = os.environ.get("IHIST_DIR") or "ihist"
    years = int(os.environ.get("BT_YEARS") or 5)
    m = H.load_manifest(d)
    rep = {"kind": "c8_intraday_mkt", "at": now.strftime("%Y-%m-%d %H:%M:%S")}
    if not m:
        rep["error"] = "尚無盤中快取"
        sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "c8_intraday_mkt", "report": rep}).execute()
        return "尚無盤中快取"
    per = {}
    for sym in m["fetch"]:
        data = H.load(d, sym)
        if data is None or not len(data["t"]):
            continue
        ird = H.to_ir_days(data)
        per[sym] = {dd.strftime("%Y-%m-%d"): IR.day_stats(v) for dd, v in ird.items() if v}
        del ird, data
    m1000, m0930 = CX.market_proxy(per, "p1000"), CX.market_proxy(per, "p0930")
    events, fail = [], 0
    for sym, ps in per.items():
        try:
            df = _BC.get_daily(sym, years, False, lambda per_, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per_, auto_adjust=False, timeout=20))
            if df is None or len(df) == 0:
                df = _BC.get_daily(sym + "_O", years, False, lambda per_, _s=sym: _yf.Ticker(f"{_s}.TWO").history(period=per_, auto_adjust=False, timeout=20))
            df = df.dropna(subset=["Close"]) if df is not None else None
            if df is None or len(df) < 200:
                fail += 1
                continue
            events += CX.build_events(sym, df, ps, m1000, m0930, min_gap=1.0)
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[查8盤中大盤] {sym} 略過：{type(e).__name__}")
        time.sleep(0.2)
    res = CX.analyze(events)
    days_all = sorted({dd for ps in per.values() for dd in ps})
    res["_meta"] = {"kind": "c8_intraday_mkt", "at": rep["at"], "stocks": len(per), "fail": fail, "events": len(events),
                    "intraday_days": len(days_all), "first": days_all[0] if days_all else None, "last": days_all[-1] if days_all else None,
                    "proxy_days": len(m1000), "rejected": CX.M.REJECTED["n"], "rejected_why": dict(CX.WHY), "mismatch_samples": CX.MISMATCH_SAMPLES}
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "c8_intraday_mkt", "report": res}).execute()
    msg = f"查8盤中大盤：快取 {len(per)} 檔、盤中日 {len(days_all)}、事件 {len(events)} 筆、失敗 {fail}"
    print(f"[盤中5年] {msg}")
    return msg


def stage_intraday_combo_bt(sb):
    """【2026-10-22 老闆：三關可能不用，改 09:30／11:00／12:30 多時點判斷，排列上百種組合，找讓每個做多指令勝率≥五成的規則】
    多時點條件 × 進場時點 × 出場規則 全組合 5 年回測（邏輯見 intraday_combo_bt.py）；另附當沖停損回測（intraday_timing_bt F）。
    讀盤中 5 分K 快取（IHIST_DIR）＋回測快取（日K、FinMind）。只查行情、不下單；結果只寫 ui_selftest_reports（summary=intraday_combo_bt）；公開日誌只印數量。"""
    import yfinance as _yf
    import intraday_hist as H
    import intraday_timing_bt as IT
    import intraday_combo_bt as XC
    import cmd_deep_bt as CB
    import bt_cache as _BC
    now = datetime.now(TAIPEI_TZ)
    d = os.environ.get("IHIST_DIR") or "ihist"
    years = int(os.environ.get("BT_YEARS") or 5)
    _wc.get_threshold = lambda k: _wc.DEFAULT_THRESHOLDS[k]
    m = H.load_manifest(d)
    if not m:
        raise RuntimeError("尚無盤中快取")
    tw = _yf.Ticker("^TWII").history(period=f"{years + 1}y", auto_adjust=False, timeout=20).dropna(subset=["Close"])
    _c = tw["Close"]
    _m60 = _c.rolling(60).mean()
    bull = {x.strftime("%Y-%m-%d"): bool(a > b) for x, a, b in zip(_c.index, _c, _m60) if b == b}
    ev_by, dt_ev = {}, []
    stocks, fail = 0, 0
    for sym in m["fetch"]:
        data = H.load(d, sym)
        if data is None or not len(data["t"]):
            continue
        prof = IT.day_profiles(data)
        del data
        if len(prof) < 60:
            continue
        stocks += 1
        dt_ev += IT.daytrade_baseline(prof, bull)
        try:
            df = _BC.get_daily(sym, years + 1, True, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=True, timeout=20))
            df = df.dropna(subset=["Close"]) if df is not None else None
            if df is None or len(df) < 300:
                fail += 1
                continue
            df.index = df.index.tz_localize(None) if df.index.tz is not None else df.index
            inst = rev = pe = None
            try:
                inst = _BC.get_obj("fm_inst", f"{sym}_{years}", lambda: _wc.fetch_institutional_history(sym, years, ""))
            except Exception:  # noqa: BLE001
                inst = None
            try:
                rev = _BC.get_obj("fm_rev", f"{sym}_{years}", lambda: _wc.fetch_revenue_history_lagged(sym, years, ""))
            except Exception:  # noqa: BLE001
                rev = None
            try:
                _p = _BC.get_obj("fm_pe", f"{sym}_{years + 3}", lambda: _wc.fetch_pe_history(sym, "", years=years + 3))
                if _p is not None and not _p.empty and "PER" in _p.columns:
                    _s = _p.dropna(subset=["PER"]).set_index("date")["PER"]
                    _s = _s[_s > 0].sort_index()
                    _s.index = [str(x)[:10] for x in _s.index]
                    pe = _s if not _s.empty else None
            except Exception:  # noqa: BLE001
                pe = None
            rows = CB.build_rows(sym, df, inst=inst, rev=rev, pe=pe, eval_fn=_wc.evaluate_single_condition,
                                 lookup_rev=_wc._lookup_lagged_revenue, pe_landmine=_wc.PE_LANDMINE,
                                 vol_surge=_wc.DEFAULT_THRESHOLDS["vol_ratio_surge"], vol_low=_wc.DEFAULT_THRESHOLDS["vol_ratio_low"],
                                 feat_fn=_wc.compute_rule_features, cycle_fn=_wc.rev_cycle_up, yoys_fn=_wc._rev_yoys_asof,
                                 mkt_bull=bull, kline_fn=_wc.detect_k_line_patterns_v152)
            for k, v in XC.combo_events(sym, df, rows, prof, bull=bull).items():
                ev_by.setdefault(k, []).extend(v)
            dt_ev += IT.daytrade_events(sym, df, rows, prof, bull)
            del rows
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[多時點組合回測] {sym} 日K／訊號略過：{type(e).__name__}")
        time.sleep(0.1)
    counts = {k: len(v) for k, v in ev_by.items()}
    print(f"[多時點組合回測] {stocks} 檔、事件 {sum(counts.values())}、當沖事件 {len(dt_ev)}、日K失敗 {fail}；開始計算組合")
    res = XC.analyze(ev_by)
    res["F_daytrade"] = IT.analyze_daytrade(dt_ev)
    res["_meta"] = {"kind": "intraday_combo_bt", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "stocks": stocks, "fail": fail,
                    "events": counts, "daytrade_events": len(dt_ev), "masks": len(XC.mask_list()), "entries": XC.ENTRY}
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "intraday_combo_bt", "report": res}).execute()
    msg = f"多時點組合回測：{stocks} 檔、事件 {sum(counts.values())}、當沖事件 {len(dt_ev)}、日K失敗 {fail}"
    print(f"[多時點組合回測] {msg}")
    return msg


def stage_intraday_timing_bt(sb):
    """【2026-10-21 老闆：10:00 只能當過濾，那其他時點（11:00、12:45…）是否更適合進場？查7 要不要改別的時點？要自己驗證給最佳答案】
    盤中進場時點全網格 5 年回測（邏輯、時點、限制見 intraday_timing_bt.py）。讀盤中 5 分K 快取（IHIST_DIR）＋回測快取（日K、FinMind）。
    只查行情、不下單；結果只寫 ui_selftest_reports（summary=intraday_timing_bt）；公開日誌只印數量。"""
    import yfinance as _yf
    import intraday_hist as H
    import intraday_timing_bt as IT
    import cmd_deep_bt as CB
    import bt_cache as _BC
    now = datetime.now(TAIPEI_TZ)
    d = os.environ.get("IHIST_DIR") or "ihist"
    years = int(os.environ.get("BT_YEARS") or 5)
    _wc.get_threshold = lambda k: _wc.DEFAULT_THRESHOLDS[k]
    m = H.load_manifest(d)
    if not m:
        raise RuntimeError("尚無盤中快取")
    tw = _yf.Ticker("^TWII").history(period=f"{years + 1}y", auto_adjust=False, timeout=20).dropna(subset=["Close"])
    cal = list(tw.index.strftime("%Y-%m-%d"))
    cal_next = {a: b for a, b in zip(cal, cal[1:])}
    _c = tw["Close"]
    _m60 = _c.rolling(60).mean()
    bull = {x.strftime("%Y-%m-%d"): bool(a > b) for x, a, b in zip(_c.index, _c, _m60) if b == b}
    long_ev, on_ev, he_ev, w_rows, sh_ev, vp_acc, dt_ev = [], [], [], [], [], [], []
    stocks, fail, cover = 0, 0, {"inst": 0, "rev": 0, "pe": 0}
    for sym in m["fetch"]:
        data = H.load(d, sym)
        if data is None or not len(data["t"]):
            continue
        prof = IT.day_profiles(data)
        del data
        if len(prof) < 60:
            continue
        stocks += 1
        pdays = sorted(prof.items())
        ok = IT.consecutive(pdays, cal_next)
        on_ev += IT.overnight_events(sym, pdays, bull=bull, ok=ok)
        he_ev += IT.hold_exit_events(pdays, ok=ok)
        w_rows += IT.window_rows(sym, pdays, cal_next=cal_next)
        sh_ev += IT.short_events(sym, pdays, cal_next)
        dt_ev += IT.daytrade_baseline(prof, bull)
        vp_acc += [pf for _, pf in pdays[::5]]          # 成交量分布抽樣（每 5 天 1 天）
        try:
            df = _BC.get_daily(sym, years + 1, True, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=True, timeout=20))
            df = df.dropna(subset=["Close"]) if df is not None else None
            if df is None or len(df) < 300:
                fail += 1
                continue
            df.index = df.index.tz_localize(None) if df.index.tz is not None else df.index
            inst = rev = pe = None
            try:
                inst = _BC.get_obj("fm_inst", f"{sym}_{years}", lambda: _wc.fetch_institutional_history(sym, years, ""))
                cover["inst"] += int(inst is not None and len(inst) > 0)
            except Exception:  # noqa: BLE001
                inst = None
            try:
                rev = _BC.get_obj("fm_rev", f"{sym}_{years}", lambda: _wc.fetch_revenue_history_lagged(sym, years, ""))
                cover["rev"] += int(rev is not None and len(rev) > 0)
            except Exception:  # noqa: BLE001
                rev = None
            try:
                _p = _BC.get_obj("fm_pe", f"{sym}_{years + 3}", lambda: _wc.fetch_pe_history(sym, "", years=years + 3))
                if _p is not None and not _p.empty and "PER" in _p.columns:
                    _s = _p.dropna(subset=["PER"]).set_index("date")["PER"]
                    _s = _s[_s > 0].sort_index()
                    _s.index = [str(x)[:10] for x in _s.index]
                    pe = _s if not _s.empty else None
                    cover["pe"] += int(pe is not None)
            except Exception:  # noqa: BLE001
                pe = None
            rows = CB.build_rows(sym, df, inst=inst, rev=rev, pe=pe, eval_fn=_wc.evaluate_single_condition,
                                 lookup_rev=_wc._lookup_lagged_revenue, pe_landmine=_wc.PE_LANDMINE,
                                 vol_surge=_wc.DEFAULT_THRESHOLDS["vol_ratio_surge"], vol_low=_wc.DEFAULT_THRESHOLDS["vol_ratio_low"],
                                 feat_fn=_wc.compute_rule_features, cycle_fn=_wc.rev_cycle_up, yoys_fn=_wc._rev_yoys_asof,
                                 mkt_bull=bull, kline_fn=_wc.detect_k_line_patterns_v152)
            long_ev += IT.long_events(sym, df, rows, prof)
            dt_ev += IT.daytrade_events(sym, df, rows, prof, bull)
            del rows
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[盤中時點回測] {sym} 日K／訊號略過：{type(e).__name__}")
        time.sleep(0.1)
    res = {"A_long": IT.analyze_long(long_ev), "B_overnight": IT.analyze_overnight(on_ev), "C_hold_exit": IT.analyze_hold_exit(he_ev),
           "D_windows": IT.analyze_windows(w_rows), "E_short": IT.analyze_short(sh_ev), "volume_profile": IT.volume_profile(vp_acc),
           "F_daytrade": IT.analyze_daytrade(dt_ev)}
    days_all = sorted({r["date"] for r in w_rows})
    res["_meta"] = {"kind": "intraday_timing_bt", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "stocks": stocks, "fail": fail, "coverage": cover,
                    "long_events": len(long_ev), "overnight_events": len(on_ev), "hold_exit_events": len(he_ev), "window_rows": len(w_rows),
                    "short_events": len(sh_ev), "daytrade_events": len(dt_ev), "first": days_all[0] if days_all else None, "last": days_all[-1] if days_all else None,
                    "grid": IT.GRID, "windows": [f"{a}-{b}" for a, b in IT.WINDOWS]}
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "intraday_timing_bt", "report": res}).execute()
    msg = (f"盤中時點回測：{stocks} 檔、多方事件 {len(long_ev)}、隔日沖候選 {len(on_ev)}、漲停持有 {len(he_ev)}、時段樣本 {len(w_rows)}、"
           f"查8 {len(sh_ev)}、日K失敗 {fail}")
    print(f"[盤中5年] {msg}")
    return msg


def stage_c8_card_split(sb):
    """【2026-10-20 老闆：戰卡偏多 vs 查8 做空的實際成績拆開看】邏輯見 c8_card_bt.py。評分歷史＝market_signal_snapshot（約 41 個交易日）。
    只用 yfinance 日K，結果只寫 ui_selftest_reports（summary=c8_card_split）；公開日誌只印數量。"""
    import yfinance as _yf
    import c8_card_bt as CC
    import bt_cache as _BC
    now = datetime.now(TAIPEI_TZ)
    score, off = {}, 0
    while True:
        part = (sb.table("market_signal_snapshot").select("symbol,trade_date,score").not_.is_("score", "null").order("trade_date").order("symbol").range(off, off + 999).execute().data) or []
        for r in part:
            score.setdefault(r["symbol"], {})[str(r["trade_date"])[:10]] = float(r["score"])
        if len(part) < 1000:
            break
        off += 1000
    events, fail = [], 0
    for sym, sm in score.items():
        try:
            df = _BC.get_daily(sym, 1, False, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=False, timeout=20))
            if df is None or len(df) == 0:
                df = _BC.get_daily(sym + "_O", 1, False, lambda per, _s=sym: _yf.Ticker(f"{_s}.TWO").history(period=per, auto_adjust=False, timeout=20))
            df = df.dropna(subset=["Close"]) if df is not None else None
            if df is None or len(df) < 20:
                fail += 1
                continue
            events += CC.build_events(sym, df, sm)
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[查8戰卡拆分] {sym} 略過：{type(e).__name__}")
    res = CC.analyze(events)
    res["_meta"] = {"kind": "c8_card_split", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "pool": len(score), "fail": fail,
                    "note": "評分歷史約 41 個交易日、單一盤勢，事件少，僅供觀察；成本 0.435%"}
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "c8_card_split", "report": res}).execute()
    msg = f"查8戰卡拆分：{len(score)} 檔、事件 {len(events)} 筆、失敗 {fail}"
    print(f"[查8戰卡拆分] {msg}")
    return msg


def stage_overnight_bt(sb):
    """【2026-10-17】隔日沖（2天1夜：收盤前買、隔天開盤賣）5 年日K回測（邏輯見 overnight_bt.py）。只用 yfinance 日K，不耗 FinMind。
    BT_N（預設 300）、BT_YEARS（預設 5）。結果只寫 ui_selftest_reports（summary=overnight_bt）。"""
    import yfinance as _yf
    import overnight_bt as OB
    now = datetime.now(TAIPEI_TZ)
    n = int(os.environ.get("BT_N") or 300)
    years = int(os.environ.get("BT_YEARS") or 5)
    symbols, pool_mode = _bt_pool(sb, n)
    mkt_bull = _mkt_bull_map(years)
    rows, fail = [], 0
    for sym in symbols:
        try:
            import bt_cache as _BC   # 【2026-10-17】回測資料留存快取
            df = _BC.get_daily(sym, years, False, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=False, timeout=20))
            df = df.dropna(subset=["Close"]) if df is not None else None
            if df is None or len(df) < 200:
                fail += 1
                continue
            rows += OB.build_rows(sym, df, mkt_bull=mkt_bull)
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[隔日沖回測] {sym} 略過：{type(e).__name__}")
        time.sleep(0.2)
    res = OB.analyze(rows)
    # 【2026-10-17】T 日強勢股（漲停／爆量）→ T+1 各種應對（放空、做多、開盤賣）5 年；再疊「隔日沖分點買超佔比」（分點資料只有近 2~3 個月）
    dt_map = {}
    try:
        _dyn = set(get_dynamic_day_trader_brokers(sb) or {})
        _names = list(_wc.DAY_TRADER_BROKERS) + sorted(_dyn)
        _off = 0
        while True:
            _bf = (sb.table("broker_flows").select("symbol,log_date,broker_name,net_shares,pct_of_volume")
                   .gt("net_shares", 0).not_.is_("pct_of_volume", "null").order("id").range(_off, _off + 999).execute().data) or []
            for _r in _bf:
                if any(k in (_r.get("broker_name") or "") for k in _names):
                    _k = (_r["symbol"], str(_r["log_date"])[:10])
                    dt_map[_k] = dt_map.get(_k, 0.0) + float(_r.get("pct_of_volume") or 0)
            if len(_bf) < 1000:
                break
            _off += 1000
    except Exception as e:  # noqa: BLE001
        print(f"[隔日沖回測] 分點資料讀取失敗：{type(e).__name__}")
    rows_t1 = []
    _dt_syms = sorted({k[0] for k in dt_map})
    for sym in list(dict.fromkeys(symbols + _dt_syms)):
        try:
            import bt_cache as _BC
            df = _BC.get_daily(sym, years, False, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=False, timeout=20))
            df = df.dropna(subset=["Close"]) if df is not None else None
            if df is None or len(df) < 60:
                continue
            _pct = {d: v for (s_, d), v in dt_map.items() if s_ == sym}
            _rt = OB.build_rows_t1(sym, df, mkt_bull=mkt_bull, dt_pct=_pct)
            if sym not in symbols:     # 只為了分點分析才加進來的股票：只留有分點資料的日子，避免改變 5 年母體
                _rt = [r for r in _rt if r["date"] in _pct]
            rows_t1 += _rt
        except Exception:  # noqa: BLE001
            continue
    res["_t1"] = OB.analyze_t1(rows_t1)
    res["_t1_meta"] = {"rows": len(rows_t1), "broker_pairs": len(dt_map), "broker_syms": len(_dt_syms)}
    try:
        import bt_cache as _BC
        res["_cache"] = _BC.summary()
    except Exception:  # noqa: BLE001
        pass
    res["_meta"] = {"kind": "overnight_bt", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "pool": len(symbols), "fail": fail, "rows": len(rows),
                    "pool_mode": pool_mode}
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "overnight_bt", "report": res}).execute()
    msg = f"隔日沖回測：{len(symbols)} 檔、{len(rows)} 列、失敗 {fail}"
    print(f"[隔日沖回測] {msg}")
    _log_stage_run(sb, "overnight_bt", now.strftime("%Y-%m-%d"), picked_count=len(symbols), executed_count=len(rows),
                   gate_status="normal", note=msg)
    return msg


def stage_dt_broker_backfill(sb):
    """【2026-10-18 老闆：隔日沖分點資料要能抓到 5 年來回測】只抓「事件日」：5 年內 T 日漲停收盤的股票（隨機 300 檔＋目前分點範圍），
    每個事件抓 T 日與 T+1 日的買賣超前 15 大分點（元大 DJ 公開頁單日查詢，條款為一般性聲明；每次間隔 ≥2.5 秒）。
    結果存回測快取（bt_cache：dj_day/代號_日期，歷史資料不會變，永久有效），不寫資料庫；可續跑，DT_BUDGET_MIN（預設 300 分鐘）用完就停。
    之後分析：①已知隔日沖分點（靜態名單＋動態名單）在 T 日買超佔比 ≥20% 時，T+1 各做法的結果；
    ②用 2024/3 以前的資料自己找「T 日大買、T+1 大賣」的分點（自建隔日沖名單），只在 2024/3 以後驗證（避免偷看）。
    結果只寫 ui_selftest_reports（summary=dt_broker_bt）；公開日誌只印數量。"""
    import yfinance as _yf
    import bt_cache as _BC
    import overnight_bt as OB
    now = datetime.now(TAIPEI_TZ)
    years = int(os.environ.get("BT_YEARS") or 5)
    budget = float(os.environ.get("DT_BUDGET_MIN") or 300) * 60
    limit = int(os.environ.get("DT_LIMIT") or 0)
    t0 = time.time()
    probe = (os.environ.get("DIAG_SYMBOL") or "").strip() == "dtprobe"   # 試探：各年份平均抽 40 個事件，確認 DJ 歷史能回溯多遠
    if (os.environ.get("DIAG_SYMBOL") or "").strip() == "analyze":      # 【2026-10-21】只用快取重算、不抓新資料
        budget = 0
    if not (os.environ.get("DIAG_SYMBOL") or "").startswith("random"):
        os.environ["DIAG_SYMBOL"] = "random:300"
    symbols, pool_mode = _bt_pool(sb, 300)
    try:
        symbols = list(dict.fromkeys(symbols + list(get_broker_flows_target_symbols(sb))[:200]))
    except Exception:  # noqa: BLE001
        pass
    mkt_bull = _mkt_bull_map(years)
    daily, events = {}, []
    for sym in symbols:
        df = _BC.get_daily(sym, years, False, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=False, timeout=20))
        if df is None or len(df) < 60:
            continue
        df = df.dropna(subset=["Close"])
        daily[sym] = df
        idx = df.index.strftime("%Y-%m-%d")
        C, H = df["Close"].to_numpy(dtype=float), df["High"].to_numpy(dtype=float)
        for i in range(26, len(df) - 1):
            if C[i - 1] > 0 and C[i] / C[i - 1] - 1 >= 0.095 and C[i] >= H[i] * 0.999:
                events.append((sym, idx[i], idx[i + 1]))
    events.sort(key=lambda x: x[1], reverse=True)       # 新到舊：近期最有用、也最可能抓得到
    if probe:
        events = events[::max(1, len(events) // 40)]
    if limit:
        events = events[:limit]
    got = empty = err = 0
    def _fetch(sym, d):
        df = _wc.fetch_dj_branch_data(sym, d, d)
        if df is None or df.empty:
            return None
        if df.attrs.get("data_date") and df.attrs.get("data_date") != d:
            return None
        return [{"b": str(r["broker_name"]), "buy": int(r["buy_shares"]), "sell": int(r["sell_shares"]), "net": int(r["net_shares"]),
                 "pct": (float(r["pct_of_volume"]) if "pct_of_volume" in df.columns and pd.notna(r.get("pct_of_volume")) else None)}
                for _, r in df.iterrows()]
    for sym, d0, d1 in events:
        if time.time() - t0 > budget:
            break
        for d in (d0, d1):
            key = f"{sym}_{d}"
            if os.path.exists(_BC._p("dj_day", key)) or os.path.exists(_BC._p("dj_empty", key)):
                continue
            rows = _fetch(sym, d)
            if rows:
                _BC._write(_BC._p("dj_day", key), rows)
                got += 1
            else:
                if _wc._dj_fail_streak.get("yuanta", 0) >= 3:
                    err += 1
                    break
                _BC._write(_BC._p("dj_empty", key), 1)
                empty += 1
        if _wc._dj_fail_streak.get("yuanta", 0) >= 3:
            print("[隔日沖分點回補] 元大 DJ 連續失敗，停止（下次接續）")
            break
    # 分析
    names_static = list(_wc.DAY_TRADER_BROKERS)
    try:
        names_dyn = sorted(set(get_dynamic_day_trader_brokers(sb) or {}))
    except Exception:  # noqa: BLE001
        names_dyn = []
    have = []
    for sym, d0, d1 in events:
        a = _BC._read(_BC._p("dj_day", f"{sym}_{d0}")) if os.path.exists(_BC._p("dj_day", f"{sym}_{d0}")) else None
        b = _BC._read(_BC._p("dj_day", f"{sym}_{d1}")) if os.path.exists(_BC._p("dj_day", f"{sym}_{d1}")) else None
        if a:
            have.append((sym, d0, d1, a, b))
    # ② 自建名單：2024/3 以前，分點在 T 日淨買超前 15、T+1 淨賣超 ≥ T 日買超 7 成 的次數與比例
    stat = {}
    for sym, d0, d1, a, b in have:
        if d0 > OB.IS_END or not b:
            continue
        sell1 = {r["b"]: -r["net"] for r in b if r["net"] < 0}
        for r in a:
            if r["net"] <= 0:
                continue
            s_ = stat.setdefault(r["b"], [0, 0])
            s_[0] += 1
            if sell1.get(r["b"], 0) >= 0.7 * r["net"]:
                s_[1] += 1
    self_list = sorted(k for k, (n_, f_) in stat.items() if n_ >= 20 and f_ / n_ >= 0.5)
    def _dt_pct(rows, names):
        tot = sum(r["pct"] or 0 for r in rows if r["net"] > 0)
        dt = sum(r["pct"] or 0 for r in rows if r["net"] > 0 and any(k in r["b"] for k in names))
        return dt if tot else None
    if len(self_list) >= 10 and len(have) >= 0.9 * len(events):   # 事件分點抓到 9 成以上才更新名單（每日分點旗標用）
        try:
            sb.table("system_config").upsert({"config_key": "dt_self_list", "config_value": json.dumps(
                {"built_at": now.strftime("%Y-%m-%d"), "events": len(have), "names": self_list}, ensure_ascii=False)},
                on_conflict="config_key").execute()
        except Exception:  # noqa: BLE001
            pass
    res = {"_meta": {"kind": "dt_broker_bt", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "pool_mode": pool_mode,
                     "events": len(events), "events_with_broker": len(have), "fetched_now": got, "empty_now": empty, "err": err,
                     "oldest_with_broker": min((h[1] for h in have), default=None), "self_list_n": len(self_list),
                     "self_list": self_list[:60], "cache": _BC.summary()}}
    for tag, names in (("static_dyn", names_static + names_dyn), ("self_built", self_list)):
        rows = []
        for sym, d0, d1, a, b in have:
            p = _dt_pct(a, names)
            if p is None:
                continue
            df = daily.get(sym)
            if df is None:
                continue
            rt = [r for r in OB.build_rows_t1(sym, df, mkt_bull=mkt_bull, dt_pct={d0: p}) if r["date"] == d0]
            rows += rt
        an = OB.analyze_t1(rows)
        res[tag] = {k: v for k, v in an.items() if k.startswith(("lu_dt20", "lu", "dt20", "dt_low"))}
        if tag == "self_built":
            res[tag + "_OOS_only"] = OB.analyze_t1([r for r in rows if r["date"] > OB.IS_END])
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "dt_broker_bt", "report": res}).execute()
    msg = f"隔日沖分點回補：事件 {len(events)}、已有分點 {len(have)}、本次新抓 {got} 天、無資料 {empty}、自建名單 {len(self_list)} 家"
    print(f"[隔日沖分點回補] {msg}")
    _log_stage_run(sb, "dt_broker_backfill", now.strftime("%Y-%m-%d"), picked_count=len(events), executed_count=len(have),
                   gate_status="normal", note=msg[:300])
    return msg


def _diag_symbols_or_pool(sb, n):
    """DIAG_SYMBOL 若是逗號分隔的代號就用它；否則（含 random:N）用回測母體 _bt_pool。回傳代號清單。"""
    raw = (os.environ.get("DIAG_SYMBOL") or "").strip()
    if raw and not raw.startswith("random") and raw not in ("analyze", "dtprobe"):
        return [x.strip() for x in raw.split(",") if x.strip()]
    if not raw.startswith("random"):
        os.environ["DIAG_SYMBOL"] = f"random:{n}"
    return _bt_pool(sb, n)[0]


def stage_price_verify(sb):
    """【2026-11-15】價格查證階段（price_verify_stage.py）：先讀 twse_market_snapshot、再讀回測快取，缺漏標記待補。
    輸入：DIAG_SYMBOL＝逗號分隔代號（空＝回測母體前 50）；PV_START／PV_END（預設近 14 天）。結果只寫 ui_selftest_reports；日誌只印數量。"""
    import price_verify_stage as _PV
    now = datetime.now(TAIPEI_TZ)
    end = (os.environ.get("PV_END") or "").strip() or now.strftime("%Y-%m-%d")
    start = (os.environ.get("PV_START") or "").strip() or (now - timedelta(days=14)).strftime("%Y-%m-%d")
    symbols = _diag_symbols_or_pool(sb, 50)
    counts, _plan = _PV.run_stage(sb, symbols, start, end, is_trading_day=lambda d_: is_trading_day(datetime.strptime(d_, "%Y-%m-%d").replace(tzinfo=TAIPEI_TZ)),
                                  cache_dir=os.environ.get("BT_CACHE_DIR") or None)
    msg = f"價格查證：{counts['symbols']} 檔×{counts['days']} 日，快照 {counts['from_snapshot']}、快取 {counts['from_cache']}、待補 {counts['pending']}、衝突 {counts['conflicts']}"
    _log_stage_run(sb, "price_verify", now.strftime("%Y-%m-%d"), picked_count=counts["total"], executed_count=counts["from_snapshot"] + counts["from_cache"],
                   gate_status="normal", note=msg[:300])
    return msg


def stage_broker_event_backfill(sb):
    """【2026-11-15】券商分點按需求回補（broker_event_backfill.py）：事件日（漲停／爆量突破／波段起點）前後抓分點，
    沿用 dt_broker_backfill 的 DJ 單日查詢與回測快取（dj_day／dj_empty），不寫主資料庫大表。
    輸入：DIAG_SYMBOL＝逗號分隔代號（空＝回測母體 100 檔）；BE_KINDS（預設三種全開）；BE_BEFORE／BE_AFTER（預設 1／1）；
    BE_SINCE（事件日下限）；BE_BUDGET_MIN（預設 300）。"""
    import yfinance as _yf
    import bt_cache as _BC
    import broker_event_backfill as _BE
    now = datetime.now(TAIPEI_TZ)
    years = int(os.environ.get("BT_YEARS") or 5)
    kinds = tuple(k.strip() for k in (os.environ.get("BE_KINDS") or ",".join(_BE.KINDS)).split(",") if k.strip())
    symbols = _diag_symbols_or_pool(sb, 100)

    def _load(sym):
        return _BC.get_daily(sym, years, False, lambda per, _s=sym: _yf.Ticker(f"{_s}.TW").history(period=per, auto_adjust=False, timeout=20))

    def _fetch(sym, day):
        return _BE.rows_from_df(_wc.fetch_dj_branch_data(sym, day, day), day)

    counts, _plan = _BE.run_on_demand(
        symbols, _load, _fetch, _BC, kinds=kinds, before=int(os.environ.get("BE_BEFORE") or 1), after=int(os.environ.get("BE_AFTER") or 1),
        since=(os.environ.get("BE_SINCE") or "").strip() or None, budget_s=float(os.environ.get("BE_BUDGET_MIN") or 300) * 60,
        fail_streak=lambda: _wc._dj_fail_streak.get("yuanta", 0))
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "broker_event_backfill",
                                            "report": {"_meta": {"kind": "broker_event_backfill", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "kinds": list(kinds)},
                                                       "counts": counts, "cache": _BC.summary()}}).execute()
    msg = f"分點按需回補：{counts['symbols']} 檔、事件 {counts['events']}、計畫 {counts['plan_days']} 天、新抓 {counts['fetched']}、無資料 {counts['empty']}、略過 {counts['skipped']}、剩 {counts['left']}"
    _log_stage_run(sb, "broker_event_backfill", now.strftime("%Y-%m-%d"), picked_count=counts["plan_days"], executed_count=counts["fetched"],
                   gate_status="normal", note=msg[:300])
    return msg


def stage_card3_accept(sb):
    """【2026-11-15】戰卡第 3 項驗收（card3_accept.py）：現價誤差 >0.5% 不合格、一句話結論與 intraday_gate_results 一致率 100%、5 天全過。
    結果只寫 ui_selftest_reports(summary=card3_accept)；日誌只印數量。"""
    import card3_accept as _CA
    now = datetime.now(TAIPEI_TZ)
    res = _CA.run(sb)
    msg = f"戰卡第3項驗收：{res['status']}（評估 {res['days_evaluated']} 天、通過 {res['days_passed']} 天）"
    _log_stage_run(sb, "card3_accept", now.strftime("%Y-%m-%d"), picked_count=res["days_evaluated"], executed_count=res["days_passed"],
                   gate_status="normal" if res["status"] == "pass" else "warn", note=msg[:300])
    return msg


def stage_fm_cache_fill(sb):
    """【2026-10-18 老闆：FinMind 基本面今天補齊】把深度回測用的 FinMind 法人／營收／本益比（隨機 300 檔，固定種子）全部抓進回測快取。
    每小時額度用完就等 10 分鐘再試，直到全部有資料或 FM_BUDGET_MIN（預設 320 分鐘）用完；已在快取的不重抓。
    快取與 cmd_deep_backtest 共用（同一組 Actions 快取），之後深度回測直接讀。只寫 ui_selftest_reports（summary=fm_cache_fill）。"""
    import bt_cache as _BC
    now = datetime.now(TAIPEI_TZ)
    years = int(os.environ.get("BT_YEARS") or 5)
    budget = float(os.environ.get("FM_BUDGET_MIN") or 320) * 60
    t0 = time.time()
    if not (os.environ.get("DIAG_SYMBOL") or "").startswith("random"):
        os.environ["DIAG_SYMBOL"] = "random:300"
    symbols, pool_mode = _bt_pool(sb, 300)
    kinds = (("fm_inst", lambda s_: f"{s_}_{years}", lambda s_: _wc.fetch_institutional_history(s_, years, "")),
             ("fm_rev", lambda s_: f"{s_}_{years}", lambda s_: _wc.fetch_revenue_history_lagged(s_, years, "")),
             ("fm_pe", lambda s_: f"{s_}_{years + 3}", lambda s_: _wc.fetch_pe_history(s_, "", years=years + 3)))
    rounds = 0
    while True:
        rounds += 1
        missing = [(k, kf(s_), ff, s_) for s_ in symbols for k, kf, ff in kinds if not os.path.exists(_BC._p(k, kf(s_)))]
        if not missing or time.time() - t0 > budget:
            break
        fails = 0
        for k, key, ff, s_ in missing:
            if time.time() - t0 > budget:
                break
            obj = _BC.get_obj(k, key, lambda _f=ff, _s=s_: _f(_s), max_age_days=3650)
            if obj is None or (hasattr(obj, "__len__") and len(obj) == 0):
                fails += 1
                if fails >= 15:      # 連續失敗多半是額度用完，先等
                    break
            else:
                fails = 0
            time.sleep(0.2)
        left = [1 for s_ in symbols for k, kf, ff in kinds if not os.path.exists(_BC._p(k, kf(s_)))]
        print(f"[FinMind補齊] 第 {rounds} 輪後仍缺 {len(left)} 筆")
        if left and time.time() - t0 < budget - 600:
            time.sleep(600)
    cover = {k: sum(1 for s_ in symbols if os.path.exists(_BC._p(k, kf(s_)))) for k, kf, ff in kinds}
    rep = {"at": now.strftime("%Y-%m-%d %H:%M:%S"), "pool_mode": pool_mode, "symbols": len(symbols), "coverage": cover,
           "rounds": rounds, "cache": _BC.summary()}
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "fm_cache_fill", "report": rep}).execute()
    msg = f"FinMind補齊：{len(symbols)} 檔，法人 {cover['fm_inst']}、營收 {cover['fm_rev']}、本益比 {cover['fm_pe']}"
    print(f"[FinMind補齊] {msg}")
    _log_stage_run(sb, "fm_cache_fill", now.strftime("%Y-%m-%d"), picked_count=len(symbols), executed_count=min(cover.values()),
                   gate_status="normal", note=msg)
    return msg


def stage_market_derivs_sync(sb):
    """【2026-10-16】FinMind 免費大盤／衍生性資料集 → official_open_data（mkt_*）。實作與驗證在 market_derivs.py。"""
    now = datetime.now(TAIPEI_TZ)
    run_date = now.strftime("%Y-%m-%d")
    try:
        import market_derivs as MD
        msg, summ = MD.sync(sb, lambda u, p: _finmind_get(u, p, max_retries=1, timeout=40), today=now.date())
        print(f"[大盤衍生性] {msg}")
        _log_stage_run(sb, "market_derivs_sync", run_date, picked_count=len(summ["datasets"]), executed_count=int(summ["rows"]),
                       gate_status="warning" if summ["errors"] else "normal", note=msg[:300])
        return msg
    except Exception as e:
        err = f"大盤衍生性同步失敗：{type(e).__name__}: {e}"
        print(f"[大盤衍生性] {err}")
        _log_stage_run(sb, "market_derivs_sync", run_date, gate_status="error", note=err[:300])
        return err


def stage_diag_finmind_market(sb):
    """【2026-10-16】實測 FinMind 免費的大盤／衍生性商品資料集（期貨／選擇權三大法人、選擇權日成交、整體市場融資融券、整體法人）：
    每個資料集只打 1 次、近 6 天；記錄 HTTP/訊息/列數/欄位/前 2 列，寫 ui_selftest_reports（kind=diag_finmind_market）。
    若任何一個回「等級不足」就立刻停止後面的（避免 400 累積造成 IP 封鎖）。"""
    now = datetime.now(TAIPEI_TZ)
    start = (now - timedelta(days=6)).strftime("%Y-%m-%d")
    rep = {"kind": "diag_finmind_market", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "items": {}}
    url = "https://api.finmindtrade.com/api/v4/data"
    tests = [("TaiwanFuturesInstitutionalInvestors", {"data_id": "TX"}),
             ("TaiwanOptionInstitutionalInvestors", {"data_id": "TXO"}),
             ("TaiwanStockTotalMarginPurchaseShortSale", {}),
             ("TaiwanStockTotalInstitutionalInvestors", {}),
             ("TaiwanOptionDaily", {"data_id": "TXO", "start_date": (now - timedelta(days=3)).strftime("%Y-%m-%d")})]
    stopped = False
    for ds, extra in tests:
        item = {}
        rep["items"][ds] = item
        if stopped:
            item["skipped"] = "前一項回等級不足，停止以免累積 400"
            continue
        params = {"dataset": ds, "start_date": start}
        params.update(extra)
        try:
            payload = _finmind_get(url, params, max_retries=1, timeout=40)
            rows = payload.get("data", []) if isinstance(payload, dict) else []
            item["status"] = "ok"
            item["rows"] = len(rows)
            if rows:
                item["keys"] = list(rows[0].keys())[:25]
                item["sample"] = [{k: str(v)[:30] for k, v in x.items()} for x in rows[:2]]
                item["dates"] = sorted({str(x.get("date")) for x in rows})[:8]
                if ds == "TaiwanOptionDaily":
                    item["contract_names"] = sorted({str(x.get("call_put")) for x in rows})[:4]
        except Exception as e:
            reason = getattr(e, "reason", "") or type(e).__name__
            item["status"] = "error"
            item["reason"] = str(reason)[:60]
            item["detail"] = str(getattr(e, "detail", "") or e)[:120]
            if "level" in str(reason).lower() or "level" in item["detail"].lower() or "400" in str(item["detail"]):
                stopped = True
        time.sleep(1.5)
    ok = sum(1 for v in rep["items"].values() if v.get("status") == "ok" and v.get("rows"))
    msg = f"FinMind 大盤／衍生性資料集實測：{ok}/{len(tests)} 項有資料"
    print(f"[FinMind大盤診斷] {msg}")
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""),
                                            "summary": "diag_finmind_market", "report": rep}).execute()
    _log_stage_run(sb, "diag_finmind_market", now.strftime("%Y-%m-%d"), picked_count=len(tests), executed_count=ok,
                   gate_status="normal" if ok else "warning", note=msg[:300])
    return msg


def stage_diag_openapi_catalog(sb):
    """【2026-10-16】逐一實測證交所／櫃買 OpenAPI（政府資料開放授權，站方同意之介接方式）的全部 GET 端點：
    記錄是否 200、列數、欄位、資料日期與前2列樣本，寫 ui_selftest_reports（kind=diag_openapi_catalog）。
    只手動觸發；請求間隔 0.7 秒；公開日誌只印數量。用途：確認哪些「目前未接」的籌碼／事件資料真的拿得到，再決定接哪幾支。"""
    import requests as _rq
    now = datetime.now(TAIPEI_TZ)
    rep = {"kind": "diag_openapi_catalog", "at": now.strftime("%Y-%m-%d %H:%M:%S"), "sites": {}}
    hdr = {"Accept": "application/json", "User-Agent": "warroom-research/1.0"}
    sites = {"twse": ("https://openapi.twse.com.tw/v1", "https://openapi.twse.com.tw/v1/swagger.json"),
             "tpex": ("https://www.tpex.org.tw/openapi/v1", "https://www.tpex.org.tw/openapi/swagger.json")}
    total_ok = total_all = 0
    for site, (base, swagger) in sites.items():
        info = {"swagger_status": None, "endpoints": {}}
        rep["sites"][site] = info
        try:
            r = _rq.get(swagger, headers=hdr, timeout=40)
            info["swagger_status"] = r.status_code
            paths = (r.json().get("paths") or {}) if r.status_code == 200 else {}
        except Exception as e:
            info["swagger_error"] = f"{type(e).__name__}: {e}"[:200]
            paths = {}
        for path, spec in paths.items():
            g = (spec or {}).get("get")
            if not g:
                continue
            item = {"summary": str(g.get("summary") or g.get("description") or "")[:80]}
            info["endpoints"][path] = item
            total_all += 1
            try:
                rr = _rq.get(base + path, headers=hdr, timeout=40)
                item["status"] = rr.status_code
                if rr.status_code == 200:
                    rows = rr.json()
                    if isinstance(rows, list):
                        item["rows"] = len(rows)
                        if rows and isinstance(rows[0], dict):
                            item["keys"] = list(rows[0].keys())[:30]
                            item["sample"] = [{k: str(v)[:40] for k, v in list(x.items())[:14]} for x in rows[:2]]
                            for dk in ("Date", "date", "資料日期", "出表日期", "日期"):
                                if dk in rows[0]:
                                    item["date"] = str(rows[0][dk])
                                    break
                        total_ok += 1
            except Exception as e:
                item["error"] = f"{type(e).__name__}: {e}"[:120]
            time.sleep(0.7)
    msg = f"OpenAPI 端點實測：共 {total_all} 支 GET、其中 200 且有列表 {total_ok} 支"
    print(f"[OpenAPI目錄] {msg}")
    sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""),
                                            "summary": "diag_openapi_catalog", "report": rep}).execute()
    _log_stage_run(sb, "diag_openapi_catalog", now.strftime("%Y-%m-%d"), picked_count=total_all,
                   executed_count=total_ok, gate_status="normal" if total_ok else "error", note=msg[:300])
    return msg


def stage_etf_dividend_backfill(sb):
    """【P5 資料｜2026-10-12】只手動觸發：一次補齊所有已有股價 ETF 的 5 年配息（上限 500 檔），之後由 etf_price_sync 每日滾動更新。"""
    today = datetime.now(TAIPEI_TZ).date()
    try:
        import etf_price_sync
        syms = sorted(etf_price_sync._load_state(sb).keys())
        msg, summ = etf_price_sync.sync_dividends(sb, _finmind_get, syms, today=today, cap=etf_price_sync.DIV_BACKFILL_CAP)
        print(f"[ETF配息回補] {msg}")
        _log_stage_run(sb, "etf_dividend_backfill", today.strftime("%Y-%m-%d"), picked_count=int(summ.get("due", 0)),
                       executed_count=int(summ.get("rows_written", 0)),
                       gate_status="warning" if (summ.get("errors") or summ.get("stopped_early")) else "normal", note=msg[:900])
        return msg
    except Exception as e:
        err = f"ETF配息回補失敗：{type(e).__name__}: {e}"
        print(f"[ETF配息回補] {err}")
        _log_stage_run(sb, "etf_dividend_backfill", today.strftime("%Y-%m-%d"), gate_status="error", note=err[:300])
        return err


def stage_etf_composition(sb):
    """【2026-10-10 貼文研究建議 A2｜老闆指示：54C 占比與配息要用排程自動更新】
    收盤後（bundle_evening，在 etf_dividend_sync 之後）：
      ① 讀 etf_dividend_events 的最近除息日，偵測『新的一次配息』→ 台帳新增一筆，54C 占比沿用上一次，標示待確認
      ② 只要有待確認的，推播一次（同一筆不重複推）；人工在 ETF 分頁『稅費設定』確認後轉為 confirmed
      ③ 不會覆寫已確認的紀錄。
    【誠實限制】目前沒有可合法排程抓取的官方結構化來源：TWSE OpenAPI 沒有 ETF 收益分配組成端點；
    各投信公告在 MOPS 與投信官網，本專案規則禁止爬 MOPS 網頁、不繞過條款。所以『占比數字』仍需人工確認，
    排程負責的是偵測新配息、沿用、提醒與留紀錄。若日後找到官方結構化來源，只要在 fetch 處接上即可。"""
    import etf_core as E
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        events, off = [], 0
        while True:
            r = (sb.table("etf_dividend_events").select("symbol,ex_date,cash_per_unit,pay_date")
                 .range(off, off + 999).execute().data or [])
            events += r
            if len(r) < 1000:
                break
            off += 1000
        latest_all = E.latest_ex_by_symbol(events)
        ledger = _json_cfg(get_config(sb, "etf_composition_v1", "{}"), {})
        # 追蹤範圍：已有占比的檔（含台帳既有）＋你持有過的檔。不追蹤全市場 200 多檔配息 ETF，避免待確認洗版。
        master = sb.table("etf_master").select("symbol,div_income_ratio").execute().data or []
        for m in master:   # 一次性帶入：既有人工占比 → 台帳 confirmed 紀錄（以目前最近一次除息日為準）
            if m.get("div_income_ratio") not in (None, "") and m["symbol"] not in ledger and m["symbol"] in latest_all:
                ex = latest_all[m["symbol"]]
                ledger[m["symbol"]] = [{"ex_date": ex["ex_date"], "ratio_54c": float(m["div_income_ratio"]), "ratio_5a": None,
                                        "status": "confirmed", "source": "既有占比（聯合新聞網 2026-10-02 整理，二手）"}]
        # 【2026-10-10 老闆指示】追蹤全部配息 ETF（約 220 檔），不再只追蹤有占比或持有的檔。
        # 為避免一次幾百筆待確認洗版：推播分批，每次最多 ETF_COMP_BATCH 筆，剩下的留到下次排程。
        latest = dict(latest_all)
        new_ledger, pending = E.composition_sync(latest, ledger)
        # 【2026-10-10 死規則一】來源先驗證才寫入：投信公告／人工整理的占比（etf_54c_sourced.json）逐筆驗證後才併入台帳
        sourced = _load_sourced_ratios()
        # 投信公告掃描結果（每筆一個官方來源；由 etf_issuer_scan 解析）
        for _r in _json_cfg(get_config(sb, "etf_issuer_scan_v1", "[]"), []):
            if isinstance(_r, dict) and _r.get("symbol") and _r.get("ex_date") and _r.get("composition"):
                sourced.append({"symbol": _r["symbol"], "ex_date": _r["ex_date"],
                                "sources": [{"url": _r.get("url", ""), "ratio_54c": _r["composition"].get("div"),
                                             "ratio_5a": _r["composition"].get("int")}]})
        all_ex = {}
        for _e in events:   # 全部歷史除息日：來源占比的除息日必須是真的配息事件
            all_ex.setdefault(str(_e.get("symbol") or ""), set()).add(str(_e.get("ex_date") or "")[:10])
        new_ledger, applied, rejected = E.apply_sourced(new_ledger, sourced, latest, all_ex=all_ex)
        if new_ledger != ledger:
            set_config(sb, "etf_composition_v1", json.dumps(new_ledger, ensure_ascii=False))
        notified = set(_json_cfg(get_config(sb, "etf_composition_notified_v1", "[]"), []))
        keys = [f"{sym}|{exd}" for sym, exd in pending]
        fresh = [k for k in keys if k not in notified]
        batch = fresh[:ETF_COMP_BATCH]
        if batch:
            shown = "、".join(k.replace("|", " 除息 ") for k in batch)
            left = len(fresh) - len(batch)
            notify_telegram(f"📋 ETF 54C 占比待確認（本批 {len(batch)} 筆，先沿用上次數字；尚有 {left} 筆待下批）：{shown}\n"
                            f"請到 ETF 分頁「稅費設定」確認實際占比（以投信公告為準）。")
            set_config(sb, "etf_composition_notified_v1", json.dumps(sorted(set(batch) | notified), ensure_ascii=False))
        if rejected:
            print(f"[ETF54C] 來源驗證未通過 {len(rejected)} 筆：{rejected[:5]}")
        note = (f"追蹤 {len(latest)} 檔；待確認 {len(keys)} 筆（本批提醒 {len(batch)}，尚餘 {max(0, len(fresh) - len(batch))}）；"
                f"來源檔併入 {applied} 筆，退回 {len(rejected)} 筆")
        _log_stage_run(sb, "etf_composition", run_date, picked_count=len(latest), executed_count=len(keys),
                       gate_status="normal", note=note)
        return note
    except Exception as e:  # noqa: BLE001
        err = f"ETF 54C 台帳失敗：{type(e).__name__}: {e}"
        print(f"[ETF54C] {err}")
        _log_stage_run(sb, "etf_composition", run_date, gate_status="error", note=err[:300])
        return err


def stage_ai_key_probe(sb):
    """【2026-10-10 老闆指示：Gemini 多一道探測查證】只在 GitHub Actions 執行器內驗證金鑰。
    ① 回報每把金鑰『是否存在』（只報布林，不印金鑰值，也不寫進紀錄）
    ② 存在的金鑰各打一次極小的真任務（要求回 JSON {"ok":true}），通過才算可用
    ③ 結果寫 system_run_log（stage=ai_key_probe）並推播一行摘要。
    這同時是 Secrets 讀取的實機驗證：能在執行器內讀到且呼叫成功，代表 Secrets 本身沒有被擋。"""
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    lines, all_ok = [], True
    names = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "NVIDIA_API_KEY")
    for name in names:
        key = (os.environ.get(name) or "").strip()
        if not key:
            lines.append(f"{name}：未讀到（執行器環境沒有此 Secret）")
            all_ok = False
            continue
        if name == "NVIDIA_API_KEY":
            lines.append(f"{name}：已讀到（不另測，NIM 由早盤排程自行探測）")
            continue
        model = _gemini_pick_model(key)
        ok, res = _wc.call_openai_compatible(
            _GEMINI_BASE, key, model,
            "你是連線測試。只回傳 JSON。", '只回傳 {"ok":true}', timeout=30, max_tokens=60)
        passed = bool(ok and res and '"ok"' in str(res) and "true" in str(res).lower())
        all_ok = all_ok and passed
        lines.append(f"{name}：已讀到（{_gemini_list_note.get(key, '未列表')}），選模型 {model}（試：{_gemini_pick_note.get(key, '')}），最終真呼叫{'通過' if passed else '失敗'}")
    summary = "；".join(lines)
    print(f"[AIKeyProbe] {summary}")
    _log_stage_run(sb, "ai_key_probe", run_date, picked_count=len(names), executed_count=sum(1 for l in lines if "通過" in l),
                   gate_status="normal" if all_ok else "warn", note=summary[:300])
    notify_telegram(f"🔑 AI 金鑰探測：{'全部通過' if all_ok else '有項目未通過'}\n{summary}")
    return summary


def stage_etf_dividend_sync(sb):
    """
    【R99新增，總指揮官指示：ETF月配規劃分頁】每日收盤後同步 ETF 清單／配息事件／現價到
    etf_master、etf_dividend_events（etf_trades 是使用者在網頁手動記的買賣，這裡只讀不寫）。
    實作在 etf_sync.py（可離線測試）；這裡只負責呼叫、留 system_run_log、失敗時推播。
    """
    try:
        import etf_sync
        msg, summ = etf_sync.run_sync(sb)
        print(f"[ETF同步] {msg}")
        if summ.get("new_etfs") or summ.get("gone_etfs"):
            notify_telegram(f"📢 ETF清單異動：{msg}")
        _log_stage_run(sb, "etf_dividend_sync", datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d"),
                       picked_count=int(summ.get("etf_count", 0)), executed_count=int(summ.get("events_written", 0)),
                       gate_status="normal", note=msg)
        return msg
    except Exception as e:
        err = f"ETF同步失敗：{type(e).__name__}: {e}"
        print(f"[ETF同步] {err}")
        _log_stage_run(sb, "etf_dividend_sync", datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d"),
                       gate_status="error", note=err)
        notify_telegram(f"⚠️ {err}")
        return err


def stage_compute_industry_leaders(sb):
    """
    【R98續R6新增，總指揮官指示：龍頭修法(b)+(c)】每日算好「全產業龍頭對照」
    寫進 system_config.industry_leader_map，供 9:30 三關第二關(gate2 龍頭比較)
    使用。做法：
      - FIXED_INDUSTRY_LEADERS 有的族群 → 直接用固定龍頭。
      - 其餘族群(FinMind 粗分類「電子工業」299檔、生技醫療業、電機機械、建材
        營造…這些未覆蓋的) → 動態取「該族群當日成交值最高的一檔」當龍頭，
        資料來自 twse_market_snapshot(約1082檔/日，一次 DB 查詢，不打 yfinance)。
    收盤後算、盤中三關只讀這份快取 → 把慢計算跟時效性排程解耦。查不到資料就
    不寫、維持沿用現有對照(三關端讀不到會退回 FIXED-only，見自建5分K段)。
    """
    lines = []
    stock_to_ind, ind_to_stocks = get_industry_map_with_fallback(sb)
    if not ind_to_stocks:
        msg = "產業對照抓取失敗(空)，本次不更新龍頭對照，維持沿用現有。"
        print(f"[產業龍頭對照] {msg}")
        return msg

    # 取最近一個「有成交值」的交易日
    try:
        _latest = (sb.table("twse_market_snapshot")
                   .select("trade_date")
                   .not_.is_("trading_value", "null")
                   .order("trade_date", desc=True)
                   .limit(1).execute())
        if not _latest.data:
            msg = "twse_market_snapshot 查無成交值資料，本次不更新龍頭對照。"
            print(f"[產業龍頭對照] {msg}")
            return msg
        _use_date = _latest.data[0]["trade_date"]
    except Exception as e:
        msg = f"查最新快照日期失敗({type(e).__name__}: {e})，本次不更新。"
        print(f"[產業龍頭對照] {msg}")
        return msg

    # 拉當日全市場成交值 → {symbol: trading_value}
    turnover = {}
    try:
        _rows = (sb.table("twse_market_snapshot")
                 .select("symbol,trading_value")
                 .eq("trade_date", _use_date)
                 .not_.is_("trading_value", "null")
                 .execute())
        for r in (_rows.data or []):
            _tv = r.get("trading_value")
            if _tv is not None:
                turnover[r["symbol"]] = float(_tv)
    except Exception as e:
        msg = f"拉當日成交值失敗({type(e).__name__}: {e})，本次不更新。"
        print(f"[產業龍頭對照] {msg}")
        return msg

    if not turnover:
        msg = f"{_use_date} 成交值資料為空，本次不更新龍頭對照。"
        print(f"[產業龍頭對照] {msg}")
        return msg

    leader_map = {}
    _fixed_n, _dyn_n, _empty_n = 0, 0, 0
    for ind, stocks in ind_to_stocks.items():
        if not ind:
            continue
        if ind in FIXED_INDUSTRY_LEADERS:
            _code, _name = FIXED_INDUSTRY_LEADERS[ind]
            leader_map[ind] = [_code, _name]
            _fixed_n += 1
            continue
        # 動態：該族群成交值最高的一檔
        _best_code, _best_tv = None, -1.0
        for s in stocks:
            _tv = turnover.get(s)
            if _tv is not None and _tv > _best_tv:
                _best_tv, _best_code = _tv, s
        if _best_code:
            # 排程端沒有 TW_STOCK_NAMES(網頁端專屬)，name 欄位用代號代替；
            # 三關端只用龍頭代號比較、不看名字，網頁顯示時自己查對照表。
            leader_map[ind] = [_best_code, _best_code]
            _dyn_n += 1
        else:
            _empty_n += 1

    try:
        set_config(sb, "industry_leader_map", json.dumps(leader_map, ensure_ascii=False))
    except Exception as e:
        msg = f"寫入 industry_leader_map 失敗：{type(e).__name__}: {e}"
        print(f"[產業龍頭對照] {msg}")
        return msg

    msg = (f"更新完成(依{_use_date}成交值)：共{len(leader_map)}個族群，"
           f"FIXED {_fixed_n} 個、動態 {_dyn_n} 個、無資料略過 {_empty_n} 個。")
    print(f"[產業龍頭對照] {msg}")
    lines.append(msg)
    # 抽樣印幾個動態龍頭供核對(電子工業等)
    for _ind in ("電子工業", "生技醫療業", "電機機械", "建材營造"):
        if _ind in leader_map:
            print(f"[產業龍頭對照] {_ind} 動態龍頭 = "
                  f"{leader_map[_ind][0]} {leader_map[_ind][1]}")
    return msg


def stage_industry_rotation_scan(sb):
    """
    【R98續129新增，總指揮官指示：族群輪動熱力圖排程化，每天收盤後
    掃500檔，晚上10點前跑完】

    這個功能原本只有網頁版手動按鈕觸發(compute_industry_rotation()，
    dashangdao.py)——這裡是排程端的獨立版本，不是直接呼叫那個函式：
    那個函式內部用了get_script_run_ctx()/add_script_run_ctx()做
    Streamlit執行緒context傳遞(讓子執行緒裡的st.cache_data能生效)，
    這件事只在Streamlit網頁環境有意義，GitHub Actions排程環境沒有
    Streamlit執行期，這裡改用單純的ThreadPoolExecutor平行抓取，不需要
    也不能用那段Streamlit專屬邏輯。核心的「算各產業1日/5日/20日平均
    漲跌幅+資金集中度」公式維持跟網頁版一致(同一套統計定義)，只是
    「怎麼平行抓資料」這件事分開寫，兩邊各自用適合自己執行環境的寫法。

    股票池：不是用get_scan_pool()那個「全部上市股票」的池子(那個是
    按代號排序，不是按活躍度)，改用twse_market_snapshot依trading_value
    (成交值)由大到小排序取前500檔——族群輪動看的是「資金往哪裡流」，
    要用有代表性、真的有資金在裡面的股票，不是不分活躍度的全市場，
    這跟網頁版get_scan_pool_ordered()(依成交值排序)的設計精神一致。
    twse_market_snapshot查不到今天的資料時，退回抓最新一筆存在的日期
    (跟stage_overnight_scan的_fetch_snapshot_paged()同一套備援邏輯)。

    結果寫進Supabase system_config的rotation_scan_cache這個key，跟
    網頁版save_rotation_cache()存的格式完全一致({'rows':[...],
    'meta':{...}})，網頁版load_rotation_cache()讀取時不用區分這份
    快取是使用者手動按出來的還是排程自動跑出來的，兩邊共用同一個顯示
    入口，總指揮官打開網頁版隨時都看得到「最新一次」的結果，不用自己
    按按鈕等。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    ROTATION_SCAN_SIZE = 500
    MIN_MEMBERS = 3   # 跟網頁版compute_industry_rotation()同一個門檻，成員太少的產業不列

    _stock_to_ind, _ = get_industry_map_with_fallback(sb)
    if not _stock_to_ind:
        print("[族群輪動排程] 產業分類完全查無資料(含備援快取)，本次無法執行。")
        _log_stage_run(sb, "industry_rotation_scan", run_date, gate_status="error",
                       note="產業分類完全查無資料(含備援快取都沒有)，本次無法執行。")
        return

    # 【跟stage_overnight_scan的_fetch_snapshot_paged()同一套備援邏輯】
    def _fetch_snapshot_paged(_trade_date):
        _rows, _start, _page = [], 0, 1000
        while len(_rows) < ROTATION_SCAN_SIZE:
            _res = (sb.table("twse_market_snapshot").select("symbol,trading_value")
                   .eq("trade_date", _trade_date).order("trading_value", desc=True)
                   .range(_start, _start + _page - 1).execute())
            _batch = _res.data or []
            _rows.extend(_batch)
            if len(_batch) < _page:
                break
            _start += _page
        return _rows[:ROTATION_SCAN_SIZE]

    snap_rows = _fetch_snapshot_paged(run_date)
    if not snap_rows:
        try:
            _latest = (sb.table("twse_market_snapshot").select("trade_date")
                      .order("trade_date", desc=True).limit(1).execute())
            if _latest.data:
                _fallback_date = _latest.data[0]["trade_date"]
                print(f"[族群輪動排程] {run_date}沒有快照資料，退回抓最新一筆存在的日期{_fallback_date}。")
                snap_rows = _fetch_snapshot_paged(_fallback_date)
        except Exception as e:
            print(f"[族群輪動排程] 查詢最新快照日期失敗：{e}")

    if not snap_rows:
        print("[族群輪動排程] twse_market_snapshot查無資料(含fallback抓最新日期也失敗)，本次略過。")
        _log_stage_run(sb, "industry_rotation_scan", run_date, gate_status="error",
                       note="twse_market_snapshot查無資料，本次略過。")
        return

    pool = [r["symbol"] for r in snap_rows]

    by_ind = {}
    for code in pool:
        ind = _stock_to_ind.get(code)
        if ind:
            by_ind.setdefault(ind, []).append(code)
    by_ind = {k: v for k, v in by_ind.items() if len(v) >= MIN_MEMBERS}
    if not by_ind:
        print("[族群輪動排程] 沒有產業達到最低成員數門檻，本次略過。")
        _log_stage_run(sb, "industry_rotation_scan", run_date, gate_status="error",
                       note="沒有產業達到最低成員數門檻(可能是產業分類資料異常)。")
        return

    all_codes = sorted({code for members in by_ind.values() for code in members})
    print(f"[族群輪動排程] 掃描池{len(pool)}檔，涵蓋{len(by_ind)}個產業、"
          f"{len(all_codes)}檔股票開始平行抓取yfinance歷史股價...")

    _hist_cache, _err_count = {}, 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        _futures = {executor.submit(fetch_price_hist, code): code for code in all_codes}
        for _future in concurrent.futures.as_completed(_futures):
            _code = _futures[_future]
            try:
                _hist_cache[_code] = _future.result()
            except Exception:
                _hist_cache[_code] = None
            if _hist_cache[_code] is None:
                _err_count += 1

    rows = []
    for ind, members in by_ind.items():
        r1, r5, r20, vols = [], [], [], []
        for code in members:
            hist = _hist_cache.get(code)
            if hist is None or len(hist) < 21:
                continue
            try:
                closes = hist['Close']
                c0 = float(closes.iloc[-1])
                if c0 <= 0:
                    continue
                c1 = float(closes.iloc[-2])
                c5 = float(closes.iloc[-6])
                c20 = float(closes.iloc[-21])
                if c1 > 0:
                    r1.append((c0 - c1) / c1 * 100)
                if c5 > 0:
                    r5.append((c0 - c5) / c5 * 100)
                if c20 > 0:
                    r20.append((c0 - c20) / c20 * 100)
                vols.append(float(hist['Volume'].iloc[-1]) * c0)
            except (IndexError, ValueError, TypeError):
                continue
        if not r5:
            continue
        rows.append({
            '產業': ind, '檔數': len(r5),
            '1日%': round(sum(r1) / len(r1), 2) if r1 else None,
            '5日%': round(sum(r5) / len(r5), 2),
            '20日%': round(sum(r20) / len(r20), 2) if r20 else None,
            '成交值(億)': round(sum(vols) / 1e8, 2) if vols else None,
        })
    rows.sort(key=lambda x: x['5日%'], reverse=True)
    total_val = sum(r['成交值(億)'] or 0 for r in rows)
    for r in rows:
        r['資金佔比%'] = (round((r['成交值(億)'] or 0) / total_val * 100, 2)
                        if total_val > 0 else None)

    if not rows:
        print(f"[族群輪動排程] 抓了{len(all_codes)}檔，但沒有任何產業湊到足夠的有效樣本"
              f"(yfinance失敗{_err_count}檔)，本次不寫入快取。")
        _log_stage_run(sb, "industry_rotation_scan", run_date, gate_status="error",
                       note=f"抓了{len(all_codes)}檔全部無法湊出有效產業統計，yfinance失敗{_err_count}檔。")
        return

    meta = {
        'count': len(all_codes), 'elapsed': 0,
        'ts': datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S'),
        'source': 'scheduled',   # 【R98續129新增】標記這份結果是排程自動跑的，不是手動按的，
                                 # 網頁版可以用這個欄位選擇要不要在畫面上標示來源，非必要但誠實。
    }
    try:
        set_config(sb, "rotation_scan_cache", json.dumps({'rows': rows, 'meta': meta}, ensure_ascii=False))
        print(f"[族群輪動排程] 已存入{len(rows)}個產業的輪動結果。")
    except Exception as e:
        print(f"[族群輪動排程] 寫入rotation_scan_cache失敗：{e}")
        _log_stage_run(sb, "industry_rotation_scan", run_date, gate_status="error",
                       note=f"計算完成但寫入快取失敗：{e}")
        return

    top3 = rows[:3]
    bot3 = rows[-3:] if len(rows) > 3 else []
    msg_lines = [f"🏭 [{run_date}] 族群輪動熱力圖排程完成（{len(all_codes)}檔股票、{len(rows)}個產業）"]
    msg_lines.append("📈 資金流入前三：" + "、".join(f"{r['產業']}({r['5日%']:+.1f}%)" for r in top3))
    if bot3:
        msg_lines.append("📉 資金流出後三：" + "、".join(f"{r['產業']}({r['5日%']:+.1f}%)" for r in bot3))
    msg_lines.append("完整熱力圖去網頁版「族群輪動熱力圖」面板查看。")
    notify_telegram("\n".join(msg_lines))
    _log_stage_run(sb, "industry_rotation_scan", run_date, picked_count=len(all_codes),
                   executed_count=len(all_codes) - _err_count, gate_status="normal",
                   note=f"{len(all_codes)}檔股票、{len(rows)}個產業，yfinance失敗{_err_count}檔。")


def _backfill_pick_targets(all_symbols, done, attempted, batch_size):
    """【2026-10-07 修】歷史回補挑目標：已回補（done）或『已嘗試過』（attempted：FinMind 沒有該檔早期資料、或該檔本來就沒有此欄位，
    例如金融業沒有營業收入）的都不再重打。原本只看 done，沒有早期資料的檔（資產負債表 2 檔、損益表 28 檔）永遠被選中、每次白打、
    且『成功 0』被記成 error。早期（113 年以前）的財報是固定歷史，成功嘗試一次就夠了；只有『請求失敗/寫入全失敗』才留待下次重試。
    回傳 (targets, need_total)。"""
    need = [s for s in all_symbols if s not in done and s not in attempted]
    return need[:batch_size], len(need)


def _backfill_gate_status(ok, empty, fail):
    """成功、或只是『查無早期資料』都算 normal；只有真的請求/寫入失敗且沒有任何成功才是 error。"""
    return "error" if (fail > 0 and ok == 0 and empty == 0) else "normal"


def _load_backfill_attempted(sb, key):
    try:
        v = get_config(sb, key, "")
        d = v if isinstance(v, dict) else (json.loads(v) if isinstance(v, str) and v.strip() else {})
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def stage_mops_balance_sheet_backfill(sb):
    """
    【R98續43新增，總指揮官指示方案C：用FinMind回補112/111/110年資產
    負債表】跟stage_backfill_shares_outstanding()同一套「斷點續傳＋
    每次限量」設計——不追求一次補完全市場，手動多按幾次workflow_
    dispatch（或排一個離峰時段的cron）幾天內就能把民國113年以前的
    資產負債表逐步補齊，不會一次撞爆FinMind額度。

    判斷「還沒回補過」的依據：查mops_financial_snapshot裡，該symbol
    是否已經有year_roc<113的紀錄——有就代表已經處理過(不論那次有沒有
    抓到完整資料，都不重複打，避免浪費額度反覆嘗試FinMind本來就沒有
    的早期資料，例如上市時間較晚的公司)，沒有就是這次的目標。

    每支股票一次呼叫fetch_finmind_balance_sheet_history()時間範圍設
    2011-01-01到2024-03-30(113年以前)，一次拿完該股票FinMind有的所有
    早期資產負債表季度，upsert進mops_financial_snapshot；quarter_end_
    date/disclosure_date_est用季底+45天估算，跟其他MOPS寫入邏輯一致。
    """
    _batch_size = int(os.environ.get("BACKFILL_BS_BATCH_SIZE") or "50")

    # 【R98續46修復，找到連續3次卡在同一批50檔的真正根因】原本用單次
    # .execute()查詢year_roc<113的全部紀錄，但這張表這個條件下已經有
    # 3226筆，遠超Supabase單次查詢預設1000筆上限——_already_done集合
    # 只拿到「插入順序在前1000筆內」的一部分symbol，後面才被回補的
    # symbol即使早就有pre-113資料，也會被誤判成「還沒處理過」，導致
    # 這些symbol反覆被選中、反覆執行upsert(全部是UPDATE不是INSERT，
    # 這也是為什麼上一輪log顯示「個別寫入成功2195筆」卻完全沒有新增
    # symbol覆蓋率的真正原因——2195筆全部是重複覆寫已存在的舊資料)。
    # 改用range()分頁抓取全部符合條件的紀錄，確保_already_done集合
    # 完整、不受1000筆上限影響。
    try:
        _already_done = set()
        _page_size = 1000
        _offset = 0
        while True:
            _page_res = (sb.table("mops_financial_snapshot")
                        .select("symbol,year_roc").lt("year_roc", 113)
                        .range(_offset, _offset + _page_size - 1).execute())
            _page_rows = _page_res.data or []
            _already_done.update(r["symbol"] for r in _page_rows)
            if len(_page_rows) < _page_size:
                break
            _offset += _page_size
    except Exception as e:
        print(f"[資產負債表backfill] 查詢既有回補進度失敗：{type(e).__name__}: {e}")
        _already_done = set()

    try:
        _all_symbols_res = (sb.table("mops_financial_snapshot")
                            .select("symbol").eq("year_roc", 115).eq("season", 2).execute())
        _all_symbols = sorted({r["symbol"] for r in (_all_symbols_res.data or [])})
    except Exception as e:
        print(f"[資產負債表backfill] 查詢股票清單失敗：{type(e).__name__}: {e}")
        return

    _att_key = "mops_backfill_attempted_bs"
    _attempted = _load_backfill_attempted(sb, _att_key)
    _targets, _need_total = _backfill_pick_targets(_all_symbols, _already_done, set(_attempted), _batch_size)
    print(f"[資產負債表backfill] 全部{len(_all_symbols)}檔，已回補{len(_already_done)}檔，"
          f"已嘗試（含無早期資料）{len(_attempted)}檔，還缺{_need_total}檔。")
    if not _targets:
        print("[資產負債表backfill] 全部都已回補或嘗試過，本次不用補。")
        return

    print(f"[資產負債表backfill] 這次補{len(_targets)}檔"
          f"（還剩{max(0, _need_total - len(_targets))}檔留給下次）。")
    _today_s = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")

    _ok, _empty, _fail = 0, 0, 0
    _write_ok, _write_fail = 0, 0
    _sample_errors = []
    for sym in _targets:
        try:
            records = fetch_finmind_balance_sheet_history(sym, "2011-01-01", "2024-03-30")
        except Exception as e:
            print(f"[資產負債表backfill] {sym} 請求失敗：{type(e).__name__}: {e}")
            _fail += 1
            continue
        if not records:
            _empty += 1
            _attempted[sym] = _today_s          # 查無早期資料：不再重打
            continue
        _this_sym_had_success = False
        for rec in records:
            year_ad = rec['year_roc'] + 1911
            season_end_map = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}
            m, d = season_end_map[rec['season']]
            quarter_end = date(year_ad, m, d)
            _, disclosure_est = _mops_quarter_dates(rec['year_roc'], rec['season'])
            try:
                sb.table("mops_financial_snapshot").upsert({
                    "symbol": sym, "year_roc": rec['year_roc'], "season": rec['season'],
                    "quarter_end_date": quarter_end.isoformat(),
                    "disclosure_date_est": disclosure_est.isoformat(),
                    "total_assets": rec['total_assets'], "total_liabilities": rec['total_liabilities'],
                    "current_assets": rec['current_assets'], "current_liabilities": rec['current_liabilities'],
                    "equity_total": rec['equity_total'], "debt_ratio": rec['debt_ratio'],
                    "market": "sii",
                }, on_conflict="symbol,year_roc,season").execute()
                _write_ok += 1
                _this_sym_had_success = True
            except Exception as e:
                _write_fail += 1
                _err_msg = f"{sym} {rec['year_roc']}Q{rec['season']} 寫入失敗：{type(e).__name__}: {e}"
                print(f"[資產負債表backfill] {_err_msg}")
                if len(_sample_errors) < 5:
                    _sample_errors.append(_err_msg)
        # 【R98續45修復，總指揮官反映連續3次卡在同一批50檔不動】原本這裡
        # 不論實際寫入有沒有成功都會_ok+=1，只要fetch有拿到records就算
        # 成功——這是計數邏輯的真bug，改成只有「這支股票至少有一筆真的
        # 寫入成功」才算_ok，否則歸類進_fail，這樣_already_done下次才會
        # 正確反映「這支股票其實還沒真的處理成功」，不會誤判已完成。
        if _this_sym_had_success:
            _ok += 1
            _attempted[sym] = _today_s
        else:
            _fail += 1
    try:
        set_config(sb, _att_key, json.dumps(_attempted, ensure_ascii=False))
    except Exception as _e_att:  # noqa: BLE001
        print(f"[資產負債表backfill] 寫入已嘗試清單失敗：{type(_e_att).__name__}")
    print(f"[資產負債表backfill] 個別寫入統計：成功{_write_ok}筆、失敗{_write_fail}筆"
          + (f"｜錯誤範例：{'; '.join(_sample_errors)}" if _sample_errors else ""))

    print(f"[資產負債表backfill] 完成：成功{_ok}檔、無歷史資料{_empty}檔、失敗{_fail}檔。")
    try:
        sb.table("system_run_log").insert({
            "run_date": datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d'),
            "stage": "mops_balance_sheet_backfill",
            "picked_count": _ok, "executed_count": len(_targets),
            "gate_status": _backfill_gate_status(_ok, _empty, _fail),
            "note": f"回補113年以前資產負債表，這次{len(_targets)}檔，成功{_ok}/"
                   f"無歷史{_empty}/失敗{_fail}，個別寫入成功{_write_ok}筆/失敗{_write_fail}筆，"
                   f"還剩{max(0, _need_total - len(_targets))}檔"
                   + (f"｜錯誤範例：{'; '.join(_sample_errors[:2])}" if _sample_errors else ""),
        }).execute()
    except Exception:
        pass


def stage_mops_income_statement_backfill(sb):
    """
    【R98續52新增，總指揮官指示：損益表回補跟資產負債表一樣改用FinMind
    自動化，不用總指揮官手動抓245個檔案(45季×5-6個產業別CSV)】跟
    stage_mops_balance_sheet_backfill()完全同一套「斷點續傳＋每次限量」
    設計，唯一差別是判斷「已回補」的依據改成revenue is not null(損益表
    的核心欄位)，資產負債表用total_assets判斷，兩者互不影響、可以同時
    背景運作(cron已排在不同時間點，見system_scheduler.yml)。

    時間範圍跟資產負債表對齊，同樣抓2011-01-01到2024-03-30(113年以前)，
    確保兩張表的歷史涵蓋範圍一致，不會出現「資產負債表有101Q4但損益表
    沒有」這種季度對不齊的情況。
    """
    _batch_size = int(os.environ.get("BACKFILL_IS_BATCH_SIZE") or "50")

    # 【R98續46教訓，這裡直接套用避免重蹈覆轍】用range()分頁抓取全部
    # 符合條件的紀錄，不能只執行一次.execute()就假設拿到全部資料——
    # revenue is not null的紀錄數量之後也可能超過Supabase單次查詢
    # 預設1000筆上限。
    try:
        _already_done = set()
        _page_size = 1000
        _offset = 0
        while True:
            _page_res = (sb.table("mops_financial_snapshot")
                        .select("symbol,year_roc").lt("year_roc", 113)
                        .not_.is_("revenue", "null")
                        .range(_offset, _offset + _page_size - 1).execute())
            _page_rows = _page_res.data or []
            _already_done.update(r["symbol"] for r in _page_rows)
            if len(_page_rows) < _page_size:
                break
            _offset += _page_size
    except Exception as e:
        print(f"[損益表backfill] 查詢既有回補進度失敗：{type(e).__name__}: {e}")
        _already_done = set()

    try:
        _all_symbols_res = (sb.table("mops_financial_snapshot")
                            .select("symbol").eq("year_roc", 115).eq("season", 2).execute())
        _all_symbols = sorted({r["symbol"] for r in (_all_symbols_res.data or [])})
    except Exception as e:
        print(f"[損益表backfill] 查詢股票清單失敗：{type(e).__name__}: {e}")
        return

    _att_key = "mops_backfill_attempted_is"
    _attempted = _load_backfill_attempted(sb, _att_key)
    _targets, _need_total = _backfill_pick_targets(_all_symbols, _already_done, set(_attempted), _batch_size)
    print(f"[損益表backfill] 全部{len(_all_symbols)}檔，已回補{len(_already_done)}檔，"
          f"已嘗試（含無營收欄位／無早期資料，例如金融業）{len(_attempted)}檔，還缺{_need_total}檔。")
    if not _targets:
        print("[損益表backfill] 全部都已回補或嘗試過，本次不用補。")
        return

    print(f"[損益表backfill] 這次補{len(_targets)}檔"
          f"（還剩{max(0, _need_total - len(_targets))}檔留給下次）。")
    _today_s = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")

    _ok, _empty, _fail = 0, 0, 0
    _write_ok, _write_fail = 0, 0
    _sample_errors = []
    for sym in _targets:
        try:
            records = fetch_finmind_income_statement_history(sym, "2011-01-01", "2024-03-30")
        except Exception as e:
            print(f"[損益表backfill] {sym} 請求失敗：{type(e).__name__}: {e}")
            _fail += 1
            continue
        if not records:
            _empty += 1
            _attempted[sym] = _today_s          # 查無早期資料：不再重打
            continue
        _this_sym_had_success = False
        for rec in records:
            year_ad = rec['year_roc'] + 1911
            season_end_map = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}
            m, d = season_end_map[rec['season']]
            quarter_end = date(year_ad, m, d)
            _, disclosure_est = _mops_quarter_dates(rec['year_roc'], rec['season'])
            try:
                sb.table("mops_financial_snapshot").upsert({
                    "symbol": sym, "year_roc": rec['year_roc'], "season": rec['season'],
                    "quarter_end_date": quarter_end.isoformat(),
                    "disclosure_date_est": disclosure_est.isoformat(),
                    "revenue": rec['revenue'], "gross_profit": rec['gross_profit'],
                    "operating_income": rec['operating_income'],
                    "net_income": rec['net_income'], "eps": rec['eps'],
                    "market": "sii",
                }, on_conflict="symbol,year_roc,season").execute()
                _write_ok += 1
                _this_sym_had_success = True
            except Exception as e:
                _write_fail += 1
                _err_msg = f"{sym} {rec['year_roc']}Q{rec['season']} 寫入失敗：{type(e).__name__}: {e}"
                print(f"[損益表backfill] {_err_msg}")
                if len(_sample_errors) < 5:
                    _sample_errors.append(_err_msg)
        if _this_sym_had_success:
            _ok += 1
            _attempted[sym] = _today_s          # 已寫入（金融業等沒有營收欄位者永遠不會變成『已回補』，靠這份清單避免每次重打）
        else:
            _fail += 1
    try:
        set_config(sb, _att_key, json.dumps(_attempted, ensure_ascii=False))
    except Exception as _e_att:  # noqa: BLE001
        print(f"[損益表backfill] 寫入已嘗試清單失敗：{type(_e_att).__name__}")
    print(f"[損益表backfill] 個別寫入統計：成功{_write_ok}筆、失敗{_write_fail}筆"
          + (f"｜錯誤範例：{'; '.join(_sample_errors)}" if _sample_errors else ""))

    print(f"[損益表backfill] 完成：成功{_ok}檔、無歷史資料{_empty}檔、失敗{_fail}檔。")
    try:
        sb.table("system_run_log").insert({
            "run_date": datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d'),
            "stage": "mops_income_statement_backfill",
            "picked_count": _ok, "executed_count": len(_targets),
            "gate_status": _backfill_gate_status(_ok, _empty, _fail),
            "note": f"回補113年以前損益表，這次{len(_targets)}檔，成功{_ok}/"
                   f"無歷史{_empty}/失敗{_fail}，個別寫入成功{_write_ok}筆/失敗{_write_fail}筆，"
                   f"還剩{max(0, _need_total - len(_targets))}檔"
                   + (f"｜錯誤範例：{'; '.join(_sample_errors[:2])}" if _sample_errors else ""),
        }).execute()
    except Exception:
        pass


def stage_backfill_shares_outstanding(sb):
    """
    【R97續14新增，見對話紀錄「smart_money_scan全市場1078檔股本快取風暴」】
    stock_shares_outstanding快取表剛上線時，全市場1078檔幾乎都是空的，
    smart_money_scan/build_intraday_pool這種常態掃描一遇到還沒快取過的
    symbol就要重打FinMind，量一大就連續撞額度上限，拖慢執行時間，而且
    新加的「失敗退避」(SHARES_ATTEMPT_BACKOFF_DAYS)只是讓同一批symbol不
    會每天重打，並不會真的幫忙把快取補齊。

    這支獨立的批次補齊階段，用跟「補跑今日券商分點」同一套「斷點續傳＋
    每次限量」設計：只抓「還沒快取成功」的symbol，一次最多抓
    BACKFILL_BATCH_SIZE(可用環境變數BACKFILL_SHARES_BATCH_SIZE覆蓋，
    預設150檔)，抓完就停，不追求一次跑完全市場——手動多按幾次
    workflow_dispatch（或之後排一個離峰時段的cron）,幾天內就能把整個
    快取表補齊，之後smart_money_scan/build_intraday_pool命中率就會接近
    100%，不會再重演這次的rate_limited連環撞。

    呼叫fetch_shares_outstanding時帶ignore_backoff=True——這個階段的
    目的正是要「強制重試」那些被退避機制擋住的symbol，跟其他stage的
    「不要浪費額度重打已知失敗」邏輯剛好相反。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    _info_rows = fetch_taiwan_stock_info_raw()
    listed_codes = fetch_listed_only_codes(_info_rows)
    pool, _raw_count = get_scan_pool(sb, listed_codes)
    if not pool:
        print("[股本backfill] 掃描池為空，本次不執行。")
        return

    # 找出已經有「有效快取」的symbol（shares非空且在TTL內），不重複打
    try:
        _cached_res = sb.table("stock_shares_outstanding").select("symbol,shares,updated_at").execute()
        _cached_rows = _cached_res.data or []
    except Exception as e:
        print(f"[股本backfill] 查詢既有快取失敗：{type(e).__name__}: {e}")
        _cached_rows = []

    _fresh_cached = set()
    for r in _cached_rows:
        if not r.get("shares"):
            continue
        try:
            _updated_dt = datetime.fromisoformat(r["updated_at"].replace("Z", "+00:00"))
            _age_days = (datetime.now(timezone.utc) - _updated_dt).days
        except (ValueError, TypeError, KeyError, AttributeError):
            _age_days = 9999
        if _age_days <= SHARES_CACHE_TTL_DAYS:
            _fresh_cached.add(r["symbol"])

    _need_backfill = [c for c in pool if c not in _fresh_cached]
    print(f"[股本backfill] 掃描池{len(pool)}檔，已有效快取{len(_fresh_cached & set(pool))}檔，"
          f"還缺{len(_need_backfill)}檔。")
    if not _need_backfill:
        print("[股本backfill] 全部都在有效快取內，本次不用補。")
        return

    _batch_size = int(os.environ.get("BACKFILL_SHARES_BATCH_SIZE") or "150")
    _targets = _need_backfill[:_batch_size]
    print(f"[股本backfill] 這次補{len(_targets)}檔（還剩{max(0, len(_need_backfill) - len(_targets))}檔"
          f"留給下次繼續補）。")

    ok_count, fail_count = 0, 0
    for i, sym in enumerate(_targets):
        shares = fetch_shares_outstanding(sym, sb=sb, ignore_backoff=True)
        if shares:
            ok_count += 1
        else:
            fail_count += 1
        if (i + 1) % 20 == 0:
            print(f"[股本backfill] 進度 {i + 1}/{len(_targets)}（成功{ok_count}／失敗{fail_count}）")

    _remaining_after = max(0, len(_need_backfill) - len(_targets))
    print(f"[股本backfill] {run_date} 本批完成：成功{ok_count}檔／失敗{fail_count}檔"
          f"（FinMind本身沒有資料或撞額度，已記錄嘗試時間，{SHARES_ATTEMPT_BACKOFF_DAYS}天內"
          f"其他stage不會重打）。全市場還缺{_remaining_after}檔，"
          + ("已全部補齊。" if _remaining_after == 0 else "請再次手動觸發此stage繼續補。"))
    notify_telegram(f"📦 [{run_date}] 股本快取backfill：本批{len(_targets)}檔（成功{ok_count}／"
                    f"失敗{fail_count}），全市場還缺{_remaining_after}檔"
                    + ("（已補齊）" if _remaining_after == 0 else "，之後可再手動觸發繼續補。"))


# 【R97續16新增，總指揮官要求：測試資料要能自動判斷清理，不要每次都手動填
# 日期】以trade_date為主鍵維度的表，幾乎都是用(trade_date,symbol)
# upsert寫入——只要「真正的排程」之後有跑過同一個trade_date，測試資料
# 會被自動覆蓋掉，不需要清。真正會變成永久殘留垃圾的，只有「這個
# trade_date永遠不會再有真正排程跑過」的情況，最常見、也是唯一能100%
# 安全自動判斷的案例，就是「trade_date落在週六/週日」——台股週末絕對
# 不開盤，任何一筆週末trade_date的資料，不管哪張表，都保證是測試/手動
# 誤觸留下的，不可能是真實排程寫入的，可以放心自動刪除，零誤刪風險。
#
# 平日（週一~五）的trade_date沒辦法這樣安全判斷——因為測試通常也是用
# 「今天」的日期跑，跟真正排程用的是同一把日期，兩者在資料庫裡長得
# 一模一樣，沒有額外標記的話，自動判斷「這筆是測試還是正式」等於用猜的，
# 猜錯砍到正式資料的風險不可接受。這裡對平日資料採用「只回報、不自動
# 刪」的保守做法——把每個平日trade_date的筆數列出來，跟該表近期的
# 正常筆數區間比對，明顯異常（例如遠低於正常值，像是測試中斷留下的
# 半批資料）的才特別標記，交給總指揮官人工確認要不要清，不會自作主張砍。
_CLEANUP_TARGET_TABLES = [
    "smart_money_candidates", "route2_watchlist", "twse_market_snapshot",
    "intraday_candidate_pool", "intraday_gate_results", "intraday_5min_bars",
]


def stage_db_maintenance(sb):
    """【2026-10-07】資料庫維護：①保留期限清理 ②容量報告（≥400MB 警告）③把休市日曆發布到 system_config 給 Worker 用。
    跟著 bundle_late 每個交易日跑一次；每月 1 日或容量偏高時推播報告。環境變數 DB_MAINT_DRY=1 只回報不刪。"""
    import db_maintenance as _dbm
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    dry = os.environ.get("DB_MAINT_DRY", "").strip() in ("1", "true", "yes")
    results = _dbm.run_retention(sb, dry_run=dry)
    rep = _dbm.size_report(sb)
    text, level = _dbm.build_report(rep, results)
    # 【2026-10-21】official_open_data 分級保留期：先封存到 Storage 私有桶、驗證一致才刪（od_retention.py）
    try:
        import od_retention as _odr
        _od_txt = _odr.summarize(_odr.run(sb, dry_run=dry))
        if _od_txt:
            text += "\n🗄️ official_open_data " + _od_txt
    except Exception as e:  # noqa: BLE001
        text += f"\n⚠️ official_open_data 保留期失敗：{type(e).__name__}"
    print(f"[DB維護] level={level}\n{text}")

    # 休市日曆發布（Worker 的 MARKET_CLOSED 只內建 2026，2027 起改讀這裡）
    pub_note = ""
    try:
        _dates, _src = set(), {}
        for _y in (datetime.now(TAIPEI_TZ).year, datetime.now(TAIPEI_TZ).year + 1):
            _c = _tw_closed_dates(_y)
            _src[_y] = _TW_CLOSED_SOURCE.get(_y, "?")
            _dates |= set(_c)
        if any(v == "api" for v in _src.values()):
            set_config(sb, "tw_market_closed_dates", json.dumps(
                {"asof": run_date, "src": _src, "dates": sorted(_dates)}, ensure_ascii=False))
            pub_note = f"｜休市日曆已發布（{len(_dates)} 天）"
    except Exception as e:
        pub_note = f"｜休市日曆發布失敗：{type(e).__name__}"

    if not dry and (level != "ok" or datetime.now(TAIPEI_TZ).day == 1):
        head = {"ok": "📊", "warn": "⚠️", "critical": "🚨"}[level]
        notify_telegram(f"{head} [{run_date}] 資料庫容量報告\n{text}"
                        + ("\n（已接近免費方案上限，請清理或升級；超過 500MB 會變唯讀、所有寫入失敗）" if level != "ok" else ""))
    try:
        _log_stage_run(sb, "db_maintenance", run_date, len([r for r in results if r.get("days_cleaned")]), len(results),
                       "error" if level == "critical" else "normal", (text.replace("\n", "｜") + pub_note)[:480])
    except Exception as e:
        print(f"[DB維護] 寫入 system_run_log 失敗：{e}")


def stage_strategy_monitor(sb):
    """【2026-10-07 F5】實盤 vs 回測偏離監控：模擬倉（swing_bt）已平倉的勝率（Wilson 95% 區間）對照 5 年回測參考表。
    結果存 system_config.strategy_monitor_v1（網站「策略回測」頁讀它）；出現『新的』顯著偏離、或每週五才推播（避免天天洗版）。"""
    import strategy_monitor as _sm
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")

    def _j(k):
        v = get_config(sb, k, "")
        try:
            return v if isinstance(v, dict) else (json.loads(v) if isinstance(v, str) and v.strip() else {})
        except Exception:  # noqa: BLE001
            return {}
    rows, off = [], 0
    while True:
        part = (sb.table("system_portfolio").select("strategy_tag,symbol,realized_roi").eq("trade_type", "swing_bt")
                .eq("status", "closed").range(off, off + 999).execute().data) or []
        rows += part
        if len(part) < 1000:
            break
        off += 1000
    ref = _j("regime_policy_ref_v1")
    smap = (_j("sector_map_v1") or {}).get("map") or {}
    res = _sm.evaluate(rows, ref, smap)
    prev = (_j("strategy_monitor_v1") or {}).get("results")
    set_config(sb, "strategy_monitor_v1", json.dumps({"asof": run_date, "n_closed": len(rows), "results": res}, ensure_ascii=False))
    new_bad = _sm.status_changes(prev, res)
    friday = datetime.now(TAIPEI_TZ).weekday() == 4
    print(f"[strategy_monitor] 已平倉 {len(rows)} 筆｜評估 {len(res)} 組｜新偏離 {len(new_bad)}")      # 日誌公開：只印數量
    if res and (new_bad or (friday and any(r["status"] != "樣本不足" for r in res))):
        notify_telegram(_sm.build_text(res, run_date))
    # 【F9 精簡版】回測參考表超過 90 天沒更新 → 提醒（最多每 14 天一次）；不自動重跑、不自動覆蓋參考表
    try:
        _last = (_j("ref_age_reminder_v1") or {}).get("last")
        _msg = _sm.ref_age_reminder(ref, run_date, last_reminded=_last)
        if _msg:
            notify_telegram(_msg)
            set_config(sb, "ref_age_reminder_v1", json.dumps({"last": run_date}))
            print("[strategy_monitor] 已推播回測參考表過期提醒")
    except Exception as e:  # noqa: BLE001
        print(f"[strategy_monitor] 參考表過期檢查失敗：{type(e).__name__}")
    try:
        _log_stage_run(sb, "strategy_monitor", run_date, len(res), len(rows), "normal", f"已平倉{len(rows)}筆 評估{len(res)}組 新偏離{len(new_bad)}")
    except Exception as e:  # noqa: BLE001
        print(f"[strategy_monitor] 寫入 system_run_log 失敗：{type(e).__name__}")


def _tg_send_ok(msg):
    """送一則（自動切段）並回傳是否全部成功（早盤情報要依此決定有沒有『已發送』）。"""
    print(f"[Telegram] 準備發送 {len(msg)} 字")
    if not os.environ.get("TELEGRAM_BOT_TOKEN", "") or not os.environ.get("TELEGRAM_CHAT_ID", ""):
        print("⚠️ Telegram 推播已跳過：TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID 未設定")
        return False
    _tg_shadow(msg, "direct")
    try:
        ok, details = _tg_send_telegram(msg)
        if not ok:
            print(f"❌ Telegram 推播失敗：{[d for d in details if not d.get('ok')][:2]}")
        return bool(ok)
    except Exception as e:  # noqa: BLE001
        print(f"❌ Telegram 推播例外：{type(e).__name__}")
        return False


_NIM_RANK_KEY = "nim_model_rank_v1"


def _nim_rank_load():
    """讀歷史排行（system_config.nim_model_rank_v1）。讀不到／格式錯一律回 None（不影響開跑）。"""
    try:
        v = get_config(_PM_SB[0], _NIM_RANK_KEY, None) if _PM_SB[0] is not None else None
        if isinstance(v, str):
            v = json.loads(v)
        return v if isinstance(v, dict) and isinstance(v.get("models"), dict) else None
    except Exception:  # noqa: BLE001
        return None


def _nim_rank_save(prev):
    """把這次探測＋真任務結果併進排行並存回（最佳努力；失敗不影響主流程）。"""
    try:
        if _PM_SB[0] is None or not NVIDIA_API_KEY:
            return False
        probe = _wc._WORKING_NIM_CACHE.get(("probe", NVIDIA_API_KEY)) or {}
        merged = _wc.merge_nim_rank(prev, probe, dict(_wc.NIM_REAL_OUTCOMES), datetime.now(TAIPEI_TZ).isoformat(timespec="seconds"))
        return set_config(_PM_SB[0], _NIM_RANK_KEY, json.dumps(merged, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        return False


# 【2026-11-15】Gemini 金鑰／模型選擇與 AI 戰略推演單一模型串行鏈已搬進 warroom_core（網頁端共用），這裡只保留名稱。
from warroom_core import (  # noqa: E402
    _GEMINI_BASE, _GEMINI_MODEL_PREF, _gemini_keys, _gemini_model_cache, _gemini_list_note, _gemini_pick_note,
    _gemini_pick_model, STRATEGY_MODEL_ORDER, STRATEGY_TIMEOUT_S, STRATEGY_MAX_TOKENS, STRATEGY_NVIDIA_BASE,
    STRATEGY_DEEPSEEK_BASE, _strategy_one_call, build_strategy_llm_chain,
)


def _premarket_gemini(system_prompt, user_prompt, validate, errs):
    """依序用每一把 Gemini 金鑰試（第一把額度用完／失敗就換第二把）。每把先用設定模型，404 則改用該金鑰可見的模型。成功回 (True, 文字)，否則 (False, None)。"""
    for i, key in enumerate(_gemini_keys(), 1):
        model = _gemini_pick_model(key)
        ok, res = _wc.call_openai_compatible(_GEMINI_BASE, key, model, system_prompt, user_prompt, timeout=60, max_tokens=3500)
        if ok and (validate is None or validate(res)):
            return True, res
        errs.append(f"Gemini{i}({model}):" + str("內容未通過驗證" if ok else res)[:80])
    return False, None


def _premarket_call_ai(system_prompt, user_prompt, validate=None):
    """早盤情報的 AI 呼叫。順序（2026-10-09 調整）：
    ①NVIDIA NIM 第一輪——開跑前先探測（較接近真任務的探測）＋依歷史『真任務成績』排序，連續失敗的模型往後排
    ②Gemini（GEMINI_API_KEY → GOOGLE_API_KEY 依序）——NIM 第一輪失敗就立刻換，不再先等 NIM 第二輪的 90 秒
    ③NIM 第二輪（探測沒過但沒下架的次要模型）④DeepSeek（選用）。送出的只有官方公告原文與 ai_ok 的新聞標題。"""
    errs = []
    if NVIDIA_API_KEY:
        prev_rank = _nim_rank_load()
        models = _wc.working_nim_models(NVIDIA_API_KEY, limit=4, rank=prev_rank, realistic=True)
        ok, res = _wc.call_nim_validated(system_prompt, user_prompt, NVIDIA_API_KEY, models, validate or (lambda t: len(t) >= 20),
                                         timeout=60, max_tokens=3500)
        if ok:
            _nim_rank_save(prev_rank)
            return True, res
        errs.append("NIM:" + str(res)[:100])
        _nim_rank_save(prev_rank)
        gok, gres = _premarket_gemini(system_prompt, user_prompt, validate, errs)
        if gok:
            return True, gres
        # 第二輪（2026-10-08）：第一輪全失敗時，改送『探測沒過但沒下架』的次要模型（思考型模型探測只給 20 tokens 會回空，真任務可能正常），
        # 逾時放寬到 90 秒；總時間仍在 05:45 前（第一輪最久約 75 秒）。
        try:
            _more = _wc.secondary_nim_models(NVIDIA_API_KEY, exclude=models, limit=4)
            if _more:
                ok2, res2 = _wc.call_nim_validated(system_prompt, user_prompt, NVIDIA_API_KEY, _more,
                                                   validate or (lambda t: len(t) >= 20), timeout=90, max_tokens=4500)
                _nim_rank_save(prev_rank)
                if ok2:
                    return True, res2
                errs.append("NIM第二輪:" + str(res2)[:80])
        except Exception as e:  # noqa: BLE001
            errs.append(f"NIM第二輪例外:{type(e).__name__}")
    else:
        gok, gres = _premarket_gemini(system_prompt, user_prompt, validate, errs)
        if gok:
            return True, gres
    ds = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
    if ds:
        ok, res = _wc.call_openai_compatible("https://api.deepseek.com", ds, (os.environ.get("DEEPSEEK_MODEL") or "deepseek-chat").strip(),
                                             system_prompt, user_prompt)
        if ok and (validate is None or validate(res)):
            return True, res
        ok, res = False, ("內容未通過驗證" if ok else res)
        errs.append("DeepSeek:" + str(res)[:80])
    return False, "；".join(errs) or "沒有任何 AI 金鑰"


def _premarket_deps():
    """早盤情報需要的外部依賴（premarket_stage 用依賴注入，方便測試）。"""
    from types import SimpleNamespace
    _ftoken = (os.environ.get("FINNHUB_TOKEN") or "").strip()
    return SimpleNamespace(
        now=lambda: datetime.now(TAIPEI_TZ),
        prev_trading_day=_prev_trading_day,
        clean_symbol=_clean_symbol,
        finnhub_quote=lambda sym: fetch_finnhub_quote(sym, _ftoken),
        fx_quote=lambda b, q: _wc.fetch_yf_forex_quote(b, q),
        call_ai=_premarket_call_ai,
        send=_tg_send_ok,
        get_config=lambda k, d: get_config(_PM_SB[0], k, d),
        sleep=time.sleep,
    )


_PM_SB = [None]


def _premarket_dry_report(sb, run_id, out):
    """dry-run：結果只寫進私有表 ui_selftest_reports（Actions 日誌是公開的，不印內容）。"""
    try:
        sb.table("ui_selftest_reports").insert({"run_id": run_id, "summary": f"{run_id} {out.get('status')}",
                                                "report": {k: v for k, v in out.items()}}).execute()
        print(f"[{run_id}] dry-run 結果已寫入 ui_selftest_reports（不在公開日誌輸出內容）")
    except Exception as e:  # noqa: BLE001
        print(f"[{run_id}] 寫入 dry-run 報告失敗：{type(e).__name__}")


def _twse_openapi_get(url):
    """證交所 OpenAPI GET → list。非 200 丟例外，不重試。"""
    import requests as _rq
    import twse_openapi as _to
    r = _rq.get(url, headers={"Accept": "application/json"}, timeout=45)
    r.raise_for_status()
    return _to.loads_lenient(r.text)


def _listed_population(date_iso, day_rows):
    """當日上市母體：日成交資料是該日就用它（含明確無成交者），否則公司基本資料＋終止上市清單；都取不到回 None。"""
    import close_backfill as _cb
    pop = _cb.population_from_day_rows(day_rows, date_iso)
    if pop:
        return pop
    try:
        return _cb.population_from_company(_twse_openapi_get(_cb.COMPANY_URL), _twse_openapi_get(_cb.DELIST_URL), date_iso)
    except Exception as e:  # noqa: BLE001
        print(f"[上市母體] 取得失敗：{type(e).__name__}")
        return None


def _log_snapshot_price_sync(sb, run_date, n_snap, state):
    """【R74】22:00 選股同步的紀錄：完整率與 close_backfill.coverage 同一口徑（分母＝當日上市母體），
    不用本次來源回應的代號聯集。母體取不到＝unknown，不算成功。state＝LAST_SNAPSHOT_PRICE（只用來標示來源狀態）。"""
    src = (state or {}).get("status", "none")
    try:
        import close_backfill as _cb
        try:
            day_rows = _twse_openapi_get("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")
        except Exception:  # noqa: BLE001
            day_rows = None
        cov = _cb.coverage(sb, run_date, population=_listed_population(run_date, day_rows))
    except Exception as e:  # noqa: BLE001
        print(f"[快照完整率] 無法判斷：{type(e).__name__}")
        cov = {"ok": None, "total": None, "priced": 0}
    if cov["ok"] is None:
        status, gate, body = "unknown", "warning", f"有值 {cov['priced']} 檔、上市母體取不到"
    else:
        status = "ok" if cov["ok"] else ("partial" if cov["priced"] else "pending")
        gate = "normal" if cov["ok"] else "pending"
        body = f"{cov['priced']}/{cov['total']} 檔"
    _log_stage_run(sb, "snapshot_price_sync", run_date, cov["priced"], n_snap, gate,
                   f"{run_date} 價量狀態={status} {body}（本次來源={src}）")


def _check_snapshot_price(sb, res, tag="", alert=False, day_rows=None):
    """【R71】確認「前一個交易日」的收盤價真的到齊，留 system_run_log；alert=True（當天最後一次重試）仍缺才推播。
    【R73】分母用當日上市母體；取不到母體記「未知」（warning），不算成功。只讀快照、只寫執行紀錄；失敗不影響主流程。"""
    try:
        import close_backfill as _cb
        now = datetime.now(TAIPEI_TZ)
        prev = _prev_trading_day(now.date())
        if not prev:
            return None
        d = prev.strftime("%Y-%m-%d")
        cov = _cb.coverage(sb, d, population=_listed_population(d, day_rows))
        if cov["total"] is None:
            body = f"{d} 收盤價有值 {cov['priced']} 檔，上市母體取不到、覆蓋率未知"
        else:
            body = f"{d} 收盤價 {cov['priced']}/{cov['total']} 檔（上市母體扣除無成交 {cov['no_trade']} 檔）"
        absent = f"，缺列 {res['rows_absent']} 檔" if res.get("rows_absent") else ""
        note = f"{body}；回補{tag}={res.get('status')}{absent}（來源日期 {res.get('date', '-')}）"
        _log_stage_run(sb, "close_backfill", now.strftime("%Y-%m-%d"), cov["priced"], res.get("written") or 0,
                       "normal" if cov["ok"] else "warning", note)
        if alert and not cov["ok"]:
            head = "無法確認前一交易日收盤價是否到齊" if cov["ok"] is None else "前一交易日收盤價未到齊"
            notify_telegram(f"⚠️ {head}：{note}。需要前一日收盤價的項目今天可能改用更早的資料，請留意。")
        return cov
    except Exception as e:  # noqa: BLE001
        print(f"[收盤價到齊檢查{tag}] 失敗（不影響主流程）：{type(e).__name__}")
        return None


def run_close_backfill(sb, tag="", alert=False):
    """【2026-10-14】收盤價回補（見 close_backfill.py）。證交所 OpenAPI 只有最新交易日，22:00 選股同步時常常還沒更新，
    所以在多個時點（早盤、選股前）補寫「最新資料日」缺的收盤價。任何失敗只記一行，不影響主流程。"""
    got = {}
    try:
        import close_backfill as _cb

        def _fetch():
            got["rows"] = _twse_openapi_get("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")
            return got["rows"]

        def _td(iso):
            return is_trading_day(datetime.strptime(iso, "%Y-%m-%d").replace(tzinfo=TAIPEI_TZ))

        res = _cb.backfill_latest(sb, _fetch, datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d"), _td)
        print(f"[收盤價回補{tag}] {res.get('status')} 日期={res.get('date', '-')} 寫入={res.get('written', 0)}"
              + (f" 原因={res.get('reason')}" if res.get("reason") else ""))
    except Exception as e:  # noqa: BLE001
        print(f"[收盤價回補{tag}] 失敗（不影響主流程）：{type(e).__name__}")
        res = {"status": "error"}
    _check_snapshot_price(sb, res, tag, alert, got.get("rows"))
    return res


def stage_premarket_brief(sb):
    """【2026-10-07】05:30 早盤情報：官方重大訊息＋新聞＋美股＋行事曆 → 規則分類 → AI 摘要 → Telegram＋網站。
    環境變數：PREMARKET_DRY=1 只試跑（不發送、不寫正式表，結果寫 ui_selftest_reports）；PREMARKET_FORCE=1 已發送過也重發。"""
    import premarket_stage as _pms
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    dry = os.environ.get("PREMARKET_DRY", "").strip() in ("1", "true", "yes")
    force = os.environ.get("PREMARKET_FORCE", "").strip() in ("1", "true", "yes")
    _PM_SB[0] = sb
    if not dry:
        run_close_backfill(sb, "-早盤")
    out = _pms.run_brief(sb, _premarket_deps(), force=force, dry=dry, wait_until=None if dry else _pms.SEND_WAIT_UNTIL)
    if dry and NVIDIA_API_KEY:     # 試跑順便回報 NIM 各模型探測結果（working_nim_models 已探測過，直接取快取；結果只寫私有表）
        try:
            out["ai_probe"] = _wc._WORKING_NIM_CACHE.get(("probe", NVIDIA_API_KEY)) or "（本次未探測）"
        except Exception as _pe:  # noqa: BLE001
            out["ai_probe"] = f"探測失敗：{type(_pe).__name__}"
        out["ai_invalid"] = dict(_wc.LAST_NIM_INVALID)     # 有回字但沒通過驗證的模型輸出（長度／結束原因／頭尾 200 字；只寫私有表）
    print(f"[早盤情報] status={out.get('status')} 個股={out.get('n_picks')} 事件={out.get('n_events')} 新聞={out.get('n_news')} 訊息={out.get('n_msgs')} AI={out.get('ai')}")
    if dry:
        _premarket_dry_report(sb, "premarket_dry", out)
        return
    if out.get("status") == "send_failed":
        notify_telegram(f"⚠️ [{run_date}] 早盤情報產生了但 Telegram 發送失敗，請到網站「📰 早盤情報」查看。")
    _log_stage_run(sb, "premarket_brief", run_date, out.get("n_picks") or 0, out.get("n_msgs") or 0,
                   "normal" if out.get("status") in ("sent", "already_sent") else "error",
                   f"status={out.get('status')} events={out.get('n_events')} news={out.get('n_news')} stale={out.get('stale')} ai={out.get('ai')}")


def stage_premarket_supplement(sb):
    """【2026-10-07】08:00 早盤補充：05:30 之後新增的重大事件／新聞＋今日法說會／除權息＋持倉提醒。一定會推一則。"""
    import premarket_stage as _pms
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    dry = os.environ.get("PREMARKET_DRY", "").strip() in ("1", "true", "yes")
    _PM_SB[0] = sb
    if not dry:
        run_close_backfill(sb, "-早盤補充", alert=True)   # 【R71】05:30 來源可能還沒更新（例：2026-12-17、10/29），開盤前再補一次；仍缺就推播
    out = _pms.run_supplement(sb, _premarket_deps(), dry=dry)
    print(f"[早盤補充] status={out.get('status')} 新增事件={out.get('n_new_events')} 個股={out.get('n_picks')} 新新聞={out.get('n_fresh_news')}")
    if dry:
        _premarket_dry_report(sb, "premarket_supplement_dry", out)
        return
    _log_stage_run(sb, "premarket_supplement", run_date, out.get("n_picks") or 0, 1,
                   "normal" if out.get("status") == "sent" else "error", f"status={out.get('status')} new_events={out.get('n_new_events')}")


def stage_news_collect(sb):
    """【2026-10-07】收新聞標題（RSS，只存標題＋連結＋代號）。併在 bundle_evening／bundle_late 內，不另開 job。"""
    import premarket_stage as _pms
    _PM_SB[0] = sb
    n = _pms.run_news_collect(sb, _premarket_deps())
    _log_stage_run(sb, "news_collect", datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d"), n, n, "normal", f"寫入 {n} 筆")


def stage_cleanup_test_residue(sb):
    """
    自動清理測試殘留資料——見上方模組註解說明「為什麼週末可以自動刪、
    平日只能回報」的完整理由。可安全排進每天/每週固定跑一次，或隨時
    手動觸發。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    _lookback_days = int(os.environ.get("CLEANUP_LOOKBACK_DAYS") or "10")
    _today = datetime.now(TAIPEI_TZ).date()
    _check_dates = [(_today - timedelta(days=d)) for d in range(_lookback_days)]
    _weekend_dates = [d.strftime("%Y-%m-%d") for d in _check_dates if d.weekday() >= 5]  # 5=六,6=日
    _weekday_dates = [d.strftime("%Y-%m-%d") for d in _check_dates if d.weekday() < 5]

    print(f"[自動清理] 檢查範圍：近{_lookback_days}天，其中週末{len(_weekend_dates)}天"
          f"（{_weekend_dates}）會自動刪除、平日{len(_weekday_dates)}天只回報。")

    _deleted_summary = []
    if _weekend_dates:
        for table in _CLEANUP_TARGET_TABLES:
            try:
                _sel_col = "id" if table not in ("twse_market_snapshot", "intraday_5min_bars") else "symbol"
                _res = sb.table(table).select(_sel_col).in_("trade_date", _weekend_dates).execute()
                _n = len(_res.data or [])
                if _n > 0:
                    sb.table(table).delete().in_("trade_date", _weekend_dates).execute()
                    _deleted_summary.append(f"{table}:{_n}筆")
                    print(f"[自動清理] {table} 刪除週末殘留 {_n} 筆（trade_date在{_weekend_dates}）。")
            except Exception as e:
                print(f"[自動清理] {table} 清理失敗（跳過，不影響其他表）：{type(e).__name__}: {e}")

    _flagged = []
    _flag_rows = []   # 【R97續17新增】寫進cleanup_flags表，供網頁版UI讀取+一鍵刪除
    if _weekday_dates:
        for table in _CLEANUP_TARGET_TABLES:
            try:
                _counts = {}
                for d in _weekday_dates:
                    _sel_col = "id" if table not in ("twse_market_snapshot", "intraday_5min_bars") else "symbol"
                    _r = sb.table(table).select(_sel_col).eq("trade_date", d).execute()
                    _counts[d] = len(_r.data or [])
                _nonzero = [v for v in _counts.values() if v > 0]
                if len(_nonzero) >= 3:
                    _median = sorted(_nonzero)[len(_nonzero) // 2]
                    for d, n in _counts.items():
                        # 明顯偏低（不到中位數的20%，且中位數本身不能太小否則雜訊太大）
                        if 0 < n < _median * 0.2 and _median >= 10:
                            _reason = f"筆數{n}遠低於近期中位數{_median}，可能是中斷的測試殘留"
                            _flagged.append(f"{table}/{d}：{n}筆（近期中位數{_median}筆，"
                                           f"明顯偏低，可能是中斷的測試殘留，建議人工確認）")
                            _flag_rows.append({"table_name": table, "trade_date": d,
                                              "row_count": n, "median_count": _median,
                                              "reason": _reason, "status": "pending"})
            except Exception as e:
                print(f"[自動清理] {table} 平日筆數檢查失敗：{type(e).__name__}: {e}")

    # 【R97續17新增】寫進cleanup_flags表——用upsert，同一組(table_name,
    # trade_date)重複被標記只更新一次，不會每天疊加出重複列。
    if _flag_rows:
        try:
            sb.table("cleanup_flags").upsert(_flag_rows, on_conflict="table_name,trade_date").execute()
        except Exception as e:
            print(f"[自動清理] 寫入cleanup_flags失敗（不影響Telegram通知，只是網頁版看不到清單）："
                  f"{type(e).__name__}: {e}")

    _msg_lines = [f"🧹 [{run_date}] 自動清理測試殘留資料"]
    if _deleted_summary:
        _msg_lines.append(f"✅ 週末殘留已自動刪除：{', '.join(_deleted_summary)}")
    else:
        _msg_lines.append("✅ 近期沒有週末殘留資料需要清理。")
    if _flagged:
        _msg_lines.append(f"⚠️ 平日資料量異常偏低，建議人工確認（不會自動刪）：")
        _msg_lines.extend(f"　• {f}" for f in _flagged)
    else:
        _msg_lines.append("平日資料量都在正常範圍，沒有標記可疑項目。")
    _final_msg = "\n".join(_msg_lines)
    print(f"[自動清理] {_final_msg}")
    notify_telegram(_final_msg)
    # 【R98續125新增，總指揮官反映排程健康監控誤判「從未執行過」，追查
    # 後發現這支函式從來沒有寫過system_run_log——監控完全查不到執行
    # 紀錄，判定「漏跑」，觸發自動補救重跑，補跑後一樣不寫log，下次
    # 監控又判定漏跑，無限循環，這正是Telegram「自動清理測試殘留資料」
    # 訊息太頻繁的根因。補上這筆紀錄後，監控才查得到「這支排程其實有
    # 在跑」，不會再誤判。
    try:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "cleanup_test_residue",
            "picked_count": len(_weekday_dates) + len(_weekend_dates),
            "executed_count": len(_deleted_summary), "gate_status": "normal",
            "note": _final_msg[:500],
        }).execute()
    except Exception as e:
        print(f"[自動清理] 寫入system_run_log失敗（不影響清理本身，只是監控會誤判漏跑）：{e}")


# 【R97續21新增，總指揮官要求：脆弱性要有監控，不能等到很久之後才發現壞了】
# 這次法人籌碼濾網的bug就是活生生的教訓——twse_market_snapshot.f_buy這個
# 欄位長期全市場全部是0，卻因為判斷邏輯只看「這個表有沒有查到資料列」、
# 不檢查「值本身有沒有意義」，被誤判成正常，一路悄悄壞了好幾輪都沒被
# 發現。這裡建一個通用的規則清單+檢查框架，任何一張表、任何一個「應該
# 要有變化卻異常不變」的欄位都能加進來監控，不用每次都重新設計檢查邏輯。
#
# 規則格式：
#   table: 要查的表名
#   column: 要查的欄位名
#   date_column: 這張表的日期欄位名（不同表叫法不同：trade_date/date/
#                log_date...）
#   window_days: 檢查最近幾天
#   min_nonzero_ratio: 這個欄位「非零/非null」的筆數比例，低於這個門檻
#                       就判定異常（例如全部是0，比例=0，遠低於門檻）
#   description: 人類可讀的說明，出現在警示訊息裡
DATA_HEALTH_RULES = [
    # 【2026-10-15 老闆指示清除】原本監控 twse_market_snapshot.f_buy，但這欄位自 R97續20 起
    # 就已知沒填值、法人資料改讀 inst_holding，天天報同一則舊警示，故移除這條規則。
    {"table": "inst_holding", "column": "foreign_buy", "date_column": "date",
     "window_days": 3, "min_nonzero_ratio": 0.3,
     "description": "外資買賣超(inst_holding.foreign_buy)——法人籌碼濾網"
                    "真正倚賴的資料源，這張表若異常會直接讓主力偵測的"
                    "籌碼濾網重演續20那次失效"},
    {"table": "smart_money_candidates", "column": "inst_net_5d", "date_column": "trade_date",
     "window_days": 3, "min_nonzero_ratio": 0.2,
     "description": "主力偵測enrich欄位(smart_money_candidates.inst_net_5d)——"
                    "續20修復後應該要有真實非零值，持續監控避免又變回全0"},
    {"table": "stock_shares_outstanding", "column": "shares", "date_column": None,
     "window_days": None, "min_nonzero_ratio": 0.8,
     "description": "股本快取覆蓋率(stock_shares_outstanding.shares)——"
                    "全表(不分日期，這張表本來就是symbol為主鍵的累積快取)"
                    "覆蓋率若掉到80%以下，代表backfill機制可能故障"},
]


def run_data_health_checks(sb):
    """
    【R97續21新增】依照DATA_HEALTH_RULES逐條檢查，異常的寫進
    data_health_alerts表(upsert，同一條規則重複觸發只更新last_seen_at，
    不會每天疊加出重複警示)，並推播Telegram。正常的規則如果先前有過
    未解決的警示，這裡會自動標記resolved(代表已經恢復正常，不用人工
    確認)。

    這個函式刻意設計成「規則清單+檢查框架」分離——以後新增要監控的
    表/欄位，只要往DATA_HEALTH_RULES加一條規則，不用改這支函式本身。

    【R98續116修復，總指揮官反映「Telegram每次都會跳沒填值」】根因：
    原本只要規則「目前」判定異常就一定推播，沒有分辨「這是今天才發生
    的新異常」還是「昨天就已經通知過、今天還是同一個已知狀態」。像
    twse_market_snapshot.f_buy這種R97續20就已知、資料源頭本來就不會
    填值、已經改讀別的表當備援的狀況，等於每個交易日21:40都會重新
    收到同一則訊息，永遠不會停——這種「不需要採取任何行動、天天都
    一樣」的推播，只會讓總指揮官學會忽略Telegram，反而讓「安全網」
    這個設計初衷失效(萬一哪天真的有新異常混在裡面，也會被無視)。

    修法：查詢時多帶出目前資料庫裡「這條規則昨天收到的還是不是同一個
    pending狀態」，只有『從沒有pending紀錄、或先前已經resolved』轉成
    pending的，才算「新異常」，才會推播Telegram；已經連續pending中的
    只更新last_seen_at(網頁版「資料健康監控」面板還是看得到最新時間、
    不影響監控本身持續運作)，不再重複推播。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    _alerts = []
    _recovered = []
    _new_alerts_for_telegram = []   # 只有「新出現」的異常才會進來，用來組Telegram訊息

    # 一次查出目前所有規則裡「已經是pending狀態」的規則清單，用來判斷
    # 待會每條規則是「新異常」還是「昨天就已經在pending、今天還是」。
    _already_pending = set()
    try:
        _pending_res = (sb.table("data_health_alerts")
                        .select("rule_name,table_name,column_name")
                        .eq("status", "pending").execute())
        for r in (_pending_res.data or []):
            _already_pending.add((r["rule_name"], r["table_name"], r["column_name"]))
    except Exception as e:
        print(f"[資料健檢] 查詢既有pending狀態失敗（保守起見這輪異常一律當新異常推播）："
              f"{type(e).__name__}: {e}")

    for rule in DATA_HEALTH_RULES:
        table, column = rule["table"], rule["column"]
        try:
            if rule.get("date_column") and rule.get("window_days"):
                _cutoff = (datetime.now(TAIPEI_TZ)
                          - timedelta(days=rule["window_days"])).strftime("%Y-%m-%d")
                res = (sb.table(table).select(column)
                      .gte(rule["date_column"], _cutoff).execute())
            else:
                res = sb.table(table).select(column).execute()
            rows = res.data or []
            total = len(rows)
            if total == 0:
                # 查不到任何列——這本身可能是另一種問題(表是空的)，但不是
                # 這條規則要抓的「有資料但值異常」，交給cleanup_test_residue
                # 那類「筆數異常偏低」的檢查去處理，這裡不重複判斷。
                continue
            nonzero = sum(1 for r in rows if r.get(column) not in (None, 0, "0"))
            ratio = nonzero / total
            is_healthy = ratio >= rule["min_nonzero_ratio"]

            if not is_healthy:
                _detail = (f"{rule['description']}：近期{total}筆裡只有{nonzero}筆"
                          f"({ratio:.0%})非零，低於門檻{rule['min_nonzero_ratio']:.0%}")
                _rule_name = f"nonzero_ratio_{column}"
                _alerts.append({
                    "rule_name": _rule_name, "table_name": table,
                    "column_name": column, "severity": "warning", "detail": _detail,
                    "status": "pending", "last_seen_at": datetime.now(timezone.utc).isoformat(),
                })
                _is_new = (_rule_name, table, column) not in _already_pending
                print(f"[資料健檢] {'⚠️(新異常)' if _is_new else '（既有異常，僅更新時間戳不重複推播）'} {_detail}")
                if _is_new:
                    _new_alerts_for_telegram.append({"detail": _detail})
            else:
                _recovered.append((f"nonzero_ratio_{column}", table, column))
        except Exception as e:
            print(f"[資料健檢] {table}.{column} 檢查失敗（跳過，不影響其他規則）："
                  f"{type(e).__name__}: {e}")

    if _alerts:
        try:
            sb.table("data_health_alerts").upsert(
                _alerts, on_conflict="rule_name,table_name,column_name").execute()
        except Exception as e:
            print(f"[資料健檢] 寫入data_health_alerts失敗：{type(e).__name__}: {e}")

    # 恢復正常的規則，如果先前有pending警示，標記成resolved
    _recovered_alerts_for_telegram = []
    for rule_name, table, column in _recovered:
        try:
            if (rule_name, table, column) in _already_pending:
                _recovered_alerts_for_telegram.append(f"{table}.{column}")
            sb.table("data_health_alerts").update(
                {"status": "resolved", "resolved_at": datetime.now(timezone.utc).isoformat()}
            ).eq("rule_name", rule_name).eq("table_name", table).eq(
                "column_name", column).eq("status", "pending").execute()
        except Exception:
            pass   # 恢復標記失敗不影響主流程，下次健檢還會再試

    _msg_parts = []
    if _new_alerts_for_telegram:
        _msg_parts.append(
            f"🩺 [{run_date}] 資料健檢發現{len(_new_alerts_for_telegram)}項『新』異常，"
            f"詳見網頁版「資料健康監控」面板：\n" +
            "\n".join(f"　• {a['detail']}" for a in _new_alerts_for_telegram))
    if _recovered_alerts_for_telegram:
        _msg_parts.append(
            f"✅ [{run_date}] {len(_recovered_alerts_for_telegram)}項資料異常已恢復正常：" +
            "、".join(_recovered_alerts_for_telegram))
    if _msg_parts:
        notify_telegram("\n\n".join(_msg_parts))
    elif _alerts:
        print(f"[資料健檢] {run_date} 有{len(_alerts)}項既有異常仍未解決，"
              f"但不是新出現的，不重複推播Telegram（網頁版面板仍可查看最新狀態）。")
    else:
        print(f"[資料健檢] {run_date} 全部規則正常，沒有異常項目。")

    # 【R98續125新增，總指揮官反映排程健康監控誤判這支「從未執行過」】
    # 這支函式原本完全沒有寫system_run_log，監控查不到執行紀錄，
    # 誤判漏跑觸發自動補救——補跑後一樣不寫log，陷入無限重複補跑的
    # 循環。補上這筆紀錄，讓監控能正確辨識這支排程確實有在跑。
    try:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "data_health_check",
            "picked_count": len(DATA_HEALTH_RULES), "executed_count": len(_alerts),
            "gate_status": "error" if _new_alerts_for_telegram else "normal",
            "note": f"共{len(DATA_HEALTH_RULES)}條規則，{len(_alerts)}條目前不健康"
                   f"（其中{len(_new_alerts_for_telegram)}條是本次新出現）。",
        }).execute()
    except Exception as e:
        print(f"[資料健檢] 寫入system_run_log失敗（不影響健檢本身，只是監控會誤判漏跑）：{e}")


_SLIM_CARD_KEYS = ("signal_text", "reasons", "gain", "vol_ratio", "price", "score", "rev_yoy", "limit_up_close", "mkt_bull",
                   # 【2026-10-17】盤前主戰清單排序要用的欄位（做多主力標籤濃縮）
                   "value_score", "near_ma20_pct", "hi20_break", "f_buy", "t_buy", "k_val", "rev_mom",
                   "ma60_rising", "uptrend", "is_red", "kdj_str")


def _slim_card_snapshot(card):
    """【2026-10-07】把完整評分卡縮成摘要（見 overnight_scan 寫入處的說明）。非 dict 原樣回傳。"""
    if not isinstance(card, dict):
        return card
    return {k: card[k] for k in _SLIM_CARD_KEYS if k in card}


def stage_signal(sb):
    """22:00 選股：掃描 → 選多空候選 → 寫入 system_portfolio（status='pending'）。"""
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    # TaiwanStockInfo只抓一次，name_map跟上市清單都從同一份rows衍生。
    # 【R47】token輪替由_finmind_get()內部自動處理，呼叫端不用自己管理。
    _info_rows = fetch_taiwan_stock_info_raw()
    name_map = fetch_name_map(_info_rows)
    listed_codes = fetch_listed_only_codes(_info_rows)
    if not name_map:
        print("[名稱對照表] 本次抓取後 name_map 仍是空的——後面entries的名稱欄位會全部退回顯示代號。")

    pool, raw_count = get_scan_pool(sb, listed_codes)
    if not pool:
        notify_telegram(f"⚠️ [{run_date}] 選股階段：掃描池為空，無法選股")
        return
    # 【V160 Round39 新增】總指揮官希望知道「這次實際掃了幾檔」，不用再猜——
    # 之前排程的掃描池實際涵蓋範圍一直不透明(來自inst_holding，覆蓋率取決於
    # 同步狀況)，這裡明確記錄+推播讓每次選股完成的訊息都附帶這個數字。
    _excluded_otc = raw_count - len(pool)
    print(f"[掃描池] 上市過濾前 {raw_count} 檔 → 過濾後 {len(pool)} 檔"
          f"（排除上櫃/其他 {_excluded_otc} 檔）")

    # 【R97續5新增，見對話紀錄「FinMind限流根因排查」】每天選股開始前，
    # 先用TWSE官方三支批次端點(T86/MI_MARGN/BWIBBU_ALL)一次同步全市場
    # 快照進twse_market_snapshot表，下面for sym in pool逐檔評分時，
    # compute_full_signal_for會優先讀這張表，不再逐檔打FinMind。
    # 這裡失敗不中斷選股流程——sync_twse_market_snapshot內部任何一支
    # 端點失敗都只是該部分資料留空，不會讓整個同步報例外；就算三支全部
    # 失敗，下面的compute_full_signal_for一樣會照舊retry退回FinMind，
    # 只是那樣就沒有這次的效能優化了。
    run_close_backfill(sb, "-選股前")      # 【2026-10-14】先補前幾天缺的收盤價（OpenAPI 只有最新交易日）
    try:
        if is_trading_day(datetime.strptime(run_date, "%Y-%m-%d").replace(tzinfo=TAIPEI_TZ)):
            _n_snap = sync_twse_market_snapshot(sb, trade_date=run_date)
            # 【R71】價量沒到齊不算成功：留 pending，隔日 05:30／08:00 由 close_backfill 補
            _log_snapshot_price_sync(sb, run_date, _n_snap or 0, dict(_wc.LAST_SNAPSHOT_PRICE))
        else:      # 【2026-10-14】休市日（如 10/9 國慶補假）同步會把前一天的 PE／融資／營收標成休市日，造成假的一日
            print(f"[stage_signal] {run_date} 休市，不同步全市場快照")
    except Exception as e:
        print(f"[stage_signal] TWSE官方快照同步失敗，本次選股退回逐檔FinMind："
              f"{type(e).__name__}: {e}")

    # 【V160修復】排除已持有標的(同方向)，範圍要涵蓋holding跟pending兩種
    # 狀態，避免同一天跑兩次(手動測試+排程)對同一檔重複進場。
    try:
        held = (sb.table("system_portfolio").select("symbol,side,status")
                .in_("status", ["holding", "pending"]).execute().data) or []
    except Exception as e:
        print(f"[stage_signal-診斷] ⚠️ 查詢目前持倉失敗，將視為「目前沒有任何持倉」繼續選股："
              f"{type(e).__name__}: {e}——這可能導致對已持有的標的重複進場，若這次選股結果"
              f"出現本來就有的持股，請優先檢查這個原因。")
        held = []
    held_long = {h["symbol"] for h in held if h.get("side") == "long"}
    held_short = {h["symbol"] for h in held if h.get("side") == "short"}

    longs, shorts = [], []
    _price_blocked = []      # 【R76】行情過期、未採用的股票
    _cards_for_sector = {}   # 【2026-10-07】做空弱勢族群判斷用（代號→評分卡）
    _all_scores_for_route2 = []   # 【R97續11新增】路線2用，全市場每一檔的分數都留一份
    _v2_cands = []                # 【2026-10-07 治本】舊評分修復版候選（bt_nightly 的第四條規則）
    _factor_snapshot_rows = []   # 【R97續20新增】多因子權重可視化(深版)+回測工作台地基
    # 【2026-10-05】逐檔評分改為小量並行（SIGNAL_MAX_WORKERS，預設 6；設 1 = 舊的純序列）。
    # 這段是 signal 階段 25~38 分鐘的主因（每檔數次網路/資料庫往返）；並行不改任何判斷邏輯，只改執行順序。
    _sig_workers = int(os.environ.get("SIGNAL_MAX_WORKERS") or "6")
    _t_score = time.time()
    _scored = _parallel_map(lambda _s: compute_full_signal_for(_s, sb=sb), pool,
                            max_workers=_sig_workers, timeout=2400)
    _score_err = sum(1 for _, _, e in _scored if e is not None)
    if _score_err and _sig_workers > 1:
        # 並行下的暫時性失敗（連線被重置/限流）→ 失敗的那幾檔用序列補算一次，避免因並行而漏掉候選。
        _retry_idx = [i for i, (_, _, e) in enumerate(_scored) if e is not None]
        for _i in _retry_idx:
            _sym0 = _scored[_i][0]
            try:
                _scored[_i] = (_sym0, compute_full_signal_for(_sym0, sb=sb), None)
            except Exception as _e2:  # noqa: BLE001
                _scored[_i] = (_sym0, None, _e2)
        print(f"[stage_signal] 並行失敗{_score_err}檔已序列補算，仍失敗{sum(1 for _, _, e in _scored if e is not None)}檔")
        _score_err = sum(1 for _, _, e in _scored if e is not None)
    print(f"[stage_signal] 逐檔評分完成：{len(pool)}檔、並行{_sig_workers}、耗時{time.time() - _t_score:.0f}秒、"
          f"例外{_score_err}檔")
    for sym, sig, _score_exc in _scored:
        if _score_exc is not None:
            continue
        # 【R97】改用compute_full_signal_for（系統A，determine_signal），
        # 不再用compute_signal_for（系統B簡化版）——見開發歷程.md，理由：
        # 系統自動選股要跟總指揮官手動判斷用同一套評分基準，勝率比較才公平。
        #
        # 【重要，門檻同步調整】原本±3是配合系統B自己的分數範圍（實際只有
        # -3~+3）校準的，系統A分數範圍是±10、且已有自己校準過的分級
        # （classify_score()：≥6🔥偏多攻擊／≥2🟡觀察偏多／≤-6🔵偏空防守／
        # ≤-2⚠️轉弱謹慎）。這裡選擇比照「偏多攻擊/偏空防守」這個較嚴格的
        # 分級當自動進場門檻（±6，不是±2）——因為這裡是會實際寫入
        # system_portfolio、產生真實部位的選股邏輯，比對照網頁版看盤用的
        # 「觀察偏多」寬鬆門檻更保守，總指揮官如果覺得太嚴/太鬆，這兩個
        # 數字可以直接調，不用改其他任何地方。
        if not sig:
            continue
        # 【R76】行情不是最新：分數用的是舊價，連因子快照與族群強弱都不採用。
        if sig.get("price_stale") or sig.get("hist_gap"):
            _price_blocked.append(sig)
            continue
        _cards_for_sector[sym] = sig
        # 【R97續20新增】每一檔的因子明細都留一份，供多因子權重可視化
        # (深版)+回測工作台使用——這是compute_full_signal_for既有運算的
        # 副產品，不多花任何額外網路成本，只是多存一筆到factor_snapshot。
        _factor_snapshot_rows.append(_factor_row(run_date, sig))
        # 【R74】法人資料不足：分數缺了籌碼因子，不進路線2/做多/做空/舊評分候選。
        if sig.get("inst_missing"):
            continue
        # 【R97續11新增，路線2「波段」側資料來源】不管有沒有過±6門檻、
        # 不管有沒有已持有排除，全市場每一檔的分數都留一份——這是既有
        # 運算的副產品，不多花任何額外運算成本，只是多存一筆。
        _all_scores_for_route2.append({
            "trade_date": run_date, "symbol": sym, "score": sig["score"],
            "reasons": "、".join(sig.get("reasons", []))[:500],
        })
        if sig["score"] >= 6 and sym not in held_long:
            longs.append(sig)
        elif sig["score"] <= -6 and sym not in held_short:
            shorts.append(sig)
        # 【2026-10-07 治本】舊評分修復版候選：用『不扣追高懲罰』的分數 ≥6（兩種分數都先收，正式篩選在 bt_strategy.oldscore_signals）
        if sym not in held_long and max(sig["score"], sig.get("score_nochase", sig["score"])) >= 6:
            _v2_cands.append({"symbol": sym, "score": sig["score"], "score_nochase": sig.get("score_nochase", sig["score"]),
                              "price": sig.get("price"), "reasons": sig.get("reasons") or []})
    _inst_blocked = _split_inst_blocked([g for _, g, e in _scored if e is None and g])[1]
    if _inst_blocked:
        _inst_latest = max((g.get("inst_date") or "" for g in _inst_blocked), default="") or "無"
        _inst_msg = (f"⚠️ {run_date} 法人資料不足：{len(_inst_blocked)}/{len(pool)} 檔未列入今日訊號"
                     f"（這些檔案最新法人資料日 {_inst_latest}）。補齊 inst_holding 前，籌碼相關選股不會產生。")
        print(f"[stage_signal] {_inst_msg}")
        notify_telegram(_inst_msg)
    if _price_blocked:
        _price_msg = (f"⚠️ {run_date} 行情不是最新：{len(_price_blocked)}/{len(pool)} 檔未列入今日訊號"
                      f"（應有 {_expected_price_day()} 收盤；停牌、無成交或來源未更新）。")
        print(f"[stage_signal] {_price_msg}")
        notify_telegram(_price_msg)
    longs.sort(key=lambda x: x["score"], reverse=True)
    shorts.sort(key=lambda x: x["score"])
    # 【2026-10-07】舊評分做空加「弱勢族群」過濾（盤勢與硬性停損在 stage_tail_entry）：
    # 實盤 305 筆做空平均僅 +0.07%（ma_reclaim 平均 −2.9%）；只放空『族群中位數收盤<MA20 且弱於全市場』的股票。
    # 設定 bt_strategy_config 的 old_short_gate=false 可關閉；old_short_enabled=false 則完全不再新增舊做空。
    _short_gate_note = ""
    try:
        _bcfg = _bt_cfg(sb)
        if shorts and not _bcfg.get("old_short_enabled", True):
            _short_gate_note = f"舊做空已停用（old_short_enabled=false），略過 {len(shorts)} 檔"
            shorts = []
        elif shorts and _bcfg.get("old_short_gate", True):
            _sm_raw = get_config(sb, "sector_map_v1", "")
            _sm = _sm_raw if isinstance(_sm_raw, dict) else (json.loads(_sm_raw) if isinstance(_sm_raw, str) and _sm_raw.strip() else {})
            _sector_of = (_sm or {}).get("map") or {}
            _weak = _sg.weak_sector_set(_cards_for_sector, _sector_of)
            _n0 = len(shorts)
            shorts, _short_dropped = _sg.filter_short_candidates(shorts, _sector_of, _weak)
            _short_gate_note = (f"做空弱勢族群過濾：{_n0}→{len(shorts)}檔（弱勢族群 {len(_weak)} 個："
                                f"{'、'.join(sorted(_weak)[:8]) or '無'}）")
            print(f"[stage_signal] {_short_gate_note}")
    except Exception as e:
        print(f"[stage_signal] 做空弱勢族群過濾失敗，維持原做空候選（盤勢與停損仍在 tail_entry 把關）：{type(e).__name__}: {e}")
    # 【V160 Round39】Top5→Top10：加速樣本累積(每天最多20筆而非10筆)，也讓
    # R42回測校準時有低分股票的樣本可驗證「分數高低跟勝率有沒有關係」——
    # 只選最高分5檔永遠驗證不了這件事。
    longs, shorts = longs[:10], shorts[:10]
    _v2_cands.sort(key=lambda c: (-max(float(c.get("score_nochase") or 0), float(c.get("score") or 0)), c["symbol"]))
    _v2_cands = _v2_cands[:30]

    # 【2026-10-05 策略決策】舊規則做多(評分≥6)實盤勝率只有 19.8%（MA5/10 破線出場又砍掉所有波段），
    # 回測找到的新規則由 stage_bt_nightly 負責(trade_type='swing_bt')。舊做多預設不再新增部位；
    # 既有持倉照舊出場。要恢復：system_config.bt_strategy_config 設 {"old_long_enabled": true}。
    _old_long_on = False
    try:
        _old_long_on = bool(_bt_cfg(sb).get("old_long_enabled", False))
    except Exception as e:
        print(f"[stage_signal] 讀取 bt_strategy_config 失敗，舊做多維持停用：{type(e).__name__}: {e}")
    _old_long_suppressed = 0
    if not _old_long_on:
        _old_long_suppressed = len(longs)
        longs = []

    # 【R97新增，見開發歷程.md「事件驅動評分系統」章節】波段選股也接上
    # 同一套十大事件過濾——波段持有時間比當沖更久，曝險時間更長，這類
    # 事件的影響力只會更需要注意，不只當沖候選池要擋。命中否決類事件
    # (增資減資/募資計劃/經營權之爭併購/內部人買賣)直接從選股結果排除，
    # 標記類事件只加註在select_reason，不排除。
    try:
        _pick_codes = {c["symbol"] for c in longs + shorts} | {c["symbol"] for c in _v2_cands}
        _announcements_signal = fetch_twse_material_announcements()
        _event_map_signal = classify_material_announcements(
            _announcements_signal, tracked_symbols=_pick_codes, reference_date=run_date
        ) if _announcements_signal else {}
    except Exception as e:
        print(f"[stage_signal-事件過濾] 查詢重大訊息失敗（不影響選股結果，本次跳過事件過濾）：{e}")
        _event_map_signal = {}

    if _event_map_signal:
        _vetoed_signal = {code for code, ev in _event_map_signal.items() if ev["veto"]}
        if _vetoed_signal:
            print(f"[stage_signal-事件過濾] {len(_vetoed_signal)}檔因重大事件被排除：{sorted(_vetoed_signal)}")
            longs = [c for c in longs if c["symbol"] not in _vetoed_signal]
            shorts = [c for c in shorts if c["symbol"] not in _vetoed_signal]
            _v2_cands = [c for c in _v2_cands if c["symbol"] not in _vetoed_signal]

    # 【R97新增，見開發歷程.md「NVIDIA AI推演接進排程」章節】只對最終選股
    # 結果(longs+shorts，通常各≤10檔)呼叫AI推演，不是對整個掃描池呼叫。
    _ai_picks = ([dict(c, direction="long") for c in longs]
                + [dict(c, direction="short") for c in shorts])
    _ai_reports = run_ai_commentary_for_picks(_ai_picks, name_map=name_map)

    # 【V160 Round39修復】改用「各買1張+報酬率等權」取代金額平分制，修掉
    # 兩個真bug（做多做空各自拿完整預算變2倍；高價股1張爆預算）。
    def _mk_entries(cands, side):
        if not cands:
            return []
        out = []
        for c in cands:
            price = c["price"]
            shares = 1   # 各買1張，報酬率等權——不再有「預算」這個概念
            reason = (f"{'偏多攻擊' if side == 'long' else '偏空防守'}（評分{c['score']}）｜"
                      f"爆量比{c.get('vol_ratio', 0):.1f}｜漲跌{c.get('gain', 0):+.1f}%")
            _tag_events = _event_map_signal.get(c["symbol"], {}).get("tag") if _event_map_signal else None
            if _tag_events:
                reason += f"｜⚠️事件標記：{'；'.join(_tag_events)}"
            _ai_text = _ai_reports.get(c["symbol"])
            if _ai_text:
                reason += f"｜🤖AI推演：{_ai_text[:200]}..."   # select_reason欄位長度有限，只存摘要
            out.append({
                "symbol": c["symbol"],
                # 【V160 修復】用真實股票名稱，抓不到才退回代號（不編造）
                "name": name_map.get(c["symbol"]) or c["symbol"],
                "side": side,
                "entry_date": run_date, "entry_price": price, "shares": shares,
                "capital": round(shares * price * 1000, 0),   # 純顯示用，不做預算控管
                "def_line": c["def_line"], "take_profit": c["take_profit"],
                "status": "pending", "trigger_source": "scheduler",   # 待執行，等隔日開盤
                "select_reason": reason,
            })
        return out

    # 【V160 Round39-hotfix】name_map 已經在函式最上面跟上市清單一起算好了
    # （共用同一次 fetch_taiwan_stock_info_raw），這裡不再重複抓取/呼叫。
    entries = _mk_entries(longs, "long") + _mk_entries(shorts, "short")
    if entries:
        sb.table("system_portfolio").insert(entries).execute()

    # 【R97續11新增，路線2「波段」側資料寫入】不管有沒有過門檻，全市場
    # 每一檔的分數都寫進market_signal_snapshot，供隔天早上的路線2雙重
    # 確認掃描讀取。這裡失敗不影響選股主流程（entries已經寫完了），只是
    # 路線2那份追蹤資料這次會缺，不影響今天真正的選股/下單結果。
    if _all_scores_for_route2 and not is_trading_day(datetime.strptime(run_date, "%Y-%m-%d").replace(tzinfo=TAIPEI_TZ)):
        print("[stage_signal] 路線2快照略過：休市日不寫入（路線2讀的是最新一個交易日的快照）")
    elif _all_scores_for_route2 and len(_all_scores_for_route2) < 0.8 * len(pool):
        print(f"[stage_signal] 路線2快照略過：只評分到 {len(_all_scores_for_route2)}/{len(pool)} 檔（<80%），不覆蓋既有資料")
    elif _all_scores_for_route2:
        try:
            sb.table("market_signal_snapshot").delete().eq("trade_date", run_date).execute()
            _CHUNK = 500
            for i in range(0, len(_all_scores_for_route2), _CHUNK):
                sb.table("market_signal_snapshot").upsert(
                    _all_scores_for_route2[i:i + _CHUNK], on_conflict="trade_date,symbol").execute()
            print(f"[stage_signal] 路線2快照寫入完成，共{len(_all_scores_for_route2)}檔"
                  f"（全市場每一檔的分數，不只是過門檻的{len(longs)+len(shorts)}檔）。")
        except Exception as e:
            print(f"[stage_signal] 路線2快照(market_signal_snapshot)寫入失敗"
                  f"（不影響本次選股主流程）：{type(e).__name__}: {e}")

    # 【R97續20新增】factor_snapshot批次寫入——跟上面market_signal_snapshot
    # 同一套delete+批次upsert模式，失敗不影響選股主流程。這張表是多因子
    # 權重可視化(深版)+回測工作台的共用地基，只要今天有掃描結果就寫，
    # 不等網頁UI做完才開始累積——UI晚點做沒關係，資料要從今天就開始存，
    # 越早開始累積，回測工作台將來能用的樣本區間越長。
    # 【2026-10-14 查因】① 10/3（週六）凌晨補跑，把週五收盤的分數標成週六 → 與 10/2 幾乎相同的重複日；
    # ② 10/5 只掃到 7 檔就寫入，並且先 delete 再 insert，整天只剩 7 筆。所以：休市日不寫；筆數不到掃描池 80% 視為不完整，不寫也不刪舊資料。
    _fs_skip = None
    if _factor_snapshot_rows:
        if not is_trading_day(datetime.strptime(run_date, "%Y-%m-%d").replace(tzinfo=TAIPEI_TZ)):
            _fs_skip = "休市日（週末／假日）不寫入，避免把前一交易日的分數標成休市日"
        elif len(_factor_snapshot_rows) < 0.8 * len(pool):
            _fs_skip = f"只評分到 {len(_factor_snapshot_rows)}/{len(pool)} 檔（<80%），視為不完整，不覆蓋既有資料"
            try:
                notify_telegram(f"⚠️ [{run_date}] factor_snapshot 只評分到 {len(_factor_snapshot_rows)}/{len(pool)} 檔，未寫入（避免回測資料殘缺）")
            except Exception:  # noqa: BLE001
                pass
        if _fs_skip:
            print(f"[stage_signal] factor_snapshot 略過：{_fs_skip}")
    if _factor_snapshot_rows and not _fs_skip:
        try:
            sb.table("factor_snapshot").delete().eq("trade_date", run_date).execute()
            _CHUNK = 500
            for i in range(0, len(_factor_snapshot_rows), _CHUNK):
                sb.table("factor_snapshot").upsert(
                    _factor_snapshot_rows[i:i + _CHUNK], on_conflict="trade_date,symbol").execute()
            print(f"[stage_signal] factor_snapshot寫入完成，共{len(_factor_snapshot_rows)}檔"
                  f"（多因子權重可視化+回測工作台地基）。")
        except Exception as e:
            print(f"[stage_signal] factor_snapshot寫入失敗（不影響本次選股主流程）："
                  f"{type(e).__name__}: {e}")

    sb.table("system_run_log").insert({
        "run_date": run_date, "stage": "signal", "picked_count": len(longs) + len(shorts),
        "executed_count": 0, "gate_status": "pending",
        "note": f"選股：做多{len(longs)}檔、做空{len(shorts)}檔待執行",
    }).execute()
    # 【V160新增】推播列出每一檔代號/名稱/進場價/張數/投入金額，不只是
    # 「做多5檔」這種籠統訊息。超過12檔只列前12檔並註明還有幾檔。
    def _fmt_entries(items, label):
        if not items:
            return f"{label}：無"
        lines = [f"{label}：{len(items)} 檔"]
        for e in items[:12]:
            # 【V160修復】推播價格出現浮點數精度亂碼(18.100000381469727)，
            # 統一用round(...,2)清乾淨，跟畫面戰卡精度一致。
            _price = round(float(e['entry_price']), 2)
            lines.append(f"  {e['symbol']} {e['name']}｜{_price} 元"
                         f"×{e['shares']}張＝{int(e['capital']):,}元")
        if len(items) > 12:
            lines.append(f"  …另有 {len(items) - 12} 檔")
        return "\n".join(lines)

    _long_e = [e for e in entries if e["side"] == "long"]
    _short_e = [e for e in entries if e["side"] == "short"]
    _total_cap = int(sum(e["capital"] for e in entries))
    _msg = (f"📋 [{run_date}] 選股完成（明日開盤執行）\n"
            f"🔎 本次掃描池：{len(pool)} 檔（上市，過濾前{raw_count}檔）\n\n"
            f"🔴 {_fmt_entries(_long_e, '做多')}\n\n"
            f"🔵 {_fmt_entries(_short_e, '做空')}\n\n"
            f"💰 合計投入：{_total_cap:,} 元")
    if not entries:
        _msg = f"📋 [{run_date}] 選股完成\n今日無符合標的，明日空手"
    if _old_long_suppressed:
        _msg += f"\nℹ️ 舊規則做多已停用（本次略過 {_old_long_suppressed} 檔高分候選；改看 🐉 回測規則名單）"
    notify_telegram(_msg)

    # 【2026-10-05】回測驗證規則的夜間作業（失敗不影響上面已完成的選股）
    # 【PR-0】這裡是主要入口：經 bt_nightly_entry（候選快照、claim、已完成檢查），同訊號日已完成就不再執行
    try:
        bt_nightly_entry(sb, "primary", name_map=name_map, mem_cands=_v2_cands)
    except Exception as e:
        # 【PR-0】公開日誌與告警只放例外類別（不放例外原文），範本見 BT_ALERTS
        print(f"[stage_signal] bt_nightly 失敗（不影響選股）：{type(e).__name__}")
        _bt_alert("entry_exception", date=run_date, exc=type(e).__name__)


def _bt_cfg(sb):
    """讀 system_config.bt_strategy_config（JSON）並與預設合併；壞掉/不存在 → 全預設。"""
    import bt_strategy as bts
    raw = get_config(sb, "bt_strategy_config", "")
    d = {}
    try:
        if isinstance(raw, dict):
            d = raw
        elif isinstance(raw, str) and raw.strip():
            d = json.loads(raw)
    except Exception as e:
        print(f"[bt_strategy] system_config.bt_strategy_config 不是合法 JSON，改用預設值：{e}")
    return bts.merge_cfg(d)


def _pct_s(v):
    """0.253 → '+25%'；None → '—'。純函式（推播/理由文字用）。"""
    try:
        return f"{float(v) * 100:+.0f}%"
    except (TypeError, ValueError):
        return "—"


def _revenue_signals_for(uprices, cfg, as_of, preview=False):
    """營收動能訊號（含資料取得）。回傳 (signals, info)。
    平常夜晚：還沒到『營收月份次月 11 日起第一個交易日…+rev_late_days』→ 直接回空、不打 FinMind。
    窗口內（或乾跑 preview）：逐檔抓 FinMind TaiwanStockMonthRevenue（約 300 次、1~2 分鐘），資料不足 70% 就放棄這條規則並在 info 說明。"""
    import bt_strategy as bts
    import backtest_revenue as brv
    y, m = bts.revenue_target_month(as_of)
    days = next((df.index for df in uprices.values() if len(df) > 300), None)
    info = {"rev_ym": f"{y:04d}-{m:02d}"}
    if days is None:
        return [], dict(info, skipped="沒有足夠的價格資料")
    ok, sd = bts.revenue_window_ok(days, as_of, y, m, cfg.get("rev_late_days", 2))
    info["signal_day"] = None if sd is None else str(sd.date())
    if not ok and not preview:
        return [], dict(info, skipped="不在營收訊號窗口")
    token = os.environ.get("FINMIND_TOKEN", "")
    if not token.strip():
        return [], dict(info, skipped="沒有 FINMIND_TOKEN")
    start = (pd.Timestamp(as_of) - pd.Timedelta(days=800)).strftime("%Y-%m-%d")
    diag = {}
    rows = brv.fetch_revenue(list(uprices), token, start=start, diag=diag)
    info["fetched"], info["universe"] = len(rows), len(uprices)
    if diag:
        info["fetch_diag"] = diag
    if len(rows) < 0.7 * len(uprices):
        return [], dict(info, skipped=f"營收資料不足（{len(rows)}/{len(uprices)} 檔）")
    sigs, i2 = bts.find_revenue_signals(uprices, rows, cfg, as_of, preview=preview)
    info.update({k: v for k, v in i2.items() if k not in ("rev_ym",)})
    return sigs, info


# 【PR-1b】決策快照寫入開關的環境變數名稱（放在 PR-0 區段外：它是環境變數名，不是 PR-0 決策代碼）
_DS_WRITE_ENV = "DECISION_SNAPSHOT_WRITE"


# ===== PR-0 BEGIN：bt_nightly 每日重複執行修正（規格 v10.1）=====
# 主要入口＝stage_signal 結尾；備援入口＝Worker 直接派發的 bt_nightly。兩者共用：
#   候選快照（同一訊號日只寫一次、第一份有效快照為準）、claim（stage=bt_nightly_run_claim，不是互斥鎖）、
#   「已成功完成」檢查（只認 note 開頭的 [kind=run …] 標記且 gate_status ∈ {normal, gated}）。
# 告警一律經 notify_telegram：它會 print 到公開日誌並經 tg_policy 分流，所以範本只含代碼、日期、雜湊、id、例外類別。
import hashlib as _bt_hashlib
import numbers as _bt_numbers

BT_SNAP_PREFIX = "bt_old_cands_"
BT_CLAIM_STAGE = "bt_nightly_run_claim"      # 刻意不叫 bt_nightly_claim：Worker 以 stage=eq. 看到它就不再補派
BT_BACKUP_STAGE = "bt_nightly_backup"
BT_OLDV2_STAGE = "bt_nightly_old_score_v2"
BT_OLDV2_GATE = "old_score_v2_skipped_missing_snapshot"
BT_CLAIM_TTL_MIN = 120                        # job timeout 90 分鐘 + 餘裕
CURRENT_HASH_VERSION = "v1"

# 代碼總表（規格 v10.1 二之 5）：程式中所有代碼都必須在此；新增代碼要先改規格
BT_CODES = frozenset({
    # 候選端
    "REQUIRED_FIELD_MISSING", "DUPLICATE_SYMBOL", "NON_FINITE_OR_BAD_TYPE", "INVALID_SYMBOL",
    # 快照端
    "SNAPSHOT_NOT_FOUND", "SIGNAL_DATE_MISMATCH", "HASH_MISMATCH", "COUNT_MISMATCH", "JSON_PARSE_ERROR",
    "SNAPSHOT_SCHEMA_INVALID", "UNSUPPORTED_HASH_VERSION",
    # 存取失敗（紀錄只寫例外類別名稱）
    "SNAPSHOT_WRITE_FAILED", "SNAPSHOT_READ_FAILED", "CLAIM_INSERT_FAILED", "CLAIM_PRECHECK_FAILED",
    "CLAIM_PHASE_UPDATE_FAILED", "COMPLETION_CHECK_FAILED",
    # cause 歸類
    "CANDIDATE_INVALID", "SNAPSHOT_MISSING", "SNAPSHOT_INVALID",
    # 比對警告
    "SNAPSHOT_SAME", "SNAPSHOT_CONFLICT", "CROSS_VERSION_HASH_UNAVAILABLE", "SHA_DIFFERS", "SNAPSHOT_READBACK_MISSING",
    "CAND_HASH_DIVERGED", "CAND_HASH_COMPARISON_UNAVAILABLE",
})
BT_DEPRECATED_CODES = frozenset({"VERSION_MISMATCH", "SNAPSHOT_MARKED_INVALID"})   # 不得再產生

# 決策列 → 給人看的處置說明（告警與日誌用；不含任何代號或價格）
BT_ROW_ACTION = {
    "D1": "使用正式快照",
    "D2": "內容與正式快照不同，仍以正式快照為準",
    "D2b": "無法以快照版本比較本次候選，仍以正式快照為準",
    "D3": "本次候選無效，仍以正式快照為準",
    "D4": "正式快照寫入失敗，本次使用記憶體候選；之後的備援會停用 old_score_v2",
    "D5a": "正式快照已確認損壞，本次使用記憶體候選；之後的備援會停用 old_score_v2",
    "D5b": "正式快照版本不支援（無法驗證），今晚停用 old_score_v2 新訊號，其他三條策略與既有持倉照常",
    "D6": "讀不到正式快照，今晚停用 old_score_v2 新訊號，其他三條策略與既有持倉照常",
    "D7": "今晚停用 old_score_v2 新訊號，其他三條策略與既有持倉照常",
    "B1": "備援使用正式快照",
    "B2": "備援讀不到有效快照，今晚停用 old_score_v2 新訊號，其他三條策略與既有持倉照常",
}
# 告警範本（規格 v10.1 二之 6）：⚠️ 開頭、前 200 字不含 tg_policy 降噪詞；只含代碼、日期、雜湊、id、版本、例外類別
BT_ALERTS = {
    "decision": "⚠️ [模擬倉夜間作業] old_score_v2 候選決策 {row}｜訊號日 {date}｜{codes}｜{action}",
    "divergence": "⚠️ [模擬倉夜間作業] CAND_HASH_DIVERGED 可能分歧，請以 claim id 核對｜訊號日 {date}｜claim {claim}｜紀錄版本 {ver}｜正式快照雜湊 {hash}",
    "access_failed": "⚠️ [模擬倉夜間作業] {code}｜訊號日 {date}｜{role}｜例外類別 {exc}｜本次未進入業務流程，等待 Worker 冷卻後再派發",
    "entry_exception": "⚠️ [模擬倉夜間作業] 主要入口發生例外｜{date}｜例外類別 {exc}｜選股已完成；若尚未成功完成，Worker 冷卻後會由備援補派",
}


class BtCandInvalid(Exception):
    """本次候選（或快照內容）無法通過雜湊版本的輸入驗證；code 為候選端原因代碼。"""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _bt_num(x, required):
    """數值正規化（hash v1）：只接受 numbers.Real 且不是 bool；字串即使能轉數字也拒絕。"""
    if x is None:
        if required:
            raise BtCandInvalid("REQUIRED_FIELD_MISSING")
        return None
    if isinstance(x, bool) or not isinstance(x, _bt_numbers.Real):
        raise BtCandInvalid("NON_FINITE_OR_BAD_TYPE")
    try:
        v = float(x)
    except (OverflowError, TypeError, ValueError):
        raise BtCandInvalid("NON_FINITE_OR_BAD_TYPE")
    if not math.isfinite(v):
        raise BtCandInvalid("NON_FINITE_OR_BAD_TYPE")
    return float(round(v, 6)) + 0.0


def bt_hash_v1(cands):
    """hash_version v1：驗證＋正規化＋排序＋序列化＋SHA-256。回傳 (正規化後的候選, 十六進位雜湊)。
    已發布，不得修改；要改任何一步就新增 v2（規格 v10.1 二之 1b）。"""
    if not isinstance(cands, (list, tuple)):
        raise BtCandInvalid("NON_FINITE_OR_BAD_TYPE")
    out = []
    for c in cands:
        if not isinstance(c, dict):
            raise BtCandInvalid("NON_FINITE_OR_BAD_TYPE")
        sym = c.get("symbol")
        if sym is None:
            raise BtCandInvalid("REQUIRED_FIELD_MISSING")
        if not isinstance(sym, str):
            raise BtCandInvalid("NON_FINITE_OR_BAD_TYPE")
        sym = sym.strip()
        if not sym:
            raise BtCandInvalid("INVALID_SYMBOL")
        rs = c.get("reasons")
        if rs is None:
            rs = []
        if not isinstance(rs, list) or any(not isinstance(x, str) for x in rs):   # 規格：list[str]（tuple 也拒絕）
            raise BtCandInvalid("NON_FINITE_OR_BAD_TYPE")
        out.append({"symbol": sym, "score": _bt_num(c.get("score"), True),
                    "score_nochase": _bt_num(c.get("score_nochase"), True),
                    "price": _bt_num(c.get("price"), False), "reasons": list(rs)})
    syms = [o["symbol"] for o in out]
    if len(set(syms)) != len(syms):          # 去空白之後才檢查重複
        raise BtCandInvalid("DUPLICATE_SYMBOL")
    out.sort(key=lambda o: o["symbol"])
    blob = json.dumps(out, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return out, _bt_hashlib.sha256(blob).hexdigest()


BT_HASHERS = {"v1": bt_hash_v1}          # 舊版計算器永久保留；驗證一律依快照自己的 hash_version
BT_V1_GOLDEN_HASH = "1e14eeba224ff03bfa801eb1b38c6a88f65b0e37c86c9cb34ae39545777816fa"   # 固定輸入見測試 #40(c)


def bt_build_marker(kind, **fields):
    """結構化標記：[kind=… k=v …]；值為 None／空字串的欄位省略（不得虛構）。"""
    parts = ["kind=" + str(kind)]
    for k, v in fields.items():
        if v is None or v == "":
            continue
        parts.append(f"{k}={str(v).replace(' ', '_').replace(']', '')}")
    return "[" + " ".join(parts) + "]"


def bt_parse_marker(note):
    """只認 note 開頭的標記；回傳 dict 或 None。"""
    if not isinstance(note, str) or not note.startswith("[kind="):
        return None
    j = note.find("]")
    if j < 0:
        return None
    d = {}
    for tok in note[1:j].split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            d[k] = v
    return d


_BT_MARKER_REQ = {"run": ("signal_date", "claim_id", "run_sha"),
                  "skip": ("signal_date", "source_record_id", "source_run_sha", "run_sha"),
                  "claim": ("phase", "signal_date", "run_sha", "cand_source")}


def bt_marker_ok(m):
    req = _BT_MARKER_REQ.get((m or {}).get("kind"))
    return bool(req) and all((m or {}).get(k) for k in req)


def bt_compose_note(marker, body, limit=500):
    """標記放在 note 開頭；只截斷後面的說明文字（_log_stage_run 會截成前 500 字）。"""
    body = str(body or "")
    room = limit - len(marker) - 1
    if not body or room <= 0:
        return marker[:limit]
    return marker + " " + body[:room]


def bt_run_marker(ctx, with_cands):
    """bt_nightly 執行紀錄的標記；cand_hash 與 cand_hash_version 成對出現，提早結束與 A 方案時省略。"""
    ctx = ctx or {}
    ch = ctx.get("cand_hash") if (with_cands and ctx.get("cand_source") in ("snapshot", "memory")) else None
    return bt_build_marker("run", signal_date=ctx.get("signal_date"), claim_id=ctx.get("claim_id"),
                           run_sha=ctx.get("run_sha"), cand_hash=ch,
                           cand_hash_version=ctx.get("cand_hash_version") if ch else None)


def _bt_expected_signal_date(now):
    """預期「最新已收盤交易日」：今天是交易日且已過 15:00 → 今天；否則前一個交易日。主要入口與 stage_bt_nightly 共用。"""
    today = now.date()
    if is_trading_day(now) and now.hour >= 15:
        expected = today
    else:
        expected = _prev_trading_day(today)
    return expected.strftime("%Y-%m-%d") if expected else ""


def _bt_utcnow():
    return datetime.now(timezone.utc)


def _bt_now_taipei():
    return datetime.now(TAIPEI_TZ)


def _bt_run_sha():
    return (os.environ.get("GITHUB_SHA") or "local")[:40]


def _bt_run_id():
    return os.environ.get("GITHUB_RUN_ID") or "local"


def _bt_retry(fn, tries=2):
    last = None
    for _ in range(tries):
        try:
            return fn()
        except Exception as e:   # noqa: BLE001
            last = e
    raise last


def _bt_ts(s):
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except Exception:   # noqa: BLE001
        return None


def bt_read_snapshot(sb, signal_date):
    """讀正式鍵並分類：VALID／NOT_FOUND／CORRUPT（版本支援但驗證失敗）／UNVERIFIABLE（版本不支援）／READ_FAILED。"""
    key = BT_SNAP_PREFIX + signal_date
    st = {"key": key, "snap": None, "cands": None}
    try:
        rows = _bt_retry(lambda: sb.table("system_config").select("config_value").eq("config_key", key)
                         .limit(1).execute().data or [])
    except Exception as e:   # noqa: BLE001
        return dict(st, cls="READ_FAILED", code="SNAPSHOT_READ_FAILED", exc=type(e).__name__)
    if not rows:
        return dict(st, cls="NOT_FOUND", code="SNAPSHOT_NOT_FOUND")
    raw = rows[0].get("config_value")
    try:
        snap = raw if isinstance(raw, dict) else json.loads(raw)
    except Exception:   # noqa: BLE001
        return dict(st, cls="CORRUPT", code="JSON_PARSE_ERROR")
    if not isinstance(snap, dict):
        return dict(st, cls="CORRUPT", code="SNAPSHOT_SCHEMA_INVALID")
    st["snap"] = snap
    ok = (isinstance(snap.get("signal_date"), str) and isinstance(snap.get("old_cands"), list)
          and isinstance(snap.get("candidate_count"), int) and not isinstance(snap.get("candidate_count"), bool)
          and isinstance(snap.get("candidate_hash"), str) and isinstance(snap.get("hash_version"), str))
    if not ok or snap.get("snapshot_status") != "VALID":
        return dict(st, cls="CORRUPT", code="SNAPSHOT_SCHEMA_INVALID")
    hasher = BT_HASHERS.get(snap["hash_version"])
    if hasher is None:
        return dict(st, cls="UNVERIFIABLE", code="UNSUPPORTED_HASH_VERSION")
    if snap["signal_date"] != signal_date:
        return dict(st, cls="CORRUPT", code="SIGNAL_DATE_MISMATCH")
    if snap["candidate_count"] != len(snap["old_cands"]):
        return dict(st, cls="CORRUPT", code="COUNT_MISMATCH")
    try:
        payload, h = hasher(snap["old_cands"])
    except BtCandInvalid:
        return dict(st, cls="CORRUPT", code="SNAPSHOT_SCHEMA_INVALID")
    if h != snap["candidate_hash"]:
        return dict(st, cls="CORRUPT", code="HASH_MISMATCH")
    return dict(st, cls="VALID", code=None, cands=payload, sub="VALID_WITH_CANDIDATES" if payload else "VALID_EMPTY")


def _bt_snapshot_write(sb, key, value):
    """只寫一次：INSERT … ON CONFLICT DO NOTHING。回傳是否實際寫入。"""
    r = sb.table("system_config").upsert({"config_key": key, "config_value": value},
                                         on_conflict="config_key", ignore_duplicates=True).execute()
    return bool(r.data)


def bt_decide(role, st, run_sha, cand_ok=True, cand_code=None, mem_payload=None, mem_hash=None, mem_cands=None, write=None):
    """候選決策表（規格 v10.1 二之 4）：先看正式鍵、再看本次候選。回傳 dict（row、use、cands、codes…）。"""
    d = {"row": None, "use": None, "cands": None, "codes": [], "cause": None, "code": None,
         "cand_source": "none", "cand_hash": None, "cand_hash_version": None}
    snap = st.get("snap") or {}
    if st["cls"] == "VALID":
        d.update(use="snapshot", cands=st["cands"], cand_source="snapshot", cand_hash=snap["candidate_hash"],
                 cand_hash_version=snap["hash_version"])
        if role == "backup":
            d["row"] = "B1"
        elif not cand_ok:
            d["row"] = "D3"
            d["codes"] += ["CANDIDATE_INVALID", cand_code]
        else:
            sv = snap["hash_version"]
            mh = mem_hash
            if sv != CURRENT_HASH_VERSION:
                try:
                    mh = BT_HASHERS[sv](mem_cands or [])[1]
                except BtCandInvalid:
                    mh = None
            if mh is None:
                d["row"] = "D2b"
                d["codes"].append("CROSS_VERSION_HASH_UNAVAILABLE")
            elif mh == snap["candidate_hash"]:
                d["row"] = "D1"
                d["codes"].append("SNAPSHOT_SAME")
            else:
                d["row"] = "D2"
                d["codes"].append("SNAPSHOT_CONFLICT")
        if snap.get("source_sha") != run_sha:
            d["codes"].append("SHA_DIFFERS")
        return d
    cause = {"NOT_FOUND": "SNAPSHOT_MISSING", "CORRUPT": "SNAPSHOT_INVALID", "UNVERIFIABLE": "SNAPSHOT_INVALID",
             "READ_FAILED": "SNAPSHOT_READ_FAILED"}[st["cls"]]
    if role == "backup":
        d.update(row="B2", use="A", cause=cause, code=st["code"])
        d["codes"].append(st["code"])
        return d
    if not cand_ok:
        d.update(row="D7", use="A", cause="CANDIDATE_INVALID", code=cand_code)
        d["codes"] += ["CANDIDATE_INVALID", cand_code]
        return d
    mem = dict(use="memory", cands=mem_payload, cand_source="memory", cand_hash=mem_hash, cand_hash_version=CURRENT_HASH_VERSION)
    if st["cls"] == "NOT_FOUND":
        d.update(mem, row="D4")
        if write == "dry":
            d["row"] = "D1"            # 乾跑：正常執行時會寫入這份候選並使用它
        else:
            d["codes"].append("SNAPSHOT_WRITE_FAILED" if write == "exc" else "SNAPSHOT_READBACK_MISSING")
    elif st["cls"] == "CORRUPT":
        d.update(mem, row="D5a")
        d["codes"] += ["SNAPSHOT_INVALID", st["code"]]
    elif st["cls"] == "UNVERIFIABLE":
        d.update(row="D5b", use="A", cause="SNAPSHOT_INVALID", code=st["code"])
        d["codes"] += ["SNAPSHOT_INVALID", st["code"]]
    else:
        d.update(row="D6", use="A", cause="SNAPSHOT_READ_FAILED", code="SNAPSHOT_READ_FAILED")
        d["codes"].append("SNAPSHOT_READ_FAILED")
    return d


def _bt_signal_day_start_utc(signal_date):
    """同一 signal_date 的紀錄最早只會在該日（台北）產生：今天是交易日且過 15:00 才會以今天為訊號日，
    之後（含週末、連假、手動重跑）都還是同一個 signal_date。所以從該日台北 00:00 起查，就涵蓋所有相關紀錄，
    不受固定時數限制。日期無法解析時退回 30 天，寧可多查也不漏查。"""
    try:
        d = datetime.strptime(signal_date, "%Y-%m-%d").replace(tzinfo=TAIPEI_TZ)
        return d.astimezone(timezone.utc)
    except Exception:   # noqa: BLE001
        return _bt_utcnow() - timedelta(days=30)


def _bt_recent_runlog(sb, stage, signal_date):
    """取 stage 在該 signal_date（台北）00:00 之後的紀錄；呼叫端再以 note 開頭標記的 signal_date 確認。"""
    since = _bt_signal_day_start_utc(signal_date).isoformat()
    return (sb.table("system_run_log").select("id,gate_status,note,created_at").eq("stage", stage)
            .gte("created_at", since).order("id").execute().data) or []


def _bt_is_completion(r, signal_date):
    m = bt_parse_marker(r.get("note"))
    return (r.get("gate_status") in ("normal", "gated") and bool(m) and m.get("kind") == "run"
            and bt_marker_ok(m) and m.get("signal_date") == signal_date)


def _bt_find_completion(sb, signal_date):
    for r in _bt_recent_runlog(sb, "bt_nightly", signal_date):
        if _bt_is_completion(r, signal_date):
            return r
    return None


def _bt_find_disabled(sb, signal_date):
    for r in _bt_recent_runlog(sb, "bt_nightly", signal_date):
        m = bt_parse_marker(r.get("note"))
        if (r.get("gate_status") == "disabled" and m and m.get("kind") == "run" and bt_marker_ok(m)
                and m.get("signal_date") == signal_date):
            return r
    return None


def _bt_claim_rows(sb, signal_date):
    out = []
    for r in _bt_recent_runlog(sb, BT_CLAIM_STAGE, signal_date):
        m = bt_parse_marker(r.get("note"))
        if m and m.get("kind") == "claim" and m.get("signal_date") == signal_date:
            out.append(dict(r, _m=m))
    return out


def _bt_valid_claims(sb, signal_date):
    """有效 claim：gate_status=claimed 且建立未滿 120 分鐘（只看 gate_status 與建立時間，不看 phase）。"""
    cut = _bt_utcnow() - timedelta(minutes=BT_CLAIM_TTL_MIN)
    return [r for r in _bt_claim_rows(sb, signal_date)
            if r.get("gate_status") == "claimed" and (_bt_ts(r.get("created_at")) or cut) > cut]


def _bt_claim_insert(sb, run_date, note):
    """直接 insert 並取回 id；失敗要讓呼叫端看得到（不得用會吞例外的 _log_stage_run）。"""
    r = sb.table("system_run_log").insert({"run_date": run_date, "stage": BT_CLAIM_STAGE, "picked_count": 0,
                                           "executed_count": 0, "gate_status": "claimed", "note": note}).execute()
    return int(r.data[0]["id"])


def _bt_upd_count(r):
    return r.count if getattr(r, "count", None) is not None else len(r.data or [])


def _bt_mark_stale(sb, signal_date, taker_id):
    """超過 120 分鐘仍是 claimed 的 claim → stale（條件更新），note 記接管者；舊紀錄保留。"""
    cut = _bt_utcnow() - timedelta(minutes=BT_CLAIM_TTL_MIN)
    for r in _bt_claim_rows(sb, signal_date):
        t = _bt_ts(r.get("created_at"))
        if r.get("gate_status") == "claimed" and r.get("id") != taker_id and t is not None and t <= cut:
            sb.table("system_run_log").update(
                {"gate_status": "stale", "note": (str(r.get("note") or "") + f" stale_by={taker_id}")[:500]},
                count="exact").eq("id", r["id"]).eq("gate_status", "claimed").execute()


def _bt_phase_update(sb, claim_id, note):
    """phase pending → business_started：只改 note、不改 gate_status；回傳實際更新筆數。"""
    r = sb.table("system_run_log").update({"note": note}, count="exact").eq("id", claim_id).eq("gate_status", "claimed").execute()
    return _bt_upd_count(r)


def _bt_release_claim(sb, claim_id, result):
    """只釋放自己的 claim：只改 gate_status（note 只在結尾附加結果，保留伺服器上的 phase）。"""
    cur = None
    try:
        rows = sb.table("system_run_log").select("note").eq("id", claim_id).limit(1).execute().data or []
        cur = rows[0].get("note") if rows else None
    except Exception:   # noqa: BLE001
        cur = None
    upd = {"gate_status": "released"}
    if cur is not None:
        upd["note"] = (str(cur) + f" result={result}")[:500]
    n = _bt_upd_count(sb.table("system_run_log").update(upd, count="exact").eq("id", claim_id)
                      .eq("gate_status", "claimed").execute())
    if n != 1:
        print(f"[bt_nightly] ⚠️ 釋放 claim 更新 {n} 筆（已被判為 stale 或狀態已改變），不覆寫")
    return n


def _bt_detect_divergence(sb, signal_date, snap):
    """名單分歧偵測（只偵測、不阻止）：只比對 phase=business_started 的 claim；版本不同時以紀錄的版本重算快照內容。"""
    found = []
    try:
        rows = _bt_retry(lambda: _bt_claim_rows(sb, signal_date))
    except Exception:   # noqa: BLE001
        return [("CAND_HASH_COMPARISON_UNAVAILABLE", "-", "-")]
    for r in rows:
        m = r["_m"]
        if m.get("phase") != "business_started" or not m.get("cand_hash"):
            continue
        rv = m.get("cand_hash_version")
        same = None
        if rv == snap.get("hash_version"):
            same = m["cand_hash"] == snap.get("candidate_hash")
        elif rv in BT_HASHERS:
            try:
                same = BT_HASHERS[rv](snap.get("old_cands") or [])[1] == m["cand_hash"]
            except BtCandInvalid:
                same = None
        if same is None:
            found.append(("CAND_HASH_COMPARISON_UNAVAILABLE", r.get("id"), rv))
        elif not same:
            found.append(("CAND_HASH_DIVERGED", r.get("id"), rv))
    return found


def _bt_alert(kind, **kw):
    try:
        notify_telegram(BT_ALERTS[kind].format(**kw))
    except Exception as e:   # noqa: BLE001
        print(f"[bt_nightly] 告警呼叫失敗：{type(e).__name__}")


def _bt_log(sb, stage, run_date, gate, note):
    _log_stage_run(sb, stage, run_date, 0, 0, gate, note)


def _bt_access_failed(sb, run_date, sd, role, code, exc, run_sha):
    """存取失敗：一定呼叫告警；紀錄寫 bt_nightly_backup（best-effort，Worker 冷卻後仍會再派發）；不進入業務流程。"""
    en = type(exc).__name__
    print(f"[bt_nightly/{role}] {code}（{en}），本次不進入業務流程")
    _bt_alert("access_failed", code=code, date=sd, role=role, exc=en)
    _bt_log(sb, BT_BACKUP_STAGE, run_date, "failed", f"{code} signal_date={sd} role={role} exc={en} run_sha={run_sha}")
    return {"result": "failed", "code": code}


def bt_nightly_entry(sb, role, name_map=None, mem_cands=None):
    """bt_nightly 的唯一入口。role='primary'（stage_signal 結尾，帶 mem_cands）或 'backup'（直接派發）。

    【PR-1b 決策快照】只有環境變數 DECISION_SNAPSHOT_WRITE=1（且非乾跑）時才載入 decision_snapshot 並記錄；
    預設關閉時直接呼叫原流程 _bt_nightly_entry_core，行為與 PR-1b 之前完全相同。
    快照只『記錄』，不改任何決策、閘門或回傳值；記錄失敗一律吞下，不影響交易。"""
    if os.environ.get(_DS_WRITE_ENV, "").strip() != "1":
        return _bt_nightly_entry_core(sb, role, name_map=name_map, mem_cands=mem_cands)
    rec = None
    try:
        import decision_snapshot as _ds
        rec = _ds.recorder_if_enabled(role)
    except Exception as e:   # noqa: BLE001
        print(f"[decision_snapshot] 初始化失敗（不影響交易）：{type(e).__name__}")
    if rec is None:
        return _bt_nightly_entry_core(sb, role, name_map=name_map, mem_cands=mem_cands)
    sc = rec.collector.scratch
    try:
        out = _bt_nightly_entry_core(sb, role, name_map=name_map, mem_cands=mem_cands, _snap=rec.collector)
    except Exception as e:   # noqa: BLE001
        rec.finish(sb, None, sc.get("signal_date"), sc.get("run_date"), exc=e)
        raise
    rec.finish(sb, out, sc.get("signal_date"), sc.get("run_date"))
    return out


def _bt_nightly_entry_core(sb, role, name_map=None, mem_cands=None, _snap=None):
    """bt_nightly_entry 的原主體（PR-1b 只改名並加 _snap；_snap 為 None 時與原本逐行相同）。"""
    now = _bt_now_taipei()
    run_date = now.strftime("%Y-%m-%d")
    sd = _bt_expected_signal_date(now)
    if _snap:
        _snap.mark("signal_date", sd)
        _snap.mark("run_date", run_date)
    run_sha = _bt_run_sha()
    tag = f"[bt_nightly/{role}]"
    dry = os.environ.get("BT_DRY_RUN", "").strip() == "1"
    key = BT_SNAP_PREFIX + sd

    def _validate():
        try:
            p, h = BT_HASHERS[CURRENT_HASH_VERSION](mem_cands or [])
            return True, None, p, h
        except BtCandInvalid as e:
            return False, e.code, None, None

    if dry:
        # 乾跑：不寫任何資料表、不告警；不受 already_complete 與 claim 擋下；只讀並 print 決策
        st = bt_read_snapshot(sb, sd)
        if role == "primary":
            ok, cc, p, h = _validate()
            dec = bt_decide(role, st, run_sha, ok, cc, p, h, mem_cands, write="dry")
        else:
            dec = bt_decide(role, st, run_sha)
        print(f"{tag} 乾跑：決策 {dec['row']}｜{','.join(c for c in dec['codes'] if c) or '-'}｜"
              f"候選 {len(dec['cands'] or [])} 筆（不寫入、不告警）")
        ctx = {"signal_date": sd, "run_sha": run_sha, "cand_source": dec["cand_source"], "cand_hash": dec["cand_hash"],
               "cand_hash_version": dec["cand_hash_version"]}
        return stage_bt_nightly(sb, name_map=name_map, old_cands=dec["cands"], old_skip=(dec["use"] == "A"), _ctx=ctx)

    # 第 1 步：同一 signal_date 已成功完成 → already_complete（不寫快照、不取 claim）
    try:
        done = _bt_retry(lambda: _bt_find_completion(sb, sd))
    except Exception as e:   # noqa: BLE001
        return _bt_access_failed(sb, run_date, sd, role, "COMPLETION_CHECK_FAILED", e, run_sha)
    if done:
        dm = bt_parse_marker(done.get("note")) or {}
        _bt_log(sb, "bt_nightly", run_date, "already_complete",
                bt_build_marker("skip", signal_date=sd, source_record_id=done.get("id"),
                                source_run_sha=dm.get("run_sha"), run_sha=run_sha) + " 同訊號日已成功完成，略過")
        print(f"{tag} 訊號日 {sd} 已成功完成，略過（already_complete）")
        return {"result": "already_complete"}

    if role == "backup":
        # 第 2 步：同訊號日已有 disabled → already_disabled
        try:
            dis = _bt_retry(lambda: _bt_find_disabled(sb, sd))
        except Exception as e:   # noqa: BLE001
            return _bt_access_failed(sb, run_date, sd, role, "COMPLETION_CHECK_FAILED", e, run_sha)
        if dis:
            dm = bt_parse_marker(dis.get("note")) or {}
            _bt_log(sb, "bt_nightly", run_date, "already_disabled",
                    bt_build_marker("skip", signal_date=sd, source_record_id=dis.get("id"),
                                    source_run_sha=dm.get("run_sha"), run_sha=run_sha) + " 同訊號日已停用，略過")
            print(f"{tag} 訊號日 {sd} 已有 disabled 紀錄，略過（already_disabled）")
            return {"result": "already_disabled"}
        # 第 3 步：唯讀預先檢查（只查詢、不插入）
        try:
            others = _bt_retry(lambda: _bt_valid_claims(sb, sd))
        except Exception as e:   # noqa: BLE001
            return _bt_access_failed(sb, run_date, sd, role, "CLAIM_PRECHECK_FAILED", e, run_sha)
        if others:
            _bt_log(sb, BT_BACKUP_STAGE, run_date, "in_progress_skip",
                    f"in_progress_skip signal_date={sd} holder={others[0].get('id')} run_sha={run_sha}")
            print(f"{tag} 已有有效 claim（id {others[0].get('id')}），略過（in_progress_skip）")
            return {"result": "in_progress_skip"}

    # 第 3～4 步（主要入口）／第 5 步（備援）：候選快照與決策
    if role == "primary":
        ok, cc, p, h = _validate()
        write = None
        if ok:
            snapv = json.dumps({"signal_date": sd, "old_cands": p, "candidate_count": len(p), "candidate_hash": h,
                                "hash_version": CURRENT_HASH_VERSION, "source_run_id": _bt_run_id(), "source_sha": run_sha,
                                "created_at": _bt_utcnow().isoformat(), "snapshot_status": "VALID"}, ensure_ascii=False)
            try:
                write = "ok" if _bt_snapshot_write(sb, key, snapv) else "dup"
            except Exception as e:   # noqa: BLE001
                write = "exc"
                print(f"{tag} 正式快照寫入失敗（{type(e).__name__}）")
        else:
            try:
                sb.table("system_config").upsert({"config_key": f"{key}_invalid_{_bt_run_id()}", "config_value": json.dumps(
                    {"signal_date": sd, "reason": cc, "count": len(mem_cands or []), "run_sha": run_sha}, ensure_ascii=False)},
                    on_conflict="config_key").execute()
            except Exception as e:   # noqa: BLE001
                print(f"{tag} 診斷鍵寫入失敗（{type(e).__name__}），不影響決策")
        st = bt_read_snapshot(sb, sd)
        dec = bt_decide(role, st, run_sha, ok, cc, p, h, mem_cands, write)
    else:
        st = bt_read_snapshot(sb, sd)
        dec = bt_decide(role, st, run_sha)
        if st["cls"] == "VALID":
            for code, cid_, rv in _bt_detect_divergence(sb, sd, st["snap"]):
                dec["codes"].append(code)
                dec.setdefault("divergence", []).append((code, cid_, rv))
    codes = [c for c in dec["codes"] if c]
    print(f"{tag} 訊號日 {sd}｜決策 {dec['row']}｜{','.join(codes) or '-'}｜候選 {len(dec['cands'] or [])} 筆")

    # 插入 claim（帶候選資訊；phase=pending）
    marker = bt_build_marker("claim", phase="pending", signal_date=sd, run_sha=run_sha, cand_source=dec["cand_source"],
                             cand_hash=dec["cand_hash"] if dec["cand_source"] != "none" else None,
                             cand_hash_version=dec["cand_hash_version"] if dec["cand_source"] != "none" else None)
    cnote = bt_compose_note(marker, f"role={role} decision={dec['row']} codes={','.join(codes) or '-'}")
    try:
        cid = _bt_retry(lambda: _bt_claim_insert(sb, run_date, cnote))
    except Exception as e:   # noqa: BLE001
        return _bt_access_failed(sb, run_date, sd, role, "CLAIM_INSERT_FAILED", e, run_sha)

    result = "error"
    try:
        try:
            _bt_mark_stale(sb, sd, cid)
        except Exception as e:   # noqa: BLE001
            print(f"{tag} 標記過期 claim 失敗（{type(e).__name__}），不影響本次")
        try:
            valid = _bt_retry(lambda: _bt_valid_claims(sb, sd))
        except Exception as e:   # noqa: BLE001
            result = "precheck_failed"
            return _bt_access_failed(sb, run_date, sd, role, "CLAIM_PRECHECK_FAILED", e, run_sha)
        holder = min([int(r["id"]) for r in valid] + [cid])
        if holder != cid:
            result = "in_progress_skip"
            _bt_log(sb, BT_BACKUP_STAGE, run_date, "in_progress_skip",
                    f"in_progress_skip signal_date={sd} holder={holder} claim={cid} run_sha={run_sha}")
            print(f"{tag} claim 仲裁落敗（有效 claim id {holder}），略過")
            return {"result": "in_progress_skip"}
        # 第 6 步：第二次完成檢查
        try:
            done2 = _bt_retry(lambda: _bt_find_completion(sb, sd))
        except Exception as e:   # noqa: BLE001
            result = "completion_check_failed"
            return _bt_access_failed(sb, run_date, sd, role, "COMPLETION_CHECK_FAILED", e, run_sha)
        if done2:
            result = "already_complete"
            dm = bt_parse_marker(done2.get("note")) or {}
            _bt_log(sb, "bt_nightly", run_date, "already_complete",
                    bt_build_marker("skip", signal_date=sd, source_record_id=done2.get("id"),
                                    source_run_sha=dm.get("run_sha"), run_sha=run_sha) + " 同訊號日已成功完成，略過")
            print(f"{tag} 取得 claim 後發現已成功完成，略過（already_complete）")
            return {"result": "already_complete"}
        # 第 6b 步：phase → business_started（只改 note；更新 1 筆才進入業務流程）
        try:
            n = _bt_retry(lambda: _bt_phase_update(sb, cid, cnote.replace("phase=pending", "phase=business_started", 1)))
        except Exception as e:   # noqa: BLE001
            result = "phase_update_failed"
            return _bt_access_failed(sb, run_date, sd, role, "CLAIM_PHASE_UPDATE_FAILED", e, run_sha)
        if n != 1:
            result = "in_progress_skip"
            _bt_log(sb, BT_BACKUP_STAGE, run_date, "in_progress_skip",
                    f"in_progress_skip signal_date={sd} claim={cid} phase_update_rows={n} run_sha={run_sha}")
            print(f"{tag} phase 更新 {n} 筆（claim 已被接管），不進入業務流程")
            return {"result": "in_progress_skip"}

        # 取得進入資格之後才告警與寫 A 方案紀錄（被略過的執行個體不會留下這些）
        for code, cid_, rv in dec.get("divergence") or []:
            if code == "CAND_HASH_DIVERGED":
                _bt_alert("divergence", date=sd, claim=cid_, ver=rv, hash=str(dec["cand_hash"])[:12])
        if dec["row"] not in ("D1", "B1"):
            _bt_alert("decision", row=dec["row"], date=sd, codes=",".join(codes), action=BT_ROW_ACTION[dec["row"]])
        if dec["use"] == "A":
            import bt_strategy as _bts
            if _bts.RULE_OLDSCORE in (_bt_cfg(sb).get("rules") or []):
                snap = st.get("snap") or {}
                _log_stage_run(sb, BT_OLDV2_STAGE, run_date, 0, 0, BT_OLDV2_GATE,
                               f"cause={dec['cause']} code={dec['code']} key={key} signal_date={sd} "
                               f"source_run_id={snap.get('source_run_id') or 'null'} snapshot_sha={snap.get('source_sha') or 'null'} "
                               f"run_sha={run_sha} claim={cid}")
        ctx = {"signal_date": sd, "claim_id": cid, "run_sha": run_sha, "cand_source": dec["cand_source"],
               "cand_hash": dec["cand_hash"], "cand_hash_version": dec["cand_hash_version"]}
        if _snap:
            ctx["_snap"] = _snap
        res = stage_bt_nightly(sb, name_map=name_map, old_cands=dec["cands"], old_skip=(dec["use"] == "A"), _ctx=ctx)
        result = str((res or {}).get("status") or "ok")
        return {"result": "ran", "decision": dec["row"], "status": result}
    finally:
        try:
            _bt_release_claim(sb, cid, result)
        except Exception as e:   # noqa: BLE001
            print(f"{tag} 釋放 claim 失敗（{type(e).__name__}）")
# ===== PR-0 END =====


def stage_bt_nightly(sb, name_map=None, force=False, old_cands=None, old_skip=False, _ctx=None):
    """
    【2026-10-05 新增】回測驗證規則（穿山惡龍 MA60/前漲40% ＋ 大盤寬度≥40%，停利12%/停損15%/持有≤20日）的
    夜間作業。實盤(模擬倉)做多舊規則勝率只有 19.8%，這條規則回測樣本內外勝率皆 >50%（見 backtest_entry_final.py）。
    判斷與成交邏輯全部在 bt_strategy.py（與回測同一套，並有單元測試證明逐筆一致）。

    每晚做三件事（全部用「已收盤的日K」，所以和回測一致且不受盤中報價缺漏影響）：
      1) 出場判定：模擬倉中 trade_type='swing_bt' 的 holding，依日內最高/最低觸及停利/停損、跳空以開盤價成交、
         持有滿 20 個交易日收盤出；已實現報酬以「淨報酬(已扣來回成本 0.585%)」記錄。
      2) 進場成交：前一晚掛出的 pending（訊號日 S）→ 以 S 之後第一個交易日的「開盤價」成交 → holding，
         並立刻用到今天為止的日K做一次出場判定（進場日當天也可能觸及停利/停損）。
      3) 新訊號：以今天收盤偵測訊號 → 受「同時最多 k_slots 檔、每日最多新進 max_new_per_day 檔、20 日冷卻」限制 →
         寫成 pending（隔日開盤進場）並推播清單。
    pending 不會被 stage_tail_entry 處理（那邊對 swing_bt 直接略過）。

    【2026-10-07 治本】第四條規則 old_score_v2（舊評分修復版）：old_cands 由 stage_signal 傳入（已排除重大事件否決），
    進場照舊評分≥6（含趨勢資格閘門、不扣追高懲罰），出場換成回測驗證的 停利12%/停損10%/20日（sl_by_rule）。

    【PR-0】正式執行一律經 bt_nightly_entry 呼叫：_ctx 帶 signal_date／claim_id／run_sha／候選雜湊，
    所有 bt_nightly 紀錄的 note 開頭加上 [kind=run …] 標記；old_skip=True（A 方案）時完全不呼叫 oldscore_signals，
    其他三條策略與既有持倉照常。沒有 _ctx 時（舊測試直接呼叫）行為與先前相同、不加標記。
    """
    import bt_strategy as bts
    import backtest_rules as br
    from collections import Counter

    now = datetime.now(TAIPEI_TZ)
    run_date = now.strftime("%Y-%m-%d")
    cfg = _bt_cfg(sb)
    _snap = (_ctx or {}).get("_snap")   # 【PR-1b】決策快照收集器；預設為 None，以下掛鉤全部略過
    if _snap:
        _snap.mark("cfg", cfg)
    import risk_gate as _rgt
    _fc = _rgt.enabled()      # 【PR-B】預設 False；True 才走 fail-closed 路徑
    _unknown_list = []
    dry = os.environ.get("BT_DRY_RUN", "").strip() == "1"
    if dry:
        print("[bt_nightly] 🧪 BT_DRY_RUN=1：只讀取、只列印，不寫入任何資料表、不推播")

        class _NoWriteQ:
            def __init__(self, q, wrote=False):
                self._q, self._w = q, wrote

            def __getattr__(self, name):
                if name in ("insert", "update", "upsert", "delete"):
                    return lambda *a, **k: _NoWriteQ(self._q, True)   # 寫入類：吞掉
                if name == "execute":
                    if self._w:
                        return lambda: type("R", (), {"data": []})()
                    return self._q.execute
                if self._w:
                    # 【PR-B A10 修正】寫入已被吞掉：後面接的 .eq/.in_/.order 等篩選鏈只回傳自身，
                    # 不再碰底層 builder（真實 supabase 的 update() 回傳物件沒有 .eq，會 AttributeError）
                    return lambda *a, **k: self
                attr = getattr(self._q, name)
                if callable(attr):
                    return lambda *a, **k: _NoWriteQ(attr(*a, **k), self._w)
                return attr

        class _DrySB:
            def __init__(self, real):
                self._r = real

            def table(self, name):
                return _NoWriteQ(self._r.table(name))

        _real_sb = sb
        sb = _DrySB(sb)
    _notify = (lambda m: print("[DRY 推播內容]\n" + m)) if dry else notify_telegram
    _log_raw = (lambda *a, **k: None) if dry else _log_stage_run

    def _log(sb_, stage_, rd_, picked_, executed_, gate_, note_):
        # 【PR-0】有 _ctx 時，標記放在 note 開頭（_log_stage_run 會截成前 500 字，只截後面的說明）
        if _ctx and stage_ == "bt_nightly":
            note_ = bt_compose_note(bt_run_marker(_ctx, with_cands=gate_ in ("normal", "gated")), note_)
        return _log_raw(sb_, stage_, rd_, picked_, executed_, gate_, note_)
    _setcfg = (lambda *a, **k: True) if dry else set_config

    # 預期「最新已收盤交易日」：今天是交易日且已過 15:00 → 今天；否則前一個交易日
    # 【PR-0】先算 expected_s 再判斷 disabled（disabled 紀錄也要帶 signal_date 標記）；與 bt_nightly_entry 共用同一函式
    expected_s = (_ctx or {}).get("signal_date") or _bt_expected_signal_date(now)
    if not cfg.get("enabled", True):
        _log(sb, "bt_nightly", run_date, 0, 0, "disabled", "bt_strategy_config.enabled=false，略過")
        print("[bt_nightly] 已停用（bt_strategy_config.enabled=false）")
        return {"status": "disabled"}

    try:
        rows = (sb.table("system_portfolio").select("*").eq("trade_type", bts.TRADE_TYPE)
                .in_("status", ["holding", "pending"]).execute().data) or []
    except Exception as e:
        _log(sb, "bt_nightly", run_date, 0, 0, "error", f"讀取模擬倉失敗：{type(e).__name__}: {e}")
        raise
    holds = [r for r in rows if r.get("status") == "holding"]
    pend = [r for r in rows if r.get("status") == "pending"]

    universe = br.load_universe(int(cfg["universe_n"]))
    if _snap:
        _snap.mark("universe", universe)
    if not universe:
        _log(sb, "bt_nightly", run_date, 0, 0, "no_universe", "母體清單為空（twse_market_snapshot 無成交值資料）")
        _notify(f"⚠️ [{run_date}] bt_nightly：母體清單為空，略過")
        return {"status": "no_universe"}
    _old_syms = {str(c.get("symbol")) for c in (old_cands or []) if c.get("symbol")} if bts.RULE_OLDSCORE in (cfg.get("rules") or []) else set()
    need = sorted(set(universe) | {str(r.get("symbol")) for r in rows if r.get("symbol")} | _old_syms)
    prices = br.download_prices(need, int(cfg["years"]))
    if _snap:
        _snap.mark("downloaded", lambda: list(prices))
    if expected_s:
        # 盤中執行時 yfinance 會帶出「今天尚未收完的 K 棒」；一律砍掉，只用已收盤的交易日（與回測一致）
        _cut = pd.Timestamp(expected_s)
        prices = {k: v[v.index <= _cut] for k, v in prices.items()}
        prices = {k: v for k, v in prices.items() if len(v) >= 300}
    uprices = {s: prices[s] for s in universe if s in prices}
    if _snap:
        _snap.mark("after_cut", lambda: list(prices))
        _snap.mark("uprices", uprices)
    if len(uprices) < 0.7 * len(universe):
        msg = f"價格下載不足：母體 {len(universe)} 檔只取得 {len(uprices)} 檔（<70%），本次不產生訊號、不判定出場"
        _log(sb, "bt_nightly", run_date, 0, 0, "data_incomplete", msg)
        _notify(f"⚠️ [{run_date}] bt_nightly：{msg}")
        return {"status": "data_incomplete"}
    _cnt = Counter(df.index[-1] for df in uprices.values())
    # 取「至少一半個股都有的最新日期」當 as_of，避免少數個股缺最新 K 棒拖累整批
    as_of = None
    _tot = 0
    for d_, n_ in sorted(_cnt.items(), reverse=True):
        _tot += n_
        if _tot >= 0.5 * len(uprices):
            as_of = d_
            break
    as_of_s = as_of.strftime("%Y-%m-%d")
    if _snap:
        _snap.mark("as_of", as_of_s)
    if expected_s and as_of_s < expected_s:
        msg = f"價格資料最新只到 {as_of_s}，預期應到 {expected_s}（尚未更新）；本次不動作，等下次執行"
        _log(sb, "bt_nightly", run_date, 0, 0, "stale_data", msg)
        print(f"[bt_nightly] {msg}")
        return {"status": "stale_data", "as_of": as_of_s}

    tp, sl, hold = float(cfg["tp"]), float(cfg["sl"]), int(cfg["hold"])
    notional = float(cfg["notional"])
    names = name_map or {}
    if not names:
        try:
            names = fetch_name_map(fetch_taiwan_stock_info_raw()) or {}
        except Exception:
            names = {}

    entered, closed_msgs, cancelled = [], [], 0
    open_holds = list(holds)

    def _close(row, res):
        ep = float(row.get("entry_price") or 0)
        cap_basis = ep * float(row.get("shares") or 0) * 1000
        net = float(res["net_ret"])
        sb.table("system_portfolio").update({
            "status": "closed", "exit_date": res["exit_date"],
            "exit_price": round(ep * (1 + float(res["gross_ret"])), 2),
            "exit_reason": res["reason"],
            "realized_pnl": round(net * cap_basis, 0), "realized_roi": round(net * 100, 2),
        }).eq("id", row["id"]).execute()
        if _snap:
            _snap.mark_exit(row, res)
        _zh = {"take_profit": "停利", "stop_loss": "停損", "time_stop": "滿20日出場"}.get(res["reason"], res["reason"])
        closed_msgs.append(f"{names.get(row['symbol']) or row.get('name') or row['symbol']}({row['symbol']})"
                           f" {_zh} {net*100:+.1f}%（持有{res['days_held']}日）")

    # 2) 進場成交：pending（訊號日 S）→ S 之後第一個交易日的開盤價
    for r in pend:
        sym = str(r["symbol"])
        df = prices.get(sym)
        try:
            S = pd.Timestamp(str(r.get("entry_date"))[:10])
        except Exception:
            continue
        if df is None:
            if (as_of - S).days > 7:
                sb.table("system_portfolio").update({"status": "cancelled", "exit_reason": "pending_expired"}).eq("id", r["id"]).execute()
                cancelled += 1
            continue
        after = df[df.index > S]
        if after.empty:
            if (as_of - S).days > 7:
                sb.table("system_portfolio").update({"status": "cancelled", "exit_reason": "pending_expired"}).eq("id", r["id"]).execute()
                cancelled += 1
            continue
        E = float(after["Open"].iloc[0])
        if not (E > 0):
            sb.table("system_portfolio").update({"status": "cancelled", "exit_reason": "bad_open_price"}).eq("id", r["id"]).execute()
            cancelled += 1
            continue
        if len(open_holds) >= int(cfg["k_slots"]):
            sb.table("system_portfolio").update({"status": "cancelled", "exit_reason": "no_slot"}).eq("id", r["id"]).execute()
            cancelled += 1
            continue
        # 【F6】掛單時若依波動縮小過部位（capital<notional），成交時沿用同一金額；預設（等額）完全不變
        _cap_fill = float(r.get("capital") or notional)
        _cap_fill = _cap_fill if (_cap_fill < notional * 0.999 and _cap_fill >= notional * 0.3) else notional
        shares = round(_cap_fill / (E * 1000), 4)
        upd = {"status": "holding", "entry_date": after.index[0].strftime("%Y-%m-%d"),
               "entry_price": round(E, 2), "shares": shares, "capital": round(shares * E * 1000, 0),
               "def_line": round(E * (1 - bts.sl_for(cfg, r.get("strategy_tag"))), 2), "take_profit": round(E * (1 + tp), 2)}
        sb.table("system_portfolio").update(upd).eq("id", r["id"]).execute()
        row2 = dict(r)
        row2.update(upd)
        open_holds.append(row2)
        entered.append(f"{names.get(sym) or r.get('name') or sym}({sym}) 開盤 {E:.2f}")

    # 1)+2) 對所有持倉（含剛成交的）用日K判定出場
    still_open = []
    for h in open_holds:
        df = prices.get(str(h["symbol"]))
        if df is None:
            still_open.append(h)
            continue
        try:
            ed = pd.Timestamp(str(h.get("entry_date"))[:10])
        except Exception:
            still_open.append(h)
            continue
        seg = df[df.index >= ed]
        if seg.empty:
            still_open.append(h)
            continue
        E_series = float(seg["Open"].iloc[0])          # 同一份(已還原)序列的進場日開盤，報酬比率才一致
        res = bts.evaluate_exit(seg, E_series, tp, bts.sl_for(cfg, h.get("strategy_tag")), hold)
        if res:
            _close(h, res)
        else:
            still_open.append(h)

    # 3) 新訊號
    sigs, info = [], {"signal_date": as_of_s, "breadth": None, "gated": False, "n_scanned": 0, "n_candidates": 0}
    picked = []
    _already_syms = []   # 【2026-10-07】同一訊號日先前已掛出的單（冪等重跑時要保留在 bt_last_scan.picked）
    if expected_s and as_of_s == expected_s:
        # 【2026-10-07】第三條規則：營收動能（只在『訊號日…+2 交易日』或乾跑預覽時才去抓月營收；抓不到不影響前兩條規則）
        _rev_sigs, _rev_info = [], {}
        if bts.RULE_REVENUE in (cfg.get("rules") or []):
            try:
                _rev_sigs, _rev_info = _revenue_signals_for(uprices, cfg, as_of, preview=dry)
            except Exception as _e_rev:
                _rev_info = {"error": f"{type(_e_rev).__name__}: {_e_rev}"}
                print(f"[bt_nightly] 營收動能訊號失敗（不影響其他規則）：{type(_e_rev).__name__}: {_e_rev}")
        # 【2026-10-07 治本】第四條：舊評分修復版（候選來自 stage_signal；只取有日K且最後一根＝訊號日的）
        _old_sigs, _old_info = [], {}
        if old_skip and bts.RULE_OLDSCORE in (cfg.get("rules") or []):
            # 【PR-0】A 方案：快照無效或候選無效時，old_score_v2 今晚停用；完全不呼叫 oldscore_signals
            _old_info = {"skipped": "a_plan"}
            print("[bt_nightly] 舊評分修復版：A 方案（今晚停用，不呼叫 oldscore_signals）")
        elif bts.RULE_OLDSCORE in (cfg.get("rules") or []):
            try:
                _old_sigs = bts.oldscore_signals(old_cands or [], prices, as_of, max_n=int(cfg.get("old_score_v2_max", 10)),
                                                 dechase=bool(cfg.get("old_score_v2_dechase", True)))
                _old_info = {"cands_in": len(old_cands or []), "signals": len(_old_sigs),
                             "dechase": bool(cfg.get("old_score_v2_dechase", True))}
                print(f"[bt_nightly] 舊評分修復版：候選 {len(old_cands or [])} 檔 → 合格訊號 {len(_old_sigs)} 檔")
            except Exception as _e_old:
                _old_info = {"error": f"{type(_e_old).__name__}: {_e_old}"}
                print(f"[bt_nightly] 舊評分修復版訊號失敗（不影響其他規則）：{type(_e_old).__name__}: {_e_old}")
        sigs, info = bts.find_signals(uprices, cfg, as_of=as_of, extra=list(_rev_sigs) + list(_old_sigs))
        info["old_score_v2"] = _old_info
        info["revenue"] = _rev_info
        if _rev_info:
            print(f"[bt_nightly] 營收動能：{json.dumps({k: v for k, v in _rev_info.items() if k != 'detail'}, ensure_ascii=False)}")

        def _cfg_json(k):
            v = get_config(sb, k, "")
            return v if isinstance(v, dict) else (json.loads(v) if isinstance(v, str) and v.strip() else {})

        # 【10/6 第二輪】盤勢旗標（母體自己的等權重指數＋寬度；回測 backtest_regime.py 與實盤共用 regime.py 的同一份定義，無未來函數）
        _rflags = {}
        try:
            import regime as _rg
            _rd, _rflags, _rinfo = _rg.today_flags(uprices, asof=as_of)
            info["regime"] = {"asof": _rd, "flags_true": [k_ for k_, v_ in _rflags.items() if v_ and k_ != "all"], **_rinfo}
            _setcfg(sb, "regime_state_v1", json.dumps({**info["regime"], "labels": {k_: _rg.REGIME_LABEL[k_] for k_ in _rg.REGIME_NAMES},
                                                       "ts": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False))
            print(f"[bt_nightly] 盤勢 {_rd}：{('、'.join(_rg.REGIME_LABEL[k_] for k_ in info['regime']['flags_true'])) or '（無特別旗標）'}｜"
                  f"寬度(站上MA20) {_rinfo.get('breadth20_pct')}%｜指數距MA60 {_rinfo.get('ew_vs_ma60_pct')}%")
        except Exception as e:
            print(f"[bt_nightly] 盤勢旗標計算失敗，本次不套用盤勢閘門：{type(e).__name__}: {e}")
            _rflags = {}
            if _snap:
                _snap.fail_open("regime_flags", e)
        _rg_dropped = []
        if str(cfg.get("regime_gate") or "off").lower() != "off" and sigs and _rflags:
            try:
                _rref = _cfg_json("regime_policy_ref_v1") or {}
                sigs, _rg_dropped = bts.apply_regime_gate(sigs, cfg.get("regime_gate"), _rflags, _rref)
                info["regime_gate_mode"] = cfg.get("regime_gate")
                info["regime_dropped"] = [{"symbol": d_[0]["symbol"], "rule": d_[0].get("rule"), "status": d_[1], "note": d_[2]} for d_ in _rg_dropped]
                if _rg_dropped:
                    print(f"[bt_nightly] 盤勢閘門({cfg.get('regime_gate')}) 擋下 {len(_rg_dropped)} 檔："
                          + "、".join(f"{d_[0]['symbol']}({d_[0].get('rule')})" for d_ in _rg_dropped[:10]) + f"｜{_rg_dropped[0][2]}")
            except Exception as e:
                print(f"[bt_nightly] 盤勢閘門處理失敗，本次不套用：{type(e).__name__}: {e}")
                if _snap:
                    _snap.fail_open("regime_gate", e)
        # 【10/6】族群閘門（10/7 起改近 5 年版）：只動『要不要新掛單』，不影響既有持倉出場
        _gate_dropped = []
        if str(cfg.get("sector_gate") or "off").lower() != "off" and sigs:
            try:
                _smap = (_cfg_json("sector_map_v1") or {}).get("map") or {}
                # 【2026-10-07】改用近 5 年版（regime_policy_ref_v1）：2 年版樣本太少，會誤擋電子零組件等族群的爆量回檔；
                # 5 年版缺失時才退回舊的 2 年版。
                _ref5 = _cfg_json("regime_policy_ref_v1") or {}
                if ((_ref5.get("long") or {}).get("sectors")):
                    sigs, _gate_dropped = bts.apply_sector_gate_5y(sigs, cfg.get("sector_gate"), _smap, _ref5)
                    info["gate_src"] = "5y"
                else:
                    _ref = _cfg_json("sector_winrate_ref_v1") or {}
                    sigs, _gate_dropped = bts.apply_sector_gate(sigs, cfg.get("sector_gate"), _smap, _ref)
                    info["gate_src"] = "2y"
                info["gate_mode"] = cfg.get("sector_gate")
                info["gate_dropped"] = [{"symbol": d_[0]["symbol"], "rule": d_[0].get("rule"), "sector": d_[0].get("sector"),
                                         "status": d_[1]} for d_ in _gate_dropped]
                if _gate_dropped:
                    print(f"[bt_nightly] 族群閘門({cfg.get('sector_gate')}) 擋下 {len(_gate_dropped)} 檔：" +
                          "、".join(f"{d_[0]['symbol']}({d_[0].get('sector')}/{d_[0].get('rule')})" for d_ in _gate_dropped[:10]))
            except Exception as e:
                print(f"[bt_nightly] 族群閘門處理失敗，本次不套用：{type(e).__name__}: {e}")
                if _snap:
                    _snap.fail_open("sector_gate", e)
        if _fc:
            # 【PR-B】fail-closed 路徑（BT_RISK_FAIL_CLOSED=1 才進來；預設關閉＝走下方舊路徑，行為不變）。
            # 四項風險控制各自獨立評估：任一項無法判定 → 不建新 pending、不寫完成列（見 risk_gate.finish_unknown）。
            # 【PR-B2 M1】讀取現有 pending 失敗不再讓整段崩潰：改判 unknown，照常計入補派與告警
            _pend_ok_fc, _pend_now = _rgt.read_open_pending(sb, bts.TRADE_TYPE)
            _cfg_state, _raw_cfg_fc = "ok", {}
            _stc, _rawc = _rgt.strict_read(sb, "bt_strategy_config")
            if _stc == "read_failed":
                _cfg_state = "read_failed"
            elif _stc == "ok":
                _psc, _objc = _rgt.parse_json_obj(_rawc)
                if _psc == "invalid":
                    _cfg_state = "invalid"
                elif _psc == "ok":
                    _raw_cfg_fc = _objc
            # 【PR-B2 M3】本晚實際使用的參數（cfg，來自 fail-open 讀取）必須與嚴格讀到的設定一致，否則不可信
            if _cfg_state == "ok":
                try:
                    if bts.merge_cfg(_raw_cfg_fc) != cfg:
                        _cfg_state = "inconsistent"
                except Exception:  # noqa: BLE001
                    _cfg_state = "invalid"
            _res_fc = _rgt.evaluate_all(sb, cfg, _cfg_state, _raw_cfg_fc, sigs, as_of, run_date, still_open, _pend_now,
                                        bts, __import__("risk_budget"), datetime.now(timezone.utc))
            sigs, recently = _res_fc["sigs"], _res_fc["recently"]
            n_open = len(still_open) + len(_pend_now)
            recently |= {str(x["symbol"]) for x in _pend_now} | {str(h["symbol"]) for h in still_open}
            _already_today = sum(1 for x in _pend_now if str(x.get("entry_date"))[:10] == as_of_s)
            _already_syms = [str(x["symbol"]) for x in _pend_now if str(x.get("entry_date"))[:10] == as_of_s]
            _status_fc, _unknown_list = _rgt.decide(
                _res_fc["gates"], () if _pend_ok_fc else ("pending_read_unknown(OPEN_PENDING_READ_FAILED)",))
            info["risk_gates"] = _rgt.machine_gates(_res_fc["gates"])
            if _res_fc["cap_dropped"]:
                info["cap_dropped"] = [{"symbol": d_[0]["symbol"], "why": d_[1]} for d_ in _res_fc["cap_dropped"]]
            if _res_fc["slot_dropped"]:
                info["slot_dropped"] = [{"symbol": d_[0]["symbol"], "why": d_[1]} for d_ in _res_fc["slot_dropped"]]
            for _n_fc in _res_fc["notes"]:
                print(f"[bt_nightly] 風險控制例外授權：{_n_fc}")
            if _snap:
                _snap.mark("risk_gates", lambda: _rgt.machine_gates(_res_fc["gates"]))
            if _status_fc == "unknown":
                sigs = []
                print(f"[bt_nightly] 🧱 風險控制無法判定，本夜阻擋新單：{'、'.join(_unknown_list)}")
            elif _status_fc == "paused":
                _g_br = next(g_ for g_ in _res_fc["gates"] if g_["name"] == "breaker")
                info["breaker"] = _g_br.get("why") or ""
                sigs = []
                print(f"[bt_nightly] 🛑 {info['breaker']}")
                _ns_fc, _st_fc = _res_fc["breaker_new_state"], _res_fc["breaker_state"]
                if _ns_fc and _ns_fc != _st_fc:
                    _setcfg(sb, "risk_breaker_v1", json.dumps(_ns_fc, ensure_ascii=False))
                    _notify(f"🛑 [{run_date}] 風險預算熔斷：{info['breaker']}\n（只暫停『新進場』，既有持倉照常出場；到期自動恢復）")
        else:
            try:
                _recent_cut = (as_of - pd.Timedelta(days=int(cfg["cooldown_days"]) * 3 // 2 + 2)).strftime("%Y-%m-%d")
                _rt = (sb.table("system_portfolio").select("symbol,entry_date").eq("trade_type", bts.TRADE_TYPE)
                       .gte("entry_date", _recent_cut).execute().data) or []
                recently = {str(x["symbol"]) for x in _rt}
            except Exception:
                recently = set()
            _pend_now = (sb.table("system_portfolio").select("symbol,entry_date,strategy_tag").eq("trade_type", bts.TRADE_TYPE)
                         .eq("status", "pending").execute().data) or []
            n_open = len(still_open) + len(_pend_now)
            recently |= {str(x["symbol"]) for x in _pend_now} | {str(h["symbol"]) for h in still_open}
            # 冪等：同一訊號日已掛出的單要先從「每日新進上限」扣掉，重跑同一夜不會多挑幾檔
            _already_today = sum(1 for x in _pend_now if str(x.get("entry_date"))[:10] == as_of_s)
            _already_syms = [str(x["symbol"]) for x in _pend_now if str(x.get("entry_date"))[:10] == as_of_s]
            # 【2026-10-07 F6】持倉風險預算（只擋『新進場』，不動既有持倉；任何例外一律放行）：①同族群上限 ②連續虧損熔斷
            try:
                import risk_budget as _rb
                _smap_rb = (_cfg_json("sector_map_v1") or {}).get("map") or {}
                _held_rb = [str(h["symbol"]) for h in still_open] + [str(x["symbol"]) for x in _pend_now]
                sigs, _cap_dropped = _rb.sector_cap_filter(sigs, _smap_rb, _held_rb, cap=int(cfg.get("sector_cap") or 0))
                if _cap_dropped:
                    info["cap_dropped"] = [{"symbol": d_[0]["symbol"], "why": d_[1]} for d_ in _cap_dropped]
                    print(f"[bt_nightly] 同族群上限擋下 {len(_cap_dropped)} 檔：" + "、".join(f"{d_[0]['symbol']}" for d_ in _cap_dropped[:10]) + f"｜{_cap_dropped[0][1]}")
                _closed_rb = (sb.table("system_portfolio").select("exit_date,realized_roi").eq("trade_type", bts.TRADE_TYPE)
                              .eq("status", "closed").order("exit_date", desc=True).limit(60).execute().data) or []
                _st_rb = _cfg_json("risk_breaker_v1") or {}
                _paused, _why_rb, _ns_rb = _rb.evaluate_breaker(_closed_rb, _st_rb, run_date, cfg)
                if _snap:
                    _snap.mark("breaker", lambda: {"paused": bool(_paused), "reason": _why_rb or "",
                                                   "n_closed_read": len(_closed_rb), "state_before": _st_rb,
                                                   "state_after": _ns_rb})
                if _paused:
                    info["breaker"] = _why_rb
                    sigs = []
                    print(f"[bt_nightly] 🛑 {_why_rb}")
                    if _ns_rb and _ns_rb != _st_rb:
                        _setcfg(sb, "risk_breaker_v1", json.dumps(_ns_rb, ensure_ascii=False))
                        _notify(f"🛑 [{run_date}] 風險預算熔斷：{_why_rb}\n（只暫停『新進場』，既有持倉照常出場；到期自動恢復。想關閉：bt_strategy_config 設 {{\"breaker_enabled\": false}}）")
            except Exception as _e_rb:
                print(f"[bt_nightly] 風險預算處理失敗，本次不套用：{type(_e_rb).__name__}: {_e_rb}")
                if _snap:
                    _snap.fail_open("risk_budget", _e_rb)
            # 【2026-10-07 治本・審查後補】個別規則的同時持倉上限（舊評分修復版每晚都可能有候選，不設上限會占滿 k_slots、擠掉三條已驗證規則）
            try:
                _open_tags = [str(h.get("strategy_tag") or bts.STRATEGY_TAG) for h in still_open] + \
                             [str(x.get("strategy_tag") or bts.STRATEGY_TAG) for x in _pend_now]
                sigs, _slot_dropped = bts.limit_rule_slots(sigs, _open_tags, cfg.get("rule_slots"))
                if _slot_dropped:
                    info["slot_dropped"] = [{"symbol": d_[0]["symbol"], "why": d_[1]} for d_ in _slot_dropped]
                    print(f"[bt_nightly] 規則名額上限擋下 {len(_slot_dropped)} 檔｜{_slot_dropped[0][1]}")
            except Exception as _e_slot:
                print(f"[bt_nightly] 規則名額上限處理失敗，本次不套用：{type(_e_slot).__name__}: {_e_slot}")
                if _snap:
                    _snap.fail_open("rule_slots", _e_slot)
        picked = bts.pick_new_entries(sigs, n_open, int(cfg["k_slots"]),
                                      max(0, int(cfg["max_new_per_day"]) - _already_today), recently)
        ins = []
        for s in picked:
            px = float(s["ref_close"])
            _scale = 1.0
            try:
                if cfg.get("vol_sizing"):
                    import risk_budget as _rb2
                    _scale = _rb2.vol_scale(_rb2.annualized_vol(list(uprices[s["symbol"]]["Close"])), cfg)
            except Exception:
                _scale = 1.0
            shares = round(notional * _scale / (px * 1000), 4)
            ins.append({
                "symbol": s["symbol"], "name": names.get(s["symbol"]) or s["symbol"], "side": "long",
                "entry_date": s["signal_date"], "entry_price": round(px, 2), "shares": shares,
                "capital": round(shares * px * 1000, 0),
                "def_line": round(px * (1 - bts.sl_for(cfg, s.get("rule"))), 2), "take_profit": round(px * (1 + tp), 2),
                "status": "pending", "trigger_source": bts.TRIGGER_SOURCE, "trade_type": bts.TRADE_TYPE,
                "strategy_tag": s.get("rule") or bts.STRATEGY_TAG,
                "select_reason": (
                    (f"回測規則：查9 爆量(量比≥{cfg['pb_vol_ratio']:g})＋3日回檔≥{int(cfg['pb_drop3']*100)}%｜"
                     if s.get("rule") == bts.RULE_PULLBACK else
                     (f"舊評分修復版：評分{(s.get('old') or {}).get('score')}"
                      f"（不扣追高後{(s.get('old') or {}).get('score_nochase')}）｜{(s.get('old') or {}).get('reasons') or ''}｜"
                      if s.get("rule") == bts.RULE_OLDSCORE else
                     f"回測規則：營收動能（{s.get('rev_ym')}營收 年增{_pct_s((s.get('rev') or {}).get('yoy'))}"
                      f"／累計3月年增{_pct_s((s.get('rev') or {}).get('yoy3'))}／月增{_pct_s((s.get('rev') or {}).get('mom'))}"
                      f"{'／創12個月新高' if (s.get('rev') or {}).get('new_high') else ''}）｜"
                      if s.get("rule") == bts.RULE_REVENUE else
                     f"回測規則：穿山惡龍 MA{cfg['ma_n']}／前漲≥{int(cfg['rally_min']*100)}%｜"
                     f"大盤寬度{(s['breadth'] or 0)*100:.0f}%（門檻{int(cfg['breadth_min']*100)}%）｜"))
                    + (f"均線分數{s['score15']:.0f}/15｜" if s.get("rule") != bts.RULE_OLDSCORE else "")
                    + f"隔日開盤進場，停利{int(tp*100)}%／停損{int(round(bts.sl_for(cfg, s.get('rule'))*100))}%／最長{hold}日"
                    + (f"｜族群：{s['sector']}（回測閘門：{s['gate']}）" if s.get("sector") else "")),
            })
        if ins and _fc:
            try:
                _before_fc = len(ins)
                ins = _rgt.dedupe_pending(sb, bts.TRADE_TYPE, ins, as_of_s)
                _keep_fc = {r_["symbol"] for r_ in ins}
                picked = [s_ for s_ in picked if s_["symbol"] in _keep_fc or s_["symbol"] in _already_syms]
                if len(ins) < _before_fc:
                    print(f"[bt_nightly] 送單前去重：略過 {_before_fc - len(ins)} 檔同訊號日已存在的 pending")
            except Exception as _e_dd:
                print(f"[bt_nightly] 送單前去重讀取失敗，fail-closed 不建單：{type(_e_dd).__name__}")
                ins, picked = [], []
                _unknown_list = ["pending_dedupe_unknown(" + ("PENDING_DATA_INVALID" if isinstance(_e_dd, _rgt.PendingDataInvalid)
                                                              else "DB_READ_FAILED") + ")"]
        if ins:
            sb.table("system_portfolio").insert(ins).execute()
    else:
        print(f"[bt_nightly] as_of={as_of_s} ≠ 預期 {expected_s}，不產生新訊號")

    # 【2026-10-07 修】保險重跑（冪等）時，新掛單 = 0，原本會把先前同一訊號日的 picked 覆蓋成空，
    # 畫面顯示「今日新掛單 0」但其實有掛。改成：同一訊號日 → 先前已掛出的單（從模擬倉 pending + 上次紀錄）與本次合併。
    _picked_syms = list(dict.fromkeys([str(x) for x in _already_syms] + [s["symbol"] for s in picked]))
    try:
        _prev_raw = get_config(sb, "bt_last_scan", "")
        _prev = _prev_raw if isinstance(_prev_raw, dict) else (json.loads(_prev_raw) if isinstance(_prev_raw, str) and _prev_raw.strip() else {})
        if isinstance(_prev, dict) and _prev.get("as_of") == as_of_s:
            _picked_syms = list(dict.fromkeys([str(x) for x in (_prev.get("picked") or [])] + _picked_syms))
    except Exception as _pe:
        print(f"[bt_nightly] 讀取上次 bt_last_scan 失敗（不影響本次）：{type(_pe).__name__}: {_pe}")
    _setcfg(sb, "bt_last_scan", json.dumps({
        "as_of": as_of_s, "run_date": run_date, "breadth": info.get("breadth"), "gated": info.get("gated"),
        "n_scanned": info.get("n_scanned"), "n_candidates": info.get("n_candidates"),
        "by_rule": info.get("by_rule") or {},
        "picked": _picked_syms, "open_after": len(still_open) + len(picked),
        "universe": len(uprices), "ts": datetime.now(timezone.utc).isoformat(),
        "regime": info.get("regime"), "regime_dropped": len(info.get("regime_dropped") or []),
        "cap_dropped": len(info.get("cap_dropped") or []), "breaker": info.get("breaker") or "",
    }, ensure_ascii=False))

    _b = info.get("breadth")
    gate_status = "gated" if info.get("gated") else "normal"
    _br = info.get("by_rule") or {}
    note = (f"訊號日{as_of_s}｜寬度{'-' if _b is None else f'{_b:.0%}'}（門檻{int(cfg['breadth_min']*100)}%）"
            f"{'→大盤偏弱，穿山惡龍今日停手' if info.get('gated') else ''}｜掃描{info.get('n_scanned')}檔、候選{info.get('n_candidates')}"
            f"（穿山惡龍{_br.get('chuan_e_ma60_40', 0)}／爆量回檔{_br.get(bts.RULE_PULLBACK, 0)}／營收動能{_br.get(bts.RULE_REVENUE, 0)}／舊評分修復版{_br.get(bts.RULE_OLDSCORE, 0)}）、"
            f"{('盤勢閘門擋下' + str(len(info.get('regime_dropped') or [])) + '檔、') if info.get('regime_dropped') else ''}"
            f"{('族群閘門擋下' + str(len(info.get('gate_dropped') or [])) + '檔、') if info.get('gate_dropped') else ''}"
            f"{('同族群上限擋下' + str(len(info.get('cap_dropped') or [])) + '檔、') if info.get('cap_dropped') else ''}"
            f"{('🛑熔斷中、') if info.get('breaker') else ''}"
            f"新掛單{len(picked)}｜成交{len(entered)}、出場{len(closed_msgs)}、取消{cancelled}｜持倉{len(still_open)}")
    if _snap:
        _snap.mark("info", info)
        _snap.mark("picked", lambda: [{"symbol": s_["symbol"], "rule": s_.get("rule")} for s_ in picked])
        _snap.mark("counts", lambda: {"entered": len(entered), "closed": len(closed_msgs), "cancelled": cancelled,
                                      "open_after": len(still_open) + len(picked)})
    if _unknown_list:
        def _claim_fc(k_, v_):
            if get_config(sb, f"bt_unknown_{k_}", ""):
                return False
            _setcfg(sb, f"bt_unknown_{k_}", v_)
            return True
        _io_fc = dict(claim=_claim_fc, read_state=lambda k_: get_config(sb, f"bt_unknown_{k_}", ""),
                      write_state=lambda k_, v_: _setcfg(sb, f"bt_unknown_{k_}", v_),
                      send=lambda t_: bool(_tg_send_telegram(t_)[0]))
        _fin = _rgt.finish_unknown(sb, signal_date=as_of_s, run_date=run_date, unknown=_unknown_list, marker_fn=bt_build_marker,
                                   parse_marker=bt_parse_marker, recent_runlog=_bt_recent_runlog, log=_log_raw, io=_io_fc,
                                   run_id=_bt_run_id(), run_attempt=os.environ.get("GITHUB_RUN_ATTEMPT") or "1",
                                   trigger=(_ctx or {}).get("trigger") or "", dry=dry)
        note += f"｜🧱風控無法判定（第{_fin['attempt_no']}次）：{'、'.join(_unknown_list)}"
    else:
        _log(sb, "bt_nightly", run_date, len(picked), len(entered) + len(closed_msgs), gate_status, note)
    lines = [f"🐉 [{run_date}] 回測規則夜間作業（穿山惡龍 MA{cfg['ma_n']}＋爆量回檔＋營收動能＋舊評分修復版）", note]
    _rgi = info.get("regime") or {}
    if _rgi.get("flags_true") is not None and info.get("regime_dropped"):
        lines.append("🌡️ 盤勢閘門：" + info["regime_dropped"][0].get("note", "") + f"（擋下 {len(info['regime_dropped'])} 檔，歷史上這種盤勢該規則勝率不到 5 成）")
    if picked:
        lines.append("📌 明日開盤進場名單（每檔約 {:,} 元）：".format(int(notional)))
        for s in picked:
            _lh = bts.limit_hint(s.get("rule"), s["ref_close"])
            lines.append(f"  {s['symbol']} {names.get(s['symbol']) or ''}｜{({bts.RULE_PULLBACK: '爆量回檔', bts.RULE_REVENUE: '營收動能', bts.RULE_OLDSCORE: '舊評分修復版'}).get(s.get('rule'), '穿山惡龍')}｜收盤 {s['ref_close']:.2f}｜"
                         f"停利≈{s['ref_close']*(1+tp):.2f} 停損≈{s['ref_close']*(1-bts.sl_for(cfg, s.get('rule'))):.2f}"
                         + (f"｜若自己下單可掛限價≈{_lh:.2f}（收盤-2%，回測約5成成交、成交單期望較高；沒成交不追）" if _lh else ""))
    if entered:
        lines.append("✅ 今日開盤成交：" + "、".join(entered))
    if closed_msgs:
        lines.append("🏁 出場：" + "、".join(closed_msgs))
    if picked or entered or closed_msgs:
        _notify("\n".join(lines))
    print("\n".join(lines))
    if dry:
        # 乾跑結果寫進私有表 ui_selftest_reports（Actions 日誌是公開的，且工具讀不到，所以結果走私有 Supabase）
        try:
            _real_sb.table("ui_selftest_reports").insert({
                "run_id": f"bt_nightly_dry_{run_date}", "summary": "bt_nightly_dry",
                "report": {"as_of": as_of_s, "expected": expected_s, "info": info, "universe": len(uprices),
                           "downloaded": len(prices), "candidates": [
                               {k: s_.get(k) for k in ("symbol", "ref_close", "score15", "rule", "rev")} for s_ in sigs[:30]],
                           "picked": [s_["symbol"] for s_ in picked], "open_holds": len(still_open),
                           "pending_before": len(pend), "note": note},
            }).execute()
        except Exception as e:
            print(f"[bt_nightly] 乾跑結果寫入 ui_selftest_reports 失敗：{type(e).__name__}: {e}")
    return {"status": "ok", "as_of": as_of_s, "picked": len(picked), "entered": len(entered),
            "closed": len(closed_msgs), "open": len(still_open)}


def stage_diag_signal_parallel(sb):
    """【2026-10-05 診斷】驗證 stage_signal 的並行評分：同一批 N 檔(預設 60)先序列再並行各算一次，
    比對分數是否一致(盤中現價會變動，所以容許極少數不同)並量測加速比。結果寫私有 ui_selftest_reports。"""
    _info_rows = fetch_taiwan_stock_info_raw()
    listed_codes = fetch_listed_only_codes(_info_rows)
    pool, _raw = get_scan_pool(sb, listed_codes)
    n = int(os.environ.get("DIAG_N") or "60")
    import random as _rnd
    _rnd.seed(7)
    sample = _rnd.sample(list(pool), min(n, len(pool)))
    fn = lambda _s: compute_full_signal_for(_s, sb=sb)
    t0 = time.time(); seq = _parallel_map(fn, sample, max_workers=1); t_seq = time.time() - t0
    t0 = time.time(); par = _parallel_map(fn, sample, max_workers=int(os.environ.get("SIGNAL_MAX_WORKERS") or "6")); t_par = time.time() - t0
    diffs, none_s, none_p, exc_p = [], 0, 0, 0
    for (sym, a, ea), (_, b, eb) in zip(seq, par):
        if eb is not None:
            exc_p += 1
        if a is None:
            none_s += 1
        if b is None:
            none_p += 1
        if a and b and (a.get("score") != b.get("score")):
            diffs.append({"symbol": sym, "seq": a.get("score"), "par": b.get("score"),
                          "price_seq": a.get("price"), "price_par": b.get("price")})
    rep = {"n": len(sample), "t_seq_sec": round(t_seq, 1), "t_par_sec": round(t_par, 1),
           "speedup": round(t_seq / t_par, 2) if t_par else None, "none_seq": none_s, "none_par": none_p,
           "exceptions_par": exc_p, "score_diffs": diffs[:20], "n_diffs": len(diffs)}
    print(f"[diag_signal_parallel] {json.dumps(rep, ensure_ascii=False)}")
    try:
        sb.table("ui_selftest_reports").insert({"run_id": "diag_signal_parallel", "summary": "diag_signal_parallel",
                                                "report": rep}).execute()
    except Exception as e:
        print(f"[diag_signal_parallel] 寫入報告失敗：{type(e).__name__}: {e}")


BUNDLE_STAGES = {
    # 【2026-10-05 Actions 用量控制】每個 GitHub job 至少計 1 分鐘(含約 20 秒啟動/裝套件)，收盤後這幾個輕量階段原本各開一個 job。
    # 合併後依序在同一個 job 內執行（每個子階段仍走 _dispatch_stage：時窗守門/休市日略過/各自的 system_run_log 都不變）。
    "bundle_evening": ["taiex_close_sync", "official_open_data_sync", "market_derivs_sync", "disposal_watch", "portfolio_value_snapshot", "nightly_analysis_report",
                       "industry_rotation_scan", "compute_industry_leaders", "etf_dividend_sync", "etf_twse_scan", "etf_issuer_scan", "etf_composition", "etf_price_sync", "ex_div_fill_sync", "etf_gap_probe", "news_collect", "factor_card_shadow", "mops_gap_measure", "finmind_quota_probe"],
    "bundle_late": ["taiex_close_sync", "trust_est_sync", "health", "cleanup_test_residue", "data_health_check", "db_maintenance", "strategy_monitor", "news_collect", "finmind_quota_probe"],
}


def stage_bundle(sb, bundle_name):
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    subs = BUNDLE_STAGES[bundle_name]
    ok, failed, secs = [], [], {}
    for name in subs:
        t0 = time.time()
        try:
            _dispatch_stage(sb, argparse.Namespace(stage=name, mops_year_roc=None, mops_season=None))
            ok.append(name)
        except Exception as e:  # noqa: BLE001  一個子階段失敗不影響後面的
            failed.append(name)
            import traceback as _tb
            _txt = f"{type(e).__name__}: {e}\n\n{_tb.format_exc()}"
            print(f"[{bundle_name}] 子階段 {name} 失敗：{_txt[:600]}")
            try:
                set_config(sb, f"stage_crash_{name}", _txt[:8000])
            except Exception:
                pass
        secs[name] = round(time.time() - t0, 1)
    note = (f"子階段 {len(ok)}/{len(subs)} 完成" + (f"；失敗：{','.join(failed)}" if failed else "")
            + "｜耗時(秒) " + "、".join(f"{k}={v}" for k, v in secs.items()))
    _log_stage_run(sb, bundle_name, run_date, len(subs), len(ok), "normal" if not failed else "partial", note)
    if failed:
        notify_telegram(f"⚠️ [{run_date}] {bundle_name} 有子階段失敗：{', '.join(failed)}（其餘已完成）")
    if bundle_name == "bundle_late":
        _tg_daily_digest(sb, run_date)


def classify_gate_mode(sox_pct, tsm_pct, twii_bull):
    """
    【V160 R43 新增】三態總經閘門的純判斷邏輯，抽成獨立函式方便測試
    （不牽涉網路/Supabase/Telegram，單純的分類規則）。

    回傳 (mode, mode_zh, note)。mode 是給程式判斷用的英文代碼
    ('panic'/'hedge'/'bull')，mode_zh/note 是給人看的中文說明。
    """
    _sox_disp = f"{sox_pct:+.1f}%" if sox_pct is not None else "無資料"
    _tsm_disp = f"{tsm_pct:+.1f}%" if tsm_pct is not None else "無資料"

    if (sox_pct is not None and sox_pct <= -2.0) or (tsm_pct is not None and tsm_pct <= -2.5):
        return "panic", "🚨 恐慌熔斷", f"費半{_sox_disp}／TSM ADR{_tsm_disp}——今日0多單，只執行做空候選"
    elif sox_pct is not None and -2.0 < sox_pct <= -0.5 and not twii_bull:   # 【2026-10-07 修】原 -1.9 下界讓 -2.0~-1.9 之間的值掉進『多頭順風』
        return "hedge", "🟡 對沖模式", f"費半{_sox_disp}且大盤破20MA——做多/做空各50%資金建倉"
    else:
        return ("bull", "🟢 多頭順風",
                f"費半{_sox_disp}，大盤{'站上' if twii_bull else '破'}20MA——100%執行做多候選")


def stage_gate(sb):
    """
    8:55 總經閘門（R43 三態版，取代原本的binary暫緩/照常）。

    三態判斷（跟總指揮官確認過的規格，實際分類邏輯見 classify_gate_mode）：
      🚨 恐慌熔斷：費半跌幅<=-2.0% 或 TSM ADR跌幅<=-2.5%
                  → 今天0多單，只執行做空Top N候選
      🟡 對沖模式：費半跌幅落在 -0.5%~-1.9% 且 大盤跌破20MA
                  → 做多/做空各佔50%資金建倉
      🟢 多頭順風：以上皆非（美股平穩或上漲，或大盤仍站上20MA）
                  → 100%執行做多Top N候選，凍結做空清單

    判斷結果寫進 system_config（today_gate_mode/today_gate_date），
    13:00-13:20的尾盤進場階段會讀回來決定要執行哪些候選。存日期是防呆：
    如果哪天這個階段沒跑成功、尾盤階段讀到的是舊日期的值，能夠察覺不對勁
    而不是誤用昨天的判斷。

    這一版不再把pending標記halted——「要不要進場、進場比例多少」交給尾盤
    階段依三態模式執行，這裡的職責單純是「判斷今天是哪一態」。
    """
    import yfinance as yf
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")

    # 【R98續新增，總指揮官指示：最徹底解法，換成有API key的正式資料源，
    # 不受Streamlit Cloud/GitHub Actions共享IP被Yahoo限流影響】
    #
    # 【嚴重性說明，這是本次修復的核心動機】這支函式原本完全靠yfinance、
    # 沒有快取、沒有備援——一旦Yahoo限流剛好發生在台灣08:55判斷時刻，
    # sox_pct/tsm_pct會靜默變成None，而classify_gate_mode()的判斷條件是
    # 「is not None and <= 門檻」，None永遠無法觸發panic/hedge，系統會
    # 悄悄地當作「隔夜平穩」正常下單——即使費半/TSM ADR當晚真的重挫，
    # 完全沒有錯誤提示、沒有人會發現。這比網頁HUD顯示問題嚴重得多，因為
    # 這裡直接控制真實下單決策(today_gate_mode)。
    #
    # 修法：SOX用SOXX ETF代理、TSM用原生代號，都先查Finnhub(金鑰綁帳號，
    # 不受IP限流)，查不到才退回原本的yfinance(向下相容，FINNHUB_TOKEN
    # 沒設定時行為不變)。SOXX對SOX指數的追蹤誤差極小(遠低於這裡用的
    # -2.0%/-1.9%~-0.5%門檻級距)，用來做這種級距式風控判斷完全足夠。
    _finnhub_token = (os.environ.get("FINNHUB_TOKEN") or "").strip()

    def _pct_change(sym, finnhub_sym=None):
        if finnhub_sym and _finnhub_token:
            q = fetch_finnhub_quote(finnhub_sym, _finnhub_token)
            # 【R98續2新增，總指揮官指示：Finnhub限流追蹤監控】不管成功失敗
            # 都記一筆，之後查data_source_health_log表就能看到Finnhub這幾天
            # 是否真的不再被限流，不用人工盯著看。
            try:
                sb.table("data_source_health_log").insert({
                    "log_date": run_date, "source": "finnhub", "symbol": finnhub_sym,
                    "ok": bool(q.get("ok")), "fallback_used": not bool(q.get("ok")),
                    "note": f"stage_gate SOX/TSM查詢" + (f"｜失敗原因：{q.get('error', '')}"
                                                        if not q.get("ok") else ""),
                }).execute()
            except Exception as _e:
                print(f"[stage_gate-監控] 寫入data_source_health_log失敗（不影響判斷本身）：{_e}")
            if q.get("ok") and q.get("pc"):
                return round(q["dp"], 4)
            print(f"[stage_gate-診斷] Finnhub查{finnhub_sym}失敗或無資料，退回yfinance查{sym}。")
        try:
            hist = yf.Ticker(sym).history(period="5d", timeout=8, auto_adjust=False).dropna(subset=["Close"])  # 報價：盤勢退回查價，用看盤實際收盤/前收
            if len(hist) >= 2:
                prev, cur = float(hist["Close"].iloc[-2]), float(hist["Close"].iloc[-1])
                return (cur - prev) / prev * 100 if prev else None
        except Exception as e:
            print(f"[stage_gate-診斷] {sym} 漲跌幅查詢失敗：{type(e).__name__}: {e}")
        return None

    sox_pct = _pct_change("^SOX", finnhub_sym="SOXX")
    tsm_pct = _pct_change("TSM", finnhub_sym="TSM")

    # 大盤是否站上20MA——【R98續2改為FinMind優先】原本純yfinance ^TWII、
    # 無備援，是Finnhub整合那輪修完SOX/TSM後仍未處理的殘餘風險，見
    # fetch_taiex_ma20_bull_status()完整說明。FinMind失敗才退回yfinance，
    # 抓不到時保守假設站上20MA(不主動觸發對沖/熔斷)，避免資料源問題誤殺
    # 原本該執行的多單。
    twii_bull = fetch_taiex_ma20_bull_status()
    try:
        sb.table("data_source_health_log").insert({
            "log_date": run_date, "source": "finmind_taiex", "symbol": "TAIEX",
            "ok": twii_bull is not None, "fallback_used": twii_bull is None,
            "note": "stage_gate TAIEX 20MA查詢",
        }).execute()
    except Exception as _e:
        print(f"[stage_gate-監控] 寫入data_source_health_log失敗（不影響判斷本身）：{_e}")
    if twii_bull is None:
        print("[stage_gate-診斷] FinMind查TAIEX 20MA失敗，退回yfinance ^TWII。")
        twii_bull = True
        try:
            hist = yf.Ticker("^TWII").history(period="2mo", timeout=8, auto_adjust=True).dropna(subset=["Close"])  # 技術：大盤 20MA 濾網用還原價
            if len(hist) >= 20:
                close = float(hist["Close"].iloc[-1])
                ma20 = float(hist["Close"].tail(20).mean())
                twii_bull = close >= ma20
        except Exception as e:
            print(f"[stage_gate-診斷] TWII大盤位階查詢失敗，保守假設站上20MA："
                  f"{type(e).__name__}: {e}")

    mode, mode_zh, note = classify_gate_mode(sox_pct, tsm_pct, twii_bull)

    set_config(sb, "today_gate_mode", mode)
    set_config(sb, "today_gate_date", run_date)

    sb.table("system_run_log").insert({
        "run_date": run_date, "stage": "gate", "picked_count": 0, "executed_count": 0,
        "gate_status": mode, "note": note,
    }).execute()
    notify_telegram(f"{mode_zh} [{run_date}] 總經閘門\n{note}")


def stage_nightly_analysis_report(sb):
    """
    【R98續80新增，總指揮官指示：隔夜自動分析報告系統】收盤後自動跑
    一輪深入分析(延續這輪對話「排程買賣勝率低」的分析主題)，寫進
    nightly_analysis_report表——網頁端會用限時窗口的方式呈現(隔天
    08:30前可見，過了就自動隱藏，除非總指揮官手動按「加入永久保存」)，
    刻意跟總指揮官自己手動查詢的區塊完全分開，不會混在一起。

    這是第一版內容：波段勝率統計(依方向/出場原因分類)——之後如果
    總指揮官想擴充其他每晚都想看的分析項目，在這支函式裡新增更多
    _sections.append(...)即可，不用改動UI呈現邏輯(UI是通用的、逐筆
    顯示section_title+content_markdown)。
    """
    # 【R98續120修復，跟隔夜自動掃描(stage_overnight_scan)同一套修法】
    # 這裡的run_date一樣是「隔天08:30前限時顯示」這個UI設計的基礎，一樣
    # 有被GitHub Actions排程延遲到隔天凌晨、導致多顯示一整天的風險——
    # 目前查production log這支還沒真的被延遲到跨過午夜，但架構上的
    # 風險跟stage_overnight_scan完全一樣，趁這次一起先期修掉，不等它
    # 真的發生才處理。
    _now_for_report = datetime.now(TAIPEI_TZ)
    if _now_for_report.hour < 6:
        run_date = (_now_for_report - timedelta(days=1)).strftime("%Y-%m-%d")
    else:
        run_date = _now_for_report.strftime("%Y-%m-%d")
    _sections = []

    try:
        rows = _wc.sb_fetch_all(lambda: sb.table("system_portfolio").select(
            "id,side,trade_type,exit_reason,realized_roi,realized_pnl,entry_price,exit_price,entry_date,exit_date")
               .eq("status", "closed").order("id"))   # 【2026-10-07】分頁，避免超過 1000 列默默少算
        import ledger_stats as _ls   # 【R71】與網頁同一套排除規則（假單、影子單）；只影響這份報告的顯示
        _net, _missing = _ls.net_split(_ls.performance_rows(rows))   # 【R72】勝率與平均報酬一律扣成本
        df = pd.DataFrame(_net)
        if not df.empty:
            _lines = ["**波段勝率總覽（依方向分類，扣成本）**\n"]
            if _missing:
                _lines.append(f"未納入：{_ls.missing_note(_missing)}\n")
            _lines.append("| 方向 | 樣本數 | 勝率 | 平均報酬 |")
            _lines.append("|---|---|---|---|")
            for side in ['long', 'short']:
                sub = df[(df['side'] == side) & (df['trade_type'] == 'swing')]
                if len(sub) == 0:
                    continue
                win_rate = (sub['realized_roi'] > 0).mean() * 100
                avg_roi = sub['realized_roi'].mean()
                _side_zh = '做多' if side == 'long' else '做空'
                _lines.append(f"| {_side_zh} | {len(sub)} | {win_rate:.1f}% | {avg_roi:+.2f}% |")
            _sub_bt = df[df['trade_type'] == 'swing_bt']
            if len(_sub_bt) > 0:
                _lines.append(f"| 🐉 回測規則做多(帳面已扣) | {len(_sub_bt)} | "
                              f"{(_sub_bt['realized_roi'] > 0).mean() * 100:.1f}% | {_sub_bt['realized_roi'].mean():+.2f}% |")

            _lines.append("\n**依出場原因分類（做多波段）**\n")
            _lines.append("| 出場原因 | 樣本數 | 平均報酬 |")
            _lines.append("|---|---|---|")
            long_swing = df[(df['side'] == 'long') & (df['trade_type'] == 'swing')]
            _reason_zh = {'ma_break': '跌破均線', 'hard_stop': '空單硬性停損', 'morning_spike_exit': '早盤衝高',
                         'take_profit': '達到停利', 'stop_loss': '觸發停損',
                         'resistance_reached': '觸及壓力(布林上緣)',
                         'time_stop': '時間停損'}
            for reason, grp in long_swing.groupby('exit_reason'):
                _lines.append(f"| {_reason_zh.get(reason, reason)} | {len(grp)} | "
                              f"{grp['realized_roi'].mean():+.2f}% |")

            # 【R98續79時間停損機制上線後的成效追蹤】特別標注，讓總指揮官
            # 每晚都能看到這個新機制實際攔到多少筆、效果如何，不用自己
            # 另外查資料庫。
            time_stop_rows = long_swing[long_swing['exit_reason'] == 'time_stop']
            if len(time_stop_rows) > 0:
                # 對照組數字即時由資料算出（原本寫死-1.51%，樣本增加後早已不符實況）
                _ctrl = long_swing[long_swing['exit_reason'] == 'ma_break']['realized_roi']
                _ctrl_txt = (f"對照組跌破均線(ma_break)平均{_ctrl.mean():+.2f}%（{len(_ctrl)}筆）"
                             if len(_ctrl) > 0 else "目前沒有跌破均線的對照樣本")
                _lines.append(f"\n⏱️ 時間停損機制目前已攔截{len(time_stop_rows)}筆，"
                              f"平均報酬{time_stop_rows['realized_roi'].mean():+.2f}%"
                              f"（{_ctrl_txt}，時間停損的數字愈比對照組接近0或轉正代表機制有效）。")

            _sections.append(("📊 波段勝率分析", "\n".join(_lines)))
    except Exception as e:
        print(f"[隔夜分析報告] 勝率統計區塊失敗：{type(e).__name__}: {e}")

    if not _sections:
        print(f"[{run_date}] 隔夜分析報告：這次沒有產出任何區塊(可能資料不足)，不寫入。")
        return

    try:
        for title, content in _sections:
            sb.table("nightly_analysis_report").insert({
                "run_date": run_date, "section_title": title, "content_markdown": content,
            }).execute()
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "nightly_analysis_report", "picked_count": len(_sections),
            "executed_count": len(_sections), "gate_status": "normal",
            "note": f"產出{len(_sections)}個分析區塊，隔天08:30前在網頁端可見",
        }).execute()
        print(f"[{run_date}] 隔夜分析報告：已產出{len(_sections)}個區塊。")
    except Exception as e:
        print(f"[隔夜分析報告] 寫入失敗：{type(e).__name__}: {e}")


def _sanitize_for_json(obj):
    """
    【R98續94新增，總指揮官指示Continue，找到隔夜自動掃描除錯循環的
    真正根因】遞迴清理字典/清單裡的inf/-inf/NaN，替換成None，讓結果
    能被標準JSON安全序列化。

    真實測試抓到的錯誤：ValueError: Out of range float values are not
    JSON compliant——card裡某個浮點數是inf或NaN(很可能是vol_ratio這類
    除法運算，分母剛好是0時產生的)。原本用json.loads(json.dumps(card,
    default=str))想清理，但Python的json模組預設(allow_nan=True)對
    inf/NaN輸出的是"Infinity"/"NaN"這種非標準token，json.loads()能
    讀回來但變回的還是float('inf')，沒有真正被清除——之後postgrest
    client用更嚴格的標準JSON編碼器(httpx內部的json_dumps)序列化HTTP
    request body時，才會在這裡真正炸開，這正是這次除錯循環反覆抓不到
    線索的根因(因為json.dumps/json.loads這兩步本身不會拋出任何例外，
    問題要等到更後面的HTTP層才會爆出來)。
    """
    if isinstance(obj, dict):
        return {k: _sanitize_for_json(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_sanitize_for_json(v) for v in obj]
    elif isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    else:
        return obj


def stage_overnight_scan(sb):
    """
    【R98續83新增，總指揮官指示：把網頁端「查X」全市場掃描指令排程
    自動化】原本這是網頁端手動觸發的功能——總指揮官要求收盤後(三大
    法人買賣表21:30才有最新資料，這裡排在22:15緩衝充足)自動排程執行，
    隔天早上08:50前限時顯示，不跟總指揮官自己手動查詢的區塊混在一起。

    技術路徑：evaluate_scan_conditions()/evaluate_single_condition()
    (查X判斷邏輯本體)已經在warroom_core.py共用層，排程端能直接使用。
    但排程端的compute_full_signal_for()原本只回傳symbol/price/score/
    gain等基本欄位，缺少查X判斷需要的t_buy/f_buy/rev_yoy/landmine等
    ——這輪已經確認這些其實函式內部早就算好了，只是沒被保留在回傳值
    裡，已經在R98續83這次一併補上。

    掃描池+margin_diff/dividend_yield這兩個原本compute_full_signal_
    for沒有的欄位，改用twse_market_snapshot全市場快照表一次取得
    (這張表本身就有這些欄位，不用額外抓)，依trading_value成交值排序
    取前N檔當掃描池，跟網頁端「依成交值排序取最值得看的N檔」同一個
    設計精神。

    【誠實揭露，第一版已知限制】kdj_str/k_val/is_first_red/is_
    yesterday_strong/detected_patterns/value_score這幾個欄位依然
    沒有計算(需要更深入的K棒型態辨識，工程量較大)，依賴這些欄位的
    查X條件在這次掃描不會命中——這不是bug，是刻意的分階段範圍，之後
    視需要再擴充。
    """
    # 【R98續120修復，總指揮官反映「隔夜自動掃描標示08:50前限時顯示，
    # 但盤中甚至到傍晚都還看得到」，查production DB實測證實根因】設計
    # 意圖是22:15觸發、代表「昨晚收盤後」的掃描。但直查system_run_log發現
    # 這個22:15觸發常被GitHub Actions排程佇列延遲到隔天凌晨才真正執行
    # (實測抓到2026-09-08晚上那次延遲到2026-09-09 02:04才跑)——如果
    # 這裡繼續用datetime.now(TAIPEI_TZ)當下的日期當scan_date，run_date
    # 就會被記成「今天」(2026-09-09)而不是「昨晚」(2026-09-08)，跟畫面
    # 那條「scan_date+1天08:50」的顯示邏輯一起看，等於這批資料會多顯示
    # 一整個白天(從原本設計的09-09 08:50延後到09-10 08:50才消失)。
    #
    # 修法：如果實際執行時間落在凌晨(00:00~05:59)，視為「昨晚22:15那次
    # 延遲觸發」，run_date往前推一天，回歸「代表昨晚收盤後」這個原始
    # 設計意圖。已經查證過_fetch_snapshot_paged()本來就有「查不到今天
    # 快照，退回抓最新一筆存在日期」的備援邏輯，run_date往前推一天不會
    # 讓快照查詢找不到資料(甚至因為對得上實際存在的日期，會少走一次
    # 備援查詢)。凌晨0點~6點是保守的判斷窗口——正常盤中/傍晚的補跑
    # 不會落在這個時段，不會被誤判。
    _now_for_scan = datetime.now(TAIPEI_TZ)
    if _now_for_scan.hour < 6:
        run_date = (_now_for_scan - timedelta(days=1)).strftime("%Y-%m-%d")
        print(f"[隔夜自動掃描-診斷] 實際執行時間{_now_for_scan.strftime('%H:%M')}落在凌晨，"
              f"判定為前一晚22:15觸發被排程延遲，run_date記成{run_date}(不是今天的"
              f"{_now_for_scan.strftime('%Y-%m-%d')})，維持「隔天08:50前限時顯示」"
              f"的原始設計意圖。")
    else:
        run_date = _now_for_scan.strftime("%Y-%m-%d")
    # 【R98續83原始設定300，R98續90/91用5檔/50檔逐步測試排查】原本設
    # 300檔(跟網頁端「全市場掃描池大小」預設值同一量級)，但真實測試
    # 發現300檔規模會讓整個排程卡住(entry_check有紀錄、但之後完全沒
    # 有任何痕跡，連例外保護都沒被觸發)。逐步測試5檔→完全正常(card_
    # exception=0，matched=3)、50檔→完全正常(card_exception=0，
    # matched=32)，證實不是結構性bug，是「大規模並行任務」造成的資源
    # /超時限制(推測是ThreadPoolExecutor在300個並行任務規模下，某些
    # worker卡在沒有timeout保護的外部API呼叫上)。
    #
    # 【R98續92確定值】100檔是保守但務實的安全值——涵蓋成交值最高的
    # 100檔，已能捕捉大部分值得注意的訊號，不需要執著於複製網頁端的
    # 300檔規模。之後如果想涵蓋更多，應該改成類似MOPS回補的「多次
    # 觸發、批次累加」設計，不要貿然調高單次規模。
    # 【R98續92原本確定100檔，R98續96總指揮官指出重要盲點後推翻這個
    # 決定】原本的推論(300檔=ThreadPoolExecutor資源限制)是根據「執行
    # 時間異常短」這種間接線索猜測的，R98續94找到真正根因後才發現：
    # 300檔"卡住"很可能也是同一個inf/NaN序列化bug，只是規模越大踩到
    # 問題股票的機率越高，跟「規模造成資源限制」完全無關——這個結論
    # 下錯了方向。既然①inf/NaN已經在R98續94修復②insert已經改成逐筆
    # 處理(R98續96，不會再因為單一異常拖累全部)，沒有理由限制在100檔，
    # 改成涵蓋全市場(1088檔左右，這裡抓寬鬆一點的1200確保涵蓋)。
    SCAN_POOL_SIZE = 1200

    # 【R98續88新增，總指揮官指示Continue，這輪持續除錯到這一步】前面
    # 兩輪的log補強都完全沒有被觸發(system_run_log/system_config都
    # 沒有任何新紀錄，但也確認不是crash、不是Supabase連線問題——用
    # diag_custom_quote_check證實同時段Supabase寫入完全正常)。這代表
    # 問題可能發生在比「查詢掃描池」更早的地方，例如函式根本沒有被
    # 真正進入、或者在函式最開頭就已經有某種問題。這裡加一個無條件、
    # 函式一開始就立刻執行的log，不管後面發生什麼都會先留下這筆痕跡
    # ——這樣才能確定函式到底有沒有真的被呼叫到。
    try:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "overnight_scan_entry_check",
            "picked_count": 0, "executed_count": 0, "gate_status": "normal",
            "note": f"函式確實被呼叫，開始執行於{datetime.now(TAIPEI_TZ).strftime('%H:%M:%S')}",
        }).execute()
    except Exception as _entry_e:
        print(f"[隔夜自動掃描-進入檢查] 連這個都寫不進去：{type(_entry_e).__name__}: {_entry_e}")

    commands_list = ["查1.主升段突擊", "查2.魚頭慢伏支撐", "查3.價值投資與循環", "查4.投信作帳集團股",
                     "查5.籌碼外資霸王色", "查6.營收雙增", "查8.昨日強勢動能延續",
                     "查9.均線糾結爆量突破", "查10.籌碼沉澱量縮潛伏", "查11.高殖利率(≥4.5%)",
                     "查12.K線型態尋寶型", "查7.隔日沖漲停"]
    # 【2026-10-17 五點方案】查5、查10 回測無超額 → 移出隔夜掃描（規則保留在 warroom_core，戰卡仍可參考）
    commands_list = [c for c in commands_list if not any(c.startswith(x) for x in _wc.CMD_RETIRED)]
    # 【R98續97新增】查12需要的detected_patterns已經在compute_full_
    # signal_for()補上了，但evaluate_single_condition()對查12的判斷
    # 還需要selected_k_patterns這個「使用者想找哪種型態」的外部輸入
    # ——網頁端是互動選擇，排程端是自動、無人值守，這裡給一個合理的
    # 預設清單：看漲反轉/攻擊型態(長紅吞噬/紅三兵/低檔長紅)，這是
    # 「尋寶」這個查X條件本意最有意義的預設方向，找出值得注意的做多
    # 訊號，不是找看跌型態。
    DEFAULT_K_PATTERNS = ["長紅吞噬", "紅三兵", "低檔長紅"]

    # 【R98續110修正，深層系統檢視P2-4：情報雷達類條件持久化】原本這裡
    # 說「情報池是網頁端session_state概念，排程端沒有對應資料源，這次
    # 不納入」——查證後發現這個認知已經過時：intelligence_pool其實
    # 早就跟pinned_stocks/portfolio一樣，透過save_local_db_isolated()
    # 整包存進Supabase的user_state表(單筆JSONB，state_key固定為
    # "commander_main")，排程端一樣連得到Supabase，直接讀就好，不需要
    # 額外建置新的持久化機制。
    #
    # 動態組出查13+清單的邏輯，跟dashangdao.py主畫面那段完全一致
    # （每個情報來源各自一個查X編號＋滿足2個以上來源的黃金交叉），
    # 確保排程端跟網頁端手動查詢用同一套定義，不會兩邊看到不同結果。
    intel_pool = {}
    try:
        _us_res = (sb.table("user_state").select("state_value")
                  .eq("state_key", "commander_main").limit(1).execute())
        if _us_res.data:
            intel_pool = (_us_res.data[0].get("state_value") or {}).get("intelligence_pool", {}) or {}
    except Exception as _intel_e:
        print(f"[隔夜自動掃描-情報雷達] 讀取user_state失敗，本次掃描不含情報雷達類條件："
              f"{type(_intel_e).__name__}: {_intel_e}")

    _existing_sources = set(src for info in intel_pool.values()
                            if isinstance(info, dict) for src in info.get("sources", []))
    _intel_base_idx = 13
    for _src in sorted(_existing_sources):
        commands_list.append(f"查{_intel_base_idx}.情報雷達：{_src}")
        _intel_base_idx += 1
    if _existing_sources:
        commands_list.append(f"查{_intel_base_idx}.🏆情報黃金交叉")
    print(f"[隔夜自動掃描-情報雷達] intelligence_pool累積了{len(_existing_sources)}個不重複情報來源，"
          f"本次掃描{'有' if _existing_sources else '沒有'}納入查13+情報雷達類條件。")
    # 【說明保留】查7在整個系統裡本來就不存在(不是排程端排除的編號)。

    try:
        # 【R98續96修復，避免重蹈R98續46的覆轍】Supabase單次查詢有1000筆
        # 隱藏上限，全市場1088檔已經超過這個數字——如果只用.limit()不
        # 分頁，會漏掉排在後面的88檔，且不會有任何錯誤訊息，是「安靜」
        # 漏資料。改用.range()分頁抓取，不管股票總數未來增減到多少，
        # 都能確保真正涵蓋全部，不受這個隱藏上限影響。
        def _fetch_snapshot_paged(_trade_date):
            _rows, _offset, _page_size = [], 0, 1000
            while len(_rows) < SCAN_POOL_SIZE:
                _res = (sb.table("twse_market_snapshot").select("*")
                       .eq("trade_date", _trade_date).order("trading_value", desc=True)
                       .range(_offset, _offset + _page_size - 1).execute())
                _page_rows = _res.data or []
                _rows.extend(_page_rows)
                if len(_page_rows) < _page_size:
                    break
                _offset += _page_size
            return _rows[:SCAN_POOL_SIZE]

        snap_rows = _fetch_snapshot_paged(run_date)
        if not snap_rows:
            # 今天的快照可能還沒寫入，退回抓最新一筆存在的日期
            _latest = (sb.table("twse_market_snapshot").select("trade_date")
                      .order("trade_date", desc=True).limit(1).execute())
            if _latest.data:
                _fallback_date = _latest.data[0]["trade_date"]
                snap_rows = _fetch_snapshot_paged(_fallback_date)
        if not snap_rows:
            # 【R98續87新增，總指揮官指示Continue，這次找出「安靜失敗、
            # 完全沒留下任何可追蹤紀錄」的問題】原本這個分支只有print()，
            # GitHub Actions的原始log讀不到(先前多次確認過的已知限制)，
            # 導致這次執行1分35秒就異常快速結束、system_run_log完全沒有
            # 新紀錄，只能靠這次補強的log機制才追得到到底發生了什麼。
            # 一律寫進system_run_log，不管走到哪個分支都留下痕跡。
            print(f"[{run_date}] 隔夜自動掃描：twse_market_snapshot查無資料，本次略過。")
            try:
                sb.table("system_run_log").insert({
                    "run_date": run_date, "stage": "overnight_scan", "picked_count": 0,
                    "executed_count": 0, "gate_status": "error",
                    "note": "twse_market_snapshot查無資料(含fallback抓最新日期也失敗)，本次略過",
                }).execute()
            except Exception:
                pass
            return
    except Exception as e:
        import traceback
        _err_detail = f"{type(e).__name__}: {e}"
        print(f"[隔夜自動掃描] 查詢掃描池失敗：{_err_detail}\n{traceback.format_exc()}")
        try:
            sb.table("system_run_log").insert({
                "run_date": run_date, "stage": "overnight_scan", "picked_count": 0,
                "executed_count": 0, "gate_status": "error",
                "note": f"查詢掃描池失敗：{_err_detail}",
            }).execute()
        except Exception:
            pass
        return

    snap_by_symbol = {r["symbol"]: r for r in snap_rows}
    target_pool = list(snap_by_symbol.keys())
    print(f"[{run_date}] 隔夜自動掃描：掃描池{len(target_pool)}檔，開始平行計算訊號...")

    matched_results = {}   # symbol -> {matched_commands, score, name, price, card}

    # 【R98續85新增，總指揮官指示Continue，避免「0命中」掩蓋潛在問題】
    # 原本_scan_one內的except Exception: return None會吞掉任何例外，
    # 讓「compute_full_signal_for計算失敗」跟「真的沒有股票命中查X
    # 條件」這兩種完全不同的情況混在一起、看不出區別——如果是前者
    # (例如yfinance/FinMind大量失敗)，「0命中」看起來像正常結果，
    # 實際上是隱藏的系統性問題。加上這三個計數器，讓note欄位能誠實
    # 反映：到底是「掃了但真的沒有符合條件」，還是「掃描本身大量
    # 失敗」。
    _stats = {"card_ok": 0, "card_none": 0, "card_exception": 0}
    _stats_lock = threading.Lock()

    try:   # 【2026-10-17】大盤多空（加權>MA60），查7 用；取不到就不擋
        _bm = _mkt_bull_map(1)
        _OS_MKT_BULL = _bm[max(_bm)] if _bm else None
    except Exception:  # noqa: BLE001
        _OS_MKT_BULL = None

    def _scan_one(symbol):
        try:
            card = compute_full_signal_for(symbol, sb=sb)
            if not card:
                with _stats_lock:
                    _stats["card_none"] += 1
                return None
            with _stats_lock:
                _stats["card_ok"] += 1
                _stale = bool(card.get("price_stale") or card.get("hist_gap"))
                _stats["price_stale"] = _stats.get("price_stale", 0) + _stale
            if _stale:                        # 【R76】舊價不拿來比對查X條件
                return None
            _snap = snap_by_symbol.get(symbol, {})
            # 補上twse_market_snapshot才有的欄位，覆蓋掉預設值
            card["margin_diff"] = float(_snap.get("margin_diff") or 0.0)
            card["has_margin"] = _snap.get("margin_diff") is not None
            card["div_yield"] = _snap.get("dividend_yield")
            # 【R98續86緊急修復，真實測試抓到的隱藏系統性bug】用本地模擬
            # 找到確切原因：evaluate_single_condition()裡的card.get(key,
            # default)寫法，只在key「完全不存在」時default才會生效——
            # 如果key存在但值是None(這次card_snapshot裡value_score/k_val
            # 被我明確設成None，div_yield查真實資料時也可能是None)，
            # .get()會直接回傳None，不會用到default，導致int(None)/
            # float(None)這類轉換直接拋出TypeError。這正是300檔全部都
            # 「card計算成功、但緊接著100%拋出例外」的真正原因(查3的
            # value_score、查11的div_yield都踩到同樣的陷阱)。
            #
            # 修復：組裝完card後，過濾掉所有值是None的欄位再丟給
            # evaluate_single_condition()——這樣.get(key, default)的
            # 預設值機制才能正確發揮作用，不去動warroom_core.py的共用
            # 函式本身(那是網頁端也在用的，風險太高，這裡是排程端自己
            # 的責任範圍，在自己這邊過濾最安全)。
            card = {k: v for k, v in card.items() if v is not None}
            if _OS_MKT_BULL is not None:      # 【2026-10-17】查7 隔日沖漲停要看大盤多空
                card["mkt_bull"] = _OS_MKT_BULL
            # 【R98續110新增】這一檔的情報來源集合，供評估查13+情報雷達/
            # 黃金交叉條件用——之前這裡完全沒傳c_sources，intel radar
            # 類條件永遠判不通過(evaluate_single_condition對None的
            # c_sources優雅退回空集合，不會crash，但等於形同虛設)。
            _c_sources = set(intel_pool.get(symbol, {}).get('sources', [])) if isinstance(
                intel_pool.get(symbol), dict) else set()
            matched = [cmd for cmd in commands_list
                      if evaluate_single_condition(cmd, card, c_sources=_c_sources,
                                                   selected_k_patterns=DEFAULT_K_PATTERNS)]
            if matched:
                return (symbol, matched, card)
        except Exception as _e:
            with _stats_lock:
                _stats["card_exception"] += 1
            return None
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(_scan_one, sym) for sym in target_pool]
        # 【R98續98修正，總指揮官指示Continue，40分鐘還沒完成的異常
        # 現象——重新檢視發現剛才的修復方向不對】future.result(timeout=
        # X)只在future已經被as_completed()yield出來後才有意義；如果
        # as_completed()本身因為某個future永遠不完成而卡住(還沒yield
        # 出來)，根本不會進入迴圈內部，那個timeout形同虛設。真正需要
        # 保護的是as_completed()這個外層迭代本身——用timeout參數，
        # 整批全市場1088檔＋新增的KDJ/EPS查詢，正常情況下應該在10分鐘
        # 內能有顯著進度，這裡給20分鐘的整體上限，超過就不再等待剩下
        # 還沒完成的，直接用目前已經收集到的matched_results繼續往下
        # 走，不要讓少數卡住的worker拖累整個排程無限期不結束。
        try:
            for future in concurrent.futures.as_completed(futures, timeout=1200):
                try:
                    result = future.result(timeout=5)
                    if result:
                        symbol, matched, card = result
                        matched_results[symbol] = {
                            "matched_commands": matched, "score": card.get("score"),
                            "price": card.get("price"), "card": card,
                        }
                except Exception as _fut_e:
                    with _stats_lock:
                        _stats["card_exception"] += 1
                    print(f"[隔夜自動掃描] future.result()意外拋出例外："
                          f"{type(_fut_e).__name__}: {_fut_e}")
        except concurrent.futures.TimeoutError:
            _not_done = sum(1 for f in futures if not f.done())
            print(f"[隔夜自動掃描] as_completed()整體20分鐘超時，還有{_not_done}檔未完成，"
                  f"改用目前已收集到的{len(matched_results)}檔結果繼續往下走，不再等待。")

    # 【R98續90新增，無條件執行，確認有沒有真的走出ThreadPoolExecutor
    # 的with區塊】不管matched_results是空是滿，這裡都一定要寫進log，
    # 這樣才能100%確定執行流程真的走到這裡了。
    try:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "overnight_scan_pool_exit_check",
            "picked_count": len(matched_results), "executed_count": len(target_pool),
            "gate_status": "normal",
            "note": f"已走出ThreadPoolExecutor，matched={len(matched_results)}，"
                   f"stats={_stats}",
        }).execute()
    except Exception as _exit_check_e:
        print(f"[隔夜自動掃描-出口檢查] 連這個都寫不進去：{type(_exit_check_e).__name__}: {_exit_check_e}")

    if not matched_results:
        print(f"[{run_date}] 隔夜自動掃描：完成，今晚沒有任何股票命中查X條件。"
              f"成功算出card {_stats['card_ok']}檔／回傳None {_stats['card_none']}檔／"
              f"拋出例外 {_stats['card_exception']}檔。")
        try:
            sb.table("system_run_log").insert({
                "run_date": run_date, "stage": "overnight_scan", "picked_count": 0,
                "executed_count": len(target_pool), "gate_status": "normal",
                "note": f"掃描{len(target_pool)}檔，今晚無命中｜card計算成功{_stats['card_ok']}檔"
                       f"/回傳None {_stats['card_none']}檔/例外{_stats['card_exception']}檔"
                       f"（如果card計算成功數量偏低，代表可能是掃描本身有問題，不是真的無命中）",
            }).execute()
        except Exception as _final_e:
            # 【R98續89新增，總指揮官指示Continue，這是整個除錯循環最後
            # 一步】前面每一輪都確認了「不是這裡的問題」，逐步縮小範圍
            # 到只剩這個insert本身——但原本except Exception: pass把
            # 具體失敗原因完全吞掉，這裡改成寫進system_config，這樣
            # 不管下次卡在哪，都能看到確切原因，不用再繼續盲猜。
            import traceback
            _err_detail = f"{type(_final_e).__name__}: {_final_e}\n{traceback.format_exc()}"
            print(f"[隔夜自動掃描-最終insert失敗] {_err_detail}")
            try:
                set_config(sb, "overnight_scan_final_insert_error", _err_detail[:6000])
            except Exception:
                pass
        return

    try:
        rows_to_insert = []
        for symbol, info in matched_results.items():
            # 【R98續94補強】不只card_snapshot這個巢狀欄位需要清理，
            # score/price本身也是直接來自card，同樣可能是inf/NaN，
            # 整個row一起送進_sanitize_for_json()更保險，不要漏掉。
            rows_to_insert.append(_sanitize_for_json({
                "symbol": symbol, "scan_date": run_date,
                "matched_commands": info["matched_commands"], "score": info["score"],
                "name": symbol,   # 排程端沒有TW_STOCK_NAMES(網頁端專屬)，name欄位交給網頁端顯示時自己查對照表
                "price": info["price"],
                # 【2026-10-07 DB 瘦身】整份 card（約 1.4KB×每天約 900 檔）從來沒有任何程式讀取（網頁只讀 symbol/scan_date/
                # matched_commands/price/score/name），是 overnight_scan_results 佔 37MB 的主因。改只留 7 個摘要欄位（約 200B）。
                "card_snapshot": _slim_card_snapshot(info["card"]),
            }))
        # 【R98續96修復，總指揮官指出重要盲點】原本用單一巨大batch呼叫
        # upsert(rows_to_insert, ...)一次送出全部命中結果——問題是：只要
        # 命中結果裡有「任何一支」股票的資料還有問題(即使_sanitize_for_
        # json()已經清理了已知的inf/NaN，未來仍可能出現其他沒預期到的
        # 序列化問題)，整批insert就會全部失敗，不管掃描池是5檔還是
        # 1000檔都一樣。這正是R98續90~92時「300檔會卡住」的真正原因
        # (不是ThreadPoolExecutor資源限制，是同一個inf/NaN根因，只是
        # 規模越大、踩到問題股票的機率越高)——那次的結論下錯了方向。
        # 改成逐筆upsert，即使某一筆真的還有問題，也只會影響那一筆，
        # 不會拖累其他所有命中的股票，這是更穩健、不管掃描池多大都
        # 適用的設計。
        _insert_ok, _insert_fail = 0, 0
        # 【2026-10-07】改「每 100 筆一批」寫入（原本逐筆 900 多次往返，每次 upsert 還留一筆死元組）；
        # 某批失敗才退回逐筆，維持 R98續96「單筆壞資料不拖累其他」的保護。
        for _i in range(0, len(rows_to_insert), 100):
            _chunk = rows_to_insert[_i:_i + 100]
            try:
                sb.table("overnight_scan_results").upsert(_chunk, on_conflict="symbol,scan_date").execute()
                _insert_ok += len(_chunk)
            except Exception as _chunk_e:
                print(f"[隔夜自動掃描] 批次寫入失敗，改逐筆：{type(_chunk_e).__name__}: {str(_chunk_e)[:120]}")
                for _row in _chunk:
                    try:
                        sb.table("overnight_scan_results").upsert(
                            _row, on_conflict="symbol,scan_date").execute()
                        _insert_ok += 1
                    except Exception as _row_e:
                        _insert_fail += 1
                        print(f"[隔夜自動掃描] {_row['symbol']}寫入失敗(不影響其他股票)："
                              f"{type(_row_e).__name__}: {_row_e}")
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "overnight_scan", "picked_count": len(matched_results),
            "executed_count": len(target_pool), "gate_status": "normal",
            "note": f"掃描{len(target_pool)}檔，{len(matched_results)}檔命中查X條件"
                   f"(寫入成功{_insert_ok}/失敗{_insert_fail})，隔天08:50前網頁端可見"
                   f"｜card計算成功{_stats['card_ok']}檔/回傳None {_stats['card_none']}檔"
                   f"/例外{_stats['card_exception']}檔/行情過期未比對{_stats.get('price_stale', 0)}檔",
        }).execute()
        print(f"[{run_date}] 隔夜自動掃描：完成，{len(matched_results)}檔命中"
              f"(寫入成功{_insert_ok}/失敗{_insert_fail})。")
    except Exception as e:
        # 【R98續93修復，總指揮官指示Continue，找到最後一塊拼圖】前面
        # 只加強了「無命中」分支的診斷，這次真的有命中(64檔)，走的是
        # 這個「有命中」分支——原本except只有print()，完全沒有寫進
        # system_config，這正是為什麼64檔命中卻完全沒有留下任何線索
        # 的原因。這裡補上完整traceback寫入，這是這次除錯循環最後
        # 一個還沒被保護到的地方。
        import traceback
        _err_detail = f"{type(e).__name__}: {e}\n{traceback.format_exc()}"
        print(f"[隔夜自動掃描] 寫入失敗：{_err_detail}")
        try:
            set_config(sb, "overnight_scan_matched_insert_error", _err_detail[:6000])
        except Exception:
            pass


def stage_time_stop_check(sb):
    """
    【R98續79新增，總指揮官指示：實作時間停損，解決做多波段勝率低的
    問題】用真實system_portfolio歷史資料分析發現：ma_break(跌破均線)
    出場佔了做多波段84%的平倉次數，且持有天數跟報酬率呈現清楚的負
    相關(持有1天平均-0.02%打平、3天-1.18%、5天-2.82%最差)——這代表
    大多數做多部位進場後並沒有立即上漲，而是持續盤整/緩跌，系統卻
    沒有更早的機制介入，硬撐到均線真正跌破才出場，這時虧損已經累積
    不少。

    這裡新增「時間停損」：進場滿3個交易日，如果報酬率仍未轉正(<0%)，
    就提前出場，不要繼續等到ma_break——用Day3的平均-1.18%當作停損
    目標，比死撐到Day5-7的-2.82%~-1.84%好很多。只處理「做多波段」，
    做空的勝率+期望值都是正的(平均+0.20%)，不需要這個機制去干預一個
    本來就運作良好的策略。

    門檻(3天/0%)是根據上面的統計數據推導出來的初版設計，之後如果
    總指揮官覺得3天太早/太晚，這裡的HOLD_DAYS_THRESHOLD/ROI_THRESHOLD
    是唯二需要調整的地方，不用改動其餘邏輯。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    if not is_trading_day():
        print(f"⏭️ {run_date} 非交易日，略過時間停損檢查")
        return

    HOLD_DAYS_THRESHOLD = 3    # 進場滿幾個交易日開始檢查
    ROI_THRESHOLD = 0.0        # 報酬率門檻，低於這個就觸發提前出場

    exits = []
    try:
        holds = (sb.table("system_portfolio").select("*")
                 .eq("status", "holding").eq("side", "long")
                 .eq("trade_type", "swing").execute().data) or []
        for h in holds:
            entry_date_str = h.get("entry_date", "")
            if not entry_date_str:
                continue
            try:
                entry_dt = datetime.strptime(entry_date_str[:10], "%Y-%m-%d").date()
            except ValueError:
                continue
            today_dt = datetime.now(TAIPEI_TZ).date()
            # 【簡化處理】用日曆天數概略估計交易日數，不特別扣除假日——
            # 這是「至少持有這麼久」的保守估計，實際交易日數只會更少，
            # 不會提早誤觸發時間停損(寧可晚一點觸發，不要提早誤殺剛
            # 進場沒幾天的部位)。
            calendar_days_held = (today_dt - entry_dt).days
            if calendar_days_held < HOLD_DAYS_THRESHOLD:
                continue

            sig = compute_full_signal_for(h["symbol"], sb=sb)
            if not sig:
                continue
            if sig.get("price_stale"):        # 【R76】不是當日價，不得據以平倉
                print(f"[缺價凍結] 價格停在 {sig.get('price_date')}，本次不判斷出場")
                continue
            cur = sig["price"]
            entry = float(h.get("entry_price", 0) or 0)
            if entry <= 0:
                continue
            gain_pct = (cur - entry) / entry * 100
            if gain_pct < ROI_THRESHOLD:
                shares = int(h.get("shares", 0) or 0)
                pnl = (cur - entry) * shares * 1000
                roi = (pnl / (entry * shares * 1000) * 100) if shares > 0 else 0.0
                sb.table("system_portfolio").update({
                    "status": "closed", "exit_date": run_date, "exit_price": cur,
                    "exit_reason": "time_stop",
                    "realized_pnl": round(pnl, 0), "realized_roi": round(roi, 2),
                }).eq("id", h["id"]).execute()
                exits.append(f"{h['symbol']} {h.get('name', '')}(時間停損,持有{calendar_days_held}天,{roi:+.1f}%)")
    except Exception as e:
        print(f"時間停損檢查錯誤: {e}")

    if exits:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "time_stop_check", "picked_count": 0,
            "executed_count": len(exits), "gate_status": "normal",
            "note": f"時間停損出場{len(exits)}檔",
        }).execute()
        notify_telegram(f"⏱️ [{run_date}] 時間停損出場\n" + "、".join(exits))
    else:
        print(f"[{run_date}] 時間停損檢查：無持倉觸發")


def stage_morning_exit(sb):
    """
    【V160 R43 新增】9:15 早盤衝高出場檢查——只針對「做多」的既有持倉。

    背景：R43 把進場時機改成尾盤13:15-13:25，原本09:01的開盤價跳空過濾
    因此失去意義（尾盤進場當下不會有開盤跳空風險）。但既有的「做多」持倉
    還是需要在早盤監控——如果隔天早盤09:00-09:15內衝高，這是獲利了結的
    好時機，不用等到收盤才決定。

    規則（跟總指揮官確認過）：09:15定點檢查（不是盤中觸價就出場）——只看
    09:15這一刻的價格相對進場價漲幅是否 >= 5%，不是「盤中一度衝高就算」。
    這是刻意的設計：用定點檢查而非觸價，模擬結果才會誠實反映「真的做得到
    的績效」，觸價法會系統性高估（實務上很難精準賣在那一秒的高點）。

    只處理做多——做空回補用的是另一套「長線支撐或站上短期均線」規則，
    不適用這個+5%早盤衝高邏輯（做空的「衝高」對做空部位是虧損不是獲利）。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    if not is_trading_day():
        print(f"⏭️ {run_date} 非交易日，略過09:15早盤出場檢查")
        return

    exits = []
    try:
        holds = (sb.table("system_portfolio").select("*")
                 .eq("status", "holding").eq("side", "long")
                 .eq("trade_type", "swing").execute().data) or []
        for h in holds:
            sig = compute_full_signal_for(h["symbol"], sb=sb)
            if not sig:
                continue
            if sig.get("price_stale"):        # 【R76】不是當日價，不得據以平倉
                print(f"[缺價凍結] 價格停在 {sig.get('price_date')}，本次不判斷出場")
                continue
            cur = sig["price"]
            entry = float(h.get("entry_price", 0) or 0)
            if entry <= 0:
                continue
            gain_pct = (cur - entry) / entry * 100
            if gain_pct >= 5.0:
                shares = int(h.get("shares", 0) or 0)
                pnl = (cur - entry) * shares * 1000
                roi = (pnl / (entry * shares * 1000) * 100) if shares > 0 else 0.0
                sb.table("system_portfolio").update({
                    "status": "closed", "exit_date": run_date, "exit_price": cur,
                    "exit_reason": "morning_spike_exit",
                    "realized_pnl": round(pnl, 0), "realized_roi": round(roi, 2),
                }).eq("id", h["id"]).execute()
                exits.append(f"{h['symbol']} {h.get('name', '')}(早盤衝高,{roi:+.1f}%)")
    except Exception as e:
        print(f"09:15早盤出場檢查錯誤: {e}")

    if exits:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "morning_exit", "picked_count": 0,
            "executed_count": len(exits), "gate_status": "normal",
            "note": f"早盤衝高出場{len(exits)}檔",
        }).execute()
        notify_telegram(f"📈 [{run_date}] 09:15早盤衝高出場\n" + "、".join(exits))
    else:
        print(f"[{run_date}] 09:15早盤檢查：無持倉觸發+5%衝高出場")


def decide_exit_reason(side, cur, ma5, ma10, ma60, vol_ratio, is_overheated=False, entry=None, short_hard_stop_pct=None):
    """
    【V160 R43 新增】新的出場判斷規則，取代舊的固定%停損停利（entry*1.03/0.95、
    def_line/take_profit）——R43把進場時機改到尾盤，出場邏輯也跟著總指揮官
    確認過的新規格重新設計：

    做多賣出：跌破5MA或10MA任一 → 結構轉弱出場（ma_break）；股價超過
      布林通道上緣(MA20+3倍標準差，統計極端偏離值) → 獲利了結出場
      （resistance_reached）。
    做空回補：來到長期支撐（用60日均線MA60當代理，這是這裡的簡化選擇——
      「長期支撐」原本規格是質化描述，MA60是最接近的量化代理，記錄在這裡
      供之後檢視/調整）→ support_reached；或帶量站上短期均線（現價>MA5
      且量比>1.2，量比門檻沿用專案裡「帶量」的一般認定）→ ma_reclaim。

    【R98續126新增resistance_reached，總指揮官反映做多虧損遠大於做空】
    查production DB實測發現：做多207筆/虧損39.3萬，做空339筆/獲利10.9萬，
    兩者勝率其實差不多(19.8% vs 21.8%)，差別在出場結構——做空84%的交易
    靠support_reached(跌到支撐先了結，平均+0.39%)出場，做多以前完全沒有
    對應的「漲多了先落袋」機制，84%都是抱到ma_break(跌破均線，平均
    -1.54%)才走，等於做多只有煞車、沒有油門的自動放手煞車。

    這裡補上的resistance_reached是刻意選用「布林通道3倍標準差」而不是
    直接鏡射「跌破MA60反著用」——做空的support_reached用MA60是因為
    下跌趨勢中，均線由上往下壓，MA60自然扮演「長期支撐」的角色；但
    上漲趨勢中，MA60通常在價格下方，不會自然形成「壓力」，直接鏡射
    「站上MA60」沒有技術面意義。布林通道3倍標準差(detect_bollinger_
    overheat()，R98已經做好、應用在評分因子上的既有信號)衡量的是「這波
    漲幅是不是統計上的極端值」，跟support_reached「這波跌幅是不是到了
    該止跌的位置」是對稱的技術意義，不是形式上湊出一個對稱條件。

    優先序：resistance_reached只在「還沒觸發ma_break」時才判斷——如果
    股價已經爛到同時符合「跌破5/10MA」又「超過布林上緣」(兩者理論上
    很少同時發生，但防呆總是要做)，結構轉弱的嚴重性優先於獲利了結，
    維持原本ma_break的判斷優先。

    抽成獨立純函式方便測試（不牽涉任何I/O），stage_tail_entry會呼叫這個
    做既有持倉的出場判斷。回傳 exit_reason 字串，不觸發時回 None。
    """
    if side == "long":
        if cur < ma5 or cur < ma10:
            return "ma_break"
        if is_overheated:
            return "resistance_reached"
    else:
        # 【2026-10-07】空單硬性停損：現價 ≥ 進場價×(1+pct%) 一律回補（優先於其他判斷；原本空單沒有任何固定停損）
        if short_hard_stop_pct and entry and _sg.short_hard_stop_hit(entry, cur, short_hard_stop_pct):
            return "hard_stop"
        if cur <= ma60:
            return "support_reached"
        if cur > ma5 and vol_ratio > 1.2:
            return "ma_reclaim"
    return None


def _notify_quiet(msg):
    """Telegram 推播但不把內容印進公開日誌（策略結果只給老闆看；公開日誌只印數量）。"""
    if not os.environ.get("TELEGRAM_BOT_TOKEN", "") or not os.environ.get("TELEGRAM_CHAT_ID", ""):
        print("⚠️ Telegram 推播已跳過：未設定")
        return False
    _tg_shadow(msg, "direct")
    try:
        ok, details = _tg_send_telegram(msg)
        print(f"Telegram 推播{'成功' if ok else '失敗'}（{len(details)} 則）")
        return ok
    except Exception as e:  # noqa: BLE001
        print(f"Telegram 推播例外：{type(e).__name__}")
        return False


def _hot100_by_tv20(sb, run_date, topn=100):
    """前一個交易日為止、近 20 個交易日平均成交值前 topn 名（上市普通股）。資料來源 twse_market_snapshot（證交所每日彙整）。"""
    # 交易日清單：用 2330（每天都有成交）當日期索引，避免一次抓全表
    uniq = [r["trade_date"] for r in ((sb.table("twse_market_snapshot").select("trade_date").eq("symbol", "2330").lt("trade_date", run_date)
                                       .gt("trading_value", 0).order("trade_date", desc=True).limit(20).execute().data) or [])]
    if len(uniq) < 15:
        return [], None
    acc, off = {}, 0
    while True:
        part = (sb.table("twse_market_snapshot").select("symbol,trading_value").in_("trade_date", uniq).gt("trading_value", 0)
                .order("symbol").range(off, off + 999).execute().data) or []
        for r in part:
            s = str(r.get("symbol") or "")
            if len(s) == 4 and s.isdigit() and s[0] != "0":
                acc.setdefault(s, []).append(float(r["trading_value"]))
        if len(part) < 1000:
            break
        off += 1000
    avg = sorted(((sum(v) / len(v), s) for s, v in acc.items() if len(v) >= 15), reverse=True)
    return [s for _a, s in avg[:topn]], uniq[0]


def _daily_raw(sym, run_date):
    """日K（未還原，yfinance 6 個月），只留 run_date 之前（不含今天未完成的那根）。失敗回 None。"""
    import yfinance as _yf
    try:
        df = _yf.Ticker(f"{sym}.TW").history(period="6mo", auto_adjust=False, timeout=20)
        if df is None or len(df) < 61:
            return None
        if df.index.tz is not None:
            df.index = df.index.tz_localize(None)
        df = df[[str(i)[:10] < run_date for i in df.index]].dropna(subset=["Close"])
        return df if len(df) >= 61 else None
    except Exception:  # noqa: BLE001
        return None


def _sj_snaps(api, syms):
    """永豐金快照（一次性查詢、只查行情）→ {代號: {open, high, low, px, avg, prev}}；avg＝當日均價（average_price）。查不到的不出現。"""
    out, cs = {}, []
    for _s in syms or []:
        try:
            _c = api.Contracts.Stocks[_s]
        except Exception:  # noqa: BLE001
            _c = None
        if _c is not None:
            cs.append(_c)
    for k in range(0, len(cs), 200):
        try:
            for sn in api.snapshots(cs[k:k + 200], timeout=20000) or []:
                px, cr = float(getattr(sn, "close", 0) or 0), float(getattr(sn, "change_rate", 0) or 0)
                if px > 0 and cr > -10.5:
                    out[str(sn.code)] = {"open": float(getattr(sn, "open", 0) or 0), "px": px, "prev": round(px / (1 + cr / 100), 4),
                                         "high": float(getattr(sn, "high", 0) or 0), "low": float(getattr(sn, "low", 0) or 0),
                                         "avg": float(getattr(sn, "average_price", 0) or 0) or None}
        except Exception as e:  # noqa: BLE001
            print(f"[永豐快照] 略過一批：{type(e).__name__}")
    return out


def _tp_snap_symbols(sb, run_date):
    """時點快照的股票：今天主戰清單做多＋雷達＋老闆持倉＋熱門前100（20 日均成交值）。"""
    syms = []
    try:
        raw = get_config(sb, f"focus_list:{run_date}", None)
        fl = json.loads(raw) if isinstance(raw, str) else (raw or {})
        syms += [x["symbol"] for x in (fl.get("list") or []) if x.get("direction") == "long"]
    except Exception:  # noqa: BLE001
        pass
    try:
        st_ = ((sb.table("user_state").select("state_value").eq("state_key", "commander_main").limit(1).execute().data) or [{}])[0].get("state_value") or {}
        syms += [_clean_symbol(k) for k in list((st_.get("portfolio") or {}).keys()) + list((st_.get("pinned_stocks") or {}).keys())]
    except Exception:  # noqa: BLE001
        pass
    try:
        syms += _hot100_by_tv20(sb, run_date)[0]
    except Exception:  # noqa: BLE001
        pass
    out = []
    for s_ in syms:
        if s_ and s_ not in out:
            out.append(s_)
    return out


def _tp_label(now):
    """現在時間 → 最近的規則時點（09:30／11:00／12:30）。"""
    m = now.hour * 60 + now.minute
    return min(("09:30", "11:00", "12:30"), key=lambda t: abs(m - (int(t[:2]) * 60 + int(t[3:]))))


def stage_tp_snap(sb):
    """【2026-10-23】09:31／11:01 時點快照：永豐金當天 1 分K 查不到（實測全天回空），多時點規則改用這兩個時點＋12:33 的快照判斷。
    存 system_config「tp_snap:日期:時點」＝{代號: [開, 高, 低, 現價, 均價]}；只查行情、不下單；公開日誌只印數量。"""
    now = datetime.now(TAIPEI_TZ)
    run_date = now.strftime("%Y-%m-%d")
    if not is_trading_day():
        return "非交易日"
    lab = (os.environ.get("TP_LABEL") or "").strip() or _tp_label(now)
    syms = _tp_snap_symbols(sb, run_date)
    api = _wc.open_shioaji_readonly(os.environ.get("SHIOAJI_API_KEY", "").strip(), os.environ.get("SHIOAJI_SECRET_KEY", "").strip())
    got = {}
    if api is not None:
        try:
            got = _sj_snaps(api, syms)
        finally:
            try:
                api.logout()
            except Exception:  # noqa: BLE001
                pass
    data = {s_: [v["open"], v["high"], v["low"], v["px"], v["avg"]] for s_, v in got.items()}
    sb.table("system_config").upsert({"config_key": f"tp_snap:{run_date}:{lab}",
                                      "config_value": json.dumps({"at": now.strftime("%H:%M:%S"), "data": data})},
                                     on_conflict="config_key").execute()
    note = f"時點快照 {lab}：{len(data)}/{len(syms)} 檔（{now.strftime('%H:%M')}）"
    print(f"[時點快照] {note}")
    _log_stage_run(sb, "tp_snap", run_date, picked_count=len(syms), executed_count=len(data),
                   gate_status="normal" if data else "warning", note=note)
    return note


def _tail_card_run(sb, mode):
    """【2026-10-23 老闆：12:30 加監控；尾盤前自動把戰卡必要因素做快速分析】mode＝prep（12:33）／final（13:17 起、13:20 定版）。
    候選：主戰清單做多（多時點規則）＋熱門區域（hot_zone_bt 回測：熱門前 100 × 籌碼 × 大盤／美股 × 今天開低）＋雷達清單；
    另檢查持有中部位（之前 13:20 確認過的、老闆持倉）給「明天續抱或賣」。只查行情、不下單。
    結果：Telegram 推播（內容不印進公開日誌）＋ system_config「tail_card:日期:mode」；final 另寫「focus_tail:日期」（主戰區顯示用）。"""
    import numpy as _np
    import yfinance as _yf
    import tail_card as TK
    import tail_check as TC
    now = datetime.now(TAIPEI_TZ)
    run_date = now.strftime("%Y-%m-%d")
    if not is_trading_day():
        return "非交易日"
    diag = {"mode": mode}
    dry = (os.environ.get("BT_DRY_RUN") or "").strip() == "1"   # 乾跑：不推播、存到 :dry（測試用）
    # 【2026-10-29】定版戰卡 13:18 送達：①今天已產生過就不重複推播／重打 LLM（TAIL_FORCE=1 可強制重跑）；②排程太早啟動（例如 13:00 的 cron）先等到 13:14，
    # 才抓得到接近尾盤的現價，13:14 起約 2～3 分鐘（含 AI 推演）產出，13:18 前送達。
    if mode == "final" and not dry:
        try:
            _ex = get_config(sb, f"tail_card:{run_date}:final", None)
        except Exception:  # noqa: BLE001
            _ex = None
        if _ex and (os.environ.get("TAIL_FORCE") or "").strip() != "1":
            return "定版戰卡今天已產生，不重複推播"
        _tgt = now.replace(hour=13, minute=14, second=0, microsecond=0)
        _w = (_tgt - now).total_seconds()
        if 0 < _w <= 20 * 60:
            print(f"[尾盤戰卡] 定版等到 13:14 再跑（還要 {int(_w)} 秒）")
            time.sleep(_w)
            now = datetime.now(TAIPEI_TZ)
    # ── 1. 候選
    try:
        raw = get_config(sb, f"focus_list:{run_date}", None)
        fl = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except Exception:  # noqa: BLE001
        fl = {}
    focus = [dict(x, source="主戰清單") for x in (fl.get("list") or []) if x.get("direction") == "long"]
    radar, user_hold = [], {}
    try:
        st_ = ((sb.table("user_state").select("state_value").eq("state_key", "commander_main").limit(1).execute().data) or [{}])[0].get("state_value") or {}
        user_hold = {_clean_symbol(k): v for k, v in (st_.get("portfolio") or {}).items() if _clean_symbol(k)}
        _pins = [_clean_symbol(k) for k in (st_.get("pinned_stocks") or {}).keys() if _clean_symbol(k)]
        _fs = {x["symbol"] for x in focus}
        _pins = [p for p in _pins if p not in _fs and p not in user_hold]
        if _pins:
            _ls = (sb.table("overnight_scan_results").select("scan_date").lt("scan_date", run_date).order("scan_date", desc=True)
                   .limit(1).execute().data or [{}])[0].get("scan_date")
            _cm = {r["symbol"]: r.get("matched_commands") or [] for r in ((sb.table("overnight_scan_results").select("symbol,matched_commands")
                                                                            .eq("scan_date", _ls).in_("symbol", _pins).execute().data) or [])} if _ls else {}
            radar = [{"symbol": p, "direction": "long", "source": "雷達", "cmds": _cm.get(p) or []} for p in _pins]
    except Exception as e:  # noqa: BLE001
        print(f"[尾盤戰卡] 讀取雷達／持倉略過：{type(e).__name__}")
    confirmed = []
    try:
        rows = (sb.table("system_config").select("config_key,config_value").like("config_key", "focus_tail:%")
                .order("config_key", desc=True).limit(45).execute().data) or []
        seen = set()
        for r in rows:
            d0 = r["config_key"].split(":", 1)[1]
            if d0 >= run_date:
                continue
            try:
                v = json.loads(r["config_value"]) if isinstance(r["config_value"], str) else (r["config_value"] or {})
            except Exception:  # noqa: BLE001
                continue
            for x in v.get("results") or []:
                if x.get("pass") and x.get("entry_px") and x.get("symbol") not in seen:
                    seen.add(x["symbol"])
                    confirmed.append(dict(x, entry_date=d0))
    except Exception as e:  # noqa: BLE001
        print(f"[尾盤戰卡] 讀取已確認部位略過：{type(e).__name__}")
    hot, hot_date = [], None
    try:
        hot, hot_date = _hot100_by_tv20(sb, run_date)
    except Exception as e:  # noqa: BLE001
        print(f"[尾盤戰卡] 熱門前100 略過：{type(e).__name__}")
    diag.update(focus=len(focus), radar=len(radar), confirmed=len(confirmed), user_hold=len(user_hold), hot=len(hot))
    # ── 2. 大盤與美股（前一晚）
    tw_row, us_row, bull60, mkt_line = {}, {}, None, None
    try:
        _tw = _yf.Ticker("^TWII").history(period="6mo", auto_adjust=False, timeout=20)["Close"].dropna()
        _tw.index = [str(i)[:10] for i in _tw.index]
        _tw = _tw[[i < run_date for i in _tw.index]]
        if hot_date and len(_tw) and _tw.index[-1] != hot_date:   # 死規則 1：yfinance 加權若少最新一天（10/23 早上實測），季線判斷不用
            diag["twii_stale"] = f"{_tw.index[-1]}≠{hot_date}"
            _tw = _tw.iloc[:0]
        if len(_tw) >= 60:
            bull60 = bool(_tw.iloc[-1] > _tw.iloc[-60:].mean())
            tw_row = {_tw.index[-1]: {"bull60": bull60, "bull20": bool(_tw.iloc[-1] > _tw.iloc[-20:].mean())}}
        # 前一晚美股：Finnhub（與開盤閘門同源）為主、yfinance 補 20 日線；兩源互相驗證——yfinance 最後一根若等於 Finnhub 的
        # 「前收」代表 yfinance 還沒更新，補上 Finnhub 現價；兩源對不起來就不用（死規則 1；10/23 實測 yfinance 的 TSM 少一天）。
        _fh_tok = (os.environ.get("FINNHUB_TOKEN") or "").strip()
        us_bad = []
        for k, t, fh in (("sox", "^SOX", "SOXX"), ("tsm", "TSM", "TSM"), ("ndx", "^IXIC", "QQQ")):
            try:
                _u = _yf.Ticker(t).history(period="3mo", auto_adjust=False, timeout=20)["Close"].dropna()
                _u.index = [str(i)[:10] for i in _u.index]
                _u = _u[[i < run_date for i in _u.index]]
            except Exception:  # noqa: BLE001
                _u = None
            q = _wc.fetch_finnhub_quote(fh, _fh_tok) if _fh_tok else {}
            fh_dp = float(q["dp"]) if (q.get("ok") and q.get("pc")) else None
            closes = list(_u.astype(float)) if _u is not None else []
            pct, above20 = None, None
            if fh_dp is not None and closes and fh == t:
                c_, pc_ = float(q["c"]), float(q["pc"])
                if abs(closes[-1] / pc_ - 1) < 0.003 and abs(c_ / pc_ - 1) > 0.003:
                    closes.append(c_)          # yfinance 少最新一天
                elif abs(closes[-1] / c_ - 1) >= 0.003:
                    us_bad.append(f"{fh} 兩源不一致")
                    closes = []
            if fh_dp is not None:
                pct = fh_dp
                if closes and fh != t and len(closes) >= 2:
                    y_dp = (closes[-1] / closes[-2] - 1) * 100
                    if abs(y_dp - fh_dp) > 1.0:     # 指數與 ETF 漲跌差 >1 個百分點：yfinance 可能少一天 → 用 ETF 漲跌把最後一根補上
                        closes.append(closes[-1] * (1 + fh_dp / 100))
            elif len(closes) >= 2:
                pct = (closes[-1] / closes[-2] - 1) * 100
                us_bad.append(f"{fh} 只有 yfinance（未互驗）")
            if len(closes) >= 20:
                above20 = bool(closes[-1] > sum(closes[-20:]) / 20)
            if pct is not None:
                us_row[k] = float(pct)
            if k == "sox" and above20 is not None:
                us_row["sox_up20"] = above20
        diag["us_check"] = us_bad
        mkt_line = (f"大盤：加權{'在' if bull60 else '跌破'}季線" if bull60 is not None else "大盤：季線資料缺") + \
                   (f"｜費半前一晚 {us_row['sox']:+.1f}%（{'月線上' if us_row.get('sox_up20') else '月線下'}）" if "sox" in us_row else "") + \
                   (f"｜台積電ADR {us_row['tsm']:+.1f}%" if "tsm" in us_row else "") + (f"｜那斯達克 {us_row['ndx']:+.1f}%" if "ndx" in us_row else "")
    except Exception as e:  # noqa: BLE001
        print(f"[尾盤戰卡] 大盤／美股略過：{type(e).__name__}")
    # ── 3. 永豐金：熱門前100＋候選／持有 快照（開、高、低、現價、均價、昨收）→ 開低的才往下算；1 分K 只對要套規則的候選試
    snaps, kb = {}, {}
    api = _wc.open_shioaji_readonly(os.environ.get("SHIOAJI_API_KEY", "").strip(), os.environ.get("SHIOAJI_SECRET_KEY", "").strip())
    if api is not None:
        try:
            snaps = _sj_snaps(api, hot)
            zone_pool = [s for s, v in snaps.items() if v["open"] > 0 and v["open"] <= v["prev"] * 0.99]
            diag["hot_gap_dn"] = len(zone_pool)
            want = []
            for s in [x["symbol"] for x in focus] + [x["symbol"] for x in confirmed] + list(user_hold) + [x["symbol"] for x in radar] + zone_pool:
                if s not in want:
                    want.append(s)
            snaps.update(_sj_snaps(api, [s for s in want if s not in snaps]))
            rule_syms = [x["symbol"] for x in focus + radar]
            kb, _d = _wc.fetch_shioaji_kbars_today(api, rule_syms, run_date, max_symbols=20) if rule_syms else ({}, {})
            diag["kbars"] = len(kb)
            diag["kb_diag"] = {"asked": _d.get("asked"), "got": _d.get("got"), "errors": (_d.get("errors") or [])[:5], "snaps": len(snaps)}
            try:
                _us = api.usage()
                diag["quota_left_mb"] = round(float(getattr(_us, "remaining_bytes", 0) or 0) / 1e6, 1)
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                api.logout()
            except Exception:  # noqa: BLE001
                pass
    else:
        zone_pool = []
        diag["shioaji"] = "登入失敗"
    # ── 4. 處置／注意股（硬限制）
    _att = _dt = _dp = None
    try:
        _att, _dt, _dp = _wc.fetch_twse_attention_stocks(), _wc.fetch_twse_disposal_stocks(), _wc.fetch_tpex_disposal_stocks()
    except Exception:  # noqa: BLE001
        pass

    def _vetoes(sym):
        out = []
        try:
            stt = _wc.check_disposal_attention_status(sym, _att, _dt, _dp)
            if stt.get("disposal"):
                out.append("處置股：不做（分盤撮合、流動性差）")
            elif stt.get("attention"):
                out.append("注意股：不做（隔天可能變處置）")
        except Exception:  # noqa: BLE001
            pass
        return out

    def _today_bar(sym):
        rows = kb.get(sym) or []
        if not rows:
            sn = snaps.get(sym)
            return {"open": sn["open"], "high": sn["high"], "low": sn["low"], "px": sn["px"]} if sn and sn["open"] > 0 else None
        o = float(rows[0]["Open"])
        h = max(float(r["High"]) for r in rows)
        l_ = min(float(r["Low"]) for r in rows)
        return {"open": o, "high": h, "low": l_, "px": float(rows[-1]["Close"])}

    def _flags(sym, tb):
        """hot_zone_bt 同一套旗標（昨天＝訊號日、今天＝進場日）。"""
        df = _daily_raw(sym, run_date)
        if df is None or tb is None:
            return None, df
        ds = [str(i)[:10] for i in df.index] + [run_date]
        O = list(df["Open"].astype(float)) + [tb["open"]]
        H = list(df["High"].astype(float)) + [tb["high"]]
        L = list(df["Low"].astype(float)) + [tb["low"]]
        C = list(df["Close"].astype(float)) + [tb["px"]]
        V = list(df["Volume"].astype(float)) + [float(df["Volume"].iloc[-1])]
        inst = None
        try:
            _i = _wc.fetch_institutional_history(sym, 1, os.environ.get("FINMIND_TOKEN", ""))
            if _i is not None and len(_i):
                _i = _i.copy()
                _i.index = [str(x)[:10] for x in _i.index]
                _i = _i[~_i.index.duplicated(keep="last")].reindex(ds)
                inst = {k: _i[c].to_numpy(dtype=float) for k, c in (("f", "f_buy"), ("t", "t_buy"), ("d", "d_buy"), ("m", "margin_diff")) if c in _i}
        except Exception:  # noqa: BLE001
            inst = None
        fl_ = TK.flags_from_arrays(ds, _np.array(O), _np.array(H), _np.array(L), _np.array(C), _np.array(V), inst=inst,
                                   tw=tw_row, us={run_date: us_row})
        return fl_, df

    # 時點快照（09:30／11:00 由 tp_snap 存；12:30 由 12:33 預備版存——定版沿用 12:30 那份，現價另用即時快照）
    tps = {}
    for lab in ("09:30", "11:00", "12:30"):
        try:
            _r = get_config(sb, f"tp_snap:{run_date}:{lab}", None)
            _r = json.loads(_r) if isinstance(_r, str) else (_r or {})
            if _r.get("data"):
                tps[lab] = _r["data"]
        except Exception:  # noqa: BLE001
            pass
    if mode == "prep" and snaps:
        tps["12:30"] = {s_: [v["open"], v["high"], v["low"], v["px"], v["avg"]] for s_, v in snaps.items()}
        if not dry:
            try:
                sb.table("system_config").upsert({"config_key": f"tp_snap:{run_date}:12:30",
                                                  "config_value": json.dumps({"at": now.strftime("%H:%M:%S"), "data": tps["12:30"]})},
                                                 on_conflict="config_key").execute()
            except Exception:  # noqa: BLE001
                pass
    elif "12:30" not in tps and snaps:
        tps["12:30"] = {s_: [v["open"], v["high"], v["low"], v["px"], v["avg"]] for s_, v in snaps.items()}
        diag["no_1230_snap"] = True
    diag["tp_snaps"] = sorted(tps)

    def _pf(sym):
        return TC.pf_from_snaps({lab: d.get(sym) for lab, d in tps.items() if d.get(sym)})

    cards, focus_results, lv_of = [], [], {}
    for x in focus + radar:
        sym = x["symbol"]
        tb = _today_bar(sym)
        rr = TC.evaluate(x, kb.get(sym), pf=None if kb.get(sym) else _pf(sym))
        zones = []
        if rr.get("pass") and tb:
            try:
                fl_, _df = _flags(sym, tb)
                zones = TK.zone_match(fl_ or set())
            except Exception:  # noqa: BLE001
                zones = []
        ref = (x.get("lv") or {}).get("ref") or x.get("ref_close")
        c = TK.decide(x, rr, zones=zones, px=(tb or {}).get("px"), ref=ref, lv=x.get("lv"), vetoes=_vetoes(sym), bull60=bull60, sox_crash=(us_row.get("sox") is not None and us_row["sox"] <= -3))
        cards.append(c)
        if x["source"] == "主戰清單":
            focus_results.append(dict(rr, source="主戰清單", entry_px=(tb or {}).get("px") if c["decision"] in ("buy", "small") else None,
                                      plan={"hold": c.get("hold"), "tp": c.get("tp"), "stop_pct": c.get("stop_pct")},
                                      decision=c["decision"]))
            if c["decision"] not in ("buy", "small"):
                focus_results[-1]["pass"] = False if rr.get("pass") else rr.get("pass")
                if rr.get("pass"):
                    focus_results[-1]["detail"] = (rr.get("detail") or "") + "｜" + "；".join(c.get("why") or [])
    have = {c["symbol"] for c in cards}
    n_zone_checked = 0
    prep_z = None
    if mode == "final":   # 區域條件（昨天籌碼、前一晚美股、今天開盤）在 12:33 就已確定 → 直接沿用預備版的比對結果，只重算價格與硬限制
        try:
            _pr = get_config(sb, f"tail_card:{run_date}:prep", None)
            _pr = json.loads(_pr) if isinstance(_pr, str) else (_pr or {})
            if _pr.get("zone_checked"):
                prep_z = {s: ks for s, ks in (_pr.get("zone_hits") or {}).items()}
        except Exception:  # noqa: BLE001
            prep_z = None
    zone_hits = {}
    for sym in zone_pool:
        if sym in have:
            continue
        tb = _today_bar(sym) or ({"open": snaps[sym]["open"], "high": snaps[sym]["high"], "low": snaps[sym]["low"], "px": snaps[sym]["px"]} if sym in snaps else None)
        if prep_z is not None and sym in prep_z:
            zs = [z for z in TK.ZONES if z["key"] in prep_z[sym]]
        else:
            try:
                fl_, _df = _flags(sym, tb)
            except Exception:  # noqa: BLE001
                fl_ = None
            n_zone_checked += 1
            zs = TK.zone_match(fl_ or set())
        zone_hits[sym] = [z["key"] for z in zs]
        if not zs:
            continue
        ref = snaps.get(sym, {}).get("prev")
        c = TK.decide({"symbol": sym, "source": "熱門區域", "direction": "long"}, None, zones=zs, px=(tb or {}).get("px"), ref=ref,
                      vetoes=_vetoes(sym), bull60=bull60, sox_crash=(us_row.get("sox") is not None and us_row["sox"] <= -3))
        cards.append(c)
        if c["decision"] in ("buy", "small"):
            focus_results.append({"symbol": sym, "source": "熱門區域", "rule": "+".join(z["key"] for z in zs), "pass": True,
                                  "detail": c.get("basis"), "entry_px": (tb or {}).get("px"), "hold": 20, "tp": None,
                                  "plan": {"hold": 20, "tp": None, "stop_pct": None}, "decision": c["decision"]})
    diag["zone_checked"] = n_zone_checked
    # ── 5. 持有中
    holds = []
    for h in confirmed:
        sym = h["symbol"]
        plan = h.get("plan") or {}
        hh = {"symbol": sym, "entry_px": h.get("entry_px"), "hold": plan.get("hold") or h.get("hold"), "tp": plan.get("tp", h.get("tp")),
              "stop_pct": plan.get("stop_pct"), "source": h.get("source") or "主戰清單"}
        tb = _today_bar(sym)
        df = _daily_raw(sym, run_date)
        days = hi = lo = None
        if df is not None:
            after = df[[str(i)[:10] > h["entry_date"] for i in df.index]]
            days = len(after) + 1
            his = ([float(after["High"].max())] if len(after) else []) + ([tb["high"]] if tb else [])
            los = ([float(after["Low"].min())] if len(after) else []) + ([tb["low"]] if tb else [])
            hi = max(his) if his else None
            lo = min(los) if los else None
        if hh["hold"] and days is not None and days > int(hh["hold"]) + 1:
            continue   # 已過持有期（之前就該賣），不再列
        a = TK.holding_action(hh, (tb or {}).get("px"), hi_since=hi, lo_since=lo, days_held=days)
        holds.append(dict(a, source=hh["source"]))
    for sym, v in user_hold.items():
        tb = _today_bar(sym)
        lv = None
        try:
            import focus_list as _FL
            _d = _daily_raw(sym, run_date)
            lv = _FL.levels_from_daily(_d, run_date) if _d is not None else None
        except Exception:  # noqa: BLE001
            lv = None
        vw = None
        try:
            _p = TC.minute_rows_to_ihist(kb.get(sym))
            import intraday_timing_bt as _IT
            _pf = list(_IT.day_profiles(_p).values())[-1] if _p is not None else None
            vw = (_pf or {}).get("vw", {}).get("12:30")
        except Exception:  # noqa: BLE001
            vw = None
        vw = vw or (snaps.get(sym) or {}).get("avg")
        a = TK.holding_action({"symbol": sym, "entry_px": (v or {}).get("entry_price"), "hold": None, "stop_pct": 10.0, "tp": None, "source": "持倉"},
                              (tb or {}).get("px"), lo_since=(tb or {}).get("low"), vwap1230=vw, def_line=(lv or {}).get("def"))
        holds.append(dict(a, source="持倉"))
    # ── 6. 推播與存檔
    try:
        _nm = _tg_name_map() or {}
    except Exception:  # noqa: BLE001
        _nm = {}
    # 【2026-10-29 老闆】初選 → 篩選後剩下的買／小量，直接套 AI 戰略推演顯示（為什麼能買／不能買）；只當參考、不改判定。
    # 任何錯誤都略過，戰卡照舊產出。
    import strategy_view as SV
    _funnel = SV.funnel_text(cards)
    try:
        # 【2026-10-29 用量控管】同一天、同一時段（prep／final）、同一檔只呼叫一次 LLM：結果存 system_config「ai_strategy:日期」，
        # 排程重跑或補跑時直接沿用、不再重打；乾跑（BT_DRY_RUN）不呼叫；呼叫失敗不快取（下次重跑最多再試一次）。UI／主戰區只讀存好的結果，從不呼叫 LLM。
        _need = [c for c in cards if c.get("decision") in ("buy", "small")]
        _has_key = bool(NVIDIA_API_KEY or _gemini_keys() or (os.environ.get("DEEPSEEK_API_KEY") or "").strip())
        if _need and _has_key and not dry:
            try:
                _raw_c = get_config(sb, f"ai_strategy:{run_date}", None)
                _cache = json.loads(_raw_c) if isinstance(_raw_c, str) else (_raw_c or {})
            except Exception:  # noqa: BLE001
                _cache = {}
            _ai, _todo = {}, []
            for c in _need:
                hit = ((_cache.get(str(c.get("symbol"))) or {}).get(mode))
                if isinstance(hit, dict) and hit.get("stance"):
                    _ai[str(c.get("symbol"))] = hit
                else:
                    _todo.append(c)
            _calls = [0]
            if _todo:
                _chain = _strategy_llm_chain("long")

                def _llm2(s_, u_):
                    _calls[0] += 1
                    return _chain(s_, u_)
                _refresh_news_intraday(sb)
                _news = _strategy_news(sb, [str(c.get("symbol")) for c in _todo], run_date)
                _asof_ev, _ = _mops_gap_ctx(sb, run_date, [], dry=dry)   # 重抓後的最新時效，放進證據包
                for _v in _news.values():
                    _v["mops_asof"] = _asof_ev
                _fresh = SV.run(_todo, mkt_line, _llm2, funnel=_funnel, news=_news,
                                **_strategy_deadline_kwargs(mode))
                _ai.update(_fresh)
                for sym_, a_ in _fresh.items():
                    if a_ and "stance" in a_:
                        _cache.setdefault(sym_, {})[mode] = a_
                try:
                    sb.table("system_config").upsert({"config_key": f"ai_strategy:{run_date}",
                                                      "config_value": json.dumps(_cache, ensure_ascii=False, default=str)},
                                                     on_conflict="config_key").execute()
                except Exception as _e3:  # noqa: BLE001
                    print(f"[AI戰略推演] 快取存檔失敗：{type(_e3).__name__}")
            _asof_ai, _ = _mops_gap_ctx(sb, run_date, [], dry=dry)
            for c in cards:
                a_ = _ai.get(str(c.get("symbol")))
                if a_ and "stance" in a_:
                    a_ = dict(a_, mops_asof=_asof_ai)   # 【2026-11-15】推演結果顯示「重訊資料截至 HH:MM」（不改快取內容）
                    c["ai"] = a_
                    for fr_ in focus_results:
                        if str(fr_.get("symbol")) == str(c.get("symbol")):
                            fr_["ai"] = a_
                            fr_["funnel"] = _funnel
            print(f"[AI戰略推演] {mode}：候選 {len(_need)} 檔、沿用已存 {len(_need) - len(_todo)} 檔、本次呼叫 LLM {_calls[0]} 次、"
                  f"有效 {sum(1 for v in _ai.values() if 'stance' in v)} 檔（參考用，未改判定）")
    except Exception as _e:  # noqa: BLE001
        print(f"[AI戰略推演] 略過：{type(_e).__name__}")
    _asof_msg, _relay_msg = _mops_gap_ctx(sb, run_date, [c.get("symbol") for c in cards] + [h.get("symbol") for h in holds], _nm, dry=dry)
    msg = TK.message(run_date, mode, cards, holds, _nm, market=mkt_line, funnel=_funnel, mops_asof=_asof_msg, relay=_relay_msg)
    if not dry:
        # 【2026-10-29 老闆：照建議】12:33 預備戰卡只在有「買進／小量」候選時才推；沒有就不吵（13:18 定版戰卡照常推）
        if mode == "prep" and not any(c.get("decision") in ("buy", "small") for c in cards):
            print("[尾盤戰卡] 預備戰卡沒有買進候選，不推播（定版戰卡 13:18 照常）")
            # 【2026-11-15】「無候選不推」是已判斷的結果，不是漏跑：記一筆 system_run_log（看門狗與稽核才分得出來）
            _log_stage_run(sb, "tail_prep_no_push", run_date, picked_count=len(cards), executed_count=0, gate_status="judged_no_push",
                           note=f"預備戰卡已判斷：無買進／小量候選（卡 {len(cards)}、持有 {len(holds)}），依規則不推播；13:18 定版戰卡照常")
        else:
            _notify_quiet(msg)
    payload = {"date": run_date, "mode": mode, "at": datetime.now(TAIPEI_TZ).strftime("%H:%M"), "market": mkt_line, "hot_date": hot_date,
               "mops_asof": _asof_msg, "relay": _relay_msg,
               "cards": cards, "holds": holds, "diag": diag, "zone_hits": zone_hits, "zone_checked": n_zone_checked + len([1 for s_ in zone_hits if prep_z and s_ in prep_z])}
    try:
        if dry:
            payload["msg"] = msg
        sb.table("system_config").upsert({"config_key": f"tail_card:{run_date}:{mode}" + (":dry" if dry else ""),
                                          "config_value": json.dumps(payload, ensure_ascii=False, default=str)},
                                         on_conflict="config_key").execute()
        if mode == "final" and not dry:
            sb.table("system_config").upsert({"config_key": f"focus_tail:{run_date}",
                                              "config_value": json.dumps({"date": run_date, "at": payload["at"], "results": focus_results},
                                                                         ensure_ascii=False, default=str)}, on_conflict="config_key").execute()
    except Exception as e:  # noqa: BLE001
        print(f"[尾盤戰卡] 存檔失敗：{type(e).__name__}")
    # 【2026-10-29 老闆指示】反方審查（影子版）已併回 AI 戰略推演：推演的「不能買／風險」（cannot_buy）就是反方理由，
    # 同一次呼叫、同一份證據包，不再另外呼叫模型（每天少約三分之一次數）。counter_review.py 與 counter_replay 保留供歷史回放驗證用。
    n_buy = sum(1 for c in cards if c.get("decision") in ("buy", "small"))
    note = (f"{mode}：候選 主戰{diag['focus']}／雷達{diag['radar']}／熱門開低{diag.get('hot_gap_dn', 0)}（檢查{n_zone_checked}）、"
            f"建議買 {n_buy}、持有中 {len(holds)}、1分K {diag.get('kbars', 0)}")
    print(f"[尾盤戰卡] {note}")
    return note


def _refresh_news_intraday(sb, timeout=25):
    """【2026-10-29 老闆：盤中新出的新聞也要進推演】推演前即時重收一次 RSS（沿用盤前已用的合規來源與 ai_ok 標記），
    背景執行緒最多等 timeout 秒；逾時或失敗只記一行、不影響戰卡（推演會用資料庫現有新聞）。回傳寫入筆數或 None。"""
    import threading
    box = {}

    def _w():
        try:
            import premarket_stage as _pms
            _PM_SB[0] = sb
            box["n"] = _pms.run_news_collect(sb, _premarket_deps())
            try:
                box["mops"] = _pms.refresh_material_intraday(sb, _premarket_deps())
            except Exception as e2:  # noqa: BLE001
                box["mops_err"] = type(e2).__name__
        except Exception as e:  # noqa: BLE001
            box["err"] = type(e).__name__
    t = threading.Thread(target=_w, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        print(f"[AI戰略推演] 盤中新聞更新逾時 {timeout}s，改用資料庫現有新聞")
        return None
    if "err" in box:
        print(f"[AI戰略推演] 盤中新聞更新失敗：{box['err']}，改用資料庫現有新聞")
        return None
    print(f"[AI戰略推演] 盤中新聞已更新（寫入 {box.get('n')} 筆）；重大訊息重抓：" + (f"抓 {box['mops'][0]}／新增 {box['mops'][1]}／官方最新日 {box['mops'][2]}" if box.get("mops") else f"失敗 {box.get('mops_err')}"))
    return box.get("n")


def _strategy_news(sb, syms, run_date):
    """AI 戰略推演用的新聞：資料庫近 36 小時內提到該檔的新聞（news_items）與最近 2 天的重大訊息（mops_events）。
    只讀自家資料庫（盤前／補充情報已收錄的來源），不另外爬網；沒有就回空（推演會明說查無，不得編造）。任何失敗回空。"""
    out = {}
    since = (datetime.now(timezone.utc) - timedelta(hours=36)).isoformat()
    since_d = (datetime.strptime(run_date, "%Y-%m-%d") - timedelta(days=2)).strftime("%Y-%m-%d")
    for sym in syms:
        e = {"news": [], "mops": []}
        try:
            rows = (sb.table("news_items").select("source,title,summary,published_at").contains("symbols", [str(sym)])
                    .eq("ai_ok", True).gte("published_at", since).order("published_at", desc=True).limit(5).execute().data) or []
            for r in rows:
                t = str(r.get("published_at") or "")
                try:
                    t = (datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(TAIPEI_TZ)).strftime("%m-%d %H:%M")
                except Exception:  # noqa: BLE001
                    t = t[:16]
                e["news"].append({"src": r.get("source"), "time": t, "title": r.get("title"), "summary": r.get("summary")})
        except Exception as ex:  # noqa: BLE001
            print(f"[AI戰略推演] 新聞讀取略過：{type(ex).__name__}")
        try:
            rows = (sb.table("mops_events").select("ev_date,category,subject,body_excerpt").eq("symbol", str(sym))
                    .gte("ev_date", since_d).order("ev_date", desc=True).limit(4).execute().data) or []
            for r in rows:
                e["mops"].append({"date": str(r.get("ev_date")), "category": r.get("category"), "subject": r.get("subject"),
                                  "excerpt": r.get("body_excerpt")})
        except Exception as ex:  # noqa: BLE001
            print(f"[AI戰略推演] 重大訊息讀取略過：{type(ex).__name__}")
        out[str(sym)] = e
    return out


STRATEGY_PER_STOCK_S = 90   # 單檔上限（鏈最壞 NVIDIA 30＋Gemini 2 金鑰 60＋DeepSeek 30 = 120 秒，超過 90 秒就放棄該檔）


def _strategy_deadline_kwargs(mode):
    """AI 戰略推演的截止守門參數。final：13:14 起跑、13:18 要送達，推演截止 13:17:00（可用 STRATEGY_DEADLINE_HHMMSS 覆寫）；
    其他時段只有單檔上限。回傳 SV.run 的 deadline／per_stock_s（deadline 為 time.monotonic 刻度）。
    決策：維持跨股票平行（不改完全串行）——單檔最壞 120 秒，完全串行 3 檔就超過 13:14→13:17 的 180 秒窗口。"""
    kw = {"per_stock_s": STRATEGY_PER_STOCK_S}
    if mode == "final":
        hms = (os.environ.get("STRATEGY_DEADLINE_HHMMSS") or "13:17:00").strip()
        try:
            h_, m_, s_ = (int(x) for x in (hms.split(":") + ["0", "0"])[:3])
            now_ = datetime.now(TAIPEI_TZ)
            left = (now_.replace(hour=h_, minute=m_, second=s_, microsecond=0) - now_).total_seconds()
            kw["deadline"] = time.monotonic() + max(0.0, left)
        except Exception:  # noqa: BLE001
            pass
    return kw


def _mops_gap_ctx(sb, run_date, syms, name_map=None, dry=False):
    """【2026-11-15 盤中重訊缺口】回傳 (重訊資料時效文字, 新聞轉述提醒行 list)。
    時效：讀 mops_asof:日期（盤中重抓時寫入）；沒有就補一次 HEAD；仍取不到則明確寫『時間不明』，不默默當成無重訊。
    轉述：news_items 標題含「公告」「重訊」且提到候選／持倉者，只提醒、不參與判定、不餵 AI。任何失敗都不影響戰卡。"""
    import mops_gap as _MG
    txt, lines = _MG.asof_text(None), []
    try:
        sess = None
        if not dry:
            import premarket as _pm
            sess = _pm.make_session()
        _a, txt = _MG.asof_for_display(sb, run_date, session=sess)
    except Exception as e:  # noqa: BLE001
        print(f"[重訊時效] 略過：{type(e).__name__}")
    try:
        nm = name_map or {}
        hits = _MG.load_relay(sb, [str(x) for x in syms]) if not dry else {}
        lines = _MG.relay_lines(hits, lambda s_: f"{nm.get(s_, '')}({s_})" if nm.get(s_) else str(s_))
        if hits:
            print(f"[新聞轉述提醒] {len(hits)} 檔有含「公告／重訊」的新聞（只提醒，不參與判定）")
    except Exception as e:  # noqa: BLE001
        print(f"[新聞轉述提醒] 略過：{type(e).__name__}")
    return txt, lines


def _strategy_llm_chain(side="long", validate=None):
    """AI 戰略推演的 LLM 呼叫鏈（本體在 warroom_core.build_strategy_llm_chain，排程端與網頁端共用）。
    這裡只把排程端的 NVIDIA 金鑰與 Gemini 模型選擇（本檔的 _gemini_pick_model）傳進去。"""
    return build_strategy_llm_chain(NVIDIA_API_KEY, side, validate, gemini_pick=lambda k: _gemini_pick_model(k))


def stage_short_open_card(sb):
    """【2026-10-29 老闆：做空是早上進場，AI 戰略推演也要在開盤後出現】09:03 對主戰清單「空方觀察」逐檔用永豐金快照的開盤價確認：
    查8 開高 3～7%／分點空單 1～7% 才算過關（其餘列出不空原因）；過關的標的套 AI 戰略推演，Telegram 推播並存 system_config「short_open:日期」
    （主戰區 UI 讀這份，從不呼叫 LLM）。同日只跑一次推播（已有結果就沿用、不重打）；LLM 同日同檔只呼叫一次。只查行情、不下單。"""
    import tail_card as TK
    import strategy_view as SV
    now = datetime.now(TAIPEI_TZ)
    run_date = now.strftime("%Y-%m-%d")
    if not is_trading_day():
        return "非交易日"
    dry = (os.environ.get("BT_DRY_RUN") or "").strip() == "1"
    key = f"short_open:{run_date}" + (":dry" if dry else "")
    try:
        _prev = get_config(sb, key, None)
        _prev = json.loads(_prev) if isinstance(_prev, str) else (_prev or {})
    except Exception:  # noqa: BLE001
        _prev = {}
    if _prev.get("cards") is not None and not dry:
        return "今天已確認過（沿用，不重複推播／不重打 LLM）"
    try:
        raw = get_config(sb, f"focus_list:{run_date}", None)
        fl = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except Exception:  # noqa: BLE001
        fl = {}
    shorts = [x for x in (fl.get("list") or []) if x.get("direction") == "short"]
    if not shorts:
        note = "今天主戰清單沒有空方觀察"
        print(f"[做空開盤確認] {note}")
        return note
    api = _wc.open_shioaji_readonly(os.environ.get("SHIOAJI_API_KEY", "").strip(), os.environ.get("SHIOAJI_SECRET_KEY", "").strip())
    snaps = {}
    if api is not None:
        try:
            snaps = _sj_snaps(api, [x["symbol"] for x in shorts])
        finally:
            try:
                api.logout()
            except Exception:  # noqa: BLE001
                pass
    cards = [TK.short_decide(x, (snaps.get(x["symbol"]) or {}).get("open"), x.get("ref_close")) for x in shorts]
    n_pass = sum(1 for c in cards if c["decision"] == "short")
    funnel = f"空方初選 {len(cards)} 檔 → 開盤價過關 {n_pass} 檔" + (f"｜擋下 {len(cards) - n_pass} 檔" if len(cards) - n_pass else "")
    calls = 0
    if n_pass and not dry:
        try:
            if NVIDIA_API_KEY or _gemini_keys() or (os.environ.get("DEEPSEEK_API_KEY") or "").strip():
                try:
                    _raw_c = get_config(sb, f"ai_strategy:{run_date}", None)
                    cache = json.loads(_raw_c) if isinstance(_raw_c, str) else (_raw_c or {})
                except Exception:  # noqa: BLE001
                    cache = {}
                todo = []
                for c in cards:
                    if c["decision"] != "short":
                        continue
                    hit = (cache.get(str(c["symbol"])) or {}).get("open")
                    if isinstance(hit, dict) and hit.get("stance"):
                        c["ai"] = hit
                    else:
                        todo.append(c)
                if todo:
                    chain_ = _strategy_llm_chain("short")
                    ncall = [0]

                    def _llm(s_, u_):
                        ncall[0] += 1
                        return chain_(s_, u_)
                    _refresh_news_intraday(sb)
                    news_ = _strategy_news(sb, [str(c["symbol"]) for c in todo], run_date)
                    _a_ev, _ = _mops_gap_ctx(sb, run_date, [], dry=dry)
                    for _v in news_.values():
                        _v["mops_asof"] = _a_ev
                    fresh = SV.run(todo, "", _llm, funnel=funnel, side="short", news=news_,
                                   per_stock_s=STRATEGY_PER_STOCK_S)
                    calls = ncall[0]
                    for c in todo:
                        a_ = fresh.get(str(c["symbol"]))
                        if a_ and "stance" in a_:
                            c["ai"] = a_
                            cache.setdefault(str(c["symbol"]), {})["open"] = a_
                    sb.table("system_config").upsert({"config_key": f"ai_strategy:{run_date}", "config_value": json.dumps(cache, ensure_ascii=False, default=str)},
                                                     on_conflict="config_key").execute()
        except Exception as e:  # noqa: BLE001
            print(f"[做空開盤確認] AI 推演略過：{type(e).__name__}")
    try:
        nm = _tg_name_map() or {}
    except Exception:  # noqa: BLE001
        nm = {}
    _a_msg, _r_msg = _mops_gap_ctx(sb, run_date, [x["symbol"] for x in shorts], nm, dry=dry)
    for c in cards:   # 推演結果顯示「重訊資料截至 HH:MM」（只加在顯示用副本，不改快取）
        if isinstance(c.get("ai"), dict) and c["ai"].get("stance"):
            c["ai"] = dict(c["ai"], mops_asof=_a_msg)
    msg = TK.short_message(run_date, cards, nm, funnel=funnel, mops_asof=_a_msg, relay=_r_msg)
    if not dry:
        _notify_quiet(msg)
    results = [{"symbol": c["symbol"], "source": "空方觀察", "rule": "開盤確認", "pass": c["decision"] == "short",
                "detail": (c.get("entry") if c["decision"] == "short" else "；".join(c.get("why") or [])), "ai": c.get("ai"), "funnel": funnel}
               for c in cards]
    payload = {"date": run_date, "at": now.strftime("%H:%M"), "cards": cards, "results": results, "funnel": funnel}
    if dry:
        payload["msg"] = msg
    try:
        sb.table("system_config").upsert({"config_key": key, "config_value": json.dumps(payload, ensure_ascii=False, default=str)},
                                         on_conflict="config_key").execute()
    except Exception as e:  # noqa: BLE001
        print(f"[做空開盤確認] 存檔失敗：{type(e).__name__}")
    note = f"空方 {len(cards)} 檔、開盤過關 {n_pass}、快照 {len(snaps)}、LLM 呼叫 {calls} 次"
    print(f"[做空開盤確認] {note}")
    _log_stage_run(sb, "short_open_card" + ("_dry" if dry else ""), run_date, picked_count=len(cards), executed_count=n_pass,
                   gate_status="normal" if snaps else "warning", note=note)
    return note


def stage_tail_prep(sb):
    """【2026-10-23】12:33 尾盤預備戰卡（13:17 定版前的預告，讓老闆午休前就知道今天可能買哪幾檔、價位與停損）。"""
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        note = _tail_card_run(sb, "prep")
        _log_stage_run(sb, "tail_prep" + ("_dry" if (os.environ.get("BT_DRY_RUN") or "").strip() == "1" else ""), run_date,
                       gate_status="normal", note=str(note)[:300])
    except Exception as e:  # noqa: BLE001
        _log_stage_run(sb, "tail_prep", run_date, gate_status="error", note=f"例外：{type(e).__name__}: {str(e)[:200]}")
        raise
    return note


def stage_focus_tail_check(sb):
    """【2026-10-23 改】13:20 尾盤定版：改由 _tail_card_run(final) 產生（主戰清單多時點規則＋熱門區域＋持有中），
    仍寫 focus_tail:日期（主戰區顯示用，並多存進場價與持有計畫，給之後每天追蹤「續抱或賣」）。"""
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    if not is_trading_day():
        return "非交易日"
    try:
        note = _tail_card_run(sb, "final")
        _log_stage_run(sb, "focus_tail_check", run_date, gate_status="normal", note=str(note)[:300])
        return note
    except Exception as e:  # noqa: BLE001
        print(f"[尾盤定版] 新版失敗、改用舊版：{type(e).__name__}")
    return _stage_focus_tail_check_v1(sb)


def _stage_focus_tail_check_v1(sb):
    """【2026-10-22 老闆：改 09:30／11:00／12:30 多時點判斷】13:20 對主戰清單做多股做「尾盤進場確認」（規則見 tail_check.py，
    來自多時點組合 5 年回測 id=686）。永豐金當日 1 分K（一次性查詢、只查行情、不下單），結果推播＋存 system_config「focus_tail:日期」。
    （2026-10-23 起為備援：新版 _tail_card_run 失敗才用）"""
    import tail_check as TC
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    if not is_trading_day():
        return "非交易日"
    try:
        raw = get_config(sb, f"focus_list:{run_date}", None)
        fl = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except Exception:  # noqa: BLE001
        fl = {}
    longs = [x for x in (fl.get("list") or []) if x.get("direction") == "long"]
    results = []
    if longs:
        kb = {}
        api = _wc.open_shioaji_readonly(os.environ.get("SHIOAJI_API_KEY", "").strip(), os.environ.get("SHIOAJI_SECRET_KEY", "").strip())
        if api is not None:
            try:
                kb, _diag = _wc.fetch_shioaji_kbars_today(api, [x["symbol"] for x in longs], run_date, max_symbols=12)
            finally:
                try:
                    api.logout()
                except Exception:  # noqa: BLE001
                    pass
        for x in longs:
            results.append(TC.evaluate(x, kb.get(x["symbol"])))
    try:
        sb.table("system_config").upsert({"config_key": f"focus_tail:{run_date}",
                                          "config_value": json.dumps({"date": run_date, "at": datetime.now(TAIPEI_TZ).strftime("%H:%M"),
                                                                      "results": results}, ensure_ascii=False)},
                                         on_conflict="config_key").execute()
    except Exception as e:  # noqa: BLE001
        print(f"[尾盤確認] 存檔失敗：{type(e).__name__}")
    try:
        _nm = {k: v for k, v in (_tg_name_map() or {}).items()}
    except Exception:  # noqa: BLE001
        _nm = {}
    notify_telegram(TC.message(run_date, results, {s: n for s, n in _nm.items()} if isinstance(_nm, dict) else {}))
    n_ok = sum(1 for r in results if r.get("pass"))
    msg = f"尾盤確認：做多 {len(longs)} 檔、通過 {n_ok}、不過 {sum(1 for r in results if r.get('pass') is False)}、無法判斷 {sum(1 for r in results if r.get('pass') is None)}"
    print(f"[尾盤確認] {msg}")
    _log_stage_run(sb, "focus_tail_check", run_date, picked_count=len(longs), executed_count=n_ok, gate_status="normal", note=msg[:300])
    return msg


def stage_tail_entry(sb):
    """
    【V160 R43 新增】13:00觸發、等到13:20才真正動作的尾盤進場階段，取代原本
    9:01的開盤價進場。

    為什麼改成尾盤：總指揮官的交易邏輯——收盤前K線型態已大致底定（確認帶量
    突破壓力線、收出長下影線等），此時進場能確認實質買盤，避免早盤假突破
    騙線。09:01開盤價過濾（跳空風險攔截）因此被這個階段取代——尾盤進場當下
    不存在開盤跳空的問題，那個過濾機制本身也就沒有存在的必要。

    13:00觸發、等到13:20動作：緩解GitHub Actions排程cron的執行時間不精準
    問題（實測/官方文件都提過可能延遲數分鐘到十幾分鐘）。早一點觸發、
    程式自己睡到目標時間，比直接把cron設在13:20、又擔心它延遲跑到收盤後
    更可靠。

    籌碼面資料的已知限制：13:15-13:25進場當下，當天的三大法人/籌碼資料
    還沒公布（收盤後才更新），所以R41那些籌碼類因子在尾盤決策時只能用
    「昨天」的資料——這是市場資料的物理限制，不是系統缺陷，總指揮官已經
    知悉並接受這個取捨。

    三態閘門的執行邏輯：
      🟢 多頭順風：100%執行做多候選，做空候選全部跳過(不進場)
      🚨 恐慌熔斷：100%執行做空候選，做多候選全部跳過
      🟡 對沖模式：做多/做空候選都執行——在目前「各買1張、報酬率等權」的
                  資金模型下，沒有「50%資金」這個概念，等權模型下「兩邊
                  都執行」自然就是最貼近「多空各半」精神的做法（規格書
                  原本設想的50/50資金分配，是舊的金額制思維，此處記錄
                  這個對應關係，之後如果改回金額制需要重新設計這裡）。

    既有持倉的出場判斷改用 decide_exit_reason（MA5/10破線出場、MA60支撐/
    站上均線回補），取代舊的固定%停損停利。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    if not is_trading_day():
        print(f"⏭️ {run_date} 非交易日（週末），略過尾盤進場階段")
        notify_telegram(f"⏭️ [{run_date}] 非交易日，今日不進場、不出場")
        return

    # 【2026-10-23】尾盤定版戰卡改在「等 13:20 之前」先跑（約 1 分鐘：多時點規則用 12:30 資料早已確定，只差現價），
    # 才不會拖慢下面 13:20 的波段進出場；獨立 try，失敗不影響進出場。
    try:
        stage_focus_tail_check(sb)
    except Exception as _tce:  # noqa: BLE001
        print(f"[尾盤確認] 略過：{type(_tce).__name__}")

    # 【等到13:20】13:00觸發後先睡到目標時間，過了13:20才執行就不睡。
    # 【R96修復，重大bug】原本datetime.now()沒指定時區，UTC環境下實際睡眠
    # 從20分鐘暴增到8小時20分。改用datetime.now(TAIPEI_TZ)，見開發歷程.md。
    now = datetime.now(TAIPEI_TZ)
    target = now.replace(hour=13, minute=20, second=0, microsecond=0)
    wait_sec = (target - now).total_seconds()
    if wait_sec > 0:
        print(f"[尾盤進場] 目前台灣時間 {now.strftime('%H:%M:%S')}，"
              f"等待 {int(wait_sec)} 秒到13:20再動作")
        time.sleep(wait_sec)

    # 【R96新增】股票代號→名稱對照表，供出場推播訊息使用（見下面exits.append
    # 那段）。抓取失敗時_tail_entry_name_map是空dict，呼叫端.get(code, code)
    # 會自然退回顯示代號本身，不會讓整個尾盤出場流程因為這個附加功能失敗。
    try:
        _tail_entry_name_map = fetch_name_map(fetch_taiwan_stock_info_raw())
    except Exception as e:
        print(f"[尾盤進場] 股票名稱對照表抓取失敗（不影響出場邏輯本身）：{e}")
        _tail_entry_name_map = {}

    # 讀今天的三態閘門判斷。日期對不上(閘門階段沒跑成功/資料是舊的)時，
    # 保守假設多頭順風，並在log註記這個異常情況，不悄悄用可能過期的模式。
    gate_mode = get_config(sb, "today_gate_mode", "bull")
    gate_date = get_config(sb, "today_gate_date", "")
    gate_stale = (gate_date != run_date)
    if gate_stale:
        gate_mode = "bull"
        print(f"⚠️ 今天的閘門判斷日期({gate_date})跟今天({run_date})對不上，"
              f"保守假設多頭順風，並繼續記錄這個異常")

    # 1) 進場：pending → holding，依三態模式決定要執行哪一側，
    #    entry_price 改用「這一刻」的真實現價（原本沿用22:00選股時的estimate，
    #    R43尾盤進場後這個estimate已經是超過12小時前的舊資料，不能再用）。
    duplicated = 0
    executed = 0
    skipped_by_mode = 0
    short_regime_blocked = 0
    expired_pending = 0
    data_blocked = price_blocked = price_frozen = 0   # 【R76】缺法人取消／缺當日價未進場／缺當日價凍結出場
    try:
        _bcfg_tail = _bt_cfg(sb)
    except Exception:
        _bcfg_tail = {}
    _short_hs_pct = float(_bcfg_tail.get("short_hard_stop_pct", 6.0) or 0) or None
    _entered_labels = []   # 【2026-10-15】進場名單（Telegram 顯示股名、方向、進場價）
    _entered_ids = set()   # 這一輪才剛進場的單：不得在同一輪立刻跑出場檢查(否則變成進場即出場的假單)
    try:
        pend = sb.table("system_portfolio").select("*").eq("status", "pending").execute().data or []
        try:
            cur_hold = (sb.table("system_portfolio").select("symbol,side")
                        .eq("status", "holding").execute().data) or []
        except Exception as e:
            print(f"[stage_tail_entry-診斷] ⚠️ 查詢目前持倉失敗，將視為「目前沒有任何持倉」繼續："
                  f"{type(e).__name__}: {e}——這可能導致對已持有的標的重複建倉，若這次尾盤進場"
                  f"結果出現本來就有的持股，請優先檢查這個原因。")
            cur_hold = []
        seen = {(h.get("symbol"), h.get("side", "long")) for h in cur_hold}
        # 【2026-10-05 新增，掛單有效期(TTL)】勝率分析查出：掛單從不過期——閘門連續幾天是 bull 時
        # 做空掛單一路累積(最多 80 筆)，轉成 panic 那天(9/29)一次進場 200 檔、出場 168 檔。
        # 選股訊號只該在「選股後的下一個交易日」執行，過期(選股日 < 前一個交易日)的一律取消。
        try:
            _pt = _prev_trading_day(datetime.now(TAIPEI_TZ).date())
            _prev_td_s = _pt.strftime("%Y-%m-%d") if _pt else ""
        except Exception:
            _prev_td_s = ""
        _fresh_pend = []
        for p in pend:
            if p.get("trade_type") == "swing_bt":
                continue   # 回測規則的掛單由 stage_bt_nightly 以「隔日開盤價」成交，這裡不碰（也不套 TTL）
            _sd = str(p.get("entry_date") or "")[:10]
            if (_prev_td_s and _sd and _sd < _prev_td_s and p.get("trade_type") != "intraday"):
                sb.table("system_portfolio").update({
                    "status": "cancelled", "exit_reason": "pending_expired",
                }).eq("id", p["id"]).execute()
                expired_pending += 1
                continue
            _fresh_pend.append(p)
        pend = _fresh_pend
        # 【2026-10-07】舊評分做空：新進場必須盤勢=calm（近 5 年回測做空只有低波動時勝率 >5 成；急殺／修正／高波動時軋空）。
        # 盤勢狀態用 bt_nightly 每晚寫的 regime_state_v1（缺失/過期 → 不新增空單）；既有空單的出場不受影響。
        _short_regime_ok, _short_regime_msg = True, ""
        if any(p.get("side") == "short" for p in pend) and _bcfg_tail.get("old_short_gate", True):
            try:
                _rs_raw = get_config(sb, "regime_state_v1", "")
                _rs = _rs_raw if isinstance(_rs_raw, dict) else (json.loads(_rs_raw) if isinstance(_rs_raw, str) and _rs_raw.strip() else {})
                _short_regime_ok, _short_regime_msg = _sg.short_regime_ok(_rs, expected_asof=_prev_td_s or None)
            except Exception as _re:
                _short_regime_ok, _short_regime_msg = False, f"讀取盤勢狀態失敗：{type(_re).__name__}"
            print(f"[尾盤進場] 做空盤勢檢查：{'放行' if _short_regime_ok else '不放行'}｜{_short_regime_msg}")
        for p in pend:
            side = p.get("side", "long")
            if side == "short" and not _short_regime_ok:
                sb.table("system_portfolio").update({
                    "status": "cancelled", "exit_reason": "short_regime_block",
                }).eq("id", p["id"]).execute()
                short_regime_blocked += 1
                continue
            # 三態模式決定這一側今天要不要執行
            if gate_mode == "bull" and side == "short":
                skipped_by_mode += 1
                continue
            if gate_mode == "panic" and side == "long":
                skipped_by_mode += 1
                continue
            # hedge模式兩側都執行，不跳過

            key = (p.get("symbol"), side)
            if key in seen:
                sb.table("system_portfolio").update({
                    "status": "cancelled", "exit_reason": "duplicate_skip",
                }).eq("id", p["id"]).execute()
                duplicated += 1
                continue
            seen.add(key)

            sig = compute_full_signal_for(p["symbol"], sb=sb)
            if not sig:
                # 抓不到即時價就不進場，保留pending狀態，下次執行時再試
                continue
            _blk = _signal_block_reason(sig)
            if _blk == "inst" and p.get("trade_type") != "intraday":
                # 【R76】這張單的分數缺了法人因子（可能是資料齊全前就掛出的）：取消，不進場
                sb.table("system_portfolio").update({
                    "status": "cancelled", "exit_reason": "data_incomplete_inst",
                }).eq("id", p["id"]).execute()
                data_blocked += 1
                continue
            if sig.get("price_stale") or sig.get("hist_gap"):  # 現價過期或日K不完整：保留掛單，不執行新進場
                price_blocked += 1
                continue
            real_entry_price = sig["price"]
            # entry_date 一併改成「實際進場日」：原本留著選股日(常是午夜後重跑的隔天甚至週六)，
            # 持有天數與時間停損都因此失真。
            sb.table("system_portfolio").update({
                "status": "holding", "entry_price": real_entry_price, "entry_date": run_date,
            }).eq("id", p["id"]).execute()
            _entered_ids.add(p["id"])
            _entered_labels.append(f"{_tail_entry_name_map.get(p['symbol'], p['symbol'])}({p['symbol']})"
                                   f"{'做多' if side == 'long' else '做空'}@{real_entry_price}")
            executed += 1
    except Exception as e:
        print(f"尾盤進場錯誤: {e}")

    # 2) 出場：檢查既有 holding，改用新的MA破線/支撐回補規則
    exits = []
    total_pnl = 0.0   # 【R96新增】當日出場總盈虧加總，供推播訊息顯示總結，不用逐檔自己心算
    dup_holding_skip = 0
    try:
        holds = (sb.table("system_portfolio").select("*")
                .eq("status", "holding").eq("trade_type", "swing").execute().data) or []
        seen_hold_keys = set()
        deduped_holds = []
        for h in sorted(holds, key=lambda x: x.get("id", 0)):
            k = (h.get("symbol"), h.get("side", "long"))
            if k in seen_hold_keys:
                sb.table("system_portfolio").update({
                    "status": "cancelled", "exit_reason": "duplicate_holding_cleanup",
                }).eq("id", h["id"]).execute()
                dup_holding_skip += 1
                continue
            seen_hold_keys.add(k)
            deduped_holds.append(h)

        for h in deduped_holds:
            if h.get("id") in _entered_ids:
                continue   # 剛進場的單至少持有到下一個交易日才檢查出場（修「進場即出場」假單，約佔 swing 已平倉的 67%）
            sig = compute_full_signal_for(h["symbol"], sb=sb)
            if not sig:
                continue
            if sig.get("price_stale"):        # 【R76】缺當日價：凍結，不用舊價平倉
                price_frozen += 1
                continue
            cur = sig["price"]
            side = h.get("side", "long")
            entry = float(h.get("entry_price", 0) or 0)
            reason = decide_exit_reason(side, cur, sig["ma5"], sig["ma10"], sig["ma60"], sig["vol_ratio"],
                                        is_overheated=sig.get("is_overheated", False),
                                        entry=entry, short_hard_stop_pct=_short_hs_pct)
            if reason:
                shares = int(h.get("shares", 0) or 0)
                pnl = (cur - entry) * shares * 1000 if side == "long" else (entry - cur) * shares * 1000
                roi = (pnl / (entry * shares * 1000) * 100) if entry > 0 and shares > 0 else 0.0
                sb.table("system_portfolio").update({
                    "status": "closed", "exit_date": run_date, "exit_price": cur,
                    "exit_reason": reason, "realized_pnl": round(pnl, 0), "realized_roi": round(roi, 2),
                }).eq("id", h["id"]).execute()
                _reason_zh = {"ma_break": "跌破均線", "support_reached": "來到支撐回補",
                             "ma_reclaim": "站上均線回補", "hard_stop": "空單硬性停損",
                             "resistance_reached": "漲多獲利了結"}.get(reason, reason)
                # 【R96新增】股票名稱＋盈虧結論——原本只有代號＋報酬率%，補上
                # fetch_name_map()名稱對照+實際損益金額(pnl)，金額比百分比更直觀。
                _pnl_word = "獲利" if pnl > 0 else ("虧損" if pnl < 0 else "打平")
                _name = _tail_entry_name_map.get(h['symbol'], h['symbol'])
                exits.append(f"{_name}({h['symbol']})({'做多' if side=='long' else '做空'},{_reason_zh},"
                            f"{roi:+.1f}%,{_pnl_word}{abs(round(pnl)):,.0f}元)")
                total_pnl += pnl   # 【R96新增】累加進當日總盈虧
    except Exception as e:
        print(f"尾盤出場檢查錯誤: {e}")

    dup_note = f"；略過重複{duplicated}檔" if duplicated else ""
    if short_regime_blocked:
        dup_note += f"；盤勢不利取消做空掛單{short_regime_blocked}筆"
    if expired_pending:
        dup_note += f"；取消過期掛單{expired_pending}筆"
    _data_note = ""
    if data_blocked or price_blocked:
        _data_note += f"；資料不足未進場{data_blocked + price_blocked}筆（缺法人取消{data_blocked}、缺當日價保留{price_blocked}）"
    if price_frozen:
        _data_note += f"；缺價凍結{price_frozen}檔持倉（無當日價，不判斷出場）"
    dup_note += _data_note
    dup_hold_note = f"；清除重複持倉{dup_holding_skip}檔" if dup_holding_skip else ""
    mode_note = f"；閘門模式={gate_mode}" + ("(⚠️日期過期改保守)" if gate_stale else "")
    sb.table("system_run_log").insert({
        "run_date": run_date, "stage": "tail_entry", "picked_count": 0, "executed_count": executed,
        "gate_status": gate_mode, "note": f"進場{executed}檔；出場{len(exits)}檔{dup_note}{dup_hold_note}{mode_note}",
    }).execute()
    msg = f"⚡ [{run_date}] 尾盤進場執行（13:20）\n閘門模式：{gate_mode}\n進場：{executed} 檔"
    if _entered_labels:
        msg += "\n進場名單：" + "、".join(_entered_labels)
    if skipped_by_mode:
        msg += f"（依閘門模式跳過 {skipped_by_mode} 檔）"
    if duplicated:
        msg += f"（另略過重複 {duplicated} 檔）"
    if _data_note:
        msg += "\n⚠️ " + _data_note.lstrip("；")
    if dup_holding_skip:
        msg += f"\n⚠️ 偵測並清除 {dup_holding_skip} 檔重複持倉（可能是排程曾誤觸發，建議檢查GitHub Actions執行紀錄）"
    if exits:
        msg += "\n出場：" + "、".join(exits)
        # 【R96新增，總指揮官反映「沒有當日賣出的總盈利or虧損金額」】逐檔的
        # 盈虧金額已經在exits裡各自標注，這裡再加一行「今天出場加總起來到底
        # 是賺是賠」的總結——不用自己一檔一檔心算加總，一眼看今天出場整體
        # 表現。只在有出場時才顯示這行，沒有出場時不留一行「總盈虧0元」的
        # 無意義訊息。
        _total_word = "獲利" if total_pnl > 0 else ("虧損" if total_pnl < 0 else "打平")
        msg += f"\n💰 今日出場總計：{_total_word} {abs(round(total_pnl)):,.0f} 元（共{len(exits)}檔）"
    notify_telegram(msg)



def _cleanup_old_broker_flows(sb, keep_days=None):   # 【2026-10-07】365→90、【2026-11-15】→60（共用常數 db_maintenance.BROKER_FLOWS_KEEP_DAYS）
    """
    【2026-11-15】保留期改由 db_maintenance.BROKER_FLOWS_KEEP_DAYS（60 天）統一；刪除一律走
    db_maintenance.prune_table（刪前先匯出到 Storage 並校驗，失敗不刪），不再直接 DELETE。
    下方 R98／R74 的歷史註解（365 天、31 天）僅供沿革參考，已不適用。
    【R98新增，總指揮官方案二拍板：延長保留期至365天，供長期券商行為分析
    (哪些券商最常對特定股票隔日沖/當沖)使用】原本31天保留期只夠短期籌碼
    校正，無法累積出「這家券商過去一年在這檔股票上做了幾次隔日沖」這種
    統計。已估算365天全量儲存成本約173-213MB，佔Supabase免費額度500MB的
    35-43%，有餘裕（估算依據：R74估算的每日新增量×365天，實際因R97續25
    後範圍改為「持倉+雷達+波段候選+當沖候選+turnover_universe」而非全市場
    1076檔，實際佔用會低於這個估算上限）。
    【R74原註解，保留】全市場天天抓分點，估算每天新增約32,000筆(1076檔×約30筆)、
    5-8MB，一年下來會累積到1.3-2GB，可能超過Supabase免費方案的資料庫
    空間上限。連續買超判讀最多只看近幾天到一個月的變化，沒必要無限期
    保留全市場歷史，所以只保留最近31天，超過的自動清掉，讓儲存空間
    穩定在可控範圍（估算約150-240MB）。

    放在stage_broker_flows每次執行的最後面做，不用另外開一個排程時段——
    反正這個階段本來就會連進broker_flows寫資料，順手清一次舊資料成本
    很低。
    """
    try:
        import db_maintenance as _dbm
        if keep_days is None:
            keep_days = _dbm.BROKER_FLOWS_KEEP_DAYS
        _arch = _dbm.default_archiver(sb)
        if _arch is None:
            print("[券商分點] 匯出器不可用（Storage 設定缺漏），為避免遺失資料略過清舊；交由 db_maintenance 處理")
            return
        _r = _dbm.prune_table(sb, "broker_flows", "log_date", keep_days, archiver=_arch)
        if _r.get("error"):
            print(f"[券商分點] 清理舊資料未完成（不刪除）：{_r['error']}")
        else:
            print(f"[券商分點] 已清理 {_r['cutoff']} 之前的舊資料（只保留最近{keep_days}天；匯出 {_r['archived_rows']} 列）")
    except Exception as e:
        print(f"[券商分點] 清理舊資料失敗：{e}")


def get_broker_flows_target_symbols(sb):
    """
    【R97續25新增，總指揮官要求擴大券商分點補齊範圍；R98再擴大第五個來源】
    組合「持倉 + 雷達 + 今日波段候選(route2_watchlist) + 今日當沖候選
    (intraday_candidate_pool) + turnover_universe全部symbol」的聯集——
    原本只有持倉+雷達，R97續25加上當天篩選出來的當沖/波段候選，R98再加上
    turnover_universe（過去365天內曾通過週轉率粗篩的股票），這些股票是
    最值得長期追蹤分點行為的標的，不該漏掉。

    雷達清單(pinned_stocks)存在Supabase的user_state表(state_key=
    'commander_main')，是持久化資料，排程端(沒有瀏覽器session)讀得到，
    跟get_backtest_symbol_pool()用的同一套讀取方式。

    回傳排序過的symbol list（去重，維持穩定順序方便分批時可預期）。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    symbols = set()
    try:
        rows = (sb.table("system_portfolio").select("symbol")
                .in_("status", ["holding", "pending"]).execute().data or [])
        symbols.update(_clean_symbol(r.get("symbol")) for r in rows if r.get("symbol"))
    except Exception as e:
        print(f"[券商分點-範圍] 讀取system_portfolio(持倉)失敗：{e}")
    try:
        res = sb.table("user_state").select("state_value").eq("state_key", "commander_main").limit(1).execute()
        if res.data:
            state = res.data[0].get("state_value", {}) or {}
            symbols.update(_clean_symbol(k) for k in (state.get("pinned_stocks") or {}).keys())
    except Exception as e:
        print(f"[券商分點-範圍] 讀取user_state(雷達)失敗：{e}")
    try:
        rows = (sb.table("route2_watchlist").select("symbol")
                .eq("trade_date", run_date).execute().data or [])
        symbols.update(_clean_symbol(r.get("symbol")) for r in rows if r.get("symbol"))
    except Exception as e:
        print(f"[券商分點-範圍] 讀取route2_watchlist(波段候選)失敗：{e}")
    try:
        rows = (sb.table("intraday_candidate_pool").select("symbol")
                .eq("trade_date", run_date).execute().data or [])
        symbols.update(_clean_symbol(r.get("symbol")) for r in rows if r.get("symbol"))
    except Exception as e:
        print(f"[券商分點-範圍] 讀取intraday_candidate_pool(當沖候選)失敗：{e}")
    # 【R98新增，總指揮官方案二拍板第3項】第五個來源：turnover_universe
    # 全部symbol——這張表累積「過去365天內曾通過週轉率粗篩」的股票，範圍
    # 比單日候選池大很多（估計300-400檔甚至更多），是達成「長期券商行為
    # 分析」目標的關鍵補齊——沒有這個來源，分點資料永遠只覆蓋當天熱門股，
    # 累積不出「這檔股票過去一年被哪些券商反覆隔日沖」的統計。
    try:
        rows = sb.table("turnover_universe").select("symbol").execute().data or []
        symbols.update(_clean_symbol(r.get("symbol")) for r in rows if r.get("symbol"))
    except Exception as e:
        print(f"[券商分點-範圍] 讀取turnover_universe(週轉率宇宙)失敗：{e}")
    return sorted(s for s in symbols if s)


def _broker_rows_from_dj_df(code, log_date, df):
    """DJ DataFrame → broker_flows 寫入列（含 2026-10-05 起新增的 broker_code / pct_of_volume）。純函式，方便單元測試。"""
    def _f(v):
        try:
            return None if v is None or pd.isna(v) else float(v)
        except Exception:
            return None
    rows = []
    for _, r in df.iterrows():
        rows.append({
            'symbol': code, 'log_date': log_date,
            'broker_name': str(r['broker_name']),
            'buy_shares': int(r['buy_shares']), 'sell_shares': int(r['sell_shares']),
            'net_shares': int(r['net_shares']),
            'avg_price': _f(r.get('avg_price')) if 'avg_price' in df.columns else None,
            'broker_code': (str(r['broker_code']) if 'broker_code' in df.columns and r.get('broker_code') is not None
                            and not (isinstance(r.get('broker_code'), float) and pd.isna(r.get('broker_code'))) else None),
            'pct_of_volume': _f(r.get('pct_of_volume')) if 'pct_of_volume' in df.columns else None,
        })
    return rows


def _upsert_broker_rows(sb, rows):
    """寫入 broker_flows；若資料庫還沒有 broker_code/pct_of_volume 欄位（尚未跑 migration）就退回不帶這兩欄再寫一次。"""
    try:
        sb.table("broker_flows").upsert(rows, on_conflict="symbol,log_date,broker_name").execute()
    except Exception as e:
        if "broker_code" in str(e) or "pct_of_volume" in str(e):
            slim = [{k: v for k, v in r.items() if k not in ("broker_code", "pct_of_volume")} for r in rows]
            sb.table("broker_flows").upsert(slim, on_conflict="symbol,log_date,broker_name").execute()
        else:
            raise


def _broker_symbols_on_date(sb, log_date, need_code=False, page=1000):
    """某資料日 broker_flows 已有資料的 symbol 集合（分頁取完，避免 PostgREST 每次最多 1000 列而低估已完成檔數）。
    need_code=True 時只算「已帶 broker_code」的列（舊版回補前寫入的列沒有）。"""
    out, start = set(), 0
    while True:
        q = sb.table("broker_flows").select("symbol").eq("log_date", log_date)
        if need_code:
            q = q.not_.is_("broker_code", "null")
        res = q.order("id").range(start, start + page - 1).execute()
        data = res.data or []
        out.update(r["symbol"] for r in data)
        if len(data) < page:
            break
        start += page
    return out


def _load_broker_rows_since(sb, since_date, page=1000):
    """讀 broker_flows 自 since_date 起「帶 broker_code」的列（分頁取完）。只取分類需要的欄位。"""
    out, start = [], 0
    while True:
        res = (sb.table("broker_flows")
               .select("symbol,log_date,broker_name,broker_code,buy_shares,sell_shares,net_shares")
               .gte("log_date", since_date).not_.is_("broker_code", "null")
               .order("id").range(start, start + page - 1).execute())
        data = res.data or []
        out.extend(data)
        if len(data) < page:
            break
        start += page
    return out


def compute_and_store_broker_style(sb, dates=None, recompute_last=2, lookback_cal_days=40, recompute_all=False, validate=False):
    """
    【2026-10-05 新增】把 broker_flows 的分點資料算成「型態彙總」（隔日沖型/建倉型/外資型買超佔比＋主導判讀），
    寫入 broker_style_daily，戰卡與戰情速覽直接讀這張小表（不必在網頁端每次重算幾萬列）。
    ・dates=None：補算「資料已有、但彙總還沒有」的交易日，另外永遠重算最近 recompute_last 個交易日
      （同一天的第二批抓取會讓當天的列增加）。dates=[...]：只算指定日期。recompute_all=True：回溯範圍內每個交易日都重算
      （歷史回補補進更早的日期後，後面日期的「歷史天數」會變長，需要整批重算一次）。
    ・分類規則見 broker_style.py。只用帶 broker_code 的列（2026-09-03 起，DJ 來源）。
    回傳寫入的列數；表不存在/讀取失敗時回 0（不影響呼叫端流程）。
    """
    since = (datetime.now(TAIPEI_TZ) - timedelta(days=lookback_cal_days)).strftime("%Y-%m-%d")
    try:
        rows = _load_broker_rows_since(sb, since)
    except Exception as e:
        print(f"[分點型態] 讀取 broker_flows 失敗：{type(e).__name__}: {str(e)[:120]}")
        return 0
    if not rows:
        print("[分點型態] 沒有帶 broker_code 的分點資料可算。")
        return 0
    tdates = _bstyle.trading_dates_from_rows(rows)
    if not tdates:
        return 0
    if recompute_all:
        need = list(tdates)
    elif dates is None:
        done = set()
        for d in tdates:
            try:
                r = sb.table("broker_style_daily").select("symbol").eq("log_date", d).limit(1).execute().data
            except Exception as e:
                print(f"[分點型態] 讀取 broker_style_daily 失敗（表可能尚未建立）：{type(e).__name__}: {str(e)[:120]}")
                return 0
            if r:
                done.add(d)
        need = [d for d in tdates if d not in done]
        for d in (tdates[-recompute_last:] if recompute_last > 0 else []):
            if d not in need:
                need.append(d)
    else:
        need = [d for d in dates if d in tdates]
    if not need:
        print("[分點型態] 各日彙總都已存在，不用做事。")
        return 0
    listed = list(getattr(_wc, "DAY_TRADER_BROKERS", []) or [])
    try:
        listed += list((_wc.get_dynamic_day_trader_brokers(sb) or {}).keys())
    except Exception:
        pass
    out = _bstyle.compute_style_rows(rows, need, listed, trading_dates=tdates)
    n = 0
    for i in range(0, len(out), 400):
        chunk = out[i:i + 400]
        try:
            sb.table("broker_style_daily").upsert(chunk, on_conflict="symbol,log_date").execute()
            n += len(chunk)
        except Exception as e:
            print(f"[分點型態] 寫入 broker_style_daily 失敗：{type(e).__name__}: {str(e)[:120]}")
            break
    print(f"[分點型態] 已計算並寫入 {n} 列（{len(need)} 個資料日：{need[0]}~{need[-1]}，"
          f"{len({o['symbol'] for o in out})} 檔）。")
    if validate:
        try:   # 分類預測力驗證（結果只寫私有表，公開日誌只印摘要數字）
            v = _bstyle.validate_predictive(rows, listed)
            print("[分點型態-驗證] " + "｜".join(f"{k}:n={x['n']},倒貨率={x['flip_rate']}%" for k, x in sorted(v.items())))
            sb.table("ui_selftest_reports").insert({
                "run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "broker_style_validate",
                "report": {"dates": tdates, "result": v, "n_symbols": len({o["symbol"] for o in out})}}).execute()
        except Exception as e:
            print(f"[分點型態-驗證] 失敗（不影響彙總）：{type(e).__name__}: {str(e)[:100]}")
    return n


def stage_broker_style(sb):
    """獨立階段：整批重算分點型態彙總（手動觸發用；日常由 stage_broker_flows 抓完後順手做增量補算）。"""
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    n = compute_and_store_broker_style(sb, recompute_all=True, validate=True)
    _log_stage_run(sb, "broker_style", run_date, n, n, "normal" if n else "no_change",
                   f"分點型態彙總寫入{n}列")


def stage_tpex_close_sync(sb):
    """【R72】上櫃每日收盤（tpex_close.py）→ official_open_data dataset=close_otc。只手動觸發；
    預設乾跑（只抓取與驗證）；環境變數 TPEX_CLOSE_DRY=0 才寫入。非 200 即停、不重試。公開日誌只印數量。"""
    import requests as _rq
    import tpex_close as _tc
    today = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    dry = os.environ.get("TPEX_CLOSE_DRY", "").strip() != "0"

    def _fetch():
        r = _rq.get(_tc.URL, headers={"Accept": "application/json", "User-Agent": "warroom-research/1.0"},
                    timeout=45, allow_redirects=False)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        return r.json()

    try:
        res = _tc.sync(sb, _fetch, today,
                       lambda iso: is_trading_day(datetime.strptime(iso, "%Y-%m-%d").replace(tzinfo=TAIPEI_TZ)), dry=dry)
    except Exception as e:  # noqa: BLE001
        res = {"status": "error", "reason": type(e).__name__}
    note = " ".join(f"{k}={v}" for k, v in res.items())
    print(f"[上櫃收盤] {note}")
    ok = res["status"] in ("filled", "already_ok", "dry")
    _log_stage_run(sb, "tpex_close_sync", today, res.get("n", 0), res.get("written", 0),
                   "normal" if ok else "warning", note[:300])
    return res


def _finmind_stage_get(dataset):
    """手動 FinMind 抓取階段共用：一次只用一組憑證（SNAP_HIST_TOKEN_INDEX，預設第 2 組，避開日常排程用的第 1 組），
    不輪替、不跟隨轉址。沒有憑證回 None。"""
    import requests as _rq
    tokens = [t.strip() for t in os.environ.get("FINMIND_TOKEN", "").split(",") if t.strip()]
    if not tokens:
        return None
    idx = int(os.environ.get("SNAP_HIST_TOKEN_INDEX") or 2)
    token = tokens[min(max(idx, 1), len(tokens)) - 1]

    def _get(sym, start, end):
        r = _rq.get("https://api.finmindtrade.com/api/v4/data",
                    params={"dataset": dataset, "data_id": sym, "start_date": start, "end_date": end},
                    headers={"Authorization": f"Bearer {token}"}, timeout=45, allow_redirects=False)
        if r.status_code != 200:
            return r.status_code, None
        js = r.json()
        if js.get("status") != 200:
            return int(js.get("status") or 400), None
        return 200, js.get("data")

    return _get


def _run_finmind_stage(sb, stage, label, dataset, module):
    today = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    dry = os.environ.get("SNAP_HIST_DRY", "").strip() != "0"
    _get = _finmind_stage_get(dataset)
    if _get is None:
        print(f"[{label}] 沒有 FinMind 憑證")
        return {"status": "no_token"}
    try:
        res = module.run(sb, _get, dry=dry)
    except Exception as e:  # noqa: BLE001
        res = {"status": "error", "reason": type(e).__name__}
    note = " ".join(f"{k}={v}" for k, v in res.items())
    print(f"[{label}] {note}")
    ok = res["status"] in ("complete", "partial", "dry")
    _log_stage_run(sb, stage, today, res.get("targets", 0), res.get("written", 0),
                   "normal" if ok else "warning", note[:300])
    return res


def stage_snapshot_hist_fetch(sb):
    """【R74】歷史日收盤 → 私有暫存（snapshot_hist.py），不寫正式表。只手動觸發；預設乾跑（SNAP_HIST_DRY=0 才寫暫存）。
    公開日誌只印數量。"""
    import snapshot_hist as _sh
    return _run_finmind_stage(sb, "snapshot_hist_fetch", "歷史收盤", "TaiwanStockPrice", _sh)


def stage_inst_hist_fetch(sb):
    """【R75】三大法人缺漏 → 私有暫存（inst_hist.py），不寫正式表。只手動觸發；預設乾跑（同 SNAP_HIST_DRY）。
    公開日誌只印數量。"""
    import inst_hist as _ih
    return _run_finmind_stage(sb, "inst_hist_fetch", "法人缺漏", _ih.DATASET, _ih)


def stage_tpex_broker_sync(sb):
    """【2026-10-12】櫃買 OpenAPI 熱門股證券商進出排行（分點補充，總公司層級）。每日 1 次，驗證後寫 tpex_broker_top。"""
    import tpex_broker_top as TB
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    msg = TB.sync(sb, today=datetime.now(TAIPEI_TZ).date())
    print(f"[櫃買券商排行] {msg}")
    status = "normal" if ("寫入" in msg or "略過" in msg) else "warning"
    _log_stage_run(sb, "tpex_broker_sync", run_date, gate_status=status, note=msg[:300])
    return msg


def stage_broker_flows(sb):
    """
    【V160 R72 新增，R96移除自動排程，R97續25重新設計並恢復自動排程】

    背景（R96曾經拿掉自動排程的原因）：原本全市場~1078檔都抓、走HiStock
    爬蟲，GitHub Actions的IP長期被HiStock擋、幾乎每次執行都失敗，總指揮官
    當時決定拿掉自動cron，改成只能手動觸發、靠使用者自己家用網路IP執行。

    【R97續25重新評估，實測驗證】fetch_branch_data_with_fallback()現在是
    「FinMind Sponsor分點資料優先、失敗才退回HiStock」——這次總指揮官要求
    改回自動排程前，先手動觸發一次實測驗證：FinMind Sponsor在GitHub
    Actions這組IP上確認可以正常取得分點資料（不是走容易被擋的爬蟲，是
    正式API），但額度有限——實測單次執行大約在30幾檔後開始連續失敗
    （FinMind額度用盡+HiStock備援也連不上），觸發既有的早期斷路器提早
    中止。這證實了總指揮官原本的判斷：一次要求234/340檔規模會撞到限制，
    但根因是「FinMind分點資料額度」不是「HiStock擋IP」，兩者需要的解法
    不同——這裡改成「分批」而非「整批硬撐」。

    範圍擴大：原本只抓持倉+雷達，這次加上get_broker_flows_target_symbols()
    組合的「持倉+雷達+今日波段候選+今日當沖候選」聯集。

    分批設計：不要求一次抓完全部，每次執行只處理一批（預設30檔，可用
    環境變數BROKER_FLOWS_BATCH_SIZE覆蓋），用跟網頁版「補跑今日券商
    分點」同一套斷點續傳邏輯——今天broker_flows已經有記錄的symbol視為
    做過，只抓「今天還缺的」。這代表：cron排程當天觸發幾次，就自動累積
    抓幾批，抓完的以後的觸發會自動偵測「今天都缺的都抓完了」直接快速
    結束，不會浪費任何運算資源，也不需要精算「剛好幾批」。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:   # 【2026-10-12】分點補充來源（官方 OpenAPI，每日只抓 1 次、已有就略過）；失敗不影響後面流程
        if is_trading_day(datetime.now(TAIPEI_TZ)) and datetime.now(TAIPEI_TZ).hour >= 16:
            stage_tpex_broker_sync(sb)
    except Exception as _e:  # noqa: BLE001
        print(f"[櫃買券商排行] 略過：{type(_e).__name__}: {str(_e)[:100]}")
    # 【2026-10-05】DJ 公開頁的資料日 = 「最近一個已收盤交易日」：交易日 18:00 後 = 今天，其餘 = 前一個交易日。
    # log_date 寫「資料實際所屬交易日」，斷點續傳也以它為準（舊來源 FinMind 時代 log_date 是執行日，兩者在
    # 18:00 後的交易日相同；其餘情況差一個交易日，下游一律取「每檔最新 log_date」，不受影響）。
    _now_tpe = datetime.now(TAIPEI_TZ)
    if is_trading_day(_now_tpe) and _now_tpe.hour >= 18:
        expected_date = run_date
    else:
        _pt = _prev_trading_day(_now_tpe)
        expected_date = _pt.strftime("%Y-%m-%d") if _pt else run_date
    all_symbols = get_broker_flows_target_symbols(sb)
    if not all_symbols:
        print("[券商分點] 目標範圍(持倉+雷達+波段候選+當沖候選+週轉率宇宙)是空的，跳過本次抓取。")
        return

    # 【R97續25新增，斷點續傳】今天broker_flows已經有記錄的symbol視為做過，
    # 跟網頁版get_todays_broker_flow_progress()同一套邏輯，不需要額外維護
    # 「上次跑到第幾檔」的游標狀態。
    try:
        _done = _broker_symbols_on_date(sb, expected_date)
    except Exception as e:
        print(f"[券商分點] 查詢今日已完成進度失敗，視為全部還沒抓：{e}")
        _done = set()

    remaining = [s for s in all_symbols if s not in _done]
    print(f"[券商分點] 目標範圍共{len(all_symbols)}檔(持倉+雷達+波段候選+當沖候選+週轉率宇宙)，"
          f"今天已完成{len(_done)}檔，還缺{len(remaining)}檔。")
    if not remaining:
        print("[券商分點] 今天目標範圍內的symbol全部都已經抓過，本次不用做事。")
        # 【2026-10-05】也寫一筆紀錄：否則看門狗(Worker)與健康監控會以為「沒跑」而反覆補發空轉
        _log_stage_run(sb, "broker_flows", run_date, len(all_symbols), 0, "already_complete",
                       f"資料日{expected_date}：目標{len(all_symbols)}檔已全數抓完，本次無事可做")
        try:   # 型態彙總若還沒有當天的，順手補（有就略過，不重複讀幾萬列）
            _has = sb.table("broker_style_daily").select("symbol").eq("log_date", expected_date).limit(1).execute().data
            if not _has:
                compute_and_store_broker_style(sb)
        except Exception as _e:
            print(f"[券商分點] 型態彙總補算略過：{type(_e).__name__}: {str(_e)[:100]}")
        return

    _batch_size = int(os.environ.get("BROKER_FLOWS_BATCH_SIZE") or "30")
    _batch_size = max(_batch_size, 400)   # 【2026-10-05】DJ 免費來源沒有 FinMind 那種額度牆，一次抓完(三個主機輪流、每主機>=2.5秒間隔)
    symbols = remaining[:_batch_size]
    print(f"[券商分點] 本次處理{len(symbols)}檔（還剩{max(0, len(remaining) - len(symbols))}檔"
          f"留給今天之後的觸發繼續補）。")

    # 【2026-10-05 新增，來源可用性預檢】查出 9/3 後整整一個月沒寫入的根因：兩組 FinMind
    # 帳號都是 Free 等級（分點是 Sponsor 專屬），HiStock 又擋 GitHub 機房 IP——兩個來源
    # 同時不可用，原本流程卻每批白跑「8檔失敗+睡90秒+重試」(一天約35次)，還把根因誤標成
    # 「額度疑似用盡」，沒人知道是帳號等級的問題。現在批次開跑前各打一次判斷，來源全滅就
    # 直接略過、標 source_unavailable、同一天只推播一次 Telegram，並由 workflow 的快速閘門
    # 在 4 小時內不再整套安裝/重跑。
    try:
        _pre = _wc.probe_broker_sources(sample_code=symbols[0], target_date=run_date)
    except Exception as e:
        print(f"[券商分點] 來源預檢本身失敗，視為可用繼續原流程：{type(e).__name__}: {e}")
        _pre = {"usable": True, "finmind": "unknown", "histock": "unknown", "reason": "預檢失敗"}
    print(f"[券商分點] 來源預檢：FinMind={_pre['finmind']}｜HiStock={_pre['histock']}｜{_pre['reason']}")
    if not _pre["usable"]:
        try:
            _dup = (sb.table("system_run_log").select("id").eq("stage", "broker_flows")
                    .eq("run_date", run_date).eq("gate_status", "source_unavailable")
                    .limit(1).execute().data or [])
        except Exception:
            _dup = []
        _log_stage_run(sb, "broker_flows", run_date, len(symbols), 0, "source_unavailable",
                       f"券商分點來源全數不可用，已略過本批(不空轉)：{_pre['reason']}")
        if not _dup:
            notify_telegram(
                f"⚠️ [{run_date}] 券商分點抓取停擺\n{_pre['reason']}\n"
                "說明：DJ／HiStock 依使用條款停用自動抓取（2026-10-12）；目前唯一合規來源是 FinMind 分點（Sponsor 方案）。"
                "處理方式：到 FinMind 確認 Sponsor 訂閱是否到期並續訂（分點資料集僅 Sponsor 可用）；"
                "續訂後下一個 4 小時視窗內自動恢復，或手動觸發『券商分點分批排程』立即補跑。"
                "（同一天只推播這一次）")
        return

    _ok, _fail = 0, 0
    # 【R95續10新增】早期斷路器——連續失敗達門檻(8檔)就提早中止並推播明確
    # 訊息（疑似這次GH Actions連不上HiStock，不是逐檔真的沒資料），不用
    # 等18分鐘整批跑完才知道。詳細判斷依據見開發歷程.md。
    _consecutive_fail = 0
    _dj_mode = (_pre.get("dj") == "ok")
    # DJ 模式：沒有分點資料的標的(例如 ETF/興櫃/停牌)不該被誤判成「來源掛了」，門檻放寬到連續 25 檔；
    # 而且 DJ 可用時不再逐檔去撞 FinMind(Free 等級必失敗)與 HiStock(Cloudflare 擋)，省時間也省無謂請求。
    _EARLY_ABORT_THRESHOLD = 25 if _dj_mode else 8
    _aborted_early = False
    _has_retried_after_pause = False
    _stale_dates = {}      # DJ 頁面資料日早於 expected_date 的檔數統計
    _stale_abort = False
    for _idx, code in enumerate(symbols):
        df = (_wc.fetch_dj_branch_data(code) if _dj_mode else fetch_branch_data_with_fallback(code, expected_date))
        if df is not None and not df.empty and df.attrs.get("data_date") and df.attrs["data_date"] < expected_date:
            # DJ 尚未更新到最近交易日：不寫入舊資料(避免把前一天的資料當成今天)；連續 5 檔都是舊的就判定整體尚未更新，提早結束
            _d = df.attrs["data_date"]
            _stale_dates[_d] = _stale_dates.get(_d, 0) + 1
            if sum(_stale_dates.values()) >= 5 and _ok == 0:
                _stale_abort = True
                break
            continue
        if df is None or df.empty:
            _fail += 1
            _consecutive_fail += 1
            if _consecutive_fail >= _EARLY_ABORT_THRESHOLD:
                # 【R96新增】容錯重試——暫時性IP限流停頓後往往會恢復，加一次
                # 「暫停90秒+重試」的機會，只重試一次，避免真的是永久性問題時
                # 無限重試浪費額度。
                if not _has_retried_after_pause:
                    _has_retried_after_pause = True
                    print(f"[券商分點] 連續{_consecutive_fail}檔失敗，可能是暫時性限流，"
                          f"暫停90秒後重試一次...")
                    time.sleep(90)
                    _retry_consecutive_fail = 0
                    _retry_recovered = False
                    for _rcode in symbols[max(0, _idx - _consecutive_fail + 1):_idx + 1]:
                        _rdf = (_wc.fetch_dj_branch_data(_rcode) if _dj_mode
                                else fetch_branch_data_with_fallback(_rcode, run_date))
                        if _rdf is None or _rdf.empty:
                            _retry_consecutive_fail += 1
                        else:
                            _retry_recovered = True
                            break
                    if _retry_recovered:
                        print(f"[券商分點] 暫停重試後恢復正常，繼續原本的掃描（視為單次暫時性阻擋）。")
                        _consecutive_fail = 0
                        continue
                    print(f"[券商分點] 暫停重試後仍然連續失敗，確認不是單純的暫時性阻擋，提早中止，"
                          f"剩下的留給今天之後的觸發繼續補（斷點續傳，不會重複抓已完成的）。")
                _aborted_early = True
                break
            continue
        _consecutive_fail = 0
        try:
            # 只存前15買超+前15賣超（HiStock頁面本身就是抓前15大，全存即可）
            _log_date = (df.attrs.get("data_date") or expected_date)
            rows = _broker_rows_from_dj_df(code, _log_date, df)
            _upsert_broker_rows(sb, rows)
            if df.attrs.get("total_buy") is not None:
                try:
                    sb.table("broker_flow_summary").upsert({
                        "symbol": code, "log_date": _log_date,
                        "total_buy_lots": df.attrs.get("total_buy"), "total_sell_lots": df.attrs.get("total_sell"),
                        "avg_buy_cost": df.attrs.get("avg_buy_cost"), "avg_sell_cost": df.attrs.get("avg_sell_cost"),
                        "source": "dj"}, on_conflict="symbol,log_date").execute()
                except Exception as _se:
                    print(f"[券商分點] {code} 彙總寫入失敗(不影響明細)：{type(_se).__name__}: {_se}")
            _ok += 1
        except Exception as e:
            print(f"[券商分點] {code} 寫入失敗：{e}")
            _fail += 1
        # DJ 來源的禮貌間隔已在 fetch_dj_branch_data 內處理(每主機>=2.5秒、三主機輪流)；這裡不再額外睡

    if _stale_abort:
        _sd = ", ".join(f"{k}:{v}檔" for k, v in sorted(_stale_dates.items()))
        print(f"[券商分點] DJ 頁面資料日仍是舊的（{_sd}），尚未更新到 {expected_date}，本次不寫入、不算失敗，稍後的觸發再試。")
        _log_stage_run(sb, "broker_flows", run_date, len(symbols), 0, "dj_not_updated",
                       f"DJ頁面尚未更新到{expected_date}（目前資料日:{_sd}），本次不寫入")
        return
    _tested_count = _idx + 1 if _aborted_early else len(symbols)
    _remaining_after = max(0, len(remaining) - _tested_count)
    print(f"[券商分點] 本批完成：{_ok} 檔成功、{_fail} 檔失敗（本批{len(symbols)}檔，"
          f"實際測試{_tested_count}檔{'，提早中止' if _aborted_early else ''}）。"
          f"今天目標範圍還缺{_remaining_after}檔，"
          + ("已全部補齊。" if _remaining_after == 0 else "留給今天之後的觸發繼續補。"))
    _cleanup_old_broker_flows(sb)   # 保留天數取 db_maintenance.BROKER_FLOWS_KEEP_DAYS（原寫死 365 與預設 90 矛盾）
    if _ok > 0:
        try:   # 抓到新資料 → 重算最近兩個資料日的型態彙總（失敗不影響本階段）
            compute_and_store_broker_style(sb)
        except Exception as _e:
            print(f"[券商分點] 型態彙總計算失敗（不影響分點抓取）：{type(_e).__name__}: {str(_e)[:100]}")
    # 【R98續127修復，總指揮官反映「149筆error污染風控履歷，把真正的異常
    # 淹沒看不出來」】R98續109那次已經把「_ok>0就算normal」修好了，但
    # 還沒處理「_ok==0」裡面其實混了兩種性質不同的情況：
    # ①_aborted_early=True——連續失敗到門檻、暫停90秒重試過still失敗，
    #   這是「FinMind分點額度結構性上限(2026-08-24間隔測試證實的穩定
    #   47%成功率)在這個20分鐘一批的排程週期裡，剛好被前面的批次先用完」
    #   的已知、預期中的現象，不需要人工介入，額度到下一個小時視窗自然
    #   恢復，這是資料架構的固有限制，跟「連線真的斷了」性質不同。
    # ②_ok==0但沒有觸發提早中止(跑完整批仍然全部失敗)——這種比較罕見，
    #   更可能是FinMind+HiStock兩邊真的同時出問題(例如兩邊都改版/掛點)，
    #   這種才是真正需要人工關注的異常。
    # 分開標記後，風控履歷才能一眼看出「這是已知的額度限制」還是「這是
    # 真正該去查的問題」，不會被前者的高頻率(每20分鐘可能都會有)淹沒。
    if _ok > 0:
        _gate_status = "normal"
    elif _aborted_early:
        _gate_status = "quota_likely_exhausted"
    else:
        _gate_status = "error"
    try:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "broker_flows", "picked_count": len(symbols),
            "executed_count": _ok, "gate_status": _gate_status,
            "note": f"FinMind優先+HiStock備援(持倉+雷達+波段+當沖+週轉率宇宙)本批：{_ok}成功/{_fail}失敗，"
                    f"今天還缺{_remaining_after}檔"
                    + ("（提早中止，符合已知的FinMind分點額度結構性限制模式，"
                       "非人工可介入的異常，額度會在下個小時視窗自然恢復）" if _aborted_early else ""),
        }).execute()
    except Exception as e:
        print(f"[券商分點] 寫入log失敗：{e}")


def stage_broker_backfill(sb):
    """
    【2026-10-05 新增】券商分點「歷史回補」：9/3 之後一整個月沒資料（FinMind 帳號等級不足＋HiStock 擋機房 IP），
    改用 DJ 免費公開頁的「歷史單日查詢」(zco.djhtm?a=代號&e=日&f=同一日) 補回。實測 (probe_broker7)：
    9/3~10/2 每個交易日都查得到、data_date 等於查詢日、5 日區間 ≈ 單日加總，所以單日資料是真的歷史資料。

    設計（可續跑、禮貌、不重複）：
      ・日期＝BACKFILL_START(預設 2026-09-03)～BACKFILL_END(預設「最近一個資料已出爐的交易日」)內的交易日（休市日略過）。
      ・標的＝目前券商分點目標範圍 ∪ 最近兩個資料日已有的標的（約 226 檔）。
      ・完成判定＝該(標的,日)在 broker_flows 已有「帶 broker_code」的列（舊版沒有這欄，所以 10/2、10/5 與 9/3 的舊列也會被重抓補欄位）；
        查不到分點資料的(標的,日)（停牌/ETF 等）記在 system_config.broker_backfill_empty，不會每次重查。
      ・三個 DJ 主機各一條執行緒（每主機請求間隔 >=2.5 秒，與日常抓取同一禮貌上限），日期由新到舊，先補最近的最有用。
      ・BACKFILL_BUDGET_MIN(預設 270 分鐘) 用完就停，下次再執行會從缺的地方接續。
      ・每個(標的,日)：先抓成功才刪該(標的,日)舊列再寫入，所以失敗不會讓原有資料消失。
    """
    import queue
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    now_tpe = datetime.now(TAIPEI_TZ)
    start_s = (os.environ.get("BACKFILL_START") or "2026-09-03").strip()
    end_s = (os.environ.get("BACKFILL_END") or "").strip()
    if not end_s:
        if is_trading_day(now_tpe) and (now_tpe.hour * 60 + now_tpe.minute) >= 19 * 60 + 15:
            end_s = run_date
        else:
            _pt = _prev_trading_day(now_tpe)
            end_s = _pt.strftime("%Y-%m-%d") if _pt else run_date
    budget_s = float(os.environ.get("BACKFILL_BUDGET_MIN") or "270") * 60.0
    task_limit = int(os.environ.get("BACKFILL_LIMIT") or "0")          # 測試用：只處理前 N 筆
    only_syms = [x.strip() for x in (os.environ.get("BACKFILL_SYMBOLS") or "").split(",") if x.strip()]

    # 1) 交易日清單
    dates, d0 = [], date.fromisoformat(start_s)
    d1 = date.fromisoformat(end_s)
    while d0 <= d1:
        if is_trading_day(datetime(d0.year, d0.month, d0.day, 12, tzinfo=TAIPEI_TZ)):
            dates.append(d0.isoformat())
        d0 += timedelta(days=1)
    if not dates:
        print("[分點回補] 區間內沒有交易日，結束。")
        return

    # 2) 標的清單
    universe = set(only_syms) if only_syms else set(get_broker_flows_target_symbols(sb))
    if not only_syms:
        for _d in dates[-2:]:
            try:
                universe |= _broker_symbols_on_date(sb, _d)
            except Exception as e:
                print(f"[分點回補] 讀取 {_d} 既有標的失敗（略過）：{e}")
    universe = sorted(x for x in universe if x)
    print(f"[分點回補] 區間 {dates[0]}~{dates[-1]}，交易日 {len(dates)} 天、標的 {len(universe)} 檔、預算 {budget_s/60:.0f} 分鐘。")

    # 3) 待辦（日期由新到舊）
    try:
        empty_map = json.loads(get_config(sb, "broker_backfill_empty", "") or "{}")
        if not isinstance(empty_map, dict):
            empty_map = {}
    except Exception:
        empty_map = {}
    todo = []
    for d in reversed(dates):
        try:
            done = _broker_symbols_on_date(sb, d, need_code=True)
        except Exception as e:
            print(f"[分點回補] 讀取 {d} 完成進度失敗，視為全部待補：{e}")
            done = set()
        emp = set(empty_map.get(d, []))
        miss = [x for x in universe if x not in done and x not in emp]
        print(f"[分點回補] {d}：已完成 {len(done & set(universe))}、確認無資料 {len(emp)}、待補 {len(miss)}")
        todo.extend((d, x, 0) for x in miss)
    if task_limit:
        todo = todo[:task_limit]
    if not todo:
        print("[分點回補] 全部都已補齊，不用做事。")
        _log_stage_run(sb, "broker_backfill", run_date, len(universe), 0, "already_complete",
                       f"{dates[0]}~{dates[-1]} 共{len(dates)}個交易日×{len(universe)}檔已全數補齊")
        return

    q = queue.Queue()
    for t in todo:
        q.put(t)
    total = len(todo)
    lock = threading.Lock()
    deadline = time.time() + budget_s
    t_start = time.time()
    st = {"ok": 0, "empty": 0, "err": 0, "mismatch": 0, "dead_hosts": [], "processed": 0}
    new_empty = {}

    def _worker(host):
        name = host[0]
        while time.time() < deadline:
            try:
                d, sym, attempt = q.get_nowait()
            except queue.Empty:
                return
            if _wc._dj_fail_streak.get(name, 0) >= 3:
                q.put((d, sym, attempt))
                with lock:
                    st["dead_hosts"].append(name)
                print(f"[分點回補] 主機 {name} 連續失敗 3 次，這條執行緒停止（其餘主機繼續）。")
                return
            df = _wc.fetch_dj_branch_data(sym, d, d, hosts=[host])
            errored = _wc._dj_fail_streak.get(name, 0) > 0
            if df is None:
                if errored:
                    if attempt + 1 < 3:
                        q.put((d, sym, attempt + 1))
                        time.sleep(3 * (attempt + 1))
                    else:
                        with lock:
                            st["err"] += 1
                else:
                    with lock:
                        st["empty"] += 1
                        new_empty.setdefault(d, []).append(sym)
                with lock:
                    st["processed"] += 1
                continue
            dd = df.attrs.get("data_date")
            if dd and dd != d:
                with lock:
                    st["mismatch"] += 1
                    st["processed"] += 1
                continue
            try:
                rows = _broker_rows_from_dj_df(sym, d, df)
                # 寫入不持鎖（supabase/httpx 用戶端可多執行緒使用），避免三條執行緒互相等寫入
                sb.table("broker_flows").delete().eq("symbol", sym).eq("log_date", d).execute()
                _upsert_broker_rows(sb, rows)
                if df.attrs.get("total_buy") is not None:
                    try:
                        sb.table("broker_flow_summary").upsert({
                            "symbol": sym, "log_date": d,
                            "total_buy_lots": df.attrs.get("total_buy"), "total_sell_lots": df.attrs.get("total_sell"),
                            "avg_buy_cost": df.attrs.get("avg_buy_cost"), "avg_sell_cost": df.attrs.get("avg_sell_cost"),
                            "source": "dj"}, on_conflict="symbol,log_date").execute()
                    except Exception as _se:
                        print(f"[分點回補] {sym} {d} 彙總寫入失敗(不影響明細)：{type(_se).__name__}")
                with lock:
                    st["ok"] += 1
            except Exception as e:
                print(f"[分點回補] {sym} {d} 寫入失敗：{type(e).__name__}: {str(e)[:100]}")
                with lock:
                    st["err"] += 1
            with lock:
                st["processed"] += 1
                if st["processed"] % 200 == 0:
                    el = time.time() - t_start
                    rate = st["processed"] / max(el, 1)
                    print(f"[分點回補] 進度 {st['processed']}/{total}（成功{st['ok']}、無資料{st['empty']}、失敗{st['err']}）"
                          f"，約剩 {max(0, (total - st['processed']) / max(rate, 0.01)) / 60:.0f} 分鐘")

    threads = [threading.Thread(target=_worker, args=(h,), daemon=True) for h in _wc.DJ_HOSTS]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    # 4) 記下「確認無資料」
    if new_empty:
        for d, lst in new_empty.items():
            empty_map[d] = sorted(set(empty_map.get(d, [])) | set(lst))
        try:
            set_config(sb, "broker_backfill_empty", json.dumps(empty_map, ensure_ascii=False))
        except Exception as e:
            print(f"[分點回補] 記錄無資料清單失敗：{e}")

    left = q.qsize()
    cov = []
    for d in dates:
        try:
            have = len(_broker_symbols_on_date(sb, d, need_code=True) & set(universe))
        except Exception:
            have = -1
        cov.append((d, have, len(set(empty_map.get(d, [])))))
    full = sum(1 for d, h, e in cov if h >= 0 and h + e >= len(universe))
    print("[分點回補] 各日完成度（已補/確認無資料/標的數）：" + "｜".join(f"{d[5:]}:{h}/{e}/{len(universe)}" for d, h, e in cov))
    status = "normal" if left == 0 and st["err"] == 0 and st["mismatch"] == 0 else ("partial" if left else "has_errors")
    note = (f"{dates[0]}~{dates[-1]}：本次成功{st['ok']}、無資料{st['empty']}、失敗{st['err']}、日期不符{st['mismatch']}，"
            f"剩{left}筆待補；{full}/{len(dates)}個交易日已完整")
    print("[分點回補] " + note)
    _log_stage_run(sb, "broker_backfill", run_date, total, st["ok"], status, note)
    try:
        sb.table("ui_selftest_reports").insert({
            "run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "broker_backfill",
            "report": {"dates": dates, "universe": len(universe), "stats": st, "left": left,
                       "coverage": [{"date": d, "have": h, "empty": e} for d, h, e in cov],
                       "elapsed_min": round((time.time() - t_start) / 60, 1)}}).execute()
    except Exception as e:
        print(f"[分點回補] 寫入私有報告失敗：{type(e).__name__}")
    if st["ok"] > 0:
        try:   # 回補寫進新資料（含更早的日期）→ 整批重算各日型態彙總（後面日期的歷史天數變長了）
            compute_and_store_broker_style(sb, recompute_all=True, validate=True)
        except Exception as _e:
            print(f"[分點回補] 型態彙總計算失敗（不影響回補）：{type(_e).__name__}: {str(_e)[:100]}")
    if left == 0:
        notify_telegram(f"✅ 券商分點歷史回補完成：{dates[0]}~{dates[-1]}，{full}/{len(dates)} 個交易日完整（{len(universe)}檔）。")
    elif st["dead_hosts"] and len(set(st["dead_hosts"])) >= 3:
        notify_telegram(f"⚠️ 券商分點歷史回補中斷：三個 DJ 主機皆連續失敗，剩 {left} 筆待補，稍後重跑會從缺的地方接續。")


def stage_overnight_flip_dealer_stats(sb):
    """
    【R98新增，總指揮官方案二拍板第5項：隔日沖動態名單】

    每週(建議週日離峰時段)呼叫一次warroom_core.compute_overnight_flip_
    dealer_stats()，掃描broker_flows近180天資料統計出隔日沖慣犯券商，
    寫入overnight_flip_dealers表。不做每日更新——分點行為模式變化較慢，
    過於頻繁更新反而不穩定（比照原始CMoney方法論分析報告的建議）。

    每次更新前不清空舊資料，用upsert寫入本次統計結果——保留歷史版本
    （靠created_at/updated_at欄位分辨），供之後檢視「某券商是何時被系統
    認定為隔日沖慣犯」用，不做物理刪除。

    此stage完全不依賴「週一FinMind間隔測試」的結果——它只是讀取已經在
    broker_flows裡累積的歷史資料做統計，跟分點資料當下抓取的額度限制
    無關，可以獨立上線。真正需要等資料量的是「統計結果的可信度」：
    365天保留期剛延長上線時，broker_flows歷史深度還很淺，統計出來的
    repeat_count會偏低，需要幾個月的資料累積才會穩定，這點在UI呈現時
    需要用訊號筆數門檻誠實標示（比照策略統計驗證模組的樣本不足警示）。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        stats = compute_overnight_flip_dealer_stats(sb, lookback_days=90,
                                                       min_repeat_count=3, min_flip_ratio=0.5)
    except Exception as e:
        print(f"[隔日沖動態統計] 統計失敗：{type(e).__name__}: {e}")
        try:
            sb.table("system_run_log").insert({
                "run_date": run_date, "stage": "overnight_flip_dealer_stats",
                "picked_count": 0, "executed_count": 0, "gate_status": "error",
                "note": f"統計失敗：{type(e).__name__}: {e}",
            }).execute()
        except Exception:
            pass
        return

    if not stats:
        print("[隔日沖動態統計] 本次無符合條件的慣犯券商（可能是資料量還不夠，"
              "不代表市場上真的沒有隔日沖行為，靜態DAY_TRADER_BROKERS名單持續正常運作）。")
        try:
            sb.table("system_run_log").insert({
                "run_date": run_date, "stage": "overnight_flip_dealer_stats",
                "picked_count": 0, "executed_count": 0, "gate_status": "normal",
                "note": "本次統計無符合門檻(repeat_count>=3)的券商，樣本可能不足。",
            }).execute()
        except Exception:
            pass
        return

    rows = [{
        "broker_name": broker,
        "repeat_count": info["repeat_count"],
        "avg_flip_ratio": info["avg_flip_ratio"],
        "symbols_involved": info["symbols_involved"],
        "tier": classify_overnight_flip_dealer_tier(info["repeat_count"]),
        "stats_date": run_date,
    } for broker, info in stats.items()]
    try:
        sb.table("overnight_flip_dealers").upsert(rows, on_conflict="broker_name").execute()
        print(f"[隔日沖動態統計] 本次統計出{len(rows)}家慣犯券商，已寫入overnight_flip_dealers。")
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "overnight_flip_dealer_stats",
            "picked_count": len(rows), "executed_count": len(rows), "gate_status": "normal",
            "note": f"統計出{len(rows)}家慣犯券商，"
                    f"核心慣犯{sum(1 for r in rows if r['tier']=='核心慣犯')}家、"
                    f"疑似慣犯{sum(1 for r in rows if r['tier']=='疑似慣犯')}家。",
        }).execute()
    except Exception as e:
        print(f"[隔日沖動態統計] 寫入overnight_flip_dealers失敗：{type(e).__name__}: {e}")


def stage_data_source_health_report(sb):
    """
    【R98續2新增，總指揮官指示：Finnhub是否真的不再被限流，由排程自動追蹤，
    只要最後結果】每週一次，統計過去7天data_source_health_log裡各資料源
    (finnhub/finmind_taiex)的成功率，Telegram推播一份摘要，不用你自己
    查表——這就是「最後結果」的呈現方式。

    設計原則：只在有異常(成功率明顯偏低)或首次啟用時才主動推播完整報告，
    平時運作正常就推播簡短一行摘要，避免每週固定轟炸一則長篇通知反而
    降低你對真正異常時的注意力。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    _since = (datetime.now(TAIPEI_TZ) - timedelta(days=7)).strftime("%Y-%m-%d")
    try:
        rows = (sb.table("data_source_health_log").select("source, ok, log_date, note")
                .gte("log_date", _since).execute().data or [])
    except Exception as e:
        print(f"[資料源健康週報] 查詢失敗：{type(e).__name__}: {e}")
        return

    if not rows:
        print("[資料源健康週報] 過去7天沒有任何記錄，可能是FINNHUB_TOKEN還沒設定"
              "或這段期間排程沒觸發到相關stage，本次不推播。")
        return

    from collections import defaultdict
    stats = defaultdict(lambda: {"total": 0, "ok": 0})
    # 【2026-10-13】設定缺漏（token 為空字串）不是來源故障，另外列出，不算成失敗率。
    config_missing = 0
    for r in rows:
        if "token為空字串" in str(r.get("note") or ""):
            config_missing += 1
            continue
        s = stats[r["source"]]
        s["total"] += 1
        if r.get("ok"):
            s["ok"] += 1

    lines = [f"📊 資料源健康週報（過去7天，{_since}~{run_date}）"]
    any_bad = False
    for source, s in stats.items():
        rate = round(s["ok"] / s["total"] * 100, 1) if s["total"] else 0.0
        _label = {"finnhub": "Finnhub", "finmind_taiex": "FinMind TAIEX"}.get(source, source)
        _flag = ""
        if rate < 80:
            _flag = "⚠️"
            any_bad = True
        lines.append(f"{_flag}{_label}：{s['ok']}/{s['total']}次成功（{rate}%）")
    if config_missing:
        lines.append(f"⚙️ 另有 {config_missing} 筆「金鑰未注入」紀錄（設定問題，不是來源故障；2026-10-13 已修注入橋接）")
    lines.append("" if any_bad else "整體運作正常，Finnhub暫無被限流跡象。" if "finnhub" in stats else "")

    msg = "\n".join(l for l in lines if l)
    try:
        notify_telegram(msg)
        print(f"[資料源健康週報] 已推播：{msg}")
    except Exception as e:
        print(f"[資料源健康週報] Telegram推播失敗：{type(e).__name__}: {e}")

    try:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "data_source_health_report",
            "picked_count": len(rows), "executed_count": len(rows),
            "gate_status": "error" if any_bad else "normal", "note": msg[:200],
        }).execute()
    except Exception as e:
        print(f"[資料源健康週報] 寫入system_run_log失敗：{e}")


def _current_disclosed_quarter():
    """
    【R98續20新增】算出「現在這個時間點，市場上已經公告的最新一季財報」
    是哪一季——不是「現在是哪一季」，是「上一個已經公告完的季度」。
    例如現在是2026/08/25（Q3進行中），Q2(4-6月)公告截止日是8/14，已經
    過了，所以「已公告最新季」是Q2；如果現在是2026/07/20（還沒到8/14），
    Q2還沒公告完，「已公告最新季」要往前推到Q1。
    """
    today = datetime.now(TAIPEI_TZ).date()
    year_roc = today.year - 1911
    # 從「今年」開始最多往回找8季(2年)，逐一檢查disclosure_est是否已過，
    # 不能只往回退一年就假設一定是Q4已公告——年初時去年Q4(年報)截止日
    # 是隔年3/31，這段期間去年Q4也還沒公告，要再往前一季檢查。
    y, s = year_roc, 4
    for _ in range(8):
        _, disclosure_est = _mops_quarter_dates(y, s)
        if today >= disclosure_est:
            return y, s
        s -= 1
        if s == 0:
            y -= 1
            s = 4
    # 理論上跑不到這裡(8季=2年前的資料一定早就公告過)，防禦性保底
    return year_roc - 2, 4


def stage_mops_financial_scan(sb, year_roc=None, season=None):
    """
    【R98續20新增，R98續21改版：全市場財報快照】用
    fetch_mops_financial_batch()拿全市場(上市sii)最新一期財報彙總資料，
    寫進mops_financial_snapshot——不像stage_financial_health_scan那樣
    受FinMind額度限制要分批，這個排程一次就能覆蓋全市場上市公司。

    【R98續21重要變更】底層資料源已從被referer-wall擋住的MOPS ajax
    端點，改用TWSE官方OpenAPI——這個來源只提供「當期最新」快照，
    不能像舊設計那樣指定year_roc/season查任意歷史季度。這裡保留這兩個
    參數只是相容舊呼叫介面，實際上每次呼叫都只會拿到目前最新一期資料，
    quarter_end_date/disclosure_date_est標記的是「這份快照對應到系統
    判斷的最新已公告季度」(_current_disclosed_quarter())，不代表能
    回溯查詢那一季。想累積歷史時間序列，只能靠這個排程長期定期運行，
    每次把「當下最新快照」存進DB，自然隨時間累積，沒辦法一次性回溯
    過去。

    上櫃(otc)目前不支援(TPEx的OpenAPI端點命名規則不同，還沒接)，
    fetch_mops_financial_batch()對market='otc'會直接回傳空dict，
    這裡因此只查market='sii'，不浪費一次無意義的呼叫。
    """
    if year_roc is None or season is None:
        year_roc, season = _current_disclosed_quarter()
    quarter_end, disclosure_est = _mops_quarter_dates(year_roc, season)
    print(f"[MOPS財報排程] 開始抓全市場上市公司最新財報快照"
          f"（對應季度：民國{year_roc}年Q{season}，季底{quarter_end}）")

    # 【R98續20新增，診斷用，保留】用contextlib.redirect_stdout擷取
    # fetch_mops_financial_batch()內部的print()診斷輸出，0檔時寫進
    # system_config——GitHub Actions原始log存在讀不到的blob storage，
    # 這是繞開這個限制的既有解法。
    import io
    import contextlib
    _diag_buf = io.StringIO()

    _ok, _fail = 0, 0
    try:
        with contextlib.redirect_stdout(_diag_buf):
            batch = fetch_mops_financial_batch(market='sii', year_roc=year_roc, season=season)
    except Exception as e:
        batch = {}
        print(f"[MOPS財報排程] 整批請求失敗：{type(e).__name__}: {e}")

    for sym, fields in batch.items():
        try:
            sb.table("mops_financial_snapshot").upsert({
                "symbol": sym, "year_roc": year_roc, "season": season,
                "quarter_end_date": quarter_end.isoformat(),
                "disclosure_date_est": disclosure_est.isoformat(),
                "revenue": fields.get("revenue"),
                "gross_profit": fields.get("gross_profit"),
                "operating_income": fields.get("operating_income"),
                "net_income": fields.get("net_income"),
                "eps": fields.get("eps"),
                "market": "sii",
            }, on_conflict="symbol,year_roc,season").execute()
            _ok += 1
        except Exception as e:
            print(f"[MOPS財報排程] {sym} 寫入失敗：{type(e).__name__}: {e}")
            _fail += 1

    # 【R98續39新增，總指揮官指示方案C：財報體質P2】跟損益表同一輪順便
    # 抓資產負債表，upsert同一張表補上6個資產負債表欄位——用同一組
    # (symbol,year_roc,season)當key，跟損益表對齊到同一季，不會產生
    # 不同季度的資料混在一起。debt_ratio(負債比)是P2的核心指標之一。
    _bs_ok, _bs_fail = 0, 0
    try:
        with contextlib.redirect_stdout(_diag_buf):
            bs_batch = fetch_mops_balance_sheet_batch(market='sii', year_roc=year_roc, season=season)
    except Exception as e:
        bs_batch = {}
        print(f"[MOPS資產負債表排程] 整批請求失敗：{type(e).__name__}: {e}")

    for sym, fields in bs_batch.items():
        try:
            sb.table("mops_financial_snapshot").upsert({
                "symbol": sym, "year_roc": year_roc, "season": season,
                "quarter_end_date": quarter_end.isoformat(),
                "disclosure_date_est": disclosure_est.isoformat(),
                "total_assets": fields.get("total_assets"),
                "total_liabilities": fields.get("total_liabilities"),
                "current_assets": fields.get("current_assets"),
                "current_liabilities": fields.get("current_liabilities"),
                "equity_total": fields.get("equity_total"),
                "debt_ratio": fields.get("debt_ratio"),
                "market": "sii",
            }, on_conflict="symbol,year_roc,season").execute()
            _bs_ok += 1
        except Exception as e:
            print(f"[MOPS資產負債表排程] {sym} 寫入失敗：{type(e).__name__}: {e}")
            _bs_fail += 1
    print(f"[MOPS資產負債表排程] 完成：成功寫入{_bs_ok}檔，失敗{_bs_fail}檔。")

    print(f"[MOPS財報排程] 完成：成功寫入{_ok}檔，失敗{_fail}檔。")
    _diag_text = _diag_buf.getvalue()
    print(_diag_text)  # 正常log也印一份，雖然讀不到，至少本機/未來能讀log的環境用得到
    if _ok == 0:
        # 只在真的0檔時才寫進system_config——避免正常運作時也一直洗掉
        # 上次的診斷內容，且减少不必要的Supabase寫入。
        try:
            set_config(sb, "diag_mops_financial_scan_result", _diag_text[:8000])
        except Exception:
            pass
    try:
        sb.table("system_run_log").insert({
            "run_date": datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d'),
            "stage": "mops_financial_scan",
            "picked_count": _ok, "executed_count": _ok + _fail,
            "gate_status": "normal" if _ok > 0 else "error",
            "note": f"民國{year_roc}Q{season}(TWSE OpenAPI當期快照)，損益表成功{_ok}/失敗{_fail}"
                   f"｜資產負債表成功{_bs_ok}/失敗{_bs_fail}",
        }).execute()
    except Exception as e:
        print(f"[MOPS財報排程] 寫入system_run_log失敗：{e}")


def stage_diag_mis_live(sb):
    """
    【R98續25新增，臨時診斷用，之後會拿掉】總指揮官反映戰情速覽全部
    股票都停在昨天收盤，即使強制重整頁面也一樣——用GitHub Actions的
    真實網路環境直接查幾檔知名liquid股票(2303聯電/2330台積電/2317鴻海)
    現在這個當下fetch_twse_mis_batch()實際拿到什麼，不用猜。
    """
    test_pairs = [('2303', 'tse'), ('2330', 'tse'), ('2317', 'tse')]
    try:
        results, diag = fetch_twse_mis_batch(test_pairs, return_diagnostics=True)
        lines = [f"查詢時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}",
                f"results: {results}",
                f"diag: {diag}"]
        full_text = "\n".join(lines)
    except Exception as e:
        import traceback
        full_text = f"整批呼叫拋出例外：{type(e).__name__}: {e}\n{traceback.format_exc()}"
    print(full_text)
    set_config(sb, "diag_mis_live_result", full_text)


def stage_diag_finmind_balance_sheet_fields(sb):
    """
    【R98續43新增，臨時測試，之後會拿掉】總指揮官指示改用FinMind的
    TaiwanStockBalanceSheet資料集(資料區間2011-12-01~now，完全涵蓋
    110~112年，個股查詢免費版可用)——這裡先用真實請求查一次2330的
    完整資產負債表明細，找出「資產總計」「負債總計」「流動資產」
    「流動負債」「權益總計」這幾個加總欄位對應的確切origin_name/type，
    不用猜，用真實資料反查。
    """
    lines = [f"查詢時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}"]
    try:
        url = "https://api.finmindtrade.com/api/v4/data"
        params = {"dataset": "TaiwanStockBalanceSheet", "data_id": "2330",
                  "start_date": "2024-01-01", "end_date": "2024-06-30"}
        data = _finmind_get(url, params)
        rows = data.get('data', []) if isinstance(data, dict) else []
        lines.append(f"總筆數: {len(rows)}")
        # 找出可能對應到「總計」類加總欄位的列(origin_name包含"總計"或
        # "合計"的關鍵字)，這才是我們要接的欄位，不是一堆細項明細。
        keywords = ['總計', '合計', '資產', '負債', '權益']
        matched = [r for r in rows if any(kw in r.get('origin_name', '') for kw in keywords)]
        seen_types = {}
        for r in matched:
            key = (r.get('type'), r.get('origin_name'))
            if key not in seen_types:
                seen_types[key] = r.get('value')
        lines.append(f"符合關鍵字的type/origin_name組合(不重複)：")
        for (t, o), v in seen_types.items():
            lines.append(f"  type={t}  origin_name={o}  範例值={v}")
    except Exception as e:
        import traceback
        lines.append(f"拋出例外：{type(e).__name__}: {e}\n{traceback.format_exc()}")
    full_text = "\n".join(lines)
    print(full_text)
    set_config(sb, "diag_finmind_balance_sheet_fields_result", full_text[:8000])


def stage_diag_bs_backfill_symbol(sb):
    """
    【R98續44新增，臨時測試，之後會拿掉】stage_mops_balance_sheet_
    backfill連續3次執行都卡在同一批50檔(還剩927檔不變)，log顯示
    「成功50」但DB裡完全沒有新的year_roc<113紀錄——這裡針對確定卡住的
    symbol(1444)，完整重現fetch+upsert的每一步，把fetch_finmind_
    balance_sheet_history()實際回傳的records內容、以及upsert時的
    例外訊息都印出來，才能抓到真正卡在哪裡，不要用猜的。
    """
    import io
    import contextlib
    lines = [f"查詢時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}"]
    sym = "1444"
    try:
        _buf = io.StringIO()
        with contextlib.redirect_stdout(_buf):
            records = fetch_finmind_balance_sheet_history(sym, "2011-01-01", "2024-03-30")
        lines.append(f"fetch_finmind_balance_sheet_history('{sym}',...) 內部print輸出：\n{_buf.getvalue()}")
        lines.append(f"回傳records筆數: {len(records)}")
        for r in records[:5]:
            lines.append(f"  {r}")

        if records:
            rec = records[0]
            year_ad = rec['year_roc'] + 1911
            season_end_map = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}
            m, d = season_end_map[rec['season']]
            quarter_end = date(year_ad, m, d)
            _, disclosure_est = _mops_quarter_dates(rec['year_roc'], rec['season'])
            _payload = {
                "symbol": sym, "year_roc": rec['year_roc'], "season": rec['season'],
                "quarter_end_date": quarter_end.isoformat(),
                "disclosure_date_est": disclosure_est.isoformat(),
                "total_assets": rec['total_assets'], "total_liabilities": rec['total_liabilities'],
                "current_assets": rec['current_assets'], "current_liabilities": rec['current_liabilities'],
                "equity_total": rec['equity_total'], "debt_ratio": rec['debt_ratio'],
                "market": "sii",
            }
            lines.append(f"實際要寫入的payload: {_payload}")
            try:
                _res = sb.table("mops_financial_snapshot").upsert(
                    _payload, on_conflict="symbol,year_roc,season").execute()
                lines.append(f"upsert成功，回傳: {_res.data}")
            except Exception as e:
                import traceback
                lines.append(f"upsert拋出例外：{type(e).__name__}: {e}\n{traceback.format_exc()}")
    except Exception as e:
        import traceback
        lines.append(f"整體拋出例外：{type(e).__name__}: {e}\n{traceback.format_exc()}")
    full_text = "\n".join(lines)
    print(full_text)
    set_config(sb, "diag_bs_backfill_symbol_result", full_text[:8000])


def stage_diag_historical_query_test(sb):
    """
    【R98續42新增，臨時測試，之後會拿掉】總指揮官問「能不能讓排程自動
    回補112/111/110年的歷史季度」——用GitHub Actions真實環境測試
    t187ap06_L_ci這個端點，加上year/season查詢參數，看看回傳的資料
    是不是真的對應到指定的歷史季度，還是無論加什麼參數都只回傳「當期
    最新」快照(這是R98續21當初查證後的結論，這次用真實請求再驗證
    一次，不只是憑印象回答)。
    """
    import requests as _req
    lines = [f"查詢時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}"]

    # 測試1：不帶任何參數(既有的正常用法)，看回傳資料對應哪個年度/季別
    try:
        _r1 = _req.get("https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci", timeout=15)
        _rows1 = _r1.json()
        if isinstance(_rows1, list) and _rows1:
            _sample = _rows1[0]
            lines.append(f"測試1(不帶參數)：HTTP {_r1.status_code}，筆數={len(_rows1)}，"
                        f"第一筆的年度/季別={_sample.get('年度')}/{_sample.get('季別')}")
    except Exception as e:
        lines.append(f"測試1失敗：{type(e).__name__}: {e}")

    # 測試2：試著加上year/season查詢參數，指定回去查民國112年第4季，
    # 看回傳的資料是不是真的變成112年Q4(如果還是回傳跟測試1一樣的
    # 「當期最新」季別，就證實這個端點結構性不支援指定歷史查詢)。
    try:
        _r2 = _req.get("https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci",
                       params={"year": "112", "season": "4"}, timeout=15)
        _rows2 = _r2.json()
        if isinstance(_rows2, list) and _rows2:
            _sample2 = _rows2[0]
            lines.append(f"測試2(year=112&season=4)：HTTP {_r2.status_code}，筆數={len(_rows2)}，"
                        f"第一筆的年度/季別={_sample2.get('年度')}/{_sample2.get('季別')}")
        else:
            lines.append(f"測試2：HTTP {_r2.status_code}，回傳格式異常或空清單")
    except Exception as e:
        lines.append(f"測試2失敗：{type(e).__name__}: {e}")

    full_text = "\n".join(lines)
    print(full_text)
    set_config(sb, "diag_historical_query_test_result", full_text)


def stage_diag_balance_sheet_live(sb):
    """
    【R98續38新增，臨時診斷用，之後會拿掉】方案C財報體質P2——用GitHub
    Actions真實網路環境實測fetch_mops_balance_sheet_batch()，確認
    t187ap07_X_*這個端點家族真的能正常抓到資產負債表資料，不用猜。
    """
    import io
    import contextlib
    _diag_buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(_diag_buf):
            results = fetch_mops_balance_sheet_batch()
        lines = [f"查詢時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}",
                f"總筆數: {len(results)}"]
        for sym in ['2330', '2317', '2882', '2801', '1101']:
            if sym in results:
                lines.append(f"{sym}: {results[sym]}")
            else:
                lines.append(f"{sym}: 查無資料")
        _internal_log = _diag_buf.getvalue()
        if _internal_log:
            lines.append(f"函式內部診斷輸出：\n{_internal_log}")
        full_text = "\n".join(lines)
    except Exception as e:
        import traceback
        full_text = f"整批呼叫拋出例外：{type(e).__name__}: {e}\n{traceback.format_exc()}"
    print(full_text)
    set_config(sb, "diag_balance_sheet_live_result", full_text)

    # 【R98續39新增，臨時測試，之後會拿掉】總指揮官確認資產負債表原本
    # 網頁本身就有多個分頁組成一份完整報告，t187ap07_X_*資料量偏少可能
    # 是同一種結構性限制的另一種呈現——直接測試看有沒有_L_後綴的完整版
    # 端點(比照損益表t187ap06_L_*那種)存在。
    try:
        import requests as _req
        _test_url = "https://openapi.twse.com.tw/v1/opendata/t187ap07_L_ci"
        _resp = _req.get(_test_url, timeout=15)
        _test_result = f"t187ap07_L_ci 測試：HTTP {_resp.status_code}"
        if _resp.status_code == 200:
            try:
                _rows = _resp.json()
                _test_result += f"，筆數={len(_rows) if isinstance(_rows, list) else '非list格式'}"
            except Exception as _je:
                _test_result += f"，JSON解析失敗：{_je}"
    except Exception as _te:
        _test_result = f"t187ap07_L_ci 測試失敗：{type(_te).__name__}: {_te}"
    print(_test_result)
    set_config(sb, "diag_balance_sheet_l_suffix_test", _test_result)


def stage_deploy_cloudflare_worker(sb):
    """
    【2026-10-05 新增】把 repo 裡的 warroom_monitor_worker.js(V7) 部署到 Cloudflare Worker 'warroom-monitor'。

    安全設計（Worker 是目前唯一可靠的盤中觸發器，部署失敗會讓排程全停，所以步驟很保守）：
      1) 先 GET 線上現行腳本，與 repo 內 warroom_monitor_worker.v6.js(上一版) 比對 sha256；
         不一致代表線上有人手動改過，直接中止不覆蓋，結果寫進 system_config。
      2) 把線上現行腳本原文備份進 system_config(key=cloudflare_worker_backup_<時間>)，供回滾
         （腳本不含機密：機密是另外的 secret binding）。
      3) 用 multipart PUT 上傳新腳本，metadata 帶 keep_bindings=[secret_text, plain_text] 保留既有機密。
      4) 上傳後 GET schedules 確認 Cron Trigger 還在，並 GET 腳本確認 sha256 等於 repo 新版。
    只在 workflow_dispatch 手動指定時執行，不排進 cron。
    """
    import hashlib
    import requests as _req
    cf_token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    cf_account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    worker_name = "warroom-monitor"
    lines = [f"執行時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}"]

    def _sha(t):
        return hashlib.sha256(t.encode("utf-8")).hexdigest()[:16]

    try:
        if not cf_token or not cf_account:
            lines.append("缺少 CLOUDFLARE_API_TOKEN 或 CLOUDFLARE_ACCOUNT_ID，無法部署。")
            raise RuntimeError("missing_cf_credentials")
        base = f"https://api.cloudflare.com/client/v4/accounts/{cf_account}/workers/scripts/{worker_name}"
        hdr = {"Authorization": f"Bearer {cf_token}"}
        new_src = open("warroom_monitor_worker.js", encoding="utf-8").read()
        # 已知的「上一版」清單：線上腳本必須等於其中之一才允許覆蓋(否則視為有人手動改過)。
        _known_prev = {}
        for _nm in ("warroom_monitor_worker.v6.js", "warroom_monitor_worker.v7.js", "warroom_monitor_worker.v8.js",
                    "warroom_monitor_worker.v9.js", "warroom_monitor_worker.v9_1.js", "warroom_monitor_worker.v10.js",
                    "warroom_monitor_worker.v10_1.js", "warroom_monitor_worker.v10_2.js",
                    "warroom_monitor_worker.v10_3.js", "warroom_monitor_worker.v10_4.js",
                    "warroom_monitor_worker.v10_5.js", "warroom_monitor_worker.v10_6.js", "warroom_monitor_worker.v10_6b.js", "warroom_monitor_worker.v10_7.js", "warroom_monitor_worker.v10_8.js", "warroom_monitor_worker.v10_9.js"):
            # 【2026-11-15】舊版 Worker 已搬到 archive/（不再放根目錄）；先讀 archive/，找不到再退回根目錄。
            for _p in (os.path.join("archive", _nm), _nm):
                try:
                    _known_prev[_nm] = open(_p, encoding="utf-8").read()
                    break
                except FileNotFoundError:
                    continue
        v6_src = _known_prev.get("warroom_monitor_worker.v6.js", "")
        lines.append(f"repo 新版 sha={_sha(new_src)} 長度={len(new_src)}；已知上一版 " +
                     "、".join(f"{k}={_sha(v)}" for k, v in _known_prev.items()))

        live = _req.get(f"{base}/content/v2", headers=hdr, timeout=30)
        lines.append(f"GET 線上腳本: HTTP {live.status_code} 長度={len(live.text)}")
        if live.status_code != 200:
            raise RuntimeError(f"cannot_read_live_script:{live.status_code}:{live.text[:200]}")
        live_src = live.text
        # /content/v2 回的是 multipart/form-data 包裝(開頭 --boundary + Content-Disposition 標頭)，
        # 實測第一次部署就因為沒拆包裝而誤判「線上與 v6 不一致」。先拆出真正的腳本本文。
        def _unwrap(t):
            if t.startswith("--"):
                _b = t.split("\r\n", 1)[0]                       # --boundary
                _body = t.split("\r\n\r\n", 1)[1] if "\r\n\r\n" in t else t
                _end = _body.rfind("\r\n" + _b)
                return _body[:_end] if _end >= 0 else _body
            return t
        live_src = _unwrap(live_src)
        lines.append(f"線上現行 sha={_sha(live_src)}")
        norm = lambda t: t.replace("\r\n", "\n").strip()
        if _sha(norm(live_src)) == _sha(norm(new_src)):
            lines.append("線上已經是新版，不需要部署。")
        elif _sha(norm(live_src)) not in {_sha(norm(v)) for v in _known_prev.values()}:
            lines.append("⚠️ 線上腳本與 repo 已知上一版(v6~v10_1)都不一致（有人手動改過？），為避免覆蓋未知內容，中止部署。"
                         "線上原文已備份到 system_config。")
            set_config(sb, "cloudflare_worker_backup_unknown", live_src[:60000])
        else:
            _bk_key = "cloudflare_worker_backup_" + datetime.now(TAIPEI_TZ).strftime("%Y%m%d_%H%M")
            set_config(sb, _bk_key, live_src[:60000])
            lines.append(f"已備份線上現行版到 system_config[{_bk_key}]")
            meta = {"main_module": "worker.js", "compatibility_date": "2024-09-01",
                    "keep_bindings": ["secret_text", "plain_text", "json"]}
            files = {
                "metadata": (None, json.dumps(meta), "application/json"),
                "worker.js": ("worker.js", new_src.encode("utf-8"), "application/javascript+module"),
            }
            up = _req.put(base, headers=hdr, files=files, timeout=60)
            lines.append(f"PUT 部署: HTTP {up.status_code} {'✅' if up.status_code == 200 else up.text[:400]}")
            if up.status_code == 200:
                chk = _req.get(f"{base}/content/v2", headers=hdr, timeout=30)
                ok = chk.status_code == 200 and _sha(norm(_unwrap(chk.text))) == _sha(norm(new_src))
                lines.append(f"部署後驗證腳本內容: {'✅ 與 repo 新版一致' if ok else '❌ 不一致'}")
        sch = _req.get(f"{base}/schedules", headers=hdr, timeout=20)
        lines.append(f"Cron Trigger: HTTP {sch.status_code} {sch.text[:300]}")
        st = _req.get(f"{base}/settings", headers=hdr, timeout=20)
        try:
            _b = (st.json().get("result") or {}).get("bindings") or []
            lines.append("bindings: " + ", ".join(f"{b.get('name')}:{b.get('type')}" for b in _b))
        except Exception:
            lines.append(f"settings: HTTP {st.status_code}")
    except Exception as e:
        lines.append(f"例外：{type(e).__name__}: {str(e)[:400]}")
    full_text = "\n".join(lines)
    print(full_text.replace(cf_token, "***") if cf_token else full_text)
    set_config(sb, "deploy_cloudflare_worker_result", full_text[:6000])


def stage_setup_cloudflare_worker(sb):
    """
    【R98續101新增，總指揮官授權：一次性設定Cloudflare Worker真正獨立
    監控系統】透過Cloudflare官方API，把warroom-monitor這個Worker需要
    的4組環境變數(secret_text)+Cron Trigger(每20分鐘)自動設定好，不用
    總指揮官自己在網頁上一步步點。

    Cloudflare API domain跟healthchecks.io一樣不在Claude這邊bash_
    tool的網路allowlist裡，透過GitHub Actions(網路完全開放)完成。

    這是一次性設定用，跑過一次確認成功後，之後不需要再排進定期
    cron——這個stage的價值就是「幫忙代勞網頁操作」，不是長期排程項目。
    """
    cf_token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    cf_account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    worker_name = "warroom-monitor"
    lines = [f"執行時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}"]

    if not cf_token or not cf_account:
        lines.append(f"缺少CLOUDFLARE_API_TOKEN({bool(cf_token)})或"
                     f"CLOUDFLARE_ACCOUNT_ID({bool(cf_account)})，無法執行。")
    else:
        try:
            import requests as _req
            base_url = f"https://api.cloudflare.com/client/v4/accounts/{cf_account}/workers/scripts/{worker_name}"
            headers = {"Authorization": f"Bearer {cf_token}", "Content-Type": "application/json"}

            # 【步驟1】設定4組環境變數(secret_text，加密儲存)——直接沿用
            # 這個workflow本身已經有的既有secrets，不用總指揮官重複輸入
            secrets_to_set = {
                "SUPABASE_URL": os.environ.get("SUPABASE_URL", ""),
                "SUPABASE_KEY": os.environ.get("SUPABASE_KEY", ""),
                "TELEGRAM_BOT_TOKEN": os.environ.get("TELEGRAM_BOT_TOKEN", ""),
                "TELEGRAM_CHAT_ID": os.environ.get("TELEGRAM_CHAT_ID", ""),
            }
            for name, value in secrets_to_set.items():
                if not value:
                    lines.append(f"⚠️ {name} 本身是空值，跳過設定")
                    continue
                _resp = _req.put(
                    f"{base_url}/secrets", headers=headers,
                    json={"name": name, "text": value, "type": "secret_text"}, timeout=15)
                lines.append(f"設定{name}: HTTP {_resp.status_code}"
                            f"{' ✅' if _resp.status_code == 200 else f' ❌ {_resp.text[:300]}'}")

            # 【步驟2】設定Cron Trigger。【2026-10-07 修】原本寫「每20分鐘」，但現行 Worker(V9 起)排程表依賴「每分鐘」觸發
            # （緊貼時點的 grace=0~3 分鐘項目），若有人重跑這個一次性階段會把線上的每分鐘降成每 20 分鐘 → 三關/尾盤全部失準。
            _cron_resp = _req.put(
                f"{base_url}/schedules", headers=headers,
                json=[{"cron": "* * * * *"}], timeout=15)
            lines.append(f"\n設定Cron Trigger: HTTP {_cron_resp.status_code}"
                        f"{' ✅' if _cron_resp.status_code == 200 else f' ❌ {_cron_resp.text[:300]}'}")

        except Exception as e:
            import traceback
            lines.append(f"例外：{type(e).__name__}: {e}\n{traceback.format_exc()}")

    full_text = "\n".join(lines)
    print(full_text)
    set_config(sb, "setup_cloudflare_worker_result", full_text[:6000])


def stage_setup_tg_webhook(sb):
    """
    【2026-10-13 第 9-1 項】一次設定 Telegram webhook（手動 dispatch，不排進 cron）。
      1) 在 Actions 內產生隨機 secret（64 位十六進位，符合 Telegram 的字元限制）
      2) 用 Cloudflare API 寫入 Worker 'warroom-monitor' 的 secret TG_WEBHOOK_SECRET（secret_text，加密儲存）
      3) 用 Telegram setWebhook 指向 https://<worker子網域>.workers.dev/tg-webhook，帶相同 secret_token
      4) getWebhookInfo 確認 url 與 last_error
    安全：secret 與 bot token 不寫入日誌與 system_config（輸出前逐一遮蔽）；公開日誌只印狀態與網址。
    """
    import secrets as _secrets
    cf_token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    cf_account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    worker_name = "warroom-monitor"
    lines = [f"執行時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}"]
    secret_val = _secrets.token_hex(32)
    hook_url = None

    def _mask(text):
        out = str(text)
        for v in (secret_val, tg_token, cf_token):
            if v:
                out = out.replace(v, "[已遮蔽]")
        return out

    try:
        if not (cf_token and cf_account and tg_token):
            lines.append(f"缺少必要設定：CLOUDFLARE_API_TOKEN={bool(cf_token)} CLOUDFLARE_ACCOUNT_ID={bool(cf_account)} TELEGRAM_BOT_TOKEN={bool(tg_token)}")
            raise RuntimeError("missing_credentials")
        cf_hdr = {"Authorization": f"Bearer {cf_token}", "Content-Type": "application/json"}
        sub = requests.get(f"https://api.cloudflare.com/client/v4/accounts/{cf_account}/workers/subdomain",
                           headers=cf_hdr, timeout=15)
        subdomain = ((sub.json().get("result") or {}).get("subdomain") if sub.status_code == 200 else None)
        if not subdomain:
            lines.append(f"取得 workers.dev 子網域失敗：HTTP {sub.status_code}")
            raise RuntimeError("no_subdomain")
        hook_url = f"https://{worker_name}.{subdomain}.workers.dev/tg-webhook"
        lines.append(f"Worker 網址：{hook_url}")

        r = requests.put(f"https://api.cloudflare.com/client/v4/accounts/{cf_account}/workers/scripts/{worker_name}/secrets",
                         headers=cf_hdr, json={"name": "TG_WEBHOOK_SECRET", "text": secret_val, "type": "secret_text"},
                         timeout=15)
        cf_ok = r.status_code in (200, 201) and bool((r.json() or {}).get("success"))
        lines.append(f"Cloudflare 設定 TG_WEBHOOK_SECRET：HTTP {r.status_code} success={cf_ok}" + ("" if cf_ok else f" ❌ {_mask(r.text[:300])}"))
        if not cf_ok:
            raise RuntimeError("cf_secret_failed")

        tg_base = f"https://api.telegram.org/bot{tg_token}"
        sw = requests.post(f"{tg_base}/setWebhook",
                           data={"url": hook_url, "secret_token": secret_val, "drop_pending_updates": "true"}, timeout=15)
        sw_json = sw.json() if sw.headers.get("content-type", "").startswith("application/json") else {}
        lines.append(f"Telegram setWebhook：HTTP {sw.status_code} ok={sw_json.get('ok')} {_mask(sw_json.get('description', ''))}")

        me = (requests.get(f"{tg_base}/getMe", timeout=15).json() or {}).get("result", {})
        lines.append(f"此 TELEGRAM_BOT_TOKEN 對應的 bot：@{me.get('username')}（id 不輸出）")
        # 診斷：送一則測試訊息到 TELEGRAM_CHAT_ID，只記錄該聊天室的類型（private／group），不記錄 ID 與名稱
        try:
            _sm = (requests.post(f"{tg_base}/sendMessage", data={"chat_id": os.environ.get("TELEGRAM_CHAT_ID", ""),
                                 "text": "【webhook 診斷】此為自動測試訊息，可忽略。"}, timeout=15).json() or {})
            _chat = ((_sm.get("result") or {}).get("chat") or {})
            lines.append(f"TELEGRAM_CHAT_ID 指向的聊天室類型：{_chat.get('type', '未知') if _sm.get('ok') else '送出失敗：' + str(_sm.get('description', ''))[:120]}")
        except Exception as _e:
            lines.append(f"聊天室診斷例外：{type(_e).__name__}")
        info = (requests.get(f"{tg_base}/getWebhookInfo", timeout=15).json() or {}).get("result", {})
        lines.append(f"getWebhookInfo：url={info.get('url')!r} pending={info.get('pending_update_count')} "
                     f"last_error={_mask(info.get('last_error_message', '無'))!r}")
        if info.get("url") == hook_url and sw_json.get("ok"):
            lines.append("結論：webhook 已設定 ✅（請在白名單聊天室傳一則表格文字測試）")
        else:
            lines.append("結論：webhook 未確認成功 ❌")
    except Exception as e:
        lines.append(f"例外：{type(e).__name__}: {_mask(e)}")

    full_text = _mask("\n".join(lines))
    print(full_text)
    set_config(sb, "setup_tg_webhook_result", full_text[:6000])


def stage_fix_healthchecks_schedule(sb):
    """
    【R98續100新增，總指揮官提供截圖後確認根因並授權修復】截圖證實
    真正原因：Period=1天、Grace=1小時，代表要連續25小時完全沒收到ping
    才會發警報——昨晚9小時停擺遠遠沒有超過這個門檻，healthchecks.io
    運作完全正常，只是被設定成容忍度太寬鬆，沒有機會觸發。通知管道
    (Email通知管道)本身確認是ON、正確設定，不是問題
    所在。

    健康監控設計上每15分鐘觸發一次，這裡把Period改成20分鐘(1200秒，
    留一點緩衝)、Grace改成10分鐘(600秒)，總容忍度30分鐘——如果健康
    監控真的完全停止超過30分鐘沒有任何一次成功執行，就會發警報，
    這才是真正有意義的「死人開關」門檻。
    """
    api_key = os.environ.get("HEALTHCHECKS_API_KEY", "").strip()
    check_uuid = os.environ.get("HEALTHCHECKS_CHECK_UUID", "").strip()   # 不寫死在公開倉庫
    lines = [f"執行時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}"]
    if not api_key or not check_uuid:
        lines.append("沒有設定HEALTHCHECKS_API_KEY或HEALTHCHECKS_CHECK_UUID，無法執行。")
    else:
        try:
            import requests as _req
            _resp = _req.post(
                f"https://healthchecks.io/api/v3/checks/{check_uuid}",
                headers={"X-Api-Key": api_key},
                json={"timeout": 1200, "grace": 600}, timeout=15)
            lines.append(f"HTTP狀態: {_resp.status_code}")
            lines.append(f"回應內容: {_resp.text[:1000]}")
            if _resp.status_code == 200:
                _data = _resp.json()
                lines.append(f"\n✅ 修正成功：Period={_data.get('timeout')}秒"
                            f"（{_data.get('timeout', 0)/60:.0f}分鐘）、"
                            f"Grace={_data.get('grace')}秒（{_data.get('grace', 0)/60:.0f}分鐘）")
        except Exception as e:
            import traceback
            lines.append(f"例外：{type(e).__name__}: {e}\n{traceback.format_exc()}")

    full_text = "\n".join(lines)
    print(full_text)
    set_config(sb, "fix_healthchecks_schedule_result", full_text[:6000])


def stage_diag_healthchecks_config(sb):
    """
    【R98續99新增，總指揮官指示：查明healthchecks.io為何沒有即時發現
    9小時大停擺】用真實HEALTHCHECKS_API_KEY查詢目前check的完整設定
    (Period/Grace/通知管道)，不用猜的。healthchecks.io這個domain不在
    我(Claude)這邊bash_tool的網路allowlist裡，這裡透過GitHub Actions
    (網路完全開放)間接查詢，寫回Supabase讓我能查看結果。
    """
    api_key = os.environ.get("HEALTHCHECKS_API_KEY", "").strip()
    lines = [f"查詢時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}",
            f"HEALTHCHECKS_API_KEY是否有設定: {bool(api_key)}"]
    if not api_key:
        lines.append("沒有設定，無法查詢。")
    else:
        try:
            import requests as _req
            _resp = _req.get("https://healthchecks.io/api/v3/checks/",
                             headers={"X-Api-Key": api_key}, timeout=15)
            lines.append(f"HTTP狀態: {_resp.status_code}")
            if _resp.status_code == 200:
                _checks = _resp.json().get('checks', [])
                lines.append(f"共{len(_checks)}個check")
                for c in _checks:
                    lines.append(f"\n--- {c.get('name', '(未命名)')} ---")
                    lines.append(f"狀態: {c.get('status')}")
                    lines.append(f"最近ping時間: {c.get('last_ping')}")
                    lines.append(f"Period(預期多久ping一次): {c.get('timeout')}秒")
                    lines.append(f"Grace(容忍延遲多久): {c.get('grace')}秒")
                    _channels = c.get('channels', '')
                    # 【R98續111修正】原本這裡用「跨行的f-string運算式」寫法，
                    # 那是Python 3.12才放寬允許的語法(PEP 701)，GitHub Actions
                    # runner用的是Python 3.11，會直接SyntaxError整支程式無法啟動。
                    # 改成先把警語算好放進變數，再單行組字串——這種寫法在所有
                    # Python版本都合法。
                    _ch_warn = ('（⚠️空字串代表完全沒有綁定任何通知管道，'
                                '就算偵測到沉默也不會發出任何警報）') if not _channels else ''
                    lines.append(f"綁定的通知管道ID: {_channels!r}{_ch_warn}")
            else:
                lines.append(f"查詢失敗: {_resp.text[:500]}")
        except Exception as e:
            import traceback
            lines.append(f"查詢例外：{type(e).__name__}: {e}\n{traceback.format_exc()}")

    full_text = "\n".join(lines)
    print(full_text)
    set_config(sb, "diag_healthchecks_config_result", full_text[:6000])


def stage_diag_nvidia_nim_test(sb):
    """
    【R98續72新增，臨時測試，之後會拿掉】總指揮官反映NVIDIA戰略推演
    「全部模型都無法使用」，附件截圖裡的模型名稱(kimi-k2.6/kimi-k3等)
    跟目前repo裡NIM_FALLBACK_MODELS清單完全不同(deepseek-v3.2/llama-
    3.3/kimi-k2.5-instruct等)，懷疑截圖是舊版程式碼的log。用真實
    NVIDIA_API_KEY實測目前清單的每個模型能不能連通，不要用猜的。
    """
    api_key = os.environ.get("NVIDIA_API_KEY", "").strip()
    lines = [f"查詢時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}",
            f"NVIDIA_API_KEY是否有設定: {bool(api_key)}"]
    if not api_key:
        lines.append("沒有設定NVIDIA_API_KEY，無法測試。")
    else:
        # 【R98續73新增，總指揮官指示深入查下去】連續兩輪猜測模型ID字串
        # 都全部失敗(410或已下架)，證實靠猜測不可靠。改用NVIDIA官方
        # /v1/models端點動態查詢「現在真正可用」的模型清單，不再用猜的。
        try:
            import requests as _req
            _models_resp = _req.get(
                "https://integrate.api.nvidia.com/v1/models",
                headers={"Authorization": f"Bearer {api_key}"}, timeout=15)
            lines.append(f"\n【動態查詢/v1/models】HTTP {_models_resp.status_code}")
            if _models_resp.status_code == 200:
                _models_data = _models_resp.json().get('data', [])
                _model_ids = [m.get('id') for m in _models_data]
                lines.append(f"官方目前真正可用的模型總數: {len(_model_ids)}")
                lines.append(f"前30個範例: {_model_ids[:30]}")
            else:
                lines.append(f"查詢失敗: {_models_resp.text[:500]}")
        except Exception as _me:
            lines.append(f"/v1/models查詢例外：{type(_me).__name__}: {_me}")

        lines.append(f"\n目前NIM_FALLBACK_MODELS清單: {NIM_FALLBACK_MODELS}")
        try:
            result = call_ai_models_parallel(
                system_prompt="你是測試助手，請只回覆兩個字：測試成功",
                user_prompt="請回覆",
                api_key=api_key, models=NIM_FALLBACK_MODELS, timeout=15, max_tokens=20)
            lines.append(f"call_ai_models_parallel完整結果: {result}")
        except Exception as e:
            import traceback
            lines.append(f"呼叫拋出例外：{type(e).__name__}: {e}\n{traceback.format_exc()}")
    full_text = "\n".join(lines)
    print(full_text)
    set_config(sb, "diag_nvidia_nim_test_result", full_text[:6000])


def stage_diag_gate1_endtoend_test(sb):
    """
    【R98續57新增，臨時測試，之後會拿掉】總指揮官指示：不要等明天開盤，
    現在(10:15-10:30這個時段)就完整驗證整條鏈路——包含①Shioaji備援在
    真實市場情況下真的能抓到報價 ②量價判斷引擎本身(不含容忍窗口)能
    正確產生pass/fail，不是卡在unknown。

    做法：用真實候選池清單，實際輪詢2次（間隔30秒，模擬真實5分K的
    組成方式），聚合成2根K棒——這步驗證的是「抓價+聚合」這條鏈路
    (含Shioaji備援)在此時此刻真的能運作。然後把這兩根K棒的bar_time
    人工改寫成'09:25'/'09:30'（只是字串標籤，不影響OHLC數值本身，
    量價判斷邏輯只看OHLC不看時間），餵給evaluate_930_gate1()——這步
    驗證的是「判斷引擎本身」在有效資料下能不能正確產生pass/fail。
    兩步分開驗證，才不會因為現在不是09:25/09:30而被容忍窗口擋下來，
    誤以為判斷邏輯本身有問題（容忍窗口本身已經用獨立單元測試驗證過，
    這裡不重複測，只測「資料串起來能不能用」這個更貼近真實的部分）。
    """
    lines = [f"查詢時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}"]
    try:
        # 【R98續58調整】改用固定的高流動性股票測試(2330/2317/2303/2313)，
        # 排除「候選池補位股票本身流動性低、今天真的沒成交」這種干擾
        # 因素，確保測試結果能明確反映「抓價機制本身」有沒有問題。
        symbols = ["2330", "2317", "2303", "2313"]
        lines.append(f"測試標的（固定高流動性股票）: {symbols}")

        pairs = [(s, 'tse') for s in symbols] + [(s, 'otc') for s in symbols]
        sj_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
        sj_secret = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()

        snapshots = []
        for i in range(2):
            poll_time_str = datetime.now(TAIPEI_TZ).strftime('%H:%M:%S')
            live, diag = fetch_live_quotes_resilient(
                pairs, shioaji_api_key=sj_key, shioaji_secret_key=sj_secret)
            _got = sum(1 for s in symbols if live.get(s))
            lines.append(f"第{i+1}次輪詢({poll_time_str})：{_got}/{len(symbols)}檔查到報價"
                        f"，來源分布：{set(v.get('source', 'twse_mis') for v in live.values())}"
                        f"，diag.mass_no_trade={diag.get('mass_no_trade')}")
            # 【R98續61新增，總指揮官指示深入查明修復後為何依然0/4檔】
            # 印出完整_diag內容(不只mass_no_trade)，包含no_trade_syms/
            # truly_missing_syms/rate_limited的實際值，才能準確判斷卡在
            # 哪一步——是fetch_twse_mis_batch本身連呼叫都失敗(exception)，
            # 還是有進到分類但分類本身有第三種狀況沒被涵蓋到。
            lines.append(f"  完整diag內容: {diag}")
            for sym in symbols:
                q = live.get(sym)
                snapshots.append({
                    'symbol': sym, 'poll_time': poll_time_str,
                    'price': q.get('price') if q else None,
                    'volume_cum': q.get('volume_cum') if q else None,
                    'bids': q.get('bids') if q else None,
                    'asks': q.get('asks') if q else None,
                })
            if i == 0:
                time.sleep(30)

        bars_by_symbol = aggregate_intraday_snapshots_to_bars(snapshots, bar_minutes=5)
        lines.append(f"\n聚合結果：{len(bars_by_symbol)}檔有產生K棒")

        # 【核心驗證】把每檔的前兩根K棒bar_time改寫成09:25/09:30，餵給
        # gate1判斷引擎，看是否能正確產生pass/fail(不是卡在unknown)。
        pass_fail_count = {'strong_bull': 0, 'weak_bull': 0, 'strong_bear': 0, 'weak_bear': 0,
                          'unclear': 0, 'unknown': 0, 'stale': 0, 'other': 0}
        sample_details = []
        for sym, bars in bars_by_symbol.items():
            if len(bars) < 2:
                continue
            relabeled = []
            for j, b in enumerate(bars[:2]):
                b2 = dict(b)
                b2['bar_time'] = '09:25' if j == 0 else '09:30'
                relabeled.append(b2)
            result = _wc.evaluate_930_gate1(relabeled)   # 【2026-10-12】原未 import → NameError
            v = result['verdict']
            pass_fail_count[v if v in pass_fail_count else 'other'] += 1
            if len(sample_details) < 5:
                sample_details.append(f"  {sym}: verdict={v}, label={result.get('label')}, "
                                      f"detail={result.get('detail', '')[:80]}")

        lines.append(f"\n判斷引擎測試結果統計（改寫成09:25/09:30後）：{pass_fail_count}")
        lines.append("範例明細：\n" + "\n".join(sample_details))

        if pass_fail_count['unknown'] == len(bars_by_symbol) and bars_by_symbol:
            lines.append("\n⚠️ 全部都是unknown——代表判斷引擎本身可能還有問題，不只是容忍窗口的事，需要進一步查。")
        elif any(pass_fail_count[k] > 0 for k in ('strong_bull', 'weak_bull', 'strong_bear', 'weak_bear', 'unclear')):
            lines.append("\n✅ 判斷引擎在有效資料下能正確產生非unknown的判斷結果，邏輯運作正常。")
    except Exception as e:
        import traceback
        lines.append(f"拋出例外：{type(e).__name__}: {e}\n{traceback.format_exc()}")

    full_text = "\n".join(lines)
    print(full_text)
    set_config(sb, "diag_gate1_endtoend_test_result", full_text[:8000])


def stage_diag_custom_quote_check(sb):
    """
    【R98續48新增，臨時測試，之後會拿掉】總指揮官指示：拿華通(2313)
    真實外部行情站截圖(1:15/1:20/1:25)當比對基準——這裡查詢的symbol
    透過DIAG_SYMBOL環境變數指定(預設2313)，用跟_backtest_one_stock/
    compute_full_signal_for完全同一套fetch_live_quotes_resilient()
    (TWSE MIS+重試+永豐金備援)，記錄查到的即時報價+時間戳，供人工
    對照外部截圖驗證即時性。
    """
    sym = os.environ.get("DIAG_SYMBOL", "2313").strip() or "2313"
    lines = [f"查詢時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}",
            f"查詢標的: {sym}", f"is_twse_market_hours(): {is_twse_market_hours()}"]
    try:
        sj_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
        sj_secret = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
        live_map, diag = fetch_live_quotes_resilient([(sym, 'tse')],
                                                      shioaji_api_key=sj_key, shioaji_secret_key=sj_secret)
        q = live_map.get(sym)
        if q:
            lines.append(f"查到報價: price={q.get('price')}, high={q.get('high')}, "
                        f"low={q.get('low')}, open={q.get('open')}, time={q.get('time')}, "
                        f"source={q.get('source', 'twse_mis')}")
        else:
            lines.append(f"查無報價，diag={diag}")

        # 【R98續65新增，總指揮官反映time欄位可能有時區錯亂】直接呼叫
        # fetch_shioaji_snapshot本身(不透過fetch_live_quotes_resilient
        # 的中間組裝層，那層沒有保留raw_ts)，拿到含原始ts數值的完整
        # 結果，用真實資料直接比對出時間戳到底代表什麼，不用猜。
        if sj_key and sj_secret:
            try:
                sj_result = fetch_shioaji_snapshot([sym], sj_key, sj_secret)
                sj_q = sj_result.get(sym)
                if sj_q and sj_q.get('raw_ts'):
                    _raw = sj_q['raw_ts']
                    _now_utc = datetime.now(timezone.utc)
                    _now_taipei = datetime.now(TAIPEI_TZ)
                    lines.append(f"\n【時區診斷】原始raw_ts(奈秒): {_raw}")
                    lines.append(f"  現在真實時間 UTC: {_now_utc.strftime('%H:%M:%S')}，"
                                f"台北: {_now_taipei.strftime('%H:%M:%S')}")
                    lines.append(f"  用tz=UTC解讀: "
                                f"{datetime.fromtimestamp(_raw/1e9, tz=timezone.utc).strftime('%H:%M:%S')}")
                    lines.append(f"  用tz=TAIPEI_TZ解讀: "
                                f"{datetime.fromtimestamp(_raw/1e9, tz=TAIPEI_TZ).strftime('%H:%M:%S')}")
                    lines.append(f"  完全不指定tz(用系統當地時區naive解讀): "
                                f"{datetime.fromtimestamp(_raw/1e9).strftime('%H:%M:%S')}")
            except Exception as _sj_diag_e:
                lines.append(f"時區診斷呼叫失敗：{_sj_diag_e}")
    except Exception as e:
        import traceback
        lines.append(f"拋出例外：{type(e).__name__}: {e}\n{traceback.format_exc()}")
    full_text = "\n".join(lines)
    print(full_text)
    set_config(sb, "diag_custom_quote_check_result", full_text[:4000])


def stage_diag_p0_signal_live(sb):
    """
    【R98續32新增，臨時診斷用，之後會拿掉】P0主線(compute_full_signal_
    for徹底升級)完成後，用GitHub Actions真實網路環境+真實股票，實際
    跑一次確認price_source是不是真的會用到twse_mis/shioaji(不是一直
    退回historical_close)，不用猜。
    """
    lines = [f"查詢時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}",
            f"is_twse_market_hours(): {is_twse_market_hours()}"]
    for sym in ['2330', '2303', '2317']:
        try:
            result = compute_full_signal_for(sym, sb=sb)
            if result is None:
                lines.append(f"{sym}: 回傳None(fetch_price_hist查不到歷史資料)")
            else:
                lines.append(f"{sym}: price_source={result.get('price_source')}, "
                            f"price={result.get('price')}, gain={result.get('gain')}%, "
                            f"score={result.get('score')}")
        except Exception as e:
            import traceback
            lines.append(f"{sym}: 拋出例外：{type(e).__name__}: {e}\n{traceback.format_exc()}")
    full_text = "\n".join(lines)
    print(full_text)
    set_config(sb, "diag_p0_signal_live_result", full_text)


def stage_diag_shioaji_live(sb):
    """
    【R98續29新增，臨時診斷用，之後會拿掉】總指揮官已完成永豐金API Key
    申請並存進secrets——用GitHub Actions的真實網路環境+真實Key，實際
    呼叫fetch_shioaji_snapshot()查幾檔知名liquid股票，確認整條路徑
    真的能拿到即時報價，不用猜。

    安全提醒：這支診斷stage一樣只呼叫fetch_shioaji_snapshot()做查詢，
    不會呼叫任何下單/CA憑證相關函式，check_shioaji_safety.py會確認
    這一點。
    """
    api_key = (os.environ.get("SHIOAJI_API_KEY") or "").strip()
    secret_key = (os.environ.get("SHIOAJI_SECRET_KEY") or "").strip()
    lines = [f"查詢時間(台北): {datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M:%S')}",
            f"SHIOAJI_API_KEY是否有設定: {'是(長度' + str(len(api_key)) + ')' if api_key else '否'}",
            f"SHIOAJI_SECRET_KEY是否有設定: {'是(長度' + str(len(secret_key)) + ')' if secret_key else '否'}"]
    if not api_key or not secret_key:
        lines.append("金鑰未設定，無法測試，直接結束。")
        full_text = "\n".join(lines)
        print(full_text)
        set_config(sb, "diag_shioaji_live_result", full_text)
        return

    test_symbols = ['2303', '2330', '2317']
    import io
    import contextlib
    _diag_buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(_diag_buf):
            results = fetch_shioaji_snapshot(test_symbols, api_key, secret_key)
        lines.append(f"查詢股票: {test_symbols}")
        lines.append(f"results: {results}")
    except Exception as e:
        import traceback
        lines.append(f"整批呼叫拋出例外：{type(e).__name__}: {e}\n{traceback.format_exc()}")

    # 【R98續30新增，臨時診斷，之後會拿掉】總指揮官反映即時時間欄位顯示
    # 「22:30:00」跟查詢當下的台北時間對不上——與其繼續猜snap.ts的真實
    # 單位(奈秒/微秒/其他)，直接繞過fetch_shioaji_snapshot()的轉換邏輯，
    # 印出snap.ts的原始數值(不做任何轉換)，用這個真實數字回推正確的
    # 換算方式，不用再猜。
    try:
        import shioaji as sj
        _api2 = sj.Shioaji(simulation=False)
        _api2.login(api_key=api_key, secret_key=secret_key, subscribe_trade=False)
        _c = _api2.Contracts.Stocks['2330']
        if _c is not None:
            _raw_snaps = _api2.snapshots([_c], timeout=15000)
            if _raw_snaps:
                _raw = _raw_snaps[0]
                lines.append(f"[原始ts診斷] snap.ts原始值(未轉換): {_raw.ts}")
                lines.append(f"[原始ts診斷] 用/1e9當秒數轉換(現有邏輯): "
                            f"{datetime.fromtimestamp(_raw.ts / 1e9, tz=TAIPEI_TZ)}")
                lines.append(f"[原始ts診斷] 用/1e6當秒數轉換(假設是微秒): "
                            f"{datetime.fromtimestamp(_raw.ts / 1e6, tz=TAIPEI_TZ)}")
                lines.append(f"[原始ts診斷] 完整snapshot物件內容: {_raw}")
        _api2.logout()
    except Exception as _ts_e:
        lines.append(f"[原始ts診斷] 失敗：{type(_ts_e).__name__}: {_ts_e}")

    # 【R98續29補，重要教訓】fetch_shioaji_snapshot()內部自己有try/except，
    # 大部分錯誤(登入失敗/查詢失敗)都在函式內部被接住、印出診斷訊息後
    # 回傳空dict，不會讓例外往外傳——外層這裡原本只看得到「results是空的」
    # 但看不到「為什麼是空的」，因為函式內部的print()訊息一樣飄進讀不到
    # 的GitHub Actions原始log。用跟MOPS財報排程同一招：擷取這段期間的
    # stdout，一起寫進system_config，才能看到函式內部真正發生了什麼。
    _internal_log = _diag_buf.getvalue()
    if _internal_log:
        lines.append(f"函式內部診斷輸出：\n{_internal_log}")
    full_text = "\n".join(lines)
    print(full_text)
    set_config(sb, "diag_shioaji_live_result", full_text)


def stage_key_usage_monitor(sb):
    """
    【R98續31新增，總指揮官方向：金鑰使用量異常監控】薄包裝層，實際
    邏輯都在warroom_core.py的check_api_key_usage_anomaly()（跟網頁端
    共用同一份邏輯，這裡只是排程端的呼叫入口）。獨立成自己的stage/
    cron排程，不跟stage_gate這種控制真實下單決策的關鍵排程混在一起，
    降低互相影響的風險。
    """
    check_api_key_usage_anomaly(sb)
    # 【R98續125新增，總指揮官反映「截至目前都還沒有任何一次紀錄」查證
    # 後確認的根因】這支函式從來沒有寫過system_run_log，網頁版/健康
    # 監控都查不到執行紀錄，看起來像從沒跑過，但排程本身其實有在跑
    # (只是沒有留下痕跡)。補上這筆紀錄。
    try:
        sb.table("system_run_log").insert({
            "run_date": datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d"),
            "stage": "key_usage_monitor", "picked_count": 0, "executed_count": 0,
            "gate_status": "normal", "note": "金鑰使用量異常監控已執行，詳見log裡的[金鑰異常監控]訊息。",
        }).execute()
    except Exception as e:
        print(f"[金鑰異常監控] 寫入system_run_log失敗（不影響監控本身，只是查不到執行紀錄）：{e}")


def _fin_health_batch_size():
    """財報體質每批檔數：FINANCIAL_HEALTH_BATCH_SIZE（手動觸發輸入）；空白或不合法＝預設 20，上限 100（每檔 3 次 FinMind）。"""
    try:
        n = int(os.environ.get("FINANCIAL_HEALTH_BATCH_SIZE") or 20)
    except ValueError:
        return 20
    return min(n, 100) if n > 0 else 20


def _fin_health_lag(sb, FP, targets):
    """本批寫入後的落後檔數（只有數量）。範圍外＝表內有、但不在本排程目標，本排程不會更新。"""
    try:
        rows = sb.table("financial_health_snapshot").select("symbol, quarter_date").execute().data or []
    except Exception as e:
        return f"落後檔數未知（讀取失敗：{type(e).__name__}）"
    today, scope = datetime.now(TAIPEI_TZ).date(), set(targets)
    stale = [r["symbol"] for r in rows if FP.status(r.get("quarter_date"), r["symbol"], today)["code"] == "stale"]
    inside = sum(1 for s in stale if s in scope)
    return f"範圍內落後{inside}檔、尚無紀錄{len(scope - {r['symbol'] for r in rows})}檔、範圍外落後{len(stale) - inside}檔"


def stage_financial_health_scan(sb):
    """
    【R98新增，總指揮官方案二P1：財報體質排程化】

    背景：fetch_financial_health()（毛利率/ROE/現金流品質）原本只在網頁版
    按需查詢（使用者手動點「查詢深度財報」按鈕才觸發），完全沒有排程，
    battery全市場一次抓要400檔×3張表=1200次API額度，對免費額度是災難性
    浪費（這是原本設計時就明講的取捨）。

    範圍縮小：跟stage_broker_flows同一個邏輯，只對get_broker_flows_
    target_symbols()（持倉+雷達+波段候選+當沖候選+週轉率宇宙）掃描，
    不是全市場——這些本來就是系統關注的股票，財報體質對這個範圍才有
    實際意義。

    分批+斷點續傳：財報是季更資料，不需要每天全部重查。這裡用
    financial_health_snapshot表的quarter_date欄位判斷「這一季是否已經
    查過」，已查過的symbol直接跳過，只處理「還沒查這一季」的。每次執行
    只處理一批（預設20檔，比broker_flows的30檔更保守——這裡每檔要打3個
    資料集，單檔成本是broker_flows的3倍），累積觸發自動補齊剩餘的。

    建議排程頻率：每週1-2次即可（財報不會日更），不需要跟broker_flows
    一樣密集排程。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    _this_quarter = f"{datetime.now(TAIPEI_TZ).year}Q{(datetime.now(TAIPEI_TZ).month - 1) // 3 + 1}"

    all_symbols = get_broker_flows_target_symbols(sb)
    if not all_symbols:
        print("[財報體質排程] 目標範圍是空的，跳過本次掃描。")
        return

    # 【R73】原本「這個日曆季查過就跳過」：11/14 前查到的 6/30 財報，整個 Q4 都不會再查，Q3 公告後畫面仍停在 6/30。
    # 改看資料本身的季度是否落後（fin_period.pick_targets）。每次仍只處理一批，API 用量上限不變。
    import fin_period as FP
    try:
        _existing = sb.table("financial_health_snapshot").select("symbol, quarter_date, scan_date").execute().data or []
    except Exception as e:
        print(f"[財報體質排程] 查詢既有快照失敗，視為全部還沒查：{e}")
        _existing = []

    remaining = FP.pick_targets(all_symbols, _existing, datetime.now(TAIPEI_TZ).date())
    _have = {r.get("symbol"): r for r in _existing}
    print(f"[財報體質排程] 目標範圍共{len(all_symbols)}檔，待更新{len(remaining)}檔。")
    if not remaining:
        print("[財報體質排程] 目標範圍內沒有需要更新的，本次不用做事。")
        return

    _batch_size = _fin_health_batch_size()
    symbols = remaining[:_batch_size]
    print(f"[財報體質排程] 本次處理{len(symbols)}檔（還剩{max(0, len(remaining) - len(symbols))}檔"
          f"留給之後的觸發繼續補）。")

    _ok, _fail = 0, 0
    for code in symbols:
        try:
            # 【R98】跟其他排程stage同樣的慣例——不用另外抓fm_token，
            # _finmind_get()內部的多帳號輪替池(set_finmind_tokens()已在
            # 模組載入時設定好)會自動處理，傳空字串即可，比照
            # compute_full_signal_for()等既有呼叫端的一致做法。
            fh = fetch_financial_health(code, "")
            if fh is None:
                _fail += 1
                continue
            # 【R74】抓回來沒有季度時不覆蓋既有有季度的值
            if not fh.get("quarter_date") and (_have.get(code) or {}).get("quarter_date"):
                _fail += 1
                continue
            # 【R98續17修復，總指揮官指示方向C融合系統】原本只寫gross_margin/
            # roe/cash_quality三個舊指標，R98續2早就在fetch_financial_health()
            # 裡算好的debt_ratio/interest_coverage/free_cash_flow三個新指標
            # 從來沒被寫進DB——compute_financial_risk_score()因此永遠只拿得到
            # 一半指標，是個「函式寫好了但資料沒接上」的斷點。這裡一次補齊：
            # 三個新指標直接寫欄位；risk_score/risk_level在排程當下就算好存
            # 起來(不是每次網頁端讀取時才重算)，網頁端/determine_signal因子
            # 直接讀risk_score即可，不用重新呼叫compute_financial_risk_score，
            # 也不用重新查6個指標。
            # 【R98續19修正】interest_coverage已確認FinMind資料源沒有這個
            # 科目、永遠是None，改寫current_ratio(流動比率)——見
            # fetch_financial_health()裡的完整說明。
            _risk = compute_financial_risk_score(fh)
            sb.table("financial_health_snapshot").upsert({
                "symbol": code, "scan_quarter": _this_quarter, "scan_date": run_date,
                "quarter_date": fh.get("quarter_date"), "gross_margin": fh.get("gross_margin"),
                "roe": fh.get("roe"), "cash_quality": fh.get("cash_quality"),
                "cash_quality_note": fh.get("cash_quality_note"),
                "debt_ratio": fh.get("debt_ratio"),
                "current_ratio": fh.get("current_ratio"),
                "free_cash_flow": fh.get("free_cash_flow"),
                "risk_score": _risk.get("score") if _risk else None,
                "risk_level": _risk.get("level") if _risk else None,
            }, on_conflict="symbol").execute()
            _ok += 1
        except Exception as e:
            print(f"[財報體質排程] {code} 處理失敗：{type(e).__name__}: {e}")
            _fail += 1
        time.sleep(1)  # 跟broker_flows同樣的節流考量，對FinMind客氣一點

    print(f"[財報體質排程] 本批完成：{_ok}檔成功、{_fail}檔失敗（本批{len(symbols)}檔）。")
    _lag = _fin_health_lag(sb, FP, all_symbols)
    print(f"[財報體質排程] {_lag}")
    try:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "financial_health_scan",
            "picked_count": len(symbols), "executed_count": _ok,
            # 【R98續109修正，同broker_flows的P0-3語意修正】FinMind單檔要
            # 打3個資料集，額度限制下同一批裡有查不到的是預期內現象，
            # 改用_ok>0判斷是否正常運作。
            "gate_status": "normal" if _ok > 0 else "error",
            "note": f"本季({_this_quarter})財報體質掃描本批：{_ok}成功/{_fail}失敗，"
                    f"還缺{max(0, len(remaining) - len(symbols))}檔。{_lag}。",
        }).execute()
    except Exception as e:
        print(f"[財報體質排程] 寫入log失敗：{e}")


def _validate_previous_trading_day(sb):
    """
    【R95續29新增】自建5分K的回溯驗證輔助函式——在每次stage_intraday_kbar
    開始收集「今天」之前，先驗證「上一個有收集到資料的交易日」，用官方
    日K的開盤/當日最高/最低當基準，交叉比對出組裝邏輯有沒有系統性問題。

    找「上一個交易日」的方式：直接查intraday_5min_bars裡「今天以外，最新
    的一個trade_date」，不用自己猜是昨天還是上週五——這樣就算中間跳過
    某幾天沒收集(排程失敗、假日)，也能正確找到真正有資料可以驗證的那天，
    不會驗證到一個根本沒收集過的日期。
    """
    _today = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        res = (sb.table("intraday_5min_bars").select("trade_date")
              .neq("trade_date", _today).order("trade_date", desc=True).limit(1).execute())
        if not res.data:
            print("[自建5分K回溯驗證] 還沒有任何過去的資料可以驗證，略過（第一次執行時正常）。")
            return
        _prev_date = res.data[0]["trade_date"]
    except Exception as e:
        print(f"[自建5分K回溯驗證] 查詢上一個交易日失敗：{e}，略過本次驗證。")
        return

    try:
        res2 = (sb.table("intraday_5min_bars").select("*")
               .eq("trade_date", _prev_date).execute())
        rows = res2.data or []
    except Exception as e:
        print(f"[自建5分K回溯驗證] 讀取 {_prev_date} 的K棒失敗：{e}，略過本次驗證。")
        return

    by_symbol = {}
    for r in rows:
        by_symbol.setdefault(r["symbol"], []).append(r)

    _ok_count, _bad_count = 0, 0
    import yfinance as yf
    for sym, bars in by_symbol.items():
        try:
            # 【R95續29】用「抓近期一段區間、篩選出那一天」，不用yfinance的
            # start/end單日查詢——這個專案其他地方已經確認period+篩選是
            # 比較穩定可靠的抓法，這裡沿用同一套模式，不引入新的不確定性。
            hist = None
            for _suffix in ('.TW', '.TWO'):
                tk = yf.Ticker(f"{sym}{_suffix}")
                _h = tk.history(period="10d", timeout=10, auto_adjust=False)  # 驗證：與永豐5分K實際成交比對，用未還原官方OHLC
                if _h.empty:
                    continue
                _h.index = _h.index.strftime('%Y-%m-%d')
                if _prev_date in _h.index:
                    hist = _h.loc[[_prev_date]]
                    break
            if hist is None or hist.empty:
                print(f"[自建5分K回溯驗證] {sym} 抓不到 {_prev_date} 的官方日K，無法驗證，跳過。")
                continue
            _daily_open = float(hist['Open'].iloc[0])
            _daily_high = float(hist['High'].iloc[0])
            _daily_low = float(hist['Low'].iloc[0])
        except Exception as e:
            print(f"[自建5分K回溯驗證] {sym} 抓官方日K時發生例外：{e}，跳過。")
            continue

        result = validate_intraday_bars_vs_daily(bars, _daily_open, _daily_high, _daily_low)
        if result['ok']:
            _ok_count += 1
        else:
            _bad_count += 1
            print(f"[自建5分K回溯驗證] ⚠️ {sym}（{_prev_date}）驗證發現異常：{'；'.join(result['issues'])}")

    print(f"[自建5分K回溯驗證] {_prev_date} 共驗證 {_ok_count + _bad_count} 檔，"
         f"{_ok_count} 檔正常、{_bad_count} 檔異常。")


def _get_day_trader_tag(symbol):
    """
    【R97新增，總指揮官依實戰經驗提供：當沖比>50~60%代表短線客在對作，
    波動大機會多】只對Stage2篩出的最終候選（通常個位數~10幾檔）呼叫，
    不對Stage0b全部30檔呼叫，控制FinMind額外用量（fetch_day_trading_info
    本身1次呼叫，加上fetch_price_hist抓當日總成交量，這個是yfinance不吃
    FinMind額度）。

    做法：fetch_day_trading_info()拿當沖成交量，fetch_price_hist()拿當日
    總成交量（兩者單位都是「股」，跟evaluate_day_trader_ratio()要求的
    單位一致，不用轉換），呼叫evaluate_day_trader_ratio()得到判定。

    回傳一段可以直接接進note欄位的文字，任何一段抓不到資料都誠實回報
    「當沖比資料不足」，不是造假一個數字。
    """
    try:
        _dt_info = fetch_day_trading_info(symbol)
        if not _dt_info or _dt_info.get("day_trade_volume") is None:
            return "當沖比資料不足"
        _hist = fetch_price_hist(symbol)
        if _hist is None or _hist.empty:
            return "當沖比資料不足(缺當日總量)"
        _total_volume = float(_hist["Volume"].iloc[-1])
        _r = evaluate_day_trader_ratio(_dt_info["day_trade_volume"], _total_volume,
                                       cold_threshold=30.0, hot_threshold=50.0)
        # 【依總指揮官提供的實戰門檻】50~60%以上代表短線客在對作——這裡
        # hot_threshold改成50(不是核心因子evaluate_day_trader_ratio原本
        # 校準給「投機過熱主力易出貨」判斷用的40)，因為候選池標記的目的
        # 是「當沖機會大」，跟核心因子判斷「主力出貨風險」的門檻嚴格度
        # 不必然相同，這裡刻意調整成總指揮官這次提供的50這個更貼近
        # 「熱門當沖標的」語意的門檻。
        if _r["verdict"] == "unknown":
            return "當沖比資料不足"
        return f"當沖比{_r['ratio_pct']}%" + ("(⚠️短線客對作熱區)" if _r["ratio_pct"] and _r["ratio_pct"] > 50 else "")
    except Exception as e:
        print(f"[候選池-當沖比] {symbol} 查詢失敗：{type(e).__name__}: {e}")
        return "當沖比查詢失敗"


def run_ai_commentary_for_picks(picks, name_map=None, direction_key='direction', default_direction='long'):
    """
    【R97新增，見開發歷程.md「NVIDIA AI推演接進排程」章節】對最終候選/選股
    結果逐一產生NVIDIA AI戰略推演文字，只對「最終結果」呼叫（stage_signal
    的longs+shorts、candidate pool的最終pool_rows），不是對Stage0b/Stage2
    篩選過程中所有候選都呼叫——理由跟day_trader_ratio標記那次一樣，控制
    額外API成本，NVIDIA也是按用量計費，不該對還沒確定要用的候選浪費呼叫。

    picks：list of dict，每個dict至少要有symbol/score等
    compute_full_signal_for()回傳格式的欄位（因為這個函式的回傳已經在
    R97補上了AI推演需要的欄位）。

    name_map：symbol -> 中文名稱的對照表，沒有的話AI prompt裡的名稱會
    直接用代號，不會報錯，只是文字沒那麼友善。

    回傳 {symbol: ai_text} 的dict，任何一檔AI呼叫失敗都不影響其他檔，
    也不影響呼叫端原本的選股/候選池邏輯——AI推演失敗只是少一段文字，
    不該讓整個排程因此掛掉。

    【2026-11-15 單一模型串行】改為與 _strategy_llm_chain 相同的鏈（NVIDIA→Gemini→DeepSeek），
    一檔一次、一家一次，失敗或格式不合才換下一家；不再平行送出。原因：平行多模型只增加額度消耗與逾時風險，
    反方回放 placebo 檢定顯示模型選擇對判斷無可辨別的影響。輸出一律標示「僅供參考，不參與買賣判定」。
    """
    # 【2026-11-15 單一模型串行】改用與 _strategy_llm_chain 相同的鏈：NVIDIA→Gemini→DeepSeek，
    # 一次只呼叫一家，失敗或格式不合才換下一家；跨股票也依序處理，不再平行送出。
    # 所有輸出一律標示「僅供參考，不參與買賣判定」。
    if not (NVIDIA_API_KEY or _gemini_keys() or (os.environ.get("DEEPSEEK_API_KEY") or "").strip()):
        print("[AI推演] 未配置任何 AI 金鑰（NVIDIA／Gemini／DeepSeek），本次跳過所有AI推演（不影響選股/候選池本身）。")
        return {}
    name_map = name_map or {}
    results = {}
    _chain = _strategy_llm_chain("long", validate=_wc.commentary_valid)

    def _run_one(p):
        sym = p.get("symbol")
        if not sym:
            return None, None
        _direction = p.get(direction_key, default_direction)
        _card = dict(p)
        _card.setdefault("code", sym)
        _card["name"] = name_map.get(sym, sym)
        try:
            system_prompt, user_prompt = build_ai_strategy_prompt(_card, direction=_direction)
            ok, text, via = _chain(system_prompt, user_prompt)
            if ok:
                return sym, f"【僅供參考，不參與買賣判定｜{via}】\n\n{text}"
            return sym, f"AI推演失敗：{text}"
        except Exception as e:
            print(f"[AI推演] {sym} 呼叫失敗（不影響選股/候選池結果）：{type(e).__name__}: {e}")
            return sym, None

    # 【2026-10-22 死規則 1：資料先驗證再使用】10/22 候選池沒有帶現價（AI 看到「現價 0.00、PE None」），
    # 結果 AI 寫出「金像電已除牌」「6669 已下市」等錯誤內容。現價不是正數就不呼叫 AI，備註改寫「資料無效」。
    def _px_ok(p):
        for k in ("price", "close", "current_price"):
            try:
                if float(p.get(k) or 0) > 0:
                    return True
            except (TypeError, ValueError):
                pass
        return False
    _bad = [p for p in picks if p.get("symbol") and not _px_ok(p)]
    for p in _bad:
        results[p["symbol"]] = "⚠️資料無效（缺現價），未做 AI 推演"
    if _bad:
        print(f"[AI推演] {len(_bad)} 檔缺現價，略過 AI 推演（不讓 AI 對著 0 元亂推）")
    picks = [p for p in picks if p.get("symbol") and _px_ok(p)]
    if not picks:
        return results
    for p in picks:   # 串行：一次一檔、一次一家模型
        sym, text = _run_one(p)
        if sym:
            results[sym] = text
    return results


def stage_build_intraday_pool(sb):
    """
    【R97新增，見開發歷程.md「候選池篩選架構」章節】為09:24-10:00的5分K
    三關輪詢，自動產生候選池，不再只依賴手動持倉/雷達清單。建議排程時間
    09:15（開盤後15分鐘，供最後一步的盤中補位掃描用今天真實的開盤走勢）。

    三層篩選（依總指揮官確認的完整設計）：
      Stage0a 成交值粗篩：fetch_market_turnover_ranking_with_value()，
        只取上市（總指揮官確認：上櫃流通性不足、波動異常，先不看），
        取成交值前STAGE0A_TOP檔，零額外API成本（bulk端點）。
      Stage0b 區間週轉率細篩：對Stage0a結果逐檔算compute_interval_turnover
        （近10天成交金額/市值），取週轉率前STAGE0B_TOP檔，>50%標記過熱
        （標記不排除，見這輪討論結論——排除會把最熱動能股踢掉）。
      Stage2 系統A評分篩選：對Stage0b結果逐檔跑compute_full_signal_for，
        score>=6歸類多方候選、score<=-6歸類空方候選（門檻比照stage_signal
        的嚴格度——見這輪討論確認：候選池最終會餵給真的會自動下單的
        當沖執行流程，不是網頁版單純「追蹤觀察」的寬鬆情境，該用嚴格門檻）。
      補位掃描：Stage0b篩過、但Stage2沒選中的股票，用fetch_twse_mis_batch
        查「今天」開盤後的漲跌幅，abs(change_pct)>=SUPPLEMENT_GAIN_PCT_MIN
        的補進候選池——解決「昨天普通、今天才轉強」的黑馬會被Stage2嚴格
        門檻漏掉的問題（見這輪討論的解法）。

    最終候選池 = Stage2篩選結果 ∪ 補位掃描結果，寫入intraday_candidate_pool
    表（trade_date, symbol, direction, source, score, turnover_pct,
    overheated, note）。stage_intraday_kbar()會讀這張表併入輪詢清單，
    跟手動持倉/雷達清單取聯集（手動清單優先權更高，不受這裡的門檻限制）。

    這裡的門檻/規模全部用具名常數放在函式開頭，方便總指揮官之後調整不用
    重新設計程式碼結構。
    """
    # 【R97續3修復，見開發歷程.md「候選池rate_limited排查」章節最終結論】
    # get_fm_real_quota_status()之前失敗，總指揮官這輪抓到根本原因：函式
    # 本身沒帶正常瀏覽器身分(User-Agent)被FinMind端點擋掉，跟token/認證
    # 方式無關，已經修好、改用_SESSION發送。現在重新接回真實額度查詢，
    # 開跑前先知道真實剩餘多少，動態決定Stage0b/Stage2能處理幾檔，不用
    # 再只靠寫死的50/30這組經驗值。
    # STAGE0A_TOP/STAGE0B_TOP維持50/30當上限保底（就算真實額度顯示綽綽
    # 有餘，也不無限擴大，避免單次執行時間拖太長），真實額度查詢只在
    # 額度明顯不夠時才往下砍，不會讓額度查詢本身變成「越查越大」的理由。
    # 【R97補做，見開發歷程.md】原本寫死在程式碼裡，總指揮官之後想調整
    # 規模需要改程式碼重新部署——這次改成讀system_config，之後直接在
    # Supabase改一個數字就能調，不用重新部署。找不到設定值時用現在驗證
    # 過穩定的50/30當預設值。
    STAGE0A_TOP = int(get_config(sb, "intraday_pool_stage0a_top", 50))
    STAGE0B_TOP = int(get_config(sb, "intraday_pool_stage0b_top", 30))
    _t_func_start = time.time()   # 【R97續10新增】整段執行時間的起點
    reset_snapshot_cache_counters()   # 【R97續10新增】歸零快取命中統計，這次執行重新算
    TURNOVER_DAYS = 10         # 區間週轉率的天數視窗
    SUPPLEMENT_GAIN_PCT_MIN = 5.0   # 補位掃描：今日漲跌幅絕對值達此門檻才補進
    # 【R97修復，見開發歷程.md「候選池rate_limited排查」章節】總指揮官實測
    # 回報：Stage2 60檔每一檔的FinMind呼叫全數rate_limited，但照文件寫的
    # 每組帳號600次/小時額度計算，2組會員+1訪客(1500次/小時)理論上只用到
    # 這次候選池總用量(380次)的25%，遠遠沒有打滿。這代表真正卡住的不是
    # 「總額度不夠」，是短時間內連續發送請求撞到文件沒寫的瞬間流量限制
    # (burst limit)——加帳號在這種情況下效果有限，因為現在的輪替邏輯是
    # 「有幾組帳號就快速輪流打」，一樣會在短時間內把每一組都連續打過一輪。
    # 這裡在每次FinMind呼叫之間加一個小間隔，拉開請求密度，這是比「多申請
    # 帳號」更直接對症的解法（帳號數量沒變，但不會再短時間內連續轟炸）。
    FINMIND_CALL_PACING_SEC = 0.5

    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")

    # ---------- Stage0a：成交值粗篩（只看上市，零額外API成本） ----------
    try:
        _ranked = fetch_market_turnover_ranking_with_value()
    except Exception as e:
        print(f"[候選池] Stage0a成交值排行抓取失敗，本次跳過候選池產生：{e}")
        return
    _twse_ranked = [(code, val) for code, val, ex in _ranked if ex == 'twse']
    stage0a_codes = [code for code, _val in _twse_ranked[:STAGE0A_TOP]]
    if not stage0a_codes:
        print("[候選池] Stage0a沒有抓到任何上市成交值資料，本次跳過候選池產生"
              "（不影響stage_intraday_kbar的手動清單這條主路徑）。")
        return
    print(f"[候選池] Stage0a：全市場成交值排行(僅上市)取前{len(stage0a_codes)}檔。")
    # 【R97續10新增，總指揮官要求：不要用猜的，程式碼自己把每段花多久
    # 印出來】分段計時，下次執行完直接從log看時間花在哪一段，不用再
    # 靠人工比對log行數猜測。
    _t_stage0a_done = time.time()

    # 【R97續3新增，總指揮官確認：真實額度查詢已修好，重新接回】開跑前先
    # 查一次FinMind真實剩餘額度，動態決定Stage0b能處理幾檔。_real_remaining
    # 是None代表查詢機制本身失敗（不是真的沒額度），這種情況維持
    # STAGE0A_TOP/STAGE0B_TOP的既有規模正常跑，不會誤判成0而砍光候選池
    # ——這是R97續1那次教訓學到的防呆，繼續保留。
    _quota_check = get_fm_real_quota_status()
    _real_remaining = _quota_check["total_remaining"]
    for _t in _quota_check["tokens"]:
        _note = _t.get("note", "")
        print(f"[候選池] FinMind真實額度：已用{_t.get('used')}/{_t.get('limit')}，"
              f"剩餘{_t.get('remaining')}" + (f"（{_note}）" if _note else ""))
    if _real_remaining is None:
        print("[候選池] FinMind真實額度查詢機制本身失敗（詳情見上面log），"
              "無法判斷真實剩餘額度，維持STAGE0A_TOP/STAGE0B_TOP既有規模正常執行。")
    else:
        # Stage0b每檔2次呼叫(股本+價量歷史)，保留20次緩衝不要用到見底
        _affordable0b = max(0, (_real_remaining - 20) // 2)
        if _affordable0b < len(stage0a_codes):
            print(f"[候選池] FinMind真實剩餘額度{_real_remaining}，Stage0b只夠處理約"
                  f"{_affordable0b}檔（原本{len(stage0a_codes)}檔），依成交值高低只取前"
                  f"{_affordable0b}檔。")
            stage0a_codes = stage0a_codes[:_affordable0b]

    # ---------- Stage0b：區間週轉率細篩 ----------
    turnover_info = {}   # code -> compute_interval_turnover()結果
    for code in stage0a_codes:
        try:
            turnover_info[code] = compute_interval_turnover(code, days=TURNOVER_DAYS, sb=sb)
        except Exception as e:
            print(f"[候選池] {code} 區間週轉率計算失敗：{type(e).__name__}: {e}")
        # 【R97續8，總指揮官確認：這裡刻意維持無條件延遲，不要學股本快取
        # 那樣做條件式跳過】compute_interval_turnover內部還有
        # fetch_stock_price_and_value_history（價量歷史）這支完全沒有
        # 快取、每次都真的打FinMind，只有股本那半邊現在有快取。這個延遲
        # 保護的是價量歷史那支，不能拿掉，拿掉會有重新撞burst limit的風險。
        time.sleep(FINMIND_CALL_PACING_SEC)
    scored = [(code, info) for code, info in turnover_info.items()
             if info.get("turnover_pct") is not None]
    scored.sort(key=lambda x: x[1]["turnover_pct"], reverse=True)
    stage0b_codes = [code for code, _info in scored[:STAGE0B_TOP]]
    _overheated_count = sum(1 for c in stage0b_codes if turnover_info[c]["overheated"])
    print(f"[候選池] Stage0b：{len(stage0a_codes)}檔算出區間週轉率{len(scored)}檔，"
          f"取前{len(stage0b_codes)}檔進系統A評分（其中{_overheated_count}檔標記⚠️過熱)。")

    # 【R98新增，總指揮官方案二拍板】把Stage0b通過週轉率細篩的股票累積寫入
    # turnover_universe，作為「過去365天內曾符合週轉率條件」的持久化名單，
    # 供get_broker_flows_target_symbols()當第五個來源使用。用upsert而非
    # insert：已存在的symbol只更新last_qualified_date+qualified_count遞增，
    # 不重複造成第一次通過日期(first_qualified_date)被覆蓋掉。這裡刻意
    # 不做「淘汰」邏輯（365天沒再符合才淘汰）——淘汰是查詢時用
    # last_qualified_date篩選即可達成的效果，不需要額外的刪除排程，避免
    # 又新增一個要維護的刪除邏輯（比照broker_flows表本身有獨立的
    # _cleanup_old_broker_flows，這裡刻意不重複造一個類似的清理階段，
    # 讀取端用WHERE last_qualified_date >= 今天-365天 就能達到同樣效果）。
    if stage0b_codes:
        try:
            _existing_res = (sb.table("turnover_universe").select("symbol, qualified_count")
                              .in_("symbol", stage0b_codes).execute())
            _existing = {r["symbol"]: r.get("qualified_count", 1) for r in (_existing_res.data or [])}
            _tu_rows = [{
                "symbol": code,
                "first_qualified_date": run_date if code not in _existing else None,
                "last_qualified_date": run_date,
                "qualified_count": _existing.get(code, 0) + 1,
            } for code in stage0b_codes]
            # first_qualified_date=None的新symbol要補上run_date，已存在的
            # 則不動它原本的first_qualified_date（upsert只更新有帶值的欄位，
            # 這裡用兩批處理：新symbol帶完整3欄位，舊symbol只更新後兩欄）
            _new_rows = [r for r in _tu_rows if r["symbol"] not in _existing]
            _old_rows = [{"symbol": r["symbol"], "last_qualified_date": r["last_qualified_date"],
                          "qualified_count": r["qualified_count"]}
                         for r in _tu_rows if r["symbol"] in _existing]
            for r in _new_rows:
                r["first_qualified_date"] = run_date
            if _new_rows:
                sb.table("turnover_universe").upsert(_new_rows, on_conflict="symbol").execute()
            for r in _old_rows:
                sb.table("turnover_universe").update({
                    "last_qualified_date": r["last_qualified_date"],
                    "qualified_count": r["qualified_count"],
                }).eq("symbol", r["symbol"]).execute()
            print(f"[候選池-週轉率宇宙] 本次{len(stage0b_codes)}檔中，"
                  f"新增{len(_new_rows)}檔、更新{len(_old_rows)}檔進turnover_universe。")
        except Exception as e:
            print(f"[候選池-週轉率宇宙] 寫入turnover_universe失敗（不影響候選池本身結果）："
                  f"{type(e).__name__}: {e}")
    _t_stage0b_done = time.time()
    print(f"[候選池-計時] Stage0a耗時{_t_stage0a_done - _t_func_start:.1f}秒／"
          f"Stage0b耗時{_t_stage0b_done - _t_stage0a_done:.1f}秒"
          f"（這段是50檔逐檔算週轉率，如果還是很慢，代表snapshot快取"
          f"沒生效、還在逐檔打FinMind，要往這個方向查）")

    # ---------- Stage2：系統A評分，門檻比照stage_signal(±6) ----------
    # 【R97續3修復，見開發歷程.md最終結論】真實額度查詢已修好（根因是
    # 沒帶正常瀏覽器身分被FinMind端點擋掉，不是token問題），開跑前再查
    # 一次，這次算的是Stage2的成本（每檔3次：法人買賣超+融資+營收）。
    # 「連續N檔都是空結果」的偵測繼續保留當第二道安全網，處理額度查詢
    # 本身查完之後、跑到一半才被其他行程搶走額度的情況。
    FINMIND_COST_PER_STAGE2_STOCK = 3
    _quota_check2 = get_fm_real_quota_status()
    _real_remaining2 = _quota_check2["total_remaining"]
    if _real_remaining2 is None:
        print("[候選池] FinMind真實額度查詢機制本身失敗（詳情見上面log），"
              "無法判斷真實剩餘額度，Stage2維持既有規模正常執行。")
    else:
        _affordable2 = max(0, (_real_remaining2 - 20) // FINMIND_COST_PER_STAGE2_STOCK)
        if _affordable2 < len(stage0b_codes):
            print(f"[候選池] FinMind真實剩餘額度{_real_remaining2}，Stage2只夠評分約"
                  f"{_affordable2}檔（原本{len(stage0b_codes)}檔），依區間週轉率高低只取前"
                  f"{_affordable2}檔，其餘下次執行再處理。")
            stage0b_codes = stage0b_codes[:_affordable2]

    RATE_LIMIT_STREAK_STOP = 8
    pool_rows = []
    long_codes, short_codes, stage2_reject_codes = [], [], []
    _consecutive_no_data = 0
    _data_blocked_n = 0
    _stage2_early_stop = False
    for code in stage0b_codes:
        try:
            sig = compute_full_signal_for(code, sb=sb)
        except Exception as e:
            print(f"[候選池] {code} 系統A評分失敗：{type(e).__name__}: {e}")
            time.sleep(FINMIND_CALL_PACING_SEC)
            continue
        if not sig:
            continue
        # 【R97新增，反應式額度保護，總指揮官要求：不用預測，用真實發生的
        # 事實反應】compute_full_signal_for真的偵測到FinMindAPIError
        # (rate_limited)才會回傳finmind_rate_limited=True——這比下面
        # 「連續N檔空結果」的間接推測更直接、更快，一偵測到就立刻停止，
        # 不用再等湊滿8檔才確認。
        if sig.get("finmind_rate_limited"):
            print(f"[候選池] {code} 真的偵測到FinMind rate_limited（不是猜測），"
                  f"立即停止Stage2剩餘評分，已處理{stage0b_codes.index(code) + 1}/"
                  f"{len(stage0b_codes)}檔，其餘下次執行再處理。")
            _stage2_early_stop = True
            break
        # 【判斷是不是額度耗盡】sig存在但score剛好等於0、且完全沒有reasons
        # (代表所有因子都因為缺資料沒觸發)，是額度被打滿的典型症狀——
        # 連續出現太多次就代表額度真的用盡了，不是個別股票剛好沒訊號。
        if sig.get("score") == 0 and not sig.get("reasons"):
            _consecutive_no_data += 1
        else:
            _consecutive_no_data = 0
        if _consecutive_no_data >= RATE_LIMIT_STREAK_STOP:
            print(f"[候選池] 連續{_consecutive_no_data}檔評分都是空結果，研判FinMind額度"
                  f"已經用盡，提早停止Stage2（剩餘{len(stage0b_codes) - stage0b_codes.index(code) - 1}"
                  f"檔這次不評分，下次執行再處理，避免浪費時間硬跑到底）。")
            _stage2_early_stop = True
            break
        _info = turnover_info.get(code, {})
        if _signal_block_reason(sig):         # 【R76】缺法人或行情過期：分數不完整，不列候選也不補位
            _data_blocked_n += 1
        elif sig["score"] >= 6:
            long_codes.append(code)
            _dt_note = _get_day_trader_tag(code)
            pool_rows.append({
                "trade_date": run_date, "symbol": code, "direction": "long", "source": "turnover_score",
                "score": sig["score"], "turnover_pct": _info.get("turnover_pct"),
                "overheated": bool(_info.get("overheated")),
                "note": f"系統A={sig['score']}(≥6多方候選)，{_info.get('note', '')}，{_dt_note}",
            })
        elif sig["score"] <= -6:
            short_codes.append(code)
            _dt_note = _get_day_trader_tag(code)
            pool_rows.append({
                "trade_date": run_date, "symbol": code, "direction": "short", "source": "turnover_score",
                "score": sig["score"], "turnover_pct": _info.get("turnover_pct"),
                "overheated": bool(_info.get("overheated")),
                "note": f"系統A={sig['score']}(≤-6空方候選)，{_info.get('note', '')}，{_dt_note}",
            })
        else:
            stage2_reject_codes.append(code)
        time.sleep(FINMIND_CALL_PACING_SEC)   # 【R97新增】拉開請求間隔，避免撞burst limit
    print(f"[候選池] Stage2：系統A評分完成，多方候選{len(long_codes)}檔／"
          f"空方候選{len(short_codes)}檔／未達門檻{len(stage2_reject_codes)}檔／資料不足{_data_blocked_n}檔"
          + ("（因額度用盡提早停止）" if _stage2_early_stop else ""))
    _t_stage2_done = time.time()
    print(f"[候選池-計時] Stage2耗時{_t_stage2_done - _t_stage0b_done:.1f}秒"
          f"（這段是30檔逐檔跑完整評分含法人/融資/PE/營收/月營收，"
          f"如果還是很慢，同樣代表snapshot快取沒生效）")
    if _stage2_early_stop:
        notify_telegram(f"⚠️ [{run_date}] 候選池Stage2因FinMind額度用盡提早停止，"
                        f"只評分了{len(long_codes) + len(short_codes) + len(stage2_reject_codes)}/"
                        f"{len(stage0b_codes)}檔。已加入請求間隔緩解，若持續發生建議調小"
                        f"STAGE0A_TOP/STAGE0B_TOP降低單次執行的API用量。")

    # ---------- 補位掃描：Stage0b篩過但Stage2沒選中的，用今天開盤走勢補位 ----------
    supplement_codes = []
    if stage2_reject_codes:
        try:
            _pairs = [(c, 'tse') for c in stage2_reject_codes]
            # 【R98續58修復】改用含Shioaji備援的共用函式
            _sj_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
            _sj_secret = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
            _quotes, _ = fetch_live_quotes_resilient(
                _pairs, shioaji_api_key=_sj_key, shioaji_secret_key=_sj_secret)
            for code in stage2_reject_codes:
                q = _quotes.get(code)
                if not q or q.get("change_pct") is None:
                    continue
                _chg = q["change_pct"]
                if abs(_chg) >= SUPPLEMENT_GAIN_PCT_MIN:
                    _direction = "long" if _chg > 0 else "short"
                    supplement_codes.append(code)
                    _info = turnover_info.get(code, {})
                    pool_rows.append({
                        "trade_date": run_date, "symbol": code, "direction": _direction, "source": "momentum_supplement",
                        "score": None, "turnover_pct": _info.get("turnover_pct"),
                        "overheated": bool(_info.get("overheated")),
                        "note": f"昨日評分未達門檻，但今日開盤漲跌幅{_chg}%達補位條件"
                               f"(≥{SUPPLEMENT_GAIN_PCT_MIN}%)，補進候選池。",
                    })
        except Exception as e:
            print(f"[候選池] 補位掃描失敗（不影響前面Stage0/Stage2的結果）：{type(e).__name__}: {e}")
    print(f"[候選池] 補位掃描：{len(stage2_reject_codes)}檔重新檢查今日開盤走勢，"
          f"{len(supplement_codes)}檔補進候選池。")
    _t_supplement_done = time.time()
    print(f"[候選池-計時] 補位掃描耗時{_t_supplement_done - _t_stage2_done:.1f}秒"
          f"（單一批次即時報價查詢，正常應該在幾秒內完成，如果這段很慢，"
          f"代表fetch_twse_mis_batch本身卡住，不是FinMind問題，要往這個"
          f"方向查——跟z欄位='-'那些診斷log是不是同一批一起看）")

    # ---------- 事件驅動過濾：十大會影響股價事件，標記+否決並用 ----------
    # 【R97新增，見開發歷程.md「事件驅動評分系統」章節】對這批已經篩出來
    # 的最終候選（不是對Stage0b全部30檔），查TWSE重大訊息公告，命中
    # 否決類事件(增資減資/募資計劃/經營權之爭併購/內部人買賣)的直接排除，
    # 命中標記類事件(股東會/法說會/股利政策/除權息/月營收/季報)的只在
    # note加註提醒，不排除。零額外FinMind成本——這支是TWSE自己的
    # openapi端點，不計入FinMind額度。
    try:
        _final_codes = {r["symbol"] for r in pool_rows}
        _announcements = fetch_twse_material_announcements()
        _event_map = classify_material_announcements(_announcements, tracked_symbols=_final_codes,
                                                      reference_date=run_date) if _announcements else {}
    except Exception as e:
        print(f"[候選池-事件過濾] 查詢重大訊息失敗（不影響前面篩選結果，本次跳過事件過濾）：{e}")
        _event_map = {}

    if _event_map:
        _vetoed_codes = set()
        for row in pool_rows:
            _code = row["symbol"]
            _events = _event_map.get(_code)
            if not _events:
                continue
            if _events["veto"]:
                _vetoed_codes.add(_code)
                print(f"[候選池-事件過濾] {_code} 命中否決類事件，排除：{_events['veto']}")
            elif _events["tag"]:
                row["note"] = row["note"] + f"，⚠️事件標記：{'；'.join(_events['tag'])}"
        if _vetoed_codes:
            pool_rows = [r for r in pool_rows if r["symbol"] not in _vetoed_codes]
            long_codes = [c for c in long_codes if c not in _vetoed_codes]
            short_codes = [c for c in short_codes if c not in _vetoed_codes]
            print(f"[候選池-事件過濾] 共 {len(_vetoed_codes)} 檔因重大事件被排除：{sorted(_vetoed_codes)}")
            notify_telegram(f"🚨 [{run_date}] 候選池事件過濾：{len(_vetoed_codes)} 檔因重大事件"
                            f"(增資/併購/經營權/內部人買賣等)被排除，不進候選池：{sorted(_vetoed_codes)}")

    # 【R97新增，見開發歷程.md「NVIDIA AI推演接進排程」章節】只對最終候選池
    # （通常10幾檔內）呼叫AI推演，不是對Stage0b/Stage2篩選過程中的候選呼叫。
    # 這裡沒有另外抓中文名稱對照表(name_map)——候選池規模已經控制在小範圍，
    # 多一次批次抓名稱的API成本不划算，AI prompt沒有中文名稱時會直接用
    # 代號，不影響推演本身的判斷內容。
    if pool_rows:
        _ai_reports_pool = run_ai_commentary_for_picks(pool_rows)
        for row in pool_rows:
            _ai_text = _ai_reports_pool.get(row["symbol"])
            if _ai_text:
                row["note"] = row["note"] + f"｜🤖AI推演：{_ai_text[:200]}..."

    # ---------- 寫入 intraday_candidate_pool ----------
    if not pool_rows:
        print("[候選池] 本次沒有任何股票通過候選池篩選，intraday_candidate_pool"
              "今天會是空的（stage_intraday_kbar仍會用手動持倉/雷達清單繼續運作）。")
        return
    try:
        sb.table("intraday_candidate_pool").delete().eq("trade_date", run_date).execute()
        sb.table("intraday_candidate_pool").insert(pool_rows).execute()
        print(f"[候選池] 完成，共寫入 {len(pool_rows)} 檔候選"
              f"（多方{len(long_codes)}／空方{len(short_codes)}／補位{len(supplement_codes)}）。")
        print(f"[候選池-計時] 總耗時{time.time() - _t_func_start:.1f}秒"
              f"（Stage0a {_t_stage0a_done - _t_func_start:.1f}s／"
              f"Stage0b {_t_stage0b_done - _t_stage0a_done:.1f}s／"
              f"Stage2 {_t_stage2_done - _t_stage0b_done:.1f}s／"
              f"補位掃描 {_t_supplement_done - _t_stage2_done:.1f}s／"
              f"其餘含AI推演等 {time.time() - _t_supplement_done:.1f}s）")
        _cache_stats = get_snapshot_cache_counters()
        print(f"[候選池-快取命中率] 價量:{_cache_stats['price_value_hit']}命中/"
              f"{_cache_stats['price_value_miss']}退回FinMind／"
              f"股本:{_cache_stats['shares_hit']}命中/{_cache_stats['shares_miss']}退回FinMind/"
              f"{_cache_stats.get('shares_backoff', 0)}退避跳過／"
              f"法人:{_cache_stats['institutional_hit']}命中/{_cache_stats['institutional_miss']}退回FinMind／"
              f"PE:{_cache_stats['pe_hit']}命中/{_cache_stats['pe_miss']}退回FinMind／"
              f"營收:{_cache_stats['revenue_hit']}命中/{_cache_stats['revenue_miss']}退回FinMind"
              f"（退回FinMind次數多，就是Stage0b/Stage2慢的直接根因，不用再猜）")
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "build_intraday_pool", "picked_count": len(pool_rows),
            "executed_count": len(long_codes) + len(short_codes), "gate_status": "normal",
            "note": f"候選池：多方{len(long_codes)}/空方{len(short_codes)}/補位{len(supplement_codes)}",
        }).execute()
    except Exception as e:
        print(f"[候選池] 寫入Supabase失敗：{e}"
              f"（可能是尚未執行相關migration建立intraday_candidate_pool表）")
        notify_telegram(f"⚠️ [{run_date}] 候選池寫入Supabase失敗，今天stage_intraday_kbar"
                        f"會退回只用手動持倉/雷達清單。錯誤內容：{e}")


def get_industry_map_with_fallback(sb):
    """
    【R98續129新增，從stage_intraday_kbar()裡的R98續128修復抽出來的共用
    helper】fetch_industry_map_raw()完全沒有快取，每次呼叫都重新打一次
    FinMind TaiwanStockInfo——只要那一次剛好遇到限流/逾時失敗，回傳空
    字典，任何依賴這份對照表的功能(9:30三關的龍頭比較、族群輪動熱力圖
    的產業分組)都會全部落空，冒充成大量個別股票的問題，實際上是單一
    FinMind呼叫失敗的單點故障。

    股票的產業分類幾乎不會變動(公司極少改列產業別)，這裡加一層Supabase
    持久化備援快取：這次抓成功就存起來，之後任何一次抓取失敗，都退回
    用「上一次成功抓到的」版本，而不是讓依賴這份資料的功能全部落空。
    只有系統從來沒有任何一次成功過時，才會誠實回傳空字典，不編造。

    回傳 (stock_to_ind, ind_to_stocks) 兩個字典，跟fetch_industry_map_
    raw()的回傳格式完全一致，呼叫端不用區分是不是走了備援路徑。
    """
    _stock_to_ind, _ind_to_stocks = fetch_industry_map_raw()
    if not _stock_to_ind:
        print("[產業分類-備援] fetch_industry_map_raw()這次抓取失敗(空字典)，"
              "嘗試退回上一次成功抓取存下來的備援快取...")
        try:
            _backup_raw = None
            _cfg_res = sb.table("system_config").select("config_value").eq(
                "config_key", "industry_map_backup_cache").execute()
            if _cfg_res.data:
                _backup_raw = _cfg_res.data[0].get("config_value")
            if _backup_raw:
                _stock_to_ind = json.loads(_backup_raw)
                _ind_to_stocks = {}
                for _sid, _ind in _stock_to_ind.items():
                    if _ind:
                        _ind_to_stocks.setdefault(_ind, []).append(_sid)
                print(f"[產業分類-備援] 成功退回備援快取，涵蓋{len(_stock_to_ind)}檔股票的產業分類"
                      f"(可能不是最新資料，但總比整批功能都失去產業對照好)。")
            else:
                print("[產業分類-備援] 沒有任何備援快取可用(可能是系統第一次執行)，"
                      "這次誠實回傳空字典，不編造。")
        except Exception as _cache_e:
            print(f"[產業分類-備援] 讀取備援快取也失敗：{_cache_e}，維持空字典，誠實顯示缺資料。")
    elif _stock_to_ind:
        # 這次抓成功，順手更新備援快取供下次萬一失敗時使用。存快取本身
        # 失敗不影響這次呼叫正常進行，只是代表下次的備援可能舊一點。
        try:
            sb.table("system_config").upsert({
                "config_key": "industry_map_backup_cache",
                "config_value": json.dumps(_stock_to_ind, ensure_ascii=False),
            }, on_conflict="config_key").execute()
        except Exception as _cache_save_e:
            print(f"[產業分類-備援] 更新產業分類備援快取失敗(不影響這次呼叫)：{_cache_save_e}")
    return _stock_to_ind, _ind_to_stocks


def _get_intraday_mode(sb):
    """system_config.intraday_mode：'poll' / 'shadow'(預設) / 'fast'。讀不到一律當 shadow（輪詢仍是正式來源，最保守）。"""
    try:
        v = str(get_config(sb, "intraday_mode", "") or "").strip().lower()
    except Exception:
        v = ""
    return v if v in ("poll", "shadow", "fast") else "shadow"


def _snap_freshness(bars_by_symbol, asked, min_last_bar):
    """快照可用性：被查詢的標的裡，有幾檔的「最後一根完整5分棒」不早於 min_last_bar（'HH:MM'）。
    回傳 (fresh_count, asked_count, ratio, missing_symbols)。純函式。"""
    fresh, missing = 0, []
    for sym in asked:
        bars = bars_by_symbol.get(sym) or []
        if bars and bars[-1]["bar_time"] >= min_last_bar:
            fresh += 1
        else:
            missing.append(sym)
    n = len(asked)
    return fresh, n, (fresh / n if n else 0.0), missing


def _compare_snap_vs_poll(snap_bars, poll_rows, min_samples=8):
    """快照(1分K組成)的5分K 對 輪詢組成的5分K 逐根比對（只比輪詢樣本數>=min_samples 的完整棒）。
    snap_bars: {symbol: [bar,...]}；poll_rows: intraday_5min_bars 的列(list of dict)。純函式。
    回傳 dict：n_pairs、close_med_abs_pct、close_p90_abs_pct、vol_med_abs_pct、vol_p90_abs_pct、n_symbols。"""
    import statistics
    d_close, d_vol, syms = [], [], set()
    for r in poll_rows or []:
        if (r.get("sample_count") or 0) < min_samples:
            continue
        sb_ = {b["bar_time"]: b for b in (snap_bars.get(r["symbol"]) or [])}
        b = sb_.get(r["bar_time"])
        if not b or not r.get("close"):
            continue
        syms.add(r["symbol"])
        d_close.append(abs(b["close"] - float(r["close"])) / float(r["close"]) * 100)
        if r.get("volume") and float(r["volume"]) > 0:
            d_vol.append(abs(b["volume"] - float(r["volume"])) / float(r["volume"]) * 100)

    def _p(xs, q):
        if not xs:
            return None
        xs = sorted(xs)
        return round(xs[min(len(xs) - 1, int(q * len(xs)))], 3)
    return {"n_pairs": len(d_close), "n_symbols": len(syms),
            "close_med_abs_pct": round(statistics.median(d_close), 3) if d_close else None,
            "close_p90_abs_pct": _p(d_close, 0.9),
            "vol_med_abs_pct": round(statistics.median(d_vol), 3) if d_vol else None,
            "vol_p90_abs_pct": _p(d_vol, 0.9), "n_vol_pairs": len(d_vol)}


# 快照模式晉升/退回的驗證門檻（對照輪詢結果）。2026-10-05 以當日收盤後實測校準（私有表 ui_selftest_reports id=26 diag_kbars_compare）：
# Shioaji 當日 1 分K 每檔 270 根(09:01~13:30)、ts 為「分鐘結束」標記(用 end 標記對輪詢 K 棒：收盤價中位數誤差 0.00%、p90 0.26%，
# 成交量中位數誤差 1.8%、p90 6.3%；若誤用 start 標記量誤差中位數 13%)。門檻設在實測的數倍以內、仍能擋掉標記方向/單位錯誤。
SNAP_MIN_FRESH_RATIO = 0.7        # 被查詢標的中，最後一根完整棒夠新的比例下限
SNAP_CMP_MIN_PAIRS = 20
SNAP_CMP_CLOSE_MED_MAX = 0.15     # 收盤價中位數誤差上限（%）
SNAP_CMP_VOL_MED_MAX = 8.0        # 量中位數誤差上限（%）
SNAP_PROMOTE_DAYS = 2             # 連續幾個交易日驗證通過就自動切 fast
# 【2026-10-06 使用者指正】快照要在「9:30 與 10:00 各抓一次」：pass1 在 09:30:30 查（含到 09:30 結束的最後一根 5 分K＝起始 09:25），
# pass2 在 10:00:30 查（含起始 09:55 那根）。K 棒以 complete_before 截斷，所以即使 Worker 晚幾分鐘才派發、結果也一樣（資料是確定的）。
# 若某檔「最後一根完整棒」還沒出現（Shioaji 分K 偶有落後），只對這些檔補查最多 SNAP_MAX_RETRIES 次（每次隔 SNAP_RETRY_WAIT_SEC 秒），
# 且每次快照總查詢數不超過 SNAP_MAX_CALLS（官方：盤中 kbars 一天 270 次，兩次快照各 ≤130 → ≤260）。
SNAP_TARGETS = {1: (9, 30, 30), 2: (10, 0, 30)}
SNAP_COMPLETE_BEFORE = {1: "09:30", 2: "10:00"}
SNAP_MIN_LAST_BAR = {1: "09:25", 2: "09:50"}
SNAP_MAX_RETRIES = 2
SNAP_RETRY_WAIT_SEC = 15
SNAP_MAX_CALLS = 130


def _snap_cmp_ok(cmp_):
    return bool(cmp_ and cmp_.get("n_pairs", 0) >= SNAP_CMP_MIN_PAIRS
                and cmp_.get("close_med_abs_pct") is not None and cmp_["close_med_abs_pct"] <= SNAP_CMP_CLOSE_MED_MAX
                and cmp_.get("vol_med_abs_pct") is not None and cmp_["vol_med_abs_pct"] <= SNAP_CMP_VOL_MED_MAX)


def _run_snap_pass(sb, pass_no, run_date, symbols, leader_of, all_poll_symbols, mode, flush):
    """
    三關快照一次（pass_no=1：台北 09:30，含到 09:30 結束的最後一根＝起始 09:25；pass_no=2：10:00，含起始 09:55 那根）。
    流程：登入 Shioaji → 等到目標時刻（09:30:30／10:00:30）→ 對每檔查「當日」1 分K 一次（不輪詢；落後的檔最多補查 2 次）→ 組 5 分K → 依 mode：
      shadow：不寫正式表；pass2 與輪詢的 intraday_5min_bars 逐根比對，結果寫私有表，連續 SNAP_PROMOTE_DAYS 天通過就自動切 fast；
      fast：驗證可用（>=70% 標的有夠新的棒）就走既有的 _flush_bars_and_gates（寫 5 分K、跑三關、寫結果）；
            不可用 → 自動切回 poll 並推播；pass1 回傳 'fallback_poll' 讓呼叫端改走輪詢。
    回傳 'done' / 'fallback_poll'。
    """
    complete_before = SNAP_COMPLETE_BEFORE[pass_no]
    min_last_bar = SNAP_MIN_LAST_BAR[pass_no]
    target = dt_time(*SNAP_TARGETS[pass_no])
    sj_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
    sj_secret = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()

    def _fail(reason):
        print(f"[三關快照] pass{pass_no} 失敗：{reason}")
        if mode == "fast":
            try:
                set_config(sb, "intraday_mode", "poll")
            except Exception:
                pass
            notify_telegram(f"⚠️ [{run_date}] 三關快照 pass{pass_no} 失敗（{reason}），已自動切回「輪詢」模式。"
                            + ("今天改用輪詢補到 10:00。" if pass_no == 1 else "今天 10:00 的三關收尾沒有資料，請人工確認。"))
            if pass_no == 1:
                return "fallback_poll"
            _log_stage_run(sb, "intraday_gate", run_date, 0, 0, "error", f"快照 pass2 失敗：{reason}")
        else:
            _store_shadow({"ok": False, "reason": reason})
            if pass_no == 2:
                _reset_validated()
        return "done"

    def _store_shadow(rep):
        try:
            sb.table("ui_selftest_reports").insert({
                "run_id": os.environ.get("GITHUB_RUN_ID", ""), "summary": "intraday_snap_shadow",
                "report": {"run_date": run_date, "pass": pass_no, "mode": mode, **rep}}).execute()
        except Exception as e:
            print(f"[三關快照] 寫入私有報告失敗：{type(e).__name__}")

    def _reset_validated():
        try:
            set_config(sb, "intraday_snap_validated_days", "[]")
        except Exception:
            pass

    t0 = time.time()
    api = _wc.open_shioaji_readonly(sj_key, sj_secret)
    if api is None:
        return _fail("Shioaji 登入失敗")
    # 登入(含合約下載)可能耗時；等到目標時刻才查（最多等 8 分鐘，避免卡死）
    _wait_until = time.time() + 8 * 60
    while datetime.now(TAIPEI_TZ).time() < target and time.time() < _wait_until:
        time.sleep(3)
    asked = sorted(set(all_poll_symbols))
    retries_done, first_ratio, first_fetch_clock = 0, None, None

    def _build(kb_):
        return {sym: _wc.kbars_to_5min_bars(rows, complete_before=complete_before) for sym, rows in kb_.items()}

    try:
        kb, diag = _wc.fetch_shioaji_kbars_today(api, asked, run_date)
        first_fetch_clock = datetime.now(TAIPEI_TZ).strftime("%H:%M:%S")
        bars_by_symbol = _build(kb)
        fresh, n, ratio, missing = _snap_freshness(bars_by_symbol, asked, min_last_bar)
        first_ratio = round(ratio, 3)
        # 最後一根完整棒還沒出現的檔（Shioaji 分K 偶有落後）→ 只對這些檔補查，次數與總查詢數都有上限
        while retries_done < SNAP_MAX_RETRIES and missing:
            calls_used = diag["asked"] - len(diag["no_contract"])
            budget = SNAP_MAX_CALLS - calls_used
            redo = [x for x in missing if x not in set(diag["no_contract"])][:max(0, budget)]
            if not redo:
                break
            time.sleep(SNAP_RETRY_WAIT_SEC)
            retries_done += 1
            kb2, d2 = _wc.fetch_shioaji_kbars_today(api, redo, run_date, max_symbols=len(redo))
            for sym_, rows_ in kb2.items():
                kb[sym_] = rows_
            diag["asked"] += d2.get("asked", 0)
            diag["errors"] = (diag.get("errors") or []) + (d2.get("errors") or [])
            diag["got"] = len(kb)
            bars_by_symbol = _build(kb)
            fresh, n, ratio, missing = _snap_freshness(bars_by_symbol, asked, min_last_bar)
    finally:
        try:
            api.logout()
        except Exception:
            pass
    day_open = {sym: _wc.kbars_day_open(rows) for sym, rows in kb.items()}
    day_open = {k: v for k, v in day_open.items() if v}
    print(f"[三關快照] pass{pass_no} {datetime.now(TAIPEI_TZ).strftime('%H:%M:%S')} 查 {n} 檔、有資料 {diag['got']} 檔、"
          f"夠新 {fresh} 檔（{ratio:.0%}；首輪 {first_ratio}，補查 {retries_done} 次）、無合約 {len(diag['no_contract'])}、"
          f"錯誤 {len(diag['errors'])}；耗時 {time.time()-t0:.0f}s")
    valid = ratio >= SNAP_MIN_FRESH_RATIO and n > 0

    if mode == "fast":
        if not valid:
            return _fail(f"可用標的比例過低（{fresh}/{n}）")
        flush(final=(pass_no == 2), bars_override=bars_by_symbol, day_open_override=day_open)
        if pass_no == 2:
            try:
                _validate_previous_trading_day(sb)
            except Exception as e:
                print(f"[三關快照] 昨日回溯驗證失敗（忽略）：{type(e).__name__}")
        return "done"

    # shadow
    rep = {"ok": valid, "asked": n, "got": diag["got"], "fresh": fresh, "ratio": round(ratio, 3),
           "target": "%02d:%02d:%02d" % SNAP_TARGETS[pass_no], "first_fetch_clock": first_fetch_clock,
           "first_ratio": first_ratio, "retries": retries_done,
           "done_clock": datetime.now(TAIPEI_TZ).strftime("%H:%M:%S"),
           "no_contract": diag["no_contract"][:20], "errors": diag["errors"][:20], "missing": missing[:20],
           "sample": {sym: (bars_by_symbol[sym][:3] + bars_by_symbol[sym][-2:]) for sym in list(bars_by_symbol)[:3]}}
    if pass_no == 2:
        try:
            poll_rows = (sb.table("intraday_5min_bars").select("symbol,bar_time,close,volume,sample_count")
                         .eq("trade_date", run_date).in_("symbol", asked).execute().data) or []
        except Exception as e:
            poll_rows = []
            print(f"[三關快照] 讀輪詢K棒失敗：{type(e).__name__}")
        cmp_ = _compare_snap_vs_poll(bars_by_symbol, poll_rows)
        rep["compare"] = cmp_
        passed = valid and _snap_cmp_ok(cmp_)
        rep["passed"] = passed
        print(f"[三關快照-shadow] 與輪詢比對：{cmp_}｜通過={passed}")
        try:
            days = json.loads(get_config(sb, "intraday_snap_validated_days", "[]") or "[]")
        except Exception:
            days = []
        days = [d for d in days if d != run_date]
        if passed:
            days.append(run_date)
            days = days[-SNAP_PROMOTE_DAYS:]
        else:
            days = []
        try:
            set_config(sb, "intraday_snap_validated_days", json.dumps(days))
        except Exception:
            pass
        if passed and len(days) >= SNAP_PROMOTE_DAYS:
            try:
                set_config(sb, "intraday_mode", "fast")
                rep["promoted"] = True
                notify_telegram(f"✅ [{run_date}] 三關快照已連續 {SNAP_PROMOTE_DAYS} 天與輪詢結果相符，"
                                f"自動切換為「快照模式」：之後三關只在 09:30 與 10:00 各抓一次，不再輪詢。"
                                f"（比對：{cmp_}）")
            except Exception as e:
                print(f"[三關快照] 切換 fast 失敗：{type(e).__name__}")
    _store_shadow(rep)
    return "done"


def stage_intraday_snap(sb):
    """三關快照階段（CLI: intraday_snap）。台北 09:50 前＝pass1(09:30)、之後＝pass2(10:00)；可用 INTRADAY_SNAP_PASS 覆蓋。"""
    _p = (os.environ.get("INTRADAY_SNAP_PASS") or "").strip()
    if _p in ("1", "2"):
        pass_no = int(_p)
    else:
        pass_no = 1 if datetime.now(TAIPEI_TZ).time() < dt_time(9, 50) else 2
    _rd = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    try:
        stage_intraday_kbar(sb, snap_pass=pass_no)
    except Exception as e:
        _log_stage_run(sb, "intraday_snap", _rd, 0, 0, "error", f"pass{pass_no} 例外：{type(e).__name__}: {str(e)[:200]}")
        raise
    # Worker 看門狗靠這筆紀錄判斷「這個時點跑過了」，不會重複派發
    _log_stage_run(sb, "intraday_snap", _rd, 0, 0, "normal", f"pass{pass_no} 完成，mode={_get_intraday_mode(sb)}")


def stage_diag_kbars_compare(sb):
    """診斷（私有報告）：拿某日(KBARS_DIAG_DATE，預設今天)輪詢組成的 intraday_5min_bars，對照 Shioaji 當日 1分K 組成的 5分K，
    驗證 ts 標記方向(結束/起始)、成交量單位、價量誤差，用來校準快照模式的驗證門檻。可在收盤後執行。"""
    d = (os.environ.get("KBARS_DIAG_DATE") or datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")).strip()
    rows = (sb.table("intraday_5min_bars").select("symbol,bar_time,open,high,low,close,volume,sample_count")
            .eq("trade_date", d).execute().data) or []
    syms = sorted({r["symbol"] for r in rows})
    print(f"[kbars診斷] {d}：輪詢 K 棒 {len(rows)} 根、{len(syms)} 檔")
    api = _wc.open_shioaji_readonly(os.environ.get("SHIOAJI_API_KEY", "").strip(), os.environ.get("SHIOAJI_SECRET_KEY", "").strip())
    if api is None:
        print("[kbars診斷] 登入失敗")
        return
    try:
        kb, diag = _wc.fetch_shioaji_kbars_today(api, syms, d)
    finally:
        try:
            api.logout()
        except Exception:
            pass
    rep = {"date": d, "poll_bars": len(rows), "poll_syms": len(syms), "kbar_syms": len(kb), "diag": diag}
    first_ts = {}
    for sym, rr in list(kb.items())[:3]:
        first_ts[sym] = {"n": len(rr), "first": [str(x["ts"]) for x in rr[:2]], "last": [str(x["ts"]) for x in rr[-2:]],
                         "vol_first": [x["Volume"] for x in rr[:3]]}
    rep["raw_head"] = first_ts
    results = {}
    for label in ("end", "start"):
        bars = {sym: _wc.kbars_to_5min_bars(r, label=label, complete_before="10:00") for sym, r in kb.items()}
        results[label] = _compare_snap_vs_poll(bars, rows)
    rep["compare_by_label"] = results
    best = "end" if (results["end"]["close_med_abs_pct"] or 99) <= (results["start"]["close_med_abs_pct"] or 99) else "start"
    rep["best_label"] = best
    bars = {sym: _wc.kbars_to_5min_bars(r, label=best, complete_before="10:00") for sym, r in kb.items()}
    pairs = []
    pb = {(r["symbol"], r["bar_time"]): r for r in rows}
    for sym, bl in bars.items():
        for b in bl:
            r = pb.get((sym, b["bar_time"]))
            if r:
                pairs.append({"s": sym, "t": b["bar_time"], "snap_c": b["close"], "poll_c": r["close"],
                              "snap_v": b["volume"], "poll_v": r["volume"], "poll_n": r["sample_count"]})
    rep["pairs_sample"] = pairs[:40]
    print(f"[kbars診斷] 標記方向比較：{results}｜採用 label={best}")
    try:
        sb.table("ui_selftest_reports").insert({"run_id": os.environ.get("GITHUB_RUN_ID", ""),
                                                "summary": "diag_kbars_compare", "report": rep}).execute()
        print("[kbars診斷] 已寫入私有報告 diag_kbars_compare")
    except Exception as e:
        print(f"[kbars診斷] 寫入報告失敗：{type(e).__name__}")


def stage_intraday_kbar(sb, snap_pass=None):
    """
    【R95續28新增】自建5分K 第一階段：資料收集。9:30三關(查15)盤中策略需要
    5分鐘K棒，但FinMind官方分K資料集(TaiwanStockKBar)已確認免費帳號用不了
    (健康度檢查顯示HTTP 400 "Your level is free")。這裡改用專案已經在用、
    已經驗證過穩定的TWSE即時報價端點(fetch_twse_mis_batch)，在9:25-9:50這段
    關鍵時間窗自己反覆輪詢、組裝成5分K，存進intraday_5min_bars表。

    【R96新增第二階段】資料收集穩定運作後，這輪接上三關（查15）判斷邏輯——
    依總指揮官確認的三張參考圖設計：第一關9:30量價配合、第二關族群內個股
    強弱、第三關拉回量價（洗盤或出貨）。判斷本體在warroom_core.py的
    evaluate_930_three_gate()，這裡只負責：①額外把每檔的產業龍頭也併入
    輪詢清單（第二關要比較）②輪詢/組裝5分K結束後呼叫判斷函式③結果寫進
    新的intraday_gate_results表（見supabase_migration_r96_intraday_gate.sql）。

    【R96更新】第三關（拉回體檢）輪詢窗口已從09:51延伸到10:00（總指揮官
    依另一位操盤手的反轉機率經驗法則確認：10:00是明確檢查點，12:45太
    接近收盤(13:30)已經是尾盤階段，不採用）。10:00仍然不算長，第三關
    在窗口延伸初期可能還是常顯示「資料不足」，但已經比09:51多了近10
    分鐘的拉回觀察空間，之後可以持續觀察是否需要再延伸。

    【設計決策，見supabase_migration_r95_intraday_kbar.sql同樣的說明】
    - 只抓持倉+雷達清單，不是全市場——跟券商分點方向二同一個理由。
    - 每30秒輪詢一次，不是每5分鐘才查一次——一根5分鐘K棒內至少10次取樣
      機會，大幅降低「整根K棒開天窗」的機率（aggregate_intraday_
      snapshots_to_bars本身也已經測過這個情境）。
    - 這個排程本身要跑滿整段9:25-9:50時間窗，不是觸發一次就結束——排程
      觸發時間點抓在9:24(留1分鐘緩衝)，內部用time.sleep()跑滿整個窗口，
      不依賴GitHub Actions cron能精準到分鐘級（cron在高負載時段可能有
      幾分鐘延遲，不能靠「每分鐘觸發一次新job」這種設計）。
    - tse/otc判斷：排程端沒有網頁版那套fetch_listed_only_codes()可以用，
      這裡簡化成「每個代號同時查tse跟otc兩種組合」，哪個有回應就用哪個
      ——watchlist通常只有幾十檔，兩倍查詢量還是很小，用簡單換取穩定，
      不用另外維護一份上市/上櫃判斷邏輯。
    - 用try/finally包住整個輪詢迴圈——就算中途發生非預期例外，已經收集
      到的快照還是會被組裝、寫入，不會因為最後一刻出錯就整批作廢。

    【R95續29新增回溯驗證】總指揮官提出：與其被動等資料累積、日後才發現
    組裝邏輯有問題，不如主動拿已經可靠的日K資料交叉比對，及早抓出系統性
    錯誤。今天9:25-9:50才剛開始收集，今天的官方日K要收盤後才會定案，
    沒辦法驗證「今天」——所以改成每次執行時，先驗證「上一個交易日」已經
    收集好、而且官方日K現在已經確定的資料，驗證完再開始收集今天的。
    這樣不用另外排一個獨立的排程階段，每天執行的同時自然而然把前一天的
    資料驗證掉，異常會直接印進log（現階段先不推播Telegram，避免資料
    收集才剛上線就急著推播雜訊——先觀察log幾天，穩定後再考慮要不要推播）。
    """
    # 【R99續：10/5稽核】昨日K棒回溯驗證(yfinance逐檔)原本放在這裡、輪詢開始「之前」，
    # 會把輪詢起點往後拖數分鐘；三關第一關量比需要在 09:20 前就開始輪詢(09:25 那根K棒
    # 才有前一棒可相減出成交量)，所以驗證改到整個輪詢+三關收尾之後才做(見下方 finally)。
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")

    # 【2026-10-05 三關改「快照式」取資料】intraday_mode：'poll'(舊：每30秒輪詢到10:00，約49分鐘/日)、
    # 'shadow'(預設：輪詢仍是正式來源，09:30/10:00 另跑 Shioaji 1分K 快照只做比對驗證)、
    # 'fast'(快照式為正式來源：09:30 與 10:00 各一次，約4~6分鐘/日，不輪詢)。
    _intraday_mode = _get_intraday_mode(sb)
    if not snap_pass and _intraday_mode == "fast" and not os.environ.get("INTRADAY_KBAR_TEST_MINUTES"):
        print("[自建5分K] intraday_mode=fast：三關改由 09:30/10:00 的 1分K 快照負責，輪詢略過（不耗時）。")
        _log_stage_run(sb, "intraday_gate", run_date, 0, 0, "skipped_fast_mode",
                       "快照模式啟用中，輪詢略過（三關由 intraday_snap 09:30/10:00 兩次快照負責）")
        return
    if snap_pass and _intraday_mode == "poll":
        print("[三關快照] intraday_mode=poll（人工停用快照），本次略過。")
        return

    # 【R97新增，總指揮官要求：09:24-10:00不能只靠單一cron觸發點，需要
    # 備援】GitHub Actions排程觸發延遲是平台層級風險，沒辦法保證09:24
    # 這個時間點絕對不會delay。解法不是「加更多主要觸發點」（那樣正常
    # 情況下反而會重複跑、產生衝突/浪費），而是「加一個備用觸發時間點
    # (09:29，見system_scheduler.yml)，觸發時先檢查今天09:24那次是否
    # 已經正常跑過」——如果今天已經有一筆輪詢次數看起來健康的紀錄，
    # 備用觸發就直接跳過，不重複執行；如果今天完全沒有紀錄、或紀錄顯示
    # 輪詢次數異常低（像前幾天的0次），備用觸發才真的接手執行，等於
    # 是「主要觸發失靈時的第二道防線」，不是無條件多跑一次。
    #
    # 【重要，避免跟測試模式互相干擾】手動測試(INTRADAY_KBAR_TEST_MINUTES
    # 有設定)時，不管今天正式排程有沒有跑過，都要強制執行——這道
    # 「今天已經跑過就跳過」的防護，只是為了避免09:24/09:29兩個正式
    # 排程觸發點互相重複，不該擋住總指揮官刻意要測試的手動觸發。
    if snap_pass:
        print("[三關快照] 快照模式不套用「今天已跑過就跳過」防護（shadow 模式 10:00 要在輪詢收尾後仍執行比對）。")
    elif os.environ.get("INTRADAY_KBAR_TEST_MINUTES"):
        print("[自建5分K] 偵測到測試模式(INTRADAY_KBAR_TEST_MINUTES)，"
              "跳過「今天是否已經跑過」的備援防護檢查，強制執行本次測試。")
    else:
        try:
            # 【重要】intraday_kbar這個階段內部寫進system_run_log的stage
            # 欄位實際值是"intraday_gate"（不是"intraday_kbar"這個CLI階段
            # 名稱本身），這是既有程式碼的命名，查詢要用真正寫進去的值，
            # 不是CLI參數名稱。picked_count在這裡代表「三關判斷了幾檔」，
            # 不是輪詢次數本身，但兩者高度相關——輪詢完全失敗(像之前的
            # 0次)時，三關也會是0檔，用這個當健康度代理指標是合理的。
            _today_runs = (sb.table("system_run_log").select("picked_count, note")
                          .eq("run_date", run_date).eq("stage", "intraday_gate")
                          .execute().data) or []
            _healthy_prior_run = any(
                (r.get("picked_count") or 0) >= 3 for r in _today_runs
            )
            if _healthy_prior_run:
                print(f"[自建5分K] 今天({run_date})已經有一筆輪詢次數看起來健康的"
                      f"intraday_kbar紀錄，本次判斷是備援觸發點接手到已經正常執行過"
                      f"的情況，跳過重複執行，避免同一天重複輪詢造成資料衝突/浪費。")
                return
            if _today_runs:
                print(f"[自建5分K] 今天已有 {len(_today_runs)} 筆intraday_kbar紀錄，"
                      f"但輪詢次數都偏低（可能是09:24那次觸發delay或失敗），"
                      f"本次視為備援接手，正常繼續執行。")
        except Exception as e:
            print(f"[自建5分K] 檢查今天既有執行紀錄失敗：{e}，保守起見繼續正常執行"
                  f"（查詢本身失敗不該擋住輪詢執行）。")

    symbols = set()
    direction_of = {}   # symbol -> 'long'/'short'，供稍後三關判斷用；預設long
    try:
        res = sb.table("user_state").select("state_value").eq("state_key", "commander_main").limit(1).execute()
        if res.data:
            state = res.data[0].get("state_value", {}) or {}
            _manual_symbols = set()
            _manual_symbols.update(_clean_symbol(k) for k in (state.get("portfolio") or {}).keys())
            _manual_symbols.update(_clean_symbol(k) for k in (state.get("pinned_stocks") or {}).keys())
            symbols.update(_manual_symbols)
            for _s in _manual_symbols:
                direction_of[_s] = 'long'   # 手動持倉/雷達清單目前沒有方向欄位，預設當多方
    except Exception as e:
        print(f"[自建5分K] 讀取user_state失敗：{e}")

    # 【R97新增，見開發歷程.md候選池章節】讀取stage_build_intraday_pool
    # (08:xx跑，見該函式)產生的當日候選池——週轉率+系統A評分篩選出來的
    # 多空候選，跟手動清單取聯集，手動清單優先權更高（direction_of裡手動
    # 清單已經先設過'long'，這裡候選池的方向只在還沒設過時才補上，不會
    # 覆蓋手動清單原本的方向判斷）。
    #
    # 【R97續7修正，見對話紀錄「候選池延遲根因排查」】原本這裡的註解寫
    # 「候選池抓不到/是空的都不影響，屬於錦上添花不是必要依賴」——這句話
    # 本身沒錯（手動清單這條主路徑確實不受影響），但也正是這句話造成的
    # 沉默失敗：候選池因為排程延遲（Stage2評分卡在FinMind限流）常常
    # 晚於09:24輪詢開始時間才寫完，這裡查到空的候選池時完全沒有任何警告，
    # 導致「候選池空方候選這條路徑整段失效」這件事在正式環境裡默默發生了
    # 好幾週都沒被發現。這裡改成：查到空的候選池時，明確推播Telegram
    # 警告（不是靜默略過），讓總指揮官當天就能知道，不用等好幾週後才
    # 回頭查資料庫才發現。
    try:
        _pool_rows = (sb.table("intraday_candidate_pool").select("symbol,direction")
                      .eq("trade_date", run_date).execute().data) or []
        for _r in _pool_rows:
            _sym = _clean_symbol(_r.get("symbol"))
            if not _sym:
                continue
            symbols.add(_sym)
            if _sym not in direction_of:
                direction_of[_sym] = _r.get("direction") or "long"
        if not _pool_rows and not os.environ.get("INTRADAY_KBAR_TEST_MINUTES"):
            # 【R99續】看門狗把輪詢提前到 09:13 後，候選池(09:08 派發、約 4 分鐘跑完)可能還
            # 差幾十秒才寫完。先等最多 150 秒，不要馬上走「補跑候選池(約4~11分鐘)」把輪詢
            # 起點拖過 09:20，那樣第一關量比又會缺值。
            _wait_deadline = time.time() + 150
            while not _pool_rows and time.time() < _wait_deadline:
                time.sleep(15)
                try:
                    _pool_rows = (sb.table("intraday_candidate_pool").select("symbol,direction")
                                  .eq("trade_date", run_date).execute().data) or []
                except Exception:
                    pass
            if _pool_rows:
                print(f"[自建5分K] 等候後候選池已就緒（{len(_pool_rows)}檔）。")
                for _r in _pool_rows:
                    _sym = _clean_symbol(_r.get("symbol"))
                    if _sym:
                        symbols.add(_sym)
                        direction_of.setdefault(_sym, _r.get("direction") or "long")
        if _pool_rows:
            _pool_short_count = sum(1 for _r in _pool_rows if _r.get("direction") == "short")
            print(f"[自建5分K] 候選池併入 {len(_pool_rows)} 檔（來自stage_build_intraday_pool，"
                  f"其中空方 {_pool_short_count} 檔）。")
        elif snap_pass:
            print("[三關快照] 候選池是空的：本次只用手動持倉/雷達清單（快照模式不補跑候選池，避免耗時；"
                  "候選池另有 08:xx 階段與自我修復路徑）。")
        elif (not os.environ.get("INTRADAY_KBAR_TEST_MINUTES")
              and datetime.now(TAIPEI_TZ).time() < dt_time(9, 20)):
            # 等了仍是空的且還沒過 09:20：不補跑(會拖慢輪詢)，先用手動清單開始輪詢，
            # 輪詢迴圈會每2分鐘重讀候選池，候選池一寫好就併入。
            print("[自建5分K] ⏳ 候選池尚未就緒且未過09:20：先以手動清單開始輪詢，"
                  "候選池稍後寫好會在輪詢中途併入（不補跑，避免拖慢輪詢起點）。")
            notify_telegram(f"ℹ️ [{run_date}] 三關輪詢：候選池尚未就緒，先輪詢手動清單，候選池寫好後自動併入。")
        else:
            # 【R98續28新增，總指揮官確認要加：自我修復機制】2026-08-27實測
            # 抓到根因：build_intraday_pool當天排定09:05執行，但GitHub
            # Actions的排程觸發本身被平台跳過了(00:19到02:57UTC之間整整
            # 2.5小時完全沒有任何run被觸發，GitHub官方文件本身就承認排程
            # 觸發在負載高時可能延遲甚至被跳過，這是平台已知限制，不是我們
            # 的程式碼問題)。與其只是發警告然後放著候選池空一整天，這裡
            # 當場自己補跑一次stage_build_intraday_pool()當自我修復——
            # 會多花約11分鐘(R97續14量測的單次執行時間)，但總比整個交易日
            # 空方候選完全掃描不到來得好。補跑完後重新查一次候選池表，
            # 補跑成功的話症狀在這次09:24輪詢當下就解決，不用等隔天。
            print(f"[自建5分K] ⚠️ 候選池是空的（trade_date={run_date} 查無資料）——"
                  f"這代表今天stage_build_intraday_pool可能還沒跑完、跑失敗，或跑得比"
                  f"這次09:24輪詢晚。啟動自我修復：當場補跑一次stage_build_"
                  f"intraday_pool()（預期約11分鐘）...")
            notify_telegram(f"⚠️ [{run_date}] 09:24三關輪詢：候選池是空的，啟動自我修復"
                            f"（當場補跑build_intraday_pool，預期約11分鐘），完成後會再"
                            f"通知結果。")
            try:
                stage_build_intraday_pool(sb)
                _retry_res = (sb.table("intraday_candidate_pool").select("symbol,direction")
                             .eq("trade_date", run_date).execute().data) or []
                for _r in _retry_res:
                    _sym = _clean_symbol(_r.get("symbol"))
                    if not _sym:
                        continue
                    symbols.add(_sym)
                    if _sym not in direction_of:
                        direction_of[_sym] = _r.get("direction") or "long"
                if _retry_res:
                    _retry_short_count = sum(1 for _r in _retry_res if _r.get("direction") == "short")
                    print(f"[自建5分K] 自我修復成功：補跑後取得{len(_retry_res)}檔"
                          f"（空方{_retry_short_count}檔），已併入這次輪詢。")
                    notify_telegram(f"✅ [{run_date}] 09:24三關輪詢自我修復成功：補跑候選池"
                                    f"取得{len(_retry_res)}檔（空方{_retry_short_count}檔），"
                                    f"已併入這次輪詢，不用人工介入。")
                else:
                    print(f"[自建5分K] 自我修復後候選池仍然是空的——這次不是排程被跳過，"
                          f"是今天真的沒有股票通過候選池的篩選門檔，屬於合理情況。")
                    notify_telegram(f"ℹ️ [{run_date}] 09:24三關輪詢：自我修復已補跑，但候選池"
                                    f"仍然是空的——這代表不是排程被跳過，是今天真的沒有股票"
                                    f"通過篩選門檻，不需要人工介入。")
            except Exception as _repair_e:
                print(f"[自建5分K] 自我修復失敗：{type(_repair_e).__name__}: {_repair_e}")
                notify_telegram(f"❌ [{run_date}] 09:24三關輪詢自我修復失敗："
                                f"{type(_repair_e).__name__}: {_repair_e}，這次輪詢仍然只會用"
                                f"手動持倉/雷達清單，麻煩人工確認build_intraday_pool的狀況。")

    except Exception as e:
        print(f"[自建5分K] 讀取intraday_candidate_pool失敗（不影響手動清單這條主路徑）：{e}"
              f"（可能是尚未執行相關migration建表，或今天candidate pool階段還沒跑）")
        notify_telegram(f"⚠️ [{run_date}] 09:24三關輪詢：讀取候選池失敗：{e}")


    # 【R97】上限從40提高到150——候選池機制上線後symbols來源不再只有
    # 手動清單，理論上限要放寬，但仍保留一個安全上限避免上游篩選出問題時
    # 拖垮整個輪詢視窗（實際數量預期會遠低於150，見候選池設計的兩層篩選）。
    symbols = sorted(symbols)[:150]

    if not symbols:
        print("[自建5分K] 持倉+雷達清單+候選池都是空的，跳過本次輪詢。")
        return

    # 【R96新增，5分K第二階段】三關第二關需要龍頭的盤中漲幅當比較基準，
    # 這裡把每檔的固定龍頭一起併入輪詢清單（同一批請求，不加開新批次）。
    #
    # 【R98續128發現、R98續129抽成共用helper】原本這裡直接呼叫
    # fetch_industry_map_raw()完全沒有快取，一次FinMind暫時性失敗就會讓
    # 整批股票同時失去龍頭比較基準(冒充成大量個別股票的問題)——詳細
    # 根因分析見get_industry_map_with_fallback()的docstring。族群輪動
    # 熱力圖排程(stage_industry_rotation_scan)也需要同一份產業對照表、
    # 也會遇到同一種風險，這裡抽成共用函式，兩處都用同一套備援邏輯，
    # 不要各自重複維護一份幾乎一樣的容錯程式碼。
    _stock_to_ind, _ = get_industry_map_with_fallback(sb)

    leader_symbols = set()
    leader_of = {}   # symbol -> leader_code，供稍後三關判斷時查對照
    self_leader = set()   # 【2026-10-15】自己就是所屬產業龍頭的股票：第二關不適用，不再誤報「缺龍頭資料」
    for s in symbols:
        _ld_code, _ld_name = get_industry_leader_for_symbol(s, _stock_to_ind)
        if _ld_code:
            leader_symbols.add(_ld_code)
            leader_of[s] = _ld_code
        elif is_fixed_industry_leader(s, _stock_to_ind):
            self_leader.add(s)

    # 【R98續R6】用每日算好的動態龍頭對照(stage_compute_industry_leaders 寫在
    # system_config.industry_leader_map)補上 FIXED_INDUSTRY_LEADERS 沒覆蓋的
    # 族群——特別是 FinMind 粗分類「電子工業」(299檔)以及生技/電機機械/建材等。
    # 整段 try/except，且只「補」FIXED 沒給到龍頭的股票、不覆蓋 FIXED 結果：
    # 任何問題(讀不到/格式壞)都完全維持上面 FIXED-only 的舊行為，零回歸風險。
    try:
        _lm_res = sb.table("system_config").select("config_value").eq(
            "config_key", "industry_leader_map").execute()
        if _lm_res.data:
            _leader_map = json.loads(_lm_res.data[0]["config_value"])
            _dyn_added = 0
            for s in symbols:
                if s in leader_of:
                    continue   # FIXED 已給龍頭，不覆蓋
                _ind = _stock_to_ind.get(s)
                _cand = _leader_map.get(_ind) if _ind else None
                if _cand and _cand[0] and _cand[0] == s:
                    self_leader.add(s)   # 動態龍頭就是自己
                if _cand and _cand[0] and _cand[0] != s:
                    leader_symbols.add(_cand[0])
                    leader_of[s] = _cand[0]
                    _dyn_added += 1
            if _dyn_added:
                print(f"[自建5分K] 動態龍頭對照補上 {_dyn_added} 檔原本 FIXED 表"
                      f"沒龍頭的股票（電子工業等）。")
    except Exception as _lm_e:
        print(f"[自建5分K] 讀動態龍頭對照失敗，維持只用 FIXED 表："
              f"{type(_lm_e).__name__}: {_lm_e}")

    all_poll_symbols = sorted(set(symbols) | leader_symbols)
    if leader_symbols:
        print(f"[自建5分K] 額外併入 {len(leader_symbols)} 檔產業龍頭一起輪詢"
              f"（供三關第二關比較用），輪詢總數 {len(all_poll_symbols)} 檔。")

    pairs = [(s, 'tse') for s in all_poll_symbols] + [(s, 'otc') for s in all_poll_symbols]

    if not snap_pass:
        print(f"[自建5分K] 對 {len(all_poll_symbols)} 檔股票開始輪詢，預計跑到約10:00（每30秒一次）...")
    snapshots = []
    _poll_count = 0
    _early_flushed = False
    # 【R96修復，見開發歷程.md時區bug章節】改用datetime.now(TAIPEI_TZ)，
    # 結束時間延伸到10:00（總指揮官確認的反轉機率經驗法則檢查點）。
    _end_time = dt_time(10, 0, 0)

    # 【R97新增，總指揮官要求：不想每次都要等明天09:24-10:00這個窄窗口
    # 才能測試完整的多次輪詢流程】讀環境變數INTRADAY_KBAR_TEST_MINUTES，
    # 有設定時（例如手動觸發時在GitHub Actions workflow_dispatch的
    # env裡臨時加這個變數，或直接在repo的Variables設定），改成「從現在
    # 開始跑N分鐘」，不管現在是幾點，都能立刻測試完整的多次輪詢→組K棒
    # →三關判斷這條完整鏈路，不用受限於必須是09:24-10:00這段真實窗口，
    # 也不用等到明天。正式排程(cron)沒有設定這個環境變數時，行為完全
    # 不變，還是照原本09:24觸發、跑到10:00為止的邏輯。
    _test_minutes = os.environ.get("INTRADAY_KBAR_TEST_MINUTES")
    _actual_start = datetime.now(TAIPEI_TZ)
    _is_test_mode = False
    if _test_minutes:
        try:
            _test_minutes_f = float(_test_minutes)
            _end_time = (_actual_start + timedelta(minutes=_test_minutes_f)).time()
            _is_test_mode = True
            print(f"[自建5分K] 🧪 測試模式啟動（INTRADAY_KBAR_TEST_MINUTES={_test_minutes}）："
                  f"不使用正式的10:00截止時間，改成從現在開始跑{_test_minutes}分鐘就結束，"
                  f"目的是讓總指揮官不用等明天09:24-10:00這個窄窗口，現在（只要是盤中，"
                  f"即時報價端點有資料）就能測試完整的多次輪詢→組5分K→三關判斷這條鏈路。"
                  f"正式排程(cron)不會設定這個環境變數，行為不受影響。")
        except ValueError:
            print(f"[自建5分K] INTRADAY_KBAR_TEST_MINUTES='{_test_minutes}'不是有效數字，忽略，"
                  f"維持正式的10:00截止時間。")

    # 【R97修復，總指揮官實測回報：今天輪詢「共0次」，總耗時只有25秒】
    # 根因是GitHub Actions排程觸發時間跟工作「真正開始執行」的時間可能
    # 有延遲——這是GitHub官方文件記載過的已知限制，系統負載高時排程
    # 觸發可能明顯延後。原本的迴圈邏輯是「進迴圈先檢查現在時間有沒有
    # 超過10:00，超過就直接跳出」，如果整個工作因為排隊delay到啟動時
    # 已經過了10:00，迴圈會一次都沒真的輪詢就直接結束，變成0筆資料——
    # 這正是今天發生的情況。這裡先把「真正開始執行的時間」印出來，以後
    # 不用再猜是不是delay造成的；同時把邏輯改成「先做一次輪詢，再檢查
    # 時間」（do-while），就算真的晚啟動，至少能拿到一次快照，不會變成
    # 完全零筆資料。
    if not snap_pass and not _is_test_mode and _actual_start.time() >= _end_time:
        print(f"[自建5分K] ⚠️ 警告：實際開始執行時間是 {_actual_start.strftime('%H:%M:%S')}，"
              f"已經超過預定結束時間10:00——這代表GitHub Actions排程觸發延遲了"
              f"（cron設定09:24觸發，但工作真正開始跑的時間明顯晚於這個時間點）。"
              f"這不是程式邏輯的bug，是GitHub Actions排程佇列延遲的已知限制。"
              f"下面仍會強制跑至少一次輪詢，盡量拿到一筆快照，不會完全零資料，"
              f"但資料品質會比正常情況差很多。")

    # 【R98續55新增，總指揮官開盤時全面查證抓到的真實污染事故】原本只
    # 防「觸發太晚」（上面那段），完全沒防「觸發太早」——2026-09-01
    # 健康監控在台北07:15誤判intraday_kbar漏跑並自動補救觸發，那個時間
    # 點市場根本還沒開盤(09:00才開盤)，卻依然一路跑到10:00，過程中大量
    # 時間段抓到的都是無效/空報價，卻被當成合法K棒寫入intraday_5min_
    # bars，污染了資料表，讓gate1誤判成'stale'(用最早的兩根K棒判斷時，
    # 抓到的是這些收盤前的空頭資料，不是真正09:25/09:30的開盤動能)。
    # 加上「觸發太早」的防護：非測試模式時，如果實際開始執行時間早於
    # 08:30(開盤前30分鐘緩衝)，代表這次觸發不是在合理的交易時段窗口內
    # (可能是健康監控之類的自動補救誤判)，優雅跳過整個輪詢，不寫入任何
    # 污染資料，不要讓「觸發時機不對」的排程去污染真正交易時段的資料。
    _MIN_START_TIME = dt_time(8, 30, 0)
    if not _is_test_mode and _actual_start.time() < _MIN_START_TIME:
        print(f"[自建5分K] ⏭️ 實際開始執行時間是{_actual_start.strftime('%H:%M:%S')}，"
              f"早於08:30這個合理下限(市場09:00才開盤)——這次觸發可能是健康監控之類的"
              f"自動補救機制在非交易時段誤判「漏跑」而觸發的，不是真正09:24該有的正常"
              f"觸發。這裡優雅跳過，不進行任何輪詢，避免抓到收盤前的無效報價、寫入污染"
              f"資料表，讓真正交易時段的K棒/三關判斷失去準確性。")
        return

    def _flush_bars_and_gates(final=True, bars_override=None, day_open_override=None):
        """組裝5分K→寫入→跑三關→寫入。final=False是09:30(快照)／09:36(輪詢)的早期寫入(只upsert，
        不寫run_log/不推播)；final=True是10:00收尾，行為與舊版相同。
        bars_override/day_open_override：快照模式(Shioaji 1分K)直接給組好的5分K與開盤價，不走輪詢快照聚合。"""
        if bars_override is not None:
            print(f"[三關快照] {'10:00 收尾' if final else '09:30 早期寫入'}：使用 Shioaji 1分K 組成的 5分K，"
                  f"共 {len(bars_override)} 檔，開始寫入Supabase並跑三關...")
        else:
            print(f"[自建5分K] {'輪詢結束' if final else '09:36早期寫入'}，共{_poll_count}次，開始組裝5分K並寫入Supabase...")
        # 【R99】每檔當天開盤價(交易所回報的第一筆有效open)，三關第二關基準
        _day_open = dict(day_open_override or {})
        if bars_override is None:
            for _sn in sorted(snapshots, key=lambda x: x['poll_time']):
                _o = _sn.get('open')
                if _o and _sn['symbol'] not in _day_open:
                    try:
                        _day_open[_sn['symbol']] = float(_o)
                    except (TypeError, ValueError):
                        pass
            bars_by_symbol = aggregate_intraday_snapshots_to_bars(snapshots, bar_minutes=5)
        else:
            bars_by_symbol = bars_override
        _total_bars = 0
        for sym, bars in bars_by_symbol.items():
            if not bars:
                continue
            rows = [{
                'symbol': sym, 'trade_date': run_date, 'bar_time': b['bar_time'],
                'open': b['open'], 'high': b['high'], 'low': b['low'], 'close': b['close'],
                'volume': b['volume'], 'sample_count': b['sample_count'],
                # 【R96新增，內外盤成交比率】需先執行supabase_migration_
                # r96_outer_inner_volume.sql，欄位還沒建立前upsert會失敗
                # （下面except會接住，不中止整批寫入）。
                'outer_volume': b.get('outer_volume', 0.0), 'inner_volume': b.get('inner_volume', 0.0),
            } for b in bars]
            try:
                sb.table("intraday_5min_bars").upsert(
                    rows, on_conflict="symbol,trade_date,bar_time").execute()
                _total_bars += len(rows)
            except Exception as e:
                print(f"[自建5分K] {sym} 寫入失敗：{e}"
                     f"（可能是尚未執行supabase_migration_r95_intraday_kbar.sql"
                     f"或supabase_migration_r96_outer_inner_volume.sql建表/加欄位）")
        print(f"[自建5分K] 完成，共寫入 {_total_bars} 根K棒（{len(symbols)}檔股票，"
              f"理論上限每檔5根，實際根數視輪詢期間有沒有抓到有效樣本而定）。")

        # 【R96新增，5分K第二階段】三關判斷只對持倉+雷達的symbols跑，
        # 龍頭symbols只當比較基準。直接用記憶體裡的bars_by_symbol，
        # 不重查Supabase。
        print("[自建5分K] 開始跑9:30三關（查15）判斷...")
        _gate_results, _gate_pass, _gate_fail, _gate_stale = [], 0, 0, 0
        for sym in symbols:
            stock_bars = bars_by_symbol.get(sym, [])
            if not stock_bars:
                continue
            _leader_code = leader_of.get(sym)
            leader_bars = bars_by_symbol.get(_leader_code, []) if _leader_code else None
            _direction = direction_of.get(sym, 'long')
            # 【R97】空方需要日K做防接刀位置檢查(evaluate_short_position_
            # precheck)，多方不需要——只在空方時才多打這次查詢，控制成本。
            _daily_hist = None
            if _direction == 'short':
                try:
                    _daily_hist = fetch_price_hist(sym)
                except Exception as _e:
                    print(f"[自建5分K三關] {sym} 空方防接刀查日K失敗，本次跳過位置檢查："
                          f"{type(_e).__name__}: {_e}")
            try:
                verdict = evaluate_930_three_gate(
                    stock_bars, leader_bars, direction=_direction, daily_hist=_daily_hist,
                    stock_day_open=_day_open.get(sym),
                    leader_day_open=_day_open.get(_leader_code) if _leader_code else None,
                    self_is_leader=(sym in self_leader and not _leader_code),
                    # 快照模式（bars_override）：9:30 整就完整的棒＝起始 09:20/09:25 兩根（end_label）；輪詢維持舊定義
                    end_label=(bars_override is not None))
            except Exception as e:
                print(f"[自建5分K三關] {sym} 判斷失敗：{type(e).__name__}: {e}")
                continue
            _gate_results.append({
                'symbol': sym, 'trade_date': run_date, 'direction': _direction,
                'overall_verdict': verdict['overall_verdict'],
                'overall_label': verdict['overall_label'],
                'gate1_verdict': verdict['gate1']['verdict'] if verdict.get('gate1') else None,
                'gate2_verdict': verdict['gate2']['verdict'] if verdict.get('gate2') else None,
                'gate3_verdict': verdict['gate3']['verdict'] if verdict.get('gate3') else None,
                'detail': verdict,
            })
            if verdict['overall_verdict'] == 'pass':
                _gate_pass += 1
            elif verdict['overall_verdict'] == 'fail':
                _gate_fail += 1
            elif verdict['overall_verdict'] == 'stale':
                _gate_stale += 1
        if _gate_results:
            try:
                sb.table("intraday_gate_results").upsert(
                    _gate_results, on_conflict="symbol,trade_date,direction").execute()
                print(f"[自建5分K三關] 完成，{len(_gate_results)}檔已判斷"
                      f"（合格{_gate_pass}／不合格{_gate_fail}／已過判斷窗口{_gate_stale}"
                      f"／其餘資料不足待觀察）。")
                try:
                    if final:
                        # 【2026-10-05 查證】第一關「量價」需要 09:25 棒的成交量；若輪詢到 09:25 才開始，
                        # 第一根棒沒有「前一棒累計量」可相減 → volume=None → 量比算不出來，第一關只剩K棒形態。
                        # 9/15 起連續 20+ 個交易日都是這樣。這裡把「量比可用檔數」寫進紀錄，缺失時推播一次。
                        _vol_ok = sum(1 for _r in _gate_results
                                      if ((_r.get('detail') or {}).get('gate1') or {}).get('vol_ratio_pct') is not None)
                        _vol_note = f"｜第一關量比可用{_vol_ok}/{len(_gate_results)}檔"
                        if len(_gate_results) >= 3 and _vol_ok == 0:
                            notify_telegram(
                                f"⚠️ [{run_date}] 9:30三關第一關量比全數缺失（{len(_gate_results)}檔）："
                                f"輪詢起點太晚（需在 09:20 前開始，09:25 棒才有前一棒可相減成交量）。"
                                f"請檢查看門狗 intraday_kbar 觸發時間。")
                        sb.table("system_run_log").insert({
                            "run_date": run_date, "stage": "intraday_gate",
                            "picked_count": len(_gate_results),
                            "executed_count": _gate_pass, "gate_status": "normal",
                            "note": f"5分K三關：{len(_gate_results)}檔已判斷，合格{_gate_pass}／"
                                   f"不合格{_gate_fail}／已過判斷窗口{_gate_stale}{_vol_note}",
                        }).execute()
                except Exception as _e:
                    print(f"[自建5分K三關] 寫入system_run_log失敗（不影響三關結果本身）：{_e}")
            except Exception as e:
                # 【R96修復——重大靜默失敗，見開發歷程.md】原本這裡失敗只print到
                # GitHub Actions的log，使用者在網頁上完全看不到任何提示——總指揮官
                # 反映「連續兩天9:30三關查詢都是空的」，這正是這類靜默失敗最典型的
                # 症狀：無法分辨「真的沒有股票通過」跟「寫入根本失敗、表可能還沒建」。
                # 現在推播Telegram+寫system_run_log，失敗不會再悄悄被吞掉。
                print(f"[自建5分K三關] 寫入失敗：{e}"
                     f"（可能是尚未執行supabase_migration_r96_intraday_gate.sql建表）")
                if not final:
                    return   # 早期寫入失敗只記log，由10:00收尾再試並負責告警
                notify_telegram(
                    f"⚠️ [{run_date}] 5分K三關（查15）結果寫入Supabase失敗，"
                    f"即時訊號卡「只看通過三關」今天會是空的（不代表真的沒有股票通過，是寫入本身"
                    f"就失敗了）。最可能原因：尚未執行supabase_migration_r96_"
                    f"intraday_gate.sql建立intraday_gate_results表。錯誤內容：{e}")
                try:
                    sb.table("system_run_log").insert({
                        "run_date": run_date, "stage": "intraday_gate", "picked_count": len(_gate_results),
                        "executed_count": 0, "gate_status": "error",
                        "note": f"寫入intraday_gate_results失敗：{e}",
                    }).execute()
                except Exception:
                    pass   # 連system_run_log都寫不進去，代表Supabase整個連不上，Telegram已經推播過了
        else:
            # 【R96新增】_gate_results本身是空的（代表symbols裡沒有任何一檔真的
            # 抓到5分K bars），這種情況原本完全沒有任何log或提示，跟上面「寫入
            # 失敗」是不同的失敗模式（這是「根本沒資料可判斷」，不是「有資料但
            # 寫不進去」），一樣要讓使用者看得到，不要悄悄跳過。
            print(f"[自建5分K三關] {len(symbols)}檔symbols裡沒有任何一檔抓到5分K bars，"
                  f"跳過三關判斷（可能是今天輪詢階段整個失敗，請檢查上面的輪詢log）。")

    if snap_pass:
        _snap_result = _run_snap_pass(sb, snap_pass, run_date, symbols, leader_of, all_poll_symbols,
                                      _intraday_mode, _flush_bars_and_gates)
        if _snap_result != "fallback_poll":
            return
        print("[三關快照] 快照無法使用，退回輪詢模式繼續（今天用輪詢補到 10:00，資料會比平常晚）。")
        snap_pass = None

    _pool_refresh_state = {'last': time.time(), 'seen': set(symbols)}

    def _refresh_pool_midway():
        """輪詢中途(09:30前、每約2分鐘)重讀候選池，把起點時還沒寫好的新標的併入輪詢。
        失敗一律吞掉，不影響主輪詢。"""
        nonlocal symbols, all_poll_symbols, pairs
        try:
            _rows = (sb.table("intraday_candidate_pool").select("symbol,direction")
                     .eq("trade_date", run_date).execute().data) or []
            _new = []
            for _r in _rows:
                _sym = _clean_symbol(_r.get("symbol"))
                if _sym and _sym not in _pool_refresh_state['seen']:
                    _new.append((_sym, _r.get("direction") or "long"))
            if not _new:
                return
            _dyn = {}
            try:
                _lm = sb.table("system_config").select("config_value").eq(
                    "config_key", "industry_leader_map").execute()
                if _lm.data:
                    _dyn = json.loads(_lm.data[0]["config_value"])
            except Exception:
                _dyn = {}
            _syms = set(symbols)
            _leaders = set()
            for _sym, _dir in _new:
                _pool_refresh_state['seen'].add(_sym)
                _syms.add(_sym)
                direction_of.setdefault(_sym, _dir)
                _ld_code, _ = get_industry_leader_for_symbol(_sym, _stock_to_ind)
                if not _ld_code:
                    _cand = _dyn.get(_stock_to_ind.get(_sym)) if _stock_to_ind.get(_sym) else None
                    if _cand and _cand[0] and _cand[0] != _sym:
                        _ld_code = _cand[0]
                if _ld_code:
                    leader_of[_sym] = _ld_code
                    _leaders.add(_ld_code)
                else:
                    _own = _dyn.get(_stock_to_ind.get(_sym)) if _stock_to_ind.get(_sym) else None
                    if is_fixed_industry_leader(_sym, _stock_to_ind) or (_own and _own[0] == _sym):
                        self_leader.add(_sym)
            symbols = sorted(_syms)[:150]
            all_poll_symbols = sorted(set(symbols) | leader_symbols | _leaders)
            leader_symbols.update(_leaders)
            pairs = [(s_, 'tse') for s_ in all_poll_symbols] + [(s_, 'otc') for s_ in all_poll_symbols]
            print(f"[自建5分K] 中途併入候選池新增 {len(_new)} 檔（這些標的缺前面的K棒，"
                  f"第一關量比可能無法計算），目前輪詢總數 {len(all_poll_symbols)} 檔。")
        except Exception as _rp_e:
            print(f"[自建5分K] 中途重讀候選池失敗（忽略）：{type(_rp_e).__name__}: {_rp_e}")

    try:
        while True:
            _poll_time_str = datetime.now(TAIPEI_TZ).strftime('%H:%M:%S')
            if (not _is_test_mode and time.time() - _pool_refresh_state['last'] >= 120
                    and datetime.now(TAIPEI_TZ).time() < dt_time(9, 30)):
                _pool_refresh_state['last'] = time.time()
                _refresh_pool_midway()
            try:
                # 【R98續55修復，總指揮官指示開盤時全面查證排程，發現重大缺口】
                # 原本直接呼叫沒有備援的fetch_twse_mis_batch()——查資料源健康
                # 週報發現twse_mis_web過去7天是0/109次成功(0.0%)，這代表這個
                # 排程如果TWSE MIS持續失效，會完全抓不到任何報價，聚合不出
                # 任何K棒，這正是今天(09-01)完全沒有intraday_5min_bars資料的
                # 根因。改用跟P0升級/compute_full_signal_for同一套共用函式
                # fetch_live_quotes_resilient()(TWSE MIS+重試+永豐金Shioaji
                # 備援)，這個最核心的盤中K棒收集排程終於也接上備援機制。
                _sj_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
                _sj_secret = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
                live, _live_diag = fetch_live_quotes_resilient(
                    pairs, shioaji_api_key=_sj_key, shioaji_secret_key=_sj_secret)
            except Exception as e:
                print(f"[自建5分K] {_poll_time_str} 輪詢失敗：{e}")
                live = {}
            _poll_count += 1
            for sym in all_poll_symbols:
                q = live.get(sym)
                snapshots.append({
                    'symbol': sym, 'poll_time': _poll_time_str,
                    'price': q.get('price') if q else None,
                    'volume_cum': q.get('volume_cum') if q else None,
                    # 【R99新增】交易所回報的當天開盤價(=當天第一根K的開盤價)，
                    # 三關第二關漲幅基準用，不受輪詢從幾點開始影響。
                    'open': q.get('open') if q else None,
                    # 【R96新增，內外盤成交比率】fetch_twse_mis_batch本來
                    # 就會回傳bids/asks，一併存進快照供tick rule分類，不多打API。
                    'bids': q.get('bids') if q else None,
                    'asks': q.get('asks') if q else None,
                })
            # 【R97修復】原本這個判斷在while迴圈開頭（進迴圈前就檢查），
            # 現在移到「做完至少一次輪詢之後」才檢查要不要結束——這是
            # 「先做一次輪詢、再檢查時間」的do-while寫法，保證至少跑一次。
            _now = datetime.now(TAIPEI_TZ).time()
            # 【R99】09:36早期寫入：09:25/09:30兩根完整棒在09:35就完成，第一關/第二關
            # 此時已可判斷，先寫一次讓網頁不必等到10:00；10:00收尾會覆蓋同一列(upsert)。
            if (not _is_test_mode and not _early_flushed and dt_time(9, 36) <= _now < _end_time):
                _early_flushed = True
                try:
                    _flush_bars_and_gates(final=False)
                except Exception as _ef_e:
                    print(f"[自建5分K] 09:36早期寫入失敗(不影響10:00收尾)：{type(_ef_e).__name__}: {_ef_e}")
            if _now >= _end_time:
                break
            time.sleep(30)
    except Exception as e:
        print(f"[自建5分K] 輪詢迴圈中途發生例外：{type(e).__name__}: {e}——"
              f"已收集到的{_poll_count}次快照仍會嘗試組裝寫入，不整批作廢。")
    finally:
        _flush_bars_and_gates(final=True)
        # 【R99續】昨日K棒回溯驗證改在收尾後才做(原本在輪詢前，會拖慢輪詢起點)。
        try:
            _validate_previous_trading_day(sb)
        except Exception as _vp_e:
            print(f"[自建5分K回溯驗證] 收尾後驗證失敗（忽略）：{type(_vp_e).__name__}: {_vp_e}")


def stage_intraday_execute(sb):
    """
    【R97新增，見開發歷程.md「當沖自動下單」章節】stage_intraday_kbar跑完
    （09:24-10:00收集+三關判斷）之後執行，讀當天intraday_gate_results，
    對overall_verdict='pass'的候選直接自動執行進場，寫入system_portfolio
    (trade_type='intraday', status='holding')，市價進場（用
    fetch_twse_mis_batch現價，不是收盤價，因為現在是盤中）。跟stage_signal
    同樣「各買1張、報酬率等權」的部位邏輯，方便勝率統計互相比較。

    【R97修正，總指揮官確認】多空一視同仁全自動執行，不特別把空方留成
    pending待人工確認——system_portfolio這張表本身是系統自己的追蹤紀錄，
    不是真的呼叫券商下單API（這個專案完全沒有券商下單串接），寫入
    'holding'只是記錄一筆部位供之後統計績效比較用。先前考慮的「券源/
    違約交割」風險，只有在總指揮官自己拿這筆紀錄去下真實市場的空單時
    才會發生，跟這裡的自動記錄本身無關，所以沒有理由把空方特殊化成
    半自動——這正是總指揮官要拿多空、自動vs人工做勝率比較的前提。

    當天同一檔+同方向已經有intraday部位（今天已經進過場）不重複進場，
    避免gate結果每次都是pass時、重複執行到多筆。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    if not is_trading_day():
        print(f"⏭️ {run_date} 非交易日，略過當沖自動執行")
        return
    # 【R99】盤後重複執行防護：盤後(13:30後)或開盤前(09:00前)被補跑時，
    # 即時價其實是收盤價/昨收，進場會產生「同價進出、損益0」的幽靈交易
    # （production實測102筆）。非盤中一律跳過；手動測試可設
    # INTRADAY_EXECUTE_ALLOW_ANYTIME=1 覆蓋。
    _now_t = datetime.now(TAIPEI_TZ).time()
    if not os.environ.get("INTRADAY_EXECUTE_ALLOW_ANYTIME") and not (dt_time(9, 0) <= _now_t <= dt_time(13, 25)):
        print(f"⏭️ 當沖自動執行：現在{_now_t.strftime('%H:%M')}不在盤中(09:00~13:25)，"
              f"跳過，避免盤後以收盤價產生幽靈交易。")
        return

    try:
        gate_rows = (sb.table("intraday_gate_results").select("*")
                    .eq("trade_date", run_date).eq("overall_verdict", "pass").execute().data) or []
    except Exception as e:
        print(f"[當沖執行] 讀取intraday_gate_results失敗：{e}"
              f"（可能是尚未執行migration建表，或今天stage_intraday_kbar還沒跑完）")
        return

    if not gate_rows:
        print(f"[{run_date}] 當沖執行：今天沒有任何三關pass的候選，不動作。")
        return

    try:
        _existing = (sb.table("system_portfolio").select("symbol,side")
                    .in_("trade_type", ["intraday", "intraday_shadow"]).eq("entry_date", run_date)
                    .in_("status", ["holding", "pending"]).execute().data) or []
        _already_in = {(r["symbol"], r.get("side", "long")) for r in _existing}
    except Exception as e:
        print(f"[當沖執行] 查詢既有當沖部位失敗，保守起見本次全部跳過避免重複進場：{e}")
        return

    _candidates = [
        (r["symbol"], r.get("direction", "long"))
        for r in gate_rows
        if (r["symbol"], r.get("direction", "long")) not in _already_in
    ]
    # 【2026-10-22 老闆：當沖報告建議全部做】只執行系統候選池裡的多／空；手動雷達清單只追蹤；exit 不進場；
    # 短線動能做多改影子單；做多每天上限＋同產業上限（規則見 intraday_rules.py）。
    import intraday_rules as IR
    try:
        _pool_today = (sb.table("intraday_candidate_pool").select("symbol,direction,source,note,score")
                       .eq("trade_date", run_date).execute().data) or []
    except Exception as e:
        print(f"[當沖執行] 讀取候選池失敗，保守起見本次不進場：{type(e).__name__}")
        return
    try:
        _ind_of, _ = get_industry_map_with_fallback(sb)
    except Exception:  # noqa: BLE001
        _ind_of = {}
    _plan = IR.plan_entries(_candidates, _pool_today, industry_of=_ind_of)
    _plan_type = {(s_, sd_): (tt_, rs_) for s_, sd_, tt_, rs_ in _plan["enter"]}
    _candidates = [(s_, sd_) for s_, sd_, _tt, _rs in _plan["enter"]]
    for _s, _d, _why in _plan["skipped"]:
        print(f"[當沖執行] {_s}（{_d}）不進場：{_why}")

    # 【2026-10-15 老闆指示：空方第三關「反彈無力確認」硬條件版】
    # 空方候選在進場前再檢查一次：10:00 前後那根的收盤須低於當天開盤，否則反彈已收復起點、不進場。
    # 不合格的把 intraday_gate_results 該筆改成 fail（訊號卡會顯示），並從本次候選移除。資料不足不擋單。
    _short_syms = [sym for sym, d in _candidates if d == "short"]
    if _short_syms:
        try:
            _bar_rows = (sb.table("intraday_5min_bars").select("symbol,bar_time,open,high,low,close,volume")
                         .eq("trade_date", run_date).in_("symbol", _short_syms).execute().data) or []
        except Exception as e:
            print(f"[當沖執行] 讀取5分K失敗，空方第三關無法判斷，視為資料不足不擋單：{e}")
            _bar_rows = []
        _bars_by_sym = {}
        for _b in _bar_rows:
            _bars_by_sym.setdefault(_b["symbol"], []).append(_b)
        _g3_fail, _g3_unknown = [], 0
        for sym in _short_syms:
            g3 = evaluate_short_gate3_rebound(_bars_by_sym.get(sym, []))
            if g3["verdict"] == "unknown":
                _g3_unknown += 1
            try:
                _upd = {"gate3_verdict": g3["verdict"]}
                if g3["verdict"] == "fail":
                    _upd.update({"overall_verdict": "fail", "overall_label": g3["label"]})
                (sb.table("intraday_gate_results").update(_upd)
                   .eq("symbol", sym).eq("trade_date", run_date).eq("direction", "short").execute())
            except Exception as e:
                print(f"[當沖執行] {sym} 空方第三關結果寫回失敗（不影響擋單判斷）：{e}")
            if g3["verdict"] == "fail":
                _g3_fail.append(sym)
        if _g3_fail:
            _candidates = [(s_, d_) for s_, d_ in _candidates if not (d_ == "short" and s_ in _g3_fail)]
        print(f"[{run_date}] 空方第三關：候選{len(_short_syms)}檔，不合格{len(_g3_fail)}檔，資料不足{_g3_unknown}檔。")

    _quotes = {}
    try:
        _pairs = [(sym, 'tse') for sym, _side in _candidates]
        # 【R98續58修復，最高優先——這是實際下單決策點】改用含Shioaji
        # 備援的共用函式，原本直接呼叫沒有備援的fetch_twse_mis_batch()，
        # TWSE MIS失效時進場執行會完全無法取得報價、無法進場。
        _sj_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
        _sj_secret = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
        _quotes, _ = fetch_live_quotes_resilient(
            _pairs, shioaji_api_key=_sj_key, shioaji_secret_key=_sj_secret)
    except Exception as e:
        print(f"[當沖執行] 抓即時報價失敗：{e}")

    executed_long, executed_short, executed_shadow = [], [], []
    _nm_map = _tg_name_map()

    for sym, direction in _candidates:
        q = _quotes.get(sym)
        if not q or not q.get("price"):
            print(f"[當沖執行] {sym}（{direction}）抓不到即時價，本次跳過（下次執行再試）。")
            continue
        price = q["price"]
        side = "long" if direction == "long" else "short"
        _tt, _why = _plan_type.get((sym, direction), ("intraday", ""))
        _sh = IR.size_shares(price)
        try:
            sb.table("system_portfolio").insert({
                "symbol": sym, "side": side, "trade_type": _tt,
                "entry_date": run_date, "entry_price": price, "shares": _sh,
                "capital": round(price * _sh * 1000, 0), "status": "holding",
                "trigger_source": "scheduler_intraday",
                "strategy_tag": "shadow_momentum_dt" if _tt == IR.SHADOW_TYPE else None,
                "select_reason": f"5分K三關(查15){'多方' if side == 'long' else '空方'}三關全過，自動當沖進場｜{_why}｜等資金{IR.DT_CAP:,}元",
            }).execute()
            _lab = f"{_tg_label(_nm_map, sym)}@{price}"
            if _tt == IR.SHADOW_TYPE:
                executed_shadow.append(_lab)
            elif side == "long":
                executed_long.append(_lab)
            else:
                executed_short.append(_lab)
        except Exception as e:
            print(f"[當沖執行] {sym} 寫入system_portfolio失敗：{e}"
                 f"（可能是尚未執行migration，system_portfolio缺trade_type欄位）")

    try:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "intraday_execute",
            "picked_count": len(_candidates),
            "executed_count": len(executed_long) + len(executed_short), "gate_status": "normal",
            "note": f"多方自動進場{len(executed_long)}檔／空方自動進場{len(executed_short)}檔／影子單{len(executed_shadow)}檔／略過{len(_plan['skipped'])}檔",
        }).execute()
    except Exception as e:
        print(f"[當沖執行] 寫入system_run_log失敗：{e}")

    if executed_long or executed_short or executed_shadow:
        msg = f"⚡ [{run_date}] 當沖三關自動執行（每檔等資金 {IR.DT_CAP:,} 元）\n"
        if executed_long:
            msg += f"🔴 多方自動進場（{len(executed_long)}檔）：\n" + "、".join(executed_long) + "\n"
        if executed_short:
            msg += f"🟢 空方自動進場（{len(executed_short)}檔）：\n" + "、".join(executed_short) + "\n"
        if executed_shadow:
            msg += f"👻 影子單（短線動能，不計績效）：" + "、".join(executed_shadow) + "\n"
        if _plan["skipped"]:
            msg += f"⏭️ 略過 {len(_plan['skipped'])} 檔（手動清單只追蹤／上限／同產業／查7 賣出方向）\n"
        notify_telegram(msg)
    print(f"[{run_date}] 當沖執行完成：多方自動進場{len(executed_long)}檔，"
         f"空方自動進場{len(executed_short)}檔。")


def stage_intraday_force_exit(sb):
    """
    【R97新增，見SOP手冊「當沖鐵律」】13:25強制平倉——不管盈虧，所有
    trade_type='intraday'且status='holding'的部位，收盤集合競價前用市價
    （fetch_twse_mis_batch即時報價）全部出清。當沖不留倉是硬性軍規，這裡
    不做任何「再等等看」的判斷，時間到就出場。

    只處理status='holding'（真正有部位的），不處理'pending'（那些是還沒
    人工確認券源的空方候選，本來就沒有真實部位，不需要出場）。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    if not is_trading_day():
        print(f"⏭️ {run_date} 非交易日，略過13:25當沖強制出場")
        return

    try:
        holds = (sb.table("system_portfolio").select("*")
                .in_("trade_type", ["intraday", "intraday_shadow"]).eq("status", "holding").execute().data) or []
    except Exception as e:
        print(f"[當沖強制出場] 讀取持倉失敗：{e}")
        return

    if not holds:
        print(f"[{run_date}] 13:25當沖強制出場：目前沒有任何當沖持倉。")
        return

    try:
        _pairs = [(h["symbol"], 'tse') for h in holds]
        # 【R98續58修復，最高優先——這是實際強制出場決策點】改用含
        # Shioaji備援的共用函式。
        _sj_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
        _sj_secret = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
        _quotes, _ = fetch_live_quotes_resilient(
            _pairs, shioaji_api_key=_sj_key, shioaji_secret_key=_sj_secret)
    except Exception as e:
        print(f"[當沖強制出場] 抓即時報價失敗：{e}")
        _quotes = {}

    # 【2026-10-22 老闆：當沖報告建議全部做】①停損回看：永豐金當日 1 分K、進場後觸及停損價就以停損價記錄出場（等同事先掛停損單）；
    # ②零股等資金（shares 為浮點張數）；③影子單照樣平倉但不計合計；④通知改「等資金、扣成本」＋等權平均。規則見 intraday_rules.py。
    import intraday_rules as IR
    _bars_by = {}
    if IR.DT_STOP_PCT:
        try:
            _api = _wc.open_shioaji_readonly(os.environ.get("SHIOAJI_API_KEY", "").strip(), os.environ.get("SHIOAJI_SECRET_KEY", "").strip())
            if _api is not None:
                _kb, _diag = _wc.fetch_shioaji_kbars_today(_api, sorted({h["symbol"] for h in holds}), run_date, max_symbols=20)
                _bars_by = {k: IR.minute_bars(v) for k, v in _kb.items()}
                print(f"[當沖強制出場] 停損回看：1分K 取得 {len(_bars_by)}/{len({h['symbol'] for h in holds})} 檔")
                _miss = sorted({h["symbol"] for h in holds} - set(_bars_by))
                if _miss:   # 【2026-10-23】1 分K 當天查不到 → 改用快照的當日高低近似（09:30 快照已破停損者不算，避免算到進場前的低點）
                    _sn = _sj_snaps(_api, _miss)
                    try:
                        _t9 = json.loads(get_config(sb, f"tp_snap:{run_date}:09:30", None) or "{}").get("data") or {}
                    except Exception:  # noqa: BLE001
                        _t9 = {}
                    for _s, _v in _sn.items():
                        _p9 = _t9.get(_s)
                        _bars_by[_s] = ("snap", _v["high"], _v["low"], (_p9[1], _p9[2]) if _p9 else None)
                    print(f"[當沖強制出場] 停損回看改用快照：{len(_sn)}/{len(_miss)} 檔")
                try:
                    _api.logout()
                except Exception:  # noqa: BLE001
                    pass
        except Exception as _ke:  # noqa: BLE001
            print(f"[當沖強制出場] 停損回看略過（1分K 失敗，改以 13:25 現價出場）：{type(_ke).__name__}")

    exits, shadow_exits, total_pnl = [], [], 0.0
    _nm_map = _tg_name_map()
    for h in holds:
        sym = h["symbol"]
        entry = float(h.get("entry_price", 0) or 0)
        shares = float(h.get("shares", 0) or 0)
        side = h.get("side", "long")
        if entry <= 0 or shares <= 0:
            continue
        _stop = None
        if IR.DT_STOP_PCT and sym in _bars_by:
            try:
                _et = pd.to_datetime(h.get("created_at"), utc=True).tz_convert("Asia/Taipei").strftime("%H:%M")
            except Exception:  # noqa: BLE001
                _et = "10:05"
            _bb = _bars_by[sym]
            if isinstance(_bb, tuple) and _bb and _bb[0] == "snap":
                _, _hi, _lo, _pre = _bb
                _lv = entry * (1 - IR.DT_STOP_PCT / 100) if side == "long" else entry * (1 + IR.DT_STOP_PCT / 100)
                _hit = (_lo <= _lv) if side == "long" else (_hi >= _lv)
                _pre_hit = _pre is not None and ((_pre[1] <= _lv) if side == "long" else (_pre[0] >= _lv))
                _stop = {"price": round(_lv, 2), "time": "快照", "gap": False} if (_hit and not _pre_hit) else None
            else:
                _stop = IR.stop_check(_bb, _et, entry, side, IR.DT_STOP_PCT)
        if _stop:
            cur, _reason = float(_stop["price"]), "intraday_stop_loss"
        else:
            q = _quotes.get(sym)
            if not q or not q.get("price"):
                print(f"[當沖強制出場] {sym} 抓不到即時價，無法出場，這次跳過"
                     f"（⚠️會留倉違反當沖鐵律，請人工立即處理）。")
                notify_telegram(f"⚠️ [{run_date}] {_tg_label(_nm_map, sym)} 13:25強制出場抓不到即時價，"
                                f"目前仍是holding狀態，請立即人工確認並手動平倉，避免違反當沖不留倉規則。")
                continue
            cur, _reason = float(q["price"]), "intraday_force_exit_1325"
        pnl, roi, net, eq = IR.trade_result(side, entry, cur, shares)
        try:
            sb.table("system_portfolio").update({
                "status": "closed", "exit_date": run_date, "exit_price": cur,
                "exit_reason": _reason,
                "realized_pnl": round(pnl, 0), "realized_roi": round(roi, 2),
            }).eq("id", h["id"]).execute()
            _x = {"label": _tg_label(_nm_map, sym), "side": side, "net": net, "eq_pnl": eq, "stopped": bool(_stop)}
            if h.get("trade_type") == IR.SHADOW_TYPE:
                shadow_exits.append(_x)
            else:
                exits.append(_x)
                total_pnl += eq
        except Exception as e:
            print(f"[當沖強制出場] {sym} 寫入出場失敗：{e}")

    try:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "intraday_force_exit", "picked_count": len(holds),
            "executed_count": len(exits) + len(shadow_exits), "gate_status": "normal",
            "note": f"13:25強制出場{len(exits)}檔（影子單{len(shadow_exits)}檔），等資金扣成本合計{round(total_pnl, 0)}",
        }).execute()
    except Exception as e:
        print(f"[當沖強制出場] 寫入system_run_log失敗：{e}")

    if exits or shadow_exits:
        _sn = f"、停損 {IR.DT_STOP_PCT}%（1分K 回看）" if IR.DT_STOP_PCT else ""
        notify_telegram(IR.exit_report(run_date, exits, shadow_exits, stop_note=_sn))
    print(f"[{run_date}] 13:25當沖強制出場完成：{len(exits)}檔（影子單{len(shadow_exits)}），等資金合計{round(total_pnl, 0)}。")


def _snapshot_trade_date(now=None):
    """
    【2026-10-05 新增】決定「這次快照該記在哪一天」，回傳 (date字串或None, 原因)。

    根因：原本一律用「執行當下的台北日期」當 snapshot_date，但這支排程 cron 是 17:35、
    實際常被 GitHub 延遲到 21:39、23:57 甚至隔天 00:03/00:40 才跑——午夜後跑的那次會把
    「昨天收盤的資料」記成「今天」，造成相鄰兩天數字一模一樣(9/30 與 10/1)，而真正的
    10/1 收盤快照根本沒有(當晚那次被 GitHub 丟掉)。同理盤中(09:00~13:35)跑會把「盤中價」
    記成當天收盤。規則：
      交易日 13:35 之後           → 記今天
      交易日 08:30 之前 / 非交易日 → 記「上一個交易日」(此時報價 = 上一個收盤)
      交易日 08:30~13:35(盤中)    → 不記(None)，避免把盤中價當收盤價
    """
    now = now or datetime.now(TAIPEI_TZ)
    d = now.date()
    t = now.time()
    if is_trading_day(d):
        if t >= dt_time(13, 35):
            return d.strftime("%Y-%m-%d"), "收盤後"
        if t >= dt_time(8, 30):
            return None, "盤中不記(報價是盤中價不是收盤價)"
    prev = d - timedelta(days=1)
    for _ in range(14):
        if is_trading_day(prev):
            return prev.strftime("%Y-%m-%d"), "盤前/休市日，記上一交易日收盤"
        prev -= timedelta(days=1)
    return None, "找不到上一個交易日"


def _snapshot_price_fallback(sb, symbols, snap_date, live_map=None):
    """
    【2026-11-15新增，持倉市值快照的合規備援鏈】即時報價（warroom_core.fetch_live_quotes_resilient）
    在收盤後與 MIS 停用期間回傳空值，快照因此 0/N 檔有報價而整天不寫入。這裡只補「即時報價缺漏」的代號，
    來源全部是已經存在於 Supabase、由既有流程寫入的資料，不新增任何外部呼叫。

    優先順序（同一代號取第一個命中者）：
      ① 同一交易日 twse_market_snapshot.close_price          → source='close'
      ② 同一交易日 live_quote_cache（網頁端寫入的最後成交價）  → source='live_cache'（附報價時間）
      ③ 往回 7 天內最近一個交易日的 close_price               → source='close_prev'（附價格日期）

    回傳 {symbol: {"price": float, "source": str, "price_date": "YYYY-MM-DD", "time": str}}。
    查不到、或價格 <= 0 的代號不會出現在結果裡——呼叫端必須把它當「未估值」略過，不可當 0。
    任何查詢錯誤由呼叫端接住（這裡不吞例外，讓呼叫端決定是否記錄）。
    """
    live_map = live_map or {}
    need = sorted({str(s) for s in symbols if s and not (live_map.get(str(s)) or {}).get("price")})
    if not need:
        return {}
    snap_s = snap_date
    snap_compact = snap_s.replace("-", "")
    earliest = (datetime.strptime(snap_s, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d")

    rows = _wc.sb_fetch_all(lambda: sb.table("twse_market_snapshot")
                            .select("symbol,trade_date,close_price")
                            .in_("symbol", need)
                            .gte("trade_date", earliest).lte("trade_date", snap_s)
                            .not_.is_("close_price", "null")
                            .order("trade_date", desc=True).order("symbol"))
    same_day, prev_day = {}, {}
    for r in rows:   # 已依 trade_date 由新到舊排序，每個代號只取第一筆
        sym = str(r.get("symbol", ""))
        px = r.get("close_price")
        d = str(r.get("trade_date", ""))[:10]
        try:
            px = float(px)
        except (TypeError, ValueError):
            continue
        if not sym or px <= 0 or not d:
            continue
        if d == snap_s:
            same_day.setdefault(sym, {"price": px, "source": "close", "price_date": d, "time": ""})
        else:
            prev_day.setdefault(sym, {"price": px, "source": "close_prev", "price_date": d, "time": ""})

    out = dict(same_day)
    still = [s for s in need if s not in out]
    if still:
        lc_rows = _wc.sb_fetch_all(lambda: sb.table("live_quote_cache")
                                   .select("symbol,price,quote_date,quote_time")
                                   .in_("symbol", still)
                                   .eq("quote_date", snap_compact).order("symbol"))
        for r in lc_rows:
            sym = str(r.get("symbol", ""))
            try:
                px = float(r.get("price"))
            except (TypeError, ValueError):
                continue
            if sym in out or px <= 0:
                continue
            out[sym] = {"price": px, "source": "live_cache", "price_date": snap_s,
                        "time": str(r.get("quote_time") or "")}
    for sym, v in prev_day.items():
        if sym not in out and sym in still:
            out[sym] = v
    return out


def stage_portfolio_value_snapshot(sb):
    """
    【R98續110新增，深層系統檢視P2-2：最大拉回計算精確化】
    【2026-10-05 重寫，修「總權益 -50%~-90%」與相鄰兩天數字相同】

    舊版問題（查證 portfolio_value_snapshot / system_run_log / system_portfolio）：
      ① 把每筆交易的「報酬率%」直接相加(而且每筆倉位大小從 9 千到 380 萬不等)，再叫它
        「總權益%」——1,200 多筆平倉相加出 -50%~-90%，看起來像帳戶虧掉一半，其實不是淨值。
        實際金額加總：已實現約 -12 萬元（本金等級是百萬元以上）。
      ② snapshot_date 用執行當下日期，cron 被延遲到午夜後會把昨天收盤記成今天(9/30=10/1 重複)，
        10/1 當晚的快照整個被 GitHub 丟掉；盤中跑則會把盤中價當收盤。
      ③ 即時報價整批抓失敗時，未實現被默默記成 0、持倉數 0 且 gate_status=normal(9/9、9/14)，
        汙染最大拉回；也沒檢查「有報價的持倉數 / 全部持倉數」覆蓋率。
    新版：
      - 日期：_snapshot_trade_date()，只記收盤價、記在正確交易日。
      - 金額：同時記 NT$ 損益（已實現/未實現/合計，單位= 張數×1000股×價差，做空反向）。
        股數單位：system_portfolio.shares 是「張」(1 張=1000 股)，實測 realized_pnl =
        (出場-進場)×張數×1000，與此一致。
      - 報價覆蓋率 < 80% 就不寫入(留紀錄 skipped_incomplete)，不再把 0 當真值。
      - 報酬率加總欄位(total_equity_pct)保留以相容舊的 MDD，但紀錄文字不再叫「總權益」。
    注意：模擬倉的 realized_pnl 目前沒有扣手續費/證交稅(約 0.3%~0.6%/來回)，這裡不改
    交易紀錄本身，只在說明文字標明。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    snap_date, snap_why = _snapshot_trade_date()
    if snap_date is None:
        print(f"[持倉市值快照] 略過：{snap_why}")
        _log_stage_run(sb, "portfolio_value_snapshot", run_date, 0, 0, "skipped_market_hours",
                       f"略過：{snap_why}")
        return

    try:
        _closed = _wc.sb_fetch_all(lambda: sb.table("system_portfolio").select("realized_roi,realized_pnl,exit_date").eq(
            "status", "closed").order("id"))   # 【2026-10-07】分頁
    except Exception as e:
        print(f"[持倉市值快照] 查已平倉紀錄失敗，本次不記錄（避免寫入錯誤的0）："
              f"{type(e).__name__}: {e}")
        _log_stage_run(sb, "portfolio_value_snapshot", run_date, 0, 0, "error",
                       f"查已平倉紀錄失敗：{type(e).__name__}")
        return
    _closed = [t for t in _closed if t.get("exit_date") and str(t["exit_date"])[:10] <= snap_date]
    _cum_realized = sum(float(t.get("realized_roi", 0) or 0) for t in _closed)
    _cum_realized_pnl = sum(float(t.get("realized_pnl", 0) or 0) for t in _closed)

    try:
        _open_res = sb.table("system_portfolio").select("symbol,entry_price,side,shares").eq(
            "status", "holding").execute()
        _open = _open_res.data or []
    except Exception as e:
        print(f"[持倉市值快照] 查目前持倉失敗，本次不記錄：{type(e).__name__}: {e}")
        _log_stage_run(sb, "portfolio_value_snapshot", run_date, 0, 0, "error",
                       f"查目前持倉失敗：{type(e).__name__}")
        return

    _unrealized_sum = 0.0
    _unrealized_pnl = 0.0
    _open_capital = 0.0
    _open_count = 0
    _src_counts = {"live": 0, "close": 0, "live_cache": 0, "close_prev": 0}
    _prev_dates = []
    if _open:
        try:
            # 【2026-11-15修復】原本呼叫 fetch_listed_only_codes()（缺 rows 參數）→ TypeError 被下面的
            # except 默默吞掉 → 所有持倉都被標成 otc。改用同一份 TaiwanStockInfo 列，只取上市代號。
            _info_rows = fetch_taiwan_stock_info_raw()
            _listed = {str(x.get("stock_id", "")).strip() for x in _info_rows if x.get("type") == "twse"}
        except Exception:
            _listed = set()
        _pairs = [(str(h["symbol"]), "tse" if str(h["symbol"]) in _listed else "otc")
                 for h in _open if h.get("symbol")]
        _sj_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
        _sj_secret = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
        try:
            _live_map, _ = fetch_live_quotes_resilient(
                _pairs, shioaji_api_key=_sj_key, shioaji_secret_key=_sj_secret) if _pairs else ({}, {})
        except Exception as e:
            print(f"[持倉市值快照] 查即時報價失敗：{type(e).__name__}: {e}")
            _live_map = {}
        # 【2026-11-15新增】即時報價缺漏的代號改走收盤備援鏈（來源與時點由 _snapshot_price_fallback 標示）。
        # 備援本身失敗只影響缺報價的代號，不會把有即時報價的代號一起丟掉。
        _sym_list = sorted({str(h["symbol"]) for h in _open if h.get("symbol")})
        try:
            _fallback = _snapshot_price_fallback(sb, _sym_list, snap_date, _live_map)
        except Exception as e:
            print(f"[持倉市值快照] 收盤備援查詢失敗（缺報價的持倉本次不估值）：{type(e).__name__}: {e}")
            _fallback = {}
        for h in _open:
            _sym = str(h.get("symbol", ""))
            _entry = float(h.get("entry_price", 0) or 0)
            _lots = float(h.get("shares", 1) or 1)
            _q = _live_map.get(_sym) or {}
            _now = _q.get("price")
            _src = "live" if _now else None
            if not _now and _sym in _fallback:
                _now = _fallback[_sym]["price"]
                _src = _fallback[_sym]["source"]
                if _src == "close_prev":
                    _prev_dates.append(_fallback[_sym]["price_date"])
            # 沒有任何價格來源的持倉：不進入未實現、不進入覆蓋率分子（不當成 0）
            if _entry > 0 and _now:
                _sign = -1.0 if h.get("side") == "short" else 1.0
                _unrealized_sum += _sign * (float(_now) - _entry) / _entry * 100
                _unrealized_pnl += _sign * (float(_now) - _entry) * _lots * 1000
                _open_capital += _entry * _lots * 1000
                _open_count += 1
                _src_counts[_src] += 1

    _coverage = (_open_count / len(_open)) if _open else 1.0
    if _open and _coverage < 0.8:
        _msg = (f"報價覆蓋率不足：{_open_count}/{len(_open)} 檔有價格（即時＋收盤備援後仍不足，"
                f"{_coverage:.0%}），不寫入快照（避免把缺報價當 0）")
        print(f"[持倉市值快照] {_msg}")
        _log_stage_run(sb, "portfolio_value_snapshot", run_date, len(_open), _open_count,
                       "skipped_incomplete", _msg)
        return

    _fallback_used = _src_counts["close"] + _src_counts["live_cache"] + _src_counts["close_prev"]
    _calc_method = "v2+fallback" if _fallback_used else "v2"
    _src_txt = (f"價格來源：即時 {_src_counts['live']}／當日收盤 {_src_counts['close']}／"
                f"即時快取 {_src_counts['live_cache']}／上一交易日收盤 {_src_counts['close_prev']}")
    if _prev_dates:
        _src_txt += f"（上一交易日收盤最舊 {min(_prev_dates)}）"

    _total_equity = _cum_realized + _unrealized_sum
    _total_pnl = _cum_realized_pnl + _unrealized_pnl
    try:
        sb.table("portfolio_value_snapshot").upsert({
            "snapshot_date": snap_date,
            "cumulative_realized_roi_pct": round(_cum_realized, 2),
            "unrealized_roi_pct": round(_unrealized_sum, 2),
            "total_equity_pct": round(_total_equity, 2),
            "open_position_count": _open_count,
            "cumulative_realized_pnl": round(_cum_realized_pnl, 0),
            "unrealized_pnl": round(_unrealized_pnl, 0),
            "total_pnl": round(_total_pnl, 0),
            "open_capital": round(_open_capital, 0),
            "quote_coverage": round(_coverage, 3),
            "calc_method": _calc_method,
        }, on_conflict="snapshot_date").execute()
        print(f"[持倉市值快照] {snap_date}({snap_why}) 已記錄：累計損益 NT${_total_pnl:,.0f}"
              f"（已實現 {_cum_realized_pnl:,.0f} + 未實現 {_unrealized_pnl:,.0f}）；"
              f"報酬率加總 {_total_equity:.2f}%；{_open_count}/{len(_open)}檔持倉有價格；{_src_txt}")
        _log_stage_run(
            sb, "portfolio_value_snapshot", run_date, len(_open), _open_count, "normal",
            f"[{snap_date}] 模擬倉累計損益 NT${_total_pnl:,.0f}（已實現 {_cum_realized_pnl:,.0f}"
            f" + 未實現 {_unrealized_pnl:,.0f}，未計手續費/證交稅）｜持倉 {_open_count}/{len(_open)} 檔有價格"
            f"｜{_src_txt}"
            f"｜各筆報酬率%加總 {_total_equity:+.1f}%（只是各筆%數相加，不是帳戶淨值）")
    except Exception as e:
        print(f"[持倉市值快照] 寫入失敗：{type(e).__name__}: {e}")


def stage_disposal_watch(sb):
    """
    【R79新增】處置股/注意股預警 + 自結財報/重大訊息掃描——兩個都已驗證過
    的官方端點，每個交易日執行一次，比對「值得盯」的股票清單(重用R73那個
    _get_tracked_symbols_for_broker的邏輯範圍：系統模擬倉+常態持倉/雷達+
    最近60天加入過雷達的)，有命中就推播Telegram。

    處置股風險意義重大——流動性驟降，對已持倉部位是實質風險，這是舊有
    calc_disposal_risk_proxy()簡化版代理指標一直沒有的「真正對照官方公告」
    這一塊，現在補上。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")

    # 重用R73已經寫好的追蹤清單邏輯（系統模擬倉+常態持倉/雷達+最近60天）
    symbols = set()
    try:
        rows = (sb.table("system_portfolio").select("symbol")
                .in_("status", ["holding", "pending"]).execute().data or [])
        symbols.update(_clean_symbol(r.get("symbol")) for r in rows if r.get("symbol"))
    except Exception as e:
        print(f"[處置/注意股] 讀取system_portfolio失敗：{e}")
    try:
        res = sb.table("user_state").select("state_value").eq("state_key", "commander_main").limit(1).execute()
        if res.data:
            state = res.data[0].get("state_value", {}) or {}
            symbols.update(_clean_symbol(k) for k in (state.get("portfolio") or {}).keys())
            symbols.update(_clean_symbol(k) for k in (state.get("pinned_stocks") or {}).keys())
    except Exception as e:
        print(f"[處置/注意股] 讀取user_state失敗：{e}")
    try:
        _cutoff = (datetime.now(TAIPEI_TZ) - timedelta(days=60)).strftime('%Y-%m-%d')
        rows2 = (sb.table("watchlist_entry_log").select("symbol,entry_date")
                .gte("entry_date", _cutoff).execute().data or [])
        symbols.update(_clean_symbol(r.get("symbol")) for r in rows2 if r.get("symbol"))
    except Exception as e:
        print(f"[處置/注意股] 讀取watchlist_entry_log失敗：{e}")

    if not symbols:
        print("[處置/注意股] 目前沒有任何追蹤股票，跳過本次掃描。")
        return

    # 抓三份官方清單（一次抓，逐檔比對，不用每檔各打一次API）
    attention_list = fetch_twse_attention_stocks()
    disposal_twse = fetch_twse_disposal_stocks()
    disposal_tpex = fetch_tpex_disposal_stocks()

    _alerts = []
    for code in symbols:
        status = check_disposal_attention_status(code, attention_list, disposal_twse, disposal_tpex)
        if status['attention'] or status['disposal']:
            _alerts.append(f"{code}：{status['detail']}")

    if _alerts:
        notify_telegram(f"🚨 [{run_date}] 處置股/注意股警示（{len(_alerts)}檔）：\n"
                        + "\n".join(_alerts))
        print(f"[處置/注意股] 發現 {len(_alerts)} 檔警示，已推播")
    else:
        print(f"[處置/注意股] 掃描 {len(symbols)} 檔，無警示")

    # 【R79新增】自結財報/重大訊息掃描——同一個排程順便做，不用另外開一個
    # 排程時段。只挑「自結」相關的重大訊息，避免每天推播一堆改名/法說會
    # 之類的噪音。
    announcements = fetch_twse_material_announcements()
    if announcements:
        _self_compiled = filter_self_compiled_announcements(announcements, tracked_symbols=symbols)
        if _self_compiled:
            _msgs = [f"{a.get('公司代號','')} {a.get('公司名稱','')}：{a.get('主旨','')}"
                    for a in _self_compiled]
            notify_telegram(f"📋 [{run_date}] 自結財報公告（{len(_msgs)}則）：\n" + "\n".join(_msgs))
            print(f"[重大訊息] 發現 {len(_msgs)} 則自結財報公告，已推播")
        else:
            print("[重大訊息] 今日無你追蹤股票的自結財報公告")
    else:
        print("[重大訊息] TWSE重大訊息端點連線失敗，本次跳過")

    try:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "disposal_watch", "picked_count": len(symbols),
            "executed_count": len(_alerts), "gate_status": "normal",
            "note": f"處置/注意警示{len(_alerts)}檔",
        }).execute()
    except Exception as e:
        print(f"[處置/注意股] 寫入log失敗：{e}")


def stage_threshold_calibration(sb):
    """
    【R87新增】命中率自動化驗證——門檻敏感度掃描。

    範圍聲明(誠實標註)：這不是把「查1~查12完整濾網回測」整套自動化，那套
    邏輯深度依賴warroom_v160.py其他函式，要整套搬進共用模組是一次大重構，
    這裡先聚焦在總指揮官具體點名的「爆量比門檻」跟「六日累計漲跌門檻」
    這兩個獨立驗證，完整12濾網自動化列為之後的延伸項目。

    每月第一個週日執行一次(不用太頻繁，市場結構不會一個月內劇烈改變)，
    對系統模擬倉+常態持倉/雷達的股票池，跑兩組門檻敏感度掃描，結果存進
    Supabase，網頁版有對應面板可以看敏感度曲線，決定要不要調整程式碼裡
    寫死的門檻——排程只負責產生數據，不自動修改任何程式碼裡的門檻常數，
    這個決定必須由人親自看過數據後做，不能讓系統自己改自己的判斷邏輯。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    # 【R97】改用共用的 get_backtest_symbol_pool()，順便過濾掉已下市/代碼
    # 變更的殘留代號，不要浪費API額度、也不要讓log被一堆「possibly delisted」
    # 訊息洗版。stale清單只印出來提醒，不自動動使用者的持倉/雷達資料。
    symbols, _stale = get_backtest_symbol_pool(sb, limit=60)
    if not symbols:
        print("[門檻校準] 目前沒有任何追蹤股票，跳過本次掃描。")
        # 【R98續125新增】即使沒有股票池可跑，也要留下「這次有被觸發過」
        # 的紀錄——否則監控查不到執行紀錄，會誤判成排程漏跑。
        try:
            sb.table("system_run_log").insert({
                "run_date": run_date, "stage": "threshold_calibration",
                "picked_count": 0, "executed_count": 0, "gate_status": "normal",
                "note": "目前沒有任何追蹤股票，本次跳過掃描。",
            }).execute()
        except Exception as e:
            print(f"[門檻校準] 寫入system_run_log失敗：{e}")
        return

    print(f"[門檻校準] 對 {len(symbols)} 檔股票跑爆量比敏感度掃描...")
    vol_result = scan_volume_ratio_sensitivity(symbols)
    print(f"[門檻校準] 對 {len(symbols)} 檔股票跑六日累計漲跌敏感度掃描...")
    gain_result = scan_six_day_gain_sensitivity(symbols)

    rows_to_save = []
    for threshold, stats in vol_result.items():
        rows_to_save.append({
            "run_date": run_date, "threshold_type": "vol_ratio", "threshold_value": threshold,
            "sample_count": stats['sample'], "win_rate": stats['win_rate'], "avg_return": stats['avg_ret'],
        })
    for threshold, stats in gain_result.items():
        rows_to_save.append({
            "run_date": run_date, "threshold_type": "six_day_gain", "threshold_value": threshold,
            "sample_count": stats['sample'], "win_rate": stats['win_rate'], "avg_return": stats['avg_ret'],
        })
    # 【R98續125新增，總指揮官反映排程健康監控誤判這支「從未執行過」】
    # 這支函式原本完全沒有寫system_run_log；而且這支每月只跑一次，
    # 健康監控的24小時查詢視窗本來就看不到上個月的紀錄——這裡先把
    # 「有沒有寫log」這個根因修掉，視窗長度的問題另外在監控腳本那邊
    # 一併修正(見schedule_health_monitor.yml的改動)。
    _run_log_status = "normal"
    try:
        sb.table("threshold_calibration_results").insert(rows_to_save).execute()
        print(f"[門檻校準] 已存入 {len(rows_to_save)} 筆敏感度數據")
        notify_telegram(f"🎯 [{run_date}] 門檻敏感度掃描完成，結果已存入系統，"
                        f"去網頁版「🎯門檻校準結果」面板查看敏感度曲線、決定要不要調整程式碼裡的門檻。")
    except Exception as e:
        print(f"[門檻校準] 寫入失敗：{e}")
        notify_telegram(f"⚠️ [{run_date}] 門檻敏感度掃描結果寫入失敗：{e}"
                        f"（可能是尚未執行supabase_migration_r87_threshold_calibration.sql建表）")
        _run_log_status = "error"

    try:
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "threshold_calibration",
            "picked_count": len(symbols), "executed_count": len(rows_to_save),
            "gate_status": _run_log_status,
            "note": f"對{len(symbols)}檔股票跑爆量比+六日累計漲跌敏感度掃描，共{len(rows_to_save)}筆結果。",
        }).execute()
    except Exception as e:
        print(f"[門檻校準] 寫入system_run_log失敗（不影響校準本身，只是監控會誤判漏跑）：{e}")


def stage_filter_backtest(sb):
    """
    【R95續新增】查1~14 + 情報雷達 每週自動回測校準——這是R87
    stage_threshold_calibration docstring裡明講的「之後的延伸項目」，
    當時卡在_filter_backtest_one_stock/run_filter_backtest深度依賴
    warroom_v160.py的其他函式，這輪查1~14重構把整套邏輯搬進warroom_core.py
    之後，技術障礙已經排除，才真正做得到。

    【總指揮官確認過的設計】
    - 每週一次（不需要跟門檻校準一樣拉長到每月，但也不用像盤中排程那樣
      每天跑——濾網的統計特性不會一週內劇烈改變，跑太頻繁只是浪費API額度）。
    - 股票池：系統模擬倉 + 常態持倉/雷達清單，跟stage_threshold_calibration
      同一套抓法，不另外發明一套。
    - 回測窗固定「近2年」——因為years參數是每次執行時才用datetime.now(TAIPEI_TZ)
      往回算，同一個years=2每週跑一次，效果就是每週自動往前滾動2年，
      不需要額外的「上次跑到哪」狀態，天生就是滾動視窗。
    - 情報雷達類條件納入，來源自動從intel_performance現有紀錄裡抓，
      不用像網頁版UI一樣讓使用者手動選——排程沒有使用者互動，全部來源
      跟黃金交叉都測。
    - 只寫資料庫，不自動修改任何門檻/濾網常數——跟門檻校準同一個原則，
      要不要調整查1~14的判斷邏輯，必須由人看過數據後自己決定。
    - Telegram推播：樣本數<10筆的濾網標成「樣本不足暫不判讀」，不列出
      看起來有意義、但統計上不可信的勝率數字（總指揮官確認的門檻）。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    # 【2026-10-13 防重複】同一天只跑一次。2026-10-11 週日 20:03 與 20:05 UTC 各跑一次，
    # 兩則內容相同的 Telegram 都送出（原生 cron 延遲＋看門狗同時補跑）。
    # 作法：先插入一筆 filter_backtest_claim 認領列，再查今天所有認領列，只有 id 最小的那一筆能繼續；
    # 若今天已有成功完成紀錄（filter_backtest）也直接略過。要強制重跑：刪除今天的 claim／完成列。
    try:
        _done = (sb.table("system_run_log").select("id").eq("run_date", run_date)
                 .eq("stage", "filter_backtest").limit(1).execute().data) or []
        if _done:
            print(f"[濾網回測校準] 今天({run_date})已有完成紀錄，本次略過（防重複推播）。")
            return
        _my = sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "filter_backtest_claim", "gate_status": "claimed",
            "note": "濾網回測認領（防重複用）",
        }).execute().data or []
        _my_id = _my[0]["id"] if _my else None
        _claims = (sb.table("system_run_log").select("id").eq("run_date", run_date)
                   .eq("stage", "filter_backtest_claim").order("id").execute().data) or []
        if _my_id is not None and _claims and _claims[0]["id"] != _my_id:
            print(f"[濾網回測校準] 今天({run_date})已有其他認領者先跑，本次略過（防重複推播）。")
            return
    except Exception as _ce:  # noqa: BLE001
        print(f"[濾網回測校準] 防重複檢查失敗，照常執行（寧可重複也不漏跑）：{_ce}")
    # 【R97】改用共用的 get_backtest_symbol_pool()——見該函式docstring，
    # 這裡原本跟stage_threshold_calibration各自複製一份一樣的抓法，現在
    # 合併成一份，並且順便過濾掉已下市/代碼變更的殘留代號（總指揮官手動
    # 測試時log裡那批"$5347.TW: possibly delisted"就是這批殘留代號造成的）。
    symbols, _stale = get_backtest_symbol_pool(sb, limit=60)

    # 技術面查1~14（不含13以上的情報類，那組另外處理）——engine實際支援
    # 查1/2/3/4/5/6/8/9/10/12（查7未定義、查13+是情報類、查11是簡化版）。
    TECH_CMDS = [
        # 【R98續113修復，情報雷達命令格式排查時順帶發現的第二個匹配bug】
        # 這裡原本查3寫的是「價值分數優化股」，但commands_list（隔夜掃描，
        # 本檔案上面2596行）跟dashangdao.py主畫面的查3指令名稱其實是
        # 「價值投資與循環」——兩邊從一開始命名就不一致，導致查3的歷史
        # 命中率也是永遠對不上、固定顯示「尚無回測資料」，性質跟情報雷達
        # 那個bug完全一樣（字串比對不一致），只是這個沒有被總指揮官注意到。
        # 改成跟其餘位置一致的「價值投資與循環」。
        "查1.主升段突擊", "查2.魚頭慢伏支撐", "查3.價值投資與循環",
        "查4.投信作帳集團股", "查5.籌碼外資霸王色", "查6.營收雙增",
        "查8.昨日強勢動能延續", "查9.均線糾結爆量突破", "查10.籌碼沉澱量縮潛伏",
        "查11.高殖利率(≥4.5%)", "查12.K線型態尋寶型",
        # 【2026-10-16】隨機基準：同一批股票、每個交易日都算，網頁用來顯示「查X 勝率比隨機多幾個百分點」
        _wc_baseline_cmd(),
    ]
    K_PATTERNS = ["長紅", "紅三兵", "長黑", "黑三兵"]

    all_rows = []
    tech_sample_count = 0
    tech_probe_note = None
    # 【R98續125新增，總指揮官反映排程健康監控誤判這支「從未執行過」】
    # 這支函式原本完全沒有寫system_run_log，而且有好幾個中途return，
    # 用一個小helper統一處理，不用在每個return前面各自複製一段insert
    # 邏輯，也不會漏掉某個出口忘記寫。
    def _log_run(picked, executed, status, note):
        try:
            sb.table("system_run_log").insert({
                "run_date": run_date, "stage": "filter_backtest",
                "picked_count": picked, "executed_count": executed,
                "gate_status": status, "note": note[:500],
            }).execute()
        except Exception as _le:
            print(f"[濾網回測校準] 寫入system_run_log失敗（不影響回測本身，只是監控會誤判漏跑）：{_le}")

    if symbols:
        print(f"[濾網回測校準] 對 {len(symbols)} 檔股票跑查1~14技術面回測（近2年）...")
        try:
            fb_rows, _ = run_filter_backtest(
                symbols, 2, TECH_CMDS, K_PATTERNS, True,
                token="",           # 【R95】_finmind_get內部自行輪替憑證，這裡傳什麼都不影響行為
                dividend_db=None,   # 排程沒有網頁版的DIVIDEND_DB，查11樣本會變少但不會出錯
            )
            all_rows.extend(fb_rows)
            tech_sample_count = len(fb_rows)
        except Exception as e:
            print(f"[濾網回測校準] 技術面回測執行失敗：{e}")

        # 【R95續4新增】60檔近2年查1~14統計上幾乎不可能0筆訊號，加一個輕量
        # 探測(試抓2330)區分「yfinance整個連不通」跟「這週真的沒訊號」兩種情況。
        if tech_sample_count == 0:
            try:
                import yfinance as yf
                _probe = yf.Ticker("2330.TW").history(period="5d", timeout=10, auto_adjust=False)  # 連線探測：僅確認 yfinance 可連，未還原看盤價
                if _probe is None or _probe.empty:
                    tech_probe_note = ("技術面回測0筆樣本，且探測抓2330近5天股價也是空的——"
                                       "很可能是yfinance在這個執行環境被Yahoo擋掉(GitHub Actions"
                                       "雲端IP常見問題)，不是這週剛好沒訊號，建議去GitHub Actions "
                                       "log確認實際錯誤訊息。")
                else:
                    tech_probe_note = ("技術面回測0筆樣本，但探測抓2330近5天股價正常——"
                                       "yfinance本身連得通，這次真的是查1~14在這批股票近2年內"
                                       "都沒有觸發，不是連線問題。")
                    # 【R95續5】yfinance整體連得通不代表每檔都抓得到，
                    # 單獨對這批symbols跑一次，區分「股票池抓不到」跟
                    # 「資料都在、條件真的沒觸發」兩種情況。
                    try:
                        _avail = probe_price_data_availability(symbols, years=2)
                        tech_probe_note += (f" 進一步分解：{len(symbols)}檔股票池中，"
                                            f"{_avail['usable']}檔有堪用的近2年價格資料、"
                                            f"{_avail['empty_or_short']}檔抓不到或資料不足"
                                            f"(未達40筆交易日)。")
                    except Exception as _ae:
                        print(f"[濾網回測校準] 股票池資料可用性分解探測失敗：{_ae}")
            except Exception as _pe:
                tech_probe_note = f"技術面回測0筆樣本，且探測抓2330股價也失敗（{_pe}）——很可能是yfinance連線問題。"
            print(f"[濾網回測校準] {tech_probe_note}")
    else:
        print("[濾網回測校準] 目前沒有任何追蹤股票，跳過技術面回測部分。")

    # 情報雷達——來源自動從現有紀錄抓，排程無使用者互動可選
    # 【R98續125新增防呆】intel_rows/intel_sources先給預設空值——如果
    # 下面try區塊第一行(查Supabase)就失敗，這兩個變數不會被賦值，後面
    # 新加的_log_run()那行會用到intel_sources，沒有這個預設值會直接
    # NameError，把原本只是「這次情報雷達沒查到」的小狀況，變成整支
    # 函式最後都執行不完的大問題。
    intel_rows, intel_sources = [], []
    try:
        intel_rows = sb.table("intel_performance").select("*").execute().data or []
        intel_sources = sorted({r.get('source', '未知') for r in intel_rows if r.get('source')})
        if intel_rows:
            intel_cmds = [f"情報雷達：{s}" for s in intel_sources] + ["🏆 情報黃金交叉（多個情報來源同時指向）"]
            print(f"[濾網回測校準] 對 {len(intel_sources)} 個情報來源跑情報雷達/黃金交叉回測...")
            all_rows.extend(run_intel_radar_backtest(intel_rows, intel_cmds))
        else:
            print("[濾網回測校準] intel_performance目前沒有紀錄，跳過情報雷達部分。")
    except Exception as e:
        print(f"[濾網回測校準] 情報雷達回測執行失敗：{e}")

    if not all_rows:
        # 【R95續4】完全沒樣本，但診斷探測判斷出「疑似yfinance被擋」時，
        # 這資訊也值得推播，不用等到查log才知道連線層級的問題。
        print("[濾網回測校準] 本次沒有產出任何有效樣本，不寫入資料庫。")
        if tech_probe_note:
            notify_telegram(f"⚠️ [{run_date}] 濾網回測校準本次完全沒有產出樣本。🔎 {tech_probe_note}")
        _log_run(len(symbols), 0, "error" if tech_probe_note else "normal",
                 tech_probe_note or "本次完全沒有產出任何有效樣本，股票池可能剛好都沒觸發任何條件。")
        return

    summary = summarize_filter_backtest(all_rows)
    if summary.empty:
        print("[濾網回測校準] 彙總結果為空，不寫入資料庫、不推播。")
        _log_run(len(symbols), len(all_rows), "error", "彙總結果為空，可能是summarize_filter_backtest內部異常。")
        return

    rows_to_save = [{
        # 【R98續124修復，總指揮官指示3日改5日】summarize_filter_backtest()
        # 輸出欄位已經改成'5日勝率%'/'5日平均報酬%'(見該函式docstring)，
        # 這裡跟著改讀取的key，DB欄位名稱win_rate_3d/avg_return_3d保留
        # 不變(內容語意現在是5日，不是3日)。
        "run_date": run_date, "filter_name": r["濾網條件"], "sample_count": int(r["樣本數"]),
        "win_rate_3d": r["5日勝率%"], "avg_return_3d": r["5日平均報酬%"], "avg_return_10d": r["10日平均報酬%"],
        # 【2026-10-15】另外存 10 日／20 日勝率（母數＝該天期有資料的筆數；欄位需先執行 supabase_migration_filter_bt_10d_20d.sql）
        "win_rate_10d": r.get("10日勝率%"), "sample_count_10d": int(r.get("10日樣本數") or 0),
        "win_rate_20d": r.get("20日勝率%"), "avg_return_20d": r.get("20日平均報酬%"),
        "sample_count_20d": int(r.get("20日樣本數") or 0),
        "horizon_days": 5, "horizon_basis": "code",   # 【2026-10-13】明確標示欄位內容是 5 日語意；舊列為 NULL（語意未驗證），畫面不使用
    } for _, r in summary.iterrows()]

    try:
        sb.table("filter_backtest_weekly_results").insert(rows_to_save).execute()
        print(f"[濾網回測校準] 已存入 {len(rows_to_save)} 筆濾網回測結果")
    except Exception as e:
        print(f"[濾網回測校準] 寫入失敗：{e}")
        notify_telegram(f"⚠️ [{run_date}] 濾網回測校準結果寫入失敗：{e}"
                        f"（可能是尚未執行supabase_migration_r95_filter_backtest.sql建表）")
        _log_run(len(symbols), len(all_rows), "error", f"寫入filter_backtest_weekly_results失敗：{e}")
        return

    # Telegram摘要：樣本數<10筆的一律標「樣本不足暫不判讀」，不列出看起來
    # 有意義、但統計上不可信的勝率數字（總指揮官確認的門檻，跟R44風報比
    # 面板的<10-sample gating同一個標準，全案一致不各自發明門檻）。
    MIN_SAMPLE = 10
    confident = [r for _, r in summary.iterrows() if r["樣本數"] >= MIN_SAMPLE]
    thin = [r for _, r in summary.iterrows() if r["樣本數"] < MIN_SAMPLE]
    confident_sorted = sorted(confident, key=lambda r: r["5日勝率%"] if r["5日勝率%"] is not None else -1, reverse=True)

    def _fname(x):
        # 來源欄為「其他」時對使用者顯示成「來源未標明」（資料庫原值不變）
        return str(x).replace("情報雷達：其他", "情報雷達：來源未標明")
    # 【2026-10-13】對照基準：全部濾網訊號樣本合併的平均 5 日勝率（不分濾網）。
    # 單一濾網勝率要跟這個值比，高於才有參考意義；差距小於幾個百分點視為與平均無異。
    _rets = [r.get("future_5d_ret") for r in all_rows if r.get("future_5d_ret") is not None]
    _rets = [float(x) for x in _rets if x == x]
    _base_win = round(100.0 * sum(1 for x in _rets if x > 0) / len(_rets), 1) if _rets else None
    msg_lines = [f"📊 [{run_date}] 濾網回測校準完成（近2年滾動窗，{len(symbols)}檔股票+{len(all_rows)}筆訊號樣本，"
                f"命中後5／10／20個交易日的前瞻報酬；排名以5日勝率為準）"]

    def _h_txt(r):
        # 5日勝率/樣本，另列 10日、20日勝率（該天期樣本 <10 筆或沒有資料時標「—」，不填 0）
        def _one(lbl, w, n):
            return f"{lbl}{w:.0f}%" if (w is not None and w == w and (n or 0) >= 10) else f"{lbl}—"
        return (f"{_fname(r['濾網條件'])}(5日{r['5日勝率%']:.0f}%/{r['樣本數']}筆；"
                f"{_one('10日', r.get('10日勝率%'), r.get('10日樣本數'))}、{_one('20日', r.get('20日勝率%'), r.get('20日樣本數'))})")
    if tech_probe_note:
        msg_lines.append(f"🔎 {tech_probe_note}")
    if confident_sorted:
        top3 = confident_sorted[:3]
        bot3 = confident_sorted[-3:] if len(confident_sorted) > 3 else []
        msg_lines.append("🏆 本週表現最好：" + "、".join(_h_txt(r) for r in top3))
        if bot3:
            msg_lines.append("🔻 本週表現最差：" + "、".join(_h_txt(r) for r in bot3))
    if thin:
        msg_lines.append(f"⚠️ 樣本不足暫不判讀（<{MIN_SAMPLE}筆）：" + "、".join(
            f"{_fname(r['濾網條件'])}({r['樣本數']}筆)" for r in thin))
    if _base_win is not None:
        msg_lines.append(f"對照基準：全部 {len(_rets)} 筆樣本平均 5 日勝率 {_base_win}%（單一濾網需明顯高於此值才有參考意義）。")
    msg_lines.append("完整結果見網站「歷史命中率」區。勝率接近五成（45%～55%）的濾網，不視為有效訊號。")
    notify_telegram("\n".join(msg_lines))
    _log_run(len(symbols), len(rows_to_save), "normal",
             f"對{len(symbols)}檔股票+{len(intel_sources)}個情報來源跑完整回測，"
             f"存入{len(rows_to_save)}筆濾網結果。")


SCHEDULER_VERSION = "作戰室 排程 v1.0 (2026-08-07 R95續29：自建5分K加上回溯驗證，每次執行自動交叉比對前一交易日)"


def stage_big_holder(sb):
    """
    【R70新增】千張大戶自動化——這是這輪最重要的更正。

    R69當時查證TDCC的opendata端點時，測試的是smart.tdcc.com.tw這個子網域，
    被robots.txt擋下來，因此判定只能走CSV人工上傳。後來重新查證才發現：
    官方文件跟社群實際長期使用的網址其實是opendata.tdcc.com.tw（不是
    smart.tdcc.com.tw，是不同子網域），這個網域根本沒有robots.txt檔案，
    而且有真實的VBA/Excel自動化案例長期穩定使用同一個URL。R69的CSV上傳
    結論是建立在測錯網域的前提上——這裡更正：千張大戶現在由排程自動抓取，
    每週六早上TDCC更新資料後執行一次，不用再靠總指揮官手動下載上傳CSV。

    网頁版的CSV上傳UI(sb_log_big_holder_weekly那個入口)繼續保留當備援——
    如果哪天TDCC官方網址又改版把這個路徑也擋掉了，還有手動路徑可以撐著，
    不會整個功能斷炊。
    """
    run_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    raw = fetch_tdcc_holding_csv_direct()
    if raw is None:
        notify_telegram(f"⚠️ [{run_date}] 千張大戶排程：TDCC連線失敗，這週跳過，"
                        f"下週六會再試一次。（也可以去網頁版側欄手動上傳CSV補這一週）")
        try:
            sb.table("system_run_log").insert({
                "run_date": run_date, "stage": "big_holder", "picked_count": 0,
                "executed_count": 0, "gate_status": "error", "note": "TDCC連線失敗",
            }).execute()
        except Exception as e:
            print(f"[千張大戶] 寫入log失敗：{e}")
        return

    df = parse_tdcc_holding_csv(raw)
    if df is None or df.empty:
        notify_telegram(f"⚠️ [{run_date}] 千張大戶排程：抓到回應但解析失敗"
                        f"（可能是TDCC改版了CSV格式），需要人工檢查。")
        return

    ratios = compute_big_holder_ratios(df)
    if not ratios:
        notify_telegram(f"⚠️ [{run_date}] 千張大戶排程：解析成功但算不出任何股票的比例，需要人工檢查。")
        return
    # 【R90新增】散戶（十張以下）比例——同一份df本來就含全級距明細，不用
    # 多打任何API，順手算出第二個指標一起存。
    small_ratios = compute_small_holder_ratios(df)

    try:
        rows = [{'symbol': s, 'week_date': run_date, 'ratio_pct': r,
                'small_holder_pct': small_ratios.get(s)} for s, r in ratios.items()]
        # 全市場一次可能上千檔，分批寫入避免單次payload過大
        _batch = 500
        _written = 0
        for i in range(0, len(rows), _batch):
            sb.table("big_holder_weekly").upsert(
                rows[i:i + _batch], on_conflict="symbol,week_date").execute()
            _written += len(rows[i:i + _batch])
        print(f"[千張大戶] 成功寫入 {_written} 檔股票的當週比例")
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": "big_holder", "picked_count": _written,
            "executed_count": _written, "gate_status": "normal",
            "note": f"TDCC自動抓取成功，{_written}檔",
        }).execute()
        # 只在異常時推播，正常完成不用每週打擾——這是排程一貫的設計原則
    except Exception as e:
        notify_telegram(f"⚠️ [{run_date}] 千張大戶排程：資料算好了但寫入Supabase失敗：{e}")


# ------------------------------------------------------------------------------
def main():
    print(f"🏷️ {SCHEDULER_VERSION}")
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", required=True,
                        choices=["focus_list_build", "focus_track", "provisional_eval", "conflict_bt", "c8_card_split", "c8_mkt_bt", "c8_intraday_mkt", "cmd_playbook_bt", "hot_zone_bt", "wave_screen_5y", "counter_replay", "c6_track", "chuan_stop_bt", "short_open_card", "tail_prep", "tp_snap", "intraday_timing_bt", "intraday_combo_bt", "focus_tail_check", "mdj_archive", "close_backfill", "tpex_close_sync", "snapshot_hist_fetch", "inst_hist_fetch", "overnight_bt", "dt_broker_backfill", "price_verify", "broker_event_backfill", "card3_accept", "fm_cache_fill", "intraday_hist_backfill", "intraday_hist_analyze", "signal", "overnight_scan", "gate", "morning_exit", "time_stop_check",
                                "nightly_analysis_report", "tail_entry", "health",
                                "big_holder", "broker_flows", "broker_backfill", "broker_style", "disposal_watch", "threshold_calibration",
                                "filter_backtest", "intraday_kbar", "intraday_snap", "diag_kbars_compare", "score_ab_compare",
                                "build_intraday_pool", "intraday_execute", "intraday_force_exit",
                                "smart_money_scan", "route2_confirm_scan",
                                "backfill_shares_outstanding", "cleanup_test_residue",
                                "data_health_check", "db_maintenance", "strategy_monitor",
                                "premarket_brief", "premarket_supplement", "news_collect", "ai_key_probe", "etf_issuer_scan", "etf_issuer_probe", "etf_twse_scan", "factor_card_shadow", "mops_gap_measure", "tg_replay",
                                # 【R98新增，總指揮官方案二拍板】
                                "bt_nightly", "diag_signal_parallel", "bundle_evening", "bundle_late",
                                "overnight_flip_dealer_stats", "financial_health_scan",
                                "data_source_health_report",
                                # 【R98續20新增】
                                "mops_financial_scan",
                                # 【R98續110新增，深層系統檢視P2-2】
                                "portfolio_value_snapshot",
                                # 【R98續25新增，臨時診斷用】
                                "diag_mis_live",
                                "diag_shioaji_live",
                                "key_usage_monitor",
                                "diag_p0_signal_live",
                                "diag_balance_sheet_live",
                                "diag_historical_query_test",
                                "diag_finmind_balance_sheet_fields",
                                "mops_balance_sheet_backfill",
                                "mops_income_statement_backfill",
                                "diag_bs_backfill_symbol",
                                "diag_custom_quote_check",
                                "diag_gate1_endtoend_test",
                                "diag_nvidia_nim_test", "diag_healthchecks_config",
                                "fix_healthchecks_schedule", "setup_cloudflare_worker", "deploy_cloudflare_worker", "setup_tg_webhook",
                                # 【R98續129新增，總指揮官指示：族群輪動熱力圖排程化】
                                "industry_rotation_scan",
                                # 【R98續R6新增，總指揮官指示：龍頭修法b+c，每日算全產業龍頭對照】
                                "compute_industry_leaders",
                                # 【R99新增】ETF月配規劃分頁：每日同步ETF清單/配息事件/現價
                                "etf_dividend_sync",
                                # 【2026-10-10】ETF 54C 占比台帳：偵測新配息、沿用、待確認提醒（bundle_evening 內執行）
                                "etf_composition",
                                # 【P5 資料｜2026-10-12】ETF 日收盤價同步（bundle_evening 內執行）
                                "etf_price_sync",
                                # 【2026-10-16】查11 近5年填息回測（bundle_evening 內執行）
                                "ex_div_fill_sync",
                                # 【P5 資料｜2026-10-12】配息一次回補（只手動觸發）
                                "etf_dividend_backfill",
                                # 【2026-10-12】FinMind 官方用量探測（bundle_evening 結尾、bundle_late）
                                "finmind_quota_probe",
                                # 【2026-10-19】收盤後存加權指數收盤值（網頁 HUD 用）
                                "taiex_close_sync",
                                # 【2026-10-12】P5 實資料診斷（只手動，DIAG_SYMBOL=股票,債券）
                                "diag_p5_real",
                                # 【2026-10-13】ETF 價格跳動查證盤點（只手動，只印數量）
                                "etf_price_qc_scan", "etf_gap_probe",
                                # 【2026-10-12】MIS 停用後即時報價（永豐金＋t00）實測（只手動）
                                "diag_live_quotes", "diag_tpex_broker", "diag_openapi_catalog", "inst_history_backfill", "official_open_data_sync", "market_derivs_sync", "ex_div_runup_backtest", "trust_window_backtest", "sitca_probe", "sitca_holdings_sync", "mdj_trust_sync", "trust_hold_backtest", "gate1_backtest", "cmd_deep_backtest", "gate23_backtest", "trust_est_validate", "trust_est_sync", "c8_short_backtest", "intraday_research", "diag_finmind_market", "diag_issuer_lists", "b4_macd_backfill", "tpex_broker_sync",
                                # 【R98續130新增，總指揮官指示：隔日沖策略回測驗證】
                                "diag_backtest_overnight_flip",
                                # 【R98續132新增，總指揮官指示：隔日沖策略路線A進場篩選】
                                "overnight_flip_scan",
                                # 【R98續135新增，總指揮官指示：隔日沖策略路線A出場監控】
                                "overnight_flip_exit_monitor",
                                # 【R98續138新增，總指揮官指示：隔日沖策略階段2盤前試撮監控】
                                "overnight_flip_premarket_monitor"])
    parser.add_argument("--mops_year_roc", type=int, default=None,
                        help="【選填，只給mops_financial_scan用】指定民國年，"
                             "留空預設抓現在已公告的最新一季")
    parser.add_argument("--mops_season", type=int, default=None,
                        help="【選填，只給mops_financial_scan用】指定季別1-4，"
                             "留空預設抓現在已公告的最新一季")
    args = parser.parse_args()
    sb = get_supabase()
    _TG_SB[0] = sb
    # 【2026-10-17】查11 殖利率下限：老闆在網頁設定後存在 system_config.div_yield_min，排程掃描同步套用
    try:
        _wc.DEFAULT_THRESHOLDS['div_yield_min'] = float(get_config(sb, "div_yield_min", "4.5") or 4.5)
    except Exception:  # noqa: BLE001
        pass
    # 【R98續20臨時新增，診斷用】GitHub Actions的原始log存在讀不到的
    # blob storage，之前diag_fin_fields那次已經證實這個問題——這裡加一層
    # 最外層的例外捕捉，任何stage炸掉都把完整traceback寫進system_config，
    # 用Supabase查得到，不用再另外部署專門的診斷stage。這個mops_
    # financial_scan剛失敗過一次，先靠這個抓出真正原因。
    # 【R98續109新增，深層系統檢視P2-3：排程執行時間監控】原本只知道
    # 「有沒有跑」，不知道「跑多久」——這裡在中央分派點(唯一所有stage
    # 都會經過的地方)加計時，不用個別去改幾十個stage函式。執行完後
    # 用run_date+stage找到這個stage剛才自己insert的那一筆system_run_log，
    # 補上duration_seconds。能提早發現像「overnight_scan從8分鐘變40分鐘」
    # 這類效能劣化，不用等到真的拖到很誇張才被注意到。
    _stage_start_ts = time.time()
    try:
        _dispatch_stage(sb, args)
    except Exception as _e:
        import traceback as _tb
        _err_text = f"{type(_e).__name__}: {_e}\n\n{_tb.format_exc()}"
        print(_err_text)
        try:
            set_config(sb, f"stage_crash_{args.stage}", _err_text[:8000])
        except Exception:
            pass
        raise
    finally:
        _duration = round(time.time() - _stage_start_ts, 1)
        try:
            _today_dur = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
            _recent = (sb.table("system_run_log").select("id")
                      .eq("run_date", _today_dur).eq("stage", args.stage)
                      .order("created_at", desc=True).limit(1).execute())
            if _recent.data:
                sb.table("system_run_log").update(
                    {"duration_seconds": _duration}).eq("id", _recent.data[0]["id"]).execute()
            print(f"[效能監控] stage={args.stage} 總執行時間 {_duration} 秒")
        except Exception as _log_e:
            print(f"[效能監控] 寫入duration_seconds失敗，不影響主流程：{_log_e}")


# 休市日（平日國定假日）直接略過的「盤中/即時行情」類排程：這些排程在休市日只會寫入殘留/重複資料。
# 夜間類（signal/overnight_scan/health 等）針對的是「下一個交易日」，不在此列。
# 【2026-10-05 補】排程稽核(system_run_log 14 個交易日)發現 gate/route2/flip_scan/time_stop/
# key_usage 在 9/25、9/28 休市日仍照跑，一併納入。另外週末也一律略過(原生 cron 延遲到週六凌晨補跑
# 的情況每週都有，週六 tail_entry 還會推播「非交易日」洗版)。
HOLIDAY_SKIP_STAGES = frozenset({
    "intraday_kbar", "intraday_snap", "build_intraday_pool", "intraday_execute", "intraday_force_exit",
    "overnight_flip_premarket_monitor", "overnight_flip_exit_monitor", "tail_entry", "morning_exit",
    "gate", "route2_confirm_scan", "overnight_flip_scan", "time_stop_check", "key_usage_monitor",
    "premarket_brief", "premarket_supplement",   # 【2026-10-07】早盤情報只在交易日早上發
})

# 【2026-10-05 新增，時窗守門】排程稽核證實：GitHub 原生 cron 實測延遲 3~7 小時(準時率 0%)，
# 晚到的那一輪會在收盤後才執行盤中任務——intraday_execute 15:49 進場(84/169 筆當沖是收盤後建的幽靈單)、
# morning_exit 13:56 才出場、gate 14:37 重算閘門。時窗外一律不執行、留 skipped_late 紀錄
# (留紀錄是為了讓 Cloudflare 看門狗知道「已處理」，不再每小時重發)。
# 格式：stage -> (最早, 最晚)，台北時間，僅在交易日生效。
STAGE_TIME_WINDOWS = {
    "gate": ("08:30", "13:30"),
    "build_intraday_pool": ("08:30", "13:30"),
    "route2_confirm_scan": ("08:55", "13:30"),
    "intraday_kbar": ("08:30", "10:00"),
    # 【2026-10-06 修】Worker 在 09:26 派發 pass1（階段內再等到 09:30:30 才查），時窗下限若是 09:30 會在「開跑當下」
    # 就被判太早而略過（10/6 實際發生：09:30 那次漏掉）。下限只需擋掉不合理的早跑，所以放寬到 09:15。
    "intraday_snap": ("09:15", "10:30"),
    "morning_exit": ("09:05", "10:30"),
    "time_stop_check": ("09:05", "13:35"),
    "tail_entry": ("12:50", "13:40"),
    # 【2026-10-07】早盤情報：Worker 05:30 派發（證交所重大訊息檔約 05:24 才產生），06:10 後才到就不發（使用者要求 06:00 前收到）。
    # 08:00 補充：Worker 08:00 派發，09:00 後晚到就略過（已開盤，補充失去意義）。
    "premarket_brief": ("05:15", "06:10"),
    "premarket_supplement": ("07:50", "09:00"),
}

# 這幾支「沒動作就不寫 system_run_log」，看門狗會誤判漏跑而每小時重發，跑完若沒留紀錄就補一筆 no_action。
SILENT_LOG_STAGES = frozenset({"morning_exit", "time_stop_check", "intraday_force_exit", "intraday_execute"})


def _stage_window_check(stage, now=None):
    """回傳 (允許執行?, 原因)。非交易日(週末/休市)對 HOLIDAY_SKIP_STAGES 一律不執行。"""
    now = now or datetime.now(TAIPEI_TZ)
    if stage.startswith("premarket_") and os.environ.get("PREMARKET_DRY", "").strip() in ("1", "true", "yes"):
        return True, ""     # 試跑不受時窗／休市限制（只寫私有表，不發送）
    if stage in HOLIDAY_SKIP_STAGES and not is_trading_day(now.date()):
        return False, ("休市日略過" if is_market_holiday(now) else "週末非交易日略過")
    w = STAGE_TIME_WINDOWS.get(stage)
    if w:
        lo = dt_time(*[int(x) for x in w[0].split(":")])
        hi = dt_time(*[int(x) for x in w[1].split(":")])
        if not (lo <= now.time() <= hi):
            return False, f"超出允許時窗 {w[0]}~{w[1]}（現在 {now.strftime('%H:%M')}），晚到的補跑不執行"
    return True, ""


def _dispatch_stage(sb, args):
    _now_d = datetime.now(TAIPEI_TZ)
    _today_h = _now_d.strftime("%Y-%m-%d")
    _ok, _why = _stage_window_check(args.stage, _now_d)
    if not _ok:
        _gs = "skipped_holiday" if ("休市" in _why or "週末" in _why) else "skipped_late"
        print(f"⏭️ {_today_h} {args.stage}：{_why}")
        _log_stage_run(sb, args.stage, _today_h, 0, 0, _gs, _why)
        return
    # 【選股去重】signal 每晚 22:31(Worker)跑一次，次日 02~04 時原生 cron 又延遲補一次，
    # 兩次不重疊(第二次因第一次已掛 pending 而挑到不同檔)，每天固定多 10 檔、並把掛單 entry_date
    # 推到隔天甚至週六。10 小時內已有 signal 紀錄就不再重跑。
    if args.stage == "signal":
        try:
            _since = (datetime.now(timezone.utc) - timedelta(hours=10)).isoformat()
            _dup = (sb.table("system_run_log").select("id").eq("stage", "signal")
                    .gte("created_at", _since).limit(1).execute().data or [])
        except Exception:
            _dup = []
        if _dup:
            print("⏭️ 10 小時內已有選股紀錄，略過重複選股（避免掛單翻倍）")
            _log_stage_run(sb, "signal", _today_h, 0, 0, "skipped_duplicate", "10小時內已選股，略過重複")
            return
    _t0 = datetime.now(timezone.utc)
    _dispatch_stage_body(sb, args)
    if args.stage in SILENT_LOG_STAGES:
        try:
            _has = (sb.table("system_run_log").select("id").eq("stage", args.stage)
                    .gte("created_at", _t0.isoformat()).limit(1).execute().data or [])
        except Exception:
            _has = [1]
        if not _has:
            _log_stage_run(sb, args.stage, _today_h, 0, 0, "normal", "本次執行完成，沒有需要動作的標的(no_action)")


def _dispatch_stage_body(sb, args):
    if args.stage == "signal":
        stage_signal(sb)
    elif args.stage == "bt_nightly":
        bt_nightly_entry(sb, "backup")   # 【PR-0】直接派發＝備援入口（PR-0 不提供 force 強制重跑）
    elif args.stage == "diag_signal_parallel":
        stage_diag_signal_parallel(sb)
    elif args.stage in BUNDLE_STAGES:
        stage_bundle(sb, args.stage)
    elif args.stage == "overnight_scan":
        stage_overnight_scan(sb)
    elif args.stage == "gate":
        stage_gate(sb)
    elif args.stage == "morning_exit":
        stage_morning_exit(sb)
    elif args.stage == "time_stop_check":
        stage_time_stop_check(sb)
    elif args.stage == "nightly_analysis_report":
        stage_nightly_analysis_report(sb)
    elif args.stage == "tail_entry":
        stage_tail_entry(sb)
    elif args.stage == "health":
        stage_health(sb)
    elif args.stage == "big_holder":
        stage_big_holder(sb)
    elif args.stage == "broker_flows":
        stage_broker_flows(sb)
    elif args.stage == "broker_backfill":
        stage_broker_backfill(sb)
    elif args.stage == "broker_style":
        stage_broker_style(sb)
    elif args.stage == "disposal_watch":
        stage_disposal_watch(sb)
    elif args.stage == "threshold_calibration":
        stage_threshold_calibration(sb)
    elif args.stage == "filter_backtest":
        stage_filter_backtest(sb)
    elif args.stage == "intraday_kbar":
        stage_intraday_kbar(sb)
    elif args.stage == "intraday_snap":
        stage_intraday_snap(sb)
    elif args.stage == "diag_kbars_compare":
        stage_diag_kbars_compare(sb)
    elif args.stage == "score_ab_compare":
        stage_score_ab_compare(sb)
    elif args.stage == "build_intraday_pool":
        stage_build_intraday_pool(sb)
        try:   # 【2026-10-17】候選池建好後接著做盤前主戰清單（獨立 try，失敗不影響候選池）
            stage_focus_list_build(sb)
        except Exception as _fe:  # noqa: BLE001
            print(f"[主戰清單] 略過：{type(_fe).__name__}")
    elif args.stage == "focus_list_build":
        try:   # 【2026-10-19】先結算前幾天的清單（獨立 try，失敗不影響今天的清單）
            stage_focus_track(sb)
        except Exception as _te:  # noqa: BLE001
            print(f"[主戰清單追蹤] 略過：{type(_te).__name__}")
        stage_focus_list_build(sb)
    elif args.stage == "focus_track":
        stage_focus_track(sb)
    elif args.stage == "mdj_archive":
        stage_mdj_archive(sb)
    elif args.stage == "c8_card_split":
        stage_c8_card_split(sb)
    elif args.stage == "conflict_bt":
        stage_conflict_bt(sb)
    elif args.stage == "c8_mkt_bt":
        stage_c8_mkt_bt(sb)
    elif args.stage == "cmd_playbook_bt":
        stage_cmd_playbook_bt(sb)
    elif args.stage == "hot_zone_bt":
        stage_hot_zone_bt(sb)
    elif args.stage == "wave_screen_5y":
        stage_wave_screen_5y(sb)
    elif args.stage == "counter_replay":
        stage_counter_replay(sb)
    elif args.stage == "c6_track":
        stage_c6_track(sb)
    elif args.stage == "chuan_stop_bt":
        stage_chuan_stop_bt(sb)
    elif args.stage == "short_open_card":
        stage_short_open_card(sb)
    elif args.stage == "tail_prep":
        stage_tail_prep(sb)
    elif args.stage == "tp_snap":
        stage_tp_snap(sb)
    elif args.stage == "focus_tail_check":
        stage_focus_tail_check(sb)
    elif args.stage == "intraday_combo_bt":
        stage_intraday_combo_bt(sb)
    elif args.stage == "intraday_timing_bt":
        stage_intraday_timing_bt(sb)
    elif args.stage == "c8_intraday_mkt":
        stage_c8_intraday_mkt(sb)
    elif args.stage == "provisional_eval":
        stage_provisional_eval(sb)
    elif args.stage == "intraday_hist_backfill":
        stage_intraday_hist_backfill(sb)
    elif args.stage == "intraday_hist_analyze":
        stage_intraday_hist_analyze(sb)
    elif args.stage == "fm_cache_fill":
        stage_fm_cache_fill(sb)
    elif args.stage == "dt_broker_backfill":
        stage_dt_broker_backfill(sb)
    elif args.stage == "price_verify":
        stage_price_verify(sb)
    elif args.stage == "broker_event_backfill":
        stage_broker_event_backfill(sb)
    elif args.stage == "card3_accept":
        stage_card3_accept(sb)
    elif args.stage == "overnight_bt":
        stage_overnight_bt(sb)
    elif args.stage == "close_backfill":
        run_close_backfill(sb, "-手動")
    elif args.stage == "tpex_close_sync":
        stage_tpex_close_sync(sb)
    elif args.stage == "snapshot_hist_fetch":
        stage_snapshot_hist_fetch(sb)
    elif args.stage == "inst_hist_fetch":
        stage_inst_hist_fetch(sb)
    elif args.stage == "intraday_execute":
        stage_intraday_execute(sb)
    elif args.stage == "intraday_force_exit":
        stage_intraday_force_exit(sb)
    elif args.stage == "smart_money_scan":
        stage_smart_money_scan(sb)
    elif args.stage == "industry_rotation_scan":
        stage_industry_rotation_scan(sb)
    elif args.stage == "compute_industry_leaders":
        stage_compute_industry_leaders(sb)
    elif args.stage == "etf_dividend_sync":
        stage_etf_dividend_sync(sb)
    elif args.stage == "etf_composition":
        stage_etf_composition(sb)
    elif args.stage == "etf_price_sync":
        stage_etf_price_sync(sb)
    elif args.stage == "ex_div_fill_sync":
        stage_ex_div_fill_sync(sb)
    elif args.stage == "etf_dividend_backfill":
        stage_etf_dividend_backfill(sb)
    elif args.stage == "finmind_quota_probe":
        stage_finmind_quota_probe(sb)
    elif args.stage == "taiex_close_sync":
        stage_taiex_close_sync(sb)
    elif args.stage == "diag_p5_real":
        stage_diag_p5_real(sb)
    elif args.stage == "etf_price_qc_scan":
        stage_etf_price_qc_scan(sb)
    elif args.stage == "etf_gap_probe":
        stage_etf_gap_probe(sb)
    elif args.stage == "diag_live_quotes":
        stage_diag_live_quotes(sb)
    elif args.stage == "diag_tpex_broker":
        stage_diag_tpex_broker(sb)
    elif args.stage == "diag_openapi_catalog":
        stage_diag_openapi_catalog(sb)
    elif args.stage == "inst_history_backfill":
        stage_inst_history_backfill(sb)
    elif args.stage == "official_open_data_sync":
        stage_official_open_data_sync(sb)
    elif args.stage == "diag_finmind_market":
        stage_diag_finmind_market(sb)
    elif args.stage == "trust_window_backtest":
        stage_trust_window_backtest(sb)
    elif args.stage == "ex_div_runup_backtest":
        stage_ex_div_runup_backtest(sb)
    elif args.stage == "intraday_research":
        stage_intraday_research(sb)
    elif args.stage == "c8_short_backtest":
        stage_c8_short_backtest(sb)
    elif args.stage == "trust_est_sync":
        stage_trust_est_sync(sb)
    elif args.stage == "trust_est_validate":
        stage_trust_est_validate(sb)
    elif args.stage == "gate23_backtest":
        stage_gate23_backtest(sb)
    elif args.stage == "cmd_deep_backtest":
        stage_cmd_deep_backtest(sb)
    elif args.stage == "gate1_backtest":
        stage_gate1_backtest(sb)
    elif args.stage == "mdj_trust_sync":
        stage_mdj_trust_sync(sb)
    elif args.stage == "trust_hold_backtest":
        stage_trust_hold_backtest(sb)
    elif args.stage == "sitca_holdings_sync":
        stage_sitca_holdings_sync(sb)
    elif args.stage == "sitca_probe":
        stage_sitca_probe(sb)
    elif args.stage == "market_derivs_sync":
        stage_market_derivs_sync(sb)
    elif args.stage == "tpex_broker_sync":
        stage_tpex_broker_sync(sb)
    elif args.stage == "diag_issuer_lists":
        stage_diag_issuer_lists(sb)
    elif args.stage == "b4_macd_backfill":
        stage_b4_macd_backfill(sb)
    elif args.stage == "ai_key_probe":
        stage_ai_key_probe(sb)
    elif args.stage == "etf_twse_scan":
        stage_etf_twse_scan(sb)
    elif args.stage == "factor_card_shadow":
        stage_factor_card_shadow(sb)
    elif args.stage == "mops_gap_measure":
        stage_mops_gap_measure(sb)
    elif args.stage == "tg_replay":
        stage_tg_replay(sb)
    elif args.stage == "etf_issuer_scan":
        stage_etf_issuer_scan(sb)
    elif args.stage == "etf_issuer_probe":
        stage_etf_issuer_probe(sb)
    elif args.stage == "diag_backtest_overnight_flip":
        stage_diag_backtest_overnight_flip(sb)
    elif args.stage == "overnight_flip_scan":
        stage_overnight_flip_scan(sb)
    elif args.stage == "overnight_flip_exit_monitor":
        stage_overnight_flip_exit_monitor(sb)
    elif args.stage == "overnight_flip_premarket_monitor":
        stage_overnight_flip_premarket_monitor(sb)
    elif args.stage == "route2_confirm_scan":
        stage_route2_confirm_scan(sb)
    elif args.stage == "backfill_shares_outstanding":
        stage_backfill_shares_outstanding(sb)
    elif args.stage == "cleanup_test_residue":
        stage_cleanup_test_residue(sb)
    elif args.stage == "db_maintenance":
        stage_db_maintenance(sb)
    elif args.stage == "strategy_monitor":
        stage_strategy_monitor(sb)
    elif args.stage == "premarket_brief":
        stage_premarket_brief(sb)
    elif args.stage == "premarket_supplement":
        stage_premarket_supplement(sb)
    elif args.stage == "news_collect":
        stage_news_collect(sb)
    elif args.stage == "data_health_check":
        run_data_health_checks(sb)
    elif args.stage == "overnight_flip_dealer_stats":
        stage_overnight_flip_dealer_stats(sb)
    elif args.stage == "financial_health_scan":
        stage_financial_health_scan(sb)
    elif args.stage == "mops_financial_scan":
        stage_mops_financial_scan(sb, year_roc=args.mops_year_roc, season=args.mops_season)
    elif args.stage == "portfolio_value_snapshot":
        stage_portfolio_value_snapshot(sb)
    elif args.stage == "diag_mis_live":
        stage_diag_mis_live(sb)
    elif args.stage == "diag_shioaji_live":
        stage_diag_shioaji_live(sb)
    elif args.stage == "key_usage_monitor":
        stage_key_usage_monitor(sb)
    elif args.stage == "diag_p0_signal_live":
        stage_diag_p0_signal_live(sb)
    elif args.stage == "diag_balance_sheet_live":
        stage_diag_balance_sheet_live(sb)
    elif args.stage == "diag_historical_query_test":
        stage_diag_historical_query_test(sb)
    elif args.stage == "diag_finmind_balance_sheet_fields":
        stage_diag_finmind_balance_sheet_fields(sb)
    elif args.stage == "mops_balance_sheet_backfill":
        stage_mops_balance_sheet_backfill(sb)
    elif args.stage == "mops_income_statement_backfill":
        stage_mops_income_statement_backfill(sb)
    elif args.stage == "diag_bs_backfill_symbol":
        stage_diag_bs_backfill_symbol(sb)
    elif args.stage == "diag_custom_quote_check":
        stage_diag_custom_quote_check(sb)
    elif args.stage == "diag_gate1_endtoend_test":
        stage_diag_gate1_endtoend_test(sb)
    elif args.stage == "diag_nvidia_nim_test":
        stage_diag_nvidia_nim_test(sb)
    elif args.stage == "diag_healthchecks_config":
        stage_diag_healthchecks_config(sb)
    elif args.stage == "fix_healthchecks_schedule":
        stage_fix_healthchecks_schedule(sb)
    elif args.stage == "setup_cloudflare_worker":
        stage_setup_cloudflare_worker(sb)
    elif args.stage == "deploy_cloudflare_worker":
        stage_deploy_cloudflare_worker(sb)
    elif args.stage == "setup_tg_webhook":
        stage_setup_tg_webhook(sb)
    elif args.stage == "data_source_health_report":
        stage_data_source_health_report(sb)


if __name__ == "__main__":
    main()
