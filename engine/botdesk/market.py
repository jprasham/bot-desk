"""Ticks -> 1-minute bars -> any timeframe; live snapshot per symbol. Times are epoch seconds (UTC);
session alignment uses IST (UTC+5:30)."""
from __future__ import annotations

from dataclasses import dataclass, field

IST = 19800  # seconds


@dataclass
class Bar:
    t: int            # bar start, epoch seconds
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    v: float = 0.0
    oi: float | None = None


@dataclass
class SymbolData:
    minute: list[Bar] = field(default_factory=list)   # completed 1m bars, oldest first (history + today)
    forming: Bar | None = None
    daily: list[Bar] = field(default_factory=list)    # completed daily bars (history only)
    snap: dict = field(default_factory=dict)          # ltp, vwap, day_open/high/low, prev_close, oi, volume_today, ts
    last_cum_vol: float | None = None
    hist5: list[Bar] = field(default_factory=list)    # 5-minute history (volume profile, early-day prices)


def ist_day_start(t: int) -> int:
    """Epoch of 00:00 IST for the IST day containing t."""
    return (t + IST) // 86400 * 86400 - IST


def hhmm_to_secs(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 3600 + int(m) * 60


class Market:
    def __init__(self, market_open: str = "09:15"):
        self.open_secs = hhmm_to_secs(market_open)
        self.data: dict[str, SymbolData] = {}

    def sym(self, s: str) -> SymbolData:
        return self.data.setdefault(s, SymbolData())

    # ------------------------------------------------------------------ input
    def on_tick(self, symbol: str, ts: int, ltp: float, cum_volume: float | None = None, **snap) -> list[Bar]:
        """Updates the forming bar; returns bars this tick closed (0 or 1)."""
        d = self.sym(symbol)
        closed = []
        start = ts // 60 * 60
        if d.forming and start > d.forming.t:
            d.minute.append(d.forming)
            closed.append(d.forming)
            d.forming = None
        vol = 0.0
        if cum_volume is not None:
            if d.last_cum_vol is not None and cum_volume >= d.last_cum_vol:
                vol = cum_volume - d.last_cum_vol
            d.last_cum_vol = cum_volume
        oi = snap.get("oi")
        if d.forming is None:
            d.forming = Bar(start, ltp, ltp, ltp, ltp, vol, oi)
        else:
            f = d.forming
            f.h, f.l, f.c, f.v = max(f.h, ltp), min(f.l, ltp), ltp, f.v + vol
            if oi is not None:
                f.oi = oi
        d.snap.update({k: v for k, v in snap.items() if v is not None})
        d.snap["ltp"], d.snap["ts"] = ltp, ts
        return closed

    def roll(self, now: int) -> list[tuple[str, Bar]]:
        """Close every forming bar whose minute has ended (no tick needed)."""
        out = []
        for s, d in self.data.items():
            if d.forming and now >= d.forming.t + 60:
                d.minute.append(d.forming)
                out.append((s, d.forming))
                d.forming = None
        return out

    def load_minute_history(self, symbol: str, candles: list[list]) -> None:
        """Fyers history candles [ts, o, h, l, c, v] (resolution 1)."""
        d = self.sym(symbol)
        have = {b.t for b in d.minute}
        d.minute = sorted(d.minute + [Bar(int(c[0]), c[1], c[2], c[3], c[4], c[5] if len(c) > 5 else 0)
                                      for c in candles if int(c[0]) not in have], key=lambda b: b.t)

    def load_5m_history(self, symbol: str, candles: list[list]) -> None:
        """Fyers history candles [ts, o, h, l, c, v] (resolution 5)."""
        self.sym(symbol).hist5 = sorted((Bar(int(c[0]), c[1], c[2], c[3], c[4], c[5] if len(c) > 5 else 0) for c in candles),
                                        key=lambda b: b.t)

    def load_daily_history(self, symbol: str, candles: list[list], today_start: int) -> None:
        self.sym(symbol).daily = [Bar(int(c[0]), c[1], c[2], c[3], c[4], c[5] if len(c) > 5 else 0)
                                  for c in candles if int(c[0]) < today_start]

    # ------------------------------------------------------------------ queries
    def bars(self, symbol: str, tf: str, shift: int = 0) -> list[Bar]:
        """Completed bars of tf ('15m', '1h', '1d'), after dropping the last `shift` 1-minute bars."""
        d = self.data.get(symbol)
        if not d:
            return []
        if tf == "1d":
            return d.daily[: len(d.daily) - shift] if shift else list(d.daily)
        n = int(tf[:-1]) * (60 if tf.endswith("h") else 1)
        mins = d.minute[: len(d.minute) - shift] if shift else d.minute
        if not mins:
            return []
        if n == 1:
            return list(mins)
        out: list[Bar] = []
        cur: Bar | None = None
        cur_key = None
        for b in mins:
            day_open = ist_day_start(b.t) + self.open_secs
            key = day_open + (b.t - day_open) // (n * 60) * n * 60
            if key != cur_key:
                if cur:
                    out.append(cur)
                cur, cur_key = Bar(key, b.o, b.h, b.l, b.c, b.v, b.oi), key
            else:
                cur.h, cur.l, cur.c, cur.v = max(cur.h, b.h), min(cur.l, b.l), b.c, cur.v + b.v
                if b.oi is not None:
                    cur.oi = b.oi
        # the last bucket is complete only if its final minute is in
        last_minute_end = mins[-1].t + 60
        if cur and last_minute_end >= cur_key + n * 60:
            out.append(cur)
        return out

    def today_minutes(self, symbol: str, now: int, shift: int = 0) -> list[Bar]:
        d = self.data.get(symbol)
        if not d:
            return []
        start = ist_day_start(now)
        mins = d.minute[: len(d.minute) - shift] if shift else d.minute
        return [b for b in mins if b.t >= start]
