from __future__ import annotations

import asyncio
from concurrent.futures import Future
from datetime import UTC, datetime
from decimal import Decimal
from types import MethodType, SimpleNamespace
from typing import ClassVar, cast

import httpx

from saktrix import app as desktop
from saktrix.intelligence.models import NewsArticle, SourceTier
from saktrix.monitor import AlertSeverity, MonitorAlert, MonitorAlertCode


class _Signal:
    def __init__(self) -> None:
        self.values: list[object] = []

    def emit(self, value: object = None) -> None:
        self.values.append(value)


def test_initial_rest_fetch_retries_and_reports_loading_without_network():
    attempts = 0
    statuses: list[str] = []
    stop_event = asyncio.Event()

    async def fetch() -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("connection unavailable")
        return "history"

    result = asyncio.run(
        desktop._fetch_initial_with_retry(
            "BTCUSDT 1m history",
            fetch,
            stop_event,
            statuses.append,
        )
    )

    assert result == "history"
    assert attempts == 2
    assert statuses[0].startswith("Loading BTCUSDT 1m history")
    assert any(
        "connection unavailable" in status and "retrying once" in status
        for status in statuses
    )


def test_initial_rest_fetch_reports_observed_rate_limit_then_recovery():
    attempts = 0
    rate_limit_states: list[bool | None] = []
    statuses: list[str] = []
    stop_event = asyncio.Event()
    request = httpx.Request("GET", "https://api.binance.com/api/v3/time")
    response = httpx.Response(429, request=request)

    async def fetch() -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.HTTPStatusError(
                "rate limited",
                request=request,
                response=response,
            )
        return "recovered"

    result = asyncio.run(
        desktop._fetch_initial_with_retry(
            "server time",
            fetch,
            stop_event,
            statuses.append,
            rate_limit_states.append,
        )
    )

    assert result == "recovered"
    assert rate_limit_states == [True, False]
    assert any("HTTP 429" in status for status in statuses)


def test_clock_drift_and_ema_extension_inputs_are_measured_values():
    assert desktop._estimate_clock_drift_ms(1_005, 1_000, 1_002) == 4
    assert desktop._estimate_clock_drift_ms(1_000, 1_002, 1_000) is None
    assert desktop._ema20_extension_pct(
        Decimal(105),
        {"ema20": "100"},
    ) == Decimal(5)
    assert desktop._ema20_extension_pct(
        Decimal(105),
        {"ema20": "missing"},
    ) is None


def test_fusion_health_slots_keep_missing_inputs_unavailable():
    window = SimpleNamespace(
        _clock_drift_ms=None,
        _clock_drift_observed_monotonic=None,
        _rate_limited=None,
        _rate_limit_observed_monotonic=None,
        bus=SimpleNamespace(status=_Signal()),
    )
    observed_at = 123.0
    desktop.MainWindow.update_clock_drift(window, (17, observed_at))
    desktop.MainWindow.update_rate_limit_state(window, True)
    assert window._clock_drift_ms == 17
    assert window._clock_drift_observed_monotonic == observed_at
    assert window._rate_limited is True
    assert window.bus.status.values

    desktop.MainWindow.update_clock_drift(window, None)
    desktop.MainWindow.update_rate_limit_state(window, None)
    assert window._clock_drift_ms is None
    assert window._clock_drift_observed_monotonic is None
    assert window._rate_limited is None
    assert window._rate_limit_observed_monotonic is not None


