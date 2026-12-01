-- Email-only entry: the `enter` edge function opens a session for any address at an approved domain
-- (no password, no emailed link). These columns record WHO did what, by email.

alter table public.app_users        add column if not exists email text;
alter table public.strategies       add column if not exists created_by_email text;
alter table public.strategy_versions add column if not exists created_by_email text;
alter table public.stage_changes    add column if not exists changed_by_email text default (auth.jwt() ->> 'email');
alter table public.desk_controls    add column if not exists updated_by_email text;
alter table public.control_log      add column if not exists changed_by_email text;

-- Keep app_users.email in step with the auth user (the domain trigger creates the row).
create or replace function public.grant_domain_access() returns trigger
language plpgsql security definer set search_path = public as $$
declare
  dom  text := lower(split_part(coalesce(new.email, ''), '@', 2));
  r    text;
begin
  select role into r from public.access_domains where domain = dom;
  if new.email_confirmed_at is not null and r is not null then
    insert into public.app_users (user_id, role, granted_by, email) values (new.id, r, 'domain', lower(new.email))
    on conflict (user_id) do update set email = excluded.email;
  elsif r is null then
    delete from public.app_users where user_id = new.id and granted_by = 'domain';
  end if;
  return new;
end $$;

update public.app_users a set email = lower(u.email) from auth.users u where u.id = a.user_id and a.email is null;

-- Control changes carry the changer's email (and the log keeps it).
create or replace function public.log_control_change() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if coalesce(trim(new.reason), '') = '' then
    raise exception 'a reason is required for every PM control change';
  end if;
  new.updated_at := now();
  new.updated_by := auth.uid();
  new.updated_by_email := auth.jwt() ->> 'email';
  insert into public.control_log (before, after, reason, changed_by, changed_by_email)
  values (to_jsonb(old), to_jsonb(new), new.reason, auth.uid(), auth.jwt() ->> 'email');
  return new;
end $$;
