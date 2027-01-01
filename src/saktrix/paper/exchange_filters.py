from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from ..decimal_boundary import quantize_to_step, to_decimal


@dataclass(frozen=True)
class ExchangeFilter:
    symbol: str
    price_tick: Decimal = Decimal("0.01")
    quantity_step: Decimal = Decimal("0.00001")
    minimum_quantity: Decimal = Decimal("0.00001")
    minimum_notional: Decimal = Decimal(5)
    configured: bool = False

    def __post_init__(self) -> None:
        if not self.symbol.strip():
            raise ValueError("Exchange filter requires a symbol")
        for name in ("price_tick", "quantity_step", "minimum_quantity"):
            object.__setattr__(
                self,
                name,
                to_decimal(getattr(self, name), name=name, allow_zero=False),
            )
        object.__setattr__(
            self,
            "minimum_notional",
            to_decimal(self.minimum_notional, name="minimum_notional"),
        )

    def validate(self, quantity: Decimal, price: Decimal) -> tuple[bool, str]:
        try:
            quantity = to_decimal(quantity, name="quantity", allow_zero=False)
            price = to_decimal(price, name="price", allow_zero=False)
        except (TypeError, ValueError) as exc:
            return False, f"Invalid financial input: {exc}"
        if quantity <= 0 or price <= 0:
            return False, "Quantity and price must be positive."
        notional = quantity * price
        if notional < self.minimum_notional:
            return False, f"Rejected: notional {notional:.8f} USDT is below the configured minimum {self.minimum_notional:.8f} USDT."
        if quantity < self.minimum_quantity:
            return False, f"Rejected: quantity {quantity:.8f} is below the configured minimum quantity {self.minimum_quantity:.8f}."
        if quantity % self.quantity_step != 0:
            return False, f"Rejected: quantity is not aligned to the lot-size step {self.quantity_step}."
        if price % self.price_tick != 0:
            return False, f"Rejected: price is not aligned to the price tick {self.price_tick}."
        return True, "Exchange filters pass."

    def round_quantity_down(self, quantity: Decimal) -> Decimal:
        """Floor quantity to whole lots; price inputs are rejected, not rounded."""
        return quantize_to_step(
            quantity,
            self.quantity_step,
            name="quantity",
            rounding=ROUND_DOWN,
        )
