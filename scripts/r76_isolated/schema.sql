-- 隔離驗證庫：模擬 Supabase 角色與預設授權，以及前瞻流程會用到的表（欄位取自正式庫 2026-12-26 唯讀查詢；無任何資料）。
create role anon nologin;
create role authenticated nologin;
create role service_role nologin bypassrls;
grant usage on schema public to anon, authenticated, service_role;
alter default privileges in schema public grant all on tables to anon, authenticated, service_role;
alter default privileges in schema public grant all on functions to anon, authenticated, service_role;
alter default privileges in schema public grant all on sequences to anon, authenticated, service_role;

create table public.ui_selftest_reports (id bigserial primary key, created_at timestamptz not null default now(), run_id text, summary text, report jsonb);
alter table public.ui_selftest_reports enable row level security;
revoke all on public.ui_selftest_reports from anon, authenticated;

create table public.system_portfolio (id bigserial primary key, symbol text, name text, entry_date date, entry_price numeric, shares numeric, def_line numeric,
  take_profit numeric, status text, exit_date date, exit_price numeric, exit_reason text, realized_pnl numeric, realized_roi numeric, created_at timestamptz default now(),
  side text, select_reason text, trigger_source text, trade_type text, strategy_tag text);
create table public.system_config (config_key text primary key, config_value text);
create table public.twse_market_snapshot (symbol text, trade_date date, close_price numeric, trading_volume numeric, primary key (symbol, trade_date));
create table public.factor_snapshot (id bigserial primary key, trade_date date, symbol text, f_ma_position numeric, f_volume_ratio numeric, created_at timestamptz);
create table public.news_items (id bigserial primary key, title text, symbols text[], published_at timestamptz, fetched_at timestamptz, source text);
create table public.premarket_brief (brief_date date primary key, generated_at timestamptz, brief jsonb);
create table public.system_run_log (id bigserial primary key, run_date date, stage text, note text, created_at timestamptz);
create table public.inst_holding (date date, symbol text, foreign_buy numeric, trust_buy numeric, primary key (date, symbol));
create table public.official_open_data (dataset text, symbol text, data_date date, payload jsonb, primary key (dataset, symbol, data_date));
create table public.bt_dataset (set_name text, part int, meta jsonb, primary key (set_name, part));
