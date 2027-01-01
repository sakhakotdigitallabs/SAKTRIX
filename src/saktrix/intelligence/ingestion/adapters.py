from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol
from urllib.parse import urlsplit

from ..connectors.binance_public import (
    BinancePublicConnector,
    parse_depth_payload,
)
from ..connectors.macro import MacroFeedConnector
from ..connectors.news import RSSNewsConnector
from ..evidence import AuthMode, EvidenceItem, EvidenceSourceType
from ..models import NewsArticle
from .config import (
    PROVIDER_REQUIREMENTS,
    ProviderAvailability,
    ProviderAvailabilityStatus,
    ProviderRequirement,
)
from .spot import MarketType, SpotVenueSnapshot, compare_spot_venues
from .worker import ProviderNotConfiguredError

EvidenceFetcher = Callable[[], Awaitable[Sequence[object]]]
EvidenceNormalizer = Callable[[object, datetime], EvidenceItem]
SpotSnapshotFetcher = Callable[[str, str], Awaitable[SpotVenueSnapshot]]


class CredentialGatedEvidenceAdapter:
    """Inject a licensed/authorized client only after provider configuration is valid."""

    def __init__(
        self,
        requirement: ProviderRequirement,
        *,
        environment: Mapping[str, str] | None = None,
        credential_presence: Mapping[str, bool] | None = None,
        fetcher: EvidenceFetcher | None = None,
        normalizer: EvidenceNormalizer | None = None,
    ) -> None:
        env = os.environ if environment is None else environment
        self.provider_id = requirement.provider_id
        self.source_type = requirement.source_type
        self._requirement = requirement
        self._fetcher = fetcher
        self._normalizer = normalizer
        self.availability = requirement.resolve(
            env,
            adapter_registered=fetcher is not None and normalizer is not None,
            credential_presence=credential_presence,
        )

    async def fetch(self) -> Sequence[object]:
        if self.availability.status != ProviderAvailabilityStatus.READY:
            missing = self.availability.missing_settings or (
                "provider feature flag is disabled",
            )
            raise ProviderNotConfiguredError(missing)
        if self._fetcher is None:
            raise ProviderNotConfiguredError(("provider adapter",))
        return await self._fetcher()

    def normalize(self, payload: object, ingested_at: datetime) -> EvidenceItem:
        if self._normalizer is None:
            raise ProviderNotConfiguredError(("provider normalizer",))
        item = self._normalizer(payload, ingested_at)
        if not isinstance(item, EvidenceItem):
            raise TypeError("Provider normalizer must return an EvidenceItem")
        if (
            item.provider != self.provider_id
            or item.source_type != self.source_type
            or item.auth_mode != self._requirement.auth_mode
        ):
            raise ValueError("Normalized evidence does not match provider contract")
        return item


class TelegramEvidenceAdapter(CredentialGatedEvidenceAdapter):
    def __init__(
        self,
        *,
        environment: Mapping[str, str] | None = None,
        credential_presence: Mapping[str, bool] | None = None,
        fetcher: EvidenceFetcher | None = None,
        normalizer: EvidenceNormalizer | None = None,
    ) -> None:
        super().__init__(
            PROVIDER_REQUIREMENTS["telegram"],
            environment=environment,
            credential_presence=credential_presence,
            fetcher=fetcher,
            normalizer=normalizer,
        )


class XEvidenceAdapter(CredentialGatedEvidenceAdapter):
    def __init__(
        self,
        *,
        environment: Mapping[str, str] | None = None,
        credential_presence: Mapping[str, bool] | None = None,
        fetcher: EvidenceFetcher | None = None,
        normalizer: EvidenceNormalizer | None = None,
    ) -> None:
        super().__init__(
            PROVIDER_REQUIREMENTS["x"],
            environment=environment,
            credential_presence=credential_presence,
            fetcher=fetcher,
            normalizer=normalizer,
        )


class RedditEvidenceAdapter(CredentialGatedEvidenceAdapter):
    def __init__(
        self,
        *,
        environment: Mapping[str, str] | None = None,
        credential_presence: Mapping[str, bool] | None = None,
        fetcher: EvidenceFetcher | None = None,
        normalizer: EvidenceNormalizer | None = None,
    ) -> None:
        super().__init__(
            PROVIDER_REQUIREMENTS["reddit"],
            environment=environment,
            credential_presence=credential_presence,
            fetcher=fetcher,
            normalizer=normalizer,
        )


