from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.config import settings
from app.services.feeds import DEFAULT_COMPANY_KEYWORDS, FeedsService
from app.services.infomoney import InfoMoneyService, mentions_terms
from app.services.tinysearch import TinySearchConfigError, TinySearchService
from app.utils.flags import DataFlag, Severity

logger = logging.getLogger(__name__)

SOURCE_TINYSEARCH = "tinysearch"
SOURCE_FEEDS = "feeds"
SOURCE_INFOMONEY = "infomoney"


@dataclass(frozen=True)
class SearchArticle:
    """A news article served by the search chain.

    Same shape downstream agents already consume from TinySearch
    (``title``/``content``/``url``/``date``/``publisher``), plus ``source``
    naming which chain source served it.
    """

    title: str | None
    content: str | None
    url: str | None
    date: str | None = None
    publisher: str | None = None
    source: str = ""


@dataclass(frozen=True)
class SearchChainResult:
    """Outcome of a chain search.

    ``source`` is the source that served the articles (``None`` when no
    source produced any). ``flags`` carries degradation/fallback records
    for the agent to append to state; ``error`` is set only when no source
    served articles, so agents keep the existing fail-visible contract
    (append flag, return empty) unchanged.
    """

    articles: list[SearchArticle]
    source: str | None
    error: DataFlag | None
    flags: list[DataFlag]


def _to_articles(raw_articles: list[Any], source: str, limit: int) -> list[SearchArticle]:
    return [
        SearchArticle(
            title=a.title,
            content=a.content,
            url=a.url,
            date=getattr(a, "date", None),
            publisher=getattr(a, "publisher", None),
            source=source,
        )
        for a in raw_articles[:limit]
    ]


