from __future__ import annotations

from decimal import Decimal

from ..decimal_boundary import to_decimal


def conservative_fill_quantity(
    requested: Decimal,
    available_liquidity: Decimal,
    partial_fill_fraction: Decimal,
) -> Decimal:
    requested = to_decimal(requested, name="requested quantity")
    available_liquidity = to_decimal(
        available_liquidity,
        name="available liquidity",
    )
    fraction = to_decimal(partial_fill_fraction, name="partial fill fraction")
    if fraction > 1:
        raise ValueError("Partial fill fraction must be between zero and one")
    return min(requested * fraction, available_liquidity)
