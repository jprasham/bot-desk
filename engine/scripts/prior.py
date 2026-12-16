"""BOT 3's evening Prior score (workflow prior-score.yml, 16:40 IST). Prints what it used; stores
prior_scores + prior_runs; posts one event. The morning am run computes it too if this didn't run."""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk import config, prior  # noqa: E402
from botdesk.fyers.auth import Credentials, get_access_token  # noqa: E402
from botdesk.store import SupabaseStore  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))


def log(msg: str) -> None:
    print(f"{datetime.now(IST).strftime('%H:%M:%S')} {msg}", flush=True)


def event(store, message: str, level: str = "info") -> None:
    try:
        store.insert_event({"ts": datetime.now(timezone.utc).isoformat(), "kind": "system", "level": level, "message": message})
    except Exception as e:
        log(f"(event not stored: {e})")


def login(cfg):
    creds = Credentials(os.environ["FYERS_CLIENT_ID"], os.environ["FYERS_SECRET_KEY"], os.environ["FYERS_ID"],
                        os.environ["FYERS_PIN"], os.environ.get("FYERS_TOTP_KEY"), os.environ.get("FYERS_REDIRECT_URI") or None)
    toks = get_access_token(creds, None)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{toks.access_token}", flush=True)
    from fyers_apiv3 import fyersModel
    return fyersModel.FyersModel(client_id=creds.client_id, token=toks.access_token, is_async=False, log_path=tempfile.mkdtemp())


def check(cfg, symbols: list[str]) -> int:
    """Diagnostic: what Fyers returns as daily history for a few symbols (a handful of calls, nothing stored)."""
    from datetime import date
    fy = login(cfg)
    for s in symbols:
        r = fy.history({"symbol": s, "resolution": "D", "date_format": "1", "cont_flag": "1",
                        "range_from": str(date.today() - timedelta(days=cfg["prior"]["history_calendar_days"])), "range_to": str(date.today())}) or {}
        c = r.get("candles") or []
        first = datetime.fromtimestamp(c[0][0], IST).date() if c else None
        last = datetime.fromtimestamp(c[-1][0], IST).date() if c else None
        log(f"{s}: s={r.get('s')} {r.get('message') or ''} candles={len(c)} {first}..{last} last close={c[-1][4] if c else None}")
    return 0


def check_corporate_actions(cfg) -> int:
    """Diagnostic: what NSE's corporate-actions API returns now (nothing stored)."""
    from botdesk.reference import fetch_corporate_actions
    rows = fetch_corporate_actions(cfg, datetime.now(IST).date().isoformat())
    log(f"corporate actions: {len(rows)} split/bonus/rights rows")
    for s, d, p in rows[:40]:
        log(f"  {d} {s}: {p}")
    return 0


def main() -> int:
    cfg = config.load()
    if len(sys.argv) > 1 and sys.argv[1] == "--corporate-actions":
        return check_corporate_actions(cfg)
    if len(sys.argv) > 2 and sys.argv[1] == "--check":
        return check(cfg, sys.argv[2].split(","))
    store = SupabaseStore(cfg["supabase"]["url"], os.environ["SUPABASE_SERVICE_ROLE_KEY"])
    try:
        out = prior.run(cfg, store, login(cfg), log)
    except Exception as e:
        log(f"Prior score failed: {e}")
        event(store, f"Day-Type Prior score failed: {e}"[:500], "error")
        return 1
    s = out["summary"]
    dist = ", ".join(f"{k:+d}: {v}" for k, v in sorted(out["distribution"].items()))
    event(store, f"Day-Type Prior scores as of {out['as_of']} for {out['stocks']} stocks ({dist}) · "
                 f"top factor indices {', '.join(x.split(':')[1].replace('-INDEX', '') for x in s['factor_top'])} · "
                 f"top sectors {', '.join(x.split(':')[1].replace('-INDEX', '') for x in s['sector_top'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
