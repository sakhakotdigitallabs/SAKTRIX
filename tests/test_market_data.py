from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import httpx
import pytest
from PySide6.QtWidgets import QApplication

from saktrix.database import MarketDatabase
from saktrix.indicators import atr, ema, rsi, volume_average, vwap
from saktrix.market_data import (
    Candle,
    CandleStore,
    calculate_spread,
    fetch_history_paginated,
    fetch_klines,
    liquidity_class,
    parse_binance_candle,
    validate_ohlcv,
)
from saktrix.paper import PaperPortfolio


def candle(open_time: int = 1000, close: float = 11) -> Candle:
    return Candle(open_time, 10, 12, 9, close, 100, open_time + 60000, True)


def test_parse_binance_candle():
    candle_value = parse_binance_candle([1000, "10", "12", "9", "11", "100", "2000"])
    assert candle_value == Candle(1000, 10, 12, 9, 11, 100, 2000, True)


@pytest.mark.parametrize("row", [
    [1000],
    [1000, "bad", "12", "9", "11", "100"],
    [1000, "10", "8", "9", "11", "100"],
])
def test_parse_rejects_malformed_candles(row):
    with pytest.raises(ValueError):
        parse_binance_candle(row)


def test_timestamp_validation_rejects_negative_time():
    with pytest.raises(ValueError):
        validate_ohlcv(-1, 10, 12, 9, 11, 100)


def test_candle_store_deduplicates_and_updates_closed_state():
    store = CandleStore()
    first = candle(1000, 10)
    newer = candle(1000, 12)
    store.upsert("BTCUSDT", "15m", first)
    store.upsert("BTCUSDT", "15m", newer)
    assert len(store.get("BTCUSDT", "15m")) == 1
    assert store.get("BTCUSDT", "15m")[0].close == 12


def test_fetch_klines_mocked_exchange(monkeypatch):
    payload = [[1000, "10", "12", "9", "11", "100", "2000"]]
    async def handler(request):
        return httpx.Response(200, json=payload)
    transport = httpx.MockTransport(handler)
    async def run():
        async with httpx.AsyncClient(transport=transport) as client:
            return await fetch_klines("BTCUSDT", "15m", client=client)
    result = asyncio.run(run())
    assert result[0].close == 11


