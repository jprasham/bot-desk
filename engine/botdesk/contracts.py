"""Rule instrument -> tradable Fyers tickers, from the day's instruments table."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass
class Contract:
    symbol: str
    underlying: str
    spot: str                       # spot/index ticker used for 'underlying'
    type: str                       # equity | future | option
    exchange: str
    lot_size: int
    expiry: str | None = None
    expiry_ts: int | None = None
    strike: float | None = None
    right: str | None = None
    action: str | None = None       # option legs: buy | sell
    ratio: int = 1


def pick_expiry(expiries: list[str], which: str) -> str | None:
    """Same rule as universe.ts pickExpiry."""
    e = sorted(set(expiries))
    if not e:
        return None
    if which in ("current_week", "near"):
        return e[0]
    if which in ("next_week", "next"):
        return e[1] if len(e) > 1 else None
    if which == "far":
        return e[2] if len(e) > 2 else None
    months = sorted({x[:7] for x in e})
    target = months[0] if which == "current_month" else (months[1] if len(months) > 1 else None)
    if not target:
        return None
    return [x for x in e if x[:7] == target][-1]


class Resolver:
    def __init__(self, rows: list[dict], index_underlyings: dict[str, str]):
        self.rows, self.idx = rows, index_underlyings

    def spot(self, name: str, exchange: str) -> str:
        return self.idx.get(name) or f"{exchange}:{name}-EQ"

    def _rows(self, name, exchange, typ, right=None):
        return [r for r in self.rows if r["underlying"] == name and r["exchange"] == exchange and r["type"] == typ
                and (right is None or r.get("option_right") == right)]

    def equity(self, name: str, exchange: str) -> Contract | None:
        rows = self._rows(name, exchange, "equity")
        if not rows:
            return None
        return Contract(rows[0]["symbol"], name, rows[0]["symbol"], "equity", exchange, 1)

    def future(self, name: str, exchange: str, which: str) -> Contract | None:
        rows = self._rows(name, exchange, "future")
        exp = pick_expiry([r["expiry"] for r in rows if r.get("expiry")], which)
        r = next((r for r in rows if r.get("expiry") == exp), None)
        if not r:
            return None
        return Contract(r["symbol"], name, self.spot(name, exchange), "future", exchange, int(r["lot_size"]),
                        exp, r.get("expiry_ts"))

    def option_leg(self, name: str, exchange: str, leg: dict, spot_ltp: float | None,
                   quote: Callable[[list[str]], dict[str, float]] | None = None,
                   greeks: Callable[[str, float, dict], float | None] | None = None) -> Contract | None:
        rows = self._rows(name, exchange, "option", leg["right"])
        exp = pick_expiry([r["expiry"] for r in rows if r.get("expiry")], leg["expiry"])
        chain = sorted((r for r in rows if r.get("expiry") == exp), key=lambda r: float(r["strike"]))
        if not chain:
            return None
        mode, val = leg["strike"]["mode"], leg["strike"]["value"]
        pick = None
        if mode == "strike":
            pick = next((r for r in chain if float(r["strike"]) == float(val)), None)
        elif spot_ltp is None:
            return None
        elif mode == "atm_offset":
            atm_i = min(range(len(chain)), key=lambda i: abs(float(chain[i]["strike"]) - spot_ltp))
            j = atm_i + int(val)
            pick = chain[j] if 0 <= j < len(chain) else None
        elif quote is not None:
            atm_i = min(range(len(chain)), key=lambda i: abs(float(chain[i]["strike"]) - spot_ltp))
            window = chain[max(0, atm_i - 12): atm_i + 13]
            ltps = quote([r["symbol"] for r in window])
            if mode == "premium":
                priced = [r for r in window if ltps.get(r["symbol"])]
                pick = min(priced, key=lambda r: abs(ltps[r["symbol"]] - val)) if priced else None
            elif mode == "delta" and greeks is not None:
                ds = {r["symbol"]: greeks(r["symbol"], ltps.get(r["symbol"]) or 0, r) for r in window}
                ok = [r for r in window if ds[r["symbol"]] is not None]
                pick = min(ok, key=lambda r: abs(abs(ds[r["symbol"]]) - abs(val))) if ok else None
        if not pick:
            return None
        return Contract(pick["symbol"], name, self.spot(name, exchange), "option", exchange, int(pick["lot_size"]),
                        exp, pick.get("expiry_ts"), float(pick["strike"]), leg["right"], leg["action"], leg.get("ratio", 1))
