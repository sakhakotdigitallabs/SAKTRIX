from __future__ import annotations

import re

from ..models import NewsArticle

_CATEGORIES: dict[str, tuple[str, ...]] = {
    "Exchange announcement": ("binance", "exchange", "trading pairs", "listing", "delisting"),
    "Regulatory": ("sec ", "regulator", "regulation", "lawsuit", "court", "compliance"),
    "Macroeconomic": ("federal reserve", "fed ", "interest rate", "inflation", "employment", "gdp"),
    "ETF": (" etf", "exchange-traded fund", "fund flows"),
    "Network incident": ("outage", "network halt", "consensus failure"),
    "Protocol upgrade": ("upgrade", "hard fork", "mainnet"),
    "Security incident": ("hack", "exploit", "breach", "vulnerability"),
    "Major market development": ("bitcoin", "ethereum", "crypto", "cryptocurrency"),
}


def classify_article(headline: str, summary: str = "") -> tuple[str, tuple[str, ...]]:
    text = f"{headline} {summary}".casefold()
    category = next(
        (label for label, terms in _CATEGORIES.items() if any(term in text for term in terms)),
        "Unclassified",
    )
    assets: list[str] = []
    if re.search(r"\b(bitcoin|btc)\b", text):
        assets.append("BTC")
    if re.search(r"\b(ethereum|ether|eth)\b", text):
        assets.append("ETH")
    return category, tuple(assets)


def analyze_article(article: NewsArticle) -> NewsArticle:
    category, assets = classify_article(article.headline, article.summary)
    return NewsArticle(
        source=article.source,
        tier=article.tier,
        headline=article.headline,
        url=article.url,
        published_at=article.published_at,
        retrieved_at=article.retrieved_at,
        summary=article.summary,
        assets=assets,
        category=category,
        duplicate_of=article.duplicate_of,
    )
