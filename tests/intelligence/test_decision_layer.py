from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from saktrix.execution.config import ExecutionConfig
from saktrix.execution.risk import (
    OrderIntent,
    OrderRiskContext,
    PreTradeRiskGuard,
    RiskPreview,
)
from saktrix.intelligence.decision import (
    ConflictCode,
    ContradictionDetector,
    EvidenceVerifier,
    OpportunityCandidate,
    OpportunityRanker,
    ProvenanceStatus,
    RiskVerdictStatus,
    TradeBriefBuilder,
    signal_bar_close_datetime,
)
from saktrix.intelligence.evidence import (
    AuthMode,
    EvidenceItem,
    EvidenceSourceType,
)
from saktrix.intelligence.ingestion.config import ProviderAvailabilityStatus
from saktrix.intelligence.models import SourceTier
from saktrix.intelligence.persistence import IntelligenceStoreWriter
from saktrix.strategy.signals import MarketSignal

BAR_CLOSE = datetime(2026, 12, 30, 8, tzinfo=UTC)
BAR_CLOSE_MS = int(BAR_CLOSE.timestamp() * 1000)


def market_signal(side: str = "BUY") -> MarketSignal:
    return MarketSignal(
        asset="BTCUSDT",
        timeframe="15m",
        side=side,  # type: ignore[arg-type]
        setup_type="Trend Pullback",
        indicators_snapshot={"spread_pct": "0.02", "rsi14": "55"},
        bar_close_ts=BAR_CLOSE_MS,
        correlation_id=f"signal-{side.lower()}",
    )


def evidence(
    provider: str,
    bias: str,
    *,
    item_id: str | None = None,
    observed_at: datetime = BAR_CLOSE,
    ingested_at: datetime | None = None,
    source_type: EvidenceSourceType = EvidenceSourceType.NEWS,
    metadata: dict[str, str | int | float] | None = None,
) -> EvidenceItem:
    return EvidenceItem(
        id=item_id or f"{provider}-{bias}-{observed_at.timestamp()}",
        source_type=source_type,
        provider=provider,
        observed_at=observed_at,
        ingested_at=ingested_at or max(observed_at, BAR_CLOSE),
        asset="BTC",
        direction_bias=Decimal(bias),
        confidence=Decimal("0.9"),
        auth_mode=AuthMode.PUBLIC,
        payload_ref=f"fixture://{provider}",
        redacted_meta=metadata or {},
    )


def verify(
    items: tuple[EvidenceItem, ...],
    *,
    states: dict[str, ProviderAvailabilityStatus] | None = None,
    dead_letter_ids: frozenset[str] = frozenset(),
    tiers: dict[str, SourceTier] | None = None,
):
    providers = {item.provider for item in items}
    return EvidenceVerifier().verify_for_signal(
        items,
        market_signal(),
        provider_states=(
            {
                provider: ProviderAvailabilityStatus.READY
                for provider in providers
            }
            if states is None
            else states
        ),
        provider_contracts={
            item.provider: (item.source_type, item.auth_mode) for item in items
        },
        source_tiers=(
            {provider: SourceTier.OFFICIAL for provider in providers}
            if tiers is None
            else tiers
        ),
        dead_letter_ids=dead_letter_ids,
    )


def opportunity(
    signal: MarketSignal | None = None,
    *,
    edge: str = "80",
    liquidity: str = "75",
) -> OpportunityCandidate:
    return OpportunityCandidate(
        signal=signal or market_signal(),
        strategy_edge=Decimal(edge),
        liquidity_score=Decimal(liquidity),
        maximum_spread_pct=Decimal("0.1"),
    )


