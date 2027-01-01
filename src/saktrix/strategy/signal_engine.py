from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

from .configuration import StrategyConfig
from .models import MarketFeatures, StrategyDecision
from .regime import classify_regime
from .risk import RiskAssessment
from .scoring import score_feature_set
from .setups import momentum_continuation, trend_pullback, vwap_reclaim

StrategySetup = Callable[[MarketFeatures, StrategyConfig], tuple[bool, tuple[str, ...], Decimal | None, Decimal | None]]


STRATEGIES: dict[str, StrategySetup] = {
    "Trend Pullback": trend_pullback,
    "Momentum Continuation": momentum_continuation,
    "VWAP Reclaim": vwap_reclaim,
}


def evaluate_signals(
    features: MarketFeatures,
    config: StrategyConfig,
    *,
    spread_pct: Decimal | None,
    feed_age_seconds: float,
    completed_candle: bool,
    risk_assessment: RiskAssessment | None = None,
) -> list[StrategyDecision]:
    config.validate()
    features = MarketFeatures(
        **{**features.__dict__, "spread_pct": spread_pct},
    )
    regime, _confidence, _regime_reasons = classify_regime(features, config)
    scores = score_feature_set(features, config, regime)
    decisions: list[StrategyDecision] = []
    for name, setup in STRATEGIES.items():
        setup_ok, setup_reasons, entry, stop = setup(features, config)
        reasons = list(setup_reasons) if not setup_ok else []
        if not setup_ok and not reasons:
            reasons.append(f"{name} setup conditions are not satisfied")
        if feed_age_seconds > 5:
            reasons.append("Feed data is stale")
        if spread_pct is not None and spread_pct > config.maximum_spread_pct:
            reasons.append("Spread exceeds 0.10 percent")
        if not completed_candle:
            reasons.append("Candle confirmation is incomplete")
        if regime in ("Low-liquidity market", "High-volatility market", "Bearish trend", "Insufficient data"):
            reasons.append(f"Market regime veto: {regime}")
        if stop is not None and features.atr14 is not None:
            distance = abs(features.price - stop)
            if distance <= 0:
                reasons.append("Stop distance cannot be calculated")
        if scores.total < config.minimum_entry_score:
            reasons.append(f"Research score {scores.total} is below the configured entry threshold")
        if risk_assessment is not None and not risk_assessment.accepted:
            reasons.extend(risk_assessment.reasons)
        accepted = setup_ok and not reasons
        target = None
        reward_to_risk = None
        if accepted and stop is not None:
            distance = abs(features.price - stop)
            target = features.price + distance * config.take_profit_multiple
            reward_to_risk = config.take_profit_multiple
        decisions.append(StrategyDecision(
            timestamp_ms=features.timestamp_ms,
            symbol=features.symbol,
            strategy=name,
            strategy_version=config.version,
            regime=regime,
            score=scores,
            accepted=accepted,
            reasons=tuple(reasons),
            entry_low=entry,
            entry_high=features.price,
            stop=stop,
            target=target,
            reward_to_risk=reward_to_risk,
            measurements={
                "ema20": str(features.ema20) if features.ema20 is not None else "missing",
                "ema50": str(features.ema50) if features.ema50 is not None else "missing",
                "ema200": str(features.ema200) if features.ema200 is not None else "missing",
                "rsi14": str(features.rsi14) if features.rsi14 is not None else "missing",
                "atr14": str(features.atr14) if features.atr14 is not None else "missing",
                "spread_pct": str(spread_pct) if spread_pct is not None else "missing",
            },
        ))
    return decisions
