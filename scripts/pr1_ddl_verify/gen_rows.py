#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PR-1 建表草案驗證：用 decision_snapshot.py 本身產生測試列，輸出成 psql 可執行的檢查腳本。

- 程式產生的合格列 → 資料庫必須全部接受（程式與資料表規格一致）。
- 程式判為不合格的列 → 資料庫也必須拒絕，且拒絕的錯誤碼／約束名稱符合預期。
- 另驗證：冪等（ON CONFLICT DO NOTHING）、同訊號日第二筆 completed 被擋、UPDATE/DELETE/TRUNCATE 被擋、
  角色權限、修正鏈檢視表。
每項通過印 NOTICE「PASS 名稱」；不符印「CHECK_FAIL」並中止（psql -v ON_ERROR_STOP=1）。
只用合成資料（無股票代號、無價格），可在公開 Actions 日誌執行。
用法：python scripts/pr1_ddl_verify/gen_rows.py > /tmp/verify.sql
"""
import copy
import json
import os
import secrets
import sys
import uuid

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
import decision_snapshot as ds   # noqa: E402

COLS = [c for c in ds.COLUMNS]          # 不含 created_at（交給資料庫預設值）
OUT = []
N_CHECKS = [0]


def emit(s):
    OUT.append(s)


def jlit(row):
    j = json.dumps(row, ensure_ascii=False)
    assert "$j$" not in j
    return f"$j${j}$j$::jsonb"


def insert_sql(row):
    cols = ", ".join(COLS)
    return (f"insert into public.decision_snapshot ({cols}) select {cols} "
            f"from jsonb_populate_record(null::public.decision_snapshot, {jlit(row)}) "
            f"on conflict (idempotency_key) do nothing")


def expect_rows(name, row, n):
    N_CHECKS[0] += 1
    emit(f"""do $$ declare n int; begin
  {insert_sql(row)};
  get diagnostics n = row_count;
  if n <> {n} then raise exception 'CHECK_FAIL {name}: row_count=% 預期 {n}', n; end if;
  raise notice 'PASS {name}';
end $$;""")


def expect_error(name, stmt, state, constraint=None):
    N_CHECKS[0] += 1
    cn_cond = f" or coalesce(cn, '') <> '{constraint}'" if constraint else ""
    emit(f"""do $$ declare st text; cn text; begin
  {stmt};
  raise exception 'CHECK_FAIL {name}: 沒有被拒絕';
exception when others then
  get stacked diagnostics st = returned_sqlstate, cn = constraint_name;
  if st = 'P0001' then raise; end if;
  if st <> '{state}'{cn_cond} then raise exception 'CHECK_FAIL {name}: 得到 % / % 預期 {state} / {constraint or '-'}', st, cn; end if;
  raise notice 'PASS {name}';
end $$;""")


def expect_true(name, cond_sql):
    N_CHECKS[0] += 1
    emit(f"""do $$ begin
  if not ({cond_sql}) then raise exception 'CHECK_FAIL {name}'; end if;
  raise notice 'PASS {name}';
