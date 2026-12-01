// Builder, parser plumbing (fake Claude), universe and session rules.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import YAML from "yaml";
import { buildRule, type ParseOutput, type Picked } from "./builder.ts";
import { checkRule } from "./checks.ts";
import { extractJson, outputErrors, parseRule, systemPrompt } from "./parser.ts";
import { effectiveSession } from "./session.ts";
import { buildUniverse, pickExpiry, type UniverseData } from "./universe.ts";

const cfg = YAML.parse(readFileSync(new URL("../../../config/desk.yaml", import.meta.url), "utf8"));

const blank = (): ParseOutput => ({
  name: null, side: null, regimes: null,
  entry: { condition: null, evaluate: null, timeframe: null },
  exit: { target_pct: null, stop_pct: null, trailing_stop_pct: null, target_inr: null, stop_inr: null, time_stop_min: null, hold_days: null, square_off: null, condition: null },
  size: { lots: null, qty: null, max_risk_inr: null }, window: { start: null, end: null },
  limits: {}, legs: null, product: null, future_expiry: null, questions: [],
});

const B2_TEXT = "If a stock lags its sector index by more than 0.8% over 15 min, go long 1 lot. Target 0.6%, stop 0.4%, close after 20 min.";
const b2Output = (): ParseOutput => ({
  ...blank(), name: "Laggard snapback", side: "long",
  entry: { condition: { op: "<=", left: { op: "-", left: { fn: "ret", args: [{ ref: "sym" }, { tf: "15m" }] },
           right: { fn: "ret", args: [{ fn: "sector_index", args: [{ ref: "sym" }] }, { tf: "15m" }] } }, right: { num: -0.8, unit: "pct" } },
           evaluate: "on_bar_close", timeframe: "1m" },
  exit: { ...blank().exit, target_pct: 0.6, stop_pct: 0.4, time_stop_min: 20 },
  size: { lots: 1, qty: null, max_risk_inr: null },
});
const fut: Picked = { type: "future", exchange: "NSE", underlyings: ["HDFCBANK"], future_expiry: "near", capital_inr: 500000 };

const data: UniverseData = {
  loaded: true, indexUnderlyings: cfg.fyers.index_underlyings,
  prices: { "NSE:HDFCBANK-EQ": 1700, "NSE:NIFTY50-INDEX": 26040, "NSE:NIFTY26D0826050CE": 110, "NSE:NIFTY26D0826050PE": 95 },
  rows: [
    { symbol: "NSE:HDFCBANK26DECFUT", exchange: "NSE", type: "future", underlying: "HDFCBANK", expiry: "2026-12-29", strike: null, option_right: null, lot_size: 550, in_ban: false },
    { symbol: "NSE:HDFCBANK27JANFUT", exchange: "NSE", type: "future", underlying: "HDFCBANK", expiry: "2027-01-27", strike: null, option_right: null, lot_size: 550, in_ban: false },
    ...[26000, 26050, 26100].flatMap((k) => (["CE", "PE"] as const).map((r) => ({
      symbol: `NSE:NIFTY26D08${k}${r}`, exchange: "NSE" as const, type: "option" as const, underlying: "NIFTY", expiry: "2026-12-08",
      strike: k, option_right: r, lot_size: 75, in_ban: false }))),
    { symbol: "NSE:NIFTY26DEC26050CE", exchange: "NSE", type: "option", underlying: "NIFTY", expiry: "2026-12-29", strike: 26050, option_right: "CE", lot_size: 75, in_ban: false },
  ],
};

test("builder: B2 with stated fields -> only window/limits/regimes etc. come from defaults (amber)", () => {
  const rule = buildRule(b2Output(), fut, cfg);
  assert.deepEqual(rule.regimes, ["bull", "neutral", "volatile"]);            // all regimes that allow long
  assert.ok(rule.defaults_applied!.includes("regimes") && rule.defaults_applied!.includes("window.entries"));
  assert.ok(!rule.defaults_applied!.includes("size.lots"));
  assert.equal(rule.exit.square_off, cfg.session.square_off_default);
  const r = checkRule(rule, B2_TEXT, cfg, buildUniverse(data));
  assert.equal(r.status, "amber", JSON.stringify(r.findings, null, 1));
  assert.ok(r.findings.every((f) => f.level === "amber"));
});

test("builder: no entry condition -> red question, not a crash", () => {
  const rule = buildRule({ ...blank(), questions: ["What does 'strong' mean?"] }, fut, cfg);
  const r = checkRule(rule, "buy when banks look strong", cfg, buildUniverse(data));
  assert.equal(r.status, "red");
  assert.ok(r.findings.some((f) => f.code === "unresolved" && /measurable entry/.test(f.message)));
});

