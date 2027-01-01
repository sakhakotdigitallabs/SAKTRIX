from __future__ import annotations

import asyncio
import sqlite3
from concurrent.futures import Future
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from saktrix.intelligence.agents import RESEARCH_AGENTS
from saktrix.intelligence.connectors.binance_public import BinancePublicConnector
from saktrix.intelligence.connectors.news import RSSNewsConnector
from saktrix.intelligence.connectors.optional_provider import optional_provider_health
from saktrix.intelligence.freshness import is_stale
from saktrix.intelligence.fusion.evidence_engine import EvidenceEngine
from saktrix.intelligence.ingestion.deduplicator import deduplicate_articles
from saktrix.intelligence.ingestion.normalizer import normalize_timestamp
from saktrix.intelligence.live_evidence import (
    build_market_direction_evidence,
    build_spot_flow_evidence,
)
from saktrix.intelligence.models import EvidenceEvent, NewsArticle, SourceTier
from saktrix.intelligence.orderflow.depth_analyzer import analyze_depth
from saktrix.intelligence.orderflow.trade_analyzer import (
    TradeFlowWindow,
    TradePrint,
    parse_aggregate_trade,
)
from saktrix.intelligence.persistence import IntelligenceStore, IntelligenceStoreWriter
from saktrix.intelligence.research.opportunity_scanner import (
    OpportunityResearch,
    rank_opportunities,
    review_opportunity,
)
from saktrix.intelligence.research.source_reliability import (
    can_independently_support_opportunity,
)
from saktrix.intelligence.whale.exchange_flows import summarize_exchange_flows
from saktrix.intelligence.whale.transfer_classifier import (
    TransferKind,
    TransferObservation,
    WalletLabel,
    classify_transfer,
)
from saktrix.intelligence.whale.wallet_tracker import WalletTracker

NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)


def _event(
    event_id: str,
    direction: int,
    *,
    tier: SourceTier = SourceTier.OFFICIAL,
    event_time: datetime = NOW,
) -> EvidenceEvent:
    return EvidenceEvent(
        event_id=event_id,
        source="unit-test",
        tier=tier,
        event_time=event_time,
        ingested_at=NOW,
        classification="spot_buying_pressure",
        assets=("BTC",),
        evidence={"direction": direction, "strength": 1.0, "window_seconds": 300},
        confidence_method="Test fixture",
    )


def test_timestamp_normalization_and_staleness():
    assert normalize_timestamp("2026-12-29T12:00:00Z") == NOW
    assert normalize_timestamp(1_798_560_000) == datetime.fromtimestamp(1_798_560_000, UTC)
    assert normalize_timestamp(1_798_560_000_000) == datetime.fromtimestamp(1_798_560_000, UTC)
    with pytest.raises(ValueError):
        normalize_timestamp("2026-12-29T12:00:00")
    with pytest.raises(ValueError):
        normalize_timestamp(float("nan"))
    assert is_stale(NOW - timedelta(seconds=20), 10, NOW)
    assert is_stale(NOW + timedelta(seconds=1), 10, NOW)
    assert not is_stale(NOW - timedelta(seconds=5), 10, NOW)


def test_aggregate_trades_distinguish_aggressor_and_deduplicate():
    buyer = parse_aggregate_trade({
        "s": "BTCUSDT", "a": 10, "p": "100", "q": "2", "T": 1000, "m": False
    })
    seller = parse_aggregate_trade({
        "s": "BTCUSDT", "a": 11, "p": "100", "q": "1", "T": 1001, "m": True
    })
    window = TradeFlowWindow(window_seconds=60)
    assert window.add(buyer, received_at=5)
    assert not window.add(buyer, received_at=5)
    assert window.add(seller, received_at=6)
    result = window.snapshot("BTCUSDT", now=6)
    assert result.buyer_quote_volume == Decimal(200)
    assert result.seller_quote_volume == Decimal(100)
    assert result.imbalance == Decimal(1) / Decimal(3)


def test_trade_flow_incremental_totals_follow_window_and_buffer_eviction():
    window = TradeFlowWindow(window_seconds=5, maximum_events=2)
    trades = (
        TradePrint("BTCUSDT", 1, Decimal(100), Decimal(1), 2000, False),
        TradePrint("BTCUSDT", 2, Decimal(100), Decimal(1), 3000, True),
        TradePrint("BTCUSDT", 3, Decimal(100), Decimal(1), 1000, False),
    )
    for received_at, trade in enumerate(trades, start=1):
        assert window.add(trade, received_at=received_at)
    current = window.snapshot("BTCUSDT", now=3)
    assert current.trade_count == 2
    assert current.buyer_quote_volume == Decimal(100)
    assert current.seller_quote_volume == Decimal(100)
    assert current.latest_trade_time_ms == 3000
    expired = window.snapshot("BTCUSDT", now=10)
    assert expired.trade_count == 0
    assert expired.buyer_quote_volume == Decimal(0)
    assert expired.seller_quote_volume == Decimal(0)
    assert expired.latest_trade_time_ms is None


