// Deterministic clarity checks (spec: "the parser can be an LLM call; the checks must be deterministic code").
// Red = cannot be saved. Amber = filled from desk defaults or unverifiable; PM must confirm. Pass = clean.
import { Ajv2020, type ErrorObject } from "ajv/dist/2020.js";
import ruleSchema from "./schema/rule.schema.json" with { type: "json" };
import { type Cond, fnsIn, INDICATORS, numbersIn, refsIn, typecheckCond, type TypeIssue } from "./expr.ts";

export type Level = "red" | "amber";
export interface Finding { level: Level; code: string; path: string; message: string }
export interface CheckResult { status: "red" | "amber" | "pass"; findings: Finding[] }

export type InstrumentType = "equity" | "future" | "option";
export interface Leg { right: "CE" | "PE"; action: "buy" | "sell"; expiry: string; strike: { mode: string; value: number }; ratio: number }
export interface Rule {
  schema_version: 1; name: string;
  instrument: { type: InstrumentType; exchange: "NSE" | "BSE"; underlyings: string[]; product?: "intraday" | "delivery"; future_expiry?: string; legs?: Leg[] };
  side: "long" | "short" | "both"; regimes: string[];
  entry: { condition: Cond; evaluate: string; timeframe: string };
  exit: { target_pct?: number | null; stop_pct?: number | null; trailing_stop_pct?: number | null; target_inr?: number | null;
          stop_inr?: number | null; time_stop_min?: number | null; hold_days?: number | null; square_off?: string | null; condition?: Cond | null };
  size: { lots?: number; qty?: number; max_risk_inr: number; capital_inr?: number };
  limits: Record<string, number>;
  window: { entries: [string, string] };
  defaults_applied?: string[]; questions?: string[];
}

/** What the checks may know about today's market. Every method may return null = "not loaded" -> amber, never a guess. */
export interface Universe {
  underlying(name: string, type: InstrumentType, exchange: "NSE" | "BSE"): { exists: boolean; inBan?: boolean; lotSize?: number; price?: number } | null;
  tickerExists(ticker: string): boolean | null;
  optionPremium(underlying: string, exchange: "NSE" | "BSE", leg: Leg): number | null;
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
  const t = rule.instrument.type, ex = rule.instrument.exchange;
  const typed = numbersInText(ruleText);
  const defaults = new Set(rule.defaults_applied ?? []);

  // 1 — entry is measurable.
  const refs = new Set(["sym", "underlying", ...Object.keys(cfg.fyers.index_symbols)]);
  const issues: TypeIssue[] = [];
  typecheckCond(rule.entry.condition, "/entry/condition", { refs, isTicker: (s) => /^(NSE|BSE):[A-Z0-9&_-]+$/.test(s) }, issues);
  for (const i of issues) red("entry_measurable", i.path, i.message);

  const nums = numbersIn(rule.entry.condition);
  for (const n of [...nums.constants, ...nums.ints]) {
    if (!inText(n, typed)) red("entry_number_not_typed", "/entry/condition", `entry uses ${n}, which isn't in your text — state the number yourself`);
  }
  for (const tf of nums.tfs) {
    const k = parseInt(tf, 10);
    if (k > 1 && !inText(k, typed)) amber("entry_timeframe_inferred", "/entry/condition", `lookback ${tf} isn't in your text — confirm it`);
  }
  const vague = cfg.parser.vague_words.filter((w) => new RegExp(`\\b${w}\\b`, "i").test(ruleText));
  if (vague.length) amber("vague_words", "/rule_text", `your text uses "${vague.join('", "')}" — check the rule says exactly what you mean`);

  const fns = fnsIn(rule.entry.condition);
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
    typecheckCond(x.condition, "/exit/condition", { refs, isTicker: (s) => /^(NSE|BSE):[A-Z0-9&_-]+$/.test(s) }, xi);
    for (const i of xi) red("exit_measurable", i.path, i.message);
  }

  // Product / holding rules.
  const intraday = t !== "equity" || rule.instrument.product === "intraday";
  if (intraday && !x.square_off) red("square_off_missing", "/exit/square_off", "intraday positions need a square-off time");
  if (!intraday && x.square_off) red("delivery_square_off", "/exit/square_off", "delivery (swing) positions are not squared off intraday");
  if (x.hold_days && intraday && t === "equity") red("hold_days_intraday", "/exit/hold_days", "hold_days applies only to delivery");

  // 3 — stop x lot value <= max_risk_inr, at today's prices.
  checkRisk(rule, uni, red, amber);

  // 4 — every symbol and benchmark is in today's universe.
  for (const u of rule.instrument.underlyings) {
    const info = uni.underlying(u, t, ex);
    if (info === null) amber("universe_unverified", "/instrument/underlyings", `couldn't verify ${u} — reference data not loaded`);
    else if (!info.exists) red("not_in_universe", "/instrument/underlyings", `${u} has no ${t === "equity" ? "cash" : t} contract on ${ex}`);
    else if (info.inBan) amber("in_ban", "/instrument/underlyings", `${u} is in today's F&O ban list — it will be skipped while banned`);
  }
  for (const r of new Set([...refsIn(rule.entry.condition), ...(x.condition ? refsIn(x.condition) : [])])) {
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
  if (rule.side === "both")
    red("side_both", "/side", "one rule trades one direction — save a long bot and a short bot instead of 'both'");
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
  if (!rule.size.lots && !rule.size.qty) red("no_size", "/size", "no position size");
  if (!rule.size.capital_inr) red("no_capital", "/size/capital_inr", "set the capital for this strategy");

  // 6 — anything filled from desk defaults is amber.
  const LABEL: Record<string, string> = {
    "window.entries": "entry window", "exit.square_off": "square-off time", "size.max_risk_inr": "max risk per trade",
    "size.lots": "size (lots)", "regimes": "regimes", "side": "side", "entry.evaluate": "when to check the entry",
    "entry.timeframe": "bar timeframe", "instrument.product": "product", "instrument.future_expiry": "contract month",
  };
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
  const over: string[] = [], unknown: string[] = [];
  for (const u of ins.underlyings) {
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

function finish(findings: Finding[]): CheckResult {
  const status = findings.some((x) => x.level === "red") ? "red" : findings.length ? "amber" : "pass";
  return { status, findings };
}

export { INDICATORS };
