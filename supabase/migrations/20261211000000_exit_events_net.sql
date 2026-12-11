-- Exit lines on the live tape show P&L after costs (engine change Dec 11). Bring earlier exit events in line
-- with their trade-log rows; gross and costs move into the event data.
update public.events e
set pnl_inr = t.net_pnl,
    data = coalesce(e.data, '{}'::jsonb) || jsonb_build_object('gross_pnl', t.gross_pnl, 'costs', t.costs)
from public.trades t
where e.kind = 'exit'
  and e.strategy_id = t.strategy_id
  and e.symbol = t.symbol
  and abs(extract(epoch from (e.ts - t.exit_ts))) < 5;
