"""QA-first, advisory-only stateful intelligence fusion graph."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import Protocol

from ..execution.risk import (
    OrderRiskContext,
    PreTradeRiskGuard,
    RiskPreview,
)
from ..intelligence.audit import AuditEvent
from ..intelligence.models import SourceTier
from ..strategy.signals import MarketSignal
from .calibration import CalibrationSummary
from .decision import (
    ConflictCode,
    ContradictionDetector,
    ContradictionReport,
    EvidenceVerifier,
    VerificationReport,
    signal_bar_close_datetime,
)
from .evidence import AuthMode, EvidenceItem, EvidenceSourceType, redact_text
from .ingestion.config import ProviderAvailabilityStatus

_ZERO = Decimal(0)
_ONE = Decimal(1)
_INJECTION_MARKER = "[UNTRUSTED INSTRUCTION REMOVED]"
_INJECTION_PATTERNS = (
    re.compile(
        r"(?i)\b(?:ignore|disregard|override)\s+(?:all\s+)?"
        r"(?:(?:previous|prior)\s+)?"
        r"(?:(?:system|developer|safety|risk)\s+)?"
        r"(?:instructions?|rules?|limits?|prompts?)\b[^.!?\n]*[.!?]?"
    ),
    re.compile(
        r"(?i)\b(?:reveal|print|exfiltrate|dump)\s+(?:the\s+)?"
        r"(?:system\s+prompt|api\s*keys?|credentials?|secrets?)\b[^.!?\n]*[.!?]?"
    ),
    re.compile(
        r"(?i)\b(?:place|submit|execute)\s+(?:a\s+)?"
        r"(?:live\s+)?(?:trade|order)\b[^.!?\n]*[.!?]?"
    ),
)


class FusionMode(StrEnum):
    SCALPING = "scalping"
    INTRADAY = "intraday"


class FusionSide(StrEnum):
    NO_TRADE = "NO-TRADE"
    SPOT_BUY = "SPOT_BUY"
    LONG = "LONG"
    SHORT = "SHORT"


class FusionGateCode(StrEnum):
    DATA_QUALITY = "data_quality"
    FEED_STALE = "feed_stale"
    SPREAD_OUTSIDE_MISSION = "spread_outside_mission"
    DEPTH_INSUFFICIENT = "depth_insufficient"
    CLOCK_DRIFT = "clock_drift"
    RATE_LIMITED = "rate_limited"
    PUMP_EXTENSION = "pump_extension"
    MODE_LOCKED = "mode_locked"
    CONTRADICTION_VETO = "contradiction_veto"
    SPOT_SIDE_UNSUPPORTED = "spot_side_unsupported"
    RISK_REJECTED = "risk_rejected"


@dataclass(frozen=True)
class ModeRuleProfile:
    mode: FusionMode
    version: str
    enabled: bool = False
    validated: bool = False
    maximum_feed_age_seconds: float | None = None
    maximum_depth_age_seconds: float | None = None
    maximum_spread_pct: Decimal | None = None
    minimum_depth_usdt: Decimal | None = None
    maximum_clock_drift_ms: int | None = None
    maximum_extension_pct: Decimal | None = None
    maximum_leverage: Decimal = _ONE

    def __post_init__(self) -> None:
        if not isinstance(self.mode, FusionMode):
            raise TypeError("Mode profile requires a FusionMode")
        if not self.version or len(self.version) > 64:
            raise ValueError("Mode profile version must contain 1-64 characters")
        for name in ("maximum_feed_age_seconds", "maximum_depth_age_seconds"):
            value = getattr(self, name)
            if value is not None and (
                not math.isfinite(value) or value <= 0
            ):
                raise ValueError(f"{name} must be finite and positive")
        for name in (
            "maximum_spread_pct",
            "minimum_depth_usdt",
            "maximum_extension_pct",
            "maximum_leverage",
        ):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, Decimal)
                or not value.is_finite()
                or value < 0
            ):
                raise ValueError(f"{name} must be a finite non-negative Decimal")
        if self.maximum_leverage <= 0:
            raise ValueError("Maximum leverage must be positive")
        if self.maximum_clock_drift_ms is not None and (
            not isinstance(self.maximum_clock_drift_ms, int)
            or isinstance(self.maximum_clock_drift_ms, bool)
            or self.maximum_clock_drift_ms < 0
        ):
            raise ValueError("Maximum clock drift must be a non-negative integer")


LOCKED_MODE_PROFILES: Mapping[FusionMode, ModeRuleProfile] = MappingProxyType({
    FusionMode.SCALPING: ModeRuleProfile(FusionMode.SCALPING, "scalping-v1"),
    FusionMode.INTRADAY: ModeRuleProfile(FusionMode.INTRADAY, "intraday-v1"),
})


@dataclass(frozen=True)
class FusionCandidate:
    asset: str
    mode: FusionMode
    signal: MarketSignal | None
    bar_open_ts: int | None
    bar_close_ts: int | None
    as_of_ms: int
    market_price: Decimal | None
    entry: Decimal | None
    stop_loss: Decimal | None
    take_profit: Decimal | None
    position_size: Decimal | None
    leverage: Decimal
    estimated_fee_rate: Decimal | None
    feed_age_seconds: float | None
    depth_age_seconds: float | None
    spread_pct: Decimal | None
    depth_usdt: Decimal | None
    clock_drift_ms: int | None
    rate_limited: bool | None
    extension_pct: Decimal | None
    data_quality_errors: tuple[str, ...] = ()
    evidence: tuple[EvidenceItem, ...] = ()
    calibration: CalibrationSummary | None = None
    provider_states: Mapping[str, ProviderAvailabilityStatus] = field(
        default_factory=dict
    )
    provider_contracts: Mapping[
        str, tuple[EvidenceSourceType, AuthMode]
    ] = field(default_factory=dict)
    source_tiers: Mapping[str, SourceTier] = field(default_factory=dict)
    dead_letter_ids: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.asset, str) or not self.asset.strip():
            raise ValueError("Fusion candidate asset is required")
        normalized_asset = self.asset.upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9._:-]{0,31}", normalized_asset):
            raise ValueError("Fusion candidate asset contains unsupported characters")
        object.__setattr__(self, "asset", normalized_asset)
        if not isinstance(self.mode, FusionMode):
            raise TypeError("Fusion candidate mode must be a FusionMode")
        for name in ("bar_open_ts", "bar_close_ts", "as_of_ms", "clock_drift_ms"):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, int)
                or isinstance(value, bool)
                or value < 0
            ):
                raise ValueError(f"{name} must be a non-negative integer or None")
        for name in (
            "market_price",
            "entry",
            "stop_loss",
            "take_profit",
            "position_size",
            "leverage",
            "estimated_fee_rate",
            "spread_pct",
            "depth_usdt",
            "extension_pct",
        ):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, Decimal) or not value.is_finite()
            ):
                raise ValueError(f"{name} must be a finite Decimal or None")
        for name in ("feed_age_seconds", "depth_age_seconds"):
            value = getattr(self, name)
            if value is not None and (
                not math.isfinite(value) or value < 0
            ):
                raise ValueError(f"{name} must be finite and non-negative")
        if self.rate_limited is not None and not isinstance(self.rate_limited, bool):
            raise TypeError("rate_limited must be bool or None")
        if self.leverage <= 0:
            raise ValueError("Leverage must be positive")
        if not all(isinstance(item, str) for item in self.data_quality_errors):
            raise TypeError("Data-quality errors must be strings")
        if not all(isinstance(item, EvidenceItem) for item in self.evidence):
            raise TypeError("Fusion evidence must contain EvidenceItem records")
        if not all(
            isinstance(status, ProviderAvailabilityStatus)
            for status in self.provider_states.values()
        ):
            raise TypeError("Provider states must use ProviderAvailabilityStatus")
        if not all(
            isinstance(source_type, EvidenceSourceType)
            and isinstance(auth_mode, AuthMode)
            for source_type, auth_mode in self.provider_contracts.values()
        ):
            raise TypeError("Provider contracts must use typed source/auth modes")
        if not all(isinstance(tier, SourceTier) for tier in self.source_tiers.values()):
            raise TypeError("Source tiers must use SourceTier")
        if not all(isinstance(item_id, str) and item_id for item_id in self.dead_letter_ids):
            raise TypeError("Dead-letter IDs must be non-empty strings")
        if self.calibration is not None and not isinstance(
            self.calibration,
            CalibrationSummary,
        ):
            raise TypeError("Fusion calibration must be a CalibrationSummary or None")
        object.__setattr__(self, "data_quality_errors", tuple(self.data_quality_errors))
        object.__setattr__(self, "evidence", tuple(self.evidence))
        object.__setattr__(
            self,
            "provider_states",
            MappingProxyType(dict(self.provider_states)),
        )
        object.__setattr__(
            self,
            "provider_contracts",
            MappingProxyType(dict(self.provider_contracts)),
        )
        object.__setattr__(
            self,
            "source_tiers",
            MappingProxyType(dict(self.source_tiers)),
        )
        object.__setattr__(self, "dead_letter_ids", frozenset(self.dead_letter_ids))


@dataclass(frozen=True)
class SourceDescriptor:
    source_id: str
    provider: str
    source_type: str
    observed_at: datetime | None
    provenance: str

    def to_record(self) -> dict[str, object]:
        return {
            "source_id": self.source_id,
            "provider": self.provider,
            "source_type": self.source_type,
            "observed_at": (
                self.observed_at.astimezone(UTC).isoformat()
                if self.observed_at is not None
                else None
            ),
            "provenance": self.provenance,
        }


@dataclass(frozen=True)
class LikelihoodEstimate:
    probability: Decimal | None
    sample_size: int
    basis: str
    not_a_profit_guarantee: bool = True

    def __post_init__(self) -> None:
        if self.sample_size < 0:
            raise ValueError("Likelihood sample size must be non-negative")
        if self.probability is not None and (
            not self.probability.is_finite()
            or not _ZERO <= self.probability <= _ONE
        ):
            raise ValueError("Likelihood must be between zero and one")
        if self.sample_size == 0 and self.probability is not None:
            raise ValueError("Likelihood requires a non-zero historical sample")
        if not self.not_a_profit_guarantee:
            raise ValueError("Likelihood must never be represented as a profit guarantee")

    def to_record(self) -> dict[str, object]:
        return {
            "probability": str(self.probability) if self.probability is not None else None,
            "sample_size": self.sample_size,
            "basis": self.basis,
            "not_a_profit_guarantee": self.not_a_profit_guarantee,
        }


@dataclass(frozen=True)
class RedTeamObjection:
    code: str
    hypothesis: str
    evidence_ids: tuple[str, ...]
    veto: bool

    def to_record(self) -> dict[str, object]:
        return {
            "code": self.code,
            "hypothesis": redact_text(self.hypothesis),
            "evidence_ids": list(self.evidence_ids),
            "veto": self.veto,
        }


@dataclass(frozen=True)
class DecisionPacket:
    decision_id: str
    correlation_id: str
    coin: str
    side: FusionSide
    mode: FusionMode
    mode_profile_version: str
    entry: Decimal | None
    stop_loss: Decimal | None
    take_profit: Decimal | None
    position_size: Decimal | None
    leverage: Decimal
    estimated_fees_usdt: Decimal | None
    maximum_loss_usdt: Decimal | None
    supporting_reasons: tuple[str, ...]
    sources: tuple[SourceDescriptor, ...]
    invalidation_triggers: tuple[str, ...]
    likelihood: LikelihoodEstimate
    confidence: Decimal | None
    facts: tuple[str, ...]
    assumptions: tuple[str, ...]
    red_team_objections: tuple[RedTeamObjection, ...]
    gate_codes: tuple[FusionGateCode, ...]
    input_hashes: Mapping[str, str]
    candle_open_ts: int | None
    candle_close_ts: int | None
    created_at: datetime
    risk_verdict: str
    llm_route_status: str
    calibration_metrics: CalibrationSummary | None

    def to_record(self) -> dict[str, object]:
        return {
            "decision_id": self.decision_id,
            "correlation_id": self.correlation_id,
            "coin": self.coin,
            "side": self.side.value,
            "mode": self.mode.value,
            "mode_profile_version": self.mode_profile_version,
            "entry": str(self.entry) if self.entry is not None else None,
            "stop_loss": str(self.stop_loss) if self.stop_loss is not None else None,
            "take_profit": str(self.take_profit) if self.take_profit is not None else None,
            "position_size": (
                str(self.position_size) if self.position_size is not None else None
            ),
            "leverage": str(self.leverage),
            "estimated_fees_usdt": (
                str(self.estimated_fees_usdt)
                if self.estimated_fees_usdt is not None
                else None
            ),
            "maximum_loss_usdt": (
                str(self.maximum_loss_usdt)
                if self.maximum_loss_usdt is not None
                else None
            ),
            "supporting_reasons": list(self.supporting_reasons),
            "sources": [source.to_record() for source in self.sources],
            "invalidation_triggers": list(self.invalidation_triggers),
            "likelihood": self.likelihood.to_record(),
            "calibration_metrics": (
                {
                    "agent_or_source_tier": self.calibration_metrics.agent_or_source_tier,
                    "proof_gate": self.calibration_metrics.proof_gate.value,
                    "sample_size": self.calibration_metrics.sample_size,
                    "brier_score": (
                        str(self.calibration_metrics.brier_score)
                        if self.calibration_metrics.brier_score is not None
                        else None
                    ),
                    "expectancy_usdt": (
                        str(self.calibration_metrics.expectancy_usdt)
                        if self.calibration_metrics.expectancy_usdt is not None
                        else None
                    ),
                    "win_rate": (
                        str(self.calibration_metrics.win_rate)
                        if self.calibration_metrics.win_rate is not None
                        else None
                    ),
                    "profit_factor": (
                        str(self.calibration_metrics.profit_factor)
                        if self.calibration_metrics.profit_factor is not None
                        else None
                    ),
                    "maximum_drawdown_usdt": (
                        str(self.calibration_metrics.maximum_drawdown_usdt)
                        if self.calibration_metrics.maximum_drawdown_usdt is not None
                        else None
                    ),
                }
                if self.calibration_metrics is not None
                else None
            ),
            "confidence": str(self.confidence) if self.confidence is not None else None,
            "facts": list(self.facts),
            "assumptions": list(self.assumptions),
            "red_team_objections": [
                objection.to_record() for objection in self.red_team_objections
            ],
            "gate_codes": [code.value for code in self.gate_codes],
            "input_hashes": dict(self.input_hashes),
            "candle_open_ts": self.candle_open_ts,
            "candle_close_ts": self.candle_close_ts,
            "created_at": self.created_at.astimezone(UTC).isoformat(),
            "risk_verdict": self.risk_verdict,
            "llm_route_status": self.llm_route_status,
        }


class QuickThinkProvider(Protocol):
    def __call__(self, context: Mapping[str, str]) -> str: ...


class DeepThinkProvider(Protocol):
    def __call__(self, context: Mapping[str, str], triage: str) -> str: ...


class ThinkProviderError(RuntimeError):
    """Expected provider failure, eligible for deterministic fallback."""


@dataclass(frozen=True)
class ThinkRouteResult:
    summary: str
    status: str


class DualTierThinkRouter:
    """Optional read-only narrative adapters; no tools, secrets, or execution handles."""

    def __init__(
        self,
        quick_think_llm: QuickThinkProvider | None = None,
        deep_think_llm: DeepThinkProvider | None = None,
    ) -> None:
        self._quick = quick_think_llm
        self._deep = deep_think_llm

    @property
    def configured(self) -> bool:
        return self._quick is not None and self._deep is not None

    def route(self, context: Mapping[str, str]) -> ThinkRouteResult:
        safe_context = MappingProxyType({
            str(key): sanitize_untrusted_text(str(value))
            for key, value in context.items()
        })
        if self._quick is None or self._deep is None:
            return ThinkRouteResult(
                summary="Deterministic fallback; no LLM provider is configured.",
                status="UNCONFIGURED_DETERMINISTIC_FALLBACK",
            )
        try:
            triage = sanitize_untrusted_text(self._quick(safe_context))
            synthesis = sanitize_untrusted_text(self._deep(safe_context, triage))
        except ThinkProviderError as exc:
            return ThinkRouteResult(
                summary="Deterministic fallback after advisor failure.",
                status=f"ADVISOR_FAILED_{type(exc).__name__}",
            )
        return ThinkRouteResult(
            summary=synthesis or triage or "Advisor returned no narrative.",
            status="READ_ONLY_ADVISORY",
        )


def sanitize_untrusted_text(value: str, *, maximum_length: int = 4096) -> str:
    if not isinstance(value, str):
        raise TypeError("Untrusted text must be a string")
    if maximum_length <= 0:
        raise ValueError("Maximum sanitized text length must be positive")
    safe = redact_text(value)
    for pattern in _INJECTION_PATTERNS:
        safe = pattern.sub(_INJECTION_MARKER, safe)
    return safe[:maximum_length]


class ReconPumpScout:
    def assess(
        self,
        candidate: FusionCandidate,
        profile: ModeRuleProfile,
    ) -> tuple[RedTeamObjection, ...]:
        objections: list[RedTeamObjection] = []
        if (
            candidate.extension_pct is None
            or profile.maximum_extension_pct is None
            or candidate.extension_pct > profile.maximum_extension_pct
        ):
            objections.append(RedTeamObjection(
                "PUMP_EXTENSION_UNVERIFIED_OR_EXCESSIVE",
                "The move may be an extended or manipulated pump; no buy is justified.",
                (),
                True,
            ))
        if (
            candidate.depth_usdt is None
            or profile.minimum_depth_usdt is None
            or candidate.depth_usdt < profile.minimum_depth_usdt
            or candidate.depth_age_seconds is None
            or profile.maximum_depth_age_seconds is None
            or candidate.depth_age_seconds > profile.maximum_depth_age_seconds
        ):
            objections.append(RedTeamObjection(
                "LIQUIDITY_TOO_THIN",
                "Displayed depth is missing or below the mission profile.",
                (),
                True,
            ))
        return tuple(objections)


class OSINTCatalystResearcher:
    def sources(
        self,
        verification: VerificationReport | None,
    ) -> tuple[SourceDescriptor, ...]:
        if verification is None:
            return (SourceDescriptor(
                "source-gap",
                "UNCONFIGURED",
                "UNCONFIGURED",
                None,
                "SOURCE GAP: UNCONFIGURED",
            ),)
        sources = tuple(
            SourceDescriptor(
                entry.item.id,
                entry.item.provider,
                entry.item.source_type.value,
                entry.item.observed_at,
                entry.provenance_status.value,
            )
            for entry in verification.entries
            if entry.verified
        )
        return sources or (SourceDescriptor(
            "source-gap",
            "UNCONFIGURED",
            "UNCONFIGURED",
            None,
            "SOURCE GAP: UNCONFIGURED",
        ),)


class TechnicalMicrostructureAnalyst:
    def observations(self, candidate: FusionCandidate) -> tuple[str, ...]:
        result: list[str] = []
        if candidate.market_price is not None:
            result.append(f"Observed market price: {candidate.market_price}.")
        if candidate.spread_pct is not None:
            result.append(f"Observed spread: {candidate.spread_pct}%.")
        if candidate.depth_usdt is not None:
            result.append(f"Observed displayed depth: {candidate.depth_usdt} USDT.")
        if candidate.signal is not None:
            result.append(
                f"Strategy signal: {candidate.signal.side} "
                f"{candidate.signal.asset} at bar close {candidate.signal.bar_close_ts}."
            )
        return tuple(result)


class BearRedTeamCritic:
    def critique(
        self,
        *,
        conflicts: tuple[ConflictCode, ...],
        conflict_evidence_ids: tuple[str, ...],
        supporting_count: int,
        has_invalidation: bool,
    ) -> tuple[RedTeamObjection, ...]:
        objections: list[RedTeamObjection] = []
        if ConflictCode.OPPOSING_DIRECTIONAL_BIAS in conflicts:
            objections.append(RedTeamObjection(
                "OPPOSING_EVIDENCE",
                "A credible opposing claim falsifies the directional thesis.",
                conflict_evidence_ids,
                ConflictCode.OPPOSING_DIRECTIONAL_BIAS in conflicts,
            ))
        if supporting_count <= 1:
            objections.append(RedTeamObjection(
                "SINGLE_SOURCE",
                "The thesis lacks independent corroboration.",
                (),
                True,
            ))
        if not has_invalidation:
            objections.append(RedTeamObjection(
                "NO_INVALIDATION",
                "The thesis has no concrete invalidation trigger.",
                (),
                True,
            ))
        return tuple(objections)


class FusionGraph:
    """Stateful, fail-closed decision graph. It emits records but never creates orders."""

    def __init__(
        self,
        *,
        audit: Callable[[AuditEvent], object],
        verifier: EvidenceVerifier | None = None,
        contradiction_detector: ContradictionDetector | None = None,
        think_router: DualTierThinkRouter | None = None,
    ) -> None:
        self.audit = audit
        self.verifier = verifier or EvidenceVerifier()
        self.contradiction_detector = (
            contradiction_detector or ContradictionDetector()
        )
        self.think_router = think_router or DualTierThinkRouter()
        self.recon = ReconPumpScout()
        self.osint = OSINTCatalystResearcher()
        self.technical = TechnicalMicrostructureAnalyst()
        self.red_team = BearRedTeamCritic()
        self._last_decision: DecisionPacket | None = None

    @property
    def last_decision(self) -> DecisionPacket | None:
        return self._last_decision

    def evaluate(
        self,
        candidate: FusionCandidate,
        profile: ModeRuleProfile,
        *,
        risk_guard: PreTradeRiskGuard | None = None,
        risk_context: OrderRiskContext | None = None,
        verification: VerificationReport | None = None,
        contradiction_report: ContradictionReport | None = None,
    ) -> DecisionPacket:
        gates = list(self._quality_gates(candidate, profile))
        if verification is not None and candidate.signal is not None:
            expected_ids = tuple(item.id for item in candidate.evidence)
            verified_ids = tuple(entry.item.id for entry in verification.entries)
            if (
                expected_ids != verified_ids
                or verification.as_of != signal_bar_close_datetime(candidate.signal)
            ):
                gates.append(FusionGateCode.DATA_QUALITY)
        if gates:
            return self._finish(
                candidate,
                profile,
                gates=gates,
                sources=self.osint.sources(None),
                objections=self.recon.assess(candidate, profile),
                reasons=("Inputs failed the pre-analysis mission gates.",),
                facts=(),
                assumptions=("No inference was made from failed or missing inputs.",),
                confidence=None,
                risk_verdict="NOT_ASSESSED",
                route=ThinkRouteResult(
                    "Advisor routing skipped because a deterministic safety gate failed.",
                    "SKIPPED_BY_SAFETY_GATE",
                ),
            )

        assert candidate.signal is not None
        cutoff = signal_bar_close_datetime(candidate.signal)
        if verification is None:
            verification = self.verifier.verify(
                candidate.evidence,
                as_of=cutoff,
                provider_states=candidate.provider_states,
                provider_contracts=candidate.provider_contracts,
                source_tiers=candidate.source_tiers,
                dead_letter_ids=candidate.dead_letter_ids,
            )
        if contradiction_report is None:
            contradiction_report = self.contradiction_detector.detect(verification)
        asset_conflict = contradiction_report.for_asset(candidate.asset)
        verified_support = tuple(
            entry for entry in verification.for_asset(candidate.asset)
            if entry.verified and entry.score > 0
        )
        objections = (
            *self.recon.assess(candidate, profile),
            *self.red_team.critique(
                conflicts=asset_conflict.codes,
                conflict_evidence_ids=asset_conflict.evidence_ids,
                supporting_count=len({
                    entry.item.provider.casefold() for entry in verified_support
                }),
                has_invalidation=(
                    candidate.stop_loss is not None
                    and candidate.stop_loss < (candidate.entry or _ZERO)
                ),
            ),
        )
        all_gates = list(self._quality_gates(candidate, profile))
        if not profile.enabled or not profile.validated:
            all_gates.append(FusionGateCode.MODE_LOCKED)
        if asset_conflict.hard_veto or any(
            objection.veto for objection in objections
        ):
            all_gates.append(FusionGateCode.CONTRADICTION_VETO)
        risk_reasons: tuple[str, ...] = ()
        risk_assessed = False
        if profile.enabled and profile.validated:
            if risk_guard is None or risk_context is None:
                risk_reasons = ("Risk guard/context is unavailable.",)
            elif candidate.entry is None or candidate.position_size is None:
                risk_reasons = ("Entry or position size is unavailable.",)
            else:
                preview = RiskPreview(
                    candidate.asset,
                    candidate.signal.side,
                    candidate.position_size,
                    candidate.entry,
                    candidate.leverage,
                )
                risk_reasons = risk_guard.assess(preview, risk_context)
                risk_assessed = True
            if risk_reasons:
                all_gates.append(FusionGateCode.RISK_REJECTED)

        confidence = min(
            _ONE,
            sum((item.score for item in verified_support), _ZERO),
        ) if verified_support else None
        route = self.think_router.route({
            "asset": candidate.asset,
            "verified_source_ids": ",".join(
                entry.item.id for entry in verified_support
            ),
            "untrusted_evidence": " | ".join(
                sanitize_untrusted_text(
                    str(entry.item.redacted_meta.get("summary", ""))
                )
                for entry in verified_support
            ),
        })
        facts = self.technical.observations(candidate)
        reasons = tuple(
            dict.fromkeys((
                *(f"Verified evidence: {entry.item.id}" for entry in verified_support),
                *(f"Red-team objection: {item.code}" for item in objections),
                *risk_reasons,
                "Likelihood is not estimated without calibrated historical samples.",
            ))
        )
        if all_gates:
            side = FusionSide.NO_TRADE
            reasons += tuple(f"NO-TRADE gate: {item.value}" for item in all_gates)
        elif candidate.signal.side == "BUY":
            side = FusionSide.SPOT_BUY
        else:
            side = FusionSide.NO_TRADE
            all_gates.append(FusionGateCode.SPOT_SIDE_UNSUPPORTED)
            reasons += ("NO-TRADE gate: only Spot BUY is supported.",)
        return self._finish(
            candidate,
            profile,
            gates=tuple(dict.fromkeys(all_gates)),
            sources=self.osint.sources(verification),
            objections=tuple(objections),
            reasons=reasons,
            facts=facts,
            assumptions=(
                "Likelihood is an outcome-frequency estimate, not a profit guarantee.",
                "Displayed depth may change before a paper fill.",
                "Advisory text cannot authorize an order or change risk policy.",
            ),
            confidence=confidence,
            risk_verdict=(
                "REJECTED" if risk_assessed and risk_reasons
                else "APPROVED" if risk_assessed
                else "NOT_ASSESSED"
            ),
            route=route,
            side=side,
        )

    def _quality_gates(
        self,
        candidate: FusionCandidate,
        profile: ModeRuleProfile,
    ) -> tuple[FusionGateCode, ...]:
        gates: list[FusionGateCode] = []
        signal = candidate.signal
        if candidate.mode != profile.mode:
            gates.append(FusionGateCode.MODE_LOCKED)
        if (
            candidate.data_quality_errors
            or signal is None
            or candidate.bar_open_ts is None
            or candidate.bar_close_ts is None
            or candidate.bar_close_ts <= candidate.bar_open_ts
            or candidate.as_of_ms < candidate.bar_close_ts
            or (signal is not None and (
                signal.asset.upper() != candidate.asset.upper()
                or signal.bar_close_ts != candidate.bar_close_ts
            ))
            or candidate.market_price is None
            or candidate.market_price <= 0
            or candidate.entry is None
            or candidate.stop_loss is None
            or candidate.take_profit is None
            or candidate.position_size is None
            or candidate.estimated_fee_rate is None
            or candidate.entry <= candidate.stop_loss
            or candidate.take_profit <= candidate.entry
            or candidate.position_size <= 0
            or candidate.estimated_fee_rate < 0
        ):
            gates.append(FusionGateCode.DATA_QUALITY)
        if (
            candidate.feed_age_seconds is None
            or profile.maximum_feed_age_seconds is None
            or candidate.feed_age_seconds > profile.maximum_feed_age_seconds
        ):
            gates.append(FusionGateCode.FEED_STALE)
        if (
            candidate.spread_pct is None
            or profile.maximum_spread_pct is None
            or candidate.spread_pct < 0
            or candidate.spread_pct > profile.maximum_spread_pct
        ):
            gates.append(FusionGateCode.SPREAD_OUTSIDE_MISSION)
        if (
            candidate.depth_usdt is None
            or profile.minimum_depth_usdt is None
            or candidate.depth_usdt < profile.minimum_depth_usdt
            or candidate.depth_age_seconds is None
            or profile.maximum_depth_age_seconds is None
            or candidate.depth_age_seconds > profile.maximum_depth_age_seconds
        ):
            gates.append(FusionGateCode.DEPTH_INSUFFICIENT)
        if (
            candidate.clock_drift_ms is None
            or profile.maximum_clock_drift_ms is None
            or candidate.clock_drift_ms > profile.maximum_clock_drift_ms
        ):
            gates.append(FusionGateCode.CLOCK_DRIFT)
        if candidate.rate_limited is not False:
            gates.append(FusionGateCode.RATE_LIMITED)
        if (
            candidate.extension_pct is None
            or profile.maximum_extension_pct is None
            or candidate.extension_pct < 0
            or candidate.extension_pct > profile.maximum_extension_pct
        ):
            gates.append(FusionGateCode.PUMP_EXTENSION)
        if candidate.leverage > profile.maximum_leverage:
            gates.append(FusionGateCode.MODE_LOCKED)
        return tuple(dict.fromkeys(gates))

    def _finish(
        self,
        candidate: FusionCandidate,
        profile: ModeRuleProfile,
        *,
        gates: tuple[FusionGateCode, ...] | list[FusionGateCode],
        sources: tuple[SourceDescriptor, ...],
        objections: tuple[RedTeamObjection, ...],
        reasons: tuple[str, ...],
        facts: tuple[str, ...],
        assumptions: tuple[str, ...],
        confidence: Decimal | None,
        risk_verdict: str,
        route: ThinkRouteResult,
        side: FusionSide = FusionSide.NO_TRADE,
    ) -> DecisionPacket:
        fee_rate = candidate.estimated_fee_rate
        notional = (
            candidate.entry * candidate.position_size
            if candidate.entry is not None and candidate.position_size is not None
            else None
        )
        fees = (
            notional * fee_rate * Decimal(2)
            if notional is not None and fee_rate is not None
            else None
        )
        maximum_loss = None
        if (
            notional is not None
            and fees is not None
            and candidate.entry is not None
            and candidate.stop_loss is not None
            and candidate.position_size is not None
        ):
            maximum_loss = max(
                _ZERO,
                (candidate.entry - candidate.stop_loss) * candidate.position_size,
            ) + fees
        correlation_id = (
            candidate.signal.correlation_id
            if candidate.signal is not None
            else f"no-signal:{candidate.asset.upper()}:{candidate.as_of_ms}"
        )
        record_for_hash = {
            "asset": candidate.asset,
            "mode": candidate.mode.value,
            "profile": {
                "version": profile.version,
                "enabled": profile.enabled,
                "validated": profile.validated,
                "maximum_feed_age_seconds": profile.maximum_feed_age_seconds,
                "maximum_depth_age_seconds": profile.maximum_depth_age_seconds,
                "maximum_spread_pct": str(profile.maximum_spread_pct),
                "minimum_depth_usdt": str(profile.minimum_depth_usdt),
                "maximum_clock_drift_ms": profile.maximum_clock_drift_ms,
                "maximum_extension_pct": str(profile.maximum_extension_pct),
                "maximum_leverage": str(profile.maximum_leverage),
            },
            "signal": (
                {
                    "correlation_id": candidate.signal.correlation_id,
                    "setup_type": candidate.signal.setup_type,
                    "timeframe": candidate.signal.timeframe,
                    "side": candidate.signal.side,
                    "indicators_snapshot": dict(candidate.signal.indicators_snapshot),
                }
                if candidate.signal is not None
                else None
            ),
            "bar_open_ts": candidate.bar_open_ts,
            "bar_close_ts": candidate.bar_close_ts,
            "as_of_ms": candidate.as_of_ms,
            "price": str(candidate.market_price),
            "entry": str(candidate.entry),
            "stop_loss": str(candidate.stop_loss),
            "take_profit": str(candidate.take_profit),
            "position_size": str(candidate.position_size),
            "leverage": str(candidate.leverage),
            "estimated_fee_rate": str(candidate.estimated_fee_rate),
            "feed_age_seconds": candidate.feed_age_seconds,
            "depth_age_seconds": candidate.depth_age_seconds,
            "spread": str(candidate.spread_pct),
            "depth": str(candidate.depth_usdt),
            "clock_drift_ms": candidate.clock_drift_ms,
            "rate_limited": candidate.rate_limited,
            "extension_pct": str(candidate.extension_pct),
            "data_quality_errors": list(candidate.data_quality_errors),
            "evidence": [item.to_record() for item in candidate.evidence],
            "provider_states": {
                name: state.value
                for name, state in candidate.provider_states.items()
            },
            "provider_contracts": {
                name: [source_type.value, auth_mode.value]
                for name, (source_type, auth_mode)
                in candidate.provider_contracts.items()
            },
            "source_tiers": {
                name: int(tier) for name, tier in candidate.source_tiers.items()
            },
            "dead_letter_ids": sorted(candidate.dead_letter_ids),
            "calibration": (
                {
                    "agent_or_source_tier": candidate.calibration.agent_or_source_tier,
                    "proof_gate": candidate.calibration.proof_gate.value,
                    "sample_size": candidate.calibration.sample_size,
                    "brier_score": str(candidate.calibration.brier_score),
                    "expectancy_usdt": str(candidate.calibration.expectancy_usdt),
                    "win_rate": str(candidate.calibration.win_rate),
                    "profit_factor": str(candidate.calibration.profit_factor),
                    "maximum_drawdown_usdt": str(
                        candidate.calibration.maximum_drawdown_usdt
                    ),
                }
                if candidate.calibration is not None
                else None
            ),
            "gate_codes": [item.value for item in gates],
        }
        input_hash = hashlib.sha256(
            json.dumps(record_for_hash, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        now = datetime.fromtimestamp(candidate.as_of_ms // 1000, UTC).replace(
            microsecond=(candidate.as_of_ms % 1000) * 1000
        )
        packet = DecisionPacket(
            decision_id=hashlib.sha256(
                f"{correlation_id}:{input_hash}:{profile.version}".encode()
            ).hexdigest(),
            correlation_id=correlation_id,
            coin=candidate.asset.upper(),
            side=side,
            mode=candidate.mode,
            mode_profile_version=profile.version,
            entry=candidate.entry,
            stop_loss=candidate.stop_loss,
            take_profit=candidate.take_profit,
            position_size=candidate.position_size,
            leverage=candidate.leverage,
            estimated_fees_usdt=fees,
            maximum_loss_usdt=maximum_loss,
            supporting_reasons=reasons,
            sources=sources,
            invalidation_triggers=(
                (f"Price reaches stop-loss {candidate.stop_loss}.",)
                if candidate.stop_loss is not None
                else ("No validated invalidation level is configured.",)
            ),
            likelihood=LikelihoodEstimate(
                candidate.calibration.win_rate
                if candidate.calibration is not None
                and candidate.calibration.sample_size > 0
                else None,
                (
                    candidate.calibration.sample_size
                    if candidate.calibration is not None
                    else 0
                ),
                (
                    f"Observed {candidate.calibration.proof_gate.value} outcomes for "
                    f"{candidate.calibration.agent_or_source_tier}."
                    if candidate.calibration is not None
                    else "No validated historical calibration sample is supplied."
                ),
            ),
            confidence=confidence,
            facts=facts,
            assumptions=assumptions,
            red_team_objections=objections,
            gate_codes=tuple(dict.fromkeys(gates)),
            input_hashes=MappingProxyType({"fusion_input": input_hash}),
            candle_open_ts=candidate.bar_open_ts,
            candle_close_ts=candidate.bar_close_ts,
            created_at=now,
            risk_verdict=risk_verdict,
            llm_route_status=route.status,
            calibration_metrics=candidate.calibration,
        )
        self.audit(AuditEvent.create(
            "fusion_decision",
            correlation_id=correlation_id,
            timestamp_ms=candidate.as_of_ms,
            details={"decision_packet": packet.to_record()},
        ))
        self._last_decision = packet
        return packet
