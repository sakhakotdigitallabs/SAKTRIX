from __future__ import annotations

from decimal import Decimal

import pytest

from saktrix.execution import (
    ExecutionConfig,
    ExecutionLedger,
    ExecutionState,
    IdempotencyConflictError,
    InvalidExecutionTransitionError,
    LiveTradingBlockedError,
    OrderRiskContext,
    PreTradeRiskGuard,
    RiskVetoError,
    create_live_client,
)
from saktrix.paper.approval import OperatorAction, OperatorApprovalGate
from saktrix.paper.exchange_filters import ExchangeFilter
from saktrix.paper.order_manager import OrderManager
from saktrix.paper.order_models import Fill, OrderStatus, OrderType
from saktrix.paper.portfolio import PaperPortfolio


def _order_payload() -> dict[str, object]:
    return {
        "symbol": "BTCUSDT",
        "side": "BUY",
        "order_type": "MARKET",
        "requested_quantity": "0.1",
        "reference_price": "100",
        "limit_price": None,
        "stop_price": None,
        "created_at_ms": 1000,
        "expires_at_ms": None,
    }


def _risk_context(**overrides: object) -> OrderRiskContext:
    values: dict[str, object] = {
        "equity": Decimal(1000),
        "daily_loss": Decimal(0),
        "open_positions": 0,
        "current_position_notional": Decimal(0),
        "now_ms": 100_000,
        "last_order_at_ms": None,
    }
    values.update(overrides)
    return OrderRiskContext(**values)  # type: ignore[arg-type]


def _paper_approval(order_id: str, quantity: Decimal, price: Decimal):
    decision_id = f"decision-{order_id}"
    correlation_id = f"signal-{order_id}"
    approval = OperatorApprovalGate(lambda _event: None).record_action(
        decision_id=decision_id,
        correlation_id=correlation_id,
        operator_id="test-operator",
        action=OperatorAction.APPROVE,
        symbol="BTCUSDT",
        side="BUY",
        order_type=OrderType.MARKET,
        price=price,
        quantity=quantity,
        limit_price=None,
        stop_price=None,
        now_ms=1000,
        ttl_ms=30_000,
        maximum_price_drift_pct=Decimal(5),
    )
    assert approval is not None
    return approval, decision_id, correlation_id


def _manager(tmp_path, config: ExecutionConfig | None = None) -> OrderManager:
    policy = config or ExecutionConfig(
        maximum_position_notional=Decimal(10),
        maximum_daily_loss=Decimal(5),
        maximum_open_positions=1,
        cooldown_seconds=60,
        symbol_allowlist=frozenset({"BTCUSDT"}),
    )
    return OrderManager(
        ExchangeFilter("BTCUSDT", minimum_notional=Decimal(5), configured=True),
        PreTradeRiskGuard(policy),
        ExecutionLedger(tmp_path / "execution.db"),
    )


def test_live_client_requires_environment_enablement_and_runtime_arming(monkeypatch):
    builder_called = False

    def builder() -> object:
        nonlocal builder_called
        builder_called = True
        return object()

    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)
    with pytest.raises(LiveTradingBlockedError, match="disabled"):
        create_live_client(
            ExecutionConfig(live_trading_enabled=True), builder, armed=True
        )
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    with pytest.raises(LiveTradingBlockedError, match="arming"):
        create_live_client(
            ExecutionConfig.from_env(), builder, armed=False
        )
    assert not builder_called


def test_execution_config_defaults_live_gate_off_and_rejects_bad_flag(monkeypatch):
    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)
    assert not ExecutionConfig.from_env().live_trading_enabled
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "sometimes")
    with pytest.raises(ValueError, match="must be true or false"):
        ExecutionConfig.from_env()


def test_sqlite_ledger_is_wal_and_client_order_id_is_idempotent(tmp_path):
    ledger = ExecutionLedger(tmp_path / "execution.db")
    payload = _order_payload()
    assert ledger.connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert ledger.create_order("client-1", payload, 1000)
    assert not ledger.create_order("client-1", payload, 1001)
    assert ledger.get_order("client-1").state == ExecutionState.PENDING

    changed = dict(payload)
    changed["requested_quantity"] = "0.2"
    with pytest.raises(IdempotencyConflictError):
        ledger.create_order("client-1", changed, 1002)

    assert ledger.transition("client-1", ExecutionState.SUBMITTED, 1010)
    assert ledger.transition("client-1", ExecutionState.PARTIAL, 1020)
    with pytest.raises(InvalidExecutionTransitionError):
        ledger.transition("client-1", ExecutionState.PENDING, 1030)
    ledger.close()


