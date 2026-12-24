from __future__ import annotations

import html
import logging
import re
import time
import unicodedata
from dataclasses import dataclass

import httpx

from app.core.config import settings
from app.utils.flags import DataFlag, Severity

logger = logging.getLogger(__name__)


class InfoMoneyError(Exception):
    """Base for all InfoMoneyService failures."""


class InfoMoneyConfigError(InfoMoneyError):
    """Raised when the service cannot be constructed (e.g. invalid config)."""


@dataclass(frozen=True)
class InfoMoneyArticle:
    """A single InfoMoney post returned by the wp-json search.

    ``content`` holds the post excerpt (spike #185: ``/posts`` with excerpt
    is viable; full body is out of scope). ``date`` is the raw wp-json
    publish date string.
    """

    title: str | None
    content: str | None
    url: str | None
    date: str | None = None
    publisher: str | None = "infomoney.com.br"


@dataclass(frozen=True)
class InfoMoneyResult:
    articles: list[InfoMoneyArticle]
    error: DataFlag | None


# Browser-like User-Agent, same as the feeds service.
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}


def _strip_tags(text: object) -> str | None:
    """Crude HTML-to-text conversion; good enough for wp-json excerpts.

    Non-string payloads (malformed wp-json ``rendered``) become ``None``
    instead of raising during parsing, outside the request try/except.
    """
    if not isinstance(text, str):
        return None
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def mentions_terms(title: str | None, content: str | None, terms: list[str]) -> bool:
    """True if any term appears as a whole word in title/content.

    Whole-word matching mirrors the feeds service: ``vale`` does not match
    inside ``vale-transporte`` or ``equivalente``.
    """
    haystack = unicodedata.normalize(
        "NFC", " ".join([title or "", content or ""]).lower()
    )
    for term in terms:
        term = unicodedata.normalize("NFC", term.strip().lower())
        if not term:
            continue
        if re.search(r"(?<![\w-])" + re.escape(term) + r"(?![\w-])", haystack):
            return True
    return False


class InfoMoneyService:
    """InfoMoney wp-json search — last resort of the search chain (#202).

    Queries ``/wp-json/wp/v2/posts?search=`` and applies mention-first
    selection: posts that mention the ticker/company in title/excerpt are
    ranked ahead of the rest (stable within each group, preserving wp-json
    relevance order), then truncated to ``limit``.

    Mirrors the TinySearch/feeds result shape and DataFlag discipline:
    ``search`` never raises for transport/API errors; failures are returned
    as an ``InfoMoneyResult`` with ``articles=[]`` and a DataFlag error
    (source="infomoney").
    """

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float | None = None,
    ) -> None:
        self.base_url = base_url if base_url is not None else settings.INFOMONEY_BASE_URL
        if not self.base_url:
            raise InfoMoneyConfigError("INFOMONEY_BASE_URL missing or empty")
        self.timeout = (
            timeout if timeout is not None else settings.INFOMONEY_REQUEST_TIMEOUT_S
        )

    async def search(
        self,
        query: str,
        *,
        ticker: str | None = None,
        company_name: str | None = None,
        mention_terms: list[str] | None = None,
        after_date: str | None = None,
        limit: int = 10,
    ) -> InfoMoneyResult:
        """Search InfoMoney posts, mention-first.

        The wp-json ``search`` term is the company name when available (WP
        ANDs multi-term searches, so ``"Petrobras PETR4"`` over-restricts),
        else the ticker, else the free-text ``query``. ``mention_terms``
        defaults to ``[ticker, company_name]``; the chain passes the feeds
        company keywords too. Fetches up to 2x ``limit`` posts (min 20) so
        mention-first selection has candidates beyond the first page slice.
        """
        if not settings.INFOMONEY_ENABLED:
            disabled_error = DataFlag(
                source="infomoney",
                severity=Severity.WARNING,
                message="infomoney search disabled via INFOMONEY_ENABLED=false",
            )
            logger.info("infomoney search disabled via INFOMONEY_ENABLED=false")
            return InfoMoneyResult(articles=[], error=disabled_error)

        term = company_name or ticker or query
        params: dict[str, str | int] = {
            "search": term,
            "per_page": min(50, max(limit * 2, 20)),
            "orderby": "relevance",
            "_fields": "title,excerpt,link,date",
        }
        if after_date:
            params["after"] = f"{after_date}T00:00:00"

        start = time.monotonic()
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout, follow_redirects=True
            ) as client:
                resp = await client.get(self.base_url, headers=_HEADERS, params=params)
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            latency_ms = int((time.monotonic() - start) * 1000)
            severity = (
                Severity.FATAL if status_code in (400, 401, 403) else Severity.WARNING
            )
            error = DataFlag(
                source="infomoney",
                severity=severity,
                message=(
                    f"InfoMoney request error status={status_code} "
                    f"latency_ms={latency_ms}: {exc}"
                ),
            )
            logger.warning(
                "InfoMoney HTTP error status=%s latency_ms=%s", status_code, latency_ms
            )
            return InfoMoneyResult(articles=[], error=error)
        except Exception as exc:
            latency_ms = int((time.monotonic() - start) * 1000)
            error = DataFlag(
                source="infomoney",
                severity=Severity.WARNING,
                message=f"InfoMoney request error latency_ms={latency_ms}: {exc}",
            )
            logger.warning("InfoMoney request error latency_ms=%s: %s", latency_ms, exc)
            return InfoMoneyResult(articles=[], error=error)

        latency_ms = int((time.monotonic() - start) * 1000)
        articles: list[InfoMoneyArticle] = []
        if isinstance(data, list):
            for post in data:
                if not isinstance(post, dict):
                    continue
                title_obj = post.get("title") or {}
                excerpt_obj = post.get("excerpt") or {}
                articles.append(
                    InfoMoneyArticle(
                        title=_strip_tags(
                            title_obj.get("rendered")
                            if isinstance(title_obj, dict)
                            else None
                        ),
                        content=_strip_tags(
                            excerpt_obj.get("rendered")
                            if isinstance(excerpt_obj, dict)
                            else None
                        ),
                        url=(
                            post.get("link")
                            if isinstance(post.get("link"), str)
                            else None
                        ),
                        date=(
                            post.get("date")
                            if isinstance(post.get("date"), str)
                            else None
                        ),
                    )
                )

        terms = mention_terms or [t for t in (ticker, company_name) if t]
        if terms:
            # Mention-first: stable sort keeps wp-json relevance order
            # within the mentioning and non-mentioning groups.
            articles.sort(
                key=lambda a: 0 if mentions_terms(a.title, a.content, terms) else 1
            )
        articles = articles[:limit]

        logger.info(
            "InfoMoney success term=%s articles=%d latency_ms=%s",
            term,
            len(articles),
            latency_ms,
        )
        return InfoMoneyResult(articles=articles, error=None)
