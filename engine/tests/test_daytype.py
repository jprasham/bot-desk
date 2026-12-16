"""BOT 3 (Day-Type, strategies/day_type.yaml) on simulated sessions, and the evening Prior score. Fixtures only."""
import copy
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk import config, prior  # noqa: E402
from botdesk.daytype import band, day_type  # noqa: E402
from botdesk.engine import Engine  # noqa: E402
from botdesk.rules import schema_errors  # noqa: E402
from botdesk.store import MemoryStore  # noqa: E402

DAY_S, PRIOR_DAY = "2026-12-01", "2026-11-30"
DAY = 1796083200 - 19800
T = lambda h, m, s=0: DAY + h * 3600 + m * 60 + s  # noqa: E731
NIFTY, BANK, IT = "NSE:NIFTY50-INDEX", "NSE:NIFTYBANK-INDEX", "NSE:NIFTYIT-INDEX"
REPO = Path(__file__).resolve().parents[2]
STOCKS = {"AAA": BANK, "BBB": BANK, "CCC": BANK, "DDD": BANK, "HHH": IT}
NIFTY_PREV = 26000.0


def rule():
    return yaml.safe_load((REPO / "strategies" / "day_type.yaml").read_text(encoding="utf-8"))["rule"]


def make_store(priors: dict, controls=None, as_of=PRIOR_DAY):
    inst = []
    for s in STOCKS:
        inst += [{"symbol": f"NSE:{s}26DECFUT", "underlying": s, "exchange": "NSE", "type": "future", "expiry": "2026-12-29", "lot_size": 500},
                 {"symbol": f"NSE:{s}-EQ", "underlying": s, "exchange": "NSE", "type": "equity", "lot_size": 1}]
    st = MemoryStore(controls=controls, strategies=[{"strategy_id": "dt", "name": "Day-Type Strategy", "enabled": True, "stage": "paper",
                                                     "version": 1, "rule": rule(), "effective_from": DAY_S}],
                     instruments=inst, sector_map=dict(STOCKS), ban_list=set(), results=set())
    if priors is not None:
        st.priors[as_of] = {k: {"prior": v, "detail": {}} for k, v in priors.items()}
    return st


def started(s, t0=T(9, 14)):
    e = Engine(copy.deepcopy(config.load()), s, DAY_S, "test")
    e.start(t0)
    return e


def run(e, start, end, prices, every=5):
    for t in range(start, end + 1):
        if (t - start) % every == 0:
            for s, p in prices(t).items():
                f = {"ltp": p, "volume_today": 1000 * (t - T(9, 15))}
                if s == NIFTY:
                    f["prev_close"] = NIFTY_PREV
                if s.endswith("-EQ"):
                    open_px = prices(T(9, 15))[s]
                    f.update(day_high=max(p, open_px), day_low=min(p, open_px))
                e.on_tick(s, t, f)
        e.on_timer(t)


def ramp(t, a, b, t0=T(9, 45), t1=T(9, 49)):
    if t <= t0:
        return a
    if t >= t1:
        return b
    return a + (b - a) * (t - t0) / (t1 - t0)


def entries(s):
    return [x for x in s.signals if x["kind"] == "entry" and x["approved"]]


def test_rule_file_matches_schema_and_helpers():
    assert schema_errors(rule()) == []
    assert [band(x, 0.5) for x in (0.5, 0.49, -0.5, -0.51, 0)] == [1, 0, -1, -1, 0]
    assert [day_type(x, 0.3) for x in (0.3, 0.29, -0.3, 0)] == ["UP", "NEUTRAL", "DOWN", "NEUTRAL"]


# ---------------------------------------------------------------- UP day
def up_prices(t, nifty_late=None):
    """Nifty +0.38% at 9:45 (UP); banks +1% from 9:45 (beat Nifty); AAA +2%, BBB +1.8% (beat banks), CCC +1.6%, DDD +1.2%."""
    n = ramp(t, 26100, 26150)
    if nifty_late and t >= nifty_late[0]:
        n = nifty_late[1]
    px = {NIFTY: n, BANK: ramp(t, 60000, 60600), IT: ramp(t, 40000, 40000)}
    for s, m in (("AAA", 2.0), ("BBB", 1.8), ("CCC", 1.6), ("DDD", 1.2)):
        px[f"NSE:{s}-EQ"] = ramp(t, 1000, 1000 * (1 + m / 100))
    px["NSE:HHH-EQ"] = 500.0
    return px


