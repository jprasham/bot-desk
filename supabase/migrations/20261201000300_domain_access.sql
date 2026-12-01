-- Automatic access by email domain. Anyone who signs up with an address at a listed domain gets that
-- domain's role, but only once Supabase has confirmed the email (otherwise anyone could type a
-- @deloreanpartners.com address they don't own). Manual grants in app_users keep working alongside.

create table public.access_domains (
  domain  text primary key check (domain = lower(domain) and domain !~ '@'),
  role    text not null check (role in ('pm', 'viewer'))
);
alter table public.access_domains enable row level security;
create policy "pm reads domains" on public.access_domains for select using (public.is_pm());

insert into public.access_domains (domain, role) values ('deloreanpartners.com', 'pm');

alter table public.app_users add column if not exists granted_by text not null default 'manual'
  check (granted_by in ('manual', 'domain'));

create or replace function public.grant_domain_access() returns trigger
language plpgsql security definer set search_path = public as $$
declare
  dom  text := lower(split_part(coalesce(new.email, ''), '@', 2));
  r    text;
begin
  select role into r from public.access_domains where domain = dom;
  if new.email_confirmed_at is not null and r is not null then
    insert into public.app_users (user_id, role, granted_by) values (new.id, r, 'domain')
    on conflict (user_id) do nothing;                         -- a manual grant always wins
  elsif r is null then
    delete from public.app_users where user_id = new.id and granted_by = 'domain';   -- email moved off the domain
  end if;
  return new;
end $$;

create trigger on_auth_user_domain_access
  after insert or update of email, email_confirmed_at on auth.users
  for each row execute function public.grant_domain_access();

-- Users who already signed up and confirmed before this migration.
insert into public.app_users (user_id, role, granted_by)
select u.id, d.role, 'domain'
from auth.users u
join public.access_domains d on d.domain = lower(split_part(u.email, '@', 2))
where u.email_confirmed_at is not null
on conflict (user_id) do nothing;
