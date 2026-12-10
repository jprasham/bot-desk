"""Implements every function in indicators.json. Each returns a float, a symbol (for series), or None
when there isn't enough data — None makes the comparison false and is logged, never filled in."""
from __future__ import annotations

import math
from typing import Callable

from botdesk.market import Market, hhmm_to_secs, ist_day_start

# ----------------------------------------------------------------- option maths (Black-76 on spot/forward)
SQ2 = math.sqrt(2.0)


def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / SQ2))


def bs_price(spot: float, strike: float, t_years: float, vol: float, r: float, right: str) -> float:
    if t_years <= 0 or vol <= 0:
        return max(0.0, (spot - strike) if right == "CE" else (strike - spot))
    d1 = (math.log(spot / strike) + (r + vol * vol / 2) * t_years) / (vol * math.sqrt(t_years))
    d2 = d1 - vol * math.sqrt(t_years)
    if right == "CE":
        return spot * _ncdf(d1) - strike * math.exp(-r * t_years) * _ncdf(d2)
    return strike * math.exp(-r * t_years) * _ncdf(-d2) - spot * _ncdf(-d1)


def implied_vol(premium: float, spot: float, strike: float, t_years: float, r: float, right: str) -> float | None:
    if premium <= 0 or t_years <= 0:
        return None
    intrinsic = max(0.0, (spot - strike) if right == "CE" else (strike - spot))
    if premium < intrinsic:
        return None
    lo, hi = 1e-4, 5.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if bs_price(spot, strike, t_years, mid, r, right) > premium:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def bs_delta(spot: float, strike: float, t_years: float, vol: float, r: float, right: str) -> float:
    d1 = (math.log(spot / strike) + (r + vol * vol / 2) * t_years) / (vol * math.sqrt(t_years))
    return _ncdf(d1) if right == "CE" else _ncdf(d1) - 1


# ----------------------------------------------------------------- helpers
def _closes(bars):
    return [b.c for b in bars]


def _ema(vals: list[float], n: int) -> float | None:
    if len(vals) < n:
        return None
    k = 2 / (n + 1)
    e = sum(vals[:n]) / n
    for v in vals[n:]:
        e = v * k + e * (1 - k)
    return e


def _wilder(vals: list[float], n: int) -> float | None:
    if len(vals) < n:
        return None
    a = sum(vals[:n]) / n
    for v in vals[n:]:
        a = (a * (n - 1) + v) / n
    return a