def test_aggregate_trade_rejects_malformed_and_nonpositive_values():
    with pytest.raises(ValueError):
        parse_aggregate_trade({"s": "BTCUSDT", "a": 1, "p": "0", "q": "1", "T": 1, "m": False})
    with pytest.raises(ValueError):
        parse_aggregate_trade({"s": "BTCUSDT", "a": 1, "p": "1", "q": "1", "T": 1, "m": "false"})


def test_live_binance_flow_evidence_is_thresholded_fresh_and_interval_idempotent():
    window = TradeFlowWindow(window_seconds=300)
    event_time_ms = int(NOW.timestamp() * 1000)
    for trade_id in range(12):
        window.add(
            TradePrint(
                "BTCUSDT",
                trade_id,
                Decimal(100),
                Decimal(1),
                event_time_ms + trade_id,
                buyer_is_maker=trade_id >= 8,
            ),
            received_at=float(trade_id),
        )
    flow = window.snapshot("BTCUSDT", now=11)
    result = build_spot_flow_evidence("BTCUSDT", flow, now=NOW + timedelta(seconds=20))
    assert result.event is not None
    assert result.event.evidence["direction"] == 1
    assert result.event.evidence["trade_count"] == 12
    repeated = build_spot_flow_evidence("BTCUSDT", flow, now=NOW + timedelta(seconds=35))
    assert repeated.event is not None
    assert repeated.event.event_id == result.event.event_id


def test_live_binance_flow_evidence_rejects_low_sample_stale_and_balanced_data():
    event_time_ms = int(NOW.timestamp() * 1000)
    low_sample = TradeFlowWindow(window_seconds=300)
    for trade_id in range(9):
        low_sample.add(
            TradePrint("ETHUSDT", trade_id, Decimal(10), Decimal(1), event_time_ms, False),
            received_at=float(trade_id),
        )
    result = build_spot_flow_evidence(
        "ETHUSDT",
        low_sample.snapshot("ETHUSDT", now=8),
        now=NOW,
    )
    assert result.event is None
    assert "at least 10" in result.reason

    balanced = TradeFlowWindow(window_seconds=300)
    for trade_id in range(10):
        balanced.add(
            TradePrint(
                "ETHUSDT",
                trade_id,
                Decimal(10),
                Decimal(1),
                event_time_ms,
                buyer_is_maker=trade_id % 2 == 0,
            ),
            received_at=float(trade_id),
        )
    result = build_spot_flow_evidence(
        "ETHUSDT",
        balanced.snapshot("ETHUSDT", now=9),
        now=NOW,
    )
    assert result.event is None
    assert "imbalance" in result.reason

    stale = TradeFlowWindow(window_seconds=300)
    stale_time_ms = int((NOW - timedelta(minutes=10)).timestamp() * 1000)
    for trade_id in range(10):
        stale.add(
            TradePrint(
                "ETHUSDT",
                trade_id,
                Decimal(10),
                Decimal(1),
                stale_time_ms,
                buyer_is_maker=False,
            ),
            received_at=float(trade_id),
        )
    stale_result = build_spot_flow_evidence(
        "ETHUSDT",
        stale.snapshot("ETHUSDT", now=9),
        now=NOW,
    )
    assert stale_result.event is None
    assert "stale or from the future" in stale_result.reason

    future_flow = TradeFlowWindow(window_seconds=300)
    for trade_id in range(10):
        future_flow.add(
            TradePrint(
                "ETHUSDT",
                trade_id,
                Decimal(10),
                Decimal(1),
                int((NOW + timedelta(minutes=1)).timestamp() * 1000),
                buyer_is_maker=False,
            ),
            received_at=float(trade_id),
        )
    assert build_spot_flow_evidence(
        "ETHUSDT", future_flow.snapshot("ETHUSDT", now=9), now=NOW
    ).event is None

    qualifying = TradeFlowWindow(window_seconds=300)
    for trade_id in range(10):
        qualifying.add(
            TradePrint(
                "ETHUSDT",
                trade_id,
                Decimal(10),
                Decimal(1),
                event_time_ms,
                buyer_is_maker=trade_id < 8,
            ),
            received_at=float(trade_id),
        )
    seller_flow = qualifying.snapshot("ETHUSDT", now=9)
    seller_event = build_spot_flow_evidence("ETHUSDT", seller_flow, now=NOW).event
    assert seller_event is not None
    assert seller_event.evidence["direction"] == -1
    with pytest.raises(ValueError, match="does not match"):
        build_spot_flow_evidence(
            "ETHUSDT",
            replace(seller_flow, imbalance=Decimal("0.5")),
            now=NOW,
        )


