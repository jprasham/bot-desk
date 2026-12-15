// Called by pg_cron (migration 20261202000100) at fixed IST times. Starts the engine-session workflow
// through GitHub's API — the same thing as `gh workflow run`. GitHub's own `schedule:` trigger is
// best-effort and has been skipping this repo's runs; Postgres cron is exact.
// Safe if called by anyone: a run that is already running or finished exits immediately (engine_runs claim),
// and GitHub keeps at most one pending run per concurrency group.
import desk from "../_shared/desk.json" with { type: "json" };
import { cors, json } from "../_shared/deno/db.ts";

const cfg = desk as unknown as {
  github: { repo: string; engine_workflow: string; prior_workflow: string; ref: string };
  session: { runs: { name: string; start_ist: string; stop_ist: string }[] };
};

const istMinutes = (d = new Date()) => { const t = new Date(d.getTime() + 330 * 60_000); return { m: t.getUTCHours() * 60 + t.getUTCMinutes(), wd: t.getUTCDay() }; };
const toMin = (hhmm: string) => { const [h, m] = hhmm.split(":").map(Number); return h * 60 + m; };

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: cors });
  const { m, wd } = istMinutes();
  if (wd === 0 || wd === 6) return json({ skipped: "weekend" });
  const body = await req.json().catch(() => ({}));
  if (body?.job === "prior") {             // evening Prior score for BOT 3 (no inputs)
    const r = await dispatch(cfg.github.prior_workflow, {});
    return r ?? json({ dispatched: "prior" });
  }
  // The run whose window we're in, or one starting within 45 minutes; where windows overlap
  // (12:10 is inside am but just before pm), the later run wins — am is already running then.
  const run = cfg.session.runs
    .filter((r) => m >= toMin(r.start_ist) - 45 && m < toMin(r.stop_ist))
    .sort((a, b) => toMin(b.start_ist) - toMin(a.start_ist))[0];
  if (!run) return json({ skipped: "outside run windows" });
  return (await dispatch(cfg.github.engine_workflow, { run: run.name, no_wait: false })) ?? json({ dispatched: run.name });
});

/** Starts a workflow; returns an error response, or null when GitHub accepted it. */
async function dispatch(workflow: string, inputs: Record<string, unknown>): Promise<Response | null> {
  const token = Deno.env.get("GITHUB_DISPATCH_TOKEN");
  if (!token) return json({ error: "server missing GITHUB_DISPATCH_TOKEN" }, 500);
  const res = await fetch(`https://api.github.com/repos/${cfg.github.repo}/actions/workflows/${workflow}/dispatches`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, Accept: "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
               "Content-Type": "application/json", "User-Agent": "bot-desk-dispatch" },
    body: JSON.stringify({ ref: cfg.github.ref, inputs }),
  });
  return res.status === 204 ? null : json({ error: `GitHub ${res.status}: ${(await res.text()).slice(0, 300)}` }, 502);
}
