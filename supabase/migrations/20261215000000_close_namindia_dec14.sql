-- One-off correction (PM, Dec 15): Relative Strength's NAM-INDIA long (285 @ 1,052.28, 14 Dec 12:05) was lost by the
-- engine at the am->pm hand-over (trade-id clash, fixed in d53e20e) and never squared off. Record it as squared off
-- at 15:15 on 14 Dec, the way the engine closed that day's other trades: first price after 15:15:00 (the 15:15 bar's
-- open, 1,060.50) less 0.05% slippage = 1,059.9697; charges from the engine's cost model (equity intraday, sell 285).
do $$
declare
  sid uuid;
  ver integer;
  sig bigint;
begin
  select strategy_id, (detail->>'signal_id')::bigint into sid, sig
  from public.positions where symbol = 'NSE:NAM-INDIA-EQ';
  if sid is null then
    return;                                                     -- already closed: nothing to do
  end if;
  select version into ver from public.trades where strategy_id = sid and session_day = '2026-12-14' limit 1;

  insert into public.fills (ts, signal_id, strategy_id, symbol, side, qty, price, costs, exit_reason)
  values ('2026-12-14 15:15:01+05:30', null, sid, 'NSE:NAM-INDIA-EQ', 'sell', 285, 1059.9697,
          '{"brokerage": 20, "stt": 75.5228, "exchange": 9.2739, "clearing": 0.0, "sebi": 0.3021, "ipft": 0.3021, "stamp": 0.0, "gst": 5.3781, "total": 110.779}',
          'square_off');

  insert into public.trades (strategy_id, version, session_day, bot_name, symbol, underlying, side, qty, entry_ts, entry_price,
                             stop_price, exit_ts, exit_price, exit_reason, gross_pnl, costs, net_pnl, record, signal_id)
  values (sid, ver, '2026-12-14', 'Relative Strength', 'NSE:NAM-INDIA-EQ', 'NAM-INDIA', 'long', 285,
          '2026-12-14 12:05:02+05:30', 1052.2759, 1041.75, '2026-12-14 15:15:01+05:30', 1059.9697, 'square_off',
          2192.73, 154.95, 2037.79,
          '{"nifty_move": -0.3265, "sector_move": 0.3912, "stock_move": 3.1293}', sig);

  insert into public.events (ts, level, kind, strategy_id, symbol, message, pnl_inr, data)
  values ('2026-12-14 15:15:01+05:30', 'info', 'exit', sid, 'NSE:NAM-INDIA-EQ', 'Relative Strength NAM-INDIA exit · square_off', 2037.79,
          '{"gross_pnl": 2192.73, "costs": 154.95, "note": "recorded 15 Dec: missed by the engine at the am/pm hand-over"}');

  delete from public.positions where strategy_id = sid and symbol = 'NSE:NAM-INDIA-EQ';
end $$;
