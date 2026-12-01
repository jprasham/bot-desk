import { createClient } from "@supabase/supabase-js";
import desk from "./desk.json";

// The publishable key is meant to be public: row-level security decides what each signed-in user can do.
// It is not a secret, so it lives here rather than in Vercel environment variables.
export const SUPABASE_PUBLISHABLE_KEY = "sb_publishable_ay_gTIGX3E7e989X9QvAxg_1h4Bnufu";

export const supabase = createClient(desk.supabase.url, SUPABASE_PUBLISHABLE_KEY, {
  auth: { persistSession: true, autoRefreshToken: true },
});

export { desk };
