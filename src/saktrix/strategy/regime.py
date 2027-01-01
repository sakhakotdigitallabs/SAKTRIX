from __future__ import annotations

from .configuration import StrategyConfig
from .models import MarketFeatures


def classify_regime(features: MarketFeatures, config: StrategyConfig) -> tuple[str, float, tuple[str, ...]]:
    missing = []
    if features.ema20 is None or features.ema50 is None or features.ema200 is None:
        missing.append("EMA alignment")
    if features.rsi14 is None:
        missing.append("RSI")
    if features.atr_pct is None:
        missing.append("ATR")
    if features.vwap is None:
        missing.append("VWAP")
    if missing:
        return "Insufficient data", 0.0, tuple(f"Missing {item}" for item in missing)
    if features.spread_pct is not None and features.spread_pct > config.maximum_spread_pct:
        return "Low-liquidity market", 0.55, ("Bid/ask spread exceeds the configured hard limit",)
    if features.atr_pct is not None and features.atr_pct > config.high_atr_pct:
        return "High-volatility market", 0.70, ("ATR is above the high-volatility threshold",)
    if features.ema20 is not None and features.ema50 is not None and features.ema200 is not None:
        if features.ema20 > features.ema50 > features.ema200:
            if features.rsi14 is not None and features.rsi14 >= config.strong_bull_rsi:
                return "Strong bullish trend", 0.85, ("EMA 20 > EMA 50 > EMA 200 and RSI is strong",)
            return "Weak bullish trend", 0.65, ("EMA alignment is bullish but momentum is not strong",)
        if features.ema20 < features.ema50:
            return "Bearish trend", 0.65, ("EMA 20 is below EMA 50",)
    return "Sideways market", 0.50, ("EMA alignment and momentum do not establish a trend",)
