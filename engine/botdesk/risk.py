"""Risk gate — spec order: PM stand-down, regime, direction, bot limits, desk limits, order sanity.
(Step 7, the paper broker, happens only after a yes.) First 'no' wins and is logged with its reason."""
from __future__ import annotations

from dataclasses import dataclass, field


def desk_loss_cap(desk_limits: dict, bot_limits: list[float]) -> float | None:
    """Desk daily loss cap: the sum of the daily loss limits of the bots that are on, or a fixed ₹ amount."""
    if desk_limits.get("daily_loss_cap") == "sum_of_bot_limits":
        total = sum(x for x in bot_limits if x)
        return total or None
    return desk_limits.get("daily_loss_cap_inr")


@dataclass
class Decision:
    ok: bool
    check: str | None = None
    reason: str | None = None


@dataclass
class EntryRequest:
    strategy_id: str
    side: str                 # long | short (the bot's view)
    underlying: str
    symbols: list[str]        # contract(s) to trade
    lots: int                 # lots (F&O) or qty (equity)
    lot_size: int
    price: float              # reference price per unit for risk sizing (premium for options)
    stop_pct: float | None
    stop_inr: float | None
    notional: float           # exposure added (underlying notional)
    margin: float             # margin estimate added
    sector: str | None
    is_stock_fno: bool
    instrument_type: str = "future"
    capital: float = 0.0          # this bot's capital (set by its author)


@dataclass
class BotState:
    status: str = "scanning"
    status_reason: str | None = None
    trades_today: int = 0
    loss_today_inr: float = 0.0          # negative P&L today as a positive number (realized + open)
    consecutive_losses: int = 0
    paused_until: int | None = None      # epoch
    paused_for_day: bool = False
    entries_by_symbol: dict = field(default_factory=dict)
    last_stop_at: dict = field(default_factory=dict)   # underlying -> epoch
    day: dict = field(default_factory=dict)            # strategy-mode state for the day (Day-Type: type, 9:45 prices, blocks)
    day: dict = field(default_factory=dict)            # strategy-mode state for the day (Day-Type: type, 9:45 prices, blocks)


@dataclass
class DeskView:
    controls: dict
    halted_reason: str | None
    capital: float
    margin_used: float
    gross: float
    net: float
    sector_gross: dict
    lots_by_underlying: dict              # across all bots
    open_lots_by_bot: dict
    feed_ok: bool
    ban_list: set | None                  # None = not loaded
    ban_required: bool
    circuit: dict = field(default_factory=dict)     # symbol -> (lower, upper)
    freeze_qty: dict = field(default_factory=dict)  # symbol -> max qty per order
    last_price: dict = field(default_factory=dict)
    margin_by_bot: dict = field(default_factory=dict)
    open_groups_by_bot: dict = field(default_factory=dict)  # bot -> open trades (incl. entries not yet filled)
    results_today: set | None = None                         # stocks with results today; None = calendar not loaded


