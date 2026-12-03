"""One paper-trading run (am | pm), as started by .github/workflows/engine-session.yml.

1 refuse to start while required [set] config values are empty
2 TOTP login (every run — Fyers' refresh-token API is disabled)
3 am run only: reference load (symbol masters, ban list, sector map, prices)
4 history warm-up, then the live loop until the run's stop time
5 shutdown: persist state, upload the day's ticks to Supabase Storage
"""
from __future__ import annotations

import argparse
import gzip
import io
import os
import sys
import tempfile
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk import config  # noqa: E402
from botdesk.engine import TICK_FIELDS, Engine  # noqa: E402
from botdesk.feed import FyersFeed  # noqa: E402
from botdesk.fyers.auth import Credentials, get_access_token  # noqa: E402
from botdesk.reference import ReferenceLoader  # noqa: E402
from botdesk.store import SupabaseStore, auth_headers  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
IN_GHA = os.environ.get("GITHUB_ACTIONS") == "true"


def log(msg: str) -> None:
    print(f"{datetime.now(IST).strftime('%H:%M:%S')} {msg}", flush=True)


def at(day: str, hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return int(datetime.fromisoformat(day).replace(hour=h, minute=m, tzinfo=IST).timestamp())


def event(store, kind, message, level="info"):
    try:
        store.insert_event({"ts": datetime.now(timezone.utc).isoformat(), "kind": kind, "level": level, "message": message})
    except Exception as e:
        log(f"(event not stored: {e})")


def warm_history(fy, eng: Engine, cfg: dict, day: str) -> None:
    e = cfg["engine"]
    today = datetime.fromisoformat(day).date()
    start_today = at(day, "00:00")
    needs_daily = {s for b in eng.bots.values() if '"1d"' in str(b.rule).replace("'", '"') for s in eng.subscribed}
    for sym in sorted(eng.subscribed):
        r = fy.history({"symbol": sym, "resolution": "1", "date_format": "1",
                        "range_from": str(today - timedelta(days=e["history_days_1m"])), "range_to": str(today), "cont_flag": "1"})
        if r.get("s") == "ok":
            eng.market.load_minute_history(sym, [c for c in r.get("candles", []) if c[0] < time.time() // 60 * 60])
        else:
            log(f"history 1m {sym}: {r.get('message')}")
        time.sleep(1.3)
        if sym in needs_daily:
            r = fy.history({"symbol": sym, "resolution": "D", "date_format": "1",
                            "range_from": str(today - timedelta(days=e["history_days_1d"])), "range_to": str(today), "cont_flag": "1"})
            if r.get("s") == "ok":
                eng.market.load_daily_history(sym, r.get("candles", []), start_today)
            time.sleep(1.3)


def upload_ticks(cfg: dict, key: str, day: str, run: str, ticks: list) -> None:
    if not ticks:
        return
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
        gz.write((",".join(("ts", "symbol", "ltp") + TICK_FIELDS) + "\n").encode())
        for t in ticks:
            gz.write((",".join("" if v is None else str(v) for v in t) + "\n").encode())
    url = f"{cfg['supabase']['url']}/storage/v1/object/ticks/{day}/{run}.csv.gz"
    r = requests.post(url, data=buf.getvalue(), headers={**auth_headers(key), "Content-Type": "application/gzip", "x-upsert": "true"}, timeout=120)
    log(f"ticks upload {len(ticks)} rows: HTTP {r.status_code}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, choices=["am", "pm"])
    ap.add_argument("--no-wait", action="store_true", help="start now instead of at the configured time")
    args = ap.parse_args()

    cfg = config.load()
    day = datetime.now(IST).date().isoformat()
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    store = SupabaseStore(cfg["supabase"]["url"], key)

    missing = config.missing_required(cfg)
    if missing:
        msg = f"engine not started: set {', '.join(missing)} in config/desk.yaml"
        log(msg)
        event(store, "system", msg, "error")
        store.update_engine_status({"run_name": args.run, "session_date": day, "message": msg,
                                    "heartbeat_at": datetime.now(timezone.utc).isoformat()})
        return 2
    if datetime.now(IST).weekday() >= 5:
        log("weekend — nothing to do")
        return 0

    run_cfg = next(r for r in cfg["session"]["runs"] if r["name"] == args.run)
    start, stop = at(day, run_cfg["start_ist"]), at(day, run_cfg["stop_ist"])
    if time.time() >= stop:
        log(f"{args.run} run window already over ({run_cfg['stop_ist']} IST) — nothing to do")
        return 0
    if not args.no_wait and time.time() < start:
        log(f"waiting until {run_cfg['start_ist']} IST")
        time.sleep(start - time.time())

    # Backup triggers fire for every run; only one may trade. A stale holder (no heartbeat) is taken over.
    owned = store._req("POST", "rpc/claim_engine_run", body={
        "p_day": day, "p_run": args.run, "p_github_run": os.environ.get("GITHUB_RUN_ID", "local"),
        "p_stale_seconds": cfg["engine"]["run_stale_seconds"]})
    if not owned:
        log(f"{args.run} run for {day} is already running or finished — this trigger exits")
        return 0
    run_key = {"session_day": f"eq.{day}", "run_name": f"eq.{args.run}"}

    def beat(finished: bool = False):
        body = {"heartbeat_at": datetime.now(timezone.utc).isoformat()}
        if finished:
            body["finished_at"] = body["heartbeat_at"]
        try:
            store._req("PATCH", "engine_runs", params=run_key, body=body, prefer="return=minimal")
        except Exception as e:
            log(f"(run heartbeat not stored: {e})")

    creds = Credentials(os.environ["FYERS_CLIENT_ID"], os.environ["FYERS_SECRET_KEY"], os.environ["FYERS_ID"],
                        os.environ["FYERS_PIN"], os.environ.get("FYERS_TOTP_KEY"), os.environ.get("FYERS_REDIRECT_URI") or None)
    try:
        toks = get_access_token(creds, None)
    except Exception as e:
        msg = f"Fyers login failed: {e}"
        log(msg)
        event(store, "token", msg, "error")
        store.update_engine_status({"run_name": args.run, "token_ok": False, "message": msg})
        return 1
    if IN_GHA:
        print(f"::add-mask::{toks.access_token}", flush=True)
    event(store, "token", f"Fyers login ok ({toks.method}) for the {args.run} run")
    from fyers_apiv3 import fyersModel
    fy = fyersModel.FyersModel(client_id=creds.client_id, token=toks.access_token, is_async=False, log_path=tempfile.mkdtemp())

    beat()
    if args.run == "am":
        ReferenceLoader(cfg, store, fy, day, log).run()
        beat()

    feed = FyersFeed(creds.client_id, toks.access_token, cfg["feed_fields"], log)

    def quote(symbols):
        r = fy.quotes({"symbols": ",".join(symbols[:cfg["fyers"]["limits"][cfg["fyers"]["plan"]]["quotes_per_request"]])})
        return {d["n"]: float(d["v"]["lp"]) for d in (r or {}).get("d", []) if d.get("s") == "ok" and d.get("v", {}).get("lp")}

    eng = Engine(cfg, store, day, args.run, quote_fn=quote, subscribe_fn=feed.subscribe)
    eng.start(int(time.time()))
    warm_history(fy, eng, cfg, day)
    beat()
    feed.start()

    no_tick_deadline = at(day, cfg["session"]["market_open"]) + 10 * 60
    log(f"live until {run_cfg['stop_ist']} IST — {len(eng.subscribed)} symbols")
    last_beat = 0.0
    last_err: dict[str, float] = {}

    def guarded(fn, *a):
        """One bad tick or a failed DB write must not end the session: log it (once per 5 min per error) and carry on."""
        try:
            fn(*a)
        except Exception as e:
            k = f"{type(e).__name__}: {e}"[:300]
            if time.time() - last_err.get(k, 0) > 300:
                last_err[k] = time.time()
                log(f"ERROR (session continues) {k}\n{traceback.format_exc()}")
                event(store, "engine", f"error, session continues: {k}", "error")

    clean = False
    try:
        while time.time() < stop:
            if time.time() - last_beat >= 30:
                beat()
                last_beat = time.time()
            drained = 0
            while drained < 5000:
                try:
                    sym, ts, f = feed.q.get(timeout=0.2 if drained == 0 else 0)
                except Exception:
                    break
                guarded(eng.on_tick, sym, ts, f)
                drained += 1
            guarded(eng.on_timer, int(time.time()))
            if not eng.last_tick_any and time.time() > no_tick_deadline and eng.subscribed:
                msg = "no ticks 10 minutes after the open — market holiday or feed problem; run stopped"
                log(msg)
                event(store, "feed", msg, "error")
                break
        clean = True
    finally:
        feed.close()
        guarded(eng.shutdown)
        upload_ticks(cfg, key, day, args.run, eng.tick_log)
        # Only a clean exit closes the run; after a crash the heartbeat goes stale and a backup trigger takes over.
        beat(finished=clean)
    return 0


if __name__ == "__main__":
    sys.exit(main())
