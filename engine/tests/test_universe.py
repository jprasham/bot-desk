"""Universe bots (strategies/*.yaml) on a simulated session: scan, rank, size, record, exit. Fixtures only."""
import copy
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk import config  # noqa: E402
from botdesk.engine import Engine  # noqa: E402
from botdesk.rules import schema_errors  # noqa: E402
from botdesk.store import MemoryStore  # noqa: E402

DAY_S = "2026-12-01"
DAY = 1796083200 - 19800
T = lambda h, m, s=0: DAY + h * 3600 + m * 60 + s  # noqa: E731
NIFTY, BANK, IT = "NSE:NIFTY50-INDEX", "NSE:NIFTYBANK-INDEX", "NSE:NIFTYIT-INDEX"
REPO = Path(__file__).resolve().parents[2]
STOCKS = {"AAA": BANK, "BBB": BANK, "CCC": BANK, "DDD": BANK, "EEE": BANK, "FFF": BANK, "GGG": BANK, "HHH": IT}


def rule(slug: str) -> dict:
    return yaml.safe_load((REPO / "strategies" / f"{slug}.yaml").read_text(encoding="utf-8"))["rule"]


def cfg(sector_cap=None):
    c = copy.deepcopy(config.load())
    c["desk_limits"]["sector_max_pct_of_gross"] = sector_cap
    return c


def store(slug: str, results=frozenset(), controls=None):
    inst = []
    for s in STOCKS:
        inst += [{"symbol": f"NSE:{s}26DECFUT", "underlying": s, "exchange": "NSE", "type": "future", "expiry": "2026-12-29", "lot_size": 500},
                 {"symbol": f"NSE:{s}-EQ", "underlying": s, "exchange": "NSE", "type": "equity", "lot_size": 1}]
    return MemoryStore(controls=controls,
                       strategies=[{"strategy_id": slug, "name": slug, "enabled": True, "stage": "paper", "version": 1,
                                    "rule": rule(slug), "effective_from": DAY_S}],
                       instruments=inst, sector_map=dict(STOCKS), ban_list=set(), results=set(results))


def run(e: Engine, start, end, prices, every=5, vol=None):
    for t in range(start, end + 1):
        if (t - start) % every == 0:
            for s, p in prices(t).items():
                f = {"ltp": p, "volume_today": (vol(s, t) if vol else 1000 * (t - T(9, 15)))}
                if s.endswith("-EQ"):
                    f.update(day_high=max(p, prices(T(9, 15))[s] * 1.0), day_low=min(p, prices(T(9, 15))[s]))
                e.on_tick(s, t, f)
        e.on_timer(t)


def started(s, c=None, t0=T(9, 14)):
    e = Engine(c or cfg(), s, DAY_S, "test")
    e.start(t0)
    return e


def ramp(t, start_px, end_px, t0=T(9, 45), t1=T(9, 49)):
    """Flat until t0, linear to end_px at t1, flat after."""
    if t <= t0:
        return start_px
    if t >= t1:
        return end_px
    return start_px + (end_px - start_px) * (t - t0) / (t1 - t0)


def test_rule_files_match_schema():
    for slug in ("relative_strength", "reversal"):
        assert schema_errors(rule(slug)) == []


# ---------------------------------------------------------------- Relative Strength
def rs_prices(t):
    """Weak market (Nifty -0.5%), banks strong (+0.3%): AAA..GGG beat the sector by 0.6..1.8%; HHH (IT) doesn't qualify."""
    px = {NIFTY: ramp(t, 26000, 26000 * 0.995), BANK: ramp(t, 60000, 60000 * 1.003), IT: ramp(t, 40000, 40000 * 0.995)}
    for i, s in enumerate(["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG"]):
        px[f"NSE:{s}-EQ"] = ramp(t, 1000, 1000 * (1 + (0.9 + 0.2 * i) / 100))
    px["NSE:HHH-EQ"] = ramp(t, 500, 500 * 1.01)
    return px


