"""Drive an Engine from recorded tick rows exactly like the live loop: timer every second, then ticks."""
from __future__ import annotations

from botdesk.engine import TICK_FIELDS, Engine


def replay_rows(eng: Engine, rows: list[dict]) -> None:
    if not rows:
        return
    last_t = int(rows[0]["ts"]) - 1
    for r in rows:
        t = int(r["ts"])
        while last_t < t:
            last_t += 1
            eng.on_timer(last_t)
        f = {"ltp": float(r["ltp"]), **{k: float(r[k]) if r.get(k) not in (None, "") else None for k in TICK_FIELDS}}
        eng.on_tick(r["symbol"], t, f)
    eng.on_timer(last_t + 1)
