"""BOT 3 — Day-Type strategy (rule.mode: day_type; every number lives in rule.day_type).

At base_time (9:45) the day type is fixed from the Nifty vs yesterday's close: UP / DOWN / NEUTRAL, and the 9:45
prices of the Nifty, every stock and every sector index are saved (bot state, so a later run uses the same ones).
Every scan (5 min):  Today = market (+1/−1/0 by day type) + band(sector − Nifty) + band(stock − sector), moves from 9:45
                     Total = today_weight × Today + Prior (evening score, botdesk/prior.py)
  UP       buy only: stock beats sector, stock up since 9:45, Total ≥ min; risk by Total tier; stop → entry after +1%;
           Nifty below yesterday's close: sell everything, no new trades today
  DOWN     sector pairs: long the highest Total (beats sector), short the lowest (lags sector), Totals ≥ gap apart;
           fixed ₹ per side; pair closes on a combined loss, or after a profit peak gives it all back
  NEUTRAL  reversal: long strong-Prior laggards / short weak-Prior leaders off the day's extreme; target = gap to
           the sector halves; Nifty ±band from 9:45: no new trades today
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from botdesk.broker import Order
from botdesk.market import ist_day_start
from botdesk.prior import is_fresh
from botdesk.risk import EntryRequest, check_entry

MARKET = {"UP": 1, "DOWN": -1, "NEUTRAL": 0}


def band(x: float, b: float) -> int:
    x = round(x, 9)
    return 1 if x >= b else (-1 if x <= -b else 0)


def day_type(nifty_chg: float, threshold: float) -> str:
    x = round(nifty_chg, 9)
    return "UP" if x >= threshold else ("DOWN" if x <= -threshold else "NEUTRAL")


@dataclass
class Row:
    t: object                 # engine Target
    und: str
    sector: str
    prior: int
    nifty_move: float
    sector_move: float
    stock_move: float
    today: int
    total: int

    @property
    def sector_vs_nifty(self) -> float:
        return self.sector_move - self.nifty_move

    @property
    def stock_vs_sector(self) -> float:
        return self.stock_move - self.sector_move

    def record(self, typ: str) -> dict:
        r = lambda v: round(v, 4)
        return {"day_type": typ, "prior": self.prior, "today": self.today, "total": self.total,
                "nifty_move": r(self.nifty_move), "sector_move": r(self.sector_move), "stock_move": r(self.stock_move),
                "stock_vs_sector": r(self.stock_vs_sector), "sector": self.sector.split(":")[-1].replace("-INDEX", "")}


class DayType:
    def __init__(self, eng, bot):
        self.e, self.bot, self.p = eng, bot, bot.rule["day_type"]
        self.prior: dict[str, int] | None = None
        self.prior_as_of: str | None = None
        self.warned: set[str] = set()
        self.last_summary = 0
        self.last_names: tuple = ()

    # ------------------------------------------------------------ state
    @property
    def st(self) -> dict:
        return self.bot.state.day

    @property
    def nifty(self) -> str:
        return self.e.cfg["fyers"]["index_symbols"]["nifty"]

    def start(self) -> None:
        p = self.e.store.load_prior(self.e.day)
        if p and is_fresh(p["as_of"], self.e.day, self.e.cfg["prior"]["max_age_days"]):
            self.prior = {k: int(v["prior"]) for k, v in p["scores"].items()}
            self.prior_as_of = p["as_of"]
        else:
            self._warn("prior", f"{self.bot.name}: no Prior score from the last session "
                                f"(latest: {p['as_of'] if p else 'none'}) — it won't trade until the Prior job runs")
        base = self.p["base_time"]
        day0 = ist_day_start(self.e.now)
        for sym, px in (self.st.get("bases") or {}).items():          # same 9:45 prices as the earlier run
            self.e.ind._base[(sym, day0, base)] = px

    def _warn(self, key: str, msg: str) -> None:
        if key not in self.warned:
            self.warned.add(key)
            self.e.event("warn", msg, self.bot.id, level="warn")

    def _save(self) -> None:
        self.e._save_bot(self.bot)

    def symbols(self) -> list[str]:
        """Streamed besides the targets: the Nifty (day type, 9:45 move, the UP-day stop-out)."""
        return [self.nifty]

    # ------------------------------------------------------------ day type
    def ensure_day(self) -> str | None:
        if self.st.get("type"):
            return self.st["type"]
        e, base = self.e, self.p["base_time"]
        n945, prev = e.ind._price_at(self.nifty, base), e.ind.f_prev_close(self.nifty)
        if n945 is None or not prev:
            if e.now >= ist_day_start(e.now) + _secs(base) + 120:
                self._warn("daytype", f"{self.bot.name}: no Nifty {'9:45 price' if n945 is None else 'previous close'} "
                                      f"yet — day type not set, no trades")
            return None
        chg = (n945 / prev - 1) * 100
        typ = day_type(chg, self.p["day_threshold_pct"])
        self.st.update(type=typ, nifty_chg=round(chg, 3), nifty_945=n945, nifty_prev_close=prev, bases={})
        self._save_bases()
        self.bot.state.status_reason = f"{typ} day · Nifty {chg:+.2f}% at {base}"
        self._save()
        e.event("system", f"{self.bot.name}: {typ} day — Nifty {chg:+.2f}% at {base} vs yesterday's close "
                          f"({prev:,.2f} → {n945:,.2f}); {base} prices saved for {len(self.st['bases'])} symbols", self.bot.id)
        return typ

    def _save_bases(self) -> int:
        """9:45 prices of the Nifty, every stock and sector index (those not saved yet). Returns how many are new."""
        base, bases, new = self.p["base_time"], self.st.setdefault("bases", {}), 0
        syms = {self.nifty} | {t.sym for t in self.bot.targets if t.sym} | {s for s in self.e.sector.values() if s}
        for s in syms:
            if s not in bases:
                px = self.e.ind._price_at(s, base)
                if px is not None:
                    bases[s] = px
                    new += 1
        return new

    # ------------------------------------------------------------ timer (every second): day-level stops
    def on_timer(self) -> None:
        typ = self.st.get("type") or (self.ensure_day() if self.e._in_market(self.e.now) else None)
        if not typ or self.st.get("blocked"):
            return
        e = self.e
        if typ == "UP" and self.p["up"]["exit_all_below_prev_close"]:
            px, prev = e.ltp(self.nifty), self.st.get("nifty_prev_close")
            if px is not None and prev and px < prev:
                self._block(f"Nifty {px:,.2f} fell below yesterday's close {prev:,.2f} — all positions sold, no new trades today",
                            exit_reason="nifty_below_prev_close")
        elif typ == "NEUTRAL":
            m = e.ind.f_chg_since(self.nifty, self.p["base_time"])
            if m is not None and abs(m) >= self.p["neutral"]["nifty_band_pct"]:
                self._block(f"Nifty moved {m:+.2f}% from {self.p['base_time']} — no new trades today")
        for g in list(e.groups.values()):
            if g.bot_id == self.bot.id:
                self.check_exit(g)

    def _block(self, why: str, exit_reason: str | None = None) -> None:
        self.st["blocked"] = why
        self.bot.state.status_reason = f"{self.st['type']} day · {why.split(' — ')[0]}"
        if exit_reason:
            self.e.close_bot(self.bot.id, exit_reason)
        self._save()
        self.e.event("risk", f"{self.bot.name}: {why}", self.bot.id, level="warn")

    # ------------------------------------------------------------ scan (every 5 min, entry window only)
    def scan(self) -> None:
        e, b = self.e, self.bot
        if not e._can_scan(b):
            return
        typ = self.ensure_day()
        opened, qualified, rows = 0, [], []
        if typ and self.prior is not None:
            if self._save_bases():
                self._save()
            rows = self.scores(typ)
            if not self.st.get("blocked"):
                if typ == "UP":
                    qualified, opened = self._up(rows)
                elif typ == "DOWN":
                    qualified, opened = self._down(rows)
                else:
                    qualified, opened = self._neutral(rows)
        names = tuple(qualified)
        if names and names != self.last_names:
            shown = ", ".join(names[:8]) + (" …" if len(names) > 8 else "")
            e.event("scan", f"{b.name}: {len(names)} qualified ({shown}); opened {opened}", b.id)
        self.last_names = names
        self._summary(typ, len(rows), len(names), opened)

    def scores(self, typ: str) -> list[Row]:
        e, base, p = self.e, self.p["base_time"], self.p
        nm = e.ind.f_chg_since(self.nifty, base)
        if nm is None:
            return []
        out = []
        for t in self.bot.targets:
            sec, pr = e.sector.get(t.underlying), self.prior.get(t.underlying)
            if not sec or pr is None or not t.sym:
                continue
            secm, sm = e.ind.f_chg_since(sec, base), e.ind.f_chg_since(t.sym, base)
            if secm is None or sm is None:
                continue
            today = MARKET[typ] + band(secm - nm, p["today_band_pct"]) + band(sm - secm, p["today_band_pct"])
            out.append(Row(t, t.underlying, sec, pr, nm, secm, sm, today, p["today_weight"] * today + pr))
        return out

    def _summary(self, typ, complete: int, qualified: int, opened: int) -> None:
        every = self.e.cfg["engine"]["scan_summary_minutes"] * 60
        if self.e.now - self.last_summary < every:
            return
        self.last_summary = self.e.now
        from botdesk.engine import ist_hhmm
        day = f"{typ} day (Nifty {self.st['nifty_chg']:+.2f}% at {self.p['base_time']})" if typ else "day type not set"
        blocked = f" · {self.st['blocked'].split(' — ')[0]}" if self.st.get("blocked") else ""
        pr = f"Prior as of {self.prior_as_of}" if self.prior is not None else "no Prior"
        self.e.event("scan", f"{self.bot.name} {ist_hhmm(self.e.now)}: {day}{blocked} · {qualified} qualified, {opened} opened · "
                             f"{complete}/{len(self.bot.targets)} stocks with full data · {pr}", self.bot.id)

    # ------------------------------------------------------------ per day type
    def _free(self, und: str) -> bool:
        lim = self.bot.rule["limits"]
        if any(self.bot.id == g.bot_id and und in g.underlying.split("/") for g in self.e.groups.values()):
            return False
        return not lim.get("per_symbol_per_day") or self.bot.state.entries_by_symbol.get(und, 0) < lim["per_symbol_per_day"]

    def _open_count(self, mode: str) -> int:
        return sum(1 for g in self.e.groups.values()
                   if g.bot_id == self.bot.id and not g.exiting and g.entry_values.get("mode") == mode)

    def _up(self, rows: list[Row]) -> tuple[list[str], int]:
        u = self.p["up"]
        c = [r for r in rows if round(r.stock_vs_sector, 9) >= u["min_stock_vs_sector_pct"] and r.stock_move > 0
             and r.total >= u["min_total"]]
        c.sort(key=lambda r: (r.total, r.stock_vs_sector), reverse=True)
        opened = 0
        for r in c:
            if self._open_count("up") >= u["max_positions"]:
                break
            if not self._free(r.und):
                continue
            risk = next(t["risk_inr"] for t in u["risk_tiers"] if r.total >= t["min_total"])
            opened += self._open_single(r, "long", risk, u["stop_pct"], {"mode": "up", "stop_pct": u["stop_pct"],
                                                                          "breakeven_after_pct": u["breakeven_after_pct"]})
        return [f"{r.und} {r.total:+d}" for r in c], opened

    def _neutral(self, rows: list[Row]) -> tuple[list[str], int]:
        n, ind = self.p["neutral"], self.e.ind
        c = []
        for r in rows:
            gap = round(r.stock_vs_sector, 9)
            if r.prior >= n["long_min_prior"] and gap <= -n["min_gap_pct"]:
                off = ind.f_from_day_low(r.t.sym)
                if off is not None and off >= n["min_off_extreme_pct"]:
                    c.append((r, "long"))
            elif r.prior <= n["short_max_prior"] and gap >= n["min_gap_pct"]:
                off = ind.f_from_day_high(r.t.sym)
                if off is not None and off >= n["min_off_extreme_pct"]:
                    c.append((r, "short"))
        c.sort(key=lambda x: abs(x[0].stock_vs_sector), reverse=True)      # most stretched first
        opened = 0
        for r, side in c:
            if self._open_count("neutral") >= n["max_positions"]:
                break
            if not self._free(r.und):
                continue
            opened += self._open_single(r, side, n["risk_inr"], n["stop_pct"],
                                        {"mode": "neutral", "stop_pct": n["stop_pct"], "gap0": round(r.stock_vs_sector, 4),
                                         "sector": r.sector})
        return [f"{r.und} {side}" for r, side in c], opened

    def _down(self, rows: list[Row]) -> tuple[list[str], int]:
        d = self.p["down"]
        done = set(self.st.get("pair_sectors", []))
        by_sec: dict[str, list[Row]] = {}
        for r in rows:
            by_sec.setdefault(r.sector, []).append(r)
        pairs = []
        for sec, rs in by_sec.items():
            if sec in done:
                continue
            longs = [r for r in rs if round(r.stock_vs_sector, 9) >= d["min_stock_vs_sector_pct"] and self._free(r.und)]
            shorts = [r for r in rs if round(r.stock_vs_sector, 9) <= -d["min_stock_vs_sector_pct"] and self._free(r.und)]
            if not longs or not shorts:
                continue
            lo = max(longs, key=lambda r: (r.total, r.stock_vs_sector))
            sh = min(shorts, key=lambda r: (r.total, r.stock_vs_sector))
            if lo.total - sh.total >= d["min_total_gap"]:
                pairs.append((lo.total - sh.total, lo, sh))
        pairs.sort(key=lambda x: x[0], reverse=True)
        opened = 0
        for _, lo, sh in pairs:
            if self._open_count("pair") >= d["max_pairs"]:
                break
            opened += self._open_pair(lo, sh)
        return [f"{lo.und}/{sh.und} {g:+d}" for g, lo, sh in pairs], opened

    # ------------------------------------------------------------ opening
    def _request(self, r: Row, side: str, units: int, stop_pct: float | None, stop_inr: float | None) -> EntryRequest:
        px = self.e.ltp(r.t.sym)
        notional = px * units
        pct = self.e.cfg["margin_estimate"]["equity_intraday_pct"]
        return EntryRequest(strategy_id=self.bot.id, side=side, underlying=r.und, symbols=[r.t.sym], lots=units, lot_size=1,
                            price=px, stop_pct=stop_pct, stop_inr=stop_inr, notional=notional, margin=notional * pct / 100,
                            sector=r.sector, is_stock_fno=False, instrument_type="equity",
                            capital=float(self.bot.rule["size"].get("capital_inr") or 0))

    def _gate(self, req: EntryRequest, desk, record: dict, dec=None) -> tuple[bool, int]:
        """Risk-checks one entry (or records a decision already made) as a signal row; rejections logged once."""
        e, b = self.e, self.bot
        dec = dec or check_entry(req, b.rule, b.state, desk, e.cfg, e.now)
        key, reason = (b.id, req.underlying), (None if dec.ok else f"{dec.check}:{dec.reason}")
        sig_id = None
        if dec.ok or e.last_eval_state.get(key) != reason:
            from botdesk.engine import iso
            sig_id = e.store.insert_signal({"ts": iso(e.now), "strategy_id": b.id, "version": b.version, "symbol": req.symbols[0],
                                            "side": "buy" if req.side == "long" else "sell", "kind": "entry", "approved": dec.ok,
                                            "reject_check": dec.check, "reject_reason": dec.reason,
                                            "context": {"underlying": req.underlying, "lots": req.lots, "price": req.price, "record": record}})
            if not dec.ok:
                e.event("reject", f"{b.name} {req.underlying}: {dec.reason}", b.id, req.symbols[0], data={"check": dec.check})
        e.last_eval_state[key] = reason or "ok"
        return dec.ok, sig_id

    def _open_single(self, r: Row, side: str, risk: float, stop_pct: float, ev: dict) -> int:
        px = self.e.ltp(r.t.sym)
        if not px:
            return 0
        units = int(risk // (px * stop_pct / 100))
        cap = self.bot.rule["size"].get("max_position_inr")
        if cap:
            units = min(units, int(cap // px))
        if units < 1:
            return 0
        rec = r.record(self.st["type"])
        rec["risk_inr"] = risk
        req = self._request(r, side, units, stop_pct, None)
        ok, sig = self._gate(req, self.e._desk_view(), rec)
        if not ok:
            return 0
        self.e._open_group(self.bot, r.t, req, sig, ev, rec)
        return 1

    def _open_pair(self, lo: Row, sh: Row) -> int:
        e, b, d = self.e, self.bot, self.p["down"]
        reqs, recs = [], []
        for r, side in ((lo, "long"), (sh, "short")):
            px = e.ltp(r.t.sym)
            units = int(d["notional_per_side_inr"] // px) if px else 0
            if units < 1:
                return 0
            reqs.append(self._request(r, side, units, None, d["pair_stop_inr"]))
            recs.append({**r.record(self.st["type"]), "pair_with": (sh if r is lo else lo).und,
                         "pair_total_gap": lo.total - sh.total})
        desk = e._desk_view()
        decs = []
        for req in reqs:                                   # decide both sides before anything is recorded
            decs.append(check_entry(req, b.rule, b.state, desk, e.cfg, e.now))
            desk.margin_used += req.margin
            desk.margin_by_bot[b.id] = desk.margin_by_bot.get(b.id, 0) + req.margin
        bad = [(req, rec, d_) for req, rec, d_ in zip(reqs, recs, decs) if not d_.ok]
        if bad:                                            # both sides or neither: log the side(s) that failed
            for req, rec, d_ in bad:
                self._gate(req, desk, rec, d_)
            return 0
        sigs = [self._gate(req, desk, rec, d_)[1] for req, rec, d_ in zip(reqs, recs, decs)]
        import uuid
        from botdesk.engine import Group
        g = Group(f"g{e.day}-{e.run}-{uuid.uuid4().hex[:8]}", b.id, f"{lo.und}/{sh.und}", "pair", {}, e.now, e.day,
                  signal_id=sigs[0], entry_values={"mode": "pair", "sector": lo.sector, "peak": 0.0, "armed": False},
                  record={"legs": {lo.t.sym: recs[0], sh.t.sym: recs[1]}, "signals": sigs})
        slip = b.rule.get("slippage_pct")
        for r, req, sig in ((lo, reqs[0], sigs[0]), (sh, reqs[1], sigs[1])):
            c = r.t.contracts[0]
            buy = req.side == "long"
            g.legs[c.symbol] = {"qty": 0, "avg": 0.0, "segment": "equity_intraday", "exchange": c.exchange, "lot_size": 1,
                                "open": False, "target_qty": req.lots if buy else -req.lots}
            tag = {"strategy_id": b.id, "group": g.id, "kind": "entry", "signal_id": sig}
            if slip is not None:
                tag["slippage_bps"] = slip * 100
            e.broker.submit(Order(c.symbol, "buy" if buy else "sell", req.lots, "equity_intraday", c.exchange, c.underlying, e.now, tag))
            b.state.entries_by_symbol[r.und] = b.state.entries_by_symbol.get(r.und, 0) + 1
        e.groups[g.id] = g
        e._stream(list(g.legs))
        b.state.trades_today += 1
        b.state.status, b.state.status_reason = "in_trade", self.bot.state.status_reason
        self.st.setdefault("pair_sectors", []).append(lo.sector)
        self._save()
        e.event("entry", f"{b.name} pair in {lo.sector.split(':')[-1].replace('-INDEX', '')}: long {lo.und} (Total {lo.total:+d}) / "
                         f"short {sh.und} (Total {sh.total:+d}) — {reqs[0].lots} / {reqs[1].lots} qty", b.id, lo.t.sym,
                data={"record": g.record})
        return 1

    # ------------------------------------------------------------ exits (every tick of a leg + every second)
    def check_exit(self, g) -> None:
        e = self.e
        if g.exiting or not g.legs or not all(l["open"] for l in g.legs.values()):
            return
        ev = g.entry_values
        mode = ev.get("mode")
        if mode == "pair":
            pnl = 0.0
            for sym, leg in g.legs.items():
                px = e.ltp(sym)
                if px is None:
                    return
                pnl += (px - leg["avg"]) * leg["qty"]
            d = self.p["down"]
            ev["peak"] = max(ev.get("peak", 0.0), pnl)
            if pnl <= -d["pair_stop_inr"]:
                e._exit_group(g, "pair_stop")
            elif ev.get("armed") and pnl <= 0:
                e._exit_group(g, "pair_giveback")
            elif not ev.get("armed") and pnl >= d["pair_profit_lock_inr"]:
                ev["armed"] = True                          # profit reached: now close if it all comes back
                for sym in g.legs:
                    e._save_position(g, sym)
            return
        sym, leg = next(iter(g.legs.items()))
        px = e.ltp(sym)
        if px is None or not leg["avg"]:
            return
        long = leg["qty"] > 0
        avg, stop = leg["avg"], ev.get("stop_pct", 0)
        stop_px = avg if ev.get("breakeven") else (avg * (1 - stop / 100) if long else avg * (1 + stop / 100))
        if (long and px <= stop_px) or (not long and px >= stop_px):
            e._exit_group(g, "breakeven_stop" if ev.get("breakeven") else "stop")
            return
        if mode == "up" and not ev.get("breakeven") and ev.get("breakeven_after_pct") and px >= avg * (1 + ev["breakeven_after_pct"] / 100):
            ev["breakeven"] = True
            e._save_position(g, sym)
            e.event("system", f"{self.bot.name} {g.underlying}: up {ev['breakeven_after_pct']}% — stop moved to entry {avg:,.2f}",
                    self.bot.id, sym)
        elif mode == "neutral":
            base = self.p["base_time"]
            sm, secm = e.ind.f_chg_since(sym, base), e.ind.f_chg_since(ev.get("sector"), base)
            if sm is None or secm is None:
                return
            gap, half = sm - secm, ev["gap0"] * self.p["neutral"]["target_gap_fraction"]
            if (long and gap >= half) or (not long and gap <= half):
                e._exit_group(g, "target")

    def on_tick(self, sym: str, ts: int, ltp: float) -> None:
        """Entries happen on 5-min scans; exits run from the engine's per-tick check."""

    # ------------------------------------------------------------ trade log: one row per stock
    def log_trade(self, g) -> None:
        from botdesk.engine import iso
        b = self.bot
        pair = g.entry_values.get("mode") == "pair"
        pair_net = sum(l.get("closed_gross", 0.0) for l in g.legs.values()) - g.costs
        for sym, leg in g.legs.items():
            gross = leg.get("closed_gross", 0.0)
            costs = leg.get("costs", 0.0) if pair else g.costs
            qty = leg["qty"]
            side = "long" if qty > 0 else "short"
            rec = dict(g.record["legs"][sym]) if pair else dict(g.record)
            stop_px = None
            if not pair and g.entry_values.get("stop_pct"):
                s = g.entry_values["stop_pct"]
                stop_px = round(leg["avg"] * (1 - s / 100) if qty > 0 else leg["avg"] * (1 + s / 100), 2)
            if pair:
                rec["pair_net_pnl"] = round(pair_net, 2)
            if g.entry_values.get("breakeven"):
                rec["stop_moved_to_entry"] = True
            e = self.e
            e.store.insert_trade({
                "strategy_id": b.id, "version": b.version, "session_day": g.entry_day, "bot_name": b.name,
                "symbol": sym, "underlying": sym.split(":")[-1].rsplit("-", 1)[0], "side": side, "qty": abs(qty),
                "entry_ts": iso(g.entry_ts), "entry_price": leg["avg"], "stop_price": stop_px,
                "exit_ts": iso(leg.get("exit_ts") or e.now), "exit_price": leg.get("exit_price"), "exit_reason": g.exiting,
                "gross_pnl": round(gross, 2), "costs": round(costs, 2), "net_pnl": round(gross - costs, 2),
                "record": rec, "signal_id": (g.record.get("signals") or [g.signal_id, g.signal_id])[list(g.legs).index(sym)] if pair else g.signal_id})


def _secs(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return h * 3600 + m * 60
