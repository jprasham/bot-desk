"""BOT 4 — ORB: opening-range breakout from a daily consolidation (rule.mode: orb; every number lives in rule.orb).

Evening (with the Prior job, botdesk/prior.py):  per F&O stock, try daily windows (longest first); a window qualifies when
  its high−low range ≤ k × ATR(14) of the sessions before it -> Resistance / Support / ATR, stored in orb_setups.
Before 9:15:  drop stocks with results today or in the previous session, or a split/bonus/rights ex-date in the last
  N sessions; no results calendar or corporate actions -> no entries today (error on the Desk).
At 9:35:  candle 1 (9:15–9:20) opens above Resistance, by at most max_gap_atr × ATR; its range ≤ max_c1_range_atr × ATR;
  candles 2–4 close inside candle 1's range -> armed with a stop-buy at C1 high + tick.
Ticks:    first trade at/above the trigger fills (that price, not the trigger); Nifty above its open; slots / sector /
  notional caps / daily loss budget; a 5-min close below C1 low or a touch of Support cancels the setup.
Exit:     stop = Support (moved to entry at +breakeven_r × R), target = entry + target_r × R, else 15:15.
"""
from __future__ import annotations

import math
import uuid

from botdesk.broker import Order
from botdesk.market import hhmm_to_secs, ist_day_start
from botdesk.prior import is_fresh
from botdesk.risk import EntryRequest, check_entry

WAIT_CHECKS = {"pm_stand_down", "regime", "direction", "desk_limits"}     # rejections that keep the setup armed
LABEL = {"stop": "STOP", "target": "TARGET", "breakeven_stop": "BREAKEVEN", "square_off": "TIME", "carried_over": "TIME"}


# ------------------------------------------------------------------ evening: consolidation setup
def true_ranges(rows: list[tuple]) -> list[float]:
    """rows: (day, high, close, low) oldest first -> TR for every row after the first."""
    return [max(h - l, abs(h - rows[i - 1][2]), abs(l - rows[i - 1][2])) for i, (_, h, _, l) in enumerate(rows) if i]


def setup(rows: list[tuple], p: dict) -> dict:
    """The first (longest) qualifying window over completed daily rows (day, high, close, low), oldest first.
    Returns {days, resistance, support, atr, k, tried} — days None when no window qualifies."""
    n_atr, tried = p["atr_period"], []
    for w in p["windows"]:
        n, k = w["days"], w["k"]
        if len(rows) < n + n_atr + 1:
            tried.append({"days": n, "why": f"only {len(rows)} sessions"})
            continue
        win, pre = rows[-n:], rows[-n - n_atr - 1:-n]               # ATR: the n_atr sessions before the window
        atr = sum(true_ranges(pre)) / n_atr
        hi, lo = max(r[1] for r in win), min(r[3] for r in win)
        t = {"days": n, "range": round(hi - lo, 2), "atr": round(atr, 2), "limit": round(k * atr, 2)}
        tried.append(t)
        if atr > 0 and hi - lo <= k * atr:
            return {"days": n, "resistance": hi, "support": lo, "atr": round(atr, 4), "k": k, "tried": tried}
    return {"days": None, "tried": tried}


def setups_for(rule: dict, stocks: list[str], daily: dict[str, list[tuple]]) -> list[dict]:
    p = rule["orb"]
    out = []
    for st in stocks:
        s = setup(daily.get(f"NSE:{st}-EQ") or [], p)
        out.append({"symbol": st, "days": s["days"], "resistance": s.get("resistance"), "support": s.get("support"),
                    "atr": s.get("atr"), "k": s.get("k"), "detail": {"tried": s["tried"]}})
    return out