def test_market_direction_evidence_requires_a_fresh_completed_candle():
    candle_time_ms = int(NOW.timestamp() * 1000)
    evidence = build_market_direction_evidence(
        "BTCUSDT",
        candle_open_time_ms=candle_time_ms - 899_000,
        candle_close_time_ms=candle_time_ms,
        completed=True,
        regime="Strong bullish trend",
        regime_strength=0.85,
        now=NOW,
    )
    assert evidence is not None
    assert evidence.evidence["direction"] == 1
    assert evidence.evidence["strength"] == 0.85
    doge_evidence = build_market_direction_evidence(
        "DOGEUSDT",
        candle_open_time_ms=candle_time_ms - 899_000,
        candle_close_time_ms=candle_time_ms,
        completed=True,
        regime="Strong bullish trend",
        regime_strength=0.85,
        now=NOW,
    )
    assert doge_evidence is not None
    assert doge_evidence.assets == ("DOGE",)
    assert build_market_direction_evidence(
        "BTCUSDT",
        candle_open_time_ms=candle_time_ms - 899_000,
        candle_close_time_ms=candle_time_ms,
        completed=False,
        regime="Strong bullish trend",
        regime_strength=0.85,
        now=NOW,
    ) is None
    assert build_market_direction_evidence(
        "BTCUSDT",
        candle_open_time_ms=candle_time_ms - 1_801_000,
        candle_close_time_ms=candle_time_ms - 901_000,
        completed=True,
        regime="Strong bullish trend",
        regime_strength=0.85,
        now=NOW,
    ) is None


def test_depth_measures_displayed_quote_levels_not_executions():
    result = analyze_depth(
        "BTCUSDT",
        [["100", "2"], ["99", "1"]],
        [["101", "1"], ["102", "2"]],
        88,
    )
    assert result.bid_quote_depth == Decimal(299)
    assert result.ask_quote_depth == Decimal(305)
    assert result.imbalance == Decimal(-6) / Decimal(604)
    with pytest.raises(ValueError):
        analyze_depth("BTCUSDT", [["100", "1"]], [["99", "1"]], 2)
    with pytest.raises(ValueError):
        analyze_depth("BTCUSDT", [], [["101", "1"]], 2)


def test_wallet_labels_require_provenance_and_flows_do_not_imply_intent():
    exchange = WalletLabel("0xexchange", "Example Exchange", "exchange", "vendor-x", 0.9)
    wallet = WalletLabel("0xwallet", "Unknown", "wallet", "vendor-x", 0.6)
    tracker = WalletTracker()
    tracker.add_label("eth", exchange)
    assert tracker.lookup("ETH", "0xEXCHANGE") == exchange
    assert tracker.provenance("ETH", "0xexchange") == "vendor-x"
    assert classify_transfer(wallet, exchange) == TransferKind.EXCHANGE_DEPOSIT
    assert classify_transfer(exchange, wallet) == TransferKind.EXCHANGE_WITHDRAWAL
    assert classify_transfer(exchange, exchange) == TransferKind.INTERNAL_EXCHANGE
    assert classify_transfer(wallet, None) == TransferKind.UNKNOWN

    transfer = TransferObservation(
        chain="Ethereum",
        asset="ETH",
        transaction_hash="0xabc",
        block_time=NOW,
        observed_at=NOW,
        quantity=Decimal(2),
        estimated_value_usd=Decimal(6000),
        source="vendor-x",
        source_confidence=0.8,
        sender=wallet,
        receiver=exchange,
    )
    summary = summarize_exchange_flows([transfer])
    assert summary.deposits == Decimal(2)
    assert "does not establish a sale" in summary.interpretation
    other_asset = TransferObservation(
        chain="Ethereum",
        asset="BTC",
        transaction_hash="0xdef",
        block_time=NOW,
        observed_at=NOW,
        quantity=Decimal(1),
        estimated_value_usd=None,
        source="vendor-x",
        source_confidence=0.5,
        sender=wallet,
        receiver=exchange,
    )
    with pytest.raises(ValueError, match="separately"):
        summarize_exchange_flows([transfer, other_asset])


