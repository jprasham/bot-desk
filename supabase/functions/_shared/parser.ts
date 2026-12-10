// English -> ParseOutput via the Claude Messages API. The model only translates; it never decides
// whether a rule is acceptable — the deterministic checks do that afterwards.
import { Ajv2020, type ErrorObject } from "ajv/dist/2020.js";
import ruleSchema from "./schema/rule.schema.json" with { type: "json" };
import { INDICATORS } from "./expr.ts";
import type { ParseOutput, Picked } from "./builder.ts";

const N = (t: string) => ({ type: [t, "null"] });
const defs = (ruleSchema as Record<string, unknown>)["$defs"] as Record<string, unknown>;

/** Shape the parser must return. Same condition grammar as the rule schema. */
export const parseOutputSchema = {
  $schema: "https://json-schema.org/draft/2020-12/schema",
  type: "object", additionalProperties: false,
  required: ["name", "side", "regimes", "entry", "exit", "size", "window", "limits", "legs", "product", "future_expiry", "questions"],
  properties: {
    name: N("string"),
    side: { enum: ["long", "short", "both", null] },
    regimes: { anyOf: [{ type: "array", items: { enum: ["bull", "neutral", "bear", "volatile"] } }, { type: "null" }] },
    entry: { type: "object", additionalProperties: false, required: ["condition", "evaluate", "timeframe"],
      properties: { condition: { anyOf: [{ $ref: "#/$defs/cond" }, { type: "null" }] },
                    short_condition: { anyOf: [{ $ref: "#/$defs/cond" }, { type: "null" }] },
                    evaluate: { enum: ["on_bar_close", "on_tick", null] },
                    timeframe: { anyOf: [{ $ref: "#/$defs/tfstr" }, { type: "null" }] },
                    rank_by: { anyOf: [{ $ref: "#/$defs/value" }, { type: "null" }] },
                    record: { anyOf: [{ type: "object", additionalProperties: { $ref: "#/$defs/value" } }, { type: "null" }] } } },
    exit: { type: "object", additionalProperties: false,
      required: ["target_pct", "stop_pct", "trailing_stop_pct", "target_inr", "stop_inr", "time_stop_min", "hold_days", "square_off", "condition"],
      properties: { target_pct: N("number"), stop_pct: N("number"), trailing_stop_pct: N("number"), target_inr: N("number"),
                    stop_inr: N("number"), time_stop_min: N("integer"), hold_days: N("integer"),
                    square_off: { anyOf: [{ $ref: "#/$defs/hhmm" }, { type: "null" }] },
                    condition: { anyOf: [{ $ref: "#/$defs/cond" }, { type: "null" }] } } },
    size: { type: "object", additionalProperties: false, required: ["lots", "qty", "max_risk_inr"],
      properties: { lots: N("integer"), qty: N("integer"), max_risk_inr: N("number"), risk_per_trade_inr: N("number"), max_position_inr: N("number") } },
    slippage_pct: N("number"),
    window: { type: "object", additionalProperties: false, required: ["start", "end"],
      properties: { start: { anyOf: [{ $ref: "#/$defs/hhmm" }, { type: "null" }] }, end: { anyOf: [{ $ref: "#/$defs/hhmm" }, { type: "null" }] } } },
    limits: { type: "object", additionalProperties: { type: ["number", "boolean", "null"] } },
    legs: { anyOf: [{ type: "array", minItems: 1, maxItems: 4, items: { $ref: "#/$defs/leg" } }, { type: "null" }] },
    product: { enum: ["intraday", "delivery", null] },
    future_expiry: { enum: ["near", "next", "far", null] },
    questions: { type: "array", items: { type: "string" } },
  },
  $defs: defs,
};

const ajv = new Ajv2020({ allErrors: true, strict: false });
const validateOutput = ajv.compile(parseOutputSchema);

export interface ParserConfig {
  parser: { model: string; max_tokens: number };
  fyers: { index_symbols: Record<string, string> };
  bot_defaults: { limits: Record<string, number> };
}

