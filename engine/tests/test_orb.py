"""BOT 4 (ORB, strategies/orb.yaml) on simulated sessions, and the evening consolidation setup. Fixtures only."""
import copy
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk import config  # noqa: E402
from botdesk.engine import Engine  # noqa: E402
from botdesk.orb import setup, true_ranges  # noqa: E402
from botdesk.rules import schema_errors  # noqa: E402
from botdesk.store import MemoryStore  # noqa: E402

DAY_S, PREV = "2026-12-01", "2026-11-30"
DAY = 1796083200 - 19800
T = lambda h, m, s=0: DAY + h * 3600 + m * 60 + s  # noqa: E731
NIFTY, BANK, IT = "NSE:NIFTY50-INDEX", "NSE:NIFTYBANK-INDEX", "NSE:NIFTYIT-INDEX"
REPO = Path(__file__).resolve().parents[2]
SECTOR = {"AAA": BANK, "BBB": BANK, "CCC": BANK, "DDD": IT, "EEE": IT}
SESSIONS = [f"2026-11-{d:02d}" for d in (17, 18, 19, 20, 23, 24, 25, 26, 27, 30)]


def rule():
    return yaml.safe_load((REPO / "strategies" / "orb.yaml").read_text(encoding="utf-8"))["rule"]


def setup_row(res=1000.0, sup=990.0, atr=30.0, days=5):
    return {"days": days, "resistance": res, "support": sup, "atr": atr, "k": 1.5}


def make_store(setups=None, results=frozenset(), prev_results=frozenset(), corp=(), controls=None):
    inst = []
    for s in SECTOR:
        inst += [{"symbol": f"NSE:{s}26DECFUT", "underlying": s, "exchange": "NSE", "type": "future", "expiry": "2026-12-29", "lot_size": 500},
                 {"symbol": f"NSE:{s}-EQ", "underlying": s, "exchange": "NSE", "type": "equity", "lot_size": 1}]
    st = MemoryStore(controls=controls, strategies=[{"strategy_id": "orb", "name": "ORB", "enabled": True, "stage": "paper",
                                                     "version": 1, "rule": rule(), "effective_from": DAY_S}],
                     instruments=inst, sector_map=dict(SECTOR), ban_list=set(), results=None if results is None else set(results))
    st.orb[(PREV, "orb")] = setups if setups is not None else {"AAA": setup_row()}
    st.results_by_day[PREV] = None if prev_results is None else set(prev_results)
    st.corp_actions = None if corp is None else list(corp)
    st.sessions[PREV] = list(SESSIONS)
    return st


def started(s, t0=T(9, 10), history_fn=None):
    e = Engine(copy.deepcopy(config.load()), s, DAY_S, "test", history_fn=history_fn)
    e.start(t0)
    return e


def run(e, start, end, prices, every=5):
    for t in range(start, end + 1):
        if (t - start) % every == 0:
            for s, p in prices(t).items():
                f = {"ltp": p, "volume_today": 1000}
                if s == NIFTY:
                    f["day_open"] = 26000.0
                e.on_tick(s, t, f)
        e.on_timer(t)


def opening(t, open_=1010.0, c1=(1015.0, 1005.0), later_close=1010.0, after=None):
    """Candle 1: opens at open_, high c1[0], low c1[1]; candles 2–4 sit at later_close; after(t) from 9:35."""
    if t < T(9, 15):
        return 1000.0
    if t < T(9, 17):
        return open_ + (c1[0] - open_) * (t - T(9, 15)) / 120
    if t < T(9, 19):
        return c1[0] + (c1[1] - c1[0]) * (t - T(9, 17)) / 120
    if t < T(9, 20):
        return (c1[0] + c1[1]) / 2
    if t < T(9, 35) or after is None:
        return later_close
    return after(t)


def prices(t, **stocks):
    """Nifty 26,050 (above its 26,000 open); each stock: a callable of t, else flat at 1000."""
    px = {NIFTY: 26050.0, BANK: 60000.0, IT: 40000.0}
    for s in SECTOR:
        px[f"NSE:{s}-EQ"] = stocks[s](t) if s in stocks else 1000.0
    return px


