from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from threading import get_ident

import pytest

from saktrix.execution.config import (
    BINANCE_SPOT_TESTNET_BASE_URL,
    BinanceSpotTestnetConfig,
    ExecutionConfig,
)
from saktrix.execution.ledger import ExecutionLedger, ExecutionState
from saktrix.execution.worker import ExecutionLedgerWriter
from saktrix.intelligence.audit import AuditEvent
from saktrix.intelligence.decision import AssetConflict, ConflictCode
from saktrix.intelligence.persistence import IntelligenceStoreWriter
from saktrix.monitor import (
    AlertSeverity,
    MonitorAlertCode,
    MonitoredPosition,
    MonitorPolicy,
    MonitorState,
    TradeMonitor,
)
from saktrix.operator_view import OperatorViewState
from saktrix.paper.portfolio import PaperPortfolio
from saktrix.readiness import (
    CheckStatus,
    validate_binance_spot_testnet_readiness,
    validate_readiness,
)

FIXED_MS = 1_798_636_800_000


def build_monitor(policy: MonitorPolicy | None = None):
    alerts = []
    states = []
    audits = []
    monitor = TradeMonitor(
        policy
        or MonitorPolicy(
            stale_feed_seconds=5,
            maximum_daily_drawdown_pct=Decimal("0.025"),
            maximum_daily_loss=Decimal(10),
        ),
        on_alert=alerts.append,
        on_state=states.append,
        audit=audits.append,
        monotonic=lambda: 100.0,
        wall_time_ms=lambda: FIXED_MS,
    )
    return monitor, alerts, states, audits


def test_monitor_alerts_on_position_stop_and_target_without_executing_exits():
    monitor, alerts, _states, audits = build_monitor()
    monitor.update_positions((
        MonitoredPosition(
            "BTCUSDT",
            Decimal("0.1"),
            Decimal(100),
            stop=Decimal(90),
            target=Decimal(110),
            correlation_id="position-btc",
        ),
    ))
    monitor.update_market(
        "BTCUSDT",
        Decimal(100),
        low=Decimal(89),
        high=Decimal(111),
        received_monotonic=100,
    )
    monitor.evaluate_once(now_monotonic=100, timestamp_ms=FIXED_MS)
    assert alerts[0].code == MonitorAlertCode.POSITION_STOP
    assert alerts[0].severity == AlertSeverity.WARNING
    assert alerts[0].details["exit_action"] == "alert_only"
    assert [event.event_type for event in audits] == ["monitor_position_stop"]


def test_monitor_alerts_on_target_when_stop_is_not_touched():
    monitor, alerts, _states, _audits = build_monitor()
    monitor.update_positions((
        MonitoredPosition(
            "BTCUSDT",
            Decimal("0.1"),
            Decimal(100),
            stop=Decimal(90),
            target=Decimal(110),
        ),
    ))
    monitor.update_market(
        "BTCUSDT",
        Decimal(111),
        low=Decimal(109),
        high=Decimal(112),
        received_monotonic=100,
    )
    monitor.evaluate_once(now_monotonic=100, timestamp_ms=FIXED_MS)
    assert alerts[0].code == MonitorAlertCode.POSITION_TARGET


