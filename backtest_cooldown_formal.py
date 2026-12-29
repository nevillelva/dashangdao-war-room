"""獨立研究用冷卻判定模組（B-2 第一階段）。純函式、只用標準函式庫；不連資料庫、不連網、不修改輸入。
本階段不接入任何既有回測或正式交易流程。

沿用正式端 risk_gate.eval_cooldown 的口徑：
  視窗（日曆日）＝ cooldown_days * 3 // 2 + 2（預設 20 → 32）；紀錄的 entry_date ∈ [as_of − 視窗, as_of] 即計入冷卻。
  只看同 trade_type、同 symbol；不分策略（同股跨策略不得規避冷卻）；不同 trade_type 互不影響。
  第 32 日仍擋、第 33 日解除。冷卻與持倉上限、每日名額、族群限制各自獨立，不在本模組判斷。

判定以「as_of 當時可見的紀錄」為準，不使用 as_of 之後才知道的成交、取消、平倉。
缺少必要資訊時回「incomparable」（不可比較），絕不自行假設已成交或直接放行。
未取得名額、未建立紀錄的訊號不會出現在 records，所以不占冷卻。

records 的每一筆（dict）有兩種寫法：
 1) 快照列（與正式資料表一致）：symbol、trade_type、status、entry_date。
    status 必須是 pending／holding／closed／cancelled 之一；cancelled 列只要還在清單中就視為仍留存，會計入。
    entry_date 在 as_of 之後者視為未來紀錄，排除並計數（正式查詢沒有上界，不適合直接用於歷史重播）。
 2) 生命週期列（有 signal_date）：用事件日期重建 as_of 當時的 entry_date。
    pending 建立時 entry_date＝signal_date；status 為 holding／closed 且 fill_date≤as_of 時，entry_date 改為 fill_date；
    status＝cancelled 時需 cancel_date；cancel_date≤as_of 時需 retained（True＝列仍留存→計入、False＝列已不存在→不計）。
    as_of 當時尚未發生的成交／取消視為還是 pending（entry_date＝signal_date）。signal_date 在 as_of 之後則整列不可見。
"""
import datetime as _dt
import re
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_COOLDOWN_DAYS = 20
KNOWN_STATUS = ("pending", "holding", "closed", "cancelled")
_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[T ].*)?$")


def _is_int(v, lo=0):
    return isinstance(v, int) and not isinstance(v, bool) and v >= lo


def cooldown_window_days(cooldown_days=DEFAULT_COOLDOWN_DAYS):
    """正式公式：cooldown_days * 3 // 2 + 2（預設 20 → 32 日曆日）。cooldown_days 必須是 ≥1 的整數，否則 ValueError。"""
    if not _is_int(cooldown_days, 1):
        raise ValueError("CONFIG_INVALID")
    return cooldown_days * 3 // 2 + 2


def _to_date(v):
    """date／datetime／'YYYY-MM-DD'（可接 T 或空白後的時間）→ date；其他（含 None、bool、int、NaT）→ None。"""
    if isinstance(v, _dt.datetime):
        if v != v:                      # NaT
            return None
        return v.date()
    if isinstance(v, _dt.date):
        return v
    if isinstance(v, str):
        m = _DATE_RE.match(v)
        if not m:
            return None
        try:
            return _dt.date.fromisoformat(m.group(1))
        except ValueError:
            return None
    return None


@dataclass(frozen=True)
class CooldownResult:
    status: str                 # "ok"：可判定（個別 symbol 仍可能不可比較）／"incomparable"：整體不可比較
    blocked: frozenset          # 確定被冷卻擋下的 symbol
    unknown_symbols: frozenset  # 紀錄不完整、該 symbol 不可比較
    global_reasons: tuple       # 整體不可比較的原因碼
    symbol_reasons: tuple       # ((symbol, 原因碼), ...)
    excluded_future: int        # as_of 之後才出現而被排除的紀錄數
    window_days: object         # 日曆日視窗（參數不合法時為 None）
    cut: object                 # 視窗起點（date 或 None）


def _incomparable(reasons, window=None):
    return CooldownResult("incomparable", frozenset(), frozenset(), tuple(reasons), (), 0, window, None)