class Indicators:
    """`ctx` supplies what the market object can't: sector map, option contract details, PCR, clock."""

    def __init__(self, market: Market, now: Callable[[], int], sector_of: Callable[[str], str | None],
                 option_info: Callable[[str], dict | None], pcr: Callable[[str], float | None],
                 spot_of: Callable[[str], str | None], risk_free: float = 0.065, market_open_secs: int = 33300):
        self.m, self.now, self.sector_of, self.option_info, self.pcr_fn = market, now, sector_of, option_info, pcr
        self.spot_of, self.r, self.open_secs = spot_of, risk_free, market_open_secs
        self._base: dict = {}                       # (symbol, day, HH:MM) -> price; fixed once the time has passed

    def call(self, name: str, args: list, shift: int = 0):
        fn = getattr(self, f"f_{name}", None)
        if fn is None:
            raise KeyError(name)
        return fn(*args, shift=shift)

    # live / today -----------------------------------------------------------
    def _snap(self, s, key, shift):
        if shift:   # "previous" value of a live field = as of the previous 1-minute close
            mins = self.m.today_minutes(s, self.now(), shift)
            if key == "ltp":
                return mins[-1].c if mins else None
            return None
        d = self.m.data.get(s)
        return d.snap.get(key) if d else None

    def f_ltp(self, s, shift=0):
        return self._snap(s, "ltp", shift)

    def f_prev_close(self, s, shift=0):
        v = self._snap(s, "prev_close", 0)
        if v is None:
            d = self.m.data.get(s)
            v = d.daily[-1].c if d and d.daily else None
        return v

    def f_day_open(self, s, shift=0):
        v = self._snap(s, "day_open", 0)
        if v is None:
            mins = self.m.today_minutes(s, self.now())
            v = mins[0].o if mins else None
        return v

    def _day_ext(self, s, shift, hi: bool):
        mins = self.m.today_minutes(s, self.now(), shift)
        d = self.m.data.get(s)
        vals = [b.h if hi else b.l for b in mins]
        if not shift and d and d.forming and d.forming.t >= ist_day_start(self.now()):
            vals.append(d.forming.h if hi else d.forming.l)
        if not shift:
            live = self._snap(s, "day_high" if hi else "day_low", 0)
            if live is not None:
                vals.append(live)
        return (max(vals) if hi else min(vals)) if vals else None

    def f_day_high(self, s, shift=0):
        return self._day_ext(s, shift, True)

    def f_day_low(self, s, shift=0):
        return self._day_ext(s, shift, False)

    def f_vwap(self, s, shift=0):
        if not shift:
            v = self._snap(s, "vwap", 0)
            if v:
                return v
        mins = self.m.today_minutes(s, self.now(), shift)
        vol = sum(b.v for b in mins)
        if vol <= 0:
            return None                              # indices have no volume -> no VWAP
        return sum((b.h + b.l + b.c) / 3 * b.v for b in mins) / vol

    def f_day_ret(self, s, shift=0):
        p, c = self.f_prev_close(s), self.f_ltp(s, shift)
        return (c / p - 1) * 100 if p and c is not None else None

    def f_gap_pct(self, s, shift=0):
        p, o = self.f_prev_close(s), self.f_day_open(s)
        return (o / p - 1) * 100 if p and o is not None else None

    def f_minutes_since_open(self, shift=0):
        now = self.now() - shift * 60
        return (now - (ist_day_start(now) + self.open_secs)) / 60

    # bar based ---------------------------------------------------------------
    def _last(self, s, tf, shift, attr):
        b = self.m.bars(s, tf, shift)
        return getattr(b[-1], attr) if b else None

    def f_open(self, s, tf, shift=0):
        return self._last(s, tf, shift, "o")

    def f_high(self, s, tf, shift=0):
        return self._last(s, tf, shift, "h")

    def f_low(self, s, tf, shift=0):
        return self._last(s, tf, shift, "l")

    def f_close(self, s, tf, shift=0):
        return self._last(s, tf, shift, "c")

    def f_volume(self, s, tf, shift=0):
        return self._last(s, tf, shift, "v")

    def f_ret(self, s, tf, shift=0):
        """% change over the last tf window: last 1m close vs the close tf ago (1d: vs previous daily close)."""
        if tf == "1d":
            return self.f_day_ret(s, shift)
        n = int(tf[:-1]) * (60 if tf.endswith("h") else 1)
        mins = self.m.bars(s, "1m", shift)
        if len(mins) <= n:
            return None
        then, now = mins[-1 - n].c, mins[-1].c
        return (now / then - 1) * 100 if then else None

    def f_sma(self, s, n, tf, shift=0):
        c = _closes(self.m.bars(s, tf, shift))
        return sum(c[-n:]) / n if len(c) >= n else None

    def f_ema(self, s, n, tf, shift=0):
        return _ema(_closes(self.m.bars(s, tf, shift)), n)

    def f_rsi(self, s, n, tf, shift=0):
        c = _closes(self.m.bars(s, tf, shift))
        if len(c) < n + 1:
            return None
        ch = [b - a for a, b in zip(c, c[1:])]
        g = _wilder([max(x, 0) for x in ch], n)
        l = _wilder([max(-x, 0) for x in ch], n)  # noqa: E741
        if g is None or l is None:
            return None
        return 100.0 if l == 0 else 100 - 100 / (1 + g / l)

    def f_atr(self, s, n, tf, shift=0):
        b = self.m.bars(s, tf, shift)
        if len(b) < n + 1:
            return None
        tr = [max(x.h - x.l, abs(x.h - p.c), abs(x.l - p.c)) for p, x in zip(b, b[1:])]
        return _wilder(tr, n)

    def f_avg_volume(self, s, n, tf, shift=0):
        v = [b.v for b in self.m.bars(s, tf, shift)]
        return sum(v[-n:]) / n if len(v) >= n else None

    def f_rel_volume(self, s, n, tf, shift=0):
        v = [b.v for b in self.m.bars(s, tf, shift)]
        if len(v) < n + 1:
            return None
        avg = sum(v[-n - 1:-1]) / n
        return v[-1] / avg if avg else None

    def _orb(self, s, minutes, shift, hi):
        now = self.now() - shift * 60
        start = ist_day_start(now) + self.open_secs
        if now < start + minutes * 60:
            return None                                # range not complete yet
        win = [b for b in self.m.today_minutes(s, self.now(), shift) if start <= b.t < start + minutes * 60]
        if len(win) < minutes:
            return None
        return max(b.h for b in win) if hi else min(b.l for b in win)

    def f_orb_high(self, s, minutes, shift=0):
        return self._orb(s, minutes, shift, True)

    def f_orb_low(self, s, minutes, shift=0):
        return self._orb(s, minutes, shift, False)

    # derivatives ---------------------------------------------------------------
    def f_oi(self, s, shift=0):
        if shift:
            mins = self.m.today_minutes(s, self.now(), shift)
            return next((b.oi for b in reversed(mins) if b.oi is not None), None)
        return self._snap(s, "oi", 0)

    def f_oi_change_pct(self, s, tf, shift=0):
        n = int(tf[:-1]) * (60 if tf.endswith("h") else 1) if tf != "1d" else None
        mins = self.m.bars(s, "1m", shift)
        ois = [b.oi for b in mins if b.oi is not None]
        if n is None or len(ois) <= n:
            return None
        return (ois[-1] / ois[-1 - n] - 1) * 100 if ois[-1 - n] else None

    def _greeks(self, s, shift):
        info = self.option_info(s)
        if not info:
            return None
        prem = self.f_ltp(s, shift)
        spot_sym = self.spot_of(s)
        spot = self.f_ltp(spot_sym, shift) if spot_sym else None
        t = (info["expiry_ts"] - (self.now() - shift * 60)) / (365 * 86400)
        if prem is None or spot is None or t <= 0:
            return None
        iv = implied_vol(prem, spot, info["strike"], t, self.r, info["right"])
        if iv is None:
            return None
        return iv, bs_delta(spot, info["strike"], t, iv, self.r, info["right"])

    def f_iv(self, s, shift=0):
        g = self._greeks(s, shift)
        return g[0] * 100 if g else None

    def f_delta(self, s, shift=0):
        g = self._greeks(s, shift)
        return g[1] if g else None

    def f_pcr(self, s, shift=0):
        return self.pcr_fn(s)

    def f_sector_index(self, s, shift=0):
        return self.sector_of(s)

    # anchored / session ---------------------------------------------------------
    def _price_at(self, s, at: str):
        """Last traded price before HH:MM today: the close of the last bar that ended by then."""
        day = ist_day_start(self.now())
        anchor = day + hhmm_to_secs(at)
        if self.now() < anchor:
            return None
        key = (s, day, at)
        if key in self._base:
            return self._base[key]
        d = self.m.data.get(s)
        if not d:
            return None
        px = next((b.c for b in reversed(d.minute) if day <= b.t and b.t + 60 <= anchor), None)
        if px is None:                                   # joined after the anchor (e.g. the afternoon run): 5-min history
            px = next((b.c for b in reversed(d.hist5) if day <= b.t and b.t + 300 <= anchor), None)
        if px is not None:
            self._base[key] = px
        return px

    def f_chg_since(self, s, at, shift=0):
        base, now = self._price_at(s, at), self.f_ltp(s, shift)
        return (now / base - 1) * 100 if base and now is not None else None

    def f_rel_volume_session(self, s, n, shift=0):
        """Volume from the open until now ÷ average volume over the same window on the last n trading days."""
        d = self.m.data.get(s)
        if shift or not d or d.last_cum_vol is None:     # cumulative day volume from the feed / quotes
            return None
        now = self.now()
        day = ist_day_start(now)
        upto = now - day                                 # seconds since midnight IST
        by_day: dict[int, float] = {}
        for b in d.hist5:
            bd = ist_day_start(b.t)
            if bd >= day:
                continue
            start = b.t - bd
            if start + 300 <= upto:
                by_day[bd] = by_day.get(bd, 0.0) + b.v
            elif start < upto:                           # the bar that straddles "now": pro rata
                by_day[bd] = by_day.get(bd, 0.0) + b.v * (upto - start) / 300
            else:
                by_day.setdefault(bd, 0.0)
        days = sorted(by_day)[-n:]
        if len(days) < n:
            return None
        avg = sum(by_day[k] for k in days) / n
        return float(d.last_cum_vol) / avg if avg > 0 else None

    def f_from_day_high(self, s, shift=0):
        hi, px = self.f_day_high(s, shift), self.f_ltp(s, shift)
        return (1 - px / hi) * 100 if hi and px is not None else None

    def f_from_day_low(self, s, shift=0):
        lo, px = self.f_day_low(s, shift), self.f_ltp(s, shift)
        return (px / lo - 1) * 100 if lo and px is not None else None

    def f_abs(self, v, shift=0):
        return abs(v)