def test_up_day_buys_by_total_with_risk_tiers():
    # Today = market +1, bank vs Nifty +1, stock vs bank +1 (AAA, BBB, CCC) -> 3; Total = 6 + Prior
    s = make_store({"AAA": 2, "BBB": 0, "CCC": -1, "DDD": 4, "HHH": 4})
    e = started(s)
    run(e, T(9, 14), T(9, 51), up_prices)
    assert s.bot_states["dt"]["day"]["type"] == "UP"
    assert any("UP day — Nifty +0.38% at 09:45" in x["message"] for x in s.events)
    ent = entries(s)
    # AAA Total 8 (risk ₹5,000), BBB Total 6 (₹2,500); CCC Total 5 and DDD (only +0.2% vs banks) don't qualify
    assert [x["context"]["underlying"] for x in ent] == ["AAA", "BBB"]
    rec = ent[0]["context"]["record"]
    assert (rec["day_type"], rec["prior"], rec["today"], rec["total"], rec["risk_inr"]) == ("UP", 2, 3, 8, 5000)
    # AAA: ₹5,000 / 1% of ₹1,020 = 490 shares -> capped at ₹3,00,000 = 294;  BBB: ₹2,500 / 1% of ₹1,018 = 245
    assert ent[0]["context"]["lots"] == 300000 // 1020 and ent[1]["context"]["lots"] == int(2500 // (1018 * 0.01))
    assert all(x["side"] == "buy" for x in ent)


def test_up_day_breakeven_then_nifty_below_close_sells_all_and_stops():
    s = make_store({"AAA": 2, "BBB": 0, "CCC": -1, "DDD": 0, "HHH": 0})
    e = started(s)

    def px(t):
        p = up_prices(t, nifty_late=(T(10, 30), 25990.0))
        if t >= T(10, 0):                                           # AAA up 1.2% from entry -> stop to entry
            p["NSE:AAA-EQ"] = 1020 * 1.0005 * 1.012
        if t >= T(10, 10):                                          # back to entry -> out at break-even
            p["NSE:AAA-EQ"] = 1020 * 1.0005
        return p
    run(e, T(9, 14), T(10, 41), px)
    assert any("stop moved to entry" in x["message"] for x in s.events)
    by = {t["underlying"]: t for t in s.trades}
    assert by["AAA"]["exit_reason"] == "breakeven_stop" and by["AAA"]["record"]["stop_moved_to_entry"]
    assert by["BBB"]["exit_reason"] == "nifty_below_prev_close"
    assert s.bot_states["dt"]["day"]["blocked"].startswith("Nifty 25,990.00 fell below yesterday's close")
    assert len(entries(s)) == 2                                     # nothing new after the stop-out
    assert by["BBB"]["record"]["day_type"] == "UP" and by["BBB"]["stop_price"] == round(by["BBB"]["entry_price"] * 0.99, 2)


# ---------------------------------------------------------------- DOWN day
def down_prices(t, aaa=None, bbb=None):
    """Nifty −0.38% at 9:45 (DOWN); banks −1% from 9:45; AAA +0.2% (beats banks by 1.2), BBB −2% (lags by 1)."""
    px = {NIFTY: ramp(t, 25900, 25880), BANK: ramp(t, 60000, 59400), IT: 40000.0}
    px["NSE:AAA-EQ"] = aaa(t) if aaa and t >= T(9, 55) else ramp(t, 1000, 1002)
    px["NSE:BBB-EQ"] = bbb(t) if bbb and t >= T(9, 55) else ramp(t, 800, 784)
    px["NSE:CCC-EQ"] = ramp(t, 500, 495)
    px["NSE:DDD-EQ"] = ramp(t, 400, 396)
    px["NSE:HHH-EQ"] = 300.0
    return px