@pytest.mark.parametrize(("bias", "side"), [("1", "BUY"), ("-1", "SELL")])
def test_independent_corroboration_aligns_with_signal_direction(bias, side):
    signal = market_signal(side)
    items = (
        evidence("source-a", bias, item_id="claim-a"),
        evidence("source-b", bias, item_id="claim-b"),
    )
    report = verify(items)
    corroborated = [entry for entry in report.entries if entry.verified]
    assert all(entry.corroboration_count == 2 for entry in corroborated)

    conflicts = ContradictionDetector().detect(report)
    ranked = OpportunityRanker().rank_one(opportunity(signal), report, conflicts)
    assert conflicts.for_asset("BTCUSDT").codes == ()
    assert ranked.verified_evidence_score > Decimal("0.9")
    assert not ranked.hard_veto


def test_source_tier_weights_and_provider_contract_are_enforced():
    official = evidence("official-source", "1", item_id="official")
    commentary = evidence("commentary-source", "1", item_id="commentary")
    report = verify(
        (official, commentary),
        tiers={
            "official-source": SourceTier.OFFICIAL,
            "commentary-source": SourceTier.COMMENTARY,
        },
    )
    assert report.entries[0].score > report.entries[1].score

    mismatched = EvidenceVerifier().verify_for_signal(
        (official,),
        market_signal(),
        provider_states={"official-source": ProviderAvailabilityStatus.READY},
        provider_contracts={
            "official-source": (EvidenceSourceType.MACRO, AuthMode.PUBLIC)
        },
        source_tiers={"official-source": SourceTier.OFFICIAL},
    )
    assert mismatched.entries[0].provenance_status == ProvenanceStatus.SOURCE_CONTRACT_MISMATCH
    assert mismatched.entries[0].score == 0


def test_sharp_opposing_evidence_causes_hard_veto():
    report = verify((
        evidence("bull-source", "1", item_id="bull-claim"),
        evidence("bear-source", "-1", item_id="bear-claim"),
    ))
    conflicts = ContradictionDetector().detect(report).for_asset("BTC")
    ranked = OpportunityRanker().rank_one(opportunity(), report, ContradictionDetector().detect(report))
    assert ConflictCode.OPPOSING_DIRECTIONAL_BIAS in conflicts.codes
    assert conflicts.hard_veto
    assert ranked.hard_veto
    assert ranked.score == 0
    assert conflicts.evidence_ids == ("bear-claim", "bull-claim")


def test_stale_evidence_decay_and_stale_fresh_conflict():
    stale_time = BAR_CLOSE - timedelta(seconds=1200)
    fresh = evidence("fresh-source", "1", item_id="fresh")
    stale_same_direction = evidence(
        "stale-source", "1", item_id="stale-support", observed_at=stale_time
    )
    decay_report = verify((fresh, stale_same_direction))
    fresh_score = next(entry.score for entry in decay_report.entries if entry.item.id == "fresh")
    stale_score = next(
        entry.score for entry in decay_report.entries if entry.item.id == "stale-support"
    )
    assert stale_score < fresh_score
    assert next(
        entry.freshness_score
        for entry in decay_report.entries
        if entry.item.id == "stale-support"
    ) == Decimal("0.062500")

    conflict_report = verify((
        fresh,
        evidence("old-bear-source", "-1", item_id="old-bear", observed_at=stale_time),
    ))
    conflict = ContradictionDetector().detect(conflict_report).for_asset("BTC")
    assert ConflictCode.STALE_FRESH_DIRECTIONAL_CONFLICT in conflict.codes
    assert not conflict.hard_veto


