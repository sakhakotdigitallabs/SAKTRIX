from __future__ import annotations

from decimal import Decimal

from .engine import BacktestTrade


def calculate_metrics(trades: list[BacktestTrade], starting_equity: Decimal, ending_equity: Decimal) -> dict[str, Decimal | int | float]:
    count = len(trades)
    wins = [trade.pnl for trade in trades if trade.pnl > 0]
    losses = [trade.pnl for trade in trades if trade.pnl < 0]
    gross_profit = sum(wins, Decimal(0))
    gross_loss = sum((abs(value) for value in losses), Decimal(0))
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else (Decimal(0) if gross_profit == 0 else Decimal("Infinity"))
    win_rate = Decimal(len(wins)) / Decimal(count) if count else Decimal(0)
    loss_rate = Decimal(len(losses)) / Decimal(count) if count else Decimal(0)
    average_win = gross_profit / Decimal(len(wins)) if wins else Decimal(0)
    average_loss = gross_loss / Decimal(len(losses)) if losses else Decimal(0)
    fee_expenditure = sum((trade.fee for trade in trades), Decimal(0))
    slippage_expenditure = sum((trade.slippage for trade in trades), Decimal(0))
    holding_period = (
        sum((Decimal(trade.exit_time_ms - trade.entry_time_ms) for trade in trades), Decimal(0)) / Decimal(count)
        if count else Decimal(0)
    )
    expectancy = win_rate * average_win - loss_rate * average_loss
    equity_curve = starting_equity
    peak = starting_equity
    maximum_drawdown = Decimal(0)
    for trade in trades:
        equity_curve += trade.pnl
        peak = max(peak, equity_curve)
        maximum_drawdown = max(maximum_drawdown, peak - equity_curve)
    return {
        "net_profit": ending_equity - starting_equity,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "win_rate": win_rate,
        "loss_rate": loss_rate,
        "profit_factor": profit_factor,
        "average_winning_trade": average_win,
        "average_losing_trade": average_loss,
        "total_trades": count,
        "fee_expenditure": fee_expenditure,
        "slippage_expenditure": slippage_expenditure,
        "maximum_drawdown": maximum_drawdown,
        "average_holding_period_ms": holding_period,
        "expectancy": expectancy,
        "return_pct": (ending_equity - starting_equity) / starting_equity if starting_equity > 0 else Decimal(0),
    }