def test_down_day_pair_opens_both_sides_and_closes_together_on_combined_loss():
    # AAA: Today −1 −1 +1 = −1, Total −2+4 = 2;  BBB: −1 −1 −1 = −3, Total −6+2 = −4;  gap 6 -> pair
    s = make_store({"AAA": 4, "BBB": 2, "CCC": 0, "DDD": 0, "HHH": 0})
    e = started(s)
    # the pair goes against us: AAA −1%, BBB +1.2% from entry -> about −₹2,500 −₹3,000 = past −₹5,000
    run(e, T(9, 14), T(10, 1), lambda t: down_prices(t, aaa=lambda t: 1002 * 0.99, bbb=lambda t: 784 * 1.012))
    assert s.bot_states["dt"]["day"]["type"] == "DOWN"
    ent = entries(s)
    assert sorted((x["context"]["underlying"], x["side"]) for x in ent) == [("AAA", "buy"), ("BBB", "sell")]
    q = {x["context"]["underlying"]: x["context"]["lots"] for x in ent}
    assert q == {"AAA": int(250000 // 1002), "BBB": int(250000 // 784)}
    assert any("pair in NIFTYBANK: long AAA (Total +2) / short BBB (Total -4)" in x["message"] for x in s.events)
    by = {t["underlying"]: t for t in s.trades}
    assert set(by) == {"AAA", "BBB"} and {by["AAA"]["side"], by["BBB"]["side"]} == {"long", "short"}
    assert by["AAA"]["exit_reason"] == by["BBB"]["exit_reason"] == "pair_stop"
    assert by["AAA"]["record"]["pair_with"] == "BBB" and by["AAA"]["record"]["pair_total_gap"] == 6
    assert abs(by["AAA"]["record"]["pair_net_pnl"] - (by["AAA"]["net_pnl"] + by["BBB"]["net_pnl"])) < 0.02
    assert by["AAA"]["gross_pnl"] + by["BBB"]["gross_pnl"] <= -5000
    assert s.positions == {}
    # one pair per sector per day: banks are done even though the stocks are free again
    assert s.bot_states["dt"]["day"]["pair_sectors"] == [BANK]


def test_down_day_pair_gives_back_profit_closes_at_zero():
    s = make_store({"AAA": 4, "BBB": 2, "CCC": 0, "DDD": 0, "HHH": 0})
    e = started(s)
    aaa = lambda t: 1002 * 1.0005 * (1.012 if t < T(10, 5) else 1.0)    # +~₹3,000 then back
    bbb = lambda t: 784 * 0.9995 * (0.99 if t < T(10, 5) else 1.0)      # +~₹2,500 then back
    run(e, T(9, 14), T(10, 8), lambda t: down_prices(t, aaa=aaa, bbb=bbb))
    by = {t["underlying"]: t for t in s.trades}
    assert by["AAA"]["exit_reason"] == by["BBB"]["exit_reason"] == "pair_giveback"


def test_down_day_no_pair_when_totals_too_close():
    s = make_store({"AAA": 3, "BBB": 2, "CCC": 0, "DDD": 0, "HHH": 0})        # Totals 1 and −4: gap 5
    e = started(s)
    run(e, T(9, 14), T(9, 51), down_prices)
    assert entries(s) == []


# ---------------------------------------------------------------- NEUTRAL day
def neutral_prices(t, ccc_late=None, nifty_late=None):
    """Nifty +0.1% at 9:45 (NEUTRAL); banks flat; CCC −3.5% vs banks, 0.52% off its low; DDD +3.2%, 0.53% off its high."""
    n = 26026.0 if not (nifty_late and t >= nifty_late[0]) else nifty_late[1]
    px = {NIFTY: n, BANK: 60000.0, IT: 40000.0, "NSE:AAA-EQ": 1000.0, "NSE:BBB-EQ": 800.0, "NSE:HHH-EQ": 300.0}
    # CCC: falls to −4% by 9:47, bounces to −3.5% by 9:49 (0.52% off the low)
    if t < T(9, 45):
        c = 500.0
    elif t < T(9, 47):
        c = 500 - 20 * (t - T(9, 45)) / 120
    else:
        c = min(482.5, 480 + 2.5 * (t - T(9, 47)) / 120)
    px["NSE:CCC-EQ"] = ccc_late(t) if ccc_late and t >= T(9, 55) else c
    d = 400.0 if t < T(9, 45) else (min(415.0, 400 + 15 * (t - T(9, 45)) / 120) if t < T(9, 47) else max(412.8, 415 - 2.2 * (t - T(9, 47)) / 120))
    px["NSE:DDD-EQ"] = d
    return px


def neutral_run(e, end, **kw):
    # day highs/lows from the path itself (run() only knows the open)
    hi, lo = {}, {}

    def feed(t):
        p = neutral_prices(t, **kw)
        for s, v in p.items():
            if s.endswith("-EQ") and t >= T(9, 15):
                hi[s], lo[s] = max(hi.get(s, v), v), min(lo.get(s, v), v)
        return p
    for t in range(T(9, 14), end + 1):
        if (t - T(9, 14)) % 5 == 0:
            for s, v in feed(t).items():
                f = {"ltp": v, "volume_today": 1000}
                if s == NIFTY:
                    f["prev_close"] = NIFTY_PREV
                if s in hi:
                    f.update(day_high=hi[s], day_low=lo[s])
                e.on_tick(s, t, f)
        e.on_timer(t)


def test_neutral_day_reversal_long_and_short_then_target():
    s = make_store({"AAA": 0, "BBB": 0, "CCC": 2, "DDD": -1, "HHH": 0})
    e = started(s)
    # after entry CCC claws back to −1.5% vs banks: the −3.5% gap has more than halved -> target
    neutral_run(e, T(10, 1), ccc_late=lambda t: 492.5)
    assert s.bot_states["dt"]["day"]["type"] == "NEUTRAL"
    ent = {x["context"]["underlying"]: x for x in entries(s)}
    assert ent["CCC"]["side"] == "buy" and ent["DDD"]["side"] == "sell"
    assert ent["CCC"]["context"]["lots"] == int(2500 // (482.5 * 0.01))
    by = {t["underlying"]: t for t in s.trades}
    assert by["CCC"]["exit_reason"] == "target" and by["CCC"]["record"]["day_type"] == "NEUTRAL"
    assert round(by["CCC"]["record"]["stock_vs_sector"], 1) == -3.5


def test_neutral_day_nifty_band_stops_new_trades():
    s = make_store({"AAA": 0, "BBB": 0, "CCC": 2, "DDD": -1, "HHH": 0})
    e = started(s)
    neutral_run(e, T(9, 50), nifty_late=(T(9, 46), 26026 * 1.006))      # Nifty +0.6% from 9:45 before the first scan
    assert entries(s) == []
    assert "no new trades today" in s.bot_states["dt"]["day"]["blocked"]


# ---------------------------------------------------------------- data gaps, restarts
def test_no_prior_no_trades_and_a_warning():
    s = make_store(None)
    e = started(s)
    run(e, T(9, 14), T(9, 51), up_prices)
    assert entries(s) == []
    assert any("no Prior score from the last session" in x["message"] for x in s.events)


def test_stale_prior_is_refused():
    s = make_store({"AAA": 2, "BBB": 0, "CCC": -1, "DDD": 4, "HHH": 4}, as_of="2026-11-20")
    e = started(s)
    run(e, T(9, 14), T(9, 51), up_prices)
    assert entries(s) == [] and any("latest: 2026-11-20" in x["message"] for x in s.events)


def test_later_run_keeps_day_type_and_945_prices():
    s = make_store({"AAA": 2, "BBB": 0, "CCC": -1, "DDD": 4, "HHH": 4})
    e = started(s)
    run(e, T(9, 14), T(9, 46), up_prices)
    saved = s.bot_states["dt"]["day"]
    assert saved["type"] == "UP" and saved["bases"]["NSE:AAA-EQ"] == 1000.0 and saved["bases"][BANK] == 60000.0
    # the afternoon run joins with no morning bars: it must use the saved day type and 9:45 prices
    e2 = Engine(copy.deepcopy(config.load()), s, DAY_S, "pm")
    e2.start(T(12, 20))
    assert e2.bots["dt"].state.day["type"] == "UP"
    assert e2.ind._price_at("NSE:AAA-EQ", "09:45") == 1000.0


# ---------------------------------------------------------------- Prior score
def daily(closes, highs=None):
    return [(f"d{i:03d}", (highs or closes)[i], c) for i, c in enumerate(closes)]


def test_prior_compute_four_checks():
    c = copy.deepcopy(config.load())
    c["prior"]["min_sessions_for_high"] = 10
    m3, m6 = c["prior"]["sessions"]["m3"], c["prior"]["sessions"]["m6"]
    n = m6 + 2
    lin = lambda a, b: [a + (b - a) * i / (n - 1) for i in range(n)]   # noqa: E731
    F = ["F1", "F2", "F3", "F4", "F5"]
    # factor index returns: F1 best ... F5 worst
    d = {f: daily(lin(100, 100 + 50 - 10 * i)) for i, f in enumerate(F)}
    d[NIFTY] = daily(lin(100, 110))
    sectors = [f"S{i}" for i in range(7)]                               # S0 best vs Nifty ... S6 worst
    for i, sname in enumerate(sectors):
        d[sname] = daily(lin(100, 130 - 5 * i))
    d["NSE:NEAR-EQ"] = daily([100] * (n - 1) + [95], [100] * n)         # 5% off its high -> +1
    d["NSE:FAR-EQ"] = daily([100] * (n - 1) + [60], [100] * n)          # 40% off -> −1
    d["NSE:MID-EQ"] = daily([100] * (n - 1) + [80], [100] * n)          # 20% off -> 0
    members = {"F1": {"NEAR"}, "F2": set(), "F3": set(), "F4": {"FAR", "MID"}, "F5": {"FAR"}}
    sector_of = {"NEAR": "S0", "FAR": "S6", "MID": "S3", **{f"X{i}": f"S{i}" for i in (1, 2, 4, 5)}}   # ranked: sectors of stocks
    rows, summary = prior.compute(c, ["NEAR", "FAR", "MID", "NONE"], sector_of, members, d)
    by = {r["symbol"]: r for r in rows}
    assert summary["factor_top"] == ["F1", "F2"] and summary["factor_bottom"] == ["F4", "F5"]
    assert summary["sector_top"] == ["S0", "S1", "S2"] and summary["sector_bottom"] == ["S4", "S5", "S6"]
    assert by["NEAR"]["prior"] == 4                       # in a factor index, a top one, top sector, near high
    assert by["FAR"]["prior"] == 1 - 1 - 1 - 1            # only in bottom-2 indices, bottom sector, 40% off high
    assert by["MID"]["detail"] == {**by["MID"]["detail"], "factor_member": 1, "factor_rank": -1, "sector_rank": 0, "near_high": 0}
    assert by["NONE"]["prior"] == 0 and "NONE" in summary["no_history"] and "NONE" in summary["no_sector"]


def test_prior_compute_takes_run_rows_with_lows():
    # prior.run stores (day, high, close, low); the scoring must read the same rows
    c = copy.deepcopy(config.load())
    c["prior"]["min_sessions_for_high"] = 10
    n = c["prior"]["sessions"]["m6"] + 2
    row = lambda i, base: (f"d{i:03d}", base + i + 1, base + i, base + i - 1)          # noqa: E731
    d = {s: [row(i, 100) for i in range(n)] for s in ["F1", "F2", "F3", "F4", "F5", NIFTY, "S0", "NSE:AAA-EQ"]}
    rows, _ = prior.compute(c, ["AAA"], {"AAA": "S0"}, {f: set() for f in ["F1", "F2", "F3", "F4", "F5"]}, d)
    assert rows[0]["detail"]["near_high"] == 1


def test_prior_freshness_and_completed_day():
    from datetime import datetime, timezone
    assert prior.is_fresh("2026-11-27", "2026-11-30", 4) and not prior.is_fresh("2026-11-25", "2026-11-30", 4)
    assert not prior.is_fresh("2026-11-30", "2026-11-30", 4) and not prior.is_fresh(None, "2026-11-30", 4)
    at = lambda h, m: datetime(2026, 11, 30, h, m, tzinfo=prior.IST).astimezone(timezone.utc)   # noqa: E731
    assert prior.last_completed_day(at(16, 40), "15:45") == "2026-11-30"
    assert prior.last_completed_day(at(8, 40), "15:45") == "2026-11-29"


def test_down_day_pair_blocked_whole_when_one_side_fails_risk():
    # PM regime Bull = longs only: the short side fails, so neither side opens and nothing is logged as approved
    s = make_store({"AAA": 4, "BBB": 2, "CCC": 0, "DDD": 0, "HHH": 0},
                   controls={"trade_today": True, "regime": "bull", "direction": "both", "max_lots": 1})
    e = started(s)
    run(e, T(9, 14), T(9, 51), down_prices)
    assert entries(s) == [] and s.trades == [] and not e.groups
    rej = [x for x in s.signals if not x["approved"]]
    assert [x["context"]["underlying"] for x in rej] == ["BBB"] and "bull regime" in rej[0]["reject_reason"]
