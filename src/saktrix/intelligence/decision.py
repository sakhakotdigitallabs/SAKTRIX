from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from types import MappingProxyType
from uuid import NAMESPACE_URL, uuid5

from ..execution.risk import (
    OrderIntent,
    OrderRiskContext,
    PreTradeRiskGuard,
    RiskPreview,
)
from ..intelligence.models import SourceTier
from ..paper.order_models import OrderSide
from ..strategy.signals import MarketSignal
from .evidence import AuthMode, EvidenceItem, EvidenceSourceType, redact_text
from .ingestion.config import ProviderAvailabilityStatus

_ZERO = Decimal(0)
_ONE = Decimal(1)
_HUNDRED = Decimal(100)
_TIER_WEIGHTS: Mapping[SourceTier, Decimal] = MappingProxyType({
    SourceTier.OFFICIAL: Decimal("1.00"),
    SourceTier.DATA_PROVIDER: Decimal("0.85"),
    SourceTier.NEWS: Decimal("0.65"),
    SourceTier.COMMENTARY: Decimal("0.40"),
})
_QUOTE_ASSETS = ("USDT", "USDC", "BUSD", "USD")


class ProvenanceStatus(StrEnum):
    VERIFIED = "verified"
    DISABLED = "disabled"
    UNCONFIGURED = "unconfigured"
    DEAD_LETTERED = "dead_lettered"
    UNKNOWN_PROVIDER = "unknown_provider"
    UNKNOWN_PROVIDER_CONTRACT = "unknown_provider_contract"
    SOURCE_CONTRACT_MISMATCH = "source_contract_mismatch"
    UNKNOWN_SOURCE_TIER = "unknown_source_tier"
    FUTURE = "future"
    INGESTED_AFTER_CUTOFF = "ingested_after_cutoff"


@dataclass(frozen=True)
class VerifiedEvidence:
    item: EvidenceItem
    provenance_status: ProvenanceStatus
    source_tier: SourceTier | None
    age_seconds: float | None
    freshness_score: Decimal
    corroboration_count: int
    score: Decimal

    @property
    def verified(self) -> bool:
        return self.provenance_status == ProvenanceStatus.VERIFIED

@dataclass(frozen=True)
class FreshnessSummary:
    as_of: datetime
    assessed_count: int
    verified_count: int
    fresh_count: int
    stale_count: int
    ignored_count: int
    oldest_verified_age_seconds: float | None

    def __post_init__(self) -> None:
        if self.as_of.tzinfo is None or self.as_of.utcoffset() is None:
            raise ValueError("Freshness summary timestamp must be timezone-aware")
        object.__setattr__(self, "as_of", self.as_of.astimezone(UTC))
        counts = (
            self.assessed_count,
            self.verified_count,
            self.fresh_count,
            self.stale_count,
            self.ignored_count,
        )
        if any(not isinstance(value, int) or isinstance(value, bool) for value in counts):
            raise TypeError("Freshness summary counts must be integers")
        if min(
            self.assessed_count,
            self.verified_count,
            self.fresh_count,
            self.stale_count,
            self.ignored_count,
        ) < 0:
            raise ValueError("Freshness summary counts must be non-negative")
        if self.verified_count + self.ignored_count != self.assessed_count:
            raise ValueError("Freshness summary counts do not reconcile")
        if self.fresh_count + self.stale_count != self.verified_count:
            raise ValueError("Fresh and stale counts do not reconcile")
        if self.oldest_verified_age_seconds is not None:
            if not isinstance(self.oldest_verified_age_seconds, (int, float)):
                raise TypeError("Oldest evidence age must be a number or None")
            if (
                not math.isfinite(self.oldest_verified_age_seconds)
                or self.oldest_verified_age_seconds < 0
            ):
                raise ValueError("Oldest evidence age must be finite and non-negative")

    def to_record(self) -> dict[str, object]:
        return {
            "as_of": self.as_of.astimezone(UTC).isoformat(),
            "assessed_count": self.assessed_count,
            "verified_count": self.verified_count,
            "fresh_count": self.fresh_count,
            "stale_count": self.stale_count,
            "ignored_count": self.ignored_count,
            "oldest_verified_age_seconds": self.oldest_verified_age_seconds,
        }

    @classmethod
    def from_record(cls, record: Mapping[str, object]) -> FreshnessSummary:
        oldest = record["oldest_verified_age_seconds"]
        if oldest is not None and (
            not isinstance(oldest, (int, float)) or isinstance(oldest, bool)
        ):
            raise TypeError("Oldest evidence age must be a number or None")
        return cls(
            as_of=datetime.fromisoformat(str(record["as_of"])),
            assessed_count=_record_int(record, "assessed_count"),
            verified_count=_record_int(record, "verified_count"),
            fresh_count=_record_int(record, "fresh_count"),
            stale_count=_record_int(record, "stale_count"),
            ignored_count=_record_int(record, "ignored_count"),
            oldest_verified_age_seconds=(
                float(oldest) if oldest is not None else None
            ),
        )


