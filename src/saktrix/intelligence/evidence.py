from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import Any

MAX_METADATA_FIELDS = 64
MAX_METADATA_TEXT = 4096
MAX_DEAD_LETTER_BYTES = 100_000
MAX_PAYLOAD_DEPTH = 12
MAX_PAYLOAD_ITEMS = 1000

_SECRET_KEY_PARTS = (
    "authorization",
    "authheader",
    "cookie",
    "token",
    "apikey",
    "apisecret",
    "secret",
    "password",
    "credential",
    "rawauth",
)
_AUTH_HEADER = re.compile(
    r"(?im)(\b(?:authorization|proxy-authorization|cookie|set-cookie)\b\s*[:=]\s*)[^\r\n]*"
)
_SECRET_ASSIGNMENT = re.compile(
    r"""(?i)(["']?\b(?:authorization|proxy-authorization|cookie|set-cookie|x-api-key|api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|secret|token)["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^&\s,;}]+)"""
)
_BEARER_TOKEN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_MAX_DEPTH_MARKER = "[MAX_DEPTH]"
_OVERSIZE_MARKER = '{"payload":"[REDACTED_OVERSIZE]"}'


class EvidenceSourceType(StrEnum):
    TELEGRAM = "telegram"
    X = "x"
    REDDIT = "reddit"
    ONCHAIN = "onchain"
    WHALE = "whale"
    NEWS = "news"
    MACRO = "macro"
    SPOT_MARKET = "spot_market"
    CROSS_EXCHANGE_SPOT = "cross_exchange_spot"


class AuthMode(StrEnum):
    PUBLIC = "public"
    NONE = "none"
    BOT_TOKEN = "bot_token"
    OAUTH2 = "oauth2"
    API_KEY = "api_key"
    LICENSED_API = "licensed_api"
    USER_AUTHORIZED = "user_authorized"


MetadataValue = str | int | float | bool | None
RedactedMetadata = Mapping[str, MetadataValue]


def redact_text(value: str) -> str:
    """Remove credential material from free text before it crosses a storage/log boundary."""
    value = _AUTH_HEADER.sub(r"\1[REDACTED]", value)
    value = _SECRET_ASSIGNMENT.sub(r"\1[REDACTED]", value)
    return _BEARER_TOKEN.sub("Bearer [REDACTED]", value)