def _classify(rec, as_of, cut, trade_type):
    """回傳 (kind, symbol, code)；kind：count／skip／future／unknown（單一 symbol）／global（無法歸屬 symbol）。"""
    if not isinstance(rec, Mapping):
        return "global", None, "RECORD_NOT_DICT"
    sym = rec.get("symbol")
    sym_ok = isinstance(sym, str) and bool(sym.strip())
    tt = rec.get("trade_type")
    if not isinstance(tt, str) or not tt:
        return ("unknown", sym, "TRADE_TYPE_MISSING") if sym_ok else ("global", None, "SYMBOL_INVALID")
    if tt != trade_type:
        return "skip", None, None
    if not sym_ok:
        return "global", None, "SYMBOL_INVALID"
    status = rec.get("status")
    if status not in KNOWN_STATUS:
        return "unknown", sym, "STATUS_UNKNOWN"
    if rec.get("signal_date") is None:                          # 快照列
        raw = rec.get("entry_date")
        if raw is None:
            return "unknown", sym, "ENTRY_DATE_MISSING"
        entry = _to_date(raw)
        if entry is None:
            return "unknown", sym, "ENTRY_DATE_INVALID"
    else:                                                       # 生命週期列
        sig = _to_date(rec.get("signal_date"))
        if sig is None:
            return "unknown", sym, "LIFECYCLE_DATE_INVALID"
        if sig > as_of:
            return "future", None, None
        entry = sig
        if status in ("holding", "closed"):
            raw = rec.get("fill_date")
            if raw is None:
                return "unknown", sym, "LIFECYCLE_FILL_DATE_MISSING"
            fill = _to_date(raw)
            if fill is None:
                return "unknown", sym, "LIFECYCLE_DATE_INVALID"
            if fill < sig:
                return "unknown", sym, "LIFECYCLE_INCONSISTENT"
            if fill <= as_of:
                entry = fill
        elif status == "cancelled":
            raw = rec.get("cancel_date")
            if raw is None:
                return "unknown", sym, "LIFECYCLE_CANCEL_STATE_MISSING"
            cancel = _to_date(raw)
            if cancel is None:
                return "unknown", sym, "LIFECYCLE_DATE_INVALID"
            if cancel < sig:
                return "unknown", sym, "LIFECYCLE_INCONSISTENT"
            if cancel <= as_of:
                retained = rec.get("retained")
                if not isinstance(retained, bool):
                    return "unknown", sym, "LIFECYCLE_CANCEL_STATE_MISSING"
                if not retained:
                    return "skip", None, None
    if entry > as_of:
        return "future", None, None
    return ("count", sym, None) if entry >= cut else ("skip", None, None)


def evaluate_cooldown(records, as_of, trade_type, cooldown_days=DEFAULT_COOLDOWN_DAYS):
    """回傳 CooldownResult。不修改輸入、不拋例外（任何無法判定的情況都以 incomparable 表示）。"""
    glob = []
    window = None
    try:
        window = cooldown_window_days(cooldown_days)
    except ValueError:
        glob.append("CONFIG_INVALID")
    as_of_d = _to_date(as_of)
    if as_of_d is None:
        glob.append("AS_OF_INVALID")
    if not isinstance(trade_type, str) or not trade_type:
        glob.append("TRADE_TYPE_INVALID")
    if records is None:
        glob.append("RECORDS_NONE")
    elif isinstance(records, (str, bytes, Mapping)) or not hasattr(records, "__iter__"):
        glob.append("RECORDS_NOT_ITERABLE")
    if glob:
        return _incomparable(glob, window)
    try:
        items = list(records)
    except Exception:  # noqa: BLE001
        return _incomparable(["RECORDS_UNREADABLE"], window)
    cut = as_of_d - _dt.timedelta(days=window)
    blocked, unknown, reasons, future = set(), set(), [], 0
    for rec in items:
        try:
            kind, sym, code = _classify(rec, as_of_d, cut, trade_type)
        except Exception:  # noqa: BLE001
            return _incomparable(["RECORD_UNREADABLE"], window)
        if kind == "count":
            blocked.add(sym)
        elif kind == "future":
            future += 1
        elif kind == "unknown":
            unknown.add(sym)
            reasons.append((sym, code))
        elif kind == "global":
            return _incomparable([code], window)
    return CooldownResult("ok", frozenset(blocked), frozenset(unknown), (), tuple(reasons), future, window, cut)


def verdict(result, symbol):
    """'block'（確定被擋）／'release'（確定可進場）／'incomparable'（不可比較，不得當作放行）。"""
    if result.status != "ok" or not isinstance(symbol, str) or not symbol:
        return "incomparable"
    if symbol in result.blocked:
        return "block"
    if symbol in result.unknown_symbols:
        return "incomparable"
    return "release"


def check_symbol(records, symbol, as_of, trade_type, cooldown_days=DEFAULT_COOLDOWN_DAYS):
    """便利函式：evaluate_cooldown＋verdict。"""
    return verdict(evaluate_cooldown(records, as_of, trade_type, cooldown_days), symbol)
