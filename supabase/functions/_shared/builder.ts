// Turns the parser's output + what the PM picked in the Strategy tab + desk defaults into a Rule.
// Every field filled from a default is listed in defaults_applied, which the checks show as amber.
import type { Cond, Value } from "./expr.ts";
import type { InstrumentType, Leg, Rule } from "./checks.ts";

export interface Picked {
  type: InstrumentType;
  exchange: "NSE" | "BSE";
  underlyings: string[];
  universe?: "fno_stocks";        // scan every F&O stock instead of named underlyings
  product?: "intraday" | "delivery";
  future_expiry?: "near" | "next" | "far";
  legs?: Leg[];
  capital_inr?: number;           // entered by the strategy's author, never parsed or defaulted
}

/** What the parser returns. Every field is nullable: null means "not in the PM's text". */
export interface ParseOutput {
  name: string | null;
  side: "long" | "short" | "both" | null;
  regimes: string[] | null;
  entry: { condition: Cond | null; short_condition?: Cond | null; evaluate: "on_bar_close" | "on_tick" | null; timeframe: string | null;
           rank_by?: Value | null; record?: Record<string, Value> | null };
  exit: {
    target_pct: number | null; stop_pct: number | null; trailing_stop_pct: number | null;
    target_inr: number | null; stop_inr: number | null; time_stop_min: number | null;
    hold_days: number | null; square_off: string | null; condition: Cond | null;
  };
  size: { lots: number | null; qty: number | null; max_risk_inr: number | null; risk_per_trade_inr?: number | null; max_position_inr?: number | null };
  slippage_pct?: number | null;
  window: { start: string | null; end: string | null };
  limits: Record<string, number | boolean | null>;
  legs: Leg[] | null;
  product: "intraday" | "delivery" | null;
  future_expiry: "near" | "next" | "far" | null;
  questions: string[];
}

export interface BuilderConfig {
  session: { square_off_default: string };
  regimes: Record<string, { sides: string[] }>;
  bot_defaults: {
    side: "long" | "short" | "both"; evaluate: string; timeframe: string;
    window: { entries: [string, string] };
    size: { lots: number; max_risk_inr: number };
    limits: Record<string, number>;
  };
}

const LIMIT_KEYS = ["max_open_lots", "per_symbol_per_day", "cooldown_after_stop_min", "max_trades_day",
  "daily_loss_inr", "consecutive_losses", "consecutive_loss_pause_min"] as const;

export function buildRule(p: ParseOutput, picked: Picked, cfg: BuilderConfig): Rule {
  const d = cfg.bot_defaults;
  const defaults: string[] = [];
  const pick = <T>(v: T | null | undefined, dflt: T, path: string): T => {
    if (v !== null && v !== undefined) return v;
    defaults.push(path);
    return dflt;
  };

  const instrument: Rule["instrument"] = picked.universe
    ? { type: picked.type, exchange: picked.exchange, universe: picked.universe }
    : { type: picked.type, exchange: picked.exchange, underlyings: picked.underlyings };
  if (picked.type === "equity") instrument.product = picked.product ?? pick(p.product, "intraday", "instrument.product");
  if (picked.type === "future") instrument.future_expiry = picked.future_expiry ?? pick(p.future_expiry, "near", "instrument.future_expiry");
  if (picked.type === "option") {
    const legs = picked.legs?.length ? picked.legs : p.legs;
    if (legs?.length) instrument.legs = legs;
  }

  const side = pick(p.side, d.side, "side");
  const regimesForSide = Object.entries(cfg.regimes)
    .filter(([, r]) => (side === "both" ? r.sides.length > 0 : r.sides.includes(side))).map(([k]) => k);
  const regimes = pick(p.regimes?.length ? p.regimes : null, regimesForSide, "regimes");

  const questions = [...(p.questions ?? [])];
  if (!p.entry.condition) questions.push("I couldn't find a measurable entry condition in your text.");

  const intraday = picked.type !== "equity" || instrument.product === "intraday";
  const x = p.exit;
  const exit: Rule["exit"] = {
    target_pct: x.target_pct, stop_pct: x.stop_pct, trailing_stop_pct: x.trailing_stop_pct,
    target_inr: x.target_inr, stop_inr: x.stop_inr, time_stop_min: x.time_stop_min,
    hold_days: x.hold_days, condition: x.condition,
    square_off: intraday ? pick(x.square_off, cfg.session.square_off_default, "exit.square_off") : null,
  };

  const riskPer = p.size.risk_per_trade_inr ?? null;
  const size: Rule["size"] = { max_risk_inr: pick(p.size.max_risk_inr ?? riskPer, d.size.max_risk_inr, "size.max_risk_inr") };
  if (picked.capital_inr && picked.capital_inr > 0) size.capital_inr = picked.capital_inr;
  if (riskPer) size.risk_per_trade_inr = riskPer;
  if (p.size.max_position_inr) size.max_position_inr = p.size.max_position_inr;
  if (picked.type === "equity") { if (p.size.qty) size.qty = p.size.qty; }          // no default qty: stated, risk-sized or red
  else size.lots = pick(p.size.lots, d.size.lots, "size.lots");

  const limits: Record<string, number | boolean> = {};
  for (const k of LIMIT_KEYS) limits[k] = pick(p.limits?.[k] as number | null | undefined, d.limits[k], `limits.${k}`);
  for (const k of ["max_open_positions", "skip_results_day"] as const) {
    const v = p.limits?.[k];
    if (v !== null && v !== undefined) limits[k] = v;
  }

  const window: Rule["window"] = {
    entries: [pick(p.window.start, d.window.entries[0], "window.entries"),
              p.window.end ?? d.window.entries[1]],
  };
  if (p.window.start !== null && p.window.end === null) defaults.push("window.entries");

  return {
    schema_version: 1,
    name: (p.name ?? "").trim() || "Untitled strategy",
    instrument, side, regimes,
    entry: {
      condition: (p.entry.condition ?? null) as Cond,
      ...(p.entry.short_condition ? { short_condition: p.entry.short_condition } : {}),
      evaluate: pick(p.entry.evaluate, d.evaluate as "on_bar_close", "entry.evaluate"),
      timeframe: pick(p.entry.timeframe, d.timeframe, "entry.timeframe"),
      ...(p.entry.rank_by ? { rank_by: p.entry.rank_by } : {}),
      ...(p.entry.record && Object.keys(p.entry.record).length ? { record: p.entry.record } : {}),
    },
    exit, size, limits, window,
    ...(p.slippage_pct != null ? { slippage_pct: p.slippage_pct } : {}),
    defaults_applied: [...new Set(defaults)],
    questions,
  };
}
