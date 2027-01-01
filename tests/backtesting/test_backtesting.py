from __future__ import annotations

from decimal import Decimal

from saktrix.backtesting.engine import run_backtest
from saktrix.backtesting.metrics import calculate_metrics
from saktrix.backtesting.validation import chronological_split, walk_forward
from saktrix.market_data import Candle
from saktrix.strategy.features import build_market_features


def synthetic_candles(count: int = 100) -> list[Candle]:
    result = []
    price = 100.0
    for index in range(count):
        if index < count // 2:
            price += 0.5
        else:
            price -= 0.1
        result.append(Candle(
            index * 900_000,
            price - 0.2,
            price + 0.5,
            price - 0.5,
            price,
            100,
            index * 900_000 + 899_999,
            True,
        ))
    return result


def test_backtest_runs_with_transaction_costs():
    result = run_backtest(synthetic_candles(), starting_equity=Decimal(100),
                          fee_rate=Decimal("0.001"), slippage_rate=Decimal("0.0005"))
    assert result.starting_equity == Decimal(100)
    assert isinstance(result.ending_equity, Decimal)


def test_legacy_backtest_can_trade_without_live_strategy_feature_history():
    """Pin the known legacy-backtest/live-engine difference without changing either."""
    bars = synthetic_candles(100)
    result = run_backtest(bars, starting_equity=Decimal(100))
    features = build_market_features(bars, "BTCUSDT")

    assert len(result.trades) == 1
    assert features is None


def test_zero_trade_metrics_have_safe_defaults():
    metrics = calculate_metrics([], Decimal(100), Decimal(100))
    assert metrics["total_trades"] == 0
    assert metrics["win_rate"] == Decimal(0)
    assert metrics["profit_factor"] == Decimal(0)


def test_chronological_split_never_shuffles():
    values = list(range(10))
    split = chronological_split(values, 0.7)
    assert split.train == [0, 1, 2, 3, 4, 5, 6]
    assert split.test == [7, 8, 9]


def test_walk_forward_boundaries_are_chronological():
    values = list(range(12))
    folds = walk_forward(values, 3)
    assert len(folds) == 3
    assert folds[0][0] == [0, 1, 2]
