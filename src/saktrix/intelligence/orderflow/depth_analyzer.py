from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


@dataclass(frozen=True)
class DepthSnapshot:
    symbol: str
    update_id: int
    bid_quote_depth: Decimal
    ask_quote_depth: Decimal
    imbalance: Decimal | None
    spread: Decimal | None
    levels: int


def analyze_depth(
    symbol: str,
    bids: Sequence[Sequence[object]],
    asks: Sequence[Sequence[object]],
    update_id: int,
) -> DepthSnapshot:
    if not symbol or update_id < 0:
        raise ValueError("Depth snapshot requires symbol and a non-negative update ID")
    parsed_bids = _levels(bids)
    parsed_asks = _levels(asks)
    if not parsed_bids or not parsed_asks:
        raise ValueError("Depth snapshot requires valid bid and ask levels")
    bid_depth = sum((price * quantity for price, quantity in parsed_bids), Decimal(0))
    ask_depth = sum((price * quantity for price, quantity in parsed_asks), Decimal(0))
    total = bid_depth + ask_depth
    best_bid = max(price for price, _ in parsed_bids)
    best_ask = min(price for price, _ in parsed_asks)
    if best_ask <= best_bid:
        raise ValueError("Depth snapshot has a crossed or locked book")
    return DepthSnapshot(
        symbol=symbol.upper(),
        update_id=update_id,
        bid_quote_depth=bid_depth,
        ask_quote_depth=ask_depth,
        imbalance=(bid_depth - ask_depth) / total if total else None,
        spread=best_ask - best_bid,
        levels=min(len(parsed_bids), len(parsed_asks)),
    )


def _levels(levels: Sequence[Sequence[object]]) -> list[tuple[Decimal, Decimal]]:
    result: list[tuple[Decimal, Decimal]] = []
    for level in levels:
        if len(level) < 2:
            raise ValueError("Malformed Binance depth level")
        try:
            price, quantity = Decimal(str(level[0])), Decimal(str(level[1]))
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError("Malformed Binance depth level")
        if not price.is_finite() or not quantity.is_finite() or price <= 0 or quantity <= 0:
            raise ValueError("Binance depth prices and quantities must be finite and positive")
        result.append((price, quantity))
    return result
