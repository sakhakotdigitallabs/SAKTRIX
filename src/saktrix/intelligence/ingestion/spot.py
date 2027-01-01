from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum

from ..evidence import AuthMode, EvidenceItem, EvidenceSourceType

MAX_VENUES = 8
MAX_BOOK_LEVELS = 100


class MarketType(StrEnum):
    SPOT = "spot"
    FUTURES = "futures"
    PERPETUAL = "perpetual"


@dataclass(frozen=True)
class SpotVenueSnapshot:
    provider: str
    symbol: str
    market_type: MarketType
    observed_at: datetime
    bids: tuple[tuple[Decimal, Decimal], ...]
    asks: tuple[tuple[Decimal, Decimal], ...]

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", self.provider):
            raise ValueError("Spot venue requires a valid provider identifier")
        normalized_symbol = self.symbol.upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9._:-]{0,31}", normalized_symbol):
            raise ValueError("Spot symbol contains unsupported characters")
        object.__setattr__(self, "symbol", normalized_symbol)
        if not isinstance(self.market_type, MarketType):
            raise TypeError("Spot market_type must be a MarketType")
        if self.market_type != MarketType.SPOT:
            raise ValueError("Only Spot venue snapshots are accepted")
        if not isinstance(self.observed_at, datetime):
            raise TypeError("Spot snapshot timestamp must be a datetime")
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValueError("Spot snapshot timestamp must be timezone-aware")
        if not self.bids or not self.asks:
            raise ValueError("Spot snapshots require bid and ask depth")
        if len(self.bids) > MAX_BOOK_LEVELS or len(self.asks) > MAX_BOOK_LEVELS:
            raise ValueError(f"Spot snapshots support at most {MAX_BOOK_LEVELS} depth levels")
        _validate_levels(self.bids, descending=True)
        _validate_levels(self.asks, descending=False)
        if self.bids[0][0] >= self.asks[0][0]:
            raise ValueError("Spot snapshot has a crossed or locked book")


@dataclass(frozen=True)
class VenueSpotMetrics:
    provider: str
    best_bid: Decimal
    best_ask: Decimal
    midpoint: Decimal
    spread_basis_points: Decimal
    bid_depth_quote: Decimal
    ask_depth_quote: Decimal
    observed_at: datetime


@dataclass(frozen=True)
class SpotComparison:
    symbol: str
    midpoint_spread_percent: Decimal
    venues: tuple[VenueSpotMetrics, ...]
    evidence: EvidenceItem


