// Saves strategies/*.yaml as bots, the same way the Strategy tab's Save does: the clarity checks run on today's
// reference data, red never saves, and a version is written only when the rule or the PM's text changed.
// Run by .github/workflows/supabase-deploy.yml (job "seed") with the service-role key from GitHub Secrets.
//   deno run -A --config supabase/functions/deno.json supabase/functions/_shared/deno/seed.ts
import { createClient } from "@supabase/supabase-js";
import YAML from "yaml";
import { checkRule, type DeskConfig, type Rule } from "../checks.ts";
import { effectiveSession, istNow } from "../session.ts";
import { holidays, loadUniverse } from "./db.ts";

interface StrategyFile { slug: string; owner: string; author?: string; rule_text: string; rule: Rule }

const root = new URL("../../../../", import.meta.url);
const cfg = YAML.parse(await Deno.readTextFile(new URL("config/desk.yaml", root))) as DeskConfig & {
  supabase: { url: string }; session: { market_open: string }; fyers: { index_underlyings: Record<string, string> };
};
const key = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
if (!key) throw new Error("SUPABASE_SERVICE_ROLE_KEY is not set");
const admin = createClient(cfg.supabase.url, key, { auth: { persistSession: false } });
// Postgres jsonb reorders object keys, so compare with keys sorted.
const canon = (v: unknown): unknown =>
  Array.isArray(v) ? v.map(canon)
  : v && typeof v === "object" ? Object.fromEntries(Object.keys(v as object).sort().map((k) => [k, canon((v as Record<string, unknown>)[k])]))
  : v;
const same = (a: unknown, b: unknown) => JSON.stringify(canon(a)) === JSON.stringify(canon(b));

let failed = 0;
const dir = new URL("strategies/", root);
for await (const f of Deno.readDir(dir)) {
  if (!f.name.endsWith(".yaml")) continue;
  const doc = YAML.parse(await Deno.readTextFile(new URL(f.name, dir))) as StrategyFile;
  const { slug, owner, rule_text: text, rule } = doc;
  const author = doc.author ?? null;
  if (!owner?.trim()) { console.log(`::error::${f.name}: add an owner name`); failed++; continue; }
  const tag = `${f.name} (${rule.name})`;

  const uni = await loadUniverse(admin, rule, cfg.fyers.index_underlyings, istNow().date);
  const check = checkRule(rule, text, cfg, uni);
  if (check.status === "red") {
    console.log(`::error::${tag}: red — not saved\n${check.findings.map((x) => `  ${x.level} ${x.code}: ${x.message}`).join("\n")}`);
    failed++;
    continue;
  }

  const { data: user } = author ? await admin.from("app_users").select("user_id").eq("email", author).maybeSingle() : { data: null };
  const by = user?.user_id ?? null;
  let { data: s } = await admin.from("strategies").select("id").eq("slug", slug).maybeSingle();
  if (!s) {
    const ins = await admin.from("strategies")
      .insert({ slug, name: rule.name, stage: "paper", enabled: true, created_by: by, created_by_email: author, owner_name: owner }).select("id").single();
    if (ins.error) throw new Error(`${tag}: ${ins.error.message}`);
    s = ins.data;
    await admin.from("stage_changes").insert({ strategy_id: s!.id, from_stage: null, to_stage: "paper",
      reason: `created from strategies/${f.name}`, changed_by: by, changed_by_email: author });
  }
  const id = s!.id as string;
  await admin.from("strategies").update({ owner_name: owner }).eq("id", id);

  const { data: last } = await admin.from("strategy_versions").select("version, rule, rule_text")
    .eq("strategy_id", id).order("version", { ascending: false }).limit(1);
  if (last?.[0] && same(last[0].rule, rule) && last[0].rule_text === text) {
    console.log(`${tag}: unchanged (v${last[0].version})`);
    continue;
  }
  const version = (last?.[0]?.version ?? 0) + 1;
  const effective_from = effectiveSession(await holidays(admin), cfg.session.market_open);
  const v = await admin.from("strategy_versions").insert({
    strategy_id: id, version, rule_text: text, rule, check_status: check.status, check_findings: check.findings,
    amber_confirmed_by: check.status === "amber" ? by : null, effective_from, created_by: by, created_by_email: author, owner_name: owner,
  });
  if (v.error) throw new Error(`${tag}: ${v.error.message}`);
  await admin.from("strategies").update({ name: rule.name }).eq("id", id);
  await admin.from("events").insert({ kind: "system", strategy_id: id,
    message: `${rule.name} v${version} saved from strategies/${f.name} for ${owner} (${check.status}) — trades from ${effective_from}` });
  console.log(`${tag}: saved v${version} (${check.status}), trades from ${effective_from}` +
    (check.findings.length ? `\n${check.findings.map((x) => `  ${x.level} ${x.code}: ${x.message}`).join("\n")}` : ""));
}
if (failed) Deno.exit(1);
