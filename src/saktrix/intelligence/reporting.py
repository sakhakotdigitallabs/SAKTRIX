from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from .fusion.intelligence_score import IntelligenceScore


def build_intelligence_report(score: IntelligenceScore, generated_at: datetime | None = None) -> dict[str, Any]:
    timestamp = generated_at or datetime.now(UTC)
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Report generation time must be timezone-aware")
    return {
        "generated_at": timestamp.astimezone(UTC).isoformat(),
        "alignment": score.alignment,
        "alignment_score": score.alignment_score,
        "is_probability_of_profit": False,
        "explanation": score.explanation,
        "categories": [asdict(item) for item in score.categories],
    }
