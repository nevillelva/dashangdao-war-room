# -*- coding: utf-8 -*-
"""risk_gate.py —— swing_bt 新單風險控制的 fail-closed 評估（WIN-01 PR-B）。

範圍：只限制「建立新 pending 單」。出場、成交、取消、部位同步、推播不經過這裡，不受影響。
開關：環境變數 BT_RISK_FAIL_CLOSED=1 才啟用（預設關閉＝與舊行為逐字相同）。啟用需另行批准，且須先做 A10 乾跑。

四項風險控制各自獨立評估、全部跑完，再統一決定：
  ok      全部可判定且未觸發
  paused  熔斷觸發（既有行為，仍算完成）
  unknown 任一項無法判定 → 阻擋新單，且「不算完成」（見 finish_unknown）
reason_code 不合併成通用錯誤，才能分辨原因。

本模組只有純函式與「注入式 IO」：不 import system_scheduler、不直接寫 system_config
（寫入一律經呼叫端注入的 write_state，那條路徑由 config_guard 把關）。
"""
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone

ENV_SWITCH = "BT_RISK_FAIL_CLOSED"
AUTH_MAX_HOURS = 24
AUTH_CLOCK_SKEW_MIN = 5
MAX_REDISPATCH = 3                 # 補派上限；首次執行為 attempt 1，最多自動執行 1 + 3 = 4 次
BLOCKED_GATE = "blocked_unknown"
EXHAUSTED_GATE = "unknown_exhausted"
BACKUP_STAGE = "bt_nightly_backup"
ALERT_MAX_SENDS = 3

CTRL_BREAKER, CTRL_SECTOR, CTRL_SLOTS, CTRL_COOLDOWN = "breaker", "sector_cap", "rule_slot", "cooldown"
UNKNOWN_CODE = {CTRL_BREAKER: "breaker_unknown", CTRL_SECTOR: "sector_cap_unknown",
                CTRL_SLOTS: "rule_slot_unknown", CTRL_COOLDOWN: "cooldown_unknown"}


def enabled():
    return os.environ.get(ENV_SWITCH, "").strip() == "1"


def _gate(name, status, reason="", **extra):
    return {"name": name, "status": status, "reason_code": reason, **extra}


# ------------------------------------------------------------------ 嚴格讀取與解析
def strict_read(sb, key):
    """回傳 (狀態, 值)；狀態：ok／missing／read_failed。與 get_config 不同：讀取失敗不會被當成「沒設定」。"""
    try:
        r = sb.table("system_config").select("config_value").eq("config_key", key).limit(1).execute()
    except Exception:  # noqa: BLE001
        return "read_failed", None
    data = getattr(r, "data", None)
    if not data:
        return "missing", None
    try:
        return "ok", data[0]["config_value"]
    except Exception:  # noqa: BLE001
        return "read_failed", None


def parse_json_obj(raw):
    """回傳 (狀態, dict)；狀態：ok／empty／invalid。"""
    if isinstance(raw, dict):
        return ("ok", raw) if raw else ("empty", None)
    if isinstance(raw, str):
        if not raw.strip():
            return "empty", None
        try:
            v = json.loads(raw)
        except Exception:  # noqa: BLE001
            return "invalid", None
        if isinstance(v, dict):
            return ("ok", v) if v else ("empty", None)
        return "invalid", None
    return "invalid", None


def _is_int(v, lo=0):
    return isinstance(v, int) and not isinstance(v, bool) and v >= lo


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


# ------------------------------------------------------------------ 人工例外授權（O1）
def _ts(s):
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        return None
    return t if t.tzinfo is not None else None      # 必須帶時區


