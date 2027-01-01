from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from scripts import soak_smoke
from scripts.soak_smoke import run_smoke
from scripts.soak_status import build_report


def test_bootstrap_smoke_initializes_all_telemetry_databases(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    execution_db = tmp_path / "execution.db"
    audit_db = tmp_path / "intelligence.db"
    market_db = tmp_path / "market.db"

    result = run_smoke(
        execution_db=execution_db,
        audit_db=audit_db,
        market_db=market_db,
        duration_seconds=1,
        public_stream=False,
        symbol="BTCUSDT",
        interval="1m",
    )

    assert result["bootstrap_ok"] is True
    assert result["exception_telemetry_enabled"] is True
    assert result["public_stream_requested"] is False
    report = build_report(
        execution_db=execution_db,
        audit_db=audit_db,
        market_db=market_db,
    )
    assert report.audit_scope == "recorded soak windows"
    assert report.source_status == {
        "execution_ledger": "available",
        "audit_log": "available",
        "market_feed_health": "available",
    }
    assert report.feed_uptime_percent == 0
    assert report.criteria["zero_unhandled_exceptions"].status == "PASS"
    assert report.passed is True

    with sqlite3.connect(execution_db) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM execution_orders"
        ).fetchone()[0] == 0
    with sqlite3.connect(audit_db) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM audit_events WHERE event_type IN "
            "('paper_soak_started', 'paper_soak_stopped')"
        ).fetchone()[0] == 2
        start_details = json.loads(connection.execute(
            "SELECT details_json FROM audit_events WHERE event_type='paper_soak_started'"
        ).fetchone()[0])
        assert start_details["exception_telemetry_enabled"] is True
    with sqlite3.connect(market_db) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM market_feed_health"
        ).fetchone()[0] == 2


def test_bootstrap_smoke_refuses_live_trading(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    try:
        run_smoke(
            execution_db=tmp_path / "execution.db",
            audit_db=tmp_path / "intelligence.db",
            market_db=tmp_path / "market.db",
            duration_seconds=1,
            public_stream=False,
            symbol="BTCUSDT",
            interval="1m",
        )
    except RuntimeError as exc:
        assert "live trading must remain disabled" in str(exc)
    else:
        raise AssertionError("Smoke bootstrap must refuse when live trading is enabled")


def test_smoke_cli_reports_observed_checks_without_duration_claim(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(
        soak_smoke,
        "run_smoke",
        lambda **kwargs: {
            "bootstrap_ok": True,
            "session_id": "test-session",
            "soak_report": {"passed": True},
        },
    )

    assert soak_smoke.main([]) == 0
    output = capsys.readouterr().out
    assert "Observed telemetry checks: PASS" in output
    assert "runtime duration and profitability are not evaluated" in output
    assert "14-day" not in output

