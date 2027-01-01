from __future__ import annotations

from decimal import Decimal
from itertools import pairwise

from saktrix.market_data import Candle


def decimal(value: float) -> Decimal:
    return Decimal(str(value))


def ema_from_candles(candles: list[Candle], period: int) -> Decimal | None:
    if period <= 0 or len(candles) < period:
        return None
    result = decimal(candles[0].close)
    multiplier = Decimal(2) / Decimal(period + 1)
    for candle in candles[1:]:
        close = decimal(candle.close)
        result = close * multiplier + result * (Decimal(1) - multiplier)
    return result


def rsi_from_candles(candles: list[Candle], period: int = 14) -> Decimal | None:
    if len(candles) < period + 1:
        return None
    gains: list[Decimal] = []
    losses: list[Decimal] = []
    for previous, current in pairwise(candles):
        change = decimal(current.close) - decimal(previous.close)
        gains.append(max(change, Decimal(0)))
        losses.append(max(-change, Decimal(0)))
    avg_gain = sum(gains[-period:], Decimal(0)) / Decimal(period)
    avg_loss = sum(losses[-period:], Decimal(0)) / Decimal(period)
    if avg_loss == 0:
        return Decimal(100) if avg_gain > 0 else Decimal(50)
    relative = avg_gain / avg_loss
    return Decimal(100) - (Decimal(100) / (Decimal(1) + relative))


def atr_from_candles(candles: list[Candle], period: int = 14) -> Decimal | None:
    if len(candles) < period:
        return None
    ranges: list[Decimal] = []
    for index, candle in enumerate(candles):
        high = decimal(candle.high)
        low = decimal(candle.low)
        previous_close = decimal(candles[index - 1].close) if index else decimal(candle.close)
        ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    return sum(ranges[-period:], Decimal(0)) / Decimal(period)


def vwap_from_candles(candles: list[Candle]) -> Decimal | None:
    if not candles:
        return None
    cumulative_value = Decimal(0)
    cumulative_volume = Decimal(0)
    for candle in candles:
        typical = (decimal(candle.high) + decimal(candle.low) + decimal(candle.close)) / Decimal(3)
        volume = decimal(candle.volume)
        cumulative_value += typical * volume
        cumulative_volume += volume
    if cumulative_volume <= 0:
        return None
    return cumulative_value / cumulative_volume
