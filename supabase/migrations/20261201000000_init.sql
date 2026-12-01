-- Bot Desk — phase 1 (paper) schema.
-- Who writes what:
--   dashboard (PM, signed in)  -> strategies, strategy_versions (via edge function), parse_requests, desk_controls
--   engine (service role)      -> everything else
--   viewers                    -> read only
-- The browser only ever holds the public anon/publishable key; row-level security does the gating.

create extension if not exists pgcrypto;

-- ---------------------------------------------------------------- users & roles
create table public.app_users (
  user_id    uuid primary key references auth.users(id) on delete cascade,
  role       text not null check (role in ('pm', 'viewer')),
  created_at timestamptz not null default now()
);

create or replace function public.is_pm() returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from public.app_users where user_id = auth.uid() and role = 'pm');
$$;

create or replace function public.is_member() returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from public.app_users where user_id = auth.uid());
$$;

-- ---------------------------------------------------------------- reference data (loaded before 09:00)
create table public.instruments (
  symbol        text primary key,              -- Fyers ticker, e.g. NSE:NIFTY26DECFUT
  exchange      text not null check (exchange in ('NSE', 'BSE')),
  type          text not null check (type in ('equity', 'future', 'option', 'index')),
  underlying    text,                          -- underlying ticker for F&O
  expiry        date,
  strike        numeric,
  option_right  text check (option_right in ('CE', 'PE')),
  lot_size      integer,
  tick_size     numeric,
  in_ban        boolean not null default false,
  sector        text,
  loaded_on     date not null
);
create index on public.instruments (underlying, type, expiry);

create table public.trading_calendar (
  day        date primary key,
  is_holiday boolean not null,
  note       text
);

-- ---------------------------------------------------------------- strategies
create table public.strategies (
  id          uuid primary key default gen_random_uuid(),
  slug        text not null unique check (slug ~ '^[a-z0-9_]{3,48}$'),
  name        text not null,
  stage       text not null default 'draft' check (stage in ('draft', 'replay', 'paper', 'live', 'retired')),
  enabled     boolean not null default false,
  created_by  uuid references auth.users(id),
  created_at  timestamptz not null default now()
);

-- One row per saved version. Red rules cannot be saved (check constraint), so the
-- engine can trust any row it reads. A new version trades from the next session.
create table public.strategy_versions (
  id                     uuid primary key default gen_random_uuid(),
  strategy_id            uuid not null references public.strategies(id) on delete cascade,
  version                integer not null,
  rule_text              text not null,
  rule                   jsonb not null,           -- validated against schema/rule.schema.json
  check_status           text not null check (check_status in ('amber', 'pass')),
  check_findings         jsonb not null default '[]',
  amber_confirmed_by     uuid references auth.users(id),
  effective_from         date not null,            -- next trading session after save
  created_by             uuid references auth.users(id),
  created_at             timestamptz not null default now(),
  unique (strategy_id, version),
  check (check_status = 'pass' or amber_confirmed_by is not null)
);

create table public.stage_changes (
  id          bigserial primary key,
  strategy_id uuid not null references public.strategies(id) on delete cascade,
  from_stage  text,
  to_stage    text not null,
  reason      text not null,
  changed_by  uuid references auth.users(id),
  changed_at  timestamptz not null default now()
);

-- English -> rule requests. Edge function fills result; dashboard watches via realtime.
create table public.parse_requests (
  id            uuid primary key default gen_random_uuid(),
  instrument    jsonb not null,                    -- what the PM picked in the Strategy tab
  rule_text     text not null,
  status        text not null default 'queued' check (status in ('queued', 'running', 'done', 'error')),
  rule          jsonb,
  questions     jsonb,                             -- what the parser could not resolve
  check_status  text check (check_status in ('red', 'amber', 'pass')),
  check_findings jsonb,
  error         text,
  model         text,
  requested_by  uuid references auth.users(id),
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now()
);

-- ---------------------------------------------------------------- PM controls
create table public.desk_controls (
  id          smallint primary key default 1 check (id = 1),
  trade_today boolean not null default true,
  regime      text not null default 'neutral' check (regime in ('bull', 'neutral', 'bear', 'volatile')),
  direction   text not null default 'both' check (direction in ('long', 'short', 'both')),
  max_lots    integer not null default 1 check (max_lots between 1 and 50),
  reason      text not null default 'initial',
  updated_by  uuid references auth.users(id),
  updated_at  timestamptz not null default now()
);
insert into public.desk_controls (id) values (1);

create table public.control_log (
  id         bigserial primary key,
  before     jsonb,
  after      jsonb not null,
  reason     text not null,
  changed_by uuid,
  changed_at timestamptz not null default now()
);

create or replace function public.log_control_change() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if coalesce(trim(new.reason), '') = '' then
    raise exception 'a reason is required for every PM control change';
  end if;
  new.updated_at := now();
  new.updated_by := auth.uid();
  insert into public.control_log (before, after, reason, changed_by)
  values (to_jsonb(old), to_jsonb(new), new.reason, auth.uid());
  return new;
end $$;
create trigger desk_controls_log before update on public.desk_controls
  for each row execute function public.log_control_change();

-- ---------------------------------------------------------------- engine state (service role writes)
create table public.engine_status (
  id            smallint primary key default 1 check (id = 1),
  run_name      text,
  session_date  date,
  heartbeat_at  timestamptz,
  feed_ok       boolean,
  last_tick_at  timestamptz,
  token_ok      boolean,
  ws_symbols    integer,
  ws_limit      integer,
  message       text
);
insert into public.engine_status (id) values (1);

