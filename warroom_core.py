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
warroom_core.py — 作戰室共用核心模組（R39 新增）

【為什麼要有這個檔案】
這個專案從一開始就是「網頁版 warroom_v160.py」跟「排程版 system_scheduler.py」
兩份獨立程式碼，各自維護一套訊號計算/常數/抓價邏輯。這個結構性問題已經造成
至少3次真實事故：

  1. round 24：system_scheduler.py 的 FINMIND_TOKEN 直接當變數用、從沒被賦值，
     stage_signal 執行到最後一步就 crash——這個 bug 從最初就存在，直到某次
     手動觸發認真看log才被抓到。
  2. round 36：排程自己的 stage_health 健康檢查邏輯，跟網頁版是兩套獨立實作，
     round 24 修好網頁版後排程那份完全沒跟著改，導致 Telegram 永久誤報。
  3. system_scheduler.py 的 compute_signal_for() 一直是「精簡版訊號計算」——
     只有均線/爆量/ATR，完全沒有籌碼/基本面/大盤位階這些網頁版早就有的因子，
     而且 ATR 算法是簡化版（只看當日高低，沒有計入跳空缺口的真實波動）。
  4. R47：warroom_v160.py 的 FinMind 多帳號輪替 + illegal-token 判斷（R46修復）
     從沒被搬進這個共用模組——system_scheduler.py 一直有自己另一份完全獨立、
     更原始的 FinMind 抓取（只取token第一組、無輪替、無illegal判斷），R46/R47
     在網頁版修好的東西對排程端一直沒有生效。這輪把整套邏輯搬進本檔案共用。

這個檔案的目的：把「純計算」（不需要 Streamlit 快取、不需要 DB 連線）的核心
邏輯集中在這裡，網頁版與排程版都從這裡 import，同一套邏輯只維護一份。

【設計鐵律】這個檔案絕對不能 import streamlit——排程在 GitHub Actions 上跑，
沒有 Streamlit runtime，import 下去會直接炸掉。任何需要 @st.cache_data 的
函式（例如抓價的快取包裝）留在 warroom_v160.py，只有「用已經拿到的資料做
計算」這一段搬進來這裡。

【R39 這輪的範圍，刻意保守】只搬移「已經是獨立、乾淨的純函式」的部分：
常數、determine_signal、三戰區評分、ATR/停損停利計算、MIS即時報價抓取。
沒有搬 calculate_signals_worker 整個函式本身（它有 347 行，深度耦合
Streamlit 快取的抓價呼叫，直接動它風險太高）——那個函式留在網頁版，
但改成呼叫這裡的 determine_signal/score_zone1-3，不再自己定義一份。

排程端目前的評分（compute_signal_for）本輪「不」直接切換成完整版
determine_signal——因為那需要排程額外抓籌碼/基本面資料，是更大的改動，
規劃在 R41（屆時本來就要幫排程加上新因子所需的資料抓取）。這輪排程端
只換掉兩個地方：(1) ATR 改用這裡的正確版本（原本簡化版會低估跳空日的
波動）；(2) 防守線倍數改讀這裡的 DEF_LINE_ATR_MULT，不再各自寫死 0.5，
確保這個數字以後不會再兩邊不同步。
"""
import os
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import pandas as pd
import yfinance as yf
import threading
import time
import re
import io
import concurrent.futures
from datetime import datetime, timedelta, timezone, date

# 【R97修復，時區鐵律全面修復，見開發歷程.md】這個共用核心模組原本沒有自己的
# 時區常數，warroom_v160.py／system_scheduler.py 各自定義了一份 TAIPEI_TZ，
# 但 core.py 裡的 datetime.now(TAIPEI_TZ) 呼叫（例如 determine_active_intraday_gate()
# 的 now=None 預設值）完全沒有時區保護，兩邊的修法沒有涵蓋到共用模組本身。
# 這裡補上同一個常數，讓 core.py 也能自己時區安全，不用依賴呼叫端記得傳值。
TAIPEI_TZ = timezone(timedelta(hours=8))

# 【R95新增，設計鐵律的唯一例外】get_threshold()需要讀session_state才能讓
# 網頁版門檻覆寫生效，用try/except安全隔離，排程環境沒裝streamlit時st=None、
# 安全退回預設值，不影響排程正常運作。
try:
    import streamlit as st
except ImportError:
    st = None


# 【R60新增】共用模組版本號——warroom_v160.py匯入後檢查這個數字，版本對不上
# 就在啟動當下明講「版本不同步」並停住，不要等深藏的呼叫炸出TypeError。
# 每次幫這個共用模組加新東西，這個數字要+1。
CORE_VERSION = 113


# ==============================================================================
# 一、共用 HTTP session（跟 fetch_twse_mis_batch 一起搬過來，兩邊共用同一組
#     重試設定，不再各自建一份可能設定不一致的 session）
# ==============================================================================
GOV_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*"
}


def get_safe_session():
    """
    【R97重大修復，見開發歷程.md「連線池架構改善」章節】原本全App共用
    一個_SESSION、一組連線池設定，總指揮官實測發現：pool_maxsize調到100
    時整個速覽模式完全卡死(0/20超過3分鐘)，調到30反而秒級完成——這種
    「跨過門檻就從正常變斷崖式卡死」的表現，不像單純的漸進式流量限速，
    更可能是撞到某種硬性上限（遠端伺服器防護機制、或Streamlit Cloud
    容器本身的連線數/file descriptor上限，兩者都有可能，這個沙盒環境
    沒辦法直接驗證是哪一個）。

    不管根因是哪一個，同一個解法都有幫助：改成「每個外部網域各自獨立
    的連線池」，不要讓所有請求擠同一組連線池——這樣任何單一網域(尤其
    是被打最兇的mis.twse.com.tw)出狀況，不會拖累其他網域，也不會讓
    單一網域一次承受過大並行量觸發防護機制。

    這個做法完全不用改任何呼叫端程式碼——requests.Session本身就支援
    對不同網址前綴掛不同的HTTPAdapter，session.get(url)會自動比對最長
    符合的前綴，沒對應到的網域才會退回下面的通用設定。

    各網域池子大小依實際使用強度設定，不是隨便給同一個數字：
    - mis.twse.com.tw：戰情速覽/候選池即時報價最常打的端點，給20
    - api.finmindtrade.com：大部分籌碼/營收/PE等資料的主要來源，給20
    - api.web.finmindtrade.com：只有額度查詢(已知常失敗)會打，給5就夠
    - openapi.twse.com.tw：產業分類/重大訊息/股利等，中等頻率，給10
    - www.tpex.org.tw：上櫃相關查詢，中等頻率，給10
    - 其他沒特別列出的網域：退回通用設定，給10
    """
    session = requests.Session()
    session.headers.update(GOV_HEADERS)
    retry = Retry(
        total=3, backoff_factor=0.6,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"]
    )

    def _mount_pool(prefix, pool_size):
        _adapter = HTTPAdapter(max_retries=retry, pool_connections=pool_size, pool_maxsize=pool_size)
        session.mount(prefix, _adapter)

    _mount_pool("https://mis.twse.com.tw", 20)
    _mount_pool("https://api.finmindtrade.com", 20)
    _mount_pool("https://api.web.finmindtrade.com", 5)
    _mount_pool("https://openapi.twse.com.tw", 10)
    _mount_pool("https://www.tpex.org.tw", 10)
    # 通用備援設定——沒被上面任何一條前綴比對到的網域，退回這組。
    _mount_pool("https://", 10)
    _mount_pool("http://", 10)
    return session


_SESSION = get_safe_session()


# ==============================================================================
# 一之二、FinMind 多帳號輪替 + 額度用量追蹤（R47從v160搬過來共用，網頁版
# 跟排程版共用同一套輪替/錯誤分類邏輯，只維護一份）
# ------------------------------------------------------------------------------
class FinMindAPIError(Exception):
    def __init__(self, reason, detail=""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}")


_FM_TOKENS = []            # 由呼叫端(網頁版/排程版)各自呼叫 set_finmind_tokens() 設定

# 【R97續10新增，總指揮官要求：不要用猜的，要有明確診斷】這幾個全域計數器
# 記錄snapshot快取命中/沒命中(退回FinMind)的次數，供stage_build_intraday_pool
# 執行完印出來，一眼就能看出Stage0b/Stage2慢是不是因為snapshot沒生效、
# 還在逐檔打FinMind——不用再靠人工比對log行數猜測。呼叫端(system_scheduler.py)
# 每次執行開頭可以呼叫reset_snapshot_cache_counters()歸零，執行完讀值。
_SNAPSHOT_CACHE_STATS = {"price_value_hit": 0, "price_value_miss": 0,
                         "shares_hit": 0, "shares_miss": 0, "shares_backoff": 0,
                         "institutional_hit": 0, "institutional_miss": 0,
                         "pe_hit": 0, "pe_miss": 0,
                         "revenue_hit": 0, "revenue_miss": 0}


def reset_snapshot_cache_counters():
    for k in _SNAPSHOT_CACHE_STATS:
        _SNAPSHOT_CACHE_STATS[k] = 0


def get_snapshot_cache_counters():
    return dict(_SNAPSHOT_CACHE_STATS)

_FM_KEY_LOCK = threading.Lock()
_FM_KEY_INDEX = 0          # 目前用到第幾組 token
_FM_KEY_EXHAUSTED = {}     # {token: 何時被判定額度用盡的 timestamp}
# 【2026-10-12｜FinMind IP 封鎖政策 https://finmind.github.io/BanIPPolicy/】短時間大量 4xx 會被封鎖 30 分鐘，
# 回 403 {"msg": "ip banned"}。偵測到後全站暫停到此時間點，期間直接快速失敗（不換憑證：所有憑證同一個 IP）。
_FM_IP_BANNED_UNTIL = 0.0
_FM_IP_BAN_SECONDS = 1800

# 【2026-10-15｜IP 封鎖根因修復】帳號等級不足的資料集（例如 TaiwanStockHoldingSharesPer 要 Backer、
# TaiwanStockKBar 要 Sponsor，而我們兩個帳號都是 Free/register）FinMind 回的是 HTTP 400
# 「Your level is register. Please update your user level.」——這是 4xx，不是額度問題。
# 官方 IP 封鎖政策是「短時間大量 4xx → 封 IP 30 分鐘」。原本每檔股票 × 3 組憑證 × 最多 4 輪回看，
# 批次同步 30~100 檔就會送出數百個 400。等級不會在幾分鐘內改變，所以第一次確認被拒後，
# 這個 process 內 6 小時不再對同一個資料集送請求（直接快速失敗，改走備援來源）。
_FM_DATASET_DENIED = {}          # {(dataset, 有無data_id): 解除時間戳}
_FM_DATASET_DENY_SECONDS = 6 * 3600
_FM_LEVEL_DENIED_MARKERS = ('level is', 'update your user level', 'sponsor', 'backer')


def _fm_dataset_key(params, url=''):
    # 不同端點（例如 /data 與 taiwan_stock_trading_daily_report）即使沒有 dataset 參數也不能共用同一把鎖
    _ep = str(url).rstrip('/').rsplit('/', 1)[-1]
    return (str(params.get('dataset') or _ep), bool(params.get('data_id')))
_FM_COOLDOWN_SEC = 900     # 被判定用盡後，15 分鐘內不再優先使用

# 用量計數——FinMind沒有官方即時查額度端點，用「送出過幾次請求」的
# 滾動1小時窗口回推估計，不論成功失敗都算一次（都會消耗配額）。
_FM_USAGE_LOCK = threading.Lock()
_FM_USAGE_LOG = {}         # {token或''(訪客): [這次請求的timestamp, ...]}
_FM_USAGE_WINDOW_SEC = 3600


def set_finmind_tokens(tokens):
    """
    呼叫端在啟動時呼叫一次，設定這個process要依序嘗試的token清單。
    網頁版從 st.secrets.radar_secrets.finmind_token 讀（逗號分隔）、
    排程版從 os.environ['FINMIND_TOKEN'] 讀（同樣逗號分隔——R47之前排程
    這裡有個獨立小bug：只取 split(',')[0]，等於多組token形同虛設，永遠
    只用第一組；這次一起修掉，排程也能真正輪替多組token了）。
    """
    global _FM_TOKENS
    _FM_TOKENS = [t.strip() for t in tokens if t and t.strip()]


def _fm_log_usage(cred):
    """記錄一次真正送出的FinMind請求（在_finmind_get_once每次真正打API時呼叫）。"""
    now = time.time()
    cutoff = now - _FM_USAGE_WINDOW_SEC
    with _FM_USAGE_LOCK:
        log = _FM_USAGE_LOG.setdefault(cred, [])
        log.append(now)
        _FM_USAGE_LOG[cred] = [t for t in log if t > cutoff]


def _fm_usage_status(cred):
    """回傳(這組憑證過去1小時內已送出的請求數, 最舊一筆還有幾秒過期)。"""
    now = time.time()
    cutoff = now - _FM_USAGE_WINDOW_SEC
    with _FM_USAGE_LOCK:
        log = sorted(t for t in _FM_USAGE_LOG.get(cred, []) if t > cutoff)
    count = len(log)
    expire_in = (log[0] + _FM_USAGE_WINDOW_SEC - now) if log else 0
    return count, max(0, expire_in)


def is_finmind_likely_exhausted():
    """
    【R97續17新增，總指揮官實測：smart_money_scan/backfill跑完後，戰情速覽
    從幾秒變4分鐘】根因：FinMind額度是整個系統共用的資源（排程端跟網頁版
    用同一組token/同一個FinMind帳號），排程端(smart_money_scan全市場1078
    檔股本查詢)短時間內burst大量請求，把額度打到見底後，_fm_token_chain()
    雖然會把「冷卻中」的token排到後面，但仍然會照樣嘗試（只是順序調整），
    不會真的跳過——網頁版這邊完全不知道剛剛排程端才用掉額度，每一檔股票
    還是傻傻照樣對FinMind走一輪重試，白白燒掉時間才退回yfinance。

    這裡給一個快速判斷：如果目前設定的token「加上訪客額度」全部都在
    冷卻中（15分鐘內曾經被判定用盡），代表這次幾乎確定會全部一樣失敗，
    直接回傳True。

    【R97續18修正，總指揮官指出「改一個地方其他地方沒改」】原本只在
    calculate_signals_worker單一呼叫點使用這個判斷，現在改成在全站
    唯一的_finmind_get()共用入口統一套用，涵蓋所有呼叫端（法人買賣超/
    融資融券/月營收/大戶持股/股價K棒...全部一次到位），不用逐一補丁、
    以後新增呼叫端也不會漏掉。

    【R97續18修正】原本只檢查_FM_TOKENS(已註冊憑證)，沒把訪客額度('')
    納入——這會導致「已註冊憑證全部冷卻中，但訪客額度其實還沒被試過/
    還沒用盡」的情況被誤判成「已知會失敗」而略過，錯失訪客額度原本
    可能成功的機會。現在把訪客額度也算進「要全部都冷卻中」的判斷組合，
    只有連訪客額度都最近失敗過，才代表這次真的已知會全部失敗。

    只在「有設定token」時才有意義判斷——完全沒token(只能猜guest額度)
    的情況，沒有歷史紀錄可以判斷，保守回傳False(照原本邏輯試一次)。
    """
    tokens = list(_FM_TOKENS)
    if not tokens:
        return False
    now = time.time()
    _all_keys = tokens + [""]
    return all(now - _FM_KEY_EXHAUSTED.get(t, 0) <= _FM_COOLDOWN_SEC for t in _all_keys)


def _fm_token_chain():
    """回傳這次請求要依序嘗試的憑證清單：目前索引起算的所有 token，最後補上訪客額度('')。"""
    tokens = list(_FM_TOKENS)
    if not tokens:
        return [""]                       # 完全沒設 token，只能用訪客額度
    with _FM_KEY_LOCK:
        start = _FM_KEY_INDEX % len(tokens)
    ordered = tokens[start:] + tokens[:start]
    now = time.time()
    # 把還在冷卻中的 token 排到後面（不是直接丟掉，因為額度可能已經回補）
    fresh = [t for t in ordered if now - _FM_KEY_EXHAUSTED.get(t, 0) > _FM_COOLDOWN_SEC]
    cooling = [t for t in ordered if t not in fresh]
    return fresh + cooling + [""]         # 最後才動用訪客額度


def _fm_mark_exhausted(token):
    """
    標記某組 token 額度用盡，並把輪替索引推到下一組。

    【R97續18修正】原本`if token:`會讓訪客額度(空字串'')完全不會被記錄
    進_FM_KEY_EXHAUSTED——導致is_finmind_likely_exhausted()檢查訪客額度
    時永遠讀到「從沒失敗過」，誤判成訪客額度隨時可用，讓快速失敗判斷
    形同虛設(永遠不會觸發)。這裡拆成兩段：不論是不是訪客額度，只要
    被標記用盡就記錄時間；只有「這是已註冊token」時才需要推進輪替索引
    (訪客額度不在_FM_TOKENS清單裡，沒有索引可推)。
    """
    global _FM_KEY_INDEX
    tokens = list(_FM_TOKENS)
    with _FM_KEY_LOCK:
        _FM_KEY_EXHAUSTED[token] = time.time()   # 空字串(訪客)也要記錄
        if token and tokens and token in tokens:
            _FM_KEY_INDEX = (tokens.index(token) + 1) % len(tokens)


def get_fm_quota_status():
    """給側邊欄/排程log顯示用：目前用第幾組、哪些在冷卻、這一小時內各自已經打了幾次。"""
    tokens = list(_FM_TOKENS)
    with _FM_KEY_LOCK:
        idx = _FM_KEY_INDEX % max(1, len(tokens)) if tokens else 0
    now = time.time()
    rows = []
    for i, t in enumerate(tokens):
        left = _FM_COOLDOWN_SEC - (now - _FM_KEY_EXHAUSTED.get(t, 0))
        state = f"冷卻中({int(left/60)}分)" if left > 0 else "可用"
        used, expire_in = _fm_usage_status(t)
        usage_txt = f"本小時已打 {used}/600 次"
        if used >= 600:
            usage_txt += "　⚠️已達上限"
        elif expire_in > 0:
            usage_txt += f"（最舊一筆 {int(expire_in/60)} 分後過期回補）"
        rows.append(f"帳號{i + 1}：{state}｜{usage_txt}" + ("　◀ 目前使用" if i == idx else ""))
    _g_used, _g_expire = _fm_usage_status("")
    _g_txt = f"本小時已打 {_g_used}/300 次"
    if _g_used >= 300:
        _g_txt += "　⚠️已達上限"
    elif _g_expire > 0:
        _g_txt += f"（最舊一筆 {int(_g_expire/60)} 分後過期回補）"
    rows.append(f"訪客額度：最後備援｜{_g_txt}")
    # 【R55新增】兩組帳號用量數字一模一樣，最常見原因是secrets裡兩組
    # token其實是同一個字串（複製貼上貼重複了），這裡直接檢查並提醒。
    if len(tokens) >= 2 and len(set(tokens)) < len(tokens):
        rows.append("⚠️ 偵測到有兩組（或以上）token字串完全相同——這代表你設定的其實是"
                     "同一組帳號被算成兩組，不是真的兩組獨立額度。請去Streamlit secrets"
                     "確認每組token是不是不小心貼重複了。")
    rows.append("＊以上是本工具自己記錄「送出過幾次請求」回推的估計值，"
                 "不是FinMind伺服器端的真實數字；每小時是滾動窗口，不是整點統一重置；"
                 "且process重啟（Streamlit Cloud重新部署/休眠、或GitHub Actions每次執行都是全新環境，"
                 "彼此的用量記錄也互不相通）會讓這份記錄歸零，不代表額度真的滿了。"
                 "如需真實數字，見get_fm_real_quota_status()。")
    return rows


# ==============================================================================
# 【R97新增，見開發歷程.md「NVIDIA AI推演重新設計」章節】AI戰略推演共用核心
# ------------------------------------------------------------------------------
# 原本的NVIDIA推演邏輯只在warroom_v160.py，這次要接進排程端(system_scheduler.py)
# 一起用，兩邊各寫一份是這幾輪一直在踩的「同一套邏輯分散維護」問題的翻版，
# 這次直接把prompt組裝跟平行呼叫邏輯搬進共用模組，兩邊都從這裡import，只
# 維護一份。openai套件本身不依賴streamlit，可以安全放進core.py。
#
# 這裡刻意不做「用哪個NVIDIA_API_KEY」「用哪個模型清單」這兩件事——那些
# 網頁版讀st.secrets、排程端讀os.environ，來源不一樣，由呼叫端各自準備好
# 再傳進來，這個函式只管「怎麼問AI、怎麼平行問多個模型取最快的」。
# ==============================================================================
NIM_FALLBACK_MODELS = [
    # 【R98續75最終修復，總指揮官指示深入查下去】前兩輪猜測模型ID格式
    # (z-ai/glm-5.2、deepseek-v3.1等)都全部失敗——改用NVIDIA官方
    # /v1/models端點動態查詢，確認目前真正可用的82個模型清單，直接
    # 從裡面挑選確認存在的聊天模型，不再用猜的。這份清單裡的deepseek-
    # v4-flash-0731/deepseek-v4-pro-0813，正是總指揮官附件截圖裡看到
    # 的確切模型ID，證實總指揮官原本的嘗試方向完全正確，只是我們的
    # 清單裡沒有這幾個精確ID格式。
    "deepseek-ai/deepseek-v4-flash-0731",
    "deepseek-ai/deepseek-v4-pro-0813",
    "01-ai/yi-large",
    "ibm/granite-3.0-8b-instruct",
    "meta/llama2-70b",
]


NIM_PREFERRED_KEYWORDS_CORE = ["deepseek", "llama-3.3", "glm", "kimi", "qwen", "nemotron", "mistral"]
NIM_EXCLUDE_CORE = ("embed", "rerank", "ocr", "vision", "riva", "bio", "diffusion", "guard", "vila", "tts", "asr", "coder",
                    "safety", "reward", "moderat", "classif", "-1.5b", "-3b", "-6.7b", "-7b", "-8b",
                    # 2026-10-07：nemotron-parse（文件解析）回應最快卻是亂碼，被探測挑中 → 非聊天用途一律排除
                    "parse", "retriev", "translate", "clip", "paligemma", "fuyu", "kosmos", "neva", "deplot", "cosmos",
                    "topic", "jailbreak", "pii", "audit", "segment", "nvclip", "streampetr", "ising")


def discover_nim_models_plain(api_key, limit=15, timeout=10):
    """【2026-10-07】排程端用的動態模型探索（不依賴 Streamlit）。
    背景：NIM_FALLBACK_MODELS 寫死的 ID（deepseek-v4-flash-0731 等）已全數下架（HTTP 410），排程端直接用它會『全部模型都無法使用』；
    網頁端早就用 /v1/models 動態探索，排程端沒有 → 這裡補上同樣邏輯。失敗時退回 NIM_FALLBACK_MODELS。"""
    if not api_key:
        return list(NIM_FALLBACK_MODELS)
    try:
        import requests as _rq
        resp = _rq.get("https://integrate.api.nvidia.com/v1/models", headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout)
        if resp.status_code != 200:
            return list(NIM_FALLBACK_MODELS)
        ids = [m.get("id", "") for m in resp.json().get("data", []) if m.get("id")]
        picked = []
        for kw in NIM_PREFERRED_KEYWORDS_CORE:
            for mid in ids:
                low = mid.lower()
                if kw in low and not any(x in low for x in NIM_EXCLUDE_CORE) and mid not in picked:
                    picked.append(mid)
        return picked[:limit] if picked else list(NIM_FALLBACK_MODELS)
    except Exception:
        return list(NIM_FALLBACK_MODELS)


_PROBE_PROMPT_REAL = ("請只回覆 JSON，格式：{\"ok\":true,\"items\":[\"…\",\"…\",\"…\",\"…\",\"…\"]}。"
                      "items 共 5 句，每句用 20 字以內寫一句台股盤前重點短評。")


def probe_nim_models(api_key, model_ids, timeout=25, max_workers=8, realistic=False):
    """【2026-10-07】逐一用極短 prompt 探測哪些 NIM 模型『真的能回話』。回傳 {model_id: 'ok(秒)' 或 簡短錯誤}。
    【2026-10-09】realistic=True：改用『要產出約百字、max_tokens=400』的探測，量到的秒數才接近真任務（10/8 早盤情報：探測 20 tokens 通過的模型，真任務卻逾時）。"""
    import concurrent.futures as _cf
    import time as _t
    if not api_key:
        return {}
    from openai import OpenAI
    client = OpenAI(base_url="https://integrate.api.nvidia.com/v1", api_key=api_key, max_retries=0)   # 探測不重試（逾時就是逾時）

    def one(mid):
        t0 = _t.time()
        try:
            c = client.chat.completions.create(model=mid, messages=[{"role": "user", "content": _PROBE_PROMPT_REAL if realistic else "請只回覆 JSON：{\"ok\":true}"}],
                                               temperature=0, max_tokens=400 if realistic else 20, timeout=timeout)
            txt = (c.choices[0].message.content or "").strip()
            if not txt:
                return mid, "空回覆"
            # 必須真的照指令回出 JSON true（文件解析等非聊天模型會回亂碼，也會『有字』）
            import re as _re
            if realistic:
                if not (_re.search(r"\"ok\"\s*:\s*true", txt) and txt.count('"') >= 14):
                    return mid, "回覆不符指令"
            elif not _re.search(r"\{\s*\"ok\"\s*:\s*true\s*\}", txt):
                return mid, "回覆不符指令"
            return mid, f"ok({_t.time() - t0:.1f}s)"
        except Exception as e:  # noqa: BLE001
            m = str(e)
            return mid, ("410下架" if "410" in m else "404" if "404" in m else "429限流" if "429" in m else "逾時" if "imeout" in m else f"{type(e).__name__}:{m[:50]}")
    out = {}
    with _cf.ThreadPoolExecutor(max_workers=max_workers) as ex:
        for mid, res in ex.map(one, model_ids):
            out[mid] = res
    return out


_WORKING_NIM_CACHE = {}
NIM_REAL_OUTCOMES = {}     # {model: {ok, s, err}}：本程序內『真任務』的結果（供 merge_nim_rank 寫入排行）
LAST_NIM_INVALID = {}      # {model: {len, finish, head, tail}}：最近一次『有回字但沒通過驗證』的模型輸出（診斷用）


def merge_nim_rank(prev, probe_res, outcomes, now_iso):
    """【2026-10-09】把『本次探測』與『真實任務結果』併進歷史排行（純函式，不連網、不連 DB）。
    prev：{"models": {mid: {"real_ok", "real_fail", "streak_fail", "real_s", "probe"}}}（可為 None）
    probe_res：{mid: "ok(1.2s)" 或錯誤字串}；outcomes：{mid: {"ok": bool, "s": 秒, "err": 簡短錯誤}}。
    排行用途：下次開跑前就知道『上次真任務連續失敗』的模型該往後排，不必每次再被它拖到逾時。"""
    models = {k: dict(v) for k, v in ((prev or {}).get("models") or {}).items()}
    for mid, st in (probe_res or {}).items():
        m = models.setdefault(mid, {"real_ok": 0, "real_fail": 0, "streak_fail": 0})
        m["probe"] = str(st)[:40]
    for mid, o in (outcomes or {}).items():
        m = models.setdefault(mid, {"real_ok": 0, "real_fail": 0, "streak_fail": 0})
        if o.get("ok"):
            m["real_ok"] = int(m.get("real_ok", 0)) + 1
            m["streak_fail"] = 0
            m["real_s"] = round(float(o.get("s") or 0), 1)
        else:
            m["real_fail"] = int(m.get("real_fail", 0)) + 1
            m["streak_fail"] = int(m.get("streak_fail", 0)) + 1
            m["last_err"] = str(o.get("err") or "")[:40]
    # 只留最近有出現過的前 60 個（避免無限長）；未出現在這次探測也沒有真任務紀錄的舊模型直接丟掉
    keep = set((probe_res or {}).keys()) | set((outcomes or {}).keys())
    models = {k: v for k, v in models.items() if k in keep or v.get("real_ok", 0) > 0}
    return {"asof": now_iso, "models": dict(list(models.items())[:60])}


def order_nim_models(ok_probe, rank):
    """【2026-10-09】依『真任務成績＋探測速度』排序。ok_probe：[(探測秒, mid), ...]（探測有過的）。
    排序鍵（小的在前）：連續真任務失敗≥2 次 → 排最後；上次真任務成功且沒有連續失敗 → 排最前（以真任務秒數比）；其餘依探測秒數。"""
    models = (rank or {}).get("models") or {}

    def key(item):
        sec, mid = item
        r = models.get(mid) or {}
        if int(r.get("streak_fail", 0)) >= 2:
            return (2, sec, mid)
        if int(r.get("real_ok", 0)) > 0 and int(r.get("streak_fail", 0)) == 0:
            return (0, float(r.get("real_s") or sec), mid)
        return (1, sec, mid)
    return [mid for _, mid in sorted(ok_probe, key=key)]


def working_nim_models(api_key, limit=4, probe_timeout=20, rank=None, realistic=False):
    """【2026-10-07】先探測、再挑『現在真的能回話』的模型（依回應速度排序，取前 limit 個）。同一個程序內只探測一次。
    /v1/models 清單裡有大量已下架(404/410)、思考型(回空內容)或逾時的模型，只靠清單排序會白打一堆死模型。
    全部探測失敗時退回探索清單前 8 個（行為不比以前差）。
    【2026-10-09】rank＝歷史排行（merge_nim_rank 的結果；上次真任務連續失敗的往後排、成功的往前排）；realistic＝用較接近真任務的探測。"""
    if not api_key:
        return []
    if api_key in _WORKING_NIM_CACHE:
        return _WORKING_NIM_CACHE[api_key][:limit]
    ids = discover_nim_models_plain(api_key, limit=40)
    res = {}
    try:
        res = probe_nim_models(api_key, ids, timeout=probe_timeout, realistic=realistic)
    except Exception:
        res = {}
    ok = []
    for mid, st in res.items():
        if str(st).startswith("ok("):
            try:
                ok.append((float(str(st)[3:-2]), mid))
            except ValueError:
                ok.append((99.0, mid))
    models = order_nim_models(ok, rank) or ids[:8]
    _WORKING_NIM_CACHE[api_key] = models
    _WORKING_NIM_CACHE[("probe", api_key)] = res
    return models[:limit]


def secondary_nim_models(api_key, exclude=(), limit=4):
    """【2026-10-08】次要候選：探測時沒過、但『不是下架』的模型（空回覆／逾時／回覆不符）。
    背景：探測只給 max_tokens=20，思考型模型常因思考用光額度而回空；真正的任務給 1,500 tokens 時可能正常。
    10/8 早盤情報首發只有 1 個模型過探測、且該模型逾時 → AI 摘要整個失敗。第一輪全失敗時改送這批當第二輪。
    必須先呼叫過 working_nim_models（探測結果存在快取）；沒有探測結果回空 list。404／410／400 類永久失敗一律不收。"""
    res = _WORKING_NIM_CACHE.get(("probe", api_key)) or {}
    ex = set(exclude or ())
    out = []
    for mid, st in res.items():
        s = str(st)
        if mid in ex or s.startswith("ok(") or any(x in s for x in ("404", "410", "BadRequest", "下架")):
            continue
        if s in ("空回覆", "逾時", "回覆不符指令") or "imeout" in s:
            out.append(mid)
    return out[:limit]


def call_nim_validated(system_prompt, user_prompt, api_key, models, validate, timeout=60, max_tokens=1500):
    """【2026-10-07】平行送給多個 NIM 模型，回傳『第一個通過 validate(text) 的回覆』。
    與 call_ai_models_parallel 的差別：後者只看『有沒有回字』，亂碼也算成功；這裡由呼叫端驗證內容（例如能解析成 JSON），不合格就等下一個。
    回傳 (ok, 文字或錯誤摘要)。"""
    if not api_key or not models:
        return False, "沒有金鑰或模型"
    try:
        from openai import OpenAI
    except ImportError:
        return False, "openai套件未安裝"
    client = OpenAI(base_url="https://integrate.api.nvidia.com/v1", api_key=api_key, max_retries=0)

    def one(mid):
        t0 = time.time()
        try:
            return _one(mid, t0)
        except Exception as e:  # noqa: BLE001
            NIM_REAL_OUTCOMES[mid] = {"ok": False, "s": time.time() - t0, "err": type(e).__name__}
            raise

    def _one(mid, t0):
        c = client.chat.completions.create(model=mid, messages=[{"role": "system", "content": system_prompt},
                                                                {"role": "user", "content": user_prompt}],
                                           temperature=0.2, max_tokens=max_tokens, timeout=timeout)
        txt = (c.choices[0].message.content or "").strip()
        if not validate(txt):
            # 診斷用（只存在程序記憶體，試跑時由呼叫端寫進私有報表；不印到公開日誌）
            LAST_NIM_INVALID[mid] = {"len": len(txt), "finish": getattr(c.choices[0], "finish_reason", None),
                                     "head": txt[:200], "tail": txt[-200:]}
            raise ValueError("內容未通過驗證")
        NIM_REAL_OUTCOMES[mid] = {"ok": True, "s": time.time() - t0, "err": ""}
        return txt

    errs = []
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=len(models))
    futs = {ex.submit(one, m): m for m in models}
    try:
        for f in concurrent.futures.as_completed(futs, timeout=timeout + 15):
            m = futs[f]
            try:
                return True, f.result()
            except Exception as e:  # noqa: BLE001
                errs.append(f"{m.split('/')[-1]}:{type(e).__name__}")
    except concurrent.futures.TimeoutError:
        errs.append("逾時")
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return False, "全部模型失敗：" + "、".join(errs)[:150]


def call_openai_compatible(base_url, api_key, model, system_prompt, user_prompt, timeout=45, max_tokens=1500):
    """任何 OpenAI 相容端點（例如 Gemini 的 /v1beta/openai/、DeepSeek 官方 API）的單次呼叫。回傳 (ok, text 或錯誤)。"""
    if not api_key:
        return False, "沒有金鑰"
    try:
        from openai import OpenAI
        client = OpenAI(base_url=base_url, api_key=api_key)
        c = client.chat.completions.create(model=model, messages=[{"role": "system", "content": system_prompt},
                                                                  {"role": "user", "content": user_prompt}],
                                           temperature=0.2, max_tokens=max_tokens, timeout=timeout)
        txt = (c.choices[0].message.content or "").strip()
        return (True, txt) if txt else (False, "回傳空白")
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {str(e)[:120]}"


# ==============================================================================
# AI 戰略推演共用鏈（2026-11-15）：從 system_scheduler.py 搬進來，讓網頁端 dashangdao.py 也用同一份，
# 不能 import system_scheduler（模組載入時會讀環境變數、可能 sys.exit）。
# ==============================================================================
def _gemini_keys():
    """Gemini 金鑰清單（去重、去空）：GEMINI_API_KEY 優先，GOOGLE_API_KEY（另一個帳號的 Gemini 金鑰，因 secret 命名限制才叫這名）備用。"""
    out = []
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        k = (os.environ.get(name) or "").strip()
        if k and k not in out:
            out.append(k)
    return out


_GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai/"
_GEMINI_MODEL_PREF = ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-flash-latest")
_gemini_model_cache = {}


_gemini_list_note = {}


def _gemini_list_models(key):
    """官方原生列表端點（金鑰放 x-goog-api-key 標頭，不放網址）。回 [可用於 generateContent 的模型名]；失敗回 []，並記下狀態碼。"""
    try:
        r = requests.get("https://generativelanguage.googleapis.com/v1beta/models",
                         headers={"x-goog-api-key": key}, timeout=20)
        _gemini_list_note[key] = f"列表HTTP{r.status_code}"
        if r.status_code != 200:
            return []
        out = []
        for m in (r.json().get("models") or []):
            if "generateContent" in (m.get("supportedGenerationMethods") or []):
                out.append(str(m.get("name") or "").replace("models/", ""))
        _gemini_list_note[key] += f"，可生成模型{len(out)}個"
        return out
    except (requests.RequestException, ValueError) as e:
        _gemini_list_note[key] = f"列表失敗 {type(e).__name__}"
        return []


_gemini_pick_note = {}


def _gemini_pick_model(key):
    """【2026-10-10 死規則一＋二】每把金鑰各自選模型，以『真呼叫通過』為準，不是看列表：
    實測 GOOGLE_API_KEY 的列表含 gemini-2.5-flash，但真呼叫回『已對新用戶下架』。
    候選順序：設定模型 → 偏好清單 → 列表中其他 flash 模型（新到舊、排除 tts／image／live 等）；逐一用極小請求驗證，第一個通過者採用，最多試 8 個。
    全部失敗回設定模型並在紀錄註明。同一次執行內快取。最多試 8 個（新到舊排序）。"""
    if key in _gemini_model_cache:
        return _gemini_model_cache[key]
    configured = (os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash").strip()
    ids = _gemini_list_models(key)
    bad_words = ("tts", "image", "live", "embed", "audio", "exp", "robotics", "computer")
    newer = sorted((x for x in ids if "flash" in x and not any(w in x for w in bad_words)), reverse=True)
    cands = []
    for m in [configured, *_GEMINI_MODEL_PREF, *newer]:
        if m and m not in cands:
            cands.append(m)
    tried = []
    chosen = None
    for m in cands[:8]:
        ok, res = call_openai_compatible(_GEMINI_BASE, key, m, "你是連線測試。只回傳 JSON。",
                                             '只回傳 {"ok":true}', timeout=30, max_tokens=60)
        passed_c = bool(ok and '"ok"' in str(res))
        tried.append(m + ":" + ("通過" if passed_c else "失敗（" + str(res)[:40].replace("\n", " ") + "）"))
        if passed_c:
            chosen = m
            break
    _gemini_pick_note[key] = "；".join(tried) if tried else "無候選"
    chosen = chosen or configured
    _gemini_model_cache[key] = chosen
    return chosen


# 【2026-11-15 單一模型串行】AI 戰略推演的模型順序——唯一設定點，之後要換順序只改這一行。
# 每次推演只呼叫「第一個有金鑰、且前面都失敗」的那一家：一次一個、不平行。
# 理由：反方回放 placebo 檢定 p=0.623，無證據顯示模型選擇會改變判斷；平行呼叫只增加額度消耗與逾時風險。
STRATEGY_MODEL_ORDER = ("nvidia", "gemini", "deepseek")
STRATEGY_TIMEOUT_S = 30
STRATEGY_MAX_TOKENS = 700
STRATEGY_NVIDIA_BASE = "https://integrate.api.nvidia.com/v1"
STRATEGY_DEEPSEEK_BASE = "https://api.deepseek.com"


def _strategy_one_call(base_url, api_key, model, system, user):
    """單次 chat 呼叫，max_retries=0：一家最多一個 HTTP 請求（SDK 預設會自動重試，這裡關掉）。回傳 (ok, 文字或錯誤摘要)。"""
    try:
        from openai import OpenAI
        client = OpenAI(base_url=base_url, api_key=api_key, max_retries=0)
        c = client.chat.completions.create(model=model,
                                           messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                                           temperature=0.2, max_tokens=STRATEGY_MAX_TOKENS, timeout=STRATEGY_TIMEOUT_S)
        txt = (c.choices[0].message.content or "").strip()
        return (True, txt) if txt else (False, "回傳空白")
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {str(e)[:80]}"


def build_strategy_llm_chain(nv_key, side="long", validate=None, gemini_pick=None):
    """AI 戰略推演的 LLM 呼叫鏈（2026-11-15 改為單一模型、串行；排程端與網頁端共用）。依 STRATEGY_MODEL_ORDER 逐家嘗試：
    沒有金鑰的那家直接跳過、不呼叫；有金鑰就呼叫一次，回應通過 validate 才採用，否則換下一家。
    全程沒有任何平行送出；NVIDIA 模型名與 Gemini 模型只在輪到該家時才查（懶載入）。
    回傳 llm_call(system, user) → (ok, text, via)；全部不可用時回 (False, 原因, "")，該檔不顯示推演。
    推演結果僅供參考，不參與買賣判定。"""
    import strategy_view as SV
    validate = validate or (lambda t: SV.parse(t, side) is not None)  # noqa: E731
    nv_key = (nv_key or "").strip()
    gkeys = _gemini_keys()[:2]
    ds_key = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
    nv_model = [None]

    def _check(ok, res):
        if not ok:
            return False, res
        return (True, res) if validate(res) else (False, "格式不合（退回）")

    def _nvidia(system, user):
        if not nv_key:
            return None
        if nv_model[0] is None:   # 只查一次模型名（/v1/models 清單，不是推論呼叫）
            try:
                nv_model[0] = (discover_nim_models_plain(nv_key, limit=5) or [""])[0]
            except Exception:  # noqa: BLE001
                nv_model[0] = ""
        if not nv_model[0]:
            return False, "查無可用模型"
        return _check(*_strategy_one_call(STRATEGY_NVIDIA_BASE, nv_key, nv_model[0], system, user))

    def _gemini(system, user):
        if not gkeys:
            return None
        errs = []
        for i, k in enumerate(gkeys, 1):   # 同一家的備用金鑰，仍然一次只呼叫一個
            try:
                model = (gemini_pick or _gemini_pick_model)(k)
            except Exception:  # noqa: BLE001
                model = None
            if not model:
                errs.append(f"金鑰{i}:無可用模型")
                continue
            ok, res = _check(*_strategy_one_call(_GEMINI_BASE, k, model, system, user))
            if ok:
                return True, res
            errs.append(f"金鑰{i}:{res}")
        return False, "；".join(errs)

    def _deepseek(system, user):
        if not ds_key:
            return None
        model = (os.environ.get("DEEPSEEK_MODEL") or "deepseek-chat").strip()
        return _check(*_strategy_one_call(STRATEGY_DEEPSEEK_BASE, ds_key, model, system, user))

    providers = {"nvidia": (_nvidia, "NVIDIA"), "gemini": (_gemini, "Gemini"), "deepseek": (_deepseek, "DeepSeek")}

    def call(system, user):
        errs = []
        for name in STRATEGY_MODEL_ORDER:
            fn, label = providers.get(name, (None, name))
            if fn is None:
                continue
            r = fn(system, user)
            if r is None:          # 沒有金鑰：不呼叫，直接換下一家
                continue
            ok, res = r
            if ok:
                return True, res, label
            errs.append(f"{label}:{str(res)[:60]}")
        if not errs:
            return False, "未設定任何 AI 金鑰（NVIDIA／Gemini／DeepSeek 皆無），本次未做 AI 戰略推演（僅供參考，不參與買賣判定）", ""
        return False, "；".join(errs)[:200], ""
    return call


def commentary_valid(text):
    """AI 推演文字的最低格式門檻：四段式分析不可能太短；太短多半是內容安全分類器等非分析模型的單行判定，視同失敗。"""
    return len((text or "").strip()) >= 80


def build_ai_strategy_prompt(card_data, direction='long', gate_result=None):
    """
    【R97新增，總指揮官確認：推演內容要包含系統A評分/三關判斷結果，不只
    戰卡表面數字】組裝丟給AI的prompt文字。

    card_data：戰卡資料dict，至少要有name/code/price/gain這些基本欄位；
    有的話會一併帶入score/signal_text/reasons(系統A評分結果)、
    rev_yoy/pe/value_score/landmine(基本面)、f_5d/big_holder(籌碼)、
    macd_str/def_line/trail_stop(技術面)。

    direction：'long'(多方)或'short'(空方)——決定prompt的語氣跟AI該
    側重回答的風險面向。空方版本會特別要求AI評估「軋空/反彈」風險，
    這是多方版本不需要考慮的空方特有風險（放空的下檔利潤有限、上檔
    風險理論上無限，AI推演不該用同一套多方口吻硬套在空方標的上）。

    gate_result：選填，5分K三關(查15)的判斷結果dict（overall_verdict/
    overall_label/gate1/gate2/gate3），候選池/排程自動流程產生的AI推演
    會帶這個，網頁版單檔手動推演如果查得到當日三關結果也會帶。沒有
    三關資料時（例如非交易時段、或這檔沒進候選池）就不提這段，不要
    编造一個不存在的三關結果給AI。

    回傳 (system_prompt, user_prompt) 兩個字串。
    """
    name, code = card_data.get('name', ''), card_data.get('code', '')
    price, gain = card_data.get('price', 0), card_data.get('gain', 0)

    # 系統A評分結果——這是這次新增的核心，不再只給AI看表面數字，要讓AI
    # 知道系統自己怎麼判斷這檔股票，才能在AI推演裡對系統的判斷提出補充
    # 或質疑，而不是重新算一次一樣的東西。
    score = card_data.get('score')
    signal_text = card_data.get('signal_text', '')
    reasons = card_data.get('reasons', [])
    system_a_str = (f"系統A評分:{score}分（{signal_text}），判斷依據：{' / '.join(reasons)}"
                    if score is not None else "系統A評分：無資料")

    # 三關(查15)判斷結果——只在真的有資料時才提，不編造
    gate_str = "5分K三關：今日未進候選池或非交易時段，無三關資料"
    if gate_result:
        _g1 = gate_result.get('gate1_verdict', '—')
        _g2 = gate_result.get('gate2_verdict', '—')
        _g3 = gate_result.get('gate3_verdict', '—')
        gate_str = (f"5分K三關(查15)：{gate_result.get('overall_verdict', '—')}"
                   f"（{gate_result.get('overall_label', '')}），"
                   f"第一關{_g1}／第二關{_g2}／第三關{_g3}")

    bh = card_data.get('big_holder', 0)
    bh_str = f"{bh}%" if isinstance(bh, (int, float)) else str(bh)
    fv = card_data.get('f_vwap')
    fv_str = f"外資連續{fv['side']}{fv['days']}日，成本{fv['vwap']}元" if fv else "外資連續買賣超成本：無資料"
    yoy = card_data.get('rev_yoy')
    yoy_str = f"{yoy:.1f}%" if yoy is not None else "官方未公佈"

    if direction == 'short':
        role = "請以首席戰略幕僚身分，對這檔股票進行冷血的「空方」推演——這是候選池篩選出來的空方(做空)候選標的。"
        extra_ask = ("特別注意：放空的下檔利潤有限、上檔軋空風險理論上無限，"
                     "請務必評估「反彈/軋空風險」（例如是否已跌深、族群是否可能止跌），"
                     "不要只用多方那套「還能不能漲」的邏輯硬套在空方標的上。")
        summary_label = "【總指揮空方戰略總結（含軋空風險評估）】"
    else:
        role = "請以首席戰略幕僚身分，對這檔股票進行冷血的「多方」推演。"
        extra_ask = ""
        summary_label = "【總指揮明日戰略總結】"

    from pe_quality import landmine_view
    _lm = landmine_view(card_data)
    lm_str = {"warning": "是", "clear": "未觸發"}.get(_lm["state"]) or (
        ("是（依較早的本益比，目前無法判定）" if _lm["state"] == "warning_unverified" else "無法判定") + f"（{_lm['reason']}）")
    user_prompt = (
        f"{role}標的：{name} ({code})。"
        f"現價:{price:.2f} | 漲跌:{gain:.2f}% | {system_a_str} | {gate_str} | "
        f"營收YoY:{yoy_str} | PE:{card_data.get('pe')} | 價值分數:{card_data.get('value_score')} | "
        f"地雷:{lm_str} | "
        f"外資5日:{card_data.get('f_5d', 0):.0f}張 | {fv_str} | 大戶比例:{bh_str} | "
        f"MACD:{card_data.get('macd_str', '')} | 防守線:{card_data.get('def_line')} | "
        f"移動停利:{card_data.get('trail_stop')}。{extra_ask}"
        f"請分四段繁體輸出：【第一戰區財報估價小結】、【第二戰區技術面小結】、"
        f"【第三戰區籌碼成本小結】、{summary_label}——"
        f"總結段務必明確提及是否同意系統A的判斷，同意或不同意都要說明理由。"
    )
    system_prompt = "你是一位冷血的台灣股市操盤幕僚。所有輸出嚴格使用繁體中文，並使用台灣金融專有名詞。直擊核心。"
    return system_prompt, user_prompt


def call_ai_models_parallel(system_prompt, user_prompt, api_key, models=None, timeout=30, max_tokens=1200):
    """
    【R97新增，見開發歷程.md「NVIDIA推演變慢排查」章節】平行送給多個NVIDIA
    NIM模型，哪個先成功回應就用哪個——不是依序嘗試（那樣正常情況也會被
    排在前面卡住的模型拖累，總指揮官這輪明確指出這個問題）。

    回傳 (成功與否bool, 結果或錯誤說明str)。
    """
    if not api_key:
        return False, "未配置 NVIDIA API 金鑰"
    try:
        from openai import OpenAI
    except ImportError:
        return False, "openai套件未安裝"

    client = OpenAI(base_url="https://integrate.api.nvidia.com/v1", api_key=api_key)
    models_to_try = models or NIM_FALLBACK_MODELS

    def _try_one_model(model_id):
        completion = client.chat.completions.create(
            model=model_id,
            messages=[{"role": "system", "content": system_prompt},
                      {"role": "user", "content": user_prompt}],
            temperature=0.2, max_tokens=max_tokens, timeout=timeout
        )
        _content = completion.choices[0].message.content or ""
        # 【R98續112新增，總指揮官反映nemotron-3.5-content-safety這種內容
        # 安全分類器混進候選名單、只回「User Safety: safe」被誤判成功的
        # 事故】discover_nim_models()的exclude關鍵字已經補上防護，但這裡
        # 加第二道防線：真正的四段式戰略分析不可能太短，如果回應短到不像
        # 是分析(而像是分類器的單行判定)，當成這個模型不適用，讓外層換
        # 下一個候選，不要把這種牛頭不對馬嘴的回應包裝成「推演成功」。
        if len(_content.strip()) < 80:
            raise ValueError(f"回應過短({len(_content.strip())}字)，疑似非聊天/分析類模型"
                            f"(如內容安全分類器)，不是有效的分析結果")
        return f"【{model_id.split('/')[-1]} 提供分析】\n\n{_content}"

    errors = []
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=len(models_to_try))
    future_to_model = {executor.submit(_try_one_model, m): m for m in models_to_try}
    try:
        for future in concurrent.futures.as_completed(future_to_model):
            model_id = future_to_model[future]
            short = model_id.split('/')[-1]
            try:
                result = future.result()
                executor.shutdown(wait=False, cancel_futures=True)
                return True, result
            except Exception as e:
                emsg = str(e).lower()
                if '401' in emsg or 'unauthorized' in emsg or 'invalid api key' in emsg:
                    errors.append(f"{short}: API金鑰無效或未授權")
                elif '404' in emsg or 'not found' in emsg or 'does not exist' in emsg:
                    errors.append(f"{short}: 模型不存在(已下架)")
                elif '429' in emsg or 'rate' in emsg or 'quota' in emsg:
                    errors.append(f"{short}: 限流/額度不足")
                elif 'timeout' in emsg or 'timed out' in emsg:
                    errors.append(f"{short}: 連線逾時({timeout}s)")
                else:
                    errors.append(f"{short}: {str(e)[:40]}")
                continue
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    return False, ("全部模型都無法使用，逐一狀態：\n- " + "\n- ".join(errors))


def get_fm_real_quota_status():
    """
    【R97新增，見開發歷程.md「候選池rate_limited排查」章節】上面
    get_fm_quota_status()的估計值原本文件寫「FinMind沒有官方即時查額度
    端點」——這是過時的認知，查證後FinMind其實有官方端點：
    GET https://api.web.finmindtrade.com/v2/user_info
    回傳 user_count(真實已用次數) 跟 api_request_limit(真實上限)，是
    FinMind伺服器端的真實數字，不是本工具自己回推的估計值。

    【R97續1修復，總指揮官實測回報】第一版只用Authorization: Bearer
    header帶token，結果全部回傳{'msg': 'Token 違法.', 'status': 400}——
    這個查詢本身失敗，卻被誤判成「剩餘額度=0」，直接把整個候選池砍到0檔，
    比沒有這個安全機制還糟（本來只是Stage2會失敗，現在Stage0a都不跑了）。

    【R97續3新發現，總指揮官盤中實測回報】改用_SESSION(帶正常瀏覽器UA)
    之後，這個查詢在排程端(GitHub Actions)還是一樣回'Token 違法'——這
    代表上一版「User-Agent」的診斷是錯的，不是這個原因。新的懷疑方向：
    GitHub Actions執行環境的對外IP是知名雲端機房IP段，FinMind這個帳號
    查詢端點(api.web.finmindtrade.com)很可能對雲端機房IP有額外的風控/
    封鎖規則，跟一般的資料查詢端點(api.finmindtrade.com，排程一直用
    這個都正常)是不同等級的防護。總指揮官的瀏覽器測試是從一般家用/
    公司網路IP發出，不會被同一套規則擋到。這個假設同樣沒辦法在這個
    沙盒環境驗證（打不到該網域），但已經是第二次不同排查方向都指向
    「排程端這個特定端點被擋，其他端點都正常」這個共同現象。

    這裡修兩個問題：
    1. 認證方式：token當查詢字串參數（params={'token': token}），不是
       Authorization header，這是全專案目前唯一驗證過真的能用的認證
       方式，不再自己另外猜一種。header方式先留著當備援嘗試，兩種都
       失敗才真的判定查不到。
    2. 【最關鍵】查詢失敗時回傳total_remaining=None（不是0），代表「不知道，
       不是真的沒額度」——呼叫端看到None要退回原本的容量設定正常跑，
       不能把「安全機制本身故障」跟「額度真的用完」混為一談。安全機制
       壞掉的正確處理方式是「退回沒有這層防護之前的行為」，不是「假設
       最壞情況把整個流程砍光」。
    """
    tokens = list(_FM_TOKENS)
    result = {"tokens": [], "total_remaining": None}
    _any_success = False
    for t in tokens:
        used = limit = None
        _last_note = ""
        # 【R97續2修復，總指揮官這輪抓到根本原因】前兩版失敗的真正原因
        # 找到了，跟認證方式（query param vs Bearer header）完全無關——
        # 是這裡用了最原始的requests.get()，沒有帶正常瀏覽器身分
        # (User-Agent)。全專案其他所有FinMind請求都是用_SESSION發送
        # （_SESSION = get_safe_session()，帶GOV_HEADERS這組瀏覽器UA），
        # 只有這個函式當初漏掉，直接用裸的requests.get()——FinMind這個
        # 帳號查詢端點很可能把「看起來像程式自動發送、沒有正常UA」的
        # 請求擋下來，回傳一個誤導性的「Token 違法」，讓人誤以為是token
        # 或認證方式的問題，實際上是被當機器人擋掉。總指揮官用瀏覽器測試
        # 會成功，正是因為瀏覽器本來就有正常UA。改用_SESSION後跟其他
        # 所有FinMind呼叫用同一套身分，理論上就能拿到真實額度數字。
        for _mode, _kwargs in [
            ("query_param", {"params": {"token": t}}),
            ("bearer_header", {"headers": {"Authorization": f"Bearer {t}"}}),
        ]:
            try:
                resp = _SESSION.get("https://api.web.finmindtrade.com/v2/user_info",
                                    timeout=6, **_kwargs)
                data = resp.json()
                used = data.get("user_count")
                limit = data.get("api_request_limit")
                if used is not None and limit is not None:
                    break   # 這個模式成功了，不用再試下一種
                _last_note = f"{_mode}回應格式異常：{data}"
            except Exception as e:
                _last_note = f"{_mode}查詢失敗：{type(e).__name__}: {e}"
        if used is not None and limit is not None:
            remaining = max(0, limit - used)
            result["tokens"].append({"used": used, "limit": limit, "remaining": remaining})
            result["total_remaining"] = (result["total_remaining"] or 0) + remaining
            _any_success = True
        else:
            result["tokens"].append({"used": None, "limit": None, "remaining": None,
                                     "note": _last_note})
    if not _any_success:
        print(f"[FinMind真實額度查詢] 所有token都查詢失敗，這個安全機制本身暫時失效"
              f"（不代表額度真的用完）。詳情：{[t.get('note') for t in result['tokens']]}")
    return result


def sb_fetch_all(make_query, page_size=1000, max_rows=500000):
    """【2026-10-07】PostgREST 單次最多回 1000 列，沒分頁的 .execute() 在資料超過 1000 列後會「默默少算」
    （勝率報表、夜間分析、持倉市值快照都曾中招）。這個共用函式用 .range() 迴圈取完整資料。

    make_query：不帶參數、每次回傳「全新」查詢物件的函式（含 select/eq 等條件，需有穩定排序，例如 .order("id")），
                例如 lambda: sb.table("system_portfolio").select("a,b").eq("status","closed").order("id")
    回傳 list[dict]。任何一頁失敗直接拋例外（寧可明確失敗，不要回傳不完整資料）。
    """
    out, off = [], 0
    while off < max_rows:
        page = make_query().range(off, off + page_size - 1).execute().data or []
        out.extend(page)
        if len(page) < page_size:
            break
        off += page_size
    return out


def _tg_notify(msg):
    """【2026-10-05 修】check_api_key_usage_anomaly 原本呼叫 warroom_core 內不存在的 notify_telegram，
    NameError 被 except 吞掉 → 金鑰用量暴增的警訊從來沒推播出去。這裡提供共用層自己的最小推播（讀環境變數，失敗不拋例外）。
    【2026-10-07】改走 tg_send（超長自動分段 + 重試）。"""
    if not os.environ.get("TELEGRAM_BOT_TOKEN", "") or not os.environ.get("TELEGRAM_CHAT_ID", ""):
        print("⚠️ Telegram 推播已跳過：TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID 未設定")
        return False
    try:
        from tg_send import send_telegram
        ok, details = send_telegram(msg)
        if not ok:
            print(f"❌ Telegram 推播失敗：{[d for d in details if not d.get('ok')][:3]}")
        return ok
    except Exception as e:  # noqa: BLE001
        print(f"❌ Telegram 推播失敗：{type(e).__name__}: {e}")
        return False


def check_api_key_usage_anomaly(sb):
    """
    【R98續31新增，總指揮官方向：金鑰使用量異常監控——防範類似Zeabur
    環境變數外洩事件（2026-08-27，攻擊者取得平台內部憑證、讀取大量
    使用者專案的環境變數，AI服務金鑰遭盜用額度）】

    設計思路：如果Streamlit Cloud/GitHub這類我們託管secrets的平台哪天
    也發生類似事件，第一個能察覺的訊號通常是「額度消耗速度異常」——
    正常情況下我們自己的排程/網頁互動會產生穩定、可預期的用量模式，
    如果被盜用，短時間內用量會不正常暴衝。這支函式定期記錄FinMind的
    真實額度（get_fm_real_quota_status()，官方伺服器端數字，不是我們
    自己回推的估計值），累積歷史後比對「這次距離上次查詢，用量增加
    了多少」，超過合理範圍就發Telegram警訊。

    【範圍限制，誠實揭露】目前只有FinMind有這種官方「真實已用次數」
    查詢端點，Finnhub/永豐金Shioaji/NVIDIA都沒有對應的查詢機制，這支
    函式目前只能防護FinMind這一個資料源，不是全金鑰通用的防護網。
    且get_fm_real_quota_status()這個端點本身在GitHub Actions環境有
    已知的間歇性失敗問題(雲端機房IP風控)，查詢失敗時這裡不會誤判成
    異常，只會誠實跳過這次記錄。

    THRESHOLD：兩次查詢之間，如果用量增加超過150次(FinMind單一帳號
    每小時上限是600次，一天24小時最多14400次——150次是刻意抓得比較
    敏感的門檻，寧可偶爾誤報也不要漏掉真正的異常，誤報的代價只是
    多看一次Telegram訊息，漏掉的代價可能是金鑰被盜用很久才發現)。
    """
    try:
        status = get_fm_real_quota_status()
    except Exception as e:
        print(f"[金鑰異常監控] get_fm_real_quota_status()呼叫失敗，本次跳過："
              f"{type(e).__name__}: {e}")
        return

    if not status.get("tokens"):
        return

    now_iso = datetime.now(TAIPEI_TZ).isoformat()
    for idx, tok in enumerate(status["tokens"]):
        used = tok.get("used")
        limit = tok.get("limit")
        label = f"帳號{idx + 1}"
        if used is None:
            # 查詢本身失敗(已知的雲端IP風控問題)，誠實跳過，不記錄、
            # 不誤判成異常。
            continue
        try:
            # 找這組帳號最近一筆歷史紀錄，比對用量增加幅度。
            prev_res = (sb.table("api_key_usage_snapshot").select("used_count,checked_at")
                       .eq("source", "finmind").eq("token_label", label)
                       .order("checked_at", desc=True).limit(1).execute())
            prev_rows = prev_res.data or []
            if prev_rows:
                prev_used = prev_rows[0].get("used_count")
                prev_time = prev_rows[0].get("checked_at")
                if prev_used is not None and used < prev_used:
                    # 用量比上次還低，代表FinMind那邊的滾動時窗已經重置過
                    # 一輪(正常現象，額度是每小時滾動)，不是異常，不用比對。
                    pass
                elif prev_used is not None and (used - prev_used) > 150:
                    _msg = (f"⚠️ 金鑰用量異常監控：FinMind {label} 用量從上次查詢"
                           f"({prev_time})的{prev_used}次，暴增到這次的{used}次"
                           f"（單次區間增加{used - prev_used}次，超過150次的警戒門檻）。"
                           f"可能是排程本身密集運算導致(先確認今天有沒有在跑大量掃描"
                           f"任務)，也可能代表金鑰被盜用，建議確認是否需要撤銷重發。")
                    print(f"[金鑰異常監控] {_msg}")
                    try:
                        _tg_notify(_msg)
                    except Exception:
                        pass
            # 不管有沒有觸發警訊，都記錄這次的快照，累積歷史供下次比對。
            sb.table("api_key_usage_snapshot").insert({
                "checked_at": now_iso, "source": "finmind", "token_label": label,
                "used_count": used, "limit_count": limit,
            }).execute()
        except Exception as e:
            print(f"[金鑰異常監控] {label} 處理失敗(不影響其他帳號繼續)："
                  f"{type(e).__name__}: {e}")


def _finmind_get_once(url, params, max_retries=3, timeout=6):
    """單一憑證的請求（含重試）。憑證輪替由 _finmind_get 負責。"""
    last_reason, last_detail = "unknown", ""
    for attempt in range(max_retries):
        try:
            _fm_log_usage(params.get('token', ''))   # 不論成敗，送出就算一次額度
            res = _SESSION.get(url, params=params, timeout=timeout)
            if res.status_code == 429:
                last_reason, last_detail = "rate_limited", "HTTP 429"
                time.sleep(1.5 * (attempt + 1))
                continue
            if res.status_code == 403 and 'ip banned' in (res.text or '').lower():
                # 【2026-10-12】IP 被 FinMind 暫時封鎖：設定全站冷卻，立刻停止（繼續送只會延長封鎖）
                global _FM_IP_BANNED_UNTIL
                _FM_IP_BANNED_UNTIL = time.time() + _FM_IP_BAN_SECONDS
                raise FinMindAPIError('ip_banned', 'HTTP 403 ip banned（FinMind 自動封鎖 30 分鐘）')
            if res.status_code == 402:
                # 【2026-10-12】官方：超過會員等級上限回 402。不在同一組憑證重試，交給外層換下一組。
                raise FinMindAPIError('rate_limited', 'HTTP 402 額度用盡')
            if res.status_code in (401, 403):
                # 【R95/R56新增】401/403代表這組憑證被拒絕，直接標記
                # permission_denied不重試，讓外層立刻換下一組；非200時
                # 解析回應內容比對付費限定關鍵字，同樣歸類成permission_denied。
                _body_text = res.text or ''
                _body_preview = _body_text[:200].replace('\n', ' ')
                try:
                    _err_payload = res.json()
                    _err_msg = str(_err_payload.get('msg', ''))
                    _err_m = _err_msg.lower()
                    if ('sponsor' in _err_m or 'backer' in _err_m or 'permission' in _err_m
                            or 'not allow' in _err_m or 'upgrade' in _err_m
                            or 'level is free' in _err_m or '權限' in _err_msg):
                        raise FinMindAPIError('permission_denied', f"HTTP {res.status_code}：{_err_msg}")
                except (ValueError, KeyError):
                    pass   # body不是預期的JSON格式，退回下面的通用http_error處理
                last_reason, last_detail = "http_error", f"HTTP {res.status_code}：{_body_preview}"
                time.sleep(0.8 * (attempt + 1))
                continue
            payload = res.json()
            if payload.get('msg') != 'success':
                msg = str(payload.get('msg', ''))
                _m = msg.lower()
                # 先判斷「方案權限不足」，再判斷「額度用盡」。兩者都可能回
                # 200＋msg，但意義完全不同：權限不足再等也沒用。
                if ('sponsor' in _m or 'backer' in _m or 'permission' in _m
                        or 'not allow' in _m or 'upgrade' in _m or '權限' in msg):
                    raise FinMindAPIError('permission_denied', msg)
                # "Token is illegal."（token本身失效/格式錯誤/被撤銷）跟
                # permission_denied用同一個分類，因為處理方式一樣：換一組
                # 憑證可能就通了，不用在原地重試。
                if 'illegal' in _m or 'invalid' in _m:
                    raise FinMindAPIError('permission_denied', msg)
                # FinMind 的額度用盡有時是 200 + msg，不是 429
                if 'limit' in _m or '402' in msg:
                    raise FinMindAPIError('rate_limited', msg)
                last_reason, last_detail = "api_rejected", msg
                if 400 <= res.status_code < 500:
                    # 【2026-10-12｜IP 封鎖政策】4xx 是請求本身的問題，重送只會累積錯誤請求，直接回報不重試
                    raise FinMindAPIError('api_rejected', f"HTTP {res.status_code}：{msg}")
                time.sleep(0.8 * (attempt + 1))
                continue
            if not payload.get('data'):
                raise FinMindAPIError('empty_data', 'API 回傳成功但 data 為空')
            return payload
        except FinMindAPIError:
            raise
        except requests.exceptions.Timeout:
            last_reason, last_detail = "timeout", f"逾時 {timeout}s"
            time.sleep(0.8 * (attempt + 1))
        except requests.exceptions.RequestException as e:
            last_reason, last_detail = "connection_error", str(e)
            time.sleep(0.8 * (attempt + 1))
    raise FinMindAPIError(last_reason, last_detail)


def _finmind_get(url, params, max_retries=3, timeout=6):
    """
    FinMind 請求入口——真正把「多帳號額度輪替」接上。呼叫端傳進來的 token
    一律忽略，由這裡依序試 token1 → token2 → ... → 訪客額度（不帶 token），
    任一組被判定額度用盡就標記冷卻並自動換下一組。

    【R49 修復】原本只有「額度用盡」和「權限不足」才換下一組，「逾時/連線
    失敗/HTTP錯誤」被歸類成「跟帳號無關的問題，換帳號也一樣」直接放棄——
    這個假設是錯的。實測發現：TaiwanStockInfo這種大型批次端點，某一組
    憑證的那次請求逾時，不代表FinMind伺服器本身掛了，換一組憑證（等於
    重新建立一次連線）常常就通了。原本的設計等於「帳號1一逾時就整組放棄，
    帳號2跟訪客額度形同虛設、永遠不會被試到」——這正是族群輪動熱力圖
    一直顯示「TaiwanStockInfo 未回應」、但額度狀態卻只看到帳號1有用量、
    帳號2跟訪客始終0次的根本原因。現在逾時/連線問題也會換下一組再試，
    只有「查無資料」（empty_data，資料本身就是不存在，換帳號不會生出資料）
    維持原樣直接回報，不浪費額度重試。

    【R97續18修復，總指揮官指出「改一個地方其他地方沒改」——這裡是根本
    修法】上一輪只在calculate_signals_worker的股價K棒這一個FinMind呼叫點
    加了「額度已知用盡就跳過」的判斷，但一支戰卡背後還有法人買賣超/融資
    融券/月營收/大戶持股等至少5、6個獨立的FinMind呼叫，全部沒補到——
    這正是總指揮官擔心的那種「東修西漏」。與其在每個呼叫端各自加一次
    判斷（未來新增呼叫端還是會漏），這裡直接在全站唯一的FinMind請求
    入口統一擋——is_finmind_likely_exhausted()判斷「目前設定的所有token
    最近都被標記過額度用盡」時，代表接下來不管是這裡的哪一組憑證，重試
    也幾乎確定會一樣失敗（這不是猜測，是根據這個process自己剛剛真實
    觀察到的結果），直接快速失敗，不再對已知會失敗的請求跑完整輪N組
    憑證×max_retries次重試——不管呼叫端是哪個功能、要不要"正確性優先"，
    對「已知會失敗」的請求硬等都沒有意義，唯一的差別只是等更久還是
    等更短，所以在這個共用入口統一處理是安全的，也不用要求以後每個
    新的呼叫端自己記得加判斷。
    """
    if time.time() < _FM_IP_BANNED_UNTIL:
        raise FinMindAPIError('ip_banned', f"FinMind IP 封鎖冷卻中（約 {int(_FM_IP_BANNED_UNTIL - time.time())} 秒後解除），不送出請求")
    if is_finmind_likely_exhausted():
        raise FinMindAPIError('rate_limited',
                              '所有已設定的FinMind憑證最近都被判定額度用盡（15分鐘冷卻中），'
                              '直接快速失敗，不浪費時間對已知會失敗的請求跑完整輪重試。')
    _dk = _fm_dataset_key(params, url)
    _deny_until = _FM_DATASET_DENIED.get(_dk, 0.0)
    if time.time() < _deny_until:
        raise FinMindAPIError('permission_denied',
                              f"帳號等級不足的資料集 {_dk[0]}（已確認被 FinMind 拒絕，約 "
                              f"{int((_deny_until - time.time()) / 60)} 分鐘內不再送出請求，避免累積 4xx 被封 IP）")
    base = {k: v for k, v in params.items() if k != 'token'}
    last_exc = None
    for cred in _fm_token_chain():
        p = dict(base)
        if cred:
            p['token'] = cred
        try:
            return _finmind_get_once(url, p, max_retries=max_retries, timeout=timeout)
        except FinMindAPIError as e:
            if e.reason == 'rate_limited':
                _fm_mark_exhausted(cred)   # 標記冷卻並把索引推到下一組
                last_exc = e
                continue
            if e.reason == 'permission_denied':
                # 【R56新增】權限不足分兩種：token本身失效(標記冷卻)，
                # vs 這個資料集要更高付費方案(不冷卻，其他資料集可能還通)。
                _detail_lower = (e.detail or '').lower()
                if any(m in _detail_lower for m in _FM_LEVEL_DENIED_MARKERS):
                    # 等級不足：換哪一組憑證都一樣（兩組都是 Free），立刻停止並冷卻整個資料集
                    _FM_DATASET_DENIED[_dk] = time.time() + _FM_DATASET_DENY_SECONDS
                    raise
                # 【R95新增】401/403同樣屬於「這組憑證本身壞了」，一併
                # 標記冷卻，避免壞憑證之後每次呼叫都重試一次白白等待。
                if 'illegal' in _detail_lower or 'invalid' in _detail_lower or 'http 401' in _detail_lower or 'http 403' in _detail_lower:
                    _fm_mark_exhausted(cred)
                last_exc = e
                continue
            if e.reason in ('timeout', 'connection_error', 'http_error'):
                # 【R49】這組憑證這次連線逾時/失敗，不代表換一組也會一樣——
                # 換下一組再試一次，真的所有憑證都連不上才放棄。
                last_exc = e
                continue
            raise                          # empty_data：資料本身不存在，換帳號無意義
    raise last_exc if last_exc else FinMindAPIError('unknown', '所有憑證皆無法取得資料')


# ==============================================================================
# 二、核心常數（單一來源，網頁版與排程版都從這裡讀）
# ==============================================================================
# 防守線=MA5-此倍數×ATR，維持0.5（1.5已明確否決，見開發歷程.md）。
DEF_LINE_ATR_MULT = 0.5

# 【R97續14新增】股本快取有效期（天）——股本只有增資/減資才會變，180天
# 已涵蓋絕大多數股票一年最多1-2次增減資的頻率，不需要像價量資料一樣頻繁更新。
SHARES_CACHE_TTL_DAYS = 180
# 【R97續14新增】股本抓取失敗後的退避天數——最近試過失敗的symbol，這段
# 期間內不再重打FinMind，避免額度被同一批已知抓不到的股票反覆浪費，
# 留給backfill_shares_outstanding階段慢慢補（那個階段沒有這層退避限制）。
SHARES_ATTEMPT_BACKOFF_DAYS = 3

# 大盤破20MA時的防守線縮緊倍數（R38規劃：0.5→0.35，等比例對應規格書原本
# 建議的1.5→1.0的縮緊比例），R43三層風控引擎會用到，先在這裡定義好。
DEF_LINE_ATR_MULT_TIGHTENED = 0.35

# 常見券商分點清單（籌碼校正/隔日沖標記共用），下拉選單用
COMMON_BROKER_BRANCHES = [
    "凱基-台北", "凱基-信義", "凱基-松山", "元大-台北", "元大-桃園",
    "富邦-新店", "富邦-建成", "國泰-敦南", "國泰-中和",
    "群益金鼎-三重", "永豐金-建成", "永豐金-中山",
    "統一-嘉義", "統一-南屯", "新光", "國票-敦北",
    "花旗環球", "港商麥格理", "摩根士丹利", "美林", "瑞銀",
    "香港上海匯豐", "台灣摩根大通", "美商高盛",
]

# 【V160 R41 新增】社群長期追蹤的隔日沖分點名單（最後更新2026-07-24，
# 需定期維護）。同一分點底下客戶眾多，設計成警示降級而非一票否決。
DAY_TRADER_BROKERS = [
    "凱基-台北", "凱基-松山", "凱基-信義", "凱基-板橋", "凱基-城中",
    "元大-土城永寧",
    "群益金鼎-大安",
    "國泰-敦南",
    "康和-永和",
    "美林", "港商野村", "摩根大通",   # DJ 名稱為「摩根大通」（舊名單寫「台灣摩根大通」會對不上）
]


def check_day_trader_alert(top_buyer_broker, dynamic_brokers=None):
    """
    檢查買超第一名的分點是不是已知隔日沖名單裡的分點。

    top_buyer_broker：買超金額/張數最高的那個分點名稱（字串）。這個資料
    目前只能來自手動輸入的5大券商，或分點CSV上傳解析，R98之後broker_flows
    全市場化（持倉+雷達+波段+當沖+週轉率宇宙聯集）之後，批次掃描也能拿到
    這個資料了，不再侷限於手動查證單檔。

    【R98新增】dynamic_brokers：由compute_overnight_flip_dealer_stats()
    統計出的動態隔日沖慣犯清單（dict，key是券商名稱），與DAY_TRADER_BROKERS
    靜態名單取聯集判斷。None時純用靜態名單，向下相容既有呼叫端。

    回傳 True/False。沒有提供分點名稱時（None或空字串）回 False——
    沒有資料就不觸發警示，不會亂猜。
    """
    if not top_buyer_broker:
        return False
    if any(known in top_buyer_broker for known in DAY_TRADER_BROKERS):
        return True
    if dynamic_brokers:
        return any(known in top_buyer_broker for known in dynamic_brokers)
    return False


def compute_overnight_flip_dealer_stats(sb, lookback_days=180, min_repeat_count=3,
                                          min_flip_ratio=0.5):
    """
    【R98新增，總指揮官方案二拍板：隔日沖慣犯券商名單改動態統計版】

    背景：DAY_TRADER_BROKERS是社群長期追蹤的手動名單，需要定期人工維護、
    容易過時。這支函式改用戰情室自己累積的broker_flows歷史資料（R98已
    延長保留期至365天），統計出「哪些券商分點對特定股票有『今日大量買超、
    隔日轉為大量賣超』重複出現」的行為模式，作為動態版隔日沖慣犯名單的
    資料來源。

    判定邏輯：對每個(symbol, broker_name)組合，取該券商在該股票近
    lookback_days天內所有log_date紀錄，依日期排序後檢查「相鄰兩筆紀錄中，
    前一筆buy_shares>0 且 後一筆sell_shares / 前一筆buy_shares >=
    min_flip_ratio」的次數（這裡的「相鄰」是指broker_flows裡該symbol+
    broker組合實際有記錄的相鄰交易日，不是嚴格的日曆連續日——broker_flows
    本身只存前15大買超/賣超，中間如果某天該券商沒排進前15大，會被跳過，
    這是資料來源本身的限制，不是這支函式的bug）。

    累加所有symbol後，依broker_name分組，repeat_count達到min_repeat_count
    才列入回傳結果（避免單一巧合事件被誤判成慣犯模式）。

    回傳 dict: {broker_name: {"repeat_count": N, "avg_flip_ratio": X,
                                "symbols_involved": [...]}}，
    依repeat_count由高到低排序。資料不足或查詢失敗時回傳空dict（誠實回報，
    不假裝有統計結果）。
    """
    cutoff = (datetime.now(TAIPEI_TZ) - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    try:
        rows = (sb.table("broker_flows")
                .select("symbol, log_date, broker_name, buy_shares, sell_shares")
                .gte("log_date", cutoff).execute().data or [])
    except Exception as e:
        print(f"[隔日沖動態統計] 讀取broker_flows失敗：{type(e).__name__}: {e}")
        return {}
    if not rows:
        print("[隔日沖動態統計] broker_flows近期無資料，可能是365天留存剛上線、"
              "資料還在累積中，暫時無法產生動態名單（不影響靜態DAY_TRADER_BROKERS繼續運作）。")
        return {}

    df = pd.DataFrame(rows)
    df["log_date"] = pd.to_datetime(df["log_date"])
    flip_events = []
    for (_symbol, _broker), g in df.groupby(["symbol", "broker_name"]):
        g = g.sort_values("log_date").reset_index(drop=True)
        for i in range(len(g) - 1):
            buy_today = g.loc[i, "buy_shares"]
            sell_next = g.loc[i + 1, "sell_shares"]
            if buy_today and buy_today > 0 and sell_next and sell_next > 0:
                ratio = sell_next / buy_today
                if ratio >= min_flip_ratio:
                    flip_events.append({
                        "broker_name": g.loc[i, "broker_name"],
                        "symbol": g.loc[i, "symbol"],
                        "flip_ratio": ratio,
                    })
    if not flip_events:
        return {}

    ev_df = pd.DataFrame(flip_events)
    stats = {}
    for broker, g in ev_df.groupby("broker_name"):
        if len(g) >= min_repeat_count:
            stats[broker] = {
                "repeat_count": int(len(g)),
                "avg_flip_ratio": round(float(g["flip_ratio"].mean()), 2),
                "symbols_involved": sorted(g["symbol"].unique().tolist()),
            }
    return dict(sorted(stats.items(), key=lambda x: x[1]["repeat_count"], reverse=True))


def classify_overnight_flip_dealer_tier(repeat_count):
    """
    【R98新增】把compute_overnight_flip_dealer_stats()算出的repeat_count
    分成兩級，供UI呈現與外部呼叫端判斷信心程度用，門檻可之後依實際資料
    分布校準（這裡先用協商過的起始值，不是隨便訂的）：
      repeat_count >= 8：核心慣犯（高信心）
      repeat_count >= 3：疑似慣犯（觀察中，這也是compute_overnight_flip_
                          dealer_stats()本身min_repeat_count=3的下限）
    """
    if repeat_count >= 8:
        return "核心慣犯"
    return "疑似慣犯"


_DYNAMIC_DAY_TRADER_CACHE = {"data": None, "fetched_at": None}
_DYNAMIC_DAY_TRADER_CACHE_TTL_SEC = 600  # 10分鐘內重複呼叫不重新查表，一般網頁單次session內夠用


def get_dynamic_day_trader_brokers(sb):
    """
    【R98新增】讀取overnight_flip_dealers表（由stage_overnight_flip_dealer_
    stats()每週更新），回傳{broker_name: tier}的dict，供呼叫端傳給
    check_day_trader_alert(top_buyer_broker, dynamic_brokers=...)使用。

    帶簡單的進程內記憶體快取（10分鐘TTL），避免同一次網頁瀏覽session裡
    每次畫面渲染都重新查一次表——這張表本來就是每週才更新一次，10分鐘內
    重複讀完全不影響即時性。

    表不存在、查詢失敗、或資料還沒累積出來時，回傳空dict（誠實回報，
    呼叫端會自動退回純靜態DAY_TRADER_BROKERS判斷，不會因為這裡失敗而
    連靜態名單都判斷不了——check_day_trader_alert的dynamic_brokers參數
    本來就是可選的疊加，不是取代）。
    """
    now = datetime.now(TAIPEI_TZ)
    _cached = _DYNAMIC_DAY_TRADER_CACHE
    if (_cached["data"] is not None and _cached["fetched_at"] is not None
            and (now - _cached["fetched_at"]).total_seconds() < _DYNAMIC_DAY_TRADER_CACHE_TTL_SEC):
        return _cached["data"]
    try:
        rows = sb.table("overnight_flip_dealers").select("broker_name, tier").execute().data or []
        result = {r["broker_name"]: r.get("tier", "疑似慣犯") for r in rows}
    except Exception as e:
        print(f"[隔日沖動態名單] 讀取overnight_flip_dealers失敗（退回純靜態名單）："
              f"{type(e).__name__}: {e}")
        result = {}
    _DYNAMIC_DAY_TRADER_CACHE["data"] = result
    _DYNAMIC_DAY_TRADER_CACHE["fetched_at"] = now
    return result


def compute_day_trader_ratio_from_broker_flows(sb, symbol, log_date, dynamic_brokers=None):
    """
    【R98新增，總指揮官指示：隔日沖佔比欄位自動化】取材CMoney「隔日沖主力
    鎖股」方法論的「佔成交量比重(%)」概念——原本只有手動上傳CSV才能算
    (analyze_broker_csv的day_trader_pct，見dashangdao.py)，現在broker_flows
    範圍已擴大(持倉+雷達+波段+當沖+週轉率宇宙)+保留期365天，直接是現成
    的統計結果，改用批次資料算，不用再手動上傳CSV。

    邏輯：查broker_flows裡該symbol在log_date這天的全部分點紀錄（注意：
    broker_flows只存前15大買超+前15大賣超，不是全市場成交量，所以這裡
    算的是「隔日沖分點買超佔『前15大買超分點合計買超』的比重」，不是
    佔『當日總成交量』的比重——跟CMoney原版定義(佔當日總成交量比重)有
    細微差異，這裡如實揭露這個差異，UI呈現時需要標註清楚，避免使用者
    誤以為兩者是同一個基準（R62誠實顯示原則）。

    隔日沖分點判定：命中DAY_TRADER_BROKERS靜態名單 或 dynamic_brokers
    動態名單（由get_dynamic_day_trader_brokers()取得，選填，None時只用
    靜態名單）。

    回傳 dict：{day_trader_buy, total_buy_top15, ratio_pct, matched_brokers}。
    查無資料或該日該股沒有broker_flows紀錄時，ratio_pct回傳None（誠實
    回報，不是0——0代表「有資料、確認佔比是0」，None代表「沒資料可算」，
    兩者語意不同）。
    """
    try:
        rows = (sb.table("broker_flows").select("broker_name, buy_shares")
                .eq("symbol", symbol).eq("log_date", log_date).execute().data or [])
    except Exception as e:
        print(f"[隔日沖佔比] {symbol} {log_date} 查詢broker_flows失敗：{type(e).__name__}: {e}")
        return {"day_trader_buy": None, "total_buy_top15": None, "ratio_pct": None,
                "matched_brokers": []}
    if not rows:
        return {"day_trader_buy": None, "total_buy_top15": None, "ratio_pct": None,
                "matched_brokers": []}

    total_buy = sum(int(r.get("buy_shares") or 0) for r in rows)
    matched = []
    day_trader_buy = 0
    for r in rows:
        broker = r.get("broker_name", "")
        buy = int(r.get("buy_shares") or 0)
        if buy <= 0:
            continue
        is_match = any(known in broker for known in DAY_TRADER_BROKERS)
        if not is_match and dynamic_brokers:
            is_match = any(known in broker for known in dynamic_brokers)
        if is_match:
            matched.append(broker)
            day_trader_buy += buy

    ratio_pct = round(day_trader_buy / total_buy * 100, 2) if total_buy > 0 else None
    return {"day_trader_buy": day_trader_buy, "total_buy_top15": total_buy,
            "ratio_pct": ratio_pct, "matched_brokers": matched}


BROKER_MAX_AGE_DAYS = 4   # 分點資料超過這麼多個日曆天沒更新，就不再拿來評分（週末＋1 個休市日仍算新鮮）


def is_broker_date_fresh(log_date, today=None, max_age_days=None):
    """【2026-10-16】分點最新一天太舊就回 False，讓「買賣家數差」因子靜默跳過，不再拿一週前的資料當今天的籌碼。
    log_date 可為 'YYYY-MM-DD' 字串或 date；解析失敗視為不新鮮。"""
    from datetime import date as _d, datetime as _dt
    lim = BROKER_MAX_AGE_DAYS if max_age_days is None else max_age_days
    try:
        d = _dt.strptime(str(log_date)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return False
    t = today
    if t is None:
        t = _dt.now(TAIPEI_TZ).date()
    elif isinstance(t, _dt):
        t = t.date()
    return 0 <= (t - d).days <= lim


def compute_buyer_seller_branch_diff_proxy(sb, symbol, log_date):
    """
    【R98新增，總指揮官指示：買賣家數差代理指標】取材CMoney「主力狂收
    噴發股」/「主力能量匿藏股」方法論的核心指標「買賣家數差」——原版
    定義是「當天買進這檔股票的帳戶數 − 賣出這檔股票的帳戶數」，買家數
    <賣家數代表籌碼集中在少數帳戶手中(少數大戶買、多數散戶賣)，是主力
    吸籌的訊號。

    【重要，R62誠實顯示原則】這是「代理指標」不是「真版本」：broker_flows
    架構上只存前15大買超+前15大賣超分點(HiStock頁面本身的限制)，沒有
    全市場帳戶數資料，無法算出CMoney原版定義的真正買賣「帳戶數」差。
    這裡改用「前15大分點裡，買超為正的分點『家數』− 賣超為正的分點
    『家數』」當代理指標——概念類似但基準完全不同(分點家數 vs 帳戶數，
    分點底下可能有數百個帳戶)，數值不可直接跟CMoney原版定義比較，只能
    看方向性(負值=分點集中買、正值=分點分散賣，跟原版邏輯同方向)。

    回傳 dict：{buyer_branch_count, seller_branch_count, diff_proxy,
    is_concentrated_proxy}。diff_proxy < 0 時 is_concentrated_proxy=True
    （買超分點家數少於賣超分點家數，代理判定為籌碼集中）。查無資料時
    全部欄位回傳None（誠實回報，不是0——見同模組其他函式的一致慣例）。
    """
    try:
        rows = (sb.table("broker_flows").select("broker_name, buy_shares, sell_shares")
                .eq("symbol", symbol).eq("log_date", log_date).execute().data or [])
    except Exception as e:
        print(f"[買賣家數差代理] {symbol} {log_date} 查詢broker_flows失敗：{type(e).__name__}: {e}")
        return {"buyer_branch_count": None, "seller_branch_count": None,
                "diff_proxy": None, "is_concentrated_proxy": None}
    if not rows:
        return {"buyer_branch_count": None, "seller_branch_count": None,
                "diff_proxy": None, "is_concentrated_proxy": None}

    buyer_count = sum(1 for r in rows if (int(r.get("buy_shares") or 0)
                                          - int(r.get("sell_shares") or 0)) > 0)
    seller_count = sum(1 for r in rows if (int(r.get("buy_shares") or 0)
                                           - int(r.get("sell_shares") or 0)) < 0)
    diff_proxy = buyer_count - seller_count
    return {"buyer_branch_count": buyer_count, "seller_branch_count": seller_count,
            "diff_proxy": diff_proxy, "is_concentrated_proxy": bool(diff_proxy < 0)}


# ==============================================================================
# 三、技術指標純計算（不需要任何快取，不牽涉外部連線）
# ==============================================================================
def safe_float(val):
    """
    【R97搬進共用模組】原本只在warroom_v160.py，候選池篩選(排程端)算
    週轉率/成交值排行時也需要用同一份，搬進來共用，避免兩邊各自維護
    一份同名函式又不小心長歪（這正是本檔案開頭module docstring警告過的
    「同一套邏輯分散維護」問題）。

    【重大修復】V155 的 safe_float 會用 .replace('-', '') 把負號整個刪掉，
    導致證交所 CSV 的「賣超」被寫成「買超」，籌碼方向全面反向。
    這裡改為正確解析正負號與會計括號負值。
    """
    if val is None:
        return 0.0
    try:
        if pd.isna(val):
            return 0.0
    except Exception:
        pass
    s = str(val).strip().upper()
    if s in ('', '-', '--', 'NA', 'N/A', 'NONE', 'NAN'):
        return 0.0
    s = s.replace(',', '').replace(' ', '')
    if s.startswith('(') and s.endswith(')'):   # 會計負值 (1,234)
        s = '-' + s[1:-1]
    m = re.search(r'-?\d+(?:\.\d+)?', s)
    try:
        return float(m.group()) if m else 0.0
    except Exception:
        return 0.0


def fetch_shares_outstanding(symbol, token=None, sb=None, ignore_backoff=False):
    """
    【R97搬進共用模組，原本在warroom_v160.py】取得發行股數，供區間週轉率
    計算用（週轉率 = 區間成交金額 ÷ 市值，市值 = 股價 × 發行股數）。

    用 FinMind `TaiwanStockShareholding`（外資持股表）的
    `NumberOfSharesIssued`（發行股數）欄位——這個資料集是單檔查詢免費
    （跟月營收表同等級，只有「一次拿全市場」才需要付費）。

    回傳最新一筆的發行股數（int）或 None（抓不到時誠實回報，不編造）。

    【R97續8新增，R97續14延長+加失敗退避】sb不為None時，優先查
    stock_shares_outstanding快取表——股本幾乎不會變（只有增資/減資才會動），
    SHARES_CACHE_TTL_DAYS(180天)內的快取直接用，不重打FinMind。

    【R97續14新增，見對話紀錄「smart_money_scan全市場1078檔股本快取風暴」】
    總指揮官實測回報：stage_smart_money_scan掃全市場時，還沒快取過的symbol
    每天都重打一次FinMind，連續撞額度上限，單次執行拖到35分鐘以上。這裡
    加上「失敗退避」——查快取表時，如果shares是空的但last_attempt_at在
    SHARES_ATTEMPT_BACKOFF_DAYS(3天)以內，代表最近才試過失敗，直接回傳
    None跳過這次FinMind呼叫，留給backfill_shares_outstanding階段慢慢補，
    不在smart_money_scan/build_intraday_pool這種常態掃描裡反覆浪費額度。
    不論這次成功或失敗，只要有打FinMind，都會更新last_attempt_at。
    """
    if sb is not None:
        try:
            res = (sb.table("stock_shares_outstanding")
                  .select("shares,updated_at,last_attempt_at").eq("symbol", symbol).execute())
            rows = res.data or []
            if rows:
                _updated = rows[0].get("updated_at", "")
                _age_days = 9999
                try:
                    _updated_dt = datetime.fromisoformat(_updated.replace("Z", "+00:00"))
                    _age_days = (datetime.now(timezone.utc) - _updated_dt).days
                except (ValueError, TypeError):
                    pass
                if _age_days <= SHARES_CACHE_TTL_DAYS and rows[0].get("shares"):
                    _SNAPSHOT_CACHE_STATS["shares_hit"] += 1
                    return int(rows[0]["shares"])
                # 【R97續14】股本是空的，但最近才試過失敗——退避，不重打FinMind
                # （ignore_backoff=True時跳過，供backfill_shares_outstanding階段
                # 強制重試，那個階段的目的就是清掉這些長期缺快取的symbol）
                if not rows[0].get("shares") and not ignore_backoff:
                    _last_attempt = rows[0].get("last_attempt_at", "")
                    _attempt_age_days = 9999
                    try:
                        _attempt_dt = datetime.fromisoformat(_last_attempt.replace("Z", "+00:00"))
                        _attempt_age_days = (datetime.now(timezone.utc) - _attempt_dt).days
                    except (ValueError, TypeError):
                        pass
                    if _attempt_age_days <= SHARES_ATTEMPT_BACKOFF_DAYS:
                        _SNAPSHOT_CACHE_STATS["shares_backoff"] += 1
                        return None
        except Exception as e:
            print(f"[fetch_shares_outstanding] {symbol} 查快取表失敗，"
                  f"退回FinMind：{type(e).__name__}: {e}")
    _SNAPSHOT_CACHE_STATS["shares_miss"] += 1

    def _touch_attempt():
        # 【R97續14】不論成敗都記錄「試過的時間」，供下次退避判斷用。
        if sb is None:
            return
        try:
            sb.table("stock_shares_outstanding").upsert(
                {"symbol": symbol, "last_attempt_at": datetime.now(timezone.utc).isoformat()},
                on_conflict="symbol").execute()
        except Exception as e:
            print(f"[fetch_shares_outstanding] {symbol} 記錄嘗試時間失敗（不影響本次計算）："
                  f"{type(e).__name__}: {e}")

    url = 'https://api.finmindtrade.com/api/v4/data'
    params = {'dataset': 'TaiwanStockShareholding', 'data_id': symbol,
              'start_date': (datetime.now(TAIPEI_TZ) - timedelta(days=30)).strftime('%Y-%m-%d')}
    if token:
        params['token'] = token
    try:
        payload = _finmind_get(url, params, max_retries=2, timeout=8)
        df = pd.DataFrame(payload.get('data', []))
        if df.empty or 'NumberOfSharesIssued' not in df.columns:
            _touch_attempt()
            return None
        df = df.sort_values('date')
        latest = pd.to_numeric(df['NumberOfSharesIssued'], errors='coerce').dropna()
        shares = int(latest.iloc[-1]) if len(latest) else None
        if shares and sb is not None:
            try:
                sb.table("stock_shares_outstanding").upsert(
                    {"symbol": symbol, "shares": shares,
                     "last_attempt_at": datetime.now(timezone.utc).isoformat()},
                    on_conflict="symbol").execute()
            except Exception as e:
                print(f"[fetch_shares_outstanding] {symbol} 寫回快取表失敗（不影響本次計算）："
                      f"{type(e).__name__}: {e}")
        elif not shares:
            _touch_attempt()
        return shares
    except FinMindAPIError as _e:
        print(f"[fetch_shares_outstanding-診斷] {symbol} FinMind抓股本失敗：{type(_e).__name__}: {_e}")
        _touch_attempt()
        return None
    except Exception as _e:
        print(f"[fetch_shares_outstanding-診斷] {symbol} 非預期例外：{type(_e).__name__}: {_e}")
        _touch_attempt()
        return None


def fetch_market_turnover_ranking_with_value():
    """
    【R97搬進共用模組並強化，原本在warroom_v160.py】抓全市場「當日成交值」
    排行。搬進core.py讓候選池篩選(排程端stage_build_intraday_pool)也能
    共用，跟原本fetch_market_turnover_ranking()同一套抓法。

    【強化】原本只回傳代碼清單，這裡改成回傳(code, value)元組清單，讓
    呼叫端可以直接用成交值本身做門檻判斷（例如只留成交值>=某個金額的），
    不用另外再查一次。warroom_v160.py的fetch_market_turnover_ranking()
    改成呼叫這個再取代碼，保持向下相容，不影響既有呼叫端。

    做法：兩支免費官方端點各一次呼叫，各自涵蓋上市/上櫃全部個股：
      上市：TWSE STOCK_DAY_ALL（個股日成交資訊，含成交金額）
      上櫃：TPEx tpex_mainboard_daily_close_quotes（上櫃日收盤行情）
    依成交值由大到小排序回傳。任一邊失敗就只用另一邊，兩邊都失敗回空list。
    """
    ranked = []

    try:
        res = _SESSION.get("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", timeout=8)
        if res.status_code == 200:
            for item in res.json():
                code = str(item.get('Code', '')).strip()
                if len(code) != 4 or not code.isdigit():
                    continue
                val = safe_float(item.get('TradeValue', 0))
                if val > 0:
                    ranked.append((code, val, 'twse'))
    except Exception as e:
        print(f"[成交值排行] 上市端點失敗：{e}")

    try:
        res = _SESSION.get("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
                           timeout=8)
        if res.status_code == 200:
            for item in res.json():
                code = str(item.get('SecuritiesCompanyCode', item.get('Code', ''))).strip()
                if len(code) != 4 or not code.isdigit():
                    continue
                raw = item.get('TradingAmount', item.get('TradeValue', 0))
                val = safe_float(str(raw).replace(',', ''))
                if val > 0:
                    ranked.append((code, val, 'otc'))
    except Exception as e:
        print(f"[成交值排行] 上櫃端點失敗：{e}")

    ranked.sort(key=lambda x: x[1], reverse=True)
    return ranked


def fetch_stock_price_and_value_history(symbol, days_back, token=None, sb=None):
    """
    【R97新增，設計時就整合成一次API call】抓單一個股過去N天的收盤價+
    每日成交金額（Trading_money），一次FinMind TaiwanStockPrice呼叫同時
    拿到兩者——避免呼叫端另外再打一次抓「最新股價」的請求，區間週轉率
    計算(現價×股本=市值)跟成交金額加總可以共用同一份資料，省一半API量。

    跟fetch_finmind_stock_price()是同一個資料集，那個函式當初只留OHLCV
    給K棒用、把Trading_money捨棄了，這裡另外做一份保留成交金額+收盤價
    的版本，不去動原本那個函式（避免影響它原本的既有用途）。

    回傳：DataFrame[close, trading_money]，以日期排序（新到舊，方便
    直接取.iloc[0]當最新收盤價），或None（抓不到時）。

    【R97續9新增，真實資料驗證過】sb不為None時，優先查twse_market_
    snapshot表（官方MI_INDEX批次端點每日同步累積的資料）。表剛開始
    累積時筆數不足days_back，週轉率算出來會偏保守（因為累積天數不夠、
    分母天數少），但這是漸進式過渡，累積夠天數後自動變準，不需要改
    任何程式碼。查表失敗或查無資料才退回FinMind，門檻跟其他三支
    （法人/PE/營收）一致：有資料就用，不要求一定要滿days_back天。
    """
    if sb is not None:
        snap_df = _load_price_value_from_snapshot(sb, symbol, days_back)
        if snap_df is not None and len(snap_df) >= 1:
            _SNAPSHOT_CACHE_STATS["price_value_hit"] += 1
            return snap_df
    _SNAPSHOT_CACHE_STATS["price_value_miss"] += 1

    try:
        # _finmind_get()自己會做多帳號額度輪替，這裡傳進去的token值本身
        # 不影響輪替結果，留token參數只是保持跟其他函式一致的呼叫介面。
        url = 'https://api.finmindtrade.com/api/v4/data'
        start_date = (datetime.now(TAIPEI_TZ) - timedelta(days=days_back + 10)).strftime('%Y-%m-%d')
        params = {'dataset': 'TaiwanStockPrice', 'data_id': symbol, 'start_date': start_date}
        if token:
            params['token'] = token
        payload = _finmind_get(url, params, max_retries=2, timeout=8)
        df = pd.DataFrame(payload.get('data', []))
        if df.empty or 'Trading_money' not in df.columns or 'close' not in df.columns:
            return None
        df['date'] = pd.to_datetime(df['date'])
        df = df.set_index('date').sort_index()
        out = pd.DataFrame({
            'close': pd.to_numeric(df['close'], errors='coerce'),
            'trading_money': pd.to_numeric(df['Trading_money'], errors='coerce'),
        }).dropna()
        if out.empty:
            return None
        return out.tail(days_back + 5).sort_index(ascending=False)
    except FinMindAPIError as _e:
        print(f"[fetch_stock_price_and_value_history-診斷] {symbol} 抓價量歷史失敗："
              f"{type(_e).__name__}: {_e}")
        return None
    except Exception as _e:
        print(f"[fetch_stock_price_and_value_history-診斷] {symbol} 非預期例外："
              f"{type(_e).__name__}: {_e}")
        return None


def compute_interval_turnover(symbol, days=10, token=None, overheated_threshold=50.0, sb=None):
    """
    【R97新增，總指揮官依實戰資料規劃：區間週轉率 = Σ近N天成交金額 ÷ 市值】

    公式與門檻依總指揮官提供的實戰經驗：
      區間週轉率 = 近N天成交金額加總 ÷ 個股市值
      >50% 視為過度炒作警訊（這裡刻意做成「標記」而非「排除」——排除會
      把最熱的動能股踢出候選池，跟找當沖標的的初衷矛盾，見這輪討論結論）。

    現價跟成交金額歷史用同一次fetch_stock_price_and_value_history()呼叫
    拿到，只多打一次fetch_shares_outstanding()查股本，總共每檔2次
    API call（不是3次）。

    回傳 dict：{turnover_pct, overheated, market_cap, sum_trading_value, note}
    任何一段資料抓不到都誠實回傳 None/False，不用0假裝，呼叫端可以用
    turnover_pct is None 判斷「這檔沒算出來，不納入排序」。
    """
    pv = fetch_stock_price_and_value_history(symbol, days, token=token, sb=sb)
    if pv is None or pv.empty:
        return {"turnover_pct": None, "overheated": False, "market_cap": None,
                "sum_trading_value": None, "note": "價量歷史缺資料，無法計算"}
    current_price = float(pv['close'].iloc[0])

    shares = fetch_shares_outstanding(symbol, token=token, sb=sb)
    if not shares or shares <= 0 or current_price <= 0:
        return {"turnover_pct": None, "overheated": False, "market_cap": None,
                "sum_trading_value": None, "note": "股本缺資料，無法計算"}
    market_cap = shares * current_price

    sum_value = float(pv['trading_money'].sum())
    turnover_pct = round(sum_value / market_cap * 100, 2)
    overheated = turnover_pct > overheated_threshold
    return {"turnover_pct": turnover_pct, "overheated": overheated, "market_cap": market_cap,
            "sum_trading_value": sum_value, "current_price": current_price,
            "note": f"近{len(pv)}天週轉率{turnover_pct}%" + ("（⚠️過熱）" if overheated else "")}


def detect_smart_money_patterns(sb, symbol, trade_date=None):
    """
    【R97續10新增，取材自CMoney「週轉率高的熱門股/週轉率異常/週轉率高的
    反轉股」三篇文章的選股邏輯，加上總指揮官提出的第四維度】

    對單一股票判斷四個主力偵測維度，同一檔可能同時符合多個（不是互斥）：

      ①週轉率絕對水位高：60天週轉率>50%——找持續高度活躍的熱門股
      ②冷門股突然爆量：當日成交量>5日均量3倍 且 60天週轉率<50%——
        專找「平常冷清、今天突然爆量」的股票，這種最可能是主力剛開始
        進場的第一根訊號
      ③週轉率高的反轉股：60天週轉率<50% 且 均線(5/20/60)糾結——量縮
        蓄勢，抓變盤前的沉寂點
      ④週轉率逐步墊高：最近5天的週轉率序列持續遞增——代表資金是「有
        計畫、持續」在進場，不是單日消息面衝量，比單日爆量更可信

    全部從twse_market_snapshot的累積歷史計算，不逐檔額外打任何API——
    複用compute_interval_turnover()（已經是snapshot-first）跟這裡直接
    查表算MA/5日均量，累積夠天數後這個函式完全零FinMind呼叫。

    【資料深度限制，優雅降級，不是bug】
    - ①②需要60天成交量/成交金額+股本，累積不足60天時turnover_pct會
      用「目前累積到的天數」算，數字偏保守，不是錯——README已經在
      compute_interval_turnover的note欄位講清楚實際用了幾天
    - ③需要60天收盤價算MA60，不足60天這個維度直接不判斷（回傳False，
      不用不足的資料硬猜）
    - ④需要至少5天資料，不足5天這個維度不判斷

    回傳：{symbol, patterns:[...], turnover_pct, vol_ratio_5d, note,
           以及R97續15新增的enrich欄位：trading_value, inst_net_5d,
           foreign_streak, trust_streak, shares, above_ma20, above_ma60,
           broke_20d_high, rev_yoy}
    patterns是符合的維度中文標籤list，空list代表四個維度都沒中。

    【R97續15新增，主力偵測收斂】原本只回傳四維度判斷結果，231檔全部平鋪。
    這裡順手把「籌碼/型態/流動性/基本面」確認資料一起算出來回傳，讓
    stage_smart_money_scan寫進smart_money_candidates的enrich欄位，網頁UI
    就能純讀表做「指令組合器」收斂，不用現場逐檔運算（避免登入卡頁）。
    這些enrich資料絕大多數從本函式「已經載入的hist_df」直接算，只多一次
    法人快照讀取(_load_institutional_summary_for_smart_money)，零額外FinMind成本。
    """
    result = {"symbol": symbol, "patterns": [], "turnover_pct": None,
              "vol_ratio_5d": None, "note": "",
              # R97續15 enrich欄位（預設None/False，算得到才填）
              "trading_value": None, "inst_net_5d": None,
              "foreign_streak": 0, "trust_streak": 0, "shares": None,
              "above_ma20": None, "above_ma60": None, "broke_20d_high": None,
              "rev_yoy": None}

    turnover_info = compute_interval_turnover(symbol, days=60, sb=sb)
    turnover_pct = turnover_info.get("turnover_pct")
    result["turnover_pct"] = turnover_pct
    # 股本從市值反推（compute_interval_turnover已經算過，不重抓）
    _mcap = turnover_info.get("market_cap")
    _cprice = turnover_info.get("current_price")
    if _mcap and _cprice and _cprice > 0:
        result["shares"] = round(_mcap / _cprice)

    if turnover_pct is not None:
        if turnover_pct > 50.0:
            result["patterns"].append("週轉率高的熱門股")

    # 查60天完整的價量歷史，供②③④共用（一次查表，三個維度一起判斷）
    hist_df = _load_price_value_from_snapshot(sb, symbol, days_back=60)
    if hist_df is None or hist_df.empty:
        result["note"] = "價量歷史缺資料，②③④維度無法判斷"
        return result

    hist_df = hist_df.sort_index(ascending=False)   # 新到舊
    volumes = hist_df.get("trading_money")   # 注意：這裡沿用_load_price_value_from_snapshot
    # 【重要】_load_price_value_from_snapshot回傳的是trading_money(成交金額)，
    # 不是成交股數。②的「成交量>5日均量3倍」CMoney原文用的是「量」(股數)，
    # 這裡用成交金額當代理指標——同樣能反映「資金活躍度暴增」這件事，
    # 且已經有的資料就能算，不用另外多查一次trading_volume欄位，兩者
    # 在判斷「暴量」這件事上實務意義相近，這是刻意的簡化，不是疏漏。
    if volumes is not None and len(volumes) >= 6:
        today_value = float(volumes.iloc[0])
        avg5 = float(volumes.iloc[1:6].mean())
        vol_ratio = round(today_value / avg5, 2) if avg5 > 0 else None
        result["vol_ratio_5d"] = vol_ratio
        result["trading_value"] = round(today_value)   # R97續15：今日成交金額(流動性硬地板用)
        if vol_ratio is not None and vol_ratio > 3.0 and turnover_pct is not None and turnover_pct < 50.0:
            result["patterns"].append("週轉率異常(主力關注)")
    elif volumes is not None and len(volumes) >= 1:
        # 資料不足6天算不了量比，但成交金額至少填今日的，供流動性地板判斷
        result["trading_value"] = round(float(volumes.iloc[0]))

    closes = hist_df.get("close")
    # 【R97續15 enrich】站上MA20/MA60 + 突破近20日高——全部從已載入的
    # closes直接算，不多查任何資料。curr_price用最近一筆收盤（iloc[0]）。
    if closes is not None and len(closes) >= 1:
        _curr = float(closes.iloc[0])
        if len(closes) >= 20:
            _ma20 = float(closes.iloc[0:20].mean())
            result["above_ma20"] = bool(_curr > _ma20)
            # 突破近20日高：今日收盤 >= 前20天（不含今日）的最高收盤
            _prior20_high = float(closes.iloc[1:21].max()) if len(closes) >= 21 else float(closes.iloc[1:20].max())
            result["broke_20d_high"] = bool(_curr >= _prior20_high)
        if len(closes) >= 60:
            _ma60 = float(closes.iloc[0:60].mean())
            result["above_ma60"] = bool(_curr > _ma60)

    if closes is not None and len(closes) >= 60:
        ma5 = float(closes.iloc[0:5].mean())
        ma20 = float(closes.iloc[0:20].mean())
        ma60 = float(closes.iloc[0:60].mean())
        if min(ma5, ma20, ma60) > 0:
            compression = (max(ma5, ma20, ma60) - min(ma5, ma20, ma60)) / min(ma5, ma20, ma60)
            if compression < 0.05 and turnover_pct is not None and turnover_pct < 50.0:
                result["patterns"].append("週轉率高的反轉股(均線糾結)")

    # ④週轉率逐步墊高：用近5天「單日成交金額」的走勢當代理（不用重算
    # 每天各自的週轉率百分比——那樣要對每一天都重抓一次股本市值，
    # 划不來；用單日成交金額的斜率本身就能反映「資金是否持續加溫」）
    # 【2026-10-17】快照某天成交金額缺值（NaN）時，原本比大小全部為假 → 10/15 起「逐步墊高」幾乎歸零；改成略過缺值日
    _vv = volumes.dropna() if volumes is not None else None
    if _vv is not None and len(_vv) >= 5:
        recent5 = _vv.iloc[0:5].iloc[::-1].tolist()   # 轉成舊到新
        increasing_days = sum(1 for i in range(1, len(recent5)) if recent5[i] > recent5[i-1])
        if increasing_days >= 3:   # 5天裡至少3次遞增，不要求嚴格單調(容忍偶爾小回檔)
            result["patterns"].append("週轉率逐步墊高")

    # 【R97續15 enrich，R97續20改名避免函式名稱衝突】三大法人近5日淨買超
    # + 外資/投信連買天數（一次快照讀取，改讀正確的inst_holding表）
    _inst = _load_institutional_summary_for_smart_money(sb, symbol, days_back=5)
    result["inst_net_5d"] = _inst.get("inst_net_5d")
    result["foreign_streak"] = _inst.get("foreign_streak", 0)
    result["trust_streak"] = _inst.get("trust_streak", 0)

    # 【R97續15 enrich】月營收年增——直接讀當日snapshot的rev_yoy欄位
    try:
        _rev_res = (sb.table("twse_market_snapshot").select("rev_yoy")
                   .eq("symbol", symbol).not_.is_("rev_yoy", "null")
                   .order("trade_date", desc=True).limit(1).execute())
        if _rev_res.data:
            result["rev_yoy"] = _rev_res.data[0].get("rev_yoy")
    except Exception:
        pass

    result["note"] = f"符合{len(result['patterns'])}個維度" if result["patterns"] else "四維度均未符合"
    return result


def calculate_atr(df, period=14):
    """
    真實波動幅度 (True Range 版本)——同時考慮當日高低差、跳空缺口。
    這是網頁版原本就在用的正確算法；排程版舊版只用 (high-low).mean()，
    漏掉跳空缺口的波動，會系統性低估有跳空的股票的ATR。R39起排程改用這版。
    """
    high, low = df['High'], df['Low']
    prev_close = df['Close'].shift(1)
    true_range = pd.concat([high - low,
                            (high - prev_close).abs(),
                            (low - prev_close).abs()], axis=1).max(axis=1)
    atr = true_range.rolling(window=period).mean()
    if atr.empty:
        return 0.0
    last_val = atr.iloc[-1]
    return float(last_val) if pd.notna(last_val) else 0.0


def compute_higher_high_low_streak(high, low, lookback=5, min_occurrences=2):
    """
    【R98新增，供consecutive_breakout因子使用】判斷過去lookback天K棒內，
    是否有至少min_occurrences根K棒同時滿足「高點>前一根高點 且 低點>
    前一根低點」——取材CMoney「強棒旺旺來」多方條件1「強勢噴出」的
    判斷邏輯：過去5天內有2根K線的高點和低點都比前一根高，代表漲勢已
    形成，是起漲訊號。

    high/low：pandas Series，慣例跟現有hist一致——index遞增=時間遞增，
    最後一筆(.iloc[-1])是最新一天，用.tail()取最近N天（跟ma5=close.
    tail(5).mean()同一套慣例，不是這支函式自創的規則）。

    回傳True/False/None。資料不足(len < lookback+1，沒有足夠天數可以
    比較「這根 vs 前一根」)時回傳None，呼叫端(consecutive_breakout因子)
    對None一律不觸發，不會因為資料不足而誤判成「沒有突破」（False）或
    「有突破」（True），維持全系統一致的None-safe設計慣例。
    """
    if high is None or low is None:
        return None
    if len(high) < lookback + 1 or len(low) < lookback + 1:
        return None
    h = high.tail(lookback + 1).reset_index(drop=True)
    l = low.tail(lookback + 1).reset_index(drop=True)
    count = 0
    for i in range(1, len(h)):
        if h.iloc[i] > h.iloc[i - 1] and l.iloc[i] > l.iloc[i - 1]:
            count += 1
    return count >= min_occurrences


def build_trade_zones(current_price, ma5, ma20, atr, hist=None, def_line_mult=None):
    """
    防守線/短線停利點/移動停利計算。

    def_line_mult 預設 None 時用模組常數 DEF_LINE_ATR_MULT——外部呼叫端
    （例如R43的大盤位階風控）可以傳入 DEF_LINE_ATR_MULT_TIGHTENED 來縮緊。
    """
    mult = def_line_mult if def_line_mult is not None else DEF_LINE_ATR_MULT
    def_line = round(ma5 - atr * mult, 2)
    atk_zone = round(current_price + atr, 2)
    buffer_pct = ((current_price - def_line) / current_price) * 100 if current_price > 0 else 0

    trail_stop, bb_upper, high_20 = 0.0, 0.0, 0.0
    if hist is not None and len(hist) >= 20:
        high_20 = float(hist['High'].tail(20).max())
        trail_stop = round(high_20 - 1.5 * atr, 2)
        std20 = float(hist['Close'].tail(20).std())
        bb_upper = round(ma20 + 2.0 * std20, 2)

    trail_active = bool(trail_stop > 0 and current_price > trail_stop)

    return {'atk_zone': atk_zone, 'def_line': def_line, 'buffer_pct': round(buffer_pct, 2),
            'atr': round(atr, 2), 'trail_stop': trail_stop, 'trail_active': trail_active,
            'bb_upper': bb_upper, 'high_20': round(high_20, 2)}


# ==============================================================================
# 三之一、收盤強弱代查（R96新增，Step 1）——收盤價落在當日高低區間的
# 百分位。純代查用途，不掛進既有評分引擎，門檻沿用圖上原始25%/75%。
# ==============================================================================
def evaluate_closing_strength(open_price, high, low, close):
    """
    收盤強弱代查：依當日 O/H/L/C，判斷收盤價落在當日高低區間的百分位。

    規則（依策略框架圖「波段續抱資格三關·第三關」）：
      pct >= 75%（收在區間前25%高檔）→ strong，「明天有戲」
      pct <= 25%（收在區間後25%低檔）→ weak，「今天該走」
      其餘 → neutral，中段區，不強不弱

    另外偵測長上影線：上影線長度 >= 實體2倍，且收盤落在下半段（pct < 50%），
    代表盤中曾經衝更高、但賣壓把漲幅吃回去——即使還沒跌破25%門檻，也額外
    標記提醒（圖上「長上影線」示警的精神，量化成可判斷的條件）。

    high/low 相等（例如一字鎖停）時，pct 定義為 50%（無法判斷強弱，中性處理，
    不假裝有意義的百分位）。

    回傳 dict：{pct, verdict, label, detail, has_long_upper_shadow}
    verdict 固定是 'strong' / 'weak' / 'neutral' 三選一，方便呼叫端直接比對，
    不用重新解析 detail 文字。
    """
    day_range = high - low
    pct = ((close - low) / day_range) if day_range > 0 else 0.5

    body = abs(close - open_price)
    upper_shadow = max(0.0, high - max(close, open_price))
    has_long_upper_shadow = bool(day_range > 0 and pct < 0.5 and (
        (body > 0 and upper_shadow >= body * 2) or
        (body == 0 and upper_shadow / day_range >= 0.5)
    ))

    if pct >= 0.75:
        verdict, label = "strong", "收高檔"
        # 【修復】原本誤用(1-pct)*100，跟badge顯示的pct方向相反，統一
        # 改成直接用pct。
        detail = f"收盤來到當日區間的{round(pct * 100)}%位置（高檔區），明天有戲。"
    elif pct <= 0.25:
        verdict, label = "weak", "收低檔"
        detail = f"收盤落在當日區間後{round(pct * 100)}%（低檔區），今天該走。"
    else:
        verdict, label = "neutral", "收中段"
        detail = f"收盤落在當日區間中段（{round(pct * 100)}%），不強不弱，續觀察。"

    if has_long_upper_shadow:
        detail += " ⚠️ 長上影線，盤中衝更高但賣壓把漲幅吃回去。"

    return {
        "pct": round(pct * 100, 1),
        "verdict": verdict,
        "label": label,
        "detail": detail,
        "has_long_upper_shadow": has_long_upper_shadow,
    }


# ==============================================================================
# 三之二、攻擊K棒辨識 + 量能達標代查（R96新增，Step 2）——find_attack_
# bar是共用元件，Step 3拉回體檢也用同一個函式，避免兩關各寫一套。
# ==============================================================================
def find_attack_bar(hist, lookback=20, vol_ratio_threshold=1.5):
    """
    找出「攻擊K棒」——策略框架圖裡「第一波攻擊」／「攻擊K棒」的概念，供
    量能達標代查（新B-2）與之後的拉回體檢（新B-1／新A-1）共用，避免兩關
    各自寫一套「攻擊起漲點」的判定邏輯，日後校準只需要改這一處。

    定義：從最近的K棒往回找（最多looback根），找「最近一根」同時符合
    「爆量」(成交量 >= 這根之前5根均量的vol_ratio_threshold倍，預設1.5倍，
    跟現有ma_compression_breakout因子用的爆量門檻一致，不另外發明新標準)
    且「收紅」(收盤>開盤) 的K棒，視為這一波攻擊的起漲點。

    hist: 需要 Open/High/Low/Close/Volume 欄位的 DataFrame（yfinance/FinMind
    格式皆可，跟系統其他地方吃的hist格式一致），由新到舊或舊到新皆可，
    這裡一律用.iloc位置索引，不假設索引本身的排序意義。

    回傳 dict：{position(在hist裡的iloc位置), date, open, high, low, close,
    volume} 或 None（近期找不到符合條件的攻擊K棒時，誠實回傳None，不用
    猜測硬湊一個答案）。
    """
    if hist is None or len(hist) < 10:
        return None
    n = min(lookback, len(hist) - 5)
    for i in range(len(hist) - 1, len(hist) - 1 - n, -1):
        if i < 5:
            break
        vol = float(hist['Volume'].iloc[i])
        prev5_vol = hist['Volume'].iloc[i - 5:i]
        avg5 = float(prev5_vol.mean()) if len(prev5_vol) > 0 else 0.0
        is_bullish = float(hist['Close'].iloc[i]) > float(hist['Open'].iloc[i])
        if avg5 > 0 and vol >= avg5 * vol_ratio_threshold and is_bullish:
            return {
                "position": i,
                "date": hist.index[i],
                "open": float(hist['Open'].iloc[i]),
                "high": float(hist['High'].iloc[i]),
                "low": float(hist['Low'].iloc[i]),
                "close": float(hist['Close'].iloc[i]),
                "volume": vol,
            }
    return None


def detect_attack_streak_reversal(hist, vol_ratio_threshold=1.5, min_streak=2):
    """
    【R98新增，取材CMoney方法論分析報告「連續攻擊熄燈反轉訊號」，補強
    「趨勢中斷偵測」這塊空白】追蹤「連續攻擊K棒」次數，計數器停止增加時
    標記潛在反轉——概念是：主力連續拉抬(攻擊K棒)代表積極性，一旦連續性
    中斷(熄燈)，可能代表主力停止拉抬、動能減弱，是提前示警的訊號。

    攻擊K棒定義沿用find_attack_bar()同一套標準（收紅+爆量>=vol_ratio_
    threshold倍5根均量，預設1.5倍），不另外發明新標準，兩支函式的判斷
    邏輯之後如果要調整只需要改一處(這裡跟find_attack_bar各自實作了一份
    相同判斷式，是刻意的取捨——find_attack_bar回傳的是「找到的那一根」，
    這裡需要的是「連續根數」，兩者用途不同沒辦法直接共用同一個回傳值，
    但判斷式本身完全一致，日後校準門檻時兩處要一起改)。

    hist：Open/High/Low/Close/Volume DataFrame，日K或5分K皆可（5分K
    需先用bars_to_hist_df()轉換），由舊到新排序，最後一列(.iloc[-1])
    是最新一根。

    邏輯：從最新一根往前數，先算出「最新一根之前」連續幾根符合攻擊K棒
    定義(streak_before)，再看最新這根本身還符不符合。若streak_before
    達到min_streak(預設2，代表至少連續2根攻擊K棒才算「有意義的攻擊」)
    且最新這根「熄燈」(不再符合)，判定為潛在反轉訊號。

    回傳 dict：{streak_before, latest_is_attack, reversal_triggered, detail}。
    資料不足時streak_before=0、latest_is_attack=None、reversal_triggered=
    False，誠實回報資料不足，不強行判斷。
    """
    if hist is None or len(hist) < min_streak + 6:
        return {"streak_before": 0, "latest_is_attack": None, "reversal_triggered": False,
                "detail": "資料不足，無法判斷"}

    def _is_attack_bar_at(i):
        if i < 5:
            return False
        vol = float(hist['Volume'].iloc[i])
        prev5_vol = hist['Volume'].iloc[i - 5:i]
        avg5 = float(prev5_vol.mean()) if len(prev5_vol) > 0 else 0.0
        is_bullish = float(hist['Close'].iloc[i]) > float(hist['Open'].iloc[i])
        return avg5 > 0 and vol >= avg5 * vol_ratio_threshold and is_bullish

    n = len(hist)
    latest_idx = n - 1
    latest_is_attack = _is_attack_bar_at(latest_idx)

    streak_before = 0
    i = latest_idx - 1
    while i >= 5 and _is_attack_bar_at(i):
        streak_before += 1
        i -= 1

    reversal_triggered = bool(streak_before >= min_streak and not latest_is_attack)
    if reversal_triggered:
        detail = f"連續{streak_before}根攻擊K棒後，最新一根熄燈(不再爆量收紅)，留意反轉風險"
    elif latest_is_attack:
        detail = f"目前仍處於攻擊狀態(連續第{streak_before + 1}根)"
    else:
        detail = f"目前非攻擊狀態，先前連續{streak_before}根未達門檻{min_streak}根"

    return {"streak_before": streak_before, "latest_is_attack": latest_is_attack,
            "reversal_triggered": reversal_triggered, "detail": detail}


def detect_bollinger_overheat(hist, window=20, std_multiplier=3.0):
    """
    【R98新增，取材CMoney方法論分析報告「過熱煞車警示」】布林通道過熱
    偵測：股價超過布林通道上緣(MA20 + std_multiplier倍20日標準差，
    預設3倍標準差)時，判定「過熱，不建議追價」——3倍標準差在常態分布下
    對應約99.7%信賴區間，股價漲到這個位置代表短期漲幅已經是統計上的
    極端值，追高風險顯著提高。

    hist：Close欄位的DataFrame，至少需要window+1筆資料才能算出20日
    標準差，不足時誠實回傳is_overheated=None（資料不足，不強行判斷），
    不是False（False代表「有算過、確認沒過熱」，兩者語意不同，不能混用）。

    回傳 dict：{ma20, std20, upper_band, current_price, is_overheated,
    deviation_std}。deviation_std是目前股價距離MA20有幾倍標準差，可以
    用來看「過熱程度」不是只有過/沒過的二分判斷。
    """
    if hist is None or len(hist) < window + 1:
        return {"ma20": None, "std20": None, "upper_band": None, "current_price": None,
                "is_overheated": None, "deviation_std": None}
    close = hist['Close']
    ma20 = float(close.tail(window).mean())
    std20 = float(close.tail(window).std())
    current_price = float(close.iloc[-1])
    if std20 <= 0:
        return {"ma20": ma20, "std20": std20, "upper_band": None, "current_price": current_price,
                "is_overheated": None, "deviation_std": None}
    upper_band = ma20 + std_multiplier * std20
    deviation_std = round((current_price - ma20) / std20, 2)
    is_overheated = current_price > upper_band
    return {"ma20": round(ma20, 2), "std20": round(std20, 2), "upper_band": round(upper_band, 2),
            "current_price": current_price, "is_overheated": is_overheated,
            "deviation_std": deviation_std}


def evaluate_volume_followthrough(hist, attack_bar=None, new_high_window=20):
    """
    量能達標代查（依策略框架圖「波段續抱資格三關·第二關」）：股價創新高時，
    成交量是否跟得上，判斷是不是有新資金進場、還是沒人願意高檔承接。

    規則：
      創新高 且 今日量 >= 攻擊量的80% → strong，「量能達標」，有新資金
      進場，趨勢健康，續抱
      創新高 且 今日量 < 攻擊量的50% → weak，「量能不足」，沒人願意
      高檔承接，隨時可能拉回，該走就走
      創新高 但今日量介於50%-80%之間 → neutral，續觀察
      沒有創新高 → neutral，這一關的判斷前提是「創新高」，非創高時
      這一關先不適用（不是「不合格」，是「還沒輪到這一關判斷」）

    「創新高」的定義：今日收盤 >= 最近 new_high_window(預設20)根K棒的最高價
    （用High欄位，不是只比收盤價，跟系統既有build_trade_zones()裡high_20
    的算法一致，沿用同一套「近期新高」定義，不另外發明新標準）。

    attack_bar: find_attack_bar()的回傳值，未提供時這裡會自動呼叫一次
    找一次。找不到攻擊K棒時（近期都沒有符合條件的爆量起漲點），量能比較
    沒有基準可用，回傳verdict='unknown'，誠實講清楚原因，不假裝有答案。

    回傳 dict：{verdict, label, is_new_high, ratio_pct, attack_volume,
    today_volume, detail}
    """
    if hist is None or len(hist) < 6:
        return None
    if attack_bar is None:
        # 自動尋找攻擊K棒要排除「今天」，避免今天自己被誤判成攻擊K棒
        # （自己跟自己比恆等於100%，失去比較意義）。
        attack_bar = find_attack_bar(hist.iloc[:-1])

    today_close = float(hist['Close'].iloc[-1])
    today_vol = float(hist['Volume'].iloc[-1])
    # 【修復】「近期新高」比較基準必須是「今天以前」，不能把今天自己也
    # 算進窗口，否則今天的High永遠是窗口最大值，比較沒有意義。
    _prior_window = hist['High'].iloc[-(new_high_window + 1):-1]
    recent_high = float(_prior_window.max()) if len(_prior_window) > 0 else today_close
    is_new_high = today_close >= recent_high - 1e-9

    if not attack_bar or not attack_bar.get('volume'):
        return {
            "verdict": "unknown", "label": "無攻擊基準",
            "is_new_high": is_new_high, "ratio_pct": None,
            "attack_volume": None, "today_volume": today_vol,
            "detail": "近20個交易日內找不到符合條件的攻擊起漲點（爆量+收紅），量能比較沒有基準可用。",
        }

    attack_vol = attack_bar['volume']
    ratio_pct = round((today_vol / attack_vol) * 100, 1) if attack_vol > 0 else None
    # 【R96新增，可驗證性】把攻擊K棒的日期附進detail——總指揮官反映需要能
    # 對照K線圖親眼確認「找的攻擊K棒對不對」，光看百分比數字沒辦法驗證，
    # 附上日期後可以直接翻K線圖那一天核對。
    _ab_date = attack_bar.get('date')
    _ab_date_str = _ab_date.strftime('%m/%d') if hasattr(_ab_date, 'strftime') else str(_ab_date or '')

    if not is_new_high:
        return {
            "verdict": "neutral", "label": "非創新高",
            "is_new_high": False, "ratio_pct": ratio_pct,
            "attack_volume": attack_vol, "today_volume": today_vol,
            "attack_bar_date": _ab_date_str,
            "detail": f"今天沒有創近{new_high_window}個交易日新高，這一關的判斷前提是創新高，先不適用。"
                      f"（比對基準：{_ab_date_str}攻擊K棒）",
        }

    if ratio_pct is not None and ratio_pct >= 80:
        verdict, label = "strong", "量能達標"
        detail = f"創新高，成交量達攻擊量的{ratio_pct}%（≥80%），有新資金進場，趨勢健康。（攻擊K棒：{_ab_date_str}）"
    elif ratio_pct is not None and ratio_pct < 50:
        verdict, label = "weak", "量能不足"
        detail = f"創新高，但成交量只有攻擊量的{ratio_pct}%（<50%），沒人願意高檔承接，隨時可能拉回。（攻擊K棒：{_ab_date_str}）"
    else:
        verdict, label = "neutral", "量能中段"
        detail = f"創新高，成交量為攻擊量的{ratio_pct}%，介於50%-80%之間，續觀察。（攻擊K棒：{_ab_date_str}）"

    return {
        "verdict": verdict, "label": label, "is_new_high": is_new_high,
        "ratio_pct": ratio_pct, "attack_volume": attack_vol, "today_volume": today_vol,
        "attack_bar_date": _ab_date_str,
        "detail": detail,
    }


# ==============================================================================
# 三之三、拉回體檢母關（R96新增——策略框架圖整合 Step 3，合併新A-1盤中版
# 與新B-1波段版，用 mode 參數切換，不重複寫兩套邏輯）
# ==============================================================================
def evaluate_pullback_health(hist, attack_bar=None, mode='swing'):
    """
    拉回體檢母關：合併策略框架圖裡兩個原本分開的關卡——

    mode='swing'（依新B-1「攻擊後的拉回位置」，日線/波段適用）：
      拉回守在攻擊K棒(High-Low範圍)一半以上位置 → 合格續抱
      拉回跌破攻擊K棒範圍的三分之一，甚至跌破起漲點 → 不合格出場

    mode='intraday'（依新A-1「早盤第一波攻擊的續航力」，盤中/5分K適用，
    這裡先用日線資料的粗略版本；等5分K第二階段整合後，可以直接把5分K的
    hist餵進來，函式邏輯不用改）：
      拉回量縮到攻擊量的三分之一以下 + 不破起漲點 → 合格續抱
      拉回量增到攻擊量以上，或跌破起漲點 → 不合格出場

    兩種模式共用同一套「起漲點」定義：攻擊K棒本身的最低點（find_attack_bar
    找到的那根K棒的low），這是這一波攻擊真正發動的位置，跌破它代表這一波
    攻擊已經完全被收復、行情假設不成立。

    attack_bar: find_attack_bar()的回傳值，未提供時這裡會自動找一次（排除
    今天自己，理由跟evaluate_volume_followthrough一致——攻擊必須是「之前」
    發生的事，不能是今天自己）。找不到攻擊K棒，或攻擊K棒本身就是最新一根
    （代表還沒有任何拉回可以體檢），都誠實回傳verdict='unknown'，不硬湊
    答案。

    回傳 dict：{verdict, label, mode, price_pct, vol_ratio_pct, breaks_start,
    attack_volume, detail}
    """
    if hist is None or len(hist) < 6:
        return None
    if attack_bar is None:
        attack_bar = find_attack_bar(hist.iloc[:-1])
    if not attack_bar:
        return {
            "verdict": "unknown", "label": "無攻擊基準", "mode": mode,
            "price_pct": None, "vol_ratio_pct": None, "breaks_start": None,
            "attack_volume": None,
            "detail": "近20個交易日內找不到符合條件的攻擊起漲點（爆量+收紅），拉回體檢沒有基準可用。",
        }

    pos = attack_bar['position']
    pullback_bars = hist.iloc[pos + 1:]
    if pullback_bars.empty:
        return {
            "verdict": "unknown", "label": "尚無拉回", "mode": mode,
            "price_pct": None, "vol_ratio_pct": None, "breaks_start": None,
            "attack_volume": attack_bar['volume'],
            "detail": "攻擊K棒就是最新一根K棒，還沒有拉回可以體檢，之後再看。",
        }

    today_close = float(hist['Close'].iloc[-1])
    attack_vol = attack_bar['volume']
    attack_low = attack_bar['low']     # 起漲點的代理：攻擊K棒本身的最低點
    attack_high = attack_bar['high']
    attack_range = attack_high - attack_low
    # 【R96新增，可驗證性】攻擊K棒日期，理由跟evaluate_volume_followthrough
    # 一致——附上日期才能對照K線圖親眼驗證找的攻擊K棒對不對。
    _ab_date = attack_bar.get('date')
    _ab_date_str = _ab_date.strftime('%m/%d') if hasattr(_ab_date, 'strftime') else str(_ab_date or '')

    pullback_avg_vol = float(pullback_bars['Volume'].mean())
    vol_ratio_pct = round((pullback_avg_vol / attack_vol) * 100, 1) if attack_vol > 0 else None
    breaks_start = bool(today_close < attack_low)
    price_pct = round((today_close - attack_low) / attack_range * 100, 1) if attack_range > 0 else None

    if mode == 'intraday':
        vol_healthy = (vol_ratio_pct is not None and vol_ratio_pct < 33.3)
        vol_fail = (vol_ratio_pct is not None and vol_ratio_pct >= 100)
        if vol_healthy and not breaks_start:
            verdict, label = "strong", "續抱合格"
            detail = f"攻擊後拉回量縮至攻擊量的{vol_ratio_pct}%（<三分之一），且未跌破起漲點，健康。（攻擊K棒：{_ab_date_str}）"
        elif vol_fail or breaks_start:
            verdict, label = "weak", "出場訊號"
            _reasons = []
            if vol_fail:
                _reasons.append(f"拉回量增至攻擊量的{vol_ratio_pct}%（≥100%）")
            if breaks_start:
                _reasons.append("跌破起漲點")
            detail = "、".join(_reasons) + f"，不合格，該走就走。（攻擊K棒：{_ab_date_str}）"
        else:
            verdict, label = "neutral", "中段觀察"
            _vt = f"{vol_ratio_pct}%" if vol_ratio_pct is not None else "—"
            detail = f"拉回量為攻擊量的{_vt}，介於健康與警戒之間，續觀察。（攻擊K棒：{_ab_date_str}）"
    else:
        if price_pct is None:
            return {
                "verdict": "unknown", "label": "無法判斷", "mode": mode,
                "price_pct": None, "vol_ratio_pct": vol_ratio_pct, "breaks_start": breaks_start,
                "attack_volume": attack_vol, "attack_bar_date": _ab_date_str,
                "detail": "攻擊K棒高低相等，無法計算拉回位置。",
            }
        if price_pct >= 50 and not breaks_start:
            verdict, label = "strong", "續抱合格"
            detail = f"拉回守在攻擊K棒{price_pct}%位置（≥一半），續抱。（攻擊K棒：{_ab_date_str}）"
        elif price_pct < 33.3 or breaks_start:
            verdict, label = "weak", "出場訊號"
            _reason = "跌破起漲點" if breaks_start else f"拉回跌到攻擊K棒{price_pct}%位置（跌破三分之一）"
            detail = f"{_reason}，不合格，該走就走。（攻擊K棒：{_ab_date_str}）"
        else:
            verdict, label = "neutral", "中段觀察"
            detail = f"拉回在攻擊K棒{price_pct}%位置，介於三分之一到一半之間，續觀察。（攻擊K棒：{_ab_date_str}）"

    return {
        "verdict": verdict, "label": label, "mode": mode,
        "price_pct": price_pct, "vol_ratio_pct": vol_ratio_pct, "breaks_start": breaks_start,
        "attack_volume": attack_vol, "attack_bar_date": _ab_date_str, "detail": detail,
    }


# ==============================================================================
# 三之四、時段自動選關（R96新增，Step 4／新框架A組：當日續抱時間軸，
# 跟5分K獨立的另一條軸線）
# ==============================================================================
def determine_active_intraday_gate(now=None):
    """
    時段自動選關：依台灣現在時間，判斷現在該顯示「當日續抱時間軸」（策略
    框架圖新框架A組）裡的哪一關。

    時段劃分（台灣時間，交易日 09:00-13:30）：
      09:00-09:15  pre_first_wave  早盤試搓期，還沒到第一關判斷時間
      09:15-09:30  first_wave      第一關：早盤第一波攻擊的續航力（新A-1）
      09:30-10:00  between_1_2     第一關已過、第二關還沒到
      10:00-10:15  second_confirm  第二關：10:00二次表態（新A-2）
      10:15-13:00  intraday        盤中即時：五檔掛單節奏（新A-3，對應Step 5）
      13:00-13:30  pre_close       收盤前30分：收盤強弱（對應Step 1，已可用）
      其餘（非交易時段）  closed

    【重要，誠實標注現況】available=True代表這一關的判斷邏輯現在真的能跑；
    False代表「現在是該顯示這一關的時間點」，但底層判斷邏輯還沒接上——
    目前只有pre_close（收盤強弱，Step 1）是真正可用的，first_wave／
    second_confirm需要盤中5分K的判斷邏輯（5分K第二階段，還沒開始寫），
    intraday需要五檔/內外盤逐筆資料（Step 5，還沒接資料源）。這裡不假裝
    這些關卡已經做好，讓UI端可以誠實顯示「這關的時間到了，但功能還沒
    接上」，而不是靜默顯示錯誤或空白。

    now: 呼叫端可以自行傳進「台灣時間」的datetime；留None時預設用
    datetime.now(TAIPEI_TZ)，明確取得正確時區的當下時間，不管執行環境
    本身時鐘是UTC還是別的時區都不受影響。

    【R97修復，見開發歷程.md時區bug章節】原本這裡留None時用不帶時區的
    datetime.now(TAIPEI_TZ)，Streamlit Cloud系統時鐘是UTC，導致這一關的時間軸判斷
    在真正的台灣盤中時間（09:00-13:30，對應UTC 01:00-05:30）永遠誤判成
    「非交易時段」——這是R96新增的功能，新增時漏掉了同一輪本該套用的
    時區修法，這輪一併補上。

    回傳 dict：{gate, label, available, note}
    """
    if now is None:
        now = datetime.now(TAIPEI_TZ)
    t = now.time()
    from datetime import time as _time

    if t < _time(9, 0) or t >= _time(13, 30):
        return {"gate": "closed", "label": "非交易時段", "available": False,
                "note": "現在不是台股交易時間（09:00-13:30），當日續抱時間軸不適用。"}
    if t < _time(9, 15):
        return {"gate": "pre_first_wave", "label": "早盤試搓期", "available": False,
                "note": "09:00-09:15是試搓階段，還沒到第一關（09:15-09:30續航力）判斷時間。"}
    if t < _time(9, 30):
        return {"gate": "first_wave", "label": "第一關：早盤第一波攻擊續航力", "available": False,
                "note": "依策略框架圖新A-1：拉回量縮<攻擊量三分之一、不破起漲點→合格續抱；"
                        "拉回量增≥攻擊量、跌破起漲點→不合格出場。這一關需要盤中5分K資料，"
                        "5分K第二階段（判斷邏輯）還沒接上，暫時只顯示時段提示。"}
    if t < _time(10, 0):
        return {"gate": "between_1_2", "label": "第一關已過，等待第二關", "available": False,
                "note": "09:30-10:00之間，第一關時間已過、第二關（10:00二次表態）還沒到。"}
    if t < _time(10, 15):
        return {"gate": "second_confirm", "label": "第二關：10:00二次表態", "available": False,
                "note": "依策略框架圖新A-2：10:00盤中二次確認是否守住、量縮。這一關同樣需要"
                        "盤中5分K資料，判斷邏輯還沒接上。"}
    if t < _time(13, 0):
        # 【R97修復，見開發歷程.md「狀態文字過時排查」章節】這段原本寫
        # available=False+「資料源尚未接上」，但查證後evaluate_order_book_
        # pressure()(Step 5)其實R96就已經接上真實五檔掛單+內外盤成交
        # 資料在算了(warroom_v160.py的attach_live_quotes()裡，c['order_book']
        # = evaluate_order_book_pressure(_bids, _asks, ...)，用的是
        # fetch_twse_mis_batch()真實回傳的bids/asks，不是假資料)。這是
        # 「功能做好了、但這裡的狀態說明文字沒有跟著更新」的同一種疏漏，
        # 這次一併修正，不再誤導總指揮官以為這一關還沒做。
        return {"gate": "intraday", "label": "盤中即時：五檔掛單節奏", "available": True,
                "note": "已接上真實五檔/內外盤資料，請到個股戰卡查看「五檔買盤結構」細節。",
                "tooltip": "依策略框架圖新A-3：買盤墊高+外盤成交=真買；買盤厚但內盤大單=偷出貨。"
                          "這一關已經接上真實五檔/內外盤資料，這裡的時間軸只是提示現在該看哪一關，"
                          "不是重複顯示判斷結果，詳細判斷請到個股戰卡查看。"}
    return {"gate": "pre_close", "label": "收盤前30分：收盤強弱", "available": True,
            "note": "這一關已經可用——見戰卡上的「收盤強弱」區塊（Step 1）。"}


# ==============================================================================
# 三之五、五檔買盤結構判斷（R96新增，Step 5／附件38）——fetch_twse_
# mis_batch()本身就免費附帶五檔資料，這輪把它解析出來。
# ==============================================================================
def evaluate_order_book_pressure(bids, asks, prev_bids=None, outer_volume=None, inner_volume=None):
    """
    五檔買盤結構判斷（依策略框架圖新A-3／附件38：外盤內盤的買盤結構）。

    【R96更新——內外盤成交比率已接上，補完框架規則的完整判斷】原本這裡
    只能判斷「買盤掛單厚不厚」，現在加上outer_volume/inner_volume（來自
    aggregate_intraday_snapshots_to_bars()用tick rule逐筆分類累加的外盤/
    內盤成交量，跟5分K同一套輪詢基礎建設，不多打API），可以完整判斷
    框架規則的兩種關鍵情境：
      買盤掛單墊高 + 外盤成交為主 → 真買，主力真的在買
      買盤掛單雖厚 + 內盤成交為主 → 偷出貨，主力掛買單撐盤面、實際卻在
      倒貨（俗稱「假買盤真出貨」）
    outer_volume/inner_volume留None時（呼叫端還沒接上這層資料，或是
    Step5獨立呼叫的舊路徑），退回原本只看掛單厚度的判斷，data_completeness
    標記'partial'誠實區分；兩者都有提供且加總>0時，data_completeness
    升級成'full'，判斷結論也會反映外內盤成交的確認結果。

    bids/asks: fetch_twse_mis_batch()回傳的bids/asks，[(price, volume), ...]，
    最多5筆，volume單位跟該端點原始欄位一致（張）。
    prev_bids: 上一次快照的bids（選填）。有提供才能額外判斷「買盤是不是在
    墊高」（這次委買總量是否比上次明顯增加）；不提供就只看這一次快照的
    靜態厚度，不判斷趨勢。
    outer_volume/inner_volume: 累計外盤/內盤成交量（張），通常是今天累計
    到目前為止的加總，不是單一根K棒的量——呼叫端自行決定要傳累計還是
    近期一段時間的加總。

    回傳 dict：{verdict, label, bid_depth, ask_depth, depth_ratio,
    is_thickening, outer_inner_ratio, data_completeness, detail}
    data_completeness：'none'（完全沒五檔資料）／'partial'（只有掛單厚度）／
    'full'（掛單厚度+外內盤成交比率都有）。
    """
    if not bids or not asks:
        return {
            "verdict": "unknown", "label": "無五檔資料",
            "bid_depth": None, "ask_depth": None, "depth_ratio": None,
            "is_thickening": None, "outer_inner_ratio": None, "data_completeness": "none",
            "detail": "這次快照沒有取得五檔委買/委賣資料，可能是非交易時段或該檔暫無掛單。",
        }

    bid_depth = round(sum(v for _, v in bids), 1)
    ask_depth = round(sum(v for _, v in asks), 1)
    depth_ratio = round(bid_depth / ask_depth, 2) if ask_depth > 0 else None

    is_thickening = None
    if prev_bids:
        prev_depth = sum(v for _, v in prev_bids)
        if prev_depth > 0:
            # 厚度要明顯增加(>5%)才算「墊高」，避免正常報價跳動的雜訊被
            # 誤判成有意義的趨勢變化。
            is_thickening = bool(bid_depth > prev_depth * 1.05)

    has_flow_data = bool(outer_volume is not None and inner_volume is not None
                         and (outer_volume + inner_volume) > 0)
    outer_inner_ratio = None
    is_outer_led = None
    if has_flow_data:
        _total_flow = outer_volume + inner_volume
        outer_inner_ratio = round(outer_volume / inner_volume, 2) if inner_volume > 0 else None
        # 外盤成交佔比>=55%算「外盤為主」，<=45%算「內盤為主」，中間算
        # 均衡——門檻不用跟depth_ratio的1.5倍一樣嚴，因為這裡是連續累計量
        # 的佔比，天然就會比單次五檔厚度快照更平滑穩定。
        _outer_pct = outer_volume / _total_flow
        is_outer_led = True if _outer_pct >= 0.55 else (False if _outer_pct <= 0.45 else None)

    depth_thick = depth_ratio is not None and depth_ratio >= 1.5
    depth_thin = depth_ratio is not None and depth_ratio <= 0.67

    if has_flow_data and depth_thick and is_outer_led is True:
        verdict, label = "strong", "買盤墊高+外盤主買，真買"
        detail = (f"五檔委買是委賣的{depth_ratio}倍，且累計外盤成交佔{_outer_pct*100:.0f}%，"
                  f"掛單墊高有真實買盤成交確認，主力真的在買，可信度高。")
    elif has_flow_data and depth_thick and is_outer_led is False:
        verdict, label = "weak", "買盤雖厚但內盤主導，疑似偷出貨"
        detail = (f"五檔委買是委賣的{depth_ratio}倍看似買盤強，但累計成交卻有"
                  f"{(1-_outer_pct)*100:.0f}%是打在買價成交（內盤主導）——這是主力掛買單"
                  f"撐盤面、實際卻在倒貨的典型型態，掛單厚度不能盡信，留意風險。")
    elif depth_thick:
        verdict, label = "strong", "買方掛單較多（未確認真買）"
        detail = f"五檔委買總量是委賣的{depth_ratio}倍，買方掛單比較多，但還沒有內外盤成交資料確認是不是真的在買。"
    elif depth_thin:
        verdict, label = "weak", "賣方掛單較多（未確認真賣）"
        detail = f"五檔委買總量只有委賣的{depth_ratio}倍，賣方掛單比較多，但還沒有內外盤成交資料確認是不是真的在賣。"
    else:
        verdict, label = "neutral", "買賣掛單均衡"
        detail = f"五檔委買/委賣量大致均衡（比例{depth_ratio}），沒有明顯訊號。"

    if has_flow_data:
        if not (depth_thick and is_outer_led is not None):
            detail += (f" 累計外盤成交佔{_outer_pct*100:.0f}%"
                      f"（{'外盤主導' if is_outer_led is True else ('內盤主導' if is_outer_led is False else '均衡')}）。")
    else:
        detail += ("⚠️ 這個判斷只涵蓋「掛單厚度」，還沒涵蓋「成交是打在買價還是"
                   "賣價」（外盤/內盤成交比率）——那部分需要連續追蹤報價，這次"
                   "呼叫沒有提供這層資料，判斷還不完整，僅供參考，不要單獨"
                   "依賴這個判斷做進出場決定。")

    return {
        "verdict": verdict, "label": label,
        "bid_depth": bid_depth, "ask_depth": ask_depth, "depth_ratio": depth_ratio,
        "is_thickening": is_thickening, "outer_inner_ratio": outer_inner_ratio,
        "data_completeness": "full" if has_flow_data else "partial",
        "detail": detail,
    }


# ==============================================================================
# 三之五之一、趨勢/趨勢中休息/盤整三態分類 + RSI雙版本判斷（R96新增，
# 詳見開發歷程.md）
# ==============================================================================
def classify_trend_regime(ma5, ma20, ma60, hist=None, lookback=120,
                           advance_threshold_pct=15.0, max_retracement_pct=50.0):
    """
    三態趨勢/盤整分類（完整版）。

    【第一層】短期均線糾結判斷——沿用「查9.均線糾結爆量突破」已經校準過
    的糾結門檻定義：MA5/20/60三線 (最高-最低)/最低 < 5% 視為「糾結」。
    這裡刻意跟ma_compression_breakout用同一個5%門檻，不另外發明新標準，
    避免「均線糾結」這個概念在系統裡有兩套定義互相打架（之後查9的門檻
    如果校準出更好的數字，這裡也要跟著調整，兩處保持一致）。
    不糾結 → 直接回傳'trending'，不需要看長期結構。

    【第二層，只在短期糾結時才需要】用hist(近lookback天的OHLC)判斷這次
    糾結，是「真正沒方向的橫盤」還是「大趨勢中的健康休息」：
    在lookback天(預設120天，約半年)的視窗裡，算「視窗內最高價 vs 最低價」
    的漲幅(advance_pct)，代表這段期間有沒有走出過一段像樣的趨勢；再算
    「這波漲幅本身被回吃了多少」(retracement_pct，用費波納契回撤算法：
    回檔金額 ÷ 這波漲幅本身，不是除以最高價本身，避免高基期股票的
    回檔比例失真)，代表這段漲幅
    有沒有被大部分吃回去（吃回去太多，代表趨勢可能已經真的反轉，不是
    單純休息）。
      advance_pct >= advance_threshold_pct(預設15%)
      且 retracement_pct <= max_retracement_pct(預設50%，還沒吃回去超過
      一半的漲幅) → 'trend_resting'（趨勢中休息：短期均線糾結，但長期
      還在大趨勢的休息階段，不建議套用均值回歸邏輯去搶短期超賣，該當成
      「等重新表態」）
      其餘情況（沒有出現過像樣漲幅，或漲幅已經被吃回大半）→ 'ranging'
      （真正的橫盤，均值回歸邏輯適用對象）

    hist=None，或資料不足(len(hist)<20)時，糾結但無法判斷第二層長期結構，
    保守回傳'ranging'——沒有證據支持「這是趨勢中休息」，寧可當一般盤整
    處理，不假設它有更好的大趨勢背景（缺資料時不該給比較寬鬆的判定）。

    回傳 'trending' / 'trend_resting' / 'ranging' 三選一；任一均線缺值或
    非正值時回傳None，呼叫端要自行決定缺值時的預設行為（不硬猜）。
    """
    if ma5 is None or ma20 is None or ma60 is None:
        return None
    if ma5 <= 0 or ma20 <= 0 or ma60 <= 0:
        return None
    vals = [ma5, ma20, ma60]
    compression = (max(vals) - min(vals)) / min(vals)
    if compression >= 0.05:
        return 'trending'

    # 短期均線糾結，進一步判斷是「真盤整」還是「趨勢中休息」
    if hist is None or len(hist) < 20 or 'High' not in hist.columns or 'Low' not in hist.columns:
        return 'ranging'

    _window = hist.tail(min(lookback, len(hist)))
    window_high = float(_window['High'].max())
    window_low = float(_window['Low'].min())
    if window_low <= 0 or window_high <= 0:
        return 'ranging'

    advance_pct = (window_high - window_low) / window_low * 100
    curr_price = float(hist['Close'].iloc[-1])
    # 回檔幅度用「這波漲幅本身」當分母(費波納契回撤算法)，不是除以最高價
    # 本身——後者在高基期股票上會失真，見開發歷程.md的詳細案例說明。
    _advance_amount = window_high - window_low
    retracement_pct = ((window_high - curr_price) / _advance_amount * 100) if _advance_amount > 0 else 100

    if advance_pct >= advance_threshold_pct and retracement_pct <= max_retracement_pct:
        return 'trend_resting'
    return 'ranging'


def evaluate_rsi_dual_mode(rsi_val, rsi_prev=None, regime=None):
    """
    RSI雙版本判斷——依classify_trend_regime()判斷出的regime，切換兩套完全
    不同（甚至相反）的RSI判斷哲學：

    regime='trending'（動能追蹤版，依附件06）：
      RSI>50 且比前一日高（上升）→ strong，多頭力道增強
      RSI<50，或比前一日低（下降）→ weak，空頭佔優
      其餘（=50或持平、缺前一日資料）→ neutral

    regime='trend_resting'（第三態，總指揮官這輪要求新增：趨勢中休息，
    介於動能追蹤版跟均值回歸版之間，刻意不套用兩邊任一邊的極端判斷）：
      本質是趨勢股，只是短期在整理消化——這時RSI偏低不代表「超賣可以
      搶反彈」（均值回歸版會誤導你搶短期買點，但真正的大浪還沒回來，
      容易套在半山腰），RSI偏高也不代表「動能已經確認」（trending版
      會太早給strong訊號，實際上還在整理、隨時可能再次拉回測試）。
      RSI>50 且上升 → strong，但標註「休息後重新表態」（比trending版
      更保守的說法，因為還沒脫離整理區）
      RSI<40（拉回明顯加深，比trending版的<50門檻更寬容，允許整理期
      RSI合理地低於50而不觸發警訊）→ weak，標註「拉回加深，留意是否
      真的轉弱」（這是唯一該提高警覺的情況——如果休息期RSI持續破底，
      可能代表這次不是單純休息，是真的要轉弱了）
      其餘（40~50之間，或50以上但沒有上升）→ neutral，「整理中，等
      表態」——這是這個regime裡最常見的狀態，誠實反映「現在還看不出
      答案，該觀望」，不勉強給方向。

    regime='ranging'（均值回歸版，我們原本的邏輯，維持不變）：
      RSI>70 → weak，過熱，有回檔風險
      RSI<30 → strong，超賣，有反彈機會
      其餘（30~70中性區） → neutral

    regime=None或無法判斷（例如均線缺值）：兩套都不套用，誠實回傳
    verdict='neutral'、label='無法判斷'，不假裝有答案。

    rsi_prev：前一日RSI值，選填——只有trending/trend_resting模式判斷
    「上升/下降」時需要，ranging模式不需要這個參數。

    回傳 dict：{verdict, label, regime, detail}
    """
    if rsi_val is None:
        return None
    rsi_val = float(rsi_val)

    if regime == 'trending':
        is_rising = (rsi_prev is not None and rsi_val > float(rsi_prev))
        is_falling = (rsi_prev is not None and rsi_val < float(rsi_prev))
        if rsi_val > 50 and is_rising:
            return {"verdict": "strong", "label": "多頭力道增強", "regime": regime,
                    "detail": f"RSI {rsi_val:.0f}（動能追蹤版）：>50且比前一日上升，多頭力道增強。"}
        if rsi_val < 50 or is_falling:
            return {"verdict": "weak", "label": "空頭佔優", "regime": regime,
                    "detail": f"RSI {rsi_val:.0f}（動能追蹤版）：<50或比前一日下降，空頭佔優。"}
        return {"verdict": "neutral", "label": "中性", "regime": regime,
                "detail": f"RSI {rsi_val:.0f}（動能追蹤版）：方向不明確，續觀察。"}

    if regime == 'trend_resting':
        is_rising = (rsi_prev is not None and rsi_val > float(rsi_prev))
        if rsi_val > 50 and is_rising:
            return {"verdict": "strong", "label": "休息後重新表態", "regime": regime,
                    "detail": f"RSI {rsi_val:.0f}（趨勢休息版）：>50且上升，可能結束整理、重新表態。"}
        if rsi_val < 40:
            return {"verdict": "weak", "label": "拉回加深，留意轉弱", "regime": regime,
                    "detail": f"RSI {rsi_val:.0f}（趨勢休息版）：<40，拉回比正常整理更深，"
                              f"留意這次是不是真的要轉弱，不只是單純休息。"}
        return {"verdict": "neutral", "label": "整理中，等表態", "regime": regime,
                "detail": f"RSI {rsi_val:.0f}（趨勢休息版）：仍在整理消化，方向還沒確認，觀望為主。"}

    if regime == 'ranging':
        if rsi_val > 70:
            return {"verdict": "weak", "label": "過熱警示", "regime": regime,
                    "detail": f"RSI {rsi_val:.0f}（均值回歸版）：>70過熱，有回檔風險。"}
        if rsi_val < 30:
            return {"verdict": "strong", "label": "超賣機會", "regime": regime,
                    "detail": f"RSI {rsi_val:.0f}（均值回歸版）：<30超賣，有反彈機會。"}
        return {"verdict": "neutral", "label": "中性", "regime": regime,
                "detail": f"RSI {rsi_val:.0f}（均值回歸版）：落在30-70中性區間。"}

    return {"verdict": "neutral", "label": "無法判斷", "regime": None,
            "detail": "均線資料不足，無法判斷目前是趨勢股還是盤整股，RSI暫不判斷。"}


# ==============================================================================
# 三之六、產業分類/固定龍頭對照表（R96新增）——從warroom_v160.py搬出核心
# 版本，供不能有Streamlit依賴的system_scheduler.py共用，單一事實來源。
# ==============================================================================
FIXED_INDUSTRY_LEADERS = {
    "半導體業": ("2330", "台積電"),
    "電腦及週邊設備業": ("2382", "廣達"),
    "光電業": ("3008", "大立光"),
    "通信網路業": ("2412", "中華電"),
    "電子零組件業": ("2308", "台達電"),
    "電子通路業": ("3702", "大聯大"),
    "其他電子業": ("2317", "鴻海"),
    "金融保險業": ("2881", "富邦金"),
    "塑膠工業": ("1301", "台塑"),
    "鋼鐵工業": ("2002", "中鋼"),
    "汽車工業": ("2207", "和泰車"),
    "航運業": ("2603", "長榮"),
    "食品工業": ("1216", "統一"),
    "水泥工業": ("1101", "台泥"),
    "貿易百貨": ("2912", "統一超"),
    "橡膠工業": ("2105", "正新"),
    "電器電纜": ("1605", "華新"),
    # 【R98續R6】產業對照來源(FinMind industry_category)對某些族群用的名稱
    # 跟上面細分類差一兩個字，導致對不到→gate2龍頭永遠「缺龍頭資料」。這裡
    # 補命名別名，指到同一個龍頭。查證：地圖用「金融保險」(70檔)但上面鍵是
    # 「金融保險業」；用「其他電子類」(53檔)但上面鍵是「其他電子業」。純字串
    # 對應、100%正確。至於「電子工業」(299檔)這種粗分類沒有對應細龍頭，改由
    # 每日動態龍頭對照(stage 另建)處理，不在這裡硬塞。
    "金融保險": ("2881", "富邦金"),
    "其他電子類": ("2317", "鴻海"),
}


def is_fixed_industry_leader(symbol, stock_to_ind=None):
    """【2026-10-15】symbol 本身是不是它所屬產業的固定龍頭（華新＝電器電纜龍頭等）。
    三關第二關是「跟龍頭比」，自己就是龍頭時沒有可比的對象（過去被標成『缺龍頭資料』且永遠 pending）。"""
    if stock_to_ind is None:
        stock_to_ind, _ = fetch_industry_map_raw()
    ind = stock_to_ind.get(symbol)
    return bool(ind and ind in FIXED_INDUSTRY_LEADERS and FIXED_INDUSTRY_LEADERS[ind][0] == symbol)


def fetch_industry_map_raw():
    """
    【R96搬移自warroom_v160.py的fetch_industry_map】用FinMind TaiwanStockInfo
    一次性批次拉取產業分類——這裡是「不含Streamlit快取裝飾器」的核心版本，
    warroom_v160.py的fetch_industry_map()改成薄薄一層@st.cache_data包裝這裡，
    system_scheduler.py（排程端）直接呼叫這個版本，兩邊共用同一份抓取邏輯，
    不重複維護。

    回傳 (stock_to_industry, industry_to_stocks) 兩個字典；查詢失敗回傳
    ({}, {})，不編造資料。
    """
    url = 'https://api.finmindtrade.com/api/v4/data'
    try:
        payload = _finmind_get(url, {'dataset': 'TaiwanStockInfo'}, max_retries=2, timeout=20)
        df = pd.DataFrame(payload.get('data', []))
        if df.empty or 'industry_category' not in df.columns:
            return {}, {}
        stock_to_ind = dict(zip(df['stock_id'], df['industry_category']))
        ind_to_stocks = {}
        for sid, ind in stock_to_ind.items():
            if not ind:
                continue
            ind_to_stocks.setdefault(ind, []).append(sid)
        return stock_to_ind, ind_to_stocks
    except Exception as e:
        print(f"[fetch_industry_map_raw-診斷] 抓產業分類失敗：{type(e).__name__}: {e}")
        return {}, {}


def get_industry_leader_for_symbol(symbol, stock_to_ind=None):
    """
    【R96新增】給一個股票代號，查它的固定龍頭代號——5分K三關第二關要用，
    system_scheduler.py排程端專用的輕量版（只查FIXED_INDUSTRY_LEADERS這份
    固定表，不像warroom_v160.py的get_industry_leader_proxy()還有「查不到
    固定表就動態算成交值最高同業」那層退回邏輯——排程端要的是穩定、
    低成本、不製造額外API爆量請求的版本，查不到固定表就誠實回傳None，
    不動態延伸查詢）。

    stock_to_ind: fetch_industry_map_raw()回傳的stock_to_industry字典，
    留None時這裡會自己呼叫一次（多一次API成本，呼叫端如果已經有這份
    對照表，建議傳進來重複使用）。

    回傳 (leader_code, leader_name) 或 (None, None)。自己就是龍頭時
    （symbol本身剛好是它產業的固定龍頭）也回傳(None, None)，跟
    get_industry_leader_proxy()的exclude_code邏輯一致——「自己是不是
    自己的龍頭」沒有意義。
    """
    if stock_to_ind is None:
        stock_to_ind, _ = fetch_industry_map_raw()
    ind = stock_to_ind.get(symbol)
    if not ind or ind not in FIXED_INDUSTRY_LEADERS:
        return None, None
    leader_code, leader_name = FIXED_INDUSTRY_LEADERS[ind]
    if leader_code == symbol:
        return None, None
    return leader_code, leader_name


# ==============================================================================
# 三之七、5分K三關（查15，Step 3，R96新增）——第一關9:30量價配合、第二關
# 族群內個股強弱、第三關拉回量價，循序判斷，第三關複用swing版拉回體檢。
# ==============================================================================
def bars_to_hist_df(bars):
    """
    把intraday_5min_bars資料表查出來的一批列（dict或Row，需要有bar_time/
    open/high/low/close/volume欄位）轉成find_attack_bar()/
    evaluate_pullback_health()吃的DataFrame格式（Open/High/Low/Close/Volume
    欄位，依bar_time排序，索引是bar_time字串）。

    bars: list of dict，例如Supabase查詢回來的.data。缺值的列（open為None，
    代表那根K棒輪詢期間完全沒抓到樣本）會被跳過，不強行塞入NaN造成後續
    計算出錯。

    回傳pandas.DataFrame，沒有任何有效列時回傳空DataFrame（呼叫端既有的
    「len(hist)<6直接回None」防呆會自然接住這個情況）。
    """
    rows = []
    for b in sorted(bars, key=lambda x: x.get('bar_time', '')):
        o, h, l, c, v = b.get('open'), b.get('high'), b.get('low'), b.get('close'), b.get('volume')
        if o is None or h is None or l is None or c is None:
            continue
        rows.append({'bar_time': b.get('bar_time'), 'Open': o, 'High': h, 'Low': l,
                     'Close': c, 'Volume': v if v is not None else 0.0})
    if not rows:
        return pd.DataFrame(columns=['Open', 'High', 'Low', 'Close', 'Volume'])
    df = pd.DataFrame(rows).set_index('bar_time')
    return df


def evaluate_930_gate1(bars, end_label=False):
    """
    5分K三關·第一關：9:30量價配合——今天方向出來了沒有？（依附件17完整版，
    累積清單第3項：升級成5態輸出，取代原本pass/fail二分）

    【R96升級】原本只有pass/fail二分，依附件20/21簡化版設計。這輪重新
    核對附件17（同一關的完整版）才發現原作者實際上分5種狀態，不是二分：
      強勢多方：實體長紅，量≥前一根1.5倍 → 續抱/加碼
      弱勢多方：小紅或帶上影線，量放大或持平 → 觀察/不追高
      弱勢空方：小黑或帶下影線，量放大或持平 → 減碼/觀望
      強勢空方：實體長黑，量≥前一根1.5倍 → 出場/停損
      多空不明：十字線或極小K，縮量或不穩定 → 觀望為主
    二分版會把「弱勢多方(觀察)」跟「多空不明(觀望)」都判成同一個fail，
    但原作者明確區分這兩種處置不一樣——這裡改成5態，不再壓縮成二分。

    實體大小判斷：body_ratio = |收盤-開盤| / (最高-最低)，>=60%算「長」，
    否則算「小」；range本身極小或body_ratio<15%算「十字線/不明」。
    量能：vol_ratio_pct(這根量相對前一根的%) >=150%算「強」，>=80%算
    「放大或持平」，<50%算「縮量不穩」。
    跌破開盤低點時，不管K棒本身長相，直接判定至少是空方（強弱依量能
    決定），因為跌破低點是原始2關版就強調的關鍵確認，不因為升級成5態
    就丟掉這個判斷。

    bars: bars_to_hist_df()整理過的DataFrame，或原始list of dict皆可。

    【2026-10-06 新增 end_label】bar_time 一律是 K 棒「起始」時間（09:25 這根＝09:25~09:30）。
    end_label=False（輪詢模式，維持舊行為）：「9:25 棒／9:30 棒」取起始標記 09:25／09:30，也就是要等到 09:35 才完整。
    end_label=True（快照模式，台灣券商軟體「以結束時間標記」的慣用說法）：「9:25 棒／9:30 棒」＝起始 09:20／09:25 這兩根，
    9:30 整就完整，所以快照可以在 09:30 抓一次就判斷（容忍窗口同步前移 5 分鐘）。

    回傳 dict：{verdict, label, action, vol_ratio_pct, detail}
    verdict固定是 'strong_bull'/'weak_bull'/'weak_bear'/'strong_bear'/
    'unclear' 五選一（找不到資料時是'unknown'，這是第六種，代表資料
    不足，跟'unclear'的「方向不明」意義不同，不要混用）。
    """
    df = bars if isinstance(bars, pd.DataFrame) else bars_to_hist_df(bars)
    # 【R98續53修正，總指揮官指出「最早兩根」沒有時間容忍限制，語意上
    # 是錯的】原本R98續47的修復雖然解決「永遠卡在unknown」，但如果排程
    # 延遲到11點才抓到前兩根K棒，用「最早兩根」硬套「9:30量價判斷」的
    # 框架，衡量的其實是完全不同的市場情境(盤中盤整 vs 開盤動能)，判斷
    # 結果在語意上是錯的，不只是「參考價值打折扣」。
    #
    # 這裡加上時間容忍窗口：只有第一根K棒落在09:20~09:40之間(抓開盤後
    # 最多10分鐘緩衝)才進行判斷；超出這個窗口，明確回傳新的verdict=
    # 'stale'狀態(跟'unknown'區分：'unknown'是「資料還不夠、繼續等」，
    # 'stale'是「資料存在但已經錯過能代表開盤動能的時間窗口，繼續等也
    # 沒用」)，不會產生一個看似正常、實際上語意錯誤的verdict。
    _TOLERANCE_START, _TOLERANCE_END = ("09:15", "09:35") if end_label else ("09:20", "09:40")
    _K25, _K30 = ("09:20", "09:25") if end_label else ("09:25", "09:30")
    _sorted_idx = sorted(df.index)
    if len(_sorted_idx) < 2:
        return {"verdict": "unknown", "label": "資料不足", "action": "等待資料",
                "vol_ratio_pct": None,
                "detail": f"目前只蒐集到{len(_sorted_idx)}根5分K，至少需要2根才能判斷第一關。"}
    _t25, _t30 = _sorted_idx[0], _sorted_idx[1]
    # 【R99修復】輪詢通常在09:24才啟動，第一根K棒是只含約1分鐘樣本的「殘缺09:20棒」，
    # 且它的volume必為None（沒有前一筆累計量可相減）。原本取「最早兩根」就會拿
    # 殘缺棒當b25，量比永遠算不出來(None)。這裡優先明確取09:25與09:30兩根完整棒
    # （兩根的量都是相鄰累計量相減，可信）；其中任一根不存在才退回舊的「最早兩根」。
    if _K25 in df.index and _K30 in df.index:
        _t25, _t30 = _K25, _K30
    if not (_TOLERANCE_START <= _t25 <= _TOLERANCE_END):
        return {"verdict": "stale", "label": "已過開盤判斷窗口", "action": "今天gate1判斷不出來",
                "vol_ratio_pct": None,
                "detail": f"最早蒐集到的K棒是{_t25}，已經超出{_TOLERANCE_START}~{_TOLERANCE_END}這個能代表開盤動能的"
                          f"合理容忍窗口(排程延遲太嚴重)，繼續等也沒有意義——用這個時間點的K棒"
                          f"套用9:30量價判斷框架，衡量的是完全不同的市場情境，硬判斷出來的結果"
                          f"語意上是錯的，這裡誠實回報判斷不出來，不假裝正常運作。"}
    _delay_note = "" if (_t25 == _K25 and _t30 == _K30) else \
        f"(排程延遲：實際用{_t25}/{_t30}這兩根，非精準{_K25}/{_K30}，仍在容忍窗口內，基本可信)"

    b25, b30 = df.loc[_t25], df.loc[_t30]
    body = abs(b30['Close'] - b30['Open'])
    day_range = b30['High'] - b30['Low']
    body_ratio = (body / day_range) if day_range > 0 else 0.0
    is_red = bool(b30['Close'] > b30['Open'])
    is_black = bool(b30['Close'] < b30['Open'])
    is_long_body = bool(body_ratio >= 0.6)
    is_doji = bool(day_range <= 0 or body_ratio < 0.15)

    vol_ratio_pct = round((b30['Volume'] / b25['Volume']) * 100, 1) if b25['Volume'] > 0 else None
    vol_strong = bool(vol_ratio_pct is not None and vol_ratio_pct >= 150)
    vol_ok = bool(vol_ratio_pct is not None and vol_ratio_pct >= 80)
    vol_thin = bool(vol_ratio_pct is not None and vol_ratio_pct < 50)

    open_low_proxy = min(b25['Low'], b30['Low'])
    breaks_open_low = bool(b30['Close'] < open_low_proxy)

    _vt = f"{vol_ratio_pct}%" if vol_ratio_pct is not None else "—"

    if is_doji or vol_thin:
        return {"verdict": "unclear", "label": "多空不明", "action": "觀望為主",
                "vol_ratio_pct": vol_ratio_pct,
                "detail": f"9:30十字線或極小K棒（實體佔比{body_ratio*100:.0f}%），"
                          f"或量能縮到{_vt}明顯不穩定，方向未明，觀望為主。{_delay_note}"}

    if breaks_open_low or is_black:
        if is_long_body and vol_strong and not is_red:
            return {"verdict": "strong_bear", "label": "強勢空方", "action": "出場/停損",
                    "vol_ratio_pct": vol_ratio_pct,
                    "detail": f"9:30實體長黑，量能達前一根的{_vt}（≥150%），空方控盤，"
                              f"今天方向偏空，手上的多單該走了。{_delay_note}"}
        return {"verdict": "weak_bear", "label": "弱勢空方", "action": "減碼/觀望",
                "vol_ratio_pct": vol_ratio_pct,
                "detail": f"9:30小黑或跌破開盤低點，量能{_vt}放大或持平，空方有壓力但力道不強，"
                          f"減碼觀望，不建議續抱。{_delay_note}"}

    if is_red:
        if is_long_body and vol_strong:
            return {"verdict": "strong_bull", "label": "強勢多方", "action": "續抱/加碼",
                    "vol_ratio_pct": vol_ratio_pct,
                    "detail": f"9:30實體長紅，量能達前一根的{_vt}（≥150%），多方控盤，"
                              f"今天方向偏多，手上的單子可以抱。{_delay_note}"}
        if vol_ok:
            return {"verdict": "weak_bull", "label": "弱勢多方", "action": "觀察/不追高",
                    "vol_ratio_pct": vol_ratio_pct,
                    "detail": f"9:30小紅或帶上影線，量能{_vt}放大或持平，多頭有撐但力道不強，"
                              f"觀察為主，不建議追高。{_delay_note}"}

    return {"verdict": "unclear", "label": "多空不明", "action": "觀望為主",
            "vol_ratio_pct": vol_ratio_pct,
            "detail": f"9:30量能{_vt}，型態跟量能組合不明確，觀望為主。{_delay_note}"}


def evaluate_overnight_flip_candidate(live_price, live_volume_lots, prev_close, hist_volumes_shares,
                                      min_gain_pct=9.5, min_vol_multiple=2.0, min_vol_lots=3000):
    """
    【R99新增，隔日沖進場篩選的純函式版】把stage_overnight_flip_scan裡巢狀的
    判斷抽出來，單位在這裡明確處理並可單元測試。

    【單位bug根因】Shioaji snapshot.total_volume 與 TWSE MIS 的累積成交量是「張」；
    yfinance 日K的 Volume 是「股」(1張=1000股)。原本程式直接拿「張」去跟「股」的
    5日均量比，量比被壓低約1000倍，16次執行0檔候選（量能條件在數學上幾乎不可能達成）。

    live_volume_lots：即時累計成交量（張）。hist_volumes_shares：近5日日K成交量（股）。
    回傳 dict：{passed, gain_pct, vol_multiple, vol_lots, reason}；資料不足時 passed=False、
    reason說明原因，gain_pct/vol_multiple 可能為 None。vol_multiple 即使沒過門檻也會回傳，
    供呼叫端做量級自我檢查（canary）。
    """
    out = {"passed": False, "gain_pct": None, "vol_multiple": None, "vol_lots": None, "reason": ""}
    try:
        if not prev_close or prev_close <= 0 or not live_price or live_price <= 0:
            out["reason"] = "價格資料不足"
            return out
        gain_pct = (float(live_price) - float(prev_close)) / float(prev_close) * 100
        out["gain_pct"] = round(gain_pct, 2)
        vols = [float(v) for v in (hist_volumes_shares or []) if v is not None]
        avg_vol_shares = (sum(vols) / len(vols)) if vols else 0.0
        if avg_vol_shares <= 0:
            out["reason"] = "歷史均量不足"
            return out
        live_shares = float(live_volume_lots or 0) * 1000.0   # 張→股，與日K同單位
        out["vol_lots"] = round(float(live_volume_lots or 0), 1)
        out["vol_multiple"] = round(live_shares / avg_vol_shares, 2)
        if gain_pct < min_gain_pct:
            out["reason"] = "漲幅不足"
        elif out["vol_multiple"] < min_vol_multiple:
            out["reason"] = "量比不足"
        elif float(live_volume_lots or 0) < min_vol_lots:
            out["reason"] = "成交張數不足"
        else:
            out["passed"] = True
            out["reason"] = "符合"
        return out
    except (ValueError, TypeError):
        out["reason"] = "資料型別異常"
        return out


def evaluate_gate2_leader_deviation(stock_gain_pct, leader_gain_pct, ratio_threshold=1.5):
    """
    5分K三關·第二關：族群內個股強弱——你手上的是龍頭還是跟風？（依附件22）

    規則（依附件22範例回推：龍頭+4.2%、跟風+6.5%被判「領先龍頭過多」，
    6.5/4.2≈1.55，取整數1.5倍當門檻——見這輪討論確認過的建議值）：
      龍頭有在動（漲幅>0）+ 你的股跟漲，但漲幅沒有超過龍頭的1.5倍
      → 合格續抱，資金健康擴散
      龍頭沒動（漲幅<=0）你卻大漲，或你的漲幅超過龍頭1.5倍以上
      → 不合格，小鬼當家，主力拉高出貨機率高

    stock_gain_pct/leader_gain_pct：盤中漲幅（%），例如4.2代表+4.2%。

    回傳 dict：{verdict, label, detail, deviation_ratio}
    """
    if leader_gain_pct is None or stock_gain_pct is None:
        return {"verdict": "unknown", "label": "資料不足", "deviation_ratio": None,
                "detail": "缺少龍頭或個股的盤中漲幅資料，無法判斷第二關。"}

    if leader_gain_pct <= 0:
        return {"verdict": "fail", "label": "龍頭沒動，小鬼當家", "deviation_ratio": None,
                "detail": f"族群龍頭漲幅{leader_gain_pct}%（沒有在動），你的股卻自己漲，"
                          f"跟風股領漲不健康，主力拉高出貨機率高。"}

    deviation_ratio = round(stock_gain_pct / leader_gain_pct, 2)
    if stock_gain_pct > 0 and deviation_ratio <= ratio_threshold:
        return {"verdict": "pass", "label": "跟龍頭同步，健康擴散", "deviation_ratio": deviation_ratio,
                "detail": f"你的股漲幅是龍頭的{deviation_ratio}倍（≤{ratio_threshold}倍），"
                          f"漲幅跟龍頭接近，資金是健康的擴散，可以續抱。"}
    return {"verdict": "fail", "label": "領先龍頭過多", "deviation_ratio": deviation_ratio,
            "detail": f"你的股漲幅是龍頭的{deviation_ratio}倍（>{ratio_threshold}倍），"
                      f"漲幅遠超龍頭、乖離過大，小鬼當家，主力拉高出貨機率高。"}


def evaluate_gate2_leader_deviation_short(stock_decline_pct, leader_decline_pct, ratio_threshold=1.5):
    """
    【R97新增，空方版第二關，見開發歷程.md「空方gate2規劃」章節】跟多方版
    (evaluate_gate2_leader_deviation)結構對稱，但依市場結構特性調整，
    不是機械式符號鏡射：

    跟多方版的關鍵差異：
    1. 不檢查量能——實戰經驗指出「做空不一定要有量，無量下跌對量的要求
       沒那麼高」（多方需要買盤才能推升，空方只要沒人接就會跌），加量能
       門檻會誤殺健康的無量陰跌。
    2. 「小鬼當家」的判定方向相反：多方是「領先龍頭過多=主力出貨」，
       空方是「領先龍頭過多下跌=個股自身利空，非族群性弱勢，急殺後容易
       利空出盡反彈」，跟族群性的健康補跌是不同性質。

    規則：
      龍頭有在跌（跌幅>0，這裡跌幅用正數表示，例如3.5代表跌3.5%）+
      你的股跟跌，跌幅沒有超過龍頭的1.5倍
      → 合格，族群資金整體撤退，健康的空方擴散
      龍頭沒跌（跌幅<=0）你卻重挫，或你的跌幅超過龍頭1.5倍以上
      → 不合格，個股自身利空非族群性，急殺急拉風險高，當沖空風險高

    stock_decline_pct/leader_decline_pct：盤中跌幅（%，用正數表示，
    例如3.5代表跌3.5%，不是-3.5）——呼叫端計算時記得轉成正數再傳進來，
    避免跟多方版的正負號語意搞混。

    回傳 dict：{verdict, label, detail, deviation_ratio}，格式跟多方版一致
    方便呼叫端統一處理。
    """
    if leader_decline_pct is None or stock_decline_pct is None:
        return {"verdict": "unknown", "label": "資料不足", "deviation_ratio": None,
                "detail": "缺少龍頭或個股的盤中跌幅資料，無法判斷空方第二關。"}

    if leader_decline_pct <= 0:
        return {"verdict": "fail", "label": "龍頭沒跌，個股單獨走弱", "deviation_ratio": None,
                "detail": f"族群龍頭跌幅{leader_decline_pct}%（沒有在跌），你的股卻自己重挫，"
                          f"不是族群性弱勢，缺乏持續下殺的族群動能支撐，當沖空風險較高。"}

    deviation_ratio = round(stock_decline_pct / leader_decline_pct, 2)
    if stock_decline_pct > 0 and deviation_ratio <= ratio_threshold:
        return {"verdict": "pass", "label": "跟龍頭同步下跌，健康補跌", "deviation_ratio": deviation_ratio,
                "detail": f"你的股跌幅是龍頭的{deviation_ratio}倍（≤{ratio_threshold}倍），"
                          f"跌幅跟龍頭接近，族群資金整體撤退，是健康的空方擴散。"}
    return {"verdict": "fail", "label": "領跌過多，個股自身利空", "deviation_ratio": deviation_ratio,
            "detail": f"你的股跌幅是龍頭的{deviation_ratio}倍（>{ratio_threshold}倍），"
                      f"跌得比族群兇太多，多半是個股自身利空而非族群性弱勢，"
                      f"急殺後容易利空出盡反彈，當沖空風險高。"}


def evaluate_short_position_precheck(hist, lookback_days=20, max_decline_from_high_pct=20.0):
    """
    【R97新增，空方防接刀機制，見開發歷程.md】依實戰經驗「高檔剛轉弱才空，
    不追殺已經跌深的股票」——放空的價值在於「風險有限、利潤空間大」，
    如果股票已經跌了一大段，繼續空的下檔空間有限，但軋空/反彈風險無限，
    這是空方特有、多方沒有對稱情況的風控（多方沒有「追高買在阿呆谷」這種
    對稱的位置風險，因為多方買進的下檔風險本來就有限，是股價歸零；空方
    下檔"利潤"有限但上檔"風險"無限，位置检查更重要）。

    做法：檢查目前股價相對過去lookback_days天內最高價，跌幅是否已經超過
    max_decline_from_high_pct——超過就代表「已經跌深」，不建議再新建空單
    （不是不能追蹤，是不建議「新建」部位，避免接刀）。

    hist: 日K DataFrame（需有High/Close欄位），通常是fetch_price_hist()
    或fetch_finmind_stock_price()的回傳值。

    回傳 dict：{verdict, label, detail, decline_from_high_pct}
    verdict: 'ok'（位置健康，可以考慮新建空單）／'too_deep'（已經跌深，
    不建議新建空單，避免接刀）／'unknown'（資料不足）。
    """
    if hist is None or hist.empty or 'High' not in hist.columns or 'Close' not in hist.columns:
        return {"verdict": "unknown", "label": "資料不足", "decline_from_high_pct": None,
                "detail": "缺少日K資料，無法判斷是否已經跌深。"}
    recent = hist.tail(lookback_days)
    if recent.empty:
        return {"verdict": "unknown", "label": "資料不足", "decline_from_high_pct": None,
                "detail": "近期日K資料不足，無法判斷是否已經跌深。"}
    recent_high = float(recent['High'].max())
    cur_close = float(hist['Close'].iloc[-1])
    if recent_high <= 0:
        return {"verdict": "unknown", "label": "資料異常", "decline_from_high_pct": None,
                "detail": "近期最高價異常，無法判斷。"}
    decline_pct = round((recent_high - cur_close) / recent_high * 100, 2)
    if decline_pct > max_decline_from_high_pct:
        return {"verdict": "too_deep", "label": "已跌深，不建議新建空單",
                "decline_from_high_pct": decline_pct,
                "detail": f"目前價格已經比近{lookback_days}天高點回落{decline_pct}%"
                          f"（超過{max_decline_from_high_pct}%），下檔空間有限但反彈/軋空風險"
                          f"無限，不建議在這個位置新建空單，只適合觀望或考慮回補既有空單。"}
    return {"verdict": "ok", "label": "位置健康，高檔剛轉弱", "decline_from_high_pct": decline_pct,
            "detail": f"目前價格僅比近{lookback_days}天高點回落{decline_pct}%"
                      f"（未超過{max_decline_from_high_pct}%），位置在相對高檔，"
                      f"符合「高檔剛轉弱」的放空條件。"}


def evaluate_short_gate3_rebound(bars):
    """【2026-10-15 老闆指示：空方第三關「反彈無力確認」硬條件版】
    進場前（約 10:02）檢查：09:55 那根（約 10:00）的收盤價，必須「低於」當天第一根（09:00）的開盤價。
    收在開盤價之上＝早盤的跌幅已被反彈完全收復，空單論點被推翻，不進場。
    為什麼不放在 9:30 的三關裡：這條要看 09:00~10:00 整段，9:30 時還看不到；所以掛在進場執行前當第三關。
    回傳 {"verdict": "pass"|"fail"|"unknown", "label", "open", "last_close", "change_pct", "bars"}。
    unknown（資料不足）不擋單，誠實標示，不假裝算出結果：
      K 棒不足 6 根／第一根不是 09:00~09:05（不是真正的開盤價）／最後一根早於 09:45（還沒走到 10:00 附近）。
    樣本與限制（10/15 探索性回測，54 筆空單、6~12 個交易日、未扣成本）：收盤高於開盤組平均 0.00%、勝率 57%；
    低於或等於開盤組平均 +0.43%、勝率 62.5%。樣本小，僅作硬性底線，不是最佳化門檻。
    """
    df = bars_to_hist_df(bars or [])
    out = {"verdict": "unknown", "label": "", "open": None, "last_close": None, "change_pct": None,
           "bars": int(len(df))}
    if len(df) < 6:
        out["label"] = f"第三關（反彈無力確認）資料不足：K棒只有{len(df)}根（需≥6），不擋單"
        return out
    first_t, last_t = str(df.index[0]), str(df.index[-1])
    if first_t > "09:05":
        out["label"] = f"第三關（反彈無力確認）資料不足：第一根K棒是{first_t}，不是開盤價，不擋單"
        return out
    if last_t < "09:45":
        out["label"] = f"第三關（反彈無力確認）資料不足：最後一根K棒只到{last_t}（需≥09:45），不擋單"
        return out
    day_open = float(df["Open"].iloc[0])
    last_close = float(df["Close"].iloc[-1])
    if day_open <= 0:
        out["label"] = "第三關（反彈無力確認）資料異常：開盤價≤0，不擋單"
        return out
    chg = round((last_close / day_open - 1) * 100, 2)
    out.update({"open": day_open, "last_close": last_close, "change_pct": chg})
    if last_close >= day_open:
        out["verdict"] = "fail"
        out["label"] = (f"第三關（反彈無力確認）不合格：{last_t}棒收盤{last_close:g}≥開盤{day_open:g}"
                        f"（{chg:+.2f}%），反彈已收復起點，空單不進場")
    else:
        out["verdict"] = "pass"
        out["label"] = f"第三關（反彈無力確認）通過：{last_t}棒收盤{last_close:g}<開盤{day_open:g}（{chg:+.2f}%）"
    return out


# 【2026-10-16】多方第一關否決開關。回測（gate1_backtest：永豐 1 分K→5 分K、成交值前 149 檔、265 個交易日、37,329 個股票日）：
# 第一關判多／判空之後的超額報酬都在 ±0.1% 內、方向與預期相反（判多 −0.03%、判空 +0.02%，到收盤），遠小於成本 0.585%；
# 候選條件版（前晚評分≥6 多方）只有 9 筆無法判斷。→ 多方第一關改「僅參考」，不再讓整體不合格。
# 空方維持 10/15 老闆規則（第一關須明確偏空）：候選條件版空方 n=86，判空後到收盤 −0.43%（有利空方）、判多後 +0.74%（不利），
# 方向與規則一致但樣本小、不顯著（t 約 ±1），維持不變並持續累積。詳見專案文件《第一關單根K回測_20261016》。
LONG_GATE1_VETO = False
# 【2026-10-17 老闆核可五點方案】多方第二關（跟龍頭比）、第三關（拉回體檢）也改「僅參考」。
# 回測（gate23_backtest，永豐 1 分K、約 1 年）：多方第二關合格／不合格、第三關強／弱，之後到收盤與隔日的超額都在 ±0.1% 內、t 值不顯著，
# 沒有分辨力；空方第三關（10:00 收盤＜開盤）在候選上有效（t≈±2.4），維持否決。多方有效進場提示改由盤中研究 part_f 的型態回測決定。
LONG_GATE23_VETO = False
# 實際數據（老闆：不能只寫僅參考）。來源：gate23_bt（永豐 1 分K→5 分K，隨機 120 檔、近 200 日曆天、多方 5,736 個股票日；超額＝扣同日全部樣本平均）。
# 5 年版本由盤中 5 年快取（intraday_hist_bt）回補中，出爐後更新這兩行。
LONG_GATE2_EVIDENCE = "回測：合格 隔日 +0.18%／收盤 −0.02%（801 筆）vs 不合格 隔日 −0.05%／收盤 +0.01%（3,939 筆），t 都 <2，無分辨力"
LONG_GATE3_EVIDENCE = "回測：拉回偏弱 隔日 +0.38%（125 筆）vs 強 +0.09%（215 筆），弱反而較好，無分辨力"


def evaluate_930_three_gate(stock_bars, *args, **kwargs):
    """見 _evaluate_930_three_gate_core。多方第一關僅參考時，把參考說明加在整體標籤前面。"""
    r = _evaluate_930_three_gate_core(stock_bars, *args, **kwargs)
    note = r.get("gate1_advisory")
    if note and r.get("overall_label"):
        r["overall_label"] = f"{note}；{r['overall_label'].replace('第一關合格，', '').replace('第一關合格、', '')}"
    return r


def _evaluate_930_three_gate_core(stock_bars, leader_bars=None, direction='long', daily_hist=None,
                            stock_day_open=None, leader_day_open=None, strict_gate2=True, end_label=False,
                            self_is_leader=False):
    """
    5分K三關（查15）整合判斷——第一關過不了就停，過了才繼續第二關，
    第二關過了才繼續追蹤第三關（複用Step 3的evaluate_pullback_health）。

    stock_bars: 該股票的5分K列表（list of dict，intraday_5min_bars格式）
    leader_bars: 該股票所屬產業龍頭的5分K列表，格式相同，選填——沒有
    提供時第二關無法判斷（verdict='unknown'，不是fail，誠實區分「資料
    不足」跟「條件不合格」這兩種不同情況）。

    【R97新增direction參數，見開發歷程.md「空方gate2規劃」】'long'（預設，
    原本行為不變）或'short'。direction='short'時：
    - gate1：strong_bull/weak_bull才算「這個方向不合格，停止追蹤」（多方
      訊號代表空方論點被推翻），strong_bear/weak_bear/unclear繼續往下看
      （跟多方相反）。
    - gate2：改用evaluate_gate2_leader_deviation_short()，語意是「跟龍頭
      同步下跌才健康」而不是同步上漲。
    - gate3：本函式（9:30 快照）的空方 gate3 仍固定回傳 None——空方第三關「反彈無力確認」
      要看到 09:00~10:00 整段，9:30 時還看不到，因此改在進場執行前（stage_intraday_execute，
      約 10:02）用 evaluate_short_gate3_rebound() 判斷，不合格就把該筆改成 fail 並不進場。

    daily_hist：日K DataFrame（選填，direction='short'時用來跑
    evaluate_short_position_precheck()防接刀檢查——沒有跌深過的股票才
    允許pass。多方沒有這個檢查，只有空方需要，因為空方「下檔利潤有限、
    上檔風險無限」的不對稱風險結構跟多方不同，見該函式docstring。

    【R99新增】stock_day_open/leader_day_open：交易所回報的「當天第一筆開盤價」
    （即當天第一根K的開盤價，來自即時報價的open欄位）。給了就以它當第二關漲幅的
    基準：漲幅 =（09:30棒收盤 − 當天開盤價）/ 當天開盤價，個股與龍頭用同一套定義，
    不再受「輪詢從幾點開始」影響（過去是拿「第一根自建K棒的open」，輪詢晚啟動時
    該棒已不是開盤價，基準漂移）。沒給時退回舊行為（第一根自建K棒的open）。
    strict_gate2=True：第二關資料不足(unknown)時overall_verdict='pending'，不再當pass
    （過去會讓「龍頭資料缺漏」的標的被自動進場）；False維持舊行為。
    【2026-10-06】end_label：見 evaluate_930_gate1。True＝快照模式（9:30 整就能判斷）：第一關用起始 09:20/09:25 兩根，
    第二關錨點＝起始 09:25 那根的收盤（＝09:30 當下價，找不到才退回起始 09:30 那根）；False＝輪詢舊行為（錨點 09:30→09:35）。

    回傳 dict：{gate1, gate2, gate3, position_precheck, direction,
    overall_verdict, overall_label}
    overall_verdict：'pass'（該方向的關卡都過，或還在等後續資料但目前都
    沒fail）／'fail'（任一關明確fail）／'pending'（資料還不夠判斷）。
    """
    stock_df = bars_to_hist_df(stock_bars)
    gate1 = evaluate_930_gate1(stock_df, end_label=end_label)

    result = {"gate1": gate1, "gate2": None, "gate3": None, "position_precheck": None,
              "direction": direction, "overall_verdict": "pending", "overall_label": "等待資料"}

    if gate1["verdict"] == "unknown":
        result["overall_label"] = "等待9:30資料"
        return result
    # 【R98續53新增】gate1判斷不出來(排程延遲太嚴重，錯過09:20~09:40
    # 容忍窗口)時，overall_verdict改成'stale'，跟'pending'(還在等資料，
    # 之後可能會有結果)明確區分——'stale'代表「今天這檔就是判斷不出來
    # 了，不用再等」，呼叫端(intraday_gate統計)要能分辨這兩種不同情況，
    # 不要混在同一個「合格0/不合格0」的桶子裡，看不出真正原因。
    if gate1["verdict"] == "stale":
        result["overall_verdict"] = "stale"
        result["overall_label"] = "已過開盤判斷窗口，今天判斷不出來"
        return result

    if direction == "short":
        # 空方：多方訊號代表空方論點被推翻，直接停止追蹤
        if gate1["verdict"] in ("strong_bull", "weak_bull"):
            result["overall_verdict"] = "fail"
            result["overall_label"] = f"第一關{gate1['label']}(偏多)，空方論點不成立，停止追蹤"
            return result
        # 【2026-10-15 老闆指示】空方第一關必須明確偏空（strong_bear/weak_bear）才往下走。
        # 原因：空方沒有第三關把關，「方向不明(unclear)」若也放行，等於前兩關只剩第二關在擋。
        # 歷史模擬單（2026-09-08~10-15，空單 54 筆）：weak_bear 18 筆勝率 77.8%、平均報酬 +0.92%；
        # unclear 36 筆勝率 52.8%、平均報酬 +0.02%（未扣成本）。多方不受影響（多方有第三關）。
        if gate1["verdict"] not in ("strong_bear", "weak_bear"):
            result["overall_verdict"] = "fail"
            result["overall_label"] = (f"第一關{gate1['label']}（方向不明），空方須第一關明確偏空才進場"
                                       "（空方無第三關把關），不進場")
            return result
        # 空方防接刀：位置已經跌深，不建議新建空單
        if daily_hist is not None:
            precheck = evaluate_short_position_precheck(daily_hist)
            result["position_precheck"] = precheck
            if precheck["verdict"] == "too_deep":
                result["overall_verdict"] = "fail"
                result["overall_label"] = f"位置已跌深({precheck['decline_from_high_pct']}%)，不建議新建空單"
                return result
    else:
        # 多方：原本行為，strong_bear/weak_bear才算不合格停止追蹤，
        # unclear(多空不明)只是觀望，不強制停止。
        if gate1["verdict"] in ("strong_bear", "weak_bear"):
            if LONG_GATE1_VETO:
                result["overall_verdict"] = "fail"
                result["overall_label"] = f"第一關{gate1['label']}，停止追蹤"
                return result
            # 【2026-10-16 老闆指示照最佳建議】多方第一關改為「僅參考」，不再否決（見 LONG_GATE1_VETO 說明）
            result["gate1_advisory"] = (f"第一關{gate1['label']}（不否決；回測 37,329 個股票日：判多後到收盤 −0.03%、判空後 +0.02%，"
                                        "方向相反且遠小於成本，無預測力）")

    # 【R98續118修復，總指揮官反映「第二關永遠顯示缺龍頭資料」，查production
    # DB查證後找到真正根因】原本這裡寫死只找'09:30'這根K棒當錨點——但
    # GitHub Actions排程觸發時間常有延遲(這份文件其他地方也記錄過同一類
    # 排程延遲問題)，只要今天輪詢實際從09:35才開始(查證當下的真實情況
    # 正是如此)，'09:30'這根根本不存在，個股跟龍頭兩邊的_gain_pct都會
    # 是None，導致gate2永遠判定'unknown'、顯示「缺龍頭資料」——這個標籤
    # 其實是誤導的，兩邊資料都缺，不是只有龍頭缺。
    #
    # 改成09:30~09:35這個區間內「第一根存在的K棒」當錨點：優先用09:30
    # (排程準時觸發時的原本行為完全不變)，09:30不存在才退回09:35，兩者
    # 都沒有才誠實回傳None(維持原本「資料不足就是unknown，不硬湊」的
    # 設計原則，不會為了塞資料改用離9:30更遠的錨點稀釋這個關卡「盤中
    # 最初一段時間表現」的判斷意義)。
    def _find_930_anchor_close(df):
        for _t in (('09:25', '09:30') if end_label else ('09:30', '09:35')):
            if _t in df.index:
                return df.loc[_t, 'Close'], _t
        return None, None

    # 【R98續R6修復，總指揮官反映「龍頭盤中即時漲跌幅大量顯示0.0%」，用
    # production資料查production根因】原本只判斷「anchor找不找得到」，
    # 沒有判斷「第一根bar」跟「被選中的anchor bar」是不是同一根。查證：
    # 排程準時時，收集從09:25開始，第一根bar是09:25、anchor是09:30，兩者
    # 是不同的兩根，算出來的是「開盤到09:30」這段真正有意義的漲跌幅(例如
    # 查證到的-0.26%)。但當排程延遲、收集從09:35才開始時(這正是這次真實
    # 發生的狀況：intraday_kbar被看門狗延遲救援)，第一根bar就是09:35，
    # anchor(09:30找不到、退回09:35)也只能選到09:35——兩者變成同一根，
    # 算出來的其實是「這根5分鐘K棒自己的open到close」，不是「開盤到09:30/
    # 09:35的整體漲跌」，這種單根K棒內open≈close的機率本來就高(尤其大型股
    # 5分鐘內波動常常很小)，才會大量出現0.0%——這不是「查不到資料」的
    # 誠實缺席，是「資料語意錯誤卻硬湊出一個數字」的偽陽性，比顯示unknown
    # 更糟(會讓gate2誤判「龍頭沒動」而fail，但真相是資料收集起點太晚，
    # 根本沒有涵蓋該衡量的區間)。加上「第一根bar時間==anchor時間」時視為
    # 資料不足、誠實回傳None，符合這個專案「沒有真實資料寧可誠實缺席，
    # 不要冒充」的既有原則(aggregate_intraday_snapshots_to_bars docstring
    # 就是這個原則)。

    # 第一關這個方向過了，繼續第二關——先算個股跟龍頭的盤中漲跌幅
    stock_gain_pct = None
    if not stock_df.empty:
        _first_bar = stock_df.iloc[0]
        _first_bar_time = stock_df.index[0]
        _last_close, _anchor_t = _find_930_anchor_close(stock_df)
        if _last_close is not None and stock_day_open and stock_day_open > 0:
            stock_gain_pct = round((_last_close - stock_day_open) / stock_day_open * 100, 2)
        elif (_last_close is not None and _first_bar['Open'] > 0
                and _first_bar_time != _anchor_t):
            stock_gain_pct = round((_last_close - _first_bar['Open']) / _first_bar['Open'] * 100, 2)

    leader_gain_pct = None
    if leader_bars:
        leader_df = bars_to_hist_df(leader_bars)
        if not leader_df.empty:
            _l_first = leader_df.iloc[0]
            _l_first_bar_time = leader_df.index[0]
            _l_last_close, _l_anchor_t = _find_930_anchor_close(leader_df)
            if _l_last_close is not None and leader_day_open and leader_day_open > 0:
                leader_gain_pct = round((_l_last_close - leader_day_open) / leader_day_open * 100, 2)
            elif (_l_last_close is not None and _l_first['Open'] > 0
                    and _l_first_bar_time != _l_anchor_t):
                leader_gain_pct = round((_l_last_close - _l_first['Open']) / _l_first['Open'] * 100, 2)

    if self_is_leader:
        # 【2026-10-15】自己就是產業龍頭：沒有上層龍頭可比，第二關「領先龍頭過多／龍頭沒動」不適用
        # （網頁個股卡 R96 已有同樣規定）。標成 not_applicable，不再誤報「缺龍頭資料」、也不卡在 pending。
        gate2 = {"verdict": "not_applicable", "label": "本身即產業龍頭，第二關不適用", "deviation_ratio": None,
                 "detail": "這檔就是所屬產業的龍頭，沒有更上層的龍頭可以比較，第二關（跟龍頭同步）不適用，直接看第三關。",
                 "stock_gain_pct": stock_gain_pct}
    elif direction == "short":
        # 空方版gate2要用跌幅(正數)，不是漲幅——這裡轉換，並且沒有股價
        # 資料時保持None不硬轉。
        stock_decline_pct = -stock_gain_pct if stock_gain_pct is not None else None
        leader_decline_pct = -leader_gain_pct if leader_gain_pct is not None else None
        gate2 = evaluate_gate2_leader_deviation_short(stock_decline_pct, leader_decline_pct)
    else:
        gate2 = evaluate_gate2_leader_deviation(stock_gain_pct, leader_gain_pct)
    result["gate2"] = gate2

    _long_adv = []
    if direction == "long" and not LONG_GATE23_VETO and gate2["verdict"] in ("fail", "unknown"):
        _long_adv.append("第二關" + ("不合格" if gate2["verdict"] == "fail" else "缺資料") + f"（不否決；{LONG_GATE2_EVIDENCE}）")
    elif gate2["verdict"] == "fail":
        result["overall_verdict"] = "fail"
        result["overall_label"] = "第二關不合格，停止追蹤"
        return result
    if gate2["verdict"] == "unknown" and not _long_adv:
        # 【R99】strict_gate2時第二關缺資料不放行(pending)，避免龍頭資料缺漏的標的被自動進場
        result["overall_verdict"] = "pending" if strict_gate2 else "pass"
        # 【R98續118修復】原本固定寫「缺龍頭資料」，但這個unknown可能是
        # 個股自己缺09:30/09:35錨點K棒、也可能是真的沒有龍頭資料、還可能
        # 兩者都缺——固定寫「缺龍頭」在個股自己缺資料時是誤導的(這正是
        # 總指揮官這輪反映「每一檔都缺龍頭資料」的情況，查證後其實是
        # 個股自己也缺09:30這根K棒，龍頭沒有被冤枉但也不是唯一原因)。
        # 這裡改成依實際缺的是哪一邊給對應說法，資訊更準確。
        if stock_gain_pct is None and leader_gain_pct is None:
            result["overall_label"] = "第一關合格，第二關缺個股與龍頭的開盤前段資料"
        elif stock_gain_pct is None:
            result["overall_label"] = "第一關合格，第二關缺個股自己的開盤前段資料"
        else:
            result["overall_label"] = "第一關合格，第二關缺龍頭資料"
        return result

    if direction == "short":
        # 【誠實標註】空方版第三關(反彈健康度)還沒設計，不假裝算出結果，
        # 前兩關過就先給pass，標籤註明第三關暫不支援。
        result["overall_verdict"] = "pass"
        result["overall_label"] = ("空方第一關合格、第二關不適用（本身即龍頭）(第三關空方版尚未支援，人工複核拉回/反彈狀況)"
                                   if self_is_leader else
                                   "空方前兩關合格(第三關空方版尚未支援，人工複核拉回/反彈狀況)")
        return result

    # 第一、二關都過，繼續追蹤第三關（拉回體檢，複用Step 3，只有多方支援）
    gate3 = evaluate_pullback_health(stock_df, mode='intraday') if len(stock_df) >= 6 else None
    result["gate3"] = gate3

    if gate3 and gate3.get("verdict") == "weak" and not LONG_GATE23_VETO:
        _long_adv.append(f"第三關拉回偏弱（不否決；{LONG_GATE3_EVIDENCE}）")
        result["overall_verdict"] = "pass"
        result["overall_label"] = "第二、三關不否決（實測無分辨力）：" + "、".join(_long_adv)
    elif gate3 and gate3.get("verdict") == "weak":
        result["overall_verdict"] = "fail"
        result["overall_label"] = "第三關拉回不合格，出場"
    elif gate3 and gate3.get("verdict") == "strong":
        result["overall_verdict"] = "pass"
        result["overall_label"] = "三關全過，續抱合格"
    else:
        result["overall_verdict"] = "pass"
        result["overall_label"] = ("第一關合格、第二關不適用（本身即龍頭），第三關資料還不夠（拉回尚未發生或資料不足）"
                                   if self_is_leader else
                                   "前兩關合格，第三關資料還不夠（拉回尚未發生或資料不足）")
    if _long_adv and result.get("overall_label") and "不否決" not in result["overall_label"]:
        result["overall_label"] = "、".join(_long_adv) + "；" + result["overall_label"].replace("前兩關合格，", "")
    if _long_adv:
        result["gate23_advisory"] = "、".join(_long_adv)
    return result


# ==============================================================================
# 三之八、趨勢資格硬閘門（R96新增，累積清單第1+2項——月線連續3天未站回
# 時無條件出場，一票否決不被其他因子分數蓋掉，依批次一分析附件11/14）
# ==============================================================================
def evaluate_weekly_trend_gate(hist, min_bars=60):
    """
    【R98續2新增，總指揮官指示：曾提及可選補但未執行——MA20週線版連續3根
    黑K提示】取材阿水一式方法論「長期投資法」的第2條規則：「週線並未連3
    根黑K」或「黑K跌破20週線」，符合任一條件才繼續抱住，兩者都不符合時
    列為警示（不是強制出場——阿水一式原文對長期投資法的描述是「還可以
    牢牢抱住」的正面表列條件，不像日線版evaluate_trend_qualification_gate
    那樣是明確的強制出場硬閘門，所以這裡回傳的是warning等級，不是像日線版
    一樣的override觸發旗標，呼叫端要不要當作否決規則、還是只當作提示，
    由呼叫端自行決定，這裡只負責算出判斷結果）。

    做法：把hist(日線)用hist.resample('W')轉成週線，沿用calc_weekly_
    resonance()(dashangdao.py)同一套resample手法，不重複造輪子的原則
    這裡沒辦法直接import(那支在網頁層)，改成warroom_core.py自己刻一份
    邏輯完全一致的resample，這是唯一的例外——因為calc_weekly_resonance
    在dashangdao.py（依賴頁面渲染的上下文比較重），這裡只需要resample
    本身，重新寫一份比硬要跨層import更乾淨。

    判斷邏輯：
      1. 「週線未連3根黑K」：最近3根週K是否全部收黑(Close<Open)
      2. 「黑K跌破20週線」：最近一根黑K的收盤是否跌破20週MA
      任一條件「不成立」時才算通過(繼續抱住)；兩個條件都觸發(連3黑K
      且最新黑K跌破20週線)時才列為警示。

    hist需要至少min_bars個交易日(預設60，約可以resample出10幾根週線，
    考量20週MA需要至少20根週線=約100個交易日才有效，這裡的min_bars是
    「至少嘗試」的門檻，實際能不能算出20週MA由函式內部再判斷一次)。

    回傳 dict：{warning_triggered, consecutive_black_weeks, below_20w_ma,
    ma20w, reason}。資料不足時warning_triggered=False、reason說明資料
    不足，不假裝有答案。
    """
    if hist is None or len(hist) < min_bars:
        return {"warning_triggered": False, "consecutive_black_weeks": None,
                "below_20w_ma": None, "ma20w": None, "reason": "資料不足，無法判斷"}
    try:
        wk = hist.resample('W').agg({
            'Open': 'first', 'High': 'max', 'Low': 'min',
            'Close': 'last', 'Volume': 'sum'}).dropna(subset=['Close'])
    except Exception as e:
        print(f"[evaluate_weekly_trend_gate-診斷] resample失敗：{type(e).__name__}: {e}")
        return {"warning_triggered": False, "consecutive_black_weeks": None,
                "below_20w_ma": None, "ma20w": None, "reason": "週線轉換失敗"}

    if len(wk) < 20:
        return {"warning_triggered": False, "consecutive_black_weeks": None,
                "below_20w_ma": None, "ma20w": None,
                "reason": f"週線資料只有{len(wk)}根，不足20根無法算20週MA"}

    ma20w_series = wk['Close'].rolling(20).mean()
    last3 = wk.tail(3)
    is_black = (last3['Close'] < last3['Open'])
    # 「連3根黑K」是明確的布林判斷（最近3根是否全黑），不是要往前數更多根——
    # 阿水一式原文規則就是檢查最近3根，這裡簡化成直接判斷，避免過度複雜化
    # 一個本質上是布林邏輯的規則。
    all_last3_black = bool(is_black.all())
    consecutive_black = 3 if all_last3_black else int(is_black.sum())
    ma20w_now = ma20w_series.iloc[-1]
    latest_close = float(wk['Close'].iloc[-1])
    below_20w_ma = bool(pd.notna(ma20w_now) and latest_close < float(ma20w_now))
    ma20w_val = round(float(ma20w_now), 2) if pd.notna(ma20w_now) else None

    warning_triggered = bool(all_last3_black and below_20w_ma)
    if warning_triggered:
        reason = (f"週線已連續{consecutive_black}根收黑，且最新收盤跌破20週線"
                  f"(MA20週={ma20w_val})，阿水一式長期投資法規則建議停止牢牢抱住、"
                  f"重新評估。")
    else:
        reason = (f"連續黑K根數{consecutive_black}、是否跌破20週線"
                  f"{'是' if below_20w_ma else '否'}，未同時符合警示條件，"
                  f"依阿水一式長期投資法規則可繼續持有。")

    return {"warning_triggered": warning_triggered, "consecutive_black_weeks": consecutive_black,
            "below_20w_ma": below_20w_ma, "ma20w": ma20w_val, "reason": reason}


def evaluate_trend_qualification_gate(hist):
    """
    趨勢資格硬閘門：股價連續3天收在20日均線(月線)下方 → 無條件判定「趨勢
    資格不符」，不管加權總分多高，都該出場——這是「一票否決」，不是
    再加一個評分因子。

    設計理由（批次一分析）：現有加權評分系統會讓「基本面90分、籌碼80分」
    這種高分因子蓋掉「月線已經跌破3天」這個事實，導致系統顯示續抱，但
    照這套框架的真實邏輯，月線破裂就該無條件出場，跟其他因子多漂亮
    無關。這個函式回傳的triggered=True，呼叫端應該用它覆蓋掉原本的
    加權評分結論，不是跟其他因子加總。

    判斷邏輯：用20日均線(不是外部傳入的ma20單一數值，是完整算出來的
    MA20序列)，檢查最近3個交易日，是否每一天的收盤都在當天的MA20之下。
    這裡刻意用「當天的MA20」而不是「今天的MA20」去比較過去3天的收盤，
    因為均線本身每天都在變動，用今天的均線去評判3天前的收盤，時空
    不對齊，會失真。

    hist: 需要至少23根K棒（20天算MA20 + 3天檢查窗）的OHLC DataFrame。
    資料不足時回傳triggered=False、reason說明資料不足，不假裝有答案。

    回傳 dict：{triggered, reason, days_below, ma20_now}
    """
    if hist is None or len(hist) < 23:
        return {"triggered": False, "reason": "資料不足（需要至少23個交易日）",
                "days_below": None, "ma20_now": None}

    ma20_series = hist['Close'].rolling(20).mean()
    last3_close = hist['Close'].tail(3)
    last3_ma20 = ma20_series.tail(3)

    if last3_ma20.isna().any():
        return {"triggered": False, "reason": "均線資料不足，無法判斷",
                "days_below": None, "ma20_now": None}

    below_flags = (last3_close.values < last3_ma20.values)
    days_below = int(below_flags.sum())
    ma20_now = round(float(ma20_series.iloc[-1]), 2)

    if bool(below_flags.all()):
        return {"triggered": True,
                "reason": f"股價連續3天收在月線(MA20={ma20_now})下方，趨勢資格不符，"
                          f"無條件出場，不論其他評分因子多高。",
                "days_below": days_below, "ma20_now": ma20_now}
    return {"triggered": False,
            "reason": f"近3天有{days_below}天收在月線下方，還沒連續3天，暫不觸發硬閘門。",
            "days_below": days_below, "ma20_now": ma20_now}


# ==============================================================================
# 三之九、盤中無量下跌反彈健康度（R96新增，累積清單第6項）——判斷點在
# 「反彈階段」的量，不是下跌當下的量。複用find_attack_bar反向邏輯找急殺K棒。
# ==============================================================================
def find_panic_drop_bar(hist, lookback=20, vol_ratio_threshold=1.5):
    """
    找「急殺K棒」——find_attack_bar()的反向版本：找最近一根同時符合
    「爆量」(成交量>=之前5根均量的1.5倍) 且「收黑」(收盤<開盤) 的K棒，
    視為這波下跌的急殺起點。跟find_attack_bar共用同一套「爆量」門檻，
    只是方向相反（找收黑不是收紅），不重新發明標準。

    回傳格式跟find_attack_bar完全一致：{position, date, open, high, low,
    close, volume} 或 None。
    """
    if hist is None or len(hist) < 10:
        return None
    n = min(lookback, len(hist) - 5)
    for i in range(len(hist) - 1, len(hist) - 1 - n, -1):
        if i < 5:
            break
        vol = float(hist['Volume'].iloc[i])
        prev5_vol = hist['Volume'].iloc[i - 5:i]
        avg5 = float(prev5_vol.mean()) if len(prev5_vol) > 0 else 0.0
        is_bearish = float(hist['Close'].iloc[i]) < float(hist['Open'].iloc[i])
        if avg5 > 0 and vol >= avg5 * vol_ratio_threshold and is_bearish:
            return {
                "position": i, "date": hist.index[i],
                "open": float(hist['Open'].iloc[i]), "high": float(hist['High'].iloc[i]),
                "low": float(hist['Low'].iloc[i]), "close": float(hist['Close'].iloc[i]),
                "volume": vol,
            }
    return None


def evaluate_rebound_health(hist, panic_bar=None):
    """
    盤中無量下跌反彈健康度（依附件28修正版分析）：急殺當下量大是正常
    生理反應，不是判斷重點；真正的照妖鏡在「反彈階段」的量——反彈量縮
    (賣壓減輕，短線客在跑、主力沒動) = 虛跌，可以等；反彈量增但彈不
    回去(有人趁反彈倒貨) = 賣壓沒減輕，必須走。

    跟evaluate_pullback_health(拉回體檢)結構類似但方向相反：拉回體檢
    看「多頭攻擊後的拉回」，這個看「空頭急殺後的反彈」，兩者是對稱的
    一組。

    panic_bar: find_panic_drop_bar()的回傳值，未提供時這裡會自動找一次
    （排除今天自己，理由同其他關卡——急殺必須是「之前」發生的事）。

    回傳 dict：{verdict, label, vol_ratio_pct, detail}
    """
    if hist is None or len(hist) < 6:
        return None
    if panic_bar is None:
        panic_bar = find_panic_drop_bar(hist.iloc[:-1])
    if not panic_bar:
        return {"verdict": "unknown", "label": "無急殺基準", "vol_ratio_pct": None,
                "detail": "近20個交易日內找不到符合條件的急殺起點（爆量收黑），"
                          "反彈健康度沒有基準可用。"}

    pos = panic_bar['position']
    rebound_bars = hist.iloc[pos + 1:]
    if rebound_bars.empty:
        return {"verdict": "unknown", "label": "尚無反彈", "vol_ratio_pct": None,
                "detail": "急殺K棒就是最新一根，還沒有反彈可以體檢。"}

    panic_vol = panic_bar['volume']
    rebound_avg_vol = float(rebound_bars['Volume'].mean())
    vol_ratio_pct = round((rebound_avg_vol / panic_vol) * 100, 1) if panic_vol > 0 else None
    _ab_date_str = panic_bar['date'].strftime('%m/%d') if hasattr(panic_bar['date'], 'strftime') else str(panic_bar['date'])

    today_close = float(hist['Close'].iloc[-1])
    has_recovered = bool(today_close > panic_bar['close'])

    # 【修復】strong(虛跌)條件原本多加了「not has_recovered」，但止穩
    # 回升本來就是健康確認訊號，不該否定虛跌判斷，已拿掉這個多餘條件。
    if vol_ratio_pct is not None and vol_ratio_pct < 70:
        return {"verdict": "strong", "label": "虛跌，賣壓減輕", "vol_ratio_pct": vol_ratio_pct,
                "detail": f"反彈量縮至急殺量的{vol_ratio_pct}%，賣壓在減輕，主力還在，"
                          f"這種下跌是虛跌，可以等止穩。（急殺K棒：{_ab_date_str}）"}
    if vol_ratio_pct is not None and vol_ratio_pct >= 100 and not has_recovered:
        return {"verdict": "weak", "label": "賣壓未減，續破風險高", "vol_ratio_pct": vol_ratio_pct,
                "detail": f"反彈量增至急殺量的{vol_ratio_pct}%，但股價彈不回去，賣壓沒有減輕，"
                          f"有人利用反彈倒貨，續破風險高，該走就走。（急殺K棒：{_ab_date_str}）"}
    return {"verdict": "neutral", "label": "中段觀察", "vol_ratio_pct": vol_ratio_pct,
            "detail": f"反彈量為急殺量的{vol_ratio_pct if vol_ratio_pct is not None else '—'}%，"
                      f"介於健康與警戒之間，續觀察。（急殺K棒：{_ab_date_str}）"}


# ==============================================================================
# 三之十、投信季底作帳警示（R96新增，累積清單第8項）——投信連續買超若
# 發生在季底前，可能是作帳行情不是真的看好。
# ==============================================================================
def check_institutional_season_end_warning(trade_date, buy_streak_days=0):
    """
    投信季底作帳警示：投信連續買超，如果發生在季底前10個交易日內，
    標註「可能是作帳，季底後留意倒貨」，不是單純的看好訊號。

    trade_date：要檢查的日期（datetime或date物件，通常是今天）。
    buy_streak_days：投信連續買超天數，呼叫端傳入（通常從法人買賣超
    歷史資料算出，這個函式本身不重新查資料，只做日期邏輯判斷）。

    季底定義：3/31、6/30、9/30、12/31，往前推10個「日曆天」(不是嚴格的
    交易日，用日曆天簡化計算，10個交易日約對應14個日曆天左右，這裡取
    保守值10天寧可提早一點警示，不要抓太窄漏掉)。

    回傳 dict：{warning, reason}；buy_streak_days<3時不觸發（連續買超
    未滿3天本身還不構成一般意義下的「連續買超」訊號，這個警示只在
    「已經構成買超訊號」的前提下才有意義去額外提醒季底風險）。
    """
    if buy_streak_days < 3:
        return {"warning": False, "reason": None}

    import datetime as _dt
    if isinstance(trade_date, str):
        trade_date = _dt.datetime.strptime(trade_date, "%Y-%m-%d").date()
    elif hasattr(trade_date, 'date'):
        trade_date = trade_date.date()

    year = trade_date.year
    quarter_ends = [
        _dt.date(year, 3, 31), _dt.date(year, 6, 30),
        _dt.date(year, 9, 30), _dt.date(year, 12, 31),
    ]
    for q_end in quarter_ends:
        days_to_q_end = (q_end - trade_date).days
        if 0 <= days_to_q_end <= 14:
            return {"warning": True,
                    "reason": f"投信連續買超{buy_streak_days}天，且距離季底({q_end})只剩"
                              f"{days_to_q_end}天，可能是作帳行情，季底後留意投信倒貨，"
                              f"不要單純當成看好訊號。"}
    return {"warning": False, "reason": None}


# ==============================================================================
# 三之十一、今日流動性過濾器（R96新增，累積清單第9項）——用開盤後真實
# 成交比對近期均量，取代附件36的試撮量估計（可掛假單撤銷，可信度低）。
# ==============================================================================
def evaluate_today_liquidity_by_avg(cum_volume_now, avg_vol, recent_days=5,
                                    adequate_pct=60.0, thin_pct=30.0):
    """
    今日流動性過濾器（核心邏輯，直接吃已經算好的均量）——見
    evaluate_today_liquidity()的完整說明；這個版本給「呼叫端已經有
    現成的近N日均量、沒有完整hist資料」的情境用（例如attach_live_quotes
    只有戰卡裡已經算好的vol_5d_mean，沒有完整OHLC歷史，重新查一次不但
    浪費、也違反不重複查詢的原則）。evaluate_today_liquidity(hist版)
    內部也是呼叫這個函式，兩邊共用同一套判斷邏輯，不重複維護兩份。

    avg_vol：近recent_days日平均成交量（張），呼叫端自行算好傳入。

    回傳格式跟evaluate_today_liquidity完全一致。
    """
    if cum_volume_now is None or avg_vol is None or avg_vol <= 0:
        return {"verdict": "unknown", "label": "資料不足", "pct_of_avg": None,
                "detail": "缺少即時累計量或近期均量資料，無法判斷今日流動性。"}

    pct_of_avg = round((cum_volume_now / avg_vol) * 100, 1)

    if pct_of_avg >= adequate_pct:
        return {"verdict": "adequate", "label": "流動性充足", "pct_of_avg": pct_of_avg,
                "detail": f"今天累計量已達近{recent_days}日均量的{pct_of_avg}%（≥{adequate_pct}%），"
                          f"有波動空間，可積極找標的。"}
    if pct_of_avg <= thin_pct:
        return {"verdict": "thin", "label": "量能清淡", "pct_of_avg": pct_of_avg,
                "detail": f"今天累計量只有近{recent_days}日均量的{pct_of_avg}%（≤{thin_pct}%），"
                          f"沒人氣、波動小、滑價大，這種盤進場容易被磨損，建議觀望。"}
    return {"verdict": "moderate", "label": "量能中等", "pct_of_avg": pct_of_avg,
            "detail": f"今天累計量為近{recent_days}日均量的{pct_of_avg}%，介於清淡與充足之間，續觀察。"}


def evaluate_today_liquidity(cum_volume_now, hist, recent_days=5, adequate_pct=60.0, thin_pct=30.0):
    """
    今日流動性過濾器：用「今天累計到目前為止的真實成交量」對比「近N個
    交易日平均量」，估算今天的流動性夠不夠、值不值得進場——避免在冷清盤
    買到爛價位（量不夠時滑價通常較大）。

    跟附件36的差異：附件36用「昨日總量」當基準、且只用試撮量（可以掛假
    單撤銷，可信度低）；這裡改用「近5日均量」當基準（避免昨天剛好是
    異常爆量或地量日，用單一天當基準會失真），且用開盤後的真實成交量
    （不是試撮委託量），更貼近真相。

    門檻不是照搬附件36的40%/30%（那是「試撮量 vs 全天預估」的比例，
    跟這裡「盤中累計 vs 近期日均量」的比例，量測的東西不完全一樣，
    照搬數字沒有意義）——這裡用60%/30%當一組合理的起始值：盤中累計量
    達近5日均量的60%以上，代表照這個速度全天量能大概率會超過均量，
    流動性充足；30%以下代表明顯清淡。這組門檻之後可以用回測資料校準，
    不是憑感覺定案的最終答案。

    cum_volume_now：今天累計到目前為止的成交量（張），來自即時報價的
    累計量欄位。
    hist：日K歷史資料，用來算近N日均量（不含今天，避免今天自己還在
    累積中的量拉低/影響基準）。

    回傳 dict：{verdict, label, pct_of_avg, detail}
    verdict：'adequate'(流動性充足)／'thin'(清淡)／'moderate'(中等，
    觀望)／'unknown'(資料不足)
    """
    if cum_volume_now is None or hist is None or len(hist) < recent_days + 1:
        return {"verdict": "unknown", "label": "資料不足", "pct_of_avg": None,
                "detail": "缺少即時累計量或近期日K資料，無法判斷今日流動性。"}

    recent_avg_vol = float(hist['Volume'].iloc[-(recent_days + 1):-1].mean())
    return evaluate_today_liquidity_by_avg(cum_volume_now, recent_avg_vol, recent_days,
                                           adequate_pct, thin_pct)


# ==============================================================================
# 三之十二、漲幅榜族群性市場regime閘門（R96新增，累積清單第4項，依附件18：
# 漲幅榜前10名是否集中同一族群，判斷今天適不適合抱波段）
# ==============================================================================
def evaluate_market_gainer_concentration(gainers_with_industry, top_n=10, concentration_threshold=6):
    """
    漲幅榜族群性：漲幅榜前N名(預設10)裡，如果有≥concentration_threshold
    (預設6)檔屬於同一個產業，代表資金集中、主流明確，今天適合抱波段；
    分散在多個族群，代表資金沒有共識、行情走不遠，續抱訊號的可信度該
    打折扣。

    gainers_with_industry：list of (code, gain_pct, industry)，呼叫端已經
    抓好漲跌幅排行+對照過產業分類；這個函式只負責統計判斷，不做任何
    資料抓取（資料抓取放在v160，因為要打外部端點；這裡刻意保持
    warroom_core.py的純函式風格，方便獨立測試）。

    回傳 dict：{verdict, label, dominant_industry, dominant_count, detail}
    verdict：'concentrated'(有主流)／'dispersed'(資金分散)／'unknown'
    (資料不足，例如gainers_with_industry筆數不到top_n)
    """
    if not gainers_with_industry or len(gainers_with_industry) < top_n:
        return {"verdict": "unknown", "label": "資料不足", "dominant_industry": None,
                "dominant_count": None,
                "detail": f"漲幅榜資料不足{top_n}檔，無法判斷族群集中度。"}

    top_list = sorted(gainers_with_industry, key=lambda x: x[1], reverse=True)[:top_n]
    industry_counts = {}
    for _code, _gain, industry in top_list:
        if not industry:
            continue
        industry_counts[industry] = industry_counts.get(industry, 0) + 1

    if not industry_counts:
        return {"verdict": "unknown", "label": "資料不足", "dominant_industry": None,
                "dominant_count": None, "detail": "漲幅榜前幾名都缺產業分類資料，無法判斷。"}

    dominant_industry, dominant_count = max(industry_counts.items(), key=lambda x: x[1])

    if dominant_count >= concentration_threshold:
        return {"verdict": "concentrated", "label": "資金集中，有主流", "dominant_industry": dominant_industry,
                "dominant_count": dominant_count,
                "detail": f"漲幅榜前{top_n}名裡有{dominant_count}檔屬於「{dominant_industry}」，"
                          f"資金集中、主流明確，今天適合抱波段，續抱訊號可信度較高。"}
    return {"verdict": "dispersed", "label": "資金分散，沒有主流", "dominant_industry": dominant_industry,
            "dominant_count": dominant_count,
            "detail": f"漲幅榜前{top_n}名裡最多同族群只有{dominant_count}檔（未達{concentration_threshold}檔），"
                      f"資金分散、沒有明確主流，今天的行情可能走不遠，有賺就跑，續抱訊號可信度打折扣。"}


# ==============================================================================
# 三之十五、當沖操作建議整合層（R96新增，把Step1-9綜合成單一進場建議，
# 跟determine_signal()波段評分分開設計、分開顯示，不合併分數）
# ==============================================================================
def evaluate_daytrade_recommendation(signals):
    """
    當沖操作建議——把當沖相關的多項獨立判斷綜合成一句可以直接看懂的建議，
    不用自己一項一項比對數字。跟determine_signal()（波段導向的加權評分
    引擎）是兩條平行邏輯，故意不合併：波段看的是中期趨勢/基本面/籌碼，
    當沖看的是當下盤中的量價/籌碼情緒/流動性，混在同一個分數裡會互相
    稀釋、失去各自的意義。

    signals: dict，鍵是訊號名稱、值是該訊號的判斷結果dict（跟這個系統
    其他evaluate_*函式的回傳格式一致，至少要有'verdict'欄位）。可以直接
    餵戰卡的card dict部分欄位進來，例如：
    {
        'trend_gate': c.get('trend_gate'),              # 硬性否決①
        'intraday_gate': c.get('intraday_gate'),          # 硬性否決②(9:30三關)
        'pullback_health': c.get('pullback_health'),      # 硬性否決③(拉回體檢)
        'closing_strength': c.get('closing_strength'),
        'volume_followthrough': c.get('volume_followthrough'),
        'rebound_health': c.get('rebound_health'),
        'day_trader_ratio': c.get('day_trader_ratio'),
        'margin_regime': c.get('margin_regime'),
        'vwap_position': c.get('vwap_position'),
        'order_book': c.get('order_book'),
        'rsi_dual': c.get('rsi_dual'),
        'liquidity': c.get('liquidity'),
    }
    沒有的鍵可以省略，這個函式會自動跳過缺值的項目，不強行湊分數。

    【硬性否決，一票否決，不管其他項目分數多高】：
      trend_gate觸發（連續3天破月線）→ 無條件不建議進場
      intraday_gate明確fail（9:30三關不合格）→ 無條件不建議進場
      pullback_health=weak（拉回跌破起漲點，出場訊號）→ 無條件不建議進場
    這三項是這套框架裡明確標注「不合格出場，絕對不抱」的硬性規則，不能
    被其他項目的高分蓋掉——這是批次一分析時定案的「一票否決」設計原則，
    當沖建議層沿用同一個哲學。

    【其餘項目加權】：每項strong算+1分，weak算-1分，neutral/unknown不計分，
    但neutral會記錄在detail裡讓使用者知道「這項有查但沒有明確方向」。
    liquidity跟一般三態verdict命名不同（adequate/thin/moderate），這裡
    額外對應：adequate算+1，thin算-1。

    回傳 dict：{verdict, label, score, positive_items, negative_items,
    neutral_items, veto_reason, detail}
    verdict：'veto'(硬性否決)／'aggressive'(積極進攻)／'watch_positive'
    (觀望偏多)／'neutral'(中性觀望)／'watch_negative'(觀望偏空)／
    'avoid'(不建議進場，加權分數判定)／'unknown'(完全沒有足夠資料判斷)

    【R96新增，訊號衝突自動降級】總指揮官明確指出：這個整合層存在的目的
    就是不要讓使用者自己讀完每一項細節才能發現矛盾——如果「5項技術面
    偏多、1項籌碼面明確偏空」單純加總就報「積極進攻」，等於把「判斷」
    這件事又丟回給使用者，整合層就沒有意義了。所以當五檔盤口有內外盤
    成交比率完整驗證（data_completeness=='full'，不是只看掛單厚度這種
    容易被瞬間大單影響的單一指標）且明確偏空時，會自動把結論封頂在
    watch_positive，不管加總分數多高，並把衝突原因寫進detail最前面——
    這是AI該做的判斷，不是留給使用者自己比對數字。
    """
    # 硬性否決檢查，優先於所有加權計分
    trend_gate = signals.get('trend_gate')
    if trend_gate and trend_gate.get('triggered'):
        return {"verdict": "veto", "label": "不建議進場（硬性否決）", "score": None,
                "positive_items": [], "negative_items": [], "neutral_items": [],
                "veto_reason": "趨勢資格不符", "detail": trend_gate.get('reason', '連續3天收在月線下方')}

    intraday_gate = signals.get('intraday_gate')
    if intraday_gate and intraday_gate.get('overall_verdict') == 'fail':
        return {"verdict": "veto", "label": "不建議進場（硬性否決）", "score": None,
                "positive_items": [], "negative_items": [], "neutral_items": [],
                "veto_reason": "9:30三關不合格",
                "detail": intraday_gate.get('overall_label', '三關判斷不合格')}

    pullback_health = signals.get('pullback_health')
    if pullback_health and pullback_health.get('verdict') == 'weak':
        return {"verdict": "veto", "label": "不建議進場（硬性否決）", "score": None,
                "positive_items": [], "negative_items": [], "neutral_items": [],
                "veto_reason": "拉回體檢出場訊號",
                "detail": pullback_health.get('detail', '跌破起漲點，不合格')}

    # 加權計分——沒有觸發硬性否決，才進到這一段
    _weighted_keys = {
        'closing_strength': '收盤強弱', 'volume_followthrough': '量能達標',
        'rebound_health': '反彈健康度', 'day_trader_ratio': '當沖佔比',
        'margin_regime': '融資水位', 'vwap_position': 'VWAP位置',
        'order_book': '五檔盤口', 'rsi_dual': 'RSI動能',
    }
    score = 0
    positive_items, negative_items, neutral_items = [], [], []
    for key, label in _weighted_keys.items():
        v = signals.get(key)
        if not v:
            continue
        verdict = v.get('verdict')
        if verdict == 'strong':
            score += 1
            positive_items.append(label)
        elif verdict == 'weak':
            score -= 1
            negative_items.append(label)
        elif verdict == 'neutral':
            neutral_items.append(label)

    # liquidity命名跟一般三態不同，額外對應
    liq = signals.get('liquidity')
    if liq:
        if liq.get('verdict') == 'adequate':
            score += 1
            positive_items.append('流動性')
        elif liq.get('verdict') == 'thin':
            score -= 1
            negative_items.append('流動性')
        elif liq.get('verdict') == 'moderate':
            neutral_items.append('流動性')

    total_counted = len(positive_items) + len(negative_items) + len(neutral_items)
    if total_counted == 0:
        return {"verdict": "unknown", "label": "資料不足，無法給建議", "score": None,
                "positive_items": [], "negative_items": [], "neutral_items": [],
                "veto_reason": None, "detail": "目前沒有足夠的當沖相關資料可以綜合判斷。"}

    if score >= 3:
        verdict, label = "aggressive", "積極進攻"
    elif score >= 1:
        verdict, label = "watch_positive", "觀望偏多"
    elif score <= -3:
        verdict, label = "avoid", "不建議進場"
    elif score <= -1:
        verdict, label = "watch_negative", "觀望偏空"
    else:
        verdict, label = "neutral", "中性觀望"

    # 【R96新增——總指揮官明確指出的設計缺陷：不能一邊說「整合層幫你省下
    # 比對數字的時間」，一邊又要求使用者自己發現矛盾點才知道該多想一步。
    # 這正是仁寶案例暴露的問題：5項技術面偏多、只有1項籌碼面(五檔盤口)
    # 偏空，單純加總分數算出「積極進攻」，但那1項偏空恰好是當下最直接的
    # 真實買賣力道訊號——這種訊號的可信度跟即時性，不該被其他4-5項技術
    # 面因子的加總分數稀釋掉，該由這裡自動偵測、自動降級，不是留給使用者
    # 自己讀完每一項細節才能發現。
    #
    # 【R96再擴充，總指揮官要求「務必做到最完整」】原本只處理五檔盤口
    # 這一種組合，這裡系統性審查過全部8個加權因子後，擴充成通用的
    # 「高可信度即時訊號」框架，不是只補這一個洞：
    #   - 五檔盤口（data_completeness=='full'時）：即時委買委賣掛單+內外盤
    #     成交比率交叉驗證，直接反映「錢實際上在往哪邊流」，不是技術指標
    #     的間接推論。
    #   - 反彈健康度：直接觀察「急殺後的反彈階段，賣壓有沒有真的減輕」，
    #     同樣是觀察實際參與者行為（成交量的真實變化），不是統計出來的
    #     技術指標。
    # 這兩項的共同特徵是「直接觀察實際發生的買賣行為」，跟收盤強弱、RSI
    # 動能、量能達標這種「從價格/量的統計規律推論」的技術指標，可信度跟
    # 即時性不對等，不該用同樣的+1/-1加總去稀釋。其餘6個因子（收盤強弱、
    # 量能達標、當沖佔比、融資水位、VWAP位置、RSI動能、流動性）審查後
    # 判斷都屬於「統計規律推論」或「結構性慢變量」，繼續留在一般加權
    # 計分，不特別封頂——不是每個因子都要有封頂機制，只有「直接觀察真實
    # 參與者行為」這個特徵的訊號才夠格。
    #
    # 雙向設計：不是只有「偏空訊號被多數偏多蓋過」該封頂，「偏多訊號被
    # 多數偏空蓋過」同樣該有一個下限（floor）——這兩個高可信度訊號如果
    # 明確偏多，就算其餘技術面因子加總偏空，結論也不該悲觀到avoid，至少
    # 停在watch_negative，同樣把衝突原因講清楚，不是留給使用者自己發現。
    _caution_notes = []
    _verdict_severity = {"avoid": 0, "watch_negative": 1, "neutral": 2,
                         "watch_positive": 3, "aggressive": 4}
    _cap_to = None      # 封頂（結論太樂觀時往下限制）
    _floor_to = None    # 保底（結論太悲觀時往上限制）

    _high_reliability_signals = [
        ('order_book', '五檔盤口', lambda v: v.get('data_completeness') == 'full'),
        ('rebound_health', '反彈健康度', lambda v: True),   # 沒有額外資料完整度門檻，本身就是直接觀察
    ]
    for _key, _cn_label, _gate_fn in _high_reliability_signals:
        _v = signals.get(_key)
        if not _v or not _gate_fn(_v):
            continue
        if _v.get('verdict') == 'weak':
            _caution_notes.append(f"⚠️ {_cn_label}明確偏空（{_v.get('label')}），跟其他技術面因子的"
                                  f"加總結論衝突，這是直接觀察實際買賣行為的訊號，優先度較高")
            if _cap_to is None or _verdict_severity[_cap_to] > _verdict_severity['watch_positive']:
                _cap_to = "watch_positive"
        elif _v.get('verdict') == 'strong':
            _caution_notes.append(f"✅ {_cn_label}明確偏多（{_v.get('label')}），跟其他技術面因子的"
                                  f"加總結論衝突，這是直接觀察實際買賣行為的訊號，優先度較高")
            if _floor_to is None or _verdict_severity[_floor_to] < _verdict_severity['watch_negative']:
                _floor_to = "watch_negative"

    if _cap_to and _verdict_severity.get(verdict, 0) > _verdict_severity.get(_cap_to, 0):
        verdict, label = _cap_to, {"watch_positive": "觀望偏多", "neutral": "中性觀望",
                                   "watch_negative": "觀望偏空", "avoid": "不建議進場"}[_cap_to]
    elif _floor_to and _verdict_severity.get(verdict, 0) < _verdict_severity.get(_floor_to, 0):
        verdict, label = _floor_to, {"watch_positive": "觀望偏多", "neutral": "中性觀望",
                                     "watch_negative": "觀望偏空", "avoid": "不建議進場"}[_floor_to]

    _detail_parts = []
    if positive_items:
        _detail_parts.append(f"{len(positive_items)}項偏多（{'、'.join(positive_items)}）")
    if negative_items:
        _detail_parts.append(f"{len(negative_items)}項偏空（{'、'.join(negative_items)}）")
    if neutral_items:
        _detail_parts.append(f"{len(neutral_items)}項中性（{'、'.join(neutral_items)}）")
    _stats_line = "、".join(_detail_parts) + f"，綜合分數{score:+d}。"
    # 【R96新增】警語跟統計數字分開成兩句，警語擺最前面單獨一句——這是
    # 使用者一眼就該看到的「有訊號衝突」提示，不該跟後面的統計數字黏在
    # 一起變成一整句難讀的run-on句子。
    detail = ("　".join(_caution_notes) + "　" + _stats_line) if _caution_notes else _stats_line

    return {"verdict": verdict, "label": label, "score": score,
            "positive_items": positive_items, "negative_items": negative_items,
            "neutral_items": neutral_items, "veto_reason": None, "detail": detail}


# ==============================================================================
# 三之十三、當沖佔比 + 融資餘額籌碼濾網（R96新增，累積清單第5項，依附件26）
# ==============================================================================
def evaluate_day_trader_ratio(day_trade_volume, total_volume, cold_threshold=30.0, hot_threshold=40.0):
    """
    當沖佔比：當沖成交量 ÷ 當日總成交量。依附件26：<30%=情緒偏冷，續抱
    空間還在；>40%=投機氣氛過重，主力容易出貨；其餘中性。

    day_trade_volume：FinMind TaiwanStockDayTrading資料集的Volume欄位
    （這是當沖成交量，資料集本來就有，只是原本的fetch_day_trading_info
    只取了BuyAfterSale沒取這個欄位）。
    total_volume：當日總成交量，跟day_trade_volume要用同一個單位
    （FinMind的Volume是「股」，跟系統其他地方習慣用「張」不同，呼叫端
    要自己統一單位再傳進來，這裡不做單位轉換，避免呼叫端搞不清楚
    這個函式期待哪種單位）。

    回傳 dict：{verdict, label, ratio_pct, detail}
    """
    if day_trade_volume is None or total_volume is None or total_volume <= 0:
        return {"verdict": "unknown", "label": "資料不足", "ratio_pct": None,
                "detail": "缺少當沖成交量或當日總成交量資料，無法判斷。"}

    ratio_pct = round((day_trade_volume / total_volume) * 100, 1)

    if ratio_pct < cold_threshold:
        return {"verdict": "strong", "label": "情緒偏冷", "ratio_pct": ratio_pct,
                "detail": f"當沖佔比{ratio_pct}%（<{cold_threshold}%），投機氣氛不重，續抱空間還在。"}
    if ratio_pct > hot_threshold:
        return {"verdict": "weak", "label": "投機過熱", "ratio_pct": ratio_pct,
                "detail": f"當沖佔比{ratio_pct}%（>{hot_threshold}%），投機氣氛過重，主力容易利用當沖"
                          f"熱度出貨，風險升高。"}
    return {"verdict": "neutral", "label": "中性", "ratio_pct": ratio_pct,
            "detail": f"當沖佔比{ratio_pct}%，介於冷熱之間，續觀察。"}


def fetch_day_trading_info(symbol):
    """
    【R97搬進共用模組，原本在warroom_v160.py】查詢個股「現股當沖」資格——
    用FinMind的TaiwanStockDayTrading資料集，這是交易所官方認定的當沖標的
    名單。搬進core.py讓候選池篩選(system_scheduler.py的
    stage_build_intraday_pool)也能用同一份，供標記「當沖比過熱」用
    （總指揮官依實戰經驗提供：當沖比>50~60%代表短線客在對作，波動大）。

    【誠實的限制】查不到資料時回傳None，可能是「這檔真的不能當沖」，也
    可能是「這幾天剛好都沒有當沖成交量」，兩者從API本身無法100%區分，
    呼叫端不該把「查無資料」講成「確定不能當沖」。

    回傳 dict {'eligible': True, 'buy_after_sale': str, 'date': str,
    'day_trade_volume': float或None} 或 None。
    """
    try:
        _start = (datetime.now(TAIPEI_TZ) - timedelta(days=10)).strftime('%Y-%m-%d')
        payload = _finmind_get('https://api.finmindtrade.com/api/v4/data',
                               {'dataset': 'TaiwanStockDayTrading', 'data_id': symbol,
                                'start_date': _start}, max_retries=2, timeout=10)
        rows = payload.get('data', [])
        if not rows:
            return None
        # 【R97修復，總指揮官用真實資料抓到的bug】原本直接取rows[-1](最新
        # 一筆)，但FinMind當天這筆本來就是Volume=0的佔位資料——當沖量要
        # 等當天收盤後才會定案，查詢當下(尤其是盤中)最新一筆幾乎必然是0，
        # 天真地把這個0當成真實數字用，會讓當沖比計算永遠算出0.0%，不是
        # 市場真的沒有當沖量。改成從最新一筆往前找，跳過「今天」這筆
        # (不管有沒有值都跳過，因為今天的本來就不可信)，用最近一個
        # 「不是今天」的真實定案值。
        _today_str = datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d')
        latest = None
        for _row in reversed(rows):
            if _row.get('date') == _today_str:
                continue   # 今天這筆是佔位資料，不可信，跳過
            latest = _row
            break
        if latest is None:
            return None   # 扣掉今天之後完全沒有其他資料，誠實回報查無資料
        return {'eligible': True, 'buy_after_sale': str(latest.get('BuyAfterSale', '') or ''),
                'date': latest.get('date', ''),
                'day_trade_volume': safe_float(latest.get('Volume')) if latest.get('Volume') is not None else None}
    except Exception as _e:
        print(f"[fetch_day_trading_info-診斷] {symbol} 抓當沖資格失敗：{type(_e).__name__}: {_e}")
        return None


def evaluate_margin_balance_regime(current_balance, balance_history, near_high_pct=95.0, near_low_pct=105.0):
    """
    融資餘額水位：依附件26——融資餘額在低檔或下降，代表散戶還沒大量進場
    接盤，行情還有空間，續抱風險較低；融資餘額持續創高，代表散戶已經
    大量進場，主力容易趁高檔出貨給散戶接。

    current_balance：今天的融資餘額（張或股，跟balance_history單位一致
    即可，這裡只做相對比較，不涉及絕對單位換算）。
    balance_history：近N天的融資餘額歷史（不含今天），list of float。

    判斷邏輯：今天餘額 >= 近期最高值的near_high_pct%(預設95%，接近或
    創新高) → weak(過熱警示)；今天餘額 <= 近期最低值的near_low_pct%
    (預設105%，接近或創新低) → strong(低檔，續抱空間還在)；其餘neutral。

    回傳 dict：{verdict, label, pct_vs_recent_high, detail}
    """
    if current_balance is None or not balance_history:
        return {"verdict": "unknown", "label": "資料不足", "pct_vs_recent_high": None,
                "detail": "缺少融資餘額歷史資料，無法判斷水位。"}

    recent_high = max(balance_history)
    recent_low = min(balance_history)
    if recent_high <= 0:
        return {"verdict": "unknown", "label": "資料不足", "pct_vs_recent_high": None,
                "detail": "融資餘額歷史資料異常，無法判斷水位。"}

    pct_vs_recent_high = round((current_balance / recent_high) * 100, 1)

    if current_balance >= recent_high * (near_high_pct / 100.0):
        return {"verdict": "weak", "label": "融資餘額創高，散戶大量進場", "pct_vs_recent_high": pct_vs_recent_high,
                "detail": f"今天融資餘額達近期最高的{pct_vs_recent_high}%，接近或創新高，"
                          f"散戶已大量進場接盤，主力容易趁高檔出貨，留意風險。"}
    if recent_low > 0 and current_balance <= recent_low * (near_low_pct / 100.0):
        return {"verdict": "strong", "label": "融資餘額低檔，散戶還沒進場", "pct_vs_recent_high": pct_vs_recent_high,
                "detail": f"今天融資餘額接近近期低點，散戶還沒大量進場，主力還有操作空間，續抱風險較低。"}
    return {"verdict": "neutral", "label": "中段", "pct_vs_recent_high": pct_vs_recent_high,
            "detail": f"今天融資餘額為近期最高的{pct_vs_recent_high}%，介於高低檔之間，續觀察。"}


# ==============================================================================
# 三之十四、Step 1 VWAP升級（R96新增，累積清單第7項）——用5分K反推近似
# VWAP(Typical Price加權平均法)，比原本的高低區間百分位更貼近機構執行基準。
# ==============================================================================
def calc_intraday_vwap_from_bars(bars):
    """
    用5分K bars反推近似VWAP（Typical Price加權平均法）：
    VWAP ≈ Σ(典型價_i × 量_i) / Σ(量_i)，典型價 = (High+Low+Close)/3。

    這不是精確VWAP（精確版需要逐筆成交價量，我們沒有那麼細的資料），是
    業界公認、資料不夠精細時的標準近似算法，跟只用日K高低區間百分位比，
    更貼近「大部分成交量發生在哪個價位」。

    bars: list of dict（intraday_5min_bars格式，需要High/Low/Close/Volume
    或high/low/close/volume欄位皆可，這裡兩種鍵名都會嘗試）。

    回傳 float（近似VWAP）或None（沒有有效K棒/總量為0時，不假裝有答案）。
    """
    if not bars:
        return None
    total_pv, total_v = 0.0, 0.0
    for b in bars:
        h = b.get('High', b.get('high'))
        l = b.get('Low', b.get('low'))
        c = b.get('Close', b.get('close'))
        v = b.get('Volume', b.get('volume'))
        if h is None or l is None or c is None or v is None or v <= 0:
            continue
        typical = (h + l + c) / 3.0
        total_pv += typical * v
        total_v += v
    if total_v <= 0:
        return None
    return round(total_pv / total_v, 2)


def evaluate_vwap_position(curr_price, vwap):
    """
    站不站得上VWAP——依附件29：尾盤站回均價線之上=多方守住，明天有機會
    延續；跌破均價線=空方壓境，今天該清掉。這裡只做「現價 vs VWAP」的
    單純位置判斷，不含附件29額外要求的「尾盤時段」跟「量能配合」——那些
    留給呼叫端自行決定要不要疊加（例如只在收盤前30分鐘才呼叫這個判斷，
    搭配Step4時段選關使用）。

    回傳 dict：{verdict, label, vwap, deviation_pct, detail}
    """
    if curr_price is None or vwap is None or vwap <= 0:
        return {"verdict": "unknown", "label": "資料不足", "vwap": vwap, "deviation_pct": None,
                "detail": "缺少VWAP或現價資料，無法判斷。"}

    deviation_pct = round((curr_price - vwap) / vwap * 100, 2)
    if curr_price >= vwap:
        return {"verdict": "strong", "label": "站上均價線", "vwap": vwap, "deviation_pct": deviation_pct,
                "detail": f"現價{curr_price}站上VWAP({vwap})，乖離{deviation_pct:+.2f}%，多方守住。"}
    return {"verdict": "weak", "label": "跌破均價線", "vwap": vwap, "deviation_pct": deviation_pct,
            "detail": f"現價{curr_price}跌破VWAP({vwap})，乖離{deviation_pct:+.2f}%，空方壓境。"}


# 四、核心評分邏輯（多因子共振評分引擎，R40起改用因子註冊表架構）
# ==============================================================================
# 四之一、因子註冊表——加因子＝寫新函式+一行register，不動舊因子。
# 因子函式簽名：fn(ctx:dict) -> (delta:int, reason)。
ADDITIVE_FACTORS = []


def register_factor(name):
    """裝飾器：把因子函式加進 ADDITIVE_FACTORS 清單，同時保留函式本身可獨立測試。"""
    def _deco(fn):
        ADDITIVE_FACTORS.append((name, fn))
        return fn
    return _deco


@register_factor("ma_position")
def _factor_ma_position(ctx):
    """均線位置：站穩多頭排列 +2／僅站上5MA +1／跌破5MA -2。"""
    price, ma5, ma20 = ctx["price"], ctx["ma5"], ctx["ma20"]
    if price > ma5 > ma20:
        return 2, "站穩多頭"
    elif price > ma5:
        return 1, "站上5MA"
    elif price < ma5:
        return -2, "跌破5MA"
    return 0, None


@register_factor("foreign_buy")
def _factor_foreign_buy(ctx):
    """
    外資單日買賣超：買超 +1／賣超 -1。

    【R97修復，見開發歷程.md】原本沒有None防護——網頁版呼叫端一律預設
    foreign_buy=0.0（不是None），從沒撞到這個問題；system_scheduler.py
    新增的compute_full_signal_for在籌碼抓取失敗時傳None進來，直接讓這裡
    的fb>0比較拋出TypeError，連帶讓候選池篩選整批股票評分失敗。補上跟
    其他籌碼/基本面因子一致的None防護（缺資料=不觸發，不報錯）。
    """
    fb = ctx["foreign_buy"]
    if fb is None:
        return 0, None
    if fb > 0:
        return 1, f"外買{fb:,.0f}"
    elif fb < 0:
        return -1, f"外賣{abs(fb):,.0f}"
    return 0, None


@register_factor("volume_ratio")
def _factor_volume_ratio(ctx):
    """量能：量縮力竭(<0.6倍) -1／爆量(>2.0倍) +1。"""
    vr = ctx["vol_ratio"]
    if vr < 0.6:
        return -1, "量縮力竭"
    elif vr > 2.0:
        return 1, "爆量"
    return 0, None


@register_factor("open_high_close_low")
def _factor_ohcl(ctx):
    """開高走低轉弱：-2。"""
    if ctx["is_ohcl"]:
        return -2, "開高走低轉弱"
    return 0, None


@register_factor("buffer_pct")
def _factor_buffer(ctx):
    """防守線緩衝不足(<1%)：-1。"""
    bp = ctx["buffer_pct"]
    if bp < 1.0:
        return -1, f"緩衝僅{bp:.1f}%"
    return 0, None


@register_factor("landmine")
def _factor_landmine(ctx):
    """基本面地雷：-2。"""
    if ctx["landmine"]:
        return -2, "💀 基本面地雷"
    return 0, None


@register_factor("financial_risk")
def _factor_financial_risk(ctx):
    """
    【R98續17新增，總指揮官方向C：價值面(河流圖/體質評分)融合進短波段
    判斷】financial_health_snapshot.risk_score（compute_financial_risk_
    score()算好的0-100分，越高風險越高，見該函式docstring：ROE虧損/
    現金流品質差/負債比過高/利息保障不足/自由現金流為負五個維度）。

    這是landmine之外「第二層基本面濾網」，兩者故意不合併成同一個因子：
    landmine是「短期基本面地雷」(營收年減+外資賣超同時出現的即時警訊)，
    這裡是「長期財務體質」(季報等級、變化慢的結構性風險)，分開才能各自
    誠實表態、互不掩蓋——一檔股票可能長期體質健康但短期營收年減(不是
    landmine但財務風險低)，也可能長期體質已經在惡化但短期還沒被抓到
    landmine的兩個條件(財務風險高但不是landmine)，這是兩種不同的警訊。

    只在高風險(>=60分)時降級，中風險(30-59)不動分數——避免過度保守
    (財報體質普通的股票很多，不該每一檔都被扣分，只有真的體質差才降級)。
    缺值(None，代表這季還沒排程掃到，或不在掃描範圍內)不觸發，不假裝
    知道，向下相容既有呼叫端(排程/網頁端目前都還沒傳這個參數，傳None
    效果等同R98續17之前的行為)。
    """
    risk = ctx.get("financial_risk_score")
    if risk is None:
        return 0, None
    if risk >= 60:
        return -2, f"⚠️ 財務體質高風險({risk}分)"
    return 0, None


@register_factor("ma_compression_breakout")
def _factor_compression_breakout(ctx):
    """
    【R41 新增】均線糾結+爆量突破：MA5/20/60三線糾結（(最高-最低)/最低 < 5%）
    且當日爆量(1.5~2.5倍均量)：+2，代表盤整後帶量突破，是相對乾淨的起漲訊號。
    上漲但量縮(<0.8倍均量)：-1，代表上漲沒有量能支撐，是常見的誘多假突破。

    ma60/vol_ratio 任一缺值時這個因子不觸發（None-safe），不會因為缺資料
    而誤判——這個因子需要的資料在批次掃描時本來就都算好了，缺值多半代表
    上市時間太短(不足60日均線)，這種情況下不判斷比亂猜安全。
    """
    ma5, ma20, ma60 = ctx.get("ma5"), ctx.get("ma20"), ctx.get("ma60")
    vr = ctx.get("vol_ratio")
    gain = ctx.get("gain")
    if ma5 is None or ma20 is None or ma60 is None or vr is None or gain is None:
        return 0, None
    if ma5 <= 0 or ma20 <= 0 or ma60 <= 0:
        return 0, None
    vals = [ma5, ma20, ma60]
    compression = (max(vals) - min(vals)) / min(vals) if min(vals) > 0 else 1.0
    is_compressed = compression < 0.05
    if is_compressed and 1.5 <= vr <= 2.5:
        return 2, "均線糾結+爆量突破"
    if gain > 0 and vr < 0.8:
        return -1, "上漲量縮(誘多疑慮)"
    return 0, None


@register_factor("consecutive_breakout")
def _factor_consecutive_breakout(ctx):
    """
    【R98新增，取材CMoney「強棒旺旺來」多方條件1「強勢噴出」】連續遞增
    突破：過去5天K棒內，若有≥2根K棒同時滿足「高點>前一根高點 且 低點>
    前一根低點」，代表股價正在墊高整理、漲勢已形成，是跟ma_compression_
    breakout(均線壓縮突破)不同角度的突破辨識——那個看的是「均線糾結後
    帶量噴出」，這個看的是「純粹價格結構的高低點抬升」，兩者可能同時
    觸發(疊加)也可能只有一個觸發，各自獨立判斷同一件事的不同面向。

    ctx["higher_high_low_streak"]是由呼叫端(compute_full_signal_for/
    calculate_signals_worker/_backtest_one_stock)呼叫warroom_core.
    compute_higher_high_low_streak(high, low)算好的布林值傳進來——
    factor函式本身不重算歷史K棒，維持ctx只吃純量值的既有架構慣例。

    給+1（比ma_compression_breakout的+2保守——這是比較寬鬆的型態定義，
    觸發頻率會比均線壓縮突破高，起始配分先保守，等回測資料校準後再調整，
    比照ma_compression_breakout當初R41上線時的同樣做法）。缺值時
    （None，代表呼叫端沒有算這個資料，例如舊呼叫端還沒接上）不觸發，
    向下相容既有呼叫端。
    """
    streak = ctx.get("higher_high_low_streak")
    if streak is None:
        return 0, None
    if streak:
        return 1, "連續高低點遞增突破"
    return 0, None


@register_factor("buyer_seller_concentration")
def _factor_buyer_seller_concentration(ctx):
    """
    【R98新增，總指揮官指示：買賣家數差代理指標接入評分】取材CMoney「主力
    狂收噴發股」/「主力能量匿藏股」的核心判準「買賣家數差為負=籌碼集中」。

    ctx["buyer_seller_diff_proxy"]是由呼叫端算好的代理指標（前15大分點裡
    買超家數−賣超家數），diff<0代表買超分點家數少於賣超分點家數，代理判定
    籌碼集中在少數分點手中，是主力吸籌訊號。給+1（保守起始配分，跟其他R98
    新因子一致，等回測校準）。

    【重要，R62誠實顯示】這是代理指標——broker_flows只有前15大分點，不是
    CMoney原版的全市場帳戶數。所以：
    - 配分刻意保守(+1)，不讓一個代理指標主導評分
    - 缺值(None，多數股票沒有broker_flows資料)一律不觸發，向下相容，
      不會因為大部分股票沒有分點資料就把它們評分往下拉

    這個因子跟其他因子有個重要差異：資料來源(broker_flows)不是每檔都有，
    只有「持倉+雷達+波段+當沖+週轉率宇宙」聯集範圍內、且分點抓取成功的
    股票才有值。這是刻意的——這些本來就是系統重點追蹤的股票，對它們多一個
    籌碼集中維度是加分；其餘股票這個因子靜默跳過(回傳0)，不影響原本評分。
    """
    diff = ctx.get("buyer_seller_diff_proxy")
    if diff is None:
        return 0, None
    if diff < 0:
        return 1, f"買賣家數差代理為負({diff})·籌碼集中"
    return 0, None


@register_factor("institutional_resonance")
def _factor_institutional_resonance(ctx):
    """
    【R41 新增】法人共振：外資與投信「同一天」都是買超（土洋合作），+2。
    只看同向同買，不看賣超方向（賣超已經由 foreign_buy 這個既有因子涵蓋），
    避免同一件事被算兩次分數。
    """
    fb, tb = ctx.get("foreign_buy"), ctx.get("trust_buy")
    if fb is None or tb is None:
        return 0, None
    if fb > 0 and tb > 0:
        return 2, "法人共振(外資+投信同買)"
    return 0, None


@register_factor("institutional_persistence")
def _factor_institutional_persistence(ctx):
    """
    【R41 新增，R58精確化】法人持續性：外資連續買超，代表不是單日突襲、
    是持續性買超，+2。

    【R58】原本這裡只有「5日/10日買超方向是否一致」這個代理判斷，理由是
    calculate_signals_worker當時只彙總到5日/10日總量，沒有逐日明細可以
    精確判斷「恰好連續3天」。後來發現逐日明細(inst_df)其實本來就已經抓
    好、只是沒有傳到這一層——R58把它接上，foreign_buy_streak3現在是
    「最新3天是否每天都外資買超」的精確結果，不再是方向代理。

    向下相容：foreign_buy_streak3為None時（呼叫端沒有逐日資料，例如
    system_scheduler.py目前的精簡版訊號計算），自動退回舊版5日/10日
    方向代理，不會報錯也不會漏判。
    """
    streak3 = ctx.get("foreign_buy_streak3")
    if streak3 is not None:
        if streak3:
            return 2, "法人持續性(連續3日買超)"
        return 0, None

    f5, f10 = ctx.get("foreign_buy_5d"), ctx.get("foreign_buy_10d")
    if f5 is None or f10 is None:
        return 0, None
    if f5 > 0 and f10 > 0:
        return 2, "法人持續性(10日同向續買·代理判斷)"
    return 0, None


@register_factor("revenue_momentum")
def _factor_revenue_momentum(ctx):
    """【R41 新增】營收動能：最新月營收 MoM>0 且 YoY>0（雙增），+1。"""
    mom, yoy = ctx.get("rev_mom"), ctx.get("rev_yoy")
    if mom is None or yoy is None:
        return 0, None
    if mom > 0 and yoy > 0:
        return 1, "營收雙增"
    return 0, None


def run_additive_factors(ctx):
    """依序執行 ADDITIVE_FACTORS 清單裡全部的因子，回傳 (總分, 理由清單)。"""
    score = 0
    reasons = []
    for _name, fn in ADDITIVE_FACTORS:
        delta, reason = fn(ctx)
        if delta:
            score += delta
        if reason:
            reasons.append(reason)
    return score, reasons


def run_additive_factors_detailed(ctx):
    """
    【R97續20新增，多因子權重可視化深版的地基】run_additive_factors()的
    明細版——回傳每個因子各自的delta，不只是加總後的總分。

    現有評分不是簡單線性加權（不是w1*f1+w2*f2這種連續加權和），是10個
    規則式因子（例如「站穩多頭+2／僅站上5MA+1／跌破5MA-2」這種離散規則）。
    因子內部的規則邏輯（怎樣算「站穩多頭」）不該讓使用者調，那是判斷
    邏輯本身；真正該讓使用者調的是「這個因子這次命中後，算出來的分數
    要打幾折/放大幾倍」——也就是每個因子外掛一個獨立的權重倍率。

    回傳：(總分, 理由清單, 因子明細dict)
    因子明細dict格式：{因子name: delta}，即使該因子這次沒觸發(delta=0)
    也會出現在dict裡（值為0），這樣半夜排程存進factor_snapshot時，
    每一列的欄位是固定的（10個因子對應10個欄位），不會因為某天某因子
    沒觸發就欄位不齊。

    這個函式不影響run_additive_factors()原本的行為——兩者並存，
    calculate_signals_worker等既有呼叫端維持用原本那個，不用改。
    """
    score = 0
    reasons = []
    detail = {}
    for name, fn in ADDITIVE_FACTORS:
        delta, reason = fn(ctx)
        detail[name] = delta or 0
        if delta:
            score += delta
        if reason:
            reasons.append(reason)
    return score, reasons, detail


def apply_custom_factor_weights(factor_detail, weight_multipliers=None):
    """
    【R97續20新增，多因子權重可視化深版用】拿run_additive_factors_detailed()
    存好的因子明細，套用使用者自訂的權重倍率，重新加總出分數——這一步
    純粹是數學運算(dict取值+乘+加總)，不牽涉任何網路請求，全市場上千檔
    重算一次是毫秒等級，可以放心在網頁端即時回應滑桿拖動。

    weight_multipliers: {因子name: 倍率}，沒提供的因子倍率預設1.0
    （等同原本run_additive_factors()的行為，不調權重時结果完全一致）。
    倍率允許0（該因子完全關閉）到任意正數（放大），不允許負數（因子
    「反著算」的語意不明確，這裡刻意不開放，避免使用者調出邏輯上
    矛盾的權重組合）。

    回傳：加權後的總分（浮點數，因為倍率可能是小數，例如0.5）。
    """
    weight_multipliers = weight_multipliers or {}
    total = 0.0
    for name, delta in factor_detail.items():
        w = weight_multipliers.get(name, 1.0)
        w = max(0.0, w)   # 不允許負權重
        total += delta * w
    return round(total, 2)


def apply_override_rules(score, reasons, market_bull, is_volume_dump, enable_doomsday, gain, buffer_pct,
                         day_trader_alert=False, trend_gate_triggered=False,
                         is_overheated=False, attack_reversal_triggered=False):
    """
    套用「一票否決／強制調整」類規則——這些不是簡單加減分，是在因子加總完成
    後，依照特定條件覆蓋或壓制總分。順序跟原本 determine_signal 完全一致：
    大盤位階降級 → 爆量下殺強制偏空 → 過熱煞車 → 連續攻擊熄燈反轉 →
    趨勢資格硬閘門 → 末日熔斷 → 隔日沖警示。

    【R41 更新】新增因子後滿分擴大到約±10，門檻同步等比例放大（起始值，
    R42會用回測資料重新校準，這裡先用這組協商過的起始值）：
    大盤破20MA時，偏多攻擊門檻從6提高到8——原本6~7分會觸發🔥的，
    現在會被壓到剛好卡在門檻之下(5分，落入🟡觀察偏多區間)，不再是舊版的
    「score>=3就砍成2」這種綁死在舊滿分±5的寫法。

    【R41 新增】隔日沖警示：買超第一名分點若命中已知隔日沖名單，扣3分
    （不是一票否決，是降級）。理由見 check_day_trader_alert 的說明——
    同一分點底下客戶眾多，不該直接判死刑，扣分讓它「比較難但不是不可能」
    衝上偏多攻擊門檻，同時新增的爆量突破+2分因子正好是隔日沖第一天的典型
    盤面特徵，這個警示是那個新因子的必要配套。

    【R96新增，累積清單第1+2項】趨勢資格硬閘門：股價連續3天收在月線
    (MA20)下方時觸發（見evaluate_trend_qualification_gate），強制把分數
    壓到-6以下——比爆量下殺(-3)更嚴格，直接確保落入classify_score的
    「🔵偏空防守」區間，不是「⚠️轉弱謹慎」。這是刻意的設計：批次一分析
    這是整套框架信心最高、最不可退讓的核心規則（同一條規則被原作者用
    兩張不同的圖重複強調），該是「一票否決」而不是溫和降級——不能讓
    基本面/籌碼分數再高，也蓋不過「月線已經破3天」這個事實。
    trend_gate_triggered預設False，向下相容——呼叫端沒有算這個閘門時
    （例如還沒把evaluate_trend_qualification_gate接進呼叫端），行為
    等同這次新增之前，不會報錯也不會誤觸發。

    【R98新增】is_overheated：布林通道過熱(股價超過MA20+3倍標準差，見
    detect_bollinger_overheat)。壓到score上限3分——不是像爆量下殺/趨勢
    閘門那樣強制偏空(過熱不代表要賣，只是「不建議追價」)，而是「不管
    其他因子多強，都不該衝到🔥偏多攻擊等級去追高」，用min(score, 3)
    達成這個效果，比is_volume_dump(min(score,-3))溫和很多。

    【R98新增】attack_reversal_triggered：連續攻擊熄燈反轉(見
    detect_attack_streak_reversal)。扣2分（降級，不是否決）——連續攻擊
    後動能停止是提前示警，但不到「一定要出場」的確定性，用扣分讓它
    「比較難但不是不可能」維持偏多評等，跟隔日沖警示的降級處理方式一致。
    """
    if not market_bull:
        if 6 <= score < 8:
            score = 5; reasons.append("🌧️ 大盤破20MA·降級(門檻提高至8)")

    if is_volume_dump:
        score = min(score, -3); reasons.append("🚨 爆量下殺·主力出貨")

    if is_overheated:
        score = min(score, 3); reasons.append("🥵 布林過熱(>3倍標準差)·不建議追價")

    if attack_reversal_triggered:
        score -= 2; reasons.append("🕯️ 連續攻擊熄燈·動能減弱疑慮")

    if trend_gate_triggered:
        score = min(score, -7); reasons.append("⛔ 趨勢資格不符(連續3天破月線)·無條件出場")

    if enable_doomsday and (gain <= -7.0 or buffer_pct < 0):
        score = min(score, -3); reasons.append("💀 末日熔斷觸發")

    if day_trader_alert:
        score -= 3; reasons.append("⚠️ 買超第一名疑似隔日沖分點(降級)")

    return score, reasons


def classify_score(score):
    """
    把最終分數對應到判定文字/顏色。

    【R41 更新】新增因子後滿分擴大到約±10，門檻等比例放大（起始值，
    R42會用3年回測資料重新校準，這裡先用協商過的起始值，不是隨便訂的）：
    🔥偏多攻擊≥6（原3）／🟡觀察偏多≥2（原1）／
    🔵偏空防守≤-6（原-3）／⚠️轉弱謹慎≤-2（原-1）
    """
    if score >= 6:   return "🔥 偏多攻擊", "#ff4d4d"
    elif score >= 2: return "🟡 觀察偏多", "#ffab00"
    elif score <= -6: return "🔵 偏空防守", "#2979ff"
    elif score <= -2: return "⚠️ 轉弱謹慎", "#ff9100"
    else:            return "⚖️ 中立震盪", "#888"


def compute_pe_percentile_score(pe_hist_df, current_pe):
    """
    【R98續106新增，總指揮官指示：value_score從絕對PE門檻升級為歷史百分位】

    這不是新設計一套評分規則——是把網頁版build_valuation()裡「現在PE的
    歷史百分位評分」那段邏輯抽成共用函式，讓排程端(system_scheduler.py
    的簡化版value_score)也能用同一套標準，不再各自維護一份（跟R98續101
    「兩邊各自寫一份」踩過的同一類問題）。

    純計算，不做任何網路呼叫——pe_hist_df由呼叫端先抓好傳進來，通常會
    跟compute_landmine_flag()共用同一份(避免同一檔股票在同一次評分裡
    對FinMind的TaiwanStockPER多打一次API)。

    評分規則跟build_valuation()完全一致：
      樣本>=60筆時，用「現在PE比過去多少比例的歷史PE還便宜」評分：
        百分位<=20（自己歷史最便宜兩成）：+30
        百分位<=40：+18　｜　百分位<=60：+5　｜　百分位<=80：-10
        百分位>80（自己歷史最貴兩成）：-20
      樣本不足60筆時，退回絕對門檻（PE<=12:+20／<=18:+10／>PE_LANDMINE:-12），
      這是誠實的降級行為，不是假裝有精確依據。

    回傳dict：percentile/pe_p25/pe_p50/pe_p75/pe_hist_ok/score_delta。
    """
    valid_pe = None
    if pe_hist_df is not None and not pe_hist_df.empty and 'PER' in pe_hist_df.columns:
        valid_pe = pe_hist_df['PER'].dropna()
        valid_pe = valid_pe[valid_pe > 0]

    percentile = None
    pe_p25 = pe_p50 = pe_p75 = 0.0
    pe_hist_ok = False

    if valid_pe is not None and len(valid_pe) >= 60:
        pe_hist_ok = True
        pe_p25 = round(float(valid_pe.quantile(0.25)), 1)
        pe_p50 = round(float(valid_pe.quantile(0.50)), 1)
        pe_p75 = round(float(valid_pe.quantile(0.75)), 1)
        if current_pe and current_pe > 0:
            percentile = round(float((valid_pe < current_pe).mean() * 100), 1)

    score_delta = 0
    if percentile is not None:
        if percentile <= 20:   score_delta = 30
        elif percentile <= 40: score_delta = 18
        elif percentile <= 60: score_delta = 5
        elif percentile <= 80: score_delta = -10
        else:                  score_delta = -20
    elif current_pe and current_pe > 0:
        if current_pe <= 12:   score_delta = 20
        elif current_pe <= 18: score_delta = 10
        elif current_pe > PE_LANDMINE: score_delta = -12

    return {'percentile': percentile, 'pe_p25': pe_p25, 'pe_p50': pe_p50, 'pe_p75': pe_p75,
            'pe_hist_ok': pe_hist_ok, 'score_delta': score_delta}


def compute_true_mdd_from_snapshots(snapshots, min_samples=30):
    """
    【R98續110新增，深層系統檢視P2-2：最大拉回計算精確化】

    用system_scheduler.py的stage_portfolio_value_snapshot()每天累積的
    portfolio_value_snapshot紀錄，算真正的peak-to-trough最大拉回。

    跟dashangdao.py既有的compute_risk_metrics()是互補關係，不是取代：
      compute_risk_metrics() 只在「平倉那一刻」取樣，會漏掉「抱著虧損
      部位期間，中途曾經更深的拉回」；這裡是每天一個資料點，能抓到
      這種盲點，但需要累積夠多天數才有統計意義。

    snapshots: list of dict，需要有snapshot_date/total_equity_pct
    （呼叫端直接把從Supabase查出來的portfolio_value_snapshot整批傳進來
    即可，這裡自己負責排序，不假設呼叫端已經排好）。

    樣本 < min_samples(預設30天，跟這個repo其他地方的樣本數門檻一致)
    時回傳ready=False，不假裝有統計意義的數字。
    """
    # 【2026-10-05】略過「當時報價全抓失敗、未實現被記成 0」的快照(calc_method=v1_no_quotes)，
    # 它們會憑空製造假的拉回。
    snapshots = [s for s in (snapshots or []) if s.get('calc_method') != 'v1_no_quotes']
    if not snapshots or len(snapshots) < min_samples:
        return {'ready': False, 'sample_count': len(snapshots) if snapshots else 0,
               'min_samples': min_samples}

    _sorted = sorted(snapshots, key=lambda s: s.get('snapshot_date', ''))
    peak = -float('inf')
    max_dd = 0.0
    equity_curve = []
    for s in _sorted:
        v = float(s.get('total_equity_pct', 0) or 0)
        peak = max(peak, v)
        dd = peak - v
        max_dd = max(max_dd, dd)
        equity_curve.append({'date': s.get('snapshot_date', ''), 'cum_return': round(v, 2)})

    return {'ready': True, 'sample_count': len(_sorted), 'min_samples': min_samples,
           'max_drawdown_pct': round(max_dd, 2), 'equity_curve': equity_curve,
           'latest_total_equity_pct': round(float(_sorted[-1].get('total_equity_pct', 0) or 0), 2),
           'latest_total_pnl': (round(float(_sorted[-1]['total_pnl']), 0)
                                if _sorted[-1].get('total_pnl') is not None else None)}


def compute_landmine_flag(symbol, curr_price, rev_yoy, f_5d, token=None, pe_years=3, sb=None,
                          pe_hist_df=None):
    """
    【R97補做，總指揮官確認：地雷警訊要接上排程】跟網頁版
    calculate_signals_worker的is_expensive/landmine公式完全對齊：
    估值百分位>=80(或抓不到百分位、退回PE>PE_LANDMINE的固定倍數備援)
    + 營收年增衰退 + 外資5日賣超，三者同時成立才判定地雷。

    rev_yoy/f_5d由呼叫端傳入（compute_full_signal_for已經算過這兩個值，
    不在這裡重算，避免同一份資料抓兩次）。

    EPS用「用最新PER反推」的方式取得（curr_price / 最新PER），跟網頁版
    trailingEps抓不到時的備援路徑一致——這裡刻意不額外呼叫yfinance
    Ticker.info多抓一次trailingEps，直接用反推法，跟fetch_pe_history
    共用同一次FinMind呼叫取得的資料，不多花一次API成本。

    【R98續106修改】新增pe_hist_df選填參數——呼叫端如果已經抓過歷史PE
    (例如value_score也需要同一份資料)，可以直接傳進來，這裡就不會重複
    打一次FinMind；沒傳時維持原本行為，自己內部抓一次，向下相容。

    回傳dict：{'landmine': bool, 'percentile':..., 'pe':..., 'eps':...,
    'pe_hist_df': DataFrame, 'score_delta':...}——score_delta是給
    value_score直接複用的PE評分部分，不用再重算一次percentile。
    任何一段資料抓不到，保守回傳landmine=False（不誤判成地雷，也不假裝
    有地雷警訊），不中斷呼叫端的整體評分流程。
    """
    from pe_quality import describe_pe_history, strict_enabled
    quality = describe_pe_history(None)
    _empty_result = {'landmine': False, 'percentile': None, 'pe': None, 'eps': None,
                     'pe_hist_df': None, 'score_delta': 0, 'pe_quality': quality}
    try:
        if pe_hist_df is None:
            pe_hist_df = fetch_pe_history(symbol, token, years=pe_years, sb=sb)
        quality = describe_pe_history(pe_hist_df)
        _empty_result['pe_quality'] = quality
        if pe_hist_df is None or pe_hist_df.empty or 'PER' not in pe_hist_df.columns:
            return _empty_result
        valid_pe = pe_hist_df['PER'].dropna()
        valid_pe = valid_pe[valid_pe > 0]
        if valid_pe.empty or curr_price <= 0:
            return {**_empty_result, 'pe_hist_df': pe_hist_df}
        if strict_enabled() and quality['status'] != 'usable':   # 【R76】候選策略，預設關；下游以 pe_quality 判讀為「無法判定」
            return {**_empty_result, 'pe_hist_df': pe_hist_df}

        latest_per = float(valid_pe.iloc[-1])
        if latest_per <= 0:
            return {**_empty_result, 'pe_hist_df': pe_hist_df}
        eps = round(curr_price / latest_per, 2)
        pe = round(curr_price / eps, 1) if eps > 0 else 0.0

        _pe_score = compute_pe_percentile_score(pe_hist_df, pe)
        percentile = _pe_score['percentile']

        is_expensive = ((percentile is not None and percentile >= 80)
                        or (percentile is None and eps > 0 and pe > PE_LANDMINE))
        landmine = bool(is_expensive and (rev_yoy is not None and rev_yoy < 0)
                        and (f_5d is not None and f_5d < 0))
        return {'landmine': landmine, 'percentile': percentile, 'pe': pe, 'eps': eps,
               'pe_hist_df': pe_hist_df, 'score_delta': _pe_score['score_delta'], 'pe_quality': quality}
    except Exception as e:
        print(f"[compute_landmine_flag] {symbol} 計算失敗，保守回傳False："
              f"{type(e).__name__}: {e}")
        return _empty_result


def determine_signal(current_price, ma5, ma20, foreign_buy, vol_ratio, is_open_high_close_low,
                     buffer_pct, gain=0.0, enable_doomsday=False,
                     market_bull=True, landmine=False, is_volume_dump=False,
                     ma60=None, trust_buy=None, foreign_buy_5d=None, foreign_buy_10d=None,
                     rev_mom=None, rev_yoy=None, day_trader_alert=False,
                     foreign_buy_streak3=None, trend_gate_triggered=False,
                     higher_high_low_streak=None, is_overheated=False,
                     attack_reversal_triggered=False, buyer_seller_diff_proxy=None,
                     financial_risk_score=None):
    """
    ⚠️⚠️⚠️【R97強制規定，見開發歷程.md「評分邏輯稽核」章節】⚠️⚠️⚠️
    這個函式的參數清單，就是這個系統所有風控/加分機制的完整清單。
    只要你「新增/刪除/改名這個函式的任何參數」，或「修改任何一個呼叫端
    （determine_signal(...)的呼叫處，目前有v160.py跟system_scheduler.py
    兩處）」，動手改之前跟改完之後，都必須執行一次：
        python3 audit_scoring_wiring.py
    這支腳本會自動比對「這個函式支援哪些參數」vs「每個呼叫端實際傳了
    哪些參數」，抓出「支援但從沒被任何呼叫端傳遞過」的參數——這正是
    R97就任by這種方式抓到is_volume_dump/trend_gate_triggered/
    market_bull/landmine四個被靜默漏接的真實案例，不是假設性的預防措施。

    多因子共振評分引擎（R40起改用因子註冊表架構，見上方 ADDITIVE_FACTORS；
    R41新增均線糾結+爆量/法人共振/法人持續性/營收動能四個因子+隔日沖警示）。

    R41新增的參數全部預設 None/False——呼叫端沒有提供這些資料時（例如排程端
    目前還沒有籌碼/基本面資料管線，規劃在R41的排程資料抓取一起補上前），
    對應的新因子就是「因為缺資料而不觸發」，不會報錯也不會亂猜，行為等同
    R41之前的舊版。這是刻意設計成向下相容，讓網頁版跟排程端可以分階段
    採用新因子，不用同一輪一次全部改完。

    day_trader_alert：見 check_day_trader_alert 的說明，目前只有手動查證
    某檔股票、有分點資料時才有意義（批次全市場掃描沒有分點資料）。

    【R58新增】foreign_buy_streak3：法人持續性因子的精確版信號（連續3天外資
    買超與否，True/False/None）。同樣預設None、向下相容——沒傳就是「不知道」，
    因子函式會自動退回舊版的5日/10日方向代理，不會報錯。

    【R96新增】trend_gate_triggered：趨勢資格硬閘門是否觸發（呼叫端用
    evaluate_trend_qualification_gate(hist)算出來後傳進來）。預設False，
    向下相容——沒傳就是「沒有這個資訊」，不會誤觸發強制出場。

    【R98新增】higher_high_low_streak：連續遞增突破訊號（呼叫端用
    compute_higher_high_low_streak(high, low)算出來後傳進來），True/
    False/None，預設None——沒傳就是「不知道」，consecutive_breakout
    因子不觸發，向下相容既有呼叫端。

    【R98新增】is_overheated：布林通道過熱（呼叫端用
    detect_bollinger_overheat(hist)算出來後傳進來的is_overheated欄位），
    預設False——沒傳就是「不知道/沒過熱」，不誤觸發。

    【R98新增】attack_reversal_triggered：連續攻擊熄燈反轉（呼叫端用
    detect_attack_streak_reversal(hist)算出來後傳進來的reversal_triggered
    欄位），預設False，同樣向下相容。

    【R98續17新增，總指揮官方向C：價值面融合進短波段判斷】
    financial_risk_score：呼叫端從financial_health_snapshot表讀
    risk_score欄位傳進來(排程已經在算好存起來，不用重算)，0-100分，
    >=60時financial_risk因子觸發-2降級。預設None，向下相容——沒傳
    就是「不知道」，因子不觸發，行為等同R98續17之前。
    """
    ctx = {"price": current_price, "ma5": ma5, "ma20": ma20, "ma60": ma60,
           "foreign_buy": foreign_buy, "trust_buy": trust_buy,
           "foreign_buy_5d": foreign_buy_5d, "foreign_buy_10d": foreign_buy_10d,
           "foreign_buy_streak3": foreign_buy_streak3,
           "vol_ratio": vol_ratio, "is_ohcl": is_open_high_close_low,
           "buffer_pct": buffer_pct, "landmine": landmine, "gain": gain,
           "rev_mom": rev_mom, "rev_yoy": rev_yoy,
           "higher_high_low_streak": higher_high_low_streak,
           "buyer_seller_diff_proxy": buyer_seller_diff_proxy,
           "financial_risk_score": financial_risk_score}
    score, reasons = run_additive_factors(ctx)
    score, reasons = apply_override_rules(score, reasons, market_bull, is_volume_dump,
                                          enable_doomsday, gain, buffer_pct,
                                          day_trader_alert=day_trader_alert,
                                          trend_gate_triggered=trend_gate_triggered,
                                          is_overheated=is_overheated,
                                          attack_reversal_triggered=attack_reversal_triggered)
    badge, color = classify_score(score)
    return badge, color, score, reasons


def score_zone1_fundamental(c, fin_health=None):
    """
    第一戰區（基本面）小結論。只看「這家公司值不值得這個價格」——估值位階、
    獲利能力、成長性、股利。刻意不看外資買賣、不看均線位置，那些分別是
    第三、第二戰區的事，這樣三個戰區才能各自誠實表態、也才可能互相矛盾。

    直接複用已經算好的 value_score（已移除其中的外資因子，是純基本面分數）。
    """
    vs = c.get('value_score')
    if vs is None:
        return "❓ 資料不足", "#888", "缺少估值/財報資料，無法評估"

    bits = []
    pe_pct = c.get('pe_percentile')
    if pe_pct is not None:
        if pe_pct <= 20:
            bits.append(f"估值在歷史最便宜兩成({pe_pct:.0f}%)")
        elif pe_pct >= 80:
            bits.append(f"估值在歷史最貴兩成({pe_pct:.0f}%)")
        else:
            bits.append(f"估值居中({pe_pct:.0f}%)")
    _yoy = c.get('rev_yoy')
    if _yoy is not None:
        bits.append(f"營收年增{float(_yoy):+.1f}%")
    _dy = float(c.get('div_yield', 0) or 0)
    if _dy >= 3.0:
        bits.append(f"殖利率{_dy:.1f}%")
    from pe_quality import landmine_view, problem
    if problem(c.get('pe_quality')):
        bits.append("⚠️本益比無法判定")
    if c.get('landmine'):
        bits.append(landmine_view(c)["text"])

    score = vs
    if fin_health:
        _roe = fin_health.get('roe')
        if _roe is not None:
            if _roe >= 15:
                score += 8; bits.append(f"ROE{_roe:.1f}%")
            elif _roe < 0:
                score -= 8; bits.append(f"ROE{_roe:.1f}%(虧損)")
        _gm = fin_health.get('gross_margin')
        if _gm is not None and _gm >= 30:
            score += 5; bits.append(f"毛利率{_gm:.1f}%")
        # 【R98續27修復，總指揮官反映AttributeError：cash_quality_note是
        # None時.startswith()直接炸掉】dict.get(key, default)只有在key
        # 「完全不存在」時才會用default，如果key存在但值是None(例如某些
        # 財報體質查詢流程明確把這個欄位設成None，不是省略不寫)，.get()
        # 會回傳None本身，不是空字串——None沒有.startswith()這個方法，
        # 直接AttributeError。改用(... or '')強制把None也擋成空字串，
        # 同時處理「key不存在」跟「key存在但值是None」兩種情況。
        if (fin_health.get('cash_quality_note') or '').startswith('🔴'):
            score -= 10; bits.append("⚠️現金流與獲利不一致")
        score = int(max(0, min(100, score)))

    reason = "、".join(bits) if bits else "資料有限"
    if score >= 65:
        return "🟢 偏多", "#00c853", f"體質偏好（{score}分）｜{reason}"
    if score >= 45:
        return "🟡 中性", "#ffab00", f"體質中性（{score}分）｜{reason}"
    return "🔴 偏空", "#ff4d4d", f"體質偏弱（{score}分）｜{reason}"


def score_zone2_technical(c):
    """
    第二戰區（技術面）小結論。只看價格結構本身：均線排列、MACD動能、
    RSI位階、乖離率、週線趨勢。刻意不看基本面、不看法人買賣。
    """
    price = float(c.get('price', 0) or 0)
    ma5 = float(c.get('ma5', 0) or 0)
    ma20 = float(c.get('ma20', 0) or 0)
    if price <= 0 or ma5 <= 0:
        return "❓ 資料不足", "#888", "缺少價格/均線資料，無法評估"

    s, bits = 0, []
    if price > ma5 > ma20 > 0:
        s += 2; bits.append("多頭排列")
    elif price < ma5:
        s -= 2; bits.append("跌破5MA")
        if ma20 > 0 and price < ma20:
            s -= 1; bits.append("亦破20MA")
    else:
        bits.append("均線糾結")

    macd_s = str(c.get('macd_str', ''))
    if '多方' in macd_s:
        s += 1; bits.append("MACD多方")
    elif '空方' in macd_s:
        s -= 1; bits.append("MACD空方")

    rsi = c.get('rsi_val')
    if rsi is not None:
        rsi = float(rsi)
        if rsi > 70:
            s -= 1; bits.append(f"RSI{rsi:.0f}過熱")
        elif rsi < 30:
            s += 1; bits.append(f"RSI{rsi:.0f}超賣")

    bias = c.get('bias_val')
    if bias is not None:
        bias = float(bias)
        if bias > 8:
            s -= 1; bits.append(f"乖離{bias:+.1f}%偏高")
        elif bias < -8:
            s += 1; bits.append(f"乖離{bias:+.1f}%超跌")

    wk = (c.get('weekly') or {}).get('trend')
    if wk == 'bull':
        s += 1; bits.append("週線偏多")
    elif wk == 'bear':
        s -= 1; bits.append("週線偏空")

    reason = "、".join(bits) if bits else "無明顯訊號"
    if s >= 2:
        return "🟢 偏多", "#00c853", f"結構偏多（{s:+d}）｜{reason}"
    if s <= -2:
        return "🔴 偏空", "#ff4d4d", f"結構偏空（{s:+d}）｜{reason}"
    return "🟡 中性", "#ffab00", f"方向不明（{s:+d}）｜{reason}"


def score_zone3_chips(c):
    """
    第三戰區（籌碼面）小結論。只看「誰在買、誰在賣、成本在哪」：外資/投信
    多天期買賣超、法人成本乖離、融資增減。外資因子從第一戰區移到這裡歸位。
    """
    f5 = float(c.get('f_5d', 0) or 0)
    f10 = float(c.get('f_10d', 0) or 0)
    t5 = float(c.get('t_5d', 0) or 0)
    has_any = any(c.get(k) is not None for k in ('f_5d', 'f_10d', 't_5d'))
    if not has_any:
        return "❓ 資料不足", "#888", "缺少法人籌碼資料，無法評估"

    s, bits = 0, []
    if f5 > 0:
        s += 1; bits.append(f"外資5日買超{f5:,.0f}張")
    elif f5 < 0:
        s -= 1; bits.append(f"外資5日賣超{abs(f5):,.0f}張")
    if f10 > 0 and f5 > 0:
        s += 1; bits.append("10日同向續買")
    elif f10 < 0 and f5 < 0:
        s -= 1; bits.append("10日同向續賣")

    if t5 > 0:
        s += 1; bits.append(f"投信5日買超{t5:,.0f}張")
    elif t5 < 0:
        s -= 1; bits.append(f"投信5日賣超{abs(t5):,.0f}張")

    fv = c.get('f_vwap') or {}
    _price_now = float(c.get('price', 0) or 0)
    if isinstance(fv, dict) and float(fv.get('vwap', 0) or 0) > 0 and _price_now > 0:
        dev = (_price_now - float(fv['vwap'])) / float(fv['vwap']) * 100
        if dev < 0:
            s += 1; bits.append(f"現價低於外資成本{abs(dev):.1f}%")
        elif dev > 15:
            s -= 1; bits.append(f"高於外資成本{dev:.1f}%（獲利了結壓力）")

    md = float(c.get('margin_diff', 0) or 0)
    if c.get('has_margin') and md > 0:
        s -= 1 if md > 500 else 0
        if md > 500:
            bits.append(f"融資增{md:,.0f}張（籌碼轉亂）")

    reason = "、".join(bits) if bits else "法人動作平淡"
    if s >= 2:
        return "🟢 偏多", "#00c853", f"籌碼偏多（{s:+d}）｜{reason}"
    if s <= -2:
        return "🔴 偏空", "#ff4d4d", f"籌碼偏空（{s:+d}）｜{reason}"
    return "🟡 中性", "#ffab00", f"籌碼中性（{s:+d}）｜{reason}"


def _fmt_zone_summary(badge, color, reason):
    """把戰區小結論渲染成一行 HTML（三區共用同一種視覺語言）。"""
    return (f'<div style="font-size:12px; margin-top:8px; padding-top:6px; '
            f'border-top:1px solid {color}44;">'
            f'<b style="color:{color};">{badge}</b> '
            f'<span style="color:#aaa;">{reason}</span></div>')


# ==============================================================================
# 五、證交所 MIS 即時報價（round38新增，抓取純函式，不含快取包裝）
# ==============================================================================
def _safe_mis_float(v):
    """MIS端點的數字欄位常常是"-"（無資料），安全轉float，失敗回None不編造。"""
    if v is None or v == "-":
        return None
    try:
        return float(v)
    except (ValueError, TypeError):
        return None


def _parse_mis_book(price_str, vol_str):
    """
    【R96新增，Step 5五檔節奏】解析MIS端點的五檔委買/委賣字串——價格跟張數
    各自是用底線分隔的字串（例如 "607.0_606.0_605.0_604.0_603.0"），兩條字串
    要一一對應配對。空字串、"-"、配對數量對不上時，回傳空list，不硬湊資料
    （對不上代表這次快照本身就不完整，寧可讓呼叫端知道「這次沒有五檔資料」，
    不要用錯位配對出一組看起來像資料、實際上是亂湊的五檔）。

    回傳 [(price, volume), ...]，最多5筆，價格/張數皆為float。
    """
    if not price_str or not vol_str or price_str == "-" or vol_str == "-":
        return []
    try:
        prices = [float(p) for p in price_str.strip('_').split('_') if p]
        vols = [float(v) for v in vol_str.strip('_').split('_') if v]
    except (ValueError, TypeError):
        return []
    if len(prices) != len(vols) or not prices:
        return []
    return list(zip(prices, vols))[:5]


def _fetch_and_parse_mis_chunk(chunk):
    """
    【R97抽出，供fetch_twse_mis_batch()主迴圈+拆批次重試共用同一份解析
    邏輯，不要兩處各自維護一份】對單一chunk(最多100組(symbol,ex)配對)
    發一次請求並解析，回傳 (results_dict, missing_pairs_list, diag_dict)。
    失敗時直接raise，呼叫端自行決定要不要重試/拆批次。

    【R98新增，總指揮官要求：分清楚「TWSE限流」跟「這檔今天真的還沒成交」】
    diag_dict = {'rtcode_ok': bool, 'rtcode': str或None, 'rtmessage': str或None,
                 'no_trade_syms': [...]}。之前這兩種情況從呼叫端看起來
    是同一件事（該代號都不會出現在results裡），根本分不出來，這裡把
    診斷資訊明確分開回傳：rtcode_ok=False代表整批請求層級失敗（通常是
    限流/鎖IP，chunk內每一檔都拿不到，不代表真的沒成交）；no_trade_syms
    是「API有回應、有這檔，但z欄位是'-'」——這才是真正「今天還沒成交」。
    """
    ex_ch = "|".join(f"{ex}_{sym}.tw" for sym, ex in chunk)
    results = {}
    missing_pairs = []
    diag = {'rtcode_ok': True, 'rtcode': None, 'rtmessage': None, 'no_trade_syms': []}
    # 【R98續R6(槓桿3)】逾時 6→3秒：TWSE MIS 近期0%成功率，死掉時這裡每次
    # 空等6秒、失敗又遞迴拆半重試(每片再6秒)會疊成~18秒，正是總指揮官反映
    # 「速覽/戰卡從15秒變1分鐘」的一大來源。MIS 活著時回應<1秒，3秒上限綽綽
    # 有餘、不影響正常成功；死掉時每次省一半。純數值、不動備援/拆批邏輯。
    resp = _SESSION.get("https://mis.twse.com.tw/stock/api/getStockInfo.jsp",
                        params={"ex_ch": ex_ch, "json": "1", "delay": "0"}, timeout=3)
    data = resp.json()
    if data.get("rtcode") != "0000":
        # 【R97續16新增，診斷】原本這裡靜默return，查不出「這次到底是
        # 沒查到資料還是被限流」。TWSE MIS已知有「5秒內最多3次請求，
        # 超過暫時鎖IP」的限制——rtcode不是"0000"時印出實際值，被鎖時
        # 通常會是別的rtcode或rtmessage帶錯誤訊息，方便事後從log判斷。
        print(f"[即時報價-診斷] rtcode非0000（可能被TWSE MIS限流/鎖IP）："
              f"rtcode={data.get('rtcode')!r}, rtmessage={data.get('rtmessage')!r}，"
              f"這批{len(chunk)}組全部視為missing。")
        diag['rtcode_ok'] = False
        diag['rtcode'] = data.get('rtcode')
        diag['rtmessage'] = data.get('rtmessage')
        return results, missing_pairs, diag
    _returned_syms = set()
    for item in data.get("msgArray", []):
        sym = str(item.get("c", "")).strip()
        if not sym:
            continue
        _returned_syms.add(sym)
        # 【R62修復】原本z(最近成交)查不到時會依序退回o(開盤)/y(昨收)
        # 冒充即時價顯示——查無成交價寧可誠實顯示「—」，不假裝有資料。
        _z = item.get("z", "-")
        try:
            _price = float(_z) if _z and _z != "-" else None
        except (ValueError, TypeError):
            _price = None
        if _price is None:
            # 【R96新增，診斷用】原本直接continue、沒留線索。加這行
            # 診斷log，方便分辨是真的沒新成交、還是exchange判斷錯誤。
            # 【R98續74修正，總指揮官反映這類log容易被誤判成大量錯誤】
            # 這其實是正常的分類過程(TWSE MIS這批沒有最新成交價)，緊接著
            # 通常會由Shioaji備援補上——加一句提示文字，讓使用者一看就懂
            # 這是正常流程的中間紀錄，不是失敗，減少誤解。
            print(f"[即時報價-診斷] {sym}：z欄位原始值={item.get('z')!r}，"
                  f"無法轉成價格，這次跳過（正常現象，通常會由永豐金Shioaji備援補上，"
                  f"其餘欄位可能仍有效）。")
            # 【R98新增】API確實有回應這一檔（能進到這個for迴圈代表item存在），
            # 只是z是'-'——這才是真正的「今天還沒成交」，跟rtcode層級的
            # 整批限流失敗要分開記錄，呼叫端才能對症下藥。
            diag['no_trade_syms'].append(sym)
            continue
        try:
            prev_close = float(item.get("y", "-")) if item.get("y", "-") != "-" else None
        except (ValueError, TypeError):
            prev_close = None
        change_pt = round(_price - prev_close, 2) if prev_close else None
        change_pct = round((change_pt / prev_close) * 100, 2) if (change_pt is not None and prev_close) else None
        results[sym] = {
            "price": _price, "prev_close": prev_close,
            "change_pt": change_pt, "change_pct": change_pct,
            "high": _safe_mis_float(item.get("h")), "low": _safe_mis_float(item.get("l")),
            "open": _safe_mis_float(item.get("o")),
            "volume_cum": _safe_mis_float(item.get("v")),
            "time": item.get("t", ""), "date": item.get("d", ""),
            # 【R98續2新增，總指揮官反映：Telegram通知只顯示代號沒有股名】
            # TWSE MIS原始回應本來就有股票簡稱欄位(n)，這裡補上，一次修復
            # 在資料源頭，所有下游呼叫端(路線2清單/早盤衝高出場/smart
            # money掃描等Telegram通知)都能直接受益，不用各自另外查股名。
            "name": item.get("n", "") or item.get("nf", ""),
            # 【R96新增，Step 5五檔】mis.twse.com.tw本來就有回傳五檔
            # 委買/委賣資料，b/a是價格字串(底線分隔)，g/f是對應張數。
            "bids": _parse_mis_book(item.get("b"), item.get("g")),
            "asks": _parse_mis_book(item.get("a"), item.get("f")),
            "ok": True,
        }
    # 【R96新增，診斷用】區分「有回應但z是空的」跟「這個組合根本沒被
    # 端點回應」（後者通常是tse/otc判斷錯誤），方便定位查不到的原因。
    _requested_syms = {sym for sym, _ex in chunk}
    _missing = _requested_syms - _returned_syms
    if _missing:
        print(f"[即時報價-診斷] 這批查詢完全沒有回應（可能是tse/otc"
              f"判斷錯誤，或該代號當下沒有掛在這個組合下）：{sorted(_missing)}")
        for _sym, _ex in chunk:
            if _sym in _missing:
                missing_pairs.append((_sym, _ex))
    return results, missing_pairs, diag


def _fetch_twse_mis_chunk_with_split(chunk, min_size=25):
    """
    【R97新增，總指揮官要求：502這種整批失敗要有備案，不能只靠單一端點
    硬扛】對一個chunk嘗試直接抓，失敗就對半拆成兩份各自遞迴重試——
    如果失敗只是「這個時間點端點對這麼大量的請求不穩」，縮小請求量
    仍有機會部分成功，不用整批全部放棄。拆到min_size(預設25組)以下
    就不再拆，直接放棄那一小段（避免過度拆分導致請求次數暴增，25組
    大約還能接受）。

    回傳 results_dict（拆到底還是失敗的部分，那些symbol不會出現在
    結果裡，呼叫端會自然把它們當成「這次沒抓到」處理，不會假裝有資料）。
    """
    try:
        results, _missing, _diag = _fetch_and_parse_mis_chunk(chunk)
        return results
    except Exception as e:
        if len(chunk) <= min_size:
            print(f"[即時報價] 拆到{len(chunk)}組仍失敗，這一小段放棄："
                  f"{[s for s, _ex in chunk]}，錯誤：{e}")
            return {}
        mid = len(chunk) // 2
        left_results = _fetch_twse_mis_chunk_with_split(chunk[:mid], min_size=min_size)
        right_results = _fetch_twse_mis_chunk_with_split(chunk[mid:], min_size=min_size)
        return {**left_results, **right_results}


# 【2026-10-12 死規則5／6】mis.twse.com.tw 以瀏覽器實際打開（TinyFish 渲染）查證：頁尾「使用條款」連到
# https://www.twse.com.tw/zh/terms/use.html，第6條：「非依臺灣證券交易所同意之方式或經臺灣證券交易所同意者，
# 禁止透過包括但不限於自動化裝置、指令碼、自動程式…等方式下載本網站之軟體或資料。」MIS 也不在 OpenAPI／政府資料開放平臺。
# → 停用程式自動存取；即時報價改由永豐金 Shioaji（券商 API，依帳戶契約授權，只查詢不下單）提供，含加權指數 t00。
# 若日後取得證交所同意或簽約資訊廠商，才可改回 True。
MIS_ALLOWED = False


def fetch_twse_mis_batch(symbol_ex_pairs, return_diagnostics=False):
    """
    用證交所「基本市況報導」即時報價端點抓真正的盤中即時價，解決round31-37
    一路在追的問題本質：FinMind/yfinance/證交所MI_INDEX全部都是「收盤後才
    更新」的資料源，換幾次都不會有真正即時性。這個端點不一樣——盤中約每5秒
    更新一次，是台股開發圈長年在用、多個獨立來源交叉驗證過的路徑。

    【重要】這不是證交所正式公開文件的API，是社群長期反查瀏覽器網路請求
    整理出來的（雖然穩定使用多年）。代表證交所理論上可以不預警就改版，
    這是換取真正即時性必須接受的取捨。

    symbol_ex_pairs: [(股票代號, 'tse'或'otc'), ...]。加權指數用[('t00','tse')]。
    回傳 {symbol: {price, prev_close, change_pt, change_pct, high, low, open,
                   time, date, name, ok}}，查不到的股票不會出現在結果裡。
    【R98續2新增】name是股票簡稱，查不到時為空字串（不是所有ex_ch組合
    TWSE MIS都會回傳n欄位，尤其指數t00通常沒有，呼叫端需要對空字串
    做降級處理，不能假設一定有值）。

    【R98新增，總指揮官要求：分清楚「TWSE限流」跟「這檔今天真的還沒成交」】
    return_diagnostics=True時，回傳改成(results, diag)這個tuple——這是
    刻意用參數控制、預設False，既有9個呼叫點完全不用改，向下相容。
    diag = {'rate_limited': bool（任一批次rtcode非0000）,
            'rtcode_samples': [(rtcode, rtmessage), ...]（最多留3筆樣本）,
            'no_trade_syms': [...]（API有回應但z='-'，真的今天還沒成交）,
            'truly_missing_syms': [...]（拆批/反向交易所重試後仍完全查
                                          不到的，可能是tse/otc還是猜錯，
                                          或該代號當下真的沒有效交易）}
    """
    if not symbol_ex_pairs:
        return ({}, {'rate_limited': False, 'rtcode_samples': [], 'no_trade_syms': [], 'truly_missing_syms': []}) if return_diagnostics else {}
    if not MIS_ALLOWED:
        # 【2026-10-12 死規則5】條款禁止自動化下載 → 不發任何請求；全部視為「MIS 沒查到」，交給呼叫端的永豐金備援。
        _all = sorted({p[0] for p in symbol_ex_pairs})
        return ({}, {'rate_limited': False, 'rtcode_samples': [], 'no_trade_syms': [],
                     'truly_missing_syms': _all, 'mis_disabled_terms': True}) if return_diagnostics else {}
    results = {}
    _all_missing_pairs = []   # 【R96新增】累積所有批次裡完全沒回應的(sym, ex)，供結束後用反向交易所重試
    _diag = {'rate_limited': False, 'rtcode_samples': [], 'no_trade_syms': []}
    BATCH = 100
    for i in range(0, len(symbol_ex_pairs), BATCH):
        chunk = symbol_ex_pairs[i:i + BATCH]
        try:
            _chunk_results, _chunk_missing, _chunk_diag = _fetch_and_parse_mis_chunk(chunk)
            results.update(_chunk_results)
            _all_missing_pairs.extend(_chunk_missing)
            _diag['no_trade_syms'].extend(_chunk_diag.get('no_trade_syms') or [])
            if not _chunk_diag.get('rtcode_ok', True):
                _diag['rate_limited'] = True
                if len(_diag['rtcode_samples']) < 3:
                    _diag['rtcode_samples'].append((_chunk_diag.get('rtcode'), _chunk_diag.get('rtmessage')))
        except Exception as e:
            print(f"[即時報價] 批次抓取失敗：{e}——這批{len(chunk)}組，改成拆成小批次重試"
                  f"（總指揮官要求：整批失敗不該直接放棄整批，拆小批次至少搶救部分資料）。")
            # 【R97新增，總指揮官要求：502這種整批失敗要有備案，不能只靠
            # 單一端點硬扛】拆成小批次重試——如果是「這個時間點端點短暫
            # 不穩」，縮小請求量、分開送出，仍有機會部分成功，不用整批
            # 全部放棄。遞迴對半拆，最小拆到25組就不再拆（避免過度拆分
            # 導致請求次數暴增），拆到底仍失敗的部分才真的放棄。
            _sub_results = _fetch_twse_mis_chunk_with_split(chunk, min_size=25)
            results.update(_sub_results)
            continue

    # 【R96新增，總指揮官反映特定股票長期即時報價空白】完全沒回應的代號，
    # 很可能是tse/otc交易所判斷錯誤——這裡不用等外部呼叫端下次重新猜，
    # 直接在這裡用「相反的交易所」重試一次，一次到位解決持續性的判斷
    # 錯誤，不會因為連續猜錯而讓某檔股票長期顯示空白。只在真的有缺漏
    # 時才多打這次請求，正常情況（大多數代號都有回應）完全不受影響。
    if _all_missing_pairs:
        _retry_pairs = [(sym, "otc" if ex == "tse" else "tse") for sym, ex in _all_missing_pairs]
        print(f"[即時報價-診斷] 對{len(_retry_pairs)}檔完全沒回應的代號，"
              f"用相反的交易所重試一次：{_retry_pairs}")
        try:
            _retry_ex_ch = "|".join(f"{ex}_{sym}.tw" for sym, ex in _retry_pairs)
            _retry_resp = _SESSION.get("https://mis.twse.com.tw/stock/api/getStockInfo.jsp",
                                       params={"ex_ch": _retry_ex_ch, "json": "1", "delay": "0"}, timeout=6)
            _retry_data = _retry_resp.json()
            if _retry_data.get("rtcode") == "0000":
                _retry_recovered = []
                for item in _retry_data.get("msgArray", []):
                    sym = str(item.get("c", "")).strip()
                    if not sym or sym in results:
                        continue
                    _z = item.get("z", "-")
                    try:
                        _price = float(_z) if _z and _z != "-" else None
                    except (ValueError, TypeError):
                        _price = None
                    if _price is None:
                        continue
                    try:
                        prev_close = float(item.get("y", "-")) if item.get("y", "-") != "-" else None
                    except (ValueError, TypeError):
                        prev_close = None
                    change_pt = round(_price - prev_close, 2) if prev_close else None
                    change_pct = round((change_pt / prev_close) * 100, 2) if (change_pt is not None and prev_close) else None
                    results[sym] = {
                        "price": _price, "prev_close": prev_close,
                        "change_pt": change_pt, "change_pct": change_pct,
                        "high": _safe_mis_float(item.get("h")), "low": _safe_mis_float(item.get("l")),
                        "open": _safe_mis_float(item.get("o")),
                        "volume_cum": _safe_mis_float(item.get("v")),
                        "time": item.get("t", ""), "date": item.get("d", ""),
                        # 【R98續2新增】跟主路徑同步補上股名，兩處必須一致。
                        "name": item.get("n", "") or item.get("nf", ""),
                        "bids": _parse_mis_book(item.get("b"), item.get("g")),
                        "asks": _parse_mis_book(item.get("a"), item.get("f")),
                        "ok": True,
                    }
                    _retry_recovered.append(sym)
                if _retry_recovered:
                    print(f"[即時報價-診斷] 相反交易所重試後恢復{len(_retry_recovered)}檔："
                          f"{_retry_recovered}——這證實原本的tse/otc判斷確實錯了。")
                    _diag['no_trade_syms'] = [s for s in _diag['no_trade_syms'] if s not in _retry_recovered]
        except Exception as e:
            print(f"[即時報價-診斷] 相反交易所重試本身失敗：{e}")
    if not return_diagnostics:
        return results
    # 【R98新增】拆批/反向交易所重試後仍然完全沒進results、也不在no_trade_syms
    # 裡的，才是真正「查不到」（可能是tse/otc還是猜錯，或該時間點該代號完全
    # 沒被端點回應）——這裡最後統一算一次，避免跟no_trade_syms重複列。
    _diag['truly_missing_syms'] = sorted({sym for sym, _ex in _all_missing_pairs
                                          if sym not in results and sym not in _diag['no_trade_syms']})
    return results, _diag


def is_twse_trading_session_now():
    """
    【R98續117新增，總指揮官反映盤後登入/查戰卡耗時60秒起跳，查證後發現
    根因：盤後TWSE MIS對每一檔都回傳'-'(沒有成交價)，觸發mass_no_trade
    判斷，掉進永豐金Shioaji備援——這條路徑要為每一檔逐一建立訂閱連線，
    在盤中幾乎不會被觸發(TWSE MIS盤中直接秒回)，但收盤後全部標的一起
    掉進來，就會被N檔的訂閱建立時間拖慢。

    這裡加一個「現在是不是TWSE正常交易時段」的簡單時間閘門，只用weekday
    +時間判斷，刻意不查交易日曆(fetch_trading_calendar()要打FinMind，
    这個函式會被每次即時報價呼叫用到，不該為了判斷時段本身又增加一次
    網路成本)。國定假日這個判斷會誤判成「應該開盤」，那天就會退回目前
    既有行為(還是會嘗試Shioaji備援)，不是新問題、只是這個優化在假日
    不生效，安全的降級，不影響正確性。

    回傳True代表現在時間落在09:00~13:30(含一點緩衝)，False代表明顯
    收盤中，這種情況下Shioaji備援大機率也是查不到最新成交價(因為市場
    真的沒在動)，硬要查只是白費時間，不如讓既有的_last_cache/
    live_quote_cache機制去顯示「收盤價，非即時」，跟現在看到的其實是
    同一組數字，只是不用多等N檔的Shioaji訂閱建立時間。
    """
    _now = datetime.now(TAIPEI_TZ)
    if _now.weekday() >= 5:   # 週六日
        return False
    _hm = (_now.hour, _now.minute)
    return (8, 55) <= _hm <= (13, 35)


# 【R98續R7新增，總指揮官指示：MIS斷路器】模組級狀態，見下方
# fetch_live_quotes_resilient內的完整說明。_MIS_CIRCUIT_BREAKER_ENABLED
# 是「呼叫端沒有明確指定時」的預設值——warroom_core.py沒有Supabase連線
# 能力，這裡只能是常數；有連線能力的呼叫端(dashangdao_helpers.py／
# dashangdao.py)應該讀system_config.mis_circuit_breaker_enabled後透過
# 下面新增的circuit_breaker_enabled參數明確傳入，才能做到免redeploy
# 就能開關。
_MIS_CIRCUIT_BREAKER_ENABLED = True
_MIS_CIRCUIT = {'consecutive_low': 0, 'open_until': 0}


def fetch_live_quotes_resilient(pairs, shioaji_api_key='', shioaji_secret_key='',
                                circuit_breaker_enabled=None):
    """
    【R98續32新增，總指揮官指示P0主線開始動工：compute_full_signal_for
    徹底升級成TWSE MIS優先】把R98續25(重試機制)+R98續29(永豐金備援)
    這套已經在網頁端(dashangdao.py的_get_live_quotes_cached)實測有效
    的「TWSE MIS+重試+永豐金備援」邏輯抽成共用函式，網頁端跟排程端的
    P0升級都用這支，不要兩邊各自維護一份同樣的重試/備援邏輯(這正是
    NVIDIA推演邏輯當初「兩邊各自寫一份」踩過的同一類問題)。

    pairs: [(symbol, exchange), ...]，exchange是'tse'或'otc'。
    shioaji_api_key/shioaji_secret_key: 選填，沒給時就是「只有TWSE MIS
    +重試，沒有永豐金這層備援」，呼叫端各自決定要不要傳(網頁端讀
    st.secrets、排程端讀os.environ，來源不一樣，由呼叫端各自準備好
    再傳進來，這支函式不管secrets從哪裡來)。

    circuit_breaker_enabled: 【R98續R7新增】True/False/None三態。None
    (預設)代表呼叫端沒有意見，退回模組常數_MIS_CIRCUIT_BREAKER_ENABLED；
    明確傳True/False則完全依呼叫端指定。有Supabase連線的呼叫端應該讀
    system_config.mis_circuit_breaker_enabled後傳入，才能做到免redeploy
    切換。有個重要例外：查大盤指數(t00)的呼叫點必須明確傳False強制
    排除——Shioaji本身查不到大盤指數，若被斷路器誤判跳過MIS，大盤指數
    會完全查不到任何資料，這不是「省時間」而是「查不到」。

    回傳 (live_dict, diag_dict)，格式跟fetch_twse_mis_batch(pairs,
    return_diagnostics=True)一致，只是已經套用過重試+永豐金備援的
    最終結果，另外多了diag['retry_count']/diag['mass_no_trade']/
    diag['no_trade_ratio']三個欄位供呼叫端記錄。
    """
    # 【R98續R7新增，總指揮官指示：MIS斷路器，數據已累積4個交易日確認前提】
    # 查production的perf_log實測：盤中時段(MIS真正該發揮作用的時段)MIS
    # 成功率只有7.5%(27/358，跨4個交易日、26筆樣本，非單一偶發)，甚至
    # 觀察到連續多筆mis=0/12卻hits=12/12——代表MIS掛零時Shioaji備援已經
    # 默默扛下全部流量，使用者完全無感，MIS的嘗試+失敗+逾時純粹是浪費
    # 時間。加斷路器：連續3個批次成功率都低於20%(略高於實測7.5%均值，
    # 留緩衝避免正常波動被誤判)，就開啟10分鐘冷卻、這段期間直接跳過MIS
    # 批次呼叫、讓Shioaji備援直接頂上；冷卻到期後重新嘗試(探針)，若MIS
    # 真的恢復就自動關閉斷路器。
    # 整段try/except，斷路器本身任何問題都不能阻斷MIS的正常呼叫路徑。
    _circuit_enabled = circuit_breaker_enabled if circuit_breaker_enabled is not None \
        else _MIS_CIRCUIT_BREAKER_ENABLED
    _mis_circuit_open = False
    try:
        if _circuit_enabled:
            _now_ts = time.time()
            if _now_ts < _MIS_CIRCUIT['open_until']:
                _mis_circuit_open = True
    except Exception:
        _mis_circuit_open = False

    if not MIS_ALLOWED:
        _mis_circuit_open = True   # 【2026-10-12】條款停用 MIS：直接走下面「全部視為 MIS 沒查到 → 永豐金」路徑
    if _mis_circuit_open:
        # 【R99修復，用production資料查證的重大缺口】斷路器開啟的設計意圖是
        # 「跳過MIS、讓Shioaji直接頂上」，但原本這裡把truly_missing_syms
        # 設成空清單——下面的_missing_syms因此是空集合、_no_trade_ratio=0、
        # _mass_no_trade=False，Shioaji備援整段被跳過，整個函式回傳{}長達
        # 10分鐘。結果就是斷路器一開，盤中每30秒的輪詢全部空手而回，5分K
        # 出現大面積空洞（intraday_5min_bars每檔每天只有3~6根而不是應有的
        # 十幾根），三關第一關因此78%~92%都落在「多空不明」。
        # 修法：斷路器開啟時，把所有被查詢的代號都視為「MIS沒查到」，
        # 讓下面既有的Shioaji備援路徑照常啟動（盤後仍受交易時段閘門保護）。
        _all_syms_for_open_circuit = sorted({p[0] for p in pairs})
        _live, _diag = {}, {'rate_limited': False, 'rtcode_samples': [], 'no_trade_syms': [],
                            'truly_missing_syms': _all_syms_for_open_circuit,
                            'mis_circuit_open': True}
    else:
        _live, _diag = fetch_twse_mis_batch(list(pairs), return_diagnostics=True)
    # 【R98續R6新增，總指揮官指示：埋點顆粒不足，找出最佳解決方式】
    # 在任何Shioaji備援介入、覆寫_live之前，先記下「純MIS」自己的成功數
    # /嘗試數——這是判斷「MIS斷路器」前提(MIS是否真的長期低成功率)所需
    # 的關鍵數據，之前attach_live_quotes那層log_perf只記得到「整體管線」
    # 的hits(MIS+Shioaji+快取全部混在一起)，沒辦法回答「MIS自己」的成功
    # 率多少。這裡用現成的_unique_symbols(下面R98續62已經算過，往前提到
    # 這裡先算一次)當分母、_live在此刻(尚未被Shioaji寫入前)的key數當分子。
    _unique_symbols_for_mis = {p[0] for p in pairs}
    _diag['mis_success_count'] = len({s for s in _live if s in _unique_symbols_for_mis})
    _diag['mis_attempted_count'] = len(_unique_symbols_for_mis)
    # 斷路器狀態更新：這批(非斷路器跳過的正常呼叫)成功率若過低，累計失敗
    # 次數；達門檻就開啟冷卻。任一環節出錯都不影響本次已經拿到的_live結果。
    try:
        if _circuit_enabled and not _mis_circuit_open and _diag['mis_attempted_count'] > 0:
            _batch_rate = _diag['mis_success_count'] / _diag['mis_attempted_count']
            if _batch_rate < 0.20:
                _MIS_CIRCUIT['consecutive_low'] += 1
                if _MIS_CIRCUIT['consecutive_low'] >= 3:
                    _MIS_CIRCUIT['open_until'] = time.time() + 600  # 冷卻10分鐘
                    _MIS_CIRCUIT['consecutive_low'] = 0
                    print(f"[MIS斷路器] 連續3批次成功率<20%，開啟10分鐘冷卻，改用Shioaji直接頂上。")
            else:
                _MIS_CIRCUIT['consecutive_low'] = 0
    except Exception as _mc_e:
        print(f"[MIS斷路器] 狀態更新失敗(不影響本次報價)：{type(_mc_e).__name__}: {_mc_e}")
    # 【R98續60修復no_trade vs truly_missing分類遺漏】把兩種「查不到」的
    # 原因合併計算，不管是no_trade還是truly_missing，只要查不到就要有
    # 機會觸發備援。
    #
    # 【R98續62再修復，真正的核心根因】用真實高流動性股票端到端測試，
    # 發現即使4檔全部(100%)都在no_trade_syms裡，no_trade_ratio卻只算出
    # 0.5，卡在_mass_no_trade的判斷邊界上，永遠不會超過。追查發現：
    # no_trade_syms/truly_missing_syms是按「symbol層級」去重判斷的(查
    # tse跟otc兩次，只要其中一次抓到就不算missing)，但這裡的分母用了
    # len(pairs)——pairs是[(symbol,'tse'), (symbol,'otc'), ...]這種
    # symbol×交易所的組合，數量是不重複symbol數的2倍！這代表無論實際
    # 查不到的比例多高，算出來的ratio上限永遠是0.5，_mass_no_trade這個
    # 判斷式(>0.5)在數學上根本不可能被觸發——這才是「就算修了truly_
    # missing分類、備援機制依然完全沒被觸發」的真正原因。改用pairs裡
    # 不重複的symbol數量當分母，跟分子(no_trade_syms/truly_missing_
    # syms本身就是symbol層級)的計算基礎保持一致。
    _unique_symbols = {p[0] for p in pairs}
    _missing_syms = set(_diag.get('no_trade_syms') or []) | set(_diag.get('truly_missing_syms') or [])
    _no_trade_ratio = (len(_missing_syms) / len(_unique_symbols) if _unique_symbols else 0)
    _mass_no_trade = _no_trade_ratio > 0.5
    _retry_count = 0
    # 【R98續117新增，總指揮官反映盤後登入/查戰卡耗時60秒起跳】收盤後
    # mass_no_trade幾乎必定成立(全市場都沒有即時成交)，這是預期中的
    # 正常現象，不是異常，不該觸發下面「大量同時查不到→啟動Shioaji備援」
    # 這套原本是設計給「盤中異常」用的救援機制——盤中TWSE MIS大量查不到
    # 才代表真的有問題(限流/端點異常)，那時候Shioaji備援才有意義；盤後
    # 觸發Shioaji備援，查到的也只會是同樣的收盤價，卻要為每一檔重新建立
    # 訂閱連線，白白拖慢速度。這裡加個時間閘門：明顯不在交易時段時，
    # 跳過Shioaji備援+TWSE MIS重試，直接把「查不到」的結果原樣回傳——
    # 呼叫端(attach_live_quotes)本來就有_last_cache/live_quote_cache
    # 這層既有的「查不到就沿用最後一筆已知價格」機制接住，畫面上看到的
    # 收盤價數字跟走Shioaji備援拿到的其實是同一組數字，只是不用多等。
    if _mass_no_trade and not is_twse_trading_session_now():
        _diag['skipped_fallback_market_closed'] = True
        _mass_no_trade = False   # 讓下面的if區塊不觸發，直接跳到收尾
    if _mass_no_trade and len(pairs) > 0:
        _still_missing = [p for p in pairs if p[0] in _missing_syms]

        # 【R98續68優化，總指揮官指示「儘量以Shioaji為主，因為目前
        # 最快」】原本順序是「TWSE MIS重試2次(each 1.5秒延遲)，還缺
        # 才查Shioaji」——但TWSE MIS過去7天0%成功率，繼續花3秒重試
        # 兩次明知大概率會繼續失敗的來源，是修復正確性後帶來的合理但
        # 可優化的效能代價(總指揮官反映速覽從10秒變40幾秒)。改成
        # Shioaji優先直接查(不用等待sleep，通常比TWSE MIS重試更快
        # 更可靠)，TWSE MIS重試降為最後的補漏手段(且只重試1次，不是
        # 2次)，只有在Shioaji沒有設定金鑰、或Shioaji也查不到時才會
        # 用到。
        if shioaji_api_key and shioaji_secret_key and _still_missing:
            try:
                _sj_symbols = list({p[0] for p in _still_missing})
                _sj_results = fetch_shioaji_snapshot(_sj_symbols, shioaji_api_key, shioaji_secret_key)
                for _sym, _sj_data in _sj_results.items():
                    _live[_sym] = {
                        'price': _sj_data['price'], 'prev_close': None, 'change_pt': _sj_data.get('change_pt'),
                        'change_pct': _sj_data['change_pct'],
                        'high': _sj_data.get('high'), 'low': _sj_data.get('low'),
                        'open': _sj_data.get('open'), 'time': _sj_data['time'],
                        'date': datetime.now(TAIPEI_TZ).strftime('%Y%m%d'),
                        'name': '', 'ok': True, 'source': 'shioaji',
                        # 【R99修復，三關第一關78%~92%「多空不明」的真正根因之一】
                        # 備援字典原本完全沒有volume_cum，5分K的volume永遠是null，
                        # 第一關的量價判斷拿不到量比，strong_bull/weak_bull/
                        # strong_bear三個狀態在數學上不可能出現（見
                        # evaluate_930_gate1：量比為None時vol_strong/vol_ok皆為False）。
                        # Shioaji snapshot.total_volume 的單位是「張」，跟TWSE MIS
                        # 的v欄位(累積成交量，張)同單位，可以直接併用。
                        'volume_cum': _sj_data.get('volume'),
                        'bids': _sj_data.get('bids') or [], 'asks': _sj_data.get('asks') or [],
                    }
                if _sj_results:
                    print(f"[即時報價-永豐金優先] TWSE MIS查不到的{len(_sj_symbols)}檔裡，"
                          f"永豐金補到{len(_sj_results)}檔。")
                _still_missing = [p for p in _still_missing if p[0] not in _sj_results]
            except Exception as _sj_e:
                print(f"[即時報價-永豐金優先] 呼叫失敗(不影響TWSE MIS已取得的結果)："
                      f"{type(_sj_e).__name__}: {_sj_e}")

        # TWSE MIS重試降為最後補漏手段：只重試1次(原本2次)，Shioaji
        # 已經處理過大部分缺失的情況下，這裡通常只剩下Shioaji也查不到
        # 的極少數個股(例如興櫃股票Shioaji不一定有)。
        if _still_missing and MIS_ALLOWED:
            time.sleep(1.0)
            _retry_count += 1
            _retry_live, _retry_diag = fetch_twse_mis_batch(_still_missing, return_diagnostics=True)
            _live.update(_retry_live)
            _retry_missing = set(_retry_diag.get('no_trade_syms') or []) | set(_retry_diag.get('truly_missing_syms') or [])
            _still_missing = [p for p in _still_missing if p[0] in _retry_missing]

        _diag['no_trade_syms'] = [p[0] for p in _still_missing]
        # 【R98續62同步修正】跟上面同一個分母錯誤，這裡也要用不重複
        # symbol數量重算，不能繼續用len(pairs)/len(_still_missing)這種
        # 「symbol×交易所」重複計數的分母。
        _no_trade_ratio = len({p[0] for p in _still_missing}) / len(_unique_symbols)
        _mass_no_trade = _no_trade_ratio > 0.5

    _diag['retry_count'] = _retry_count
    _diag['mass_no_trade'] = _mass_no_trade
    _diag['no_trade_ratio'] = _no_trade_ratio
    return _live, _diag


def is_twse_market_hours(now=None):
    """
    【R98續32新增】判斷「現在這個時間點」是不是台股盤中——週一到週五
    09:00~13:30(台北時間)。P0升級要用這個來決定：現在該不該花時間去
    嘗試抓即時報價(盤中才有意義，收盤後TWSE MIS/永豐金查到的都只是
    「最後一筆收盤價」，跟直接用歷史資料的最後一筆是同一個數字，多此
    一舉還多花時間)。

    now: 可選，方便單元測試時傳入固定時間；不傳就用現在的台北時間。
    """
    if now is None:
        now = datetime.now(TAIPEI_TZ)
    if now.weekday() >= 5:   # 5=Saturday, 6=Sunday
        return False
    _open = now.replace(hour=9, minute=0, second=0, microsecond=0)
    _close = now.replace(hour=13, minute=30, second=0, microsecond=0)
    return _open <= now <= _close


def classify_trade_side(price, bids, asks):
    """
    【R96新增，累積清單「內外盤成交比率」】Tick rule分類——這筆成交價
    (price)相對當下五檔的位置，判斷是主動買(外盤)還是主動賣(內盤)：
      price >= 最佳委賣價(asks[0][0]) → 'outer'（外盤：買方主動貼著賣價
      成交，願意付更高價格買，代表買盤積極）
      price <= 最佳委買價(bids[0][0]) → 'inner'（內盤：賣方主動貼著買價
      成交，願意賠本賣出，代表賣壓積極）
      介於買賣價之間（少見，通常是跳動點成交或流動性極佳時的價格改善）
      → 'mid'，無法明確歸類，呼叫端通常對半分配

    bids/asks格式跟fetch_twse_mis_batch/_parse_mis_book一致：
    [(price, volume), ...]，bids由高到低、asks由低到高排列，[0]就是
    最佳買賣價。price或bids/asks缺值時回傳None，不假裝能判斷。
    """
    if price is None or not bids or not asks:
        return None
    try:
        best_bid = float(bids[0][0])
        best_ask = float(asks[0][0])
    except (IndexError, TypeError, ValueError):
        return None
    if price >= best_ask:
        return 'outer'
    if price <= best_bid:
        return 'inner'
    return 'mid'


def aggregate_intraday_snapshots_to_bars(snapshots, bar_minutes=5):
    """
    【R95續28新增】自建5分K的核心聚合邏輯——把一串「輪詢即時報價得到的原始
    快照」，組裝成5分鐘OHLCV K棒。故意抽成獨立、不碰網路/Supabase的純函式，
    這樣可以完全不用真的在盤中執行就先測試邏輯對不對（用假的快照資料）。

    snapshots: list of dict，每筆至少要有：
      - symbol: 股票代號
      - poll_time: 'HH:MM:SS' 格式的輪詢時間（本地/台灣時間）
      - price: 那一刻的成交價（可能是None，代表那次輪詢剛好沒抓到）
      - volume_cum: 當天累計到那一刻的成交量（股），也可能是None

    【R96新增，累積清單「內外盤成交比率」】snapshots額外可以帶bids/asks
    （fetch_twse_mis_batch順手回傳的五檔，跟五檔買盤結構Step5共用同一批
    資料，不多打API）——有帶的話，這裡會用tick rule把「這一段時間的
    成交量」分類成外盤(主動買)/內盤(主動賣)/中間(無法明確歸類，對半分)，
    累加進每根K棒的outer_volume/inner_volume。沒帶bids/asks時，這兩個
    欄位是0，不影響其餘OHLCV計算，向下相容舊的呼叫端。

    回傳 {symbol: [bar_dict, ...]}，每個bar_dict：
      {bar_time, open, high, low, close, volume, sample_count,
       outer_volume, inner_volume}
    bar_time是這根K棒的「起始時間」（HH:MM，分鐘捨去到bar_minutes的整數倍，
    例如09:27捨去成09:25）。

    設計決策：
    - 一根K棒內完全沒有任何有效價格樣本時，直接跳過、不硬湊一根假K棒——
      跟這個專案一路以來「沒有真實資料寧可誠實缺席，不要冒充」的原則一致。
    - volume是「這根K棒結束時的累計量」減「上一根有效K棒結束時的累計量」，
      不是這根K棒內樣本的加總（那樣會重複計算，因為v本身就是累計值）。
    - 內外盤分類改成「逐筆快照」計算delta量，不是整根K棒才算一次——這樣
      同一根K棒內如果先有外盤成交、後有內盤成交，才不會被平均掉、能保留
      盤中真正的買賣力道變化細節。這裡改成單一迴圈依時間順序逐筆處理
      （不再是先分桶、後統一算量），跨K棒邊界的delta量也能正確歸屬到
      正確的那一根K棒。
    - sample_count保留下來當資料品質指標——之後如果某根K棒的sample_count
      異常低（例如輪詢間隔中斷過），使用者/後續分析可以自己決定要不要
      信任那根K棒。
    """
    from collections import defaultdict
    by_symbol = defaultdict(list)
    for s in snapshots:
        by_symbol[s['symbol']].append(s)

    def _bucket_start(t_str):
        parts = t_str.split(':')
        h, m = int(parts[0]), int(parts[1])
        bucket_m = (m // bar_minutes) * bar_minutes
        return f"{h:02d}:{bucket_m:02d}"

    result = {}
    for sym, items in by_symbol.items():
        items = sorted(items, key=lambda x: x['poll_time'])

        # 【R96新增】逐筆依時間順序處理，同時算OHLC樣本跟外盤/內盤delta量，
        # 一次迴圈完成，不用先分桶再回頭算——delta量本來就要跟「前一筆
        # 快照」比較，逐筆處理比先分桶更自然，也才能正確跨越K棒邊界歸屬。
        bar_data = defaultdict(lambda: {'prices': [], 'sample_count': 0,
                                        'outer_volume': 0.0, 'inner_volume': 0.0})
        _prev_cum_vol = None
        _prev_bar_time_for_vol = {}   # bar_time -> 該K棒結束時的累計量（給OHLC的volume用）
        for it in items:
            bt = _bucket_start(it['poll_time'])
            price = it.get('price')
            if price is not None:
                bar_data[bt]['prices'].append(price)
            bar_data[bt]['sample_count'] += 1

            cum_vol = it.get('volume_cum')
            if cum_vol is not None:
                _prev_bar_time_for_vol[bt] = cum_vol
                if _prev_cum_vol is not None:
                    _delta = max(0.0, cum_vol - _prev_cum_vol)
                    if _delta > 0:
                        _side = classify_trade_side(price, it.get('bids'), it.get('asks'))
                        if _side == 'outer':
                            bar_data[bt]['outer_volume'] += _delta
                        elif _side == 'inner':
                            bar_data[bt]['inner_volume'] += _delta
                        elif _side == 'mid':
                            bar_data[bt]['outer_volume'] += _delta / 2
                            bar_data[bt]['inner_volume'] += _delta / 2
                        # _side是None（缺bids/asks）時，這筆delta量不分類，
                        # 不硬塞進外盤或內盤，維持外盤+內盤加總可能小於
                        # 總量的誠實狀態，而不是亂猜一個歸屬。
                _prev_cum_vol = cum_vol

        bars = []
        _prev_vol_for_ohlc = None
        for bar_time in sorted(bar_data.keys()):
            d = bar_data[bar_time]
            if not d['prices']:
                continue
            _last_vol = _prev_bar_time_for_vol.get(bar_time)
            volume = None
            if _last_vol is not None and _prev_vol_for_ohlc is not None:
                volume = max(0, _last_vol - _prev_vol_for_ohlc)
            bars.append({
                'bar_time': bar_time,
                'open': d['prices'][0], 'high': max(d['prices']), 'low': min(d['prices']),
                'close': d['prices'][-1], 'volume': volume, 'sample_count': d['sample_count'],
                'outer_volume': round(d['outer_volume'], 1), 'inner_volume': round(d['inner_volume'], 1),
            })
            if _last_vol is not None:
                _prev_vol_for_ohlc = _last_vol
        result[sym] = bars
    return result


def kbars_to_5min_bars(rows, bar_minutes=5, label="end", complete_before=None, start_from="09:00"):
    """
    【2026-10-05 新增，三關改「快照式」取資料】把永豐金 Shioaji `api.kbars()` 的「當日 1 分K」組成 5 分K，
    輸出格式與 aggregate_intraday_snapshots_to_bars 完全相同（bar_time=起始時間 'HH:MM'），所以三關判斷、
    intraday_5min_bars 寫入、網頁顯示全部不用改。純函式、不碰網路，可離線測試。

    rows：list of dict，鍵 ts / Open / High / Low / Close / Volume（Volume 單位=張）。ts 可為 datetime / pandas.Timestamp /
          'YYYY-MM-DD HH:MM:SS' / 奈秒整數；一律視為「台北當地時間」（Shioaji SDK 把當地時間直接編成 UTC 奈秒，
          pandas.to_datetime 後的 naive 時間就是台北時間，不可再做時區轉換）。
    label：'end'＝ts 是該分鐘「結束」時間（Shioaji：09:00~09:01 這根標 09:01:00）→ 該分鐘起點 = ts − 1 分鐘；'start' 直接用。
    complete_before：'HH:MM'，只輸出「結束時間 <= 此刻」的完整 5 分棒，半成品棒丟掉（不冒充完整K棒）。例如 09:36 執行時
          傳 '09:35'（含 09:30 那根）、10:01 執行時傳 '10:00'（含 09:55 那根）。None＝全部輸出（含半成品，僅測試用）。
    start_from：忽略此時間以前的分K（預設 09:00，排除盤前試撮）。
    內外盤(outer/inner_volume)：1 分K 沒有這項資料，固定 0.0（僅影響網頁的「內外盤」輔助顯示，不影響三關判斷）。
    成交量為 0 或價格缺漏的分K會跳過（不硬湊）。回傳 list of bar dict，依 bar_time 排序。
    """
    def _to_dt(x):
        if isinstance(x, (int, float)) and not isinstance(x, bool):
            return pd.to_datetime(int(x)).to_pydatetime()
        t = pd.to_datetime(x)
        return t.to_pydatetime() if hasattr(t, "to_pydatetime") else t

    def _hm(h, m):
        return f"{h:02d}:{m:02d}"

    items = []
    for r in rows or []:
        try:
            o, h, l, c = float(r["Open"]), float(r["High"]), float(r["Low"]), float(r["Close"])
            v = float(r.get("Volume") or 0)
            t = _to_dt(r["ts"])
        except Exception:
            continue
        if min(o, h, l, c) <= 0 or v <= 0:
            continue
        if label == "end":
            t = t - timedelta(minutes=1)
        items.append((t, o, h, l, c, v))
    items.sort(key=lambda x: x[0])
    buckets = {}
    for t, o, h, l, c, v in items:
        hm = _hm(t.hour, t.minute)
        if start_from and hm < start_from:
            continue
        bs = _hm(t.hour, (t.minute // bar_minutes) * bar_minutes)
        b = buckets.get(bs)
        if b is None:
            buckets[bs] = {"bar_time": bs, "open": o, "high": h, "low": l, "close": c,
                           "volume": v, "sample_count": 1, "outer_volume": 0.0, "inner_volume": 0.0}
        else:
            b["high"] = max(b["high"], h)
            b["low"] = min(b["low"], l)
            b["close"] = c
            b["volume"] += v
            b["sample_count"] += 1
    out = []
    for bs in sorted(buckets):
        if complete_before:
            hh, mm = int(bs[:2]), int(bs[3:5])
            end_total = hh * 60 + mm + bar_minutes
            cb = int(complete_before[:2]) * 60 + int(complete_before[3:5])
            if end_total > cb:
                continue
        b = buckets[bs]
        b["volume"] = round(b["volume"], 1)
        out.append(b)
    return out


def kbars_day_open(rows, start_from="09:00", label="end"):
    """當天第一根有效 1 分K 的開盤價（= 交易所當天開盤價），三關第二關漲幅基準用。沒有資料回 None。"""
    best = None
    for r in rows or []:
        try:
            t = pd.to_datetime(int(r["ts"]) if isinstance(r["ts"], (int, float)) and not isinstance(r["ts"], bool) else r["ts"])
            if label == "end":
                t = t - timedelta(minutes=1)
            o = float(r["Open"])
            v = float(r.get("Volume") or 0)
        except Exception:
            continue
        if o <= 0 or v <= 0 or f"{t.hour:02d}:{t.minute:02d}" < start_from:
            continue
        if best is None or t < best[0]:
            best = (t, o)
    return best[1] if best else None


def open_shioaji_readonly(api_key, secret_key):
    """登入 Shioaji（只查行情，subscribe_trade=False；沒有 CA 憑證、不碰任何下單函式）。成功回傳 api，失敗回傳 None。"""
    try:
        import shioaji as sj
    except ImportError as e:
        print(f"[Shioaji-kbars] shioaji 套件未安裝：{e}")
        return None
    try:
        api = sj.Shioaji(simulation=False)
        api.login(api_key=api_key, secret_key=secret_key, subscribe_trade=False)
        return api
    except Exception as e:
        print(f"[Shioaji-kbars] 登入失敗：{type(e).__name__}: {str(e)[:120]}")
        return None


def fetch_shioaji_kbars_today(api, symbols, trade_date, pace_sec=0.3, max_symbols=120, timeout=15000):
    """
    用已登入的 api 對每檔查「trade_date 當日」1 分K（api.kbars(contract, start=d, end=d)）。
    【用量守則】官方限制：行情查詢 10 秒最多 50 次，盤中 kbars 一天最多 270 次——這裡每檔 1 次、每次間隔 pace_sec(預設 0.3 秒，
    約 3 次/秒 → 10 秒 30 次)、單次最多 max_symbols(預設 120) 檔，一天跑兩次也遠低於 270。官方文件警告「不要在盤中反覆輪詢」；
    這裡是『一個時點一次性查詢』，不是輪詢。
    回傳 ({symbol: [ {ts,Open,High,Low,Close,Volume}, ... ]}, diag)；查不到的檔不出現、不編造。不拋例外。
    """
    out, diag = {}, {"asked": 0, "got": 0, "no_contract": [], "errors": [], "truncated": 0}
    syms = list(symbols)
    if len(syms) > max_symbols:
        diag["truncated"] = len(syms) - max_symbols
        syms = syms[:max_symbols]
    for sym in syms:
        diag["asked"] += 1
        try:
            c = api.Contracts.Stocks[sym]
        except Exception:
            c = None
        if c is None:
            diag["no_contract"].append(sym)
            continue
        try:
            kb = api.kbars(c, start=trade_date, end=trade_date, timeout=timeout)
            ts, op, hi, lo, cl, vo = (list(getattr(kb, k, []) or []) for k in ("ts", "Open", "High", "Low", "Close", "Volume"))
            rows = [{"ts": ts[i], "Open": op[i], "High": hi[i], "Low": lo[i], "Close": cl[i], "Volume": vo[i]}
                    for i in range(min(len(ts), len(op), len(hi), len(lo), len(cl), len(vo)))]
            if rows:
                out[sym] = rows
                diag["got"] += 1
        except Exception as e:
            diag["errors"].append(f"{sym}:{type(e).__name__}")
        time.sleep(pace_sec)
    return out, diag


def validate_intraday_bars_vs_daily(bars, daily_open, daily_high, daily_low, tolerance_pct=1.0):
    """
    【R95續29新增】自建5分K的回溯驗證——總指揮官提出：與其只能被動等資料
    慢慢累積、日後才發現組裝邏輯有問題，不如拿已經很可靠的日K資料（開盤價/
    當日最高/最低）當基準交叉比對，及早抓出系統性錯誤（例如交易所tse/otc
    判斷錯、抓錯股票、單位換算錯這類會讓整批資料都不對勁的問題）。

    純函式，不碰網路/Supabase，方便獨立測試——呼叫端(排程/網頁版之後想用
    都可以)自己準備好bars(aggregate_intraday_snapshots_to_bars的輸出格式)
    跟當天的日K資料，這裡只負責比對邏輯。

    檢查兩件事：
    1. 09:25那根K棒的開盤價，應該要跟當天真正的開盤價很接近（照理說9:25
       已經是開盤後第一分鐘，價格不會跟開盤價差太多）。
    2. 收集到的所有K棒的最高/最低，理論上不可能超出「當天全天」的最高/
       最低範圍——9:25-9:50只是全天的一部分，全天的高低點涵蓋這段時間的
       高低點是數學上一定成立的關係，如果違反了，代表資料本身有問題
       （抓錯股票、單位算錯之類）。

    tolerance_pct：容許的誤差百分比，預設1%——抓的是「明顯不對勁」，不是
    要求分毫不差（分點資料抓取的時間點跟官方日K收盤定案的時間點本來就
    不會完全一致，允許一點誤差是合理的）。

    回傳 {'ok': bool, 'issues': [str,...]}——ok=True代表沒發現異常，
    issues是空list或問題描述list。呼叫端可以自己決定要印log、發Telegram、
    或存進資料庫當品質紀錄，這裡只負責判斷本身。
    """
    issues = []
    if not bars:
        return {'ok': False, 'issues': ['沒有收集到任何K棒，無法驗證']}
    if daily_open is None or daily_high is None or daily_low is None:
        return {'ok': False, 'issues': ['沒有可用的日K基準資料，無法驗證']}

    _tol = daily_high * (tolerance_pct / 100.0) if daily_high else 0

    _first_bar = sorted(bars, key=lambda b: b['bar_time'])[0]
    if _first_bar.get('open') is not None:
        _open_diff_pct = abs(_first_bar['open'] - daily_open) / daily_open * 100 if daily_open else None
        if _open_diff_pct is not None and _open_diff_pct > tolerance_pct * 3:
            # 開盤第一根K棒的容許誤差稍微放寬(3倍)——9:25已經是開盤後第一
            # 分鐘，可能已經有一些價格變動，不像「當下這一刻」要求那麼嚴格。
            issues.append(f"09:25開盤價({_first_bar['open']})跟官方日K開盤價({daily_open})"
                          f"差距{_open_diff_pct:.1f}%，超出容許範圍，可能抓錯股票或交易所判斷錯")

    _collected_highs = [b['high'] for b in bars if b.get('high') is not None]
    _collected_lows = [b['low'] for b in bars if b.get('low') is not None]
    if _collected_highs and max(_collected_highs) > daily_high + _tol:
        issues.append(f"收集到的最高價({max(_collected_highs)})超過官方日K當天最高價"
                      f"({daily_high})，數學上不該發生，資料本身有問題")
    if _collected_lows and min(_collected_lows) < daily_low - _tol:
        issues.append(f"收集到的最低價({min(_collected_lows)})低於官方日K當天最低價"
                      f"({daily_low})，數學上不該發生，資料本身有問題")

    return {'ok': len(issues) == 0, 'issues': issues}


# ==============================================================================
# 五、千張大戶（TDCC集保股權分散表）共用解析邏輯——R70新增，正確網域是
# opendata.tdcc.com.tw，可排程自動抓取，CSV上傳保留當備援。
# ------------------------------------------------------------------------------
def _parse_holding_level_lower(level):
    """
    解析 FinMind／TDCC 股東持股分級表的級距字串，回傳該級距的「下界股數」。

    實際會遇到的格式（依官方 schema 與 TDCC 公布格式）：
        '1-999'            → 1
        '1000-5000'        → 1000
        '100001-200000'    → 100001
        '1,000,001以上'     → 1000001
        '1000001以上'       → 1000001
    無法解析時回傳 None（由呼叫端 dropna 濾掉），不猜、不填 0，
    避免把無效級距誤當成小額股東拉低大戶比例。
    """
    if level is None:
        return None
    s = str(level).replace(',', '').replace('，', '').strip()
    m = re.search(r'\d+', s)
    if not m:
        return None
    try:
        return float(m.group())
    except (TypeError, ValueError):
        return None


def parse_tdcc_holding_csv(raw_bytes):
    """
    【R69新增，R70搬進共用模組】解析TDCC集保戶股權分散表CSV（全市場，
    每週更新一次）。原始byte內容進來，回傳DataFrame[symbol, level_lower,
    shares]，或None（格式不對、不是這份CSV）。

    【R95修復——重大根因】原本這裡直接把「持股分級」欄位丟給
    _parse_holding_level_lower()解析，該函式是為FinMind的文字級距格式
    （如'1-999'、'1,000,001以上'）設計的。但總指揮官提供的實際
    opendata.tdcc.com.tw即時資料（親自fetch驗證過）證實：TDCC這份CSV的
    「持股分級」欄位根本不是文字級距，是純數字代碼1~17（例如友達那類
    股票的第15碼才是「1,000,001以上」，16是差異調整列，17是合計列）。
    用_parse_holding_level_lower解析「17」這種代碼字串，regex抓到的是
    代碼本身（17），跟千張大戶判斷用的門檻「level_lower>=1,000,000」
    差了五個數量級，導致：
      1) 大戶(千張以上)加總「永遠」是0——這不是2409特有的問題，是這個
         功能自R69/R70建立以來、對「每一檔股票、每一週」都成立的系統性
         bug，總指揮官這次查到2409的0.00%只是第一個被抓到的樣本。
      2) 合計列(代碼17)的股數又被當成一般級距重複加進total，導致總股數
         被算成兩倍（若同時遇到情況1，這個放大誤差不影響大戶比例，但
         會讓散戶比例被拉低）。
    修復：新增TDCC官方17級代碼→實際股數下界的對照表，代碼1~15對應真正
    的股數門檻，代碼16(差異)/17(合計)不是真實級距、直接排除，避免雙重
    計算。下游compute_big_holder_ratios/compute_small_holder_ratios完全
    不用改，因為它們是根據level_lower數值做判斷，這裡把level_lower填對
    之後，下游邏輯自動就對了。
    """
    try:
        text = raw_bytes.decode('utf-8', errors='ignore')
        if '證券代號' not in text[:2000] and '股票代號' not in text[:2000]:
            text = raw_bytes.decode('big5', errors='ignore')  # 保險：不同時期版本編碼可能不同
    except Exception:
        return None
    try:
        # 【R95追加修復】強制用字串讀取證券代號欄位，避免pandas把001xxx這種
        # 帶前導0的代號推斷成int64截斷掉0。
        df = pd.read_csv(io.StringIO(text), dtype=str)
    except Exception:
        return None
    df.columns = [str(c).strip() for c in df.columns]
    _rename = {}
    for c in df.columns:
        if '證券代號' in c or '股票代號' in c:
            _rename[c] = 'symbol'
        elif '持股分級' in c:
            _rename[c] = 'level'
        elif c == '股數' or ('股數' in c and '比例' not in c and '人數' not in c):
            _rename[c] = 'shares'
    df = df.rename(columns=_rename)
    if not {'symbol', 'level', 'shares'}.issubset(df.columns):
        return None
    df['symbol'] = df['symbol'].astype(str).str.strip()
    df['shares'] = pd.to_numeric(df['shares'], errors='coerce')
    # 【R95】TDCC官方17級代碼實際股數下界（代碼1~15），16=差異、17=合計，
    # 兩者都不是真實級距、直接排除，不併入level_lower映射，靠dropna濾掉。
    _tdcc_level_lower = {
        1: 1, 2: 1000, 3: 5001, 4: 10001, 5: 15001, 6: 20001, 7: 30001,
        8: 40001, 9: 50001, 10: 100001, 11: 200001, 12: 400001,
        13: 600001, 14: 800001, 15: 1000001,
    }
    _level_code = pd.to_numeric(df['level'], errors='coerce')
    df['level_lower'] = _level_code.map(_tdcc_level_lower)
    df = df.dropna(subset=['shares', 'level_lower'])
    return df[['symbol', 'level_lower', 'shares']] if not df.empty else None


def compute_big_holder_ratios(df):
    """
    【R69新增，R70搬進共用模組】把parse_tdcc_holding_csv解析出來的全市場
    明細，彙總成每檔股票的千張大戶比例（level_lower>=1,000,000股的加總 /
    該股票總股數×100）。千張＝1000張＝1,000,000股，跟FinMind千張大戶判斷
    用同一個門檻，兩者定義一致。

    回傳 dict {symbol: ratio_pct}。
    """
    out = {}
    for sym, grp in df.groupby('symbol'):
        total = grp['shares'].sum()
        if total <= 0:
            continue
        big = grp.loc[grp['level_lower'] >= 1_000_000, 'shares'].sum()
        out[str(sym)] = round(float(big) / float(total) * 100, 2)
    return out


def compute_small_holder_ratios(df):
    """
    【R90新增】散戶（十張以下）持股比例——總指揮官指出集保戶股權分散表
    同時能判斷「大戶增減」跟「散戶增減」，原本只做了大戶端(千張以上)，
    散戶端一直沒做。這份資料本身就是全級距明細(parse_tdcc_holding_csv
    解析出來的df本來就含所有級距，不是只有千張以上那幾筆)，不用多打
    任何API，跟千張大戶用同一份df算出來的第二個指標。

    十張以下＝持股未達10,000股(level_lower < 10,000)，跟千張大戶的定義
    對稱：千張大戶看「level_lower>=1,000,000」（下界達標），散戶看
    「level_lower<10,000」（下界未達一個交易單位10張）。

    回傳 dict {symbol: ratio_pct}——這個比例通常會占多數（台股散戶結構性
    持有很大比例籌碼是常態），數字本身不是重點，重點是「跟自己歷史比」
    的趨勢方向（用法比照get_big_holder_trend，是不是要新增
    get_small_holder_trend由你決定，這裡先把基礎資料算出來）。
    """
    out = {}
    for sym, grp in df.groupby('symbol'):
        total = grp['shares'].sum()
        if total <= 0:
            continue
        small = grp.loc[grp['level_lower'] < 10_000, 'shares'].sum()
        out[str(sym)] = round(float(small) / float(total) * 100, 2)
    return out


def fetch_tdcc_holding_csv_direct(timeout=30):
    """
    【R70新增】直接向TDCC官方opendata端點要當週集保戶股權分散表——
    這是自動化的核心。網址是opendata.tdcc.com.tw（不是smart.tdcc.com.tw），
    已查證這個網域沒有robots.txt限制，且有社群長期穩定使用同一個URL做
    自動化的先例。

    回傳原始bytes內容，或None（連線失敗）。呼叫端接著用
    parse_tdcc_holding_csv解析。刻意不在這裡重試太多次或用太短的timeout——
    這份CSV涵蓋全市場，檔案不小，給30秒預設值。
    """
    try:
        r = _SESSION.get("https://opendata.tdcc.com.tw/getOD.ashx?id=1-5", timeout=timeout)
        if r.status_code == 200 and r.content:
            return r.content
        print(f"[千張大戶] TDCC回應異常：HTTP {r.status_code}")
        return None
    except Exception as e:
        print(f"[千張大戶] TDCC連線失敗：{e}")
        return None


# ==============================================================================
# 六、券商分點——HiStock免費資料源（R72新增，見開發歷程.md查證過程）
# ------------------------------------------------------------------------------
def parse_histock_branch_html(html_text):
    """
    解析HiStock「券商分點買賣日報」頁面（histock.tw/stock/branch.aspx?no=X）。

    已用真實頁面驗證過表格結構：單一表格，15列x10欄，左半是「賣超排行」
    (券商名稱/買張/賣張/賣超/均價)，右半是「買超排行」(券商名稱.1/買張.1/
    賣張.1/買超.1/均價.1)，左右各15家分點、合計30家（當日買賣超前15大）。

    net_shares直接用來源網站自己算好的「賣超」/「買超」欄位，不自己用
    買張-賣張重算——測試時發現來源網站顯示的淨額偶爾跟買張-賣張手動相減
    差1（應該是原始資料本身的小數捨入），直接沿用來源的數字，避免我們
    自己算出一個跟網站顯示對不上、讓人搞混的版本。

    【R94修復】總指揮官實測發現本地電腦沒裝lxml時，pd.read_html()會拋
    ImportError——這個原本被前面的`except Exception: return None`一起
    吞掉，跟「表格結構真的跟預期不符」看起來一模一樣，都是回傳None、
    健康度檢查都顯示「0家分點」。這導致連續好幾輪都在懷疑IP被擋、網站
    改版，卻沒人想到可能只是**部署環境沒裝這個套件**這麼單純的原因。
    這裡把ImportError單獨接住、往上拋出去，不再跟其他錯誤混在一起，
    讓呼叫端能明確分辨「缺套件」跟「其他問題」，不用再靠診斷腳本一輪
    一輪排查。

    回傳DataFrame[broker_name, buy_shares, sell_shares, net_shares, avg_price]
    （單位：張；avg_price是該券商當日買超/賣超那一側的成交均價，來源網站
    本來就有這欄，R98續50前的舊版解析邏輯漏抓了），或None（表格結構跟
    預期不符、可能是網站改版了）。
    ImportError（缺lxml/html5lib套件）不吞掉，直接往上拋，讓呼叫端能
    明確分辨這跟「網站結構問題」是不同種類的失敗。

    【R98續50新增，總指揮官指示：主力成本校正——A(FinMind Sponsor付費)
    不用、B(Shioaji單一券商API，架構上就看不到其他券商的分點資料)不行，
    C是這裡：這個免費、已經在自動排程每天跑的HiStock頁面，其實本來就有
    「均價」/「均價.1」這兩欄(docstring早就寫了表格結構是「券商名稱/
    買張/賣張/賣超/均價」，只是舊版程式碼選取欄位時漏掉了均價，完全沒
    存下來)。現在補上這兩欄，前五大買超券商的均價(用買張加權平均)就能
    自動算出來，跟系統自己的爆量均價/VWAP20估算值自動比對，不用總指揮官
    手動輸入。】
    """
    try:
        tables = pd.read_html(io.StringIO(html_text))
    except ImportError:
        raise   # 缺套件不是「這次抓不到資料」，是環境設定問題，不能裝作沒事回傳None
    except Exception:
        return None
    if not tables:
        return None
    # 【R95續17修復】原本寫死只看tables[0]，但HiStock頁面可能有其他<table>
    # 導致分點表格不一定是第一個。改成掃描每個表格、挑欄位結構符合的那個。
    _expected = {'券商名稱', '買張', '賣張', '賣超',
                 '券商名稱.1', '買張.1', '賣張.1', '買超'}
    t = None
    for _candidate in tables:
        if _expected.issubset(set(_candidate.columns)):
            t = _candidate
            break
    if t is None:
        return None

    _left_cols = ['券商名稱', '買張', '賣張', '賣超']
    _right_cols = ['券商名稱.1', '買張.1', '賣張.1', '買超']
    _left_out = ['broker_name', 'buy_shares', 'sell_shares', 'net_shares']
    _right_out = ['broker_name', 'buy_shares', 'sell_shares', 'net_shares']
    # 均價欄位可能不是每次都存在(網站偶爾改版)，用try/寬容處理，沒有時
    # avg_price整欄是NaN，不影響其餘欄位照常運作。
    if '均價' in t.columns:
        _left_cols.append('均價')
        _left_out.append('avg_price')
    if '均價.1' in t.columns:
        _right_cols.append('均價.1')
        _right_out.append('avg_price')

    left = t[_left_cols].copy()
    left.columns = _left_out
    right = t[_right_cols].copy()
    right.columns = _right_out

    combined = pd.concat([left, right], ignore_index=True)
    combined = combined.dropna(subset=['broker_name'])
    combined['broker_name'] = combined['broker_name'].astype(str).str.strip()
    combined = combined[combined['broker_name'] != '']
    for col in ('buy_shares', 'sell_shares', 'net_shares'):
        combined[col] = pd.to_numeric(combined[col], errors='coerce').fillna(0)
    if 'avg_price' in combined.columns:
        combined['avg_price'] = pd.to_numeric(combined['avg_price'], errors='coerce')
    return combined if not combined.empty else None


def fetch_histock_branch_data(stock_code, timeout=15):
    """
    向HiStock要指定股票的當日券商分點買賣資料，回傳parse_histock_branch_html
    處理過的DataFrame，或None（連線失敗/格式不符）。

    刻意帶一個像真實瀏覽器的User-Agent（不是偽裝身分繞過防護——這個頁面
    本來就沒有反自動化機制，帶正常UA純粹是禮貌，避免被當成明顯異常流量）。

    【2026-10-12】HiStock 服務條款禁止自動化／重製 → BROKER_SCRAPE_ALLOWED=False 時直接回 None、不發請求。
    """
    if not BROKER_SCRAPE_ALLOWED:
        return None
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept-Language": "zh-TW,zh;q=0.9",
        }
        r = _SESSION.get(f"https://histock.tw/stock/branch.aspx?no={stock_code}",
                         headers=headers, timeout=timeout)
        if r.status_code != 200:
            print(f"[券商分點] HiStock回應異常：{stock_code} HTTP {r.status_code}")
            return None
        return parse_histock_branch_html(r.text)
    except ImportError as e:
        # 【R94新增】明確標示這是「部署環境缺套件」，不是連線/網站問題——
        # 缺lxml時會拋這個例外，過去長期跟其他失敗混淆誤判方向。
        print(f"[券商分點] ❌缺少解析套件(lxml或html5lib)：{stock_code} {e}"
              f"——請確認requirements.txt有列出lxml，這不是網站或連線問題。")
        return None
    except Exception as e:
        print(f"[券商分點] HiStock連線失敗：{stock_code} {e}")
        return None


def fetch_finmind_branch_data(stock_code, target_date):
    """
    【R96新增，R96再修復】FinMind版本的券商分點資料——用官方的「台股分點
    資料表」(TaiwanStockTradingDailyReport)，涵蓋上市/上櫃/興櫃全市場，
    跟HiStock網頁爬蟲提供的是同一種資訊(單一券商當日買賣張數)，但走正式
    API，不用擔心網站改版、反爬蟲、GitHub Actions這組IP被擋這些爬蟲固有
    的風險。

    【R96實測結果，已確認，不再是「未確認事項」】查證FinMind官方完整
    資料集文件(https://finmind.github.io/llms-full.txt)確認兩件事：
    ①這個資料集是Sponsor付費方案專屬，免費/註冊會員都不能用——如果目前
    帳號等級不是Sponsor，這裡會失敗，呼叫端(fetch_branch_data_with_
    fallback)會自動退回HiStock爬蟲，不會讓既有功能因為這次改動而變差。
    ②【重大bug修復】原本這裡的API呼叫方式整個是錯的——這個資料集不走
    一般的/api/v4/data端點，是獨立的專屬端點，而且參數是單一date（一次
    只能查一天），不是start_date/end_date區間查詢。原本的寫法就算帳號
    是Sponsor也會失敗，不是「權限不足」那種失敗，是「端點跟參數用錯」
    的失敗，這裡改成官方文件確認過的正確用法。

    回傳格式跟fetch_histock_branch_data完全一致，方便呼叫端無縫替換：
    DataFrame[broker_name, buy_shares, sell_shares, net_shares]（單位：張），
    或None。FinMind原始欄位單位是「股」，這裡除以1000統一成「張」，
    跟系統其他地方的單位慣例一致，不會讓呼叫端要另外處理單位轉換。
    """
    url = 'https://api.finmindtrade.com/api/v4/taiwan_stock_trading_daily_report'
    params = {'data_id': stock_code, 'date': target_date}
    try:
        payload = _finmind_get(url, params, max_retries=2, timeout=15)
        rows = payload.get('data', [])
        if not rows:
            return None
        df = pd.DataFrame(rows)
        if 'securities_trader' not in df.columns or 'buy' not in df.columns:
            return None
        # 同一券商同一天可能有多筆（不同成交價位各一筆），先依券商加總
        agg = df.groupby('securities_trader').agg(
            buy_shares=('buy', 'sum'), sell_shares=('sell', 'sum')).reset_index()
        agg['buy_shares'] = agg['buy_shares'] / 1000.0
        agg['sell_shares'] = agg['sell_shares'] / 1000.0
        agg['net_shares'] = agg['buy_shares'] - agg['sell_shares']
        agg = agg.rename(columns={'securities_trader': 'broker_name'})
        agg = agg[agg['broker_name'].astype(str).str.strip() != '']
        return agg[['broker_name', 'buy_shares', 'sell_shares', 'net_shares']] if not agg.empty else None
    except Exception as e:
        print(f"[券商分點] FinMind抓取失敗：{stock_code} {e}")
        return None


def fetch_branch_data_with_fallback(stock_code, target_date, timeout=15):
    """
    【R96新增】券商分點資料——FinMind優先，失敗才退回HiStock爬蟲。這是
    總指揮官這輪確認的方向：FinMind走正式API，比爬蟲穩定；只有FinMind
    這個資料集在目前帳號等級用不了（可能是付費限定，實測前無法確認）時，
    才退回原本已經在用、已知會偶爾連不上的HiStock爬蟲當備援——不會讓
    既有功能因為這次改動而變得更差，只會更好或至少一樣。

    呼叫端原本直接呼叫fetch_histock_branch_data(code)的地方，改呼叫這個
    函式即可，回傳格式完全一致，不用改動任何下游處理邏輯。
    """
    # 【2026-10-05】免費且可從 GitHub Actions 取得的 DJ 系統公開頁優先(見 fetch_dj_branch_data)；
    # FinMind(Sponsor 專屬)與 HiStock(擋 GitHub IP)只在 DJ 全失敗時才嘗試，維持舊行為作最後備援。
    df = fetch_dj_branch_data(stock_code, timeout=timeout)
    if df is not None and not df.empty:
        return df
    df = fetch_finmind_branch_data(stock_code, target_date)
    if df is not None and not df.empty:
        return df
    return fetch_histock_branch_data(stock_code, timeout=timeout)


# ==============================================================================
# 券商分點免費來源：券商「DJ 系統」公開個股頁（2026-10-05 新增）
# ------------------------------------------------------------------------------
# 背景：FinMind 分點是 Sponsor 專屬(帳號 Free)、HiStock 擋 GitHub 機房 IP(Cloudflare)、
# 證交所 bsr 要驗證碼（本專案不繞過驗證碼）。Actions 實測(probe_broker5)：富邦/元大/凱基(MoneyDJ)/
# 康和等券商的公開個股頁 /z/zc/zco/zco.djhtm?a=<代號> 以一般 requests 即可取得、無驗證碼、無 Cloudflare，
# 內容 = 該股「買超前15大分點 + 賣超前15大分點」（單位：張）、佔成交比重、合計與平均成本，
# 另可用 e=<起日>&f=<迄日> 查區間(同一天即單日)。資料每個交易日收盤後更新，頁首標示「最後更新日」。
# 禮貌使用：每個主機兩次請求至少間隔 2.5 秒、三個主機輪流（不集中打單一站）、帶可辨識 UA、失敗即換站不重試轟炸。
# ==============================================================================
# 【2026-10-12 死規則5／6｜條款查核（瀏覽器實際渲染閱讀）】券商分點的三個 DJ 主機與 HiStock 全數停用自動抓取：
#  • 三個 DJ 頁面皆為嘉實 MoneyDJ 系統，頁面本身沒有條款；MoneyDJ 使用條款
#    （https://www.moneydj.com/z/ABMoneydj/aboutTermsService.djhtm）：「非依本公司所同意者，禁止透過包括但不限於自動化裝置、
#    指令碼、自動程式、蜘蛛程式、爬蟲程式或擷取程式等方式下載本網站之軟體或資料。」「禁止自動化擷取與大規模重製」。
#    kgieworld.moneydj.com 即 MoneyDJ 網域。
#  • 元大證券網站聲明：「未經本公司書面同意，不得對本公司電子平台內容…進行轉售、轉授權、重製、傳輸、散佈…或以其他任何形式加以使用」。
#  • HiStock（https://histock.tw/term.aspx）第7條禁止「使用任何設備、軟體或刻意規避…排除自動搜尋之標頭」，
#    第13條「任何未經合法授權之重製…均被嚴格禁止」，且對機房 IP 有 Cloudflare 挑戰頁（不繞過）。
# → 分點只剩 FinMind TaiwanStockTradingDailyReport（Sponsor 付費方案）這條合規來源；未訂閱時 broker_flows 會標 source_unavailable 並略過。
BROKER_SCRAPE_ALLOWED = False   # HiStock 專用開關（服務條款明確禁止自動化，維持停用）

# 【2026-10-16 死規則5更正後重審（老闆指示：一般性聲明非明確禁止程式存取者視為可用）】DJ 分點改為「逐主機」判斷：
#  • 元大 jdata.yuanta.com.tw：元大證券網站聲明只有一般性的「未經書面同意不得重製、轉載…或以其他任何形式加以使用」，
#    沒有點名自動化／爬蟲 → 依死規則5 視為可用；robots.txt 不存在（404）。只供戰情室內部使用、不對外散布、低頻率、附來源。
#    來源頁：https://www.yuanta.com.tw/eYuanta/Securities/Node/Index?MainId=00429&C1=2019082703730658&ID=2019082703730658&Level=1
#  • 凱基 kgieworld.moneydj.com：MoneyDJ 網域，MoneyDJ 條款明確禁止自動化下載 → 停用。
#  • 富邦 fubon-ebrokerdj.fbs.com.tw：富邦證券網站條款尚未讀到 → 讀到前不使用。
DJ_SCRAPE_ALLOWED = True
DJ_HOSTS_ALL = (
    ("fubon", "https://fubon-ebrokerdj.fbs.com.tw"),
    ("yuanta", "https://jdata.yuanta.com.tw"),
    ("kgi", "https://kgieworld.moneydj.com"),
)
DJ_HOSTS_ALLOWED = ("yuanta",)
DJ_HOSTS = tuple(h for h in DJ_HOSTS_ALL if h[0] in DJ_HOSTS_ALLOWED)
_DJ_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/124 Safari/537.36 warroom-research/1.0")
_dj_lock = threading.Lock()
_dj_last_hit = {}        # host -> 上次請求的 time.time()
_dj_fail_streak = {}     # host -> 連續失敗次數（>=3 本次執行內暫停使用該主機）


def _dj_cell_text(cell):
    t = re.sub(r"<[^>]+>", "", cell or "")
    return t.replace("&nbsp;", " ").replace("\u3000", " ").strip()


def _dj_num(txt, as_float=False):
    t = (txt or "").replace(",", "").replace("%", "").strip()
    if t in ("", "-", "--"):
        return None
    try:
        return float(t) if as_float else int(float(t))
    except ValueError:
        return None


def parse_dj_zco_html(html):
    """
    解析 DJ「主力賣買超」頁（zco.djhtm）。純函式、不碰網路，方便單元測試。
    回傳 dict：
      data_date 'YYYY-MM-DD'（頁首「最後更新日」；解析不到則 None）、
      buyers / sellers：list of {broker_name, broker_code, buy, sell, net, pct}（單位：張；net=買進-賣出，賣超方為負）、
      total_buy / total_sell（合計買超張數/合計賣超張數）、avg_buy_cost / avg_sell_cost（平均買超/賣超成本，元）。
    頁面不是預期格式（沒有 10 欄的資料列）→ buyers/sellers 皆為空，由呼叫端判定失敗。
    """
    out = {"data_date": None, "buyers": [], "sellers": [], "total_buy": None, "total_sell": None,
           "avg_buy_cost": None, "avg_sell_cost": None}
    if not html:
        return out
    m = re.search(r"最後更新日[：:]\s*(\d{4})/(\d{1,2})/(\d{1,2})", html)
    if m:
        out["data_date"] = f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    for row in re.findall(r"<TR[^>]*>(.*?)</TR>", html, flags=re.S | re.I):
        cells = re.findall(r"<TD[^>]*>(.*?)</TD>", row, flags=re.S | re.I)
        if len(cells) == 10:
            def _one(c5):
                a = re.search(r"b=([0-9A-Za-z]+)(?:&amp;|&)BHID=", c5[0])
                name = _dj_cell_text(c5[0])
                buy, sell, net, pct = (_dj_num(c5[1]), _dj_num(c5[2]), _dj_num(c5[3]), _dj_num(c5[4], True))
                if not name or buy is None or sell is None:
                    return None
                return {"broker_name": name, "broker_code": a.group(1) if a else None,
                        "buy": buy, "sell": sell, "net": buy - sell, "pct": pct}
            b, sl = _one(cells[:5]), _one(cells[5:])
            if b:
                out["buyers"].append(b)
            if sl:
                out["sellers"].append(sl)
            continue
        if len(cells) == 4 or len(cells) == 3 or len(cells) == 2:
            label1 = _dj_cell_text(cells[0])
            vals = [_dj_cell_text(c) for c in cells]
            # 合計列：['合計買超張數', '3,327', '合計賣超張數', '6,573']；成本列同形
            if len(vals) == 4:
                if "合計買超" in label1:
                    out["total_buy"], out["total_sell"] = _dj_num(vals[1]), _dj_num(vals[3])
                elif "平均買超成本" in label1:
                    out["avg_buy_cost"], out["avg_sell_cost"] = _dj_num(vals[1], True), _dj_num(vals[3], True)
    return out


def dj_zco_to_dataframe(parsed):
    """把 parse_dj_zco_html 的結果轉成與 fetch_histock/finmind_branch_data 相同格式的 DataFrame
    [broker_name, buy_shares, sell_shares, net_shares]（單位：張；買超前15 + 賣超前15）。
    附帶 df.attrs: data_date / total_buy / total_sell / avg_buy_cost / avg_sell_cost。"""
    rows = []
    for r in (parsed.get("buyers") or []) + (parsed.get("sellers") or []):
        rows.append({"broker_name": r["broker_name"], "buy_shares": r["buy"], "sell_shares": r["sell"],
                     "net_shares": r["net"], "broker_code": r.get("broker_code"), "pct_of_volume": r.get("pct")})
    if not rows:
        return None
    df = pd.DataFrame(rows).drop_duplicates(subset=["broker_name"], keep="first")
    for k in ("data_date", "total_buy", "total_sell", "avg_buy_cost", "avg_sell_cost"):
        df.attrs[k] = parsed.get(k)
    return df


def fetch_dj_branch_data(stock_code, start_date=None, end_date=None, timeout=15, min_interval=2.5, hosts=None):
    """
    取得某股「買超/賣超前15大分點」。start_date/end_date 皆給(YYYY-MM-DD)則查該區間(同一天=單日)，否則取最新一個交易日。
    三個主機輪流（挑「最久沒被使用且未被暫停」者），每主機請求間隔 >= min_interval 秒；某主機連續失敗 3 次本次執行內不再使用。
    成功回傳 DataFrame（見 dj_zco_to_dataframe），全部失敗回傳 None。不拋例外。
    """
    if not DJ_SCRAPE_ALLOWED:
        return None   # 條款不允許時不發請求
    hosts = [h for h in (hosts or DJ_HOSTS) if h[0] in DJ_HOSTS_ALLOWED]   # 只用條款允許的主機
    if not hosts:
        return None
    qs = f"a={stock_code}"
    if start_date and end_date:
        def _d(x):
            y, m, d = str(x)[:10].split("-")
            return f"{int(y)}-{int(m)}-{int(d)}"
        qs += f"&e={_d(start_date)}&f={_d(end_date)}"
    tried = 0
    while tried < len(hosts):
        with _dj_lock:
            cand = [h for h in hosts if _dj_fail_streak.get(h[0], 0) < 3]
            if not cand:
                return None
            name, base = min(cand, key=lambda h: _dj_last_hit.get(h[0], 0.0))
            wait = _dj_last_hit.get(name, 0.0) + min_interval - time.time()
            if wait > 0:
                time.sleep(wait)
            _dj_last_hit[name] = time.time()
        tried += 1
        try:
            r = requests.get(f"{base}/z/zc/zco/zco.djhtm?{qs}",
                             headers={"User-Agent": _DJ_UA, "Accept-Language": "zh-TW,zh;q=0.9"}, timeout=timeout)
            if r.status_code != 200:
                raise RuntimeError(f"http_{r.status_code}")
            try:
                html = r.content.decode("big5hkscs")
            except Exception:
                html = r.content.decode("cp950", errors="replace")
            low = html[:4000].lower()
            if "just a moment" in low or "captcha" in low:
                raise RuntimeError("challenge_page")
            parsed = parse_dj_zco_html(html)
            df = dj_zco_to_dataframe(parsed)
            if df is None or df.empty:
                # 沒有資料列：可能是該股當天沒有分點資料（興櫃/ETF/停牌），不算主機故障，直接回 None
                _dj_fail_streak[name] = 0
                return None
            _dj_fail_streak[name] = 0
            df.attrs["host"] = name
            return df
        except Exception as e:
            _dj_fail_streak[name] = _dj_fail_streak.get(name, 0) + 1
            print(f"[券商分點-DJ] {name} 取得 {stock_code} 失敗：{type(e).__name__}: {str(e)[:80]}"
                  f"（連續失敗{_dj_fail_streak[name]}次）")
    return None


class _BrokerTermsBlocked(Exception):
    """條款禁止自動化時，用來跳過 HiStock 探測的內部訊號。"""


def probe_broker_sources(sample_code="2330", target_date=None, timeout=15):
    """
    【2026-10-05 新增，查出「券商分點 9/3 後整整一個月沒寫入、日誌卻只寫『額度疑似用盡』」的根因】

    實測(Actions，私有表 ui_selftest_reports kind=probe_broker3/4)：
      ① 兩組 FinMind 帳號 user_info 都是 level=Free/register，SponsorInfo 訂閱日期為空——
         TaiwanStockTradingDailyReport 是 Sponsor 專屬，回「Your level is register」，
         不是額度用盡，也不是 token 失效；等級不夠，等再久也不會恢復。
      ② 備援 HiStock 對 GitHub 機房 IP 回 Cloudflare 403「Just a moment」挑戰頁。
    兩個來源同時不可用時，原本的流程還是每批白跑「8檔失敗 + 睡90秒 + 重試」，
    一天約 35 次 × 數分鐘，只是白白消耗 Actions 分鐘數，並把根因誤標成「額度用盡」。

    這個函式用「各打一次」的成本，在批次開跑前判斷來源是否可用，回傳：
      {"usable": bool, "finmind": 狀態碼字串, "histock": 狀態碼字串, "reason": 給人看的說明}
    finmind 狀態：ok / level_free / token_illegal / rate_limited / empty / error:xxx
    histock 狀態：ok / cloudflare_blocked / http_NNN / error:xxx
    不拋例外，不寫任何資料。
    """
    if target_date is None:
        target_date = (datetime.now(timezone(timedelta(hours=8))) - timedelta(days=1)).strftime("%Y-%m-%d")
    result = {"usable": False, "finmind": "unknown", "histock": "unknown", "dj": "unknown", "reason": ""}

    # --- DJ 系統公開頁（免費來源，2026-10-05 實測可用）：抽樣抓一次 ---
    if not DJ_SCRAPE_ALLOWED:
        result["dj"] = "blocked_terms"
    try:
        _dj_df = fetch_dj_branch_data(sample_code, timeout=timeout) if DJ_SCRAPE_ALLOWED else None
        if _dj_df is not None and not _dj_df.empty:
            result["dj"] = "ok"
            result["dj_data_date"] = _dj_df.attrs.get("data_date")
        elif DJ_SCRAPE_ALLOWED:
            result["dj"] = "empty_or_unreachable"
    except Exception as e:
        result["dj"] = f"error:{type(e).__name__}"

    # --- FinMind：逐組 token 各打一次（沒設 token 就用訪客） ---
    url = 'https://api.finmindtrade.com/api/v4/taiwan_stock_trading_daily_report'
    creds = list(_FM_TOKENS) or [""]
    fm_states = []
    for tok in creds:
        try:
            params = {'data_id': sample_code, 'date': target_date}
            if tok:
                params['token'] = tok
            r = _SESSION.get(url, params=params, timeout=timeout)
            try:
                j = r.json()
            except Exception:
                j = {}
            msg = str(j.get('msg', ''))
            _m = msg.lower()
            if j.get('data'):
                fm_states.append("ok")
            elif 'level is' in _m or 'update your user level' in _m or 'sponsor' in _m:
                fm_states.append("level_free")
            elif 'illegal' in _m or 'invalid' in _m:
                fm_states.append("token_illegal")
            elif 'limit' in _m or r.status_code == 429:
                fm_states.append("rate_limited")
            elif msg == 'success':
                fm_states.append("empty")     # 帳號有權限，但這個日期/標的沒資料（例如假日）
            else:
                fm_states.append(f"error:{r.status_code}:{msg[:40]}")
        except Exception as e:
            fm_states.append(f"error:{type(e).__name__}")
    # 只要有一組能用就算可用；其次 empty(有權限)、rate_limited(暫時)
    for pref in ("ok", "empty", "rate_limited"):
        if pref in fm_states:
            result["finmind"] = pref
            break
    else:
        result["finmind"] = fm_states[0] if len(set(fm_states)) == 1 else "/".join(sorted(set(fm_states)))

    # --- HiStock：打一次，看是不是 Cloudflare 挑戰頁 ---
    try:
        if not BROKER_SCRAPE_ALLOWED:
            raise _BrokerTermsBlocked()
        r = _SESSION.get(f"https://histock.tw/stock/branch.aspx?no={sample_code}",
                         headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                                  "Accept-Language": "zh-TW,zh;q=0.9"}, timeout=timeout)
        if r.status_code == 200 and "Just a moment" not in r.text[:3000]:
            result["histock"] = "ok"
        elif "Just a moment" in r.text[:3000] or r.status_code == 403:
            result["histock"] = "cloudflare_blocked"
        else:
            result["histock"] = f"http_{r.status_code}"
    except _BrokerTermsBlocked:
        result["histock"] = "blocked_terms"
    except Exception as e:
        result["histock"] = f"error:{type(e).__name__}"

    result["usable"] = (result["dj"] == "ok" or result["finmind"] in ("ok", "empty", "rate_limited")
                        or result["histock"] == "ok")
    _fm_txt = {
        "ok": "FinMind 分點可用", "empty": "FinMind 有權限但抽樣標的沒資料",
        "rate_limited": "FinMind 暫時限流",
        "level_free": "FinMind 帳號等級不足（分點是 Sponsor 專屬，目前是 Free/register）",
        "token_illegal": "FinMind token 無效",
    }.get(result["finmind"], f"FinMind 狀態 {result['finmind']}")
    _hs_txt = {"ok": "HiStock 可連線", "cloudflare_blocked": "HiStock 被 Cloudflare 擋（GitHub 機房 IP）",
               "blocked_terms": "HiStock 依服務條款停用自動抓取"}.get(
        result["histock"], f"HiStock 狀態 {result['histock']}")
    _dj_txt = {"ok": "DJ 公開頁（元大）可用", "blocked_terms": "DJ（MoneyDJ／券商）依使用條款停用自動抓取"}.get(
        result["dj"], f"DJ 公開頁狀態 {result['dj']}")
    result["reason"] = f"{_dj_txt}；{_fm_txt}；{_hs_txt}"
    return result


# ==============================================================================
# 七、處置股/注意股預警——R79新增，已驗證的官方端點（TWSE注意股/處置股、
# TPEx處置股），TPEx注意股端點測試失敗，缺口誠實標註不做。
# ==============================================================================
def fetch_twse_attention_stocks(timeout=15):
    """
    【R79新增】TWSE(上市)注意股清單——已驗證端點，回傳原始list of dict，
    欄位為英文(Code/Name/Date/TradingInfoForAttention等)。連線失敗回傳None。
    """
    try:
        r = _SESSION.get("https://openapi.twse.com.tw/v1/announcement/notice", timeout=timeout)
        if r.status_code != 200:
            return None
        data = r.json()
        return data if isinstance(data, list) else None
    except Exception as e:
        print(f"[注意股] TWSE連線失敗：{e}")
        return None


def fetch_twse_disposal_stocks(timeout=15):
    """
    【R79新增】TWSE(上市)處置股清單——已驗證端點。連線失敗回傳None。
    """
    try:
        r = _SESSION.get("https://openapi.twse.com.tw/v1/announcement/punish", timeout=timeout)
        if r.status_code != 200:
            return None
        data = r.json()
        return data if isinstance(data, list) else None
    except Exception as e:
        print(f"[處置股] TWSE連線失敗：{e}")
        return None


def fetch_tpex_disposal_stocks(timeout=15):
    """
    【R79新增】TPEx(上櫃)處置股清單——已驗證端點。連線失敗回傳None。
    """
    try:
        r = _SESSION.get("https://www.tpex.org.tw/openapi/v1/tpex_disposal_information", timeout=timeout)
        if r.status_code != 200:
            return None
        data = r.json()
        return data if isinstance(data, list) else None
    except Exception as e:
        print(f"[處置股] TPEx連線失敗：{e}")
        return None


def check_disposal_attention_status(symbol, attention_list=None, disposal_twse_list=None,
                                     disposal_tpex_list=None):
    """
    【R79新增】給一檔股票代號，比對三份官方清單，回傳這檔目前的注意/處置
    狀態。三份清單可以先抓好傳進來（避免每檔股票都重新打一次API，掃描
    多檔時只要抓一次清單，逐檔比對即可）。

    回傳dict：{'attention': bool, 'disposal': bool, 'detail': str}
    detail欄位放實際的公告內容摘要（原因/期間），查無資料時是空字串。
    三份清單都是None時（表示連線失敗），回傳{'attention': None, ...}用
    None表示「無法確認」，不是False（False代表「確認過、沒有」，兩者
    意義不同，不能混為一談）。
    """
    if attention_list is None and disposal_twse_list is None and disposal_tpex_list is None:
        return {'attention': None, 'disposal': None, 'detail': '（三份官方清單都抓不到，無法確認狀態）'}

    _sym = str(symbol)
    result = {'attention': False, 'disposal': False, 'detail': ''}

    if attention_list:
        for item in attention_list:
            if str(item.get('Code', '')).strip() == _sym:
                result['attention'] = True
                result['detail'] += f"⚠️注意股：{item.get('TradingInfoForAttention', '')}　"
                break

    if disposal_twse_list:
        for item in disposal_twse_list:
            if str(item.get('Code', '')).strip() == _sym:
                result['disposal'] = True
                result['detail'] += (f"🚨處置股(上市)：{item.get('ReasonsOfDisposition', '')}，"
                                     f"期間{item.get('DispositionPeriod', '')}　")
                break

    if disposal_tpex_list:
        for item in disposal_tpex_list:
            if str(item.get('SecuritiesCompanyCode', '')).strip() == _sym:
                result['disposal'] = True
                result['detail'] += (f"🚨處置股(上櫃)：{item.get('DispositionReasons', '')}，"
                                     f"期間{item.get('DispositionPeriod', '')}　")
                break

    return result


# ==============================================================================
# 八、自結財報/重大訊息掃描——R79新增，用官方端點openapi.twse.com.tw/v1/
# opendata/t187ap04_L，篩「主旨」欄位關鍵字比對自結財報相關公告。
# ==============================================================================
def fetch_twse_material_announcements(timeout=15):
    """
    【R79新增】TWSE官方重大訊息公告——已驗證端點，回傳原始list of dict，
    欄位為繁體中文(公司代號/公司名稱/主旨/事實發生日/說明等)。
    連線失敗回傳None。這個端點是滾動快照(最近幾天內的公告)，不是全歷史，
    要天天排程掃描才不會漏掉。
    """
    try:
        r = _SESSION.get("https://openapi.twse.com.tw/v1/opendata/t187ap04_L", timeout=timeout)
        if r.status_code != 200:
            return None
        data = r.json()
        return data if isinstance(data, list) else None
    except Exception as e:
        print(f"[重大訊息] TWSE連線失敗：{e}")
        return None


def filter_self_compiled_announcements(announcements, tracked_symbols=None):
    """
    【R79新增】從重大訊息清單裡篩出「自結財報」相關的公告——用「主旨」欄位
    關鍵字比對，不是所有重大訊息都跟自結財報有關（改名、業績說明會等這類
    公告要濾掉，不然會員推播訊息大部分都是噪音）。

    tracked_symbols：只想關注自己持倉/雷達清單的話，傳這個進來做篩選；
    不傳就回傳全部符合關鍵字的公告（不限股票代號）。

    關鍵字：自結、自結損益、自結財報、自結數——這些都是台股公告裡常見
    描述自結財務數字的用詞，用「或」的方式比對「主旨」欄位。

    回傳篩選後的list，可能是空list（代表沒有符合條件的公告，不代表出錯）。
    """
    if not announcements:
        return []
    keywords = ('自結損益', '自結財報', '自結數', '自結')
    out = []
    for item in announcements:
        subject = str(item.get('主旨', ''))
        if not any(kw in subject for kw in keywords):
            continue
        code = str(item.get('公司代號', '')).strip()
        if tracked_symbols is not None and code not in tracked_symbols:
            continue
        out.append(item)
    return out


# 【R97新增，見開發歷程.md「事件驅動評分系統」章節】總指揮官提供的十大
# 會影響股價的事件，用關鍵字分類TWSE重大訊息公告。只能用關鍵字比對
# （免費資料源沒有NLP語意分類，只有「主旨」文字欄位），精準度有限，
# 會有漏抓/誤抓，這是資料源本身的限制，不是分類邏輯的問題。
#
# 標記+否決並用（總指揮官這輪確認）：
# - VETO（一票否決，直接排除候選池）：不確定性通常大到蓋過任何技術面
#   訊號，比照現有disposal_watch(處置股/注意股)的精神。
# - TAG（只標記，不排除）：屬於「知道就好」的資訊性事件，本身可能正面
#   也可能負面（例如財報公佈本身不代表好壞），不該自動排除。
MATERIAL_EVENT_CATEGORIES = {
    # 序號跟總指揮官提供的清單一一對應
    "1_股東會": {"keywords": ("股東常會", "股東臨時會", "股東會"), "action": "tag"},
    "2_法說會": {"keywords": ("法人說明會", "法說會", "投資人說明會"), "action": "tag"},
    "3_股利政策": {"keywords": ("股利", "盈餘分配", "配息", "配股"), "action": "tag"},
    "4_增資減資": {"keywords": ("現金增資", "減資", "增資"), "action": "veto"},
    "5_募資計劃": {"keywords": ("私募", "發行特別股", "海外存託憑證", "ADR", "發行公司債",
                              "募資"), "action": "veto"},
    "6_除權息時間": {"keywords": ("除權", "除息", "停止過戶"), "action": "tag"},
    "7_每月業績公佈": {"keywords": ("自結營收", "月營收", "營業收入"), "action": "tag"},
    "8_每季財報公佈": {"keywords": ("自結損益", "自結財報", "季報", "財務報告", "合併財報"),
                     "action": "tag"},
    "9_經營權之爭或併購": {"keywords": ("經營權", "併購", "合併", "收購", "股權轉讓",
                                   "委託書"), "action": "veto"},
    "10_內部人買賣自家股": {"keywords": ("董事", "監察人", "經理人", "內部人", "轉讓持股",
                                    "取得或處分本公司股份"), "action": "veto"},
}


def classify_material_announcements(announcements, tracked_symbols=None, today_only=True,
                                    reference_date=None):
    """
    【R97新增】對TWSE重大訊息公告做十類事件分類，回傳依股票代號分組的
    結果：{code: {"veto": [事件說明,...], "tag": [事件說明,...]}}。

    today_only=True時只保留「事實發生日」是今天(或reference_date)的公告，
    避免把好幾天前的舊公告一直重複標記——這個資料源本身是滾動快照
    （最近幾天內），不是每天全新的，不篩日期會一直誤判成「今天發生」。

    一則公告可能同時符合多個分類（例如同時提到「股東會」跟「股利政策」），
    這裡全部列出，不強迫只歸一類。

    回傳誠實反映資料本身的限制：關鍵字比對，不是語意理解，有漏抓/誤抓
    是預期中的行為，不是bug。
    """
    if not announcements:
        return {}
    ref_date = reference_date or datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d')
    result = {}
    for item in announcements:
        code = str(item.get('公司代號', '')).strip()
        if not code:
            continue
        if tracked_symbols is not None and code not in tracked_symbols:
            continue
        if today_only:
            _event_date = str(item.get('事實發生日', '')).strip()
            if _event_date and _event_date != ref_date:
                continue
        subject = str(item.get('主旨', ''))
        matched = []
        for cat_name, cat_info in MATERIAL_EVENT_CATEGORIES.items():
            if any(kw in subject for kw in cat_info["keywords"]):
                matched.append((cat_name, cat_info["action"], subject))
        if not matched:
            continue
        bucket = result.setdefault(code, {"veto": [], "tag": []})
        for cat_name, action, subject in matched:
            entry = f"{cat_name}：{subject}"
            bucket[action].append(entry)
    return result


# ==============================================================================
# 九、命中率自動化驗證——門檻敏感度掃描（R87新增，範圍限定爆量比/六日累計
# 漲跌門檻，完整12濾網回測引擎是之後的延伸項目）
# ------------------------------------------------------------------------------
def scan_volume_ratio_sensitivity(symbols, candidates=(0.8, 1.0, 1.2, 1.5, 1.8, 2.0, 2.5, 3.0),
                                   years=2, forward_days=3):
    """
    【R87新增】爆量比門檻敏感度掃描——對每個候選門檻值，統計「爆量比超過
    這個門檻」的那些交易日，未來N天的平均報酬跟正報酬機率，這樣才能回答
    「0.6/1.5/2.0這些數字，哪個門檻其實比較有鑑別力」。

    做法：對每檔股票抓歷史日K，算vol_ratio(=當日量/5日均量)，對每個候選
    門檻值，收集「vol_ratio超過門檻」那些日子的未來N日報酬，彙總算命中率。
    不需要完整的12濾網回測引擎——這個門檻本身只是單一數值比較，用這個
    輕量做法就能得到有意義的敏感度數據。

    回傳 dict {threshold: {'sample': n, 'win_rate': %, 'avg_ret': %}}。
    """
    _buckets = {c: [] for c in candidates}
    for code in symbols:
        try:
            tk = yf.Ticker(f"{code}.TW")
            df = tk.history(period=f"{years}y", auto_adjust=False, timeout=10)
            if df.empty:
                tk = yf.Ticker(f"{code}.TWO")
                df = tk.history(period=f"{years}y", auto_adjust=False, timeout=10)
            df = df.dropna(subset=['Close'])
            if df.empty or len(df) < 30:
                continue
            df['Vol5MA'] = df['Volume'].rolling(5).mean()
            df['VolRatio'] = df['Volume'] / df['Vol5MA']
            closes = df['Close'].values
            for i in range(10, len(df) - forward_days):
                vr = df['VolRatio'].iloc[i]
                if pd.isna(vr) or vr <= 0:
                    continue
                fwd_ret = (closes[i + forward_days] - closes[i]) / closes[i] * 100
                for c in candidates:
                    if vr >= c:
                        _buckets[c].append(fwd_ret)
        except Exception:
            continue

    out = {}
    for c, rets in _buckets.items():
        if not rets:
            out[c] = {'sample': 0, 'win_rate': None, 'avg_ret': None}
        else:
            out[c] = {
                'sample': len(rets),
                'win_rate': round(sum(1 for r in rets if r > 0) / len(rets) * 100, 1),
                'avg_ret': round(sum(rets) / len(rets), 2),
            }
    return out


def scan_six_day_gain_sensitivity(symbols, candidates=(10, 15, 20, 25, 30, 35),
                                   years=2, forward_days=5):
    """
    【R87新增】六日累計漲跌門檻敏感度掃描——calc_disposal_risk_proxy()用的
    「近6個營業日累計漲跌」門檻，跟爆量比同樣邏輯：測不同候選門檻下，
    觸發後未來N日的表現分布，用來判斷目前寫死的門檻是否合理。

    回傳格式同scan_volume_ratio_sensitivity。
    """
    _buckets = {c: [] for c in candidates}
    for code in symbols:
        try:
            tk = yf.Ticker(f"{code}.TW")
            df = tk.history(period=f"{years}y", auto_adjust=False, timeout=10)
            if df.empty:
                tk = yf.Ticker(f"{code}.TWO")
                df = tk.history(period=f"{years}y", auto_adjust=False, timeout=10)
            df = df.dropna(subset=['Close'])
            if df.empty or len(df) < 30:
                continue
            closes = df['Close'].values
            for i in range(6, len(df) - forward_days):
                six_day_gain = (closes[i] - closes[i - 6]) / closes[i - 6] * 100
                fwd_ret = (closes[i + forward_days] - closes[i]) / closes[i] * 100
                for c in candidates:
                    if six_day_gain >= c:
                        _buckets[c].append(fwd_ret)
        except Exception:
            continue

    out = {}
    for c, rets in _buckets.items():
        if not rets:
            out[c] = {'sample': 0, 'win_rate': None, 'avg_ret': None}
        else:
            out[c] = {
                'sample': len(rets),
                'win_rate': round(sum(1 for r in rets if r > 0) / len(rets) * 100, 1),
                'avg_ret': round(sum(rets) / len(rets), 2),
            }
    return out


# ==============================================================================
# 十、回測引擎共用資料層——R89新增，見開發歷程.md背景說明
# ------------------------------------------------------------------------------
# ==============================================================================
# R97續5新增：TWSE官方批次端點（取代FinMind逐檔迴圈的主力資料來源）
# ==============================================================================
_TWSE_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    "Accept": "application/json",
}


def _is_plain_stock_code(code):
    """
    【R97續5，真實資料驗證過的過濾規則】T86回傳全市場所有有價證券
    (含ETF/權證/受益憑證等)，不是只有普通股票。用「4碼純數字、
    不以00開頭」篩出真正的股票——00開頭幾乎都是ETF，一般股票代碼
    不會這樣命名。實測套用後15,211筆過濾成1,078筆，跟現有1074檔
    掃描池量級吻合。
    """
    if not code or not isinstance(code, str):
        return False
    code = code.strip()
    return len(code) == 4 and code.isdigit() and not code.startswith("00")


# 【2026-10-12 死規則5】www.twse.com.tw/rwd/zh/fund/T86 受證交所使用條款第6條（禁止自動化下載）約束，
# 且 OpenAPI 目錄（143 個端點，含第三方整理 twjackysu/TWSEMCPServer staticFiles/swagger_decoded.json 交叉確認）沒有逐檔三大法人。
# 實證：twse_market_snapshot 的 f_buy/t_buy/d_buy 從 2026-09-29 起全市場皆為 0（從未被使用）；
# 系統真正讀的法人資料是 inst_holding（每日約 1,070 檔、非零 97%），由人工下載 CSV 上傳＋FinMind 單檔（免費、可程式取用）提供。
# → 停用自動抓取，不影響任何評分。日後取得證交所同意才可改回 True。
T86_ALLOWED = False


def fetch_twse_t86_snapshot(trade_date_yyyymmdd):
    """
    【R97續5新增，R97續13強化欄位比對彈性】三大法人買賣超日報，全市場
    一次回傳，取代逐檔打FinMind。
    來源唯一：www.twse.com.tw/rwd/zh/fund/T86（openapi.twse.com.tw目錄
    裡查證過沒有這份資料，不用再找替代路徑）。
    回傳：{symbol: {'f_buy':.., 't_buy':.., 'd_buy':..}}（單位：張，
    跟fetch_institutional_history舊版FinMind路徑的單位換算一致，
    原始股數/1000）。查無資料（非交易日/尚未公告）回傳空dict，不是例外，
    呼叫端要能處理空字典。

    【R97續13新增，總指揮官實測抓到】原本欄位名稱寫死單一字串比對，
    2026-08-20實測發現TWSE某些交易日回傳的T86欄位名稱會有差異（推測
    是外資分類方式在不同日期有細微調整），造成exact match失敗、整段
    法人資料當天完全抓不到、全部退回FinMind逐檔查詢（拖慢整個選股
    流程的主因）。這裡改成每個欄位準備多個候選名稱，依序嘗試，且失敗
    時把當天實際欄位清單完整印出來，方便下次再發生時直接比對，不用
    再靠人工截圖來回確認。
    """
    url = "https://www.twse.com.tw/rwd/zh/fund/T86"
    params = {"date": trade_date_yyyymmdd, "selectType": "ALL", "response": "json"}
    out = {}
    if not T86_ALLOWED:
        return out
    try:
        r = requests.get(url, params=params, headers=_TWSE_HEADERS, timeout=20)
        r.raise_for_status()
        data = r.json()
        if data.get("stat") != "OK":
            return out
        fields = data.get("fields", [])
        rows = data.get("data", [])

        def _find_field(candidates):
            for c in candidates:
                if c in fields:
                    return fields.index(c)
            return None

        idx_code = _find_field(["證券代號"])
        idx_foreign_net = _find_field(["外資買賣超股數", "外資及陸資買賣超股數",
                                       "外資買賣超股數(不含外資自營商)"])
        idx_trust_net = _find_field(["投信買賣超股數"])
        idx_dealer_self_net = _find_field(["自營商買賣超股數(自行買賣)", "自營商買進股數(自行買賣)"])
        idx_dealer_hedge_net = _find_field(["自營商買賣超股數(避險)", "自營商買進股數(避險)"])

        if None in (idx_code, idx_foreign_net, idx_trust_net, idx_dealer_self_net, idx_dealer_hedge_net):
            print(f"[fetch_twse_t86_snapshot] 欄位對應失敗，TWSE今天({trade_date_yyyymmdd})"
                  f"回傳的實際欄位清單：{fields}")
            return out
        for row in rows:
            code = str(row[idx_code]).strip()
            if not _is_plain_stock_code(code):
                continue

            def _num(s):
                try:
                    return float(str(s).replace(",", "") or 0)
                except (ValueError, TypeError):
                    return 0.0
            f_buy = _num(row[idx_foreign_net]) / 1000.0
            t_buy = _num(row[idx_trust_net]) / 1000.0
            d_buy = (_num(row[idx_dealer_self_net]) + _num(row[idx_dealer_hedge_net])) / 1000.0
            out[code] = {"f_buy": f_buy, "t_buy": t_buy, "d_buy": d_buy}
    except Exception as e:
        print(f"[fetch_twse_t86_snapshot] 抓取失敗：{type(e).__name__}: {e}")
    return out


def fetch_twse_margin_detail_snapshot():
    """
    【2026-10-16】MI_MARGN 逐檔明細（一次呼叫）：融資增減、融資餘額、融資限額、融券增減、融券餘額（單位：張）。
    回傳 {symbol: {"margin_diff","margin_balance","margin_limit","short_diff","short_balance"}}。
    驗證：餘額與限額必須是非負數；融資限額>0 才算使用率；任何欄位解析失敗就該欄為 None，不整筆丟棄。
    只有最新交易日；逐日累積靠 twse_market_snapshot。
    """
    url = "https://openapi.twse.com.tw/v1/exchangeReport/MI_MARGN"
    out = {}
    try:
        r = requests.get(url, headers=_TWSE_HEADERS, timeout=20)
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, list):
            print("[fetch_twse_margin_detail_snapshot] 回傳格式非預期(不是list)，略過")
            return out

        def _n(v):
            try:
                x = float(str(v).replace(",", "").strip())
                return x
            except (ValueError, TypeError):
                return None
        for row in data:
            code = str(row.get("股票代號", "")).strip()
            if not _is_plain_stock_code(code):
                continue
            m_today, m_prev = _n(row.get("融資今日餘額")), _n(row.get("融資前日餘額"))
            s_today, s_prev = _n(row.get("融券今日餘額")), _n(row.get("融券前日餘額"))
            m_lim = _n(row.get("融資限額"))
            if m_today is None or m_prev is None:
                continue
            item = {"margin_diff": m_today - m_prev,
                    "margin_balance": m_today if m_today >= 0 else None,
                    "margin_limit": m_lim if (m_lim is not None and m_lim > 0) else None,
                    "short_balance": s_today if (s_today is not None and s_today >= 0) else None,
                    "short_diff": (s_today - s_prev) if (s_today is not None and s_prev is not None) else None}
            out[code] = item
    except Exception as e:
        print(f"[fetch_twse_margin_detail_snapshot] 抓取失敗：{type(e).__name__}: {e}")
    return out


def calc_margin_ratios(margin_balance, margin_limit, short_balance):
    """融資使用率(%)＝融資餘額/融資限額；券資比(%)＝融券餘額/融資餘額。分母無效回 None。"""
    use = (margin_balance / margin_limit * 100.0) if (margin_balance is not None and margin_limit and margin_limit > 0) else None
    sr = (short_balance / margin_balance * 100.0) if (short_balance is not None and margin_balance and margin_balance > 0) else None
    return {"margin_use_pct": None if use is None else round(use, 2),
            "short_margin_ratio": None if sr is None else round(sr, 2)}


def fetch_twse_margin_snapshot():
    """
    【R97續5新增】融資餘額全市場一次回傳。用openapi版（1294筆逐檔），
    不是rwd版（rwd版是全市場加總統計表，只有3筆，不是我們要的逐檔資料，
    這是真實測試中發現的重要區別，混用會整批資料錯誤）。
    回傳：{symbol: margin_diff}（今日餘額-前日餘額，單位：張）。
    這支端點只有「最新一個交易日」，沒有date參數可以回溯——回溯需求
    由這張表本身逐日累積達成，不是這支API的責任。
    【2026-10-16】改為包裝 fetch_twse_margin_detail_snapshot()，行為不變。
    """
    return {k: v["margin_diff"] for k, v in fetch_twse_margin_detail_snapshot().items()}


def fetch_twse_pe_snapshot():
    """
    【R97續5新增】本益比/殖利率/淨值比全市場一次回傳。用openapi版
    BWIBBU_ALL（乾淨dict格式，1083筆）。只有最新交易日，沒有date參數。
    回傳：{symbol: {'pe':.., 'dividend_yield':.., 'pb_ratio':..}}
    """
    url = "https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL"
    out = {}
    try:
        r = requests.get(url, headers=_TWSE_HEADERS, timeout=20)
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, list):
            print("[fetch_twse_pe_snapshot] 回傳格式非預期(不是list)，略過")
            return out
        for row in data:
            code = str(row.get("Code", "")).strip()
            if not _is_plain_stock_code(code):
                continue

            def _f(v):
                try:
                    return float(v) if v not in (None, "", "-") else None
                except (ValueError, TypeError):
                    return None
            out[code] = {"pe": _f(row.get("PEratio")),
                         "dividend_yield": _f(row.get("DividendYield")),
                         "pb_ratio": _f(row.get("PBratio"))}
    except Exception as e:
        print(f"[fetch_twse_pe_snapshot] 抓取失敗：{type(e).__name__}: {e}")
    return out


# 【R71】最近一次 sync 的價量到齊狀態，供排程留紀錄：ok／pending（來源還不是當日）／partial（筆數明顯不足，整批退回）
LAST_SNAPSHOT_PRICE = {}
PRICE_MIN_COVERAGE = 0.9     # 正常日 98.6%～99.8%（其餘為當日無成交）
_PRICE_COVERAGE_MIN_BASE = 100   # 母體太小時比例沒有意義，不套用


def sync_twse_market_snapshot(sb, trade_date=None):
    """
    【R97續5新增，R97續6擴充月營收，R97續9擴充每日價量】排程端每個交易日
    呼叫一次（stage_signal迴圈開始前），把T86+MI_MARGN+BWIBBU_ALL+
    t187ap05_L(月營收)+MI_INDEX(每日價量)五支批次端點的資料合併、批次
    upsert進twse_market_snapshot表。全市場總共5次API呼叫，取代原本
    1074檔×5次=5000+次FinMind呼叫。

    trade_date：'YYYY-MM-DD'格式，預設今天（台北時區）。T86/MI_INDEX
    需要'YYYYMMDD'格式的date參數，這裡自動轉換。

    回傳：實際寫入的股票數量（int）。任何一支端點失敗，該部分資料留空，
    不會讓整個同步失敗——法人抓不到，融資/PE/營收/價量還是可以正常
    寫入，呼叫端的fetch_institutional_history/fetch_pe_history/
    fetch_revenue_history_lagged/fetch_stock_price_and_value_history
    各自對None值有處理。
    """
    if trade_date is None:
        trade_date = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    date_yyyymmdd = trade_date.replace("-", "")

    t86 = fetch_twse_t86_snapshot(date_yyyymmdd)
    margin_detail = fetch_twse_margin_detail_snapshot()
    margin = {k: v["margin_diff"] for k, v in margin_detail.items()}
    pe = fetch_twse_pe_snapshot()
    revenue = fetch_twse_monthly_revenue_snapshot()
    price_value = fetch_twse_daily_price_value_snapshot(date_yyyymmdd)

    all_symbols = (set(t86.keys()) | set(margin.keys()) | set(pe.keys())
                   | set(revenue.keys()) | set(price_value.keys()))
    if not all_symbols:
        print(f"[sync_twse_market_snapshot] {trade_date} 五支端點都沒抓到資料"
              f"（可能非交易日），本次不寫入。")
        return 0

    # 【R71】價量守門：缺太多就整批退回（不覆蓋既有值），並留下狀態讓呼叫端記錄、之後由 close_backfill 重試
    base = len(set(pe.keys()) | set(price_value.keys()))
    price_status = "ok" if price_value else "pending"
    if price_value and base >= _PRICE_COVERAGE_MIN_BASE and len(price_value) < base * PRICE_MIN_COVERAGE:
        price_status = "partial"
    LAST_SNAPSHOT_PRICE.clear()
    LAST_SNAPSHOT_PRICE.update({"date": trade_date, "status": price_status, "priced": len(price_value), "total": len(all_symbols)})
    if price_status == "partial":
        print(f"[sync_twse_market_snapshot] {trade_date} 價量只有 {len(price_value)}/{base} 檔，視為未到齊，本次不寫價量")
        price_value = {}

    rows = []
    for sym in all_symbols:
        t86_row = t86.get(sym, {})
        pe_row = pe.get(sym, {})
        rev_row = revenue.get(sym, {})
        pv_row = price_value.get(sym, {})
        md = margin_detail.get(sym, {})
        rows.append({
            "trade_date": trade_date,
            "symbol": sym,
            "margin_balance": md.get("margin_balance"),
            "margin_limit": md.get("margin_limit"),
            "short_balance": md.get("short_balance"),
            "short_diff": md.get("short_diff"),
            "f_buy": t86_row.get("f_buy"),
            "t_buy": t86_row.get("t_buy"),
            "d_buy": t86_row.get("d_buy"),
            "margin_diff": margin.get(sym),
            "pe": pe_row.get("pe"),
            "dividend_yield": pe_row.get("dividend_yield"),
            "pb_ratio": pe_row.get("pb_ratio"),
            "rev_yoy": rev_row.get("rev_yoy"),
            "rev_mom": rev_row.get("rev_mom"),
            "revenue_ym": rev_row.get("revenue_ym"),
            "source": "twse_official",
        })
        # 【2026-10-14】OpenAPI 價量只有最新交易日；日期不符時 price_value 為空，這時不能把 close/value/volume 以 None 寫進去
        # （會蓋掉 close_backfill 已補好的值，10/9~10/13 就是這樣整批變空）。
        # 【R71】改為逐檔判斷：這一檔沒有價量就不放三個欄位，既有有效值不會被 None 蓋掉。
        if pv_row:
            rows[-1].update({"close_price": pv_row.get("close"), "trading_value": pv_row.get("trading_value"),
                             "trading_volume": pv_row.get("trading_volume")})

    # 分批寫入，避免單次upsert payload過大
    # 【R71】有價量／無價量要分開送：同一批的欄位會取聯集，混在一起時缺欄位的列仍會被寫成 NULL。
    CHUNK = 500
    written = 0
    chunks = [part[i:i + CHUNK] for part in ([r for r in rows if "close_price" in r], [r for r in rows if "close_price" not in r])
              for i in range(0, len(part), CHUNK)]
    for i, chunk in enumerate(chunks):
        try:
            sb.table("twse_market_snapshot").upsert(
                chunk, on_conflict="trade_date,symbol").execute()
            written += len(chunk)
        except Exception as e:
            print(f"[sync_twse_market_snapshot] 第{i + 1}批（{len(chunk)}筆）寫入失敗："
                  f"{type(e).__name__}: {e}")
    print(f"[sync_twse_market_snapshot] {trade_date} 全市場快照同步完成，"
          f"共{written}/{len(rows)}檔（法人{len(t86)}檔／融資{len(margin)}檔／"
          f"本益比{len(pe)}檔／營收{len(revenue)}檔／價量{len(price_value)}檔／價量狀態 {price_status}）")
    return written


def _load_institutional_from_snapshot(sb, stock_code, years):
    """
    【R97續5新增】fetch_institutional_history()的第一層資料來源——先查
    資料庫，查得到就不用打FinMind。回傳格式跟舊版FinMind路徑完全一致
    （index=date的DataFrame，欄位f_buy/t_buy/d_buy/margin_diff），呼叫端
    (_derive_institutional_features等)不用改。

    表剛建立、資料還沒累積夠天數時，這裡查到的筆數會不足，呼叫端
    (fetch_institutional_history)偵測到筆數太少會自動退回FinMind補齊，
    不會讓功能整段掛掉，是漸進式取代，不是一次到位的硬切換。

    【R97續20修復，深度複查抓到的既有bug】原本這裡法人買賣超(f_buy/t_buy/
    d_buy)跟融資融券(margin_diff)都從twse_market_snapshot同一張表讀——
    但實測發現這張表的f_buy/t_buy/d_buy欄位從一開始就沒被真正填值過
    （全市場、所有交易日都是0），只有margin_diff是正確寫入的。因為判斷
    「有沒有資料」只看rows是否非空（不是None就當作有資料），這個表哪怕
    法人欄位全是0，也會被誤判成「查到資料」而回傳假資料，從來沒有真的
    退回FinMind去抓正確的法人數字——這代表fetch_institutional_history
    長期以來，法人買賣超這部分回傳的可能都是全0的假資料，不是真的沒有
    法人買超，是查詢邏輯本身漏接了。

    真正有正確法人資料的表是inst_holding（欄位foreign_buy/trust_buy/
    dealer_buy，實測全市場覆蓋率98%），這裡改成法人資料查inst_holding、
    融資融券資料維持查twse_market_snapshot（它本身是對的，不用動），
    兩邊用交易日對齊合併成同一個DataFrame回傳，維持跟舊版一致的欄位
    契約，呼叫端不用改。
    """
    if sb is None:
        return None
    start_date = (datetime.now(TAIPEI_TZ) - timedelta(days=int(365 * years))).strftime("%Y-%m-%d")
    try:
        _inst_res = (sb.table("inst_holding")
                    .select("date,foreign_buy,trust_buy,dealer_buy")
                    .eq("symbol", stock_code)
                    .gte("date", start_date)
                    .order("date", desc=True)
                    .limit(30)
                    .execute())
        _inst_rows = _inst_res.data or []
        _margin_res = (sb.table("twse_market_snapshot")
                       .select("trade_date,margin_diff")
                       .eq("symbol", stock_code)
                       .gte("trade_date", start_date)
                       .order("trade_date", desc=True)
                       .limit(30)
                       .execute())
        _margin_rows = _margin_res.data or []
        if not _margin_rows:
            # 【2026-10-16】上櫃股不在 twse_market_snapshot：改讀櫃買 OpenAPI 彙整的融資餘額（official_open_data.margin_otc）
            try:
                _om = (sb.table("official_open_data").select("data_date,payload")
                       .eq("dataset", "margin_otc").eq("symbol", stock_code)
                       .gte("data_date", start_date).order("data_date", desc=True).limit(30).execute().data) or []
                for _r in _om:
                    _p = _r.get("payload")
                    if isinstance(_p, str):
                        import json as _json
                        _p = _json.loads(_p)
                    _p = _p or {}
                    if _p.get("margin_diff") is not None:
                        _margin_rows.append({"trade_date": _r["data_date"], "margin_diff": _p["margin_diff"]})
            except Exception:
                pass
        if not _inst_rows and not _margin_rows:
            return None

        inst_df = pd.DataFrame(_inst_rows)
        if not inst_df.empty:
            inst_df = inst_df.rename(columns={"date": "trade_date", "foreign_buy": "f_buy",
                                             "trust_buy": "t_buy", "dealer_buy": "d_buy"})
            inst_df = inst_df.set_index("trade_date")
        margin_df = pd.DataFrame(_margin_rows)
        if not margin_df.empty:
            margin_df = margin_df.set_index("trade_date")

        if inst_df.empty and margin_df.empty:
            return None
        elif inst_df.empty:
            df = margin_df
        elif margin_df.empty:
            df = inst_df
        else:
            df = inst_df.join(margin_df, how="outer")
        return df
    except Exception as e:
        print(f"[_load_institutional_from_snapshot] {stock_code} 查表失敗，"
              f"退回FinMind：{type(e).__name__}: {e}")
        return None


def fetch_twse_dividends():
    """
    【R98續109新增，深層系統檢視P1-2：補齊查X條件的缺口欄位】
    這支函式原本只在dashangdao.py（網頁版）裡，這裡搬進共用模組，讓
    system_scheduler.py（排程端）也能用同一份，補上div_yield（查11用）
    一直是None的缺口。

    用TWSE官方開放資料端點，一次呼叫拿到全市場除權息預告表，不吃FinMind
    額度、不用token。呼叫端建議只呼叫一次（例如排程端用簡單的模組級
    lazy cache包一層），不要每檔股票都各呼叫一次。

    【V160 關鍵修復，原始說明保留】除權息預告表一直抓不到資料，原因跟
    營收/大戶是同一類 bug：端點路徑和欄位名稱都對不上證交所實際的
    API schema。

    錯的地方：
      - URL 少了 `_ALL` 尾碼（`TWT48U` 不是有效端點，`TWT48U_ALL` 才是）
      - 欄位名稱寫的是中文（'股票代號'／'現金股利'／'除權息日期'），
        但這個 openapi 端點實際回傳的是英文欄位：
        Date／Code／Name／Exdividend／StockDividendRatio／
        SubscriptionRatio／CashDividend／SharesOffered 等
    中文欄位在英文回應裡永遠找不到 → item.get(...) 全部回傳空字串／0 →
    畫面上永遠「無日期」，不是資料真的沒有，是根本沒讀到欄位。
    """
    divs = {}
    try:
        res = _SESSION.get("https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL", timeout=5)
        if res.status_code == 200:
            for item in res.json():
                c = str(item.get('Code', '')).strip()
                if len(c) == 4:
                    cash_div = safe_float(item.get('CashDividend', 0))
                    stock_div = safe_float(item.get('StockDividendRatio', 0))
                    divs[c] = {'date': str(item.get('Date', '')).strip(),
                               'cash': cash_div, 'stock': stock_div}
    except Exception as _e:
        print(f"[fetch_twse_dividends-診斷] 抓股利資料失敗：{type(_e).__name__}: {_e}")
        pass
    return divs


def fetch_pe_history(symbol, token, years=3, sb=None):
    """
    【V157新增，R89搬進共用模組】抓取每日本益比／股價淨值比／殖利率
    歷史序列。取代「PE×15合理、PE×20樂觀」的固定倍數——固定倍數對電子股
    （常態PE 25~35）跟傳產股（常態PE 10~15）套同一把尺，會系統性誤判。
    改用「現在的PE落在這檔股票自己歷史分布的第幾百分位」。
    抓不到或樣本不足時，呼叫端會自動退回舊版固定倍數，不會整段功能掛掉。

    【R97續5新增，R97續7修正門檻】sb不為None時，優先查twse_market_snapshot
    表（官方BWIBBU_ALL批次端點每日同步的資料）。門檻從原本≥5改成≥1——
    總指揮官實測抓到：table剛累積1天資料時，≥5這個門檻永遠不滿足，
    每次還是整段退回FinMind，完全沒有加速到，這是原本設計的失誤（percentile
    百分位計算本來就需要≥60筆才會真的算，資料不夠percentile自然是None、
    退回PE_LANDMINE固定倍數備援，這個「優雅降級」下游本來就有，不需要
    在這裡疊加一層「筆數不夠乾脆全部不用」的門檻，那樣反而讓table永遠
    等不到第一次真正被使用的機會）。
    """
    if sb is not None:
        try:
            start_date = (datetime.now(TAIPEI_TZ) - timedelta(days=int(365 * years))).strftime("%Y-%m-%d")
            res = (sb.table("twse_market_snapshot")
                  .select("trade_date,pe,pb_ratio,dividend_yield,source,created_at")   # 後兩欄只供 pe_quality 說明日期
                  .eq("symbol", symbol)
                  .gte("trade_date", start_date)
                  .order("trade_date", desc=True)
                  .limit(1000)
                  .execute())
            rows = res.data or []
            if len(rows) >= 1:
                df = pd.DataFrame(rows)
                df = df.rename(columns={"pe": "PER", "pb_ratio": "PBR"})
                # 查詢取「最新 1000 筆」所以是新到舊；下游以最後一筆當最新值，與 FinMind 路徑一樣要由舊到新
                df = df.sort_values("trade_date").reset_index(drop=True)
                for col in ("PER", "PBR", "dividend_yield"):
                    if col in df.columns:
                        df[col] = pd.to_numeric(df[col], errors="coerce")
                _SNAPSHOT_CACHE_STATS["pe_hit"] += 1
                return df
        except Exception as e:
            print(f"[fetch_pe_history] {symbol} 查twse_market_snapshot失敗，"
                  f"退回FinMind：{type(e).__name__}: {e}")
    _SNAPSHOT_CACHE_STATS["pe_miss"] += 1

    url = 'https://api.finmindtrade.com/api/v4/data'
    start_date = (datetime.now(TAIPEI_TZ) - timedelta(days=int(365 * years))).strftime('%Y-%m-%d')
    params = {'dataset': 'TaiwanStockPER', 'data_id': symbol, 'start_date': start_date}
    if token:
        params['token'] = token
    try:
        payload = _finmind_get(url, params, max_retries=2, timeout=8)
        df = pd.DataFrame(payload.get('data', []))
        if df.empty:
            return None
        for col in ('PER', 'PBR', 'dividend_yield'):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce')
        return df
    except FinMindAPIError as e:
        print(f"[fetch_pe_history-診斷] FinMind抓PE歷史失敗：{type(e).__name__}: {e}")
        return None


def fetch_institutional_history(stock_code, years, token, sb=None):
    """
    【V159新增，R89搬進共用模組】歷史三大法人買賣超+融資融券，各一支API
    call涵蓋整個回測區間（不是一天一call）。三大法人與融資融券資料是證交所
    收盤後當天公告，用在「當天收盤產生訊號」沒有未來函數問題。
    回傳以日期為index的DataFrame，欄位：f_buy, t_buy, d_buy, margin_diff
    （單位：張）。

    【R97續5新增，R97續7修正門檻】sb不為None時，優先查twse_market_snapshot表
    （官方T86+MI_MARGN批次端點每日同步累積的資料）。表剛建立時每天只累積
    1筆，f_5d/f_10d/foreign_buy_streak3這類需要5-10天歷史的特徵會因為
    筆數不足自動留None（_derive_institutional_features本來就對None容忍，
    不會報錯），但f_single/t_single/margin_diff這些「當日」特徵從第一天
    就能用。累積約10個交易日後，這張表就能完全取代FinMind，不用再
    改任何程式碼——純粹隨時間自然過渡。門檻從原本≥3改成≥1——總指揮官
    實測抓到：表只累積1天資料時，≥3這個門檻永遠不滿足，每次還是整段
    退回FinMind，完全沒有加速到，這是原本設計的失誤，混淆了「當日特徵」
    跟「多日特徵」需要的資料深度不一樣這件事，改成「有多少用多少」，
    不是「不夠就整段放棄」。查表失敗才退回原本FinMind路徑。

    【R97獨立排查，見開發歷程.md】總指揮官回報filter_backtest手動測試log
    出現「FinMindAPIError: empty_data: API 回傳成功但 data 為空」，追查
    _finmind_get()的分類邏輯（見該函式docstring）：empty_data代表「該次
    請求HTTP 200+msg=success，但data陣列是空的」，_finmind_get刻意設計
    成empty_data不跨帳號重試（理由寫在_finmind_get docstring：「資料本身
    不存在，換帳號無意義」）。

    這次追查因為log沒有印出是哪一檔股票觸發的，已經先補上stock_code
    （見下面except區塊），下次再發生時可以直接定位。目前無法排除的
    另一種可能：某些FinMind帳號方案對TaiwanStockInstitutionalInvestors
    BuySell這個資料集的歷史回溯深度可能有差異（訪客/低階帳號回溯較短），
    如果剛好第一個嘗試的帳號回溯深度不夠、query的start_date在其可用範圍
    之外，也會呈現「200+空data」而不是明確的權限錯誤，這種情況目前的
    「empty_data不換帳號」設計會誤判成「真的沒資料」而提早放棄。這個
    假設還沒有辦法在這個環境驗證（FinMind API不在這個沙盒的網路白名單
    內），建議下次log出現時，把印出來的stock_code拿去FinMind官網或
    另一組帳號手動查一次，確認是「真的沒資料」還是「這組帳號查不到」。
    """
    if sb is not None:
        snap_df = _load_institutional_from_snapshot(sb, stock_code, years)
        if snap_df is not None and len(snap_df) >= 1:
            _SNAPSHOT_CACHE_STATS["institutional_hit"] += 1
            return snap_df
    _SNAPSHOT_CACHE_STATS["institutional_miss"] += 1

    url = 'https://api.finmindtrade.com/api/v4/data'
    start_date = (datetime.now(TAIPEI_TZ) - timedelta(days=int(365 * years))).strftime('%Y-%m-%d')
    out = pd.DataFrame()
    try:
        params = {'dataset': 'TaiwanStockInstitutionalInvestorsBuySell',
                  'data_id': stock_code, 'start_date': start_date}
        if token:
            params['token'] = token
        payload = _finmind_get(url, params, max_retries=2, timeout=10)
        df = pd.DataFrame(payload.get('data', []))
        if not df.empty:
            df['net'] = (pd.to_numeric(df['buy'], errors='coerce').fillna(0)
                         - pd.to_numeric(df['sell'], errors='coerce').fillna(0)) / 1000.0
            piv = df.pivot_table(index='date', columns='name', values='net', aggfunc='sum')
            out['f_buy'] = piv.get('Foreign_Investor', pd.Series(dtype=float))
            out['t_buy'] = piv.get('Investment_Trust', pd.Series(dtype=float))
            out['d_buy'] = piv.get('Dealer', pd.Series(dtype=float))
    except FinMindAPIError as e:
        print(f"[fetch_institutional_history-診斷] {stock_code} 抓法人買賣超失敗(部分或全部)："
              f"{type(e).__name__}: {e}")
        pass

    try:
        params = {'dataset': 'TaiwanStockMarginPurchaseShortSale',
                  'data_id': stock_code, 'start_date': start_date}
        if token:
            params['token'] = token
        payload = _finmind_get(url, params, max_retries=2, timeout=10)
        mdf = pd.DataFrame(payload.get('data', []))
        if not mdf.empty:
            mdf['margin_diff'] = (pd.to_numeric(mdf.get('MarginPurchaseTodayBalance'), errors='coerce').fillna(0)
                                  - pd.to_numeric(mdf.get('MarginPurchaseYesterdayBalance'), errors='coerce').fillna(0))
            mdf = mdf.set_index('date')
            out = out.join(mdf[['margin_diff']], how='outer') if not out.empty else mdf[['margin_diff']]
    except FinMindAPIError as e:
        print(f"[fetch_institutional_history-診斷] {stock_code} 抓融資增減失敗："
              f"{type(e).__name__}: {e}")
        pass

    if out.empty:
        return None
    # 【R95修復】原本fillna(0.0)把margin_diff的NaN(沒抓到資料)也填成0，
    # 導致無法分辨「真的沒變化」跟「根本沒資料」。margin_diff保留NaN
    # 供呼叫端用pd.notna()判斷，f_buy/t_buy/d_buy維持補0(下游加總安全值)。
    for _c in ('f_buy', 't_buy', 'd_buy'):
        if _c in out.columns:
            out[_c] = out[_c].fillna(0.0)
    return out


def fetch_twse_daily_price_value_snapshot(trade_date_yyyymmdd):
    """
    【R97續9新增，真實資料驗證過】全市場每日收盤價+成交金額，一次回傳，
    取代逐檔打FinMind TaiwanStockPrice（fetch_stock_price_and_value_
    history舊路徑）。

    來源（2026-10-12 起）：openapi.twse.com.tw STOCK_DAY_ALL。原為 www.twse.com.tw/exchangeReport/MI_INDEX（不是openapi.twse.
    com.tw，那邊沒有這份逐檔明細；也不是/rwd/zh/afterTrading/這個路徑，
    那個路徑不存在，之前驗證時踩過這個坑）。

    回傳結構是tables陣列（不是T86那種扁平data/fields），個股逐檔明細
    在其中一個子表裡（實測是32,669筆，同一天有多個子表，指數統計/
    報酬指數等在前面，個股明細筆數最多，這裡用筆數最多來判斷，不寫死
    索引避免TWSE調整子表順序又對不上）。32,669筆裡混了大量ETF/權證，
    用_is_plain_stock_code()過濾（4碼純數字、不00開頭），跟T86同一套
    規則直接沿用。

    【R97續10新增】多抓「成交股數」欄位——CMoney主力偵測法的「成交量>
    5日均量3倍」這個維度需要每日成交量(股數)才能算，之前只留成交金額
    (用在週轉率的分子)，這裡補齊。

    回傳：{symbol: {'close': .., 'trading_value': .., 'trading_volume': ..}}
    """
    # 【2026-10-12】改用證交所 OpenAPI STOCK_DAY_ALL（政府資料開放授權）；原 www MI_INDEX 直連違反使用條款第6條。
    # OpenAPI 只有最新交易日：回應日期與要求日期不同時回空（不誤植日期）。
    # 【R71 實測更正】本函式在 stage_signal（台北 22:00）呼叫時來源「尚未」更新（2026-12-22 的檔案到隔日 05:20 才發布），
    # 當日價量由隔日 05:30 早盤的 close_backfill 補寫。
    # 實證：2026-10-08 收盤價 1,083 檔總和與既有快照完全相同；規則（無收盤價整筆略過、只留一般股票）不變。
    import twse_openapi as _to
    want = f"{trade_date_yyyymmdd[:4]}-{trade_date_yyyymmdd[4:6]}-{trade_date_yyyymmdd[6:8]}"
    out = {}
    try:
        r = requests.get(_to.STOCK_DAY_ALL_URL, headers={"Accept": "application/json"}, timeout=45)
        r.raise_for_status()
        out, info = _to.parse_stock_day_all(_to.loads_lenient(r.text), want, _is_plain_stock_code)
        if "date_mismatch" in info:
            print(f"[fetch_twse_daily_price_value_snapshot] OpenAPI 資料日期 {info['date_mismatch']} 與要求的 {want} 不同，"
                  f"本次不寫入價量（避免誤植日期）")
    except Exception as e:
        print(f"[fetch_twse_daily_price_value_snapshot] 抓取失敗：{type(e).__name__}: {e}")
    return out


def _load_price_value_from_snapshot(sb, stock_code, days_back):
    """
    【R97續9新增】fetch_stock_price_and_value_history()的第一層資料
    來源——查twse_market_snapshot表裡累積的close/trading_value欄位。
    表剛開始同步時每天只累積1筆，近10天週轉率這類需要多天加總的計算
    會因為筆數不足而不準，這是跟法人/PE/營收同一種漸進式過渡——累積
    夠天數後自動變準，不用改任何程式碼。

    回傳DataFrame[close, trading_money]（欄位名沿用舊版FinMind路徑的
    命名，呼叫端compute_interval_turnover不用改），按日期新到舊排序，
    或None（查無資料/查詢失敗）。
    """
    if sb is None:
        return None
    start_date = (datetime.now(TAIPEI_TZ) - timedelta(days=days_back + 10)).strftime("%Y-%m-%d")
    try:
        res = (sb.table("twse_market_snapshot")
              .select("trade_date,close_price,trading_value")
              .eq("symbol", stock_code)
              .gte("trade_date", start_date)
              .not_.is_("close_price", "null")
              .order("trade_date", desc=True)
              .limit(days_back + 5)
              .execute())
        rows = res.data or []
        if not rows:
            return None
        df = pd.DataFrame(rows)
        df = df.rename(columns={"close_price": "close", "trading_value": "trading_money"})
        df["close"] = pd.to_numeric(df["close"], errors="coerce")
        df["trading_money"] = pd.to_numeric(df["trading_money"], errors="coerce")
        df = df.dropna(subset=["close"])
        if df.empty:
            return None
        return df[["trade_date", "close", "trading_money"]].set_index("trade_date")
    except Exception as e:
        print(f"[_load_price_value_from_snapshot] {stock_code} 查表失敗，"
              f"退回FinMind：{type(e).__name__}: {e}")
        return None


def _load_institutional_summary_for_smart_money(sb, stock_code, days_back=5):
    """
    【R97續15新增，主力偵測收斂用】讀近N日三大法人買賣超(外資/投信/自營)，
    供主力偵測面板的「籌碼確認」濾網使用。

    回傳 dict：{
      "inst_net_5d": 近N日三大法人淨買超合計(張，可正可負),
      "foreign_streak": 外資從最近一天往回算連續買超天數,
      "trust_streak": 投信連續買超天數,
    }
    任何一段查不到就給None/0，呼叫端自己判斷（不編造）。

    【R97續20修復，深度複查抓到的兩個既有bug】
    1. 這個函式原本跟_load_institutional_from_snapshot()同名——Python
       後定義覆蓋前定義，導致fetch_institutional_history()（供戰卡法人
       資料顯示用，預期拿到DataFrame）意外呼叫到這個函式（回傳dict），
       型別完全對不上，下游極可能直接壞掉。這裡改名徹底切開兩者，各自
       獨立維護，不再互相覆蓋。
    2. 原本讀twse_market_snapshot的f_buy/t_buy/d_buy——這幾個欄位全市場
       從未被真正填值過(全部是0)，導致主力偵測的「法人濾網」形同虛設。
       改讀真正有資料的inst_holding表(全市場覆蓋率98%)。
    """
    out = {"inst_net_5d": None, "foreign_streak": 0, "trust_streak": 0}
    if sb is None:
        return out
    start_date = (datetime.now(TAIPEI_TZ) - timedelta(days=days_back + 12)).strftime("%Y-%m-%d")
    try:
        res = (sb.table("inst_holding")
              .select("date,foreign_buy,trust_buy,dealer_buy")
              .eq("symbol", stock_code)
              .gte("date", start_date)
              .order("date", desc=True)
              .limit(days_back + 5)
              .execute())
        rows = res.data or []
        if not rows:
            return out
        # 新到舊（query已經desc，但保險起見再排一次）
        rows = sorted(rows, key=lambda r: r.get("date", ""), reverse=True)

        # 【R76】最新一筆超過 12 個日曆天（涵蓋春節）就是過舊，不當成目前的法人狀態
        if str(rows[0].get("date", ""))[:10] < (datetime.now(TAIPEI_TZ) - timedelta(days=12)).strftime("%Y-%m-%d"):
            return out

        def _num(v):
            try:
                return float(v) if v is not None else 0.0
            except (ValueError, TypeError):
                return 0.0

        # 【R76】任何一天任何一類缺值，合計就是未知（None），不把缺值當 0
        cells = [r.get(k) for r in rows[:days_back] for k in ("foreign_buy", "trust_buy", "dealer_buy")]
        if all(v is not None for v in cells):
            out["inst_net_5d"] = round(sum(_num(v) for v in cells), 1)

        # 連買天數：從最近一天往回，foreign_buy(或trust_buy)連續為正的天數
        f_streak = 0
        for r in rows:
            if _num(r.get("foreign_buy")) > 0:
                f_streak += 1
            else:
                break
        t_streak = 0
        for r in rows:
            if _num(r.get("trust_buy")) > 0:
                t_streak += 1
            else:
                break
        out["foreign_streak"] = f_streak
        out["trust_streak"] = t_streak
        return out
    except Exception as e:
        print(f"[_load_institutional_summary_for_smart_money] {stock_code} 查表失敗："
              f"{type(e).__name__}: {e}")
        return out


def fetch_twse_monthly_revenue_snapshot():
    """
    【R97續6新增】上市公司月營收全市場一次回傳，取代逐檔打FinMind
    TaiwanStockMonthRevenue。來源：openapi.twse.com.tw/v1/opendata/
    t187ap05_L，真實測試約1000+筆（上市公司範圍，跟現有1074檔掃描池
    量級吻合，注意不是t187ap05_P——那支是「公開發行公司」範圍更廣，
    含非上市公司，不是我們要的）。

    這支端點只回「最新一期已公告」的快照，沒有date參數可以回溯——歷史
    深度一樣由twse_market_snapshot表逐日累積達成，跟法人/融資/PE三支
    是同一個模式。

    另外這支端點很佛心，年增率/月增率官方已經算好，不用像FinMind路徑
    那樣自己抓兩期營收再手算年增/月增。

    回傳：{symbol: {'rev_yoy':.., 'rev_mom':.., 'revenue_ym':..}}
    revenue_ym是'YYYYMM'（西元），供比對用；rev_yoy/rev_mom是百分比數字。
    """
    url = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"
    out = {}
    try:
        r = requests.get(url, headers=_TWSE_HEADERS, timeout=20)
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, list):
            print("[fetch_twse_monthly_revenue_snapshot] 回傳格式非預期(不是list)，略過")
            return out
        for row in data:
            code = str(row.get("公司代號", "")).strip()
            if not _is_plain_stock_code(code):
                continue

            def _f(v):
                try:
                    s = str(v).strip()
                    if s in ("", "-", "－"):
                        return None
                    return float(s.replace(",", ""))
                except (ValueError, TypeError):
                    return None
            rev_yoy = _f(row.get("營業收入-去年同月增減(%)"))
            rev_mom = _f(row.get("營業收入-上月比較增減(%)"))
            if rev_yoy is None and rev_mom is None:
                continue
            # 「資料年月」是民國年格式（如11506=民國115年6月），轉西元
            roc_ym = str(row.get("資料年月", "")).strip()
            revenue_ym = None
            if len(roc_ym) >= 5:
                try:
                    roc_year = int(roc_ym[:-2])
                    month = int(roc_ym[-2:])
                    revenue_ym = f"{roc_year + 1911}{month:02d}"
                except ValueError:
                    pass
            out[code] = {"rev_yoy": rev_yoy, "rev_mom": rev_mom, "revenue_ym": revenue_ym}
    except Exception as e:
        print(f"[fetch_twse_monthly_revenue_snapshot] 抓取失敗：{type(e).__name__}: {e}")
    return out


def _load_revenue_from_snapshot(sb, stock_code, years):
    """
    【R97續6新增】fetch_revenue_history_lagged()的第一層資料來源——查
    twse_market_snapshot表裡累積的rev_yoy/rev_mom。這裡不需要重算揭露
    延遲（disclosure_buffer_days那套邏輯）：因為這張表是「排程當天同步
    當時TWSE官方已經公告的最新一期」，寫入這張表的當下就代表這筆資料
    在trade_date這天已經是公開資訊，trade_date本身就是安全的available_
    date，不會有偷看未來的問題——這跟FinMind那條路徑「抓到整段歷史，
    要自己往後推N天才能用」是不同性質的安全機制，但保護的是同一件事。

    回傳DataFrame[available_date, yoy, mom]，跟原本FinMind路徑格式一致。
    """
    if sb is None:
        return None
    start_date = (datetime.now(TAIPEI_TZ) - timedelta(days=int(365 * years))).strftime("%Y-%m-%d")
    try:
        res = (sb.table("twse_market_snapshot")
              .select("trade_date,rev_yoy,rev_mom")
              .eq("symbol", stock_code)
              .gte("trade_date", start_date)
              .not_.is_("rev_yoy", "null")
              .order("trade_date", desc=True)
              .limit(60)
              .execute())
        rows = res.data or []
        if not rows:
            return None
        df = pd.DataFrame(rows)
        df["available_date"] = pd.to_datetime(df["trade_date"])
        df = df.rename(columns={"rev_yoy": "yoy", "rev_mom": "mom"})
        return df[["available_date", "yoy", "mom"]]
    except Exception as e:
        print(f"[_load_revenue_from_snapshot] {stock_code} 查表失敗，"
              f"退回FinMind：{type(e).__name__}: {e}")
        return None


def fetch_revenue_history_lagged(stock_code, years, token, disclosure_buffer_days=10, sb=None):
    """
    【R89搬進共用模組，原本有@st.cache_data(ttl=21600)，搬進來後拿掉這個
    裝飾器——core.py沒有streamlit可用，快取交給呼叫端自己決定要不要包】
    歷史月營收年增率+月增率，處理揭露延遲避免未來函數。台灣上市櫃公司
    月營收依規定要在次月10日前公告，把每一期營收的「可用日」設定為
    revenue_month最後一天 + disclosure_buffer_days（預設10天）的保守估計，
    在那天之前，回測時該股票的rev_yoy/rev_mom一律視為None（未公佈），
    不會偷看未來。

    回傳：DataFrame[available_date, yoy, mom]，用merge_asof對齊到訊號日期
    使用（見_lookup_lagged_revenue）。

    【R97續6新增】sb不為None時，優先查twse_market_snapshot表（官方
    t187ap05_L批次端點每日同步累積的資料，這裡不需要另外算揭露延遲，
    見_load_revenue_from_snapshot的說明）。查到足夠筆數(≥1)才用；
    查不到或sb為None則退回原本的FinMind路徑，行為完全不變。
    """
    if sb is not None:
        snap_df = _load_revenue_from_snapshot(sb, stock_code, years)
        if snap_df is not None and len(snap_df) >= 1:
            _SNAPSHOT_CACHE_STATS["revenue_hit"] += 1
            return snap_df
    _SNAPSHOT_CACHE_STATS["revenue_miss"] += 1

    url = 'https://api.finmindtrade.com/api/v4/data'
    start_date = (datetime.now(TAIPEI_TZ) - timedelta(days=int(365 * years) + 400)).strftime('%Y-%m-%d')
    try:
        params = {'dataset': 'TaiwanStockMonthRevenue', 'data_id': stock_code, 'start_date': start_date}
        if token:
            params['token'] = token
        payload = _finmind_get(url, params, max_retries=2, timeout=10)
        df = pd.DataFrame(payload.get('data', []))
        if df.empty or 'revenue' not in df.columns:
            return None
        df['revenue'] = pd.to_numeric(df['revenue'], errors='coerce')
        df['revenue_year'] = pd.to_numeric(df.get('revenue_year'), errors='coerce')
        df['revenue_month'] = pd.to_numeric(df.get('revenue_month'), errors='coerce')
        df = df.dropna(subset=['revenue', 'revenue_year', 'revenue_month'])
        if df.empty:
            return None
        df = df.sort_values(['revenue_year', 'revenue_month'])
        df = df.drop_duplicates(subset=['revenue_year', 'revenue_month'], keep='last')

        by_ym = {(int(r['revenue_year']), int(r['revenue_month'])): float(r['revenue'])
                 for _, r in df.iterrows()}

        rows = []
        for _, r in df.iterrows():
            y, m, cur = int(r['revenue_year']), int(r['revenue_month']), float(r['revenue'])
            prev_y, prev_m = (y - 1, 12) if m == 1 else (y, m - 1)
            prev_rev = by_ym.get((prev_y, prev_m))
            last_year_rev = by_ym.get((y - 1, m))
            mom = (cur - prev_rev) / prev_rev * 100 if prev_rev else None
            yoy = (cur - last_year_rev) / last_year_rev * 100 if last_year_rev else None
            if mom is None and yoy is None:
                continue
            rows.append({'revenue_year': y, 'revenue_month': m, 'yoy': yoy, 'mom': mom})

        if not rows:
            return None
        out = pd.DataFrame(rows)
        out['period_end'] = pd.to_datetime(
            out['revenue_year'].astype(int).astype(str) + '-' + out['revenue_month'].astype(int).astype(str) + '-01'
        ) + pd.offsets.MonthEnd(0)
        out['available_date'] = out['period_end'] + pd.Timedelta(days=disclosure_buffer_days)
        out = out.sort_values('available_date')[['available_date', 'yoy', 'mom']].reset_index(drop=True)
        return out
    except FinMindAPIError as e:
        print(f"[fetch_revenue_history_lagged-診斷] FinMind抓營收歷史失敗：{type(e).__name__}: {e}")
        return None
    except Exception as e:
        print(f"[fetch_revenue_history_lagged-診斷] 非預期例外：{type(e).__name__}: {e}")
        return None


def fetch_taiex_ma20_bull_status():
    """
    【R98續2新增，總指揮官指示：處理TWII 20MA殘餘風險】原本stage_gate()的
    twii_bull(大盤是否站上20日均線)完全靠yfinance ^TWII單一資料源、無備援，
    是Finnhub整合那輪修完SOX/TSM後仍未處理的殘餘風險。

    這裡改用FinMind的TaiwanStockTotalReturnIndex(data_id=TAIEX)當主要
    資料源——這是系統本來就深度整合的正式API(多組token輪替、_finmind_get
    內建重試)，不像yfinance/Yahoo那樣有共享IP被限流的問題，是比「換一個
    也可能被限流的資料源」更根本的解法。token輪替由_finmind_get()內部
    自動處理，這裡不用外部傳token（比照系統既有慣例，見compute_full_
    signal_for等呼叫端的一致做法）。

    【誠實揭露】TaiwanStockTotalReturnIndex是「報酬指數」(含息)不是原始
    「加權指數」(價格指數，不含息)，兩者數值與日漲跌幅會有些微差異(除息日
    附近差異較明顯，平常差異很小)。用來判斷「是否站上20日均線」這種級距式
    判斷，這個差異可以接受——這裡如實記錄這個近似，不假裝是精確的原始加權
    指數。

    回傳True/False/None。抓不到資料或分析失敗時回傳None，呼叫端(stage_gate)
    據此決定要不要退回yfinance備援。
    """
    try:
        start_date = (datetime.now(TAIPEI_TZ) - timedelta(days=45)).strftime("%Y-%m-%d")
        url = "https://api.finmindtrade.com/api/v4/data"
        params = {"dataset": "TaiwanStockTotalReturnIndex", "data_id": "TAIEX",
                  "start_date": start_date}
        payload = _finmind_get(url, params, max_retries=2, timeout=8)
        df = pd.DataFrame(payload.get("data", []))
        if df.empty:
            return None
        # 【防禦性解析】FinMind不同資料集的數值欄位命名不完全一致，這裡依序
        # 嘗試常見欄位名，找不到任何一個就誠實回傳None，不要亂猜欄位硬湊。
        _price_col = None
        for _candidate in ("price", "TAIEX", "index_value", "close"):
            if _candidate in df.columns:
                _price_col = _candidate
                break
        if _price_col is None:
            print(f"[fetch_taiex_ma20_bull_status-診斷] 找不到已知的價格欄位，"
                  f"實際欄位：{list(df.columns)}")
            return None
        df = df.sort_values("date")
        series = df[_price_col].astype(float)
        if len(series) < 20:
            return None
        ma20 = float(series.tail(20).mean())
        current = float(series.iloc[-1])
        return current >= ma20
    except FinMindAPIError as e:
        print(f"[fetch_taiex_ma20_bull_status-診斷] FinMind查詢失敗：{type(e).__name__}: {e}")
        return None
    except Exception as e:
        print(f"[fetch_taiex_ma20_bull_status-診斷] 非預期例外：{type(e).__name__}: {e}")
        return None


def fetch_finnhub_quote(symbol, token, timeout=5):
    """
    【R98續新增，總指揮官指示：隔夜總經HUD最徹底解法，改用有API key的正式
    資料源，不再受Streamlit Cloud共享IP被Yahoo限流影響】

    背景（已上網查證）：yfinance在Streamlit Cloud上的問題根因是Yahoo Finance
    對免費/無金鑰API的請求做IP層級限流（2024/11起約每小時360次上限），
    Streamlit Cloud多個使用者共用少數出口IP，很快就會撞到——這是yfinance
    的已知普遍問題，不是本系統的邏輯錯誤。改用Finnhub（免費金鑰、60次/分鐘，
    金鑰綁定帳號而非IP，不受共享IP拖累）當新的最優先層。

    這支函式是最底層的單一股票/ETF報價查詢，回傳跟Finnhub官方/quote端點
    原始格式一致的dict：{c:現價, d:漲跌點數, dp:漲跌%, h:當日高, l:當日低,
    o:開盤, pc:前收, ok:bool, error:失敗原因}。查詢失敗、token未設定、或該
    symbol不支援(Finnhub免費版不含指數代號如^GSPC，需要用ETF代理，見呼叫端
    的symbol對照表)時，回傳{"ok": False, "error": "..."}，呼叫端據此決定
    要不要往下一層(yfinance)降級，不會假裝有資料。

    【R98續2新增，總指揮官指示：診斷加強】原本失敗只印到stdout（GitHub
    Actions的log因為網路白名單限制，事後查不到），現在額外回傳error欄位，
    呼叫端(stage_gate)可以把這個原因寫進data_source_health_log的note，
    直接從Supabase查得到真正的失敗原因，不用依賴查不到的Actions log。

    注意：這支只吃「股票/ETF」型的symbol(如AAPL、QQQ、TSM)，不吃外匯——
    外匯請用fetch_yf_forex_quote()（Finnhub免費版不支援外匯端點）。
    """
    if not token:
        return {"ok": False, "error": "token為空字串（FINNHUB_TOKEN這個secret可能沒設定，"
                                       "或設定了但這個執行環境沒讀到）"}
    try:
        resp = _SESSION.get(
            "https://finnhub.io/api/v1/quote",
            params={"symbol": symbol, "token": token},
            timeout=timeout,
        )
        _status = resp.status_code
        if _status == 401:
            return {"ok": False, "error": f"HTTP 401未授權，token本身可能無效或打錯"}
        if _status == 403:
            return {"ok": False, "error": f"HTTP 403拒絕存取，可能是免費版不支援這個symbol/端點"}
        if _status == 429:
            return {"ok": False, "error": f"HTTP 429，Finnhub本身也限流了（免費版60次/分鐘上限）"}
        resp.raise_for_status()
        data = resp.json()
        # Finnhub查不到的symbol會回傳c=0且其餘欄位也是0，不是HTTP錯誤，
        # 要額外判斷，不能只看HTTP status code就當作成功。
        if not data or data.get("c") in (None, 0):
            return {"ok": False, "error": f"HTTP {_status}成功但c欄位是0/None，"
                                          f"原始回應：{str(data)[:150]}"}
        return {
            "c": float(data.get("c", 0)), "d": float(data.get("d", 0) or 0),
            "dp": float(data.get("dp", 0) or 0), "h": float(data.get("h", 0) or 0),
            "l": float(data.get("l", 0) or 0), "o": float(data.get("o", 0) or 0),
            "pc": float(data.get("pc", 0) or 0), "ok": True,
            # 【人工閱讀測試修復】Finnhub回傳的t=最後成交時間(Unix秒)，給HUD判斷
            # 「這是美股哪一天的資料」；沒有就是0，呼叫端不得拿查詢日期頂替。
            "t": int(data.get("t", 0) or 0),
        }
    except Exception as e:
        _err = f"{type(e).__name__}: {_scrub_secrets(e)[:150]}"
        print(f"[fetch_finnhub_quote-診斷] {symbol} 查詢失敗：{_err}")
        return {"ok": False, "error": _err}


def _scrub_secrets(text):
    """【2026-10-15】把例外訊息裡網址帶的 token=/apikey= 值遮掉再寫日誌或資料庫。
    requests 的 HTTPError 訊息會原樣帶出完整網址（含查詢字串金鑰），
    Streamlit 日誌與 data_source_health_log 都不得出現憑證（CLAUDE.md 常設規則）。"""
    import re as _re
    return _re.sub(r'(?i)((?:token|apikey|api_key|secret)=)[^&\s\'"]+', r'\1***', str(text))


def fetch_yf_forex_quote(base, quote, timeout=8):
    """【2026-10-16】外匯報價改走 yfinance（如 USD/TWD → TWD=X）。
    原本的 Finnhub /forex/candle 端點在免費方案一律回 403，每次都白白浪費一次呼叫
    並在資料源異常紀錄留下假失敗，已整個移除。回傳格式與 fetch_finnhub_quote 對齊
    （ok、c、pc、dp、d），查不到回 {"ok": False, "error": ...}，不會假裝有資料。"""
    sym = f"{quote}=X" if base == "USD" else f"{base}{quote}=X"
    try:
        tk = yf.Ticker(sym, session=_SESSION)
        hist = tk.history(period="7d", interval="1d", timeout=timeout, auto_adjust=False)  # 報價：外匯即時報價用看盤實際價
        closes = [float(x) for x in hist["Close"].dropna().tolist()] if hist is not None and len(hist) else []
        if len(closes) < 2:
            return {"ok": False, "error": f"yfinance {sym} 近7日收盤不足2筆"}
        cur, prev = closes[-1], closes[-2]
        if cur <= 0 or prev <= 0:
            return {"ok": False, "error": f"yfinance {sym} 收盤價異常（{cur}/{prev}）"}
        pct = (cur - prev) / prev * 100
        return {"c": cur, "pc": prev, "dp": round(pct, 2), "d": round(cur - prev, 4), "ok": True}
    except Exception as e:
        print(f"[fetch_yf_forex_quote-診斷] {base}/{quote} 查詢失敗：{type(e).__name__}: {_scrub_secrets(e)[:150]}")
        return {"ok": False, "error": f"{type(e).__name__}: {_scrub_secrets(e)[:150]}"}


def _mops_quarter_dates(year_roc, season):
    """
    【R98續20新增】從民國年+季別算出「季底日期」跟「公告截止日估計值」。
    公告截止日是關鍵——TWSE規定Q1/Q2/Q3財報要在季底後45天內公告，Q4/年報
    要在隔年3月31日前公告，回測時必須用這個日期而不是季底日判斷「這天
    當下市場是否已經看得到這份財報」，否則會有look-ahead bias(用未來
    才公告的資料判斷過去的訊號)。這裡刻意抓保守值(45天/3月31日)，實際
    公告日可能更早，寧可保守晚一點才承認「這季資料已知」，也不要提早
    誤判。
    """
    year_ad = year_roc + 1911
    season_end = {1: (year_ad, 3, 31), 2: (year_ad, 6, 30),
                  3: (year_ad, 9, 30), 4: (year_ad, 12, 31)}[season]
    quarter_end = date(*season_end)
    if season == 4:
        disclosure_est = date(year_ad + 1, 3, 31)
    else:
        disclosure_est = quarter_end + timedelta(days=45)
    return quarter_end, disclosure_est


def fetch_latest_real_eps(symbol, sb, as_of_date=None):
    """
    【R98續35新增，總指揮官指示：方案A——估值模型改用真實EPS】從
    mops_financial_snapshot撈這檔股票「在as_of_date當下已經公告的最新
    一季」的真實EPS，取代compute_valuation_models()原本用「現價÷本益比」
    反推的估算值。

    重點1：EPS是「單季」數字，本益比法要的是「近四季合計EPS(TTM,
    trailing twelve months)」才對得上市場慣例的本益比定義——所以這裡
    撈最近已公告的最多4季加總，不是只拿最新一季(只拿一季會讓合理價
    大約只有實際的1/4，嚴重低估)。撈不到完整4季時，回傳目前有的季數
    +實際加總值+一個is_ttm_complete旗標，讓呼叫端知道這是不完整的TTM
    (例如只有2季)，可以自己決定要不要用、或在UI標示「資料只有N季」。

    重點2：as_of_date預設None=用今天，但保留這個參數是為了未來回測用
    (回測某個歷史日期時，只能用「那個日期當下已公告」的財報，用
    disclosure_date_est<=as_of_date過濾，避免look-ahead bias)。

    回傳 dict {'ttm_eps', 'seasons_used', 'is_ttm_complete', 'latest_single_eps'}
    或 None(完全查不到/sb未連線)。
    """
    if sb is None:
        return None
    try:
        _as_of = as_of_date or datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d')
        # disclosure_date_est<=as_of：只拿「這個日期當下已經公告」的財報。
        # 依quarter_end_date新到舊排序，最多拿4季(TTM)。
        res = (sb.table("mops_financial_snapshot")
               .select("year_roc,season,eps,quarter_end_date,disclosure_date_est")
               .eq("symbol", symbol)
               .lte("disclosure_date_est", _as_of)
               .order("quarter_end_date", desc=True)
               .limit(12).execute())
        rows = []
        for r in res.data or []:
            if r.get('eps') is None or not r.get('disclosure_date_est'):
                continue
            if int(r['season']) == 4:
                _, floor = _mops_quarter_dates(int(r['year_roc']), 4)
                if str(_as_of)[:10] < floor.isoformat():
                    continue
            if str(r['disclosure_date_est'])[:10] <= str(_as_of)[:10]:
                rows.append(r)
        from mops_eps_basis import ttm_from_rows
        return ttm_from_rows(rows)
    except Exception as e:
        print(f"[fetch_latest_real_eps-診斷] {symbol} 查詢失敗：{type(e).__name__}: {e}")
        return None


# 【R98續121新增，總指揮官指示對永豐金Shioaji連線做常駐快取，直接動工
# 不再等真實計時log(部署延遲導致log遲遲拿不到最新版輸出)】用官方文件
# 建議的「keep-alive一個session重複使用」做法，取代原本每次呼叫都
# login→logout的模式，省掉文件所述約30秒的login(含合約下載)成本。
#
# 【設計鐵律遵守方式】這個檔案開頭明講「絕對不能import streamlit」，
# 但R95已經開過一次安全先例(get_threshold()那段)：模組頂層用try/except
# 安全引入，排程環境(GitHub Actions沒裝streamlit套件)會ImportError、
# st設成None，不影響排程正常運作。這裡沿用同一個st變數，st.cache_
# resource只在st不是None時才定義成真正的裝飾器函式，st是None時這個
# 名字乾脆不存在——呼叫端(fetch_shioaji_snapshot)一律先判斷
# `st is not None`才會用到這個函式，排程環境的程式碼路徑完全不會碰到
# 它，不會有NameError風險。
#
# 【連線失效處理】st.cache_resource預設沒有ttl，會一直存活到容器重啟
# 或被明確.clear()——如果連線因為閒置逾時或伺服器端斷線而失效，
# fetch_shioaji_snapshot()裡有對應的「查詢失敗就清快取重登入一次」
# 重試機制，不是這裡的責任。
#
# 【已知取捨，總指揮官需知悉】不再logout代表連線會一直保持開啟直到
# 容器重啟——Shioaji官方文件提到同一person_id最多5個並行連線，只要
# 這個web app容器不無限增生(Streamlit Community Cloud單一app本來就是
# 單一容器常駐，不會無限增生實例)，正常使用下不會撞到這個上限；但如果
# 未來total commander還有其他地方(例如另一支獨立程式)也在用同一組
# api_key常駐連線，5個上限要留意加總數量。
if st is not None:
    @st.cache_resource(show_spinner=False)
    def _get_cached_shioaji_connection(api_key, secret_key):
        import shioaji as sj
        api = sj.Shioaji(simulation=False)
        api.login(api_key=api_key, secret_key=secret_key, subscribe_trade=False)
        return api
else:
    _get_cached_shioaji_connection = None


TAIEX_SYMBOL = "t00"
_TAIEX_SHIOAJI_CODES = {"001", "IX0001", "TSE001"}


def shioaji_change_pt(change_price, change_rate):
    """漲跌點數：大小＝|change_price|，正負＝change_rate 的正負；任一缺值回 None。純函式。"""
    try:
        if change_price is None or change_rate is None:
            return None
        mag = abs(float(change_price))
        rate = float(change_rate)
    except (TypeError, ValueError):
        return None
    return -mag if rate < 0 else (mag if rate > 0 else 0.0)


def shioaji_book(price, volume):
    """最佳一檔 → [(價, 量)]；價格缺或 ≤0（例如漲跌停一側無委託）回 []。純函式。"""
    try:
        p = float(price)
    except (TypeError, ValueError):
        return []
    if p <= 0:
        return []
    try:
        v = float(volume or 0)
    except (TypeError, ValueError):
        v = 0.0
    return [(p, v)]


def _shioaji_taiex_contract(api):
    """加權指數合約：新版 SDK 用代碼 IX0001（api.contracts.get），舊版用 Contracts.Indexs.TSE['001']／.TSE001。依序嘗試，都失敗回 None。"""
    tries = (lambda: api.contracts.get("IX0001"),
             lambda: api.Contracts.Indexs.TSE["IX0001"],
             lambda: api.Contracts.Indexs.TSE["001"],
             lambda: api.Contracts.Indexs.TSE.TSE001)
    for t in tries:
        try:
            c = t()
            if c is not None:
                return c
        except Exception:
            continue
    print("[永豐金Shioaji-診斷] 找不到加權指數合約（IX0001／001）")
    return None


def fetch_shioaji_snapshot(symbols, api_key, secret_key, timeout=15):
    """
    ══════════════════════════════════════════════════════════════════
    🛑 安全死規則（違反其中任何一條都是嚴重事故，不容妥協）🛑
    ══════════════════════════════════════════════════════════════════
    這支函式、以及往後任何呼叫這支函式的地方，永遠：
      1. 不呼叫 api.activate_ca()——不啟用CA電子憑證
      2. 不呼叫 api.place_order() / update_order() / cancel_order()
      3. 不下載/不讀取任何 .pfx 憑證檔案
    這三條有專門的自動化守門腳本check_shioaji_safety.py，任何改動這
    支函式前後都要跑一次確認沒有違反(依三條開發鐵律規則三新增的第四項
    檢查工具)。這是總指揮官明確要求「只要查詢、絕對不要下單功能」的
    技術落實——沒有CA憑證，place_order等函式即使被誤呼叫也送不出真單，
    這是結構性保證，不是靠自我克制。
    ══════════════════════════════════════════════════════════════════

    【R98續29新增，總指揮官方向：永豐金補位TWSE MIS查不到的即時報價】
    用永豐金Shioaji的api.snapshots()——單次REST風格查詢，不是持續訂閱
    (訂閱式即時行情需要常駐程式，跟我們GitHub Actions/Streamlit Cloud
    的架構不相容，且總指揮官確認實際使用習慣是「一小時看幾次」而非
    連續盯盤，snapshot這種on-demand查詢完全在合理使用範圍內，不是
    官方「請勿以輪詢取代即時行情」那條規範想擋的用法)。

    每次呼叫都是完整的login→snapshot→logout流程（不快取連線）——這是
    這版的已知取捨：GitHub Actions每次執行都是全新行程，本來就無法
    跨行程保留連線；Streamlit Cloud雖然是常駐行程理論上可以只login一次
    重複使用，但這版先用最簡單、最不容易出錯的「每次都完整走一輪」
    寫法交付，效能優化(用st.cache_resource快取已登入的連線，省掉重複
    login的合約下載時間，官方文件提到約需30秒)留給下一輪視實際使用
    情況再決定要不要做。

    【R98續121新增，總指揮官指示直接動工，不再等真實計時log】上面這段
    是R98續29寫的舊說明，這輪已經把「留給下一輪」的優化做掉了——見下面
    _get_cached_shioaji_connection()的說明。Streamlit網頁環境(st不是
    None)會用連線快取；GitHub Actions排程環境(st是None，這個檔案開頭
    的設計鐵律決定的try/except安全隔離)維持原本每次都重新login→logout
    的簡單流程不變，理由：排程每次stage呼叫本來就是全新process，沒有
    "下次呼叫沿用"這件事，快取在這裡沒有意義、反而多一層複雜度風險。

    symbols: 股票代號字串list，例如['2330', '2303']
    回傳 {symbol: {price, change_pct, volume, open, high, low, time}}，
    查不到的股票不會出現在結果裡，不編造。整批失敗(登入失敗/套件沒裝好
    等)回傳空dict。prev_close故意不提供——Shioaji snapshot本身沒有直接
    的prev_close/reference欄位，要從change_price/change_type反推容易
    搞錯正負號方向，寧可不提供，也不要提供一個可能錯的數字。
    """
    try:
        import shioaji as sj
    except ImportError as e:
        print(f"[永豐金Shioaji-診斷] shioaji套件未安裝：{e}")
        return {}

    results = {}
    api = None
    _persistent_mode = st is not None
    # 【R98續119新增，總指揮官反映render_portfolio_quickview曾經耗時
    # 21.4秒，追查後發現函式自己的docstring早就寫過「官方文件login約需
    # 30秒下載合約資料」，但從來沒有真的量過這個環境下的實際數字，只能
    # 引用文件、沒有真實log可查。這裡加建立連線/查contract/snapshots
    # 三段式計時，純粹加時間戳print，沒有改動任何Shioaji呼叫本身的邏輯
    # 或參數。
    _t0 = time.time()
    _timing = {}
    try:
        _t1 = time.time()
        if _persistent_mode:
            # 【R98續121新增】st.cache_resource確保同一個Streamlit Cloud
            # 容器生命週期內，同一組api_key/secret_key只登入一次(含合約
            # 下載)，之後所有呼叫都重複使用同一個已登入的api物件——這是
            # 官方文件建議的用法(持續keep-alive一個session)，也剛好省掉
            # 我們原本「每次都完整login→logout」多付的成本。
            api = _get_cached_shioaji_connection(api_key, secret_key)
            _timing['取得連線(冷啟動login或沿用快取)'] = round(time.time() - _t1, 2)
        else:
            # simulation=False：正式環境，拿真實市場報價(不是模擬資料)。
            # 這裡的「正式環境」只影響「查到的報價是不是真的」，跟會不會
            # 下單完全無關——下單與否只由「有沒有呼叫activate_ca+place_
            # order」決定，這支函式從頭到尾都不會呼叫那兩個函式。
            api = sj.Shioaji(simulation=False)
            # 【R98續29修復，真實環境實測抓到的版本落差】原本寫的login()
            # 帶了fetch_contract=True/contracts_timeout兩個參數，是根據
            # 較舊版本教學文章寫的——實際用GitHub Actions+總指揮官真實
            # Key測試，直接TypeError：目前安裝的shioaji 1.7.4版本，
            # login()簽名是(api_key, secret_key, subscribe_trade=True,
            # receive_window=30000, force_refresh=False)，根本沒有這兩
            # 個參數，合約資料在這個版本是login()內部同步處理好的，不
            # 需要另外等待/設定逾時。subscribe_trade=False：我們只查
            # 行情，不需要訂閱委託回報，關掉省一點不必要的連線負擔。
            api.login(api_key=api_key, secret_key=secret_key, subscribe_trade=False)
            _timing['login(含合約下載)'] = round(time.time() - _t1, 2)

        def _query_contracts_and_snapshots(_api):
            _contracts = []
            for sym in symbols:
                if sym == TAIEX_SYMBOL:
                    c = _shioaji_taiex_contract(_api)
                    if c is not None:
                        _contracts.append(c)
                    continue
                try:
                    c = _api.Contracts.Stocks[sym]
                    if c is not None:
                        _contracts.append(c)
                except Exception:
                    continue
            if not _contracts:
                return _contracts, None
            _snaps = _api.snapshots(_contracts, timeout=int(timeout * 1000))
            return _contracts, _snaps

        _t2 = time.time()
        try:
            contracts, snapshots = _query_contracts_and_snapshots(api)
        except Exception as _query_err:
            if not _persistent_mode:
                raise   # 排程環境沒有連線快取這回事，失敗就是失敗，往外拋給外層except統一處理
            # 【R98續121新增】常駐連線可能因為閒置逾時/伺服器端斷線而失效，
            # 這種情況下查詢會直接拋例外——清掉快取強制重新login一次，
            # 只重試這一次，不要無限重試造成卡死。
            print(f"[永豐金Shioaji-診斷] 沿用的常駐連線查詢失敗，判斷連線可能已失效，"
                  f"清快取重新login一次重試：{type(_query_err).__name__}: {_query_err}")
            _get_cached_shioaji_connection.clear()
            _t1b = time.time()
            api = _get_cached_shioaji_connection(api_key, secret_key)
            _timing['連線失效後重新login'] = round(time.time() - _t1b, 2)
            contracts, snapshots = _query_contracts_and_snapshots(api)
        _timing['查Contract+snapshots查詢'] = round(time.time() - _t2, 2)

        if not contracts:
            print(f"[永豐金Shioaji-診斷] {len(symbols)}檔symbol查完全部拿不到"
                  f"對應的Contract物件(可能是代號格式不對、或這批全是興櫃/"
                  f"下市股)，回傳空結果。")
            return results

        for snap in snapshots:
            try:
                # 【R98續65新增，總指揮官反映time欄位可能有時區錯亂】保留
                # raw ts原始數值，供診斷用透過GitHub Actions實測比對，不
                # 要用猜的判斷Shioaji SDK的ts欄位到底是不是標準UTC奈秒
                # 時間戳。
                _raw_ts = snap.ts if hasattr(snap, 'ts') else None
                _code = TAIEX_SYMBOL if str(snap.code) in _TAIEX_SHIOAJI_CODES else snap.code
                results[_code] = {
                    'price': float(snap.close),
                    'change_pct': float(snap.change_rate),
                    # 【2026-10-12】漲跌點數：方向一律取 change_rate 的正負（已驗證可靠），大小取 change_price 絕對值。
                    'change_pt': shioaji_change_pt(getattr(snap, 'change_price', None), snap.change_rate),
                    # 【2026-10-12】MIS 停用後的內外盤判斷：永豐金 snapshot 只有最佳一檔買賣價，格式與 MIS 五檔相同 [(價, 量)]
                    'bids': shioaji_book(getattr(snap, 'buy_price', None), getattr(snap, 'buy_volume', None)),
                    'asks': shioaji_book(getattr(snap, 'sell_price', None), getattr(snap, 'sell_volume', None)),
                    'volume': int(snap.total_volume),
                    'open': float(snap.open) if snap.open else None,
                    'high': float(snap.high) if snap.high else None,
                    'low': float(snap.low) if snap.low else None,
                    # 【R98續66核心修復，總指揮官指示查明time欄位顯示
                    # 異常】用真實資料診斷確認：Shioaji SDK回傳的snap.ts
                    # 奈秒時間戳，內部編碼方式本身就是「把台北當地時間
                    # 直接當成UTC時間戳」(常見的SDK設計缺陷，非我們能
                    # 控制)——實測用tz=UTC解讀反而對上真實台北時間，原本
                    # 的tz=TAIPEI_TZ寫法看似合理，實際上是對一個已經是
                    # "當地時間偽裝成UTC"的數值再轉換一次，造成8小時雙重
                    # 偏移。改用tz=timezone.utc直接讀出SDK內部已經是台北
                    # 當地時間的字串，不做二次轉換。
                    'time': datetime.fromtimestamp(snap.ts / 1e9, tz=timezone.utc).strftime('%H:%M:%S')
                            if snap.ts else '',
                    'raw_ts': _raw_ts,
                }
            except Exception as _snap_e:
                print(f"[永豐金Shioaji-診斷] {getattr(snap, 'code', '?')} 單筆snapshot"
                      f"解析失敗(跳過這檔繼續其他檔)：{type(_snap_e).__name__}: {_snap_e}")
                continue

        print(f"[永豐金Shioaji-診斷] 查詢{len(symbols)}檔，成功取得{len(results)}檔即時報價。"
              f"｜計時：" + "｜".join(f"{k}:{v}s" for k, v in _timing.items()) +
              f"｜總計:{round(time.time() - _t0, 2)}s")
    except Exception as e:
        print(f"[永豐金Shioaji-診斷] 登入或查詢失敗：{type(e).__name__}: {e}"
              f"｜失敗前已耗時：" + "｜".join(f"{k}:{v}s" for k, v in _timing.items()) +
              f"｜總計:{round(time.time() - _t0, 2)}s")
        return {}
    finally:
        # 【R98續121修改】常駐模式(Streamlit網頁)不登出——這正是快取連線
        # 的意義所在，登出了下次呼叫就得重新login，等於白做這次優化。
        # 連線活多久交給st.cache_resource(容器生命週期)+上面的失效重試
        # 機制處理，不用這裡手動logout介入。只有排程環境(每次呼叫都是
        # 全新process、沒有下次呼叫沿用這件事)才維持原本每次都要logout
        # 釋放連線額度(同一person_id最多5個連線)的行為。
        if not _persistent_mode and api is not None:
            _t4 = time.time()
            try:
                api.logout()
                print(f"[永豐金Shioaji-診斷] logout耗時：{round(time.time() - _t4, 2)}s")
            except Exception as _logout_e:
                print(f"[永豐金Shioaji-診斷] 登出失敗(不影響已取得的報價結果，"
                      f"耗時{round(time.time() - _t4, 2)}s)："
                      f"{type(_logout_e).__name__}: {_logout_e}")

    return results


def fetch_finmind_income_statement_history(symbol, start_date, end_date, token=""):
    """
    【R98續52新增，總指揮官指示：損益表歷史回補，比照資產負債表同一套
    FinMind自動化路徑，不用讓總指揮官手動抓245個檔案(45季×5-6個產業別
    CSV)】FinMind的TaiwanStockFinancialStatements(綜合損益表)是免費
    資料集(不像分點資料TaiwanStockTradingDailyReport是Sponsor專屬)，
    跟TaiwanStockBalanceSheet同一種長格式(date/stock_id/type/value/
    origin_name)。

    這裡刻意用origin_name中文關鍵字比對，不是寫死英文type代碼——已知
    確認的type只有GrossProfit(營業毛利)/EPS(基本每股盈餘)，Revenue/
    OperatingIncome/NetIncome這幾個關鍵欄位的確切type字串沒有實測驗證
    過，用中文關鍵字比對是更穩健的做法(這是這次專案MOPS CSV解析一路
    驗證下來、確認可靠的模式)，不用去賭英文代碼猜對不對。

    回傳list of dict，每筆是該股票在某個財報日的損益表快照：
      {date, year_roc, season, revenue, gross_profit, operating_income,
       net_income, eps}
    """
    _keywords = {
        'revenue': ['營業收入合計', '營業收入'],
        'gross_profit': ['營業毛利（毛損）淨額', '營業毛利(毛損)淨額', '營業毛利（毛損）', '營業毛利(毛損)'],
        'operating_income': ['營業利益（損失）', '營業利益(損失)', '營業利益'],
        'net_income': ['本期淨利（淨損）', '本期淨利(淨損)'],
        'eps': ['基本每股盈餘'],
    }
    url = "https://api.finmindtrade.com/api/v4/data"
    params = {"dataset": "TaiwanStockFinancialStatements", "data_id": symbol,
             "start_date": start_date, "end_date": end_date}
    if token:
        params['token'] = token
    try:
        data = _finmind_get(url, params)
    except Exception as e:
        print(f"[FinMind損益表-診斷] {symbol} 請求失敗：{type(e).__name__}: {e}")
        return []
    rows = data.get('data', []) if isinstance(data, dict) else []
    if not rows:
        return []

    by_date = {}
    for r in rows:
        origin_name = (r.get('origin_name') or '').strip()
        for field, kws in _keywords.items():
            if any(origin_name == kw or origin_name.startswith(kw) for kw in kws):
                by_date.setdefault(r.get('date'), {}).setdefault(field, r.get('value'))
                break

    results = []
    for d, fields in by_date.items():
        try:
            dt = datetime.strptime(d, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            continue
        _season_map = {3: 1, 6: 2, 9: 3, 12: 4}
        season = _season_map.get(dt.month)
        if season is None:
            continue
        year_roc = dt.year - 1911
        results.append({
            'date': d, 'year_roc': year_roc, 'season': season,
            'revenue': fields.get('revenue'), 'gross_profit': fields.get('gross_profit'),
            'operating_income': fields.get('operating_income'),
            'net_income': fields.get('net_income'), 'eps': fields.get('eps'),
        })
    return results


def fetch_finmind_balance_sheet_history(symbol, start_date, end_date, token=""):
    """
    【R98續43新增，總指揮官指示方案C：改用FinMind的TaiwanStockBalanceSheet
    資料集回補112/111/110年——總指揮官提醒「A不行就換B，B不行就換C」，
    A(TWSE OpenAPI)只有當期快照、B(舊版MOPS頁面)有referer-wall擋自動化，
    這是C：FinMind資料區間2011-12-01~now，完全涵蓋110年以後，個股查詢
    免費版即可用，不需要總指揮官手動下載。

    真實測試2330確認的欄位對應(type→中文)：
      TotalAssets=資產總額、Liabilities=負債總額、CurrentAssets=流動
      資產合計、CurrentLiabilities=流動負債合計、Equity=權益總額

    回傳list of dict，每筆是該股票在某個財報日的資產負債表快照：
      {date, year_roc, season, total_assets, total_liabilities,
       current_assets, current_liabilities, equity_total, debt_ratio}
    date對不到合理年季(理論上不該發生，防禦性處理)的筆數會被跳過。
    """
    _target_types = {'TotalAssets': 'total_assets', 'Liabilities': 'total_liabilities',
                     'CurrentAssets': 'current_assets', 'CurrentLiabilities': 'current_liabilities',
                     'Equity': 'equity_total'}
    url = "https://api.finmindtrade.com/api/v4/data"
    params = {"dataset": "TaiwanStockBalanceSheet", "data_id": symbol,
             "start_date": start_date, "end_date": end_date}
    try:
        data = _finmind_get(url, params)
    except Exception as e:
        print(f"[FinMind資產負債表-診斷] {symbol} 請求失敗：{type(e).__name__}: {e}")
        return []
    rows = data.get('data', []) if isinstance(data, dict) else []
    if not rows:
        return []

    # 依date分組，只留下我們要的5個加總欄位type，其他細項欄位忽略。
    by_date = {}
    for r in rows:
        t = r.get('type')
        if t not in _target_types:
            continue
        d = r.get('date')
        by_date.setdefault(d, {})[_target_types[t]] = r.get('value')

    results = []
    for d, fields in by_date.items():
        try:
            dt = datetime.strptime(d, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            continue
        # 財報日期通常是季底(3/31, 6/30, 9/30, 12/31)，用月份反推季別；
        # 用民國年(year_ad - 1911)對齊mops_financial_snapshot既有欄位定義。
        _season_map = {3: 1, 6: 2, 9: 3, 12: 4}
        season = _season_map.get(dt.month)
        if season is None:
            continue  # 非季底日期(不該發生，防禦性跳過)
        year_roc = dt.year - 1911
        ta, tl = fields.get('total_assets'), fields.get('total_liabilities')
        debt_ratio = round(tl / ta * 100, 2) if (ta and ta > 0 and tl is not None) else None
        results.append({
            'date': d, 'year_roc': year_roc, 'season': season,
            'total_assets': ta, 'total_liabilities': tl,
            'current_assets': fields.get('current_assets'),
            'current_liabilities': fields.get('current_liabilities'),
            'equity_total': fields.get('equity_total'),
            'debt_ratio': debt_ratio,
        })
    return results


def _mops_matches_period(row, year_roc, season):
    """Only unscoped diagnostic calls may omit both period fields."""
    if year_roc is None and season is None:
        return True
    if year_roc is None or season is None or not isinstance(row, dict):
        return False
    values = {str(k).lstrip(chr(65279)).strip(): str(v).strip() for k,v in row.items()}
    y, q = values.get("年度", ""), values.get("季別", "")
    if not y.isdecimal() or not q.isdecimal() or len(y)>4 or len(q)>2:
        return False
    year, quarter = int(y), int(q)
    if year >= 1912:
        year -= 1911
    return 1 <= quarter <= 4 and year == int(year_roc) and quarter == int(season)


def fetch_mops_balance_sheet_batch(market='sii', *, year_roc=None, season=None):
    """
    【R98續38新增，總指揮官指示方案C：財報體質P2，先自行上網查證，
    真的沒辦法才透過總指揮官處理】跟fetch_mops_financial_batch()(綜合
    損益表)完全同一套設計模式，但這次是資產負債表——用TWSE官方OpenAPI
    的t187ap07_X_*端點家族(注意跟損益表的t187ap06_L_*後綴不同，是_X_
    不是_L_，這是官方Swagger文件記載的正式端點，親自查證過schema定義
    確認有流動資產/非流動資產/資產總計/流動負債/非流動負債/負債總計/
    股本/保留盈餘/權益總計這些欄位)。

    完全免費、無referer-wall(跟舊版MOPS ajax端點那種會被資安機制擋下來
    的內部路徑不同)，這是為什麼這次能自己查到、不需要總指揮官手動下載
    的原因——負債比這類需要資產負債表的P2指標，用這個端點就能自動化
    持續累積，不用像損益表那樣曾經卡在referer-wall問題。

    【R98續39修正】第一版誤用_X_後綴，實測只有282筆(缺台積電/鴻海等
    大型股，明顯不是完整版)。後來確認正確後綴是_L_(跟損益表t187ap06_
    L_*同一套命名規則)，實測t187ap07_L_ci回傳1036筆，涵蓋範圍正確。

    回傳 {symbol: {total_assets, total_liabilities, current_assets,
                   current_liabilities, equity_total, debt_ratio}}，
    debt_ratio = 負債總計/資產總計*100，查不到/解析失敗的欄位為None。

    【範圍限制，同fetch_mops_financial_batch()】只有「當期最新」快照，
    上櫃(otc)尚未實作。
    """
    if market == 'otc':
        print(f"[TWSE OpenAPI資產負債表-診斷] market='otc'尚未實作，回傳空結果。")
        return {}

    _industry_suffixes = {
        'ci': '一般業', 'basi': '銀行業', 'bd': '證券期貨業',
        'fh': '金控業', 'ins': '保險業', 'mim': '異業',
    }
    _field_keywords = {
        'total_assets': ['資產總計', '資產總額'],
        'total_liabilities': ['負債總計', '負債總額'],
        'current_assets': ['流動資產'],
        'current_liabilities': ['流動負債'],
        'equity_total': ['權益總計', '權益總額'],
    }

    results = {}
    _parsed_industries = 0
    skipped_period = 0
    for suffix, industry_name in _industry_suffixes.items():
        url = f"https://openapi.twse.com.tw/v1/opendata/t187ap07_L_{suffix}"
        try:
            resp = _SESSION.get(url, timeout=15)
            if resp.status_code != 200:
                print(f"[TWSE OpenAPI資產負債表-診斷] {industry_name}({suffix})："
                      f"HTTP {resp.status_code}，跳過這個產業繼續其他產業。")
                continue
            rows = resp.json()
            if not isinstance(rows, list) or not rows:
                print(f"[TWSE OpenAPI資產負債表-診斷] {industry_name}({suffix})：回傳空清單/格式不對，跳過。")
                continue
            cols = list(rows[0].keys())
            code_col = next((c for c in cols if '公司代號' in c or c == 'Code'), None)
            if code_col is None:
                print(f"[TWSE OpenAPI資產負債表-診斷] {industry_name}({suffix})：找不到公司代號欄位"
                      f"(實際欄位：{cols[:10]})，跳過。")
                continue
            # 【R98續38新增，查證282筆偏少的原因】印出這個產業別原始筆數+
            # 用的公司代號欄位名稱，才能看出到底是「這個端點本身資料量
            # 就這麼少」還是「解析邏輯哪裡漏接了大部分資料」。
            print(f"[TWSE OpenAPI資產負債表-診斷] {industry_name}({suffix})：原始筆數={len(rows)}，"
                  f"公司代號欄位='{code_col}'，欄位範例(前5個)={cols[:5]}")
            field_col_map = {}
            for field, kws in _field_keywords.items():
                match_col = next((c for c in cols if any(kw in c for kw in kws)), None)
                field_col_map[field] = match_col

            for row in rows:
                if not _mops_matches_period(row, year_roc, season):
                    skipped_period += 1
                    continue
                sym = str(row.get(code_col, '')).strip()
                if not sym or not sym[0].isdigit():
                    continue
                rec = {}
                for field, col in field_col_map.items():
                    val = row.get(col) if col else None
                    try:
                        rec[field] = float(str(val).replace(',', '')) if val not in (None, '', '--') else None
                    except (ValueError, TypeError):
                        rec[field] = None
                _ta, _tl = rec.get('total_assets'), rec.get('total_liabilities')
                rec['debt_ratio'] = round(_tl / _ta * 100, 2) if (_ta and _ta > 0 and _tl is not None) else None
                results[sym] = rec
            _parsed_industries += 1
        except Exception as e:
            print(f"[TWSE OpenAPI資產負債表-診斷] {industry_name}({suffix}) 查詢/解析失敗"
                  f"(跳過這個產業繼續其他產業)：{type(e).__name__}: {e}")
            continue

    print(f"[TWSE OpenAPI資產負債表-診斷] 完成，成功解析{_parsed_industries}/6個產業別，"
          f"共{len(results)}檔公司。")
    if skipped_period:
        print(f"[MOPS] 跳過 {skipped_period} 筆季度不符或缺少年季的快照")
    return results


def fetch_mops_financial_batch(year_roc=None, season=None, market='sii'):
    """
    【R98續20新增，總指揮官方向C：全市場財報快照，解決全市場掃描問題】

    【R98續21重大改版】原本用MOPS的ajax_t163sb04內部端點(HTML表格)，
    live query實測被MOPS的資安機制擋下來(回應「因為安全性考量，您所
    執行的頁面無法呈現」)，即使加上Referer/Origin header+先建立session
    也沒用——查證後確認這是referer-walled的已知結構性限制(2026年的
    第三方資料平台文件明確記載這個ajax路徑「is referer-walled with a
    security-check banner」，並改用TWSE官方OpenAPI繞開，不是缺標頭
    的問題)。

    改用TWSE官方OpenAPI(openapi.twse.com.tw)——完全不同的API路徑，
    純JSON、不需要金鑰、沒有referer-wall，是TWSE正式文件化的公開資料
    (跟fetch_twse_mis_batch()那種「反查瀏覽器」的內部端點性質完全不同，
    這個是官方Swagger文件記載的正式端點)。

    財報依產業分成6張表(t187ap06_L_*是綜合損益表)：
      ci=一般業, basi=銀行業, bd=證券期貨業, fh=金控業, ins=保險業,
      mim=異業。6張表逐一查詢再合併，跟舊版MOPS表格「產業別欄位不同」
      的處理邏輯一樣用關鍵字動態定位欄位，不假設固定欄位名。

    【重要，範圍限制】這是TWSE OpenAPI的「當期最新」快照(不像舊版
    MOPS ajax端點可以指定year/season查任意歷史季度)——這裡保留
    year_roc/season參數只是為了呼叫端相容，如果指定了非當期的值，
    印出警告說明這個限制，仍然回傳「當期最新」資料(不會假裝有歷史
    查詢能力)。想要建立歷史時間序列，只能每次呼叫時把「當下的最新
    快照」存進DB累積起來(disclosure_date_est用今天日期)，沒辦法一次
    回溯過去的年度/季度——這點需要總指揮官知悉，之前設計的「改參數
    查任意歷史季度」這個能力在新方案下不存在了，只能長期持續運行
    自然累積，這是換取「能穩定連上」必須接受的取捨。

    【上櫃(otc)限制】TWSE OpenAPI只涵蓋上市(sii)公司。上櫃對應的是
    證券櫃檯買賣中心(TPEx)自己的OpenAPI，端點命名規則不同，這裡尚未
    實作，market='otc'時直接回傳空dict並印出提示，不猜測/不亂接錯
    端點。

    回傳 {symbol: {revenue, gross_profit, operating_income, net_income,
                   eps}}，查不到/解析失敗的欄位為None，不編造。
    """
    if market == 'otc':
        print(f"[TWSE OpenAPI財報-診斷] market='otc'尚未實作(TPEx上櫃公司的"
              f"OpenAPI端點命名規則不同，還沒接)，回傳空結果，不猜測端點。")
        return {}

    _industry_suffixes = {
        'ci': '一般業', 'basi': '銀行業', 'bd': '證券期貨業',
        'fh': '金控業', 'ins': '保險業', 'mim': '異業',
    }
    # 【欄位關鍵字對照】JSON欄位名包含這些關鍵字的，對應到哪個指標。
    # 沿用跟舊版MOPS ajax解析一樣的「關鍵字動態定位」邏輯，因為6種產業
    # 的JSON欄位名一樣不會完全相同(銀行業/保險業用詞跟一般業不同)。
    _field_keywords = {
        'revenue': ['營業收入', '收益'],
        'gross_profit': ['營業毛利'],
        'operating_income': ['營業利益'],
        'net_income': ['本期淨利', '稅後淨利', '本期稅後純益'],
        'eps': ['每股盈餘'],
    }

    results = {}
    _parsed_industries = 0
    skipped_period = 0
    for suffix, industry_name in _industry_suffixes.items():
        url = f"https://openapi.twse.com.tw/v1/opendata/t187ap06_L_{suffix}"
        try:
            resp = _SESSION.get(url, timeout=15)
            if resp.status_code != 200:
                print(f"[TWSE OpenAPI財報-診斷] {industry_name}({suffix})："
                      f"HTTP {resp.status_code}，跳過這個產業繼續其他產業。")
                continue
            rows = resp.json()
            if not isinstance(rows, list) or not rows:
                print(f"[TWSE OpenAPI財報-診斷] {industry_name}({suffix})：回傳空清單/格式不對，跳過。")
                continue
            cols = list(rows[0].keys())
            code_col = next((c for c in cols if '公司代號' in c or c == 'Code'), None)
            if code_col is None:
                print(f"[TWSE OpenAPI財報-診斷] {industry_name}({suffix})：找不到公司代號欄位"
                      f"(實際欄位：{cols[:10]})，跳過。")
                continue
            field_col_map = {}
            for field, kws in _field_keywords.items():
                for c in cols:
                    if any(kw in c for kw in kws):
                        field_col_map[field] = c
                        break
            for row in rows:
                if not _mops_matches_period(row, year_roc, season):
                    skipped_period += 1
                    continue
                sym = str(row.get(code_col, '')).strip()
                if not sym or not sym[0].isdigit():
                    continue
                entry = results.setdefault(sym, {'revenue': None, 'gross_profit': None,
                                                  'operating_income': None, 'net_income': None,
                                                  'eps': None})
                for field, col in field_col_map.items():
                    v = safe_float(row.get(col))
                    if v is not None:
                        entry[field] = v
            _parsed_industries += 1
        except Exception as e:
            print(f"[TWSE OpenAPI財報-診斷] {industry_name}({suffix}) 請求/解析失敗"
                  f"(跳過這個產業繼續其他產業)：{type(e).__name__}: {e}")
            continue

    print(f"[TWSE OpenAPI財報-診斷] 共成功解析{_parsed_industries}/6個產業分類，"
          f"取得{len(results)}檔上市公司資料。")
    if skipped_period:
        print(f"[MOPS] 跳過 {skipped_period} 筆季度不符或缺少年季的快照")
    return results


def fetch_financial_health(symbol, token, progress_cb=None):
    """
    【V160新增，R98從dashangdao.py搬進共用模組】深度財報分析：毛利率、
    ROE、營業現金流品質。

    搬移原因：原本只在dashangdao.py（網頁層），排程端(system_scheduler.py)
    只匯入warroom_core.py的內容，沒辦法直接呼叫。這支函式本身完全不依賴
    streamlit（只用_finmind_get/safe_float/pd/datetime，都已經是
    warroom_core.py既有的共用內容），搬移零風險。dashangdao.py保留
    fetch_financial_health_cached()當按需查詢的session快取包裝層（那支
    依賴_smart_cached_call，是網頁層專屬機制，不搬），並改成import這支
    共用版本。

    背景：總指揮官問財報狗免費版能查的 ROE/毛利/現金流我們能不能做。
    查證後確認可行：FinMind 的綜合損益表/資產負債表/現金流量表都是免費資料集
    （跟我們已經在用的月營收表同等級，data_id 模式免費，只有「一次拿全市場」
    才需要付費會員，我們一直都是一檔一檔查，不受影響）。

    刻意只做三個指標，不做財報狗那種50+指標的全套：
      1. 毛利率 = 毛利/營收：反映定價能力與競爭優勢，是最基本也最重要的一個
      2. ROE（用最近一季稅後淨利年化 / 母公司權益）：反映股東資金的使用效率
      3. 現金流品質 = 營業現金流 / 稅後淨利：這是財報狗的招牌指標之一，
         比率遠低於1代表「帳上有賺錢但收不到現金」，是財報作假或營運品質
         惡化的早期警訊，比單看EPS更難被美化

    這三個是「30秒判斷要不要繼續看」等級的重點指標，不是要取代財報狗的深度研究，
    定位仍是快篩——真的要做投資決策，還是建議去財報狗查完整的多年度趨勢。
    【R98補充】CMoney地雷股篩檢方法論還有負債比/利息保障倍數/自由現金流
    3項、以及Z-Score判定層——這3個指標「不需要新的資料集」，資產負債表
    (TaiwanStockBalanceSheet)跟現金流量表(TaiwanStockCashFlowsStatement)
    已經在抓，只是還沒解析對應欄位；Z-Score判定層是全新的演算法設計，
    這兩塊列為P2後續任務，這支函式先不動，只做排程化。

    回傳 dict 或 None（資料不足時誠實回報，不編造）。

    【R95新增progress_cb】這裡依序打3個FinMind資料集，每個都要走一次完整的
    「多憑證×多重試」流程，總指揮官反映「查詢深度財報點了沒反應、超過5分鐘」——
    查證後這其實是3個查詢疊加的等待時間，UI端只有一顆spinner、看不出進度，
    容易被誤會成「沒反應」。這裡在每個資料集查完時回報一次進度；同時把
    max_retries從預設3降到2——單一使用者互動式查詢不需要跟背景批次排程一樣
    在同一組憑證上重試3次，換一組憑證（外層_finmind_get已經會做）通常比在
    同一組上多等一次重試更快找到能用的憑證。
    """
    def _report(pct, label):
        if progress_cb:
            try:
                progress_cb(pct, label)
            except Exception as _e:
                print(f"[fetch_financial_health-診斷] 單一財報項目解析失敗(跳過這項繼續)：{type(_e).__name__}: {_e}")
                pass

    def _fetch(dataset, stock_id):
        url = 'https://api.finmindtrade.com/api/v4/data'
        params = {'dataset': dataset, 'data_id': stock_id,
                  'start_date': (datetime.now(TAIPEI_TZ) - timedelta(days=450)).strftime('%Y-%m-%d')}
        if token:
            params['token'] = token
        try:
            payload = _finmind_get(url, params, max_retries=2, timeout=8)
            return pd.DataFrame(payload.get('data', []))
        except FinMindAPIError as _e:
            print(f"[fetch_financial_health-診斷] FinMind抓財報失敗：{type(_e).__name__}: {_e}")
            return pd.DataFrame()
        except Exception as _e:
            print(f"[fetch_financial_health-診斷] 非預期例外：{type(_e).__name__}: {_e}")
            return pd.DataFrame()

    def _latest(df, type_name):
        """從長格式表(date/stock_id/type/value)取出某個type的最新一筆數值。"""
        if df.empty or 'type' not in df.columns:
            return None
        sub = df[df['type'] == type_name]
        if sub.empty:
            return None
        sub = sub.sort_values('date')
        return safe_float(sub.iloc[-1]['value']), str(sub.iloc[-1]['date'])

    _report(0.05, "查詢綜合損益表中")
    fs = _fetch('TaiwanStockFinancialStatements', symbol)
    _report(0.40, "查詢資產負債表中")
    bs = _fetch('TaiwanStockBalanceSheet', symbol)
    _report(0.70, "查詢現金流量表中")
    cf = _fetch('TaiwanStockCashFlowsStatement', symbol)
    _report(0.95, "整理財報指標中")

    if fs.empty and bs.empty and cf.empty:
        return None

    # 【注意】FinMind綜合損益表沒有直接叫"Revenue"的欄位，改用最穩健作法：
    # 損益表沒有明確營收欄位時，改用月營收表當季加總值當分母，找不到就誠實
    # 回報缺料。
    gp = _latest(fs, 'GrossProfit')
    rev_candidates = ['Revenue', 'OperatingRevenue', 'NetRevenue']
    rev = None
    for rc in rev_candidates:
        rev = _latest(fs, rc)
        if rev:
            break
    net_income = _latest(fs, 'IncomeAfterTaxes')
    equity = _latest(bs, 'EquityAttributableToOwnersOfParent')
    op_cash = _latest(cf, 'CashFlowsFromOperatingActivities')

    # 【R98續2新增，總指揮官指示：財報體質P2——補齊負債比/利息保障倍數/
    # 自由現金流3項】已上網查證FinMind官方完整資料集參考文件(llms-full.txt)，
    # 確認TaiwanStockBalanceSheet/TaiwanStockCashFlowsStatement都是long
    # format(date/stock_id/type/value)，但官方文件沒有列出type欄位「裡面
    # 實際會出現的字串值」(只有欄位結構，沒有欄位內容的完整字典)，所以這裡
    # 沿用既有revenue查詢同一套「多候選欄位名依序嘗試」防禦性寫法，不是
    # 100%確認過的欄位名——查不到任何候選欄位時，對應指標誠實回傳None，
    # 不會用猜測值填充。
    # 【R98續2再查證，總指揮官指示深度查FinMind欄位名】已上網找到FinMind
    # 官方文件的真實範例輸出(finmind.github.io/tutor)，以及一篇實際使用
    # FinMind做DuPont分析的技術文章(附完整可執行程式碼)，交叉確認以下
    # 欄位名：
    #   ✅ TotalAssets（總資產）——DuPont分析文章程式碼裡
    #      df[df['type']=='TotalAssets']實際查詢用過，確認正確
    #   ✅ PropertyAndPlantAndEquipment（取得不動產、廠房及設備＝CapEx）
    #      ——FinMind官方文件現金流量表範例輸出裡的真實資料列，
    #      origin_name欄位明確標示中文「取得不動產、廠房及設備」
    #   ⚠️ Liabilities（總負債）——沒找到直接確認的欄位名，但既然
    #      TotalAssets已確認，改用資產負債表恆等式反推：
    #      總負債 = 總資產 − 股東權益，兩個輸入(TotalAssets/
    #      EquityAttributableToOwnersOfParent)都已確認正確，比繼續猜
    #      Liabilities這個欄位名穩健
    #   ⚠️ OperatingIncome——已直接確認欄位名存在（一般業公司），維持多候選
    #      防禦性寫法當保險，查不到就誠實回傳None
    #
    # 【R98續18~19，總指揮官指示深度查證：不要硬性執著在OperatingIncome/
    # InterestExpense，換個角度處理】用GitHub Actions實際跑live query
    # 拿台積電(一般業)+國泰金(金融業)最新一期財報的完整type清單，結果
    # 確認：TaiwanStockFinancialStatements(綜合損益表)裡兩種產業別都
    # 「沒有InterestExpense這個獨立科目」——利息費用被併在
    # TotalNonoperatingIncomeAndExpense(營業外收入及支出)裡面，FinMind
    # 沒有拆分出來；金融業(2882)甚至連OperatingIncome/GrossProfit這種
    # 一般業概念都沒有(用NetInterestIncome/NetNonInterestIncome取代)。
    # 這不是欄位名猜錯，是資料集本身結構性沒有這個科目，繼續猜候選欄位
    # 名不會有結果。改用「流動比率」(流動資產/流動負債)取代利息保障
    # 倍數當短期償債能力指標——概念類似(能不能應付短期債務壓力)，但
    # 資料確認可行：CurrentAssets/CurrentLiabilities兩個欄位都已在
    # 同一次live query裡確認直接存在(一般業公司；金融業一樣沒有流動/
    # 非流動分類概念，這是財務分析裡的已知限制，銀行類股本來就不適用
    # 這套流動性框架，誠實回傳None，不勉強湊數字)。
    total_assets = None
    for _ac in ('TotalAssets', 'Assets'):
        total_assets = _latest(bs, _ac)
        if total_assets:
            break
    # 總負債用恆等式反推，不依賴猜測的Liabilities欄位名
    total_liabilities = None
    if total_assets and equity:
        total_liabilities = (total_assets[0] - equity[0], total_assets[1])
    current_assets = _latest(bs, 'CurrentAssets')
    current_liabilities = _latest(bs, 'CurrentLiabilities')
    capex = None
    for _cc in ('PropertyAndPlantAndEquipment', 'AcquisitionOfPropertyPlantAndEquipment',
                'PaymentsToAcquirePropertyPlantAndEquipment', 'CapitalExpenditures'):
        capex = _latest(cf, _cc)
        if capex:
            break

    result = {'quarter_date': None, 'gross_margin': None, 'roe': None,
              'cash_quality': None, 'cash_quality_note': None,
              'debt_ratio': None, 'current_ratio': None, 'free_cash_flow': None, 'ok': False}

    if gp and rev and rev[0] and rev[0] != 0:
        result['gross_margin'] = round(gp[0] / rev[0] * 100, 1)
        result['quarter_date'] = gp[1]
        result['ok'] = True

    if net_income and equity and equity[0] and equity[0] != 0:
        # 單季淨利年化（×4）/ 權益，是近似值不是精確年度ROE，但用來快篩方向足夠
        result['roe'] = round(net_income[0] * 4 / equity[0] * 100, 1)
        result['quarter_date'] = result['quarter_date'] or net_income[1]
        result['ok'] = True

    if op_cash and net_income and net_income[0]:
        ratio = op_cash[0] / net_income[0]
        result['cash_quality'] = round(ratio, 2)
        if net_income[0] > 0 and ratio < 0.5:
            result['cash_quality_note'] = "⚠️ 營業現金流遠低於淨利，獲利品質可能不佳"
        elif net_income[0] > 0 and op_cash[0] < 0:
            result['cash_quality_note'] = "🔴 帳上有賺錢但營業現金流是負的，需留意"
        elif ratio >= 1:
            result['cash_quality_note'] = "✅ 營業現金流優於淨利，獲利品質良好"
        result['ok'] = True

    # 【R98續2新增】負債比 = 總負債 / 總資產。比率越高，財務槓桿越大，
    # 景氣反轉時的風險越高。
    if total_liabilities and total_assets and total_assets[0]:
        result['debt_ratio'] = round(total_liabilities[0] / total_assets[0] * 100, 1)
        result['ok'] = True

    # 【R98續2新增】利息保障倍數 = 營業利益 / 利息費用——已於R98續18~19
    # 用live query確認FinMind的綜合損益表(TaiwanStockFinancialStatements)
    # 不管一般業或金融業都沒有InterestExpense這個獨立科目，這個算法在
    # 現有資料源下走不通，正式停用。
    # 【R98續19新增，取代方案】流動比率 = 流動資產 / 流動負債 × 100%。
    # 概念上一樣是「短期償債能力」的指標——比率越低代表短期內能動用的
    # 資產越吃緊，跟利息保障倍數想抓的財務壓力訊號同一類，但改用確認
    # 存在的欄位(CurrentAssets/CurrentLiabilities)。金融業通常沒有這組
    # 流動/非流動分類概念，查不到就誠實回傳None，不強行湊數字。
    if current_assets and current_liabilities and current_liabilities[0]:
        result['current_ratio'] = round(current_assets[0] / current_liabilities[0] * 100, 1)
        result['ok'] = True

    # 【R98續2新增】自由現金流 = 營業現金流 - 資本支出(CapEx)。正值代表
    # 公司在支付完維持營運/擴張所需的資本支出後，還有餘裕現金——這是
    # 判斷公司是否需要靠借款/增資才能維持營運的關鍵指標。CapEx在現金流量表
    # 通常是負值(現金流出)，這裡用abs()取支出金額。
    if op_cash and capex:
        result['free_cash_flow'] = round(op_cash[0] - abs(capex[0]), 0)
        result['ok'] = True

    # 【R75】金融業沒有毛利／稅後淨利科目時，資料季度改取損益表（沒有就資產負債表）的最新日期。
    if not result['quarter_date']:
        for _df in (fs, bs):
            if not _df.empty and 'date' in _df.columns:
                result['quarter_date'] = str(_df['date'].max())
                break

    _report(1.0, "完成")
    return result if result['ok'] else None


def compute_financial_risk_score(fin_health):
    """
    【R98續2新增，總指揮官指示：財報體質P2】財務風險綜合評分。

    【重要，誠實揭露】CMoney分析報告裡提到的「股魚7項精選指標」是特定
    財經作者「股魚」的專有方法論與確切權重，本系統沒有取得他的原始公式，
    不能宣稱重現或使用他的Z-Score命名——這裡設計的是本系統自己的財務
    風險綜合評分，只是取材同樣的概念維度(獲利能力/財務槓桿/償債能力/
    現金流品質)，權重是本系統自行設計，不是「股魚Z-Score」的重現版本。

    評分邏輯（0-100，分數越高代表財務風險越高，不是越好）：
    - ROE < 0（虧損）：+25分
    - 現金流品質 < 0.5（賺錢但收不到現金）：+20分；現金流品質 < 0
      （營業現金流是負的）：額外再+15分
    - 負債比 > 60%：+20分；負債比 > 70%：額外再+10分
    - 流動比率 < 100%（流動負債超過流動資產）：+15分；< 80%：額外再+15分
      （R98續19：原本設計是利息保障倍數，已確認FinMind資料源沒有利息費用
      這個獨立科目，改用流動比率當短期償債能力的替代指標，見
      fetch_financial_health()裡的完整說明）
    - 自由現金流為負：+15分

    每一項都需要對應的原始指標有值才會計分，缺值的項目直接跳過(不計分
    也不扣分)——這代表分數會因為「有幾項指標查得到」而有基準差異，不是
    嚴格可比的絕對分數，只能在「同一檔股票的歷史比較」或「資料完整度
    相近的股票之間比較」時有參考價值，這個限制在回傳的dict裡如實註記。

    回傳 dict：{score, level, available_indicators, missing_indicators}。
    level分3級：'低風險'(<30)/'中風險'(30-59)/'高風險'(>=60)。
    fin_health為None或完全沒有可用指標時，回傳None。
    """
    if not fin_health:
        return None

    score = 0
    available, missing = [], []

    roe = fin_health.get('roe')
    if roe is not None:
        available.append('ROE')
        if roe < 0:
            score += 25
    else:
        missing.append('ROE')

    cq = fin_health.get('cash_quality')
    if cq is not None:
        available.append('現金流品質')
        if cq < 0.5:
            score += 20
        if cq < 0:
            score += 15
    else:
        missing.append('現金流品質')

    dr = fin_health.get('debt_ratio')
    if dr is not None:
        available.append('負債比')
        if dr > 60:
            score += 20
        if dr > 70:
            score += 10
    else:
        missing.append('負債比')

    ic = fin_health.get('current_ratio')
    if ic is not None:
        available.append('流動比率')
        if ic < 100:
            score += 15
        if ic < 80:
            score += 15
    else:
        missing.append('流動比率')

    fcf = fin_health.get('free_cash_flow')
    if fcf is not None:
        available.append('自由現金流')
        if fcf < 0:
            score += 15
    else:
        missing.append('自由現金流')

    if not available:
        return None

    score = min(score, 100)
    if score >= 60:
        level = '高風險'
    elif score >= 30:
        level = '中風險'
    else:
        level = '低風險'

    return {'score': score, 'level': level, 'available_indicators': available,
            'missing_indicators': missing}


def compute_valuation_river(symbol, token, years=3):
    """
    【R98續23新增，總指揮官方向C：CMoney/艾蜜莉/阿勳「河流圖」概念的
    本地版】把個股的PE時間序列疊上自己歷史分布的百分位門檻線，一眼看出
    現在的PE相對過去區間貴不貴——這是河流圖「用估值帶判斷貴不貴」的
    核心精神，用最簡單、最不容易失真的方式重現：不用價格反推隱含EPS
    (那樣多一層反推誤差)，直接對「本益比」這個數字本身做歷史百分位。

    【R98續23設計變更，重要教訓】原始設計想用twse_market_snapshot的
    (close_price, pe)反推隱含EPS再換算成價格帶——但live查證發現
    twse_market_snapshot的pe欄位是最近才開始穩定寫入的(多數個股只有
    5~25天歷史，遠低於算百分位需要的60天門檻)，這個資料源現階段根本
    撐不起這個功能。依規則一換個方式：改用fetch_pe_history()在
    sb=None時會直接查FinMind TaiwanStockPER資料集，這個資料集已經在
    _backtest_one_stock()裡用years+3的方式證實有多年歷史可用(回測需要
    每個時間點都有至少60筆lookback才能算百分位，這是已經在生產環境
    運作中的既有驗證)。改用PE直接分百分位，不需要close_price，也不用
    反推隱含EPS，資料鏈更短、更不容易失真。

    回傳 {'series': pd.Series(index=date, values=PER), 'thresholds': {...},
          'verdict': '低估'/'偏低'/'合理'/'偏高'/'高估',
          'today_pe': float, 'n_days': int}，資料不足(<60筆)時回傳None，
    不硬湊一個沒有統計意義的圖。
    """
    _pe_hist_df = fetch_pe_history(symbol, token, years=years, sb=None)
    if _pe_hist_df is None or _pe_hist_df.empty or 'PER' not in _pe_hist_df.columns:
        return None
    _s = _pe_hist_df.dropna(subset=['PER'])
    if 'date' not in _s.columns:
        return None
    _s = _s.set_index('date')['PER']
    _s = _s[_s > 0].sort_index()
    if len(_s) < 60:
        return None

    thresholds = {
        'p20': float(_s.quantile(0.2)), 'p40': float(_s.quantile(0.4)),
        'p60': float(_s.quantile(0.6)), 'p80': float(_s.quantile(0.8)),
    }
    from pe_quality import describe_pe_history
    quality = describe_pe_history(_pe_hist_df)
    if quality['status'] != 'usable':   # 【R76】最新一筆不可用時，不拿較早的值當「目前」
        return {'series': _s, 'thresholds': thresholds, 'verdict': '無法判定',
                'today_pe': None, 'n_days': len(_s), 'pe_quality': quality}
    today_pe = float(_s.iloc[-1])
    if today_pe <= thresholds['p20']:
        verdict = '低估'
    elif today_pe <= thresholds['p40']:
        verdict = '偏低'
    elif today_pe <= thresholds['p60']:
        verdict = '合理'
    elif today_pe <= thresholds['p80']:
        verdict = '偏高'
    else:
        verdict = '高估'

    return {'series': _s, 'thresholds': thresholds, 'verdict': verdict,
            'today_pe': today_pe, 'n_days': len(_s), 'pe_quality': quality}


def compute_valuation_models(current_price, pe_ratio, pb_ratio, dividend_yield, roe,
                              pe_multiplier=14.0, expected_yield_pct=6.0, expected_roe_pct=10.0,
                              real_ttm_eps=None):
    """
    【R98續2新增，總指揮官指示：財報體質P2】3種股價估值模型，取材CMoney
    「排除地雷找好股」方法論裡的股價試算部分。

    輸入的current_price/pe_ratio/pb_ratio/dividend_yield是系統既有
    fetch_pe_history()已經在抓的資料（PER/PBR/殖利率），這裡反推EPS跟
    每股淨值，不重新抓資料——三個模型共用同一組輸入。

    【R98續35新增，總指揮官指示：方案A——本益比法改用真實EPS】新增
    real_ttm_eps參數(來自fetch_latest_real_eps()撈的MOPS真實財報近四季
    合計EPS)。有傳進來且>0時，本益比法優先用真實EPS算合理價，比原本
    「現價÷本益比」反推的估算值精確(反推法有個先天問題：它算出來的
    EPS會隨現價浮動，現價漲EPS估計就跟著漲，等於合理價會追著現價跑，
    某種程度上失去「錨定」的意義；真實EPS是固定的財報數字，不受現價
    影響，才是真正的錨)。沒傳或<=0時，維持原本反推邏輯向下相容。
    回傳的pe_method會多一個'eps_source'欄位標明用的是'real_ttm'還是
    'estimated'，讓UI可以誠實揭露。

    1. 本益比法：合理價 = EPS × pe_multiplier(預設14，保守於大盤長期均值
       約17，CMoney原版建議「考慮撿便宜可以採用14」)

    2. 零成長殖利率法：合理價 = 股利 / (expected_yield_pct/100)，適合
       現金股利穩定型公司（中華電、中保這類）。股利反推：current_price *
       dividend_yield / 100

    3. K值法(溢價法)：合理價 = 每股淨值 × (經營ROE / 股東期待ROE)，
       expected_roe_pct預設10%(CMoney原版程式預設值)。每股淨值反推：
       current_price / pb_ratio

    回傳dict，每個模型獨立判斷「目前價格 vs 合理價」：
      'undervalued'(現價 < 合理價的95%，可能低估)
      'fair'(在合理價95%~105%之間)
      'overvalued'(現價 > 合理價的105%，可能高估)
    任一模型缺輸入資料時該模型回傳None，不強行估算。

    【誠實揭露，R62原則】這3個模型都是粗略估值框架，不是精確目標價，
    CMoney原版報告自己也強調「工具終究只是工具，無法取代判斷」——這裡
    如實沿用同樣的定位，不包裝成精準預測。
    """
    result = {'pe_method': None, 'yield_method': None, 'k_value_method': None}

    # 【R98續35】本益比法：真實TTM EPS優先，沒有才退回「現價÷本益比」反推。
    if real_ttm_eps is not None and real_ttm_eps > 0 and current_price:
        fair_price = real_ttm_eps * pe_multiplier
        result['pe_method'] = {
            'fair_price': round(fair_price, 2), 'eps_estimate': round(real_ttm_eps, 2),
            'verdict': _classify_valuation(current_price, fair_price),
            'eps_source': 'real_ttm',
        }
    elif pe_ratio and pe_ratio > 0 and current_price:
        eps = current_price / pe_ratio
        fair_price = eps * pe_multiplier
        result['pe_method'] = {
            'fair_price': round(fair_price, 2), 'eps_estimate': round(eps, 2),
            'verdict': _classify_valuation(current_price, fair_price),
            'eps_source': 'estimated',
        }

    if dividend_yield and dividend_yield > 0 and current_price and expected_yield_pct > 0:
        dividend_per_share = current_price * dividend_yield / 100
        fair_price = dividend_per_share / (expected_yield_pct / 100)
        result['yield_method'] = {
            'fair_price': round(fair_price, 2), 'dividend_estimate': round(dividend_per_share, 2),
            'verdict': _classify_valuation(current_price, fair_price),
        }

    if pb_ratio and pb_ratio > 0 and current_price and roe is not None and expected_roe_pct > 0:
        book_value = current_price / pb_ratio
        fair_price = book_value * (roe / expected_roe_pct)
        result['k_value_method'] = {
            'fair_price': round(fair_price, 2), 'book_value_estimate': round(book_value, 2),
            'verdict': _classify_valuation(current_price, fair_price),
        }

    return result


def _classify_valuation(current_price, fair_price):
    """輔助函式：現價相對合理價的區間分類，供compute_valuation_models3個
    模型共用同一套判斷標準，避免各自寫一份稍有出入的邏輯。"""
    if fair_price <= 0:
        return None
    ratio = current_price / fair_price
    if ratio < 0.95:
        return 'undervalued'
    if ratio > 1.05:
        return 'overvalued'
    return 'fair'


def fetch_mops_history_df(symbol, sb):
    """
    【R98續37新增，總指揮官指示方案B：回測look-ahead bias修復】撈這檔股票
    在mops_financial_snapshot裡的完整歷史(所有已存的季度)，一次撈完存成
    DataFrame，供回測迴圈重複查詢用——跟fetch_institutional_history()/
    fetch_revenue_history_lagged()同一套設計模式：迴圈外面撈一次完整歷史，
    迴圈裡面只是查表，不會每個交易日都重打一次Supabase。

    回傳DataFrame(欄位：year_roc, season, eps, quarter_end_date,
    disclosure_date_est，disclosure_date_est已轉成pd.Timestamp方便比較)，
    依quarter_end_date由舊到新排序；查無資料/sb未連線回傳None。
    """
    if sb is None:
        return None
    try:
        res = (sb.table("mops_financial_snapshot")
               .select("year_roc,season,eps,quarter_end_date,disclosure_date_est")
               .eq("symbol", symbol).order("quarter_end_date").execute())
        rows = res.data or []
        if not rows:
            return None
        df = pd.DataFrame(rows)
        df['disclosure_date_est'] = pd.to_datetime(df['disclosure_date_est'], errors='coerce')
        # Historical imports used Q4 end + 45 days. Preserve later dates and unknowns.
        q4 = pd.to_numeric(df['season'], errors='coerce').eq(4)
        floor = pd.to_datetime((pd.to_numeric(df['year_roc'],errors='coerce') + 1912).astype('Int64').astype(str) + '-03-31', errors='coerce')
        df.loc[q4 & (df['disclosure_date_est'] < floor), 'disclosure_date_est'] = floor
        df.loc[q4 & floor.isna(), 'disclosure_date_est'] = pd.NaT
        df['quarter_end_date'] = pd.to_datetime(df['quarter_end_date'])
        df = df.dropna(subset=['eps']).sort_values('quarter_end_date').reset_index(drop=True)
        return df if not df.empty else None
    except Exception as e:
        print(f"[fetch_mops_history_df-診斷] {symbol} 查詢失敗：{type(e).__name__}: {e}")
        return None


def _lookup_point_in_time_ttm_eps(mops_df, signal_date_ts):
    """
    【R98續37新增，總指揮官指示方案B：回測look-ahead bias修復】這是這次
    修復的核心——回測迴圈跑到歷史上的某一天(signal_date_ts)時，只能用
    「那一天當下已經公告」的財報算TTM EPS，不能用「事後才知道」的未來
    財報，否則回測結果會膨風(look-ahead bias：用了實際交易當下根本不
    存在的資訊)。

    做法：只保留disclosure_date_est<=signal_date_ts的季度，取最新4季
    (quarter_end_date最大的4筆)合計EPS。跟_lookup_lagged_revenue()同一種
    「找出當下已公告的最新資料」設計模式，處理時區問題的方式也一致
    (tz_localize(None)去時區再比較，理由跟_lookup_lagged_revenue完全
    相同：yfinance帶時區、財報時間軸不帶，混用會被pandas擋)。

    回傳(ttm_eps, seasons_used)——查不到任何已公告季度時回傳(None, 0)，
    不是拿0硬湊，讓呼叫端清楚知道「這個時間點還沒有可用財報」是正常
    情況(例如太早期的回測區間、或該股票根本不在mops_financial_snapshot
    涵蓋範圍)。
    """
    if mops_df is None or mops_df.empty:
        return None, 0
    try:
        if signal_date_ts.tzinfo is not None:
            signal_date_ts = signal_date_ts.tz_localize(None)
        eligible = mops_df[mops_df['disclosure_date_est'] <= signal_date_ts]
    except Exception:
        return None, 0
    if eligible.empty:
        return None, 0
    from mops_eps_basis import ttm_from_rows
    result = ttm_from_rows(eligible.to_dict('records'))
    return (result['ttm_eps'], result['seasons_used']) if result else (None, 0)


def _rev_yoys_asof(rev_hist_df, signal_date_ts, n=6):
    """訊號日當下「已公告」的最近 n 期營收年增率（由舊到新），給 rev_cycle_up 用。"""
    try:
        if rev_hist_df is None or rev_hist_df.empty:
            return []
        ts = signal_date_ts.tz_localize(None) if getattr(signal_date_ts, "tzinfo", None) is not None else signal_date_ts
        e = rev_hist_df[rev_hist_df['available_date'] <= ts].sort_values('available_date')
        return [float(x) for x in e['yoy'].tail(n).tolist() if pd.notna(x)]
    except Exception:  # noqa: BLE001
        return []


def _lookup_lagged_revenue(rev_hist_df, signal_date_ts):
    """
    【R89搬進共用模組】用merge_asof概念手動查表：找出在signal_date當下，
    「已經公告」的最新一筆營收年增率/月增率。回傳(yoy, mom)，兩者都可能
    是None（該筆基期湊不出來時）。
    """
    if rev_hist_df is None or rev_hist_df.empty:
        return None, None
    # 【R96三修，真正根因見開發歷程.md】signal_date_ts(來自yfinance，帶時區
    # Asia/Taipei) vs available_date(來自FinMind轉換，無時區)，pandas不允許
    # .astype在有時區/無時區間硬轉。改用tz_localize(None)拿掉時區再比較。
    try:
        if signal_date_ts.tzinfo is not None:
            signal_date_ts = signal_date_ts.tz_localize(None)
        eligible = rev_hist_df[rev_hist_df['available_date'] <= signal_date_ts]
    except Exception as e:
        print(f"[_lookup_lagged_revenue-診斷] 日期比較仍然失敗：{type(e).__name__}: {e}｜"
              f"signal_date_ts={signal_date_ts!r}({type(signal_date_ts)})｜"
              f"available_date.dtype={rev_hist_df['available_date'].dtype}")
        return None, None
    if eligible.empty:
        return None, None
    latest = eligible.iloc[-1]
    yoy = float(latest['yoy']) if pd.notna(latest.get('yoy')) else None
    mom = float(latest['mom']) if pd.notna(latest.get('mom')) else None
    return yoy, mom


# ==============================================================================
# 十一、查1~查14+情報雷達 回測引擎本體（R95搬進共用模組，見開發歷程.md）
# ==============================================================================

# 【R88新增，R95搬移】門檻集中管理——側欄面板即時覆寫透過get_threshold()讀取。
PE_LANDMINE = 30.0

DEFAULT_THRESHOLDS = {
    'vol_ratio_low': 0.6,      # 量縮沉澱門檻（查10「量縮+融資減少」用）
    'vol_ratio_surge': 2.0,    # 爆量門檻（查1/查4主升段/is_volume_dump用）
    'six_day_gain_watch': 20,  # 六日累計漲跌｜watch等級門檻
    'six_day_gain_high': 32,   # 六日累計漲跌｜high等級門檻
    'div_yield_min': 4.5,      # 【2026-10-17】查11 殖利率下限（老闆可在網頁側欄自訂，存 system_config.div_yield_min，排程也讀）
}


# ==============================================================================
# 【2026-10-17 老闆確認】查指令「名實相符」所需的共用特徵。線上掃描（排程／網頁）與回測三處都呼叫同一個函式，
# 規則保證一致。輸入日K（Open/High/Low/Close/Volume，最後一列＝判斷日），缺資料的欄位回 None（規則端一律保守判不通過）。
# ==============================================================================
def compute_rule_features(hist):
    out = {"kd_cross_today": None, "uptrend": None, "ma60_rising": None, "near_ma20_pct": None,
           "ma_converge_prev": None, "above_all_ma": None, "is_red": None, "hi20_break": None, "today_up": None,
           "limit_up_close": None, "uptrend_prev": None}
    try:
        if hist is None or len(hist) < 62:
            return out
        h = hist.tail(90)
        c = h["Close"].astype(float)
        o = h["Open"].astype(float)
        ma5, ma10, ma20, ma60 = (c.rolling(n).mean() for n in (5, 10, 20, 60))
        lo9, hi9 = h["Low"].astype(float).rolling(9).min(), h["High"].astype(float).rolling(9).max()
        k = ((c - lo9) / (hi9 - lo9 + 1e-9) * 100).bfill().ffill().ewm(com=2, adjust=False).mean()
        d = k.ewm(com=2, adjust=False).mean()
        p = float(c.iloc[-1])
        out["kd_cross_today"] = bool(k.iloc[-2] <= d.iloc[-2] and k.iloc[-1] > d.iloc[-1])
        out["uptrend"] = bool(p > ma20.iloc[-1] > ma60.iloc[-1] and ma20.iloc[-1] > ma20.iloc[-6])
        out["ma60_rising"] = bool(ma60.iloc[-1] > ma60.iloc[-21]) if pd.notna(ma60.iloc[-21]) else None
        out["near_ma20_pct"] = round((p / float(ma20.iloc[-1]) - 1) * 100, 3)
        p5, p10, p20 = float(ma5.iloc[-2]), float(ma10.iloc[-2]), float(ma20.iloc[-2])
        out["ma_converge_prev"] = bool((max(p5, p10, p20) - min(p5, p10, p20)) / float(c.iloc[-2]) <= 0.02)
        out["above_all_ma"] = bool(p > max(float(ma5.iloc[-1]), float(ma10.iloc[-1]), float(ma20.iloc[-1])))
        out["is_red"] = bool(p > float(o.iloc[-1]))
        out["hi20_break"] = bool(p >= float(c.iloc[-20:].max()) - 1e-9)
        out["today_up"] = bool(p > float(c.iloc[-2]))
        # 【2026-10-17】查7 隔日沖漲停：漲≥9.5% 且收在最高價；前一天收在上揚的 MA20 之上（與 overnight_bt 回測同定義）
        hh = h["High"].astype(float)
        out["limit_up_close"] = bool(p / float(c.iloc[-2]) - 1 >= 0.095 and p >= float(hh.iloc[-1]) * 0.999)
        out["uptrend_prev"] = bool(float(c.iloc[-2]) > float(ma20.iloc[-2]) and float(ma20.iloc[-2]) > float(ma20.iloc[-7]))
    except Exception:  # noqa: BLE001
        pass
    return out


def rev_cycle_up(yoys, min_improve=5.0):
    """查3「循環」：營收年增率近 3 個月平均比前 3 個月平均改善 ≥ min_improve 個百分點（景氣循環由谷底回升）。
    yoys：依月份由舊到新的年增率序列（只含當時已公告者）。不足 6 個月回 None。"""
    v = [float(x) for x in (yoys or []) if x is not None]
    if len(v) < 6:
        return None
    return bool(sum(v[-3:]) / 3 - sum(v[-6:-3]) / 3 >= min_improve)


def get_threshold(key):
    """
    統一的門檻讀取入口——優先讀st.session_state裡使用者透過側欄調整的
    override值，沒調整過（或st不可用，例如排程環境）就退回DEFAULT_THRESHOLDS
    的預設值。見檔案開頭「唯一例外」的說明，這裡的try/except是刻意設計、
    不是隨手防呆。
    """
    try:
        return st.session_state.get(f'threshold_override_{key}', DEFAULT_THRESHOLDS[key])
    except Exception:
        return DEFAULT_THRESHOLDS[key]


# 【2026-10-16】回測用「隨機基準」：每個交易日都算一次（等同隨機進場），讓查X勝率可以跟它比，看有沒有真的贏。
BASELINE_CMD = "隨機基準(全部交易日)"


def evaluate_single_condition(cmd, card, c_sources=None, selected_k_patterns=None):
    """
    單一濾網條件判斷，從即時掃描迴圈抽出成共用函式，正式掃描（AND 多條件）
    與回測（逐條件分開驗證命中率）都呼叫這裡，兩邊規則保證一致。
    """
    if cmd == BASELINE_CMD:
        return True
    c_sources = c_sources or set()
    selected_k_patterns = selected_k_patterns or []
    c_price = float(card.get('price', 0) or 0)
    c_ma60 = float(card.get('ma60', 0) or 0)
    c_vol_ratio = float(card.get('vol_ratio', 0) or 0)
    c_tbuy = float(card.get('t_buy', 0) or 0)
    c_fbuy = float(card.get('f_buy', 0) or 0)
    c_margin = float(card.get('margin_diff', 0) or 0)
    c_has_margin = bool(card.get('has_margin'))
    c_rev_yoy = card.get('rev_yoy')
    c_kdj = str(card.get('kdj_str', ''))
    c_k_val = card.get('k_val')

    # 【R74】法人資料不足時，依賴籌碼的指令（查3 地雷判斷、查4、查5）不得通過。
    if card.get('inst_missing') and ("查3." in cmd or "查4." in cmd or "查5." in cmd):
        return False

    if "情報雷達：" in cmd:
        return cmd.split("情報雷達：")[-1].strip() in c_sources
    if "情報黃金交叉" in cmd:
        return len(c_sources) >= 2
    # 【2026-10-17 老闆確認，名實相符版】缺特徵（None）一律判不通過；舊定義與 5 年回測見《查指令深度回測與三關回測_20261017》。
    if "查1." in cmd:
        # 主升段突擊：上升趨勢（收>MA20>MA60 且 MA20 上揚）＋第一根攻擊紅K＋爆量＋KD「當天」黃金交叉且 K>50
        return bool(card.get('is_first_red') and c_vol_ratio >= get_threshold('vol_ratio_surge')
                    and card.get('kd_cross_today') and c_k_val is not None and c_k_val > 50 and card.get('uptrend'))
    if "查2." in cmd:
        # 魚頭慢伏支撐：季線上揚、收在季線上、貼著 MA20（0~5%）、量縮（量比≤1）
        _n = card.get('near_ma20_pct')
        return bool(card.get('ma60_rising') and c_price > c_ma60 and _n is not None and 0 <= _n <= 5 and 0 < c_vol_ratio <= 1.0)
    if "查3." in cmd:
        from pe_quality import problem, strict_enabled
        if strict_enabled() and 'pe_quality' in card and problem(card['pe_quality']):   # 【R76】候選策略，預設關
            return False
        # 價值投資與循環：價值分數≥60、非地雷、營收年增率近 3 月比前 3 月改善≥5 個百分點（循環回升）
        return bool(int(card.get('value_score', 0) or 0) >= 60 and not card.get('landmine') and card.get('rev_cycle_up'))
    if "查4." in cmd:
        return bool(c_tbuy > 0)
    if "查5." in cmd:
        # 外資買超＋融資確定減少（沒有融資資料＝該股不能融資，不再當成「融資減少」）
        return bool(c_fbuy > 0 and c_has_margin and c_margin < 0)
    if "查6." in cmd:
        # 營收雙增：年增>20%、月增>0。【2026-10-17 老闆決定】拿掉「創 20 日新高＋量比≥1.5」——5 年回測加突破後
        # 變追高（樣本外 −1.24%），只看雙增：10 日超額 +0.21%（樣本內 +0.32／樣本外 +0.07）。
        _mom = card.get('rev_mom')
        return bool(c_rev_yoy is not None and c_rev_yoy > 20 and _mom is not None and _mom > 0)
    if "查7." in cmd:
        # 隔日沖漲停：漲停收盤＋前一天上升趨勢＋大盤多頭（加權>MA60；沒有大盤資料時不擋）。用法＝持有者隔天開盤賣（見 CMD_TIP）
        return bool(card.get('limit_up_close') and card.get('uptrend_prev') and card.get('mkt_bull') is not False)
    if "查8." in cmd:
        # 昨日強勢動能延續：前一日漲>5% 且今天收盤續漲
        return bool(card.get('is_yesterday_strong') and card.get('today_up'))
    if "查9." in cmd:
        # 均線糾結爆量突破：前一日 MA5/10/20 糾結（差距≤2%）＋爆量＋收盤站上三條均線且收紅
        return bool(card.get('ma_converge_prev') and c_vol_ratio >= get_threshold('vol_ratio_surge')
                    and card.get('above_all_ma') and card.get('is_red'))
    if "查10." in cmd:
        # 籌碼沉澱量縮潛伏：量縮＋融資確定減少（沒有融資資料不再放行）
        return bool(0 < c_vol_ratio <= get_threshold('vol_ratio_low') and c_has_margin and c_margin < 0)
    if "查11." in cmd:
        return bool(float(card.get('div_yield', 0) or 0) >= float(get_threshold('div_yield_min')))
    if "查12." in cmd:
        hit = [x.get('text') for x in card.get('detected_patterns', [])]
        return bool(selected_k_patterns and any(p in t for t in hit for p in selected_k_patterns))
    return False


# 【2026-10-17 老闆指示】查指令角色標示（只改顯示，不改指令代碼／勝率對照用的名稱）。依 5 年回測決定，見《查指令新規則回測與最佳方案_20261017》。
CMD_ROLE = {"查2.": "做多主力", "查3.": "做多主力", "查1.": "警示", "查9.": "警示"}   # 查1／查9：5 年回測勝率 48%、樣本外超額為負 → 標「警示」；查7／查8 名稱本身已說明用法，不再加角色
# 【2026-10-17 五點方案】查5、查10 回測無超額，移出隔夜掃描與手動掃描選單（判斷規則保留，戰卡仍可參考）。
CMD_RETIRED = ("查5.", "查10.")
# 做多主力清單上的標註文字（其他查X 不再單獨列清單，改標在做多主力股票上）
CMD_TAG_TEXT = {"查7.": "🎲查7漲停隔日賣", "查1.": "⚠️查1追高突擊", "查9.": "⚠️查9糾結爆量", "查4.": "查4投信買超", "查6.": "查6營收雙增",
                "查8.": "🩳查8開高放空", "查11.": "查11高殖利率", "查12.": "ℹ️查12看漲K線（單獨無優勢，僅參考）"}


# 【2026-10-20 老闆：查的指令名稱改成一看就懂、不用太多字】只改「顯示」；指令代碼（查N.）、資料庫已存名稱、勝率對照用的完整名稱都不動。
CMD_SHORT = {"查1.": "追高突擊", "查2.": "拉回守線", "查3.": "價值轉強", "查4.": "投信買超", "查5.": "外資買超",
             "查6.": "營收雙增", "查7.": "漲停隔日賣", "查8.": "開高放空", "查9.": "糾結爆量", "查10.": "量縮籌碼穩",
             "查11.": "高殖利率", "查12.": "看漲K線"}


def cmd_short_name(cmd):
    """「查3.價值投資與循環」→「查3 價值轉強」；不在對照表（如情報雷達）原樣回傳。"""
    import re as _re
    m = _re.match(r"\s*(查\s*\d+)\s*\.", str(cmd))
    if m:
        key = m.group(1).replace(" ", "") + "."
        if key in CMD_SHORT:
            return f"{key[:-1]} {CMD_SHORT[key]}"
    return str(cmd)


def cmd_display_name(cmd):
    """「查3.價值投資與循環」→「查3 價值轉強（做多主力）」；沒有角色的只換短名。"""
    short = cmd_short_name(cmd)
    for k, role in CMD_ROLE.items():
        if str(cmd).startswith(k):
            return f"{short}（{role}）"
    return short


def _cmd_prefix(cmd):
    import re as _re
    m = _re.match(r"\s*(查\s*\d+)\s*\.?", str(cmd))
    return (m.group(1).replace(" ", "") + ".") if m else None


def cmd_tags(matched, exclude=("查2.", "查3.")):
    """做多主力股票的標註：把其他命中的查X 轉成短標籤（情報類只標「情報」）。"""
    out = []
    for c in matched or []:
        p = _cmd_prefix(c)
        if p in exclude:
            continue
        if "情報" in str(c):
            t = "📡情報黃金交叉" if "黃金交叉" in str(c) else "📡情報"
        else:
            t = CMD_TAG_TEXT.get(p) or (p.rstrip(".") if p else str(c))
        if t not in out:
            out.append(t)
    return "｜".join(out)


def split_long_main(rows):
    """隔夜掃描結果分組：main＝查3∧查2（做多主力）、single＝只中查3 或查2 其一、short＝查8（空方候選）、
    other＝其餘（只當參考）。每列加上 'tags'。依 5 年回測：查3∧查2 10 日超額 +1.08%（樣本內外一致），單一查3 +0.45%、查2 +0.30%。"""
    main, single, short, other, od = [], [], [], [], []
    for r in rows or []:
        ps = {_cmd_prefix(c) for c in (r.get("matched_commands") or [])}
        r = dict(r)
        r["tags"] = cmd_tags(r.get("matched_commands"))
        if "查2." in ps and "查3." in ps:
            main.append(r)
        elif "查2." in ps or "查3." in ps:
            single.append(r)
        elif "查7." in ps:
            od.append(r)
        elif "查8." in ps:
            short.append(r)
        else:
            other.append(r)
    warn = lambda x: ("⚠️" in x["tags"], -(x.get("score") or 0))  # noqa: E731  無警示的排前面
    return {"main": sorted(main, key=warn), "single": sorted(single, key=warn), "od": od, "short": short, "other": other}


# 【2026-10-17 老闆：標註不能只寫查X、要滑過去看得懂】每個查X 的白話說明＋回測數據（數據由頁面從最新 5 年回測報告帶入）。
CMD_TIP = {
    "查1.": ("⚠️查1追高突擊", "主升段突擊：上升趨勢、KD 當天金叉、第一根攻擊紅K、爆量。屬追高型，勝率低、靠少數大漲撐平均，需停損。", "c1"),
    "查2.": ("查2拉回守線", "魚頭慢伏：季線上揚、收在季線上、離 MA20 0~5%、量縮（量比≤1）。拉回不破的整理型。", "c2"),
    "查3.": ("查3價值轉強", "價值投資與循環：價值分≥60、非地雷股、營收年增率近 3 月比前 3 月改善≥5 個百分點。", "c3"),
    "查4.": ("查4投信買超", "投信作帳：投信當日買超。季底前一個月反而最弱。", "c4"),
    "查5.": ("查5外資買超", "外資買超＋融資減少（已移出選股，只當參考）。", "c5"),
    "查6.": ("查6營收雙增", "營收雙增：月營收年增>20% 且月增>0。", "c6"),
    "查7.": ("🎲查7漲停隔日賣", "隔日沖漲停：今天漲停收盤（漲≥9.5% 且收在最高）、前一天在上揚的 MA20 之上、大盤在季線上。"
             "5 年回測（隨機 300 檔、2,181 筆）：今天收盤買、明天開盤賣，扣成本每筆 +2.07%、勝率 70%（2024/3 前 +1.86%／後 +2.16%）；"
             "明天收盤才賣 +1.49%（開盤賣較好）；明天開盤追買再收盤賣 −0.97%（不要追）；明天開高>1% 開盤當沖空 +0.46%（前段只有 +0.25%，不建議）。"
             "大盤空頭時開盤賣只有 +0.69%、2024/3 後 −0.02% → 只在多頭用。注意：漲停鎖死時收盤常買不到，實際成交多半是鎖得較鬆的，結果可能偏樂觀。", None),
    "查8.": ("🩳查8開高放空", "昨天漲>5% 且今天續漲（隔日沖大戶隔天早上倒貨）。用法＝做空，而且只做當沖：5 年回測（隨機 300 檔、5,783 筆）"
             "隔天（第3天）開盤比前收高>1% 時開盤放空、收盤回補，扣成本每筆 +0.62%（2,147 筆、勝率 54%，2024/3 前 +0.72%／後 +0.57%）；"
             "沒開高只有 +0.02%；空單留過夜 −0.52%；大盤空頭時當沖空 −0.47%（只在多頭做）。"
             "當做多：10 日比大盤 −0.33%；隔日沖買進（收盤買、隔天開盤賣）每筆 −0.2%~−0.3%，都不做。", None),
    "查9.": ("⚠️查9糾結爆量", "均線糾結爆量突破：前一天均線糾結、今天爆量站上三線收紅。回測扣大盤後為負，當追高警示。", "c9"),
    "查10.": ("查10量縮籌碼穩", "量縮＋融資減少（已移出選股，只當參考）。", "c10"),
    "查11.": ("查11高殖利率", "目前殖利率≥門檻（側欄可調）。只是殖利率篩選，與除息日遠近無關，不是買進訊號；看近 5 年填息紀錄。", None),
    "查12.": ("查12看漲K線", "K線型態：長紅吞噬／紅三兵／低檔長紅等看漲型態。", None),
}
_POOL_LABEL = {"random": "隨機抽樣上市股", "turnover": "成交值前段熱門股"}


def _fmt_pct(x):
    try:
        return f"{float(x):+.2f}%"
    except (TypeError, ValueError):
        return "—"


def cmd_stats_text(key, report):
    """從 cmd_deep_bt 報告取一個規則的 5 年回測重點，回傳一句白話；沒有資料回空字串。"""
    if not key or not report or key not in report:
        return ""
    e = report[key] or {}
    a = (e.get("all") or {}).get("r10") or {}
    n = (e.get("all") or {}).get("n")
    if not n:
        return ""
    meta = report.get("_meta") or {}
    pm = str(meta.get("pool_mode") or "")
    pool = _POOL_LABEL["random"] if pm.startswith("random") else _POOL_LABEL["turnover"]
    txt = (f"5 年回測（{pool} {meta.get('pool', '')} 檔）：買進後 10 日比大盤平均 {_fmt_pct(a.get('ex'))}，"
           f"{n} 筆、上漲機率 {a.get('win_raw', '—')}%、t {a.get('t', '—')}；"
           f"2024/3 以前 {_fmt_pct(((e.get('IS') or {}).get('r10') or {}).get('ex'))}、以後 {_fmt_pct(((e.get('OOS') or {}).get('r10') or {}).get('ex'))}。")
    rg = e.get("regime") or {}
    if (rg.get("bull") or {}).get("n"):
        txt += f"大盤多頭 {_fmt_pct(rg['bull'].get('ex10'))}／空頭 {_fmt_pct((rg.get('bear') or {}).get('ex10'))}。"
    sz = e.get("size") or {}
    if (sz.get("small") or {}).get("n"):
        txt += f"小型股 {_fmt_pct(sz['small'].get('ex10'))}／大型股 {_fmt_pct((sz.get('large') or {}).get('ex10'))}。"
    return txt


def _esc(x):
    return str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "&#39;").replace('"', "&quot;")


def chip_html(label, tip, color="#555"):
    """滑過（手機點一下）顯示說明的小標籤；沿用頁面既有的 .m-tooltip 樣式。"""
    return (f"<span class='m-tooltip' style='border:1px solid {color};border-radius:10px;padding:0 6px;margin:1px 3px 1px 0;"
            f"font-size:12px;white-space:nowrap;border-bottom:1px solid {color};'>{_esc(label)}"
            f"<span class='m-tooltiptext' style='width:min(320px,80vw);white-space:normal;'>{_esc(tip)}</span></span>")


SMALLCAP_TIP = ("小型股：近 5 日平均成交金額排在上市股後 1/3。5 年回測（隨機 300 檔）追強勢股（昨漲>5% 今天續漲）小型股 10 日比大盤 −1.72%、"
                "大型股 +0.87% → 小型股不追價；拉回型的做多主力（查3∧查2）小型股 +1.33%，不受影響。")


def tags_html(matched, report=None, small=None, small_tip=None, exclude=("查2.", "查3."), stats=True):
    """做多主力等清單的「標註」欄 HTML：每個其他命中的查X 一個可滑過的標籤（白話說明＋5 年回測數據）；小型股加提醒標籤。"""
    out = []
    seen = set()
    for c in matched or []:
        p = _cmd_prefix(c)
        if p in exclude or p in seen:
            continue
        seen.add(p)
        if "情報" in str(c):
            lab = "📡情報黃金交叉" if "黃金交叉" in str(c) else "📡情報"
            out.append(chip_html(lab, f"{c}：情報雷達來源的推薦（新聞／券商報告等），尚無 5 年回測。", "#5dade2"))
            continue
        base = CMD_TIP.get(p)
        if not base:
            out.append(chip_html(p.rstrip(".") if p else str(c), str(c)))
            continue
        lab, desc, key = base
        col = "#e67e22" if lab.startswith("⚠️") else ("#2ecc71" if lab.startswith("🩳") else "#888")
        if not stats:   # 【R73】唯讀：只留白話說明，回測數字不給
            desc = desc.split("5 年回測")[0].split("回測")[0]
        out.append(chip_html(lab, desc + (" " + cmd_stats_text(key, report) if key and stats else ""), col))
    if small:
        out.append(chip_html("⚠️小型股", small_tip or SMALLCAP_TIP, "#e74c3c"))
    return "".join(out) or "—"


def evaluate_scan_conditions(selected_cmds, card, c_sources=None, selected_k_patterns=None):
    """即時掃描用：AND 所有已選條件。"""
    for cmd in selected_cmds:
        if not evaluate_single_condition(cmd, card, c_sources, selected_k_patterns):
            return False
    return True


def detect_k_line_patterns_v152(df, atr_val):
    patterns = []
    if len(df) < 5:
        return patterns
    if pd.isna(atr_val) or atr_val == 0:
        atr_val = df['Close'].iloc[-1] * 0.02

    c0, c1, c2 = float(df['Close'].iloc[-1]), float(df['Close'].iloc[-2]), float(df['Close'].iloc[-3])
    o0, o1, o2 = float(df['Open'].iloc[-1]), float(df['Open'].iloc[-2]), float(df['Open'].iloc[-3])
    is_significant = abs(c0 - o0) > atr_val * 0.5

    avg_body_3 = (abs(c0 - o0) + abs(c1 - o1) + abs(c2 - o2)) / 3.0
    three_body_ok = avg_body_3 > atr_val * 0.3

    if (c0 > o0) and is_significant:
        if (c1 < o1) and c0 > o1 and o0 < c1:
            patterns.append({"text": "長紅吞噬", "class": "tag-red"})
        else:
            patterns.append({"text": "低檔長紅", "class": "tag-red"})
    if (c0 > o0) and (c1 > o1) and (c2 > o2) and (c0 > c1 > c2) and three_body_ok:
        patterns.append({"text": "紅三兵", "class": "tag-red"})
    if (c0 < o0) and is_significant:
        if (c1 > o1) and c0 < o1 and o0 > c1:
            patterns.append({"text": "長黑吞噬", "class": "tag-green"})
        else:
            patterns.append({"text": "高檔長黑", "class": "tag-green"})
    if (c0 < o0) and (c1 < o1) and (c2 < o2) and (c0 < c1 < c2) and three_body_ok:
        patterns.append({"text": "黑三兵", "class": "tag-green"})

    if not patterns and len(df) >= 20:
        recent5_range = float(df['High'].tail(5).max() - df['Low'].tail(5).min())
        avg20_daily_range = float((df['High'].tail(20) - df['Low'].tail(20)).mean())
        if avg20_daily_range > 0 and recent5_range < avg20_daily_range * 2.2:
            patterns.append({"text": "壓縮盤整", "class": "tag-neutral"})
    return patterns


# 【R95】原本掛@st.cache_data(ttl=21600)，搬進core.py後拿掉這個裝飾器
# （排程環境沒有streamlit runtime），改用模組層級dict做同一process內的
# 簡單記憶體快取——同一次回測/排程執行最多真正抓一次大盤歷史，效果足夠。
_TWII_REGIME_CACHE = {}
# 【R98新增，策略統計驗證模組需要大盤同期報酬對比】跟_TWII_REGIME_CACHE
# 共用同一次yfinance呼叫抓到的Close序列，不重新打一次API——
# fetch_twii_regime_history()和fetch_twii_price_history()誰先被呼叫，
# 就順便把兩個快取都填好，避免同一次回測執行內對TWII打兩次yfinance。
_TWII_PRICE_CACHE = {}


def _load_twii_history(years):
    """
    【R98新增】共用的TWII歷史抓取，同時填好_TWII_REGIME_CACHE跟
    _TWII_PRICE_CACHE兩個快取，避免fetch_twii_regime_history()和
    fetch_twii_price_history()各自獨立呼叫yfinance造成重複網路成本。
    這支函式不對外開放，只給那兩支對外函式共用呼叫。
    """
    try:
        twii = yf.Ticker("^TWII", session=_SESSION)
        df = twii.history(period=f"{years}y", auto_adjust=False, timeout=10)
        if df.empty:
            _TWII_REGIME_CACHE[years] = None
            _TWII_PRICE_CACHE[years] = None
            return
        df['MA20'] = df['Close'].rolling(20).mean()
        regime = (df['Close'] > df['MA20'])
        regime.index = df.index.strftime('%Y-%m-%d')
        _TWII_REGIME_CACHE[years] = regime
        price = df['Close'].copy()
        price.index = df.index.strftime('%Y-%m-%d')
        _TWII_PRICE_CACHE[years] = price
    except Exception as e:
        print(f"[_load_twii_history-診斷] 抓大盤TWII歷史失敗：{type(e).__name__}: {e}")
        _TWII_REGIME_CACHE[years] = None
        _TWII_PRICE_CACHE[years] = None


def fetch_twii_price_history(years):
    """
    【R98新增，策略統計驗證模組(多天期報酬矩陣)用】回傳TWII歷史收盤價
    Series（index是'%Y-%m-%d'字串日期），供計算「買進個股同時買進大盤」
    的同期報酬對比使用。跟fetch_twii_regime_history()共用同一次yfinance
    呼叫（見_load_twii_history），呼叫這支之前如果regime快取還沒填，
    這裡會順便把它也填好，兩支函式誰先呼叫都行，不會重複打API。

    回傳None代表抓取失敗（誠實回報，呼叫端需要自行處理大盤對比缺值的
    情況，不強行假裝有資料）。
    """
    if years not in _TWII_PRICE_CACHE:
        _load_twii_history(years)
    return _TWII_PRICE_CACHE.get(years)


def fetch_twii_regime_history(years):
    """抓 TWII 歷史，算出每一天的 20MA 位階，回測時用日期查表，不用每檔股票各抓一次大盤。
    【R98修改】改用共用的_load_twii_history()，同時把fetch_twii_price_history()
    要用的收盤價快取也一併填好，兩支函式不再各自獨立打yfinance。"""
    if years not in _TWII_REGIME_CACHE:
        _load_twii_history(years)
    return _TWII_REGIME_CACHE.get(years)


def probe_price_data_availability(symbols, years=2):
    """
    【R95續5新增】診斷用途——total_sample_count=0時，光靠單一檔(2330)探測
    只能知道「yfinance整體連不連得通」，沒辦法回答「這批symbols裡到底有
    幾檔真的抓得到堪用的價格資料」。這裡用跟_filter_backtest_one_stock
    完全相同的抓價邏輯(.TW失敗才退.TWO、len<40視為不堪用)單獨跑一次，
    只做這一步、不算任何濾網條件，成本遠低於完整回測，適合在「技術面0筆」
    時額外呼叫一次來源分解，而不是繼續猜測。

    回傳dict：{'usable': N, 'empty_or_short': N, 'total': N}。
    """
    usable, bad = 0, 0
    for stock_code in symbols:
        try:
            tk_obj = yf.Ticker(f"{stock_code}.TW", session=_SESSION)
            df = tk_obj.history(period=f"{years}y", auto_adjust=False, timeout=10)
            if df.empty:
                tk_obj = yf.Ticker(f"{stock_code}.TWO", session=_SESSION)
                df = tk_obj.history(period=f"{years}y", auto_adjust=False, timeout=10)
            df = df.dropna(subset=['Close'])
            if df.empty or len(df) < 40:
                bad += 1
            else:
                usable += 1
        except Exception:
            bad += 1
    return {'usable': usable, 'empty_or_short': bad, 'total': len(symbols)}


def _filter_backtest_one_stock(stock_code, years, selected_cmds, selected_k_patterns,
                                token, twii_regime, market_bull_filter, dividend_db=None):
    """
    【R95：dividend_db改為外部傳入】原本直接讀v160.py的模組全域DIVIDEND_DB，
    搬進共用模組後不能再這樣做（core.py不能反向依賴v160.py，否則循環
    import）。呼叫端（網頁版傳DIVIDEND_DB、排程版可以傳自己抓到的股利dict
    或直接傳None——查11殖利率條件在沒有股利資料時就是「不符合」，不會出錯，
    只是那個濾網樣本會變少，不影響其他濾網的回測）。
    """
    rows = []
    dividend_db = dividend_db or {}
    try:
        tk_obj = yf.Ticker(f"{stock_code}.TW", session=_SESSION)
        df = tk_obj.history(period=f"{years}y", auto_adjust=False, timeout=10)
        if df.empty:
            tk_obj = yf.Ticker(f"{stock_code}.TWO", session=_SESSION)
            df = tk_obj.history(period=f"{years}y", auto_adjust=False, timeout=10)
        df = df.dropna(subset=['Close'])
        if df.empty or len(df) < 40:
            return rows
    except Exception:
        return rows

    df = df.copy()
    df['MA5'] = df['Close'].rolling(5).mean()
    df['MA20'] = df['Close'].rolling(20).mean()
    df['MA60'] = df['Close'].rolling(60).mean()
    df['Vol_5MA'] = df['Volume'].rolling(5).mean()
    df['ATR'] = calculate_atr(df, 14)
    low_min, high_max = df['Low'].rolling(9).min(), df['High'].rolling(9).max()
    rsv = (df['Close'] - low_min) / (high_max - low_min + 1e-9) * 100
    calc_k = rsv.bfill().ffill().ewm(com=2, adjust=False).mean()
    df['K'] = calc_k
    df['D'] = calc_k.ewm(com=2, adjust=False).mean()
    date_strs = df.index.strftime('%Y-%m-%d')

    need_inst = any(("查4." in c or "查5." in c or "查10." in c or "查3." in c) for c in selected_cmds)
    need_kline = any("查12." in c for c in selected_cmds)
    need_pe = any("查3." in c for c in selected_cmds)

    inst_hist = fetch_institutional_history(stock_code, years, token) if need_inst else None
    rev_hist = fetch_revenue_history_lagged(stock_code, years, token) if any(
        ("查6." in c or "查3." in c) for c in selected_cmds) else None
    div_info = dividend_db.get(stock_code)
    cash_div = div_info.get('cash', 0.0) if div_info else 0.0

    pe_hist = None
    if need_pe:
        _pe_hist_df = fetch_pe_history(stock_code, token, years=years + 3)
        if _pe_hist_df is not None and not _pe_hist_df.empty and 'PER' in _pe_hist_df.columns:
            _s = _pe_hist_df.dropna(subset=['PER']).set_index('date')['PER']
            _s = _s[_s > 0].sort_index()
            pe_hist = _s if not _s.empty else None

    for i in range(20, len(df) - 10):
        d = date_strs[i]
        # 【R96新增，強化防護】原本這段迴圈完全沒有try/except，單一天
        # 出錯會讓整檔股票近2年回測資料全部作廢（一個角落的型別問題能讓
        # 60檔全部0樣本的根因）。加上後單一天出錯只跳過那天，不拖累整批。
        try:
            curr_price = float(df['Close'].iloc[i])
            open_price = float(df['Open'].iloc[i])
            prev_price = float(df['Close'].iloc[i - 1])
            prev2_price = float(df['Close'].iloc[i - 2])
            ma5 = float(df['MA5'].iloc[i])
            ma20 = float(df['MA20'].iloc[i])
            ma60_v = df['MA60'].iloc[i]
            ma60 = float(ma60_v) if pd.notna(ma60_v) else ma20
            vol_today = float(df['Volume'].iloc[i])
            vol_5ma = float(df['Vol_5MA'].iloc[i])
            atr = float(df['ATR'].iloc[i]) if pd.notna(df['ATR'].iloc[i]) else 0.0
            if pd.isna(ma5) or pd.isna(ma20) or pd.isna(vol_5ma) or vol_5ma <= 0:
                continue
            vol_ratio = vol_today / vol_5ma

            prev_gain = ((prev_price - prev2_price) / prev2_price * 100) if prev2_price > 0 else 0.0
            is_yesterday_strong = prev_gain > 5.0

            o1, c1 = float(df['Open'].iloc[i - 1]), prev_price
            body_ref = atr if atr > 0 else curr_price * 0.02
            is_first_red = (curr_price > open_price) and (c1 < o1) and (abs(curr_price - open_price) > body_ref * 0.5)

            k_v, d_v = float(df['K'].iloc[i]), float(df['D'].iloc[i])
            kdj_str = f"金叉 (K:{k_v:.1f})" if k_v > d_v else f"死叉 (K:{k_v:.1f})"

            detected_patterns = detect_k_line_patterns_v152(df.iloc[:i + 1], atr) if need_kline else []

            f_buy = t_buy = margin_diff = 0.0
            has_margin = False
            if inst_hist is not None and d in inst_hist.index:
                row = inst_hist.loc[d]
                f_buy = float(row.get('f_buy', 0.0) or 0.0)
                t_buy = float(row.get('t_buy', 0.0) or 0.0)
                _raw_margin = row.get('margin_diff')
                has_margin = pd.notna(_raw_margin)
                margin_diff = float(_raw_margin) if has_margin else 0.0

            rev_yoy, rev_mom = _lookup_lagged_revenue(rev_hist, df.index[i]) if rev_hist is not None else (None, None)
            div_yield = (cash_div / curr_price * 100) if curr_price > 0 else 0.0

            value_score_hist, landmine_hist = 0, False
            if need_pe:
                pe_percentile_h, pe_raw_h = None, None
                if pe_hist is not None and d in pe_hist.index:
                    _cur_pe_h = pe_hist.loc[d]
                    if isinstance(_cur_pe_h, pd.Series):
                        _cur_pe_h = _cur_pe_h.iloc[-1]
                    pe_raw_h = float(_cur_pe_h)
                    _window_h = pe_hist[pe_hist.index < d]
                    if len(_window_h) >= 60:
                        pe_percentile_h = round(float((_window_h < pe_raw_h).mean() * 100), 1)

                _score = 40
                if pe_percentile_h is not None:
                    if pe_percentile_h <= 20:   _score += 30
                    elif pe_percentile_h <= 40: _score += 18
                    elif pe_percentile_h <= 60: _score += 5
                    elif pe_percentile_h <= 80: _score -= 10
                    else:                       _score -= 20
                elif pe_raw_h is not None:
                    if pe_raw_h <= 12:   _score += 20
                    elif pe_raw_h <= 18: _score += 10
                    elif pe_raw_h > PE_LANDMINE: _score -= 12
                else:
                    _score -= 15

                if rev_yoy is not None:
                    if rev_yoy > 20:    _score += 22
                    elif rev_yoy > 0:   _score += 12
                    elif rev_yoy < -10: _score -= 18
                    elif rev_yoy < 0:   _score -= 10

                if div_yield >= 4.5:  _score += 15
                elif div_yield >= 3.0: _score += 8

                value_score_hist = int(max(0, min(100, _score)))
                _is_expensive_h = ((pe_percentile_h is not None and pe_percentile_h >= 80)
                                   or (pe_percentile_h is None and pe_raw_h is not None and pe_raw_h > PE_LANDMINE))
                _f_5d_h = 0.0
                if inst_hist is not None and not inst_hist.empty:
                    _window_dates_h = date_strs[max(0, i - 4): i + 1]
                    _avail_h = inst_hist.reindex(_window_dates_h)['f_buy'].fillna(0.0)
                    if len(_avail_h) > 0:
                        _f_5d_h = float(_avail_h.sum())
                landmine_hist = bool(_is_expensive_h and (rev_yoy is not None and rev_yoy < 0) and _f_5d_h < 0)

            market_bull = True
            if market_bull_filter and twii_regime is not None and d in twii_regime.index:
                market_bull = bool(twii_regime.loc[d])
            if market_bull_filter and not market_bull:
                continue

            card = {
                'price': curr_price, 'ma60': ma60, 'vol_ratio': vol_ratio,
                't_buy': t_buy, 'f_buy': f_buy, 'margin_diff': margin_diff, 'has_margin': has_margin,
                'rev_yoy': rev_yoy, 'kdj_str': kdj_str, 'k_val': round(k_v, 1), 'd_val': round(d_v, 1),
                'value_score': value_score_hist, 'landmine': landmine_hist,
                'is_first_red': is_first_red, 'is_yesterday_strong': is_yesterday_strong,
                'div_yield': div_yield, 'detected_patterns': detected_patterns,
                'rev_mom': rev_mom,
                'rev_cycle_up': rev_cycle_up(_rev_yoys_asof(rev_hist, df.index[i])) if rev_hist is not None else None,
            }
            card.update(compute_rule_features(df.iloc[max(0, i - 89): i + 1]))

            # 【R98續124修復，總指揮官指示】原本這裡是未來3個交易日的前瞻
            # 報酬——總指揮官反映台股一週5個交易日，用5天當窗口更貼近
            # 「一週後結果如何」這個波段判斷週期，比3天更有參考意義。
            # 這裡改成i+5，DB欄位名稱(win_rate_3d/avg_return_3d)保留不變
            # (改欄位名要動schema migration，範圍過大)，但內容語意已經是
            # 5個交易日的前瞻報酬——見下面summarize_filter_backtest()裡
            # 對應的說明。
            # 【2026-10-17 老闆確認】進場改「訊號日隔天開盤」：掃描在 22:00，實際買不到訊號日收盤（舊口徑有前視）。
            _entry = float(df['Open'].iloc[i + 1])
            if not _entry > 0:
                continue
            future_5d_ret = (float(df['Close'].iloc[i + 5]) - _entry) / _entry * 100
            future_10d_ret = (float(df['Close'].iloc[i + 10]) - _entry) / _entry * 100
            # 【2026-10-15】20 日前瞻：離資料尾端不足 20 日的訊號不當 0%（會被誤算成輸），標 None 讓彙總時略過
            future_20d_ret = ((float(df['Close'].iloc[i + 20]) - _entry) / _entry * 100
                              if i + 20 < len(df) else None)

            for cmd in selected_cmds:
                if evaluate_single_condition(cmd, card, None, selected_k_patterns):
                    rows.append({'stock': stock_code, 'date': d, 'filter': cmd,
                                'future_5d_ret': round(future_5d_ret, 2), 'future_10d_ret': round(future_10d_ret, 2),
                                'future_20d_ret': round(future_20d_ret, 2) if future_20d_ret is not None else None})
        except Exception as _e:
            print(f"[_filter_backtest_one_stock-診斷] {stock_code} {d} 這天判斷失敗，"
                  f"跳過這一天繼續：{type(_e).__name__}: {_e}")
            continue
    return rows


def run_filter_backtest(stock_list, years, selected_cmds, selected_k_patterns, use_market_regime,
                        token, dividend_db=None, progress_callback=None, max_workers=6):
    """
    多執行緒跑完整濾網回測。max_workers 刻意比技術面回測(8)低一點——這裡每個任務
    多打了法人籌碼/營收兩種歷史API，即使額度夠，也不必要對FinMind太密集併發。

    【R95】token/dividend_db改為必要／可選參數，呼叫端（網頁版get_active_
    fm_token()+DIVIDEND_DB，或未來排程自己的等價物）自己決定要傳什麼，
    這個函式本身不再依賴任何v160.py專屬的全域狀態。
    """
    twii_regime = fetch_twii_regime_history(years) if use_market_regime else None
    all_rows = []
    total = max(1, len(stock_list))

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(_filter_backtest_one_stock, code, years, selected_cmds,
                                   selected_k_patterns, token, twii_regime, use_market_regime,
                                   dividend_db): code
                  for code in stock_list}
        for i, future in enumerate(concurrent.futures.as_completed(futures)):
            if progress_callback:
                progress_callback(i + 1, total, futures[future])
            try:
                all_rows.extend(future.result())
            except Exception as e:
                # 【R95續7修復】原本except Exception: continue完全靜默吞掉
                # 例外，導致「60檔0筆樣本」查不出線索。現在印出來，排程端
                # 進GitHub Actions log、網頁版進Streamlit Cloud log，下次
                # 再發生有線索可查。
                print(f"[run_filter_backtest] {futures[future]} 回測失敗：{type(e).__name__}: {e}")
                continue

    return all_rows, summarize_filter_backtest(all_rows)


def summarize_filter_backtest(all_rows):
    """
    【R98續36修復，總指揮官對照外部App截圖反映】原本這個彙總函式只有
    「樣本數」這一欄默默存在，沒有任何視覺/文字上的小樣本警示——跟外部
    那個「命中率100.0%／1筆已驗證」用滿版大字顯示同一種問題(樣本太少
    卻給人統計上有意義的錯覺)。也完全沒有最大拉回(MDD)——只講平均報酬
    這種只報喜的數字，跟XQ「報酬與風險一次攤開」的精神不一致。

    這裡新增兩件事：
    1. 樣本數<30時，'樣本是否足夠'欄位標記False，UI呼叫端可以據此變色/
       加註警語(30這個門檻沿用專案既有慣例，見開發歷程.md「訊號次數<30
       樣本不足標示」)。
    2. 新增'5日最大拉回%'：把該濾網條件下所有訊號依日期排序、用
       future_5d_ret當作逐筆報酬率，累加成資金曲線後算峰值到谷底的
       最大跌幅——跟compute_risk_metrics()裡MDD的算法同一套邏輯，只是
       這裡的「一筆」是一次訊號觸發(不是一次完整進出場交易)，語意上
       回答的問題是「如果每次這個濾網觸發都照樣操作，連續運氣最差的
       時候會拉回多少」。

    【R98續124修復，總指揮官指示3日改5日】台股一週5個交易日，5天前瞻窗
    比3天更貼近「一週後結果如何」的波段判斷週期。這裡讀取的欄位已經在
    _filter_backtest_one_stock()/run_intel_radar_backtest()改成
    future_5d_ret(5個交易日的前瞻報酬)——輸出的dict key/DataFrame欄位
    名稱也跟著改成'5日勝率%'等，跟資料語意一致。寫進資料庫時
    (stage_filter_backtest)欄位名稱win_rate_3d/avg_return_3d保留不變
    (改名要動schema migration，範圍過大，且沒有功能上的必要)，只是
    現在這兩個欄位存的內容語意是5日，不是3日——網頁端顯示文字
    (dashangdao.py的_win_rate_badge等)已經對應改成「5日勝率」。
    """
    if not all_rows:
        return pd.DataFrame()
    df = pd.DataFrame(all_rows)
    summary_rows = []
    for f in sorted(df['filter'].unique()):
        subset = df[df['filter'] == f].copy()
        count = len(subset)

        # 【R98續36新增，R98續124改用5日報酬率】最大拉回：依日期排序後，
        # 用5日報酬率累加成資金曲線。
        max_dd = None
        if 'date' in subset.columns and count > 0:
            try:
                subset_sorted = subset.sort_values('date')
                cum_ret = 0.0
                peak = 0.0
                dd = 0.0
                for r in subset_sorted['future_5d_ret']:
                    if pd.isna(r):
                        continue
                    cum_ret += float(r)
                    peak = max(peak, cum_ret)
                    dd = max(dd, peak - cum_ret)
                max_dd = round(dd, 2)
            except Exception:
                max_dd = None

        def _h(col):
            # 【2026-10-15】各天期（5/10/20 日）：只用該天期真的有報酬資料的筆數當母數
            if col not in subset.columns:
                return 0, None, None
            v = pd.to_numeric(subset[col], errors='coerce').dropna()
            if v.empty:
                return 0, None, None
            return int(len(v)), round(float((v > 0).mean() * 100), 1), round(float(v.mean()), 2)

        n10, w10, a10 = _h('future_10d_ret')
        n20, w20, a20 = _h('future_20d_ret')
        summary_rows.append({
            '濾網條件': f, '樣本數': count,
            '樣本是否足夠': count >= 30,
            '5日勝率%': round((subset['future_5d_ret'] > 0).mean() * 100, 1),
            '5日平均報酬%': round(subset['future_5d_ret'].mean(), 2),
            '5日最大拉回%': max_dd,
            '10日平均報酬%': round(subset['future_10d_ret'].mean(), 2),
            '10日樣本數': n10, '10日勝率%': w10,
            '20日樣本數': n20, '20日勝率%': w20, '20日平均報酬%': a20,
        })
    return pd.DataFrame(summary_rows)


def summarize_filter_backtest_walkforward(all_rows, window_months=6):
    """
    【R77新增】回測引擎滾動驗證(Walk-Forward)——不要用整個回測區間算出單一
    固定的命中率，因為台股資金輪動快，某個濾網可能只在特定市場氣氛下有效，
    全區間平均會把「只在牛市有效」跟「任何時候都有效」混在一起，看不出差異。

    做法：把run_filter_backtest已經算好的all_rows按時間切成連續的滾動窗口
    (預設每6個月一個)，每個窗口各自算一次命中率。

    回傳DataFrame[濾網條件, 窗口, 樣本數, 5日勝率%, 5日平均報酬%]，依濾網、
    窗口時間排序；樣本數<5的窗口直接跳過，避免單筆極端值主導判讀。

    【R98續124修復，總指揮官指示3日改5日】run_filter_backtest()回傳的
    all_rows現在用future_5d_ret這個key(不再是future_3d_ret)，這裡跟著
    改，不然會直接KeyError——這支函式直接消費run_filter_backtest()的
    輸出，兩邊欄位名稱本來就要保持一致。
    """
    if not all_rows:
        return pd.DataFrame()
    df = pd.DataFrame(all_rows)
    df['date'] = pd.to_datetime(df['date'])
    df = df.sort_values('date')

    rows_out = []
    for f in sorted(df['filter'].unique()):
        subset = df[df['filter'] == f]
        if subset.empty:
            continue
        window_start = subset['date'].min()
        end = subset['date'].max()
        while window_start <= end:
            window_end = window_start + pd.DateOffset(months=window_months)
            win = subset[(subset['date'] >= window_start) & (subset['date'] < window_end)]
            if len(win) >= 5:
                rows_out.append({
                    '濾網條件': f,
                    '窗口': f"{window_start.strftime('%Y-%m')}~"
                            f"{(window_end - pd.DateOffset(days=1)).strftime('%Y-%m')}",
                    '樣本數': len(win),
                    '5日勝率%': round((win['future_5d_ret'] > 0).mean() * 100, 1),
                    '5日平均報酬%': round(win['future_5d_ret'].mean(), 2),
                })
            window_start = window_end
    return pd.DataFrame(rows_out)


# ==============================================================================
# 十二、情報雷達回測 + GitHub Actions排程自動化——R95續，讓排程版也能
# 用同一套邏輯。compute_forward_return/run_intel_radar_backtest原本在
# v160.py，搬過來時改成呼叫端先查好rows再傳進來（網頁版/排程版各自
# 用自己的Supabase client物件查，介面一致，不用core.py重新定義一套）。
# ==============================================================================
def compute_forward_return(symbol, base_price, intel_date_str, trading_days):
    """
    算某檔股票從 intel_date 起算、trading_days 個交易日後的報酬率。
    無未來函數：用歷史股價，若未到期（資料不足）回 None。
    base_price 為 0 時（儲存當下沒抓），從歷史補抓 intel_date 當天收盤當基準。
    """
    try:
        try:
            tk = yf.Ticker(f"{symbol}.TW", session=_SESSION)
        except Exception:
            tk = yf.Ticker(f"{symbol}.TW")
        hist = tk.history(period="6mo", timeout=8, auto_adjust=True)  # 回測：到期報酬在同一還原序列內計算，避免除權息跳空
        if hist.empty:
            try:
                tk = yf.Ticker(f"{symbol}.TWO", session=_SESSION)
            except Exception:
                tk = yf.Ticker(f"{symbol}.TWO")
            hist = tk.history(period="6mo", timeout=8, auto_adjust=True)  # 回測：同上（上櫃），還原價
        hist = hist.dropna(subset=['Close'])
        if hist.empty:
            return None
        hist.index = hist.index.strftime('%Y-%m-%d')
        dates = list(hist.index)
        after = [d for d in dates if d >= intel_date_str]
        if not after:
            return None
        if not base_price or base_price <= 0:
            base_price = float(hist.loc[after[0], 'Close'])
        if base_price <= 0 or len(after) <= trading_days:
            return None
        target_price = float(hist.loc[after[trading_days], 'Close'])
        return round((target_price - base_price) / base_price * 100, 2)
    except Exception:
        return None


def run_intel_radar_backtest(rows, selected_intel_cmds, cross_window_days=7):
    """
    情報雷達／情報黃金交叉 回測支援。rows是呼叫端已經查好的intel_performance
    全部紀錄(list[dict]，欄位symbol/source/tag/intel_date/base_price)——
    這裡不自己查Supabase，由呼叫端決定資料怎麼來（網頁版/排程版用法見本節
    開頭說明）。

    - 「情報雷達：X」單一來源：intel_performance裡source==X的每一筆都是一個
      訊號樣本，直接算forward return。
    - 「情報黃金交叉」：同一檔股票在cross_window_days天內被2個以上不同來源
      提及才算一次訊號——用「這個窗口內第一次湊到第2個不同來源」的那一天
      當訊號日，之後同一群消息不會被重複計入，避免同一波消息的樣本數被灌水。

    回傳all_rows（list[dict]，格式跟run_filter_backtest的all_rows一致）。
    """
    if not rows:
        return []

    single_source_cmds = {}
    want_cross = False
    for cmd in selected_intel_cmds:
        if "情報雷達：" in cmd:
            single_source_cmds[cmd.split("情報雷達：")[-1].strip()] = cmd
        elif "情報黃金交叉" in cmd:
            want_cross = True

    all_rows = []

    if single_source_cmds:
        for r in rows:
            src = r.get('source', '未知')
            if src not in single_source_cmds:
                continue
            sym, idate, bp = r.get('symbol'), r.get('intel_date'), r.get('base_price')
            if not sym or not idate:
                continue
            # 【R98續124修復】同一套3日→5日修法，見_filter_backtest_one_stock
            # 的說明——情報雷達類條件也要用同一個前瞻天數，不能技術面查X
            # 用5天、情報類卻還在用3天，兩邊混在同一張表比較會不一致。
            ret5 = compute_forward_return(sym, bp, idate, 5)
            ret10 = compute_forward_return(sym, bp, idate, 10)
            ret20 = compute_forward_return(sym, bp, idate, 20)
            if ret5 is None and ret10 is None and ret20 is None:
                continue
            all_rows.append({
                'stock': sym, 'date': idate, 'filter': single_source_cmds[src],
                'future_5d_ret': ret5 if ret5 is not None else 0.0,
                'future_10d_ret': ret10 if ret10 is not None else 0.0,
                'future_20d_ret': ret20,   # 缺值保持 None，彙總時略過（不當 0%）
            })

    if want_cross:
        by_symbol = {}
        for r in rows:
            sym = r.get('symbol')
            if sym and r.get('intel_date'):
                by_symbol.setdefault(sym, []).append(r)

        for sym, recs in by_symbol.items():
            recs_sorted = sorted(recs, key=lambda x: x['intel_date'])
            cluster_sources = set()
            last_date = None
            for r in recs_sorted:
                idate, src = r['intel_date'], r.get('source', '未知')
                try:
                    d_this = datetime.strptime(idate, '%Y-%m-%d')
                except Exception:
                    continue
                if last_date is not None and (d_this - last_date).days > cross_window_days:
                    cluster_sources = set()
                cluster_sources.add(src)
                last_date = d_this
                if len(cluster_sources) == 2:
                    ret5 = compute_forward_return(sym, r.get('base_price'), idate, 5)
                    ret10 = compute_forward_return(sym, r.get('base_price'), idate, 10)
                    ret20 = compute_forward_return(sym, r.get('base_price'), idate, 20)
                    if ret5 is None and ret10 is None and ret20 is None:
                        continue
                    all_rows.append({
                        'stock': sym, 'date': idate, 'filter': "🏆 情報黃金交叉（多個情報來源同時指向）",
                        'future_5d_ret': ret5 if ret5 is not None else 0.0,
                        'future_10d_ret': ret10 if ret10 is not None else 0.0,
                        'future_20d_ret': ret20,
                    })

    return all_rows


# ==============================================================================
# 【2026-10-05 新增】單檔股票歷史勝率（純函式，不連網）
# ------------------------------------------------------------------------------
# 總指揮官要求「部位大小需新增單檔股票的歷史勝率，這樣看績效會更準」。
# 誠實限制（顯示時一併標示，避免被數字騙）：單一個股的樣本通常只有 1~5 筆（回測規則 2 年內 500 檔共 515 筆，
# 平均每檔約 1~2 筆），勝率 2/2=100% 或 0/1=0% 幾乎全是運氣。所以這裡不只給原始勝率，還給：
#   • 收縮後勝率（Bayesian shrinkage）：(勝場 + k×整體勝率) / (筆數 + k)，k 預設 5 —— 樣本少就往整體勝率靠攏
#   • Wilson 95% 信賴區間：筆數少時區間很寬，一眼看出「這個數字不可靠」
#   • 可信度燈號：n<3 ⚪、3~4 🟡、5~9 🟢、≥10 🟢🟢
# 部位大小建議（見 position_scale_from_winrate）只用「收縮後勝率」，且上下限夾在 0.5x~1.5x，避免被少數幾筆帶偏。
# ==============================================================================
def wilson_interval(wins, n, z=1.96):
    """Wilson 信賴區間 (low, high)，n=0 回 (0.0, 1.0)。"""
    n = int(n or 0)
    if n <= 0:
        return 0.0, 1.0
    p = float(wins) / n
    z2 = z * z
    denom = 1 + z2 / n
    center = (p + z2 / (2 * n)) / denom
    half = z * ((p * (1 - p) / n + z2 / (4 * n * n)) ** 0.5) / denom
    return max(0.0, center - half), min(1.0, center + half)


def reliability_label(n):
    n = int(n or 0)
    if n < 3:
        return "⚪ 樣本極少"
    if n < 5:
        return "🟡 樣本偏少"
    if n < 10:
        return "🟢 可參考"
    return "🟢🟢 樣本充足"


def symbol_winrate_table(trades, prior_rate=None, prior_strength=5):
    """
    trades：iterable of dict(symbol, ret_pct)；ret_pct > 0 視為勝。
    prior_rate：整體勝率(0~1)，None 時用 trades 自身的整體勝率。
    回傳 list[dict]，依筆數多→少、再依代號排序：
      symbol, n, wins, win_rate(%), avg_pct(%), shrunk_win_rate(%), ci_low(%), ci_high(%), reliability
    """
    agg = {}
    for t in trades:
        sym = str(t.get("symbol") or "").strip()
        if not sym:
            continue
        try:
            r = float(t.get("ret_pct"))
        except (TypeError, ValueError):
            continue
        a = agg.setdefault(sym, {"n": 0, "wins": 0, "sum": 0.0})
        a["n"] += 1
        a["wins"] += 1 if r > 0 else 0
        a["sum"] += r
    tot_n = sum(a["n"] for a in agg.values())
    tot_w = sum(a["wins"] for a in agg.values())
    p0 = float(prior_rate) if prior_rate is not None else (tot_w / tot_n if tot_n else 0.5)
    k = float(prior_strength)
    out = []
    for sym, a in agg.items():
        n, w = a["n"], a["wins"]
        lo, hi = wilson_interval(w, n)
        out.append({
            "symbol": sym, "n": n, "wins": w,
            "win_rate": round(w / n * 100, 1), "avg_pct": round(a["sum"] / n, 2),
            "shrunk_win_rate": round((w + k * p0) / (n + k) * 100, 1),
            "ci_low": round(lo * 100, 1), "ci_high": round(hi * 100, 1),
            "reliability": reliability_label(n),
        })
    out.sort(key=lambda r: (-r["n"], r["symbol"]))
    return out


def position_scale_from_winrate(shrunk_win_rate_pct, base_rate_pct, lo=0.5, hi=1.5, slope=1.0):
    """
    依「收縮後單檔勝率」相對整體勝率，給部位大小的縮放倍數（只是建議，模擬倉預設仍等額）。
    倍數 = 1 + slope × (單檔收縮勝率 − 整體勝率) / 100 × 2，夾在 [lo, hi]。例：整體 55%、單檔收縮後 65% → 1.2x。
    資料缺失 → 1.0。
    """
    try:
        d = (float(shrunk_win_rate_pct) - float(base_rate_pct)) / 100.0
    except (TypeError, ValueError):
        return 1.0
    return round(min(hi, max(lo, 1.0 + slope * d * 2.0)), 2)


def is_instant_exit_artifact(r):
    """
    【2026-10-05 查出】舊版尾盤出場檢查在「同一輪剛進場的單」上也立即判斷，結果 entry_price == exit_price、報酬 0.00% 的
    「進場即出場」假單（波段單：做空 405/703、做多 70/303）。它們不是真實交易，會把勝率/平均報酬/樣本數全部帶偏
    （做空勝率看起來 24%，剔除後約 57%）。程式已在 10/5 修掉(_entered_ids)，這個函式用來在統計時把歷史假單排除。
    判定集中在 ledger_stats.is_artifact：波段、進出同價、報酬 0，且同日或缺陷修正日（2026-10-05）前出場；之後隔夜平盤的單是真實交易，不排除。
    """
    from ledger_stats import is_artifact
    return is_artifact(r)

