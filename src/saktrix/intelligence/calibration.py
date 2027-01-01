from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum

from .evidence import redact_text


class ProofGate(StrEnum):
    BACKTEST = "BACKTEST"
    PAPER = "PAPER"
    TESTNET = "TESTNET"


@dataclass(frozen=True)
class CalibrationObservation:
    sample_id: str
    agent_or_source_tier: str
    forecast_probability: Decimal
    outcome_positive: bool
    realized_return_usdt: Decimal
    proof_gate: ProofGate
    observed_at: datetime

    def __post_init__(self) -> None:
        sample_id = redact_text(self.sample_id).strip()
        agent_or_source_tier = redact_text(self.agent_or_source_tier).strip()
        if not sample_id or len(sample_id) > 128:
            raise ValueError("Calibration sample ID must contain 1-128 characters")
        if (
            not agent_or_source_tier
            or len(agent_or_source_tier) > 128
        ):
            raise ValueError("Calibration source must contain 1-128 characters")
        object.__setattr__(self, "sample_id", sample_id)
        object.__setattr__(self, "agent_or_source_tier", agent_or_source_tier)
        for name in ("forecast_probability", "realized_return_usdt"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
        if not Decimal(0) <= self.forecast_probability <= Decimal(1):
            raise ValueError("Forecast probability must be between zero and one")
        if not isinstance(self.outcome_positive, bool):
            raise TypeError("Calibration outcome must be bool")
        if not isinstance(self.proof_gate, ProofGate):
            raise TypeError("Calibration proof gate must be a ProofGate")
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValueError("Calibration timestamp must be timezone-aware")
        object.__setattr__(self, "observed_at", self.observed_at.astimezone(UTC))


@dataclass(frozen=True)
class CalibrationSummary:
    agent_or_source_tier: str
    proof_gate: ProofGate
    sample_size: int
    brier_score: Decimal | None
    expectancy_usdt: Decimal | None
    win_rate: Decimal | None
    profit_factor: Decimal | None
    maximum_drawdown_usdt: Decimal | None

    def __post_init__(self) -> None:
        normalized_source = redact_text(self.agent_or_source_tier).strip()
        if not normalized_source:
            raise ValueError("Calibration summary requires an agent/source tier")
        object.__setattr__(self, "agent_or_source_tier", normalized_source)
        if not isinstance(self.proof_gate, ProofGate):
            raise TypeError("Calibration proof gate must be a ProofGate")
        if (
            not isinstance(self.sample_size, int)
            or isinstance(self.sample_size, bool)
            or self.sample_size < 0
        ):
            raise ValueError("Calibration sample size must be a non-negative integer")
        metrics = (
            self.brier_score,
            self.expectancy_usdt,
            self.win_rate,
            self.profit_factor,
            self.maximum_drawdown_usdt,
        )
        if self.sample_size == 0:
            if any(value is not None for value in metrics):
                raise ValueError("Empty calibration summaries cannot contain metrics")
            return
        if (
            self.brier_score is None
            or self.expectancy_usdt is None
            or self.win_rate is None
            or self.maximum_drawdown_usdt is None
        ):
            raise ValueError("Non-empty calibration summaries require core metrics")
        for value in metrics:
            if value is not None and (
                not isinstance(value, Decimal) or not value.is_finite()
            ):
                raise ValueError("Calibration metrics must be finite Decimals")
        if not Decimal(0) <= self.brier_score <= Decimal(1):
            raise ValueError("Brier score must be between zero and one")
        if not Decimal(0) <= self.win_rate <= Decimal(1):
            raise ValueError("Win rate must be between zero and one")
        if self.profit_factor is not None and self.profit_factor < 0:
            raise ValueError("Profit factor must be non-negative")
        if self.maximum_drawdown_usdt < 0:
            raise ValueError("Maximum drawdown must be non-negative")

