-- R76 三帳帳本的資料庫端併發保護（候選；只在隔離 Postgres 驗證過，尚未套用正式庫）
--
-- 解決：原本 paper_daily.save() 是「先查有沒有列，再 insert／update」，兩個行程同時跑會互相覆蓋，
--       舊封存也可以直接蓋掉較新的帳本。改由資料庫在同一交易內鎖定、比版次、再寫入。
--   · 部分唯一索引：每個交易日只有一列（paper_daily:日期）；私有程式列也只有一列（private_code:雜湊）。
--     其他 summary（runlog、tg_shadow…）本來就允許重複，不受影響。
--   · ledger_rev：全域序號版次，每次改寫都換新值、永不重用（刪掉重建也不會撞號）。
--   · 觸發器：paper_daily 列只能經由本檔函式寫入；舊版程式直接 insert／update／delete 一律拒絕。
--   · 所有寫入先取同一把交易鎖，跨日期也排隊（避免一邊推進新日、一邊改寫它所依據的前一日）。
-- 可重複執行。回復：supabase_migration_r76_paper_ledger_guard_rollback.sql（不刪任何資料列）。
-- 若唯一索引因既有重複列而建立失敗，整個交易會回復；請先查重複列，不要自動刪除。

begin;

alter table public.ui_selftest_reports add column if not exists ledger_rev bigint;
create sequence if not exists public.paper_ledger_rev_seq;

create unique index if not exists ui_selftest_reports_paper_daily_uq
  on public.ui_selftest_reports (summary) where summary like 'paper\_daily:%';
create unique index if not exists ui_selftest_reports_private_code_uq
  on public.ui_selftest_reports (summary) where summary like 'private\_code:%';

