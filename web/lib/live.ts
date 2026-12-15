"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { desk, supabase } from "./supabase";

export interface Strategy { id: string; slug: string; name: string; stage: string; enabled: boolean; created_at: string; created_by_email: string | null; owner_name: string | null }
export interface Version { strategy_id: string; version: number; created_by_email: string | null; owner_name: string | null; rule_text: string; rule: Record<string, unknown>; check_status: string; check_findings: unknown[]; effective_from: string; created_at: string }
export interface BotStateRow { strategy_id: string; status: string; status_reason: string | null; trades_today: number; loss_today_inr: number; consecutive_losses: number; updated_at: string; detail: Record<string, unknown> | null }
export interface PnlPoint { bot: string; ts: string; realized: number; unrealized: number }
export interface EventRow { id: number; ts: string; level: string; kind: string; strategy_id: string | null; symbol: string | null; message: string; pnl_inr: number | null }
export interface Controls { trade_today: boolean; regime: string; direction: string; max_lots: number; reason: string; updated_at: string; updated_by_email: string | null }
export interface EngineStatus { run_name: string | null; session_date: string | null; heartbeat_at: string | null; feed_ok: boolean | null; last_tick_at: string | null; token_ok: boolean | null; ws_symbols: number | null; ws_limit: number | null; message: string | null }
export interface TradeRow { strategy_id: string; session_day: string; net_pnl: number }
export interface Position { strategy_id: string; symbol: string; qty: number; avg_price: number; opened_at: string; time_stop_at: string | null; detail: Record<string, unknown> | null }

export interface Live {
  strategies: Strategy[]; versions: Record<string, Version>; states: Record<string, BotStateRow>;
  pnl: PnlPoint[]; events: EventRow[]; controls: Controls | null; engine: EngineStatus | null;
  positions: Position[]; prices: Record<string, number>; prevClose: Record<string, number>; error: string | null; reload: () => void;
  trades: TradeRow[];                      // every closed trade (net of costs), all days
  startDay: Record<string, string>;        // first session each bot traded from (its v1 effective date)
}

/** Bots shown anywhere on the desk: everything except retired (archived) ones. */
export const activeBots = (l: Pick<Live, "strategies">) => l.strategies.filter((s) => s.stage !== "retired");
export const ownerOf = (s: Strategy) => s.owner_name ?? s.created_by_email ?? "—";
/** "BOT 1: Reversal" — numbered in the order bots were created (archived bots don't take a number). */
export const botLabel = (l: Pick<Live, "strategies">, s: Strategy) => `BOT ${activeBots(l).findIndex((x) => x.id === s.id) + 1}: ${s.name}`;

const todayIst = () => new Date(Date.now() + 330 * 60_000).toISOString().slice(0, 10);

export function useLive(enabled: boolean): Live {
  const [s, set] = useState<Omit<Live, "reload">>({
    strategies: [], versions: {}, states: {}, pnl: [], events: [], controls: null, engine: null, positions: [], prices: {}, prevClose: {}, error: null,
    trades: [], startDay: {},
  });
  const busy = useRef(false);

  const load = useCallback(async () => {
    if (busy.current) return;
    busy.current = true;
    try {
      const day = todayIst();
      const since = new Date(`${day}T00:00:00+05:30`).toISOString();
      const [st, ver, bs, pnl, ev, ctl, eng, pos, px, tr] = await Promise.all([
        supabase.from("strategies").select("*").order("created_at"),
        supabase.from("strategy_versions").select("strategy_id,version,rule_text,rule,check_status,check_findings,effective_from,created_at,created_by_email,owner_name").order("version", { ascending: false }),
        supabase.from("bot_state").select("*"),
        supabase.from("pnl_points").select("bot,ts,realized,unrealized").gte("ts", since).order("ts").limit(5000),
        supabase.from("events").select("*").order("ts", { ascending: false }).limit(200),
        supabase.from("desk_controls").select("*").eq("id", 1).single(),
        supabase.from("engine_status").select("*").eq("id", 1).single(),
        supabase.from("positions").select("*"),
        supabase.from("last_prices").select("symbol,ltp,prev_close").in("symbol", Object.values(desk.index_symbols)),
        supabase.from("trades").select("strategy_id,session_day,net_pnl").limit(20000),
      ]);
      const err = [st, ver, bs, pnl, ev, ctl, eng, pos, px, tr].find((r) => r.error)?.error?.message ?? null;
      const versions: Record<string, Version> = {};
      const startDay: Record<string, string> = {};
      for (const v of (ver.data ?? []) as Version[]) {
        if (!versions[v.strategy_id]) versions[v.strategy_id] = v;
        if (!startDay[v.strategy_id] || v.effective_from < startDay[v.strategy_id]) startDay[v.strategy_id] = v.effective_from;
      }
      set({
        strategies: (st.data ?? []) as Strategy[], versions,
        states: Object.fromEntries(((bs.data ?? []) as BotStateRow[]).map((r) => [r.strategy_id, r])),
        pnl: (pnl.data ?? []) as PnlPoint[], events: (ev.data ?? []) as EventRow[],
        controls: (ctl.data ?? null) as Controls | null, engine: (eng.data ?? null) as EngineStatus | null,
        positions: (pos.data ?? []) as Position[],
        prices: Object.fromEntries(((px.data ?? []) as { symbol: string; ltp: number }[]).map((p) => [p.symbol, Number(p.ltp)])),
        prevClose: Object.fromEntries(((px.data ?? []) as { symbol: string; prev_close: number | null }[])
          .filter((p) => p.prev_close != null).map((p) => [p.symbol, Number(p.prev_close)])),
        trades: ((tr.data ?? []) as TradeRow[]).map((t) => ({ ...t, net_pnl: Number(t.net_pnl) })), startDay,
        error: err,
      });
    } finally {
      busy.current = false;
    }
  }, []);

  useEffect(() => {
    if (!enabled) return;
    load();
    let t: ReturnType<typeof setTimeout> | null = null;
    const soon = () => { if (t) return; t = setTimeout(() => { t = null; load(); }, 400); };   // coalesce bursts
    const ch = supabase.channel("desk");
    for (const table of ["events", "positions", "pnl_points", "bot_state", "desk_controls", "engine_status", "strategies", "strategy_versions", "trades"])
      ch.on("postgres_changes", { event: "*", schema: "public", table }, soon);
    ch.subscribe();
    const poll = setInterval(load, 10_000);   // spec: everything else may poll every 5–10 s
    return () => { supabase.removeChannel(ch); clearInterval(poll); if (t) clearTimeout(t); };
  }, [enabled, load]);

  return { ...s, reload: load };
}