def test_news_dedup_marks_syndicated_headlines_and_preserves_original_url():
    first = NewsArticle(
        "Publisher A", SourceTier.NEWS, "Bitcoin rises after regulator decision",
        "https://news-a.example/story?utm_source=rss", NOW, NOW,
    )
    second = NewsArticle(
        "Publisher B", SourceTier.NEWS, "Bitcoin rises after regulator decision!",
        "https://news-b.example/story", NOW, NOW,
    )
    result = deduplicate_articles([first, second])
    assert result[0].duplicate_of is None
    assert result[1].duplicate_of == first.event_id
    assert result[1].url == second.url


def test_official_rss_ingestion_normalizes_source_links_and_rate_limits(monkeypatch):
    monkeypatch.setenv("SAKTRIX_SEC_USER_AGENT", "SAKTRIX-test test@example.invalid")
    payload = b"""<?xml version="1.0"?>
    <rss version="2.0"><channel><item>
      <title>Bitcoin ETF market update</title>
      <link>https://www.sec.gov/newsroom/press-releases/example</link>
      <description>Official publication</description>
      <pubDate>Mon, 29 Dec 2026 12:00:00 +0000</pubDate>
    </item></channel></rss>"""

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["user-agent"] == "SAKTRIX-test test@example.invalid"
        return httpx.Response(200, content=payload)

    async def run() -> list[NewsArticle]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            connector = RSSNewsConnector(client=client, minimum_interval_seconds=5)
            articles = await connector.fetch("SEC", now_monotonic=10)
            with pytest.raises(RuntimeError, match="rate limit"):
                await connector.fetch("SEC", now_monotonic=12)
            return articles

    articles = asyncio.run(run())
    assert articles[0].source == "SEC"
    assert articles[0].tier == SourceTier.OFFICIAL
    assert articles[0].assets == ("BTC",)
    assert articles[0].published_at == NOW
    assert articles[0].url.startswith("https://www.sec.gov/")


def test_rss_rejects_wrong_host_missing_timestamp_and_malformed_xml():
    connector = RSSNewsConnector(minimum_interval_seconds=0)
    timestamp = b"<pubDate>Mon, 29 Dec 2026 12:00:00 +0000</pubDate>"
    wrong_host = b"<rss><item><title>Headline</title><link>https://untrusted.example/a</link>" + timestamp + b"</item></rss>"
    with pytest.raises(ValueError, match="source-domain"):
        connector._parse_feed("SEC", SourceTier.OFFICIAL, "sec.gov", wrong_host, NOW)
    no_date = b"<rss><item><title>Headline</title><link>https://sec.gov/a</link></item></rss>"
    with pytest.raises(ValueError, match="publication timestamp"):
        connector._parse_feed("SEC", SourceTier.OFFICIAL, "sec.gov", no_date, NOW)
    with pytest.raises(ValueError, match="malformed"):
        connector._parse_feed("SEC", SourceTier.OFFICIAL, "sec.gov", b"<rss>", NOW)


def test_rss_transport_failure_is_explicit():
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            connector = RSSNewsConnector(client=client, minimum_interval_seconds=0)
            with pytest.raises(httpx.HTTPStatusError):
                await connector.fetch("Federal Reserve")

    asyncio.run(run())


def test_binance_connector_uses_public_documented_routes_without_credentials():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/aggTrades"):
            return httpx.Response(200, json=[{"a": 1, "p": "1", "q": "2"}])
        return httpx.Response(200, json={"lastUpdateId": 1, "bids": [], "asks": []})

    async def run() -> tuple[list[dict], dict]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            connector = BinancePublicConnector(base_url="https://example.invalid", client=client)
            return await connector.aggregate_trades("DOGEUSDT"), await connector.depth_snapshot("ETHUSDT")

    trades, depth = asyncio.run(run())
    assert trades[0]["a"] == 1
    assert depth["lastUpdateId"] == 1
    with pytest.raises(ValueError):
        asyncio.run(BinancePublicConnector().aggregate_trades("BTCUSDT", limit=1001))


def test_optional_provider_never_claims_ready_without_an_adapter(monkeypatch):
    monkeypatch.setenv("GLASSNODE_API_KEY", "MUST_NOT_BE_READ")
    status = optional_provider_health("Glassnode", "GLASSNODE_API_KEY")
    assert not status.available
    assert "adapter is not implemented" in status.status
    assert "MUST_NOT_BE_READ" not in status.status


