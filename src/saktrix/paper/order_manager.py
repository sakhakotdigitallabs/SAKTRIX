from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from ..decimal_boundary import to_decimal
from ..execution.ledger import (
    ExecutionLedger,
    ExecutionState,
    IdempotencyConflictError,
    StoredExecutionOrder,
)
from ..execution.risk import OrderIntent, OrderRiskContext, PreTradeRiskGuard
from ..execution.slippage import SlippageAttribution
from .approval import PaperApproval
from .exchange_filters import ExchangeFilter
from .order_models import Fill, OrderSide, OrderStatus, OrderType, PaperOrder


def _required_int(value: object, field: str) -> int:
    if not isinstance(value, int):
        raise TypeError(f"Invalid persisted integer field: {field}")
    return value


class OrderManager:
    def __init__(
        self,
        exchange_filter: ExchangeFilter,
        risk_guard: PreTradeRiskGuard,
        ledger: ExecutionLedger,
    ) -> None:
        self.exchange_filter = exchange_filter
        self.risk_guard = risk_guard
        self.ledger = ledger
        self.orders: dict[str, PaperOrder] = {}
        self._restore_orders()

    def create(
        self,
        order_id: str,
        symbol: str,
        side: OrderSide,
        order_type: OrderType,
        quantity: Decimal,
        price: Decimal,
        stop_price: Decimal | None = None,
        limit_price: Decimal | None = None,
        created_at_ms: int = 0,
        expires_at_ms: int | None = None,
        *,
        risk_context: OrderRiskContext,
        approval: PaperApproval | None = None,
        decision_id: str | None = None,
        correlation_id: str | None = None,
    ) -> PaperOrder:
        if not order_id.strip() or not symbol.strip():
            raise ValueError("Order requires a client ID and symbol")
        if side not in ("BUY", "SELL"):
            raise ValueError("Side must be BUY or SELL")
        if not isinstance(order_type, OrderType):
            raise TypeError("Order type must be an OrderType")
        for field, value in (
            ("created_at_ms", created_at_ms),
            ("expires_at_ms", expires_at_ms),
        ):
            if value is not None and (
                not isinstance(value, int)
                or isinstance(value, bool)
                or value < 0
            ):
                raise ValueError(f"{field} must be a non-negative integer")
        quantity = to_decimal(quantity, name="order quantity", allow_zero=False)
        price = to_decimal(price, name="reference price", allow_zero=False)
        if limit_price is not None:
            limit_price = to_decimal(
                limit_price,
                name="limit price",
                allow_zero=False,
            )
        if stop_price is not None:
            stop_price = to_decimal(
                stop_price,
                name="stop price",
                allow_zero=False,
            )
        approved_expiry = approval.expires_at_ms if approval is not None else None
        if approved_expiry is not None:
            expires_at_ms = (
                min(expires_at_ms, approved_expiry)
                if expires_at_ms is not None
                else approved_expiry
            )
        payload: dict[str, object] = {
            "symbol": symbol,
            "side": side,
            "order_type": order_type.value,
            "requested_quantity": str(quantity),
            "reference_price": str(price),
            "limit_price": str(limit_price) if limit_price is not None else None,
            "stop_price": str(stop_price) if stop_price is not None else None,
            "created_at_ms": created_at_ms,
            "expires_at_ms": expires_at_ms,
            "decision_id": decision_id,
            "correlation_id": (
                correlation_id
            ),
            "approval_id": approval.approval_id if approval is not None else None,
            "operator_action": (
                approval.action.value if approval is not None else None
            ),
            "approval_expires_at_ms": approved_expiry,
            "approved_reference_price": (
                str(approval.approved_price) if approval is not None else None
            ),
            "maximum_price_drift_pct": (
                str(approval.maximum_price_drift_pct)
                if approval is not None
                else None
            ),
        }
        existing = self.ledger.get_order(order_id)
        if existing is not None:
            if existing.payload != payload:
                raise IdempotencyConflictError(
                    f"client_order_id {order_id!r} was already used for a different order"
                )
            order = self.orders.get(order_id)
            if order is None:
                order = self._restore_order(existing)
                self.orders[order_id] = order
            return order

        if created_at_ms != risk_context.now_ms:
            raise ValueError(
                "Paper order creation time must match the risk-assessment time"
            )
        prior_order_times = [
            order.created_at_ms
            for order in self.orders.values()
            if order.symbol == symbol
        ]
        if prior_order_times:
            previous = max(prior_order_times)
            if risk_context.last_order_at_ms is None or previous > risk_context.last_order_at_ms:
                risk_context = replace(risk_context, last_order_at_ms=previous)
        intent = OrderIntent(
            client_order_id=order_id,
            symbol=symbol,
            side=side,
            quantity=quantity,
            reference_price=price,
        )
        self.risk_guard.require_approved(intent, risk_context)
        if approval is None:
            raise PermissionError(
                "A current human approval is required before creating a paper order"
            )
        if decision_id is None or correlation_id is None:
            raise PermissionError(
                "Paper order creation requires the approved decision and correlation IDs"
            )
        approval.require_authorized_terms(
            decision_id=decision_id,
            correlation_id=correlation_id,
            symbol=symbol,
            side=side,
            order_type=order_type,
            quantity=quantity,
            reference_price=price,
            limit_price=limit_price,
            stop_price=stop_price,
            now_ms=risk_context.now_ms,
        )
        created = self.ledger.create_order(order_id, payload, created_at_ms)
        if not created:
            stored = self.ledger.get_order(order_id)
            if stored is None:
                raise RuntimeError("Execution ledger lost an idempotent order")
            if stored.payload != payload:
                raise IdempotencyConflictError(
                    f"client_order_id {order_id!r} was already used for a different order"
                )
            order = self._restore_order(stored)
            self.orders[order_id] = order
            return order
        order = PaperOrder(
            order_id=order_id,
            symbol=symbol,
            side=side,
            order_type=order_type,
            requested_quantity=quantity,
            limit_price=limit_price,
            stop_price=stop_price,
            created_at_ms=created_at_ms,
            expires_at_ms=expires_at_ms,
            reference_price=price,
            decision_id=decision_id,
            correlation_id=correlation_id,
            approval_id=approval.approval_id,
            operator_action=approval.action.value,
            approval_expires_at_ms=approved_expiry,
            approved_reference_price=approval.approved_price,
            maximum_price_drift_pct=approval.maximum_price_drift_pct,
        )
        self.orders[order_id] = order
        return order

    def create_from_intent(
        self,
        intent: OrderIntent,
        order_type: OrderType,
        *,
        risk_context: OrderRiskContext,
        stop_price: Decimal | None = None,
        limit_price: Decimal | None = None,
        created_at_ms: int = 0,
        expires_at_ms: int | None = None,
        approval: PaperApproval | None = None,
        decision_id: str | None = None,
        correlation_id: str | None = None,
    ) -> PaperOrder:
        return self.create(
            intent.client_order_id,
            intent.symbol,
            intent.side,
            order_type,
            intent.quantity,
            intent.reference_price,
            stop_price,
            limit_price,
            created_at_ms,
            expires_at_ms,
            risk_context=risk_context,
            approval=approval,
            decision_id=decision_id,
            correlation_id=correlation_id,
        )

    def _restore_orders(self) -> None:
        for stored in self.ledger.list_orders():
            self.orders[stored.client_order_id] = self._restore_order(stored)

    @staticmethod
    def _restore_order(stored: StoredExecutionOrder) -> PaperOrder:
        payload = stored.payload
        side_value = payload["side"]
        if side_value not in ("BUY", "SELL"):
            raise RuntimeError(f"Invalid persisted order side: {side_value!r}")
        status_by_state = {
            ExecutionState.PENDING: OrderStatus.CREATED,
            ExecutionState.SUBMITTED: OrderStatus.OPEN,
            ExecutionState.PARTIAL: OrderStatus.PARTIALLY_FILLED,
            ExecutionState.FILLED: OrderStatus.FILLED,
            ExecutionState.CANCELED: OrderStatus.CANCELLED,
            ExecutionState.REJECTED: OrderStatus.REJECTED,
            ExecutionState.FAILED: OrderStatus.FAILED,
        }
        order = PaperOrder(
            order_id=stored.client_order_id,
            symbol=str(payload["symbol"]),
            side=side_value,
            order_type=OrderType(str(payload["order_type"])),
            requested_quantity=to_decimal(
                str(payload["requested_quantity"]),
                name="persisted requested quantity",
                allow_zero=False,
            ),
            limit_price=(
                to_decimal(
                    str(payload["limit_price"]),
                    name="persisted limit price",
                    allow_zero=False,
                )
                if payload["limit_price"] is not None else None
            ),
            stop_price=(
                to_decimal(
                    str(payload["stop_price"]),
                    name="persisted stop price",
                    allow_zero=False,
                )
                if payload["stop_price"] is not None else None
            ),
            status=status_by_state[stored.state],
            created_at_ms=_required_int(payload["created_at_ms"], "created_at_ms"),
            expires_at_ms=(
                _required_int(payload["expires_at_ms"], "expires_at_ms")
                if payload["expires_at_ms"] is not None else None
            ),
            reference_price=to_decimal(
                str(payload["reference_price"]),
                name="persisted reference price",
                allow_zero=False,
            ),
            decision_id=(
                str(payload["decision_id"])
                if payload.get("decision_id") is not None else None
            ),
            correlation_id=(
                str(payload["correlation_id"])
                if payload.get("correlation_id") is not None else None
            ),
            approval_id=(
                str(payload["approval_id"])
                if payload.get("approval_id") is not None else None
            ),
            operator_action=(
                str(payload["operator_action"])
                if payload.get("operator_action") is not None
                else None
            ),
            approval_expires_at_ms=(
                _required_int(
                    payload["approval_expires_at_ms"],
                    "approval_expires_at_ms",
                )
                if payload.get("approval_expires_at_ms") is not None
                else None
            ),
            approved_reference_price=(
                to_decimal(
                    str(payload["approved_reference_price"]),
                    name="persisted approved reference price",
                    allow_zero=False,
                )
                if payload.get("approved_reference_price") is not None
                else None
            ),
            maximum_price_drift_pct=(
                to_decimal(
                    str(payload["maximum_price_drift_pct"]),
                    name="persisted maximum price drift",
                )
                if payload.get("maximum_price_drift_pct") is not None
                else None
            ),
        )
        for record in stored.fills:
            fill_side = record["side"]
            fill_type = record["fill_type"]
            if fill_side not in ("BUY", "SELL"):
                raise RuntimeError(f"Invalid persisted fill side: {fill_side!r}")
            if fill_type not in ("ENTRY", "EXIT"):
                raise RuntimeError(f"Invalid persisted fill type: {fill_type!r}")
            fill = Fill(
                transaction_id=str(record["transaction_id"]),
                timestamp_ms=_required_int(record["timestamp_ms"], "timestamp_ms"),
                symbol=str(record["symbol"]),
                side=fill_side,
                quantity=to_decimal(
                    str(record["quantity"]),
                    name="persisted fill quantity",
                    allow_zero=False,
                ),
                price=to_decimal(
                    str(record["price"]),
                    name="persisted fill price",
                    allow_zero=False,
                ),
                gross_notional=to_decimal(
                    str(record["gross_notional"]),
                    name="persisted gross notional",
                    allow_zero=False,
                ),
                fee=to_decimal(str(record["fee"]), name="persisted fee"),
                slippage=to_decimal(
                    str(record["slippage"]),
                    name="persisted slippage",
                ),
                spread_cost=to_decimal(
                    str(record["spread_cost"]),
                    name="persisted spread cost",
                ),
                fill_type=fill_type,
            )
            previous = order.filled_quantity
            order.fills.append(fill)
            order.filled_quantity += fill.quantity
            order.average_fill_price = (
                fill.price if order.average_fill_price is None
                else (order.average_fill_price * previous + fill.price * fill.quantity)
                / order.filled_quantity
            )
            order.accumulated_fee += fill.fee
            order.accumulated_slippage += fill.slippage
            order.accumulated_spread_cost += fill.spread_cost
        return order

    def validate(self, order: PaperOrder, reference_price: Decimal) -> bool:
        if order.symbol != self.exchange_filter.symbol:
            order.rejection_reason = f"Unsupported symbol: {order.symbol}"
            self.ledger.transition(
                order.order_id, ExecutionState.REJECTED, order.created_at_ms
            )
            order.transition(OrderStatus.REJECTED)
            return False
        valid, reason = self.exchange_filter.validate(order.requested_quantity, reference_price)
        if not valid:
            order.rejection_reason = reason
            self.ledger.transition(
                order.order_id, ExecutionState.REJECTED, order.created_at_ms
            )
            order.transition(OrderStatus.REJECTED)
            return False
        if order.side not in ("BUY", "SELL"):
            order.rejection_reason = "Side must be BUY or SELL."
            self.ledger.transition(
                order.order_id, ExecutionState.REJECTED, order.created_at_ms
            )
            order.transition(OrderStatus.REJECTED)
            return False
        if order.expires_at_ms is not None and order.expires_at_ms < order.created_at_ms:
            order.rejection_reason = "Expiry is before creation."
            self.ledger.transition(
                order.order_id, ExecutionState.REJECTED, order.created_at_ms
            )
            order.transition(OrderStatus.REJECTED)
            return False
        self.ledger.transition(
            order.order_id, ExecutionState.SUBMITTED, order.created_at_ms
        )
        order.transition(OrderStatus.VALIDATED)
        order.transition(OrderStatus.OPEN)
        return True

    def apply_fill(
        self,
        order: PaperOrder,
        fill: Fill,
        timestamp_ms: int,
        *,
        slippage_attribution: SlippageAttribution | None = None,
    ) -> None:
        if order.status in (OrderStatus.CANCELLED, OrderStatus.EXPIRED, OrderStatus.FILLED):
            raise ValueError("Cannot fill an inactive or completed order")
        if fill.quantity <= 0 or fill.quantity > order.remaining_quantity:
            raise ValueError("Fill quantity is invalid or exceeds remaining quantity")
        if any(existing.transaction_id == fill.transaction_id for existing in order.fills):
            return
        next_execution_state = (
            ExecutionState.FILLED
            if fill.quantity == order.remaining_quantity
            else ExecutionState.PARTIAL
        )
        fill_record: dict[str, object] = {
            "transaction_id": fill.transaction_id,
            "timestamp_ms": fill.timestamp_ms,
            "symbol": fill.symbol,
            "side": fill.side,
            "quantity": str(fill.quantity),
            "price": str(fill.price),
            "gross_notional": str(fill.gross_notional),
            "fee": str(fill.fee),
            "slippage": str(fill.slippage),
            "spread_cost": str(fill.spread_cost),
            "fill_type": fill.fill_type,
        }
        if slippage_attribution is not None:
            fill_record["slippage_attribution"] = slippage_attribution.to_record()
        self.ledger.transition(
            order.order_id,
            next_execution_state,
            timestamp_ms,
            fill=fill_record,
        )
        order.fills.append(fill)
        previous_filled = order.filled_quantity
        order.filled_quantity += fill.quantity
        if order.average_fill_price is None:
            order.average_fill_price = fill.price
        else:
            order.average_fill_price = (
                order.average_fill_price * previous_filled + fill.price * fill.quantity
            ) / order.filled_quantity
        order.accumulated_fee += fill.fee
        order.accumulated_slippage += fill.slippage
        order.accumulated_spread_cost += fill.spread_cost
        if order.remaining_quantity == 0:
            order.transition(OrderStatus.FILLED)
        else:
            order.transition(OrderStatus.PARTIALLY_FILLED)

    def cancel(self, order: PaperOrder) -> bool:
        if order.status in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED, OrderStatus.EXPIRED):
            return False
        self.ledger.transition(
            order.order_id, ExecutionState.CANCELED, order.created_at_ms
        )
        if order.status == OrderStatus.OPEN:
            order.transition(OrderStatus.CANCELLED)
        else:
            order.transition(OrderStatus.CANCEL_PENDING)
            order.transition(OrderStatus.CANCELLED)
        return True

    def expire(self, order: PaperOrder, timestamp_ms: int) -> bool:
        if (
            order.expires_at_ms is not None
            and timestamp_ms >= order.expires_at_ms
            and order.status not in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED)
        ):
            self.ledger.transition(
                order.order_id, ExecutionState.CANCELED, timestamp_ms
            )
            order.transition(OrderStatus.EXPIRED)
            return True
        return False
