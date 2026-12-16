// Deterministic clarity checks (spec: "the parser can be an LLM call; the checks must be deterministic code").
// Red = cannot be saved. Amber = filled from desk defaults or unverifiable; PM must confirm. Pass = clean.
import { Ajv2020, type ErrorObject } from "ajv/dist/2020.js";
import ruleSchema from "./schema/rule.schema.json" with { type: "json" };
import { type Cond, fnsIn, INDICATORS, kindOf, numbersIn, refsIn, typecheckCond, type TypeIssue, type Value } from "./expr.ts";

export type Level = "red" | "amber";
export interface Finding { level: Level; code: string; path: string; message: string }
export interface CheckResult { status: "red" | "amber" | "pass"; findings: Finding[] }

export type InstrumentType = "equity" | "future" | "option";
export interface Leg { right: "CE" | "PE"; action: "buy" | "sell"; expiry: string; strike: { mode: string; value: number }; ratio: number }
export interface Rule {
  schema_version: 1; name: string;
  instrument: { type: InstrumentType; exchange: "NSE" | "BSE"; underlyings?: string[]; universe?: "fno_stocks";
                product?: "intraday" | "delivery"; future_expiry?: string; legs?: Leg[] };
  side: "long" | "short" | "both"; regimes: string[];
  entry: { condition: Cond; short_condition?: Cond | null; evaluate: string; timeframe: string; rank_by?: Value | null; record?: Record<string, Value> };
  exit: { target_pct?: number | null; stop_pct?: number | null; trailing_stop_pct?: number | null; target_inr?: number | null;
          stop_inr?: number | null; time_stop_min?: number | null; hold_days?: number | null; square_off?: string | null; condition?: Cond | null };
  size: { lots?: number; qty?: number; max_risk_inr: number; capital_inr?: number; risk_per_trade_inr?: number; max_position_inr?: number };
  limits: Record<string, number | boolean>;
  window: { entries: [string, string] };
  slippage_pct?: number | null;
  defaults_applied?: string[]; questions?: string[];
  mode?: "day_type" | "orb"; day_type?: DayTypeParams; orb?: OrbParams;
}

/** BOT 4 (rule.mode orb) — engine/botdesk/orb.py reads these; percentages are of size.capital_inr. */
export interface OrbParams {
  windows: { days: number; k: number }[]; atr_period: number; candle_minutes: number; check_time: string; confirm_candles: number;
  max_gap_atr: number; max_c1_range_atr: number; trigger_tick: number; market_filter: boolean; target_r: number; breakeven_r?: number;
  max_stop_pct: number; risk_pct: number; max_position_pct: number; max_total_notional_pct: number; loss_budget_pct: number;
  kill_switch_pct: number; max_positions: number; max_per_sector: number;
  exclusions: { results_today: boolean; results_prev_session: boolean; corporate_action_sessions: number };
}

/** BOT 3 (rule.mode day_type) — the engine module engine/botdesk/daytype.py reads these. */
export interface DayTypeParams {
  base_time: string; day_threshold_pct: number; today_band_pct: number; today_weight: number;
  up: { min_total: number; min_stock_vs_sector_pct: number; risk_tiers: { min_total: number; risk_inr: number }[];
        max_positions: number; stop_pct: number; breakeven_after_pct: number; exit_all_below_prev_close: boolean };
  down: { min_stock_vs_sector_pct: number; min_total_gap: number; notional_per_side_inr: number; pair_stop_inr: number;
          pair_profit_lock_inr: number; max_pairs: number };
  neutral: { long_min_prior: number; short_max_prior: number; min_gap_pct: number; min_off_extreme_pct: number; risk_inr: number;
             max_positions: number; stop_pct: number; target_gap_fraction: number; nifty_band_pct: number };
}

/** What the checks may know about today's market. Every method may return null = "not loaded" -> amber, never a guess. */
export interface Universe {
  underlying(name: string, type: InstrumentType, exchange: "NSE" | "BSE"): { exists: boolean; inBan?: boolean; lotSize?: number; price?: number } | null;
  tickerExists(ticker: string): boolean | null;
  optionPremium(underlying: string, exchange: "NSE" | "BSE", leg: Leg): number | null;
  /** How many stocks are in today's NSE F&O list (null = not loaded). */
  fnoStockCount(): number | null;
}

