from __future__ import annotations

from decimal import Decimal

from .bracket_orders import ProtectiveBracket
from .portfolio import PaperPortfolio


class PositionManager:
    def __init__(self, portfolio: PaperPortfolio) -> None:
        self.portfolio = portfolio
        self.brackets: dict[str, ProtectiveBracket] = {}

    def create_bracket(
        self,
        symbol: str,
        quantity: Decimal,
        stop: Decimal,
        target: Decimal,
        stop_order_id: str,
        target_order_id: str,
    ) -> ProtectiveBracket:
        position = self.portfolio.positions.get(symbol)
        if position is None or quantity > position.quantity:
            raise ValueError("Protective quantity exceeds the actual filled position")
        if stop >= target:
            raise ValueError("Protective stop must be below target")
        bracket = ProtectiveBracket(
            symbol=symbol,
            quantity=quantity,
            stop_price=stop,
            target_price=target,
            stop_order_id=stop_order_id,
            target_order_id=target_order_id,
            stop_remaining=quantity,
            target_remaining=quantity,
        )
        self.brackets[symbol] = bracket
        position.stop = stop
        position.target = target
        return bracket

    def process_candle(self, symbol: str, low: Decimal, high: Decimal) -> tuple[str | None, Decimal | None]:
        bracket = self.brackets.get(symbol)
        if bracket is None:
            return None, None
        return bracket.process_candle(low, high)
