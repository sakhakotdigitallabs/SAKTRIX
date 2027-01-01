from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from saktrix.intelligence.calibration import (
    CalibrationObservation,
    ProofGate,
)
from saktrix.intelligence.persistence import IntelligenceStore


def _observation(
    sample_id: str,
    probability: str,
    outcome: bool,
    pnl: str,
) -> CalibrationObservation:
    return CalibrationObservation(
        sample_id=sample_id,
        agent_or_source_tier="technical_microstructure",
        forecast_probability=Decimal(probability),
        outcome_positive=outcome,
        realized_return_usdt=Decimal(pnl),
        proof_gate=ProofGate.PAPER,
        observed_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def test_calibration_persists_idempotently_and_computes_metrics(tmp_path):
    store = IntelligenceStore(tmp_path / "intelligence.db")
    observations = (
        _observation("one", "0.8", True, "10"),
        _observation("two", "0.2", True, "-5"),
        _observation("three", "0.5", False, "-2"),
    )
    assert all(store.append_calibration(item) for item in observations)
    assert not store.append_calibration(observations[0])

    summary = store.calibration_summary(
        "technical_microstructure",
        ProofGate.PAPER,
    )
    assert summary.sample_size == 3
    assert summary.brier_score == Decimal("0.31")
    assert summary.expectancy_usdt == Decimal(1)
    assert summary.win_rate == Decimal(1) / Decimal(3)
    assert summary.profit_factor == Decimal(10) / Decimal(7)
    assert summary.maximum_drawdown_usdt == Decimal(7)
    store.close()


def test_calibration_rejects_invalid_probability_and_keeps_proof_gates_separate(
    tmp_path,
):
    with pytest.raises(ValueError, match="between zero and one"):
        _observation("bad", "1.1", True, "1")
    store = IntelligenceStore(tmp_path / "intelligence.db")
    assert store.append_calibration(_observation("paper-one", "0.5", True, "1"))
    assert store.calibration_summary(
        "technical_microstructure",
        ProofGate.TESTNET,
    ).sample_size == 0
    store.close()
