from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

from ..decimal_boundary import to_decimal
from ..intelligence.audit import AuditEvent
from ..user_data import user_data_path

if TYPE_CHECKING:
    from ..paper.portfolio import PaperPortfolio


def _required_int(value: object, field: str) -> int:
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or value < 0
    ):
        raise TypeError(f"Invalid persisted non-negative integer field: {field}")
    return value


class ExecutionState(str, Enum):
    PENDING = "PENDING"
    SUBMITTED = "SUBMITTED"
    PARTIAL = "PARTIAL"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"


TERMINAL_STATES = {
    ExecutionState.FILLED,
    ExecutionState.CANCELED,
    ExecutionState.REJECTED,
    ExecutionState.FAILED,
}

VALID_EXECUTION_TRANSITIONS: dict[ExecutionState, set[ExecutionState]] = {
    ExecutionState.PENDING: {
        ExecutionState.SUBMITTED,
        ExecutionState.CANCELED,
        ExecutionState.REJECTED,
        ExecutionState.FAILED,
    },
    ExecutionState.SUBMITTED: {
        ExecutionState.PARTIAL,
        ExecutionState.FILLED,
        ExecutionState.CANCELED,
        ExecutionState.REJECTED,
        ExecutionState.FAILED,
    },
    ExecutionState.PARTIAL: {
        ExecutionState.PARTIAL,
        ExecutionState.FILLED,
        ExecutionState.CANCELED,
        ExecutionState.FAILED,
    },
    ExecutionState.FILLED: set(),
    ExecutionState.CANCELED: set(),
    ExecutionState.REJECTED: set(),
    ExecutionState.FAILED: set(),
}


class IdempotencyConflictError(ValueError):
    pass


class InvalidExecutionTransitionError(ValueError):
    pass


@dataclass(frozen=True)
class StoredExecutionOrder:
    client_order_id: str
    payload: dict[str, object]
    state: ExecutionState
    fills: tuple[dict[str, object], ...]


