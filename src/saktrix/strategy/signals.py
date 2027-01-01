from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType
from uuid import NAMESPACE_URL, uuid5

from ..execution.risk import OrderIntent
from ..paper.order_models import OrderSide
from .models import StrategyDecision


@dataclass(frozen=True)
class MarketSignal:
    asset: str
    timeframe: str
    side: OrderSide
    setup_type: str
    indicators_snapshot: Mapping[str, str]
    bar_close_ts: int
    correlation_id: str

    @classmethod
    def from_decision(
        cls,
        decision: StrategyDecision,
        timeframe: str,
        bar_close_ts: int,
    ) -> MarketSignal:
        if not decision.accepted:
            raise ValueError("A MarketSignal requires an accepted strategy decision")
        if not timeframe or bar_close_ts < 0:
            raise ValueError("MarketSignal requires a timeframe and valid bar close timestamp")
        correlation_id = str(uuid5(
            NAMESPACE_URL,
            f"saktrix:{decision.symbol}:{timeframe}:{decision.strategy}:{bar_close_ts}",
        ))
        snapshot = MappingProxyType(dict(decision.measurements))
        return cls(
            asset=decision.symbol,
            timeframe=timeframe,
            side="BUY",
            setup_type=decision.strategy,
            indicators_snapshot=snapshot,
            bar_close_ts=bar_close_ts,
            correlation_id=correlation_id,
        )

    def to_order_intent(
        self, quantity: Decimal, reference_price: Decimal
    ) -> OrderIntent:
        return OrderIntent(
            client_order_id=self.correlation_id,
            symbol=self.asset,
            side=self.side,
            quantity=quantity,
            reference_price=reference_price,
        )