def entries(s):
    return [x for x in s.signals if x["kind"] == "entry" and x["approved"]]


def day(s):
    return s.bot_states["orb"]["day"]


def test_rule_file_matches_schema_and_mode_blocks_are_exclusive():
    assert schema_errors(rule()) == []
    bad = copy.deepcopy(rule())
    bad["day_type"] = {}
    assert schema_errors(bad)
    plain = copy.deepcopy(rule())
    del plain["mode"], plain["orb"]
    assert schema_errors(plain)                           # an ordinary bot needs an entry condition


# ---------------------------------------------------------------- evening setup
def rows_from(highs_lows_closes):
    return [(f"d{i:02d}", h, c, l) for i, (h, l, c) in enumerate(highs_lows_closes)]


def test_setup_takes_the_longest_qualifying_window_and_atr_before_it():
    p = rule()["orb"]
    # 15 sessions of TR 20, then: 7-day range 50 > 2.0 × ATR 20;  6-day range 40 > 1.75 × ATR 22.1 (its ATR includes the
    # 50-point day);  5-day range 25 ≤ 1.5 × ATR 22.9 -> the 5-day window
    pre = [(110, 90, 100)] * 15
    win = [(150, 100, 120), (145, 115, 125)] + [(130, 105, 120)] * 5
    s = setup(rows_from(pre + win), p)
    assert s["days"] == 5 and s["resistance"] == 130 and s["support"] == 105
    expected_atr = sum(true_ranges(rows_from(pre + win)[-5 - 15:-5])) / 14
    assert abs(s["atr"] - expected_atr) < 1e-3
    assert [t["days"] for t in s["tried"]] == [7, 6, 5]


def test_setup_none_when_no_window_qualifies_or_history_short():
    p = rule()["orb"]
    wide = [(110, 90, 100)] * 15 + [(100 + 30 * i, 90 + 30 * i, 95 + 30 * i) for i in range(7)]   # trending: no window tight
    assert setup(rows_from(wide), p)["days"] is None
    assert setup(rows_from([(110, 90, 100)] * 10), p)["days"] is None


# ---------------------------------------------------------------- the trade
def test_breakout_fills_at_first_trade_above_trigger_and_hits_target():
    s = make_store()
    e = started(s)
    # 9:40 first trade at 1,016 (above the 1,015.05 trigger); 10:30 target 1,016 + 2 × 26 = 1,068
    aaa = lambda t: opening(t, after=lambda t: 1012.0 if t < T(9, 40) else (1016.0 if t < T(10, 30) else 1070.0))
    run(e, T(9, 10), T(10, 31), lambda t: prices(t, AAA=aaa))
    assert day(s)["armed"]["AAA"]["trigger"] == 1015.05 and day(s)["armed"]["AAA"]["entered"]
    ent = entries(s)
    assert len(ent) == 1 and ent[0]["context"]["price"] == 1016.0
    # R = 1,016 − 990 = 26;  qty = floor(₹5,000 / 26) = 192 (under the ₹2,00,000 cap: 196)
    assert ent[0]["context"]["lots"] == 192
    t = s.trades[0]
    assert t["entry_price"] == 1016.0 and t["exit_reason"] == "TARGET" and t["stop_price"] == 990.0
    assert t["record"]["target"] == 1068.0 and t["record"]["resistance"] == 1000.0 and t["record"]["c1_high"] == 1015.0
    assert t["net_pnl"] < t["gross_pnl"]                                      # charges deducted


def test_stop_at_support_then_breakeven_and_time_exits():
    # STOP: after entry it falls to Support
    s = make_store()
    e = started(s)
    run(e, T(9, 10), T(10, 1), lambda t: prices(t, AAA=lambda t: opening(t, after=lambda t: 1016.0 if t < T(10, 0) else 989.0)))
    assert s.trades[0]["exit_reason"] == "STOP"
    # BREAKEVEN: +1R (1,042) moves the stop to entry; back to entry closes it
    s = make_store()
    e = started(s)
    path = lambda t: 1016.0 if t < T(9, 50) else (1043.0 if t < T(10, 0) else 1016.0)   # noqa: E731
    run(e, T(9, 10), T(10, 1), lambda t: prices(t, AAA=lambda t: opening(t, after=path)))
    assert s.trades[0]["exit_reason"] == "BREAKEVEN" and s.trades[0]["record"]["stop_moved_to_entry"]
    # TIME: neither by 15:15
    s = make_store()
    e = started(s)
    run(e, T(9, 10), T(15, 16), lambda t: prices(t, AAA=lambda t: opening(t, after=lambda t: 1016.0)), every=30)
    assert s.trades[0]["exit_reason"] == "TIME"


