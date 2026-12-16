"""Prior score (BOT 3, Day-Type): one evening number per F&O stock, −3 to +4, from four checks.

  1  +1 if the stock is in any of the factor indices (config prior.factor_indices)
  2  factor indices ranked by the average of their 3- and 6-month returns:
     +1 if the stock is in one of the top N; −1 if every factor index it is in is in the bottom N
  3  sector indices ranked by 3-month return minus the Nifty's 3-month return:
     +1 if the stock's sector is in the top N; −1 if it is in the bottom N
  4  +1 within near_high_pct of its 52-week high; −1 more than far_from_high_pct below it

Months are counted in trading sessions (config). Every input is real data; a stock missing an input scores 0 on
that check and the gap is listed in the run's detail, never filled in.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone

import requests

from botdesk.reference import UA, parse_constituents

IST = timezone(timedelta(hours=5, minutes=30))


def ret(closes: list[float], n: int) -> float | None:
    """Return over the last n sessions, in %."""
    if len(closes) <= n or not closes[-1 - n]:
        return None
    return (closes[-1] / closes[-1 - n] - 1) * 100


def rank(values: dict[str, float | None]) -> list[str]:
    """Keys with a value, best first."""
    return [k for k, v in sorted(((k, v) for k, v in values.items() if v is not None), key=lambda kv: kv[1], reverse=True)]


def compute(cfg: dict, stocks: list[str], sector_of: dict[str, str], members: dict[str, set[str]],
            daily: dict[str, list[tuple[str, float, float]]]) -> tuple[list[dict], dict]:
    """stocks: F&O names. sector_of: stock -> sector index symbol. members: factor index symbol -> its stocks.
    daily: symbol -> [(ISO day, high, close)] oldest first, completed sessions only.
    Returns per-stock rows and a summary of the rankings."""
    p = cfg["prior"]
    m3, m6, yr = p["sessions"]["m3"], p["sessions"]["m6"], p["sessions"]["year"]
    nifty = cfg["fyers"]["index_symbols"]["nifty"]
    closes = {s: [r[2] for r in rows] for s, rows in daily.items()}      # rows: (day, high, close[, low])

    f_ret = {f: None for f in members}
    for f in members:
        a, b = ret(closes.get(f, []), m3), ret(closes.get(f, []), m6)
        f_ret[f] = (a + b) / 2 if a is not None and b is not None else None
    f_rank = rank(f_ret)
    n_f = p["factor_top_bottom"]
    f_top, f_bot = set(f_rank[:n_f]), set(f_rank[-n_f:]) if len(f_rank) >= 2 * n_f else set()

    n3 = ret(closes.get(nifty, []), m3)
    sectors = sorted(set(sector_of.values()))
    s_ex = {s: (ret(closes.get(s, []), m3) - n3) if n3 is not None and ret(closes.get(s, []), m3) is not None else None
            for s in sectors}
    s_rank = rank(s_ex)
    n_s = p["sector_top_bottom"]
    s_top, s_bot = set(s_rank[:n_s]), set(s_rank[-n_s:]) if len(s_rank) >= 2 * n_s else set()

    rows, gaps = [], {"no_history": [], "no_sector": []}
    for st in stocks:
        sym = f"NSE:{st}-EQ"
        ins = {f for f, names in members.items() if st in names}
        c1 = 1 if ins else 0
        if ins & f_top:
            c2 = 1
        elif ins and ins <= f_bot:
            c2 = -1
        else:
            c2 = 0
        sec = sector_of.get(st)
        if not sec:
            gaps["no_sector"].append(st)
        c3 = 1 if sec in s_top else (-1 if sec in s_bot else 0)
        h = daily.get(sym) or []
        c4, off_high = 0, None
        if len(h) >= p["min_sessions_for_high"]:
            hi = max(x[1] for x in h[-yr:])
            off_high = (1 - h[-1][2] / hi) * 100 if hi else None
            if off_high is not None:
                c4 = 1 if off_high <= p["near_high_pct"] else (-1 if off_high > p["far_from_high_pct"] else 0)
        else:
            gaps["no_history"].append(st)
        rows.append({"symbol": st, "prior": c1 + c2 + c3 + c4,
                     "detail": {"factor_member": c1, "factor_rank": c2, "sector_rank": c3, "near_high": c4,
                                "in_indices": sorted(ins), "sector": sec,
                                "off_high_pct": round(off_high, 2) if off_high is not None else None}})
    summary = {"factor_rank": [{"index": f, "avg_3m_6m_pct": round(f_ret[f], 2)} for f in f_rank],
               "factor_missing": sorted(f for f, v in f_ret.items() if v is None),
               "sector_rank": [{"index": s, "excess_3m_pct": round(s_ex[s], 2)} for s in s_rank],
               "sector_missing": sorted(s for s, v in s_ex.items() if v is None),
               "nifty_3m_pct": round(n3, 2) if n3 is not None else None,
               "factor_top": sorted(f_top), "factor_bottom": sorted(f_bot),
               "sector_top": sorted(s_top), "sector_bottom": sorted(s_bot), **gaps}
    return rows, summary


def last_completed_day(now: datetime, close_hhmm: str) -> str:
    """Today if the market has closed (daily candle final), else yesterday — candles after this are dropped."""
    t = now.astimezone(IST)
    hh, mm = map(int, close_hhmm.split(":"))
    return t.date().isoformat() if (t.hour, t.minute) >= (hh, mm) else (t.date() - timedelta(days=1)).isoformat()


def run(cfg: dict, store, fy, log=print, beat=None) -> dict:
    """Fetch constituents + daily history, score every F&O stock, store under as_of (the last session used)."""
    p = cfg["prior"]
    today = datetime.now(IST).date()
    upto = last_completed_day(datetime.now(timezone.utc), p["daily_final_after_ist"])
    # F&O stocks with an NSE cash listing (the F&O list also holds indices such as NIFTY, NIFTYNXT50)
    fno = set(store.load_fno_underlyings(today.isoformat())) - set(cfg["fyers"]["index_underlyings"])
    stocks = sorted({r["underlying"] for r in store.load_instruments(sorted(fno), types=["equity"]) if r.get("exchange", "NSE") == "NSE"})
    sector_of = store.load_sector_map()

    members, failed = {}, []
    for f in p["factor_indices"]:
        got = None
        for url in f["csv"]:
            try:
                r = requests.get(url, headers=UA, timeout=30)
                names = parse_constituents(r.text) if r.status_code == 200 else []
                if names:
                    got = (url, names)
                    break
            except Exception:
                continue
        if got:
            members[f["symbol"]] = set(got[1])
            log(f"factor {f['symbol']}: {len(got[1])} stocks ({got[0].rsplit('/', 1)[-1]})")
        else:
            failed.append(f["symbol"])
            log(f"factor {f['symbol']}: constituents not found at {f['csv']}")
    if failed:
        raise RuntimeError(f"factor index list(s) unavailable: {', '.join(failed)} — fix prior.factor_indices in config")

    syms = [f"NSE:{s}-EQ" for s in stocks] + sorted(set(sector_of.values())) + list(members) + [cfg["fyers"]["index_symbols"]["nifty"]]
    lim = cfg["fyers"]["limits"][cfg["fyers"]["plan"]]
    gap = 60 / (lim["data_per_min"] - p["calls_headroom_per_min"])     # room for a live session's quote poller
    start = today - timedelta(days=p["history_calendar_days"])
    daily, errors = {}, []
    for i, sym in enumerate(syms):
        r = fy.history({"symbol": sym, "resolution": "D", "date_format": "1", "range_from": str(start),
                        "range_to": str(today), "cont_flag": "1"}) or {}
        if r.get("s") == "ok":
            rows = []
            for c in r.get("candles", []):
                d = datetime.fromtimestamp(c[0], IST).date().isoformat()
                if d <= upto:
                    rows.append((d, float(c[2]), float(c[4]), float(c[3])))      # day, high, close, low
            daily[sym] = rows
        else:
            errors.append(f"{sym}: {r.get('message') or r.get('s')}")
        if beat and i % 50 == 49:
            beat()
        time.sleep(gap)
    nifty = cfg["fyers"]["index_symbols"]["nifty"]
    if not daily.get(nifty):
        raise RuntimeError(f"no Nifty daily history: {errors[:3]}")
    as_of = daily[nifty][-1][0]
    rows, summary = compute(cfg, stocks, sector_of, members, daily)
    summary["history_errors"] = errors[:20]
    summary["index_sessions"] = {s: len(daily.get(s, [])) for s in list(members) + [nifty]}
    summary["sessions"] = [r[0] for r in daily[nifty][-15:]]          # recent session dates (ORB corporate-action window)
    summary["orb"] = orb_setups(store, stocks, daily, as_of, log)
    store._insert("prior_scores", [{"as_of": as_of, "symbol": r["symbol"], "prior": r["prior"], "detail": r["detail"]} for r in rows],
                  upsert_on="as_of,symbol")
    store._insert("prior_runs", [{"as_of": as_of, "stocks": len(rows), "summary": summary}], upsert_on="as_of")
    dist = {}
    for r in rows:
        dist[r["prior"]] = dist.get(r["prior"], 0) + 1
    log(f"prior as of {as_of}: {len(rows)} stocks, spread {dict(sorted(dist.items()))}, "
        f"{len(errors)} history error(s); top factors {summary['factor_top']}, top sectors {summary['sector_top']}")
    return {"as_of": as_of, "stocks": len(rows), "distribution": dist, "summary": summary}


LATEST = "9999-12-31"     # load_strategies(LATEST): each bot's newest version, incl. one that starts next session


def orb_setups(store, stocks: list[str], daily: dict, as_of: str, log=print) -> dict:
    """ORB bots (rule.mode orb): each stock's consolidation setup from the same daily candles, stored in orb_setups."""
    from botdesk.orb import setups_for
    out = {}
    for s in store.load_strategies(LATEST):
        if (s["rule"] or {}).get("mode") != "orb" or not s["enabled"]:
            continue
        rows = setups_for(s["rule"], stocks, daily)
        store._insert("orb_setups", [{"as_of": as_of, "strategy_id": s["strategy_id"], **r} for r in rows], upsert_on="as_of,strategy_id,symbol")
        by: dict = {}
        for r in rows:
            by[str(r["days"] or "none")] = by.get(str(r["days"] or "none"), 0) + 1
        out[s["name"]] = by
        log(f"ORB {s['name']} setups as of {as_of}: {by}")
    return out


def is_fresh(as_of: str | None, day: str, max_age_days: int) -> bool:
    if not as_of:
        return False
    a, d = date.fromisoformat(as_of), date.fromisoformat(day)
    return a < d and (d - a).days <= max_age_days