@dataclass(frozen=True)
class VerificationReport:
    as_of: datetime
    entries: tuple[VerifiedEvidence, ...]
    direction_threshold: Decimal

    def __post_init__(self) -> None:
        if self.as_of.tzinfo is None or self.as_of.utcoffset() is None:
            raise ValueError("Verification report timestamp must be timezone-aware")
        object.__setattr__(self, "as_of", self.as_of.astimezone(UTC))
        if (
            not isinstance(self.direction_threshold, Decimal)
            or not self.direction_threshold.is_finite()
            or not _ZERO < self.direction_threshold <= _ONE
        ):
            raise ValueError("Verification report direction threshold must be between 0 and 1")

    def for_asset(self, asset: str) -> tuple[VerifiedEvidence, ...]:
        key = canonical_asset(asset)
        return tuple(
            entry for entry in self.entries
            if canonical_asset(entry.item.asset) == key
        )

    def freshness_summary(
        self,
        asset: str | None = None,
        *,
        stale_after_seconds: float = 900,
    ) -> FreshnessSummary:
        if not math.isfinite(stale_after_seconds) or stale_after_seconds <= 0:
            raise ValueError("stale_after_seconds must be finite and positive")
        entries = self.entries if asset is None else self.for_asset(asset)
        verified = tuple(entry for entry in entries if entry.verified)
        ages = tuple(
            entry.age_seconds for entry in verified if entry.age_seconds is not None
        )
        return FreshnessSummary(
            as_of=self.as_of,
            assessed_count=len(entries),
            verified_count=len(verified),
            fresh_count=sum(
                age is not None and age <= stale_after_seconds for age in ages
            ),
            stale_count=sum(
                age is not None and age > stale_after_seconds for age in ages
            ),
            ignored_count=sum(not entry.verified for entry in entries),
            oldest_verified_age_seconds=max(ages) if ages else None,
        )


