from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Self, cast
from urllib.parse import urlencode

import httpx

from ..secret_store import (
    SecretStoreError,
    SecretValue,
    WindowsCredentialStore,
    credential_target,
)
from .config import (
    BINANCE_SPOT_TESTNET_BASE_URL,
    BinanceSpotTestnetConfig,
    ExecutionConfig,
    LiveTradingBlockedError,
)

_CREDENTIALS_TARGET = credential_target(
    "binance_spot_testnet",
    "API_CREDENTIALS",
)
_RECV_WINDOW_MS = 5_000
_CLOCK_CACHE_TTL_MS = 60_000
_MAX_CLOCK_SYNC_RTT_MS = 2_000
_SYMBOL_PATTERN = re.compile(r"[A-Z0-9]{2,32}\Z")
_ORDER_ID_PATTERN = re.compile(r"[A-Za-z0-9_.:/-]{1,36}\Z")


@dataclass(frozen=True)
class BinanceSpotTestnetCredentials:
    api_key: SecretValue = field(repr=False)
    api_secret: SecretValue = field(repr=False)

    def __post_init__(self) -> None:
        for name in ("api_key", "api_secret"):
            value = getattr(self, name)
            if not isinstance(value, SecretValue) or not value.reveal().strip():
                raise ValueError(f"{name} must be a non-empty protected credential.")

    @classmethod
    def from_windows_store(
        cls,
        store: WindowsCredentialStore | None = None,
    ) -> BinanceSpotTestnetCredentials:
        credential_store = store or WindowsCredentialStore()
        payload = credential_store.read(_CREDENTIALS_TARGET).reveal()
        try:
            values = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise SecretStoreError(
                "Stored Binance Spot Testnet credentials are invalid."
            ) from exc
        if (
            not isinstance(values, dict)
            or set(values) != {"api_key", "api_secret"}
            or not isinstance(values.get("api_key"), str)
            or not isinstance(values.get("api_secret"), str)
        ):
            raise SecretStoreError(
                "Stored Binance Spot Testnet credentials are invalid."
            )
        return cls(
            api_key=SecretValue(values["api_key"]),
            api_secret=SecretValue(values["api_secret"]),
        )

    @staticmethod
    def save_to_windows_store(
        store: WindowsCredentialStore,
        *,
        api_key: str,
        api_secret: str,
    ) -> None:
        for name, value in (("api_key", api_key), ("api_secret", api_secret)):
            if (
                not isinstance(value, str)
                or not value
                or value != value.strip()
                or any(character.isspace() for character in value)
            ):
                raise ValueError(f"{name} must be non-empty and contain no whitespace.")
        serialized = json.dumps(
            {"api_key": api_key, "api_secret": api_secret},
            separators=(",", ":"),
        )
        if store.contains(_CREDENTIALS_TARGET):
            store.replace(_CREDENTIALS_TARGET, serialized)
        else:
            store.add(_CREDENTIALS_TARGET, serialized)

    @staticmethod
    def delete_from_windows_store(store: WindowsCredentialStore) -> None:
        store.delete(_CREDENTIALS_TARGET)


class BinanceSpotTestnetAPIError(RuntimeError):
    def __init__(self, status_code: int, api_code: int | None) -> None:
        self.status_code = status_code
        self.api_code = api_code
        super().__init__(
            f"Binance Spot Testnet request failed (HTTP {status_code}, "
            f"API code {api_code})."
        )


class BinanceSpotTestnetTransportError(RuntimeError):
    pass


