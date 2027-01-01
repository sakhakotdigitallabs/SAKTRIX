from __future__ import annotations

import csv
import json
from decimal import Decimal
from pathlib import Path

from .portfolio import PaperPortfolio


def portfolio_report(portfolio: PaperPortfolio, prices: dict[str, Decimal] | None = None) -> dict[str, object]:
    prices = prices or {}
    equity = portfolio.account_value(prices)
    gross_profit = sum(
        (Decimal(str(trade["realized_pnl"])) for trade in portfolio.closed_trades
         if Decimal(str(trade["realized_pnl"])) > 0),
        Decimal(0),
    )
    gross_loss = sum(
        (abs(Decimal(str(trade["realized_pnl"]))) for trade in portfolio.closed_trades
         if Decimal(str(trade["realized_pnl"])) < 0),
        Decimal(0),
    )
    wins = sum(1 for trade in portfolio.closed_trades if Decimal(str(trade["realized_pnl"])) > 0)
    losses = sum(1 for trade in portfolio.closed_trades if Decimal(str(trade["realized_pnl"])) < 0)
    count = len(portfolio.closed_trades)
    equity_curve = [portfolio.initial_equity]
    curve_equity = portfolio.initial_equity
    peak = portfolio.initial_equity
    drawdown_curve: list[str] = []
    for trade in portfolio.closed_trades:
        curve_equity += Decimal(str(trade["realized_pnl"]))
        equity_curve.append(curve_equity)
        peak = max(peak, curve_equity)
        drawdown_curve.append(str(peak - curve_equity))
    return {
        "simulation": True,
        "starting_capital": str(portfolio.initial_equity),
        "ending_equity": str(equity),
        "net_profit": str(equity - portfolio.initial_equity),
        "gross_profit": str(gross_profit),
        "gross_loss": str(gross_loss),
        "win_rate": str(Decimal(wins) / Decimal(count) if count else Decimal(0)),
        "profit_factor": str(gross_profit / gross_loss if gross_loss > 0 else Decimal(0)),
        "expectancy": str(
            (gross_profit / Decimal(wins) if wins else Decimal(0)) *
            (Decimal(wins) / Decimal(count) if count else Decimal(0))
            -
            (gross_loss / Decimal(losses) if losses else Decimal(0)) *
            (Decimal(losses) / Decimal(count) if count else Decimal(0))
        ),
        "total_completed_trades": count,
        "open_positions": len(portfolio.positions),
        "accumulated_fees": str(portfolio.accumulated_fee),
        "available_usdt": str(portfolio.available_usdt),
        "equity_curve": [str(value) for value in equity_curve],
        "drawdown_curve": drawdown_curve,
    }


def export_report(portfolio: PaperPortfolio, directory: str | Path = "reports") -> tuple[Path, Path]:
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    report = portfolio_report(portfolio)
    json_path = target / "paper_report.json"
    json_path.write_text(json.dumps(report, sort_keys=True, indent=2), encoding="utf-8")
    csv_path = target / "paper_report.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["metric", "value"])
        for key, value in report.items():
            writer.writerow([key, value])
    return json_path, csv_path