def test_market_worker_startup_failure_is_logged_and_emitted(monkeypatch):
    log_messages: list[str] = []

    class _Handler:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def emit(self, record) -> None:
            log_messages.append(record.getMessage())

        def close(self) -> None:
            pass

    def fail_database(_path: str) -> None:
        raise RuntimeError("startup failure token=private-value")

    monkeypatch.setattr(desktop, "MarketDatabase", fail_database)
    monkeypatch.setattr(desktop, "RotatingFileHandler", _Handler)
    bus = SimpleNamespace(status=_Signal(), worker_finished=_Signal())
    captured: list[BaseException] = []

    class _Telemetry:
        def attach_asyncio_loop(self, _loop) -> None:
            pass

        def capture_exception(self, _source, error) -> None:
            captured.append(error)

    worker = SimpleNamespace(
        bus=bus,
        database=None,
        loop=None,
        exception_telemetry=_Telemetry(),
        _record_paper_soak_start=lambda: None,
    )
    worker._report_market_worker_failure = MethodType(
        desktop.MainWindow._report_market_worker_failure,
        worker,
    )

    desktop.MainWindow._run_market_worker(
        cast(desktop.MainWindow, worker),
        cast(desktop.BinancePublicStream, SimpleNamespace(symbols=("btcusdt",))),
        "1m",
    )

    assert len(bus.status.values) == 3
    failure_status = str(bus.status.values[-1])
    assert "Market data worker failed during startup or operation" in failure_status
    assert "startup failure" in failure_status
    assert "private-value" not in failure_status
    assert "Retry the feed" in failure_status
    assert len(bus.worker_finished.values) == 1
    assert log_messages
    assert "RuntimeError" in log_messages[0]
    assert "private-value" not in log_messages[0]
    assert len(captured) == 1
    assert "private-value" in str(captured[0])


def test_news_ingestion_starts_while_market_history_is_loading(monkeypatch, tmp_path):
    events: list[str] = []
    news_started = asyncio.Event()

    class _Stream:
        def __init__(self) -> None:
            self.stop_event = asyncio.Event()
            self.symbols = ("btcusdt",)

        def bind_loop(self) -> None:
            pass

        def seed_history(self, _symbol, _candles) -> None:
            pass

        async def run(self) -> None:
            self.stop_event.set()

    class _MarketDatabase:
        def __init__(self, _path) -> None:
            pass

        def get_candles(self, _symbol, _interval, *, limit):
            return []

        def upsert_many(self, _symbol, _interval, _candles) -> None:
            pass

        def close(self) -> None:
            pass

    class _IntelligenceStore:
        def __init__(self, _path) -> None:
            pass

        def append(self, _event) -> bool:
            return False

        def close(self) -> None:
            pass

    article = SimpleNamespace(as_evidence_event=lambda: object())

    class _Feeds:
        FEEDS: ClassVar[dict[str, object]] = {"test source": object()}

        def health(self, _source):
            return SimpleNamespace(available=True)

        async def fetch(self, _source):
            events.append("news")
            news_started.set()
            return [article]

    async def fetch_initial(label, _fetch, _stop_event, _on_status, *_callbacks):
        if label.endswith("history"):
            events.append("history")
            await asyncio.wait_for(news_started.wait(), timeout=1)
            events.append("history-complete")
            return []
        return {"lastPrice": "1"}

    monkeypatch.setattr(desktop, "SUPPORTED_SYMBOLS", ("BTCUSDT",))
    monkeypatch.setattr(desktop, "SUPPORTED_INTERVALS", ("1m",))
    monkeypatch.setattr(desktop, "MarketDatabase", _MarketDatabase)
    monkeypatch.setattr(desktop, "IntelligenceStore", _IntelligenceStore)
    monkeypatch.setattr(desktop, "RSSNewsConnector", _Feeds)
    monkeypatch.setattr(desktop, "_fetch_initial_with_retry", fetch_initial)
    monkeypatch.setattr(desktop, "user_data_root", lambda: tmp_path)

    bus = SimpleNamespace(
        status=_Signal(),
        rate_limit_state=_Signal(),
        market_event=_Signal(),
        history=SimpleNamespace(emit=lambda *_values: None),
        news=_Signal(),
        worker_finished=_Signal(),
    )
    worker = SimpleNamespace(
        bus=bus,
        database=None,
        loop=None,
        exception_telemetry=SimpleNamespace(attach_asyncio_loop=lambda _loop: None),
        _record_paper_soak_start=lambda: None,
        _capture_runtime_exception=lambda *_args: None,
        _report_market_worker_failure=lambda context, error: events.append(
            f"failure:{context}:{type(error).__name__}:{error}"
        ),
    )

    desktop.MainWindow._run_market_worker(
        cast(desktop.MainWindow, worker),
        cast(desktop.BinancePublicStream, _Stream()),
        "1m",
    )

    assert events.index("news") < events.index("history-complete")
    assert not any(event.startswith("failure:") for event in events), events
    assert bus.news.values == [[article]]
    assert len(bus.worker_finished.values) == 1


