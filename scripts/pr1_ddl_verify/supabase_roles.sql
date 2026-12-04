-- PR-1 建表草案驗證用：在臨時 Postgres 容器模擬 Supabase 的三個角色（不連 Supabase）。
-- service_role 在 Supabase 具 BYPASSRLS，這裡比照。
create role anon nologin;
create role authenticated nologin;
create role service_role nologin bypassrls;
grant usage on schema public to anon, authenticated, service_role;
