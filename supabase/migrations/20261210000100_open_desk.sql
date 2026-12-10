-- Open desk (Dec 2026): no email step. The dashboard signs each browser in anonymously and every such
-- user gets full desk access (paper trading only). Strategies carry an owner name typed by whoever defines them.

alter table public.app_users drop constraint if exists app_users_granted_by_check;
alter table public.app_users add constraint app_users_granted_by_check check (granted_by in ('manual', 'domain', 'open'));

create or replace function public.grant_domain_access() returns trigger
language plpgsql security definer set search_path = public as $$
declare
  dom  text := lower(split_part(coalesce(new.email, ''), '@', 2));
  r    text;
begin
  if coalesce(new.is_anonymous, false) then
    insert into public.app_users (user_id, role, granted_by) values (new.id, 'pm', 'open')
    on conflict (user_id) do nothing;
    return new;
  end if;
  select role into r from public.access_domains where domain = dom;
  if new.email_confirmed_at is not null and r is not null then
    insert into public.app_users (user_id, role, granted_by) values (new.id, r, 'domain')
    on conflict (user_id) do nothing;                         -- a manual grant always wins
  elsif r is null then
    delete from public.app_users where user_id = new.id and granted_by = 'domain';   -- email moved off the domain
  end if;
  return new;
end $$;

alter table public.strategies        add column if not exists owner_name text;
alter table public.strategy_versions add column if not exists owner_name text;

-- Day change on the desk (NIFTY 50 tile): the engine stores the previous close next to the last price.
alter table public.last_prices add column if not exists prev_close numeric;

-- The early test bot is archived (retired + off), not deleted: its history stays, it never runs or shows again.
insert into public.stage_changes (strategy_id, from_stage, to_stage, reason, changed_by_email)
select id, stage, 'retired', 'test bot removed at the PM''s request', 'system'
from public.strategies where name = 'Sector laggard snapback' and stage <> 'retired';
update public.strategies set stage = 'retired', enabled = false
where name = 'Sector laggard snapback' and stage <> 'retired';
