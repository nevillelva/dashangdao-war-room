#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
decision_snapshot.py —— PR-1 決策快照（WIN-01，2026-12-04）

用途：把 bt_nightly 每一次「做了什麼決定、根據什麼資料、用哪一版程式／設定」存成不可改寫的稽核紀錄。

【本模組的邊界（PR-1 授權範圍）】
- 只新增，不修改任何既有檔案；**沒有接入 system_scheduler／正式交易路徑或排程**（接入需另行批准）。
- 寫入器預設關閉：必須同時 enabled=True 且環境變數 DECISION_SNAPSHOT_WRITE=1 才會呼叫資料庫。
- 寫入器只呼叫 insert（ON CONFLICT DO NOTHING）與 select；程式中沒有 update／delete。
- 寫入失敗一律回傳狀態、不拋例外，呼叫端的交易決策不受影響；失敗不會被回報成「已保存」。
- 對外列印（Actions 日誌）只用 log_line()：只含種類、狀態、id、數量，不含代號與價格。

【四種紀錄】
- decision  ：某次執行對某訊號日做出的決定（每個 run attempt 一列；重跑 → 另一列，outcome 標 already_complete 等）。
- correction：修正。新增一列並以 supersedes_id 指向原列；原列永不改動。
- exit_eval ：一筆部位的出場判定；分開記錄「應評估日」與「實際評估時間」，延遲另標 delay_status。
- missed_run：事後偵測到某交易日完全沒有執行；不補造訊號。

