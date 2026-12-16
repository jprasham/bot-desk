"""The paper-trading engine. One code path for live and replay: feed it ticks + clock time.

Order of work on every tick:  bad-tick filter -> bars -> pending fills -> exits (stop/target/trail).
Every timer step (≤1 s):        controls, minute roll -> entries on bar close, time stops / square-off,
                                ladder, feed staleness, heartbeat, P&L points, price flush.
"""
from __future__ import annotations

import itertools
import uuid
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

from botdesk.broker import Fill, Order, PaperBroker
from botdesk.contracts import Contract, Resolver
from botdesk.daytype import DayType
from botdesk.orb import ORB

MODES = {"day_type": DayType, "orb": ORB}     # rule.mode -> engine module (BOT 3, BOT 4)
from botdesk.evaluator import Evaluator, at_entry_nodes, value_key
from botdesk.indicators import Indicators, bs_delta, implied_vol
from botdesk.market import Market, hhmm_to_secs, ist_day_start
from botdesk.risk import BotState, DeskView, EntryRequest, check_entry, desk_loss_cap

IST_TZ = timezone(timedelta(hours=5, minutes=30))
# Fields kept in the daily tick file — enough for a replay to see exactly what the live run saw.
def _whole(x):
    """Feed volume/OI arrive as floats; the bars table stores whole numbers."""
    return None if x is None else int(round(float(x)))


TICK_FIELDS = ("volume_today", "oi", "vwap", "day_open", "day_high", "day_low", "prev_close", "lower_circuit", "upper_circuit")
_group_ids = itertools.count(1)


def iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def ist_hhmm(ts: int) -> str:
    return datetime.fromtimestamp(ts, IST_TZ).strftime("%H:%M")


@dataclass
class Target:
    underlying: str
    exchange: str
    type: str
    contracts: list[Contract]               # equity/future: 1; option: legs (re-resolved at entry)
    spot: str

    @property
    def sym(self) -> str | None:
        return self.contracts[0].symbol if self.contracts else None


@dataclass
class Bot:
    id: str
    name: str
    version: int
    rule: dict
    enabled: bool
    state: BotState = field(default_factory=BotState)
    targets: list[Target] = field(default_factory=list)
    realized: float = 0.0                    # today, net of costs
    universe: bool = False                   # scans a whole list (instrument.universe)

    def target(self, underlying: str) -> Target | None:
        return next((t for t in self.targets if t.underlying == underlying), None)


@dataclass
class Group:
    id: str
    bot_id: str
    underlying: str
    side: str
    legs: dict                               # symbol -> {"qty", "avg", "segment", "exchange", "lot_size", "open": bool}
    entry_ts: int
    entry_day: str
    best_pnl_pct: float = 0.0
    exiting: str | None = None               # exit reason once exit orders are out
    signal_id: int | None = None
    entry_values: dict = field(default_factory=dict)   # at_entry(...) values, frozen at the signal
    record: dict = field(default_factory=dict)         # entry.record values for the trade log
    costs: float = 0.0                                  # all fills, entry + exit


