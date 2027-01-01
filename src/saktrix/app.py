from __future__ import annotations

import asyncio
import logging
import math
import sqlite3
import sys
import threading
import time
import traceback
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from logging.handlers import RotatingFileHandler
from typing import TypeVar
from uuid import uuid4

import httpx
from PySide6.QtCore import QObject, QPoint, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QCloseEvent,
    QColor,
    QFont,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPalette,
    QPen,
    QShortcut,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .database import (
    MarketDatabase,
    MarketFeedHealthWriter,
    MarketFeedState,
)
from .exception_telemetry import ExceptionTelemetry
from .execution import (
    BinanceSpotTestnetConfig,
    ExecutionConfig,
    OrderRiskContext,
    PreTradeRiskGuard,
    RiskPreview,
)
from .execution.binance_spot_testnet import (
    BinanceSpotTestnetCredentials,
    BinanceSpotTestnetReadClient,
)
from .execution.ledger import StoredExecutionOrder
from .execution.worker import ExecutionLedgerWriter
from .indicators import atr, ema, rsi, volume_average, vwap
from .intelligence.agents import RESEARCH_AGENTS
from .intelligence.audit import AuditEvent
from .intelligence.connectors.binance_public import BinancePublicConnector
from .intelligence.connectors.coinglass import provider_health as coinglass_health
from .intelligence.connectors.cryptoquant import provider_health as cryptoquant_health
from .intelligence.connectors.glassnode import provider_health as glassnode_health
from .intelligence.connectors.macro import MacroFeedConnector
from .intelligence.connectors.nansen import provider_health as nansen_health
from .intelligence.connectors.news import RSSNewsConnector
from .intelligence.decision import (
    ContradictionDetector,
    EvidenceVerifier,
    OpportunityCandidate,
    OpportunityRanker,
    RankedOpportunity,
    TradeBrief,
    TradeBriefBuilder,
)
from .intelligence.evidence import EvidenceItem, redact_text
from .intelligence.fusion.evidence_engine import EvidenceEngine
from .intelligence.fusion_graph import (
    LOCKED_MODE_PROFILES,
    DecisionPacket,
    FusionCandidate,
    FusionGraph,
    FusionMode,
)
from .intelligence.ingestion.config import ProviderAvailabilityStatus
from .intelligence.ingestion.scheduler import AsyncJobScheduler
from .intelligence.live_evidence import (
    MARKET_DIRECTION_SOURCE,
    SPOT_FLOW_SOURCE,
    build_market_direction_evidence,
    build_spot_flow_evidence,
)
from .intelligence.models import EvidenceEvent, NewsArticle, ProviderHealth
from .intelligence.orderflow.depth_analyzer import DepthSnapshot, analyze_depth
from .intelligence.orderflow.trade_analyzer import (
    TradeFlowWindow,
    parse_aggregate_trade,
)
from .intelligence.persistence import IntelligenceStore, IntelligenceStoreWriter
from .market_data import (
    SUPPORTED_INTERVALS,
    SUPPORTED_SYMBOLS,
    BinancePublicStream,
    Candle,
    CandleStore,
    await_or_stop,
    calculate_spread,
    fetch_24h_ticker,
    fetch_history_paginated,
    liquidity_class,
    spot_base_asset,
)
from .market_universe import (
    SpotUniverseMarket,
    SpotUniversePolicy,
    SpotUniverseSnapshot,
    fetch_spot_universe,
)
from .monitor import (
    MonitorAlert,
    MonitoredPosition,
    MonitorPolicy,
    MonitorState,
    TradeMonitor,
)
from .operator_view import (
    OperatorViewState,
    audit_table_row,
    decision_packet_text,
    opportunity_table_row,
    trade_brief_text,
)
from .paper import PaperPortfolio
from .paper.fee_engine import FeeSchedule
from .readiness import (
    CheckStatus,
    ReadinessReport,
    fetch_binance_server_time_ms,
    validate_readiness,
)
from .secret_store import (
    SecretNotFoundError,
    SecretStoreError,
    WindowsCredentialStore,
)
from .strategy.audit_logger import log_decision
from .strategy.configuration import StrategyConfig
from .strategy.explanations import explain
from .strategy.features import build_market_features
from .strategy.models import StrategyDecision
from .strategy.regime import classify_regime
from .strategy.risk import assess_risk
from .strategy.signal_engine import evaluate_signals
from .strategy.signals import MarketSignal
from .user_data import (
    migrate_legacy_user_data,
    user_data_root,
)

THEME_TOKENS = {
    "dark": {
        "background": "#0b1220",
        "foreground": "#e4edf8",
        "card": "#121e31",
        "border": "#263750",
        "muted": "#91a4bd",
        "button": "#1a2b43",
        "button_hover": "#263e5d",
        "input": "#0e192a",
        "header": "#19283e",
        "header_text": "#a9bad0",
        "accent": "#70dcb2",
        "focus": "#58a6ff",
        "selection": "#244f49",
    },
    "light": {
        "background": "#f3f6fa",
        "foreground": "#172336",
        "card": "#ffffff",
        "border": "#d5deea",
        "muted": "#55667c",
        "button": "#e5ecf5",
        "button_hover": "#d8e3f1",
        "input": "#ffffff",
        "header": "#e7eef7",
        "header_text": "#34465e",
        "accent": "#08744d",
        "focus": "#005fcc",
        "selection": "#cde7dc",
    },
}
UI_SPACING = {"page": 16, "panel": 12, "control": 8}
UI_FONT_FAMILY = "Segoe UI"
UI_FONT_SIZE_PX = 13
UI_BRAND_SIZE_PX = 25
_QSETTINGS_NO_ERROR = QSettings.Status.NoError


def build_theme_stylesheet(theme: str) -> str:
    try:
        tokens = THEME_TOKENS[theme]
    except KeyError as exc:
        raise ValueError(f"Unknown SAKTRIX theme: {theme}") from exc
    return f"""
QWidget{{background:{tokens['background']};color:{tokens['foreground']};font-family:'{UI_FONT_FAMILY}';font-size:{UI_FONT_SIZE_PX}px}}
QLabel{{background:transparent}}
QFrame#card{{background:{tokens['card']};border:1px solid {tokens['border']};border-radius:12px}}
QLabel#muted{{color:{tokens['muted']}}}
QLabel#brand{{font-size:{UI_BRAND_SIZE_PX}px;font-weight:800;letter-spacing:2px}}
QLabel#cardValue{{font-size:20px;font-weight:600;color:{tokens['foreground']}}}
QLabel#safetyBadge{{color:{tokens['accent']};background:{tokens['selection']};padding:9px;border-radius:7px;font-weight:700}}
QPushButton{{background:{tokens['button']};border:1px solid {tokens['border']};padding:8px 11px;border-radius:8px}}
QPushButton:hover{{background:{tokens['button_hover']}}}
QPushButton:focus,QComboBox:focus,QLineEdit:focus,QCheckBox:focus,QTableWidget:focus,QTextEdit:focus{{border:2px solid {tokens['focus']}}}
QComboBox,QLineEdit{{background:{tokens['input']};border:1px solid {tokens['border']};padding:7px;border-radius:6px}}
QTableWidget{{background:{tokens['input']};alternate-background-color:{tokens['card']};gridline-color:{tokens['border']};border:0;selection-background-color:{tokens['selection']}}}
QHeaderView::section{{background:{tokens['header']};color:{tokens['header_text']};padding:7px;border:0}}
QTextEdit{{background:{tokens['input']};border:1px solid {tokens['border']};border-radius:8px}}
QTabBar::tab{{background:{tokens['button']};padding:8px 12px;border:1px solid {tokens['border']}}}
QTabBar::tab:selected{{background:{tokens['selection']}}}
QSplitter::handle{{background:{tokens['border']}}}
QSplitter::handle:horizontal{{width:7px}}
CandleChart{{background:{tokens['input']};border-radius:8px}}
"""


STYLE = build_theme_stylesheet("dark")

MARKET_UI_BATCH_INTERVAL_MS = 100
MONITOR_ALERT_RETENTION = 500
ACTIVITY_RETENTION_BLOCKS = 500
MACRO_RETENTION_BLOCKS = 500
PAPER_HISTORY_RETENTION = 500
FUSION_HEALTH_SAMPLE_TTL_SECONDS = 60.0
logger = logging.getLogger(__name__)
T = TypeVar("T")


async def _fetch_initial_with_retry(
    label: str,
    fetch: Callable[[], Awaitable[T]],
    stop_event: asyncio.Event,
    on_status: Callable[[str], None],
    on_rate_limit: Callable[[bool | None], None] | None = None,
) -> T | None:
    for attempt in range(1, 3):
        on_status(f"Loading {label} (attempt {attempt}/2)...")
        try:
            result = await await_or_stop(fetch(), stop_event)
            if on_rate_limit is not None:
                on_rate_limit(False)
            return result
        except httpx.HTTPStatusError as exc:
            if on_rate_limit is not None:
                on_rate_limit(
                    True if exc.response.status_code in {418, 429} else None
                )
            if attempt == 2:
                raise
            on_status(
                f"{label} request failed ({_exception_summary(exc)}); retrying once."
            )
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=0.5)
                return None
            except TimeoutError:
                continue
        except httpx.HTTPError as exc:
            if on_rate_limit is not None:
                on_rate_limit(None)
            if attempt == 2:
                raise
            on_status(
                f"{label} request failed ({_exception_summary(exc)}); retrying once."
            )
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=0.5)
                return None
            except TimeoutError:
                continue
    return None


def _exception_summary(error: BaseException) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        category = f"HTTP {error.response.status_code}"
    else:
        category = type(error).__name__
    detail = " ".join(redact_text(str(error)).split())
    return f"{category}: {detail[:180]}" if detail else category


def _estimate_clock_drift_ms(
    server_time_ms: int,
    request_started_ms: int,
    request_finished_ms: int,
) -> int | None:
    if (
        request_finished_ms < request_started_ms
        or request_started_ms < 0
        or server_time_ms < 0
    ):
        return None
    return server_time_ms - ((request_started_ms + request_finished_ms) // 2)


def _ema20_extension_pct(
    price: Decimal | None,
    indicators: Mapping[str, str],
) -> Decimal | None:
    """Return signed observed-price deviation from the signal's EMA20 snapshot."""
    raw_ema = indicators.get("ema20")
    if price is None or raw_ema is None or not price.is_finite() or price <= 0:
        return None
    try:
        ema20 = Decimal(raw_ema)
    except (ArithmeticError, TypeError, ValueError):
        return None
    if not ema20.is_finite() or ema20 <= 0:
        return None
    try:
        extension = (price - ema20) / ema20 * Decimal(100)
    except ArithmeticError:
        return None
    return extension if extension.is_finite() else None


class Bus(QObject):
    candle = Signal(str, str, object)
    status = Signal(str)
    market_event = Signal(object)
    market_signal = Signal(object)
    monitor_state = Signal(object)
    monitor_alert = Signal(object)
    execution_initialized = Signal(object)
    readiness_result = Signal(object, str)
    testnet_connection_result = Signal(object, str)
    spot_universe_result = Signal(object, str)
    clock_drift = Signal(object)
    rate_limit_state = Signal(object)
    evidence_loaded = Signal(object)
    audit_loaded = Signal(object)
    history = Signal(str, str, list)
    news = Signal(list)
    worker_finished = Signal()
    shutdown_finished = Signal(object)


class Card(QFrame):
    def __init__(self, title: str, value: str, hint: str = "") -> None:
        super().__init__()
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 12, 15, 12)
        layout.addWidget(QLabel(title).setObjectName("muted") if False else QLabel(title))
        self.value = QLabel(value)
        self.value.setObjectName("cardValue")
        layout.addWidget(self.value)
        self.hint_label = QLabel(hint)
        self.hint_label.setObjectName("muted")
        layout.addWidget(self.hint_label)