end $$;""")


def fresh(row, **changes):
    """複製一列並換新 id 與冪等鍵（避免 ON CONFLICT 先吞掉，才能測到 CHECK 約束）。"""
    r = copy.deepcopy(row)
    r.update(changes)
    r["decision_snapshot_id"] = str(uuid.uuid4())
    r["idempotency_key"] = "idk1:" + secrets.token_hex(32)
    r["payload_hash"] = ds.payload_hash(r["payload"]) if "payload_hash" not in changes else changes["payload_hash"]
    return r


def must_py_ok(name, row):
    e = ds.validate_row(row)
    if e:
        sys.exit(f"Python 端判為不合格（{name}）：{e}")


def must_py_bad(name, row):
    if not ds.validate_row(row):
        sys.exit(f"Python 端竟判為合格（{name}），與資料庫規格不一致")


ENV = {"GITHUB_SHA": "c" * 40, "GITHUB_RUN_ID": "101", "GITHUB_RUN_ATTEMPT": "1"}
META = {"source": "synthetic", "adjusted": True, "series": [["S1", "2026-01-02", "2026-12-03", 230, 1.0, 2.0]]}
V = ds.version_identity(env=ENV, cfg={"k": 1}, meta=META)
V2 = ds.version_identity(env=dict(ENV, GITHUB_RUN_ID="102"), cfg={"k": 1}, meta=META)
V3 = ds.version_identity(env=dict(ENV, GITHUB_RUN_ID="103"), cfg={"k": 1}, meta=META)
V0 = ds.version_identity(env={})
OKP = {"sections": {"regime": {"data_status": "ok"}}}
TD = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]

d1 = ds.build_decision("bt_nightly", "2026-12-03", "completed", OKP, V, role="primary", run_date="2026-12-03",
                       data_asof="2026-12-03", data_status="ok")
d2 = ds.build_decision("bt_nightly", "2026-12-03", "already_complete", OKP, V2, role="backup", run_date="2026-12-03",
                       data_status="ok")
dU = ds.build_decision("bt_nightly", "2026-12-02", "no_universe", {}, V0, data_status="not_evaluated")
dI = ds.build_decision("bt_nightly", "2026-12-01", "completed", {"sections": {"regime": {"data_status": "insufficient"}}},
                       V, data_status="insufficient")
c1 = ds.build_correction(d1, {"sections": {"regime": {"data_status": "ok"}}, "fix": 1}, "原因一", V)
c2 = ds.build_correction(c1, {"sections": {"regime": {"data_status": "ok"}}, "fix": 2}, "原因二", V)
e_on = ds.build_exit_eval("bt_nightly", 1, "2026-12-03", "2026-12-03", TD, {"reason": "stop_loss"}, V)
e_del = ds.build_exit_eval("bt_nightly", 2, "2026-12-02", "2026-12-04", TD, {"reason": "take_profit"}, V)
e_unk = ds.build_exit_eval("bt_nightly", 3, "2026-12-02", "2026-12-04", None, {"reason": "max_days"}, V)
m1 = ds.build_missed_run("bt_nightly", "2026-12-02", "2026-12-04", V)
GOOD = [("d1_completed", d1), ("d2_already_complete", d2), ("dU_versions_unknown", dU), ("dI_insufficient", dI),
        ("c1_correction", c1), ("c2_correction_of_correction", c2), ("e_on_time", e_on), ("e_delayed", e_del),
        ("e_unknown", e_unk), ("m1_missed_run", m1)]

emit("\\set ON_ERROR_STOP 1")
emit("set client_min_messages = notice;")

# 1) 程式產生的合格列 → 全部接受
for name, r in GOOD:
    must_py_ok(name, r)
    expect_rows(f"accept_{name}", r, 1)

# 2) 冪等：同一列重送 → 0 列；同鍵換新 id → 0 列
expect_rows("idempotent_same_row", d1, 0)
d1_dup = copy.deepcopy(d1)
d1_dup["decision_snapshot_id"] = str(uuid.uuid4())
expect_rows("idempotent_same_key_new_id", d1_dup, 0)

# 3) 同訊號日第二筆 completed（不同執行）→ 23505
d1b = ds.build_decision("bt_nightly", "2026-12-03", "completed", OKP, V3, role="backup", data_status="ok")
must_py_ok("d1b", d1b)
expect_error("second_completed_same_day", insert_sql(d1b), "23505", "decision_snapshot_one_completed_uq")

# 4) 程式判為不合格 → 資料庫也拒絕
NEG = [
    ("version_unknown_mismatch", fresh(d1, commit_sha=None), "23514", "ds_version_unknown_consistent"),
    ("correction_without_reason", fresh(c1, correction_reason=None), "23514", "ds_correction_fields"),
    ("on_time_with_delay_1", fresh(e_on, delay_trading_days=1), "23514", "ds_exit_eval_fields"),
    ("decision_with_supersedes", fresh(d2, supersedes_id=d1["decision_snapshot_id"]), "23514", "ds_correction_fields"),
    ("invalid_outcome", fresh(d2, outcome="weird"), "23514", "ds_outcome_by_kind"),
    ("run_attempt_without_run_id", fresh(dU, run_attempt=1), "23514", "ds_run_attempt_needs_run_id"),
    ("bad_commit_sha", fresh(d2, commit_sha="local"), "23514", None),
    ("bad_payload_hash", fresh(d2, payload_hash="sha256:xyz"), "23514", None),
    ("correction_to_missing_row", fresh(c1, supersedes_id=str(uuid.uuid4())), "23503", None),
]
for name, r, st, cn in NEG:
    if name != "correction_to_missing_row":        # 指向不存在的列：只有資料庫能判斷，Python 端無從得知
        must_py_bad(name, r)
    expect_error(f"reject_{name}", insert_sql(r), st, cn)

# 5) 不可變：即使是擁有者（postgres 超級使用者）也不能改、刪、清空
expect_error("owner_update_blocked", "update public.decision_snapshot set outcome = outcome", "42501")
expect_error("owner_delete_blocked", "delete from public.decision_snapshot", "42501")
expect_error("owner_truncate_blocked", "truncate public.decision_snapshot", "42501")

# 6) 修正鏈檢視表：d1 的最新有效版本 = c2
expect_true("effective_view_picks_deepest_correction",
            f"(select decision_snapshot_id::text from public.decision_snapshot_effective "
            f"where root_id = '{d1['decision_snapshot_id']}') = '{c2['decision_snapshot_id']}'")
expect_true("effective_view_one_row_per_root",
            "(select count(*) from public.decision_snapshot_effective) = "
            "(select count(*) from public.decision_snapshot where supersedes_id is null)")
expect_true("row_count_total", f"(select count(*) from public.decision_snapshot) = {len(GOOD)}")

# 7) 角色權限
emit("set role service_role;")
s_new = ds.build_decision("bt_nightly", "2026-12-04", "completed", OKP,
                          ds.version_identity(env=dict(ENV, GITHUB_RUN_ID="201"), cfg={"k": 1}, meta=META),
                          role="primary", data_status="ok")
must_py_ok("s_new", s_new)
expect_rows("service_role_can_insert", s_new, 1)
expect_true("service_role_can_select", "(select count(*) from public.decision_snapshot) >= 1")
expect_error("service_role_update_denied", "update public.decision_snapshot set outcome = outcome", "42501")
expect_error("service_role_delete_denied", "delete from public.decision_snapshot", "42501")
emit("reset role;")
for role in ("anon", "authenticated"):
    emit(f"set role {role};")
    expect_error(f"{role}_select_denied", "perform count(*) from public.decision_snapshot", "42501")
    expect_error(f"{role}_view_denied", "perform count(*) from public.decision_snapshot_effective", "42501")
    expect_error(f"{role}_insert_denied", insert_sql(fresh(d2, outcome="disabled")), "42501")
    emit("reset role;")

emit(f"do $$ begin raise notice 'SUMMARY 共 {N_CHECKS[0]} 項檢查'; end $$;")
print("\n".join(OUT))
print(f"-- 產生 {N_CHECKS[0]} 項檢查", file=sys.stderr)
