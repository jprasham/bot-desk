// Expression tree for entry/exit conditions: type checking, rendering and number extraction.
// Pure TypeScript, no runtime deps — runs in Deno (edge functions), Node (tests) and the browser.
import indicatorsJson from "./schema/indicators.json" with { type: "json" };

export type Kind = "price" | "pct" | "ratio" | "volume" | "oi" | "count" | "series";
export type ArgKind = "series" | "tf" | "int" | "at" | "value";

export type Num = { num: number; unit: "pct" | "abs" };
export type Fn = { fn: string; args: Arg[] };
export type Arith = { op: "+" | "-" | "*" | "/"; left: Value; right: Value };
export type Value = Num | Fn | Arith;
export type Arg = Value | { ref: string } | { tf: string } | { int: number } | { at: string };
export type Cond =
  | { op: "and" | "or"; args: Cond[] }
  | { op: "not"; arg: Cond }
  | { op: "<" | "<=" | ">" | ">=" | "crosses_above" | "crosses_below"; left: Value; right: Value };

export interface Indicator { args: ArgKind[]; returns: Kind | "same" | "sign"; desc: string }
export const INDICATORS: Record<string, Indicator> = Object.fromEntries(
  Object.entries(indicatorsJson as Record<string, unknown>).filter(([k]) => !k.startsWith("_")),
) as Record<string, Indicator>;

export interface TypeIssue { path: string; message: string }
export interface WalkCtx { refs: Set<string>; isTicker: (s: string) => boolean; exit?: boolean }

/** Functions that only mean something once a trade is open. */
export const EXIT_ONLY = new Set(["at_entry", "position_dir"]);

const isNum = (v: unknown): v is Num => typeof v === "object" && v !== null && "num" in v;
const isFn = (v: unknown): v is Fn => typeof v === "object" && v !== null && "fn" in v;
const isRef = (v: unknown): v is { ref: string } => typeof v === "object" && v !== null && "ref" in v;
const isTf = (v: unknown): v is { tf: string } => typeof v === "object" && v !== null && "tf" in v;
const isInt = (v: unknown): v is { int: number } => typeof v === "object" && v !== null && "int" in v;
const isAt = (v: unknown): v is { at: string } => typeof v === "object" && v !== null && "at" in v;

const ABS_KINDS: Kind[] = ["price", "ratio", "volume", "oi", "count"];

/** Kind of a value, or null with issues recorded. Num constants are "flexible" and adopt the other side's kind. */
export function kindOf(v: Value, path: string, ctx: WalkCtx, issues: TypeIssue[]): Kind | "num_pct" | "num_abs" | null {
  if (isNum(v)) return v.unit === "pct" ? "num_pct" : "num_abs";
  if (isFn(v)) {
    const ind = INDICATORS[v.fn];
    if (!ind) { issues.push({ path, message: `"${v.fn}" is not a known indicator` }); return null; }
    if (EXIT_ONLY.has(v.fn) && !ctx.exit) issues.push({ path, message: `${v.fn} works only in an exit condition` });
    if (v.args.length !== ind.args.length) {
      issues.push({ path, message: `${v.fn} takes ${ind.args.length} argument(s) (${ind.args.join(", ")}), got ${v.args.length}` });
      return ind.returns === "same" || ind.returns === "sign" ? null : ind.returns;
    }
    v.args.forEach((a, i) => checkArg(a, ind.args[i], `${path}.args[${i}]`, v.fn, ctx, issues));
    if (ind.returns === "sign") return "num_abs";            // +1 / -1: scales like a plain number
    if (ind.returns === "same") {
      const inner = v.args[0];
      return isNum(inner) || isFn(inner) || (typeof inner === "object" && inner !== null && "op" in inner)
        ? kindOf(inner as Value, `${path}.args[0]`, { ...ctx }, []) : null;
    }
    return ind.returns;
  }
  const l = kindOf(v.left, `${path}.left`, ctx, issues);
  const r = kindOf(v.right, `${path}.right`, ctx, issues);
  if (l === null || r === null) return null;
  return combine(v.op, l, r, path, issues);
}

function checkArg(a: Arg, want: ArgKind, path: string, fn: string, ctx: WalkCtx, issues: TypeIssue[]) {
  if (want === "tf") { if (!isTf(a)) issues.push({ path, message: `${fn}: expected a timeframe like 15m` }); return; }
  if (want === "int") { if (!isInt(a)) issues.push({ path, message: `${fn}: expected a whole number` }); return; }
  if (want === "at") { if (!isAt(a)) issues.push({ path, message: `${fn}: expected a time of day like 09:45` }); return; }
  if (want === "value") {
    if (isRef(a) || isTf(a) || isInt(a) || isAt(a)) issues.push({ path, message: `${fn}: expected a value` });
    else kindOf(a as Value, path, ctx, issues);
    return;
  }
  // series
  if (isRef(a)) {
    if (!ctx.refs.has(a.ref) && !ctx.isTicker(a.ref)) issues.push({ path, message: `"${a.ref}" is not a known symbol or reference` });
    return;
  }
  if (isFn(a) && INDICATORS[a.fn]?.returns === "series") { kindOf(a, path, ctx, issues); return; }
  issues.push({ path, message: `${fn}: expected a symbol (sym, underlying, an index or a ticker)` });
}

