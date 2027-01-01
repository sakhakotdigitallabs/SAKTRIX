from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..decimal_boundary import to_decimal
from ..paper.order_models import OrderSide

_BPS = Decimal(10_000)


@dataclass(frozen=True)
class SlippageAttribution:
    approval_to_submission_bps: Decimal
    submission_to_fill_bps: Decimal
    approval_to_fill_bps: Decimal
    quoted_spread_bps: Decimal | None
    available_depth_usdt: Decimal | None
    fill_notional_usdt: Decimal

    def to_record(self) -> dict[str, str | None]:
        return {
            "approval_to_submission_bps": str(self.approval_to_submission_bps),
            "submission_to_fill_bps": str(self.submission_to_fill_bps),
            "approval_to_fill_bps": str(self.approval_to_fill_bps),
            "quoted_spread_bps": (
                str(self.quoted_spread_bps)
                if self.quoted_spread_bps is not None
                else None
            ),
            "available_depth_usdt": (
                str(self.available_depth_usdt)
                if self.available_depth_usdt is not None
                else None
            ),
            "fill_notional_usdt": str(self.fill_notional_usdt),
        }


def attribute_slippage(
    *,
    side: OrderSide,
    approved_price: Decimal,
    submission_price: Decimal,
    fill_price: Decimal,
    quantity: Decimal,
    bid: Decimal | None,
    ask: Decimal | None,
    available_liquidity: Decimal | None,
) -> SlippageAttribution:
    if side not in ("BUY", "SELL"):
        raise ValueError("Slippage side must be BUY or SELL")
    approved = to_decimal(approved_price, name="approved price", allow_zero=False)
    submitted = to_decimal(
        submission_price,
        name="submission price",
        allow_zero=False,
    )
    filled = to_decimal(fill_price, name="fill price", allow_zero=False)
    fill_quantity = to_decimal(quantity, name="fill quantity", allow_zero=False)
    if (bid is None) != (ask is None):
        raise ValueError("Bid and ask must be provided together")
    quoted_spread = None
    if bid is not None and ask is not None:
        bid_value = to_decimal(bid, name="bid", allow_zero=False)
        ask_value = to_decimal(ask, name="ask", allow_zero=False)
        if ask_value < bid_value:
            raise ValueError("Ask must not be below bid")
        mid = (bid_value + ask_value) / 2
        quoted_spread = (ask_value - bid_value) / mid * _BPS
    depth_usdt = None
    if available_liquidity is not None:
        depth_quantity = to_decimal(
            available_liquidity,
            name="available liquidity",
            allow_zero=False,
        )
        depth_usdt = depth_quantity * (
            (bid + ask) / 2 if bid is not None and ask is not None else submitted
        )
    direction = Decimal(1) if side == "BUY" else Decimal(-1)

    def adverse_bps(reference: Decimal, observed: Decimal) -> Decimal:
        return direction * (observed - reference) / reference * _BPS

    return SlippageAttribution(
        approval_to_submission_bps=adverse_bps(approved, submitted),
        submission_to_fill_bps=adverse_bps(submitted, filled),
        approval_to_fill_bps=adverse_bps(approved, filled),
        quoted_spread_bps=quoted_spread,
        available_depth_usdt=depth_usdt,
        fill_notional_usdt=fill_quantity * filled,
    )
