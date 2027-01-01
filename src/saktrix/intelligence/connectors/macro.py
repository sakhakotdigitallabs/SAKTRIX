from __future__ import annotations

from .news import RSSNewsConnector


class MacroFeedConnector:
    """Official Federal Reserve RSS; no event calendar is inferred from headlines."""

    source = "Federal Reserve"

    def __init__(self, news: RSSNewsConnector | None = None) -> None:
        self.news = news or RSSNewsConnector()

    @property
    def health(self):
        return self.news.health(self.source)

    async def fetch(self):
        return [
            item for item in await self.news.fetch(self.source)
            if item.category == "Macroeconomic"
        ]
