"""【R76】畫面上的資料狀態：把「完整／缺漏／未知／沒有紀錄／讀取失敗／沒有權限」分開說清楚。
判讀都是純函式；render_* 只負責畫，st 由呼叫端傳入，方便不裝 streamlit 也能測。錯誤只顯示類別，不顯示內容。"""
import datetime as dt
import json
import re

import pandas as pd

import pe_quality
import tw_calendar

SYNC_READY = dt.time(22, 30)    # 當日快照約 22:04 寫入
_STATUS = {"complete": "✅ 完整", "partial": "⚠️ 部分缺漏", "missing": "❌ 沒有資料", "unknown": "❓ 未知"}


# ── 每日行情／法人 ─────────────────────────────
def recent_days(now, n=3):
    """最近 n 個應該已同步完成的交易日，新到舊。now 為台北時間。"""
    d = now.date() if now.time() >= SYNC_READY else now.date() - dt.timedelta(days=1)
    out = []
    while len(out) < n:
        if d.weekday() < 5 and d.isoformat() not in tw_calendar.CLOSED:
            out.append(d.isoformat())
        d -= dt.timedelta(days=1)
    return out


def fetch_data_status(sb, days, loader=None):
    """回傳 (state, rows)。state：ok／no_module／offline／error:類別／empty。"""
    if sb is None:
        return "offline", []
    if loader is None:
        try:
            from data_status import load_status as loader
        except ImportError:
            return "no_module", []
    try:
        got = {str(r.get("date")): r for r in loader(sb, list(days)) or []}
    except Exception as e:  # noqa: BLE001
        return f"error:{type(e).__name__}", []
    if not got:
        return "empty", []
    failed = [m[1] for m in (re.match(r"讀取失敗[：:]\s*(\w+)", str(r.get("source") or "")) for r in got.values()) if m]
    if len(failed) == len(got):          # 檢查模組把例外收成逐日「讀取失敗」；全部都失敗就是來源錯誤，不是資料未知
        return f"error:{failed[0]}", []
    return "ok", [got.get(d) or {"date": d, "status": "unknown"} for d in days]


def _kind(row):
    s = row.get("status")
    if s not in _STATUS or (s == "complete" and row.get("universe") is None):
        return "unknown"
    return s


def day_row(row):
    miss = [f"缺{lbl} {len(row.get(k) or [])}" for lbl, k in (("收盤", "missing_close"), ("法人", "missing_inst")) if row.get(k)]
    miss += [f"{lbl} {row[k]}" for lbl, k in (("缺成交量", "missing_volume"), ("自營商欄疑似錯置", "dealer_suspect")) if row.get(k)]
    show = lambda k: "未知" if row.get(k) is None else str(row[k])   # noqa: E731
    return {"交易日": row.get("date"), "狀態": _STATUS[_kind(row)], "母體": show("universe"), "收盤": show("close_valid"),
            "成交量": show("volume_valid"), "法人": show("inst_valid"), "缺漏": "、".join(miss) or ("—" if _kind(row) == "complete" else "未知"),
            "訊號": "停止" if row.get("blocks_signal") else ("未知" if _kind(row) == "unknown" else "照常"), "來源": row.get("source") or "未知"}


def data_headline(state, rows):
    """(st 方法名, 一句話)。"""
    if state == "offline":
        return "warning", "資料庫未連線，無法確認行情與法人資料是否完整。"
    if state == "no_module":
        return "warning", "資料狀態未知：這個版本還沒有資料狀態檢查，不能當作資料完整。"
    if state.startswith("error:"):
        return "error", f"資料狀態讀取失敗（{state[6:]}）：這是來源錯誤，不代表資料完整，也不代表沒有資料。"
    if state == "empty":
        return "warning", "最近交易日的資料狀態沒有紀錄。"
    last = rows[0]
    k = _kind(last)
    if k == "unknown":
        return "warning", f"❓ {last['date']} 資料狀態未知：無法確認行情與法人有沒有缺漏，不能當作安全" + (
            "，不產生訊號。" if last.get("blocks_signal") else "。")
    if last.get("blocks_signal"):
        return "warning", (f"🛑 {last['date']} 資料不足，受影響的股票不產生訊號："
                         f"{day_row(last)['缺漏']}。沒有訊號不等於沒有機會，也不等於安全。")
    if k == "complete":
        return "caption", f"{last['date']} 行情與法人資料完整。"
    return "warning", f"{last['date']} 資料狀態：{_STATUS[k]}（{day_row(last)['缺漏']}）。"


def render_data_status(st, state, rows):
    fn, msg = data_headline(state, rows)
    getattr(st, fn)(msg)
    if rows:
        st.dataframe(pd.DataFrame([day_row(r) for r in rows]), width="stretch", hide_index=True)


# ── 本益比 ─────────────────────────────
def pe_market_summary(rows):
    """最新一日快照的 PE 可用狀況。rows 為同一個 trade_date 的列。"""
    if not rows:
        return None
    qs = [pe_quality.describe_pe_history(pd.DataFrame([{**r, "PER": r.get("pe"), "PBR": r.get("pb_ratio")}])) for r in rows]
    n = lambda f: sum(1 for q in qs if f(q))   # noqa: E731
    return {"row_date": rows[0]["trade_date"], "total": len(rows), "usable": n(lambda q: q["status"] == "usable"),
            "source_blank": n(lambda q: q["missing_kind"] == "source_blank"), "not_synced": n(lambda q: q["missing_kind"] == "not_synced"),
            "other": n(lambda q: q["status"] not in ("usable", "missing")),
            "pe_data_date": next((q["pe_data_date"] for q in qs if q["pe_data_date"]), None),
            "first_seen_at": max((q["first_seen_at"] for q in qs if q["first_seen_at"]), default=None)}


