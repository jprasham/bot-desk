-- BOT 3 (Day-Type): the evening Prior score per F&O stock, and a summary per run (index rankings, data gaps).
create table public.prior_scores (
  as_of    date not null,                 -- last completed session the score uses
  symbol   text not null,                 -- underlying, e.g. RELIANCE
  prior    smallint not null check (prior between -3 and 4),
  detail   jsonb,                         -- the four checks, indices it is in, sector, % off the 52-week high
  primary key (as_of, symbol)
);

create table public.prior_runs (
  as_of       date primary key,
  stocks      integer not null,
  summary     jsonb,                      -- factor + sector rankings, top/bottom picks, missing data
  computed_at timestamptz not null default now()
);

alter table public.prior_scores enable row level security;
alter table public.prior_runs   enable row level security;
create policy "members read" on public.prior_scores for select using (public.is_member());
create policy "members read" on public.prior_runs   for select using (public.is_member());

-- Evening start for the Prior job: 16:40 IST weekdays (after the daily candles are final).
-- Same dispatch function as the engine; body {"job":"prior"} picks the prior-score workflow.
do $$
declare
  url constant text := 'https://cgrtawaonjsmckrouugo.supabase.co/functions/v1/dispatch-engine';
begin
  perform cron.unschedule('bot-desk-prior') where exists (select 1 from cron.job where jobname = 'bot-desk-prior');
  perform cron.schedule('bot-desk-prior', '10 11 * * 1-5',
    format($f$select net.http_post(url := %L, body := '{"job":"prior"}'::jsonb, headers := '{"Content-Type":"application/json"}'::jsonb)$f$, url));
end $$;
