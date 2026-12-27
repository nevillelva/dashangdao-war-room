#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三帳帳本的資料庫端併發保護、還原、瘦身（全部合成資料）。直接執行：python3 test_r76_paper_ledger.py

同一組情境跑兩次：記憶體假庫（任何環境）與真正的 PostgreSQL（本機已安裝才跑；沒有就明說略過）。
R76_STACK=1 時改用本機 Supabase 站：supabase-py → PostgREST → PostgreSQL 17，封存用真正的 storage-api（scripts/r76_isolated/stack.py）。
真正的併發由兩條獨立資料庫連線驗證，假庫不算數。
"""
import copy
import itertools
import json
import os
import subprocess
import sys
import time
import types
from concurrent.futures import ThreadPoolExecutor

import paper_accounts as A
import paper_daily as P
import paper_forward as F
import paper_ledger as L
import test_paper_daily as T
import test_paper_forward as TF

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "scripts", "r76_isolated"))
import fake_storage_server  # noqa: E402
import local_pg  # noqa: E402
from bt_cache_store import SupabaseStorage  # noqa: E402

D, inp = TF.D, TF.inp
DbError = (local_pg.PgError,)
DAYS = [D[0]]
while len(DAYS) < 14:
    DAYS.append(F.next_trading_day(DAYS[-1], F.tw_calendar.CLOSED))


def raises(fn, what=RuntimeError):
    try:
        fn()
    except what as e:
        return e
    raise AssertionError("應該拒絕")


def compute(db, day, **k):
    """每日執行的前半段：先取基準，再組前瞻段（還沒寫入）。"""
    k.setdefault("today", day)
    k.setdefault("closed", F.tw_calendar.CLOSED)
    base = L.base(db, day)
    return base, {"日期": day, "前瞻": F.section(db, day, k.pop("data", inp(day)), **k)}


def step(db, day, **k):
    base, rep = compute(db, day, **k)
    P.save(db, rep, "run", base=base)
    return rep


STACK, SEQ = None, itertools.count(1)


def storage():
    if STACK:
        name = f"r76-test-{next(SEQ)}"
        STACK.drop_bucket(name)
        return SupabaseStorage(STACK.url, STACK.key, name), types.SimpleNamespace(shutdown=lambda: STACK.drop_bucket(name))
    s = fake_storage_server.start()
    return SupabaseStorage(s.url, s.key, "db-archive"), s


# ---------------------------------------------------------------- 兩種資料庫都要成立
def case_lost_response_rerun_is_one_row(db):
    base, rep = compute(db, D[0], activation=D[0])
    assert L.put(db, rep, "r1", base)["status"] == "saved"            # 已寫成功，但呼叫端沒收到回應
    out = L.put(db, rep, "r1", base)                                   # 以同一基準重送
    assert out["status"] == "unchanged"
    again = step(db, D[0])                                              # 整個流程重跑
    assert again == rep and len(db.table(P.TABLE).select("id").like("summary", "paper_daily:%").execute().data) == 1
    assert len(again["前瞻"]["帳"]["base"]["days"]) == 1


def case_same_day_second_writer_is_refused(db):
    step(db, D[0], activation=D[0])
    a, b = compute(db, D[1]), compute(db, D[1], data=inp(D[1], 101.0))
    P.save(db, a[1], base=a[0])
    e = raises(lambda: P.save(db, b[1], base=b[0]), L.LedgerConflict)
    assert e.reason == "same_day_changed" and P.load_report(db, D[1]) == a[1]


def case_prior_rewritten_meanwhile_is_refused(db):
    step(db, D[0], activation=D[0])
    ahead = compute(db, D[1])
    step(db, D[0], data=inp(D[0], 102.0))                              # 前一日在推進途中被更正
    assert raises(lambda: P.save(db, ahead[1], base=ahead[0]), L.LedgerConflict).reason == "prior_changed"
    assert P.load_report(db, D[1]) is None
    assert step(db, D[1])["前瞻"]["狀態"] == F.ADVANCED                  # 重跑（重新取基準）即可續行


def case_rewrite_of_depended_day_is_refused_by_database(db):
    step(db, D[0], activation=D[0])
    old = compute(db, D[0], data=inp(D[0], 103.0))                      # 計算時後面還沒有列
    step(db, D[1])
    assert raises(lambda: P.save(db, old[1], base=old[0]), L.LedgerConflict).reason == "later_advanced"


def case_books_cannot_be_erased_or_regressed(db):
    step(db, D[0], activation=D[0])
    base = L.base(db, D[0])
    assert raises(lambda: P.save(db, {"日期": D[0], "前瞻": {"狀態": "拒絕推進"}}, base=base), L.LedgerConflict).reason == "would_erase"
    bad = copy.deepcopy(P.load_report(db, D[0])); bad["前瞻"]["狀態"] = "資料未到齊，未推進"
    assert raises(lambda: P.save(db, bad, base=base), L.LedgerConflict).reason == "would_regress"
    part = inp(D[0]); part["bars"] = {}
    raises(lambda: F.section(db, D[0], part, today=D[0]), A.ReplayNeeded)   # 程式端同樣先擋：壞輸入不得抹掉已推進結果


def case_restored_old_archive_never_overwrites(db):
    st, srv = storage()
    step(db, D[0], activation=D[0])
    v1 = F.archive(st, P.load_report(db, D[0]))["path"]
    assert L.restore_row(db, st, v1)["status"] == "unchanged"
    step(db, D[0], data=inp(D[0], 104.0))
    now = P.load_report(db, D[0])
    assert raises(lambda: L.restore_row(db, st, v1), L.LedgerConflict).reason == "same_day_exists"      # 同日較舊版本
    step(db, D[1])
    assert raises(lambda: L.restore_row(db, st, v1), L.LedgerConflict).reason == "same_day_exists"
    assert P.load_report(db, D[0]) == now
    srv.shutdown()


def case_restore_chain_then_advance(db):
    st, srv = storage()
    step(db, D[0], activation=D[0]); F.archive(st, P.load_report(db, D[0]))
    step(db, D[0], data=inp(D[0], 104.0)); F.archive(st, P.load_report(db, D[0]))       # 同日兩個版本：後續帳本只接第二個
    step(db, D[1]); F.archive(st, P.load_report(db, D[1]))
    want = [P.load_report(db, d) for d in D[:2]]
    wipe(db)
    assert L.restore_chain(db, st)["restored"] == D[:2]
    assert [P.load_report(db, d) for d in D[:2]] == want
    assert L.restore_chain(db, st)["restored"] == []                    # 可重跑
    assert step(db, D[2])["前瞻"]["帳"]["base"]["state"]["last"] == D[2]
    assert raises(lambda: L.restore_chain(db, st), L.LedgerConflict)     # 帳本已較新：拒絕，不動資料
    srv.shutdown()


def case_restore_out_of_order_and_broken_chain(db):
    st, srv = storage()
    step(db, D[0], activation=D[0]); a0 = F.archive(st, P.load_report(db, D[0]))["path"]
    step(db, D[1]); a1 = F.archive(st, P.load_report(db, D[1]))["path"]
    wipe(db)
    assert L.restore_row(db, st, a1)["status"] == "saved"
    assert raises(lambda: L.restore_row(db, st, a0), L.LedgerConflict).reason == "newer_ledger"
    wipe(db)
    step(db, D[0], activation=D[0], data=inp(D[0], 90.0))                # 另一條帳：與封存的次日接不起來
    assert raises(lambda: L.restore_row(db, st, a1), L.LedgerConflict).reason == "chain_broken"
    srv.shutdown()


def case_ambiguous_head_needs_a_choice(db):
    st, srv = storage()
    step(db, D[0], activation=D[0]); a = F.archive(st, P.load_report(db, D[0]))["path"]
    step(db, D[0], data=inp(D[0], 104.0)); F.archive(st, P.load_report(db, D[0]))
    wipe(db)
    assert "版本" in str(raises(lambda: L.restore_chain(db, st)))
    assert L.restore_chain(db, st, head=a)["restored"] == [D[0]]
    srv.shutdown()


def case_slim_old_rows_after_verified_archive(db):
    st, srv = storage()
    for i, d in enumerate(DAYS):
        step(db, d, **({"activation": d} if not i else {}))
    full = P.load_report(db, DAYS[0])
    out = L.slim(db, st)
    assert out["slimmed"] == DAYS[:len(DAYS) - L.KEEP_FULL]
    thin = P.load_report(db, DAYS[0])["前瞻"]
    assert "帳" not in thin and thin["輸入"] == full["前瞻"]["輸入"] and thin["狀態"] == F.ADVANCED
    assert F.restore(st, thin["帳封存"]["path"]) == full
    assert L.slim(db, st)["slimmed"] == []
    nxt = F.next_trading_day(DAYS[-1], F.tw_calendar.CLOSED)
    assert len(step(db, nxt)["前瞻"]["帳"]["base"]["days"]) == len(DAYS) + 1     # 累積紀錄不受影響
    assert F.section(db, DAYS[0], None, today=DAYS[0]) == thin                    # 舊日重跑不會被當成沒推進過
    srv.shutdown()


def case_failed_archives_are_caught_up_and_reads_stay_bounded(db):
    st, srv = storage()
    st.ensure_bucket()
    many = [DAYS[0]]
    while len(many) < 45:
        many.append(F.next_trading_day(many[-1], F.tw_calendar.CLOSED))
    for i, d in enumerate(many):
        step(db, d, **({"activation": d} if not i else {}))
    assert len(L.archive_missing(db, st)) == 45 and L.archive_missing(db, st) == []       # 累積 45 天沒封存：一次補齊
    assert L.slim(db, st)["slimmed"] == many[:35] and L.slim(db, st) == {"slimmed": [], "kept_full": 10}
    assert len(list(L._newest(db, L._slimmed))) == 40                                      # 第二頁已全部處理，不再讀更舊的
    srv.shutdown()


def case_first_day_never_advanced_can_be_reactivated(db):
    step(db, D[0], activation=D[0], data=None)
    raises(lambda: F.section(db, D[1], inp(D[1]), today=D[1]), A.ReplayNeeded)
    r = step(db, D[1], activation=D[1])["前瞻"]                           # 首日從未成功：以實際成功日為準
    assert r["起算日"] == D[1] and r["首個成功推進日"] == D[1]
    raises(lambda: F.section(db, D[2], inp(D[2]), activation=D[2], today=D[2]), A.ReplayNeeded)


def wipe(db):
    if isinstance(db, T.DB):
        db.src[P.TABLE] = []
    else:
        db.c.sql(f"set session_replication_role=replica; delete from public.{P.TABLE}")       # 模擬資料庫遺失（超級使用者繞過觸發器）


CASES = [f for n, f in sorted(globals().items()) if n.startswith("case_")]


def test_cases_on_fake_database():
    for f in CASES:
        f(T.DB({}))


# ---------------------------------------------------------------- 只有真資料庫才算數
def pg_two_connections_same_day_only_one_wins(c):
    db = c.client()
    step(db, D[0], activation=D[0])
    jobs = [compute(db, D[1], data=inp(D[1], 100.0 + i)) for i in range(6)]

    def go(j):
        try:
            return L.put(c.client(), j[1], "race", j[0])["status"]
        except L.LedgerConflict as e:
            return e.reason
    with ThreadPoolExecutor(6) as ex:
        got = sorted(ex.map(go, jobs))
    assert got == ["same_day_changed"] * 5 + ["saved"], got


def pg_blocked_connection_sees_the_committed_winner(c):
    """連線一已寫入但未提交；連線二必須等待，提交後得到明確拒絕（不是覆蓋、也不是逾時）。"""
    db = c.client()
    base, rep = compute(db, D[0], activation=D[0])
    other = compute(db, D[0], activation=D[0], data=inp(D[0], 107.0))
    p = subprocess.Popen(c.argv(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    call = (f"select public.paper_ledger_put(p_day => '{D[0]}', p_report => {local_pg.lit(rep)}, p_run_id => 'one', p_mode => 'save');")
    p.stdin.write(f"begin; set local role service_role; {call} select 'held'; select pg_sleep(1.5); commit;\n"); p.stdin.close()
    while p.stdout.readline().strip() != "held":
        pass
    t = time.monotonic()
    e = raises(lambda: L.put(db, other[1], "two", other[0]), L.LedgerConflict)
    assert e.reason == "same_day_changed" and time.monotonic() - t > .8 and p.wait() == 0
    assert P.load_report(db, D[0]) == rep


def pg_direct_writes_are_refused(c):
    db = c.client()
    step(db, D[0], activation=D[0])
    t = db.table(P.TABLE)
    for q in (lambda: t.insert({"summary": P.PREFIX + D[1], "report": {}}), lambda: db.table(P.TABLE).update({"report": {}}).eq("summary", P.PREFIX + D[0]),
              lambda: db.table(P.TABLE).delete().eq("summary", P.PREFIX + D[0]), lambda: db.table(P.TABLE).update({"summary": "x"}).eq("summary", P.PREFIX + D[0])):
        assert raises(lambda: q().execute(), DbError).code == "42501"
    for _ in range(2):
        db.table(P.TABLE).insert({"summary": "runlog:x", "report": {}}).execute()                 # 其他種類照舊可重複
    db.table(P.TABLE).insert({"summary": "paper_action:1111:2026-12-21", "report": {"factor": .9}}).execute()
    assert db.table(P.TABLE).select("created_at").like("summary", "paper_action:%").execute().data[0]["created_at"].startswith("2126")
    db.table(P.TABLE).insert({"summary": "private_code:x", "report": {}}).execute()
    assert raises(lambda: db.table(P.TABLE).insert({"summary": "private_code:x", "report": {}}).execute(), DbError).code == "23505"
    for role in ("anon", "authenticated"):
        assert raises(lambda: L.base(c.client(role), D[0]), DbError).code == "42501"


def pg_migration_is_repeatable_and_reversible(c):
    db = c.client()
    step(db, D[0], activation=D[0])
    before = c.sql(f"select md5(string_agg(id||summary||report::text||created_at, '|' order by id)) from public.{P.TABLE}")
    c.file(local_pg.MIGRATION)
    c.file(local_pg.ROLLBACK)
    assert c.sql(f"select md5(string_agg(id||summary||report::text||created_at, '|' order by id)) from public.{P.TABLE}") == before
    base, rep = {"same_rev": None}, P.load_report(db, D[0])
    raises(lambda: L.put(db, rep, "x", base), L.LedgerGuardMissing)                                   # 回復後新程式拒絕寫入
    c.file(local_pg.MIGRATION)
    assert step(db, D[1])["前瞻"]["狀態"] == F.ADVANCED                                                # 既有列補上版次後可續跑


def run_real(c, label):
    for f in CASES + [f for n, f in sorted(globals().items()) if n.startswith("pg_")]:
        wipe(c.client())
        f(c.client() if f in CASES else c)
        print(" ", label, f.__name__, "OK")


def test_everything_on_real_postgres():
    global STACK, DbError
    if os.environ.get("R76_STACK") == "1":
        import stack
        from postgrest.exceptions import APIError
        DbError += (APIError,)
        STACK = stack.Stack()
        try:
            run_real(STACK, "Supabase 本機站")
        finally:
            STACK = None
        return
    if not local_pg.bindir():
        print("略過：本機沒有 PostgreSQL 伺服器程式，併發保護未在此環境驗證")
        assert os.environ.get("R76_REQUIRE_PG") != "1", "要求真資料庫但找不到"
        return
    with local_pg.Cluster() as c:
        run_real(c, "PostgreSQL")


# ---------------------------------------------------------------- 資料庫還沒裝保護：拒絕寫入
def test_missing_guard_fails_closed():
    class Old(T.DB):
        def rpc(self, name, params):
            e = RuntimeError("Could not find the function public.paper_ledger_put in the schema cache")
            e.code = "PGRST202"
            raise e
    db = Old({})
    e = raises(lambda: P.save(db, {"日期": D[0], "x": 1}), L.LedgerGuardMissing)
    assert "supabase_migration_r76_paper_ledger_guard.sql" in str(e) and not db.writes


def test_preflight_lists_every_missing_condition_and_never_writes():
    import private_code
    db = T.DB({})
    st, srv = storage()
    st.ensure_bucket()
    got = {n: ok for n, ok, _ in L.preflight(db, st, D[0])}
    assert got == {"資料庫併發保護": True, "私有程式": False, "私有種子": False, "休市日曆": True, "當日法人": False, "當日行情": False, "除權息預告": False, "FinMind 憑證": False}, got
    pin = private_code.PIN
    private_code.PIN, row = private_code.pack({"paper_inputs.py": "X = 1\n"})
    try:
        pool = [f"T{i}" for i in range(10)]
        db = T.DB({P.TABLE: [{"id": 1, **row}], "bt_dataset": [{"set_name": "r62_backfill_control", "part": 0, "meta": {"symbols": pool}}],
                   "inst_holding": [{"date": D[0], "symbol": s} for s in pool[:9]], "twse_market_snapshot": [{"trade_date": D[0], "symbol": str(i), "close_price": 1.0} for i in range(700)],
                   "official_open_data": [{"dataset": "exdiv_upcoming", "symbol": "x", "data_date": "2099-01-01"}]})
        st.put(L.SEED_PATH, b"x")
        res = L.preflight(db, st, D[0], True)
        assert all(ok for _, ok, _ in res), res
        db.src["inst_holding"].pop()                                      # 8/10 檔：低於下限
        assert [n for n, ok, _ in L.preflight(db, st, D[0], True) if not ok] == ["當日法人"]
        assert not db.writes
    finally:
        private_code.PIN = pin
        srv.shutdown()


def test_ledger_report_needs_a_basis():
    db = T.DB({})
    _, rep = compute(db, D[0], activation=D[0])
    raises(lambda: P.save(db, rep), ValueError)
    assert not db.src.get(P.TABLE)


if __name__ == "__main__":
    fs = [f for n, f in sorted(globals().items()) if n.startswith("test_")]
    for f in fs:
        f()
        print(f.__name__, "OK")
    print(f"✅ {len(fs)} 組通過")
    sys.exit(0)