def _secret_key(key: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", key.casefold())
    return any(part in normalized for part in _SECRET_KEY_PARTS)


def redact_metadata(metadata: Mapping[str, object]) -> RedactedMetadata:
    if not isinstance(metadata, Mapping):
        raise TypeError("redacted_meta must be a mapping")
    if len(metadata) > MAX_METADATA_FIELDS:
        raise ValueError(f"redacted_meta supports at most {MAX_METADATA_FIELDS} fields")
    safe: dict[str, MetadataValue] = {}
    for key, value in metadata.items():
        if not isinstance(key, str) or not key or len(key) > 128:
            raise ValueError("redacted_meta keys must contain 1-128 characters")
        if _secret_key(key):
            continue
        safe_key = redact_text(key)
        if type(value) is str:
            if len(value) > MAX_METADATA_TEXT:
                raise ValueError("redacted_meta text exceeds the 4096-character limit")
            safe[safe_key] = redact_text(value)
        elif type(value) is bool or type(value) is int:
            safe[safe_key] = value
        elif value is None:
            safe[safe_key] = None
        elif type(value) is float:
            if not math.isfinite(value):
                raise ValueError("redacted_meta numbers must be finite")
            safe[safe_key] = value
        else:
            raise TypeError("redacted_meta values must be JSON scalar values")
    return MappingProxyType(safe)


def _redact_payload(value: object, depth: int = 0) -> Any:
    if depth > MAX_PAYLOAD_DEPTH:
        return _MAX_DEPTH_MARKER
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for index, (key, child) in enumerate(value.items()):
            if index >= MAX_PAYLOAD_ITEMS:
                result["_truncated"] = True
                break
            if not isinstance(key, str):
                continue
            if _secret_key(key):
                continue
            result[redact_text(key)] = _redact_payload(child, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [
            _redact_payload(child, depth + 1)
            for child in value[:MAX_PAYLOAD_ITEMS]
        ]
    if isinstance(value, str):
        return redact_text(value)[:MAX_METADATA_TEXT]
    if type(value) in (int, bool) or value is None:
        return value
    if type(value) is float:
        return value if math.isfinite(value) else "[NONFINITE]"
    return f"[UNSUPPORTED:{type(value).__name__}]"


def redact_payload(payload: object) -> str:
    safe_json = json.dumps(
        _redact_payload(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    if len(safe_json.encode("utf-8")) > MAX_DEAD_LETTER_BYTES:
        return _OVERSIZE_MARKER
    return safe_json


@dataclass(frozen=True)
class EvidenceItem:
    id: str
    source_type: EvidenceSourceType
    provider: str
    observed_at: datetime
    ingested_at: datetime
    asset: str
    direction_bias: Decimal
    confidence: Decimal
    auth_mode: AuthMode
    payload_ref: str
    redacted_meta: RedactedMetadata

    def __post_init__(self) -> None:
        for name, value, maximum in (
            ("id", self.id, 256),
            ("provider", self.provider, 128),
            ("asset", self.asset, 32),
            ("payload_ref", self.payload_ref, 2048),
        ):
            if not isinstance(value, str):
                raise TypeError(f"Evidence {name} must be a string")
            normalized = redact_text(value).strip()
            if not normalized or len(normalized) > maximum:
                raise ValueError(f"Evidence {name} must contain 1-{maximum} characters")
            object.__setattr__(self, name, normalized)
        if not isinstance(self.source_type, EvidenceSourceType):
            raise TypeError("Evidence source_type must be an EvidenceSourceType")
        if not isinstance(self.auth_mode, AuthMode):
            raise TypeError("Evidence auth_mode must be an AuthMode")
        for name, timestamp in (
            ("observed_at", self.observed_at),
            ("ingested_at", self.ingested_at),
        ):
            if not isinstance(timestamp, datetime):
                raise TypeError(f"Evidence {name} must be a datetime")
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise ValueError(f"Evidence {name} must be timezone-aware")
            object.__setattr__(self, name, timestamp.astimezone(UTC))
        if self.ingested_at < self.observed_at:
            raise ValueError("Evidence ingested_at cannot precede observed_at")
        if not isinstance(self.direction_bias, Decimal):
            raise TypeError("Evidence direction_bias must be a Decimal")
        if not self.direction_bias.is_finite() or not Decimal(-1) <= self.direction_bias <= Decimal(1):
            raise ValueError("Evidence direction_bias must be finite and between -1 and 1")
        if not isinstance(self.confidence, Decimal):
            raise TypeError("Evidence confidence must be a Decimal")
        if not self.confidence.is_finite() or not Decimal(0) <= self.confidence <= Decimal(1):
            raise ValueError("Evidence confidence must be finite and between 0 and 1")
        normalized_asset = self.asset.upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9._:-]{0,31}", normalized_asset):
            raise ValueError("Evidence asset contains unsupported characters")
        object.__setattr__(self, "asset", normalized_asset)
        object.__setattr__(self, "redacted_meta", redact_metadata(self.redacted_meta))

    def to_record(self) -> dict[str, object]:
        return {
            "id": redact_text(self.id),
            "source_type": self.source_type.value,
            "provider": redact_text(self.provider),
            "observed_at": self.observed_at.isoformat(),
            "ingested_at": self.ingested_at.isoformat(),
            "asset": self.asset,
            "direction_bias": str(self.direction_bias),
            "confidence": str(self.confidence),
            "auth_mode": self.auth_mode.value,
            "payload_ref": redact_text(self.payload_ref),
            "redacted_meta": dict(self.redacted_meta),
        }

