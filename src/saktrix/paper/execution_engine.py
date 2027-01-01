from __future__ import annotations

from decimal import Decimal

from ..decimal_boundary import to_decimal
from ..execution.slippage import attribute_slippage
from ..intelligence.audit import AuditEvent
from .fee_engine import FeeSchedule
from .fill_engine import simulate_fill
from .order_manager import OrderManager
from .order_models import Fill, OrderStatus, PaperOrder
from .portfolio import PaperPortfolio


class ExecutionEngine:
    def __init__(
        self,
        order_manager: OrderManager,
        portfolio: PaperPortfolio,
        fee_schedule: FeeSchedule | None = None,
    ) -> None:
        self.order_manager = order_manager
        self.portfolio = portfolio
        self.fee_schedule = fee_schedule or FeeSchedule()
        self._fill_events: set[tuple[str, int]] = set()

    def execute(
        self,
        order: PaperOrder,
        timestamp_ms: int,
        current_price: Decimal,
        bid: Decimal | None,
        ask: Decimal | None,
        available_liquidity: Decimal,
        partial_fill_fraction: Decimal = Decimal(1),
    ) -> Fill | None:
        current_price = to_decimal(
            current_price,
            name="current price",
            allow_zero=False,
        )
        available_liquidity = to_decimal(
            available_liquidity,
            name="available liquidity",
        )
        partial_fill_fraction = to_decimal(
            partial_fill_fraction,
            name="partial fill fraction",
        )
        if partial_fill_fraction > 1:
            raise ValueError("Partial fill fraction must be between zero and one")
        if (bid is None) != (ask is None):
            raise ValueError("Bid and ask must be provided together")
        if bid is not None and ask is not None:
            bid = to_decimal(bid, name="bid", allow_zero=False)
            ask = to_decimal(ask, name="ask", allow_zero=False)
            if ask < bid:
                raise ValueError("Ask must not be below bid")
        if (
            not isinstance(timestamp_ms, int)
            or isinstance(timestamp_ms, bool)
            or timestamp_ms < 0
        ):
            raise ValueError("Execution timestamp must be a non-negative integer")
        if self.order_manager.orders.get(order.order_id) is not order:
            raise ValueError("Order must be created through the risk-gated order manager")
        if (
            order.approval_id is None
            or order.approval_expires_at_ms is None
            or order.approved_reference_price is None
            or order.maximum_price_drift_pct is None
        ):
            self.order_manager.cancel(order)
            return None
        if order.status not in (OrderStatus.OPEN, OrderStatus.PARTIALLY_FILLED):
            return None
        fill_event_key = (order.order_id, timestamp_ms)
        if fill_event_key in self._fill_events:
            return None
        if order.expires_at_ms is not None and timestamp_ms >= order.expires_at_ms:
            expired = self.order_manager.expire(order, timestamp_ms)
            if (
                expired
                and order.approval_expires_at_ms is not None
                and timestamp_ms >= order.approval_expires_at_ms
            ):
                self._audit_approval_state(
                    order,
                    "paper_approval_expired",
                    timestamp_ms,
                    "EXPIRED",
                )
            return None
        result = simulate_fill(
            order,
            current_price,
            bid,
            ask,
            available_liquidity,
            timestamp_ms,
            self.fee_schedule,
            partial_fill_fraction=partial_fill_fraction,
        )
        if result is None:
            return None
        approved_price = order.approved_reference_price
        price_drift_pct = (
            abs(result.average_price - approved_price) / approved_price * 100
        )
        if price_drift_pct > order.maximum_price_drift_pct:
            self.order_manager.cancel(order)
            self._audit_approval_state(
                order,
                "paper_order_voided",
                timestamp_ms,
                "VOID_PRICE_DRIFT",
            )
            return None
        transaction_id = f"{order.order_id}:{timestamp_ms}:{order.filled_quantity}:{result.fillable_quantity}"
        fill = Fill(
            transaction_id=transaction_id,
            timestamp_ms=timestamp_ms,
            symbol=order.symbol,
            side=order.side,
            quantity=result.fillable_quantity,
            price=result.average_price,
            gross_notional=result.fillable_quantity * result.average_price,
            fee=result.fee,
            slippage=result.slippage,
            spread_cost=result.spread_cost,
            fill_type="ENTRY" if order.side == "BUY" else "EXIT",
        )
        if fill.transaction_id in {existing.transaction_id for existing in order.fills}:
            return None
        self._fill_events.add((order.order_id, timestamp_ms))
        if order.reference_price is None:
            raise RuntimeError("Approved order is missing its submission reference price")
        attribution = attribute_slippage(
            side=order.side,
            approved_price=approved_price,
            submission_price=order.reference_price,
            fill_price=fill.price,
            quantity=fill.quantity,
            bid=bid,
            ask=ask,
            available_liquidity=available_liquidity,
        )
        self.order_manager.apply_fill(
            order,
            fill,
            timestamp_ms,
            slippage_attribution=attribution,
        )
        if fill.side == "BUY":
            accepted = self.portfolio.apply_buy_fill(
                fill.transaction_id,
                timestamp_ms,
                fill.symbol,
                fill.quantity,
                fill.price,
                fill.fee,
                fill.slippage,
                fill.spread_cost,
            )
            if not accepted:
                raise RuntimeError("Atomic paper entry accounting rejected a validated fill")
        else:
            accepted = self.portfolio.apply_sell_fill(
                fill.transaction_id,
                timestamp_ms,
                fill.symbol,
                fill.quantity,
                fill.price,
                fill.fee,
                fill.slippage,
                fill.spread_cost,
            )
            if not accepted:
                raise RuntimeError("Atomic paper exit accounting rejected a validated fill")
        return fill

    def _audit_approval_state(
        self,
        order: PaperOrder,
        event_type: str,
        timestamp_ms: int,
        state: str,
    ) -> None:
        callback = self.order_manager.ledger.audit_callback
        if callback is not None:
            callback(AuditEvent.create(
                event_type,
                correlation_id=order.correlation_id or order.order_id,
                timestamp_ms=timestamp_ms,
                details={
                    "decision_id": order.decision_id,
                    "approval_id": order.approval_id,
                    "operator_action": order.operator_action,
                    "approval_expires_at_ms": order.approval_expires_at_ms,
                    "approval_ttl_state": state,
                },
            ))