-- Daily Fyers tokens. RLS on with no policies: only the service role (engine) can touch it.
create table public.fyers_tokens (
  id                 smallint primary key default 1 check (id = 1),
  access_token       text,
  access_issued_at   timestamptz,
  refresh_token      text,
  refresh_issued_at  timestamptz,
  last_method        text,
  last_error         text
);
insert into public.fyers_tokens (id) values (1);

create table public.bars_1m (
  symbol  text not null,
  ts      timestamptz not null,
  o numeric not null, h numeric not null, l numeric not null, c numeric not null,
  v bigint, oi bigint,
  primary key (symbol, ts)
);

create table public.signals (
  id               bigserial primary key,
  ts               timestamptz not null default now(),
  strategy_id      uuid not null references public.strategies(id),
  version          integer not null,
  symbol           text not null,
  side             text not null check (side in ('buy', 'sell')),
  kind             text not null check (kind in ('entry', 'exit')),
  approved         boolean not null,
  reject_check     text,                           -- first check that said no
  reject_reason    text,
  context          jsonb                           -- indicator values at decision time
);

create table public.fills (
  id            bigserial primary key,
  ts            timestamptz not null,
  signal_id     bigint references public.signals(id),
  strategy_id   uuid not null references public.strategies(id),
  symbol        text not null,
  side          text not null check (side in ('buy', 'sell')),
  qty           integer not null,
  price         numeric not null,
  costs         jsonb not null,                    -- brokerage, stt, exchange, sebi, stamp, gst, slippage
  exit_reason   text                               -- target | stop | time_stop | square_off | pm | regime | limit | rule
);

create table public.positions (
  strategy_id  uuid not null references public.strategies(id),
  symbol       text not null,
  qty          integer not null,                   -- signed
  avg_price    numeric not null,
  opened_at    timestamptz not null,
  stop_price   numeric,
  target_price numeric,
  time_stop_at timestamptz,
  product      text not null check (product in ('intraday', 'delivery', 'nrml')),
  updated_at   timestamptz not null default now(),
  primary key (strategy_id, symbol)
);

create table public.pnl_points (
  strategy_id  uuid references public.strategies(id),   -- null = whole desk
  ts           timestamptz not null,
  realized     numeric not null,
  unrealized   numeric not null,
  primary key (strategy_id, ts)
);

create table public.bot_state (
  strategy_id      uuid primary key references public.strategies(id),
  status           text not null,                   -- scanning | in_trade | paused | window_closed | off
  status_reason    text,
  trades_today     integer not null default 0,
  loss_today_inr   numeric not null default 0,
  consecutive_losses integer not null default 0,
  paused_until     timestamptz,
  updated_at       timestamptz not null default now()
);

create table public.events (                          -- the live tape + full audit log
  id          bigserial primary key,
  ts          timestamptz not null default now(),
  level       text not null default 'info' check (level in ('info', 'warn', 'error')),
  kind        text not null,                        -- entry | exit | reject | risk | feed | token | control | system
  strategy_id uuid references public.strategies(id),
  symbol      text,
  message     text not null,
  pnl_inr     numeric,
  data        jsonb
);
create index on public.events (ts desc);

-- ---------------------------------------------------------------- row-level security
alter table public.app_users          enable row level security;
alter table public.instruments        enable row level security;
alter table public.trading_calendar   enable row level security;
alter table public.strategies         enable row level security;
alter table public.strategy_versions  enable row level security;
alter table public.stage_changes      enable row level security;
alter table public.parse_requests     enable row level security;
alter table public.desk_controls      enable row level security;
alter table public.control_log        enable row level security;
alter table public.engine_status      enable row level security;
alter table public.fyers_tokens       enable row level security;   -- no policies on purpose
alter table public.bars_1m            enable row level security;
alter table public.signals            enable row level security;
alter table public.fills              enable row level security;
alter table public.positions          enable row level security;
alter table public.pnl_points         enable row level security;
alter table public.bot_state          enable row level security;
alter table public.events             enable row level security;

create policy "self read" on public.app_users for select using (user_id = auth.uid());

do $$
declare t text;
begin
  foreach t in array array['instruments','trading_calendar','strategies','strategy_versions','stage_changes',
                           'parse_requests','desk_controls','control_log','engine_status','bars_1m','signals',
                           'fills','positions','pnl_points','bot_state','events']
  loop
    execute format('create policy "members read" on public.%I for select using (public.is_member())', t);
  end loop;
end $$;

create policy "pm creates strategies" on public.strategies for insert with check (public.is_pm());
create policy "pm edits strategies"   on public.strategies for update using (public.is_pm()) with check (public.is_pm());
create policy "pm logs stage changes" on public.stage_changes for insert with check (public.is_pm());
create policy "pm requests parses"    on public.parse_requests for insert with check (public.is_pm() and requested_by = auth.uid());
create policy "pm sets controls"      on public.desk_controls for update using (public.is_pm()) with check (public.is_pm());
-- strategy_versions are written only by the save-strategy edge function (service role),
-- which re-runs the clarity checks server-side before insert.

-- ---------------------------------------------------------------- realtime
alter publication supabase_realtime add table
  public.events, public.positions, public.pnl_points, public.bot_state,
  public.desk_controls, public.engine_status, public.parse_requests;
