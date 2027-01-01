from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from saktrix.intelligence.evidence import (
    AuthMode,
    EvidenceItem,
    EvidenceSourceType,
)
from saktrix.intelligence.ingestion.adapters import (
    ConfiguredPublicSpotVenueProvider,
    LicensedOnChainEvidenceAdapter,
    RedditEvidenceAdapter,
    TelegramEvidenceAdapter,
    XEvidenceAdapter,
)
from saktrix.intelligence.ingestion.config import (
    PROVIDER_REQUIREMENTS,
    ProviderAvailabilityStatus,
    ProviderRequirement,
    resolve_provider_availability,
)
from saktrix.intelligence.ingestion.spot import (
    MarketType,
    SpotVenueSnapshot,
    compare_spot_venues,
)
from saktrix.intelligence.ingestion.worker import (
    IngestionStatus,
    ProviderIngestionWorker,
    ProviderNotConfiguredError,
)
from saktrix.intelligence.persistence import IntelligenceStoreWriter

NOW = datetime(2026, 12, 30, 8, tzinfo=UTC)


def evidence_item(
    *,
    item_id: str = "item-1",
    provider: str = "test_news",
    source_type: EvidenceSourceType = EvidenceSourceType.NEWS,
    metadata: dict[str, object] | None = None,
    payload_ref: str = "news://item-1",
    observed_at: datetime = NOW,
    ingested_at: datetime = NOW,
) -> EvidenceItem:
    return EvidenceItem(
        id=item_id,
        source_type=source_type,
        provider=provider,
        observed_at=observed_at,
        ingested_at=ingested_at,
        asset="BTC",
        direction_bias=Decimal(0),
        confidence=Decimal(0),
        auth_mode=AuthMode.PUBLIC,
        payload_ref=payload_ref,
        redacted_meta=metadata or {},
    )


def test_intelligence_writer_async_close_is_idempotent(tmp_path):
    writer = IntelligenceStoreWriter(tmp_path / "writer-close.db")
    assert writer.recent_evidence().result(timeout=5) == []

    first_close = writer.close_async()
    assert writer.close_async() is first_close
    first_close.result(timeout=5)


class StubAdapter:
    provider_id = "test_news"
    source_type = EvidenceSourceType.NEWS

    def __init__(self, failures: int = 0, payloads: tuple[object, ...] = ()) -> None:
        self.failures = failures
        self.payloads = payloads
        self.calls = 0

    async def fetch(self) -> tuple[object, ...]:
        self.calls += 1
        if self.failures:
            self.failures -= 1
            raise OSError("request failed with api_key=SHOULD_NOT_ESCAPE")
        return self.payloads

    def normalize(self, payload: object, ingested_at: datetime) -> EvidenceItem:
        if not isinstance(payload, EvidenceItem):
            raise TypeError("malformed payload token=MALFORMED_SECRET")
        return replace(payload, ingested_at=ingested_at)


class TelegramAdapter(StubAdapter):
    provider_id = "telegram"
    source_type = EvidenceSourceType.TELEGRAM


def test_evidence_item_rejects_invalid_schema_values():
    with pytest.raises(ValueError, match="direction_bias"):
        replace(evidence_item(), direction_bias=Decimal("1.01"))
    with pytest.raises(ValueError, match="confidence"):
        replace(evidence_item(), confidence=Decimal("NaN"))
    with pytest.raises(ValueError, match="timezone-aware"):
        replace(evidence_item(), observed_at=datetime(2026, 12, 30, 8))
    with pytest.raises(TypeError, match="source_type"):
        replace(evidence_item(), source_type="news")


def test_provider_configuration_is_disabled_or_unconfigured_fail_closed(tmp_path):
    requirement = PROVIDER_REQUIREMENTS["telegram"]
    disabled = requirement.resolve({}, adapter_registered=False)
    assert disabled.status == ProviderAvailabilityStatus.DISABLED

    enabled_without_credentials = requirement.resolve(
        {"SAKTRIX_TELEGRAM_INGESTION_ENABLED": "true"},
        adapter_registered=True,
    )
    assert enabled_without_credentials.status == ProviderAvailabilityStatus.UNCONFIGURED
    assert "TELEGRAM_BOT_TOKEN" in enabled_without_credentials.missing_settings
    assert "TELEGRAM_ALLOWED_CHAT_IDS" in enabled_without_credentials.missing_settings

    adapter = TelegramAdapter()
    writer = IntelligenceStoreWriter(tmp_path / "provider-state.db")
    try:
        disabled_worker = ProviderIngestionWorker(
            requirement,
            adapter,
            writer,
            environment={},
        )
        unconfigured_worker = ProviderIngestionWorker(
            requirement,
            adapter,
            writer,
            environment={"SAKTRIX_TELEGRAM_INGESTION_ENABLED": "true"},
        )
        assert asyncio.run(disabled_worker.ingest_once()).status == IngestionStatus.DISABLED
        assert (
            asyncio.run(unconfigured_worker.ingest_once()).status
            == IngestionStatus.UNCONFIGURED
        )
        assert adapter.calls == 0
    finally:
        writer.close()


