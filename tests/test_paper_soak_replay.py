from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from saktrix.intelligence.audit import AuditEvent
from saktrix.intelligence.decision import AssetConflict, ConflictCode
from saktrix.intelligence.persistence import IntelligenceStoreWriter
from saktrix.monitor import (
    AlertSeverity,
    MonitorAlertCode,
    MonitorPolicy,
    TradeMonitor,
)
from saktrix.paper.portfolio import PaperPortfolio

REPLAY_TIME_MS = 1_798_636_800_000


def test_deterministic_paper_soak_replay_recovers_pauses_and_preserves_audit(tmp_path):
    portfolio_path = tmp_path / "paper-ledger.jsonl"
    first_run = PaperPortfolio(portfolio_path, balance=Decimal(100))
    assert first_run.apply_buy_fill(
        "replay-fill-1",
        REPLAY_TIME_MS,
        "BTCUSDT",
        Decimal("0.1"),
        Decimal(100),
        Decimal("0.01"),
    )
    balance_after_fill = first_run.available_usdt
    assert not first_run.apply_buy_fill(
        "replay-fill-1",
        REPLAY_TIME_MS,
        "BTCUSDT",
        Decimal("0.1"),
        Decimal(100),
        Decimal("0.01"),
    )
    assert first_run.available_usdt == balance_after_fill

    recovered = PaperPortfolio(portfolio_path, balance=Decimal(100))
    assert recovered.recovered_from_ledger
    assert recovered.available_usdt == balance_after_fill
    assert recovered.positions["BTCUSDT"].quantity == Decimal("0.1")
    assert recovered.positions["BTCUSDT"].opened_at_ms == REPLAY_TIME_MS

    writer = IntelligenceStoreWriter(tmp_path / "paper-soak-audit.db")
    alerts = []
    monitor = TradeMonitor(
        MonitorPolicy(
            stale_feed_seconds=5,
            maximum_daily_drawdown_pct=Decimal("0.25"),
            maximum_daily_loss=Decimal(50),
        ),
        on_alert=alerts.append,
        on_state=lambda _state: None,
        audit=writer.append_audit,
        monotonic=lambda: 100,
        wall_time_ms=lambda: REPLAY_TIME_MS + 1_000,
    )
    try:
        monitor.update_market(
            "BTCUSDT",
            Decimal(100),
            received_monotonic=100,
        )
        stale_state = monitor.evaluate_once(
            now_monotonic=106,
            timestamp_ms=REPLAY_TIME_MS + 1_000,
        )
        assert stale_state.paused
        assert any(alert.code == MonitorAlertCode.STALE_FEED for alert in alerts)

        conflict = AssetConflict(
            asset="BTC",
            codes=(
                ConflictCode.OPPOSING_DIRECTIONAL_BIAS,
                ConflictCode.STALE_FRESH_DIRECTIONAL_CONFLICT,
            ),
            evidence_ids=("replay-claim-bull", "replay-claim-bear"),
            conviction_penalty=Decimal(1),
            hard_veto=True,
            bullish_strength=Decimal("0.5"),
            bearish_strength=Decimal("0.5"),
        )
        assert monitor.notify_contradiction(
            conflict,
            correlation_id="paper-soak-replay",
        )
        contradiction_state = monitor.evaluate_once(
            now_monotonic=106,
            timestamp_ms=REPLAY_TIME_MS + 1_001,
        )
        assert contradiction_state.paused
        assert any(
            alert.code == MonitorAlertCode.CONTRADICTION
            and alert.severity == AlertSeverity.CRITICAL
            for alert in alerts
        )

        checkpoint = AuditEvent.create(
            "paper_soak_replay",
            correlation_id="paper-soak-replay",
            timestamp_ms=REPLAY_TIME_MS + 1_002,
            details={"fixture_only": True, "api_key": "SOAK_SECRET"},
        )
        assert writer.append_audit(checkpoint).result(timeout=5)
        assert not writer.append_audit(checkpoint).result(timeout=5)
        writer.flush()
    finally:
        writer.close()

    reopened_writer = IntelligenceStoreWriter(tmp_path / "paper-soak-audit.db")
    try:
        audit_events = reopened_writer.recent_audit_events().result(timeout=5)
    finally:
        reopened_writer.close()
    event_types = {event.event_type for event in audit_events}
    assert "monitor_stale_feed" in event_types
    assert "monitor_contradiction" in event_types
    assert "paper_soak_replay" in event_types
    assert all(event.correlation_id for event in audit_events)
    assert all(
        event.timestamp_utc == datetime.fromtimestamp(
            event.timestamp_ms // 1000,
            UTC,
        ).replace(microsecond=(event.timestamp_ms % 1000) * 1000)
        for event in audit_events
    )

    database_path = tmp_path / "paper-soak-audit.db"
    with sqlite3.connect(database_path) as connection:
        serialized = json.dumps([
            row[0]
            for row in connection.execute(
                "SELECT details_json FROM audit_events"
            ).fetchall()
        ])
        assert "SOAK_SECRET" not in serialized
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("DELETE FROM audit_events")

