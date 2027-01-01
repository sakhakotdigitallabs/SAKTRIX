from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..models import NewsArticle


def canonical_url(url: str) -> str:
    parsed = urlsplit(url)
    query = sorted(
        (key, value) for key, value in parse_qsl(parsed.query)
        if not key.lower().startswith("utm_")
    )
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), urlencode(query), ""))


def normalized_headline(headline: str) -> str:
    normalized = unicodedata.normalize("NFKC", headline).casefold()
    return re.sub(r"[\W_]+", " ", normalized, flags=re.UNICODE).strip()


def deduplicate_articles(articles: list[NewsArticle]) -> list[NewsArticle]:
    seen_urls: dict[str, NewsArticle] = {}
    retained: list[NewsArticle] = []
    for article in articles:
        url = canonical_url(article.url)
        prior = seen_urls.get(url)
        headline_key = normalized_headline(article.headline)
        if prior is None:
            for candidate in retained:
                if candidate.source != article.source and SequenceMatcher(
                    None, normalized_headline(candidate.headline), headline_key
                ).ratio() >= 0.94:
                    prior = candidate
                    break
        if prior is not None:
            retained.append(
                NewsArticle(
                    source=article.source,
                    tier=article.tier,
                    headline=article.headline,
                    url=article.url,
                    published_at=article.published_at,
                    retrieved_at=article.retrieved_at,
                    summary=article.summary,
                    assets=article.assets,
                    category=article.category,
                    duplicate_of=prior.event_id,
                )
            )
        else:
            seen_urls[url] = article
            retained.append(article)
    return retained