def test_relative_strength_ranks_sizes_records_and_caps_at_five():
    s = store("relative_strength")
    e = started(s)
    run(e, T(9, 14), T(9, 52), rs_prices)
    entries = [x for x in s.signals if x["kind"] == "entry" and x["approved"]]
    # 7 bank stocks qualify at the 09:50 check; only the 5 with the biggest stock-vs-sector gap are taken
    assert sorted(x["context"]["underlying"] for x in entries) == ["CCC", "DDD", "EEE", "FFF", "GGG"]
    assert all(x["side"] == "buy" for x in entries)
    rec = next(x for x in entries if x["context"]["underlying"] == "GGG")["context"]["record"]
    assert round(rec["nifty_move"], 2) == -0.5 and round(rec["sector_move"], 2) == 0.3 and round(rec["stock_move"], 2) == 2.1
    # ₹5,000 risk at a 1% stop on a ~₹1,021 stock = 489 shares = ~₹5L, capped at ₹3,00,000 -> 293 shares
    f = next(x for x in s.fills if x["symbol"] == "NSE:GGG-EQ")
    assert f["qty"] == 300000 // 1021 and f["side"] == "buy"
    # 0.05% slippage against us on the fill
    assert abs(f["price"] / 1021 - 1.0005) < 1e-6
    assert any(x["kind"] == "scan" and "7 qualified" in x["message"] for x in s.events)


def test_each_five_minute_check_runs_once_despite_late_polled_quotes():
    s = store("relative_strength")
    e = started(s)
    run(e, T(9, 14), T(9, 54, 50), rs_prices)
    calls = []
    real = e._scan
    e._scan = lambda b: (calls.append(e.now), real(b))
    e.on_timer(T(9, 55, 0))                                   # the 09:55 check
    # a quote stamped 09:54:58 is drained from the queue just after it: it reopens the 09:54 bar, which the next
    # timer closes again — still the 09:55 minute (seen live on Dec 11: scans at 12:35:00 and 12:35:11)
    e.on_tick("NSE:HHH-EQ", T(9, 54, 58), {"ltp": 505.0, "volume_today": 1})
    e.on_timer(T(9, 55, 11))
    assert calls == [T(9, 55, 0)]
    summary = next(x["message"] for x in s.events if "stocks with full data" in x["message"])
    assert summary == "relative_strength 09:45: 0 qualified, 0 opened, 8/8 stocks with full data · nifty move +0.00"


def test_relative_strength_square_off_logs_trades_with_moves():
    s = store("relative_strength")
    e = started(s)
    run(e, T(9, 14), T(9, 52), rs_prices, every=5)
    run(e, T(15, 14, 50), T(15, 15, 20), rs_prices, every=5)
    assert len(s.trades) == 5
    tr = s.trades[0]
    assert tr["exit_reason"] == "square_off" and tr["side"] == "long" and tr["stop_price"] == round(tr["entry_price"] * 0.99, 2)
    assert tr["net_pnl"] == round(tr["gross_pnl"] - tr["costs"], 2) and tr["costs"] > 0
    assert set(tr["record"]) == {"nifty_move", "sector_move", "stock_move"}


def test_relative_strength_short_side_in_strong_market_and_regime_blocks_it():
    def prices(t):
        px = {NIFTY: ramp(t, 26000, 26000 * 1.005), BANK: ramp(t, 60000, 60000 * 0.997), IT: ramp(t, 40000, 40000)}
        for s in STOCKS:
            px[f"NSE:{s}-EQ"] = ramp(t, 1000, 1000)
        px["NSE:AAA-EQ"] = ramp(t, 1000, 1000 * 0.99)               # -1.0%: 0.7% below its sector
        return px
    s = store("relative_strength")
    run(started(s), T(9, 14), T(9, 52), prices)
    e1 = [x for x in s.signals if x["kind"] == "entry"]
    assert len(e1) == 1 and e1[0]["approved"] and e1[0]["side"] == "sell"
    s2 = store("relative_strength", controls={"trade_today": True, "regime": "bull", "direction": "both", "max_lots": 1})
    run(started(s2), T(9, 14), T(9, 52), prices)
    rej = [x for x in s2.signals if not x["approved"]]
    assert rej and rej[0]["reject_check"] == "regime" and not s2.fills


def test_results_day_and_missing_calendar_block_entries():
    s = store("relative_strength", results={"GGG"})
    run(started(s), T(9, 14), T(9, 52), rs_prices)
    taken = sorted(x["context"]["underlying"] for x in s.signals if x["kind"] == "entry" and x["approved"])
    assert "GGG" not in taken and len(taken) == 5                      # next-best (BBB) takes its slot
    s2 = store("relative_strength")
    s2.results = None                                                  # calendar failed to load
    run(started(s2), T(9, 14), T(9, 52), rs_prices)
    assert not s2.fills and {x["reject_reason"] for x in s2.signals if not x["approved"]} == {"today's results calendar isn't loaded"}


