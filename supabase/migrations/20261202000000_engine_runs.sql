-- One row per (day, run). GitHub's scheduled triggers are best-effort, so each run has backup triggers;
-- this table makes sure only one of them trades. A later trigger takes over only if the holder has
-- stopped heartbeating (crashed) and never finished.
create table public.engine_runs (
  session_day   date not null,
  run_name      text not null check (run_name in ('am', 'pm')),
  started_at    timestamptz not null default now(),
  heartbeat_at  timestamptz not null default now(),
  finished_at   timestamptz,
  github_run_id text,
  takeovers     integer not null default 0,
  primary key (session_day, run_name)
);
alter table public.engine_runs enable row level security;
create policy "members read" on public.engine_runs for select using (public.is_member());

-- Atomic claim. Returns true if the caller now owns the run.
create or replace function public.claim_engine_run(p_day date, p_run text, p_github_run text, p_stale_seconds integer)
returns boolean language plpgsql security definer set search_path = public as $$
declare r public.engine_runs;
begin
  insert into public.engine_runs (session_day, run_name, github_run_id)
  values (p_day, p_run, p_github_run) on conflict do nothing;
  if found then return true; end if;
  select * into r from public.engine_runs where session_day = p_day and run_name = p_run for update;
  if r.finished_at is not null or r.heartbeat_at > now() - make_interval(secs => p_stale_seconds) then
    return false;                                   -- done, or still alive
  end if;
  update public.engine_runs set github_run_id = p_github_run, heartbeat_at = now(), takeovers = takeovers + 1
  where session_day = p_day and run_name = p_run;
  return true;
end $$;
revoke all on function public.claim_engine_run(date, text, text, integer) from public, anon, authenticated;
grant execute on function public.claim_engine_run(date, text, text, integer) to service_role;
