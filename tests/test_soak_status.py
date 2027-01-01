from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from saktrix.execution.ledger import ExecutionLedger, ExecutionState
from saktrix.intelligence.audit import AuditEvent
from saktrix.intelligence.persistence import IntelligenceStoreWriter
from scripts.soak_status import build_report, main, render_text

START_MS = 1_700_000_000_000
SOAK_ID = "soak-fixture-1"
SAMPLE_RUNTIME_SECONDS = 60


def _audit_event(
    event_type: str,
    timestamp_ms: int,
    *,
    details: dict[str, object] | None = None,
) -> AuditEvent:
    return AuditEvent.create(
        event_type,
        correlation_id=SOAK_ID,
        timestamp_ms=timestamp_ms,
        details=details,
    )


def _create_order_ledger(path: Path) -> None:
    ledger = ExecutionLedger(path)
    try:
        assert ledger.create_order(
            "filled-order",
            {"symbol": "BTCUSDT", "side": "BUY"},
            START_MS,
        )
        assert ledger.transition(
            "filled-order",
            ExecutionState.SUBMITTED,
            START_MS + 1,
        )
        assert ledger.transition(
            "filled-order",
            ExecutionState.FILLED,
            START_MS + 2,
            fill={
                "transaction_id": "fill-1",
                "timestamp_ms": START_MS + 2,
                "symbol": "BTCUSDT",
                "side": "BUY",
                "quantity": "0.1",
                "price": "100",
                "fee": "0.01",
                "slippage": "0",
                "spread_cost": "0",
            },
        )
        assert ledger.create_order(
            "rejected-order",
            {"symbol": "ETHUSDT", "side": "BUY"},
            START_MS + 3,
        )
        assert ledger.transition(
            "rejected-order",
            ExecutionState.REJECTED,
            START_MS + 4,
        )
        assert ledger.create_order(
            "pending-order",
            {"symbol": "BTCUSDT", "side": "SELL"},
            START_MS + 5,
        )
    finally:
        ledger.close()


def _create_soak_sources(tmp_path: Path, *, extra_events: tuple[AuditEvent, ...] = ()):
    execution_db = tmp_path / "execution.db"
    audit_db = tmp_path / "intelligence.db"
    market_db = tmp_path / "market.db"
    _create_order_ledger(execution_db)

    stop_ms = START_MS + SAMPLE_RUNTIME_SECONDS * 1000
    events = [
        _audit_event(
            "paper_soak_started",
            START_MS,
            details={
                "exception_telemetry_enabled": True,
                "live_gate_telemetry_enabled": True,
                "live_trading_enabled": False,
            },
        ),
        _audit_event("market_signal_emitted", START_MS + 10),
        _audit_event("trade_brief_snapshot", START_MS + 20),
        _audit_event("risk_veto", START_MS + 30),
        _audit_event(
            "monitor_contradiction",
            START_MS + 40,
            details={"hard_veto": True},
        ),
        _audit_event("monitor_stale_feed", START_MS + 50),
        _audit_event("monitor_position_stop", START_MS + 60),
        _audit_event("monitor_position_target", START_MS + 70),
        _audit_event("monitor_position_trailing_stop", START_MS + 80),
        _audit_event("monitor_position_time_stop", START_MS + 90),
        _audit_event("monitor_maximum_drawdown", START_MS + 100),
        _audit_event("execution_duplicate_order", START_MS + 110),
        _audit_event("paper_soak_stopped", stop_ms),
        *extra_events,
    ]
    writer = IntelligenceStoreWriter(audit_db)
    try:
        for event in events:
            assert writer.append_audit(event).result(timeout=5)
    finally:
        writer.close()

    with sqlite3.connect(market_db) as connection:
        connection.execute(
            """
            CREATE TABLE market_feed_health (
                event_id TEXT PRIMARY KEY,
                timestamp_ms INTEGER,
                state TEXT,
                session_id TEXT,
                event_type TEXT,
                reason TEXT
            )
            """
        )
        connection.executemany(
            """
            INSERT INTO market_feed_health(
                event_id, timestamp_ms, state, session_id
            ) VALUES (?, ?, ?, ?)
            """,
            (
                ("health-1", START_MS, "connected", SOAK_ID),
                ("health-2", START_MS + 30_000, "disconnected", SOAK_ID),
                ("health-3", START_MS + 40_000, "connected", SOAK_ID),
                ("health-4", stop_ms, "stopped", SOAK_ID),
                ("health-other", START_MS + 20_000, "disconnected", "other-session"),
            ),
        )
    return execution_db, audit_db, market_db, stop_ms


