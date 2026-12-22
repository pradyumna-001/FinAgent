from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx

from app.core.config import settings
from app.utils.flags import DataFlag, Severity

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


class TinySearchError(Exception):
    """Base for all TinySearchService failures. Callers can `except TinySearchError:` as catch-all."""


class TinySearchConfigError(TinySearchError):
    """Raised when the service cannot be constructed (e.g. missing API key)."""


@dataclass(frozen=True)
class TinySearchArticle:
    """A single news result returned by TinySearch.

    ``content`` holds the snippet, not the full article body (TinySearch
    exposes article body via a separate fetch API, out of scope for v1).
    ``date`` is optional per the vendor API.
    """

    title: str | None
    content: str | None
    url: str | None
    date: str | None = None
    publisher: str | None = None


@dataclass(frozen=True)
class TinySearchResult:
    articles: list[TinySearchArticle]
    error: DataFlag | None


class TinySearchService:
    """TinySearch search client.

    Vendor facts (Keith Zhai, issue #200):
    - GET one page per call; no ``limit``/``count`` param. ``page`` 0-10, page 0 = top 10.
    - ``after_date`` is YYYY-MM-DD and cannot be combined with ``recency_minutes`` (400).
    - ``location=BR`` alone resolves language to pt.
    - ``domain_type=news`` returns date/publisher (date optional).
    - Errors 400/401/403/402/429/502/503/504 as ``{"error": {"code", "message"}}`` with
      ``request_id`` — the request_id is logged beside every failure.

    ``search`` never raises for transport/API errors: failures are returned as
    a ``TinySearchResult`` with ``articles=[]`` and a DataFlag error, so the
    calling agent can fail-visible (append a flag, return empty results).
    """

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        key = api_key if api_key is not None else settings.TINYSEARCH_API_KEY
        if not key:
            raise TinySearchConfigError("TINYSEARCH_API_KEY missing or empty")
        self.api_key = key
        self.base_url = base_url if base_url is not None else settings.TINYSEARCH_BASE_URL
        self.timeout = timeout

    @staticmethod
    def _extract_request_id(response: httpx.Response) -> str | None:
        """Best-effort request_id extraction from headers or error body."""
        for key in ("x-request-id", "request-id", "request_id"):
            value = response.headers.get(key)
            if value:
                return value
        try:
            body = response.json()
        except (ValueError, httpx.DecodingError):
            return None
        error_obj = body.get("error") if isinstance(body, dict) else None
        if isinstance(error_obj, dict):
            for key in ("request_id", "requestId", "id"):
                value = error_obj.get(key)
                if value:
                    return value
        return body.get("request_id") if isinstance(body, dict) else None

    @staticmethod
    def _severity_for(status_code: int) -> Severity:
        # 400/401/403: client/auth errors, permanent for this call -> FATAL
        # 429/5xx: transient -> WARNING (chain may retry/fallback later)
        if status_code in (400, 401, 403):
            return Severity.FATAL
        return Severity.WARNING

    async def search(
        self,
        query: str,
        include_domains: list[str] | None = None,
        after_date: str | None = None,
        page: int = 0,
    ) -> TinySearchResult:
        """Run a single TinySearch news search (one page, no limit param).

        Returns a ``TinySearchResult``. On failure ``articles`` is empty and
        ``error`` carries a DataFlag with source="tinysearch", the HTTP status,
        request_id and latency — never raises for transport/API errors.
        """
        params: dict[str, str | int] = {
            "query": query,
            "domain_type": "news",
            "location": "BR",
            "page": page,
        }
        if include_domains:
            params["include_domains"] = ",".join(include_domains)
        if after_date:
            params["after_date"] = after_date

        start = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.get(
                    self.base_url,
                    headers={"X-API-Key": self.api_key},
                    params=params,
                )
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            request_id = self._extract_request_id(exc.response)
            latency_ms = int((time.monotonic() - start) * 1000)
            error = DataFlag(
                source="tinysearch",
                severity=self._severity_for(status_code),
                message=(
                    f"TinySearch request error status={status_code} "
                    f"request_id={request_id} latency_ms={latency_ms}: {exc}"
                ),
            )
            logger.warning(
                "TinySearch HTTP error status=%s request_id=%s latency_ms=%s",
                status_code,
                request_id,
                latency_ms,
            )
            return TinySearchResult(articles=[], error=error)
        except Exception as exc:
            latency_ms = int((time.monotonic() - start) * 1000)
            error = DataFlag(
                source="tinysearch",
                severity=Severity.WARNING,
                message=f"TinySearch request error latency_ms={latency_ms}: {exc}",
            )
            logger.warning("TinySearch request error latency_ms=%s: %s", latency_ms, exc)
            return TinySearchResult(articles=[], error=error)

        latency_ms = int((time.monotonic() - start) * 1000)
        raw = data.get("results") or data.get("data") or []
        articles: list[TinySearchArticle] = []
        for raw_item in raw:
            if not isinstance(raw_item, dict):
                continue
            articles.append(
                TinySearchArticle(
                    title=raw_item.get("title"),
                    content=(
                        raw_item.get("snippet")
                        or raw_item.get("content")
                        or raw_item.get("description")
                    ),
                    url=raw_item.get("url") or raw_item.get("link"),
                    date=raw_item.get("date") or raw_item.get("published_date"),
                    publisher=raw_item.get("publisher") or raw_item.get("source"),
                )
            )

        logger.info(
            "TinySearch success query=%s page=%s articles=%d latency_ms=%s",
            query,
            page,
            len(articles),
            latency_ms,
        )
        return TinySearchResult(articles=articles, error=None)
