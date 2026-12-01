// POST { email } -> { token_hash }
// Email-only entry, by design: no password and no emailed link. Any address at a domain listed in
// access_domains gets a session; the browser exchanges token_hash for it (supabase.auth.verifyOtp).
// The email is the identity recorded on everything the user creates or changes.
import { createClient } from "@supabase/supabase-js";
import { cors, HttpError, json, serviceKey } from "../_shared/deno/db.ts";

const EMAIL = /^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$/;

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: cors });
  try {
    const { email } = await req.json().catch(() => ({}));
    const e = String(email ?? "").trim().toLowerCase();
    if (!EMAIL.test(e)) throw new HttpError(400, "enter a valid email address");

    const url = Deno.env.get("SUPABASE_URL");
    if (!url) throw new HttpError(500, "server missing SUPABASE_URL");
    const admin = createClient(url, serviceKey(), { auth: { persistSession: false, autoRefreshToken: false } });

    const { data: dom, error: de } = await admin.from("access_domains").select("role").eq("domain", e.split("@")[1]).maybeSingle();
    if (de) throw new HttpError(500, de.message);
    if (!dom) throw new HttpError(403, "only company email addresses can use the desk");

    const { error: ce } = await admin.auth.admin.createUser({ email: e, email_confirm: true });
    if (ce && ce.code !== "email_exists" && !/already/i.test(ce.message)) throw new HttpError(500, ce.message);

    const { data, error } = await admin.auth.admin.generateLink({ type: "magiclink", email: e });
    if (error || !data?.properties?.hashed_token) throw new HttpError(500, error?.message ?? "could not open a session");
    return json({ token_hash: data.properties.hashed_token });
  } catch (err) {
    return json({ error: err instanceof Error ? err.message : String(err) }, err instanceof HttpError ? err.status : 500);
  }
});
