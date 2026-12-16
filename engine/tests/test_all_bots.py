"""Dress rehearsal: all four strategy files in one engine for a whole simulated day, with the am -> pm hand-over.
Nothing here checks one bot's rule in detail (each has its own tests); it checks they run together cleanly."""
import copy
import math
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk import config  # noqa: E402
from botdesk.engine import Engine  # noqa: E402
from botdesk.store import MemoryStore  # noqa: E402

DAY_S, PREV = "2026-12-01", "2026-11-30"
DAY = 1796083200 - 19800
T = lambda h, m, s=0: DAY + h * 3600 + m * 60 + s  # noqa: E731
NIFTY, BANK, IT = "NSE:NIFTY50-INDEX", "NSE:NIFTYBANK-INDEX", "NSE:NIFTYIT-INDEX"
REPO = Path(__file__).resolve().parents[2]
STOCKS = {"AAA": BANK, "BBB": BANK, "CCC": BANK, "DDD": BANK, "EEE": BANK, "FFF": IT, "GGG": IT, "HHH": IT}
SLUGS = ["reversal", "relative_strength", "day_type", "orb"]


def doc(slug):
    return yaml.safe_load((REPO / "strategies" / f"{slug}.yaml").read_text(encoding="utf-8"))


def make_store():
    inst = []
    for s in STOCKS:
        inst += [{"symbol": f"NSE:{s}26DECFUT", "underlying": s, "exchange": "NSE", "type": "future", "expiry": "2026-12-29", "lot_size": 500},
                 {"symbol": f"NSE:{s}-EQ", "underlying": s, "exchange": "NSE", "type": "equity", "lot_size": 1}]
    st = MemoryStore(strategies=[{"strategy_id": slug, "name": doc(slug)["rule"]["name"], "enabled": True, "stage": "paper",
                                  "version": 1, "rule": doc(slug)["rule"], "effective_from": DAY_S} for slug in SLUGS],
                     instruments=inst, sector_map=dict(STOCKS), ban_list=set(), results=set())
    st.priors[PREV] = {s: {"prior": p, "detail": {}} for s, p in zip(STOCKS, [3, 2, 1, 0, -1, 2, 0, -2])}
    st.orb[(PREV, "orb")] = {"AAA": {"days": 5, "resistance": 1000.0, "support": 990.0, "atr": 30.0, "k": 1.5},
                             "FFF": {"days": 7, "resistance": 2000.0, "support": 1960.0, "atr": 50.0, "k": 2.0}}
    st.results_by_day[PREV] = set()
    return st


def prices(t):
    """An UP day (Nifty +0.38% at 9:45, open 26,050), banks firm, IT soft. AAA: ORB opening range then a breakout and a
    run to its target; the rest wander (deterministic waves) so the other bots have something to look at."""
    n = 26100.0 if t <= T(9, 45) else 26100 + 60 * min(1, (t - T(9, 45)) / 3600)
    px = {NIFTY: n if t >= T(9, 15) else 26000.0, BANK: 60000 * (1 + 0.012 * min(1, max(0, t - T(9, 45)) / 1800)),
          IT: 40000 * (1 - 0.006 * min(1, max(0, t - T(9, 45)) / 1800))}
    if t < T(9, 15):
        a = 1000.0
    elif t < T(9, 17):
        a = 1010 + 5 * (t - T(9, 15)) / 120
    elif t < T(9, 19):
        a = 1015 - 10 * (t - T(9, 17)) / 120
    elif t < T(9, 40):
        a = 1010.0
    else:
        a = min(1070.0, 1016 + 54 * (t - T(9, 40)) / 3600)
    px["NSE:AAA-EQ"] = a
    for i, s in enumerate(["BBB", "CCC", "DDD", "EEE", "FFF", "GGG", "HHH"]):
        base = 500 + 150 * i
        swing = 0.04 if i % 2 else -0.035
        px[f"NSE:{s}-EQ"] = round(base * (1 + swing * math.sin(max(0, t - T(9, 15)) / 2400 + i)), 2)
    return px


def run(e, start, end, every=10):
    open_px = prices(T(9, 15))
    hi, lo = {}, {}
    for t in range(start, end + 1):
        if (t - start) % every == 0:
            for s, p in prices(t).items():
                f = {"ltp": p, "volume_today": 4000 * max(1, t - T(9, 15))}
                if s == NIFTY:
                    f.update(prev_close=26000.0, day_open=26050.0)
                if s.endswith("-EQ") and t >= T(9, 15):
                    hi[s], lo[s] = max(hi.get(s, open_px[s]), p), min(lo.get(s, open_px[s]), p)
                    f.update(day_high=hi[s], day_low=lo[s], day_open=open_px[s])
                e.on_tick(s, t, f)
        e.on_timer(t)


def volume_history(e):
    for s in STOCKS:
        c = []
        for d in range(1, 21):
            day0 = DAY - d * 86400
            c += [[day0 + 9 * 3600 + 15 * 60 + k * 300, 1, 1, 1, 1, 1000] for k in range(75)]
        e.market.load_5m_history(f"NSE:{s}-EQ", c)


def test_all_four_bots_run_a_whole_day_with_the_am_pm_handover():
    s = make_store()
    am = Engine(copy.deepcopy(config.load()), s, DAY_S, "am")
    am.start(T(9, 10))
    volume_history(am)
    assert set(am.bots) == set(SLUGS) and set(am.modes) == {"day_type", "orb"}
    limit = am.cfg["fyers"]["limits"][am.cfg["fyers"]["plan"]]["ws_symbols"]
    assert len(am.subscribed) <= limit and {"NSE:AAA-EQ", "NSE:FFF-EQ", NIFTY} <= am.subscribed
    run(am, T(9, 10), T(12, 20))
    am_open = {(g.bot_id, g.underlying) for g in am.groups.values()}
    am.shutdown()

    pm = Engine(copy.deepcopy(config.load()), s, DAY_S, "pm")
    pm.start(T(12, 15))
    volume_history(pm)
    assert {(g.bot_id, g.underlying) for g in pm.groups.values()} == am_open          # every open trade carried over
    run(pm, T(12, 15), T(15, 20))

    assert pm.groups == {} and s.positions == {}                                      # all squared off by 15:15
    by_bot = {}
    for t in s.trades:
        by_bot.setdefault(t["strategy_id"], []).append(t)
        assert t["exit_price"] and t["entry_price"] and abs(t["net_pnl"] - (t["gross_pnl"] - t["costs"])) <= 0.02
    # ORB bought AAA's breakout and reached its 2R target; Day-Type called the day UP
    orb = by_bot["orb"]
    assert [(t["underlying"], t["exit_reason"]) for t in orb] == [("AAA", "TARGET")]
    assert s.bot_states["day_type"]["day"]["type"] == "UP"
    assert s.bot_states["orb"]["day"]["dropped"]["FFF"] == "opened at or below Resistance"
    # nothing went wrong anywhere: no error events, every bot logged its scans
    assert [x["message"] for x in s.events if x.get("level") == "error"] == []
    for slug in SLUGS:
        assert any(x["kind"] == "scan" and x.get("strategy_id") == slug for x in s.events), slug
    assert {x["strategy_id"] for x in s.events if x["kind"] == "entry"} >= {"orb", "day_type"}
