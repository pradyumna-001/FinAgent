from __future__ import annotations

from typing import TYPE_CHECKING

import httpx

from app.core.config import settings
from app.utils.flags import DataFlag, Severity

if TYPE_CHECKING:
    from app.services.tavily import TavilyArticle, TavilyResult


class TavilyOpenService:
    def __init__(self, base_url: str | None = None, timeout: float = 10.0) -> None:
        self.base_url = base_url if base_url is not None else settings.TAVILY_OPEN_URL
        self.timeout = timeout

    async def search(
        self,
        query: str,
        include_domains: list[str],
        max_results: int = 10,
    ) -> TavilyResult:
        from app.services.tavily import TavilyArticle, TavilyResult

        payload = {
            "query": query,
            "max_results": max_results,
            "include_domains": include_domains,
            "mode": "search",
            "search_depth": "basic",
            "include_answer": False,
            "include_raw_content": False,
            "chunks_per_source": 0,
            "provider": "router",
        }

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(self.base_url, json=payload)
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            return TavilyResult(
                articles=[],
                error=DataFlag(
                    source="tavily_open",
                    severity=Severity.WARNING,
                    message=f"Tavily Open request error: {exc}",
                ),
            )

        raw_articles = data.get("results") or []
        articles: list[TavilyArticle] = []
        for raw in raw_articles:
            if not isinstance(raw, dict):
                continue
            articles.append(
                TavilyArticle(
                    title=raw.get("title"),
                    content=raw.get("content"),
                    url=raw.get("url"),
                )
            )

        if articles and any(
            article.title is None or article.content is None
            for article in articles
        ):
            return TavilyResult(
                articles=[],
                error=DataFlag(
                    source="tavily_open",
                    severity=Severity.FATAL,
                    message=(
                        "Tavily Open returned articles with null title/content for "
                        f"query {query!r} - schema may have changed"
                    ),
                ),
            )

        return TavilyResult(articles=articles, error=None)
