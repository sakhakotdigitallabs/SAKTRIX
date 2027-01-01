from __future__ import annotations

from .transfer_classifier import WalletLabel


class WalletTracker:
    """Stores externally sourced labels; it does not guess wallet identities."""

    def __init__(self) -> None:
        self._labels: dict[tuple[str, str], WalletLabel] = {}

    def add_label(self, chain: str, label: WalletLabel) -> None:
        self._labels[(chain.lower(), label.address.lower())] = label

    def lookup(self, chain: str, address: str) -> WalletLabel | None:
        return self._labels.get((chain.lower(), address.lower()))

    def provenance(self, chain: str, address: str) -> str | None:
        label = self.lookup(chain, address)
        return label.source if label else None
