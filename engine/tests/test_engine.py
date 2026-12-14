"""Spec acceptance tests, run on a simulated session (test fixtures only — the engine never invents data)."""
import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk import config  # noqa: E402
from botdesk.costs import charges  # noqa: E402
from botdesk.engine import Engine  # noqa: E402
from botdesk.store import MemoryStore  # noqa: E402

DAY_S = "2026-12-01"
DAY = 1796083200 - 19800
T = lambda h, m, s=0: DAY + h * 3600 + m * 60 + s  # noqa: E731
FUT, IDX, EQ = "NSE:HDFCBANK26DECFUT", "NSE:NIFTYBANK-INDEX", "NSE:HDFCBANK-EQ"


def cfg():
    c = copy.deepcopy(config.load())
    c["session"]["feed_stale_seconds"] = 5          # the tests' silent windows are sized for a 5 s threshold
    return c


def b2_rule(**exit_over):
    x = {"target_pct": None, "stop_pct": 0.4, "time_stop_min": 20, "square_off": "15:15"}
    x.update(exit_over)
    return {"schema_version": 1, "name": "Laggard", "side": "long", "regimes": ["neutral"],
            "instrument": {"type": "future", "exchange": "NSE", "underlyings": ["HDFCBANK"], "future_expiry": "near"},
            "entry": {"evaluate": "on_bar_close", "timeframe": "1m",
                      "condition": {"op": "<=", "left": {"op": "-", "left": {"fn": "ret", "args": [{"ref": "sym"}, {"tf": "15m"}]},
                                    "right": {"fn": "ret", "args": [{"fn": "sector_index", "args": [{"ref": "sym"}]}, {"tf": "15m"}]}},
                                    "right": {"num": -0.8, "unit": "pct"}}},
            "exit": x, "size": {"lots": 1, "max_risk_inr": 10000, "capital_inr": 50_00_000},
            "limits": {"max_open_lots": 2, "per_symbol_per_day": 1, "cooldown_after_stop_min": 15, "max_trades_day": 10,
                       "daily_loss_inr": 25000, "consecutive_losses": 4, "consecutive_loss_pause_min": 60},
            "window": {"entries": ["09:30", "14:45"]}}


def store(rule=None, ban=frozenset(), controls=None):
    return MemoryStore(
        controls=controls,
        strategies=[{"strategy_id": "b2", "name": "Laggard", "enabled": True, "stage": "paper", "version": 1,
                     "rule": rule or b2_rule(), "effective_from": DAY_S}],
        instruments=[{"symbol": FUT, "underlying": "HDFCBANK", "exchange": "NSE", "type": "future", "expiry": "2026-12-29", "lot_size": 550},
                     {"symbol": EQ, "underlying": "HDFCBANK", "exchange": "NSE", "type": "equity", "lot_size": 1}],
        sector_map={"HDFCBANK": IDX}, ban_list=set(ban))