def test_fetch_history_pagination_merges_duplicates(monkeypatch):
    calls = 0
    async def fake_fetch(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return [candle(2000, 12), candle(3000, 13)]
        return [candle(1000, 11), candle(2000, 12)]
    from saktrix import market_data
    monkeypatch.setattr(market_data, "fetch_klines", fake_fetch)
    result = asyncio.run(fetch_history_paginated("BTCUSDT", "15m", 3))
    assert len({item.open_time for item in result}) == 3


def test_ema_calculation():
    values = ema([10, 11, 12, 13], 3)
    assert len(values) == 4
    assert 11 < values[-1] < 13


def test_rsi_calculation():
    values = rsi([1, 2, 3, 4, 5], 14)
    assert len(values) == 5
    assert values[-1] > 90


def test_atr_calculation():
    result = atr([12, 13, 14], [9, 10, 11], [11, 12, 13], 3)
    assert len(result) == 3
    assert all(value >= 0 for value in result)


def test_vwap_calculation():
    result = vwap([12, 13], [9, 10], [11, 12], [100, 100])
    assert len(result) == 2
    assert result[-1] > 0


def test_volume_average():
    assert volume_average([10, 20, 30], 2) == [10, 15, 25]


def test_paper_invalid_minimum_notional(tmp_path):
    portfolio = PaperPortfolio(tmp_path / "ledger.jsonl")
    accepted, reason = portfolio.buy("BTCUSDT", 0.00001, 100, minimum_notional=5)
    assert not accepted
    assert "below the configured minimum" in reason


def test_paper_balance_fee_and_unrealized(tmp_path):
    portfolio = PaperPortfolio(tmp_path / "ledger.jsonl", balance=10)
    accepted, _ = portfolio.buy("BTCUSDT", 1, 2, fee_rate=0.001, minimum_notional=1)
    assert accepted
    assert portfolio.usdt == pytest.approx(7.998)
    assert portfolio.unrealized_pnl({"BTCUSDT": 3}) == pytest.approx(1)
    assert float(portfolio.account_value({"BTCUSDT": 3})) == pytest.approx(10.998)


def test_database_insert_upsert_and_persistence(tmp_path):
    path = tmp_path / "market.db"
    database = MarketDatabase(path)
    database.upsert_candle("BTCUSDT", "15m", candle(1000, 11))
    database.upsert_candle("BTCUSDT", "15m", candle(1000, 12))
    database.close()

    reopened = MarketDatabase(path)
    assert reopened.count("BTCUSDT", "15m") == 1
    assert reopened.get_candles("BTCUSDT", "15m")[0].close == 12
    reopened.close()


def test_database_missing_intervals(tmp_path):
    database = MarketDatabase(tmp_path / "market.db")
    database.upsert_candle("ETHUSDT", "1m", candle(60_000, 11))
    missing = database.find_missing_intervals("ETHUSDT", "1m", 60_000, 240_000)
    assert missing == [120_000, 180_000, 240_000]
    database.close()


def test_database_accepts_valid_discovered_spot_symbols(tmp_path):
    database = MarketDatabase(tmp_path / "market.db")
    database.upsert_candle("dogeusdt", "1m", candle(60_000, 11))
    assert database.count("DOGEUSDT", "1m") == 1
    database.close()


def test_database_duplicate_identity_and_backup(tmp_path):
    database = MarketDatabase(tmp_path / "market.db")
    database.upsert_many("BTCUSDT", "1m", [candle(1000), candle(1000)])
    assert database.count("BTCUSDT", "1m") == 1
    backup = database.backup(tmp_path / "backup.db")
    assert backup.exists()
    database.close()


def test_database_corruption_recovery(tmp_path):
    path = tmp_path / "market.db"
    path.write_text("not a sqlite database", encoding="utf-8")
    database = MarketDatabase(path)
    assert database.count() == 0
    assert list(tmp_path.glob("market.db.corrupt-*"))
    database.close()


def test_database_transaction_rollback(tmp_path):
    database = MarketDatabase(tmp_path / "market.db")
    savepoint = "saktrix_test"
    database.connection.execute("SAVEPOINT " + savepoint)
    database.connection.execute(
        """
        INSERT INTO candles(
            symbol, interval_name, open_time, close_time,
            open, high, low, close, volume, closed, source, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("BTCUSDT", "1m", 1000, 1060000, 10, 12, 9, 11, 100, 1, "test", 1000),
    )
    database.connection.execute("ROLLBACK TO " + savepoint)
    database.connection.execute("RELEASE " + savepoint)
    assert database.count("BTCUSDT", "1m") == 0
    database.close()


def test_backfill_candle_does_not_refresh_market_event_age():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    from saktrix.app import MainWindow

    class ItemSink:
        def setItem(self, *_args):
            pass

    class TextSink:
        def setText(self, *_args):
            pass

    class Portfolio:
        def unrealized_pnl(self, _prices):
            return 0

    window_state = SimpleNamespace(
        store=CandleStore(),
        latest={},
        tickers={},
        market_symbols=("BTCUSDT", "ETHUSDT"),
        selected_symbol="BTCUSDT",
        last_event_wall=None,
        last_latency_ms=0,
        last_orderflow_render=999_999_999.0,
        monitor=SimpleNamespace(update_market=lambda *_args, **_kwargs: None),
        refresh_market_watch=lambda: None,
        schedule_market_ui_update=lambda: None,
        refresh_paper_trading=lambda: None,
        table=ItemSink(),
        markets_table=ItemSink(),
        portfolio=Portfolio(),
        pnl=SimpleNamespace(value=TextSink()),
    )
    MainWindow.update_market_event(
        window_state,
        {"symbol": "ETHUSDT", "event_type": "bookTicker", "bid": 10, "ask": 11},
    )
    event_time = window_state.tickers["ETHUSDT"]["event_time"]

    MainWindow.update_candle(window_state, "ETHUSDT", "1m", candle(1_000))

    assert window_state.tickers["ETHUSDT"]["event_time"] == event_time


def test_spread_calculation():
    absolute, percentage, mid = calculate_spread(100, 101)
    assert absolute == pytest.approx(1)
    assert percentage == pytest.approx(100 / 100.5)
    assert mid == pytest.approx(100.5)


def test_missing_or_invalid_spread():
    assert calculate_spread(None, 101) == (None, None, None)
    assert calculate_spread(102, 101) == (None, None, None)
    assert liquidity_class(None, 20_000_000, 0.01) == "Unavailable"


def test_liquidity_threshold_is_transparent():
    assert liquidity_class(100, 20_000_000, 0.1) == "Observed liquidity"
    assert liquidity_class(100, 1_000_000, 0.1) == "Low observed liquidity"
    assert liquidity_class(100, 20_000_000, 0.6) == "Unfavourable liquidity"


def test_indicator_reference_values():
    ema_values = ema([1, 2, 3], 2)
    assert ema_values == pytest.approx([1, 5 / 3, 23 / 9])
    atr_values = atr([12, 13, 14], [9, 10, 11], [11, 12, 13], 3)
    assert len(atr_values) == 3
    assert all(value >= 0 for value in atr_values)
    assert vwap([12, 13], [9, 10], [11, 12], [100, 100]) == pytest.approx([10.6666666667, 11.1666666667])
    assert volume_average([10, 20, 30], 2) == [10, 15, 25]


def test_indicators_reject_missing_or_nonfinite_values():
    with pytest.raises(ValueError):
        ema([1, float("nan")], 2)
    with pytest.raises(ValueError):
        rsi([1, float("inf")], 14)
    with pytest.raises(ValueError):
        vwap([12], [9], [11], [-1])


def test_chart_interaction_state_and_reset():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    chart = __import__("saktrix.app", fromlist=["CandleChart"]).CandleChart()
    chart.set_candles([candle(1000 + index * 900_000) for index in range(100)])
    chart.reset_view()
    assert chart.visible_start == 0
    assert chart.visible_end == 100
    chart.set_indicator_visibility("ema20", False)
    assert chart.show_ema20 is False
    chart.reset_view()
    assert chart.visible_end == 100


def test_live_trading_environment_fails_closed(monkeypatch):
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    from saktrix.app import main
    with pytest.raises(SystemExit, match="live trading"):
        main()
