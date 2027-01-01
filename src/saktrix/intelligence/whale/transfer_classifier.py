from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum


class TransferKind(StrEnum):
    WALLET_TO_WALLET = "wallet_to_wallet"
    EXCHANGE_DEPOSIT = "exchange_deposit"
    EXCHANGE_WITHDRAWAL = "exchange_withdrawal"
    INTERNAL_EXCHANGE = "internal_exchange"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class WalletLabel:
    address: str
    entity: str
    label: str
    source: str
    confidence: float

    def __post_init__(self) -> None:
        if not self.address or not self.entity or not self.source:
            raise ValueError("Wallet labels require address, entity, and source provenance")
        if not 0 <= self.confidence <= 1:
            raise ValueError("Wallet-label confidence must be between 0 and 1")


@dataclass(frozen=True)
class TransferObservation:
    chain: str
    asset: str
    transaction_hash: str
    block_time: datetime
    observed_at: datetime
    quantity: Decimal
    estimated_value_usd: Decimal | None
    source: str
    source_confidence: float
    sender: WalletLabel | None = None
    receiver: WalletLabel | None = None

    def __post_init__(self) -> None:
        if not all((self.chain, self.asset, self.transaction_hash, self.source)):
            raise ValueError("Transfer must identify its chain, asset, transaction, and source")
        if self.asset.upper() not in ("BTC", "ETH"):
            raise ValueError("On-chain transfer research is limited to BTC and ETH")
        if (
            not self.quantity.is_finite()
            or self.quantity <= 0
            or (
                self.estimated_value_usd is not None
                and (
                    not self.estimated_value_usd.is_finite()
                    or self.estimated_value_usd < 0
                )
            )
        ):
            raise ValueError("Transfer quantities must be positive and estimated value non-negative")
        if not 0 <= self.source_confidence <= 1:
            raise ValueError("Source confidence must be between 0 and 1")
        for value in (self.block_time, self.observed_at):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("Transfer times must be timezone-aware")


def classify_transfer(
    sender: WalletLabel | None,
    receiver: WalletLabel | None,
) -> TransferKind:
    if sender is None or receiver is None:
        return TransferKind.UNKNOWN
    sender_exchange = sender.label.lower() == "exchange"
    receiver_exchange = receiver.label.lower() == "exchange"
    if sender_exchange and receiver_exchange:
        return TransferKind.INTERNAL_EXCHANGE if sender.entity == receiver.entity else TransferKind.UNKNOWN
    if receiver_exchange:
        return TransferKind.EXCHANGE_DEPOSIT
    if sender_exchange:
        return TransferKind.EXCHANGE_WITHDRAWAL
    return TransferKind.WALLET_TO_WALLET
