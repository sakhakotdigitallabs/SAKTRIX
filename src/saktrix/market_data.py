from __future__ import annotations

import asyncio
import hashlib
import json
import math
import random
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import TypeVar

import httpx
import websockets

from .network_security import require_secure_origin

SUPPORTED_SYMBOLS = ("BTCUSDT", "ETHUSDT")
_SPOT_SYMBOL_PATTERN = re.compile(r"[A-Z0-9]{2,32}\Z")
_KNOWN_QUOTE_ASSETS = (
    "FDUSD", "USDT", "USDC", "BUSD", "TUSD", "USDP", "DAI",
    "BTC", "ETH", "BNB", "EUR", "TRY", "BRL", "AUD", "GBP",
)
SUPPORTED_INTERVALS = ("1m", "15m", "1h", "4h")
INTERVAL_MILLISECONDS = {
    "1m": 60_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
}


def normalize_spot_symbol(symbol: str) -> str:
    if not isinstance(symbol, str):
        raise TypeError("Binance Spot symbol must be a string")
    normalized = symbol.upper()
    if _SPOT_SYMBOL_PATTERN.fullmatch(normalized) is None:
        raise ValueError(f"Invalid Binance Spot symbol: {normalized}")
    return normalized


def spot_base_asset(symbol: str) -> str:
    normalized = normalize_spot_symbol(symbol)
    for quote_asset in _KNOWN_QUOTE_ASSETS:
        if normalized.endswith(quote_asset) and len(normalized) > len(quote_asset):
            return normalized[:-len(quote_asset)]
    return normalized

@dataclass(frozen=True)
class Candle:
    open_time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    close_time: int
    closed: bool


RestBackfill = Callable[[str, str, int, int], Awaitable[list[Candle]]]
T = TypeVar("T")


async def await_or_stop(
    awaitable: Awaitable[T], stop_event: asyncio.Event
) -> T | None:
    operation = asyncio.ensure_future(awaitable)
    stop_waiter = asyncio.create_task(stop_event.wait())
    try:
        done, _pending = await asyncio.wait(
            (operation, stop_waiter),
            return_when=asyncio.FIRST_COMPLETED,
        )
        if stop_waiter in done:
            return None
        return operation.result()
    finally:
        if not operation.done():
            operation.cancel()
        if not stop_waiter.done():
            stop_waiter.cancel()
        await asyncio.gather(operation, stop_waiter, return_exceptions=True)