export interface DeskConfig {
  session: { market_open: string; market_close: string; square_off_default: string };
  regimes: Record<string, { sides: string[] }>;
  instruments: { option: { max_legs: number; short_legs_require_stop: boolean } };
  fyers: { index_symbols: Record<string, string> };
  parser: { vague_words: string[] };
}

const ajv = new Ajv2020({ allErrors: true, strict: false });
const validateSchema = ajv.compile(ruleSchema);

const toMin = (hhmm: string) => { const [h, m] = hhmm.split(":").map(Number); return h * 60 + m; };

/** Numbers the PM actually typed, as absolute values. */
export function numbersInText(text: string): number[] {
  return [...text.replace(/,(?=\d{2,3}\b)/g, "").matchAll(/\d+(?:\.\d+)?/g)].map((m) => Math.abs(parseFloat(m[0])));
}
const inText = (n: number, nums: number[]) => nums.some((t) => Math.abs(t - Math.abs(n)) < 1e-9);

export function checkRule(rule: Rule, ruleText: string, cfg: DeskConfig, uni: Universe): CheckResult {
  const f: Finding[] = [];
  const red = (code: string, path: string, message: string) => f.push({ level: "red", code, path, message });
  const amber = (code: string, path: string, message: string) => f.push({ level: "amber", code, path, message });

  // Parser questions first: they explain most structural gaps better than a schema error does.
  for (const q of rule.questions ?? []) red("unresolved", "/questions", q);

  // 0 — structure. Nothing else is meaningful if the shape is wrong.
  if (!validateSchema(rule)) {
    for (const e of (validateSchema.errors ?? []) as ErrorObject[]) red("schema", e.instancePath || "/", `${e.instancePath || "rule"} ${e.message}`);
    return finish(f);
  }
  if (rule.mode === "day_type") return checkDayType(rule, ruleText, cfg, uni, f);
  if (rule.mode === "orb") return checkOrb(rule, ruleText, cfg, uni, f);
  const t = rule.instrument.type, ex = rule.instrument.exchange;
  const typed = numbersInText(ruleText);
  const defaults = new Set(rule.defaults_applied ?? []);

  // 1 — entry is measurable.
  const refs = new Set(["sym", "underlying", ...Object.keys(cfg.fyers.index_symbols)]);
  const isTicker = (s: string) => /^(NSE|BSE):[A-Z0-9&_-]+$/.test(s);
  const issues: TypeIssue[] = [];
  const e = rule.entry;
  const entryParts: [string, Cond][] = [["/entry/condition", e.condition]];
  if (e.short_condition) entryParts.push(["/entry/short_condition", e.short_condition]);
  for (const [path, c] of entryParts) typecheckCond(c, path, { refs, isTicker }, issues);
  for (const [path, v] of [["/entry/rank_by", e.rank_by], ...Object.entries(e.record ?? {}).map(([k, v]) => [`/entry/record/${k}`, v])] as [string, Value | null | undefined][]) {
    if (!v) continue;
    const k = kindOf(v, path, { refs, isTicker }, issues);
    if (k === "series") issues.push({ path, message: "rank / record a value, not a symbol" });
  }
  for (const i of issues) red("entry_measurable", i.path, i.message);

  for (const [path, c] of [...entryParts, ...(e.rank_by ? [["/entry/rank_by", e.rank_by] as [string, Value]] : [])]) {
    const nums = numbersIn(c);
    for (const n of [...nums.constants, ...nums.ints]) {
      if (!inText(n, typed)) red("entry_number_not_typed", path, `entry uses ${n}, which isn't in your text — state the number yourself`);
    }
    for (const tf of nums.tfs) {
      const k = parseInt(tf, 10);
      if (k > 1 && !inText(k, typed)) amber("entry_timeframe_inferred", path, `lookback ${tf} isn't in your text — confirm it`);
    }
    for (const at of nums.ats) {
      const [h, m] = at.split(":").map(Number);
      const said = new RegExp(`\\b0?${h}[:.]${String(m).padStart(2, "0")}\\b|\\b${h > 12 ? h - 12 : h}[:.]${String(m).padStart(2, "0")}\\b`).test(ruleText);
      if (!said) red("entry_number_not_typed", path, `entry uses the time ${at}, which isn't in your text`);
    }
  }
  const vague = cfg.parser.vague_words.filter((w) => new RegExp(`\\b${w}\\b`, "i").test(ruleText));
  if (vague.length) amber("vague_words", "/rule_text", `your text uses "${vague.join('", "')}" — check the rule says exactly what you mean`);

  const fns = entryParts.flatMap(([, c]) => fnsIn(c));
  if (t !== "option" && fns.some((n) => n === "iv" || n === "delta")) red("entry_measurable", "/entry/condition", "iv/delta exist only for options");
  if (t === "equity" && fns.some((n) => n === "oi" || n === "oi_change_pct")) red("entry_measurable", "/entry/condition", "open interest exists only for futures and options");

  // 2 — an exit exists.
  const x = rule.exit;
  if (!x.stop_pct && !x.stop_inr && !x.time_stop_min && !x.trailing_stop_pct) red("no_exit", "/exit", "add a stop or a time stop");
  for (const k of ["target_pct", "stop_pct", "trailing_stop_pct", "target_inr", "stop_inr", "time_stop_min", "hold_days"] as const) {
    const v = x[k];
    if (v != null && !defaults.has(`exit.${k}`) && !inText(v, typed)) red("exit_number_not_typed", `/exit/${k}`, `${k} = ${v} isn't in your text`);
  }
  if (x.condition) {
    const xi: TypeIssue[] = [];
    typecheckCond(x.condition, "/exit/condition", { refs, isTicker, exit: true }, xi);
    for (const i of xi) red("exit_measurable", i.path, i.message);
    const xn = numbersIn(x.condition);
    for (const n of [...xn.constants, ...xn.ints]) {
      if (!inText(n, typed)) red("exit_number_not_typed", "/exit/condition", `exit uses ${n}, which isn't in your text`);
    }
  }

  // Product / holding rules.
  const intraday = t !== "equity" || rule.instrument.product === "intraday";
  if (intraday && !x.square_off) red("square_off_missing", "/exit/square_off", "intraday positions need a square-off time");
  if (!intraday && x.square_off) red("delivery_square_off", "/exit/square_off", "delivery (swing) positions are not squared off intraday");
  if (x.hold_days && intraday && t === "equity") red("hold_days_intraday", "/exit/hold_days", "hold_days applies only to delivery");

  // 3 — stop x lot value <= max_risk_inr, at today's prices.
  checkRisk(rule, uni, red, amber);

  // 4 — every symbol and benchmark is in today's universe.
  if (rule.instrument.universe) {
    if (t === "option") red("universe_type", "/instrument/universe", "a universe bot trades stocks or stock futures, not options");
    if (ex !== "NSE") red("universe_type", "/instrument/exchange", "the F&O list is NSE's");
    const n = uni.fnoStockCount();
    if (n === null) amber("universe_unverified", "/instrument/universe", "couldn't count today's F&O stocks — reference data not loaded");
    else if (n === 0) red("not_in_universe", "/instrument/universe", "today's F&O list is empty");
  }
  for (const u of rule.instrument.underlyings ?? []) {
    const info = uni.underlying(u, t, ex);
    if (info === null) amber("universe_unverified", "/instrument/underlyings", `couldn't verify ${u} — reference data not loaded`);
    else if (!info.exists) red("not_in_universe", "/instrument/underlyings", `${u} has no ${t === "equity" ? "cash" : t} contract on ${ex}`);
    else if (info.inBan) amber("in_ban", "/instrument/underlyings", `${u} is in today's F&O ban list — it will be skipped while banned`);
  }
  for (const r of new Set([...entryParts.flatMap(([, c]) => refsIn(c)), ...(x.condition ? refsIn(x.condition) : [])])) {
    if (refs.has(r)) continue;
    const ok = uni.tickerExists(r);
    if (ok === null) amber("universe_unverified", "/entry/condition", `couldn't verify ${r}`);
    else if (!ok) red("not_in_universe", "/entry/condition", `${r} is not a listed symbol`);
  }

  // 5 — window ends before square-off and inside market hours; side allowed by the regime map.
  const [w0, w1] = rule.window.entries;
  const open = toMin(cfg.session.market_open), close = toMin(cfg.session.market_close);
  if (toMin(w0) >= toMin(w1)) red("window_order", "/window/entries", "entry window starts after it ends");
  if (toMin(w0) < open || toMin(w1) > close) red("window_hours", "/window/entries", `entry window must sit inside ${cfg.session.market_open}–${cfg.session.market_close}`);
  if (x.square_off) {
    if (toMin(w1) >= toMin(x.square_off)) red("window_after_square_off", "/window/entries", `entries close at ${w1}, not before square-off ${x.square_off}`);
    if (toMin(x.square_off) > close) red("square_off_hours", "/exit/square_off", "square-off is after market close");
  }
  if (rule.side === "both" && !e.short_condition)
    red("side_both", "/side", "for 'both', give the long and the short entry conditions separately");
  if (rule.side !== "both" && e.short_condition)
    red("side_both", "/entry/short_condition", "a short entry condition needs side 'both'");
  for (const reg of rule.regimes) {
    const sides = cfg.regimes[reg]?.sides ?? [];
    const ok = rule.side === "both" ? sides.length > 0 : sides.includes(rule.side);
    if (!ok) red("regime_side", "/regimes", `${rule.side} trades are not allowed in a ${reg} regime`);
  }

  // Options structure.
  if (t === "option") {
    const legs = rule.instrument.legs ?? [];
    if (legs.length > cfg.instruments.option.max_legs) red("too_many_legs", "/instrument/legs", `at most ${cfg.instruments.option.max_legs} legs`);
    if (cfg.instruments.option.short_legs_require_stop && legs.some((l) => l.action === "sell") && !x.stop_pct && !x.stop_inr)
      red("short_option_no_stop", "/exit", "selling options needs a price stop (stop_pct or stop_inr), not just a time stop");
    legs.forEach((l, i) => {
      const p = `/instrument/legs/${i}/strike`;
      if (l.strike.mode === "delta" && !(l.strike.value > 0 && l.strike.value < 1)) red("strike", p, "delta must be between 0 and 1");
      if (l.strike.mode === "atm_offset" && !Number.isInteger(l.strike.value)) red("strike", p, "ATM offset is a whole number of strikes");
      if ((l.strike.mode === "premium" || l.strike.mode === "strike") && l.strike.value <= 0) red("strike", p, `${l.strike.mode} must be positive`);
      if (!defaults.has(`instrument.legs.${i}.strike`) && l.strike.mode !== "atm_offset" && !inText(l.strike.value, typed))
        red("strike_not_typed", p, `strike ${l.strike.mode} ${l.strike.value} isn't in your text`);
    });
  }
  if (t === "equity" && rule.size.lots) red("equity_lots", "/size", "cash equities are sized in quantity (qty), not lots");
  if (t !== "equity" && rule.size.qty) red("fno_qty", "/size", "F&O is sized in lots");
  const sz = rule.size;
  if (sz.risk_per_trade_inr || sz.max_position_inr) {
    if (t !== "equity") red("risk_sizing", "/size", "risk-based quantity is for cash equities; F&O is sized in lots");
    if (!x.stop_pct) red("risk_sizing", "/exit/stop_pct", "risk-based quantity needs a % stop to size against");
    if (sz.risk_per_trade_inr && sz.risk_per_trade_inr > sz.max_risk_inr)
      red("risk_cap", "/size/risk_per_trade_inr", `risk per trade ₹${sz.risk_per_trade_inr} is above max risk ₹${sz.max_risk_inr}`);
    for (const k of ["risk_per_trade_inr", "max_position_inr"] as const) {
      const v = sz[k];
      if (v != null && !inText(v, typed)) red("size_number_not_typed", `/size/${k}`, `${k} = ${v} isn't in your text`);
    }
  }
  if (!sz.lots && !sz.qty && !sz.risk_per_trade_inr) red("no_size", "/size", "no position size");
  if (!rule.size.capital_inr) red("no_capital", "/size/capital_inr", "set the capital for this strategy");

  // 6 — anything filled from desk defaults is amber.
  const LABEL: Record<string, string> = {
    "window.entries": "entry window", "exit.square_off": "square-off time", "size.max_risk_inr": "max risk per trade",
    "size.lots": "size (lots)", "regimes": "regimes", "side": "side", "entry.evaluate": "when to check the entry",
    "entry.timeframe": "bar timeframe", "instrument.product": "product", "instrument.future_expiry": "contract month",
  };
  if (rule.slippage_pct != null && !inText(rule.slippage_pct, typed))
    red("slippage_not_typed", "/slippage_pct", `slippage ${rule.slippage_pct}% isn't in your text`);
  const limitDefaults = [...defaults].filter((d) => d.startsWith("limits."));
  for (const d of defaults) {
    if (d.startsWith("limits.")) continue;
    amber("default_applied", `/${d.replaceAll(".", "/")}`, `${LABEL[d] ?? d} not in your text — desk default used`);
  }
  if (limitDefaults.length) {
    const vals = limitDefaults.map((d) => `${d.slice(7).replaceAll("_", " ")} ${rule.limits[d.slice(7)]}`).join(", ");
    amber("default_applied", "/limits", `${limitDefaults.length} risk limit(s) from desk defaults: ${vals}`);
  }

  return finish(f);
}

