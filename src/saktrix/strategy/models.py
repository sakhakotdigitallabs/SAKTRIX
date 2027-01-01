from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal


@dataclass(frozen=True)
class MarketFeatures:
    timestamp_ms: int
    symbol: str
    price: Decimal
    ema20: Decimal | None = None
    ema50: Decimal | None = None
    ema200: Decimal | None = None
    ema20_slope: Decimal | None = None
    rsi14: Decimal | None = None
    atr14: Decimal | None = None
    atr_pct: Decimal | None = None
    vwap: Decimal | None = None
    relative_volume: Decimal | None = None
    spread_pct: Decimal | None = None


@dataclass(frozen=True)
class ComponentScores:
    trend: int = 0
    momentum: int = 0
    volume: int = 0
    vwap: int = 0
    regime: int = 0
    liquidity: int = 0

    @property
    def total(self) -> int:
        return min(100, max(0, sum((self.trend, self.momentum, self.volume, self.vwap, self.regime, self.liquidity))))


@dataclass(frozen=True)
class StrategyDecision:
    timestamp_ms: int
    symbol: str
    strategy: str
    strategy_version: str
    regime: str
    score: ComponentScores
    accepted: bool
    reasons: tuple[str, ...] = ()
    entry_low: Decimal | None = None
    entry_high: Decimal | None = None
    stop: Decimal | None = None
    target: Decimal | None = None
    reward_to_risk: Decimal | None = None
    confidence_label: str = "Research alignment"
    measurements: Mapping[str, str] = field(default_factory=dict)
