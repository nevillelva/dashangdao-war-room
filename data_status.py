"""【R76】每日資料狀態：某交易日上市行情與三大法人齊不齊、能不能據以出訊號。只讀、不連外部網站。

status：
  complete 母體內行情與法人全部有效
  partial  有缺漏（missing_close／missing_inst 列出代號，missing_volume 是有收盤但缺量的檔數）；覆蓋不足 MIN_COVERAGE 時 blocks_signal=True
  missing  行情或法人整日沒有任何有效值
  unknown  沒有母體、休市或讀取失敗，無法判斷（一律 blocks_signal=True，畫面不得顯示為安全）
blocks_signal 是「整個上市市場今天能不能出訊號」；個別股票缺資料由 system_scheduler 逐檔阻擋。
缺值一律是缺值，不代 0；法人淨額 0 是有效值。missing_close 可能含當日無成交者（快照不區分）。
"""
import math
import re

MIN_COVERAGE = 0.9
MIN_UNIVERSE = 800          # 上市普通股母體下限；低於此不當作母體
_PLAIN = re.compile(r"^(?!00)\d{4}$")
_INST = ("foreign_buy", "trust_buy", "dealer_buy")


def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def summarize_day(day, snapshot_rows, universe):
    """snapshot_rows：該日合併列 {symbol, close_price, trading_volume, foreign_buy, trust_buy, dealer_buy}。
    universe=None 表示不知道當日應有哪些股票 → unknown。同代號多列時合併有值的欄位。"""
    merged = {}
    for r in snapshot_rows or []:
        s = str(r.get("symbol") or "").strip()
        if s and (universe is None or s in universe):
            merged.setdefault(s, {}).update({k: v for k, v in r.items() if v is not None})
    close, volume, inst, suspect = set(), set(), set(), 0
    for s, r in merged.items():
        if (_num(r.get("close_price")) or 0) > 0:
            close.add(s)
        v = _num(r.get("trading_volume"))
        if v is not None and v >= 0:
            volume.add(s)
        vals = [_num(r.get(k)) for k in _INST]
        if None not in vals:
            inst.add(s)
            suspect += vals[0] != 0 and vals[0] == vals[2]
    out = {"date": day, "universe": None if universe is None else len(universe), "close_valid": len(close),
           "volume_valid": len(volume), "inst_valid": len(inst), "missing_close": [], "missing_inst": [], "missing_volume": 0,
           "status": "unknown", "blocks_signal": True, "dealer_suspect": suspect,
           "source": "twse_market_snapshot＋inst_holding（上市）"}
    if not universe:
        return out
    out["missing_close"] = sorted(set(universe) - close)
    out["missing_inst"] = sorted(set(universe) - inst)
    out["missing_volume"] = len(close - volume)          # 有收盤卻沒有成交量（10/12、10/13 各約 930 檔）
    if not close or not inst:
        out["status"] = "missing"
        return out
    out["status"] = "partial" if out["missing_close"] or out["missing_inst"] or out["missing_volume"] else "complete"
    out["blocks_signal"] = min(len(close), len(inst)) < MIN_COVERAGE * len(universe)
    return out


def _all(make_query, page=1000):
    rows, off = [], 0
    while True:
        part = make_query().range(off, off + page - 1).execute().data or []
        rows += part
        if len(part) < page:
            return rows
        off += page


def _snapshot(sb, day):
    return _all(lambda: sb.table("twse_market_snapshot").select("symbol,close_price,trading_volume")
                .eq("trade_date", day).order("symbol"))


def _plain(rows):
    return {str(r.get("symbol")) for r in rows if _PLAIN.match(str(r.get("symbol") or ""))}


def _universe(sb, day, day_syms):
    """當日母體。當日列數夠就用當日；不夠（例如只補了一部分）改取最近一個完整快照日，不拿殘缺列數當分母。"""
    if len(day_syms) >= MIN_UNIVERSE:
        return day_syms
    before = day
    for _ in range(5):
        got = (sb.table("twse_market_snapshot").select("trade_date").lt("trade_date", before)
               .order("trade_date", desc=True).limit(1).execute().data) or []
        if not got:
            return None
        before = str(got[0]["trade_date"])[:10]
        syms = _plain(_snapshot(sb, before))
        if len(syms) >= MIN_UNIVERSE:
            return syms | day_syms
    return None


def load_status(sb, days, is_trading_day=None):
    """逐日回傳 summarize_day 結果，另加 otc_inst_valid（上櫃法人有效檔數，只供參考、不併入上市判斷）。只讀、不丟例外。
    is_trading_day(iso)->bool：呼叫端提供休市日曆；不給就不判斷休市（休市日會顯示 missing）。"""
    out = []
    for day in days:
        r = summarize_day(day, [], None)
        r["otc_inst_valid"] = None
        if is_trading_day and not is_trading_day(day):
            r["source"] = "休市日，沒有資料屬正常"
            out.append(r)
            continue
        try:
            snap = _snapshot(sb, day)
            inst = _all(lambda: sb.table("inst_holding").select("symbol,foreign_buy,trust_buy,dealer_buy")
                        .eq("date", day).order("symbol"))
            uni = _universe(sb, day, _plain(snap))
            r = summarize_day(day, snap + inst, uni)
            r["otc_inst_valid"] = None if uni is None else len(_plain(inst) - uni)
        except Exception as e:  # noqa: BLE001  畫面用：讀不到就是未知，不可讓頁面壞掉或顯示正常
            r["source"] = f"讀取失敗：{type(e).__name__}"
        out.append(r)
    return out
