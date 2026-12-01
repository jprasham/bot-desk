# Bot Desk — plain-English strategies, paper-traded on Indian markets

The PM picks an instrument in the **Strategy** tab and writes the rule in English. Claude translates it into a rule;
deterministic checks grade it red (can't be saved), amber (desk default used, PM confirms) or pass. Saved rules run
on live Fyers data with simulated fills and full costs. Phase 1 is **paper only**: nothing is ever sent to a broker.

Scope: NSE/BSE **equities** (intraday + delivery swing), **futures** (stock + index) and **options** (index + stock, 1–4 legs).

## How it runs

```
 Fyers (data-only app) ──ticks──▶ GitHub Actions engine ──writes──▶ Supabase (Postgres + RLS + Realtime + Auth)
                                   am run 08:40–12:20                 ▲  edge fns: parse-strategy → Claude API
                                   pm run 12:15–15:45   ◀─controls─── │           save-strategy
                                                                       └──────── Vercel dashboard (static Next.js)
```

* **Secrets live in GitHub Secrets only.** Workflows copy them where they are needed (Supabase function secrets, the engine's env).
  The dashboard holds only Supabase's publishable key, which is public by design; row-level security gates every table.
  Vercel needs **no** environment variables.
* **Strategies, P&L and logs live in Supabase, not in this repo**, so the repo can stay public. Public repos get free Actions minutes.
* **Fyers token:** every run starts with a headless TOTP login.
  * Fyers' refresh-token API is disabled ("to comply with SEBI regulations", probe 2026-12-01).
  * The login first tries the endpoint shape that `jprasham/Access_code_generation` ran daily on GitHub Actions from Apr 2025 to Jun 2026, then the newer v2 shape.
* **Plan limits:** the Standard (free) plan allows 100 websocket symbols; Prime allows 5,000. The engine subscribes only to what live bots use, and warns when it has to drop symbols.
* **One code path for paper and replay.** Every tick is saved to Storage (`ticks/<day>/<run>.csv.gz`), and `engine/scripts/replay.py` re-runs a day through the same engine.

## Layout

| Path | What |
|---|---|
| `config/desk.yaml` | **every** threshold, cost rate, schedule and data source. `null` = an open `[set]` item; the engine refuses to start until it is filled |
| `supabase/migrations/` | schema, RLS, realtime, control-change log trigger, Storage bucket |
| `supabase/functions/_shared/schema/` | `rule.schema.json` + `indicators.json`: the one contract shared by parser, checks and engine |
| `supabase/functions/_shared/` | parser (Claude), builder (desk defaults → amber), clarity checks, universe, session rules |
| `supabase/functions/parse-strategy`, `save-strategy` | the Strategy tab's back end |
| `engine/botdesk/` | Fyers auth, market/bars, indicators, evaluator, contracts, risk gate, paper broker + cost model, engine, reference loader, feed, store |
| `engine/scripts/` | `probe.py`, `session.py` (one am/pm run), `replay.py` |
| `web/` | dashboard: Desk · Strategy · Bots · Risk |
| `.github/workflows/` | `ci`, `supabase-deploy`, `engine-session` (schedule), `fyers-probe` (manual) |

## Setup

### GitHub secrets (repo → Settings → Secrets → Actions)
| Secret | From |
|---|---|
| `FYERS_CLIENT_ID`, `FYERS_SECRET_KEY`, `FYERS_ID`, `FYERS_PIN`, `FYERS_TOTP_KEY`, `FYERS_REDIRECT_URI` | Fyers data-only app + account TOTP |
| `SUPABASE_PROJECT_REF`, `SUPABASE_ACCESS_TOKEN`, `SUPABASE_DB_PASSWORD` | Supabase project / account tokens / database password |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase → Project Settings → API Keys → **secret** key (`sb_secret_…`) |
| `ANTHROPIC_API_KEY` | console.anthropic.com |

### Supabase
1. `supabase-deploy` runs on every push that touches `supabase/` or `config/desk.yaml`. It applies migrations, sets the Claude key and deploys the functions.
2. Auth → URL Configuration → **Site URL** = your Vercel URL, so sign-up confirmation links land on the dashboard.
3. Sign up on the dashboard, then make yourself PM in the SQL editor. The dashboard shows your user id.
   `insert into app_users values ('<user id>', 'pm');`

### Vercel
Import `jprasham/bot-desk` → Root Directory **`web`** → Framework **Next.js** → Deploy. No environment variables.

### Capital and filters
Each strategy's author sets its capital in the Strategy tab (saved with the version). The margin check applies to
each bot's own capital and to the total across bots that are on. Bad-price filter: 2% stocks/futures, 10% options;
futures roll to next month 2 trading days before expiry (`config/desk.yaml`).

## Daily schedule (IST, Mon–Fri)
`engine-session` fires at 08:23 and 12:07.
* **am run:** waits until 08:40, logs in and loads reference data (symbol masters, ban list, sector map, prices). It warms history and trades until 12:20.
* **pm run:** queues behind the am run, logs in, restores open positions and trades until 15:45.

## Tests
`npm ci && npm test` (shared checks/parser) · `pytest engine/tests` (engine, incl. the spec's acceptance tests) · `cd web && npm run build`
