"""Fyers probe — answers "can this whole design run from a GitHub-hosted runner?"

Steps (each recorded pass/fail in probe_report.json + the job summary; no secrets written):
  1  runner public IP
  2  login: refresh-token path (if FYERS_REFRESH_TOKEN set), else headless TOTP login
  3  refresh-token round trip using the refresh token just issued
  4  profile
  5  symbol masters: record counts + the exact field names, pick test instruments
  6  quotes: indices, a stock, nearest NIFTY future, ATM NIFTY CE/PE, ATM SENSEX CE
  7  1-min history
  8  option chain with greeks
  9  data websocket for --ws-seconds: ticks per symbol, message fields

Env: FYERS_CLIENT_ID FYERS_SECRET_KEY FYERS_ID FYERS_PIN FYERS_TOTP_KEY
     [FYERS_REDIRECT_URI] [FYERS_REFRESH_TOKEN]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk import config  # noqa: E402
from botdesk.fyers.auth import Credentials, FyersAuthError, get_access_token, refresh_access_token  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
IN_GHA = os.environ.get("GITHUB_ACTIONS") == "true"
report: dict = {"started_ist": datetime.now(IST).isoformat(timespec="seconds"), "steps": []}


def mask(value: str | None) -> None:
    if value and IN_GHA:
        print(f"::add-mask::{value}", flush=True)


def step(name: str):
    def deco(fn):
        def run(*a, **kw):
            t0 = time.time()
            rec = {"step": name}
            try:
                out = fn(*a, **kw)
                rec.update(ok=True, **(out.get("_report", {}) if isinstance(out, dict) else {}))
                return out
            except Exception as e:  # recorded, probe continues where it can
                rec.update(ok=False, error=f"{type(e).__name__}: {e}")
                if isinstance(e, FyersAuthError):
                    rec["auth_step"] = e.step
                return None
            finally:
                rec["secs"] = round(time.time() - t0, 2)
                report["steps"].append(rec)
                print(("PASS " if rec["ok"] else "FAIL ") + name + ("" if rec["ok"] else f"  {rec['error']}"), flush=True)
        return run
    return deco


def creds_from_env() -> Credentials:
    need = ["FYERS_CLIENT_ID", "FYERS_SECRET_KEY", "FYERS_ID", "FYERS_PIN"]
    missing = [k for k in need if not os.environ.get(k)]
    if missing:
        sys.exit(f"Missing env: {', '.join(missing)}")
    return Credentials(client_id=os.environ["FYERS_CLIENT_ID"], secret_key=os.environ["FYERS_SECRET_KEY"],
                       fy_id=os.environ["FYERS_ID"], pin=os.environ["FYERS_PIN"],
                       totp_key=os.environ.get("FYERS_TOTP_KEY") or None,
                       redirect_uri=os.environ.get("FYERS_REDIRECT_URI") or None)


@step("runner_ip")
def runner_ip():
    ip = requests.get("https://api.ipify.org", timeout=10).text.strip()
    return {"_report": {"ip": ip}}


@step("login")
def login(creds):
    toks = get_access_token(creds, os.environ.get("FYERS_REFRESH_TOKEN") or None)
    mask(toks.access_token)
    mask(toks.refresh_token)
    return {"tokens": toks, "_report": {"method": toks.method, "refresh_token_issued": bool(toks.refresh_token),
                                        "trail": toks.trail}}


@step("refresh_round_trip")
def refresh_round_trip(creds, refresh_token):
    if not refresh_token:
        raise RuntimeError("no refresh_token in login response")
    trail: list = []
    tok = refresh_access_token(creds, refresh_token, trail)
    mask(tok)
    return {"_report": {"trail": trail}}


def fyers_model(creds, token):
    from fyers_apiv3 import fyersModel
    return fyersModel.FyersModel(client_id=creds.client_id, token=token, is_async=False,
                                 log_path=tempfile.mkdtemp())


def must_ok(resp: dict, what: str) -> dict:
    if not isinstance(resp, dict) or resp.get("s") != "ok":
        raise RuntimeError(f"{what}: {json.dumps(resp)[:300]}")
    return resp


@step("profile")
def profile(fy):
    r = must_ok(fy.get_profile(), "profile")
    return {"_report": {"fields": sorted((r.get("data") or {}).keys())}}


def _find(rec: dict, *needles: str):
    """Value of the first key containing any needle (case-insensitive)."""
    for k, v in rec.items():
        if any(n in k.lower() for n in needles):
            return v
    return None


@step("symbol_masters")
def symbol_masters():
    cfg = config.load()["fyers"]["symbol_master"]
    masters, rep = {}, {}
    for fname in cfg["files"]:
        r = requests.get(cfg["base_url"] + fname, timeout=60)
        r.raise_for_status()
        data = r.json()
        masters[fname] = data
        first_key = next(iter(data))
        rep[fname] = {"count": len(data), "sample_ticker": first_key,
                      "fields": sorted(data[first_key].keys()) if isinstance(data[first_key], dict) else None}
    return {"masters": masters, "_report": {"files": rep}}


def pick_instruments(masters: dict, nifty_ltp: float | None, sensex_ltp: float | None) -> dict:
    now = time.time()
    picks: dict = {"equity": "NSE:RELIANCE-EQ"}

    def contracts(fname, prefix, suffixes):
        out = []
        for tick, rec in masters.get(fname, {}).items():
            if not tick.startswith(prefix) or not tick.endswith(suffixes):
                continue
            exp = _find(rec, "expiry")
            try:
                exp = float(exp)
            except (TypeError, ValueError):
                continue
            if exp > now:
                out.append((exp, tick, rec))
        return sorted(out)

    futs = contracts("NSE_FO_sym_master.json", "NSE:NIFTY", ("FUT",))
    futs = [f for f in futs if f[1][len("NSE:NIFTY"):len("NSE:NIFTY") + 2].isdigit()]  # NIFTY only, not NIFTYNXT/BANK
    if futs:
        picks["future"] = futs[0][1]

    def atm(fname, prefix, right, ltp):
        opts = contracts(fname, prefix, (right,))
        opts = [o for o in opts if o[1][len(prefix):len(prefix) + 2].isdigit()]
        if not opts or ltp is None:
            return None
        nearest = opts[0][0]
        same = [o for o in opts if o[0] == nearest]
        return min(same, key=lambda o: abs(float(_find(o[2], "strike") or 0) - ltp))[1]

    picks["nifty_ce"] = atm("NSE_FO_sym_master.json", "NSE:NIFTY", "CE", nifty_ltp)
    picks["nifty_pe"] = atm("NSE_FO_sym_master.json", "NSE:NIFTY", "PE", nifty_ltp)
    picks["sensex_ce"] = atm("BSE_FO_sym_master.json", "BSE:SENSEX", "CE", sensex_ltp)
    return {k: v for k, v in picks.items() if v}


@step("quotes")
def quotes(fy, symbols):
    r = must_ok(fy.quotes({"symbols": ",".join(symbols)}), "quotes")
    out = {}
    for d in r.get("d", []):
        v = d.get("v") or {}
        out[d.get("n")] = {"s": d.get("s"), "lp": v.get("lp")}
    sample_fields = sorted((r["d"][0].get("v") or {}).keys()) if r.get("d") else []
    return {"ltp": {k: v["lp"] for k, v in out.items()}, "_report": {"quotes": out, "fields": sample_fields}}


@step("history_1m")
def history(fy, symbol):
    today = datetime.now(IST).date()
    r = must_ok(fy.history({"symbol": symbol, "resolution": "1", "date_format": "1",
                            "range_from": str(today - timedelta(days=5)), "range_to": str(today),
                            "cont_flag": "1"}), "history")
    candles = r.get("candles") or []
    last = candles[-1] if candles else None
    return {"_report": {"symbol": symbol, "candles": len(candles),
                        "last": datetime.fromtimestamp(last[0], IST).isoformat() if last else None}}


@step("option_chain")
def option_chain(fy, underlying):
    r = must_ok(fy.optionchain({"symbol": underlying, "strikecount": 2, "timestamp": "", "greeks": 1}), "optionchain")
    data = r.get("data") or {}
    chain = data.get("optionsChain") or []
    leg = next((c for c in chain if c.get("option_type") in ("CE", "PE")), chain[0] if chain else {})
    return {"_report": {"underlying": underlying, "rows": len(chain), "data_keys": sorted(data.keys()),
                        "row_fields": sorted(leg.keys())}}


@step("data_websocket")
def websocket(creds, token, symbols, seconds):
    from fyers_apiv3.FyersWebsocket import data_ws
    counts = {s: 0 for s in symbols}
    first_fields: dict = {}
    errors: list = []
    connected = threading.Event()

    def on_message(msg):
        sym = msg.get("symbol") if isinstance(msg, dict) else None
        if sym in counts:
            counts[sym] += 1
            first_fields.setdefault("fields", sorted(msg.keys()))

    def on_connect():
        connected.set()
        sock.subscribe(symbols=symbols, data_type="SymbolUpdate")

    sock = data_ws.FyersDataSocket(access_token=f"{creds.client_id}:{token}", log_path=tempfile.mkdtemp(),
                                   litemode=False, write_to_file=False, reconnect=False,
                                   on_connect=on_connect, on_message=on_message,
                                   on_error=lambda m: errors.append(str(m)[:200]), on_close=lambda m: None)
    sock.connect()
    if not connected.wait(20):
        raise RuntimeError(f"no connect within 20s; errors={errors[:3]}")
    time.sleep(seconds)
    sock.close_connection()
    now = datetime.now(IST)
    market_open = now.weekday() < 5 and "09:15" <= now.strftime("%H:%M") <= "15:30"
    if market_open and not any(counts.values()):
        raise RuntimeError(f"connected but 0 ticks during market hours; errors={errors[:3]}")
    return {"_report": {"seconds": seconds, "market_open": market_open, "ticks": counts,
                        "msg_fields": first_fields.get("fields"), "errors": errors[:5]}}


def write_outputs(path: Path):
    path.write_text(json.dumps(report, indent=2, default=str))
    # Also into the log: artifacts may not be reachable from every tool. The report holds no secrets
    # (tokens are never added to it), only step results, field names, IP and LTPs.
    print("::group::probe_report.json\n" + json.dumps(report, default=str) + "\n::endgroup::", flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    lines = ["## Fyers probe", "", f"Started {report['started_ist']} IST", "", "| Step | Result | Detail |", "|---|---|---|"]
    for s in report["steps"]:
        detail = s.get("error") or ", ".join(f"{k}={v}" for k, v in s.items()
                                              if k in ("ip", "method", "candles", "rows", "market_open", "refresh_token_issued"))
        lines.append(f"| {s['step']} | {'✅' if s['ok'] else '❌'} | {str(detail)[:180]} |")
    lines += ["", "Full field lists and the auth trail are in the `probe-report` artifact."]
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    print("\n".join(lines))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ws-seconds", type=int, default=60)
    ap.add_argument("--out", default="probe_report.json")
    args = ap.parse_args()

    creds = creds_from_env()
    try:
        runner_ip()
        auth = login(creds)
        if not auth:
            return
        toks = auth["tokens"]
        if toks.method == "totp" and config.load()["fyers"].get("refresh_token_api_enabled"):
            refresh_round_trip(creds, toks.refresh_token)
        fy = fyers_model(creds, toks.access_token)
        profile(fy)
        idx = config.load()["fyers"]["index_symbols"]
        q = quotes(fy, list(idx.values()))
        ltp = (q or {}).get("ltp", {})
        sm = symbol_masters()
        picks = pick_instruments(sm["masters"], ltp.get(idx["nifty"]), ltp.get(idx["sensex"])) if sm else {"equity": "NSE:RELIANCE-EQ"}
        report["picks"] = picks
        quotes(fy, list(picks.values()))
        quotes(fy, [x["symbol"] for x in config.load()["reference"]["sector_indices"]])   # confirm sector index tickers
        history(fy, picks["equity"])
        option_chain(fy, idx["nifty"])
        websocket(creds, toks.access_token, list(picks.values()) + [idx["nifty"], idx["sensex"]], args.ws_seconds)
    except Exception:
        report["fatal"] = traceback.format_exc()[-1500:]
    finally:
        write_outputs(Path(args.out))
        failed = [s["step"] for s in report["steps"] if not s["ok"]]
        if failed or report.get("fatal"):
            sys.exit(1)


if __name__ == "__main__":
    main()
