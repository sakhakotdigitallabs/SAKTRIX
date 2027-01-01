from __future__ import annotations

import asyncio
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from saktrix.app import MainWindow
from saktrix.market_universe import (
    DAY_MS,
    SpotUniverseDiscoveryError,
    SpotUniverseMarket,
    SpotUniversePolicy,
    SpotUniverseSnapshot,
    fetch_spot_universe,
)


def _exchange_symbol(symbol: str, base_asset: str, *, allowed: bool = True) -> dict:
    return {
        "symbol": symbol,
        "baseAsset": base_asset,
        "quoteAsset": "USDT",
        "status": "TRADING",
        "isSpotTradingAllowed": allowed,
    }


def _ticker(symbol: str, volume: str, *, bid: str = "99.90", ask: str = "100.10") -> dict:
    return {
        "symbol": symbol,
        "lastPrice": "100.00",
        "priceChangePercent": "-1.25",
        "quoteVolume": volume,
        "bidPrice": bid,
        "askPrice": ask,
    }


def test_discovery_filters_and_ranks_mature_spot_markets():
    server_time_ms = 2_000_000_000_000
    cutoff_ms = server_time_ms - 30 * DAY_MS
    eligible = [
        _exchange_symbol(f"TOK{index:02d}USDT", f"TOK{index:02d}")
        for index in range(12)
    ]
    exchange_symbols = eligible + [
        _exchange_symbol("USDCUSDT", "USDC"),
        _exchange_symbol("ETHUPUSDT", "ETHUP"),
        _exchange_symbol("RESTRICTEDUSDT", "RESTRICTED", allowed=False),
        _exchange_symbol("WIDEUSDT", "WIDE"),
        _exchange_symbol("LOWUSDT", "LOW"),
    ]
    tickers = [
        _ticker(f"TOK{index:02d}USDT", str(100_000_000 - index))
        for index in range(12)
    ] + [
        _ticker("USDCUSDT", "500000000"),
        _ticker("ETHUPUSDT", "400000000"),
        _ticker("RESTRICTEDUSDT", "300000000"),
        _ticker("WIDEUSDT", "200000000", bid="99", ask="101"),
        _ticker("LOWUSDT", "1000000"),
    ]
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/time"):
            return httpx.Response(200, json={"serverTime": server_time_ms})
        if request.url.path.endswith("/exchangeInfo"):
            assert request.url.params["permissions"] == "SPOT"
            return httpx.Response(200, json={"symbols": exchange_symbols})
        if request.url.path.endswith("/ticker/24hr"):
            return httpx.Response(200, json=tickers)
        if request.url.path.endswith("/klines"):
            symbol = request.url.params["symbol"]
            assert request.url.params["interval"] == "1d"
            assert request.url.params["endTime"] == str(cutoff_ms)
            assert request.url.params["limit"] == "1"
            if symbol == "TOK00USDT":
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=[[cutoff_ms, "1"]])
        raise AssertionError(f"Unexpected Binance route: {request.url.path}")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_spot_universe(client=client)

    snapshot = asyncio.run(run())
    assert snapshot.candidate_count == 12
    assert snapshot.age_checked_count == 12
    assert [market.symbol for market in snapshot.markets] == [
        f"TOK{index:02d}USDT" for index in range(1, 11)
    ]
    assert snapshot.markets[0].base_asset == "TOK01"
    assert snapshot.markets[0].change_24h_pct == -1.25
    assert len(requests) == 3 + 12


def test_discovery_fails_closed_when_a_listing_age_check_fails():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/time"):
            return httpx.Response(200, json={"serverTime": 2_000_000_000_000})
        if request.url.path.endswith("/exchangeInfo"):
            return httpx.Response(
                200,
                json={"symbols": [_exchange_symbol("DOGEUSDT", "DOGE")]},
            )
        if request.url.path.endswith("/ticker/24hr"):
            return httpx.Response(200, json=[_ticker("DOGEUSDT", "20000000")])
        if request.url.path.endswith("/klines"):
            return httpx.Response(503)
        raise AssertionError(f"Unexpected Binance route: {request.url.path}")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_spot_universe(client=client)

    with pytest.raises(SpotUniverseDiscoveryError, match="listing-age check failed"):
        asyncio.run(run())


