-- ISOLATED REHEARSAL ONLY. No public tables or live stage are referenced.
-- Full row before/after images are captured once; rollback never reads mutable stage.
create schema r78_data_rehearsal;
create table r78_data_rehearsal.target(date text, symbol text, foreign_buy real, trust_buy real, dealer_buy real, note text, primary key(date,symbol));
create table r78_data_rehearsal.stage (like r78_data_rehearsal.target including all);
create table r78_data_rehearsal.journal(
 date text, symbol text, before_row jsonb, after_row jsonb not null,
 primary key(date,symbol));
create function r78_data_rehearsal.immutable() returns trigger language plpgsql as $$
begin raise exception 'frozen journal cannot be modified'; end $$;
create trigger freeze_journal before update or delete or truncate on r78_data_rehearsal.journal
for each statement execute function r78_data_rehearsal.immutable();
create table r78_data_rehearsal.run_state(singleton boolean primary key default true check(singleton), applied boolean not null);
insert into r78_data_rehearsal.run_state values(true,false);
create function r78_data_rehearsal.apply() returns integer language plpgsql as $$
declare n integer;
begin
 lock table r78_data_rehearsal.run_state in exclusive mode;
 if (select applied from r78_data_rehearsal.run_state) then return 0; end if;
 lock table r78_data_rehearsal.target in exclusive mode;
 lock table r78_data_rehearsal.stage in share mode;
 if exists(select 1 from r78_data_rehearsal.stage where foreign_buy is null or trust_buy is null or dealer_buy is null) then
 raise exception 'unverified/incomplete stage'; end if;
 insert into r78_data_rehearsal.journal
 select s.date,s.symbol,to_jsonb(t),to_jsonb(s) from r78_data_rehearsal.stage s
 left join r78_data_rehearsal.target t using(date,symbol) where to_jsonb(t) is distinct from to_jsonb(s);
 insert into r78_data_rehearsal.target select * from r78_data_rehearsal.stage
 on conflict(date,symbol) do update set foreign_buy=excluded.foreign_buy,trust_buy=excluded.trust_buy,dealer_buy=excluded.dealer_buy,note=excluded.note;
 get diagnostics n = row_count;
 update r78_data_rehearsal.run_state set applied=true;
 return n;
end $$;
create function r78_data_rehearsal.rollback() returns table(restored integer, removed integer, conflicts integer) language plpgsql as $$
begin
 lock table r78_data_rehearsal.target in exclusive mode;
 update r78_data_rehearsal.target t set foreign_buy=b.foreign_buy,trust_buy=b.trust_buy,dealer_buy=b.dealer_buy,note=b.note
 from r78_data_rehearsal.journal j, lateral jsonb_populate_record(null::r78_data_rehearsal.target,j.before_row) b
 where j.before_row is not null and t.date=j.date and t.symbol=j.symbol and to_jsonb(t)=j.after_row;
 get diagnostics restored = row_count;
 delete from r78_data_rehearsal.target t using r78_data_rehearsal.journal j
 where j.before_row is null and t.date=j.date and t.symbol=j.symbol and to_jsonb(t)=j.after_row;
 get diagnostics removed = row_count;
 select count(*) into conflicts from r78_data_rehearsal.journal j left join r78_data_rehearsal.target t using(date,symbol)
 where to_jsonb(t) is distinct from j.before_row;
 return next;
end $$;
