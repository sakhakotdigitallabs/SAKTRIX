from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Literal

from ..decimal_boundary import to_decimal

OrderSide = Literal["BUY", "SELL"]
FillType = Literal["ENTRY", "EXIT"]


class OrderStatus(str, Enum):
    CREATED = "CREATED"
    VALIDATED = "VALIDATED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    OPEN = "OPEN"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCEL_PENDING = "CANCEL_PENDING"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    POST_ONLY = "POST_ONLY"
    STOP_LOSS = "STOP_LOSS"
    TAKE_PROFIT = "TAKE_PROFIT"


VALID_TRANSITIONS: dict[OrderStatus, set[OrderStatus]] = {
    OrderStatus.CREATED: {OrderStatus.VALIDATED, OrderStatus.REJECTED},
    OrderStatus.VALIDATED: {OrderStatus.OPEN, OrderStatus.REJECTED, OrderStatus.CANCELLED},
    OrderStatus.REJECTED: set(),
    OrderStatus.FAILED: set(),
    OrderStatus.OPEN: {OrderStatus.PARTIALLY_FILLED, OrderStatus.FILLED, OrderStatus.CANCEL_PENDING,
                       OrderStatus.EXPIRED, OrderStatus.CANCELLED},
    OrderStatus.PARTIALLY_FILLED: {OrderStatus.PARTIALLY_FILLED, OrderStatus.FILLED,
                                   OrderStatus.CANCEL_PENDING, OrderStatus.EXPIRED, OrderStatus.CANCELLED},
    OrderStatus.FILLED: set(),
    OrderStatus.CANCEL_PENDING: {OrderStatus.CANCELLED, OrderStatus.PARTIALLY_FILLED},
    OrderStatus.CANCELLED: set(),
    OrderStatus.EXPIRED: set(),
}


@dataclass(frozen=True)
class Fill:
    transaction_id: str
    timestamp_ms: int
    symbol: str
    side: OrderSide
    quantity: Decimal
    price: Decimal
    gross_notional: Decimal
    fee: Decimal
    slippage: Decimal
    spread_cost: Decimal
    fill_type: FillType

    def __post_init__(self) -> None:
        if not self.transaction_id.strip() or not self.symbol.strip():
            raise ValueError("Fill requires a transaction ID and symbol")
        if self.side not in ("BUY", "SELL") or self.fill_type not in ("ENTRY", "EXIT"):
            raise ValueError("Fill side or type is invalid")
        if (
            not isinstance(self.timestamp_ms, int)
            or isinstance(self.timestamp_ms, bool)
            or self.timestamp_ms < 0
        ):
            raise ValueError("Fill timestamp must be a non-negative integer")
        for name in ("quantity", "price", "gross_notional"):
            object.__setattr__(
                self,
                name,
                to_decimal(
                    getattr(self, name),
                    name=f"fill {name}",
                    allow_zero=False,
                ),
            )
        for name in ("fee", "slippage", "spread_cost"):
            object.__setattr__(
                self,
                name,
                to_decimal(getattr(self, name), name=f"fill {name}"),
            )
        if self.quantity * self.price != self.gross_notional:
            raise ValueError("Fill gross notional must equal quantity multiplied by price")


@dataclass
class PaperOrder:
    order_id: str
    symbol: str
    side: OrderSide
    order_type: OrderType
    requested_quantity: Decimal
    limit_price: Decimal | None = None
    stop_price: Decimal | None = None
    status: OrderStatus = OrderStatus.CREATED
    filled_quantity: Decimal = Decimal(0)
    average_fill_price: Decimal | None = None
    accumulated_fee: Decimal = Decimal(0)
    accumulated_slippage: Decimal = Decimal(0)
    accumulated_spread_cost: Decimal = Decimal(0)
    created_at_ms: int = 0
    expires_at_ms: int | None = None
    reference_price: Decimal | None = None
    decision_id: str | None = None
    correlation_id: str | None = None
    approval_id: str | None = None
    operator_action: str | None = None
    approval_expires_at_ms: int | None = None
    approved_reference_price: Decimal | None = None
    maximum_price_drift_pct: Decimal | None = None
    rejection_reason: str | None = None
    fills: list[Fill] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.order_id.strip() or not self.symbol.strip():
            raise ValueError("Paper order requires an order ID and symbol")
        if self.side not in ("BUY", "SELL"):
            raise ValueError("Paper order side must be BUY or SELL")
        if not isinstance(self.order_type, OrderType):
            raise TypeError("Paper order type must be an OrderType")
        self.requested_quantity = to_decimal(
            self.requested_quantity,
            name="requested quantity",
            allow_zero=False,
        )
        self.filled_quantity = to_decimal(
            self.filled_quantity,
            name="filled quantity",
        )
        if self.filled_quantity > self.requested_quantity:
            raise ValueError("Filled quantity cannot exceed requested quantity")
        for name in (
            "limit_price",
            "stop_price",
            "average_fill_price",
            "reference_price",
            "approved_reference_price",
        ):
            value = getattr(self, name)
            if value is not None:
                setattr(
                    self,
                    name,
                    to_decimal(value, name=name, allow_zero=False),
                )
        if self.maximum_price_drift_pct is not None:
            self.maximum_price_drift_pct = to_decimal(
                self.maximum_price_drift_pct,
                name="maximum price drift percentage",
            )
            if self.maximum_price_drift_pct < 0:
                raise ValueError("Maximum price drift percentage must be non-negative")
        for name in (
            "decision_id",
            "correlation_id",
            "approval_id",
            "operator_action",
        ):
            value = getattr(self, name)
            if value is not None and (not value.strip() or len(value) > 256):
                raise ValueError(f"{name} must contain 1-256 characters when set")
        if self.operator_action not in (None, "APPROVE", "EDIT_SIZE_STOP"):
            raise ValueError("Paper order must retain a positive operator action")
        for name in (
            "accumulated_fee",
            "accumulated_slippage",
            "accumulated_spread_cost",
        ):
            setattr(
                self,
                name,
                to_decimal(getattr(self, name), name=name),
            )
        for name in (
            "created_at_ms",
            "expires_at_ms",
            "approval_expires_at_ms",
        ):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, int)
                or isinstance(value, bool)
                or value < 0
            ):
                raise ValueError(f"{name} must be a non-negative integer")

    @property
    def remaining_quantity(self) -> Decimal:
        return max(Decimal(0), self.requested_quantity - self.filled_quantity)

    def transition(self, next_status: OrderStatus) -> None:
        if next_status not in VALID_TRANSITIONS[self.status]:
            raise ValueError(f"Invalid order transition: {self.status.value} -> {next_status.value}")
        self.status = next_status