class LicensedOnChainEvidenceAdapter(CredentialGatedEvidenceAdapter):
    def __init__(
        self,
        provider_id: str,
        *,
        environment: Mapping[str, str] | None = None,
        credential_presence: Mapping[str, bool] | None = None,
        fetcher: EvidenceFetcher | None = None,
        normalizer: EvidenceNormalizer | None = None,
    ) -> None:
        if provider_id not in {"glassnode", "nansen", "cryptoquant", "coinglass"}:
            raise ValueError("Unsupported licensed on-chain provider")
        super().__init__(
            PROVIDER_REQUIREMENTS[provider_id],
            environment=environment,
            credential_presence=credential_presence,
            fetcher=fetcher,
            normalizer=normalizer,
        )


class RSSNewsEvidenceAdapter:
    provider_id = "global_news"
    source_type = EvidenceSourceType.NEWS

    def __init__(
        self,
        connector: RSSNewsConnector | None = None,
        sources: Sequence[str] | None = None,
    ) -> None:
        self.connector = connector or RSSNewsConnector()
        self.sources = tuple(
            ("Federal Reserve", "Cointelegraph") if sources is None else sources
        )

    async def fetch(self) -> Sequence[object]:
        articles: list[NewsArticle] = []
        for source in self.sources:
            if not self.connector.health(source).available:
                required = (
                    ("SAKTRIX_SEC_USER_AGENT",)
                    if source == "SEC"
                    else (f"{source} RSS configuration",)
                )
                raise ProviderNotConfiguredError(required)
            articles.extend(await self.connector.fetch(source))
        return articles

    def normalize(self, payload: object, ingested_at: datetime) -> EvidenceItem:
        return _article_evidence(payload, ingested_at, EvidenceSourceType.NEWS)


class MacroResearchEvidenceAdapter:
    provider_id = "macro_research"
    source_type = EvidenceSourceType.MACRO

    def __init__(self, connector: MacroFeedConnector | None = None) -> None:
        self.connector = connector or MacroFeedConnector()

    async def fetch(self) -> Sequence[object]:
        return await self.connector.fetch()

    def normalize(self, payload: object, ingested_at: datetime) -> EvidenceItem:
        return _article_evidence(payload, ingested_at, EvidenceSourceType.MACRO)


class SpotVenueProvider(Protocol):
    provider_id: str

    async def snapshot(self, symbol: str) -> SpotVenueSnapshot: ...


class ConfiguredPublicSpotVenueProvider:
    """Second-venue public Spot seam; an actual transport must be injected explicitly."""

    def __init__(
        self,
        *,
        environment: Mapping[str, str] | None = None,
        fetcher: SpotSnapshotFetcher | None = None,
    ) -> None:
        env = os.environ if environment is None else environment
        self.provider_id = env.get(
            "SAKTRIX_SECOND_SPOT_VENUE_ID",
            "second_spot_venue",
        ).strip() or "second_spot_venue"
        self.base_url = env.get("SAKTRIX_SECOND_SPOT_VENUE_BASE_URL", "").strip()
        self._fetcher = fetcher
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", self.provider_id):
            raise ValueError("Second Spot venue ID contains unsupported characters")
        if self.provider_id.casefold() == "binance":
            raise ValueError("Second Spot venue must be distinct from Binance")
        if self.base_url:
            parsed = urlsplit(self.base_url)
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("Second Spot venue requires an HTTPS origin without credentials")
            if parsed.hostname.casefold() in {
                "api.binance.com",
                "testnet.binance.vision",
            }:
                raise ValueError("Second Spot venue endpoint must not be a Binance endpoint")
        self.availability: ProviderAvailability = PROVIDER_REQUIREMENTS[
            "second_spot_venue"
        ].resolve(env, adapter_registered=fetcher is not None)

    async def snapshot(self, symbol: str) -> SpotVenueSnapshot:
        if self.availability.status != ProviderAvailabilityStatus.READY:
            missing = self.availability.missing_settings or (
                "provider feature flag is disabled",
            )
            raise ProviderNotConfiguredError(missing)
        if self._fetcher is None:
            raise ProviderNotConfiguredError(("provider adapter",))
        snapshot = await self._fetcher(self.base_url, symbol.upper())
        if not isinstance(snapshot, SpotVenueSnapshot):
            raise TypeError("Second Spot venue transport must return a SpotVenueSnapshot")
        if snapshot.provider != self.provider_id or snapshot.symbol != symbol.upper():
            raise ValueError("Second Spot venue snapshot identity does not match configuration")
        if snapshot.market_type != MarketType.SPOT:
            raise ValueError("Second Spot venue transport returned a non-Spot snapshot")
        return snapshot


