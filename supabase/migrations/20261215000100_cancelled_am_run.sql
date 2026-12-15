-- 15 Dec, am run cancelled by hand at ~10:04 (it still held NAM-INDIA in memory):
-- 1) its P&L marks for today all carried NAM-INDIA's open profit, which was booked on 14 Dec instead — remove them;
-- 2) release its claim (stale heartbeat, not finished) so the restarted am run can take over at once.
delete from public.pnl_points
where ts >= '2026-12-15 00:00:00+05:30' and ts < '2026-12-15 10:30:00+05:30';

update public.engine_runs set heartbeat_at = '1970-01-01T00:00:00+00:00'
where session_day = '2026-12-15' and run_name = 'am' and finished_at is null;
