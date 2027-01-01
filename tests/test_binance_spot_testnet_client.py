from __future__ import annotations

import asyncio
import hashlib
import hmac
from urllib.parse import parse_qs

import httpx
import pytest

from saktrix.execution.binance_spot_testnet import (
    BinanceSpotTestnetAPIError,
    BinanceSpotTestnetCredentials,
    BinanceSpotTestnetReadClient,
    BinanceSpotTestnetTransportError,
)
from saktrix.execution.config import (
    BinanceSpotTestnetConfig,
    ExecutionConfig,
    LiveTradingBlockedError,
)
from saktrix.secret_store import (
    SecretNotFoundError,
    SecretStoreError,
    SecretValue,
    WindowsCredentialStore,
    credential_target,
)

_NOW_MS = 1_700_000_000_000
_API_KEY = "testnet-api-key"
_API_SECRET = "testnet-api-secret"


class _MemoryCredentialApi:
    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}

    def read(self, target: str) -> bytes:
        try:
            return self.values[target]
        except KeyError as exc:
            raise SecretNotFoundError(target) from exc

    def write(self, target: str, secret: bytes) -> None:
        self.values[target] = secret

    def delete(self, target: str) -> None:
        try:
            del self.values[target]
        except KeyError as exc:
            raise SecretNotFoundError(target) from exc


def _credentials() -> BinanceSpotTestnetCredentials:
    return BinanceSpotTestnetCredentials(
        api_key=SecretValue(_API_KEY),
        api_secret=SecretValue(_API_SECRET),
    )


def _client(
    transport: httpx.AsyncBaseTransport,
    *,
    enabled: bool = True,
    live_enabled: bool = False,
    armed: bool = False,
    environment: dict[str, str] | None = None,
    now_ms=lambda: _NOW_MS,
) -> tuple[BinanceSpotTestnetReadClient, httpx.AsyncClient]:
    http_client = httpx.AsyncClient(transport=transport)
    client = BinanceSpotTestnetReadClient(
        config=BinanceSpotTestnetConfig(enabled=enabled),
        execution_config=ExecutionConfig(live_trading_enabled=live_enabled),
        credentials=_credentials(),
        armed=armed,
        environment=(
            {"LIVE_TRADING_ENABLED": "false"}
            if environment is None
            else environment
        ),
        http_client=http_client,
        now_ms=now_ms,
    )
    return client, http_client


@pytest.mark.parametrize(
    ("enabled", "live_enabled", "armed", "environment"),
    [
        (False, False, False, {"LIVE_TRADING_ENABLED": "false"}),
        (True, True, False, {"LIVE_TRADING_ENABLED": "false"}),
        (True, False, True, {"LIVE_TRADING_ENABLED": "false"}),
        (True, False, False, {"LIVE_TRADING_ENABLED": "true"}),
    ],
)
def test_read_client_requires_enabled_testnet_and_live_lock(
    enabled: bool,
    live_enabled: bool,
    armed: bool,
    environment: dict[str, str],
) -> None:
    with pytest.raises(LiveTradingBlockedError):
        BinanceSpotTestnetReadClient(
            config=BinanceSpotTestnetConfig(enabled=enabled),
            execution_config=ExecutionConfig(
                live_trading_enabled=live_enabled,
            ),
            credentials=_credentials(),
            armed=armed,
            environment=environment,
        )


def test_credentials_load_from_the_windows_credential_store_namespace() -> None:
    api = _MemoryCredentialApi()
    store = WindowsCredentialStore(_api=api)
    BinanceSpotTestnetCredentials.save_to_windows_store(
        store,
        api_key=_API_KEY,
        api_secret=_API_SECRET,
    )

    credentials = BinanceSpotTestnetCredentials.from_windows_store(store)

    assert credentials.api_key.reveal() == _API_KEY
    assert credentials.api_secret.reveal() == _API_SECRET
    assert list(api.values) == [
        credential_target("binance_spot_testnet", "API_CREDENTIALS"),
    ]

    BinanceSpotTestnetCredentials.save_to_windows_store(
        store,
        api_key="replacement-key",
        api_secret="replacement-secret",
    )
    replacement = BinanceSpotTestnetCredentials.from_windows_store(store)
    assert replacement.api_key.reveal() == "replacement-key"
    assert replacement.api_secret.reveal() == "replacement-secret"

    BinanceSpotTestnetCredentials.delete_from_windows_store(store)
    with pytest.raises(SecretNotFoundError):
        BinanceSpotTestnetCredentials.from_windows_store(store)


def test_invalid_stored_testnet_credentials_fail_closed() -> None:
    store = WindowsCredentialStore(_api=_MemoryCredentialApi())
    store.add(
        credential_target("binance_spot_testnet", "API_CREDENTIALS"),
        "not-json",
    )

    with pytest.raises(SecretStoreError, match="credentials are invalid"):
        BinanceSpotTestnetCredentials.from_windows_store(store)


