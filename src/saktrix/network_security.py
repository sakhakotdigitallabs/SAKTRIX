from __future__ import annotations

from urllib.parse import urlsplit


def require_secure_origin(
    value: str,
    *,
    schemes: frozenset[str],
    name: str,
) -> str:
    if not isinstance(value, str) or not value or any(
        character.isspace() or ord(character) < 32 for character in value
    ):
        raise ValueError(f"{name} must be a valid secure origin")
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"{name} must be a valid secure origin") from exc
    if (
        parsed.scheme.casefold() not in schemes
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65535)
    ):
        allowed = " or ".join(sorted(schemes))
        raise ValueError(
            f"{name} must use {allowed} without credentials, path, query, or fragment"
        )
    return f"{parsed.scheme.casefold()}://{parsed.netloc}".rstrip("/")
