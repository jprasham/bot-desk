import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import YAML from "yaml";
import { checkRule, type DeskConfig, type Rule, type Universe } from "./checks.ts";
import { render } from "./expr.ts";

const cfg = YAML.parse(readFileSync(new URL("../../../config/desk.yaml", import.meta.url), "utf8")) as DeskConfig;

// Test fixture only: a tiny fake reference set so the checks can be exercised offline.
const FIXTURE: Record<string, { price: number; lot: number; types: string[]; ban?: boolean }> = {
  HDFCBANK: { price: 1700, lot: 550, types: ["equity", "future", "option"] },
  RELIANCE: { price: 1250, lot: 500, types: ["equity", "future", "option"], ban: false },
  IDEA: { price: 8, lot: 70000, types: ["equity", "future", "option"], ban: true },
  NIFTY: { price: 26000, lot: 75, types: ["future", "option"] },
};
const uni: Universe = {
  underlying: (n, t) => { const r = FIXTURE[n]; return r ? { exists: r.types.includes(t), inBan: r.ban, lotSize: r.lot, price: r.price } : { exists: false }; },
  tickerExists: (s) => s === "NSE:HDFCBANK-EQ",
  optionPremium: () => 120,
  fnoStockCount: () => 219,
};
const blind: Universe = { underlying: () => null, tickerExists: () => null, optionPremium: () => null, fnoStockCount: () => null };

const LIMITS = { max_open_lots: 2, per_symbol_per_day: 1, cooldown_after_stop_min: 15, max_trades_day: 10, daily_loss_inr: 25000, consecutive_losses: 4, consecutive_loss_pause_min: 60 };

const B2_TEXT = "If a stock lags its sector index by more than 0.8% over 15 min, go long 1 lot. Target 0.6%, stop 0.4%, close after 20 min, square off 15:15, entries 09:30 to 14:45.";
function b2(): Rule {
  return {
    schema_version: 1, name: "Laggard Snapback",
    instrument: { type: "future", exchange: "NSE", underlyings: ["HDFCBANK"], future_expiry: "near" },
    side: "long", regimes: ["neutral"],
    entry: {
      evaluate: "on_bar_close", timeframe: "1m",
      condition: { op: "<=", left: { op: "-", left: { fn: "ret", args: [{ ref: "sym" }, { tf: "15m" }] },
                                       right: { fn: "ret", args: [{ fn: "sector_index", args: [{ ref: "sym" }] }, { tf: "15m" }] } },
                   right: { num: -0.8, unit: "pct" } },
    },
    exit: { target_pct: 0.6, stop_pct: 0.4, time_stop_min: 20, square_off: "15:15" },
    size: { lots: 1, max_risk_inr: 10000, capital_inr: 500000 },
    limits: { ...LIMITS }, window: { entries: ["09:30", "14:45"] }, defaults_applied: [], questions: [],
  };
}
const codes = (r: ReturnType<typeof checkRule>) => r.findings.map((f) => `${f.level}:${f.code}`);

test("B2 from the spec, fully stated -> pass", () => {
  const r = checkRule(b2(), B2_TEXT, cfg, uni);
  assert.equal(r.status, "pass", JSON.stringify(r.findings, null, 1));
});

test("renders the condition the way the spec writes it", () => {
  assert.equal(render(b2().entry.condition), "ret(sym, 15m) - ret(sector_index(sym), 15m) <= -0.8%");
});

test("spec acceptance: 'buy when banks look strong' is refused with red flags", () => {
  const rule = b2();
  rule.entry.condition = { op: ">", left: { fn: "ret", args: [{ ref: "sym" }, { tf: "15m" }] }, right: { num: 0.5, unit: "pct" } };
  rule.questions = ["What measures 'strong' — a % move, over what period?"];
  const r = checkRule(rule, "buy when banks look strong", cfg, uni);
  assert.equal(r.status, "red");
  assert.ok(codes(r).includes("red:unresolved"));
  assert.ok(codes(r).includes("red:entry_number_not_typed"));
  assert.ok(codes(r).includes("amber:vague_words"));
});

test("unit mismatch: price compared with a percent -> red", () => {
  const rule = b2();
  rule.entry.condition = { op: ">", left: { fn: "ltp", args: [{ ref: "sym" }] }, right: { num: 0.8, unit: "pct" } };
  assert.ok(codes(checkRule(rule, B2_TEXT, cfg, uni)).includes("red:entry_measurable"));
});

test("unknown indicator -> red", () => {
  const rule = b2();
  rule.entry.condition = { op: ">", left: { fn: "supertrend", args: [{ ref: "sym" }] }, right: { fn: "ltp", args: [{ ref: "sym" }] } };
  assert.ok(codes(checkRule(rule, B2_TEXT, cfg, uni)).includes("red:entry_measurable"));
});

