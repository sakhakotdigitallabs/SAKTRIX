from __future__ import annotations

import math
import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Final

from .intelligence.audit import AuditEvent
from .intelligence.decision import AssetConflict, ConflictCode


class MonitorAlertCode(StrEnum):
    STALE_FEED = "stale_feed"
    MAX_DRAWDOWN = "maximum_drawdown"
    DAILY_LOSS = "daily_loss"
    POSITION_STOP = "position_stop"
    POSITION_TARGET = "position_target"
    POSITION_TRAILING_STOP = "position_trailing_stop"
    POSITION_TIME_STOP = "position_time_stop"
    CONTRADICTION = "contradiction"
    RISK_VETO = "risk_veto"
    MANUAL_OVERRIDE_BLOCKED = "manual_override_blocked"
    MANUAL_PAUSE = "manual_pause"
    MANUAL_RESUME = "manual_resume"


class AlertSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


@dataclass(frozen=True)
class MonitorPolicy:
    stale_feed_seconds: float = 5
    maximum_daily_drawdown_pct: Decimal = Decimal("0.025")
    maximum_daily_loss: Decimal = Decimal(10)
    poll_interval_seconds: float = 0.5
    trailing_stop_policy: str = "disabled"
    time_stop_policy: str = "disabled"
    maximum_hold_seconds: int | None = None

    def __post_init__(self) -> None:
        if (
            not math.isfinite(self.stale_feed_seconds)
            or not math.isfinite(self.poll_interval_seconds)
            or self.stale_feed_seconds <= 0
            or self.poll_interval_seconds <= 0
        ):
            raise ValueError("Monitor intervals must be positive")
        if (
            not self.maximum_daily_drawdown_pct.is_finite()
            or not Decimal(0) < self.maximum_daily_drawdown_pct <= Decimal(1)
        ):
            raise ValueError("Maximum drawdown must be finite and between 0 and 1")
        if not self.maximum_daily_loss.is_finite() or self.maximum_daily_loss < 0:
            raise ValueError("Maximum daily loss must be finite and non-negative")
        if self.trailing_stop_policy not in {"disabled", "position_level"}:
            raise ValueError("Trailing-stop policy must be disabled or position_level")
        if self.time_stop_policy not in {"disabled", "position_level"}:
            raise ValueError("Time-stop policy must be disabled or position_level")
        if self.maximum_hold_seconds is not None:
            if (
                not isinstance(self.maximum_hold_seconds, int)
                or isinstance(self.maximum_hold_seconds, bool)
                or self.maximum_hold_seconds <= 0
            ):
                raise ValueError("Maximum hold must be a positive integer number of seconds")
            if self.time_stop_policy != "position_level":
                raise ValueError("Maximum hold requires position-level time stops to be enabled")

    @classmethod
    def from_env(
        cls,
        *,
        maximum_daily_loss: Decimal = Decimal(10),
    ) -> MonitorPolicy:
        trailing_flag = os.getenv("PAPER_TRAILING_STOP_ENABLED", "false").strip().casefold()
        if trailing_flag not in {"true", "false", "1", "0"}:
            raise ValueError("PAPER_TRAILING_STOP_ENABLED must be true or false")
        max_hold_value = os.getenv("PAPER_MAX_HOLD_SECONDS", "").strip()
        try:
            maximum_hold_seconds = int(max_hold_value) if max_hold_value else None
        except ValueError as exc:
            raise ValueError("PAPER_MAX_HOLD_SECONDS must be a positive integer") from exc
        return cls(
            trailing_stop_policy=(
                "position_level" if trailing_flag in {"true", "1"} else "disabled"
            ),
            time_stop_policy=(
                "position_level" if maximum_hold_seconds is not None else "disabled"
            ),
            maximum_daily_loss=maximum_daily_loss,
            maximum_hold_seconds=maximum_hold_seconds,
        )


