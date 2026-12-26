-- 隔離驗證庫：欄位、型別、預設值、主鍵／唯一鍵、RLS（全開、無政策）與授權，照正式庫 2026-12-26 唯讀查詢重建；無任何資料。
-- 本機純 PostgreSQL 沒有 Supabase 角色時才建立；真正的 Supabase 本機站直接沿用既有角色。
do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'anon') then create role anon nologin; end if;
  if not exists (select 1 from pg_roles where rolname = 'authenticated') then create role authenticated nologin; end if;
  if not exists (select 1 from pg_roles where rolname = 'service_role') then create role service_role nologin bypassrls; end if;
end $$;
grant usage on schema public to anon, authenticated, service_role;
alter default privileges in schema public grant all on tables to anon, authenticated, service_role;
alter default privileges in schema public grant all on functions to anon, authenticated, service_role;
alter default privileges in schema public grant all on sequences to anon, authenticated, service_role;

create table public.ui_selftest_reports (id bigserial primary key, created_at timestamptz not null default now(), run_id text, summary text, report jsonb);
create table public.system_portfolio (id bigserial primary key, symbol text not null, name text, entry_date text not null, entry_price real not null, shares double precision not null,
  capital real, def_line real, take_profit real, status text default 'holding', exit_date text, exit_price real, exit_reason text, realized_pnl real, realized_roi real,
  created_at timestamptz default now(), side text default 'long', select_reason text default '', add_count int default 0, reduce_count int default 0, trigger_source text default 'manual',
  peak_price double precision, trade_type text not null default 'swing', strategy_tag text);
create table public.system_config (config_key text primary key, config_value text not null, description text, updated_at timestamptz default now());
create table public.twse_market_snapshot (trade_date text not null, symbol text not null, f_buy numeric, t_buy numeric, d_buy numeric, margin_diff numeric, pe numeric, dividend_yield numeric,
  pb_ratio numeric, source text default 'twse_official', created_at timestamptz default now(), rev_yoy numeric, rev_mom numeric, revenue_ym text, close_price numeric, trading_value numeric,
  trading_volume numeric, margin_balance numeric, margin_limit numeric, short_balance numeric, short_diff numeric, primary key (trade_date, symbol));
create table public.factor_snapshot (id bigserial primary key, trade_date text not null, symbol text not null, f_ma_position numeric default 0, f_foreign_buy numeric default 0, f_volume_ratio numeric default 0,
  f_open_high_close_low numeric default 0, f_buffer_pct numeric default 0, f_landmine numeric default 0, f_ma_compression_breakout numeric default 0, f_institutional_resonance numeric default 0,
  f_institutional_persistence numeric default 0, f_revenue_momentum numeric default 0, total_score_default_weight numeric, created_at timestamptz default now(), unique (trade_date, symbol));
create table public.news_items (id bigserial primary key, url_hash text not null unique, source text not null, title text not null, url text not null, published_at timestamptz,
  symbols text[] not null default '{}', ai_ok boolean not null default false, fetched_at timestamptz not null default now(), summary text);
create table public.premarket_brief (brief_date date primary key, generated_at timestamptz not null default now(), sent_at timestamptz, status text not null default 'ok', brief jsonb not null default '{}',
  supplement jsonb, supplement_sent_at timestamptz);
create table public.system_run_log (id bigserial primary key, run_date text not null, stage text not null, picked_count int default 0, executed_count int default 0, gate_status text, note text,
  created_at timestamptz default now(), duration_seconds numeric);
create table public.inst_holding (date text not null, symbol text not null, foreign_buy real default 0, trust_buy real default 0, dealer_buy real default 0, margin real default 0, big_holder real default 0,
  big_holder_date text default '', primary key (date, symbol));
create table public.official_open_data (id bigserial primary key, dataset text not null, data_date text not null, symbol text not null, payload jsonb not null default '{}', source_url text,
  created_at timestamptz not null default now(), unique (dataset, data_date, symbol));
create table public.bt_dataset (set_name text not null, part int not null, meta jsonb, payload text not null, created_at timestamptz default now(), primary key (set_name, part));

do $$ declare t text; begin
  foreach t in array array['ui_selftest_reports','system_portfolio','system_config','twse_market_snapshot','factor_snapshot','news_items','premarket_brief','system_run_log','inst_holding','official_open_data','bt_dataset'] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('grant all on public.%I to service_role', t);
    execute format('revoke all on public.%I from anon, authenticated', t);
  end loop;
  foreach t in array array['bt_dataset','premarket_brief','official_open_data','news_items'] loop execute format('grant all on public.%I to anon, authenticated', t); end loop;
  foreach t in array array['factor_snapshot','system_run_log','inst_holding','twse_market_snapshot','system_portfolio','system_config'] loop execute format('grant all on public.%I to authenticated', t); end loop;
end $$;
grant usage, select on all sequences in schema public to service_role;