function checkRisk(rule: Rule, uni: Universe, red: (c: string, p: string, m: string) => void, amber: (c: string, p: string, m: string) => void) {
  const { exit: x, size, instrument: ins } = rule;
  const cap = size.max_risk_inr;
  if (x.stop_inr) {
    if (x.stop_inr > cap) red("risk_cap", "/exit/stop_inr", `stop of ₹${x.stop_inr} exceeds max risk ₹${cap}`);
    return;
  }
  if (!x.stop_pct) { amber("risk_unverified", "/size/max_risk_inr", "no price stop — risk per trade is bounded only by the time stop"); return; }
  if (size.risk_per_trade_inr) return;            // quantity is derived from the stop, so stop × size = risk per trade by construction
  const over: string[] = [], unknown: string[] = [];
  for (const u of ins.underlyings ?? []) {
    const info = uni.underlying(u, ins.type, ins.exchange);
    if (info === null) { unknown.push(u); continue; }
    if (!info.exists) continue; // reported by the universe check
    let loss: number | null = null;
    if (ins.type === "equity") loss = info.price != null ? info.price * (x.stop_pct / 100) * (size.qty ?? 0) : null;
    else if (ins.type === "future") loss = info.price != null && info.lotSize ? info.price * (x.stop_pct / 100) * info.lotSize * (size.lots ?? 0) : null;
    else {
      let sum = 0;
      for (const leg of ins.legs ?? []) {
        const prem = uni.optionPremium(u, ins.exchange, leg);
        if (prem == null || !info.lotSize) { sum = NaN; break; }
        sum += prem * (x.stop_pct / 100) * info.lotSize * (size.lots ?? 0) * leg.ratio;
      }
      loss = Number.isNaN(sum) ? null : sum;
    }
    if (loss == null) unknown.push(u);
    else if (loss > cap) over.push(`${u} ≈ ₹${Math.round(loss).toLocaleString("en-IN")}`);
  }
  if (over.length) red("risk_cap", "/exit/stop_pct", `stop × size exceeds ₹${cap.toLocaleString("en-IN")} for ${over.join(", ")}`);
  if (unknown.length) amber("risk_unverified", "/exit/stop_pct", `couldn't price ${unknown.join(", ")} — risk cap not verified`);
}

