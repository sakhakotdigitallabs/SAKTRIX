from __future__ import annotations

import os
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import ClassVar
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx

from ..ingestion.deduplicator import deduplicate_articles
from ..models import NewsArticle, ProviderHealth, SourceTier
from ..research.news_analyzer import analyze_article

MAX_FEED_BYTES = 1_000_000


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if text:
            self.parts.append(text)


def _plain_text(value: str, maximum: int = 1200) -> str:
    parser = _TextExtractor()
    parser.feed(value[:MAX_FEED_BYTES])
    return " ".join(parser.parts)[:maximum]


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].casefold()


def _child_text(element: ElementTree.Element, name: str) -> str:
    child = next((item for item in element if _local_name(item.tag) == name), None)
    return "".join(child.itertext()).strip() if child is not None else ""


class RSSNewsConnector:
    """Reads published RSS feeds only; does not crawl article pages."""

    FEEDS: ClassVar[dict[str, tuple[str, str, SourceTier, bool]]] = {
        "Federal Reserve": (
            "https://www.federalreserve.gov/feeds/press_all.xml",
            "federalreserve.gov",
            SourceTier.OFFICIAL,
            False,
        ),
        "SEC": (
            "https://www.sec.gov/news/pressreleases.rss",
            "sec.gov",
            SourceTier.OFFICIAL,
            True,
        ),
        "Cointelegraph": (
            "https://cointelegraph.com/rss",
            "cointelegraph.com",
            SourceTier.NEWS,
            False,
        ),
    }

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        minimum_interval_seconds: float = 300,
    ) -> None:
        if minimum_interval_seconds < 0:
            raise ValueError("Feed interval must be non-negative")
        self.client = client
        self.minimum_interval_seconds = minimum_interval_seconds
        self._last_fetch: dict[str, float] = {}

    def health(self, source: str) -> ProviderHealth:
        if source not in self.FEEDS:
            raise ValueError(f"Unsupported RSS provider: {source}")
        requires_user_agent = self.FEEDS[source][3]
        if requires_user_agent:
            try:
                self._user_agent(source)
            except ValueError:
                return ProviderHealth(
                    source,
                    False,
                    "Unavailable: configure a valid SAKTRIX_SEC_USER_AGENT.",
                )
        return ProviderHealth(source, True, "Published RSS feed; retrieval does not imply endorsement.")

    @staticmethod
    def _user_agent(source: str) -> str:
        if source != "SEC":
            return "SAKTRIX public RSS reader"
        value = os.getenv("SAKTRIX_SEC_USER_AGENT", "")
        if (
            not value
            or len(value) > 256
            or any(ord(character) < 32 or ord(character) == 127 for character in value)
        ):
            raise ValueError("SEC User-Agent must be 1-256 printable characters")
        return value

    async def fetch(self, source: str, now_monotonic: float | None = None) -> list[NewsArticle]:
        if source not in self.FEEDS:
            raise ValueError(f"Unsupported RSS provider: {source}")
        feed_url, allowed_host, tier, _requires_user_agent = self.FEEDS[source]
        user_agent = self._user_agent(source)
        current = time.monotonic() if now_monotonic is None else now_monotonic
        previous = self._last_fetch.get(source)
        if previous is not None and current - previous < self.minimum_interval_seconds:
            raise RuntimeError(f"{source} RSS rate limit: minimum polling interval has not elapsed")
        self._last_fetch[source] = current
        owns_client = self.client is None
        client = self.client or httpx.AsyncClient(timeout=12, follow_redirects=False)
        try:
            chunks: list[bytes] = []
            content_length = 0
            async with client.stream(
                "GET",
                feed_url,
                headers={"User-Agent": user_agent, "Accept": "application/rss+xml, application/xml"},
            ) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes():
                    content_length += len(chunk)
                    if content_length > MAX_FEED_BYTES:
                        raise ValueError(f"{source} RSS payload exceeds the 1 MB safety limit")
                    chunks.append(chunk)
            return deduplicate_articles(
                self._parse_feed(source, tier, allowed_host, b"".join(chunks), datetime.now(UTC))
            )
        finally:
            if owns_client:
                await client.aclose()

    @classmethod
    def _parse_feed(
        cls,
        source: str,
        tier: SourceTier,
        allowed_host: str,
        content: bytes,
        retrieved_at: datetime,
    ) -> list[NewsArticle]:
        try:
            root = ElementTree.fromstring(content)
        except ElementTree.ParseError as exc:
            raise ValueError(f"{source} returned malformed RSS/XML") from exc
        articles: list[NewsArticle] = []
        for item in (node for node in root.iter() if _local_name(node.tag) == "item"):
            title = _child_text(item, "title")
            link = _child_text(item, "link")
            if not link:
                guid = _child_text(item, "guid")
                link = guid if guid.startswith("https://") else ""
            parsed_url = urlsplit(link)
            if (
                not title
                or parsed_url.scheme != "https"
                or parsed_url.hostname is None
                or not (
                    parsed_url.hostname.lower() == allowed_host
                    or parsed_url.hostname.lower().endswith(f".{allowed_host}")
                )
            ):
                raise ValueError(f"{source} RSS item is missing a valid source-domain title or URL")
            published = _child_text(item, "pubdate") or _child_text(item, "published") or _child_text(item, "updated")
            try:
                published_at = parsedate_to_datetime(published) if published else None
                if published_at is None:
                    raise ValueError("Publication timestamp is missing")
                if published_at.tzinfo is None:
                    published_at = published_at.replace(tzinfo=UTC)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"{source} RSS item has an invalid publication timestamp") from exc
            description = _child_text(item, "description") or _child_text(item, "summary")
            article = NewsArticle(
                source=source,
                tier=tier,
                headline=_plain_text(title, 512),
                url=link,
                published_at=published_at.astimezone(UTC),
                retrieved_at=retrieved_at,
                summary=_plain_text(description),
            )
            articles.append(analyze_article(article))
        return articles
