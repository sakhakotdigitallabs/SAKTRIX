from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from ..models import SourceTier


@dataclass(frozen=True)
class OpportunityResearch:
    symbol: str
    researched_at: datetime
    price: Decimal
    strategy: str
    technical_confirmation: str
    whale_evidence: str
    orderflow_evidence: str
    news_context: str
    market_regime: str
    spread_pct: Decimal
    liquidity: str
    entry_hypothesis: str
    invalidation: str
    stop: Decimal
    target: Decimal
    estimated_costs: Decimal
    reward_to_risk: Decimal
    source_references: tuple[str, ...]
    source_tiers: tuple[SourceTier, ...]
    data_age_seconds: float
    risk_status: str
    research_alignment_score: Decimal


@dataclass(frozen=True)
class OpportunityReview:
    accepted: bool
    reasons: tuple[str, ...]


def review_opportunity(
    candidate: OpportunityResearch,
    *,
    now: datetime | None = None,
    maximum_age_seconds: float = 30,
) -> OpportunityReview:
    reasons: list[str] = []
    current = now or datetime.now(UTC)
    if maximum_age_seconds <= 0 or not math.isfinite(maximum_age_seconds):
        raise ValueError("Maximum data age must be finite and positive")
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Current time must be timezone-aware")
    if candidate.researched_at.tzinfo is None or candidate.researched_at.utcoffset() is None:
        reasons.append("Research timestamp is not timezone-aware")
    else:
        research_age = (current - candidate.researched_at).total_seconds()
        if research_age < 0 or research_age > maximum_age_seconds:
            reasons.append("Research is stale or from the future")
    if (
        not math.isfinite(candidate.data_age_seconds)
        or candidate.data_age_seconds < 0
        or candidate.data_age_seconds > maximum_age_seconds
    ):
        reasons.append("Market data is stale or has an invalid age")
    required = {
        "symbol": candidate.symbol,
        "strategy": candidate.strategy,
        "technical confirmation": candidate.technical_confirmation,
        "whale evidence": candidate.whale_evidence,
        "order-flow evidence": candidate.orderflow_evidence,
        "news context": candidate.news_context,
        "market regime": candidate.market_regime,
        "liquidity": candidate.liquidity,
        "entry hypothesis": candidate.entry_hypothesis,
        "invalidation": candidate.invalidation,
        "risk status": candidate.risk_status,
    }
    reasons.extend(f"Missing {name}" for name, value in required.items() if not value.strip())
    if not candidate.source_references:
        reasons.append("Missing source references")
    if len(candidate.source_tiers) != len(candidate.source_references):
        reasons.append("Each source reference must have a source tier")
    if candidate.source_tiers and all(
        tier == SourceTier.COMMENTARY for tier in candidate.source_tiers
    ):
        reasons.append("Tier 4 commentary cannot independently support an opportunity")
    decimal_values = (
        candidate.price,
        candidate.stop,
        candidate.target,
        candidate.spread_pct,
        candidate.estimated_costs,
        candidate.reward_to_risk,
        candidate.research_alignment_score,
    )
    if any(not value.is_finite() for value in decimal_values):
        reasons.append("Opportunity values must be finite")
    elif candidate.price <= 0 or candidate.stop <= 0 or candidate.target <= 0:
        reasons.append("Price, stop, and target must be positive")
    else:
        if candidate.stop >= candidate.price or candidate.target <= candidate.price:
            reasons.append("Long-only stop must be below price and target above price")
        if candidate.spread_pct < 0 or candidate.estimated_costs < 0 or candidate.reward_to_risk <= 0:
            reasons.append("Spread, costs, and reward-to-risk must be valid")
    if candidate.research_alignment_score.is_finite() and not (
        Decimal(-100) <= candidate.research_alignment_score <= Decimal(100)
    ):
        reasons.append("Research alignment score must be between -100 and 100")
    elif candidate.research_alignment_score.is_finite() and candidate.research_alignment_score <= 0:
        reasons.append("Research alignment is not positive")
    if candidate.risk_status.casefold() not in ("approved", "acceptable"):
        reasons.append("Deterministic risk status is not approved")
    return OpportunityReview(not reasons, tuple(reasons))


def rank_opportunities(
    candidates: list[OpportunityResearch],
    *,
    now: datetime | None = None,
    maximum_age_seconds: float = 30,
) -> list[OpportunityResearch]:
    eligible = [
        candidate for candidate in candidates
        if review_opportunity(candidate, now=now, maximum_age_seconds=maximum_age_seconds).accepted
    ]
    return sorted(
        eligible,
        key=lambda candidate: candidate.research_alignment_score,
        reverse=True,
    )
