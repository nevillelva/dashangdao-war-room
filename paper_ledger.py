# -*- coding: utf-8 -*-
"""三帳帳本的寫入、還原與瘦身：全部經由資料庫函式（supabase_migration_r76_paper_ledger_guard.sql）。

  · 每次推進先取 base()（本日版次、前一帳本列版次），寫入時原樣帶回；資料庫在同一把鎖內比對，任一項變了就拒絕。
  · 資料庫還沒裝保護函式時一律拒絕寫入（LedgerGuardMissing），不退回「先讀再寫」。
  · 還原只補空缺：同日已有帳本、或更後面已有帳本，都拒絕。
"""
import json
import os
import re

import paper_forward as F

TABLE, PREFIX = F.TABLE, F.PREFIX
KEEP_FULL = 10                 # 最近幾個已推進日保留完整帳本（與資料庫函式的下限一致）
API = 1
MIGRATION = "supabase_migration_r76_paper_ledger_guard.sql"
REASONS = {"same_day_changed": "本日已被其他執行寫入，請重新取基準後再跑", "prior_changed": "前一日帳本在推進途中被改寫，請重跑本日",
           "later_advanced": "之後的日子已推進，不得改寫本日帳本", "would_erase": "本日已有帳本，不得用無帳本的報告覆蓋",
           "would_regress": "本日已推進，不得改回未推進", "chain_broken": "與前一日帳本接不起來（輸入摘要不同）",
           "same_day_exists": "資料庫本日已有帳本，封存不得覆蓋", "newer_ledger": "資料庫已有更後面的帳本，封存不得覆蓋", "too_recent": "近期帳本不瘦身"}


class LedgerError(RuntimeError):
    pass


class LedgerGuardMissing(LedgerError):
    """資料庫沒有併發保護函式。"""


class LedgerConflict(LedgerError):
    def __init__(self, reason, day):
        super().__init__(f"{day} 未寫入：{REASONS.get(reason, reason)}")
        self.reason, self.day = reason, day


def _call(sb, name, params):
    try:
        return sb.rpc(name, params).execute().data
    except Exception as e:  # noqa: BLE001
        if getattr(e, "code", None) in ("PGRST202", "42883") or "Could not find the function" in str(e):
            raise LedgerGuardMissing(f"資料庫尚未安裝帳本併發保護（{MIGRATION}），為避免互相覆寫，本次不寫入") from e
        raise


def base(sb, day):
    """推進前的基準；也用來確認資料庫已安裝保護。必須在讀取帳本之前呼叫。"""
    r = _call(sb, "paper_ledger_base", {"p_day": day})
    if not isinstance(r, dict) or r.get("api") != API:
        raise LedgerGuardMissing(f"資料庫帳本保護版本不符，需 api={API}（{MIGRATION}）")
    return r


def has_ledger(report):
    s = report.get("前瞻") or {}
    return bool(s.get("帳")) or s.get("狀態") == F.ADVANCED


def _put(sb, report, run_id, mode, b):
    if getattr(sb, "read_only", False) or report.get("預覽"):
        raise RuntimeError("預覽不寫入")
    day = report["日期"]
    r = _call(sb, "paper_ledger_put", {"p_day": day, "p_report": report, "p_run_id": str(run_id), "p_mode": mode,
                                       "p_same_rev": b.get("same_rev"), "p_prior_day": b.get("prior_day"), "p_prior_rev": b.get("prior_rev")})
    if not isinstance(r, dict) or r.get("status") not in ("saved", "unchanged", "conflict"):
        raise LedgerError("資料庫沒有回傳寫入結果")
    if r["status"] == "conflict":
        raise LedgerConflict(r.get("reason"), day)
    return r


def put(sb, report, run_id="", basis=None):
    """寫入一份每日報告。含帳本的報告必須帶「計算之前」取得的基準，否則保護沒有意義。"""
    if basis is None:
        if has_ledger(report):
            raise ValueError("含帳本的報告必須帶推進前取得的基準（paper_ledger.base）")
        basis = base(sb, report["日期"])
    return _put(sb, report, run_id, "save", basis)


# ---------------------------------------------------------------- 還原
def restore_row(sb, store, path, run_id="restore"):
    """單日還原：驗證封存後交資料庫判定；已有帳本或更後面已有帳本一律拒絕。"""
    return _put(sb, F.restore(store, path), run_id, "restore", {})


