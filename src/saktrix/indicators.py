from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import pairwise


def ema(values: Sequence[float], period: int) -> list[float]:
    if period <= 0:
        raise ValueError("EMA period must be positive")
    result: list[float] = []
    multiplier = 2 / (period + 1)
    running: float | None = None
    for value in values:
        if not math.isfinite(float(value)):
            raise ValueError("EMA values must be finite")
        if running is None:
            running = float(value)
        else:
            running = float(value) * multiplier + running * (1 - multiplier)
        result.append(running)
    return result


def rsi(values: Sequence[float], period: int = 14) -> list[float]:
    if period <= 0:
        raise ValueError("RSI period must be positive")
    if any(not math.isfinite(float(value)) for value in values):
        raise ValueError("RSI values must be finite")
    if len(values) < 2:
        return [50.0] * len(values)
    gains: list[float] = []
    losses: list[float] = []
    for previous, current in pairwise(values):
        change = current - previous
        gains.append(max(change, 0))
        losses.append(max(-change, 0))
    result = [50.0] * len(values)
    if len(gains) < period:
        avg_gain = sum(gains) / max(len(gains), 1)
        avg_loss = sum(losses) / max(len(losses), 1)
        for index in range(1, len(values)):
            if avg_loss == 0:
                score = 100.0 if avg_gain > 0 else 50.0
            else:
                score = 100 - (100 / (1 + avg_gain / avg_loss))
            result[index] = score
        return result
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for index in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[index]) / period
        avg_loss = (avg_loss * (period - 1) + losses[index]) / period
        if avg_loss == 0:
            score = 100.0 if avg_gain > 0 else 50.0
        else:
            score = 100 - (100 / (1 + avg_gain / avg_loss))
        result[index + 1] = score
    return result


def atr(high: Sequence[float], low: Sequence[float], close: Sequence[float], period: int = 14) -> list[float]:
    if not (len(high) == len(low) == len(close)):
        raise ValueError("ATR input lengths must match")
    if period <= 0:
        raise ValueError("ATR period must be positive")
    if any(not math.isfinite(float(value)) for sequence in (high, low, close) for value in sequence):
        raise ValueError("ATR values must be finite")
    true_ranges: list[float] = []
    for index in range(len(close)):
        previous_close = close[index - 1] if index else close[index]
        true_ranges.append(max(high[index] - low[index], abs(high[index] - previous_close), abs(low[index] - previous_close)))
    if len(true_ranges) < period:
        return ema(true_ranges, period)
    result = [sum(true_ranges[:period]) / period] * period
    running = result[-1]
    for value in true_ranges[period:]:
        running = (running * (period - 1) + value) / period
        result.append(running)
    return result


def vwap(high: Sequence[float], low: Sequence[float], close: Sequence[float], volume: Sequence[float]) -> list[float]:
    if not (len(high) == len(low) == len(close) == len(volume)):
        raise ValueError("VWAP input lengths must match")
    if any(not math.isfinite(float(value)) for sequence in (high, low, close, volume) for value in sequence):
        raise ValueError("VWAP values must be finite")
    if any(float(value) < 0 for value in volume):
        raise ValueError("VWAP volume cannot be negative")
    cumulative_value = 0.0
    cumulative_volume = 0.0
    result: list[float] = []
    for h, low_value, c, v in zip(high, low, close, volume):
        cumulative_value += ((h + low_value + c) / 3) * v
        cumulative_volume += v
        result.append(cumulative_value / cumulative_volume if cumulative_volume else c)
    return result


def volume_average(volume: Sequence[float], period: int = 20) -> list[float]:
    if period <= 0:
        raise ValueError("Volume average period must be positive")
    if any(not math.isfinite(float(value)) or float(value) < 0 for value in volume):
        raise ValueError("Volume values must be finite and non-negative")
    result: list[float] = []
    for index in range(len(volume)):
        window = volume[max(0, index - period + 1):index + 1]
        result.append(sum(window) / len(window))
    return result