export function systemPrompt(cfg: ParserConfig): string {
  const inds = Object.entries(INDICATORS)
    .map(([k, v]) => `- ${k}(${v.args.join(", ")}) -> ${v.returns}: ${v.desc}`).join("\n");
  const refs = ["sym (each traded instrument)", "underlying (spot of a future/option)", ...Object.keys(cfg.fyers.index_symbols)].join(", ");
  return `You translate a portfolio manager's plain-English trading rule into JSON for a paper-trading engine on Indian markets (NSE/BSE).
You only translate. You never improve, complete or second-guess the strategy.

Hard rules:
1. Never invent a number. If a threshold, size, stop, target, time or lookback is not in the text, use null (or leave it out of the condition) and add a short question to "questions".
2. Vague words ("strong", "big", "near", "sharp") are not measurable. Do not map them to a number; ask in "questions".
3. Output exactly one JSON object and nothing else — no prose, no code fences.

Condition grammar (entry.condition and exit.condition):
- logic: {"op":"and"|"or","args":[cond,cond,...]}, {"op":"not","arg":cond}
- compare: {"op":"<"|"<="|">"|">="|"crosses_above"|"crosses_below","left":value,"right":value}
- value: {"num":n,"unit":"pct"|"abs"} | {"fn":name,"args":[arg,...]} | {"op":"+"|"-"|"*"|"/","left":value,"right":value}
- arg: value | {"ref":symbol} | {"tf":"15m"} | {"int":n} | {"at":"HH:MM"} (a time of day, for chg_since)
- symbols for "ref": ${refs}, or an explicit ticker like "NSE:HDFCBANK-EQ".
- percentages are plain numbers with unit "pct" (0.8% -> {"num":0.8,"unit":"pct"}); every other constant uses "abs".
- "lags X by more than 0.8%" means ret(sym) - ret(X) <= -0.8. Keep the PM's magnitude; the sign follows the meaning.
- timeframes: 1m 3m 5m 15m 30m 1h 1d ...; "over 15 min" -> {"tf":"15m"}.

Indicators (the only functions allowed):
${inds}

Moves "since 9:45" use chg_since(x, {"at":"09:45"}); "Nifty move − sector move" is a "-" of two values. abs(value) is the size of a value.
Exit conditions may use at_entry(value) (that value when the trade was entered) and position_dir() (+1 long, -1 short); entries may not.
"Shrinks to half of the entry gap" = {"op":">=","left":{"op":"*","left":GAP,"right":{"fn":"position_dir","args":[]}},"right":{"op":"*","left":{"op":"*","left":{"fn":"at_entry","args":[GAP]},"right":{"fn":"position_dir","args":[]}},"right":{"num":0.5,"unit":"abs"}}}.
Long AND short in one rule: side "both"; entry.condition = the long entry, entry.short_condition = the short entry.
Ranking ("if more than N qualify, take the biggest X"): entry.rank_by = X (higher first), and limits.max_open_positions = N.
entry.record: named values to log at entry when the PM asks (e.g. {"nifty_move": ..., "sector_move": ...}).

Exit fields: target_pct / stop_pct / trailing_stop_pct are % moves from entry (for options: % of premium paid or received); *_inr are rupee P&L per trade; time_stop_min = minutes after entry; hold_days for delivery swings; square_off = "HH:MM" intraday exit time.
Size: lots for futures/options, qty (shares) for equities, max_risk_inr if the PM states a risk cap.
"Risk ₹X per trade, quantity = X ÷ (entry − stop)" -> size.risk_per_trade_inr = X; "maximum ₹Y in one stock" -> size.max_position_inr = Y. slippage_pct if the PM states slippage (0.05% -> 0.05).
Options legs (only if the text describes them and the picker did not): {"right":"CE"|"PE","action":"buy"|"sell","expiry":"current_week"|"next_week"|"current_month"|"next_month","strike":{"mode":"atm_offset"|"delta"|"premium"|"strike","value":n},"ratio":1}. "ATM" = atm_offset 0; "1 strike OTM call" = CE atm_offset 1; "1 strike OTM put" = PE atm_offset -1.
Limits (only if stated): ${Object.keys(cfg.bot_defaults.limits).join(", ")}, max_open_positions, skip_results_day (true when the PM says no trades on results day).
side: "long", "short", or "both" with a short_condition (a "both" without a separate short rule: use null and ask). regimes: subset of bull, neutral, bear, volatile — only if the PM names them.

Return this object (all keys required; null when not stated):
{"name","side","regimes","entry":{"condition","short_condition","evaluate","timeframe","rank_by","record"},"exit":{"target_pct","stop_pct","trailing_stop_pct","target_inr","stop_inr","time_stop_min","hold_days","square_off","condition"},"size":{"lots","qty","max_risk_inr","risk_per_trade_inr","max_position_inr"},"slippage_pct","window":{"start","end"},"limits":{},"legs","product","future_expiry","questions":[]}

Example — instrument: future on HDFCBANK. Text: "If a stock lags its sector index by more than 0.8% over 15 min, go long 1 lot. Target 0.6%, stop 0.4%, close after 20 min."
{"name":"Laggard snapback","side":"long","regimes":null,"entry":{"condition":{"op":"<=","left":{"op":"-","left":{"fn":"ret","args":[{"ref":"sym"},{"tf":"15m"}]},"right":{"fn":"ret","args":[{"fn":"sector_index","args":[{"ref":"sym"}]},{"tf":"15m"}]}},"right":{"num":-0.8,"unit":"pct"}},"evaluate":"on_bar_close","timeframe":"1m"},"exit":{"target_pct":0.6,"stop_pct":0.4,"trailing_stop_pct":null,"target_inr":null,"stop_inr":null,"time_stop_min":20,"hold_days":null,"square_off":null,"condition":null},"size":{"lots":1,"qty":null,"max_risk_inr":null},"window":{"start":null,"end":null},"limits":{},"legs":null,"product":null,"future_expiry":null,"questions":[]}`;
}

