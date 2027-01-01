from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..strategy.configuration import StrategyConfig
from ..strategy.risk import assess_risk


@dataclass(frozen=True)
class PaperRiskPolicy:
    maximum_trade_risk_pct: Decimal = Decimal("0.005")
    maximum_daily_drawdown_pct: Decimal = Decimal("0.025")
    maximum_positions: int = 1
    minimum_reserve_pct: Decimal = Decimal("0.40")
    maximum_exposure_pct: Decimal = Decimal("1.00")
    stale_seconds: float = 5.0
    kill_switch_enabled: bool = True


class PaperRiskEngine:
    def __init__(self, policy: PaperRiskPolicy) -> None:
        self.policy = policy
        self.kill_switch_active = False

    def approve(
        self,
        equity: Decimal,
        entry: Decimal,
        stop: Decimal,
        available_usdt: Decimal,
        open_positions: int,
        exposure: Decimal,
        daily_drawdown_pct: Decimal,
        feed_age_seconds: float,
        exchange_valid: bool,
        duplicate_order: bool,
    ) -> tuple[bool, tuple[str, ...], object]:
        reasons: list[str] = []
        if self.kill_switch_active:
            reasons.append("Automatic 24-hour paper-trading kill switch is active")
        if open_positions >= self.policy.maximum_positions:
            reasons.append("Maximum concurrent position count reached")
        if daily_drawdown_pct >= self.policy.maximum_daily_drawdown_pct:
            self.kill_switch_active = True
            reasons.append("Maximum daily drawdown reached; paper-trading kill switch activated")
        if feed_age_seconds > self.policy.stale_seconds:
            reasons.append("Market data is stale")
        if not exchange_valid:
            reasons.append("Exchange filter validation failed")
        if duplicate_order:
            reasons.append("Duplicate order prevented")
        reserve = available_usdt / equity if equity > 0 else Decimal(0)
        if reserve < self.policy.minimum_reserve_pct:
            reasons.append("Minimum USDT reserve cannot be maintained")
        if exposure >= self.policy.maximum_exposure_pct:
            reasons.append("Maximum permitted position exposure reached")
        config = StrategyConfig(
            maximum_trade_risk_pct=self.policy.maximum_trade_risk_pct,
            maximum_daily_drawdown_pct=self.policy.maximum_daily_drawdown_pct,
            maximum_positions=self.policy.maximum_positions,
            minimum_usdt_reserve_pct=self.policy.minimum_reserve_pct,
        )
        assessment = assess_risk(
            equity,
            entry,
            stop,
            config,
            daily_drawdown_pct=daily_drawdown_pct,
            open_positions=open_positions,
        )
        if not assessment.accepted:
            reasons.extend(assessment.reasons)
        return not reasons, tuple(reasons), assessment
