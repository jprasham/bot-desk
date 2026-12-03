"""Download Fyers OHLC history for index/stock symbols to CSV (one file per symbol).

  python engine/scripts/history.py --symbols nifty banknifty bankex --resolution 5 --years 5 --out history/ --xlsx history/data.xlsx

Symbols are keys of fyers.index_symbols in config/desk.yaml or raw Fyers tickers (NSE:...).
The start date is clamped to the plan's history limit (fyers.limits.<plan>.history_*_days).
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
    ap.add_argument("--xlsx", help="also write one workbook, a sheet per symbol")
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
    cap = lim.get("history_intraday_days" if args.resolution.isdigit() else "history_daily_days")
    if cap and start < end - timedelta(days=cap - 1):
        log(f"{fy_cfg['plan']} plan keeps {cap} days of this resolution — start moved from {start} to {end - timedelta(days=cap - 1)}")
        start = end - timedelta(days=cap - 1)
    bad = 0
    series: dict[str, tuple[str, dict]] = {}
    for key, ticker in tickers.items():
        rows: dict[int, list] = {}
        a = start
        while a <= end:
            b = min(a + timedelta(days=chunk - 1), end)
            for attempt in range(4):
                time.sleep(gap * (1 + 4 * attempt))
                r = fy.history({"symbol": ticker, "resolution": args.resolution, "date_format": "1",
                                "range_from": str(a), "range_to": str(b), "cont_flag": "1"}) or {}
                if r.get("s") in ("ok", "no_data") or r.get("code") == -50:   # -50 = bad input: retrying won't help
                    break
                log(f"{ticker} {a}..{b}: retry ({r.get('code')} {r.get('message')})")
            if r.get("s") not in ("ok", "no_data"):
                log(f"ERROR {ticker} {a}..{b}: {r}")
                bad += 1
            for c in r.get("candles", []) or []:
                rows[int(c[0])] = c
            a = b + timedelta(days=1)
        series[key] = (ticker, rows)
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
    if args.xlsx:
        write_xlsx(Path(args.xlsx), series, args.resolution, start, end, fy_cfg["plan"])
        log(f"wrote {args.xlsx}")
    return 1 if bad else 0


def write_xlsx(path: Path, series: dict, resolution: str, start: date, end: date, plan: str) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    hdr_font, hdr_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F3864")
    wb = Workbook()
    info = wb.active
    info.title = "About"
    lines = [("Source", "Fyers API v3 history (cont_flag=1)"), ("Resolution", f"{resolution}-minute" if resolution.isdigit() else resolution),
             ("Requested from", str(start)), ("To", str(end)), ("Times", "IST, bar start time"),
             ("Fyers plan", f"{plan} — intraday history is limited to the last 1 year on Standard"),
             ("Volume", "Indices carry no traded volume; Fyers reports 0")]
    for key, (ticker, rows) in series.items():
        first = datetime.fromtimestamp(min(rows), IST).strftime("%Y-%m-%d") if rows else "no data"
        last = datetime.fromtimestamp(max(rows), IST).strftime("%Y-%m-%d") if rows else ""
        lines.append((key.upper(), f"{ticker} · {len(rows)} bars · {first} → {last}"))
    for i, (k, v) in enumerate(lines, 1):
        info.cell(i, 1, k).font = Font(bold=True)
        info.cell(i, 2, v)
    info.column_dimensions["A"].width, info.column_dimensions["B"].width = 18, 80

    heads = ["Datetime (IST)", "Open", "High", "Low", "Close", "Volume"]
    for key, (ticker, rows) in series.items():
        ws = wb.create_sheet(key.upper()[:31])
        ws.append(heads)
        for c in ws[1]:
            c.font, c.fill, c.alignment = hdr_font, hdr_fill, Alignment(horizontal="center")
        for ts in sorted(rows):
            c = rows[ts]
            ws.append([datetime.fromtimestamp(ts, IST).replace(tzinfo=None), *[float(x) for x in c[1:5]], int(c[5] or 0)])
        n = ws.max_row
        for r in ws.iter_rows(min_row=2, max_row=n, min_col=1, max_col=1):
            r[0].number_format = "yyyy-mm-dd hh:mm"
        for col in range(2, 6):
            for r in ws.iter_rows(min_row=2, max_row=n, min_col=col, max_col=col):
                r[0].number_format = "#,##0.00"
        for i, w in enumerate([18, 12, 12, 12, 12, 10], 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:F{n}"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


if __name__ == "__main__":
    sys.exit(main())