class BinanceSpotTestnetReadClient:
    """Read-only Binance Spot Testnet access; this class cannot submit or cancel orders."""

    def __init__(
        self,
        *,
        config: BinanceSpotTestnetConfig,
        execution_config: ExecutionConfig,
        credentials: BinanceSpotTestnetCredentials,
        armed: bool = False,
        environment: Mapping[str, str] | None = None,
        http_client: httpx.AsyncClient | None = None,
        now_ms: Callable[[], int] | None = None,
    ) -> None:
        if not isinstance(config, BinanceSpotTestnetConfig):
            raise TypeError("A fixed Binance Spot Testnet configuration is required.")
        if not isinstance(execution_config, ExecutionConfig):
            raise TypeError("A validated execution configuration is required.")
        if not config.enabled:
            raise LiveTradingBlockedError("Binance Spot Testnet is disabled.")
        if not isinstance(armed, bool):
            raise TypeError("armed must be a bool")
        env = os.environ if environment is None else environment
        live_flag = env.get("LIVE_TRADING_ENABLED", "false").strip().casefold()
        if live_flag not in {"true", "false", "1", "0"}:
            raise LiveTradingBlockedError("Invalid LIVE_TRADING_ENABLED value.")
        if execution_config.live_trading_enabled or live_flag in {"true", "1"} or armed:
            raise LiveTradingBlockedError(
                "Spot Testnet access is blocked while live trading is enabled or armed."
            )
        if not isinstance(credentials, BinanceSpotTestnetCredentials):
            raise TypeError("Spot Testnet credentials are required.")
        self._credentials = credentials
        self._http = (
            http_client
            if http_client is not None
            else httpx.AsyncClient(timeout=httpx.Timeout(5.0, connect=3.0))
        )
        self._owns_http = http_client is None
        self._now_ms = now_ms or (lambda: time.time_ns() // 1_000_000)
        self._clock_offset_ms: int | None = None
        self._clock_synced_at_ms: int | None = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()
            self._owns_http = False

    async def ping(self) -> Mapping[str, object]:
        return await self._public_get("/api/v3/ping")

    async def server_time(self) -> int:
        return self._parse_server_time(await self._public_get("/api/v3/time"))

    async def exchange_info(
        self,
        *,
        symbol: str | None = None,
    ) -> Mapping[str, object]:
        params: dict[str, str] = {}
        if symbol is not None:
            params["symbol"] = self._validate_symbol(symbol)
        return await self._public_get("/api/v3/exchangeInfo", params)

    async def account(self) -> Mapping[str, object]:
        return await self._signed_get("/api/v3/account")

    async def order_status(
        self,
        *,
        symbol: str,
        client_order_id: str,
    ) -> Mapping[str, object]:
        if not isinstance(client_order_id, str) or not _ORDER_ID_PATTERN.fullmatch(
            client_order_id
        ):
            raise ValueError("client_order_id contains unsupported characters.")
        return await self._signed_get(
            "/api/v3/order",
            {
                "symbol": self._validate_symbol(symbol),
                "origClientOrderId": client_order_id,
            },
        )

    async def _public_get(
        self,
        path: str,
        params: Mapping[str, str] | None = None,
    ) -> Mapping[str, object]:
        response = await self._http.get(
            f"{BINANCE_SPOT_TESTNET_BASE_URL}{path}",
            params=params,
        )
        return self._parse_response(response)

    async def _signed_get(
        self,
        path: str,
        params: Mapping[str, str] | None = None,
    ) -> Mapping[str, object]:
        if (
            self._clock_offset_ms is None
            or self._clock_synced_at_ms is None
            or not 0
            <= self._now_ms() - self._clock_synced_at_ms
            <= _CLOCK_CACHE_TTL_MS
        ):
            await self._sync_clock()
        if self._clock_offset_ms is None:
            raise RuntimeError("Spot Testnet clock synchronization did not complete.")

        signed_params = dict(params or {})
        signed_params["recvWindow"] = str(_RECV_WINDOW_MS)
        signed_params["timestamp"] = str(self._now_ms() + self._clock_offset_ms)
        query = urlencode(signed_params)
        signature = hmac.new(
            self._credentials.api_secret.reveal().encode("utf-8"),
            query.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        try:
            response = await self._http.get(
                f"{BINANCE_SPOT_TESTNET_BASE_URL}{path}?{query}&signature={signature}",
                headers={"X-MBX-APIKEY": self._credentials.api_key.reveal()},
            )
        except httpx.HTTPError:
            raise BinanceSpotTestnetTransportError(
                "Signed Spot Testnet request failed at the transport layer."
            ) from None
        return self._parse_response(response)

    async def _sync_clock(self) -> None:
        request_started_ms = self._now_ms()
        server_time_ms = await self.server_time()
        request_finished_ms = self._now_ms()
        round_trip_ms = request_finished_ms - request_started_ms
        if round_trip_ms < 0 or round_trip_ms > _MAX_CLOCK_SYNC_RTT_MS:
            raise RuntimeError(
                "Spot Testnet clock synchronization took too long; signed access is blocked."
            )
        midpoint_ms = request_started_ms + round_trip_ms // 2
        self._clock_offset_ms = server_time_ms - midpoint_ms
        self._clock_synced_at_ms = request_finished_ms

    @staticmethod
    def _parse_server_time(payload: Mapping[str, object]) -> int:
        value = payload.get("serverTime")
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError("Spot Testnet server-time response is invalid.")
        return value

    @staticmethod
    def _validate_symbol(symbol: str) -> str:
        if not isinstance(symbol, str):
            raise TypeError("symbol must be text")
        normalized = symbol.upper()
        if not _SYMBOL_PATTERN.fullmatch(normalized):
            raise ValueError("symbol contains unsupported characters.")
        return normalized

    @staticmethod
    def _parse_response(response: httpx.Response) -> Mapping[str, object]:
        try:
            payload = response.json()
        except ValueError as exc:
            raise ValueError("Binance Spot Testnet returned invalid JSON.") from exc
        if not isinstance(payload, dict):
            raise TypeError("Binance Spot Testnet response must be a JSON object.")
        if not response.is_success:
            api_code = payload.get("code")
            safe_code = (
                api_code
                if isinstance(api_code, int) and not isinstance(api_code, bool)
                else None
            )
            raise BinanceSpotTestnetAPIError(response.status_code, safe_code)
        return cast(Mapping[str, object], payload)
