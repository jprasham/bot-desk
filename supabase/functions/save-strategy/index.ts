// POST { parse_request_id, name, owner_name, strategy_id?, confirm_amber } -> { strategy, version }
// Re-runs the checks on fresh reference data; red never saves; amber saves only when the PM confirms.
import desk from "../_shared/desk.json" with { type: "json" };
import { checkRule, type DeskConfig, type Rule } from "../_shared/checks.ts";
import { effectiveSession, istNow } from "../_shared/session.ts";
import { cors, HttpError, holidays, json, loadUniverse, requirePm } from "../_shared/deno/db.ts";

const cfg = desk as unknown as DeskConfig & { fyers: { index_underlyings: Record<string, string> } };

const slugify = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 40) || "strategy";

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: cors });
  try {
    const { userId, email, admin } = await requirePm(req);
    const body = await req.json();

    const { data: pr, error } = await admin.from("parse_requests").select("*")
      .eq("id", body.parse_request_id).eq("requested_by", userId).eq("status", "done").single();
    if (error || !pr) throw new HttpError(404, "parse result not found — parse the rule again");

    const rule = pr.rule as Rule;
    const name = String(body.name ?? rule.name).trim().slice(0, 60);
    if (name.length < 3) throw new HttpError(400, "give the strategy a name (3+ characters)");
    const owner = String(body.owner_name ?? "").trim().slice(0, 60);
    if (owner.length < 2) throw new HttpError(400, "enter the strategy owner's name");
    rule.name = name;

    const uni = await loadUniverse(admin, rule, cfg.fyers.index_underlyings, istNow().date);
    const check = checkRule(rule, pr.rule_text, cfg, uni);
    if (check.status === "red") return json({ error: "rule has red flags", check }, 422);
    if (check.status === "amber" && body.confirm_amber !== true) return json({ error: "confirm the amber items first", check }, 409);

    let strategyId: string = body.strategy_id;
    if (strategyId) {
      const { data: s } = await admin.from("strategies").select("id").eq("id", strategyId).single();
      if (!s) throw new HttpError(404, "strategy not found");
    } else {
      let slug = slugify(name);
      const { data: clash } = await admin.from("strategies").select("slug").like("slug", `${slug}%`);
      if (clash?.some((c) => c.slug === slug)) slug = `${slug}_${(clash?.length ?? 0) + 1}`;
      const { data: s, error: e } = await admin.from("strategies")
        .insert({ slug, name, stage: "paper", enabled: true, created_by: userId, created_by_email: email, owner_name: owner }).select("id").single();
      if (e) throw new HttpError(500, e.message);
      strategyId = s.id;
      await admin.from("stage_changes").insert({ strategy_id: strategyId, from_stage: null, to_stage: "paper", reason: "created", changed_by: userId, changed_by_email: email });
    }

    const { data: last } = await admin.from("strategy_versions").select("version").eq("strategy_id", strategyId)
      .order("version", { ascending: false }).limit(1);
    const version = (last?.[0]?.version ?? 0) + 1;
    const effective_from = effectiveSession(await holidays(admin), (desk as { session: { market_open: string } }).session.market_open);

    const { data: v, error: ve } = await admin.from("strategy_versions").insert({
      strategy_id: strategyId, version, rule_text: pr.rule_text, rule,
      check_status: check.status, check_findings: check.findings,
      amber_confirmed_by: check.status === "amber" ? userId : null,
      effective_from, created_by: userId, created_by_email: email, owner_name: owner,
    }).select("id, version, effective_from").single();
    if (ve) throw new HttpError(500, ve.message);
    await admin.from("strategies").update({ name, owner_name: owner }).eq("id", strategyId);
    await admin.from("events").insert({ kind: "system", strategy_id: strategyId,
      message: `${name} v${version} saved by ${owner} (${check.status}) — trades from ${effective_from}` });

    return json({ strategy: { id: strategyId, name }, version: v, check });
  } catch (e) {
    const status = e instanceof HttpError ? e.status : 500;
    return json({ error: e instanceof Error ? e.message : String(e) }, status);
  }
});
