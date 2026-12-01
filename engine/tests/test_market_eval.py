"""Bars, indicators, evaluator and contract resolution on hand-built sequences (test fixtures only)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk.contracts import Resolver, pick_expiry  # noqa: E402
from botdesk.evaluator import Evaluator  # noqa: E402
from botdesk.indicators import Indicators, bs_price, implied_vol  # noqa: E402
from botdesk.market import Market, ist_day_start  # noqa: E402

DAY = 1796083200 - 19800          # 2026-12-01 00:00 IST
OPEN = DAY + 9 * 3600 + 15 * 60   # 09:15 IST


def feed(m: Market, sym: str, closes: list[float], vol=100, start=OPEN):
    for i, c in enumerate(closes):
        m.on_tick(sym, start + i * 60 + 1, c, cum_volume=vol * (i + 1))
        m.on_tick(sym, start + i * 60 + 30, c, cum_volume=vol * (i + 1) + vol / 2)
    m.roll(start + len(closes) * 60)


def make(now):
    m = Market("09:15")
    ind = Indicators(m, now=lambda: now[0], sector_of=lambda s: "NSE:NIFTYBANK-INDEX" if "HDFCBANK" in s else None,
                     option_info=lambda s: None, pcr=lambda s: None, spot_of=lambda s: None)
    return m, ind


def test_ist_day_start():
    assert ist_day_start(OPEN) == DAY


def test_15m_bars_align_to_0915_and_only_complete_ones_count():
    now = [OPEN + 31 * 60]
    m, _ = make(now)
    feed(m, "X", [100 + i for i in range(31)])
    b15 = m.bars("X", "15m")
    assert [b.t for b in b15] == [OPEN, OPEN + 900]          # 09:15 and 09:30; 09:45 bucket incomplete
    assert b15[0].o == 100 and b15[0].c == 114 and b15[0].h == 114
    assert m.bars("X", "1m")[-1].c == 130


def test_ret_vwap_orb_day_extremes():
    now = [OPEN + 31 * 60]
    m, ind = make(now)
    feed(m, "X", [100] * 15 + [110] * 16)
    assert ind.call("ret", ["X", "15m"]) == pytest.approx(0.0)    # 110 vs 110 fifteen bars ago
    assert ind.call("ret", ["X", "30m"]) == pytest.approx(10.0)
    assert ind.call("orb_high", ["X", 15]) == 100
    assert ind.call("orb_high", ["X", 45]) is None                 # window not complete -> no value
    assert ind.call("day_high", ["X"]) == 110 and ind.call("day_low", ["X"]) == 100
    assert 100 < ind.call("vwap", ["X"]) < 110


def test_missing_history_is_none_not_a_guess():
    now = [OPEN + 5 * 60]
    m, ind = make(now)
    feed(m, "X", [100, 101, 102, 103, 104])
    assert ind.call("sma", ["X", 20, "1m"]) is None
    assert ind.call("rsi", ["X", 14, "1m"]) is None


def test_b2_condition_and_crosses():
    now = [OPEN + 16 * 60]
    m, ind = make(now)
    feed(m, "NSE:HDFCBANK26DECFUT", [100] * 1 + [100 - 0.1 * i for i in range(1, 16)])   # down 1.5%
    feed(m, "NSE:NIFTYBANK-INDEX", [50000] * 16)                                            # flat
    ev = Evaluator(ind, {"nifty": "NSE:NIFTY50-INDEX"})
    b2 = {"op": "<=", "left": {"op": "-", "left": {"fn": "ret", "args": [{"ref": "sym"}, {"tf": "15m"}]},
                               "right": {"fn": "ret", "args": [{"fn": "sector_index", "args": [{"ref": "sym"}]}, {"tf": "15m"}]}},
          "right": {"num": -0.8, "unit": "pct"}}
    assert ev.cond(b2, {"sym": "NSE:HDFCBANK26DECFUT"}) is True
    missing: list = []
    assert ev.cond(b2, {"sym": "NSE:NOPE"}, missing=missing) is False and missing

    m2, ind2 = make(now)
    feed(m2, "Y", [10] * 14 + [9, 11])
    cross = {"op": "crosses_above", "left": {"fn": "ltp", "args": [{"ref": "sym"}]}, "right": {"num": 10, "unit": "abs"}}
    assert Evaluator(ind2, {}).cond(cross, {"sym": "Y"}) is True


def test_implied_vol_round_trip():
    p = bs_price(26000, 26100, 7 / 365, 0.14, 0.065, "CE")
    assert implied_vol(p, 26000, 26100, 7 / 365, 0.065, "CE") == pytest.approx(0.14, abs=1e-4)


def test_contracts():
    rows = ([{"symbol": f"NSE:NIFTY26D08{k}CE", "underlying": "NIFTY", "exchange": "NSE", "type": "option", "option_right": "CE",
              "expiry": "2026-12-08", "strike": k, "lot_size": 75} for k in (25950, 26000, 26050, 26100)] +
            [{"symbol": "NSE:HDFCBANK26DECFUT", "underlying": "HDFCBANK", "exchange": "NSE", "type": "future",
              "expiry": "2026-12-29", "lot_size": 550},
             {"symbol": "NSE:HDFCBANK-EQ", "underlying": "HDFCBANK", "exchange": "NSE", "type": "equity", "lot_size": 1}])
    r = Resolver(rows, {"NIFTY": "NSE:NIFTY50-INDEX"})
    assert r.future("HDFCBANK", "NSE", "near").symbol == "NSE:HDFCBANK26DECFUT"
    assert r.future("HDFCBANK", "NSE", "next") is None
    leg = {"right": "CE", "action": "sell", "expiry": "current_week", "strike": {"mode": "atm_offset", "value": 1}, "ratio": 1}
    c = r.option_leg("NIFTY", "NSE", leg, spot_ltp=26010)
    assert c.symbol == "NSE:NIFTY26D0826050CE" and c.spot == "NSE:NIFTY50-INDEX" and c.lot_size == 75
    prem = {"NSE:NIFTY26D0825950CE": 160, "NSE:NIFTY26D0826000CE": 120, "NSE:NIFTY26D0826050CE": 90, "NSE:NIFTY26D0826100CE": 65}
    c2 = r.option_leg("NIFTY", "NSE", {**leg, "strike": {"mode": "premium", "value": 100}}, 26010, quote=lambda syms: prem)
    assert c2.strike == 26050
    assert pick_expiry(["2026-12-08", "2026-12-29", "2027-01-27"], "next_month") == "2027-01-27"
