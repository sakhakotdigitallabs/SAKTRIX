from __future__ import annotations

from decimal import Decimal

import pytest

from saktrix.execution import (
    ExecutionConfig,
    ExecutionLedger,
    OrderRiskContext,
    PreTradeRiskGuard,
)
from saktrix.paper.approval import (
    HumanApprovalRequiredError,
    OperatorAction,
    OperatorApprovalGate,
    PaperApproval,
)
from saktrix.paper.exchange_filters import ExchangeFilter
from saktrix.paper.execution_engine import ExecutionEngine
from saktrix.paper.order_manager import OrderManager
from saktrix.paper.order_models import OrderStatus, OrderType
from saktrix.paper.portfolio import PaperPortfolio


def _context(now_ms: int = 1_000) -> OrderRiskContext:
    return OrderRiskContext(
        equity=Decimal(10_000),
        daily_loss=Decimal(0),
        open_positions=0,
        current_position_notional=Decimal(0),
        now_ms=now_ms,
    )


def _manager(tmp_path, audit_events: list | None = None) -> OrderManager:
    return OrderManager(
        ExchangeFilter("BTCUSDT", minimum_notional=Decimal(5), configured=True),
        PreTradeRiskGuard(ExecutionConfig(
            maximum_position_notional=Decimal(1000),
            maximum_daily_loss=Decimal(1000),
            maximum_open_positions=5,
            cooldown_seconds=0,
            symbol_allowlist=frozenset({"BTCUSDT"}),
        )),
        ExecutionLedger(
            tmp_path / "execution.db",
            audit_callback=(
                audit_events.append if audit_events is not None else None
            ),
        ),
    )


def _approval(
    *,
    action: OperatorAction = OperatorAction.APPROVE,
    now_ms: int = 1_000,
    ttl_ms: int = 10_000,
    price: Decimal = Decimal(100),
    quantity: Decimal = Decimal(1),
    order_type: OrderType = OrderType.MARKET,
    limit_price: Decimal | None = None,
    stop: Decimal | None = Decimal(95),
    drift: Decimal = Decimal("0.1"),
    audit_events: list | None = None,
):
    events = audit_events if audit_events is not None else []
    gate = OperatorApprovalGate(events.append)
    return gate.record_action(
        decision_id="decision-1",
        correlation_id="signal-1",
        operator_id="operator-1",
        action=action,
        symbol="BTCUSDT",
        side="BUY",
        order_type=order_type,
        price=price,
        quantity=quantity,
        limit_price=limit_price,
        stop_price=stop,
        now_ms=now_ms,
        ttl_ms=ttl_ms,
        maximum_price_drift_pct=drift,
    )


def _create(manager: OrderManager, approval, *, created_at_ms: int = 1_000):
    return manager.create(
        "order-1",
        "BTCUSDT",
        "BUY",
        OrderType.MARKET,
        Decimal(1),
        Decimal(100),
        stop_price=Decimal(95),
        created_at_ms=created_at_ms,
        risk_context=_context(created_at_ms),
        approval=approval,
        decision_id="decision-1",
        correlation_id="signal-1",
    )


def test_paper_order_requires_human_approval_and_rejection_is_audited(tmp_path):
    manager = _manager(tmp_path)
    with pytest.raises(PermissionError, match="human approval"):
        manager.create(
            "no-approval",
            "BTCUSDT",
            "BUY",
            OrderType.MARKET,
            Decimal(1),
            Decimal(100),
            created_at_ms=1_000,
            risk_context=_context(),
        )
    assert manager.ledger.get_order("no-approval") is None

    events = []
    rejected = _approval(action=OperatorAction.REJECT, audit_events=events)
    assert rejected is None
    assert events[0].event_type == "operator_rejected"


def test_approval_is_bound_to_terms_and_short_ttl(tmp_path):
    manager = _manager(tmp_path)
    with pytest.raises(ValueError, match="between 1 and 60000"):
        _approval(ttl_ms=60_001)
    approval = _approval(quantity=Decimal("0.5"))
    assert approval is not None
    with pytest.raises(HumanApprovalRequiredError, match="size or stop"):
        manager.create(
            "edited-without-approval",
            "BTCUSDT",
            "BUY",
            OrderType.MARKET,
            Decimal(1),
            Decimal(100),
            stop_price=Decimal(95),
            created_at_ms=1_000,
            risk_context=_context(),
            approval=approval,
            decision_id="decision-1",
            correlation_id="signal-1",
        )


