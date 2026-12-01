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
  if ("fn" in o) return `${o.fn}(${(o.args as unknown[]).map(render).join(", ")})`;
  if (o.op === "and" || o.op === "or") return (o.args as Any[]).map((a) => ("args" in a ? `(${render(a)})` : render(a))).join(` ${o.op} `);
  if (o.op === "not") return `not (${render(o.arg)})`;
  const op = String(o.op).replace("crosses_above", "crosses above").replace("crosses_below", "crosses below");
  return `${render(o.left)} ${op} ${render(o.right)}`;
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
  const u = (i.underlyings as string[]).join(", ");
  if (i.type === "equity") return `${u} · equity ${i.product} · ${i.exchange}`;
  if (i.type === "future") return `${u} · futures (${i.future_expiry}) · ${i.exchange}`;
  const legs = ((i.legs as Any[]) ?? []).map((l) => {
    const s = l.strike as Any;
    const k = s.mode === "atm_offset" ? (s.value === 0 ? "ATM" : `ATM${(s.value as number) > 0 ? "+" : ""}${s.value}`) : `${s.mode} ${s.value}`;
    return `${l.action} ${l.ratio}× ${k} ${l.right} (${String(l.expiry).replace("_", " ")})`;
  });
  return `${u} · options · ${legs.join(" + ") || "legs from text"} · ${i.exchange}`;
}

export const inr = (n: number | null | undefined, sign = true) =>
  n == null ? "—" : `${sign && n > 0 ? "+" : n < 0 ? "−" : ""}₹${Math.abs(Math.round(n)).toLocaleString("en-IN")}`;

export const tone = (n: number | null | undefined) => (n == null ? "" : n > 0 ? "up" : n < 0 ? "down" : "");

export const hhmm = (iso: string) =>
  new Date(iso).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });
