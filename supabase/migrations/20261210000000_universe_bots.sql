-- Universe bots (Dec 2026): results-day calendar and a per-trade log.

-- Board meetings that announce financial results (NSE event calendar), loaded before the open.
create table public.results_calendar (
  symbol     text not null,
  day        date not null,
  purpose    text,
  loaded_on  date not null,
  primary key (symbol, day)
);

-- One row per closed trade: what the bot did and why, net of costs.
create table public.trades (
  id            bigint generated always as identity primary key,
  strategy_id   uuid not null references public.strategies(id),
  version       integer,
  session_day   date not null,
  bot_name      text,
  symbol        text not null,
  underlying    text,
  side          text not null check (side in ('long', 'short')),
  qty           integer not null,
  entry_ts      timestamptz not null,
  entry_price   numeric not null,
  stop_price    numeric,
  exit_ts       timestamptz,
  exit_price    numeric,
  exit_reason   text,
  gross_pnl     numeric,
  costs         numeric,
  net_pnl       numeric,
  record        jsonb,                -- values the rule asked to log at entry (e.g. Nifty / sector / stock moves)
  signal_id     bigint references public.signals(id),
  created_at    timestamptz not null default now()
);
create index trades_strategy_day on public.trades (strategy_id, session_day);

alter table public.results_calendar enable row level security;
alter table public.trades           enable row level security;
create policy "members read" on public.results_calendar for select using (public.is_member());
create policy "members read" on public.trades           for select using (public.is_member());

alter publication supabase_realtime add table public.trades;
