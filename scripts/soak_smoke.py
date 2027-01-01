from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from saktrix.database import MarketDatabase, MarketFeedHealthWriter, MarketFeedState
from saktrix.exception_telemetry import ExceptionTelemetry
from saktrix.execution import ExecutionConfig
from saktrix.execution.worker import ExecutionLedgerWriter
from saktrix.intelligence.audit import AuditEvent
from saktrix.intelligence.persistence import IntelligenceStoreWriter
from saktrix.market_data import BinancePublicStream, Candle
from saktrix.paper.portfolio import PaperPortfolio
from scripts.soak_status import (
    DEFAULT_AUDIT_DB,
    DEFAULT_EXECUTION_DB,
    DEFAULT_MARKET_DB,
    build_report,
)


def _state_for_status(status: str) -> MarketFeedState | None:
    normalized = status.casefold()
    if "stale feed" in normalized:
        return MarketFeedState.STALE
    if "disconnected" in normalized:
        return MarketFeedState.DISCONNECTED
    if "connected" in normalized and "disconnected" not in normalized:
        return MarketFeedState.CONNECTED
    return None


def run_smoke(
    *,
    execution_db: Path,
    audit_db: Path,
    market_db: Path,
    duration_seconds: float,
    public_stream: bool,
    symbol: str,
    interval: str,
) -> dict[str, object]:
    config = ExecutionConfig.from_env()
    if config.live_trading_enabled:
        raise RuntimeError("Smoke check refused: live trading must remain disabled.")
    if not 0.1 <= duration_seconds <= 3600:
        raise ValueError("Duration must be between 0.1 and 3600 seconds.")

    session_id = uuid4().hex
    intelligence_writer = IntelligenceStoreWriter(audit_db)
    telemetry = ExceptionTelemetry(
        intelligence_writer.append_audit,
        correlation_id=session_id,
        logger=logging.getLogger("saktrix.soak_smoke"),
    )
    telemetry.install_global_hooks()
    telemetry.arm_future_capture()
    execution_writer = ExecutionLedgerWriter(execution_db)
    health_writer = MarketFeedHealthWriter(market_db)
    market_database = None
    clean_shutdown = False
    started_at_ms = int(time.time() * 1000)
    try:
        execution_initialize = execution_writer.initialize(PaperPortfolio())
        execution_initialize.result(timeout=30)
        health_initialize = health_writer.initialize()
        health_initialize.result(timeout=30)
        disconnected = health_writer.record_state(
            MarketFeedState.DISCONNECTED,
            session_id=session_id,
            timestamp_ms=started_at_ms,
            reason="Smoke session initialized; no public stream connected yet.",
        )
        disconnected.result(timeout=30)

        stream: BinancePublicStream | None = None
        if public_stream:
            market_database = MarketDatabase(market_db)

            def on_status(status: str) -> None:
                state = _state_for_status(status)
                if state is not None:
                    future = health_writer.record_state(
                        state,
                        session_id=session_id,
                        reason=status,
                    )
                    telemetry.watch_future(
                        future,
                        source="smoke-stream-health-state",
                    )

            def on_market_event(event: dict[str, object]) -> None:
                event_type = event.get("event_type")
                if isinstance(event_type, str):
                    future = health_writer.record_market_event(
                        event_type,
                        session_id=session_id,
                    )
                    if future is not None:
                        telemetry.watch_future(
                            future,
                            source="smoke-market-event-health",
                        )

            def on_candle(candle_symbol: str, candle: Candle) -> None:
                if market_database is not None:
                    market_database.upsert_candle(candle_symbol, interval, candle)

            stream = BinancePublicStream(
                symbols=(symbol,),
                interval=interval,
                on_candle=on_candle,
                on_status=on_status,
                on_market_event=on_market_event,
            )

        async def collect() -> None:
            telemetry.attach_asyncio_loop(asyncio.get_running_loop())
            if not telemetry.coverage_enabled:
                raise RuntimeError(
                    "Exception telemetry hooks are not fully active; "
                    "smoke coverage cannot be marked enabled."
                )
            start_event = intelligence_writer.append_audit(
                AuditEvent.create(
                    "paper_soak_started",
                    correlation_id=session_id,
                    timestamp_ms=started_at_ms,
                    details={
                        "exception_telemetry_enabled": telemetry.coverage_enabled,
                        "live_gate_telemetry_enabled": not config.live_trading_enabled,
                        "live_trading_enabled": config.live_trading_enabled,
                        "runtime_armed": False,
                        "smoke_bootstrap": not public_stream,
                    },
                )
            )
            telemetry.watch_future(
                start_event,
                source="smoke-session-start-event",
                capture_failure=False,
            )
            start_event.result(timeout=30)
            if stream is None:
                return
            stream.bind_loop()
            task = asyncio.create_task(stream.run())
            try:
                await asyncio.sleep(duration_seconds)
            finally:
                stream.stop()
                await task

        asyncio.run(collect())

        stopped_at_ms = int(time.time() * 1000)
        stopped_health = health_writer.record_state(
            MarketFeedState.STOPPED,
            session_id=session_id,
            timestamp_ms=stopped_at_ms,
            reason="Smoke session stopped cleanly.",
        )
        stopped_health.result(timeout=30)
        stopped_audit = intelligence_writer.append_audit(
            AuditEvent.create(
                "paper_soak_stopped",
                correlation_id=session_id,
                timestamp_ms=stopped_at_ms,
                details={"clean_shutdown": True, "smoke_session": True},
            )
        )
        telemetry.watch_future(
            stopped_audit,
            source="smoke-session-stop-event",
            capture_failure=False,
        )
        stopped_audit.result(timeout=30)
        clean_shutdown = True
    except BaseException as exc:
        persisted = telemetry.capture_exception("soak-smoke-runner", exc)
        if persisted is not None:
            persisted.result(timeout=30)
        raise
    finally:
        try:
            if market_database is not None:
                market_database.close()
        finally:
            try:
                health_close = health_writer.close()
                telemetry.watch_future(
                    health_close,
                    source="smoke-market-health-close",
                )
                health_close.result(timeout=30)
            finally:
                try:
                    execution_close = execution_writer.close()
                    telemetry.watch_future(
                        execution_close,
                        source="smoke-execution-ledger-close",
                    )
                    execution_close.result(timeout=30)
                finally:
                    try:
                        intelligence_writer.close()
                    finally:
                        telemetry.close()

    report = build_report(
        execution_db=execution_db,
        audit_db=audit_db,
        market_db=market_db,
    )
    return {
        "bootstrap_ok": clean_shutdown,
        "session_id": session_id,
        "public_stream_requested": public_stream,
        "execution_db": str(execution_db),
        "audit_db": str(audit_db),
        "market_db": str(market_db),
        "exception_telemetry_enabled": True,
        "soak_report": report.to_record(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Initialize paper-soak telemetry databases. By default this is a "
            "no-network bootstrap; --public-stream opts into a bounded Binance "
            "public market-data session."
        )
    )
    parser.add_argument("--execution-db", type=Path, default=DEFAULT_EXECUTION_DB)
    parser.add_argument("--audit-db", type=Path, default=DEFAULT_AUDIT_DB)
    parser.add_argument("--market-db", type=Path, default=DEFAULT_MARKET_DB)
    parser.add_argument("--duration-seconds", type=float, default=5)
    parser.add_argument("--public-stream", action="store_true")
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--interval", default="1m")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = run_smoke(
            execution_db=args.execution_db,
            audit_db=args.audit_db,
            market_db=args.market_db,
            duration_seconds=args.duration_seconds,
            public_stream=args.public_stream,
            symbol=args.symbol,
            interval=args.interval,
        )
    except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
        parser.exit(1, f"soak smoke failed ({type(exc).__name__}): {exc}\n")
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(f"Telemetry bootstrap: {'PASS' if result['bootstrap_ok'] else 'FAIL'}")
        print(f"Session ID: {result['session_id']}")
        print(f"Public stream: {'requested' if args.public_stream else 'not requested'}")
        report = result["soak_report"]
        if isinstance(report, dict):
            print(
                "Observed telemetry checks: "
                f"{'PASS' if report['passed'] else 'FAIL'} "
                "(runtime duration and profitability are not evaluated)"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
