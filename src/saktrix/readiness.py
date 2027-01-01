from __future__ import annotations

import math
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

import httpx

from .execution.config import (
    BINANCE_SPOT_TESTNET_BASE_URL,
    BinanceSpotTestnetConfig,
    ExecutionConfig,
)
from .execution.ledger import ExecutionLedger
from .intelligence.ingestion.config import (
    PROVIDER_REQUIREMENTS,
    ProviderAvailabilityStatus,
)
from .paper.portfolio import PaperPortfolio


class CheckStatus(StrEnum):
    PASS = "PASS"
    BLOCKED = "BLOCKED"
    UNCONFIGURED = "UNCONFIGURED"
    UNHEALTHY = "UNHEALTHY"


@dataclass(frozen=True)
class ReadinessCheck:
    name: str
    status: CheckStatus
    summary: str
    details: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProviderReadiness:
    provider_id: str
    status: CheckStatus
    details: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReadinessReport:
    checked_at_ms: int
    checks: tuple[ReadinessCheck, ...]
    providers: tuple[ProviderReadiness, ...]
    dry_run_only: bool = True

    def __post_init__(self) -> None:
        if (
            not isinstance(self.checked_at_ms, int)
            or isinstance(self.checked_at_ms, bool)
            or self.checked_at_ms < 0
        ):
            raise ValueError("Readiness report timestamp must be a non-negative integer")

    @property
    def ready(self) -> bool:
        return (
            self.dry_run_only
            and all(check.status == CheckStatus.PASS for check in self.checks)
            and all(item.status == CheckStatus.PASS for item in self.providers)
        )

    def to_record(self) -> dict[str, object]:
        return {
            "checked_at_ms": self.checked_at_ms,
            "ready": self.ready,
            "dry_run_only": self.dry_run_only,
            "checks": [
                {
                    "name": item.name,
                    "status": item.status.value,
                    "summary": item.summary,
                    "details": list(item.details),
                }
                for item in self.checks
            ],
            "providers": [
                {
                    "provider_id": item.provider_id,
                    "status": item.status.value,
                    "details": list(item.details),
                }
                for item in self.providers
            ],
        }


_REQUIRED_PROVIDER_IDS = (
    "telegram",
    "x",
    "reddit",
    "glassnode",
    "nansen",
    "cryptoquant",
    "coinglass",
    "global_news",
    "macro_research",
    "binance_spot",
    "cross_exchange_spot",
)


def validate_readiness(
    *,
    execution_config: ExecutionConfig,
    armed: bool,
    execution_ledger: ExecutionLedger | None,
    portfolio: PaperPortfolio | None,
    reference_time_ms: int | None,
    clock_skew_threshold_ms: int = 1000,
    local_time_ms: int | None = None,
    environment: Mapping[str, str] | None = None,
    registered_adapters: Mapping[str, bool] | None = None,
    second_spot_venue_registered: bool = False,
    second_spot_venue_healthy: bool = False,
) -> ReadinessReport:
    """Run dry-run checks only; invoke on a worker thread because ledgers use SQLite."""
    if (
        not isinstance(clock_skew_threshold_ms, int)
        or isinstance(clock_skew_threshold_ms, bool)
        or clock_skew_threshold_ms <= 0
    ):
        raise ValueError("clock_skew_threshold_ms must be positive")
    if not isinstance(armed, bool):
        raise TypeError("armed must be a bool")
    env = os.environ if environment is None else environment
    adapters = {} if registered_adapters is None else registered_adapters
    local_ms = int(time.time() * 1000) if local_time_ms is None else local_time_ms
    checked_at = (
        local_ms
        if isinstance(local_ms, int) and not isinstance(local_ms, bool) and local_ms >= 0
        else 0
    )
    checks = [
        _live_lock_check(execution_config, armed, env),
        _clock_check(local_ms, reference_time_ms, clock_skew_threshold_ms),
        _reconciliation_check(execution_ledger, portfolio),
    ]
    providers: list[ProviderReadiness] = []
    for provider_id in _REQUIRED_PROVIDER_IDS:
        registered = adapters.get(provider_id, False)
        if not registered:
            providers.append(ProviderReadiness(
                provider_id,
                CheckStatus.UNCONFIGURED,
                ("provider adapter is not registered",),
            ))
            continue
        requirement = PROVIDER_REQUIREMENTS[provider_id]
        try:
            resolved = requirement.resolve(env, adapter_registered=True)
        except ValueError as exc:
            providers.append(ProviderReadiness(
                provider_id,
                CheckStatus.UNCONFIGURED,
                (str(exc),),
            ))
            continue
        if resolved.status == ProviderAvailabilityStatus.READY:
            providers.append(ProviderReadiness(provider_id, CheckStatus.PASS))
        else:
            detail = resolved.missing_settings
            if resolved.status == ProviderAvailabilityStatus.DISABLED:
                detail = ("provider feature flag is disabled",)
            providers.append(ProviderReadiness(
                provider_id,
                CheckStatus.UNCONFIGURED,
                detail or ("provider is not configured",),
            ))
    providers.append(_second_spot_provider_check(
        second_spot_venue_registered or adapters.get("second_spot_venue", False),
        second_spot_venue_healthy,
        env,
    ))
    return ReadinessReport(checked_at, tuple(checks), tuple(providers))


