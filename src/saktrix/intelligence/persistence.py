from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from threading import Lock
from typing import Any

from ..user_data import user_data_path
from .audit import AuditEvent
from .calibration import (
    CalibrationObservation,
    CalibrationSummary,
    ProofGate,
)
from .decision import TradeBrief
from .evidence import (
    AuthMode,
    EvidenceItem,
    EvidenceSourceType,
    redact_payload,
    redact_text,
)
from .models import EvidenceEvent


class IntelligenceStore:
    """Append-only, local SQLite event journal with duplicate-ID rejection."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = (
            Path(path)
            if path is not None
            else user_data_path("data/saktrix-intelligence.db")
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(self.path), timeout=10)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode = WAL")
        self.connection.execute("PRAGMA synchronous = FULL")
        self.connection.execute("PRAGMA busy_timeout = 10000")
        self._migrate()

    def _migrate(self) -> None:
        with self.connection:
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS intelligence_events (
                    event_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    source_tier INTEGER NOT NULL CHECK(source_tier BETWEEN 1 AND 4),
                    event_time TEXT NOT NULL,
                    ingested_at TEXT NOT NULL,
                    classification TEXT NOT NULL,
                    assets_json TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    confidence_method TEXT NOT NULL,
                    duplicate_of TEXT,
                    contradicted INTEGER NOT NULL CHECK(contradicted IN (0, 1))
                )
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_intelligence_source_time
                ON intelligence_events(source, event_time)
                """
            )
            self.connection.execute(
                """
                CREATE TRIGGER IF NOT EXISTS intelligence_events_no_update
                BEFORE UPDATE ON intelligence_events
                BEGIN
                    SELECT RAISE(ABORT, 'intelligence audit records are append-only');
                END
                """
            )
            self.connection.execute(
                """
                CREATE TRIGGER IF NOT EXISTS intelligence_events_no_delete
                BEFORE DELETE ON intelligence_events
                BEGIN
                    SELECT RAISE(ABORT, 'intelligence audit records are append-only');
                END
                """
            )
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS evidence_items (
                    id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    ingested_at TEXT NOT NULL,
                    record_json TEXT NOT NULL
                )
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_evidence_provider_time
                ON evidence_items(provider, observed_at)
                """
            )
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS intelligence_dead_letters (
                    dead_letter_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    provider TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    error_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_dead_letters_provider_time
                ON intelligence_dead_letters(provider, received_at)
                """
            )
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS trade_briefs (
                    brief_id TEXT PRIMARY KEY,
                    correlation_id TEXT NOT NULL,
                    asset TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    record_json TEXT NOT NULL
                )
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_trade_briefs_asset_time
                ON trade_briefs(asset, created_at)
                """
            )
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    correlation_id TEXT NOT NULL,
                    timestamp_utc TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    details_json TEXT NOT NULL
                )
                """
            )
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS calibration_observations (
                    sample_id TEXT PRIMARY KEY,
                    agent_or_source_tier TEXT NOT NULL,
                    forecast_probability TEXT NOT NULL,
                    outcome_positive INTEGER NOT NULL CHECK(outcome_positive IN (0, 1)),
                    realized_return_usdt TEXT NOT NULL,
                    proof_gate TEXT NOT NULL CHECK(proof_gate IN ('BACKTEST','PAPER','TESTNET')),
                    observed_at TEXT NOT NULL
                )
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_calibration_source_gate_time
                ON calibration_observations(agent_or_source_tier, proof_gate, observed_at)
                """
            )
            self.connection.execute(
                """
                CREATE TRIGGER IF NOT EXISTS calibration_observations_no_update
                BEFORE UPDATE ON calibration_observations
                BEGIN
                    SELECT RAISE(ABORT, 'calibration observations are append-only');
                END
                """
            )
            self.connection.execute(
                """
                CREATE TRIGGER IF NOT EXISTS calibration_observations_no_delete
                BEFORE DELETE ON calibration_observations
                BEGIN
                    SELECT RAISE(ABORT, 'calibration observations are append-only');
                END
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_audit_time
                ON audit_events(timestamp_ms DESC, event_id)
                """
            )
            self.connection.execute(
                """
                CREATE TRIGGER IF NOT EXISTS audit_events_no_update
                BEFORE UPDATE ON audit_events
                BEGIN
                    SELECT RAISE(ABORT, 'audit records are append-only');
                END
                """
            )
            self.connection.execute(
                """
                CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
                BEFORE DELETE ON audit_events
                BEGIN
                    SELECT RAISE(ABORT, 'audit records are append-only');
                END
                """
            )

    def append(self, event: EvidenceEvent) -> bool:
        evidence_json = json.dumps(
            event.evidence,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        if len(evidence_json) > 100_000:
            raise ValueError("Evidence payload exceeds the 100 KB storage limit")
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT INTO intelligence_events(
                    event_id, source, source_tier, event_time, ingested_at,
                    classification, assets_json, evidence_json, confidence_method,
                    duplicate_of, contradicted
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(event_id) DO NOTHING
                """,
                (
                    event.event_id,
                    event.source,
                    int(event.tier),
                    event.event_time.astimezone(UTC).isoformat(),
                    event.ingested_at.astimezone(UTC).isoformat(),
                    event.classification,
                    json.dumps(event.assets),
                    evidence_json,
                    event.confidence_method,
                    event.duplicate_of,
                    int(event.contradicted),
                ),
            )
            return cursor.rowcount == 1

    def recent(self, limit: int = 100, source: str | None = None) -> list[dict[str, Any]]:
        if not 1 <= limit <= 5000:
            raise ValueError("Event query limit must be between 1 and 5000")
        if source is None:
            rows = self.connection.execute(
                "SELECT * FROM intelligence_events ORDER BY ingested_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = self.connection.execute(
                "SELECT * FROM intelligence_events WHERE source = ? ORDER BY ingested_at DESC LIMIT ?",
                (source, limit),
            ).fetchall()
        names = [item[1] for item in self.connection.execute("PRAGMA table_info(intelligence_events)")]
        return [dict(zip(names, row)) for row in rows]

    def append_evidence(self, item: EvidenceItem) -> bool:
        record = item.to_record()
        record_json = json.dumps(
            record,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT INTO evidence_items(
                    id, provider, source_type, observed_at, ingested_at, record_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO NOTHING
                """,
                (
                    str(record["id"]),
                    str(record["provider"]),
                    item.source_type.value,
                    item.observed_at.isoformat(),
                    item.ingested_at.isoformat(),
                    record_json,
                ),
            )
            return cursor.rowcount == 1

    def recent_evidence(self, limit: int = 100) -> list[EvidenceItem]:
        if not 1 <= limit <= 5000:
            raise ValueError("Evidence query limit must be between 1 and 5000")
        rows = self.connection.execute(
            "SELECT record_json FROM evidence_items ORDER BY ingested_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [self._evidence_from_record(json.loads(row["record_json"])) for row in rows]

    def append_dead_letter(
        self,
        provider: str,
        payload: object,
        error_type: str,
        received_at: datetime | None = None,
    ) -> int:
        safe_provider = redact_text(provider).strip()
        safe_error_type = redact_text(error_type).strip()
        if not safe_provider or len(safe_provider) > 128:
            raise ValueError("Dead-letter provider must contain 1-128 characters")
        if not safe_error_type or len(safe_error_type) > 128:
            raise ValueError("Dead-letter error type must contain 1-128 characters")
        timestamp = received_at or datetime.now(UTC)
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("Dead-letter timestamp must be timezone-aware")
        payload_json = redact_payload(payload)
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT INTO intelligence_dead_letters(
                    provider, received_at, error_type, payload_json
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    safe_provider,
                    timestamp.astimezone(UTC).isoformat(),
                    safe_error_type,
                    payload_json,
                ),
            )
            if cursor.lastrowid is None:
                raise sqlite3.DatabaseError("Dead-letter insert did not return an ID")
            return int(cursor.lastrowid)

    def recent_dead_letters(self, limit: int = 100) -> list[dict[str, Any]]:
        if not 1 <= limit <= 5000:
            raise ValueError("Dead-letter query limit must be between 1 and 5000")
        rows = self.connection.execute(
            """
            SELECT dead_letter_id, provider, received_at, error_type, payload_json
            FROM intelligence_dead_letters
            ORDER BY dead_letter_id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [
            {
                "dead_letter_id": int(row["dead_letter_id"]),
                "provider": row["provider"],
                "received_at": row["received_at"],
                "error_type": row["error_type"],
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        ]

    def append_trade_brief(self, brief: TradeBrief) -> bool:
        record = brief.to_record()
        record_json = json.dumps(
            record,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        if len(record_json) > 100_000:
            raise ValueError("TradeBrief exceeds the 100 KB storage limit")
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT INTO trade_briefs(
                    brief_id, correlation_id, asset, created_at, record_json
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(brief_id) DO NOTHING
                """,
                (
                    brief.brief_id,
                    brief.correlation_id,
                    brief.asset,
                    brief.created_at.isoformat(),
                    record_json,
                ),
            )
            return cursor.rowcount == 1

    def recent_trade_briefs(self, limit: int = 100) -> list[TradeBrief]:
        if not 1 <= limit <= 5000:
            raise ValueError("TradeBrief query limit must be between 1 and 5000")
        rows = self.connection.execute(
            """
            SELECT record_json FROM trade_briefs
            ORDER BY created_at DESC, brief_id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [
            TradeBrief.from_record(json.loads(row["record_json"]))
            for row in rows
        ]

    def append_audit(self, event: AuditEvent) -> bool:
        details_json = json.dumps(
            dict(event.details),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT INTO audit_events(
                    event_id, event_type, correlation_id, timestamp_utc,
                    timestamp_ms, details_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(event_id) DO NOTHING
                """,
                (
                    event.event_id,
                    event.event_type,
                    event.correlation_id,
                    event.timestamp_utc.isoformat(),
                    event.timestamp_ms,
                    details_json,
                ),
            )
            return cursor.rowcount == 1

    def append_calibration(self, observation: CalibrationObservation) -> bool:
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT INTO calibration_observations(
                    sample_id, agent_or_source_tier, forecast_probability,
                    outcome_positive, realized_return_usdt, proof_gate, observed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sample_id) DO NOTHING
                """,
                (
                    observation.sample_id,
                    observation.agent_or_source_tier,
                    str(observation.forecast_probability),
                    int(observation.outcome_positive),
                    str(observation.realized_return_usdt),
                    observation.proof_gate.value,
                    observation.observed_at.isoformat(),
                ),
            )
            return cursor.rowcount == 1

    def calibration_summary(
        self,
        agent_or_source_tier: str,
        proof_gate: ProofGate,
    ) -> CalibrationSummary:
        rows = self.connection.execute(
            """
            SELECT forecast_probability, outcome_positive, realized_return_usdt
            FROM calibration_observations
            WHERE agent_or_source_tier = ? AND proof_gate = ?
            ORDER BY observed_at, sample_id
            """,
            (agent_or_source_tier, proof_gate.value),
        ).fetchall()
        if not rows:
            return CalibrationSummary(
                agent_or_source_tier,
                proof_gate,
                0,
                None,
                None,
                None,
                None,
                None,
            )
        probabilities = [Decimal(row["forecast_probability"]) for row in rows]
        outcomes = [Decimal(int(row["outcome_positive"])) for row in rows]
        returns = [Decimal(row["realized_return_usdt"]) for row in rows]
        count = Decimal(len(rows))
        brier = sum(
            (probability - outcome) ** 2
            for probability, outcome in zip(probabilities, outcomes, strict=True)
        ) / count
        positive = sum((value for value in returns if value > 0), Decimal(0))
        negative = -sum((value for value in returns if value < 0), Decimal(0))
        cumulative = Decimal(0)
        peak = Decimal(0)
        max_drawdown = Decimal(0)
        for value in returns:
            cumulative += value
            peak = max(peak, cumulative)
            max_drawdown = max(max_drawdown, peak - cumulative)
        profit_factor = positive / negative if negative > 0 else None
        return CalibrationSummary(
            agent_or_source_tier,
            proof_gate,
            len(rows),
            brier,
            sum(returns, Decimal(0)) / count,
            Decimal(sum(value > 0 for value in returns)) / count,
            profit_factor,
            max_drawdown,
        )

    def recent_audit_events(self, limit: int = 100) -> list[AuditEvent]:
        if not 1 <= limit <= 5000:
            raise ValueError("Audit query limit must be between 1 and 5000")
        rows = self.connection.execute(
            """
            SELECT event_id, event_type, correlation_id, timestamp_utc,
                   timestamp_ms, details_json
            FROM audit_events
            ORDER BY timestamp_ms DESC, event_id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [
            AuditEvent(
                event_id=row["event_id"],
                event_type=row["event_type"],
                correlation_id=row["correlation_id"],
                timestamp_ms=int(row["timestamp_ms"]),
                timestamp_utc=datetime.fromisoformat(row["timestamp_utc"]),
                details=json.loads(row["details_json"]),
            )
            for row in rows
        ]

    @staticmethod
    def _evidence_from_record(record: dict[str, Any]) -> EvidenceItem:
        return EvidenceItem(
            id=record["id"],
            source_type=EvidenceSourceType(record["source_type"]),
            provider=record["provider"],
            observed_at=datetime.fromisoformat(record["observed_at"]),
            ingested_at=datetime.fromisoformat(record["ingested_at"]),
            asset=record["asset"],
            direction_bias=Decimal(record["direction_bias"]),
            confidence=Decimal(record["confidence"]),
            auth_mode=AuthMode(record["auth_mode"]),
            payload_ref=record["payload_ref"],
            redacted_meta=record["redacted_meta"],
        )

    def close(self) -> None:
        self.connection.close()

    def backup(self, destination: str | Path) -> Path:
        if self.connection.in_transaction:
            raise sqlite3.OperationalError(
                "Cannot back up the intelligence store while a transaction is open; commit or roll it back."
            )
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(target), timeout=10) as backup_connection:
            self.connection.backup(backup_connection)
        return target


class IntelligenceStoreWriter:
    def __init__(
        self,
        path: str | Path | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        self.path = (
            Path(path)
            if path is not None
            else user_data_path("data/saktrix-intelligence.db")
        )
        self.on_error = on_error or (lambda _exc: None)
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="saktrix-intelligence-db",
        )
        self._store: IntelligenceStore | None = None
        self._close_lock = Lock()
        self._close_future: Future[None] | None = None

    def append(self, event: EvidenceEvent) -> Future[bool]:
        future = self._executor.submit(self._append, event)
        future.add_done_callback(self._report_error)
        return future

    def append_evidence(self, item: EvidenceItem) -> Future[bool]:
        future = self._executor.submit(self._append_evidence, item)
        future.add_done_callback(self._report_error)
        return future

    def append_dead_letter(
        self,
        provider: str,
        payload: object,
        error_type: str,
        received_at: datetime | None = None,
    ) -> Future[int]:
        future = self._executor.submit(
            self._append_dead_letter,
            provider,
            payload,
            error_type,
            received_at,
        )
        future.add_done_callback(self._report_error)
        return future

    def recent(
        self, limit: int = 100, source: str | None = None
    ) -> Future[list[dict[str, Any]]]:
        future = self._executor.submit(self._recent, limit, source)
        future.add_done_callback(self._report_error)
        return future

    def recent_evidence(self, limit: int = 100) -> Future[list[EvidenceItem]]:
        future = self._executor.submit(self._recent_evidence, limit)
        future.add_done_callback(self._report_error)
        return future

    def recent_dead_letters(self, limit: int = 100) -> Future[list[dict[str, Any]]]:
        future = self._executor.submit(self._recent_dead_letters, limit)
        future.add_done_callback(self._report_error)
        return future

    def append_trade_brief(self, brief: TradeBrief) -> Future[bool]:
        future = self._executor.submit(self._append_trade_brief, brief)
        future.add_done_callback(self._report_error)
        return future

    def recent_trade_briefs(self, limit: int = 100) -> Future[list[TradeBrief]]:
        future = self._executor.submit(self._recent_trade_briefs, limit)
        future.add_done_callback(self._report_error)
        return future

    def append_audit(self, event: AuditEvent) -> Future[bool]:
        future = self._executor.submit(self._append_audit, event)
        future.add_done_callback(self._report_error)
        return future

    def append_calibration(
        self, observation: CalibrationObservation
    ) -> Future[bool]:
        future = self._executor.submit(self._append_calibration, observation)
        future.add_done_callback(self._report_error)
        return future

    def calibration_summary(
        self,
        agent_or_source_tier: str,
        proof_gate: ProofGate,
    ) -> Future[CalibrationSummary]:
        future = self._executor.submit(
            self._calibration_summary,
            agent_or_source_tier,
            proof_gate,
        )
        future.add_done_callback(self._report_error)
        return future

    def recent_audit_events(self, limit: int = 100) -> Future[list[AuditEvent]]:
        future = self._executor.submit(self._recent_audit_events, limit)
        future.add_done_callback(self._report_error)
        return future

    def flush(self) -> None:
        self._executor.submit(lambda: None).result()

    def _append(self, event: EvidenceEvent) -> bool:
        return self._get_store().append(event)

    def _recent(
        self, limit: int, source: str | None
    ) -> list[dict[str, Any]]:
        return self._get_store().recent(limit, source)

    def _append_evidence(self, item: EvidenceItem) -> bool:
        return self._get_store().append_evidence(item)

    def _append_dead_letter(
        self,
        provider: str,
        payload: object,
        error_type: str,
        received_at: datetime | None,
    ) -> int:
        return self._get_store().append_dead_letter(
            provider,
            payload,
            error_type,
            received_at,
        )

    def _recent_evidence(self, limit: int) -> list[EvidenceItem]:
        return self._get_store().recent_evidence(limit)

    def _recent_dead_letters(self, limit: int) -> list[dict[str, Any]]:
        return self._get_store().recent_dead_letters(limit)

    def _append_trade_brief(self, brief: TradeBrief) -> bool:
        return self._get_store().append_trade_brief(brief)

    def _recent_trade_briefs(self, limit: int) -> list[TradeBrief]:
        return self._get_store().recent_trade_briefs(limit)

    def _append_audit(self, event: AuditEvent) -> bool:
        return self._get_store().append_audit(event)

    def _append_calibration(self, observation: CalibrationObservation) -> bool:
        return self._get_store().append_calibration(observation)

    def _calibration_summary(
        self,
        agent_or_source_tier: str,
        proof_gate: ProofGate,
    ) -> CalibrationSummary:
        return self._get_store().calibration_summary(
            agent_or_source_tier,
            proof_gate,
        )

    def _recent_audit_events(self, limit: int) -> list[AuditEvent]:
        return self._get_store().recent_audit_events(limit)

    def _get_store(self) -> IntelligenceStore:
        if self._store is None:
            self._store = IntelligenceStore(self.path)
        return self._store

    def _report_error(self, future: Future[Any]) -> None:
        try:
            error = future.exception()
        except CancelledError:
            return
        if isinstance(error, Exception):
            self.on_error(error)

    def close(self) -> None:
        self.close_async().result()

    def close_async(self) -> Future[None]:
        with self._close_lock:
            if self._close_future is not None:
                return self._close_future
            future: Future[None] = self._executor.submit(self._close_store)
            future.add_done_callback(self._report_error)
            self._close_future = future
            self._executor.shutdown(wait=False)
            return future

    def _close_store(self) -> None:
        if self._store is not None:
            self._store.close()
            self._store = None
