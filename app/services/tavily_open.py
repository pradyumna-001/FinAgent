"""Tavily Open fallback search and degraded-data behavior.

When Tavily returns a plan-limit response such as HTTP 432, TavilyService falls
back to this service, which asks the configured local SearXNG instance for
results. If SearXNG returns no results or all fallback sources fail, this
service returns an empty article list with a WARNING DataFlag instead of raising
an exception or fabricating data. TavilyService similarly preserves the original
Tavily error as a WARNING when both paths fail.

WARNING DataFlags indicate degraded but usable pipeline state; consumers should
continue processing and surface the data-quality gap to operators or users.
FATAL DataFlags indicate blocking data problems and should halt or fail-visible
processing. Consumers of TavilyOpenService results must check DataFlag.severity
before using articles, and should treat an empty article list with a WARNING as
missing source data rather than as successful retrieval.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import httpx

from app.core.config import settings
from app.utils.flags import DataFlag, Severity

if TYPE_CHECKING:
    from app.services.tavily import TavilyArticle, TavilyResult


logger = logging.getLogger(__name__)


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
            "limit": max_results,
            "mode": "search",
            "search_depth": "basic",
            "include_domains": include_domains,
            "include_answer": False,
            "include_raw_content": False,
            "chunks_per_source": 0,
            "provider": "router",
        }

        #check if include_domains was provided, if not return a warning
        if not include_domains:
            logger.warning(
                "Tavily Open search called with empty include_domains for query %s",
                query
            )
            return TavilyResult(
                articles=[],
                error=DataFlag(
                    source="tavily_open",
                    severity=Severity.WARNING,
                    message=f"Tavily Open search called with empty include_domains for query {query!r}",
                ),
            )

        if any(not isinstance(domain, str) for domain in include_domains):
            logger.warning(
                "Tavily Open search called with invalid include_domains for query %s",
                query,
            )
            return TavilyResult(
                articles=[],
                error=DataFlag(
                    source="tavily_open",
                    severity=Severity.WARNING,
                    message=(
                        "Invalid Tavily Open include_domains format: "
                        "all domains must be strings"
                    ),
                ),
            )

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(self.base_url, json=payload)
                resp.raise_for_status()
                data = resp.json()
                if not data.get("results"):
                    include_domains_str = ", ".join(include_domains)
                    logger.warning(
                        "Tavily Open returned no results for query %s and include_domains %s",
                        query,
                        include_domains_str,
                    )
                    return TavilyResult(
                        articles=[],
                        error=DataFlag(
                            source="tavily_open",
                            severity=Severity.WARNING,
                            message=(
                                f"Tavily Open returned no results for query {query!r} "
                                f"and include_domains {include_domains_str}"
                            ),
                        ),
                    )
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
                    content=raw.get("content") or raw.get("snippet"),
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