def path(t):
    """Future: flat 1700 until 09:15, then falls 0.1%/min to 09:31, then flat. Index flat."""
    m = max(0, min(16, (t - T(9, 15)) // 60))
    return {FUT: 1700 * (1 - 0.001 * m), IDX: 50000.0, EQ: 1695.0}


def run(e: Engine, start, end, price=path, tick_every=2, silent=None):
    for t in range(start, end + 1):
        if (t - start) % tick_every == 0 and not (silent and silent[0] <= t < silent[1]):
            px = price(t)
            for s, p in px.items():
                e.on_tick(s, t, {"ltp": p, "volume_today": (t - start) * 10})
        e.on_timer(t)


def started(s, t0=T(9, 14)):
    e = Engine(cfg(), s, DAY_S, "test")
    e.start(t0)
    return e


def test_entry_fills_next_tick_with_costs_and_logs_signal():
    s = store()
    e = started(s)
    run(e, T(9, 14), T(9, 33))
    sig = [x for x in s.signals if x["kind"] == "entry"]
    assert len(sig) == 1 and sig[0]["approved"] and sig[0]["symbol"] == FUT
    f = s.fills[0]
    assert f["side"] == "buy" and f["qty"] == 550
    sig_ts = T(9, 30)                                        # window opens 09:30; condition already true
    assert sig[0]["ts"] == __import__("botdesk.engine", fromlist=["iso"]).iso(sig_ts)
    fill_ts = sig_ts + 2                                     # the next tick after the signal
    assert f["price"] == pytest.approx(path(fill_ts)[FUT] * (1 + 1 / 10000), abs=1e-4)   # + 1 bp slippage, 4-dp price
    assert f["costs"] == charges("future", "NSE", "buy", f["price"], 550)
    assert (s.positions[("b2", FUT)]["qty"]) == 550


def test_time_stop_fires_within_1s_between_bars():
    s = store()
    e = started(s)
    run(e, T(9, 14), T(9, 33))
    entry_ts = e.groups[next(iter(e.groups))].entry_ts
    run(e, T(9, 33) + 1, entry_ts + 20 * 60 + 1, tick_every=45)   # sparse ticks: exits must not wait for a bar
    ex = [x for x in s.signals if x["kind"] == "exit"]
    assert ex and ex[0]["context"]["reason"] == "time_stop"
    assert ex[0]["ts"] <= __import__("botdesk.engine", fromlist=["iso"]).iso(entry_ts + 20 * 60 + 1)


def test_pm_stand_down_closes_open_trade_within_1s():
    s = store()
    e = started(s)
    run(e, T(9, 14), T(9, 33))
    assert e.groups
    s.controls = {**s.controls, "trade_today": False, "reason": "event risk"}
    run(e, T(9, 33) + 1, T(9, 33) + 1)
    assert any(x["kind"] == "exit" and x["context"]["reason"] == "pm" for x in s.signals)
    run(e, T(9, 33) + 2, T(9, 34))
    assert not e.groups and ("b2", FUT) not in s.positions


def test_regime_change_closes_off_roster_bot():
    s = store()
    e = started(s)
    run(e, T(9, 14), T(9, 33))
    s.controls = {**s.controls, "regime": "bear", "reason": "breakdown"}
    run(e, T(9, 33) + 1, T(9, 34))
    assert any(x.get("context", {}).get("reason") == "regime" for x in s.signals if x["kind"] == "exit")


def test_kill_and_restart_restores_position_and_time_stop():
    s = store()
    e = started(s)
    run(e, T(9, 14), T(9, 33))
    entry_ts = e.groups[next(iter(e.groups))].entry_ts
    e.shutdown()
    e2 = started(s, T(9, 40))                                  # fresh process, same store
    assert len(e2.groups) == 1 and e2.groups[next(iter(e2.groups))].entry_ts == entry_ts
    assert e2.bots["b2"].state.trades_today == 1
    run(e2, T(9, 40), entry_ts + 20 * 60 + 15)
    assert any(x["kind"] == "exit" and x["context"]["reason"] == "time_stop" for x in s.signals)


def test_feed_silent_blocks_entries_then_resumes():
    s = store()
    e = started(s)
    run(e, T(9, 14), T(9, 30) - 30)
    run(e, T(9, 30) - 29, T(9, 30) + 5, silent=(T(9, 30) - 29, T(9, 30) + 5))   # silent across the 09:30 bar close
    assert any(x["kind"] == "feed" and "silent" in x["message"] for x in s.events)
    assert not s.fills
    assert [x["reject_reason"] for x in s.signals if not x["approved"]] == ["feed stale"]
    run(e, T(9, 30) + 6, T(9, 32))
    assert any(x["kind"] == "feed" and "back" in x["message"] for x in s.events)
    assert s.fills and s.fills[0]["ts"] > __import__("botdesk.engine", fromlist=["iso"]).iso(T(9, 31))     # next bar close after resume


def test_ban_list_and_missing_ban_list_reject():
    s = store(ban={"HDFCBANK"})
    e = started(s)
    run(e, T(9, 14), T(9, 33))
    rej = [x for x in s.signals if not x["approved"]]
    assert rej and rej[0]["reject_check"] == "order_sanity" and "ban" in rej[0]["reject_reason"]
    s2 = store()
    s2.ban = None                                              # ban list failed to load today
    e2 = started(s2)
    run(e2, T(9, 14), T(9, 33))
    assert [x for x in s2.signals if not x["approved"]][0]["reject_reason"] == "today's F&O ban list isn't loaded"


def test_daily_loss_pauses_bot_for_the_day():
    s = store(rule=b2_rule(stop_pct=None, time_stop_min=200))
    s.strategies[0]["rule"]["limits"]["daily_loss_inr"] = 3000
    e = started(s)
    crash = lambda t: {**path(t), FUT: path(t)[FUT] * (0.99 if t > T(9, 34) else 1)}  # noqa: E731
    run(e, T(9, 14), T(9, 36), price=crash)
    assert e.bots["b2"].state.paused_for_day
    assert any(x.get("context", {}).get("reason") == "limit" for x in s.signals if x["kind"] == "exit")


def test_replay_is_deterministic():
    def once():
        s = store()
        e = started(s)
        run(e, T(9, 14), T(9, 56))
        return [(f["ts"], f["symbol"], f["side"], f["price"], f["qty"]) for f in s.fills]
    a, b = once(), once()
    assert a and a == b


def test_pnl_net_of_costs_matches_hand_calc():
    s = store()
    e = started(s)
    run(e, T(9, 14), T(9, 56))
    buy, sell = s.fills[0], s.fills[1]
    gross = (sell["price"] - buy["price"]) * 550
    net = gross - buy["costs"]["total"] - sell["costs"]["total"]
    assert e.bots["b2"].realized == pytest.approx(net, abs=0.01)
    desk = [p for p in s.pnl if p["bot"] == "desk"][-1]
    assert desk["realized"] == pytest.approx(round(net, 2), abs=0.01)


def test_bad_tick_ignored_until_confirmed():
    s = store()
    e = started(s)
    run(e, T(9, 14), T(9, 20))
    e.on_tick(FUT, T(9, 20, 5), {"ltp": 1500})                 # one wild print (> 2% for futures)
    assert e.ltp(FUT) != 1500
    e.on_tick(FUT, T(9, 20, 6), {"ltp": 1502})                 # a second print near it confirms the move
    assert e.ltp(FUT) == 1502


def test_short_straddle_two_legs_group_stop():
    nifty = "NSE:NIFTY50-INDEX"
    legs = [{"right": r, "action": "sell", "expiry": "current_week", "strike": {"mode": "atm_offset", "value": 0}, "ratio": 1}
            for r in ("CE", "PE")]
    rule = {**b2_rule(stop_pct=30, time_stop_min=None), "side": "short", "regimes": ["neutral"],
            "instrument": {"type": "option", "exchange": "NSE", "underlyings": ["NIFTY"], "legs": legs},
            "entry": {"evaluate": "on_bar_close", "timeframe": "1m",
                      "condition": {"op": ">", "left": {"fn": "ltp", "args": [{"ref": "underlying"}]}, "right": {"num": 1, "unit": "abs"}}}}
    s = store(rule=rule)
    s.instruments = [{"symbol": f"NSE:NIFTY26D08{k}{r}", "underlying": "NIFTY", "exchange": "NSE", "type": "option",
                      "option_right": r, "expiry": "2026-12-08", "strike": k, "lot_size": 75}
                     for k in (25950, 26000, 26050) for r in ("CE", "PE")]
    ce, pe = "NSE:NIFTY26D0826000CE", "NSE:NIFTY26D0826000PE"

    def px(t):
        spike = t > T(9, 40)
        return {nifty: 26010.0, ce: 130.0 if spike else 100.0, pe: 140.0 if spike else 100.0}
    e = started(s)
    run(e, T(9, 14), T(9, 42), price=px)
    entries = [f for f in s.fills if f["exit_reason"] is None]
    assert sorted(f["symbol"] for f in entries) == [ce, pe] and all(f["side"] == "sell" and f["qty"] == 75 for f in entries)
    exits = [f for f in s.fills if f["exit_reason"] == "stop"]
    assert sorted(f["symbol"] for f in exits) == [ce, pe]          # both legs leave together on the group stop (+35% > 30%)
    assert not e.groups


def test_spec_replay_of_recorded_ticks_reproduces_paper_trades():
    """Spec acceptance #1: same rule, same recorded day -> replay and paper produce identical trades."""
    from botdesk.engine import TICK_FIELDS
    from botdesk.replay import replay_rows
    s = store()
    e = started(s)
    run(e, T(9, 14), T(9, 56))
    paper = [(f["ts"], f["symbol"], f["side"], f["qty"], f["price"]) for f in s.fills]
    rows = [{"ts": t[0], "symbol": t[1], "ltp": t[2], **dict(zip(TICK_FIELDS, t[3:]))} for t in e.tick_log]
    s2 = store()
    e2 = started(s2, int(rows[0]["ts"]) - 1)
    replay_rows(e2, rows)
    replay = [(f["ts"], f["symbol"], f["side"], f["qty"], f["price"]) for f in s2.fills]
    assert paper and replay == paper


def test_bot_capital_caps_margin():
    rule = b2_rule()
    rule["size"]["capital_inr"] = 1_00_000                  # 50% = ₹50k margin; one lot needs ≈ ₹1.84L
    s = store(rule=rule)
    e = started(s)
    run(e, T(9, 14), T(9, 33))
    rej = [x for x in s.signals if not x["approved"]]
    assert rej and rej[0]["reject_check"] == "desk_limits" and "this bot's capital" in rej[0]["reject_reason"]


def test_option_bad_tick_threshold_is_wider():
    s = store()
    e = started(s)
    run(e, T(9, 14), T(9, 20))
    from botdesk.contracts import Contract
    sym = "NSE:NIFTY26D0826000CE"
    e.contract_info[sym] = Contract(sym, "NIFTY", "NSE:NIFTY50-INDEX", "option", "NSE", 75)
    for i in range(3):
        e.on_tick(sym, T(9, 18, i * 20), {"ltp": 100.0})
    e.on_timer(T(9, 19))
    e.on_tick(sym, T(9, 19, 5), {"ltp": 107.0})               # +7%: fine for an option (10%), would be bad for a future
    assert e.ltp(sym) == 107.0


def test_bar_volume_written_as_whole_numbers():
    from botdesk.engine import _whole
    assert _whole(10278.0) == 10278 and isinstance(_whole(10278.0), int)
    assert _whole(None) is None and _whole("5.0") == 5


def test_clock_based_trigger_never_holds_the_queue_for_a_later_session():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from session import at, pick_run
    c, d, w = cfg(), "2026-12-11", 40 * 60
    assert pick_run(c, d, at(d, "05:51"), w) is None          # yesterday's pm cron firing at dawn: exits
    assert pick_run(c, d, at(d, "08:23"), w) == "am"
    assert pick_run(c, d, at(d, "11:35"), w) == "am"          # late am backup mid-morning: still am
    assert pick_run(c, d, at(d, "12:07"), w) == "am"          # am still trading; pm comes from its own trigger
    assert pick_run(c, d, at(d, "12:17"), w) == "pm"          # both windows open: the later session
    assert pick_run(c, d, at(d, "12:53"), w) == "pm"
    assert pick_run(c, d, at(d, "15:50"), w) is None


def test_desk_loss_cap_is_the_sum_of_the_bots_daily_limits():
    from botdesk.risk import desk_loss_cap
    dl = config.load()["desk_limits"]
    assert desk_loss_cap(dl, [15_000, 15_000]) == 30_000
    assert desk_loss_cap(dl, [15_000, 15_000, 25_000]) == 55_000                       # a new bot adds its limit
    assert desk_loss_cap(dl, []) is None                                                # no bots on: nothing to cap
    assert desk_loss_cap({"daily_loss_cap": None, "daily_loss_cap_inr": 100_000}, [15_000]) == 100_000
