"""Before 09:00: symbol masters -> instruments, F&O ban list, sector map, spot prices. Every item is
recorded in reference_loads (ok / rows / detail); a failure is recorded, never papered over."""
from __future__ import annotations

import csv
import io
import re
import time
from datetime import date, datetime, timedelta, timezone

import requests

IST = timezone(timedelta(hours=5, minutes=30))
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
      "Accept": "*/*"}


def _first(rec: dict, names: list[str]):
    for n in names:
        if n in rec and rec[n] not in (None, ""):
            return rec[n], n
    return None, None


def parse_master(fname: str, data: dict, cfg: dict, day: str) -> tuple[list[dict], dict]:
    """Returns instrument rows + which field names were used (for the audit trail)."""
    ex = fname.split("_")[0]
    fo = "_FO" in fname
    fields, series_ok = cfg["reference"]["fields"], set(cfg["reference"]["equity_series"].get(ex, []))
    used: dict = {}
    rows = []
    for tick, rec in data.items():
        if not isinstance(rec, dict) or ":" not in tick:
            continue
        body = tick.split(":", 1)[1]
        if body.endswith("-INDEX"):
            continue
        if fo:
            if tick.endswith("FUT"):
                typ, right = "future", None
            elif tick.endswith("CE") or tick.endswith("PE"):
                typ, right = "option", tick[-2:]
            else:
                continue
            und, f = _first(rec, fields["underlying"])
            used.setdefault("underlying", f)
            exp_raw, f = _first(rec, fields["expiry"])
            used.setdefault("expiry", f)
            try:
                exp_ts = int(float(exp_raw))
            except (TypeError, ValueError):
                continue
            strike = None
            if typ == "option":
                k, f = _first(rec, fields["strike"])
                used.setdefault("strike", f)
                strike = float(k) if k is not None else None
            lot, f = _first(rec, fields["lot_size"])
            used.setdefault("lot_size", f)
            rows.append({"symbol": tick, "exchange": ex, "type": typ, "underlying": str(und).upper() if und else None,
                         "expiry": datetime.fromtimestamp(exp_ts, IST).date().isoformat(), "strike": strike,
                         "option_right": right, "lot_size": int(float(lot)) if lot else None,
                         "tick_size": _first(rec, fields["tick_size"])[0], "in_ban": False, "loaded_on": day})
        else:
            root, _, series = body.rpartition("-")
            if series not in series_ok:
                continue
            rows.append({"symbol": tick, "exchange": ex, "type": "equity", "underlying": root.upper(), "expiry": None,
                         "strike": None, "option_right": None, "lot_size": 1,
                         "tick_size": _first(rec, fields["tick_size"])[0], "in_ban": False, "loaded_on": day})
    return [r for r in rows if r["underlying"]], used


def parse_ban_csv(text: str) -> set[str]:
    out = set()
    for row in csv.reader(io.StringIO(text)):
        if len(row) >= 2 and row[0].strip().isdigit():
            out.add(row[1].strip().upper())
    return out


def parse_corporate_actions(rows: list, purpose_regex: str) -> list[tuple[str, str, str]]:
    """NSE corporate-actions rows -> (symbol, ISO ex-date, subject) for splits / bonuses / rights."""
    pat = re.compile(purpose_regex)
    out, seen = [], set()
    for r in rows or []:
        subj, ex = (r.get("subject") or r.get("purpose") or "").strip(), r.get("exDate") or r.get("ex_date")
        if not r.get("symbol") or not ex or not pat.search(subj):
            continue
        try:
            day = datetime.strptime(str(ex).strip(), "%d-%b-%Y").date().isoformat()
        except ValueError:
            continue
        key = (str(r["symbol"]).upper(), day, subj[:200])
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def fetch_corporate_actions(cfg: dict, day: str) -> list[tuple[str, str, str]]:
    """Splits / bonuses / rights from NSE with ex-dates in the last reference.corporate_actions.days_back days."""
    ca = cfg["reference"]["corporate_actions"]
    today = date.fromisoformat(day)
    fmt = lambda d: d.strftime(ca["date_format"])  # noqa: E731
    r = requests.get(ca["url"], headers={**UA, "Referer": ca["referer"]}, timeout=30,
                     params={**ca["params"], "from_date": fmt(today - timedelta(days=ca["days_back"])), "to_date": fmt(today)})
    r.raise_for_status()
    body = r.json()
    return parse_corporate_actions(body if isinstance(body, list) else body.get("data", []), ca["purpose_regex"])