def test_enabled_provider_requires_credentials_and_registered_adapter():
    result = resolve_provider_availability(
        "x",
        environment={
            "SAKTRIX_X_INGESTION_ENABLED": "true",
            "X_ALLOWED_ACCOUNTS": "verified_account",
        },
        adapter_registered=False,
    )
    assert result.status == ProviderAvailabilityStatus.UNCONFIGURED
    assert "X_BEARER_TOKEN" in result.missing_settings
    assert "provider adapter" in result.missing_settings


def test_authorized_provider_seams_fail_closed_without_credentials():
    adapters = (
        TelegramEvidenceAdapter(
            environment={"SAKTRIX_TELEGRAM_INGESTION_ENABLED": "true"}
        ),
        XEvidenceAdapter(environment={"SAKTRIX_X_INGESTION_ENABLED": "true"}),
        RedditEvidenceAdapter(
            environment={"SAKTRIX_REDDIT_INGESTION_ENABLED": "true"}
        ),
        LicensedOnChainEvidenceAdapter(
            "glassnode",
            environment={"SAKTRIX_GLASSNODE_INGESTION_ENABLED": "true"},
        ),
        LicensedOnChainEvidenceAdapter(
            "nansen",
            environment={"SAKTRIX_NANSEN_INGESTION_ENABLED": "true"},
        ),
    )
    for adapter in adapters:
        assert adapter.availability.status == ProviderAvailabilityStatus.UNCONFIGURED
        with pytest.raises(ProviderNotConfiguredError):
            asyncio.run(adapter.fetch())

    disabled = TelegramEvidenceAdapter(environment={})
    assert disabled.availability.status == ProviderAvailabilityStatus.DISABLED
    with pytest.raises(ProviderNotConfiguredError):
        asyncio.run(disabled.fetch())


def test_second_spot_venue_is_disabled_unconfigured_and_endpoint_validated():
    disabled = ConfiguredPublicSpotVenueProvider(environment={})
    assert disabled.availability.status == ProviderAvailabilityStatus.DISABLED
    with pytest.raises(ProviderNotConfiguredError):
        asyncio.run(disabled.snapshot("BTCUSDT"))

    unconfigured = ConfiguredPublicSpotVenueProvider(environment={
        "SAKTRIX_SECOND_SPOT_VENUE_ENABLED": "true",
    })
    assert unconfigured.availability.status == ProviderAvailabilityStatus.UNCONFIGURED
    assert "SAKTRIX_SECOND_SPOT_VENUE_BASE_URL" in (
        unconfigured.availability.missing_settings
    )
    with pytest.raises(ValueError, match="must not be a Binance endpoint"):
        ConfiguredPublicSpotVenueProvider(environment={
            "SAKTRIX_SECOND_SPOT_VENUE_ENABLED": "true",
            "SAKTRIX_SECOND_SPOT_VENUE_ID": "other_venue",
            "SAKTRIX_SECOND_SPOT_VENUE_BASE_URL": "https://api.binance.com",
        })


def test_provider_availability_never_exposes_configured_credentials():
    credential = "TEST_CREDENTIAL_VALUE"
    environment_only = resolve_provider_availability(
        "x",
        environment={
            "SAKTRIX_X_INGESTION_ENABLED": "true",
            "X_BEARER_TOKEN": credential,
            "X_ALLOWED_ACCOUNTS": "verified_account",
        },
        adapter_registered=True,
    )
    assert environment_only.status == ProviderAvailabilityStatus.UNCONFIGURED
    result = resolve_provider_availability(
        "x",
        environment={
            "SAKTRIX_X_INGESTION_ENABLED": "true",
            "X_BEARER_TOKEN": credential,
            "X_ALLOWED_ACCOUNTS": "verified_account",
        },
        adapter_registered=True,
        credential_presence={"X_BEARER_TOKEN": True},
    )
    assert result.status == ProviderAvailabilityStatus.READY
    assert credential not in repr(result)


def test_evidence_and_dead_letter_storage_redact_secrets_and_deduplicate(tmp_path):
    path = tmp_path / "evidence.db"
    item = evidence_item(
        metadata={
            "authorization": "Bearer META_HEADER_SECRET",
            "api_key": "META_API_SECRET",
            "cookie": "session=META_COOKIE_SECRET",
            "message": "Authorization: Bearer META_INLINE_SECRET",
            "url": "https://example.test/?access_token=META_URL_SECRET",
            "category": "market research",
        },
        payload_ref="object://item?api_key=REF_API_SECRET",
    )
    writer = IntelligenceStoreWriter(path)
    try:
        assert writer.append_evidence(item).result(timeout=5)
        assert not writer.append_evidence(item).result(timeout=5)
        assert len(writer.recent_evidence().result(timeout=5)) == 1
        writer.append_dead_letter(
            "test_news",
            {
                "headers": {
                    "Authorization": "Bearer DEAD_HEADER_SECRET",
                    "Cookie": "session=DEAD_COOKIE_SECRET",
                },
                "api_key": "DEAD_API_SECRET",
                "body": "token=DEAD_TEXT_SECRET",
            },
            "ValueError",
        ).result(timeout=5)
        assert len(writer.recent_dead_letters().result(timeout=5)) == 1
    finally:
        writer.close()

    with sqlite3.connect(path) as connection:
        persisted_text = " ".join(
            str(value)
            for row in connection.execute(
                "SELECT record_json FROM evidence_items"
            ).fetchall()
            for value in row
        )
        persisted_text += " ".join(
            str(value)
            for row in connection.execute(
                "SELECT payload_json FROM intelligence_dead_letters"
            ).fetchall()
            for value in row
        )
    for secret in (
        "META_HEADER_SECRET",
        "META_API_SECRET",
        "META_COOKIE_SECRET",
        "META_INLINE_SECRET",
        "META_URL_SECRET",
        "REF_API_SECRET",
        "DEAD_HEADER_SECRET",
        "DEAD_COOKIE_SECRET",
        "DEAD_API_SECRET",
        "DEAD_TEXT_SECRET",
    ):
        assert secret not in persisted_text
    assert "category" in persisted_text


