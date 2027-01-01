from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from uuid import uuid4

from ..decimal_boundary import to_decimal
from ..intelligence.audit import AuditEvent
from .order_models import OrderSide, OrderType

MAX_APPROVAL_TTL_MS = 60_000
_APPROVAL_ISSUER = object()


class OperatorAction(StrEnum):
    APPROVE = "APPROVE"
    EDIT_SIZE_STOP = "EDIT_SIZE_STOP"
    REJECT = "REJECT"


class HumanApprovalRequiredError(PermissionError):
    pass


@dataclass(frozen=True)
class PaperApproval:
    approval_id: str
    decision_id: str
    correlation_id: str
    operator_id: str
    action: OperatorAction
    symbol: str
    side: OrderSide
    order_type: OrderType
    approved_at_ms: int
    expires_at_ms: int
    approved_price: Decimal
    approved_quantity: Decimal
    approved_limit_price: Decimal | None
    approved_stop_price: Decimal | None
    maximum_price_drift_pct: Decimal
    _issuer: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        for name in ("approval_id", "decision_id", "correlation_id", "operator_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or len(value) > 256:
                raise ValueError(f"{name} must contain 1-256 characters")
        if not isinstance(self.action, OperatorAction):
            raise TypeError("Operator action must be an OperatorAction")
        if not self.symbol.strip() or len(self.symbol) > 32:
            raise ValueError("Approval symbol must contain 1-32 characters")
        object.__setattr__(self, "symbol", self.symbol.upper())
        if self.side not in ("BUY", "SELL"):
            raise ValueError("Approval side must be BUY or SELL")
        if not isinstance(self.order_type, OrderType):
            raise TypeError("Approval order type must be an OrderType")
        for name in ("approved_at_ms", "expires_at_ms"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if (
            self.expires_at_ms <= self.approved_at_ms
            or self.expires_at_ms - self.approved_at_ms > MAX_APPROVAL_TTL_MS
        ):
            raise ValueError("Approval TTL must be positive and no longer than 60 seconds")
        object.__setattr__(
            self,
            "approved_price",
            to_decimal(self.approved_price, name="approved price", allow_zero=False),
        )
        object.__setattr__(
            self,
            "approved_quantity",
            to_decimal(
                self.approved_quantity,
                name="approved quantity",
                allow_zero=False,
            ),
        )
        if self.approved_limit_price is not None:
            object.__setattr__(
                self,
                "approved_limit_price",
                to_decimal(
                    self.approved_limit_price,
                    name="approved limit price",
                    allow_zero=False,
                ),
            )
        if self.approved_stop_price is not None:
            object.__setattr__(
                self,
                "approved_stop_price",
                to_decimal(
                    self.approved_stop_price,
                    name="approved stop price",
                    allow_zero=False,
                ),
            )
        object.__setattr__(
            self,
            "maximum_price_drift_pct",
            to_decimal(
                self.maximum_price_drift_pct,
                name="maximum price drift percentage",
            ),
        )
        if self.maximum_price_drift_pct < 0:
            raise ValueError("Maximum price drift percentage must be non-negative")

    def require_authorized_terms(
        self,
        *,
        decision_id: str,
        correlation_id: str,
        symbol: str,
        side: OrderSide,
        order_type: OrderType,
        quantity: Decimal,
        reference_price: Decimal,
        limit_price: Decimal | None,
        stop_price: Decimal | None,
        now_ms: int,
    ) -> None:
        if self._issuer is not _APPROVAL_ISSUER:
            raise HumanApprovalRequiredError(
                "Approval must be issued by the operator approval gate"
            )
        if self.action == OperatorAction.REJECT:
            raise HumanApprovalRequiredError("Operator explicitly rejected this decision")
        if decision_id != self.decision_id or correlation_id != self.correlation_id:
            raise HumanApprovalRequiredError("Approval is bound to a different decision")
        if (
            symbol.upper() != self.symbol
            or side != self.side
            or order_type != self.order_type
        ):
            raise HumanApprovalRequiredError(
                "Order symbol, side, or type differs from the approved terms"
            )
        if not self.approved_at_ms <= now_ms < self.expires_at_ms:
            raise HumanApprovalRequiredError("Operator approval is expired or not yet valid")
        quantity = to_decimal(quantity, name="order quantity", allow_zero=False)
        reference_price = to_decimal(
            reference_price,
            name="order reference price",
            allow_zero=False,
        )
        normalized_limit = (
            to_decimal(limit_price, name="limit price", allow_zero=False)
            if limit_price is not None
            else None
        )
        if (
            quantity != self.approved_quantity
            or normalized_limit != self.approved_limit_price
            or stop_price != self.approved_stop_price
        ):
            raise HumanApprovalRequiredError(
                "Order size or stop differs from the operator-approved terms"
            )
        drift_pct = abs(reference_price - self.approved_price) / self.approved_price * 100
        if drift_pct > self.maximum_price_drift_pct:
            raise HumanApprovalRequiredError(
                "Price drift exceeded the operator-approved threshold"
            )


class OperatorApprovalGate:
    def __init__(self, audit: Callable[[AuditEvent], object]) -> None:
        self._audit = audit

    def record_action(
        self,
        *,
        decision_id: str,
        correlation_id: str,
        operator_id: str,
        action: OperatorAction,
        symbol: str,
        side: OrderSide,
        order_type: OrderType,
        price: Decimal,
        quantity: Decimal,
        limit_price: Decimal | None,
        stop_price: Decimal | None,
        now_ms: int,
        ttl_ms: int,
        maximum_price_drift_pct: Decimal,
    ) -> PaperApproval | None:
        if not isinstance(action, OperatorAction):
            raise TypeError("Operator action must be an OperatorAction")
        for name, value in (
            ("decision_id", decision_id),
            ("correlation_id", correlation_id),
            ("operator_id", operator_id),
            ("symbol", symbol),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if len(decision_id) > 256 or len(correlation_id) > 256 or len(operator_id) > 256:
            raise ValueError("Approval decision/operator identifiers exceed 256 characters")
        if len(symbol) > 32:
            raise ValueError("Approval symbol exceeds 32 characters")
        if side not in ("BUY", "SELL"):
            raise ValueError("Approval side must be BUY or SELL")
        if not isinstance(order_type, OrderType):
            raise TypeError("Approval order type must be an OrderType")
        if not isinstance(ttl_ms, int) or isinstance(ttl_ms, bool):
            raise TypeError("Approval TTL must be an integer number of milliseconds")
        if ttl_ms <= 0 or ttl_ms > MAX_APPROVAL_TTL_MS:
            raise ValueError("Approval TTL must be between 1 and 60000 milliseconds")
        normalized_price = to_decimal(price, name="approved price", allow_zero=False)
        normalized_quantity = to_decimal(
            quantity,
            name="approved quantity",
            allow_zero=False,
        )
        normalized_limit = (
            to_decimal(limit_price, name="approved limit price", allow_zero=False)
            if limit_price is not None
            else None
        )
        normalized_stop = (
            to_decimal(stop_price, name="approved stop price", allow_zero=False)
            if stop_price is not None
            else None
        )
        normalized_drift = to_decimal(
            maximum_price_drift_pct,
            name="maximum price drift percentage",
        )
        if normalized_drift < 0:
            raise ValueError("Maximum price drift percentage must be non-negative")
        approval_id = uuid4().hex
        event_type = (
            "operator_rejected"
            if action == OperatorAction.REJECT
            else "operator_approved"
        )
        self._audit(AuditEvent.create(
            event_type,
            correlation_id=correlation_id,
            timestamp_ms=now_ms,
            details={
                "approval_id": approval_id,
                "decision_id": decision_id,
                "operator_id": operator_id,
                "action": action.value,
                "symbol": symbol.upper(),
                "side": side,
                "order_type": order_type.value,
                "ttl_state": "ACTIVE" if action != OperatorAction.REJECT else "NOT_ISSUED",
                "price": str(normalized_price),
                "quantity": str(normalized_quantity),
                "limit_price": (
                    str(normalized_limit) if normalized_limit is not None else None
                ),
                "stop_price": (
                    str(normalized_stop) if normalized_stop is not None else None
                ),
                "expires_at_ms": now_ms + ttl_ms,
            },
        ))
        if action == OperatorAction.REJECT:
            return None
        return PaperApproval(
            approval_id=approval_id,
            decision_id=decision_id,
            correlation_id=correlation_id,
            operator_id=operator_id,
            action=action,
            symbol=symbol,
            side=side,
            order_type=order_type,
            approved_at_ms=now_ms,
            expires_at_ms=now_ms + ttl_ms,
            approved_price=normalized_price,
            approved_quantity=normalized_quantity,
            approved_limit_price=normalized_limit,
            approved_stop_price=normalized_stop,
            maximum_price_drift_pct=normalized_drift,
            _issuer=_APPROVAL_ISSUER,
        )
