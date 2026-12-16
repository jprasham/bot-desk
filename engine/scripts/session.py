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
import signal
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk import config, prior  # noqa: E402
from botdesk.engine import TICK_FIELDS, Engine  # noqa: E402
from botdesk.feed import FyersFeed, map_fields  # noqa: E402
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


def warm_5m_symbols(eng: Engine) -> set[str]:
    want = set()
    for b in eng.bots.values():
        text = str(b.rule)
        if "rel_volume_session" in text or "chg_since" in text or b.rule.get("mode") in ("day_type", "orb"):
            want |= {s for t in b.targets for s in [t.spot, *(c.symbol for c in t.contracts)] if s}
    return want


def warm_5m(fy, eng: Engine, cfg: dict, day: str) -> None:
    """5-minute history for the stocks of bots that read chg_since / rel_volume_session (20-day volume profile;
    prices before the anchor time when the run starts late) — streamed or polled: ORB streams some of the same
    stocks, and relative volume reads only this history."""
    want = warm_5m_symbols(eng)
    if not want:
        return
    lim = cfg["fyers"]["limits"][cfg["fyers"]["plan"]]
    gap = 60 / (lim["data_per_min"] - 10)          # leave room for the quote poller running alongside
    today = datetime.fromisoformat(day).date()
    ok = 0
    for sym in sorted(want):
        r = fy.history({"symbol": sym, "resolution": "5", "date_format": "1",
                        "range_from": str(today - timedelta(days=cfg["engine"]["history_days_5m"])), "range_to": str(today), "cont_flag": "1"})
        if r.get("s") == "ok":
            eng.market.load_5m_history(sym, [c for c in r.get("candles", []) if c[0] + 300 <= time.time()])
            ok += 1
        else:
            log(f"history 5m {sym}: {r.get('message')}")
        time.sleep(gap)
    log(f"5-min history loaded for {ok}/{len(want)} symbols")


def _safe(fn, *a):
    try:
        fn(*a)
    except Exception as e:
        log(f"{fn.__name__} failed: {e}")


class QuotePoller(threading.Thread):
    """Reads polled symbols (beyond the websocket limit) by REST quotes every session.poll_seconds -> feed queue."""

    def __init__(self, fy, cfg: dict, eng: Engine, q, open_ts: int):
        super().__init__(daemon=True)
        self.fy, self.cfg, self.eng, self.q, self.open_ts = fy, cfg, eng, q, open_ts
        self.stop = threading.Event()
        lim = cfg["fyers"]["limits"][cfg["fyers"]["plan"]]
        self.per, self.gap = lim["quotes_per_request"], 60 / lim["data_per_min"] + 0.05
        self.last_err = 0.0

    def run(self):
        while not self.stop.is_set():
            t0 = time.time()
            syms = sorted(self.eng.polled)
            if syms and t0 >= self.open_ts - 60:
                for i in range(0, len(syms), self.per):
                    try:
                        r = self.fy.quotes({"symbols": ",".join(syms[i:i + self.per])}) or {}
                        now = int(time.time())
                        for d in r.get("d", []):
                            if d.get("s") == "ok" and d.get("v"):
                                self.q.put((d["n"], now, map_fields(d["v"], self.cfg["quote_fields"])))
                        if r.get("s") not in (None, "ok") and time.time() - self.last_err > 300:
                            self.last_err = time.time()
                            log(f"quotes: {r.get('code')} {r.get('message')}")
                    except Exception as e:
                        if time.time() - self.last_err > 300:
                            self.last_err = time.time()
                            log(f"quotes failed: {e}")
                    if self.stop.wait(self.gap):
                        return
            self.stop.wait(max(1.0, self.cfg["session"]["poll_seconds"] - (time.time() - t0)))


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


def ensure_prior(cfg: dict, store, fy, day: str, beat) -> None:
    """BOT 3 needs last session's Prior score, BOT 4 (ORB) its consolidation setups — both from the evening job.
    If it didn't run (or ran before a bot existed), run it now."""
    try:
        bots = [s for s in store.load_strategies(day) if s["enabled"] and (s["rule"] or {}).get("mode") in ("day_type", "orb")]
        if not bots:
            return
        prev = (datetime.fromisoformat(day).date() - timedelta(days=1))
        while prev.weekday() >= 5:
            prev -= timedelta(days=1)
        prev_s, missing = prev.isoformat(), []
        for s in bots:
            got = store.load_prior(day) if s["rule"]["mode"] == "day_type" else store.load_orb_setups(s["strategy_id"], day)
            if not got or got["as_of"] < prev_s:
                missing.append(f"{s['name']} (latest: {got['as_of'] if got else 'none'})")
        if not missing:
            return
        log(f"evening job output missing for {', '.join(missing)} — computing it now")
        out = prior.run(cfg, store, fy, log, beat)
        event(store, "system", f"Evening job (Prior scores, ORB setups) run in the morning for {', '.join(missing)} — "
                               f"as of {out['as_of']}, {out['stocks']} stocks")
    except Exception as e:
        log(f"Prior score failed: {e}")
        event(store, "system", f"Day-Type Prior score failed: {e}"[:500], "error")


