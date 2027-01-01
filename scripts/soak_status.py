from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from saktrix.user_data import user_data_root

USER_DATA_ROOT = user_data_root()
DEFAULT_EXECUTION_DB = USER_DATA_ROOT / "data" / "execution.db"
DEFAULT_AUDIT_DB = USER_DATA_ROOT / "data" / "saktrix-intelligence.db"
DEFAULT_MARKET_DB = USER_DATA_ROOT / "data" / "saktrix-market.db"

MONITOR_ALERT_TYPES = {
    "stop": "monitor_position_stop",
    "target": "monitor_position_target",
    "trailing": "monitor_position_trailing_stop",
    "time_stop": "monitor_position_time_stop",
    "drawdown": "monitor_maximum_drawdown",
    "contradiction": "monitor_contradiction",
}


@dataclass(frozen=True)
class AuditRecord:
    event_type: str
    correlation_id: str
    timestamp_ms: int
    details: dict[str, Any]


@dataclass(frozen=True)
class SoakWindow:
    started_at_ms: int
    ended_at_ms: int
    correlation_id: str
    completed: bool


@dataclass(frozen=True)
class Criterion:
    status: str
    detail: str


@dataclass(frozen=True)
class ExecutionSummary:
    created: int | None
    filled: int | None
    rejected: int | None
    duplicate_ids: int | None
    mismatches: int | None
    integrity: str


@dataclass(frozen=True)
class SoakReport:
    audit_scope: str
    total_runtime_seconds: float | None
    completed_runtime_seconds: float | None
    feed_uptime_percent: float | None
    stale_feed_pause_count: int | None
    stale_feed_transition_count: int | None
    reconnect_count: int | None
    signals_generated: int | None
    trade_briefs_emitted: int | None
    risk_vetoes: int | None
    contradiction_vetoes: int | None
    paper_orders_created: int | None
    paper_orders_filled: int | None
    paper_orders_rejected: int | None
    duplicate_order_attempts: int | None
    duplicate_order_ids: int | None
    ledger_mismatch_count: int | None
    ledger_integrity: str
    unhandled_exception_count: int | None
    live_gate_bypass_count: int | None
    monitor_alert_counts: dict[str, int | None]
    criteria: dict[str, Criterion]
    source_status: dict[str, str]

    @property
    def passed(self) -> bool:
        return bool(self.criteria) and all(
            criterion.status == "PASS" for criterion in self.criteria.values()
        )

    def to_record(self) -> dict[str, object]:
        record = asdict(self)
        record["passed"] = self.passed
        return record