export function userPrompt(picked: Picked, ruleText: string): string {
  const what = picked.type === "equity" ? `equity (${picked.product ?? "product not chosen"})`
    : picked.type === "future" ? `future (${picked.future_expiry ?? "expiry not chosen"})`
    : `option${picked.legs?.length ? ` with legs ${JSON.stringify(picked.legs)}` : " (legs from the text)"}`;
  const on = picked.universe ? "every stock in the NSE F&O list (sym = each stock in turn)" : `underlyings: ${picked.underlyings.join(", ")}`;
  return `Instrument picked: ${what} on ${picked.exchange}, ${on}.\nRule text: """${ruleText}"""`;
}

/** First balanced {...} block in the reply. */
export function extractJson(text: string): unknown {
  const start = text.indexOf("{");
  if (start < 0) throw new Error("no JSON object in reply");
  let depth = 0, inStr = false, esc = false;
  for (let i = start; i < text.length; i++) {
    const c = text[i];
    if (inStr) { if (esc) esc = false; else if (c === "\\") esc = true; else if (c === '"') inStr = false; continue; }
    if (c === '"') inStr = true;
    else if (c === "{") depth++;
    else if (c === "}" && --depth === 0) return JSON.parse(text.slice(start, i + 1));
  }
  throw new Error("unterminated JSON object in reply");
}

export function outputErrors(o: unknown): string[] {
  return validateOutput(o) ? [] : (validateOutput.errors ?? []).map((e: ErrorObject) => `${e.instancePath || "/"} ${e.message}`);
}

type Msg = { role: "user" | "assistant"; content: string };
export type Fetch = (url: string, init: RequestInit) => Promise<Response>;

/** Calls Claude; one repair round if the reply doesn't match the schema. */
export async function parseRule(picked: Picked, ruleText: string, cfg: ParserConfig, apiKey: string, fetchFn: Fetch = fetch)
  : Promise<{ output: ParseOutput; model: string; attempts: number }> {
  const messages: Msg[] = [{ role: "user", content: userPrompt(picked, ruleText) }];
  for (let attempt = 1; attempt <= 2; attempt++) {
    const res = await fetchFn("https://api.anthropic.com/v1/messages", {
      method: "POST",
      headers: { "x-api-key": apiKey, "anthropic-version": "2023-06-01", "content-type": "application/json" },
      body: JSON.stringify({ model: cfg.parser.model, max_tokens: cfg.parser.max_tokens, system: systemPrompt(cfg), messages }),
    });
    if (!res.ok) throw new Error(`Claude API ${res.status}: ${(await res.text()).slice(0, 300)}`);
    const body = await res.json() as { content: { type: string; text?: string }[]; model: string };
    const text = body.content.filter((b) => b.type === "text").map((b) => b.text).join("");
    let out: unknown, errs: string[];
    try { out = extractJson(text); errs = outputErrors(out); } catch (e) { out = null; errs = [String(e)]; }
    if (!errs.length) return { output: out as ParseOutput, model: body.model, attempts: attempt };
    messages.push({ role: "assistant", content: text },
      { role: "user", content: `That JSON does not match the required shape:\n${errs.slice(0, 15).join("\n")}\nReturn the corrected JSON object only.` });
  }
  throw new Error("parser reply did not match the schema after a repair attempt");
}
