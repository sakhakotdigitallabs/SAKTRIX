from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from saktrix.database import MarketDatabase
from saktrix.market_data import BinancePublicStream, Candle, CandleStore


def candle(open_time: int) -> Candle:
    return Candle(open_time, 10, 12, 9, 11, 100, open_time + 59_999, True)


class FakeSocket:
    def __init__(
        self,
        *,
        fail_on_receive: bool = False,
        on_failure: Callable[[], None] | None = None,
    ) -> None:
        self.fail_on_receive = fail_on_receive
        self.on_failure = on_failure

    async def recv(self) -> str:
        if self.fail_on_receive:
            if self.on_failure is not None:
                self.on_failure()
            raise OSError("simulated websocket disconnect")
        await asyncio.Future()
        raise AssertionError("unreachable")


class FakeConnection:
    def __init__(self, socket: object) -> None:
        self.socket = socket

    async def __aenter__(self) -> object:
        return self.socket

    async def __aexit__(self, *_args: object) -> None:
        return None


def test_reconnect_backfills_from_last_closed_bar(monkeypatch):
    connections = iter((
        FakeConnection(
            FakeSocket(
                fail_on_receive=True,
                on_failure=lambda: stream.seed_history("BTCUSDT", [candle(1_000)]),
            )
        ),
        FakeConnection(FakeSocket()),
    ))
    connect_count = 0

    def connect(*_args: object, **_kwargs: object) -> FakeConnection:
        nonlocal connect_count
        connect_count += 1
        return next(connections)

    monkeypatch.setattr("saktrix.market_data.websockets.connect", connect)
    monkeypatch.setattr("saktrix.market_data.random.uniform", lambda _low, _high: 0)
    backfill_requests: list[tuple[str, str, int, int]] = []
    statuses: list[str] = []
    recovered = candle(61_000)
    stream: BinancePublicStream

    async def rest_backfill(
        symbol: str, interval: str, start_time: int, end_time: int
    ) -> list[Candle]:
        backfill_requests.append((symbol, interval, start_time, end_time))
        return [recovered]

    def on_candle(_symbol: str, value: Candle) -> None:
        assert value == recovered
        stream.stop()

    stream = BinancePublicStream(
        symbols=("BTCUSDT",),
        interval="1m",
        on_candle=on_candle,
        on_status=statuses.append,
        rest_backfill=rest_backfill,
    )
    asyncio.run(stream.run())

    assert connect_count == 2
    assert backfill_requests
    assert backfill_requests[0][:3] == ("BTCUSDT", "1m", 61_000)
    assert backfill_requests[0][3] >= backfill_requests[0][2]
    assert any("OSError: simulated websocket disconnect" in status for status in statuses)


def test_malformed_frames_do_not_keep_a_stale_feed_alive(monkeypatch):
    class MalformedSocket:
        async def recv(self) -> str:
            await asyncio.sleep(0.005)
            return "{malformed"

    monkeypatch.setattr(
        "saktrix.market_data.websockets.connect",
        lambda *_args, **_kwargs: FakeConnection(MalformedSocket()),
    )
    statuses: list[str] = []
    stream: BinancePublicStream

    def on_status(status: str) -> None:
        statuses.append(status)
        if status.startswith("Stale feed"):
            stream.stop()

    stream = BinancePublicStream(
        symbols=("BTCUSDT",),
        interval="1m",
        on_status=on_status,
        stale_after_seconds=0.03,
    )
    asyncio.run(stream.run())

    assert stream.feed_stale
    assert stream.last_event_time is None
    assert sum(status.startswith("Stale feed") for status in statuses) == 1


def test_fresh_duplicate_frame_keeps_transport_fresh_without_reprocessing(monkeypatch):
    payload = (
        '{"stream":"btcusdt@bookTicker","data":{"e":"bookTicker",'
        f'"E":{int(time.time() * 1000)},"s":"BTCUSDT","u":10,'
        '"b":"100","B":"1","a":"101","A":"1"}}'
    )

    class DuplicateSocket:
        def __init__(self) -> None:
            self.messages = [payload, payload]

        async def recv(self) -> str:
            if not self.messages:
                await asyncio.Future()
            return self.messages.pop(0)

    monkeypatch.setattr(
        "saktrix.market_data.websockets.connect",
        lambda *_args, **_kwargs: FakeConnection(DuplicateSocket()),
    )
    market_events: list[dict[str, object]] = []
    stream: BinancePublicStream

    def on_market_event(event: dict) -> None:
        market_events.append(event)
        if event.get("duplicate") is True:
            stream.stop()

    stream = BinancePublicStream(
        symbols=("BTCUSDT",),
        interval="1m",
        on_market_event=on_market_event,
        stale_after_seconds=1,
    )
    asyncio.run(stream.run())

    assert len(market_events) == 2
    assert market_events[0].get("duplicate") is None
    assert market_events[1]["duplicate"] is True
    assert stream.last_event_time is not None
    assert not stream.feed_stale


def test_sequence_gaps_and_regressions_are_detected():
    stream = BinancePublicStream(symbols=("BTCUSDT",), interval="1m")

    assert stream._sequence_status("BTCUSDT", "bookTicker", {"u": 10}) == (False, False)
    assert stream._sequence_status("BTCUSDT", "bookTicker", {"u": 12}) == (True, False)
    assert stream._sequence_status("BTCUSDT", "bookTicker", {"u": 11}) == (False, True)


def test_out_of_order_and_replayed_bars_persist_once(tmp_path):
    bars = [candle(120_000), candle(0), candle(60_000), candle(0)]
    store = CandleStore()
    database = MarketDatabase(tmp_path / "market.db")
    try:
        store.merge("BTCUSDT", "1m", bars)
        first_write_count = database.upsert_many("BTCUSDT", "1m", bars)
        replay_write_count = database.upsert_many("BTCUSDT", "1m", bars)

        assert [item.open_time for item in store.get("BTCUSDT", "1m")] == [
            0,
            60_000,
            120_000,
        ]
        assert first_write_count == 3
        assert replay_write_count == 0
        assert [item.open_time for item in database.get_candles("BTCUSDT", "1m")] == [
            0,
            60_000,
            120_000,
        ]
    finally:
        database.close()