def test_explicit_edit_size_stop_action_authorizes_only_edited_terms(tmp_path):
    manager = _manager(tmp_path)
    approval = _approval(
        action=OperatorAction.EDIT_SIZE_STOP,
        quantity=Decimal("0.5"),
        stop=Decimal(90),
    )
    assert approval is not None
    order = manager.create(
        "edited-order",
        "BTCUSDT",
        "BUY",
        OrderType.MARKET,
        Decimal("0.5"),
        Decimal(100),
        stop_price=Decimal(90),
        created_at_ms=1_000,
        risk_context=_context(),
        approval=approval,
        decision_id="decision-1",
        correlation_id="signal-1",
    )
    assert order.requested_quantity == Decimal("0.5")
    assert order.stop_price == Decimal(90)
    assert order.operator_action == OperatorAction.EDIT_SIZE_STOP.value


def test_approval_object_cannot_be_forged_outside_operator_gate():
    forged = PaperApproval(
        approval_id="forged",
        decision_id="decision-1",
        correlation_id="signal-1",
        operator_id="operator-1",
        action=OperatorAction.APPROVE,
        symbol="BTCUSDT",
        side="BUY",
        order_type=OrderType.MARKET,
        approved_at_ms=1_000,
        expires_at_ms=2_000,
        approved_price=Decimal(100),
        approved_quantity=Decimal(1),
        approved_limit_price=None,
        approved_stop_price=Decimal(95),
        maximum_price_drift_pct=Decimal("0.1"),
    )
    with pytest.raises(HumanApprovalRequiredError, match="issued by the operator"):
        forged.require_authorized_terms(
            decision_id="decision-1",
            correlation_id="signal-1",
            symbol="BTCUSDT",
            side="BUY",
            order_type=OrderType.MARKET,
            quantity=Decimal(1),
            reference_price=Decimal(100),
            limit_price=None,
            stop_price=Decimal(95),
            now_ms=1_000,
        )


def test_approved_order_is_voided_when_fill_price_drifts(tmp_path):
    audit_events = []
    manager = _manager(tmp_path, audit_events)
    approval = _approval(drift=Decimal("0.1"))
    assert approval is not None
    order = _create(manager, approval)
    assert order.expires_at_ms == approval.expires_at_ms
    assert manager.validate(order, Decimal(100))
    engine = ExecutionEngine(manager, PaperPortfolio(balance=Decimal(1000)))

    assert engine.execute(
        order,
        2_000,
        Decimal(101),
        Decimal("100.99"),
        Decimal("101.01"),
        Decimal(2),
    ) is None
    assert order.status == OrderStatus.CANCELLED
    assert not order.fills
    assert audit_events[-1].event_type == "paper_order_voided"
    assert audit_events[-1].details["approval_ttl_state"] == "VOID_PRICE_DRIFT"


def test_expired_approval_cannot_fill_order(tmp_path):
    audit_events = []
    manager = _manager(tmp_path, audit_events)
    approval = _approval(ttl_ms=1_000)
    assert approval is not None
    order = _create(manager, approval)
    assert manager.validate(order, Decimal(100))
    engine = ExecutionEngine(manager, PaperPortfolio(balance=Decimal(1000)))

    assert engine.execute(
        order,
        approval.expires_at_ms,
        Decimal(100),
        Decimal("99.99"),
        Decimal("100.01"),
        Decimal(2),
    ) is None
    assert order.status == OrderStatus.EXPIRED
    assert audit_events[-1].event_type == "paper_approval_expired"
    assert audit_events[-1].details["approval_ttl_state"] == "EXPIRED"


def test_fill_ledger_keeps_approval_based_slippage_attribution(tmp_path):
    manager = _manager(tmp_path)
    approval = _approval(drift=Decimal("0.5"))
    assert approval is not None
    order = _create(manager, approval)
    assert manager.validate(order, Decimal(100))
    engine = ExecutionEngine(manager, PaperPortfolio(balance=Decimal(1000)))

    fill = engine.execute(
        order,
        2_000,
        Decimal(100),
        Decimal("99.99"),
        Decimal("100.01"),
        Decimal(2),
    )
    assert fill is not None
    persisted = manager.ledger.get_order("order-1")
    assert persisted is not None
    attribution = persisted.fills[0]["slippage_attribution"]
    assert Decimal(attribution["approval_to_fill_bps"]) == Decimal(1)
    assert attribution["available_depth_usdt"] == "200.00"
