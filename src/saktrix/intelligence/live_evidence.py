from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from ..market_data import normalize_spot_symbol, spot_base_asset
from .models import EvidenceEvent, SourceTier, stable_event_id
from .orderflow.trade_analyzer import TradeFlow

MIN_FLOW_TRADES = 10
MIN_FLOW_IMBALANCE = Decimal("0.10")
FLOW_EVIDENCE_INTERVAL_SECONDS = 60
SPOT_FLOW_SOURCE = "Binance Spot aggregate trades"
MARKET_DIRECTION_SOURCE = "Binance Spot 15m candles + SAKTRIX regime classifier"


@dataclass(frozen=True)
class EvidenceBuildResult:
    event: EvidenceEvent | None
    reason: str


def build_spot_flow_evidence(
    symbol: str,
    flow: TradeFlow,
    *,
    now: datetime | None = None,
) -> EvidenceBuildResult:
    normalized_symbol = normalize_spot_symbol(symbol)
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Flow evidence timestamp must be timezone-aware")
    if flow.trade_count < MIN_FLOW_TRADES:
        return EvidenceBuildResult(
            None,
            f"Insufficient executed trades: require at least {MIN_FLOW_TRADES} in the rolling window.",
        )
    if flow.latest_trade_time_ms is None:
        return EvidenceBuildResult(None, "Trade timestamp is unavailable.")
    if flow.window_seconds <= 0:
        raise ValueError("Flow window duration must be positive")
    volumes = (flow.buyer_quote_volume, flow.seller_quote_volume)
    if any(not volume.is_finite() or volume < 0 for volume in volumes):
        raise ValueError("Quote-volume inputs must be finite and non-negative")
    total = sum(volumes, Decimal(0))
    if total <= 0:
        return EvidenceBuildResult(None, "No executed quote volume is available.")
    measured_imbalance = (flow.buyer_quote_volume - flow.seller_quote_volume) / total
    if flow.imbalance is None or not flow.imbalance.is_finite():
        raise ValueError("Flow imbalance is unavailable or non-finite")
    if abs(flow.imbalance - measured_imbalance) > Decimal("0.00000001"):
        raise ValueError("Flow imbalance does not match the executed quote-volume totals")
    try:
        trade_time = datetime.fromtimestamp(flow.latest_trade_time_ms / 1000, UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise ValueError("Latest Binance trade timestamp is outside the supported range") from exc
    age_seconds = (current - trade_time).total_seconds()
    if age_seconds < 0 or age_seconds > flow.window_seconds + 30:
        return EvidenceBuildResult(None, "Latest executed trade is stale or from the future.")
    if abs(measured_imbalance) < MIN_FLOW_IMBALANCE:
        return EvidenceBuildResult(
            None,
            f"No directional flow threshold met: absolute imbalance is below {MIN_FLOW_IMBALANCE:.0%}.",
        )

    bucket = int(current.timestamp()) // FLOW_EVIDENCE_INTERVAL_SECONDS
    bucket_time = datetime.fromtimestamp(bucket * FLOW_EVIDENCE_INTERVAL_SECONDS, UTC)
    identity = stable_event_id(
        SPOT_FLOW_SOURCE,
        bucket_time,
        {"symbol": normalized_symbol, "classification": "spot_buying_pressure"},
    )
    event = EvidenceEvent(
        event_id=identity,
        source=SPOT_FLOW_SOURCE,
        tier=SourceTier.OFFICIAL,
        event_time=trade_time,
        ingested_at=current,
        classification="spot_buying_pressure",
        assets=(spot_base_asset(normalized_symbol),),
        evidence={
            "symbol": normalized_symbol,
            "direction": 1 if measured_imbalance > 0 else -1,
            "strength": float(abs(measured_imbalance)),
            "buyer_quote_volume": str(flow.buyer_quote_volume),
            "seller_quote_volume": str(flow.seller_quote_volume),
            "imbalance": str(measured_imbalance),
            "trade_count": flow.trade_count,
            "window_seconds": flow.window_seconds,
            "minimum_trade_count": MIN_FLOW_TRADES,
            "minimum_absolute_imbalance": str(MIN_FLOW_IMBALANCE),
        },
        confidence_method=(
            "Observed executed Binance aggregate-trade quote imbalance; requires at least "
            "10 trades and 10% absolute imbalance. Descriptive, not a probability."
        ),
    )
    return EvidenceBuildResult(event, "Fresh Binance executed-flow evidence.")


def build_market_direction_evidence(
    symbol: str,
    *,
    candle_open_time_ms: int,
    candle_close_time_ms: int,
    completed: bool,
    regime: str,
    regime_strength: float,
    now: datetime | None = None,
) -> EvidenceEvent | None:
    normalized_symbol = normalize_spot_symbol(symbol)
    if not completed:
        return None
    if candle_open_time_ms < 0 or candle_close_time_ms < candle_open_time_ms:
        raise ValueError("Completed candle timestamps are invalid")
    if not math.isfinite(regime_strength) or not 0 <= regime_strength <= 1:
        raise ValueError("Regime strength must be finite and between zero and one")
    direction_by_regime = {
        "Strong bullish trend": 1,
        "Weak bullish trend": 1,
        "Bearish trend": -1,
        "Sideways market": 0,
    }
    direction = direction_by_regime.get(regime)
    if direction is None:
        return None
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Market-direction evidence timestamp must be timezone-aware")
    try:
        event_time = datetime.fromtimestamp(candle_close_time_ms / 1000, UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise ValueError("Candle timestamp is outside the supported datetime range") from exc
    age = (current - event_time).total_seconds()
    if age < 0 or age > 900:
        return None
    identity = stable_event_id(
        MARKET_DIRECTION_SOURCE,
        event_time,
        {
            "symbol": normalized_symbol,
            "candle_open_time_ms": candle_open_time_ms,
            "classification": "market_direction",
            "regime": regime,
            "strength": regime_strength,
        },
    )
    return EvidenceEvent(
        event_id=identity,
        source=MARKET_DIRECTION_SOURCE,
        tier=SourceTier.OFFICIAL,
        event_time=event_time,
        ingested_at=current,
        classification="market_direction",
        assets=(spot_base_asset(normalized_symbol),),
        evidence={
            "symbol": normalized_symbol,
            "regime": regime,
            "direction": direction,
            "strength": regime_strength if direction else 0,
            "candle_open_time_ms": candle_open_time_ms,
            "candle_close_time_ms": candle_close_time_ms,
        },
        confidence_method=(
            "Existing deterministic regime classifier on a completed 15-minute Binance candle; "
            "classifier strength is heuristic and not a probability."
        ),
    )
