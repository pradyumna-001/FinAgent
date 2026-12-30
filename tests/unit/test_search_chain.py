"""Unit tests for the search chain wiring (issue #202):
TinySearch primary -> feeds fallback -> InfoMoney last resort.
All sources are fakes; no network, no keys (CI offline)."""

from unittest.mock import AsyncMock, patch

import pytest

from app.services.feeds import FeedsArticle, FeedsResult
from app.services.infomoney import InfoMoneyArticle, InfoMoneyResult
from app.services.search_chain import SearchChainService
from app.services.tinysearch import (
    TinySearchArticle,
    TinySearchConfigError,
    TinySearchResult,
)
from app.utils.flags import DataFlag, Severity


def _tiny_articles(n_mentions: int, n_other: int = 0, date: str = "2026-12-28") -> list[TinySearchArticle]:
    articles = [
        TinySearchArticle(
            title=f"Petrobras noticia {i}",
            content="PETR4 em foco",
            url=f"https://example.com/tiny/{i}",
            date=date,
        )
        for i in range(n_mentions)
    ]
    articles += [
        TinySearchArticle(
            title=f"Outra noticia {i}",
            content="mercado em geral",
            url=f"https://example.com/other/{i}",
            date=date,
        )
        for i in range(n_other)
    ]
    return articles


def _tiny_articles_stale(n_mentions: int, n_other: int = 0) -> list[TinySearchArticle]:
    """TinySearch articles with mentions but all outside the 30-day freshness window."""
    return _tiny_articles(n_mentions, n_other, date="2026-10-01")


def _feeds_articles(n: int) -> list[FeedsArticle]:
    return [
        FeedsArticle(
            title=f"Petrobras feed {i}",
            content="PETR4",
            url=f"https://example.com/feeds/{i}",
            date="2026-12-20",
            site="cnnbrasil.com.br",
        )
        for i in range(n)
    ]


def _info_articles(n_mentions: int, n_other: int = 0) -> list[InfoMoneyArticle]:
    articles = [
        InfoMoneyArticle(
            title=f"Petrobras infomoney {i}",
            content="PETR4",
            url=f"https://infomoney.com.br/{i}",
            date="2026-12-20T10:00:00",
        )
        for i in range(n_mentions)
    ]
    articles += [
        InfoMoneyArticle(
            title=f"Outra {i}",
            content="mercado",
            url=f"https://infomoney.com.br/other/{i}",
            date="2026-12-20T10:00:00",
        )
        for i in range(n_other)
    ]
    return articles


def _fake(result):
    fake = AsyncMock()
    fake.search = AsyncMock(return_value=result)
    return fake


def _raising(exc: Exception):
    fake = AsyncMock()
    fake.search = AsyncMock(side_effect=exc)
    return fake


def _chain(tiny_result, feeds_result, info_result) -> SearchChainService:
    return SearchChainService(
        tinysearch=_fake(tiny_result),
        feeds=_fake(feeds_result),
        infomoney=_fake(info_result),
    )


async def _search(chain: SearchChainService, **kwargs):
    return await chain.search(
        "Petrobras PETR4", ticker="PETR4", company_name="Petrobras", **kwargs
    )


@pytest.mark.asyncio
async def test_tinysearch_at_bar_serves_without_fallback():
    chain = _chain(
        TinySearchResult(articles=_tiny_articles(3, 5), error=None),  # 8 fresh, 3 mentions, 8 dated
        FeedsResult(articles=_feeds_articles(5), error=None),
        InfoMoneyResult(articles=_info_articles(5), error=None),
    )
    result = await _search(chain)

    assert result.source == "tinysearch"
    assert result.error is None
    assert result.flags == []
    assert len(result.articles) == 8
    assert all(a.source == "tinysearch" for a in result.articles)
    chain._feeds.search.assert_not_called()
    chain._infomoney.search.assert_not_called()


@pytest.mark.asyncio
async def test_tinysearch_error_falls_back_to_feeds():
    error = DataFlag(
        source="tinysearch", severity=Severity.WARNING, message="status=429 rate limit"
    )
    chain = _chain(
        TinySearchResult(articles=[], error=error),
        FeedsResult(articles=_feeds_articles(4), error=None),
        InfoMoneyResult(articles=_info_articles(5), error=None),
    )
    result = await _search(chain)

    assert result.source == "feeds"
    assert result.error is None
    assert len(result.articles) == 4
    # Degradation stays visible as search_chain records with the original
    # severity preserved, not as a primary-failure flag; the served record
    # itself is INFO.
    assert all(f.source == "search_chain" for f in result.flags)
    degradation = [f for f in result.flags if "[tinysearch]" in f.message]
    assert len(degradation) == 1
    assert degradation[0].severity == Severity.WARNING
    assert any(
        f.severity == Severity.INFO and "source=feeds" in f.message
        for f in result.flags
    )
    assert any("source=feeds" in f.message for f in result.flags)
    chain._infomoney.search.assert_not_called()
    # Feeds are queried by ticker (local matching), not free text.
    chain._feeds.search.assert_awaited_once()
    assert chain._feeds.search.await_args.args[0] == "PETR4"