def _connect_readonly(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    return row is not None


def _table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {
        str(row["name"])
        for row in connection.execute(f'PRAGMA table_info("{table}")')
    }


def _read_audit(path: Path) -> tuple[list[AuditRecord] | None, str]:
    connection = _connect_readonly(path)
    if connection is None:
        return None, f"missing database: {path}"
    try:
        if not _table_exists(connection, "audit_events"):
            return None, "audit_events table is unavailable"
        required = {"event_type", "correlation_id", "timestamp_ms", "details_json"}
        missing = required - _table_columns(connection, "audit_events")
        if missing:
            return None, f"audit_events schema missing columns: {', '.join(sorted(missing))}"
        records: list[AuditRecord] = []
        for row in connection.execute(
            """
            SELECT event_type, correlation_id, timestamp_ms, details_json
            FROM audit_events ORDER BY timestamp_ms, event_id
            """
        ):
            details = json.loads(row["details_json"])
            if not isinstance(details, dict):
                raise TypeError("Audit event details_json must contain a JSON object")
            timestamp_ms = row["timestamp_ms"]
            if not isinstance(timestamp_ms, int) or isinstance(timestamp_ms, bool):
                raise TypeError("Audit timestamp_ms must be an integer")
            records.append(AuditRecord(
                event_type=str(row["event_type"]),
                correlation_id=str(row["correlation_id"]),
                timestamp_ms=timestamp_ms,
                details=details,
            ))
        return records, "available"
    finally:
        connection.close()


def _read_market_health(
    path: Path,
) -> tuple[list[tuple[int, str, str]] | None, str]:
    connection = _connect_readonly(path)
    if connection is None:
        return None, f"missing database: {path}"
    try:
        if not _table_exists(connection, "market_feed_health"):
            return None, "market_feed_health table is unavailable"
        required = {"timestamp_ms", "state", "session_id"}
        missing = required - _table_columns(connection, "market_feed_health")
        if missing:
            return None, (
                "market_feed_health schema missing columns: "
                + ", ".join(sorted(missing))
            )
        events: list[tuple[int, str, str]] = []
        for row in connection.execute(
            "SELECT timestamp_ms, state, session_id FROM market_feed_health "
            "ORDER BY timestamp_ms, rowid"
        ):
            timestamp_ms = row["timestamp_ms"]
            state = str(row["state"]).casefold()
            session_id = row["session_id"]
            if (
                not isinstance(timestamp_ms, int)
                or isinstance(timestamp_ms, bool)
                or state not in {"connected", "stale", "disconnected", "stopped"}
                or not isinstance(session_id, str)
                or not session_id
            ):
                return None, "market_feed_health contains an invalid record"
            events.append((timestamp_ms, state, session_id))
        return events, "available"
    finally:
        connection.close()


def _stale_transition_count(
    events: list[tuple[int, str, str]] | None,
    windows: list[SoakWindow],
) -> int | None:
    if events is None:
        return None
    selected_windows = windows or [
        SoakWindow(0, 0, session_id, False)
        for session_id in sorted({session for _, _, session in events})
    ]
    transitions = 0
    for window in selected_windows:
        previous_state: str | None = None
        for timestamp_ms, state, session_id in events:
            if session_id != window.correlation_id:
                continue
            if windows and timestamp_ms < window.started_at_ms:
                previous_state = state
                continue
            if windows and timestamp_ms > window.ended_at_ms:
                break
            if state == "stale" and previous_state != "stale":
                transitions += 1
            previous_state = state
    return transitions


def _read_execution(path: Path) -> tuple[ExecutionSummary, str]:
    unavailable = ExecutionSummary(
        created=None,
        filled=None,
        rejected=None,
        duplicate_ids=None,
        mismatches=None,
        integrity="UNAVAILABLE",
    )
    connection = _connect_readonly(path)
    if connection is None:
        return unavailable, f"missing database: {path}"
    try:
        required_tables = {"execution_orders", "execution_events", "execution_fills"}
        missing_tables = {
            table for table in required_tables if not _table_exists(connection, table)
        }
        if missing_tables:
            return unavailable, (
                "execution schema missing tables: " + ", ".join(sorted(missing_tables))
            )

        order_columns = _table_columns(connection, "execution_orders")
        event_columns = _table_columns(connection, "execution_events")
        required_columns = {
            "execution_orders": {"client_order_id", "state"},
            "execution_events": {"client_order_id", "to_state", "event_id"},
        }
        if (
            not required_columns["execution_orders"] <= order_columns
            or not required_columns["execution_events"] <= event_columns
        ):
            return unavailable, "execution schema is incompatible"

        created, filled, rejected = connection.execute(
            """
            SELECT COUNT(*),
                   SUM(CASE WHEN state='FILLED' THEN 1 ELSE 0 END),
                   SUM(CASE WHEN state='REJECTED' THEN 1 ELSE 0 END)
            FROM execution_orders
            """
        ).fetchone()
        duplicate_ids = connection.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT client_order_id FROM execution_orders
                GROUP BY client_order_id HAVING COUNT(*) > 1
            )
            """
        ).fetchone()[0]
        mismatches = 0
        for row in connection.execute(
            """
            SELECT o.client_order_id, o.state,
                   (SELECT e.to_state FROM execution_events e
                    WHERE e.client_order_id=o.client_order_id
                    ORDER BY e.event_id DESC LIMIT 1) AS latest_state
            FROM execution_orders o
            """
        ):
            if row["latest_state"] is None or row["state"] != row["latest_state"]:
                mismatches += 1
        foreign_key_errors = len(connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall())
        integrity_rows = [
            str(row[0]) for row in connection.execute("PRAGMA integrity_check")
        ]
        integrity_ok = integrity_rows == ["ok"]
        ledger_mismatches = mismatches + foreign_key_errors
        integrity = (
            "PASS"
            if integrity_ok and ledger_mismatches == 0 and duplicate_ids == 0
            else "FAIL"
        )
        return ExecutionSummary(
            created=int(created or 0),
            filled=int(filled or 0),
            rejected=int(rejected or 0),
            duplicate_ids=int(duplicate_ids),
            mismatches=ledger_mismatches,
            integrity=integrity,
        ), "available"
    finally:
        connection.close()


def _session_windows(
    events: list[AuditRecord] | None,
    now_ms: int,
) -> tuple[list[SoakWindow], bool]:
    if events is None:
        return [], False
    starts: dict[str, int] = {}
    windows: list[SoakWindow] = []
    for event in events:
        if event.event_type == "paper_soak_started":
            starts[event.correlation_id] = event.timestamp_ms
        elif event.event_type == "paper_soak_stopped":
            start = starts.pop(event.correlation_id, None)
            if start is not None and event.timestamp_ms >= start:
                windows.append(SoakWindow(
                    start,
                    event.timestamp_ms,
                    event.correlation_id,
                    True,
                ))
    for correlation_id, start in starts.items():
        if now_ms >= start:
            windows.append(SoakWindow(start, now_ms, correlation_id, False))
    return sorted(windows, key=lambda item: item.started_at_ms), True


def _active_records(
    events: list[AuditRecord],
    windows: list[SoakWindow],
) -> list[AuditRecord]:
    if not windows:
        return events
    return [
        event for event in events
        if any(window.started_at_ms <= event.timestamp_ms <= window.ended_at_ms
               for window in windows)
    ]


def _feed_metrics(
    events: list[tuple[int, str, str]] | None,
    windows: list[SoakWindow],
) -> tuple[float | None, int | None]:
    if events is None or not windows:
        return None, None
    uptime_ms = 0
    total_ms = 0
    reconnects = 0
    for window in windows:
        relevant = [
            (timestamp, state)
            for timestamp, state, session_id in events
            if session_id == window.correlation_id
            and timestamp <= window.ended_at_ms
        ]
        before_or_at_start = [
            item for item in relevant if item[0] <= window.started_at_ms
        ]
        after_start = [
            item for item in relevant if window.started_at_ms < item[0] <= window.ended_at_ms
        ]
        if not before_or_at_start and (
            not after_start or after_start[0][0] != window.started_at_ms
        ):
            return None, None
        state = (
            before_or_at_start[-1][1]
            if before_or_at_start
            else after_start.pop(0)[1]
        )
        current_ms = window.started_at_ms
        previous_state = state
        connected_seen = state == "connected"
        for timestamp, next_state in after_start:
            if timestamp < current_ms:
                continue
            duration = timestamp - current_ms
            total_ms += duration
            if state == "connected":
                uptime_ms += duration
            if next_state == "connected" and previous_state != "connected":
                if connected_seen:
                    reconnects += 1
                connected_seen = True
            current_ms = timestamp
            state = next_state
            previous_state = next_state
        duration = window.ended_at_ms - current_ms
        total_ms += duration
        if state == "connected":
            uptime_ms += duration
    if total_ms <= 0:
        return None, reconnects
    return uptime_ms / total_ms * 100, reconnects


def build_report(
    *,
    execution_db: Path = DEFAULT_EXECUTION_DB,
    audit_db: Path = DEFAULT_AUDIT_DB,
    market_db: Path = DEFAULT_MARKET_DB,
    now_ms: int | None = None,
) -> SoakReport:
    now = now_ms if now_ms is not None else time.time_ns() // 1_000_000
    audit_events, audit_status = _read_audit(audit_db)
    market_events, market_status = _read_market_health(market_db)
    execution, execution_status = _read_execution(execution_db)
    windows, _audit_available = _session_windows(audit_events, now)
    completed_runtime = sum(
        window.ended_at_ms - window.started_at_ms
        for window in windows if window.completed
    ) / 1000 if windows else None
    total_runtime = sum(
        window.ended_at_ms - window.started_at_ms for window in windows
    ) / 1000 if windows else None
    scoped_events = (
        _active_records(audit_events, windows)
        if audit_events is not None
        else None
    )
    counts = Counter(event.event_type for event in scoped_events or ())

    feed_uptime, reconnect_count = _feed_metrics(market_events, windows)
    stale_transition_count = _stale_transition_count(market_events, windows)
    if scoped_events is None:
        stale_count = signals = briefs = risk_vetoes = contradiction_vetoes = None
        alert_counts: dict[str, int | None] = {
            name: None for name in MONITOR_ALERT_TYPES
        }
        duplicate_attempts = exception_count = bypass_count = None
    else:
        stale_count = counts["monitor_stale_feed"]
        signals = counts["market_signal_emitted"]
        briefs = counts["trade_brief_snapshot"]
        risk_vetoes = counts["risk_veto"]
        contradiction_vetoes = sum(
            event.event_type == "monitor_contradiction"
            and event.details.get("hard_veto") is True
            for event in scoped_events
        )
        alert_counts = {
            name: counts[event_type]
            for name, event_type in MONITOR_ALERT_TYPES.items()
        }
        duplicate_attempts = counts["execution_duplicate_order"]
        exception_count = counts["unhandled_exception"]
        bypass_count = counts["live_gate_bypass"]

    soak_correlations = {window.correlation_id for window in windows}
    session_starts = [
        event for event in audit_events or ()
        if event.event_type == "paper_soak_started"
        and event.correlation_id in soak_correlations
    ]
    exception_coverage = bool(session_starts) and all(
        event.details.get("exception_telemetry_enabled") is True
        for event in session_starts
    )
    live_gate_coverage = bool(session_starts) and all(
        event.details.get("live_gate_telemetry_enabled") is True
        and event.details.get("live_trading_enabled") is False
        for event in session_starts
    )

    mismatch_count = execution.mismatches
    ledger_integrity = execution.integrity
    criteria = {
        "zero_ledger_mismatches": Criterion(
            "PASS"
            if ledger_integrity == "PASS" and mismatch_count == 0
            else "FAIL",
            "Execution database integrity, foreign keys, order state, and uniqueness checks passed."
            if ledger_integrity == "PASS" and mismatch_count == 0
            else f"Ledger integrity is {ledger_integrity}; mismatches={mismatch_count}.",
        ),
        "zero_unhandled_exceptions": Criterion(
            "PASS"
            if exception_coverage and exception_count == 0
            else "FAIL",
            "Exception telemetry is declared for the soak and no exception events were recorded."
            if exception_coverage and exception_count == 0
            else "Exception count is not verifiable as zero: missing coverage marker or exception telemetry.",
        ),
        "zero_live_gate_bypasses": Criterion(
            "PASS"
            if live_gate_coverage and bypass_count == 0
            else "FAIL",
            "Live-gate telemetry is declared, live trading was locked, and no bypass events were recorded."
            if live_gate_coverage and bypass_count == 0
            else "Live-gate bypass count is not verifiable as zero: missing locked-state coverage marker or telemetry.",
        ),
    }
    return SoakReport(
        audit_scope=(
            "recorded soak windows"
            if windows
            else "all available audit records (no soak boundaries recorded)"
        ),
        total_runtime_seconds=total_runtime,
        completed_runtime_seconds=completed_runtime,
        feed_uptime_percent=feed_uptime,
        stale_feed_pause_count=stale_count,
        stale_feed_transition_count=stale_transition_count,
        reconnect_count=reconnect_count,
        signals_generated=signals,
        trade_briefs_emitted=briefs,
        risk_vetoes=risk_vetoes,
        contradiction_vetoes=contradiction_vetoes,
        paper_orders_created=execution.created,
        paper_orders_filled=execution.filled,
        paper_orders_rejected=execution.rejected,
        duplicate_order_attempts=duplicate_attempts,
        duplicate_order_ids=execution.duplicate_ids,
        ledger_mismatch_count=mismatch_count,
        ledger_integrity=ledger_integrity,
        unhandled_exception_count=exception_count,
        live_gate_bypass_count=bypass_count,
        monitor_alert_counts=alert_counts,
        criteria=criteria,
        source_status={
            "execution_ledger": execution_status,
            "audit_log": audit_status,
            "market_feed_health": market_status,
        },
    )


def _display(value: object) -> str:
    if value is None:
        return "UNAVAILABLE"
    return str(value)


def render_text(report: SoakReport) -> str:
    uptime = (
        "UNAVAILABLE"
        if report.feed_uptime_percent is None
        else f"{report.feed_uptime_percent:.2f}%"
    )
    lines = [
        "SAKTRIX read-only paper-session telemetry diagnostic",
        f"Audit scope: {report.audit_scope}",
        f"Total runtime (seconds): {_display(report.total_runtime_seconds)}",
        f"Completed runtime (seconds): {_display(report.completed_runtime_seconds)}",
        f"Feed uptime: {uptime}",
        f"Stale-feed pause audit events: {_display(report.stale_feed_pause_count)}",
        (
            "Market-health STALE transitions: "
            f"{_display(report.stale_feed_transition_count)}"
        ),
        f"Reconnects: {_display(report.reconnect_count)}",
        f"Signals generated: {_display(report.signals_generated)}",
        f"TradeBriefs emitted: {_display(report.trade_briefs_emitted)}",
        f"Risk vetoes: {_display(report.risk_vetoes)}",
        f"Contradiction vetoes: {_display(report.contradiction_vetoes)}",
        (
            f"Paper orders created/filled/rejected: "
            f"{_display(report.paper_orders_created)}/"
            f"{_display(report.paper_orders_filled)}/"
            f"{_display(report.paper_orders_rejected)}"
        ),
        f"Duplicate order attempts (recorded): {_display(report.duplicate_order_attempts)}",
        f"Duplicate order IDs in ledger: {_display(report.duplicate_order_ids)}",
        (
            f"Ledger integrity: {report.ledger_integrity}; "
            f"mismatches: {_display(report.ledger_mismatch_count)}"
        ),
        f"Unhandled exceptions (recorded): {_display(report.unhandled_exception_count)}",
        f"Live-gate bypasses (recorded): {_display(report.live_gate_bypass_count)}",
        "Monitor alerts: " + ", ".join(
            f"{name}={_display(value)}"
            for name, value in report.monitor_alert_counts.items()
        ),
        "Exit criteria:",
        (
            "Note: runtime duration, strategy performance, and profitability "
            "are not evaluated."
        ),
    ]
    lines.extend(
        f"  {name}: {criterion.status} - {criterion.detail}"
        for name, criterion in report.criteria.items()
    )
    lines.append("Sources:")
    lines.extend(
        f"  {name}: {status}"
        for name, status in report.source_status.items()
    )
    lines.append(f"Overall observed checks: {'PASS' if report.passed else 'FAIL'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only paper-session telemetry diagnostic; fails closed on "
            "missing integrity or safety-coverage evidence."
        )
    )
    parser.add_argument("--execution-db", type=Path, default=DEFAULT_EXECUTION_DB)
    parser.add_argument("--audit-db", type=Path, default=DEFAULT_AUDIT_DB)
    parser.add_argument("--market-db", type=Path, default=DEFAULT_MARKET_DB)
    parser.add_argument("--json", action="store_true", help="Print JSON instead of text.")
    args = parser.parse_args(argv)
    report = build_report(
        execution_db=args.execution_db,
        audit_db=args.audit_db,
        market_db=args.market_db,
    )
    if args.json:
        print(json.dumps(report.to_record(), indent=2, sort_keys=True))
    else:
        print(render_text(report))
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
