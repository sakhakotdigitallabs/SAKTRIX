from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal

import pytest

from saktrix.execution.risk import OrderIntent
from saktrix.market_data import Candle, CandleStore
from saktrix.strategy.audit_logger import log_decision
from saktrix.strategy.configuration import StrategyConfig
from saktrix.strategy.features import build_market_features
from saktrix.strategy.indicators import (
    atr_from_candles,
    ema_from_candles,
    rsi_from_candles,
    vwap_from_candles,
)
from saktrix.strategy.models import MarketFeatures
from saktrix.strategy.regime import classify_regime
from saktrix.strategy.risk import assess_risk
from saktrix.strategy.scoring import score_feature_set
from saktrix.strategy.setups import momentum_continuation, trend_pullback, vwap_reclaim
from saktrix.strategy.signal_engine import evaluate_signals
from saktrix.strategy.signals import MarketSignal


def candles(count: int = 220, start: float = 100) -> list[Candle]:
    result = []
    price = start
    for index in range(count):
        price += 0.15
        result.append(Candle(
            index * 900_000,
            price - 0.1,
            price + 0.2,
            price - 0.2,
            price,
            100 + (index % 5),
            index * 900_000 + 899_999,
            True,
        ))
    return result


def features() -> MarketFeatures:
    return MarketFeatures(
        timestamp_ms=220 * 900_000,
        symbol="BTCUSDT",
        price=Decimal(133),
        ema20=Decimal(132),
        ema50=Decimal(130),
        ema200=Decimal(125),
        ema20_slope=Decimal("0.2"),
        rsi14=Decimal(65),
        atr14=Decimal(1),
        atr_pct=Decimal("0.75"),
        vwap=Decimal(131),
        relative_volume=Decimal("1.2"),
        spread_pct=Decimal("0.05"),
    )


def test_multi_timeframe_indicators_and_feature_calculation():
    values = candles()
    assert ema_from_candles(values, 20) is not None
    assert rsi_from_candles(values, 14) is not None
    assert atr_from_candles(values, 14) is not None
    assert vwap_from_candles(values) is not None


def test_historical_and_streamed_bars_produce_identical_strategy_decisions():
    historical_bars = candles()
    live_store = CandleStore()
    for bar in reversed(historical_bars):
        live_store.upsert("BTCUSDT", "15m", bar)

    historical_features = build_market_features(historical_bars, "BTCUSDT")
    live_features = build_market_features(live_store.get("BTCUSDT", "15m"), "BTCUSDT")
    assert historical_features is not None
    assert live_features == historical_features

    config = StrategyConfig()
    historical_decisions = evaluate_signals(
        historical_features,
        config,
        spread_pct=Decimal("0.05"),
        feed_age_seconds=1,
        completed_candle=True,
    )
    live_decisions = evaluate_signals(
        live_features,
        config,
        spread_pct=Decimal("0.05"),
        feed_age_seconds=1,
        completed_candle=True,
    )
    assert live_decisions == historical_decisions

    last_bar = historical_bars[-1]
    historical_signals = tuple(
        MarketSignal.from_decision(
            replace(decision, accepted=True),
            "15m",
            last_bar.close_time,
        )
        for decision in historical_decisions
    )
    streamed_signals = tuple(
        MarketSignal.from_decision(
            replace(decision, accepted=True),
            "15m",
            last_bar.close_time,
        )
        for decision in live_decisions
    )
    assert streamed_signals == historical_signals
    assert historical_features.timestamp_ms == last_bar.open_time
    assert all(signal.bar_close_ts == last_bar.close_time for signal in historical_signals)
    assert historical_features.timestamp_ms != historical_signals[0].bar_close_ts

    incomplete = Candle(
        last_bar.open_time + 900_000,
        10_000,
        11_000,
        9_000,
        10_500,
        1_000,
        last_bar.close_time + 900_000,
        False,
    )
    live_store.upsert("BTCUSDT", "15m", incomplete)
    assert build_market_features(
        live_store.get("BTCUSDT", "15m"), "BTCUSDT"
    ) == historical_features