def test_desk_sector_cap_still_applies_across_bots():
    s = store("relative_strength")
    run(started(s, cfg(sector_cap=40)), T(9, 14), T(9, 52), rs_prices)
    taken = [x for x in s.signals if x["kind"] == "entry" and x["approved"]]
    assert len(taken) == 1                                             # all candidates are banks: 2nd would be 100% of gross
    assert any("sector" in (x["reject_reason"] or "") for x in s.signals if not x["approved"])


# ---------------------------------------------------------------- Reversal
def history_5m(e: Engine, sym: str, per_bar: float, days=20):
    """20 past sessions of 5-minute bars, each bar `per_bar` shares."""
    candles = []
    for d in range(1, days + 1):
        day0 = DAY - d * 86400
        for k in range(75):
            candles.append([day0 + 9 * 3600 + 15 * 60 + k * 300, 1, 1, 1, 1, per_bar])
    e.market.load_5m_history(sym, candles)


def rev_prices(t):
    """AAA spikes +4% by 09:47 (sector flat) then fades to +3.3%; BBB drops -4% then bounces; CCC spikes on heavy volume."""
    px = {NIFTY: 26000.0, BANK: 60000.0, IT: 40000.0}
    for s in STOCKS:
        px[f"NSE:{s}-EQ"] = 1000.0
    up = ramp(t, 1000, 1040, T(9, 45), T(9, 47))
    px["NSE:AAA-EQ"] = up if t < T(9, 48) else ramp(t, 1040, 1033, T(9, 48), T(9, 49))
    dn = ramp(t, 1000, 960, T(9, 45), T(9, 47))
    px["NSE:BBB-EQ"] = dn if t < T(9, 48) else ramp(t, 960, 967, T(9, 48), T(9, 49))
    px["NSE:CCC-EQ"] = px["NSE:AAA-EQ"]
    return px


def day_extremes(t):
    return {"NSE:AAA-EQ": (1040, 1000), "NSE:BBB-EQ": (1000, 960), "NSE:CCC-EQ": (1040, 1000)}


def run_rev(e, start, end, prices):
    for t in range(start, end + 1):
        if (t - start) % 5 == 0:
            for s, p in prices(t).items():
                elapsed = max(0, t - T(9, 15))
                vol = elapsed / 300 * (3000 if s == "NSE:CCC-EQ" else 1000)  # CCC trades 3x its normal volume
                f = {"ltp": p, "volume_today": vol}
                hi_lo = day_extremes(t).get(s)
                if hi_lo and t >= T(9, 47):
                    f.update(day_high=hi_lo[0], day_low=hi_lo[1])
                elif s.endswith("-EQ"):
                    f.update(day_high=max(p, 1000), day_low=min(p, 1000))
                e.on_tick(s, t, f)
        e.on_timer(t)


def started_rev(s):
    e = started(s)
    for st in STOCKS:
        history_5m(e, f"NSE:{st}-EQ", 1000)
    return e


def test_reversal_fades_light_volume_spike_and_skips_heavy_volume():
    s = store("reversal")
    e = started_rev(s)
    run_rev(e, T(9, 14), T(9, 52), rev_prices)
    entries = {x["context"]["underlying"]: x for x in s.signals if x["kind"] == "entry" and x["approved"]}
    assert set(entries) == {"AAA", "BBB"}                         # CCC: relative volume 3.0 -> skipped
    assert entries["AAA"]["side"] == "sell" and entries["BBB"]["side"] == "buy"
    rec = entries["AAA"]["context"]["record"]
    assert round(rec["gap_vs_sector"], 2) == 3.3 and 0.9 < rec["relative_volume"] < 1.1


def test_reversal_exits_when_gap_halves_in_its_favour():
    s = store("reversal")
    e = started_rev(s)
    run_rev(e, T(9, 14), T(9, 52), rev_prices)

    def later(t):
        px = rev_prices(t)
        px["NSE:AAA-EQ"] = ramp(t, 1033, 1016, T(9, 52), T(9, 54))   # gap 3.3% -> 1.6% (half of entry = 1.65%)
        px["NSE:BBB-EQ"] = ramp(t, 967, 975, T(9, 52), T(9, 54))     # gap -3.3% -> -2.5%: not yet half
        return px
    run_rev(e, T(9, 52, 1), T(9, 56), later)
    trades = {t["underlying"]: t for t in s.trades}
    assert set(trades) == {"AAA"} and trades["AAA"]["exit_reason"] == "rule" and trades["AAA"]["side"] == "short"
    assert trades["AAA"]["gross_pnl"] > 0


