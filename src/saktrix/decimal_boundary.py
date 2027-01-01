from __future__ import annotations

from decimal import (
    ROUND_05UP,
    ROUND_DOWN,
    ROUND_FLOOR,
    ROUND_HALF_DOWN,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    ROUND_UP,
    Decimal,
    InvalidOperation,
)

FinancialInput = Decimal | int | float | str
RoundingMode = str
_ROUNDING_MODES = frozenset({
    ROUND_05UP,
    ROUND_DOWN,
    ROUND_FLOOR,
    ROUND_HALF_DOWN,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    ROUND_UP,
})


def to_decimal(
    value: object,
    *,
    name: str,
    allow_zero: bool = True,
    allow_negative: bool = False,
) -> Decimal:
    """Convert financial input through one finite, non-negative boundary.

    Legacy floats are interpreted through their shortest decimal string form,
    not by importing the float's binary expansion into Decimal.
    """
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, float, str)):
        raise TypeError(f"{name} must be a Decimal-compatible numeric value")
    try:
        converted = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{name} must be a valid decimal number") from exc
    if not converted.is_finite():
        raise ValueError(f"{name} must be finite")
    if (converted < 0 and not allow_negative) or (not allow_zero and converted == 0):
        requirement = (
            "positive" if not allow_zero
            else "finite" if allow_negative
            else "non-negative"
        )
        raise ValueError(f"{name} must be {requirement}")
    return converted


def require_step_aligned(
    value: FinancialInput,
    step: FinancialInput,
    *,
    name: str,
) -> Decimal:
    """Validate an exact tick/lot multiple without rounding."""
    amount = to_decimal(value, name=name, allow_zero=False)
    increment = to_decimal(step, name=f"{name} step", allow_zero=False)
    if amount % increment != 0:
        raise ValueError(f"{name} is not aligned to step {increment}")
    return amount


def quantize_to_step(
    value: FinancialInput,
    step: FinancialInput,
    *,
    name: str,
    rounding: RoundingMode,
) -> Decimal:
    """Quantize to an explicit step and rounding policy.

    Callers must name the rounding mode; for non-negative quantity lot sizes,
    ROUND_DOWN floors toward zero. This function never rounds implicitly.
    """
    if rounding not in _ROUNDING_MODES:
        raise ValueError("Unsupported Decimal rounding mode")
    amount = to_decimal(value, name=name)
    increment = to_decimal(step, name=f"{name} step", allow_zero=False)
    steps = (amount / increment).to_integral_value(rounding=rounding)
    return steps * increment