def test_tier_four_cannot_independently_support_opportunity():
    assert not can_independently_support_opportunity(SourceTier.COMMENTARY)
    assert can_independently_support_opportunity(SourceTier.OFFICIAL)


def test_fusion_exposes_conflicts_and_ignores_stale_events():
    engine = EvidenceEngine(maximum_age_seconds=60)
    result = engine.assess(
        [
            replace(_event("up", 1), source="binance"),
            replace(_event("down", -1), source="independent-provider"),
        ],
        now=NOW,
    )
    assert result.alignment == "Conflicting evidence"
    assert result.categories[2].classification == "Conflicting evidence"
    assert result.not_probability
    stale = _event("old", 1, event_time=NOW - timedelta(hours=1))
    assert engine.assess([stale], now=NOW).alignment_score is None


def test_fusion_counts_only_latest_observation_per_source_and_asset():
    source_old = replace(
        _event("old-up", 1, event_time=NOW - timedelta(seconds=30)),
        source="binance-flow",
    )
    source_latest = replace(_event("new-down", -1), source="binance-flow")
    independent = replace(_event("other-up", 1), source="independent-provider")
    result = EvidenceEngine().assess(
        [source_old, source_latest, independent],
        now=NOW,
    )
    assessment = result.categories[2]
    assert assessment.evidence_count == 2
    assert assessment.classification == "Conflicting evidence"


def test_fusion_expires_spot_flow_after_its_observation_window():
    stale_flow = replace(
        _event("stale-flow", 1, event_time=NOW - timedelta(seconds=331)),
        evidence={"direction": 1, "strength": 1.0, "window_seconds": 300},
    )
    result = EvidenceEngine(maximum_age_seconds=900).assess([stale_flow], now=NOW)
    assert result.categories[2].classification == "Unavailable"
    assert result.alignment_score is None


def test_intelligence_store_is_append_only_and_idempotent(tmp_path):
    store = IntelligenceStore(tmp_path / "intel.db")
    event = _event("id", 1)
    assert store.append(event)
    assert not store.append(event)
    assert len(store.recent()) == 1
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store.connection.execute("UPDATE intelligence_events SET source='changed'")
    store.connection.rollback()
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store.connection.execute("DELETE FROM intelligence_events")
    store.connection.rollback()
    backup = store.backup(tmp_path / "backup.db")
    assert backup.exists()
    store.close()


def test_intelligence_writer_reads_on_its_worker_thread(tmp_path):
    writer = IntelligenceStoreWriter(tmp_path / "intel-writer.db")
    event = _event("writer-read", 1)
    try:
        assert writer.append(event).result(timeout=5)
        assert writer.recent().result(timeout=5)[0]["event_id"] == event.event_id
    finally:
        writer.close()


def test_intelligence_writer_reports_only_regular_exceptions(tmp_path):
    reported: list[Exception] = []
    writer = IntelligenceStoreWriter(
        tmp_path / "intel-writer.db",
        on_error=reported.append,
    )
    try:
        cancelled: Future[bool] = Future()
        cancelled.cancel()
        writer._report_error(cancelled)

        interrupted: Future[bool] = Future()
        interrupted.set_exception(KeyboardInterrupt())
        writer._report_error(interrupted)

        failure: Future[bool] = Future()
        failure.set_exception(ValueError("database failure"))
        writer._report_error(failure)

        assert len(reported) == 1
        assert isinstance(reported[0], ValueError)
    finally:
        writer.close()


def test_opportunity_scanner_rejects_stale_or_incomplete_candidates():
    candidate = OpportunityResearch(
        symbol="BTCUSDT",
        researched_at=NOW - timedelta(minutes=5),
        price=Decimal(100),
        strategy="Trend Pullback",
        technical_confirmation="Confirmed by completed candle",
        whale_evidence="Unavailable",
        orderflow_evidence="Positive Binance taker flow",
        news_context="No material news found",
        market_regime="Uptrend",
        spread_pct=Decimal("0.01"),
        liquidity="Observed",
        entry_hypothesis="Retest holds",
        invalidation="Close below support",
        stop=Decimal(98),
        target=Decimal(104),
        estimated_costs=Decimal("0.1"),
        reward_to_risk=Decimal(2),
        source_references=("https://www.binance.com/",),
        source_tiers=(SourceTier.OFFICIAL,),
        data_age_seconds=5,
        risk_status="Approved",
        research_alignment_score=Decimal(25),
    )
    review = review_opportunity(candidate, now=NOW, maximum_age_seconds=30)
    assert not review.accepted
    assert any("stale" in reason for reason in review.reasons)
    assert rank_opportunities([candidate], now=NOW, maximum_age_seconds=30) == []
    current_candidate = replace(candidate, researched_at=NOW)
    assert review_opportunity(current_candidate, now=NOW).accepted
    assert rank_opportunities([current_candidate], now=NOW) == [current_candidate]
    commentary_only = replace(
        candidate,
        researched_at=NOW,
        source_tiers=(SourceTier.COMMENTARY,),
    )
    assert "Tier 4 commentary cannot independently support an opportunity" in (
        review_opportunity(commentary_only, now=NOW).reasons
    )


