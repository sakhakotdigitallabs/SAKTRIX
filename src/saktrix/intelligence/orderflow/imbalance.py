from __future__ import annotations

from decimal import Decimal


def normalized_imbalance(bid_value: Decimal, ask_value: Decimal) -> Decimal | None:
    if (
        not bid_value.is_finite()
        or not ask_value.is_finite()
        or bid_value < 0
        or ask_value < 0
    ):
        raise ValueError("Displayed depth cannot be negative")
    total = bid_value + ask_value
    if total == 0:
        return None
    return (bid_value - ask_value) / total


def spoofing_assessment(*_args: object, **_kwargs: object) -> str:
    return "Unavailable: identifying spoofing requires sequenced order lifecycle evidence and cannot be inferred from a depth snapshot."
