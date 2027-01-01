from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from .transfer_classifier import TransferKind, TransferObservation, classify_transfer


@dataclass(frozen=True)
class ExchangeFlowSummary:
    deposits: Decimal
    withdrawals: Decimal
    internal_transfers: Decimal
    unknown_transfers: int
    interpretation: str


def summarize_exchange_flows(
    transfers: Iterable[TransferObservation],
) -> ExchangeFlowSummary:
    observations = list(transfers)
    asset_pairs = {(item.chain.casefold(), item.asset.casefold()) for item in observations}
    if len(asset_pairs) > 1:
        raise ValueError("Summarize exchange flows separately for each chain and asset")
    deposits = Decimal(0)
    withdrawals = Decimal(0)
    internal = Decimal(0)
    unknown = 0
    for transfer in observations:
        kind = classify_transfer(transfer.sender, transfer.receiver)
        if kind == TransferKind.EXCHANGE_DEPOSIT:
            deposits += transfer.quantity
        elif kind == TransferKind.EXCHANGE_WITHDRAWAL:
            withdrawals += transfer.quantity
        elif kind == TransferKind.INTERNAL_EXCHANGE:
            internal += transfer.quantity
        elif kind == TransferKind.UNKNOWN:
            unknown += 1
    return ExchangeFlowSummary(
        deposits=deposits,
        withdrawals=withdrawals,
        internal_transfers=internal,
        unknown_transfers=unknown,
        interpretation=(
            "Exchange transfer direction is descriptive only; it does not establish a sale, "
            "purchase, or holder intent."
        ),
    )