def test_opening_conditions_each_drop_the_stock():
    setups = {u: setup_row() for u in SECTOR}
    s = make_store(setups)
    e = started(s)
    run(e, T(9, 10), T(9, 36), lambda t: prices(
        t,
        AAA=lambda t: opening(t),                                     # passes
        BBB=lambda t: opening(t, open_=998.0),                        # opens below Resistance
        CCC=lambda t: opening(t, open_=1035.0, c1=(1040.0, 1032.0), later_close=1035.0),   # gap 35 > 1 ATR (30)
        DDD=lambda t: opening(t, c1=(1025.0, 1005.0)),                # candle 1 range 20 > 0.5 ATR (15)
        EEE=lambda t: opening(t, later_close=1017.0),                 # candles 2–4 close above candle 1
    ))
    d = day(s)
    assert set(d["armed"]) == {"AAA"}
    assert d["dropped"] == {"BBB": "opened at or below Resistance", "CCC": "gap above Resistance > 1 ATR",
                            "DDD": "candle 1 range > 0.5 ATR", "EEE": "a 9:20–9:35 candle closed outside candle 1"}


def test_setup_cancelled_by_close_below_c1_low_or_touching_support():
    s = make_store({"AAA": setup_row(), "BBB": setup_row()})
    e = started(s)
    run(e, T(9, 10), T(9, 51), lambda t: prices(
        t,
        AAA=lambda t: opening(t, after=lambda t: 1003.0),                         # 9:35–9:40 candle closes below 1,005
        BBB=lambda t: opening(t, after=lambda t: 1010.0 if t < T(9, 45) else (990.0 if t < T(9, 46) else 1016.0)),  # touches Support, then breaks out
    ))
    assert entries(s) == []
    assert day(s)["dropped"]["AAA"] == "5-min close below candle 1 low"
    assert day(s)["dropped"]["BBB"].startswith("touched Support")


def test_market_filter_waits_for_nifty_above_its_open():
    s = make_store()
    e = started(s)

    def px(t):
        p = prices(t, AAA=lambda t: opening(t, after=lambda t: 1016.0 if t < T(9, 50) else 1017.0))
        p[NIFTY] = 25990.0 if t < T(9, 50) else 26010.0
        return p
    run(e, T(9, 10), T(9, 52), px)
    ent = entries(s)
    assert len(ent) == 1 and ent[0]["context"]["price"] == 1017.0 and ent[0]["ts"] >= "2026-12-01T04:20"


# ---------------------------------------------------------------- exclusions and data errors
def test_exclusions_results_today_previous_session_and_corporate_actions():
    setups = {u: setup_row() for u in ("AAA", "BBB", "CCC", "DDD")}
    s = make_store(setups, results={"AAA"}, prev_results={"BBB"}, corp=[("CCC", "2026-11-25", "Bonus 1:1"), ("DDD", "2026-11-10", "Bonus 1:1")])
    started(s)
    d = day(s)
    assert d["excluded"]["AAA"] == "results today" and d["excluded"]["BBB"] == f"results on {PREV}"
    assert d["excluded"]["CCC"].startswith("Bonus 1:1 (ex 2026-11-25)")
    assert set(d["watch"]) == {"DDD"}                 # 10 Nov is before the last 8 sessions (from 19 Nov)