【版本識別（各自獨立，不再用單一 run_sha 代表全部）】
commit_sha / config_version / data_version / run_id(+run_attempt) / decision_snapshot_id。
任一項取不到 → 欄位為 None，並列入 version_unknown，不填假值（例如不用 'local'）。
"""
import hashlib
import json
import math
import os
import re
import uuid
from datetime import date, datetime, timezone

SCHEMA_VERSION = 1
TABLE = "decision_snapshot"
WRITE_ENV = "DECISION_SNAPSHOT_WRITE"

KINDS = ("decision", "correction", "exit_eval", "missed_run")
ROLES = ("primary", "backup")
DECISION_OUTCOMES = ("completed", "already_complete", "already_disabled", "in_progress_skip", "no_universe",
                     "data_incomplete", "stale_data", "disabled", "access_failed", "error")
# data_status：資料是否足以判斷。insufficient／error／not_evaluated 都是獨立狀態，不會被當成 ok。
DATA_STATUSES = ("ok", "insufficient", "error", "not_evaluated")
DELAY_STATUSES = ("on_time", "delayed", "unknown")
VERSION_FIELDS = ("commit_sha", "config_version", "data_version", "run_id")

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_CFG_RE = re.compile(r"^cfg1:[0-9a-f]{64}$")
_DAT_RE = re.compile(r"^dat1:[0-9a-f]{64}$")
_PH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_IDK_RE = re.compile(r"^idk1:[0-9a-f]{64}$")
_RUNID_RE = re.compile(r"^\d{1,20}$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

# 欄位規格（給 validate_row 與 migration 草案對照）：名稱 → (可為 None?, 說明)
COLUMNS = {
    "decision_snapshot_id": (False, "uuid（程式產生 uuid4，小寫含連字號）"),
    "schema_version": (False, "int，目前 1"),
    "snapshot_kind": (False, "KINDS 之一"),
    "stage": (False, "非空字串，例如 bt_nightly"),
    "role": (True, "primary／backup；非 decision 可為 None"),
    "signal_date": (False, "YYYY-MM-DD；missed_run 為漏跑的那個交易日"),
    "run_date": (True, "YYYY-MM-DD，執行當天（台北）"),
    "evaluated_at": (False, "ISO-8601，含時區（實際產生紀錄的時間）"),
    "data_asof": (True, "YYYY-MM-DD，資料最後一根 K 的日期"),
    "commit_sha": (True, "40 碼小寫 hex；未知 → None"),
    "config_version": (True, "cfg1:<sha256>；未知 → None"),
    "data_version": (True, "dat1:<sha256>；未知 → None"),
    "run_id": (True, "GitHub run id（純數字字串）；未知 → None"),
    "run_attempt": (True, "int ≥1；未知 → None"),
    "version_unknown": (False, "list[str]，取不到的版本欄位名稱；全部已知時為 []"),
    "outcome": (False, "decision 用 DECISION_OUTCOMES；其他種類固定值"),
    "data_status": (False, "DATA_STATUSES 之一"),
    "payload": (False, "dict，可 JSON 序列化、不含 NaN/Infinity"),
    "payload_hash": (False, "sha256:<hex>，payload 正規化 JSON 的雜湊"),
    "idempotency_key": (False, "idk1:<hex>，唯一"),
    "supersedes_id": (True, "correction 必填（被修正列的 id），其他必為 None"),
    "correction_reason": (True, "correction 必填非空字串，其他必為 None"),
    "subject": (True, "exit_eval 必填（system_portfolio.id 字串），其他必為 None"),
    "expected_eval_date": (True, "exit_eval 必填 YYYY-MM-DD，其他必為 None"),
    "delay_trading_days": (True, "exit_eval：int ≥0 或 None（日曆不明）；其他必為 None"),
    "delay_status": (True, "exit_eval 必填 DELAY_STATUSES；其他必為 None"),
}


# ------------------------------------------------------------------ 共用工具

def _clean(obj):
    """轉成可穩定序列化的結構：tuple→list、date→ISO、NaN/Inf→None、numpy 數值→python 數值。其他型別 → TypeError。"""
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if not isinstance(k, str):
                raise TypeError(f"dict 鍵必須是字串：{type(k).__name__}")
            out[k] = _clean(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    # numpy／pandas 純量（不 import numpy，以 duck typing 判斷）
    if hasattr(obj, "item") and callable(obj.item):
        return _clean(obj.item())
    raise TypeError(f"無法序列化的型別：{type(obj).__name__}")


def canonical_json(obj):
    """正規化 JSON：鍵排序、無多餘空白、保留中文、禁止 NaN。相同內容 → 相同字串。"""
    return json.dumps(_clean(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _sha256(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def payload_hash(payload):
    return "sha256:" + _sha256(canonical_json(payload))


def utc_now_iso():
    return datetime.now(timezone.utc).isoformat()


def _is_date(s):
    if not isinstance(s, str) or not _DATE_RE.match(s):
        return False
    try:
        date.fromisoformat(s)
        return True
    except ValueError:
        return False


def _is_aware_iso(s):
    if not isinstance(s, str):
        return False
    try:
        return datetime.fromisoformat(s).tzinfo is not None
    except ValueError:
        return False


# ------------------------------------------------------------------ 版本識別

def config_version(cfg):
    """合併後設定的雜湊。cfg 為 None 或含無法序列化的值 → None（版本未知，不猜）。"""
    if cfg is None:
        return None
    try:
        return "cfg1:" + _sha256(canonical_json(cfg))
    except (TypeError, ValueError):
        return None


def data_meta(prices, source="yfinance", adjusted=True):
    """從價格表抽出可重現的資料指紋（不含完整價格）：每檔 首日／末日／根數／首末收盤(四捨五入 4 位)。
    還原價在除權息後會改寫歷史 → 首日收盤會變 → data_version 跟著變（只能偵測漂移，不能消除）。"""
    rows = []
    for sym in sorted(prices or {}):
        df = prices[sym]
        try:
            n = int(len(df))
            if n == 0:
                rows.append([str(sym), None, None, 0, None, None])
                continue
            c = df["Close"]
            rows.append([str(sym), str(df.index[0])[:10], str(df.index[-1])[:10], n,
                         round(float(c.iloc[0]), 4), round(float(c.iloc[-1]), 4)])
        except Exception:   # noqa: BLE001
            rows.append([str(sym), None, None, None, None, None])
    return {"source": str(source), "adjusted": bool(adjusted), "series": rows}


def data_version(meta):
    if not meta or not isinstance(meta, dict) or not meta.get("series"):
        return None
    try:
        return "dat1:" + _sha256(canonical_json(meta))
    except (TypeError, ValueError):
        return None


def version_identity(env=None, cfg=None, meta=None):
    """回傳五項版本識別以外的四項（decision_snapshot_id 由各 builder 產生）與 version_unknown。"""
    env = os.environ if env is None else env
    sha = str(env.get("GITHUB_SHA") or "").strip().lower()
    rid = str(env.get("GITHUB_RUN_ID") or "").strip()
    att = str(env.get("GITHUB_RUN_ATTEMPT") or "").strip()
    v = {
        "commit_sha": sha if _SHA_RE.match(sha) else None,
        "config_version": config_version(cfg),
        "data_version": data_version(meta),
        "run_id": rid if _RUNID_RE.match(rid) else None,
        "run_attempt": int(att) if att.isdigit() and int(att) >= 1 else None,
    }
    if v["run_id"] is None:
        v["run_attempt"] = None
    v["version_unknown"] = [k for k in VERSION_FIELDS if v[k] is None]
    return v


# ------------------------------------------------------------------ 冪等鍵

def idempotency_key(kind, stage, signal_date, run_id=None, run_attempt=None, subject=None,
                    p_hash=None, supersedes_id=None, correction_reason=None):
    """唯一鍵設計：
    - decision  ：stage｜signal_date｜run_id.run_attempt。同一次執行重送 → 同鍵（只留一列）；不同次執行 → 不同鍵（各自留紀錄）。
                  run_id 未知時改用 payload 雜湊：內容完全相同才視為同一筆，避免把不同執行誤併。
    - exit_eval ：stage｜subject（部位 id）｜signal_date（觸及 K 棒日）。一筆部位出場只會有一列，不論哪次執行判定。
    - missed_run：stage｜signal_date（漏跑日）。多次偵測到同一漏跑日只留一列。
    - correction：supersedes_id｜修正原因｜新 payload 雜湊。同一修正重送 → 同鍵；不同修正 → 不同列。"""
    if kind == "decision":
        run_key = f"{run_id}.{run_attempt}" if run_id else f"unknown:{p_hash}"
        parts = (kind, stage, signal_date, run_key)
    elif kind == "exit_eval":
        parts = (kind, stage, str(subject), signal_date)
    elif kind == "missed_run":
        parts = (kind, stage, signal_date)
    elif kind == "correction":
        parts = (kind, str(supersedes_id), _sha256(str(correction_reason or "")), str(p_hash))
    else:
        raise ValueError(f"未知種類：{kind}")
    return "idk1:" + _sha256("\x1f".join(str(p) for p in parts))


# ------------------------------------------------------------------ 列的組裝與驗證

def _base_row(kind, stage, signal_date, versions, payload, *, role=None, run_date=None, evaluated_at=None,
              data_asof=None, outcome, data_status, snapshot_id=None):
    versions = versions or version_identity(env={})
    p = _clean(payload or {})
    ph = payload_hash(p)
    return {
        "decision_snapshot_id": snapshot_id or str(uuid.uuid4()),
        "schema_version": SCHEMA_VERSION,
        "snapshot_kind": kind,
        "stage": stage,
        "role": role,
        "signal_date": signal_date,
        "run_date": run_date,
        "evaluated_at": evaluated_at or utc_now_iso(),
        "data_asof": data_asof,
        "commit_sha": versions.get("commit_sha"),
        "config_version": versions.get("config_version"),
        "data_version": versions.get("data_version"),
        "run_id": versions.get("run_id"),
        "run_attempt": versions.get("run_attempt"),
        "version_unknown": list(versions.get("version_unknown") if versions.get("version_unknown") is not None
                                else [k for k in VERSION_FIELDS if versions.get(k) is None]),
        "outcome": outcome,
        "data_status": data_status,
        "payload": p,
        "payload_hash": ph,
        "idempotency_key": None,
        "supersedes_id": None,
        "correction_reason": None,
        "subject": None,
        "expected_eval_date": None,
        "delay_trading_days": None,
        "delay_status": None,
    }


def build_decision(stage, signal_date, outcome, payload, versions, *, role=None, run_date=None,
                   data_asof=None, data_status="ok", evaluated_at=None):
    row = _base_row("decision", stage, signal_date, versions, payload, role=role, run_date=run_date,
                    evaluated_at=evaluated_at, data_asof=data_asof, outcome=outcome, data_status=data_status)
    row["idempotency_key"] = idempotency_key("decision", stage, signal_date, row["run_id"], row["run_attempt"],
                                             p_hash=row["payload_hash"])
    return row


def build_correction(original, new_payload, reason, versions, *, evaluated_at=None, data_status=None):
    """新增一列修正紀錄；original 不會被改動（函式只讀它）。"""
    if not isinstance(original, dict) or not original.get("decision_snapshot_id"):
        raise ValueError("修正必須指向一筆已存在的原始紀錄")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("修正必須附非空的修正原因")
    row = _base_row("correction", original["stage"], original["signal_date"], versions, new_payload,
                    role=original.get("role"), run_date=original.get("run_date"), evaluated_at=evaluated_at,
                    data_asof=original.get("data_asof"), outcome="correction",
                    data_status=data_status or original.get("data_status") or "not_evaluated")
    row["supersedes_id"] = original["decision_snapshot_id"]
    row["correction_reason"] = reason.strip()
    row["idempotency_key"] = idempotency_key("correction", row["stage"], row["signal_date"],
                                             p_hash=row["payload_hash"], supersedes_id=row["supersedes_id"],
                                             correction_reason=row["correction_reason"])
    return row


def trading_day_delay(expected, actual, trading_days):
    """expected、actual：YYYY-MM-DD；trading_days：交易日字串集合。回 (延遲交易日數, 狀態)。日曆無法判斷 → (None, 'unknown')。"""
    if not trading_days or not _is_date(expected) or not _is_date(actual):
        return None, "unknown"
    td = sorted(set(str(d)[:10] for d in trading_days))
    if expected not in td or actual not in td or actual < expected:
        return None, "unknown"
    n = sum(1 for d in td if expected < d <= actual)
    return n, ("on_time" if n == 0 else "delayed")


def build_exit_eval(stage, portfolio_id, bar_exit_date, eval_signal_date, trading_days, exit_info, versions, *,
                    run_date=None, evaluated_at=None):
    """bar_exit_date：觸及停利／停損／滿日的那根 K 的日期（＝應評估日，bt_nightly 當晚就該判定）。
    eval_signal_date：實際判定那次執行的訊號日。延遲時不改原始決策紀錄，只在這列標記。"""
    if portfolio_id is None or str(portfolio_id).strip() == "":
        raise ValueError("exit_eval 需要部位 id")
    delay, status = trading_day_delay(bar_exit_date, eval_signal_date, trading_days)
    payload = {"exit": exit_info or {}, "evaluated_in_signal_date": eval_signal_date,
               "delayed_exit_evaluation": status == "delayed"}
    row = _base_row("exit_eval", stage, bar_exit_date, versions, payload, run_date=run_date,
                    evaluated_at=evaluated_at, outcome="exit_evaluated",
                    data_status="ok" if status != "unknown" else "insufficient")
    row["subject"] = str(portfolio_id)
    row["expected_eval_date"] = bar_exit_date
    row["delay_trading_days"] = delay
    row["delay_status"] = status
    row["idempotency_key"] = idempotency_key("exit_eval", stage, bar_exit_date, subject=row["subject"])
    return row


def detect_missed_signal_dates(last_completed, current, trading_days):
    """last_completed 與 current 之間（不含兩端）的交易日 = 漏跑日。資料不足回 (None, 'unknown')，不猜。"""
    if not trading_days or not _is_date(current) or not _is_date(last_completed or ""):
        return None, "unknown"
    if last_completed >= current:
        return [], "ok"
    td = sorted(set(str(d)[:10] for d in trading_days))
    return [d for d in td if last_completed < d < current], "ok"


def build_missed_run(stage, missed_date, detected_by_signal_date, versions, *, run_date=None, evaluated_at=None):
    payload = {"detected_by_signal_date": detected_by_signal_date, "signals_backfilled": False,
               "note": "該交易日沒有任何完成紀錄；不補造訊號"}
    row = _base_row("missed_run", stage, missed_date, versions, payload, run_date=run_date,
                    evaluated_at=evaluated_at, outcome="missed", data_status="not_evaluated")
    row["idempotency_key"] = idempotency_key("missed_run", stage, missed_date)
    return row


_FIXED_OUTCOME = {"correction": "correction", "exit_eval": "exit_evaluated", "missed_run": "missed"}
_KIND_ONLY = {"supersedes_id": "correction", "correction_reason": "correction", "subject": "exit_eval",
              "expected_eval_date": "exit_eval", "delay_status": "exit_eval"}


def validate_row(row):
    """回傳錯誤清單（空 = 合格）。寫入前一定要過；欄位規格見 COLUMNS。"""
    e = []
    if not isinstance(row, dict):
        return ["row 不是 dict"]
    missing = [k for k in COLUMNS if k not in row]
    extra = [k for k in row if k not in COLUMNS]
    if missing:
        e.append(f"缺欄位：{missing}")
    if extra:
        e.append(f"多餘欄位：{extra}")
    if missing:
        return e
    for k, (nullable, _) in COLUMNS.items():
        if row[k] is None and not nullable:
            e.append(f"{k} 不可為 None")
    kind = row["snapshot_kind"]
    if kind not in KINDS:
        e.append(f"snapshot_kind 不合法：{kind}")
    if row["schema_version"] != SCHEMA_VERSION:
        e.append("schema_version 不符")
    if not isinstance(row["decision_snapshot_id"], str) or not _UUID_RE.match(row["decision_snapshot_id"]):
        e.append("decision_snapshot_id 不是 uuid")
    if not isinstance(row["stage"], str) or not row["stage"].strip():
        e.append("stage 空白")
    if row["role"] is not None and row["role"] not in ROLES:
        e.append("role 不合法")
    for k in ("signal_date",) + tuple(x for x in ("run_date", "data_asof", "expected_eval_date") if row[x] is not None):
        if not _is_date(row[k]):
            e.append(f"{k} 不是 YYYY-MM-DD")
    if not _is_aware_iso(row["evaluated_at"]):
        e.append("evaluated_at 必須含時區")
    for k, rx in (("commit_sha", _SHA_RE), ("config_version", _CFG_RE), ("data_version", _DAT_RE), ("run_id", _RUNID_RE)):
        if row[k] is not None and (not isinstance(row[k], str) or not rx.match(row[k])):
            e.append(f"{k} 格式錯誤")
    if row["run_attempt"] is not None and (not isinstance(row["run_attempt"], int) or row["run_attempt"] < 1):
        e.append("run_attempt 必須是 ≥1 的整數")
    if row["run_id"] is None and row["run_attempt"] is not None:
        e.append("run_id 未知時 run_attempt 必須為 None")
    vu = row["version_unknown"]
    if not isinstance(vu, list) or sorted(vu) != sorted(k for k in VERSION_FIELDS if row[k] is None):
        e.append("version_unknown 與實際未知欄位不一致")
    if row["data_status"] not in DATA_STATUSES:
        e.append("data_status 不合法")
    if kind == "decision":
        if row["outcome"] not in DECISION_OUTCOMES:
            e.append(f"decision outcome 不合法：{row['outcome']}")
        try:
            rs = ((row["payload"].get("sections") or {}).get("regime") or {}).get("data_status")
        except AttributeError:
            rs = None
        if rs is not None and row["data_status"] == "ok" and rs != "ok":
            e.append(f"盤勢區塊為 {rs}，data_status 不得標成 ok（資料不足不得填正常值）")
    elif kind in _FIXED_OUTCOME and row["outcome"] != _FIXED_OUTCOME[kind]:
        e.append(f"{kind} 的 outcome 必須是 {_FIXED_OUTCOME[kind]}")
    for k, owner in _KIND_ONLY.items():
        if kind == owner and row[k] is None:
            e.append(f"{kind} 必填 {k}")
        if kind != owner and row[k] is not None:
            e.append(f"{k} 只允許出現在 {owner}")
    if kind == "correction":
        if isinstance(row["supersedes_id"], str) and not _UUID_RE.match(row["supersedes_id"]):
            e.append("supersedes_id 不是 uuid")
        if row["supersedes_id"] == row["decision_snapshot_id"]:
            e.append("不可修正自己")
        if isinstance(row["correction_reason"], str) and not row["correction_reason"].strip():
            e.append("correction_reason 空白")
    if kind == "exit_eval":
        if row["delay_status"] not in DELAY_STATUSES:
            e.append("delay_status 不合法")
        d = row["delay_trading_days"]
        if d is not None and (not isinstance(d, int) or d < 0):
            e.append("delay_trading_days 必須是 ≥0 整數或 None")
        if (row["delay_status"] == "unknown") != (d is None):
            e.append("delay_status=unknown 時天數必須為 None（反之亦然）")
        if row["delay_status"] == "on_time" and d != 0:
            e.append("on_time 時天數必須為 0")
    elif row["delay_trading_days"] is not None:
        e.append("delay_trading_days 只允許出現在 exit_eval")
    if not isinstance(row["payload"], dict):
        e.append("payload 必須是 dict")
    else:
        try:
            if payload_hash(row["payload"]) != row["payload_hash"]:
                e.append("payload_hash 與 payload 不符")
        except (TypeError, ValueError) as ex:
            e.append(f"payload 無法序列化：{ex}")
    if not isinstance(row["payload_hash"], str) or not _PH_RE.match(row["payload_hash"]):
        e.append("payload_hash 格式錯誤")
    if not isinstance(row["idempotency_key"], str) or not _IDK_RE.match(row["idempotency_key"]):
        e.append("idempotency_key 格式錯誤")
    return e


# ------------------------------------------------------------------ payload 區塊

def universe_layers(target, downloaded, after_cut, uprices_keys, valid_on_asof):
    """股票池逐層檔數與缺漏（代號只進 payload／資料庫，不進日誌）。
    限制：現行 download_prices 內部已合併『下載失敗』與『<300 根』兩種排除，這裡無法再細分（見交付報告）。"""
    t = [str(s) for s in (target or [])]
    layers = [("target", t), ("downloaded_len300", [s for s in t if s in set(map(str, downloaded or []))]),
              ("after_cut_len300", [s for s in t if s in set(map(str, after_cut or []))]),
              ("uprices", [s for s in t if s in set(map(str, uprices_keys or []))]),
              ("valid_return_on_asof", [s for s in t if s in set(map(str, valid_on_asof or []))])]
    counts = {k: len(v) for k, v in layers}
    dropped = {}
    for (k0, v0), (k1, v1) in zip(layers, layers[1:]):
        s1 = set(v1)
        dropped[f"{k0}->{k1}"] = [s for s in v0 if s not in s1]
    return {"counts": counts, "dropped": dropped}


_REGIME_FIELDS = ("ew", "ma20", "ma60", "ma60_prev10", "b20", "b60", "dd120", "vol20", "vol_med250", "mom5", "n")


def regime_section(uprices, asof):
    """以既有 regime.py 的純函式重算當日完整一列（不修改 regime.py）。
    data_status：ok／insufficient（stress 與 no_stress 皆 False，含 n<20）／error（例外）。資料不足不會被標成 ok。"""
    try:
        import pandas as pd
        import regime as rg
        F = rg.regime_frame(uprices)
        fl = rg.regime_flags(F)
        if asof is not None:
            F = F[F.index <= pd.Timestamp(asof)]
            fl = fl[fl.index <= pd.Timestamp(asof)]
        if len(F) == 0:
            return {"data_status": "insufficient", "asof": None, "raw": None, "flags": None,
                    "valid_return_symbols": []}
        d = F.index[-1]
        raw = {k: _clean(float(F.loc[d, k])) if k != "n" else int(F.loc[d, k]) for k in _REGIME_FIELDS}
        flags = {k: bool(fl.loc[d, k]) for k in rg.REGIME_NAMES}
        # 沿用既有定義：stress 只要任一可算出的壓力旗標成立即成立；no_stress 需要全部指標齊全。
        # 兩者皆 False → insufficient。indicators_complete 另外標明「指標是否全部算得出來」，暖機期 stress 成立時也看得出來。
        status = "ok" if (flags["stress"] or flags["no_stress"]) else "insufficient"
        complete = bool(all(raw[k] is not None for k in ("ew", "ma20", "ma60", "b20", "dd120", "vol20", "vol_med250", "mom5"))
                        and raw["n"] >= rg.MIN_BREADTH_STOCKS)
        closes = pd.DataFrame({s: df["Close"] for s, df in uprices.items()}).sort_index()
        r = closes.pct_change(fill_method=None)
        valid = sorted(str(s) for s in r.columns if d in r.index and pd.notna(r.loc[d, s]))
        return {"data_status": status, "indicators_complete": complete, "asof": str(pd.Timestamp(d).date()),
                "raw": raw, "flags": flags,
                "method": "regime.regime_frame/regime_flags（母體等權重指數，還原價）",
                "valid_return_symbols": valid}
    except Exception as ex:   # noqa: BLE001
        return {"data_status": "error", "asof": None, "raw": None, "flags": None,
                "error": type(ex).__name__, "valid_return_symbols": []}


def gates_section_from_bt_info(info):
    """把 stage_bt_nightly 現有的 info dict 轉成快照區塊（只讀 info，不改它）。"""
    info = info or {}

    def _lst(k):
        return list(info.get(k) or [])
    return {
        "signal_date": info.get("signal_date"),
        "breadth": info.get("breadth"), "gated": info.get("gated"),
        "n_scanned": info.get("n_scanned"), "n_candidates": info.get("n_candidates"),
        "by_rule": dict(info.get("by_rule") or {}),
        "breaker": info.get("breaker") or "",
        "regime_reported": info.get("regime"),
        "regime_gate_mode": info.get("regime_gate_mode"),
        "regime_dropped": _lst("regime_dropped"), "gate_dropped": _lst("gate_dropped"),
        "cap_dropped": _lst("cap_dropped"), "slot_dropped": _lst("slot_dropped"),
        "old_score_v2": info.get("old_score_v2"), "revenue": info.get("revenue"),
    }


class Collector:
    """在一次執行中逐步累積 payload；所有方法都不拋例外（任何錯誤記在 collector_errors）。"""

    def __init__(self):
        self.sections = {}
        self.fail_open_events = []
        self.collector_errors = []
        self.scratch = {}      # mark() 存的原始參考（不直接進 payload，由 BtRunRecorder 收尾時整理）
        self.exits = []

    def mark(self, name, value):
        """只存參考，不複製、不計算（value 可為無參數函式，延後到這裡才求值；例外一律吞下並記錄）。"""
        try:
            self.scratch[name] = value() if callable(value) else value
        except Exception as ex:   # noqa: BLE001
            self.collector_errors.append({"section": f"mark:{name}", "error": type(ex).__name__})

    def mark_exit(self, row, res):
        try:
            self.exits.append({"id": (row or {}).get("id"), "strategy_tag": (row or {}).get("strategy_tag"),
                               "exit_date": str((res or {}).get("exit_date"))[:10], "reason": (res or {}).get("reason"),
                               "net_ret": _clean((res or {}).get("net_ret")), "days_held": _clean((res or {}).get("days_held"))})
        except Exception as ex:   # noqa: BLE001
            self.collector_errors.append({"section": "mark_exit", "error": type(ex).__name__})

    def add(self, name, fn, *a, **k):
        try:
            self.sections[name] = _clean(fn(*a, **k) if callable(fn) else fn)
        except Exception as ex:   # noqa: BLE001
            self.collector_errors.append({"section": name, "error": type(ex).__name__})

    def fail_open(self, point, exc):
        """記錄某個閘門因例外而沒有套用（現行程式的 fail-open 行為；本模組不改變它，只記錄）。"""
        try:
            self.fail_open_events.append({"point": str(point), "error": type(exc).__name__ if exc else None})
        except Exception:   # noqa: BLE001
            pass

    def payload(self):
        return {"sections": self.sections, "fail_open_events": list(self.fail_open_events),
                "collector_errors": list(self.collector_errors), "payload_schema": SCHEMA_VERSION}


def derive_data_status(payload):
    """由 payload 推出 data_status：有盤勢區塊 → 用它的狀態；沒有 → not_evaluated（不預設 ok）。"""
    try:
        rs = ((payload.get("sections") or {}).get("regime") or {}).get("data_status")
    except AttributeError:
        return "not_evaluated"
    return rs if rs in DATA_STATUSES else "not_evaluated"


# ------------------------------------------------------------------ 寫入器

class WriteResult:
    __slots__ = ("status", "decision_snapshot_id", "detail")
    SAVED = ("written", "duplicate")

    def __init__(self, status, decision_snapshot_id=None, detail=""):
        self.status, self.decision_snapshot_id, self.detail = status, decision_snapshot_id, detail

    @property
    def saved(self):
        """只有 written／duplicate（且雜湊一致）才算已保存；其他狀態一律 False，不得對外宣稱已存。"""
        return self.status in self.SAVED

    def __repr__(self):
        return f"WriteResult({self.status}, {self.decision_snapshot_id}, {self.detail!r})"


def _pg_code(ex):
    code = getattr(ex, "code", None)
    if code:
        return str(code)
    m = re.search(r"\b(23505|42501|42P01)\b", str(ex))
    return m.group(1) if m else None


class SnapshotWriter:
    """append-only 寫入器。只用 insert(ON CONFLICT DO NOTHING) 與 select；沒有 update／delete。"""

    def __init__(self, client, enabled=False, env=None, retries=1):
        env = os.environ if env is None else env
        self.client = client
        self.enabled = bool(enabled) and str(env.get(WRITE_ENV, "")).strip() == "1" and client is not None
        self.retries = max(0, int(retries))

    def _lookup(self, key):
        r = (self.client.table(TABLE).select("decision_snapshot_id,payload_hash")
             .eq("idempotency_key", key).limit(1).execute())
        return (getattr(r, "data", None) or [None])[0]

    def write(self, row):
        sid = row.get("decision_snapshot_id") if isinstance(row, dict) else None
        if not self.enabled:
            return WriteResult("disabled", sid, "寫入未啟用（未保存）")
        errs = validate_row(row)
        if errs:
            return WriteResult("invalid", sid, "；".join(errs)[:500])
        last = None
        for _ in range(1 + self.retries):
            try:
                r = (self.client.table(TABLE)
                     .upsert(row, on_conflict="idempotency_key", ignore_duplicates=True).execute())
                data = getattr(r, "data", None) or []
                if any(isinstance(x, dict) and x.get("decision_snapshot_id") == sid for x in data):
                    return WriteResult("written", sid)
                ex_row = self._lookup(row["idempotency_key"])
                if ex_row is None:
                    return WriteResult("unconfirmed", sid, "寫入回應為空且查無此鍵（未確認保存）")
                if ex_row.get("payload_hash") == row["payload_hash"]:
                    return WriteResult("duplicate", ex_row.get("decision_snapshot_id"), "同鍵同內容已存在")
                return WriteResult("conflict", ex_row.get("decision_snapshot_id"), "同鍵但內容不同（未覆寫，需人工檢查）")
            except Exception as ex:   # noqa: BLE001
                last = ex
                code = _pg_code(ex)
                if code == "23505":
                    return WriteResult("conflict", sid, "違反唯一約束（例如同訊號日已有 completed 決策）")
                if code in ("42501", "42P01"):
                    break     # 權限不足／表不存在：重試無意義
        return WriteResult("failed", sid, f"{type(last).__name__}" if last else "unknown")


def log_line(row, result):
    """給 Actions 日誌的單行摘要：不含代號、價格、payload 內容。"""
    p = (row or {}).get("payload") or {}
    uni = ((p.get("sections") or {}).get("universe") or {}).get("counts") if isinstance(p, dict) else None
    cnt = ",".join(f"{k}={v}" for k, v in (uni or {}).items())
    return (f"[decision_snapshot] kind={(row or {}).get('snapshot_kind')} outcome={(row or {}).get('outcome')} "
            f"data={(row or {}).get('data_status')} status={result.status} saved={result.saved} "
            f"id={result.decision_snapshot_id} unknown={','.join((row or {}).get('version_unknown') or []) or '-'}"
            + (f" counts[{cnt}]" if cnt else ""))


# ------------------------------------------------------------------ PR-1b：bt_nightly 接入（收尾與寫入）

STAGE_BT = "bt_nightly"
_SKIP_RESULTS = ("already_complete", "already_disabled", "in_progress_skip")
_STAGE_STATUS = {"ok": "completed", "disabled": "disabled", "no_universe": "no_universe",
                 "data_incomplete": "data_incomplete", "stale_data": "stale_data"}


def map_bt_outcome(out, exc=None):
    """把 bt_nightly_entry 的回傳值對應成 decision outcome（只讀回傳值，不改它）。"""
    if exc is not None or not isinstance(out, dict):
        return "error"
    r = out.get("result")
    if r in _SKIP_RESULTS:
        return r
    if r == "failed":
        return "access_failed"
    if r == "ran":
        return _STAGE_STATUS.get(str(out.get("status")), "error")
    return "error"


def recorder_if_enabled(role, env=None):
    """寫入開關關閉（預設）或乾跑時回 None：呼叫端完全不建立收集器，正式流程一行都不多跑。"""
    env = os.environ if env is None else env
    if str(env.get(WRITE_ENV, "")).strip() != "1" or str(env.get("BT_DRY_RUN", "")).strip() == "1":
        return None
    return BtRunRecorder(role, env=env)


class BtRunRecorder:
    """一次 bt_nightly_entry 執行的快照收尾器。finish() 永遠不拋例外、不回傳任何影響交易的值。"""

    def __init__(self, role, env=None):
        self.role = role if role in ROLES else None
        self.env = os.environ if env is None else env
        self.collector = Collector()
        self.results = []

    def _trading_days(self, uprices):
        days = set()
        for df in (uprices or {}).values():
            try:
                days.update(str(d)[:10] for d in df.index)
            except Exception:   # noqa: BLE001
                continue
        return sorted(days)

    def _last_completed(self, sb, before):
        r = (sb.table(TABLE).select("signal_date").eq("stage", STAGE_BT).eq("snapshot_kind", "decision")
             .eq("outcome", "completed").lt("signal_date", before).order("signal_date", desc=True).limit(1).execute())
        rows = getattr(r, "data", None) or []
        return str(rows[0]["signal_date"])[:10] if rows else None

    def _write(self, writer, row):
        res = writer.write(row)
        self.results.append((row.get("snapshot_kind"), res))
        try:
            print(log_line(row, res))
        except Exception:   # noqa: BLE001
            pass
        return res

    def finish(self, sb, out, signal_date, run_date=None, exc=None):
        try:
            return self._finish(sb, out, signal_date, run_date, exc)
        except Exception as ex:   # noqa: BLE001
            try:
                print(f"[decision_snapshot] 收尾失敗（不影響交易）：{type(ex).__name__}")
            except Exception:   # noqa: BLE001
                pass
            return self.results

    def _finish(self, sb, out, signal_date, run_date, exc):
        c, sc = self.collector, self.collector.scratch
        outcome = map_bt_outcome(out, exc)
        uprices = sc.get("uprices")
        as_of = sc.get("as_of")
        if uprices is not None:
            reg = regime_section(uprices, as_of)
            valid = reg.pop("valid_return_symbols", [])
            c.sections["regime"] = reg
            c.add("universe", universe_layers, sc.get("universe"), sc.get("downloaded"), sc.get("after_cut"),
                  list(uprices), valid)
        if "info" in sc:
            c.add("gates", gates_section_from_bt_info, sc["info"])
        for k in ("breaker", "picked", "counts"):
            if k in sc:
                c.add(k, sc[k])
        c.sections["run"] = _clean({"role": self.role, "entry_result": (out or {}).get("result") if isinstance(out, dict) else None,
                                    "stage_status": (out or {}).get("status") if isinstance(out, dict) else None,
                                    "decision_row": (out or {}).get("decision") if isinstance(out, dict) else None,
                                    "exception": type(exc).__name__ if exc is not None else None})
        payload = c.payload()
        meta = data_meta(uprices) if uprices else None
        versions = version_identity(env=self.env, cfg=sc.get("cfg"), meta=meta)
        writer = SnapshotWriter(sb, enabled=True, env=self.env)
        row = build_decision(STAGE_BT, signal_date, outcome, payload, versions, role=self.role, run_date=run_date,
                             data_asof=as_of, data_status=derive_data_status(payload))
        self._write(writer, row)
        days = self._trading_days(uprices)
        for ex_ in c.exits:
            if ex_.get("id") is None or not _is_date(ex_.get("exit_date")):
                continue
            self._write(writer, build_exit_eval(STAGE_BT, ex_["id"], ex_["exit_date"], as_of or signal_date, days,
                                                ex_, versions, run_date=run_date))
        if outcome == "completed" and days:
            try:
                last = self._last_completed(sb, signal_date)
            except Exception as ex:   # noqa: BLE001
                last = None
                print(f"[decision_snapshot] 讀取上次完成日失敗，本次不偵測漏跑：{type(ex).__name__}")
            missed, st = detect_missed_signal_dates(last, signal_date, days)
            for d in (missed or []):
                self._write(writer, build_missed_run(STAGE_BT, d, signal_date, versions, run_date=run_date))
        return self.results