@pytest.mark.parametrize(
    ("symbol", "quantity", "context", "reason"),
    [
        ("ETHUSDT", Decimal("0.1"), _risk_context(), "not allowlisted"),
        ("BTCUSDT", Decimal("0.2"), _risk_context(), "position notional"),
        ("BTCUSDT", Decimal("0.1"), _risk_context(daily_loss=Decimal(5)), "daily loss"),
        ("BTCUSDT", Decimal("0.1"), _risk_context(open_positions=1), "position count"),
        (
            "BTCUSDT",
            Decimal("0.1"),
            _risk_context(last_order_at_ms=99_000),
            "cooldown",
        ),
    ],
)
def test_order_intent_risk_veto_happens_before_ledger_insert(
    tmp_path, symbol, quantity, context, reason
):
    manager = _manager(tmp_path)
    with pytest.raises(RiskVetoError, match=reason):
        manager.create(
            "risk-veto",
            symbol,
            "BUY",
            OrderType.MARKET,
            quantity,
            Decimal(100),
            created_at_ms=100_000,
            risk_context=context,
        )
    assert manager.ledger.get_order("risk-veto") is None


def test_restart_reconciles_sqlite_fill_to_paper_ledger_and_restores_order(tmp_path):
    db_path = tmp_path / "execution.db"
    paper_ledger_path = tmp_path / "paper.jsonl"
    manager = OrderManager(
        ExchangeFilter("BTCUSDT", minimum_notional=Decimal(5), configured=True),
        PreTradeRiskGuard(
            ExecutionConfig(
                maximum_position_notional=Decimal(1000),
                maximum_daily_loss=Decimal(1000),
                maximum_open_positions=1,
                cooldown_seconds=0,
                symbol_allowlist=frozenset({"BTCUSDT"}),
            )
        ),
        ExecutionLedger(db_path),
    )
    approval, decision_id, correlation_id = _paper_approval(
        "crash-order",
        Decimal("0.4"),
        Decimal(100),
    )
    order = manager.create(
        "crash-order",
        "BTCUSDT",
        "BUY",
        OrderType.MARKET,
        Decimal("0.4"),
        Decimal(100),
        created_at_ms=1000,
        risk_context=_risk_context(now_ms=1000),
        approval=approval,
        decision_id=decision_id,
        correlation_id=correlation_id,
    )
    assert manager.validate(order, Decimal(100))
    fill = Fill(
        transaction_id="crash-order-fill-1",
        timestamp_ms=2000,
        symbol="BTCUSDT",
        side="BUY",
        quantity=Decimal("0.2"),
        price=Decimal(100),
        gross_notional=Decimal(20),
        fee=Decimal("0.02"),
        slippage=Decimal("0.01"),
        spread_cost=Decimal("0.02"),
        fill_type="ENTRY",
    )
    manager.apply_fill(order, fill, 2000)
    assert order.status == OrderStatus.PARTIALLY_FILLED
    manager.ledger.close()

    recovered_ledger = ExecutionLedger(db_path)
    portfolio = PaperPortfolio(paper_ledger_path, balance=Decimal(100))
    assert recovered_ledger.reconcile_paper_portfolio(portfolio) == 1
    assert portfolio.positions["BTCUSDT"].quantity == Decimal("0.2")
    assert portfolio.positions["BTCUSDT"].opened_at_ms == 2000
    assert portfolio.available_usdt == Decimal("79.98")

    recovered_manager = OrderManager(
        ExchangeFilter("BTCUSDT", minimum_notional=Decimal(5), configured=True),
        PreTradeRiskGuard(ExecutionConfig(symbol_allowlist=frozenset({"BTCUSDT"}))),
        recovered_ledger,
    )
    recovered_order = recovered_manager.orders["crash-order"]
    assert recovered_order.status == OrderStatus.PARTIALLY_FILLED
    assert recovered_order.filled_quantity == Decimal("0.2")
    assert len(recovered_order.fills) == 1
    assert recovered_ledger.reconcile_paper_portfolio(portfolio) == 0
    recovered_ledger.close()
