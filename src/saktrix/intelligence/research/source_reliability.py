from __future__ import annotations

from ..models import SourceTier

TIER_DESCRIPTIONS: dict[SourceTier, str] = {
    SourceTier.OFFICIAL: "Official exchange, regulator, government, or primary-record source",
    SourceTier.DATA_PROVIDER: "Market/on-chain data provider with documented methodology",
    SourceTier.NEWS: "Established financial or crypto news organization",
    SourceTier.COMMENTARY: "Analyst commentary or social media; never independently authorizing",
}


def source_tier_weight(tier: SourceTier) -> float:
    return {
        SourceTier.OFFICIAL: 1.0,
        SourceTier.DATA_PROVIDER: 0.8,
        SourceTier.NEWS: 0.6,
        SourceTier.COMMENTARY: 0.25,
    }[tier]


def can_independently_support_opportunity(tier: SourceTier) -> bool:
    return tier != SourceTier.COMMENTARY
