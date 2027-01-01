from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Protocol


class ProtectionStatus(StrEnum):
    DISABLED = "DISABLED"
    UNCONFIGURED = "UNCONFIGURED"


@dataclass(frozen=True)
class ProtectedFillRequest:
    order_id: str
    symbol: str
    filled_quantity: Decimal
    stop_price: Decimal
    target_price: Decimal

    def __post_init__(self) -> None:
        if not self.order_id.strip() or not self.symbol.strip():
            raise ValueError("Protected fill requires an order ID and symbol")
        for name in ("filled_quantity", "stop_price", "target_price"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise ValueError(f"{name} must be a positive finite Decimal")
        if self.stop_price >= self.target_price:
            raise ValueError("Long Spot protection stop must be below its target")


class IsolatedTestnetFuturesProtectionPort(Protocol):
    """Future adapter contract; production has no implementation or credentials."""

    async def place_stop_and_target(
        self, request: ProtectedFillRequest
    ) -> None: ...

    async def emergency_flatten(self, request: ProtectedFillRequest) -> None: ...

    async def alert_protection_failure(
        self,
        request: ProtectedFillRequest,
        error: Exception,
    ) -> None: ...


@dataclass(frozen=True)
class ProtectionContract:
    enabled: bool = False
    isolated_testnet_only: bool = True
    attach_after_fill: bool = True
    emergency_flatten_on_failure: bool = True
    alert_on_failure: bool = True
    status: ProtectionStatus = ProtectionStatus.UNCONFIGURED

    def __post_init__(self) -> None:
        if not all(isinstance(value, bool) for value in (
            self.enabled,
            self.isolated_testnet_only,
            self.attach_after_fill,
            self.emergency_flatten_on_failure,
            self.alert_on_failure,
        )):
            raise TypeError("Protection contract switches must be bool")
        if self.enabled and not self.isolated_testnet_only:
            raise ValueError("Protection adapter may only be isolated-testnet gated")
        if self.enabled and self.status != ProtectionStatus.UNCONFIGURED:
            raise ValueError(
                "Protection remains unconfigured until a separately reviewed adapter exists"
            )

    def require_testnet_scope(
        self,
        *,
        venue_scope: str,
        live_trading_enabled: bool,
        adapter_configured: bool,
    ) -> None:
        if live_trading_enabled:
            raise PermissionError("Live mainnet protection is not supported")
        if not self.enabled:
            raise PermissionError("Exchange-side protection contract is disabled")
        if venue_scope != "ISOLATED_TESTNET_FUTURES":
            raise PermissionError("Protection may only use isolated Futures Testnet")
        if not adapter_configured:
            raise PermissionError("No isolated Testnet protection adapter is configured")
