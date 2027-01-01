from __future__ import annotations

from .models import StrategyDecision


def explain(decision: StrategyDecision) -> str:
    if decision.accepted:
        setup = f"SAKTRIX identified a possible {decision.symbol} {decision.strategy} research opportunity."
    else:
        setup = f"SAKTRIX did not identify an actionable {decision.symbol} {decision.strategy} setup."
    return (
        f"{setup} The market regime is {decision.regime}. "
        f"The research score is {decision.score.total}/100. "
        + ("Entry conditions passed the hard filters." if decision.accepted
           else "Rejection reasons: " + "; ".join(decision.reasons) + ".")
        + " This is research only and no order has been placed."
    )