class EvidenceVerifier:
    """Scores evidence only against provider state and tier registries supplied by the caller."""

    def __init__(
        self,
        *,
        freshness_half_life_seconds: float = 300,
        stale_after_seconds: float = 900,
        corroboration_window_seconds: float = 900,
        direction_threshold: Decimal = Decimal("0.1"),
    ) -> None:
        for name, value in (
            ("freshness_half_life_seconds", freshness_half_life_seconds),
            ("stale_after_seconds", stale_after_seconds),
            ("corroboration_window_seconds", corroboration_window_seconds),
        ):
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if (
            not isinstance(direction_threshold, Decimal)
            or not direction_threshold.is_finite()
            or not _ZERO < direction_threshold <= _ONE
        ):
            raise ValueError("direction_threshold must be finite and between 0 and 1")
        self.freshness_half_life_seconds = freshness_half_life_seconds
        self.stale_after_seconds = stale_after_seconds
        self.corroboration_window_seconds = corroboration_window_seconds
        self.direction_threshold = direction_threshold

    def verify(
        self,
        items: Sequence[EvidenceItem],
        *,
        as_of: datetime,
        provider_states: Mapping[str, ProviderAvailabilityStatus],
        provider_contracts: Mapping[
            str, tuple[EvidenceSourceType, AuthMode]
        ],
        source_tiers: Mapping[str, SourceTier],
        dead_letter_ids: frozenset[str] = frozenset(),
    ) -> VerificationReport:
        cutoff = _utc_datetime(as_of, "Evidence cutoff")
        base: list[tuple[EvidenceItem, ProvenanceStatus, SourceTier | None, float | None]] = []
        for item in items:
            if item.id in dead_letter_ids:
                base.append((item, ProvenanceStatus.DEAD_LETTERED, None, None))
                continue
            provider_state = provider_states.get(item.provider)
            if provider_state == ProviderAvailabilityStatus.DISABLED:
                base.append((item, ProvenanceStatus.DISABLED, None, None))
                continue
            if provider_state == ProviderAvailabilityStatus.UNCONFIGURED:
                base.append((item, ProvenanceStatus.UNCONFIGURED, None, None))
                continue
            if provider_state != ProviderAvailabilityStatus.READY:
                base.append((item, ProvenanceStatus.UNKNOWN_PROVIDER, None, None))
                continue
            contract = provider_contracts.get(item.provider)
            if contract is None:
                base.append(
                    (item, ProvenanceStatus.UNKNOWN_PROVIDER_CONTRACT, None, None)
                )
                continue
            if contract != (item.source_type, item.auth_mode):
                base.append(
                    (item, ProvenanceStatus.SOURCE_CONTRACT_MISMATCH, None, None)
                )
                continue
            source_tier = source_tiers.get(item.provider)
            if not isinstance(source_tier, SourceTier):
                base.append((item, ProvenanceStatus.UNKNOWN_SOURCE_TIER, None, None))
                continue
            age_seconds = (cutoff - item.observed_at).total_seconds()
            if age_seconds < 0:
                base.append((item, ProvenanceStatus.FUTURE, source_tier, age_seconds))
                continue
            if item.ingested_at > cutoff:
                base.append(
                    (item, ProvenanceStatus.INGESTED_AFTER_CUTOFF, source_tier, age_seconds)
                )
                continue
            base.append((item, ProvenanceStatus.VERIFIED, source_tier, age_seconds))

        corroborators: dict[tuple[str, int], set[str]] = {}
        for item, status, _tier, recorded_age in base:
            direction = _direction(item.direction_bias, self.direction_threshold)
            if (
                status == ProvenanceStatus.VERIFIED
                and direction != 0
                and recorded_age is not None
                and recorded_age <= self.corroboration_window_seconds
            ):
                key = (canonical_asset(item.asset), direction)
                corroborators.setdefault(key, set()).add(item.provider.casefold())

        entries: list[VerifiedEvidence] = []
        for item, status, source_tier, recorded_age in base:
            if status != ProvenanceStatus.VERIFIED or source_tier is None or recorded_age is None:
                entries.append(VerifiedEvidence(
                    item=item,
                    provenance_status=status,
                    source_tier=source_tier,
                    age_seconds=recorded_age,
                    freshness_score=_ZERO,
                    corroboration_count=0,
                    score=_ZERO,
                ))
                continue
            direction = _direction(item.direction_bias, self.direction_threshold)
            count = (
                len(corroborators.get(
                    (canonical_asset(item.asset), direction), set()
                ))
                if direction else 0
            )
            freshness = _decimal_score(
                2 ** (-recorded_age / self.freshness_half_life_seconds)
            )
            corroboration_weight = (
                Decimal("0.5")
                + min(max(count - 1, 0), 2) * Decimal("0.25")
                if count
                else _ZERO
            )
            score = (
                item.confidence
                * abs(item.direction_bias)
                * freshness
                * _TIER_WEIGHTS[source_tier]
                * corroboration_weight
            ).quantize(Decimal("0.000001"))
            entries.append(VerifiedEvidence(
                item=item,
                provenance_status=status,
                source_tier=source_tier,
                age_seconds=recorded_age,
                freshness_score=freshness,
                corroboration_count=count,
                score=score,
            ))
        return VerificationReport(cutoff, tuple(entries), self.direction_threshold)

    def verify_for_signal(
        self,
        items: Sequence[EvidenceItem],
        signal: MarketSignal,
        *,
        provider_states: Mapping[str, ProviderAvailabilityStatus],
        provider_contracts: Mapping[
            str, tuple[EvidenceSourceType, AuthMode]
        ],
        source_tiers: Mapping[str, SourceTier],
        dead_letter_ids: frozenset[str] = frozenset(),
    ) -> VerificationReport:
        """Anchor evidence cutoff at the signal's exchange bar close, not its open timestamp.

        MarketFeatures.timestamp_ms carries candle open_time; MarketSignal.bar_close_ts
        carries Candle.close_time in epoch milliseconds. Evidence observed after that
        close is future evidence for this decision and receives zero verification score.
        """
        return self.verify(
            items,
            as_of=signal_bar_close_datetime(signal),
            provider_states=provider_states,
            provider_contracts=provider_contracts,
            source_tiers=source_tiers,
            dead_letter_ids=dead_letter_ids,
        )


class ConflictCode(StrEnum):
    OPPOSING_DIRECTIONAL_BIAS = "opposing_directional_bias"
    STALE_FRESH_DIRECTIONAL_CONFLICT = "stale_fresh_directional_conflict"
    SPOT_VENUE_PRICE_DIVERGENCE = "spot_venue_price_divergence"


@dataclass(frozen=True)
class AssetConflict:
    asset: str
    codes: tuple[ConflictCode, ...]
    evidence_ids: tuple[str, ...]
    conviction_penalty: Decimal
    hard_veto: bool
    bullish_strength: Decimal
    bearish_strength: Decimal


