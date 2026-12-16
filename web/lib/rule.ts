// Display helpers for rules. Mirrors render() in supabase/functions/_shared/expr.ts.
export type Any = Record<string, unknown>;

const fmt = (n: number) => (Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/0$/, ""));

export function render(c: unknown): string {
  if (!c || typeof c !== "object") return "—";
  const o = c as Any;
  if ("num" in o) return o.unit === "pct" ? `${fmt(o.num as number)}%` : fmt(o.num as number);
  if ("ref" in o) return String(o.ref);
  if ("tf" in o) return String(o.tf);
  if ("int" in o) return String(o.int);
  if ("at" in o) return String(o.at);
  if ("fn" in o) return `${o.fn}(${(o.args as unknown[]).map(render).join(", ")})`;
  if (o.op === "and" || o.op === "or") return (o.args as Any[]).map((a) => ("args" in a ? `(${render(a)})` : render(a))).join(` ${o.op} `);
  if (o.op === "not") return `not (${render(o.arg)})`;
  const op = String(o.op).replace("crosses_above", "crosses above").replace("crosses_below", "crosses below");
  const side = (v: unknown) => {                       // bracket nested arithmetic so the order of work is visible
    const x = v as Any;
    return x && typeof x === "object" && ["+", "-", "*", "/"].includes(String(x.op)) && ["+", "-", "*", "/"].includes(String(o.op)) ? `(${render(x)})` : render(x);
  };
  return `${side(o.left)} ${op} ${side(o.right)}`;
}

export function exitSummary(x: Any): string {
  const parts: string[] = [];
  if (x.target_pct) parts.push(`target ${x.target_pct}%`);
  if (x.stop_pct) parts.push(`stop ${x.stop_pct}%`);
  if (x.trailing_stop_pct) parts.push(`trail ${x.trailing_stop_pct}%`);
  if (x.target_inr) parts.push(`target ₹${x.target_inr}`);
  if (x.stop_inr) parts.push(`stop ₹${x.stop_inr}`);
  if (x.time_stop_min) parts.push(`time stop ${x.time_stop_min} min`);
  if (x.hold_days) parts.push(`hold ${x.hold_days} days`);
  if (x.square_off) parts.push(`square-off ${x.square_off}`);
  if (x.condition) parts.push(`exit when ${render(x.condition)}`);
  return parts.join(" · ") || "—";
}

export function instrumentSummary(i: Any): string {
  const u = i.universe === "fno_stocks" ? "All F&O stocks" : ((i.underlyings as string[]) ?? []).join(", ");
  if (i.type === "equity") return `${u} · equity ${i.product} · ${i.exchange}`;
  if (i.type === "future") return `${u} · futures (${i.future_expiry}) · ${i.exchange}`;
  const legs = ((i.legs as Any[]) ?? []).map((l) => {
    const s = l.strike as Any;
    const k = s.mode === "atm_offset" ? (s.value === 0 ? "ATM" : `ATM${(s.value as number) > 0 ? "+" : ""}${s.value}`) : `${s.mode} ${s.value}`;
    return `${l.action} ${l.ratio}× ${k} ${l.right} (${String(l.expiry).replace("_", " ")})`;
  });
  return `${u} · options · ${legs.join(" + ") || "legs from text"} · ${i.exchange}`;
}

/** Entry lines: long/short when the rule trades both sides. */
export function entryLines(e: Any, side: string): [string, string][] {
  const out: [string, string][] = side === "both" && e.short_condition
    ? [["Long when", render(e.condition)], ["Short when", render(e.short_condition)]]
    : [[side === "short" ? "Short when" : "Long when", render(e.condition)]];
  if (e.rank_by) out.push(["Rank by", `${render(e.rank_by)} (highest first)`]);
  return out;
}

/** BOT 3 (rule.mode day_type): its rules in plain words, from the numbers the engine runs. */
export function dayTypeLines(d: Any, size: Any): [string, string][] {
  const r = (n: unknown) => `₹${Number(n).toLocaleString("en-IN")}`;
  const sg = (n: number) => (n > 0 ? `+${n}` : `${n}`.replace("-", "−"));
  const u = d.up as Any, dn = d.down as Any, n = d.neutral as Any;
  const tiers = (u.risk_tiers as Any[]).map((t) => `${r(t.risk_inr)} at Total ${sg(t.min_total as number)}+`).join(", ");
  return [
    ["Day type", `Nifty at ${d.base_time} vs yesterday's close: ≥ +${d.day_threshold_pct}% UP · ≤ −${d.day_threshold_pct}% DOWN · otherwise NEUTRAL (fixed for the day)`],
    ["Score", `Total = ${d.today_weight} × Today + Prior (evening, −3 to +4) · Today = market (UP +1, DOWN −1) + sector vs Nifty + stock vs sector (±${d.today_band_pct}% = ±1), moves from ${d.base_time}`],
    ["UP day", `buy if the stock beats its sector by ${u.min_stock_vs_sector_pct}%+, is up since ${d.base_time} and Total is ${sg(u.min_total as number)}+ · risk ${tiers} · ` +
      `max ${u.max_positions}, highest Total first · stop ${u.stop_pct}%, moved to entry once up ${u.breakeven_after_pct}%` +
      (u.exit_all_below_prev_close ? " · Nifty below yesterday's close: sell all, no new trades" : "")],
    ["DOWN day", `pairs in one sector: long the highest Total (beats sector by ${dn.min_stock_vs_sector_pct}%+), short the lowest (lags by ${dn.min_stock_vs_sector_pct}%+), ` +
      `Totals ${dn.min_total_gap}+ apart · ${r(dn.notional_per_side_inr)} a side · close both at −${r(dn.pair_stop_inr)}, or at ₹0 after +${r(dn.pair_profit_lock_inr)} · ` +
      `max ${dn.max_pairs} pairs, one per sector`],
    ["NEUTRAL day", `buy Prior ${sg(n.long_min_prior as number)}+ lagging its sector by ${n.min_gap_pct}%+ and ${n.min_off_extreme_pct}%+ off the day's low · ` +
      `short Prior ${sg(n.short_max_prior as number)} or less beating it by ${n.min_gap_pct}%+ and ${n.min_off_extreme_pct}%+ off the day's high · risk ${r(n.risk_inr)}, max ${n.max_positions} · ` +
      `stop ${n.stop_pct}% · target: the gap to the sector shrinks to ${Number(n.target_gap_fraction) === 0.5 ? "half" : `${Number(n.target_gap_fraction) * 100}%`} · ` +
      `Nifty ±${n.nifty_band_pct}% from ${d.base_time}: no new trades`],
    ["Size", `qty = risk ÷ (entry − stop), rounded down · max ${r(size.max_position_inr)} per stock`],
  ];
}