def test_desktop_activates_only_a_complete_discovered_universe():
    class _Control:
        def __init__(self) -> None:
            self.value = None
            self.items: list[str] = []
            self.enabled = True
            self.row_count = 0

        def setText(self, value: str) -> None:
            self.value = value

        def setEnabled(self, value: bool) -> None:
            self.enabled = value

        def blockSignals(self, _value: bool) -> None:
            pass

        def clear(self) -> None:
            self.items.clear()

        def addItems(self, values: list[str]) -> None:
            self.items.extend(values)

        def setCurrentIndex(self, value: int) -> None:
            self.value = value

        def setRowCount(self, value: int) -> None:
            self.row_count = value

    market = SpotUniverseMarket(
        symbol="DOGEUSDT",
        base_asset="DOGE",
        last_price=Decimal("0.1"),
        change_24h_pct=Decimal(2),
        quote_volume_24h=Decimal(20000000),
        spread_pct=Decimal("0.1"),
    )
    snapshot = SpotUniverseSnapshot(
        server_time_ms=2_000_000_000_000,
        candidate_count=1,
        age_checked_count=1,
        markets=(market,),
        policy=SpotUniversePolicy(),
    )
    calls: list[str] = []
    state = SimpleNamespace(
        _closing=False,
        _spot_universe_refresh_running=True,
        _spot_universe_future=object(),
        refresh_universe_button=_Control(),
        spot_universe_status=_Control(),
        market_symbols=("BTCUSDT", "ETHUSDT"),
        spot_universe_markets={},
        spot_universe_ranks={},
        spot_universe_policy=SpotUniversePolicy(),
        tickers={"BTCUSDT": {}, "DOGEUSDT": {}},
        selected_symbol="BTCUSDT",
        chartpair=_Control(),
        table=_Control(),
        markets_table=_Control(),
        refresh_market_watch=lambda: calls.append("watch"),
        refresh_active_chart=lambda: calls.append("chart"),
        refresh_strategy_intelligence=lambda _symbol: calls.append("strategy"),
        set_status=lambda _text: calls.append("status"),
        worker=None,
        _restart_stream_after_stop=False,
        start_stream=lambda: calls.append("start"),
    )

    MainWindow.handle_spot_universe_result(state, snapshot, "")

    assert state.market_symbols == ("DOGEUSDT",)
    assert state.selected_symbol == "DOGEUSDT"
    assert state.chartpair.items == ["DOGE / USDT"]
    assert state.table.row_count == state.markets_table.row_count == 1
    assert state.spot_universe_ranks == {"DOGEUSDT": 1}
    assert state.tickers == {"DOGEUSDT": {}}
    assert "research universe only" in state.spot_universe_status.value.casefold()
    assert calls == ["watch", "chart", "strategy", "status", "start"]


def test_desktop_preserves_active_universe_when_discovery_fails():
    class _Control:
        def __init__(self) -> None:
            self.value = None
            self.enabled = True

        def setText(self, value: str) -> None:
            self.value = value

        def setEnabled(self, value: bool) -> None:
            self.enabled = value

    calls: list[str] = []
    state = SimpleNamespace(
        _closing=False,
        _spot_universe_refresh_running=True,
        _spot_universe_future=object(),
        refresh_universe_button=_Control(),
        spot_universe_status=_Control(),
        market_symbols=("BTCUSDT", "ETHUSDT"),
        set_status=lambda _text: calls.append("status"),
    )

    MainWindow.handle_spot_universe_result(state, None, "HTTPStatusError")

    assert state.market_symbols == ("BTCUSDT", "ETHUSDT")
    assert "was not changed" in state.spot_universe_status.value
    assert calls == ["status"]
