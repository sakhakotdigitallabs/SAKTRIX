from __future__ import annotations

from .configuration import StrategyConfig
from .models import ComponentScores, MarketFeatures


def score_feature_set(features: MarketFeatures, config: StrategyConfig, regime: str) -> ComponentScores:
    trend = 0
    if features.ema20 is not None and features.ema50 is not None:
        trend += 12 if features.ema20 >= features.ema50 else 0
    if features.ema50 is not None and features.ema200 is not None:
        trend += 13 if features.ema50 >= features.ema200 else 0
    momentum = 0
    if features.rsi14 is not None:
        momentum = 20 if features.rsi14 >= config.strong_bull_rsi else 12 if features.rsi14 >= config.weak_bull_rsi else 4
    volume = 0
    if features.relative_volume is not None:
        volume = 15 if features.relative_volume >= 1 else 8 if features.relative_volume >= config.low_volume_ratio else 2
    vwap = 0
    if features.vwap is not None and features.price >= features.vwap:
        vwap = 15
    elif features.vwap is not None:
        vwap = 5
    regime_score = 15 if regime in ("Strong bullish trend", "Weak bullish trend") else 8 if regime == "Sideways market" else 0
    liquidity = 0
    if features.spread_pct is not None:
        liquidity = 10 if features.spread_pct <= config.maximum_spread_pct / 2 else 6 if features.spread_pct <= config.maximum_spread_pct else 0
    return ComponentScores(trend, momentum, volume, vwap, regime_score, liquidity)
