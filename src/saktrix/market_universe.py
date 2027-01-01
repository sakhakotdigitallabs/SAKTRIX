from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

from .decimal_boundary import to_decimal
from .network_security import require_secure_origin

BINANCE_SPOT_REST_BASE = "https://api.binance.com"
DAY_MS = 86_400_000
_SYMBOL_PATTERN = re.compile(r"[A-Z0-9]{2,32}\Z")
_LEVERAGED_SUFFIX = re.compile(r"(?:UP|DOWN|BULL|BEAR|[235][LS])\Z")
_STABLE_BASE_ASSETS = frozenset({
    "BUSD", "DAI", "FDUSD", "PYUSD", "TUSD", "USDC", "USDE", "USDP", "USDT",
})


@dataclass(frozen=True, slots=True)
class SpotUniversePolicy:
    min_quote_volume: Decimal = Decimal(10000000)
    max_spread_pct: Decimal = Decimal("0.5")
    min_listing_days: int = 30
    limit: int = 10

    def __post_init__(self) -> None:
        if self.min_quote_volume <= 0:
            raise ValueError("Minimum quote volume must be positive")
        if not Decimal(0) < self.max_spread_pct <= Decimal(100):
            raise ValueError("Maximum spread must be between 0 and 100 percent")
        if self.min_listing_days < 1:
            raise ValueError("Minimum listing age must be at least one day")
        if self.limit < 1:
            raise ValueError("Universe limit must be at least one")


@dataclass(frozen=True, slots=True)
class SpotUniverseMarket:
    symbol: str
    base_asset: str
    last_price: Decimal
    change_24h_pct: Decimal
    quote_volume_24h: Decimal
    spread_pct: Decimal


@dataclass(frozen=True, slots=True)
class SpotUniverseSnapshot:
    server_time_ms: int
    candidate_count: int
    age_checked_count: int
    markets: tuple[SpotUniverseMarket, ...]
    policy: SpotUniversePolicy


class SpotUniverseDiscoveryError(RuntimeError):
    """Raised when public market evidence is incomplete or malformed."""


