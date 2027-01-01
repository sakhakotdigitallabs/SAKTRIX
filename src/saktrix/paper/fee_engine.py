from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..decimal_boundary import to_decimal


@dataclass(frozen=True)
class FeeSchedule:
    maker_fee: Decimal = Decimal("0.001")
    taker_fee: Decimal = Decimal("0.001")
    slippage_rate: Decimal = Decimal("0.0005")

    def __post_init__(self) -> None:
        for name in ("maker_fee", "taker_fee", "slippage_rate"):
            object.__setattr__(
                self,
                name,
                to_decimal(getattr(self, name), name=name),
            )


def calculate_execution_cost(
    notional: Decimal,
    schedule: FeeSchedule,
    *,
    maker: bool,
    slippage_rate: Decimal | None = None,
    bid: Decimal | None = None,
    ask: Decimal | None = None,
) -> tuple[Decimal, Decimal, Decimal]:
    notional = to_decimal(notional, name="notional")
    fee_rate = schedule.maker_fee if maker else schedule.taker_fee
    fee = notional * fee_rate
    actual_slippage = to_decimal(
        slippage_rate if slippage_rate is not None else schedule.slippage_rate,
        name="slippage_rate",
    )
    slippage = notional * actual_slippage
    spread_cost = Decimal(0)
    if (bid is None) != (ask is None):
        raise ValueError("Bid and ask must be provided together")
    if bid is not None and ask is not None:
        bid = to_decimal(bid, name="bid", allow_zero=False)
        ask = to_decimal(ask, name="ask", allow_zero=False)
        if ask < bid:
            raise ValueError("Ask must not be below bid")
        spread = ask - bid
        spread_cost = (spread / (bid + ask)) * notional
    return fee, slippage, spread_cost
