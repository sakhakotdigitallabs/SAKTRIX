from __future__ import annotations

import hashlib
import math
import sqlite3
import time
from collections.abc import Callable
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from threading import Lock
from typing import Any, TypeVar

from .intelligence.evidence import redact_text
from .market_data import (
    INTERVAL_MILLISECONDS,
    SUPPORTED_INTERVALS,
    Candle,
    normalize_spot_symbol,
    validate_ohlcv,
)
from .user_data import user_data_path

SCHEMA_VERSION = 2
T = TypeVar("T")


class MarketFeedState(StrEnum):
    CONNECTED = "connected"
    STALE = "stale"
    DISCONNECTED = "disconnected"
    STOPPED = "stopped"


@dataclass(frozen=True)
class MarketFeedHealthRecord:
    event_id: str
    timestamp_ms: int
    state: MarketFeedState
    session_id: str
    event_type: str | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        if not self.event_id or len(self.event_id) > 128:
            raise ValueError("Market-health event ID must contain 1-128 characters")
        if (
            not isinstance(self.timestamp_ms, int)
            or isinstance(self.timestamp_ms, bool)
            or self.timestamp_ms < 0
        ):
            raise ValueError("Market-health timestamp must be a non-negative integer")
        if not isinstance(self.state, MarketFeedState):
            raise TypeError("Market-health state must be a MarketFeedState")
        if not self.session_id or len(self.session_id) > 128:
            raise ValueError("Market-health session ID must contain 1-128 characters")
        if self.event_type is not None and (
            not self.event_type.isascii()
            or not self.event_type.replace("_", "").isalnum()
            or len(self.event_type) > 64
        ):
            raise ValueError("Market-health event type is invalid")
        if self.reason is not None:
            safe_reason = redact_text(self.reason).strip()
            if len(safe_reason) > 512:
                raise ValueError("Market-health reason exceeds 512 characters")
            object.__setattr__(self, "reason", safe_reason)

    @classmethod
    def create(
        cls,
        *,
        timestamp_ms: int,
        state: MarketFeedState,
        session_id: str,
        event_type: str | None = None,
        reason: str | None = None,
        event_id: str | None = None,
    ) -> MarketFeedHealthRecord:
        if not isinstance(state, MarketFeedState):
            raise TypeError("Market-health state must be a MarketFeedState")
        identity = event_id or hashlib.sha256(
            "|".join((
                session_id,
                str(timestamp_ms),
                state.value,
                event_type or "",
                redact_text(reason or ""),
            )).encode("utf-8")
        ).hexdigest()
        return cls(
            identity,
            timestamp_ms,
            state,
            session_id,
            event_type,
            reason,
        )


def _create_market_feed_health_schema(connection: sqlite3.Connection) -> None:
    columns = {
        str(row["name"])
        for row in connection.execute("PRAGMA table_info(market_feed_health)")
    }
    required_columns = {
        "event_id",
        "timestamp_ms",
        "state",
        "session_id",
        "event_type",
        "reason",
    }
    legacy_name: str | None = None
    if columns and not required_columns.issubset(columns):
        legacy_name = "market_feed_health_legacy"
        suffix = 1
        while connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (legacy_name,),
        ).fetchone():
            suffix += 1
            legacy_name = f"market_feed_health_legacy_{suffix}"
        connection.execute(
            f"ALTER TABLE market_feed_health RENAME TO {legacy_name}"
        )
        connection.execute(
            "DROP INDEX IF EXISTS idx_market_feed_health_session_time"
        )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS market_feed_health (
            event_id TEXT PRIMARY KEY,
            timestamp_ms INTEGER NOT NULL CHECK(timestamp_ms >= 0),
            state TEXT NOT NULL CHECK(
                state IN ('connected', 'stale', 'disconnected', 'stopped')
            ),
            session_id TEXT NOT NULL,
            event_type TEXT,
            reason TEXT
        )
        """
    )
    if legacy_name is not None and {"timestamp_ms", "state"}.issubset(columns):
        connection.execute(
            f"""
            INSERT INTO market_feed_health(
                event_id, timestamp_ms, state, session_id, event_type, reason
            )
            SELECT
                'legacy-' || rowid,
                timestamp_ms,
                state,
                'legacy-unscoped',
                NULL,
                'Migrated unscoped telemetry; excluded from session reports.'
            FROM {legacy_name}
            WHERE timestamp_ms >= 0
              AND state IN ('connected', 'stale', 'disconnected', 'stopped')
            """
        )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_market_feed_health_session_time
        ON market_feed_health(session_id, timestamp_ms, event_id)
        """
    )