def test_disabled_missing_and_future_evidence_degrade_without_fake_support():
    disabled = evidence("disabled-source", "1", item_id="disabled-claim")
    after_close = evidence(
        "future-source",
        "1",
        item_id="future-claim",
        observed_at=BAR_CLOSE + timedelta(seconds=1),
    )
    ingested_late = evidence(
        "late-source",
        "1",
        item_id="late-ingestion",
        observed_at=BAR_CLOSE - timedelta(seconds=1),
        ingested_at=BAR_CLOSE + timedelta(seconds=1),
    )
    report = verify(
        (disabled, after_close, ingested_late),
        states={
            "disabled-source": ProviderAvailabilityStatus.DISABLED,
            "future-source": ProviderAvailabilityStatus.READY,
            "late-source": ProviderAvailabilityStatus.READY,
        },
    )
    assert [entry.provenance_status for entry in report.entries] == [
        ProvenanceStatus.DISABLED,
        ProvenanceStatus.FUTURE,
        ProvenanceStatus.INGESTED_AFTER_CUTOFF,
    ]
    assert all(entry.score == 0 for entry in report.entries)
    conflicts = ContradictionDetector().detect(report)
    ranked = OpportunityRanker().rank_one(opportunity(), report, conflicts)
    assert ranked.verified_evidence_score == 0


def test_dead_lettered_and_unconfigured_records_are_not_verified():
    dead = evidence("source-a", "1", item_id="dead-claim")
    unconfigured = evidence("source-b", "-1", item_id="unconfigured-claim")
    missing = evidence("missing-source", "1", item_id="missing-provider-claim")
    report = verify(
        (dead, unconfigured, missing),
        states={"source-a": ProviderAvailabilityStatus.READY,
                "source-b": ProviderAvailabilityStatus.UNCONFIGURED},
        dead_letter_ids=frozenset({"dead-claim"}),
    )
    assert [entry.provenance_status for entry in report.entries] == [
        ProvenanceStatus.DEAD_LETTERED,
        ProvenanceStatus.UNCONFIGURED,
        ProvenanceStatus.UNKNOWN_PROVIDER,
    ]
    assert not ContradictionDetector().detect(report).conflicts
    assert all(entry.score == 0 for entry in report.entries)


def test_spot_venue_divergence_is_explicitly_reported():
    spot = evidence(
        "spot-venues",
        "0",
        item_id="spot-divergence",
        source_type=EvidenceSourceType.CROSS_EXCHANGE_SPOT,
        metadata={"venue_count": 3, "midpoint_spread_percent": "0.75"},
    )
    report = verify((spot,))
    conflict = ContradictionDetector().detect(report).for_asset("BTCUSDT")
    assert conflict.codes == (ConflictCode.SPOT_VENUE_PRICE_DIVERGENCE,)
    assert conflict.evidence_ids == ("spot-divergence",)
    assert not conflict.hard_veto


def test_signal_evidence_cutoff_uses_bar_close_timestamp_not_bar_open():
    signal = market_signal()
    assert signal_bar_close_datetime(signal) == BAR_CLOSE
    before_close = evidence(
        "source-a", "1", item_id="before-close", observed_at=BAR_CLOSE
    )
    after_close = evidence(
        "source-b", "1", item_id="after-close",
        observed_at=BAR_CLOSE + timedelta(milliseconds=1),
    )
    report = EvidenceVerifier().verify_for_signal(
        (before_close, after_close),
        signal,
        provider_states={
            "source-a": ProviderAvailabilityStatus.READY,
            "source-b": ProviderAvailabilityStatus.READY,
        },
        provider_contracts={
            provider: (EvidenceSourceType.NEWS, AuthMode.PUBLIC)
            for provider in ("source-a", "source-b")
        },
        source_tiers={
            provider: SourceTier.OFFICIAL for provider in ("source-a", "source-b")
        },
    )
    assert report.as_of == BAR_CLOSE
    assert report.entries[0].verified
    assert report.entries[1].provenance_status == ProvenanceStatus.FUTURE
    late = evidence(
        "source-c",
        "1",
        item_id="late",
        observed_at=BAR_CLOSE - timedelta(seconds=1),
        ingested_at=BAR_CLOSE + timedelta(milliseconds=1),
    )
    late_report = EvidenceVerifier().verify_for_signal(
        (late,),
        signal,
        provider_states={"source-c": ProviderAvailabilityStatus.READY},
        provider_contracts={
            "source-c": (EvidenceSourceType.NEWS, AuthMode.PUBLIC)
        },
        source_tiers={"source-c": SourceTier.OFFICIAL},
    )
    assert late_report.entries[0].provenance_status == ProvenanceStatus.INGESTED_AFTER_CUTOFF


