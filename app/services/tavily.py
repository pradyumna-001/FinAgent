from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from app.core.config import settings
from app.services.tavily_open import TavilyOpenService
from app.utils.flags import DataFlag, Severity

logger = logging.getLogger(__name__)


class TavilyError(Exception):
    """Base for all TavilyService failures. Callers can `except TavilyError:` as catch-all."""


class TavilyConfigError(TavilyError):
    """Raised when the service cannot be constructed (e.g. missing API key)"""


class TavilyHTTPError(TavilyError):
    """Raised when Tavily API returns an HTTP error status."""

    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


class TavilyPlanLimitError(TavilyHTTPError):
    """Raised when Tavily returns 432 Plan Limit Exceeded."""

    def __init__(self, message: str = "Plan limit exceeded"):
        super().__init__(message, 432)


@dataclass(frozen=True)
class TavilyArticle:
    title: str | None
    content: str | None
    url: str | None


@dataclass(frozen=True)
class TavilyResult:
    articles: list[TavilyArticle]
    error: DataFlag | None


class TavilyService:
    def __init__(self, api_key: str | None = None, timeout: float = 10.0) -> None:
        key = api_key if api_key is not None else settings.TAVILY_API_KEY
        if not key:
            raise TavilyConfigError("TAVILY_API_KEY missing or empty")
        self.api_key = key
        self.timeout = timeout

    async def search(
            self,
            query: str,
            include_domains: list[str],
            max_results: int = 10
    ) -> TavilyResult:
        payload = {
            "query": query,
            "max_results": max_results,
            "include_domains": include_domains
        }

        original_error: DataFlag | None = None
        should_fallback = False
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(
                    "https://api.tavily.com/search",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=payload
                )
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            if 400 <= status_code <= 599:
                should_fallback = True
                original_error = DataFlag(
                    source="tavily",
                    severity=Severity.WARNING,
                    message=f"Tavily request error: {exc}"
                )
                logger.warning(
                    "Tavily HTTP error status=%s; trying tavily-open",
                    status_code,
                )
            else:
                original_error = DataFlag(
                    source="tavily",
                    severity=Severity.WARNING,
                    message=f"Tavily request error: {exc}"
                )
        except Exception as exc:
            should_fallback = True
            original_error = DataFlag(
                source="tavily",
                severity=Severity.WARNING,
                message=f"Tavily request error: {exc}"
            )

        if should_fallback and original_error is not None:
            try:
                fallback = await TavilyOpenService().search(
                    query=query,
                    engines=["exa", "inv", "mt", "sd", "bj", "cnn"],
                    max_results=max_results,
                )
            except Exception as exc:
                logger.warning(
                    "Tavily Open fallback failed: %s",
                    exc,
                )
                return TavilyResult(articles=[], error=original_error)

            if fallback.error is None:
                logger.info("Tavily search used tavily-open fallback")
                return fallback

            logger.warning(
                "Tavily Open fallback failed: %s",
                fallback.error.message,
            )
            return TavilyResult(articles=[], error=original_error)

        if original_error is not None:
            return TavilyResult(articles=[], error=original_error)

        raw_articles = data.get("results") or []
        articles: list[TavilyArticle] = []
        for raw in raw_articles:
            if not isinstance(raw, dict):
                continue
            article = TavilyArticle(
                title=raw.get("title"),
                content=raw.get("content"),
                url=raw.get("url")
            )
            articles.append(article)

        if articles and any(a.title is None or a.content is None for a in articles):
            return TavilyResult(
                articles=[],
                error=DataFlag(
                    source="tavily",
                    severity=Severity.FATAL,
                    message=(
                        f"Tavily returned articles with null title/content for "
                        f"query {query!r} - schema may have changed"
                    )
                )
            )

        return TavilyResult(articles=articles, error=None)
