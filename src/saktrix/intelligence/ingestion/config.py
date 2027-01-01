from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from ..evidence import AuthMode, EvidenceSourceType


class ProviderAvailabilityStatus(StrEnum):
    DISABLED = "disabled"
    UNCONFIGURED = "unconfigured"
    READY = "ready"


@dataclass(frozen=True)
class ProviderAvailability:
    provider_id: str
    status: ProviderAvailabilityStatus
    missing_settings: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProviderRequirement:
    provider_id: str
    source_type: EvidenceSourceType
    enabled_flag: str
    auth_mode: AuthMode
    credential_names: tuple[str, ...] = ()
    required_settings: tuple[str, ...] = ()
    required_true_flags: tuple[str, ...] = ()
    poll_interval_seconds: float = 60
    minimum_interval_seconds: float = 1
    failure_threshold: int = 3
    backoff_base_seconds: float = 1
    backoff_max_seconds: float = 60
    circuit_reset_seconds: float = 60

    def __post_init__(self) -> None:
        if not self.provider_id or not self.enabled_flag:
            raise ValueError("Provider requirements need an ID and feature flag")
        for name, value in (
            ("poll_interval_seconds", self.poll_interval_seconds),
            ("minimum_interval_seconds", self.minimum_interval_seconds),
            ("backoff_base_seconds", self.backoff_base_seconds),
            ("backoff_max_seconds", self.backoff_max_seconds),
            ("circuit_reset_seconds", self.circuit_reset_seconds),
        ):
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if self.failure_threshold <= 0:
            raise ValueError("failure_threshold must be positive")
        if self.backoff_max_seconds < self.backoff_base_seconds:
            raise ValueError("backoff_max_seconds must not be less than its base")

    def resolve(
        self,
        environment: Mapping[str, str],
        *,
        adapter_registered: bool,
        credential_presence: Mapping[str, bool] | None = None,
    ) -> ProviderAvailability:
        flag_value = environment.get(self.enabled_flag, "false").strip().casefold()
        if flag_value not in {"true", "false", "1", "0"}:
            raise ValueError(f"{self.enabled_flag} must be true or false")
        if flag_value not in {"true", "1"}:
            return ProviderAvailability(self.provider_id, ProviderAvailabilityStatus.DISABLED)

        presence = credential_presence or {}
        missing_credentials = tuple(
            name
            for name in self.credential_names
            if not presence.get(name, False)
        )
        missing_settings = tuple(
            name
            for name in self.required_settings
            if not environment.get(name, "").strip()
        )
        missing = missing_credentials + missing_settings
        invalid_flags: list[str] = []
        for name in self.required_true_flags:
            value = environment.get(name, "false").strip().casefold()
            if value not in {"true", "false", "1", "0"}:
                raise ValueError(f"{name} must be true or false")
            if value not in {"true", "1"}:
                invalid_flags.append(name)
        missing += tuple(invalid_flags)
        if not adapter_registered:
            missing += ("provider adapter",)
        if missing:
            return ProviderAvailability(
                self.provider_id,
                ProviderAvailabilityStatus.UNCONFIGURED,
                missing,
            )
        return ProviderAvailability(self.provider_id, ProviderAvailabilityStatus.READY)


