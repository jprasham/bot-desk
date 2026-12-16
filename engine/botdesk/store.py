"""Persistence. MemoryStore for tests/replay; SupabaseStore (PostgREST, service role) for live sessions."""
from __future__ import annotations

import json
import time
from typing import Any

import requests


class MemoryStore:
    def __init__(self, controls: dict | None = None, strategies: list | None = None, instruments: list | None = None,
                 sector_map: dict | None = None, ban_list: set | None = None, results: set | None = None):
        self.controls = controls or {"trade_today": True, "regime": "neutral", "direction": "both", "max_lots": 1}
        self.strategies = strategies or []
        self.instruments = instruments or []
        self.sector = sector_map or {}
        self.ban = ban_list
        self.results = results
        self.priors: dict[str, dict] = {}          # as_of -> {symbol: {"prior": n, "detail": {...}}}
        self.results_by_day: dict[str, set | None] = {}   # other days' results calendars (None = not loaded)
        self.corp_actions: list | None = []        # (symbol, ISO ex-date, purpose); None = today's load failed
        self.orb: dict[tuple, dict] = {}           # (as_of, strategy_id) -> {symbol: setup row}
        self.sessions: dict[str, list] = {}         # as_of -> recent session dates (evening run summary)
        self.trades: list = []
        self.positions: dict[tuple, dict] = {}
        self.bot_states: dict[str, dict] = {}
        self.signals: list = []
        self.fills: list = []
        self.events: list = []
        self.pnl: list = []
        self.prices: dict = {}
        self.status: dict = {}
        self.bars: list = []
        self.past_pnl = {"week": 0.0, "month": 0.0}

    # reads
    def load_controls(self): return dict(self.controls)
    def load_strategies(self, day): return [s for s in self.strategies if s["effective_from"] <= day]
    def load_positions(self): return [dict(p) for p in self.positions.values()]
    def load_bot_states(self, day): return {k: v for k, v in self.bot_states.items() if v.get("session_date") == day}
    def load_instruments(self, underlyings, types=None):
        return [r for r in self.instruments if r["underlying"] in underlyings and (not types or r["type"] in types)]
    def load_fno_underlyings(self, day):
        return sorted({r["underlying"] for r in self.instruments if r["type"] == "future" and r.get("exchange", "NSE") == "NSE"})
    def load_results_today(self, day): return self.results if day not in self.results_by_day else self.results_by_day[day]
    def load_corporate_actions(self, day, since):
        """[(symbol, ex_date, purpose)] with ex-dates in [since, day]; None if today's load didn't succeed."""
        if self.corp_actions is None:
            return None
        return [x for x in self.corp_actions if since <= x[1] <= day]
    def load_sessions(self, as_of): return self.sessions.get(as_of)
    def load_orb_setups(self, strategy_id, day):
        days = sorted(d for (d, sid) in self.orb if sid == strategy_id and d < day)
        return {"as_of": days[-1], "setups": self.orb[(days[-1], strategy_id)]} if days else None
    def load_prior(self, day):
        """{as_of, scores: {symbol: {prior, detail}}} of the latest Prior before day, or None."""
        days = sorted(d for d in self.priors if d < day)
        return {"as_of": days[-1], "scores": self.priors[days[-1]]} if days else None
    def load_sector_map(self): return dict(self.sector)
    def load_ban_list(self, day): return self.ban
    def realized_since(self, week_start, month_start): return dict(self.past_pnl)

    # writes
    def save_position(self, p): self.positions[(p["strategy_id"], p["symbol"])] = dict(p)
    def delete_position(self, sid, sym): self.positions.pop((sid, sym), None)
    def save_bot_state(self, sid, s): self.bot_states[sid] = dict(s)
    def insert_signal(self, s):
        self.signals.append(dict(s)); return len(self.signals)
    def insert_fill(self, f): self.fills.append(dict(f))
    def insert_event(self, e): self.events.append(dict(e))
    def insert_pnl_points(self, pts): self.pnl.extend(pts)
    def upsert_last_prices(self, rows): self.prices.update({r["symbol"]: r for r in rows})
    def update_engine_status(self, s): self.status.update(s)
    def upsert_bars(self, rows): self.bars.extend(rows)
    def insert_trade(self, t): self.trades.append(dict(t))
    def closed_signal_ids(self, ids): return {t.get("signal_id") for t in self.trades} & set(ids)


