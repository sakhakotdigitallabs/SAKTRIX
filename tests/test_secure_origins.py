from __future__ import annotations

import asyncio

import pytest

from saktrix.intelligence.connectors.binance_public import BinancePublicConnector
from saktrix.intelligence.connectors.news import RSSNewsConnector
from saktrix.market_data import (
    BinancePublicStream,
    fetch_24h_ticker,
    fetch_klines,
)


def test_rest_connectors_reject_plain_http_and_invalid_inputs():
    with pytest.raises(ValueError, match="https"):
        BinancePublicConnector(base_url="http://example.test")
    with pytest.raises(ValueError, match="https"):
        asyncio.run(fetch_24h_ticker("BTCUSDT", base_url="http://example.test"))
    with pytest.raises(ValueError, match="https"):
        asyncio.run(fetch_klines(base_url="http://example.test"))
    with pytest.raises(ValueError, match="Invalid Binance Spot symbol"):
        asyncio.run(fetch_24h_ticker("FAKE/USDT"))


def test_websocket_stream_requires_wss_origin_and_supported_symbols():
    stream = BinancePublicStream(symbols=("DOGEUSDT",))
    assert stream.symbols == ("dogeusdt",)
    with pytest.raises(ValueError, match="wss"):
        BinancePublicStream(url="ws://stream.example.test")
    with pytest.raises(ValueError, match="valid Binance Spot symbols"):
        BinancePublicStream(symbols=("FAKE/USDT",))
    with pytest.raises(ValueError, match="duplicates"):
        BinancePublicStream(symbols=("BTCUSDT", "btcusdt"))


def test_endpoint_origin_rejects_embedded_credentials_and_paths():
    with pytest.raises(ValueError, match="without credentials"):
        BinancePublicConnector(
            base_url="https://user:password@example.test"
        )
    with pytest.raises(ValueError, match="without credentials"):
        BinancePublicConnector(base_url="https://example.test/api")


def test_sec_user_agent_rejects_header_injection_and_unbounded_values(monkeypatch):
    connector = RSSNewsConnector()
    monkeypatch.setenv("SAKTRIX_SEC_USER_AGENT", "Researcher\r\nAuthorization: Bearer secret")
    assert not connector.health("SEC").available
    monkeypatch.setenv("SAKTRIX_SEC_USER_AGENT", "X" * 257)
    assert not connector.health("SEC").available
    monkeypatch.setenv("SAKTRIX_SEC_USER_AGENT", "SAKTRIX test contact@example.invalid")
    assert connector.health("SEC").available
