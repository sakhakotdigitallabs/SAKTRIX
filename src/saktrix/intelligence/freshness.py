from __future__ import annotations

from datetime import UTC, datetime


def age_seconds(event_time: datetime, now: datetime | None = None) -> float:
    if event_time.tzinfo is None or event_time.utcoffset() is None:
        raise ValueError("Event time must be timezone-aware")
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Current time must be timezone-aware")
    return (current - event_time).total_seconds()


def is_stale(event_time: datetime, maximum_age_seconds: float, now: datetime | None = None) -> bool:
    if maximum_age_seconds < 0:
        raise ValueError("Maximum age must be non-negative")
    age = age_seconds(event_time, now)
    return age < 0 or age > maximum_age_seconds