def auth_headers(key: str) -> dict:
    """New sb_secret_ keys are not JWTs: apikey header only. Legacy service_role JWTs also go in Authorization."""
    return {"apikey": key} if key.startswith("sb_") else {"apikey": key, "Authorization": f"Bearer {key}"}


class SupabaseStore:
    """Thin PostgREST client. Every call retries briefly; a failure is raised, not swallowed."""

    def __init__(self, url: str, service_key: str, timeout: int = 15):
        self.base = url.rstrip("/") + "/rest/v1"
        self.h = auth_headers(service_key)
        self.h["Content-Type"] = "application/json"
        self.timeout = timeout
        self.s = requests.Session()

    def _req(self, method: str, path: str, params: dict | None = None, body: Any = None, prefer: str | None = None):
        h = dict(self.h)
        if prefer:
            h["Prefer"] = prefer
        last = None
        for attempt in range(3):
            try:
                r = self.s.request(method, f"{self.base}/{path}", params=params, data=json.dumps(body, default=str) if body is not None else None,
                                   headers=h, timeout=self.timeout)
                if r.status_code < 300:
                    return r.json() if r.text else None
                last = RuntimeError(f"{method} {path}: {r.status_code} {r.text[:300]}")
                if r.status_code < 500:
                    break
            except requests.RequestException as e:
                last = e
            time.sleep(0.5 * (attempt + 1))
        raise last

    def _select(self, table, params): return self._req("GET", table, params=params) or []
    def _insert(self, table, rows, upsert_on: str | None = None, returning=False):
        prefer = "return=representation" if returning else "return=minimal"
        params = None
        if upsert_on:
            prefer += ",resolution=merge-duplicates"
            params = {"on_conflict": upsert_on}
        return self._req("POST", table, params=params, body=rows, prefer=prefer)

    # reads
    def load_controls(self): return self._select("desk_controls", {"id": "eq.1"})[0]

    def load_strategies(self, day):
        strats = self._select("strategies", {"select": "id,name,stage,enabled", "stage": "in.(paper,live)"})
        out = []
        for s in strats:
            v = self._select("strategy_versions", {"strategy_id": f"eq.{s['id']}", "effective_from": f"lte.{day}",
                                                   "order": "version.desc", "limit": "1"})
            if v:
                out.append({"strategy_id": s["id"], "name": s["name"], "enabled": s["enabled"], "stage": s["stage"],
                            "version": v[0]["version"], "rule": v[0]["rule"], "effective_from": v[0]["effective_from"]})
        return out

    def load_positions(self): return self._select("positions", {"select": "*"})

    def load_bot_states(self, day):
        rows = self._select("bot_state", {"select": "*"})
        return {r["strategy_id"]: {**(r.get("detail") or {}), **r} for r in rows if (r.get("detail") or {}).get("session_date") == day}

    def load_instruments(self, underlyings, types=None):
        out = []
        names = sorted(set(underlyings))
        for i in range(0, len(names), 40):
            chunk = ",".join(f'"{n}"' for n in names[i:i + 40])
            offset = 0
            while True:
                q = {"underlying": f"in.({chunk})", "limit": "1000", "offset": str(offset), "order": "symbol"}
                if types:
                    q["type"] = f"in.({','.join(types)})"
                rows = self._select("instruments", q)
                out.extend(rows)
                if len(rows) < 1000:
                    break
                offset += 1000
        return out

    def load_sector_map(self): return {r["stock"]: r["sector_index"] for r in self._select("sector_map", {"select": "*"})}

    def load_fno_underlyings(self, day):
        names, offset = set(), 0
        while True:
            rows = self._select("instruments", {"select": "underlying", "type": "eq.future", "exchange": "eq.NSE",
                                                "loaded_on": f"eq.{day}", "limit": "1000", "offset": str(offset), "order": "symbol"})
            names |= {r["underlying"] for r in rows}
            if len(rows) < 1000:
                return sorted(names)
            offset += 1000

    def load_results_today(self, day):
        """Stocks with results today; None if today's calendar load didn't succeed (entries are then refused)."""
        ok = self._select("reference_loads", {"session_day": f"eq.{day}", "item": "eq.results_calendar", "ok": "eq.true", "limit": "1"})
        if not ok:
            return None
        return {r["symbol"] for r in self._select("results_calendar", {"select": "symbol", "day": f"eq.{day}"})}

    def load_prior(self, day):
        last = self._select("prior_runs", {"select": "as_of", "as_of": f"lt.{day}", "order": "as_of.desc", "limit": "1"})
        if not last:
            return None
        as_of = last[0]["as_of"]
        rows = self._select("prior_scores", {"select": "symbol,prior,detail", "as_of": f"eq.{as_of}", "limit": "2000"})
        return {"as_of": as_of, "scores": {r["symbol"]: {"prior": r["prior"], "detail": r.get("detail")} for r in rows}}

    def load_corporate_actions(self, day, since):
        ok = self._select("reference_loads", {"session_day": f"eq.{day}", "item": "eq.corporate_actions", "ok": "eq.true", "limit": "1"})
        if not ok:
            return None
        rows = self._select("corporate_actions", {"select": "symbol,ex_date,purpose", "and": f"(ex_date.gte.{since},ex_date.lte.{day})", "limit": "5000"})
        return [(r["symbol"], r["ex_date"], r["purpose"]) for r in rows]

    def load_sessions(self, as_of):
        """Recent session dates up to as_of, from that evening run's summary (None if it didn't record them)."""
        r = self._select("prior_runs", {"select": "summary->sessions", "as_of": f"eq.{as_of}", "limit": "1"})
        return r[0].get("sessions") if r else None

    def load_orb_setups(self, strategy_id, day):
        last = self._select("orb_setups", {"select": "as_of", "strategy_id": f"eq.{strategy_id}", "as_of": f"lt.{day}",
                                           "order": "as_of.desc", "limit": "1"})
        if not last:
            return None
        as_of = last[0]["as_of"]
        rows = self._select("orb_setups", {"select": "*", "strategy_id": f"eq.{strategy_id}", "as_of": f"eq.{as_of}", "limit": "2000"})
        return {"as_of": as_of, "setups": {r["symbol"]: r for r in rows}}

    def load_ban_list(self, day):
        ok = self._select("reference_loads", {"session_day": f"eq.{day}", "item": "eq.ban_list", "ok": "eq.true", "limit": "1"})
        if not ok:
            return None
        rows = self._select("instruments", {"select": "underlying", "in_ban": "eq.true", "type": "eq.future"})
        return {r["underlying"] for r in rows}

    def realized_since(self, week_start, month_start):
        out = {}
        for k, since in (("week", week_start), ("month", month_start)):
            rows = self._select("pnl_points", {"bot": "eq.desk", "ts": f"gte.{since}", "order": "ts.asc", "select": "ts,realized"})
            by_day: dict = {}
            for r in rows:
                by_day[r["ts"][:10]] = float(r["realized"])          # last realized of each day
            out[k] = sum(by_day.values())
        return out

    # writes
    def save_position(self, p): self._insert("positions", [p], upsert_on="strategy_id,symbol")
    def delete_position(self, sid, sym): self._req("DELETE", "positions", params={"strategy_id": f"eq.{sid}", "symbol": f"eq.{sym}"})
    def save_bot_state(self, sid, s):
        row = {"strategy_id": sid, "status": s["status"], "status_reason": s.get("status_reason"),
               "trades_today": s["trades_today"], "loss_today_inr": s["loss_today_inr"],
               "consecutive_losses": s["consecutive_losses"], "updated_at": "now()", "detail": s}
        self._insert("bot_state", [row], upsert_on="strategy_id")
    def insert_signal(self, s): return self._insert("signals", [s], returning=True)[0]["id"]
    def insert_fill(self, f): self._insert("fills", [f])
    def insert_event(self, e): self._insert("events", [e])
    def insert_pnl_points(self, pts):
        if pts:
            self._insert("pnl_points", pts, upsert_on="bot,ts")
    def upsert_last_prices(self, rows):
        if rows:
            self._insert("last_prices", rows, upsert_on="symbol")
    def update_engine_status(self, s): self._req("PATCH", "engine_status", params={"id": "eq.1"}, body=s, prefer="return=minimal")
    def upsert_bars(self, rows):
        for i in range(0, len(rows), 1000):
            self._insert("bars_1m", rows[i:i + 1000], upsert_on="symbol,ts")
    def insert_trade(self, t): self._insert("trades", [t])

    def closed_signal_ids(self, ids):
        if not ids:
            return set()
        rows = self._select("trades", {"select": "signal_id", "signal_id": f"in.({','.join(str(int(i)) for i in ids)})"})
        return {r["signal_id"] for r in rows}