/** A day_type rule: fixed shape (F&O stocks, cash, intraday, long+short), so the checks are: every number is the
 *  PM's own, risk amounts fit max risk, the window closes before square-off, and today's F&O list exists. */
function checkDayType(rule: Rule, text: string, cfg: DeskConfig, uni: Universe, f: Finding[]): CheckResult {
  const red = (code: string, path: string, message: string) => f.push({ level: "red", code, path, message });
  const amber = (code: string, path: string, message: string) => f.push({ level: "amber", code, path, message });
  const d = rule.day_type!, ins = rule.instrument, x = rule.exit, sz = rule.size;
  const typed = numbersInText(text);
  if (ins.type !== "equity" || ins.exchange !== "NSE" || ins.universe !== "fno_stocks" || ins.product !== "intraday")
    red("day_type_instrument", "/instrument", "the Day-Type strategy trades NSE F&O stocks in cash, intraday");
  if (rule.side !== "both") red("day_type_side", "/side", "the Day-Type strategy buys and shorts — side 'both'");
  if (rule.entry.condition || rule.entry.short_condition) red("day_type_entry", "/entry", "entries come from day_type, not entry conditions");
  if (x.condition || x.stop_pct || x.stop_inr || x.target_pct || x.trailing_stop_pct)
    red("day_type_exit", "/exit", "stops and targets live in day_type; exit holds only the square-off");
  if (!x.square_off) red("square_off_missing", "/exit/square_off", "intraday positions need a square-off time");

  const nums: [string, number][] = [
    ["/day_type/day_threshold_pct", d.day_threshold_pct], ["/day_type/today_band_pct", d.today_band_pct], ["/day_type/today_weight", d.today_weight],
    ["/day_type/up/min_total", d.up.min_total], ["/day_type/up/min_stock_vs_sector_pct", d.up.min_stock_vs_sector_pct],
    ...d.up.risk_tiers.flatMap((t, i): [string, number][] => [[`/day_type/up/risk_tiers/${i}/min_total`, t.min_total], [`/day_type/up/risk_tiers/${i}/risk_inr`, t.risk_inr]]),
    ["/day_type/up/max_positions", d.up.max_positions], ["/day_type/up/stop_pct", d.up.stop_pct], ["/day_type/up/breakeven_after_pct", d.up.breakeven_after_pct],
    ["/day_type/down/min_stock_vs_sector_pct", d.down.min_stock_vs_sector_pct], ["/day_type/down/min_total_gap", d.down.min_total_gap],
    ["/day_type/down/notional_per_side_inr", d.down.notional_per_side_inr], ["/day_type/down/pair_stop_inr", d.down.pair_stop_inr],
    ["/day_type/down/pair_profit_lock_inr", d.down.pair_profit_lock_inr], ["/day_type/down/max_pairs", d.down.max_pairs],
    ["/day_type/neutral/long_min_prior", d.neutral.long_min_prior], ["/day_type/neutral/short_max_prior", d.neutral.short_max_prior],
    ["/day_type/neutral/min_gap_pct", d.neutral.min_gap_pct], ["/day_type/neutral/min_off_extreme_pct", d.neutral.min_off_extreme_pct],
    ["/day_type/neutral/risk_inr", d.neutral.risk_inr], ["/day_type/neutral/max_positions", d.neutral.max_positions],
    ["/day_type/neutral/stop_pct", d.neutral.stop_pct], ["/day_type/neutral/nifty_band_pct", d.neutral.nifty_band_pct],
    ["/size/capital_inr", sz.capital_inr ?? 0], ["/size/max_risk_inr", sz.max_risk_inr],
    ...(sz.max_position_inr ? [["/size/max_position_inr", sz.max_position_inr] as [string, number]] : []),
    ...Object.entries(rule.limits).filter(([, v]) => typeof v === "number").map(([k, v]): [string, number] => [`/limits/${k}`, v as number]),
    ...(rule.slippage_pct != null ? [["/slippage_pct", rule.slippage_pct] as [string, number]] : []),
  ];
  for (const [path, n] of nums) if (!inText(n, typed)) red("number_not_typed", path, `${path.split("/").pop()} = ${n} isn't in your text`);
  // "half" is how a PM writes 0.5 for the target
  if (!inText(d.neutral.target_gap_fraction, typed) && !(d.neutral.target_gap_fraction === 0.5 && /\bhalf\b/i.test(text)))
    red("number_not_typed", "/day_type/neutral/target_gap_fraction", `target_gap_fraction = ${d.neutral.target_gap_fraction} isn't in your text`);
  for (const [path, at] of [["/day_type/base_time", d.base_time], ["/window/entries", rule.window.entries[1]], ["/exit/square_off", x.square_off ?? ""]] as [string, string][]) {
    const [h, m] = at.split(":").map(Number);
    const mm = String(m).padStart(2, "0");
    if (at && !new RegExp(`\\b0?${h}[:.]${mm}\\b|\\b${h > 12 ? h - 12 : h}[:.]${mm}\\b`).test(text))
      red("number_not_typed", path, `the time ${at} isn't in your text`);
  }

  if (!sz.capital_inr) red("no_capital", "/size/capital_inr", "set the capital for this strategy");
  for (const [path, r] of [...d.up.risk_tiers.map((t, i) => [`/day_type/up/risk_tiers/${i}/risk_inr`, t.risk_inr] as [string, number]),
                           ["/day_type/neutral/risk_inr", d.neutral.risk_inr], ["/day_type/down/pair_stop_inr", d.down.pair_stop_inr]] as [string, number][])
    if (r > sz.max_risk_inr) red("risk_cap", path, `₹${r} is above max risk ₹${sz.max_risk_inr}`);
  const tiers = d.up.risk_tiers.map((t) => t.min_total);
  if (tiers.some((v, i) => i > 0 && v >= tiers[i - 1])) red("risk_tiers_order", "/day_type/up/risk_tiers", "list risk tiers from the highest Total down");
  if (Math.min(...tiers) > d.up.min_total) red("risk_tiers_gap", "/day_type/up/risk_tiers", "no risk tier for the lowest Total that can buy");

  const [w0, w1] = rule.window.entries;
  if (toMin(w0) >= toMin(w1)) red("window_order", "/window/entries", "entry window starts after it ends");
  if (toMin(w0) < toMin(cfg.session.market_open) || toMin(w1) > toMin(cfg.session.market_close))
    red("window_hours", "/window/entries", `entry window must sit inside ${cfg.session.market_open}–${cfg.session.market_close}`);
  if (toMin(w0) < toMin(d.base_time)) red("window_before_base", "/window/entries", `entries can't start before the ${d.base_time} day type`);
  if (x.square_off && toMin(w1) >= toMin(x.square_off)) red("window_after_square_off", "/window/entries", `entries close at ${w1}, not before square-off ${x.square_off}`);

  const n = uni.fnoStockCount();
  if (n === null) amber("universe_unverified", "/instrument/universe", "couldn't count today's F&O stocks — reference data not loaded");
  else if (n === 0) red("not_in_universe", "/instrument/universe", "today's F&O list is empty");
  // like any two-sided bot, the PM's regime decides which sides are open on the day (Bull: buys only — no pairs)
  for (const reg of rule.regimes) if (!(cfg.regimes[reg]?.sides ?? []).length) red("regime_side", "/regimes", `no trades are allowed in a ${reg} regime`);
  return finish(f);
}