class BinanceSpotVenueProvider:
    """Public Binance Spot depth source; it has no trading or authenticated methods."""

    provider_id = "binance"

    def __init__(
        self,
        connector: BinancePublicConnector | None = None,
        *,
        depth_limit: int = 100,
    ) -> None:
        if depth_limit not in (5, 10, 20, 50, 100, 500, 1000):
            raise ValueError("Unsupported Binance Spot depth limit")
        self.connector = connector or BinancePublicConnector()
        self.depth_limit = depth_limit

    async def snapshot(self, symbol: str) -> SpotVenueSnapshot:
        payload = await self.connector.depth_snapshot(symbol, limit=self.depth_limit)
        _update_id, bids, asks = parse_depth_payload(payload)
        return SpotVenueSnapshot(
            provider=self.provider_id,
            symbol=symbol,
            market_type=MarketType.SPOT,
            observed_at=datetime.now(UTC),
            bids=tuple(
                (Decimal(str(level[0])), Decimal(str(level[1])))
                for level in bids
            ),
            asks=tuple(
                (Decimal(str(level[0])), Decimal(str(level[1])))
                for level in asks
            ),
        )


class CrossExchangeSpotEvidenceAdapter:
    provider_id = "cross_exchange_spot"
    source_type = EvidenceSourceType.CROSS_EXCHANGE_SPOT

    def __init__(
        self,
        providers: Sequence[SpotVenueProvider],
        symbol: str,
        *,
        maximum_age_seconds: float = 5,
    ) -> None:
        if len(providers) < 2:
            raise ValueError("Cross-exchange Spot requires at least two venue adapters")
        if len({item.provider_id.casefold() for item in providers}) != len(providers):
            raise ValueError("Cross-exchange Spot requires distinct venue adapters")
        if not symbol:
            raise ValueError("Cross-exchange Spot requires a symbol")
        self.providers = tuple(providers)
        self.symbol = symbol.upper()
        self.maximum_age_seconds = maximum_age_seconds

    async def fetch(self) -> Sequence[object]:
        snapshots = await asyncio.gather(
            *(provider.snapshot(self.symbol) for provider in self.providers)
        )
        return [snapshots]

    def normalize(self, payload: object, ingested_at: datetime) -> EvidenceItem:
        if not isinstance(payload, (list, tuple)) or not all(
            isinstance(item, SpotVenueSnapshot) for item in payload
        ):
            raise TypeError("Cross-exchange adapter requires SpotVenueSnapshot payloads")
        comparison = compare_spot_venues(
            payload,
            ingested_at=ingested_at,
            maximum_age_seconds=self.maximum_age_seconds,
        )
        return comparison.evidence


def _article_evidence(
    payload: object,
    ingested_at: datetime,
    source_type: EvidenceSourceType,
) -> EvidenceItem:
    if not isinstance(payload, NewsArticle):
        raise TypeError("RSS evidence adapter requires a NewsArticle")
    asset = payload.assets[0] if payload.assets else "GLOBAL"
    return EvidenceItem(
        id=payload.event_id,
        source_type=source_type,
        provider=payload.source,
        observed_at=payload.published_at,
        ingested_at=ingested_at,
        asset=asset,
        direction_bias=Decimal(0),
        confidence=Decimal(0),
        auth_mode=AuthMode.PUBLIC,
        payload_ref=f"news-article://{payload.event_id}",
        redacted_meta={
            "headline": payload.headline,
            "url": payload.url,
            "summary": payload.summary,
            "category": payload.category,
            "asset_count": len(payload.assets),
            "interpretation": "Source-reported news; no directional sentiment inferred.",
        },
    )