def test_no_results_calendar_or_corporate_actions_means_no_entries_and_an_error():
    for kw, msg in (({"results": None}, "today's results calendar isn't loaded"),
                    ({"prev_results": None}, "previous session"),
                    ({"corp": None}, "corporate actions")):
        s = make_store(**kw)
        e = started(s)
        run(e, T(9, 10), T(9, 41), lambda t: prices(t, AAA=lambda t: opening(t, after=lambda t: 1016.0)))
        assert entries(s) == [] and msg in day(s)["error"]
        assert any(x["level"] == "error" and "no entries today" in x["message"] for x in s.events)


def test_stale_or_missing_setups_is_an_error():
    s = make_store()
    s.orb = {("2026-11-20", "orb"): {"AAA": setup_row()}}
    started(s)
    assert "no consolidation setups from the last session (latest: 2026-11-20)" in day(s)["error"]


# ---------------------------------------------------------------- sizing and risk
def test_stop_too_wide_is_skipped_and_caps_shrink_quantity():
    s = make_store({"AAA": setup_row(sup=980.0), "BBB": setup_row(sup=999.0)})
    e = started(s)
    run(e, T(9, 10), T(9, 41), lambda t: prices(t, AAA=lambda t: opening(t, after=lambda t: 1016.0),
                                                BBB=lambda t: opening(t, after=lambda t: 1016.0)))
    assert day(s)["dropped"]["AAA"].startswith("stop 3.54% below entry > 3%")
    # BBB: R = 17 -> ₹5,000 / 17 = 294 shares, capped at 20% of capital: ₹2,00,000 / 1,016 = 196
    assert [x["context"]["lots"] for x in entries(s)] == [196]


def test_two_per_sector_then_the_third_waits_for_a_slot():
    s = make_store({u: setup_row() for u in ("AAA", "BBB", "CCC")})
    e = started(s)
    # all three banks break out (AAA first, CCC last); AAA hits target at 10:00, freeing a bank slot for CCC
    a = lambda t: 1016.0 if t < T(10, 0) else 1070.0                 # noqa: E731
    b = lambda t: 1016.0 if t >= T(9, 41) else 1012.0               # noqa: E731
    c = lambda t: 1016.0 if t >= T(9, 42) else 1012.0               # noqa: E731
    run(e, T(9, 10), T(10, 2), lambda t: prices(t, AAA=lambda t: opening(t, after=lambda t: 1012.0 if t < T(9, 40) else a(t)),
                                                BBB=lambda t: opening(t, after=b), CCC=lambda t: opening(t, after=c)))
    order = [x["context"]["underlying"] for x in entries(s)]
    assert order == ["AAA", "BBB", "CCC"]
    ccc = next(x for x in entries(s) if x["context"]["underlying"] == "CCC")
    assert ccc["ts"] >= "2026-12-01T04:30"                          # only after AAA's target at 10:00


def test_loss_budget_skips_and_kill_switch_stops_new_entries():
    # budget: ₹26,000 lost already + ₹4,992 new risk > ₹30,000 -> skipped
    s = make_store()
    s.bot_states["orb"] = {"session_date": DAY_S, "day": {}}
    e = started(s)
    e.bots["orb"].state.day["realized_net"] = -26000.0
    run(e, T(9, 10), T(9, 41), lambda t: prices(t, AAA=lambda t: opening(t, after=lambda t: 1016.0)))
    assert entries(s) == [] and day(s)["dropped"]["AAA"].startswith("loss budget: ₹26,000 lost")
    # kill switch: ₹20,000 lost, then a ~₹5,000 stop-out takes realized past 2.5% (₹25,000): BBB's later breakout is not taken
    s = make_store({"AAA": setup_row(), "BBB": setup_row()})
    e = started(s)
    e.bots["orb"].state.day["realized_net"] = -20000.0
    run(e, T(9, 10), T(10, 11), lambda t: prices(
        t, AAA=lambda t: opening(t, after=lambda t: 1016.0 if t < T(10, 0) else 989.0),
        BBB=lambda t: opening(t, after=lambda t: 1012.0 if t < T(10, 5) else 1016.0)))
    assert [x["context"]["underlying"] for x in entries(s)] == ["AAA"]
    assert day(s)["killed"] and any("no new entries today" in x["message"] for x in s.events)