def restore_chain(sb, store, head=None, run_id="restore"):
    """資料庫遺失後，由私有封存還原整條帳本（由舊到新）。中斷可重跑。

    最後一日若有多個不同輸入的版本，無法判斷哪個是最終版，必須用 head 指定；
    更早的日子則以「後面帳本記載的輸入摘要」決定版本，找不到就整批拒絕，不補假列。
    """
    found = {}
    for path, at in store.list("paper_daily"):
        m = re.fullmatch(r"paper_daily/(\d{4}-\d{2}-\d{2})/[0-9a-f]{64}\.json\.gz", path)
        if m:
            found.setdefault(m[1], []).append((at or "", path, F.restore(store, path)))
    if not found:
        raise LedgerError("私有封存沒有任何每日報告")
    adv = {d: [x for x in xs if x[2].get("前瞻", {}).get("狀態") == F.ADVANCED] for d, xs in found.items()}
    heads = sorted(d for d, xs in adv.items() if xs)
    pick = {}
    if heads:
        last = heads[-1]
        xs = [x for x in adv[last] if head in (None, x[1])]
        if not xs or len({x[2]["前瞻"]["輸入摘要"] for x in xs}) != 1:
            raise LedgerError(f"{last} 有多個不同版本或指定版本不存在，請用 head 指定封存路徑：" + "、".join(x[1] for x in adv[last]))
        pick[last] = max(xs)[1:]
        for rec in pick[last][1]["前瞻"]["帳"]["base"]["days"]:
            if rec["status"] == F.ADVANCED and rec["date"] != last:
                ok = [x for x in adv.get(rec["date"], []) if x[2]["前瞻"]["輸入摘要"] == rec["digest"]]
                if not ok:
                    raise LedgerError(f"缺 {rec['date']} 與後續帳本相符的封存，不還原")
                pick[rec["date"]] = max(ok)[1:]
    for d, xs in found.items():
        if not adv[d]:                                       # 沒推進的日子（只有檢討）：取最後一版
            pick[d] = max(xs)[1:]
    have = {r["summary"][len(PREFIX):]: r["report"] for r in _all_rows(sb)}
    newest = max((d for d, r in have.items() if has_ledger(r)), default=None)
    if newest and (not heads or newest > heads[-1]):
        raise LedgerConflict("newer_ledger", newest)
    done = []
    for d in sorted(pick):
        path, rep = pick[d]
        old = (have.get(d) or {}).get("前瞻") or {}
        if old.get("帳封存") and old.get("輸入摘要") == rep["前瞻"].get("輸入摘要"):
            continue                                         # 已瘦身的同一版本
        if restore_row(sb, store, path, run_id)["status"] == "saved":
            done.append(d)
    return {"restored": done, "head": heads[-1] if heads else None}


def _all_rows(sb, size=50):
    out = []
    while True:
        rows = sb.table(TABLE).select("summary,report,ledger_rev").like("summary", PREFIX + "%").order("summary").range(len(out), len(out) + size - 1).execute().data or []
        out += rows
        if len(rows) < size:
            return out


# ---------------------------------------------------------------- 長期保存與容量
def archive_missing(sb, store):
    """把資料庫裡還沒封存的每日報告全部封存並回讀校驗（以資料庫實際內容為準；先前失敗的日子一併補上）。回傳新封存的路徑。"""
    store.ensure_bucket()
    have, out = {p for p, _ in store.list("paper_daily")}, []
    for r in _all_rows(sb):
        if not (r["report"].get("前瞻") or {}).get("帳封存") and F.archive_path(r["report"]) not in have:
            out.append(F.archive(store, r["report"])["path"])
    return out


def slim(sb, store, keep=KEEP_FULL):
    """較舊的列：先封存並回讀一致，再把累積帳本換成封存位置（輸入與當日明細保留）。"""
    rows = [r for r in _all_rows(sb) if (r["report"].get("前瞻") or {}).get("狀態") == F.ADVANCED]
    done = []
    for r in rows[:max(0, len(rows) - max(keep, KEEP_FULL))]:
        if not r["report"]["前瞻"].get("帳"):
            continue
        day = r["report"]["日期"]
        a = F.archive(store, r["report"])
        if F.restore(store, a["path"]) != r["report"]:
            raise LedgerError(f"{day} 封存回讀不一致，不瘦身")
        out = _call(sb, "paper_ledger_slim", {"p_day": day, "p_rev": r["ledger_rev"], "p_archive": a})
        if out.get("status") != "saved":
            raise LedgerConflict(out.get("reason"), day)
        done.append(day)
    return {"slimmed": done, "kept_full": len(rows) - len(rows[:max(0, len(rows) - max(keep, KEEP_FULL))])}


def main(argv):
    """status ｜ restore 封存路徑 ｜ restore-chain [最後一日封存路徑] ｜ slim。會寫入的指令需 LEDGER_WRITE=1。日誌只印日期與數量。"""
    if not argv or argv[0] not in ("status", "restore", "restore-chain", "slim") or (argv[0] == "restore") != (len(argv) == 2 and argv[0] == "restore"):
        print("用法：paper_ledger.py status ｜ restore 封存路徑 ｜ restore-chain [最後一日封存路徑] ｜ slim")
        return 2
    if argv[0] != "status" and os.environ.get("LEDGER_WRITE", "").strip() != "1":
        print("需 LEDGER_WRITE=1 才會寫入")
        return 2
    try:
        import db_archive
        import db_maintenance
        from supabase import create_client
        sb = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
        base(sb, "2000-01-01")
        if argv[0] == "status":
            rows = _all_rows(sb)
            led = [r for r in rows if has_ledger(r["report"])]
            b = (db_maintenance.size_report(sb) or {}).get("db_bytes")
            print(f"保護已安裝｜每日報告 {len(rows)} 列｜帳本 {len(led)} 列｜最後 {led[-1]['summary'][len(PREFIX):] if led else '無'}｜"
                  f"已瘦身 {sum(bool(r['report']['前瞻'].get('帳封存')) for r in led)}｜最大列 {max((len(json.dumps(r['report'], ensure_ascii=False).encode()) for r in rows), default=0)} bytes｜資料庫 {db_maintenance.fmt_mb(b) if b else '未知'}")
            return 0
        store = db_archive.storage_from_env()
        print(restore_row(sb, store, argv[1])["status"] if argv[0] == "restore" else restore_chain(sb, store, *argv[1:2]) if argv[0] == "restore-chain" else slim(sb, store))
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"帳本操作失敗：{type(e).__name__}" + (f" {e}" if isinstance(e, LedgerError) else ""))
        return 1


if __name__ == "__main__":
    import sys
    raise SystemExit(main(sys.argv[1:]))
