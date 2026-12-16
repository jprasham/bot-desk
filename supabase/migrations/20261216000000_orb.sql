-- BOT 4 (ORB): the evening consolidation setup per stock, and NSE corporate actions (split / bonus / rights ex-dates).
create table public.orb_setups (
  as_of       date not null,                -- last completed session the setup uses
  strategy_id uuid not null references public.strategies(id) on delete cascade,
  symbol      text not null,
  days        smallint,                     -- window that qualified (7..3); null = none did, stock dropped
  resistance  numeric,                      -- highest high of the window
  support     numeric,                      -- lowest low of the window
  atr         numeric,                      -- ATR(14) over the 14 sessions before the window
  k           numeric,
  detail      jsonb,                        -- every window tried: range, ATR, limit
  primary key (as_of, strategy_id, symbol)
);

create table public.corporate_actions (
  symbol     text not null,
  ex_date    date not null,
  purpose    text not null,
  loaded_on  date not null,
  primary key (symbol, ex_date, purpose)
);

alter table public.orb_setups        enable row level security;
alter table public.corporate_actions enable row level security;
create policy "members read" on public.orb_setups        for select using (public.is_member());
create policy "members read" on public.corporate_actions for select using (public.is_member());
