import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk.costs import charges  # noqa: E402


def test_nifty_option_sell_matches_hand_calc():
    # 75 x ₹100 premium = ₹7,500 turnover, sell side, NSE
    c = charges("option", "NSE", "sell", 100, 75)
    assert c["brokerage"] == 20
    assert c["stt"] == pytest.approx(11.25)                 # 0.15% of premium (Budget 2026)
    assert c["exchange"] == pytest.approx(2.6647, abs=1e-3)  # 0.0355299%
    assert c["clearing"] == pytest.approx(0.675)
    assert c["stamp"] == 0                                   # sell side
    gst = 0.18 * (20 + 2.6647 + 0.675 + 0.0075 + 0.0375)
    assert c["gst"] == pytest.approx(gst, abs=1e-3)
    assert c["total"] == pytest.approx(20 + 11.25 + 2.6647 + 0.675 + 0.0075 + 0.0375 + gst, abs=1e-2)


def test_future_buy_pays_stamp_not_stt_and_brokerage_capped():
    c = charges("future", "NSE", "buy", 1700, 550)           # ₹9.35L notional
    assert c["stt"] == 0 and c["stamp"] == pytest.approx(935000 * 0.002 / 100)
    assert c["brokerage"] == 20                               # 0.03% = 280 > 20 -> 20
    s = charges("future", "NSE", "sell", 1700, 550)
    assert s["stt"] == pytest.approx(935000 * 0.05 / 100)     # 0.05% sell side


def test_small_intraday_equity_brokerage_is_pct():
    c = charges("equity_intraday", "NSE", "sell", 100, 10)   # ₹1,000 -> 0.03% = 0.30 < 20
    assert c["brokerage"] == pytest.approx(0.3)
    assert c["stt"] == pytest.approx(0.25)


def test_bse_sensex_option_rate():
    c = charges("option", "BSE", "buy", 200, 20, underlying="SENSEX")
    assert c["exchange"] == pytest.approx(4000 * 0.0325 / 100)
    assert c["ipft"] == 0