test("no stop and no time stop -> red", () => {
  const rule = b2();
  rule.exit = { target_pct: 0.6, square_off: "15:15" };
  assert.ok(codes(checkRule(rule, B2_TEXT, cfg, uni)).includes("red:no_exit"));
});

test("exit number the PM never typed -> red", () => {
  const rule = b2();
  rule.exit.stop_pct = 0.5;
  assert.ok(codes(checkRule(rule, B2_TEXT, cfg, uni)).includes("red:exit_number_not_typed"));
});

test("stop x lot value above max risk -> red with the rupee figure", () => {
  const rule = b2();
  rule.size.lots = 5;
  const r = checkRule(rule, B2_TEXT.replace("1 lot", "5 lots"), cfg, uni);
  const f = r.findings.find((x) => x.code === "risk_cap");
  assert.ok(f && f.level === "red" && f.message.includes("18,700"), JSON.stringify(r.findings));
});

test("reference data not loaded -> amber, never a guess", () => {
  const r = checkRule(b2(), B2_TEXT, cfg, blind);
  assert.equal(r.status, "amber");
  assert.ok(codes(r).includes("amber:universe_unverified") && codes(r).includes("amber:risk_unverified"));
});

test("stock in F&O ban -> amber", () => {
  const rule = b2();
  rule.instrument.underlyings = ["IDEA"];
  rule.size.max_risk_inr = 1e9;
  assert.ok(codes(checkRule(rule, B2_TEXT, cfg, uni)).includes("amber:in_ban"));
});

test("entries open after square-off -> red", () => {
  const rule = b2();
  rule.window.entries = ["09:30", "15:20"];
  assert.ok(codes(checkRule(rule, B2_TEXT, cfg, uni)).includes("red:window_after_square_off"));
});

test("long bot on the bear roster -> red", () => {
  const rule = b2();
  rule.regimes = ["bear"];
  assert.ok(codes(checkRule(rule, B2_TEXT, cfg, uni)).includes("red:regime_side"));
});

test("fields from desk defaults -> amber", () => {
  const rule = b2();
  rule.defaults_applied = ["window.entries", "limits.max_trades_day"];
  const r = checkRule(rule, B2_TEXT, cfg, uni);
  assert.equal(r.status, "amber");
  assert.equal(r.findings.filter((f) => f.code === "default_applied").length, 2);
});

const STRADDLE_TEXT = "Sell the ATM NIFTY straddle current week when India VIX is below 13, 1 lot, close after 90 min, square off 15:15, entries 09:30 to 14:45.";
function straddle(): Rule {
  return {
    schema_version: 1, name: "VIX Straddle",
    instrument: { type: "option", exchange: "NSE", underlyings: ["NIFTY"], legs: [
      { right: "CE", action: "sell", expiry: "current_week", strike: { mode: "atm_offset", value: 0 }, ratio: 1 },
      { right: "PE", action: "sell", expiry: "current_week", strike: { mode: "atm_offset", value: 0 }, ratio: 1 }] },
    side: "short", regimes: ["neutral"],
    entry: { evaluate: "on_bar_close", timeframe: "1m",
             condition: { op: "<", left: { fn: "ltp", args: [{ ref: "india_vix" }] }, right: { num: 13, unit: "abs" } } },
    exit: { time_stop_min: 90, square_off: "15:15" },
    size: { lots: 1, max_risk_inr: 10000, capital_inr: 500000 }, limits: { ...LIMITS }, window: { entries: ["09:30", "14:45"] },
  };
}

test("short options with only a time stop -> red", () => {
  const r = checkRule(straddle(), STRADDLE_TEXT, cfg, uni);
  assert.ok(codes(r).includes("red:short_option_no_stop"), JSON.stringify(r.findings));
});

test("short straddle with a typed premium stop inside the risk cap -> pass", () => {
  const rule = straddle();
  rule.exit.stop_pct = 30;
  const r = checkRule(rule, STRADDLE_TEXT + " Stop 30% of premium.", cfg, uni);
  assert.equal(r.status, "pass", JSON.stringify(r.findings, null, 1)); // 120 x 30% x 75 x 2 legs = 5,400
});

test("option without legs fails the schema -> red", () => {
  const rule = straddle();
  delete rule.instrument.legs;
  assert.ok(codes(checkRule(rule, STRADDLE_TEXT, cfg, uni)).includes("red:schema"));
});

test("iv on a futures bot -> red", () => {
  const rule = b2();
  rule.entry.condition = { op: ">", left: { fn: "iv", args: [{ ref: "sym" }] }, right: { num: 0.8, unit: "pct" } };
  assert.ok(codes(checkRule(rule, B2_TEXT, cfg, uni)).includes("red:entry_measurable"));
});

