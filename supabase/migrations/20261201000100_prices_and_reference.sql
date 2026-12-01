-- Last known prices (written by the engine / reference loader) so the clarity checks can price
-- "stop x lot value" at save time. Never invented: a missing row means "unverified" (amber).
create table public.last_prices (
  symbol  text primary key,
  ltp     numeric not null,
  ts      timestamptz not null
);
alter table public.last_prices enable row level security;
create policy "members read" on public.last_prices for select using (public.is_member());

-- Which sector index a stock belongs to (for sector_index(sym)). Loaded from index constituent files.
create table public.sector_map (
  stock         text primary key,              -- underlying name, e.g. HDFCBANK
  sector_index  text not null,                 -- Fyers ticker of the sector index
  loaded_on     date not null
);
alter table public.sector_map enable row level security;
create policy "members read" on public.sector_map for select using (public.is_member());

-- Reference-load audit: what was loaded, when, from where, and what failed.
create table public.reference_loads (
  id          bigserial primary key,
  loaded_at   timestamptz not null default now(),
  session_day date not null,
  item        text not null,                   -- symbol_master:<file> | ban_list | sector:<index> | prices
  ok          boolean not null,
  rows        integer,
  detail      text
);
alter table public.reference_loads enable row level security;
create policy "members read" on public.reference_loads for select using (public.is_member());

-- PMs can read who is a member (to show names on the desk).
create policy "pm reads members" on public.app_users for select using (public.is_pm());
