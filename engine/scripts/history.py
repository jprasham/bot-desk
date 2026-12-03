"""Download Fyers OHLC history for index/stock symbols to CSV (one file per symbol).

  python engine/scripts/history.py --symbols nifty banknifty bankex --resolution 5 --years 5 --out history/

Symbols are keys of fyers.index_symbols in config/desk.yaml or raw Fyers tickers (NSE:...).
Times are written in IST. Intraday calls are split into fyers.history_max_days_intraday chunks
and paced to the plan's data_per_sec limit.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk import config  # noqa: E402
from botdesk.fyers.auth import Credentials, get_access_token  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))


def log(msg: str) -> None:
    print(f"{datetime.now(IST):%H:%M:%S} {msg}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="+", required=True)
    ap.add_argument("--resolution", default="5")
    ap.add_argument("--years", type=float, default=5)
    ap.add_argument("--out", default="history")
    args = ap.parse_args()

    cfg = config.load()
    fy_cfg = cfg["fyers"]
    lim = fy_cfg["limits"][fy_cfg["plan"]]
    gap = 1.0 / lim["data_per_sec"] + 0.05
    chunk = fy_cfg["history_max_days_intraday"] if args.resolution.isdigit() else 365
    tickers = {s: fy_cfg["index_symbols"].get(s, s) for s in args.symbols}

    creds = Credentials(os.environ["FYERS_CLIENT_ID"], os.environ["FYERS_SECRET_KEY"], os.environ["FYERS_ID"],
                        os.environ["FYERS_PIN"], os.environ.get("FYERS_TOTP_KEY"), os.environ.get("FYERS_REDIRECT_URI") or None)
    toks = get_access_token(creds, None)
    if os.environ.get("GITHUB_ACTIONS"):
        print(f"::add-mask::{toks.access_token}", flush=True)
    log(f"Fyers login ok ({toks.method})")
    from fyers_apiv3 import fyersModel
    fy = fyersModel.FyersModel(client_id=creds.client_id, token=toks.access_token, is_async=False, log_path=tempfile.mkdtemp())

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    end = date.today()
    start = end - timedelta(days=int(args.years * 365.25))
    bad = 0
    for key, ticker in tickers.items():
        rows: dict[int, list] = {}
        a = start
        while a <= end:
            b = min(a + timedelta(days=chunk - 1), end)
            for attempt in range(4):
                time.sleep(gap * (1 + 4 * attempt))
                r = fy.history({"symbol": ticker, "resolution": args.resolution, "date_format": "1",
                                "range_from": str(a), "range_to": str(b), "cont_flag": "1"}) or {}
                if r.get("s") == "ok" or r.get("s") == "no_data":
                    break
                log(f"{ticker} {a}..{b}: retry ({r.get('code')} {r.get('message')})")
            else:
                log(f"ERROR {ticker} {a}..{b}: {r}")
                bad += 1
            for c in r.get("candles", []) or []:
                rows[int(c[0])] = c
            a = b + timedelta(days=1)
        path = out / f"{key}_{args.resolution}.csv"
        with path.open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["datetime_ist", "open", "high", "low", "close", "volume"])
            for ts in sorted(rows):
                c = rows[ts]
                w.writerow([datetime.fromtimestamp(ts, IST).strftime("%Y-%m-%d %H:%M"), *c[1:6]])
        first = datetime.fromtimestamp(min(rows), IST) if rows else None
        last = datetime.fromtimestamp(max(rows), IST) if rows else None
        log(f"{key} ({ticker}): {len(rows)} bars, {first:%Y-%m-%d} → {last:%Y-%m-%d}" if rows else f"{key} ({ticker}): NO DATA")
        if not rows:
            bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