class SearchChainService:
    """Search chain wiring (issue #202): TinySearch -> feeds -> InfoMoney.

    Order and fallback rule, per ticker: TinySearch is primary; feeds serve
    when TinySearch errors (including missing API key), hits a limit, or
    returns fewer than ``min_mentions`` (default 3) ticker/company mentions
    in the top 10; InfoMoney wp-json (mention-first) is the last resort
    under the same bar. The first source meeting the bar serves. If none
    meets it, the best candidate (most mentions, earlier source wins ties)
    serves with the degradation flags kept visible; for a ticker search a
    candidate needs at least one mention — articles with zero mentions
    never serve as company news. If no source produced (mentioning)
    articles, ``error`` is set and every source flag is preserved. A source
    raising an unexpected exception becomes a WARNING DataFlag naming that
    source and the chain continues to the next source; ``search`` itself
    never raises. Served articles are reordered mention-first (stable) for
    every source, since downstream agents summarize ``articles[0]``.

    Mention counting: TinySearch/InfoMoney articles are counted by
    whole-word ticker/company-keyword match on title+content. Feeds
    articles are matched locally against stored title/content by
    construction (#201 acceptance counted returned matches), so their
    mention count is the number returned.

    Macro (no ticker): there is no mention concept, so the bar is
    ``min_mentions=1`` — fallback happens only on error/empty, preserving
    the previous TinySearch-only behavior plus resilience. InfoMoney
    free-text search still applies as last resort.

    Which source served is always logged; when a fallback source serves at
    or above the bar, degradation flags are re-issued as ``search_chain``
    records with their original severity preserved (a FATAL primary failure
    stays FATAL) and the original source named in the message, so a
    successful fallback is visible without being penalized as a primary
    failure downstream. Below-bar or empty outcomes keep the original
    flags untouched.
    """

    def __init__(
        self,
        tinysearch: TinySearchService | None = None,
        feeds: FeedsService | None = None,
        infomoney: InfoMoneyService | None = None,
        min_mentions: int | None = None,
        min_dated: int | None = None,
    ) -> None:
        self.min_mentions = (
            min_mentions
            if min_mentions is not None
            else settings.SEARCH_CHAIN_MIN_MENTIONS
        )
        self.min_dated = (
            min_dated
            if min_dated is not None
            else settings.SEARCH_CHAIN_MIN_DATED
        )

        self._tinysearch: TinySearchService | None = tinysearch
        self._tinysearch_config_error: str | None = None
        if self._tinysearch is None:
            try:
                self._tinysearch = TinySearchService(
                    api_key=settings.TINYSEARCH_API_KEY
                )
            except TinySearchConfigError as exc:
                self._tinysearch_config_error = str(exc)

        self._feeds: FeedsService | None = feeds
        self._feeds_config_error: str | None = None
        if self._feeds is None:
            try:
                self._feeds = FeedsService()
            except Exception as exc:  # e.g. unwritable SQLite path
                self._feeds_config_error = f"{exc.__class__.__name__}: {exc}"

        self._infomoney: InfoMoneyService | None = infomoney
        self._infomoney_config_error: str | None = None
        if self._infomoney is None:
            try:
                self._infomoney = InfoMoneyService()
            except Exception as exc:
                self._infomoney_config_error = f"{exc.__class__.__name__}: {exc}"

    @staticmethod
    def _mention_terms(ticker: str | None, company_name: str | None) -> list[str]:
        terms: list[str] = []
        if ticker:
            terms.append(ticker)
            terms.extend(DEFAULT_COMPANY_KEYWORDS.get(ticker.upper(), []))
        if company_name:
            terms.append(company_name)
        return terms

    @staticmethod
    def _count_mentions(
        articles: list[SearchArticle], terms: list[str], ticker: str | None
    ) -> int:
        if not ticker:
            return len(articles)
        return sum(
            1 for a in articles if mentions_terms(a.title, a.content, terms)
        )

    @staticmethod
    def _count_dated(
        articles: list[SearchArticle], within_days: int = 30
    ) -> int:
        """Count articles whose ``date`` falls within ``within_days`` of now.

        Articles without a parseable date are treated as undated and not
        counted — a source that can't date its results can't claim freshness.
        """
        cut = datetime.now(UTC) - timedelta(days=within_days)
        count = 0
        for a in articles:
            raw = a.date
            if not raw:
                continue
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                continue
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            if parsed >= cut:
                count += 1
        return count

    @staticmethod
    def _mention_first(
        articles: list[SearchArticle], terms: list[str]
    ) -> list[SearchArticle]:
        """Stable reorder: ticker/company mentions first, for every source.

        Downstream agents summarize ``articles[0]``, so a generic article
        must not head the served list when mentioning ones exist. No terms
        (macro) keeps the source order untouched.
        """
        if not terms:
            return articles
        return sorted(
            articles,
            key=lambda a: 0 if mentions_terms(a.title, a.content, terms) else 1,
        )

    @staticmethod
    def _exception_flag(source: str, exc: Exception) -> DataFlag:
        """Unexpected source exception -> WARNING flag; chain continues."""
        logger.warning(
            "search_chain source=%s raised %s: %s",
            source,
            exc.__class__.__name__,
            exc,
        )
        return DataFlag(
            source=source,
            severity=Severity.WARNING,
            message=(
                f"{source} search raised {exc.__class__.__name__}: {exc}; "
                "falling back to next source"
            ),
        )

    async def search(
        self,
        query: str,
        *,
        ticker: str | None = None,
        company_name: str | None = None,
        include_domains: list[str] | None = None,
        after_date: str | None = None,
        limit: int = 10,
        min_mentions: int | None = None,
    ) -> SearchChainResult:
        """Run the chain. Never raises for transport/config errors."""
        bar = min_mentions if min_mentions is not None else self.min_mentions
        terms = self._mention_terms(ticker, company_name)
        flags: list[DataFlag] = []
        # (mentions, -order, source, articles); max() picks most mentions,
        # earlier source wins ties.
        candidates: list[tuple[int, int, str, list[SearchArticle]]] = []
        attempts: list[str] = []

        # 1) TinySearch (primary)
        if self._tinysearch is None:
            flags.append(
                DataFlag(
                    source=SOURCE_TINYSEARCH,
                    severity=Severity.WARNING,
                    message=(
                        f"TinySearch unavailable ({self._tinysearch_config_error}); "
                        "falling back to feeds"
                    ),
                )
            )
            attempts.append("tinysearch=unavailable")
        else:
            try:
                result = await self._tinysearch.search(
                    query=query,
                    include_domains=include_domains,
                    after_date=after_date,
                )
                if result.error is not None:
                    flags.append(result.error)
                    attempts.append("tinysearch=error")
                else:
                    articles = _to_articles(result.articles, SOURCE_TINYSEARCH, limit)
                    mentions = self._count_mentions(articles, terms, ticker)
                    dated = self._count_dated(articles)
                    attempts.append(f"tinysearch={mentions}/{dated}")
                    if mentions >= bar and dated >= self.min_dated:
                        return self._served(
                            articles, SOURCE_TINYSEARCH, flags, ticker, mentions, bar, terms
                        )
                    if articles and (not ticker or mentions > 0):
                        candidates.append((mentions, 0, SOURCE_TINYSEARCH, articles))
            except Exception as exc:
                flags.append(self._exception_flag(SOURCE_TINYSEARCH, exc))
                attempts.append("tinysearch=exception")

        # 2) Feeds (fallback; local matching over polled SQLite)
        if self._feeds is None:
            flags.append(
                DataFlag(
                    source=SOURCE_FEEDS,
                    severity=Severity.WARNING,
                    message=(
                        f"feeds unavailable ({self._feeds_config_error}); "
                        "falling back to InfoMoney"
                    ),
                )
            )
            attempts.append("feeds=unavailable")
        else:
            try:
                feeds_query = ticker if ticker else query
                feeds_result = await self._feeds.search(
                    feeds_query, after_date=after_date, limit=limit
                )
                if feeds_result.error is not None:
                    flags.append(feeds_result.error)
                    attempts.append("feeds=error")
                else:
                    articles = _to_articles(feeds_result.articles, SOURCE_FEEDS, limit)
                    # Matched by construction (#201): mentions = returned count.
                    mentions = len(articles)
                    attempts.append(f"feeds={mentions}")
                    if mentions >= bar:
                        return self._served(
                            articles, SOURCE_FEEDS, flags, ticker, mentions, bar, terms
                        )
                    if articles and (not ticker or mentions > 0):
                        candidates.append((mentions, -1, SOURCE_FEEDS, articles))
            except Exception as exc:
                flags.append(self._exception_flag(SOURCE_FEEDS, exc))
                attempts.append("feeds=exception")

        # 3) InfoMoney wp-json (last resort, mention-first)
        if self._infomoney is None:
            flags.append(
                DataFlag(
                    source=SOURCE_INFOMONEY,
                    severity=Severity.WARNING,
                    message=f"InfoMoney unavailable ({self._infomoney_config_error})",
                )
            )
            attempts.append("infomoney=unavailable")
        else:
            try:
                info_result = await self._infomoney.search(
                    query,
                    ticker=ticker,
                    company_name=company_name,
                    mention_terms=terms or None,
                    after_date=after_date,
                    limit=limit,
                )
                if info_result.error is not None:
                    flags.append(info_result.error)
                    attempts.append("infomoney=error")
                else:
                    articles = _to_articles(info_result.articles, SOURCE_INFOMONEY, limit)
                    mentions = self._count_mentions(articles, terms, ticker)
                    attempts.append(f"infomoney={mentions}")
                    if mentions >= bar:
                        return self._served(
                            articles, SOURCE_INFOMONEY, flags, ticker, mentions, bar, terms
                        )
                    if articles and (not ticker or mentions > 0):
                        candidates.append((mentions, -2, SOURCE_INFOMONEY, articles))
            except Exception as exc:
                flags.append(self._exception_flag(SOURCE_INFOMONEY, exc))
                attempts.append("infomoney=exception")

        if candidates:
            mentions, _order, source, articles = max(candidates)
            flags.append(
                DataFlag(
                    source="search_chain",
                    severity=Severity.WARNING,
                    message=(
                        f"search_chain served best available source={source} "
                        f"ticker={ticker} mentions={mentions} below bar={bar} "
                        f"attempts={','.join(attempts)}"
                    ),
                )
            )
            logger.warning(
                "search_chain below bar ticker=%s source=%s mentions=%d bar=%d attempts=%s",
                ticker,
                source,
                mentions,
                bar,
                ",".join(attempts),
            )
            return SearchChainResult(
                articles=self._mention_first(articles, terms),
                source=source,
                error=None,
                flags=flags,
            )

        error = DataFlag(
            source="search_chain",
            severity=Severity.WARNING,
            message=(
                f"search_chain no source served ticker={ticker} "
                f"attempts={','.join(attempts)}"
            ),
        )
        logger.warning(
            "search_chain no source served ticker=%s attempts=%s",
            ticker,
            ",".join(attempts),
        )
        return SearchChainResult(articles=[], source=None, error=error, flags=flags)

    @classmethod
    def _served(
        cls,
        articles: list[SearchArticle],
        source: str,
        flags: list[DataFlag],
        ticker: str | None,
        mentions: int,
        bar: int,
        terms: list[str],
    ) -> SearchChainResult:
        articles = cls._mention_first(articles, terms)
        logger.info(
            "search_chain served ticker=%s source=%s mentions=%d bar=%d articles=%d",
            ticker,
            source,
            mentions,
            bar,
            len(articles),
        )
        if source == SOURCE_TINYSEARCH:
            return SearchChainResult(
                articles=articles, source=source, error=None, flags=flags
            )
        # Fallback served at/above the bar: keep the degradation visible as
        # search_chain records (original severity preserved, original source
        # named in the message) instead of primary-failure flags.
        records = [
            DataFlag(
                source="search_chain",
                severity=flag.severity,
                message=f"[{flag.source}] {flag.message}",
            )
            for flag in flags
        ]
        records.append(
            DataFlag(
                source="search_chain",
                severity=Severity.INFO,
                message=(
                    f"search_chain served ticker={ticker} source={source} "
                    f"mentions={mentions} bar={bar}"
                ),
            )
        )
        return SearchChainResult(
            articles=articles, source=source, error=None, flags=records
        )
