from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class ProtectiveBracket:
    symbol: str
    quantity: Decimal
    stop_price: Decimal
    target_price: Decimal
    stop_order_id: str
    target_order_id: str
    stop_remaining: Decimal
    target_remaining: Decimal
    stop_triggered: bool = False
    target_triggered: bool = False
    cancelled: bool = False

    def remaining_protected_quantity(self) -> Decimal:
        return self.stop_remaining + self.target_remaining

    def process_candle(self, low: Decimal, high: Decimal) -> tuple[str | None, Decimal | None]:
        if self.cancelled or (self.stop_triggered and self.target_triggered):
            return None, None
        stop_touch = low <= self.stop_price
        target_touch = high >= self.target_price
        if stop_touch and target_touch:
            return "STOP", self.stop_price
        if stop_touch:
            return "STOP", self.stop_price
        if target_touch:
            return "TARGET", self.target_price
        return None, None

    def prevent_overlap(self, quantity: Decimal) -> tuple[bool, str]:
        if quantity <= 0:
            return False, "Protection quantity must be positive."
        if quantity > self.quantity:
            return False, "Protection quantity exceeds the actual filled position."
        if self.stop_triggered or self.target_triggered:
            return False, "One protective exit path has already been triggered."
        return True, "Protection quantity is valid."