def test_reversal_without_volume_history_never_fires():
    s = store("reversal")
    e = started(s)                                                 # no 5-minute history loaded
    run_rev(e, T(9, 14), T(9, 52), rev_prices)
    assert not [x for x in s.signals if x["kind"] == "entry"]



def todays_5m(e: Engine, prices, until):
    """The 5-minute bars a pm run loads at start-up (09:15 → until), from the same price path."""
    for sym in prices(T(9, 15)):
        e.market.load_5m_history(sym, [[t, 0, 0, 0, prices(t + 300)[sym], 0] for t in range(T(9, 15), until, 300)])


def test_pm_run_keeps_am_trades_and_squares_off_all_of_them():
    """Dec 14: the pm run numbered its new trades from 1 again and overwrote a restored am trade (NAM-INDIA),
    which then was never squared off. Every trade from both runs must close at 15:15."""
    s = store("relative_strength")
    am = Engine(cfg(), s, DAY_S, "am")
    am.start(T(9, 14))
    run(am, T(9, 14), T(9, 52), rs_prices)
    am_open = {g.underlying for g in am.groups.values()}
    assert len(am_open) == 5
    am.shutdown()

    def later(t):                                                     # CCC falls through its 1% stop after 12:20
        px = rs_prices(t)
        if t > T(12, 21):
            px["NSE:CCC-EQ"] = 1000 * 1.011 * 0.98
        return px
    import itertools
    import botdesk.engine as engine_module
    engine_module._group_ids = itertools.count(1)                     # a new run is a new process: counters restart
    pm = Engine(cfg(), s, DAY_S, "pm")
    pm.start(T(12, 20, 20))
    todays_5m(pm, later, T(12, 20))
    assert {g.underlying for g in pm.groups.values()} == am_open
    run(pm, T(12, 20, 20), T(12, 30, 5), later)
    assert len(pm.groups) == 5 and "BBB" in {g.underlying for g in pm.groups.values()}   # BBB took CCC's slot
    run(pm, T(15, 14, 50), T(15, 15, 20), later)
    assert not pm.groups and not s.positions
    assert {t["underlying"] for t in s.trades} == am_open | {"BBB"}


def test_intraday_trade_carried_from_an_earlier_day_is_closed_at_the_open():
    s = store("relative_strength")
    s.positions[("relative_strength", "NSE:AAA-EQ")] = {
        "strategy_id": "relative_strength", "symbol": "NSE:AAA-EQ", "qty": 285, "avg_price": 1000.0,
        "detail": {"group": "g2026-11-30-2", "underlying": "AAA", "side": "long", "entry_day": "2026-11-30",
                   "entry_ts": T(12, 5) - 86400, "segment": "equity_intraday", "lot_size": 1}}
    e = Engine(cfg(), s, DAY_S, "am")
    e.start(T(9, 0))
    assert len(e.groups) == 1
    run(e, T(9, 14, 50), T(9, 15, 30), rs_prices)
    assert not e.groups and not s.positions
    assert [t["exit_reason"] for t in s.trades] == ["carried_over"]


def test_position_already_in_the_trade_log_is_not_revived():
    """Dec 15: NAM-INDIA was recorded as closed by hand; the am run re-saves its open copy at shutdown."""
    s = store("relative_strength")
    s.positions[("relative_strength", "NSE:AAA-EQ")] = {
        "strategy_id": "relative_strength", "symbol": "NSE:AAA-EQ", "qty": 285, "avg_price": 1000.0,
        "detail": {"group": "g2026-11-30-2", "underlying": "AAA", "side": "long", "entry_day": "2026-11-30",
                   "segment": "equity_intraday", "lot_size": 1, "signal_id": 97}}
    s.trades.append({"signal_id": 97, "underlying": "AAA", "exit_reason": "square_off"})
    e = Engine(cfg(), s, DAY_S, "pm")
    e.start(T(12, 20))
    assert not e.groups and not s.positions
    assert any("stale open position removed" in x["message"] for x in s.events)


def test_results_calendar_duplicate_rows_kept_once():
    # 15 Dec: NSE listed one meeting twice; the upsert then failed and the calendar counted as "not loaded",
    # so every entry was refused for skip_results_day.
    from botdesk.reference import parse_results_calendar
    row = {"symbol": "abc", "date": "15-Dec-2026", "purpose": "Financial Results", "bm_desc": ""}
    out = parse_results_calendar([row, dict(row), {**row, "symbol": "XYZ"}], "(?i)results")
    assert [(s, d) for s, d, _ in out] == [("ABC", "2026-12-15"), ("XYZ", "2026-12-15")]
