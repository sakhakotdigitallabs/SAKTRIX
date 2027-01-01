from __future__ import annotations

from decimal import ROUND_DOWN, Decimal

import pytest

from saktrix.decimal_boundary import (
    quantize_to_step,
    require_step_aligned,
    to_decimal,
)
from saktrix.execution.ledger import ExecutionLedger, ExecutionState
from saktrix.execution.risk import OrderIntent, OrderRiskContext
from saktrix.paper.exchange_filters import ExchangeFilter
from saktrix.paper.fee_engine import FeeSchedule, calculate_execution_cost
from saktrix.paper.fill_engine import simulate_fill
from saktrix.paper.order_models import OrderType, PaperOrder
from saktrix.paper.portfolio import PaperPortfolio


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "-Infinity", "-0.01", True])
def test_decimal_boundary_rejects_nonfinite_negative_and_boolean_inputs(value):
    with pytest.raises((TypeError, ValueError)):
        to_decimal(value, name="amount")


def test_decimal_boundary_uses_explicit_step_and_rounding_policy():
    assert to_decimal(0.1, name="legacy value") == Decimal("0.1")
    assert quantize_to_step(
        Decimal("0.123456"),
        Decimal("0.00001"),
        name="quantity",
        rounding=ROUND_DOWN,
    ) == Decimal("0.12345")
    assert require_step_aligned("0.1234", "0.0001", name="quantity") == Decimal(
        "0.1234"
    )
    with pytest.raises(ValueError, match="not aligned"):
        require_step_aligned("0.12345", "0.0001", name="quantity")


def test_legacy_float_portfolio_paths_use_validated_decimal_conversion(tmp_path):
    portfolio = PaperPortfolio(tmp_path / "paper.jsonl", balance=0.1)
    assert portfolio.initial_equity == Decimal("0.1")
    portfolio.usdt = 0.3
    assert portfolio.available_usdt == Decimal("0.3")
    accepted, reason = portfolio.buy(
        "BTCUSDT",
        float("nan"),
        100,
        minimum_notional=1,
    )
    assert not accepted
    assert "invalid financial input" in reason
    with pytest.raises(ValueError, match="non-negative"):
        portfolio.usdt = -1


def test_exchange_filters_and_fee_schedule_reject_invalid_values():
    exchange_filter = ExchangeFilter(
        "BTCUSDT",
        price_tick=Decimal("0.01"),
        quantity_step=Decimal("0.0001"),
        minimum_quantity=Decimal("0.0001"),
    )
    assert exchange_filter.round_quantity_down(Decimal("0.123456")) == Decimal(
        "0.1234"
    )
    valid, reason = exchange_filter.validate(Decimal("NaN"), Decimal(100))
    assert not valid
    assert "finite" in reason

    with pytest.raises(ValueError, match="non-negative"):
        FeeSchedule(taker_fee=Decimal("-0.01"))
    with pytest.raises(ValueError, match="together"):
        calculate_execution_cost(
            Decimal(100),
            FeeSchedule(),
            maker=False,
            bid=Decimal(99),
        )


def test_order_risk_and_fill_boundaries_reject_invalid_financial_inputs():
    with pytest.raises(ValueError, match="finite"):
        OrderIntent("id", "BTCUSDT", "BUY", Decimal("NaN"), Decimal(100))
    with pytest.raises(ValueError, match="non-negative"):
        OrderRiskContext(
            equity=Decimal(100),
            daily_loss=Decimal(-1),
            open_positions=0,
            current_position_notional=Decimal(0),
            now_ms=1,
        )
    order = PaperOrder(
        "order",
        "BTCUSDT",
        "BUY",
        OrderType.MARKET,
        Decimal(1),
    )
    with pytest.raises(ValueError, match="between zero and one"):
        simulate_fill(
            order,
            Decimal(100),
            None,
            None,
            Decimal(1),
            1,
            partial_fill_fraction=Decimal("1.01"),
        )


def test_execution_ledger_rejects_invalid_persisted_financial_values(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.db")
    try:
        with pytest.raises(ValueError, match="finite"):
            ledger.create_order(
                "bad-order",
                {
                    "requested_quantity": "NaN",
                    "reference_price": "100",
                },
                1,
            )
        assert ledger.create_order("good-order", {"symbol": "BTCUSDT"}, 1)
        assert ledger.transition("good-order", ExecutionState.SUBMITTED, 2)
        with pytest.raises(ValueError, match="non-negative"):
            ledger.transition(
                "good-order",
                ExecutionState.PARTIAL,
                3,
                fill={
                    "transaction_id": "bad-fill",
                    "fee": "-1",
                },
            )
    finally:
        ledger.close()
