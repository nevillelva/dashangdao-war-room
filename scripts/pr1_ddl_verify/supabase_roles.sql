-- PR-1 建表草案驗證用：在臨時 Postgres 容器模擬 Supabase 的三個角色（不連 Supabase）。
-- service_role 在 Supabase 具 BYPASSRLS，這裡比照。
create role anon nologin;
create role authenticated nologin;
create role service_role nologin bypassrls;
grant usage on schema public to anon, authenticated, service_role;
-- 比照 Supabase 預設：public 下新建的資料表／檢視表自動授予三個角色全部權限。
-- 用意：驗證草案中的 revoke 在「已被預設授權」的真實條件下確實收回（否則 anon 可能讀到）。
alter default privileges in schema public grant all on tables to anon, authenticated, service_role;
