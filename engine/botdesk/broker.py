"""Paper broker: an approved order fills at the NEXT tick of its symbol after the signal, plus slippage
against us, with the full cost model. Nothing is ever sent to a broker."""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field

from botdesk.costs import charges

_ids = itertools.count(1)


@dataclass
class Order:
    symbol: str
    side: str                 # buy | sell
    qty: int
    segment: str              # equity_intraday | equity_delivery | future | option
    exchange: str
    underlying: str
    signal_ts: int
    tag: dict = field(default_factory=dict)     # strategy_id, group, kind (entry/exit), exit_reason, signal_id
    id: int = field(default_factory=lambda: next(_ids))


@dataclass
class Fill:
    order: Order
    ts: int
    price: float
    costs: dict


class PaperBroker:
    def __init__(self, slippage_bps: dict, cost_cfg: dict):
        self.slip, self.cost_cfg = slippage_bps, cost_cfg
        self.pending: dict[str, list[Order]] = {}

    def submit(self, o: Order) -> None:
        self.pending.setdefault(o.symbol, []).append(o)

    def has_pending(self, symbol: str) -> bool:
        return bool(self.pending.get(symbol))

    def fill_now(self, o: Order, ts: int, price: float) -> Fill:
        """Fill at a given traded price, now (a stop-buy filled by the trade that crossed its trigger)."""
        return Fill(o, ts, round(price, 4), charges(o.segment, o.exchange, o.side, price, o.qty, o.underlying, self.cost_cfg))

    def on_tick(self, symbol: str, ts: int, ltp: float) -> list[Fill]:
        orders = self.pending.get(symbol)
        if not orders:
            return []
        due = [o for o in orders if ts > o.signal_ts]          # strictly after the signal
        if not due:
            return []
        self.pending[symbol] = [o for o in orders if o not in due]
        fills = []
        for o in due:
            kind = "equity" if o.segment.startswith("equity") else o.segment
            bps = o.tag.get("slippage_bps", self.slip[kind]) / 10_000      # a bot may set its own slippage
            px = ltp * (1 + bps) if o.side == "buy" else ltp * (1 - bps)
            fills.append(Fill(o, ts, round(px, 4), charges(o.segment, o.exchange, o.side, px, o.qty, o.underlying, self.cost_cfg)))
        return fills