def pick_run(cfg: dict, day: str, now: float, max_wait: float) -> str | None:
    """The session a clock-based trigger should run: one already in its window (the later-started if two overlap),
    else the next one starting within max_wait, else None."""
    runs = [r for r in cfg["session"]["runs"] if now < at(day, r["stop_ist"])]
    started = [r for r in runs if at(day, r["start_ist"]) <= now]
    if started:
        return max(started, key=lambda r: at(day, r["start_ist"]))["name"]
    soon = [r for r in runs if at(day, r["start_ist"]) - now <= max_wait]
    return min(soon, key=lambda r: at(day, r["start_ist"]))["name"] if soon else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, choices=["am", "pm", "auto"],
                    help="auto = the session due now by the clock (scheduled triggers, which GitHub can fire hours late)")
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

    max_wait = cfg["engine"]["max_wait_minutes"] * 60
    if args.run == "auto":
        args.run = pick_run(cfg, day, time.time(), max_wait)
        if args.run is None:
            log(f"no session starts within {cfg['engine']['max_wait_minutes']} min — this trigger exits (late or early schedule)")
            return 0
        log(f"scheduled trigger -> {args.run} run")
    run_cfg = next(r for r in cfg["session"]["runs"] if r["name"] == args.run)
    start, stop = at(day, run_cfg["start_ist"]), at(day, run_cfg["stop_ist"])
    if time.time() >= stop:
        log(f"{args.run} run window already over ({run_cfg['stop_ist']} IST) — nothing to do")
        return 0
    if not args.no_wait and start - time.time() > max_wait:
        # Waiting would hold the one-at-a-time queue and block the session before this one.
        log(f"{args.run} run starts at {run_cfg['start_ist']} IST, over {cfg['engine']['max_wait_minutes']} min away — "
            f"this trigger exits; the dispatch/backup triggers near the start will run it")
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

    def release():
        """Cancelled by hand: make the run look stale so the next trigger takes over at once (not 'finished',
        which would stop any trigger from running it today)."""
        try:
            store._req("PATCH", "engine_runs", params=run_key, body={"heartbeat_at": "1970-01-01T00:00:00+00:00"},
                       prefer="return=minimal")
        except Exception as e:
            log(f"(run release not stored: {e})")

    cancelled = []

    def on_cancel(signum, frame):
        # GitHub's Cancel sends SIGINT, then SIGTERM a few seconds later, then kills the job
        if not cancelled:
            cancelled.append(signum)
            raise KeyboardInterrupt
    signal.signal(signal.SIGINT, on_cancel)
    signal.signal(signal.SIGTERM, on_cancel)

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
        ensure_prior(cfg, store, fy, day, beat)

    feed = FyersFeed(creds.client_id, toks.access_token, cfg["feed_fields"], log)

    def quote(symbols):
        r = fy.quotes({"symbols": ",".join(symbols[:cfg["fyers"]["limits"][cfg["fyers"]["plan"]]["quotes_per_request"]])})
        return {d["n"]: float(d["v"]["lp"]) for d in (r or {}).get("d", []) if d.get("s") == "ok" and d.get("v", {}).get("lp")}

    pace = {"lock": threading.Lock(), "last": 0.0,
            "gap": 60 / (cfg["fyers"]["limits"][cfg["fyers"]["plan"]]["data_per_min"] - cfg["prior"]["calls_headroom_per_min"])}

    def history(sym: str, res: str, t0: int, t1: int) -> list:
        """Fyers candles for one symbol (ORB's 9:15–9:35 candles for stocks not streamed from the open). Paced under
        the per-minute data limit, leaving room for the quote poller."""
        with pace["lock"]:
            wait = pace["last"] + pace["gap"] - time.time()
            if wait > 0:
                time.sleep(wait)
            pace["last"] = time.time()
        r = fy.history({"symbol": sym, "resolution": res, "date_format": "0", "range_from": str(t0), "range_to": str(t1),
                        "cont_flag": "1"}) or {}
        if r.get("s") != "ok":
            raise RuntimeError(r.get("message") or r.get("s"))
        return r.get("candles") or []

    eng = Engine(cfg, store, day, args.run, quote_fn=quote, subscribe_fn=feed.subscribe, history_fn=history)
    eng.background = lambda fn: threading.Thread(target=fn, daemon=True, name="module-fetch").start()
    eng.start(int(time.time()))
    warm_history(fy, eng, cfg, day)
    beat()
    # Hand-over: an earlier run still trading (am until 12:20) keeps the desk; this run takes it once that one stops,
    # reloading positions and bot state that run saved on shutdown.
    handover = max((at(day, r["stop_ist"]) for r in cfg["session"]["runs"] if at(day, r["start_ist"]) < start < at(day, r["stop_ist"])),
                   default=0)
    if handover and time.time() < handover + 20:
        log(f"warm-up done; waiting for the earlier run to stop at {datetime.fromtimestamp(handover, IST):%H:%M} IST")
        while time.time() < handover + 20:
            time.sleep(5)
            beat()
        eng.reload(int(time.time()))
    feed.start()
    poller = QuotePoller(fy, cfg, eng, feed.q, at(day, cfg["session"]["market_open"]))
    poller.start()
    # 5-minute history (≈4–6 min for the F&O list) loads in the background: stops, exits and the feed run meanwhile;
    # rules that read it simply don't fire until it is in.
    for sym in list(eng.polled):
        eng.market.sym(sym)                    # create entries here: the loader thread then only fills them in
    threading.Thread(target=lambda: _safe(warm_5m, fy, eng, cfg, day), daemon=True).start()

    no_tick_deadline = at(day, cfg["session"]["market_open"]) + 10 * 60
    log(f"live until {run_cfg['stop_ist']} IST — {len(eng.subscribed)} streamed, {len(eng.polled)} polled")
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
    except KeyboardInterrupt:
        log("cancelled — run released so the next trigger can start now")
    finally:
        if cancelled:
            release()                                  # first: the job is killed seconds after the cancel
        poller.stop.set()
        feed.close()
        guarded(eng.shutdown)
        if not cancelled:
            upload_ticks(cfg, key, day, args.run, eng.tick_log)
            # Only a clean exit closes the run; after a crash the heartbeat goes stale and a backup trigger takes over.
            beat(finished=clean)
    return 0


if __name__ == "__main__":
    sys.exit(main())