def test_soak_report_computes_metrics_and_criteria_read_only(tmp_path):
    execution_db, audit_db, market_db, stop_ms = _create_soak_sources(tmp_path)
    report = build_report(
        execution_db=execution_db,
        audit_db=audit_db,
        market_db=market_db,
        now_ms=stop_ms + 1,
    )

    assert report.total_runtime_seconds == SAMPLE_RUNTIME_SECONDS
    assert report.completed_runtime_seconds == SAMPLE_RUNTIME_SECONDS
    expected_uptime = (
        (SAMPLE_RUNTIME_SECONDS * 1000 - 10_000)
        / (SAMPLE_RUNTIME_SECONDS * 1000)
        * 100
    )
    assert report.feed_uptime_percent == expected_uptime
    assert report.stale_feed_pause_count == 1
    assert report.stale_feed_transition_count == 0
    assert report.reconnect_count == 1
    assert report.signals_generated == 1
    assert report.trade_briefs_emitted == 1
    assert report.risk_vetoes == 1
    assert report.contradiction_vetoes == 1
    assert (report.paper_orders_created, report.paper_orders_filled) == (3, 1)
    assert report.paper_orders_rejected == 1
    assert report.duplicate_order_attempts == 1
    assert report.duplicate_order_ids == 0
    assert report.ledger_mismatch_count == 0
    assert report.ledger_integrity == "PASS"
    assert report.monitor_alert_counts == {
        "stop": 1,
        "target": 1,
        "trailing": 1,
        "time_stop": 1,
        "drawdown": 1,
        "contradiction": 1,
    }
    assert "14_day_completed_runtime" not in report.criteria
    assert report.passed
    rendered = render_text(report)
    assert "Overall observed checks: PASS" in rendered
    assert "runtime duration, strategy performance, and profitability are not evaluated" in rendered

    with sqlite3.connect(
        f"{execution_db.resolve().as_uri()}?mode=ro",
        uri=True,
    ) as connection, pytest.raises(sqlite3.OperationalError):
        connection.execute("UPDATE execution_orders SET state='FAILED'")


def test_stale_health_transition_is_distinct_from_monitor_pause_event(tmp_path):
    execution_db, audit_db, market_db, stop_ms = _create_soak_sources(tmp_path)
    with sqlite3.connect(market_db) as connection:
        connection.execute(
            """
            INSERT INTO market_feed_health(
                event_id, timestamp_ms, state, session_id
            ) VALUES (?, ?, ?, ?)
            """,
            ("health-stale", START_MS + 45_000, "stale", SOAK_ID),
        )

    report = build_report(
        execution_db=execution_db,
        audit_db=audit_db,
        market_db=market_db,
        now_ms=stop_ms + 1,
    )
    assert report.stale_feed_pause_count == 1
    assert report.stale_feed_transition_count == 1


def test_soak_report_fails_closed_when_sources_or_telemetry_are_missing(tmp_path, capsys):
    missing = tmp_path / "missing.db"
    report = build_report(
        execution_db=missing,
        audit_db=missing,
        market_db=missing,
        now_ms=START_MS,
    )
    assert report.total_runtime_seconds is None
    assert report.feed_uptime_percent is None
    assert report.reconnect_count is None
    assert report.ledger_integrity == "UNAVAILABLE"
    assert not report.passed
    assert all(item.status == "FAIL" for item in report.criteria.values())

    exit_code = main([
        "--execution-db", str(missing),
        "--audit-db", str(missing),
        "--market-db", str(missing),
        "--json",
    ])
    output = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert output["passed"] is False
    assert output["feed_uptime_percent"] is None


def test_soak_report_fails_zero_exception_and_bypass_criteria(tmp_path):
    exception_event = _audit_event("unhandled_exception", START_MS + 120)
    bypass_event = _audit_event("live_gate_bypass", START_MS + 130)
    execution_db, audit_db, market_db, stop_ms = _create_soak_sources(
        tmp_path,
        extra_events=(exception_event, bypass_event),
    )
    report = build_report(
        execution_db=execution_db,
        audit_db=audit_db,
        market_db=market_db,
        now_ms=stop_ms + 1,
    )
    assert report.unhandled_exception_count == 1
    assert report.live_gate_bypass_count == 1
    assert report.criteria["zero_unhandled_exceptions"].status == "FAIL"
    assert report.criteria["zero_live_gate_bypasses"].status == "FAIL"


def test_soak_report_detects_ledger_state_mismatch(tmp_path):
    execution_db = tmp_path / "execution.db"
    _create_order_ledger(execution_db)
    with sqlite3.connect(execution_db) as connection:
        connection.execute(
            "UPDATE execution_orders SET state='FAILED' WHERE client_order_id='filled-order'"
        )
    report = build_report(
        execution_db=execution_db,
        audit_db=tmp_path / "missing-audit.db",
        market_db=tmp_path / "missing-market.db",
        now_ms=START_MS,
    )
    assert report.ledger_mismatch_count == 1
    assert report.ledger_integrity == "FAIL"
    assert report.criteria["zero_ledger_mismatches"].status == "FAIL"