def test_joining_after_the_open_takes_candles_from_history():
    s = make_store()
    got = []

    def history(sym, res, t0, t1):
        got.append((sym, res))
        c = [[T(9, 15), 1010, 1015, 1005, 1012, 1], [T(9, 20), 1012, 1013, 1006, 1010, 1],
             [T(9, 25), 1010, 1012, 1007, 1009, 1], [T(9, 30), 1009, 1013, 1006, 1011, 1]]
        return c
    e = started(s, t0=T(9, 30), history_fn=history)
    run(e, T(9, 30), T(9, 41), lambda t: prices(t, AAA=lambda t: 1011.0 if t < T(9, 40) else 1016.0))
    assert got == [("NSE:AAA-EQ", "5")] and day(s)["armed"]["AAA"]["c1h"] == 1015
    assert len(entries(s)) == 1


def test_restart_keeps_the_days_setups():
    s = make_store()
    e = started(s)
    run(e, T(9, 10), T(9, 36), lambda t: prices(t, AAA=lambda t: opening(t)))
    e2 = Engine(copy.deepcopy(config.load()), s, DAY_S, "pm")
    e2.start(T(12, 20))
    assert e2.bots["orb"].state.day["armed"]["AAA"]["trigger"] == 1015.05
    assert "NSE:AAA-EQ" in e2.modes["orb"].symbols()


def test_watch_list_overflowing_the_stream_gets_candles_from_history_then_only_armed_stream():
    setups = {u: setup_row() for u in SECTOR}
    s = make_store(setups)
    cfg = copy.deepcopy(config.load())
    plan = cfg["fyers"]["plan"]
    # room for the 2 sector indices + Nifty + 2 watched stocks: the other 3 watched stocks are polled
    cfg["fyers"]["limits"][plan]["ws_symbols"] = 5
    asked = []

    def history(sym, res, t0, t1):
        asked.append(sym)
        good = [[T(9, 15), 1010, 1015, 1005, 1012, 1], [T(9, 20), 1012, 1013, 1006, 1010, 1],
                [T(9, 25), 1010, 1012, 1007, 1009, 1], [T(9, 30), 1009, 1013, 1006, 1011, 1]]
        return good if sym != "NSE:EEE-EQ" else good[:2]                 # EEE: Fyers returns only 2 candles
    e = Engine(cfg, s, DAY_S, "test", history_fn=history)
    e.start(T(9, 10))
    streamed = {x for x in e.subscribed if x.endswith("-EQ")}
    assert len(streamed) == 2                                           # longest consolidations first, then by name
    run(e, T(9, 10), T(9, 36), lambda t: prices(t, **{u: (lambda t: opening(t)) for u in SECTOR}))
    assert sorted(asked) == sorted(f"NSE:{u}-EQ" for u in SECTOR if f"NSE:{u}-EQ" not in streamed)
    d = day(s)
    assert set(d["armed"]) == set(SECTOR) - {"EEE"} and d["dropped"]["EEE"].startswith("no complete 5-minute candles")
    assert d["pending"] == []
    # after the check only armed setups stream (room 5: Nifty + sector indices take 3, so 2 of the 4 armed)
    assert {x for x in e.subscribed if x.endswith("-EQ")} <= {f"NSE:{u}-EQ" for u in d["armed"]}


def test_parse_corporate_actions_keeps_splits_bonuses_rights():
    from botdesk.reference import parse_corporate_actions
    rows = [{"symbol": "aaa", "subject": "Bonus 1:1", "exDate": "25-Nov-2026"},
            {"symbol": "BBB", "subject": "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share", "exDate": "20-Nov-2026"},
            {"symbol": "CCC", "subject": "Rights 1:5 @ Premium Rs 90/-", "exDate": "19-Nov-2026"},
            {"symbol": "DDD", "subject": "Interim Dividend - Rs 5 Per Share", "exDate": "19-Nov-2026"},
            {"symbol": "EEE", "subject": "Bonus 1:1", "exDate": "-"}]
    pat = config.load()["reference"]["corporate_actions"]["purpose_regex"]
    assert [(s, d) for s, d, _ in parse_corporate_actions(rows, pat)] == [("AAA", "2026-11-25"), ("BBB", "2026-11-20"), ("CCC", "2026-11-19")]
