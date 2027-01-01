from __future__ import annotations

from .portfolio import PaperPortfolio


def reconcile_startup(portfolio: PaperPortfolio) -> tuple[bool, str]:
    replayed = portfolio.ledger.replay_balance(portfolio.initial_equity)
    if replayed != portfolio.available_usdt:
        return False, (
            f"Ledger replayed available USDT {replayed} but portfolio "
            f"state contains {portfolio.available_usdt}; balance not repaired."
        )
    for symbol, position in portfolio.positions.items():
        if position.quantity <= 0:
            return False, f"Reconciliation found invalid quantity for {symbol}."
    return True, "Startup reconciliation passed."
