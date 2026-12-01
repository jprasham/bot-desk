"""Parsers for the morning reference files (fixtures shaped like Fyers / NSE / niftyindices files)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk import config  # noqa: E402
from botdesk.feed import map_fields  # noqa: E402
from botdesk.reference import parse_ban_csv, parse_constituents, parse_master  # noqa: E402

EXP = 1798529400   # 2026-12-29 15:30 IST


def test_parse_fo_master_types_expiry_strike_lot():
    data = {"NSE:HDFCBANK26DECFUT": {"underSym": "HDFCBANK", "expiryDate": str(EXP), "minLotSize": 550, "tickSize": 0.1},
            "NSE:NIFTY26D0826000CE": {"underSym": "NIFTY", "expiryDate": str(EXP - 21 * 86400), "strikePrice": 26000, "minLotSize": 75},
            "NSE:NIFTY50-INDEX": {"underSym": "NIFTY"}}
    rows, used = parse_master("NSE_FO_sym_master.json", data, config.load(), "2026-12-01")
    by = {r["symbol"]: r for r in rows}
    assert by["NSE:HDFCBANK26DECFUT"]["type"] == "future" and by["NSE:HDFCBANK26DECFUT"]["expiry"] == "2026-12-29"
    assert by["NSE:NIFTY26D0826000CE"]["option_right"] == "CE" and by["NSE:NIFTY26D0826000CE"]["strike"] == 26000
    assert by["NSE:NIFTY26D0826000CE"]["lot_size"] == 75 and "NSE:NIFTY50-INDEX" not in by
    assert used == {"underlying": "underSym", "expiry": "expiryDate", "lot_size": "minLotSize", "strike": "strikePrice"}


def test_parse_cm_master_keeps_configured_series_only():
    data = {"NSE:RELIANCE-EQ": {}, "NSE:SOMEBOND-N1": {}, "NSE:SMALL-BE": {}}
    rows, _ = parse_master("NSE_CM_sym_master.json", data, config.load(), "2026-12-01")
    assert sorted(r["symbol"] for r in rows) == ["NSE:RELIANCE-EQ", "NSE:SMALL-BE"]
    assert rows[0]["underlying"] in ("RELIANCE", "SMALL")


def test_ban_list_and_constituents():
    assert parse_ban_csv("Securities in Ban For Trade Date 02-DEC-2026:\n1,IDEA\n2,RBLBANK\n") == {"IDEA", "RBLBANK"}
    assert parse_ban_csv("Securities in Ban For Trade Date 02-DEC-2026: NIL\n") == set()
    txt = "Company Name,Industry,Symbol,Series,ISIN Code\nHDFC Bank Ltd.,Financial Services,HDFCBANK,EQ,INE040A01034\n"
    assert parse_constituents(txt) == ["HDFCBANK"]


def test_feed_field_mapping_uses_first_present_candidate():
    m = map_fields({"ltp": 101.5, "vol_traded_today": 1000, "avg_trade_price": 100.9, "exch_feed_time": 1796097000},
                   config.load()["feed_fields"])
    assert m == {"ltp": 101.5, "volume_today": 1000, "vwap": 100.9, "ts": 1796097000}