def parse_results_calendar(rows: list, purpose_regex: str) -> list[tuple[str, str, str]]:
    """NSE event-calendar rows -> (symbol, ISO day, purpose) for results meetings."""
    pat = re.compile(purpose_regex)
    out, seen = [], set()
    for r in rows or []:
        text = f"{r.get('purpose') or ''} {r.get('bm_desc') or ''}"
        if not r.get("symbol") or not r.get("date") or not pat.search(text):
            continue
        try:
            day = datetime.strptime(r["date"], "%d-%b-%Y").date().isoformat()
        except ValueError:
            continue
        key = (str(r["symbol"]).upper(), day)
        if key in seen:                      # NSE sometimes lists one meeting twice; the upsert refuses duplicates
            continue
        seen.add(key)
        out.append((*key, (r.get("purpose") or "")[:120]))
    return out


def parse_constituents(text: str) -> list[str]:
    r = csv.DictReader(io.StringIO(text))
    return [row["Symbol"].strip().upper() for row in r if row.get("Symbol")]


class ReferenceLoader:
    def __init__(self, cfg: dict, store, fyers, day: str, log=print):
        self.cfg, self.store, self.fy, self.day, self.log = cfg, store, fyers, day, log

    def record(self, item: str, ok: bool, rows: int | None = None, detail: str | None = None):
        self.store._insert("reference_loads", [{"session_day": self.day, "item": item, "ok": ok, "rows": rows, "detail": detail}])
        self.log(f"{'OK  ' if ok else 'FAIL'} {item} rows={rows} {detail or ''}")

    def run(self) -> dict:
        n = self.symbol_masters()
        self.ban_list()
        self.results_calendar()
        self.corporate_actions()
        self.sectors()
        self.prices()
        return {"instruments": n}

    def symbol_masters(self) -> int:
        sm = self.cfg["fyers"]["symbol_master"]
        total = 0
        self.store._req("DELETE", "instruments", params={"loaded_on": f"lt.{self.day}"})
        for fname in sm["files"]:
            item = f"symbol_master:{fname}"
            try:
                r = requests.get(sm["base_url"] + fname, timeout=120)
                r.raise_for_status()
                rows, used = parse_master(fname, r.json(), self.cfg, self.day)
                for i in range(0, len(rows), 1000):
                    self.store._insert("instruments", rows[i:i + 1000], upsert_on="symbol")
                total += len(rows)
                self.record(item, True, len(rows), f"fields used: {used}")
            except Exception as e:
                self.record(item, False, None, str(e)[:300])
        return total

    def ban_list(self) -> None:
        try:
            r = requests.get(self.cfg["reference"]["ban_list_url"], headers=UA, timeout=30)
            r.raise_for_status()
            names = parse_ban_csv(r.text)
            if names:
                quoted = ",".join(f'"{n}"' for n in sorted(names))
                self.store._req("PATCH", "instruments", params={"underlying": f"in.({quoted})", "type": "in.(future,option)"},
                                body={"in_ban": True}, prefer="return=minimal")
            self.record("ban_list", True, len(names), ", ".join(sorted(names))[:300] or "none in ban")
        except Exception as e:
            self.record("ban_list", False, None, str(e)[:300])

    def results_calendar(self) -> None:
        rc = self.cfg["reference"]["results_calendar"]
        try:
            r = requests.get(rc["url"], headers={**UA, "Referer": rc["referer"]}, timeout=30)
            r.raise_for_status()
            rows = parse_results_calendar(r.json(), rc["purpose_regex"])
            if rows:
                self.store._insert("results_calendar", [{"symbol": s, "day": d, "purpose": p, "loaded_on": self.day} for s, d, p in rows],
                                   upsert_on="symbol,day")
            today = sorted(s for s, d, _ in rows if d == self.day)
            self.record("results_calendar", True, len(rows), f"today: {', '.join(today) or 'none'}"[:300])
        except Exception as e:
            self.record("results_calendar", False, None, str(e)[:300])

    def corporate_actions(self) -> None:
        try:
            rows = fetch_corporate_actions(self.cfg, self.day)
            if rows:
                self.store._insert("corporate_actions", [{"symbol": s, "ex_date": d, "purpose": p, "loaded_on": self.day} for s, d, p in rows],
                                   upsert_on="symbol,ex_date,purpose")
            self.record("corporate_actions", True, len(rows), (", ".join(f"{s} {d}" for s, d, _ in rows) or "none")[:300])
        except Exception as e:
            self.record("corporate_actions", False, None, str(e)[:300])

    def sectors(self) -> None:
        seen: dict[str, str] = {}
        valid = self._valid_symbols([s["symbol"] for s in self.cfg["reference"]["sector_indices"]])
        for s in self.cfg["reference"]["sector_indices"]:
            item = f"sector:{s['symbol']}"
            if s["symbol"] not in valid:
                self.record(item, False, None, "Fyers doesn't quote this index symbol — fix it in config/desk.yaml")
                continue
            try:
                r = requests.get(s["csv"], headers=UA, timeout=30)
                r.raise_for_status()
                stocks = parse_constituents(r.text)
                for st in stocks:
                    seen.setdefault(st, s["symbol"])
                self.record(item, True, len(stocks))
            except Exception as e:
                self.record(item, False, None, str(e)[:300])
        if seen:
            rows = [{"stock": k, "sector_index": v, "loaded_on": self.day} for k, v in seen.items()]
            self.store._req("DELETE", "sector_map", params={"loaded_on": f"lt.{self.day}"})
            self.store._insert("sector_map", rows, upsert_on="stock")

    def _quote(self, symbols: list[str]) -> dict[str, float]:
        per = self.cfg["fyers"]["limits"][self.cfg["fyers"]["plan"]]["quotes_per_request"]
        out = {}
        for i in range(0, len(symbols), per):
            r = self.fy.quotes({"symbols": ",".join(symbols[i:i + per])})
            for d in (r or {}).get("d", []):
                if d.get("s") == "ok" and (d.get("v") or {}).get("lp") is not None:
                    out[d["n"]] = float(d["v"]["lp"])
            time.sleep(1.3)                                  # Standard plan: 50 data calls / minute
        return out

    def _valid_symbols(self, symbols: list[str]) -> set[str]:
        return set(self._quote(symbols))

    def prices(self) -> None:
        try:
            rows = self.store._select("instruments", {"select": "underlying", "type": "eq.future", "loaded_on": f"eq.{self.day}"})
            names = sorted({r["underlying"] for r in rows})
            idx = self.cfg["fyers"]["index_underlyings"]
            spots = [idx.get(n, f"NSE:{n}-EQ") for n in names] + list(self.cfg["fyers"]["index_symbols"].values())
            px = self._quote(sorted(set(spots)))
            now = datetime.now(timezone.utc).isoformat()
            self.store.upsert_last_prices([{"symbol": s, "ltp": p, "ts": now} for s, p in px.items()])
            self.record("prices", True, len(px), f"{len(spots) - len(px)} symbol(s) without a quote")
        except Exception as e:
            self.record("prices", False, None, str(e)[:300])
