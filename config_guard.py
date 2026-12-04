# -*- coding: utf-8 -*-
"""config_guard.py —— system_config 安全相關設定的程式層保護（WIN-01 PR-P1）。

純函式、不連網、不依賴 streamlit／supabase。只有兩個寫入口會呼叫它：
  · dashangdao_helpers.sb_set_config（呼叫端 'ui'）
  · system_scheduler.set_config      （呼叫端 'scheduler'）

三種分類：
  human  人工授權類：任何程式路徑都不得寫入，只有人在 Supabase 後台手動改。
         bt_strategy_config、breaker_enabled、breaker_error_policy、risk_breaker_policy_v1，
         以及未登記但以 risk_／breaker_ 開頭的 key（前綴防護，防止日後新增同類 key 漏保護）。
  system 系統狀態類：只有指定系統寫入者可寫，UI 一律拒絕。
         risk_breaker_v1、bt_old_cands_*、bt_unknown_*（排程）；sector_map_v1（排程與 backtest_sector.py）。
  normal 其他一律照舊。

【限制，務必知悉】這是程式層防護，不是身分驗證：
  · 持有 Supabase service key 的人或程式仍可直接寫表而繞過（見 test_config_guard 的靜態掃描只能擋住「新增」的繞過點）。
  · 呼叫端字串由呼叫程式自己宣告；角色來自 session_state，不是經過驗證的個人身分。
  · 拒絕紀錄寫在 system_run_log，不是防竄改紀錄。
拒絕紀錄只含 key／呼叫端／角色／原因，永遠不含設定值。

【可用性取捨】防護本身故障（config_guard 匯入失敗、檢查時丟例外）時，兩個寫入口一律 fail-closed：
  不寫入、回 False——包含一般設定。代價是 guard 故障期間後台設定與排程的 set_config 暫時不可用，
  這是刻意選擇（寧可暫停寫設定，也不在防護失效時放行受保護 key）。
【去重範圍】log_denial 的每小時去重只在單一程序內（_seen 為程序記憶體），不保證多 Worker／多程序全域只記一次。
"""
import time
from datetime import datetime
from zoneinfo import ZoneInfo

HUMAN_KEYS = frozenset({"bt_strategy_config", "breaker_enabled", "breaker_error_policy", "risk_breaker_policy_v1"})
HUMAN_PREFIXES = ("risk_", "breaker_")
SYSTEM_KEYS = frozenset({"risk_breaker_v1", "sector_map_v1"})
SYSTEM_PREFIXES = ("bt_old_cands_", "bt_unknown_")

# 系統狀態類允許的寫入者。'scheduler' = system_scheduler.set_config；'script:<檔名>' = 指定腳本。
_SYSTEM_WRITERS = {"scheduler"}
_EXTRA_WRITERS = {"sector_map_v1": {"script:backtest_sector.py"}}

LOG_STAGE = "config_guard"
LOG_GATE = "denied"
_DEDUPE_SECONDS = 3600
_DEDUPE_MAX = 500
_seen = {}


def _norm(key):
    return key.strip().lower() if isinstance(key, str) else None


def classify(key):
    """回傳 'human' | 'system' | 'normal'。非字串、空字串保守視為 human（拒絕）。"""
    k = _norm(key)
    if not k:
        return "human"
    if k in HUMAN_KEYS:
        return "human"
    if k in SYSTEM_KEYS or k.startswith(SYSTEM_PREFIXES):
        return "system"          # 精確比對先於 risk_ 前綴（risk_breaker_v1 屬系統狀態類）
    if k.startswith(HUMAN_PREFIXES):
        return "human"
    return "normal"


def check_write(key, caller, role=None):
    """判斷 caller 能否寫入 key。回傳 (允許?, 原因代碼)；允許時原因為空字串。"""
    cls = classify(key)
    if cls == "normal":
        return True, ""
    if cls == "human":
        return False, "human_authorization_only"
    k = _norm(key)
    allowed = set(_SYSTEM_WRITERS)
    for base, extra in _EXTRA_WRITERS.items():
        if k == base:
            allowed |= extra
    if caller in allowed:
        return True, ""
    return False, "system_state_writer_only"


def denial_note(key, caller, role, reason):
    """拒絕紀錄文字：只有 key／呼叫端／角色／原因，沒有設定值。"""
    return f"denied key={str(key)[:80]} caller={caller} role={role or 'unknown'} reason={reason}"


def reset_dedupe():
    _seen.clear()


def log_denial(sb, key, caller, role, reason, now=None):
    """把拒絕寫進 system_run_log（stage=config_guard, gate_status=denied）。
    同一小時內同 (key, 呼叫端, 角色) 只記一次。任何失敗一律吞下，只回傳是否實際寫入。"""
    try:
        if sb is None:
            return False
        t = time.time() if now is None else now
        dk = (_norm(key), str(caller), str(role))
        last = _seen.get(dk)
        if last is not None and t - last < _DEDUPE_SECONDS:
            return False
        run_date = datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y-%m-%d")
        sb.table("system_run_log").insert({
            "run_date": run_date, "stage": LOG_STAGE, "picked_count": 0, "executed_count": 0,
            "gate_status": LOG_GATE, "note": denial_note(key, caller, role, reason)[:500],
        }).execute()
        if len(_seen) >= _DEDUPE_MAX:
            _seen.clear()
        _seen[dk] = t
        return True
    except Exception:  # noqa: BLE001 —— 記錄失敗不得影響呼叫端
        return False


def guard_write(sb, key, caller, role=None):
    """寫入口共用：允許回 True；拒絕時盡力記錄並回 False。永不拋例外（check_write 為純函式）。"""
    ok, reason = check_write(key, caller, role)
    if not ok:
        log_denial(sb, key, caller, role, reason)
    return ok
