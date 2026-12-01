-- Engine state needed for restart recovery, and a desk-level P&L row that a primary key can hold.

alter table public.bot_state add column if not exists detail jsonb;
alter table public.positions add column if not exists detail jsonb;

-- pnl_points: strategy_id was part of the PK and null for the desk row, which Postgres forbids.
drop table if exists public.pnl_points;
create table public.pnl_points (
  bot          text not null,                 -- strategy uuid as text, or 'desk'
  strategy_id  uuid references public.strategies(id),
  ts           timestamptz not null,
  realized     numeric not null,              -- net of all costs
  unrealized   numeric not null,
  primary key (bot, ts)
);
alter table public.pnl_points enable row level security;
create policy "members read" on public.pnl_points for select using (public.is_member());
alter publication supabase_realtime add table public.pnl_points;

-- Every tick the engine trades on is kept as a daily gzip CSV (spec: replay is only as good as our history).
insert into storage.buckets (id, name, public) values ('ticks', 'ticks', false) on conflict (id) do nothing;

-- The dashboard also listens for strategy / version changes.
alter publication supabase_realtime add table public.strategies, public.strategy_versions;