const SWING_TEXT = "Buy 10 shares of RELIANCE when the 20 day EMA crosses above the 50 day EMA, stop 5%, hold 10 days.";
function swing(): Rule {
  return {
    schema_version: 1, name: "EMA Cross Swing",
    instrument: { type: "equity", exchange: "NSE", underlyings: ["RELIANCE"], product: "delivery" },
    side: "long", regimes: ["bull"],
    entry: { evaluate: "on_bar_close", timeframe: "1d",
             condition: { op: "crosses_above", left: { fn: "ema", args: [{ ref: "sym" }, { int: 20 }, { tf: "1d" }] },
                          right: { fn: "ema", args: [{ ref: "sym" }, { int: 50 }, { tf: "1d" }] } } },
    exit: { stop_pct: 5, hold_days: 10, square_off: null },
    size: { qty: 10, max_risk_inr: 10000, capital_inr: 500000 }, limits: { ...LIMITS }, window: { entries: ["09:30", "15:15"] },
  };
}

test("equity delivery swing, fully stated -> pass", () => {
  const r = checkRule(swing(), SWING_TEXT, cfg, uni);
  assert.equal(r.status, "pass", JSON.stringify(r.findings, null, 1));
});

test("delivery with a square-off, or equity sized in lots -> red", () => {
  const a = swing(); a.exit.square_off = "15:15";
  assert.ok(codes(checkRule(a, SWING_TEXT, cfg, uni)).includes("red:delivery_square_off"));
  const b = swing(); b.size = { lots: 1, max_risk_inr: 10000 };
  assert.ok(codes(checkRule(b, SWING_TEXT, cfg, uni)).includes("red:equity_lots"));
});

test("explicit ticker in a condition must exist", () => {
  const rule = swing();
  rule.entry.condition = { op: ">", left: { fn: "day_ret", args: [{ ref: "NSE:NOSUCH-EQ" }] }, right: { num: 5, unit: "pct" } };
  assert.ok(codes(checkRule(rule, SWING_TEXT, cfg, uni)).includes("red:not_in_universe"));
});

test("strategy without its own capital -> red", () => {
  const rule = b2();
  delete rule.size.capital_inr;
  assert.ok(codes(checkRule(rule, B2_TEXT, cfg, uni)).includes("red:no_capital"));
});

// ---------------------------------------------------------------- universe bots in strategies/*.yaml
const strategy = (slug: string) =>
  YAML.parse(readFileSync(new URL(`../../../strategies/${slug}.yaml`, import.meta.url), "utf8")) as { rule: Rule; rule_text: string };

test("both PM bots pass the checks (Relative Strength: only the note on 'strong'/'weak')", () => {
  const rs = strategy("relative_strength");
  assert.deepEqual(checkRule(rs.rule, rs.rule_text, cfg, uni).findings.map((f) => f.code), ["vague_words"]);
  const rv = strategy("reversal");
  assert.equal(checkRule(rv.rule, rv.rule_text, cfg, uni).status, "pass");
});

test("universe rule without the F&O list loaded is amber, never red", () => {
  const { rule, rule_text } = strategy("reversal");
  const r = checkRule(rule, rule_text, cfg, blind);
  assert.ok(r.findings.some((f) => f.code === "universe_unverified"));
  assert.ok(!r.findings.some((f) => f.level === "red"));
});

test("'both' needs a short condition; exit-only functions are refused in entries; numbers must be typed", () => {
  const { rule, rule_text } = strategy("reversal");
  const noShort = structuredClone(rule); noShort.entry.short_condition = null;
  assert.ok(checkRule(noShort, rule_text, cfg, uni).findings.some((f) => f.code === "side_both"));
  const exitFnInEntry = structuredClone(rule);
  exitFnInEntry.entry.condition = { op: ">", left: { fn: "position_dir", args: [] }, right: { num: 0, unit: "abs" } };
  assert.ok(checkRule(exitFnInEntry, rule_text, cfg, uni).findings.some((f) => f.code === "entry_measurable" && /exit condition/.test(f.message)));
  const untyped = structuredClone(rule); untyped.size.max_position_inr = 250000;
  assert.ok(checkRule(untyped, rule_text, cfg, uni).findings.some((f) => f.code === "size_number_not_typed"));
  const wrongTime = structuredClone(rule);
  wrongTime.entry.rank_by = { fn: "abs", args: [{ fn: "chg_since", args: [{ ref: "sym" }, { at: "10:15" }] }] };
  assert.ok(checkRule(wrongTime, rule_text, cfg, uni).findings.some((f) => /10:15/.test(f.message)));
});
