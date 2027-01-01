from __future__ import annotations

from decimal import Decimal

from .configuration import StrategyConfig
from .models import MarketFeatures


def trend_pullback(features: MarketFeatures, config: StrategyConfig) -> tuple[bool, tuple[str, ...], Decimal | None, Decimal | None]:
    reasons: list[str] = []
    if features.ema20 is None or features.ema50 is None:
        return False, ("Missing EMA 20 or EMA 50 data",), None, None
    if features.price > features.ema20 * Decimal("1.005"):
        reasons.append("Price has not returned toward EMA 20")
    if features.rsi14 is None or features.rsi14 < config.weak_bull_rsi:
        reasons.append("Momentum recovery is not confirmed")
    if features.relative_volume is not None and features.relative_volume < config.low_volume_ratio:
        reasons.append("Volume confirmation is weak")
    if features.ema20 < features.ema50:
        reasons.append("EMA 20 and EMA 50 alignment contradicts a bullish pullback")
    if reasons:
        return False, tuple(reasons), None, None
    stop = features.price - (features.atr14 or Decimal(0))
    entry_low = min(features.price, features.ema20)
    return stop > 0, ("Trend pullback conditions are present",), entry_low, stop


def momentum_continuation(features: MarketFeatures, config: StrategyConfig) -> tuple[bool, tuple[str, ...], Decimal | None, Decimal | None]:
    if features.ema20 is None or features.ema50 is None:
        return False, ("Missing EMA alignment",), None, None
    if features.ema20 <= features.ema50:
        return False, ("EMA alignment is not bullish",), None, None
    if features.rsi14 is None or features.rsi14 < config.weak_bull_rsi:
        return False, ("RSI momentum is not confirmed",), None, None
    if features.relative_volume is not None and features.relative_volume < Decimal(1):
        return False, ("Volume has not expanded",), None, None
    stop = features.price - ((features.atr14 or Decimal(0)) * config.atr_stop_multiple)
    return stop > 0, ("Momentum continuation conditions are present",), features.price, stop


def vwap_reclaim(features: MarketFeatures, config: StrategyConfig) -> tuple[bool, tuple[str, ...], Decimal | None, Decimal | None]:
    if features.vwap is None:
        return False, ("VWAP data is missing",), None, None
    if features.price <= features.vwap:
        return False, ("Price has not reclaimed VWAP",), None, None
    if features.rsi14 is None or features.rsi14 < config.weak_bull_rsi:
        return False, ("Momentum does not confirm the VWAP reclaim",), None, None
    if features.relative_volume is not None and features.relative_volume < config.low_volume_ratio:
        return False, ("Volume does not confirm the VWAP reclaim",), None, None
    stop = features.vwap - ((features.atr14 or Decimal(0)) * config.atr_stop_multiple)
    return stop > 0, ("VWAP reclaim conditions are present",), features.price, stop