@pytest.mark.asyncio
async def test_below_bar_sources_fall_through_to_infomoney():
    chain = _chain(
        TinySearchResult(articles=_tiny_articles(1, 4), error=None),
        FeedsResult(articles=_feeds_articles(2), error=None),
        InfoMoneyResult(articles=_info_articles(3, 1), error=None),
    )
    result = await _search(chain)

    assert result.source == "infomoney"
    assert result.error is None
    assert any("source=infomoney" in f.message for f in result.flags)


@pytest.mark.asyncio
async def test_missing_tinysearch_key_falls_back_to_feeds():
    with patch(
        "app.services.search_chain.TinySearchService",
        side_effect=TinySearchConfigError("TINYSEARCH_API_KEY missing or empty"),
    ):
        chain = SearchChainService(
            feeds=_fake(FeedsResult(articles=_feeds_articles(3), error=None)),
            infomoney=_fake(InfoMoneyResult(articles=[], error=None)),
        )
    result = await _search(chain)

    assert result.source == "feeds"
    assert any("TINYSEARCH_API_KEY missing" in f.message for f in result.flags)


@pytest.mark.asyncio
async def test_all_sources_fail_sets_error_and_preserves_flags():
    tiny_error = DataFlag(
        source="tinysearch", severity=Severity.WARNING, message="network down"
    )
    feeds_error = DataFlag(
        source="feeds", severity=Severity.WARNING, message="feeds disabled"
    )
    info_error = DataFlag(
        source="infomoney", severity=Severity.WARNING, message="status=503"
    )
    chain = _chain(
        TinySearchResult(articles=[], error=tiny_error),
        FeedsResult(articles=[], error=feeds_error),
        InfoMoneyResult(articles=[], error=info_error),
    )
    result = await _search(chain)

    assert result.articles == []
    assert result.source is None
    assert result.error is not None
    assert result.error.source == "search_chain"
    assert [f.source for f in result.flags] == ["tinysearch", "feeds", "infomoney"]


@pytest.mark.asyncio
async def test_best_candidate_serves_below_bar_with_warning():
    chain = _chain(
        TinySearchResult(articles=_tiny_articles(2, 1), error=None),
        FeedsResult(articles=_feeds_articles(1), error=None),
        InfoMoneyResult(articles=_info_articles(0, 2), error=None),
    )
    result = await _search(chain)

    assert result.source == "tinysearch"
    assert result.error is None
    assert len(result.articles) == 3
    assert any(
        f.source == "search_chain" and f.severity == Severity.WARNING
        for f in result.flags
    )


@pytest.mark.asyncio
async def test_mention_counting_is_whole_word():
    # "vale-transporte"/"equivalente" must not count as Vale mentions.
    articles = [
        TinySearchArticle(title="vale-transporte sobe", content="", url="https://e/1"),
        TinySearchArticle(title="valor equivalente", content="", url="https://e/2"),
        TinySearchArticle(title="Vale lucra no trimestre", content="", url="https://e/3"),
    ]
    chain = _chain(
        TinySearchResult(articles=articles, error=None),
        FeedsResult(articles=_feeds_articles(3), error=None),
        InfoMoneyResult(articles=[], error=None),
    )
    result = await chain.search("Vale VALE3", ticker="VALE3", company_name="Vale")

    assert result.source == "feeds"


@pytest.mark.asyncio
async def test_mentions_counted_only_in_top_10():
    articles = _tiny_articles(0, 10) + _tiny_articles(3)
    chain = _chain(
        TinySearchResult(articles=articles, error=None),
        FeedsResult(articles=_feeds_articles(3), error=None),
        InfoMoneyResult(articles=[], error=None),
    )
    result = await _search(chain)

    assert result.source == "feeds"


@pytest.mark.asyncio
async def test_macro_bar_is_one_article():
    chain = _chain(
        TinySearchResult(
            articles=_tiny_articles(8, 0),  # 8 fresh articles, dated >= 8
            error=None,
        ),
        FeedsResult(articles=_feeds_articles(3), error=None),
        InfoMoneyResult(articles=[], error=None),
    )
    result = await chain.search(
        "notícias macro economia Brasil", min_mentions=1
    )

    assert result.source == "tinysearch"
    chain._feeds.search.assert_not_called()


