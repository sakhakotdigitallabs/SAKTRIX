from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..decimal_boundary import to_decimal
from ..paper.order_models import OrderSide
from .config import ExecutionConfig

MAX_SPOT_LEVERAGE = Decimal(1)


@dataclass(frozen=True)
class OrderIntent:
    client_order_id: str
    symbol: str
    side: OrderSide
    quantity: Decimal
    reference_price: Decimal
    leverage: Decimal = Decimal(1)

    def __post_init__(self) -> None:
        if not self.client_order_id.strip() or not self.symbol.strip():
            raise ValueError("Order intent requires an ID and symbol")
        if self.side not in ("BUY", "SELL"):
            raise ValueError("Order intent side must be BUY or SELL")
        object.__setattr__(
            self,
            "quantity",
            to_decimal(self.quantity, name="order quantity", allow_zero=False),
        )
        object.__setattr__(
            self,
            "reference_price",
            to_decimal(
                self.reference_price,
                name="reference price",
                allow_zero=False,
            ),
        )
        object.__setattr__(
            self,
            "leverage",
            to_decimal(self.leverage, name="order leverage", allow_zero=False),
        )

    @property
    def notional(self) -> Decimal:
        return self.quantity * self.reference_price


@dataclass(frozen=True)
class RiskPreview:
    """Sizing inputs for read-only risk assessment; this is never an order intent."""

    symbol: str
    side: OrderSide
    quantity: Decimal
    reference_price: Decimal
    leverage: Decimal = Decimal(1)

    def __post_init__(self) -> None:
        if self.side not in ("BUY", "SELL"):
            raise ValueError("Risk-preview side must be BUY or SELL")
        object.__setattr__(
            self,
            "quantity",
            to_decimal(self.quantity, name="preview quantity", allow_zero=False),
        )
        object.__setattr__(
            self,
            "reference_price",
            to_decimal(
                self.reference_price,
                name="preview reference price",
                allow_zero=False,
            ),
        )
        object.__setattr__(
            self,
            "leverage",
            to_decimal(self.leverage, name="preview leverage", allow_zero=False),
        )

    @property
    def notional(self) -> Decimal:
        return self.quantity * self.reference_price


@dataclass(frozen=True)
class OrderRiskContext:
    equity: Decimal
    daily_loss: Decimal
    open_positions: int
    current_position_notional: Decimal
    now_ms: int
    last_order_at_ms: int | None = None

    def __post_init__(self) -> None:
        for name, allow_zero in (
            ("equity", False),
            ("daily_loss", True),
            ("current_position_notional", True),
        ):
            object.__setattr__(
                self,
                name,
                to_decimal(
                    getattr(self, name),
                    name=name,
                    allow_zero=allow_zero,
                ),
            )
        if not isinstance(self.open_positions, int) or isinstance(
            self.open_positions, bool
        ) or self.open_positions < 0:
            raise ValueError("Open position count must be a non-negative integer")
        for name in ("now_ms", "last_order_at_ms"):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, int)
                or isinstance(value, bool)
                or value < 0
            ):
                raise ValueError(f"{name} must be a non-negative integer")


class RiskVetoError(ValueError):
    def __init__(self, reasons: tuple[str, ...]) -> None:
        self.reasons = reasons
        super().__init__("Order intent rejected by pre-trade risk: " + "; ".join(reasons))


class PreTradeRiskGuard:
    def __init__(
        self,
        config: ExecutionConfig,
        *,
        kill_switch_active: bool = False,
    ) -> None:
        if not isinstance(kill_switch_active, bool):
            raise TypeError("Kill-switch state must be bool")
        self.config = config
        self._kill_switch_active = kill_switch_active

    @property
    def kill_switch_active(self) -> bool:
        return self._kill_switch_active

    def assess(
        self, intent: OrderIntent | RiskPreview, context: OrderRiskContext
    ) -> tuple[str, ...]:
        reasons: list[str] = []
        if self._kill_switch_active:
            reasons.append("Code-level execution kill switch is active")
        if not intent.leverage.is_finite() or intent.leverage <= 0:
            reasons.append("Leverage must be positive and finite")
        elif intent.leverage > MAX_SPOT_LEVERAGE:
            reasons.append("Leverage exceeds the Spot-only cap of 1x")
        if isinstance(intent, OrderIntent) and not intent.client_order_id.strip():
            reasons.append("Client order ID is required")
        if intent.symbol.upper() not in self.config.symbol_allowlist:
            reasons.append(f"Symbol {intent.symbol} is not allowlisted")
        if not intent.quantity.is_finite() or not intent.reference_price.is_finite():
            reasons.append("Quantity and reference price must be finite")
        elif intent.quantity <= 0 or intent.reference_price <= 0:
            reasons.append("Quantity and reference price must be positive")
        if not context.equity.is_finite():
            reasons.append("Current equity must be finite")
        elif context.equity <= 0:
            reasons.append("Current equity must be positive and finite")
        if not context.daily_loss.is_finite() or context.daily_loss < 0:
            reasons.append("Daily loss must be finite and non-negative")
        if context.open_positions < 0:
            reasons.append("Open position count cannot be negative")
        if not context.current_position_notional.is_finite() or context.current_position_notional < 0:
            reasons.append("Current position notional must be finite and non-negative")
        if reasons:
            return tuple(reasons)

        if intent.side == "BUY":
            if context.daily_loss >= self.config.maximum_daily_loss:
                reasons.append("Maximum daily loss reached")
            if (
                context.current_position_notional + intent.notional
                > self.config.maximum_position_notional
            ):
                reasons.append("Maximum position notional exceeded")
            if (
                context.current_position_notional == 0
                and context.open_positions >= self.config.maximum_open_positions
            ):
                reasons.append("Maximum open position count reached")

        if context.last_order_at_ms is not None:
            elapsed_ms = context.now_ms - context.last_order_at_ms
            if elapsed_ms < self.config.cooldown_seconds * 1000:
                reasons.append("Order cooldown is active")
        return tuple(reasons)

    def require_approved(self, intent: OrderIntent, context: OrderRiskContext) -> None:
        reasons = self.assess(intent, context)
        if reasons:
            raise RiskVetoError(reasons)
