"""One-off fact check for universe bots: F&O stock list, Fyers index tickers, sector-list coverage,
results-calendar sources, quote fields, 5-min history. Prints everything; changes nothing."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk import config  # noqa: E402
from botdesk.fyers.auth import Credentials, get_access_token  # noqa: E402
from botdesk.reference import UA, parse_constituents  # noqa: E402

NIFTY_CSV = "https://niftyindices.com/IndexConstituent/"
CANDIDATE_CSVS = ["ind_niftyfinancelist.csv", "ind_niftyconsumerdurableslist.csv", "ind_niftyoilgaslist.csv",
                  "ind_niftyhealthcarelist.csv", "ind_nifty_privatebanklist.csv", "ind_niftyinfralist.csv",
                  "ind_niftychemicals_list.csv", "ind_niftycapitalmarkets_list.csv", "ind_niftycpselist.csv",
                  "ind_niftypselist.csv", "ind_niftycommoditieslist.csv", "ind_niftyservicelist.csv", "ind_niftymnclist.csv",
                  "ind_niftyconsumptionlist.csv", "ind_niftyindiadefence_list.csv", "ind_niftyhousing_list.csv",
                  "ind_niftytransportationlogistics_list.csv", "ind_niftyindiamanufacturing_list.csv",
                  "ind_niftyfinancialservices25_50list.csv", "ind_niftyevnewage_list.csv", "ind_niftycement_list.csv",
                  "ind_niftyindiadigital_list.csv", "ind_niftyindiatourism_list.csv", "ind_niftyipo_list.csv",
                  "ind_niftymidsmallfinancialservice_list.csv", "ind_niftycorehousing_list.csv"]


def main() -> int:
    cfg = config.load()
    sm = cfg["fyers"]["symbol_master"]
    cm = requests.get(sm["base_url"] + "NSE_CM_sym_master.json", timeout=120).json()
    fo = requests.get(sm["base_url"] + "NSE_FO_sym_master.json", timeout=120).json()
    idx = {k: (v.get("symDetails") or v.get("symbolDesc") or v.get("exSymName") or "") for k, v in cm.items() if k.endswith("-INDEX")}
    print(f"== NSE index tickers ({len(idx)})")
    for k in sorted(idx):
        print(f"  {k}  |  {idx[k]}")
    index_unds = set(cfg["fyers"]["index_underlyings"])
    fno = sorted({str(v.get("underSym", "")).upper() for k, v in fo.items() if k.endswith("FUT")} - index_unds - {""})
    print(f"== F&O stock underlyings: {len(fno)}")
    print("  " + ", ".join(fno))
    eq_missing = [s for s in fno if f"NSE:{s}-EQ" not in cm]
    print(f"  without an NSE -EQ ticker: {eq_missing}")

    covered: dict[str, str] = {}
    lists = [(s["symbol"], s["csv"]) for s in cfg["reference"]["sector_indices"]] + [(None, NIFTY_CSV + c) for c in CANDIDATE_CSVS]
    print("== sector lists (current config first, then candidates)")
    for sym, url in lists:
        try:
            r = requests.get(url, headers=UA, timeout=30)
            stocks = parse_constituents(r.text) if r.status_code == 200 else []
            hit = [s for s in stocks if s in fno]
            new = [s for s in hit if s not in covered]
            for s in hit:
                covered.setdefault(s, url.rsplit("/", 1)[-1])
            print(f"  {r.status_code} {url.rsplit('/', 1)[-1]:48s} stocks={len(stocks):3d} fno={len(hit):3d} new={len(new):3d} {sym or ''}")
            first_row = r.text.splitlines()[0][:120] if r.status_code == 200 and r.text else ""
            if sym is None and stocks == [] and r.status_code == 200:
                print(f"     first line: {first_row}")
        except Exception as e:
            print(f"  ERR {url}: {e}")
        time.sleep(0.5)
    print(f"== F&O stocks covered by any list: {len(covered)} / {len(fno)}")
    print("  NOT covered: " + ", ".join(s for s in fno if s not in covered))

    print("== results calendar sources")
    s = requests.Session()
    s.headers.update(UA)
    try:
        h = s.get("https://www.nseindia.com/", timeout=20)
        print(f"  nse home {h.status_code}")
        for path in ("/api/event-calendar", "/api/corporate-board-meetings?index=equities"):
            r = s.get("https://www.nseindia.com" + path, headers={"Referer": "https://www.nseindia.com/"}, timeout=20)
            body = r.text[:300].replace("\n", " ")
            print(f"  NSE {path}: {r.status_code} len={len(r.text)} :: {body}")
    except Exception as e:
        print(f"  NSE ERR {e}")
    try:
        r = requests.get("https://api.bseindia.com/BseIndiaAPI/api/Corpforthresults/w", timeout=20,
                         headers={**UA, "Referer": "https://www.bseindia.com/", "Origin": "https://www.bseindia.com"})
        print(f"  BSE Corpforthresults: {r.status_code} len={len(r.text)} :: {r.text[:400]}")
    except Exception as e:
        print(f"  BSE ERR {e}")

    creds = Credentials(os.environ["FYERS_CLIENT_ID"], os.environ["FYERS_SECRET_KEY"], os.environ["FYERS_ID"],
                        os.environ["FYERS_PIN"], os.environ.get("FYERS_TOTP_KEY"), os.environ.get("FYERS_REDIRECT_URI") or None)
    toks = get_access_token(creds, None)
    print(f"::add-mask::{toks.access_token}", flush=True)
    from fyers_apiv3 import fyersModel
    fy = fyersModel.FyersModel(client_id=creds.client_id, token=toks.access_token, is_async=False, log_path=tempfile.mkdtemp())
    q = fy.quotes({"symbols": "NSE:RELIANCE-EQ,NSE:NIFTY50-INDEX"})
    for d in (q or {}).get("d", []):
        print(f"== quote {d.get('n')}: {d.get('v')}")
    t = date.today()
    h = fy.history({"symbol": "NSE:RELIANCE-EQ", "resolution": "5", "date_format": "1", "range_from": str(t - timedelta(days=35)),
                    "range_to": str(t), "cont_flag": "1"})
    c = (h or {}).get("candles", [])
    print(f"== 5m history RELIANCE 35d: s={h.get('s')} candles={len(c)} first={c[:1]} last={c[-1:]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