@pytest.mark.asyncio
async def test_macro_error_falls_back_to_feeds_free_text():
    error = DataFlag(
        source="tinysearch", severity=Severity.WARNING, message="network down"
    )
    chain = _chain(
        TinySearchResult(articles=[], error=error),
        FeedsResult(articles=_feeds_articles(1), error=None),
        InfoMoneyResult(articles=[], error=None),
    )
    result = await chain.search(
        "notícias macro economia Brasil", min_mentions=1
    )

    assert result.source == "feeds"
    assert chain._feeds.search.await_args.args[0] == "notícias macro economia Brasil"


@pytest.mark.asyncio
async def test_primary_exception_falls_back_to_feeds():
    chain = SearchChainService(
        tinysearch=_raising(RuntimeError("boom")),
        feeds=_fake(FeedsResult(articles=_feeds_articles(4), error=None)),
        infomoney=_fake(InfoMoneyResult(articles=_info_articles(5), error=None)),
    )
    result = await _search(chain)

    assert result.source == "feeds"
    assert result.error is None
    assert len(result.articles) == 4
    # Exception became a degradation flag (re-issued as search_chain with
    # original severity), naming the source and the exception.
    degradation = [f for f in result.flags if "[tinysearch]" in f.message]
    assert len(degradation) == 1
    assert degradation[0].source == "search_chain"
    assert degradation[0].severity == Severity.WARNING
    assert "RuntimeError: boom" in degradation[0].message
    chain._infomoney.search.assert_not_called()


@pytest.mark.asyncio
async def test_feeds_exception_falls_back_to_infomoney():
    error = DataFlag(
        source="tinysearch", severity=Severity.WARNING, message="network down"
    )
    chain = SearchChainService(
        tinysearch=_fake(TinySearchResult(articles=[], error=error)),
        feeds=_raising(RuntimeError("sqlite locked")),
        infomoney=_fake(InfoMoneyResult(articles=_info_articles(3), error=None)),
    )
    result = await _search(chain)

    assert result.source == "infomoney"
    assert result.error is None
    assert any(
        "[feeds]" in f.message and "RuntimeError: sqlite locked" in f.message
        for f in result.flags
    )


@pytest.mark.asyncio
async def test_infomoney_exception_is_fail_visible_not_raise():
    tiny_error = DataFlag(
        source="tinysearch", severity=Severity.WARNING, message="network down"
    )
    feeds_error = DataFlag(
        source="feeds", severity=Severity.WARNING, message="feeds disabled"
    )
    chain = SearchChainService(
        tinysearch=_fake(TinySearchResult(articles=[], error=tiny_error)),
        feeds=_fake(FeedsResult(articles=[], error=feeds_error)),
        infomoney=_raising(RuntimeError("wp-json exploded")),
    )
    result = await _search(chain)

    assert result.articles == []
    assert result.source is None
    assert result.error is not None
    assert result.error.source == "search_chain"
    assert [f.source for f in result.flags] == ["tinysearch", "feeds", "infomoney"]
    info_flag = result.flags[-1]
    assert info_flag.severity == Severity.WARNING
    assert "RuntimeError: wp-json exploded" in info_flag.message


@pytest.mark.asyncio
async def test_zero_mention_articles_do_not_serve_for_ticker():
    feeds_error = DataFlag(
        source="feeds", severity=Severity.WARNING, message="feeds disabled"
    )
    chain = _chain(
        TinySearchResult(articles=_tiny_articles(0, 3), error=None),
        FeedsResult(articles=[], error=feeds_error),
        InfoMoneyResult(articles=_info_articles(0, 2), error=None),
    )
    result = await _search(chain)

    # Articles exist but none mentions the ticker/company: they must not
    # serve as company news. Error set, original flags preserved.
    assert result.articles == []
    assert result.source is None
    assert result.error is not None
    assert result.error.source == "search_chain"
    assert [f.source for f in result.flags] == ["feeds"]


@pytest.mark.asyncio
async def test_fatal_primary_flag_severity_preserved_when_feeds_serves():
    error = DataFlag(
        source="tinysearch",
        severity=Severity.FATAL,
        message="status=401 unauthorized",
    )
    chain = _chain(
        TinySearchResult(articles=[], error=error),
        FeedsResult(articles=_feeds_articles(4), error=None),
        InfoMoneyResult(articles=_info_articles(5), error=None),
    )
    result = await _search(chain)

    assert result.source == "feeds"
    assert result.error is None
    degradation = [f for f in result.flags if "[tinysearch]" in f.message]
    assert len(degradation) == 1
    assert degradation[0].source == "search_chain"
    assert degradation[0].severity == Severity.FATAL
    assert "401" in degradation[0].message