def check_authorization(auth, now_utc):
    """人工例外授權是否有效。回傳 (有效?, 原因)。operator 只是文字，不是身分驗證。
    必備：operator、reason、created_at、expires_at（UTC、帶時區）；expires−created ≤ 24h；現在 < expires；created 不晚於現在 5 分鐘以上。
    每次以絕對時間檢查；本模組與程式碼其他處都沒有任何寫入或延長授權的路徑。"""
    if not isinstance(auth, dict):
        return False, "AUTH_MISSING"
    for k in ("operator", "reason"):
        if not isinstance(auth.get(k), str) or not auth[k].strip():
            return False, "AUTH_FIELD_MISSING"
    c, e = _ts(auth.get("created_at")), _ts(auth.get("expires_at"))
    if c is None or e is None:
        return False, "AUTH_TIME_INVALID"
    c, e = c.astimezone(timezone.utc), e.astimezone(timezone.utc)
    if e <= c or e - c > timedelta(hours=AUTH_MAX_HOURS):
        return False, "AUTH_WINDOW_INVALID"
    if c > now_utc + timedelta(minutes=AUTH_CLOCK_SKEW_MIN):
        return False, "AUTH_NOT_YET_VALID"
    if now_utc >= e:
        return False, "AUTH_EXPIRED"
    return True, ""


def read_open_pending(sb, trade_type):
    """讀取現有 pending（同時持倉與名額計算用）。回傳 (ok, rows)；讀取失敗或格式不對 → (False, [])，由呼叫端判 unknown，不丟例外。
    只有合法 list（含空 list）才算成功：data=None 不能證明「沒有 pending」，一律視為讀取失敗（PR #18 第二輪）。"""
    try:
        rows = (sb.table("system_portfolio").select("symbol,entry_date,strategy_tag").eq("trade_type", trade_type)
                .eq("status", "pending").execute().data)
    except Exception:  # noqa: BLE001
        return False, []
    if not isinstance(rows, list) or any(not isinstance(x, dict) or not x.get("symbol") for x in rows):
        return False, []
    return True, rows


