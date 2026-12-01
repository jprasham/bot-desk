"""Charges per fill, from config `costs` (Fyers charge list + statutory rates)."""
from __future__ import annotations

from botdesk import config

SEGMENTS = ("equity_intraday", "equity_delivery", "future", "option")
BSE_INDEX_OPTIONS = ("SENSEX50", "SENSEX", "BANKEX")   # longest first


def kind(segment: str) -> str:
    return "equity" if segment.startswith("equity") else segment


def charges(segment: str, exchange: str, side: str, price: float, qty: int,
            underlying: str | None = None, cfg: dict | None = None) -> dict:
    """side = 'buy' | 'sell'. For options, price is the premium. Returns each charge and the total (₹)."""
    if segment not in SEGMENTS:
        raise ValueError(f"unknown segment {segment}")
    c = (cfg or config.load())["costs"]
    k = kind(segment)
    turnover = price * qty

    b = c["brokerage"][segment]
    brokerage = b["flat"] if b.get("pct") is None else min(b["flat"], turnover * b["pct"] / 100)

    s = c["stt_pct"][segment]
    stt = turnover * s["pct"] / 100 if s["side"] in ("both", side) else 0.0

    ex_rate = c["exchange_pct"][exchange][k]
    if isinstance(ex_rate, dict):                     # BSE options: by underlying
        key = next((n for n in BSE_INDEX_OPTIONS if (underlying or "").upper() == n), "stock")
        ex_rate = ex_rate[key]
    exchange_chg = turnover * ex_rate / 100
    clearing = turnover * c["clearing_pct"][k] / 100
    sebi = turnover * c["sebi_per_crore"] / 1e7
    ipft = turnover * c["ipft_per_crore"][k] / 1e7 if exchange == "NSE" else 0.0
    stamp = turnover * c["stamp_pct_buy"][segment] / 100 if side == "buy" else 0.0
    gst = (brokerage + exchange_chg + clearing + sebi + ipft) * c["gst_pct"] / 100

    out = {"brokerage": brokerage, "stt": stt, "exchange": exchange_chg, "clearing": clearing,
           "sebi": sebi, "ipft": ipft, "stamp": stamp, "gst": gst}
    out = {k2: round(v, 4) for k2, v in out.items()}
    out["total"] = round(sum(out.values()), 4)
    return out
