-- 回復 R76 帳本併發保護：只移除保護物件，不刪、不改任何資料列（ledger_rev 欄位一併移除）。
-- 回復後新版程式會因找不到函式而拒絕寫入（fail-closed）；要寫入必須同時退回舊版程式。
begin;
drop trigger if exists paper_ledger_guard on public.ui_selftest_reports;
drop function if exists public.paper_ledger_slim(text, bigint, jsonb);
drop function if exists public.paper_ledger_put(text, jsonb, text, text, bigint, text, bigint);
drop function if exists public.paper_ledger_base(text);
drop function if exists public.paper_ledger_guard();
drop function if exists public.paper_ledger_advanced(jsonb);
drop function if exists public.paper_ledger_has(jsonb);
drop index if exists public.ui_selftest_reports_paper_daily_uq;
drop index if exists public.ui_selftest_reports_private_code_uq;
alter table public.ui_selftest_reports drop column if exists ledger_rev;
drop sequence if exists public.paper_ledger_rev_seq;
commit;
notify pgrst, 'reload schema';