@dataclass(frozen=True)
class ContradictionReport:
    as_of: datetime
    conflicts: tuple[AssetConflict, ...]

    def for_asset(self, asset: str) -> AssetConflict:
        key = canonical_asset(asset)
        return next(
            (item for item in self.conflicts if canonical_asset(item.asset) == key),
            AssetConflict(key, (), (), _ZERO, False, _ZERO, _ZERO),
        )


class ContradictionDetector:
    def __init__(
        self,
        *,
        analysis_window_seconds: float = 3600,
        stale_after_seconds: float = 900,
        spot_divergence_threshold_percent: Decimal = Decimal("0.5"),
        hard_veto_directional_strength: Decimal = Decimal("0.35"),
    ) -> None:
        for name, value in (
            ("analysis_window_seconds", analysis_window_seconds),
            ("stale_after_seconds", stale_after_seconds),
        ):
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if (
            not spot_divergence_threshold_percent.is_finite()
            or spot_divergence_threshold_percent <= 0
        ):
            raise ValueError("spot divergence threshold must be finite and positive")
        if (
            not hard_veto_directional_strength.is_finite()
            or not _ZERO < hard_veto_directional_strength <= _ONE
        ):
            raise ValueError("hard veto strength must be between 0 and 1")
        self.analysis_window_seconds = analysis_window_seconds
        self.stale_after_seconds = stale_after_seconds
        self.spot_divergence_threshold_percent = spot_divergence_threshold_percent
        self.hard_veto_directional_strength = hard_veto_directional_strength

    def detect(self, report: VerificationReport) -> ContradictionReport:
        by_asset: dict[str, list[VerifiedEvidence]] = {}
        for entry in report.entries:
            if (
                entry.verified
                and entry.age_seconds is not None
                and entry.age_seconds <= self.analysis_window_seconds
            ):
                by_asset.setdefault(canonical_asset(entry.item.asset), []).append(entry)

        conflicts: list[AssetConflict] = []
        for asset, entries in sorted(by_asset.items()):
            direction_threshold = report.direction_threshold
            bullish = [
                entry for entry in entries
                if _direction(entry.item.direction_bias, direction_threshold) > 0
            ]
            bearish = [
                entry for entry in entries
                if _direction(entry.item.direction_bias, direction_threshold) < 0
            ]
            codes: list[ConflictCode] = []
            involved: set[str] = set()
            penalty = _ZERO
            bullish_fresh = sum(
                (entry.score for entry in bullish
                 if entry.age_seconds is not None
                 and entry.age_seconds <= self.stale_after_seconds),
                _ZERO,
            )
            bearish_fresh = sum(
                (entry.score for entry in bearish
                 if entry.age_seconds is not None
                 and entry.age_seconds <= self.stale_after_seconds),
                _ZERO,
            )
            hard_veto = (
                bool(bullish)
                and bool(bearish)
                and bullish_fresh >= self.hard_veto_directional_strength
                and bearish_fresh >= self.hard_veto_directional_strength
            )
            if bullish and bearish:
                codes.append(ConflictCode.OPPOSING_DIRECTIONAL_BIAS)
                involved.update(entry.item.id for entry in (*bullish, *bearish))
                penalty += Decimal("0.25")
                has_stale_fresh_pair = any(
                    (left.age_seconds or 0) > self.stale_after_seconds
                    and (right.age_seconds or 0) <= self.stale_after_seconds
                    for left in bullish for right in bearish
                ) or any(
                    (right.age_seconds or 0) > self.stale_after_seconds
                    and (left.age_seconds or 0) <= self.stale_after_seconds
                    for left in bullish for right in bearish
                )
                if has_stale_fresh_pair:
                    codes.append(ConflictCode.STALE_FRESH_DIRECTIONAL_CONFLICT)
                    penalty += Decimal("0.15")
                if hard_veto:
                    penalty = _ONE

            for entry in entries:
                spot_spread = _spot_spread_percent(entry.item)
                venue_count = entry.item.redacted_meta.get("venue_count")
                if (
                    entry.item.source_type == EvidenceSourceType.CROSS_EXCHANGE_SPOT
                    and entry.age_seconds is not None
                    and entry.age_seconds <= self.stale_after_seconds
                    and isinstance(venue_count, int)
                    and venue_count >= 2
                    and spot_spread is not None
                    and spot_spread >= self.spot_divergence_threshold_percent
                ):
                    codes.append(ConflictCode.SPOT_VENUE_PRICE_DIVERGENCE)
                    involved.add(entry.item.id)
                    penalty = min(_ONE, penalty + Decimal("0.1"))

            if codes:
                conflicts.append(AssetConflict(
                    asset=asset,
                    codes=tuple(dict.fromkeys(codes)),
                    evidence_ids=tuple(sorted(involved)),
                    conviction_penalty=min(_ONE, penalty),
                    hard_veto=hard_veto,
                    bullish_strength=bullish_fresh,
                    bearish_strength=bearish_fresh,
                ))
        return ContradictionReport(report.as_of, tuple(conflicts))