test("builder: equity without a stated quantity is red, not defaulted", () => {
  const rule = buildRule(b2Output(), { type: "equity", exchange: "NSE", underlyings: ["HDFCBANK"], product: "intraday" }, cfg);
  assert.equal(rule.size.qty, undefined);
  assert.ok(checkRule(rule, B2_TEXT, cfg, buildUniverse(data)).findings.some((f) => f.code === "no_size"));
});

test("universe: lot size, spot price, ban and missing load", () => {
  const u = buildUniverse(data);
  assert.deepEqual(u.underlying("HDFCBANK", "future", "NSE"), { exists: true, inBan: false, lotSize: 550, price: 1700 });
  assert.equal(u.underlying("HDFCBANK", "option", "NSE")!.exists, false);
  assert.equal(buildUniverse({ ...data, loaded: false }).underlying("HDFCBANK", "future", "NSE"), null);
});

test("universe: ATM option premium from nearest weekly expiry; offset +1", () => {
  const u = buildUniverse(data);
  const leg = { right: "CE" as const, action: "sell" as const, expiry: "current_week", strike: { mode: "atm_offset", value: 0 }, ratio: 1 };
  assert.equal(u.optionPremium("NIFTY", "NSE", leg), 110);                 // spot 26040 -> ATM 26050
  assert.equal(u.optionPremium("NIFTY", "NSE", { ...leg, strike: { mode: "atm_offset", value: 1 } }), null); // 26100 CE has no price -> unverified
  assert.equal(u.optionPremium("NIFTY", "NSE", { ...leg, strike: { mode: "delta", value: 0.3 } }), null);
});

test("pickExpiry: weekly vs monthly", () => {
  const all = ["2026-12-08", "2026-12-15", "2026-12-29", "2027-01-05", "2027-01-27"];
  assert.equal(pickExpiry(all, "current_week"), "2026-12-08");
  assert.equal(pickExpiry(all, "next_week"), "2026-12-15");
  assert.equal(pickExpiry(all, "current_month"), "2026-12-29");
  assert.equal(pickExpiry(all, "next_month"), "2027-01-27");
});

test("session: before open -> today; after open -> next trading day, skipping weekend and holidays", () => {
  const ist = (s: string) => new Date(new Date(`${s}Z`).getTime() - 330 * 60_000);
  assert.equal(effectiveSession(new Set(), "09:15", ist("2026-12-01T08:00:00")), "2026-12-01");
  assert.equal(effectiveSession(new Set(), "09:15", ist("2026-12-01T10:00:00")), "2026-12-02");
  assert.equal(effectiveSession(new Set(), "09:15", ist("2026-12-04T16:00:00")), "2026-12-07");      // Fri -> Mon
  assert.equal(effectiveSession(new Set(["2026-12-07"]), "09:15", ist("2026-12-04T16:00:00")), "2026-12-08");
});

test("parser: extracts JSON from a fenced reply and validates it", () => {
  const o = extractJson("```json\n" + JSON.stringify(b2Output()) + "\n```");
  assert.deepEqual(outputErrors(o), []);
  assert.ok(outputErrors({ ...b2Output(), side: "sideways" }).length > 0);
});

test("parser: one repair round when the first reply is off-schema", async () => {
  const calls: unknown[] = [];
  const replies = ['{"name": "x"}', JSON.stringify(b2Output())];
  const fake = async (_url: string, init: RequestInit) => {
    calls.push(JSON.parse(String(init.body)));
    return new Response(JSON.stringify({ model: "test-model", content: [{ type: "text", text: replies[calls.length - 1] }] }), { status: 200 });
  };
  const r = await parseRule(fut, B2_TEXT, cfg, "k", fake);
  assert.equal(r.attempts, 2);
  assert.equal(r.output.exit.stop_pct, 0.4);
  const second = calls[1] as { messages: { role: string; content: string }[]; model: string };
  assert.equal(second.model, cfg.parser.model);
  assert.match(second.messages[2].content, /does not match/);
});

test("parser: system prompt lists every indicator and the never-invent rule", () => {
  const p = systemPrompt(cfg);
  for (const k of ["ret", "vwap", "orb_high", "iv", "sector_index"]) assert.ok(p.includes(`- ${k}(`));
  assert.match(p, /Never invent a number/);
});

test("builder: capital comes from the author, never from the text or a default", () => {
  assert.equal(buildRule(b2Output(), fut, cfg).size.capital_inr, 500000);
  assert.equal(buildRule(b2Output(), { ...fut, capital_inr: undefined }, cfg).size.capital_inr, undefined);
});
