// config/desk.yaml (the single source) -> lib/desk.json for the dashboard. Runs before every build.
import { readFileSync, writeFileSync } from "node:fs";
import YAML from "yaml";
const cfg = YAML.parse(readFileSync(new URL("../../config/desk.yaml", import.meta.url), "utf8"));
const pick = {
  desk: cfg.desk, access: cfg.access, session: cfg.session, instruments: cfg.instruments, regimes: cfg.regimes,
  bot_defaults: cfg.bot_defaults, desk_limits: cfg.desk_limits, supabase: { url: cfg.supabase.url },
  index_symbols: cfg.fyers.index_symbols, index_underlyings: cfg.fyers.index_underlyings,
  plan: cfg.fyers.plan, ws_limit: cfg.fyers.limits[cfg.fyers.plan].ws_symbols,
};
writeFileSync(new URL("../lib/desk.json", import.meta.url), JSON.stringify(pick, null, 1));
console.log("lib/desk.json written from config/desk.yaml");