function combine(op: Arith["op"], l: ReturnType<typeof kindOf>, r: ReturnType<typeof kindOf>, path: string, issues: TypeIssue[]) {
  const concrete = (k: typeof l) => (k === "num_pct" ? "pct" : k === "num_abs" ? null : k);
  if (op === "+" || op === "-") {
    const kl = concrete(l), kr = concrete(r);
    if (kl && kr && kl !== kr) { issues.push({ path, message: `can't ${op === "+" ? "add" : "subtract"} ${kr} ${op === "+" ? "to" : "from"} ${kl}` }); return null; }
    if (kl && unitClash(kl, r)) { issues.push({ path, message: `can't mix ${kl} with a ${r === "num_pct" ? "%" : "plain number"}` }); return null; }
    if (kr && unitClash(kr, l)) { issues.push({ path, message: `can't mix ${kr} with a ${l === "num_pct" ? "%" : "plain number"}` }); return null; }
    return kl ?? kr ?? l;
  }
  // * and /
  if (l === "num_abs") return r;
  if (r === "num_abs") return l;
  if (op === "/" && l === r && l !== null && l !== "series") return "ratio";
  issues.push({ path, message: `can't ${op === "*" ? "multiply" : "divide"} ${l} by ${r}` });
  return null;
}

function unitClash(kind: Kind, other: ReturnType<typeof kindOf>) {
  if (other === "num_pct") return kind !== "pct";
  if (other === "num_abs") return !ABS_KINDS.includes(kind);
  return false;
}

export function typecheckCond(c: Cond, path: string, ctx: WalkCtx, issues: TypeIssue[]): void {
  if (c.op === "and" || c.op === "or") { c.args.forEach((a, i) => typecheckCond(a, `${path}.args[${i}]`, ctx, issues)); return; }
  if (c.op === "not") { typecheckCond(c.arg, `${path}.arg`, ctx, issues); return; }
  const cmp = c as Extract<Cond, { left: Value }>;
  const l = kindOf(cmp.left, `${path}.left`, ctx, issues);
  const r = kindOf(cmp.right, `${path}.right`, ctx, issues);
  if (l === null || r === null) return;
  if (l === "series" || r === "series") { issues.push({ path, message: "can't compare a symbol; compare one of its values (e.g. ltp)" }); return; }
  const lc = l.startsWith("num") ? null : (l as Kind), rc = r.startsWith("num") ? null : (r as Kind);
  if (!lc && !rc) { issues.push({ path, message: "compares two fixed numbers — nothing is measured" }); return; }
  if (lc && rc && lc !== rc) { issues.push({ path, message: `compares ${lc} with ${rc}` }); return; }
  if (lc && unitClash(lc, r)) issues.push({ path, message: `compares ${lc} with a ${r === "num_pct" ? "%" : "plain number"}` });
  if (rc && unitClash(rc, l)) issues.push({ path, message: `compares ${rc} with a ${l === "num_pct" ? "%" : "plain number"}` });
}

/** Every number the condition depends on, by role. */
export function numbersIn(c: Cond | Value | Arg, out = { constants: [] as number[], ints: [] as number[], tfs: [] as string[], ats: [] as string[] }) {
  const o = c as Record<string, unknown>;
  if (isNum(c)) out.constants.push(c.num);
  else if (isInt(c)) out.ints.push(c.int);
  else if (isTf(c)) out.tfs.push(c.tf);
  else if (isAt(c)) out.ats.push(c.at);
  else if (isFn(c)) c.args.forEach((a) => numbersIn(a, out));
  else if (Array.isArray(o.args)) (o.args as Cond[]).forEach((a) => numbersIn(a, out));
  else if (o.arg) numbersIn(o.arg as Cond, out);
  else if (o.left) { numbersIn(o.left as Value, out); numbersIn(o.right as Value, out); }
  return out;
}

export function refsIn(c: Cond | Value | Arg, out: string[] = []): string[] {
  const o = c as Record<string, unknown>;
  if (isRef(c)) out.push(c.ref);
  else if (isFn(c)) c.args.forEach((a) => refsIn(a, out));
  else if (Array.isArray(o.args)) (o.args as Cond[]).forEach((a) => refsIn(a, out));
  else if (o.arg) refsIn(o.arg as Cond, out);
  else if (o.left) { refsIn(o.left as Value, out); refsIn(o.right as Value, out); }
  return out;
}

export function fnsIn(c: Cond | Value | Arg, out: string[] = []): string[] {
  const o = c as Record<string, unknown>;
  if (isFn(c)) { out.push(c.fn); c.args.forEach((a) => fnsIn(a, out)); }
  else if (Array.isArray(o.args)) (o.args as Cond[]).forEach((a) => fnsIn(a, out));
  else if (o.arg) fnsIn(o.arg as Cond, out);
  else if (o.left) { fnsIn(o.left as Value, out); fnsIn(o.right as Value, out); }
  return out;
}

const fmt = (n: number) => (Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/0$/, ""));

export function render(c: Cond | Value | Arg): string {
  if (isNum(c)) return c.unit === "pct" ? `${fmt(c.num)}%` : fmt(c.num);
  if (isRef(c)) return c.ref;
  if (isTf(c)) return c.tf;
  if (isInt(c)) return String(c.int);
  if (isAt(c)) return c.at;
  if (isFn(c)) return `${c.fn}(${c.args.map(render).join(", ")})`;
  const o = c as Record<string, unknown>;
  if (o.op === "and" || o.op === "or") return (o.args as Cond[]).map((a) => {
    const s = render(a); return "args" in a ? `(${s})` : s; }).join(` ${o.op} `);
  if (o.op === "not") return `not (${render(o.arg as Cond)})`;
  const op = (o.op as string).replace("crosses_above", "crosses above").replace("crosses_below", "crosses below");
  const arith = (x: unknown) => typeof x === "object" && x !== null && ["+", "-", "*", "/"].includes(String((x as Record<string, unknown>).op));
  const side = (v: Value) => (arith(v) && arith(o) ? `(${render(v)})` : render(v));
  return `${side(o.left as Value)} ${op} ${side(o.right as Value)}`;
}
