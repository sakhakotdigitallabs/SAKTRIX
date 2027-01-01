from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum


class ReconciliationMismatchCode(StrEnum):
    LOCAL_ORDER_MISSING_ON_VENUE = "local_order_missing_on_venue"
    ORPHAN_VENUE_ORDER = "orphan_venue_order"
    MISSING_PROTECTIVE_STOP = "missing_protective_stop"
    MISSING_PROTECTIVE_TARGET = "missing_protective_target"
    QUANTITY_MISMATCH = "quantity_mismatch"


@dataclass(frozen=True)
class ReconciliationOrder:
    order_id: str
    symbol: str
    quantity: Decimal
    active: bool
    protective_for: str | None = None
    protective_kind: str | None = None

    def __post_init__(self) -> None:
        if not self.order_id.strip() or not self.symbol.strip():
            raise ValueError("Reconciliation order requires an ID and symbol")
        if not self.quantity.is_finite() or self.quantity < 0:
            raise ValueError("Reconciliation quantity must be finite and non-negative")
        if not isinstance(self.active, bool):
            raise TypeError("Reconciliation active state must be bool")
        if self.protective_kind not in (None, "STOP", "TARGET"):
            raise ValueError("Protective kind must be STOP, TARGET, or None")
        if (self.protective_for is None) != (self.protective_kind is None):
            raise ValueError("Protective order requires both parent ID and exit kind")


@dataclass(frozen=True)
class ReconciliationMismatch:
    code: ReconciliationMismatchCode
    order_id: str
    symbol: str
    details: str


def reconcile_order_snapshots(
    local_orders: tuple[ReconciliationOrder, ...],
    venue_orders: tuple[ReconciliationOrder, ...],
    *,
    local_positions_requiring_protection: frozenset[str] = frozenset(),
) -> tuple[ReconciliationMismatch, ...]:
    """Compare caller-supplied snapshots; this function performs no venue I/O."""
    local_active = {
        order.order_id: order for order in local_orders if order.active
    }
    venue_active = {
        order.order_id: order for order in venue_orders if order.active
    }
    mismatches: list[ReconciliationMismatch] = []
    for order_id, local in local_active.items():
        venue = venue_active.get(order_id)
        if venue is None:
            mismatches.append(ReconciliationMismatch(
                ReconciliationMismatchCode.LOCAL_ORDER_MISSING_ON_VENUE,
                order_id,
                local.symbol,
                "Local active order is absent from the supplied venue snapshot.",
            ))
        elif local.quantity != venue.quantity or local.symbol != venue.symbol:
            mismatches.append(ReconciliationMismatch(
                ReconciliationMismatchCode.QUANTITY_MISMATCH,
                order_id,
                local.symbol,
                "Local and venue order symbol/quantity differ.",
            ))
    for order_id, venue in venue_active.items():
        if order_id not in local_active and venue.protective_for is None:
            mismatches.append(ReconciliationMismatch(
                ReconciliationMismatchCode.ORPHAN_VENUE_ORDER,
                order_id,
                venue.symbol,
                "Active venue order has no matching local active order.",
            ))
    protective = {
        (order.protective_for, order.protective_kind)
        for order in venue_orders
        if order.active and order.protective_for is not None
    }
    for parent_id in sorted(local_positions_requiring_protection):
        parent = local_active.get(parent_id)
        symbol = parent.symbol if parent is not None else "UNKNOWN"
        for kind, code in (
            ("STOP", ReconciliationMismatchCode.MISSING_PROTECTIVE_STOP),
            ("TARGET", ReconciliationMismatchCode.MISSING_PROTECTIVE_TARGET),
        ):
            if (parent_id, kind) not in protective:
                mismatches.append(ReconciliationMismatch(
                    code,
                    parent_id,
                    symbol,
                    f"Venue snapshot has no active {kind.lower()} protection.",
                ))
    return tuple(mismatches)
