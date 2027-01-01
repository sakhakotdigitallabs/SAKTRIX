from __future__ import annotations

import json
from pathlib import Path

from ..user_data import user_data_path
from .models import StrategyDecision


def log_decision(
    decision: StrategyDecision,
    path: str | Path | None = None,
) -> None:
    target = (
        Path(path)
        if path is not None
        else user_data_path("logs/strategy-decisions.jsonl")
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp_ms": decision.timestamp_ms,
        "symbol": decision.symbol,
        "strategy": decision.strategy,
        "strategy_version": decision.strategy_version,
        "regime": decision.regime,
        "component_scores": {
            "trend": decision.score.trend,
            "momentum": decision.score.momentum,
            "volume": decision.score.volume,
            "vwap": decision.score.vwap,
            "regime": decision.score.regime,
            "liquidity": decision.score.liquidity,
            "total": decision.score.total,
        },
        "accepted": decision.accepted,
        "rejection_reasons": list(decision.reasons),
        "measurements": dict(decision.measurements),
    }
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