def test_worker_dead_letters_malformed_provider_payloads(tmp_path):
    requirement = ProviderRequirement(
        provider_id="test_news",
        source_type=EvidenceSourceType.NEWS,
        enabled_flag="TEST_NEWS_ENABLED",
        auth_mode=AuthMode.PUBLIC,
    )
    adapter = StubAdapter(payloads=({"raw": "token=DO_NOT_STORE"},))
    writer = IntelligenceStoreWriter(tmp_path / "dead-letter.db")
    worker = ProviderIngestionWorker(
        requirement,
        adapter,
        writer,
        environment={"TEST_NEWS_ENABLED": "true"},
    )
    try:
        result = asyncio.run(worker.ingest_once())
        dead_letters = writer.recent_dead_letters().result(timeout=5)
        assert result.status == IngestionStatus.INGESTED
        assert result.dead_lettered == 1
        assert result.stored == 0
        assert dead_letters[0]["error_type"] == "TypeError"
        assert "DO_NOT_STORE" not in json.dumps(dead_letters)
    finally:
        writer.close()


def test_provider_circuit_breaker_trips_and_recovers(tmp_path):
    requirement = ProviderRequirement(
        provider_id="test_news",
        source_type=EvidenceSourceType.NEWS,
        enabled_flag="TEST_NEWS_ENABLED",
        auth_mode=AuthMode.PUBLIC,
        minimum_interval_seconds=0.5,
        failure_threshold=2,
        backoff_base_seconds=1,
        backoff_max_seconds=2,
        circuit_reset_seconds=5,
    )
    adapter = StubAdapter(failures=2)
    now = [0.0]
    writer = IntelligenceStoreWriter(tmp_path / "circuit.db")
    worker = ProviderIngestionWorker(
        requirement,
        adapter,
        writer,
        environment={"TEST_NEWS_ENABLED": "true"},
        monotonic=lambda: now[0],
        jitter=lambda _low, _high: 0,
    )
    try:
        first = asyncio.run(worker.ingest_once())
        assert first.status == IngestionStatus.FAILED
        assert first.retry_after_seconds == 1
        assert "SHOULD_NOT_ESCAPE" not in repr(first)

        now[0] = 1
        second = asyncio.run(worker.ingest_once())
        assert second.status == IngestionStatus.CIRCUIT_OPEN
        assert second.retry_after_seconds == 5

        now[0] = 5.9
        assert asyncio.run(worker.ingest_once()).status == IngestionStatus.CIRCUIT_OPEN

        now[0] = 6
        recovered = asyncio.run(worker.ingest_once())
        assert recovered.status == IngestionStatus.INGESTED
        assert adapter.calls == 3
    finally:
        writer.close()


def spot_snapshot(
    provider: str,
    bid: str,
    ask: str,
    *,
    market_type: MarketType = MarketType.SPOT,
) -> SpotVenueSnapshot:
    return SpotVenueSnapshot(
        provider=provider,
        symbol="BTCUSDT",
        market_type=market_type,
        observed_at=NOW,
        bids=((Decimal(bid), Decimal(2)),),
        asks=((Decimal(ask), Decimal(3)),),
    )


def test_cross_exchange_comparison_uses_fresh_spot_quotes_and_depth_only():
    comparison = compare_spot_venues(
        (spot_snapshot("venue_a", "99", "101"), spot_snapshot("venue_b", "100", "102")),
        ingested_at=NOW + timedelta(seconds=1),
    )
    assert comparison.symbol == "BTCUSDT"
    assert comparison.midpoint_spread_percent == Decimal(1)
    assert comparison.venues[0].bid_depth_quote == Decimal(198)
    assert comparison.evidence.source_type == EvidenceSourceType.CROSS_EXCHANGE_SPOT
    assert comparison.evidence.direction_bias == Decimal(0)
    assert comparison.evidence.confidence == Decimal(0)

    with pytest.raises(ValueError, match="Spot"):
        spot_snapshot("derivatives", "99", "101", market_type=MarketType.FUTURES)