class ExecutionLedger:
    def __init__(
        self,
        path: str | Path | None = None,
        *,
        audit_callback: Callable[[AuditEvent], object] | None = None,
    ) -> None:
        self.path = (
            Path(path) if path is not None else user_data_path("data/execution.db")
        )
        self.audit_callback = audit_callback
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(self.path), timeout=30)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=FULL")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=30000")
        self._create_schema()

    def _create_schema(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS execution_orders (
                client_order_id TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                state TEXT NOT NULL CHECK (
                    state IN ('PENDING','SUBMITTED','PARTIAL','FILLED',
                              'CANCELED','REJECTED','FAILED')
                ),
                created_at_ms INTEGER NOT NULL,
                updated_at_ms INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS execution_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                client_order_id TEXT NOT NULL REFERENCES execution_orders(client_order_id),
                from_state TEXT,
                to_state TEXT NOT NULL,
                timestamp_ms INTEGER NOT NULL,
                fill_json TEXT
            );
            CREATE TABLE IF NOT EXISTS execution_fills (
                transaction_id TEXT PRIMARY KEY,
                client_order_id TEXT NOT NULL REFERENCES execution_orders(client_order_id),
                timestamp_ms INTEGER NOT NULL,
                fill_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS execution_events_order_idx
                ON execution_events(client_order_id, event_id);
            """
        )

    def create_order(
        self,
        client_order_id: str,
        payload: dict[str, object],
        timestamp_ms: int,
    ) -> bool:
        if not client_order_id.strip():
            raise ValueError("client_order_id must not be empty")
        for field in ("requested_quantity", "reference_price"):
            if field in payload:
                to_decimal(payload[field], name=field, allow_zero=False)
        for field in ("limit_price", "stop_price"):
            if payload.get(field) is not None:
                to_decimal(payload[field], name=field, allow_zero=False)
        _required_int(timestamp_ms, "timestamp_ms")
        payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.connection.execute(
                """
                INSERT OR IGNORE INTO execution_orders
                    (client_order_id, payload_json, state, created_at_ms, updated_at_ms)
                VALUES (?, ?, ?, ?, ?)
                """,
                (client_order_id, payload_json, ExecutionState.PENDING.value, timestamp_ms, timestamp_ms),
            )
            row = self.connection.execute(
                "SELECT payload_json FROM execution_orders WHERE client_order_id = ?",
                (client_order_id,),
            ).fetchone()
            if row is None:
                raise RuntimeError("Execution order insert did not produce a row")
            if row["payload_json"] != payload_json:
                raise IdempotencyConflictError(
                    f"client_order_id {client_order_id!r} was already used for a different order"
                )
            created = self.connection.execute(
                "SELECT COUNT(*) FROM execution_events WHERE client_order_id = ?",
                (client_order_id,),
            ).fetchone()[0] == 0
            if created:
                self.connection.execute(
                    """
                    INSERT INTO execution_events
                        (client_order_id, from_state, to_state, timestamp_ms)
                    VALUES (?, NULL, ?, ?)
                    """,
                    (client_order_id, ExecutionState.PENDING.value, timestamp_ms),
                )
        if created:
            self._audit_transition(
                client_order_id,
                None,
                ExecutionState.PENDING,
                timestamp_ms,
            )
        return created

    def transition(
        self,
        client_order_id: str,
        next_state: ExecutionState,
        timestamp_ms: int,
        *,
        fill: dict[str, object] | None = None,
    ) -> bool:
        _required_int(timestamp_ms, "timestamp_ms")
        if fill is not None:
            for field in ("quantity", "price", "gross_notional"):
                if field in fill:
                    to_decimal(fill[field], name=f"fill {field}", allow_zero=False)
            for field in ("fee", "slippage", "spread_cost"):
                if field in fill:
                    to_decimal(fill[field], name=f"fill {field}")
            if "timestamp_ms" in fill:
                _required_int(fill["timestamp_ms"], "fill timestamp_ms")
        fill_json = (
            json.dumps(fill, sort_keys=True, separators=(",", ":"))
            if fill is not None else None
        )
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            row = self.connection.execute(
                "SELECT state FROM execution_orders WHERE client_order_id = ?",
                (client_order_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown client_order_id: {client_order_id}")
            current_state = ExecutionState(row["state"])
            if fill is not None:
                transaction_id = str(fill.get("transaction_id", ""))
                if not transaction_id:
                    raise ValueError("A persisted fill requires a transaction_id")
                existing_fill = self.connection.execute(
                    "SELECT client_order_id, fill_json FROM execution_fills "
                    "WHERE transaction_id = ?",
                    (transaction_id,),
                ).fetchone()
                if existing_fill is not None:
                    if (
                        existing_fill["client_order_id"] != client_order_id
                        or existing_fill["fill_json"] != fill_json
                    ):
                        raise IdempotencyConflictError(
                            f"Fill transaction_id {transaction_id!r} was reused with different data"
                        )
                    return False
            if next_state not in VALID_EXECUTION_TRANSITIONS[current_state]:
                if next_state == current_state and fill is None:
                    return False
                raise InvalidExecutionTransitionError(
                    f"Invalid execution transition: {current_state.value} -> {next_state.value}"
                )
            if fill is not None:
                self.connection.execute(
                    """
                    INSERT INTO execution_fills
                        (transaction_id, client_order_id, timestamp_ms, fill_json)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        transaction_id,
                        client_order_id,
                        _required_int(fill["timestamp_ms"], "timestamp_ms"),
                        fill_json,
                    ),
                )
            self.connection.execute(
                """
                UPDATE execution_orders SET state = ?, updated_at_ms = ?
                WHERE client_order_id = ?
                """,
                (next_state.value, timestamp_ms, client_order_id),
            )
            self.connection.execute(
                """
                INSERT INTO execution_events
                    (client_order_id, from_state, to_state, timestamp_ms, fill_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    client_order_id,
                    current_state.value,
                    next_state.value,
                    timestamp_ms,
                    fill_json,
                ),
            )
        self._audit_transition(
            client_order_id,
            current_state,
            next_state,
            timestamp_ms,
            fill,
        )
        return True

    def _audit_transition(
        self,
        client_order_id: str,
        from_state: ExecutionState | None,
        to_state: ExecutionState,
        timestamp_ms: int,
        fill: dict[str, object] | None = None,
    ) -> None:
        if self.audit_callback is None:
            return
        details: dict[str, object] = {
            "client_order_id": client_order_id,
            "from_state": from_state.value if from_state is not None else None,
            "to_state": to_state.value,
        }
        if fill is not None:
            details["fill"] = fill
        self.audit_callback(AuditEvent.create(
            "execution_state_transition",
            correlation_id=client_order_id,
            timestamp_ms=timestamp_ms,
            details=details,
        ))

    def get_order(self, client_order_id: str) -> StoredExecutionOrder | None:
        row = self.connection.execute(
            "SELECT client_order_id, payload_json, state FROM execution_orders "
            "WHERE client_order_id = ?",
            (client_order_id,),
        ).fetchone()
        if row is None:
            return None
        return StoredExecutionOrder(
            client_order_id=row["client_order_id"],
            payload=json.loads(row["payload_json"]),
            state=ExecutionState(row["state"]),
            fills=self._fills_for(client_order_id),
        )

    def list_orders(self) -> tuple[StoredExecutionOrder, ...]:
        rows = self.connection.execute(
            "SELECT client_order_id, payload_json, state FROM execution_orders "
            "ORDER BY created_at_ms, client_order_id"
        ).fetchall()
        return tuple(
            StoredExecutionOrder(
                client_order_id=row["client_order_id"],
                payload=json.loads(row["payload_json"]),
                state=ExecutionState(row["state"]),
                fills=self._fills_for(row["client_order_id"]),
            )
            for row in rows
        )

    def _fills_for(self, client_order_id: str) -> tuple[dict[str, object], ...]:
        rows = self.connection.execute(
            "SELECT fill_json FROM execution_fills WHERE client_order_id = ? "
            "ORDER BY timestamp_ms, transaction_id",
            (client_order_id,),
        ).fetchall()
        return tuple(json.loads(row["fill_json"]) for row in rows)

    def reconcile_paper_portfolio(self, portfolio: PaperPortfolio) -> int:
        existing_ids = {
            str(record.get("transaction_id", ""))
            for record in portfolio.ledger.records()
        }
        recovered = 0
        for order in self.list_orders():
            for fill in order.fills:
                transaction_id = str(fill["transaction_id"])
                if transaction_id in existing_ids:
                    continue
                quantity = to_decimal(
                    str(fill["quantity"]),
                    name="persisted fill quantity",
                    allow_zero=False,
                )
                price = to_decimal(
                    str(fill["price"]),
                    name="persisted fill price",
                    allow_zero=False,
                )
                fee = to_decimal(str(fill["fee"]), name="persisted fee")
                slippage = to_decimal(
                    str(fill["slippage"]),
                    name="persisted slippage",
                )
                spread_cost = to_decimal(
                    str(fill["spread_cost"]),
                    name="persisted spread cost",
                )
                if fill["side"] == "BUY":
                    applied = portfolio.apply_buy_fill(
                        transaction_id,
                        _required_int(fill["timestamp_ms"], "timestamp_ms"),
                        str(fill["symbol"]),
                        quantity,
                        price,
                        fee,
                        slippage,
                        spread_cost,
                    )
                else:
                    applied = portfolio.apply_sell_fill(
                        transaction_id,
                        _required_int(fill["timestamp_ms"], "timestamp_ms"),
                        str(fill["symbol"]),
                        quantity,
                        price,
                        fee,
                        slippage,
                        spread_cost,
                    )
                if not applied:
                    raise RuntimeError(
                        f"Paper portfolio could not recover execution fill {transaction_id}"
                    )
                existing_ids.add(transaction_id)
                recovered += 1
        consistent, reason = portfolio.reconcile()
        if not consistent:
            raise RuntimeError(f"Paper execution startup reconciliation failed: {reason}")
        return recovered

    def integrity_check(self) -> str:
        rows = self.connection.execute("PRAGMA integrity_check").fetchall()
        result = tuple(str(row[0]) for row in rows)
        if result != ("ok",):
            raise sqlite3.DatabaseError(
                "Execution ledger integrity check failed: " + "; ".join(result)
            )
        foreign_key_errors = self.connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()
        if foreign_key_errors:
            raise sqlite3.DatabaseError(
                f"Execution ledger has {len(foreign_key_errors)} foreign-key violation(s)"
            )
        return "ok"

    def backup(self, destination: str | Path) -> Path:
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(target), timeout=30) as backup_connection:
            self.connection.backup(backup_connection)
        return target

    def close(self) -> None:
        self.connection.close()
