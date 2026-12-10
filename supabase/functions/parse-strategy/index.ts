// POST { instrument: Picked, rule_text } -> { id, rule, check }
// Claude translates; buildRule fills desk defaults (amber); checkRule decides red/amber/pass.
import desk from "../_shared/desk.json" with { type: "json" };
import { buildRule, type Picked } from "../_shared/builder.ts";
import { checkRule, type DeskConfig } from "../_shared/checks.ts";
import { parseRule } from "../_shared/parser.ts";
import { istNow } from "../_shared/session.ts";
import { cors, HttpError, json, loadUniverse, requirePm } from "../_shared/deno/db.ts";

const cfg = desk as unknown as DeskConfig & Parameters<typeof buildRule>[2] & Parameters<typeof parseRule>[2] & { fyers: { index_underlyings: Record<string, string> } };
const TYPES = new Set(["equity", "future", "option"]);

function validPicked(p: unknown): Picked {
  const o = p as Picked;
  if (!o || !TYPES.has(o.type) || !["NSE", "BSE"].includes(o.exchange)) throw new HttpError(400, "pick an instrument type and exchange");
  if (o.universe !== undefined) {
    if (o.universe !== "fno_stocks" || o.type === "option" || o.exchange !== "NSE") throw new HttpError(400, "all-F&O-stocks scans NSE stocks or stock futures");
    o.underlyings = [];
  } else if (!Array.isArray(o.underlyings) || !o.underlyings.length || o.underlyings.length > 100 || !o.underlyings.every((u) => /^[A-Z0-9&_-]{1,30}$/.test(u)))
    throw new HttpError(400, "pick 1–100 underlyings");
  if (o.capital_inr != null && !(typeof o.capital_inr === "number" && o.capital_inr > 0)) throw new HttpError(400, "capital must be a positive number");
  return o;
}

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: cors });
  let reqId: string | null = null;
  let admin: Awaited<ReturnType<typeof requirePm>>["admin"] | null = null;
  try {
    const pm = await requirePm(req);
    admin = pm.admin;
    const body = await req.json();
    const picked = validPicked(body.instrument);
    const ruleText = String(body.rule_text ?? "").trim();
    if (ruleText.length < 5 || ruleText.length > 4000) throw new HttpError(400, "write the rule in 5–4000 characters");

    const { data: row, error } = await admin.from("parse_requests")
      .insert({ instrument: picked, rule_text: ruleText, status: "running", requested_by: pm.userId }).select("id").single();
    if (error) throw new HttpError(500, error.message);
    reqId = row.id;

    const apiKey = Deno.env.get("ANTHROPIC_API_KEY");
    if (!apiKey) throw new HttpError(500, "server missing ANTHROPIC_API_KEY");
    const { output, model } = await parseRule(picked, ruleText, cfg, apiKey);
    const rule = buildRule(output, picked, cfg);
    const uni = await loadUniverse(admin, rule, cfg.fyers.index_underlyings, istNow().date);
    const check = checkRule(rule, ruleText, cfg, uni);

    await admin.from("parse_requests").update({
      status: "done", rule, questions: rule.questions, check_status: check.status, check_findings: check.findings,
      model, updated_at: new Date().toISOString(),
    }).eq("id", reqId);
    return json({ id: reqId, rule, check });
  } catch (e) {
    const status = e instanceof HttpError ? e.status : 502;
    const msg = e instanceof Error ? e.message : String(e);
    if (reqId && admin) await admin.from("parse_requests").update({ status: "error", error: msg, updated_at: new Date().toISOString() }).eq("id", reqId);
    return json({ error: msg }, status);
  }
});
