import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk import config, rules  # noqa: E402

LIMITS = {"max_open_lots": 2, "per_symbol_per_day": 1, "cooldown_after_stop_min": 15, "max_trades_day": 10,
          "daily_loss_inr": 25000, "consecutive_losses": 4, "consecutive_loss_pause_min": 60}


def b2():
    return {
        "schema_version": 1, "name": "Laggard Snapback",
        "instrument": {"type": "future", "exchange": "NSE", "underlyings": ["HDFCBANK"], "future_expiry": "near"},
        "side": "long", "regimes": ["neutral"],
        "entry": {"evaluate": "on_bar_close", "timeframe": "1m",
                  "condition": {"op": "<=", "left": {"op": "-",
                                "left": {"fn": "ret", "args": [{"ref": "sym"}, {"tf": "15m"}]},
                                "right": {"fn": "ret", "args": [{"fn": "sector_index", "args": [{"ref": "sym"}]}, {"tf": "15m"}]}},
                                "right": {"num": -0.8, "unit": "pct"}}},
        "exit": {"target_pct": 0.6, "stop_pct": 0.4, "time_stop_min": 20, "square_off": "15:15"},
        "size": {"lots": 1, "max_risk_inr": 10000, "capital_inr": 500000}, "limits": dict(LIMITS),
        "window": {"entries": ["09:30", "14:45"]},
    }


def test_b2_valid():
    assert rules.schema_errors(b2()) == []


def test_option_needs_legs():
    r = b2()
    r["instrument"] = {"type": "option", "exchange": "NSE", "underlyings": ["NIFTY"]}
    assert any("legs" in e for e in rules.schema_errors(r))


def test_bad_time_rejected():
    r = b2()
    r["window"]["entries"] = ["9:30", "14:45"]
    assert rules.schema_errors(r)


def test_indicator_registry_shared():
    ind = rules.indicators()
    assert {"ret", "vwap", "sector_index", "iv", "orb_high"} <= set(ind)
    assert all(set(v) >= {"args", "returns", "desc"} for v in ind.values())


def test_config_reports_open_set_items():
    assert config.missing_required() == []                   # all [set] values filled
    assert config.fyers_limits()["ws_symbols"] == 100