def compare_spot_venues(
    snapshots: Sequence[SpotVenueSnapshot],
    *,
    ingested_at: datetime | None = None,
    maximum_age_seconds: float = 5,
) -> SpotComparison:
    if len(snapshots) < 2:
        raise ValueError("Cross-exchange Spot comparison requires at least two venues")
    if len(snapshots) > MAX_VENUES:
        raise ValueError(f"Cross-exchange Spot comparison supports at most {MAX_VENUES} venues")
    if not math.isfinite(maximum_age_seconds) or maximum_age_seconds <= 0:
        raise ValueError("maximum_age_seconds must be finite and positive")
    now = ingested_at or datetime.now(UTC)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Spot comparison ingestion time must be timezone-aware")
    now = now.astimezone(UTC)
    symbol = snapshots[0].symbol
    providers = [item.provider.casefold() for item in snapshots]
    if len(set(providers)) != len(providers):
        raise ValueError("Cross-exchange Spot comparison requires distinct venues")
    if any(item.symbol != symbol for item in snapshots):
        raise ValueError("Spot snapshots must use the same symbol")

    metrics: list[VenueSpotMetrics] = []
    for snapshot in snapshots:
        observed = snapshot.observed_at.astimezone(UTC)
        age = (now - observed).total_seconds()
        if age < 0 or age > maximum_age_seconds:
            raise ValueError(f"Spot snapshot from {snapshot.provider} is stale or from the future")
        bid, ask = snapshot.bids[0][0], snapshot.asks[0][0]
        midpoint = (bid + ask) / Decimal(2)
        spread = (ask - bid) / midpoint * Decimal(10_000)
        bid_depth = sum((price * quantity for price, quantity in snapshot.bids), Decimal(0))
        ask_depth = sum((price * quantity for price, quantity in snapshot.asks), Decimal(0))
        metrics.append(VenueSpotMetrics(
            provider=snapshot.provider,
            best_bid=bid,
            best_ask=ask,
            midpoint=midpoint,
            spread_basis_points=spread,
            bid_depth_quote=bid_depth,
            ask_depth_quote=ask_depth,
            observed_at=observed,
        ))

    minimum_mid = min(item.midpoint for item in metrics)
    maximum_mid = max(item.midpoint for item in metrics)
    midpoint_spread = (maximum_mid - minimum_mid) / minimum_mid * Decimal(100)
    ordered_metrics = tuple(sorted(metrics, key=lambda item: item.provider.casefold()))
    identity_payload = [
        {
            "provider": item.provider,
            "observed_at": item.observed_at.isoformat(),
            "best_bid": str(item.best_bid),
            "best_ask": str(item.best_ask),
            "bid_depth_quote": str(item.bid_depth_quote),
            "ask_depth_quote": str(item.ask_depth_quote),
        }
        for item in ordered_metrics
    ]
    identity = hashlib.sha256(
        json.dumps(
            [symbol, identity_payload],
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    metadata: dict[str, str | int] = {
        "venue_count": len(ordered_metrics),
        "midpoint_spread_percent": str(midpoint_spread),
        "interpretation": "Spot-only observed prices and displayed depth; not an executable arbitrage quote.",
    }
    for index, metric in enumerate(ordered_metrics):
        prefix = f"venue_{index}_"
        metadata[prefix + "provider"] = metric.provider
        metadata[prefix + "bid"] = str(metric.best_bid)
        metadata[prefix + "ask"] = str(metric.best_ask)
        metadata[prefix + "spread_bps"] = str(metric.spread_basis_points)
        metadata[prefix + "bid_depth_quote"] = str(metric.bid_depth_quote)
        metadata[prefix + "ask_depth_quote"] = str(metric.ask_depth_quote)
    evidence = EvidenceItem(
        id=identity,
        source_type=EvidenceSourceType.CROSS_EXCHANGE_SPOT,
        provider="cross_exchange_spot",
        observed_at=min(item.observed_at for item in ordered_metrics),
        ingested_at=now,
        asset=symbol,
        direction_bias=Decimal(0),
        confidence=Decimal(0),
        auth_mode=AuthMode.PUBLIC,
        payload_ref=f"spot-comparison://{symbol}/{identity}",
        redacted_meta=metadata,
    )
    return SpotComparison(
        symbol=symbol,
        midpoint_spread_percent=midpoint_spread,
        venues=ordered_metrics,
        evidence=evidence,
    )


def _validate_levels(
    levels: Sequence[tuple[Decimal, Decimal]],
    *,
    descending: bool,
) -> None:
    previous: Decimal | None = None
    for level in levels:
        if not isinstance(level, tuple) or len(level) != 2:
            raise TypeError("Spot depth levels must be (price, quantity) Decimal pairs")
        price, quantity = level
        if not isinstance(price, Decimal) or not isinstance(quantity, Decimal):
            raise TypeError("Spot depth prices and quantities must be Decimal values")
        if not price.is_finite() or not quantity.is_finite() or price <= 0 or quantity <= 0:
            raise ValueError("Spot depth prices and quantities must be finite and positive")
        if previous is not None:
            if descending and price > previous:
                raise ValueError("Spot bids must be sorted by descending price")
            if not descending and price < previous:
                raise ValueError("Spot asks must be sorted by ascending price")
        previous = price