@pytest.mark.asyncio
async def test_served_articles_are_mention_first():
    articles = _tiny_articles(3, 5)  # 8 fresh: 3 mentions + 5 other, dated >= 8
    chain = _chain(
        TinySearchResult(articles=articles, error=None),
        FeedsResult(articles=_feeds_articles(3), error=None),
        InfoMoneyResult(articles=[], error=None),
    )
    result = await _search(chain)

    assert result.source == "tinysearch"
    # Mentioning articles first (stable), generics after: agents summarize
    # articles[0], so it must mention the company.
    assert [a.title for a in result.articles] == [
        "Petrobras noticia 0",
        "Petrobras noticia 1",
        "Petrobras noticia 2",
        "Outra noticia 0",
        "Outra noticia 1",
        "Outra noticia 2",
        "Outra noticia 3",
        "Outra noticia 4",
    ]


@pytest.mark.asyncio
async def test_best_candidate_articles_are_mention_first():
    articles = _tiny_articles(2, 6)  # 8 fresh: 2 mentions + 6 other, dated >= 8 but mentions < bar
    chain = _chain(
        TinySearchResult(articles=articles, error=None),
        FeedsResult(articles=_feeds_articles(1), error=None),
        InfoMoneyResult(articles=_info_articles(0, 1), error=None),
    )
    result = await _search(chain)

    assert result.source == "tinysearch"
    assert result.articles[0].title == "Petrobras noticia 0"
    assert result.articles[-1].title == "Outra noticia 5"


@pytest.mark.asyncio
async def test_tinysearch_stale_mentions_ok_falls_back_to_feeds():
    """Primary has enough mentions but too few dated -> falls through to feeds, then InfoMoney if needed."""
    chain = _chain(
        TinySearchResult(articles=_tiny_articles_stale(3, 2), error=None),  # 3 mentions, 0 dated (< 8)
        FeedsResult(articles=_feeds_articles(4), error=None),
        InfoMoneyResult(articles=_info_articles(5), error=None),
    )
    result = await _search(chain)

    assert result.source == "feeds"
    assert result.error is None
    assert len(result.articles) == 4
    assert all(a.source == "feeds" for a in result.articles)
    # TinySearch was consulted and failed freshness; feeds served without
    # reaching InfoMoney.
    chain._tinysearch.search.assert_awaited_once()
    chain._infomoney.search.assert_not_called()


@pytest.mark.asyncio
async def test_tinysearch_fresh_clears_both_bars_serves_primary():
    """Primary clears mention bar (>=3) AND dated bar (>=8) -> serves without fallback."""
    chain = _chain(
        TinySearchResult(articles=_tiny_articles(3, 5), error=None),  # 3 mentions, 8 dated
        FeedsResult(articles=_feeds_articles(5), error=None),
        InfoMoneyResult(articles=_info_articles(5), error=None),
    )
    result = await _search(chain)

    assert result.source == "tinysearch"
    assert result.error is None
    assert len(result.articles) == 8
    assert all(a.source == "tinysearch" for a in result.articles)
    chain._feeds.search.assert_not_called()
    chain._infomoney.search.assert_not_called()


@pytest.mark.asyncio
async def test_all_providers_below_bar_best_available_returned_no_empty_note():
    """No source clears the bar -> best available still returned, no empty note."""
    chain = _chain(
        TinySearchResult(articles=_tiny_articles_stale(2, 3), error=None),  # 2 mentions, 0 dated
        FeedsResult(articles=_feeds_articles(2), error=None),  # 2 mentions (< 3)
        InfoMoneyResult(articles=_info_articles(1, 2), error=None),  # 1 mention (< 3)
    )
    result = await _search(chain)

    assert result.articles != []  # no empty note
    assert result.source is not None
    assert result.error is None
    # Best available candidate: tinysearch with 2 mentions (earliest source wins ties)
    assert result.source == "tinysearch"
    # Below-bar warning issued naming the served source
    assert any(
        f.source == "search_chain" and f.severity == Severity.WARNING
        for f in result.flags
    )
    assert any("source=tinysearch" in f.message for f in result.flags)


def test_search_chain_min_mentions_has_ge_1():
    from app.core.config import Settings

    field = Settings.model_fields["SEARCH_CHAIN_MIN_MENTIONS"]
    assert any(getattr(m, "ge", None) == 1 for m in field.metadata)
