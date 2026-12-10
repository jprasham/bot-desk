// Builds the checks' view of today's market from rows loaded out of Supabase.
// Missing data is reported as null ("not loaded"), which the checks turn into amber — never a guess.
import type { InstrumentType, Leg, Universe } from "./checks.ts";

export interface InstrumentRow {
  symbol: string; exchange: "NSE" | "BSE"; type: "equity" | "future" | "option" | "index";
  underlying: string | null; expiry: string | null; strike: number | null; option_right: "CE" | "PE" | null;
  lot_size: number | null; in_ban: boolean;
}
export interface UniverseData {
  loaded: boolean;                               // false when today's reference load hasn't run
  rows: InstrumentRow[];                         // rows for the rule's underlyings + explicit tickers
  prices: Record<string, number>;                // last_prices
  indexUnderlyings: Record<string, string>;      // NIFTY -> NSE:NIFTY50-INDEX
  fnoStocks?: number;                            // stock underlyings with NSE futures today (universe rules)
}

export function spotSymbol(name: string, exchange: "NSE" | "BSE", d: UniverseData): string {
  return d.indexUnderlyings[name] ?? `${exchange}:${name}-EQ`;
}

/** Expiries (ISO dates) for an underlying's contracts of one type, ascending. */
function expiries(rows: InstrumentRow[]): string[] {
  return [...new Set(rows.map((r) => r.expiry).filter((e): e is string => !!e))].sort();
}

export function pickExpiry(all: string[], which: string): string | null {
  if (!all.length) return null;
  const month = (e: string) => e.slice(0, 7);
  if (which === "current_week" || which === "near") return all[0];
  if (which === "next_week" || which === "next") return all[1] ?? null;
  if (which === "far") return all[2] ?? null;
  const months = [...new Set(all.map(month))];
  const target = which === "current_month" ? months[0] : months[1];
  if (!target) return null;
  return all.filter((e) => month(e) === target).at(-1) ?? null;   // monthly = last expiry of the month
}

export function buildUniverse(d: UniverseData): Universe {
  return {
    underlying(name, type: InstrumentType, exchange) {
      if (!d.loaded) return null;
      const rows = d.rows.filter((r) => r.underlying === name && r.exchange === exchange && r.type === type);
      if (!rows.length) return { exists: false };
      const nearest = expiries(rows)[0];
      const lotRow = type === "equity" ? null : rows.find((r) => r.expiry === nearest) ?? rows[0];
      const price = d.prices[spotSymbol(name, exchange, d)];
      return { exists: true, inBan: rows.some((r) => r.in_ban), lotSize: type === "equity" ? 1 : lotRow?.lot_size ?? undefined,
               price: price ?? undefined };
    },
    tickerExists(t) {
      if (!d.loaded) return null;
      return d.rows.some((r) => r.symbol === t) || Object.values(d.indexUnderlyings).includes(t);
    },
    fnoStockCount() {
      return d.loaded && d.fnoStocks !== undefined ? d.fnoStocks : null;
    },
    optionPremium(name, exchange, leg: Leg) {
      if (!d.loaded || leg.strike.mode !== "atm_offset") return null;   // delta/premium modes need the live chain
      const opts = d.rows.filter((r) => r.underlying === name && r.exchange === exchange && r.type === "option" && r.option_right === leg.right);
      const exp = pickExpiry(expiries(opts), leg.expiry);
      const spot = d.prices[spotSymbol(name, exchange, d)];
      if (!exp || spot == null) return null;
      const strikes = [...new Set(opts.filter((r) => r.expiry === exp).map((r) => Number(r.strike)))].sort((a, b) => a - b);
      if (!strikes.length) return null;
      const atm = strikes.reduce((b, s) => (Math.abs(s - spot) < Math.abs(b - spot) ? s : b));
      const k = strikes[strikes.indexOf(atm) + leg.strike.value];
      const row = opts.find((r) => r.expiry === exp && Number(r.strike) === k);
      return row ? d.prices[row.symbol] ?? null : null;
    },
  };
}
