-- Exact-time starts for the engine. pg_cron (UTC) calls the dispatch-engine edge function, which asks
-- GitHub to start engine-session. GitHub's own schedule stays as a backup; duplicates exit harmlessly.
-- The function URL is public (project ref only); the GitHub token lives in the function's secrets.
create extension if not exists pg_cron;
create extension if not exists pg_net;

do $$
declare
  url constant text := 'https://cgrtawaonjsmckrouugo.supabase.co/functions/v1/dispatch-engine';
  jobs constant text[][] := array[
    ['bot-desk-am',        '55 2 * * 1-5'],   -- 08:25 IST: am run (waits for 08:40)
    ['bot-desk-am-backup', '25 3 * * 1-5'],   -- 08:55 IST
    ['bot-desk-pm',        '40 6 * * 1-5'],   -- 12:10 IST: pm run (queues behind am until 12:20)
    ['bot-desk-pm-backup', '0 7 * * 1-5']     -- 12:30 IST
  ];
  j text[];
begin
  foreach j slice 1 in array jobs loop
    perform cron.unschedule(j[1]) where exists (select 1 from cron.job where jobname = j[1]);
    perform cron.schedule(j[1], j[2],
      format($f$select net.http_post(url := %L, body := '{}'::jsonb, headers := '{"Content-Type":"application/json"}'::jsonb)$f$, url));
  end loop;
end $$;
