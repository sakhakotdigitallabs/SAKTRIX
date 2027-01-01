from __future__ import annotations

from decimal import Decimal

import pytest

from saktrix.execution import (
    ExecutionConfig,
    ExecutionLedger,
    OrderRiskContext,
    PreTradeRiskGuard,
)
from saktrix.paper.approval import OperatorAction, OperatorApprovalGate
from saktrix.paper.bracket_orders import ProtectiveBracket
from saktrix.paper.exchange_filters import ExchangeFilter
from saktrix.paper.execution_engine import ExecutionEngine
from saktrix.paper.order_manager import OrderManager
from saktrix.paper.order_models import OrderStatus, OrderType
from saktrix.paper.portfolio import PaperPortfolio
from saktrix.paper.reports import export_report, portfolio_report
from saktrix.paper.risk_engine import PaperRiskEngine, PaperRiskPolicy


def create_manager(tmp_path):
    config = ExecutionConfig(
        maximum_position_notional=Decimal(1000),
        maximum_daily_loss=Decimal(1000),
        maximum_open_positions=5,
        cooldown_seconds=0,
        symbol_allowlist=frozenset({"BTCUSDT", "ETHUSDT"}),
    )
    return OrderManager(
        ExchangeFilter("BTCUSDT", minimum_notional=Decimal(5), configured=True),
        PreTradeRiskGuard(config),
        ExecutionLedger(tmp_path / "execution.db"),
    )


def approved_context(now_ms: int = 100_000):
    return OrderRiskContext(
        equity=Decimal(10000),
        daily_loss=Decimal(0),
        open_positions=0,
        current_position_notional=Decimal(0),
        now_ms=now_ms,
    )


def approval_kwargs(
    order_id: str,
    quantity: Decimal,
    price: Decimal,
    *,
    now_ms: int,
    stop_price: Decimal | None = None,
    order_type: OrderType = OrderType.MARKET,
    limit_price: Decimal | None = None,
):
    decision_id = f"decision-{order_id}"
    correlation_id = f"signal-{order_id}"
    approval = OperatorApprovalGate(lambda _event: None).record_action(
        decision_id=decision_id,
        correlation_id=correlation_id,
        operator_id="test-operator",
        action=OperatorAction.APPROVE,
        symbol="BTCUSDT",
        side="BUY",
        order_type=order_type,
        price=price,
        quantity=quantity,
        limit_price=limit_price,
        stop_price=stop_price,
        now_ms=now_ms,
        ttl_ms=30_000,
        maximum_price_drift_pct=Decimal(5),
    )
    assert approval is not None
    return {
        "approval": approval,
        "decision_id": decision_id,
        "correlation_id": correlation_id,
    }


def test_order_creation_validation_and_duplicate_prevention(tmp_path):
    manager = create_manager(tmp_path)
    approval = approval_kwargs("o1", Decimal("0.1"), Decimal(100), now_ms=100_000)
    order = manager.create(
        "o1", "BTCUSDT", "BUY", OrderType.MARKET, Decimal("0.1"), Decimal(100),
        created_at_ms=100_000,
        risk_context=approved_context(),
        **approval,
    )
    assert manager.create(
        "o1", "BTCUSDT", "BUY", OrderType.MARKET, Decimal("0.1"), Decimal(100),
        created_at_ms=100_000,
        risk_context=approved_context(),
        **approval,
    ) is order
    assert manager.validate(order, Decimal(100))
    assert order.status == OrderStatus.OPEN


def test_order_rejection_below_minimum_notional(tmp_path):
    manager = create_manager(tmp_path)
    order = manager.create(
        "o2", "BTCUSDT", "BUY", OrderType.MARKET, Decimal("0.001"), Decimal(100),
        created_at_ms=100_000,
        risk_context=approved_context(),
        **approval_kwargs("o2", Decimal("0.001"), Decimal(100), now_ms=100_000),
    )
    assert not manager.validate(order, Decimal(100))
    assert order.status == OrderStatus.REJECTED
    assert "minimum" in str(order.rejection_reason)


def test_invalid_state_transition_is_rejected(tmp_path):
    manager = create_manager(tmp_path)
    order = manager.create(
        "o3", "BTCUSDT", "BUY", OrderType.MARKET, Decimal(1), Decimal(100),
        created_at_ms=100_000,
        risk_context=approved_context(),
        **approval_kwargs("o3", Decimal(1), Decimal(100), now_ms=100_000),
    )
    with pytest.raises(ValueError):
        order.transition(OrderStatus.FILLED)


def test_post_only_limit_rejection(tmp_path):
    manager = create_manager(tmp_path)
    order = manager.create(
        "o4", "BTCUSDT", "BUY", OrderType.POST_ONLY,
        Decimal(1), Decimal(100), limit_price=Decimal(99), created_at_ms=1_000,
        risk_context=approved_context(1_000),
        **approval_kwargs(
            "o4",
            Decimal(1),
            Decimal(100),
            now_ms=1_000,
            order_type=OrderType.POST_ONLY,
            limit_price=Decimal(99),
        ),
    )
    assert manager.validate(order, Decimal(100))
    portfolio = PaperPortfolio(balance=Decimal(100))
    engine = ExecutionEngine(manager, portfolio)
    assert engine.execute(order, 1000, Decimal(100), Decimal(99), Decimal(101), Decimal(1)) is None