def test_market_signal_maps_to_paper_order_intent():
    decision = evaluate_signals(
        features(),
        StrategyConfig(),
        spread_pct=Decimal("0.05"),
        feed_age_seconds=1,
        completed_candle=True,
    )[0]
    decision = replace(decision, accepted=True)
    signal = MarketSignal.from_decision(decision, "15m", 123_456)
    intent = signal.to_order_intent(Decimal("0.01"), Decimal(100))

    assert signal.asset == "BTCUSDT"
    assert signal.timeframe == "15m"
    assert signal.side == "BUY"
    assert signal.setup_type == decision.strategy
    assert signal.bar_close_ts == 123_456
    assert signal.correlation_id == intent.client_order_id
    assert isinstance(intent, OrderIntent)


@pytest.mark.parametrize("setup", [trend_pullback, momentum_continuation, vwap_reclaim])
def test_three_independent_strategies(setup):
    accepted, reasons, entry, stop = setup(features(), StrategyConfig())
    assert isinstance(accepted, bool)
    assert isinstance(reasons, tuple)
    if accepted:
        assert entry is not None
        assert stop is not None


def test_regime_classification_is_transparent():
    regime, confidence, reasons = classify_regime(features(), StrategyConfig())
    assert regime in {"Strong bullish trend", "Weak bullish trend", "Sideways market", "Bearish trend",
                      "High-volatility market", "Low-liquidity market", "Insufficient data"}
    assert 0 <= confidence <= 1
    assert reasons


def test_signal_score_is_reproducible_and_bounded():
    config = StrategyConfig()
    regime, _, _ = classify_regime(features(), config)
    score = score_feature_set(features(), config, regime)
    assert score.total == score_feature_set(features(), config, regime).total
    assert 0 <= score.total <= 100


def test_invalid_hard_filters_reject_entry():
    config = StrategyConfig()
    feature_set = features()
    decisions = evaluate_signals(
        feature_set,
        config,
        spread_pct=Decimal("0.11"),
        feed_age_seconds=6,
        completed_candle=True,
    )
    assert decisions
    assert all(not decision.accepted for decision in decisions)
    assert any("Spread exceeds" in reason for reason in decisions[0].reasons)
    assert any("stale" in reason for reason in decisions[0].reasons)


def test_incomplete_candle_rejected():
    decisions = evaluate_signals(features(), StrategyConfig(), spread_pct=Decimal("0.05"),
                                 feed_age_seconds=1, completed_candle=False)
    assert all(not decision.accepted for decision in decisions)


def test_setup_success_explanations_are_not_rejection_reasons(tmp_path):
    decisions = evaluate_signals(
        features(),
        StrategyConfig(),
        spread_pct=Decimal("0.05"),
        feed_age_seconds=1,
        completed_candle=True,
    )
    accepted = [item for item in decisions if item.strategy != "Trend Pullback"]

    assert len(accepted) == 2
    assert all(item.accepted for item in accepted)
    assert all(not item.reasons for item in accepted)

    path = tmp_path / "strategy-decisions.jsonl"
    log_decision(accepted[0], path)
    record = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert record["accepted"] is True
    assert record["rejection_reasons"] == []


def test_risk_gate_rejects_reserve_and_filter_limits():
    assessment = assess_risk(
        Decimal(1),
        Decimal(100),
        Decimal(99),
        StrategyConfig(),
        open_positions=1,
    )
    assert not assessment.accepted
    assert assessment.reasons


def test_risk_gate_position_size_is_deterministic():
    config = StrategyConfig()
    first = assess_risk(Decimal(100), Decimal(100), Decimal(99), config)
    second = assess_risk(Decimal(100), Decimal(100), Decimal(99), config)
    assert first == second