def test_trailing_stop_and_maximum_hold_are_opt_in_alert_rules(monkeypatch):
    position = MonitoredPosition(
        "BTCUSDT",
        Decimal("0.1"),
        Decimal(100),
        trailing_stop=Decimal(95),
        opened_at_ms=FIXED_MS - 60_000,
    )
    disabled, disabled_alerts, _states, _audits = build_monitor()
    disabled.update_positions((position,))
    disabled.update_market(
        "BTCUSDT",
        Decimal(94),
        low=Decimal(93),
        high=Decimal(96),
        received_monotonic=100,
    )
    disabled.evaluate_once(now_monotonic=100, timestamp_ms=FIXED_MS)
    assert not any(
        alert.code in {
            MonitorAlertCode.POSITION_TRAILING_STOP,
            MonitorAlertCode.POSITION_TIME_STOP,
        }
        for alert in disabled_alerts
    )

    enabled, enabled_alerts, _states, audits = build_monitor(
        MonitorPolicy(
            trailing_stop_policy="position_level",
            time_stop_policy="position_level",
            maximum_hold_seconds=60,
        )
    )
    enabled.update_positions((position,))
    enabled.update_market(
        "BTCUSDT",
        Decimal(94),
        low=Decimal(93),
        high=Decimal(96),
        received_monotonic=100,
    )
    enabled.evaluate_once(now_monotonic=100, timestamp_ms=FIXED_MS)
    codes = {alert.code for alert in enabled_alerts}
    assert MonitorAlertCode.POSITION_TRAILING_STOP in codes
    assert MonitorAlertCode.POSITION_TIME_STOP not in codes
    assert audits[-1].event_type == "monitor_position_trailing_stop"

    time_stop, time_alerts, _states, _audits = build_monitor(
        MonitorPolicy(
            trailing_stop_policy="disabled",
            time_stop_policy="position_level",
            maximum_hold_seconds=60,
        )
    )
    time_stop.update_positions((position,))
    time_stop.update_market(
        "BTCUSDT",
        Decimal(100),
        received_monotonic=100,
    )
    time_stop.evaluate_once(now_monotonic=100, timestamp_ms=FIXED_MS)
    assert any(alert.code == MonitorAlertCode.POSITION_TIME_STOP for alert in time_alerts)

    monkeypatch.setenv("PAPER_TRAILING_STOP_ENABLED", "true")
    monkeypatch.setenv("PAPER_MAX_HOLD_SECONDS", "120")
    configured = MonitorPolicy.from_env()
    assert configured.trailing_stop_policy == "position_level"
    assert configured.maximum_hold_seconds == 120
    monkeypatch.setenv("PAPER_TRAILING_STOP_ENABLED", "enabled")
    with pytest.raises(ValueError, match="must be true or false"):
        MonitorPolicy.from_env()
    monkeypatch.setenv("PAPER_TRAILING_STOP_ENABLED", "false")
    monkeypatch.setenv("PAPER_MAX_HOLD_SECONDS", "0")
    with pytest.raises(ValueError, match="positive integer"):
        MonitorPolicy.from_env()


def test_stale_feed_drawdown_and_daily_loss_latch_paper_pause():
    monitor, alerts, states, _audits = build_monitor()
    monitor.update_account(
        equity=Decimal(97),
        peak_equity=Decimal(100),
        daily_loss=Decimal(10),
    )
    state = monitor.evaluate_once(now_monotonic=100, timestamp_ms=FIXED_MS)
    assert state.paused
    assert state.circuit_breaker_state == "TRIPPED"
    assert {
        MonitorAlertCode.STALE_FEED,
        MonitorAlertCode.MAX_DRAWDOWN,
        MonitorAlertCode.DAILY_LOSS,
    }.issubset({alert.code for alert in alerts})
    assert states[-1] == state
    assert not monitor.manual_override(
        paused=False,
        operator_id="operator",
        reason="Attempt resume while blockers remain",
    )
    monitor.stop()


def test_monitor_pauses_on_new_hard_contradiction_and_audits_operator_action():
    monitor, alerts, _states, audits = build_monitor()
    monitor.update_market(
        "BTCUSDT",
        Decimal(100),
        received_monotonic=100,
    )
    conflict = AssetConflict(
        asset="BTC",
        codes=(
            ConflictCode.OPPOSING_DIRECTIONAL_BIAS,
            ConflictCode.STALE_FRESH_DIRECTIONAL_CONFLICT,
        ),
        evidence_ids=("claim-a", "claim-b"),
        conviction_penalty=Decimal(1),
        hard_veto=True,
        bullish_strength=Decimal("0.5"),
        bearish_strength=Decimal("0.5"),
    )
    assert monitor.notify_contradiction(conflict, correlation_id="corr-1")
    assert not monitor.notify_contradiction(conflict, correlation_id="corr-1")
    state = monitor.evaluate_once(now_monotonic=100, timestamp_ms=FIXED_MS)
    assert state.paused
    assert any(alert.code == MonitorAlertCode.CONTRADICTION for alert in alerts)
    assert monitor.resolve_contradiction("BTC", correlation_id="corr-1")
    assert monitor.manual_override(
        paused=False,
        operator_id="operator",
        reason="Reviewed both source records",
    )
    assert audits[-1].event_type == "manual_operator_override"
    assert any(event.event_type == "monitor_contradiction_resolved" for event in audits)
    monitor.record_risk_veto(
        correlation_id="risk-veto-1",
        symbol="BTCUSDT",
        reasons=("maximum position notional exceeded",),
    )
    assert audits[-1].event_type == "risk_veto"
    assert alerts[-1].code == MonitorAlertCode.RISK_VETO