def test_market_partial_fill_and_portfolio_accounting(tmp_path):
    manager = create_manager(tmp_path)
    portfolio = PaperPortfolio(tmp_path / "ledger.jsonl", balance=Decimal(100))
    engine = ExecutionEngine(manager, portfolio)
    order = manager.create("o5", "BTCUSDT", "BUY", OrderType.MARKET,
                           Decimal(1), Decimal(100), created_at_ms=1000,
                           risk_context=approved_context(1_000),
                           **approval_kwargs("o5", Decimal(1), Decimal(100), now_ms=1000))
    assert manager.validate(order, Decimal(100))
    fill = engine.execute(order, 1000, Decimal(100), Decimal(99), Decimal(101),
                          Decimal("0.4"), partial_fill_fraction=Decimal("0.4"))
    assert fill is not None
    assert order.status == OrderStatus.PARTIALLY_FILLED
    assert order.remaining_quantity == Decimal("0.6")
    assert portfolio.positions["BTCUSDT"].quantity == Decimal("0.4")
    assert fill.fee > 0
    assert fill.slippage > 0
    assert fill.spread_cost > 0


def test_duplicate_fill_transaction_prevention(tmp_path):
    manager = create_manager(tmp_path)
    portfolio = PaperPortfolio(tmp_path / "ledger.jsonl", balance=Decimal(100))
    engine = ExecutionEngine(manager, portfolio)
    order = manager.create("o6", "BTCUSDT", "BUY", OrderType.MARKET,
                           Decimal(1), Decimal(100), created_at_ms=1000,
                           risk_context=approved_context(1_000),
                           **approval_kwargs("o6", Decimal(1), Decimal(100), now_ms=1000))
    manager.validate(order, Decimal(100))
    first = engine.execute(order, 1000, Decimal(100), Decimal(99), Decimal(101), Decimal("0.5"))
    assert first is not None
    first_transaction_count = len(order.fills)
    second = engine.execute(order, 1000, Decimal(100), Decimal(99), Decimal(101), Decimal("0.5"))
    assert second is None
    assert len(order.fills) == first_transaction_count


def test_stop_target_uses_conservative_ambiguous_fill():
    bracket = ProtectiveBracket(
        symbol="BTCUSDT",
        quantity=Decimal("0.1"),
        stop_price=Decimal(95),
        target_price=Decimal(105),
        stop_order_id="stop",
        target_order_id="target",
        stop_remaining=Decimal("0.1"),
        target_remaining=Decimal("0.1"),
    )
    side, price = bracket.process_candle(Decimal(94), Decimal(106))
    assert side == "STOP"
    assert price == Decimal(95)


def test_protection_cannot_exceed_filled_quantity():
    bracket = ProtectiveBracket(
        symbol="BTCUSDT",
        quantity=Decimal("0.1"),
        stop_price=Decimal(95),
        target_price=Decimal(105),
        stop_order_id="stop",
        target_order_id="target",
        stop_remaining=Decimal("0.1"),
        target_remaining=Decimal("0.1"),
    )
    valid, _ = bracket.prevent_overlap(Decimal("0.2"))
    assert not valid


def test_risk_kill_switch_daily_drawdown():
    engine = PaperRiskEngine(PaperRiskPolicy())
    approved, reasons, assessment = engine.approve(
        Decimal(100),
        Decimal(100),
        Decimal(99),
        Decimal(100),
        open_positions=0,
        exposure=Decimal(0),
        daily_drawdown_pct=Decimal("0.03"),
        feed_age_seconds=1,
        exchange_valid=True,
        duplicate_order=False,
    )
    assert not approved
    assert engine.kill_switch_active
    assert any("kill switch" in reason.lower() for reason in reasons)
    assert assessment is not None


def test_portfolio_recovery_and_ledger_consistency(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"
    portfolio = PaperPortfolio(ledger_path, balance=Decimal(1000))
    assert portfolio.apply_buy_fill(
        "fill-1", 1000, "BTCUSDT", Decimal(1), Decimal(100), Decimal("0.1")
    )
    recovered = PaperPortfolio(ledger_path, balance=Decimal(1000))
    consistent, reason = recovered.verify_ledger()
    assert consistent, reason
    assert recovered.positions["BTCUSDT"].quantity == Decimal(1)


def test_portfolio_rejects_negative_insufficient_balance(tmp_path):
    portfolio = PaperPortfolio(tmp_path / "ledger.jsonl", balance=Decimal(1))
    assert not portfolio.apply_buy_fill("fill-2", 1000, "BTCUSDT", Decimal(1), Decimal(100), Decimal(1))


def test_report_export_has_simulation_label(tmp_path):
    portfolio = PaperPortfolio(tmp_path / "ledger.jsonl")
    report = portfolio_report(portfolio)
    assert report["simulation"] is True
    assert report["total_completed_trades"] == 0
    json_path, csv_path = export_report(portfolio, tmp_path)
    assert json_path.exists()
    assert csv_path.exists()