async def _fetch_backfill_candles(
    symbol: str, interval: str, start_time: int, end_time: int
) -> list[Candle]:
    step = INTERVAL_MILLISECONDS[interval]
    requested = max(1, min(1000, (end_time - start_time) // step + 1))
    return await fetch_klines(
        symbol,
        interval,
        limit=requested,
        start_time=start_time,
        end_time=end_time,
    )


@dataclass(frozen=True)
class TickerSnapshot:
    symbol: str
    last_price: float | None = None
    bid: float | None = None
    ask: float | None = None
    change_24h_pct: float | None = None
    quote_volume_24h: float | None = None
    event_time_ms: int | None = None


def calculate_spread(bid: float | None, ask: float | None) -> tuple[float | None, float | None, float | None]:
    if bid is None or ask is None or bid <= 0 or ask <= 0 or ask < bid:
        return None, None, None
    mid = (bid + ask) / 2
    absolute = ask - bid
    percentage = (absolute / mid) * 100 if mid > 0 else None
    return absolute, percentage, mid


def liquidity_class(last_price: float | None, quote_volume: float | None, spread_pct: float | None) -> str:
    if last_price is None or quote_volume is None or spread_pct is None:
        return "Unavailable"
    if spread_pct > 0.5:
        return "Unfavourable liquidity"
    if quote_volume < 10_000_000:
        return "Low observed liquidity"
    return "Observed liquidity"


async def fetch_24h_ticker(
    symbol: str,
    base_url: str = "https://api.binance.com",
    client: httpx.AsyncClient | None = None,
) -> dict[str, object]:
    symbol = normalize_spot_symbol(symbol)
    base_url = require_secure_origin(
        base_url,
        schemes=frozenset({"https"}),
        name="Binance REST base URL",
    )
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=15)
    try:
        response = await http.get(
            f"{base_url.rstrip('/')}/api/v3/ticker/24hr",
            params={"symbol": symbol.upper()},
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise TypeError("Binance 24-hour ticker response must be an object")
        return payload
    finally:
        if owns_client:
            await http.aclose()


def parse_binance_candle(row: Iterable[object]) -> Candle:
    values = list(row)
    if len(values) < 6:
        raise ValueError("Malformed Binance candle: fewer than 6 fields")
    try:
        open_time = int(str(values[0]))
        close_time = int(str(values[6])) if len(values) > 6 else open_time
        prices = tuple(float(str(values[index])) for index in range(1, 6))
    except (TypeError, ValueError) as exc:
        raise ValueError("Malformed Binance candle numeric values") from exc
    candle_open, high, low, close, volume = prices
    validate_ohlcv(open_time, candle_open, high, low, close, volume)
    closed = close_time < int(time.time() * 1000)
    return Candle(open_time, candle_open, high, low, close, volume, close_time, closed)


def validate_ohlcv(open_time: int, open_: float, high: float, low: float, close: float, volume: float) -> None:
    if open_time < 0:
        raise ValueError("Candle open timestamp must be UTC milliseconds and non-negative")
    values = (open_, high, low, close, volume)
    if any(not math.isfinite(value) for value in values):
        raise ValueError("OHLCV values must be finite")
    if open_ <= 0 or high <= 0 or low <= 0 or close <= 0:
        raise ValueError("OHLCV prices must be positive")
    if volume < 0:
        raise ValueError("Volume cannot be negative")
    if high < max(open_, close, low) or low > min(open_, close, high):
        raise ValueError("Candle high/low is inconsistent")


class CandleStore:
    def __init__(self, limit: int = 1000) -> None:
        self.limit = limit
        self._candles: dict[tuple[str, str], dict[int, Candle]] = {}

    def upsert(self, symbol: str, interval: str, candle: Candle) -> Candle:
        validate_ohlcv(candle.open_time, candle.open, candle.high, candle.low, candle.close, candle.volume)
        key = (symbol.upper(), interval)
        store = self._candles.setdefault(key, {})
        existing = store.get(candle.open_time)
        if existing is not None and existing.closed and not candle.closed:
            return existing
        if existing == candle:
            return existing
        store[candle.open_time] = candle
        if len(store) > self.limit:
            for old_time in sorted(store)[:-self.limit]:
                del store[old_time]
        return candle

    def merge(self, symbol: str, interval: str, candles: list[Candle]) -> int:
        changed = 0
        for candle in candles:
            previous = self._candles.get((symbol.upper(), interval), {}).get(candle.open_time)
            accepted = self.upsert(symbol, interval, candle)
            if previous != accepted:
                changed += 1
        return changed

    def seed(self, symbol: str, interval: str, candles: Iterable[Candle]) -> int:
        return self.merge(symbol, interval, list(candles))

    def get(self, symbol: str, interval: str) -> list[Candle]:
        store = self._candles.get((symbol.upper(), interval), {})
        return [store[t] for t in sorted(store)]


async def fetch_klines(
    symbol: str = "BTCUSDT",
    interval: str = "15m",
    limit: int = 500,
    start_time: int | None = None,
    end_time: int | None = None,
    base_url: str = "https://api.binance.com",
    client: httpx.AsyncClient | None = None,
) -> list[Candle]:
    symbol = normalize_spot_symbol(symbol)
    if interval not in SUPPORTED_INTERVALS:
        raise ValueError(f"Unsupported interval: {interval}")
    if not 1 <= limit <= 1000:
        raise ValueError("Binance kline limit must be between 1 and 1000")
    for name, value in (("start_time", start_time), ("end_time", end_time)):
        if value is not None and (
            not isinstance(value, int)
            or isinstance(value, bool)
            or value < 0
        ):
            raise ValueError(f"{name} must be a non-negative UTC millisecond timestamp")
    if start_time is not None and end_time is not None and start_time > end_time:
        raise ValueError("start_time must not be after end_time")
    base_url = require_secure_origin(
        base_url,
        schemes=frozenset({"https"}),
        name="Binance REST base URL",
    )
    params: dict[str, str | int] = {
        "symbol": symbol,
        "interval": interval,
        "limit": limit,
    }
    if start_time is not None:
        params["startTime"] = start_time
    if end_time is not None:
        params["endTime"] = end_time
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=15)
    try:
        response = await http.get(f"{base_url.rstrip('/')}/api/v3/klines", params=params)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise TypeError("Binance REST klines response must be a list")
        return [parse_binance_candle(row) for row in payload]
    finally:
        if owns_client:
            await http.aclose()


async def fetch_history_paginated(
    symbol: str,
    interval: str,
    count: int,
    base_url: str = "https://api.binance.com",
    client: httpx.AsyncClient | None = None,
) -> list[Candle]:
    if count <= 0:
        return []
    candles: dict[int, Candle] = {}
    end_time: int | None = None
    remaining = count
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=15)
    try:
        while remaining > 0:
            batch = await fetch_klines(
                symbol, interval, limit=min(remaining, 1000), end_time=end_time,
                base_url=base_url, client=http,
            )
            if not batch:
                break
            for candle in batch:
                candles[candle.open_time] = candle
            earliest = min(c.open_time for c in batch)
            if end_time == earliest:
                break
            end_time = earliest - 1
            remaining = count - len(candles)
            if len(batch) < 2:
                break
    finally:
        if owns_client:
            await http.aclose()
    return [candles[t] for t in sorted(candles)]


