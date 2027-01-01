from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from decimal import Decimal
from types import MappingProxyType
from typing import TypeVar

from ..decimal_boundary import to_decimal

T = TypeVar("T")
BINANCE_SPOT_TESTNET_BASE_URL = "https://testnet.binance.vision"


class LiveTradingBlockedError(RuntimeError):
    pass


@dataclass(frozen=True)
class BinanceSpotTestnetConfig:
    enabled: bool = False
    base_url: str = BINANCE_SPOT_TESTNET_BASE_URL

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise TypeError("Testnet enabled must be a bool")
        if self.base_url != BINANCE_SPOT_TESTNET_BASE_URL:
            raise ValueError("Binance Spot Testnet must use its fixed public endpoint")

    @classmethod
    def from_env(
        cls,
        environment: Mapping[str, str] | None = None,
    ) -> BinanceSpotTestnetConfig:
        env = os.environ if environment is None else environment
        value = env.get("SAKTRIX_BINANCE_SPOT_TESTNET_ENABLED", "false").strip().casefold()
        if value not in {"true", "false", "1", "0"}:
            raise ValueError("SAKTRIX_BINANCE_SPOT_TESTNET_ENABLED must be true or false")
        return cls(enabled=value in {"true", "1"})


def _read_decimal(name: str, default: str) -> Decimal:
    value = os.getenv(name, default)
    try:
        return to_decimal(value, name=name)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a decimal number") from exc


def _read_int(name: str, default: str) -> int:
    value = os.getenv(name, default)
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if parsed < 0:
        raise ValueError(f"{name} must be non-negative")
    return parsed


@dataclass(frozen=True)
class ExecutionConfig:
    live_trading_enabled: bool = False
    maximum_position_notional: Decimal = Decimal(100)
    maximum_daily_loss: Decimal = Decimal(10)
    maximum_open_positions: int = 1
    cooldown_seconds: int = 60
    symbol_allowlist: frozenset[str] = frozenset({"BTCUSDT", "ETHUSDT"})

    def __post_init__(self) -> None:
        for name in ("maximum_position_notional", "maximum_daily_loss"):
            object.__setattr__(
                self,
                name,
                to_decimal(getattr(self, name), name=name),
            )
        if self.maximum_open_positions < 0:
            raise ValueError("maximum_open_positions must be non-negative")
        if self.cooldown_seconds < 0:
            raise ValueError("cooldown_seconds must be non-negative")

    @classmethod
    def from_env(cls) -> ExecutionConfig:
        live_value = os.getenv("LIVE_TRADING_ENABLED", "false").strip().casefold()
        if live_value not in {"true", "false", "1", "0"}:
            raise ValueError("LIVE_TRADING_ENABLED must be true or false")
        allowed_symbols = frozenset(
            symbol.strip().upper()
            for symbol in os.getenv("EXECUTION_SYMBOL_ALLOWLIST", "BTCUSDT,ETHUSDT").split(",")
            if symbol.strip()
        )
        return cls(
            live_trading_enabled=live_value in {"true", "1"},
            maximum_position_notional=_read_decimal("MAX_POSITION_NOTIONAL", "100"),
            maximum_daily_loss=_read_decimal("MAX_DAILY_LOSS", "10"),
            maximum_open_positions=_read_int("MAX_OPEN_POSITIONS", "1"),
            cooldown_seconds=_read_int("ORDER_COOLDOWN_SECONDS", "60"),
            symbol_allowlist=allowed_symbols,
        )

    def require_live_armed(self, *, armed: bool) -> None:
        environment_enabled = (
            os.getenv("LIVE_TRADING_ENABLED", "false").strip().casefold()
            in {"true", "1"}
        )
        if not self.live_trading_enabled or not environment_enabled:
            raise LiveTradingBlockedError(
                "Live trading is disabled; set LIVE_TRADING_ENABLED=true explicitly."
            )
        if not armed:
            raise LiveTradingBlockedError(
                "Live trading requires an explicit runtime arming confirmation."
            )


@dataclass(frozen=True)
class RiskPolicyDiff:
    previous_hash: str
    current_hash: str
    changes: Mapping[str, tuple[object, object]]

    def to_record(self) -> dict[str, object]:
        return {
            "previous_hash": self.previous_hash,
            "current_hash": self.current_hash,
            "changes": {
                name: {"previous": values[0], "current": values[1]}
                for name, values in self.changes.items()
            },
        }


def risk_policy_diff(
    previous: ExecutionConfig,
    current: ExecutionConfig,
) -> RiskPolicyDiff:
    def normalize(value: object) -> object:
        if isinstance(value, Decimal):
            return str(value)
        if isinstance(value, (set, frozenset)):
            return sorted(str(item) for item in value)
        return value

    previous_values = {
        item.name: normalize(getattr(previous, item.name))
        for item in fields(ExecutionConfig)
    }
    current_values = {
        item.name: normalize(getattr(current, item.name))
        for item in fields(ExecutionConfig)
    }

    def digest(values: Mapping[str, object]) -> str:
        encoded = json.dumps(values, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    changes = {
        name: (previous_values[name], current_values[name])
        for name in previous_values
        if previous_values[name] != current_values[name]
    }
    return RiskPolicyDiff(
        digest(previous_values),
        digest(current_values),
        MappingProxyType(changes),
    )


def create_live_client(
    config: ExecutionConfig,
    builder: Callable[[], T],
    *,
    armed: bool = False,
) -> T:
    config.require_live_armed(armed=armed)
    return builder()
