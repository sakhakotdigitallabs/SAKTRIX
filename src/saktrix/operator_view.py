from __future__ import annotations

from dataclasses import dataclass

from .intelligence.audit import AuditEvent
from .intelligence.decision import RankedOpportunity, TradeBrief
from .intelligence.fusion_graph import DecisionPacket, FusionSide
from .monitor import MonitorState


@dataclass(frozen=True)
class OperatorViewState:
    execution_badge: str
    feed_age_text: str
    circuit_breaker_text: str
    pause_text: str
    protection_policy_text: str

    @classmethod
    def from_monitor(cls, state: MonitorState) -> OperatorViewState:
        if state.feed_age_seconds is None:
            feed_age = (
                "unavailable (no market event received; "
                f"threshold {state.stale_feed_threshold_seconds:.1f}s)"
            )
        elif state.feed_age_seconds > state.stale_feed_threshold_seconds:
            stale_delta = (
                state.feed_age_seconds - state.stale_feed_threshold_seconds
            )
            feed_age = (
                f"{state.feed_age_seconds:.1f}s (stale by {stale_delta:.1f}s; "
                f"threshold {state.stale_feed_threshold_seconds:.1f}s)"
            )
        else:
            feed_age = (
                f"{max(0, state.feed_age_seconds):.1f}s "
                f"(threshold {state.stale_feed_threshold_seconds:.1f}s)"
            )
        pause = "PAUSED" if state.paused else "MONITORING"
        reasons = "; ".join(state.pause_reasons) if state.pause_reasons else "No active safety pause"
        time_stop = (
            f"max hold {state.maximum_hold_seconds}s"
            if state.maximum_hold_seconds is not None
            else state.time_stop_policy
        )
        return cls(
            execution_badge="PAPER ONLY / LIVE LOCKED",
            feed_age_text=f"Feed age: {feed_age}",
            circuit_breaker_text=f"Circuit breaker: {state.circuit_breaker_state}",
            pause_text=f"{pause} · {reasons}",
            protection_policy_text=(
                f"Trailing stop: {state.trailing_stop_policy}; "
                f"time stop: {time_stop}"
            ),
        )


def trade_brief_text(brief: TradeBrief) -> str:
    freshness = brief.freshness_summary
    risk = brief.risk_verdict
    return "\n".join((
        f"THESIS\n{brief.thesis}",
        f"Supporting IDs: {', '.join(brief.supporting_ids) or 'None'}",
        f"Conflicting IDs: {', '.join(brief.conflicting_ids) or 'None'}",
        f"Conflict codes: {', '.join(code.value for code in brief.conflict_codes) or 'None'}",
        (
            "Freshness: "
            f"{freshness.fresh_count} fresh / {freshness.stale_count} stale / "
            f"{freshness.ignored_count} ignored; as of "
            f"{freshness.as_of.isoformat()}"
        ),
        f"Invalidation: {brief.invalidation}",
        f"Sizing rationale: {brief.sizing_rationale}",
        f"Risk verdict: {risk.status.value}"
        + (f" — {'; '.join(risk.reasons)}" if risk.reasons else ""),
    ))


def decision_packet_text(packet: DecisionPacket) -> str:
    sources = "\n".join(
        f"- {source.source_id} · {source.provider} / {source.source_type} · "
        f"{source.observed_at.isoformat() if source.observed_at else 'timestamp unavailable'}"
        f" · {source.provenance}"
        for source in packet.sources
    ) or "- SOURCE GAP: UNCONFIGURED"
    likelihood = packet.likelihood
    calibration = packet.calibration_metrics
    calibration_text = (
        (
            f"{calibration.proof_gate.value} · n={calibration.sample_size} · "
            f"Brier={calibration.brier_score} · expectancy={calibration.expectancy_usdt} USDT · "
            f"win rate={calibration.win_rate} · profit factor={calibration.profit_factor} · "
            f"max drawdown={calibration.maximum_drawdown_usdt} USDT"
        )
        if calibration is not None
        else "No persisted calibration sample is available."
    )
    return "\n".join((
        "FUSION DECISION PACKET · ADVISORY ONLY",
        f"Coin / side / mode: {packet.coin} / {packet.side.value} / {packet.mode.value}",
        f"Entry / stop / target: {packet.entry} / {packet.stop_loss} / {packet.take_profit}",
        (
            f"Size / leverage / estimated fees / maximum loss: "
            f"{packet.position_size} / {packet.leverage}x / "
            f"{packet.estimated_fees_usdt} USDT / {packet.maximum_loss_usdt} USDT"
        ),
        (
            f"Likelihood: {likelihood.probability if likelihood.probability is not None else 'NOT ESTIMATED'} "
            f"(n={likelihood.sample_size}; {likelihood.basis}; not a profit guarantee)"
        ),
        f"Confidence: {packet.confidence if packet.confidence is not None else 'NOT ASSESSED'}",
        f"Calibration: {calibration_text}",
        f"Risk verdict: {packet.risk_verdict}",
        f"Sources:\n{sources}",
        "Facts:\n" + ("\n".join(packet.facts) or "None verified"),
        "Assumptions:\n" + ("\n".join(packet.assumptions) or "None"),
        "Supporting reasons:\n" + ("\n".join(packet.supporting_reasons) or "None"),
        (
            "Red-team objections:\n"
            + ("\n".join(item.code + ": " + item.hypothesis for item in packet.red_team_objections) or "None")
        ),
        f"Invalidation: {'; '.join(packet.invalidation_triggers)}",
        f"NO-TRADE gates: {', '.join(code.value for code in packet.gate_codes) or 'None'}",
        f"Timestamp: {packet.created_at.isoformat()}",
        f"Lineage: {packet.decision_id} · {packet.correlation_id}",
    ))


def opportunity_table_row(
    opportunity: RankedOpportunity,
    packet: DecisionPacket | None = None,
) -> tuple[str, str, str, str, str]:
    signal = opportunity.signal
    no_trade = packet is not None and packet.side == FusionSide.NO_TRADE
    return (
        signal.asset,
        signal.timeframe,
        packet.side.value if packet is not None else signal.side,
        f"{opportunity.score:.2f}",
        (
            "NO-TRADE"
            if no_trade
            else "HARD VETO"
            if opportunity.hard_veto
            else "ADVISORY · NO ORDER"
        ),
    )


def audit_table_row(event: AuditEvent) -> tuple[str, str, str, str]:
    summary = "; ".join(f"{key}={value}" for key, value in event.details.items())
    return (
        event.timestamp_utc.isoformat(),
        event.event_type,
        event.correlation_id,
        summary[:512],
    )