@dataclass(frozen=True)
class MonitoredPosition:
    symbol: str
    quantity: Decimal
    average_entry: Decimal
    stop: Decimal | None = None
    target: Decimal | None = None
    trailing_stop: Decimal | None = None
    time_stop_at_ms: int | None = None
    opened_at_ms: int | None = None
    correlation_id: str | None = None

    def __post_init__(self) -> None:
        if not self.symbol:
            raise ValueError("Monitored position requires a symbol")
        if not self.quantity.is_finite() or self.quantity <= 0:
            raise ValueError("Monitored position quantity must be finite and positive")
        if not self.average_entry.is_finite() or self.average_entry <= 0:
            raise ValueError("Monitored position entry must be finite and positive")
        for label, level in (
            ("stop", self.stop),
            ("target", self.target),
            ("trailing_stop", self.trailing_stop),
        ):
            if level is not None and (not level.is_finite() or level <= 0):
                raise ValueError(f"Position {label} must be finite and positive")
        if self.time_stop_at_ms is not None and self.time_stop_at_ms < 0:
            raise ValueError("Position time-stop deadline must be non-negative")
        if self.opened_at_ms is not None and self.opened_at_ms < 0:
            raise ValueError("Position open timestamp must be non-negative")


@dataclass(frozen=True)
class MonitorAlert:
    alert_id: str
    correlation_id: str
    code: MonitorAlertCode
    severity: AlertSeverity
    timestamp_ms: int
    timestamp_utc: datetime
    symbol: str | None
    message: str
    details: Mapping[str, object]


@dataclass(frozen=True)
class MonitorState:
    paused: bool
    feed_age_seconds: float | None
    circuit_breaker_state: str
    pause_reasons: tuple[str, ...]
    open_position_count: int
    trailing_stop_policy: str
    time_stop_policy: str
    checked_at: datetime
    maximum_hold_seconds: int | None = None
    stale_feed_threshold_seconds: float = 5