class BinancePublicStream:
    def __init__(
        self,
        symbols: tuple[str, ...] = SUPPORTED_SYMBOLS,
        interval: str = "15m",
        on_candle: Callable[[str, Candle], None] | None = None,
        on_status: Callable[[str], None] | None = None,
        on_market_event: Callable[[dict], None] | None = None,
        url: str = "wss://stream.binance.com:9443",
        *,
        stale_after_seconds: float = 5.0,
        rest_backfill: RestBackfill | None = None,
    ) -> None:
        if any(not isinstance(symbol, str) for symbol in symbols):
            raise TypeError("Stream symbols must be strings")
        normalized_symbols = tuple(symbol.upper() for symbol in symbols)
        if not normalized_symbols or any(
            _SPOT_SYMBOL_PATTERN.fullmatch(symbol) is None for symbol in normalized_symbols
        ):
            raise ValueError("Stream symbols must be valid Binance Spot symbols")
        if len(set(normalized_symbols)) != len(normalized_symbols):
            raise ValueError("Stream symbols must not contain duplicates")
        if interval not in SUPPORTED_INTERVALS:
            raise ValueError(f"Unsupported interval: {interval}")
        if stale_after_seconds <= 0 or not math.isfinite(stale_after_seconds):
            raise ValueError("Stale-feed timeout must be finite and positive")
        self.symbols = tuple(symbol.lower() for symbol in normalized_symbols)
        self._normalized_symbols = frozenset(symbol.upper() for symbol in self.symbols)
        self.interval = interval
        self.on_candle = on_candle or (lambda *_: None)
        self.on_status = on_status or (lambda *_: None)
        self.on_market_event = on_market_event or (lambda *_: None)
        self.stale_after_seconds = stale_after_seconds
        self.rest_backfill = rest_backfill or _fetch_backfill_candles
        streams: list[str] = []
        for symbol in self.symbols:
            streams.extend((
                f"{symbol}@kline_{interval}",
                f"{symbol}@aggTrade",
                f"{symbol}@bookTicker",
                f"{symbol}@depth20@100ms",
            ))
        origin = require_secure_origin(
            url,
            schemes=frozenset({"wss"}),
            name="Binance WebSocket URL",
        )
        self.url = f"{origin}/stream?streams={'/'.join(streams)}"
        self._stop = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.last_event_time: float | None = None
        self._seen_events: OrderedDict[tuple[str, str | int], None] = OrderedDict()
        self._last_sequence: dict[tuple[str, str], int] = {}
        self._last_closed_open_time: dict[str, int] = {}
        self.feed_stale = False

    def stop(self) -> None:
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._stop.set)
        else:
            self._stop.set()

    def bind_loop(self) -> None:
        self._loop = asyncio.get_running_loop()

    @property
    def stop_event(self) -> asyncio.Event:
        return self._stop

    def seed_history(self, symbol: str, candles: Iterable[Candle]) -> None:
        closed_times = [item.open_time for item in candles if item.closed]
        if closed_times:
            normalized = symbol.upper()
            self._last_closed_open_time[normalized] = max(
                self._last_closed_open_time.get(normalized, -1),
                max(closed_times),
            )

    def _remember_event(self, key: tuple[str, str | int]) -> bool:
        if key in self._seen_events:
            return False
        self._seen_events[key] = None
        if len(self._seen_events) > 20_000:
            self._seen_events.popitem(last=False)
        return True

    def _sequence_status(
        self, symbol: str, event_type: str, data: dict[str, object]
    ) -> tuple[bool, bool]:
        sequence_key: str | None = None
        first: int | None = None
        final: int | None = None
        if event_type == "aggTrade":
            sequence_key = event_type
            first = final = int(str(data.get("a", "")))
        elif event_type == "bookTicker":
            sequence_key = event_type
            first = final = int(str(data.get("u", "")))
        elif event_type == "depthUpdate":
            sequence_key = event_type
            first = int(str(data.get("U", "")))
            final = int(str(data.get("u", "")))
        elif event_type == "depthSnapshot":
            sequence_key = event_type
            first = final = int(str(data.get("lastUpdateId", "")))
        if sequence_key is None or first is None or final is None:
            return False, False

        key = (symbol, sequence_key)
        previous = self._last_sequence.get(key)
        if previous is not None and final <= previous:
            return False, True
        gap = (
            sequence_key != "depthSnapshot"
            and previous is not None
            and first > previous + 1
        )
        self._last_sequence[key] = final
        if gap:
            self.on_status(
                f"Sequence gap · {symbol} {event_type} update {previous} → {first}"
            )
        return gap, False

    async def _backfill_range(self, symbol: str, start_time: int, end_time: int) -> None:
        step = INTERVAL_MILLISECONDS[self.interval]
        cursor = start_time
        while cursor <= end_time and not self._stop.is_set():
            try:
                candles = await await_or_stop(
                    self.rest_backfill(symbol, self.interval, cursor, end_time),
                    self._stop,
                )
            except asyncio.CancelledError:
                raise
            except (httpx.HTTPError, TypeError, ValueError) as exc:
                self.on_status(
                    f"REST backfill unavailable · {symbol} {self.interval} "
                    f"({type(exc).__name__})"
                )
                return
            if candles is None:
                return
            if not candles:
                return
            ordered = sorted(candles, key=lambda candle: candle.open_time)
            for candle in ordered:
                if cursor <= candle.open_time <= end_time and candle.closed:
                    self._emit_candle(symbol, candle)
            latest_open = max(candle.open_time for candle in ordered)
            next_cursor = latest_open + step
            if next_cursor <= cursor:
                return
            cursor = next_cursor

    async def _backfill_after_connect(self) -> None:
        now_ms = int(time.time() * 1000)
        step = INTERVAL_MILLISECONDS[self.interval]
        for symbol in self.symbols:
            normalized = symbol.upper()
            last_open = self._last_closed_open_time.get(normalized)
            if last_open is not None:
                await self._backfill_range(normalized, last_open + step, now_ms)
            if self._stop.is_set():
                return

    async def _handle_kline(
        self, symbol: str, kline_data: dict[str, object]
    ) -> Candle | None:
        try:
            candle = Candle(
                int(str(kline_data["t"])),
                float(str(kline_data["o"])),
                float(str(kline_data["h"])),
                float(str(kline_data["l"])),
                float(str(kline_data["c"])),
                float(str(kline_data["v"])),
                int(str(kline_data["T"])),
                bool(kline_data["x"]),
            )
            validate_ohlcv(
                candle.open_time, candle.open, candle.high, candle.low,
                candle.close, candle.volume,
            )
        except (KeyError, TypeError, ValueError):
            self.on_status("Warning · malformed kline ignored")
            return None

        if candle.closed:
            last_open = self._last_closed_open_time.get(symbol)
            step = INTERVAL_MILLISECONDS[self.interval]
            if last_open is not None and candle.open_time > last_open + step:
                await self._backfill_range(
                    symbol,
                    last_open + step,
                    candle.open_time - step,
                )
        self._emit_candle(symbol, candle)
        return candle

    def _emit_candle(self, symbol: str, candle: Candle) -> None:
        self.on_candle(symbol, candle)
        if candle.closed:
            self._last_closed_open_time[symbol] = max(
                self._last_closed_open_time.get(symbol, -1),
                candle.open_time,
            )

    async def run(self) -> None:
        self.bind_loop()
        delay = 1.0
        try:
            while not self._stop.is_set():
                connected_at: float | None = None
                try:
                    self.on_status("Connecting to Binance public market data...")
                    async with websockets.connect(
                        self.url, ping_interval=20, ping_timeout=20, close_timeout=5, max_queue=2048
                    ) as ws:
                        connected_at = time.monotonic()
                        self.on_status("Connected · public market data")
                        await self._backfill_after_connect()
                        last_received = time.monotonic()
                        stale_reported = False
                        while not self._stop.is_set():
                            try:
                                raw = await asyncio.wait_for(
                                    ws.recv(),
                                    timeout=min(1.0, self.stale_after_seconds / 2),
                                )
                            except TimeoutError:
                                if time.monotonic() - last_received >= self.stale_after_seconds:
                                    self.feed_stale = True
                                    if not stale_reported:
                                        feed_age = time.monotonic() - last_received
                                        self.on_status(
                                            "Stale feed · no Binance market events for "
                                            f"{feed_age:.1f}s (limit "
                                            f"{self.stale_after_seconds:.1f}s); reconnecting"
                                        )
                                        stale_reported = True
                                    break
                                continue
                            if raw is None:
                                break
                            if self._stop.is_set():
                                break
                            received_wall = time.time()
                            last_received = time.monotonic()
                            try:
                                message = json.loads(raw)
                            except json.JSONDecodeError:
                                self.on_status("Warning · malformed public market event")
                                continue
                            if not isinstance(message, dict):
                                self.on_status("Warning · malformed public market message")
                                continue
                            data = message.get("data", message)
                            if not isinstance(data, dict):
                                self.on_status("Warning · malformed public market event")
                                continue
                            stream_name = str(message.get("stream", ""))
                            event_type = str(data.get("e", ""))
                            if not event_type and "bids" in data and "asks" in data:
                                event_type = "depthSnapshot"
                            if event_type not in {
                                "kline",
                                "aggTrade",
                                "bookTicker",
                                "depthUpdate",
                                "depthSnapshot",
                            }:
                                continue
                            try:
                                event_time = int(str(data.get("E", int(received_wall * 1000))))
                            except ValueError:
                                self.on_status("Warning · malformed Binance event timestamp")
                                continue
                            event_age = received_wall - event_time / 1000
                            latency_ms = max(0, event_age * 1000)
                            if latency_ms > 1500:
                                self.on_status("Delayed · latency circuit breaker active")
                            event_id: str | int = event_time
                            if event_type == "aggTrade":
                                event_id = str(data.get("a", event_time))
                            elif event_type == "depthSnapshot":
                                event_id = str(data.get("lastUpdateId", event_time))
                            elif event_type in ("bookTicker", "depthUpdate"):
                                event_id = str(data.get("u", event_time))
                            elif event_type == "kline":
                                kline = data.get("k")
                                fingerprint = hashlib.sha256(
                                    json.dumps(
                                        kline, sort_keys=True, separators=(",", ":"), default=str
                                    ).encode("utf-8")
                                ).hexdigest()
                                open_time = kline.get("t", event_time) if isinstance(kline, dict) else event_time
                                event_id = f"{open_time}:{fingerprint}"
                            symbol = str(data.get("s", "") or stream_name.split("@", 1)[0]).upper()
                            if symbol not in self._normalized_symbols:
                                continue
                            key = (f"{symbol}:{event_type}", event_id)
                            if not self._remember_event(key):
                                if event_age <= self.stale_after_seconds:
                                    last_received = time.monotonic()
                                    self.last_event_time = received_wall
                                    self.feed_stale = False
                                    self.on_market_event({
                                        "symbol": symbol,
                                        "event_type": event_type,
                                        "event_time": event_time,
                                        "latency_ms": latency_ms,
                                        "duplicate": True,
                                    })
                                continue
                            try:
                                sequence_gap, sequence_regression = self._sequence_status(
                                    symbol, event_type, data
                                )
                            except ValueError:
                                self.on_status(
                                    f"Warning · invalid {event_type} update sequence for {symbol}"
                                )
                                continue
                            if sequence_regression:
                                self.on_status(
                                    f"Out-of-order update ignored · {symbol} {event_type}"
                                )
                                continue
                            kline = data.get("k")
                            if event_type == "kline":
                                if not isinstance(kline, dict):
                                    self.on_status("Warning · malformed kline ignored")
                                    continue
                                if await self._handle_kline(symbol, kline) is None:
                                    continue
                            if event_age <= self.stale_after_seconds:
                                last_received = time.monotonic()
                                self.last_event_time = received_wall
                                self.feed_stale = False
                            self.on_market_event({
                                "symbol": symbol,
                                "event_type": event_type,
                                "event_time": event_time,
                                "latency_ms": latency_ms,
                                "bid": data.get("b"),
                                "bid_quantity": data.get("B"),
                                "ask": data.get("a"),
                                "ask_quantity": data.get("A"),
                                "last_price": data.get("c") or data.get("p"),
                                "quantity": data.get("q"),
                                "trade_id": data.get("a") if event_type == "aggTrade" else None,
                                "trade_time": data.get("T"),
                                "buyer_is_maker": data.get("m"),
                                "update_id": data.get("lastUpdateId") or data.get("u"),
                                "bids": data.get("bids"),
                                "asks": data.get("asks"),
                                "sequence_gap": sequence_gap,
                            })
                    if self._stop.is_set():
                        break
                    if connected_at is not None and time.monotonic() - connected_at >= 30:
                        delay = 1.0
                    self.on_status("Disconnected · reconnecting")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - any stream failure must reconnect safely
                    detail = " ".join(str(exc).split())
                    summary = type(exc).__name__
                    if detail:
                        summary = f"{summary}: {detail[:180]}"
                    self.on_status(f"Disconnected · reconnecting ({summary})")
                if self._stop.is_set():
                    break
                jitter = random.uniform(0, delay * 0.25)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=delay + jitter)
                except TimeoutError:
                    pass
                delay = min(delay * 2, 30)
        finally:
            self._loop = None
