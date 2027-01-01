from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime

from ..freshness import age_seconds
from ..models import EvidenceEvent
from ..research.source_reliability import source_tier_weight
from .conflict_detector import find_conflicts


@dataclass(frozen=True)
class CategoryAssessment:
    category: str
    classification: str
    score: float | None
    evidence_count: int
    limitations: tuple[str, ...]


@dataclass(frozen=True)
class IntelligenceScore:
    categories: tuple[CategoryAssessment, ...]
    alignment_score: float | None
    alignment: str
    explanation: str
    not_probability: bool = True


def _directional_score(event: EvidenceEvent) -> float | None:
    value = event.evidence.get("direction")
    strength = event.evidence.get("strength", 1)
    if (
        isinstance(value, bool)
        or value not in (-1, 0, 1)
        or not isinstance(strength, (int, float))
        or not math.isfinite(strength)
        or not 0 <= strength <= 1
    ):
        return None
    return float(value) * float(strength)


def score_intelligence(
    events: list[EvidenceEvent],
    *,
    now: datetime | None = None,
    maximum_age_seconds: float = 900,
) -> IntelligenceScore:
    if maximum_age_seconds <= 0:
        raise ValueError("Maximum evidence age must be positive")
    current = now or datetime.now(UTC)
    categories = (
        "market_direction",
        "whale_activity",
        "spot_buying_pressure",
        "liquidity",
        "news_risk",
        "macro_context",
    )
    assessments: list[CategoryAssessment] = []
    per_event_scores: dict[str, float] = {}
    valid_events: list[EvidenceEvent] = []
    for category in categories:
        latest_by_source: dict[tuple[str, tuple[str, ...]], EvidenceEvent] = {}
        for event in events:
            if event.classification != category or event.duplicate_of or event.contradicted:
                continue
            age = age_seconds(event.event_time, current)
            event_maximum_age = maximum_age_seconds
            if category == "spot_buying_pressure":
                window_seconds = event.evidence.get("window_seconds")
                if (
                    isinstance(window_seconds, bool)
                    or not isinstance(window_seconds, int)
                    or window_seconds <= 0
                ):
                    continue
                event_maximum_age = min(maximum_age_seconds, window_seconds + 30)
            if age < 0 or age > event_maximum_age:
                continue
            if _directional_score(event) is None:
                continue
            source_key = (event.source, event.assets)
            previous = latest_by_source.get(source_key)
            if previous is None or (
                event.event_time,
                event.ingested_at,
                event.event_id,
            ) > (
                previous.event_time,
                previous.ingested_at,
                previous.event_id,
            ):
                latest_by_source[source_key] = event
        selected: list[tuple[EvidenceEvent, float]] = []
        for event in latest_by_source.values():
            score = _directional_score(event)
            if score is None:
                continue
            weighted = score * source_tier_weight(event.tier)
            selected.append((event, weighted))
            per_event_scores[event.event_id] = weighted
            valid_events.append(event)
        if not selected:
            assessments.append(CategoryAssessment(category, "Unavailable", None, 0, ("No current validated evidence",)))
            continue
        score = sum(value for _, value in selected) / len(selected)
        if score > 0.2:
            label = "Positive evidence"
        elif score < -0.2:
            label = "Negative evidence"
        else:
            label = "Mixed or neutral evidence"
        assessments.append(CategoryAssessment(category, label, score, len(selected), ()))

    conflicts = find_conflicts(valid_events, per_event_scores)
    available = [assessment.score for assessment in assessments if assessment.score is not None]
    alignment_score = sum(available) / len(available) * 100 if available else None
    if conflicts:
        alignment = "Conflicting evidence"
    elif alignment_score is None:
        alignment = "Insufficient evidence"
    elif alignment_score >= 25:
        alignment = "Research alignment: positive"
    elif alignment_score <= -25:
        alignment = "Research alignment: negative"
    else:
        alignment = "Research alignment: mixed"
    if conflicts:
        assessments = [
            CategoryAssessment(
                assessment.category,
                "Conflicting evidence" if assessment.score is not None else assessment.classification,
                assessment.score,
                assessment.evidence_count,
                assessment.limitations + (("Opposing current evidence is present.",) if assessment.score is not None else ()),
            )
            for assessment in assessments
        ]
    return IntelligenceScore(
        tuple(assessments),
        alignment_score,
        alignment,
        "A descriptive research alignment score, not a probability of profit or trade authorization.",
    )
