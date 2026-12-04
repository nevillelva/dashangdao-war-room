-- =====================================================================================
-- PR-1 決策快照 decision_snapshot —— migration 草案（DRAFT，尚未批准，請勿執行）
-- 2026-12-04｜對應程式：decision_snapshot.py（COLUMNS、validate_row）
-- 執行前必須：使用者明確批准 → 先在 Supabase branch 套用並驗證第 6 節的檢查 → 才可套用正式專案。
-- 設計原則：append-only（只新增、不可改、不可刪）；冪等鍵唯一；同訊號日只能有一筆 completed 決策。
-- 版本相容：schema_version 欄位＋payload.payload_schema；日後只允許「新增可為 NULL 的欄位」，不改既有欄位語意。
-- =====================================================================================

begin;

-- 1) 資料表 ----------------------------------------------------------------------------
create table public.decision_snapshot (
    decision_snapshot_id  uuid        primary key,                               -- 程式產生 uuid4
    schema_version        smallint    not null check (schema_version = 1),
    snapshot_kind         text        not null check (snapshot_kind in ('decision','correction','exit_eval','missed_run')),
    stage                 text        not null check (length(btrim(stage)) > 0),
    role                  text        null     check (role in ('primary','backup')),
    signal_date           date        not null,                                  -- decision：訊號日；exit_eval：觸及 K 棒日；missed_run：漏跑日
    run_date              date        null,
    evaluated_at          timestamptz not null,                                  -- 紀錄實際產生的時間（程式端，含時區）
    data_asof             date        null,
    commit_sha            text        null check (commit_sha ~ '^[0-9a-f]{40}$'),
    config_version        text        null check (config_version ~ '^cfg1:[0-9a-f]{64}$'),
    data_version          text        null check (data_version ~ '^dat1:[0-9a-f]{64}$'),
    run_id                text        null check (run_id ~ '^[0-9]{1,20}$'),
    run_attempt           integer     null check (run_attempt >= 1),
    version_unknown       text[]      not null default '{}'
                                      check (version_unknown <@ array['commit_sha','config_version','data_version','run_id']),
    outcome               text        not null,
    data_status           text        not null check (data_status in ('ok','insufficient','error','not_evaluated')),
    payload               jsonb       not null check (jsonb_typeof(payload) = 'object'),
    payload_hash          text        not null check (payload_hash ~ '^sha256:[0-9a-f]{64}$'),
    idempotency_key       text        not null check (idempotency_key ~ '^idk1:[0-9a-f]{64}$'),
    supersedes_id         uuid        null references public.decision_snapshot(decision_snapshot_id),
    correction_reason     text        null,
    subject               text        null,                                      -- exit_eval：system_portfolio.id
    expected_eval_date    date        null,
    delay_trading_days    integer     null check (delay_trading_days >= 0),
    delay_status          text        null check (delay_status in ('on_time','delayed','unknown')),
    created_at            timestamptz not null default now(),                    -- 伺服器寫入時間（與 evaluated_at 分開）

    constraint decision_snapshot_idempotency_key_uq unique (idempotency_key),

    -- run_id 未知時 run_attempt 也必須未知
    constraint ds_run_attempt_needs_run_id check (run_id is not null or run_attempt is null),

    -- version_unknown 必須與實際為 NULL 的版本欄位一致（不可填假值也不可漏標）
    constraint ds_version_unknown_consistent check (
        (commit_sha     is null) = ('commit_sha'     = any(version_unknown)) and
        (config_version is null) = ('config_version' = any(version_unknown)) and
        (data_version   is null) = ('data_version'   = any(version_unknown)) and
        (run_id         is null) = ('run_id'         = any(version_unknown))),

    -- 各種類的 outcome
    constraint ds_outcome_by_kind check (
        (snapshot_kind = 'decision'   and outcome in ('completed','already_complete','already_disabled','in_progress_skip',
                                                      'no_universe','data_incomplete','stale_data','disabled','access_failed','error')) or
        (snapshot_kind = 'correction' and outcome = 'correction') or
        (snapshot_kind = 'exit_eval'  and outcome = 'exit_evaluated') or
        (snapshot_kind = 'missed_run' and outcome = 'missed')),

    -- 修正欄位只屬於 correction，且必填、不可修正自己
    constraint ds_correction_fields check (
        (snapshot_kind = 'correction') = (supersedes_id is not null) and
        (snapshot_kind = 'correction') = (correction_reason is not null) and
        (correction_reason is null or length(btrim(correction_reason)) > 0) and
        (supersedes_id is null or supersedes_id <> decision_snapshot_id)),

    -- 延遲欄位只屬於 exit_eval；unknown ⇔ 天數為 NULL；on_time ⇔ 0
    constraint ds_exit_eval_fields check (
        (snapshot_kind = 'exit_eval') = (subject is not null) and
        (snapshot_kind = 'exit_eval') = (expected_eval_date is not null) and
        (snapshot_kind = 'exit_eval') = (delay_status is not null) and
        (snapshot_kind = 'exit_eval' or delay_trading_days is null) and
        (delay_status is null or (delay_status = 'unknown') = (delay_trading_days is null)) and
        (delay_status is distinct from 'on_time' or delay_trading_days = 0) and
        (delay_status is distinct from 'delayed' or delay_trading_days > 0))
);

