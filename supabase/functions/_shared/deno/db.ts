// Deno-only helpers for the edge functions: auth, CORS, and loading the checks' universe from Supabase.
import { createClient, type SupabaseClient } from "@supabase/supabase-js";
import { refsIn } from "../expr.ts";
import type { Rule } from "../checks.ts";
import { buildUniverse, type InstrumentRow, spotSymbol, type UniverseData } from "../universe.ts";

export const cors = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};
export const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { ...cors, "content-type": "application/json" } });

export class HttpError extends Error { constructor(public status: number, msg: string) { super(msg); } }

const env = (k: string) => { const v = Deno.env.get(k); if (!v) throw new HttpError(500, `server missing ${k}`); return v; };

/** New-style keys arrive as SUPABASE_PUBLISHABLE_KEYS / SUPABASE_SECRET_KEYS (JSON map); legacy as SUPABASE_ANON_KEY / SUPABASE_SERVICE_ROLE_KEY. */
function key(newVar: string, legacyVar: string): string {
  const raw = Deno.env.get(newVar);
  if (raw) {
    try { const m = JSON.parse(raw); const v = typeof m === "string" ? m : (m.default ?? Object.values(m)[0]); if (v) return String(v); }
    catch { return raw; }
  }
  return env(legacyVar);
}

export const serviceKey = () => key("SUPABASE_SECRET_KEYS", "SUPABASE_SERVICE_ROLE_KEY");

/** The caller must be signed in and have the PM role. Returns their id, email and a service-role client. */
export async function requirePm(req: Request): Promise<{ userId: string; email: string | null; admin: SupabaseClient }> {
  const auth = req.headers.get("Authorization");
  if (!auth) throw new HttpError(401, "sign in first");
  const asUser = createClient(env("SUPABASE_URL"), key("SUPABASE_PUBLISHABLE_KEYS", "SUPABASE_ANON_KEY"), { global: { headers: { Authorization: auth } } });
  const { data: u, error } = await asUser.auth.getUser();
  if (error || !u.user) throw new HttpError(401, "session expired — sign in again");
  const { data: pm, error: e2 } = await asUser.rpc("is_pm");
  if (e2) throw new HttpError(500, e2.message);
  if (!pm) throw new HttpError(403, "only the PM can define strategies");
  const admin = createClient(env("SUPABASE_URL"), serviceKey(), { auth: { persistSession: false } });
  return { userId: u.user.id, email: u.user.email ?? null, admin };
}

/** Loads exactly the reference rows the checks need for this rule. */
export async function loadUniverse(admin: SupabaseClient, rule: Rule, indexUnderlyings: Record<string, string>, today: string) {
  const { data: loads } = await admin.from("reference_loads").select("item, ok").eq("session_day", today).like("item", "symbol_master:%");
  const loaded = !!loads?.length && loads.every((l) => l.ok);

  const names = rule.instrument?.underlyings ?? [];
  const conds = [rule.entry?.condition, rule.entry?.short_condition, rule.exit?.condition].filter(Boolean);
  const tickers = conds.flatMap((c) => refsIn(c!)).filter((r) => r.includes(":"));
  const rows: InstrumentRow[] = [];
  if (names.length) {
    const { data, error } = await admin.from("instruments")
      .select("symbol, exchange, type, underlying, expiry, strike, option_right, lot_size, in_ban")
      .in("underlying", names).limit(20000);
    if (error) throw new HttpError(500, error.message);
    rows.push(...(data as InstrumentRow[]));
  }
  if (tickers.length) {
    const { data } = await admin.from("instruments").select("symbol, exchange, type, underlying, expiry, strike, option_right, lot_size, in_ban").in("symbol", tickers);
    rows.push(...((data ?? []) as InstrumentRow[]));
  }
  const d: UniverseData = { loaded, rows, prices: {}, indexUnderlyings };
  if (rule.instrument?.universe === "fno_stocks") {
    const { data } = await admin.from("instruments").select("underlying").eq("type", "future").eq("exchange", "NSE").limit(5000);
    d.fnoStocks = new Set((data ?? []).map((r) => r.underlying as string).filter((u) => !(u in indexUnderlyings))).size;
  }
  const priceSymbols = [...new Set([...names.map((n) => spotSymbol(n, rule.instrument.exchange, d)), ...rows.filter((r) => r.type === "option").map((r) => r.symbol)])];
  for (let i = 0; i < priceSymbols.length; i += 500) {
    const { data } = await admin.from("last_prices").select("symbol, ltp").in("symbol", priceSymbols.slice(i, i + 500));
    for (const p of data ?? []) d.prices[p.symbol] = Number(p.ltp);
  }
  return buildUniverse(d);
}

export async function holidays(admin: SupabaseClient): Promise<Set<string>> {
  const { data } = await admin.from("trading_calendar").select("day").eq("is_holiday", true);
  return new Set((data ?? []).map((r) => r.day as string));
}