def _decimal_field(
    item: Mapping[str, Any],
    key: str,
    *,
    allow_negative: bool = False,
) -> Decimal:
    try:
        return to_decimal(
            item[key],
            name=key,
            allow_negative=allow_negative,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SpotUniverseDiscoveryError(f"Invalid Binance field: {key}") from exc


def _eligible_market_data(
    exchange_info: object,
    ticker_data: object,
    policy: SpotUniversePolicy,
) -> list[SpotUniverseMarket]:
    if not isinstance(exchange_info, Mapping) or not isinstance(exchange_info.get("symbols"), list):
        raise SpotUniverseDiscoveryError("Malformed Binance exchangeInfo response")
    if not isinstance(ticker_data, list):
        raise SpotUniverseDiscoveryError("Malformed Binance 24-hour ticker response")

    spot_symbols: dict[str, str] = {}
    for item in exchange_info["symbols"]:
        if not isinstance(item, Mapping):
            raise SpotUniverseDiscoveryError("Malformed Binance exchangeInfo symbol")
        symbol = item.get("symbol")
        base_asset = item.get("baseAsset")
        if (
            item.get("status") == "TRADING"
            and item.get("quoteAsset") == "USDT"
            and item.get("isSpotTradingAllowed") is True
            and isinstance(symbol, str)
            and _SYMBOL_PATTERN.fullmatch(symbol) is not None
            and isinstance(base_asset, str)
            and base_asset
            and base_asset.upper() not in _STABLE_BASE_ASSETS
            and _LEVERAGED_SUFFIX.search(base_asset.upper()) is None
        ):
            spot_symbols[symbol] = base_asset.upper()

    markets: list[SpotUniverseMarket] = []
    seen_tickers: set[str] = set()
    for item in ticker_data:
        if not isinstance(item, Mapping):
            raise SpotUniverseDiscoveryError("Malformed Binance ticker item")
        symbol = item.get("symbol")
        if not isinstance(symbol, str):
            raise SpotUniverseDiscoveryError("Malformed Binance ticker symbol")
        if symbol not in spot_symbols:
            continue
        if symbol in seen_tickers:
            raise SpotUniverseDiscoveryError("Duplicate Binance ticker symbol")
        seen_tickers.add(symbol)
        quote_volume = _decimal_field(item, "quoteVolume")
        if quote_volume < policy.min_quote_volume:
            continue
        last_price = _decimal_field(item, "lastPrice")
        bid = _decimal_field(item, "bidPrice")
        ask = _decimal_field(item, "askPrice")
        if last_price <= 0 or bid <= 0 or ask <= 0 or ask < bid:
            continue
        mid = (bid + ask) / Decimal(2)
        spread_pct = ((ask - bid) / mid) * Decimal(100)
        if spread_pct > policy.max_spread_pct:
            continue
        change = _decimal_field(item, "priceChangePercent", allow_negative=True)
        markets.append(SpotUniverseMarket(
            symbol=symbol,
            base_asset=spot_symbols[symbol],
            last_price=last_price,
            change_24h_pct=change,
            quote_volume_24h=quote_volume,
            spread_pct=spread_pct,
        ))

    if set(spot_symbols).difference(seen_tickers):
        raise SpotUniverseDiscoveryError(
            "Binance ticker response omitted an eligible Spot symbol"
        )
    markets.sort(key=lambda market: (-market.quote_volume_24h, market.symbol))
    return markets


async def _json_get(
    client: httpx.AsyncClient,
    endpoint: str,
    params: Mapping[str, str] | None = None,
) -> Any:
    response = await client.get(
        f"{BINANCE_SPOT_REST_BASE}{endpoint}",
        params=params,
    )
    response.raise_for_status()
    try:
        return response.json()
    except ValueError as exc:
        raise SpotUniverseDiscoveryError(
            f"Malformed Binance response from {endpoint}"
        ) from exc


async def _has_history_before(
    client: httpx.AsyncClient,
    symbol: str,
    cutoff_ms: int,
    semaphore: asyncio.Semaphore,
) -> bool:
    async with semaphore:
        data = await _json_get(
            client,
            "/api/v3/klines",
            {"symbol": symbol, "interval": "1d", "endTime": str(cutoff_ms), "limit": "1"},
        )
    if not isinstance(data, list):
        raise SpotUniverseDiscoveryError(f"Malformed Binance daily history for {symbol}")
    if not data:
        return False
    candle = data[0]
    if not isinstance(candle, Sequence) or isinstance(candle, (str, bytes)) or not candle:
        raise SpotUniverseDiscoveryError(f"Malformed Binance daily history for {symbol}")
    try:
        open_time = int(candle[0])
    except (TypeError, ValueError) as exc:
        raise SpotUniverseDiscoveryError(
            f"Malformed Binance daily history for {symbol}"
        ) from exc
    if open_time < 0:
        raise SpotUniverseDiscoveryError(f"Malformed Binance daily history for {symbol}")
    return open_time <= cutoff_ms


async def fetch_spot_universe(
    *,
    policy: SpotUniversePolicy = SpotUniversePolicy(),
    client: httpx.AsyncClient | None = None,
) -> SpotUniverseSnapshot:
    """Fetch mature, liquid Binance USDT Spot markets ranked by 24-hour volume.

    Every volume/spread-qualified market is checked for historical daily data.
    Any transport or malformed-response failure aborts selection rather than
    silently presenting an incomplete top-N universe.
    """
    require_secure_origin(
        BINANCE_SPOT_REST_BASE,
        schemes=frozenset({"https"}),
        name="Binance public REST base URL",
    )
    owns_client = client is None
    active_client = client or httpx.AsyncClient(
        timeout=httpx.Timeout(12.0, connect=5.0),
        follow_redirects=False,
    )
    try:
        initial_responses = await asyncio.gather(
            _json_get(active_client, "/api/v3/time"),
            _json_get(active_client, "/api/v3/exchangeInfo", {"permissions": "SPOT"}),
            _json_get(active_client, "/api/v3/ticker/24hr"),
            return_exceptions=True,
        )
        failures = [
            result for result in initial_responses
            if isinstance(result, BaseException)
        ]
        if failures:
            raise SpotUniverseDiscoveryError(
                "Binance Spot discovery request failed; universe remains unchanged"
            ) from failures[0]
        server_time_data, exchange_info, ticker_data = initial_responses
        if not isinstance(server_time_data, Mapping):
            raise SpotUniverseDiscoveryError("Malformed Binance server-time response")
        server_time = server_time_data.get("serverTime")
        if isinstance(server_time, bool) or not isinstance(server_time, int) or server_time <= 0:
            raise SpotUniverseDiscoveryError("Invalid Binance server time")
        candidates = _eligible_market_data(exchange_info, ticker_data, policy)
        cutoff = server_time - policy.min_listing_days * DAY_MS
        semaphore = asyncio.Semaphore(5)
        raw_history_checks = await asyncio.gather(*(
            _has_history_before(active_client, market.symbol, cutoff, semaphore)
            for market in candidates
        ), return_exceptions=True)
        history_failures = [
            result for result in raw_history_checks
            if isinstance(result, BaseException)
        ]
        if history_failures:
            raise SpotUniverseDiscoveryError(
                "At least one listing-age check failed; universe remains unchanged"
            ) from history_failures[0]
        history_checks = [result for result in raw_history_checks if isinstance(result, bool)]
        verified = [
            market
            for market, has_history in zip(candidates, history_checks, strict=True)
            if has_history
        ]
        return SpotUniverseSnapshot(
            server_time_ms=server_time,
            candidate_count=len(candidates),
            age_checked_count=len(history_checks),
            markets=tuple(verified[: policy.limit]),
            policy=policy,
        )
    finally:
        if owns_client:
            await active_client.aclose()