def pe_market_text(s):
    if not s:
        return "上市本益比沒有紀錄。"
    return (f"上市本益比：資料列 {s['row_date']}，實際對應交易日 {s['pe_data_date'] or '未核實'}，寫入時間 {s['first_seen_at'] or '未知'}。"
            f"{s['total']} 檔中可用 {s['usable']}；來源空白 {s['source_blank']}、整列未同步 {s['not_synced']}、其他異常 {s['other']}，"
            "這些一律標示無法判定（來源沒有說明是虧損或不適用，本站不推論）。")


def scan_pe_cell(row):
    """掃描清單的本益比品質欄。以掃描日當作「今天」。"""
    q = row.get("peq")
    if isinstance(q, str):
        try:
            q = json.loads(q)
        except ValueError:
            q = None
    why = pe_quality.problem(q, row.get("scan_date"))
    return "可用" if why is None else f"❓ 無法判定（{pe_quality.STATUS_TEXT[why]}）"


# ── ETF ─────────────────────────────
def etf_status(master, sync_state, qc_pending, today, old_days=7):
    """sync_state／qc_pending 為 None 代表讀取失敗（不是沒有）。"""
    priced, missing, old, ds = 0, [], [], {}
    for m in master or []:
        if m.get("last_price") in (None, "", 0):
            missing.append(m["symbol"])
            continue
        priced += 1
        try:
            ds[m["symbol"]] = dt.date.fromisoformat(str(m.get("price_date"))[:10])
        except ValueError:
            old.append(m["symbol"])          # 有價但沒有日期，不能當作最新
    newest = max(ds.values(), default=None)
    old += [s for s, d in ds.items() if (newest - d).days > old_days]
    ok = sync_state is not None
    return {"total": len(master or []), "priced": priced, "missing": missing, "old": sorted(old),
            "newest": newest.isoformat() if newest else None, "newest_age": (today - newest).days if newest else None,
            "sync_ok": ok, "synced": len(sync_state or {}), "synced_to": max((sync_state or {}).values(), default=None),
            "never_synced": sorted(m["symbol"] for m in master or [] if m["symbol"] not in sync_state) if ok else [],
            "qc_ok": qc_pending is not None, "qc_pending": sorted(qc_pending or {})}


def _some(xs, n=8):
    return "、".join(xs[:n]) + (f" 等 {len(xs)} 檔" if len(xs) > n else "")


def etf_lines(s):
    price = f"現價：{s['total']} 檔中 {s['priced']} 檔有現價，最新 {s['newest'] or '無'}"
    if s["newest_age"] is not None and s["newest_age"] > 7:
        price += f"（距今 {s['newest_age']} 天，來源可能停止更新）"
    if s["missing"]:
        price += f"；缺價 {len(s['missing'])} 檔（{_some(s['missing'])}），不以其他價格代替"
    if s["old"]:
        price += f"；現價過舊或沒有日期 {len(s['old'])} 檔（{_some(s['old'])}）"
    if not s["sync_ok"]:
        sync = "日收盤：同步狀態讀取失敗（來源錯誤，不代表沒有價格）"
    elif not s["synced"]:
        sync = "日收盤：沒有同步紀錄"
    else:
        sync = f"日收盤：已同步 {s['synced']} 檔，最後一日 {s['synced_to']}" + (
            f"；{len(s['never_synced'])} 檔沒有同步紀錄（{_some(s['never_synced'])}）" if s["never_synced"] else "")
    if not s["qc_ok"]:
        qc = "價格跳動查證（QC）：查證資料讀取失敗，回測先不開放"
    elif s["qc_pending"]:
        qc = f"價格跳動查證（QC）：{len(s['qc_pending'])} 檔待確認（{_some(s['qc_pending'])}），確認前不列入回測"
    else:
        qc = "價格跳動查證（QC）：目前沒有待確認的項目（只檢查大幅跳動，不代表每筆價格都核對過）"
    return {"price": price, "sync": sync, "qc": qc}


# ── 財報 ─────────────────────────────
def fin_summary(rows, today, names=None):
    import fin_period
    codes = [fin_period.status(r.get("quarter_date"), r["symbol"], today, (names or {}).get(r["symbol"], ""))["code"] for r in rows or []]
    return {"total": len(codes), **{k: codes.count(k) for k in ("current", "not_due", "stale", "unknown")},
            "last_scan": max((str(r["scan_date"])[:10] for r in rows or [] if r.get("scan_date")), default=None)}


def screener_message(err, n_rows, n_match):
    """(st 方法名, 訊息)；有結果時回傳 None。"""
    if err:
        return "error", f"財報資料讀取失敗（{err}）：這是來源錯誤，不是沒有符合條件的股票，請稍後再按一次。"
    if not n_rows:
        return "info", "目前沒有任何掃描紀錄，等系統完成第一批掃描後才有資料。"
    if not n_match:
        return "info", f"已掃描的 {n_rows} 檔中沒有符合篩選條件的股票，可以放寬條件。"
    return None


# ── 清單讀取 ─────────────────────────────
def hydrate_text(status, admin):
    what = "持倉／雷達／觀察清單" if admin else "公開觀察清單"
    return {"ok": f"☁️ {what}：✅ 已讀取",
            "empty": f"☁️ {what}：雲端沒有存過資料，目前顯示預設清單",
            "error": f"☁️ {what}：⚠️ 讀取失敗，目前顯示預設清單（不代表雲端沒有資料），請按下方按鈕重試",
            "disabled": f"☁️ {what}：⚠️ 資料庫未連線，" + ("清單只存在本機，重新部署會清空" if admin else "目前顯示預設清單"),
            }.get(status, f"☁️ {what}：尚未讀取")