PROVIDER_REQUIREMENTS: Mapping[str, ProviderRequirement] = MappingProxyType({
    "telegram": ProviderRequirement(
        "telegram",
        EvidenceSourceType.TELEGRAM,
        "SAKTRIX_TELEGRAM_INGESTION_ENABLED",
        AuthMode.BOT_TOKEN,
        credential_names=("TELEGRAM_BOT_TOKEN",),
        required_settings=("TELEGRAM_ALLOWED_CHAT_IDS",),
        poll_interval_seconds=10,
        minimum_interval_seconds=1,
    ),
    "x": ProviderRequirement(
        "x",
        EvidenceSourceType.X,
        "SAKTRIX_X_INGESTION_ENABLED",
        AuthMode.OAUTH2,
        credential_names=("X_BEARER_TOKEN",),
        required_settings=("X_ALLOWED_ACCOUNTS",),
        poll_interval_seconds=30,
        minimum_interval_seconds=5,
    ),
    "reddit": ProviderRequirement(
        "reddit",
        EvidenceSourceType.REDDIT,
        "SAKTRIX_REDDIT_INGESTION_ENABLED",
        AuthMode.OAUTH2,
        credential_names=("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET"),
        required_settings=("REDDIT_USER_AGENT", "REDDIT_SUBREDDITS"),
        poll_interval_seconds=60,
        minimum_interval_seconds=10,
    ),
    "glassnode": ProviderRequirement(
        "glassnode",
        EvidenceSourceType.ONCHAIN,
        "SAKTRIX_GLASSNODE_INGESTION_ENABLED",
        AuthMode.LICENSED_API,
        credential_names=("GLASSNODE_API_KEY",),
        required_true_flags=("SAKTRIX_ONCHAIN_LICENSE_ACKNOWLEDGED",),
        poll_interval_seconds=300,
        minimum_interval_seconds=30,
    ),
    "nansen": ProviderRequirement(
        "nansen",
        EvidenceSourceType.WHALE,
        "SAKTRIX_NANSEN_INGESTION_ENABLED",
        AuthMode.LICENSED_API,
        credential_names=("NANSEN_API_KEY",),
        required_true_flags=("SAKTRIX_ONCHAIN_LICENSE_ACKNOWLEDGED",),
        poll_interval_seconds=300,
        minimum_interval_seconds=30,
    ),
    "cryptoquant": ProviderRequirement(
        "cryptoquant",
        EvidenceSourceType.ONCHAIN,
        "SAKTRIX_CRYPTOQUANT_INGESTION_ENABLED",
        AuthMode.LICENSED_API,
        credential_names=("CRYPTOQUANT_API_KEY",),
        required_true_flags=("SAKTRIX_ONCHAIN_LICENSE_ACKNOWLEDGED",),
        poll_interval_seconds=300,
        minimum_interval_seconds=30,
    ),
    "coinglass": ProviderRequirement(
        "coinglass",
        EvidenceSourceType.ONCHAIN,
        "SAKTRIX_COINGLASS_INGESTION_ENABLED",
        AuthMode.LICENSED_API,
        credential_names=("COINGLASS_API_KEY",),
        required_true_flags=("SAKTRIX_ONCHAIN_LICENSE_ACKNOWLEDGED",),
        poll_interval_seconds=300,
        minimum_interval_seconds=30,
    ),
    "global_news": ProviderRequirement(
        "global_news",
        EvidenceSourceType.NEWS,
        "SAKTRIX_GLOBAL_NEWS_INGESTION_ENABLED",
        AuthMode.PUBLIC,
        poll_interval_seconds=300,
        minimum_interval_seconds=60,
    ),
    "macro_research": ProviderRequirement(
        "macro_research",
        EvidenceSourceType.MACRO,
        "SAKTRIX_MACRO_INGESTION_ENABLED",
        AuthMode.PUBLIC,
        poll_interval_seconds=300,
        minimum_interval_seconds=60,
    ),
    "binance_spot": ProviderRequirement(
        "binance_spot",
        EvidenceSourceType.SPOT_MARKET,
        "SAKTRIX_BINANCE_SPOT_INGESTION_ENABLED",
        AuthMode.PUBLIC,
        poll_interval_seconds=10,
        minimum_interval_seconds=1,
    ),
    "cross_exchange_spot": ProviderRequirement(
        "cross_exchange_spot",
        EvidenceSourceType.CROSS_EXCHANGE_SPOT,
        "SAKTRIX_CROSS_EXCHANGE_SPOT_INGESTION_ENABLED",
        AuthMode.PUBLIC,
        poll_interval_seconds=10,
        minimum_interval_seconds=1,
    ),
    "second_spot_venue": ProviderRequirement(
        "second_spot_venue",
        EvidenceSourceType.SPOT_MARKET,
        "SAKTRIX_SECOND_SPOT_VENUE_ENABLED",
        AuthMode.PUBLIC,
        required_settings=(
            "SAKTRIX_SECOND_SPOT_VENUE_ID",
            "SAKTRIX_SECOND_SPOT_VENUE_BASE_URL",
        ),
        poll_interval_seconds=10,
        minimum_interval_seconds=1,
    ),
})


def resolve_provider_availability(
    provider_id: str,
    *,
    environment: Mapping[str, str] | None = None,
    adapter_registered: bool = False,
    credential_presence: Mapping[str, bool] | None = None,
) -> ProviderAvailability:
    try:
        requirement = PROVIDER_REQUIREMENTS[provider_id]
    except KeyError as exc:
        raise ValueError(f"Unknown intelligence provider: {provider_id}") from exc
    return requirement.resolve(
        os.environ if environment is None else environment,
        adapter_registered=adapter_registered,
        credential_presence=credential_presence,
    )