/** An ORB rule: long-only F&O stocks in cash, intraday. Every number is the PM's own; the ₹ limits must be the PM's
 *  percentages of capital; the window opens at the opening-range check and closes before square-off. */
function checkOrb(rule: Rule, text: string, cfg: DeskConfig, uni: Universe, f: Finding[]): CheckResult {
  const red = (code: string, path: string, message: string) => f.push({ level: "red", code, path, message });
  const amber = (code: string, path: string, message: string) => f.push({ level: "amber", code, path, message });
  const o = rule.orb!, ins = rule.instrument, x = rule.exit, sz = rule.size, cap = sz.capital_inr ?? 0;
  const typed = numbersInText(text);
  if (ins.type !== "equity" || ins.exchange !== "NSE" || ins.universe !== "fno_stocks" || ins.product !== "intraday")
    red("orb_instrument", "/instrument", "ORB trades NSE F&O stocks in cash, intraday");
  if (rule.side !== "long") red("orb_side", "/side", "ORB is long only");
  if (rule.entry.condition || rule.entry.short_condition) red("orb_entry", "/entry", "entries come from orb, not entry conditions");
  if (x.condition || x.stop_pct || x.stop_inr || x.target_pct || x.trailing_stop_pct)
    red("orb_exit", "/exit", "stop and target live in orb; exit holds only the square-off");
  if (!x.square_off) red("square_off_missing", "/exit/square_off", "intraday positions need a square-off time");
  if (!cap) red("no_capital", "/size/capital_inr", "set the capital for this strategy");

  const nums: [string, number][] = [
    ...o.windows.flatMap((w, i): [string, number][] => [[`/orb/windows/${i}/days`, w.days], [`/orb/windows/${i}/k`, w.k]]),
    ["/orb/atr_period", o.atr_period], ["/orb/candle_minutes", o.candle_minutes], ["/orb/confirm_candles", o.confirm_candles],
    ["/orb/max_gap_atr", o.max_gap_atr], ["/orb/max_c1_range_atr", o.max_c1_range_atr], ["/orb/trigger_tick", o.trigger_tick],
    ["/orb/target_r", o.target_r], ...(o.breakeven_r ? [["/orb/breakeven_r", o.breakeven_r] as [string, number]] : []),
    ["/orb/max_stop_pct", o.max_stop_pct], ["/orb/risk_pct", o.risk_pct], ["/orb/max_position_pct", o.max_position_pct],
    ["/orb/max_total_notional_pct", o.max_total_notional_pct], ["/orb/loss_budget_pct", o.loss_budget_pct],
    ["/orb/kill_switch_pct", o.kill_switch_pct], ["/orb/max_positions", o.max_positions], ["/orb/max_per_sector", o.max_per_sector],
    ["/orb/exclusions/corporate_action_sessions", o.exclusions.corporate_action_sessions], ["/size/capital_inr", cap],
    ...(rule.limits.per_symbol_per_day ? [["/limits/per_symbol_per_day", rule.limits.per_symbol_per_day] as [string, number]] : []),
  ];
  for (const [path, n] of nums) if (!inText(n, typed)) red("number_not_typed", path, `${path.split("/").pop()} = ${n} isn't in your text`);
  for (const [path, at] of [["/orb/check_time", o.check_time], ["/window/entries/0", rule.window.entries[0]], ["/window/entries/1", rule.window.entries[1]],
                            ["/exit/square_off", x.square_off ?? ""]] as [string, string][]) {
    const [h, m] = at.split(":").map(Number);
    const mm = String(m).padStart(2, "0");
    if (at && !new RegExp(`\\b0?${h}[:.]${mm}\\b|\\b${h > 12 ? h - 12 : h}[:.]${mm}\\b`).test(text))
      red("number_not_typed", path, `the time ${at} isn't in your text`);
  }
  // ₹ limits are the PM's percentages of capital, worked out — they must match exactly
  for (const [path, inr, pct, what] of [["/size/max_risk_inr", sz.max_risk_inr, o.risk_pct, "risk per trade"],
                                        ["/size/max_position_inr", sz.max_position_inr ?? 0, o.max_position_pct, "position cap"],
                                        ["/limits/daily_loss_inr", rule.limits.daily_loss_inr, o.loss_budget_pct, "daily loss budget"]] as [string, number, number, string][])
    if (Math.abs(inr - (cap * pct) / 100) > 0.5) red("orb_pct_mismatch", path, `${what} ₹${inr} isn't ${pct}% of capital ₹${cap}`);
  if (o.kill_switch_pct >= o.loss_budget_pct) red("orb_kill_switch", "/orb/kill_switch_pct", "the kill switch should come before the daily loss budget");
  if (o.max_position_pct > o.max_total_notional_pct) red("orb_caps", "/orb/max_position_pct", "one position can't exceed the total notional cap");
  if (o.windows.some((w, i) => i > 0 && w.days >= o.windows[i - 1].days)) red("orb_windows", "/orb/windows", "list windows from the longest down");

  const [w0, w1] = rule.window.entries;
  const checkEnd = toMin(o.check_time);
  if (toMin(cfg.session.market_open) + o.candle_minutes * (o.confirm_candles + 1) !== checkEnd)
    red("orb_check_time", "/orb/check_time", `candle 1 + ${o.confirm_candles} candles of ${o.candle_minutes} min end at ${checkEnd} — check_time must match`);
  if (toMin(w0) < checkEnd) red("window_before_check", "/window/entries", `entries can't start before the ${o.check_time} check`);
  if (toMin(w0) >= toMin(w1)) red("window_order", "/window/entries", "entry window starts after it ends");
  if (x.square_off && toMin(w1) >= toMin(x.square_off)) red("window_after_square_off", "/window/entries", `entries close at ${w1}, not before square-off ${x.square_off}`);
  for (const reg of rule.regimes)
    if (!(cfg.regimes[reg]?.sides ?? []).includes("long")) red("regime_side", "/regimes", `a long-only bot can't trade in a ${reg} regime`);

  const n = uni.fnoStockCount();
  if (n === null) amber("universe_unverified", "/instrument/universe", "couldn't count today's F&O stocks — reference data not loaded");
  else if (n === 0) red("not_in_universe", "/instrument/universe", "today's F&O list is empty");
  return finish(f);
}

function finish(findings: Finding[]): CheckResult {
  const status = findings.some((x) => x.level === "red") ? "red" : findings.length ? "amber" : "pass";
  return { status, findings };
}

export { INDICATORS };
