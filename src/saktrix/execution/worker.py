from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from pathlib import Path
from threading import Lock
from typing import Any, TypeVar

from ..intelligence.audit import AuditEvent
from ..paper.portfolio import PaperPortfolio
from ..user_data import user_data_path
from .ledger import ExecutionLedger, StoredExecutionOrder

T = TypeVar("T")


class ExecutionLedgerWriter:
    """Owns its SQLite connection on a single worker thread and returns Futures."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        audit_callback: Callable[[AuditEvent], object] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        self.path = (
            Path(path) if path is not None else user_data_path("data/execution.db")
        )
        self.audit_callback = audit_callback
        self.on_error = on_error or (lambda _exc: None)
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="saktrix-execution-db",
        )
        self._ledger: ExecutionLedger | None = None
        self._lock = Lock()
        self._closing = False
        self._close_future: Future[None] | None = None

    def initialize(
        self, portfolio: PaperPortfolio
    ) -> Future[tuple[StoredExecutionOrder, ...]]:
        def _initialize(ledger: ExecutionLedger) -> tuple[StoredExecutionOrder, ...]:
            ledger.reconcile_paper_portfolio(portfolio)
            return ledger.list_orders()

        return self.run_on_worker(_initialize)

    def recent_orders(self) -> Future[tuple[StoredExecutionOrder, ...]]:
        return self.run_on_worker(lambda ledger: ledger.list_orders())

    def run_on_worker(
        self,
        operation: Callable[[ExecutionLedger], T],
    ) -> Future[T]:
        with self._lock:
            if self._closing:
                future: Future[T] = Future()
                future.set_exception(RuntimeError("Execution ledger writer is closing"))
                self._report_error(future)
                return future
            future = self._executor.submit(self._run_operation, operation)
        future.add_done_callback(self._report_error)
        return future

    def close(self) -> Future[None]:
        with self._lock:
            if self._close_future is not None:
                return self._close_future
            self._closing = True
            future: Future[None] = self._executor.submit(self._close_on_worker)
            future.add_done_callback(self._report_error)
            self._close_future = future
            self._executor.shutdown(wait=False)
            return future

    def _run_operation(self, operation: Callable[[ExecutionLedger], T]) -> T:
        ledger = self._ledger
        if ledger is None:
            ledger = ExecutionLedger(
                self.path,
                audit_callback=self.audit_callback,
            )
            self._ledger = ledger
        return operation(ledger)

    def _close_on_worker(self) -> None:
        if self._ledger is not None:
            self._ledger.close()
            self._ledger = None

    def _report_error(self, future: Future[Any]) -> None:
        try:
            error = future.exception()
        except CancelledError:
            return
        if isinstance(error, Exception):
            self.on_error(error)