def test_news_display_deduplicates_replayed_feed_articles(monkeypatch):
    class _Table:
        def __init__(self) -> None:
            self.rows: list[list[str | None]] = []

        def rowCount(self) -> int:
            return len(self.rows)

        def insertRow(self, index: int) -> None:
            self.rows.insert(index, [None] * 5)

        def setItem(self, row: int, column: int, value: str) -> None:
            self.rows[row][column] = value

        def removeRow(self, row: int) -> None:
            self.rows.pop(row)

    class _EmptyState:
        def setVisible(self, _visible: bool) -> None:
            pass

    article = NewsArticle(
        source="Cointelegraph",
        tier=SourceTier.NEWS,
        headline="Example headline",
        url="https://cointelegraph.com/news/example",
        published_at=datetime.now(UTC),
        retrieved_at=datetime.now(UTC),
        category="Market",
    )
    window = SimpleNamespace(
        news_table=_Table(),
        news_empty=_EmptyState(),
        macro_events=SimpleNamespace(append=lambda _text: None),
        _displayed_news_ids=set(),
        _news_display_order=[],
        record_intelligence_event=lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(desktop, "QTableWidgetItem", lambda value: value)

    desktop.MainWindow.update_news(window, [article, article])
    desktop.MainWindow.update_news(window, [article])

    assert window.news_table.rowCount() == 1
    assert window.news_table.rows[0][3] == article.headline


def test_shutdown_waits_for_writers_before_closing_intelligence_and_telemetry():
    events: list[str] = []

    class _Telemetry:
        armed = True

        def watch_future(self, _future, *, source):
            if not self.armed:
                raise RuntimeError("Future exception telemetry is not armed")
            events.append(f"watch:{source}")

        def close(self):
            events.append("telemetry-close")
            self.armed = False

    class _IntelligenceWriter:
        def close_async(self):
            assert "market-close" in events
            assert "execution-close" in events
            assert telemetry.armed
            events.append("intelligence-close")
            future = Future()
            future.set_result(None)
            return future

    def completed_future() -> Future[None]:
        future: Future[None] = Future()
        future.set_result(None)
        return future

    telemetry = _Telemetry()
    window = SimpleNamespace(
        exception_telemetry=telemetry,
        intelligence_store=_IntelligenceWriter(),
        bus=SimpleNamespace(
            shutdown_finished=SimpleNamespace(
                emit=lambda errors: events.append(f"finished:{errors}")
            )
        ),
    )

    events.extend(("market-close", "execution-close"))
    desktop.MainWindow._finish_persistence_shutdown(
        window,
        completed_future(),
        completed_future(),
    )

    assert events.index("market-close") < events.index("intelligence-close")
    assert events.index("execution-close") < events.index("intelligence-close")
    assert events.index("intelligence-close") < events.index("telemetry-close")
    assert events[-1] == "finished:[]"
    assert telemetry.armed is False


def test_paper_recovery_failure_replaces_loading_with_retryable_error():
    class _Text:
        def __init__(self) -> None:
            self.value = ""
            self.visible = False

        def setText(self, value: str) -> None:
            self.value = value

        def setVisible(self, value: bool) -> None:
            self.visible = value

    class _Card:
        def __init__(self) -> None:
            self.value = _Text()
            self.hint_label = _Text()

    class _Button:
        enabled = False

        def setEnabled(self, value: bool) -> None:
            self.enabled = value

    statuses: list[str] = []
    worker = SimpleNamespace(
        _closing=False,
        execution_initialized=True,
        readiness_status=_Text(),
        balance=_Card(),
        paper_overview=_Card(),
        paper_available=_Card(),
        paper_daily_pnl=_Card(),
        paper_positions_empty=_Text(),
        paper_orders_empty=_Text(),
        paper_history_empty=_Text(),
        operator_positions_empty=_Text(),
        paper_recovery_status=_Text(),
        retry_paper_recovery_button=_Button(),
        set_status=statuses.append,
    )
    worker._show_paper_recovery_error = MethodType(
        desktop.MainWindow._show_paper_recovery_error,
        worker,
    )
    failed_recovery = Future()
    failed_recovery.set_exception(RuntimeError("ledger unavailable"))

    desktop.MainWindow.handle_execution_initialized(worker, failed_recovery)

    assert worker.execution_initialized is False
    assert worker.retry_paper_recovery_button.enabled is True
    assert "Paper ledger recovery failed (RuntimeError)" in worker.paper_recovery_status.value
    assert all(
        card.value.value == "Unavailable"
        for card in (
            worker.balance,
            worker.paper_overview,
            worker.paper_available,
            worker.paper_daily_pnl,
        )
    )
    assert all(
        "Paper ledger recovery failed (RuntimeError)" in label.value
        for label in (
            worker.paper_positions_empty,
            worker.paper_orders_empty,
            worker.paper_history_empty,
            worker.operator_positions_empty,
        )
    )
    assert all(
        label.visible
        for label in (
            worker.paper_positions_empty,
            worker.paper_orders_empty,
            worker.paper_history_empty,
            worker.operator_positions_empty,
        )
    )
    assert statuses


def test_market_ui_updates_are_coalesced_until_one_flush(monkeypatch):
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    refreshes: list[None] = []
    window = SimpleNamespace(
        _closing=False,
        _market_ui_flush_pending=False,
        market_ui_flush_timer=QTimer(),
        refresh_market_watch=lambda: refreshes.append(None),
    )
    window.market_ui_flush_timer.setSingleShot(True)
    window.market_ui_flush_timer.setInterval(desktop.MARKET_UI_BATCH_INTERVAL_MS)

    desktop.MainWindow.schedule_market_ui_update(window)
    desktop.MainWindow.schedule_market_ui_update(window)

    assert window._market_ui_flush_pending is True
    assert window.market_ui_flush_timer.isActive()
    assert refreshes == []
    desktop.MainWindow.flush_market_ui_updates(window)
    window.market_ui_flush_timer.stop()

    assert window._market_ui_flush_pending is False
    assert refreshes == [None]


def test_monitor_alert_rows_are_capped(monkeypatch):
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QLabel, QTableWidget, QTextEdit

    QApplication.instance() or QApplication([])
    monkeypatch.setattr(desktop, "MONITOR_ALERT_RETENTION", 3)
    window = SimpleNamespace(
        activity=QTextEdit(),
        monitor_alerts_table=QTableWidget(0, 5),
        monitor_alerts_empty=QLabel(),
    )
    now = datetime.now(UTC)

    for index in range(5):
        desktop.MainWindow.handle_monitor_alert(
            window,
            MonitorAlert(
                alert_id=f"alert-{index}",
                correlation_id=f"correlation-{index}",
                code=MonitorAlertCode.STALE_FEED,
                severity=AlertSeverity.WARNING,
                timestamp_ms=index,
                timestamp_utc=now,
                symbol="BTCUSDT",
                message=f"alert {index}",
                details={},
            ),
        )

    assert window.monitor_alerts_table.rowCount() == 3
    assert window.monitor_alerts_table.item(0, 4).text() == "alert 2"
