from __future__ import annotations

from datetime import datetime

from ..models import EvidenceEvent
from .intelligence_score import IntelligenceScore, score_intelligence


class EvidenceEngine:
    def __init__(self, maximum_age_seconds: float = 900) -> None:
        self.maximum_age_seconds = maximum_age_seconds

    def assess(self, evidence: list[EvidenceEvent], now: datetime | None = None) -> IntelligenceScore:
        return score_intelligence(
            evidence,
            now=now,
            maximum_age_seconds=self.maximum_age_seconds,
        )