# ------------------------------------------------------------------ 四項控制
def eval_cooldown(sb, cfg, as_of, trade_type):
    """冷卻期：近 cooldown_days 內建立過的標的集合。讀取失敗／格式錯誤／參數非法 → unknown。回傳 (gate, recently集合)。"""
    days = cfg.get("cooldown_days")
    if not _is_int(days, 1):
        return _gate(CTRL_COOLDOWN, "unknown", "CONFIG_INVALID"), set()
    try:
        cut = (as_of - timedelta(days=days * 3 // 2 + 2)).strftime("%Y-%m-%d")
        rows = (sb.table("system_portfolio").select("symbol,entry_date").eq("trade_type", trade_type)
                .gte("entry_date", cut).execute().data)
    except Exception:  # noqa: BLE001
        return _gate(CTRL_COOLDOWN, "unknown", "COOLDOWN_READ_FAILED"), set()
    # PR #19：只有合法 list（含空 list）才算讀取成功；data=None 不能證明「近期沒有進場」
    if not isinstance(rows, list) or any(not isinstance(x, dict) or not x.get("symbol") for x in rows):
        return _gate(CTRL_COOLDOWN, "unknown", "COOLDOWN_DATA_INVALID"), set()
    return _gate(CTRL_COOLDOWN, "ok"), {str(x["symbol"]) for x in rows}


def eval_sector_cap(sb, cfg, sigs, held_symbols, rb):
    """同族群上限。cap=0 不限制。設定鍵不存在／讀取失敗／結構不合法／內容為空 → unknown（不放行）。
    回傳 (gate, 過濾後訊號, 被擋清單)。個別標的查不到族群：維持不受限（既有行為），只記錄檔數。"""
    cap = cfg.get("sector_cap")
    if not _is_int(cap, 0):
        return _gate(CTRL_SECTOR, "unknown", "CONFIG_INVALID"), sigs, []
    if cap == 0:
        return _gate(CTRL_SECTOR, "ok", "disabled"), sigs, []
    st, raw = strict_read(sb, "sector_map_v1")
    if st == "read_failed":
        return _gate(CTRL_SECTOR, "unknown", "SECTOR_MAP_READ_FAILED"), sigs, []
    if st == "missing":
        return _gate(CTRL_SECTOR, "unknown", "SECTOR_MAP_MISSING"), sigs, []
    ps, obj = parse_json_obj(raw)
    if ps == "empty":
        return _gate(CTRL_SECTOR, "unknown", "SECTOR_MAP_EMPTY"), sigs, []
    if ps == "invalid" or not isinstance(obj.get("map"), dict):
        return _gate(CTRL_SECTOR, "unknown", "SECTOR_MAP_INVALID"), sigs, []
    smap = obj["map"]
    if not smap:
        return _gate(CTRL_SECTOR, "unknown", "SECTOR_MAP_EMPTY"), sigs, []
    try:
        kept, dropped = rb.sector_cap_filter(sigs, smap, held_symbols, cap=cap)
    except Exception:  # noqa: BLE001
        return _gate(CTRL_SECTOR, "unknown", "COMPUTE_ERROR"), sigs, []
    no_sector = sum(1 for s in sigs if not smap.get(str(s.get("symbol"))))
    return _gate(CTRL_SECTOR, "ok", "", no_sector_n=no_sector), kept, dropped


def eval_breaker(sb, cfg, raw_cfg, run_date, trade_type, rb, now_utc):
    """熔斷。回傳 (gate, 新狀態或 None, 舊狀態, 例外說明list)。
    例外授權：breaker_enabled=false 或 breaker_error_policy=open 都必須帶有效 breaker_exception_auth，否則忽略（維持啟用／closed）。"""
    notes = []
    auth_ok, auth_why = check_authorization((raw_cfg or {}).get("breaker_exception_auth"), now_utc)
    enabled_flag = cfg.get("breaker_enabled", True)
    if enabled_flag is False:
        if auth_ok:
            return _gate(CTRL_BREAKER, "ok", "DISABLED_BY_AUTH"), None, None, ["breaker_disabled_by_authorization"]
        notes.append(f"breaker_enabled=false 被忽略（{auth_why}）")
    policy_open = str(cfg.get("breaker_error_policy") or (raw_cfg or {}).get("breaker_error_policy") or "closed").lower() == "open"
    if policy_open and not auth_ok:
        notes.append(f"breaker_error_policy=open 被忽略（{auth_why}）")
        policy_open = False

    def _unknown(code):
        if policy_open:
            return _gate(CTRL_BREAKER, "ok", "OPEN_BY_AUTH", masked_unknown=code), None, None, notes + ["breaker_unknown_released_by_authorization"]
        return _gate(CTRL_BREAKER, "unknown", code), None, None, notes

    for k in ("breaker_n", "breaker_min_n", "breaker_pause_days"):
        if not _is_int(cfg.get(k), 1):
            return _unknown("CONFIG_INVALID")
    for k in ("breaker_min_win", "breaker_min_sum_roi"):
        if not _is_num(cfg.get(k)):
            return _unknown("CONFIG_INVALID")
    st, raw = strict_read(sb, "risk_breaker_v1")
    if st == "read_failed":
        return _unknown("DB_READ_FAILED")
    if st == "missing":
        state = {}
    else:
        ps, state = parse_json_obj(raw)
        if ps == "invalid":
            return _unknown("STATE_CORRUPT")
        state = state or {}
    try:
        closed = (sb.table("system_portfolio").select("exit_date,realized_roi").eq("trade_type", trade_type)
                  .eq("status", "closed").order("exit_date", desc=True).limit(60).execute().data)
    except Exception:  # noqa: BLE001
        return _unknown("DB_READ_FAILED")
    if not isinstance(closed, list):
        return _unknown("DATA_DEGRADED")
    valid = [r for r in closed if isinstance(r, dict) and r.get("exit_date") and r.get("realized_roi") is not None]
    # 總筆數足夠、有效筆數不足 → 資料品質問題，不可被當成「樣本不足而放行」
    if len(closed) >= int(cfg["breaker_min_n"]) and len(valid) < int(cfg["breaker_min_n"]):
        return _unknown("DATA_DEGRADED")
    try:
        paused, why, new_state = rb.evaluate_breaker(closed, state, run_date, dict(cfg, breaker_enabled=True))
    except Exception:  # noqa: BLE001
        return _unknown("COMPUTE_ERROR")
    if paused:
        return _gate(CTRL_BREAKER, "paused", "", why=why), new_state, state, notes
    if len(valid) < int(cfg["breaker_min_n"]):
        return _gate(CTRL_BREAKER, "ok", "sample_insufficient"), None, state, notes
    return _gate(CTRL_BREAKER, "ok"), None, state, notes


def eval_rule_slots(cfg, sigs, still_open, pend_now, bts):
    """規則名額上限：rule_slots 必須是 {規則: 非負整數}；開倉標籤來自記憶體中的列，格式不對 → unknown。"""
    caps = cfg.get("rule_slots")
    if not isinstance(caps, dict) or any(not _is_int(v, 0) for v in caps.values()):
        return _gate(CTRL_SLOTS, "unknown", "RULE_SLOTS_CONFIG_INVALID"), sigs, []
    try:
        if any(not isinstance(x, dict) for x in list(still_open) + list(pend_now)):
            return _gate(CTRL_SLOTS, "unknown", "OPEN_TAGS_READ_FAILED"), sigs, []
        tags = [str(h.get("strategy_tag") or bts.STRATEGY_TAG) for h in still_open] + \
               [str(x.get("strategy_tag") or bts.STRATEGY_TAG) for x in pend_now]
        kept, dropped = bts.limit_rule_slots(sigs, tags, caps)
    except Exception:  # noqa: BLE001
        return _gate(CTRL_SLOTS, "unknown", "COMPUTE_ERROR"), sigs, []
    return _gate(CTRL_SLOTS, "ok"), kept, dropped


def evaluate_all(sb, cfg, raw_cfg_state, raw_cfg, sigs, as_of, run_date, still_open, pend_now, bts, rb, now_utc):
    """依既有順序（冷卻 → 同族群 → 熔斷 → 規則名額）全部跑完。回傳 dict：
    sigs（已套用可判定的過濾；若 unknown／paused 則由 decide 另行清空）、recently、gates、cap_dropped、slot_dropped、
    breaker_new_state、breaker_state、notes。"""
    gates, notes = [], []
    if raw_cfg_state in ("read_failed", "invalid", "inconsistent"):
        # 風險參數設定本身不可信，或本晚實際使用的參數與嚴格讀到的設定不一致：四項控制皆 unknown（不使用預設值放行）
        _code = "CONFIG_INCONSISTENT" if raw_cfg_state == "inconsistent" else "CONFIG_INVALID"
        gates = [_gate(c, "unknown", _code) for c in (CTRL_COOLDOWN, CTRL_SECTOR, CTRL_BREAKER, CTRL_SLOTS)]
        return {"sigs": sigs, "recently": set(), "gates": gates, "cap_dropped": [], "slot_dropped": [],
                "breaker_new_state": None, "breaker_state": None, "notes": notes}
    g_cd, recently = eval_cooldown(sb, cfg, as_of, bts.TRADE_TYPE)
    held = [str(h["symbol"]) for h in still_open] + [str(x["symbol"]) for x in pend_now]
    g_sc, sigs, cap_dropped = eval_sector_cap(sb, cfg, sigs, held, rb)
    g_br, new_state, state, bnotes = eval_breaker(sb, cfg, raw_cfg, run_date, bts.TRADE_TYPE, rb, now_utc)
    g_sl, sigs, slot_dropped = eval_rule_slots(cfg, sigs, still_open, pend_now, bts)
    return {"sigs": sigs, "recently": recently, "gates": [g_cd, g_sc, g_br, g_sl], "cap_dropped": cap_dropped,
            "slot_dropped": slot_dropped, "breaker_new_state": new_state, "breaker_state": state, "notes": notes + bnotes}


def decide(gates, extra_unknown=()):
    """回傳 (狀態, unknown 清單)。unknown 優先於 paused（無法判定時不得宣稱已判定）。
    extra_unknown：四項控制以外、同樣必須阻擋新單的無法判定項目（例如現有 pending 讀取失敗）。"""
    unk = [g for g in gates if g["status"] == "unknown"]
    if unk or extra_unknown:
        return "unknown", [f"{UNKNOWN_CODE[g['name']]}({g['reason_code']})" for g in unk] + list(extra_unknown)
    if any(g["status"] == "paused" for g in gates):
        return "paused", []
    return "ok", []


def machine_gates(gates):
    """機器可讀、不含設定值的閘門結果（寫入 bt_last_scan／快照）。"""
    return [{k: g[k] for k in ("name", "status", "reason_code") if k in g} for g in gates]


# ------------------------------------------------------------------ 送單前去重
# PR #21（R11）：日期部分必須完整為 YYYY-MM-DD（ASCII 數字）且為真實日曆日期；
# 允許的尾綴只有 PR #19 已決定的時間格式（T時:分[:秒[.小數]]），其他尾綴一律無效。
# 舊版只比對開頭，會放行 "2026-12-12x"、"2026-13-45"、"2026-02-30"。
_ENTRY_DATE_RE = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2})(T[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?)?")


def _valid_entry_date(s):
    if not isinstance(s, str):
        return False
    m = _ENTRY_DATE_RE.fullmatch(s)
    if not m:
        return False
    fmts = ["%Y-%m-%d"] if not m.group(2) else [
        "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"]
    for f in fmts:
        try:
            datetime.strptime(s, f)
            return True
        except ValueError:
            continue
    return False


class PendingDataInvalid(ValueError):
    """送單前去重讀到的 pending 資料格式異常（含 data=None），結果未知。"""


def dedupe_pending(sb, trade_type, ins, signal_date):
    """建立前重新讀取同訊號日 pending，丟掉已存在的同標的；讀取失敗就丟例外（fail-closed：不盲目建單）。
    PR #19：只有合法 list（含空 list）才算讀取成功；None／非 list／元素非 dict 或缺有效 symbol → PendingDataInvalid。"""
    if not ins:
        return ins
    rows = (sb.table("system_portfolio").select("symbol,entry_date").eq("trade_type", trade_type)
            .eq("status", "pending").execute().data)
    # entry_date 也必須是有效日期字串：無效時同標的會被當成「尚未存在」而重複建單（GPT 第三方審查）
    if not isinstance(rows, list) or any(not isinstance(r, dict) or not r.get("symbol")
                                         or not _valid_entry_date(r.get("entry_date")) for r in rows):
        raise PendingDataInvalid("PENDING_DATA_INVALID")
    have = {str(r.get("symbol")) for r in rows if str(r.get("entry_date"))[:10] == str(signal_date)[:10]}
    return [r for r in ins if str(r["symbol"]) not in have]


# ------------------------------------------------------------------ unknown 夜的結束處理（不算完成）
def attempt_rows(rows, signal_date, parse_marker):
    """同訊號日已記錄的 (run_id, run_attempt) 集合。"""
    out = set()
    for r in rows or []:
        if r.get("gate_status") != BLOCKED_GATE:
            continue
        m = parse_marker(r.get("note")) or {}
        if m.get("kind") == "blocked" and m.get("signal_date") == signal_date:
            out.add((m.get("run_id"), m.get("run_attempt")))
    return out


def alert_text(kind, sd, attempt_no, unknown, exc_name):
    redisp = max(0, attempt_no - 1)
    if kind == "exhausted":
        return ("🛑 [模擬倉夜間作業] 風險控制無法判定，自動補派已達上限\n"
                f"訊號日：{sd}\n已補派次數：{redisp}（首次執行不計；上限 {MAX_REDISPATCH}）\n"
                f"無法判定的控制：{'、'.join(unknown)}\n最後一次錯誤類型：{exc_name or '未記錄'}\n"
                "本訊號日新掛單全數阻擋；既有持倉的出場、成交、取消照常\n"
                "需要人工介入：請檢查資料庫連線與相關設定。人工重跑仍須通過全部風險控制，不會繞過")
    return ("⚠️ [模擬倉夜間作業] 風險控制無法判定，本夜新掛單已阻擋\n"
            f"訊號日：{sd}\n無法判定的控制：{'、'.join(unknown)}\n"
            "既有持倉的出場、成交、取消照常；系統會自動補派重試")


def send_once(key, text, *, claim, read_state, write_state, send, dry=False):
    """一次性發送：claim(key,value)→是否取得認領；失敗時重試至多 ALERT_MAX_SENDS 次；認領失敗仍發送（寧可重複不漏報）。
    回傳 'sent'／'skipped'／'failed'／'dry'。任何例外都不外洩。"""
    if dry:
        return "dry"
    try:
        won = claim(key, json.dumps({"state": "claimed", "attempts": 0}))
    except Exception:  # noqa: BLE001
        won, claim_failed = True, True
    else:
        claim_failed = False
    attempts = 0
    if not won:
        try:
            st = json.loads(read_state(key) or "{}")
        except Exception:  # noqa: BLE001
            st = {}
        if st.get("state") != "send_failed" or int(st.get("attempts") or 0) >= ALERT_MAX_SENDS:
            return "skipped"
        attempts = int(st.get("attempts") or 0)
    try:
        ok = bool(send(text))
    except Exception:  # noqa: BLE001
        ok = False
    attempts += 1
    try:
        write_state(key, json.dumps({"state": "sent" if ok else "send_failed", "attempts": attempts,
                                     **({"claim_failed": True} if claim_failed else {})}))
    except Exception:  # noqa: BLE001
        pass
    return "sent" if ok else "failed"


def finish_unknown(sb, *, signal_date, run_date, unknown, marker_fn, parse_marker, recent_runlog, log, io, exc_name=None,
                   run_id="local", run_attempt="1", trigger="local", dry=False):
    """unknown 夜：不寫 bt_nightly 完成列；改寫 bt_nightly_backup／blocked_unknown（供補派計數）。
    第 4 次（補派用盡）才寫 bt_nightly／unknown_exhausted（非完成集合）讓 Worker 停止補派，並發一次性告警。
    補派上限不是閘門：這裡沒有任何放行路徑。回傳 dict（attempt_no、exhausted、alert）。"""
    try:
        prior = attempt_rows(recent_runlog(sb, BACKUP_STAGE, signal_date), signal_date, parse_marker)
    except Exception:  # noqa: BLE001
        prior = set()        # 讀不到計數＝計數偏低；最後邊界是 Worker 自己的時窗與冷卻
    me = (str(run_id), str(run_attempt))
    attempt_no = len(prior - {me}) + 1
    mk = marker_fn("blocked", signal_date=signal_date, attempt_no=attempt_no, trigger=trigger, run_id=run_id,
                   run_attempt=run_attempt, unknown_controls="|".join(unknown))
    note = f"{mk} 風險控制無法判定，阻擋新單：{'、'.join(unknown)}"
    out = {"attempt_no": attempt_no, "exhausted": False, "alert": None}
    try:
        log(sb, BACKUP_STAGE, run_date, 0, 0, BLOCKED_GATE, note)
    except Exception:  # noqa: BLE001
        pass
    exhausted = attempt_no >= 1 + MAX_REDISPATCH
    if attempt_no == 1:
        out["alert"] = send_once(f"alert:{signal_date}", alert_text("enter", signal_date, attempt_no, unknown, exc_name),
                                 dry=dry, **io)
    if exhausted:
        out["exhausted"] = True
        out["alert"] = send_once(f"exhausted_alert:{signal_date}",
                                 alert_text("exhausted", signal_date, attempt_no, unknown, exc_name), dry=dry, **io)
        try:
            log(sb, "bt_nightly", run_date, 0, 0, EXHAUSTED_GATE,
                f"{mk} 補派用盡，停止自動補派（非完成）alert={out['alert']}")
        except Exception:  # noqa: BLE001
            pass
    return out