/** BOT 4 (rule.mode orb): its rules in plain words, from the numbers the engine runs. */
export function orbLines(r: Any): [string, string][] {
  const o = r.orb as Any, cap = Number((r.size as Any).capital_inr), ex = o.exclusions as Any;
  const rs = (n: number) => `₹${Math.round(n).toLocaleString("en-IN")}`;
  const pc = (p: unknown) => `${p}% (${rs((cap * Number(p)) / 100)})`;
  const w = o.windows as Any[];
  const [w0, w1] = (r.window as Any).entries as string[];
  return [
    ["Setup", `the longest of ${w.map((x) => x.days).join(", ")}-day windows whose high − low ≤ k × ATR(${o.atr_period}) of the ${o.atr_period} days before it ` +
      `(k ${w.map((x) => `${x.k} for ${x.days}d`).join(", ")}) · Resistance = window high, Support = window low · computed each evening`],
    ["Excluded", [ex.results_today && "results today", ex.results_prev_session && "results in the previous session",
      ex.corporate_action_sessions && `split / bonus / rights ex-date in the last ${ex.corporate_action_sessions} sessions`].filter(Boolean).join(" · ") +
      " · no results calendar or corporate actions: no entries that day"],
    [`At ${o.check_time}`, `candle 1 (${o.candle_minutes} min from the open) opens above Resistance by at most ${o.max_gap_atr} ATR · its range ≤ ${o.max_c1_range_atr} ATR · ` +
      `the next ${o.confirm_candles} candles close inside it`],
    ["Entry", `stop-buy at candle 1 high + ${o.trigger_tick}, filled at the first trade at or above it${o.market_filter ? " · Nifty above its open" : ""} · ` +
      `cancelled by a ${o.candle_minutes}-min close below candle 1 low or a touch of Support · ${w0}–${w1}, one per stock`],
    ["Exit", `stop = Support${o.breakeven_r ? `, moved to entry at +${o.breakeven_r}R` : ""} · target +${o.target_r}R · else ${(r.exit as Any).square_off} · ` +
      "logged STOP / TARGET / BREAKEVEN / TIME"],
    ["Size", `risk ${pc(o.risk_pct)} ÷ (entry − Support), rounded down · max ${pc(o.max_position_pct)} per stock, ${o.max_total_notional_pct}% of capital open · ` +
      `skip if the stop is more than ${o.max_stop_pct}% away`],
    ["Risk", `daily budget ${pc(o.loss_budget_pct)}: realized loss + open risk + new risk · kill switch at ${pc(o.kill_switch_pct)} realized · ` +
      `max ${o.max_positions} open, ${o.max_per_sector} per sector`],
  ];
}

export function sizeSummary(z: Any, stopPct?: unknown): string {
  const r = (n: unknown) => `₹${Number(n).toLocaleString("en-IN")}`;
  if (z.risk_per_trade_inr) return `risk ${r(z.risk_per_trade_inr)} per trade → qty = ${r(z.risk_per_trade_inr)} ÷ (${stopPct ?? "?"}% stop)` +
    (z.max_position_inr ? ` · max ${r(z.max_position_inr)} per stock` : "");
  return `${z.lots ? `${z.lots} lot(s)` : z.qty ? `${z.qty} shares` : "not stated"} · max risk ${r(z.max_risk_inr ?? 0)}`;
}

export const inr = (n: number | null | undefined, sign = true) =>
  n == null ? "—" : `${sign && n > 0 ? "+" : n < 0 ? "−" : ""}₹${Math.abs(Math.round(n)).toLocaleString("en-IN")}`;

export const tone = (n: number | null | undefined) => (n == null ? "" : n > 0 ? "up" : n < 0 ? "down" : "");

export const hhmm = (iso: string) =>
  new Date(iso).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });
