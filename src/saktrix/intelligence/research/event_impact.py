from __future__ import annotations

from dataclasses import dataclass

from ..models import NewsArticle


@dataclass(frozen=True)
class EventImpactAssessment:
    category: str
    possible_market_relevance: str
    direction: str
    rationale: str


def assess_event_impact(article: NewsArticle) -> EventImpactAssessment:
    return EventImpactAssessment(
        category=article.category,
        possible_market_relevance=(
            "Review source-linked event and cross-check independent evidence."
            if article.category != "Unclassified"
            else "Relevance is not classified."
        ),
        direction="Unknown",
        rationale="Headline classification does not establish causal price impact or direction.",
    )
