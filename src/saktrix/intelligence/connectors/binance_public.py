from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import httpx

from ...market_data import normalize_spot_symbol
from ...network_security import require_secure_origin
from ..models import ProviderHealth

MAX_LIMIT = 1000


class BinancePublicConnector:
    """Unauthenticated Spot market-data requests only; no trading methods exist."""

    def __init__(
        self,
        base_url: str = "https://data-api.binance.vision",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = require_secure_origin(
            base_url,
            schemes=frozenset({"https"}),
            name="Binance public REST base URL",
        )
        self.client = client

    @property
    def health(self) -> ProviderHealth:
        return ProviderHealth("Binance Spot public market data", True, "Public endpoints; no credentials")

    async def aggregate_trades(
        self, symbol: str, *, limit: int = 500, start_time: int | None = None
    ) -> list[dict[str, Any]]:
        symbol = self._validate_request(symbol, limit)
        params: dict[str, str | int] = {"symbol": symbol, "limit": limit}
        if start_time is not None:
            if start_time < 0:
                raise ValueError("start_time must be a non-negative UTC millisecond timestamp")
            params["startTime"] = start_time
        return await self._get("/api/v3/aggTrades", params)

    async def depth_snapshot(self, symbol: str, *, limit: int = 100) -> dict[str, Any]:
        symbol = self._validate_request(symbol, limit)
        if limit not in (5, 10, 20, 50, 100, 500, 1000):
            raise ValueError("Binance depth limit must be one of 5, 10, 20, 50, 100, 500, or 1000")
        response = await self._get("/api/v3/depth", {"symbol": symbol, "limit": limit})
        if not isinstance(response, dict):
            raise TypeError("Binance depth response must be an object")
        return response

    async def _get(self, path: str, params: dict[str, str | int]) -> Any:
        owns_client = self.client is None
        client = self.client or httpx.AsyncClient(timeout=10)
        try:
            response = await client.get(f"{self.base_url}{path}", params=params)
            response.raise_for_status()
            return response.json()
        finally:
            if owns_client:
                await client.aclose()

    @staticmethod
    def _validate_request(symbol: str, limit: int) -> str:
        normalized = normalize_spot_symbol(symbol)
        if not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f"Binance public-data limit must be between 1 and {MAX_LIMIT}")
        return normalized


def parse_depth_payload(payload: dict[str, Any]) -> tuple[int, Sequence[Sequence[object]], Sequence[Sequence[object]]]:
    try:
        update_id = int(payload["lastUpdateId"])
        bids, asks = payload["bids"], payload["asks"]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Malformed Binance depth snapshot") from exc
    if not isinstance(bids, list) or not isinstance(asks, list) or update_id < 0:
        raise ValueError("Malformed Binance depth snapshot levels or update ID")
    return update_id, bids, asks