def test_all_seven_research_agents_emit_limited_typed_messages():
    assert len(RESEARCH_AGENTS) == 7
    message = RESEARCH_AGENTS[0].report(("source-id",), {"event": "transfer"})
    assert message.sources == ("source-id",)
    assert any("cannot alter risk limits" in limitation for limitation in message.limitations)
    with pytest.raises(TypeError, match="JSON scalar"):
        RESEARCH_AGENTS[0].report(("source-id",), {"external_payload": []})  # type: ignore[dict-item]


def test_intelligence_pages_render_without_starting_network_workers(monkeypatch, tmp_path):
    import os
    import threading
    import time

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QShortcut
    from PySide6.QtWidgets import QApplication, QLineEdit, QSplitter, QTabWidget

    from saktrix import app as desktop
    from saktrix.database import MarketDatabase, MarketFeedHealthWriter
    from saktrix.execution.worker import ExecutionLedgerWriter as LedgerWriter
    from saktrix.paper import PaperPortfolio

    application = QApplication.instance() or QApplication([])
    recovery_started = threading.Event()
    allow_recovery = threading.Event()
    migration_thread_ids = []
    stored_testnet_credentials: dict[str, str] = {}
    migrate_legacy_data = desktop.migrate_legacy_user_data

    class TestnetCredentialStore:
        def contains(self, target: str) -> bool:
            return target in stored_testnet_credentials

        def add(self, target: str, secret: str) -> None:
            stored_testnet_credentials[target] = secret

        def replace(self, target: str, secret: str) -> None:
            if target not in stored_testnet_credentials:
                raise ValueError("Credential target does not exist")
            stored_testnet_credentials[target] = secret

        def delete(self, target: str) -> None:
            del stored_testnet_credentials[target]

    def record_migration_thread():
        migration_thread_ids.append(threading.get_ident())
        return migrate_legacy_data()

    class BlockingPaperPortfolio(PaperPortfolio):
        def __init__(self, _ledger_path=None):
            recovery_started.set()
            if not allow_recovery.wait(timeout=5):
                raise TimeoutError("Test did not release paper recovery.")
            super().__init__(tmp_path / "paper.jsonl")

    monkeypatch.setattr(desktop.MainWindow, "start_stream", lambda _self: None)
    monkeypatch.setattr(
        desktop,
        "WindowsCredentialStore",
        TestnetCredentialStore,
    )
    monkeypatch.setattr(
        desktop,
        "migrate_legacy_user_data",
        record_migration_thread,
    )
    monkeypatch.setattr(
        desktop,
        "QSettings",
        lambda *_args: QSettings(
            str(tmp_path / "ui-settings.ini"),
            QSettings.Format.IniFormat,
        ),
    )
    monkeypatch.setattr(desktop, "MarketDatabase", lambda _path: MarketDatabase(tmp_path / "market.db"))
    monkeypatch.setattr(desktop, "PaperPortfolio", BlockingPaperPortfolio)
    monkeypatch.setattr(
        desktop,
        "MarketFeedHealthWriter",
        lambda _path, **kwargs: MarketFeedHealthWriter(
            tmp_path / "market.db",
            **kwargs,
        ),
    )
    monkeypatch.setattr(
        desktop,
        "IntelligenceStore",
        lambda: IntelligenceStore(tmp_path / "intelligence.db"),
    )
    monkeypatch.setattr(
        desktop,
        "IntelligenceStoreWriter",
        lambda _path, *, on_error: IntelligenceStoreWriter(
            tmp_path / "intelligence-writer.db",
            on_error=on_error,
        ),
    )
    monkeypatch.setattr(
        desktop,
        "ExecutionLedgerWriter",
        lambda _path, **kwargs: LedgerWriter(
            tmp_path / "execution.db",
            **kwargs,
        ),
    )
    window = desktop.MainWindow()
    assert not window.testnet_read_enabled.isChecked()
    assert not window.testnet_connect_button.isEnabled()
    assert window.testnet_api_key_input.echoMode() == QLineEdit.EchoMode.Password
    window.testnet_read_enabled.setChecked(True)
    assert window.testnet_connect_button.isEnabled()
    assert window.settings.value(
        "execution/binance_spot_testnet_read_enabled"
    ) is True
    window.testnet_read_enabled.setChecked(False)
    assert not window.testnet_connect_button.isEnabled()
    assert "disabled" in window.testnet_connection_status.text().casefold()
    window.testnet_api_key_input.setText("testnet-demo-key")
    window.testnet_api_secret_input.setText("testnet-demo-secret")
    window.testnet_save_credentials_button.click()
    assert window.testnet_api_key_input.text() == ""
    assert window.testnet_api_secret_input.text() == ""
    assert len(stored_testnet_credentials) == 1
    window.settings.sync()
    settings_contents = (tmp_path / "ui-settings.ini").read_text(encoding="utf-8")
    assert "testnet-demo-key" not in settings_contents
    assert "testnet-demo-secret" not in settings_contents
    window.testnet_remove_credentials_button.click()
    assert not stored_testnet_credentials
    window.testnet_read_enabled.setChecked(True)
    window.testnet_connect_button.click()
    assert "credentials could not be loaded" in (
        window.testnet_connection_status.text().casefold()
    )
    window.testnet_read_enabled.setChecked(False)
    assert recovery_started.wait(timeout=2)
    assert migration_thread_ids
    assert migration_thread_ids[0] != threading.get_ident()
    assert window.portfolio is None
    assert "Recovering" in window.balance.value.text()
    assert "Recovering local paper ledger" in window.paper_recovery_status.text()
    assert window.news_empty.text() == "Loading configured RSS feeds..."
    assert window.audit_empty.text() == "Loading recent audit events..."
    allow_recovery.set()
    assert window._paper_recovery_future is not None
    window._paper_recovery_future.result(timeout=5)
    deadline = time.monotonic() + 2
    while window.portfolio is None and time.monotonic() < deadline:
        application.processEvents()
        time.sleep(0.01)
    assert window.portfolio is not None
    assert window.execution_initialized is True
    assert window.paper_available.value.text() == "1.00 USDT"
    assert window.paper_daily_pnl.value.text() == "+0.00 USDT"
    assert not window.paper_positions_empty.isHidden()
    assert not window.paper_orders_empty.isHidden()
    assert not window.paper_history_empty.isHidden()
    assert not window.operator_positions_empty.isHidden()
    assert not window.opportunities_empty.isHidden()
    assert not window.monitor_alerts_empty.isHidden()
    assert window.news_table.rowCount() == 0
    assert window.macro_events.toPlainText() == "Waiting for Federal Reserve RSS."
    assert "no qualified candidate" in window.opportunity_summary.toPlainText()
    window.resize(1366, 768)
    window.show()
    application.processEvents()
    assert window.size().width() == 1366
    assert window.size().height() == 768
    assert window.findChildren(QSplitter)
    assert window.markets_table.horizontalHeader().sectionSize(7) >= 140
    assert window.home_splitter.accessibleName() == "Resizable home panels"
    assert window.chartview.accessibleName() == "Candlestick chart"
    assert len(window.findChildren(QShortcut)) >= 11
    window.theme_selector.setCurrentText("Light")
    assert window.theme == "light"
    assert "#f3f6fa" in window.styleSheet()
    window.main_tabs.setCurrentIndex(1)
    window._save_ui_state()
    window.main_tabs.setCurrentIndex(0)
    window._restore_ui_state()
    assert window.main_tabs.currentIndex() == 1
    window.portfolio.closed_trades = [
        {
            "transaction_id": f"trade-{trade_id}",
            "timestamp_ms": (
                int(datetime.now(UTC).timestamp() * 1000)
                if trade_id == 504 else 0
            ),
            "symbol": "BTCUSDT",
            "quantity": "0.1",
            "exit_price": "100",
            "realized_pnl": "1.25" if trade_id == 504 else "0",
        }
        for trade_id in range(505)
    ]
    window.refresh_paper_trading()
    assert window.paper_daily_pnl.value.text() == "+1.25 USDT"
    assert len(window.portfolio.closed_trades) == 505
    assert window.paper_history.rowCount() == 500
    assert window.paper_history.item(0, 0).text() == "trade-5"
    assert window.paper_history.item(499, 0).text() == "trade-504"
    for index in range(600):
        window.activity.append(f"activity {index}")
        window.macro_events.append(f"macro {index}")
    assert window.activity.document().blockCount() <= desktop.ACTIVITY_RETENTION_BLOCKS
    assert window.macro_events.document().blockCount() <= desktop.MACRO_RETENTION_BLOCKS
    tab_widgets = window.findChildren(QTabWidget)
    main_tabs = next(
        item for item in tab_widgets
        if "Global Intelligence" in [item.tabText(index) for index in range(item.count())]
    )
    assert "Global Intelligence" in [
        main_tabs.tabText(index) for index in range(main_tabs.count())
    ]
    intelligence_tabs = next(
        item for item in tab_widgets
        if "Whale Monitor" in [item.tabText(index) for index in range(item.count())]
    )
    assert {
        intelligence_tabs.tabText(index) for index in range(intelligence_tabs.count())
    } == {
        "Overview",
        "Whale Monitor",
        "Exchange Flows",
        "Spot Order Flow",
        "Global News",
        "Macro Events",
        "Opportunity Scanner",
    }
    paper_tabs = next(
        item for item in tab_widgets
        if "Trade History" in [item.tabText(index) for index in range(item.count())]
    )
    assert {
        paper_tabs.tabText(index) for index in range(paper_tabs.count())
    } == {
        "Overview",
        "Positions",
        "Orders",
        "Trade History",
        "Performance",
        "Risk Monitor",
    }
    execution_tabs = next(
        item for item in tab_widgets
        if "Append-only audit" in [item.tabText(index) for index in range(item.count())]
    )
    assert {
        execution_tabs.tabText(index) for index in range(execution_tabs.count())
    } == {
        "Ranked opportunities",
        "Open positions",
        "Monitor alerts",
        "Append-only audit",
    }
    assert window.execution_badge.text() == "PAPER ONLY / LIVE LOCKED"
    window.audit_refresh_timer.stop()
    empty_audit = Future()
    empty_audit.set_result([])
    window.handle_audit_loaded(empty_audit)
    assert window.audit_empty.text() == "No audit events have been recorded."
    failed_audit = Future()
    failed_audit.set_exception(RuntimeError("database unavailable"))
    window.handle_audit_loaded(failed_audit)
    assert "Audit query failed (RuntimeError)" in window.audit_empty.text()
    window.set_status("News source unavailable · test (HTTPStatusError)")
    assert "RSS source is unavailable" in window.news_empty.text()
    window.set_status("News source healthy · test · 0 items retrieved")
    assert "No recent headlines" in window.news_empty.text()
    trade_time_ms = int(datetime.now(UTC).timestamp() * 1000)
    for trade_id in range(10):
        window.update_market_event({
            "symbol": "BTCUSDT",
            "event_type": "aggTrade",
            "trade_id": trade_id,
            "last_price": "100",
            "quantity": "1",
            "trade_time": trade_time_ms,
            "buyer_is_maker": trade_id >= 7,
        })
    window.refresh_intelligence_overview()
    assert "Spot buying pressure: Positive evidence" in window.intelligence_summary.toPlainText()
    assert "Binance Spot aggregate trades" in window.intelligence_summary.toPlainText()
    persisted = window.intelligence_store.recent().result(timeout=5)
    flow_events = [
        item for item in persisted if item["classification"] == "spot_buying_pressure"
    ]
    assert len(flow_events) == 1
    first_open = int(datetime.now(UTC).timestamp() * 1000) - 200 * 900_000
    candles = []
    for index in range(200):
        open_time = first_open + index * 900_000
        open_price = 100 + index / 10
        close_price = open_price + 0.05
        candles.append(
            desktop.Candle(
                open_time,
                open_price,
                close_price + 0.2,
                open_price - 0.2,
                close_price,
                10,
                open_time + 899_999,
                True,
            )
        )
    window.store.merge("BTCUSDT", "15m", candles)
    window.refresh_strategy_intelligence("BTCUSDT")
    window.store.merge("ETHUSDT", "15m", candles)
    window.refresh_strategy_intelligence("ETHUSDT")
    window.refresh_intelligence_overview()
    assert "Market direction: Positive evidence" in window.intelligence_summary.toPlainText()
    assert "15m candles + SAKTRIX regime classifier" in window.intelligence_summary.toPlainText()
    assert "[BTC]" in window.intelligence_summary.toPlainText()
    assert "[ETH]" in window.intelligence_summary.toPlainText()
    window.close()
    assert window.settings.value("appearance/theme") == "light"
    assert window.settings.contains("layout/window_geometry")
    assert window.settings.contains("layout/home_splitter")