class CandleChart(QWidget):
    crosshair_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.candles: list[Candle] = []
        self.visible_start = 0
        self.visible_end = 0
        self.crosshair_index: int | None = None
        self.drag_origin: QPoint | None = None
        self.drag_start = 0
        self.show_ema20 = True
        self.show_ema50 = True
        self.show_ema200 = False
        self.show_vwap = True
        self.setMinimumHeight(330)
        self.setMouseTracking(True)
        self.setAccessibleName("Candlestick chart")
        self.setAccessibleDescription(
            "Interactive market chart. Use the mouse wheel to zoom and drag to pan."
        )

    def set_candles(self, candles: list[Candle]) -> None:
        self.candles = candles[-500:]
        if self.visible_end == 0:
            self.reset_view()
        self.update()

    def reset_view(self) -> None:
        self.visible_start = 0
        self.visible_end = len(self.candles)

    def set_indicator_visibility(self, name: str, visible: bool) -> None:
        setattr(self, f"show_{name}", visible)
        self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self.candles:
            return
        count = max(10, self.visible_end - self.visible_start)
        center = (self.visible_start + self.visible_end) // 2
        count = max(10, int(count * 0.8)) if event.angleDelta().y() > 0 else min(len(self.candles), int(count * 1.25))
        start = max(0, center - count // 2)
        end = min(len(self.candles), start + count)
        start = max(0, end - count)
        self.visible_start, self.visible_end = start, end
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_origin = event.position().toPoint()
            self.drag_start = self.visible_start

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self.candles:
            return
        left, right = 58, 18
        chart_width = max(1, self.width() - left - right)
        visible = self.candles[self.visible_start:self.visible_end]
        if visible:
            x = min(max(event.position().x(), left), self.width() - right)
            index = int((x - left) / chart_width * len(visible))
            self.crosshair_index = min(len(visible) - 1, max(0, index))
            self.crosshair_changed.emit(visible[self.crosshair_index])
        if self.drag_origin is not None:
            dx = event.position().x() - self.drag_origin.x()
            count = max(1, self.visible_end - self.visible_start)
            delta = int(-dx / max(1, self.width() - left - right) * count)
            start = max(0, min(len(self.candles) - count, self.drag_start + delta))
            self.visible_start, self.visible_end = start, start + count
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self.drag_origin = None

    def paintEvent(self, event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width, height = self.width(), self.height()
        palette = self.palette()
        painter.fillRect(self.rect(), palette.color(QPalette.ColorRole.Window))
        left, right, top = 58, 18, 20
        volume_height = int(height * 0.15)
        chart_bottom = height - 34 - volume_height
        chart_width = max(1, width - left - right)
        chart_height = max(1, chart_bottom - top)
        painter.setPen(QPen(palette.color(QPalette.ColorRole.Mid), 1))
        for index in range(5):
            y = top + index * chart_height / 4
            painter.drawLine(left, int(y), width - right, int(y))
        if not self.candles:
            painter.setPen(palette.color(QPalette.ColorRole.Text))
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter,
                "Loading Binance market history...\nLive candles will appear when connected.",
            )
            painter.end()
            return
        visible = self.candles[self.visible_start:self.visible_end]
        if not visible:
            visible = self.candles
        low = min(candle.low for candle in visible)
        high = max(candle.high for candle in visible)
        padding = (high - low) * 0.08 if high > low else max(high * 0.001, 0.01)
        low -= padding
        high += padding

        def y_position(value: float) -> float:
            return top + (high - value) / (high - low) * chart_height

        painter.setFont(QFont("Segoe UI", 8))
        painter.setPen(palette.color(QPalette.ColorRole.Text))
        for index in range(5):
            value = high - index * (high - low) / 4
            painter.drawText(2, int(top + index * chart_height / 4 + 4), f"{value:,.2f}")
        count = len(visible)
        slot = chart_width / max(count, 1)
        body = max(3, min(13, slot * 0.62))
        maximum_volume = max((candle.volume for candle in visible), default=1)
        for index, candle in enumerate(visible):
            x = left + (index + 0.5) * slot
            rising = candle.close >= candle.open
            color = QColor("#35c99a" if rising else "#f06b78")
            painter.setPen(QPen(color, 1.2))
            painter.drawLine(int(x), int(y_position(candle.high)), int(x), int(y_position(candle.low)))
            open_y, close_y = y_position(candle.open), y_position(candle.close)
            painter.setBrush(QBrush(color))
            painter.drawRect(int(x - body / 2), int(min(open_y, close_y)), int(body), max(2, int(abs(close_y - open_y))))
            volume_y = height - 34 - volume_height
            volume_h = int(candle.volume / maximum_volume * volume_height)
            painter.setBrush(QBrush(QColor("#246e61" if rising else "#7a3e49")))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRect(int(x - body / 2), volume_y + volume_height - volume_h, int(body), volume_h)
        closes = [candle.close for candle in visible]
        highs = [candle.high for candle in visible]
        lows = [candle.low for candle in visible]
        volumes = [candle.volume for candle in visible]
        for name, values, color_name in (
            ("ema20", ema(closes, 20), "#58a6ff"),
            ("ema50", ema(closes, 50), "#c084fc"),
            ("ema200", ema(closes, 200), "#f5b642"),
        ):
            if getattr(self, f"show_{name}") and len(values) == len(visible):
                painter.setPen(QPen(QColor(color_name), 1.5))
                for index in range(1, len(values)):
                    x1 = left + (index - 0.5) * slot
                    x2 = left + (index + 0.5) * slot
                    painter.drawLine(int(x1), int(y_position(values[index - 1])), int(x2), int(y_position(values[index])))
        if self.show_vwap:
            values = vwap(highs, lows, closes, volumes)
            painter.setPen(QPen(QColor("#f4d35e"), 1.5))
            for index in range(1, len(values)):
                x1 = left + (index - 0.5) * slot
                x2 = left + (index + 0.5) * slot
                painter.drawLine(int(x1), int(y_position(values[index - 1])), int(x2), int(y_position(values[index])))
        if self.crosshair_index is not None:
            x = left + (self.crosshair_index + 0.5) * slot
            painter.setPen(
                QPen(
                    palette.color(QPalette.ColorRole.Mid),
                    1,
                    Qt.PenStyle.DashLine,
                )
            )
            painter.drawLine(int(x), top, int(x), height - 34)
        painter.setPen(QPen(QColor("#35c99a"), 1))
        painter.drawLine(left, int(y_position(visible[-1].close)), width - right,
                         int(y_position(visible[-1].close)))
        painter.setPen(palette.color(QPalette.ColorRole.Text))
        first_time = datetime.fromtimestamp(visible[0].open_time / 1000, UTC).strftime("%m-%d %H:%M")
        last_time = datetime.fromtimestamp(visible[-1].open_time / 1000, UTC).strftime("%m-%d %H:%M")
        painter.drawText(left, height - 9, first_time)
        painter.drawText(width - right - 90, height - 9, last_time)
        painter.end()


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.settings = QSettings("Sakhakot Digital Labs", "SAKTRIX")
        requested_theme = str(
            self.settings.value("appearance/theme", "dark")
        ).casefold()
        self.theme = requested_theme if requested_theme in THEME_TOKENS else "dark"
        self.setWindowTitle("SAKTRIX · Algorithmic Trading Intelligence")
        self.setAccessibleName("SAKTRIX paper trading research workstation")
        self.resize(1480, 920)
        self.setMinimumSize(1120, 720)
        self.bus = Bus()
        self.bus.candle.connect(self.update_candle)
        self.bus.status.connect(self.set_status)
        self.bus.market_event.connect(self.update_market_event)
        self.bus.history.connect(self.update_history)
        self.bus.news.connect(self.update_news)
        self.bus.market_signal.connect(self.handle_market_signal)
        self.bus.monitor_state.connect(self.handle_monitor_state)
        self.bus.monitor_alert.connect(self.handle_monitor_alert)
        self.bus.execution_initialized.connect(self.handle_execution_initialized)
        self.bus.readiness_result.connect(self.handle_readiness_result)
        self.bus.testnet_connection_result.connect(
            self.handle_testnet_connection_result
        )
        self.bus.spot_universe_result.connect(self.handle_spot_universe_result)
        self.bus.clock_drift.connect(self.update_clock_drift)
        self.bus.rate_limit_state.connect(self.update_rate_limit_state)
        self.bus.evidence_loaded.connect(self.handle_evidence_loaded)
        self.bus.audit_loaded.connect(self.handle_audit_loaded)
        self.bus.worker_finished.connect(self.handle_worker_finished)
        self.bus.shutdown_finished.connect(self.handle_shutdown_finished)
        self.store = CandleStore(limit=500)
        self.database: MarketDatabase | None = None
        self.database_closed = False
        self.latest: dict[str, Candle] = {}
        self.tickers: dict[str, dict[str, object]] = {}
        self.market_symbols: tuple[str, ...] = SUPPORTED_SYMBOLS
        self.selected_symbol = (
            "BTCUSDT" if "BTCUSDT" in self.market_symbols else self.market_symbols[0]
        )
        self.spot_universe_markets: dict[str, SpotUniverseMarket] = {}
        self.spot_universe_ranks: dict[str, int] = {}
        self.spot_universe_policy = SpotUniversePolicy()
        self._spot_universe_refresh_running = False
        self._spot_universe_future: Future[SpotUniverseSnapshot] | None = None
        self.selected_interval = "15m"
        self.last_event_wall: float | None = None
        self.last_latency_ms = 0.0
        self.stream: BinancePublicStream | None = None
        self.worker: threading.Thread | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self._restart_stream_after_stop = False
        self._closing = False
        self._shutdown_started = False
        self._shutdown_complete = False
        self.market_signals: dict[str, MarketSignal] = {}
        self._market_decisions: dict[str, StrategyDecision] = {}
        self._ranked_opportunities: dict[str, RankedOpportunity] = {}
        self._trade_briefs: dict[str, TradeBrief] = {}
        self._decision_packets: dict[str, DecisionPacket] = {}
        self._opportunity_row_ids: list[str] = []
        self.execution_config = ExecutionConfig.from_env()
        self._testnet_connection_running = False
        self._testnet_connection_future: Future[None] | None = None
        self._soak_session_id = uuid4().hex
        self._soak_started = False
        self._clock_drift_ms: int | None = None
        self._clock_drift_observed_monotonic: float | None = None
        self._rate_limited: bool | None = None
        self._rate_limit_observed_monotonic: float | None = None
        self.exception_telemetry: ExceptionTelemetry
        self.portfolio: PaperPortfolio | None = None
        self.trade_flow = TradeFlowWindow(window_seconds=300)
        self.depth_snapshots: dict[str, tuple[DepthSnapshot, float]] = {}
        self.evidence_engine = EvidenceEngine()
        data_root = user_data_root()
        self.intelligence_store = IntelligenceStoreWriter(
            data_root / "data" / "saktrix-intelligence.db",
            on_error=lambda exc: self.bus.status.emit(
                f"Intelligence journal write failed ({type(exc).__name__})"
            )
        )
        self.exception_telemetry = ExceptionTelemetry(
            self.intelligence_store.append_audit,
            correlation_id=self._soak_session_id,
        )
        self.exception_telemetry.install_global_hooks()
        self.exception_telemetry.arm_future_capture()
        self.execution_writer = ExecutionLedgerWriter(
            data_root / "data" / "execution.db",
            audit_callback=self._append_audit_event,
            on_error=lambda exc: self._capture_runtime_exception(
                "execution-ledger-writer", exc
            ),
        )
        self.market_health_writer = MarketFeedHealthWriter(
            data_root / "data" / "saktrix-market.db",
            on_error=lambda exc: self._capture_runtime_exception(
                "market-health-writer", exc
            ),
        )
        self._persistence_ready = False
        self.execution_orders: tuple[StoredExecutionOrder, ...] = ()
        self.execution_initialized = False
        self.runtime_armed = False
        self._readiness_running = False
        self._readiness_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="saktrix-readiness",
        )
        self._paper_recovery_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="saktrix-paper-recovery",
        )
        self._paper_recovery_future: Future[
            tuple[PaperPortfolio, tuple[StoredExecutionOrder, ...]]
        ] | None = None
        self._evidence_items: tuple[EvidenceItem, ...] = ()
        self._seen_evidence_ids: set[str] = set()
        self._displayed_news_ids: set[str] = set()
        self._news_display_order: list[str] = []
        self._evidence_loaded_once = False
        self._evidence_refresh_pending = False
        self._audit_refresh_pending = False
        self._daily_peak_equity = Decimal(0)
        self._monitor_utc_day = datetime.now(UTC).date()
        self.evidence_verifier = EvidenceVerifier()
        self.contradiction_detector = ContradictionDetector()
        self.opportunity_ranker = OpportunityRanker()
        self.trade_brief_builder = TradeBriefBuilder()
        self.fusion_graph = FusionGraph(
            audit=self._append_audit_event,
            verifier=self.evidence_verifier,
            contradiction_detector=self.contradiction_detector,
        )
        self.monitor = TradeMonitor(
            MonitorPolicy.from_env(
                maximum_daily_loss=self.execution_config.maximum_daily_loss,
            ),
            on_alert=self.bus.monitor_alert.emit,
            on_state=self.bus.monitor_state.emit,
            audit=self._append_audit_event,
            on_error=lambda exc: self._capture_runtime_exception(
                "paper-monitor", exc
            ),
        )
        self.latest_intelligence_events: dict[
            tuple[str, str, tuple[str, ...]], EvidenceEvent
        ] = {}
        self.persisted_evidence_ids: dict[str, datetime] = {}
        self.last_orderflow_render = 0.0

        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(
            UI_SPACING["page"],
            UI_SPACING["page"],
            UI_SPACING["page"],
            UI_SPACING["page"],
        )
        layout.setSpacing(UI_SPACING["panel"])
        header = QHBoxLayout()
        brand = QLabel("SAKTRIX")
        brand.setObjectName("brand")
        header.addWidget(brand)
        subtitle = QLabel("ALGORITHMIC TRADING INTELLIGENCE")
        subtitle.setObjectName("muted")
        header.addWidget(subtitle)
        header.addStretch()
        mode = QLabel("● PUBLIC DATA · PAPER TRADING ONLY")
        mode.setObjectName("safetyBadge")
        mode.setAccessibleName("Public data and paper trading only")
        header.addWidget(mode)
        self.execution_badge = QLabel("PAPER ONLY / LIVE LOCKED")
        self.execution_badge.setObjectName("safetyBadge")
        self.execution_badge.setAccessibleName("Execution mode: paper only, live locked")
        header.addWidget(self.execution_badge)
        self.retry_market_button = QPushButton("Retry market data")
        self.retry_market_button.setVisible(False)
        self.retry_market_button.setAccessibleDescription(
            "Restart the public market-data worker after an unexpected worker failure."
        )
        self.retry_market_button.clicked.connect(self.retry_market_feed)
        header.addWidget(self.retry_market_button)
        layout.addLayout(header)

        metrics = QHBoxLayout()
        self.balance = Card("PAPER STARTING BALANCE", "Recovering...", "Loading local paper ledger")
        self.pnl = Card("PAPER PROFIT / LOSS", "0.00 USDT", "No simulated trades")
        self.positions = Card("OPEN POSITIONS", "0", "Long-only spot")
        self.feed = Card("MARKET CONNECTION", "Connecting...", "Public Binance data")
        for card in (self.balance, self.pnl, self.positions, self.feed):
            metrics.addWidget(card)
        layout.addLayout(metrics)

        tabs = QTabWidget()
        tabs.setAccessibleName("Main navigation")
        self.main_tabs = tabs
        layout.addWidget(tabs, 1)

        home = QWidget()
        home_layout = QHBoxLayout(home)
        home_left = QVBoxLayout()
        overview = QFrame()
        overview.setObjectName("card")
        overview_layout = QVBoxLayout(overview)
        chart_header = QHBoxLayout()
        chart_header.addWidget(QLabel("MARKET OVERVIEW"))
        chart_header.addStretch()
        self.chartpair = QComboBox()
        self.chartpair.addItems([
            symbol.replace("USDT", " / USDT") for symbol in self.market_symbols
        ])
        self.chartpair.setAccessibleName("Chart asset")
        self.chartpair.currentIndexChanged.connect(self.select_chart_pair)
        self.chartinterval = QComboBox()
        self.chartinterval.addItems(["1 minute", "15 minutes", "1 hour", "4 hours"])
        self.chartinterval.setCurrentIndex(1)
        self.chartinterval.setAccessibleName("Chart timeframe")
        self.chartinterval.currentIndexChanged.connect(self.select_interval)
        chart_header.addWidget(self.chartpair)
        chart_header.addWidget(self.chartinterval)
        self.reset_chart = QPushButton("Reset chart")
        self.reset_chart.setAccessibleName("Reset chart zoom and pan")
        self.reset_chart.clicked.connect(self.reset_charts)
        chart_header.addWidget(self.reset_chart)
        self.mode_selector = QComboBox()
        self.mode_selector.addItems(["Simple mode", "Professional mode"])
        self.mode_selector.setAccessibleName("Interface density")
        self.mode_selector.currentIndexChanged.connect(self.select_ui_mode)
        chart_header.addWidget(self.mode_selector)
        self.chartview = CandleChart()
        indicator_controls = QHBoxLayout()
        self.ema20_control = QCheckBox("EMA 20")
        self.ema20_control.setChecked(True)
        self.ema20_control.setToolTip("EMA 20 follows recent price trend.")
        self.ema50_control = QCheckBox("EMA 50")
        self.ema50_control.setChecked(True)
        self.ema50_control.setToolTip("EMA 50 shows the medium-term trend.")
        self.ema200_control = QCheckBox("EMA 200")
        self.ema200_control.setToolTip("EMA 200 shows the longer-term trend.")
        self.vwap_control = QCheckBox("VWAP")
        self.vwap_control.setChecked(True)
        self.vwap_control.setToolTip("VWAP is volume-weighted average price.")
        for control in (self.ema20_control, self.ema50_control, self.ema200_control, self.vwap_control):
            control.toggled.connect(self.sync_indicator_controls)
            indicator_controls.addWidget(control)
        indicator_controls.addStretch()
        self.crosshair_label = QLabel("Crosshair: move over the chart")
        self.crosshair_label.setObjectName("muted")
        indicator_controls.addWidget(self.crosshair_label)
        self.chartnote = QLabel("Loading 15-minute historical candles...")
        self.chartnote.setObjectName("muted")
        overview_layout.addLayout(chart_header)
        overview_layout.addLayout(indicator_controls)
        overview_layout.addWidget(self.chartview, 1)
        overview_layout.addWidget(self.chartnote)
        home_left.addWidget(overview, 3)

        watch = QFrame()
        watch.setObjectName("card")
        watch_layout = QVBoxLayout(watch)
        watch_layout.addWidget(QLabel("MARKET WATCH"))
        self.table = QTableWidget(len(self.market_symbols), 5)
        self.table.setAccessibleName("Market watch")
        self.table.setAccessibleDescription(
            "Current public observations for the active market universe."
        )
        self.table.setHorizontalHeaderLabels(["PAIR", "LAST PRICE", "CHANGE", "SPREAD", "DATA"])
        self.table.horizontalHeader().setStretchLastSection(True)
        for row, symbol in enumerate(self.market_symbols):
            self.table.setItem(row, 0, QTableWidgetItem(symbol.replace("USDT", " / USDT")))
        watch_layout.addWidget(self.table)
        home_left.addWidget(watch, 2)

        home_right = QVBoxLayout()
        self.market_card = Card("CURRENT MARKET CONDITION", "Insufficient data", "Waiting for candles")
        home_right.addWidget(self.market_card)
        home_right.addWidget(Card("SAFETY CHECK", "Orders are OFF", "No live trading endpoint exists"))
        self.activity = QTextEdit()
        self.activity.setReadOnly(True)
        self.activity.setMaximumHeight(180)
        self.activity.document().setMaximumBlockCount(ACTIVITY_RETENTION_BLOCKS)
        self.activity.setPlainText("SAKTRIX started in public-data and paper-trading mode.")
        home_right.addWidget(self.activity)
        self.home_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.home_splitter.setObjectName("homePanelSplitter")
        self.home_splitter.setAccessibleName("Resizable home panels")
        self.home_splitter.setChildrenCollapsible(False)
        home_left_panel = QWidget()
        home_left_panel.setLayout(home_left)
        home_right_panel = QWidget()
        home_right_panel.setLayout(home_right)
        self.home_splitter.addWidget(home_left_panel)
        self.home_splitter.addWidget(home_right_panel)
        self.home_splitter.setStretchFactor(0, 3)
        self.home_splitter.setStretchFactor(1, 1)
        self.home_splitter.setSizes([900, 300])
        home_layout.addWidget(self.home_splitter)
        tabs.addTab(home, "Home")

        markets = QWidget()
        markets_layout = QVBoxLayout(markets)
        market_header = QHBoxLayout()
        market_header.addWidget(QLabel("BINANCE SPOT MARKETS"))
        market_header.addStretch()
        self.refresh_universe_button = QPushButton("Refresh filtered top 10")
        self.refresh_universe_button.setAccessibleDescription(
            "Manually discover active, liquid USDT Spot markets with at least 30 days of verified daily history."
        )
        self.refresh_universe_button.clicked.connect(self.refresh_spot_market_universe)
        market_header.addWidget(self.refresh_universe_button)
        markets_layout.addLayout(market_header)
        self.spot_universe_status = QLabel(
            "Default BTC/ETH watchlist · listing age not verified"
        )
        self.spot_universe_status.setObjectName("muted")
        markets_layout.addWidget(self.spot_universe_status)
        self.markets_table = QTableWidget(len(self.market_symbols), 11)
        self.markets_table.setHorizontalHeaderLabels(
            ["SYMBOL", "LAST", "24H CHANGE", "BID", "ASK", "SPREAD", "SPREAD %",
             "24H QUOTE VOLUME", "LIQUIDITY", "LISTING CHECK", "RANK"]
        )
        self.markets_table.horizontalHeader().setSectionResizeMode(
            7, QHeaderView.ResizeMode.ResizeToContents
        )
        self.markets_table.horizontalHeader().setStretchLastSection(True)
        markets_layout.addWidget(self.markets_table)
        tabs.addTab(markets, "Markets")

        strategy = QWidget()
        strategy_layout = QVBoxLayout(strategy)
        strategy_layout.addWidget(QLabel("STRATEGY INTELLIGENCE"))
        self.strategy_status = QTextEdit()
        self.strategy_status.setReadOnly(True)
        self.strategy_status.setPlainText(
            "Waiting for enough completed candles for deterministic research analysis."
        )
        strategy_layout.addWidget(self.strategy_status)
        strategy_layout.addStretch()
        tabs.addTab(strategy, "Strategy")

        paper_trading = QWidget()
        paper_layout = QVBoxLayout(paper_trading)
        paper_layout.addWidget(QLabel("PROFESSIONAL PAPER TRADING"))
        paper_pages = QTabWidget()
        self.paper_overview = Card("SIMULATED EQUITY", "Recovering...", "Loading local paper ledger")
        overview_page = QWidget()
        overview_layout = QVBoxLayout(overview_page)
        overview_layout.addWidget(self.paper_overview)
        self.paper_available = Card(
            "Available USDT",
            "Recovering...",
            "Capital currently available for paper entries",
        )
        self.paper_daily_pnl = Card(
            "Daily P&L",
            "Recovering...",
            "Realized paper trading only · UTC day",
        )
        overview_layout.addWidget(self.paper_available)
        overview_layout.addWidget(self.paper_daily_pnl)
        overview_layout.addWidget(Card("Risk status", "Protected", "Deterministic limits are enforced"))
        overview_layout.addStretch()
        paper_pages.addTab(overview_page, "Overview")

        self.paper_positions = QTableWidget(0, 7)
        self.paper_positions.setAccessibleName("Paper open positions")
        self.paper_positions.setHorizontalHeaderLabels(
            ["PAIR", "QUANTITY", "ENTRY", "CURRENT", "STOP", "TARGET", "UNREALIZED P&L"]
        )
        positions_page = QWidget()
        positions_layout = QVBoxLayout(positions_page)
        self.paper_positions_empty = QLabel("No paper positions are currently open.")
        self.paper_positions_empty.setObjectName("muted")
        positions_layout.addWidget(self.paper_positions_empty)
        positions_layout.addWidget(self.paper_positions)
        paper_pages.addTab(positions_page, "Positions")

        self.paper_orders = QTableWidget(0, 8)
        self.paper_orders.setAccessibleName("Paper orders")
        self.paper_orders.setHorizontalHeaderLabels(
            ["ORDER ID", "SYMBOL", "TYPE", "REQUESTED", "FILLED", "REMAINING", "AVERAGE", "STATUS"]
        )
        orders_page = QWidget()
        orders_layout = QVBoxLayout(orders_page)
        self.paper_orders_empty = QLabel("No paper orders have been created.")
        self.paper_orders_empty.setObjectName("muted")
        orders_layout.addWidget(self.paper_orders_empty)
        orders_layout.addWidget(self.paper_orders)
        paper_pages.addTab(orders_page, "Orders")

        self.paper_history = QTableWidget(0, 5)
        self.paper_history.setAccessibleName("Paper trade history")
        self.paper_history.setHorizontalHeaderLabels(["TRADE", "PAIR", "QUANTITY", "EXIT", "RESULT"])
        history_page = QWidget()
        history_layout = QVBoxLayout(history_page)
        self.paper_history_empty = QLabel("No paper trades have been recorded.")
        self.paper_history_empty.setObjectName("muted")
        history_layout.addWidget(self.paper_history_empty)
        history_layout.addWidget(self.paper_history)
        paper_pages.addTab(history_page, "Trade History")

        performance_page = QWidget()
        performance_layout = QVBoxLayout(performance_page)
        performance_layout.addWidget(Card("Performance", "No completed trades", "Simulated results only"))
        performance_layout.addWidget(Card("Equity curve", "1.00 USDT", "Complete when paper trades are recorded"))
        performance_layout.addWidget(Card("Risk-adjusted metrics", "Unavailable", "Insufficient completed trade history"))
        performance_layout.addStretch()
        paper_pages.addTab(performance_page, "Performance")

        risk_page = QWidget()
        risk_layout = QVBoxLayout(risk_page)
        risk_layout.addWidget(Card("Maximum trade risk", "0.50%", "Of current paper equity"))
        risk_layout.addWidget(Card("Maximum daily drawdown", "2.50%", "Activates paper kill switch"))
        risk_layout.addWidget(Card("Minimum reserve", "40%", "Of paper equity"))
        risk_layout.addWidget(Card("Kill switch", "Inactive", "No live trading capability"))
        risk_layout.addStretch()
        paper_pages.addTab(risk_page, "Risk Monitor")
        paper_layout.addWidget(paper_pages)
        recovery_controls = QHBoxLayout()
        self.paper_recovery_status = QLabel(
            "Recovering local paper ledger and reconciling execution history..."
        )
        self.paper_recovery_status.setObjectName("muted")
        self.retry_paper_recovery_button = QPushButton("Retry recovery")
        self.retry_paper_recovery_button.setEnabled(False)
        self.retry_paper_recovery_button.setAccessibleDescription(
            "Retry loading and reconciling the local paper ledger."
        )
        self.retry_paper_recovery_button.clicked.connect(self.start_paper_recovery)
        recovery_controls.addWidget(self.paper_recovery_status, 1)
        recovery_controls.addWidget(self.retry_paper_recovery_button)
        paper_layout.addLayout(recovery_controls)
        tabs.addTab(paper_trading, "Paper Trading")

        charts = QWidget()
        charts_layout = QVBoxLayout(charts)
        charts_layout.addWidget(QLabel("CHARTS"))
        self.detail_chart = CandleChart()
        self.detail_chart.crosshair_changed.connect(self.update_crosshair)
        self.chartview.crosshair_changed.connect(self.update_crosshair)
        charts_layout.addWidget(self.detail_chart, 1)
        indicator_panels = QHBoxLayout()
        self.rsi_panel = Card("RSI 14", "Waiting for data", "Momentum; not a buy or sell instruction")
        self.atr_panel = Card("ATR 14", "Waiting for data", "Typical recent price movement")
        self.volume_panel = Card("Volume average", "Waiting for data", "Recent traded volume")
        indicator_panels.addWidget(self.rsi_panel)
        indicator_panels.addWidget(self.atr_panel)
        indicator_panels.addWidget(self.volume_panel)
        charts_layout.addLayout(indicator_panels)
        tabs.addTab(charts, "Charts")

        learn = QWidget()
        learn_layout = QVBoxLayout(learn)
        learn_layout.addWidget(QLabel("LEARN THE MARKET"))
        lessons = [
            ("What is Bitcoin?", "A digital asset whose value is recorded on a public blockchain."),
            ("What is Spot trading?", "Buying or selling an asset for immediate ownership. SAKTRIX is long-only."),
            ("What is a candlestick?", "A picture of open, high, low, and close prices during one time period."),
            ("What is an EMA?", "An Exponential Moving Average: it tracks trend while giving recent prices more weight."),
            ("What is RSI?", "A momentum score from 0 to 100 that helps describe how strongly price is moving."),
            ("What is a stop loss?", "A planned exit that limits how much a trade can lose."),
            ("What is risk?", "The chance of losing some or all of a planned investment."),
            ("What are trading fees?", "Exchange and network costs that reduce a paper or real trade result."),
        ]
        for title, text in lessons:
            card = Card(title, text)
            learn_layout.addWidget(card)
        learn_layout.addStretch()
        tabs.addTab(learn, "Learn")

        settings = QWidget()
        settings_layout = QVBoxLayout(settings)
        settings_layout.addWidget(QLabel("MARKET DATA AND SAFETY"))
        settings_layout.addWidget(Card("Market data", "Binance public REST and WebSocket", "No API credentials"))
        settings_layout.addWidget(Card("Paper trading", "Enabled", "1.00 USDT starting balance"))
        settings_layout.addWidget(Card("Live trading", "Permanently disabled", "No order endpoint exists"))
        settings_layout.addWidget(
            Card(
                "Binance Spot Testnet",
                "Read-only connection",
                "Account and order-status reads only; order placement is unavailable",
            )
        )
        saved_testnet_read_enabled = self.settings.value(
            "execution/binance_spot_testnet_read_enabled",
            False,
        )
        self.testnet_read_enabled = QCheckBox(
            "Enable Binance Spot Testnet read-only access"
        )
        self.testnet_read_enabled.setAccessibleName(
            "Enable Binance Spot Testnet read-only access"
        )
        self.testnet_read_enabled.setAccessibleDescription(
            "Enables explicitly requested read-only account checks against the fixed "
            "Binance Spot Testnet endpoint. It does not enable order placement."
        )
        self.testnet_read_enabled.setChecked(
            saved_testnet_read_enabled is True
            or str(saved_testnet_read_enabled).strip().casefold()
            in {"true", "1"}
        )
        self.testnet_read_enabled.toggled.connect(
            self.set_testnet_read_enabled
        )
        settings_layout.addWidget(self.testnet_read_enabled)
        settings_layout.addWidget(
            QLabel(
                "Use credentials created for Binance Spot Testnet only. Credentials are "
                "stored in Windows Credential Manager, not in app settings or plaintext files."
            )
        )
        self.testnet_api_key_input = QLineEdit()
        self.testnet_api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.testnet_api_key_input.setPlaceholderText("Binance Spot Testnet API key")
        self.testnet_api_key_input.setAccessibleName(
            "Binance Spot Testnet API key"
        )
        settings_layout.addWidget(self.testnet_api_key_input)
        self.testnet_api_secret_input = QLineEdit()
        self.testnet_api_secret_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.testnet_api_secret_input.setPlaceholderText(
            "Binance Spot Testnet API secret"
        )
        self.testnet_api_secret_input.setAccessibleName(
            "Binance Spot Testnet API secret"
        )
        settings_layout.addWidget(self.testnet_api_secret_input)
        testnet_buttons = QHBoxLayout()
        self.testnet_save_credentials_button = QPushButton(
            "Save / replace credentials"
        )
        self.testnet_save_credentials_button.clicked.connect(
            self.save_binance_spot_testnet_credentials
        )
        self.testnet_remove_credentials_button = QPushButton(
            "Remove stored credentials"
        )
        self.testnet_remove_credentials_button.clicked.connect(
            self.remove_binance_spot_testnet_credentials
        )
        self.testnet_connect_button = QPushButton("Check Testnet connection")
        self.testnet_connect_button.setEnabled(
            self.testnet_read_enabled.isChecked()
        )
        self.testnet_connect_button.clicked.connect(
            self.connect_binance_spot_testnet
        )
        testnet_buttons.addWidget(self.testnet_save_credentials_button)
        testnet_buttons.addWidget(self.testnet_remove_credentials_button)
        testnet_buttons.addWidget(self.testnet_connect_button)
        settings_layout.addLayout(testnet_buttons)
        self.testnet_connection_status = QLabel(
            "Read-only Testnet access is enabled; no connection has been requested."
            if self.testnet_read_enabled.isChecked()
            else "Testnet read access is disabled. No order actions are available."
        )
        self.testnet_connection_status.setObjectName("muted")
        self.testnet_connection_status.setAccessibleName(
            "Spot Testnet connection status"
        )
        settings_layout.addWidget(self.testnet_connection_status)
        settings_layout.addWidget(Card("Risk entry", "Blocked when feed is stale or slow", "Maximum event latency: 1,500 ms"))
        settings_layout.addWidget(Card("Appearance", "Dark and light", "Keyboard-accessible themes"))
        settings_layout.addWidget(QLabel("Color theme"))
        self.theme_selector = QComboBox()
        self.theme_selector.addItems(["Dark", "Light"])
        self.theme_selector.setCurrentText(self.theme.title())
        self.theme_selector.setAccessibleName("Color theme")
        self.theme_selector.setAccessibleDescription(
            "Choose a dark or light application color theme."
        )
        self.theme_selector.currentTextChanged.connect(
            lambda value: self.apply_theme(value.casefold())
        )
        settings_layout.addWidget(self.theme_selector)
        settings_layout.addStretch()
        tabs.addTab(settings, "Settings")

        intelligence = QWidget()
        intelligence_layout = QVBoxLayout(intelligence)
        intelligence_layout.addWidget(QLabel("GLOBAL INTELLIGENCE · PUBLIC RESEARCH ONLY"))
        intelligence_pages = QTabWidget()

        overview_page = QWidget()
        overview_layout = QVBoxLayout(overview_page)
        overview_layout.addWidget(QLabel(
            "Evidence is source-linked and descriptive. Research alignment is not a probability "
            "of profit, and this section cannot change risk limits or submit orders."
        ))
        self.provider_status = QTextEdit()
        self.provider_status.setReadOnly(True)
        self.provider_status.setMaximumHeight(220)
        self.provider_status.setPlainText("Checking configured public and optional data sources...")
        overview_layout.addWidget(self.provider_status)
        self.intelligence_summary = QTextEdit()
        self.intelligence_summary.setReadOnly(True)
        self.intelligence_summary.setPlainText(
            "Market direction: unavailable pending validated evidence.\n"
            "Whale activity: unavailable; no on-chain provider is connected.\n"
            "Spot buying pressure: waiting for actual Binance aggregate trades.\n"
            "Liquidity: waiting for a Binance public depth snapshot.\n"
            "News risk and macro context: waiting for permitted RSS feeds.\n"
            "Overall research alignment: insufficient evidence."
        )
        overview_layout.addWidget(self.intelligence_summary, 1)
        intelligence_pages.addTab(overview_page, "Overview")

        whale_page = QWidget()
        whale_layout = QVBoxLayout(whale_page)
        whale_layout.addWidget(QLabel(
            "Unavailable: no on-chain provider adapter or verified wallet-label source is configured. "
            "No whale transfers or intentions are inferred."
        ))
        intelligence_pages.addTab(whale_page, "Whale Monitor")

        flows_page = QWidget()
        flows_layout = QVBoxLayout(flows_page)
        flows_layout.addWidget(QLabel(
            "Unavailable: exchange deposits/withdrawals require timestamped, source-attributed BTC/ETH "
            "on-chain transfer data. Transfers alone do not prove a sale or purchase."
        ))
        intelligence_pages.addTab(flows_page, "Exchange Flows")

        orderflow_page = QWidget()
        orderflow_layout = QVBoxLayout(orderflow_page)
        orderflow_layout.addWidget(QLabel(
            "Executed volume uses Binance aggregate trades. Displayed order-book depth is a separate "
            "top-20 snapshot; it is not executed volume or evidence of spoofing."
        ))
        self.orderflow_summary = QTextEdit()
        self.orderflow_summary.setReadOnly(True)
        self.orderflow_summary.setPlainText("Waiting for Binance public Spot trades and depth.")
        orderflow_layout.addWidget(self.orderflow_summary, 1)
        intelligence_pages.addTab(orderflow_page, "Spot Order Flow")

        news_page = QWidget()
        news_layout = QVBoxLayout(news_page)
        news_layout.addWidget(QLabel(
            "Headline and publication time are retained with the original source URL. "
            "Syndicated duplicates are marked; summaries are not independent evidence."
        ))
        self.news_table = QTableWidget(0, 5)
        self.news_table.setHorizontalHeaderLabels(["PUBLISHED UTC", "SOURCE", "CLASSIFICATION", "HEADLINE", "ORIGINAL URL"])
        self.news_table.horizontalHeader().setStretchLastSection(True)
        self.news_empty = QLabel("Loading configured RSS feeds...")
        self.news_empty.setObjectName("muted")
        news_layout.addWidget(self.news_empty)
        news_layout.addWidget(self.news_table)
        intelligence_pages.addTab(news_page, "Global News")

        macro_page = QWidget()
        macro_layout = QVBoxLayout(macro_page)
        macro_layout.addWidget(QLabel(
            "Federal Reserve publications are sourced from its published RSS feed. "
            "Headlines are not an economic calendar and do not establish market impact."
        ))
        self.macro_events = QTextEdit()
        self.macro_events.setReadOnly(True)
        self.macro_events.document().setMaximumBlockCount(MACRO_RETENTION_BLOCKS)
        self.macro_events.setPlainText("Waiting for Federal Reserve RSS.")
        macro_layout.addWidget(self.macro_events, 1)
        intelligence_pages.addTab(macro_page, "Macro Events")

        opportunity_page = QWidget()
        opportunity_layout = QVBoxLayout(opportunity_page)
        opportunity_layout.addWidget(QLabel(
            "No ranked opportunities are published until current price, strategy confirmation, "
            "source evidence, freshness, transaction-cost estimates, and deterministic risk approval "
            "are all available. Whale activity alone cannot qualify an opportunity."
        ))
        self.opportunity_summary = QTextEdit()
        self.opportunity_summary.setReadOnly(True)
        self.opportunity_summary.setPlainText(
            "Scanner status: no qualified candidate.\n"
            "Existing deterministic Strategy and Risk sections remain separate and unchanged."
        )
        opportunity_layout.addWidget(self.opportunity_summary, 1)
        intelligence_pages.addTab(opportunity_page, "Opportunity Scanner")

        intelligence_layout.addWidget(intelligence_pages, 1)
        tabs.addTab(intelligence, "Global Intelligence")

        execution_page = QWidget()
        execution_layout = QVBoxLayout(execution_page)
        execution_health = QHBoxLayout()
        self.execution_feed_health = QLabel("Feed age: unavailable")
        self.execution_feed_health.setAccessibleName("Market feed age")
        self.execution_circuit_state = QLabel("Circuit breaker: UNKNOWN")
        self.execution_circuit_state.setAccessibleName("Paper risk circuit breaker state")
        self.execution_pause_state = QLabel("MONITORING · Starting paper monitor")
        self.execution_pause_state.setAccessibleName("Paper monitor state")
        self.execution_protection_policy = QLabel("Trailing stop: disabled; time stop: disabled")
        for label in (
            self.execution_feed_health,
            self.execution_circuit_state,
            self.execution_pause_state,
            self.execution_protection_policy,
        ):
            label.setObjectName("muted")
            execution_health.addWidget(label)
        execution_health.addStretch()
        self.pause_monitor_button = QPushButton("Pause paper monitoring")
        self.pause_monitor_button.setAccessibleDescription(
            "Pause paper monitoring and record an operator reason."
        )
        self.pause_monitor_button.clicked.connect(self.pause_paper_monitor)
        self.resume_monitor_button = QPushButton("Acknowledge / resume")
        self.resume_monitor_button.setAccessibleDescription(
            "Acknowledge alerts and request paper monitoring resume."
        )
        self.resume_monitor_button.clicked.connect(self.resume_paper_monitor)
        self.readiness_button = QPushButton("Run dry-run readiness")
        self.readiness_button.setAccessibleDescription(
            "Run fail-closed readiness checks without placing orders."
        )
        self.readiness_button.setEnabled(False)
        self.readiness_button.clicked.connect(self.run_readiness_check)
        execution_health.addWidget(self.pause_monitor_button)
        execution_health.addWidget(self.resume_monitor_button)
        execution_health.addWidget(self.readiness_button)
        execution_layout.addLayout(execution_health)
        self.readiness_status = QLabel("Readiness not checked; live execution is unavailable.")
        self.readiness_status.setObjectName("muted")
        self.readiness_status.setAccessibleName("Dry-run readiness result")
        execution_layout.addWidget(self.readiness_status)

        execution_pages = QTabWidget()
        opportunities_page = QWidget()
        opportunities_layout = QVBoxLayout(opportunities_page)
        opportunities_layout.addWidget(QLabel(
            "Advisory ranking only. Signals do not submit orders; unavailable providers contribute no evidence."
        ))
        self.opportunities_table = QTableWidget(0, 5)
        self.opportunities_table.setAccessibleName("Ranked advisory opportunities")
        self.opportunities_table.setHorizontalHeaderLabels(
            ["ASSET", "TIMEFRAME", "DIRECTION", "SCORE", "STATUS"]
        )
        self.opportunities_table.horizontalHeader().setStretchLastSection(True)
        self.opportunities_table.cellClicked.connect(self.select_opportunity_brief)
        self.opportunities_empty = QLabel(
            "No ranked opportunities are currently available."
        )
        self.opportunities_empty.setObjectName("muted")
        opportunities_layout.addWidget(self.opportunities_empty)
        opportunities_layout.addWidget(self.opportunities_table, 1)
        self.trade_brief_inspector = QTextEdit()
        self.trade_brief_inspector.setReadOnly(True)
        self.trade_brief_inspector.setMaximumHeight(240)
        self.trade_brief_inspector.setPlainText("Select a ranked opportunity to inspect its TradeBrief.")
        opportunities_layout.addWidget(self.trade_brief_inspector)
        execution_pages.addTab(opportunities_page, "Ranked opportunities")

        positions_page = QWidget()
        positions_layout = QVBoxLayout(positions_page)
        self.operator_positions = QTableWidget(0, 6)
        self.operator_positions.setHorizontalHeaderLabels(
            ["ASSET", "QUANTITY", "ENTRY", "CURRENT", "STOP", "TARGET"]
        )
        self.operator_positions_empty = QLabel(
            "No paper positions are currently open."
        )
        self.operator_positions_empty.setObjectName("muted")
        positions_layout.addWidget(self.operator_positions_empty)
        positions_layout.addWidget(self.operator_positions)
        execution_pages.addTab(positions_page, "Open positions")

        alerts_page = QWidget()
        alerts_layout = QVBoxLayout(alerts_page)
        self.monitor_alerts_table = QTableWidget(0, 5)
        self.monitor_alerts_table.setAccessibleName("Paper monitor alerts")
        self.monitor_alerts_table.setHorizontalHeaderLabels(
            ["UTC", "SEVERITY", "CODE", "ASSET", "ALERT"]
        )
        self.monitor_alerts_empty = QLabel("No monitor alerts have been recorded.")
        self.monitor_alerts_empty.setObjectName("muted")
        alerts_layout.addWidget(self.monitor_alerts_empty)
        alerts_layout.addWidget(self.monitor_alerts_table)
        execution_pages.addTab(alerts_page, "Monitor alerts")

        audit_page = QWidget()
        audit_layout = QVBoxLayout(audit_page)
        self.audit_log_table = QTableWidget(0, 4)
        self.audit_log_table.setAccessibleName("Append-only audit events")
        self.audit_log_table.setHorizontalHeaderLabels(
            ["UTC", "EVENT", "CORRELATION ID", "DETAILS"]
        )
        self.audit_empty = QLabel("Loading recent audit events...")
        self.audit_empty.setObjectName("muted")
        audit_layout.addWidget(self.audit_empty)
        audit_layout.addWidget(self.audit_log_table)
        execution_pages.addTab(audit_page, "Append-only audit")
        execution_layout.addWidget(execution_pages, 1)
        tabs.addTab(execution_page, "Execution Monitor")

        self.statusBar().showMessage("Loading historical candles...")
        self.refresh_provider_status()
        self.intelligence_refresh_timer = QTimer(self)
        self.intelligence_refresh_timer.setInterval(1000)
        self.intelligence_refresh_timer.timeout.connect(self.refresh_intelligence_overview)
        self.intelligence_refresh_timer.start()
        self.audit_refresh_timer = QTimer(self)
        self.audit_refresh_timer.setInterval(2000)
        self.audit_refresh_timer.timeout.connect(self.refresh_audit_log)
        self.audit_refresh_timer.start()
        self.market_ui_flush_timer = QTimer(self)
        self.market_ui_flush_timer.setSingleShot(True)
        self.market_ui_flush_timer.setInterval(MARKET_UI_BATCH_INTERVAL_MS)
        self.market_ui_flush_timer.timeout.connect(self.flush_market_ui_updates)
        self._market_ui_flush_pending = False
        self.refresh_intelligence_overview()
        self.start_paper_recovery()

        self._restore_ui_state()
        self._register_shortcuts()
        self.apply_theme(self.theme)

    def apply_theme(self, theme: str) -> None:
        if theme not in THEME_TOKENS:
            raise ValueError(f"Unknown SAKTRIX theme: {theme}")
        self.theme = theme
        if self.theme_selector.currentText().casefold() != theme:
            self.theme_selector.blockSignals(True)
            self.theme_selector.setCurrentText(theme.title())
            self.theme_selector.blockSignals(False)
        self.setStyleSheet(build_theme_stylesheet(theme))
        for chart in (self.chartview, self.detail_chart):
            chart.update()
        self.settings.setValue("appearance/theme", theme)

    def set_testnet_read_enabled(self, enabled: bool) -> None:
        self.settings.setValue(
            "execution/binance_spot_testnet_read_enabled",
            enabled,
        )
        self.testnet_connect_button.setEnabled(
            enabled and not self._testnet_connection_running and not self._closing
        )
        if not enabled:
            self.testnet_connection_status.setText(
                "Testnet read access is disabled. No order actions are available."
            )
        else:
            self.testnet_connection_status.setText(
                "Read-only Testnet access is enabled. Connect only to verify account access."
            )

    def save_binance_spot_testnet_credentials(self) -> None:
        api_key = self.testnet_api_key_input.text()
        api_secret = self.testnet_api_secret_input.text()
        try:
            BinanceSpotTestnetCredentials.save_to_windows_store(
                WindowsCredentialStore(),
                api_key=api_key,
                api_secret=api_secret,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            self.testnet_connection_status.setText(
                "Credentials were not saved. Check the entered values and Windows "
                f"Credential Manager ({type(exc).__name__})."
            )
            return
        self.testnet_api_key_input.clear()
        self.testnet_api_secret_input.clear()
        self.testnet_connection_status.setText(
            "Testnet credentials saved to Windows Credential Manager; app fields cleared."
        )

    def remove_binance_spot_testnet_credentials(self) -> None:
        try:
            BinanceSpotTestnetCredentials.delete_from_windows_store(
                WindowsCredentialStore()
            )
        except SecretNotFoundError:
            self.testnet_connection_status.setText(
                "No Binance Spot Testnet credentials were stored."
            )
            return
        except (OSError, RuntimeError, ValueError) as exc:
            self.testnet_connection_status.setText(
                "Stored credentials could not be removed "
                f"({type(exc).__name__})."
            )
            return
        self.testnet_connection_status.setText(
            "Stored Binance Spot Testnet credentials were removed."
        )

    def connect_binance_spot_testnet(self) -> None:
        if self._closing or self._testnet_connection_running:
            return
        if not self.testnet_read_enabled.isChecked():
            self.testnet_connection_status.setText(
                "Enable read-only Testnet access before requesting a connection check."
            )
            return
        try:
            credentials = BinanceSpotTestnetCredentials.from_windows_store()
        except (SecretNotFoundError, OSError, RuntimeError, ValueError) as exc:
            self.testnet_connection_status.setText(
                "Testnet credentials could not be loaded "
                f"({type(exc).__name__}). Save Testnet credentials first."
            )
            return

        self._testnet_connection_running = True
        self.testnet_connect_button.setEnabled(False)
        self.testnet_connection_status.setText(
            "Checking the signed, read-only Binance Spot Testnet account endpoint..."
        )
        execution_config = self.execution_config
        armed = self.runtime_armed

        def check_testnet_account() -> None:
            async def read_account() -> None:
                async with BinanceSpotTestnetReadClient(
                    config=BinanceSpotTestnetConfig(enabled=True),
                    execution_config=execution_config,
                    credentials=credentials,
                    armed=armed,
                ) as client:
                    account = await client.account()
                if not isinstance(account.get("balances"), list):
                    raise TypeError(
                        "Binance Spot Testnet account response has no balances list."
                    )

            asyncio.run(read_account())

        try:
            future = self._readiness_executor.submit(check_testnet_account)
        except RuntimeError as exc:
            self._testnet_connection_running = False
            self._testnet_connection_future = None
            self.testnet_connect_button.setEnabled(
                self.testnet_read_enabled.isChecked() and not self._closing
            )
            self.testnet_connection_status.setText(
                "Testnet connection check could not start "
                f"({type(exc).__name__})."
            )
            return

        self._testnet_connection_future = future

        def report_result(completed: Future[None]) -> None:
            try:
                completed.result()
            except CancelledError:
                self.bus.testnet_connection_result.emit(False, "CancelledError")
            except (
                httpx.HTTPError,
                OSError,
                RuntimeError,
                SecretNotFoundError,
                SecretStoreError,
                TypeError,
                ValueError,
            ) as exc:
                self.bus.testnet_connection_result.emit(False, type(exc).__name__)
            else:
                self.bus.testnet_connection_result.emit(True, "")

        future.add_done_callback(report_result)

    def handle_testnet_connection_result(
        self,
        success: object,
        detail: str,
    ) -> None:
        self._testnet_connection_running = False
        self._testnet_connection_future = None
        self.testnet_connect_button.setEnabled(
            self.testnet_read_enabled.isChecked() and not self._closing
        )
        if self._closing:
            return
        if not self.testnet_read_enabled.isChecked():
            self.testnet_connection_status.setText(
                "Testnet read access is disabled. No further requests will start."
            )
        elif success is True:
            self.testnet_connection_status.setText(
                "Authenticated Testnet account read succeeded. Order placement remains unavailable."
            )
        elif success is False:
            self.testnet_connection_status.setText(
                f"Testnet account read failed ({detail}); check the Testnet key, "
                "account-read permission, clock, and network. No order was attempted."
            )
        else:
            self.testnet_connection_status.setText(
                "Testnet connection returned an invalid status result."
            )

    def refresh_spot_market_universe(self) -> None:
        if self._closing or self._spot_universe_refresh_running:
            return
        self._spot_universe_refresh_running = True
        self.refresh_universe_button.setEnabled(False)
        self.spot_universe_status.setText(
            "Fetching exchange rules, 24-hour liquidity, spreads, and 30-day listing evidence..."
        )

        def discover() -> SpotUniverseSnapshot:
            return asyncio.run(fetch_spot_universe())

        try:
            future = self._readiness_executor.submit(discover)
        except RuntimeError as exc:
            self._spot_universe_refresh_running = False
            self.refresh_universe_button.setEnabled(not self._closing)
            self.spot_universe_status.setText(
                f"Market-universe refresh could not start ({type(exc).__name__})."
            )
            return
        self._spot_universe_future = future

        def report_result(completed: Future[SpotUniverseSnapshot]) -> None:
            try:
                snapshot = completed.result()
            except CancelledError:
                self.bus.spot_universe_result.emit(None, "CancelledError")
            except (
                httpx.HTTPError,
                OSError,
                RuntimeError,
                TypeError,
                ValueError,
            ) as exc:
                self.bus.spot_universe_result.emit(None, type(exc).__name__)
            else:
                self.bus.spot_universe_result.emit(snapshot, "")

        future.add_done_callback(report_result)

    def handle_spot_universe_result(self, value: object, detail: str) -> None:
        self._spot_universe_refresh_running = False
        self._spot_universe_future = None
        self.refresh_universe_button.setEnabled(not self._closing)
        if self._closing:
            return
        if not isinstance(value, SpotUniverseSnapshot):
            self.spot_universe_status.setText(
                f"Universe refresh failed ({detail}); the active market list was not changed."
            )
            self.set_status(
                f"Filtered-market discovery failed ({detail}); current markets remain active."
            )
            return
        if not value.markets:
            self.spot_universe_status.setText(
                "No markets met every filter; the active market list was not changed."
            )
            self.set_status(
                "Filtered-market discovery returned no eligible symbols; current markets remain active."
            )
            return

        previous_selection = self.selected_symbol
        self.market_symbols = tuple(market.symbol for market in value.markets)
        self.spot_universe_markets = {
            market.symbol: market for market in value.markets
        }
        self.spot_universe_ranks = {
            market.symbol: rank
            for rank, market in enumerate(value.markets, start=1)
        }
        self.spot_universe_policy = value.policy
        self.tickers = {
            symbol: ticker
            for symbol, ticker in self.tickers.items()
            if symbol in self.market_symbols
        }
        if previous_selection not in self.market_symbols:
            self.selected_symbol = self.market_symbols[0]

        self.chartpair.blockSignals(True)
        self.chartpair.clear()
        self.chartpair.addItems([
            symbol.replace("USDT", " / USDT") for symbol in self.market_symbols
        ])
        self.chartpair.setCurrentIndex(self.market_symbols.index(self.selected_symbol))
        self.chartpair.blockSignals(False)
        self.table.setRowCount(len(self.market_symbols))
        self.markets_table.setRowCount(len(self.market_symbols))
        self.spot_universe_status.setText(
            f"{len(self.market_symbols)} eligible markets · active Spot trading · "
            f"≥{value.policy.min_listing_days} days of daily history · "
            f"≥{value.policy.min_quote_volume:,.0f} USDT 24h volume · "
            f"≤{value.policy.max_spread_pct}% spread · ranked by 24h volume. "
            "Research universe only; not a trade signal."
        )
        self.refresh_market_watch()
        self.refresh_active_chart()
        self.refresh_strategy_intelligence(self.selected_symbol)
        self.set_status(
            f"Filtered Spot universe refreshed: {len(self.market_symbols)} eligible markets; "
            "ranking is by observed 24-hour quote volume, not predicted profitability."
        )
        if self.worker is not None and self.worker.is_alive() and self.stream is not None:
            self._restart_stream_after_stop = True
            self.stream.stop()
        else:
            self._restart_stream_after_stop = False
            self.start_stream()

    def _restore_ui_state(self) -> None:
        geometry = self.settings.value("layout/window_geometry")
        if geometry:
            self.restoreGeometry(geometry)
        window_state = self.settings.value("layout/window_state")
        if window_state:
            self.restoreState(window_state)
        splitter_state = self.settings.value("layout/home_splitter")
        if splitter_state:
            self.home_splitter.restoreState(splitter_state)
        saved_tab = self.settings.value("layout/main_tab", 0)
        selected_tab = (
            int(saved_tab)
            if isinstance(saved_tab, (str, int)) and not isinstance(saved_tab, bool)
            else 0
        )
        if 0 <= selected_tab < self.main_tabs.count():
            self.main_tabs.setCurrentIndex(selected_tab)
        screen = QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            if not available.intersects(self.frameGeometry()):
                self.move(available.topLeft())

    def _save_ui_state(self) -> None:
        self.settings.setValue("layout/window_geometry", self.saveGeometry())
        self.settings.setValue("layout/window_state", self.saveState())
        self.settings.setValue("layout/home_splitter", self.home_splitter.saveState())
        self.settings.setValue("layout/main_tab", self.main_tabs.currentIndex())
        self.settings.setValue("appearance/theme", self.theme)
        self.settings.sync()
        if self.settings.status() != _QSETTINGS_NO_ERROR:
            logger.error("Could not save SAKTRIX window layout preferences.")

    def _register_shortcuts(self) -> None:
        self._shortcuts: list[QShortcut] = []
        for number in range(1, min(9, self.main_tabs.count()) + 1):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{number}"), self)
            shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
            shortcut.activated.connect(
                lambda selected=number - 1: self.main_tabs.setCurrentIndex(selected)
            )
            self._shortcuts.append(shortcut)
        reset = QShortcut(QKeySequence("Ctrl+R"), self)
        reset.setContext(Qt.ShortcutContext.ApplicationShortcut)
        reset.activated.connect(self.reset_charts)
        self._shortcuts.append(reset)
        toggle_theme = QShortcut(QKeySequence("Ctrl+Shift+T"), self)
        toggle_theme.setContext(Qt.ShortcutContext.ApplicationShortcut)
        toggle_theme.activated.connect(
            lambda: self.apply_theme("light" if self.theme == "dark" else "dark")
        )
        self._shortcuts.append(toggle_theme)

    def refresh_provider_status(self) -> None:
        rss = RSSNewsConnector()
        macro_feed = MacroFeedConnector(rss)
        checks = [
            BinancePublicConnector().health,
            macro_feed.health,
            rss.health("SEC"),
            rss.health("Cointelegraph"),
            glassnode_health(),
            cryptoquant_health(),
            nansen_health(),
            coinglass_health(),
            ProviderHealth("Reuters", False, "Unavailable: no permitted feed/API entitlement is configured."),
            ProviderHealth("CoinDesk", False, "Unavailable: no CoinDesk API key/entitlement adapter is configured."),
        ]
        rows = [
            f"{'CONNECTOR READY (not network-verified)' if item.available else 'UNAVAILABLE'} "
            f"· {item.provider} — {item.status}"
            for item in checks
        ]
        rows.extend((
            *(f"{agent.name} — {agent.limitation}" for agent in RESEARCH_AGENTS),
        ))
        self.provider_status.setPlainText("\n".join(rows))

    def _append_audit(
        self,
        event_type: str,
        correlation_id: str,
        details: dict[str, object],
    ) -> None:
        try:
            event = AuditEvent.create(
                event_type,
                correlation_id=correlation_id,
                details=details,
            )
        except (TypeError, ValueError) as exc:
            self.bus.status.emit(f"Audit event rejected ({type(exc).__name__})")
            return
        self._append_audit_event(event)

    def _append_audit_event(self, event: AuditEvent) -> Future[bool]:
        future = self.intelligence_store.append_audit(event)
        self.exception_telemetry.watch_future(
            future,
            source=f"audit:{event.event_type}",
            capture_failure=event.event_type != "unhandled_exception",
        )
        return future

    def _capture_runtime_exception(
        self,
        source: str,
        error: BaseException,
    ) -> None:
        self.exception_telemetry.capture_exception(source, error)
        self.bus.status.emit(
            f"{source.replace('-', ' ').capitalize()} failed "
            f"({_exception_summary(error)}); details recorded to local exception telemetry."
        )

    def _record_paper_soak_start(self) -> None:
        if self._soak_started or not self._persistence_ready:
            return
        telemetry_enabled = self.exception_telemetry.coverage_enabled
        event = AuditEvent.create(
            "paper_soak_started",
            correlation_id=self._soak_session_id,
            details={
                "exception_telemetry_enabled": telemetry_enabled,
                "live_gate_telemetry_enabled": (
                    not self.execution_config.live_trading_enabled
                    and not self.runtime_armed
                ),
                "live_trading_enabled": self.execution_config.live_trading_enabled,
                "runtime_armed": self.runtime_armed,
            },
        )
        self._append_audit_event(event).result(timeout=30)
        self._soak_started = True
        if not telemetry_enabled:
            self.bus.status.emit(
                "Exception telemetry coverage is incomplete; soak coverage is marked unavailable."
            )

    def start_paper_recovery(self) -> None:
        if self._closing:
            return
        if (
            self._paper_recovery_future is not None
            and not self._paper_recovery_future.done()
        ):
            return
        self.execution_initialized = False
        self.retry_paper_recovery_button.setEnabled(False)
        self.paper_recovery_status.setText(
            "Recovering local paper ledger and reconciling execution history..."
        )
        self.balance.value.setText("Recovering...")
        self.paper_overview.value.setText("Recovering...")
        self.paper_available.value.setText("Recovering...")
        self.paper_daily_pnl.value.setText("Recovering...")
        for empty_state in (
            self.paper_positions_empty,
            self.paper_orders_empty,
            self.paper_history_empty,
            self.operator_positions_empty,
        ):
            empty_state.setText("Recovering paper data...")
            empty_state.setVisible(True)
        self.statusBar().showMessage("Recovering local paper ledger...")

        def recover() -> tuple[PaperPortfolio, tuple[StoredExecutionOrder, ...]]:
            try:
                migrate_legacy_user_data()
            except BaseException as exc:
                self.exception_telemetry.capture_exception(
                    "legacy-user-data-recovery",
                    exc,
                )
                raise

            def wait_for_writer(future: Future[T], source: str) -> T:
                try:
                    return future.result(timeout=30)
                except BaseException as exc:
                    if not isinstance(exc, Exception):
                        self.exception_telemetry.capture_exception(source, exc)
                    raise

            wait_for_writer(
                self.market_health_writer.initialize(),
                "market-health-initialize",
            )
            wait_for_writer(
                self.market_health_writer.record_state(
                    MarketFeedState.DISCONNECTED,
                    session_id=self._soak_session_id,
                    reason="Paper session started; public market feed is not connected.",
                ),
                "market-health-initial-state",
            )
            try:
                portfolio = PaperPortfolio(
                    user_data_root() / "data" / "paper_ledger.jsonl"
                )
            except BaseException as exc:
                self.exception_telemetry.capture_exception(
                    "paper-ledger-replay",
                    exc,
                )
                raise
            orders = wait_for_writer(
                self.execution_writer.initialize(portfolio),
                "execution-ledger-initialize",
            )
            return portfolio, orders

        try:
            future = self._paper_recovery_executor.submit(recover)
        except RuntimeError as exc:
            self._capture_runtime_exception("paper-recovery-submit", exc)
            self._show_paper_recovery_error(
                f"Paper recovery could not start ({type(exc).__name__}); "
                "retry after resolving the error."
            )
            return
        self._paper_recovery_future = future
        future.add_done_callback(
            lambda completed: self.bus.execution_initialized.emit(completed)
        )

    def _show_paper_recovery_error(self, message: str) -> None:
        self.execution_initialized = False
        self.readiness_status.setText(f"Readiness blocked · {message}")
        for card in (
            self.balance,
            self.paper_overview,
            self.paper_available,
            self.paper_daily_pnl,
        ):
            card.value.setText("Unavailable")
            card.hint_label.setText(message)
        for empty_state in (
            self.paper_positions_empty,
            self.paper_orders_empty,
            self.paper_history_empty,
            self.operator_positions_empty,
        ):
            empty_state.setText(message)
            empty_state.setVisible(True)
        self.paper_recovery_status.setText(message)
        self.retry_paper_recovery_button.setEnabled(True)
        self.set_status(message)

    def handle_execution_initialized(self, value: object) -> None:
        if self._closing:
            return
        if not isinstance(value, Future) or not value.done():
            self._show_paper_recovery_error(
                "Paper recovery returned an invalid result; paper tools remain unavailable."
            )
            self.start_stream()
            return
        try:
            result = value.result()
        except Exception as exc:  # noqa: BLE001 - future captures arbitrary worker failures
            message = (
                f"Paper ledger recovery failed ({type(exc).__name__}); "
                "paper tools remain unavailable. Retry recovery after resolving the error."
            )
            self._show_paper_recovery_error(message)
            return
        if (
            not isinstance(result, tuple)
            or len(result) != 2
            or not isinstance(result[0], PaperPortfolio)
            or not isinstance(result[1], tuple)
            or not all(
                isinstance(order, StoredExecutionOrder) for order in result[1]
            )
        ):
            self._show_paper_recovery_error(
                "Paper recovery returned an invalid snapshot; paper tools remain unavailable."
            )
            self.start_stream()
            return
        portfolio, orders = result
        self.portfolio = portfolio
        self.execution_orders = orders
        self.execution_initialized = True
        self._persistence_ready = True
        self._daily_peak_equity = portfolio.initial_equity
        self.paper_recovery_status.setText(
            "Paper ledger recovered and execution history reconciled."
        )
        self.balance.hint_label.setText("Current simulated capital available")
        self.paper_overview.hint_label.setText("Mark-to-market simulated equity")
        self.retry_paper_recovery_button.setEnabled(False)
        self._paper_recovery_executor.shutdown(wait=False)
        self.refresh_paper_trading()
        self.monitor.start()
        self.refresh_audit_log()
        self.readiness_button.setEnabled(True)
        self.refresh_execution_orders()
        self.start_stream()

    def refresh_execution_orders(self) -> None:
        self.paper_orders.setRowCount(len(self.execution_orders))
        self.paper_orders_empty.setText("No paper orders have been created.")
        self.paper_orders_empty.setVisible(not self.execution_orders)
        for row, order in enumerate(self.execution_orders):
            requested = Decimal(str(order.payload.get("requested_quantity", "0")))
            filled = sum(
                (Decimal(str(fill.get("quantity", "0"))) for fill in order.fills),
                Decimal(0),
            )
            remaining = max(Decimal(0), requested - filled)
            average_fill = (
                sum(
                    (
                        Decimal(str(fill.get("price", "0")))
                        * Decimal(str(fill.get("quantity", "0")))
                        for fill in order.fills
                    ),
                    Decimal(0),
                ) / filled
                if filled > 0
                else None
            )
            values = (
                order.client_order_id,
                str(order.payload.get("symbol", "Unavailable")),
                str(order.payload.get("order_type", "Unavailable")),
                f"{requested:.8f}",
                f"{filled:.8f}",
                f"{remaining:.8f}",
                f"{average_fill:.8f}" if average_fill is not None else "Unavailable",
                order.state.value,
            )
            for column, text in enumerate(values):
                self.paper_orders.setItem(row, column, QTableWidgetItem(text))

    def run_readiness_check(self) -> None:
        if self._closing or self._readiness_running:
            return
        if not self.execution_initialized:
            self.readiness_status.setText(
                "Readiness blocked · execution ledger has not reconciled."
            )
            return
        portfolio = self.portfolio
        if portfolio is None:
            self.readiness_status.setText(
                "Readiness blocked · paper ledger recovery has not completed."
            )
            return
        self._readiness_running = True
        self.readiness_button.setEnabled(False)
        self.readiness_status.setText("Running fail-closed dry-run checks...")

        def validate_in_background() -> None:
            reference_time_ms: int | None = None
            reference_error = ""
            request_started_ms = int(time.time() * 1000)
            try:
                reference_time_ms = fetch_binance_server_time_ms()
                request_finished_ms = int(time.time() * 1000)
                drift_ms = _estimate_clock_drift_ms(
                    reference_time_ms,
                    request_started_ms,
                    request_finished_ms,
                )
                self.bus.clock_drift.emit(
                    (drift_ms, time.monotonic()) if drift_ms is not None else None
                )
                self.bus.rate_limit_state.emit(False)
            except httpx.HTTPStatusError as exc:
                status_code = exc.response.status_code
                self.bus.clock_drift.emit(None)
                self.bus.rate_limit_state.emit(
                    True if status_code in {418, 429} else None
                )
                reference_error = (
                    f"Public server-time check unavailable ({type(exc).__name__}); "
                    "clock readiness is unconfigured."
                )
            except (httpx.HTTPError, OSError, TypeError, ValueError) as exc:
                self.bus.clock_drift.emit(None)
                self.bus.rate_limit_state.emit(None)
                reference_error = (
                    f"Public server-time check unavailable ({type(exc).__name__}); "
                    "clock readiness is unconfigured."
                )
            future = self.execution_writer.run_on_worker(
                lambda ledger: validate_readiness(
                    execution_config=self.execution_config,
                    armed=self.runtime_armed,
                    execution_ledger=ledger,
                    portfolio=portfolio,
                    reference_time_ms=reference_time_ms,
                    local_time_ms=int(time.time() * 1000),
                    environment=None,
                    registered_adapters={},
                    second_spot_venue_registered=False,
                    second_spot_venue_healthy=False,
                )
            )
            try:
                report = future.result()
            except (OSError, RuntimeError, sqlite3.Error, TypeError, ValueError) as exc:
                self.bus.readiness_result.emit(
                    None,
                    reference_error
                    or f"Readiness validation failed ({type(exc).__name__}).",
                )
                return
            self.bus.readiness_result.emit(report, reference_error)

        try:
            readiness_future = self._readiness_executor.submit(validate_in_background)
            self.exception_telemetry.watch_future(
                readiness_future,
                source="readiness-worker",
            )
        except RuntimeError as exc:
            self._readiness_running = False
            self.readiness_button.setEnabled(True)
            self.readiness_status.setText(
                f"Readiness could not start ({type(exc).__name__})."
            )

    def update_clock_drift(self, value: object) -> None:
        if (
            isinstance(value, tuple)
            and len(value) == 2
            and (value[0] is None or isinstance(value[0], int))
            and isinstance(value[1], (int, float))
        ):
            drift_ms, observed_at = value
            self._clock_drift_ms = drift_ms
            self._clock_drift_observed_monotonic = float(observed_at)
            return
        self._clock_drift_ms = None
        self._clock_drift_observed_monotonic = None

    def update_rate_limit_state(self, value: object) -> None:
        if value is not None and not isinstance(value, bool):
            self._rate_limited = None
            self._rate_limit_observed_monotonic = None
            return
        self._rate_limited = value
        self._rate_limit_observed_monotonic = time.monotonic()
        if value is True:
            self.bus.status.emit(
                "Public market-data request was rate-limited (HTTP 418/429); fusion will fail closed."
            )

    def handle_readiness_result(self, value: object, detail: str) -> None:
        self._readiness_running = False
        self.readiness_button.setEnabled(not self._closing)
        if not isinstance(value, ReadinessReport):
            self.readiness_status.setText(
                f"DRY-RUN BLOCKED · {detail or 'readiness report unavailable'}"
            )
            return
        blocked = [
            f"{check.name}: {check.status.value}"
            for check in value.checks
            if check.status != CheckStatus.PASS
        ]
        unconfigured = [
            item.provider_id
            for item in value.providers
            if item.status != CheckStatus.PASS
        ]
        summary = (
            f"DRY-RUN {'READY' if value.ready else 'BLOCKED'} · "
            f"{len(blocked)} failed checks · "
            f"unconfigured/unhealthy providers: {', '.join(unconfigured)}"
        )
        if detail:
            summary += f" · {detail}"
        self.readiness_status.setText(summary)

    def handle_evidence_loaded(self, value: object) -> None:
        self._evidence_refresh_pending = False
        if not isinstance(value, Future) or not value.done():
            self.set_status("Evidence query returned an invalid result.")
            return
        try:
            items = value.result()
        except (OSError, RuntimeError, sqlite3.Error, TypeError, ValueError) as exc:
            self.set_status(f"Evidence query failed ({type(exc).__name__})")
            return
        if isinstance(items, list) and all(
            isinstance(item, EvidenceItem) for item in items
        ):
            self._evidence_items = tuple(items)
            item_ids = {item.id for item in items}
            if self._evidence_loaded_once:
                new_ids = item_ids - self._seen_evidence_ids
                if new_ids:
                    self._evaluate_new_evidence(new_ids)
            else:
                self._evidence_loaded_once = True
            self._seen_evidence_ids = item_ids

    def _evaluate_new_evidence(self, new_ids: set[str]) -> None:
        if not self._evidence_items:
            return
        provider_states = {
            item.provider: ProviderAvailabilityStatus.UNCONFIGURED
            for item in self._evidence_items
        }
        report = self.evidence_verifier.verify(
            self._evidence_items,
            as_of=datetime.now(UTC),
            provider_states=provider_states,
            provider_contracts={},
            source_tiers={},
        )
        contradictions = self.contradiction_detector.detect(report)
        for conflict in contradictions.conflicts:
            if new_ids.intersection(conflict.evidence_ids):
                self.monitor.notify_contradiction(
                    conflict,
                    correlation_id=f"evidence:{','.join(sorted(new_ids))[:160]}",
                )

    def refresh_audit_log(self) -> None:
        if self._closing or not self._persistence_ready:
            return
        if not self._audit_refresh_pending:
            self._audit_refresh_pending = True
            audit_future = self.intelligence_store.recent_audit_events(100)
            self.exception_telemetry.watch_future(
                audit_future,
                source="audit-log-query",
            )
            audit_future.add_done_callback(
                lambda future: self.bus.audit_loaded.emit(future)
            )
        if not self._evidence_refresh_pending:
            self._evidence_refresh_pending = True
            evidence_future = self.intelligence_store.recent_evidence(1000)
            self.exception_telemetry.watch_future(
                evidence_future,
                source="evidence-query",
            )
            evidence_future.add_done_callback(
                lambda future: self.bus.evidence_loaded.emit(future)
            )

    def handle_audit_loaded(self, value: object) -> None:
        self._audit_refresh_pending = False
        if not isinstance(value, Future) or not value.done():
            self.set_status("Audit query returned an invalid result.")
            return
        try:
            events = value.result()
        except (OSError, RuntimeError, sqlite3.Error, TypeError, ValueError) as exc:
            self.audit_empty.setText(
                f"Audit query failed ({type(exc).__name__}); retrying shortly."
            )
            self.audit_empty.setVisible(True)
            self.set_status(f"Audit log query failed ({type(exc).__name__})")
            return
        if not isinstance(events, list) or not all(
            isinstance(item, AuditEvent) for item in events
        ):
            self.set_status("Audit log returned an invalid record set.")
            return
        self.audit_log_table.setRowCount(len(events))
        self.audit_empty.setText("No audit events have been recorded.")
        self.audit_empty.setVisible(not events)
        for row, audit_event in enumerate(events):
            for column, text in enumerate(audit_table_row(audit_event)):
                self.audit_log_table.setItem(row, column, QTableWidgetItem(text))

    def handle_monitor_state(self, value: object) -> None:
        if not isinstance(value, MonitorState):
            self.set_status("Paper monitor emitted an invalid state.")
            return
        view_state = OperatorViewState.from_monitor(value)
        self.execution_badge.setText(view_state.execution_badge)
        self.execution_feed_health.setText(view_state.feed_age_text)
        self.execution_circuit_state.setText(view_state.circuit_breaker_text)
        self.execution_pause_state.setText(view_state.pause_text)
        self.execution_protection_policy.setText(view_state.protection_policy_text)
        self.feed.value.setText(
            "Stale / unavailable"
            if (
                value.feed_age_seconds is None
                or not 0
                <= value.feed_age_seconds
                <= value.stale_feed_threshold_seconds
            )
            else "Connected"
        )
        self.feed.hint_label.setText(
            view_state.pause_text if value.paused else view_state.feed_age_text
        )

    def handle_monitor_alert(self, value: object) -> None:
        if not isinstance(value, MonitorAlert):
            self.set_status("Paper monitor emitted an invalid alert.")
            return
        self.activity.append(
            f"{value.severity.value.upper()} · {value.message} · {value.timestamp_utc.isoformat()}"
        )
        row = self.monitor_alerts_table.rowCount()
        self.monitor_alerts_table.insertRow(row)
        values = (
            value.timestamp_utc.isoformat(),
            value.severity.value.upper(),
            value.code.value,
            value.symbol or "—",
            value.message,
        )
        for column, text in enumerate(values):
            self.monitor_alerts_table.setItem(row, column, QTableWidgetItem(text))
        while self.monitor_alerts_table.rowCount() > MONITOR_ALERT_RETENTION:
            self.monitor_alerts_table.removeRow(0)
        self.monitor_alerts_empty.setVisible(
            self.monitor_alerts_table.rowCount() == 0
        )
        self.monitor_alerts_table.scrollToBottom()

    def pause_paper_monitor(self) -> None:
        reason, accepted = QInputDialog.getText(
            self,
            "Pause paper monitoring",
            "Reason for operator pause:",
        )
        if accepted and reason.strip():
            self.monitor.manual_override(
                paused=True,
                operator_id="desktop-operator",
                reason=reason,
            )

    def resume_paper_monitor(self) -> None:
        reason, accepted = QInputDialog.getText(
            self,
            "Acknowledge and resume",
            "Reason for operator acknowledgement:",
        )
        if accepted and reason.strip():
            self.monitor.manual_override(
                paused=False,
                operator_id="desktop-operator",
                reason=reason,
            )

    def select_opportunity_brief(self, row: int, _column: int) -> None:
        if row < 0 or row >= len(self._opportunity_row_ids):
            return
        correlation_id = self._opportunity_row_ids[row]
        brief = self._trade_briefs.get(correlation_id)
        packet = self._decision_packets.get(correlation_id)
        if brief is not None and packet is not None:
            self.trade_brief_inspector.setPlainText(
                trade_brief_text(brief)
                + "\n\n"
                + decision_packet_text(packet)
            )

    def _publish_opportunity(
        self,
        signal: MarketSignal,
        decision: StrategyDecision,
    ) -> None:
        provider_states = {
            item.provider: ProviderAvailabilityStatus.UNCONFIGURED
            for item in self._evidence_items
        }
        verification = self.evidence_verifier.verify_for_signal(
            self._evidence_items,
            signal,
            provider_states=provider_states,
            provider_contracts={},
            source_tiers={},
        )
        contradictions = self.contradiction_detector.detect(verification)
        conflict = contradictions.for_asset(signal.asset)
        if conflict.codes:
            self.monitor.notify_contradiction(
                conflict,
                correlation_id=signal.correlation_id,
            )

        ticker = self.tickers.get(signal.asset, {})
        bid = ticker.get("bid")
        ask = ticker.get("ask")
        bid_value = float(bid) if isinstance(bid, (int, float)) else None
        ask_value = float(ask) if isinstance(ask, (int, float)) else None
        _absolute_spread, spread_pct, _mid = calculate_spread(bid_value, ask_value)
        last = ticker.get("last")
        volume = ticker.get("quote_volume")
        liquidity = liquidity_class(
            float(last) if isinstance(last, (int, float)) else None,
            float(volume) if isinstance(volume, (int, float)) else None,
            spread_pct,
        )
        liquidity_scores = {
            "Observed liquidity": Decimal(100),
            "Low observed liquidity": Decimal(25),
            "Unfavourable liquidity": Decimal(0),
            "Unavailable": Decimal(0),
        }
        candidate = OpportunityCandidate(
            signal=signal,
            strategy_edge=Decimal(decision.score.total),
            liquidity_score=liquidity_scores[liquidity],
            maximum_spread_pct=StrategyConfig().maximum_spread_pct,
        )
        ranked = self.opportunity_ranker.rank_one(
            candidate,
            verification,
            contradictions,
        )
        stop = decision.stop
        invalidation = (
            f"Close below strategy stop {stop}."
            if stop is not None
            else "No strategy stop level is available."
        )
        risk_preview, risk_context, risk_reasons, sizing_rationale = (
            self._risk_preview_for_opportunity(signal, decision)
        )
        risk_guard = (
            PreTradeRiskGuard(self.execution_config)
            if risk_preview is not None and risk_context is not None
            else None
        )
        brief = self.trade_brief_builder.build(
            ranked,
            verification,
            contradictions,
            invalidation=invalidation,
            sizing_rationale=sizing_rationale,
            risk_guard=risk_guard,
            risk_preview=risk_preview,
            risk_context=risk_context,
            risk_additional_reasons=risk_reasons,
        )
        candle = self.latest.get(signal.asset)
        ticker_event_time = ticker.get("event_time")
        raw_feed_age = (
            time.time() - float(ticker_event_time)
            if isinstance(ticker_event_time, (int, float))
            and not isinstance(ticker_event_time, bool)
            else None
        )
        feed_age_seconds = (
            max(0.0, raw_feed_age)
            if raw_feed_age is not None and math.isfinite(raw_feed_age)
            else None
        )
        depth_record = self.depth_snapshots.get(signal.asset)
        depth_usdt: Decimal | None = None
        depth_age_seconds: float | None = None
        if depth_record is not None:
            depth_snapshot, depth_received_at = depth_record
            depth_usdt = (
                depth_snapshot.bid_quote_depth + depth_snapshot.ask_quote_depth
            )
            depth_age_seconds = max(0.0, time.time() - depth_received_at)
        raw_market_price = (
            last
            if isinstance(last, (int, float)) and not isinstance(last, bool)
            else candle.close if candle is not None else None
        )
        market_price = (
            Decimal(str(raw_market_price))
            if isinstance(raw_market_price, (int, float))
            and math.isfinite(float(raw_market_price))
            else None
        )
        current_spread_pct = (
            Decimal(str(spread_pct))
            if spread_pct is not None and math.isfinite(spread_pct)
            else None
        )
        health_sample_age = time.monotonic()
        clock_drift_ms = (
            self._clock_drift_ms
            if (
                self._clock_drift_observed_monotonic is not None
                and health_sample_age - self._clock_drift_observed_monotonic
                <= FUSION_HEALTH_SAMPLE_TTL_SECONDS
            )
            else None
        )
        rate_limited = (
            self._rate_limited
            if (
                self._rate_limit_observed_monotonic is not None
                and health_sample_age - self._rate_limit_observed_monotonic
                <= FUSION_HEALTH_SAMPLE_TTL_SECONDS
            )
            else None
        )
        fusion_candidate = FusionCandidate(
            asset=signal.asset,
            mode=FusionMode.INTRADAY,
            signal=signal,
            bar_open_ts=candle.open_time if candle is not None else None,
            bar_close_ts=signal.bar_close_ts,
            as_of_ms=int(time.time() * 1000),
            market_price=market_price,
            entry=decision.entry_high or decision.entry_low,
            stop_loss=decision.stop,
            take_profit=decision.target,
            position_size=(
                risk_preview.quantity if risk_preview is not None else None
            ),
            leverage=Decimal(1),
            estimated_fee_rate=FeeSchedule().taker_fee,
            feed_age_seconds=feed_age_seconds,
            depth_age_seconds=depth_age_seconds,
            spread_pct=current_spread_pct,
            depth_usdt=depth_usdt,
            clock_drift_ms=clock_drift_ms,
            rate_limited=rate_limited,
            extension_pct=_ema20_extension_pct(
                market_price,
                signal.indicators_snapshot,
            ),
            data_quality_errors=tuple(
                error
                for condition, error in (
                    (
                        candle is None or not candle.closed,
                        "Latest candle is not available or is still open.",
                    ),
                    (
                        raw_market_price is not None and market_price is None,
                        "Current price is non-finite.",
                    ),
                    (
                        spread_pct is not None and current_spread_pct is None,
                        "Current spread is non-finite.",
                    ),
                )
                if condition
            ),
            evidence=self._evidence_items,
            provider_states=provider_states,
            provider_contracts={},
            source_tiers={},
        )
        decision_packet = self.fusion_graph.evaluate(
            fusion_candidate,
            LOCKED_MODE_PROFILES[FusionMode.INTRADAY],
            risk_guard=risk_guard,
            risk_context=risk_context,
            verification=verification,
            contradiction_report=contradictions,
        )
        self._ranked_opportunities[signal.correlation_id] = ranked
        self._trade_briefs[signal.correlation_id] = brief
        self._decision_packets[signal.correlation_id] = decision_packet
        if len(self._ranked_opportunities) > 100:
            oldest = next(iter(self._ranked_opportunities))
            del self._ranked_opportunities[oldest]
            self._trade_briefs.pop(oldest, None)
            self._decision_packets.pop(oldest, None)
        self._update_opportunity_table()
        self.trade_brief_inspector.setPlainText(
            trade_brief_text(brief)
            + "\n\n"
            + decision_packet_text(decision_packet)
        )
        brief_future = self.intelligence_store.append_trade_brief(brief)
        self.exception_telemetry.watch_future(
            brief_future,
            source="trade-brief-persistence",
        )
        if brief.risk_verdict.status.value == "rejected":
            self._append_audit(
                "risk_veto",
                signal.correlation_id,
                {
                    "asset": signal.asset,
                    "assessment_type": "read_only_preview",
                    "order_intent_created": False,
                    "risk_verdict": brief.risk_verdict.to_record(),
                },
            )
        self._append_audit(
            "trade_brief_snapshot",
            signal.correlation_id,
            brief.to_record(),
        )

    def _risk_preview_for_opportunity(
        self,
        signal: MarketSignal,
        decision: StrategyDecision,
    ) -> tuple[
        RiskPreview | None,
        OrderRiskContext | None,
        tuple[str, ...],
        str,
    ]:
        portfolio = self.portfolio
        if not self.execution_initialized or portfolio is None:
            return (
                None,
                None,
                (),
                (
                    "Risk preview unavailable: execution-ledger reconciliation is incomplete. "
                    "No OrderIntent was created."
                ),
            )
        entry = decision.entry_high or decision.entry_low
        stop = decision.stop
        if (
            entry is None
            or stop is None
            or not entry.is_finite()
            or entry <= 0
            or not stop.is_finite()
            or stop <= 0
        ):
            return (
                None,
                None,
                (),
                (
                    "Risk preview unavailable: the accepted strategy decision has no valid entry/stop. "
                    "No OrderIntent was created."
                ),
            )
        now_ms = int(time.time() * 1000)
        if now_ms < signal.bar_close_ts:
            return (
                None,
                None,
                (),
                (
                    "Risk preview unavailable: local time precedes the signal bar close. "
                    "No OrderIntent was created."
                ),
            )

        prices = {
            symbol: Decimal(str(candle.close))
            for symbol, candle in self.latest.items()
        }
        equity = portfolio.account_value(prices)
        now = datetime.fromtimestamp(now_ms // 1000, UTC)
        daily_loss = self._daily_loss_for(now)
        peak_equity = max(self._daily_peak_equity, equity)
        daily_drawdown = (
            max(Decimal(0), (peak_equity - equity) / peak_equity)
            if peak_equity > 0
            else Decimal(0)
        )
        strategy_config = StrategyConfig()
        sizing = assess_risk(
            equity,
            entry,
            stop,
            strategy_config,
            daily_drawdown_pct=daily_drawdown,
            open_positions=len(portfolio.positions),
        )
        position = portfolio.positions.get(signal.asset)
        current_price = prices.get(signal.asset, entry)
        current_notional = (
            position.quantity * current_price
            if position is not None
            else Decimal(0)
        )
        matching_order_times: list[int] = []
        risk_reasons = list(sizing.reasons)
        feed_age = (
            time.time() - self.last_event_wall
            if self.last_event_wall is not None
            else None
        )
        if feed_age is None or feed_age < 0 or feed_age > 5:
            risk_reasons.append("Market feed is stale or unavailable")
        for order in self.execution_orders:
            if order.payload.get("symbol") != signal.asset:
                continue
            created_at_ms = order.payload.get("created_at_ms")
            if (
                isinstance(created_at_ms, int)
                and not isinstance(created_at_ms, bool)
                and created_at_ms >= 0
            ):
                matching_order_times.append(created_at_ms)
            else:
                risk_reasons.append(
                    "Cooldown preview unavailable: a persisted order has an invalid timestamp"
                )
        risk_context = OrderRiskContext(
            equity=equity,
            daily_loss=daily_loss,
            open_positions=len(portfolio.positions),
            current_position_notional=current_notional,
            now_ms=now_ms,
            last_order_at_ms=max(matching_order_times, default=None),
        )
        preview = RiskPreview(
            symbol=signal.asset,
            side=signal.side,
            quantity=sizing.position_size,
            reference_price=entry,
        )
        rationale = (
            f"Read-only size preview: {sizing.position_size} units at {entry}; "
            f"strategy risk budget {strategy_config.maximum_trade_risk_pct:.2%} of "
            f"{equity} equity. No OrderIntent was created or submitted."
        )
        return preview, risk_context, tuple(dict.fromkeys(risk_reasons)), rationale

    def _update_opportunity_table(self) -> None:
        ranked = sorted(
            self._ranked_opportunities.values(),
            key=lambda item: (-item.score, item.signal.bar_close_ts),
        )
        self._opportunity_row_ids = [
            item.signal.correlation_id for item in ranked
        ]
        self.opportunities_table.setRowCount(len(ranked))
        self.opportunities_empty.setVisible(not ranked)
        for row, opportunity in enumerate(ranked):
            packet = self._decision_packets.get(opportunity.signal.correlation_id)
            for column, text in enumerate(opportunity_table_row(opportunity, packet)):
                self.opportunities_table.setItem(
                    row, column, QTableWidgetItem(text)
                )

    def record_intelligence_event(self, event: EvidenceEvent, *, persist: bool = True) -> None:
        key = (event.classification, event.source, event.assets)
        previous = self.latest_intelligence_events.get(key)
        if previous is None or (event.event_time, event.ingested_at) >= (
            previous.event_time,
            previous.ingested_at,
        ):
            self.latest_intelligence_events[key] = event
            if len(self.latest_intelligence_events) > 2000:
                oldest_key = min(
                    self.latest_intelligence_events,
                    key=lambda item: self.latest_intelligence_events[item].ingested_at,
                )
                del self.latest_intelligence_events[oldest_key]
        if (
            persist
            and event.event_id not in self.persisted_evidence_ids
            and not self.database_closed
        ):
            self.intelligence_store.append(event)
            self.persisted_evidence_ids[event.event_id] = event.ingested_at
            if len(self.persisted_evidence_ids) > 5000:
                oldest_id = min(
                    self.persisted_evidence_ids,
                    key=self.persisted_evidence_ids.__getitem__,
                )
                del self.persisted_evidence_ids[oldest_id]

    def remove_current_intelligence_evidence(
        self,
        classification: str,
        source: str,
        asset: str,
    ) -> None:
        self.latest_intelligence_events.pop((classification, source, (asset,)), None)

    def refresh_intelligence_overview(self) -> None:
        now = datetime.now(UTC)
        events = list(self.latest_intelligence_events.values())
        score = self.evidence_engine.assess(events, now=now)
        assessments = {item.category: item for item in score.categories}
        category_labels = (
            ("market_direction", "Market direction"),
            ("spot_buying_pressure", "Spot buying pressure"),
            ("liquidity", "Liquidity"),
            ("news_risk", "News risk"),
            ("macro_context", "Macro context"),
        )
        lines: list[str] = []
        for category, label in category_labels:
            assessment = assessments[category]
            matching = []
            for event in events:
                if event.classification != category:
                    continue
                age = (now - event.event_time).total_seconds()
                if 0 <= age <= self.evidence_engine.maximum_age_seconds:
                    matching.append((event, age))
            details = []
            for event, age in sorted(matching, key=lambda item: item[0].event_time, reverse=True):
                source_detail = event.evidence.get("regime") or event.evidence.get("imbalance")
                suffix = f" · {source_detail}" if source_detail is not None else ""
                details.append(
                    f"{event.source} [{'/'.join(event.assets) or 'general'}] · {age:.0f}s old{suffix}"
                )
            value = (
                f"{assessment.classification} · score {assessment.score:+.2f}"
                if assessment.score is not None
                else assessment.classification
            )
            lines.append(f"{label}: {value}")
            lines.extend(f"  Source: {detail}" for detail in details[:3])
        lines.append(
            "Whale activity / exchange flows: unavailable; no verified on-chain provider is connected."
        )
        feed_age = (
            time.time() - self.last_event_wall
            if self.last_event_wall is not None
            else None
        )
        feed_status = (
            "Connected"
            if feed_age is not None and 0 <= feed_age <= 10
            else "Stale / unavailable"
        )
        lines.append(
            f"Binance public market feed: {feed_status}"
            + (f" · last event {feed_age:.1f}s ago" if feed_age is not None else "")
        )
        lines.append(f"Overall research alignment: {score.alignment}")
        lines.append(score.explanation)
        lines.append(
            "News and macro headlines remain source-linked context; no directional inference is made."
        )
        lines.append(
            "Spot-flow evidence requires at least 10 trades and 10% absolute imbalance; "
            "unqualified or older-than-window data is unavailable, not neutral."
        )
        self.intelligence_summary.setPlainText("\n".join(lines))

    def start_stream(self) -> None:
        if self.worker is not None and self.worker.is_alive():
            return
        stream_interval = self.selected_interval
        active_symbols = self.market_symbols

        def persist_status(status: str) -> None:
            normalized = status.casefold()
            if "stale feed" in normalized:
                state = MarketFeedState.STALE
            elif "disconnected" in normalized:
                state = MarketFeedState.DISCONNECTED
            elif "connected" in normalized and "disconnected" not in normalized:
                state = MarketFeedState.CONNECTED
            else:
                state = None
            if state is not None:
                self.market_health_writer.record_state(
                    state,
                    session_id=self._soak_session_id,
                    reason=status,
                )
            self.bus.status.emit(status)

        def persist_market_event(event: dict) -> None:
            event_type = event.get("event_type")
            if isinstance(event_type, str):
                self.market_health_writer.record_market_event(
                    event_type,
                    session_id=self._soak_session_id,
                )
            self.bus.market_event.emit(event)

        def persist_and_emit(symbol: str, candle: Candle) -> None:
            database_connection = self.database
            if database_connection is not None and not self.database_closed:
                try:
                    database_connection.upsert_candle(symbol, stream_interval, candle)
                except sqlite3.Error as exc:
                    self.bus.status.emit(
                        f"Candle persistence failed · {symbol} {stream_interval} "
                        f"({type(exc).__name__})"
                    )
            self.bus.candle.emit(symbol, stream_interval, candle)

        stream = BinancePublicStream(
            symbols=active_symbols,
            interval=stream_interval,
            on_candle=persist_and_emit,
            on_status=persist_status,
            on_market_event=persist_market_event,
        )
        self.stream = stream

        self.set_status(
            "Market-data worker starting; loading local cache and public history..."
        )
        self.worker = threading.Thread(
            target=self._run_market_worker,
            args=(stream, stream_interval),
            name="saktrix-market-data",
        )
        self.worker.start()

    def _report_market_worker_failure(self, context: str, exc: Exception) -> None:
        self.exception_telemetry.capture_exception("market-data-worker", exc)
        formatted_traceback = redact_text(traceback.format_exc())
        log_path = user_data_root() / "logs" / "saktrix-worker.log"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                log_path,
                maxBytes=2_000_000,
                backupCount=3,
                encoding="utf-8",
            )
            try:
                record = logging.LogRecord(
                    logger.name,
                    logging.ERROR,
                    "",
                    0,
                    f"{context}: {type(exc).__name__}\n{formatted_traceback}",
                    (),
                    None,
                )
                handler.emit(record)
            finally:
                handler.close()
            log_message = f"Full redacted traceback saved to {log_path}."
        except OSError as log_exc:
            logger.error(
                "Could not write the market worker traceback to the local log "
                "(%s); exception type=%s.",
                type(log_exc).__name__,
                type(exc).__name__,
            )
            log_message = "The local traceback log could not be written."
        self.bus.status.emit(
            f"{context} ({_exception_summary(exc)}); market data stopped. "
            f"{log_message} Retry the feed after resolving the error."
        )

    def _run_market_worker(
        self,
        stream: BinancePublicStream,
        stream_interval: str,
    ) -> None:
        database_connection: MarketDatabase | None = None
        intelligence_store: IntelligenceStore | None = None
        loop: asyncio.AbstractEventLoop | None = None

        try:
            self.bus.status.emit("Market-data worker initializing its event loop...")
            active_symbols = tuple(symbol.upper() for symbol in stream.symbols)
            loop = asyncio.new_event_loop()
            self.loop = loop
            asyncio.set_event_loop(loop)
            self.exception_telemetry.attach_asyncio_loop(loop)
            self._record_paper_soak_start()
            self.bus.status.emit("Market-data worker opening the SQLite WAL database...")
            try:
                database_connection = MarketDatabase(
                    user_data_root() / "data" / "saktrix-market.db"
                )
                self.database = database_connection
            except sqlite3.Error as exc:
                self.bus.status.emit(
                    f"Market database unavailable; candle persistence disabled "
                    f"({_exception_summary(exc)})."
                )

            try:
                intelligence_store = IntelligenceStore(
                    user_data_root() / "data" / "saktrix-intelligence.db"
                )
            except (OSError, sqlite3.Error) as exc:
                self.bus.status.emit(
                    "Intelligence journal unavailable; news ingestion is disabled, "
                    f"but market data will continue ({_exception_summary(exc)})."
                )

            scheduler: AsyncJobScheduler | None = None
            news_task: asyncio.Task[None] | None = None
            if intelligence_store is not None:
                feeds = RSSNewsConnector()

                async def ingest_news() -> None:
                    if intelligence_store is None:
                        return
                    fetched_articles: list[NewsArticle] = []
                    for source in feeds.FEEDS:
                        if not feeds.health(source).available:
                            continue
                        try:
                            articles = await feeds.fetch(source)
                        except (httpx.HTTPError, RuntimeError, ValueError) as exc:
                            self.bus.status.emit(
                                f"News source unavailable · {source} "
                                f"({_exception_summary(exc)})"
                            )
                            continue
                        self.bus.status.emit(
                            f"News source healthy · {source} · "
                            f"{len(articles)} items retrieved"
                        )
                        for article in articles:
                            try:
                                intelligence_store.append(
                                    article.as_evidence_event()
                                )
                            except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
                                self.bus.status.emit(
                                    f"News persistence failed · {source} "
                                    f"({_exception_summary(exc)}); retrieved headlines "
                                    "remain visible but were not saved."
                                )
                            fetched_articles.append(article)
                    if fetched_articles:
                        self.bus.news.emit(fetched_articles)

                scheduler = AsyncJobScheduler(
                    900,
                    ingest_news,
                    lambda exc: self._capture_runtime_exception(
                        "news-ingestion-scheduler",
                        exc,
                    ),
                )

            async def startup() -> None:
                for symbol in active_symbols:
                    for interval in SUPPORTED_INTERVALS:
                        if stream.stop_event.is_set():
                            return
                        self.bus.status.emit(
                            f"Loading {symbol} {interval} local and public history..."
                        )
                        local: list[Candle] = []
                        fetched: list[Candle] = []
                        if database_connection is not None:
                            try:
                                local = database_connection.get_candles(
                                    symbol, interval, limit=500
                                )
                            except sqlite3.Error as exc:
                                self.bus.status.emit(
                                    f"Local history unavailable · {symbol} {interval} "
                                    f"({_exception_summary(exc)}); requesting public history."
                                )
                        try:
                            history = await _fetch_initial_with_retry(
                                f"{symbol} {interval} history",
                                partial(fetch_history_paginated, symbol, interval, 500),
                                stream.stop_event,
                                self.bus.status.emit,
                                self.bus.rate_limit_state.emit,
                            )
                            if history is None:
                                return
                            fetched = history
                        except (httpx.HTTPError, TypeError, ValueError) as exc:
                            self.bus.status.emit(
                                f"History unavailable · {symbol} {interval} "
                                f"({_exception_summary(exc)}); cached history will be used "
                                "and streaming will continue."
                            )
                        if database_connection is not None and fetched:
                            try:
                                database_connection.upsert_many(
                                    symbol, interval, fetched
                                )
                            except sqlite3.Error as exc:
                                self.bus.status.emit(
                                    f"History persistence failed · {symbol} {interval} "
                                    f"({_exception_summary(exc)})."
                                )
                        history_store = CandleStore(limit=500)
                        history_store.merge(symbol, interval, local)
                        history_store.merge(symbol, interval, fetched)
                        merged_history = history_store.get(symbol, interval)
                        if interval == stream_interval:
                            stream.seed_history(symbol, merged_history)
                        self.bus.history.emit(symbol, interval, merged_history)
                        if stream.stop_event.is_set():
                            return

                for symbol in active_symbols:
                    if stream.stop_event.is_set():
                        return
                    try:
                        ticker = await _fetch_initial_with_retry(
                            f"{symbol} 24-hour ticker",
                            partial(fetch_24h_ticker, symbol),
                            stream.stop_event,
                            self.bus.status.emit,
                            self.bus.rate_limit_state.emit,
                        )
                        if ticker is None:
                            return
                        self.bus.market_event.emit({
                            "symbol": symbol,
                            "event_type": "24hrTicker",
                            "last_price": ticker.get("lastPrice"),
                            "change": ticker.get("priceChangePercent"),
                            "quote_volume": ticker.get("quoteVolume"),
                        })
                    except (httpx.HTTPError, TypeError, ValueError) as exc:
                        self.bus.status.emit(
                            f"24-hour ticker unavailable · {symbol} "
                            f"({_exception_summary(exc)}); live stream will continue."
                        )
                if not stream.stop_event.is_set():
                    self.bus.status.emit(
                        "Historical loading complete; connecting to live public stream..."
                    )

            async def run_worker() -> None:
                nonlocal news_task
                try:
                    stream.bind_loop()
                    if scheduler is not None:
                        news_task = asyncio.create_task(
                            scheduler.run(stream.stop_event)
                        )
                    await startup()
                    if not stream.stop_event.is_set():
                        await stream.run()
                finally:
                    if news_task is not None:
                        news_task.cancel()
                        try:
                            await news_task
                        except asyncio.CancelledError:
                            pass

            loop.run_until_complete(run_worker())
        except asyncio.CancelledError:
            logger.info("Market-data worker cancelled during shutdown.")
        except Exception as exc:  # noqa: BLE001 - report every uncaught worker failure
            self._report_market_worker_failure(
                "Market data worker failed during startup or operation",
                exc,
            )
        finally:
            if loop is not None and not loop.is_closed():
                try:
                    loop.run_until_complete(loop.shutdown_asyncgens())
                except Exception as exc:  # noqa: BLE001 - cleanup must not hide worker failure
                    self._report_market_worker_failure(
                        "Market data worker cleanup failed",
                        exc,
                    )
                finally:
                    try:
                        loop.close()
                    except Exception as exc:  # noqa: BLE001 - continue remaining cleanup
                        self._report_market_worker_failure(
                            "Market data worker event-loop close failed",
                            exc,
                        )
                    finally:
                        self.loop = None
            if intelligence_store is not None:
                try:
                    intelligence_store.close()
                except Exception as exc:  # noqa: BLE001 - continue worker shutdown
                    self._report_market_worker_failure(
                        "Market intelligence store close failed",
                        exc,
                    )
            if database_connection is not None:
                try:
                    database_connection.close()
                except sqlite3.Error as exc:
                    self.bus.status.emit(
                        f"Market database close failed ({type(exc).__name__})."
                    )
                finally:
                    self.database = None
            self.bus.worker_finished.emit()

    def select_chart_pair(self, index: int) -> None:
        if not 0 <= index < len(self.market_symbols):
            return
        self.selected_symbol = self.market_symbols[index]
        self.refresh_active_chart()
        self.refresh_strategy_intelligence(self.selected_symbol)

    def select_interval(self, index: int) -> None:
        interval_map = ("1m", "15m", "1h", "4h")
        self.selected_interval = interval_map[index]
        if self.worker is not None and self.worker.is_alive() and self.stream:
            self._restart_stream_after_stop = True
            self.stream.stop()
        else:
            self._restart_stream_after_stop = False
            self.start_stream()
        self.refresh_active_chart()

    def handle_worker_finished(self) -> None:
        if self._restart_stream_after_stop and not self._closing:
            if self.worker is not None and self.worker.is_alive():
                QTimer.singleShot(25, self.handle_worker_finished)
            else:
                self._restart_stream_after_stop = False
                self.start_stream()

    def refresh_active_chart(self) -> None:
        candles = self.store.get(self.selected_symbol, self.selected_interval)
        self.chartview.set_candles(candles)
        self.detail_chart.set_candles(candles)
        self.chartnote.setText(
            f"{self.selected_symbol.replace('USDT', ' / USDT')} · "
            f"{self.selected_interval} · {len(candles)} candles"
        )
        self.refresh_indicator_panels(candles)

    def reset_charts(self) -> None:
        self.chartview.reset_view()
        self.detail_chart.reset_view()
        self.chartview.update()
        self.detail_chart.update()

    def sync_indicator_controls(self) -> None:
        controls = (
            ("ema20", self.ema20_control),
            ("ema50", self.ema50_control),
            ("ema200", self.ema200_control),
            ("vwap", self.vwap_control),
        )
        for name, control in controls:
            self.chartview.set_indicator_visibility(name, control.isChecked())
            self.detail_chart.set_indicator_visibility(name, control.isChecked())

    def select_ui_mode(self, index: int) -> None:
        simple = index == 0
        for control in (self.ema50_control, self.ema200_control, self.vwap_control):
            control.setVisible(not simple)
        self.ema20_control.setVisible(not simple)
        self.activity.setVisible(not simple)

    def update_crosshair(self, candle: object) -> None:
        if not isinstance(candle, Candle):
            return
        import datetime
        timestamp = datetime.datetime.fromtimestamp(candle.open_time / 1000, datetime.UTC)
        state = "Closed" if candle.closed else "Forming"
        self.crosshair_label.setText(
            f"{timestamp.strftime('%Y-%m-%d %H:%M')} UTC · O {candle.open:.2f} "
            f"H {candle.high:.2f} L {candle.low:.2f} C {candle.close:.2f} · {state}"
        )

    def refresh_indicator_panels(self, candles: list[Candle]) -> None:
        if len(candles) < 2:
            self.rsi_panel.value.setText("Insufficient data")
            self.atr_panel.value.setText("Insufficient data")
            self.volume_panel.value.setText("Insufficient data")
            return
        closes = [candle.close for candle in candles]
        highs = [candle.high for candle in candles]
        lows = [candle.low for candle in candles]
        volumes = [candle.volume for candle in candles]
        rsi_value = rsi(closes, 14)[-1]
        if rsi_value >= 70:
            rsi_note = "Momentum is strong; the market may be overheated."
        elif rsi_value <= 30:
            rsi_note = "Momentum is weak; the market may be oversold."
        else:
            rsi_note = "Momentum is in a neutral range."
        atr_value = atr(highs, lows, closes, 14)[-1]
        volume_value = volume_average(volumes, 20)[-1]
        self.rsi_panel.value.setText(f"{rsi_value:.1f}")
        self.rsi_panel.hint_label.setText(rsi_note)
        self.atr_panel.value.setText(f"{atr_value:.2f}")
        self.volume_panel.value.setText(f"{volume_value:,.2f}")

    def refresh_strategy_intelligence(self, symbol: str) -> None:
        candles = self.store.get(symbol, "15m")
        completed = [candle for candle in candles if candle.closed]
        ticker = self.tickers.get(symbol, {})
        bid = ticker.get("bid")
        ask = ticker.get("ask")
        bid_value = float(bid) if isinstance(bid, (int, float)) else None
        ask_value = float(ask) if isinstance(ask, (int, float)) else None
        _absolute, spread, _mid = calculate_spread(bid_value, ask_value)
        spread_decimal = Decimal(str(spread)) if spread is not None else None
        features = build_market_features(
            completed,
            symbol,
            spread_pct=spread_decimal,
        )
        if features is None:
            self.remove_current_intelligence_evidence(
                "market_direction",
                MARKET_DIRECTION_SOURCE,
                spot_base_asset(symbol),
            )
            if symbol == self.selected_symbol:
                self.strategy_status.setPlainText(
                    "Insufficient completed 15-minute candle data for research analysis."
                )
            return
        latest = completed[-1]
        config = StrategyConfig()
        regime, regime_strength, _regime_reasons = classify_regime(features, config)
        direction_event = build_market_direction_evidence(
            symbol,
            candle_open_time_ms=latest.open_time,
            candle_close_time_ms=latest.close_time,
            completed=True,
            regime=regime,
            regime_strength=regime_strength,
        )
        if direction_event is not None:
            self.record_intelligence_event(direction_event)
        else:
            self.remove_current_intelligence_evidence(
                "market_direction",
                MARKET_DIRECTION_SOURCE,
                spot_base_asset(symbol),
            )
        if symbol != self.selected_symbol:
            return
        event_time = ticker.get("event_time")
        latency_ms = ticker.get("latency_ms")
        latency_seconds = (
            float(latency_ms) / 1000
            if isinstance(latency_ms, (int, float))
            else 0.0
        )
        feed_age = (
            time.time() - event_time + latency_seconds
            if isinstance(event_time, float)
            else 10.0
        )
        decisions = evaluate_signals(
            features,
            config,
            spread_pct=spread_decimal,
            feed_age_seconds=feed_age,
            completed_candle=latest.closed,
        )
        for decision in decisions:
            if not decision.accepted:
                continue
            market_signal = MarketSignal.from_decision(
                decision,
                "15m",
                latest.close_time,
            )
            if market_signal.correlation_id not in self.market_signals:
                self._market_decisions[market_signal.correlation_id] = decision
                self.bus.market_signal.emit(market_signal)
        lines = []
        for decision in decisions:
            log_decision(decision)
            entry = decision.entry_low or features.price
            stop = decision.stop or entry
            risk = assess_risk(
                Decimal(1),
                entry,
                stop,
                config,
            )
            if not risk.accepted:
                lines.append(explain(decision) + " Risk veto: " + "; ".join(risk.reasons))
            else:
                lines.append(explain(decision) + f" Estimated maximum planned loss: {risk.maximum_planned_loss:.8f} USDT.")
        self.strategy_status.setPlainText("\n\n".join(lines))

    def handle_market_signal(self, value: object) -> None:
        if isinstance(value, MarketSignal):
            self.market_signals[value.correlation_id] = value
            while len(self.market_signals) > 1000:
                oldest_id = next(iter(self.market_signals))
                del self.market_signals[oldest_id]
            self._append_audit(
                "market_signal_emitted",
                value.correlation_id,
                {
                    "asset": value.asset,
                    "timeframe": value.timeframe,
                    "side": value.side,
                    "setup_type": value.setup_type,
                    "indicators_snapshot": dict(value.indicators_snapshot),
                    "bar_close_ts": value.bar_close_ts,
                },
            )
            decision = self._market_decisions.pop(value.correlation_id, None)
            if decision is not None:
                self._publish_opportunity(value, decision)

    def refresh_paper_trading(self) -> None:
        portfolio = self.portfolio
        if portfolio is None:
            self.paper_positions_empty.setText("Recovering paper positions...")
            self.paper_orders_empty.setText("Recovering paper orders...")
            self.paper_history_empty.setText("Recovering paper trade history...")
            self.operator_positions_empty.setText("Recovering paper positions...")
            self.operator_positions_empty.setVisible(True)
            self.paper_overview.value.setText("Recovering...")
            self.paper_available.value.setText("Recovering...")
            self.paper_daily_pnl.value.setText("Recovering...")
            self.balance.value.setText("Recovering...")
            self.positions.value.setText("Recovering...")
            self.pnl.value.setText("Recovering...")
            return
        prices = {
            symbol: Decimal(str(value.close))
            for symbol, value in self.latest.items()
        }
        equity = portfolio.account_value(prices)
        now = datetime.now(UTC)
        if now.date() != self._monitor_utc_day:
            self._monitor_utc_day = now.date()
            self._daily_peak_equity = equity
        else:
            self._daily_peak_equity = max(self._daily_peak_equity, equity)
        daily_pnl = self._daily_pnl_for(now)
        daily_loss = max(Decimal(0), -daily_pnl)
        self.monitor.update_account(
            equity=equity,
            peak_equity=self._daily_peak_equity,
            daily_loss=daily_loss,
            day_id=now.date().isoformat(),
        )
        monitored_positions = tuple(
            MonitoredPosition(
                symbol=symbol,
                quantity=position.quantity,
                average_entry=position.average_entry,
                stop=position.stop,
                target=position.target,
                opened_at_ms=position.opened_at_ms,
            )
            for symbol, position in portfolio.positions.items()
        )
        self.monitor.update_positions(monitored_positions)
        self.paper_overview.value.setText(f"{equity:.2f} USDT")
        self.paper_available.value.setText(f"{portfolio.available_usdt:.2f} USDT")
        self.paper_daily_pnl.value.setText(f"{daily_pnl:+.2f} USDT")
        self.balance.value.setText(f"{portfolio.available_usdt:.2f} USDT")
        self.balance.hint_label.setText("Current simulated capital available")
        self.positions.value.setText(str(len(portfolio.positions)))
        self.paper_positions.setRowCount(len(portfolio.positions))
        self.operator_positions.setRowCount(len(portfolio.positions))
        self.paper_positions_empty.setText("No paper positions are currently open.")
        self.paper_positions_empty.setVisible(not portfolio.positions)
        self.operator_positions_empty.setText(
            "No paper positions are currently open."
        )
        self.operator_positions_empty.setVisible(not portfolio.positions)
        for row, (symbol, position) in enumerate(portfolio.positions.items()):
            current = prices.get(symbol)
            unrealized = (
                (current - position.average_entry) * position.quantity
                if current is not None else Decimal(0)
            )
            values = [
                symbol,
                f"{position.quantity:.8f}",
                f"{position.average_entry:.8f}",
                f"{current:.8f}" if current is not None else "Unavailable",
                f"{position.stop:.8f}" if position.stop is not None else "Unavailable",
                f"{position.target:.8f}" if position.target is not None else "Unavailable",
                f"{unrealized:+.8f}",
            ]
            for column, value in enumerate(values):
                self.paper_positions.setItem(row, column, QTableWidgetItem(value))
            operator_values = (
                symbol,
                f"{position.quantity:.8f}",
                f"{position.average_entry:.8f}",
                f"{current:.8f}" if current is not None else "Unavailable",
                f"{position.stop:.8f}" if position.stop is not None else "Unavailable",
                f"{position.target:.8f}" if position.target is not None else "Unavailable",
            )
            for column, value in enumerate(operator_values):
                self.operator_positions.setItem(row, column, QTableWidgetItem(value))
        recent_trades = portfolio.closed_trades[-PAPER_HISTORY_RETENTION:]
        self.paper_history.setRowCount(len(recent_trades))
        self.paper_history_empty.setText("No paper trades have been recorded.")
        self.paper_history_empty.setVisible(not recent_trades)
        for row, trade in enumerate(recent_trades):
            values = [
                str(trade.get("transaction_id", "")),
                str(trade.get("symbol", "")),
                str(trade.get("quantity", "")),
                str(trade.get("exit_price", "")),
                str(trade.get("realized_pnl", "")),
            ]
            for column, value in enumerate(values):
                self.paper_history.setItem(row, column, QTableWidgetItem(value))

    def _daily_loss_for(self, now: datetime) -> Decimal:
        return max(Decimal(0), -self._daily_pnl_for(now))

    def _daily_pnl_for(self, now: datetime) -> Decimal:
        portfolio = self.portfolio
        if portfolio is None:
            return Decimal(0)
        day_start_ms = int(
            datetime.combine(now.date(), datetime.min.time(), UTC).timestamp() * 1000
        )
        daily_realized = Decimal(0)
        for trade in portfolio.closed_trades:
            timestamp_ms = trade.get("timestamp_ms")
            if (
                isinstance(timestamp_ms, int)
                and not isinstance(timestamp_ms, bool)
                and timestamp_ms >= day_start_ms
            ):
                daily_realized += Decimal(str(trade.get("realized_pnl", "0")))
        return daily_realized

    def set_status(self, text: str) -> None:
        provider_status = text.startswith(("News source healthy", "News source unavailable", "Intelligence ingestion failed"))
        if text.startswith("News source unavailable") and not self.news_table.rowCount():
            self.news_empty.setText(
                "An RSS source is unavailable; see Overview for source details."
            )
            self.news_empty.setVisible(True)
        elif text.startswith("News source healthy") and not self.news_table.rowCount():
            self.news_empty.setText(
                "No recent headlines were returned by this source."
                if "· 0 items retrieved" in text
                else "No new headlines to display; duplicates may be suppressed."
            )
            self.news_empty.setVisible(True)
        if text.startswith("Connected"):
            self.feed.value.setText("CONNECTED")
            self.retry_market_button.setVisible(False)
        elif text.startswith("Stale feed"):
            self.feed.value.setText("STALE")
        elif text.startswith(("Disconnected", "History unavailable")):
            self.feed.value.setText("RECONNECTING")
        elif text.startswith(("Market data worker failed", "Market-data worker failed")):
            self.feed.value.setText("ERROR")
            self.retry_market_button.setVisible(True)
        elif text.startswith("Market-data worker"):
            self.feed.value.setText("STARTING")
            self.retry_market_button.setVisible(False)
        elif not provider_status:
            self.feed.value.setText("CAUTION")
        if provider_status:
            self.provider_status.append(text)
        self.statusBar().showMessage(text)
        self.activity.append(text)

    def retry_market_feed(self) -> None:
        self.retry_market_button.setVisible(False)
        if self._closing:
            return
        if self.worker is not None and self.worker.is_alive():
            if self.stream is not None:
                self._restart_stream_after_stop = True
                self.stream.stop()
            return
        self._restart_stream_after_stop = False
        self.start_stream()

    def update_news(self, value: list) -> None:
        for item in value:
            if not isinstance(item, NewsArticle):
                continue
            if item.event_id in self._displayed_news_ids:
                continue
            self._displayed_news_ids.add(item.event_id)
            self._news_display_order.insert(0, item.event_id)
            self.record_intelligence_event(item.as_evidence_event(), persist=False)
            self.news_table.insertRow(0)
            values = (
                item.published_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
                item.source,
                item.category + (" · duplicate" if item.duplicate_of else ""),
                item.headline,
                item.url,
            )
            for column, text in enumerate(values):
                self.news_table.setItem(0, column, QTableWidgetItem(text))
            if item.source == "Federal Reserve":
                self.macro_events.append(
                    f"{values[0]} UTC · {item.category}\n{item.headline}\n{item.url}\n"
                )
            elif item.category in ("Regulatory", "Macroeconomic"):
                self.macro_events.append(
                    f"{values[0]} UTC · {item.source} · {item.category}\n{item.headline}\n{item.url}\n"
                )
        self.news_empty.setVisible(self.news_table.rowCount() == 0)
        while self.news_table.rowCount() > 500:
            oldest_id = self._news_display_order.pop()
            self._displayed_news_ids.discard(oldest_id)
            self.news_table.removeRow(self.news_table.rowCount() - 1)

    def update_market_event(self, event: object) -> None:
        if not isinstance(event, dict):
            return
        symbol = str(event.get("symbol", "")).upper()
        if symbol not in self.market_symbols:
            return
        self.last_event_wall = time.time()
        self.last_latency_ms = float(event.get("latency_ms", 0))
        ticker = self.tickers.setdefault(symbol, {})
        ticker["event_time"] = self.last_event_wall
        ticker["latency_ms"] = self.last_latency_ms
        if event.get("duplicate") is True:
            self.schedule_market_ui_update()
            return
        event_type = str(event.get("event_type", ""))
        if event_type == "24hrTicker":
            try:
                ticker["last"] = (
                    float(str(event["last_price"]))
                    if event.get("last_price") not in (None, "")
                    else None
                )
                ticker["change"] = (
                    float(str(event["change"]))
                    if event.get("change") not in (None, "")
                    else None
                )
                ticker["quote_volume"] = (
                    float(str(event["quote_volume"]))
                    if event.get("quote_volume") not in (None, "")
                    else None
                )
            except (TypeError, ValueError):
                ticker["last"] = None
                ticker["change"] = None
                ticker["quote_volume"] = None
        if event_type == "bookTicker":
            try:
                ticker["bid"] = float(str(event["bid"])) if event.get("bid") not in (None, "") else None
                ticker["ask"] = float(str(event["ask"])) if event.get("ask") not in (None, "") else None
            except (TypeError, ValueError):
                ticker["bid"] = None
                ticker["ask"] = None
        if event_type == "aggTrade":
            try:
                if event.get("sequence_gap") is True:
                    self.trade_flow.reset(symbol)
                    self.remove_current_intelligence_evidence(
                        "spot_buying_pressure",
                        SPOT_FLOW_SOURCE,
                        spot_base_asset(symbol),
                    )
                trade = parse_aggregate_trade({
                    "s": symbol,
                    "a": event.get("trade_id"),
                    "p": event.get("last_price"),
                    "q": event.get("quantity"),
                    "T": event.get("trade_time"),
                    "m": event.get("buyer_is_maker"),
                })
                self.trade_flow.add(trade)
                ticker["last"] = float(trade.price)
                self.monitor.update_market(
                    symbol,
                    trade.price,
                    received_monotonic=time.monotonic(),
                )
                flow = self.trade_flow.snapshot(symbol)
                evidence = build_spot_flow_evidence(symbol, flow)
                if evidence.event is not None:
                    self.record_intelligence_event(evidence.event)
                else:
                    self.remove_current_intelligence_evidence(
                        "spot_buying_pressure",
                        SPOT_FLOW_SOURCE,
                        spot_base_asset(symbol),
                    )
            except (TypeError, ValueError) as exc:
                self.set_status(f"Invalid Binance aggregate-trade event rejected ({type(exc).__name__})")
        elif event_type == "depthSnapshot":
            try:
                snapshot = analyze_depth(
                    symbol,
                    event.get("bids", []),
                    event.get("asks", []),
                    int(str(event.get("update_id", 0))),
                )
                self.depth_snapshots[symbol] = (snapshot, time.time())
            except (TypeError, ValueError) as exc:
                self.set_status(f"Invalid Binance depth snapshot rejected ({type(exc).__name__})")
        if event_type in ("kline", "24hrTicker"):
            try:
                if event.get("last_price") not in (None, ""):
                    ticker["last"] = float(str(event["last_price"]))
            except (TypeError, ValueError):
                ticker["last"] = None
        ticker["event_time"] = time.time()
        self.schedule_market_ui_update()
        if time.monotonic() - self.last_orderflow_render >= 0.5:
            self.refresh_orderflow_summary()

    def refresh_orderflow_summary(self) -> None:
        symbol = self.selected_symbol
        flow = self.trade_flow.snapshot(symbol)
        depth_record = self.depth_snapshots.get(symbol)
        if depth_record is None:
            depth_text = "Displayed depth: unavailable"
        else:
            depth, received = depth_record
            depth_age = max(0.0, time.time() - received)
            imbalance = f"{depth.imbalance * 100:+.1f}%" if depth.imbalance is not None else "Unavailable"
            depth_text = (
                f"Top-{depth.levels} displayed depth · {depth_age:.1f}s old · update {depth.update_id}\n"
                f"Bid quote depth: {depth.bid_quote_depth:,.2f} USDT · "
                f"Ask quote depth: {depth.ask_quote_depth:,.2f} USDT\n"
                f"Displayed depth imbalance: {imbalance} · spread: {depth.spread}\n"
                "Displayed orders can change or cancel; this is not executed volume or spoofing evidence."
            )
        imbalance = f"{flow.imbalance * 100:+.1f}%" if flow.imbalance is not None else "Unavailable"
        self.orderflow_summary.setPlainText(
            f"{symbol} · rolling {flow.window_seconds}s executed aggregate trades · {flow.trade_count} events\n"
            f"Aggressive buyer quote volume: {flow.buyer_quote_volume:,.2f} USDT\n"
            f"Aggressive seller quote volume: {flow.seller_quote_volume:,.2f} USDT\n"
            f"Executed quote-volume imbalance: {imbalance}\n\n{depth_text}"
        )
        self.last_orderflow_render = time.monotonic()

    def update_history(self, symbol: str, interval: str, candles: list[Candle]) -> None:
        if symbol not in self.market_symbols:
            return
        self.store.merge(symbol, interval, candles)
        if symbol == self.selected_symbol and interval == self.selected_interval:
            self.refresh_active_chart()
        if interval == "15m":
            self.refresh_strategy_intelligence(symbol)

    def refresh_market_watch(self) -> None:
        self.table.setRowCount(len(self.market_symbols))
        self.markets_table.setRowCount(len(self.market_symbols))
        for row, symbol in enumerate(self.market_symbols):
            ticker = self.tickers.get(symbol, {})
            bid = ticker.get("bid")
            ask = ticker.get("ask")
            last = ticker.get("last")
            change = ticker.get("change")
            quote_volume = ticker.get("quote_volume")
            bid_value = bid if isinstance(bid, (int, float)) else None
            ask_value = ask if isinstance(ask, (int, float)) else None
            last_value = last if isinstance(last, (int, float)) else None
            change_value = change if isinstance(change, (int, float)) else None
            volume_value = float(quote_volume) if isinstance(quote_volume, (int, float, str)) else None
            absolute, percentage, _ = calculate_spread(bid_value, ask_value)
            event_time = ticker.get("event_time")
            age = time.time() - event_time if isinstance(event_time, float) else None
            liquidity = liquidity_class(last_value, volume_value, percentage)
            display_pair = f"{spot_base_asset(symbol)} / USDT"
            self.table.setItem(row, 0, QTableWidgetItem(display_pair))
            self.table.setItem(row, 1, QTableWidgetItem(f"{last_value:,.2f}" if last_value is not None else "Unavailable"))
            self.table.setItem(row, 2, QTableWidgetItem(f"{change_value:+.2f}%" if change_value is not None else "Unavailable"))
            self.table.setItem(row, 3, QTableWidgetItem(
                f"{absolute:.8f} / {percentage:.4f}%" if absolute is not None and percentage is not None else "Unavailable"
            ))
            self.table.setItem(row, 4, QTableWidgetItem(
                f"{age:.1f}s old" if age is not None else "Unavailable"
            ))
            self.markets_table.setItem(row, 0, QTableWidgetItem(symbol))
            self.markets_table.setItem(row, 1, QTableWidgetItem(f"{last_value:,.2f}" if last_value is not None else "Unavailable"))
            self.markets_table.setItem(row, 2, QTableWidgetItem(f"{change_value:+.2f}%" if change_value is not None else "Unavailable"))
            self.markets_table.setItem(row, 3, QTableWidgetItem(f"{bid_value:,.8f}" if bid_value is not None else "Unavailable"))
            self.markets_table.setItem(row, 4, QTableWidgetItem(f"{ask_value:,.8f}" if ask_value is not None else "Unavailable"))
            self.markets_table.setItem(row, 5, QTableWidgetItem(f"{absolute:.8f}" if absolute is not None else "Unavailable"))
            self.markets_table.setItem(row, 6, QTableWidgetItem(f"{percentage:.4f}%" if percentage is not None else "Unavailable"))
            self.markets_table.setItem(row, 7, QTableWidgetItem(f"{volume_value:,.2f}" if volume_value is not None else "Unavailable"))
            self.markets_table.setItem(row, 8, QTableWidgetItem(liquidity))
            age_check = (
                f"≥{self.spot_universe_policy.min_listing_days}d verified"
                if symbol in self.spot_universe_markets
                else "Not verified"
            )
            rank = (
                str(self.spot_universe_ranks[symbol])
                if symbol in self.spot_universe_ranks
                else "Fallback"
            )
            self.markets_table.setItem(row, 9, QTableWidgetItem(age_check))
            self.markets_table.setItem(row, 10, QTableWidgetItem(rank))

    def schedule_market_ui_update(self) -> None:
        if self._closing:
            return
        self._market_ui_flush_pending = True
        if not self.market_ui_flush_timer.isActive():
            self.market_ui_flush_timer.start()

    def flush_market_ui_updates(self) -> None:
        if self._closing or not self._market_ui_flush_pending:
            self._market_ui_flush_pending = False
            return
        self._market_ui_flush_pending = False
        self.refresh_market_watch()

    def update_candle(self, symbol: str, interval: str, candle: Candle) -> None:
        if symbol not in self.market_symbols:
            return
        previous_candle = self.latest.get(symbol)
        candle = self.store.upsert(symbol, interval, candle)
        self.latest[symbol] = candle
        if previous_candle is None or candle.close_time >= previous_candle.close_time:
            self.monitor.update_market(
                symbol,
                Decimal(str(candle.close)),
                low=Decimal(str(candle.low)),
                high=Decimal(str(candle.high)),
                received_monotonic=time.monotonic(),
            )
        ticker = self.tickers.setdefault(symbol, {})
        ticker["last"] = candle.close
        self.schedule_market_ui_update()
        self.refresh_paper_trading()
        if symbol == self.selected_symbol or (interval == "15m" and candle.closed):
            self.refresh_strategy_intelligence(symbol)
        if symbol == self.selected_symbol:
            candles = self.store.get(symbol, interval)
            self.chartview.set_candles(candles)
            self.detail_chart.set_candles(candles)
            if len(candles) >= 20:
                closes = [item.close for item in candles]
                short = ema(closes, 20)[-1]
                momentum = rsi(closes, 14)[-1]
                self.market_card.value.setText(
                    "Strong uptrend" if momentum > 60 and candle.close > short
                    else "Weak uptrend" if candle.close > short
                    else "Sideways"
                )
            else:
                self.market_card.value.setText("Insufficient data")
        prices = {pair: value.close for pair, value in self.latest.items()}
        portfolio = self.portfolio
        self.pnl.value.setText(
            f"{portfolio.unrealized_pnl(prices):+.2f} USDT"
            if portfolio is not None
            else "Recovering..."
        )

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._shutdown_complete:
            event.accept()
            return
        if self._shutdown_started:
            event.ignore()
            return
        if (
            self._paper_recovery_future is not None
            and not self._paper_recovery_future.done()
        ):
            self.statusBar().showMessage(
                "Paper-ledger recovery is still running; close again after it completes."
            )
            event.ignore()
            return
        self._closing = True
        self.database_closed = True
        if not self.monitor.stop(timeout=3):
            self.statusBar().showMessage(
                "Paper monitor is still shutting down; close again after it stops."
            )
            event.ignore()
            return
        if self.stream:
            self.stream.stop()
        if self.worker is not None and self.worker.is_alive():
            self.worker.join(timeout=3)
            if self.worker.is_alive():
                self.statusBar().showMessage(
                    "Market-data worker is still shutting down; close again after it stops."
                )
                event.ignore()
                return
        self.intelligence_refresh_timer.stop()
        self.audit_refresh_timer.stop()
        self.market_ui_flush_timer.stop()
        if (
            self._testnet_connection_future is not None
            and not self._testnet_connection_future.done()
        ):
            self._testnet_connection_future.cancel()
        if (
            self._spot_universe_future is not None
            and not self._spot_universe_future.done()
        ):
            self._spot_universe_future.cancel()
        self._readiness_executor.shutdown(wait=False)
        self._paper_recovery_executor.shutdown(wait=False, cancel_futures=True)
        timestamp_ms = int(datetime.now(UTC).timestamp() * 1000)
        if self._persistence_ready and self._soak_started:
            self.market_health_writer.record_state(
                MarketFeedState.STOPPED,
                session_id=self._soak_session_id,
                timestamp_ms=timestamp_ms,
                reason="Paper session stopped cleanly.",
            )
            self._append_audit_event(
                AuditEvent.create(
                    "paper_soak_stopped",
                    correlation_id=self._soak_session_id,
                    timestamp_ms=timestamp_ms,
                    details={"clean_shutdown": True},
                )
            )
        self._shutdown_started = True
        self.statusBar().showMessage("Saving local records before closing...")
        market_close = self.market_health_writer.close()
        self.exception_telemetry.watch_future(
            market_close,
            source="market-health-writer-close",
        )
        execution_close = self.execution_writer.close()
        self.exception_telemetry.watch_future(
            execution_close,
            source="execution-ledger-writer-close",
        )
        threading.Thread(
            target=self._finish_persistence_shutdown,
            args=(market_close, execution_close),
            name="saktrix-shutdown",
            daemon=True,
        ).start()
        event.ignore()

    def _finish_persistence_shutdown(
        self,
        market_close: Future[None],
        execution_close: Future[None],
    ) -> None:
        errors: list[str] = []
        for source, future in (
            ("market-health-writer-close", market_close),
            ("execution-ledger-writer-close", execution_close),
        ):
            try:
                future.result()
            except Exception as exc:  # noqa: BLE001 - persist any writer shutdown failure
                errors.append(f"{source}: {type(exc).__name__}")
                self.exception_telemetry.capture_exception(source, exc)

        try:
            intelligence_close = self.intelligence_store.close_async()
            intelligence_close.result()
        except Exception as exc:  # noqa: BLE001 - report any intelligence close failure
            errors.append(f"intelligence-store-close: {type(exc).__name__}")
        finally:
            self.exception_telemetry.close()
            self.bus.shutdown_finished.emit(errors)

    def handle_shutdown_finished(self, value: object) -> None:
        if isinstance(value, list) and value:
            self.statusBar().showMessage(
                "Shutdown completed with persistence errors: " + "; ".join(value)
            )
        self._shutdown_complete = True
        self._save_ui_state()
        self.close()


def main() -> None:
    if ExecutionConfig.from_env().live_trading_enabled:
        raise SystemExit("Safety stop: live trading is not supported by this build.")
    app = QApplication(sys.argv)
    app.setStyleSheet(STYLE)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
