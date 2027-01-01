from __future__ import annotations

import asyncio
import logging
import sqlite3
import sys
import threading
import traceback
from collections.abc import Callable
from concurrent.futures import CancelledError, Future
from types import TracebackType
from typing import Any

from .intelligence.audit import AuditEvent
from .intelligence.evidence import redact_text


class ExceptionTelemetry:
    def __init__(
        self,
        audit: Callable[[AuditEvent], object],
        *,
        correlation_id: str,
        logger: logging.Logger | None = None,
    ) -> None:
        self._audit = audit
        self._correlation_id = correlation_id
        self._logger = logger or logging.getLogger(__name__)
        self._previous_sys_hook: Any = None
        self._previous_thread_hook: Any = None
        self._sys_hook: Any = None
        self._thread_hook: Any = None
        self._loop_handlers: dict[asyncio.AbstractEventLoop, Any] = {}
        self._future_capture_armed = False

    @property
    def coverage_enabled(self) -> bool:
        return (
            self._sys_hook is not None
            and sys.excepthook is self._sys_hook
            and self._thread_hook is not None
            and threading.excepthook is self._thread_hook
            and self._future_capture_armed
            and any(not loop.is_closed() for loop in self._loop_handlers)
        )

    def install_global_hooks(self) -> None:
        if self._sys_hook is None:
            self._previous_sys_hook = sys.excepthook
            self._sys_hook = self._handle_sys_exception
            sys.excepthook = self._sys_hook
        if self._thread_hook is None:
            self._previous_thread_hook = threading.excepthook
            self._thread_hook = self._handle_thread_exception
            threading.excepthook = self._thread_hook

    def arm_future_capture(self) -> None:
        self._future_capture_armed = True

    def attach_asyncio_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        if loop not in self._loop_handlers:
            self._loop_handlers[loop] = loop.get_exception_handler()
            loop.set_exception_handler(self._handle_asyncio_exception)

    def watch_future(
        self,
        future: Future[Any],
        *,
        source: str,
        capture_failure: bool = True,
    ) -> None:
        if not self._future_capture_armed:
            raise RuntimeError("Future exception telemetry is not armed")

        def completed(done: Future[Any]) -> None:
            if done.cancelled():
                return
            error = done.exception()
            if error is None:
                return
            if capture_failure:
                self.capture_exception(source, error)
            else:
                self._logger.error(
                    "Exception telemetry audit write failed (%s) for %s.",
                    type(error).__name__,
                    redact_text(source),
                )

        future.add_done_callback(completed)

    def capture_exception(
        self,
        source: str,
        error: BaseException,
        *,
        tb: TracebackType | None = None,
        message: str | None = None,
    ) -> Future[Any] | None:
        formatted_traceback = "".join(
            traceback.format_exception(type(error), error, tb or error.__traceback__)
        )
        event = AuditEvent.create(
            "unhandled_exception",
            correlation_id=self._correlation_id,
            details={
                "source": redact_text(source)[:128],
                "thread_name": redact_text(threading.current_thread().name)[:128],
                "exception_type": type(error).__name__,
                "message": redact_text(message or str(error))[:2048],
                "traceback": redact_text(formatted_traceback)[:12_000],
            },
        )
        try:
            result = self._audit(event)
        except (OSError, RuntimeError, TypeError, ValueError) as audit_error:
            self._logger.error(
                "Could not enqueue exception audit event (%s) for %s.",
                type(audit_error).__name__,
                redact_text(source),
            )
            return None
        if isinstance(result, Future):
            result.add_done_callback(
                lambda done: self._report_audit_completion(done, source)
            )
            return result
        return None

    def close(self) -> None:
        if (
            self._sys_hook is not None
            and sys.excepthook is self._sys_hook
            and self._previous_sys_hook is not None
        ):
            sys.excepthook = self._previous_sys_hook
        if (
            self._thread_hook is not None
            and threading.excepthook is self._thread_hook
            and self._previous_thread_hook is not None
        ):
            threading.excepthook = self._previous_thread_hook
        for loop, previous_handler in self._loop_handlers.items():
            if not loop.is_closed() and (
                loop.get_exception_handler() == self._handle_asyncio_exception
            ):
                loop.set_exception_handler(previous_handler)
        self._loop_handlers.clear()
        self._sys_hook = None
        self._thread_hook = None
        self._future_capture_armed = False

    def _handle_sys_exception(
        self,
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_traceback: TracebackType | None,
    ) -> None:
        self.capture_exception("ui-thread", exc_value, tb=exc_traceback)
        self._log_exception_locally("ui-thread", exc_type, exc_value, exc_traceback)

    def _handle_thread_exception(
        self,
        args: threading.ExceptHookArgs,
    ) -> None:
        error = args.exc_value
        if error is None:
            error = RuntimeError("Worker thread failed without an exception object")
        error_type = args.exc_type if args.exc_type is not None else type(error)
        self.capture_exception(
            f"thread:{args.thread.name if args.thread is not None else 'unknown'}",
            error,
            tb=args.exc_traceback,
        )
        self._log_exception_locally(
            "worker-thread",
            error_type,
            error,
            args.exc_traceback,
        )

    def _handle_asyncio_exception(
        self,
        _loop: asyncio.AbstractEventLoop,
        context: dict[str, object],
    ) -> None:
        exception = context.get("exception")
        error = (
            exception
            if isinstance(exception, BaseException)
            else RuntimeError("Asyncio exception without an exception object")
        )
        message = context.get("message")
        self.capture_exception(
            "asyncio",
            error,
            message=str(message) if message is not None else None,
        )
        self._log_exception_locally(
            "asyncio",
            type(error),
            error,
            error.__traceback__,
        )

    def _log_exception_locally(
        self,
        source: str,
        error_type: type[BaseException],
        error: BaseException,
        tb: TracebackType | None,
    ) -> None:
        formatted_traceback = redact_text(
            "".join(traceback.format_exception(error_type, error, tb))
        )
        self._logger.error(
            "Unhandled exception source=%s type=%s message=%s\n%s",
            redact_text(source),
            error_type.__name__,
            redact_text(str(error)),
            formatted_traceback,
        )

    def _report_audit_completion(
        self,
        future: Future[Any],
        source: str,
    ) -> None:
        try:
            future.result()
        except CancelledError:
            self._logger.error(
                "Exception audit event was cancelled for %s.",
                redact_text(source),
            )
        except (OSError, RuntimeError, sqlite3.Error, TypeError, ValueError) as error:
            self._logger.error(
                "Exception audit event persistence failed (%s) for %s.",
                type(error).__name__,
                redact_text(source),
            )
