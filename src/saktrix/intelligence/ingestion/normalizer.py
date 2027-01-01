from __future__ import annotations

import math
from datetime import UTC, datetime


def normalize_timestamp(value: datetime | str | float) -> datetime:
    if isinstance(value, datetime):
        parsed = value
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("Timestamp must include a timezone")
        return parsed.astimezone(UTC)
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or value < 0:
            raise ValueError("Unix timestamp must be finite and non-negative")
        seconds = value / 1000 if value > 100_000_000_000 else value
        try:
            return datetime.fromtimestamp(seconds, UTC)
        except (OverflowError, OSError, ValueError) as exc:
            raise ValueError("Unix timestamp is outside the supported datetime range") from exc
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("Timestamp must be ISO-8601 or Unix seconds/milliseconds") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("Timestamp must include a timezone")
        return parsed.astimezone(UTC)
    raise TypeError("Unsupported timestamp type")
