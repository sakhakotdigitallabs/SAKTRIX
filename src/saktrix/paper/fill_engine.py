from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..decimal_boundary import to_decimal
from .fee_engine import FeeSchedule, calculate_execution_cost
from .order_models import OrderType, PaperOrder


@dataclass(frozen=True)
class FillResult:
    fillable_quantity: Decimal
    average_price: Decimal
    fee: Decimal
    slippage: Decimal
    spread_cost: Decimal


def simulate_fill(
    order: PaperOrder,
    current_price: Decimal,
    bid: Decimal | None,
    ask: Decimal | None,
    available_liquidity: Decimal,
    timestamp_ms: int,
    schedule: FeeSchedule | None = None,
    *,
    partial_fill_fraction: Decimal = Decimal(1),
) -> FillResult | None:
    if (
        not isinstance(timestamp_ms, int)
        or isinstance(timestamp_ms, bool)
        or timestamp_ms < 0
    ):
        raise ValueError("Fill timestamp must be a non-negative integer")
    current_price = to_decimal(
        current_price,
        name="current price",
        allow_zero=False,
    )
    available_liquidity = to_decimal(
        available_liquidity,
        name="available liquidity",
    )
    partial_fill_fraction = to_decimal(
        partial_fill_fraction,
        name="partial fill fraction",
    )
    if partial_fill_fraction > 1:
        raise ValueError("Partial fill fraction must be between zero and one")
    if (bid is None) != (ask is None):
        raise ValueError("Bid and ask must be provided together")
    if bid is not None and ask is not None:
        bid = to_decimal(bid, name="bid", allow_zero=False)
        ask = to_decimal(ask, name="ask", allow_zero=False)
        if ask < bid:
            raise ValueError("Ask must not be below bid")
    if available_liquidity <= 0:
        return None
    if order.order_type == OrderType.POST_ONLY:
        return None
    if order.order_type == OrderType.LIMIT and order.limit_price is not None:
        if order.side == "BUY" and current_price > order.limit_price:
            return None
        if order.side == "SELL" and current_price < order.limit_price:
            return None
    if order.order_type == OrderType.STOP_LOSS and order.stop_price is not None and current_price > order.stop_price:
        return None
    if order.order_type == OrderType.TAKE_PROFIT and order.limit_price is not None and current_price < order.limit_price:
        return None
    quantity = min(order.remaining_quantity, available_liquidity, order.requested_quantity * partial_fill_fraction)
    if quantity <= 0:
        return None
    maker = order.order_type in (OrderType.LIMIT, OrderType.POST_ONLY)
    fill_price = current_price
    if order.side == "BUY" and ask is not None:
        fill_price = max(current_price, ask)
    if order.side == "SELL" and bid is not None:
        fill_price = min(current_price, bid)
    notional = quantity * fill_price
    fee, slippage, spread_cost = calculate_execution_cost(
        notional, schedule or FeeSchedule(), maker=maker, bid=bid, ask=ask,
    )
    return FillResult(quantity, fill_price, fee, slippage, spread_cost)
