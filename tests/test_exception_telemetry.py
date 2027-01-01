from __future__ import annotations

import asyncio
import sys
import threading
from concurrent.futures import Future
from pathlib import Path

from saktrix.exception_telemetry import ExceptionTelemetry
from saktrix.intelligence.persistence import IntelligenceStoreWriter


def test_ui_thread_worker_future_and_asyncio_errors_are_persisted(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(sys, "excepthook", lambda *_args: None)
    monkeypatch.setattr(threading, "excepthook", lambda _args: None)
    writer = IntelligenceStoreWriter(tmp_path / "audit.db")
    telemetry = ExceptionTelemetry(
        writer.append_audit,
        correlation_id="exception-telemetry-test",
    )
    loop = asyncio.new_event_loop()
    try:
        telemetry.install_global_hooks()
        telemetry.arm_future_capture()
        assert not telemetry.coverage_enabled
        telemetry.attach_asyncio_loop(loop)
        assert telemetry.coverage_enabled

        ui_error = ValueError("ui failure")
        sys.excepthook(type(ui_error), ui_error, ui_error.__traceback__)

        def fail_in_worker() -> None:
            raise RuntimeError("api_key=worker-secret")

        worker = threading.Thread(target=fail_in_worker, name="test-worker")
        worker.start()
        worker.join()

        failed_future: Future[None] = Future()
        failed_future.set_exception(LookupError("future failure"))
        telemetry.watch_future(failed_future, source="paper-recovery")

        loop.call_exception_handler({
            "message": "async task failure",
            "exception": OSError("async failure"),
        })
        writer.flush()

        events = writer.recent_audit_events(20).result(timeout=5)
        failures = [
            event for event in events
            if event.event_type == "unhandled_exception"
        ]
        assert len(failures) == 4
        sources = {str(event.details["source"]) for event in failures}
        assert sources == {
            "ui-thread",
            "thread:test-worker",
            "paper-recovery",
            "asyncio",
        }
        rendered = " ".join(str(dict(event.details)) for event in failures)
        assert "worker-secret" not in rendered
    finally:
        telemetry.close()
        loop.close()
        writer.close()


def test_future_capture_requires_explicit_arming(tmp_path: Path) -> None:
    writer = IntelligenceStoreWriter(tmp_path / "audit.db")
    telemetry = ExceptionTelemetry(
        writer.append_audit,
        correlation_id="future-arm-test",
    )
    try:
        future: Future[None] = Future()
        try:
            telemetry.watch_future(future, source="unarmed")
        except RuntimeError as exc:
            assert "not armed" in str(exc)
        else:
            raise AssertionError("Future capture must be armed before registering callbacks")
    finally:
        telemetry.close()
        writer.close()