def fetch_binance_server_time_ms(timeout_seconds: float = 5) -> int:
    """Fetch public Binance server time for dry-run clock-skew validation only."""
    if (
        isinstance(timeout_seconds, bool)
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("timeout_seconds must be positive")
    response = httpx.get(
        "https://api.binance.com/api/v3/time",
        timeout=timeout_seconds,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise TypeError("Binance server-time response must be a JSON object")
    server_time = payload.get("serverTime")
    if not isinstance(server_time, int) or isinstance(server_time, bool) or server_time < 0:
        raise ValueError("Binance server-time response is invalid")
    return server_time


def fetch_binance_spot_testnet_server_time_ms(timeout_seconds: float = 5) -> int:
    """Fetch only the public Spot Testnet clock; this never authenticates or places orders."""
    if (
        isinstance(timeout_seconds, bool)
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("timeout_seconds must be positive")
    response = httpx.get(
        f"{BINANCE_SPOT_TESTNET_BASE_URL}/api/v3/time",
        timeout=timeout_seconds,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise TypeError("Binance Spot Testnet server-time response must be a JSON object")
    server_time = payload.get("serverTime")
    if not isinstance(server_time, int) or isinstance(server_time, bool) or server_time < 0:
        raise ValueError("Binance Spot Testnet server-time response is invalid")
    return server_time


def validate_binance_spot_testnet_readiness(
    *,
    testnet_config: BinanceSpotTestnetConfig,
    execution_config: ExecutionConfig,
    armed: bool,
    clock_skew_threshold_ms: int = 1000,
    local_time_ms: int | None = None,
    environment: Mapping[str, str] | None = None,
) -> ReadinessCheck:
    """Validate a separately configured public Testnet clock; no order endpoint is used."""
    if not isinstance(armed, bool):
        raise TypeError("armed must be a bool")
    if (
        not isinstance(clock_skew_threshold_ms, int)
        or isinstance(clock_skew_threshold_ms, bool)
        or clock_skew_threshold_ms <= 0
    ):
        raise ValueError("clock_skew_threshold_ms must be positive")
    if not testnet_config.enabled:
        return ReadinessCheck(
            "binance_spot_testnet",
            CheckStatus.UNCONFIGURED,
            "Binance Spot Testnet is disabled.",
        )
    env = os.environ if environment is None else environment
    lock = _live_lock_check(execution_config, armed, env)
    if lock.status != CheckStatus.PASS:
        return ReadinessCheck(
            "binance_spot_testnet",
            CheckStatus.BLOCKED,
            "Spot Testnet readiness is blocked while live trading is enabled or armed.",
            lock.details,
        )
    try:
        server_time_ms = fetch_binance_spot_testnet_server_time_ms()
    except (httpx.HTTPError, TypeError, ValueError) as exc:
        return ReadinessCheck(
            "binance_spot_testnet",
            CheckStatus.UNHEALTHY,
            "Public Spot Testnet clock check failed.",
            (f"error_type={type(exc).__name__}",),
        )
    local_ms = int(time.time() * 1000) if local_time_ms is None else local_time_ms
    clock = _clock_check(local_ms, server_time_ms, clock_skew_threshold_ms)
    return ReadinessCheck(
        "binance_spot_testnet",
        clock.status,
        "Public Spot Testnet clock check only; no authenticated or order endpoint is used.",
        (
            f"endpoint={BINANCE_SPOT_TESTNET_BASE_URL}/api/v3/time",
            *clock.details,
        ),
    )


def _live_lock_check(
    config: ExecutionConfig,
    armed: bool,
    environment: Mapping[str, str],
) -> ReadinessCheck:
    flag = environment.get("LIVE_TRADING_ENABLED", "false").strip().casefold()
    if flag not in {"true", "false", "1", "0"}:
        return ReadinessCheck(
            "live_trading_lock",
            CheckStatus.BLOCKED,
            "Invalid LIVE_TRADING_ENABLED value.",
        )
    env_enabled = flag in {"true", "1"}
    if config.live_trading_enabled or env_enabled or armed:
        return ReadinessCheck(
            "live_trading_lock",
            CheckStatus.BLOCKED,
            "Live trading is enabled or runtime-armed; readiness remains blocked.",
            ("This validator never creates or submits live orders.",),
        )
    return ReadinessCheck(
        "live_trading_lock",
        CheckStatus.PASS,
        "Live trading is disabled and runtime armed is false.",
    )


def _clock_check(
    local_time_ms: int,
    reference_time_ms: int | None,
    threshold_ms: int,
) -> ReadinessCheck:
    if not isinstance(local_time_ms, int) or isinstance(local_time_ms, bool) or local_time_ms < 0:
        return ReadinessCheck(
            "clock_skew",
            CheckStatus.BLOCKED,
            "Local clock timestamp is invalid.",
        )
    if reference_time_ms is None:
        return ReadinessCheck(
            "clock_skew",
            CheckStatus.UNCONFIGURED,
            "No server/reference timestamp was supplied.",
        )
    if (
        not isinstance(reference_time_ms, int)
        or isinstance(reference_time_ms, bool)
        or reference_time_ms < 0
    ):
        return ReadinessCheck(
            "clock_skew",
            CheckStatus.BLOCKED,
            "Server/reference clock timestamp is invalid.",
        )
    skew = local_time_ms - reference_time_ms
    if abs(skew) > threshold_ms:
        return ReadinessCheck(
            "clock_skew",
            CheckStatus.BLOCKED,
            "Clock skew exceeds the configured threshold.",
            (f"skew_ms={skew}", f"threshold_ms={threshold_ms}"),
        )
    return ReadinessCheck(
        "clock_skew",
        CheckStatus.PASS,
        "Local clock is within the configured reference-time threshold.",
        (f"skew_ms={skew}", f"threshold_ms={threshold_ms}"),
    )


def _reconciliation_check(
    ledger: ExecutionLedger | None,
    portfolio: PaperPortfolio | None,
) -> ReadinessCheck:
    if ledger is None or portfolio is None:
        return ReadinessCheck(
            "restart_reconciliation",
            CheckStatus.UNCONFIGURED,
            "Execution ledger or paper portfolio is unavailable.",
        )
    consistent, reason = portfolio.reconcile()
    if not consistent:
        return ReadinessCheck(
            "restart_reconciliation",
            CheckStatus.BLOCKED,
            "Paper portfolio self-reconciliation failed.",
            (reason,),
        )
    paper_fill_ids = {
        str(record.get("transaction_id", ""))
        for record in portfolio.ledger.records()
        if record.get("event_type") in {"BUY_FILL", "SELL_FILL"}
    }
    execution_fill_ids = {
        str(fill.get("transaction_id", ""))
        for order in ledger.list_orders()
        for fill in order.fills
    }
    missing = execution_fill_ids - paper_fill_ids
    if missing:
        return ReadinessCheck(
            "restart_reconciliation",
            CheckStatus.BLOCKED,
            "Execution-ledger fills are missing from the paper portfolio ledger.",
            (f"missing_fill_count={len(missing)}",),
        )
    return ReadinessCheck(
        "restart_reconciliation",
        CheckStatus.PASS,
        "Paper portfolio balances and execution-ledger fills reconcile.",
        (f"execution_fill_count={len(execution_fill_ids)}",),
    )


def _second_spot_provider_check(
    adapter_registered: bool,
    healthy: bool,
    environment: Mapping[str, str],
) -> ProviderReadiness:
    try:
        resolved = PROVIDER_REQUIREMENTS["second_spot_venue"].resolve(
            environment,
            adapter_registered=adapter_registered,
        )
    except ValueError as exc:
        return ProviderReadiness(
            "second_spot_venue",
            CheckStatus.UNCONFIGURED,
            (str(exc),),
        )
    if resolved.status != ProviderAvailabilityStatus.READY:
        details = resolved.missing_settings
        if resolved.status == ProviderAvailabilityStatus.DISABLED:
            details = ("provider feature flag is disabled",)
        return ProviderReadiness(
            "second_spot_venue",
            CheckStatus.UNCONFIGURED,
            details or ("second Spot venue is not configured",),
        )
    if not healthy:
        return ProviderReadiness(
            "second_spot_venue",
            CheckStatus.UNHEALTHY,
            ("no successful health check was supplied for the second Spot venue",),
        )
    return ProviderReadiness("second_spot_venue", CheckStatus.PASS)
