-- 15 Dec: am run #90 (GitHub 49464657419) was cancelled at ~10:16 but its signal never reached Python,
-- so its claim stayed held. Release it (stale heartbeat, not finished) so the restarted am run can take over.
update public.engine_runs set heartbeat_at = '1970-01-01T00:00:00+00:00'
where session_day = '2026-12-15' and run_name = 'am' and finished_at is null and github_run_id = '49464657419';