def check_entry(req: EntryRequest, rule: dict, bot: BotState, desk: DeskView, desk_cfg: dict, now: int) -> Decision:
    c, lim = desk.controls, rule["limits"]

    # 1 PM stand-down / desk halted by the drawdown ladder
    if not c.get("trade_today", True):
        return Decision(False, "pm_stand_down", "all trading is suspended on the desk")
    if desk.halted_reason:
        return Decision(False, "pm_stand_down", f"desk halted: {desk.halted_reason}")
    # 2 regime roster
    if c.get("regime") not in rule["regimes"]:
        return Decision(False, "regime", f"bot not on the {c.get('regime')} roster")
    sides = desk_cfg["regimes"].get(c.get("regime"), {}).get("sides")
    if sides and req.side not in sides:
        return Decision(False, "regime", f"{req.side} entries are off in a {c.get('regime')} regime")
    # 3 direction
    d = c.get("direction", "both")
    if d != "both" and d != req.side:
        return Decision(False, "direction", f"PM set {d}-only")

    # 4 bot limits
    if bot.paused_for_day:
        return Decision(False, "bot_limits", bot.status_reason or "bot paused for the day")
    if bot.paused_until and now < bot.paused_until:
        return Decision(False, "bot_limits", bot.status_reason or "bot paused")
    if bot.loss_today_inr >= lim["daily_loss_inr"]:
        return Decision(False, "bot_limits", "bot daily loss limit hit")
    # limits left out of the rule are not applied
    if lim.get("max_trades_day") and bot.trades_today >= lim["max_trades_day"]:
        return Decision(False, "bot_limits", "max trades for the day")
    if lim.get("max_open_positions") and desk.open_groups_by_bot.get(req.strategy_id, 0) >= lim["max_open_positions"]:
        return Decision(False, "bot_limits", f"{lim['max_open_positions']} positions already open")
    if req.instrument_type != "equity" and lim.get("max_open_lots") and \
            desk.open_lots_by_bot.get(req.strategy_id, 0) + req.lots > lim["max_open_lots"]:
        return Decision(False, "bot_limits", "bot max open lots")
    if lim.get("per_symbol_per_day") and bot.entries_by_symbol.get(req.underlying, 0) >= lim["per_symbol_per_day"]:
        return Decision(False, "bot_limits", f"already traded {req.underlying} today")
    last_stop = bot.last_stop_at.get(req.underlying)
    if last_stop and lim.get("cooldown_after_stop_min") and now - last_stop < lim["cooldown_after_stop_min"] * 60:
        return Decision(False, "bot_limits", "cooling down after a stop")
    if lim.get("skip_results_day"):
        if desk.results_today is None:
            return Decision(False, "bot_limits", "today's results calendar isn't loaded")
        if req.underlying in desk.results_today:
            return Decision(False, "bot_limits", f"{req.underlying} has results today")
    units = req.lots * req.lot_size
    risk = req.stop_inr if req.stop_inr else (req.price * req.stop_pct / 100 * units if req.stop_pct else None)
    if risk is not None and risk > rule["size"]["max_risk_inr"]:
        return Decision(False, "bot_limits", f"stop x size ≈ ₹{risk:,.0f} > max risk ₹{rule['size']['max_risk_inr']:,.0f}")

    # 5 desk limits — margin against the bot's own capital, then against the desk total
    dl = desk_cfg["desk_limits"]
    pct = dl["margin_used_max_pct_of_capital"]
    if not req.capital:
        return Decision(False, "desk_limits", "strategy has no capital set")
    if desk.margin_by_bot.get(req.strategy_id, 0) + req.margin > req.capital * pct / 100:
        return Decision(False, "desk_limits", f"margin above {pct}% of this bot's capital ₹{req.capital:,.0f}")
    if desk.margin_used + req.margin > desk.capital * pct / 100:
        return Decision(False, "desk_limits", "desk margin cap")
    if req.instrument_type != "equity" and desk.lots_by_underlying.get(req.underlying, 0) + req.lots > dl["max_lots_per_symbol_all_bots"]:
        return Decision(False, "desk_limits", f"{req.underlying}: lots cap across bots")
    if req.sector and dl.get("sector_max_pct_of_gross"):
        gross_after = desk.gross + req.notional
        sec_after = desk.sector_gross.get(req.sector, 0) + req.notional
        # the cap only bites once the desk has more than one position — a single trade is always 100%
        if desk.gross > 0 and sec_after > gross_after * dl["sector_max_pct_of_gross"] / 100:
            return Decision(False, "desk_limits", f"sector {req.sector} above {dl['sector_max_pct_of_gross']}% of gross")

    # 6 order sanity
    if req.is_stock_fno:
        if desk.ban_list is None and desk.ban_required:
            return Decision(False, "order_sanity", "today's F&O ban list isn't loaded")
        if desk.ban_list and req.underlying in desk.ban_list:
            return Decision(False, "order_sanity", f"{req.underlying} is in the F&O ban list")
    if not desk.feed_ok:
        return Decision(False, "order_sanity", "feed stale")
    for s in req.symbols:
        lo_hi = desk.circuit.get(s)
        px = desk.last_price.get(s)
        if lo_hi and px is not None and not (lo_hi[0] < px < lo_hi[1]):
            return Decision(False, "order_sanity", f"{s} at its price band")
        fq = desk.freeze_qty.get(s)
        if fq and units > fq:
            return Decision(False, "order_sanity", f"{s}: qty {units} above freeze qty {fq}")
    return Decision(True)