class TradeMonitor:
    """Background, paper-only observer. Protective triggers alert; they never place exits."""

    _EXIT_CODES: Final[frozenset[MonitorAlertCode]] = frozenset({
        MonitorAlertCode.POSITION_STOP,
        MonitorAlertCode.POSITION_TARGET,
        MonitorAlertCode.POSITION_TRAILING_STOP,
        MonitorAlertCode.POSITION_TIME_STOP,
    })

    def __init__(
        self,
        policy: MonitorPolicy,
        *,
        on_alert: Callable[[MonitorAlert], None],
        on_state: Callable[[MonitorState], None],
        audit: Callable[[AuditEvent], object],
        on_error: Callable[[Exception], None] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        wall_time_ms: Callable[[], int] | None = None,
    ) -> None:
        self.policy = policy
        self.on_alert = on_alert
        self.on_state = on_state
        self.audit = audit
        self.on_error = on_error or (lambda _exc: None)
        self._monotonic = monotonic
        self._wall_time_ms = wall_time_ms or (lambda: int(time.time() * 1000))
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_feed_monotonic: float | None = None
        self._market: dict[str, tuple[Decimal, Decimal, Decimal]] = {}
        self._positions: tuple[MonitoredPosition, ...] = ()
        self._equity = Decimal(0)
        self._peak_equity = Decimal(0)
        self._daily_loss = Decimal(0)
        self._account_day: str | None = None
        self._pause_latched = False
        self._manual_pause = False
        self._latched_reasons: set[str] = set()
        self._active_blockers: set[str] = set()
        self._active_conflicts: dict[str, tuple[str, ...]] = {}
        self._alerted_conditions: set[str] = set()
        self._alerted_exits: set[tuple[str, MonitorAlertCode]] = set()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                name="saktrix-paper-trade-monitor",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 3) -> bool:
        self._stop_event.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
            if thread.is_alive():
                return False
        self._thread = None
        return True

    def update_market(
        self,
        symbol: str,
        price: Decimal,
        *,
        low: Decimal | None = None,
        high: Decimal | None = None,
        received_monotonic: float | None = None,
    ) -> None:
        symbol = symbol.upper()
        if not price.is_finite() or price <= 0:
            raise ValueError("Monitor market price must be finite and positive")
        low_value = price if low is None else low
        high_value = price if high is None else high
        if (
            not low_value.is_finite()
            or not high_value.is_finite()
            or low_value <= 0
            or low_value > price
            or high_value < price
            or high_value < low_value
        ):
            raise ValueError("Monitor market range is invalid")
        received = self._monotonic() if received_monotonic is None else received_monotonic
        if not math.isfinite(received):
            raise ValueError("Market-event monotonic timestamp must be finite")
        with self._lock:
            self._market[symbol] = (price, low_value, high_value)
            self._last_feed_monotonic = received

    def update_positions(self, positions: Sequence[MonitoredPosition]) -> None:
        with self._lock:
            self._positions = tuple(positions)
            active_symbols = {position.symbol.upper() for position in positions}
            self._alerted_exits = {
                item for item in self._alerted_exits if item[0] in active_symbols
            }

    def update_account(
        self,
        *,
        equity: Decimal,
        daily_loss: Decimal,
        peak_equity: Decimal | None = None,
        day_id: str | None = None,
    ) -> None:
        for label, value in (("equity", equity), ("daily_loss", daily_loss)):
            if not value.is_finite() or value < 0:
                raise ValueError(f"Monitor {label} must be finite and non-negative")
        if peak_equity is not None and (
            not peak_equity.is_finite() or peak_equity < equity
        ):
            raise ValueError("Peak equity must be finite and at least current equity")
        if day_id is not None and (not isinstance(day_id, str) or not day_id.strip()):
            raise ValueError("Monitor account day ID must be a non-empty string")
        with self._lock:
            self._equity = equity
            if day_id is not None and day_id != self._account_day:
                self._account_day = day_id
                self._peak_equity = max(peak_equity or equity, equity)
            else:
                self._peak_equity = max(
                    self._peak_equity,
                    peak_equity or equity,
                    equity,
                )
            self._daily_loss = daily_loss

    def notify_contradiction(
        self,
        conflict: AssetConflict,
        *,
        correlation_id: str,
    ) -> bool:
        high_severity = (
            conflict.hard_veto
            or ConflictCode.STALE_FRESH_DIRECTIONAL_CONFLICT in conflict.codes
        )
        if not conflict.codes:
            return False
        key = "|".join((
            conflict.asset.upper(),
            ",".join(code.value for code in conflict.codes),
            ",".join(conflict.evidence_ids),
        ))
        with self._lock:
            if key in self._alerted_conditions:
                return False
            self._alerted_conditions.add(key)
            if high_severity:
                self._active_conflicts[conflict.asset.upper()] = conflict.evidence_ids
                self._latch_pause(f"High-severity contradiction for {conflict.asset}")
        self._emit_alert(
            MonitorAlertCode.CONTRADICTION,
            AlertSeverity.CRITICAL if high_severity else AlertSeverity.WARNING,
            f"{'High-severity' if high_severity else 'New'} evidence conflict for {conflict.asset}: "
            + ", ".join(code.value for code in conflict.codes),
            correlation_id=correlation_id,
            symbol=conflict.asset,
            details={
                "conflict_codes": [code.value for code in conflict.codes],
                "evidence_ids": list(conflict.evidence_ids),
                "conviction_penalty": str(conflict.conviction_penalty),
                "hard_veto": conflict.hard_veto,
            },
        )
        return True

    def resolve_contradiction(self, asset: str, *, correlation_id: str) -> bool:
        key = asset.upper()
        with self._lock:
            evidence_ids = self._active_conflicts.pop(key, None)
            if evidence_ids is None:
                return False
            self._alerted_conditions = {
                item for item in self._alerted_conditions if not item.startswith(key + "|")
            }
        self._record_audit(
            "monitor_contradiction_resolved",
            correlation_id,
            self._wall_time_ms(),
            {"asset": key, "evidence_ids": list(evidence_ids)},
        )
        return True

    def record_risk_veto(
        self,
        *,
        correlation_id: str,
        reasons: Sequence[str],
        symbol: str | None = None,
    ) -> None:
        self._emit_alert(
            MonitorAlertCode.RISK_VETO,
            AlertSeverity.WARNING,
            "Paper order rejected by the pre-trade risk guard.",
            correlation_id=correlation_id,
            symbol=symbol,
            details={"risk_veto": True, "reasons": list(reasons)},
            event_type="risk_veto",
        )

    def manual_override(
        self,
        *,
        paused: bool,
        operator_id: str,
        reason: str,
    ) -> bool:
        if not operator_id.strip() or not reason.strip():
            raise ValueError("Manual override requires operator identity and reason")
        with self._lock:
            if paused:
                self._manual_pause = True
                self._latch_pause(f"Manual pause by {operator_id}: {reason}")
                accepted = True
            elif self._active_blockers or self._active_conflicts:
                accepted = False
            else:
                self._manual_pause = False
                self._pause_latched = False
                self._latched_reasons.clear()
                accepted = True
        timestamp_ms = self._wall_time_ms()
        if accepted:
            code = MonitorAlertCode.MANUAL_PAUSE if paused else MonitorAlertCode.MANUAL_RESUME
            self._emit_alert(
                code,
                AlertSeverity.WARNING,
                f"Operator {operator_id} {'paused' if paused else 'resumed'} paper monitoring: {reason}",
                correlation_id=f"operator:{operator_id}",
                details={"operator_id": operator_id, "reason": reason, "paused": paused},
                timestamp_ms=timestamp_ms,
                event_type="manual_operator_override",
            )
        else:
            self._emit_alert(
                MonitorAlertCode.MANUAL_OVERRIDE_BLOCKED,
                AlertSeverity.CRITICAL,
                "Resume override rejected while safety blockers remain active.",
                correlation_id=f"operator:{operator_id}",
                details={
                    "operator_id": operator_id,
                    "reason": reason,
                    "active_blockers": sorted(self._active_blockers),
                    "active_conflicts": sorted(self._active_conflicts),
                },
                timestamp_ms=timestamp_ms,
                event_type="manual_operator_override",
            )
        return accepted

    def evaluate_once(
        self,
        *,
        now_monotonic: float | None = None,
        timestamp_ms: int | None = None,
    ) -> MonitorState:
        now = self._monotonic() if now_monotonic is None else now_monotonic
        timestamp = self._wall_time_ms() if timestamp_ms is None else timestamp_ms
        if not math.isfinite(now):
            raise ValueError("Monitor monotonic timestamp must be finite")
        if (
            not isinstance(timestamp, int)
            or isinstance(timestamp, bool)
            or timestamp < 0
        ):
            raise ValueError("Monitor timestamp must be a non-negative integer")
        with self._lock:
            last_feed = self._last_feed_monotonic
            market = dict(self._market)
            positions = self._positions
            equity = self._equity
            peak_equity = self._peak_equity
            daily_loss = self._daily_loss
            active_conflicts = dict(self._active_conflicts)
        feed_age = None if last_feed is None else now - last_feed
        blockers: set[str] = set()
        if feed_age is None or feed_age < 0 or feed_age > self.policy.stale_feed_seconds:
            blockers.add("Market feed is stale or unavailable")
            self._latch_on_condition(
                "stale_feed",
                MonitorAlertCode.STALE_FEED,
                "Market feed is stale or unavailable; paper entries are paused.",
                timestamp,
                {"feed_age_seconds": feed_age},
            )
        else:
            self._clear_condition("stale_feed")

        if peak_equity > 0:
            drawdown = max(Decimal(0), (peak_equity - equity) / peak_equity)
            if drawdown >= self.policy.maximum_daily_drawdown_pct:
                blockers.add("Maximum drawdown circuit breaker")
                self._latch_on_condition(
                    "maximum_drawdown",
                    MonitorAlertCode.MAX_DRAWDOWN,
                    "Maximum paper-equity drawdown reached; paper entries are paused.",
                    timestamp,
                    {
                        "drawdown_pct": str(drawdown),
                        "limit_pct": str(self.policy.maximum_daily_drawdown_pct),
                    },
                )
            else:
                self._clear_condition("maximum_drawdown")
        if daily_loss >= self.policy.maximum_daily_loss:
            blockers.add("Maximum daily-loss circuit breaker")
            self._latch_on_condition(
                "daily_loss",
                MonitorAlertCode.DAILY_LOSS,
                "Maximum paper daily loss reached; paper entries are paused.",
                timestamp,
                {
                    "daily_loss": str(daily_loss),
                    "limit": str(self.policy.maximum_daily_loss),
                },
            )
        else:
            self._clear_condition("daily_loss")

        self._check_position_triggers(positions, market, timestamp)
        with self._lock:
            self._active_blockers = blockers
            if active_conflicts:
                self._latched_reasons.update(
                    f"High-severity contradiction for {asset}"
                    for asset in active_conflicts
                )
                self._pause_latched = True
            paused = self._pause_latched or self._manual_pause
            reasons = tuple(sorted(
                blockers
                | self._latched_reasons
                | ({"Manual operator pause"} if self._manual_pause else set())
                | (
                    {"Safety pause latched; operator acknowledgement required"}
                    if self._pause_latched and not blockers and not self._manual_pause
                    else set()
                )
            ))
        state = MonitorState(
            paused=paused,
            feed_age_seconds=feed_age,
            circuit_breaker_state="TRIPPED" if paused else "CLEAR",
            pause_reasons=reasons,
            open_position_count=len(positions),
            trailing_stop_policy=self.policy.trailing_stop_policy,
            time_stop_policy=self.policy.time_stop_policy,
            checked_at=datetime.fromtimestamp(timestamp // 1000, UTC).replace(
                microsecond=(timestamp % 1000) * 1000
            ),
            maximum_hold_seconds=self.policy.maximum_hold_seconds,
            stale_feed_threshold_seconds=self.policy.stale_feed_seconds,
        )
        self.on_state(state)
        return state

    def _check_position_triggers(
        self,
        positions: Sequence[MonitoredPosition],
        market: Mapping[str, tuple[Decimal, Decimal, Decimal]],
        timestamp_ms: int,
    ) -> None:
        for position in positions:
            symbol = position.symbol.upper()
            market_record = market.get(symbol)
            if market_record is None:
                continue
            price, low, high = market_record
            trigger_code: MonitorAlertCode | None = None
            trigger_level: Decimal | None = None
            stop_levels = [
                (level, code) for level, code in (
                    (position.stop, MonitorAlertCode.POSITION_STOP),
                    (position.trailing_stop, MonitorAlertCode.POSITION_TRAILING_STOP),
                )
                if level is not None
                and (
                    code != MonitorAlertCode.POSITION_TRAILING_STOP
                    or self.policy.trailing_stop_policy == "position_level"
                )
            ]
            touched_stops = [
                (level, code) for level, code in stop_levels if low <= level
            ]
            if touched_stops:
                trigger_level, trigger_code = max(touched_stops, key=lambda item: item[0])
            elif position.target is not None and high >= position.target:
                trigger_code = MonitorAlertCode.POSITION_TARGET
                trigger_level = position.target
            else:
                deadlines: list[int] = []
                if (
                    position.time_stop_at_ms is not None
                    and self.policy.time_stop_policy == "position_level"
                ):
                    deadlines.append(position.time_stop_at_ms)
                if (
                    self.policy.maximum_hold_seconds is not None
                    and self.policy.time_stop_policy == "position_level"
                    and position.opened_at_ms is not None
                ):
                    deadlines.append(
                        position.opened_at_ms + self.policy.maximum_hold_seconds * 1000
                    )
                if deadlines and timestamp_ms >= min(deadlines):
                    trigger_code = MonitorAlertCode.POSITION_TIME_STOP
            if trigger_code is None:
                continue
            key = (symbol, trigger_code)
            with self._lock:
                if key in self._alerted_exits:
                    continue
                self._alerted_exits.add(key)
            self._emit_alert(
                trigger_code,
                AlertSeverity.WARNING,
                f"{trigger_code.value.replace('_', ' ').title()} condition observed for {symbol}; "
                "operator review required (alert-only mode).",
                correlation_id=position.correlation_id or f"position:{symbol}",
                symbol=symbol,
                timestamp_ms=timestamp_ms,
                details={
                    "quantity": str(position.quantity),
                    "entry": str(position.average_entry),
                    "trigger_level": str(trigger_level) if trigger_level is not None else None,
                    "observed_price": str(price),
                    "exit_action": "alert_only",
                },
            )

    def _latch_on_condition(
        self,
        key: str,
        code: MonitorAlertCode,
        message: str,
        timestamp_ms: int,
        details: Mapping[str, object],
    ) -> None:
        with self._lock:
            self._latch_pause(message)
            first_alert = key not in self._alerted_conditions
            self._alerted_conditions.add(key)
        if first_alert:
            self._emit_alert(
                code,
                AlertSeverity.CRITICAL,
                message,
                correlation_id=f"monitor:{key}",
                details=details,
                timestamp_ms=timestamp_ms,
            )

    def _clear_condition(self, key: str) -> None:
        with self._lock:
            self._alerted_conditions.discard(key)
            self._latched_reasons.discard({
                "stale_feed": "Market feed is stale or unavailable; paper entries are paused.",
                "maximum_drawdown": "Maximum paper-equity drawdown reached; paper entries are paused.",
                "daily_loss": "Maximum paper daily loss reached; paper entries are paused.",
            }.get(key, ""))

    def _latch_pause(self, reason: str) -> None:
        self._pause_latched = True
        self._latched_reasons.add(reason)

    def _emit_alert(
        self,
        code: MonitorAlertCode,
        severity: AlertSeverity,
        message: str,
        *,
        correlation_id: str,
        symbol: str | None = None,
        details: Mapping[str, object],
        timestamp_ms: int | None = None,
        event_type: str | None = None,
    ) -> None:
        timestamp = self._wall_time_ms() if timestamp_ms is None else timestamp_ms
        audit_event = AuditEvent.create(
            event_type or f"monitor_{code.value}",
            correlation_id=correlation_id,
            timestamp_ms=timestamp,
            details={"symbol": symbol, "message": message, **details},
        )
        alert = MonitorAlert(
            alert_id=audit_event.event_id,
            correlation_id=audit_event.correlation_id,
            code=code,
            severity=severity,
            timestamp_ms=timestamp,
            timestamp_utc=audit_event.timestamp_utc,
            symbol=symbol,
            message=message,
            details=audit_event.details,
        )
        self.audit(audit_event)
        self.on_alert(alert)

    def _record_audit(
        self,
        event_type: str,
        correlation_id: str,
        timestamp_ms: int,
        details: Mapping[str, object],
    ) -> None:
        self.audit(AuditEvent.create(
            event_type,
            correlation_id=correlation_id,
            timestamp_ms=timestamp_ms,
            details=details,
        ))

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.evaluate_once()
            except Exception as exc:  # noqa: BLE001 - surface monitor failures and stop unsafe loop
                self.on_error(exc)
                self._stop_event.set()
                break
            self._stop_event.wait(self.policy.poll_interval_seconds)
