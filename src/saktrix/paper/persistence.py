from __future__ import annotations

import json
from pathlib import Path

from ..user_data import user_data_path
from .portfolio import PaperPortfolio


def save_portfolio_snapshot(
    portfolio: PaperPortfolio,
    path: str | Path | None = None,
) -> None:
    target = (
        Path(path) if path is not None else user_data_path("data/paper_snapshot.json")
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    snapshot = {
        "simulation": True,
        "initial_equity": str(portfolio.initial_equity),
        "available_usdt": str(portfolio.available_usdt),
        "realized_pnl": str(portfolio.realized_pnl),
        "accumulated_fee": str(portfolio.accumulated_fee),
        "positions": {
            symbol: {
                "quantity": str(position.quantity),
                "average_entry": str(position.average_entry),
                "stop": str(position.stop) if position.stop is not None else None,
                "target": str(position.target) if position.target is not None else None,
                "accumulated_fee": str(position.accumulated_fee),
            }
            for symbol, position in portfolio.positions.items()
        },
    }
    target.write_text(json.dumps(snapshot, sort_keys=True, indent=2), encoding="utf-8")


def recover_and_verify(portfolio: PaperPortfolio) -> tuple[bool, str]:
    replayed = portfolio.ledger.replay_balance(portfolio.initial_equity)
    if replayed != portfolio.available_usdt:
        return False, "Startup recovery mismatch: ledger replay differs from the current paper balance."
    consistent, reason = portfolio.reconcile()
    if not consistent:
        return False, reason
    return True, "Paper portfolio startup recovery is consistent."
