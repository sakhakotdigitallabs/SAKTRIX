from __future__ import annotations

from decimal import Decimal

from ..market_data import Candle
from .indicators import (
    atr_from_candles,
    ema_from_candles,
    rsi_from_candles,
    vwap_from_candles,
)
from .models import MarketFeatures


def build_market_features(
    candles: list[Candle],
    symbol: str,
    *,
    spread_pct: Decimal | None = None,
) -> MarketFeatures | None:
    completed_by_open: dict[int, Candle] = {}
    for candle in candles:
        if candle.closed:
            completed_by_open[candle.open_time] = candle
    completed = [completed_by_open[open_time] for open_time in sorted(completed_by_open)]
    if len(completed) < 200:
        return None

    latest = completed[-1]
    ema20 = ema_from_candles(completed, 20)
    ema50 = ema_from_candles(completed, 50)
    ema200 = ema_from_candles(completed, 200)
    rsi14 = rsi_from_candles(completed, 14)
    atr14 = atr_from_candles(completed, 14)
    vwap = vwap_from_candles(completed)
    price = Decimal(str(latest.close))
    atr_pct = atr14 / price * Decimal(100) if atr14 is not None else None
    recent_volume = Decimal(str(latest.volume))
    prior_volume = sum(
        (Decimal(str(candle.volume)) for candle in completed[-21:-1]),
        Decimal(0),
    ) / Decimal(20)
    relative_volume = recent_volume / prior_volume if prior_volume > 0 else None
    previous_ema20 = ema_from_candles(completed[:-1], 20)
    ema_slope = (
        ema20 - previous_ema20
        if ema20 is not None and previous_ema20 is not None
        else None
    )
    return MarketFeatures(
        timestamp_ms=latest.open_time,
        symbol=symbol,
        price=price,
        ema20=ema20,
        ema50=ema50,
        ema200=ema200,
        ema20_slope=ema_slope,
        rsi14=rsi14,
        atr14=atr14,
        atr_pct=atr_pct,
        vwap=vwap,
        relative_volume=relative_volume,
        spread_pct=spread_pct,
    )