@dataclass(frozen=True)
class OpportunityCandidate:
    signal: MarketSignal
    strategy_edge: Decimal
    liquidity_score: Decimal
    maximum_spread_pct: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.signal, MarketSignal):
            raise TypeError("Opportunity candidate requires a MarketSignal")
        for name, value in (
            ("strategy_edge", self.strategy_edge),
            ("liquidity_score", self.liquidity_score),
        ):
            if not isinstance(value, Decimal):
                raise TypeError(f"{name} must be a Decimal")
            if not value.is_finite() or not _ZERO <= value <= _HUNDRED:
                raise ValueError(f"{name} must be between 0 and 100")
        if not isinstance(self.maximum_spread_pct, Decimal):
            raise TypeError("maximum_spread_pct must be a Decimal")
        if not self.maximum_spread_pct.is_finite() or self.maximum_spread_pct <= 0:
            raise ValueError("maximum_spread_pct must be finite and positive")


@dataclass(frozen=True)
class RankedOpportunity:
    signal: MarketSignal
    score: Decimal
    strategy_edge: Decimal
    liquidity_score: Decimal
    spread_health_score: Decimal
    verified_evidence_score: Decimal
    contradiction_penalty: Decimal
    hard_veto: bool


class OpportunityRanker:
    """Advisory ranking only; order approval remains exclusively in execution risk."""

    def rank_one(
        self,
        candidate: OpportunityCandidate,
        verification: VerificationReport,
        contradictions: ContradictionReport,
    ) -> RankedOpportunity:
        signal_close = signal_bar_close_datetime(candidate.signal)
        if verification.as_of != signal_close or contradictions.as_of != signal_close:
            raise ValueError("Opportunity assessments must use the signal bar-close cutoff")
        asset_key = canonical_asset(candidate.signal.asset)
        expected_direction = 1 if candidate.signal.side == "BUY" else -1
        evidence_score = min(
            _ONE,
            sum(
                (
                    entry.score for entry in verification.entries
                    if entry.verified
                    and canonical_asset(entry.item.asset) == asset_key
                    and _direction(
                        entry.item.direction_bias,
                        verification.direction_threshold,
                    )
                    == expected_direction
                ),
                _ZERO,
            ),
        )
        spread = _signal_spread(candidate.signal)
        spread_health = (
            max(_ZERO, _ONE - spread / candidate.maximum_spread_pct) * _HUNDRED
            if spread is not None
            else _ZERO
        )
        conflict = contradictions.for_asset(candidate.signal.asset)
        unpenalized = (
            candidate.strategy_edge * Decimal("0.40")
            + candidate.liquidity_score * Decimal("0.20")
            + spread_health * Decimal("0.15")
            + evidence_score * _HUNDRED * Decimal("0.25")
        )
        score = (
            _ZERO
            if conflict.hard_veto
            else unpenalized * (_ONE - conflict.conviction_penalty)
        ).quantize(Decimal("0.0001"))
        return RankedOpportunity(
            signal=candidate.signal,
            score=score,
            strategy_edge=candidate.strategy_edge,
            liquidity_score=candidate.liquidity_score,
            spread_health_score=spread_health,
            verified_evidence_score=evidence_score,
            contradiction_penalty=conflict.conviction_penalty,
            hard_veto=conflict.hard_veto,
        )

    def rank(
        self,
        candidates: Sequence[OpportunityCandidate],
        verification: VerificationReport,
        contradictions: ContradictionReport,
    ) -> tuple[RankedOpportunity, ...]:
        ranked = [
            self.rank_one(candidate, verification, contradictions)
            for candidate in candidates
        ]
        return tuple(sorted(
            ranked,
            key=lambda item: (
                -item.score,
                item.signal.bar_close_ts,
                item.signal.correlation_id,
            ),
        ))