@pytest.mark.parametrize(
    ("api_key", "api_secret"),
    [
        ("", "valid-secret"),
        ("valid-key", ""),
        ("bad key", "valid-secret"),
        ("valid-key", "bad\nsecret"),
    ],
)
def test_testnet_credential_storage_rejects_invalid_values(
    api_key: str,
    api_secret: str,
) -> None:
    store = WindowsCredentialStore(_api=_MemoryCredentialApi())
    with pytest.raises(ValueError):
        BinanceSpotTestnetCredentials.save_to_windows_store(
            store,
            api_key=api_key,
            api_secret=api_secret,
        )


def test_read_client_rejects_non_fixed_testnet_configuration() -> None:
    with pytest.raises(TypeError, match="fixed Binance Spot Testnet"):
        BinanceSpotTestnetReadClient(
            config=object(),  # type: ignore[arg-type]
            execution_config=ExecutionConfig(),
            credentials=_credentials(),
        )


def test_signed_account_read_is_fixed_to_testnet_and_uses_hmac_query() -> None:
    async def exercise() -> None:
        requests: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.url.path == "/api/v3/time":
                return httpx.Response(
                    200,
                    json={"serverTime": _NOW_MS},
                    request=request,
                )
            return httpx.Response(
                200,
                json={"canTrade": True, "balances": []},
                request=request,
            )

        client, http_client = _client(httpx.MockTransport(handler))
        try:
            result = await client.account()
        finally:
            await http_client.aclose()

        assert result["canTrade"] is True
        assert [request.url.path for request in requests] == [
            "/api/v3/time",
            "/api/v3/account",
        ]
        account_request = requests[-1]
        assert account_request.method == "GET"
        assert account_request.url.host == "testnet.binance.vision"
        assert account_request.headers["X-MBX-APIKEY"] == _API_KEY
        raw_query = account_request.url.query.decode("ascii")
        unsigned_query, signature = raw_query.rsplit("&signature=", 1)
        expected_signature = hmac.new(
            _API_SECRET.encode("utf-8"),
            unsigned_query.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        assert signature == expected_signature
        params = parse_qs(unsigned_query)
        assert params["timestamp"] == [str(_NOW_MS)]
        assert params["recvWindow"] == ["5000"]
        assert _API_SECRET not in raw_query


    asyncio.run(exercise())


def test_order_status_is_read_only_and_validates_identifiers() -> None:
    async def exercise() -> None:
        requests: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.url.path == "/api/v3/time":
                return httpx.Response(
                    200,
                    json={"serverTime": _NOW_MS},
                    request=request,
                )
            return httpx.Response(
                200,
                json={"symbol": "BTCUSDT", "status": "FILLED"},
                request=request,
            )

        client, http_client = _client(httpx.MockTransport(handler))
        try:
            with pytest.raises(ValueError):
                await client.order_status(symbol="BTCUSDT", client_order_id="bad id")
            with pytest.raises(ValueError):
                await client.exchange_info(symbol="BTCUSDT;DROP")

            result = await client.order_status(
                symbol="btcusdt",
                client_order_id="saktrix-test-01",
            )
        finally:
            await http_client.aclose()

        assert result["status"] == "FILLED"
        assert [request.url.path for request in requests] == [
            "/api/v3/time",
            "/api/v3/order",
        ]
        assert all(request.method == "GET" for request in requests)
        assert not hasattr(client, "place_order")

    asyncio.run(exercise())


def test_api_errors_do_not_echo_server_message_or_credentials() -> None:
    async def exercise() -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v3/time":
                return httpx.Response(
                    200,
                    json={"serverTime": _NOW_MS},
                    request=request,
                )
            return httpx.Response(
                400,
                json={"code": -2015, "msg": f"Rejected {_API_SECRET}"},
                request=request,
            )

        client, http_client = _client(httpx.MockTransport(handler))
        try:
            with pytest.raises(BinanceSpotTestnetAPIError) as error:
                await client.account()
        finally:
            await http_client.aclose()

        assert error.value.api_code == -2015
        assert _API_SECRET not in str(error.value)

    asyncio.run(exercise())


def test_signed_transport_errors_do_not_expose_request_signature() -> None:
    async def exercise() -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v3/time":
                return httpx.Response(
                    200,
                    json={"serverTime": _NOW_MS},
                    request=request,
                )
            raise httpx.ConnectError(
                f"connection failed for secret={_API_SECRET} signature=ephemeral",
                request=request,
            )

        client, http_client = _client(httpx.MockTransport(handler))
        try:
            with pytest.raises(BinanceSpotTestnetTransportError) as error:
                await client.account()
        finally:
            await http_client.aclose()

        assert _API_SECRET not in str(error.value)
        assert "signature=" not in str(error.value)

    asyncio.run(exercise())


def test_signed_access_blocks_when_clock_sync_round_trip_is_too_slow() -> None:
    async def exercise() -> None:
        times = iter((1_000, 4_000))
        calls: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            return httpx.Response(200, json={"serverTime": 2_000}, request=request)

        client, http_client = _client(
            httpx.MockTransport(handler),
            now_ms=lambda: next(times),
        )
        try:
            with pytest.raises(RuntimeError, match="took too long"):
                await client.account()
        finally:
            await http_client.aclose()

        assert calls == ["/api/v3/time"]

    asyncio.run(exercise())

def test_credentials_are_redacted_from_repr() -> None:
    assert _API_KEY not in repr(_credentials())
    assert _API_SECRET not in repr(_credentials())
