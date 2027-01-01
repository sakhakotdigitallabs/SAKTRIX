from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from uuid import uuid4

from .evidence import redact_payload, redact_text


@dataclass(frozen=True)
class AuditEvent:
    event_id: str
    event_type: str
    correlation_id: str
    timestamp_ms: int
    timestamp_utc: datetime
    details: Mapping[str, object]

    def __post_init__(self) -> None:
        if not self.event_id or len(self.event_id) > 128:
            raise ValueError("Audit event ID must contain 1-128 characters")
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", self.event_type):
            raise ValueError("Audit event type must be a lowercase identifier")
        if not self.correlation_id or len(self.correlation_id) > 256:
            raise ValueError("Audit correlation ID must contain 1-256 characters")
        object.__setattr__(
            self,
            "correlation_id",
            redact_text(self.correlation_id).strip(),
        )
        if not isinstance(self.timestamp_ms, int) or isinstance(self.timestamp_ms, bool):
            raise TypeError("Audit timestamp_ms must be an integer")
        if self.timestamp_ms < 0:
            raise ValueError("Audit timestamp_ms must be non-negative")
        if self.timestamp_utc.tzinfo is None or self.timestamp_utc.utcoffset() is None:
            raise ValueError("Audit UTC timestamp must be timezone-aware")
        expected = datetime.fromtimestamp(
            self.timestamp_ms // 1000, UTC
        ).replace(microsecond=(self.timestamp_ms % 1000) * 1000)
        if self.timestamp_utc.astimezone(UTC) != expected:
            raise ValueError("Audit UTC and epoch-millisecond timestamps must match")
        safe_details = json.loads(redact_payload(self.details))
        if not isinstance(safe_details, dict):
            raise TypeError("Audit details must serialize to a JSON object")
        object.__setattr__(self, "details", MappingProxyType(safe_details))

    @classmethod
    def create(
        cls,
        event_type: str,
        *,
        correlation_id: str | None = None,
        timestamp_ms: int | None = None,
        details: Mapping[str, object] | None = None,
    ) -> AuditEvent:
        event_id = str(uuid4())
        timestamp = int(datetime.now(UTC).timestamp() * 1000) if timestamp_ms is None else timestamp_ms
        if not isinstance(timestamp, int) or isinstance(timestamp, bool):
            raise TypeError("Audit timestamp_ms must be an integer")
        if timestamp < 0:
            raise ValueError("Audit timestamp_ms must be non-negative")
        return cls(
            event_id=event_id,
            event_type=event_type,
            correlation_id=redact_text(correlation_id or event_id).strip(),
            timestamp_ms=timestamp,
            timestamp_utc=datetime.fromtimestamp(
                timestamp // 1000, UTC
            ).replace(microsecond=(timestamp % 1000) * 1000),
            details=details or {},
        )

    def to_record(self) -> dict[str, object]:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "correlation_id": self.correlation_id,
            "timestamp_ms": self.timestamp_ms,
            "timestamp_utc": self.timestamp_utc.astimezone(UTC).isoformat(),
            "details": dict(self.details),
        }

    @classmethod
    def from_record(cls, record: Mapping[str, object]) -> AuditEvent:
        details = record["details"]
        if not isinstance(details, Mapping):
            raise TypeError("Audit details must be a mapping")
        timestamp_ms = record["timestamp_ms"]
        if not isinstance(timestamp_ms, int) or isinstance(timestamp_ms, bool):
            raise TypeError("Audit timestamp_ms must be an integer")
        return cls(
            event_id=str(record["event_id"]),
            event_type=str(record["event_type"]),
            correlation_id=str(record["correlation_id"]),
            timestamp_ms=timestamp_ms,
            timestamp_utc=datetime.fromisoformat(str(record["timestamp_utc"])),
            details=details,
        )