# ------------------------------------------------------------------ live
class ORB:
    def __init__(self, eng, bot):
        self.e, self.bot, self.p = eng, bot, bot.rule["orb"]
        self.cap = float(bot.rule["size"]["capital_inr"])
        self.by_sym: dict[str, str] = {}          # NSE:X-EQ -> X (watched stocks)
        self.warned: set[str] = set()
        self.last_summary = 0
        self.started_at = 0
        self.fetched: dict = {}                    # symbol -> Fyers 5-min candles (or the error) for the others
        self.fetch_done = True
        self.reasons: dict = {}

    @property
    def st(self) -> dict:
        return self.bot.state.day

    @property
    def nifty(self) -> str:
        return self.e.cfg["fyers"]["index_symbols"]["nifty"]

    def _pct(self, key: str) -> float:
        return self.p[key] / 100 * self.cap

    def _event(self, kind, msg, sym=None, level="info", data=None):
        self.e.event(kind, f"{self.bot.name}: {msg}", self.bot.id, sym, level=level, data=data)

    def _error(self, msg: str) -> None:
        self.st["error"] = msg
        self.bot.state.status_reason = msg
        self.e._save_bot(self.bot)
        self._event("risk", f"{msg} — no entries today", level="error")

    # ------------------------------------------------------------------ before 9:15
    def start(self) -> None:
        e = self.e
        self.started_at = e.now
        if "watch" not in self.st:
            self._prepare()
        self.by_sym = {f"NSE:{u}-EQ": u for u in self.st.get("watch", {})}
        if self.st.get("pending") and e.history_fn:                    # restarted while 9:35 candles were being fetched
            syms = [f"NSE:{u}-EQ" for u in self.st["pending"]]
            self.fetch_done = False
            e.background(lambda: self._fetch(syms))

    def _prepare(self) -> None:
        e, p, day = self.e, self.p, self.e.day
        self.st.update(watch={}, excluded={}, armed={}, dropped={}, realized_net=0.0, killed=False)
        s = e.store.load_orb_setups(self.bot.id, day)
        if not s or not is_fresh(s["as_of"], day, e.cfg["prior"]["max_age_days"]):
            return self._error(f"no consolidation setups from the last session (latest: {s['as_of'] if s else 'none'})")
        self.st["as_of"] = s["as_of"]
        ex = p["exclusions"]
        res_today = e.results_today
        if ex["results_today"] and res_today is None:
            return self._error("today's results calendar isn't loaded")
        res_prev = e.store.load_results_today(s["as_of"]) if ex["results_prev_session"] else set()
        if res_prev is None:
            return self._error(f"the results calendar for {s['as_of']} (previous session) wasn't loaded")
        sessions = (e.store.load_sessions(s["as_of"]) or [])
        n_ca = ex["corporate_action_sessions"]
        if len(sessions) < n_ca:
            return self._error("session dates for the corporate-action check aren't available")
        since = sessions[-n_ca]
        ca = e.store.load_corporate_actions(day, since)
        if ca is None:
            return self._error("today's corporate actions (split / bonus / rights) aren't loaded")
        ca_by = {}
        for sym, d, why in ca:
            ca_by.setdefault(sym, f"{why[:60]} (ex {d})")
        universe = {t.underlying for t in self.bot.targets if t.sym}
        counts: dict = {}
        for und, row in s["setups"].items():
            if und not in universe or row.get("days") is None:
                continue
            why = ("results today" if und in (res_today or set()) else
                   f"results on {s['as_of']}" if und in res_prev else ca_by.get(und))
            if why:
                self.st["excluded"][und] = why
                continue
            self.st["watch"][und] = {"days": row["days"], "res": float(row["resistance"]), "sup": float(row["support"]),
                                     "atr": float(row["atr"])}
            counts[row["days"]] = counts.get(row["days"], 0) + 1
        e._save_bot(self.bot)
        by = ", ".join(f"{d}d: {n}" for d, n in sorted(counts.items(), reverse=True)) or "none"
        exc = "; ".join(f"{u} ({w})" for u, w in sorted(self.st["excluded"].items())) or "none"
        self._event("system", f"{len(self.st['watch'])} consolidations from {s['as_of']} to watch ({by}); excluded: {exc}")

    def symbols(self) -> list[str]:
        """Streamed, in priority order: Nifty (market filter); before the 9:35 check the watch list (longest
        consolidation first) for exact 9:15–9:35 candles; after it only armed setups (stop-buys need every trade)."""
        st = self.st
        if st.get("error") or "watch" not in st:
            return [self.nifty]
        if not st.get("checked"):
            names = sorted(st["watch"], key=lambda u: (-st["watch"][u]["days"], u))
        else:
            names = sorted(u for u, a in st["armed"].items() if not a.get("entered"))
        return [self.nifty] + [f"NSE:{u}-EQ" for u in names]

    # ------------------------------------------------------------------ 9:35: opening conditions
    def _candles(self, sym: str) -> list | None:
        """Candles 1..k (5-min, from 9:15) of today; None if they can't all be had from real data."""
        e = self.e
        day0 = ist_day_start(e.now)
        t0 = day0 + e.open_secs
        m = self.p["candle_minutes"] * 60
        want = [t0 + i * m for i in range(self.p["confirm_candles"] + 1)]
        hist = {b.t: b for b in e.market.sym(sym).hist5 if b.t >= day0}
        # live bars count only if every trade since before the open reached us: streamed (not polled) from start
        if self.started_at and self.started_at < t0 and sym in e.subscribed:
            live = {b.t: b for b in e.market.bars(sym, f"{self.p['candle_minutes']}m") if b.t >= day0}
        else:
            live = {}
        out = [hist.get(t) or live.get(t) for t in want]
        if all(out):
            return out
        got = self.fetched.get(sym)                                          # from Fyers history (see check_open)
        if isinstance(got, list):
            from botdesk.market import Bar
            by = {int(x[0]): x for x in got}
            out = [Bar(t, *by[t][1:5]) if t in by else None for t in want]
            if all(out):
                return out
        return None

    def _fetch(self, syms: list[str]) -> None:
        """Fyers 5-minute history for stocks whose opening candles weren't streamed (runs on a thread in a session)."""
        e, m = self.e, self.p["candle_minutes"] * 60
        t0 = ist_day_start(e.now) + e.open_secs
        t1 = t0 + m * (self.p["confirm_candles"] + 1)
        for s in syms:
            try:
                self.fetched[s] = e.history_fn(s, str(self.p["candle_minutes"]), t0, t1) or []
            except Exception as ex:
                self.fetched[s] = ex
        self.fetch_done = True

    def _warn(self, key, msg):
        if key not in self.warned:
            self.warned.add(key)
            self._event("warn", msg, level="warn")

    def check_open(self, final: bool = False) -> None:
        """9:35: judge every watched stock on its 9:15–9:35 candles. Those without complete streamed candles wait for
        Fyers history (fetched in the background); `final` = that fetch is done (or impossible)."""
        p, e = self.p, self.e
        armed, dropped, reasons, waiting = self.st["armed"], self.st["dropped"], self.reasons, []
        for und, w in self.st["watch"].items():
            if und in armed or und in dropped:
                continue
            sym = f"NSE:{und}-EQ"
            c = self._candles(sym)
            if c is None and not final and e.history_fn:
                waiting.append(sym)
                continue
            if c is None:
                err = self.fetched.get(sym)
                why = "no complete 5-minute candles for 9:15–9:35" + (f" (history: {err})" if isinstance(err, Exception) else "")
            else:
                c1 = c[0]
                op = c1.o
                why = None
                if not op > w["res"]:
                    why = "opened at or below Resistance"
                elif op - w["res"] > p["max_gap_atr"] * w["atr"]:
                    why = f"gap above Resistance > {p['max_gap_atr']} ATR"
                elif c1.h - c1.l > p["max_c1_range_atr"] * w["atr"]:
                    why = f"candle 1 range > {p['max_c1_range_atr']} ATR"
                elif any(not (c1.l <= x.c <= c1.h) for x in c[1:]):
                    why = "a 9:20–9:35 candle closed outside candle 1"
            if why:
                dropped[und] = why
                reasons[why] = reasons.get(why, 0) + 1
                continue
            armed[und] = {"c1h": c1.h, "c1l": c1.l, "open": op, "trigger": round(c1.h + p["trigger_tick"], 2)}
        self.st["checked"] = True                                        # armed setups trade from now on
        self.st["pending"] = [self.by_sym[s] for s in waiting]
        e._save_bot(self.bot)
        if waiting:
            self.fetch_done = False
            self._event("system", f"{len(waiting)} watched stocks weren't streamed from the open — fetching their 9:15–9:35 candles from Fyers")
            e.background(lambda: self._fetch(waiting))
            return
        e.resubscribe()                                                  # stream armed setups only
        names = ", ".join(f"{u} > {a['trigger']}" for u, a in armed.items()) or "none"
        why = "; ".join(f"{w}: {n}" for w, n in sorted(reasons.items(), key=lambda x: -x[1])) or "—"
        self._event("scan", f"{p['check_time']} — {len(armed)} armed ({names}); {len(dropped)} dropped ({why})")

    # ------------------------------------------------------------------ timer / 5-min closes
    def on_timer(self) -> None:
        e, p = self.e, self.p
        if self.st.get("error") or "watch" not in self.st:
            return
        day0 = ist_day_start(e.now)
        if not self.st.get("checked") and e.now >= day0 + hhmm_to_secs(p["check_time"]) + e.cfg["engine"]["bar_settle_seconds"]:
            self.check_open()
        elif self.st.get("pending") and self.fetch_done:
            self.check_open(final=True)
        for g in list(e.groups.values()):
            if g.bot_id == self.bot.id:
                self.check_exit(g)

    def scan(self) -> None:
        """Every completed 5-min candle: cancel armed setups that closed below C1 low; periodic summary."""
        e = self.e
        if not self.st.get("checked") or self.st.get("error"):
            return self._summary()
        tf = f"{self.p['candle_minutes']}m"
        for und, a in list(self.st["armed"].items()):
            if a.get("entered"):
                continue
            bars = e.market.bars(f"NSE:{und}-EQ", tf)
            if bars and bars[-1].t >= ist_day_start(e.now) and bars[-1].c < a["c1l"]:
                self._drop(und, "5-min close below candle 1 low")
        self._summary()

    def _summary(self) -> None:
        every = self.e.cfg["engine"]["scan_summary_minutes"] * 60
        if self.e.now - self.last_summary < every:
            return
        self.last_summary = self.e.now
        s = self.st
        if s.get("error"):
            return self._event("scan", f"no entries today — {s['error']}")
        live = sum(1 for a in s.get("armed", {}).values() if not a.get("entered"))
        took = sum(1 for a in s.get("armed", {}).values() if a.get("entered"))
        self._event("scan", f"{len(s.get('watch', {}))} watched · {live} armed · {took} entered · {len(s.get('dropped', {}))} dropped · "
                            f"realized ₹{s.get('realized_net', 0):,.0f}" + (" · kill switch on" if s.get("killed") else ""))

    def _drop(self, und: str, why: str) -> None:
        self.st["armed"].pop(und, None)
        self.st["dropped"][und] = why
        self.e._save_bot(self.bot)
        self._event("system", f"{und} setup cancelled — {why}", f"NSE:{und}-EQ")

    # ------------------------------------------------------------------ ticks: stop-buy
    def on_tick(self, sym: str, ts: int, ltp: float) -> None:
        und = self.by_sym.get(sym)
        if not und or self.st.get("error") or not self.st.get("checked"):
            return
        a = self.st["armed"].get(und)
        if not a or a.get("entered"):
            return
        w = self.st["watch"][und]
        if ltp <= w["sup"]:
            return self._drop(und, f"touched Support {w['sup']:,.2f}")
        if ltp >= a["trigger"] and not self.st.get("killed") and self.e._can_scan(self.bot):
            self._try(und, sym, ts, ltp, a, w)

    def _open_risk(self) -> tuple[float, float, dict]:
        """Risk still on open trades (0 once the stop is at entry), their notional, positions per sector."""
        risk, notional, per_sector = 0.0, 0.0, {}
        for g in self.e.groups.values():
            if g.bot_id != self.bot.id:
                continue
            for leg in g.legs.values():
                q = abs(leg["qty"] or leg.get("target_qty", 0))
                px = leg["avg"] or self.e.ltp(next(iter(g.legs))) or 0
                notional += px * q
                stop = px if g.entry_values.get("breakeven") else g.entry_values.get("stop", px)
                risk += max(0.0, px - stop) * q
            s = self.e.sector.get(g.underlying)
            if s:
                per_sector[s] = per_sector.get(s, 0) + 1
        return risk, notional, per_sector

    def _try(self, und, sym, ts, ltp, a, w) -> None:
        e, p, b = self.e, self.p, self.bot
        # waits (setup stays armed): market filter, free slot, sector room, notional room
        if p["market_filter"]:
            n, n_open = e.ltp(self.nifty), (e.market.data.get(self.nifty).snap.get("day_open") if e.market.data.get(self.nifty) else None)
            if n is None or not n_open:
                return self._warn("nifty_open", "no Nifty 9:15 open yet — the market filter can't be checked, no entries")
            if n <= n_open:
                return
        open_n = sum(1 for g in e.groups.values() if g.bot_id == b.id)
        if open_n >= p["max_positions"]:
            return
        risk_open, notional, per_sector = self._open_risk()
        sec = e.sector.get(und)
        if sec and per_sector.get(sec, 0) >= p["max_per_sector"]:
            return
        r = ltp - w["sup"]
        if r <= 0:
            return self._drop(und, "price at or below Support")
        if r / ltp * 100 > p["max_stop_pct"]:
            return self._drop(und, f"stop {r / ltp * 100:.2f}% below entry > {p['max_stop_pct']}%")
        qty = math.floor(self._pct("risk_pct") / r)
        qty = min(qty, math.floor(self._pct("max_position_pct") / ltp))
        room = math.floor((self._pct("max_total_notional_pct") - notional) / ltp)
        if room < 1:
            return                                                    # no notional room yet
        qty = min(qty, room)
        if qty < 1:
            return self._drop(und, "quantity rounds to 0")
        lost = max(0.0, -self.st.get("realized_net", 0.0))
        if lost + risk_open + r * qty > self._pct("loss_budget_pct"):
            return self._drop(und, f"loss budget: ₹{lost:,.0f} lost + ₹{risk_open:,.0f} open risk + ₹{r * qty:,.0f} new "
                                   f"> ₹{self._pct('loss_budget_pct'):,.0f}")
        c = next(t for t in b.targets if t.underlying == und).contracts[0]
        notional_new = ltp * qty
        req = EntryRequest(strategy_id=b.id, side="long", underlying=und, symbols=[sym], lots=qty, lot_size=1, price=ltp,
                           stop_pct=None, stop_inr=r * qty, notional=notional_new,
                           margin=notional_new * e.cfg["margin_estimate"]["equity_intraday_pct"] / 100, sector=sec,
                           is_stock_fno=False, instrument_type="equity", capital=self.cap)
        nifty_vs_open = None
        nd = e.market.data.get(self.nifty)
        if nd and nd.snap.get("day_open"):
            nifty_vs_open = round((e.ltp(self.nifty) / nd.snap["day_open"] - 1) * 100, 3)
        rec = {"window_days": w["days"], "resistance": w["res"], "support": w["sup"], "atr": w["atr"], "c1_high": a["c1h"],
               "c1_low": a["c1l"], "open": a["open"], "trigger": a["trigger"], "r": round(r, 2), "target": round(ltp + p["target_r"] * r, 2),
               "risk_inr": round(r * qty, 2), "nifty_vs_open_pct": nifty_vs_open}
        dec = check_entry(req, b.rule, b.state, e._desk_view(), e.cfg, e.now)
        from botdesk.engine import Group, iso
        key, reason = (b.id, und), (None if dec.ok else f"{dec.check}:{dec.reason}")
        sig = None
        if dec.ok or e.last_eval_state.get(key) != reason:                # a waiting setup is logged once per reason
            sig = e.store.insert_signal({"ts": iso(e.now), "strategy_id": b.id, "version": b.version, "symbol": sym, "side": "buy",
                                         "kind": "entry", "approved": dec.ok, "reject_check": dec.check, "reject_reason": dec.reason,
                                         "context": {"underlying": und, "lots": qty, "price": ltp, "record": rec}})
            if not dec.ok:
                e.event("reject", f"{b.name} {und}: {dec.reason}", b.id, sym, data={"check": dec.check})
        e.last_eval_state[key] = reason or "ok"
        if not dec.ok:
            if dec.check in WAIT_CHECKS:                                    # PM controls / margin: may clear later today
                return
            return self._drop(und, f"risk check: {dec.reason}")
        g = Group(f"g{e.day}-{e.run}-{uuid.uuid4().hex[:8]}", b.id, und, "long", {}, e.now, e.day, signal_id=sig,
                  entry_values={"mode": "orb", "stop": w["sup"], "r": r, "target": ltp + p["target_r"] * r,
                                "be_at": ltp + p["breakeven_r"] * r if p.get("breakeven_r") else None, "breakeven": False},
                  record=rec)
        g.legs[c.symbol] = {"qty": 0, "avg": 0.0, "segment": "equity_intraday", "exchange": c.exchange, "lot_size": 1,
                            "open": False, "target_qty": qty}
        e.groups[g.id] = g
        a["entered"] = True
        b.state.entries_by_symbol[und] = b.state.entries_by_symbol.get(und, 0) + 1
        b.state.trades_today += 1
        o = Order(c.symbol, "buy", qty, "equity_intraday", c.exchange, und, ts,
                  {"strategy_id": b.id, "group": g.id, "kind": "entry", "signal_id": sig, "slippage_bps": 0})
        e._on_fill(e.broker.fill_now(o, ts, ltp))          # paper fill = the first trade at/above the trigger
        e._stream([c.symbol])
        e._save_bot(b)
        self._event("entry", f"{und} bought {qty} @ {ltp:,.2f} (trigger {a['trigger']:,.2f}) · stop {w['sup']:,.2f} · "
                             f"target {ltp + p['target_r'] * r:,.2f} · risk ₹{r * qty:,.0f}", sym, data={"record": rec})

    # ------------------------------------------------------------------ exits
    def check_exit(self, g) -> None:
        if g.exiting or not g.legs:
            return
        sym, leg = next(iter(g.legs.items()))
        px = self.e.ltp(sym)
        if px is None or not leg["open"] or not leg["avg"]:
            return
        ev = g.entry_values
        stop = leg["avg"] if ev.get("breakeven") else ev["stop"]
        if px <= stop:
            return self.e._exit_group(g, "breakeven_stop" if ev.get("breakeven") else "stop")
        if px >= ev["target"]:
            return self.e._exit_group(g, "target")
        if ev.get("be_at") and not ev.get("breakeven") and px >= ev["be_at"]:
            ev["breakeven"] = True
            self.e._save_position(g, sym)
            self._event("system", f"{g.underlying} reached +{self.p['breakeven_r']}R — stop moved to entry {leg['avg']:,.2f}", sym)

    def log_trade(self, g) -> None:
        from botdesk.engine import iso
        e, b = self.e, self.bot
        sym, leg = next(iter(g.legs.items()))
        gross = leg.get("closed_gross", 0.0)
        net = gross - g.costs
        rec = dict(g.record)
        if g.entry_values.get("breakeven"):
            rec["stop_moved_to_entry"] = True
        e.store.insert_trade({
            "strategy_id": b.id, "version": b.version, "session_day": g.entry_day, "bot_name": b.name, "symbol": sym,
            "underlying": g.underlying, "side": "long", "qty": abs(leg["qty"]), "entry_ts": iso(g.entry_ts),
            "entry_price": leg["avg"], "stop_price": round(g.entry_values["stop"], 2), "exit_ts": iso(leg.get("exit_ts") or e.now),
            "exit_price": leg.get("exit_price"), "exit_reason": LABEL.get(g.exiting, (g.exiting or "").upper()),
            "gross_pnl": round(gross, 2), "costs": round(g.costs, 2), "net_pnl": round(net, 2), "record": rec, "signal_id": g.signal_id})
        if g.entry_day == e.day:
            self.st["realized_net"] = round(self.st.get("realized_net", 0.0) + net, 2)
            if not self.st.get("killed") and self.st["realized_net"] <= -self._pct("kill_switch_pct"):
                self.st["killed"] = True
                self.bot.state.status_reason = f"kill switch: realized ₹{self.st['realized_net']:,.0f} — no new entries today"
                self._event("risk", f"realized loss ₹{-self.st['realized_net']:,.0f} reached {self.p['kill_switch_pct']}% of capital "
                                    f"— no new entries today; open trades keep their stops and targets", level="warn")
            e._save_bot(b)