class Engine:
    def __init__(self, cfg: dict, store, session_day: str, run_name: str = "paper", quote_fn=None, subscribe_fn=None,
                 history_fn=None):
        self.cfg, self.store, self.day, self.run = cfg, store, session_day, run_name
        self.quote_fn, self.subscribe_fn = quote_fn, subscribe_fn
        self.history_fn = history_fn     # (symbol, resolution, from_ts, to_ts) -> Fyers candles; for modules joining late
        self.background = lambda fn: fn()  # session.py runs slow fetches on a thread; tests run them inline
        s = cfg["session"]
        self.open_secs, self.close_secs = hhmm_to_secs(s["market_open"]), hhmm_to_secs(s["market_close"])
        self.now = 0
        self.market = Market(s["market_open"])
        self.sector: dict = {}
        self.ind = Indicators(self.market, now=lambda: self.now, sector_of=self._sector_of, option_info=self._option_info,
                              pcr=lambda sym: None, spot_of=self._spot_of,
                              risk_free=cfg.get("options_model", {}).get("risk_free_pct", 6.5) / 100,
                              market_open_secs=self.open_secs)
        self.ev = Evaluator(self.ind, cfg["fyers"]["index_symbols"])
        self.broker = PaperBroker(cfg["paper_broker"]["slippage_bps"], cfg)
        self.bots: dict[str, Bot] = {}
        self.groups: dict[str, Group] = {}
        self.contract_info: dict[str, Contract] = {}
        self.controls: dict = {}
        self.halted: str | None = None
        self.lot_cap: int | None = None
        self.ban: set | None = None
        self.last_tick_any = 0
        self.feed_ok = True
        self.suspect: dict = {}
        self.last_eval_state: dict = {}
        self.timers = {"controls": 0, "heartbeat": 0, "pnl": 0, "prices": 0, "strategies": 0}
        self.closed_bars: list = []
        self.tick_log: list = []
        self.resolver: Resolver | None = None
        self.past = {"week": 0.0, "month": 0.0}
        self.polled: set[str] = set()            # read by REST quotes on a timer (beyond the websocket limit)
        self.results_today: set | None = None
        self.last_qualified: dict = {}
        self.last_summary: dict = {}
        self.last_check_minute = 0
        self.modes: dict = {}                       # bot id -> module for bots with a rule.mode (MODES)

    # ================================================================== setup
    def start(self, now: int) -> None:
        self.now = now
        self.controls = self.store.load_controls()
        self.sector = self.store.load_sector_map()
        self.ban = self.store.load_ban_list(self.day)
        strategies = [s for s in self.store.load_strategies(self.day) if s["stage"] in ("paper", "live")]
        names = sorted({u for s in strategies for u in s["rule"]["instrument"].get("underlyings", [])})
        rows = self.store.load_instruments(names)
        self.fno_stocks: list[str] = []
        uni_types = {s["rule"]["instrument"]["type"] for s in strategies if s["rule"]["instrument"].get("universe") == "fno_stocks"}
        if uni_types:
            idx = set(self.cfg["fyers"]["index_underlyings"])
            self.fno_stocks = [u for u in self.store.load_fno_underlyings(self.day) if u not in idx]
            have = {r["symbol"] for r in rows}
            rows += [r for r in self.store.load_instruments(self.fno_stocks, types=sorted(uni_types)) if r["symbol"] not in have]
        if any(s["rule"]["limits"].get("skip_results_day") for s in strategies):
            self.results_today = self.store.load_results_today(self.day)
        for r in rows:
            if r.get("expiry") and not r.get("expiry_ts"):
                r["expiry_ts"] = int(datetime.fromisoformat(r["expiry"]).replace(hour=15, minute=30, tzinfo=IST_TZ).timestamp())
        self.resolver = Resolver(rows, self.cfg["fyers"]["index_underlyings"])
        states = self.store.load_bot_states(self.day)
        for s in strategies:
            bot = Bot(s["strategy_id"], s["name"], s["version"], s["rule"], s["enabled"],
                      universe=s["rule"]["instrument"].get("universe") == "fno_stocks")
            st = states.get(bot.id)
            if st:
                bot.state = BotState(**{k: st[k] for k in BotState.__dataclass_fields__ if k in st})
                bot.realized = float(st.get("realized", 0.0))
            bot.targets = self._targets(bot)
            if not bot.enabled:
                bot.state.status = "off"
            self.bots[bot.id] = bot
            if bot.rule.get("mode") in MODES:
                self.modes[bot.id] = MODES[bot.rule["mode"]](self, bot)
                self.modes[bot.id].start()
        self._restore_positions()
        self.past = self.store.realized_since(*self._week_month_start())
        self._apply_period_ladder()
        self._subscribe()
        self.event("system", f"{self.run} run started — {len(self.bots)} bot(s), {len(self.groups)} open trade(s) restored")

    def reload(self, now: int) -> None:
        """Re-read bots, positions and state from the store (after an earlier run hands over). Market data is kept."""
        self.bots, self.groups, self.last_eval_state, self.last_qualified, self.modes = {}, {}, {}, {}, {}
        self.start(now)

    def _week_month_start(self):
        d = datetime.fromisoformat(self.day)
        return (d - timedelta(days=d.weekday())).date().isoformat(), d.replace(day=1).date().isoformat()

    def _targets(self, bot: Bot) -> list[Target]:
        ins, out = bot.rule["instrument"], []
        for u in (self.fno_stocks if bot.universe else ins["underlyings"]):
            spot = self.resolver.spot(u, ins["exchange"])
            if ins["type"] == "equity":
                c = self.resolver.equity(u, ins["exchange"])
                cs = [c] if c else []
            elif ins["type"] == "future":
                c = self.resolver.future(u, ins["exchange"], self._future_expiry(u, ins))
                cs = [c] if c else []
            else:
                cs = []                                  # resolved once the spot has a price
            if ins["type"] != "option" and not cs:
                if not bot.universe:
                    self.event("warn", f"{bot.name}: no {ins['type']} contract for {u} today — skipped", bot.id, level="warn")
                continue
            for c in cs:
                self.contract_info[c.symbol] = c
            out.append(Target(u, ins["exchange"], ins["type"], cs, spot))
        if bot.universe:
            no_sector = sum(1 for t in out if not self.sector.get(t.underlying))
            self.event("system", f"{bot.name}: scanning {len(out)} F&O stocks"
                       + (f"; {no_sector} have no sector index and can't qualify" if no_sector else ""), bot.id)
        return out

    def _future_expiry(self, u: str, ins: dict) -> str:
        which = ins.get("future_expiry", "near")
        roll = self.cfg["instruments"]["future"].get("roll_days_before_expiry")
        if which == "near" and roll:
            near = self.resolver.future(u, ins["exchange"], "near")
            if near and near.expiry and self._trading_days_until(near.expiry) <= roll:
                return "next"
        return which

    def _trading_days_until(self, expiry: str) -> int:
        d, e, n = datetime.fromisoformat(self.day).date(), datetime.fromisoformat(expiry).date(), 0
        while d < e:
            d += timedelta(days=1)
            n += d.weekday() < 5
        return n

    def _restore_positions(self) -> None:
        rows = self.store.load_positions()
        # a position whose trade is already in the trade log was closed (or corrected) elsewhere: don't revive it
        closed = self.store.closed_signal_ids({(p.get("detail") or {}).get("signal_id") for p in rows} - {None})
        for p in rows:
            det = p.get("detail") or {}
            if det.get("signal_id") in closed:
                self.store.delete_position(p["strategy_id"], p["symbol"])
                self.event("warn", f"{p['symbol']}: already closed in the trade log — stale open position removed",
                           p["strategy_id"], p["symbol"], level="warn")
                continue
            gid = det.get("group") or f"g{next(_group_ids)}"
            g = self.groups.get(gid)
            if not g:
                g = Group(gid, p["strategy_id"], det.get("underlying"), det.get("side", "long"), {},
                          det.get("entry_ts", self.now), det.get("entry_day", self.day), det.get("best_pnl_pct", 0.0),
                          entry_values=det.get("entry_values") or {}, record=det.get("record") or {},
                          costs=float(det.get("costs") or 0.0), signal_id=det.get("signal_id"))
                self.groups[gid] = g
            g.legs[p["symbol"]] = {"qty": int(p["qty"]), "avg": float(p["avg_price"]), "segment": det.get("segment"),
                                   "exchange": det.get("exchange", "NSE"), "lot_size": det.get("lot_size", 1), "open": True,
                                   "costs": float(det.get("leg_costs") or 0.0)}
            if det.get("contract"):
                self.contract_info[p["symbol"]] = Contract(**det["contract"])

    def _subscribe(self) -> None:
        syms, polled = set(), set()
        for b in self.bots.values():
            for t in b.targets:
                # universe bots: the stocks are read by REST quotes; their sector indices stream
                (polled if b.universe else syms).add(t.spot)
                (polled if b.universe else syms).update(c.symbol for c in t.contracts)
                sec = self.sector.get(t.underlying)
                if sec:
                    syms.add(sec)
        for g in self.groups.values():
            syms.update(g.legs)
            if g.legs:
                c = self.contract_info.get(next(iter(g.legs)))
                if c:
                    syms.add(c.spot)
        refs = self.cfg["fyers"]["index_symbols"]
        for b in self.bots.values():
            for r in _refs(b.rule):
                syms.add(refs.get(r, r) if r not in ("sym", "underlying") else None)
        syms.discard(None)
        limit = self.cfg["fyers"]["limits"][self.cfg["fyers"]["plan"]]["ws_symbols"]
        # strategy modules (ORB's watch list) stream in their own priority order, in the room the rest leaves
        for m in self.modes.values():
            for x in m.symbols():
                if x in syms:
                    continue
                if len(syms) < limit:
                    syms.add(x)
                    polled.discard(x)
                else:
                    polled.add(x)
        if len(syms) > limit:
            extra = sorted(syms)[limit:]
            self.event("warn", f"{len(syms)} symbols needed but the Fyers plan streams {limit}; "
                               f"{len(extra)} read by quotes every {self.cfg['session']['poll_seconds']}s instead", level="warn")
            syms, polled = set(sorted(syms)[:limit]), polled | set(extra)
        self.subscribed = syms
        self.polled = polled - syms
        if self.subscribe_fn:
            self.subscribe_fn(sorted(syms))

    # ================================================================== helpers for indicators
    def _sector_of(self, sym: str) -> str | None:
        c = self.contract_info.get(sym)
        name = c.underlying if c else sym.split(":")[-1].split("-")[0]
        return self.sector.get(name)

    def _spot_of(self, sym: str) -> str | None:
        c = self.contract_info.get(sym)
        return c.spot if c else None

    def _option_info(self, sym: str) -> dict | None:
        c = self.contract_info.get(sym)
        if not c or c.type != "option" or not c.expiry_ts:
            return None
        return {"strike": c.strike, "right": c.right, "expiry_ts": c.expiry_ts}

    def ltp(self, sym: str) -> float | None:
        d = self.market.data.get(sym)
        return d.snap.get("ltp") if d else None

    # ================================================================== events / logging
    def event(self, kind: str, message: str, strategy_id: str | None = None, symbol: str | None = None,
              pnl: float | None = None, level: str = "info", data: dict | None = None) -> None:
        self.store.insert_event({"ts": iso(self.now or 0), "kind": kind, "level": level, "strategy_id": strategy_id,
                                 "symbol": symbol, "message": message, "pnl_inr": pnl, "data": data})

    # ================================================================== ticks
    def on_tick(self, symbol: str, ts: int, f: dict) -> None:
        ltp = f.get("ltp")
        if ltp is None or ltp <= 0:
            return
        self.now = max(self.now, ts)
        if not self._tick_ok(symbol, ltp):
            return
        self.tick_log.append((ts, symbol, ltp, *(f.get(k) for k in TICK_FIELDS)))
        snap = {k: f.get(k) for k in ("vwap", "day_open", "day_high", "day_low", "prev_close", "oi", "lower_circuit", "upper_circuit")}
        for s, bar in [(symbol, b) for b in self.market.on_tick(symbol, ts, ltp, f.get("volume_today"), **snap)]:
            self.closed_bars.append((s, bar))
        self.last_tick_any = ts
        for fill in self.broker.on_tick(symbol, ts, ltp):
            self._on_fill(fill)
        self._check_price_exits(symbol)
        for m in self.modes.values():
            m.on_tick(symbol, ts, ltp)
        for b in self.bots.values():
            if b.rule["entry"]["evaluate"] == "on_tick":
                for t in b.targets:
                    if symbol in (t.sym, t.spot):
                        self._try_entry(b, t)

    def _tick_ok(self, symbol: str, ltp: float) -> bool:
        pcts = self.cfg["session"].get("bad_tick_filter_pct")
        c = self.contract_info.get(symbol)
        kind = c.type if c else ("index" if symbol.endswith("-INDEX") else "equity")
        pct = pcts.get(kind) if isinstance(pcts, dict) else pcts
        d = self.market.data.get(symbol)
        if not pct or not d or not d.minute:
            return True
        ref = d.minute[-1]
        base = (ref.h + ref.l + ref.c) / 3
        if abs(ltp / base - 1) * 100 <= pct:
            self.suspect.pop(symbol, None)
            return True
        prev = self.suspect.get(symbol)
        if prev and abs(ltp / prev - 1) * 100 <= pct:       # a second print near the first confirms the move
            self.suspect.pop(symbol, None)
            return True
        self.suspect[symbol] = ltp
        return False

    # ================================================================== timer
    def on_timer(self, now: int) -> None:
        self.now = max(self.now, now)
        e = self.cfg["engine"]
        if now - self.timers["controls"] >= e["control_poll_seconds"]:
            self.timers["controls"] = now
            self._poll_controls()
        if now - self.timers["strategies"] >= 10:
            self.timers["strategies"] = now
            self._poll_enabled()
        for s, bar in self.market.roll(now):
            self.closed_bars.append((s, bar))
        if self.closed_bars:
            self._on_bars_closed(now)
        self._check_time_exits()
        for m in self.modes.values():
            m.on_timer()
        self._ladder()
        self._feed_watch(now)
        if now - self.timers["heartbeat"] >= e["heartbeat_seconds"]:
            self.timers["heartbeat"] = now
            self.store.update_engine_status({"run_name": self.run, "session_date": self.day, "heartbeat_at": iso(now),
                                             "feed_ok": self.feed_ok, "last_tick_at": iso(self.last_tick_any) if self.last_tick_any else None,
                                             "token_ok": True, "ws_symbols": len(getattr(self, "subscribed", [])),
                                             "ws_limit": self.cfg["fyers"]["limits"][self.cfg["fyers"]["plan"]]["ws_symbols"],
                                             "message": self.halted or "running"})
        if now - self.timers["pnl"] >= e["pnl_point_seconds"]:
            self.timers["pnl"] = now
            self._pnl_points()
        if now - self.timers["prices"] >= e["last_price_flush_seconds"]:
            self.timers["prices"] = now
            rows = [{"symbol": s, "ltp": d.snap["ltp"], "ts": iso(d.snap["ts"]), "prev_close": d.snap.get("prev_close")}
                    for s, d in self.market.data.items() if "ltp" in d.snap]
            self.store.upsert_last_prices(rows)

    def _in_market(self, now: int) -> bool:
        t = now - ist_day_start(now)
        return self.open_secs <= t < self.close_secs

    def _feed_watch(self, now: int) -> None:
        if not self._in_market(now) or not self.last_tick_any:
            return
        stale = now - self.last_tick_any > self.cfg["session"]["feed_stale_seconds"]
        if stale and self.feed_ok:
            self.feed_ok = False
            self.event("feed", f"feed silent for {now - self.last_tick_any}s — no new entries", level="error")
        elif not stale and not self.feed_ok:
            self.feed_ok = True
            self.event("feed", "feed back — entries resume")

    # ================================================================== bars -> entries / exit conditions
    def _on_bars_closed(self, now: int) -> None:
        rows = [{"symbol": s, "ts": iso(b.t), "o": b.o, "h": b.h, "l": b.l, "c": b.c, "v": _whole(b.v), "oi": _whole(b.oi)}
                for s, b in self.closed_bars]
        self.closed_bars = []
        self.store.upsert_bars(rows)
        minute_end = now // 60 * 60
        # Polled quotes arrive over several seconds and close more bars after the timer already did:
        # each minute's checks run once, at the first close.
        if minute_end == self.last_check_minute:
            return
        self.last_check_minute = minute_end
        since_open = (minute_end - (ist_day_start(minute_end) + self.open_secs)) // 60
        due = set()
        for b in self.bots.values():
            tf = b.rule["entry"]["timeframe"]
            n = 1440 if tf == "1d" else int(tf[:-1]) * (60 if tf.endswith("h") else 1)
            if n == 1 or (since_open > 0 and since_open % n == 0):
                due.add(b.id)
        # exits first, so a slot freed this check can be refilled by the scan below
        for g in list(self.groups.values()):
            bot = self.bots.get(g.bot_id)
            cond = bot and bot.rule["exit"].get("condition")
            if cond and not g.exiting and bot.id in due and all(l["open"] for l in g.legs.values()):
                if self.ev.cond(cond, self._binding(bot, g)):
                    self._exit_group(g, "rule")
        for b in self.bots.values():
            if b.id in due and b.rule["entry"]["evaluate"] == "on_bar_close":
                self._scan(b)

    def _binding(self, bot: Bot, g: Group) -> dict:
        t = bot.target(g.underlying)
        return {"sym": next(iter(g.legs)), "underlying": t.spot if t else None,
                "_entry": g.entry_values, "_dir": 1 if g.side == "long" else -1}

    def _window_open(self, rule: dict) -> bool:
        a, b = rule["window"]["entries"]
        now = ist_hhmm(self.now)
        return a <= now < b

    def _can_scan(self, bot: Bot) -> bool:
        return bot.enabled and bot.state.status != "off" and self._in_market(self.now) and self._window_open(bot.rule)

    def _signal(self, bot: Bot, t: Target) -> tuple[str, float | None] | None:
        """Which side fires for this target now (None = nothing), and its rank value."""
        lim = bot.rule["limits"]
        if any(g.bot_id == bot.id and g.underlying == t.underlying for g in self.groups.values()):
            return None
        if lim.get("per_symbol_per_day") and bot.state.entries_by_symbol.get(t.underlying, 0) >= lim["per_symbol_per_day"]:
            return None
        if t.type == "option":
            legs = self._resolve_legs(bot, t)
            if not legs:
                return None
            t.contracts = legs
        if not t.contracts:
            return None
        e = bot.rule["entry"]
        binding = {"sym": t.sym, "underlying": t.spot}
        if bot.rule["side"] == "both" and e.get("short_condition"):
            long_ok = self.ev.cond(e["condition"], binding)
            short_ok = self.ev.cond(e["short_condition"], binding)
            if long_ok == short_ok:
                return None
            side = "long" if long_ok else "short"
        elif self.ev.cond(e["condition"], binding):
            side = bot.rule["side"]
        else:
            return None
        rank = self.ev.value(e["rank_by"], binding, 0, []) if e.get("rank_by") else None
        return side, rank

    def _scan(self, bot: Bot) -> None:
        if bot.id in self.modes:
            self.modes[bot.id].scan()
            return
        if not self._can_scan(bot):
            return
        hits = []
        for i, t in enumerate(bot.targets):
            r = self._signal(bot, t)
            if r:
                hits.append((r[1] if r[1] is not None else float("-inf"), -i, t, r[0]))
            else:
                self.last_eval_state[(bot.id, t.underlying)] = None
        hits.sort(key=lambda h: (h[0], h[1]), reverse=True)        # best rank first; ties keep list order
        cap = bot.rule["limits"].get("max_open_positions")
        opened = 0
        for _, _, t, side in hits:
            if cap and self._open_count(bot.id) >= cap:
                break
            opened += self._try_entry(bot, t, side)
        self._scan_summary(bot, len(hits), opened)
        if bot.universe:
            names = tuple(t.underlying for _, _, t, _ in hits)
            if names and names != self.last_qualified.get(bot.id):
                shown = ", ".join(f"{t.underlying} {side}" for _, _, t, side in hits[:8]) + (" …" if len(hits) > 8 else "")
                self.event("scan", f"{bot.name}: {len(hits)} qualified ({shown}); opened {opened}", bot.id)
            self.last_qualified[bot.id] = names

    def _scan_summary(self, bot: Bot, qualified: int, opened: int) -> None:
        """Every engine.scan_summary_minutes: proof of life for a bot that finds nothing — how many targets had
        all the values it logs at entry, how many qualified, and the shared market values (e.g. the Nifty move)."""
        every = self.cfg["engine"]["scan_summary_minutes"] * 60
        if self.now - self.last_summary.get(bot.id, 0) < every:
            return
        self.last_summary[bot.id] = self.now
        rec = bot.rule["entry"].get("record") or {}
        complete, shared = 0, {}
        for t in bot.targets:
            b = {"sym": t.sym, "underlying": t.spot}
            vals = {k: self.ev.value(v, b, 0, []) for k, v in rec.items()}
            complete += all(v is not None for v in vals.values())
            for k, v in vals.items():                       # values that read no per-stock ref, e.g. nifty_move
                if v is not None and "sym" not in str(rec[k]) and k not in shared:
                    shared[k] = v
        extra = "".join(f" · {k.replace('_', ' ')} {v:+.2f}" for k, v in shared.items())
        self.event("scan", f"{bot.name} {ist_hhmm(self.now)}: {qualified} qualified, {opened} opened, "
                           f"{complete}/{len(bot.targets)} stocks with full data{extra}", bot.id)

    def _open_count(self, bot_id: str) -> int:
        return sum(1 for g in self.groups.values() if g.bot_id == bot_id and not g.exiting)

    def _try_entry(self, bot: Bot, t: Target, side: str | None = None) -> int:
        """Risk-gates one signal and opens it. Returns 1 if a trade was opened."""
        if side is None:                                    # on_tick path
            if not self._can_scan(bot):
                return 0
            r = self._signal(bot, t)
            if not r:
                self.last_eval_state[(bot.id, t.underlying)] = None
                return 0
            side = r[0]
        rule = bot.rule
        key = (bot.id, t.underlying)
        req = self._entry_request(bot, t, side)
        if req is None:
            return 0
        decision = check_entry(req, rule, bot.state, self._desk_view(), self.cfg, self.now)
        reason = None if decision.ok else f"{decision.check}:{decision.reason}"
        if not decision.ok and self.last_eval_state.get(key) == reason:
            return 0                                        # same outcome as last check: log once, not every bar
        self.last_eval_state[key] = reason or "ok"
        binding = {"sym": t.sym, "underlying": t.spot}
        record = {k: self.ev.value(v, binding, 0, []) for k, v in (rule["entry"].get("record") or {}).items()}
        record = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in record.items()}
        sig = {"ts": iso(self.now), "strategy_id": bot.id, "version": bot.version, "symbol": t.sym,
               "side": "buy" if req.side == "long" else "sell", "kind": "entry", "approved": decision.ok,
               "reject_check": decision.check, "reject_reason": decision.reason,
               "context": {"underlying": t.underlying, "lots": req.lots, "price": req.price, "record": record}}
        sig_id = self.store.insert_signal(sig)
        if not decision.ok:
            self.event("reject", f"{bot.name} {t.underlying}: {decision.reason}", bot.id, t.sym, data={"check": decision.check})
            return 0
        frozen = {value_key(v): self.ev.value(v, binding, 0, []) for v in at_entry_nodes(rule["exit"].get("condition"))}
        self._open_group(bot, t, req, sig_id, frozen, record)
        return 1

    def _resolve_legs(self, bot: Bot, t: Target) -> list[Contract]:
        spot = self.ltp(t.spot)
        legs = []
        for leg in bot.rule["instrument"]["legs"]:
            c = self.resolver.option_leg(t.underlying, t.exchange, leg, spot, quote=self.quote_fn, greeks=self._greeks_for)
            if not c:
                return []
            self.contract_info[c.symbol] = c
            legs.append(c)
        new = [c.symbol for c in legs if c.symbol not in getattr(self, "subscribed", set())]
        if new and self.subscribe_fn:
            self.subscribed |= set(new)
            self.subscribe_fn(sorted(self.subscribed))
        return legs

    def _greeks_for(self, symbol: str, premium: float, row: dict) -> float | None:
        c = self.resolver.spot(row["underlying"], row["exchange"])
        spot = self.ltp(c)
        exp = row.get("expiry_ts")
        if not spot or not premium or not exp:
            return None
        t = (exp - self.now) / (365 * 86400)
        iv = implied_vol(premium, spot, float(row["strike"]), t, 0.065, row["option_right"])
        return bs_delta(spot, float(row["strike"]), t, iv, 0.065, row["option_right"]) if iv else None

    def _entry_request(self, bot: Bot, t: Target, side: str) -> EntryRequest | None:
        rule, ins = bot.rule, bot.rule["instrument"]
        mcfg = self.cfg["margin_estimate"]
        is_index = t.underlying in self.cfg["fyers"]["index_underlyings"]
        spot_px = self.ltp(t.spot) or self.ltp(t.sym)
        if spot_px is None:
            return None
        if t.type == "equity":
            px = self.ltp(t.sym)
            if px is None:
                return None
            sz, stop = rule["size"], rule["exit"].get("stop_pct")
            if sz.get("risk_per_trade_inr") and stop:
                units = int(sz["risk_per_trade_inr"] // (px * stop / 100))
                if sz.get("max_position_inr"):
                    units = min(units, int(sz["max_position_inr"] // px))
                if units < 1:
                    return None
            else:
                units = sz["qty"]
            lot, lots = 1, units
            pct = mcfg["equity_delivery_pct"] if ins.get("product") == "delivery" else mcfg["equity_intraday_pct"]
            notional = px * units
            margin = notional * pct / 100
            ref_px = px
        else:
            cap = min(x for x in (rule["size"]["lots"], self.controls.get("max_lots") or 10**6, self.lot_cap or 10**6))
            lots, lot = cap, t.contracts[0].lot_size
            units = lots * lot
            if t.type == "future":
                ref_px = self.ltp(t.sym)
                notional = ref_px * units
                margin = notional * mcfg["future_pct_of_notional"]["index" if is_index else "stock"] / 100
            else:
                prems = [self.ltp(c.symbol) for c in t.contracts]
                if any(p is None for p in prems):
                    return None
                ref_px = sum(p * c.ratio for p, c in zip(prems, t.contracts))
                notional = spot_px * units * sum(c.ratio for c in t.contracts)
                margin = sum((spot_px * units * c.ratio * mcfg["short_option_pct_of_underlying_notional"]["index" if is_index else "stock"] / 100)
                             if c.action == "sell" else p * units * c.ratio for p, c in zip(prems, t.contracts))
            if ref_px is None:
                return None
        return EntryRequest(strategy_id=bot.id, side=side, underlying=t.underlying, symbols=[c.symbol for c in t.contracts],
                            lots=lots, lot_size=lot, price=ref_px, stop_pct=rule["exit"].get("stop_pct"),
                            stop_inr=rule["exit"].get("stop_inr"), notional=notional, margin=margin,
                            sector=self.sector.get(t.underlying), is_stock_fno=t.type != "equity" and not is_index,
                            instrument_type=t.type, capital=float(rule["size"].get("capital_inr") or 0))

    def _segment(self, bot: Bot, c: Contract) -> str:
        if c.type == "equity":
            return "equity_delivery" if bot.rule["instrument"].get("product") == "delivery" else "equity_intraday"
        return c.type

    def _open_group(self, bot: Bot, t: Target, req: EntryRequest, sig_id, frozen: dict | None = None, record: dict | None = None) -> None:
        # ids must be unique across runs: the pm run restores the am run's trades (Dec 14: a reused id overwrote one)
        g = Group(f"g{self.day}-{self.run}-{uuid.uuid4().hex[:8]}", bot.id, t.underlying, req.side, {}, self.now, self.day, signal_id=sig_id,
                  entry_values=frozen or {}, record=record or {})
        slip = bot.rule.get("slippage_pct")
        for c in t.contracts:
            if c.type == "option":
                buy = c.action == "buy"
            else:
                buy = req.side == "long"
            qty = int(round(req.lots * c.lot_size * c.ratio)) if c.type != "equity" else int(req.lots)
            g.legs[c.symbol] = {"qty": 0, "avg": 0.0, "segment": self._segment(bot, c), "exchange": c.exchange,
                                "lot_size": c.lot_size, "open": False, "target_qty": qty if buy else -qty}
            tag = {"strategy_id": bot.id, "group": g.id, "kind": "entry", "signal_id": sig_id}
            if slip is not None:
                tag["slippage_bps"] = slip * 100
            self.broker.submit(Order(c.symbol, "buy" if buy else "sell", qty, self._segment(bot, c), c.exchange, c.underlying,
                                     self.now, tag))
        self.groups[g.id] = g
        self._stream(list(g.legs))
        bot.state.trades_today += 1
        bot.state.entries_by_symbol[t.underlying] = bot.state.entries_by_symbol.get(t.underlying, 0) + 1
        bot.state.status, bot.state.status_reason = "in_trade", None
        self._save_bot(bot)
        self.event("entry", f"{bot.name} {t.underlying} {req.side} signal — {req.lots} {'qty' if t.type == 'equity' else 'lot(s)'}",
                   bot.id, t.sym, data={"record": g.record} if g.record else None)

    def resubscribe(self) -> None:
        """Recompute what streams (a module's needs changed, e.g. ORB after its 9:35 check)."""
        self._subscribe()
        if self.subscribe_fn:
            self.subscribe_fn(sorted(self.subscribed))

    def _stream(self, symbols: list[str]) -> None:
        """Move symbols with an open trade onto the websocket so stops see every tick (if the plan has room)."""
        limit = self.cfg["fyers"]["limits"][self.cfg["fyers"]["plan"]]["ws_symbols"]
        new = [x for x in symbols if x not in self.subscribed]
        room = limit - len(self.subscribed)
        if not new or room <= 0 or not self.subscribe_fn:
            return
        self.subscribed |= set(new[:room])
        self.polled -= set(new[:room])
        self.subscribe_fn(sorted(self.subscribed))

    # ================================================================== fills
    def _on_fill(self, f: Fill) -> None:
        o, tag = f.order, f.order.tag
        g = self.groups.get(tag["group"])
        bot = self.bots.get(tag["strategy_id"])
        cost = f.costs["total"]
        signed = o.qty if o.side == "buy" else -o.qty
        if bot:
            bot.realized -= cost
        self.store.insert_fill({"ts": iso(f.ts), "signal_id": tag.get("signal_id"), "strategy_id": tag["strategy_id"],
                                "symbol": o.symbol, "side": o.side, "qty": o.qty, "price": f.price, "costs": f.costs,
                                "exit_reason": tag.get("exit_reason")})
        if not g:
            return
        g.costs += cost
        leg = g.legs[o.symbol]
        leg["costs"] = leg.get("costs", 0.0) + cost
        if tag["kind"] == "entry":
            leg.update(qty=signed, avg=f.price, open=True)
            self._save_position(g, o.symbol)
            if all(l["open"] for l in g.legs.values()):
                self.event("entry", f"{bot.name if bot else ''} {g.underlying} filled", g.bot_id, o.symbol)
            return
        # exit fill
        gross = (f.price - leg["avg"]) * leg["qty"]
        if bot:
            bot.realized += gross
        leg.update(open=False, closed_gross=gross, exit_price=f.price, exit_ts=f.ts)
        self.store.delete_position(g.bot_id, o.symbol)
        if all(not l["open"] for l in g.legs.values()):
            self._group_closed(g, bot)

    def _group_closed(self, g: Group, bot: Bot | None) -> None:
        gross = sum(l.get("closed_gross", 0.0) for l in g.legs.values())
        self.groups.pop(g.id, None)
        if not bot:
            return
        if bot.id in self.modes:
            self.modes[bot.id].log_trade(g)
        else:
            self._log_trade(g, bot, gross)
        st = bot.state
        st.consecutive_losses = st.consecutive_losses + 1 if gross < 0 else 0
        if g.exiting == "stop":
            st.last_stop_at[g.underlying] = self.now
        lim = bot.rule["limits"]
        if lim.get("consecutive_losses") and st.consecutive_losses >= lim["consecutive_losses"]:
            st.paused_until = self.now + lim.get("consecutive_loss_pause_min", 0) * 60
            st.status, st.status_reason = "paused", f"{st.consecutive_losses} losses in a row — paused {lim['consecutive_loss_pause_min']} min"
            st.consecutive_losses = 0
            self.event("risk", f"{bot.name}: {st.status_reason}", bot.id, level="warn")
        elif st.status == "in_trade":
            st.status = "scanning"
        self._save_bot(bot)
        # P&L after costs, like the desk total and the trade log (gross and costs go in data)
        self.event("exit", f"{bot.name} {g.underlying} exit · {g.exiting}", bot.id, next(iter(g.legs)),
                   pnl=round(gross - g.costs, 2), data={"gross_pnl": round(gross, 2), "costs": round(g.costs, 2)})

    def _log_trade(self, g: Group, bot: Bot, gross: float) -> None:
        """One row per closed trade (first leg = the traded instrument)."""
        sym, leg = next(iter(g.legs.items()))
        stop = bot.rule["exit"].get("stop_pct")
        stop_px = round(leg["avg"] * (1 - stop / 100) if g.side == "long" else leg["avg"] * (1 + stop / 100), 2) if stop and leg["avg"] else None
        self.store.insert_trade({
            "strategy_id": bot.id, "version": bot.version, "session_day": g.entry_day, "bot_name": bot.name,
            "symbol": sym, "underlying": g.underlying, "side": g.side, "qty": abs(leg["qty"]),
            "entry_ts": iso(g.entry_ts), "entry_price": leg["avg"], "stop_price": stop_px,
            "exit_ts": iso(leg.get("exit_ts") or self.now), "exit_price": leg.get("exit_price"), "exit_reason": g.exiting,
            "gross_pnl": round(gross, 2), "costs": round(g.costs, 2), "net_pnl": round(gross - g.costs, 2),
            "record": g.record or None, "signal_id": g.signal_id})

    def _save_position(self, g: Group, sym: str) -> None:
        leg, c = g.legs[sym], self.contract_info.get(sym)
        bot = self.bots.get(g.bot_id)
        x = bot.rule["exit"] if bot else {}
        tstop = g.entry_ts + x["time_stop_min"] * 60 if x.get("time_stop_min") else None
        self.store.save_position({
            "strategy_id": g.bot_id, "symbol": sym, "qty": leg["qty"], "avg_price": leg["avg"], "opened_at": iso(g.entry_ts),
            "time_stop_at": iso(tstop) if tstop else None,
            "product": "delivery" if leg["segment"] == "equity_delivery" else ("intraday" if leg["segment"] == "equity_intraday" else "nrml"),
            "updated_at": iso(self.now),
            "detail": {"group": g.id, "underlying": g.underlying, "side": g.side, "entry_ts": g.entry_ts, "entry_day": g.entry_day,
                       "segment": leg["segment"], "exchange": leg["exchange"], "lot_size": leg["lot_size"],
                       "best_pnl_pct": g.best_pnl_pct, "contract": asdict(c) if c else None,
                       "entry_values": g.entry_values, "record": g.record, "costs": g.costs, "signal_id": g.signal_id,
                       "leg_costs": leg.get("costs", 0.0)}})

    # ================================================================== exits
    def _group_pnl(self, g: Group) -> tuple[float, float] | None:
        pnl, value = 0.0, 0.0
        for sym, leg in g.legs.items():
            if not leg["open"]:
                continue
            px = self.ltp(sym)
            if px is None:
                return None
            pnl += (px - leg["avg"]) * leg["qty"]
            value += abs(leg["qty"]) * leg["avg"]
        return (pnl, pnl / value * 100) if value else None

    def _check_price_exits(self, symbol: str) -> None:
        for g in list(self.groups.values()):
            if g.exiting or symbol not in g.legs or not all(l["open"] for l in g.legs.values()):
                continue
            bot = self.bots.get(g.bot_id)
            if not bot:
                continue
            if bot.id in self.modes:
                self.modes[bot.id].check_exit(g)
                continue
            r = self._group_pnl(g)
            if r is None:
                continue
            pnl, pct = r
            x = bot.rule["exit"]
            g.best_pnl_pct = max(g.best_pnl_pct, pct)
            if (x.get("stop_pct") and pct <= -x["stop_pct"]) or (x.get("stop_inr") and pnl <= -x["stop_inr"]):
                self._exit_group(g, "stop")
            elif (x.get("target_pct") and pct >= x["target_pct"]) or (x.get("target_inr") and pnl >= x["target_inr"]):
                self._exit_group(g, "target")
            elif x.get("trailing_stop_pct") and g.best_pnl_pct - pct >= x["trailing_stop_pct"] and g.best_pnl_pct > 0:
                self._exit_group(g, "trailing_stop")

    def _check_time_exits(self) -> None:
        hhmm = ist_hhmm(self.now)
        for g in list(self.groups.values()):
            if g.exiting or not all(l["open"] for l in g.legs.values()):
                continue
            bot = self.bots.get(g.bot_id)
            if not bot:
                continue
            x = bot.rule["exit"]
            if x.get("time_stop_min") and self.now >= g.entry_ts + x["time_stop_min"] * 60:
                self._exit_group(g, "time_stop")
            elif x.get("square_off") and hhmm >= x["square_off"] and g.entry_day == self.day:
                self._exit_group(g, "square_off")
            elif x.get("square_off") and g.entry_day < self.day and self._in_market(self.now):
                # an intraday trade still open from an earlier session: close it at the first chance
                self._exit_group(g, "carried_over")
            elif x.get("hold_days") and self._sessions_between(g.entry_day, self.day) >= x["hold_days"] and self._in_market(self.now):
                self._exit_group(g, "hold_days")

    def _sessions_between(self, a: str, b: str) -> int:
        d, e, n = datetime.fromisoformat(a).date(), datetime.fromisoformat(b).date(), 0
        while d < e:
            d += timedelta(days=1)
            n += d.weekday() < 5
        return n

    def _exit_group(self, g: Group, reason: str) -> None:
        if g.exiting:
            return
        g.exiting = reason
        for sym, leg in g.legs.items():
            if leg["open"] and leg["qty"]:
                self.broker.submit(Order(sym, "sell" if leg["qty"] > 0 else "buy", abs(leg["qty"]), leg["segment"], leg["exchange"],
                                         g.underlying, self.now, {"strategy_id": g.bot_id, "group": g.id, "kind": "exit", "exit_reason": reason}))
        self.store.insert_signal({"ts": iso(self.now), "strategy_id": g.bot_id, "version": self.bots[g.bot_id].version if g.bot_id in self.bots else 0,
                                  "symbol": next(iter(g.legs)), "side": "sell" if g.side == "long" else "buy", "kind": "exit",
                                  "approved": True, "context": {"reason": reason, "underlying": g.underlying}})

    def close_bot(self, bot_id: str, reason: str) -> None:
        for g in list(self.groups.values()):
            if g.bot_id == bot_id:
                self._exit_group(g, reason)

    # ================================================================== controls, ladder
    def _poll_controls(self) -> None:
        new = self.store.load_controls()
        old, self.controls = self.controls, new
        if not old or old == new:
            return
        if old.get("trade_today", True) and not new.get("trade_today", True):
            self.event("control", f"all trading suspended — open trades closed: {new.get('reason')}")
            for g in list(self.groups.values()):
                self._exit_group(g, "pm")
        if not old.get("trade_today", True) and new.get("trade_today", True):
            self.event("control", f"trading resumed: {new.get('reason')}")
        if old.get("regime") != new.get("regime"):
            self.event("control", f"regime {old.get('regime')} → {new.get('regime')}: {new.get('reason')}")
            for g in list(self.groups.values()):
                b = self.bots.get(g.bot_id)
                if b and new["regime"] not in b.rule["regimes"]:
                    self._exit_group(g, "regime")
        if old.get("direction") != new.get("direction") and new.get("direction") != "both":
            self.event("control", f"direction → {new['direction']}-only: {new.get('reason')}")
            for g in list(self.groups.values()):
                if g.side != new["direction"]:
                    self._exit_group(g, "pm")
        if old.get("max_lots") != new.get("max_lots"):
            self.event("control", f"max lots {old.get('max_lots')} → {new.get('max_lots')}: {new.get('reason')}")

    def _poll_enabled(self) -> None:
        try:
            current = {s["strategy_id"]: s for s in self.store.load_strategies(self.day)}
        except Exception as e:                                # a failed poll must not stop trading
            self.event("system", f"strategy poll failed: {e}", level="warn")
            return
        for bid, b in self.bots.items():
            s = current.get(bid)
            on = bool(s and s["enabled"] and s["stage"] in ("paper", "live"))
            if b.enabled and not on:
                b.enabled, b.state.status, b.state.status_reason = False, "off", "switched off"
                self.close_bot(bid, "pm")
                self._save_bot(b)
                self.event("control", f"{b.name} switched off", bid)
            elif on and not b.enabled:
                b.enabled, b.state.status = True, "scanning"
                self._save_bot(b)

    def _bot_pnl(self, b: Bot) -> float:
        unreal = sum((self._group_pnl(g) or (0.0, 0.0))[0] for g in self.groups.values() if g.bot_id == b.id)
        return b.realized + unreal

    def _desk_pnl(self) -> tuple[float, float]:
        realized = sum(b.realized for b in self.bots.values())
        unreal = sum((self._group_pnl(g) or (0.0, 0.0))[0] for g in self.groups.values())
        return realized, unreal

    def _ladder(self) -> None:
        for b in self.bots.values():
            pnl = self._bot_pnl(b)
            b.state.loss_today_inr = max(0.0, -pnl)
            if not b.state.paused_for_day and b.state.loss_today_inr >= b.rule["limits"]["daily_loss_inr"]:
                b.state.paused_for_day, b.state.status = True, "paused"
                b.state.status_reason = "daily loss limit hit"
                self.close_bot(b.id, "limit")
                self._save_bot(b)
                self.event("risk", f"{b.name}: daily loss limit hit — paused for the day", b.id, level="warn")
            if b.state.paused_until and self.now >= b.state.paused_until and b.state.status == "paused" and not b.state.paused_for_day:
                b.state.paused_until, b.state.status, b.state.status_reason = None, "scanning", None
                self._save_bot(b)
        realized, unreal = self._desk_pnl()
        cap = desk_loss_cap(self.cfg["desk_limits"],
                            [b.rule["limits"].get("daily_loss_inr") or 0 for b in self.bots.values() if b.enabled])
        if cap and not self.halted and realized + unreal <= -cap:
            self.halted = "desk daily loss cap hit — all bots off until the PM restarts tomorrow"
            for g in list(self.groups.values()):
                self._exit_group(g, "limit")
            self.event("risk", self.halted, level="error")

    def _apply_period_ladder(self) -> None:
        dl = self.cfg["desk_limits"]
        if dl.get("monthly_drawdown_inr") and self.past["month"] <= -dl["monthly_drawdown_inr"]:
            self.halted = "monthly drawdown hit — back to replay; review every bot"
            self.event("risk", self.halted, level="error")
        elif dl.get("weekly_drawdown_inr") and self.past["week"] <= -dl["weekly_drawdown_inr"]:
            self.lot_cap = 1
            self.event("risk", "weekly drawdown hit — max 1 lot everywhere", level="warn")

    def _save_bot(self, b: Bot) -> None:
        st = asdict(b.state)
        st.update(session_date=self.day, realized=b.realized, name=b.name)
        self.store.save_bot_state(b.id, st)

    def _pnl_points(self) -> None:
        ts = iso(self.now // 60 * 60)
        pts = []
        for b in self.bots.values():
            unreal = sum((self._group_pnl(g) or (0.0, 0.0))[0] for g in self.groups.values() if g.bot_id == b.id)
            pts.append({"bot": b.id, "strategy_id": b.id, "ts": ts, "realized": round(b.realized, 2), "unrealized": round(unreal, 2)})
        r, u = self._desk_pnl()
        pts.append({"bot": "desk", "strategy_id": None, "ts": ts, "realized": round(r, 2), "unrealized": round(u, 2)})
        self.store.insert_pnl_points(pts)

    def _desk_view(self) -> DeskView:
        gross, net, margin, sector, lots_u, lots_b, by_bot = 0.0, 0.0, 0.0, {}, {}, {}, {}
        mcfg = self.cfg["margin_estimate"]
        for g in self.groups.values():
            for sym, leg in g.legs.items():
                c = self.contract_info.get(sym)
                px = self.ltp(c.spot if c and c.type == "option" else sym) or leg["avg"] or 0
                units = abs(leg.get("qty") or leg.get("target_qty", 0))
                notional = px * units
                gross += notional
                net += notional if (leg.get("qty") or leg.get("target_qty", 0)) > 0 else -notional
                idx = g.underlying in self.cfg["fyers"]["index_underlyings"]
                if leg["segment"] == "future" or (leg["segment"] == "option" and (leg.get("qty") or leg.get("target_qty", 0)) < 0):
                    m = notional * mcfg["future_pct_of_notional"]["index" if idx else "stock"] / 100
                elif leg["segment"] == "option":
                    m = (leg["avg"] or self.ltp(sym) or 0) * units
                else:
                    m = notional * (mcfg["equity_delivery_pct"] if leg["segment"] == "equity_delivery" else mcfg["equity_intraday_pct"]) / 100
                margin += m
                by_bot[g.bot_id] = by_bot.get(g.bot_id, 0) + m
                sec = self.sector.get(g.underlying)
                if sec:
                    sector[sec] = sector.get(sec, 0) + notional
                if leg["segment"] in ("future", "option"):
                    lots = units / max(1, leg["lot_size"])
                    lots_u[g.underlying] = lots_u.get(g.underlying, 0) + lots
                    lots_b[g.bot_id] = lots_b.get(g.bot_id, 0) + lots
        circuit = {s: (d.snap["lower_circuit"], d.snap["upper_circuit"]) for s, d in self.market.data.items()
                   if d.snap.get("lower_circuit") and d.snap.get("upper_circuit")}
        capital = sum(float(b.rule["size"].get("capital_inr") or 0) for b in self.bots.values() if b.enabled)
        open_by_bot: dict = {}
        for g in self.groups.values():
            if not g.exiting:
                open_by_bot[g.bot_id] = open_by_bot.get(g.bot_id, 0) + 1
        return DeskView(controls=self.controls, halted_reason=self.halted, capital=capital, margin_by_bot=by_bot,
                        open_groups_by_bot=open_by_bot, results_today=self.results_today,
                        margin_used=margin, gross=gross, net=net, sector_gross=sector, lots_by_underlying=lots_u,
                        open_lots_by_bot={k: math.ceil(v) for k, v in lots_b.items()}, feed_ok=self.feed_ok, ban_list=self.ban,
                        ban_required=self.cfg["reference"]["ban_list_required"], circuit=circuit,
                        last_price={s: d.snap.get("ltp") for s, d in self.market.data.items()})

    def shutdown(self) -> None:
        for b in self.bots.values():
            self._save_bot(b)
        for g in self.groups.values():
            for sym, leg in g.legs.items():
                if leg["open"]:
                    self._save_position(g, sym)
        self._pnl_points()
        self.event("system", f"{self.run} run stopped — {len(self.groups)} open trade(s) carried over")
        self.store.update_engine_status({"message": f"{self.run} run stopped"})


def _refs(rule: dict) -> set[str]:
    out: set[str] = set()

    def walk(n):
        if isinstance(n, dict):
            if "ref" in n:
                out.add(n["ref"])
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(rule.get("entry", {}).get("condition"))
    walk(rule.get("exit", {}).get("condition"))
    return out
