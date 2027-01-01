from __future__ import annotations

import sqlite3
from pathlib import Path

from saktrix.database import (
    MarketDatabase,
    MarketFeedHealthWriter,
    MarketFeedState,
)


def test_market_health_migration_and_writer_are_idempotent_and_redacted(
    tmp_path: Path,
) -> None:
    path = tmp_path / "market.db"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE market_feed_health(timestamp_ms INTEGER, state TEXT)"
        )
        connection.execute(
            "INSERT INTO market_feed_health VALUES (1, 'connected')"
        )

    database = MarketDatabase(path)
    database.close()
    writer = MarketFeedHealthWriter(path, heartbeat_interval_seconds=60)
    try:
        writer.initialize().result(timeout=5)
        assert writer.record_state(
            MarketFeedState.CONNECTED,
            session_id="session-1",
            timestamp_ms=10,
            reason="Authorization: Bearer smoke-secret",
            event_id="connected-10",
        ).result(timeout=5)
        assert not writer.record_state(
            MarketFeedState.CONNECTED,
            session_id="session-1",
            timestamp_ms=10,
            event_id="connected-10",
        ).result(timeout=5)
        assert writer.record_state(
            MarketFeedState.DISCONNECTED,
            session_id="session-1",
            timestamp_ms=20,
            event_id="disconnected-20",
        ).result(timeout=5)
        assert not writer.record_state(
            MarketFeedState.STALE,
            session_id="session-1",
            timestamp_ms=15,
            event_id="stale-out-of-order",
        ).result(timeout=5)
        heartbeat = writer.record_market_event(
            "aggTrade",
            session_id="session-1",
            timestamp_ms=21,
        )
        assert heartbeat is not None and heartbeat.result(timeout=5)
        assert writer.record_market_event(
            "bookTicker",
            session_id="session-1",
            timestamp_ms=22,
        ) is None
    finally:
        writer.close().result(timeout=5)

    with sqlite3.connect(path) as connection:
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(market_feed_health)")
        }
        assert {
            "event_id",
            "timestamp_ms",
            "state",
            "session_id",
            "event_type",
            "reason",
        }.issubset(columns)
        rows = connection.execute(
            "SELECT session_id, state, reason FROM market_feed_health "
            "WHERE session_id='session-1' ORDER BY timestamp_ms"
        ).fetchall()
        assert len(rows) == 3
        assert rows[0][2] == "Authorization: [REDACTED]"
        assert connection.execute(
            "SELECT COUNT(*) FROM market_feed_health "
            "WHERE session_id='legacy-unscoped'"
        ).fetchone()[0] == 1