def test_risk_cap_rejection_is_propagated_into_persistable_trade_brief(tmp_path):
    signal = market_signal()
    verification = verify(())
    contradictions = ContradictionDetector().detect(verification)
    ranked = OpportunityRanker().rank_one(opportunity(signal), verification, contradictions)
    guard = PreTradeRiskGuard(ExecutionConfig(
        maximum_position_notional=Decimal(5),
        symbol_allowlist=frozenset({"BTCUSDT"}),
    ))
    brief = TradeBriefBuilder().build(
        ranked,
        verification,
        contradictions,
        invalidation="Close below the setup invalidation level.",
        sizing_rationale="Requested size exceeds the configured notional cap.",
        risk_guard=guard,
        risk_intent=OrderIntent(
            client_order_id=signal.correlation_id,
            symbol=signal.asset,
            side=signal.side,
            quantity=Decimal("0.1"),
            reference_price=Decimal(100),
        ),
        risk_context=OrderRiskContext(
            equity=Decimal(1000),
            daily_loss=Decimal(0),
            open_positions=0,
            current_position_notional=Decimal(0),
            now_ms=BAR_CLOSE_MS,
        ),
        created_at=BAR_CLOSE + timedelta(seconds=2),
    )
    assert brief.risk_verdict.status == RiskVerdictStatus.REJECTED
    assert brief.risk_verdict.accepted is False
    assert any("Maximum position notional exceeded" in reason for reason in brief.risk_verdict.reasons)

    writer = IntelligenceStoreWriter(tmp_path / "trade-briefs.db")
    try:
        assert writer.append_trade_brief(brief).result(timeout=5)
        assert not writer.append_trade_brief(brief).result(timeout=5)
        restored = writer.recent_trade_briefs().result(timeout=5)
        assert restored == [brief]
    finally:
        writer.close()


def test_risk_preview_populates_brief_without_constructing_an_order_intent():
    signal = market_signal()
    verification = verify(())
    contradictions = ContradictionDetector().detect(verification)
    ranked = OpportunityRanker().rank_one(opportunity(signal), verification, contradictions)
    guard = PreTradeRiskGuard(ExecutionConfig(
        maximum_position_notional=Decimal(5),
        maximum_daily_loss=Decimal(5),
        cooldown_seconds=60,
        symbol_allowlist=frozenset({"BTCUSDT"}),
    ))
    now_ms = BAR_CLOSE_MS + 10_000
    brief = TradeBriefBuilder().build(
        ranked,
        verification,
        contradictions,
        invalidation="Close below the setup invalidation level.",
        sizing_rationale="Preview only; no order was created.",
        risk_guard=guard,
        risk_preview=RiskPreview(
            symbol=signal.asset,
            side=signal.side,
            quantity=Decimal("0.1"),
            reference_price=Decimal(100),
        ),
        risk_context=OrderRiskContext(
            equity=Decimal(1000),
            daily_loss=Decimal(5),
            open_positions=0,
            current_position_notional=Decimal(0),
            now_ms=now_ms,
            last_order_at_ms=now_ms - 1000,
        ),
        risk_additional_reasons=("Strategy daily-drawdown filter reached",),
        created_at=BAR_CLOSE + timedelta(seconds=20),
    )

    assert brief.risk_verdict.status == RiskVerdictStatus.REJECTED
    assert brief.risk_verdict.accepted is False
    assert any("Maximum position notional exceeded" in r for r in brief.risk_verdict.reasons)
    assert any("Maximum daily loss reached" in r for r in brief.risk_verdict.reasons)
    assert any("Order cooldown is active" in r for r in brief.risk_verdict.reasons)
    assert "Strategy daily-drawdown filter reached" in brief.risk_verdict.reasons