comment on table public.decision_snapshot is
  'PR-1 決策快照：append-only 稽核證據。禁止 UPDATE/DELETE/TRUNCATE（觸發器強制）。不列入 db_maintenance 保留期限刪除。';

-- 2) 索引 ------------------------------------------------------------------------------
-- 同一 stage＋訊號日只能有一筆 completed 決策（重跑只能是 already_complete 等，不會產生重複決策）
create unique index decision_snapshot_one_completed_uq
    on public.decision_snapshot (stage, signal_date)
    where snapshot_kind = 'decision' and outcome = 'completed';
create index decision_snapshot_stage_signal_idx on public.decision_snapshot (stage, signal_date desc);
create index decision_snapshot_kind_signal_idx  on public.decision_snapshot (snapshot_kind, signal_date desc);
create index decision_snapshot_supersedes_idx   on public.decision_snapshot (supersedes_id) where supersedes_id is not null;
create index decision_snapshot_subject_idx      on public.decision_snapshot (subject) where snapshot_kind = 'exit_eval';
create index decision_snapshot_created_idx      on public.decision_snapshot (created_at desc);

-- 3) 不可變：任何 UPDATE / DELETE / TRUNCATE 一律拒絕（service_role 繞得過 RLS，但繞不過觸發器）
create or replace function public.decision_snapshot_forbid_mutation()
returns trigger language plpgsql as $$
begin
    raise exception 'decision_snapshot 為 append-only：禁止 %（修正請新增 correction 列）', tg_op
        using errcode = 'insufficient_privilege';
end $$;

create trigger decision_snapshot_no_update_delete
    before update or delete on public.decision_snapshot
    for each row execute function public.decision_snapshot_forbid_mutation();
create trigger decision_snapshot_no_truncate
    before truncate on public.decision_snapshot
    for each statement execute function public.decision_snapshot_forbid_mutation();

-- 4) 權限與 RLS：前端（anon / authenticated）完全不可讀寫；排程端用 service_role 只需 select + insert
alter table public.decision_snapshot enable row level security;
revoke all on public.decision_snapshot from anon, authenticated;
revoke update, delete, truncate on public.decision_snapshot from service_role;
grant select, insert on public.decision_snapshot to service_role;

-- 5) 便利檢視：每筆原始紀錄的最新有效版本（修正鏈最深的一筆；沒有修正則為自己）
--    依鏈深度判定，不依寫入時間（同一交易內 now() 相同，時間排序會不穩定）；同深度（對同一列做兩次修正）才比時間。
create view public.decision_snapshot_effective with (security_invoker = true) as
with recursive chain as (
    select s.decision_snapshot_id as root_id, 0 as chain_depth, s.* from public.decision_snapshot s where s.supersedes_id is null
    union all
    select c.root_id, c.chain_depth + 1, d.* from chain c join public.decision_snapshot d on d.supersedes_id = c.decision_snapshot_id
)
select distinct on (root_id) * from chain order by root_id, chain_depth desc, created_at desc, evaluated_at desc;
revoke all on public.decision_snapshot_effective from anon, authenticated;

commit;

-- 6) 套用後驗證（在 branch 上執行；預期結果寫在註解）-------------------------------------------
-- a) update decision_snapshot set outcome='x';             → ERROR append-only
-- b) delete from decision_snapshot;                        → ERROR append-only
-- c) truncate decision_snapshot;                           → ERROR append-only
-- d) 同 idempotency_key 經 PostgREST upsert(ignore_duplicates) 送兩次 → 第二次回傳空陣列、表內 1 列
-- e) 同 stage＋signal_date 第二筆 outcome='completed'      → ERROR 23505（decision_snapshot_one_completed_uq）
-- f) 以 anon key 查詢                                       → 0 列／permission denied
-- g) commit_sha 為 NULL 但 version_unknown 未列出           → ERROR ds_version_unknown_consistent
--
-- 回滾（僅限 branch，正式環境需另行批准）：
--   drop view if exists public.decision_snapshot_effective;
--   drop table if exists public.decision_snapshot;            -- 會連同觸發器一起刪除
--   drop function if exists public.decision_snapshot_forbid_mutation();