-- 是否含帳本：有「帳」，或已推進（瘦身後「帳」移到封存，但仍是帳本列）
create or replace function public.paper_ledger_has(r jsonb) returns boolean
language sql immutable set search_path = '' as $$
  select coalesce(jsonb_typeof(r #> '{前瞻,帳}') = 'object' or r #>> '{前瞻,狀態}' = '已推進', false)
$$;
create or replace function public.paper_ledger_advanced(r jsonb) returns boolean
language sql immutable set search_path = '' as $$
  select coalesce(r #>> '{前瞻,狀態}' = '已推進', false)
$$;

create or replace function public.paper_ledger_guard() returns trigger
language plpgsql set search_path = '' as $$
begin
  if tg_op <> 'DELETE' and new.summary like 'paper\_action:%' then
    -- 人工查證的公司行動比率每天重算都要用到；清理程式只看 created_at，所以放到遠未來。
    new.created_at := '2126-01-01T00:00:00+00:00'::timestamptz;
  end if;
  if coalesce(current_setting('paper_ledger.write', true), '') <> 'on'
     and ((tg_op <> 'INSERT' and old.summary like 'paper\_daily:%')
          or (tg_op <> 'DELETE' and new.summary like 'paper\_daily:%')) then
    raise exception 'paper_daily 列只能經由 paper_ledger 函式寫入' using errcode = '42501';
  end if;
  if tg_op = 'DELETE' then return old; end if;
  return new;
end $$;
drop trigger if exists paper_ledger_guard on public.ui_selftest_reports;
create trigger paper_ledger_guard before insert or update or delete on public.ui_selftest_reports
  for each row execute function public.paper_ledger_guard();

-- 既有列（若有）補版次
do $$ begin
  perform set_config('paper_ledger.write', 'on', true);
  update public.ui_selftest_reports set ledger_rev = nextval('public.paper_ledger_rev_seq')
   where summary like 'paper\_daily:%' and ledger_rev is null;
  perform set_config('paper_ledger.write', '', true);
end $$;

-- 推進前讀取的基準：本日版次、前一帳本列的日期與版次。寫入時原樣帶回，任何一項變了就拒絕。
create or replace function public.paper_ledger_base(p_day text) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object('api', 1,
    'same_rev', (select ledger_rev from public.ui_selftest_reports where summary = 'paper_daily:' || p_day),
    'prior_day', p.day, 'prior_rev', p.ledger_rev)
  from (select 1) one left join lateral (
    select right(summary, 10) as day, ledger_rev from public.ui_selftest_reports
     where summary like 'paper\_daily:%' and summary < 'paper_daily:' || p_day and public.paper_ledger_has(report)
     order by summary desc limit 1) p on true
$$;

-- 唯一寫入點。p_mode='save'：比對版次後寫入；'restore'：只有在不會蓋掉帳本時才寫入。
-- 回傳 {status: saved|unchanged|conflict, rev, reason}；conflict 時不寫任何東西。
create or replace function public.paper_ledger_put(p_day text, p_report jsonb, p_run_id text, p_mode text,
    p_same_rev bigint default null, p_prior_day text default null, p_prior_rev bigint default null) returns jsonb
language plpgsql volatile set search_path = '' as $$
declare
  k text := 'paper_daily:' || p_day;
  cur public.ui_selftest_reports%rowtype;
  prior public.ui_selftest_reports%rowtype;
  old_has boolean; new_has boolean := public.paper_ledger_has(p_report); later boolean; r bigint;
begin
  if p_day !~ '^\d{4}-\d{2}-\d{2}$' or to_char(p_day::date, 'YYYY-MM-DD') <> p_day
     or p_report ->> '日期' is distinct from p_day or coalesce(p_report -> '預覽', 'false') not in ('false', 'null')
     or p_mode not in ('save', 'restore') or p_mode is null then
    raise exception 'paper_ledger_put 參數無效' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtext('paper_ledger'));
  select * into cur from public.ui_selftest_reports where summary = k for update;
  if found and cur.report = p_report then            -- 前次已寫成功但回應遺失、或同內容重跑
    return jsonb_build_object('status', 'unchanged', 'rev', cur.ledger_rev);
  end if;
  old_has := cur.id is not null and public.paper_ledger_has(cur.report);
  later := exists (select 1 from public.ui_selftest_reports
                    where summary like 'paper\_daily:%' and summary > k
                      and case when p_mode = 'restore' then public.paper_ledger_has(report) else public.paper_ledger_advanced(report) end);
  if p_mode = 'restore' then
    if old_has or (cur.id is not null and not new_has) then
      return jsonb_build_object('status', 'conflict', 'reason', 'same_day_exists', 'rev', cur.ledger_rev);
    elsif later then
      return jsonb_build_object('status', 'conflict', 'reason', 'newer_ledger');
    end if;
  elsif cur.ledger_rev is distinct from p_same_rev then
    return jsonb_build_object('status', 'conflict', 'reason', 'same_day_changed', 'rev', cur.ledger_rev);
  end if;
  if cur.id is null or cur.report -> '前瞻' is distinct from p_report -> '前瞻' then
    if old_has and not new_has then
      return jsonb_build_object('status', 'conflict', 'reason', 'would_erase', 'rev', cur.ledger_rev);
    elsif cur.id is not null and public.paper_ledger_advanced(cur.report) and not public.paper_ledger_advanced(p_report) then
      return jsonb_build_object('status', 'conflict', 'reason', 'would_regress', 'rev', cur.ledger_rev);
    elsif later and (old_has or new_has) then
      return jsonb_build_object('status', 'conflict', 'reason', 'later_advanced');
    end if;
    if new_has then
      select * into prior from public.ui_selftest_reports
       where summary like 'paper\_daily:%' and summary < k and public.paper_ledger_has(report) order by summary desc limit 1;
      if p_mode = 'save' and (prior.ledger_rev is distinct from p_prior_rev
                              or (prior.id is not null and right(prior.summary, 10) is distinct from p_prior_day)) then
        return jsonb_build_object('status', 'conflict', 'reason', 'prior_changed');
      end if;
      -- 新帳本必須接在前一列之後：累積紀錄裡要有前一日，且當日輸入摘要相同
      if prior.id is not null and public.paper_ledger_advanced(prior.report) and public.paper_ledger_advanced(p_report)
         and not exists (select 1 from jsonb_array_elements(p_report #> '{前瞻,帳,base,days}') d
                          where d ->> 'date' = right(prior.summary, 10) and d ->> 'digest' = prior.report #>> '{前瞻,輸入摘要}') then
        return jsonb_build_object('status', 'conflict', 'reason', 'chain_broken');
      end if;
    end if;
  end if;
  r := nextval('public.paper_ledger_rev_seq');
  perform set_config('paper_ledger.write', 'on', true);
  if cur.id is null then
    insert into public.ui_selftest_reports (run_id, summary, report, created_at, ledger_rev)
    values (p_run_id, k, p_report, '2126-01-01T00:00:00+00:00', r);
  else
    update public.ui_selftest_reports set run_id = p_run_id, report = p_report, created_at = '2126-01-01T00:00:00+00:00', ledger_rev = r
     where id = cur.id;
  end if;
  perform set_config('paper_ledger.write', '', true);
  return jsonb_build_object('status', 'saved', 'rev', r);
end $$;

-- 瘦身：累積帳本每天都整份帶著走，列大小隨日數成長。較舊的列在封存回讀一致後，把「帳」換成封存位置。
-- 只動「之後至少還有 10 個已推進日」的列；版次不符就拒絕。輸入與當日明細保留（重算歷史需要）。
create or replace function public.paper_ledger_slim(p_day text, p_rev bigint, p_archive jsonb) returns jsonb
language plpgsql volatile set search_path = '' as $$
declare k text := 'paper_daily:' || p_day; cur public.ui_selftest_reports%rowtype; r bigint;
begin
  if coalesce(p_archive ->> 'path', '') !~ ('^paper_daily/' || p_day || '/[0-9a-f]{64}\.json\.gz$') then
    raise exception 'paper_ledger_slim 參數無效' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtext('paper_ledger'));
  select * into cur from public.ui_selftest_reports where summary = k for update;
  if not found or cur.ledger_rev is distinct from p_rev or not public.paper_ledger_advanced(cur.report)
     or cur.report #> '{前瞻,帳}' is null then
    return jsonb_build_object('status', 'conflict', 'reason', 'same_day_changed');
  elsif (select count(*) from public.ui_selftest_reports
          where summary like 'paper\_daily:%' and summary > k and public.paper_ledger_advanced(report)) < 10 then
    return jsonb_build_object('status', 'conflict', 'reason', 'too_recent');
  end if;
  r := nextval('public.paper_ledger_rev_seq');
  perform set_config('paper_ledger.write', 'on', true);
  update public.ui_selftest_reports
     set report = jsonb_set(report #- '{前瞻,帳}', '{前瞻,帳封存}', p_archive), ledger_rev = r where id = cur.id;
  perform set_config('paper_ledger.write', '', true);
  return jsonb_build_object('status', 'saved', 'rev', r);
end $$;

-- 只有後端金鑰可以呼叫（Supabase 預設會授權給 anon／authenticated，這裡明確收回）
do $$
declare f text;
begin
  foreach f in array array['paper_ledger_has(jsonb)', 'paper_ledger_advanced(jsonb)', 'paper_ledger_guard()', 'paper_ledger_base(text)',
      'paper_ledger_put(text,jsonb,text,text,bigint,text,bigint)', 'paper_ledger_slim(text,bigint,jsonb)'] loop
    execute 'revoke all on function public.' || f || ' from public, anon, authenticated';
    execute 'grant execute on function public.' || f || ' to service_role';
  end loop;
end $$;
revoke all on sequence public.paper_ledger_rev_seq from public, anon, authenticated;
grant usage on sequence public.paper_ledger_rev_seq to service_role;

commit;
notify pgrst, 'reload schema';
