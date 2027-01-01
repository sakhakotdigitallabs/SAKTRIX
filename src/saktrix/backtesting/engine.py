from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from saktrix.market_data import Candle


@dataclass(frozen=True)
class Fill:
    timestamp_ms: int
    side: str
    quantity: Decimal
    price: Decimal
    fee: Decimal
    slippage: Decimal


@dataclass
class BacktestTrade:
    entry_time_ms: int
    exit_time_ms: int
    entry: Decimal
    exit: Decimal
    quantity: Decimal
    fee: Decimal
    slippage: Decimal
    reason: str

    @property
    def pnl(self) -> Decimal:
        return (self.exit - self.entry) * self.quantity - self.fee - self.slippage


@dataclass(frozen=True)
class BacktestPosition:
    entry_time_ms: int
    entry: Decimal
    quantity: Decimal
    stop: Decimal
    target: Decimal
    entry_fee: Decimal
    entry_slippage: Decimal


@dataclass(frozen=True)
class BacktestResult:
    starting_equity: Decimal
    ending_equity: Decimal
    trades: list[BacktestTrade]


def run_backtest(
    candles: list[Candle],
    starting_equity: Decimal = Decimal(1),
    fee_rate: Decimal = Decimal("0.001"),
    slippage_rate: Decimal = Decimal("0.0005"),
    spread_pct: Decimal = Decimal("0.0005"),
) -> BacktestResult:
    if not candles:
        return BacktestResult(starting_equity, starting_equity, [])
    equity = starting_equity
    trades: list[BacktestTrade] = []
    position: BacktestPosition | None = None
    for index, candle in enumerate(candles):
        if position is None:
            if index + 1 >= len(candles):
                break
            previous = candles[index - 1] if index else candle
            if candle.close <= previous.close or index < 20:
                continue
            entry = Decimal(str(candle.close)) * (Decimal(1) + slippage_rate + spread_pct / Decimal(100))
            stop = Decimal(str(candle.low))
            distance = entry - stop
            if distance <= 0:
                continue
            risk_budget = equity * Decimal("0.005")
            quantity = risk_budget / distance
            notional = quantity * entry
            fee = notional * fee_rate
            if notional + fee > equity:
                continue
            equity -= fee
            position = BacktestPosition(
                candle.open_time,
                entry,
                quantity,
                stop,
                entry + distance * Decimal(2),
                fee,
                notional * slippage_rate,
            )
            continue
        high = Decimal(str(candle.high))
        low = Decimal(str(candle.low))
        stop = position.stop
        target = position.target
        quantity = position.quantity
        entry = position.entry
        exit_price: Decimal | None = None
        reason = ""
        if low <= stop:
            exit_price = stop * (Decimal(1) - slippage_rate)
            reason = "stop"
        elif high >= target:
            exit_price = target * (Decimal(1) - slippage_rate)
            reason = "target"
        if exit_price is None:
            continue
        fee = position.entry_fee + exit_price * quantity * fee_rate
        slippage = position.entry_slippage + exit_price * quantity * slippage_rate
        pnl = (exit_price - entry) * quantity - fee - slippage
        equity += pnl
        trades.append(BacktestTrade(
            position.entry_time_ms,
            candle.open_time,
            entry,
            exit_price,
            quantity,
            fee,
            slippage,
            reason,
        ))
        position = None
    return BacktestResult(starting_equity, equity, trades)