def interval_milliseconds(interval: str) -> int:
    if interval not in INTERVAL_MILLISECONDS:
        raise ValueError(f"Unsupported candle interval: {interval}")
    return INTERVAL_MILLISECONDS[interval]


class MarketDatabase:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = (
            Path(path)
            if path is not None
            else user_data_path("data/saktrix-market.db")
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and self.path.stat().st_size > 0:
            with self.path.open("rb") as header_file:
                header = header_file.read(16)
            if header != b"SQLite format 3\x00":
                corrupt = self.path.with_suffix(
                    f"{self.path.suffix}.corrupt-{int(time.time())}"
                )
                corrupt.write_bytes(self.path.read_bytes())
                self.path.unlink()
        try:
            self.connection = sqlite3.connect(str(self.path), timeout=30, check_same_thread=False)
            self.connection.execute("PRAGMA foreign_keys = ON")
            self.connection.execute("PRAGMA journal_mode = WAL")
            self.connection.execute("PRAGMA synchronous = NORMAL")
            self.connection.row_factory = sqlite3.Row
            self.connection.execute("PRAGMA schema_version").fetchone()
            self.migrate()
        except sqlite3.DatabaseError:
            if "connection" in locals():
                self.connection.close()
                del self.connection
            corrupt = self.path.with_suffix(
                f"{self.path.suffix}.corrupt-{int(time.time())}"
            )
            if self.path.exists():
                corrupt.write_bytes(self.path.read_bytes())
                self.path.unlink()
            self.connection = sqlite3.connect(str(self.path), timeout=30, check_same_thread=False)
            self.connection.execute("PRAGMA foreign_keys = ON")
            self.connection.execute("PRAGMA journal_mode = WAL")
            self.connection.execute("PRAGMA synchronous = NORMAL")
            self.connection.row_factory = sqlite3.Row
            self.migrate()

    def migrate(self) -> None:
        with self.connection:
            self.connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_meta (version INTEGER PRIMARY KEY)"
            )
            _create_market_feed_health_schema(self.connection)
            row = self.connection.execute(
                "SELECT MAX(version) AS version FROM schema_meta"
            ).fetchone()
            if row is not None and row["version"] is not None and row["version"] >= SCHEMA_VERSION:
                return
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS candles (
                    symbol TEXT NOT NULL,
                    interval_name TEXT NOT NULL,
                    open_time INTEGER NOT NULL,
                    close_time INTEGER NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    volume REAL NOT NULL,
                    closed INTEGER NOT NULL CHECK (closed IN (0, 1)),
                    source TEXT NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (symbol, interval_name, open_time)
                )
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_candles_symbol_interval_time
                ON candles(symbol, interval_name, open_time)
                """
            )
            self.connection.execute(
                "INSERT OR REPLACE INTO schema_meta(version) VALUES (?)",
                (SCHEMA_VERSION,),
            )

    def upsert_candle(
        self,
        symbol: str,
        interval: str,
        candle: Candle,
        source: str = "binance",
    ) -> None:
        symbol = normalize_spot_symbol(symbol)
        if interval not in SUPPORTED_INTERVALS:
            raise ValueError(f"Unsupported interval: {interval}")
        validate_ohlcv(
            candle.open_time, candle.open, candle.high, candle.low, candle.close, candle.volume
        )
        with self.connection:
            self.connection.execute(
                """
                INSERT INTO candles(
                    symbol, interval_name, open_time, close_time,
                    open, high, low, close, volume, closed, source, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, interval_name, open_time) DO UPDATE SET
                    close_time=excluded.close_time,
                    open=excluded.open,
                    high=excluded.high,
                    low=excluded.low,
                    close=excluded.close,
                    volume=excluded.volume,
                    closed=excluded.closed,
                    source=excluded.source,
                    updated_at=excluded.updated_at
                WHERE (candles.closed = 0 OR excluded.closed = 1)
                    AND (
                        candles.close_time != excluded.close_time
                        OR candles.open != excluded.open
                        OR candles.high != excluded.high
                        OR candles.low != excluded.low
                        OR candles.close != excluded.close
                        OR candles.volume != excluded.volume
                        OR candles.closed != excluded.closed
                        OR candles.source != excluded.source
                    )
                """,
                (
                    symbol,
                    interval,
                    candle.open_time,
                    candle.close_time,
                    candle.open,
                    candle.high,
                    candle.low,
                    candle.close,
                    candle.volume,
                    int(candle.closed),
                    source,
                    int(time.time() * 1000),
                ),
            )

    def upsert_many(
        self,
        symbol: str,
        interval: str,
        candles: list[Candle],
        source: str = "binance",
    ) -> int:
        before = self.connection.total_changes
        for candle in candles:
            self.upsert_candle(symbol, interval, candle, source)
        return self.connection.total_changes - before

    def get_candles(
        self,
        symbol: str,
        interval: str,
        start_time: int | None = None,
        end_time: int | None = None,
        limit: int = 1000,
    ) -> list[Candle]:
        clauses = ["symbol = ?", "interval_name = ?"]
        parameters: list[object] = [symbol.upper(), interval]
        if start_time is not None:
            clauses.append("open_time >= ?")
            parameters.append(start_time)
        if end_time is not None:
            clauses.append("open_time <= ?")
            parameters.append(end_time)
        parameters.append(max(1, min(limit, 5000)))
        rows = self.connection.execute(
            f"""
            SELECT open_time, close_time, open, high, low, close, volume, closed
            FROM candles
            WHERE {' AND '.join(clauses)}
            ORDER BY open_time DESC
            LIMIT ?
            """,
            parameters,
        ).fetchall()
        return [
            Candle(
                int(row["open_time"]),
                float(row["open"]),
                float(row["high"]),
                float(row["low"]),
                float(row["close"]),
                float(row["volume"]),
                int(row["close_time"]),
                bool(row["closed"]),
            )
            for row in reversed(rows)
        ]

    def find_missing_intervals(
        self,
        symbol: str,
        interval: str,
        start_time: int,
        end_time: int,
    ) -> list[int]:
        candles = self.get_candles(symbol, interval, start_time, end_time, limit=5000)
        step = interval_milliseconds(interval)
        present = {candle.open_time for candle in candles}
        missing: list[int] = []
        first = start_time - (start_time % step)
        current = first
        while current <= end_time:
            if current not in present:
                missing.append(current)
            current += step
        return missing

    def count(self, symbol: str | None = None, interval: str | None = None) -> int:
        clauses: list[str] = []
        parameters: list[object] = []
        if symbol:
            clauses.append("symbol = ?")
            parameters.append(symbol.upper())
        if interval:
            clauses.append("interval_name = ?")
            parameters.append(interval)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        row = self.connection.execute(
            f"SELECT COUNT(*) AS count FROM candles {where}",
            parameters,
        ).fetchone()
        return int(row["count"])

    def backup(self, destination: str | Path) -> Path:
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(target), timeout=30) as backup_connection:
            self.connection.backup(backup_connection)
        return target

    def close(self) -> None:
        self.connection.close()


class MarketFeedHealthWriter:
    """Single-writer WAL telemetry store sharing the market database."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        on_error: Callable[[Exception], None] | None = None,
        heartbeat_interval_seconds: float = 10,
    ) -> None:
        if (
            not math.isfinite(heartbeat_interval_seconds)
            or heartbeat_interval_seconds <= 0
        ):
            raise ValueError("Market-health heartbeat interval must be positive")
        self.path = (
            Path(path)
            if path is not None
            else user_data_path("data/saktrix-market.db")
        )
        self.on_error = on_error or (lambda _exc: None)
        self.heartbeat_interval_seconds = heartbeat_interval_seconds
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="saktrix-market-health-db",
        )
        self._connection: sqlite3.Connection | None = None
        self._lock = Lock()
        self._last_event_monotonic: float | None = None
        self._closing = False
        self._close_future: Future[None] | None = None

    def initialize(self) -> Future[None]:
        return self._submit(self._initialize)

    def record_state(
        self,
        state: MarketFeedState,
        *,
        session_id: str,
        timestamp_ms: int | None = None,
        reason: str | None = None,
        event_id: str | None = None,
    ) -> Future[bool]:
        record = MarketFeedHealthRecord.create(
            timestamp_ms=(
                int(time.time() * 1000) if timestamp_ms is None else timestamp_ms
            ),
            state=state,
            session_id=session_id,
            reason=reason,
            event_id=event_id,
        )
        with self._lock:
            self._last_event_monotonic = None
        return self._submit(self._append, record)

    def record_market_event(
        self,
        event_type: str,
        *,
        session_id: str,
        timestamp_ms: int | None = None,
    ) -> Future[bool] | None:
        now_monotonic = time.monotonic()
        with self._lock:
            if (
                self._last_event_monotonic is not None
                and now_monotonic - self._last_event_monotonic
                < self.heartbeat_interval_seconds
            ):
                return None
            self._last_event_monotonic = now_monotonic
        record = MarketFeedHealthRecord.create(
            timestamp_ms=(
                int(time.time() * 1000) if timestamp_ms is None else timestamp_ms
            ),
            state=MarketFeedState.CONNECTED,
            session_id=session_id,
            event_type=event_type,
        )
        return self._submit(self._append, record)

    def flush(self) -> Future[None]:
        return self._submit(lambda: None)

    def close(self) -> Future[None]:
        with self._lock:
            if self._close_future is not None:
                return self._close_future
            self._closing = True
            future = self._executor.submit(self._close_on_worker)
            future.add_done_callback(self._report_error)
            self._close_future = future
            self._executor.shutdown(wait=False)
            return future

    def _submit(self, operation: Callable[..., T], *args: object) -> Future[T]:
        with self._lock:
            if self._closing:
                future: Future[T] = Future()
                future.set_exception(RuntimeError("Market-health writer is closing"))
            else:
                future = self._executor.submit(operation, *args)
        future.add_done_callback(self._report_error)
        return future

    def _initialize(self) -> None:
        self._get_connection()

    def _append(self, record: MarketFeedHealthRecord) -> bool:
        connection = self._get_connection()
        latest = connection.execute(
            """
            SELECT timestamp_ms, state FROM market_feed_health
            WHERE session_id=? ORDER BY timestamp_ms DESC, rowid DESC LIMIT 1
            """,
            (record.session_id,),
        ).fetchone()
        if (
            latest is not None
            and record.timestamp_ms < int(latest["timestamp_ms"])
        ):
            return False
        if (
            latest is not None
            and latest["state"] == record.state.value
            and record.event_type is None
        ):
            return False
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO market_feed_health(
                    event_id, timestamp_ms, state, session_id, event_type, reason
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(event_id) DO NOTHING
                """,
                (
                    record.event_id,
                    record.timestamp_ms,
                    record.state.value,
                    record.session_id,
                    record.event_type,
                    record.reason,
                ),
            )
            return cursor.rowcount == 1

    def _get_connection(self) -> sqlite3.Connection:
        if self._connection is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(str(self.path), timeout=30)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute("PRAGMA busy_timeout=30000")
            _create_market_feed_health_schema(connection)
            self._connection = connection
        return self._connection

    def _close_on_worker(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def _report_error(self, future: Future[Any]) -> None:
        try:
            error = future.exception()
        except CancelledError:
            return
        if isinstance(error, Exception):
            self.on_error(error)