class RiskVerdictStatus(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"
    NOT_ASSESSED = "not_assessed"


@dataclass(frozen=True)
class RiskVerdict:
    status: RiskVerdictStatus
    accepted: bool | None
    reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.status, RiskVerdictStatus):
            raise TypeError("Risk verdict status must be a RiskVerdictStatus")
        if not isinstance(self.reasons, tuple) or not all(
            isinstance(reason, str) for reason in self.reasons
        ):
            raise TypeError("Risk verdict reasons must be a tuple of strings")
        if self.status == RiskVerdictStatus.APPROVED and self.accepted is not True:
            raise ValueError("Approved risk verdict must be accepted")
        if self.status == RiskVerdictStatus.REJECTED and self.accepted is not False:
            raise ValueError("Rejected risk verdict must not be accepted")
        if self.status == RiskVerdictStatus.NOT_ASSESSED and self.accepted is not None:
            raise ValueError("Unassessed risk verdict must have no acceptance value")
        object.__setattr__(
            self,
            "reasons",
            tuple(redact_text(reason)[:512] for reason in self.reasons),
        )

    def to_record(self) -> dict[str, object]:
        return {
            "status": self.status.value,
            "accepted": self.accepted,
            "reasons": list(self.reasons),
        }

    @classmethod
    def from_record(cls, record: Mapping[str, object]) -> RiskVerdict:
        accepted = record["accepted"]
        if accepted is not None and not isinstance(accepted, bool):
            raise TypeError("Risk verdict accepted must be a bool or None")
        reasons = record["reasons"]
        if not isinstance(reasons, list) or not all(
            isinstance(reason, str) for reason in reasons
        ):
            raise TypeError("Risk verdict reasons must be a list of strings")
        return cls(
            status=RiskVerdictStatus(str(record["status"])),
            accepted=accepted,
            reasons=tuple(reasons),
        )


