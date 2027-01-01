from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .configuration import StrategyConfig


@dataclass(frozen=True)
class RiskAssessment:
    accepted: bool
    available_capital: Decimal
    position_size: Decimal
    stop_distance: Decimal
    expected_fees: Decimal
    estimated_slippage: Decimal
    maximum_planned_loss: Decimal
    remaining_reserve: Decimal
    reasons: tuple[str, ...]


def assess_risk(
    equity: Decimal,
    entry: Decimal,
    stop: Decimal,
    config: StrategyConfig,
    *,
    daily_drawdown_pct: Decimal = Decimal(0),
    open_positions: int = 0,
) -> RiskAssessment:
    reasons: list[str] = []
    stop_distance = abs(entry - stop)
    if stop_distance <= 0:
        reasons.append("Stop distance cannot be calculated")
        stop_distance = Decimal(0)
    if open_positions >= config.maximum_positions:
        reasons.append("Maximum concurrent position limit reached")
    if daily_drawdown_pct >= config.maximum_daily_drawdown_pct:
        reasons.append("Maximum daily drawdown limit reached")
    maximum_loss_budget = equity * config.maximum_trade_risk_pct
    position_size = maximum_loss_budget / stop_distance if stop_distance > 0 else Decimal(0)
    notional = position_size * entry
    fees = notional * config.fee_rate
    slippage = notional * config.slippage_rate
    remaining = equity - notional - fees - slippage
    reserve_pct = remaining / equity if equity > 0 else Decimal(0)
    if reserve_pct < config.minimum_usdt_reserve_pct:
        reasons.append("Minimum USDT reserve cannot be maintained")
    if notional < config.minimum_notional:
        reasons.append("Exchange minimum-notional filter cannot be satisfied")
    if position_size < config.minimum_quantity:
        reasons.append("Exchange minimum-quantity filter cannot be satisfied")
    maximum_loss = position_size * stop_distance + fees + slippage
    return RiskAssessment(
        accepted=not reasons,
        available_capital=equity,
        position_size=position_size,
        stop_distance=stop_distance,
        expected_fees=fees,
        estimated_slippage=slippage,
        maximum_planned_loss=maximum_loss,
        remaining_reserve=remaining,
        reasons=tuple(reasons),
    )