def test_audit_log_is_redacted_correlated_and_append_only(tmp_path):
    database_path = tmp_path / "audit.db"
    writer = IntelligenceStoreWriter(database_path)
    event = AuditEvent.create(
        "market_signal_emitted",
        correlation_id="signal-correlation-1",
        timestamp_ms=FIXED_MS,
        details={
            "asset": "BTCUSDT",
            "api_key": "AUDIT_SECRET",
            "bar_close_ts": FIXED_MS,
        },
    )
    try:
        assert writer.append_audit(event).result(timeout=5)
        assert not writer.append_audit(event).result(timeout=5)
        retrieved = writer.recent_audit_events().result(timeout=5)
        assert retrieved == [event]
        assert retrieved[0].timestamp_ms == FIXED_MS
        assert retrieved[0].timestamp_utc == datetime.fromtimestamp(
            FIXED_MS // 1000, UTC
        ).replace(microsecond=(FIXED_MS % 1000) * 1000)
        writer.flush()
    finally:
        writer.close()

    with sqlite3.connect(database_path) as connection:
        details = connection.execute(
            "SELECT details_json FROM audit_events"
        ).fetchone()[0]
        assert "AUDIT_SECRET" not in details
        try:
            connection.execute(
                "UPDATE audit_events SET event_type='changed' WHERE event_id=?",
                (event.event_id,),
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("Audit UPDATE was not blocked")
        try:
            connection.execute(
                "DELETE FROM audit_events WHERE event_id=?",
                (event.event_id,),
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("Audit DELETE was not blocked")


def test_execution_ledger_state_changes_emit_audit_records(tmp_path):
    recorded: list[AuditEvent] = []
    ledger = ExecutionLedger(tmp_path / "execution.db", audit_callback=recorded.append)
    try:
        assert ledger.create_order(
            "order-1",
            {"symbol": "BTCUSDT", "side": "BUY"},
            FIXED_MS,
        )
        assert ledger.transition(
            "order-1",
            ExecutionState.SUBMITTED,
            FIXED_MS + 1,
        )
        assert [item.event_type for item in recorded] == [
            "execution_state_transition",
            "execution_state_transition",
        ]
        assert [item.correlation_id for item in recorded] == ["order-1", "order-1"]
    finally:
        ledger.close()


def test_execution_ledger_writer_owns_database_work_on_its_worker(tmp_path):
    writer = ExecutionLedgerWriter(tmp_path / "worker.db")
    ui_thread_id = get_ident()
    try:
        worker_thread_id, orders = writer.run_on_worker(
            lambda ledger: (get_ident(), ledger.list_orders())
        ).result(timeout=5)
        assert worker_thread_id != ui_thread_id
        assert orders == ()
    finally:
        writer.close().result(timeout=5)


def test_readiness_is_fail_closed_and_reports_unconfigured_providers(tmp_path):
    portfolio = PaperPortfolio(tmp_path / "paper.jsonl", balance=Decimal(100))
    ledger = ExecutionLedger(tmp_path / "execution.db")
    try:
        report = validate_readiness(
            execution_config=ExecutionConfig(live_trading_enabled=False),
            armed=False,
            execution_ledger=ledger,
            portfolio=portfolio,
            reference_time_ms=FIXED_MS,
            local_time_ms=FIXED_MS + 100,
            environment={"LIVE_TRADING_ENABLED": "false"},
        )
        assert not report.ready
        assert report.dry_run_only
        assert report.checks[0].status == CheckStatus.PASS
        assert report.checks[1].status == CheckStatus.PASS
        assert report.checks[2].status == CheckStatus.PASS
        assert {item.provider_id for item in report.providers} >= {
            "telegram", "x", "reddit", "glassnode", "nansen",
            "cryptoquant", "coinglass", "global_news", "macro_research",
            "binance_spot", "cross_exchange_spot", "second_spot_venue",
        }
        assert all(item.status == CheckStatus.UNCONFIGURED for item in report.providers)
    finally:
        ledger.close()


def test_readiness_reports_invalid_second_spot_flag_as_unconfigured(tmp_path):
    portfolio = PaperPortfolio(tmp_path / "paper.jsonl", balance=Decimal(100))
    ledger = ExecutionLedger(tmp_path / "execution.db")
    try:
        report = validate_readiness(
            execution_config=ExecutionConfig(),
            armed=False,
            execution_ledger=ledger,
            portfolio=portfolio,
            reference_time_ms=FIXED_MS,
            local_time_ms=FIXED_MS,
            environment={
                "LIVE_TRADING_ENABLED": "false",
                "SAKTRIX_SECOND_SPOT_VENUE_ENABLED": "sometimes",
            },
            second_spot_venue_registered=True,
            second_spot_venue_healthy=True,
        )
        second_venue = next(
            item for item in report.providers
            if item.provider_id == "second_spot_venue"
        )
        assert second_venue.status == CheckStatus.UNCONFIGURED
        assert "must be true or false" in second_venue.details[0]
    finally:
        ledger.close()


def test_readiness_blocks_arming_skew_missing_reference_and_reconciliation(tmp_path):
    portfolio = PaperPortfolio(tmp_path / "paper.jsonl", balance=Decimal(100))
    ledger = ExecutionLedger(tmp_path / "execution.db")
    try:
        ledger.create_order(
            "unreconciled-order",
            {"symbol": "BTCUSDT", "side": "BUY"},
            FIXED_MS,
        )
        ledger.transition(
            "unreconciled-order",
            ExecutionState.SUBMITTED,
            FIXED_MS + 1,
        )
        ledger.transition(
            "unreconciled-order",
            ExecutionState.FILLED,
            FIXED_MS + 2,
            fill={
                "transaction_id": "fill-not-in-portfolio",
                "timestamp_ms": FIXED_MS + 2,
            },
        )
        report = validate_readiness(
            execution_config=ExecutionConfig(),
            armed=True,
            execution_ledger=ledger,
            portfolio=portfolio,
            reference_time_ms=FIXED_MS,
            local_time_ms=FIXED_MS + 5000,
            clock_skew_threshold_ms=1000,
            environment={"LIVE_TRADING_ENABLED": "false"},
        )
        checks = {item.name: item for item in report.checks}
        assert checks["live_trading_lock"].status == CheckStatus.BLOCKED
        assert checks["clock_skew"].status == CheckStatus.BLOCKED
        assert checks["restart_reconciliation"].status == CheckStatus.BLOCKED

        missing_reference = validate_readiness(
            execution_config=ExecutionConfig(),
            armed=False,
            execution_ledger=ledger,
            portfolio=portfolio,
            reference_time_ms=None,
            environment={"LIVE_TRADING_ENABLED": "false"},
        )
        assert next(
            item for item in missing_reference.checks if item.name == "clock_skew"
        ).status == CheckStatus.UNCONFIGURED
    finally:
        ledger.close()


def test_binance_spot_testnet_readiness_is_separate_and_fail_closed():
    disabled = BinanceSpotTestnetConfig.from_env({})
    assert not disabled.enabled
    assert disabled.base_url == BINANCE_SPOT_TESTNET_BASE_URL
    unavailable = validate_binance_spot_testnet_readiness(
        testnet_config=disabled,
        execution_config=ExecutionConfig(),
        armed=False,
        environment={"LIVE_TRADING_ENABLED": "false"},
    )
    assert unavailable.status == CheckStatus.UNCONFIGURED

    enabled = BinanceSpotTestnetConfig.from_env({
        "SAKTRIX_BINANCE_SPOT_TESTNET_ENABLED": "true",
    })
    armed = validate_binance_spot_testnet_readiness(
        testnet_config=enabled,
        execution_config=ExecutionConfig(),
        armed=True,
        environment={"LIVE_TRADING_ENABLED": "false"},
    )
    assert armed.status == CheckStatus.BLOCKED
    live_flagged = validate_binance_spot_testnet_readiness(
        testnet_config=enabled,
        execution_config=ExecutionConfig(),
        armed=False,
        environment={"LIVE_TRADING_ENABLED": "true"},
    )
    assert live_flagged.status == CheckStatus.BLOCKED
    with pytest.raises(ValueError, match="fixed public endpoint"):
        BinanceSpotTestnetConfig(
            enabled=True,
            base_url="https://api.binance.com",
        )


def test_operator_view_state_binds_monitor_health_headlessly():
    state = MonitorState(
        paused=True,
        feed_age_seconds=2.5,
        circuit_breaker_state="TRIPPED",
        pause_reasons=("Market feed is stale",),
        open_position_count=1,
        trailing_stop_policy="disabled",
        time_stop_policy="disabled",
        checked_at=datetime.fromtimestamp(FIXED_MS // 1000, UTC),
    )
    view = OperatorViewState.from_monitor(state)
    assert view.execution_badge == "PAPER ONLY / LIVE LOCKED"
    assert view.feed_age_text == "Feed age: 2.5s (threshold 5.0s)"
    assert view.circuit_breaker_text == "Circuit breaker: TRIPPED"
    assert "PAUSED" in view.pause_text
    assert view.protection_policy_text == (
        "Trailing stop: disabled; time stop: disabled"
    )


def test_operator_view_exposes_missing_and_overdue_feed_age():
    base = {
        "paused": True,
        "circuit_breaker_state": "TRIPPED",
        "pause_reasons": ("Market feed is stale or unavailable",),
        "open_position_count": 0,
        "trailing_stop_policy": "disabled",
        "time_stop_policy": "disabled",
        "checked_at": datetime.fromtimestamp(FIXED_MS // 1000, UTC),
    }
    no_event = MonitorState(feed_age_seconds=None, **base)
    stale = MonitorState(feed_age_seconds=12.5, **base)

    assert "no market event received" in OperatorViewState.from_monitor(no_event).feed_age_text
    assert "stale by 7.5s" in OperatorViewState.from_monitor(stale).feed_age_text
