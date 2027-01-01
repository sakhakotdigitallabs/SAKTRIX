from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class StrategyConfig:
    version: str = "7.0"
    strong_bull_rsi: Decimal = Decimal(60)
    weak_bull_rsi: Decimal = Decimal(52)
    bearish_rsi: Decimal = Decimal(45)
    high_atr_pct: Decimal = Decimal(3)
    low_volume_ratio: Decimal = Decimal("0.8")
    maximum_spread_pct: Decimal = Decimal("0.10")
    minimum_entry_score: int = 60
    take_profit_multiple: Decimal = Decimal(2)
    atr_stop_multiple: Decimal = Decimal("1.5")
    structural_buffer: Decimal = Decimal("0.001")
    maximum_trade_risk_pct: Decimal = Decimal("0.005")
    maximum_daily_drawdown_pct: Decimal = Decimal("0.025")
    maximum_positions: int = 1
    minimum_usdt_reserve_pct: Decimal = Decimal("0.40")
    minimum_notional: Decimal = Decimal(5)
    minimum_quantity: Decimal = Decimal("0.00001")
    fee_rate: Decimal = Decimal("0.001")
    slippage_rate: Decimal = Decimal("0.0005")

    def validate(self) -> None:
        if not 0 <= self.minimum_entry_score <= 100:
            raise ValueError("minimum_entry_score must be between 0 and 100")
        if self.maximum_spread_pct <= 0:
            raise ValueError("maximum_spread_pct must be positive")
        if self.maximum_trade_risk_pct <= 0 or self.maximum_daily_drawdown_pct <= 0:
            raise ValueError("Risk percentages must be positive")
        if self.take_profit_multiple <= 0 or self.atr_stop_multiple <= 0:
            raise ValueError("Stop and target multiples must be positive")
