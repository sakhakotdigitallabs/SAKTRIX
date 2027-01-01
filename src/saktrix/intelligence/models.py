from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import IntEnum
from typing import Any

AgentPayload = dict[str, str | int | float | bool | None]


class SourceTier(IntEnum):
    OFFICIAL = 1
    DATA_PROVIDER = 2
    NEWS = 3
    COMMENTARY = 4


@dataclass(frozen=True)
class ProviderHealth:
    provider: str
    available: bool
    status: str
    checked_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True)
class EvidenceEvent:
    event_id: str
    source: str
    tier: SourceTier
    event_time: datetime
    ingested_at: datetime
    classification: str
    assets: tuple[str, ...] = ()
    evidence: dict[str, Any] = field(default_factory=dict)
    confidence_method: str = "Not assessed"
    duplicate_of: str | None = None
    contradicted: bool = False

    def __post_init__(self) -> None:
        if not self.event_id or len(self.event_id) > 128:
            raise ValueError("Evidence event ID must contain 1-128 characters")
        if not self.source or len(self.source) > 128:
            raise ValueError("Evidence source must contain 1-128 characters")
        if not self.classification or len(self.classification) > 128:
            raise ValueError("Evidence classification must contain 1-128 characters")
        for timestamp in (self.event_time, self.ingested_at):
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise ValueError("Evidence timestamps must be timezone-aware")
        if not isinstance(self.tier, SourceTier):
            raise TypeError("Evidence event source tier must be a SourceTier")
        if len(self.assets) > 32 or any(len(asset) > 32 for asset in self.assets):
            raise ValueError("Evidence asset list exceeds its supported size")


@dataclass(frozen=True)
class NewsArticle:
    source: str
    tier: SourceTier
    headline: str
    url: str
    published_at: datetime
    retrieved_at: datetime
    summary: str = ""
    assets: tuple[str, ...] = ()
    category: str = "Unclassified"
    duplicate_of: str | None = None

    def __post_init__(self) -> None:
        if not self.headline.strip() or len(self.headline) > 512:
            raise ValueError("News headline must contain 1-512 characters")
        if len(self.url) > 2048 or not self.url.startswith("https://"):
            raise ValueError("News URL must be an HTTPS URL of at most 2048 characters")
        for timestamp in (self.published_at, self.retrieved_at):
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise ValueError("News timestamps must be timezone-aware")

    @property
    def event_id(self) -> str:
        key = f"{self.source}|{self.url}|{self.published_at.isoformat()}|{self.headline}"
        return hashlib.sha256(key.encode("utf-8")).hexdigest()

    def as_evidence_event(self) -> EvidenceEvent:
        return EvidenceEvent(
            event_id=self.event_id,
            source=self.source,
            tier=self.tier,
            event_time=self.published_at,
            ingested_at=self.retrieved_at,
            classification=self.category,
            assets=self.assets,
            evidence={"headline": self.headline, "url": self.url, "summary": self.summary},
            confidence_method="Source tier and original publication timestamp; no sentiment inference",
            duplicate_of=self.duplicate_of,
        )


@dataclass(frozen=True)
class AgentMessage:
    agent: str
    created_at: datetime
    sources: tuple[str, ...]
    limitations: tuple[str, ...]
    payload: AgentPayload

    def __post_init__(self) -> None:
        if not self.agent or not self.sources or not self.limitations:
            raise ValueError("Agent messages must identify the agent, sources, and limitations")
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise ValueError("Agent-message timestamp must be timezone-aware")
        for key, value in self.payload.items():
            if not key or len(key) > 128:
                raise ValueError("Agent payload keys must contain 1-128 characters")
            if isinstance(value, str) and len(value) > 4096:
                raise ValueError("Agent payload text exceeds the 4096-character limit")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("Agent payload numbers must be finite")
            if not isinstance(value, (str, int, float, bool, type(None))):
                raise TypeError("Agent payload values must be JSON scalar values")


def stable_event_id(source: str, event_time: datetime, payload: dict[str, Any]) -> str:
    if event_time.tzinfo is None or event_time.utcoffset() is None:
        raise ValueError("Stable event ID requires a timezone-aware event time")
    encoded = json.dumps(
        [source, event_time.astimezone(UTC).isoformat(), payload],
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
