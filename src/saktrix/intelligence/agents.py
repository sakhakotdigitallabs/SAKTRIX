from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from .models import AgentMessage, AgentPayload


@dataclass(frozen=True)
class ResearchAgent:
    name: str
    limitation: str

    def report(self, sources: tuple[str, ...], payload: AgentPayload) -> AgentMessage:
        if not sources:
            raise ValueError(f"{self.name} cannot report without source references")
        return AgentMessage(
            agent=self.name,
            created_at=datetime.now(UTC),
            sources=sources,
            limitations=(self.limitation, "Research only; cannot alter risk limits or submit orders."),
            payload=dict(payload),
        )


RESEARCH_AGENTS = (
    ResearchAgent("Whale Research Agent", "Wallet labels and flow coverage may be incomplete; transfers do not prove intent."),
    ResearchAgent("Spot Order Flow Agent", "Executed volume and displayed depth are distinct; public depth is a snapshot."),
    ResearchAgent("Market Structure Agent", "Technical observations are descriptive, not guaranteed predictions."),
    ResearchAgent("News Research Agent", "Headlines can be incomplete, syndicated, or later corrected."),
    ResearchAgent("Macro Research Agent", "Calendar relevance and market causality are not inferred from a publication."),
    ResearchAgent("Quantitative Strategy Agent", "Existing deterministic strategies remain separate and authoritative only within their risk gate."),
    ResearchAgent("Evidence Verification Agent", "Source verification does not establish truth beyond the cited evidence."),
)