@dataclass(frozen=True)
class TradeBrief:
    brief_id: str
    correlation_id: str
    asset: str
    timeframe: str
    direction: OrderSide
    thesis: str
    supporting_ids: tuple[str, ...]
    conflicting_ids: tuple[str, ...]
    conflict_codes: tuple[ConflictCode, ...]
    freshness_summary: FreshnessSummary
    invalidation: str
    sizing_rationale: str
    risk_verdict: RiskVerdict
    created_at: datetime

    def __post_init__(self) -> None:
        for name, value, maximum in (
            ("brief_id", self.brief_id, 128),
            ("correlation_id", self.correlation_id, 128),
            ("asset", self.asset, 32),
            ("timeframe", self.timeframe, 16),
        ):
            if not isinstance(value, str):
                raise TypeError(f"TradeBrief {name} must be a string")
            normalized = redact_text(value).strip()
            if not normalized or len(normalized) > maximum:
                raise ValueError(f"TradeBrief {name} must contain 1-{maximum} characters")
            object.__setattr__(self, name, normalized)
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9._:-]{0,31}", self.asset.upper()):
            raise ValueError("TradeBrief asset contains unsupported characters")
        object.__setattr__(self, "asset", self.asset.upper())
        if self.direction not in ("BUY", "SELL"):
            raise ValueError("TradeBrief direction must be BUY or SELL")
        if not isinstance(self.freshness_summary, FreshnessSummary):
            raise TypeError("TradeBrief freshness_summary must be a FreshnessSummary")
        if not isinstance(self.risk_verdict, RiskVerdict):
            raise TypeError("TradeBrief risk_verdict must be a RiskVerdict")
        if not all(isinstance(item, str) and item for item in (
            *self.supporting_ids,
            *self.conflicting_ids,
        )):
            raise TypeError("TradeBrief evidence IDs must be non-empty strings")
        if not all(isinstance(code, ConflictCode) for code in self.conflict_codes):
            raise TypeError("TradeBrief conflict_codes must contain ConflictCode values")
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise ValueError("TradeBrief created_at must be timezone-aware")
        object.__setattr__(self, "created_at", self.created_at.astimezone(UTC))
        for name in ("thesis", "invalidation", "sizing_rationale"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or len(value) > 4096:
                raise ValueError(f"TradeBrief {name} must contain 1-4096 characters")
            object.__setattr__(self, name, redact_text(value.strip()))
        if len(self.supporting_ids) > 256 or len(self.conflicting_ids) > 256:
            raise ValueError("TradeBrief evidence ID list exceeds 256 entries")
        object.__setattr__(self, "supporting_ids", tuple(dict.fromkeys(self.supporting_ids)))
        object.__setattr__(self, "conflicting_ids", tuple(dict.fromkeys(self.conflicting_ids)))
        object.__setattr__(self, "conflict_codes", tuple(dict.fromkeys(self.conflict_codes)))

    def to_record(self) -> dict[str, object]:
        return {
            "brief_id": self.brief_id,
            "correlation_id": self.correlation_id,
            "asset": self.asset,
            "timeframe": self.timeframe,
            "direction": self.direction,
            "thesis": self.thesis,
            "supporting_ids": list(self.supporting_ids),
            "conflicting_ids": list(self.conflicting_ids),
            "conflict_codes": [item.value for item in self.conflict_codes],
            "freshness_summary": self.freshness_summary.to_record(),
            "invalidation": self.invalidation,
            "sizing_rationale": self.sizing_rationale,
            "risk_verdict": self.risk_verdict.to_record(),
            "created_at": self.created_at.isoformat(),
        }

    @classmethod
    def from_record(cls, record: Mapping[str, object]) -> TradeBrief:
        supporting_ids = record["supporting_ids"]
        conflicting_ids = record["conflicting_ids"]
        conflict_codes = record["conflict_codes"]
        freshness = record["freshness_summary"]
        verdict = record["risk_verdict"]
        if not all(
            isinstance(values, list)
            and all(isinstance(value, str) for value in values)
            for values in (supporting_ids, conflicting_ids, conflict_codes)
        ):
            raise TypeError("TradeBrief ID and conflict-code fields must be string lists")
        if not isinstance(freshness, Mapping) or not isinstance(verdict, Mapping):
            raise TypeError("TradeBrief nested records must be mappings")
        direction = str(record["direction"])
        if direction not in ("BUY", "SELL"):
            raise ValueError("TradeBrief direction must be BUY or SELL")
        typed_supporting_ids = _string_list(supporting_ids, "supporting_ids")
        typed_conflicting_ids = _string_list(conflicting_ids, "conflicting_ids")
        typed_conflict_codes = _string_list(conflict_codes, "conflict_codes")
        typed_direction: OrderSide = "BUY" if direction == "BUY" else "SELL"
        return cls(
            brief_id=str(record["brief_id"]),
            correlation_id=str(record["correlation_id"]),
            asset=str(record["asset"]),
            timeframe=str(record["timeframe"]),
            direction=typed_direction,
            thesis=str(record["thesis"]),
            supporting_ids=typed_supporting_ids,
            conflicting_ids=typed_conflicting_ids,
            conflict_codes=tuple(ConflictCode(code) for code in typed_conflict_codes),
            freshness_summary=FreshnessSummary.from_record(freshness),
            invalidation=str(record["invalidation"]),
            sizing_rationale=str(record["sizing_rationale"]),
            risk_verdict=RiskVerdict.from_record(verdict),
            created_at=datetime.fromisoformat(str(record["created_at"])),
        )


class TradeBriefBuilder:
    """Builds advisory briefs; risk_context.now_ms is execution time, not bar time.

    Risk-context timestamps are epoch milliseconds. Evidence cutoff remains the
    signal's bar_close_ts and is never replaced with execution or brief creation time.
    This builder reports PreTradeRiskGuard.assess; it does not place orders.
    """

    def build(
        self,
        ranked: RankedOpportunity,
        verification: VerificationReport,
        contradictions: ContradictionReport,
        *,
        invalidation: str,
        sizing_rationale: str,
        risk_guard: PreTradeRiskGuard | None = None,
        risk_intent: OrderIntent | None = None,
        risk_preview: RiskPreview | None = None,
        risk_context: OrderRiskContext | None = None,
        risk_additional_reasons: tuple[str, ...] = (),
        created_at: datetime | None = None,
    ) -> TradeBrief:
        signal = ranked.signal
        signal_close = signal_bar_close_datetime(signal)
        if verification.as_of != signal_close or contradictions.as_of != signal_close:
            raise ValueError("Brief evidence assessments must use the signal bar-close cutoff")
        risk_input_count = int(risk_intent is not None) + int(risk_preview is not None)
        if risk_input_count > 1:
            raise ValueError("Supply at most one risk intent or preview")
        risk_requested = (
            risk_guard is not None or risk_input_count > 0 or risk_context is not None
        )
        if risk_requested and (
            risk_guard is None or risk_input_count != 1 or risk_context is None
        ):
            raise ValueError(
                "Risk guard, exactly one intent or preview, and context are required together"
            )
        if not isinstance(risk_additional_reasons, tuple) or not all(
            isinstance(reason, str) for reason in risk_additional_reasons
        ):
            raise TypeError("Additional risk reasons must be a tuple of strings")
        if risk_additional_reasons and not risk_requested:
            raise ValueError("Additional risk reasons require a risk assessment")
        risk_input = risk_intent if risk_intent is not None else risk_preview
        if risk_input is not None:
            if (
                risk_input.symbol.upper() != signal.asset.upper()
                or risk_input.side != signal.side
            ):
                raise ValueError("Risk input must match the MarketSignal asset and direction")
            if risk_guard is None or risk_context is None:
                raise ValueError(
                    "Risk guard, exactly one intent or preview, and context are required together"
                )
            if risk_context.now_ms < signal.bar_close_ts:
                raise ValueError("Risk context cannot predate the signal bar close")
            reasons = tuple(dict.fromkeys((
                *risk_guard.assess(risk_input, risk_context),
                *risk_additional_reasons,
            )))
            verdict = RiskVerdict(
                RiskVerdictStatus.REJECTED if reasons else RiskVerdictStatus.APPROVED,
                not reasons,
                reasons,
            )
        else:
            verdict = RiskVerdict(RiskVerdictStatus.NOT_ASSESSED, None)

        conflict = contradictions.for_asset(signal.asset)
        direction = 1 if signal.side == "BUY" else -1
        supporting_ids = tuple(sorted(
            entry.item.id for entry in verification.entries
            if entry.verified
            and canonical_asset(entry.item.asset) == canonical_asset(signal.asset)
            and _direction(
                entry.item.direction_bias,
                verification.direction_threshold,
            ) == direction
            and entry.score > 0
            and entry.age_seconds is not None
            and entry.age_seconds <= 3600
        ))
        freshness = verification.freshness_summary(
            signal.asset,
            stale_after_seconds=900,
        )
        timestamp = _utc_datetime(
            created_at if created_at is not None else datetime.now(UTC),
            "TradeBrief creation timestamp",
        )
        thesis = (
            f"{signal.side} {signal.asset} {signal.timeframe} {signal.setup_type}; "
            f"rank {ranked.score}; strategy edge {ranked.strategy_edge}; "
            f"liquidity {ranked.liquidity_score}; spread health "
            f"{ranked.spread_health_score}; verified directional evidence "
            f"{ranked.verified_evidence_score}; contradiction penalty "
            f"{ranked.contradiction_penalty}."
        )
        signature = json.dumps(
            [
                signal.correlation_id,
                timestamp.isoformat(),
                supporting_ids,
                conflict.evidence_ids,
                [code.value for code in conflict.codes],
                verdict.status.value,
                verdict.reasons,
                thesis,
                invalidation,
                sizing_rationale,
                str(ranked.score),
            ],
            separators=(",", ":"),
        )
        brief_id = str(uuid5(NAMESPACE_URL, "saktrix-trade-brief:" + signature))
        return TradeBrief(
            brief_id=brief_id,
            correlation_id=signal.correlation_id,
            asset=signal.asset,
            timeframe=signal.timeframe,
            direction=signal.side,
            thesis=thesis,
            supporting_ids=supporting_ids,
            conflicting_ids=conflict.evidence_ids,
            conflict_codes=conflict.codes,
            freshness_summary=freshness,
            invalidation=invalidation,
            sizing_rationale=sizing_rationale,
            risk_verdict=verdict,
            created_at=timestamp,
        )


def signal_bar_close_datetime(signal: MarketSignal) -> datetime:
    """MarketSignal.bar_close_ts is epoch milliseconds from Candle.close_time.

    Strategy feature timestamps refer to Candle.open_time; they are intentionally
    not used as the evidence cutoff.
    """
    if signal.bar_close_ts < 0:
        raise ValueError("MarketSignal bar_close_ts must be non-negative milliseconds")
    seconds, milliseconds = divmod(signal.bar_close_ts, 1000)
    return datetime.fromtimestamp(seconds, UTC).replace(
        microsecond=milliseconds * 1000
    )


def canonical_asset(asset: str) -> str:
    normalized = asset.upper()
    for quote in _QUOTE_ASSETS:
        if normalized.endswith(quote) and len(normalized) > len(quote):
            return normalized[:-len(quote)]
    return normalized


def _direction(bias: Decimal, threshold: Decimal) -> int:
    if bias >= threshold:
        return 1
    if bias <= -threshold:
        return -1
    return 0


def _decimal_score(value: float) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.000001"))


def _signal_spread(signal: MarketSignal) -> Decimal | None:
    value = signal.indicators_snapshot.get("spread_pct")
    if value is None or value.casefold() == "missing":
        return None
    try:
        spread = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("MarketSignal spread_pct must be a decimal or missing") from exc
    if not spread.is_finite() or spread < 0:
        raise ValueError("MarketSignal spread_pct must be finite and non-negative")
    return spread


def _spot_spread_percent(item: EvidenceItem) -> Decimal | None:
    raw = item.redacted_meta.get("midpoint_spread_percent")
    if raw is None:
        return None
    try:
        spread = Decimal(str(raw))
    except InvalidOperation:
        return None
    return spread if spread.is_finite() and spread >= 0 else None


def _utc_datetime(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{label} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must be timezone-aware")
    return value.astimezone(UTC)


def _record_int(record: Mapping[str, object], key: str) -> int:
    value = record[key]
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"TradeBrief {key} must be an integer")
    return value


def _string_list(value: object, field_name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) for item in value
    ):
        raise TypeError(f"TradeBrief {field_name} must be a list of strings")
    return tuple(value)
