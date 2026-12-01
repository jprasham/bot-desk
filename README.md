# Bot Desk — plain-English strategies, paper-traded on Indian markets

The PM picks an instrument, writes the strategy in English, and Claude turns it into a rule.
Deterministic checks grade the rule red / amber / pass. Saved rules run on live Fyers data with simulated fills.
Phase 1 is **paper only**: nothing is sent to a broker.

Scope: NSE/BSE **equities** (intraday and delivery/swing), **futures** (stock and index) and **options**
(index and stock, 1–4 legs). This is wider than the fund manager's spec v1, which was futures only.

## How it runs

```
            Fyers (data-only app, no static IP needed)
                │  websocket + REST
   ┌────────────▼─────────────┐  writes   ┌──────────────────────────┐  realtime  ┌──────────────────┐
   │ GitHub Actions engine     │─────────▶│ Supabase (Postgres + RLS │◀──────────▶│ Vercel dashboard │
   │ two chained runs/day      │◀─────────│ + Realtime + Auth +       │  anon key  │ (Next.js)        │
   │ (6 h cap per run)         │ controls │  edge functions)          │            │                  │
   └───────────────────────────┘          └────────────▲─────────────┘            └──────────────────┘
                                                       │ parse-strategy edge fn → Claude API
```

* **Secrets** are GitHub Secrets only. Workflows push them where they are needed (Supabase function secrets, the engine's env).
  The dashboard holds only Supabase's public anon key, and row-level security gates every table.
* **Strategies, P&L and logs live in Supabase, not in this repo**, so the repo can be public. Public repos get free Actions minutes.
* **The Fyers token** is minted daily with no manual step:
  1. Every session starts with a headless TOTP login. This route is unofficial: Fyers removed its sample in Jun 2024.
     The probe confirmed on 2026-12-01 that it works from a GitHub runner.
  2. The refresh-token route is off. Fyers answered `-16 Refresh token API is currently disabled to comply with SEBI regulations`.
     `fyers.refresh_token_api_enabled` turns it back on if Fyers re-enables it.
     The login first tries the endpoint shape `jprasham/Access_code_generation` ran daily on GitHub Actions from Apr 2025, then the newer v2 shape.
     It switches shapes only if the first call fails, so a bad TOTP or PIN is never submitted twice.
  3. Tokens are kept in `fyers_tokens`, a table only the service role can read.
* **Fyers plan limits matter.** The Standard (free) plan allows 100 websocket symbols; Prime allows 5,000.
  The engine subscribes only to instruments that active strategies use, and `config/desk.yaml → fyers.plan` sets the cap.

## Layout

| Path | What |
|---|---|
| `config/desk.yaml` | every threshold. `null` = an open `[set]` item; the engine refuses to start until it is filled |
| `supabase/migrations/` | schema, RLS, realtime, control log trigger |
| `supabase/functions/_shared/schema/` | `rule.schema.json` + `indicators.json`, the one contract shared by the parser, the checks and the engine |
| `supabase/functions/_shared/checks.ts` | deterministic clarity checks (red/amber/pass) |
| `engine/` | Python: Fyers auth, probe, (next) feed → bars → rule engine → risk gate → paper broker |
| `.github/workflows/` | `fyers-probe` (manual), `ci`, `supabase-deploy` |
| `web/` | (next) dashboard: Strategy tab first |

## Setup

### 1. Fyers
1. Create a **new app** at https://myapi.fyers.in/dashboard. Give it **no trading permission** (data only, so no static IP is needed).
   Redirect URI: `https://trade.fyers.in/api-login/redirect-uri/index.html`.
   Note the App ID (e.g. `ABCD1234-100`) and the Secret.
2. Turn on **External 2FA TOTP** for your Fyers account (My Account → Security) and keep the text secret shown under the QR code.
3. Approve the new app once by hand. Open this in a browser, log in, and ignore the page you land on:
   `https://api-t1.fyers.in/api/v3/generate-authcode?client_id=<APP_ID>&redirect_uri=https://trade.fyers.in/api-login/redirect-uri/index.html&response_type=code&state=botdesk`

### 2. GitHub secrets
`FYERS_CLIENT_ID`, `FYERS_SECRET_KEY`, `FYERS_ID` (client code), `FYERS_PIN`, `FYERS_TOTP_KEY`, `FYERS_REDIRECT_URI`
and, for Supabase: `SUPABASE_ACCESS_TOKEN`, `SUPABASE_PROJECT_REF`, `SUPABASE_DB_PASSWORD`.

### 3. Probe (run during market hours to see ticks)
Actions → **fyers-probe** → Run. The job summary shows pass/fail per step. The `probe-report` artifact records:
* which login route worked
* the runner's IP
* the exact symbol-master and quote field names
* the option-chain fields
* ticks per symbol

### 4. Supabase
Create a project (region: Mumbai). Add the three secrets above, then run **supabase-deploy** once.
Sign up in the dashboard, then mark yourself PM in the SQL editor:
`insert into app_users values ('<your auth user id>', 'pm');`

## Tests
`npm ci && npm test` (TS checks: 20 cases, including the spec's "buy when banks look strong" refusal) ·
`pip install -r engine/requirements.txt pytest && pytest engine/tests`
